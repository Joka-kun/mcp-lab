"""Provider-neutral executor adapter contracts and validation helpers.

This module deliberately contains no provider SDK, MCP, GitHub, SQLite or
orchestration-engine dependencies. Executor output is untrusted data; the
host owns authorization, state transitions and verification evidence.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, Protocol


CONTRACT_VERSION = "executor/1"
ELP_PROTOCOL_VERSION = "elp/1"
EVENT_SCHEMA_VERSION = 1


class Capability(str, Enum):
    PREFLIGHT = "preflight"
    START = "start"
    ORDERED_EVENTS = "ordered_events"
    INSPECT = "inspect"
    INTERRUPT = "interrupt"
    CANCEL = "cancel"
    COLLECT_RESULT = "collect_result"
    DURABLE_RESUME = "durable_resume"
    APPROVAL_INTERACTION = "approval_interaction"
    USAGE_METADATA = "usage_metadata"


REQUIRED_CAPABILITIES = frozenset(
    {
        Capability.PREFLIGHT,
        Capability.START,
        Capability.ORDERED_EVENTS,
        Capability.INSPECT,
        Capability.INTERRUPT,
        Capability.CANCEL,
        Capability.COLLECT_RESULT,
    }
)
OPTIONAL_CAPABILITIES = frozenset(
    {Capability.DURABLE_RESUME, Capability.APPROVAL_INTERACTION, Capability.USAGE_METADATA}
)


class SessionState(str, Enum):
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    INTERRUPTING = "INTERRUPTING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    INTERRUPTED = "INTERRUPTED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    LOST = "LOST"


class EventKind(str, Enum):
    SESSION_STARTED = "session_started"
    OUTPUT = "output"
    PROGRESS = "progress"
    APPROVAL_REQUIRED = "approval_required"
    APPROVAL_RESOLVED = "approval_resolved"
    USAGE = "usage"
    DIAGNOSTIC = "diagnostic"
    SESSION_INTERRUPTED = "session_interrupted"
    SESSION_COMPLETED = "session_completed"
    SESSION_FAILED = "session_failed"
    SESSION_CANCELLED = "session_cancelled"
    SESSION_TIMED_OUT = "session_timed_out"


TERMINAL_EVENT_KINDS = frozenset(
    {
        EventKind.SESSION_INTERRUPTED,
        EventKind.SESSION_COMPLETED,
        EventKind.SESSION_FAILED,
        EventKind.SESSION_CANCELLED,
        EventKind.SESSION_TIMED_OUT,
    }
)


class ExecutorOutcome(str, Enum):
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    INTERRUPTED = "INTERRUPTED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"


class StartResolutionState(str, Enum):
    FOUND = "FOUND"
    NOT_STARTED = "NOT_STARTED"
    UNKNOWN = "UNKNOWN"


class AdapterError(RuntimeError):
    """Base class for typed adapter failures."""

    code = "adapter_error"

    def __init__(self, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.details = MappingProxyType(dict(details or {}))


class ConfigurationInvalid(AdapterError):
    code = "configuration_invalid"


class PreflightFailed(AdapterError):
    code = "preflight_failed"


class UnsupportedCapability(AdapterError):
    code = "unsupported_capability"


class StartRejected(AdapterError):
    code = "start_rejected"


class StartOutcomeUnknown(AdapterError):
    code = "start_outcome_unknown"


class IdempotencyConflict(AdapterError):
    code = "idempotency_conflict"


class UnknownSession(AdapterError):
    code = "unknown_session"


class EventCursorExpired(AdapterError):
    code = "event_cursor_expired"

    def __init__(self, earliest_available_sequence: int) -> None:
        super().__init__(
            "event cursor is no longer retained",
            details={"earliest_available_sequence": earliest_available_sequence},
        )
        self.earliest_available_sequence = earliest_available_sequence


class ProtocolViolation(AdapterError):
    code = "protocol_violation"


class OutputLimitExceeded(AdapterError):
    code = "output_limit_exceeded"


class ExecutionTimedOut(AdapterError):
    code = "execution_timed_out"


class SessionLost(AdapterError):
    code = "session_lost"


class ApprovalProtocolError(AdapterError):
    code = "approval_protocol_error"


class ResultUnavailable(AdapterError):
    code = "result_unavailable"


@dataclass(frozen=True, slots=True)
class AdapterDescriptor:
    adapter_id: str
    adapter_version: str
    contract_version: str
    capabilities: frozenset[Capability]
    max_parallel_sessions: int = 1
    config_schema_version: int = 1

    def __post_init__(self) -> None:
        if not self.adapter_id or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", self.adapter_id):
            raise ConfigurationInvalid("adapter_id must be a stable identifier")
        if not self.adapter_version or not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?", self.adapter_version):
            raise ConfigurationInvalid("adapter_version must be SemVer-like")
        if self.contract_version != CONTRACT_VERSION:
            raise ConfigurationInvalid("unsupported executor contract version")
        if not REQUIRED_CAPABILITIES.issubset(self.capabilities):
            raise ConfigurationInvalid("descriptor is missing required MVP capabilities")
        if self.capabilities - REQUIRED_CAPABILITIES - OPTIONAL_CAPABILITIES:
            raise ConfigurationInvalid("descriptor contains an unknown capability")
        if type(self.max_parallel_sessions) is not int or self.max_parallel_sessions < 1:
            raise ConfigurationInvalid("max_parallel_sessions must be a positive integer")
        if type(self.config_schema_version) is not int or self.config_schema_version < 1:
            raise ConfigurationInvalid("config_schema_version must be a positive integer")


@dataclass(frozen=True, slots=True)
class WorktreeContext:
    workspace_id: str
    worktree_id: str
    absolute_path: Path
    base_sha: str
    initial_head_sha: str
    allowed_paths: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.workspace_id or not self.worktree_id:
            raise ValueError("workspace_id and worktree_id are required")
        if not isinstance(self.absolute_path, Path) or not self.absolute_path.is_absolute():
            raise ValueError("worktree path must be an absolute pathlib.Path")
        for name, value in (("base_sha", self.base_sha), ("initial_head_sha", self.initial_head_sha)):
            if not isinstance(value, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value):
                raise ValueError(f"{name} must be a full lowercase Git SHA")
        for item in self.allowed_paths:
            _validate_relative_path(item)


@dataclass(frozen=True, slots=True)
class TaskBrief:
    objective: str
    instructions: str
    acceptance_criteria: tuple[str, ...] = ()
    context_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.objective.strip() or not self.instructions.strip():
            raise ValueError("task objective and instructions are required")
        if any(not isinstance(item, str) or not item.strip() for item in self.acceptance_criteria):
            raise ValueError("acceptance criteria must be non-empty strings")
        if any(not isinstance(item, str) or not item.strip() for item in self.context_refs):
            raise ValueError("context refs must be non-empty strings")


@dataclass(frozen=True, slots=True)
class ExecutionBudget:
    wall_time_seconds: int
    max_stdout_bytes: int
    max_stderr_bytes: int
    max_event_frame_bytes: int
    max_pending_event_bytes: int

    def __post_init__(self) -> None:
        for name in (
            "wall_time_seconds",
            "max_stdout_bytes",
            "max_stderr_bytes",
            "max_event_frame_bytes",
            "max_pending_event_bytes",
        ):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if self.max_event_frame_bytes < 512:
            raise ValueError("max_event_frame_bytes must be at least 512 bytes")
        if self.max_stdout_bytes < self.max_event_frame_bytes:
            raise ValueError("stdout budget must fit at least one maximum-size event frame")
        if self.max_pending_event_bytes < self.max_event_frame_bytes:
            raise ValueError("pending-event budget must fit at least one maximum-size frame")


@dataclass(frozen=True, slots=True)
class HostExecutionAuthorization:
    """Non-secret host attestation binding a write-enabled start to its scope."""

    authorization_ref: str
    run_id: str
    attempt_id: str
    plan_digest: str
    scope_digest: str
    worktree_id: str
    base_sha: str
    executable_config_digest: str
    sandbox_profile_id: str
    expires_at: datetime

    def __post_init__(self) -> None:
        binding_values = (
            self.authorization_ref, self.run_id, self.attempt_id, self.plan_digest,
            self.scope_digest, self.worktree_id, self.base_sha,
            self.executable_config_digest, self.sandbox_profile_id,
        )
        if any(not isinstance(value, str) or not value or "\x00" in value for value in binding_values):
            raise ValueError("authorization binding fields must be non-empty and NUL-free")
        if self.expires_at.tzinfo is None or self.expires_at.utcoffset() is None:
            raise ValueError("authorization expiry must be timezone-aware")


@dataclass(frozen=True, slots=True)
class StartRequest:
    request_id: str
    plan_id: str
    task_ref: str
    run_id: str
    attempt_id: str
    worktree: WorktreeContext
    task_brief: TaskBrief
    budget: ExecutionBudget
    sandbox_profile_id: str
    plan_digest: str
    scope_digest: str
    write_enabled: bool = False
    requires_approval_interaction: bool = False
    authorization: HostExecutionAuthorization | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        for name in ("request_id", "plan_id", "task_ref", "run_id", "attempt_id", "sandbox_profile_id", "plan_digest", "scope_digest"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or "\x00" in value:
                raise ValueError(f"{name} must be a non-empty NUL-free string")
        if type(self.write_enabled) is not bool or type(self.requires_approval_interaction) is not bool:
            raise ValueError("write_enabled and requires_approval_interaction must be booleans")
        if self.requires_approval_interaction and not self.write_enabled:
            raise ValueError("approval interaction is only meaningful for a write-enabled request")
        if not re.fullmatch(r"[0-9a-f]{64}", self.plan_digest) or not re.fullmatch(r"[0-9a-f]{64}", self.scope_digest):
            raise ValueError("plan_digest and scope_digest must be full lowercase SHA-256 digests")


@dataclass(frozen=True, slots=True)
class SessionHandle:
    adapter_id: str
    adapter_version: str
    handle_schema_version: int
    session_ref: str

    def __post_init__(self) -> None:
        if not self.adapter_id or not self.adapter_version or not self.session_ref:
            raise ValueError("session handle fields are required")
        if type(self.handle_schema_version) is not int or self.handle_schema_version < 1:
            raise ValueError("handle_schema_version must be a positive integer")
        if "\x00" in self.session_ref or len(self.session_ref) > 256:
            raise ValueError("session_ref is invalid")


@dataclass(frozen=True, slots=True)
class ArtifactRef:
    path: str
    sha256: str
    size_bytes: int
    media_type: str = "application/octet-stream"

    def __post_init__(self) -> None:
        _validate_relative_path(self.path)
        if not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ValueError("artifact sha256 must be a full lowercase SHA-256 digest")
        if type(self.size_bytes) is not int or self.size_bytes < 0:
            raise ValueError("artifact size_bytes must be a non-negative integer")
        if not isinstance(self.media_type, str) or not self.media_type or "\x00" in self.media_type:
            raise ValueError("artifact media_type is invalid")

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "media_type": self.media_type,
        }


@dataclass(frozen=True, slots=True)
class TypedAdapterError:
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class UsageMetadata:
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    cost_amount: float | None = None
    currency: str | None = None
    measurement_source: str = "unspecified"


@dataclass(frozen=True, slots=True)
class ExecutorEvent:
    event_id: str
    session_ref: str
    run_id: str
    attempt_id: str
    sequence: int
    schema_version: int
    occurred_at: datetime
    kind: EventKind
    payload: Mapping[str, Any]

    def __post_init__(self) -> None:
        if self.occurred_at.tzinfo is None or self.occurred_at.utcoffset() is None:
            raise ValueError("event occurred_at must be timezone-aware")
        if type(self.sequence) is not int or self.sequence < 1:
            raise ValueError("event sequence must be a positive integer")
        if self.schema_version != EVENT_SCHEMA_VERSION:
            raise ValueError("unsupported event schema version")
        object.__setattr__(self, "payload", freeze_json(self.payload))


@dataclass(frozen=True, slots=True)
class EventPage:
    events: tuple[ExecutorEvent, ...]
    next_sequence: int
    has_more: bool


@dataclass(frozen=True, slots=True)
class SessionSnapshot:
    handle: SessionHandle
    state: SessionState
    last_sequence: int
    started_at: datetime | None
    finished_at: datetime | None
    terminal_result_available: bool


@dataclass(frozen=True, slots=True)
class ExecutorResult:
    outcome: ExecutorOutcome
    exit_code: int | None
    started_at: datetime
    finished_at: datetime
    final_sequence: int
    artifacts: tuple[ArtifactRef, ...] = ()
    usage: UsageMetadata | None = None
    error: TypedAdapterError | None = None


@dataclass(frozen=True, slots=True)
class OperationReceipt:
    operation_id: str
    accepted: bool
    acknowledged: bool
    stopped: bool
    exit_code: int | None = None
    error: TypedAdapterError | None = None


@dataclass(frozen=True, slots=True)
class HealthReport:
    healthy: bool
    protocol_version: str | None
    negotiated_capabilities: frozenset[Capability]
    diagnostic: str | None = None


@dataclass(frozen=True, slots=True)
class PreflightReport:
    ready: bool
    available_capabilities: frozenset[Capability]
    missing_capabilities: frozenset[Capability]
    sandbox_profile_id: str
    diagnostic: str | None = None


@dataclass(frozen=True, slots=True)
class StartResolution:
    state: StartResolutionState
    handle: SessionHandle | None = None

    def __post_init__(self) -> None:
        if (self.state is StartResolutionState.FOUND) != (self.handle is not None):
            raise ValueError("FOUND requires a session handle; other resolutions must not include one")


@dataclass(frozen=True, slots=True)
class ApprovalResponse:
    request_id: str
    decision: str
    operation_result_ref: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.request_id, str) or not self.request_id or "\x00" in self.request_id:
            raise ValueError("approval request_id is invalid")
        if not isinstance(self.decision, str) or self.decision not in {"approved", "denied", "expired"}:
            raise ValueError("invalid broker approval decision")
        if self.operation_result_ref is not None and (
            not isinstance(self.operation_result_ref, str)
            or not self.operation_result_ref
            or "\x00" in self.operation_result_ref
        ):
            raise ValueError("operation_result_ref is invalid")


class ExecutorAdapter(Protocol):
    descriptor: AdapterDescriptor

    def health(self, config: Any | None = None) -> HealthReport: ...
    def preflight(
        self,
        config: Any | None,
        required_capabilities: frozenset[Capability],
        sandbox_profile_id: str,
    ) -> PreflightReport: ...
    def start(self, request: StartRequest, idempotency_key: str) -> SessionHandle: ...
    def reconcile_start(self, idempotency_key: str, request_digest: str) -> StartResolution: ...
    def events(self, handle: SessionHandle, after_sequence: int, limit: int = 100) -> EventPage: ...
    def inspect(self, handle: SessionHandle) -> SessionSnapshot: ...
    def interrupt(self, handle: SessionHandle, operation_id: str) -> OperationReceipt: ...
    def cancel(self, handle: SessionHandle, operation_id: str) -> OperationReceipt: ...
    def collect_result(self, handle: SessionHandle) -> ExecutorResult: ...
    def resume(self, handle: SessionHandle, after_sequence: int = 0) -> SessionSnapshot: ...
    def respond_to_approval(self, handle: SessionHandle, response: ApprovalResponse) -> OperationReceipt: ...
    def close(self, handle: SessionHandle) -> None: ...


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def canonical_digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def freeze_json(value: Mapping[str, Any]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("event payload must be an object")
    encoded = canonical_json(dict(value))
    copied = json.loads(encoded)
    return MappingProxyType(copied)


def parse_aware_datetime(value: str) -> datetime:
    if not isinstance(value, str):
        raise ProtocolViolation("timestamp must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ProtocolViolation("timestamp is not valid ISO-8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ProtocolViolation("timestamp must include a UTC offset")
    return parsed.astimezone(timezone.utc)


def _validate_relative_path(value: str) -> None:
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise ValueError("path must be a non-empty POSIX relative path")
    raw_parts = value.split("/")
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in raw_parts):
        raise ValueError("path must not escape the worktree")


def artifact_from_wire(value: Any) -> ArtifactRef:
    if not isinstance(value, Mapping) or set(value) - {"path", "sha256", "size_bytes", "media_type"}:
        raise ProtocolViolation("artifact reference has an invalid shape")
    try:
        if set(value) != {"path", "sha256", "size_bytes", "media_type"}:
            raise ValueError("artifact reference must include all canonical fields")
        return ArtifactRef(
            path=value["path"],
            sha256=value["sha256"],
            size_bytes=value["size_bytes"],
            media_type=value["media_type"],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ProtocolViolation("artifact reference is invalid") from exc


def terminal_result_digest(artifacts: Sequence[ArtifactRef]) -> str:
    """Canonical digest for ELP/1 session_completed artifacts and exit code."""
    return canonical_digest(
        {"exit_code": 0, "artifacts": [artifact.to_dict() for artifact in artifacts]}
    )


def event_to_wire(event: ExecutorEvent) -> dict[str, Any]:
    return {
        "event_id": event.event_id,
        "session_ref": event.session_ref,
        "run_id": event.run_id,
        "attempt_id": event.attempt_id,
        "sequence": event.sequence,
        "schema_version": event.schema_version,
        "occurred_at": event.occurred_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "kind": event.kind.value,
        "payload": dict(event.payload),
    }


def _redact_diagnostic(value: str) -> str:
    value = re.sub(
        r"(?i)(token|secret|password|passwd|api[_-]?key|authorization)(\s*[:=]\s*)([^\s,;]+)",
        r"\1\2[REDACTED]",
        value,
    )
    return re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/-]+=*", "Bearer [REDACTED]", value)


def validate_event_payload(kind: EventKind, payload: Any) -> Mapping[str, Any]:
    if not isinstance(payload, Mapping):
        raise ProtocolViolation("event payload must be an object")
    value = dict(payload)
    required_optional: dict[EventKind, tuple[set[str], set[str]]] = {
        EventKind.SESSION_STARTED: ({"protocol_version", "request_digest"}, set()),
        EventKind.OUTPUT: ({"stream", "text"}, set()),
        EventKind.PROGRESS: ({"message"}, {"stage_label"}),
        EventKind.APPROVAL_REQUIRED: (
            {"approval_request_id", "action", "target", "canonical_args_digest", "risk_tier", "expires_at", "explanation"}, set()
        ),
        EventKind.APPROVAL_RESOLVED: (
            {"approval_request_id", "decision"}, {"operation_result_ref"}
        ),
        EventKind.USAGE: ({"measurement_source"}, {"input_tokens", "output_tokens", "total_tokens", "cost_amount", "currency"}),
        EventKind.DIAGNOSTIC: ({"code", "severity", "message"}, set()),
        EventKind.SESSION_INTERRUPTED: ({"operation_id", "stopped", "exit_code"}, set()),
        EventKind.SESSION_COMPLETED: ({"exit_code", "result_digest", "artifacts"}, set()),
        EventKind.SESSION_FAILED: ({"error_code", "message"}, {"exit_code", "result_digest"}),
        EventKind.SESSION_CANCELLED: ({"operation_id", "stopped", "exit_code"}, set()),
        EventKind.SESSION_TIMED_OUT: ({"deadline_seconds", "stopped", "exit_code"}, set()),
    }
    required, optional = required_optional[kind]
    if not required.issubset(value) or set(value) - required - optional:
        raise ProtocolViolation(f"{kind.value} payload has missing or unknown fields")

    def nonempty(name: str) -> None:
        if not isinstance(value[name], str) or not value[name].strip() or "\x00" in value[name]:
            raise ProtocolViolation(f"{kind.value}.{name} must be a non-empty string")

    if kind is EventKind.SESSION_STARTED:
        nonempty("protocol_version")
        nonempty("request_digest")
        if value["protocol_version"] != ELP_PROTOCOL_VERSION or not re.fullmatch(r"[0-9a-f]{64}", value["request_digest"]):
            raise ProtocolViolation("session_started protocol version or request digest is invalid")
    elif kind is EventKind.OUTPUT:
        if not isinstance(value["stream"], str) or value["stream"] not in {"stdout", "stderr"}:
            raise ProtocolViolation("output stream must be stdout or stderr")
        if not isinstance(value["text"], str) or "\x00" in value["text"]:
            raise ProtocolViolation("output text is invalid")
        value["text"] = _redact_diagnostic(value["text"])
    elif kind is EventKind.PROGRESS:
        nonempty("message")
        value["message"] = _redact_diagnostic(value["message"])
        if "stage_label" in value:
            nonempty("stage_label")
    elif kind is EventKind.APPROVAL_REQUIRED:
        for name in ("approval_request_id", "action", "target", "canonical_args_digest", "risk_tier", "explanation"):
            nonempty(name)
        value["explanation"] = _redact_diagnostic(value["explanation"])
        if not re.fullmatch(r"[0-9a-f]{64}", value["canonical_args_digest"]):
            raise ProtocolViolation("approval canonical_args_digest must be SHA-256")
        parse_aware_datetime(value["expires_at"])
    elif kind is EventKind.APPROVAL_RESOLVED:
        nonempty("approval_request_id")
        if not isinstance(value["decision"], str) or value["decision"] not in {"approved", "denied", "expired"}:
            raise ProtocolViolation("approval decision is invalid")
        if "operation_result_ref" in value and (
            not isinstance(value["operation_result_ref"], str)
            or not value["operation_result_ref"]
            or "\x00" in value["operation_result_ref"]
        ):
            raise ProtocolViolation("operation_result_ref is invalid")
    elif kind is EventKind.USAGE:
        nonempty("measurement_source")
        for name in ("input_tokens", "output_tokens", "total_tokens"):
            if name in value and (type(value[name]) is not int or value[name] < 0):
                raise ProtocolViolation(f"{name} must be a non-negative integer")
        if "cost_amount" in value and (type(value["cost_amount"]) not in {int, float} or value["cost_amount"] < 0):
            raise ProtocolViolation("cost_amount must be non-negative")
        if "currency" in value:
            nonempty("currency")
    elif kind is EventKind.DIAGNOSTIC:
        for name in ("code", "severity", "message"):
            nonempty(name)
        value["message"] = _redact_diagnostic(value["message"])
        if not isinstance(value["severity"], str) or value["severity"] not in {"debug", "info", "warning", "error"}:
            raise ProtocolViolation("diagnostic severity is invalid")
    elif kind in {EventKind.SESSION_INTERRUPTED, EventKind.SESSION_CANCELLED}:
        nonempty("operation_id")
        if value["stopped"] is not True:
            raise ProtocolViolation("terminal stop event requires stopped=true")
        if value["exit_code"] is not None and type(value["exit_code"]) is not int:
            raise ProtocolViolation("exit_code must be an integer or null")
    elif kind is EventKind.SESSION_COMPLETED:
        if type(value["exit_code"]) is not int or value["exit_code"] != 0:
            raise ProtocolViolation("session_completed requires integer exit_code=0")
        if not isinstance(value["result_digest"], str) or not re.fullmatch(r"[0-9a-f]{64}", value["result_digest"]):
            raise ProtocolViolation("session_completed result_digest must be SHA-256")
        if not isinstance(value["artifacts"], list):
            raise ProtocolViolation("session_completed artifacts must be a list")
        parsed_artifacts = tuple(artifact_from_wire(artifact) for artifact in value["artifacts"])
        if len({item.path for item in parsed_artifacts}) != len(parsed_artifacts):
            raise ProtocolViolation("session_completed contains duplicate artifact paths")
        if value["result_digest"] != terminal_result_digest(parsed_artifacts):
            raise ProtocolViolation("session_completed result_digest does not match canonical artifacts")
    elif kind is EventKind.SESSION_FAILED:
        nonempty("error_code")
        nonempty("message")
        value["message"] = _redact_diagnostic(value["message"])
        if "exit_code" in value and value["exit_code"] is not None and type(value["exit_code"]) is not int:
            raise ProtocolViolation("exit_code must be an integer or null")
        if "result_digest" in value and not re.fullmatch(r"[0-9a-f]{64}", str(value["result_digest"])):
            raise ProtocolViolation("result_digest must be SHA-256")
    elif kind is EventKind.SESSION_TIMED_OUT:
        if type(value["deadline_seconds"]) not in {int, float} or value["deadline_seconds"] <= 0:
            raise ProtocolViolation("deadline_seconds must be positive")
        if value["stopped"] is not True:
            raise ProtocolViolation("session_timed_out requires stopped=true")
        if value["exit_code"] is not None and type(value["exit_code"]) is not int:
            raise ProtocolViolation("exit_code must be an integer or null")
    return freeze_json(value)


def make_start_idempotency_key(adapter_id: str, run_id: str, attempt_id: str, nonce: str) -> str:
    """Build the host-owned key scoped to adapter, RunId, AttemptId and start.

    The returned opaque digest is the value passed unchanged to both
    ``start`` and ``reconcile_start``. The nonce must be stable for retries of
    the same attempt and different for a genuinely new attempt.
    """
    values = (adapter_id, run_id, attempt_id, nonce)
    if any(not isinstance(value, str) or not value.strip() or "\x00" in value for value in values):
        raise ValueError("idempotency scope values must be non-empty NUL-free strings")
    return canonical_digest({
        "adapter_id": adapter_id,
        "run_id": run_id,
        "attempt_id": attempt_id,
        "operation": "start",
        "nonce": nonce,
    })


def start_request_digest(request: StartRequest) -> str:
    authorization = request.authorization
    binding = None if authorization is None else {
        "authorization_ref": authorization.authorization_ref,
        "run_id": authorization.run_id,
        "attempt_id": authorization.attempt_id,
        "plan_digest": authorization.plan_digest,
        "scope_digest": authorization.scope_digest,
        "worktree_id": authorization.worktree_id,
        "base_sha": authorization.base_sha,
        "executable_config_digest": authorization.executable_config_digest,
        "sandbox_profile_id": authorization.sandbox_profile_id,
        "expires_at": authorization.expires_at.astimezone(timezone.utc).isoformat(),
    }
    return canonical_digest({"request": start_request_to_wire(request), "authorization_binding": binding})


def parse_executor_event(
    raw: Any,
    *,
    handle: SessionHandle,
    request: StartRequest,
    expected_sequence: int,
) -> ExecutorEvent:
    if not isinstance(raw, Mapping):
        raise ProtocolViolation("event envelope must be an object")
    allowed = {"event_id", "session_ref", "run_id", "attempt_id", "sequence", "schema_version", "occurred_at", "kind", "payload"}
    if set(raw) != allowed:
        raise ProtocolViolation("event envelope has missing or forbidden fields")
    try:
        event_id = str(uuid.UUID(raw["event_id"]))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProtocolViolation("event_id must be a UUID") from exc
    if raw["session_ref"] != handle.session_ref or raw["run_id"] != request.run_id or raw["attempt_id"] != request.attempt_id:
        raise ProtocolViolation("event identity does not match the host session binding")
    if type(raw["sequence"]) is not int or raw["sequence"] != expected_sequence:
        raise ProtocolViolation("event sequence is not strictly contiguous")
    if type(raw["schema_version"]) is not int or raw["schema_version"] != EVENT_SCHEMA_VERSION:
        raise ProtocolViolation("unsupported event schema version")
    try:
        kind = EventKind(raw["kind"])
    except (ValueError, TypeError) as exc:
        raise ProtocolViolation("unknown event kind") from exc
    occurred_at = parse_aware_datetime(raw["occurred_at"])
    payload = validate_event_payload(kind, raw["payload"])
    if expected_sequence == 1:
        if kind is not EventKind.SESSION_STARTED:
            raise ProtocolViolation("first accepted event must be session_started")
        if payload["request_digest"] != start_request_digest(request):
            raise ProtocolViolation("session_started request digest does not match the host request")
    elif kind is EventKind.SESSION_STARTED:
        raise ProtocolViolation("session_started may appear only as sequence 1")
    return ExecutorEvent(
        event_id=event_id,
        session_ref=handle.session_ref,
        run_id=request.run_id,
        attempt_id=request.attempt_id,
        sequence=expected_sequence,
        schema_version=EVENT_SCHEMA_VERSION,
        occurred_at=occurred_at,
        kind=kind,
        payload=payload,
    )


def start_request_to_wire(request: StartRequest) -> dict[str, Any]:
    """Serialize only normalized, non-secret request data; omit host authorization."""
    return {
        "request_id": request.request_id,
        "plan_id": request.plan_id,
        "task_ref": request.task_ref,
        "run_id": request.run_id,
        "attempt_id": request.attempt_id,
        "worktree": {
            "workspace_id": request.worktree.workspace_id,
            "worktree_id": request.worktree.worktree_id,
            "absolute_path": str(request.worktree.absolute_path),
            "base_sha": request.worktree.base_sha,
            "initial_head_sha": request.worktree.initial_head_sha,
            "allowed_paths": list(request.worktree.allowed_paths),
        },
        "task_brief": {
            "objective": request.task_brief.objective,
            "instructions": request.task_brief.instructions,
            "acceptance_criteria": list(request.task_brief.acceptance_criteria),
            "context_refs": list(request.task_brief.context_refs),
        },
        "budget": {
            "wall_time_seconds": request.budget.wall_time_seconds,
            "max_stdout_bytes": request.budget.max_stdout_bytes,
            "max_stderr_bytes": request.budget.max_stderr_bytes,
            "max_event_frame_bytes": request.budget.max_event_frame_bytes,
            "max_pending_event_bytes": request.budget.max_pending_event_bytes,
        },
        "sandbox_profile_id": request.sandbox_profile_id,
        "plan_digest": request.plan_digest,
        "scope_digest": request.scope_digest,
        "write_enabled": request.write_enabled,
        "requires_approval_interaction": request.requires_approval_interaction,
    }


def make_event(
    *,
    handle: SessionHandle,
    request: StartRequest,
    sequence: int,
    kind: EventKind,
    payload: Mapping[str, Any],
    occurred_at: datetime | None = None,
    event_id: str | None = None,
) -> ExecutorEvent:
    return ExecutorEvent(
        event_id=event_id or str(uuid.uuid4()),
        session_ref=handle.session_ref,
        run_id=request.run_id,
        attempt_id=request.attempt_id,
        sequence=sequence,
        schema_version=EVENT_SCHEMA_VERSION,
        occurred_at=(occurred_at or datetime.now(timezone.utc)).astimezone(timezone.utc),
        kind=kind,
        payload=validate_event_payload(kind, payload),
    )
