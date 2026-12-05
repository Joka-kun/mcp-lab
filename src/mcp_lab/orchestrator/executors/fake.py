"""Deterministic in-memory executor used for offline contract tests."""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from .journal import EventBuffer
from .protocol import (
    REQUIRED_CAPABILITIES,
    AdapterDescriptor,
    ApprovalProtocolError,
    ApprovalResponse,
    Capability,
    EventKind,
    ExecutorEvent,
    ExecutorOutcome,
    ExecutorResult,
    HealthReport,
    IdempotencyConflict,
    OperationReceipt,
    PreflightFailed,
    PreflightReport,
    ResultUnavailable,
    SessionHandle,
    SessionLost,
    SessionSnapshot,
    SessionState,
    StartRejected,
    StartRequest,
    StartResolution,
    StartResolutionState,
    TypedAdapterError,
    UnsupportedCapability,
    UnknownSession,
    UsageMetadata,
    ArtifactRef,
    canonical_digest,
    make_event,
    start_request_digest,
    terminal_result_digest,
)


@dataclass(slots=True)
class _FakeSession:
    handle: SessionHandle
    request: StartRequest
    buffer: EventBuffer
    state: SessionState
    started_at: datetime
    finished_at: datetime | None = None
    terminal_event: ExecutorEvent | None = None
    result: ExecutorResult | None = None
    usage: UsageMetadata | None = None
    pending_approval_id: str | None = None
    operations: dict[tuple[str, str], OperationReceipt] = field(default_factory=dict)
    approval_operations: dict[str, tuple[str, OperationReceipt]] = field(default_factory=dict)
    lock: threading.RLock = field(default_factory=threading.RLock)


class FakeExecutorAdapter:
    """A deterministic adapter with no subprocess, network or model dependency."""

    def __init__(
        self,
        *,
        adapter_id: str = "fake",
        adapter_version: str = "1.0.0",
        supports_durable_resume: bool = False,
        supports_approval_interaction: bool = False,
        supports_usage_metadata: bool = False,
        qualified_sandbox_profile_ids: frozenset[str] = frozenset({"test-sandbox"}),
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        optional = set()
        if supports_durable_resume:
            optional.add(Capability.DURABLE_RESUME)
        if supports_approval_interaction:
            optional.add(Capability.APPROVAL_INTERACTION)
        if supports_usage_metadata:
            optional.add(Capability.USAGE_METADATA)
        self.descriptor = AdapterDescriptor(
            adapter_id=adapter_id,
            adapter_version=adapter_version,
            contract_version="executor/1",
            capabilities=frozenset(REQUIRED_CAPABILITIES | optional),
            max_parallel_sessions=16,
            config_schema_version=1,
        )
        self._qualified_sandbox_profiles = frozenset(qualified_sandbox_profile_ids)
        self._clock = clock or (lambda: datetime(2026, 1, 1, tzinfo=timezone.utc))
        self._sessions: dict[str, _FakeSession] = {}
        self._starts: dict[str, tuple[str, SessionHandle]] = {}
        self._lock = threading.RLock()

    def health(self, config: object | None = None) -> HealthReport:
        del config
        return HealthReport(
            healthy=True,
            protocol_version="elp/1",
            negotiated_capabilities=self.descriptor.capabilities,
        )

    def preflight(
        self,
        config: object | None,
        required_capabilities: frozenset[Capability],
        sandbox_profile_id: str,
    ) -> PreflightReport:
        del config
        required = frozenset(required_capabilities) | REQUIRED_CAPABILITIES
        missing = required - self.descriptor.capabilities
        if sandbox_profile_id not in self._qualified_sandbox_profiles:
            return PreflightReport(
                ready=False,
                available_capabilities=self.descriptor.capabilities,
                missing_capabilities=missing,
                sandbox_profile_id=sandbox_profile_id,
                diagnostic="sandbox profile is not host-qualified for this fake adapter",
            )
        return PreflightReport(
            ready=not missing,
            available_capabilities=self.descriptor.capabilities,
            missing_capabilities=missing,
            sandbox_profile_id=sandbox_profile_id,
            diagnostic=None if not missing else "required capability is not supported",
        )

    def start(self, request: StartRequest, idempotency_key: str) -> SessionHandle:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or "\x00" in idempotency_key:
            raise ValueError("idempotency_key must be a non-empty NUL-free string")
        request_digest = start_request_digest(request)
        with self._lock:
            previous = self._starts.get(idempotency_key)
            if previous is not None:
                previous_digest, previous_handle = previous
                if previous_digest != request_digest:
                    raise IdempotencyConflict("start key was reused with a different request digest")
                return previous_handle
            active = sum(1 for item in self._sessions.values() if item.result is None)
            if active >= self.descriptor.max_parallel_sessions:
                raise StartRejected("fake adapter session capacity is exhausted")
            if request.sandbox_profile_id not in self._qualified_sandbox_profiles:
                raise PreflightFailed("requested sandbox profile is not qualified")
            if request.requires_approval_interaction and Capability.APPROVAL_INTERACTION not in self.descriptor.capabilities:
                raise UnsupportedCapability("approved plan requires unsupported approval_interaction")
            self._validate_authorization(request)
            session_ref = str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"{self.descriptor.adapter_id}:{self.descriptor.adapter_version}:{idempotency_key}:{request_digest}",
            ))
            handle = SessionHandle(
                adapter_id=self.descriptor.adapter_id,
                adapter_version=self.descriptor.adapter_version,
                handle_schema_version=1,
                session_ref=session_ref,
            )
            started_at = self._clock().astimezone(timezone.utc)
            session = _FakeSession(
                handle=handle,
                request=request,
                buffer=EventBuffer(request.budget.max_pending_event_bytes),
                state=SessionState.STARTING,
                started_at=started_at,
            )
            self._sessions[session_ref] = session
            self._starts[idempotency_key] = (request_digest, handle)
            self._append(session, EventKind.SESSION_STARTED, {
                "protocol_version": "elp/1",
                "request_digest": request_digest,
            })
            session.state = SessionState.RUNNING
            return handle

    def reconcile_start(self, idempotency_key: str, request_digest: str) -> StartResolution:
        with self._lock:
            previous = self._starts.get(idempotency_key)
            if previous is None:
                # The in-memory fake cannot prove that a prior process/adapter
                # instance never started this key.
                return StartResolution(StartResolutionState.UNKNOWN)
            known_digest, handle = previous
            if known_digest != request_digest:
                raise IdempotencyConflict("start key was reused with a different request digest")
            return StartResolution(StartResolutionState.FOUND, handle)

    def events(self, handle: SessionHandle, after_sequence: int, limit: int = 100):
        session = self._get_session(handle)
        events, next_sequence, has_more = session.buffer.page(after_sequence, limit)
        from .protocol import EventPage
        return EventPage(events=events, next_sequence=next_sequence, has_more=has_more)

    def inspect(self, handle: SessionHandle) -> SessionSnapshot:
        session = self._get_session(handle)
        with session.lock:
            return SessionSnapshot(
                handle=session.handle,
                state=session.state,
                last_sequence=session.buffer.last_sequence,
                started_at=session.started_at,
                finished_at=session.finished_at,
                terminal_result_available=session.result is not None,
            )

    def emit_event(self, handle: SessionHandle, kind: EventKind | str, payload: dict) -> ExecutorEvent:
        """Append a scripted event; exposed intentionally for deterministic fixtures."""
        session = self._get_session(handle)
        event_kind = kind if isinstance(kind, EventKind) else EventKind(kind)
        with session.lock:
            if session.terminal_event is not None:
                raise ValueError("cannot append an event after a terminal event")
            if event_kind is EventKind.APPROVAL_REQUIRED and Capability.APPROVAL_INTERACTION not in self.descriptor.capabilities:
                raise UnsupportedCapability("fake adapter did not declare approval_interaction")
            if event_kind is EventKind.USAGE and Capability.USAGE_METADATA not in self.descriptor.capabilities:
                raise UnsupportedCapability("fake adapter did not declare usage_metadata")
            event = self._append(session, event_kind, payload)
            self._apply_event(session, event)
            return event

    def request_approval(
        self,
        handle: SessionHandle,
        *,
        approval_request_id: str,
        action: str,
        target: str,
        canonical_args_digest: str,
        risk_tier: str,
        expires_at: datetime,
        explanation: str,
    ) -> ExecutorEvent:
        return self.emit_event(
            handle,
            EventKind.APPROVAL_REQUIRED,
            {
                "approval_request_id": approval_request_id,
                "action": action,
                "target": target,
                "canonical_args_digest": canonical_args_digest,
                "risk_tier": risk_tier,
                "expires_at": expires_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
                "explanation": explanation,
            },
        )

    def respond_to_approval(self, handle: SessionHandle, response: ApprovalResponse) -> OperationReceipt:
        if Capability.APPROVAL_INTERACTION not in self.descriptor.capabilities:
            raise UnsupportedCapability("approval_interaction is not supported")
        session = self._get_session(handle)
        response_digest = canonical_digest({
            "request_id": response.request_id,
            "decision": response.decision,
            "operation_result_ref": response.operation_result_ref,
        })
        with session.lock:
            previous = session.approval_operations.get(response.request_id)
            if previous is not None:
                previous_digest, receipt = previous
                if previous_digest != response_digest:
                    raise ValueError("approval request was answered with a different broker outcome")
                return receipt
            if session.state is not SessionState.WAITING_APPROVAL or session.pending_approval_id != response.request_id:
                raise ValueError("approval response does not match the pending request")
            self._append(session, EventKind.APPROVAL_RESOLVED, {
                "approval_request_id": response.request_id,
                "decision": response.decision,
                **({"operation_result_ref": response.operation_result_ref} if response.operation_result_ref is not None else {}),
            })
            session.pending_approval_id = None
            session.state = SessionState.RUNNING
            receipt = OperationReceipt(
                operation_id=f"approval:{response.request_id}",
                accepted=True,
                acknowledged=True,
                stopped=False,
            )
            session.approval_operations[response.request_id] = (response_digest, receipt)
            return receipt

    def set_usage(self, handle: SessionHandle, usage: UsageMetadata) -> ExecutorEvent:
        if Capability.USAGE_METADATA not in self.descriptor.capabilities:
            raise UnsupportedCapability("usage_metadata is not supported")
        payload = {"measurement_source": usage.measurement_source}
        for name in ("input_tokens", "output_tokens", "total_tokens", "cost_amount", "currency"):
            value = getattr(usage, name)
            if value is not None:
                payload[name] = value
        event = self.emit_event(handle, EventKind.USAGE, payload)
        session = self._get_session(handle)
        with session.lock:
            session.usage = usage
        return event

    def complete(self, handle: SessionHandle, artifacts: tuple[ArtifactRef, ...] = ()) -> ExecutorResult:
        session = self._get_session(handle)
        payload = {
            "exit_code": 0,
            "result_digest": terminal_result_digest(artifacts),
            "artifacts": [item.to_dict() for item in artifacts],
        }
        self.emit_event(handle, EventKind.SESSION_COMPLETED, payload)
        return self.collect_result(handle)

    def fail(self, handle: SessionHandle, error_code: str, message: str, *, exit_code: int | None = 1) -> ExecutorResult:
        self.emit_event(handle, EventKind.SESSION_FAILED, {
            "error_code": error_code,
            "message": message,
            "exit_code": exit_code,
        })
        return self.collect_result(handle)

    def interrupt(self, handle: SessionHandle, operation_id: str) -> OperationReceipt:
        return self._stop(handle, operation_id, EventKind.SESSION_INTERRUPTED, ExecutorOutcome.INTERRUPTED)

    def cancel(self, handle: SessionHandle, operation_id: str) -> OperationReceipt:
        return self._stop(handle, operation_id, EventKind.SESSION_CANCELLED, ExecutorOutcome.CANCELLED)

    def collect_result(self, handle: SessionHandle) -> ExecutorResult:
        session = self._get_session(handle)
        with session.lock:
            if session.state is SessionState.LOST:
                raise SessionLost("fake session is lost")
            if session.result is None:
                raise ResultUnavailable("executor session has no terminal result")
            return session.result

    def resume(self, handle: SessionHandle, after_sequence: int = 0) -> SessionSnapshot:
        if Capability.DURABLE_RESUME not in self.descriptor.capabilities:
            raise UnsupportedCapability("durable_resume is not supported")
        # The fake is deliberately deterministic and keeps its complete session
        # record in memory; this simulates a qualified durable adapter contract.
        session = self._get_session(handle)
        session.buffer.page(after_sequence, 1)
        return self.inspect(handle)

    def close(self, handle: SessionHandle) -> None:
        self._get_session(handle)

    def _stop(
        self,
        handle: SessionHandle,
        operation_id: str,
        event_kind: EventKind,
        outcome: ExecutorOutcome,
    ) -> OperationReceipt:
        if not operation_id or "\x00" in operation_id:
            raise ValueError("operation_id must be non-empty and NUL-free")
        session = self._get_session(handle)
        key = (event_kind.value, operation_id)
        with session.lock:
            if key in session.operations:
                return session.operations[key]
            if session.result is not None:
                receipt = OperationReceipt(operation_id, False, False, True, session.result.exit_code)
                session.operations[key] = receipt
                return receipt
            exit_code = 0
            terminal_event = self._append(session, event_kind, {
                "operation_id": operation_id,
                "stopped": True,
                "exit_code": exit_code,
            })
            session.terminal_event = terminal_event
            session.state = {
                ExecutorOutcome.INTERRUPTED: SessionState.INTERRUPTED,
                ExecutorOutcome.CANCELLED: SessionState.CANCELLED,
            }[outcome]
            now = self._clock().astimezone(timezone.utc)
            session.finished_at = now
            session.result = ExecutorResult(
                outcome=outcome,
                exit_code=exit_code,
                started_at=session.started_at,
                finished_at=now,
                final_sequence=session.buffer.last_sequence,
                usage=session.usage,
            )
            receipt = OperationReceipt(operation_id, True, True, True, exit_code)
            session.operations[key] = receipt
            return receipt

    def _append(self, session: _FakeSession, kind: EventKind, payload: dict) -> ExecutorEvent:
        sequence = session.buffer.last_sequence + 1
        event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{session.handle.session_ref}:{sequence}:{canonical_digest(payload)}"))
        occurred_at = session.started_at + timedelta(microseconds=sequence)
        event = make_event(
            handle=session.handle,
            request=session.request,
            sequence=sequence,
            kind=kind,
            payload=payload,
            occurred_at=occurred_at,
            event_id=event_id,
        )
        session.buffer.append(event, timeout=0.0)
        return event

    def _apply_event(self, session: _FakeSession, event: ExecutorEvent) -> None:
        if event.kind is EventKind.APPROVAL_REQUIRED:
            if Capability.APPROVAL_INTERACTION not in self.descriptor.capabilities:
                raise UnsupportedCapability("fake adapter did not declare approval_interaction")
            session.pending_approval_id = event.payload["approval_request_id"]
            session.state = SessionState.WAITING_APPROVAL
            return
        if event.kind is EventKind.USAGE:
            session.usage = UsageMetadata(
                input_tokens=event.payload.get("input_tokens"),
                output_tokens=event.payload.get("output_tokens"),
                total_tokens=event.payload.get("total_tokens"),
                cost_amount=event.payload.get("cost_amount"),
                currency=event.payload.get("currency"),
                measurement_source=event.payload["measurement_source"],
            )
            return
        if event.kind not in {
            EventKind.SESSION_INTERRUPTED,
            EventKind.SESSION_COMPLETED,
            EventKind.SESSION_FAILED,
            EventKind.SESSION_CANCELLED,
            EventKind.SESSION_TIMED_OUT,
        }:
            return
        if event.kind is EventKind.SESSION_COMPLETED:
            artifacts = tuple(ArtifactRef(**item) for item in event.payload["artifacts"])
            expected = terminal_result_digest(artifacts)
            if event.payload["result_digest"] != expected:
                session.state = SessionState.FAILED
                session.finished_at = self._clock().astimezone(timezone.utc)
                session.result = ExecutorResult(
                    outcome=ExecutorOutcome.FAILED,
                    exit_code=1,
                    started_at=session.started_at,
                    finished_at=session.finished_at,
                    final_sequence=session.buffer.last_sequence,
                    error=TypedAdapterError("result_digest_mismatch", "terminal result digest does not match artifacts"),
                    usage=session.usage,
                )
                session.terminal_event = event
                return
            outcome = ExecutorOutcome.SUCCEEDED
            exit_code = 0
        elif event.kind is EventKind.SESSION_INTERRUPTED:
            outcome, exit_code = ExecutorOutcome.INTERRUPTED, event.payload["exit_code"]
        elif event.kind is EventKind.SESSION_CANCELLED:
            outcome, exit_code = ExecutorOutcome.CANCELLED, event.payload["exit_code"]
        elif event.kind is EventKind.SESSION_TIMED_OUT:
            outcome, exit_code = ExecutorOutcome.TIMED_OUT, event.payload["exit_code"]
        else:
            outcome, exit_code = ExecutorOutcome.FAILED, event.payload.get("exit_code")
        now = self._clock().astimezone(timezone.utc)
        session.state = {
            ExecutorOutcome.SUCCEEDED: SessionState.SUCCEEDED,
            ExecutorOutcome.FAILED: SessionState.FAILED,
            ExecutorOutcome.INTERRUPTED: SessionState.INTERRUPTED,
            ExecutorOutcome.CANCELLED: SessionState.CANCELLED,
            ExecutorOutcome.TIMED_OUT: SessionState.TIMED_OUT,
        }[outcome]
        session.finished_at = now
        session.terminal_event = event
        session.result = ExecutorResult(
            outcome=outcome,
            exit_code=exit_code,
            started_at=session.started_at,
            finished_at=now,
            final_sequence=session.buffer.last_sequence,
            artifacts=tuple(ArtifactRef(**item) for item in event.payload.get("artifacts", [])),
            usage=session.usage,
            error=(
                TypedAdapterError(event.payload["error_code"], event.payload["message"])
                if event.kind is EventKind.SESSION_FAILED else None
            ),
        )

    def _get_session(self, handle: SessionHandle) -> _FakeSession:
        if handle.adapter_id != self.descriptor.adapter_id or handle.adapter_version != self.descriptor.adapter_version:
            raise UnknownSession("session handle belongs to a different adapter")
        try:
            return self._sessions[handle.session_ref]
        except KeyError as exc:
            raise UnknownSession("executor session is unknown") from exc

    @staticmethod
    def _validate_authorization(request: StartRequest) -> None:
        if not request.write_enabled:
            return
        authorization = request.authorization
        if authorization is None:
            raise ApprovalProtocolError("write-enabled start requires host authorization")
        expected = (
            request.run_id,
            request.attempt_id,
            request.plan_digest,
            request.scope_digest,
            request.worktree.worktree_id,
            request.worktree.base_sha,
            request.sandbox_profile_id,
        )
        actual = (
            authorization.run_id,
            authorization.attempt_id,
            authorization.plan_digest,
            authorization.scope_digest,
            authorization.worktree_id,
            authorization.base_sha,
            authorization.sandbox_profile_id,
        )
        if actual != expected or authorization.expires_at <= datetime.now(timezone.utc):
            raise ApprovalProtocolError("host authorization does not match or has expired")

