"""CarPot Oracle Research MCP 2.0 (Streamable HTTP, JSON responses).

Compatibility: the 11 legacy tools, their schemas, the Auth0 issuer/audience,
the client (azp) -> audience mapping, ALLOWED_SUB, the ``catalogue:read`` scope
+ permission check, the 16 kB body limit for legacy calls, the 20 s upstream
timeout, the 200 000-character output cap and the error texts are ported 1:1
from the live carpot-catalogue-mcp 0.1.1 (Bun).

New: research tools (oracle_research.manifest) require the additional OAuth
permission ``catalogue:research`` in both ``scope`` and ``permissions``; they
are forwarded to the loopback research adapter on the Oracle host through the
existing private relay (Tailscale HTTP proxy), never to MySQL directly.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import threading
import time
from collections import defaultdict, deque
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from oracle_research.manifest import RESEARCH_PERMISSION, TOOLS as RESEARCH_TOOLS, mcp_tools  # noqa: E402

VERSION = "2.0.0"
ISSUER = "https://dev-s0r50f266n8esy55.us.auth0.com/"
AUDIENCE = "https://carpot-catalogue-api"
CLIENT_API_AUDIENCE = "syrts00AvYIfv5oWAvBTLufjLCeFh6cw"
CLIENT_RESOURCE_AUDIENCE = "9ky8Dbzp7KcUxYyBrYMfnqvrMi2mXGEF"
READ_SCOPE = "catalogue:read"
CATALOGUE_API = "https://catalogue-api-catalogue-staging.up.railway.app"
ALLOWED_PROXY = "http://carpot-oracle-relay.railway.internal:1055"
LEGACY_BODY_LIMIT = 16000
RESEARCH_BODY_LIMIT = 64000
LEGACY_OUTPUT_LIMIT = 200000
RESEARCH_OUTPUT_LIMIT = 1_000_000
CALLS_PER_MINUTE = 120

logger = logging.getLogger("carpot.research_mcp")

LEGACY = {
    "search_manufacturers": ("/api/v1/oracle/vehicles/manufacturers", {"name": "string", "kind": "kind", "limit": "limit"}, ["name", "kind"]),
    "search_models": ("/api/v1/oracle/vehicles/models", {"manufacturer_id": "id", "kind": "kind", "after": "cursor", "limit": "limit"}, ["manufacturer_id", "kind"]),
    "search_modifications": ("/api/v1/oracle/vehicles/modifications", {"model_id": "id", "kind": "kind", "after": "cursor", "limit": "limit"}, ["model_id", "kind"]),
    "vehicle_attributes": ("/api/v1/oracle/vehicles/attributes", {"car_id": "id", "kind": "kind", "limit": "limit"}, ["car_id", "kind"]),
    "vehicle_prd": ("/api/v1/oracle/vehicles/{car_id}/prd", {"car_id": "id", "limit": "limit"}, ["car_id"]),
    "oem_by_article": ("/api/v1/oracle/oem/by-article", {"supplier_id": "id", "article_number": "string", "manufacturer_id": "id", "limit": "limit"}, ["supplier_id", "article_number", "manufacturer_id"]),
    "oem_by_number": ("/api/v1/oracle/oem/by-number", {"manufacturer_id": "id", "oem_number": "string", "limit": "limit"}, ["manufacturer_id", "oem_number"]),
    "vehicle_audit": ("/api/v1/oracle/vehicles/{car_id}/audit", {"car_id": "id", "kind": "kind"}, ["car_id", "kind"]),
    "vehicle_articles": ("/api/v1/oracle/vehicles/{car_id}/articles", {"car_id": "id", "kind": "kind", "offset": "cursor", "limit": "limit"}, ["car_id", "kind"]),
    "vehicle_oem": ("/api/v1/oracle/vehicles/{car_id}/oem", {"car_id": "id", "kind": "kind", "offset": "cursor", "limit": "limit"}, ["car_id", "kind"]),
    "source_graph": ("/api/v1/vehicles/source-graph", {"kind": "kind", "manufacturer_id": "id", "model_id": "id", "car_id": "id"}, ["kind", "manufacturer_id", "model_id", "car_id"]),
}


def legacy_schema(k):
    if k == "kind":
        return {"type": "string", "enum": ["passenger", "commercial"]}
    if k == "string":
        return {"type": "string", "minLength": 1, "maxLength": 64}
    return {"type": "integer", "minimum": 0 if k == "cursor" else 1, "maximum": 50 if k == "limit" else 2147483647}


def legacy_tools():
    return [dict(name=name,
                 description="Read-only Catalogue lookup: " + name + ". Truncated results are not totals; source "
                             "associations are not VIN-verified fitment.",
                 inputSchema=dict(type="object", properties={n: legacy_schema(k) for n, k in fields.items()},
                                  required=required, additionalProperties=False),
                 annotations=dict(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
            for name, (_, fields, required) in LEGACY.items()]


def env(name, default=""):
    return os.environ.get(name, default)


def resource():
    return "https://" + env("RAILWAY_PUBLIC_DOMAIN") + "/mcp"


def client_audience_allowed(payload, resource_audience):
    azp = payload.get("azp")
    expected = AUDIENCE if azp == CLIENT_API_AUDIENCE else resource_audience if azp == CLIENT_RESOURCE_AUDIENCE else None
    aud = payload.get("aud")
    return expected is not None and (aud == expected if isinstance(aud, str) else isinstance(aud, list) and expected in aud)


class Verifier:
    def __init__(self, jwks_url=ISSUER + ".well-known/jwks.json"):
        self.client = jwt.PyJWKClient(jwks_url, cache_keys=True, lifespan=600)

    def __call__(self, token):
        key = self.client.get_signing_key_from_jwt(token).key
        return jwt.decode(token, key, algorithms=["RS256"], issuer=ISSUER, audience=[AUDIENCE, resource()],
                          options={"require": ["exp", "iss", "aud", "sub"]})


VERIFIER = None


def verifier():
    global VERIFIER
    if VERIFIER is None:
        VERIFIER = Verifier()
    return VERIFIER


class RateLimiter:
    def __init__(self):
        self.lock = threading.Lock()
        self.calls = defaultdict(deque)

    def allow(self, key):
        now = time.monotonic()
        with self.lock:
            q = self.calls[key]
            while q and q[0] < now - 60:
                q.popleft()
            if len(q) >= CALLS_PER_MINUTE:
                return False
            q.append(now)
            return True


LIMITER = RateLimiter()


def jsonr(value, status=200, headers=None):
    return JSONResponse(value, status_code=status, headers={"Cache-Control": "no-store", **(headers or {})})


def unauthorized():
    return jsonr({"error": "unauthorized"}, 401, {
        "WWW-Authenticate": 'Bearer resource_metadata="https://' + env("RAILWAY_PUBLIC_DOMAIN") +
                            '/.well-known/oauth-protected-resource/mcp", scope="catalogue:read catalogue:research"'})


def configured():
    return bool(env("CATALOGUE_API_KEY") and env("ALLOWED_SUB") and env("RAILWAY_ENVIRONMENT_NAME") == "catalogue-staging")


def research_configured():
    url = urlsplit(env("RESEARCH_ADAPTER_URL"))
    proxy = env("ORACLE_HTTP_PROXY")
    return (url.scheme == "https" and url.hostname and not url.username and not url.query
            and len(env("RESEARCH_ADAPTER_KEY")) >= 32 and (proxy in ("", ALLOWED_PROXY)))


async def health(request):
    return jsonr({"status": "ok", "version": VERSION,
                  "configured": bool(env("CATALOGUE_API_KEY") and env("RAILWAY_PUBLIC_DOMAIN") and env("ALLOWED_SUB")),
                  "research_configured": bool(research_configured())})


async def metadata(request):
    return jsonr({"resource": resource(), "authorization_servers": [ISSUER],
                  "scopes_supported": [READ_SCOPE, RESEARCH_PERMISSION], "bearer_methods_supported": ["header"]})


def authorize(request):
    token = request.headers.get("authorization") or ""
    if not token.startswith("Bearer "):
        return None, unauthorized()
    try:
        payload = verifier()(token[7:])
    except Exception:
        return None, unauthorized()
    scopes = str(payload.get("scope") or "").split(" ")
    perms = payload.get("permissions")
    checks = dict(subject=payload.get("sub") == env("ALLOWED_SUB"),
                  client=client_audience_allowed(payload, resource()),
                  scope=READ_SCOPE in scopes,
                  permission=isinstance(perms, list) and READ_SCOPE in perms,
                  permission_claim_present=isinstance(perms, list),
                  research=RESEARCH_PERMISSION in scopes and isinstance(perms, list) and RESEARCH_PERMISSION in perms)
    aud = payload.get("aud")
    print(json.dumps({"event": "mcp_authz", **checks, "azp": payload.get("azp"),
                      "aud": aud if isinstance(aud, (str, list)) else None}), flush=True)
    if not (checks["subject"] and checks["client"] and checks["scope"] and checks["permission"]):
        return None, jsonr({"error": "forbidden"}, 403)
    return dict(payload=payload, research=checks["research"]), None


def legacy_call(name, args):
    path, fields, required = LEGACY[name]
    if (not isinstance(args, dict) or any(k not in args for k in required)
            or any(k not in fields for k in args)):
        return None, (-32602, "Invalid arguments")
    query = {}
    for k, v in args.items():
        s = legacy_schema(fields[k])
        if s["type"] == "string":
            bad = not isinstance(v, str) or len(v) < 1 or len(v) > 64 or ("enum" in s and v not in s["enum"])
        else:
            bad = not isinstance(v, int) or isinstance(v, bool) or v < s["minimum"] or v > s["maximum"]
        if bad:
            return None, (-32602, "Invalid argument")
        if "{" + k + "}" in path:
            path = path.replace("{" + k + "}", str(v))
        else:
            query[k] = str(v)
    try:
        with httpx.Client(follow_redirects=False, trust_env=False, timeout=20.0) as client:
            r = client.get(CATALOGUE_API + path + "?" + urlencode(query),
                           headers={"X-Catalogue-Key": env("CATALOGUE_API_KEY")})
        if r.status_code < 200 or r.status_code >= 300:
            return dict(isError=True, content=[dict(type="text", text="Catalogue HTTP " + str(r.status_code))]), None
        text = r.text
        if len(text) > LEGACY_OUTPUT_LIMIT:
            return dict(isError=True, content=[dict(type="text", text="Response exceeds safe output limit")]), None
        return dict(content=[dict(type="text", text=json.dumps(json.loads(text), ensure_ascii=False,
                                                                 separators=(",", ":")))]), None
    except Exception:
        return dict(isError=True, content=[dict(type="text", text="Catalogue unavailable")]), None


def research_call(name, args, subject):
    if not research_configured():
        return dict(isError=True, content=[dict(type="text", text="Research engine not configured")])
    started = time.perf_counter()
    caller = hashlib.sha256(("carpot-mcp:" + (subject or "")).encode()).hexdigest()[:32]
    proxy = env("ORACLE_HTTP_PROXY") or None
    try:
        with httpx.Client(follow_redirects=False, trust_env=False, proxy=proxy,
                          timeout=httpx.Timeout(45.0, connect=8.0)) as client:
            with client.stream("POST", env("RESEARCH_ADAPTER_URL").rstrip("/") + "/research/v1/tools/" + name,
                               json={"arguments": args},
                               headers={"X-Research-Key": env("RESEARCH_ADAPTER_KEY"), "X-Research-Caller": caller,
                                        "Accept": "application/json"}) as r:
                chunks, size = [], 0
                for chunk in r.iter_bytes():
                    size += len(chunk)
                    if size > RESEARCH_OUTPUT_LIMIT:
                        return dict(isError=True, content=[dict(type="text", text=
                                    "Research response exceeds the MCP output limit; use pagination or export_catalogue")])
                    chunks.append(chunk)
                status = r.status_code
        body = json.loads(b"".join(chunks) or b"{}")
    except Exception as error:
        logger.warning(json.dumps({"event": "research_upstream_error", "tool": name, "kind": type(error).__name__}))
        return dict(isError=True, content=[dict(type="text", text="Research engine unavailable")])
    mcp_ms = round((time.perf_counter() - started) * 1000, 3)
    if status != 200:
        text = json.dumps(dict(error=body.get("error"), message=body.get("message"), code=body.get("code"),
                               http_status=status), ensure_ascii=False)
        return dict(isError=True, content=[dict(type="text", text=text)])
    body["mcp_roundtrip_ms"] = mcp_ms
    return dict(content=[dict(type="text", text=json.dumps(body, ensure_ascii=False, separators=(",", ":")))])


async def mcp(request: Request):
    if not env("RAILWAY_PUBLIC_DOMAIN"):
        return jsonr({"error": "not configured"}, 503)
    if not configured():
        return jsonr({"error": "not configured"}, 503)
    # Blocking work (JWKS fetch, httpx upstream calls) runs in the threadpool so one slow
    # call does not serialise every other MCP request on the event loop.
    auth, failure = await run_in_threadpool(authorize, request)
    if failure:
        return failure
    if request.method != "POST":
        return Response(status_code=405, headers={"Allow": "POST"})
    raw = await request.body()
    if len(raw) > RESEARCH_BODY_LIMIT:
        return jsonr({"error": "too large"}, 413)
    try:
        msg = json.loads(raw)
    except Exception:
        return jsonr({"error": "bad request"}, 400)
    if not isinstance(msg, dict):
        return jsonr({"error": "bad request"}, 400)
    reply = lambda result: jsonr({"jsonrpc": "2.0", "id": msg.get("id"), "result": result})
    err = lambda code, message: jsonr({"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": code, "message": message}})
    if msg.get("jsonrpc") != "2.0":
        return err(-32600, "Invalid request")
    method = msg.get("method")
    if method == "initialize":
        return reply({"protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
                      "serverInfo": {"name": "carpot-oracle-research", "version": VERSION}})
    if method in ("notifications/initialized", "notifications/cancelled"):
        return Response(status_code=202)
    if method == "ping":
        return reply({})
    if method == "tools/list":
        return reply({"tools": legacy_tools() + mcp_tools()})
    if method != "tools/call":
        return err(-32601, "Method not found")
    params = msg.get("params") or {}
    name = params.get("name")
    args = params.get("arguments") or {}
    subject = auth["payload"].get("sub")
    if not LIMITER.allow(subject or "?"):
        return reply(dict(isError=True, content=[dict(type="text", text="Rate limit exceeded")]))
    if name in LEGACY:
        if len(raw) > LEGACY_BODY_LIMIT:
            return jsonr({"error": "too large"}, 413)
        result, error = await run_in_threadpool(legacy_call, name, args)
        return err(*error) if error else reply(result)
    if name in RESEARCH_TOOLS:
        if not auth["research"]:
            return reply(dict(isError=True, content=[dict(type="text", text=
                         "Forbidden: the research tools require the OAuth permission " + RESEARCH_PERMISSION)]))
        if not isinstance(args, dict):
            return err(-32602, "Invalid arguments")
        return reply(await run_in_threadpool(research_call, name, args, subject))
    return err(-32602, "Unknown tool")


routes = [Route("/health", health), Route("/.well-known/oauth-protected-resource/mcp", metadata),
          Route("/.well-known/oauth-protected-resource", metadata),
          Route("/mcp", mcp, methods=["GET", "POST", "DELETE", "PUT", "PATCH"])]


async def not_found(request, exc):
    return jsonr({"error": "not found"}, 404)

app = Starlette(routes=routes, exception_handlers={404: not_found})
