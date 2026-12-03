"""VIN receipts share only provider identity, even across concurrent workspaces."""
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
    assert set(observed[0]) == {"kind", "manufacturer_id", "model_id", "source_modification_id", "manufacturer", "model"}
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


def test_daily_limit_counts_paid_lookups_not_refusals(client, monkeypatch):
    lookup, calls = refused_lookup(client, monkeypatch, 402, 402, *[200] * 5)
    vins = [f"WBAAAAAAAAAAAAA{n:02}" for n in range(10, 17)]
    for vin in vins[:2]:
        with pytest.raises(HTTPException):
            lookup(vin)
    for vin in vins[:4]:
        assert lookup(vin)[0]
    with pytest.raises(HTTPException) as limit:
        lookup(vins[5])
    assert limit.value.status_code == 429 and len(calls) == 6
    assert lookup(vins[0])[1] is True  # a known VIN stays free


def test_attempts_are_limited_even_without_tokens(client, monkeypatch):
    lookup, calls = refused_lookup(client, monkeypatch, *[402] * 30)
    for _ in range(plan_parts_vin.DAILY_ATTEMPTS):
        with pytest.raises(HTTPException) as refused:
            lookup()
        assert refused.value.status_code == 503
    with pytest.raises(HTTPException) as limit:
        lookup()
    assert limit.value.status_code == 429 and len(calls) == plan_parts_vin.DAILY_ATTEMPTS
