"""Staging reference bindings from reviewed Master types to exact PRD checksums."""
from itertools import chain

from sqlalchemy import select

from app.config import is_staging
from app.models.canonical import CanonicalType, MasterCatalogueBinding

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
    publication = db.execute(
        select(CanonicalType, MasterCatalogueBinding.prd)
        .join(MasterCatalogueBinding, MasterCatalogueBinding.type_id == CanonicalType.id)
    )
    legacy = db.scalars(select(CanonicalType).where(CanonicalType.provenance[KEY].as_string().is_not(None)))
    legacy_refs = ((canonical, canonical.provenance[KEY].get("prd", [])) for canonical in legacy)
    for canonical, refs in chain(publication, legacy_refs):
        for ref in refs:
            for source_sha in {ref["source_sha"], *ref.get("source_sha_aliases", [])}:
                key = (ref["product_id"], source_sha)
                if key not in wanted:
                    continue
                if key in matches and matches[key].id != canonical.id:
                    conflicts.add(key)
                matches[key] = canonical
    return {key: value for key, value in matches.items() if key not in conflicts}


def part_type(known, row):
    return known.get((row["product_id"], row.get("source_prd_sha256")))
