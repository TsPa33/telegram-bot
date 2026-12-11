"""Database Explorer: structure, indexes, sizes, samples and column search.

Row numbers from information_schema are optimiser ESTIMATES and are always
labelled ``rows_estimate``. Exact counts are produced only by COUNT(*) under
the plan gate (small tables, or an indexed equality predicate).
"""
from __future__ import annotations

import re

from . import knowledge
from .db import NORMAL_TIMEOUT_MS, DEEP_TIMEOUT_MS, Session
from .sql_guard import CATALOGUE_TABLES, GuardError, quote_identifier
from .sqlengine import checked, jsonable

EXACT_COUNT_MAX_ROWS = 1_000_000
EXACT_COUNT_DEEP_MAX_ROWS = 6_000_000

PURPOSE_HINTS = {
    "oem": ["oenbr", "oe", "replacenbr", "newnbr", "utilityno"],
    "vehicle": ["passangercarid", "commercialvehicleid", "commertialvehicleid", "linkageid", "modelid"],
    "engine": ["engineid", "enginecode"],
    "axle": ["axleid"],
    "manufacturer": ["manufacturerid", "manufacturer"],
    "supplier": ["supplierid", "supplier"],
    "article": ["datasupplierarticlenumber", "articlenumber"],
    "part_type": ["productid", "prd"],
    "category": ["nodeid", "assemblygroupdescription", "searchtreeid", "parentid"],
    "name": ["description", "displayvalue", "normalizeddescription"],
    "year": ["constructioninterval"],
    "image": ["picturename", "documentname"],
    "ean": ["ean"],
    "attribute": ["attributetype", "attributegroup", "displaytitle", "displayvalue"],
}


def _table(name: str) -> str:
    name = (name or "").lower()
    if name not in CATALOGUE_TABLES:
        raise GuardError("forbidden_table", f"Table {name} is not in the research allowlist")
    return name


def list_tables(session: Session, domain: str | None = None, name_like: str | None = None) -> dict:
    rows = session.query(
        "SELECT TABLE_NAME, ENGINE, TABLE_ROWS, DATA_LENGTH, INDEX_LENGTH, TABLE_COLLATION, UPDATE_TIME "
        "FROM information_schema.TABLES WHERE TABLE_SCHEMA='td1q2018' ORDER BY TABLE_NAME").rows
    items = []
    for r in rows:
        name = r["TABLE_NAME"]
        if name.lower() not in CATALOGUE_TABLES:
            continue
        d = knowledge.TABLE_DOMAIN.get(name, "other")
        if domain and d != domain:
            continue
        if name_like and name_like.lower() not in name.lower():
            continue
        items.append(dict(table=name, domain=d, engine=r["ENGINE"], rows_estimate=int(r["TABLE_ROWS"] or 0),
                          data_mb=round((r["DATA_LENGTH"] or 0) / 1048576, 1),
                          index_mb=round((r["INDEX_LENGTH"] or 0) / 1048576, 1),
                          collation=r["TABLE_COLLATION"], used_by_current_carpot=name in knowledge.USED_BY_CARPOT))
    return dict(tables=items, count=len(items), rows_are_estimates=True,
                note="rows_estimate = information_schema.TABLES.TABLE_ROWS (InnoDB optimiser estimate, not an exact count)")


def database_overview(session: Session) -> dict:
    data = list_tables(session)
    by_domain = {}
    for t in data["tables"]:
        d = by_domain.setdefault(t["domain"], dict(tables=0, rows_estimate=0, data_mb=0.0, index_mb=0.0,
                                                    used=0, unused=[]))
        d["tables"] += 1
        d["rows_estimate"] += t["rows_estimate"]
        d["data_mb"] = round(d["data_mb"] + t["data_mb"], 1)
        d["index_mb"] = round(d["index_mb"] + t["index_mb"], 1)
        if t["used_by_current_carpot"]:
            d["used"] += 1
        else:
            d["unused"].append(t["table"])
    version = session.query("SELECT VERSION() AS v, @@character_set_database AS cs, "
                            "@@collation_database AS co").rows[0]
    unused = [t for t in data["tables"] if not t["used_by_current_carpot"]]
    return dict(database="td1q2018", mysql_version=version["v"], charset=version["cs"], collation=version["co"],
                table_count=data["count"],
                total_rows_estimate=sum(t["rows_estimate"] for t in data["tables"]),
                total_data_mb=round(sum(t["data_mb"] for t in data["tables"]), 1),
                total_index_mb=round(sum(t["index_mb"] for t in data["tables"]), 1),
                domains=by_domain,
                linkage_types=knowledge.LINKAGE_TYPES,
                unused_by_current_carpot=[dict(table=t["table"], domain=t["domain"], rows_estimate=t["rows_estimate"])
                                          for t in sorted(unused, key=lambda x: -x["rows_estimate"])],
                rows_are_estimates=True,
                caveats=["TecDoc 1Q2018 snapshot: data is static as of 2018",
                         "article_li has no linkageId index: vehicle-side lookups are not feasible on the working DB",
                         "OEM links are TecAlliance cross-references, not factory EPC or VIN fitment"])


def describe_table(session: Session, table: str) -> dict:
    table = _table(table)
    cols = session.query(
        "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_KEY, COLUMN_DEFAULT, CHARACTER_SET_NAME, "
        "COLLATION_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='td1q2018' AND TABLE_NAME=%s "
        "ORDER BY ORDINAL_POSITION", (table,)).rows
    meta = session.query("SELECT ENGINE, TABLE_ROWS, DATA_LENGTH, INDEX_LENGTH, AVG_ROW_LENGTH "
                         "FROM information_schema.TABLES WHERE TABLE_SCHEMA='td1q2018' AND TABLE_NAME=%s",
                         (table,)).rows
    idx = list_indexes(session, table)["indexes"]
    relations = [dict(child=c, parent=p, status=s, index=i) for c, p, s, i in knowledge.RELATIONS
                 if re.search(r"(?<![a-z_])" + table + r"(?![a-z_])", c + " " + p)
                 or (c.startswith("*_pds") and table.endswith("_pds"))]
    m = meta[0] if meta else {}
    return dict(table=table, domain=knowledge.TABLE_DOMAIN.get(table, "other"),
                used_by_current_carpot=table in knowledge.USED_BY_CARPOT,
                engine=m.get("ENGINE"), rows_estimate=int(m.get("TABLE_ROWS") or 0),
                data_mb=round((m.get("DATA_LENGTH") or 0) / 1048576, 1),
                index_mb=round((m.get("INDEX_LENGTH") or 0) / 1048576, 1),
                columns=[dict(name=c["COLUMN_NAME"], type=c["COLUMN_TYPE"], nullable=c["IS_NULLABLE"] == "YES",
                              key=c["COLUMN_KEY"] or None, collation=c["COLLATION_NAME"]) for c in cols],
                indexes=idx, relations=relations, rows_are_estimates=True)


def list_indexes(session: Session, table: str) -> dict:
    table = _table(table)
    rows = session.query(
        "SELECT INDEX_NAME, NON_UNIQUE, SEQ_IN_INDEX, COLUMN_NAME, CARDINALITY, SUB_PART, INDEX_TYPE "
        "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA='td1q2018' AND TABLE_NAME=%s "
        "ORDER BY INDEX_NAME, SEQ_IN_INDEX", (table,)).rows
    indexes = {}
    for r in rows:
        i = indexes.setdefault(r["INDEX_NAME"], dict(name=r["INDEX_NAME"], unique=not r["NON_UNIQUE"],
                                                     type=r["INDEX_TYPE"], columns=[], cardinality_estimate=[]))
        i["columns"].append(r["COLUMN_NAME"])
        i["cardinality_estimate"].append(r["CARDINALITY"])
    return dict(table=table, indexes=list(indexes.values()),
                note="cardinality values are optimiser statistics (estimates)")


def table_statistics(session: Session, table: str, exact: bool = False, where_column: str | None = None,
                     where_value=None, mode: str = "normal") -> dict:
    table = _table(table)
    meta = session.query("SELECT TABLE_ROWS, DATA_LENGTH, INDEX_LENGTH, AVG_ROW_LENGTH FROM information_schema.TABLES "
                         "WHERE TABLE_SCHEMA='td1q2018' AND TABLE_NAME=%s", (table,)).rows[0]
    estimate = int(meta["TABLE_ROWS"] or 0)
    out = dict(table=table, rows_estimate=estimate, rows_estimate_source="information_schema.TABLES.TABLE_ROWS",
               data_mb=round((meta["DATA_LENGTH"] or 0) / 1048576, 1),
               index_mb=round((meta["INDEX_LENGTH"] or 0) / 1048576, 1),
               avg_row_bytes=meta["AVG_ROW_LENGTH"], exact_count=None)
    if not exact:
        return out
    if where_column:
        quote_identifier(where_column)
        sql = f"SELECT COUNT(*) AS n FROM `{table}` WHERE `{where_column}` = :v"
        guard, gated = checked(session, sql, {"v": where_value}, mode=mode)
        res = session.query(guard.sql, timeout_ms=DEEP_TIMEOUT_MS if mode == "deep" else NORMAL_TIMEOUT_MS)
        out.update(exact_count=int(res.rows[0]["n"]), exact_scope=f"{where_column} = {where_value!r}",
                   exact_ms=res.total_ms, plan_cost=gated["total_block_cost"])
        return out
    limit = EXACT_COUNT_DEEP_MAX_ROWS if mode == "deep" else EXACT_COUNT_MAX_ROWS
    if estimate > limit:
        out["exact_count_status"] = (f"refused: estimated {estimate:,} rows exceeds the {mode} exact-count limit "
                                     f"{limit:,}; use where_column on an indexed column or the analytical replica")
        return out
    res = session.query(f"SELECT COUNT(*) AS n FROM `{table}`",
                        timeout_ms=DEEP_TIMEOUT_MS if mode == "deep" else NORMAL_TIMEOUT_MS)
    out.update(exact_count=int(res.rows[0]["n"]), exact_scope="whole table", exact_ms=res.total_ms)
    return out


def sample_table(session: Session, table: str, limit: int = 20, columns: list | None = None,
                 where_column: str | None = None, where_value=None) -> dict:
    table = _table(table)
    limit = max(1, min(int(limit), 100))
    cols = "*"
    if columns:
        cols = ",".join(quote_identifier(c) for c in columns[:40])
    sql = f"SELECT {cols} FROM `{table}`"
    params = None
    if where_column:
        quote_identifier(where_column)
        sql += f" WHERE `{where_column}` = :v"
        params = {"v": where_value}
    sql += f" LIMIT {limit}"
    guard, gated = checked(session, sql, params, mode="normal")
    res = session.query(guard.sql, max_rows=limit, timeout_ms=NORMAL_TIMEOUT_MS, select_limit=limit + 1)
    return dict(table=table, rows=[{k: jsonable(v) for k, v in r.items()} for r in res.rows],
                row_count=len(res.rows), sampling="first rows in storage/index order (not random)",
                filter=f"{where_column} = {where_value!r}" if where_column else None, sql=guard.sql,
                sql_ms=res.total_ms)


def find_columns(session: Session, query: str, purpose: str | None = None) -> dict:
    query = (query or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9_ ]{0,64}", query):
        raise GuardError("bad_query", "query must be letters, digits, underscore or space")
    patterns = [query] if query else []
    if purpose:
        if purpose not in PURPOSE_HINTS:
            raise GuardError("bad_purpose", "purpose must be one of " + ", ".join(sorted(PURPOSE_HINTS)))
        patterns += PURPOSE_HINTS[purpose]
    if not patterns:
        raise GuardError("bad_query", "Provide query or purpose")
    rows = session.query("SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, COLUMN_KEY FROM information_schema.COLUMNS "
                         "WHERE TABLE_SCHEMA='td1q2018' ORDER BY TABLE_NAME, ORDINAL_POSITION").rows
    indexed = {(r["TABLE_NAME"], r["COLUMN_NAME"]) for r in session.query(
        "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.STATISTICS WHERE TABLE_SCHEMA='td1q2018' "
        "AND SEQ_IN_INDEX=1").rows}
    hits = []
    for r in rows:
        col = r["COLUMN_NAME"].lower()
        if any(p in col for p in patterns):
            hits.append(dict(table=r["TABLE_NAME"], column=r["COLUMN_NAME"], type=r["COLUMN_TYPE"],
                             leading_index=(r["TABLE_NAME"], r["COLUMN_NAME"]) in indexed,
                             domain=knowledge.TABLE_DOMAIN.get(r["TABLE_NAME"], "other"),
                             used_by_current_carpot=r["TABLE_NAME"] in knowledge.USED_BY_CARPOT))
    return dict(patterns=patterns, matches=hits, count=len(hits),
                note="leading_index=true means an equality lookup on this column can use an index")
