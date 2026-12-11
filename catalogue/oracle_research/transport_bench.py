"""Transport benchmark: local SQL build vs research adapter HTTP vs legacy adapter.

    python -m oracle_research.transport_bench --sample sample.json --repeats 10 --out DIR

* local: catalogue.build + envelope in-process (SQL + Python + JSON)
* research_http: POST /research/v1/tools/vehicle_parts_catalogue to an EPHEMERAL
  loopback server (127.0.0.1, started in this process, stopped at the end)
* legacy_adapter_http: GET /api/v1/oracle/vehicles/{id}/audit on the running
  legacy adapter (127.0.0.1:8081) — only if ORACLE_ADAPTER_KEY is present.
Cars are interleaved; caches are not flushed. Read-only throughout.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import secrets
import threading
import time
import urllib.request

from . import catalogue
from .db import read_only_session
from .sqlengine import stats

PORT = 18082


def _post(url, key, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-Research-Key": key,
                                          "X-Research-Caller": "transport-bench"})
    t = time.perf_counter()
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    return (time.perf_counter() - t) * 1000, data


def _get(url, key):
    req = urllib.request.Request(url, headers={"X-Oracle-Adapter-Key": key})
    t = time.perf_counter()
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    return (time.perf_counter() - t) * 1000, data


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", required=True)
    ap.add_argument("--repeats", type=int, default=10)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=False)
    with open(a.sample, encoding="utf-8") as fh:
        objects = json.load(fh)["selected"]
    legacy_key = os.environ.pop("ORACLE_ADAPTER_KEY", "")
    key = secrets.token_hex(24)
    os.environ["ORACLE_RESEARCH_KEY"] = key
    import uvicorn
    from . import limits, service, tools
    limits.REQUESTS_PER_MINUTE = 10_000
    tools.LIMITER = limits.Limiter()
    server = uvicorn.Server(uvicorn.Config(service.app, host="127.0.0.1", port=PORT, log_level="warning",
                                           access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    rows = []
    try:
        with read_only_session() as session:
            for r in range(a.repeats):
                for o in objects:
                    t = time.perf_counter()
                    cat = catalogue.build(session, o["kind"], o["id"])
                    env = catalogue.envelope(cat, limit=10 ** 6)
                    text = json.dumps(env, ensure_ascii=False)
                    local_ms = (time.perf_counter() - t) * 1000
                    http_ms, data = _post(f"http://127.0.0.1:{PORT}/research/v1/tools/vehicle_parts_catalogue", key,
                                          {"arguments": {"kind": o["kind"], "id": o["id"], "limit": 300}})
                    body = json.loads(data)
                    row = dict(repeat=r + 1, id=o["id"], manufacturer=o["manufacturer"], local_ms=round(local_ms, 3),
                               local_sql_ms=cat["timings"]["sql_ms"], local_bytes=len(text.encode()),
                               research_http_ms=round(http_ms, 3), research_adapter_ms=body["adapter_ms"],
                               research_http_bytes=len(data),
                               research_transport_overhead_ms=round(http_ms - body["adapter_ms"], 3))
                    if legacy_key and o["kind"] in ("passenger", "commercial"):
                        lms, ldata = _get(f"http://127.0.0.1:8081/api/v1/oracle/vehicles/{o['id']}/audit?kind={o['kind']}",
                                          legacy_key)
                        row.update(legacy_audit_http_ms=round(lms, 3), legacy_audit_bytes=len(ldata))
                    rows.append(row)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    keys = [k for k in rows[0] if k.endswith("_ms")]
    summary = dict(repeats=a.repeats, objects=len(objects), cycles=len(rows),
                   overall={k: stats(x[k] for x in rows if k in x) for k in keys},
                   per_object={o["id"]: {k: stats(x[k] for x in rows if x["id"] == o["id"] and k in x) for k in keys}
                               for o in objects},
                   mcp_roundtrip="unavailable: research MCP not deployed / no OAuth token with catalogue:research in "
                                 "this session",
                   notes=["research_http uses limit=300 parts per page (MCP page size); local builds the full catalogue",
                          "legacy_audit returns counts per category (no OEM list), so it is a reference, not equivalent"])
    with open(os.path.join(a.out, "transport_summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=1)
    with open(os.path.join(a.out, "transport_runs.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        allk = []
        for r in rows:
            allk += [k for k in r if k not in allk]
        w = csv.DictWriter(fh, fieldnames=allk)
        w.writeheader()
        w.writerows(rows)
    print(json.dumps(summary["overall"], indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
