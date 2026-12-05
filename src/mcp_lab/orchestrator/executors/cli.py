"""Generic long-running ELP/1 command-line executor adapter.

The executable and argv are operator-configured. The task request can supply
only normalized work metadata; it cannot select a binary, shell command or
ambient environment. This process-session supervisor is intentionally separate
from ``mcp_lab._process.run_bounded_process`` (the one-shot helper runner).
"""
from __future__ import annotations

import json
import hashlib
import os
import re
import signal
import subprocess
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Queue
from types import MappingProxyType
from typing import Any, Protocol, Sequence

from .journal import EventBuffer
from .protocol import (
    ELP_PROTOCOL_VERSION,
    OPTIONAL_CAPABILITIES,
    REQUIRED_CAPABILITIES,
    AdapterDescriptor,
    AdapterError,
    ApprovalProtocolError,
    ApprovalResponse,
    ArtifactRef,
    Capability,
    ConfigurationInvalid,
    EventKind,
    EventPage,
    ExecutorEvent,
    ExecutorOutcome,
    ExecutorResult,
    HealthReport,
    IdempotencyConflict,
    OperationReceipt,
    OutputLimitExceeded,
    PreflightFailed,
    PreflightReport,
    ProtocolViolation,
    ResultUnavailable,
    SessionHandle,
    SessionLost,
    SessionSnapshot,
    SessionState,
    StartOutcomeUnknown,
    StartRejected,
    StartRequest,
    StartResolution,
    StartResolutionState,
    TypedAdapterError,
    UnknownSession,
    UnsupportedCapability,
    UsageMetadata,
    canonical_digest,
    canonical_json,
    make_event,
    parse_executor_event,
    start_request_to_wire,
    start_request_digest,
    terminal_result_digest,
    artifact_from_wire,
)


_SENSITIVE_ENV_KEY = re.compile(
    r"(?:TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|API[_-]?KEY|SSH_AUTH_SOCK|HOME|USERPROFILE|GIT_ASKPASS|SSH_ASKPASS)",
    re.IGNORECASE,
)
_REQUIRED_CHILD_FEATURES = frozenset({"ordered_events", "interrupt", "cancel"})
_KNOWN_CHILD_FEATURES = frozenset(
    {
        "ordered_events",
        "interrupt",
        "cancel",
        "durable_resume",
        "approval_interaction",
        "usage_metadata",
    }
)


class ProcessLauncher(Protocol):
    """Host-owned launch boundary that applies a qualified OS sandbox.

    Implementations must use argv (never a shell string), close unrelated file
    descriptors, create a dedicated session with PGID equal to the returned
    process PID, and enforce the requested sandbox profile plus WorktreeContext
    path scope before returning the child process.
    """

    def is_qualified(self, sandbox_profile_id: str) -> bool: ...

    def launch(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        worktree_context: WorktreeContext,
        environment: Mapping[str, str],
        sandbox_profile_id: str,
    ) -> subprocess.Popen[bytes]: ...


@dataclass(frozen=True, slots=True)
class CliAdapterConfig:
    executable: Path
    argv_prefix: tuple[str, ...] = ()
    environment: Mapping[str, str] = field(default_factory=dict)
    preflight_cwd: Path = Path("/")
    qualified_sandbox_profile_ids: frozenset[str] = frozenset()
    declared_optional_capabilities: frozenset[Capability] = frozenset()
    max_parallel_sessions: int = 1
    handshake_timeout_seconds: float = 3.0
    start_ack_timeout_seconds: float = 5.0
    operation_timeout_seconds: float = 1.0
    termination_grace_seconds: float = 0.5
    max_frame_bytes: int = 65536
    max_stdout_bytes: int = 4 * 1024 * 1024
    max_stderr_bytes: int = 1024 * 1024

    def __post_init__(self) -> None:
        if not isinstance(self.executable, Path) or not self.executable.is_absolute():
            raise ConfigurationInvalid("executable must be an absolute pathlib.Path")
        if not isinstance(self.preflight_cwd, Path) or not self.preflight_cwd.is_absolute():
            raise ConfigurationInvalid("preflight_cwd must be an absolute pathlib.Path")
        if not isinstance(self.argv_prefix, tuple) or any(
            not isinstance(item, str) or "\x00" in item for item in self.argv_prefix
        ):
            raise ConfigurationInvalid("argv_prefix must be a tuple of NUL-free strings")
        if not isinstance(self.environment, Mapping):
            raise ConfigurationInvalid("environment must be an explicit mapping")
        environment = dict(self.environment)
        for key, value in environment.items():
            if (
                not isinstance(key, str)
                or not key
                or "=" in key
                or "\x00" in key
                or not isinstance(value, str)
                or "\x00" in value
            ):
                raise ConfigurationInvalid("environment must map valid strings to strings")
            if _SENSITIVE_ENV_KEY.search(key):
                raise ConfigurationInvalid(f"sensitive environment variable is forbidden: {key}")
        object.__setattr__(self, "environment", MappingProxyType(environment))
        object.__setattr__(self, "qualified_sandbox_profile_ids", frozenset(self.qualified_sandbox_profile_ids))
        object.__setattr__(self, "declared_optional_capabilities", frozenset(self.declared_optional_capabilities))
        if any(not isinstance(item, str) or not item for item in self.qualified_sandbox_profile_ids):
            raise ConfigurationInvalid("qualified sandbox profile IDs must be non-empty strings")
        if self.declared_optional_capabilities - OPTIONAL_CAPABILITIES:
            raise ConfigurationInvalid("only optional executor capabilities may be configured")
        if Capability.DURABLE_RESUME in self.declared_optional_capabilities:
            raise ConfigurationInvalid("generic local CLI durable_resume is not implemented or qualified")
        if type(self.max_parallel_sessions) is not int or self.max_parallel_sessions < 1:
            raise ConfigurationInvalid("max_parallel_sessions must be a positive integer")
        for name in (
            "handshake_timeout_seconds",
            "start_ack_timeout_seconds",
            "operation_timeout_seconds",
            "termination_grace_seconds",
        ):
            value = getattr(self, name)
            if type(value) not in {int, float} or value <= 0:
                raise ConfigurationInvalid(f"{name} must be positive")
        for name in ("max_frame_bytes", "max_stdout_bytes", "max_stderr_bytes"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ConfigurationInvalid(f"{name} must be a positive integer")
        if self.max_frame_bytes < 256:
            raise ConfigurationInvalid("max_frame_bytes must be at least 256 bytes")
        if self.max_stdout_bytes < self.max_frame_bytes:
            raise ConfigurationInvalid("max_stdout_bytes must fit one maximum-size frame")

    @property
    def configuration_digest(self) -> str:
        executable_hash = hashlib.sha256()
        try:
            with self.executable.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    executable_hash.update(chunk)
            executable_sha256 = executable_hash.hexdigest()
        except OSError:
            executable_sha256 = "unavailable"
        return canonical_digest(
            {
                "executable": str(self.executable),
                "executable_sha256": executable_sha256,
                "argv_prefix": list(self.argv_prefix),
                "environment": dict(self.environment),
                "preflight_cwd": str(self.preflight_cwd),
                "protocol_version": ELP_PROTOCOL_VERSION,
                "qualified_sandbox_profile_ids": sorted(self.qualified_sandbox_profile_ids),
                "declared_optional_capabilities": sorted(item.value for item in self.declared_optional_capabilities),
                "max_parallel_sessions": self.max_parallel_sessions,
                "handshake_timeout_seconds": self.handshake_timeout_seconds,
                "start_ack_timeout_seconds": self.start_ack_timeout_seconds,
                "operation_timeout_seconds": self.operation_timeout_seconds,
                "termination_grace_seconds": self.termination_grace_seconds,
                "max_frame_bytes": self.max_frame_bytes,
                "max_stdout_bytes": self.max_stdout_bytes,
                "max_stderr_bytes": self.max_stderr_bytes,
            }
        )


@dataclass(slots=True)
class _StartRecord:
    request_digest: str
    state: StartResolutionState
    handle: SessionHandle | None = None


@dataclass(slots=True)
class _CliSession:
    handle: SessionHandle
    request: StartRequest
    request_digest: str
    hello_nonce: str
    process: subprocess.Popen[bytes]
    buffer: EventBuffer
    started_at: datetime
    started_monotonic: float
    ready_features: frozenset[str]
    process_group_cleaned: bool = False
    group_stop_lock: threading.Lock = field(default_factory=threading.Lock)
    ready_event: threading.Event = field(default_factory=threading.Event)
    start_sent: threading.Event = field(default_factory=threading.Event)
    started_event: threading.Event = field(default_factory=threading.Event)
    stdout_done: threading.Event = field(default_factory=threading.Event)
    stderr_done: threading.Event = field(default_factory=threading.Event)
    condition: threading.Condition = field(default_factory=threading.Condition)
    control_lock: threading.Lock = field(default_factory=threading.Lock)
    state: SessionState = SessionState.STARTING
    finished_at: datetime | None = None
    terminal_event: ExecutorEvent | None = None
    pending_terminal_event: ExecutorEvent | None = None
    terminal_received: bool = False
    seen_event_ids: set[str] = field(default_factory=set)
    result: ExecutorResult | None = None
    process_exit_code: int | None = None
    protocol_error: TypedAdapterError | None = None
    stderr_text: str = ""
    stderr_bytes: int = 0
    stdout_bytes: int = 0
    usage: UsageMetadata | None = None
    pending_approval_id: str | None = None
    pending_approval_response: ApprovalResponse | None = None
    approval_operations: dict[str, tuple[str, OperationReceipt]] = field(default_factory=dict)
    negotiated_capabilities: frozenset[Capability] = frozenset()
    operations: dict[tuple[str, str], OperationReceipt] = field(default_factory=dict)
    shutdown_sent: bool = False
    monitor_thread: threading.Thread | None = None
    stdout_thread: threading.Thread | None = None
    stderr_thread: threading.Thread | None = None


class CliExecutorAdapter:
    """Host-side supervisor for one operator-configured ELP/1 executable."""

    def __init__(
        self,
        config: CliAdapterConfig,
        *,
        process_launcher: ProcessLauncher | None = None,
        adapter_id: str = "cli",
        adapter_version: str = "1.0.0",
    ) -> None:
        self.config = config
        self.process_launcher = process_launcher
        self.descriptor = AdapterDescriptor(
            adapter_id=adapter_id,
            adapter_version=adapter_version,
            contract_version="executor/1",
            capabilities=frozenset(REQUIRED_CAPABILITIES | config.declared_optional_capabilities),
            max_parallel_sessions=config.max_parallel_sessions,
            config_schema_version=1,
        )
        self._sessions: dict[str, _CliSession] = {}
        self._starts: dict[str, _StartRecord] = {}
        self._lock = threading.RLock()

    def health(self, config: CliAdapterConfig | None = None) -> HealthReport:
        selected = config or self.config
        try:
            features = self._handshake_only(selected)
        except AdapterError as exc:
            return HealthReport(False, None, frozenset(), str(exc))
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return HealthReport(False, None, frozenset(), f"health handshake failed ({type(exc).__name__})")
        capabilities = self._capabilities_from_features(selected, features)
        return HealthReport(True, ELP_PROTOCOL_VERSION, capabilities)

    def preflight(
        self,
        config: CliAdapterConfig | None,
        required_capabilities: frozenset[Capability],
        sandbox_profile_id: str,
    ) -> PreflightReport:
        selected = config or self.config
        required = frozenset(required_capabilities) | REQUIRED_CAPABILITIES
        health = self.health(selected)
        missing = required - health.negotiated_capabilities
        try:
            sandbox_ok = (
                sandbox_profile_id in selected.qualified_sandbox_profile_ids
                and self.process_launcher is not None
                and self.process_launcher.is_qualified(sandbox_profile_id)
            )
        except Exception:
            sandbox_ok = False
        diagnostic = health.diagnostic
        if not sandbox_ok:
            diagnostic = "no host-qualified sandbox launcher is available for the requested profile"
        elif missing:
            diagnostic = "required capabilities are not available after ELP/1 negotiation"
        return PreflightReport(
            ready=health.healthy and sandbox_ok and not missing,
            available_capabilities=health.negotiated_capabilities,
            missing_capabilities=missing,
            sandbox_profile_id=sandbox_profile_id,
            diagnostic=diagnostic,
        )

    def start(self, request: StartRequest, idempotency_key: str) -> SessionHandle:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or "\x00" in idempotency_key:
            raise ValueError("idempotency_key must be a non-empty NUL-free string")
        request_digest = start_request_digest(request)
        with self._lock:
            previous = self._starts.get(idempotency_key)
            if previous is not None:
                if previous.request_digest != request_digest:
                    raise IdempotencyConflict("start key was reused with a different request digest")
                if previous.state is StartResolutionState.FOUND and previous.handle is not None:
                    return previous.handle
                if previous.state is StartResolutionState.UNKNOWN:
                    raise StartOutcomeUnknown("prior start outcome is ambiguous; reconcile before retry")
                # NOT_STARTED is the only safe retry case, and it reuses the
                # same engine-owned AttemptId and idempotency key.
            active = sum(1 for item in self._sessions.values() if item.result is None)
            if active >= self.descriptor.max_parallel_sessions:
                self._starts[idempotency_key] = _StartRecord(request_digest, StartResolutionState.NOT_STARTED)
                raise StartRejected("executor adapter session capacity is exhausted")
            self._starts[idempotency_key] = _StartRecord(request_digest, StartResolutionState.UNKNOWN)

        try:
            self._validate_request(request)
            sandbox_qualified = (
                self.process_launcher is not None
                and request.sandbox_profile_id in self.config.qualified_sandbox_profile_ids
                and self.process_launcher.is_qualified(request.sandbox_profile_id)
            )
        except Exception as exc:
            with self._lock:
                self._starts[idempotency_key] = _StartRecord(request_digest, StartResolutionState.NOT_STARTED)
            if isinstance(exc, AdapterError):
                raise
            raise PreflightFailed(f"sandbox qualification check failed ({type(exc).__name__})") from exc
        if not sandbox_qualified:
            with self._lock:
                self._starts[idempotency_key] = _StartRecord(request_digest, StartResolutionState.NOT_STARTED)
            raise PreflightFailed("executor start requires a host-qualified sandbox launcher")

        try:
            process = self.process_launcher.launch(
                (str(self.config.executable), *self.config.argv_prefix),
                cwd=request.worktree.absolute_path,
                worktree_context=request.worktree,
                environment=self.config.environment,
                sandbox_profile_id=request.sandbox_profile_id,
            )
        except Exception as exc:
            with self._lock:
                self._starts[idempotency_key] = _StartRecord(request_digest, StartResolutionState.NOT_STARTED)
            raise StartRejected(f"host sandbox launcher failed before start ({type(exc).__name__})") from exc

        handle = SessionHandle(
            adapter_id=self.descriptor.adapter_id,
            adapter_version=self.descriptor.adapter_version,
            handle_schema_version=1,
            session_ref=str(uuid.uuid4()),
        )
        hello_nonce = str(uuid.uuid4())
        session = _CliSession(
            handle=handle,
            request=request,
            request_digest=request_digest,
            hello_nonce=hello_nonce,
            process=process,
            buffer=EventBuffer(request.budget.max_pending_event_bytes),
            started_at=datetime.now(timezone.utc),
            started_monotonic=time.monotonic(),
            ready_features=frozenset(),
        )
        with self._lock:
            self._sessions[handle.session_ref] = session

        ready_queue: Queue[tuple[bool, Any]] = Queue(maxsize=1)
        session.stdout_thread = threading.Thread(
            target=self._stdout_worker,
            args=(session, ready_queue),
            name=f"elp1-stdout-{handle.session_ref[:8]}",
            daemon=True,
        )
        session.stderr_thread = threading.Thread(
            target=self._stderr_worker,
            args=(session,),
            name=f"elp1-stderr-{handle.session_ref[:8]}",
            daemon=True,
        )
        session.stdout_thread.start()
        session.stderr_thread.start()
        try:
            self._write_frame(process, {"frame_type": "hello", "protocol_version": ELP_PROTOCOL_VERSION, "nonce": hello_nonce})
        except (OSError, BrokenPipeError) as exc:
            self._cleanup_failed_start(session)
            with self._lock:
                self._starts[idempotency_key] = _StartRecord(request_digest, StartResolutionState.NOT_STARTED)
            raise StartRejected("could not send ELP/1 hello frame") from exc

        try:
            ready_ok, ready_value = ready_queue.get(timeout=self.config.handshake_timeout_seconds)
        except Empty as exc:
            self._cleanup_failed_start(session)
            with self._lock:
                self._starts[idempotency_key] = _StartRecord(request_digest, StartResolutionState.NOT_STARTED)
            raise StartRejected("ELP/1 ready handshake timed out before start was sent") from exc
        if not ready_ok:
            self._cleanup_failed_start(session)
            with self._lock:
                self._starts[idempotency_key] = _StartRecord(request_digest, StartResolutionState.NOT_STARTED)
            raise StartRejected(str(ready_value))

        features = frozenset(ready_value)
        session.ready_features = features
        negotiated = self._capabilities_from_features(self.config, features)
        missing_child = _REQUIRED_CHILD_FEATURES - features
        if missing_child:
            self._cleanup_failed_start(session)
            with self._lock:
                self._starts[idempotency_key] = _StartRecord(request_digest, StartResolutionState.NOT_STARTED)
            raise PreflightFailed("ELP/1 child omitted required features: " + ", ".join(sorted(missing_child)))
        if request.requires_approval_interaction and Capability.APPROVAL_INTERACTION not in negotiated:
            self._cleanup_failed_start(session)
            with self._lock:
                self._starts[idempotency_key] = _StartRecord(request_digest, StartResolutionState.NOT_STARTED)
            raise UnsupportedCapability("approved plan requires approval_interaction, but the child did not negotiate it")
        session.negotiated_capabilities = negotiated

        try:
            self._write_frame(
                process,
                {
                    "frame_type": "start",
                    "session_ref": handle.session_ref,
                    "idempotency_key": idempotency_key,
                    "request_digest": request_digest,
                    "request": start_request_to_wire(request),
                },
            )
            session.start_sent.set()
        except (OSError, BrokenPipeError, AdapterError) as exc:
            self._cleanup_failed_start(session)
            with self._lock:
                self._starts[idempotency_key] = _StartRecord(request_digest, StartResolutionState.UNKNOWN if isinstance(exc, (OSError, BrokenPipeError)) else StartResolutionState.NOT_STARTED)
            if isinstance(exc, AdapterError):
                raise
            raise StartOutcomeUnknown("start frame delivery is ambiguous") from exc

        session.monitor_thread = threading.Thread(
            target=self._monitor_worker,
            args=(session,),
            name=f"elp1-monitor-{handle.session_ref[:8]}",
            daemon=True,
        )
        session.monitor_thread.start()
        if not session.started_event.wait(self.config.start_ack_timeout_seconds):
            self._stop_session_group(session)
            with session.condition:
                session.state = SessionState.LOST
                session.protocol_error = TypedAdapterError("start_ack_timeout", "child did not confirm session_started")
                session.condition.notify_all()
            with self._lock:
                self._starts[idempotency_key] = _StartRecord(request_digest, StartResolutionState.UNKNOWN)
            raise StartOutcomeUnknown("start frame was sent but session_started was not confirmed")
        with self._lock:
            self._starts[idempotency_key] = _StartRecord(request_digest, StartResolutionState.FOUND, handle)
        return handle

    def reconcile_start(self, idempotency_key: str, request_digest: str) -> StartResolution:
        with self._lock:
            record = self._starts.get(idempotency_key)
            if record is None:
                # The generic CLI adapter has no durable start ledger. An
                # unknown key after adapter restart cannot be proven absent.
                return StartResolution(StartResolutionState.UNKNOWN)
            if record.request_digest != request_digest:
                raise IdempotencyConflict("start key was reused with a different request digest")
            if record.state is StartResolutionState.FOUND and record.handle is not None:
                return StartResolution(StartResolutionState.FOUND, record.handle)
            return StartResolution(record.state)

    def events(self, handle: SessionHandle, after_sequence: int, limit: int = 100) -> EventPage:
        session = self._get_session(handle)
        events, next_sequence, has_more = session.buffer.page(after_sequence, limit)
        return EventPage(events=events, next_sequence=next_sequence, has_more=has_more)

    def inspect(self, handle: SessionHandle) -> SessionSnapshot:
        session = self._get_session(handle)
        with session.condition:
            return SessionSnapshot(
                handle=session.handle,
                state=session.state,
                last_sequence=session.buffer.last_sequence,
                started_at=session.started_at if session.started_event.is_set() else None,
                finished_at=session.finished_at,
                terminal_result_available=session.result is not None,
            )

    def interrupt(self, handle: SessionHandle, operation_id: str) -> OperationReceipt:
        return self._request_stop(handle, operation_id, "interrupt")

    def cancel(self, handle: SessionHandle, operation_id: str) -> OperationReceipt:
        return self._request_stop(handle, operation_id, "cancel")

    def respond_to_approval(self, handle: SessionHandle, response: ApprovalResponse) -> OperationReceipt:
        session = self._get_session(handle)
        if Capability.APPROVAL_INTERACTION not in session.negotiated_capabilities:
            raise UnsupportedCapability("approval_interaction was not negotiated for this session")
        response_digest = canonical_digest({
            "request_id": response.request_id,
            "decision": response.decision,
            "operation_result_ref": response.operation_result_ref,
        })
        with session.condition:
            previous = session.approval_operations.get(response.request_id)
            if previous is not None:
                previous_digest, receipt = previous
                if previous_digest != response_digest:
                    raise ApprovalProtocolError("approval request was answered with a different broker outcome")
                return receipt
            if session.state is not SessionState.WAITING_APPROVAL or session.pending_approval_id != response.request_id:
                raise ApprovalProtocolError("approval response does not match the pending request")
            session.pending_approval_response = response
        frame = {
            "frame_type": "approval_response",
            "approval_request_id": response.request_id,
            "decision": response.decision,
        }
        if response.operation_result_ref is not None:
            frame["operation_result_ref"] = response.operation_result_ref
        try:
            self._write_session_frame(session, frame)
        except (OSError, BrokenPipeError):
            receipt = OperationReceipt(
                operation_id=f"approval:{response.request_id}",
                accepted=True,
                acknowledged=False,
                stopped=False,
                error=TypedAdapterError("approval_response_unacknowledged", "executor control channel is closed"),
            )
            with session.condition:
                session.approval_operations[response.request_id] = (response_digest, receipt)
            return receipt
        deadline = time.monotonic() + self.config.operation_timeout_seconds
        with session.condition:
            while session.pending_approval_id == response.request_id and time.monotonic() < deadline:
                session.condition.wait(max(0.0, deadline - time.monotonic()))
            acknowledged = session.pending_approval_id != response.request_id and session.pending_approval_response is None
            receipt = OperationReceipt(
                operation_id=f"approval:{response.request_id}",
                accepted=True,
                acknowledged=acknowledged,
                stopped=False,
                error=None if acknowledged else TypedAdapterError(
                    "approval_response_unacknowledged", "executor did not confirm approval_resolved"
                ),
            )
            session.approval_operations[response.request_id] = (response_digest, receipt)
            return receipt

    def collect_result(self, handle: SessionHandle) -> ExecutorResult:
        session = self._get_session(handle)
        with session.condition:
            if session.state is SessionState.LOST:
                raise SessionLost("executor session outcome is unknown")
            if session.result is None:
                raise ResultUnavailable("executor session has no verified terminal result yet")
            return session.result

    def resume(self, handle: SessionHandle, after_sequence: int = 0) -> SessionSnapshot:
        del after_sequence
        session = self._get_session(handle)
        if Capability.DURABLE_RESUME not in session.negotiated_capabilities:
            raise UnsupportedCapability("generic local CLI adapter does not provide durable_resume")
        # A live process can be inspected, but this adapter never claims that a
        # PID or process group survives adapter/host restart.
        raise UnsupportedCapability("durable_resume is not qualified for this local process adapter")

    def close(self, handle: SessionHandle) -> None:
        session = self._get_session(handle)
        if session.result is None and session.process.poll() is None:
            self.cancel(handle, f"close:{uuid.uuid4()}")

    def _handshake_only(self, config: CliAdapterConfig) -> frozenset[str]:
        self._validate_executable(config)
        process = subprocess.Popen(
            [str(config.executable), *config.argv_prefix],
            cwd=config.preflight_cwd,
            env=dict(config.environment),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            close_fds=True,
            start_new_session=True,
            bufsize=0,
        )
        ready_queue: Queue[tuple[bool, Any]] = Queue(maxsize=1)
        stderr_result: list[str] = []
        nonce = str(uuid.uuid4())
        stdout_thread = threading.Thread(
            target=self._read_ready,
            args=(process, config, ready_queue, nonce),
            daemon=True,
        )
        stderr_thread = threading.Thread(
            target=self._drain_handshake_stderr,
            args=(process, config, stderr_result),
            daemon=True,
        )
        stdout_thread.start()
        stderr_thread.start()
        try:
            self._write_frame(process, {"frame_type": "hello", "protocol_version": ELP_PROTOCOL_VERSION, "nonce": nonce}, max_frame_bytes=config.max_frame_bytes)
            ok, value = ready_queue.get(timeout=config.handshake_timeout_seconds)
            if not ok:
                raise PreflightFailed(str(value))
            missing = _REQUIRED_CHILD_FEATURES - set(value)
            if missing:
                raise PreflightFailed("ELP/1 child omitted required features: " + ", ".join(sorted(missing)))
            self._write_frame(process, {"frame_type": "shutdown"}, max_frame_bytes=config.max_frame_bytes)
            if process.stdin is not None:
                process.stdin.close()
            try:
                returncode = process.wait(timeout=config.termination_grace_seconds + config.handshake_timeout_seconds)
            except subprocess.TimeoutExpired:
                self._stop_group(process, grace=config.termination_grace_seconds)
                returncode = process.wait(timeout=1)
            self._stop_group(process, grace=config.termination_grace_seconds)
            stdout_thread.join(timeout=0.2)
            stderr_thread.join(timeout=0.2)
            extra_stdout = (
                process.stdout.read(config.max_stdout_bytes + 1)
                if process.stdout is not None else b""
            )
            if extra_stdout:
                if len(extra_stdout) > config.max_stdout_bytes:
                    raise OutputLimitExceeded("health stdout byte budget exceeded")
                raise PreflightFailed("health child wrote unexpected stdout after ready")
            _close_process_pipes(process)
            if returncode != 0:
                raise PreflightFailed("ELP/1 health child exited non-zero")
            if stderr_result:
                # Health diagnostics are not surfaced verbatim; they may
                # contain untrusted content even after redaction.
                pass
            return frozenset(value)
        except Empty as exc:
            self._stop_group(process, grace=config.termination_grace_seconds)
            raise PreflightFailed("ELP/1 ready handshake timed out") from exc
        except BaseException:
            self._stop_group(process, grace=config.termination_grace_seconds)
            stdout_thread.join(timeout=0.2)
            stderr_thread.join(timeout=0.2)
            _close_process_pipes(process)
            raise

    def _read_ready(
        self,
        process: subprocess.Popen[bytes],
        config: CliAdapterConfig,
        ready_queue: Queue[tuple[bool, Any]],
        expected_nonce: str,
    ) -> None:
        try:
            if process.stdout is None:
                raise ProtocolViolation("stdout pipe is unavailable")
            line = process.stdout.readline(config.max_frame_bytes + 1)
            if not line or len(line) > config.max_frame_bytes or not line.endswith(b"\n"):
                raise ProtocolViolation("ready frame is missing or oversized")
            frame = json.loads(line.decode("utf-8", errors="strict"))
            if not isinstance(frame, dict) or set(frame) != {"frame_type", "protocol_version", "nonce", "features"}:
                raise ProtocolViolation("ready frame has invalid fields")
            if frame["frame_type"] != "ready" or frame["protocol_version"] != ELP_PROTOCOL_VERSION:
                raise ProtocolViolation("ELP/1 ready frame version mismatch")
            if frame["nonce"] != expected_nonce:
                raise ProtocolViolation("ELP/1 handshake nonce mismatch")
            features = frame["features"]
            if not isinstance(features, list) or any(not isinstance(item, str) for item in features):
                raise ProtocolViolation("ready features must be a string array")
            if len(set(features)) != len(features) or set(features) - _KNOWN_CHILD_FEATURES:
                raise ProtocolViolation("ready frame contains duplicate or unknown features")
            ready_queue.put((True, tuple(features)))
        except BaseException as exc:
            try:
                ready_queue.put_nowait((False, exc if isinstance(exc, AdapterError) else ProtocolViolation("invalid ELP/1 ready frame")))
            except Exception:
                pass

    def _drain_handshake_stderr(
        self,
        process: subprocess.Popen[bytes],
        config: CliAdapterConfig,
        result: list[str],
    ) -> None:
        if process.stderr is None:
            return
        total = 0
        chunks: list[bytes] = []
        while True:
            chunk = process.stderr.read(4096)
            if not chunk:
                break
            total += len(chunk)
            if total > config.max_stderr_bytes:
                self._stop_group(process, grace=config.termination_grace_seconds)
                break
            chunks.append(chunk)
        result.append(_redact_text(b"".join(chunks).decode("utf-8", errors="replace")))

    def _stdout_worker(self, session: _CliSession, ready_queue: Queue[tuple[bool, Any]]) -> None:
        process = session.process
        try:
            if process.stdout is None:
                raise ProtocolViolation("stdout pipe is unavailable")
            expected_nonce = session.hello_nonce
            line = process.stdout.readline(min(session.request.budget.max_event_frame_bytes, self.config.max_frame_bytes) + 1)
            if not line or len(line) > min(session.request.budget.max_event_frame_bytes, self.config.max_frame_bytes) or not line.endswith(b"\n"):
                raise ProtocolViolation("ready frame is missing or oversized")
            frame = json.loads(line.decode("utf-8", errors="strict"))
            if not isinstance(frame, dict) or set(frame) != {"frame_type", "protocol_version", "nonce", "features"}:
                raise ProtocolViolation("ready frame has invalid fields")
            if frame["frame_type"] != "ready" or frame["protocol_version"] != ELP_PROTOCOL_VERSION or frame["nonce"] != expected_nonce:
                raise ProtocolViolation("ELP/1 ready frame version or nonce mismatch")
            features = frame["features"]
            if not isinstance(features, list) or len(set(features)) != len(features) or set(features) - _KNOWN_CHILD_FEATURES:
                raise ProtocolViolation("ready frame features are invalid")
            ready_queue.put((True, tuple(features)))
            session.ready_event.set()
            if not session.start_sent.wait(self.config.handshake_timeout_seconds + self.config.start_ack_timeout_seconds):
                return
            while True:
                line = process.stdout.readline(min(session.request.budget.max_event_frame_bytes, self.config.max_frame_bytes) + 1)
                if not line:
                    break
                session.stdout_bytes += len(line)
                if session.stdout_bytes > session.request.budget.max_stdout_bytes or session.stdout_bytes > self.config.max_stdout_bytes:
                    raise OutputLimitExceeded("stdout byte budget exceeded")
                if len(line) > min(session.request.budget.max_event_frame_bytes, self.config.max_frame_bytes) or not line.endswith(b"\n"):
                    raise OutputLimitExceeded("ELP/1 event frame is oversized or unterminated")
                try:
                    parsed = json.loads(line.decode("utf-8", errors="strict"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ProtocolViolation("ELP/1 stdout must contain valid UTF-8 JSONL") from exc
                if not isinstance(parsed, dict) or set(parsed) != {"frame_type", "event"} or parsed.get("frame_type") != "event":
                    raise ProtocolViolation("stdout may contain only ELP/1 event frames")
                with session.condition:
                    if session.terminal_received or session.terminal_event is not None:
                        raise ProtocolViolation("event appeared after terminal event")
                    expected_sequence = session.buffer.last_sequence + 1
                event = parse_executor_event(
                    parsed["event"],
                    handle=session.handle,
                    request=session.request,
                    expected_sequence=expected_sequence,
                )
                with session.condition:
                    if event.event_id in session.seen_event_ids:
                        raise ProtocolViolation("duplicate event_id in one executor session")
                    session.seen_event_ids.add(event.event_id)
                if event.kind in {
                    EventKind.SESSION_INTERRUPTED,
                    EventKind.SESSION_COMPLETED,
                    EventKind.SESSION_FAILED,
                    EventKind.SESSION_CANCELLED,
                    EventKind.SESSION_TIMED_OUT,
                }:
                    # Do not publish a terminal event until the leader and all
                    # descendants have been stopped/reaped by the host monitor.
                    with session.condition:
                        session.pending_terminal_event = event
                        session.terminal_received = True
                        session.condition.notify_all()
                    self._send_shutdown_once(session)
                else:
                    session.buffer.append(event)
                    with session.condition:
                        self._apply_event(session, event)
                        session.condition.notify_all()
                    if event.kind is EventKind.SESSION_STARTED:
                        session.started_event.set()
        except BaseException as exc:
            error = exc if isinstance(exc, AdapterError) else ProtocolViolation(f"ELP/1 reader failed ({type(exc).__name__})")
            if not session.ready_event.is_set():
                try:
                    ready_queue.put_nowait((False, error))
                    session.ready_event.set()
                except Exception:
                    pass
            with session.condition:
                if session.protocol_error is None:
                    session.protocol_error = TypedAdapterError(error.code, _redact_text(str(error)))
                session.condition.notify_all()
            self._stop_session_group(session)
        finally:
            session.stdout_done.set()
            with session.condition:
                session.condition.notify_all()

    def _stderr_worker(self, session: _CliSession) -> None:
        process = session.process
        try:
            if process.stderr is None:
                return
            chunks: list[bytes] = []
            while True:
                chunk = process.stderr.read(4096)
                if not chunk:
                    break
                session.stderr_bytes += len(chunk)
                if session.stderr_bytes > min(session.request.budget.max_stderr_bytes, self.config.max_stderr_bytes):
                    raise OutputLimitExceeded("stderr byte budget exceeded")
                chunks.append(chunk)
            session.stderr_text = _redact_text(b"".join(chunks).decode("utf-8", errors="replace"))
        except BaseException as exc:
            error = exc if isinstance(exc, AdapterError) else OutputLimitExceeded("stderr reader failed")
            with session.condition:
                if session.protocol_error is None:
                    session.protocol_error = TypedAdapterError(error.code, _redact_text(str(error)))
                session.condition.notify_all()
            self._stop_session_group(session)
        finally:
            session.stderr_done.set()

    def _monitor_worker(self, session: _CliSession) -> None:
        deadline = session.started_monotonic + session.request.budget.wall_time_seconds
        terminal_seen_at: float | None = None
        while True:
            now = time.monotonic()
            with session.condition:
                terminal = session.terminal_received or session.terminal_event is not None
                if terminal and terminal_seen_at is None:
                    terminal_seen_at = now
            if not terminal and now >= deadline:
                self._timeout_session(session)
            if terminal and session.process.poll() is None:
                if terminal_seen_at is not None and now - terminal_seen_at >= self.config.operation_timeout_seconds:
                    self._stop_session_group(session)
            if session.process.poll() is not None:
                # A child may leave descendants holding inherited pipes. Stop
                # the entire process group before waiting for EOF/reaping.
                self._stop_session_group(session)
                if session.stdout_thread is not None and session.stdout_thread is not threading.current_thread():
                    session.stdout_thread.join(timeout=0.05)
                if session.stderr_thread is not None and session.stderr_thread is not threading.current_thread():
                    session.stderr_thread.join(timeout=0.05)
                if session.stdout_done.is_set() and session.stderr_done.is_set():
                    _close_process_pipes(session.process)
                    self._finalize_session(session)
                    return
            time.sleep(0.02)

    def _timeout_session(self, session: _CliSession) -> None:
        with session.condition:
            if session.result is not None or session.terminal_received or session.terminal_event is not None:
                return
        self._stop_session_group(session)
        try:
            exit_code = session.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            exit_code = None
        with session.condition:
            if session.terminal_event is None:
                self._append_host_terminal(
                    session,
                    EventKind.SESSION_TIMED_OUT,
                    {
                        "deadline_seconds": session.request.budget.wall_time_seconds,
                        "stopped": True,
                        "exit_code": exit_code,
                    },
                )
            session.process_exit_code = exit_code
            session.finished_at = datetime.now(timezone.utc)
            session.condition.notify_all()

    def _finalize_session(self, session: _CliSession) -> None:
        with session.condition:
            if session.result is not None or session.state is SessionState.LOST:
                return
            exit_code = session.process.poll()
            session.process_exit_code = exit_code
            if session.terminal_event is None and session.pending_terminal_event is not None:
                session.buffer.append(session.pending_terminal_event)
                session.terminal_event = session.pending_terminal_event
                session.pending_terminal_event = None
            terminal = session.terminal_event
            error = session.protocol_error
            if terminal is None:
                error_code = error.code if error is not None else "missing_terminal_event"
                message = error.message if error is not None else "child exited without a terminal ELP/1 event"
                self._append_host_terminal(
                    session,
                    EventKind.SESSION_FAILED,
                    {"error_code": error_code, "message": _redact_text(message), "exit_code": exit_code},
                )
                terminal = session.terminal_event
            now = datetime.now(timezone.utc)
            session.finished_at = session.finished_at or now
            if terminal is None:
                outcome = ExecutorOutcome.FAILED
                result_error = TypedAdapterError("missing_terminal_event", "terminal event could not be recorded")
                artifacts: tuple[ArtifactRef, ...] = ()
            elif error is not None:
                outcome = ExecutorOutcome.FAILED
                result_error = error
                artifacts = ()
            elif terminal.kind is EventKind.SESSION_COMPLETED:
                artifacts = tuple(artifact_from_wire(item) for item in terminal.payload["artifacts"])
                expected_digest = terminal_result_digest(artifacts)
                if exit_code != 0 or terminal.payload["result_digest"] != expected_digest:
                    outcome = ExecutorOutcome.FAILED
                    result_error = TypedAdapterError(
                        "terminal_result_mismatch",
                        "session_completed did not match host-observed exit/result digest",
                    )
                else:
                    outcome = ExecutorOutcome.SUCCEEDED
                    result_error = None
            elif terminal.kind is EventKind.SESSION_FAILED:
                outcome = ExecutorOutcome.FAILED
                result_error = TypedAdapterError(terminal.payload["error_code"], _redact_text(terminal.payload["message"]))
                artifacts = ()
            elif terminal.kind is EventKind.SESSION_INTERRUPTED:
                outcome = ExecutorOutcome.INTERRUPTED
                result_error = None
                artifacts = ()
            elif terminal.kind is EventKind.SESSION_CANCELLED:
                outcome = ExecutorOutcome.CANCELLED
                result_error = None
                artifacts = ()
            else:
                outcome = ExecutorOutcome.TIMED_OUT
                result_error = None
                artifacts = ()
            session.state = {
                ExecutorOutcome.SUCCEEDED: SessionState.SUCCEEDED,
                ExecutorOutcome.FAILED: SessionState.FAILED,
                ExecutorOutcome.INTERRUPTED: SessionState.INTERRUPTED,
                ExecutorOutcome.CANCELLED: SessionState.CANCELLED,
                ExecutorOutcome.TIMED_OUT: SessionState.TIMED_OUT,
            }[outcome]
            session.result = ExecutorResult(
                outcome=outcome,
                exit_code=exit_code,
                started_at=session.started_at,
                finished_at=session.finished_at,
                final_sequence=session.buffer.last_sequence,
                artifacts=artifacts,
                usage=session.usage,
                error=result_error,
            )
            session.condition.notify_all()

    def _apply_event(self, session: _CliSession, event: ExecutorEvent) -> None:
        if event.kind is EventKind.SESSION_STARTED:
            session.state = SessionState.RUNNING
        elif event.kind is EventKind.APPROVAL_REQUIRED:
            if Capability.APPROVAL_INTERACTION not in session.negotiated_capabilities:
                raise ProtocolViolation("child emitted approval_required without negotiated approval_interaction")
            session.pending_approval_id = event.payload["approval_request_id"]
            session.state = SessionState.WAITING_APPROVAL
        elif event.kind is EventKind.APPROVAL_RESOLVED:
            response = session.pending_approval_response
            if (
                session.pending_approval_id != event.payload["approval_request_id"]
                or response is None
                or response.decision != event.payload["decision"]
                or response.operation_result_ref != event.payload.get("operation_result_ref")
            ):
                raise ProtocolViolation("approval_resolved does not match the host broker response")
            session.pending_approval_id = None
            session.pending_approval_response = None
            session.state = SessionState.RUNNING
        elif event.kind is EventKind.USAGE:
            if Capability.USAGE_METADATA not in session.negotiated_capabilities:
                raise ProtocolViolation("child emitted usage without negotiated usage_metadata")
            session.usage = UsageMetadata(
                input_tokens=event.payload.get("input_tokens"),
                output_tokens=event.payload.get("output_tokens"),
                total_tokens=event.payload.get("total_tokens"),
                cost_amount=event.payload.get("cost_amount"),
                currency=event.payload.get("currency"),
                measurement_source=event.payload["measurement_source"],
            )
        elif event.kind in {
            EventKind.SESSION_INTERRUPTED,
            EventKind.SESSION_COMPLETED,
            EventKind.SESSION_FAILED,
            EventKind.SESSION_CANCELLED,
            EventKind.SESSION_TIMED_OUT,
        }:
            session.terminal_event = event
            session.state = {
                EventKind.SESSION_INTERRUPTED: SessionState.INTERRUPTED,
                EventKind.SESSION_COMPLETED: SessionState.SUCCEEDED,
                EventKind.SESSION_FAILED: SessionState.FAILED,
                EventKind.SESSION_CANCELLED: SessionState.CANCELLED,
                EventKind.SESSION_TIMED_OUT: SessionState.TIMED_OUT,
            }[event.kind]

    def _request_stop(self, handle: SessionHandle, operation_id: str, operation: str) -> OperationReceipt:
        if not operation_id or "\x00" in operation_id:
            raise ValueError("operation_id must be non-empty and NUL-free")
        session = self._get_session(handle)
        key = (operation, operation_id)
        already_acknowledged = False
        with session.condition:
            previous = session.operations.get(key)
            if previous is not None:
                return previous
            if session.result is not None:
                receipt = OperationReceipt(operation_id, False, False, True, session.result.exit_code)
                session.operations[key] = receipt
                return receipt
            if session.terminal_event is not None:
                receipt = OperationReceipt(operation_id, False, False, True, session.process_exit_code)
                session.operations[key] = receipt
                return receipt
            if session.terminal_received:
                pending = session.pending_terminal_event
                expected_kind = EventKind.SESSION_INTERRUPTED if operation == "interrupt" else EventKind.SESSION_CANCELLED
                if pending is None or pending.kind is not expected_kind or pending.payload.get("operation_id") != operation_id:
                    receipt = OperationReceipt(operation_id, False, False, False)
                    session.operations[key] = receipt
                    return receipt
                # The child has acknowledged this operation. Let the monitor
                # finish process-group cleanup and publish the terminal event.
                session.state = SessionState.INTERRUPTING
                already_acknowledged = True
            else:
                session.state = SessionState.INTERRUPTING
        try:
            if not already_acknowledged:
                self._write_session_frame(session, {"frame_type": operation, "operation_id": operation_id})
        except (OSError, BrokenPipeError):
            if operation == "interrupt":
                receipt = OperationReceipt(
                    operation_id, True, False, False,
                    error=TypedAdapterError("control_channel_closed", "executor control channel is closed"),
                )
                with session.condition:
                    if session.result is None and not session.terminal_received:
                        session.state = SessionState.RUNNING
                    session.operations[key] = receipt
                return receipt
        deadline = time.monotonic() + self.config.operation_timeout_seconds
        with session.condition:
            while session.result is None and time.monotonic() < deadline:
                session.condition.wait(max(0.0, deadline - time.monotonic()))
            if session.result is not None:
                expected = ExecutorOutcome.INTERRUPTED if operation == "interrupt" else ExecutorOutcome.CANCELLED
                terminal_operation_id = (
                    session.terminal_event.payload.get("operation_id")
                    if session.terminal_event is not None else None
                )
                acknowledged = session.result.outcome is expected and terminal_operation_id == operation_id
                receipt = OperationReceipt(
                    operation_id,
                    True,
                    acknowledged,
                    session.result.outcome in {ExecutorOutcome.INTERRUPTED, ExecutorOutcome.CANCELLED, ExecutorOutcome.TIMED_OUT},
                    session.result.exit_code,
                    session.result.error,
                )
                session.operations[key] = receipt
                return receipt
        with session.condition:
            pending = session.pending_terminal_event
        if pending is not None:
            expected_kind = EventKind.SESSION_INTERRUPTED if operation == "interrupt" else EventKind.SESSION_CANCELLED
            if pending.kind is expected_kind and pending.payload.get("operation_id") == operation_id:
                self._stop_session_group(session)
                try:
                    exit_code = session.process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    exit_code = None
                receipt = OperationReceipt(operation_id, True, True, True, exit_code)
                with session.condition:
                    session.operations[key] = receipt
                    session.condition.notify_all()
                return receipt
        if operation == "interrupt":
            receipt = OperationReceipt(operation_id, True, False, False, error=TypedAdapterError("interrupt_unacknowledged", "executor did not acknowledge interrupt"))
            with session.condition:
                if session.result is None and not session.terminal_received:
                    session.state = SessionState.RUNNING
                session.operations[key] = receipt
            return receipt
        # Cancel is terminal. If the child does not acknowledge in time, the
        # host terminates/reaps the whole process group and records the fact.
        self._stop_session_group(session)
        try:
            exit_code = session.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            exit_code = None
        with session.condition:
            if session.terminal_event is None and session.pending_terminal_event is None:
                self._append_host_terminal(
                    session,
                    EventKind.SESSION_CANCELLED,
                    {"operation_id": operation_id, "stopped": True, "exit_code": exit_code},
                )
            session.process_exit_code = exit_code
            session.finished_at = datetime.now(timezone.utc)
            # The monitor finalizes after the reader threads drain. A direct
            # result is recorded here as a fallback if the process is already
            # fully reaped and the terminal event is host-generated.
            if session.stdout_done.is_set() and session.stderr_done.is_set():
                _close_process_pipes(session.process)
                self._finalize_session(session)
            receipt = OperationReceipt(
                operation_id,
                True,
                (session.terminal_event or session.pending_terminal_event) is not None
                and (session.terminal_event or session.pending_terminal_event).payload.get("operation_id") == operation_id,
                True,
                exit_code,
            )
            session.operations[key] = receipt
            session.condition.notify_all()
            return receipt

    def _append_host_terminal(self, session: _CliSession, kind: EventKind, payload: dict[str, Any]) -> None:
        if session.terminal_event is not None:
            return
        event = make_event(
            handle=session.handle,
            request=session.request,
            sequence=session.buffer.last_sequence + 1,
            kind=kind,
            payload=payload,
            occurred_at=datetime.now(timezone.utc),
        )
        session.buffer.append(event)
        session.terminal_event = event
        session.terminal_received = True
        session.state = {
            EventKind.SESSION_INTERRUPTED: SessionState.INTERRUPTED,
            EventKind.SESSION_COMPLETED: SessionState.SUCCEEDED,
            EventKind.SESSION_FAILED: SessionState.FAILED,
            EventKind.SESSION_CANCELLED: SessionState.CANCELLED,
            EventKind.SESSION_TIMED_OUT: SessionState.TIMED_OUT,
        }[kind]

    def _send_shutdown_once(self, session: _CliSession) -> None:
        with session.control_lock:
            if session.shutdown_sent:
                return
            session.shutdown_sent = True
        try:
            self._write_session_frame(session, {"frame_type": "shutdown"})
        except (OSError, BrokenPipeError):
            pass

    def _write_session_frame(self, session: _CliSession, frame: Mapping[str, Any]) -> None:
        with session.control_lock:
            self._write_frame(session.process, frame)

    def _write_frame(
        self,
        process: subprocess.Popen[bytes],
        frame: Mapping[str, Any],
        *,
        max_frame_bytes: int | None = None,
    ) -> None:
        if process.stdin is None or process.stdin.closed:
            raise BrokenPipeError("executor stdin is closed")
        encoded = (canonical_json(dict(frame)) + "\n").encode("utf-8")
        limit = self.config.max_frame_bytes if max_frame_bytes is None else max_frame_bytes
        if len(encoded) > limit:
            raise OutputLimitExceeded("host ELP/1 control frame exceeds configured frame limit")
        view = memoryview(encoded)
        while view:
            written = process.stdin.write(view)
            if not written:
                raise BrokenPipeError("executor control frame write was incomplete")
            view = view[written:]
        process.stdin.flush()

    def _validate_request(self, request: StartRequest) -> None:
        path = request.worktree.absolute_path
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise PreflightFailed("validated worktree path does not exist") from exc
        if resolved != path or not resolved.is_dir():
            raise PreflightFailed("worktree path must be a real directory without symlink traversal")
        if request.sandbox_profile_id not in self.config.qualified_sandbox_profile_ids:
            raise PreflightFailed("requested sandbox profile is not host-qualified")
        self._validate_executable(self.config)
        if request.budget.max_event_frame_bytes > self.config.max_frame_bytes:
            raise PreflightFailed("request event frame budget exceeds adapter configuration")
        if request.budget.max_stdout_bytes < request.budget.max_event_frame_bytes:
            raise PreflightFailed("request stdout budget cannot fit one maximum-size event frame")
        if request.budget.max_stdout_bytes > self.config.max_stdout_bytes:
            raise PreflightFailed("request stdout budget exceeds adapter configuration")
        if request.budget.max_stderr_bytes > self.config.max_stderr_bytes:
            raise PreflightFailed("request stderr budget exceeds adapter configuration")
        start_frame = {
            "frame_type": "start",
            "session_ref": "00000000-0000-0000-0000-000000000000",
            "idempotency_key": "x",
            "request_digest": "0" * 64,
            "request": start_request_to_wire(request),
        }
        if len((canonical_json(start_frame) + "\n").encode("utf-8")) > self.config.max_frame_bytes:
            raise PreflightFailed("normalized StartRequest exceeds the configured ELP/1 frame limit")
        if request.write_enabled:
            authorization = request.authorization
            if authorization is None:
                raise ApprovalProtocolError("write-enabled start requires a host authorization binding")
            expected = (
                request.run_id,
                request.attempt_id,
                request.plan_digest,
                request.scope_digest,
                request.worktree.worktree_id,
                request.worktree.base_sha,
                self.config.configuration_digest,
                request.sandbox_profile_id,
            )
            actual = (
                authorization.run_id,
                authorization.attempt_id,
                authorization.plan_digest,
                authorization.scope_digest,
                authorization.worktree_id,
                authorization.base_sha,
                authorization.executable_config_digest,
                authorization.sandbox_profile_id,
            )
            if actual != expected or authorization.expires_at <= datetime.now(timezone.utc):
                raise ApprovalProtocolError("host authorization is expired or does not match the execution binding")

    def _validate_executable(self, config: CliAdapterConfig) -> None:
        try:
            resolved = config.executable.resolve(strict=True)
        except OSError as exc:
            raise PreflightFailed("configured executable does not exist") from exc
        if resolved != config.executable or not config.executable.is_file() or not os.access(config.executable, os.X_OK):
            raise PreflightFailed("configured executable must be a real executable file, not a symlink")
        if not config.preflight_cwd.is_dir() or config.preflight_cwd.resolve(strict=True) != config.preflight_cwd:
            raise PreflightFailed("preflight cwd must be an existing real directory")

    def _capabilities_from_features(self, config: CliAdapterConfig, features: frozenset[str]) -> frozenset[Capability]:
        missing = _REQUIRED_CHILD_FEATURES - features
        capabilities = set(REQUIRED_CAPABILITIES)
        if not missing:
            for capability in config.declared_optional_capabilities:
                if capability.value in features:
                    capabilities.add(capability)
        return frozenset(capabilities)

    def _get_session(self, handle: SessionHandle) -> _CliSession:
        if handle.adapter_id != self.descriptor.adapter_id or handle.adapter_version != self.descriptor.adapter_version:
            raise UnknownSession("session handle belongs to a different adapter")
        with self._lock:
            session = self._sessions.get(handle.session_ref)
        if session is None:
            raise UnknownSession("executor session is unknown")
        return session

    def _cleanup_failed_start(self, session: _CliSession) -> None:
        session.start_sent.set()
        self._stop_session_group(session)
        if session.stdout_thread is not None:
            session.stdout_thread.join(timeout=1)
        if session.stderr_thread is not None:
            session.stderr_thread.join(timeout=1)
        _close_process_pipes(session.process)

    def _stop_session_group(self, session: _CliSession) -> None:
        with session.group_stop_lock:
            if session.process_group_cleaned:
                return
            session.process_group_cleaned = True
        self._stop_group(session.process, grace=self.config.termination_grace_seconds)

    def _stop_group(self, process: subprocess.Popen[bytes], *, grace: float | None = None) -> None:
        grace_seconds = self.config.termination_grace_seconds if grace is None else grace
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + grace_seconds
        while time.monotonic() < deadline:
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.01)
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            process.wait(timeout=max(1.0, grace_seconds + 0.5))
        except subprocess.TimeoutExpired:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            process.wait()


def _close_process_pipes(process: subprocess.Popen[bytes]) -> None:
    for stream in (process.stdin, process.stdout, process.stderr):
        if stream is not None and not stream.closed:
            try:
                stream.close()
            except OSError:
                pass


def _redact_text(value: str) -> str:
    """Redact common secret-shaped diagnostic fragments before retention."""
    value = re.sub(
        r"(?i)(token|secret|password|passwd|api[_-]?key|authorization)(\s*[:=]\s*)([^\s,;]+)",
        r"\1\2[REDACTED]",
        value,
    )
    value = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/-]+=*", "Bearer [REDACTED]", value)
    return value[:8192]
