"""Performance Lab. Read-only observation: no cache flush, no global settings.

Metrics without a permitted source are returned as ``unavailable`` with the
reason, never estimated or invented.
"""
from __future__ import annotations

import json
import os
import shutil
import time

from . import catalogue
from .db import QueryFailed, Session
from .sqlengine import stats

STATUS_KEYS = ("Uptime", "Threads_connected", "Threads_running", "Max_used_connections", "Questions",
               "Slow_queries", "Innodb_buffer_pool_read_requests", "Innodb_buffer_pool_reads",
               "Innodb_buffer_pool_pages_total", "Innodb_buffer_pool_pages_free", "Innodb_row_lock_waits",
               "Created_tmp_disk_tables", "Created_tmp_tables", "Select_full_join", "Select_scan",
               "Sort_merge_passes", "Aborted_connects", "Connection_errors_max_connections")
VARIABLE_KEYS = ("version", "innodb_buffer_pool_size", "max_connections", "max_execution_time", "read_only",
                 "slow_query_log", "long_query_time", "performance_schema", "tmp_table_size", "max_heap_table_size")


def _try(fn, label):
    try:
        return fn()
    except QueryFailed as error:
        return dict(status="unavailable", source=label, reason=f"{error.code} (MySQL {error.mysql_errno})")


def database_health(session: Session) -> dict:
    def status():
        rows = session.query("SELECT VARIABLE_NAME, VARIABLE_VALUE FROM performance_schema.global_status "
                             f"WHERE VARIABLE_NAME IN ({','.join(['%s'] * len(STATUS_KEYS))})", STATUS_KEYS,
                             tuples=True).rows
        return {k: v for k, v in rows}

    variables = {}
    for key in VARIABLE_KEYS:
        try:
            variables[key] = session.scalar("SELECT @@global." + key)
        except QueryFailed as error:
            variables[key] = f"unavailable ({error.code})"
    st = _try(status, "performance_schema.global_status")
    derived = {}
    if isinstance(st, dict) and "status" not in st:
        try:
            req = float(st.get("Innodb_buffer_pool_read_requests") or 0)
            disk = float(st.get("Innodb_buffer_pool_reads") or 0)
            derived["buffer_pool_hit_ratio_percent"] = round(100 * (1 - disk / req), 3) if req else None
            total = float(st.get("Innodb_buffer_pool_pages_total") or 0)
            free = float(st.get("Innodb_buffer_pool_pages_free") or 0)
            derived["buffer_pool_used_percent"] = round(100 * (1 - free / total), 2) if total else None
        except ValueError:
            pass
    return dict(variables=variables, global_status=st, derived=derived,
                note="global counters are since server start (Uptime seconds); no settings were changed")


def server_metrics() -> dict:
    out = {}
    try:
        out["load_average"] = dict(zip(("1m", "5m", "15m"), os.getloadavg()))
    except (OSError, AttributeError):
        out["load_average"] = "unavailable: os.getloadavg not supported"
    out["cpu_count"] = os.cpu_count()
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            mem = {line.split(":")[0]: int(line.split()[1]) for line in fh if line.split(":")[0] in
                   ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree")}
        out["memory_mb"] = {k: round(v / 1024) for k, v in mem.items()}
    except OSError:
        out["memory_mb"] = "unavailable: /proc/meminfo not readable"
    try:
        usage = shutil.disk_usage("/")
        out["root_disk_gb"] = dict(total=round(usage.total / 1e9, 1), free=round(usage.free / 1e9, 1))
    except OSError:
        out["root_disk_gb"] = "unavailable"
    out["mysql_process"] = "unavailable: the research service does not have access to mysqld process accounting"
    out["mysql_datadir_disk"] = "unavailable: datadir is not readable by the research identity"
    out["collected_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return out


def index_efficiency(session: Session, table: str | None = None, limit: int = 50) -> dict:
    limit = max(1, min(int(limit), 200))

    def read():
        sql = ("SELECT OBJECT_NAME, INDEX_NAME, COUNT_READ, COUNT_FETCH, ROUND(SUM_TIMER_READ/1e9,3) AS read_ms "
               "FROM performance_schema.table_io_waits_summary_by_index_usage WHERE OBJECT_SCHEMA='td1q2018'")
        args = []
        if table:
            sql += " AND OBJECT_NAME=%s"
            args.append(table)
        sql += f" ORDER BY COUNT_READ DESC LIMIT {limit * 4}"
        rows = session.query(sql, tuple(args) or None, tuples=True).rows
        used = [dict(table=r[0], index=r[1] or "(full scan / no index)", reads=int(r[2]), fetches=int(r[3]),
                     read_ms=float(r[4] or 0)) for r in rows]
        return dict(top_by_reads=used[:limit],
                    never_read_since_start=[f"{u['table']}.{u['index']}" for u in used if u["reads"] == 0][:limit],
                    full_scans=[u for u in used if u["index"].startswith("(full")][:limit])
    return dict(table=table, index_usage=_try(read, "performance_schema.table_io_waits_summary_by_index_usage"),
                note="counters since server start; includes other clients' workloads")


def slow_query_analysis(session: Session, limit: int = 20) -> dict:
    limit = max(1, min(int(limit), 100))

    def read():
        rows = session.query(
            "SELECT DIGEST_TEXT, COUNT_STAR, ROUND(SUM_TIMER_WAIT/1e9,1) AS total_ms, ROUND(AVG_TIMER_WAIT/1e9,3) AS avg_ms, "
            "ROUND(MAX_TIMER_WAIT/1e9,3) AS max_ms, SUM_ROWS_EXAMINED, SUM_ROWS_SENT, SUM_NO_INDEX_USED, "
            "SUM_CREATED_TMP_DISK_TABLES, FIRST_SEEN, LAST_SEEN FROM performance_schema.events_statements_summary_by_digest "
            f"WHERE SCHEMA_NAME='td1q2018' ORDER BY SUM_TIMER_WAIT DESC LIMIT {limit}", tuples=True).rows
        return [dict(digest_text=(r[0] or "")[:600], calls=int(r[1]), total_ms=float(r[2]), avg_ms=float(r[3]),
                     max_ms=float(r[4]), rows_examined=int(r[5]), rows_sent=int(r[6]), no_index_used=int(r[7]),
                     tmp_disk_tables=int(r[8]), first_seen=str(r[9]), last_seen=str(r[10])) for r in rows]
    slow_log = None
    try:
        slow_log = session.scalar("SELECT @@global.slow_query_log")
    except QueryFailed:
        slow_log = "unavailable"
    return dict(top_statements=_try(read, "performance_schema.events_statements_summary_by_digest"),
                slow_query_log_enabled=slow_log,
                note="digest texts are normalised (literals replaced by ?); the slow query log file is not read")


def benchmark_catalogue(session: Session, items: list, repeats: int = 3, algorithm: str = "evidence_v2") -> dict:
    """Interleaved repeated catalogue builds (A,B,C,A,B,C,...). Cache not flushed."""
    if not 1 <= len(items) <= 5:
        raise ValueError("1..5 objects per call")
    repeats = max(1, min(int(repeats), 10))
    runs = {f"{i['kind']}:{i['id']}": [] for i in items}
    counts = {}
    for r in range(repeats):
        for it in items:
            key = f"{it['kind']}:{it['id']}"
            t = time.perf_counter()
            cat = catalogue.build(session, it["kind"], int(it["id"]), algorithm=algorithm)
            env = catalogue.envelope(cat, limit=0, include_parts=False)
            json.dumps(env, ensure_ascii=False)
            wall = round((time.perf_counter() - t) * 1000, 3)
            runs[key].append(dict(run=r + 1, wall_ms=wall, **cat["timings"],
                                  json_full_ms=env["timings"]["json_full_ms"],
                                  bytes=env["timings"]["full_catalogue_bytes"]))
            counts.setdefault(key, cat["counts"])
            if cat["counts"] != counts[key]:
                counts[key + ":unstable"] = cat["counts"]
    result = []
    for key, rs in runs.items():
        stages = {s: stats(x[s] for x in rs) for s in ("wall_ms", "sql_ms", "parts_sql_ms", "oem_sql_ms",
                                                         "names_sql_ms", "normalize_ms", "group_ms", "json_full_ms")}
        result.append(dict(object=key, counts=counts[key], stages=stages, runs=rs,
                           counts_stable=(key + ":unstable") not in counts))
    return dict(algorithm=algorithm, repeats=repeats, order="interleaved", results=result,
                scope="in-process on the research engine (SQL + Python); adapter/MCP transport measured separately",
                cache_policy="MySQL caches were not flushed")
