"""CRM Data Studio proxy: platform administration only, the hub is reached server to server, commands carry who gave them."""
import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.control_center import data_studio, security as sec


class Staff:
    def __init__(self, role, username="owner.one"):
        self.role, self.username = role, username


@pytest.fixture
def world(monkeypatch):
    sent = []
    monkeypatch.setenv("CONTROL_CENTER_DATA_STUDIO_URL", "https://hub.test")
    monkeypatch.setenv("CONTROL_CENTER_DATA_STUDIO_TOKEN", "m" * 40)

    def handler(request):
        sent.append(request)
        if request.method == "POST":
            return httpx.Response(201, json={"id": "c1"})
        return httpx.Response(200, json={"agents": [], "price_queue": {}})

    real = httpx.Client
    monkeypatch.setattr(data_studio.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    who = {"staff": Staff("Owner")}
    app = FastAPI()
    data_studio.add(app)
    app.dependency_overrides[sec.identity] = lambda: who["staff"]
    return TestClient(app), sent, who


def test_owner_reads_and_commands_through_the_hub(world):
    client, sent, who = world
    assert client.get("/data-studio").json() == {"agents": [], "price_queue": {}}
    r = client.post("/data-studio/agents/d13-srv/commands", json={"type": "queue.pause", "args": {}})
    assert r.status_code == 201
    assert sent[-1].headers["authorization"] == "Bearer " + "m" * 40 and b'"issued_by":"owner.one"' in sent[-1].content.replace(b" ", b"")


@pytest.mark.parametrize("role", ["Manager", "Support", "Finance"])
def test_others_are_refused(world, role):
    client, sent, who = world
    who["staff"] = Staff(role)
    assert client.get("/data-studio").status_code == 403
    assert client.post("/data-studio/agents/d13-srv/commands", json={"type": "queue.start"}).status_code == 403
    assert not sent


def test_unknown_commands_and_odd_agents_never_reach_the_hub(world, monkeypatch):
    client, sent, who = world
    assert client.post("/data-studio/agents/d13-srv/commands", json={"type": "shell", "args": {}}).status_code == 422
    assert client.get("/data-studio/agents/..%2Fx/metrics").status_code == 404
    assert not sent
    monkeypatch.setenv("CONTROL_CENTER_DATA_STUDIO_URL", "http://hub.test")
    assert client.get("/data-studio").status_code == 503


def test_evidence_summary_and_warehouse_commands_go_through_the_hub(world):
    client, sent, who = world
    assert client.get("/data-studio/evidence").status_code == 200 and sent[-1].url.path == "/v1/studio/evidence/summary"
    for kind, agent in (("queue.list", "d13-srv"), ("evidence.send", "d13-srv"), ("warehouse.sync", "warehouse")):
        assert client.post(f"/data-studio/agents/{agent}/commands", json={"type": kind, "args": {}}).status_code == 201
    assert client.post("/data-studio/agents/warehouse/commands", json={"type": "shell", "args": {}}).status_code == 422
    who["staff"] = Staff("Support")
    assert client.get("/data-studio/evidence").status_code == 403
