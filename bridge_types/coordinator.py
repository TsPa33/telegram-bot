import re
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from . import Commit, SafePath, Slug, StrictModel

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Branch = Annotated[str, StringConstraints(pattern=r"^feature/[a-z0-9][a-z0-9_/-]{0,95}$")]
Outcome = Literal["completed", "failed", "blocked", "cancelled"]
Blocker = Literal["policy_denied", "approval_denied", "approval_expired", "manual_operation",
                  "workspace_changed", "connection_lost", "worker_restarted", "lease_expired",
                  "timeout", "sdk_error", "required_test_missing", "test_failed", "report_missing"]
OperationName = Literal[
    "read_file", "git_status", "git_diff", "git_log", "run_test", "diagnostic", "write_file",
    "create_commit", "open_pr", "production_deploy", "merge_main", "delete_data", "change_inventory",
    "access_secrets", "change_auth", "expand_permissions", "financial_operation", "bulk_scraping",
    "change_protections",
]
PREAPPROVED = frozenset({"read_file", "git_status", "git_diff", "git_log", "run_test", "diagnostic"})
DELEGATED = frozenset({"write_file", "create_commit", "open_pr"})
EXECUTABLE = PREAPPROVED | {"write_file"}
ACTIVE = ("accepted", "running", "waiting_for_approval")
FINISHED = ("completed", "failed", "blocked", "cancelled")
FILE_OPS = frozenset({"read_file", "write_file", "run_test"})
WORKER_ROOT = "/v1/agent/coordinator"
WORKER_PATHS = {WORKER_ROOT + "/" + name for name in ("claim", "start", "heartbeat", "session", "step", "finish")}
SENSITIVE = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----|\b(?:sk-[\w-]{8,}|gh[pousr]_[\w-]{12,}|"
    r"AKIA[A-Z0-9]{16}|eyJ[\w-]+\.eyJ[\w-]+\.[\w-]+)\b|"
    r"(?:api[_-]?key|password|token|secret)\s*[:=]\s*[\x22\x27][^\x22\x27\n]+|"
    r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", re.IGNORECASE,
)
MAX_SEQUENCE = 9_223_372_036_854_775_807
Cursor = Annotated[int, Field(ge=0, le=MAX_SEQUENCE)]
PageSize = Annotated[int, Field(ge=1, le=50)]


class Limits(StrictModel):
    timeout_seconds: int = Field(default=180, ge=15, le=900)
    max_turns: int = Field(default=4, ge=1, le=12)
    budget_cents: int = Field(default=25, ge=1, le=500)
    require_test: bool = True


class TaskSpec(StrictModel):
    idempotency_key: UUID
    workspace: Slug
    title: Title
    description: Text
    expected_result: Text
    priority: int = Field(default=50, ge=0, le=100)
    limits: Limits = Field(default_factory=Limits)
    retry_of: UUID | None = None


class Policy(StrictModel):
    agent_id: Slug
    branch: Branch
    operations: frozenset[OperationName] = Field(default_factory=frozenset)
    files: frozenset[SafePath] = Field(default_factory=frozenset)
    probes: frozenset[Slug] = Field(default_factory=frozenset)
    manual_targets: dict[OperationName, frozenset[Slug]] = Field(default_factory=dict)
    max_budget_cents: int = Field(default=25, ge=1, le=500)

    def permits(self, op):
        if op.name not in self.operations:
            return False
        if op.name in FILE_OPS:
            return op.target in self.files
        if op.name == "diagnostic":
            return op.target in self.probes
        if op.name not in EXECUTABLE and op.name not in DELEGATED:
            return op.target in self.manual_targets.get(op.name, ())
        return op.target == self.branch


class RunRef(StrictModel):
    task_id: UUID
    run_id: UUID
    instance_id: UUID


class Claim(StrictModel):
    instance_id: UUID
    workspaces: list[Slug] = Field(min_length=1, max_length=30)


class Session(RunRef):
    session_id: UUID


class Operation(StrictModel):
    name: OperationName
    target: Annotated[str, StringConstraints(max_length=180, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")]
    manifest_sha256: Digest | None = None
    before_sha256: Digest | None = None
    content_sha256: Digest | None = None

    @model_validator(mode="after")
    def digests_match_action(self):
        if (self.name not in EXECUTABLE) != bool(self.manifest_sha256):
            raise ValueError("manual operations require an immutable manifest digest")
        if self.name == "write_file":
            if not self.before_sha256 or not self.content_sha256:
                raise ValueError("write operation requires two digests")
        elif self.before_sha256 or self.content_sha256:
            raise ValueError("digests only apply to write_file")
        return self

    @property
    def fingerprint(self):
        return sha256(self.model_dump_json().encode()).hexdigest()

    @property
    def tier(self):
        if self.name in PREAPPROVED:
            return "preapproved"
        return "coordinator" if self.name in DELEGATED else "owner"


class Step(Session):
    operation_id: UUID
    operation: Operation


class Decision(StrictModel):
    fingerprint: Digest
    decision: Literal["approve", "deny"]


class TestEvidence(StrictModel):
    file: SafePath
    passed: bool


class Result(StrictModel):
    outcome: Outcome
    files: list[SafePath] = Field(default_factory=list, max_length=20)
    sha: Commit | None = None
    pr_number: int | None = Field(default=None, ge=1, le=MAX_SEQUENCE)
    deployment_id: UUID | None = None
    tests: list[TestEvidence] = Field(default_factory=list, max_length=20)
    report_file: SafePath | None = None
    blockers: list[Blocker] = Field(default_factory=list, max_length=20)


class Finish(RunRef):
    result: Result
