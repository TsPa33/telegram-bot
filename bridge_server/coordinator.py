from uuid import uuid4

from psycopg.types.json import Jsonb

from bridge_types import now
from bridge_types.coordinator import ACTIVE, EXECUTABLE, FINISHED, SENSITIVE


class Rejected(Exception):
    def __init__(self, status, reason):
        self.status = status
        super().__init__(reason)


TASK_FIELDS = """seq, task_id, title, state, workspace, priority, created_at, updated_at,
                 session_id, cancel_requested, retry_of, spec"""
OP_FIELDS = """seq, task_id, operation_id, session_id, operation, fingerprint, tier, status, reason,
               created_at, expires_at, decided_at, decided_by, decision, consumed_at"""


def record(conn, project, task, actor, action, *, action_id=None, instruction=None):
    conn.execute("""
        INSERT INTO task_actions (project, task_id, action_id, actor, action, instruction)
        VALUES (%s, %s, %s, %s, %s, %s)
        """, (project, task, action_id or uuid4(), actor, action, instruction))


def page(rows, limit):
    return {"as_of": now(), "items": rows[:limit], "next_after": rows[limit - 1]["seq"] if len(rows) > limit else None}


class Coordinator:
    def __init__(self, db, settings):
        self.db, self.settings = db, settings

    def policy(self, project, workspace):
        return self.settings.workspaces.get(project, {}).get(workspace)

    def create(self, project, actor, spec):
        rule = self.policy(project, spec.workspace)
        if not rule or spec.limits.budget_cents > rule.max_budget_cents:
            raise Rejected(403, "workspace_or_budget_denied")
        if any(SENSITIVE.search(text) for text in (spec.title, spec.description, spec.expected_result)):
            raise Rejected(422, "task_text_outside_policy")
        data = spec.model_dump(mode="json")
        with self.db.pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 1920))", (project,))
            existing = conn.execute("""
                SELECT task_id, state, spec, created_by FROM tasks WHERE project=%s AND idempotency_key=%s
                """, (project, spec.idempotency_key)).fetchone()
            if existing:
                if existing["spec"] != data or existing["created_by"] != actor:
                    raise Rejected(409, "idempotency_conflict")
                return {"task_id": existing["task_id"], "state": existing["state"]}
            if spec.retry_of:
                previous = self.task(conn, project, spec.retry_of)
                if previous["workspace"] != spec.workspace or previous["state"] not in ("failed", "blocked", "cancelled"):
                    raise Rejected(409, "retry_requires_terminal_task_in_same_workspace")
                if conn.execute("SELECT 1 FROM tasks WHERE project=%s AND retry_of=%s",
                                (project, spec.retry_of)).fetchone():
                    raise Rejected(409, "retry_already_created")
            task = uuid4()
            conn.execute("""
                INSERT INTO tasks (project, task_id, title, created_by, spec, workspace, priority, idempotency_key, retry_of)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """, (project, task, spec.title, actor, Jsonb(data), spec.workspace, spec.priority,
                      spec.idempotency_key, spec.retry_of))
            record(conn, project, task, actor, "coordinator_created")
            return {"task_id": task, "state": "queued"}

    def expire(self, conn, project=None):
        rows = conn.execute("""
            UPDATE tasks SET state=CASE WHEN cancel_requested THEN 'cancelled' ELSE 'blocked' END,
                result=jsonb_build_object('outcome', CASE WHEN cancel_requested THEN 'cancelled' ELSE 'blocked' END,
                                          'blockers', jsonb_build_array('lease_expired')),
                updated_at=clock_timestamp()
            WHERE (%s::text IS NULL OR project=%s) AND state=ANY(%s)
                AND LEAST(lease_until,deadline) <= clock_timestamp()
            RETURNING project, task_id
            """, (project, project, list(ACTIVE))).fetchall()
        for row in rows:
            record(conn, row["project"], row["task_id"], "system", "lease_expired")
        conn.execute("""
            UPDATE coordinator_operations o SET status='expired'
            FROM tasks t WHERE t.project=o.project AND t.task_id=o.task_id AND o.status IN ('pending','approved')
                AND (%s::text IS NULL OR t.project=%s)
                AND (t.state=ANY(%s) OR o.expires_at<=clock_timestamp())
            """, (project, project, list(FINISHED)))

    def maintenance(self):
        with self.db.pool.connection() as conn:
            self.expire(conn)

    def tasks(self, project, after, limit):
        self.maintenance_project(project)
        with self.db.pool.connection() as conn:
            rows = conn.execute(f"""
                SELECT {TASK_FIELDS} FROM tasks WHERE project=%s AND seq>%s ORDER BY seq LIMIT %s
                """, (project, after, limit + 1)).fetchall()
        return page(rows, limit)

    def maintenance_project(self, project):
        with self.db.pool.connection() as conn:
            self.expire(conn, project)

    def task(self, conn, project, task_id, *, lock=False):
        row = conn.execute(
            "SELECT *, clock_timestamp() AS observed FROM tasks WHERE project=%s AND task_id=%s"
            + (" FOR UPDATE" if lock else ""), (project, task_id),
        ).fetchone()
        if not row:
            raise Rejected(404, "task_not_found")
        return row

    def details(self, project, task_id, after, limit, operations_after):
        self.maintenance_project(project)
        with self.db.pool.connection() as conn:
            row = conn.execute(f"SELECT {TASK_FIELDS} FROM tasks WHERE project=%s AND task_id=%s",
                               (project, task_id)).fetchone()
            if not row:
                raise Rejected(404, "task_not_found")
            history = conn.execute("""
                SELECT seq, action, actor, instruction, created_at FROM task_actions
                WHERE project=%s AND task_id=%s AND seq>%s ORDER BY seq LIMIT %s
                """, (project, task_id, after, limit + 1)).fetchall()
            operations = conn.execute(f"""
                SELECT {OP_FIELDS} FROM coordinator_operations WHERE project=%s AND task_id=%s AND seq>%s
                ORDER BY seq LIMIT %s
                """, (project, task_id, operations_after, limit + 1)).fetchall()
        return {"task": row, "history": page(history, limit), "operations": page(operations, limit)}

    def result(self, project, task_id):
        self.maintenance_project(project)
        with self.db.pool.connection() as conn:
            task = self.task(conn, project, task_id)
        return {key: task[key] for key in ("task_id", "state", "session_id", "updated_at", "result", "late_result")}

    def cancel(self, project, actor, task_id):
        self.maintenance_project(project)
        with self.db.pool.connection() as conn:
            task = self.task(conn, project, task_id, lock=True)
            if task["state"] in FINISHED or task["cancel_requested"]:
                return {"state": task["state"], "cancel_requested": task["cancel_requested"]}
            state = "cancelled" if task["state"] == "queued" else task["state"]
            conn.execute("""
                UPDATE tasks SET state=%s, cancel_requested=true, updated_at=clock_timestamp(),
                    result=CASE WHEN %s='cancelled' THEN '{"outcome":"cancelled","blockers":[]}'::jsonb ELSE result END
                WHERE project=%s AND task_id=%s
                """, (state, state, project, task_id))
            record(conn, project, task_id, actor, "cancel_requested")
            return {"state": state, "cancel_requested": True}

    def feedback(self, project, actor, task_id, action_id, instruction):
        if SENSITIVE.search(instruction):
            raise Rejected(422, "feedback_outside_policy")
        with self.db.pool.connection() as conn:
            self.task(conn, project, task_id, lock=True)
            row = conn.execute("""
                SELECT action, instruction, actor FROM task_actions WHERE project=%s AND task_id=%s AND action_id=%s
                """, (project, task_id, action_id)).fetchone()
            if not row:
                record(conn, project, task_id, actor, "coordinator_feedback", action_id=action_id,
                       instruction=instruction)
            elif row != {"action": "coordinator_feedback", "instruction": instruction, "actor": actor}:
                raise Rejected(409, "action_id_conflict")
        return {"recorded": True, "action_id": action_id}

    def approvals(self, project, after, limit, task_id):
        self.maintenance_project(project)
        with self.db.pool.connection() as conn:
            rows = conn.execute(f"""
                SELECT {OP_FIELDS} FROM coordinator_operations
                WHERE project=%s AND status='pending' AND seq>%s AND (%s::uuid IS NULL OR task_id=%s)
                ORDER BY seq LIMIT %s
                """, (project, after, task_id, task_id, limit + 1)).fetchall()
        for row in rows:
            row["risk"] = "high" if row["tier"] == "owner" else "moderate"
        return page(rows, limit)

    def operation(self, conn, project, task_id, op_id):
        return conn.execute(f"""
            SELECT {OP_FIELDS} FROM coordinator_operations WHERE project=%s AND task_id=%s AND operation_id=%s
            """, (project, task_id, op_id)).fetchone()

    def decide(self, project, actor, task_id, op_id, decision, *, owner=False):
        self.maintenance_project(project)
        with self.db.pool.connection() as conn:
            task = self.task(conn, project, task_id, lock=True)
            row = self.operation(conn, project, task_id, op_id)
            if not row:
                raise Rejected(404, "approval_not_found")
            if row["tier"] == "preapproved" or (row["tier"] == "owner" and not owner):
                raise Rejected(403, "owner_approval_required")
            if row["fingerprint"] != decision.fingerprint:
                raise Rejected(409, "operation_mismatch")
            if (row["status"] != "pending" or row["expires_at"] <= now()
                    or task["state"] not in ACTIVE or task["cancel_requested"]):
                raise Rejected(409, "approval_unavailable")
            status = "approved" if decision.decision == "approve" else "denied"
            conn.execute("""
                UPDATE coordinator_operations SET status=%s, decided_at=clock_timestamp(), decided_by=%s, decision=%s
                WHERE project=%s AND task_id=%s AND operation_id=%s
                """, (status, actor, decision.decision, project, task_id, op_id))
            self.refresh_wait(conn, project, task_id)
            record(conn, project, task_id, actor, "approval_" + status)
        return {"status": status, "operation_id": op_id, "fingerprint": decision.fingerprint}

    def claim(self, project, agent, body):
        workspaces = [name for name in body.workspaces
                      if (policy := self.policy(project, name)) and policy.agent_id == agent]
        if not workspaces:
            raise Rejected(403, "worker_workspace_denied")
        with self.db.pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 1920))", (project,))
            self.expire(conn, project)
            task = conn.execute("SELECT * FROM tasks WHERE project=%s AND agent_id=%s AND state=ANY(%s)",
                                (project, agent, list(ACTIVE))).fetchone()
            if task and (task["instance_id"] != body.instance_id or task["state"] != "accepted"
                         or task["workspace"] not in workspaces):
                return {"task": None}
            if not task:
                task = conn.execute("""
                    SELECT * FROM tasks WHERE project=%s AND state='queued' AND workspace=ANY(%s)
                        AND NOT EXISTS (SELECT 1 FROM tasks active WHERE active.project=tasks.project
                            AND active.workspace=tasks.workspace AND active.state=ANY(%s))
                    ORDER BY priority DESC, seq LIMIT 1 FOR UPDATE SKIP LOCKED
                    """, (project, workspaces, list(ACTIVE))).fetchone()
                if not task:
                    return {"task": None}
                task["run_id"] = uuid4()
                conn.execute("""
                    UPDATE tasks SET state='accepted', agent_id=%s, instance_id=%s, run_id=%s,
                        lease_until=clock_timestamp()+interval '30 seconds', updated_at=clock_timestamp()
                    WHERE project=%s AND task_id=%s
                    """, (agent, body.instance_id, task["run_id"], project, task["task_id"]))
                record(conn, project, task["task_id"], "agent/" + agent, "worker_accepted")
            return {"task": {key: task[key] for key in ("task_id", "run_id", "spec")}}

    def worker_task(self, conn, project, agent, body):
        task = self.task(conn, project, body.task_id, lock=True)
        if (task["agent_id"], task["run_id"], task["instance_id"]) != (agent, body.run_id, body.instance_id):
            raise Rejected(403, "run_identity_mismatch")
        return task

    def guard(self, project, agent, task):
        rule = self.policy(project, task["workspace"])
        if not rule or rule.agent_id != agent:
            raise Rejected(403, "worker_workspace_denied")
        if task["state"] not in ACTIVE or task["lease_until"] <= now() or (
            task["deadline"] is not None and task["deadline"] <= now()
        ):
            raise Rejected(409, "lease_unavailable")
        return rule

    def tick(self, project, agent, body, mode):
        with self.db.pool.connection() as conn:
            task = self.worker_task(conn, project, agent, body)
            rule = self.guard(project, agent, task)
            if task["cancel_requested"]:
                return {"cancel_requested": True}
            if task["spec"]["limits"]["budget_cents"] > rule.max_budget_cents:
                raise Rejected(403, "workspace_or_budget_denied")
            if mode == "heartbeat" and task["state"] == "accepted":
                raise Rejected(409, "run_not_started")
            if mode == "start" and task["state"] == "accepted":
                conn.execute("""
                    UPDATE tasks SET state='running', deadline=clock_timestamp()+make_interval(secs=>%s),
                        updated_at=clock_timestamp() WHERE project=%s AND task_id=%s
                    """, (task["spec"]["limits"]["timeout_seconds"], project, body.task_id))
                record(conn, project, body.task_id, "agent/" + agent, "worker_started")
            if mode == "session":
                if task["state"] == "accepted" or task["session_id"] not in (None, body.session_id):
                    raise Rejected(409, "session_mismatch")
                conn.execute("UPDATE tasks SET session_id=%s WHERE project=%s AND task_id=%s",
                             (body.session_id, project, body.task_id))
            row = conn.execute("""
                UPDATE tasks SET lease_until=clock_timestamp()+interval '30 seconds'
                WHERE project=%s AND task_id=%s RETURNING lease_until, deadline
                """, (project, body.task_id)).fetchone()
            return {"cancel_requested": False, **row}

    def refresh_wait(self, conn, project, task_id):
        conn.execute("""
            UPDATE tasks SET state=CASE WHEN EXISTS (SELECT 1 FROM coordinator_operations
                WHERE project=%s AND task_id=%s AND status IN ('pending','approved') AND expires_at>clock_timestamp())
                THEN 'waiting_for_approval' ELSE 'running' END, updated_at=clock_timestamp()
            WHERE project=%s AND task_id=%s
            """, (project, task_id, project, task_id))

    def step(self, project, agent, body):
        op = body.operation
        with self.db.pool.connection() as conn:
            task = self.worker_task(conn, project, agent, body)
            rule = self.guard(project, agent, task)
            if task["cancel_requested"] or task["state"] == "accepted" or task["session_id"] != body.session_id:
                raise Rejected(409, "session_or_run_unavailable")
            row = self.operation(conn, project, body.task_id, body.operation_id)
            if row and row["fingerprint"] != op.fingerprint:
                raise Rejected(409, "operation_mismatch")
            if row is None:
                status = ("policy_denied" if not rule.permits(op)
                          else "issued" if op.tier == "preapproved" else "pending")
                conn.execute("""
                    INSERT INTO coordinator_operations
                        (project, task_id, operation_id, session_id, operation, fingerprint, tier, status, reason,
                         expires_at, consumed_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,
                            least(clock_timestamp()+interval '120 seconds',%s),
                            CASE WHEN %s='issued' THEN clock_timestamp() END)
                    """, (project, body.task_id, body.operation_id, body.session_id,
                          Jsonb(op.model_dump(mode="json")), op.fingerprint, op.tier, status,
                          {"policy_denied": "outside_workspace_policy", "issued": "owner_policy",
                           "pending": "operation_requires_decision"}[status], task["deadline"], status))
            elif row["status"] in ("pending", "approved") and row["expires_at"] <= now():
                status = "expired"
            elif row["status"] == "approved":
                status = ("policy_denied" if not rule.permits(op)
                          else "issued" if op.name in EXECUTABLE else "manual_only")
            else:
                if task["state"] == "waiting_for_approval":
                    self.refresh_wait(conn, project, body.task_id)
                return {"status": row["status"], "execute": False, "fingerprint": op.fingerprint}
            if row is not None:
                conn.execute("""
                    UPDATE coordinator_operations SET status=%s,
                        consumed_at=CASE WHEN %s IN ('issued','manual_only') THEN clock_timestamp() END
                    WHERE project=%s AND task_id=%s AND operation_id=%s
                    """, (status, status, project, body.task_id, body.operation_id))
            self.refresh_wait(conn, project, body.task_id)
            record(conn, project, body.task_id, "agent/" + agent, "operation_" + status)
            lease_seconds = max(0, (min(task["lease_until"], task["deadline"]) - now()).total_seconds())
            return {"status": status, "execute": status == "issued", "fingerprint": op.fingerprint,
                    "lease_seconds": lease_seconds}

    def finish(self, project, agent, body):
        self.maintenance_project(project)
        with self.db.pool.connection() as conn:
            task = self.worker_task(conn, project, agent, body)
            data = body.result.model_dump(mode="json")
            if task["cancel_requested"]:
                data["outcome"] = "cancelled"
            if task["state"] in FINISHED and task["result"] == data:
                return {"state": task["state"], "stored": True}
            rule = self.policy(project, task["workspace"])
            if not rule or rule.agent_id != agent:
                raise Rejected(403, "worker_workspace_denied")
            files = {*body.result.files, *(item.file for item in body.result.tests)}
            if body.result.report_file:
                files.add(body.result.report_file)
            if files - rule.files:
                raise Rejected(422, "result_file_outside_policy")
            if task["state"] in FINISHED:
                if "lease_expired" in (task["result"] or {}).get("blockers", []) and not task["late_result"]:
                    conn.execute("UPDATE tasks SET late_result=%s WHERE project=%s AND task_id=%s",
                                 (Jsonb(data), project, body.task_id))
                    record(conn, project, body.task_id, "agent/" + agent, "late_result_recorded")
                    return {"state": task["state"], "stored": True, "late": True}
                return {"state": task["state"], "stored": task["late_result"] == data}
            self.guard(project, agent, task)
            if data["outcome"] == "completed" and (not task["session_id"] or task["state"] != "running"):
                raise Rejected(409, "run_has_no_completed_session")
            if (data["outcome"] == "completed" and task["spec"]["limits"]["require_test"]
                    and (not data["tests"] or not all(test["passed"] for test in data["tests"]))):
                raise Rejected(409, "required_test_not_passed")
            conn.execute("""
                UPDATE tasks SET state=%s, result=%s, updated_at=clock_timestamp()
                WHERE project=%s AND task_id=%s
                """, (data["outcome"], Jsonb(data), project, body.task_id))
            conn.execute("""
                UPDATE coordinator_operations SET status='expired' WHERE project=%s AND task_id=%s
                    AND status IN ('pending','approved')
                """, (project, body.task_id))
            record(conn, project, body.task_id, "agent/" + agent, "worker_" + data["outcome"])
            return {"state": data["outcome"], "stored": True}

    def audit(self, project, after, limit):
        with self.db.pool.connection() as conn:
            rows = conn.execute("""
                SELECT seq, task_id, action, actor, created_at FROM task_actions WHERE project=%s AND seq>%s
                ORDER BY seq LIMIT %s
                """, (project, after, limit + 1)).fetchall()
        return page(rows, limit)
