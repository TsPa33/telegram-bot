import json
import os
import re
import stat
import subprocess
import threading
import urllib.error
import urllib.request
from hashlib import sha256
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import Field, StringConstraints, model_validator

from bridge_types import SafePath, Slug, StrictModel
from bridge_types.coordinator import Branch, Digest, EXECUTABLE, Operation, OperationName, Policy, SENSITIVE, TestEvidence
from .worker import NoRedirect, atomic_bytes

MAX_FILE_BYTES = 8192



class WorkspaceConfig(StrictModel):
    branch: Branch
    files: frozenset[SafePath] = Field(default_factory=frozenset)
    operations: frozenset[OperationName] = Field(default_factory=frozenset)
    probes: dict[Slug, str] = Field(default_factory=dict)
    manual_targets: dict[OperationName, frozenset[Slug]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_surfaces(self):
        for url in self.probes.values():
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
                raise ValueError("probe requires a fixed HTTPS URL")
            if parsed.query:
                raise ValueError("probe URL cannot carry query parameters")
        for name in self.files:
            if any(Path(part).is_reserved() or part.endswith(".") or part.lower() in {
                "secrets", "credentials", "node_modules", "customer-data"
            } for part in name.split("/")):
                raise ValueError("file is outside workspace collection policy")
        return self


class WorkerConfig(StrictModel):
    enabled: bool = False
    model: Annotated[str, StringConstraints(pattern=r"^claude-[a-z0-9-]{3,80}$")]
    git_executable: Path
    workspaces: dict[Slug, WorkspaceConfig] = Field(min_length=1, max_length=30)

    @classmethod
    def load(cls, state):
        config = cls.model_validate_json((state / "coordinator.json").read_text(encoding="utf-8-sig"))
        if not config.git_executable.is_absolute() or not config.git_executable.is_file():
            raise ValueError("a trusted installed Git executable is required")
        return config


def safe_entry(path):
    entry = path.lstat()
    if stat.S_ISLNK(entry.st_mode) or (
        getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("linked workspace entry")
    return entry


class Workspace:
    def __init__(self, state, alias, config):
        self.state, self.alias = state, alias
        self.root = state / "workspaces" / alias
        self.policy = config.workspaces[alias]
        self.git = config.git_executable
        self.rules = Policy(agent_id="local", branch=self.policy.branch, files=self.policy.files,
                            operations=self.policy.operations, probes=frozenset(self.policy.probes),
                            manual_targets=self.policy.manual_targets)

    def check_root(self):
        for directory in (*reversed(self.root.parents), self.root):
            if not stat.S_ISDIR(safe_entry(directory).st_mode):
                raise ValueError("invalid workspace root")
            self.check_settings(directory)
        self.check_settings(Path.home())
        if os.environ.get("CLAUDE_CONFIG_DIR"):
            raise ValueError("alternate Claude profile is out of policy")
        if not stat.S_ISDIR(safe_entry(self.root / ".git").st_mode):
            raise ValueError("dedicated Git clone required")
        config = self.git_run("config", "--local", "--no-includes", "--null", "--name-only", "--list")
        if any(name.casefold().startswith(("include", "filter.", "core.fsmonitor", "diff.external",
                                           "extensions.worktreeconfig", "core.hookspath", "core.worktree"))
               for name in config.split("\0")):
            raise ValueError("external Git helpers or repository policy require a different workspace")
        if self.git_run("symbolic-ref", "--quiet", "--short", "HEAD").strip() != self.policy.branch:
            raise ValueError("workspace branch changed")

    @staticmethod
    def check_settings(directory):
        candidates = (directory / ".claude" / "settings.json", directory / ".claude" / "settings.local.json",
                      directory / ".mcp.json")
        if any(path.exists() or path.is_symlink() for path in candidates):
            raise ValueError("workspace or profile has an existing Claude configuration")

    def git_run(self, *args):
        env = {key: value for key, value in os.environ.items()
               if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_PAGER="cat")
        # Keep stdout bounded even for a repository with a large worktree.
        with subprocess.Popen([str(self.git), "-C", str(self.root), "--no-pager", *args],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL, shell=False) as proc:
            timer = threading.Timer(3, proc.kill)
            timer.start()
            try:
                data = proc.stdout.read(65_537)
                if len(data) > 65_536:
                    proc.kill()
                    raise ValueError("git output too large")
                if proc.wait(timeout=3):
                    raise ValueError("git observation unavailable")
            finally:
                timer.cancel()
        return data.decode("utf-8", errors="replace")

    def file(self, name):
        if name not in self.policy.files:
            raise ValueError("file outside workspace policy")
        path = self.root
        for part in name.split("/"):
            path /= part
            entry = safe_entry(path)
        if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            raise ValueError("workspace file is not a single regular file")
        if path.resolve(strict=True) != path:
            raise ValueError("redirected file")
        with path.open("rb") as stream:
            content = stream.read(MAX_FILE_BYTES + 1)
        if len(content) > MAX_FILE_BYTES:
            raise ValueError("workspace file too large")
        return path, content

    def prepare(self, name, target, content, manifest_sha256: Digest | None = None):
        self.check_root()
        if name not in self.policy.operations:
            raise ValueError("operation outside local policy")
        digests = {}
        if name == "write_file":
            if content is None or len(content.encode("utf-8")) > MAX_FILE_BYTES or SENSITIVE.search(content):
                raise ValueError("replacement outside file policy")
            digests = {"before_sha256": sha256(self.file(target)[1]).hexdigest(),
                       "content_sha256": sha256(content.encode("utf-8")).hexdigest()}
        elif content is not None:
            raise ValueError("unexpected replacement")
        operation = Operation(name=name, target=target, manifest_sha256=manifest_sha256, **digests)
        if not self.rules.permits(operation):
            raise ValueError("operation or target outside local policy")
        return operation

    def execute(self, operation, content, result, still_allowed):
        name, target = operation.name, operation.target
        if name not in EXECUTABLE or self.prepare(name, target, content) != operation:
            raise ValueError("operation no longer matches approved input")
        if not still_allowed():
            raise ValueError("execution permit expired")
        if name == "read_file":
            text = self.file(target)[1].decode("utf-8")
            if SENSITIVE.search(text):
                raise ValueError("input violates file policy")
            return {"data": text, "source": "untrusted_workspace_file"}
        if name == "write_file":
            path, before = self.file(target)
            if sha256(before).hexdigest() != operation.before_sha256:
                raise ValueError("file changed before applying approval")
            if not still_allowed():
                raise ValueError("execution permit expired")
            atomic_bytes(path, content.encode("utf-8"))
            result.files = sorted({*result.files, target})
            return {"written": True, "file": target}
        if name == "run_test":
            # Never import or execute code from the workspace. Validate an inert JSON fixture.
            try:
                obj = json.loads(self.file(target)[1])
                passed = isinstance(obj, dict) and obj == {"bridge_version": 2, "smoke": True}
                passed = passed and type(obj["bridge_version"]) is int and obj["smoke"] is True
            except (ValueError, RecursionError):
                passed = False
            result.tests = [item for item in result.tests if item.file != target]
            result.tests.append(TestEvidence(file=target, passed=passed))
            return {"suite": "bridge_json_fixture", "file": target, "passed": passed}
        if name == "diagnostic":
            request = urllib.request.Request(self.policy.probes[target], method="GET")
            try:
                with urllib.request.build_opener(NoRedirect()).open(request, timeout=4) as response:
                    return {"status": response.status}
            except urllib.error.HTTPError as exc:
                exc.close()
                return {"status": exc.code}
        if name == "git_status":
            data = self.git_run("status", "--porcelain=v1", "-z", "--untracked-files=no", "--no-renames", "--ignore-submodules=all")
            return {"tracked_entries": len(data.rstrip("\0").split("\0")) if data else 0}
        if name == "git_diff":
            data = self.git_run("diff", "--no-ext-diff", "--no-textconv", "--ignore-submodules=all",
                                "--name-only", "-z", "HEAD", "--")
            return {"changed_paths": len(data.rstrip("\0").split("\0")) if data else 0}
        commits = self.git_run("log", "-n", "3", "--format=%H", "--no-show-signature").splitlines()
        if not commits or any(not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value) for value in commits):
            raise ValueError("invalid Git observation")
        result.sha = commits[0]
        return {"commits": commits}
