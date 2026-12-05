from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,47}$")]
Commit = Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]
SafePath = Annotated[str, StringConstraints(
    max_length=180,
    pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]*(/[A-Za-z0-9_][A-Za-z0-9_.-]*)*$",
)]
Tool = Literal["Bash", "PowerShell", "Edit", "Write", "MultiEdit", "NotebookEdit",
               "Read", "Grep", "Glob", "Agent", "Other"]
Suite = Literal["pytest", "npm_test", "pnpm_test", "npm_lint"]
ProcessState = Literal["alive", "exited", "unknown"]


def now():
    return datetime.now(UTC)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Kind(StrEnum):
    SESSION_START = "session_start"
    SESSION_END = "session_end"
    TURN_START = "turn_start"
    TURN_STOP = "turn_stop"
    TURN_FAILURE = "turn_failure"
    PERMISSION_REQUEST = "permission_request"
    PERMISSION_DENIED = "permission_denied"
    TOOL_OK = "tool_ok"
    TOOL_ERROR = "tool_error"
    TASK_CREATED = "task_created"
    TASK_COMPLETION_REQUESTED = "task_completion_requested"
    CHECKPOINT = "checkpoint"


class EventData(StrictModel):
    tool: Tool | None = None
    error_code: Literal["rate_limit", "authentication_failed", "oauth_org_not_allowed", "account_on_hold",
                        "billing_error", "invalid_request", "model_not_found", "server_error",
                        "max_output_tokens", "cloud_credential_error", "interrupted", "unknown"] | None = None
    suite: Suite | None = None
    file: SafePath | None = None
    commit: Commit | None = None
    reason: Literal["startup", "resume", "clear", "compact", "other"] | None = None


class Event(StrictModel):
    id: UUID
    session_id: UUID
    occurred_at: AwareDatetime
    kind: Kind
    data: EventData = Field(default_factory=EventData)

    @model_validator(mode="after")
    def valid_data(self):
        fields = self.data.model_dump(exclude_none=True).keys()
        allowed = {
            Kind.SESSION_START: {"reason"},
            Kind.TURN_STOP: {"commit"},
            Kind.TURN_FAILURE: {"error_code"},
            Kind.CHECKPOINT: {"commit"},
            Kind.PERMISSION_REQUEST: {"tool"},
            Kind.PERMISSION_DENIED: {"tool"},
            Kind.TOOL_OK: {"tool", "suite", "file"},
            Kind.TOOL_ERROR: {"tool", "suite", "error_code"},
        }
        if fields - allowed.get(self.kind, set()):
            raise ValueError("unexpected fields for event kind")
        if self.data.suite and self.data.tool not in ("Bash", "PowerShell"):
            raise ValueError("suite requires a shell tool")
        if self.data.file and self.data.tool not in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            raise ValueError("file requires an edit tool")
        return self


class EventBatch(StrictModel):
    events: list[Event] = Field(min_length=1, max_length=50)


class ProcessObservation(StrictModel):
    session_id: UUID
    state: ProcessState


class Heartbeat(StrictModel):
    pending_events: int = Field(ge=0, le=100_000)
    dropped_events: int = Field(ge=0, le=2_147_483_647)
    processes: list[ProcessObservation] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def unique_sessions(self):
        if len({item.session_id for item in self.processes}) != len(self.processes):
            raise ValueError("duplicate process observation")
        return self
