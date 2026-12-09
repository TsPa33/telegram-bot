"""«Взнати ціни»: two independent references for one stock part, found on demand.

used  the market price of a used part. The shared price base of the Warehouse answers first; only when it has no
      answer is a job put into the Price Engine queue (carpot.price-reference.v1), which the Debian Price Worker takes.
new   the catalogue price of a new original part. A stored catalogue price answers first; only when there is none,
      one point request to a paid catalogue is allowed, within its daily budget and for one confirmed OEM number.

Answers are kept once per question in ``shared_price_references``. A question carries only facts of the part that a
market price depends on: no workspace, part id, VIN, stock or selling price. A second workspace asking the same question
gets the stored answer and never learns whose question it was. Nothing here changes a selling price.
"""
import hashlib
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.models import Vehicle
from app.models.price_lookup import PriceLookupSpend, SharedPriceReference
from app.price_engine import warehouse as price_engine
from app.services import part_reference
from app.services.price_guidance import parts_for

log = logging.getLogger(__name__)
SCHEMA = "carpot.price-lookup.v1"
CONTRACT = "carpot.price-reference.v1"
UNTYPED = str(uuid.uuid5(uuid.NAMESPACE_URL, "carpot:point-search:untyped"))  # a part the Master list has no type for
STATES = {
    "searching": "Пошук ціни",
    "found": "Ціна знайдена",
    "waiting": "Очікується оновлення",
    "not_enough": "Немає достатньо пропозицій",
    "unavailable": "Ціна тимчасово недоступна",
}
RETRY_AFTER = timedelta(hours=1)        # a failed or unanswered search may be asked again
REFRESH_SECONDS = 5                      # how often the card asks while a search runs


def utcnow():
    return datetime.now(timezone.utc)


def days(name, default):
    try:
        return max(1, int(os.getenv(name, default)))
    except ValueError:
        return default


def limit(name):
    """A non-negative whole number from the environment; 0 (the default) switches the spending off."""
    try:
        return max(0, int(os.getenv(name, "0")))
    except ValueError:
        return 0


def ttl(kind):
    return timedelta(days=days("WAREHOUSE_PRICE_NEW_TTL_DAYS", 90) if kind == "new" else days("WAREHOUSE_PRICE_USED_TTL_DAYS", 30))


def requester(account):
    """The queue sees a stable pseudonym of the workspace (rate limits), never its id."""
    return "ws-" + hashlib.sha256(("carpot-price-lookup:" + account).encode()).hexdigest()[:24]


def fingerprint(request):
    """The same identity of a question as the Price Engine queue gives it (price_engine.contract.fingerprint)."""
    data = request.model_dump(mode="json")
    for key in ("name", "manufacturer", "model", "generation", "modification", "engine"):
        data[key] = " ".join(data[key].casefold().split())
    data["oem"] = sorted({re.sub(r"[\s.-]+", "", code).upper() for code in data["oem"]})
    data["placement"]["mount"] = sorted(set(data["placement"]["mount"]))
    return hashlib.sha256(json.dumps([CONTRACT, data], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def oem_codes(value):
    """Numbers written in one OEM field: "31451830", "31451830, 31451831"."""
    return [c for c in dict.fromkeys(part_reference.number(x) for x in re.split(r"[,;/|]+", value or "")) if 3 <= len(c) <= 18]


# ---------------------------------------------------------------- external services


@dataclass
class Queue:
    """Client of the Price Engine queue server. Only the client token; it cannot take or answer jobs."""
    url: str
    token: str
    transport: httpx.BaseTransport | None = None

    @classmethod
    def from_environment(cls):
        url, token = os.getenv("WAREHOUSE_PRICE_QUEUE_URL", "").rstrip("/"), os.getenv("WAREHOUSE_PRICE_QUEUE_TOKEN", "")
        return cls(url, token) if url.startswith("https://") and len(token) >= 32 else None

    def _client(self):
        return httpx.Client(base_url=self.url, timeout=6, transport=self.transport, follow_redirects=False,
                            headers={"Authorization": "Bearer " + self.token})

    def submit(self, who, key, request, refresh=False):
        with self._client() as http:
            r = http.post("/v1/price-jobs", json=dict(request=request.model_dump(mode="json"), refresh=refresh, priority="point"),
                          headers={"X-Requester": who, "Idempotency-Key": key})
        r.raise_for_status()
        return r.json()

    def read(self, who, job_id):
        with self._client() as http:
            r = http.get("/v1/price-jobs/" + job_id, headers={"X-Requester": who})
        r.raise_for_status()
        return r.json()


QUEUE = Queue.from_environment
# A paid catalogue lookup: (manufacturer, OEM) -> a part_reference entry, or None. There is no client in the Warehouse:
# the reference data was bought outside it. Until one is installed and the owner sets a budget, the answer is "unavailable".
PAID_PROVIDERS = {}


def budget(db, provider, account, now):
    """True and the spend is counted, or False. The total and the workspace limits are both checked first."""
    total, own = limit(f"WAREHOUSE_{provider.upper()}_DAILY_LIMIT"), limit(f"WAREHOUSE_{provider.upper()}_WORKSPACE_DAILY_LIMIT")
    if not total or not own:
        return False
    day, who = now.date().isoformat(), requester(account)
    for key in ("*", who):
        db.execute(insert(PriceLookupSpend).values(day=day, provider=provider, requester=key, count=0).on_conflict_do_nothing())
    rows = {r.requester: r for r in db.scalars(select(PriceLookupSpend).where(PriceLookupSpend.day == day, PriceLookupSpend.provider == provider,
                                                                              PriceLookupSpend.requester.in_(("*", who))).with_for_update())}
    if rows["*"].count >= total or rows[who].count >= own:
        return False
    rows["*"].count += 1
    rows[who].count += 1
    db.flush()
    return True


# ---------------------------------------------------------------- shared answers


def shared(db, kind, key, question, now):
    """The row of this question, locked; created when nobody asked it before. Two workspaces asking at once get one row."""
    db.execute(insert(SharedPriceReference).values(id=str(uuid.uuid4()), kind=kind, fingerprint=key, state="unavailable", question=question,
                                                   asked_at=now, error="new", attempts=0).on_conflict_do_nothing())
    return db.scalar(select(SharedPriceReference).where(SharedPriceReference.kind == kind, SharedPriceReference.fingerprint == key).with_for_update())


def view(row, now, *, admin, extra=None):
    answer = dict(row.answer or {})
    stale = bool(row.expires_at and row.expires_at <= now and row.state == "found")
    state = "waiting" if stale or row.state == "searching" and row.error == "worker_offline" else row.state
    out = dict(state=state, label=STATES[state], answered_at=row.answered_at.isoformat() if row.answered_at else None, stale=stale,
               pending=row.state == "searching", **answer, **(extra or {}))
    if not admin:
        out.pop("provenance", None)
    return out


def money(value):
    return None if value is None else str(Decimal(str(value)).quantize(Decimal("0.01")))


def from_engine(reference, now):
    """Public part of a Price Engine answer: amounts and dates only. One offer is one offer, not an average."""
    count = reference.get("accepted") or 0
    found = count > 0 and reference.get("recommended") is not None
    return dict(currency=reference.get("currency"), offer_count=count, single_offer=count == 1,
                amount=money(reference.get("recommended")) if found else None, minimum=money(reference.get("minimum")) if count > 1 else None,
                maximum=money(reference.get("maximum")) if count > 1 else None, confidence=reference.get("confidence"),
                observed_from=(reference.get("observed_from") or "")[:10] or None, observed_to=(reference.get("observed_to") or "")[:10] or None,
                price_kind="used_market", is_sale_price=False)


def used(db, part, account, now, *, refresh, admin, queue, start=True):
    stored = price_engine.for_parts(db, [part], account, wait=1.5)[part.id]["reference"] if price_engine.enabled() else None
    if stored and stored["status"] in ("recommended", "limited") and not refresh:
        count = stored["offer_count"]
        return dict(state="found", label=STATES["found"], stale=False, currency=stored["currency"], offer_count=count, single_offer=count == 1,
                    amount=stored["recommended"], minimum=stored["minimum"] if count > 1 else None, maximum=stored["maximum"] if count > 1 else None,
                    confidence=stored["confidence"], observed_from=stored["observed_from"], observed_to=stored["observed_to"],
                    price_kind="used_market", is_sale_price=False, answered_at=None, **({"provenance": "shared_base"} if admin else {}))
    request = price_engine.part_questions(db, [part], account)[part.id]
    if request is None and oem_codes(part.oem_number):
        vehicle = db.get(Vehicle, part.vehicle_id) if part.vehicle_id else None
        values = {k: getattr(vehicle, k, None) for k in ("manufacturer", "model", "year", "engine", "fuel_type", "drive_type")} if vehicle else {}
        request = price_engine.question(values, UNTYPED, part.name, codes=oem_codes(part.oem_number), condition=part.condition)
    if request is None or not request.manufacturer:
        return dict(state="not_enough", label=STATES["not_enough"], stale=False, reason="part_facts_missing")
    key = fingerprint(request)
    row = shared(db, "used", key, request.model_dump(mode="json"), now)
    who = requester(account)
    if row.state == "searching" and row.job_id and queue:
        try:
            job = queue.read(who, row.job_id)
        except httpx.HTTPStatusError as exc:
            job = dict(state="failed", error="job_not_found" if exc.response.status_code == 404 else "queue_error", terminal=True)
        except httpx.HTTPError:
            job = dict(state="queued", error="queue_unreachable", terminal=False)
        settle(row, job, now)
    fresh = row.state == "found" and row.expires_at and row.expires_at > now or row.state == "not_enough" and row.expires_at and row.expires_at > now
    retry = row.error == "new" or refresh or not fresh and row.state != "searching" and (row.asked_at + RETRY_AFTER <= now or row.state == "found")
    if retry and start and row.state != "searching":
        if not queue:
            if row.error == "new":
                row.error = "queue_not_configured"
            return view(row, now, admin=admin)
        try:
            job = queue.submit(who, f"{key[:40]}-{row.attempts + 1}", request, refresh=refresh)
        except httpx.HTTPError:
            log.warning("price queue unreachable")
            row.error, row.asked_at = "queue_unreachable", now
            return view(row, now, admin=admin)
        row.attempts += 1
        row.asked_at, row.job_id = now, job["job_id"]
        if row.answer is None:
            row.state = "searching"
        settle(row, job, now, keep_answer=True)
        if not job.get("terminal"):
            row.state = "searching"
    out = view(row, now, admin=admin, extra=dict(provenance="price_worker") if admin else None)
    if row.state == "searching" and row.answer:
        out.update(state="waiting", label=STATES["waiting"])  # the last answer with its date while a new one is searched
    return out


def settle(row, job, now, keep_answer=False):
    """Move the stored answer forward from a queue job view."""
    state = job.get("state")
    if state in ("completed", "no_results") and job.get("result"):
        reference = job["result"]["market_reference"]
        answer = from_engine(reference, now)
        row.state = "found" if answer["amount"] is not None else "not_enough"
        row.answer, row.answered_at, row.error = answer, now, ""
        row.expires_at = now + (ttl("used") if row.state == "found" else RETRY_AFTER)
    elif state in ("failed", "cancelled"):
        row.state = "found" if row.answer and row.answer.get("amount") else "unavailable"
        row.error = (job.get("error") or state)[:60]
    elif state == "worker_offline":
        row.error = "worker_offline"  # Debian is off: the job stays in the queue and continues when it returns
    elif state in ("queued", "running"):
        row.error = job.get("error", "") if job.get("error") == "queue_unreachable" else ""


def new(db, part, vehicle, account, now, *, admin, start=True):
    maker, codes = (vehicle.manufacturer if vehicle else ""), oem_codes(part.oem_number)
    if not maker or not codes:
        return dict(state="not_enough", label=STATES["not_enough"], stale=False, reason="oem_or_maker_missing")
    found = part_reference.find(db, {(maker, c) for c in codes})
    stored = [found[k] for c in codes if (k := (part_reference.maker(maker), c)) in found]
    priced = [f for f in stored if (f.get("price") or {}).get("confirmed")]
    if priced:
        price, observed = priced[0]["price"], priced[0].get("observed")
        when = datetime.fromisoformat(observed) if isinstance(observed, str) and observed[:4].isdigit() else None
        when = when.replace(tzinfo=timezone.utc) if when and when.tzinfo is None else when
        stale = bool(when and when + ttl("new") <= now)
        out = dict(state="waiting" if stale else "found", label=STATES["waiting" if stale else "found"], stale=stale,
                   amount=price["amount"], currency=price["currency"], price_kind="new_original_catalogue", confirmed=True,
                   observed=observed, equivalent=None, equivalent_note="Курсу цієї валюти в CarPot немає; показано оригінальну суму",
                   note="Ціна нової оригінальної деталі в Китаї за каталогом. Це не гарантована ціна купівлі в Україні.")
        if admin:
            out["provenance"] = "partsbond_catalogue"
        return out
    if len(codes) != 1:
        return dict(state="not_enough", label=STATES["not_enough"], stale=False, reason="choose_one_oem")
    key = hashlib.sha256(f"new|{part_reference.maker(maker)}|{codes[0]}".encode()).hexdigest()
    row = shared(db, "new", key, dict(manufacturer=part_reference.maker(maker), oem=codes[0]), now)
    if row.error != "new":
        if row.state in ("found", "not_enough") and row.expires_at and row.expires_at > now or row.asked_at + RETRY_AFTER > now:
            return view(row, now, admin=admin)  # one paid request per number and period, whoever asks
    if not start:
        return view(row, now, admin=admin)
    provider = PAID_PROVIDERS.get("partsbond")
    row.asked_at = now
    if not provider or not budget(db, "partsbond", account, now):
        row.state, row.error = "unavailable", "budget" if provider else "provider_off"
        return view(row, now, admin=admin)
    row.attempts += 1
    try:
        entry = provider(maker, codes[0])
    except Exception:
        log.exception("paid catalogue lookup failed")
        entry = None
        row.error = "provider_error"
    if entry:
        part_reference.store(db, entry)
        price = part_reference.price(entry.get("price"))
        if price and price.get("confirmed"):
            row.state, row.error = "found", ""
            row.answer = dict(amount=price["amount"], currency=price["currency"], price_kind="new_original_catalogue", confirmed=True,
                              observed=now.date().isoformat(), provenance="partsbond_baseinfo")
        else:
            row.state, row.error, row.answer = "not_enough", "", dict(price_kind="new_original_catalogue", provenance="partsbond_baseinfo")
        row.answered_at, row.expires_at = now, now + ttl("new")
    elif row.error != "provider_error":
        row.state, row.error, row.answered_at, row.expires_at = "not_enough", "", now, now + ttl("new")
    else:
        row.state = "unavailable"
    return view(row, now, admin=admin)


def lookup(db, who, part_id, *, refresh=False, queue=None, now=None, start=True):
    """Both references of one stock part. Writes only shared answers; the part and its selling price are only read.

    start=False (reading the state for an open card) never starts a search or a paid request; it only collects answers."""
    from app.services.catalogue_import import platform_admin

    now, account = now or utcnow(), who.workspace_account_id
    rows = parts_for(db, account, [part_id])
    if not rows:
        raise HTTPException(404, "Деталь не знайдено")
    part = rows[0]
    vehicle = db.get(Vehicle, part.vehicle_id) if part.vehicle_id else None
    vehicle = vehicle if vehicle and vehicle.account_id == account else None
    admin = platform_admin(getattr(who, "user", None))
    queue = queue if queue is not None else QUEUE()
    result = dict(schema=SCHEMA, part_id=part.id,
                  used=used(db, part, account, now, refresh=refresh, admin=admin, queue=queue, start=start),
                  new=new(db, part, vehicle, account, now, admin=admin, start=start),
                  own=dict(amount=str(part.selling_price) if part.selling_price is not None else None, currency=part.currency),
                  checked_at=now.isoformat())
    result["refresh_after"] = REFRESH_SECONDS if result["used"].get("pending") or result["new"].get("pending") else None
    return result
