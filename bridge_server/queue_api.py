from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import Field, StringConstraints

from bridge_types import Slug, StrictModel, now
from .auth import principal
from .config import ADMIN, COORDINATE


class NewTask(StrictModel):
    task_id: UUID
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class Action(StrictModel):
    action_id: UUID


class Instruction(Action):
    instruction: str = Field(min_length=1, max_length=4000)


def router_for(db):
    router = APIRouter(prefix="/v1/projects/{project}")

    def check(project, operation, scope=COORDINATE):
        who = principal.get()
        if not who.allows(project, scope):
            db.audit(project, who.actor, operation, 403)
            raise HTTPException(403, "project_access_denied")
        return who.actor

    @router.post("/tasks", operation_id="create_task")
    def create_task(project: Slug, body: NewTask):
        actor = check(project, "create_task")
        with db.pool.connection() as conn:
            row = conn.execute("""
                INSERT INTO tasks (project, task_id, title, created_by) VALUES (%s, %s, %s, %s)
                ON CONFLICT DO NOTHING RETURNING task_id, title, created_by
                """, (project, body.task_id, body.title, actor)).fetchone()
            if row is None:
                row = conn.execute("""
                    SELECT task_id, title, created_by FROM tasks WHERE project = %s AND task_id = %s
                    """, (project, body.task_id)).fetchone()
                if row["title"] != body.title or row["created_by"] != actor:
                    raise HTTPException(409, "task_id_conflict")
            conn.execute("""
                INSERT INTO audit (project, actor, operation, outcome) VALUES (%s, %s, 'create_task', 200)
                """, (project, actor))
        return {"task_id": row["task_id"], "state": "queued", "as_of": now()}

    @router.get("/tasks", operation_id="get_task_queue")
    def get_task_queue(project: Slug, after: Annotated[int, Query(ge=1, le=9_223_372_036_854_775_807)] | None = None,
                       limit: Annotated[int, Query(ge=1, le=50)] = 20):
        actor = check(project, "get_task_queue")
        with db.pool.connection() as conn:
            rows = conn.execute("""
                SELECT seq, task_id, title, created_at FROM tasks WHERE project = %s
                    AND (%s::bigint IS NULL OR seq > %s)
                ORDER BY seq LIMIT %s
                """, (project, after, after, limit + 1)).fetchall()
        db.audit(project, actor, "get_task_queue", 200)
        return {"as_of": now(), "items": rows[:limit], "next_after": rows[limit - 1]["seq"]
                if len(rows) > limit else None}

    @router.get("/tasks/{task_id}/actions")
    def list_actions(project: Slug, task_id: UUID, after: Annotated[int, Query(ge=0, le=9_223_372_036_854_775_807)] = 0,
                     limit: Annotated[int, Query(ge=1, le=50)] = 20):
        actor = check(project, "list_task_actions")
        with db.pool.connection() as conn:
            if not conn.execute("SELECT 1 FROM tasks WHERE project = %s AND task_id = %s",
                                (project, task_id)).fetchone():
                raise HTTPException(404, "task_not_found")
            rows = conn.execute("""
                SELECT seq, action, instruction, created_at FROM task_actions
                WHERE project = %s AND task_id = %s AND seq > %s ORDER BY seq LIMIT %s
                """, (project, task_id, after, limit + 1)).fetchall()
        db.audit(project, actor, "list_task_actions", 200)
        return {"as_of": now(), "items": rows[:limit], "next_after": rows[limit - 1]["seq"]
                if len(rows) > limit else None}

    def record(project, task_id, body, operation, instruction=None):
        actor = check(project, operation)
        with db.pool.connection() as conn:
            if not conn.execute("""
                SELECT 1 FROM tasks WHERE project = %s AND task_id = %s FOR UPDATE
                """, (project, task_id)).fetchone():
                raise HTTPException(404, "task_not_found")
            created = conn.execute("""
                INSERT INTO task_actions (project, task_id, action_id, actor, action, instruction)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING RETURNING seq
                """, (project, task_id, body.action_id, actor, operation, instruction)).fetchone()
            if created is None:
                existing = conn.execute("""
                    SELECT action, instruction, actor FROM task_actions
                    WHERE project = %s AND task_id = %s AND action_id = %s
                    """, (project, task_id, body.action_id)).fetchone()
                if existing != {"action": operation, "instruction": instruction, "actor": actor}:
                    raise HTTPException(409, "action_id_conflict")
            conn.execute("INSERT INTO audit (project, actor, operation, outcome) VALUES (%s, %s, %s, 200)",
                         (project, actor, operation))
        return {"task_id": task_id, "action_id": body.action_id, "recorded": True, "as_of": now()}

    @router.post("/tasks/{task_id}/instructions", operation_id="append_task_instruction")
    def append_task_instruction(project: Slug, task_id: UUID, body: Instruction):
        return record(project, task_id, body, "append_task_instruction", body.instruction)

    def add_request(name):
        def request(project: Slug, task_id: UUID, body: Action):
            return record(project, task_id, body, name)
        router.add_api_route("/tasks/{task_id}/" + name.removeprefix("request_"), request,
                             methods=["POST"], operation_id=name)

    for name in ("request_review", "request_pause", "request_resume"):
        add_request(name)

    @router.get("/audit")
    def audit_log(project: Slug, before: Annotated[int, Query(ge=1, le=9_223_372_036_854_775_807)] | None = None,
                  limit: Annotated[int, Query(ge=1, le=50)] = 20):
        actor = check(project, "read_audit", ADMIN)
        with db.pool.connection() as conn:
            rows = conn.execute("""
                SELECT seq, actor, operation, outcome, recorded_at FROM audit WHERE project = %s
                    AND (%s::bigint IS NULL OR seq < %s)
                ORDER BY seq DESC LIMIT %s
                """, (project, before, before, limit + 1)).fetchall()
        db.audit(project, actor, "read_audit", 200)
        return {"as_of": now(), "items": rows[:limit], "next_before": rows[limit - 1]["seq"]
                if len(rows) > limit else None}

    return router
