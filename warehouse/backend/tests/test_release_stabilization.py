"""The two scenarios that failed the owner's manual acceptance of CarPot 1.0, and the rules around them."""
import hashlib
import json
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import DismantlingItem, Operation, Part, PlanPartsResponse, Vehicle
from app.services import plan_parts_vin, vin_lookup
from app.services.catalogue_contract import pinned_for, receive_origin
from test_catalogue_contract_release import catalogue, identity_donor, response, source  # noqa: F401
from test_constructive_integration import directory, manual, new, plan  # noqa: F401
from test_stage13_vin_resolution import MAKE, VIN

# What the decoders and the provider returned for a mild hybrid whose exact modification is not in the directory.
DECODED = {"manufacturer": "VOLVO", "model": "XC60", "year": 2022, "engine": "B4204T (MHEV)", "engine_displacement_l": "2.0",
           "fuel_type": "Бензин", "fuel_secondary": "Електро", "drive_type": "Повний привід (AWD)", "engine_power_hp": "247",
           "electrification": "М’який гібрид (MHEV)", "trim": "Momentum", "body_class": "Sport Utility Vehicle [SUV]/Multipurpose Vehicle [MPV]", "vehicle_type": "Багатоцільовий пасажирський автомобіль (MPV)"}
VARIANTS = {126478: ("2.0 D4 AWD", "Дизель", 140, "AWD"), 126480: ("2.0 T5 AWD", "Бензиновый двигатель", 184, "AWD"),
            126481: ("2.0 T6 AWD", "Бензиновый двигатель", 235, "AWD"), 126482: ("2.0 T8 Hybrid AWD", "Hybrid", 288, "AWD"),
            128114: ("2.0 T5", "Бензиновый двигатель", 184, "FWD")}


@pytest.fixture
def mild_hybrid(logged, new, monkeypatch):
    new.makers["passenger"] = [{"id": 120, "name": "VOLVO"}]
    new.models = [{"id": 7583, "name": "XC60", "construction_interval": "05.2008 - "},
                  {"id": 37773, "name": "XC60 II (246)", "construction_interval": "03.2017 - "}]
    new.variants = {7583: [{"id": 5001, "model_id": 7583, "name": "2.0 T5 AWD", "construction_interval": "05.2008 - "}],
                    37773: [{"id": i, "model_id": 37773, "name": v[0], "construction_interval": "03.2017 - "} for i, v in VARIANTS.items()]}
    new.attributes = {i: [("Fuel Type", v[1]), ("Power (kW)", str(v[2])), ("Drive Type", v[3]), ("Capacity (cc)", "1969"), ("Body Type", "SUV")]
                      for i, v in VARIANTS.items()} | {5001: [("Power (kW)", "184"), ("Drive Type", "AWD")]}
    monkeypatch.setattr(vin_lookup, "lookup", lambda vin, *, public_only: dict(
        vin=vin, vehicle=dict(DECODED), source="NHTSA vPIC", field_sources={}, conflicts={}, consistency_issues={}, observed_at="2026-12-04T00:00:00Z"))
    body = json.dumps({"success": True, "data": {
        "vin": VIN, "vehicle_count": 1, "manufacturers": [{"manu_id": 120, "name": "VOLVO"}],
        "models": [{"manu_id": 120, "model_id": 37773, "name": "XC60 II (246)"}],
        "vehicles": [{"manu_id": 120, "model_id": 37773, "car_id": 139263, "ktype": 139263, "aftermarket_table": "PASSENGER_CARS",
                      "linkage_target_type": "P", "sub_linkage_type": "V", "vehicle_type": "B5 Mild-Hybrid AWD"}]}}).encode()
    me = response(logged.get("/api/v1/auth/me"))
    with Session(engine()) as db:                                     # the answer paid for once
        db.add(PlanPartsResponse(account_id=me["id"], actor_id=me["id"], resource="vin", parameters={"vin": VIN},
                                 context_hash=hashlib.sha256(("carpot/vin/v1:" + VIN).encode()).hexdigest(), request_key=str(uuid4()),
                                 status="validated", estimated_max_tokens=50, metadata_json={}, http_status=200, body=body,
                                 sha256=hashlib.sha256(body).hexdigest()))
        db.commit()
    monkeypatch.setattr(plan_parts_vin.httpx, "Client", lambda *a, **k: pytest.fail("a paid request"))
    return new


def decode(client):
    found = response(client.post("/api/v1/vehicles/vin/decode", params={"vin": VIN}))
    assert found["cached"] and [i["source_modification_id"] for i in found["plan_parts_identities"]] == [139263]
    headers = {"X-Vin-Context": found["resolution_context"]}
    return headers, response(client.get("/api/v1/vehicles/vin/resolution", headers=headers))


def create(client, headers, **resolution):
    return response(client.post("/api/v1/vehicles", json=dict(manufacturer="VOLVO", model="XC60 II (246)", year=2022, vin=VIN, fuel_type="Бензин", drive_type="AWD",
                    engine_displacement_l="2.0", vin_resolution={"context": headers["X-Vin-Context"], **resolution})), 201)


def test_paid_vin_without_an_exact_modification_offers_only_compatible_rows_and_binds_none(logged, mild_hybrid):
    headers, found = decode(logged)
    assert found["reported_modification"] == "B5 Mild-Hybrid AWD"
    assert [i["modification"] for i in found["items"]] == ["2.0 T5 AWD"], "diesel, T6, T8, front drive and the first generation contradict the VIN"
    assert found["automatic"] is None, "T5 is not the mild hybrid of this VIN"


def test_paid_vin_creates_a_vehicle_from_its_characteristics_and_is_refined_later_for_free(logged, mild_hybrid):
    headers, _ = decode(logged)
    donor = create(logged, headers)
    assert (donor["vin"], donor["year"], donor["fuel_type"]) == (VIN, 2022, "Бензин")
    assert donor["vin_details"]["provider_identities"][0]["name"] == "B5 Mild-Hybrid AWD"
    assert donor["vin_details"]["characteristics"]["engine_power_kw"] == "184"
    payload = catalogue(logged, donor)["pinned"]
    assert sum(t["constructive"]["proven"] for t in payload["types"]) > 80 and not any(t["oem"] for t in payload["types"])
    assert "oracle_vehicle_identity" not in donor["dismantling_v3"]
    url = f'/api/v1/vehicles/{donor["id"]}/catalogue-refinement'
    sha = response(logged.get(url))["content_sha256"]
    known = response(logged.get(f'/api/v1/vehicles/{donor["id"]}/modification-candidates'))
    assert known == dict(kind="passenger", manufacturer_id=120, manufacturer="VOLVO", model_id=37773, model="XC60 II (246)",
                         reported="B5 Mild-Hybrid AWD", compatible=[126480])
    similar = dict(confirmed=True, kind="passenger", manufacturer_id=120, model_id=37773, source_modification_id=126480)
    response(logged.post(url, json={"expected": sha, "modification": dict(manufacturer="VOLVO", model="XC60 II (246)", identity=similar)}))
    assert response(logged.get(url))["identified"] is True


def test_similar_modification_chosen_by_the_user_does_not_prove_its_oem(logged, mild_hybrid):
    headers, found = decode(logged)
    donor = create(logged, headers, choice=found["items"][0]["choice"])
    assert donor["dismantling_v3"]["oracle_vehicle_identity"]["source_modification_id"] == 126480
    item = next(i for i in plan(logged, donor)["items"] if i["catalogue_contract"]["oem"])
    result = receive(logged, donor, [item["id"]])
    with Session(engine()) as db:
        part = db.get(Part, result["part_ids"][0])
        assert not part.oem_number and part.catalogue_origin["oem"], "the number stays visible as catalogue evidence only"


def edit(client, donor, changes):
    same = {field: donor[field] for field in ("manufacturer", "model", "year")}
    return response(client.put(f'/api/v1/vehicles/{donor["id"]}', json={**same, **changes}))


def receive(client, donor, ids, key=None, lines=None, status=200):
    url = f'/api/v1/vehicles/{donor["id"]}/dismantling-v3/bulk'
    ready = response(client.post(url + "/preview", json=dict(ids=ids, action="receipt", confirm_physical=True)))
    eligible = ready["eligible_ids"]
    command = dict(ids=ids, action="receipt", confirm=True, confirm_physical=True, etag=ready["etag"], preview_token=ready["preview_token"],
                   request_key=key or str(uuid4()), reason="Групове надходження",
                   lines=lines or [dict(id=i, quantity=1, condition="used", confirm_physical=True) for i in eligible])
    first = response(client.post(url, json=command), status)
    if status == 200:
        assert response(client.post(url, json=command))["part_ids"] == first["part_ids"], "the same request is replayed, not repeated"
    return first


def test_rewording_the_card_after_creation_does_not_close_the_receipt(logged, new):
    """Donor 48: "Бензиновый двигатель" became "Бензин" a minute after creation and none of 279 parts could be received."""
    directory(new, 1, "BMW", 9831, "3 Sedan (F30)", 12470, [("Body Type", "Saloon"), ("Fuel Type", "Бензиновый двигатель")])
    donor = identity_donor(logged, manufacturer="BMW", model="3 Sedan (F30)", year=2013, fuel_type="Бензиновый двигатель",
                           source_identity=dict(kind="passenger", confirmed=True, manufacturer_id=1, model_id=9831, source_modification_id=12470))
    ids = [i["id"] for i in plan(logged, donor)["items"]]
    assert len(ids) > 110
    edit(logged, donor, {"fuel_type": "Бензин", "transmission": "Автоматична", "engine_displacement_l": "2.0"})
    fresh = plan(logged, donor)["items"]
    assert all(i["selectable"] for i in fresh)
    assert receive(logged, donor, ids[:5])["updated"] == 5
    assert receive(logged, donor, ids[5:105])["updated"] == 100
    again = receive(logged, donor, ids[:5], lines=[dict(id=i, quantity=1, condition="used", confirm_physical=True) for i in ids[:5]])
    assert again["updated"] == 0 and again["skipped"] == 5
    with Session(engine()) as db:
        parts = list(db.scalars(select(Part).where(Part.vehicle_id == donor["id"])))
        assert len(parts) == 105 and {(p.quantity, p.condition, p.selling_price) for p in parts} == {(1, "used", None)}
        assert db.scalar(select(func.count()).select_from(Operation).where(Operation.type == "receipt", Operation.part_id.in_([p.id for p in parts]))) == 105


def test_another_model_still_closes_the_receipt_and_says_what_to_do(logged, new):
    donor = manual(logged, manufacturer="BMW", model="328i", year=2013, construction={"kind": "passenger"})
    ids = [i["id"] for i in plan(logged, donor)["items"]][:3]
    with Session(engine()) as db:
        vehicle = db.get(Vehicle, donor["id"])
        vehicle.manufacturer, vehicle.model = "Audi", "A4"
        db.commit()
        assert not any(pinned_for(vehicle, r) for r in db.scalars(select(DismantlingItem).where(DismantlingItem.id.in_(ids))))
    blocked = response(logged.post(f'/api/v1/vehicles/{donor["id"]}/dismantling-v3/bulk/preview', json=dict(ids=ids, action="receipt", confirm_physical=True)))
    assert blocked["eligible"] == 0 and all("Марку або модель" in r["reason"] for r in blocked["blocked"])


def linked_number(vehicle_id):
    origin = {"position": None, "oem": [dict(code="FIXOEM7", status="source_linked", fitment="modification", scope="type_only")]}
    with Session(engine()) as db:
        part = Part(oem_number="")
        receive_origin(part, origin, db.get(Vehicle, vehicle_id))
        return part.oem_number


def test_changed_fuel_keeps_the_receipt_but_not_the_oem_of_the_old_modification(logged, new):
    donor = identity_donor(logged)
    assert linked_number(donor["id"]) == "FIXOEM7"
    edit(logged, donor, {"fuel_type": "Diesel"})
    assert linked_number(donor["id"]) == "FIXOEM7", "another word for the same fuel"
    edit(logged, donor, {"fuel_type": "Бензин"})
    assert linked_number(donor["id"]) == ""
    assert receive(logged, donor, [plan(logged, donor)["items"][0]["id"]])["updated"] == 1


def test_directory_words_reach_the_card_in_ukrainian(logged, new):
    directory(new, 840, MAKE, 701, "3 (F30)", 900, [("Body Type", "Saloon"), ("Fuel Type", "Бензиновый двигатель"), ("Gearbox Type", "Manual")])
    donor = identity_donor(logged)
    assert (donor["fuel_type"], donor["transmission"]) == ("Бензин", "Механічна")


def test_known_facts_preselect_the_modification_of_a_vehicle_without_vin(logged, new):
    donor = manual(logged, manufacturer=MAKE, model="3 (F30)", year=2015, fuel_type="Дизель", construction={"kind": "passenger"})
    known = response(logged.get(f'/api/v1/vehicles/{donor["id"]}/modification-candidates'))
    assert (known["manufacturer_id"], known["model_id"], known["compatible"]) == (840, 701, [900]), "901 is a petrol engine"


def test_the_exact_name_of_the_card_decides_between_generations(logged, mild_hybrid):
    donor = manual(logged, manufacturer="VOLVO", model="XC60 II (246)", year=2022, fuel_type="Бензин", drive_type="AWD", engine_displacement_l="2.0",
                   construction={"kind": "passenger"})
    known = response(logged.get(f'/api/v1/vehicles/{donor["id"]}/modification-candidates'))
    assert (known["model_id"], known["compatible"]) == (37773, [126480, 126481, 126482])


def test_directory_lists_are_whole_and_read_once(logged, new):
    new.makers["passenger"] = [{"id": i, "name": f"Make {i}"} for i in range(1, 131)]
    path = "/api/v1/vehicles/vin/source-manufacturer-directory"
    first = response(logged.get(path, params={"kind": "passenger"}))
    assert len(first["items"]) == 130 and first["next_after"] is None
    asked = len(new.calls)
    new.outage.add("manufacturer-directory")
    assert response(logged.get(path, params={"kind": "passenger"}))["items"] == first["items"] and len(new.calls) == asked
    assert [r["id"] for r in response(logged.get(path, params={"kind": "passenger", "after": 128}))["items"]] == [129, 130]


def test_reference_is_in_usd_whatever_the_currency_of_the_own_price(logged, new):
    from app.price_engine import warehouse as prices

    donor = manual(logged, manufacturer="BMW", model="328i", year=2013, construction={"kind": "passenger"})
    ids = [i["id"] for i in plan(logged, donor)["items"]][:2]
    parts = receive(logged, donor, ids)["part_ids"]
    with Session(engine()) as db:
        db.get(Part, parts[0]).selling_price, db.get(Part, parts[0]).currency = 100, "UAH"
        db.get(Part, parts[1]).selling_price, db.get(Part, parts[1]).currency = 100, "USD"
        db.flush()
        found = prices.for_parts(db, [db.get(Part, p) for p in parts], db.get(Vehicle, donor["id"]).account_id)
        assert [found[p]["reference"]["currency"] for p in parts] == ["USD", "USD"]
        assert [found[p]["seller_currency"] for p in parts] == ["UAH", "USD"], "the own price stays as the user stated it"
