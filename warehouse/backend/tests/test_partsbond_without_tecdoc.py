"""A VIN whose modification is missing from TecDoc/Oracle: the factory catalogue of PartsBond alone forms the card and the plan.

Synthetic data only. The package carries the VIN's own identity (brand code, catalogue id, make, model), no directory id.
"""
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import PlanPartsResponse, Vehicle, VinEvidenceSnapshot
from app.services import plan_parts_vin, vehicle_source as vs, vin_lookup
from conftest import signup
from test_catalogue_contract_release import catalogue, response, source  # noqa: F401
from test_constructive_integration import new  # noqa: F401
from test_vehicle_source import REAL_LOOKUP, package, save, saved  # noqa: F401

VIN = "YV4A22RL1K9990001"
OWN = dict(kind="passenger", source="partsbond_vin", brand="volvos", mcid="opaque/catalogue==", manufacturer="VOLVO", model="XC60 II",
           name="B5 Mild-Hybrid AWD")


@pytest.fixture
def no_requests(monkeypatch, saved):
    def refuse(*args, **kwargs):
        pytest.fail("no request may be sent for a saved VIN")

    monkeypatch.setattr(vin_lookup, "lookup", REAL_LOOKUP)
    monkeypatch.setattr(vin_lookup, "_lookup", refuse)
    monkeypatch.setattr(plan_parts_vin, "_receipts", refuse)


def own_package(**changes):
    return {**package(), "vin": VIN, "identities": [OWN], "report": dict(manufacturer="VOLVO", model="XC60 II", year=2019, fuel_type="Бензин"), **changes}


def add_without_modification(client):
    decoded = response(client.post("/api/v1/vehicles/vin/decode", params={"vin": VIN}))
    assert decoded["plan_parts_identities"] == [], "the own identity is not a TecDoc modification to choose"
    car = decoded["vehicle"]
    vehicle = response(client.post("/api/v1/vehicles", json=dict(
        manufacturer=car["manufacturer"], model=car["model"], year=car["year"], vin=VIN,
        vin_resolution=dict(context=decoded["resolution_context"]))), 201)
    return decoded, vehicle


def test_a_car_missing_from_tecdoc_is_added_with_its_factory_plan_and_shared(client, no_requests):
    sha = save(own_package())
    seen = []
    for email in (None, "other-client@example.test"):                  # the fixture is already signed in as the first client
        if email:
            signup(client, email)
        decoded, vehicle = add_without_modification(client)
        assert decoded["vehicle"]["model"] == "XC60 II" and decoded["cached"]
        state = (vehicle.get("dismantling_v3") or {})
        assert "oracle_vehicle_identity" not in state                       # no directory id was invented
        payload = catalogue(client, vehicle)["pinned"]
        assert payload["vehicle_source"]["sha256"] == sha
        factory = {t["name_uk"]: sorted(o["code"] for o in t["oem"] if o["source"] == vs.SOURCE or vs.SOURCE in o.get("also_from", []))
                   for t in payload["types"] if vs.SOURCE in t["sources"]}
        assert factory["Генератор"] == ["GEN0001"] and factory["Основна фара"] == ["LAMPL01", "LAMPR01"]
        items = response(client.get(f'/api/v1/vehicles/{vehicle["id"]}/assemblies'))["items"]
        assert any(i["reference_oem"] == "GEN0001" for i in items)
        assert vehicle["reference_image"]["kind"] == "factory_render"
        seen.append((sorted(factory.items()), sorted((i["name"], i["position"], i["reference_oem"]) for i in items)))
        client.post("/api/v1/auth/logout")
    assert seen[0] == seen[1], "the other client gets the same saved factory data"
    with Session(engine()) as db:
        sources = dict(db.execute(select(VinEvidenceSnapshot.source, func.count()).group_by(VinEvidenceSnapshot.source)).all())
        assert sources.get("vehicle_source") == 1, "one shared copy"
        assert not sources.get("partsbond_raw") and not sources.get("crm_paid_reservation"), "nothing bought"
        assert not db.scalar(select(func.count()).select_from(PlanPartsResponse))
        assert len({v.account_id for v in db.scalars(select(Vehicle).where(Vehicle.vin == VIN))}) == 2


def test_an_own_identity_without_its_catalogue_id_is_refused():
    vs.check(own_package())
    with pytest.raises(vs.PackageError):
        vs.check(own_package(identities=[{k: v for k, v in OWN.items() if k != "mcid"}]))
    with pytest.raises(vs.PackageError):
        vs.check(own_package(identities=[dict(OWN, source_modification_id=107555)]))   # no mixing with a directory id   # no mixing with a directory id
