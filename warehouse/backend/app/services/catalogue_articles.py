"""Carry the catalogue article that proved a stock card's OEM onto that card.

The plan already holds a confirmed supplier article for the OEM it selected, but the
stock card only received the OEM. Articles are copied from the card's own OEM
provenance, so no new matching and no new network access is involved.

Safe by construction:
  * only an empty article (number, brand and provenance all empty) is filled, so a
    user's number or a deliberate clear is never overwritten;
  * the card is marked as a catalogue reference, not a physically confirmed number;
  * selling price, quantity and the OEM are never touched.
"""
import logging
import os
import threading

from sqlalchemy import select, text, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.config import database_url, is_staging
from app.models import DismantlingItem, Part, Vehicle
from app.services.inventory import record, snapshot

log = logging.getLogger(__name__)
LOCK = 734259016352
STATUS = 'auto_selected_catalogue_reference'


def article_from_provenance(provenance):
    if not isinstance(provenance, dict) or provenance.get('source') != 'carpot.catalogue':
        return None
    number, brand = provenance.get('source_article'), provenance.get('source_brand')
    if not all(isinstance(value, str) and value.strip() for value in (number, brand)):
        return None
    number, brand = number.strip(), brand.strip()
    return (number, brand) if len(number) <= 150 and len(brand) <= 200 else None


def empty_article(part):
    return not part.article_number and not part.article_brand and not part.article_provenance


def fill_article(db, vehicle, row, part):
    """Fill one empty card from the OEM provenance created for this very plan row."""
    provenance = part.oem_provenance
    found = article_from_provenance(provenance)
    if (not found or part.archived or part.vehicle_id != vehicle.id or part.account_id != vehicle.account_id
            or row.part_id != part.id or provenance.get('plan_item_id') != row.id or not empty_article(part)):
        return False
    before = snapshot(part)
    part.article_number, part.article_brand = found
    part.article_provenance = dict(
        source='carpot.catalogue', status=STATUS, supplier_id=provenance.get('supplier_id'),
        source_modification_id=provenance.get('source_modification_id'), product_id=provenance.get('product_id'),
        snapshot_sha=provenance.get('snapshot_sha'), plan_item_id=row.id, physical_number_confirmed_by_user=False)
    record(db, vehicle.account_id, part, 'part_update', 'Каталожний артикул', before,
           after_extra={'automatic_article': True})
    return True


def backfill_vehicle(engine, account_id, vehicle_id):
    """Database-only and idempotent. Returns the number of cards that received an article."""
    with Session(engine) as db:
        vehicle = db.scalar(select(Vehicle).where(Vehicle.id == vehicle_id, Vehicle.account_id == account_id,
                                                  Vehicle.archived.is_(False)))
        if vehicle is None:
            return 0
        rows = list(db.scalars(select(DismantlingItem).where(
            DismantlingItem.vehicle_id == vehicle_id, DismantlingItem.account_id == account_id,
            DismantlingItem.part_id.is_not(None))))
        parts = {p.id: p for p in db.scalars(select(Part).where(
            Part.vehicle_id == vehicle_id, Part.account_id == account_id, Part.archived.is_(False)).with_for_update())}
        filled = sum(int(fill_article(db, vehicle, row, parts[row.part_id])) for row in rows if row.part_id in parts)
        from app.services.catalogue_categories import refile_vehicle
        moved = refile_vehicle(db, vehicle)
        if moved:
            log.info('Catalogue categories refiled vehicle=%s cards=%d', vehicle_id, moved)
        db.commit()
        return filled


def sweep(engine, stop):
    cursor = ''
    while not stop.is_set():
        with Session(engine) as db:
            page = db.execute(select(Vehicle.id, Vehicle.account_id).where(
                Vehicle.id > cursor, Vehicle.archived.is_(False)).order_by(Vehicle.id).limit(50)).all()
        if not page:
            return
        for vehicle_id, account_id in page:
            if stop.is_set():
                return
            try:
                filled = backfill_vehicle(engine, account_id, vehicle_id)
                if filled:
                    log.info('Catalogue articles attached vehicle=%s cards=%d', vehicle_id, filled)
            except Exception:
                log.warning('Catalogue article backfill deferred for donor %s', vehicle_id, exc_info=True)
            cursor = vehicle_id
        stop.wait(.05)


def start_worker():
    stop = threading.Event()
    enabled = os.getenv('WAREHOUSE_AUTO_ARTICLES_ENABLED', 'true' if is_staging() else 'false').lower() == 'true'
    if not enabled:
        return stop, None

    def loop():
        e = create_engine(database_url(), poolclass=NullPool)
        try:
            while not stop.is_set():
                try:
                    with e.connect() as conn:
                        locked = conn.scalar(text('SELECT pg_try_advisory_lock(:key)'), {'key': LOCK})
                        conn.commit()
                        if locked:
                            try:
                                sweep(e, stop)
                            finally:
                                conn.execute(text('SELECT pg_advisory_unlock(:key)'), {'key': LOCK})
                                conn.commit()
                except Exception:
                    log.exception('Catalogue article sweep deferred')
                stop.wait(120)
        finally:
            e.dispose()
    thread = threading.Thread(target=loop, name='warehouse-auto-articles', daemon=True)
    thread.start()
    return stop, thread
