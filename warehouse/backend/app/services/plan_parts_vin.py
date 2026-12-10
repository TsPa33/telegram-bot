"""VIN-only boundary: reuse durable PlanPartsResponse receipts, never stock data."""
from copy import deepcopy
import hashlib
import json
import os
from datetime import datetime, time, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException
from sqlalchemy import select, func, text
from app.models import PlanPartsResponse, now
from app.services.plan_parts import BASE_URL, MAX_RESPONSE_BYTES
from app.services.plan_parts_persistence import safe_body, policy
from app.services import vehicle_source
from app.services.catalogue_import import platform_admin

UNAVAILABLE = "Сервіс визначення автомобілів за VIN тимчасово недоступний. Зверніться до служби підтримки або виберіть автомобіль із каталогу."
NO_TOKENS = "Токени для нових VIN-запитів закінчилися. Цей запит не списано. Виберіть автомобіль із каталогу або введіть дані вручну; раніше визначені VIN доступні без обмежень."
RATE_LIMITED = "Сервіс VIN отримує забагато запитів. Цей запит не списано. Повторіть за хвилину."
IN_PROGRESS = "Цей VIN уже визначається або результат попереднього запиту не підтверджено. Повторно платний запит не надсилаємо. Спробуйте за хвилину або виберіть автомобіль із каталогу."
# The provider charges successful responses only (plan.parts/openapi.json), so a refusal is neither a paid lookup
# nor a reason to keep the VIN closed.
REFUSED = (400, 401, 402, 403, 404, 429)
DAILY_ATTEMPTS = 20  # every answer of the provider counts here, also the free refusals
LIMIT = ("Використано {used} із {limit} нових VIN-запитів{period}. Їх кількість дорівнює місцям у гаражі за вашим тарифом. "
         "Раніше визначені VIN доступні без обмежень. Додайте місця в гаражі або виберіть автомобіль із каталогу.")
TRIAL_LIMIT = ("Використано {used} із {limit} безкоштовних VIN-запитів. Оформіть підписку, щоб визначати нові VIN, "
               "або виберіть автомобіль із каталогу. Раніше визначені VIN доступні без обмежень.")


def parse(raw, vin):
    body = json.loads(raw)
    data = body["data"]
    if body.get("success") is not True or data["vin"] != vin:
        raise ValueError("VIN mismatch")
    rows = data["vehicles"]
    if not isinstance(rows, list) or len(rows) > 100 or type(data["vehicle_count"]) is not int or data["vehicle_count"] != len(rows):
        raise ValueError("Incomplete VIN result")
    makers = {r["manu_id"]: r["name"] for r in data["manufacturers"]}
    models = {(r["manu_id"], r["model_id"]): r["name"] for r in data["models"]}
    out = []
    for row in rows:
        mid, mod, car = (row[k] for k in ("manu_id", "model_id", "car_id"))
        if any(type(v) is not int or v <= 0 for v in (mid, mod, car)) or row["ktype"] != car:
            raise ValueError("Invalid VIN identity")
        # Only the verified passenger contract is accepted; unknown namespaces
        # must not be guessed from numeric IDs.
        if row["aftermarket_table"] != "PASSENGER_CARS" or row["linkage_target_type"] != "P" or row["sub_linkage_type"] != "V":
            continue
        make, model = makers[mid], models[mid, mod]
        if not all(isinstance(v, str) and 0 < len(v) <= 200 for v in (make, model, row["vehicle_type"])):
            raise ValueError("Invalid VIN labels")
        out.append(dict(kind="passenger", manufacturer_id=mid, model_id=mod,
                        source_modification_id=car, manufacturer=make, model=model, name=row["vehicle_type"]))
    if len({(r["kind"], r["source_modification_id"]) for r in out}) != len(out):
        raise ValueError("Duplicate VIN identity")
    return out


def _lock(db, value):
    key = int(hashlib.sha256(value.encode()).hexdigest()[:15], 16)
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


def shared_between_accounts():
    """The provider allows internal use of a result. One account sees the answer bought by another
    only after the owner has confirmed that right with the provider."""
    return os.getenv("WAREHOUSE_VIN_SHARED_CACHE_APPROVED", "").lower() == "true"


def _receipts(vin, workspace):
    context_hash = hashlib.sha256(("carpot/vin/v1:" + vin).encode()).hexdigest()
    query = select(PlanPartsResponse).where(PlanPartsResponse.resource == "vin",
                                            PlanPartsResponse.context_hash == context_hash)
    return query if shared_between_accounts() else query.where(PlanPartsResponse.account_id == workspace)


def allowance(db, workspace, at=None):
    """(limit, counted since, purchased). The limit is the number of purchased garage places in the current paid period.
    Receipts are counted, not vehicles: removing a vehicle never gives a VIN back."""
    from app.services import entitlements

    at = at or now()
    current = entitlements.state(db, workspace, at=at)
    if current["status"] in ("ACTIVE", "GRACE") and not current.get("administrative"):
        # A non-financial staging grant has no purchased VIN entitlement.
        intervals = entitlements.projection(db, workspace).intervals
        started = max(datetime.fromisoformat(i["effective_from"]) for i in intervals
                      if i["kind"] == "base" and datetime.fromisoformat(i["effective_from"]) <= at)
        return current["vehicle_capacity"], started, True
    try:
        free = max(0, int(os.getenv("WAREHOUSE_VIN_FREE_LIMIT", "3")))
    except ValueError:
        free = 3
    return free, None, False


def spent(db, workspace, since=None):
    """Lookups that the provider may have charged. An answered refusal or failure is free by the provider's contract."""
    paid = select(func.count()).select_from(PlanPartsResponse).where(
        PlanPartsResponse.resource == "vin", PlanPartsResponse.account_id == workspace, PlanPartsResponse.status != "rejected",
        ~((PlanPartsResponse.status == "uncertain") & PlanPartsResponse.http_status.is_not(None)))
    return db.scalar(paid.where(PlanPartsResponse.created_at >= since) if since else paid)


def cached_identities(db, vin, workspace=None):
    """Read a saved identity only. This path never reserves or spends tokens."""
    workspace = workspace or db.info.get("workspace_account_id")
    if package := vehicle_source.announce(db, vin):
        return deepcopy(vehicle_source.directory_identities(package))   # shared data of this exact VIN come before any older answer: no request, no quota
    saved = db.scalar(_receipts(vin, workspace).where(PlanPartsResponse.http_status == 200,
        PlanPartsResponse.body.is_not(None)).order_by(PlanPartsResponse.created_at.desc()).limit(1))
    if not saved:
        return None
    if hashlib.sha256(saved.body).hexdigest() != saved.sha256:
        raise HTTPException(503, UNAVAILABLE)
    try:
        return parse(saved.body, vin)
    except (ValueError, TypeError, KeyError, AttributeError):
        raise HTTPException(503, UNAVAILABLE) from None


def lookup(db, who, vin, transport=None):
    from app.permissions import require_permission
    require_permission(who, "vehicles.create", "catalog.view")
    ctx = hashlib.sha256(("carpot/vin/v1:" + vin).encode()).hexdigest()
    _lock(db, "vin:" + vin)
    rows = cached_identities(db, vin, who.workspace_account_id)
    if rows is not None:
        return rows, True
    from app.services.vin_management import local_only
    if local_only():
        raise HTTPException(403, "Нові платні VIN-запити Plan.Parts вимкнено")
    from app.services.vin_intelligence.paid_guard import PaidProviderBlocked, require_allowed
    try:                                                # before any receipt is written
        require_allowed("plan_parts", url=BASE_URL)
    except PaidProviderBlocked:
        raise HTTPException(403, "Нові платні VIN-запити Plan.Parts вимкнено") from None
    query = _receipts(vin, who.workspace_account_id)
    if db.scalar(query.where(PlanPartsResponse.status.in_(["pending", "uncertain"])).limit(1)):
        raise HTTPException(503, IN_PROGRESS)
    key = os.getenv("PLAN_PARTS_API_KEY", "").strip()
    if os.getenv("PLAN_PARTS_ENABLED", "").lower() != "true" or not policy()["terms_confirmed"] or not key:
        raise HTTPException(503, UNAVAILABLE)
    _lock(db, "vin-account:" + who.workspace_account_id)
    midnight = datetime.combine(datetime.now(ZoneInfo("Europe/Kyiv")).date(), time.min,
                                tzinfo=ZoneInfo("Europe/Kyiv")).astimezone(timezone.utc)
    attempts = db.scalar(select(func.count()).select_from(PlanPartsResponse).where(
        PlanPartsResponse.resource == "vin", PlanPartsResponse.account_id == who.workspace_account_id,
        PlanPartsResponse.created_at >= midnight))
    if not platform_admin(who.user):
        limit, since, purchased = allowance(db, who.workspace_account_id)
        used = spent(db, who.workspace_account_id, since)
        if used >= limit:
            raise HTTPException(429, LIMIT.format(used=used, limit=limit, period=" за поточний період підписки") if purchased
                                else TRIAL_LIMIT.format(used=used, limit=limit))
        if attempts >= DAILY_ATTEMPTS:
            raise HTTPException(429, "Сьогодні вже надіслано забагато VIN-запитів. Виберіть автомобіль із каталогу або повторіть завтра.")
    receipt = PlanPartsResponse(account_id=who.workspace_account_id, actor_id=who.actor_id,
        resource="vin", parameters={"vin": vin}, context_hash=ctx, request_key=str(uuid4()),
        status="pending", estimated_max_tokens=50, metadata_json={})
    db.add(receipt)
    db.commit()
    try:
        with httpx.Client(transport=transport, timeout=httpx.Timeout(15, connect=5), follow_redirects=False,
                          headers={"Authorization": "Bearer " + key, "Accept": "application/json"}) as client:
            with client.stream("GET", BASE_URL + "/v1/vin/" + vin) as response:
                if response.status_code != 200:
                    receipt.status = "rejected" if response.status_code in REFUSED else "uncertain"
                    receipt.http_status = response.status_code
                    db.commit()
                    if response.status_code == 404:
                        return [], False  # an unknown VIN: continue with the free sources and the catalogue
                    raise HTTPException(503, {402: NO_TOKENS, 429: RATE_LIMITED}.get(response.status_code, UNAVAILABLE))
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > MAX_RESPONSE_BYTES:
                        raise ValueError("Response too large")
        body, redacted = safe_body(bytes(raw))
        receipt.body = body
        receipt.sha256 = hashlib.sha256(body).hexdigest()
        receipt.http_status = 200
        receipt.received_at = now()
        receipt.status = "received"
        receipt.metadata_json = {"redacted": redacted}
        db.commit()
        rows = parse(body, vin)
        receipt.normalized = rows
        receipt.status = "validated"
        db.commit()
        return rows, False
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        receipt.status = "invalid" if receipt.body is not None else "uncertain"
        db.commit()
        raise HTTPException(503, UNAVAILABLE) from None
