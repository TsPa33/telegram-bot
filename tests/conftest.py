import os
import time
from dataclasses import dataclass
from uuid import uuid4

import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from bridge_types.coordinator import Policy

from bridge_server.auth import OAuth
from bridge_server.config import Agent, Settings
from bridge_server.main import create_app

KEY = "x" * 43
OTHER_KEY = "y" * 43
ORIGIN = "http://localhost:3000"
ISSUER = "https://test-issuer.example/"
HEADERS = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}


@dataclass
class Harness:
    client: TestClient
    dsn: str
    private_key: object

    def token(self, sub="reader", client="chatgpt", scopes="bridge:read", **overrides):
        claims = {"sub": sub, "azp": client, "scope": scopes, "iss": ISSUER, "aud": ORIGIN + "/mcp",
                  "exp": int(time.time()) + 120, "iat": int(time.time()) - 1, **overrides}
        return jwt.encode(claims, self.private_key, algorithm="RS256", headers={"kid": "synthetic"})

    def mcp(self, method, params=None, token=None, path="/mcp"):
        payload = {"jsonrpc": "2.0", "id": 1, "method": method}
        if params is not None:
            payload["params"] = params
        return self.client.post(path, json=payload,
                                headers={**HEADERS, "Authorization": "Bearer " + (token or self.token())})

    def tool(self, name, project="carpot", **arguments):
        response = self.mcp("tools/call", {"name": name, "arguments": {"project": project, **arguments}})
        assert response.status_code == 200, response.text
        data = response.json()["result"]
        assert not data.get("isError"), data
        return data["structuredContent"]


@pytest.fixture
def bridge(monkeypatch):
    host_dsn = os.getenv("BRIDGE_TEST_DATABASE_URL")
    if not host_dsn:
        pytest.skip("BRIDGE_TEST_DATABASE_URL must address a disposable PostgreSQL test server")
    name = "bridge_test_" + uuid4().hex
    dsn = make_conninfo(host_dsn, dbname=name)
    with psycopg.connect(host_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            settings = Settings(
                dsn, ORIGIN, ISSUER, {"carpot-win": Agent("carpot", KEY, frozenset({"app.py"})),
                                      "other-win": Agent("other", OTHER_KEY, frozenset())},
                {"reader": {"carpot": "reader"}, "another": {"other": "reader"},
                 "coord": {"carpot": "coordinator"}, "owner": {"carpot": "owner"}},
                frozenset({"chatgpt"}), frozenset({"manage"}), coordinator_clients=frozenset({"coord-app"}),
                workspaces={"carpot": {"smoke": Policy(
                    agent_id="carpot-win", branch="feature/coordinator-smoke",
                    operations={"read_file", "run_test", "write_file", "git_log", "production_deploy"},
                    files={"fixture.json", "report.md"}, manual_targets={"production_deploy": {"synthetic-release"}},
                )}},
            )
            private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            key = jwt.PyJWK.from_json(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()), algorithm="RS256")
            oauth = OAuth(settings)
            monkeypatch.setattr(oauth.keys, "get_signing_key_from_jwt", lambda token: key)
            with TestClient(create_app(settings, oauth), base_url=ORIGIN) as client:
                yield Harness(client, dsn, private)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
