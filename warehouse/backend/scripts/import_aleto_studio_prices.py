"""Dry-run or transactionally import a prepared Studio capture into Warehouse pricing."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import is_staging
from app.db import engine
from app.models.catalogue import CatalogueState
from app.services.catalogue_format import MAX_UPLOAD, parse_csv
from app.services.catalogue_import import LOCK, Planner, selected_rows


def read_batch(directory, entry):
    name = entry["file"]
    if Path(name).name != name or not name.endswith(".csv"):
        raise ValueError("Unexpected batch filename")
    path = directory / name
    if path.stat().st_size > MAX_UPLOAD:
        raise ValueError("Studio batch exceeds the Warehouse upload limit")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
        raise ValueError("Studio batch SHA-256 mismatch")
    rows = parse_csv(raw)
    if len(rows) != entry["rows"] or any(
        row["source"] != "aleto"
        or row["source_record"].get("association") != "listing_context_only"
        or not (row["price_uah"] or row["price_usd"])
        for row in rows
    ):
        raise ValueError("Studio batch contains an unexpected row")
    return rows


def plan(db, rows):
    with db.no_autoflush:
        savepoint = db.begin_nested()
        try:
            planner = Planner(db, None, {}, write=False, rows=rows, profile="prices")
            result = planner.run(rows)
            return result, planner.review_groups
        finally:
            savepoint.rollback()


def run(db, directory, *, apply=False, manage_transaction_mode=True):
    if db.bind.dialect.name != "postgresql":
        raise ValueError("Warehouse PostgreSQL is required")
    if not is_staging() or os.getenv("RAILWAY_ENVIRONMENT_NAME") != "warehouse-staging":
        raise ValueError("Studio imports require warehouse-staging")
    if apply:
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK})
    elif manage_transaction_mode:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    elif db.scalar(text("SHOW transaction_read_only")) != "on":
        raise ValueError("The outer dry-run transaction must be read-only")

    manifest = json.loads((directory / "manifest.json").read_bytes())
    batches = manifest["batches"]
    if not batches or len(batches) != len({row["file"] for row in batches}):
        raise ValueError("Expected distinct Studio import batches")
    counts = Counter()
    seen = set()
    for entry in batches:
        rows = read_batch(directory, entry)
        articles = {r["source_article"] for r in rows}
        if seen & articles:
            raise ValueError("An article appears in multiple Studio batches")
        seen.update(articles)
        counts["input_rows"] += len(rows)
        report, excluded = plan(db, rows)
        if excluded:
            rows = selected_rows(rows, excluded)
            counts["deferred_articles"] += len(excluded)
            report, conflicts = plan(db, rows)
            if conflicts:
                raise ValueError("Studio conflicts remain after excluding the affected articles")
        if report["unresolved_total"]:
            raise ValueError("Studio batch has remaining unresolved issues")
        if apply and rows:
            applied = Planner(db, None, {}, rows=rows, profile="prices").run(rows)
            if applied != report:
                raise ValueError("Studio write does not match its transactional preview")
        counts["eligible_articles"] += len({row["source_article"] for row in rows})
        for kind in ("offers", "prices", "applications", "paths"):
            for action, amount in report["counts"][kind].items():
                counts[f"{kind}_{action}"] += amount
    if len(seen) != manifest["counts"]["articles"] or counts["input_rows"] != manifest["counts"]["rows"]:
        raise ValueError("Manifest totals differ from the verified Studio batches")
    if apply and any(key.endswith(("_inserted", "_updated")) and n for key, n in counts.items()):
        state = db.get(CatalogueState, 1)
        if state is None:
            raise ValueError("Warehouse catalogue migrations are required")
        state.revision += 1
    return dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with Session(engine()) as db, db.begin():
        result = run(db, args.directory, apply=args.apply)
    print(json.dumps({**result, "mode": "apply" if args.apply else "read-only"}, sort_keys=True))


if __name__ == "__main__":
    main()
