"""The owner removes a vehicle that has sales, reserves and stock; finished history and other accounts stay."""
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import Account, Operation, Order, OrderLine, Part, PlanPartsResponse, Vehicle
from conftest import signup
from tests.test_orders import action, buyer, create, line, state, stocked

VIN = "WBAAAAAAAAAAAAA01"


def removal(client, vehicle, body=None):
    return client.post(f"/api/v1/vehicles/{vehicle['id']}/removal", json=body if body is not None else {"confirm": True})


def test_removal_settles_reserves_and_stock_and_keeps_finished_sales(logged, vehicle_data):
    donor = logged.post("/api/v1/vehicles", json={**vehicle_data, "vin": VIN}).json()
    other = logged.post("/api/v1/vehicles", json={**vehicle_data, "donor_id": "OTHER"}).json()
    customer, mine, foreign = buyer(logged), stocked(logged, donor, 6), stocked(logged, other, 2)
    sold = create(logged, customer, [line(mine)])
    assert action(logged, sold, "sell").status_code == 200
    mixed = create(logged, customer, [line(mine), line(foreign)])
    assert action(logged, mixed, "reserve").status_code == 200
    only = create(logged, customer, [line(mine, 2)])
    assert logged.post(f"/api/v1/parts/{mine['id']}/operations", json={"type": "reserve", "quantity": 1, "reason": "Вручну"}).status_code == 200
    sales = logged.get("/api/v1/sales").json()

    view = logged.get(f"/api/v1/vehicles/{donor['id']}/removal").json()
    assert {k: view[k] for k in ("stock_positions", "stock_quantity", "reserved_quantity", "completed_sales", "shipped_orders")} == {
        "stock_positions": 1, "stock_quantity": 5, "reserved_quantity": 2, "completed_sales": 1, "shipped_orders": []}
    assert {o["number"] for o in view["orders"]} == {mixed["number"], only["number"]}
    assert removal(logged, donor, {}).status_code == 422 and state(logged, mine)["quantity"] == 5

    done = removal(logged, donor)
    assert done.status_code == 200, done.text
    assert (done.json()["written_off_quantity"], done.json()["released_quantity"], done.json()["vin"]) == (5, 1, VIN)
    assert removal(logged, donor).json() == done.json()  # a repeated click changes nothing
    assert donor["id"] not in [v["id"] for v in logged.get("/api/v1/vehicles").json()["items"]]
    assert donor['id'] not in [v['id'] for v in logged.get('/api/v1/vehicles?archived=true').json()['items']]
    assert donor['id'] not in [v['id'] for v in logged.get('/api/v1/archive?entity=vehicles').json()['items']]
    assert logged.post(f"/api/v1/archive/vehicles/{donor['id']}?restore=true").status_code == 409
    assert logged.get("/api/v1/sales").json() == sales
    assert logged.get(f"/api/v1/orders/{sold['id']}").json()["lines"][0]["sale_operation_id"]
    assert logged.get(f"/api/v1/orders/{only['id']}").json()["status"] == "cancelled"
    kept = logged.get(f"/api/v1/orders/{mixed['id']}").json()
    assert kept["status"] == "reserved" and [item["part_id"] for item in kept["lines"]] == [foreign["id"]]
    assert (state(logged, foreign)["quantity"], state(logged, foreign)["reserved_quantity"]) == (2, 1)
    with Session(engine()) as db:
        part = db.get(Part, mine["id"])
        assert (part.archived, part.quantity, part.reserved_quantity) == (True, 0, 0)
        assert db.scalar(select(func.count()).select_from(Operation).where(Operation.part_id == part.id, Operation.type == "sale")) == 1
    again = logged.post("/api/v1/vehicles", json={**vehicle_data, "donor_id": "AGAIN", "vin": VIN})
    assert again.status_code == 201, again.text


def test_goods_in_transit_name_the_order_and_change_nothing(logged, vehicle):
    customer, item = buyer(logged), stocked(logged, vehicle)
    order = create(logged, customer, [line(item)])
    assert action(logged, order, "reserve").status_code == 200
    from tests.test_orders import key
    assert logged.post(f"/api/v1/orders/{order['id']}/status", json={**key(), "status": "shipped"}).status_code == 200
    refused = removal(logged, vehicle)
    assert refused.status_code == 409 and f"№{order['number']}" in refused.json()["detail"]
    assert (state(logged, item)["quantity"], state(logged, item)["reserved_quantity"]) == (3, 1)


def test_only_the_owner_of_this_account_removes(logged, vehicle, monkeypatch):
    from tests.test_team import activate, employee

    monkeypatch.setenv("WAREHOUSE_TEAM_CREATION_ENABLED", "true")
    _, invite = employee(logged, permissions=["vehicles.view", "vehicles.edit"])
    staff = activate(invite)
    try:
        assert removal(staff, vehicle).status_code == 403
    finally:
        staff.close()
    logged.post("/api/v1/auth/logout")
    signup(logged, "stranger@example.test")
    assert removal(logged, vehicle).status_code == 404
    with Session(engine()) as db:
        assert db.get(Vehicle, vehicle["id"]).archived is False


def test_test_account_purge_is_separate_complete_and_scoped(logged, vehicle, monkeypatch):
    from app.purge_test_workspace import purge

    customer, item = buyer(logged), stocked(logged, vehicle)
    assert action(logged, create(logged, customer, [line(item)]), "sell").status_code == 200
    logged.post("/api/v1/auth/logout")
    signup(logged, "neighbour@example.test")
    neighbour = logged.post("/api/v1/vehicles", json={"manufacturer": "Audi", "model": "A4", "year": 2016}).json()
    kept = stocked(logged, neighbour)
    with Session(engine()) as db:
        owner = db.scalar(select(Account.id).where(Account.email == "owner@example.test"))
        db.add(PlanPartsResponse(account_id=owner, actor_id=owner, vehicle_id=vehicle["id"], resource="vin", parameters={}, context_hash="a" * 64,
                                 request_key="b" * 36, status="rejected", metadata_json={}))
        db.commit()
        assert purge(db, "OWNER@example.test")["operations"] > 0
        db.rollback()
        assert db.scalar(select(func.count()).select_from(Order)) == 1
        purge(db, "owner@example.test", apply=True)
        assert db.scalar(select(func.count()).select_from(Order)) == db.scalar(select(func.count()).select_from(OrderLine)) == 0
        assert db.scalar(select(func.count()).select_from(Operation).where(Operation.account_id == owner)) == 0
        assert db.scalars(select(Vehicle.id)).all() == [neighbour["id"]] and db.get(Part, kept["id"]).quantity == 3
        assert db.scalar(select(PlanPartsResponse)).vehicle_id is None and db.get(Account, owner)
        with pytest.raises(SystemExit):
            purge(db, "nobody@example.test", apply=True)
        monkeypatch.setattr("app.purge_test_workspace.database_url", lambda: "postgresql+psycopg://u:p@db.internal/warehouse")
        with pytest.raises(SystemExit):
            purge(db, "neighbour@example.test", apply=True)
