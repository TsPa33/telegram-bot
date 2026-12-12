"""CarPot Oracle Research adapter (FastAPI), loopback only, behind Tailscale serve.

POST /research/v1/tools/{name}   body: {"arguments": {...}}
  headers: X-Research-Key (shared secret with the research MCP),
           X-Research-Caller (opaque caller id from the MCP; hashed before use)
GET  /research/v1/manifest       tool list (same schemas as the MCP)
GET  /health                     process health only (no database query)
"""
from __future__ import annotations

import json
import logging
import os
import secrets

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import VERSION, audit, manifest, tools
from .catalogue import CatalogueError
from .db import DatabaseUnavailable, QueryFailed, read_only_session
from .exports import ExportError
from .limits import LimitExceeded
from .plan import PlanRejected
from .sql_guard import GuardError

logger = logging.getLogger("carpot.oracle_research")
app = FastAPI(title="CarPot Oracle Research Adapter", version=VERSION, docs_url=None, redoc_url=None,
              openapi_url=None)
MAX_BODY = 64 * 1024
MAX_RESPONSE = 1_500_000


def _authorize(key: str | None):
    expected = os.environ.get("ORACLE_RESEARCH_KEY", "")
    if len(expected) < 32 or not key or not secrets.compare_digest(key, expected):
        raise HTTPException(401, "Unauthorized")


@app.get("/health")
def health():
    return {"status": "ok", "service": "oracle-research-adapter", "version": VERSION, "database_checked": False}


@app.get("/research/v1/manifest")
def get_manifest(x_research_key: str | None = Header(default=None)):
    _authorize(x_research_key)
    return {"version": VERSION, "tools": manifest.mcp_tools()}


def _error(status, error, message, **extra):
    return JSONResponse({"error": error, "message": message, **extra}, status_code=status,
                        headers={"Cache-Control": "no-store"})


@app.post("/research/v1/tools/{name}")
async def call_tool(name: str, request: Request, x_research_key: str | None = Header(default=None),
                    x_research_caller: str | None = Header(default=None)):
    _authorize(x_research_key)
    caller = audit.caller_id(x_research_caller)
    raw = await request.body()
    if len(raw) > MAX_BODY:
        return _error(413, "too_large", "Request body too large")
    try:
        body = json.loads(raw or b"{}")
        arguments = body.get("arguments", {}) if isinstance(body, dict) else None
    except json.JSONDecodeError:
        return _error(400, "bad_json", "Invalid JSON")
    event = dict(caller=caller, tool=name, sql=(arguments or {}).get("sql") if isinstance(arguments, dict) else None)
    try:
        result = await run_in_threadpool(tools.run, name, arguments, caller, read_only_session)
    except manifest.ArgumentError as error:
        audit.record(dict(event, status="invalid_arguments"))
        return _error(422, "invalid_arguments", str(error))
    except GuardError as error:
        audit.record(dict(event, status="sql_rejected", code=error.code))
        return _error(422, "sql_rejected", error.message, code=error.code)
    except PlanRejected as error:
        audit.record(dict(event, status="plan_rejected", code=error.code))
        return _error(422, "plan_rejected", error.message, code=error.code)
    except LimitExceeded as error:
        audit.record(dict(event, status="limited", code=error.code))
        return _error(429, error.code, error.message)
    except QueryFailed as error:
        audit.record(dict(event, status="query_failed", code=error.code, mysql_errno=error.mysql_errno))
        return _error(422 if error.code != "timeout" else 504, error.code, error.message, mysql_errno=error.mysql_errno)
    except (CatalogueError, ExportError) as error:
        audit.record(dict(event, status="error", code=error.code))
        return _error(404 if error.code == "not_found" else 422, error.code, error.message)
    except DatabaseUnavailable as error:
        audit.record(dict(event, status="db_unavailable"))
        return _error(503, "database_unavailable", str(error))
    except Exception as error:  # never leak internals
        logger.exception("research_tool_failure tool=%s", name)
        audit.record(dict(event, status="internal_error", kind=type(error).__name__))
        return _error(500, "internal_error", "Research tool failed")
    text = json.dumps(result, ensure_ascii=False, default=str)
    if len(text.encode("utf-8")) > MAX_RESPONSE:
        audit.record(dict(event, status="response_too_large"))
        return _error(413, "response_too_large",
                      "Result exceeds the safe response size; use pagination, smaller limits or export_catalogue")
    res = result.get("result") if isinstance(result, dict) else None
    audit.record(dict(event, status="ok", adapter_ms=result.get("adapter_ms"),
                      rows=res.get("row_count") if isinstance(res, dict) else None))
    return JSONResponse(content=json.loads(text), headers={"Cache-Control": "no-store"})
