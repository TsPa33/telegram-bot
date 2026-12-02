"""Keep the published canonical snapshot in step with the executable rules (staging only).

When the rules change (RULE_FINGERPRINT), every price and type lookup that depends on the
published snapshot is switched off until a new snapshot is published. This worker does the
same explicit analysis and publication the admin screen performs, so no manual step is
needed on staging.

Safe by construction:
  * only a state that already has a published snapshot is refreshed, never the first one;
  * only verified mappings are written (``analyze`` decides); owner aliases are part of it;
  * previous snapshots stay in the database, so the pointer can be moved back;
  * it takes the same advisory lock as the normalization runs and skips when it is busy.
"""
import logging
import os
import threading

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.config import database_url, is_staging
from app.models.canonical import CanonicalState
from app.services.canonical_catalogue import analyze, publish_checked_plan
from app.services.canonical_rules import RULE_FINGERPRINT
from app.services.catalogue_import import LOCK

log = logging.getLogger(__name__)
WORKER_LOCK = 734259016353


def publish_if_stale(engine):
    """Publish a fresh snapshot when the rules moved. Returns True only when it published."""
    if not is_staging():
        return False
    with Session(engine) as db:
        state = db.get(CanonicalState, 1)
        if state is None or not state.snapshot_sha or (state.policy or {}).get('rules_sha') == RULE_FINGERPRINT:
            return False
        if not db.scalar(text('SELECT pg_try_advisory_xact_lock(:key)'), {'key': LOCK}):
            return False
        plan = analyze(db)
        publish_checked_plan(db, plan)
        db.commit()
        log.info('Canonical snapshot republished snapshot=%s mappings=%d', plan['snapshot_sha'][:12], len(plan['mappings']))
        return True


def start_worker():
    stop = threading.Event()
    enabled = os.getenv('WAREHOUSE_AUTO_CANONICAL_ENABLED', 'true' if is_staging() else 'false').lower() == 'true'
    if not enabled:
        return stop, None

    def loop():
        e = create_engine(database_url(), poolclass=NullPool)
        try:
            while not stop.is_set():
                try:
                    with e.connect() as conn:
                        locked = conn.scalar(text('SELECT pg_try_advisory_lock(:key)'), {'key': WORKER_LOCK})
                        conn.commit()
                        if locked:
                            try:
                                publish_if_stale(e)
                            finally:
                                conn.execute(text('SELECT pg_advisory_unlock(:key)'), {'key': WORKER_LOCK})
                                conn.commit()
                except Exception:
                    log.exception('Canonical snapshot refresh deferred')
                stop.wait(300)
        finally:
            e.dispose()
    thread = threading.Thread(target=loop, name='warehouse-auto-canonical', daemon=True)
    thread.start()
    return stop, thread
