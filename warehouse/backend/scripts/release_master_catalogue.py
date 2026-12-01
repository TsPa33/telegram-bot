"""Run one transactional staging release for Master taxonomy and price evidence."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from import_aleto_studio_prices import run as import_prices
from import_master_catalogue import import_catalogue

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.config import database_url, is_staging


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("package", type=Path)
    parser.add_argument("aleto_directory", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--tunnel-port", type=int)
    args = parser.parse_args()
    if not is_staging() or os.getenv("RAILWAY_ENVIRONMENT_NAME") != "warehouse-staging":
        parser.error("Use the warehouse-staging environment")
    if args.tunnel_port is not None and (args.apply or not 1 <= args.tunnel_port <= 65535):
        parser.error("--tunnel-port is for read-only verification")

    source_manifest = args.package / "SHA256_MANIFEST.json"
    source_sha = hashlib.sha256(source_manifest.read_bytes()).hexdigest()
    price_manifest = json.loads((args.aleto_directory / "manifest.json").read_bytes())
    if price_manifest.get("source_manifest_sha256") != source_sha:
        parser.error("The Master and prepared Aleto data must use the same source manifest")

    url = make_url(database_url())
    if args.tunnel_port is not None:
        url = url.set(host="127.0.0.1", port=args.tunnel_port)
    database = create_engine(url)
    reference_uri = args.reference.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(reference_uri, uri=True)) as reference, Session(database) as db, db.begin():
        if not args.apply:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        prices = import_prices(db, args.aleto_directory, apply=args.apply, manage_transaction_mode=False)
        prices_changed = any(key.endswith(("_inserted", "_updated")) and value for key, value in prices.items())
        taxonomy = import_catalogue(
            db, reference, args.package, apply=args.apply, bump_revision=not prices_changed,
        )
        connection = db.execute(text(
            "SELECT current_database(), current_setting('transaction_read_only')"
        )).one()
    print(json.dumps({
        "mode": "apply" if args.apply else "read-only",
        "database": connection[0],
        "transaction_read_only": connection[1] == "on",
        "source_manifest_sha256": source_sha,
        "taxonomy": taxonomy,
        "aleto": prices,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
