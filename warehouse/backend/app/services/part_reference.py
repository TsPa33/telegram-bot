"""Reference pictures, factory diagrams and catalogue prices of manufacturer part numbers, shared by every workspace.

The answers were received outside the application and are stored once: a light row per number and a row per picture in
``vin_evidence_snapshots``. They describe the number itself, never the physical part, so a photo or a price of the workspace is always
shown first and is never replaced. No request is sent from here.

A price leaves this module only when both its kind and its currency are confirmed; until then the amount is kept and not shown.

Switch: ``WAREHOUSE_VEHICLE_SOURCES_ENABLED``, the same as for the saved data of a VIN.
"""
import base64
import hashlib
import re
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Part, Photo, Vehicle
from app.models.vin_evidence import VinEvidenceSnapshot as Evidence
from app.services.vehicle_source import enabled

SCHEMA = "carpot.part-reference.v1"
META, IMAGE = "part_reference", "part_reference_image"
LABEL = "Каталог виробника"
MAX_IMAGE = 600_000
MAX_PICTURES = 4
MAX_SCHEMES = 3
URL = "/api/v1/vehicle-photos/reference/"
KEPT = {}                                           # pictures already read: their key is their checksum, so they never change
KEPT_LIMIT = 48_000_000


def number(value):
    return re.sub("[^A-Z0-9]", "", str(value or "").upper())


def maker(value):
    return " ".join(str(value or "").upper().split())


def price(value):
    """A price of a new part only when both its kind and its currency are confirmed. Anything else keeps its raw amount and says so."""
    if not value:
        return None
    try:
        amount = Decimal(str(value["amount"]))
    except InvalidOperation:
        raise ValueError("Некоректна ціна") from None
    if not amount.is_finite() or amount <= 0:
        raise ValueError("Некоректна ціна")
    currency, kind = value.get("currency"), value.get("kind")
    if currency is not None and not re.fullmatch("[A-Z]{3}", currency) or kind not in (None, "new"):
        raise ValueError("Некоректна ціна")
    origin = {k: value[k] for k in ("source", "updated") if value.get(k) is not None}      # as the supplier gave them
    return dict(amount=str(amount), currency=currency, kind=kind, confirmed=bool(currency and kind == "new"), **origin)


def records(entry):
    """Rows of one number: ``dict(provider, vin, manufacturer, oem, observed, pictures=[(full, thumb)],
    schemes=[dict(image, thumb, number, points=[(x, y)])], price, attributes)``. Points are shares of the width and the height."""
    code = number(entry["oem"])
    schemes = entry.get("schemes", [])
    if not re.fullmatch("[A-Z0-9]{3,18}", code) or not maker(entry["manufacturer"]) or len(entry.get("pictures", [])) > MAX_PICTURES or len(schemes) > MAX_SCHEMES:
        raise ValueError("Некоректний номер або кількість фото")
    if any(not s["points"] or len(s["points"]) > 40 or not 0 < len(s["number"]) <= 10 or any(not (0 <= c <= 1) for p in s["points"] for c in p) for s in schemes):
        raise ValueError("Некоректна позиція на схемі")
    attributes = entry.get("attributes", [])
    if any(not (0 < len(a["label"]) <= 80 and 0 < len(a["value"]) <= 300) for a in attributes):
        raise ValueError("Некоректна характеристика")
    common = dict(provider=entry["provider"], vin=entry["vin"], status="validated", missing=[], logo_field_available=False)
    rows = {}

    def keep(raw):
        if len(raw) > MAX_IMAGE or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
            raise ValueError("Некоректне зображення")
        sha = hashlib.sha256(raw).hexdigest()
        rows[sha] = dict(common, source=IMAGE, contract_version=sha[:20], vehicle=dict(schema=SCHEMA, sha256=sha, webp=base64.b64encode(raw).decode()))
        return sha

    pictures = [dict(full=keep(full), thumb=keep(thumb)) for full, thumb in entry.get("pictures", [])]
    diagrams = [dict(full=keep(s["image"]), thumb=keep(s["thumb"]), number=s["number"], points=[[round(c, 4) for c in p] for p in s["points"]]) for s in schemes]
    meta = dict(common, source=META, contract_version="p:" + code, vehicle=dict(
        schema=SCHEMA, oem=code, manufacturer=maker(entry["manufacturer"]), observed=entry["observed"], pictures=pictures, schemes=diagrams,
        price=price(entry.get("price")), attributes=attributes))
    return [meta, *rows.values()]


def store(db, entry):
    """Idempotent: a number is stored once for the whole installation."""
    for values in records(entry):
        if not db.scalar(select(Evidence.id).where(*(getattr(Evidence, k) == values[k] for k in ("provider", "vin", "contract_version")))):
            db.add(Evidence(**values))
            db.flush()


def find(db, pairs):
    """{(manufacturer, number): reference}. Numbers of another maker never match."""
    wanted = {(maker(m), number(n)) for m, n in pairs} if enabled() else set()
    wanted = {(m, n) for m, n in wanted if m and 3 <= len(n) <= 18}
    if not wanted:
        return {}
    out = {}
    for saved in db.scalars(select(Evidence.vehicle).where(Evidence.source == META, Evidence.status == "validated",
                                                           Evidence.contract_version.in_({"p:" + n for _, n in wanted})).order_by(Evidence.observed_at, Evidence.id)):
        key = saved["manufacturer"], saved["oem"]
        if key in wanted:
            out[key] = dict(oem=saved["oem"], source=LABEL, observed=saved["observed"], attributes=saved["attributes"],
                            price=saved["price"] if (saved["price"] or {}).get("confirmed") else dict(confirmed=False) if saved["price"] else None,
                            photos=[dict(url=URL + p["full"], thumb=URL + p["thumb"]) for p in saved["pictures"]],
                            schemes=[dict(url=URL + s["full"], thumb=URL + s["thumb"], number=s["number"], points=s["points"]) for s in saved["schemes"]])
    return out


def for_row(found, manufacturer, exact, variants):
    """What a plan row shows. Without an exact number only the diagram of its possible numbers is shown: a photo or a price would belong to one of them."""
    if exact:
        return found.get((maker(manufacturer), number(exact)))
    known = [f for n in variants if (f := found.get((maker(manufacturer), number(n)))) and f["schemes"]]
    if not known:
        return None
    first = known[0]["schemes"][0]
    same = [s for f in known for s in f["schemes"] if s["url"] == first["url"]]
    numbers = list(dict.fromkeys(s["number"] for s in same))
    points = [list(p) for p in dict.fromkeys(tuple(p) for s in same for p in s["points"])]
    return dict(oem="", source=LABEL, observed=known[0]["observed"], price=None, attributes=[], photos=[],
                schemes=[dict(first, number=", ".join(numbers), points=points)])


def image(key):
    if not enabled() or not re.fullmatch("[a-f0-9]{64}", key or ""):
        return None
    if key in KEPT:
        return KEPT[key]
    from app.db import engine

    with Session(engine()) as db:
        saved = db.scalar(select(Evidence.vehicle).where(Evidence.source == IMAGE, Evidence.contract_version == key[:20], Evidence.status == "validated").limit(1))
    raw = base64.b64decode(saved["webp"]) if saved and saved["sha256"] == key else None
    if not raw or hashlib.sha256(raw).hexdigest() != key:
        return None
    if sum(map(len, KEPT.values())) + len(raw) <= KEPT_LIMIT:
        KEPT[key] = raw
    return raw


def for_parts(db, account, ids):
    """{part id: reference} of stock parts of one workspace. The maker comes from the donor, so a part without a vehicle has no reference."""
    rows = db.execute(select(Part.id, Part.oem_number, Vehicle.manufacturer).join(Vehicle, (Vehicle.id == Part.vehicle_id) & (Vehicle.account_id == Part.account_id))
                      .where(Part.account_id == account, Part.id.in_(ids), Part.oem_number.is_not(None))).all() if enabled() else []
    found = find(db, {(m, n) for _, n, m in rows})
    return {id: found[key] for id, n, m in rows if (key := (maker(m), number(n))) in found}


def own_photos(db, account, ids):
    """{part id: own picture}, the same one the stock shows first."""
    out = {}
    for id, part in db.execute(select(Photo.id, Photo.part_id).where(Photo.account_id == account, Photo.part_id.in_(ids)).order_by(Photo.id)) if ids else ():
        out.setdefault(part, f"/api/v1/photos/{id}")
    return out
