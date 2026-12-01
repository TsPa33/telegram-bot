import sqlite3

from sqlalchemy.orm import Session

from app.db import engine
from app.models.canonical import CanonicalType, MasterCatalogueBinding
from app.services.canonical_rules import type_record
from app.services.master_catalogue_runtime import bindings
from app.services.universal_catalogue import prd_record
from scripts.import_master_catalogue import batch_types, prd_binding


def test_curated_functions_are_independent_of_fitment_and_prices(tmp_path):
    review = tmp_path / "review40"
    review.mkdir()
    with sqlite3.connect(review / "catalogue_review.sqlite3") as db:
        db.execute("CREATE TABLE review39_pair_decisions (code_a, code_b, decision)")
        db.execute("INSERT INTO review39_pair_decisions VALUES ('LENS_B', 'OTHER', 'attribute_candidate')")
        db.execute("CREATE TABLE article_candidates (type_id, article)")
        db.execute("CREATE TABLE articles (article, original_names_json)")

    def source(name, code):
        return {
            "name": name, "code": code, "category": "LIGHT", "subcategory": "Оптика",
            "registry": "base", "origin": "curated_v22_prd",
        }

    sources = {
        "master-a": source("Фіксатор розсіювача фари", "LENS_A"),
        "master-b": source("Ущільнення розсіювача фари", "LENS_B"),
        "master-c": source("Бічний правий кронштейн ліхтаря", "LENS_C"),
        "master-d": source("Тримач оптичного модуля", "LENS_D"),
    }
    audit = {
        i: [{"type_id": master_id, "disposition": "candidate", "source_group": "Оптика",
             "source_name": row["name"], "scopes": "commercial_vehicle_prd",
             "reason": "explicit_prd_context_v22"}]
        for i, (master_id, row) in enumerate(sources.items(), start=1)
    }
    candidates = {i: [row[0]["type_id"]] for i, row in audit.items()}
    candidates[4].append("another-master-id")
    selected, deferred = batch_types(tmp_path, sources, audit, candidates, set(sources), {}, [], set())
    assert set(selected) == {"master-a"}
    assert selected["master-a"]["provenance"]["master_taxonomy_evidence"] == {
        "oracle_context_prd_ids": [1], "aleto_exact_function_titles": 0,
    }
    assert deferred == {
        "master-b": "generic_or_overlapping_function",
        "master-c": "lateral_position_is_not_a_function",
        "master-d": "functional_label_lacks_corroboration",
    }


def test_append_only_publication_resolves_only_exact_oracle_fields(monkeypatch):
    monkeypatch.setenv("WAREHOUSE_ENV", "staging")
    record = type_record("Кришка лінзи фари", "Освітлення", "Оптика")
    original_provenance = record["provenance"]
    audit = {
        "source_group": "Освещение", "source_name": "Крышка линзы фары",
        "normalized_description": "Крышка линзы", "usage": "",
    }
    _, edge = prd_binding(509, audit)
    actual = {
        "id": 509, "assemblygroupdescription": audit["source_group"], "description": audit["source_name"],
        "normalizeddescription": audit["normalized_description"], "usagedescription": "",
    }
    empty_checksum = prd_record(actual)["source_sha"]
    assert edge["source_sha_aliases"] == [empty_checksum]
    changed_checksum = prd_record({**actual, "description": "Крышка другой линзы"})["source_sha"]

    with Session(engine()) as db, db.begin():
        db.add(CanonicalType(**record))
        db.flush()
        db.add(MasterCatalogueBinding(type_id=record["id"], master_id="m1", manifest_sha="a" * 64, prd=[edge]))

    with Session(engine()) as db:
        wanted = [
            {"product_id": 509, "source_prd_sha256": checksum, "kind": "part"}
            for checksum in (edge["source_sha"], empty_checksum, changed_checksum)
        ]
        found = bindings(db, wanted)
        assert set(found) == {(509, edge["source_sha"]), (509, empty_checksum)}
        assert all(row.id == record["id"] and row.provenance == original_provenance for row in found.values())
