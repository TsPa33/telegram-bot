"""Constructive Engine in Warehouse: intake, snapshots, refinement, stock and rollback on disposable PostgreSQL.

Vehicles come from the public registry of the engine and synthetic Oracle answers. Checks with captured Oracle graphs and the
owner's control export run only where those private files are supplied through the environment.
"""
import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine
from app.main import app
from app.models import CatalogueContractHead, CatalogueContractSnapshot, DismantlingItem, Operation, Part, Vehicle
from app.services import catalogue_contract, constructive_catalogue as constructive, data_engine, vin_lookup
from app.services.constructive_engine import VERSION, master
from conftest import signup
from test_catalogue_contract_release import catalogue, contract_url, identity_donor, receive_and_sell, response, revise, source  # noqa: F401
from test_stage13_vin_resolution import MAKE, ORACLE, VIN, decoded

CAPTURES = os.environ.get("WAREHOUSE_ORACLE_CAPTURES")
CONTROL = os.environ.get("WAREHOUSE_CONTROL_CATALOGUE")
private = pytest.mark.skipif(not CAPTURES, reason="Captured Oracle answers are supplied only for isolated acceptance")


@pytest.fixture
def new(source, monkeypatch):
    monkeypatch.setenv("WAREHOUSE_CATALOGUE_GENERATOR", "constructive")
    return source


def old_generator(monkeypatch):
    monkeypatch.setenv("WAREHOUSE_CATALOGUE_GENERATOR", "data_engine")


def manual(client, **fields):
    return response(client.post("/api/v1/vehicles", json={"vin_intake_mode": "manual", **fields}), 201)


def plan(client, donor):
    return response(client.get(f'/api/v1/vehicles/{donor["id"]}/dismantling-v3'))


def refinement(client, donor, **params):
    return response(client.get(f'/api/v1/vehicles/{donor["id"]}/catalogue-refinement', params=params))


def refine(client, donor, answers, expected=None, status=200):
    expected = expected or refinement(client, donor)["content_sha256"]
    return response(client.post(f'/api/v1/vehicles/{donor["id"]}/catalogue-refinement', json={"expected": expected, "answers": answers}), status)


def directory(source, maker_id, maker, model_id, model, car_id=None, attributes=(), kind="passenger", interval="01.2000 -"):
    source.makers[kind] = [{"id": maker_id, "name": maker}]
    source.models = [{"id": model_id, "name": model, "construction_interval": interval}]
    source.variants = {model_id: [{"id": car_id, "model_id": model_id, "name": "M", "construction_interval": interval}]} if car_id else {}
    source.attributes = {car_id: list(attributes)} if car_id else {}


def names(payload, *, proven=None):
    return {t["name_uk"] for t in payload["types"] if proven is None or t["constructive"]["proven"] is proven}


# ---------------------------------------------------------------- flag and one mechanism

def test_flag_is_off_by_default_and_needs_the_data_engine(monkeypatch):
    monkeypatch.delenv("WAREHOUSE_CATALOGUE_GENERATOR", raising=False)
    monkeypatch.setenv("WAREHOUSE_DATA_ENGINE_ENABLED", "true")
    assert not constructive.enabled()
    monkeypatch.setenv("WAREHOUSE_CATALOGUE_GENERATOR", "constructive")
    assert constructive.enabled()
    monkeypatch.setenv("WAREHOUSE_DATA_ENGINE_ENABLED", "false")
    assert not constructive.enabled()


def test_vin_manual_and_catalogue_intake_use_one_generator(logged, new):
    donor = identity_donor(logged)
    first = catalogue(logged, donor)
    payload = first["pinned"]
    assert payload["engine"] == VERSION and first["generator"] == "constructive" and first["active"] == payload["content_sha256"]
    assert data_engine.validate_contract(payload) == []
    by_id = {t["canonical_type_id"]: t for t in payload["types"]}
    oil = next(t for t in by_id.values() if t["source_ids"] == "PRD_7" or t["name_uk"] == "Масляний фільтр")
    assert [o["code"] for o in oil["oem"]] == ["FIXOEM7"] and oil["constructive"]["state"] == "confirmed"
    assert len(payload["types"]) > 30, "construction gives more than the two linked types"
    # An equal modification, profile and evidence give one and the same snapshot for every way of intake.
    assert catalogue(logged, identity_donor(logged, "manual"))["pinned"]["content_sha256"] == payload["content_sha256"]
    headers = {"X-Vin-Context": response(logged.post("/api/v1/vehicles/vin/decode", params={"vin": VIN}))["resolution_context"]}
    headers["X-Vin-Choice"] = response(logged.get("/api/v1/vehicles/vin/resolution", headers=headers))["automatic"]
    graph = response(logged.get("/api/v1/vehicles/vin/resolution-graph", headers=headers))
    exact = response(logged.post("/api/v1/vehicles", json=dict(
        manufacturer=MAKE, model="3 Series", year=2015, vin=VIN,
        vin_resolution={"context": headers["X-Vin-Context"], "choice": headers["X-Vin-Choice"], "graph_sha": graph["source_snapshot_sha"]})), 201)
    by_vin = catalogue(logged, exact)["pinned"]
    assert by_vin["engine"] == VERSION
    assert {t["canonical_type_id"] for t in by_vin["types"] if t["oem"]} == {t["canonical_type_id"] for t in payload["types"] if t["oem"]}


def test_modification_without_parts_is_not_refused_when_its_profile_is_known(logged, new):
    directory(new, 1, "BMW", 9831, "3 Sedan (F30)", 12470, [("Body Type", "Saloon"), ("Fuel Type", "Petrol")])
    new.graph_status = "unavailable"
    donor = identity_donor(logged, manufacturer="BMW", model="3 Sedan (F30)", year=2013,
                           source_identity=dict(kind="passenger", confirmed=True, manufacturer_id=1, model_id=9831, source_modification_id=12470))
    payload = catalogue(logged, donor)["pinned"]
    assert payload["engine"] == VERSION and sum(t["constructive"]["proven"] for t in payload["types"]) > 150
    assert not any(t["oem"] for t in payload["types"])


def test_intake_while_every_external_source_is_unavailable(logged, new):
    directory(new, 1, "BMW", 9831, "3 Sedan (F30)", 12470, [("Body Type", "Saloon"), ("Fuel Type", "Petrol")])
    request = dict(manufacturer="BMW", model="3 Sedan (F30)", year=2013,
                   source_identity=dict(kind="passenger", confirmed=True, manufacturer_id=1, model_id=9831, source_modification_id=12470))
    known = catalogue(logged, identity_donor(logged, **request))["pinned"]
    new.outage = {"manufacturers", "manufacturer-directory", "models", "modifications", "attributes", "source-graph"}
    new.graph_status = "unavailable"
    again = identity_donor(logged, **request)                       # the same modification again: the saved identity and snapshot
    assert catalogue(logged, again)["pinned"] == known
    typed = manual(logged, manufacturer="BMW", model="328i", year=2013, ktype=12470)
    assert sum(t["constructive"]["proven"] for t in catalogue(logged, typed)["pinned"]["types"]) > 150
    with TestClient(app) as other:                                  # another account has never confirmed this modification
        signup(other, email="other@example.test")
        assert other.post("/api/v1/vehicles", json={"vin_intake_mode": "catalogue", **request,
                          "source_identity": request["source_identity"]}).status_code == 503


def test_engine_failure_falls_back_to_the_previous_generator(logged, new, monkeypatch):
    monkeypatch.setattr(constructive, "generate", lambda *a, **k: 1 / 0)
    payload = catalogue(logged, identity_donor(logged))["pinned"]
    assert payload["engine"] == data_engine.VERSION
    plain = manual(logged, manufacturer="Test", model="One", construction={"kind": "passenger"})
    assert "catalogue_contract" not in (plain["dismantling_v3"] or {})


def test_nothing_is_guessed_without_the_vehicle_class(logged, new):
    donor = manual(logged, manufacturer="Test", model="One")
    assert "catalogue_contract" not in (donor["dismantling_v3"] or {})


# ---------------------------------------------------------------- vehicles known to the registry, without any OEM

DIESEL = dict(manufacturer="Test", model="Universal", year=2012, fuel_type="Diesel", transmission="Manual", drive_type="FWD",
              construction={"kind": "passenger", "body": "hatch", "side_doors": 4})


@pytest.mark.parametrize("maker,model_id,model,year,expected,absent", [
    ("NISSAN", 9010, "LEAF", 2013, 120, {"Свічка запалювання", "Масляний фільтр"}),
    ("RENAULT", 11232, "CAPTUR I", 2014, 60, set()),
    ("SKODA", 11195, "OCTAVIA III", 2014, 60, set()),
])
def test_models_of_the_registry(logged, new, maker, model_id, model, year, expected, absent):
    directory(new, 5, maker, model_id, model)
    donor = response(logged.post("/api/v1/vehicles", json={
        "vin_intake_mode": "catalogue", "manufacturer": maker, "model": model, "year": year,
        "catalogue_model": {"kind": "passenger", "manufacturer_id": 5, "model_id": model_id}}), 201)
    payload = catalogue(logged, donor)["pinned"]
    assert sum(t["constructive"]["proven"] for t in payload["types"]) >= expected
    assert not absent & names(payload)
    with Session(engine()) as db:
        assert db.scalar(select(func.count()).select_from(Part)) == 0


def test_prius_is_refined_to_a_hybrid_received_and_sold(logged, new):
    directory(new, 5, "TOYOTA", 5066, "PRIUS II")
    donor = response(logged.post("/api/v1/vehicles", json={
        "vin_intake_mode": "catalogue", "manufacturer": "TOYOTA", "model": "PRIUS II", "year": 2006,
        "catalogue_model": {"kind": "passenger", "manufacturer_id": 5, "model_id": 5066},
        "construction": {"kind": "passenger", "body": "hatch", "side_doors": 4}}), 201)
    plain = names(catalogue(logged, donor)["pinned"], proven=True)
    refine(logged, donor, {"powertrain": "HEV", "gearbox": "ecvt", "fuel": "petrol", "drive": "fwd"})
    hybrid = names(catalogue(logged, donor)["pinned"], proven=True)
    assert len(hybrid) > len(plain) >= 40
    assert any("високовольт" in n.casefold() or "інвертор" in n.casefold() for n in hybrid - plain), sorted(hybrid - plain)
    assert not any("зчеплення" in n.casefold() for n in hybrid)
    receive_and_sell(logged, donor, lambda rows: next(i for i in rows if i["included"] and i["catalogue_contract"]["position"]))


def test_diesel_with_manual_gearbox_without_oem_receipt_and_sale(logged, new):
    donor = manual(logged, **DIESEL)
    payload = catalogue(logged, donor)["pinned"]
    proven = names(payload, proven=True)
    assert "Свічка запалювання" not in proven and any("зчеплення" in n.casefold() for n in proven)
    items = plan(logged, donor)["items"]
    assert items and all(i["quantity"] is None and i["part_id"] is None for i in items)
    _, origin = receive_and_sell(logged, donor, lambda rows: next(
        i for i in rows if i["catalogue_contract"]["position"] and i["catalogue_contract"]["constructive"]["certainty"] == "constructive"))
    assert origin["oem"] == [] and origin["sources"] == [] and origin["constructive"]["proven"] is True


def test_categories_and_physical_positions(logged, new):
    donor = manual(logged, **DIESEL)
    rows = plan(logged, donor)["items"]
    types = master()["types"]
    for i in rows:
        origin = i["catalogue_contract"]
        assert (i["category"], i["subcategory"]) == (types[origin["canonical_type_id"]]["category"], types[origin["canonical_type_id"]]["subcategory"])
    keys = Counter((i["canonical_part_type_id"], i["position"]) for i in rows)
    assert max(keys.values()) == 1, [k for k, n in keys.items() if n > 1][:5]
    doors = {i["position"] for i in rows if i["name"] == "Двері бічні" or i["name"] == "Бічні двері"}
    labels = {i["position"] for i in rows}
    assert {"переднє ліве", "переднє праве", "заднє ліве", "заднє праве"} <= labels, (doors, sorted(labels))
    tree = response(logged.get(f'/api/v1/vehicles/{donor["id"]}/assemblies'))
    assert {i["certainty"] for i in tree["items"]} <= {"confirmed", "constructive", "undetermined"}


# ---------------------------------------------------------------- versions, rollback, isolation

def test_owner_publication_gives_new_vehicles_its_oem_and_changes_no_old_one(logged, new):
    donor = identity_donor(logged)
    state = catalogue(logged, donor)
    before = [(i["id"], i["catalogue_contract"], i["position"]) for i in plan(logged, donor)["items"]]
    with Session(engine()) as db:
        row = db.get(Vehicle, donor["id"])
        scope = row.dismantling_v3["catalogue_contract"]["sources"]["scope"]
        sources = catalogue_contract.stored(db, row.account_id, scope, state["sources_active"]).payload

    def add(payload):
        row = next(t for t in payload["types"] if t["oem"])
        row["oem"].append({"code": "NEWCODE1", "status": "generation_candidate", "fitment": "generation", "source": "aleto", "raw": ["NEW-CODE-1"], "scope": "type_only"})

    newer = revise(sources, add)
    constructive_payload = state["pinned"]
    assert logged.post(contract_url(donor), json={"payload": constructive_payload, "expected_active": state["sources_active"]}).status_code == 409
    assert logged.post(contract_url(donor), json={"payload": newer, "expected_active": state["sources_active"], "attach": True}).status_code == 409
    response(logged.post(contract_url(donor), json={"payload": newer, "expected_active": state["sources_active"]}))
    assert [(i["id"], i["catalogue_contract"], i["position"]) for i in plan(logged, donor)["items"]] == before
    latest = identity_donor(logged)
    codes = lambda d: {o["code"] for t in catalogue(logged, d)["pinned"]["types"] for o in t["oem"]}
    assert codes(latest) - codes(donor) == {"NEWCODE1"}
    # Rollback of the constructive version, then of its sources; the newer vehicle keeps what it was created with.
    newest = catalogue(logged, latest)["active"]
    response(logged.post(contract_url(donor) + "/activate", json={"target": state["active"], "expected_active": newest}))
    assert catalogue(logged, latest)["active"] == state["active"] and catalogue(logged, latest)["pinned"]["content_sha256"] == newest
    assert codes(identity_donor(logged)) == codes(donor)


def test_switching_the_flag_back_restores_the_previous_generator(logged, new, monkeypatch):
    old_generator(monkeypatch)
    old = identity_donor(logged)
    original = catalogue(logged, old)
    old_plan = plan(logged, old)
    monkeypatch.setenv("WAREHOUSE_CATALOGUE_GENERATOR", "constructive")
    assert plan(logged, old)["items"] == old_plan["items"] and catalogue(logged, old)["pinned"] == original["pinned"]
    assert refinement(logged, old) == {"available": False}
    response(logged.post(f'/api/v1/vehicles/{old["id"]}/catalogue-refinement', json={"expected": original["active"], "answers": {}}), 409)
    modern = identity_donor(logged)
    assert catalogue(logged, modern)["pinned"]["engine"] == VERSION
    modern_plan = plan(logged, modern)
    old_generator(monkeypatch)
    assert catalogue(logged, old) == original
    assert catalogue(logged, identity_donor(logged))["pinned"] == original["pinned"]
    # Vehicles created meanwhile stay fully usable: plan, receipt, sale.
    assert plan(logged, modern)["items"] == modern_plan["items"]
    receive_and_sell(logged, modern, lambda rows: next(i for i in rows if i["catalogue_contract"]["position"]))
    assert refinement(logged, modern)["editable"] is False
    refine(logged, modern, {}, status=409)


def test_accounts_are_isolated(logged, new):
    donor = identity_donor(logged)
    sha = catalogue(logged, donor)["active"]
    with TestClient(app) as other:
        signup(other, email="other@example.test")
        url = f'/api/v1/vehicles/{donor["id"]}/catalogue-refinement'
        assert other.get(url).status_code == 404
        assert other.post(url, json={"expected": sha, "answers": {}}).status_code == 404
        assert other.post(contract_url(donor) + "/activate", json={"target": sha, "expected_active": sha}).status_code == 404
        theirs = identity_donor(other)
        assert catalogue(other, theirs)["pinned"]["content_sha256"] == sha
    with Session(engine()) as db:
        owners = {a for a, in db.execute(select(CatalogueContractHead.account_id))}
        assert len(owners) == 2
        assert all(i.account_id == db.get(Vehicle, i.vehicle_id).account_id for i in db.scalars(select(DismantlingItem)))


def test_concurrent_intake_and_refinement(logged, new):
    with ThreadPoolExecutor(max_workers=4) as pool:
        made = list(pool.map(lambda n: logged.post("/api/v1/vehicles", json={"vin_intake_mode": "manual", **DIESEL}), range(4)))
    assert [r.status_code for r in made] == [201] * 4, [r.text[:300] for r in made]
    donors = [r.json() for r in made]
    assert len({d["dismantling_v3"]["catalogue_contract"]["content_sha"] for d in donors}) == 1
    donor = donors[0]
    sha = refinement(logged, donor)["content_sha256"]
    url = f'/api/v1/vehicles/{donor["id"]}/catalogue-refinement'
    answers = [{"flags.abs": True}, {"parking_brake": "hand_lever"}]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda a: logged.post(url, json={"expected": sha, "answers": a}), answers))
    assert sorted(r.status_code for r in results) == [200, 409], [r.text[:300] for r in results]
    keys = Counter((i["canonical_part_type_id"], i["position"]) for i in plan(logged, donor)["items"])
    assert max(keys.values()) == 1


# ---------------------------------------------------------------- gradual refinement

def test_refinement_is_optional_reversible_and_keeps_checked_parts(logged, new):
    donor, twin = manual(logged, **DIESEL), manual(logged, **DIESEL)
    start = refinement(logged, donor)
    assert start["available"] and start["editable"] and len(start["suggestions"]) <= 3 and start["answers"] == []
    assert all(f["label"] and f["value"] is None for g in start["suggestions"] for f in g["fields"])
    part_id, origin = receive_and_sell(logged, donor, lambda rows: next(i for i in rows if i["catalogue_contract"]["position"]))
    before = {i["id"]: i for i in plan(logged, donor)["items"]}
    received = next(i for i in before.values() if i["part_id"] == part_id)

    result = refine(logged, donor, {"flags.abs": True})
    assert result["added"] > 0 and result["kept"] >= 1
    after = {i["id"]: i for i in plan(logged, donor)["items"]}
    assert set(before) <= set(after), "no row is deleted"
    assert after[received["id"]] == {**received, "oem": received.get("oem")} if "oem" in received else after[received["id"]] == received
    with Session(engine()) as db:
        assert db.get(Part, part_id).catalogue_origin == origin
        assert db.scalar(select(func.count()).select_from(Operation).where(Operation.type == "catalogue_contract_refine")) == 1
    assert [a["path"] for a in refinement(logged, donor)["answers"]] == ["flags.abs"]

    # An answer about one vehicle is not a fact about another one.
    assert refinement(logged, twin)["content_sha256"] == start["content_sha256"]
    assert refinement(logged, manual(logged, **DIESEL))["content_sha256"] == start["content_sha256"]

    refine(logged, donor, {"flags.abs": None})
    final = {i["id"]: i for i in plan(logged, donor)["items"]}
    assert refinement(logged, donor)["content_sha256"] == start["content_sha256"]
    assert {i for i, r in final.items() if r["included"]} == {i for i, r in before.items() if r["included"]}
    again = refine(logged, donor, {"flags.abs": None})
    assert again == dict(content_sha256=start["content_sha256"], added=0, updated=0, excluded=0, kept=0)
    # A part received after several versions still comes from its own version.
    receive_and_sell(logged, donor, lambda rows: next(i for i in rows if i["included"] and not i["part_id"] and i["catalogue_contract"]["position"]))


def test_refinement_by_part_name_and_refused_answers(logged, new):
    donor = manual(logged, **DIESEL)
    found = next(f for f in refinement(logged, donor, q="фаркоп")["found"] if f["name_uk"] == "Фаркоп")
    assert found["fields"], "an optional part can be found by name"
    refine(logged, donor, {found["fields"][0]["path"]: True})
    row = next(i for i in plan(logged, donor)["items"] if i["canonical_part_type_id"] == found["canonical_type_id"])
    assert row["catalogue_contract"]["constructive"]["certainty"] == "constructive" and row["quantity"] is None
    sha = refinement(logged, donor)["content_sha256"]
    refine(logged, donor, {"flags.no_such_flag": True}, status=422)
    refine(logged, donor, {"gearbox": "warp"}, status=422)
    refine(logged, donor, {"components." + "x" * 20: True}, status=422)
    refine(logged, donor, {"flags.abs": True}, expected="0" * 64, status=409)
    assert refinement(logged, donor)["content_sha256"] == sha


def test_modification_chosen_later_adds_source_parts(logged, new):
    donor = manual(logged, manufacturer=MAKE, model="3 (F30)", year=2015, construction={"kind": "passenger"})
    assert refinement(logged, donor)["identified"] is False and not any(t["oem"] for t in catalogue(logged, donor)["pinned"]["types"])
    part_id, origin = receive_and_sell(logged, donor, lambda rows: next(i for i in rows if i["catalogue_contract"]["position"]))
    url = f'/api/v1/vehicles/{donor["id"]}/catalogue-refinement'
    choice = dict(identity={**ORACLE, "confirmed": True}, manufacturer=MAKE, model="3 (F30)")
    sha = refinement(logged, donor)["content_sha256"]
    assert logged.post(url, json={"expected": sha, "modification": {**choice, "model": "3 (E30)", "identity": {**ORACLE, "confirmed": True, "model_id": 700}}}).status_code in (409, 422)
    response(logged.post(url, json={"expected": sha, "modification": choice}))
    payload = catalogue(logged, donor)["pinned"]
    assert {o["code"] for t in payload["types"] for o in t["oem"]} == {"FIXOEM7"} and payload["vehicle_profile"]["ktype"] == 900
    assert refinement(logged, donor)["identified"] is True
    with Session(engine()) as db:
        assert db.get(Part, part_id).catalogue_origin == origin
    sha = refinement(logged, donor)["content_sha256"]
    assert logged.post(url, json={"expected": sha, "modification": choice}).status_code == 409
    receive_and_sell(logged, donor, lambda rows: next(i for i in rows if i["catalogue_contract"]["oem"] and not i["part_id"]))


def test_refinement_makes_no_request_and_keeps_oem(logged, new):
    donor = identity_donor(logged)
    first = catalogue(logged, donor)["pinned"]
    new.calls.clear()
    new.outage = {"manufacturers", "manufacturer-directory", "models", "modifications", "attributes", "source-graph"}
    refine(logged, donor, {"flags.abs": True})
    assert new.calls == []
    second = catalogue(logged, donor)["pinned"]
    bound = lambda p: {(t["canonical_type_id"], o["code"], o["status"]) for t in p["types"] for o in t["oem"]}
    assert bound(second) == bound(first) != set()


# ---------------------------------------------------------------- captured Oracle answers and the owner's export

def capture(source, car_id, maker_id, maker, model_id, model, kind="passenger"):
    read = lambda name: json.loads((Path(CAPTURES) / f"oracle-{name}-{car_id}.json").read_text(encoding="utf-8"))
    graph, attributes = read("graph"), read("attributes")
    directory(source, maker_id, maker, model_id, model, car_id,
              [(i["attribute_type"], i["display_value"]) for i in attributes["items"]], kind=kind)
    fixture = type(source).get
    source.get = lambda path, params: (graph if path.endswith("source-graph") and source.graph_status == "partial" else fixture(source, path, params))
    return dict(kind=kind, confirmed=True, manufacturer_id=maker_id, model_id=model_id, source_modification_id=car_id)


@private
@pytest.mark.parametrize("car_id,maker_id,maker,model_id,model,year,kind,at_least", [
    (107555, 120, "VOLVO", 13084, "XC90 II", 2016, "passenger", 300),
    (12470, 16, "BMW", 9831, "3 (F30)", 2013, "passenger", 300),
    (8387, 24, "DAF", 5539, "XF 105", 2010, "commercial", 250),
])
def test_captured_modifications(logged, new, monkeypatch, car_id, maker_id, maker, model_id, model, year, kind, at_least):
    request = dict(manufacturer=maker, model=model, year=year, source_identity=capture(new, car_id, maker_id, maker, model_id, model, kind))
    old_generator(monkeypatch)
    old = catalogue(logged, identity_donor(logged, **request))["pinned"]
    monkeypatch.setenv("WAREHOUSE_CATALOGUE_GENERATOR", "constructive")
    donor = identity_donor(logged, **request)
    payload = catalogue(logged, donor)["pinned"]
    assert payload["engine"] == VERSION
    assert {t["canonical_type_id"] for t in old["types"]} <= {t["canonical_type_id"] for t in payload["types"]}
    assert sum(t["constructive"]["proven"] for t in payload["types"]) >= at_least
    receive_and_sell(logged, donor, lambda rows: next(i for i in rows if i["catalogue_contract"]["constructive"]["certainty"] == "confirmed"))


@private
@pytest.mark.skipif(not CONTROL, reason="Owner's control export")
def test_control_volvo_keeps_931_bindings(logged, new):
    request = dict(manufacturer="VOLVO", model="XC90 II", year=2016, source_identity=capture(new, 107555, 120, "VOLVO", 13084, "XC90 II"))
    accepted = json.loads(Path(CONTROL).read_bytes())
    donor = identity_donor(logged, **request)
    response(logged.post(contract_url(donor), json={"payload": accepted, "expected_active": catalogue(logged, donor)["sources_active"]}))
    latest = identity_donor(logged, **request)
    payload = catalogue(logged, latest)["pinned"]
    rows = {t["canonical_type_id"]: t for t in payload["types"]}
    assert len(accepted["types"]) == 425 and sum(len(t["oem"]) for t in payload["types"]) == 931
    for t in accepted["types"]:
        r = rows[t["canonical_type_id"]]
        assert (r["oem"], r["sources"], r["source_ids"]) == (t["oem"], t["sources"], t["source_ids"])
        # A place observed by a source with its OEM is still there.
        stated = {(p["position"], p["side"], tuple(p["mount"])): set(p["oem"]) for p in t["positions"] if p["oem"]}
        now = {(p["position"], p["side"], tuple(p["mount"])): set(p["oem"]) for p in r["positions"]}
        seen = {(p["position"], p["side"], tuple(p["mount"])): set(p["oem"]) for p in r["constructive"].get("observed_places", [])}
        assert all(v <= now.get(k, set()) | seen.get(k, set()) for k, v in stated.items()), t["name_uk"]
        assert {c for v in stated.values() for c in v} == {c for v in now.values() for c in v} & {o["code"] for o in t["oem"]}, t["name_uk"]
    counts = refinement(logged, latest)["counts"]
    assert counts["undetermined"] > 0 and sum(counts.values()) == len(payload["types"])
    refine(logged, latest, {"flags.tow_coupling": True})
    assert sum(len(t["oem"]) for t in catalogue(logged, latest)["pinned"]["types"]) == 931
    out = os.environ.get("WAREHOUSE_ACCEPTANCE_OUT")
    if out:
        Path(out).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
