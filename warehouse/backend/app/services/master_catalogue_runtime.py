"""Staging reference bindings from reviewed Master types to exact PRD checksums."""
from sqlalchemy import select

from app.config import is_staging
from app.models.canonical import CanonicalType

KEY = "master_catalogue_046"


def bindings(db, categories):
    if not is_staging():
        return {}
    wanted = {
        (row["product_id"], row["source_prd_sha256"])
        for row in categories
        if row.get("source_prd_sha256") and row.get("kind") == "part"
    }
    if not wanted:
        return {}
    matches = {}
    conflicts = set()
    for canonical in db.scalars(select(CanonicalType).where(CanonicalType.provenance[KEY].as_string().is_not(None))):
        meta = canonical.provenance.get(KEY, {})
        for ref in meta.get("prd", []):
            key = (ref["product_id"], ref["source_sha"])
            if key not in wanted:
                continue
            if key in matches:
                conflicts.add(key)
            matches[key] = canonical
    return {key: value for key, value in matches.items() if key not in conflicts}


def part_type(known, row):
    return known.get((row["product_id"], row.get("source_prd_sha256")))
