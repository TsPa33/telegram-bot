import os
import re
import subprocess
from pathlib import Path
from typing import get_args
from uuid import UUID, uuid4, uuid5

from bridge_types import Event, EventData, Kind, Tool

HOOKS = {
    "SessionStart": Kind.SESSION_START,
    "SessionEnd": Kind.SESSION_END,
    "UserPromptSubmit": Kind.TURN_START,
    "Stop": Kind.TURN_STOP,
    "StopFailure": Kind.TURN_FAILURE,
    "PermissionRequest": Kind.PERMISSION_REQUEST,
    "PermissionDenied": Kind.PERMISSION_DENIED,
    "PostToolUse": Kind.TOOL_OK,
    "PostToolUseFailure": Kind.TOOL_ERROR,
    "TaskCreated": Kind.TASK_CREATED,
    "TaskCompleted": Kind.TASK_COMPLETION_REQUESTED,
}
TRACKED_TOOLS = get_args(Tool)
SUITES = {"pytest": "pytest", "python -m pytest": "pytest", "py -m pytest": "pytest",
          "npm test": "npm_test", "pnpm test": "pnpm_test", "npm run lint": "npm_lint"}
SESSION_NAMESPACE = UUID("a23d4d44-0e71-4d6f-9c87-115a43261ff5")
SESSION_PATTERN = re.compile(r"[A-Za-z0-9_-]{6,100}")
STOP_ERRORS = ("rate_limit", "authentication_failed", "oauth_org_not_allowed", "account_on_hold",
               "billing_error", "invalid_request", "model_not_found", "server_error",
               "max_output_tokens", "cloud_credential_error")
MAX_HOOK_INPUT = 4 * 1024 * 1024


def local_commit(config, root):
    program = config.git_executable
    if program is None or not program.is_file() or not (root / ".git").exists():
        return None
    env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0")
    try:
        result = subprocess.run([str(program), "-C", str(root), "rev-parse", "--verify", "HEAD"],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                check=True, timeout=1.25, shell=False)
    except (OSError, subprocess.SubprocessError):
        return None
    sha = result.stdout.decode("ascii", errors="replace").strip()
    return sha if re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", sha) else None


def approved_file(config, root, cwd, raw):
    if not isinstance(raw, str) or not raw or len(raw) > 2048:
        return None
    path = (Path(cwd) / raw).resolve()
    if not path.is_relative_to(root):
        return None
    relative = os.path.normcase(path.relative_to(root).as_posix())
    return next((name for name in config.allowed_files if os.path.normcase(name) == relative), None)


def normalize(config, payload, observed_at):
    if not isinstance(payload, dict):
        return None
    name, session, cwd = (payload.get(key) for key in ("hook_event_name", "session_id", "cwd"))
    if not isinstance(name, str) or name not in HOOKS or not isinstance(session, str) or not SESSION_PATTERN.fullmatch(session):
        return None
    root = config.root_for(cwd)
    if root is None:
        return None
    kind = HOOKS[name]
    data = {}
    if kind == Kind.SESSION_START:
        source = payload.get("source")
        data["reason"] = source if source in ("startup", "resume", "clear", "compact") else "other"
    if kind in (Kind.PERMISSION_REQUEST, Kind.PERMISSION_DENIED, Kind.TOOL_OK, Kind.TOOL_ERROR):
        tool = payload.get("tool_name")
        data["tool"] = tool if tool in TRACKED_TOOLS else "Other"
        inputs = payload.get("tool_input")
        if isinstance(inputs, dict):
            if kind in (Kind.TOOL_OK, Kind.TOOL_ERROR) and tool in ("Bash", "PowerShell"):
                command = inputs.get("command")
                if isinstance(command, str):
                    data["suite"] = SUITES.get(command.strip())
            if kind == Kind.TOOL_OK and tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
                data["file"] = approved_file(config, root, cwd, inputs.get("file_path") or inputs.get("notebook_path"))
    if kind == Kind.TURN_FAILURE:
        error = payload.get("error")
        data["error_code"] = error if error in STOP_ERRORS else "unknown"
    if kind == Kind.TOOL_ERROR and payload.get("is_interrupt") is True:
        data["error_code"] = "interrupted"
    if kind == Kind.TURN_STOP:
        data["commit"] = local_commit(config, root)
    return Event(id=uuid4(), session_id=uuid5(SESSION_NAMESPACE, config.agent_id + ":" + session),
                 occurred_at=observed_at, kind=kind, data=EventData(**data))


def windows_parent():
    if os.name != "nt":
        return None
    import psutil

    try:
        for process in psutil.Process().parents():
            try:
                if Path(process.exe()).name.casefold() == "claude.exe":
                    return (process.pid, process.create_time())
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except psutil.Error:
        pass
    return None


def windows_process(row):
    if os.name != "nt":
        return "unknown"
    import psutil

    try:
        process = psutil.Process(row["pid"])
        if process.create_time() != row["created"]:
            return "exited"
        return "alive" if Path(process.exe()).name.casefold() == "claude.exe" else "unknown"
    except psutil.NoSuchProcess:
        return "exited"
    except psutil.Error:
        return "unknown"
