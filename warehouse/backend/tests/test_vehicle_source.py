"""Saved manufacturer data of one VIN in the ordinary intake, card, plan and stock. All data here are synthetic."""
import base64
import hashlib
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import DismantlingItem, Part, PlanPartsResponse, now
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


def save(account, data=None):
    with Session(engine()) as db:
        sha = vs.store(db, account, account, vs.pack(data or package())).sha256
        db.commit()
    return sha


@pytest.fixture
def saved(logged, new, monkeypatch):
    """The package of this workspace; every way to the public sources and to a paid request is closed."""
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
    sha = save(offline)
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
        receipts = db.scalars(select(PlanPartsResponse)).all()
        assert [(r.resource, r.estimated_max_tokens, r.actual_tokens) for r in receipts] == [(vs.RESOURCE, 0, 0)]


def test_number_is_shown_received_and_kept_when_the_plan_is_formed_again(logged, offline):
    save(offline)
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


def test_package_stays_with_its_vin_workspace_and_switch(client, new, monkeypatch):
    monkeypatch.setenv("WAREHOUSE_VEHICLE_SOURCES_ENABLED", "true")
    first = signup(client, "first@example.test")["id"]
    save(first)
    with Session(engine()) as db:
        assert vs.find(db, first, VIN.lower())["vin"] == VIN
        assert vs.find(db, first, OTHER) is None and vs.find(db, None, VIN) is None
        assert vs.announce(db, first, VIN) and vs.announced(VIN) and vs.announced(OTHER) is None
        assert vs.announce(db, first, OTHER) is None and vs.announced(VIN) is None
    client.post("/api/v1/auth/logout")
    second = signup(client, "second@example.test")["id"]
    with Session(engine()) as db:
        assert vs.find(db, second, VIN) is None
    _, vehicle = intake(client)                              # the ordinary decoder of the fixture answers
    payload = catalogue(client, vehicle)["pinned"]
    assert "vehicle_source" not in payload and all("factory" not in t["sources"] for t in payload["types"]) and not vehicle.get("reference_image")
    monkeypatch.setenv("WAREHOUSE_VEHICLE_SOURCES_ENABLED", "false")
    with Session(engine()) as db:
        assert vs.find(db, first, VIN) is None


def test_same_car_of_the_workspace_without_this_vin_keeps_the_general_plan(logged, saved):
    from test_catalogue_contract_release import identity_donor

    save(saved)
    general = catalogue(logged, identity_donor(logged))["pinned"]
    assert "vehicle_source" not in general
    assert all(o["source"] == "oracle" for t in general["types"] for o in t["oem"])


def test_damaged_body_and_foreign_modification_are_not_used(logged, saved):
    sha = save(saved)
    with Session(engine()) as db:
        damaged = vs.receipt(saved, saved, vs.pack(dict(package(), provider="newer")))
        db.add(PlanPartsResponse(**dict(damaged, sha256="0" * 64), received_at=now()))
        db.flush()
        assert vs.find(db, saved, VIN) is None and vs.image("0" * 64) is None
        db.rollback()
        assert vs.find(db, saved, VIN)["sha256"] == sha

        class Car:
            vin, dismantling_v3 = VIN, None

        car = Car()
        vs.attach(db, saved, car, dict(kind="passenger", source_modification_id=ORACLE["source_modification_id"] + 1))
        assert car._vehicle_source is None and vs.attached(car) is None


def test_store_is_idempotent_and_the_newest_package_wins(logged, saved):
    first, again = save(saved), save(saved)
    changed = package(); changed["report"]["trim"] = "Інша"
    second = save(saved, changed)
    assert first == again != second
    with Session(engine()) as db:
        assert db.scalar(select(func.count()).select_from(PlanPartsResponse)) == 2
        assert vs.find(db, saved, VIN)["report"]["trim"] == "Інша"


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
