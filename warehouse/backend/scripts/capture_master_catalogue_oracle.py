"""Capture exact read-only Oracle fixtures using staging's Catalogue adapter."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException

from app.config import is_staging
from app.services.master_parts_reconciliation import linked_offers
from app.services.unified_catalogue import CatalogueAdapter, CatalogueUnavailable, checked_plan
from app.services.vin_source_directory import fetch

CONTROLS = [
    (107555, "passenger", 120, 13084, "VOLVO", "XC90 II (256)", 2018),
    (8387, "commercial", 24, 5539, "DAF", "XF 105", 2007),
    (12470, "passenger", 16, 9831, "BMW", "3 (F30, F80)", 2014),
    (117078, "passenger", 5, 14695, "AUDI", "A4 (8W2, B9)", 2016),
    (16124, "passenger", 93, 7866, "RENAULT", "MEGANE III Наклонная задняя часть (BZ0_)", 2010),
    (3637, "passenger", 111, 98, "TOYOTA", "COROLLA Compact (_E10_)", 1994),
    (18449, "passenger", 16, 5389, "BMW", "3 (E90)", 2006),
]


def capture(adapter, identity):
    graph = adapter.get("global:vehicles/source-graph", identity)
    if (graph.get("identity") != identity or graph.get("status") != "available"
            or graph.get("source_scope") != "oracle_vehicle_prd_article_oem"):
        raise ValueError("Unverified Oracle graph")
    plan = graph["plan"]
    checked_plan(plan)
    linked_offers({**plan, "article_graph": graph["article_graph"]})
    attrs = fetch(adapter, "attributes", {
        "kind": identity["kind"], "car_id": identity["car_id"], "limit": 50,
    }, identity["kind"])
    if attrs.get("truncated") is not False or attrs.get("source_modification_id") != identity["car_id"]:
        raise ValueError("Unverified Oracle attributes")
    return graph, attrs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if not is_staging() or os.getenv("RAILWAY_ENVIRONMENT_NAME") != "warehouse-staging":
        parser.error("Use Warehouse staging's read-only Catalogue adapter")
    repository = Path(__file__).resolve().parents[3]
    if args.output.resolve().is_relative_to(repository):
        parser.error("Store Oracle captures outside the repository")
    args.output.mkdir(parents=True, exist_ok=True)
    failures = []
    for car_id, kind, maker_id, model_id, *_ in CONTROLS:
        identity = dict(kind=kind, manufacturer_id=maker_id, model_id=model_id, car_id=car_id)
        try:
            graph, attrs = capture(CatalogueAdapter(), identity)
        except (CatalogueUnavailable, HTTPException, KeyError, TypeError, ValueError) as error:
            failures.append({"car_id": car_id, "error": type(error).__name__})
            continue
        for name, data in (("graph", graph), ("attributes", attrs)):
            path = args.output / f"oracle-{name}-{car_id}.json"
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"control_captures_missing": failures}, sort_keys=True))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
