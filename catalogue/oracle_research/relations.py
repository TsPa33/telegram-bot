"""Relation Analyzer: source-defined vs potential links, product/OEM/vehicle traces.

Rules enforced in every answer:
  * a relation is ``source`` only if it is a documented key with a usable index;
    column-name similarity yields ``potential`` relations only;
  * equal numbers in different ID spaces (e.g. linkage type 7 vs commercial
    vehicle IDs) are reported as ``coincidence_not_evidence``;
  * TecAlliance OE cross-references are never presented as factory EPC/VIN fitment.
"""
from __future__ import annotations

from collections import defaultdict

from . import knowledge, oem
from .catalogue import identity as object_identity
from .db import QueryFailed, Session
from .sql_guard import CATALOGUE_TABLES, GuardError
from .sqlengine import jsonable, table_row_estimates

ID_COLUMNS = ("id", "passangercarid", "commercialvehicleid", "commertialvehicleid", "engineid", "axleid",
              "motorbikeid", "modelid", "manufacturerid", "productid", "nodeid", "supplierid", "linkageid",
              "drivercabid", "subtypeid", "parentid", "searchtreeid")


def _opt(fn, source):
    """Run an optional sub-query; a missing privilege is reported, never invented."""
    try:
        return fn()
    except QueryFailed as error:
        return dict(status="unavailable", source=source, reason=f"{error.code} (MySQL {error.mysql_errno})")


def find_relations(session: Session, table: str | None = None) -> dict:
    source = [dict(child=c, parent=p, status=s, index=i) for c, p, s, i in knowledge.RELATIONS
              if table is None or table in c or table in p or (c.startswith("*_") and table.endswith(c[2:].split(".")[0]))]
    cols = session.query("SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS "
                         "WHERE TABLE_SCHEMA='td1q2018'").rows
    by_col = defaultdict(list)
    for r in cols:
        if r["COLUMN_NAME"].lower() in ID_COLUMNS:
            by_col[r["COLUMN_NAME"].lower()].append(r["TABLE_NAME"])
    potential = []
    for col, tables in sorted(by_col.items()):
        if col == "id":
            continue
        scoped = [t for t in tables if table is None or t == table]
        for t in scoped:
            potential.append(dict(column=f"{t}.{col}", shares_column_name_with=sorted(set(tables) - {t})[:12],
                                  status="potential", note="same column name only; not a verified key"))
    return dict(table=table, source_relations=source, potential_relations=potential[:200],
                linkage_types=knowledge.LINKAGE_TYPES,
                rule="Numeric equality across different ID spaces is not evidence of compatibility")


def trace_product(session: Session, product_id: int, kind: str | None = None, object_id: int | None = None) -> dict:
    names = {}
    for t in ("prd", "passanger_car_prd", "commercial_vehicle_prd", "engine_prd", "axle_prd", "motorbike_prd"):
        names[t] = _opt(lambda t=t: [{k: jsonable(v) for k, v in r.items()} for r in session.query(
            f"SELECT description, normalizeddescription, assemblygroupdescription, usagedescription "
            f"FROM {t} WHERE id=%s", (product_id,), max_rows=5).rows], t)
    out = dict(product_id=product_id, names_by_table=names,
               present_in_kind_tables=[t for t, v in names.items() if isinstance(v, list) and v and t != "prd"],
               note="kind-specific prd tables are verified subsets of prd with identical descriptions")
    est = session.query("EXPLAIN SELECT 1 FROM article_links WHERE productid=%s", (product_id,), tuples=True).rows
    out["article_links_rows_estimate"] = int(est[0][9]) if est and est[0][9] is not None else None
    if kind and object_id:
        src = knowledge.SOURCES[kind]
        pds = session.query(f"SELECT nodeid, COUNT(*) AS supplier_rows FROM {src['pds']} FORCE INDEX (PRIMARY) "
                            f"WHERE {src['pds_key']}=%s AND productid=%s GROUP BY nodeid",
                            (object_id, product_id)).rows
        links = session.query("SELECT COUNT(DISTINCT supplierid, datasupplierarticlenumber) AS articles, "
                              "COUNT(DISTINCT supplierid) AS suppliers FROM article_links FORCE INDEX (linkageid) "
                              "WHERE linkageid=%s AND linkagetypeid=%s AND productid=%s",
                              (object_id, src["linkage_type"], product_id)).rows[0]
        ident = object_identity(session, kind, object_id)
        codes = session.query(
            "SELECT CAST(o.OENbr AS BINARY) AS oem, COUNT(DISTINCT l.supplierid, l.datasupplierarticlenumber) AS articles "
            "FROM article_links l FORCE INDEX (linkageid) JOIN article_oe o FORCE INDEX (supplierid) "
            "ON o.supplierid=l.supplierid AND o.datasupplierarticlenumber=l.datasupplierarticlenumber "
            "AND BINARY o.datasupplierarticlenumber=BINARY l.datasupplierarticlenumber AND o.manufacturerId=%s "
            "AND o.OENbr<>'' WHERE l.linkageid=%s AND l.linkagetypeid=%s AND l.productid=%s "
            "GROUP BY CAST(o.OENbr AS BINARY) ORDER BY 2 DESC LIMIT 500",
            (ident["manufacturer_id"], object_id, src["linkage_type"], product_id), tuples=True).rows
        out["vehicle_scope"] = dict(
            kind=kind, object_id=object_id, manufacturer_id=ident["manufacturer_id"],
            pds_nodes=[dict(node_id=r["nodeid"], supplier_rows=r["supplier_rows"]) for r in pds],
            linked_articles=links["articles"], linked_suppliers=links["suppliers"],
            oem=[dict(oem=jsonable(c), normalized=oem.normalize(jsonable(c)), evidence_articles=a) for c, a in codes],
            relation_status="source (PDS + linkage type %d)" % src["linkage_type"],
            fitment_verified=False)
    return out


def trace_oem(session: Session, oem_number: str, manufacturer_id: int | None = None, limit: int = 50) -> dict:
    limit = max(1, min(int(limit), 200))
    if not oem_number or len(oem_number) > 64:
        raise GuardError("bad_oem", "oem_number must be 1..64 characters")
    params = [oem_number]
    where = "OENbr=%s"
    if manufacturer_id:
        where += " AND manufacturerId=%s"
        params.append(manufacturer_id)
    rows = session.query(
        f"SELECT CAST(OENbr AS BINARY) AS oem, manufacturerId, supplierid, CAST(datasupplierarticlenumber AS BINARY) AS art "
        f"FROM article_oe FORCE INDEX (OENbr) WHERE {where} LIMIT {limit * 20}", tuple(params), tuples=True).rows
    spellings = sorted({jsonable(r[0]) for r in rows})
    makers = sorted({r[1] for r in rows})
    articles = sorted({(r[2], jsonable(r[3])) for r in rows})[:limit * 5]
    product_types = defaultdict(int)

    def read_types():
        for start in range(0, len(articles), 200):
            batch = articles[start:start + 200]
            res = session.query(
                "SELECT productId, COUNT(*) FROM article_prd FORCE INDEX (PRIMARY) WHERE (supplierid, datasupplierarticlenumber) "
                f"IN ({','.join(['(%s,%s)'] * len(batch))}) GROUP BY productId",
                tuple(v for k in batch for v in k), tuples=True).rows
            for pid, n in res:
                product_types[int(pid)] += int(n)
        return "checked"
    article_prd_status = _opt(read_types, "article_prd")
    names = {}
    if product_types:
        ids = sorted(product_types)[:500]
        for pid, desc, group in session.query(
                f"SELECT id, description, assemblygroupdescription FROM prd WHERE id IN ({','.join(['%s'] * len(ids))})",
                tuple(ids), tuples=True).rows:
            names[pid] = (desc, group)
    maker_names = {}
    if makers:
        for mid, desc in session.query(
                f"SELECT DISTINCT id, description FROM manufacturers WHERE id IN ({','.join(['%s'] * len(makers))})",
                tuple(makers), tuples=True).rows:
            maker_names[mid] = desc
    cross = session.query("SELECT COUNT(*) FROM (SELECT 1 FROM article_cross FORCE INDEX (OENbr) WHERE OENbr=%s "
                          "LIMIT 5000) x", (oem_number,), tuples=True).rows[0][0]
    types = [dict(product_id=p, name=names.get(p, (None, None))[0], category=names.get(p, (None, None))[1],
                  article_count=n) for p, n in sorted(product_types.items(), key=lambda kv: -kv[1])]
    return dict(oem_input=oem_number, normalized=oem.normalize(oem_number), raw_spellings_found=spellings,
                oe_manufacturers=[dict(id=m, name=maker_names.get(m)) for m in makers],
                linked_aftermarket_articles=len(articles), article_cross_rows=int(cross),
                product_types=types, product_types_source=article_prd_status,
                conflict=dict(multiple_product_types=len(types) > 1,
                              note="one OEM linked to several part types may be a kit/assembly, a data error or "
                                   "a genuinely shared OE part; nothing is merged or deleted"),
                lookup="exact OENbr match (index OENbr, collation-insensitive); other spellings with spaces or "
                       "dashes are separate index keys and are not found by this lookup",
                fitment_verified=False, articles_exported=False)


def trace_vehicle(session: Session, kind: str, object_id: int) -> dict:
    src = knowledge.SOURCES[kind]
    ident = object_identity(session, kind, object_id)
    attrs_table, attrs_key = src["attributes"]
    attrs = _opt(lambda: [dict(type=a, value=v) for a, v in session.query(
        f"SELECT attributetype, displayvalue FROM {attrs_table} WHERE {attrs_key}=%s LIMIT 200",
        (object_id,), tuples=True).rows], attrs_table)
    pds = _opt(lambda: dict(zip(("rows", "part_types", "nodes", "suppliers"), session.query(
        f"SELECT COUNT(*), COUNT(DISTINCT productid), COUNT(DISTINCT nodeid), COUNT(DISTINCT supplierid) "
        f"FROM {src['pds']} FORCE INDEX (PRIMARY) WHERE {src['pds_key']}=%s", (object_id,), tuples=True).rows[0])),
        src["pds"])
    per_type = session.query("SELECT linkagetypeid, COUNT(*), COUNT(DISTINCT productid) FROM article_links "
                             "FORCE INDEX (linkageid) WHERE linkageid=%s GROUP BY linkagetypeid",
                             (object_id,), tuples=True).rows
    linkage = []
    for t, n, p in per_type:
        info = knowledge.describe_linkage(int(t))
        linkage.append(dict(linkage_type=int(t), rows=int(n), part_types=int(p), target=info["target"],
                            interpretation=("this object" if int(t) == src["linkage_type"]
                                            else "coincidence_not_evidence: same number in a different ID space")))
    tree_table, tree_key = src["trees"]
    tree = _opt(lambda: dict(zip(("nodes", "distinct_ids"), session.query(
        f"SELECT COUNT(*), COUNT(DISTINCT id) FROM {tree_table} WHERE {tree_key}=%s", (object_id,), tuples=True).rows[0])),
        tree_table)
    components = []
    for comp in knowledge.COMPONENTS.get(kind, []):
        ids = _opt(lambda comp=comp: [r[0] for r in session.query(
            f"SELECT {comp['target_key']} FROM {comp['table']} WHERE {comp['key']}=%s LIMIT 50",
            (object_id,), tuples=True).rows], comp["table"])
        components.append(dict(kind=comp["kind"], table=comp["table"], ids=ids,
                               parts_source=("engine_pds / article_links type 14" if comp["kind"] == "engine" else
                                             "axle_pds / article_links type 19" if comp["kind"] == "axle" else
                                             "none: no PDS or linkage table for this component in td1q2018")))
    qsi = None
    if src["qsi"]:
        qt, qk = src["qsi"]
        qsi = _opt(lambda: session.query(f"SELECT COUNT(*) FROM {qt} WHERE {qk}=%s", (object_id,),
                                         tuples=True).rows[0][0], qt)
    return dict(identity=ident, attributes=attrs, pds=pds, article_links_by_type=linkage,
                category_tree=dict(table=tree_table, counts=tree), quick_start_rows=qsi, components=components,
                unavailable=["article_li: no linkageId index (vehicle-side lookup would scan ~222M rows)"],
                fitment_verified=False)


def compare_data_sources(session: Session, kind: str, object_id: int) -> dict:
    src = knowledge.SOURCES[kind]
    pds = {r[0] for r in session.query(f"SELECT DISTINCT productid FROM {src['pds']} FORCE INDEX (PRIMARY) "
                                       f"WHERE {src['pds_key']}=%s AND productid>0", (object_id,), tuples=True).rows}
    links = {r[0] for r in session.query("SELECT DISTINCT productid FROM article_links FORCE INDEX (linkageid) "
                                         "WHERE linkageid=%s AND linkagetypeid=%s AND productid>0",
                                         (object_id, src["linkage_type"]), tuples=True).rows}
    tree_table, tree_key = src["trees"]
    pds_nodes = {r[0] for r in session.query(f"SELECT DISTINCT nodeid FROM {src['pds']} FORCE INDEX (PRIMARY) "
                                             f"WHERE {src['pds_key']}=%s", (object_id,), tuples=True).rows}
    try:
        tree_nodes = {r[0] for r in session.query(f"SELECT DISTINCT id FROM {tree_table} WHERE {tree_key}=%s",
                                                  (object_id,), tuples=True).rows}
        nodes = dict(tree_nodes=len(tree_nodes), pds_nodes=len(pds_nodes),
                     pds_nodes_missing_in_tree=len(pds_nodes - tree_nodes),
                     tree_nodes_without_parts=len(tree_nodes - pds_nodes))
    except QueryFailed as error:
        nodes = dict(pds_nodes=len(pds_nodes), tree="unavailable: %s (MySQL %s)" % (error.code, error.mysql_errno))
    return dict(kind=kind, object_id=object_id,
                part_types=dict(pds=len(pds), article_links=len(links), both=len(pds & links),
                                pds_only=sorted(pds - links)[:200], links_only=sorted(links - pds)[:200],
                                jaccard=round(len(pds & links) / len(pds | links), 4) if pds | links else None),
                category_nodes=nodes,
                sources_not_queryable=["article_li (no linkageId index)"],
                interpretation="pds_only = part type assigned to the vehicle without a linked article; "
                               "links_only = article linkage without a PDS assignment")


def analyze_linkage_types(session: Session) -> dict:
    types = [r[0] for r in session.query("SELECT DISTINCT linkagetypeid FROM article_links", tuples=True).rows]
    out = []
    for t in types:
        est = session.query("EXPLAIN SELECT 1 FROM article_links WHERE linkagetypeid=%s", (t,), tuples=True).rows
        sample = [r[0] for r in session.query("SELECT linkageid FROM article_links FORCE INDEX (linkagetypeid) "
                                              "WHERE linkagetypeid=%s LIMIT 5", (t,), tuples=True).rows]
        info = knowledge.describe_linkage(int(t))
        out.append(dict(info, rows_estimate=int(est[0][9]) if est else None, sample_linkage_ids=sample))
    li = _opt(lambda: [r[0] for r in session.query("SELECT DISTINCT linkageTypeId FROM article_li",
                                                   tuples=True).rows], "article_li")
    totals = table_row_estimates(session)
    return dict(article_links_types=out, article_li_types=li,
                article_li=dict(rows_estimate=totals.get("article_li"),
                                usable=False, reason="no index on linkageId; only (supplierId, article) lookups"),
                rows_are_estimates=True, method="SELECT DISTINCT via loose index scan; counts from EXPLAIN")


def tables_known() -> list:
    return sorted(CATALOGUE_TABLES)
