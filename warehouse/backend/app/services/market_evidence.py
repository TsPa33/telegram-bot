"""Shared market evidence in the Warehouse (carpot.market-evidence.v1, Data Studio Stage 2).

  pull        reads the parts the Debian agent sent to the Data Studio hub after the stored cursor and keeps one shared
              copy per source catalogue (market_evidence_*). A complete newer batch of a catalogue replaces the older one.
  push_demand tells the hub which vehicles workspaces dismantle: manufacturer, model, year and a count, nothing else.
              The agent orders the catalogue queue by it (P1-P4).
  offers_for  the offers of one vehicle: the same maker, the same model line ("XC60 II (246)" == "XC60"), and the
              source catalogue whose years hold the vehicle year. Generations are told apart by years, never merged;
              without a year a model with several catalogues gives nothing rather than a guess.
  compare     the Aleto vs CarPot report of one vehicle: what the catalogue has, what the offers add, prices by condition.

Layer 3 reads offers as evidence only. An OEM found here stays "market evidence" until the Data Engine confirms it for the
modification; prices are reported per condition, never as one median of different states.
Settings: WAREHOUSE_PRICE_QUEUE_URL / WAREHOUSE_PRICE_QUEUE_TOKEN (the client token of the queue).
"""
import logging
import os
import re
import threading
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from statistics import median

import httpx
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert

from app.models import MarketEvidenceBatch, MarketEvidenceCursor, MarketEvidenceOffer, Vehicle

CONTRACT = "carpot.market-evidence.v1"
LOCK = 734259016421
log = logging.getLogger(__name__)
GENERATION = re.compile(r"\s+(?:i{1,3}|iv|v|vi{0,3})\s*$")


def model_key(model):
    """'XC60 II (246)', 'XC60' and 'xc-60' are one model line; the generation is told apart by years."""
    value = re.sub(r"\([^)]*\)", " ", (model or "").casefold()).strip()
    return re.sub(r"[^0-9a-zа-яіїєґ]+", "", GENERATION.sub("", value))


def now():
    return datetime.now(timezone.utc)


def settings():
    url, token = os.getenv("WAREHOUSE_PRICE_QUEUE_URL", "").rstrip("/"), os.getenv("WAREHOUSE_PRICE_QUEUE_TOKEN", "")
    return (url, token) if url.startswith("https://") and len(token) >= 32 else (None, None)


def client(transport=None):
    url, token = settings()
    if not url:
        return None
    return httpx.Client(base_url=url, timeout=httpx.Timeout(30, connect=5), transport=transport, follow_redirects=False,
                        headers={"Authorization": "Bearer " + token, "User-Agent": "carpot-warehouse-market-evidence"})


# ---------------------------------------------------------------- hub -> shared tables


def cursor(db):
    row = db.get(MarketEvidenceCursor, 1)
    if row is None:
        row = MarketEvidenceCursor(id=1, seq=0, report={})
        db.add(row)
        db.flush()
    return row


def apply_part(db, part):
    """Store one part. Idempotent: the same part again rewrites the same rows."""
    if part.get("contract") != CONTRACT:
        raise ValueError("unsupported evidence contract")
    batch = db.get(MarketEvidenceBatch, part["batch"])
    if batch is None:
        batch = MarketEvidenceBatch(id=part["batch"], catalogue=part["catalogue"], source=part["source"], manufacturer=part["manufacturer"],
                                    model=part["model"], model_key=model_key(part["model"]), generation=part.get("generation") or "",
                                    year_from=part.get("year_from"), year_to=part.get("year_to"), collection=part.get("status") or "",
                                    parts=part["parts"], received=[], offers=part.get("offers_total") or 0, state="receiving", received_at=now())
        db.add(batch)
    rows = [dict(source=part["source"], catalogue=part["catalogue"], article=o["article"], manufacturer=part["manufacturer"].upper(),
                 model_key=batch.model_key, year_from=batch.year_from, year_to=batch.year_to, title=o["title"], oem=o.get("oem") or "",
                 condition=o.get("condition") or "", price_uah=Decimal(str(o["price_uah"])) if o.get("price_uah") else None,
                 observed_at=o.get("observed_at") or "", paths=[list(p) for p in o.get("paths") or []], batch=batch.id)
            for o in part["offers"]]
    if rows:
        stmt = insert(MarketEvidenceOffer).values(rows)
        db.execute(stmt.on_conflict_do_update(index_elements=["source", "catalogue", "article"],
                                              set_={k: stmt.excluded[k] for k in ("manufacturer", "model_key", "year_from", "year_to", "title", "oem",
                                                                                  "condition", "price_uah", "observed_at", "paths", "batch")}))
    batch.received = sorted({*batch.received, part["part"]})
    if len(batch.received) == batch.parts and batch.state == "receiving":
        # The batch is the whole catalogue: offers it no longer has were withdrawn from the parser database.
        db.execute(delete(MarketEvidenceOffer).where(MarketEvidenceOffer.source == batch.source, MarketEvidenceOffer.catalogue == batch.catalogue,
                                                     MarketEvidenceOffer.batch != batch.id))
        db.execute(update(MarketEvidenceBatch).where(MarketEvidenceBatch.catalogue == batch.catalogue, MarketEvidenceBatch.id != batch.id,
                                                     MarketEvidenceBatch.state != "replaced").values(state="replaced"))
        batch.state, batch.applied_at = "applied", now()
    return batch


def pull(db, http=None, limit=400):
    """Read the parts after the cursor. Commits after every part, so an interruption loses nothing."""
    own = http is None
    http = http or client()
    if http is None:
        return dict(error="not_configured")
    report = dict(parts=0, offers=0, catalogues=[], completed=[])
    try:
        while report["parts"] < limit:
            seq = cursor(db).seq
            r = http.get("/v1/studio/evidence", params={"after": seq, "limit": 5})
            r.raise_for_status()
            parts = r.json()["parts"]
            if not parts:
                break
            for part in parts:
                batch = apply_part(db, part)
                cursor(db).seq = part["seq"]
                db.commit()
                report["parts"] += 1
                report["offers"] += len(part["offers"])
                if part["catalogue"] not in report["catalogues"]:
                    report["catalogues"].append(part["catalogue"])
                if batch.state == "applied" and batch.catalogue not in report["completed"]:
                    report["completed"].append(batch.catalogue)
    finally:
        if own:
            http.close()
    row = cursor(db)
    row.synced_at, row.report = now(), dict(report, at=now().isoformat(timespec="seconds"))
    db.commit()
    return report


def demand(db):
    """Vehicles workspaces dismantle, as catalogue keys and counts. No workspace, VIN, customer, stock or price."""
    rows = db.execute(select(func.upper(Vehicle.manufacturer), Vehicle.model, Vehicle.year, func.count())
                      .where(Vehicle.archived.is_(False)).group_by(func.upper(Vehicle.manufacturer), Vehicle.model, Vehicle.year))
    merged = Counter()
    for maker, model, year, count in rows:
        if maker and model_key(model):
            merged[(maker.strip()[:60], re.sub(r"\([^)]*\)", " ", model).strip()[:80] or model[:80], year if year and 1950 <= year <= 2100 else None)] += count
    return [dict(manufacturer=m, model=n, year=y, vehicles=c) for (m, n, y), c in sorted(merged.items(), key=lambda x: (-x[1], x[0][0], x[0][1], x[0][2] or 0))][:5000]


def push_demand(db, http=None):
    own = http is None
    http = http or client()
    if http is None:
        return dict(error="not_configured")
    try:
        rows = demand(db)
        r = http.post("/v1/studio/demand", json=dict(vehicles=rows))
        r.raise_for_status()
        return dict(vehicles=sum(v["vehicles"] for v in rows), keys=len(rows))
    finally:
        if own:
            http.close()


def sync(db, http=None):
    """One round: the demand first (it orders the agent queue), then the evidence."""
    out = dict(demand=push_demand(db, http))
    out["evidence"] = pull(db, http)
    return out


# ---------------------------------------------------------------- shared tables -> one vehicle


def catalogues_for(db, vehicle):
    """Applied source catalogues of the vehicle's model line whose years hold its year."""
    key, maker = model_key(vehicle.model), (vehicle.manufacturer or "").upper().strip()
    rows = db.scalars(select(MarketEvidenceBatch).where(MarketEvidenceBatch.state == "applied", func.upper(MarketEvidenceBatch.manufacturer) == maker,
                                                        MarketEvidenceBatch.model_key == key)).all()
    if vehicle.year:
        return [b for b in rows if (b.year_from or 0) <= vehicle.year <= (b.year_to or 9999)]
    return rows if len({(b.year_from, b.year_to) for b in rows}) == 1 else []


def offers_for(db, vehicle):
    """Offers of the vehicle in the shape aleto_evidence reads: {article, title, oem, condition, paths}."""
    found = {}
    for batch in catalogues_for(db, vehicle):
        for o in db.scalars(select(MarketEvidenceOffer).where(MarketEvidenceOffer.source == batch.source, MarketEvidenceOffer.catalogue == batch.catalogue)):
            row = found.setdefault(o.article, dict(article=o.article, title=o.title, oem=o.oem, condition=o.condition, paths=[],
                                                   price_uah=o.price_uah, catalogue=o.catalogue))
            row["paths"] = sorted({*row["paths"], *(tuple(p) for p in o.paths)})
    return [found[a] for a in sorted(found)]


def fingerprint(offers):
    """What the catalogue is built from: changes when an offer, its OEM, condition or sections change."""
    import hashlib
    import json

    body = [[o["article"], o["title"], o["oem"], o["condition"], [list(p) for p in o["paths"]]] for o in offers]
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def condition_group(label):
    text = (label or "").casefold()
    if "аналог" in text:
        return "new_analogue"
    if "нов" in text:
        return "new_original"
    if "дефект" in text:
        return "used_defect"
    return "used" if text else "unknown"


def compare(db, vehicle, payload=None, profile=None):
    """Aleto vs CarPot for one vehicle. No write. ``payload``: the pinned catalogue contract, when there is one."""
    from app.services import aleto_evidence
    from app.services.canonical_rules import TYPES
    from app.services.data_engine import normalize_oem

    offers = offers_for(db, vehicle)
    names = dict(manufacturer=vehicle.manufacturer, model=vehicle.model)
    types = payload["types"] if payload else []
    in_catalogue = {t["canonical_type_id"] for t in types}
    known_oem = defaultdict(set)
    for t in types:
        for e in t.get("oem") or []:
            known_oem[t["canonical_type_id"]].add(e.get("code"))
    by_type, basis, prices = defaultdict(list), Counter(), defaultdict(lambda: defaultdict(list))
    for o in offers:
        base = dict(title=o["title"], manufacturer=names["manufacturer"], model=names["model"], oem=o["oem"], article=o["article"])
        found, how = aleto_evidence.offer_types(o, base)
        basis[how or "not_recognised"] += 1
        if len(found) == 1:
            tid = next(iter(found))
            by_type[tid].append(o)
            if o.get("price_uah"):
                prices[tid][condition_group(o["condition"])].append(float(o["price_uah"]))
    by_source = {t["source_ids"]: t["canonical_type_id"] for t in types if isinstance(t.get("source_ids"), int)}
    by_source.update({-(i + 1): t for i, t in enumerate(sorted(in_catalogue - set(by_source.values())))})
    selected, _ = aleto_evidence.select_additions(offers, by_source, profile or {}, include_candidates=True, **names)
    new_oem = {}
    for tid in in_catalogue & set(by_type):
        codes = {normalize_oem(o["oem"])["code"] for o in by_type[tid] if o["oem"]} - known_oem[tid] - {""}
        if codes:
            new_oem[tid] = sorted(codes)
    catalogues = catalogues_for(db, vehicle)
    rows = []
    for tid, items in sorted(by_type.items(), key=lambda x: -len(x[1])):
        rows.append(dict(canonical_type_id=tid, name_uk=TYPES[tid]["name"], offers=len(items), in_catalogue=tid in in_catalogue,
                         oem_offers=sum(1 for o in items if o["oem"]), new_oem=len(new_oem.get(tid, [])),
                         prices={c: dict(offers=len(v), low=min(v), median=round(median(v), 2), high=max(v)) for c, v in sorted(prices[tid].items())}))
    return dict(
        vehicle=dict(manufacturer=vehicle.manufacturer, model=vehicle.model, model_key=model_key(vehicle.model), year=vehicle.year),
        catalogues=[dict(catalogue=b.catalogue, years=[b.year_from, b.year_to], collection=b.collection, offers=b.offers) for b in catalogues],
        offers=len(offers), with_oem=sum(1 for o in offers if o["oem"]), with_price=sum(1 for o in offers if o.get("price_uah")),
        recognised=sum(v for k, v in basis.items() if k != "not_recognised"), basis=dict(basis),
        catalogue_types=len(in_catalogue), types_with_offers=len(in_catalogue & set(by_type)),
        new_types=[dict(canonical_type_id=a["canonical_type_id"], name_uk=a["name_uk"], evidence=a["evidence"]) for a in selected],
        new_oem_codes=sum(len(v) for v in new_oem.values()), types=rows[:300],
        note="OEM з оголошень — ринкові докази; для модифікації не підтверджені. Ціни — окремо за станом.")


def pinned_payload(db, vehicle):
    from app.services import catalogue_contract as contracts

    pin = (vehicle.dismantling_v3 or {}).get(contracts.KEY)
    snapshot = contracts.stored(db, vehicle.account_id, pin["scope"], pin["content_sha"]) if pin else None
    return snapshot.payload if snapshot else None


def overview(db, limit=40):
    """What the CRM shows: applied catalogues, and per vehicle model/year that workspaces dismantle the Aleto vs CarPot
    comparison of one vehicle with a published catalogue. Counts and type names only: no workspace, VIN or stock."""
    batches = db.scalars(select(MarketEvidenceBatch).where(MarketEvidenceBatch.state != "replaced").order_by(MarketEvidenceBatch.received_at.desc())).all()
    comparisons = []
    for row in demand(db)[:limit]:
        vehicle = db.scalars(select(Vehicle).where(func.upper(Vehicle.manufacturer) == row["manufacturer"], Vehicle.archived.is_(False),
                                                   Vehicle.year == row["year"] if row["year"] else Vehicle.year.is_(None))
                             .order_by(Vehicle.created_at.desc())).all()
        vehicle = [v for v in vehicle if model_key(v.model) == model_key(row["model"])]
        pinned = next((v for v in vehicle if (v.dismantling_v3 or {}).get("catalogue_contract")), vehicle[0] if vehicle else None)
        if pinned is None:
            continue
        payload = pinned_payload(db, pinned)
        result = compare(db, pinned, payload, (payload or {}).get("vehicle_profile"))
        comparisons.append(dict(row, catalogue_published=payload is not None, **{k: result[k] for k in (
            "catalogues", "offers", "with_oem", "with_price", "recognised", "basis", "catalogue_types", "types_with_offers", "new_oem_codes")},
            new_types=result["new_types"][:60], types=result["types"][:25]))
    cur = db.get(MarketEvidenceCursor, 1)
    return dict(contract=CONTRACT, cursor=cur.seq if cur else 0, synced_at=cur.synced_at.isoformat(timespec="seconds") if cur and cur.synced_at else None,
                last=cur.report if cur else {}, offers=db.scalar(select(func.count()).select_from(MarketEvidenceOffer)) or 0,
                catalogues=[dict(catalogue=b.catalogue, manufacturer=b.manufacturer, model=b.model, generation=b.generation, years=[b.year_from, b.year_to],
                                 collection=b.collection, offers=b.offers, state=b.state, parts=b.parts, received=len(b.received),
                                 applied_at=b.applied_at.isoformat(timespec="seconds") if b.applied_at else None) for b in batches[:300]],
                comparisons=comparisons)


def report_round(db, http):
    """Synchronise, report the overview to the hub and answer the CRM commands given to the Warehouse."""
    result = sync(db, http)
    state = overview(db)
    r = http.post("/v1/studio/warehouse/state", json=dict(state=state))
    r.raise_for_status()
    for command in r.json().get("commands", []):
        try:
            done = dict(sync=sync(db, http)) if command["type"] == "warehouse.sync" else None
            answer = dict(state="done", result=done) if done is not None else dict(state="rejected", error="unknown_command")
            if done is not None:
                http.post("/v1/studio/warehouse/state", json=dict(state=overview(db))).raise_for_status()
        except Exception as error:  # noqa: BLE001 - reported to the CRM
            db.rollback()
            answer = dict(state="failed", error=type(error).__name__)
        http.post(f"/v1/studio/warehouse/commands/{command['id']}/result", json=answer).raise_for_status()
    return result


# ---------------------------------------------------------------- periodic synchronisation


def enabled():
    from app.config import is_staging

    return os.getenv("WAREHOUSE_MARKET_EVIDENCE_ENABLED", "true" if is_staging() else "false").lower() == "true"


def start_worker():
    stop = threading.Event()
    if not enabled() or settings()[0] is None:
        return stop, None
    seconds = max(60, int(os.getenv("WAREHOUSE_MARKET_EVIDENCE_SECONDS", "300")))

    def loop():
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from sqlalchemy.pool import NullPool

        from app.config import database_url

        engine = create_engine(database_url(), poolclass=NullPool)
        try:
            stop.wait(60)
            while not stop.is_set():
                try:
                    with Session(engine) as db:
                        if db.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK}):
                            try:
                                with client() as http:
                                    report = report_round(db, http)
                                log.info("Market evidence synchronised: %s", {k: v for k, v in report["evidence"].items() if k != "catalogues"})
                            finally:
                                db.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK})
                                db.commit()
                except Exception:
                    log.exception("Market evidence synchronisation deferred")
                stop.wait(seconds)
        finally:
            engine.dispose()

    thread = threading.Thread(target=loop, name="warehouse-market-evidence", daemon=True)
    thread.start()
    return stop, thread
