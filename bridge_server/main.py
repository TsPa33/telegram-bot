import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from psycopg import Error as DatabaseError
from psycopg_pool import PoolTimeout
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from bridge_types import EventBatch, Heartbeat, now
from .auth import Gateway, OAuth, principal
from .config import COORDINATE, READ, Settings
from .coordinator import Coordinator
from .coordinator_api import make_coordinator_mcp, worker_router
from .db import Database
from .queue_api import router_for
from .read_tools import make_mcp

log = logging.getLogger(__name__)


def create_app(settings=None, oauth=None):
    settings = settings or Settings.from_env()
    db = Database(settings.db)
    mcp = make_mcp(db, settings)
    mcp_app = mcp.streamable_http_app()
    coordinator = Coordinator(db, settings)
    coordination = make_coordinator_mcp(coordinator)
    coordination_app = coordination.streamable_http_app()

    async def reap_runs():
        while True:
            try:
                await run_in_threadpool(coordinator.maintenance)
            except (DatabaseError, PoolTimeout):
                log.warning("Coordinator lease maintenance will retry")
            await asyncio.sleep(10)

    async def retention():
        while True:
            try:
                await run_in_threadpool(db.prune, settings.retention_days)
            except (DatabaseError, PoolTimeout):
                log.warning("Bridge retention pass will retry")
            await asyncio.sleep(300)

    @asynccontextmanager
    async def lifespan(app):
        try:
            await run_in_threadpool(db.pool.open, True)
            await run_in_threadpool(db.migrate)
            async with AsyncExitStack() as stack:
                await stack.enter_async_context(mcp.session_manager.run())
                await stack.enter_async_context(coordination.session_manager.run())
                group = await stack.enter_async_context(asyncio.TaskGroup())
                jobs = [group.create_task(retention()), group.create_task(reap_runs())]
                try:
                    yield
                finally:
                    for job in jobs:
                        job.cancel()
        finally:
            await run_in_threadpool(db.pool.close)

    app = FastAPI(title="CarPot Agent Bridge", version="2.0.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(Gateway, settings=settings, db=db, oauth=oauth or OAuth(settings))

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return JSONResponse({"error": "invalid_request"}, status_code=422)

    @app.exception_handler(DatabaseError)
    @app.exception_handler(PoolTimeout)
    async def database_unavailable(request, exc):
        return JSONResponse({"error": "storage_unavailable"}, status_code=503)

    @app.get("/healthz", include_in_schema=False)
    def health():
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    def ready():
        db.ping()
        return {"status": "ready"}

    @app.get("/.well-known/oauth-protected-resource", include_in_schema=False)
    @app.get("/.well-known/oauth-protected-resource/mcp", include_in_schema=False)
    def resource_metadata():
        return {"resource": settings.resource, "authorization_servers": [settings.issuer],
                "bearer_methods_supported": ["header"], "scopes_supported": [READ]}

    @app.post("/v1/agent/register")
    def register():
        who = principal.get()
        db.register(who.project, who.agent_id)
        return {"registered": True, "project": who.project, "agent_id": who.agent_id,
                "retention_days": settings.retention_days}

    @app.post("/v1/agent/heartbeat")
    def heartbeat(body: Heartbeat):
        who = principal.get()
        if not db.heartbeat(who.project, who.agent_id, body):
            raise HTTPException(409, "agent_not_registered")
        return {"server_time": now()}

    @app.post("/v1/agent/events")
    def events(body: EventBatch):
        who = principal.get()
        observed = now()
        allowed_files = settings.agents[who.agent_id].files
        low = observed - timedelta(days=settings.retention_days)
        high = observed + timedelta(minutes=5)
        for event in body.events:
            if (not low <= event.occurred_at <= high) or (event.data.file and event.data.file not in allowed_files):
                raise HTTPException(422, "event_outside_collection_policy")
        count = db.ingest(who.project, who.agent_id, body.events)
        if count is None:
            raise HTTPException(409, "agent_not_registered")
        return {"inserted": count, "duplicates": len(body.events) - count}

    @app.get("/.well-known/oauth-protected-resource/mcp/coordinator", include_in_schema=False)
    def coordinator_metadata():
        return {"resource": settings.coordinator_resource, "authorization_servers": [settings.issuer],
                "bearer_methods_supported": ["header"], "scopes_supported": [COORDINATE]}

    app.include_router(router_for(db))
    app.include_router(worker_router(coordinator))
    # Route the exact coordinator endpoint through its own MCP transport.
    app.router.routes.extend(coordination_app.routes)
    app.mount("/", mcp_app)
    return app
