import hmac
import re
import time
from collections import OrderedDict
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
from urllib.parse import urlsplit
from uuid import UUID

import jwt
from psycopg import Error as DatabaseError
from psycopg_pool import PoolTimeout
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse

from bridge_types.coordinator import WORKER_PATHS
from bridge_types.wire import sign
from .config import ADMIN, COORDINATE, READ

ROLES = {"reader": {READ}, "coordinator": {READ, COORDINATE}, "owner": {READ, COORDINATE, ADMIN}}
SIGNATURE = re.compile(r"([a-z][a-z0-9-]{0,47}):([0-9a-f]{64})")

AGENT_PATHS = {"/v1/agent/register", "/v1/agent/heartbeat", "/v1/agent/events"} | WORKER_PATHS
PUBLIC_PATHS = {"/healthz", "/readyz", "/.well-known/oauth-protected-resource",
                "/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource/mcp/coordinator"}


@dataclass(frozen=True)
class Principal:
    actor: str
    projects: dict[str, str]
    scopes: frozenset[str]
    agent_id: str | None = None
    project: str | None = None

    def allows(self, project, scope):
        return scope in self.scopes and scope in ROLES.get(self.projects.get(project), set())


principal = ContextVar[Principal]("bridge_principal")


class OAuth:
    def __init__(self, settings):
        self.settings = settings
        self.keys = jwt.PyJWKClient(settings.issuer + ".well-known/jwks.json", timeout=4)

    def verify(self, token, resource):
        key = self.keys.get_signing_key_from_jwt(token).key
        return jwt.decode(
            token, key, algorithms=["RS256"], audience=resource, issuer=self.settings.issuer,
            options={"require": ["exp", "iat", "iss", "sub", "aud"]},
        )


def error(status, message, headers=None):
    return JSONResponse({"error": message}, status_code=status, headers=headers)


class Gateway:
    """Transport boundary shared by REST and MCP."""

    def __init__(self, app, *, settings, db, oauth):
        self.app, self.settings, self.db, self.oauth = app, settings, db, oauth
        self.host = urlsplit(settings.public_url).netloc.lower()
        self.attempts = OrderedDict()

    def preauth_limit(self, addr):
        minute = int(time.monotonic()) // 60
        saved_minute, count = self.attempts.pop(addr, (minute, 0))
        count = count + 1 if saved_minute == minute else 1
        self.attempts[addr] = minute, count
        if len(self.attempts) > 4096:
            self.attempts.popitem(last=False)
        return count <= max(1200, self.settings.rate_limit * 4)

    async def authenticate(self, headers, path, body):
        auth = headers.get("authorization", "")
        scheme, _, value = auth.partition(" ")
        if path in AGENT_PATHS:
            match = SIGNATURE.fullmatch(value) if scheme.lower() == "bridge-hmac" else None
            agent_id, signature = match.groups() if match else ("", "")
            registered = self.settings.agents.get(agent_id)
            timestamp = headers.get("x-bridge-timestamp", "")
            nonce = headers.get("x-bridge-nonce", "")
            try:
                fresh = timestamp.isascii() and timestamp.isdecimal() and len(timestamp) <= 12
                fresh = fresh and abs(time.time() - int(timestamp)) <= 300
                parsed_nonce = UUID(nonce)
                fresh = fresh and parsed_nonce.version == 4 and str(parsed_nonce) == nonce
            except ValueError:
                fresh = False
            if not (registered and fresh and hmac.compare_digest(
                sign(registered.secret, "POST", path, agent_id, timestamp, nonce, body), signature
            )):
                return error(401, "invalid_agent_signature", {"WWW-Authenticate": "Bridge-HMAC"})
            return Principal("agent/" + agent_id, {}, frozenset(), agent_id, registered.project)
        coordinator = path == "/mcp/coordinator"
        owner_route = path.startswith("/v1/owner/coordinator/")
        mcp = coordinator or path == "/mcp"
        resource = self.settings.coordinator_resource if coordinator or owner_route else self.settings.resource
        required = ADMIN if owner_route else COORDINATE if coordinator else READ
        metadata = self.settings.public_url + "/.well-known/oauth-protected-resource/mcp"
        if coordinator or owner_route:
            metadata += "/coordinator"
        challenge = f'Bearer resource_metadata="{metadata}", scope="{required}"'
        if scheme.lower() != "bearer" or not value or len(value) > 8192:
            return error(401, "bearer_required", {"WWW-Authenticate": challenge})
        try:
            claims = await run_in_threadpool(self.oauth.verify, value, resource)
        except jwt.PyJWKClientConnectionError:
            return error(503, "oauth_keys_unavailable")
        except (jwt.PyJWTError, ValueError):
            return error(401, "invalid_token", {"WWW-Authenticate": challenge + ', error="invalid_token"'})
        subject = claims["sub"]
        projects = self.settings.members.get(subject, {})
        client = claims.get("azp") or claims.get("client_id")
        raw_scope = claims.get("scope")
        scopes = set(raw_scope.split()) if isinstance(raw_scope, str) else set()
        if mcp:
            clients = self.settings.coordinator_clients if coordinator else self.settings.read_clients
            eligible = isinstance(client, str) and client in clients
            scopes &= {required}
        else:
            eligible = isinstance(client, str) and client in self.settings.management_clients
        who = Principal("user/" + sha256(subject.encode()).hexdigest(), projects, frozenset(scopes))
        if not (eligible and projects) or ((mcp or owner_route) and required not in scopes):
            return error(403, "access_denied", {"WWW-Authenticate": challenge + ', error="insufficient_scope"'})
        return who

    async def dispatch(self, scope, receive, send):
        path = scope["path"]
        headers = Headers(scope=scope)
        health = path in ("/healthz", "/readyz")
        if headers.get("host", "").lower() != self.host and not (
            health and headers.get("host") == "healthcheck.railway.app"
        ):
            return error(421, "invalid_host")
        mcp = path in ("/mcp", "/mcp/coordinator")
        if mcp and headers.get("origin") not in (None, self.settings.public_url):
            return error(403, "invalid_origin")
        address = (scope.get("client") or ("local",))[0]
        protected = path not in PUBLIC_PATHS
        agent_path = path in AGENT_PATHS
        if protected and not self.preauth_limit(address):
            return error(429, "request_limit", {"Retry-After": "60"})
        if agent_path and scope["method"] != "POST":
            return error(405, "method_not_allowed", {"Allow": "POST"})

        body = b""
        if scope["method"] in ("POST", "PUT", "PATCH"):
            if headers.get("content-encoding", "identity") != "identity":
                return error(415, "unsupported_content_encoding")
            incoming = bytearray()
            try:
                async for chunk in Request(scope, receive).stream():
                    if len(incoming) + len(chunk) > 65_536:
                        return error(413, "body_too_large")
                    incoming.extend(chunk)
            except ClientDisconnect:
                return error(400, "incomplete_request")
            body = bytes(incoming)

            async def replay():
                nonlocal body
                if body is not None:
                    message = {"type": "http.request", "body": body, "more_body": False}
                    body = None
                    return message
                return await receive()
        else:
            replay = receive

        if not protected:
            await self.app(scope, replay, send)
            return None
        who = await self.authenticate(headers, path, body)
        if isinstance(who, JSONResponse):
            return who
        if not await run_in_threadpool(self.db.rate, who.actor, self.settings.rate_limit):
            return error(429, "request_limit", {"Retry-After": "60"})
        if agent_path:
            if not await run_in_threadpool(self.db.nonce, who.project, who.agent_id, UUID(headers["x-bridge-nonce"])):
                await run_in_threadpool(self.db.audit, who.project, who.actor, "agent_replay", 409)
                return error(409, "replay")
        context = principal.set(who)
        try:
            async def audited_send(message):
                if message["type"] == "http.response.start" and agent_path:
                    await run_in_threadpool(self.db.audit, who.project, who.actor, path.rsplit("/", 1)[-1],
                                            message["status"])
                await send(message)

            await self.app(scope, replay, audited_send)
        finally:
            principal.reset(context)
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        try:
            result = await self.dispatch(scope, receive, send)
        except (DatabaseError, PoolTimeout):
            result = error(503, "storage_unavailable")
        if result is not None:
            await result(scope, receive, send)
