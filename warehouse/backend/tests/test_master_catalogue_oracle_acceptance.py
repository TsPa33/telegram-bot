"""Opt-in acceptance with unmodified, read-only Oracle connector captures.

Set CARPOT_ORACLE_ACCEPTANCE_DIR to the private directory containing
oracle-graph-{car_id}.json and oracle-attributes-{car_id}.json, and
CARPOT_MASTER_ACCEPTANCE_PACKAGE and CARPOT_MASTER_ACCEPTANCE_REFERENCE
to the verified source archive directory and prepared SQLite respectively.
The ordinary Warehouse test database must be disposable.
"""

import importlib.util
import json
import os
import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import DismantlingItem, Operation, Part
from app.services import unified_catalogue

from scripts.capture_master_catalogue_oracle import CONTROLS


def captures(car_id):
    directory = os.getenv("CARPOT_ORACLE_ACCEPTANCE_DIR")
    if not directory:
        pytest.skip("Private Oracle connector capture directory was not supplied")
    paths = [Path(directory) / f"oracle-{name}-{car_id}.json" for name in ("graph", "attributes")]
    if not all(path.is_file() for path in paths):
        pytest.skip(f"Complete Oracle connector graph and attributes unavailable for {car_id}")
    return [json.loads(path.read_text(encoding="utf-8")) for path in paths]


def import_master(monkeypatch):
    package = os.getenv("CARPOT_MASTER_ACCEPTANCE_PACKAGE")
    reference = os.getenv("CARPOT_MASTER_ACCEPTANCE_REFERENCE")
    if not package or not reference:
        pytest.skip("Verified Master Catalogue package and prepared reference were not supplied")
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location("acceptance_master_import", scripts / "import_master_catalogue.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with sqlite3.connect(Path(reference).resolve().as_uri() + "?mode=ro", uri=True) as db_reference:
        with Session(engine()) as db, db.begin():
            return module.import_catalogue(db, db_reference, Path(package), apply=True)


def metrics(db, vehicle_id, payload, graph):
    rows = list(db.scalars(select(DismantlingItem).where(DismantlingItem.vehicle_id == vehicle_id)))
    product_rows = {unified_catalogue.row_product_id(row): row for row in rows
                    if unified_catalogue.row_product_id(row) is not None}
    assert set(product_rows) == {p["product_id"] for p in payload["categories"]}
    assert len({row.catalog_key for row in rows}) == len(rows)
    return {
        "categories": len({row.category_name for row in rows}),
        "subcategories": len({(row.category_name, row.subcategory_name) for row in rows
                              if row.subcategory_name != "Потребує уточнення"}),
        "source_functions": len(product_rows),
        "planned_rows": len(rows),
        "rows_with_oem_cross_reference": sum(
            any(graph["items"][index][3] for index in indexes)
            for indexes in graph["product_links"].values()
        ),
        "rows_with_articles": sum(bool(indexes) for indexes in graph["product_links"].values()),
    }, product_rows


@pytest.mark.parametrize("car_id,kind,maker_id,model_id,maker,model,year", CONTROLS,
                         ids=[str(control[0]) for control in CONTROLS])
def test_oracle_master_catalogue_acceptance(logged, monkeypatch, car_id, kind, maker_id, model_id, maker, model, year):
    source_graph, attributes = captures(car_id)
    payload = source_graph["plan"]["payload"]
    identity = {"kind": kind, "manufacturer_id": maker_id, "model_id": model_id, "car_id": car_id}
    assert source_graph["identity"] == identity
    assert source_graph["source_scope"] == "oracle_vehicle_prd_article_oem"
    assert payload["taxonomy_status"] == "unreviewed"
    assert attributes["truncated"] is False
    assert attributes["source_modification_id"] == car_id
    graph = source_graph["article_graph"]
    assert payload is unified_catalogue.checked_plan(source_graph["plan"])

    monkeypatch.setenv("WAREHOUSE_ENV", "staging")
    monkeypatch.setenv("WAREHOUSE_PUBLIC_ORIGIN", "https://warehouse.example.test")
    logged.headers["Origin"] = "https://warehouse.example.test"
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "warehouse-staging")
    monkeypatch.setenv("WAREHOUSE_MASTER_PARTS_ENABLED", "false")

    def gateway(self, path, params=None):
        endpoint = path.split("/")[-1]
        if endpoint == "source-graph":
            assert params == identity
            return source_graph
        if endpoint == "attributes":
            assert params["car_id"] == car_id and params["kind"] == kind
            return attributes
        if endpoint in ("manufacturers", "manufacturer-directory"):
            items = [{"id": maker_id, "name": maker}]
        elif endpoint == "models":
            assert params["manufacturer_id"] == maker_id
            items = [{"id": model_id, "name": model,
                      "construction_interval": payload["modification"]["constructioninterval"]}]
        elif endpoint == "modifications":
            assert params["model_id"] == model_id
            items = [{"id": car_id, "model_id": model_id, "name": payload["modification"]["description"],
                      "construction_interval": payload["modification"]["constructioninterval"]}]
        else:
            raise unified_catalogue.CatalogueUnavailable("acceptance_capture_has_no_requested_endpoint")
        return dict(source="oracle", kind=kind, items=items, next_after=None, truncated=False,
                    vehicle_identity_only=True, fitment_verified=False)

    monkeypatch.setattr(unified_catalogue.CatalogueAdapter, "get", gateway)

    def create():
        request = dict(intake_request_key=str(uuid4()), vin_intake_mode="catalogue",
                       source_identity={**{k: v for k, v in identity.items() if k != "car_id"},
                                           "source_modification_id": car_id, "confirmed": True},
                       catalogue_graph_sha=payload["source_snapshot_sha"],
                       manufacturer=maker, model=model, year=year)
        reply = logged.post("/api/v1/vehicles", json=request)
        assert reply.status_code == 201, reply.text
        return reply.json()["id"]

    before_id = create()
    with Session(engine()) as db:
        before, before_rows = metrics(db, before_id, payload, graph)
        before_names = {pid: row.name for pid, row in before_rows.items()}

    imported = import_master(monkeypatch)
    assert imported["checksum_bindings"] > 0
    after_id = create()
    with Session(engine()) as db:
        after, after_rows = metrics(db, after_id, payload, graph)
        after_names = {pid: row.name for pid, row in after_rows.items()}
        existing_ids = {pid: row.id for pid, row in after_rows.items()}
    after["renamed_from_exact_master_prd"] = sum(after_names[pid] != name for pid, name in before_names.items())
    assert after["source_functions"] == before["source_functions"]
    assert after["rows_with_articles"] == before["rows_with_articles"]
    assert after["rows_with_oem_cross_reference"] == before["rows_with_oem_cross_reference"]
    assert after["renamed_from_exact_master_prd"] > 0
    existing = logged.get(f"/api/v1/vehicles/{before_id}/global-dismantling").json()["master_taxonomy"]
    assert sum(value["name"] == after_names[int(pid)] != before_names[int(pid)]
               for pid, value in existing.items()) == after["renamed_from_exact_master_prd"]

    url = f"/api/v1/vehicles/{after_id}"
    state = logged.get(url + "/global-dismantling").json()
    product_id = next(pid for pid, indexes in graph["product_links"].items() if indexes)
    reply = logged.get(url + "/unified-catalogue/articles", params={"key": state["keys"][product_id]})
    assert reply.status_code == 200, reply.text
    assert reply.json()["articles"]
    assert all(item["vin_verified"] is False for item in reply.json()["articles"])

    for _ in range(2):
        reply = logged.post(url + "/oracle-catalogue-refresh")
        assert reply.status_code == 200, reply.text
        assert reply.json()["added"] == 0
    with Session(engine()) as db:
        _, current = metrics(db, after_id, payload, graph)
        assert {pid: row.id for pid, row in current.items()} == existing_ids
        assert db.scalar(select(func.count()).select_from(Part)) == 0
        assert db.scalar(select(func.count()).select_from(Operation).where(
            Operation.part_id.is_not(None)
        )) == 0

    print(json.dumps(dict(car_id=car_id, before=before, after=after), ensure_ascii=False))
