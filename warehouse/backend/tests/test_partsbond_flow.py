"""PartsBond end to end over the real API and PostgreSQL, with a synthetic provider (no network, no credits).

Acceptance matrix: new VIN → busy refusal → one-click repeat → EPC in the background → picture and diagrams → car without any TecDoc
modification → plan with factory OEM even with functions missing from the Master → another company reuses everything without a
request → the same with the API switched off and a zero budget → after a «redeploy» → access managed by the platform owner in the CRM.
"""
import io
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import Vehicle, VinEvidenceSnapshot as Evidence
from app.partsbond import media, transport
from app.services import partsbond_epc as epc, vehicle_source, vin_management as vm
from conftest import signup
from test_catalogue_contract_release import catalogue, response, source  # noqa: F401
from test_constructive_integration import new  # noqa: F401

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "vin_management_tests"))
import partsbond_sample as sample  # noqa: E402

VIN = sample.VIN
NODES = {**sample.NODES, "part:3:35:N9": [[sample.part("1", "9009001", "Fog lamp", mark=0)]]}


def answer_for(method, params):
    if method == "vin":
        return sample.vin_answer()
    if method == "group":
        return dict(code=1, data=sample.GROUPS)
    if method == "structure":
        key = f"structure:{params['num']}:root" if "subgroup" not in params else f"structure:{params['num']}:{params['subgroup']}:{params['level']}:{params['full_condition_path']}"
        return dict(code=1, data=sample.STRUCTURE[key])
    key = f"part:{params['num']}:{params['subgroup']}:{params['mid']}"
    return sample.node_answer(key, NODES[key])


@pytest.fixture
def provider(monkeypatch, new):
    """Every PartsBond request is answered here and counted. ``busy`` answers code 5 to that many VIN requests first."""
    calls = SimpleNamespace(items=[], busy=1)

    def get(self, method, params):
        calls.items.append(method)
        if method == "vin" and calls.busy:
            calls.busy -= 1
            return json.dumps(dict(code=5, data=[], msg="busy")).encode()
        return json.dumps(answer_for(method, params)).encode()

    def picture(url, *_, **__):
        out = io.BytesIO()
        Image.new("RGBA", (400, 200), (0, 0, 0, 0)).save(out, "PNG") if "bigfiles" in url else Image.new("RGB", (1000, 500), "white").save(out, "PNG")
        return out.getvalue()

    monkeypatch.setattr(transport.Client, "get", get)
    monkeypatch.setattr(media, "download", picture)
    import app.config
    monkeypatch.setattr(app.config, "is_staging", lambda: True)          # PartsBond and the VIN decoder as on staging, hosts as in tests
    for key, value in dict(WAREHOUSE_REGISTRATION_ENABLED="true", WAREHOUSE_VEHICLE_SOURCES_ENABLED="true", WAREHOUSE_VIN_PARTSBOND_LIVE="true",
                           WAREHOUSE_VIN_PARTSBOND_OPEN_ID="synthetic", WAREHOUSE_VIN_PARTSBOND_API_TOKEN="a" * 32,
                           WAREHOUSE_VIN_PARTSBOND_BUDGET_CREDITS="2000", WAREHOUSE_VIN_PARTSBOND_DAILY_LIMIT="10", WAREHOUSE_VIN_PARTSBOND_ACCOUNTS="").items():
        monkeypatch.setenv(key, value)
    with Session(engine()) as db, db.begin():
        files = {"names.tsv": sample.NAMES, "equipment.tsv": "\n".join(f"{o['code']}|{o['group']}|{'+' if o['present'] else '-'}|{o['name']}" for o in sample.OPTIONS),
                 "node_conflicts.tsv": "headlight halogen|JB05|авто зі світлодіодними фарами"}
        db.add(Evidence(provider="partsbond", vin=epc.CONFIG_VIN, contract_version=epc.MAPPING_VERSION, source=epc.MAPPING, status="configured",
                        vehicle=dict(files={k: epc._gz(v) for k, v in files.items()}), missing=[], logo_field_available=False))
    vehicle_source._packages.clear()
    yield calls
    from app.services import vehicle_images
    for thread in [*epc._threads.values(), *vehicle_images.RUNNING]:   # nothing of this test may write into the next one
        thread.join(timeout=30)


def owner_access(email):
    """The platform owner grants paid access in the CRM (vinbase.access), no Railway change."""
    with Session(engine()) as db, db.begin():
        state = vm.operation(db, SimpleNamespace(role="Owner", workspace_id=None, action="vinbase.access", actor_id="crm-owner",
                                                 args=dict(email=email, enabled=True), reason="Платний тест власника"))
    return state


def decode(client):
    return response(client.post("/api/v1/vehicles/vin/decode", params={"vin": VIN}))


def add_car(client):
    decoded = decode(client)
    car = decoded["vehicle"]
    return response(client.post("/api/v1/vehicles", json=dict(manufacturer=car["manufacturer"], model=car["model"], year=car.get("year"), vin=VIN,
                                                                vin_resolution=dict(context=decoded["resolution_context"]))), 201)


def wait_ready(client):
    for _ in range(240):
        state = response(client.get("/api/v1/vehicles/vin/partsbond/epc", params={"vin": VIN}))
        if state["job"] and state["job"]["status"] not in ("queued", "running", "building"):
            return state
        time.sleep(0.25)
    pytest.fail("the catalogue walk did not finish")


def raw_rows():
    with Session(engine()) as db:
        return db.scalar(select(func.count()).select_from(Evidence).where(Evidence.source == epc.RAW))


def factory_oem(client, vehicle):
    payload = catalogue(client, vehicle)["pinned"]
    return payload, sorted({o["code"] for t in payload["types"] for o in t["oem"] if o["source"] == vehicle_source.SOURCE or vehicle_source.SOURCE in o.get("also_from", [])})


def test_the_whole_partsbond_chain_over_the_api(client, provider, monkeypatch):
    owner = signup(client, "pavlo@example.test")
    # 13. access is granted in the CRM; before that nothing can be bought
    state = decode(client)["partsbond"]
    assert state["paid_allowed"] is False
    assert any(a["email"] == "pavlo@example.test" for a in owner_access("pavlo@example.test")["paid_accounts"])
    state = decode(client)["partsbond"]
    assert state["paid_allowed"] and not state["saved"]["vin"] and state["budget"]["available_credits"] == 2000 and state["budget"]["blocked_reason"] is None

    # 1, 5. a new VIN: the provider is busy, the next click is one new paid request, the earlier reserve is kept
    busy = client.post("/api/v1/vehicles/vin/partsbond/decode", json=dict(vin=VIN, request_key="request-0000000001", confirmed=True))
    assert busy.status_code == 409 and busy.json()["detail"] == "Сервіс тимчасово недоступний"
    state = decode(client)["partsbond"]
    assert state["vin_attempt"]["busy"] and state["vin_attempt"]["can_retry"]
    repeat = response(client.post("/api/v1/vehicles/vin/partsbond/decode", json=dict(vin=VIN, request_key="request-0000000002", confirmed=True)))
    assert repeat["vehicle"]["model"] == "D90" and repeat["partsbond"]["saved"]["vin"] and provider.items == ["vin", "vin"]

    # the factory catalogue: no TecDoc choice, a background walk, a live counter, the package, the picture and the diagrams
    started = response(client.post("/api/v1/vehicles/vin/partsbond/epc", json=dict(vin=VIN, max_credits=2000)))
    assert started["job"]["status"] in ("queued", "running", "building", "ready")
    done = wait_ready(client)
    assert done["job"]["status"] == "ready", done["job"]
    assert done["job"]["package"]["parts"] > 0 and done["job"]["package"]["tree"]["complete"]
    assert done["job"]["package"]["unresolved"] >= 1                                  # 9. «Тримач демонстраційний» has no Master type
    assert provider.items.count("part") == 4 and provider.items.count("vin") == 2
    for _ in range(80):                                                               # diagrams come right after «ready»
        if (response(client.get("/api/v1/vehicles/vin/partsbond/epc", params={"vin": VIN}))["job"] or {}).get("schemes"):
            break
        time.sleep(0.25)
    with Session(engine()) as db:
        assert vm.settings(db)["reserved_credits"] == 80 + 80 + 9                      # two VIN requests (one busy) and nine catalogue requests

    # 3, 8. the car without any modification: plan from the Master + factory OEM, the factory picture on the card
    vehicle = add_car(client)
    assert "oracle_vehicle_identity" not in (vehicle.get("dismantling_v3") or {})
    payload, codes = factory_oem(client, vehicle)
    assert payload["vehicle_source"]["sha256"] == done["package"]["sha256"] and {"9001001", "9001002", "9003002"} <= set(codes)
    assert vehicle["reference_image"]["kind"] == "factory_render"
    items = response(client.get(f'/api/v1/vehicles/{vehicle["id"]}/assemblies'))["items"]
    assert any((i.get("part_reference") or {}).get("schemes") for i in items), "factory diagrams are shown on plan rows"
    bought = list(provider.items)
    saved_rows = raw_rows()
    client.post("/api/v1/auth/logout")

    # 10. another company: the same VIN, the same catalogue and picture, nothing bought
    signup(client, "other@example.test")
    other = decode(client)
    assert other["partsbond"]["paid_allowed"] is False and other["partsbond"]["package"]["parts"] == done["package"]["parts"] and "budget" not in other["partsbond"]
    refused = client.post("/api/v1/vehicles/vin/partsbond/decode", json=dict(vin=VIN, request_key="request-0000000003", confirmed=True))
    assert refused.status_code == 403
    second = add_car(client)
    assert factory_oem(client, second)[1] == codes and second["reference_image"] == vehicle["reference_image"]
    assert provider.items == bought and raw_rows() == saved_rows
    client.post("/api/v1/auth/logout")

    # 11, 12. the API switched off, a zero budget and a «redeploy» (process caches gone): still everything from the database
    monkeypatch.setenv("WAREHOUSE_VIN_PARTSBOND_LIVE", "false")
    with Session(engine()) as db, db.begin():
        vm.configure(db, dict(budget_credits=0, daily_limit=0), "crm-owner", "Нульовий бюджет")
    vehicle_source._packages.clear()
    signup(client, "third@example.test")
    third = add_car(client)
    assert factory_oem(client, third)[1] == codes and provider.items == bought
    with Session(engine()) as db:
        assert len({v.account_id for v in db.scalars(select(Vehicle).where(Vehicle.vin == VIN))}) == 3   # three companies, three own cars
    assert owner["id"]


def test_a_paid_answer_that_cannot_fill_the_card_is_never_bought_again(client, provider, monkeypatch):
    """The answer is code 1 but has no make/model the card can use: it is kept and the catalogue still loads from it."""
    signup(client, "pavlo@example.test")
    owner_access("pavlo@example.test")
    provider.busy = 0
    broken = sample.vin_answer()
    broken["standard"] = {}
    broken["data"]["brandCode"] = "unknownbrand"

    def get(self, method, params):
        provider.items.append(method)
        return json.dumps(broken if method == "vin" else answer_for(method, params)).encode()
    monkeypatch.setattr(transport.Client, "get", get)
    first = client.post("/api/v1/vehicles/vin/partsbond/decode", json=dict(vin=VIN, request_key="request-0000000011", confirmed=True))
    state = decode(client)["partsbond"]
    assert first.status_code == 200 and state["saved"]["vin"], (first.status_code, first.text)                    # the factory answer is in the shared store
    assert "vin_attempt" not in state                                                # nothing more to buy for the VIN itself
    response(client.post("/api/v1/vehicles/vin/partsbond/epc", json=dict(vin=VIN, max_credits=2000)))
    assert wait_ready(client)["job"]["status"] == "ready" and provider.items.count("vin") == 1
