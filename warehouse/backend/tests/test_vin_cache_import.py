"""Synthetic fixtures only; never include real client VINs in GitHub or CI."""
import csv
import hashlib
import io
import json
from zipfile import ZipFile
from copy import deepcopy

import pytest
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from app.db import engine
from app.models import Account, PlanPartsResponse, Vehicle, Part
from app.models.vin_evidence import VinEvidenceSnapshot
from app.services import vin_cache_import as cache, plan_parts_vin, vin_lookup, vehicle_source

VIN = "ZZZ00000000000001"
OTHER = "ZZZ00000000000002"


def make_row(vin=VIN, **extra):
    return {"VIN": vin, "Make": "VOLVO", "Model": "XC60", "ModelYear": "2020",
            "EngineModel": "B4204T (MP)", "EngineHP": "250", "ErrorCode": "0",
            "FuelTypePrimary": "Gasoline", **extra}


def make_zip(path, *, row=None, response=None, tamper=False, registry_vin=None):
    row = row or make_row()
    rows = [row]
    registry = [{**row, "VIN": registry_vin or row["VIN"],
                 "oracle_candidate_ids": "12345", "identity_status": "candidate"}]
    def csv_bytes(rs):
        stream = io.StringIO()
        writer = csv.DictWriter(stream, fieldnames=list(rs[0]))
        writer.writeheader()
        writer.writerows(rs)
        return stream.getvalue().encode()
    contents = {"CHECKPOINT.md": b"synthetic test", "vin_registry.json": json.dumps(registry).encode(),
                "vin_registry.csv": csv_bytes(registry), "raw/nhtsa/vpic_full.json": json.dumps(rows).encode(),
                "raw/nhtsa/vpic_summary.csv": csv_bytes(rows), "raw/nhtsa/errors.json": b"[]"}
    if response is not None:
        contents["raw/plan_parts/" + row["VIN"] + ".json"] = json.dumps(response).encode()
    manifest = "\n".join(hashlib.sha256(v).hexdigest() + "  " + k for k, v in contents.items()).encode()
    if tamper:
        contents["CHECKPOINT.md"] += b"tampered"
    with ZipFile(path, "w") as z:
        for name, body in contents.items():
            z.writestr(name, body)
        z.writestr("SHA256SUMS.txt", manifest)
    return path


def plan(vin=VIN, commercial=False):
    return {"success": True, "data": {"vin": vin, "vehicle_count": 1,
            "manufacturers": [{"manu_id": 120, "name": "VOLVO"}],
            "models": [{"manu_id": 120, "model_id": 1, "name": "XC60 II"}],
            "vehicles": [{"manu_id": 120, "model_id": 1, "car_id": 12345, "ktype": 12345,
                          "vehicle_type": "T5 AWD", "aftermarket_table": "COMMERCIAL_VEHICLES" if commercial else "PASSENGER_CARS",
                          "linkage_target_type": "P", "sub_linkage_type": "V"}]}}


def prepared(tmp_path, **kw):
    return cache.prepare_archive(make_zip(tmp_path / "fixture.zip", **kw), expected_count=1)


def workspace(db):
    return db.scalar(select(Account.id).where(Account.email == "owner@example.test"))


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


def no_network(*args, **kwargs):
    pytest.fail("unexpected provider call")


def test_archive_checks_and_provenance(tmp_path):
    result = prepared(tmp_path, response=plan())
    evidence = result[0][2]
    assert evidence["report"]["vehicle"]["engine"] == "B4204T (MP)"
    assert "engine_code" not in evidence["report"]["vehicle"]
    assert "drive_type" in evidence["report"]["missing_fields"]
    assert evidence["plan"]["status"] == "rights_pending"
    assert evidence["plan"]["identities"] == []
    assert evidence["candidates"]["oracle_candidate_ids"] == "12345"
    assert "plan_parts_identities" not in evidence["report"]
    assert prepared(tmp_path)[0][1] == prepared(tmp_path)[0][1]


@pytest.mark.parametrize("kw", [{"tamper": True}, {"registry_vin": OTHER},
                                 {"row": make_row(ErrorCode="5")}, {"response": plan(OTHER)}])
def test_invalid_archive(tmp_path, kw):
    with pytest.raises(cache.ImportError):
        prepared(tmp_path, **kw)


def test_commercial_never_active(tmp_path):
    path = make_zip(tmp_path / "bad.zip", response=plan(commercial=True))
    evidence = cache.prepare_archive(path, expected_count=1, plan_parts_approved=True)[0][2]
    assert evidence["plan"]["status"] == "rejected"
    assert evidence["plan"]["identities"] == []
    assert "raw" not in evidence["plan"]


def test_external_identity_kept_distinct(tmp_path):
    path = make_zip(tmp_path / "valid.zip", response=plan(), row=make_row(EngineModel="B4204T27"))
    evidence = cache.prepare_archive(path, expected_count=1, plan_parts_approved=True)[0][2]
    assert evidence["report"]["vehicle"]["engine_code"] == "B4204T27"
    assert evidence["plan"]["identities"][0]["source_modification_id"] == 12345
    assert "oracle_vehicle_identity" not in evidence


def test_transaction_readback_and_repeat(logged, tmp_path):
    batch = prepared(tmp_path)
    with Session(engine()) as db, db.begin():
        owner = workspace(db)
        assert cache.import_batch(db, owner, batch)["new"] == 1
        assert cache.lookup(db, owner, VIN) is None
        assert cache.import_batch(db, owner, batch, apply=True)["read_back"] == 1
    with Session(engine()) as db, db.begin():
        assert cache.lookup(db, owner, VIN)["report"]["cached"] is True
        assert cache.lookup(db, "00000000-0000-0000-0000-000000000001", VIN) is None
        assert cache.import_batch(db, owner, batch, apply=True)["unchanged"] == 1
        assert count(db, VinEvidenceSnapshot) == 1
        assert count(db, PlanPartsResponse) == count(db, Vehicle) == count(db, Part) == 0
    changed = prepared(tmp_path, row=make_row(EngineHP="251"))
    with pytest.raises(cache.ImportError):
        with Session(engine()) as db, db.begin():
            cache.import_batch(db, owner, changed, apply=True)
    with Session(engine()) as db:
        assert cache.lookup(db, owner, VIN)["report"]["vehicle"]["engine_power_hp"] == "250"


def test_route_import_bypasses_paid_and_free(logged, tmp_path, monkeypatch):
    batch = prepared(tmp_path)
    with Session(engine()) as db, db.begin():
        owner = workspace(db)
        cache.import_batch(db, owner, batch, apply=True)
        before = plan_parts_vin.spent(db, owner)
    monkeypatch.setenv("PLAN_PARTS_ENABLED", "true")
    monkeypatch.setattr(plan_parts_vin, "lookup", no_network)
    monkeypatch.setattr(vin_lookup, "lookup", no_network)
    for method in (logged.post, logged.get):
        reply = method("/api/v1/vehicles/vin/decode", params={"vin": VIN})
        assert reply.status_code == 200, reply.text
        data = reply.json()
        assert data["cached"] and data["vehicle"]["model"] == "XC60"
        assert data["resolution_context"]
    with Session(engine()) as db:
        assert plan_parts_vin.spent(db, owner) == before
        assert count(db, Vehicle) == count(db, Part) == 0


def test_unknown_vin_keeps_normal_path(logged, monkeypatch):
    calls = []
    monkeypatch.setenv("PLAN_PARTS_ENABLED", "true")
    def paid(db, who, vin):
        calls.append(vin)
        return [], False
    monkeypatch.setattr(plan_parts_vin, "lookup", paid)
    monkeypatch.setattr(vin_lookup, "lookup", lambda vin, **kw: cache.report(make_row(vin), "2026-01-01T00:00:00Z"))
    reply = logged.post("/api/v1/vehicles/vin/decode", params={"vin": OTHER})
    assert reply.status_code == 200, reply.text
    assert calls == [OTHER] and reply.json()["cached"] is False


def test_existing_factory_takes_priority(logged, tmp_path, monkeypatch):
    batch = prepared(tmp_path)
    with Session(engine()) as db, db.begin():
        cache.import_batch(db, workspace(db), batch, apply=True)
    factory = {"vin": VIN, "report": {"manufacturer": "VOLVO", "model": "XC60 II", "year": 2020},
               "received": "2026-01-01T00:00:00Z", "identities": []}
    monkeypatch.setattr(vehicle_source, "announce", lambda db, vin: deepcopy(factory))
    monkeypatch.setattr(plan_parts_vin, "lookup", no_network)
    monkeypatch.setattr(vin_lookup, "lookup", no_network)
    reply = logged.post("/api/v1/vehicles/vin/decode", params={"vin": VIN})
    assert reply.status_code == 200, reply.text
    assert reply.json()["vehicle"]["model"] == "XC60 II"


def test_auth_required(client):
    assert client.post("/api/v1/vehicles/vin/decode", params={"vin": VIN}).status_code == 401


def test_market_evidence_policy_not_public(logged, monkeypatch):
    from app.services import catalogue_import
    from app.permissions import route_permissions
    monkeypatch.setattr(catalogue_import, "platform_admin", lambda user: False)
    assert logged.get("/api/v1/platform/market-evidence").status_code == 403
    assert logged.post("/api/v1/platform/market-evidence/sync").status_code == 403
    assert route_permissions("GET", "/api/v1/platform/unregistered", {}) == ["__deny__"]
    assert set(route_permissions("POST", "/api/v1/vehicles/{id}/market-catalogue-refresh", {})) == {
        "vehicles.view", "vehicles.edit", "dismantling.manage", "catalog.view"}
