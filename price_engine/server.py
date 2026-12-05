"""Standalone HTTP queue server for tests and integration. Put it behind TLS; it never contacts a worker.

Three tokens with separate rights: client (submit, read, cancel own jobs), audit (read provenance), worker (take a job,
return its result). Jobs and results are also signed with a key the client does not have.
"""
import hmac
import json
import os
import re

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from price_engine import contract
from price_engine.job_queue import JobQueue, Limits, QueueError

MAX_BODY = 512 * 1024


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Claim(Body):
    worker_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    instance: str = Field(pattern=r"^[0-9a-f]{32}$")
    info: dict[str, str | int | bool] = Field(default_factory=dict, max_length=12)


class Lease(Body):
    lease: str = Field(pattern=r"^[0-9a-f]{32}$")


class Complete(Lease):
    result: contract.PriceResult
    signature: str = Field(pattern=r"^[0-9a-f]{64}$")


class Fail(Lease):
    code: str = Field(pattern=r"^[a-z_]{1,40}$")


def check_secrets(*secrets_):
    if any(len(s or "") < 32 for s in secrets_) or len(set(secrets_)) != 4:
        raise ValueError("four different secrets of at least 32 characters are required")


class AgentState(Body):
    agent_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    state: dict = Field(default_factory=dict)


class AgentResult(Body):
    agent_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    state: str = Field(pattern=r"^(done|rejected|failed)$")
    result: dict = Field(default_factory=dict)
    error: str = Field(default="", max_length=300)


class AgentMetrics(Body):
    agent_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    source: str = Field(pattern=r"^(measured|history)$")
    hours: list[dict] = Field(max_length=5000)


class EvidenceOffer(Body):
    article: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,40}$")
    title: str = Field(max_length=400)
    oem: str = Field(default="", max_length=80)
    condition: str = Field(default="", max_length=60)
    price_uah: float | None = None
    observed_at: str = Field(default="", max_length=40)
    paths: list[list[str]] = Field(default_factory=list, max_length=12)


class EvidenceMeta(Body):
    catalogue: str = Field(pattern=r"^[a-z0-9-]{1,120}$")
    source: str = Field(pattern=r"^[a-z0-9_.-]{1,40}$")
    manufacturer: str = Field(min_length=1, max_length=60)
    model: str = Field(min_length=1, max_length=80)
    generation: str = Field(default="", max_length=40)
    year_from: int | None = Field(default=None, ge=1950, le=2100)
    year_to: int | None = Field(default=None, ge=1950, le=2100)
    status: str = Field(default="", max_length=20)
    offers_total: int = Field(ge=0)


class EvidencePart(Body):
    agent_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    batch: str = Field(pattern=r"^[0-9a-f]{64}$")
    part: int = Field(ge=1, le=1000)
    parts: int = Field(ge=1, le=1000)
    meta: EvidenceMeta
    offers: list[EvidenceOffer] = Field(max_length=2000)


class DemandRow(Body):
    manufacturer: str = Field(min_length=1, max_length=60)
    model: str = Field(min_length=1, max_length=80)
    year: int | None = Field(default=None, ge=1950, le=2100)
    vehicles: int = Field(default=1, ge=1, le=100000)


class Demand(Body):
    vehicles: list[DemandRow] = Field(max_length=5000)


class Command(Body):
    type: str = Field(max_length=40)
    args: dict = Field(default_factory=dict)
    issued_by: str = Field(default="crm", pattern=r"^[A-Za-z0-9_.:@-]{1,80}$")


def create_app(queue: JobQueue, *, client_token, audit_token, worker_token, signing_key, studio_agent_token=None, studio_admin_token=None):
    check_secrets(client_token, audit_token, worker_token, signing_key)
    app = FastAPI(title="CarPot Price Engine queue", docs_url=None, redoc_url=None, openapi_url=None)

    def allow(token):
        def check(authorization: str = Header(default="")):
            if not hmac.compare_digest(authorization.encode(), b"Bearer " + token.encode()):
                raise HTTPException(401, "unauthorized")
        return Depends(check)

    client, audit, worker = allow(client_token), allow(audit_token), allow(worker_token)

    def reference(name):
        def check(value: str = Header(alias=name)):
            if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", value):
                raise HTTPException(422, "invalid_header")
            return value
        return Depends(check)

    @app.middleware("http")
    async def limit_body(request: Request, call_next):
        if request.method == "POST":
            length = request.headers.get("content-length", "")
            if not length.isdigit() or int(length) > MAX_BODY:
                return JSONResponse({"error": "invalid_body_size"}, 413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(QueueError)
    async def queue_error(_, exc):
        return JSONResponse({"error": exc.code}, exc.status)

    @app.exception_handler(HTTPException)
    async def http_error(_, exc):
        return JSONResponse({"error": exc.detail}, exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def invalid(_, exc):
        # Never echo the rejected value: it may be the personal data the contract refuses.
        return JSONResponse({"error": "invalid_request", "fields": sorted({".".join(map(str, e["loc"][1:])) for e in exc.errors()})}, 422)

    def public(view):
        return dict(view, contract=contract.CONTRACT, result=contract.public_result(view["result"]) if view["result"] else None)

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    # One position per call. There is no batch route by design.
    @app.post("/v1/price-jobs", dependencies=[client])
    def submit(data: contract.Submit, requester: str = reference("X-Requester"), key: str = reference("Idempotency-Key")):
        view, created = queue.submit(requester, key, data.request, data.refresh, priority=data.priority)
        return JSONResponse(public(view), 201 if created else 200)

    @app.get("/v1/price-jobs/{job_id}", dependencies=[client])
    def read(job_id: str, requester: str = reference("X-Requester")):
        return public(queue.get(requester, job_id))

    @app.post("/v1/price-jobs/{job_id}/cancel", dependencies=[client])
    def cancel(job_id: str, requester: str = reference("X-Requester")):
        return public(queue.cancel(requester, job_id))

    @app.get("/v1/status", dependencies=[client])
    def status():
        return queue.status()

    @app.get("/v1/audit/price-jobs/{job_id}", dependencies=[audit])
    def provenance(job_id: str):
        return queue.audit(job_id)

    @app.post("/v1/worker/claim", dependencies=[worker])
    def claim(data: Claim):
        job = queue.claim(data.worker_id, data.instance, data.info)
        return {"job": job, "signature": contract.sign(signing_key, "job", job)} if job else Response(status_code=204)

    @app.post("/v1/worker/jobs/{job_id}/renew", dependencies=[worker], status_code=204)
    def renew(job_id: str, data: Lease):
        queue.renew(job_id, data.lease)

    @app.post("/v1/worker/jobs/{job_id}/complete", dependencies=[worker], status_code=204)
    def complete(job_id: str, data: Complete):
        payload = dict(job_id=job_id, lease=data.lease, result=data.result.model_dump(mode="json"))
        if not contract.verified(signing_key, "result", payload, data.signature):
            raise QueueError(403, "bad_signature")
        queue.complete(job_id, data.lease, data.result)

    @app.post("/v1/worker/jobs/{job_id}/fail", dependencies=[worker], status_code=204)
    def fail(job_id: str, data: Fail):
        queue.fail(job_id, data.lease, data.code)

    tokens = {client_token, audit_token, worker_token, signing_key}
    if studio_agent_token and studio_admin_token and len({studio_agent_token, studio_admin_token} | tokens) == 6             and min(len(studio_agent_token), len(studio_admin_token)) >= 32:
        add_studio(app, queue, allow(studio_agent_token), allow(studio_admin_token), client)

    return app


def add_studio(app, queue, agent, admin, client):
    """carpot.data-studio.v1: the Debian agent reports and takes commands; the CRM reads and gives commands."""
    from price_engine.studio_hub import WAREHOUSE, StudioHub

    hub = StudioHub(queue)

    def refuse(error):
        raise QueueError(422, str(error))

    @app.post("/v1/studio/agent/heartbeat", dependencies=[agent])
    def heartbeat(data: AgentState):
        if len(json.dumps(data.state)) > 64_000:
            refuse("state_too_large")
        return {"commands": hub.heartbeat(data.agent_id, data.state)}

    @app.post("/v1/studio/agent/commands/{command_id}/result", dependencies=[agent], status_code=204)
    def answer(command_id: str, data: AgentResult):
        if len(json.dumps(data.result)) > 256_000:
            refuse("result_too_large")
        if not hub.result(data.agent_id, command_id, data.state, data.result, data.error):
            raise QueueError(404, "command_not_found")

    @app.post("/v1/studio/agent/metrics", dependencies=[agent])
    def metrics(data: AgentMetrics):
        hours = [h for h in data.hours if isinstance(h.get("hour"), str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:00:00Z", h["hour"])]
        return {"stored": hub.metrics(data.agent_id, hours, data.source)}

    @app.post("/v1/studio/agent/evidence", dependencies=[agent])
    def evidence(data: EvidencePart):
        if data.part > data.parts:
            refuse("invalid_part")
        offers = [o.model_dump() for o in data.offers]
        return {"stored": hub.evidence(data.agent_id, data.batch, data.part, data.parts, data.meta.model_dump(), offers)}

    @app.get("/v1/studio/agent/demand", dependencies=[agent])
    def agent_demand():
        return {"vehicles": hub.demand()}

    # The Warehouse (client token): reads evidence after its cursor and states which vehicles workspaces dismantle.
    @app.get("/v1/studio/evidence", dependencies=[client])
    def evidence_after(after: int = 0, limit: int = 5):
        return {"parts": hub.evidence_after(max(0, after), max(1, min(limit, 20)))}

    @app.post("/v1/studio/demand", dependencies=[client])
    def demand(data: Demand):
        return {"stored": hub.set_demand([v.model_dump() for v in data.vehicles])}

    class WarehouseState(Body):
        state: dict = Field(default_factory=dict)

    class WarehouseResult(Body):
        state: str = Field(pattern=r"^(done|rejected|failed)$")
        result: dict = Field(default_factory=dict)
        error: str = Field(default="", max_length=300)

    @app.post("/v1/studio/warehouse/state", dependencies=[client])
    def warehouse_state(data: WarehouseState):
        if len(json.dumps(data.state)) > 400_000:
            refuse("state_too_large")
        return {"commands": [c for c in hub.heartbeat(WAREHOUSE, data.state) if c["type"].startswith("warehouse.")]}

    @app.post("/v1/studio/warehouse/commands/{command_id}/result", dependencies=[client], status_code=204)
    def warehouse_answer(command_id: str, data: WarehouseResult):
        if len(json.dumps(data.result)) > 256_000:
            refuse("result_too_large")
        if not hub.result(WAREHOUSE, command_id, data.state, data.result, data.error):
            raise QueueError(404, "command_not_found")

    @app.get("/v1/studio/evidence/summary", dependencies=[admin])
    def evidence_summary():
        return {"catalogues": hub.evidence_summary(), "demand": hub.demand()}

    @app.get("/v1/studio/agents", dependencies=[admin])
    def agents():
        return {"agents": hub.agents(), "price_queue": queue.status(), "commands": COMMANDS_UK()}

    @app.get("/v1/studio/agents/{agent_id}/metrics", dependencies=[admin])
    def series(agent_id: str, since: str = ""):
        return {"hours": hub.series(agent_id, since[:20])}

    @app.get("/v1/studio/agents/{agent_id}/commands", dependencies=[admin])
    def commands(agent_id: str, limit: int = 50, id: str | None = None):
        return {"commands": hub.commands(agent_id, max(1, min(limit, 200)), id)}

    @app.post("/v1/studio/agents/{agent_id}/commands", dependencies=[admin], status_code=201)
    def command(agent_id: str, data: Command):
        try:
            return {"id": hub.command(agent_id, data.type, data.args, data.issued_by)}
        except ValueError as error:
            raise QueueError(409 if str(error) == "same_command_waiting" else 422, str(error))


def COMMANDS_UK():
    from price_engine.studio_hub import COMMANDS
    return COMMANDS


def from_environment():
    """uvicorn --factory price_engine.server:from_environment"""
    env = os.environ
    limits = Limits(**{f: int(env["PRICE_QUEUE_" + f.upper()]) for f in Limits.__dataclass_fields__ if "PRICE_QUEUE_" + f.upper() in env})
    # Without its secrets the server stops before it touches the database.
    check_secrets(*(env.get(k, "") for k in ("PRICE_CLIENT_TOKEN", "PRICE_AUDIT_TOKEN", "PRICE_WORKER_TOKEN", "PRICE_SIGNING_KEY")))
    return create_app(JobQueue(database(env), limits), client_token=env["PRICE_CLIENT_TOKEN"], audit_token=env["PRICE_AUDIT_TOKEN"],
                      worker_token=env["PRICE_WORKER_TOKEN"], signing_key=env["PRICE_SIGNING_KEY"],
                      studio_agent_token=env.get("DATA_STUDIO_AGENT_TOKEN"), studio_admin_token=env.get("DATA_STUDIO_ADMIN_TOKEN"))


def database(env):
    """PRICE_QUEUE_DATABASE, or a PostgreSQL address put together from PRICE_QUEUE_PG_HOST/PORT/NAME/USER/PASSWORD
    (each may be a reference to the variables of another service; the password is escaped here)."""
    if env.get("PRICE_QUEUE_DATABASE"):
        return env["PRICE_QUEUE_DATABASE"]
    from urllib.parse import quote
    return "postgresql://{}:{}@{}:{}/{}".format(quote(env["PRICE_QUEUE_PG_USER"], safe=""), quote(env["PRICE_QUEUE_PG_PASSWORD"], safe=""),
                                               env["PRICE_QUEUE_PG_HOST"], env.get("PRICE_QUEUE_PG_PORT") or "5432", quote(env["PRICE_QUEUE_PG_NAME"], safe=""))
