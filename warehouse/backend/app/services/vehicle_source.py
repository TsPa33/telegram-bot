"""Saved manufacturer data of one exact VIN, used by the ordinary VIN intake, vehicle card, plan and stock.

A package is prepared outside the application from an answer that was already received. It is part of the shared catalogue:
one row of ``vin_evidence_snapshots`` without an owner, read by every workspace that enters this VIN and by no other VIN.
Vehicles, plans, stock, photos and prices stay in the workspace that made them. No request is sent and no VIN quota is used. Nothing here knows a manufacturer: the package states the
facts, the parts and the OEM numbers; this module only joins them with the catalogue the Warehouse forms anyway.

Switch: ``WAREHOUSE_VEHICLE_SOURCES_ENABLED``. Without it the application works exactly as before.
"""
import base64
import gzip
import hashlib
import io
import json
import os
import re
from collections import defaultdict
from contextvars import ContextVar
from copy import deepcopy
from decimal import Decimal
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from app.models.vin_evidence import VinEvidenceSnapshot as Evidence
from app.services.catalogue_carpot_sections import SECTIONS
from app.services.catalogue_format import digest

SCHEMA = "carpot.vehicle-source.v1"
RESOURCE = "vehicle_source"
SOURCE = "factory"                          # value of `sources` and OEM `source` in the catalogue contract
LABEL = "Заводський каталог за VIN"
KEY = "vehicle_source"
def _limit(name, default):
    """Bounds of one package, configurable on the server. They protect memory, not the size of a real catalogue:
    the Volvo XC90 II package is 0.12 MiB compressed with 1 024 parts."""
    try:
        return max(1, int(os.getenv(name, "")))
    except ValueError:
        return default


MAX_BYTES = _limit("WAREHOUSE_VEHICLE_SOURCE_MAX_BYTES", 8 * 1024 * 1024)      # compressed
MAX_PLAIN = _limit("WAREHOUSE_VEHICLE_SOURCE_MAX_PLAIN", 64 * 1024 * 1024)
MAX_PARTS = _limit("WAREHOUSE_VEHICLE_SOURCE_MAX_PARTS", 20_000)
FITMENT = ("vin_codes", "catalogue")        # checked against the codes of the VIN | listed for it without conditions
REPORT_FIELDS = ("manufacturer", "model", "year", "generation", "engine", "engine_code", "engine_displacement_l", "engine_power_kw",
                 "fuel_type", "transmission", "transmission_code", "drive_type", "body_class", "trim", "doors", "market")
report = ContextVar("saved_vin_report", default=None)


class PackageError(ValueError):
    pass


def enabled():
    return os.getenv("WAREHOUSE_VEHICLE_SOURCES_ENABLED", "false").lower() == "true"


# ---------------------------------------------------------------- package

def check(package):
    """Refuse a package that is not complete or says more than the contract can carry."""
    from app.services.constructive_engine import master

    def need(ok, text):
        if not ok:
            raise PackageError(text)

    text = lambda v, size: isinstance(v, str) and 0 < len(v.strip()) and len(v) <= size
    need(isinstance(package, dict) and package.get("schema") == SCHEMA, "Невідомий формат пакета")
    need(re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", str(package.get("vin"))), "Некоректний VIN")
    need(text(package.get("provider"), 40) and text(package.get("received"), 40), "Немає походження даних")
    identities = package.get("identities")
    need(isinstance(identities, list) and len(identities) == 1, "Потрібна одна модифікація")
    for row in identities:
        if own_identity(row):                   # the provider's own identity of this exact VIN: no directory id is invented
            need(row.get("kind") in ("passenger", "commercial") and all(text(row.get(k), 200) for k in ("manufacturer", "model", "name", "brand"))
                 and text(row.get("mcid"), 400) and not set(row) & {"manufacturer_id", "model_id", "source_modification_id"}, "Некоректна ідентичність VIN")
            continue
        need(row.get("kind") in ("passenger", "commercial") and all(type(row.get(k)) is int and row[k] > 0 for k in ("manufacturer_id", "model_id", "source_modification_id"))
             and all(text(row.get(k), 200) for k in ("manufacturer", "model", "name")), "Некоректна модифікація")
    facts = package.get("report")
    need(isinstance(facts, dict) and set(facts) <= set(REPORT_FIELDS) and {"manufacturer", "model"} <= set(facts), "Некоректні характеристики")
    need(all(isinstance(v, (str, int)) and 0 < len(str(v)) <= 160 for v in facts.values()), "Некоректне значення характеристики")
    for row in package.get("additional", []):
        need(text(row.get("key"), 60) and text(row.get("label"), 80) and text(row.get("value"), 1500), "Некоректна додаткова характеристика")
    need(isinstance(package.get("parts"), list) and 0 < len(package["parts"]) <= MAX_PARTS, "Некоректний перелік деталей")
    types = master()["types"]
    for part in package["parts"]:
        need(part.get("type_id") is None or part["type_id"] in types, "Тип деталі відсутній у Master")
        need(text(part.get("name"), 200) and part.get("status") in ("confirmed", "candidate", "new_type") and part.get("fitment") in FITMENT, "Некоректна деталь")
        need((part["type_id"] is None) == (part["status"] == "new_type"), "Статус суперечить типу")
        need(part["type_id"] is not None or part.get("category") in SECTIONS and text(part.get("subcategory"), 100), "Немає категорії CarPot")
        need(part.get("side") in ("left", "right", "unknown") and part.get("position") in ("front", "rear", "unknown"), "Некоректне розташування")
        need(isinstance(part.get("oem"), list) and 0 < len(part["oem"]) <= 60 and all(re.fullmatch("[A-Z0-9]{3,40}", str(c)) for c in part["oem"])
             and len(set(part["oem"])) == len(part["oem"]), "Некоректний OEM")
        need(text(part.get("path"), 400) and len(part.get("detail", "")) <= 80, "Немає шляху заводського каталогу")
        need(part.get("quantity") is None or type(part["quantity"]) is int and 0 < part["quantity"] <= 99, "Некоректна кількість")
    if image := package.get("image"):
        raw = base64.b64decode(image["webp"], validate=True)
        need(hashlib.sha256(raw).hexdigest() == image["sha256"] and len(raw) <= 400_000 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP", "Некоректне зображення")
    return package


def pack(package):
    body = gzip.compress(json.dumps(check(package), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(), mtime=0)
    if len(body) > MAX_BYTES:
        raise PackageError("Пакет завеликий")
    return body


def record(body):
    """The shared row that keeps a package. The balances stay empty: nothing was requested."""
    package = unpack(body)
    sha = hashlib.sha256(body).hexdigest()
    return dict(provider=package["provider"], vin=package["vin"], contract_version=sha[:20], source=RESOURCE, status="validated", missing=[],
                logo_field_available=False, vehicle=dict(schema=SCHEMA, sha256=sha, image=bool(package.get("image")), package=base64.b64encode(body).decode()))


def store(db, body):
    """Idempotent: one package is stored once for the whole installation. The newest package of a VIN is the active one."""
    values = record(body)
    same = db.scalar(select(Evidence).where(*(getattr(Evidence, k) == values[k] for k in ("provider", "vin", "contract_version"))))
    if same:
        return same
    row = Evidence(**values)
    db.add(row)
    db.flush()
    return row


def unpack(body):
    with gzip.open(io.BytesIO(body)) as stream:
        plain = stream.read(MAX_PLAIN + 1)
    if len(plain) > MAX_PLAIN:
        raise PackageError("Пакет завеликий")
    return check(json.loads(plain))


_packages = {}


def _package(row_id, sha, db):
    """Parsed once per process. A stored body that no longer matches its checksum is not used."""
    if sha not in _packages:
        try:
            body = base64.b64decode(db.scalar(select(Evidence.vehicle["package"].as_string()).where(Evidence.id == row_id)) or "", validate=True)
        except ValueError:
            return None
        if hashlib.sha256(body).hexdigest() != sha:
            return None
        while len(_packages) >= 4:
            _packages.pop(next(iter(_packages)))
        _packages[sha] = dict(unpack(body), sha256=sha)
    return _packages[sha]


SHA = Evidence.vehicle["sha256"].as_string()


def find(db, vin):
    """The package of this exact VIN or None. It belongs to the shared catalogue, so every workspace gets the same one."""
    vin = (vin or "").strip().upper()
    if not enabled() or not vin:
        return None
    row = db.execute(select(Evidence.id, SHA.label("sha")).where(Evidence.source == RESOURCE, Evidence.vin == vin, Evidence.status == "validated")
                     .order_by(Evidence.observed_at.desc(), Evidence.id).limit(1)).first()
    package = _package(row.id, row.sha, db) if row else None
    return package if package and package["vin"] == vin else None


# ---------------------------------------------------------------- VIN answer and vehicle card

def vin_report(package):
    """The saved answer in the shape of ``vin_lookup.lookup``; the public sources are not asked."""
    vehicle = dict(package["report"])
    additional = {row["key"]: dict(label=row["label"], value=row["value"], source=LABEL) for row in package.get("additional", [])}
    return dict(diagnostics={}, vin=package["vin"], source=LABEL, vehicle=vehicle, additional=additional, available_fields=list(vehicle),
                field_sources={k: LABEL for k in vehicle}, provider_contributions={LABEL: sorted(vehicle)}, conflicts={}, consistency_issues={},
                requires_review=True, observed_at=package["received"], live_data_received=True, missing_fields=[], provider_status={LABEL: "saved"},
                counts=dict(received_useful=len(vehicle) + len(additional), catalogue_useful=len(vehicle), undefined_important=0, undefined_supported=0, conflicting=0),
                message="Перевірте знайдені характеристики. Невизначені поля можна уточнити.", cached=True)


def announce(db, vin):
    """Remember the saved answer for the rest of this request, so that the decoder uses it instead of the public sources."""
    package = find(db, vin)
    report.set(vin_report(package) if package else None)
    return package


def announced(vin):
    saved = report.get()
    return deepcopy(saved) if saved and saved["vin"] == vin else None


def own_names(decoded):
    """The intake route names its paid provider as the source of the maker and the model; here the saved package gave them."""
    if announced(decoded.get("vin")):
        for field in ("manufacturer", "model"):
            if field in decoded.get("field_sources", {}):
                decoded["field_sources"][field] = LABEL


CARD = ("generation", "engine", "engine_variant")


def fill_card(vehicle, package=None):
    """Empty fields of a new card that the VIN answer itself does not carry. Nothing entered is replaced."""
    package = package or getattr(vehicle, "_vehicle_source", None) or {}
    for field in CARD:
        value = (package.get("card") or {}).get(field)
        if value and not getattr(vehicle, field, None) and len(value) <= type(vehicle).__table__.c[field].type.length:
            setattr(vehicle, field, value)


def images(rows):
    """{vehicle id: reference image} of vehicles with a saved manufacturer render."""
    rows = [r for r in rows if getattr(r, "vin", None)] if enabled() else []
    db = object_session(rows[0]) if rows else None
    if db is None:
        return {}
    vins = {r.id: r.vin.strip().upper() for r in rows}
    found = {vin: sha if picture else None for vin, sha, picture in db.execute(
        select(Evidence.vin, SHA, Evidence.vehicle["image"].as_boolean()).where(Evidence.source == RESOURCE, Evidence.status == "validated", Evidence.vin.in_(set(vins.values())))
        .order_by(Evidence.observed_at, Evidence.id.desc()))}
    from app.services import vehicle_images                 # a picture kept from the VIN answer when no package carries one
    for vin, sha in vehicle_images.images(db, [v for v in set(vins.values()) if not found.get(v)]).items():
        found[vin] = sha
    return {id: dict(url="/api/v1/vehicle-photos/reference/" + found[vin], kind="factory_render", attribution=LABEL) for id, vin in vins.items() if found.get(vin)}


def image(key):
    """Bytes of a render by the checksum of its package."""
    if not enabled() or not re.fullmatch("[a-f0-9]{64}", key or ""):
        return None
    from app.db import engine

    with Session(engine()) as db:
        row = db.scalar(select(Evidence.id).where(Evidence.source == RESOURCE, Evidence.contract_version == key[:20], SHA == key, Evidence.status == "validated").limit(1))
        package = _package(row, key, db) if row else None
    return base64.b64decode(package["image"]["webp"]) if package and package.get("image") else None


# ---------------------------------------------------------------- catalogue

def attached(vehicle):
    """Package of a vehicle whose catalogue is being formed, or the checksum pinned to a saved one."""
    live = getattr(vehicle, "_vehicle_source", None)
    return live["sha256"] if live else ((getattr(vehicle, "dismantling_v3", None) or {}).get("catalogue_contract") or {}).get(KEY)


def own_identity(row):
    """A package made from the factory catalogue of the exact VIN, without any directory (TecDoc/Oracle) modification."""
    return bool(row) and row.get("source") == "partsbond_vin"


def directory_identities(package):
    """Identities a person may choose in the directory; an own VIN identity is not one of them."""
    return [row for row in (package or {}).get("identities", []) if not own_identity(row)]


def speaks_about(package, identity):
    own = package["identities"][0] if package else None
    if own_identity(own):
        return True                             # found by the exact VIN: it describes this car whatever modification was chosen
    return bool(own and identity and all(identity.get(k) == own[k] for k in ("kind", "source_modification_id")))


def attach(db, vehicle, identity):
    """Give the generator the saved package of this VIN when it speaks about the chosen modification."""
    pinned = attached(vehicle)
    package = find(db, vehicle.vin)
    vehicle._vehicle_source = package if speaks_about(package, identity) else None
    if pinned and not vehicle._vehicle_source:
        raise HTTPException(409, "Заводські дані цього автомобіля зараз недоступні. Чинний план збережено")


def offered(db, vehicle, identity=None):
    """The package an existing vehicle could still be completed with; its plan changes only when the user asks for it."""
    state = getattr(vehicle, "dismantling_v3", None) or {}
    package = find(db, vehicle.vin)
    return package if speaks_about(package, identity or state.get("oracle_vehicle_identity")) and (state.get("catalogue_contract") or {}).get(KEY) != package["sha256"] else None


def complete_card(vehicle, package):
    """Add the factory data to the card of an existing vehicle. Everything already stated there stays."""
    from app.services.catalogue_contract import CARRIED

    answer, details = vin_report(package), deepcopy(vehicle.vin_details or {})
    for field in ("decoded", "characteristics", "field_sources"):
        details[field] = dict(details.get(field) or {})
    for field, value in answer["vehicle"].items():
        if details["decoded"].get(field) in (None, ""):
            details["decoded"][field], details["field_sources"][field] = value, LABEL
        if details["characteristics"].get(field) in (None, ""):
            details["characteristics"][field] = value
    details["additional"] = {**(details.get("additional") or {}), **answer["additional"]}
    vehicle.vin_details = dict(details, factory=dict(source=LABEL, observed_at=answer["observed_at"], vehicle=answer["vehicle"]))
    for field in CARRIED:
        value = answer["vehicle"].get(field)
        if value and getattr(vehicle, field, None) in (None, ""):
            setattr(vehicle, field, Decimal(value) if field == "engine_displacement_l" else value)
    fill_card(vehicle, package)


def facts(vehicle):
    """Construction facts the factory codes of this VIN state."""
    live = getattr(vehicle, "_vehicle_source", None)
    return dict(live.get("facts") or {}) if live else {}


def type_id(part):
    """A function without a Master type keeps a stable identity inside this source; the Master itself is not extended."""
    return part["type_id"] or str(uuid5(UUID("6f0d7c35-6a0e-5f0b-9a34-3d0c5a4f5d11"), part["name"]))


def oem_status(part):
    """Linked only when one number is left and its function is known. Alternatives and name-only matches stay for review."""
    return "source_linked" if len(part["oem"]) == 1 and part["status"] != "candidate" else "needs_review"


def _entry(part, code):
    return dict(code=code, raw=[code], qty=[], suffixes=[], source=SOURCE, level="catalogue_link", source_ids=[], flags=[], fitment="modification",
                status=oem_status(part), scope="placement", vin_fitment=part["fitment"], **({"alternatives": [c for c in part["oem"] if c != code]} if len(part["oem"]) > 1 else {}))


def _add_codes(row, part):
    known = {e["code"]: e for e in row["oem"]}
    for code in part["oem"]:
        entry, old = _entry(part, code), known.get(code)
        if old is None:
            row["oem"].append(entry)
            known[code] = entry
            continue
        if old["source"] != SOURCE and SOURCE not in old.get("also_from", []):
            old["also_from"] = [*old.get("also_from", []), SOURCE]
        if old["source"] == SOURCE and old["status"] != entry["status"]:
            old["status"] = "source_linked" if "source_linked" in (old["status"], entry["status"]) else old["status"]
        if entry["status"] == "source_linked" and old["status"] in ("generation_candidate", "needs_review"):
            old.update(status="source_linked", fitment="modification")      # two independent sources name this number for this function
        old["vin_fitment"] = min(filter(None, (old.get("vin_fitment"), part["fitment"])), key=FITMENT.index)


def _place(side, position, unit=None, detail="", codes=()):
    from app.services.constructive_catalogue import label

    place = dict(position=position, side=side, mount=[], unit=unit, evidence=["factory_catalogue"], oem=sorted(codes))
    words = label(dict(place, unit=None)) if (side, position) != ("unknown", "unknown") else ""
    if detail:
        words = f"{words}: {detail}" if words else detail
    elif not words:
        words = "одиночна деталь" if unit is None else f"місце {unit}"
    return dict(place, label_uk=words[:100])


def _separate(group):
    """One place per catalogue line; the words of the line tell apart parts of one function."""
    by_place, out = defaultdict(list), []
    for part in group:
        by_place[part["side"], part["position"]].append(part)
    for (side, position), parts in sorted(by_place.items()):
        names = [p.get("detail", "") for p in parts]
        for n, part in enumerate(parts, 1):
            many = len(parts) > 1
            detail = part.get("detail", "")
            if many:
                detail = f"{detail} {n}".strip() if names.count(detail) > 1 and detail else detail or f"місце {n}"
            out.append(_place(side, position, n if many else None, detail if many else "", part["oem"]))
    return out


def _fits(part, place):
    return all("unknown" in (part[k], place[k]) or part[k] == place[k] for k in ("side", "position"))


def _join_places(row, group):
    """Attach numbers to the places the catalogue already has; add a place only when the source states one more part."""
    places = row["positions"]
    if not places:
        if len(group) > 1 or (group[0]["side"], group[0]["position"]) != ("unknown", "unknown"):
            row["positions"], row["quantity"] = _separate(group), None
        return
    general, extra = [], []
    claims = defaultdict(list)
    for part in group:
        fit = [i for i, p in enumerate(places) if _fits(part, p)]
        stated = (part["side"], part["position"]) != ("unknown", "unknown")
        if not fit:
            extra.append(part)
        elif len(fit) == 1 and (stated or len(places) == 1):
            claims[fit[0]].append(part)
        else:
            general.append((part, fit))
    expanded = {}
    for i, parts in claims.items():
        if len(parts) == 1:
            places[i]["oem"] = sorted({*places[i]["oem"], *parts[0]["oem"]})
            places[i]["evidence"] = [*dict.fromkeys([*places[i]["evidence"], "factory_catalogue"])]
        else:                                               # several catalogue lines of one place are several parts
            expanded[i] = _separate([dict(p, side=places[i]["side"], position=places[i]["position"]) for p in parts])
    if len(general) > len(places) and not claims:           # the source names more separate parts than the general rule
        places[:], extra, general = [], [p for p, _ in general] + extra, []
    for part, fit in general:
        # A number without a side is the same part on every fitting place, if nothing else claims one of them.
        alone = not set(fit) & {*claims, *(i for other, places_of in general if other is not part for i in places_of)}
        if alone and part["status"] != "candidate" and len({tuple(places[i]["mount"]) for i in fit}) == 1:
            for i in fit:
                places[i]["oem"] = sorted({*places[i]["oem"], *part["oem"]})
                places[i]["evidence"] = [*dict.fromkeys([*places[i]["evidence"], "factory_catalogue"])]
    result = []
    for i, place in enumerate(places):
        result.extend(expanded.get(i, [place]))
    taken = defaultdict(int)
    for p in result:
        taken[p["position"], p["side"]] = max(taken[p["position"], p["side"]], p["unit"] or 1)
    for place in _separate(extra):
        start = taken[place["position"], place["side"]]
        result.append(dict(place, unit=(place["unit"] or 1) + start) if start else place)
    if len(result) != len(places) or expanded or extra:
        row["quantity"] = None
    row["positions"] = result


def _block(state, reason):
    return dict(state=state, origin="source", proven=state == "confirmed", reliability="source" if state == "confirmed" else "not_proven", role=None, unit=None, decided_by=None,
                reason=dict(code=reason, condition=None, facts=[]), clarify=[], consists_of=[])


def _new_row(id, part):
    from app.services.constructive_engine import master

    known = master()["types"].get(id)
    prd = known["prd"] if known else []
    return dict(canonical_type_id=id, name_uk=known["name"] if known else part["name"], category=known["category"] if known else part["category"],
                subcategory=known["subcategory"] if known else part["subcategory"], kind="kit" if known and known["kind"] == "service_kit" else "part",
                source_ids=prd[0] if len(prd) == 1 else None, merged_source_ids=prd if len(prd) > 1 else [], sources=[], source_category="",
                placement=dict(side="unknown", position="unknown", mount=[], status="not_specified"), positions=[], quantity=None, position_missing=[], applicability="", unverified=True,
                applicability_detail=dict(modification=dict(status="confirmed_single_source", ktype=None, evidence=[]),
                                          vin_configuration=dict(status="not_verified", depends_on_equipment=None, reasons=[]), blocks_receiving=False), oem=[])


def confirmed_by_others(payload, parts):
    """A provider name gives only a candidate function. The same OEM number that an independent source of the formed catalogue
    (Oracle, used offers, the CarPot catalogue) holds for exactly this type confirms it; a number held for another type confirms nothing."""
    others = defaultdict(set)
    for row in payload["types"]:
        for entry in row["oem"]:
            if entry["source"] != SOURCE:
                others[entry["code"]].add(row["canonical_type_id"])
    out = []
    for part in parts:
        if part["status"] == "candidate" and part["type_id"]:
            named = set().union(*(others.get(code, set()) for code in part["oem"]))
            if named == {part["type_id"]}:
                part = dict(part, status="confirmed", confirmed_by="independent_oem")
        out.append(part)
    return out


def enrich(payload, package, *, excluded=()):
    """Join the parts of the package with a formed catalogue. Every row and number the catalogue already had is kept.

    ``excluded``: types the construction rules out for this vehicle; a source that still names them is a conflict, not a part.
    """
    rows = {}
    for row in payload["types"]:
        rows.setdefault(row["canonical_type_id"], row)
    groups = defaultdict(list)
    for part in confirmed_by_others(payload, package["parts"]):
        groups[type_id(part)].append(part)
    excluded = set(excluded)
    added = []
    for id, group in sorted(groups.items()):
        group = sorted(group, key=lambda p: (p["side"], p["position"], p.get("detail", ""), p["oem"]))
        sure = any(p["status"] == "confirmed" for p in group)
        row = rows.get(id)
        if row is None:
            row = _new_row(id, group[0])
            state = "type_in_review" if group[0]["type_id"] is None else "conflict" if id in excluded else "confirmed" if sure else "candidate"
            row["constructive"] = _block(state, "type_outside_master" if state == "type_in_review" else "added_by_source")
            row["applicability"] = LABEL + (": потребує перевірки" if state != "confirmed" else "")
            row["applicability_detail"]["modification"].update(ktype=payload["vehicle_profile"].get("ktype"), status="confirmed_single_source" if state == "confirmed" else "needs_vehicle_attribute")
            added.append(row)
        elif sure and row["constructive"]["state"] == "candidate" and id not in excluded:
            row["constructive"].update(state="confirmed", proven=True, reliability="source")
            row["applicability"] = LABEL
            row["applicability_detail"]["modification"]["status"] = "confirmed_single_source"
        row["unverified"] = not row["constructive"]["proven"] or row["unverified"] and not sure
        row["sources"] = [*dict.fromkeys([*row["sources"], SOURCE])]
        row["source_category"] = row["source_category"] or group[0]["path"][:400]
        row["applicability_detail"]["modification"]["evidence"] = [*dict.fromkeys([*row["applicability_detail"]["modification"]["evidence"], "factory_catalogue_vin"])]
        row["applicability_detail"]["vin_configuration"].update(
            status="checked_by_vin_codes" if all(p["fitment"] == "vin_codes" for p in group) else "listed_for_vin")
        for part in group:
            _add_codes(row, part)
        _join_places(row, group)
        row["oem"].sort(key=lambda e: e["code"])
        if not row["constructive"]["proven"]:
            row["quantity"] = None
    owners = defaultdict(set)
    for row in payload["types"] + added:
        for entry in row["oem"]:
            owners[entry["code"]].add(row["canonical_type_id"])
    for row in payload["types"] + added:
        placed = {c for p in row["positions"] for c in p["oem"]}
        for entry in row["oem"]:
            if entry["source"] != SOURCE:
                continue
            entry["scope"] = "placement" if entry["code"] in placed else "type_only"
            others = sorted(owners[entry["code"]] - {row["canonical_type_id"]})
            if others and entry["status"] == "source_linked":
                entry.update(status="cross_type_conflict", conflicts_with_types=others)
    payload["types"] += added
    payload["types"].sort(key=lambda t: (t["category"], t["subcategory"], t["name_uk"], t["canonical_type_id"], digest(t["placement"])))
    payload[KEY] = dict(schema=SCHEMA, sha256=package["sha256"], provider=package["provider"], label=LABEL, received=package["received"], parts=len(package["parts"]))


# ---------------------------------------------------------------- plan rows and receipt

def row_oem(item, position):
    """Numbers of one plan row: a number the manufacturer gives for another place of the same function is not repeated here."""
    if not position or not any("vin_fitment" in e for e in item["oem"]):
        return item["oem"]
    elsewhere = {c for p in item["positions"] if p is not position for c in p["oem"]} - set(position["oem"])
    return [e for e in item["oem"] if not (e["source"] == SOURCE and e["code"] in elsewhere)]


def exact_oem(origin):
    """The single number the manufacturer gives for this plan row, or None when there is none or a choice is left."""
    linked = [e["code"] for e in (origin or {}).get("oem", ()) if e.get("vin_fitment") and e["status"] == "source_linked"]
    position = origin.get("position") if origin else None
    at_place = [c for c in linked if position and c in position["oem"]]
    found = at_place or ([] if position and position["oem"] and any(e.get("vin_fitment") for e in origin["oem"] if e["code"] in position["oem"]) else linked)
    return found[0] if len(found) == 1 else None


def factory_codes(origin):
    """Every number the manufacturer gives for this plan row, alternatives included: the list of parts is searched by them."""
    return [e["code"] for e in (origin or {}).get("oem", ()) if e.get("vin_fitment")]
