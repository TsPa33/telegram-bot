"""Warehouse side of the Constructive Engine.

VIN, manual and catalogue intake call the same ``prepare``. It takes what is already known about the vehicle, joins the engine
result with the Data Engine publication of this account (canonical IDs, OEM, places, origin) and returns an ordinary contract
payload for the existing snapshots. No new tables, no external calls of its own except the Oracle attributes of a chosen
modification, no stock operations.

Feature flag: ``WAREHOUSE_CATALOGUE_GENERATOR=constructive`` on top of ``WAREHOUSE_DATA_ENGINE_ENABLED``. The two generators
publish into different scopes, so switching the flag back restores the previous catalogue at once. A vehicle keeps the snapshot
it was created with; only an explicit ``refine`` of that vehicle replaces its untouched rows.
"""
from datetime import datetime, timezone
from functools import lru_cache
import json
import logging
import os
import re

from fastapi import HTTPException
from sqlalchemy import select

from app.models import Account, AssemblyMembership, DismantlingItem, Vehicle
from app.services import constructive_contract, constructive_profile, constructive_trust, data_engine, vehicle_source
from app.services.catalogue_format import digest
from app.services.constructive_engine import DATA, VERSION, generate, master
from app.services.vin_resolution_policy import key, normalized

NAME = "constructive"
FAMILY = "carpot.constructive-engine."
STATE = "constructive"
MAX_ANSWERS = 500
SOURCES = {"oracle": ("oracle", "catalogue_link"), "plan.parts": ("plan_parts", "catalogue_link"), "aleto": ("aleto", "market_observation")}
PASSENGER_BODY = {"sedan": "sedan", "wagon": "wagon", "hatchback": "hatch", "suv": "suv", "coupe": "coupe", "convertible": "convertible"}
# The word "automatic" on a vehicle card also covers CVT, DCT and AMT, so on its own it states nothing about the construction.
GEARBOX = {"cvt": ("cvt", "варіаторcvt", "варіатор"), "dct": ("dct", "кппізподвійнимзчепленнямdct"), "amt": ("amt", "роботизованакппamt")}
FUEL = {"petrol": {"fuel": "petrol"}, "diesel": {"fuel": "diesel"}, "lpg": {"fuel": "lpg"}, "cng": {"fuel": "cng"}, "electric": {"powertrain": "BEV"}}
CARD = dict(level="owner_statement", source="картка автомобіля", record="vehicle")


def enabled():
    from app.services import catalogue_contract

    return catalogue_contract.enabled() and os.getenv("WAREHOUSE_CATALOGUE_GENERATOR", "data_engine").strip().lower() == NAME


# ---------------------------------------------------------------- what is known about the vehicle

def engine_identity(vehicle, identity):
    """Identity keys of the engine. A passenger Oracle modification is the K-Type; a typed K-Type selects the same documents."""
    out = {"manufacturer": normalized("manufacturer", vehicle.manufacturer), "model": key(vehicle.model)}
    if identity and identity["kind"] == "passenger":
        out.update(ktype=identity["source_modification_id"], oracle_model=identity["model_id"])
    elif identity:
        out["oracle_commercial_id"] = identity["source_modification_id"]
    elif vehicle.ktype:
        out["ktype"] = vehicle.ktype
    elif (_construction(vehicle) or {}).get("model_id") and _construction(vehicle).get("kind") == "passenger":
        out["oracle_model"] = _construction(vehicle)["model_id"]
    for name, field in (("fuel", "fuel_type"), ("drive", "drive_type"), ("transmission", "transmission"), ("year", "year")):
        value = normalized(field, getattr(vehicle, field, None))
        if value is not None:
            out[name] = value.casefold() if isinstance(value, str) else value
    if sha := vehicle_source.attached(vehicle):             # saved data of one VIN never form the catalogue of another vehicle
        out["vehicle_source_sha256"] = sha
    return out


def vehicle_facts(vehicle, identity):
    """Facts the vehicle card states. They never replace a document and are always shown as not documented."""
    out, axles = {}, None
    details = (getattr(vehicle, "vin_details", None) or {}).get("characteristics") or {}
    read = lambda field: normalized(field, getattr(vehicle, field, None))
    out.update(FUEL.get(read("fuel_type"), {}))
    if (year := read("year")) and 1950 <= year <= 2100:
        out["year"] = year
    word = key(getattr(vehicle, "transmission", None))
    if read("transmission") == "manual":
        out["gearbox"] = "manual"
    elif box := next((k for k, names in GEARBOX.items() if word in names), None):
        out["gearbox"] = box
    if level := key(details.get("electrification")):
        kind = next((v for token, v in (("phev", "PHEV"), ("bev", "BEV"), ("mhev", "MHEV"), ("hev", "HEV")) if token in level), None)
        if kind or level in (key("без електрифікації"), key("not electrified")):
            out["powertrain"] = kind or "ICE"
    body = normalized("body_class", details.get("body_class"))
    if body in PASSENGER_BODY:
        out.update(kind="passenger", body=PASSENGER_BODY[body])
    elif body == "tractor":
        out.update(kind="heavy_truck", body="tractor")
    facts = _construction(vehicle) or {}
    for name in ("kind", "body"):
        if facts.get(name):
            out[name] = facts[name]
    if facts.get("side_doors"):
        out["side_doors"] = ["FL", "FR"] if facts["side_doors"] == 2 else ["FL", "FR", "RL", "RR"]
    if identity and identity["kind"] == "passenger" or not identity and vehicle.ktype:
        out["kind"] = "passenger"
    if out.get("kind") == "passenger":
        axles = 2
    elif wheels := facts.get("axle_wheels_per_side"):
        axles = len(wheels)
        out.update({f"axles.{i}.wheel_count_per_side": n for i, n in enumerate(wheels, 1) if n})
    drive = read("drive_type")
    if drive and out.get("kind") != "heavy_truck":
        out["drive"] = {"FWD": "fwd", "RWD": "rwd", "AWD": "awd", "4WD": "awd"}.get(drive, None)
    return {path: dict(CARD, value=value) for path, value in out.items() if value is not None}, axles


def attributes_of(identity, fetch=True):
    """Oracle attributes of the chosen modification; None when they are not available now."""
    items = (identity or {}).get("source_attributes")
    if not identity or not items and not fetch:
        return None
    if not items:
        from app.services import vin_source_directory
        from app.services.unified_catalogue import CatalogueAdapter

        try:
            reply = vin_source_directory.fetch(CatalogueAdapter(), "attributes",
                                               dict(kind=identity["kind"], car_id=identity["source_modification_id"], limit=50), identity["kind"])
        except HTTPException:
            return None
        if reply.get("source_modification_id") != identity["source_modification_id"] or reply.get("truncated") is not False:
            return None
        items = reply["items"]
    # A page cut at the limit may hide a second value of an attribute; such a list proves nothing.
    valid = len(items) < 50 and all(isinstance(i, dict) and isinstance(i.get("attribute_type"), str) and "display_value" in i for i in items)
    return sorted(({k: i[k] for k in ("attribute_type", "display_value")} for i in items), key=lambda i: (i["attribute_type"], str(i["display_value"]))) if valid else None


def documents(identity, attributes, axles):
    """Records nobody has put into the trusted registry: the engine uses them, but never calls them documented."""
    out = []
    if identity and attributes:
        kind, car = identity["kind"], identity["source_modification_id"]
        answer = dict(source="oracle", kind=kind, source_modification_id=car, truncated=False, vehicle_identity_only=True, fitment_verified=False, items=attributes)
        out.append(constructive_profile.document_from_oracle(answer, kind=kind, car_id=car))
    if axles and not any(d.get("axles") for d in out):
        out.append(dict(id=f"warehouse:axles:{axles}", version=1, level="unregistered_record", scope="model", subject={}, title="Кількість осей за класом автомобіля", axles=axles, facts={}))
    return out


# ---------------------------------------------------------------- Data Engine publication -> source package

def _one_row(rows):
    """Rows of one type that differ only in the place named by the source become one binding; no code or place is lost."""
    first = dict(rows[0])
    if len(rows) == 1:
        return first
    ids = list(dict.fromkeys(i for r in rows for i in [r["source_ids"], *r["merged_source_ids"]] if i is not None)); places, codes = {}, {}
    for r in rows:
        stated = r["placement"]
        shown = r["positions"] or ([dict(position=stated["position"], side=stated["side"], mount=stated["mount"], unit=None, evidence=["source_name"], oem=[o["code"] for o in r["oem"]])]
                                   if (stated["position"], stated["side"], stated["mount"]) != ("unknown", "unknown", []) else [])
        for p in shown:
            place = places.setdefault((p["position"], p["side"], tuple(p["mount"]), p["unit"]), dict(p, oem=[]))
            place["oem"] = sorted({*place["oem"], *p["oem"]}); place.setdefault("label_uk", label(place))
        for o in r["oem"]:
            codes.setdefault(o["code"], o)
    name = master()["types"].get(first["canonical_type_id"], {}).get("name", first["name_uk"])
    return dict(first, name_uk=name, source_ids=ids[0] if ids else None, merged_source_ids=ids[1:], sources=[s for s in data_engine.SOURCE_ORDER if any(s in r["sources"] for r in rows)],
                placement=dict(side="unknown", position="unknown", mount=[], status="not_specified"), positions=list(places.values()), quantity=None,
                position_missing=sorted({m for r in rows for m in r["position_missing"]}), unverified=any(r["unverified"] for r in rows), oem=[codes[c] for c in sorted(codes)])


def source_package(base, who):
    """(package, rows outside the Master). ``base`` is a Data Engine contract this server built from its checked sources or the
    owner published for this account, so its records are trusted for this account only; the shared registry is not touched."""
    m = master(); known = set(m["types"]) | set(m["resolve"]); grouped, outside = {}, []
    modification = {k: who[k] for k in ("ktype", "oracle_commercial_id") if k in who}
    for row in base["types"]:
        if row["canonical_type_id"] in known:
            grouped.setdefault(row["canonical_type_id"], []).append(row)
        else:
            outside.append(row)
    bindings = [_one_row(grouped[i]) for i in sorted(grouped)]; records = []
    for b in bindings:
        for s in b["sources"]:
            source, level = SOURCES[s]; market = s == "aleto"
            records.append(dict(source=source, level=level, scope="model" if market else "modification", subject={"model": who["model"]} if market else modification,
                                record=f"data-engine:{base['content_sha256']}:{source}:{b['canonical_type_id']}", type_id=b["canonical_type_id"]))
    sealed = constructive_trust.seal(dict(id="warehouse:data-engine:" + digest(modification)[:16], version=1, subject=modification, created_at=None,
                                          origin=dict(title="Публікація Data Engine цього акаунта", engine=base["engine"], catalogue_sha256=base["content_sha256"]), records=records, bindings=bindings, aliases=base["aliases"]))
    return sealed, outside


def label(p):
    """Words of the Data Engine for a place; the engine gives only its code."""
    axle = next((m for m in p["mount"] if m.startswith("axle_")), None)
    words = [f"вісь {axle[5:]}" if axle else {"front": "переднє", "rear": "заднє"}.get(p["position"]), {"left": "ліве", "right": "праве"}.get(p["side"])]
    words += [w for m in p["mount"] if (w := {"upper": "верхнє", "lower": "нижнє", "inner": "внутрішнє", "outer": "зовнішнє", "lid": "на кришці", "liftgate": "на дверях багажника",
                                              "tailgate": "на відкидному борті", "sliding_door": "зсувні двері"}.get(m))]
    text = " ".join(w for w in words if w)
    return f"{text} {p['unit']}".strip() if p["unit"] and text else text or ("одиночна деталь" if p["unit"] in (None, 1) else f"місце {p['unit']}")


def _keep_observed_places(row, binding):
    """Where the construction names the places, an OEM seen at one place stays with the only place it can mean.

    A place the sources describe in other words is kept as it was stated; it never becomes one more physical part.
    """
    agree = lambda a, b: all("unknown" in (a[k], b[k]) or a[k] == b[k] for k in ("position", "side"))
    for seen in binding["positions"]:
        same = [p for p in row["positions"] if all(p[k] == seen[k] for k in ("position", "side", "mount"))]
        if not seen["oem"] or any(set(seen["oem"]) <= set(p["oem"]) for p in same):
            continue
        fit = same or [p for p in row["positions"] if agree(p, seen)]
        if len(fit) == 1:
            fit[0]["oem"] = sorted({*fit[0]["oem"], *seen["oem"]})
        row["constructive"].setdefault("observed_places", []).append({k: seen[k] for k in ("position", "side", "mount", "oem")})


# ---------------------------------------------------------------- payload

def build(vehicle, identity, *, base=None, attributes=None, answers=None):
    """(payload, report) from known data only; deterministic."""
    who = engine_identity(vehicle, identity); card, axles = vehicle_facts(vehicle, identity)
    if answers:
        who["answers_sha256"] = digest(answers)
    factory = getattr(vehicle, "_vehicle_source", None)
    stated = {path: dict(level="owner_statement", source=vehicle_source.LABEL, record="vehicle_source", value=value) for path, value in vehicle_source.facts(vehicle).items()}
    facts = {**card, **stated, **{path: dict(value=value) for path, value in (answers or {}).items()}}
    trust = constructive_trust.load(); packages, outside = [], []
    if base and {"ktype", "oracle_commercial_id"} & set(who):
        package, outside = source_package(base, who)
        packages = [package]; trust = constructive_trust.extend(trust, packages=[constructive_trust.pin(package)])
    vehicle_ = constructive_profile.compose(who, vin_facts=facts, trust=trust, unregistered=documents(identity, attributes, axles))
    catalogue = generate(vehicle_["profile"], identity=vehicle_["identity"], evidence=vehicle_["evidence"], packages=packages, trust=trust)
    payload = constructive_contract.to_integrated(catalogue, packages, trust)
    if errors := constructive_contract.validate_extension(payload):
        raise ValueError("; ".join(errors[:5]))
    bound = {b["canonical_type_id"]: b for p in packages for b in p["bindings"]}
    for row in payload["types"]:
        if row["canonical_type_id"] in bound:
            _keep_observed_places(row, bound[row["canonical_type_id"]])
        for place in row["positions"]:
            if "constructive" in place:
                place["label_uk"] = label(place)
    for row in outside:                                     # known to the Data Engine, not yet to the Master: kept as a candidate
        payload["types"].append(dict(row, unverified=True, quantity=None, constructive=dict(state="type_in_review", origin="source", proven=False, reliability="not_proven", role=None, unit=None,
                                     decided_by=None, reason=dict(code="type_outside_master", condition=None, facts=[]), clarify=[], consists_of=[])))
    payload["types"].sort(key=lambda t: (t["category"], t["subcategory"], t["name_uk"], t["canonical_type_id"], digest(t["placement"])))
    if factory:
        vehicle_source.enrich(payload, factory, excluded={r["type_id"] for r in catalogue["excluded"]})
    payload["excluded"], payload["unresolved"] = (base["excluded"], base["unresolved"]) if packages else ([], [])
    payload.pop("content_sha256"); payload["content_sha256"] = digest(payload)
    lost = {(t["canonical_type_id"], o["code"]) for t in (base["types"] if packages else ()) for o in t["oem"]} - {(t["canonical_type_id"], o["code"]) for t in payload["types"] for o in t["oem"]}
    if lost:
        raise ValueError(f"{len(lost)} OEM bindings would be lost")
    return payload, dict(conflicts=vehicle_["conflicts"], profile=vehicle_["profile"], catalogue=catalogue)


def validate(payload):
    """A stored constructive payload. Its content was produced here; the hash and the contract prove it was not changed."""
    states = {"constructive", "confirmed", "candidate", "conflict", "supply_form", "not_a_vehicle_part", "type_in_review", "previous_id"}
    if payload.get("extensions") != [constructive_contract.EXTENSION] or any(
            t["constructive"]["state"] not in states or t["constructive"]["proven"] is not (t["constructive"]["state"] in ("constructive", "confirmed"))
            or not t["constructive"]["proven"] and (t["quantity"] is not None or not t["unverified"]) for t in payload["types"]):
        raise ValueError("invalid constructive extension")


def scope_for(vehicle, identity, answers=None):
    """One scope per modification and stated characteristics. Answers about one vehicle never reach another one."""
    who, facts = engine_identity(vehicle, identity), vehicle_facts(vehicle, identity)[0]
    return digest([data_engine.CONTRACT, NAME, who, {k: v["value"] for k, v in facts.items()}, answers or {}])


def expected_profile(vehicle, identity, answers=None):
    return dict(engine_identity(vehicle, identity), **({"answers_sha256": digest(answers)} if answers else {}))


def current(versions):
    """Was the snapshot made by the rules and the registry of this release?"""
    return (versions.get("engine"), versions.get("versions"), (versions.get("trust") or {}).get("registry_sha256")) == (VERSION, _versions(), _registry())


def _versions():
    return master()["version"]


def _registry():
    return constructive_trust.load()["sha256"]


def prepare(db, who, vehicle, identity, envelope, *, answers=None, saved=None):
    """A publication candidate or the saved snapshot; None sends the caller to the established path.

    The Data Engine result is prepared first exactly as before and published next to the constructive one, so both generators
    always have a ready catalogue and a source outage falls back to the last saved evidence. ``saved``: the pin of a vehicle that
    is being refined; only evidence already stored for it is used, without any request.
    """
    from app.services import catalogue_contract as contracts

    account = who.workspace_account_id
    vehicle_source.attach(db, vehicle, identity)
    base = contracts.prepare_sources(db, who, vehicle, identity, envelope) if identity else None
    if base is None and saved and saved.get("sources"):
        base = contracts.stored(db, account, saved["sources"]["scope"], saved["sources"]["content_sha"])
    if identity is None and "kind" not in vehicle_facts(vehicle, identity)[0]:
        return None                                         # nothing tells a car from a truck: the engine would have to guess
    scope = scope_for(vehicle, identity, answers); head = contracts.active(db, account, scope)
    attributes = attributes_of(identity, fetch=saved is None)
    degraded = saved is None and identity is not None and not envelope and (base is None or attributes is None)
    if head and degraded and current(_made_by(head.payload)):
        profile = expected_profile(vehicle, identity, answers)
        contracts.validate(head.payload, profile)
        return contracts.Candidate(scope, head.payload, None, head.content_sha, generator=NAME, profile=profile, base=base, attributes=attributes)
    try:
        payload, report = build(vehicle, identity, base=base.payload if base else None, attributes=attributes, answers=answers)
        profile = expected_profile(vehicle, identity, answers)
        if not any(t["constructive"]["proven"] for t in payload["types"]):
            raise ValueError("no proven types")
        contracts.validate(payload, profile)
    except Exception:
        # A vehicle is never lost because of the new generator: the previous one answers instead.
        logging.getLogger(__name__).warning("Constructive catalogue is not available for this vehicle", exc_info=True)
        return base
    return contracts.Candidate(scope, payload, None, head.content_sha if head else None, generator=NAME, profile=profile,
                               base=base, attributes=attributes, report=report)


def base_of(ready):
    """Data Engine version a constructive catalogue was joined with: kept so that later refinement never loses its OEM."""
    base = getattr(ready, "base", None)
    return dict(scope=base.scope, content_sha=base.content_sha) if base else None


def named(vehicle):
    return [normalized("manufacturer", vehicle.manufacturer), key(vehicle.model)]


def _made_by(payload):
    x = payload["constructive"]
    return dict(engine=x["engine"], versions=x["versions"], trust=x["trust"])


def _construction(vehicle):
    return ((vehicle.dismantling_v3 or {}).get("master_construction_intake") or {}).get("facts")


def known_identity(db, account_id, selection, *, manufacturer, model):
    """The modification this account has already confirmed, for intake while the external directory is unavailable."""
    from app.services.vin_source_directory import maker_key, norm

    stored = Vehicle.dismantling_v3["oracle_vehicle_identity"]
    for row in db.scalars(select(Vehicle).where(Vehicle.account_id == account_id, stored["source_modification_id"].as_integer() == selection.source_modification_id,
                                                stored["kind"].as_string() == selection.kind).order_by(Vehicle.created_at.desc()).limit(20)):
        known = row.dismantling_v3["oracle_vehicle_identity"]
        if (all(known.get(k) == getattr(selection, k) for k in ("manufacturer_id", "model_id")) and norm(known.get("model")) == norm(model)
                and maker_key(row.manufacturer) == maker_key(manufacturer)):
            keep = ("source", "manufacturer_id", "model_id", "source_modification_id", "kind", "model", "modification", "construction_interval")
            return dict({k: known.get(k) for k in keep}, confirmation="user_selected_identity_only", vin_fitment_verified=False, parts_graph_verified=False), known.get("source_attributes") or []
    return None


# ---------------------------------------------------------------- plan rows

def certainty(constructive):
    """confirmed: a source links the type to the modification; constructive: follows from the construction; undetermined: neither.
    None of them says that the part is physically on the vehicle or in stock."""
    if not constructive:
        return None
    return "undetermined" if not constructive["proven"] else "confirmed" if constructive["state"] == "confirmed" else "constructive"


def compact(constructive):
    """What a plan row and a stock card keep; the full reasoning stays in the snapshot."""
    return dict({k: constructive.get(k) for k in ("state", "origin", "proven", "reliability", "decided_by", "clarify", "consists_of")}, certainty=certainty(constructive))


def _touched(db, vehicle):
    """Rows a person has worked with. They are history: refinement never changes or hides them."""
    linked = {i for e in db.execute(select(AssemblyMembership.parent_item_id, AssemblyMembership.child_item_id).where(
        AssemblyMembership.account_id == vehicle.account_id, AssemblyMembership.vehicle_id == vehicle.id)) for i in e}

    def test(r):
        plan = r.plan_v3 or {}
        return bool(r.part_id or r.received_at or r.status != "unchecked" or r.quantity is not None or r.condition or r.assembly_completeness or r.assembly_consumed_operation_id
                    or r.id in linked or plan.get("inspection", "unchecked") != "unchecked" or plan.get("inspection_source") or plan.get("inspection_note")
                    or plan.get("assembly_reference_parent_id") or not r.included and not plan.get("refined_out"))
    return test


def check_answers(answers):
    """Only facts of the closed vocabulary; whether a value fits this vehicle is decided by the engine."""
    facts = constructive_profile._data("facts"); accepted = {i for i, t in master()["types"].items() if t["status"] == "accepted"}
    if len(answers) > MAX_ANSWERS:
        raise HTTPException(422, "Забагато відповідей")
    for path, value in answers.items():
        head, _, rest = path.partition("."); field = rest.partition(".")[2]
        known = (head == "flags" and rest in facts["flags"] and type(value) is bool or head == "components" and rest in accepted and type(value) is bool
                 or head == "axles" and re.fullmatch("[1-9][0-9]?", rest.partition(".")[0]) and (field in facts["axle_features"] and type(value) is bool or field in facts["axle_integers"] and type(value) is int)
                 or path in facts["enums"] and value in facts["enums"][path]["values"] or path in facts["integers"] and type(value) is int
                 or path == "side_doors" and isinstance(value, list) and value and all(isinstance(v, str) and v in facts["side_doors"] for v in value) and len(set(value)) == len(value))
        if not known and value is not None:
            raise HTTPException(422, "Невідома характеристика або значення: " + path[:100])


def selected_modification(vehicle, choice, replace=False):
    """(identity, parts graph) of a modification chosen later for a vehicle added without one.

    ``replace``: an explicit change of the modification by a person (never automatic); the make and model stay.
    """
    from app.services import vin_resolution, vin_source_directory
    from app.services.unified_catalogue import CatalogueAdapter

    if (vehicle.dismantling_v3 or {}).get("oracle_vehicle_identity") and not replace:
        raise HTTPException(409, "Автомобіль уже має обрану модифікацію")
    adapter = CatalogueAdapter()
    source, attributes, _ = vin_source_directory.catalogue_identity(adapter, choice.identity, manufacturer=choice.manufacturer, model=choice.model, year=vehicle.year)
    if (vin_source_directory.maker_key(vehicle.manufacturer) != vin_source_directory.maker_key(choice.manufacturer)
            or vin_resolution.policy.model_relation(vehicle.model, choice.model) != "compatible"):
        raise HTTPException(409, "Марка або модель відрізняється. Спочатку уточніть автомобіль у картці")
    readiness, envelope = vin_resolution.graph_preview(adapter, source)
    if readiness == "identity_mismatch":
        raise HTTPException(409, "Модифікація змінилася. Повторіть вибір")
    return dict(source, source_attributes=attributes, catalogue_readiness=readiness), envelope


def refine(db, who, vehicle, changes, expected, selected=None, envelope=None, replace=False):
    """Rebuild the catalogue of one vehicle after its owner stated more. The caller holds the account and vehicle locks.

    Untouched rows follow the new snapshot, touched rows stay exactly as they are with their own origin, nothing is deleted.
    """
    from app.services import catalogue_contract as contracts
    from app.services.dismantling_plan_v3 import generator_basis
    from app.services.inventory import record, snapshot

    if not enabled():
        raise HTTPException(409, "Уточнення комплектації зараз вимкнено")
    state = dict(vehicle.dismantling_v3 or {}); pin = state.get(contracts.KEY)
    if not pin or pin.get("generator") != NAME:
        raise HTTPException(409, "Автомобіль створено попереднім каталогом; його план не змінюється")
    if pin["content_sha"] != expected:
        raise HTTPException(409, "Каталог автомобіля вже оновлено. Відкрийте картку ще раз")
    identity = state.get("oracle_vehicle_identity")     # envelope: a fresh source plan, so new market evidence is used
    before, replaced = snapshot(vehicle), None
    if selected:
        if identity and not replace:
            raise HTTPException(409, "Автомобіль уже має обрану модифікацію")
        if identity:                                        # an explicit change: the previous choice stays in history
            if identity.get("source_modification_id") == selected[0].get("source_modification_id"):
                raise HTTPException(409, "Цю модифікацію вже обрано")
            replaced = {k: identity.get(k) for k in ("kind", "manufacturer_id", "model_id", "source_modification_id", "modification")}
            state["identity_history"] = [*state.get("identity_history", []), dict(replaced, replaced_at=datetime.now(timezone.utc).isoformat())][-10:]
        identity, envelope = selected
        contracts.carry_characteristics(vehicle, identity.get("source_attributes"))
        state["oracle_vehicle_identity"] = identity = dict(identity, identity_fingerprint=generator_basis(vehicle))
    if not contracts.same_vehicle(vehicle, pin):
        raise HTTPException(409, "Марку або модель змінено. Для іншого автомобіля створіть окрему картку")
    if package := vehicle_source.offered(db, vehicle, identity):      # shared factory data appeared after this vehicle was added
        old = generator_basis(vehicle)
        vehicle_source.complete_card(vehicle, package)
        for name, field in (("oracle_vehicle_identity", "identity_fingerprint"), ("master_construction_intake", "vehicle_basis"), ("global_selection", "identity_fingerprint")):
            if (state.get(name) or {}).get(field) == old:
                state[name] = {**state[name], field: generator_basis(vehicle)}
        identity = state.get("oracle_vehicle_identity")
    check_answers(changes)
    answers = {**(state.get(STATE) or {}).get("answers", {}), **changes}
    answers = {k: (sorted(v) if isinstance(v, list) else v) for k, v in sorted(answers.items()) if v is not None}
    ready = prepare(db, who, vehicle, identity, envelope, answers=answers, saved=pin)
    if not isinstance(ready, contracts.Candidate) or ready.generator != NAME:
        raise HTTPException(409, "Не вдалося перебудувати каталог. Чинний план збережено")
    refused = [c for c in ready.report["conflicts"] if c["fact"] in answers]
    if blocked := [c for c in refused if c["fact"] in changes]:
        raise HTTPException(409, dict(message="Відповідь суперечить даним модифікації або іншій відповіді, її не збережено", facts=[dict(path=c["fact"], reason=c["reason"]) for c in blocked]))
    version = contracts.publish_ready(db, vehicle, ready, identity)
    basis = generator_basis(vehicle); same = version.content_sha == pin["content_sha"] and version.scope == pin["scope"]
    result = dict(content_sha256=version.content_sha, added=0, updated=0, excluded=0, kept=0)
    if same and not selected and pin["basis"] == basis and answers == (state.get(STATE) or {}).get("answers", {}):
        return result
    old = [*pin.get("previous", []), {k: pin[k] for k in ("scope", "content_sha")}]
    previous = [p for i, p in enumerate(old) if p not in old[:i] and p != dict(scope=version.scope, content_sha=version.content_sha)]
    vehicle.dismantling_v3 = {**state, contracts.KEY: contracts.marker(vehicle, version, previous=previous, sources=base_of(ready)), STATE: {**(state.get(STATE) or {}), "answers": answers}}
    touched = _touched(db, vehicle); target = contracts.plan_rows(version); left = dict(target); general = set()
    rows = list(db.scalars(select(DismantlingItem).where(DismantlingItem.account_id == vehicle.account_id, DismantlingItem.vehicle_id == vehicle.id, DismantlingItem.source == contracts.SOURCE)))
    for r in rows:
        fields = left.pop(r.catalog_key, None)
        if touched(r):
            result["kept"] += 1
            origin = r.plan_v3.get(contracts.KEY) or {}
            general.add((origin.get("canonical_type_id"), origin.get("position") is None))
        elif fields is None:
            if r.included:
                r.included = False; r.plan_v3 = {**r.plan_v3, "refined_out": True, "reason": "Не підходить до уточненої комплектації"}; result["excluded"] += 1
        else:
            values = {**fields, "included": True}
            if any(getattr(r, k) != v for k, v in values.items()):
                for k, v in values.items():
                    setattr(r, k, v)
                result["updated"] += 1
    for catalog_key, fields in left.items():
        origin = fields["plan_v3"][contracts.KEY]
        if (origin["canonical_type_id"], origin["position"] is not None) in general:
            continue                                        # the same parts are already handled without (or with) named places
        db.add(DismantlingItem(account_id=vehicle.account_id, vehicle_id=vehicle.id, source=contracts.SOURCE, catalog_key=catalog_key, quantity=None, **fields)); result["added"] += 1
    record(db, vehicle.account_id, vehicle, "catalogue_contract_modification" if replaced else "catalogue_contract_refine",
           "Змінено модифікацію та каталог автомобіля" if replaced else "Уточнено комплектацію та каталог автомобіля", before,
           after_extra=dict(content_sha256=version.content_sha, previous_sha256=pin["content_sha"], changes=result,
                            **({"modification": identity.get("modification"), "previous_modification": replaced.get("modification")} if replaced else {})))
    return result


# ---------------------------------------------------------------- optional questions

CHOICES = {
    "gearbox": dict(manual="механічна", automatic="автомат із гідротрансформатором", dct="робот із двома зчепленнями", amt="робот з одним зчепленням", cvt="варіатор", ecvt="гібридна планетарна", single_speed="редуктор електромобіля"),
    "parking_brake": dict(hand_lever="важіль між сидіннями", foot_pedal="педаль", electric="електрична кнопка", spring="пружинне, вантажівка"), "steering_gear": dict(rack="рейка", box="редуктор"),
    "steering_assist": dict(none="без підсилювача", hydraulic="гідравлічний", electro_hydraulic="електрогідравлічний", electric="електричний"), "wheel_fastening": dict(bolts="болти", studs="шпильки з гайками"),
    "spare_wheel": dict(full_size="повнорозмірне", temporary="докатка", none="немає"), "tpms_type": dict(direct="датчики в колесах", indirect="через ABS"), "sunroof_type": dict(tilt_slide="люк", panoramic="панорама", none="немає"),
    "headlamp_source": dict(halogen="галоген", xenon="ксенон", led="LED"), "side_indicator": dict(mirror="у дзеркалі", fender="у крилі", other="інше місце"), "boot_cover": dict(shelf="полиця", roller="шторка", none="немає"),
    "hvac_control": dict(manual="ручне", automatic="автоматичне"), "rear_closure": dict(none="немає", lid="кришка багажника", liftgate="підіймальні двері", split="розпашні двері", tailgate="відкидний борт"),
    "clutch_actuation": dict(hydraulic="гідравлічний", cable="трос", pneumatic_hydraulic="пневмогідравлічний", none="педалі немає"),
}


@lru_cache(maxsize=None)
def _meaning():
    return json.loads((DATA / "facts.json").read_text(encoding="utf-8"))


def _question(path, answers):
    facts = _meaning(); head, _, rest = path.partition(".")
    if head == "flags":
        return [dict(path=path, label=facts["flags"][rest], kind="yes_no", value=answers.get(path))]
    if path in CHOICES:
        return [dict(path=path, label=facts["enums"][path]["meaning"], kind="choice", choices=[dict(value=k, label=v) for k, v in CHOICES[path].items()], value=answers.get(path))]
    return []


def overview(db, vehicle, payload, *, search=""):
    """Counts by certainty and optional questions. Nothing here has to be answered."""
    from app.services import catalogue_contract as contracts

    state = vehicle.dismantling_v3 or {}; answers = (state.get(STATE) or {}).get("answers", {}); x = payload["constructive"]; profile = {}
    for f in x["facts"]:
        parts = f["fact"].split(".")
        if parts[0] == "axles":
            axles = profile.setdefault("axles", []); n = int(parts[1])
            axles.extend({} for _ in range(n - len(axles)))
            node, parts = axles[n - 1], parts[2:]
        else:
            node = profile
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = f["value"]
    groups = []
    for q in constructive_profile.question_plan(profile)["questions"]:
        fields = _fields(q["facts"], profile, answers) if q["who"] == "користувач" else []
        if fields and len(groups) < 3:
            groups.append(dict(id=q["id"], text=q["text"], settles=q["types_determinable"], fields=fields))
    words = search.casefold().split()
    found = []
    for t in x["unknown_types"] if words else ():
        if all(w in t["name_uk"].casefold() for w in words) and len(found) < 30:
            path = "components." + t["canonical_type_id"]; presence = "presence" in t["clarify"]
            fields = [dict(path=path, label=t["name_uk"], kind="yes_no", value=answers.get(path))] if presence else _fields(t["clarify"], profile, answers)
            if fields:
                found.append(dict(canonical_type_id=t["canonical_type_id"], name_uk=t["name_uk"], fields=fields))
    counts = dict(confirmed=0, constructive=0, undetermined=0)
    for t in payload["types"]:
        counts[certainty(t["constructive"])] += 1
    package = vehicle_source.offered(db, vehicle) if enabled() else None
    return dict(content_sha256=payload["content_sha256"], editable=enabled(), factory_data=dict(label=vehicle_source.LABEL, parts=len(package["parts"])) if package else None, identified=bool(state.get("oracle_vehicle_identity")), counts=counts, possible_more=len(x["unknown_types"]), answers=[dict(path=k, value=v, label=_title(k), value_label=CHOICES.get(k, {}).get(v) if isinstance(v, str) else None) for k, v in answers.items()],
                suggestions=groups, found=found, rows=sum(1 for _ in contracts.plan_rows_of(payload)))


def _fields(paths, profile, answers):
    return [f for path in paths for n in range(len(profile.get("axles") or []) if "*" in path else 1) for f in _axle(path, n + 1, answers)]


def _axle(path, n, answers):
    if "*" not in path:
        return _question(path, answers)
    feature = path.rpartition(".")[2]; text = _meaning()["axle_features"].get(feature)
    return [dict(path=path.replace("*", str(n)), label=f"Вісь {n}: {text}", kind="yes_no", value=answers.get(path.replace("*", str(n))))] if text else []


def _title(path):
    head, _, rest = path.partition("."); facts = _meaning()
    if head == "components":
        return master()["types"][rest]["name"] if rest in master()["types"] else rest
    if head == "axles":
        n, _, feature = rest.partition(".")
        return f"Вісь {n}: " + facts["axle_features"].get(feature, feature)
    return facts["flags"].get(rest) if head == "flags" else (facts["enums"].get(path) or facts["integers"].get(path) or {}).get("meaning", path)


def lock(db, who, vehicle_id):
    """Account first, then the vehicle: the same order as every other publication."""
    from app.services.inventory import owned

    db.scalar(select(Account.id).where(Account.id == who.workspace_account_id).with_for_update())
    return owned(db, Vehicle, vehicle_id, who.workspace_account_id, lock=True, active=True)
