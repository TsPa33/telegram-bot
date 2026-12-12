"""Authentication, compatibility and routing tests for the Research MCP 2.0."""
import pytest

pytest.importorskip("sqlglot")  # full coverage runs in carpot-oracle-research-mcp-2.yml
pytest.importorskip("jwt")  # full coverage runs in carpot-oracle-research-mcp-2.yml

import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from research_mcp import server

# tools/list of the live carpot-catalogue-mcp 0.1.1 (captured 2026-12-11 from the
# connected claude.ai connector): the 2.0 server must expose them unchanged.
LIVE_LEGACY = {
    "search_manufacturers": ({"kind": {"enum": ["passenger", "commercial"], "type": "string"},
                              "limit": {"maximum": 50, "minimum": 1, "type": "integer"},
                              "name": {"maxLength": 64, "minLength": 1, "type": "string"}}, ["name", "kind"]),
    "search_models": ({"after": {"maximum": 2147483647, "minimum": 0, "type": "integer"},
                       "kind": {"enum": ["passenger", "commercial"], "type": "string"},
                       "limit": {"maximum": 50, "minimum": 1, "type": "integer"},
                       "manufacturer_id": {"maximum": 2147483647, "minimum": 1, "type": "integer"}},
                      ["manufacturer_id", "kind"]),
    "search_modifications": ({"after": {"maximum": 2147483647, "minimum": 0, "type": "integer"},
                              "kind": {"enum": ["passenger", "commercial"], "type": "string"},
                              "limit": {"maximum": 50, "minimum": 1, "type": "integer"},
                              "model_id": {"maximum": 2147483647, "minimum": 1, "type": "integer"}}, ["model_id", "kind"]),
    "vehicle_attributes": ({"car_id": {"maximum": 2147483647, "minimum": 1, "type": "integer"},
                            "kind": {"enum": ["passenger", "commercial"], "type": "string"},
                            "limit": {"maximum": 50, "minimum": 1, "type": "integer"}}, ["car_id", "kind"]),
    "vehicle_prd": ({"car_id": {"maximum": 2147483647, "minimum": 1, "type": "integer"},
                     "limit": {"maximum": 50, "minimum": 1, "type": "integer"}}, ["car_id"]),
    "vehicle_audit": ({"car_id": {"maximum": 2147483647, "minimum": 1, "type": "integer"},
                       "kind": {"enum": ["passenger", "commercial"], "type": "string"}}, ["car_id", "kind"]),
    "vehicle_articles": ({"car_id": {"maximum": 2147483647, "minimum": 1, "type": "integer"},
                          "kind": {"enum": ["passenger", "commercial"], "type": "string"},
                          "limit": {"maximum": 50, "minimum": 1, "type": "integer"},
                          "offset": {"maximum": 2147483647, "minimum": 0, "type": "integer"}}, ["car_id", "kind"]),
    "vehicle_oem": ({"car_id": {"maximum": 2147483647, "minimum": 1, "type": "integer"},
                     "kind": {"enum": ["passenger", "commercial"], "type": "string"},
                     "limit": {"maximum": 50, "minimum": 1, "type": "integer"},
                     "offset": {"maximum": 2147483647, "minimum": 0, "type": "integer"}}, ["car_id", "kind"]),
    "oem_by_article": ({"article_number": {"maxLength": 64, "minLength": 1, "type": "string"},
                        "limit": {"maximum": 50, "minimum": 1, "type": "integer"},
                        "manufacturer_id": {"maximum": 2147483647, "minimum": 1, "type": "integer"},
                        "supplier_id": {"maximum": 2147483647, "minimum": 1, "type": "integer"}},
                       ["supplier_id", "article_number", "manufacturer_id"]),
    "oem_by_number": ({"limit": {"maximum": 50, "minimum": 1, "type": "integer"},
                       "manufacturer_id": {"maximum": 2147483647, "minimum": 1, "type": "integer"},
                       "oem_number": {"maxLength": 64, "minLength": 1, "type": "string"}},
                      ["manufacturer_id", "oem_number"]),
    "source_graph": ({"car_id": {"maximum": 2147483647, "minimum": 1, "type": "integer"},
                      "kind": {"enum": ["passenger", "commercial"], "type": "string"},
                      "manufacturer_id": {"maximum": 2147483647, "minimum": 1, "type": "integer"},
                      "model_id": {"maximum": 2147483647, "minimum": 1, "type": "integer"}},
                     ["kind", "manufacturer_id", "model_id", "car_id"]),
}

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
DOMAIN = "carpot-oracle-research-mcp.example"


class StaticVerifier:
    def __call__(self, token):
        return jwt.decode(token, KEY.public_key(), algorithms=["RS256"], issuer=server.ISSUER,
                          audience=[server.AUDIENCE, server.resource()],
                          options={"require": ["exp", "iss", "aud", "sub"]})


def token(sub="user|1", azp=server.CLIENT_API_AUDIENCE, aud=server.AUDIENCE, scope="catalogue:read",
          permissions=("catalogue:read",), iss=server.ISSUER, exp=3600, key=KEY):
    claims = dict(sub=sub, azp=azp, aud=aud, scope=scope, iss=iss, exp=int(time.time()) + exp, iat=int(time.time()))
    if permissions is not None:
        claims["permissions"] = list(permissions)
    return jwt.encode(claims, key, algorithm="RS256")


@pytest.fixture
def mcp(monkeypatch):
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", DOMAIN)
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "catalogue-staging")
    monkeypatch.setenv("CATALOGUE_API_KEY", "catalogue-key")
    monkeypatch.setenv("ALLOWED_SUB", "user|1")
    monkeypatch.setenv("RESEARCH_ADAPTER_URL", "https://carpot-oracle.example.ts.net:10000")
    monkeypatch.setenv("RESEARCH_ADAPTER_KEY", "r" * 40)
    monkeypatch.setenv("ORACLE_HTTP_PROXY", "")
    monkeypatch.setattr(server, "VERIFIER", StaticVerifier())
    server.LIMITER.calls.clear()
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.host == "catalogue-api-catalogue-staging.up.railway.app":
            return httpx.Response(200, json={"items": [{"id": 120, "name": "VOLVO"}], "truncated": False})
        body = json.loads(request.content)
        if body["arguments"].get("sql") == "DROP":
            return httpx.Response(422, json={"error": "sql_rejected", "message": "Only SELECT", "code": "not_select"})
        return httpx.Response(200, json={"tool": request.url.path.rsplit("/", 1)[-1], "result": {"ok": True}})

    real = httpx.Client

    def client_factory(*a, **kw):
        kw.pop("proxy", None)
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)
    monkeypatch.setattr(server.httpx, "Client", client_factory)
    return TestClient(server.app), seen


def rpc(c, method, params=None, tok=None, rid=1):
    headers = {"Authorization": "Bearer " + tok} if tok else {}
    return c.post("/mcp", json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}, headers=headers)


def test_legacy_tools_unchanged(mcp):
    c, _ = mcp
    tools = {t["name"]: t for t in rpc(c, "tools/list", tok=token()).json()["result"]["tools"]}
    for name, (props, required) in LIVE_LEGACY.items():
        assert tools[name]["inputSchema"]["properties"] == props, name
        assert tools[name]["inputSchema"]["required"] == required, name
        assert tools[name]["inputSchema"]["additionalProperties"] is False
        assert tools[name]["description"].startswith("Read-only Catalogue lookup: " + name)
    assert len([n for n in tools if n in LIVE_LEGACY]) == 11
    assert "execute_readonly_sql" in tools and len(tools) > 40


def test_authentication(mcp):
    c, _ = mcp
    assert rpc(c, "tools/list").status_code == 401
    assert "resource_metadata" in rpc(c, "tools/list").headers["WWW-Authenticate"]
    assert rpc(c, "tools/list", tok="garbage").status_code == 401
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert rpc(c, "tools/list", tok=token(key=other)).status_code == 401
    assert rpc(c, "tools/list", tok=token(exp=-10)).status_code == 401
    assert rpc(c, "tools/list", tok=token(iss="https://evil/")).status_code == 401
    assert rpc(c, "tools/list", tok=token(aud="https://other-api")).status_code == 401
    assert rpc(c, "tools/list", tok=token(sub="user|2")).status_code == 403
    assert rpc(c, "tools/list", tok=token(azp="unknown-client")).status_code == 403
    assert rpc(c, "tools/list", tok=token(scope="openid")).status_code == 403
    assert rpc(c, "tools/list", tok=token(permissions=None)).status_code == 403
    assert rpc(c, "tools/list", tok=token(azp=server.CLIENT_RESOURCE_AUDIENCE, aud=server.resource())).status_code == 200
    assert c.get("/mcp", headers={"Authorization": "Bearer " + token()}).status_code == 405
    meta = c.get("/.well-known/oauth-protected-resource/mcp").json()
    assert meta["resource"] == "https://" + DOMAIN + "/mcp" and "catalogue:research" in meta["scopes_supported"]


def test_fail_closed_outside_staging(mcp, monkeypatch):
    c, _ = mcp
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "production")
    assert rpc(c, "tools/list", tok=token()).status_code == 503


def test_legacy_call_routes_to_catalogue_api(mcp):
    c, seen = mcp
    r = rpc(c, "tools/call", {"name": "search_manufacturers", "arguments": {"name": "VOLVO", "kind": "passenger"}},
            tok=token()).json()
    assert json.loads(r["result"]["content"][0]["text"])["items"][0]["id"] == 120
    assert seen[-1].url.path == "/api/v1/oracle/vehicles/manufacturers"
    assert seen[-1].headers["X-Catalogue-Key"] == "catalogue-key"
    bad = rpc(c, "tools/call", {"name": "vehicle_audit", "arguments": {"car_id": 0, "kind": "passenger"}}, tok=token()).json()
    assert bad["error"]["code"] == -32602
    extra = rpc(c, "tools/call", {"name": "vehicle_prd", "arguments": {"car_id": 1, "x": 1}}, tok=token()).json()
    assert extra["error"]["code"] == -32602


def test_research_requires_permission(mcp):
    c, seen = mcp
    args = {"name": "execute_readonly_sql", "arguments": {"sql": "SELECT 1 FROM prd"}}
    r = rpc(c, "tools/call", args, tok=token()).json()["result"]
    assert r["isError"] and "catalogue:research" in r["content"][0]["text"]
    assert not seen
    full = token(scope="catalogue:read catalogue:research", permissions=("catalogue:read", "catalogue:research"))
    scope_only = token(scope="catalogue:read catalogue:research", permissions=("catalogue:read",))
    assert rpc(c, "tools/call", args, tok=scope_only).json()["result"]["isError"]
    ok = rpc(c, "tools/call", args, tok=full).json()["result"]
    body = json.loads(ok["content"][0]["text"])
    assert body["tool"] == "execute_readonly_sql" and "mcp_roundtrip_ms" in body
    req = seen[-1]
    assert req.headers["X-Research-Key"] == "r" * 40
    assert req.headers["X-Research-Caller"] != "user|1"
    rej = rpc(c, "tools/call", {"name": "execute_readonly_sql", "arguments": {"sql": "DROP"}}, tok=full).json()["result"]
    assert rej["isError"] and "sql_rejected" in rej["content"][0]["text"]
    assert rpc(c, "tools/call", {"name": "nope", "arguments": {}}, tok=full).json()["error"]["code"] == -32602


def test_research_proxy_restricted(mcp, monkeypatch):
    c, _ = mcp
    monkeypatch.setenv("ORACLE_HTTP_PROXY", "http://evil-proxy:3128")
    full = token(scope="catalogue:read catalogue:research", permissions=("catalogue:read", "catalogue:research"))
    r = rpc(c, "tools/call", {"name": "normalize_oem", "arguments": {"values": ["1"]}}, tok=full).json()["result"]
    assert r["isError"] and "not configured" in r["content"][0]["text"]


def test_body_limits(mcp):
    c, _ = mcp
    big = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": "vehicle_prd", "arguments": {"car_id": 1}}, "pad": "x" * 17000}
    r = c.post("/mcp", json=big, headers={"Authorization": "Bearer " + token()})
    assert r.status_code == 413
    huge = dict(big, pad="x" * 70000)
    assert c.post("/mcp", json=huge, headers={"Authorization": "Bearer " + token()}).status_code == 413


def test_concurrent_calls_do_not_serialise(mcp, monkeypatch):
    """Found in live acceptance: blocking upstream calls ran on the event loop, so N
    parallel MCP calls took N x 310 ms. They must now overlap (adapter still bounds load)."""
    import asyncio
    monkeypatch.setattr(server, "research_call",
                        lambda name, args, subject: (time.sleep(0.3), dict(content=[], isError=False))[1])
    tok = token(scope="catalogue:read catalogue:research", permissions=("catalogue:read", "catalogue:research"))
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "research_limits", "arguments": {}}}

    async def run():
        transport = httpx.ASGITransport(app=server.app)
        async with httpx.AsyncClient(transport=transport, base_url="https://" + DOMAIN) as client:
            started = time.perf_counter()
            replies = await asyncio.gather(*[client.post("/mcp", json=body, headers={"Authorization": "Bearer " + tok})
                                             for _ in range(4)])
            return time.perf_counter() - started, replies
    elapsed, replies = asyncio.run(run())
    assert all(r.status_code == 200 and not r.json()["result"]["isError"] for r in replies)
    assert elapsed < 0.9, f"4 x 0.3 s calls took {elapsed:.2f} s: requests are serialised"
