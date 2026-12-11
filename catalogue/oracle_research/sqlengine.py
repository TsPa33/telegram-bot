"""SQL Research Engine: guarded execution, EXPLAIN, benchmarking, comparison."""
from __future__ import annotations

import datetime
import decimal
import hashlib
import json
import statistics
import time

from . import plan as plan_gate
from .db import DEEP_TIMEOUT_MS, NORMAL_TIMEOUT_MS, Session
from .limits import MAX_RESPONSE_BYTES, MAX_ROWS_NORMAL
from .sql_guard import CATALOGUE_TABLES, GuardError, validate

MAX_TEXT_CELL = 2000
_TABLE_ROWS_CACHE: dict = {}
_TABLE_ROWS_AT = [0.0]


def jsonable(value):
    if isinstance(value, (bytes, bytearray)):
        try:
            return bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return "0x" + bytes(value).hex()
    if isinstance(value, decimal.Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (datetime.date, datetime.datetime, datetime.time, datetime.timedelta)):
        return str(value)
    if isinstance(value, str) and len(value) > MAX_TEXT_CELL:
        return value[:MAX_TEXT_CELL] + "…"
    return value


def table_row_estimates(session: Session) -> dict:
    """information_schema.TABLES.TABLE_ROWS — an optimiser ESTIMATE, cached 10 min."""
    if _TABLE_ROWS_CACHE and time.monotonic() - _TABLE_ROWS_AT[0] < 600:
        return _TABLE_ROWS_CACHE
    rows = session.query("SELECT TABLE_NAME, TABLE_ROWS FROM information_schema.TABLES "
                         "WHERE TABLE_SCHEMA='td1q2018'", tuples=True).rows
    _TABLE_ROWS_CACHE.clear()
    _TABLE_ROWS_CACHE.update({str(n).lower(): int(r or 0) for n, r in rows})
    _TABLE_ROWS_AT[0] = time.monotonic()
    return _TABLE_ROWS_CACHE


def checked(session: Session, sql: str, params=None, *, mode: str = "normal") -> tuple:
    """Guard + EXPLAIN gate. Returns (GuardResult, gated plan summary)."""
    if mode not in ("normal", "deep"):
        raise GuardError("bad_mode", "mode must be normal or deep")
    guard = validate(sql, params)
    explain = session.query("EXPLAIN FORMAT=JSON " + guard.sql, max_rows=5, tuples=True,
                            timeout_ms=NORMAL_TIMEOUT_MS)
    raw_plan = explain.rows[0][0]
    summary = plan_gate.summarize(raw_plan, table_row_estimates(session))
    gated = plan_gate.gate(summary, deep=(mode == "deep"), early_exit_limit=guard.early_exit_limit)
    gated["explain_ms"] = explain.total_ms
    return guard, gated


def _paged_sql(sql: str, offset: int, page_size: int) -> str:
    return f"SELECT * FROM ({sql}) AS research_page LIMIT {int(offset)}, {int(page_size)}"


def execute(session: Session, sql: str, params=None, *, mode="normal", offset=0, page_size=200) -> dict:
    page_size = max(1, min(int(page_size), MAX_ROWS_NORMAL))
    offset = max(0, int(offset))
    guard, gated = checked(session, sql, params, mode=mode)
    timeout = DEEP_TIMEOUT_MS if mode == "deep" else NORMAL_TIMEOUT_MS
    final = _paged_sql(guard.sql, offset, page_size + 1)
    started = time.perf_counter()
    result = session.query(final, max_rows=page_size, timeout_ms=timeout, select_limit=page_size + 1)
    process_start = time.perf_counter()
    rows = [{k: jsonable(v) for k, v in row.items()} for row in result.rows]
    truncated = result.truncated
    size = 0
    kept = []
    for row in rows:
        size += len(json.dumps(row, ensure_ascii=False, default=str).encode("utf-8")) + 1
        if size > MAX_RESPONSE_BYTES:
            truncated = True
            break
        kept.append(row)
    return dict(
        columns=result.columns, rows=kept, row_count=len(kept), truncated=truncated,
        next_offset=offset + len(kept) if truncated else None, offset=offset, page_size=page_size,
        mode=mode, tables=guard.tables, functions=guard.functions, executed_sql=final,
        plan=dict(query_cost=gated["query_cost"], total_block_cost=gated["total_block_cost"],
                  accesses=[dict(table=a["table"], access_type=a["access_type"], key=a["key"],
                                 rows_examined_per_scan=a["rows_examined_per_scan"])
                            for a in gated["tables"]], cost_is_estimate=True),
        timings=dict(explain_ms=gated["explain_ms"], sql_execute_ms=result.execute_ms,
                     fetch_ms=result.fetch_ms, process_ms=round((time.perf_counter() - process_start) * 1000, 3),
                     total_ms=round((time.perf_counter() - started) * 1000 + gated["explain_ms"], 3)),
        read_only=True)


def explain(session: Session, sql: str, params=None, *, mode="normal", analyze=False) -> dict:
    guard = validate(sql, params)
    raw = session.query("EXPLAIN FORMAT=JSON " + guard.sql, max_rows=5, tuples=True).rows[0][0]
    summary = plan_gate.summarize(raw, table_row_estimates(session))
    verdict = dict(gate="passed", mode=mode)
    try:
        plan_gate.gate(summary, deep=(mode == "deep"), early_exit_limit=guard.early_exit_limit)
    except plan_gate.PlanRejected as rejected:
        verdict = dict(gate="rejected", code=rejected.code, reason=rejected.message, mode=mode)
    out = dict(sql=guard.sql, tables=guard.tables, summary=summary, verdict=verdict,
               explain_json=json.loads(raw))
    if analyze:
        if verdict["gate"] != "passed":
            out["analyze"] = dict(status="skipped", reason="EXPLAIN ANALYZE executes the query; plan gate rejected it")
        else:
            timeout = DEEP_TIMEOUT_MS if mode == "deep" else NORMAL_TIMEOUT_MS
            res = session.query("EXPLAIN ANALYZE " + guard.sql, max_rows=5, tuples=True, timeout_ms=timeout)
            out["analyze"] = dict(status="executed", tree=res.rows[0][0] if res.rows else None,
                                  wall_ms=res.total_ms)
    return out


def _fingerprint(rows) -> str:
    canon = sorted(json.dumps([jsonable(v) for v in row], ensure_ascii=False, default=str) for row in rows)
    return hashlib.sha256("\n".join(canon).encode("utf-8")).hexdigest()


def stats(values) -> dict:
    values = [float(v) for v in values]
    if not values:
        return {}
    mean = statistics.fmean(values)
    sd = statistics.stdev(values) if len(values) > 1 else 0.0
    ordered = sorted(values)

    def pct(p):
        k = (len(ordered) - 1) * p
        lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
        return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)
    return dict(n=len(values), min=round(ordered[0], 3), max=round(ordered[-1], 3), mean=round(mean, 3),
                median=round(statistics.median(values), 3), stdev=round(sd, 3),
                cv_percent=round(100 * sd / mean, 2) if mean else None,
                p25=round(pct(0.25), 3), p75=round(pct(0.75), 3), p90=round(pct(0.9), 3))


def _run_full(session, sql, mode, max_rows):
    timeout = DEEP_TIMEOUT_MS if mode == "deep" else NORMAL_TIMEOUT_MS
    res = session.query(sql, max_rows=max_rows, timeout_ms=timeout, select_limit=max_rows + 1, tuples=True)
    return res


def benchmark(session: Session, sql: str, params=None, *, mode="normal", repeats=5, max_rows=MAX_ROWS_NORMAL) -> dict:
    repeats = max(1, min(int(repeats), 10))
    guard, gated = checked(session, sql, params, mode=mode)
    runs = []
    fingerprint = None
    for i in range(repeats):
        res = _run_full(session, guard.sql, mode, max_rows)
        fp = _fingerprint(res.rows)
        fingerprint = fingerprint or fp
        runs.append(dict(run=i + 1, sql_ms=res.execute_ms, fetch_ms=res.fetch_ms, total_ms=res.total_ms,
                         rows=len(res.rows), truncated=res.truncated, stable=(fp == fingerprint)))
    return dict(sql=guard.sql, repeats=repeats, mode=mode, plan_cost=gated["total_block_cost"],
                first_run_ms=runs[0]["total_ms"],
                stats_total_ms=stats(r["total_ms"] for r in runs),
                stats_warm_total_ms=stats(r["total_ms"] for r in runs[1:]) if repeats > 1 else None,
                stats_sql_ms=stats(r["sql_ms"] for r in runs), runs=runs,
                result_fingerprint=fingerprint, results_stable=all(r["stable"] for r in runs),
                cache_policy="MySQL caches were not flushed; first run may be cold, later runs warm")


def compare(session: Session, queries: list, *, mode="normal", repeats=5, max_rows=MAX_ROWS_NORMAL) -> dict:
    if not 2 <= len(queries) <= 4:
        raise GuardError("compare_size", "Provide 2 to 4 queries")
    repeats = max(1, min(int(repeats), 10))
    prepared = []
    for i, q in enumerate(queries):
        guard, gated = checked(session, q["sql"], q.get("params"), mode=mode)
        prepared.append(dict(label=q.get("label") or f"q{i + 1}", sql=guard.sql, cost=gated["total_block_cost"],
                             times=[], fingerprints=set(), rows=None, truncated=False))
    for _ in range(repeats):  # interleaved A,B,A,B to spread cache warm-up
        for p in prepared:
            res = _run_full(session, p["sql"], mode, max_rows)
            p["times"].append(res.total_ms)
            p["fingerprints"].add(_fingerprint(res.rows))
            p["rows"] = len(res.rows)
            p["truncated"] = p["truncated"] or res.truncated
    out = []
    for p in prepared:
        out.append(dict(label=p["label"], sql=p["sql"], plan_cost=p["cost"], rows=p["rows"],
                        truncated=p["truncated"], stats_ms=stats(p["times"]), times_ms=p["times"],
                        result_fingerprint=sorted(p["fingerprints"])[0] if len(p["fingerprints"]) == 1 else None,
                        stable=len(p["fingerprints"]) == 1))
    fastest = min(out, key=lambda o: o["stats_ms"]["median"])
    prints = {o["result_fingerprint"] for o in out}
    return dict(queries=out, fastest=fastest["label"],
                speedup_vs_slowest=round(max(o["stats_ms"]["median"] for o in out) / fastest["stats_ms"]["median"], 3)
                if fastest["stats_ms"]["median"] else None,
                identical_results=(len(prints) == 1 and None not in prints),
                result_comparison=("identical row multisets" if len(prints) == 1 and None not in prints
                                   else "results differ or are unstable/truncated: faster is not equivalent"),
                order="interleaved", repeats=repeats, mode=mode,
                cache_policy="MySQL caches were not flushed")


def allowed_tables():
    return sorted(CATALOGUE_TABLES)
