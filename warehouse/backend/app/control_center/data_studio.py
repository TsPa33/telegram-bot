"""Data Studio in the CRM: the platform administration sees the Debian parser and the price queue and gives commands.

The CRM never connects to Debian. It reads and writes the Data Studio hub (carpot.data-studio.v1, the service
carpot-price-queue) server to server with its own admin token; the Debian agent takes the commands from there.
Owner and Administrator only. Settings: CONTROL_CENTER_DATA_STUDIO_URL (https) and CONTROL_CENTER_DATA_STUDIO_TOKEN.
"""
import os
import re

import httpx
from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from . import security as sec

AGENT = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
TYPES = ("queue.start", "queue.pause", "queue.resume", "queue.retry", "queue.enqueue", "queue.priority", "queue.order",
         "point_search", "base.search", "errors.clear", "queue.list", "evidence.send", "warehouse.sync")


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str = Field(pattern="^(" + "|".join(re.escape(t) for t in TYPES) + ")$")
    args: dict = Field(default_factory=dict)


def settings():
    url, token = os.getenv("CONTROL_CENTER_DATA_STUDIO_URL", "").rstrip("/"), os.getenv("CONTROL_CENTER_DATA_STUDIO_TOKEN", "")
    return (url, token) if url.startswith("https://") and len(token) >= 32 else (None, None)


def hub(method, path, body=None, params=None):
    url, token = settings()
    if not url:
        raise HTTPException(503, "Data Studio ще не підключено")
    try:
        with httpx.Client(timeout=httpx.Timeout(20, connect=5), follow_redirects=False) as http:
            r = http.request(method, url + path, json=body, params=params, headers={"Authorization": "Bearer " + token})
    except httpx.HTTPError:
        raise HTTPException(503, "Сервер Data Studio недоступний") from None
    if r.status_code in (409, 422):
        raise HTTPException(r.status_code, {"same_command_waiting": "Така команда вже чекає виконання", "unknown_command": "Невідома команда"}
                            .get((r.json() or {}).get("error"), "Команду відхилено"))
    if r.status_code >= 300:
        raise HTTPException(503, "Сервер Data Studio відповів помилкою")
    return r.json()


def viewer(staff=Depends(sec.identity)):
    if not sec.global_access(staff):
        raise HTTPException(403, "Data Studio доступна адміністрації платформи")
    return staff


def agent_id(value):
    if not AGENT.fullmatch(value):
        raise HTTPException(404, "Сервер не знайдено")
    return value


def add(app):
    @app.get("/data-studio")
    def overview(staff=Depends(viewer)):
        return hub("GET", "/v1/studio/agents")

    @app.get("/data-studio/agents/{agent}/metrics")
    def metrics(agent: str, since: str = Query(default="", max_length=20), staff=Depends(viewer)):
        return hub("GET", f"/v1/studio/agents/{agent_id(agent)}/metrics", params={"since": since})

    @app.get("/data-studio/agents/{agent}/commands")
    def commands(agent: str, limit: int = Query(default=30, ge=1, le=200), id: str | None = Query(default=None, max_length=36), staff=Depends(viewer)):
        return hub("GET", f"/v1/studio/agents/{agent_id(agent)}/commands", params={"limit": limit, **({"id": id} if id else {})})

    @app.get("/data-studio/evidence")
    def evidence(staff=Depends(viewer)):
        """Evidence batches per source catalogue and the vehicles workspaces dismantle (counts only), from the hub."""
        return hub("GET", "/v1/studio/evidence/summary")

    @app.post("/data-studio/agents/{agent}/commands", status_code=201)
    def command(agent: str, data: Command, staff=Depends(viewer)):
        return hub("POST", f"/v1/studio/agents/{agent_id(agent)}/commands", dict(type=data.type, args=data.args, issued_by=re.sub(r"[^A-Za-z0-9_.:@-]", "_", staff.username)[:80] or "crm"))
