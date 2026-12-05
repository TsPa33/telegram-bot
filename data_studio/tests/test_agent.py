"""CRM agent against the real hub (in process) and a copy of the real Studio database. No network, no systemctl."""
import os
import shutil
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import agent as studio_agent  # noqa: E402
from price_engine.job_queue import JobQueue  # noqa: E402
from price_engine.server import create_app  # noqa: E402

SNAPSHOT = Path(os.environ.get("SNAPSHOT_DB", ""))
pytestmark = pytest.mark.skipif(not SNAPSHOT.is_file(), reason="SNAPSHOT_DB is required")
TOKENS = dict(client_token="c" * 40, audit_token="a" * 40, worker_token="w" * 40, signing_key="s" * 40,
              studio_agent_token="g" * 40, studio_admin_token="m" * 40)
ADMIN = {"Authorization": "Bearer " + "m" * 40}


@pytest.fixture
def world(tmp_path):
    db = tmp_path / "local_aleto.sqlite3"
    shutil.copyfile(SNAPSHOT, db)
    hub = TestClient(create_app(JobQueue(tmp_path / "hub.sqlite3"), **TOKENS))

    def forward(request):
        r = hub.request(request.method, request.url.path, content=request.content, headers=dict(request.headers))
        return httpx.Response(r.status_code, content=r.content, headers=r.headers)

    calls = []

    def runner(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=1, stdout="", stderr="sudo: a password is required")

    config = dict(hub_url="https://hub.test", agent_id="d13-srv", database=str(db), backup_dir=str(tmp_path / "backup"),
                  studio_dir=os.environ.get("STUDIO_DIR", ""), point_search_dir=str(tmp_path / "ps"), engine_path="")
    agent = studio_agent.Agent(config, "g" * 40, transport=httpx.MockTransport(forward), runner=runner)
    return SimpleNamespace(agent=agent, hub=hub, db=db, calls=calls)


def command(world, kind, **args):
    assert world.hub.post("/v1/studio/agents/d13-srv/commands", json=dict(type=kind, args=args), headers=ADMIN).status_code == 201


def last(world):
    return world.hub.get("/v1/studio/agents/d13-srv/commands?limit=1", headers=ADMIN).json()["commands"][0]


def test_state_counters_and_dated_history_reach_the_hub(world):
    before = world.db.read_bytes()
    world.agent.tick()
    agents = world.hub.get("/v1/studio/agents", headers=ADMIN).json()["agents"]
    state = agents[0]["state"]
    assert agents[0]["online"] and state["queue"]["queue"]["paused"] == 1 and state["counters"]["price_history"] == 304110
    hours = world.hub.get("/v1/studio/agents/d13-srv/metrics", headers=ADMIN).json()["hours"]
    dated = [h for h in hours if h["source"] == "history"]
    assert dated and dated[-1]["price_history"] == 304110 and all(a["price_history"] <= b["price_history"] for a, b in zip(dated, dated[1:]))
    assert hours[-1]["source"] == "measured" and hours[-1]["offers"] == 47546
    assert world.db.read_bytes() == before  # reporting never writes


def test_commands_without_sudo_are_refused_and_queue_rows_change_only_as_asked(world):
    command(world, "queue.start")
    world.agent.tick()
    started = last(world)
    assert started["state"] == "rejected" and started["error"].startswith("systemctl_not_allowed")
    assert world.calls == [["sudo", "-n", "/usr/bin/systemctl", "start", "carpot-aleto-queue.service"]]
    with sqlite3.connect(world.db) as con:
        first = con.execute("SELECT id FROM batch_queue WHERE status='queued' ORDER BY id LIMIT 1").fetchone()[0]
        failed = con.execute("SELECT count(*) FROM batch_queue WHERE status='failed'").fetchone()[0]
    command(world, "queue.priority", id=first, priority=7)
    world.agent.tick()
    command(world, "queue.retry")
    world.agent.tick()
    assert last(world)["result"] == {"requeued": failed}
    with sqlite3.connect(world.db) as con:
        assert con.execute("SELECT priority FROM batch_queue WHERE id=?", (first,)).fetchone()[0] == 7
        assert con.execute("SELECT count(*) FROM batch_queue").fetchone()[0] == 572
        assert con.execute("SELECT count(*) FROM price_history").fetchone()[0] == 304110


def test_the_information_base_is_searched_by_oem_with_price_history(world):
    command(world, "base.search", q="31493402")
    world.agent.tick()
    rows = last(world)["result"]["rows"]
    assert rows and rows[0]["oem"] == "31493402" and rows[0]["price_uah"] and rows[0]["history"]
    command(world, "base.search", q="ab")
    world.agent.tick()
    assert last(world)["state"] == "failed"
