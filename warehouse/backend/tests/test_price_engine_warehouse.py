"""Price Engine inside the Warehouse: stored base only, a reference next to the selling price and never instead of it."""
import importlib.util
import json
import sqlite3
import time
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import DismantlingItem, Part, Vehicle
from app.price_engine import warehouse
from app.price_engine.pricing import utcnow
from test_catalogue_studio_profiles import submit
from test_catalogue_v2 import finish_operation, platform, row  # noqa: F401
from test_v3_release_audit import all_tables

URL = "https://aleto.ua/detail/offer-"
FORBIDDEN = ("aleto", "https://", "source_url", "source_article", "evidence", "listing-", "36011427")


def offer(number, price, name="Генератор Volvo XC90 16-22 T6 Б/В", **changes):
    values = dict(manufacturer="VOLVO", model="XC90", year_from="2016", category="Електрика", subcategory="Генератор", part_name=name, oem="36011427",
                  condition="Б/В", price_uah=str(price * 42), price_usd=str(price), source_url=f"{URL}{number}/", observed_at=(utcnow() - timedelta(days=1)).isoformat())
    return row(f"listing-{number}", **{**values, **changes})


def load(client, rows):
    """The owner's button "Завантажити ціни", outside staging."""
    job = submit(client, "prices", rows)
    done = finish_operation(client, client.post(f"/api/v1/catalogue/admin/jobs/{job['id']}/preview", json=dict(verified_only=True, auto_apply=True)), 200)
    assert done["status"] == "applied", done
    return done


def ask(client, *ids):
    deadline = time.monotonic() + 30
    while True:
        response = client.post("/api/v1/pricing/guidance", json=dict(ids=list(ids)))
        assert response.status_code == 200, response.text
        items = {i["part_id"]: i for i in response.json()["items"]}
        if not any(i["reference"]["status"] == "preparing" for i in items.values()):
            return items, response.text
        assert time.monotonic() < deadline
        time.sleep(.05)


def add_part(client, vehicle, name="Генератор", **values):
    response = client.post("/api/v1/parts", json=dict(name=name, vehicle_id=vehicle["id"], condition="used", **values))
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture
def shop(platform, vehicle, monkeypatch):  # noqa: F811
    monkeypatch.setenv("WAREHOUSE_PRICE_ENGINE_ENABLED", "true")
    monkeypatch.setenv("WAREHOUSE_MARKET_REFERENCE_ENABLED", "false")
    monkeypatch.setattr(warehouse, "views", warehouse.Views())

    def no_network(*args, **kwargs):
        raise AssertionError("the stored reference must not open a connection")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    with Session(engine()) as db:
        car = db.get(Vehicle, vehicle["id"])
        car.manufacturer, car.model, car.year, car.engine = "Volvo", "XC90 II", 2016, "T6"
        db.commit()
    return platform


def test_reference_is_shown_without_naming_the_source(shop, vehicle):
    load(shop, [offer(1, 2000), offer(2, 2400), offer(3, 2500), offer(4, 9000, "Стартер Volvo XC90 16-22 T6 Б/В", oem="31407197", subcategory="Стартер")])
    part = add_part(shop, vehicle)
    with Session(engine()) as db:
        before = all_tables(db)
    items, text = ask(shop, part)
    reference = items[part]["reference"]
    assert (reference["status"], reference["recommended"], reference["minimum"], reference["maximum"], reference["offer_count"]) == (
        "recommended", "2300.00", "2000.00", "2500.00", 3)
    assert reference["is_sale_price"] is False and items[part]["seller_price"] is None and items[part]["level"] == "A"
    single = shop.get(f"/api/v1/parts/{part}/price-guidance")
    assert single.json()["reference"] == reference
    assert not [word for word in FORBIDDEN if word in (text + single.text).lower()]
    with Session(engine()) as db:
        assert all_tables(db) == before  # a read changes nothing


def test_no_reference_blocks_neither_the_price_nor_the_sale(shop, vehicle):
    part = add_part(shop, vehicle, "Невідома деталь")
    reference = ask(shop, part)[0][part]["reference"]
    assert (reference["status"], reference["recommended"], reference["offer_count"]) == ("none", None, 0)
    received = shop.post(f"/api/v1/parts/{part}/operations", json=dict(type="receipt", quantity=2, reason="Огляд"))
    assert received.status_code == 200, received.text
    token = shop.get(f"/api/v1/parts/{part}/price-context").json()["price_token"]
    changed = shop.patch(f"/api/v1/parts/{part}/price", json=dict(selling_price="150.00", currency="UAH", expected_token=token, request_key=str(uuid4())))
    assert changed.status_code == 200, changed.text
    buyer = shop.post("/api/v1/buyers", json=dict(name="Покупець", phone="+380000000000"))
    assert buyer.status_code == 201, buyer.text
    order = shop.post("/api/v1/orders", json=dict(request_key=str(uuid4()), buyer_id=buyer.json()["id"],
                                                  lines=[dict(part_id=part, quantity=1, unit_price="150.00", currency="UAH")]))
    assert order.status_code == 201, order.text
    sold = shop.post(f"/api/v1/orders/{order.json()['id']}/sell", json=dict(request_key=str(uuid4())))
    assert sold.status_code == 200, sold.text
    assert shop.get(f"/api/v1/parts/{part}").json()["quantity"] == 1


def test_seller_price_survives_every_reference_and_every_import(shop, vehicle):
    part = add_part(shop, vehicle)

    def set_price(value):
        token = shop.get(f"/api/v1/parts/{part}/price-context").json()["price_token"]
        r = shop.patch(f"/api/v1/parts/{part}/price", json=dict(selling_price=value, currency="UAH", expected_token=token, request_key=str(uuid4())))
        assert r.status_code == 200, r.text
    set_price("3333.00")
    assert ask(shop, part)[0][part]["reference"]["status"] == "none"
    load(shop, [offer(n, 2000 + n) for n in range(3)])
    row_ = ask(shop, part)[0][part]
    assert row_["reference"]["status"] == "recommended" and row_["seller_price"] == "3333.00"
    set_price("2999.00")
    assert ask(shop, part)[0][part]["seller_price"] == "2999.00"
    with Session(engine()) as db:
        assert str(db.get(Part, part).selling_price) == "2999.00"


def test_new_prices_replenish_the_base(shop, vehicle):
    part = add_part(shop, vehicle)
    load(shop, [offer(1, 2000), offer(2, 2000)])
    first = ask(shop, part)[0][part]["reference"]
    assert (first["status"], first["offer_count"], first["label"]) == ("limited", 2, "Мало пропозицій")
    # The same card collected later in the other language of the source, and a new one.
    later = utcnow().isoformat()
    load(shop, [offer(1, 3000, source_url="https://aleto.ua/ua/detail/offer-1/", condition="Б/У", observed_at=later), offer(3, 2500, observed_at=later)])
    second = ask(shop, part)[0][part]["reference"]
    assert (second["status"], second["offer_count"], second["recommended"]) == ("recommended", 3, "2500.00")


def test_old_prices_are_not_a_reference(shop, vehicle):
    part = add_part(shop, vehicle)
    load(shop, [offer(n, 2000, observed_at=(utcnow() - timedelta(days=120)).isoformat()) for n in range(3)])
    assert ask(shop, part)[0][part]["reference"]["status"] == "none"


def test_another_generation_and_another_maker_give_no_price(shop, vehicle):
    load(shop, [offer(n, 2000, year_from="2005", year_to="2012", part_name="Генератор Volvo XC90 05-12 Б/В") for n in range(3)])
    part = add_part(shop, vehicle)
    assert ask(shop, part)[0][part]["reference"]["status"] == "none"
    with Session(engine()) as db:
        db.get(Vehicle, vehicle["id"]).manufacturer = "BMW"
        db.commit()
    assert ask(shop, part)[0][part]["reference"]["status"] == "none"


def test_stock_names_meet_the_types_of_offers(shop, vehicle):
    load(shop, [offer(n, 30000 + n, "Двері передні праві Volvo XC90 16-22 Б/В", oem="31442222", category="Двері", subcategory="Двері передні праві") for n in range(3)])
    part = add_part(shop, vehicle, "Двері передні праві")
    assert ask(shop, part)[0][part]["reference"]["recommended"] == "30001.00"


def test_contract_plan_row_shows_the_reference(shop, vehicle):
    load(shop, [offer(n, 2000) for n in range(3)])
    type_id = "6864e849-c4d6-5494-b5be-0334e5f03b43"
    origin = dict(canonical_type_id=type_id, name_uk="Генератор", position=dict(side="not_specified", position="not_specified", mount="not_specified"),
                  oem=[dict(code="36011427", status="source_linked", fitment="vehicle_listed", scope="type")])
    with Session(engine()) as db:
        car = db.get(Vehicle, vehicle["id"])
        item = DismantlingItem(account_id=car.account_id, vehicle_id=car.id, name="Генератор", source="test", catalog_key="generator",
                               category_key="electric", category_name="Електрика", subcategory_key="generator", subcategory_name="Генератор",
                               plan_v3=dict(canonical_part_type_id=type_id, catalogue_contract=origin))
        db.add(item)
        db.commit()
        id = item.id
    for _ in range(200):
        response = shop.get(f"/api/v1/vehicles/{vehicle['id']}/dismantling-v3/items/{id}/references")
        assert response.status_code == 200, response.text
        reference = response.json()["market_reference"]
        if reference["status"] != "preparing":
            break
        time.sleep(.05)
    assert reference["recommended"] == "2000.00" and response.json()["catalogue_contract"] == origin and response.json()["price_references"] == []
    assert "aleto" not in response.text.lower()


def test_rollback_flag_returns_the_previous_behaviour(shop, vehicle, monkeypatch):
    load(shop, [offer(n, 2000) for n in range(3)])
    part = add_part(shop, vehicle)
    monkeypatch.setenv("WAREHOUSE_PRICE_ENGINE_ENABLED", "false")
    assert shop.post("/api/v1/pricing/guidance", json=dict(ids=[part])).status_code == 503
    assert shop.get("/api/v1/catalogue/admin/studio-profiles").json() == {"studio_profiles": []}
    submit(shop, "prices", [offer(9, 1)], expected=403)
    monkeypatch.setenv("WAREHOUSE_STORED_PRICE_REFERENCE_ENABLED", "true")
    old = shop.post("/api/v1/pricing/guidance", json=dict(ids=[part]))
    assert old.status_code == 200 and "reference" not in old.json()["items"][0] and "aleto" not in old.text.lower()


def test_external_search_stays_off(shop, vehicle):
    part = add_part(shop, vehicle)
    assert shop.get("/api/v1/catalogue/admin/studio-profiles").json() == {"studio_profiles": ["prices"]}
    submit(shop, "catalogue", [offer(1, 1)], expected=403)
    assert shop.post("/api/v1/pricing/previews", json=dict(ids=[part], mode="median", currency="UAH", rounding=1, overwrite=True, request_key=str(uuid4()))).status_code == 503


def test_failure_of_the_engine_is_only_a_missing_reference(shop, vehicle, monkeypatch):
    load(shop, [offer(n, 2000) for n in range(3)])
    part = add_part(shop, vehicle)

    def broken(*args):
        raise RuntimeError("broken base")
    with monkeypatch.context() as patch:
        patch.setattr(warehouse, "build", broken)
        assert ask(shop, part)[0][part]["reference"]["status"] == "unavailable"
        patch.setattr(warehouse, "_answer_all", broken)
        assert ask(shop, part)[0][part]["reference"]["status"] == "unavailable"
    warehouse.views.failed.clear()
    assert ask(shop, part)[0][part]["reference"]["status"] == "recommended"


def test_foreign_part_is_not_priced(shop, vehicle):
    from conftest import signup
    part = add_part(shop, vehicle)
    shop.post("/api/v1/auth/logout")
    signup(shop, "stranger@example.test")
    assert shop.post("/api/v1/pricing/guidance", json=dict(ids=[part])).status_code == 404


def test_listing_model():
    known = {"a4": "A4", "xc90": "XC90", "a6": "A6"}
    names = {"XC90 II": "XC90", "A4 B9 Avant": "A4", "A6 (4G2, C7)": "A6", "A4 Allroad": None, "X5": None, "": None}
    assert {name: warehouse.listing_model(name, known) for name in names} == names


def test_exported_package_loads_into_the_base(shop, vehicle, tmp_path):
    spec = importlib.util.spec_from_file_location("export_price_base", Path(__file__).parents[2] / "tools" / "export_price_base.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    path = tmp_path / "studio.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE jobs (id INTEGER, manufacturer TEXT, model TEXT, catalogue TEXT)")
        db.execute("CREATE TABLE parts (job_id INTEGER, payload TEXT)")
        db.execute("INSERT INTO jobs VALUES (1,'VOLVO','XC90','https://aleto.ua/car/volvo-xc90-16-/')")
        for number in (1, 2, 3, 3):
            db.execute("INSERT INTO parts VALUES (1,?)", (json.dumps(dict(
                source_article=f"listing-{number}", part_name="Генератор Volvo XC90 16-22 T6 Б/В", oem="36011427", condition="Б/В", category="Електрика",
                subcategory="Генератор", price_uah="88200", price_usd="2100", source_url=f"{URL}{number}/", observed_at=utcnow().isoformat())),))
    db.close()
    content = path.read_bytes()
    tool.main(tmp_path / "out", str(path))
    assert path.read_bytes() == content
    package = (tmp_path / "out" / "prices-01.zip").read_bytes()
    r = shop.post("/api/v1/catalogue/admin/jobs?profile=prices", content=package, headers={"Content-Type": "application/octet-stream", "X-Catalogue-Filename": "prices-01.zip"})
    assert r.status_code == 201, r.text
    finish_operation(shop, shop.post(f"/api/v1/catalogue/admin/jobs/{r.json()['id']}/preview", json=dict(verified_only=True, auto_apply=True)), 200)
    part = add_part(shop, vehicle)
    assert ask(shop, part)[0][part]["reference"]["offer_count"] == 3
    assert tool.catalogue_years("https://aleto.ua/ua/car/volvo-xc60-2018-2023/") == ("2018", "2023")
    assert tool.model_name("ALFA ROMEO", "ROMEO", "https://aleto.ua/ua/car/alfa-romeo-giulia-16-/") == "GIULIA"
