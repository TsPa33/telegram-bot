"""Build a versioned local Master Catalogue reference from the verified handoff."""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

APPROVED_REUSE = {
    "025c18d9-bb3b-5f2f-a1c9-0ae778409a76": "f227cd57-ec41-5f06-948c-6d8b44935b87",
    "3bf61c41-291c-512a-aaf8-43407d32cf06": "cf548e16-c151-5450-9d75-628f2cc721a7",
    "400eca87-202a-5293-9a8a-e207939b1aae": "a851d37a-4b3b-538a-881a-8a712390baa7",
    "b7cc32ba-b841-5064-9d13-cce49fd6fec7": "411e5b3f-83b4-5615-b098-2c21d499706f",
    "cbf780c9-4ece-5693-80ce-f018a05cbb11": "5a93bbc4-7d67-564a-95b8-dcfaa24b3355",
    "fd173bcc-a83e-532f-b3d5-a44465e541a8": "55f491cc-77c2-5566-8032-bf1fdbb6abc9",
}
INPUTS = (
    "review38/types.csv", "review40/catalogue_review.sqlite3",
    "master_final/prd_context_rules.csv", "master_final/oracle_audit.csv",
    "review46/crosswalk.csv", "review46b/hierarchy_review.csv",
    "review41/vehicle_candidates.csv", "review44/contextual_oem_pairs.csv",
)


def read_csv(root, name):
    with (root / name).open(encoding="utf-8-sig", newline="") as source:
        return list(csv.DictReader(source))


def verify_inputs(root):
    manifest_bytes = (root / "SHA256_MANIFEST.json").read_bytes()
    manifest = {row["path"]: row for row in json.loads(manifest_bytes)["files"]}
    for name in INPUTS:
        contents = (root / name).read_bytes()
        expected = manifest[name]
        if len(contents) != expected["bytes"] or hashlib.sha256(contents).hexdigest() != expected["sha256"]:
            raise ValueError(f"Manifest mismatch for {name}")
    return hashlib.sha256(manifest_bytes).hexdigest()


def prepare(root, database, registry, live_registry=None):
    from app.services.canonical_rules import norm

    manifest_sha = verify_inputs(root)
    types = read_csv(root, INPUTS[0])
    crosswalk = {row["master_id"]: row for row in read_csv(root, INPUTS[4])}
    hierarchy = {row["master_id"]: row for row in read_csv(root, INPUTS[5])}
    live_registry = live_registry or {}
    local_names = defaultdict(list)
    master_names = Counter(norm(row["name"]) for row in types)
    for key, row in {**registry, **live_registry}.items():
        local_names[norm(row["name"])].append(key)

    prd_audit = defaultdict(list)
    for row in read_csv(root, INPUTS[3]):
        prd_audit[(row["prd_id"], norm(row["source_group"]), norm(row["source_name"]), norm(row["usage"]))].append(row)
    rules = read_csv(root, INPUTS[2])
    competing = defaultdict(set)
    for row in rules:
        competing[(row["prd_id"], norm(row["source_group"]), norm(row["source_name"]), norm(row["usage"]))].add(row["type_id"])

    proposals = dict(database.execute("SELECT id, semantic_decision FROM review39_proposal_decisions"))
    attributes = {row[0] for row in database.execute("SELECT DISTINCT type_id FROM r40_type_attributes")}
    pairs = defaultdict(list)
    for left, right, decision in database.execute("SELECT code_a, code_b, decision FROM review39_pair_decisions"):
        pairs[left].append([right, decision])
        pairs[right].append([left, decision])

    database.executescript("""
        CREATE TABLE warehouse_master_version (manifest_sha TEXT PRIMARY KEY);
        CREATE TABLE warehouse_master_decisions (
            master_id TEXT PRIMARY KEY REFERENCES types(id), decision TEXT NOT NULL,
            warehouse_uuid TEXT, taxonomy_status TEXT NOT NULL,
            warehouse_mapping_status TEXT NOT NULL, applicability_status TEXT NOT NULL,
            position_status TEXT NOT NULL, oem_status TEXT NOT NULL,
            price_status TEXT NOT NULL, evidence TEXT NOT NULL
        );
        CREATE TABLE warehouse_prd_decisions (
            prd_id TEXT NOT NULL, type_id TEXT NOT NULL REFERENCES types(id),
            source_group TEXT NOT NULL, source_name TEXT NOT NULL, usage TEXT NOT NULL,
            prd_mapping_status TEXT NOT NULL, evidence TEXT NOT NULL
        );
        CREATE TABLE warehouse_scoped_evidence (
            source_file TEXT NOT NULL, source_row INTEGER NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY (source_file, source_row)
        );
    """)
    database.execute("INSERT INTO warehouse_master_version VALUES (?)", (manifest_sha,))
    counts = Counter()
    for row in types:
        master_id, code = row["id"], row["code"]
        name = norm(row["name"])
        target = APPROVED_REUSE.get(master_id)
        cross = crosswalk[master_id]
        candidates = sorted(local_names[name])
        code_type = registry.get(target)
        live_type = live_registry.get(target)
        current_match = bool(
            target and code_type and live_type
            and cross["status"] == "exact_identity_candidate"
            and cross["warehouse_id"] == target
            and [target] == candidates and master_names[name] == 1
            and all(norm(code_type[k]) == norm(live_type[k]) for k in ("name", "category", "subcategory"))
            and norm(live_type["name"]) == name
            and norm(live_type["subcategory"]) == norm(row["subcategory"])
        )
        if current_match:
            decision, mapping = "reuse_existing_type", "verified"
        elif target and code_type and candidates == [target]:
            decision, mapping = "retain_as_provisional", "live_registry_review"
        elif candidates or master_names[name] > 1 or master_id in hierarchy:
            decision, mapping = "defer_conflict", "review_required"
        else:
            decision, mapping = "retain_as_provisional", "unresolved"
        evidence = {
            "source_status": row["publication_status"], "normalized_name": name,
            "warehouse_candidates": candidates, "crosswalk": cross["status"],
            "hierarchy_review": hierarchy.get(master_id),
            "proposal_decision": proposals.get(master_id), "pair_decisions": pairs[code],
            "has_review_attributes": master_id in attributes, "authorized_uuid": target,
        }
        database.execute(
            "INSERT INTO warehouse_master_decisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (master_id, decision, target if current_match else None,
             "verified" if current_match else "provisional", mapping,
             "unverified", "unverified", "unverified", "unverified",
             json.dumps(evidence, ensure_ascii=False, sort_keys=True)),
        )
        counts[decision] += 1

    for rule in rules:
        context = (rule["prd_id"], norm(rule["source_group"]), norm(rule["source_name"]), norm(rule["usage"]))
        sources = prd_audit[context]
        matches = {row["type_id"] for row in sources if row["type_id"]}
        consistent = len(competing[context]) == 1 and matches == {rule["type_id"]}
        status = "source_context_matched" if consistent else "review_required"
        database.execute(
            "INSERT INTO warehouse_prd_decisions VALUES (?, ?, ?, ?, ?, ?, ?)",
            (rule["prd_id"], rule["type_id"], rule["source_group"], rule["source_name"], rule["usage"],
             status, json.dumps({"source_rows": len(sources), "source_type_ids": sorted(matches),
                                 "competing_type_ids": sorted(competing[context])})),
        )
        counts[status] += 1
    for name in INPUTS[6:]:
        database.executemany(
            "INSERT INTO warehouse_scoped_evidence VALUES (?, ?, ?)",
            ((name, index, json.dumps(row, ensure_ascii=False)) for index, row in enumerate(read_csv(root, name), 2)),
        )
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--warehouse-registry", type=Path, help="Current Warehouse canonical types API response or JSON keyed by UUID")
    args = parser.parse_args()
    repository = Path(__file__).resolve().parents[3]
    if args.output.resolve().is_relative_to(repository):
        parser.error("Keep source evidence outside Git")
    if args.output.exists():
        parser.error("Use a new versioned output file")
    from app.services.canonical_rules import TYPES

    live_registry = None
    if args.warehouse_registry:
        export = json.loads(args.warehouse_registry.read_text(encoding="utf-8"))
        if "items" in export:
            live_registry = {row["id"]: row for row in export["items"]}
            if len(live_registry) != len(export["items"]):
                raise ValueError("Duplicate UUID in Warehouse registry export")
        else:
            live_registry = export
    verify_inputs(args.package)
    source_uri = (args.package / INPUTS[1]).resolve().as_uri() + "?mode=ro"
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        candidate = Path(tmp) / "master.sqlite3"
        with sqlite3.connect(source_uri, uri=True) as original, sqlite3.connect(candidate) as database:
            original.backup(database)
            database.execute("PRAGMA foreign_keys = ON")
            counts = prepare(args.package, database, TYPES, live_registry)
            if (database.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                    or database.execute("PRAGMA foreign_key_check").fetchone()):
                raise ValueError("Reference integrity check failed")
        candidate.rename(args.output)
    print(json.dumps(counts, sort_keys=True))


if __name__ == "__main__":
    main()
