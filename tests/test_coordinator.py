from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg

from bridge_types.coordinator import Operation
from conftest import HEADERS, ORIGIN
from test_api import send

ENDPOINT = "/mcp/coordinator"
BRANCH = "feature/coordinator-smoke"


def auth(bridge, *, sub="coord", client="coord-app", scopes="bridge:coordinate", audience=ORIGIN + ENDPOINT):
    return bridge.token(sub=sub, client=client, scopes=scopes, aud=audience)


def tool(bridge, name, project="carpot", *, raw=False, **arguments):
    response = bridge.mcp("tools/call", {"name": name, "arguments": {"project": project, **arguments}},
                          token=auth(bridge), path=ENDPOINT)
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    if raw:
        return result
    assert result.get("isError") is not True, result
    return result["structuredContent"]


def specification(**changes):
    return {"idempotency_key": str(uuid4()), "workspace": "smoke", "title": "Coordinator smoke",
            "description": "Validate the approved JSON fixture", "expected_result": "One passing fixture test", **changes}


def worker(bridge, name, body, *, status=200, **auth_options):
    response = send(bridge, "coordinator/" + name, body, **auth_options)
    assert response.status_code == status, response.text
    return response.json()


def claim(bridge, instance=None, **kwargs):
    instance = instance or str(uuid4())
    offer = worker(bridge, "claim", {"instance_id": instance, "workspaces": ["smoke"]}, **kwargs)["task"]
    return {k: offer[k] for k in ("task_id", "run_id")} | {"instance_id": instance} if offer else None


def step(bridge, ref, session, op, opid=None, **kwargs):
    return worker(bridge, "step", ref | {"session_id": session, "operation_id": opid or str(uuid4()),
                                       "operation": op.model_dump(mode="json")}, **kwargs)


def test_separate_coordinator_client_audience_scope_and_role(bridge):
    reads = bridge.mcp("tools/list").json()["result"]["tools"]
    assert len(reads) == 11 and all(t["annotations"]["readOnlyHint"] for t in reads)
    unauth = bridge.client.post(ENDPOINT, json={}, headers=HEADERS)
    assert unauth.status_code == 401 and 'scope="bridge:coordinate"' in unauth.headers["www-authenticate"]
    meta = bridge.client.get("/.well-known/oauth-protected-resource/mcp/coordinator").json()
    assert meta["resource"] == ORIGIN + ENDPOINT and meta["scopes_supported"] == ["bridge:coordinate"]
    for token, status in (
        (bridge.token(), 401),
        (auth(bridge, client="chatgpt"), 403),
        (auth(bridge, sub="reader", scopes="bridge:read"), 403),
        (auth(bridge, client="manage"), 403),
        (auth(bridge, audience=ORIGIN + "/mcp"), 401),
    ):
        assert bridge.mcp("tools/list", token=token, path=ENDPOINT).status_code == status
    names = bridge.mcp("tools/list", token=auth(bridge), path=ENDPOINT).json()["result"]["tools"]
    assert len(names) == 9 and any(t["name"] == "respond_to_approval" for t in names)
    reader = bridge.mcp("tools/call", {"name": "create_task", "arguments": {"project": "carpot", "task": specification()}},
                        token=auth(bridge, sub="reader"), path=ENDPOINT)
    assert reader.json()["result"]["isError"]
    assert tool(bridge, "list_tasks", project="other", raw=True)["isError"]


def test_claim_idempotence_priority_recovery_and_cancel(bridge):
    spec = specification(priority=90)
    expected = tool(bridge, "create_task", task=spec)["task_id"]
    assert tool(bridge, "create_task", task=spec)["task_id"] == expected
    assert tool(bridge, "create_task", task=spec | {"title": "Changed"}, raw=True)["isError"]
    assert tool(bridge, "create_task", task=specification(workspace="private"), raw=True)["isError"]
    assert tool(bridge, "create_task", task=specification(description="token='private-value'"), raw=True)["isError"]
    other = tool(bridge, "create_task", task=specification(priority=10))["task_id"]
    with ThreadPoolExecutor(max_workers=3) as pool:
        refs = list(pool.map(lambda _: claim(bridge), range(3)))
    ref, = [item for item in refs if item]
    assert ref["task_id"] == expected
    assert claim(bridge, ref["instance_id"]) == ref
    worker(bridge, "start", ref)
    assert claim(bridge, ref["instance_id"]) is None
    assert tool(bridge, "cancel_task", task_id=expected)["cancel_requested"]
    assert worker(bridge, "heartbeat", ref)["cancel_requested"]
    assert worker(bridge, "finish", ref | {"result": {"outcome": "blocked"}})["state"] == "cancelled"
    assert claim(bridge)["task_id"] == other
    assert tool(bridge, "get_task", task_id=expected)["task"]["state"] == "cancelled"
    assert tool(bridge, "get_coordinator_audit")["items"]


def test_exact_one_time_approval_expiry_and_owner_gate(bridge):
    task = tool(bridge, "create_task", task=specification())["task_id"]
    ref = claim(bridge)
    worker(bridge, "start", ref)
    sess = str(uuid4())
    worker(bridge, "session", ref | {"session_id": sess})
    assert worker(bridge, "session", ref | {"session_id": str(uuid4())}, status=409)["detail"] == "session_mismatch"
    unknown = step(bridge, ref, sess, Operation(name="read_file", target="secrets.txt"))
    assert unknown["status"] == "policy_denied" and not unknown["execute"]
    fixture = Operation(name="run_test", target="fixture.json")
    fixture_call = str(uuid4())
    assert step(bridge, ref, sess, fixture, fixture_call)["execute"]
    assert not step(bridge, ref, sess, fixture, fixture_call)["execute"]

    edit = Operation(name="write_file", target="report.md", before_sha256="0" * 64, content_sha256="a" * 64)
    opid = str(uuid4())
    assert step(bridge, ref, sess, edit, opid)["status"] == "pending"
    assert tool(bridge, "get_task", task_id=task)["task"]["state"] == "waiting_for_approval"
    row = tool(bridge, "get_pending_approvals", task_id=task)["items"][0]
    assert row["session_id"] == sess and row["tier"] == "coordinator" and row["fingerprint"] == edit.fingerprint
    approve = {"task_id": task, "operation_id": opid, "decision": {"decision": "approve",
                                                                     "fingerprint": edit.fingerprint}}
    assert tool(bridge, "respond_to_approval", **(approve | {"decision": {"decision": "approve", "fingerprint": "f"*64}}),
                raw=True)["isError"]
    assert tool(bridge, "respond_to_approval", **approve)["status"] == "approved"
    changed = edit.model_copy(update={"content_sha256": "b"*64})
    assert step(bridge, ref, sess, changed, opid, status=409)["detail"] == "operation_mismatch"
    with ThreadPoolExecutor(max_workers=3) as pool:
        permits = list(pool.map(lambda _: step(bridge, ref, sess, edit, opid), range(3)))
    assert sum(item["execute"] for item in permits) == 1
    assert tool(bridge, "respond_to_approval", **approve, raw=True)["isError"]

    timed_id = str(uuid4())
    step(bridge, ref, sess, edit, timed_id)
    with psycopg.connect(bridge.dsn) as conn:
        conn.execute("UPDATE coordinator_operations SET expires_at=now()-interval '1 second' WHERE operation_id=%s",
                     (timed_id,))
    assert tool(bridge, "respond_to_approval", **(approve | {"operation_id": timed_id}), raw=True)["isError"]
    assert step(bridge, ref, sess, edit, timed_id)["status"] == "expired"

    manual_id = str(uuid4())
    manual = Operation(name="production_deploy", target="synthetic-release", manifest_sha256="c"*64)
    assert step(bridge, ref, sess, manual, manual_id)["status"] == "pending"
    decision = {"decision": "approve", "fingerprint": manual.fingerprint}
    args = {"task_id": task, "operation_id": manual_id, "decision": decision}
    assert tool(bridge, "respond_to_approval", **args, raw=True)["isError"]
    url = f"/v1/owner/coordinator/carpot/tasks/{task}/approvals/{manual_id}"
    coordinator = {"Authorization": "Bearer " + bridge.token(sub="coord", client="manage", scopes="bridge:admin", aud=ORIGIN + ENDPOINT)}
    owner = {"Authorization": "Bearer " + bridge.token(sub="owner", client="manage", scopes="bridge:admin", aud=ORIGIN + ENDPOINT)}
    assert bridge.client.post(url, json=decision, headers=coordinator).status_code == 403
    assert bridge.client.post(url, json=decision, headers=owner).json()["status"] == "approved"
    manual_result = step(bridge, ref, sess, manual, manual_id)
    assert manual_result["status"] == "manual_only" and not manual_result["execute"]
    result = {"outcome": "blocked", "blockers": ["manual_operation"], "tests": [
        {"file": "fixture.json", "passed": True},
    ], "files": ["report.md"]}
    assert worker(bridge, "finish", ref | {"result": result})["stored"]
    assert worker(bridge, "finish", ref | {"result": result})["stored"]
    report = tool(bridge, "get_task_result", task_id=task)
    assert report["state"] == "blocked" and report["result"]["tests"][0]["passed"]
    assert len(tool(bridge, "get_task", task_id=task)["operations"]["items"]) == 5


def test_expired_lease_never_reexecutes_and_late_report_is_visible(bridge):
    task = tool(bridge, "create_task", task=specification())["task_id"]
    ref = claim(bridge)
    worker(bridge, "start", ref)
    with psycopg.connect(bridge.dsn) as conn:
        conn.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE task_id=%s", (task,))
    assert worker(bridge, "heartbeat", ref, status=409)["detail"] == "lease_unavailable"
    assert claim(bridge) is None
    result = {"outcome": "blocked", "blockers": ["connection_lost"]}
    late = worker(bridge, "finish", ref | {"result": result})
    assert late == {"state": "blocked", "stored": True, "late": True}
    report = tool(bridge, "get_task_result", task_id=task)
    assert report["result"]["blockers"] == ["lease_expired"]
    assert report["late_result"]["blockers"] == ["connection_lost"]
    retry = tool(bridge, "create_task", task=specification(retry_of=task))
    assert retry["task_id"] != task and claim(bridge)["task_id"] == retry["task_id"]
    assert tool(bridge, "create_task", task=specification(retry_of=task), raw=True)["isError"]


def test_v01_database_upgrade_preserves_legacy_queue(bridge):
    from importlib.resources import files

    from psycopg import sql

    from bridge_server.db import Database

    # Use a separate schema in this disposable database to install exactly the old migration.
    schema = "legacy_" + uuid4().hex
    with psycopg.connect(bridge.dsn) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(schema)))
        conn.execute(files("bridge_server").joinpath("migrations/001_initial.sql").read_text())
        conn.execute("CREATE TABLE bridge_schema (name text PRIMARY KEY)")
        conn.execute("INSERT INTO bridge_schema VALUES ('001_initial.sql')")
        legacy = uuid4()
        conn.execute("INSERT INTO tasks (project, task_id, title, created_by) VALUES ('carpot', %s, 'Legacy', 'old')",
                     (legacy,))
        conn.execute("""
            INSERT INTO task_actions (project, task_id, action_id, actor, action, instruction)
            VALUES ('carpot', %s, %s, 'old', 'append_task_instruction', 'Legacy feedback')
            """, (legacy, uuid4()))
    db = Database(bridge.dsn)
    db.pool.kwargs["options"] += f" -c search_path={schema}"
    db.pool.open(wait=True)
    try:
        db.migrate()
        db.migrate()
        with db.pool.connection() as conn:
            assert conn.execute("SELECT state,workspace,title FROM tasks").fetchone() == {
                "state": "queued", "workspace": None, "title": "Legacy",
            }
            assert conn.execute("SELECT instruction FROM task_actions").fetchone()["instruction"] == "Legacy feedback"
            assert conn.execute("SELECT count(*) AS count FROM coordinator_operations").fetchone()["count"] == 0
    finally:
        db.pool.close()
