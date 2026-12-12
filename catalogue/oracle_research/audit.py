"""Append-only JSONL audit of research calls (defence layer 11).

Records caller hash, tool, SQL text (no secrets: SQL never contains keys or
passwords), SQL sha256, status, rows and timings. Never records request
headers, tokens, DSNs or passwords.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time

_LOCK = threading.Lock()
MAX_SQL_LOGGED = 4000


def caller_id(raw: str | None) -> str:
    if not raw:
        return "anonymous"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def sql_digest(sql: str) -> str:
    return hashlib.sha256(sql.encode("utf-8")).hexdigest()


def record(event: dict, path: str | None = None):
    path = path or os.environ.get("ORACLE_RESEARCH_AUDIT_LOG", "")
    entry = dict(ts=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **event)
    if "sql" in entry and entry["sql"] is not None:
        entry["sql_sha256"] = sql_digest(entry["sql"])
        entry["sql"] = entry["sql"][:MAX_SQL_LOGGED]
    line = json.dumps(entry, ensure_ascii=False, default=str)
    if not path:
        return entry
    with _LOCK:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    return entry
