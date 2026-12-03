"""Erase the working data of one TEST account: vehicles, plans, stock, sales, orders, buyers and their history.

    python -m app.purge_test_workspace owner@example.test            # only counts
    python -m app.purge_test_workspace owner@example.test --apply --confirm owner@example.test

Works only in staging or on a local *_test database. The account, team, subscription, catalogues and paid VIN
answers stay. Photo files are not touched. A client never reaches this: the product has only vehicle_removal.
"""
import argparse
import json

from sqlalchemy import func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

import app.models  # noqa: F401  registers the tables
from app.config import database_url, is_staging
from app.db import Base, engine
from app.models import Account, PlanPartsResponse

TABLES = ("vehicles", "parts", "operations", "photos", "vehicle_photos", "stock_requests", "buyers", "orders", "order_lines",
          "order_reservations", "order_events", "order_requests", "price_decisions", "assembly_memberships", "dismantling_items",
          "dismantling_annotations", "dismantling_requests", "vehicle_checklist_items", "vehicle_configurations",
          "plan_parts_article_receipts", "warehouse_donor_provenance", "warehouse_entitlement_returns", "warehouse_dismantling_usage")


def allowed():
    url = make_url(database_url())
    return is_staging() or url.host in ("localhost", "127.0.0.1", "::1") and (url.database or "").endswith("_test")


def owned_rows(name, account_id):
    table = Base.metadata.tables[name]
    return table, (table.c.account_id if "account_id" in table.c else table.c.workspace_id) == account_id


def orphans(db):
    """References to erased rows: the triggers and foreign keys are off during the purge, so check them here."""
    found = []
    for table in Base.metadata.tables.values():
        for key in table.foreign_keys:
            if key.column.table.name in TABLES and key.column.name == "id":
                target = key.column.table.alias("target")
                missing = ~select(target.c.id).where(target.c.id == key.parent).exists()
                if db.scalar(select(func.count()).select_from(table).where(key.parent.is_not(None), missing)):
                    found.append(f"{table.name}.{key.parent.name}")
    return found


def purge(db, email, apply=False):
    if not allowed():
        raise SystemExit("Дозволено лише для staging або локальної тестової бази")
    account = db.scalar(select(Account).where(func.lower(Account.email) == email.strip().lower()).with_for_update())
    if account is None or account.workspace_account_id not in (None, account.id):
        raise SystemExit("Власника з такою адресою не знайдено")
    counts = {name: db.scalar(select(func.count()).select_from(table).where(mine))
              for name, (table, mine) in ((name, owned_rows(name, account.id)) for name in TABLES)}
    if not apply:
        return counts
    db.execute(text("SET LOCAL session_replication_role = replica"))
    db.execute(update(PlanPartsResponse).where(PlanPartsResponse.account_id == account.id).values(vehicle_id=None))
    for name in TABLES:
        table, mine = owned_rows(name, account.id)
        db.execute(table.delete().where(mine))
    if broken := orphans(db):
        db.rollback()
        raise SystemExit("Скасовано: лишилися посилання на видалені записи: " + ", ".join(broken))
    db.commit()
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("email")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm", default="")
    args = parser.parse_args()
    if args.apply and args.confirm.strip().lower() != args.email.strip().lower():
        raise SystemExit("Повторіть адресу акаунта в --confirm")
    with Session(engine()) as session:
        print(json.dumps(dict(applied=args.apply, rows=purge(session, args.email, args.apply)), ensure_ascii=False, indent=1))
