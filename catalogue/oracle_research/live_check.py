"""Live acceptance check of every research tool on the real database (read-only).

    python -m oracle_research.live_check --out result.json [--tools a,b,...]

Runs each tool through tools.run (manifest validation -> limits -> guard -> plan
gate -> READ ONLY session) and records status, timing and a short summary.
The ``write_proof`` section bypasses the SQL guard ON PURPOSE and sends harmless
write statements directly to MySQL to prove that the database layer itself
refuses them (privileges + READ ONLY transaction):
  * INSERT into a table name that does not exist (cannot create data even if allowed),
  * UPDATE ... WHERE 1=0 (a no-op even if it were allowed),
  * CREATE TEMPORARY TABLE (session-scoped, vanishes on disconnect even if allowed).
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from . import tools
from .db import QueryFailed, read_only_session

CHECKS = [
    ("database_overview", {}),
    ("list_tables", {"domain": "article_linkage"}),
    ("describe_table", {"table": "article_oe"}),
    ("list_indexes", {"table": "article_links"}),
    ("table_statistics", {"table": "manufacturers", "exact": True}),
    ("table_statistics", {"table": "article_links", "exact": True}),
    ("table_statistics", {"table": "passanger_car_pds", "exact": True, "where_column": "passangercarid", "where_value": 19990}),
    ("sample_table", {"table": "prd", "limit": 5, "columns": ["id", "description", "assemblygroupdescription"]}),
    ("find_columns", {"query": "", "purpose": "oem"}),
    ("execute_readonly_sql", {"sql": "SELECT r.assemblygroupdescription AS category, COUNT(DISTINCT p.productid) AS part_types "
                                     "FROM passanger_car_pds p JOIN prd r ON r.id = p.productid "
                                     "WHERE p.passangercarid = :car GROUP BY r.assemblygroupdescription ORDER BY part_types DESC",
                              "params": {"car": 107555}, "page_size": 10}),
    ("execute_readonly_sql", {"sql": "WITH l AS (SELECT DISTINCT productid FROM article_links WHERE linkageid = :car AND "
                                     "linkagetypeid = 2) SELECT COUNT(*) AS link_types FROM l UNION ALL "
                                     "SELECT COUNT(DISTINCT productid) FROM passanger_car_pds WHERE passangercarid = :car",
                              "params": {"car": 19990}}),
    ("execute_readonly_sql", {"sql": "SELECT COUNT(*) FROM article_links"}),
    ("execute_readonly_sql", {"sql": "SELECT SLEEP(3)"}),
    ("execute_readonly_sql", {"sql": "SELECT * FROM mysql.user"}),
    ("explain_sql", {"sql": "SELECT l.productid, o.OENbr FROM article_links l JOIN article_oe o ON o.supplierid = l.supplierid "
                            "AND o.datasupplierarticlenumber = l.datasupplierarticlenumber AND o.manufacturerId = 120 "
                            "WHERE l.linkageid = 107555 AND l.linkagetypeid = 2", "analyze": True}),
    ("benchmark_sql", {"sql": "SELECT DISTINCT productid FROM passanger_car_pds WHERE passangercarid = 19990", "repeats": 5}),
    ("compare_queries", {"queries": [
        {"label": "distinct_pairs", "sql": "SELECT DISTINCT l.productid, CAST(o.OENbr AS BINARY) AS oem FROM article_links l "
                                           "FORCE INDEX (linkageid) JOIN article_oe o FORCE INDEX (supplierid) ON "
                                           "o.supplierid = l.supplierid AND o.datasupplierarticlenumber = l.datasupplierarticlenumber "
                                           "AND o.manufacturerId = 120 AND o.OENbr <> '' WHERE l.linkageid = 107555 AND l.linkagetypeid = 2"},
        {"label": "group_by_pairs", "sql": "SELECT l.productid, CAST(o.OENbr AS BINARY) AS oem FROM article_links l "
                                           "FORCE INDEX (linkageid) JOIN article_oe o FORCE INDEX (supplierid) ON "
                                           "o.supplierid = l.supplierid AND o.datasupplierarticlenumber = l.datasupplierarticlenumber "
                                           "AND o.manufacturerId = 120 AND o.OENbr <> '' WHERE l.linkageid = 107555 AND l.linkagetypeid = 2 "
                                           "GROUP BY l.productid, CAST(o.OENbr AS BINARY)"}], "repeats": 5}),
    ("find_relations", {"table": "article_links"}),
    ("trace_product", {"product_id": 402, "kind": "passenger", "object_id": 107555}),
    ("trace_oem", {"oem_number": "272440", "manufacturer_id": 120}),
    ("trace_vehicle", {"kind": "passenger", "id": 107555}),
    ("trace_vehicle", {"kind": "commercial", "id": 8387}),
    ("compare_data_sources", {"kind": "passenger", "id": 19990}),
    ("analyze_linkage_types", {}),
    ("analyze_duplicates", {"kind": "passenger", "id": 19990}),
    ("analyze_null_values", {"table": "prd"}),
    ("analyze_oem_conflicts", {"kind": "passenger", "id": 107555}),
    ("catalogue_coverage", {"kind": "passenger", "id": 107555}),
    ("compare_vehicles", {"items": [{"kind": "passenger", "id": 19990}, {"kind": "passenger", "id": 107555},
                                    {"kind": "passenger", "id": 126478}]}),
    ("analyze_orphan_records", {"kind": "passenger", "id": 107555}),
    ("manufacturer_coverage", {"manufacturer_id": 120, "kind": "passenger", "sample_size": 5}),
    ("database_health", {}),
    ("server_metrics", {}),
    ("index_efficiency", {"table": "article_links", "limit": 10}),
    ("slow_query_analysis", {"limit": 5}),
    ("benchmark_catalogue", {"items": [{"kind": "passenger", "id": 19990}, {"kind": "passenger", "id": 107555}],
                             "repeats": 3}),
    ("vehicle_parts_catalogue", {"kind": "passenger", "id": 107555, "limit": 5}),
    ("vehicle_parts_catalogue", {"kind": "commercial", "id": 8387, "limit": 3}),
    ("engine_parts_catalogue", {"id": 8260, "limit": 3}),
    ("axle_parts_catalogue", {"id": 4396, "limit": 3}),
    ("full_vehicle_catalogue", {"kind": "passenger", "id": 107555, "limit": 3}),
    ("normalize_oem", {"values": ["31 262 209", "31262209", "0031262209"]}),
    ("batch_vehicle_audit", {"items": [{"kind": "passenger", "id": 19990}, {"kind": "passenger", "id": 107555},
                                       {"kind": "passenger", "id": 126478}, {"kind": "commercial", "id": 8387}]}),
    ("select_sample", {"kind": "passenger", "manufacturers": ["VOLVO"], "periods": [[2010, 2018]], "per_cell": 2}),
    ("research_limits", {}),
]


def summarize(name, result):
    r = result["result"]
    if name == "execute_readonly_sql":
        return dict(rows=r["row_count"], first=r["rows"][:3], cost=r["plan"]["total_block_cost"], timings=r["timings"])
    if name in ("vehicle_parts_catalogue", "engine_parts_catalogue", "axle_parts_catalogue"):
        return dict(identity=r["identity"], counts=r["counts"], timings=r["timings"])
    if name == "batch_vehicle_audit":
        return [dict(id=i["id"], kind=i["kind"], counts=i.get("counts"), sql_ms=i.get("sql_ms")) for i in r["items"]]
    text = json.dumps(r, ensure_ascii=False, default=str)
    return json.loads(text) if len(text) < 6000 else dict(truncated_summary=text[:6000])


def write_proof():
    attempts = [
        ("insert_nonexistent_table", "INSERT INTO td1q2018.carpot_write_probe_nonexistent (id) VALUES (1)"),
        ("update_noop", "UPDATE td1q2018.prd SET description = description WHERE 1 = 0"),
        ("create_temporary_table", "CREATE TEMPORARY TABLE carpot_write_probe_tmp (id INT)"),
    ]
    out = []
    with read_only_session() as session:
        for label, sql in attempts:
            try:
                session.query(sql, tuples=True)
                out.append(dict(attempt=label, refused=False))
            except QueryFailed as error:
                out.append(dict(attempt=label, refused=True, code=error.code, mysql_errno=error.mysql_errno,
                                message=error.message[:160]))
        grants = [r[0] for r in session.query("SHOW GRANTS", tuples=True).rows]
        ro = session.scalar("SELECT @@transaction_read_only")
    return dict(attempts=out, all_refused=all(a["refused"] for a in out), transaction_read_only=int(ro) == 1,
                grants=grants)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--tools", default="")
    a = ap.parse_args(argv)
    wanted = {t for t in a.tools.split(",") if t}
    report = dict(started=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), checks=[])
    for name, args in CHECKS:
        if wanted and name not in wanted:
            continue
        t = time.perf_counter()
        try:
            res = tools.run(name, args, "live-check", read_only_session)
            entry = dict(tool=name, args=args, status="ok", adapter_ms=res["adapter_ms"], summary=summarize(name, res))
        except Exception as error:
            entry = dict(tool=name, args=args, status="refused_or_failed", error=type(error).__name__,
                         code=getattr(error, "code", None), message=str(getattr(error, "message", error))[:300])
        entry["wall_ms"] = round((time.perf_counter() - t) * 1000, 1)
        report["checks"].append(entry)
        print(f"{entry['status']:18} {entry['wall_ms']:>9} ms  {name} {entry.get('code') or ''}", flush=True)
    if not wanted or "write_proof" in wanted:
        report["write_proof"] = write_proof()
        print("write_proof all_refused=%s" % report["write_proof"]["all_refused"], flush=True)
    with open(a.out, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
