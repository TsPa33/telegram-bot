from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import Account, Operation, Part, Vehicle
from app.models.control_operations import receipt, test_workspace
from app.services.control_peer import PATH, json_bytes, sign_request
from conftest import signup


KEY = "isolated-test-key-never-used-for-staging"


@pytest.fixture
def peer(client, monkeypatch):
    owner = signup(client)
    other = signup(client, "other@example.test")
    with Session(engine()) as db, db.begin():
        db.execute(test_workspace.insert().values(workspace_id=owner["id"], confirmed_by="fixture"))
    monkeypatch.setenv("WAREHOUSE_ENV", "staging")
    monkeypatch.setenv("WAREHOUSE_CONTROL_OPERATIONS_KEY", KEY)
    actor = str(uuid4())

    def call(action, args=None, *, workspace=owner["id"], role="Owner", request_id=None,
             reason="Ізольована перевірка", signed=True):
        raw = json_bytes(dict(
            actor_id=actor, role=role, workspace_id=workspace,
            request_id=request_id or str(uuid4()), action=action, args=args or {}, reason=reason,
        ))
        headers = {"X-Control-Proof": sign_request(KEY, raw)} if signed else {}
        return client.post(PATH, content=raw, headers=headers)

    return call, owner, other, actor


def success(response):
    assert response.status_code == 200, response.text
    return response.json()


def test_staging_staff_creates_updates_and_removes_vehicle_without_customer_session(peer):
    call, owner, other, actor = peer
    assert call("vehicles.list", signed=False).status_code == 401
    request_id = str(uuid4())
    args = dict(manufacturer="Toyota", model="Corolla", year=2020, vin_intake_mode="manual", accept_base_catalogue=True)
    new = success(call("vehicles.create", args, request_id=request_id))["data"]
    assert success(call("vehicles.create", args, request_id=request_id))["data"] == new
    assert call("vehicles.create", {**args, "year": 2021}, request_id=request_id).status_code == 409
    page = success(call("vehicles.list", {"q": "Corolla"}))
    assert len(page["items"]) == 1
    vehicle = page["items"][0]
    update = {"id": new["id"], "version": vehicle["version"], "values": {"year": 2021}}
    assert call("vehicles.update", update, workspace=other["id"]).status_code == 404
    assert call("vehicles.update", update, role="Support").status_code == 403
    assert success(call("vehicles.update", update))["data"]["after"]["year"] == 2021
    assert call("vehicles.update", update).status_code == 409
    request = {"ids": [new["id"]], "operation": "remove"}
    preview = success(call("vehicles.preview", request))
    assert preview["workspace_name"] == owner["name"]
    assert call("vehicles.remove", {**request, "preview_id": preview["preview_id"], "confirm": False}).status_code == 409
    success(call("vehicles.remove", {**request, "preview_id": preview["preview_id"], "confirm": True}))
    with Session(engine()) as db:
        row = db.get(Vehicle, new["id"])
        assert row.archived and row.dismantling_v3["removed"]
        op = db.scalar(select(Operation).where(Operation.vehicle_id == row.id, Operation.type == "vehicle_remove"))
        assert op.after["actor_identity"] == {"id": actor, "name": "Адміністрація CarPot", "role": "PLATFORM_STAFF"}
        assert len(list(db.scalars(select(receipt.c.action).where(receipt.c.workspace_id == owner["id"])))) == 3


def test_staff_uses_stock_ledger_and_explicit_currency(peer):
    call, owner, other, actor = peer
    part = success(call("parts.create", {
        "name": "Ізольована балка", "oem_number": "1K0407151BC", "article_number": "TEST-100"
    }))["data"]
    assert part["currency"] == "USD"
    current = success(call("parts.list", {"q": "TEST-100"}))["items"][0]
    price = dict(id=part["id"], version=current["version"], values={"selling_price": "19.85", "currency": "USD"})
    assert call("parts.price", price, workspace=other["id"]).status_code == 404
    assert success(call("parts.price", price))["data"]["after"]["selling_price"] == "19.85"
    current = success(call("parts.list", {"q": "1K0407151BC"}))["items"][0]
    quantity = dict(id=part["id"], version=current["version"], values={"quantity": 5})
    assert success(call("parts.quantity", quantity))["data"]["after"]["available_quantity"] == 5
    with Session(engine()) as db:
        row = db.get(Part, part["id"])
        change = db.scalar(select(Operation).where(Operation.part_id == row.id, Operation.type == "correction"))
        assert row.quantity == 5 and row.currency == "USD"
        assert change.actor_id == owner["id"] and change.after["actor_identity"]["id"] == actor


def test_purge_only_accepts_marked_rows_and_history_is_scoped(peer):
    call, owner, other, _ = peer
    args = {"manufacturer": "Isolated", "model": "Donor", "vin_intake_mode": "manual", "accept_base_catalogue": True}
    ordinary = success(call("vehicles.create", args, workspace=other["id"]))["data"]
    assert call("vehicles.preview", {"ids": [ordinary["id"]], "operation": "purge"}, workspace=other["id"]).status_code == 403
    marked = success(call("vehicles.create", args))["data"]
    request = {"ids": [marked["id"]], "operation": "purge"}
    preview = success(call("vehicles.preview", request))
    assert call("vehicles.purge", {**request, "preview_id": preview["preview_id"], "confirm": True}, role="Administrator").status_code == 403
    success(call("vehicles.purge", {**request, "preview_id": preview["preview_id"], "confirm": True}))
    with Session(engine()) as db:
        assert db.get(Vehicle, marked["id"]) is None
        assert db.get(Vehicle, ordinary["id"]) is not None
    assert {row["action"] for row in success(call("history.list"))["items"]} == {"vehicles.create", "vehicles.purge"}


def test_owner_can_block_restore_workspace_and_view_associated_history(peer):
    call, owner, _, _ = peer
    details = success(call("account.read"))
    success(call("account.access", {"version": details["version"], "is_active": False}))
    blocked = success(call("account.read"))
    assert blocked["active"] is False
    success(call("account.access", {"version": blocked["version"], "is_active": True}))
    assert success(call("account.read"))["active"] is True
    assert success(call("history.list"))["items"][0]["action"] == "account.access"


def test_staff_intake_works_with_the_staging_master_construction_plan(peer, monkeypatch):
    call, owner, _, _ = peer
    # Enabled on staging; it builds the new donor's plan inside the same command.
    monkeypatch.setenv("WAREHOUSE_MASTER_PARTS_ENABLED", "true")
    args = {"manufacturer": "Toyota", "model": "Corolla", "year": 2020,
            "vin_intake_mode": "manual", "accept_base_catalogue": True}
    new = success(call("vehicles.create", args))["data"]
    with Session(engine()) as db:
        assert db.get(Vehicle, new["id"]).account_id == owner["id"]
    request = {"ids": [new["id"]], "operation": "purge"}
    preview = success(call("vehicles.preview", request))
    success(call("vehicles.purge", {**request, "preview_id": preview["preview_id"], "confirm": True}))
    with Session(engine()) as db:
        assert db.get(Vehicle, new["id"]) is None
