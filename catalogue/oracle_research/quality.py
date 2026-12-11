"""Data Quality Engine. Reports problems; never modifies or drops source data."""
from __future__ import annotations

import hashlib
from collections import defaultdict

from . import catalogue, knowledge, oem
from .db import NORMAL_TIMEOUT_MS, Session
from .explorer import _table
from .sql_guard import GuardError, quote_identifier
from .sqlengine import table_row_estimates

NULL_SCAN_MAX_ROWS = 1_000_000
SAMPLE_ROWS = 20000


def _parts(cat):
    return [p for c in cat["categories"] for p in c["parts"]]


def analyze_duplicates(session: Session, kind: str, object_id: int) -> dict:
    cat = catalogue.build(session, kind, object_id)
    parts = _parts(cat)
    by_name = defaultdict(list)
    for p in parts:
        key = (p["name"] or "").strip().casefold()
        by_name[key].append(p["product_id"])
    dup_types = [dict(name=k, product_ids=v) for k, v in sorted(by_name.items()) if k and len(v) > 1]
    spellings = defaultdict(set)
    unnormalizable = []
    for p in parts:
        for o in p["oem"]:
            if o["normalized"] is None:
                unnormalizable.append(o["oem"])
                continue
            spellings[o["normalized"]].add(o["oem"])
    fmt = [dict(normalized=k, originals=sorted(v)) for k, v in sorted(spellings.items()) if len(v) > 1]
    zero = defaultdict(set)
    for k in spellings:
        zero[oem.zero_insensitive(k)].add(k)
    zero_c = [dict(zero_insensitive=k, normalized=sorted(v)) for k, v in sorted(zero.items()) if len(v) > 1]
    return dict(identity=cat["identity"], part_types=len(parts),
                duplicate_part_type_names=dup_types,
                oem_format_duplicates=dict(count=len(fmt), groups=fmt[:500],
                                           raw_unique=cat["counts"]["unique_oem_raw"],
                                           normalized_unique=cat["counts"]["unique_oem_normalized"]),
                leading_zero_candidates=dict(count=len(zero_c), groups=zero_c[:200]),
                oem_without_alphanumerics=sorted(set(unnormalizable))[:100],
                action="report only; originals retained, nothing merged or deleted")


def analyze_oem_conflicts(session: Session, kind: str, object_id: int) -> dict:
    cat = catalogue.build(session, kind, object_id)
    parts = _parts(cat)
    owners = defaultdict(set)
    names = {p["product_id"]: p["name"] for p in parts}
    cats = {p["product_id"]: None for p in parts}
    for c in cat["categories"]:
        for p in c["parts"]:
            cats[p["product_id"]] = c["category"]
    for p in parts:
        for o in p["oem"]:
            if o["normalized"] is not None:
                owners[o["normalized"]].add(p["product_id"])
    conflicts = []
    for key, pids in sorted(owners.items()):
        if len(pids) > 1:
            groups = {cats[p] for p in pids}
            conflicts.append(dict(oem_normalized=key, product_ids=sorted(pids),
                                  part_names=sorted({names[p] or "" for p in pids}),
                                  categories=sorted(g or "" for g in groups),
                                  cross_category=len(groups) > 1))
    without_oem = [dict(product_id=p["product_id"], name=p["name"], evidence_articles=p["evidence_articles"])
                   for p in parts if not p["oem"]]
    unnamed_with_oem = [p["product_id"] for p in parts if p["oem"] and not p["name"]]
    return dict(identity=cat["identity"],
                one_oem_many_part_types=dict(count=len(conflicts),
                                             cross_category=sum(c["cross_category"] for c in conflicts),
                                             items=conflicts[:300]),
                parts_without_oem=dict(count=len(without_oem), items=without_oem[:300]),
                oem_without_part_name=dict(count=len(unnamed_with_oem), product_ids=unnamed_with_oem),
                interpretation="shared OEMs can be kits, assemblies, genuinely shared OE parts or source errors; "
                               "no automatic resolution")


def catalogue_coverage(session: Session, kind: str, object_id: int) -> dict:
    cat = catalogue.build(session, kind, object_id)
    per_cat = []
    for c in cat["categories"]:
        n = len(c["parts"])
        w = sum(bool(p["oem"]) for p in c["parts"])
        per_cat.append(dict(category=c["category"], part_types=n, with_oem=w,
                            coverage_percent=round(100 * w / n, 1) if n else None))
    return dict(identity=cat["identity"], counts=cat["counts"], categories=per_cat, timings=cat["timings"])


def compare_vehicles(session: Session, items: list) -> dict:
    if not 2 <= len(items) <= 6:
        raise GuardError("compare_size", "Compare 2 to 6 objects")
    built = []
    for it in items:
        cat = catalogue.build(session, it["kind"], int(it["id"]))
        parts = _parts(cat)
        built.append(dict(key=f"{it['kind']}:{it['id']}", identity=cat["identity"], counts=cat["counts"],
                          types={p["product_id"] for p in parts},
                          oems={o["normalized"] for p in parts for o in p["oem"]}))
    pairs = []
    for i in range(len(built)):
        for j in range(i + 1, len(built)):
            a, b = built[i], built[j]
            pairs.append(dict(a=a["key"], b=b["key"],
                              part_types_shared=len(a["types"] & b["types"]),
                              part_types_jaccard=round(len(a["types"] & b["types"]) / len(a["types"] | b["types"]), 4)
                              if a["types"] | b["types"] else None,
                              oem_shared=len(a["oems"] & b["oems"]),
                              oem_jaccard=round(len(a["oems"] & b["oems"]) / len(a["oems"] | b["oems"]), 4)
                              if a["oems"] | b["oems"] else None))
    return dict(objects=[dict(key=b["key"], identity=b["identity"], counts=b["counts"]) for b in built],
                pairs=pairs, note="shared OEM numbers are source cross-references, not proof of interchangeability")


def analyze_null_values(session: Session, table: str, columns: list | None = None,
                        where_column: str | None = None, where_value=None) -> dict:
    table = _table(table)
    cols = session.query("SELECT COLUMN_NAME, DATA_TYPE FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='td1q2018' "
                         "AND TABLE_NAME=%s ORDER BY ORDINAL_POSITION", (table,), tuples=True).rows
    names = [c[0] for c in cols if not columns or c[0] in columns][:30]
    text = {c[0] for c in cols if c[1] in ("varchar", "char", "text", "enum")}
    if not names:
        raise GuardError("no_columns", "No matching columns")
    estimate = table_row_estimates(session).get(table, 0)
    exprs = ["COUNT(*) AS total_rows"]
    for n in names:
        q = quote_identifier(n)
        exprs.append(f"SUM({q} IS NULL) AS `{n}__null`")
        if n in text:
            exprs.append(f"SUM(TRIM({q})='') AS `{n}__empty`")
    where, scope, args = "", "whole table", None
    if where_column:
        quote_identifier(where_column)
        where, scope, args = f" WHERE `{where_column}`=%s", f"{where_column} = {where_value!r}", (where_value,)
        source = f"`{table}`"
    elif estimate > NULL_SCAN_MAX_ROWS:
        source = f"(SELECT * FROM `{table}` LIMIT {SAMPLE_ROWS}) AS s"
        scope = f"SAMPLE: first {SAMPLE_ROWS} rows in storage order (table ~{estimate:,} rows); not representative"
    else:
        source = f"`{table}`"
    if where_column:
        plan = session.query(f"EXPLAIN SELECT 1 FROM `{table}`{where}", args, tuples=True).rows
        if plan and plan[0][4] in ("ALL", "index") and estimate > NULL_SCAN_MAX_ROWS:
            raise GuardError("unindexed_filter", f"{where_column} is not indexed on a large table")
    row = session.query(f"SELECT {', '.join(exprs)} FROM {source}{where}", args, timeout_ms=NORMAL_TIMEOUT_MS * 3).rows[0]
    total = int(row["total_rows"] or 0)
    result = []
    for n in names:
        nulls = int(row.get(f"{n}__null") or 0)
        empty = int(row.get(f"{n}__empty") or 0) if n in text else None
        result.append(dict(column=n, nulls=nulls, empty_strings=empty,
                           missing_percent=round(100 * (nulls + (empty or 0)) / total, 2) if total else None))
    return dict(table=table, scope=scope, rows_examined=total, columns=result)


def analyze_orphan_records(session: Session, kind: str, object_id: int) -> dict:
    src = knowledge.SOURCES[kind]
    pds_products = {r[0] for r in session.query(f"SELECT DISTINCT productid FROM {src['pds']} FORCE INDEX (PRIMARY) "
                                                f"WHERE {src['pds_key']}=%s", (object_id,), tuples=True).rows}
    link_products = {r[0] for r in session.query("SELECT DISTINCT productid FROM article_links FORCE INDEX (linkageid) "
                                                 "WHERE linkageid=%s AND linkagetypeid=%s",
                                                 (object_id, src["linkage_type"]), tuples=True).rows}
    every = sorted(p for p in pds_products | link_products if p)
    named = set()
    for start in range(0, len(every), 500):
        b = every[start:start + 500]
        named |= {r[0] for r in session.query(f"SELECT id FROM prd WHERE id IN ({','.join(['%s'] * len(b))})",
                                              tuple(b), tuples=True).rows}
    zero_product_links = session.query("SELECT COUNT(*) FROM article_links FORCE INDEX (linkageid) WHERE linkageid=%s "
                                       "AND linkagetypeid=%s AND productid=0", (object_id, src["linkage_type"]),
                                       tuples=True).rows[0][0]
    keys = session.query("SELECT DISTINCT supplierid, datasupplierarticlenumber FROM article_links FORCE INDEX (linkageid) "
                         "WHERE linkageid=%s AND linkagetypeid=%s LIMIT 5000", (object_id, src["linkage_type"]),
                         tuples=True).rows
    missing_articles = 0
    checked = 0
    article_check = "checked"
    try:
        for start in range(0, len(keys), 300):
            b = keys[start:start + 300]
            found = {(r[0], r[1]) for r in session.query(
                "SELECT supplierId, DataSupplierArticleNumber FROM articles FORCE INDEX (PRIMARY) WHERE "
                f"(supplierId, DataSupplierArticleNumber) IN ({','.join(['(%s,%s)'] * len(b))})",
                tuple(v for k in b for v in k), tuples=True).rows}
            norm = {(s, a.upper()) for s, a in found}
            missing_articles += sum((s, a.upper()) not in norm for s, a in b)
            checked += len(b)
    except Exception as error:  # privilege missing on articles for a restricted identity
        article_check = "unavailable: " + getattr(error, "code", type(error).__name__)
    return dict(kind=kind, object_id=object_id,
                product_ids_without_prd_name=sorted(set(every) - named),
                linkage_rows_with_product_0=int(zero_product_links),
                linked_articles_checked=checked, linked_articles_missing_in_articles=missing_articles,
                articles_check=article_check,
                note="orphans are reported, never deleted")


def manufacturer_coverage(session: Session, manufacturer_id: int, kind: str = "passenger", sample_size: int = 10,
                          seed: str = "carpot-orm2") -> dict:
    if kind not in ("passenger", "commercial"):
        raise GuardError("bad_kind", "kind must be passenger or commercial")
    sample_size = max(1, min(int(sample_size), 25))
    flag = "ispassengercar" if kind == "passenger" else "iscommercialvehicle"
    table = knowledge.SOURCES[kind]["object_table"]
    models = session.query(f"SELECT DISTINCT id, description, constructioninterval FROM models FORCE INDEX (manufacturerid) "
                           f"WHERE manufacturerid=%s AND {flag}='True'", (manufacturer_id,), tuples=True).rows
    model_ids = sorted({m[0] for m in models})
    mods = []
    for start in range(0, len(model_ids), 300):
        b = model_ids[start:start + 300]
        mods += session.query(f"SELECT id, modelid FROM {table} FORCE INDEX (modelid) WHERE modelid IN "
                              f"({','.join(['%s'] * len(b))})", tuple(b), tuples=True).rows
    mods = sorted({(m[0], m[1]) for m in mods})
    ranked = sorted(mods, key=lambda m: hashlib.sha256(f"{seed}:{m[0]}".encode()).hexdigest())[:sample_size]
    sampled = []
    for car_id, model_id in ranked:
        cat = catalogue.build(session, kind, car_id)
        sampled.append(dict(id=car_id, model_id=model_id, description=cat["identity"]["description"],
                            construction_interval=cat["identity"]["construction_interval"],
                            part_types=cat["counts"]["unique_part_types"],
                            types_with_oem=cat["counts"]["types_with_oem"],
                            coverage_percent=cat["counts"]["type_oem_coverage_percent"],
                            unique_oem_normalized=cat["counts"]["unique_oem_normalized"]))
    empty = sum(1 for s in sampled if s["part_types"] == 0)
    return dict(manufacturer_id=manufacturer_id, kind=kind, models=len(model_ids), modifications=len(mods),
                sample=dict(method=f"sha256('{seed}:'+id) order, first {sample_size}", size=len(sampled),
                            empty_catalogues=empty, items=sampled),
                note="sample statistics, not totals for the manufacturer")
