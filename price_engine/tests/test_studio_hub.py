"""Data Studio hub: agent heartbeat and commands, metrics without invented history, tokens kept apart."""
import os

import pytest
from fastapi.testclient import TestClient

from price_engine.job_queue import JobQueue
from price_engine.server import create_app

TOKENS = dict(client_token="c" * 40, audit_token="a" * 40, worker_token="w" * 40, signing_key="s" * 40,
              studio_agent_token="g" * 40, studio_admin_token="m" * 40)
AGENT, ADMIN = {"Authorization": "Bearer " + "g" * 40}, {"Authorization": "Bearer " + "m" * 40}
POSTGRES = os.getenv("PRICE_QUEUE_TEST_POSTGRES", "")


@pytest.fixture(params=["sqlite", "postgres"])
def http(tmp_path, request):
    if request.param == "sqlite":
        return TestClient(create_app(JobQueue(tmp_path / "q.sqlite3"), **TOKENS))
    if not POSTGRES.endswith("_test"):
        pytest.skip("PRICE_QUEUE_TEST_POSTGRES is not a *_test database")
    import psycopg
    with psycopg.connect(POSTGRES, autocommit=True) as db:
        db.execute("DROP SCHEMA IF EXISTS price_queue CASCADE")
    return TestClient(create_app(JobQueue(POSTGRES), **TOKENS))


def beat(http, **state):
    r = http.post("/v1/studio/agent/heartbeat", json=dict(agent_id="d13-srv", state=state), headers=AGENT)
    assert r.status_code == 200, r.text
    return r.json()["commands"]


def test_a_command_reaches_the_agent_once_and_its_answer_is_kept(http):
    assert beat(http, worker="stopped", queue={"queued": 523}) == []
    agents = http.get("/v1/studio/agents", headers=ADMIN).json()
    assert agents["agents"][0]["online"] and agents["agents"][0]["state"]["queue"] == {"queued": 523} and "jobs" in agents["price_queue"]
    made = http.post("/v1/studio/agents/d13-srv/commands", json=dict(type="queue.pause", issued_by="owner"), headers=ADMIN)
    assert made.status_code == 201
    taken = beat(http, worker="running")
    assert [c["type"] for c in taken] == ["queue.pause"] and beat(http) == []  # given once
    done = http.post(f"/v1/studio/agent/commands/{taken[0]['id']}/result", json=dict(agent_id="d13-srv", state="done", result=dict(paused=True)), headers=AGENT)
    assert done.status_code == 204
    listed = http.get("/v1/studio/agents/d13-srv/commands", headers=ADMIN).json()["commands"]
    assert (listed[0]["state"], listed[0]["result"], listed[0]["issued_by"]) == ("done", {"paused": True}, "owner")


def test_unknown_or_repeated_writing_commands_are_refused(http):
    assert http.post("/v1/studio/agents/d13-srv/commands", json=dict(type="shell", args={"cmd": "rm"}), headers=ADMIN).status_code == 422
    assert http.post("/v1/studio/agents/d13-srv/commands", json=dict(type="queue.start"), headers=ADMIN).status_code == 201
    assert http.post("/v1/studio/agents/d13-srv/commands", json=dict(type="queue.start"), headers=ADMIN).status_code == 409


def test_measured_hours_are_not_replaced_by_reconstructed_ones(http):
    hour = "2026-11-29T15:00:00Z"
    post = lambda source, offers: http.post("/v1/studio/agent/metrics", json=dict(agent_id="d13-srv", source=source, hours=[dict(hour=hour, offers=offers)]), headers=AGENT)
    assert post("history", 100).status_code == 200
    assert post("measured", 120).status_code == 200
    assert post("history", 90).status_code == 200
    rows = http.get("/v1/studio/agents/d13-srv/metrics", headers=ADMIN).json()["hours"]
    assert rows == [dict(hour=hour, source="measured", offers=120)]
    assert post("measured", "bad").status_code == 200 and http.post("/v1/studio/agent/metrics", json=dict(agent_id="d13-srv", source="x", hours=[]), headers=AGENT).status_code == 422


def test_every_token_opens_only_its_own_door(http):
    assert http.get("/v1/studio/agents", headers=AGENT).status_code == 401
    assert http.post("/v1/studio/agent/heartbeat", json=dict(agent_id="x", state={}), headers=ADMIN).status_code == 401
    client = {"Authorization": "Bearer " + "c" * 40}
    assert http.get("/v1/studio/agents", headers=client).status_code == 401
    assert http.get("/v1/status", headers=ADMIN).status_code == 401


CLIENT = {"Authorization": "Bearer " + "c" * 40}
META = dict(catalogue="volvo-xc60-2018-2023", source="aleto", manufacturer="VOLVO", model="XC60", generation="II", year_from=2018, year_to=2023,
            status="partial", offers_total=3)


def part(http, batch, number, parts, articles):
    offers = [dict(article=a, title=f"Фара ліва Volvo XC60 18-23 {a}", oem="31655852", condition="Б/В", price_uah=1000.0, paths=[["Освітлення", "Фари"]])
              for a in articles]
    return http.post("/v1/studio/agent/evidence", json=dict(agent_id="d13-srv", batch=batch, part=number, parts=parts, meta=META, offers=offers), headers=AGENT)


def test_evidence_reaches_the_warehouse_after_its_cursor_and_a_newer_batch_replaces_the_older(http):
    first, second = "a" * 64, "b" * 64
    assert part(http, first, 1, 2, ["1", "2"]).json() == {"stored": True}
    assert part(http, first, 1, 2, ["1", "2"]).json() == {"stored": False}       # the same part again
    assert part(http, first, 2, 2, ["3"]).status_code == 200
    read = http.get("/v1/studio/evidence?after=0", headers=CLIENT).json()["parts"]
    assert [(p["part"], len(p["offers"]), p["model"], p["generation"]) for p in read] == [(1, 2, "XC60", "II"), (2, 1, "XC60", "II")]
    assert http.get(f"/v1/studio/evidence?after={read[-1]['seq']}", headers=CLIENT).json()["parts"] == []
    assert part(http, second, 1, 1, ["1", "2", "3", "4"]).status_code == 200
    left = http.get("/v1/studio/evidence?after=0", headers=CLIENT).json()["parts"]
    assert [p["batch"] for p in left] == [second]
    summary = http.get("/v1/studio/evidence/summary", headers=ADMIN).json()["catalogues"]
    assert summary[0]["offers"] == 4 and summary[0]["received"] == summary[0]["parts"] == 1


def test_evidence_and_demand_keep_their_roles_and_hold_no_personal_data(http):
    assert part(http, "c" * 64, 1, 1, ["1"]).status_code == 200
    assert http.get("/v1/studio/evidence", headers=AGENT).status_code == 401
    assert http.post("/v1/studio/agent/evidence", json={}, headers=CLIENT).status_code == 401
    bad = dict(agent_id="d13-srv", batch="d" * 64, part=1, parts=1, meta=META, offers=[dict(article="1", title="x", vin="WVW")])
    assert http.post("/v1/studio/agent/evidence", json=bad, headers=AGENT).status_code == 422
    rows = [dict(manufacturer="VOLVO", model="XC60", year=2022, vehicles=2), dict(manufacturer="AUDI", model="Q7", year=None)]
    assert http.post("/v1/studio/demand", json=dict(vehicles=rows), headers=CLIENT).json() == {"stored": 2}
    assert http.post("/v1/studio/demand", json=dict(vehicles=[dict(manufacturer="VOLVO", model="XC60", vin="X")]), headers=CLIENT).status_code == 422
    got = http.get("/v1/studio/agent/demand", headers=AGENT).json()["vehicles"]
    assert [(v["model"], v["vehicles"]) for v in got] == [("XC60", 2), ("Q7", 1)]


def test_the_warehouse_reports_with_the_client_token_and_takes_only_its_commands(http):
    assert http.post("/v1/studio/warehouse/state", json=dict(state=dict(cursor=3)), headers=CLIENT).json() == {"commands": []}
    assert http.post("/v1/studio/warehouse/state", json=dict(state={}), headers=AGENT).status_code == 401
    assert http.post("/v1/studio/agents/warehouse/commands", json=dict(type="warehouse.sync", issued_by="owner"), headers=ADMIN).status_code == 201
    taken = http.post("/v1/studio/warehouse/state", json=dict(state=dict(cursor=3)), headers=CLIENT).json()["commands"]
    assert [c["type"] for c in taken] == ["warehouse.sync"]
    done = http.post(f"/v1/studio/warehouse/commands/{taken[0]['id']}/result", json=dict(state="done", result=dict(parts=7)), headers=CLIENT)
    assert done.status_code == 204
    agents = {a["id"]: a for a in http.get("/v1/studio/agents", headers=ADMIN).json()["agents"]}
    assert agents["warehouse"]["state"] == {"cursor": 3}
