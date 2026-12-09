"""The CRM adds and maintains vehicles of one client workspace with the same server logic as the Warehouse.

Every function here runs inside the signed staff gateway (app.api.control_operations): the caller is a
``StaffScope`` of exactly one workspace, never a customer session. Nothing here spends provider tokens:
the VIN is read from the saved shared VIN data, the workspace VIN import and the free public decoder only.
"""
import importlib.util
import re
from collections import Counter
from urllib.parse import parse_qs

from fastapi import HTTPException, Response
from sqlalchemy import func, select, tuple_

from app.models import DismantlingItem, Vehicle
from app.permissions import require_permission
from app.services.inventory import owned

VIN = re.compile(r"[A-HJ-NPR-Z0-9]{17}")
VEHICLE = re.compile(r"/vehicles/([0-9a-f-]{36})")
CANDIDATES = re.compile(r"/vehicles/([0-9a-f-]{36})/modification-candidates")
HEADERS = ("X-Vin-Context", "X-Vin-Clarifications", "X-Vin-Choice")


def identity(db, scope):
    """What the shared intake components need to know about the acting staff in this workspace."""
    from app.services import constructive_catalogue, master_parts_managed, plan_parts_vin

    return dict(
        id="control-staff", role="PLATFORM_STAFF", workspace_account_id=scope.workspace_account_id,
        permissions=sorted(scope.permissions), catalogue_platform_admin=False,
        construction_intake=master_parts_managed.enabled() or constructive_catalogue.enabled(),
        vin_paid_lookup=False, vin_import_available=_import_module() is not None,
        vin_shared_cache=plan_parts_vin.shared_between_accounts(),
    )


def _import_module():
    """The workspace VIN import (developed on a parallel branch) is used as soon as it is deployed."""
    if importlib.util.find_spec("app.services.vin_cache_import") is None:
        return None
    from app.services import vin_cache_import

    return vin_cache_import


def decode(db, scope, vin):
    """The VIN from saved data only: exact shared factory data, the workspace VIN import, a saved provider
    answer, then the free public decoder. A paid provider request is never made from the CRM."""
    from app.services import plan_parts_vin, vehicle_source
    from app.services.vin_lookup import lookup
    from app.services.vin_resolution import issue_context

    require_permission(scope, "vehicles.create", "catalog.view")
    value = (vin or "").strip().upper()
    if not VIN.fullmatch(value):
        raise HTTPException(422, "VIN має складатися з 17 символів без I, O, Q")
    from app.services.vin_management import local_only, local_decode
    if local_only():
        decoded = local_decode(db, scope, value)
        decoded["paid_lookup"] = "not_used"
        existing = db.scalar(select(Vehicle.id).where(Vehicle.account_id == scope.workspace_account_id,
                                                      func.upper(func.trim(Vehicle.vin)) == value))
        if existing: decoded["existing_vehicle_id"] = existing
        return {**decoded, "resolution_context": issue_context(decoded, scope)}
    plan_parts_vin._lock(db, "vin:" + value)               # the same order as the importer and the paid lookup
    imported, module = None, _import_module()
    if module is not None:
        try:
            imported = module.lookup(db, scope.workspace_account_id, value)
        except module.ImportError:
            raise HTTPException(503, "Збережені характеристики VIN потребують перевірки підтримкою") from None
    factory = vehicle_source.announce(db, value)
    if factory or imported is not None:
        decoded = vehicle_source.vin_report(factory) if factory else imported["report"]
        decoded["plan_parts_identities"] = vehicle_source.directory_identities(factory) if factory else ((imported.get("plan") or {}).get("identities") or [])
        decoded["cached"], decoded["cache_source"] = True, "factory" if factory else "workspace_import"
    else:
        rows = plan_parts_vin.cached_identities(db, value, scope.workspace_account_id)
        decoded = lookup(value, public_only=True)
        for name in ("vehicle", "field_sources", "conflicts", "consistency_issues"):
            decoded.setdefault(name, {})
        decoded["plan_parts_identities"] = rows or []
        decoded["cached"], decoded["cache_source"] = rows is not None, "saved_answer" if rows is not None else "public_only"
        if rows and len({(r["manufacturer"], r["model"]) for r in rows}) == 1:
            for field in ("manufacturer", "model"):
                decoded["vehicle"][field] = rows[0][field]
                decoded["field_sources"][field] = "Plan.Parts"
                decoded["conflicts"].pop(field, None)
                decoded["consistency_issues"].pop(field, None)
    decoded["paid_lookup"] = "not_used"
    if decoded["cache_source"] == "public_only":
        decoded["message"] = ("Збережених даних цього VIN немає; платний запит із CRM не виконується. "
                              "Перевірте відкриті характеристики або оберіть модифікацію з каталогу.")
    existing = db.scalar(select(Vehicle.id).where(Vehicle.account_id == scope.workspace_account_id,
                                                  func.upper(func.trim(Vehicle.vin)) == value))
    if existing:
        decoded["existing_vehicle_id"] = existing
    return {**decoded, "resolution_context": issue_context(decoded, scope)}


def _query(raw):
    values = parse_qs(raw or "", keep_blank_values=True, max_num_fields=20)
    return {k: v[-1] for k, v in values.items()}


def _int(values, name, default=None):
    raw = values.get(name)
    if raw in (None, ""):
        if default is None:
            raise HTTPException(422, "Неповний запит каталогу")
        return default
    if not raw.isdigit() or len(raw) > 12:
        raise HTTPException(422, "Неповний запит каталогу")
    return int(raw)


def _kind(values):
    kind = values.get("kind")
    if kind not in ("passenger", "commercial"):
        raise HTTPException(422, "Неповний запит каталогу")
    return kind


def call(db, scope, method, path, query="", headers=None):
    """One read of the shared intake components, by an allow-list of the Warehouse routes they use."""
    from app.api import dismantling_v3, routes

    headers = {k: str(v) for k, v in (headers or {}).items() if k in HEADERS}
    values, response = _query(query), Response()
    if method == "POST" and path == "/vehicles/vin/decode":
        return decode(db, scope, values.get("vin", ""))
    if method != "GET":
        raise HTTPException(404, "Операція недоступна")
    if path == "/vehicles/vin/resolution":
        maker = values.get("maker") or None
        return routes.vehicle_vin_resolution(
            scope, response, headers.get("X-Vin-Context", ""), headers.get("X-Vin-Clarifications", "{}"),
            maker=maker, model_id=_int(values, "model_id", 0) or None, after=_int(values, "after", 0),
            model_after=_int(values, "model_after", 0))
    if path == "/vehicles/vin/resolution-graph":
        return routes.vehicle_vin_resolution_graph(scope, db, response, headers.get("X-Vin-Context", ""),
                                                   headers.get("X-Vin-Choice", ""), headers.get("X-Vin-Clarifications", "{}"))
    if path == "/vehicles/vin/source-manufacturer-directory":
        return routes.vin_manufacturer_directory(scope, _kind(values), name=values.get("name", "")[:100], after=_int(values, "after", 0))
    if path == "/vehicles/vin/source-models":
        return routes.vin_source_models(scope, manufacturer_id=_int(values, "manufacturer_id"), kind=_kind(values), after=_int(values, "after", 0))
    if path == "/vehicles/vin/source-modifications":
        return routes.vin_source_modifications(scope, model_id=_int(values, "model_id"), kind=_kind(values), after=_int(values, "after", 0))
    if path == "/vehicles/vin/source-graph":
        year = values.get("year")
        return routes.vin_source_graph(scope, db, _kind(values), manufacturer_id=_int(values, "manufacturer_id"),
                                       model_id=_int(values, "model_id"), modification_id=_int(values, "modification_id"),
                                       manufacturer=values.get("manufacturer", "")[:128], model=values.get("model", "")[:128],
                                       year=int(year) if year and year.isdigit() and 1886 <= int(year) <= 2100 else None)
    if match := CANDIDATES.fullmatch(path):
        return dismantling_v3.modification_candidates(match[1], db, scope)
    if match := VEHICLE.fullmatch(path):
        return routes.vehicle_get(match[1], db, scope)
    raise HTTPException(404, "Операція недоступна")


# ---------------------------------------------------------------- statistics of filling

def _pin(vehicle):
    from app.services.catalogue_contract import KEY

    return (vehicle.dismantling_v3 or {}).get(KEY)


def _payload(db, vehicle):
    from app.services import market_evidence

    return market_evidence.pinned_payload(db, vehicle)


def oem_counts(payload):
    confirmed = candidates = 0
    for t in (payload or {}).get("types") or []:
        for e in t.get("oem") or []:
            if isinstance(e, dict) and e.get("status") == "source_linked" and e.get("fitment") == "modification":
                confirmed += 1
            else:
                candidates += 1
    return confirmed, candidates


def market_counts(db, batches):
    from app.models.market_evidence import MarketEvidenceOffer

    if not batches:
        return 0, 0
    keys = [(b.source, b.catalogue) for b in batches]
    row = db.execute(select(func.count(func.distinct(MarketEvidenceOffer.article)),
                            func.count(func.distinct(MarketEvidenceOffer.article)).filter(MarketEvidenceOffer.price_uah.is_not(None)))
                     .where(tuple_(MarketEvidenceOffer.source, MarketEvidenceOffer.catalogue).in_(keys))).one()
    return row[0], row[1]


def vehicle_stats(db, vehicle, cache=None):
    """Counts of one vehicle for the CRM. Reads only; no VIN in the result."""
    from app.services import catalogue_contract, constructive_catalogue, market_evidence

    cache = {} if cache is None else cache
    state = vehicle.dismantling_v3 or {}
    pin, identity = _pin(vehicle), state.get("oracle_vehicle_identity") or {}
    payload = _payload(db, vehicle) if pin else None
    types = (payload or {}).get("types") or []
    key = (vehicle.manufacturer, market_evidence.model_key(vehicle.model), vehicle.year)
    if key not in cache:
        batches = market_evidence.catalogues_for(db, vehicle)
        cache[key] = (batches, *market_counts(db, batches))
    batches, offers, priced = cache[key]
    positions = db.scalar(select(func.count(DismantlingItem.id)).where(
        DismantlingItem.account_id == vehicle.account_id, DismantlingItem.vehicle_id == vehicle.id,
        DismantlingItem.source == catalogue_contract.SOURCE, DismantlingItem.included.is_(True))) or 0
    confirmed, candidates = oem_counts(payload)
    contradicted = bool(identity) and catalogue_contract.contradicted(vehicle)
    collection = sorted({b.collection or "unknown" for b in batches})
    synced = max((b.applied_at or b.received_at for b in batches), default=None)
    reasons = []
    if not pin:
        reasons.append("Каталог ще не сформовано")
    elif pin.get("generator") != constructive_catalogue.NAME:
        reasons.append("Каталог попередньої версії; оновлення через ринкові дані недоступне")
    if not identity:
        reasons.append("Модифікацію не обрано: план складено за характеристиками")
    elif identity.get("catalogue_readiness") == "partial":
        reasons.append("Джерельний каталог модифікації неповний")
    if contradicted:
        reasons.append("Обрана модифікація не збігається з характеристиками VIN або картки")
    if not batches:
        reasons.append("Ринкові оголошення для цієї моделі й року ще не зібрано")
    elif any(c != "completed" for c in collection):
        reasons.append("Ринковий каталог зібрано не повністю")
    return dict(
        id=vehicle.id, manufacturer=vehicle.manufacturer, model=vehicle.model, year=vehicle.year,
        generation=vehicle.generation, engine=vehicle.engine, has_vin=bool(vehicle.vin),
        modification=identity.get("modification"), source_modification_id=identity.get("source_modification_id"),
        catalogue=dict(status=("constructive" if pin and pin.get("generator") == constructive_catalogue.NAME else
                               "legacy" if pin else "none"),
                       readiness=identity.get("catalogue_readiness"), content_sha=(pin or {}).get("content_sha"),
                       types=len(types)),
        positions=positions, market_offers=offers, market_priced=priced,
        new_types=sum(1 for t in types if t.get("market_status") == "candidate"),
        oem_confirmed=confirmed, oem_candidates=candidates, modification_contradicted=contradicted,
        collection=dict(catalogues=[b.catalogue for b in batches], states=collection),
        synced_at=synced, reasons=reasons, complete=not reasons,
    )


def coverage(db, workspace, ids=None, limit=200):
    query = select(Vehicle).where(Vehicle.account_id == workspace, Vehicle.archived.is_(False))
    if ids:
        query = query.where(Vehicle.id.in_([str(i) for i in ids][:200]))
    vehicles = db.scalars(query.order_by(Vehicle.manufacturer, Vehicle.model, Vehicle.year, Vehicle.id).limit(limit)).all()
    cache, rows = {}, []
    for vehicle in vehicles:
        rows.append(vehicle_stats(db, vehicle, cache))
    groups = Counter((r["manufacturer"], r["model"], r["generation"] or "") for r in rows)
    return dict(items=rows, total=len(rows),
                groups=[dict(manufacturer=m, model=mo, generation=g, vehicles=n) for (m, mo, g), n in sorted(groups.items())])


# ---------------------------------------------------------------- change of modification and catalogue refresh

def _changes(db, scope, vehicle_id, *, choice=None, expected=None):
    """Runs the refinement of one vehicle. ``choice``: a new modification. Without it the pinned catalogue is
    rebuilt with the current source plan and market evidence. The caller decides whether to keep the result."""
    from app.services import constructive_catalogue as constructive, market_evidence, vin_resolution
    from app.services.unified_catalogue import CatalogueAdapter

    vehicle = owned(db, Vehicle, vehicle_id, scope.workspace_account_id, active=True)
    pin, identity = _pin(vehicle), (vehicle.dismantling_v3 or {}).get("oracle_vehicle_identity")
    if not pin or pin.get("generator") != constructive.NAME:
        raise HTTPException(409, "Каталог цього авто створено попередньою версією; зміни недоступні")
    if expected and pin["content_sha"] != expected:
        raise HTTPException(409, "Каталог автомобіля вже оновлено. Перегляньте зміни ще раз")
    selected = envelope = None
    if choice is not None:
        selected = constructive.selected_modification(vehicle, choice, replace=True)
    else:
        if not identity:
            raise HTTPException(409, "Оберіть модифікацію автомобіля перед оновленням каталогу")
        _, envelope = vin_resolution.graph_preview(CatalogueAdapter(), identity)
        if not envelope:
            raise HTTPException(503, "Джерельний каталог недоступний. Збережений план не змінено")
    vehicle = constructive.lock(db, scope, vehicle_id)
    db.refresh(vehicle)
    before = vehicle_stats(db, vehicle)
    result = constructive.refine(db, scope, vehicle, {}, pin["content_sha"], selected=selected, envelope=envelope, replace=choice is not None)
    after = vehicle_stats(db, vehicle)
    return dict(result, before=before, after=after, market_offers=len(market_evidence.offers_for(db, vehicle)),
                previous_modification=(identity or {}).get("modification"),
                modification=((vehicle.dismantling_v3 or {}).get("oracle_vehicle_identity") or {}).get("modification"))


def preview(db, scope, vehicle_id, choice=None):
    """What a change would do. Everything runs in a savepoint that is rolled back: nothing is saved."""
    savepoint = db.begin_nested()
    try:
        result = _changes(db, scope, vehicle_id, choice=choice)
        expected = result["before"]["catalogue"]["content_sha"]
    finally:
        savepoint.rollback()
    return dict(result, expected=expected, preview=True)


def apply(db, scope, vehicle_id, expected, choice=None):
    return dict(_changes(db, scope, vehicle_id, choice=choice, expected=expected), preview=False)
