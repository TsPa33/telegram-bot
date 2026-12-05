"""Saved manufacturer data of one VIN in the ordinary intake, card, plan and stock. All data here are synthetic."""
import base64
import hashlib
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import DismantlingItem, Part, PlanPartsResponse, Vehicle, VinEvidenceSnapshot
from app.services import data_engine, plan_parts_vin, vehicle_source as vs, vin_lookup
from app.services.constructive_engine import master
from app.services.vehicle_source_partsbond import build
from conftest import signup
from test_catalogue_contract_release import catalogue, response, source  # noqa: F401
from test_constructive_integration import new, refine  # noqa: F401
from test_stage13_vin_resolution import MAKE, ORACLE, VIN

OTHER = "WBAAAAAAAAAAAAA02"
RENDER = b"RIFF\x04\x00\x00\x00WEBPfixture"
BY_NAME = {t["name"]: i for i, t in master()["types"].items() if t["status"] == "accepted"}


def part(name, *oem, status="confirmed", side="unknown", position="unknown", **more):
    return dict(type_id=BY_NAME.get(name), name=name, category=None, subcategory=None, status=status, fitment="vin_codes", side=side, position=position,
                oem=list(oem), quantity=1, detail="", path="Розділ › Вузол", **more)


def package(**changes):
    own = part("Тестова панель", "NEW0001", status="new_type")
    own.update(category="Кузов та зовнішні деталі", subcategory="Панелі кузова")
    return dict(schema=vs.SCHEMA, provider="fixture", vin=VIN, received="2026-01-01",
                identities=[dict(kind="passenger", manufacturer_id=ORACLE["manufacturer_id"], model_id=ORACLE["model_id"],
                                 source_modification_id=ORACLE["source_modification_id"], manufacturer=MAKE, model="3 (F30)", name="L")],
                report=dict(manufacturer=MAKE, model="3 (F30)", year=2015, fuel_type="Дизель", engine_code="FIX20", trim="Тестова"),
                additional=[dict(key="factory_colour", label="Колір кузова", value="Білий"), dict(key="factory_equipment_1", label="Комплектація: Кузов", value="Люк; Рейлінги")],
                card=dict(generation="F30", engine_variant="L20"), facts={},
                parts=[part("Генератор", "GEN0001"), part("Масляний фільтр", "FIXOEM7"), part("Капот", "HOOD001", "HOOD002"),
                       part("Гальмівний диск", "DISC001", position="front"), part("Гальмівний диск", "DISC002", position="rear"),
                       part("Основна фара", "LAMPL01", side="left"), part("Основна фара", "LAMPR01", side="right"),
                       part("Стартер", "START01", status="candidate"), own], **changes) | dict(
                image=dict(webp=base64.b64encode(RENDER).decode(), sha256=hashlib.sha256(RENDER).hexdigest()))


def save(data=None):
    with Session(engine()) as db:
        sha = vs.store(db, vs.pack(data or package())).vehicle["sha256"]
        db.commit()
    return sha


@pytest.fixture
def saved(logged, new, monkeypatch):
    """The shared package is allowed; every way to the public sources and to a paid request is closed."""
    monkeypatch.setenv("WAREHOUSE_VEHICLE_SOURCES_ENABLED", "true")
    monkeypatch.setenv("PLAN_PARTS_ENABLED", "true")
    account = response(logged.get("/api/v1/auth/me"))
    return (account.get("user") or account)["id"]


@pytest.fixture
def offline(monkeypatch, saved):
    def refuse(*args, **kwargs):
        pytest.fail("no request may be sent for a saved VIN")

    monkeypatch.setattr(vin_lookup, "lookup", REAL_LOOKUP)
    monkeypatch.setattr(vin_lookup, "_lookup", refuse)
    monkeypatch.setattr(plan_parts_vin, "_receipts", refuse)
    return saved


REAL_LOOKUP = vin_lookup.lookup


def intake(client, vin=VIN):
    decoded = response(client.post("/api/v1/vehicles/vin/decode", params={"vin": vin}))
    headers = {"X-Vin-Context": decoded["resolution_context"]}
    headers["X-Vin-Choice"] = response(client.get("/api/v1/vehicles/vin/resolution", headers=headers))["automatic"]
    graph = response(client.get("/api/v1/vehicles/vin/resolution-graph", headers=headers))
    vehicle = response(client.post("/api/v1/vehicles", json=dict(
        manufacturer=MAKE, model="3 (F30)", year=2015, vin=vin, engine_code="FIX20",
        vin_resolution=dict(context=headers["X-Vin-Context"], choice=headers["X-Vin-Choice"], graph_sha=graph["source_snapshot_sha"]))), 201)
    return decoded, vehicle


def rows_of(payload):
    return {t["name_uk"]: t for t in payload["types"]}


def test_vin_fills_the_card_the_picture_and_the_plan_without_any_request(logged, offline):
    sha = save()
    decoded, vehicle = intake(logged)
    assert decoded["cached"] and decoded["vehicle"]["trim"] == "Тестова" and decoded["additional"]["factory_colour"]["value"] == "Білий"
    assert (vehicle["generation"], vehicle["engine_variant"], vehicle["engine_code"]) == ("F30", "L20", "FIX20")
    assert vehicle["vin_details"]["additional"]["factory_equipment_1"]["value"] == "Люк; Рейлінги"
    picture = vehicle["reference_image"]
    assert picture == dict(url="/api/v1/vehicle-photos/reference/" + sha, kind="factory_render", attribution=vs.LABEL)
    assert logged.get(picture["url"]).content == RENDER

    payload = catalogue(logged, vehicle)["pinned"]; rows = rows_of(payload)
    assert data_engine.validate_contract(payload) == [] and payload["vehicle_source"]["sha256"] == sha
    assert rows["Генератор"]["constructive"]["proven"] and [o["status"] for o in rows["Генератор"]["oem"]] == ["source_linked"]
    # The number Oracle already had is kept as it was and gains a second source.
    oil = rows["Масляний фільтр"]["oem"]
    assert [(o["code"], o["source"], o["also_from"]) for o in oil] == [("FIXOEM7", "oracle", ["factory"])]
    # Alternatives are never presented as one proven number.
    assert {o["status"] for o in rows["Капот"]["oem"]} == {"needs_review"}
    assert {(p["position"], tuple(p["oem"])) for p in rows["Гальмівний диск"]["positions"]} == {("front", ("DISC001",)), ("rear", ("DISC002",))}
    assert rows["Тестова панель"]["constructive"]["state"] == "type_in_review" and rows["Тестова панель"]["unverified"]
    assert rows["Тестова панель"]["canonical_type_id"] not in master()["types"]
    assert {o["status"] for o in rows["Стартер"]["oem"]} == {"needs_review"}

    with Session(engine()) as db:
        assert not db.scalar(select(func.count()).select_from(PlanPartsResponse)), "no request and no token"


def test_number_is_shown_received_and_kept_when_the_plan_is_formed_again(logged, offline):
    save()
    _, vehicle = intake(logged)
    url = f'/api/v1/vehicles/{vehicle["id"]}'
    listed = {(i["name"], i["position"]): i for i in response(logged.get(url + "/assemblies"))["items"]}
    generator = next(i for (name, _), i in listed.items() if name == "Генератор")
    hood = next(i for (name, _), i in listed.items() if name == "Капот")
    assert generator["reference_oem"] == "GEN0001" and hood["reference_oem"] == "" and hood["catalogue_oem"] == ["HOOD001", "HOOD002"]
    assert {i["reference_oem"] for (name, _), i in listed.items() if name == "Основна фара"} == {"LAMPL01", "LAMPR01"}
    with Session(engine()) as db:
        assert not db.scalar(select(func.count()).select_from(Part)), "a plan never creates stock"
        before = db.scalar(select(func.count()).select_from(DismantlingItem).where(DismantlingItem.vehicle_id == vehicle["id"]))

    ids = [generator["id"]]
    receive(logged, url, ids)
    with Session(engine()) as db:
        stock = db.scalars(select(Part)).one()
        assert (stock.oem_number, stock.quantity, stock.oem_provenance["evidence"]) == ("GEN0001", 1, vs.SOURCE)

    result = refine(logged, vehicle, {"flags.sunroof": True})
    assert result["kept"] == 1
    with Session(engine()) as db:
        items = db.scalars(select(DismantlingItem).where(DismantlingItem.vehicle_id == vehicle["id"])).all()
        assert len({i.catalog_key for i in items}) == len(items) == before + result["added"]
        assert sum(i.part_id is not None for i in items) == 1 and db.scalars(select(Part)).one().oem_number == "GEN0001"


def receive(client, url, ids):
    preview = response(client.post(url + "/dismantling-v3/bulk/preview", json=dict(ids=ids, action="receipt", confirm_physical=True)))
    return response(client.post(url + "/dismantling-v3/bulk", json=dict(
        ids=ids, action="receipt", confirm=True, confirm_physical=True, request_key=str(uuid4()), etag=preview["etag"], preview_token=preview["preview_token"],
        lines=[dict(id=i, quantity=1, condition="used", confirm_physical=True) for i in ids])))


def test_every_workspace_gets_the_shared_catalogue_and_keeps_its_own_stock(client, new, monkeypatch):
    for name in ("WAREHOUSE_VEHICLE_SOURCES_ENABLED", "PLAN_PARTS_ENABLED"):
        monkeypatch.setenv(name, "true")
    monkeypatch.setattr(vin_lookup, "lookup", REAL_LOOKUP)
    monkeypatch.setattr(vin_lookup, "_lookup", lambda *a, **k: pytest.fail("no request may be sent for a saved VIN"))
    monkeypatch.setattr(plan_parts_vin, "_receipts", lambda *a: pytest.fail("an older VIN answer may not come first"))
    save()
    seen = []
    for name in ("first", "second", "third"):
        signup(client, name + "@example.test")
        decoded, vehicle = intake(client)
        assert decoded["field_sources"]["manufacturer"] == vs.LABEL
        payload = catalogue(client, vehicle)["pinned"]
        items = response(client.get(f'/api/v1/vehicles/{vehicle["id"]}/assemblies'))["items"]
        seen.append((payload["types"], vehicle["reference_image"], vehicle["vin_details"]["additional"], sorted((i["name"], i["position"], i["reference_oem"]) for i in items)))
        receive(client, f'/api/v1/vehicles/{vehicle["id"]}', [next(i["id"] for i in items if i["name"] == "Генератор")])
        client.post("/api/v1/auth/logout")
    assert seen[0] == seen[1] == seen[2]
    with Session(engine()) as db:
        assert db.scalar(select(func.count()).select_from(VinEvidenceSnapshot)) == 1, "one copy for everybody"
        assert len({p.account_id for p in db.scalars(select(Part))}) == 3


def test_package_stays_with_its_vin_and_switch(client, monkeypatch):
    monkeypatch.setenv("WAREHOUSE_VEHICLE_SOURCES_ENABLED", "true")
    save()
    with Session(engine()) as db:
        assert vs.find(db, VIN.lower())["vin"] == VIN and vs.find(db, OTHER) is None and vs.find(db, None) is None
        assert vs.announce(db, VIN) and vs.announced(VIN) and vs.announced(OTHER) is None
        assert vs.announce(db, OTHER) is None and vs.announced(VIN) is None
        monkeypatch.setenv("WAREHOUSE_VEHICLE_SOURCES_ENABLED", "false")
        assert vs.find(db, VIN) is None


def test_existing_vehicle_is_completed_only_when_its_owner_asks(logged, saved, monkeypatch):
    monkeypatch.setenv("PLAN_PARTS_ENABLED", "false")
    _, vehicle = intake(logged)                              # the ordinary decoder answers: the package is not there yet
    url = f'/api/v1/vehicles/{vehicle["id"]}'
    general = catalogue(logged, vehicle)["pinned"]
    items = response(logged.get(url + "/assemblies"))["items"]
    touched = items[0]
    receive(logged, url, [touched["id"]])
    assert response(logged.get(url + "/catalogue-refinement"))["factory_data"] is None
    with Session(engine()) as db:
        before = db.get(Vehicle, vehicle["id"]); kept = (before.engine_code, before.vin_details["decoded"], before.generation)
        stock = [(p.id, p.quantity, p.oem_number) for p in db.scalars(select(Part))]

    sha = save()
    assert response(logged.get(url + "/catalogue-refinement"))["factory_data"] == dict(label=vs.LABEL, parts=len(package()["parts"]))
    assert catalogue(logged, vehicle)["pinned"] == general, "nothing changes by itself"
    result = refine(logged, vehicle, {})
    assert result["added"] and result["kept"] == 1
    after = catalogue(logged, vehicle)["pinned"]
    assert after["vehicle_source"]["sha256"] == sha and "factory" in rows_of(after)["Генератор"]["sources"]
    card = response(logged.get(url))
    assert card["vin_details"]["factory"]["vehicle"]["trim"] == "Тестова" and card["vin_details"]["additional"]["factory_colour"]["value"] == "Білий"
    with Session(engine()) as db:
        row = db.get(Vehicle, vehicle["id"])
        assert row.engine_code == kept[0] and all(row.vin_details["decoded"][k] == v for k, v in kept[1].items() if v)
        assert row.engine_variant == "L20" and row.generation == (kept[2] or "F30")
        assert [(p.id, p.quantity, p.oem_number) for p in db.scalars(select(Part))] == stock
        plan = db.scalars(select(DismantlingItem).where(DismantlingItem.vehicle_id == vehicle["id"])).all()
        assert len({i.catalog_key for i in plan}) == len(plan) and len([i for i in plan if i.included]) == len({(i.name, i.position, i.subcategory_name) for i in plan if i.included})
        hidden = {i.id for i in plan if not i.included}
    shown = response(logged.get(url + "/assemblies"))["items"]
    assert hidden and not hidden & {i["id"] for i in shown} and len(shown) == len(plan) - len(hidden), "a replaced row is not shown beside its successor"
    assert response(logged.get(url + "/catalogue-refinement"))["factory_data"] is None
    again = refine(logged, vehicle, {})
    assert (again["added"], again["updated"], again["excluded"]) == (0, 0, 0)


def test_same_car_of_the_workspace_without_this_vin_keeps_the_general_plan(logged, saved):
    from test_catalogue_contract_release import identity_donor

    save()
    general = catalogue(logged, identity_donor(logged))["pinned"]
    assert "vehicle_source" not in general
    assert all(o["source"] == "oracle" for t in general["types"] for o in t["oem"])


def test_damaged_body_and_foreign_modification_are_not_used(logged, saved):
    sha = save()
    with Session(engine()) as db:
        damaged = vs.record(vs.pack(dict(package(), provider="newer")))
        db.add(VinEvidenceSnapshot(**dict(damaged, contract_version="0" * 20, vehicle=dict(damaged["vehicle"], sha256="0" * 64))))
        db.flush()
        assert vs.find(db, VIN) is None and vs.image("0" * 64) is None
        db.rollback()
        assert vs.find(db, VIN)["sha256"] == sha

        class Car:
            vin, dismantling_v3 = VIN, None

        car = Car()
        vs.attach(db, car, dict(kind="passenger", source_modification_id=ORACLE["source_modification_id"] + 1))
        assert car._vehicle_source is None and vs.attached(car) is None


def test_store_is_idempotent_and_the_newest_package_wins(logged, saved):
    first, again = save(), save()
    changed = package(); changed["report"]["trim"] = "Інша"
    second = save(changed)
    assert first == again != second
    with Session(engine()) as db:
        assert db.scalar(select(func.count()).select_from(VinEvidenceSnapshot)) == 2
        assert vs.find(db, VIN)["report"]["trim"] == "Інша"


@pytest.mark.parametrize("spoil", [
    lambda p: p.update(vin="short"), lambda p: p.update(schema="other"), lambda p: p["parts"][0].update(type_id="unknown"),
    lambda p: p["parts"][0].update(oem=["bad code"]), lambda p: p["parts"][0].update(oem=[]), lambda p: p["parts"][-1].update(category="Інше"),
    lambda p: p["parts"][0].update(status="new_type"), lambda p: p["image"].update(sha256="0" * 64), lambda p: p["report"].update(secret="x")])
def test_incomplete_package_is_refused(spoil):
    broken = deepcopy(package()); spoil(broken)
    with pytest.raises(vs.PackageError):
        vs.pack(broken)


def test_builder_uses_reviewed_decisions_and_leaves_other_equipment_out():
    row = lambda id, name, oem, model="": dict(id=id, node="n", name=name, name_uk=name, oem=oem, model=model)
    item = lambda id, name, type_id, status, rows, oem: dict(id=id, name=name, type_id=type_id, status=status, side="unknown", position="unknown", fitment="marked", rows=rows, nodes=["n"], oem=oem, reference_quantity=1)
    catalogue_ = dict(provider="fixture", vehicle=dict(vin=VIN, facts=[dict(key=k, label=k, value=v) for k, v in dict(model_year="2015", power="100 к. с.", displacement="2.0 л", drive="Повний", colour="WHITE").items()],
                      equipment={"Кузов": [dict(code="A1", name="Люк", present=True), dict(code="A2", name="Фаркоп", present=False)]}),
                      tree=dict(nodes=dict(n=dict(parent=None, name="Node $ X", name_uk="Вузол"))),
                      rows=[row("1", "Generator", "GEN0001"), row("2", "sign Sport", "SIGN001"), row("3", "bolt", "BOLT001"), row("4", "panel", "NEW0001")],
                      plan=[item("a", "Генератор", BY_NAME["Генератор"], "confirmed", ["1"], ["GEN0001"]), item("b", "Емблема", None, "unresolved", ["2"], ["SIGN001"]),
                            item("c", "Болт", None, "unresolved", ["3"], ["BOLT001"]), item("d", "Панель", None, "unresolved", ["4"], ["NEW0001"])])
    settings = dict(vin=VIN, received="2026-01-01", identity=package()["identities"][0], facts={"flags.sunroof": ["A1", True], "flags.tow_coupling": ["A2", False]},
                    values=dict(colour="White"), other_equipment=[["sport", "інша комплектація"]],
                    functions={"Болт": dict(action="skip"), "Панель": dict(action="new", name="Тестова панель", category="Кузов та зовнішні деталі", subcategory="Панелі кузова")})
    result, left = build(catalogue_, settings)
    vs.pack(result)
    assert [(p["name"], p["status"], p["fitment"]) for p in result["parts"]] == [("Генератор", "confirmed", "catalogue"), ("Тестова панель", "new_type", "catalogue")]
    assert left == {"інша комплектація": 1, "не є окремою деталлю розбирання": 1}
    assert result["report"]["engine_power_kw"] == "74" and result["report"]["drive_type"] == "AWD" and result["facts"] == {"flags.sunroof": True, "flags.tow_coupling": False}
    assert [a["value"] for a in result["additional"]] == ["White", "Люк", "Фаркоп"] or "100 к. с." in [a["value"] for a in result["additional"]]
    with pytest.raises(vs.PackageError):
        build(catalogue_, dict(settings, functions={}))
    with pytest.raises(vs.PackageError):
        build(catalogue_, dict(settings, facts={"flags.sunroof": ["ZZ", True]}))
