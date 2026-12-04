"""VIN receipts: one paid request per VIN, a limit by purchased garage places, sharing only with a confirmed right."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import Account, PlanPartsResponse
from app.services import plan_parts_vin
from conftest import signup

VIN = "WBAAAAAAAAAAAAA01"


def receipt():
    return {"success": True, "data": {
        "vin": VIN, "vehicle_count": 1,
        "manufacturers": [{"manu_id": 16, "name": "BMW"}],
        "models": [{"manu_id": 16, "model_id": 304, "name": "3 (E36)"}],
        "vehicles": [{"manu_id": 16, "model_id": 304, "car_id": 49, "ktype": 49,
                      "aftermarket_table": "PASSENGER_CARS", "linkage_target_type": "P",
                      "sub_linkage_type": "V", "vehicle_type": "316 i"}],
    }}


def test_persisted_vin_is_shared_and_concurrent_request_cannot_charge_twice(client, monkeypatch):
    first = signup(client, "first@example.test")
    client.post("/api/v1/auth/logout")
    second = signup(client, "second@example.test")
    monkeypatch.setenv("PLAN_PARTS_ENABLED", "true")
    monkeypatch.setenv("PLAN_PARTS_API_KEY", "fixture-key")
    monkeypatch.setenv("WAREHOUSE_PLAN_PARTS_STORAGE_APPROVED", "true")
    monkeypatch.setenv("WAREHOUSE_VIN_SHARED_CACHE_APPROVED", "true")
    requested = Event()
    respond = Event()
    calls = []

    def request(req):
        calls.append(req.url.path)
        requested.set()
        assert respond.wait(5)
        return httpx.Response(200, json=receipt())

    def lookup(account):
        with Session(engine()) as db:
            scope = SimpleNamespace(user=db.get(Account, account["id"]), workspace_account_id=account["id"],
                                    actor_id=account["id"], permissions={"vehicles.create", "catalog.view"})
            return plan_parts_vin.lookup(db, scope, VIN, transport=httpx.MockTransport(request))

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(lookup, first)
        assert requested.wait(5)
        try:
            with pytest.raises(HTTPException) as pending:
                lookup(second)
            assert pending.value.status_code == 503
        finally:
            respond.set()
        observed, cached = future.result(timeout=5)
    assert cached is False
    assert lookup(first) == (observed, True)
    assert lookup(second) == (observed, True)
    assert set(observed[0]) == {"kind", "manufacturer_id", "model_id", "source_modification_id", "manufacturer", "model", "name"}
    assert calls == ["/api/v1/vin/" + VIN]

    with Session(engine()) as db:
        saved = db.scalars(select(PlanPartsResponse)).all()
        assert len(saved) == 1
        assert saved[0].account_id == first["id"]
        assert saved[0].vehicle_id is None
        assert saved[0].status == "validated"


def test_unknown_commercial_namespace_does_not_turn_a_provider_id_into_oracle_fitment():
    import json

    body = receipt()
    body["data"]["vehicles"][0]["aftermarket_table"] = "COMMERCIAL_VEHICLES"
    assert plan_parts_vin.parse(json.dumps(body), VIN) == []


def refused_lookup(client, monkeypatch, *statuses):
    """lookup() against a fake provider that answers with these statuses, and the list of requests it got."""
    account = signup(client)
    monkeypatch.setenv("PLAN_PARTS_ENABLED", "true")
    monkeypatch.setenv("PLAN_PARTS_API_KEY", "fixture-key")
    monkeypatch.setenv("WAREHOUSE_PLAN_PARTS_STORAGE_APPROVED", "true")
    calls, answers = [], iter(statuses)

    def request(req):
        calls.append(req.url.path.rsplit("/", 1)[-1])
        status = next(answers)
        return httpx.Response(status, json=dict(receipt(), data=dict(receipt()["data"], vin=calls[-1])) if status == 200 else {"message": "no"})

    def lookup(vin=VIN):
        with Session(engine()) as db:
            scope = SimpleNamespace(user=db.get(Account, account["id"]), workspace_account_id=account["id"], actor_id=account["id"],
                                    permissions={"vehicles.create", "catalog.view"})
            return plan_parts_vin.lookup(db, scope, vin, transport=httpx.MockTransport(request))
    return lookup, calls


def test_no_tokens_is_a_clear_message_and_the_vin_is_not_closed(client, monkeypatch):
    lookup, calls = refused_lookup(client, monkeypatch, 402, 200)
    with pytest.raises(HTTPException) as refused:
        lookup()
    assert (refused.value.status_code, refused.value.detail) == (503, plan_parts_vin.NO_TOKENS)
    assert lookup()[0] and lookup()[1] is True and len(calls) == 2


def test_rate_limit_has_its_own_message(client, monkeypatch):
    lookup, _ = refused_lookup(client, monkeypatch, 429)
    with pytest.raises(HTTPException) as refused:
        lookup()
    assert refused.value.detail == plan_parts_vin.RATE_LIMITED


def test_unknown_vin_continues_with_free_sources(client, monkeypatch):
    lookup, _ = refused_lookup(client, monkeypatch, 404)
    assert lookup() == ([], False)


def test_uncertain_answer_is_never_paid_again(client, monkeypatch):
    lookup, calls = refused_lookup(client, monkeypatch, 500)
    for _ in range(2):
        with pytest.raises(HTTPException):
            lookup()
    assert len(calls) == 1


def vins(count, start=10):
    return [f"WBAAAAAAAAAAAAA{n:02}" for n in range(start, start + count)]


def subscription(monkeypatch, account, *intervals):
    """Give the account these paid intervals: (kind, days from now it started, length in days, vehicle places)."""
    from datetime import timedelta

    from app.models import now
    from app.models.entitlements import EntitlementWorkspace
    from app.services import entitlements

    monkeypatch.setattr(entitlements, "enabled", lambda: True)
    with Session(engine()) as db:
        db.info["entitlement_guard"] = True
        db.merge(EntitlementWorkspace(workspace_id=account, owner_id=account, billing_account_id="billing-" + account[:8], mode="compatibility",
            source_environment="test", intervals=[dict(kind=kind, plan="standard", employee_seats=5, vehicle_capacity=places,
                effective_from=(now() + timedelta(days=start)).isoformat(), effective_until=(now() + timedelta(days=start + length)).isoformat())
                for kind, start, length, places in intervals]))
        db.commit()


def test_limit_is_the_number_of_purchased_places_in_the_paid_period(client, monkeypatch):
    lookup, calls = refused_lookup(client, monkeypatch, 402, 402, *[200] * 9)
    account = client.get("/api/v1/auth/me").json()
    account = account.get("account", account)["id"]
    subscription(monkeypatch, account, ("base", -1, 30, 2), ("addon", -1, 30, 1))
    for vin in vins(2):
        with pytest.raises(HTTPException):
            lookup(vin)
    for vin in vins(3):
        assert lookup(vin)[0]
    with pytest.raises(HTTPException) as limit:
        lookup(vins(1, 20)[0])
    assert limit.value.status_code == 429 and "3 із 3" in limit.value.detail and len(calls) == 5
    assert lookup(vins(1)[0])[1] is True  # a known VIN stays free
    # The next paid period opens the places again; the old receipts no longer count.
    subscription(monkeypatch, account, ("base", -30, 29, 2), ("base", 0, 30, 2))
    assert lookup(vins(1, 20)[0])[0] and len(calls) == 6


def test_account_without_a_subscription_has_a_small_free_allowance(client, monkeypatch):
    monkeypatch.setenv("WAREHOUSE_VIN_FREE_LIMIT", "1")
    lookup, calls = refused_lookup(client, monkeypatch, 500, 200)
    with pytest.raises(HTTPException):
        lookup(vins(1)[0])  # the provider failed: nothing is charged to the account
    assert lookup(vins(1, 20)[0])[0]
    with pytest.raises(HTTPException) as limit:
        lookup(vins(1, 30)[0])
    assert limit.value.status_code == 429 and "безкоштовних" in limit.value.detail and len(calls) == 2


def test_result_is_not_shared_without_a_confirmed_right(client, monkeypatch):
    lookup, calls = refused_lookup(client, monkeypatch, 200, 200)
    assert lookup()[1] is False and lookup()[1] is True and len(calls) == 1
    client.post("/api/v1/auth/logout")
    other = signup(client, "other@example.test")["id"]
    with Session(engine()) as db:
        assert plan_parts_vin.cached_identities(db, VIN, other) is None
        monkeypatch.setenv("WAREHOUSE_VIN_SHARED_CACHE_APPROVED", "true")
        assert plan_parts_vin.cached_identities(db, VIN, other)


def test_attempts_are_limited_even_without_tokens(client, monkeypatch):
    lookup, calls = refused_lookup(client, monkeypatch, *[402] * 30)
    for _ in range(plan_parts_vin.DAILY_ATTEMPTS):
        with pytest.raises(HTTPException) as refused:
            lookup()
        assert refused.value.status_code == 503
    with pytest.raises(HTTPException) as limit:
        lookup()
    assert limit.value.status_code == 429 and len(calls) == plan_parts_vin.DAILY_ATTEMPTS
