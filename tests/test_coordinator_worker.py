import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from bridge_types.coordinator import Result, RunRef, TaskSpec
from carpot_local.coordinator_sdk import ToolInput, sdk_options
from carpot_local.coordinator_worker import ManagedRun, deliver
from carpot_local.coordinator_workspace import WorkerConfig, Workspace
from carpot_local.worker import AgentHTTPError
from test_api import send
from test_coordinator import BRANCH, claim, specification, tool


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    git_program = shutil.which("git")
    if not git_program:
        pytest.skip("Git is required by the coordinator worker")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    root = tmp_path / "workspaces" / "smoke"
    root.mkdir(parents=True)

    def git(*args):
        subprocess.run([git_program, "-C", str(root), *args], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    git("init", "--initial-branch", BRANCH)
    (root / "fixture.json").write_bytes(b'{"bridge_version":2,"smoke":true}\n')
    (root / "report.md").write_text("Placeholder\n", encoding="utf-8")
    git("add", "fixture.json", "report.md")
    git("-c", "user.name=Synthetic", "-c", "user.email=test@example.invalid", "commit", "-m", "Fixture")
    config = WorkerConfig(git_executable=Path(git_program), model="claude-synthetic",
                          workspaces={"smoke": {
                              "branch": BRANCH, "files": ["fixture.json", "report.md"],
                              "operations": ["read_file", "run_test", "write_file", "git_log"],
                          }})
    return Workspace(tmp_path, "smoke", config)


class Transport:
    def __init__(self, bridge):
        self.bridge = bridge

    def post(self, route, value):
        response = send(self.bridge, route, value)
        if response.status_code != 200:
            raise AgentHTTPError(response.status_code, response.json().get("detail", ""))
        return response.json()


def test_worker_applies_single_approved_edit_and_reports(bridge, workspace):
    spec = specification()
    task_id = tool(bridge, "create_task", task=spec)["task_id"]
    ref = RunRef.model_validate(claim(bridge))
    transport = Transport(bridge)
    replacement = "Coordinator fixture verified.\n"

    async def fake_model(run, selected, typed_spec, key, model):
        denied = await run.operate(ToolInput(operation="read_file", target="credentials.txt"))
        assert denied["error"] == "workspace_policy_denied"
        observed = await run.operate(ToolInput(operation="git_log", target=BRANCH))
        assert len(observed["commits"][0]) == 40
        assert (await run.operate(ToolInput(operation="run_test", target="fixture.json")))["passed"]
        pending = asyncio.create_task(run.operate(ToolInput(
            operation="write_file", target="report.md", content=replacement)))
        for _ in range(50):
            rows = await asyncio.to_thread(tool, bridge, "get_pending_approvals", task_id=task_id)
            if rows["items"]:
                break
            await asyncio.sleep(0.05)
        approval, = rows["items"]
        assert "replacement" not in approval["operation"]
        assert (selected.root / "report.md").read_text() == "Placeholder\n"
        await asyncio.to_thread(tool, bridge, "respond_to_approval", task_id=task_id,
                                operation_id=approval["operation_id"],
                                decision={"decision": "approve", "fingerprint": approval["fingerprint"]})
        assert (await pending)["written"]
        return True

    run = ManagedRun(transport, ref, workspace, workspace.state)
    result = asyncio.run(run.run(TaskSpec.model_validate(spec), "synthetic", "claude-synthetic", fake_model))
    assert result.outcome == "completed" and result.files == ["report.md"]
    assert result.blockers == ["policy_denied"]
    assert (workspace.root / "report.md").read_bytes() == replacement.encode()
    journal = workspace.state / "active-run.json"
    payload = {"run": ref.model_dump(mode="json"), "result": result.model_dump(mode="json")}
    journal.write_text(json.dumps(payload))
    deliver(transport, journal, payload)
    assert not journal.exists()
    assert tool(bridge, "get_task_result", task_id=task_id)["result"]["tests"][0]["passed"]


def test_disconnect_rejects_write_and_persists_result_for_retry(bridge, workspace):
    spec = specification()
    task_id = tool(bridge, "create_task", task=spec)["task_id"]
    ref = RunRef.model_validate(claim(bridge))

    class OfflineSteps(Transport):
        def post(self, route, value):
            if route.endswith(("/step", "/finish")):
                raise TimeoutError()
            return super().post(route, value)

    async def fake_model(run, *_):
        request = ToolInput(operation="write_file", target="report.md", content="Unsent replacement")
        assert (await run.operate(request))["error"] == "authorization_unavailable"
        return True

    offline = OfflineSteps(bridge)
    run = ManagedRun(offline, ref, workspace, workspace.state)
    result = asyncio.run(run.run(TaskSpec.model_validate(spec), "synthetic", "claude-synthetic", fake_model))
    assert result.outcome == "blocked" and "connection_lost" in result.blockers
    assert (workspace.root / "report.md").read_text() == "Placeholder\n"
    journal = workspace.state / "active-run.json"
    payload = {"run": ref.model_dump(mode="json"), "result": result.model_dump(mode="json")}
    journal.write_text(json.dumps(payload))
    with pytest.raises(TimeoutError):
        deliver(offline, journal, payload)
    assert journal.exists()
    deliver(Transport(bridge), journal, json.loads(journal.read_text()))
    assert tool(bridge, "get_task_result", task_id=task_id)["state"] == "blocked"
    assert claim(bridge) is None


def test_workspace_refuses_existing_protection_and_links(workspace):
    config = workspace.root / ".claude" / "settings.json"
    config.parent.mkdir()
    config.write_text('{"permissions":{"deny":["Bash"]}}')
    with pytest.raises(ValueError, match="existing Claude"):
        workspace.check_root()
    config.unlink()
    target = workspace.root / "report.md"
    target.unlink()
    target.symlink_to(workspace.root / "fixture.json")
    with pytest.raises(ValueError, match="linked"):
        workspace.prepare("write_file", "report.md", "Replacement")


def test_workspace_rechecks_approved_bytes_and_lease(workspace):
    operation = workspace.prepare("write_file", "report.md", "Approved\n")
    with pytest.raises(ValueError, match="expired"):
        workspace.execute(operation, "Approved\n", Result(outcome="failed"), lambda: False)
    with pytest.raises(ValueError, match="no longer matches"):
        workspace.execute(operation, "Other\n", Result(outcome="failed"), lambda: True)
    (workspace.root / "report.md").write_bytes(b"Concurrent change\n")
    with pytest.raises(ValueError, match="no longer matches"):
        workspace.execute(operation, "Approved\n", Result(outcome="failed"), lambda: True)
    assert (workspace.root / "report.md").read_bytes() == b"Concurrent change\n"


def test_sdk_uses_closed_tool_surface_and_nonpersistent_session(workspace):
    sdk = pytest.importorskip("claude_agent_sdk")
    from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

    run = ManagedRun(None, RunRef(task_id=uuid4(), run_id=uuid4(), instance_id=uuid4()),
                     workspace, workspace.state)
    options = sdk_options(run, workspace, TaskSpec.model_validate(specification()),
                          "synthetic", "claude-synthetic", sdk.create_sdk_mcp_server("carpot"))
    transport = SubprocessCLITransport("example", options)
    transport._cli_path = "claude"
    cmd = transport._build_command()
    assert "--tools=" in cmd and "--setting-sources=" in cmd
    assert "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd
    assert not any(part.startswith("--resume") for part in cmd)
    assert f"--session-id={run.session_id}" in cmd
    assert asyncio.run(options.can_use_tool("Bash", {}, None)).behavior == "deny"
    assert asyncio.run(options.can_use_tool("mcp__carpot__operate", {}, None)).behavior == "allow"


def test_bundled_claude_cli_uses_a_local_synthetic_provider(workspace, monkeypatch):
    pytest.importorskip("claude_agent_sdk")
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from carpot_local import coordinator_sdk

    seen_tools = []
    requests = []

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if not self.path.startswith("/v1/messages"):
                self.send_error(404)
                return
            requests.append(body)
            seen_tools.extend(tool["name"] for tool in body["tools"])
            call = len(requests)
            name = "mcp__carpot__operate" if call == 1 else "StructuredOutput"
            arguments = {"operation": "run_test", "target": "fixture.json"} if call == 1 else {"report_file": None}
            frames = [
                {"type": "message_start", "message": {
                    "id": f"msg_{call}", "type": "message", "role": "assistant", "content": [],
                    "model": body["model"], "stop_reason": None, "stop_sequence": None,
                    "usage": {"input_tokens": 10, "output_tokens": 1},
                }},
                {"type": "content_block_start", "index": 0,
                 "content_block": {"type": "tool_use", "id": f"toolu_{call}", "name": name, "input": {}}},
                {"type": "content_block_delta", "index": 0,
                 "delta": {"type": "input_json_delta", "partial_json": json.dumps(arguments)}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                 "usage": {"output_tokens": 10}},
                {"type": "message_stop"},
            ]
            stream = "".join("event: " + frame["type"] + "\ndata: " + json.dumps(frame) + "\n\n" for frame in frames)
            wire = stream.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(wire)))
            self.end_headers()
            self.wfile.write(wire)

        def log_message(self, *_):
            pass

    provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    thread = Thread(target=provider.serve_forever, daemon=True)
    thread.start()
    original = coordinator_sdk.sdk_options

    def local_options(*args):
        opts = original(*args)
        opts.env["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{provider.server_port}"
        opts.env["NO_PROXY"] = "127.0.0.1,localhost"
        return opts

    monkeypatch.setattr(coordinator_sdk, "sdk_options", local_options)

    class Run:
        session_id = uuid4()
        stopped = False
        result = Result(outcome="failed")

        async def operate(self, request):
            op = workspace.prepare(request.operation, request.target, request.content)
            return workspace.execute(op, request.content, self.result, lambda: True)

    run = Run()

    async def execute_local():
        async with asyncio.timeout(25):
            return await coordinator_sdk.execute(run, workspace, TaskSpec.model_validate(specification()),
                                                "synthetic-test-key", "claude-haiku-4-5")

    try:
        assert asyncio.run(execute_local())
    finally:
        provider.shutdown()
        provider.server_close()
        thread.join()
    assert run.result.tests[0].passed
    assert set(seen_tools) == {"StructuredOutput", "mcp__carpot__operate"}
