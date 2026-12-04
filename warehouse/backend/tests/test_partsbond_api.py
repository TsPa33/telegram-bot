"""The factory catalogue tab: read only, per workspace, per VIN, without one provider request."""
import pytest
from sqlalchemy import text

import partsbond_sample as sample
from app.db import engine
from app.partsbond import transport
from conftest import signup

BASE = "/api/v1/vehicles/{}/factory-catalogue"


@pytest.fixture
def pilot(client, tmp_path, monkeypatch):
    user = signup(client)
    sample.built(tmp_path)
    monkeypatch.setenv("WAREHOUSE_VEHICLE_DATA_PROVIDER", "partsbond_cache")
    monkeypatch.setenv("WAREHOUSE_PARTSBOND_DIR", str(tmp_path))
    monkeypatch.setenv("WAREHOUSE_PARTSBOND_ACCOUNTS", user["id"])

    def refuse(*args, **kwargs):
        raise AssertionError("a provider request")

    monkeypatch.setattr(transport.Client, "__init__", refuse)
    created = client.post("/api/v1/vehicles", json=dict(manufacturer="DEMO", model="D90", year=2016, vin=sample.VIN, fuel_type="Дизель"))
    assert created.status_code == 201, created.text
    return client, created.json()["id"], user


def counts():
    with engine().connect() as db:
        return [db.scalar(text(f"select count(*) from {t}")) for t in ("parts", "operations", "dismantling_items", "plan_parts_responses")]


def test_every_view_is_read_only(pilot):
    client, id, _ = pilot
    before, base = counts(), BASE.format(id)
    answer = client.get(base)
    card = answer.json()
    assert card["available"] and {f["key"]: f["text"] for f in card["facts"]}["engine_code"] == "DEM20"
    assert "diagnostics" not in card and sample.MCID not in answer.text and card["private"] and card["equipment"][0]["items"]
    node, path, children = next(g for g in card["groups"] if g["name"] == "electrical system"), [], []
    while node["has_children"]:
        path.append(node["id"])
        children = client.get(f"{base}/nodes/{node['id']}").json()["children"]
        node = children[0]
    view = client.get(f"{base}/nodes/{node['id']}").json()
    assert len(path) == 3 and [c["id"] for c in view["path"]] == [*path, node["id"]] and view["name"] == "Світлодіодна фара"
    assert view["diagram"]["width"] == 1000 and view["diagram"]["has_image"] is False
    assert "remark" not in view["parts"][0] and view["parts"][0]["applicability"] == "condition_matched"
    assert [c["note"] for c in children if not c["available"]] == ["авто зі світлодіодними фарами", "інший варіант комплектації"]
    assert client.get(f"{base}/nodes/{node['id']}/diagram").status_code == 404
    assert client.get(f"{base}/nodes/unknown").status_code == 404
    found = client.get(base + "/search", params={"q": "900-1001"}).json()
    assert found["total"] == 1 and found["items"][0]["node"] == node["id"] and found["items"][0]["oem"] == "900 1001"
    assert client.get(base + "/search", params={"q": "фара"}).json()["total"] == 4
    plan = client.get(base + "/plan", params={"status": "confirmed"}).json()
    assert plan["total"] == 1 and plan["items"][0]["oem"] == ["9001002"]
    picture = client.get(base + "/image")
    assert picture.status_code == 200 and picture.headers["content-type"] == "image/webp"
    assert counts() == before


def test_a_filled_field_is_never_proposed_for_replacement(pilot):
    client, id, _ = pilot
    fields = {s["field"]: s["text"] for s in client.get(BASE.format(id)).json()["suggestions"]}
    assert fields == dict(transmission="Автомат", drive_type="AWD", engine_displacement_l="2.0", engine_code="DEM20")  # the owner wrote diesel
    assert client.patch(f"/api/v1/vehicles/{id}/specifications", json={**fields, "engine_displacement_l": 2.0}).status_code == 200
    assert client.get(BASE.format(id)).json()["suggestions"] == []
    assert client.get(f"/api/v1/vehicles/{id}").json()["fuel_type"] == "Дизель"


def test_off_by_default_and_closed_for_others(pilot, monkeypatch):
    client, id, user = pilot
    other = client.post("/api/v1/vehicles", json=dict(manufacturer="DEMO", model="D90", year=2016, vin="ZZZDEM0PK2G100002")).json()["id"]
    assert client.get(BASE.format(other)).json() == dict(available=False)
    assert client.get(BASE.format(other) + "/plan").status_code == 404
    monkeypatch.setenv("WAREHOUSE_VEHICLE_DATA_PROVIDER", "")
    assert client.get(BASE.format(id)).json() == dict(available=False) and client.get(BASE.format(id) + "/image").status_code == 404
    monkeypatch.setenv("WAREHOUSE_VEHICLE_DATA_PROVIDER", "partsbond_cache")
    client.post("/api/v1/auth/logout")
    assert client.get(BASE.format(id)).status_code == 401
    stranger = signup(client, "stranger@example.test")
    monkeypatch.setenv("WAREHOUSE_PARTSBOND_ACCOUNTS", user["id"] + "," + stranger["id"])
    assert client.get(BASE.format(id)).status_code == 404  # the same pilot list, another workspace's vehicle


def test_diagnostics_only_for_the_platform_administrator(pilot, monkeypatch):
    client, id, user = pilot
    monkeypatch.setenv("WAREHOUSE_CATALOG_PLATFORM_ADMIN_IDS", user["id"])
    assert client.get(BASE.format(id)).json()["diagnostics"]["stats"]["rows"] == 11
