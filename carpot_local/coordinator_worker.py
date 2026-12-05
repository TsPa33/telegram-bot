import argparse
import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path
from uuid import uuid4

from bridge_types.coordinator import Result, RunRef, SENSITIVE, Session, Step, TaskSpec
from .config import Config
from .coordinator_sdk import execute
from .coordinator_workspace import WorkerConfig, Workspace
from .worker import AgentHTTPError, Transport, atomic_text, worker_lock


class ManagedRun:
    def __init__(self, transport, ref, workspace, state):
        self.transport, self.ref, self.workspace, self.state = transport, ref, workspace, state
        self.session_id = uuid4()
        self.result = Result(outcome="failed")
        self.tool_lock = asyncio.Lock()
        self.stopped = False
        self.calls = 0

    async def post(self, name, body):
        return await asyncio.to_thread(self.transport.post, "coordinator/" + name, body.model_dump(mode="json"))

    def note(self, blocker):
        if blocker not in self.result.blockers:
            self.result.blockers.append(blocker)

    async def monitor(self):
        while True:
            await asyncio.sleep(3)
            if (self.state / "stop").exists():
                return "cancelled", None
            try:
                if (await self.post("heartbeat", self.ref))["cancel_requested"]:
                    return "cancelled", None
            except (OSError, AgentHTTPError, ValueError, KeyError):
                return "blocked", "connection_lost"

    async def operate(self, request):
        async with self.tool_lock:
            self.calls += 1
            if self.stopped or self.calls > 20:
                return {"error": "run_stopped_or_tool_limit"}
            try:
                op = await asyncio.to_thread(self.workspace.prepare, request.operation, request.target,
                                             request.content, request.manifest_sha256)
            except (OSError, ValueError, UnicodeError):
                self.note("policy_denied")
                return {"error": "workspace_policy_denied"}
            step = Step(**self.ref.model_dump(), session_id=self.session_id, operation_id=uuid4(), operation=op)
            while not self.stopped:
                sent_at = time.monotonic()
                try:
                    response = await self.post("step", step)
                except (OSError, AgentHTTPError, ValueError):
                    self.stopped = True
                    self.note("connection_lost")
                    return {"error": "authorization_unavailable"}
                if response.get("fingerprint") != op.fingerprint:
                    self.stopped = True
                    self.note("policy_denied")
                    return {"error": "operation_fingerprint_mismatch"}
                status = response.get("status")
                if status == "pending":
                    await asyncio.sleep(3)
                    continue
                if response.get("execute") is True and status == "issued" and not self.stopped:
                    permit_deadline = sent_at + min(5, response.get("lease_seconds", 0))

                    def still_allowed():
                        return (not self.stopped and not (self.state / "stop").exists()
                                and time.monotonic() < permit_deadline)

                    if not still_allowed():
                        self.note("connection_lost")
                        return {"error": "permit_arrived_too_late"}
                    # This is the single point that can apply a permitted workspace action.
                    # Run the bounded write inline so cancellation cannot leave an unsupervised thread writing.
                    try:
                        if op.name == "write_file":
                            return self.workspace.execute(op, request.content, self.result, still_allowed)
                        return await asyncio.to_thread(self.workspace.execute, op, request.content, self.result, still_allowed)
                    except (OSError, ValueError, UnicodeError):
                        self.note("workspace_changed")
                        return {"error": "workspace_action_failed"}
                self.note({"denied": "approval_denied", "expired": "approval_expired",
                           "manual_only": "manual_operation"}.get(status, "policy_denied"))
                return {"error": status or "not_authorized"}
            return {"error": "run_stopped"}

    async def run(self, spec, api_key, model, executor=execute):
        if SENSITIVE.search(spec.description) or SENSITIVE.search(spec.expected_result):
            self.result.outcome = "blocked"
            self.note("policy_denied")
            return self.result
        try:
            await asyncio.to_thread(self.workspace.check_root)
        except (ValueError, OSError):
            self.result.outcome = "blocked"
            self.note("workspace_changed")
            return self.result
        try:
            launched = await self.post("start", self.ref)
            if launched["cancel_requested"]:
                self.result.outcome = "cancelled"
                return self.result
            session = Session(**self.ref.model_dump(), session_id=self.session_id)
            if (await self.post("session", session))["cancel_requested"] or (self.state / "stop").exists():
                self.result.outcome = "cancelled"
                return self.result
        except (OSError, AgentHTTPError, ValueError, KeyError):
            self.result.outcome = "blocked"
            self.note("connection_lost")
            return self.result

        watcher = asyncio.create_task(self.monitor())
        agent = asyncio.create_task(executor(self, self.workspace, spec, api_key, model))
        try:
            async with asyncio.timeout(spec.limits.timeout_seconds):
                done, _ = await asyncio.wait((watcher, agent), return_when=asyncio.FIRST_COMPLETED)
                if watcher in done:
                    self.result.outcome, issue = watcher.result()
                    if issue:
                        self.note(issue)
                elif not agent.result():
                    self.note("sdk_error")
                elif self.stopped or any(issue in self.result.blockers for issue in (
                    "connection_lost", "workspace_changed", "manual_operation", "approval_expired", "approval_denied",
                )):
                    self.result.outcome = "blocked"
                elif spec.limits.require_test and not self.result.tests:
                    self.note("required_test_missing")
                elif any(not test.passed for test in self.result.tests):
                    self.note("test_failed")
                else:
                    self.result.outcome = "completed"
        except TimeoutError:
            self.note("timeout")
        except Exception:
            # SDK errors and provider messages may contain sensitive inputs.
            self.note("sdk_error")
        finally:
            self.stopped = True
            watcher.cancel()
            agent.cancel()
            await asyncio.gather(watcher, agent, return_exceptions=True)
        return Result.model_validate(self.result.model_dump())


def deliver(transport, journal, payload):
    if "result" not in payload:
        payload["result"] = Result(outcome="blocked", blockers=["worker_restarted"]).model_dump(mode="json")
        atomic_text(journal, json.dumps(payload) + "\n")
    receipt = transport.post("coordinator/finish", payload["run"] | {"result": payload["result"]})
    if receipt.get("state") not in ("completed", "blocked", "failed", "cancelled"):
        raise ValueError("invalid finish receipt")
    journal.unlink()


def worker(state, bridge_config, config, secret, api_key, *, once=False):
    journal = state / "active-run.json"
    binding = [bridge_config.project, bridge_config.agent_id, bridge_config.url]
    transport = Transport(bridge_config, secret, response_limit=65536, timeout=5)
    instance = str(uuid4())
    with worker_lock(state):
        (state / "stop").unlink(missing_ok=True)
        while not (state / "stop").exists():
            try:
                if journal.exists():
                    payload = json.loads(journal.read_text(encoding="utf-8"))
                    if payload.get("binding") != binding:
                        raise ValueError("coordinator state belongs to a different agent")
                    deliver(transport, journal, payload)
                offered = transport.post("coordinator/claim", {"instance_id": instance, "workspaces": sorted(config.workspaces)})
                if task := offered.get("task"):
                    ref = RunRef(task_id=task["task_id"], run_id=task["run_id"], instance_id=instance)
                    payload = {"binding": binding, "run": ref.model_dump(mode="json")}
                    atomic_text(journal, json.dumps(payload) + "\n")
                    spec = TaskSpec.model_validate(task["spec"])
                    workspace = Workspace(state, spec.workspace, config)
                    result = asyncio.run(ManagedRun(transport, ref, workspace, state).run(spec, api_key, config.model))
                    payload["result"] = result.model_dump(mode="json")
                    atomic_text(journal, json.dumps(payload) + "\n")
                    deliver(transport, journal, payload)
                if once:
                    return
                time.sleep(3)
            except (OSError, AgentHTTPError) as exc:
                print(f"Coordinator will retry ({exc.code if isinstance(exc, AgentHTTPError) else 'transport'}).",
                      file=sys.stderr, flush=True)
                if once:
                    raise
                time.sleep(5)


def main():
    parser = argparse.ArgumentParser(description="Optional CarPot Coordinator worker")
    parser.add_argument("--bridge-state", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    state = args.state.absolute()
    try:
        config = WorkerConfig.load(state)
        if not config.enabled:
            print("Coordinator is disabled.")
            return 0
        bridge_cfg = Config.read(args.bridge_state)
        key = os.environ.pop("CARPOT_BRIDGE_KEY", "")
        api_key = os.environ.pop("CARPOT_ANTHROPIC_KEY", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", key) or not api_key:
            raise ValueError("DPAPI credentials are required")
        if os.environ.get("CLAUDE_CONFIG_DIR"):
            raise ValueError("alternate Claude profiles are unavailable for the worker")
        safe_environment = {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE", "APPDATA",
                            "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "COMSPEC", "PATHEXT"}
        for name in set(os.environ):
            if name.upper() not in safe_environment:
                del os.environ[name]
        worker(state, bridge_cfg, config, key, api_key, once=args.once)
    except (OSError, ValueError, AgentHTTPError, KeyError, KeyboardInterrupt):
        print("Coordinator stopped. Check local configuration and the task state.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
