"""Catalogue Builder: Category -> Part -> Product ID -> OEM.

Based on the optimised CarPot_Oracle_Parts_Benchmark.py (2026-12-11) algorithm:
one indexed PDS read, one indexed article_links -> article_oe join, one batched
prd name read. Supplier article numbers, EAN and supplier names never leave
MySQL/this module: they are used only to establish part -> OEM evidence counts.
OEM links are TecAlliance cross-references (aftermarket article -> OE number),
not a factory EPC and not VIN fitment.
"""
from __future__ import annotations

import json
import time
from collections import defaultdict

from . import knowledge, oem
from .db import Session

ALGORITHMS = ("evidence_v2", "benchmark_v1", "batched_legacy")
KINDS = tuple(knowledge.SOURCES)


class CatalogueError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _ms(start):
    return round((time.perf_counter() - start) * 1000, 3)


def identity(session: Session, kind: str, object_id: int) -> dict:
    src = knowledge.SOURCES[kind]
    table = src["object_table"]
    if src["maker"] == "direct":
        sql = (f"SELECT o.id, o.description, o.fulldescription, o.constructioninterval, "
               f"NULL AS model_id, NULL AS model_name, o.manufacturerid AS manufacturer_id, "
               f"m.description AS manufacturer_name FROM {table} o FORCE INDEX (PRIMARY) "
               f"LEFT JOIN manufacturers m ON m.id=o.manufacturerid WHERE o.id=%s")
    else:
        sql = (f"SELECT o.id, o.description, o.fulldescription, o.constructioninterval, "
               f"o.modelid AS model_id, md.description AS model_name, md.manufacturerid AS manufacturer_id, "
               f"m.description AS manufacturer_name FROM {table} o FORCE INDEX (PRIMARY) "
               f"LEFT JOIN models md ON md.id=o.modelid "
               f"LEFT JOIN manufacturers m ON m.id=md.manufacturerid WHERE o.id=%s")
    rows = session.query(sql, (object_id,), max_rows=20).rows
    if not rows:
        raise CatalogueError("not_found", f"{kind} {object_id} not found in {table}")
    first = rows[0]
    makers = {r["manufacturer_id"] for r in rows}
    if len(makers) != 1 or first["manufacturer_id"] is None:
        raise CatalogueError("ambiguous_identity", f"{kind} {object_id}: ambiguous manufacturer {sorted(map(str, makers))}")
    names = sorted({r["manufacturer_name"] for r in rows if r["manufacturer_name"]})
    return dict(kind=kind, id=object_id, description=first["description"],
                full_description=first["fulldescription"], construction_interval=first["constructioninterval"],
                model_id=first["model_id"], model_name=first["model_name"],
                manufacturer_id=first["manufacturer_id"], manufacturer_name=names[0] if names else None,
                manufacturer_name_variants=names, source_table=table)


def _fetch_pds(session, src, object_id):
    sql = (f"SELECT DISTINCT nodeid, productid FROM {src['pds']} FORCE INDEX (PRIMARY) "
           f"WHERE {src['pds_key']}=%s AND productid>0")
    return session.query(sql, (object_id,), tuples=True)


def _fetch_link_counts(session, src, object_id):
    sql = ("SELECT productid, COUNT(DISTINCT supplierid, datasupplierarticlenumber) AS articles, "
           "COUNT(DISTINCT supplierid) AS suppliers FROM article_links FORCE INDEX (linkageid) "
           "WHERE linkageid=%s AND linkagetypeid=%s AND productid>0 GROUP BY productid")
    return session.query(sql, (object_id, src["linkage_type"]), tuples=True)


def _fetch_oem_evidence(session, src, object_id, manufacturer_id):
    sql = ("SELECT l.productid, CAST(o.OENbr AS BINARY) AS oem, "
           "COUNT(DISTINCT l.supplierid, l.datasupplierarticlenumber) AS articles, "
           "COUNT(DISTINCT l.supplierid) AS suppliers "
           "FROM article_links l FORCE INDEX (linkageid) "
           "JOIN article_oe o FORCE INDEX (supplierid) ON o.supplierid=l.supplierid "
           "AND o.datasupplierarticlenumber=l.datasupplierarticlenumber "
           "AND BINARY o.datasupplierarticlenumber=BINARY l.datasupplierarticlenumber "
           "AND o.manufacturerId=%s AND o.OENbr<>'' "
           "WHERE l.linkageid=%s AND l.linkagetypeid=%s AND l.productid>0 "
           "GROUP BY l.productid, CAST(o.OENbr AS BINARY)")
    return session.query(sql, (manufacturer_id, object_id, src["linkage_type"]), tuples=True)


def _fetch_benchmark_pairs(session, src, object_id, manufacturer_id):
    # Exact query shape of CarPot_Oracle_Parts_Benchmark.py 1.0.0 (collation-level DISTINCT).
    sql = ("SELECT DISTINCT l.productid, o.OENbr FROM article_links l FORCE INDEX (linkageid) "
           "LEFT JOIN article_oe o FORCE INDEX (supplierid) ON o.supplierid=l.supplierid "
           "AND o.datasupplierarticlenumber=l.datasupplierarticlenumber "
           "AND BINARY o.datasupplierarticlenumber=BINARY l.datasupplierarticlenumber "
           "AND o.manufacturerId=%s AND o.OENbr IS NOT NULL AND o.OENbr<>'' "
           "WHERE l.linkageid=%s AND l.linkagetypeid=%s AND l.productid>0")
    return session.query(sql, (manufacturer_id, object_id, src["linkage_type"]), tuples=True)


def _fetch_batched(session, src, object_id, manufacturer_id):
    """Legacy adapter 0.4.4 style: distinct article keys, then batched IN lookups."""
    links = session.query(
        "SELECT DISTINCT productid, supplierid, CAST(datasupplierarticlenumber AS BINARY) "
        "FROM article_links FORCE INDEX (linkageid) WHERE linkageid=%s AND linkagetypeid=%s AND productid>0",
        (object_id, src["linkage_type"]), tuples=True)
    keys = sorted({(r[1], bytes(r[2]).decode("utf-8")) for r in links.rows})
    refs = defaultdict(set)
    exec_ms = links.execute_ms
    fetch_ms = links.fetch_ms
    for start in range(0, len(keys), 200):
        batch = keys[start:start + 200]
        pairs = ",".join(["(%s,%s)"] * len(batch))
        result = session.query(
            f"SELECT supplierid, CAST(datasupplierarticlenumber AS BINARY), CAST(OENbr AS BINARY) "
            f"FROM article_oe FORCE INDEX (supplierid) WHERE (supplierid,datasupplierarticlenumber) IN ({pairs}) "
            f"AND manufacturerId=%s AND OENbr<>''",
            (*(v for k in batch for v in k), manufacturer_id), tuples=True)
        exec_ms += result.execute_ms
        fetch_ms += result.fetch_ms
        wanted = set(batch)
        for sid, art, code in result.rows:
            key = (sid, bytes(art).decode("utf-8"))
            if key in wanted:
                refs[key].add(bytes(code).decode("utf-8"))
    evidence = defaultdict(lambda: defaultdict(set))
    for product, sid, art in links.rows:
        key = (sid, bytes(art).decode("utf-8"))
        for code in refs.get(key, ()):
            evidence[product][code].add(key)
    rows = []
    for product, codes in evidence.items():
        for code, arts in codes.items():
            rows.append((product, code, len(arts), len({a[0] for a in arts})))
    per_product = defaultdict(set)
    for product, sid, art in links.rows:
        per_product[int(product)].add((sid, bytes(art)))
    linked = {p: (len(k), len({x[0] for x in k})) for p, k in per_product.items()}
    return rows, exec_ms, fetch_ms, len(links.rows), linked


def _fetch_names(session, product_ids):
    names = {}
    exec_ms = fetch_ms = 0.0
    ids = sorted(product_ids)
    for start in range(0, len(ids), 500):
        batch = ids[start:start + 500]
        result = session.query(
            "SELECT id, description, normalizeddescription, assemblygroupdescription, usagedescription "
            f"FROM prd FORCE INDEX (PRIMARY) WHERE id IN ({','.join(['%s'] * len(batch))})",
            tuple(batch), tuples=True)
        exec_ms += result.execute_ms
        fetch_ms += result.fetch_ms
        for pid, desc, norm, group, usage in result.rows:
            names.setdefault(pid, (desc, norm, group, usage))
    return names, exec_ms, fetch_ms


def _decode(value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    return value


def build(session: Session, kind: str, object_id: int, *, algorithm: str = "evidence_v2",
          oem_manufacturer_id: int | None = None) -> dict:
    """Build the full in-memory catalogue and stage timings."""
    if kind not in knowledge.SOURCES:
        raise CatalogueError("bad_kind", f"kind must be one of {KINDS}")
    if algorithm not in ALGORITHMS:
        raise CatalogueError("bad_algorithm", f"algorithm must be one of {ALGORITHMS}")
    src = knowledge.SOURCES[kind]
    total = time.perf_counter()
    timings = {}
    t = time.perf_counter()
    ident = identity(session, kind, object_id)
    timings["identity_ms"] = _ms(t)
    maker = oem_manufacturer_id or ident["manufacturer_id"]

    t = time.perf_counter()
    pds = _fetch_pds(session, src, object_id)
    link_counts = _fetch_link_counts(session, src, object_id) if algorithm == "evidence_v2" else None
    timings["parts_wall_ms"] = _ms(t)
    timings["parts_sql_ms"] = round(pds.total_ms + (link_counts.total_ms if link_counts else 0), 3)

    t = time.perf_counter()
    link_rows = None
    if algorithm == "evidence_v2":
        res = _fetch_oem_evidence(session, src, object_id, maker)
        oem_rows = [(r[0], _decode(r[1]), r[2], r[3]) for r in res.rows]
        timings["oem_sql_ms"] = res.total_ms
    elif algorithm == "benchmark_v1":
        res = _fetch_benchmark_pairs(session, src, object_id, maker)
        oem_rows = [(r[0], _decode(r[1]), None, None) for r in res.rows]
        timings["oem_sql_ms"] = res.total_ms
    else:
        oem_rows, ex, fe, link_rows, batched_linked = _fetch_batched(session, src, object_id, maker)
        timings["oem_sql_ms"] = round(ex + fe, 3)
    timings["oem_wall_ms"] = _ms(t)

    pds_products = {int(p) for _, p in pds.rows if p is not None}
    products = set(pds_products)
    linked = {}
    if link_counts:
        linked = {int(p): (a, s) for p, a, s in link_counts.rows}
    elif algorithm == "batched_legacy":
        linked = batched_linked
    products |= set(linked) | {int(r[0]) for r in oem_rows if r[0] is not None}
    t = time.perf_counter()
    names, ex, fe = _fetch_names(session, products)
    timings["names_sql_ms"] = round(ex + fe, 3)
    timings["names_wall_ms"] = _ms(t)

    t = time.perf_counter()
    nodes = defaultdict(set)
    for node, product in pds.rows:
        if product is not None and node is not None:
            nodes[int(product)].add(int(node))
    oems = defaultdict(dict)
    benchmark_link_types = set()
    for product, code, articles, suppliers in oem_rows:
        product = int(product)
        benchmark_link_types.add(product)
        if code is None or not str(code).strip():
            continue
        raw = str(code)
        oems[product][raw] = dict(oem=raw, normalized=oem.normalize(raw),
                                  evidence_articles=articles, evidence_suppliers=suppliers)
    timings["normalize_ms"] = _ms(t)

    t = time.perf_counter()
    categories = defaultdict(list)
    in_links_set = set(linked) if linked else benchmark_link_types
    for pid in sorted(products):
        desc, norm, group, usage = names.get(pid, (None, None, None, None))
        in_pds = pid in pds_products
        in_links = pid in in_links_set
        arts, sups = linked.get(pid, (None, None))
        codes = sorted(oems[pid].values(), key=lambda o: (o["normalized"] or "", o["oem"]))
        for code in codes:
            if code["evidence_suppliers"] is None:
                code["confidence"] = "tecdoc_crossref"
            else:
                code["confidence"] = ("tecdoc_crossref_multi_supplier" if code["evidence_suppliers"] >= 2
                                      else "tecdoc_crossref_single_supplier")
        confidence = ("source_direct" if in_pds and in_links else "pds_only" if in_pds else "linkage_only")
        categories[group or "(no source category)"].append(dict(
            product_id=pid, name=desc, normalized_name=norm, usage=usage,
            category_node_ids=sorted(nodes.get(pid, ())), in_vehicle_pds=in_pds,
            in_article_links=in_links, evidence_articles=arts, evidence_suppliers=sups,
            part_confidence=confidence, oem_count=len(codes), oem=codes))
    ordered = [dict(category=name, part_count=len(parts),
                    parts=sorted(parts, key=lambda p: ((p["name"] or ""), p["product_id"])))
               for name, parts in sorted(categories.items(), key=lambda kv: kv[0])]
    all_parts = [p for c in ordered for p in c["parts"]]
    unique_raw = {o["oem"] for p in all_parts for o in p["oem"]}
    unique_norm = {o["normalized"] for p in all_parts for o in p["oem"] if o["normalized"]}
    counts = dict(
        unique_part_types=len(all_parts), pds_types=sum(p["in_vehicle_pds"] for p in all_parts),
        linkage_types=sum(p["in_article_links"] for p in all_parts),
        linkage_only_types=sum(p["in_article_links"] and not p["in_vehicle_pds"] for p in all_parts),
        pds_only_types=sum(p["in_vehicle_pds"] and not p["in_article_links"] for p in all_parts),
        types_with_oem=sum(bool(p["oem"]) for p in all_parts),
        types_without_oem=sum(not p["oem"] for p in all_parts),
        unique_oem_raw=len(unique_raw), unique_oem_normalized=len(unique_norm),
        part_oem_pairs=sum(len(p["oem"]) for p in all_parts),
        categories=len(ordered), category_nodes=len(set().union(*nodes.values())) if nodes else 0,
        missing_names=sum(not p["name"] for p in all_parts),
        pds_rows=len(pds.rows), oem_rows=len(oem_rows),
        linkage_article_rows=link_rows)
    counts["type_oem_coverage_percent"] = (round(100 * counts["types_with_oem"] / len(all_parts), 2)
                                           if all_parts else None)
    timings["group_ms"] = _ms(t)
    timings["sql_ms"] = round(timings["parts_sql_ms"] + timings["oem_sql_ms"] + timings["names_sql_ms"], 3)
    timings["build_ms"] = _ms(total)
    return dict(identity=ident, algorithm=algorithm, oem_manufacturer_id=maker,
                linkage=knowledge.describe_linkage(src["linkage_type"]),
                counts=counts, categories=ordered, timings=timings)


def envelope(catalogue: dict, *, offset: int = 0, limit: int = 200, include_parts: bool = True) -> dict:
    """Serialise one page of the catalogue (flattened part order) and time it."""
    t = time.perf_counter()
    flat = [(c["category"], p) for c in catalogue["categories"] for p in c["parts"]]
    page = flat[offset:offset + limit] if include_parts else []
    grouped = []
    for category, part in page:
        if not grouped or grouped[-1]["category"] != category:
            grouped.append(dict(category=category, parts=[]))
        grouped[-1]["parts"].append(part)
    truncated = include_parts and offset + limit < len(flat)
    body = dict(
        format="Category -> Part -> Product ID -> OEM",
        identity=catalogue["identity"], algorithm=catalogue["algorithm"],
        oem_manufacturer_id=catalogue["oem_manufacturer_id"], linkage=catalogue["linkage"],
        counts=catalogue["counts"], categories=grouped,
        page=dict(offset=offset, limit=limit, returned_parts=len(page), total_parts=len(flat),
                  truncated=truncated, next_offset=offset + limit if truncated else None),
        provenance=dict(
            source="TecDoc 1Q2018 (td1q2018) via read-only research engine",
            oem_basis="TecAlliance article -> OE cross-reference (article_oe) filtered to the vehicle maker",
            fitment_verified=False, factory_epc=False, vin_fitment=False,
            article_numbers_exported=False, suppliers_exported=False, ean_exported=False,
            note="A missing OEM is an observed absence of a cross-reference, not proof that no OE part exists."),
        timings=dict(catalogue["timings"]))
    full_json = json.dumps(catalogue["categories"], ensure_ascii=False, separators=(",", ":"))
    body["timings"]["json_full_ms"] = _ms(t)
    body["timings"]["full_catalogue_bytes"] = len(full_json.encode("utf-8"))
    return body
