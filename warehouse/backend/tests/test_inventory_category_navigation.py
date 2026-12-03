"""Stock taxonomy is counted before pagination and stays separate from fitment."""
import json
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine
from app.main import app
from app.models import Category, DismantlingItem, Part, Vehicle
from app.services.catalogue_format import digest
from app.services.unified_catalogue import vehicle_basis
from conftest import signup


ENGINE = "Двигун та його системи"
ENGINE_PARTS = "Деталі двигуна"
UNKNOWN = "Потребує уточнення"


def test_inventory_category_counts_use_the_filtered_warehouse(logged, vehicle):
    other_donor = logged.post("/api/v1/vehicles", json={
        "manufacturer": "Other", "model": "Donor", "year": 2022,
    }).json()["id"]
    with Session(engine()) as db:
        account = db.get(Vehicle, vehicle["id"]).account_id

        def add_category(key, name, *, parent=None, archived=False):
            row = Category(account_id=account, source="category-test", external_key=key,
                           name=name, kind="subcategory" if parent else "category",
                           parent_id=parent, archived=archived)
            db.add(row)
            db.flush()
            return row.id

        engine_root = add_category("engine", ENGINE)
        engine_sub = add_category("details", ENGINE_PARTS, parent=engine_root)
        archived_sub = add_category("archive", "Старі деталі", parent=engine_root, archived=True)
        custom_root = add_category("custom", "Експериментальна полиця")
        placeholder = add_category("unknown", UNKNOWN)
        placeholder_sub = add_category("unknown-sub", UNKNOWN, parent=placeholder)

        def add_part(name, category, subcategory, **overrides):
            fields = dict(vehicle_id=vehicle["id"], condition="used", quantity=1, location="A1")
            fields.update(overrides)
            db.add(Part(account_id=account, name=name, category_id=category, subcategory_id=subcategory, **fields))

        for index in range(317):
            add_part(f"Гідравлічна деталь {index:03}", engine_root, engine_sub)
        add_part("Деталь без підкатегорії", engine_root, archived_sub)
        add_part("Деталь власника", custom_root, None)
        add_part("Старий запис із заглушкою", placeholder, placeholder_sub)
        add_part("Запис без категорії", None, None)
        add_part("Запис іншого донора", engine_root, engine_sub, vehicle_id=other_donor)
        add_part("Нульовий залишок", engine_root, engine_sub, quantity=0)
        add_part("Нове місце", engine_root, engine_sub, location="B3", condition="new")
        db.commit()

    endpoint = "/api/v1/parts"
    filters = dict(vehicle_id=vehicle["id"], in_stock=True, condition="used", location="A1",
                   category_facets=True, limit=25)

    def counts(result):
        return {(f["category_id"], f["subcategory_id"]): f["count"] for f in result["category_facets"]}

    response = logged.get(endpoint, params=filters)
    assert response.status_code == 200, response.text
    listing = response.json()
    assert listing["total"] == 321 and len(listing["items"]) == 25
    assert counts(listing) == {(engine_root, engine_sub): 317, (engine_root, None): 1,
                               (custom_root, None): 1, (None, None): 2}
    page = logged.get(endpoint, params={**filters, "category_id": engine_root, "subcategory_id": engine_sub,
                                        "offset": 300}).json()
    assert page["total"] == 317 and len(page["items"]) == 17
    assert all(item["inventory_category"] == {"category_id": engine_root, "subcategory_id": engine_sub}
               for item in page["items"])
    assert counts(page) == counts(listing)
    root_only = logged.get(endpoint, params={**filters, "category_id": engine_root, "subcategory_id": "__none__"}).json()
    assert root_only["total"] == 1 and root_only["items"][0]["subcategory_id"] == archived_sub
    assert root_only["items"][0]["inventory_category"] == {"category_id": engine_root, "subcategory_id": None}
    unknown = logged.get(endpoint, params={**filters, "category_id": "__unclassified__"}).json()
    assert unknown["total"] == 2
    assert {item["category_id"] for item in unknown["items"]} == {None, placeholder}
    assert all(item["inventory_category"] == {"category_id": None, "subcategory_id": None} for item in unknown["items"])
    assert logged.get(endpoint, params={**filters, "q": "гідравлічна"}).json()["total"] == 317

    legacy_filters = {**filters, "category_facets": False}
    legacy_group = logged.get(endpoint, params={
        **legacy_filters, "category_id": f"{custom_root},{placeholder}",
    }).json()
    assert legacy_group["total"] == 2
    assert {item["category_id"] for item in legacy_group["items"]} == {custom_root, placeholder}
    legacy_subcategory = logged.get(endpoint, params={**legacy_filters, "subcategory_id": archived_sub}).json()
    assert legacy_subcategory["total"] == 1 and legacy_subcategory["items"][0]["subcategory_id"] == archived_sub

    with TestClient(app) as outsider:
        signup(outsider, email="inventory-outsider@example.test")
        isolated = outsider.get(endpoint, params={**filters, "category_id": engine_root}).json()
        assert isolated["total"] == 0 and isolated["category_facets"] == []


def test_legacy_volvo_receipt_uses_reviewed_structure_without_changing_history(logged, monkeypatch):
    monkeypatch.delenv("WAREHOUSE_MASTER_PARTS_ENABLED", raising=False)
    car = logged.post("/api/v1/vehicles", json={"manufacturer": "Volvo", "model": "XC90 II", "year": 2016}).json()
    fixture = Path(__file__).parent / "fixtures" / "oracle_types_xc90_107555.json"
    raw = json.loads(fixture.read_text(encoding="utf-8"))["oracle"]
    products = [
        {**row, "product_id": row["prd"], "category_path": [row["category_path"][0], UNKNOWN]}
        for row in raw if row["prd"] in {150, 318, 1217}
    ]
    with Session(engine()) as db:
        donor = db.get(Vehicle, car["id"])
        payload = dict(manufacturer_id=120, model_id=13084, car_id=107555, categories=products)
        donor.dismantling_v3 = {"unified_catalogue": {
            "payload": payload, "sha256": digest(payload), "vehicle_basis": vehicle_basis(donor),
        }}
        root = Category(account_id=donor.account_id, source="workbench-existing", external_key="engine",
                        name=ENGINE, kind="category")
        db.add(root)
        db.flush()
        sub = Category(account_id=donor.account_id, source="workbench-existing", external_key="engine-parts",
                       name=ENGINE_PARTS, kind="subcategory", parent_id=root.id)
        db.add(sub)
        db.flush()
        expected_path = {"category_id": root.id, "subcategory_id": sub.id}
        rows = [DismantlingItem(
            account_id=donor.account_id, vehicle_id=donor.id, source="carpot.catalogue.v1",
            catalog_key=f"car:107555:product:{product['product_id']}", name=product["name_source"], quantity=1,
            category_name=UNKNOWN, category_key="legacy-review-root",
            subcategory_name=UNKNOWN, subcategory_key="legacy-review-sub",
            plan_v3={"inspection": "present"},
        ) for product in products]
        assert len(rows) == 3
        db.add_all(rows)
        db.flush()
        row_ids = [row.id for row in rows]
        db.commit()

    endpoint = f"/api/v1/vehicles/{car['id']}/assemblies"
    for row_id in row_ids:
        preview = logged.get(f"{endpoint}/{row_id}/preview")
        assert preview.status_code == 200, preview.text
        receipt = logged.post(endpoint, json={
            "request_key": str(uuid4()), "action": "receipt", "item_id": row_id,
            "token": preview.json()["token"], "confirm_physical": True,
        })
        assert receipt.status_code == 200, receipt.text

    response = logged.get("/api/v1/parts", params={"vehicle_id": car["id"], "category_facets": True})
    assert response.status_code == 200, response.text
    stock = response.json()
    assert stock["total"] == 3 and stock["category_facets"] == [{**expected_path, "count": 3}]
    for item in stock["items"]:
        assert item["quantity"] == 1 and item["inventory_category"] == expected_path
        assert {key: item[key] for key in expected_path} == expected_path
    with Session(engine()) as db:
        donor = db.get(Vehicle, car["id"])
        assert donor.dismantling_v3["unified_catalogue"]["payload"] == payload
        assert all(row.category_name == UNKNOWN for row in db.scalars(
            select(DismantlingItem).where(DismantlingItem.id.in_(row_ids))
        ))
