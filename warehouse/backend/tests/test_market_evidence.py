"""Shared market evidence: hub -> Warehouse after a cursor, model line and generation by years, demand without personal data."""
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from price_engine.job_queue import JobQueue  # noqa: E402
from price_engine.server import create_app  # noqa: E402

from app.db import engine  # noqa: E402
from app.services import catalogue_contract, market_evidence  # noqa: E402

TOKENS = dict(client_token="c" * 40, audit_token="a" * 40, worker_token="w" * 40, signing_key="s" * 40,
              studio_agent_token="g" * 40, studio_admin_token="m" * 40)
AGENT = {"Authorization": "Bearer " + "g" * 40}


def offer(article, title, oem="", condition="Б/В", price=1000.0, paths=(("Кузов", "Бампер"),)):
    return dict(article=article, title=title, oem=oem, condition=condition, price_uah=price, paths=[list(p) for p in paths])


def meta(catalogue, years, total):
    return dict(catalogue=catalogue, source="aleto", manufacturer="VOLVO", model="XC60", generation="", year_from=years[0], year_to=years[1],
                status="partial", offers_total=total)


def hub_with_evidence(tmp_path):
    hub = TestClient(create_app(JobQueue(tmp_path / "hub.sqlite3"), **TOKENS))
    second = [offer("1", "Парктронік переднього бампера Volvo XC60 18-26", "31341344"),
              offer("2", "Фара ліва Volvo XC60 18-26", "31655852", paths=(("Освітлення", "Фари"),)),
              offer("3", "Фара ліва Volvo XC60 18-26 Новий аналог", "", condition="Новий аналог", price=500.0)]
    first = [offer("9", "Фара ліва Volvo XC60 09-13", "31299990")]
    for batch, part, parts, m, rows in (("a" * 64, 1, 2, meta("volvo-xc60-2018-2023", (2018, 2026), 3), second[:2]),
                                        ("a" * 64, 2, 2, meta("volvo-xc60-2018-2023", (2018, 2026), 3), second[2:]),
                                        ("b" * 64, 1, 1, meta("volvo-xc60-2009-2017", (2009, 2017), 1), first)):
        r = hub.post("/v1/studio/agent/evidence", json=dict(agent_id="d13-srv", batch=batch, part=part, parts=parts, meta=m, offers=rows), headers=AGENT)
        assert r.status_code == 200, r.text

    def forward(request):
        r = hub.request(request.method, request.url.path, params=dict(request.url.params), content=request.content, headers=dict(request.headers))
        return httpx.Response(r.status_code, content=r.content, headers=r.headers)

    return hub, httpx.Client(base_url="https://hub.test", transport=httpx.MockTransport(forward), headers={"Authorization": "Bearer " + "c" * 40})


def reset():
    with engine().begin() as conn:
        conn.execute(text("TRUNCATE market_evidence_offers, market_evidence_batches, market_evidence_cursor"))


def test_offers_reach_the_shared_table_once_and_each_generation_keeps_its_own(tmp_path, logged):
    reset()
    hub, http = hub_with_evidence(tmp_path)
    for model, year, donor in (("XC60 II (246)", 2022, "D-49"), ("XC60", 2012, "D-50"), ("XC60 II", 2022, "D-51")):
        assert logged.post("/api/v1/vehicles", json=dict(manufacturer="VOLVO", model=model, year=year, donor_id=donor)).status_code == 201
    with Session(engine()) as db:
        report = market_evidence.sync(db, http)
        assert report["demand"] == {"vehicles": 3, "keys": 2}
        assert (report["evidence"]["parts"], report["evidence"]["completed"]) == (3, ["volvo-xc60-2018-2023", "volvo-xc60-2009-2017"])
        assert market_evidence.pull(db, http)["parts"] == 0                        # nothing after the cursor
        second = SimpleNamespace(manufacturer="Volvo", model="XC60 II (246)", year=2022)
        first = SimpleNamespace(manufacturer="VOLVO", model="XC60", year=2012)
        assert [o["article"] for o in market_evidence.offers_for(db, second)] == ["1", "2", "3"]
        assert [o["article"] for o in market_evidence.offers_for(db, first)] == ["9"]
        assert market_evidence.offers_for(db, SimpleNamespace(manufacturer="VOLVO", model="XC60", year=None)) == []   # two generations: no guess
        account = db.scalar(text("SELECT id FROM accounts LIMIT 1"))
        saved = catalogue_contract.saved_aleto(db, account, second)
        assert [(o["article"], o["paths"]) for o in saved][:1] == [("1", [("Кузов", "Бампер")])]
        rows = market_evidence.demand(db)
        assert rows == [dict(manufacturer="VOLVO", model="XC60 II", year=2022, vehicles=2), dict(manufacturer="VOLVO", model="XC60", year=2012, vehicles=1)]
        assert set(rows[0]) == {"manufacturer", "model", "year", "vehicles"}       # no workspace, VIN, donor or stock
        got = hub.get("/v1/studio/agent/demand", headers=AGENT).json()["vehicles"]
        assert [(v["model"], v["vehicles"]) for v in got] == [("XC60 II", 2), ("XC60", 1)]


def test_a_newer_batch_replaces_withdrawn_offers_and_the_comparison_keeps_conditions_apart(tmp_path, logged):
    reset()
    hub, http = hub_with_evidence(tmp_path)
    with Session(engine()) as db:
        market_evidence.pull(db, http)
        newer = [offer("1", "Парктронік переднього бампера Volvo XC60 18-26", "31341344"),
                 offer("4", "Парктронік заднього бампера Volvo XC60 18-26", "31341344", price=1400.0)]
        assert hub.post("/v1/studio/agent/evidence", json=dict(agent_id="d13-srv", batch="c" * 64, part=1, parts=1,
                                                               meta=meta("volvo-xc60-2018-2023", (2018, 2026), 2), offers=newer), headers=AGENT).status_code == 200
        assert market_evidence.pull(db, http)["completed"] == ["volvo-xc60-2018-2023"]
        vehicle = SimpleNamespace(manufacturer="VOLVO", model="XC60 II (246)", year=2022)
        assert [o["article"] for o in market_evidence.offers_for(db, vehicle)] == ["1", "4"]
        result = market_evidence.compare(db, vehicle)
        assert (result["offers"], result["with_oem"], result["recognised"]) == (2, 2, 2)
        parking = [t for t in result["types"] if t["name_uk"] == "Датчик паркування"][0]
        assert parking["prices"] == {"used": dict(offers=2, low=1000.0, median=1200.0, high=1400.0)} and not parking["in_catalogue"]
        overview = market_evidence.overview(db)
        assert overview["offers"] == 3 and {c["state"] for c in overview["catalogues"]} == {"applied"}


def test_platform_routes_are_for_the_platform_administration_only(logged):
    assert logged.get("/api/v1/platform/market-evidence").status_code == 403
    assert logged.post("/api/v1/platform/market-evidence/sync").status_code == 403


def test_market_evidence_route_policy_is_explicit():
    from app.permissions import route_permissions

    assert route_permissions('GET', '/api/v1/platform/market-evidence', {}) == []
    assert route_permissions('POST', '/api/v1/platform/market-evidence/sync', {}) == []
    assert set(route_permissions('GET', '/api/v1/vehicles/{id}/market-comparison', {})) == {'vehicles.view', 'catalog.view'}
    assert set(route_permissions('POST', '/api/v1/vehicles/{id}/market-catalogue-refresh', {})) == {'vehicles.view', 'vehicles.edit', 'dismantling.manage', 'catalog.view'}
    assert route_permissions('GET', '/api/v1/platform/market-evidence/unknown', {}) == ['__deny__']
