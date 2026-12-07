"""The CRM adds and maintains vehicles of one client through the signed staff gateway with the Warehouse logic.

Synthetic workspaces and an Oracle-shaped fixture only; no provider is called and no token is spent.
"""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import Operation, Part, Vehicle
from app.services import control_peer, plan_parts_vin
from app.services.control_peer import PATH, json_bytes, sign_request
from conftest import signup
from test_catalogue_contract_release import source  # noqa: F401
from test_stage13_vin_resolution import MAKE, ORACLE, VIN

KEY = "isolated-test-key-never-used-for-staging"
IDENTITY = [dict(ORACLE, manufacturer=MAKE, model="3 (F30)", modification="L")]


@pytest.fixture
def peer(client, source, monkeypatch):
    monkeypatch.setenv("WAREHOUSE_CATALOGUE_GENERATOR", "constructive")
    owner = signup(client)
    other = signup(client, "other@example.test")
    monkeypatch.setenv("WAREHOUSE_ENV", "staging")
    monkeypatch.setenv("WAREHOUSE_CONTROL_OPERATIONS_KEY", KEY)

    def paid(*args, **kwargs):
        raise AssertionError("the CRM never spends provider tokens")

    monkeypatch.setattr(plan_parts_vin, "lookup", paid)
    actor = str(uuid4())

    def call(action, args=None, *, workspace=owner["id"], role="Owner", request_id=None, reason="Ізольована перевірка CRM"):
        raw = json_bytes(dict(actor_id=actor, role=role, workspace_id=workspace, request_id=request_id or str(uuid4()),
                              action=action, args=args or {}, reason=reason))
        return client.post(PATH, content=raw, headers={"X-Control-Proof": sign_request(KEY, raw)})

    return call, owner, other, source


def ok(response):
    assert response.status_code == 200, response.text[:1500]
    return response.json()


def intake(call, method, path, query="", headers=None, **kwargs):
    return call("intake.call", dict(method=method, path=path, query=query, headers=headers or {}), **kwargs)


def test_identity_is_for_staff_who_may_add_vehicles(peer):
    call, owner, _, _ = peer
    identity = ok(call("intake.identity"))
    assert identity["workspace_name"] == owner["name"] and identity["vin_paid_lookup"] is False
    assert "vehicles.create" in identity["permissions"] and identity["construction_intake"] is True
    assert ok(call("intake.identity", role="Manager"))["workspace_account_id"] == owner["id"]
    for action in ("intake.identity", "intake.call", "vehicles.change-preview"):
        assert call(action, role="Support").status_code == 403
    assert control_peer.permitted("Support", "vehicles.coverage") and not control_peer.permitted("Support", "vehicles.modification")


def test_vin_comes_from_saved_data_and_its_context_belongs_to_one_workspace(peer, monkeypatch):
    from app.services import vin_lookup

    def forbidden_external_lookup(*args, **kwargs):
        raise AssertionError("External VIN lookup is forbidden in local-only mode")

    monkeypatch.setattr(vin_lookup, "lookup", forbidden_external_lookup)

    call, owner, other, _ = peer
    monkeypatch.setattr(plan_parts_vin, "cached_identities", lambda db, vin, workspace=None: IDENTITY if workspace == owner["id"] else None)
    decoded = ok(intake(call, "POST", "/vehicles/vin/decode", "vin=" + VIN))
    assert decoded["cached"] is True and decoded["cache_source"] == "saved_answer" and decoded["paid_lookup"] == "not_used"
    assert decoded["vehicle"]["manufacturer"] == MAKE and decoded["plan_parts_identities"] == IDENTITY
    headers = {"X-Vin-Context": decoded["resolution_context"], "X-Vin-Clarifications": "{}"}
    page = ok(intake(call, "GET", "/vehicles/vin/resolution", "", headers))
    assert {row["source_modification_id"] for row in page["items"]} >= {900}
    # The same signed context is refused in another client's workspace.
    assert intake(call, "GET", "/vehicles/vin/resolution", "", headers, workspace=other["id"]).status_code == 409
    public = ok(intake(call, "POST", "/vehicles/vin/decode", "vin=" + VIN, workspace=other["id"]))
    assert public["cached"] is False
    assert public["cache_source"] == "not_saved"
    assert public["paid_lookup"] == "not_used"
    assert public["vehicle"] == {}
    assert public["plan_parts_identities"] == []
    assert public["message"]


def test_vin_intake_creates_the_vehicle_in_the_chosen_workspace_with_the_modification_catalogue(peer, monkeypatch):
    call, owner, other, _ = peer
    monkeypatch.setattr(plan_parts_vin, "cached_identities", lambda db, vin, workspace=None: IDENTITY)
    decoded = ok(intake(call, "POST", "/vehicles/vin/decode", "vin=" + VIN))
    headers = {"X-Vin-Context": decoded["resolution_context"], "X-Vin-Clarifications": "{}"}
    page = ok(intake(call, "GET", "/vehicles/vin/resolution", "", headers))
    choice = next(row for row in page["items"] if row["source_modification_id"] == 900)
    graph = ok(intake(call, "GET", "/vehicles/vin/resolution-graph", "", {**headers, "X-Vin-Choice": choice["choice"]}))
    assert graph["status"] in ("exact", "partial") and graph["source_snapshot_sha"]
    key = str(uuid4())
    body = dict(intake_request_key=key, manufacturer=choice["manufacturer"], model=choice["model"], year=2015, status="planned", vin=VIN,
                vin_resolution=dict(context=decoded["resolution_context"], clarifications={"answers": {}, "reviewed": False},
                                    choice=choice["choice"], graph_sha=graph["source_snapshot_sha"]))
    created = ok(call("vehicles.create", body, request_id=key))["data"]
    assert ok(call("vehicles.create", body, request_id=key))["data"] == created          # a repeated click replays, no second car
    with Session(engine()) as db:
        row = db.get(Vehicle, created["id"])
        assert row.account_id == owner["id"] and row.dismantling_v3["oracle_vehicle_identity"]["source_modification_id"] == 900
        assert row.dismantling_v3["catalogue_contract"]["generator"] == "constructive"
        event = db.scalar(select(Operation).where(Operation.vehicle_id == row.id, Operation.type == "vehicle_create"))
        assert event is None or event.after["actor_identity"]["role"] == "PLATFORM_STAFF"
    # A second car with the same VIN in this garage opens the first one; another garage is not affected.
    again = ok(intake(call, "POST", "/vehicles/vin/decode", "vin=" + VIN))
    assert again["existing_vehicle_id"] == created["id"]
    duplicate = call("vehicles.create", {**body, "intake_request_key": str(uuid4())})
    assert duplicate.status_code == 409 and duplicate.json()["detail"]["vehicle_id"] == created["id"]
    assert ok(intake(call, "GET", f"/vehicles/{created['id']}"))["id"] == created["id"]
    assert intake(call, "GET", f"/vehicles/{created['id']}", workspace=other["id"]).status_code == 404
    stats = ok(call("vehicles.coverage"))
    assert stats["total"] == 1 and stats["items"][0]["catalogue"]["status"] == "constructive"
    assert stats["items"][0]["source_modification_id"] == 900 and stats["items"][0]["positions"] > 0 and "vin" not in stats["items"][0]
    assert ok(call("vehicles.coverage", workspace=other["id"]))["total"] == 0


def test_catalogue_and_manual_intake_and_the_garage_limit(peer, monkeypatch):
    call, _, _, _ = peer
    makers = ok(intake(call, "GET", "/vehicles/vin/source-manufacturer-directory", "kind=passenger&name="))
    assert any(row["name"] == MAKE for row in makers["items"])
    models = ok(intake(call, "GET", "/vehicles/vin/source-models", "kind=passenger&manufacturer_id=840&after=0"))
    assert {row["id"] for row in models["items"]} >= {701}
    variants = ok(intake(call, "GET", "/vehicles/vin/source-modifications", "kind=passenger&model_id=701&after=0"))
    assert {row["id"] for row in variants["items"]} == {900, 901}
    graph = ok(intake(call, "GET", "/vehicles/vin/source-graph",
                      f"kind=passenger&manufacturer_id=840&model_id=701&modification_id=900&manufacturer={MAKE}&model=3 (F30)&year=2015"))
    created = ok(call("vehicles.create", dict(vin_intake_mode="catalogue", manufacturer=MAKE, model="3 (F30)", year=2015,
                                              source_identity={**ORACLE, "confirmed": True}, catalogue_graph_sha=graph["source_snapshot_sha"])))["data"]
    manual = ok(call("vehicles.create", dict(vin_intake_mode="manual", manufacturer=MAKE, model="3 (F30)", year=2016)))["data"]
    assert created["id"] != manual["id"]
    from app.services import entitlements

    def full(db, who, method, path, query, body):
        if (method, path) == ("POST", "/api/v1/vehicles"):
            raise HTTPException(402, "Усі місця в гаражі зайняті")

    monkeypatch.setattr(entitlements, "policy", full)
    refused = call("vehicles.create", dict(vin_intake_mode="manual", manufacturer=MAKE, model="3 (F30)", year=2017))
    assert refused.status_code == 402


def test_only_the_intake_routes_are_reachable(peer):
    call, _, _, _ = peer
    for method, path in (("GET", "/vehicles/vin/vincario/balance"), ("POST", "/vehicles"), ("GET", "/vehicles/vin/decode"),
                         ("POST", "/vehicles/vin/resolution"), ("GET", "/vehicles")):
        assert intake(call, method, path).status_code in (404, 422), path
    assert intake(call, "GET", "/vehicles/../admin").status_code == 422


def test_modification_change_is_previewed_explicit_and_keeps_stock(peer):
    call, owner, other, source = peer
    created = ok(call("vehicles.create", dict(vin_intake_mode="catalogue", manufacturer=MAKE, model="3 (F30)", year=2015,
                                              source_identity={**ORACLE, "confirmed": True})))["data"]
    part = ok(call("parts.create", dict(name="Ізольована деталь донора", vehicle_id=created["id"], oem_number="FIX-OEM-7")))["data"]
    current = ok(call("parts.list", {"q": "FIX-OEM-7"}))["items"][0]
    ok(call("parts.quantity", dict(id=part["id"], version=current["version"], values={"quantity": 3})))
    change = dict(id=created["id"], kind="modification",
                  modification=dict(identity={**ORACLE, "source_modification_id": 901, "confirmed": True}, manufacturer=MAKE, model="3 (F30)"))
    preview = ok(call("vehicles.change-preview", change))
    assert preview["preview"] is True and preview["previous_modification"] and preview["expected"]
    with Session(engine()) as db:                                        # the preview saved nothing
        row = db.get(Vehicle, created["id"])
        assert row.dismantling_v3["oracle_vehicle_identity"]["source_modification_id"] == 900 and "identity_history" not in row.dismantling_v3
    assert call("vehicles.modification", dict(change, expected="0" * 64)).status_code == 409
    assert call("vehicles.modification", change).status_code == 422                     # never without a reviewed preview
    assert call("vehicles.modification", dict(change, expected=preview["expected"]), workspace=other["id"]).status_code == 404
    assert call("vehicles.modification", dict(change, expected=preview["expected"]), role="Support").status_code == 403
    done = ok(call("vehicles.modification", dict(change, expected=preview["expected"])))["data"]
    assert done["preview"] is False
    with Session(engine()) as db:
        row = db.get(Vehicle, created["id"])
        state = row.dismantling_v3
        assert state["oracle_vehicle_identity"]["source_modification_id"] == 901
        assert state["identity_history"][-1]["source_modification_id"] == 900
        stock = db.get(Part, part["id"])
        assert stock.quantity == 3 and stock.vehicle_id == row.id and not stock.archived
        event = db.scalar(select(Operation).where(Operation.vehicle_id == row.id, Operation.type == "catalogue_contract_modification"))
        assert event.after["actor_identity"]["role"] == "PLATFORM_STAFF"
    same = call("vehicles.change-preview", dict(change, modification=dict(change["modification"])))
    assert same.status_code == 409                                            # the same modification is not chosen twice
    refresh = ok(call("vehicles.change-preview", dict(id=created["id"], kind="refresh")))
    assert refresh["preview"] is True and refresh["added"] == 0 and refresh["excluded"] == 0
