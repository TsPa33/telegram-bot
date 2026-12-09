"""Consume Data Engine publications. The publisher and stock ledger are independent."""
import json
import os
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select

from app.models import Account, AletoApplication, AletoModel, AletoOffer, AletoTaxonomy
from app.models import CatalogueContractHead, CatalogueContractSnapshot, DismantlingItem, Vehicle
from app.services import aleto_evidence, data_engine, vehicle_source
from app.services.catalogue_format import digest
from app.services.inventory import record, snapshot
from app.services.vin_resolution_policy import normalized

SOURCE = data_engine.CONTRACT
KEY = "catalogue_contract"
MAX_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class Candidate:
    scope: str
    payload: dict
    source_sha: str | None
    expected_active: str | None
    generator: str = "data_engine"
    profile: dict | None = None
    base: object = None                 # Data Engine publication a constructive catalogue was joined with
    attributes: list | None = None
    report: dict | None = None

    @property
    def content_sha(self):
        return self.payload["content_sha256"]


def enabled():
    return os.getenv("WAREHOUSE_DATA_ENGINE_ENABLED", "false").lower() == "true"


def profile_for(vehicle, identity):
    profile = {"ktype": identity["source_modification_id"]}
    for key, field in (("fuel", "fuel_type"), ("drive", "drive_type"), ("transmission", "transmission"), ("year", "year")):
        value = normalized(field, getattr(vehicle, field, None))
        if value is not None:
            profile[key] = value.casefold() if isinstance(value, str) else value
    return profile


def scope_for(vehicle, identity):
    return digest([SOURCE, identity["kind"], identity["manufacturer_id"], identity["model_id"], profile_for(vehicle, identity)])


def validate(payload, profile):
    try:
        arrays = ("types", "aliases", "excluded", "unresolved")
        if not isinstance(payload, dict) or any(not isinstance(payload.get(key), list) for key in arrays):
            raise ValueError
        if not payload["types"] or len(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()) > MAX_BYTES:
            raise ValueError
        actual = payload["vehicle_profile"]
        if not isinstance(actual, dict) or any(actual.get(key) != value for key, value in profile.items()):
            raise HTTPException(409, "Профіль каталогу не відповідає підтвердженій модифікації")
        from app.services import constructive_catalogue as constructive

        built_here = isinstance(payload.get("engine"), str) and payload["engine"].startswith(constructive.FAMILY)
        if not built_here and payload.get("engine") != data_engine.VERSION or data_engine.validate_contract(payload):
            raise ValueError
        if built_here:
            constructive.validate(payload)
        for row in payload["types"]:
            UUID(row["canonical_type_id"])
            if any(not isinstance(row[key], str) or not row[key].strip() or len(row[key]) > limit
                   for key, limit in (("name_uk", 200), ("category", 100), ("subcategory", 100))):
                raise ValueError
            if row["kind"] not in ("part", "kit") or (
                row["source_ids"] is not None and (type(row["source_ids"]) is not int or row["source_ids"] <= 0)
            ):
                raise ValueError
            if (not isinstance(row["merged_source_ids"], list)
                or any(type(value) is not int or value <= 0 for value in row["merged_source_ids"])
                or not isinstance(row["sources"], list)
                or set(row["sources"]) - {"oracle", "plan.parts", "aleto", vehicle_source.SOURCE}
                or not isinstance(row["source_category"], str)
                or (row["quantity"] is not None and type(row["quantity"]) is not int)
            ):
                raise ValueError
            for position in row["positions"]:
                if not isinstance(position["label_uk"], str) or not position["label_uk"].strip():
                    raise ValueError
            for item in row["oem"]:
                if item["status"] == "source_linked" and not {"oracle", vehicle_source.SOURCE} & {item["source"], *item.get("also_from", [])}:
                    raise ValueError
    except (TypeError, KeyError, ValueError, AttributeError, OverflowError):
        raise HTTPException(422, "Некоректний контракт каталогу або контрольна сума") from None


def stored(db, account_id, scope, content_sha):
    return db.scalar(select(CatalogueContractSnapshot).where(
        CatalogueContractSnapshot.account_id == account_id, CatalogueContractSnapshot.scope == scope,
        CatalogueContractSnapshot.content_sha == content_sha,
    ))


def active(db, account_id, scope):
    head = db.get(CatalogueContractHead, (account_id, scope), populate_existing=True)
    return stored(db, account_id, scope, head.content_sha) if head else None


def publish(db, account_id, candidate, profile):
    validate(candidate.payload, profile)
    db.scalar(select(Account.id).where(Account.id == account_id).with_for_update())
    head = db.get(CatalogueContractHead, (account_id, candidate.scope), populate_existing=True)
    content_sha = candidate.payload["content_sha256"]
    existing = stored(db, account_id, candidate.scope, content_sha)
    if existing:
        # A retry of a historical publication cannot undo an explicit rollback.
        return existing, False
    if (head.content_sha if head else None) != candidate.expected_active:
        raise HTTPException(409, "Активний каталог змінився. Повторіть перевірку")
    version = CatalogueContractSnapshot(account_id=account_id, scope=candidate.scope, content_sha=content_sha,
                                        source_sha=candidate.source_sha, payload=candidate.payload)
    db.add(version)
    db.flush()
    if head:
        head.content_sha = content_sha
    else:
        db.add(CatalogueContractHead(account_id=account_id, scope=candidate.scope, content_sha=content_sha))
    db.flush()
    return version, True


def activate(db, account_id, scope, target_sha, expected_sha):
    db.scalar(select(Account.id).where(Account.id == account_id).with_for_update())
    head = db.get(CatalogueContractHead, (account_id, scope), populate_existing=True)
    target = stored(db, account_id, scope, target_sha)
    if not target:
        raise HTTPException(404, "Версію каталогу не знайдено для цього профілю")
    if head and head.content_sha == target_sha:
        return target
    if not head or head.content_sha != expected_sha:
        raise HTTPException(409, "Активний каталог змінився. Повторіть перевірку")
    head.content_sha = target_sha
    return target


def cached_plan_parts(db, who, ktype):
    from app.services.plan_parts import PlanPartsClient, PlanPartsError
    from app.services.plan_parts_persistence import ResponseStore

    try:
        rows = PlanPartsClient(store=ResponseStore(db, who)).recover_categories(who.workspace_account_id, ktype)
    except PlanPartsError:
        return []
    return [row.model_dump() for row in rows]


def saved_aleto(db, account_id, vehicle):
    """Market offers of the vehicle's model line and generation: the account's imported package and the shared evidence
    the Data Studio collects (market_evidence). Model names are compared by model line ("XC60 II (246)" == "XC60"),
    generations by years. Read evidence only."""
    from app.services import market_evidence

    key = market_evidence.model_key(vehicle.model)
    offers = db.execute(
        select(AletoOffer.id, AletoOffer.source_article, AletoOffer.title, AletoOffer.oem, AletoOffer.condition, AletoModel.model,
               AletoTaxonomy.raw_category, AletoTaxonomy.raw_subcategory)
        .join(AletoApplication, (AletoApplication.offer_id == AletoOffer.id) & (AletoApplication.account_id == account_id))
        .join(AletoModel, (AletoModel.id == AletoApplication.model_id) & (AletoModel.account_id == account_id))
        .outerjoin(AletoTaxonomy, (AletoTaxonomy.offer_id == AletoOffer.id) &
                   (AletoTaxonomy.model_id == AletoModel.id) & (AletoTaxonomy.account_id == account_id))
        .where(AletoOffer.account_id == account_id, func.lower(AletoModel.manufacturer) == vehicle.manufacturer.lower())
        .order_by(AletoOffer.source_article, AletoTaxonomy.raw_category, AletoTaxonomy.raw_subcategory)
    )
    grouped = {}
    for item in offers:
        if market_evidence.model_key(item.model) != key:
            continue
        row = grouped.setdefault(item.source_article, dict(article=item.source_article, title=item.title, oem=item.oem,
                                                           condition=item.condition, paths=[]))
        if item.raw_category and (item.raw_category, item.raw_subcategory or "") not in row["paths"]:
            row["paths"].append((item.raw_category, item.raw_subcategory or ""))
    for o in market_evidence.offers_for(db, vehicle):
        grouped.setdefault(o["article"], dict(article=o["article"], title=o["title"], oem=o["oem"], condition=o["condition"], paths=list(o["paths"])))
    return [grouped[a] for a in sorted(grouped)]


def build_from_sources(envelope, parts, market, vehicle, profile):
    from app.services.master_parts_reconciliation import linked_offers

    graph = linked_offers(envelope)
    oracle = [
        {**row, "oem": [code for offer in graph.get(row["product_id"], []) for code in offer["oem_numbers"]]}
        for row in envelope["payload"]["categories"]
    ]
    catalogue = data_engine.build_catalogue(parts, oracle, profile=profile)
    if market:
        names = dict(manufacturer=vehicle.manufacturer, model=vehicle.model)
        types = data_engine.types_by_source_id(catalogue)
        additions, _ = aleto_evidence.select_additions(market, types, profile, include_candidates=True, **names)
        wider = data_engine.build_catalogue(parts, oracle, profile=profile, additions=additions)
        evidence, _ = aleto_evidence.collect(market, types, profile,
                                             rows=[row for row in wider["included"] if "duplicate_of" not in row], **names)
        catalogue = data_engine.build_catalogue(parts, oracle, evidence, profile, additions)
    return data_engine.contract(catalogue)


def prepare(db, who, vehicle, identity, envelope):
    """One way to form a catalogue for VIN, manual and catalogue intake; the feature flag picks the generator."""
    from app.services import constructive_catalogue as constructive

    if constructive.enabled():
        return constructive.prepare(db, who, vehicle, identity, envelope)
    return prepare_sources(db, who, vehicle, identity, envelope) if identity else None


def prepare_sources(db, who, vehicle, identity, envelope):
    profile = profile_for(vehicle, identity)
    scope = scope_for(vehicle, identity)
    current = active(db, who.workspace_account_id, scope)
    source_sha = envelope["payload"].get("source_snapshot_sha") if envelope else None
    market = saved_aleto(db, who.workspace_account_id, vehicle) if envelope else []
    if source_sha and market:
        # New market evidence makes the saved catalogue stale the same way a new source snapshot does.
        from app.services.market_evidence import fingerprint
        source_sha = digest([source_sha, fingerprint(market)])
    if current and (not source_sha or current.source_sha in (None, source_sha)):
        validate(current.payload, profile)
        return current
    if not envelope:
        return None
    try:
        payload = build_from_sources(envelope, cached_plan_parts(db, who, profile["ktype"]), market, vehicle, profile)
        validate(payload, profile)
    except (ValueError, TypeError, KeyError, HTTPException):
        if current:
            validate(current.payload, profile)
            return current
        # The caller can still use the existing explicitly marked source/base plan.
        return None
    return Candidate(scope, payload, source_sha, current.content_sha if current else None)


def source_token(ready):
    """What a preview promises: the same source evidence. Characteristics typed later may still change the catalogue."""
    extension = ready.payload.get("constructive")
    if not extension:
        return ready.source_sha or ready.content_sha
    if base := getattr(ready, "base", None):
        return base.source_sha or base.content_sha          # the same token as the previous generator gives
    sources = extension.get("sources")
    return sources[0]["origin"]["catalogue_sha256"] if sources else digest([extension["engine"], extension["versions"]])


def publish_ready(db, vehicle, ready, identity):
    """Publish a prepared candidate (and the Data Engine result it was joined with); return the version new donors use."""
    if not isinstance(ready, Candidate):
        return active(db, vehicle.account_id, ready.scope)
    if isinstance(ready.base, Candidate):
        publish_ready(db, vehicle, ready.base, identity)
    _, published = publish(db, vehicle.account_id, ready, ready.profile or profile_for(vehicle, identity))
    if published:
        record(db, vehicle.account_id, vehicle, "catalogue_contract_publish", "Опубліковано каталог Data Engine", snapshot(vehicle),
               after_extra={"content_sha256": ready.content_sha, "previous_sha256": ready.expected_active})
    return active(db, vehicle.account_id, ready.scope)


def vehicle_scope(vehicle):
    """Scope whose active version the next donor with the same profile gets."""
    from app.services import constructive_catalogue as constructive

    state = vehicle.dismantling_v3 or {}
    identity = state.get("oracle_vehicle_identity")
    if constructive.enabled():
        return constructive.scope_for(vehicle, identity, (state.get(constructive.STATE) or {}).get("answers"))
    return scope_for(vehicle, identity) if identity else None


def marker(vehicle, version, previous=(), sources=None):
    from app.services import constructive_catalogue as constructive
    from app.services.dismantling_plan_v3 import generator_basis

    pin = {"scope": version.scope, "content_sha": version.content_sha, "basis": generator_basis(vehicle)}
    if version.payload["engine"].startswith(constructive.FAMILY):
        pin.update(generator=constructive.NAME, named=constructive.named(vehicle), previous=list(previous), sources=sources)
    if saved := version.payload.get(vehicle_source.KEY):
        pin[vehicle_source.KEY] = saved["sha256"]
    return pin


def same_vehicle(vehicle, pinned):
    """Is the pinned catalogue still about this vehicle?

    Wording and later details of the card ("Бензиновий двигун" -> "Бензин", a gearbox entered afterwards) do not make it another
    vehicle. Another manufacturer or model does.
    """
    from app.services import constructive_catalogue as constructive
    from app.services.dismantling_plan_v3 import generator_basis
    from app.services.vin_resolution_policy import model_relation

    if pinned["basis"] == generator_basis(vehicle):
        return True
    stated, now_named = pinned.get("named"), constructive.named(vehicle)
    if stated and (stated == now_named or stated[0] != now_named[0]):
        return stated == now_named
    identity = (vehicle.dismantling_v3 or {}).get("oracle_vehicle_identity") or {}
    return bool(identity.get("model")) and model_relation(vehicle.model, identity["model"]) == "compatible"


def contradicted(vehicle):
    """The card or the VIN states something else than the chosen modification: its OEM numbers are not proven for this vehicle."""
    from app.services.vin_resolution_policy import equivalent, source_specs

    identity = (vehicle.dismantling_v3 or {}).get("oracle_vehicle_identity") or {}
    reported = (vehicle.vin_details or {}).get("provider_identities") or []
    if identity and reported and identity.get("source_modification_id") not in {row["source_modification_id"] for row in reported}:
        return True
    for field, values in source_specs(identity.get("source_attributes") or []).items():
        stated = normalized(field, getattr(vehicle, field)) if field in CARRIED else None
        if stated is not None and not any(equivalent(field, stated, value) for value in values):
            return True
    return False


def pinned_for(vehicle, row):
    pinned = (vehicle.dismantling_v3 or {}).get(KEY)
    origin = (row.plan_v3 or {}).get(KEY)
    if not pinned or not origin or not same_vehicle(vehicle, pinned):
        return False
    # A row a person had already checked keeps the version it came from after the vehicle was refined.
    return any(version["content_sha"] == origin["content_sha"] and version["scope"] == origin["scope"]
               for version in (pinned, *pinned.get("previous", ())))


def plan_rows_of(payload):
    """(catalogue key, type, position) of every plan row a payload gives."""
    for item in payload["types"]:
        placement = item["placement"]
        for position in item["positions"] or [None]:
            yield digest([item["canonical_type_id"], placement["side"], placement["position"], placement["mount"],
                          [position[k] for k in ("position", "side", "mount", "unit")] if position else None]), item, position


def plan_rows(version):
    """{catalogue key: columns of a plan row}. Quantity and stock are always entered by a person."""
    from app.services.constructive_catalogue import compact

    rows = {}
    for key, item, position in plan_rows_of(version.payload):
        origin = {"scope": version.scope, "content_sha": version.content_sha, "canonical_type_id": item["canonical_type_id"],
                  "name_uk": item["name_uk"], "category": item["category"], "subcategory": item["subcategory"],
                  "placement": item["placement"], "position": position, "quantity": item["quantity"],
                  "source_ids": item["source_ids"], "merged_source_ids": item["merged_source_ids"],
                  "sources": item["sources"], "source_category": item["source_category"],
                  "oem": vehicle_source.row_oem(item, position), "applicability_detail": item["applicability_detail"],
                  **({"constructive": compact(item["constructive"])} if "constructive" in item else {})}
        rows[key] = dict(name=item["name_uk"], category_key=digest(item["category"]), category_name=item["category"],
                         subcategory_key=digest(item["subcategory"]), subcategory_name=item["subcategory"],
                         position=(position["label_uk"][:100] if position else ""),
                         plan_v3={KEY: origin, "canonical_part_type_id": item["canonical_type_id"], "inspection": "unchecked"})
    return rows


def attach(db, vehicle, version, sources=None):
    before = snapshot(vehicle)
    if (vehicle.dismantling_v3 or {}).get(KEY):
        raise HTTPException(409, "Автомобіль вже має закріплений каталог")
    if db.scalar(select(DismantlingItem.id).where(DismantlingItem.vehicle_id == vehicle.id).limit(1)):
        raise HTTPException(409, "Автомобіль вже має план. Збережіть його історію")
    vehicle.dismantling_v3 = {**(vehicle.dismantling_v3 or {}), KEY: marker(vehicle, version, sources=sources)}
    for key, fields in plan_rows(version).items():
        db.add(DismantlingItem(account_id=vehicle.account_id, vehicle_id=vehicle.id, source=SOURCE, catalog_key=key,
                               quantity=None, **fields))
    record(db, vehicle.account_id, vehicle, "catalogue_contract_pin", "Закріплено каталог Data Engine", before)


LABELS = {"fuel_type": {"diesel": "Дизель", "petrol": "Бензин", "electric": "Електро", "hybrid": "Гібрид"},
          "transmission": {"manual": "Механічна", "automatic": "Автоматична"}}


def card_label(field, value, label):
    """The word of the card for a value of the directory, whatever language the directory states it in.

    A precise gearbox name stays as it is: "8-ступенева автоматична" says more than its class."""
    from app.services.vin_resolution_policy import key

    words = LABELS.get(field, {})
    plain = field == "fuel_type" or key(label) in ("manual", "automatic", "manualtransmission", "automatictransmission")
    return words[value] if plain and value in words else str(label).strip()


CARRIED = ("fuel_type", "transmission", "drive_type", "engine_code", "engine_displacement_l")


def carry_characteristics(vehicle, attributes):
    """Put what the chosen modification states into the empty fields of the card, in the words the card uses.

    A field the user or the VIN has filled is never replaced, and a source that gives two values fills nothing.
    """
    from app.services.vin_resolution_policy import source_specs

    for field, values in source_specs(attributes or []).items():
        value, label = next(iter(values.items()))
        present = getattr(vehicle, field) if field in CARRIED else True
        if field == "engine_displacement_l":
            if present is None and 0.05 <= value <= 99.9:
                vehicle.engine_displacement_l = Decimal(str(value)).quantize(Decimal("0.1"), ROUND_HALF_UP)
        elif not present or present == label:
            text = value if field == "drive_type" else card_label(field, value, label)
            if len(text) <= Vehicle.__table__.c[field].type.length and normalized(field, text) == value:
                setattr(vehicle, field, text)


def _carry_at_intake(vehicle, attributes):
    """The plan is already prepared: the card may gain only facts that leave its catalogue scope as it is."""
    from app.services.dismantling_plan_v3 import generator_basis

    old, scope, before = generator_basis(vehicle), vehicle_scope(vehicle), {field: getattr(vehicle, field) for field in CARRIED}
    carry_characteristics(vehicle, attributes)
    if vehicle_scope(vehicle) != scope:
        for field, value in before.items():
            setattr(vehicle, field, value)
        carry_characteristics(vehicle, [a for a in attributes if normalized_attribute(a) in ("engine_code", "engine_displacement_l")])
    vehicle_source.fill_card(vehicle)
    state, new = dict(vehicle.dismantling_v3 or {}), generator_basis(vehicle)
    for name, field in (("oracle_vehicle_identity", "identity_fingerprint"), ("master_construction_intake", "vehicle_basis")):
        if (state.get(name) or {}).get(field) == old:
            state[name] = {**state[name], field: new}
    vehicle.dismantling_v3 = state


def normalized_attribute(attribute):
    from app.services.vin_resolution_policy import source_specs

    return next(iter(source_specs([attribute])), None)


def publish_and_attach(db, vehicle, ready, identity):
    from app.services import constructive_catalogue as constructive

    version = publish_ready(db, vehicle, ready, identity)
    if identity:
        vehicle_source.attach(db, vehicle, identity)
        _carry_at_intake(vehicle, identity.get("source_attributes") or getattr(ready, "attributes", None) or [])
    attach(db, vehicle, version, sources=constructive.base_of(ready))
    if isinstance(ready, Candidate) and ready.attributes and identity and not identity.get("source_attributes"):
        state = vehicle.dismantling_v3
        vehicle.dismantling_v3 = {**state, "oracle_vehicle_identity": {**state["oracle_vehicle_identity"], "source_attributes": ready.attributes}}
    return version


def receive_origin(part, origin, vehicle=None):
    part.catalogue_origin = origin
    if part.oem_number or vehicle is not None and contradicted(vehicle):
        return
    if exact := vehicle_source.exact_oem(origin):
        part.oem_number = exact
        part.oem_provenance = {"source": SOURCE, "status": "source_linked", "evidence": vehicle_source.SOURCE, "physical_number_confirmed_by_user": False}
        return
    candidates = [item for item in origin["oem"] if item["status"] == "source_linked"
                  and item["fitment"] == "modification"
                  and (item["scope"] == "type_only" or origin["position"] is None)]
    if len(candidates) == 1:
        part.oem_number = candidates[0]["code"]
        part.oem_provenance = {"source": SOURCE, "status": "source_linked", "physical_number_confirmed_by_user": False}
