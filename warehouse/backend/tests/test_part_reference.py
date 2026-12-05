"""Shared pictures and catalogue prices of part numbers. All data here are synthetic."""
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine
from app.main import app
from app.models import DismantlingItem, Part, Photo, VinEvidenceSnapshot
from app.services import part_reference as pr
from conftest import signup
from test_catalogue_contract_release import catalogue, response, source  # noqa: F401
from test_constructive_integration import new  # noqa: F401
from test_stage13_vin_resolution import MAKE, VIN
from test_vehicle_source import intake, offline, package, part, save, saved  # noqa: F401


def picture(colour, size=(40, 30)):
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "WEBP")
    return out.getvalue()


FULL, THUMB, DIAGRAM = picture("red"), picture("blue", (16, 12)), picture("white", (60, 90))


def entry(oem="GEN0001", **changes):
    return dict(provider="fixture", vin=VIN, manufacturer=MAKE, oem=oem, observed="2026-01-01", pictures=[(FULL, THUMB)],
                schemes=[], price=dict(amount="120.50", currency="EUR", kind="new"), attributes=[dict(label="Примітка", value="14V")]) | changes


def scheme(number, *points):
    return dict(image=DIAGRAM, thumb=THUMB, number=number, points=list(points))


def another(email):
    client = TestClient(app)
    signup(client, email)
    return client


def put(*entries):
    with Session(engine()) as db:
        for e in entries:
            pr.store(db, e)
            pr.store(db, e)
        db.commit()
        return db.scalar(select(func.count()).select_from(VinEvidenceSnapshot).where(VinEvidenceSnapshot.source.in_((pr.META, pr.IMAGE))))


def items(client, vehicle):
    return {(i["name"], i["position"]): i for i in response(client.get(f"/api/v1/vehicles/{vehicle['id']}/assemblies"))["items"]}


def test_every_workspace_sees_the_picture_and_the_price_of_the_exact_number(logged, offline):
    save()
    assert put(entry(), entry("FIXOEM7", pictures=[(FULL, THUMB)], price=dict(amount="77", currency=None, kind=None))) == 4     # two numbers, two pictures stored once
    _, vehicle = intake(logged)
    other = another("reference-second@example.com")
    _, second = intake(other)
    for client, car in ((logged, vehicle), (other, second)):
        rows = items(client, car)
        own = next(i for (name, _), i in rows.items() if name == "Генератор")
        shared = own["part_reference"]
        assert shared["price"] == dict(amount="120.50", currency="EUR", kind="new", confirmed=True) and shared["attributes"][0]["value"] == "14V"
        assert client.get(shared["photos"][0]["url"]).content == FULL and client.get(shared["photos"][0]["thumb"]).content == THUMB
        assert "immutable" in client.get(shared["photos"][0]["url"]).headers["cache-control"] and client.get("/api/v1/vehicle-photos/reference/" + "0" * 64).headers["cache-control"] == "no-store"
        oil = next(i for (name, _), i in rows.items() if name == "Масляний фільтр")["part_reference"]["price"]
        assert oil == dict(confirmed=False)      # the amount is kept in the database only: its currency is unknown
        assert sum("part_reference" in i for i in rows.values()) == 2
        assert own["photo"] is None and own["selling_price"] is None
    with Session(engine()) as db:
        kept = db.scalar(select(VinEvidenceSnapshot.vehicle).where(VinEvidenceSnapshot.contract_version == "p:FIXOEM7"))
        assert kept["price"] == dict(amount="77", currency=None, kind=None, confirmed=False)
        assert db.scalar(select(func.count()).select_from(Part)) == 0 and db.scalar(select(func.count()).select_from(Photo)) == 0


def test_a_factory_diagram_marks_the_part_and_its_possible_numbers(logged, offline):
    save()
    nothing = dict(pictures=[], price=None, attributes=[])
    assert put(entry(schemes=[scheme("7", (.25, .5))], **nothing), entry("HOOD001", pictures=[(FULL, THUMB)], schemes=[scheme("1", (.1, .2))], price=dict(amount="9", currency="EUR", kind="new")),
               entry("HOOD002", schemes=[scheme("2", (.3, .4), (.1, .2))], **nothing)) == 6
    _, vehicle = intake(logged)
    rows = {name: i for (name, _), i in items(logged, vehicle).items()}
    own = rows["Генератор"]["part_reference"]
    assert own["schemes"][0]["number"] == "7" and own["schemes"][0]["points"] == [[.25, .5]] and own["photos"] == [] and own["price"] is None
    assert logged.get(own["schemes"][0]["url"]).content == DIAGRAM
    hood = rows["Капот"]["part_reference"]      # two possible numbers: the diagram only, never the photo or the price of one of them
    assert hood["oem"] == "" and hood["photos"] == [] and hood["price"] is None
    assert hood["schemes"][0]["number"] == "1, 2" and hood["schemes"][0]["points"] == [[.1, .2], [.3, .4]]


def test_stock_keeps_its_own_photo_and_price(logged, offline):
    save(); put(entry())
    _, vehicle = intake(logged)
    row = next(i for (name, _), i in items(logged, vehicle).items() if name == "Генератор")
    with Session(engine()) as db:
        item = db.get(DismantlingItem, row["id"])
        mine = Part(account_id=item.account_id, vehicle_id=vehicle["id"], name="Генератор", oem_number="GEN 0001", quantity=1, selling_price=900, currency="UAH")
        alien = Part(account_id=item.account_id, name="Без авто", oem_number="GEN0001", quantity=1)
        db.add_all([mine, alien]); db.flush()
        item.part_id = mine.id
        db.add(Photo(account_id=item.account_id, part_id=mine.id, filename="own.webp", media_type="image/webp"))
        db.commit()
        ids = [mine.id, alien.id]
    row = next(i for (name, _), i in items(logged, vehicle).items() if name == "Генератор")
    assert row["photo"].startswith("/api/v1/photos/") and row["selling_price"] == "900.00" and row["part_reference"]["photos"]
    query = "/api/v1/parts-reference?ids=" + ",".join(ids)
    assert set(response(logged.get(query))) == {ids[0]}
    assert response(another("reference-third@example.com").get(query)) == {}      # parts of another workspace are not answered
    assert response(logged.get(f"/api/v1/vehicles/{vehicle['id']}/dismantling-v3/market?ids={row['id']}")) == {}      # Price Engine is off here
    assert another("reference-fourth@example.com").get(f"/api/v1/vehicles/{vehicle['id']}/dismantling-v3/market?ids={row['id']}").status_code == 404


def test_another_maker_and_a_switched_off_source_get_nothing(logged, offline, monkeypatch):
    put(entry())
    with Session(engine()) as db:
        assert set(pr.find(db, [(MAKE.lower(), "gen-0001")])) == {(pr.maker(MAKE), "GEN0001")}
        assert pr.find(db, [("OTHER", "GEN0001"), (MAKE, "GEN0002"), (MAKE, None)]) == {}
        url = pr.find(db, [(MAKE, "GEN0001")])[pr.maker(MAKE), "GEN0001"]["photos"][0]["url"]
        monkeypatch.setenv("WAREHOUSE_VEHICLE_SOURCES_ENABLED", "false")
        assert pr.find(db, [(MAKE, "GEN0001")]) == {} and logged.get(url).status_code == 404


@pytest.mark.parametrize("changes", [dict(oem="!"), dict(schemes=[dict(image=FULL, thumb=THUMB, number="1", points=[])]), dict(schemes=[dict(image=FULL, thumb=THUMB, number="1", points=[(2, 0)])]), dict(pictures=[(b"GIF89a", THUMB)]), dict(pictures=[(FULL, THUMB)] * 5), dict(price=dict(amount="0")),
                                     dict(price=dict(amount="abc")), dict(price=dict(amount="5", currency="$")), dict(price=dict(amount="5", currency="USD", kind="used"))])
def test_incomplete_data_are_refused(changes):
    with pytest.raises(ValueError):
        pr.records({**entry(), **changes})
