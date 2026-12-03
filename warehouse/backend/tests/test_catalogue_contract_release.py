"""Release paths against disposable PostgreSQL and a checked source graph."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine
from app.main import app
from app.models import CatalogueContractSnapshot, Category, DismantlingItem, OrderLine, Part
from app.services import catalogue_contract, unified_catalogue, vin_lookup
from app.services.catalogue_format import digest
from app.services.dismantling_access import public_payload
from conftest import signup
from catalogue_contract_source import ContractSource
from test_orders import action, buyer, create, line
from test_stage13_vin_resolution import MAKE, ORACLE, VIN, decoded


@pytest.fixture
def source(monkeypatch):
    from app.services import master_parts_managed

    monkeypatch.setattr(master_parts_managed, "enabled", lambda: True)
    monkeypatch.setenv("WAREHOUSE_DATA_ENGINE_ENABLED", "true")
    monkeypatch.setenv("ASSEMBLY_INVENTORY_ENABLED", "true")
    monkeypatch.setenv("PLAN_PARTS_ENABLED", "false")
    provider = ContractSource()
    monkeypatch.setattr(unified_catalogue.CatalogueAdapter, "get", lambda self, path, params: provider.get(path, params))
    monkeypatch.setattr(vin_lookup, "lookup", lambda vin, *, public_only: decoded(vin))
    return provider


def response(result, status=200):
    assert result.status_code == status, result.text[:1500]
    return result.json()


def identity_donor(client, mode="catalogue", **changes):
    return response(client.post("/api/v1/vehicles", json={
        "vin_intake_mode": mode, "source_identity": {**ORACLE, "confirmed": True},
        "manufacturer": MAKE, "model": "3 (F30)", "year": 2015, **changes,
    }), 201)


def contract_url(donor):
    return f'/api/v1/vehicles/{donor["id"]}/catalogue-contract'


def catalogue(client, donor):
    return response(client.get(contract_url(donor)))


def revise(original, edit):
    result = deepcopy(original)
    result.pop("content_sha256")
    edit(result)
    result["content_sha256"] = digest(result)
    return result


def test_three_intakes_share_snapshot_and_cached_fallback(logged, source):
    donor = identity_donor(logged)
    initial = catalogue(logged, donor)["pinned"]
    assert initial["contract"] == catalogue_contract.SOURCE
    assert initial["vehicle_profile"]["ktype"] == 900
    assert catalogue(logged, identity_donor(logged, "manual"))["pinned"] == initial

    headers = {"X-Vin-Context": response(logged.post("/api/v1/vehicles/vin/decode", params={"vin": VIN}))["resolution_context"]}
    selection = response(logged.get("/api/v1/vehicles/vin/resolution", headers=headers))
    headers["X-Vin-Choice"] = selection["automatic"]
    source.graph_status = "unavailable"
    graph = response(logged.get("/api/v1/vehicles/vin/resolution-graph", headers=headers))
    assert graph["status"] == "partial"
    request = dict(manufacturer=MAKE, model="3 Series", year=2015, vin=VIN,
                   vin_resolution={"context": headers["X-Vin-Context"], "choice": selection["automatic"],
                                   "graph_sha": graph["source_snapshot_sha"]})
    exact = response(logged.post("/api/v1/vehicles", json=request), 201)
    assert catalogue(logged, exact)["pinned"] == initial
    assert logged.post("/api/v1/vehicles", json=request).status_code == 409
    assert catalogue(logged, identity_donor(logged, catalogue_graph_sha=graph["source_snapshot_sha"]))["pinned"] == initial

    source.graph_status = "identity_mismatch"
    assert logged.post("/api/v1/vehicles", json={
        "vin_intake_mode": "catalogue", "source_identity": {**ORACLE, "confirmed": True},
        "manufacturer": MAKE, "model": "3 (F30)", "year": 2015,
    }).status_code == 409


def test_atomic_publication_rollback_and_tenant(logged, source):
    donor = identity_donor(logged)
    url = contract_url(donor)
    original = catalogue(logged, donor)["pinned"]
    original_hash = original["content_sha256"]
    candidates = [revise(original, lambda result: result["excluded"].append({"import": n})) for n in ("a", "b")]
    wrong = revise(original, lambda result: result["vehicle_profile"].update(ktype=42))
    assert logged.post(url, json={"payload": wrong, "expected_active": original_hash}).status_code == 409
    assert logged.post(url, json={"payload": {**original, "engine": "tampered"}}).status_code == 422
    assert catalogue(logged, donor)["active"] == original_hash

    def publish(payload):
        return logged.post(url, json={"payload": payload, "expected_active": original_hash})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(publish, candidates))
    assert sorted(result.status_code for result in results) == [200, 409]
    winner = candidates[next(i for i, result in enumerate(results) if result.status_code == 200)]
    updated_hash = winner["content_sha256"]
    assert catalogue(logged, donor) == {"active": updated_hash, "pinned": original}
    latest = identity_donor(logged)
    assert catalogue(logged, latest)["pinned"] == winner

    response(logged.post(url + "/activate", json={"target": original_hash, "expected_active": updated_hash}))
    assert response(publish(winner))["published"] is False
    assert catalogue(logged, identity_donor(logged))["pinned"] == original
    assert catalogue(logged, latest) == {"active": original_hash, "pinned": winner}
    with Session(engine()) as db:
        assert len(list(db.scalars(select(CatalogueContractSnapshot)))) == 2

    with TestClient(app) as other:
        signup(other, email="other@example.test")
        assert other.get(url).status_code == 404
        assert other.post(url, json={"payload": winner}).status_code == 404
        assert other.post(url + "/activate", json={"target": updated_hash, "expected_active": original_hash}).status_code == 404
        assert catalogue(other, identity_donor(other))["pinned"] == original


def receive_and_sell(logged, donor, choose, *, quantity=2, stale_category=False):
    url = f'/api/v1/vehicles/{donor["id"]}'
    plan = response(logged.get(url + "/dismantling-v3"))
    item = choose(plan["items"])
    origin = item["catalogue_contract"]
    assert item["quantity"] is None and item["part_id"] is None
    assert response(logged.get(f'{url}/dismantling-v3/items/{item["id"]}/references'))["catalogue_contract"] == origin
    preview = f'{url}/assemblies/{item["id"]}/preview'

    def assemblies(action_name, **extra):
        token = response(logged.get(preview))["token"]
        return logged.post(url + "/assemblies", json={
            "request_key": str(uuid4()), "action": action_name, "item_id": item["id"], "token": token,
            "confirm_physical": True, **extra,
        })

    assert assemblies("receipt").status_code == 422
    response(assemblies("inspect", presence="present", quantity=None))
    assert assemblies("receipt").status_code == 422
    response(assemblies("inspect", presence="present", quantity=quantity))
    if stale_category:
        with Session(engine()) as db:
            saved_item = db.get(DismantlingItem, item["id"])
            saved_item.category_name = saved_item.subcategory_name = "Потребує уточнення"
            saved_item.category_key = saved_item.subcategory_key = "legacy-review"
            db.commit()
    part = response(assemblies("receipt"))
    part_id = part["part_id"]
    part_url = "/api/v1/parts/" + part_id
    current = response(logged.get(part_url))
    assert current["quantity"] == quantity and not current["oem_number"]
    part_update = logged.patch(part_url + "/characteristics", json={
        "expected": {"color_name": current["color_name"]}, "values": {"color_name": "Чорний"},
    })
    response(part_update)
    order = create(logged, buyer(logged), [line({"id": part_id})])
    response(action(logged, order, "sell"))
    assert response(logged.get(part_url))["quantity"] == quantity - 1
    with Session(engine()) as db:
        stored = db.get(Part, part_id)
        exact_origin = db.get(DismantlingItem, item["id"]).plan_v3["catalogue_contract"]
        assert public_payload(exact_origin) == origin
        assert stored.catalogue_origin == exact_origin
        assert db.get(Category, stored.category_id).name == exact_origin["category"]
        assert db.get(Category, stored.subcategory_id).name == exact_origin["subcategory"]
        assert db.scalar(select(OrderLine).where(OrderLine.order_id == order["id"])).donor_snapshot["catalogue_origin"] == exact_origin
    return part_id, exact_origin


def test_unknown_quantity_oem_states_receipt_edit_sale_and_rollback(logged, source):
    donor = identity_donor(logged)
    original = catalogue(logged, donor)["pinned"]
    initial_hash = original["content_sha256"]

    def add_evidence(payload):
        item = next(row for row in payload["types"] if not row["oem"])
        item["source_ids"] = None
        for code, status in (("CAND123", "generation_candidate"), ("CONFLICT456", "cross_type_conflict"),
                             ("CHECK789", "needs_review")):
            item["oem"].append({"code": code, "status": status, "fitment": "generation", "source": "aleto",
                                "raw": [code], "scope": "type_only"})

    latest = revise(original, add_evidence)
    response(logged.post(contract_url(donor), json={"payload": latest, "expected_active": initial_hash}))
    next_donor = identity_donor(logged)
    part_id, origin = receive_and_sell(logged, next_donor, lambda items: next(i for i in items
                                      if i["catalogue_contract"]["source_ids"] is None), stale_category=True)
    assert {item["status"] for item in origin["oem"]} == {"generation_candidate", "cross_type_conflict", "needs_review"}
    response(logged.post(contract_url(donor) + "/activate", json={
        "target": initial_hash, "expected_active": latest["content_sha256"],
    }))
    assert catalogue(logged, next_donor)["pinned"] == latest
    with Session(engine()) as db:
        assert db.get(Part, part_id).catalogue_origin == origin
    no_oem_donor = identity_donor(logged)
    receive_and_sell(logged, no_oem_donor, lambda items: next(i for i in items if not i["catalogue_contract"]["oem"]))


def test_owner_volvo_export_is_pinned_without_changes(logged, source, monkeypatch):
    path = os.environ.get("WAREHOUSE_CONTROL_CATALOGUE")
    if not path:
        pytest.skip("Owner-provided control export runs only in the isolated acceptance environment")
    payload = json.loads(Path(path).read_bytes())
    assert payload["content_sha256"] == "42f481e05ebe7d59ecf022ad2405688540314259ce57e54de7e2c8c68e36fcb7"
    source.makers["passenger"] = [{"id": 120, "name": "VOLVO"}]
    source.models = [{"id": 13084, "name": "XC90 II", "construction_interval": "09.2014 -"}]
    source.variants = {13084: [{"id": 107555, "model_id": 13084, "name": "T6 AWD", "construction_interval": "09.2014 -"}]}
    source.attributes = {107555: [("Body Type", "SUV"), ("Fuel Type", "Petrol"), ("Drive Type", "AWD"),
                                 ("Gearbox Type", "Automatic"), ("EngineCode", "B 4204 T27")]}
    true_vin = "YV4A22PK2G1092943"
    monkeypatch.setattr(vin_lookup, "lookup", lambda vin, *, public_only: decoded(
        true_vin, manufacturer="VOLVO", model="XC90 II", year=2016, body_class="SUV",
        fuel_type="Petrol", transmission="Automatic", drive_type="AWD"))
    intake = dict(manufacturer="VOLVO", model="XC90 II", year=2016)
    donor = identity_donor(logged, **intake, source_identity={
        "kind": "passenger", "confirmed": True, "manufacturer_id": 120,
        "model_id": 13084, "source_modification_id": 107555,
    })
    response(logged.post(contract_url(donor), json={"payload": payload, "expected_active": catalogue(logged, donor)["active"]}))
    header = {"X-Vin-Context": response(logged.post("/api/v1/vehicles/vin/decode", params={"vin": true_vin}))["resolution_context"]}
    selection = response(logged.get("/api/v1/vehicles/vin/resolution", headers=header))
    exact = response(logged.post("/api/v1/vehicles", json={**intake, "vin": true_vin,
        "vin_resolution": {"context": header["X-Vin-Context"], "choice": selection["automatic"]}}), 201)
    assert catalogue(logged, exact)["pinned"] == payload
    types = payload["types"]
    assert (len(types), len({t["category"] for t in types}), len({t["subcategory"] for t in types}),
            sum(len(t["positions"]) for t in types), sum(bool(t["positions"]) for t in types),
            sum(bool(t["oem"]) for t in types), sum(t["source_ids"] is None for t in types),
            len({o["code"] for t in types for o in t["oem"]}),
            sum(any(o["status"] == "source_linked" for o in t["oem"]) for t in types)) == (425, 12, 58, 253, 102, 198, 19, 893, 69)
    with Session(engine()) as db:
        rows = list(db.scalars(select(DismantlingItem).where(DismantlingItem.vehicle_id == exact["id"])))
        assert len(rows) == 576
        assert all(r.quantity is None and r.part_id is None for r in rows)
    _, origin = receive_and_sell(logged, exact, lambda items: next(i for i in items
                                if not i["catalogue_contract"]["oem"] and i["catalogue_contract"]["position"]), quantity=1)
    expected = next(t for t in types if t["canonical_type_id"] == origin["canonical_type_id"]
                    and origin["position"] in t["positions"])
    assert origin["placement"] == expected["placement"]
    assert (origin["name_uk"], origin["category"], origin["subcategory"], origin["source_ids"]) == (
        expected["name_uk"], expected["category"], expected["subcategory"], expected["source_ids"])



def test_oracle_export_of_another_model_uses_the_live_adapter_path(logged, source):
    export = os.environ.get("WAREHOUSE_ORACLE_GRAPH_EXPORT")
    attributes = os.environ.get("WAREHOUSE_ORACLE_ATTRIBUTES_EXPORT")
    if not export or not attributes:
        pytest.skip("Read-only Oracle capture supplied for isolated acceptance")
    graph = json.loads(Path(export).read_bytes())
    source_attributes = json.loads(Path(attributes).read_bytes())
    source.makers["passenger"] = [{"id": 106, "name": "SKODA"}]
    source.models = [{"id": 1815, "name": "OCTAVIA", "construction_interval": "04.1959 - 10.1971"}]
    source.variants = {1815: [{"id": 7243, "model_id": 1815, "name": "1.1", "construction_interval": "02.1962 - 10.1971"}]}
    source.attributes = {7243: [(row["attribute_type"], row["display_value"]) for row in source_attributes["items"]]}
    fixture_get = source.get
    source.get = lambda path, params: graph if path.endswith("source-graph") else fixture_get(path, params)
    donor = identity_donor(logged, manufacturer="SKODA", model="OCTAVIA", year=1970, source_identity={
        "kind": "passenger", "confirmed": True, "manufacturer_id": 106, "model_id": 1815,
        "source_modification_id": 7243,
    })
    published = catalogue(logged, donor)["pinned"]
    assert published["vehicle_profile"]["ktype"] == 7243
    assert len(published["types"]) == 22 and len(published["unresolved"]) == 3 and len(published["excluded"]) == 5
    receive_and_sell(logged, donor, lambda items: next(i for i in items if not i["catalogue_contract"]["oem"]))
