"""EXPLAIN FORMAT=JSON plan gate (defence layer 8).

The gate runs before any agent SQL. It never executes the query itself.
Rules (initial limits from the owner specification):
  * normal mode: estimated query_cost <= NORMAL_MAX_COST and no full table/index
    scan of a table with more than LARGE_TABLE_ROWS rows (estimate);
  * deep mode (30 s): query_cost <= DEEP_MAX_COST, full scans allowed only on
    tables up to DEEP_SCAN_TABLE_ROWS rows; deep queries run one at a time;
  * a full scan of a table above DEEP_SCAN_TABLE_ROWS is never allowed on the
    working database: it needs the analytical replica (not provisioned).
Estimates come from the optimiser and information_schema and are labelled so.
"""
from __future__ import annotations

import json

NORMAL_MAX_COST = 2_000_000
DEEP_MAX_COST = 60_000_000
LARGE_TABLE_ROWS = 1_000_000
DEEP_SCAN_TABLE_ROWS = 6_000_000
FULL_SCAN_TYPES = ("ALL", "index")


class PlanRejected(ValueError):
    def __init__(self, code, message, plan_summary=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.plan_summary = plan_summary


def _walk(node, tables, costs):
    if isinstance(node, dict):
        if "table_name" in node and ("access_type" in node or "rows_examined_per_scan" in node):
            tables.append(node)
        cost = node.get("cost_info", {}).get("query_cost") if isinstance(node.get("cost_info"), dict) else None
        if cost is not None and "select_id" in node:
            try:
                costs.append(float(cost))
            except (TypeError, ValueError):
                pass
        for value in node.values():
            _walk(value, tables, costs)
    elif isinstance(node, list):
        for value in node:
            _walk(value, tables, costs)


def summarize(plan_json: str | dict, table_rows: dict[str, int] | None = None) -> dict:
    plan = json.loads(plan_json) if isinstance(plan_json, str) else plan_json
    tables, costs = [], []
    _walk(plan, tables, costs)
    table_rows = table_rows or {}
    accesses = []
    for t in tables:
        name = str(t.get("table_name", ""))
        base = name.split("@")[0].strip("`").lower()
        accesses.append(dict(
            table=name, access_type=t.get("access_type"), key=t.get("key"),
            possible_keys=t.get("possible_keys"), used_key_parts=t.get("used_key_parts"),
            rows_examined_per_scan=t.get("rows_examined_per_scan"),
            rows_produced_per_join=t.get("rows_produced_per_join"),
            filtered=t.get("filtered"), using_index=t.get("using_index", False),
            materialized=bool(t.get("materialized_from_subquery")),
            table_rows_estimate=table_rows.get(base)))
    return dict(query_cost=max(costs) if costs else None, total_block_cost=sum(costs) if costs else None,
                tables=accesses, cost_is_estimate=True)


def gate(summary: dict, *, deep: bool, early_exit_limit: int | None = None) -> dict:
    if early_exit_limit:
        # Plain single-table read with LIMIT n: MySQL stops after n rows, the optimiser
        # cost (whole table) does not apply. Timeouts and row caps still apply.
        return dict(summary, gate="passed", mode="deep" if deep else "normal",
                    early_exit_limit=early_exit_limit,
                    note="bounded early-exit read (LIMIT without WHERE/ORDER/GROUP/JOIN)")
    cost = summary.get("total_block_cost") or 0.0
    problems = []
    for access in summary["tables"]:
        if access["access_type"] in FULL_SCAN_TYPES and not access["materialized"]:
            rows = access["table_rows_estimate"]
            if rows is None:
                rows = access.get("rows_examined_per_scan") or 0
            if rows > DEEP_SCAN_TABLE_ROWS:
                raise PlanRejected("large_table_scan",
                                   f"Full {access['access_type']} scan of {access['table']} (~{rows:,} rows) "
                                   "is not allowed on the working database; use an indexed predicate or "
                                   "the analytical replica", summary)
            if rows > LARGE_TABLE_ROWS and not deep:
                problems.append(f"full scan of {access['table']} (~{rows:,} rows) requires mode=deep")
    if cost > DEEP_MAX_COST:
        raise PlanRejected("cost_too_high",
                           f"Estimated cost {cost:,.0f} exceeds the deep limit {DEEP_MAX_COST:,}", summary)
    if cost > NORMAL_MAX_COST and not deep:
        problems.append(f"estimated cost {cost:,.0f} exceeds the normal limit {NORMAL_MAX_COST:,}; "
                        "retry with mode=deep")
    if problems:
        raise PlanRejected("requires_deep_mode", "; ".join(problems), summary)
    return dict(summary, gate="passed", mode="deep" if deep else "normal")
