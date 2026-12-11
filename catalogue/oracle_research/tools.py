"""Tool dispatcher: validated arguments -> read-only session -> JSON result."""
from __future__ import annotations

import time

from . import (catalogue, explorer, exports, limits, manifest, oem, performance, quality, relations, sqlengine,
               study)
from .db import QueryFailed, Session

LIMITER = limits.Limiter()


def _catalogue_page(session, kind, oid, args, algorithm="evidence_v2", oem_maker=None):
    cat = catalogue.build(session, kind, oid, algorithm=args.get("algorithm", algorithm),
                          oem_manufacturer_id=args.get("oem_manufacturer_id", oem_maker))
    return catalogue.envelope(cat, offset=args.get("offset", 0), limit=args.get("limit", 100),
                              include_parts=args.get("limit", 100) > 0)


def _components(session, kind, oid):
    from . import knowledge
    found = []
    for comp in knowledge.COMPONENTS.get(kind, []):
        if comp["kind"] not in ("engine", "axle"):
            continue
        try:
            ids = [r[0] for r in session.query(f"SELECT DISTINCT {comp['target_key']} FROM {comp['table']} "
                                               f"WHERE {comp['key']}=%s LIMIT 20", (oid,), tuples=True).rows]
        except QueryFailed as error:
            found.append((comp["kind"], dict(status="unavailable", source=comp["table"], reason=error.code)))
            continue
        found += [(comp["kind"], i) for i in ids]
    return found


def full_vehicle(session, args):
    kind, oid, limit = args["kind"], args["id"], args.get("limit", 50)
    vehicle = catalogue.build(session, kind, oid)
    out = dict(vehicle=catalogue.envelope(vehicle, limit=limit), components=[])
    for ckind, cid in _components(session, kind, oid):
        if isinstance(cid, dict):
            out["components"].append(dict(kind=ckind, **cid))
            continue
        try:
            # OEM numbers of components are filtered by the VEHICLE maker (OE brand of the car/truck).
            comp = catalogue.build(session, ckind, cid, oem_manufacturer_id=vehicle["identity"]["manufacturer_id"])
            out["components"].append(catalogue.envelope(comp, limit=min(limit, 30)))
        except Exception as error:  # privilege or missing object: reported, never fatal
            out["components"].append(dict(kind=ckind, id=cid, status="unavailable",
                                          reason=getattr(error, "code", type(error).__name__)))
    out["note"] = ("components come from source join tables (engines/axles of this model); their parts are "
                   "linked to the component, not individually to this vehicle")
    return out


def export(session, args):
    kind, oid = args["kind"], args["id"]
    cat = catalogue.build(session, kind, oid)
    payload = dict(catalogue=catalogue.envelope(cat, limit=10 ** 6))
    csv_text = exports.catalogue_csv(cat)
    if args.get("include_components") and kind in ("passenger", "commercial"):
        payload["components"] = []
        for ckind, cid in _components(session, kind, oid):
            if isinstance(cid, dict):
                payload["components"].append(dict(kind=ckind, **cid))
                continue
            try:
                comp = catalogue.build(session, ckind, cid, oem_manufacturer_id=cat["identity"]["manufacturer_id"])
                payload["components"].append(catalogue.envelope(comp, limit=10 ** 6))
            except Exception as error:
                payload["components"].append(dict(kind=ckind, id=cid, status="unavailable",
                                                  reason=getattr(error, "code", type(error).__name__)))
    return dict(export=exports.create(payload, csv_text), counts=cat["counts"], identity=cat["identity"])


def batch_audit(session, args):
    out = []
    for item in args["items"]:
        t = time.perf_counter()
        try:
            cat = catalogue.build(session, item["kind"], item["id"])
            out.append(dict(kind=item["kind"], id=item["id"], identity=cat["identity"], counts=cat["counts"],
                            sql_ms=cat["timings"]["sql_ms"], wall_ms=round((time.perf_counter() - t) * 1000, 3)))
        except catalogue.CatalogueError as error:
            out.append(dict(kind=item["kind"], id=item["id"], status="error", code=error.code, message=error.message))
    return dict(items=out, order="sequential")


def research_limits(session, args, caller):
    ro = session.query("SELECT @@transaction_read_only AS tx_read_only, CURRENT_USER() AS identity").rows[0]
    grants = [r[0] for r in session.query("SHOW GRANTS", tuples=True).rows]
    risky = [g for g in grants if any(w in g.upper() for w in (" ALL PRIVILEGES", "INSERT", "UPDATE", "DELETE", "DROP",
                                                                 "CREATE", "ALTER", "SUPER", " FILE", "PROCESS",
                                                                 "GRANT OPTION", "EXECUTE", "LOCK TABLES"))]
    return dict(identity=ro["identity"], transaction_read_only=int(ro["tx_read_only"]) == 1, grants=grants,
                write_capable_grants=risky, usage=LIMITER.usage(caller),
                limits=dict(normal_timeout_ms=5000, deep_timeout_ms=30000, max_rows_per_page=limits.MAX_ROWS_NORMAL,
                            max_response_bytes=limits.MAX_RESPONSE_BYTES, requests_per_minute=limits.REQUESTS_PER_MINUTE,
                            deep_per_minute=limits.DEEP_PER_MINUTE, db_seconds_per_hour=limits.DB_SECONDS_PER_HOUR,
                            heavy_queries="sequential", normal_concurrency=limits.NORMAL_CONCURRENCY))


HANDLERS = {
    "database_overview": lambda s, a: explorer.database_overview(s),
    "list_tables": lambda s, a: explorer.list_tables(s, a.get("domain"), a.get("name_like")),
    "describe_table": lambda s, a: explorer.describe_table(s, a["table"]),
    "list_indexes": lambda s, a: explorer.list_indexes(s, a["table"]),
    "table_statistics": lambda s, a: explorer.table_statistics(s, a["table"], a.get("exact", False),
                                                               a.get("where_column"), a.get("where_value"),
                                                               a.get("mode", "normal")),
    "sample_table": lambda s, a: explorer.sample_table(s, a["table"], a.get("limit", 20), a.get("columns"),
                                                       a.get("where_column"), a.get("where_value")),
    "find_columns": lambda s, a: explorer.find_columns(s, a.get("query", ""), a.get("purpose")),
    "execute_readonly_sql": lambda s, a: sqlengine.execute(s, a["sql"], a.get("params"), mode=a.get("mode", "normal"),
                                                           offset=a.get("offset", 0), page_size=a.get("page_size", 200)),
    "explain_sql": lambda s, a: sqlengine.explain(s, a["sql"], a.get("params"), mode=a.get("mode", "normal"),
                                                  analyze=a.get("analyze", False)),
    "benchmark_sql": lambda s, a: sqlengine.benchmark(s, a["sql"], a.get("params"), mode=a.get("mode", "normal"),
                                                      repeats=a.get("repeats", 5)),
    "compare_queries": lambda s, a: sqlengine.compare(s, a["queries"], mode=a.get("mode", "normal"),
                                                      repeats=a.get("repeats", 5)),
    "find_relations": lambda s, a: relations.find_relations(s, a.get("table")),
    "trace_product": lambda s, a: relations.trace_product(s, a["product_id"], a.get("kind"), a.get("object_id")),
    "trace_oem": lambda s, a: relations.trace_oem(s, a["oem_number"], a.get("manufacturer_id"), a.get("limit", 50)),
    "trace_vehicle": lambda s, a: relations.trace_vehicle(s, a["kind"], a["id"]),
    "compare_data_sources": lambda s, a: relations.compare_data_sources(s, a["kind"], a["id"]),
    "analyze_linkage_types": lambda s, a: relations.analyze_linkage_types(s),
    "analyze_duplicates": lambda s, a: quality.analyze_duplicates(s, a["kind"], a["id"]),
    "analyze_null_values": lambda s, a: quality.analyze_null_values(s, a["table"], a.get("columns"),
                                                                    a.get("where_column"), a.get("where_value")),
    "analyze_oem_conflicts": lambda s, a: quality.analyze_oem_conflicts(s, a["kind"], a["id"]),
    "catalogue_coverage": lambda s, a: quality.catalogue_coverage(s, a["kind"], a["id"]),
    "compare_vehicles": lambda s, a: quality.compare_vehicles(s, a["items"]),
    "analyze_orphan_records": lambda s, a: quality.analyze_orphan_records(s, a["kind"], a["id"]),
    "manufacturer_coverage": lambda s, a: quality.manufacturer_coverage(s, a["manufacturer_id"], a.get("kind", "passenger"),
                                                                        a.get("sample_size", 10), a.get("seed", "carpot-orm2")),
    "database_health": lambda s, a: performance.database_health(s),
    "server_metrics": lambda s, a: performance.server_metrics(),
    "index_efficiency": lambda s, a: performance.index_efficiency(s, a.get("table"), a.get("limit", 50)),
    "slow_query_analysis": lambda s, a: performance.slow_query_analysis(s, a.get("limit", 20)),
    "benchmark_catalogue": lambda s, a: performance.benchmark_catalogue(s, a["items"], a.get("repeats", 3),
                                                                        a.get("algorithm", "evidence_v2")),
    "vehicle_parts_catalogue": lambda s, a: _catalogue_page(s, a["kind"], a["id"], a),
    "engine_parts_catalogue": lambda s, a: _catalogue_page(s, "engine", a["id"], a),
    "axle_parts_catalogue": lambda s, a: _catalogue_page(s, "axle", a["id"], a),
    "full_vehicle_catalogue": full_vehicle,
    "normalize_oem": lambda s, a: oem.describe(a["values"]),
    "export_catalogue": export,
    "read_export": lambda s, a: exports.read(a["export_id"], a.get("part", "json"), a.get("offset", 0),
                                             a.get("length", exports.MAX_CHUNK)),
    "batch_vehicle_audit": batch_audit,
    "select_sample": lambda s, a: study.select_sample(s, {k: v for k, v in a.items()}),
}
NO_DB = {"normalize_oem", "server_metrics", "read_export"}

assert set(HANDLERS) | {"research_limits"} == set(manifest.TOOLS), "manifest and handlers diverged"


def run(name: str, arguments: dict, caller: str, session_factory) -> dict:
    """Validate, rate-limit, execute in one read-only session, return result + timings."""
    manifest.validate_arguments(name, arguments)
    spec = manifest.TOOLS[name]
    deep = arguments.get("mode") == "deep"
    heavy = spec["heavy"] or deep
    LIMITER.admit(caller, deep=deep)
    started = time.perf_counter()
    with LIMITER.slot(heavy=heavy):
        if name in NO_DB:
            result = HANDLERS[name](None, arguments)
        else:
            with session_factory() as session:
                if name == "research_limits":
                    result = research_limits(session, arguments, caller)
                else:
                    result = HANDLERS[name](session, arguments)
    elapsed = time.perf_counter() - started
    LIMITER.charge(caller, elapsed)
    return dict(tool=name, result=result, adapter_ms=round(elapsed * 1000, 3), heavy=heavy, read_only=True)
