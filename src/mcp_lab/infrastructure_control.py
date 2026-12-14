"""Shared authorization and action-bound infrastructure operation plans."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from mcp_lab.infrastructure_operations import (
    InfrastructureAdapter,
    InfrastructureOperationError,
    normalize_operation,
    operation_definition,
)
from mcp_lab.infrastructure_state import (
    InfrastructureTarget,
    InfrastructureTargetError,
    _target,
    get_target,
)
from mcp_lab.state import _database

_IDEMPOTENCY_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{7,127}\Z")
_CONFIRMATION = re.compile(r"[0-9a-f]{64}\Z")
_CHANNELS = {"cli", "mcp"}


@dataclass(frozen=True, slots=True)
class OperationPlan:
    id: str
    target_id: str
    operation_id: str
    risk: str
    status: str
    resource_key: str
    expires_at: str
    reused: bool
    requires_confirmation: bool
    confirmation_token: str | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def _validate_channel(channel: str) -> str:
    if not isinstance(channel, str) or channel not in _CHANNELS:
        raise InfrastructureOperationError("operation channel must be cli or mcp")
    return channel


def _event(
    connection,
    *,
    plan_id: str,
    channel: str,
    event_type: str,
    details: dict[str, Any],
    run_id: str | None = None,
) -> None:
    connection.execute(
        """INSERT INTO infrastructure_events (
               plan_id, run_id, actor, channel, event_type, details_json, recorded_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            plan_id,
            run_id,
            "local-operator" if channel == "cli" else "mcp-client",
            channel,
            event_type,
            json.dumps(details, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            _timestamp(_now()),
        ),
    )


def _plan(row, *, reused: bool, confirmation_token: str | None = None) -> OperationPlan:
    return OperationPlan(
        id=row["id"],
        target_id=row["target_id"],
        operation_id=row["operation_id"],
        risk=row["risk"],
        status=row["status"],
        resource_key=row["resource_key"],
        expires_at=row["expires_at"],
        reused=reused,
        requires_confirmation=row["risk"] in {"destructive", "critical"},
        confirmation_token=confirmation_token,
    )


def prepare_operation(
    target_id: str,
    operation_id: str,
    arguments: dict[str, Any] | None,
    idempotency_key: str,
    *,
    channel: str = "mcp",
    ttl_seconds: int = 300,
) -> OperationPlan:
    """Authorize and persist one exact operation intent; this function never executes it."""
    channel = _validate_channel(channel)
    if not isinstance(idempotency_key, str) or not _IDEMPOTENCY_KEY.fullmatch(idempotency_key):
        raise InfrastructureOperationError("idempotency_key must contain 8-128 safe characters")
    if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or not 30 <= ttl_seconds <= 900:
        raise InfrastructureOperationError("plan lifetime must be an integer from 30 through 900 seconds")
    target = get_target(target_id)
    if target is None or not target.enabled:
        raise InfrastructureTargetError("infrastructure target is unknown or disabled")
    definition, normalized, resource_key = normalize_operation(operation_id, target.provider, arguments)
    if operation_id not in target.allowed_operations:
        raise InfrastructureOperationError("operation is not granted to this target")
    if (
        target.provider == "docker"
        and target.privilege_level == "host-admin-equivalent"
        and definition.risk != "read-only"
        and not target.rootful_accepted
    ):
        raise InfrastructureOperationError("state-changing operation lacks rootful Docker privilege acceptance")

    encoded = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    arguments_sha256 = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    expires_at = _timestamp(_now() + timedelta(seconds=ttl_seconds))
    plan_id = str(uuid.uuid4())
    requires_confirmation = definition.risk in {"destructive", "critical"}
    confirmation_token = secrets.token_hex(32) if requires_confirmation else None
    confirmation_sha256 = (
        hashlib.sha256(confirmation_token.encode("ascii")).hexdigest()
        if confirmation_token is not None
        else None
    )
    status = "planned" if requires_confirmation else "confirmed"
    now = _timestamp(_now())

    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute(
            """SELECT enabled, provider, privilege_level, allowed_operations_json, rootful_accepted
               FROM infrastructure_targets WHERE id = ?""",
            (target.id,),
        ).fetchone()
        if current is None or not current["enabled"]:
            connection.rollback()
            raise InfrastructureTargetError("infrastructure target is unknown or disabled")
        if current["provider"] != target.provider:
            connection.rollback()
            raise InfrastructureTargetError("target provider changed; reload target before planning")
        try:
            current_grants = json.loads(current["allowed_operations_json"])
        except (TypeError, ValueError) as exc:
            connection.rollback()
            raise InfrastructureTargetError("stored target permissions are invalid") from exc
        if not isinstance(current_grants, list) or operation_id not in current_grants:
            connection.rollback()
            raise InfrastructureOperationError("operation grant changed; reload target permissions")
        if (
            current["provider"] == "docker"
            and current["privilege_level"] == "host-admin-equivalent"
            and definition.risk != "read-only"
            and not current["rootful_accepted"]
        ):
            connection.rollback()
            raise InfrastructureOperationError("rootful Docker privilege acceptance changed; reload target policy")
        existing = connection.execute(
            "SELECT * FROM infrastructure_plans WHERE target_id = ? AND idempotency_key = ?",
            (target.id, idempotency_key),
        ).fetchone()
        if existing is not None:
            if existing["operation_id"] != operation_id or existing["arguments_sha256"] != arguments_sha256:
                connection.rollback()
                raise InfrastructureOperationError("idempotency key was already used for a different operation")
            connection.commit()
            return _plan(existing, reused=True)
        connection.execute(
            """INSERT INTO infrastructure_plans (
                   id, target_id, operation_id, arguments_json, arguments_sha256, risk, status,
                   confirmation_sha256, idempotency_key, recovery_json, expires_at,
                   created_at, updated_at, resource_key
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)""",
            (
                plan_id, target.id, definition.id, encoded, arguments_sha256, definition.risk,
                status, confirmation_sha256, idempotency_key, expires_at, now, now, resource_key,
            ),
        )
        _event(
            connection,
            plan_id=plan_id,
            channel=channel,
            event_type="planned",
            details={
                "arguments_sha256": arguments_sha256,
                "operation_id": definition.id,
                "resource_key": resource_key,
                "risk": definition.risk,
            },
        )
        if status == "confirmed":
            _event(
                connection,
                plan_id=plan_id,
                channel=channel,
                event_type="intent_confirmed",
                details={"operation_id": definition.id, "risk": definition.risk},
            )
        row = connection.execute("SELECT * FROM infrastructure_plans WHERE id = ?", (plan_id,)).fetchone()
        connection.commit()
    return _plan(row, reused=False, confirmation_token=confirmation_token)


def confirm_operation_plan(
    plan_id: str,
    confirmation_token: str,
    *,
    channel: str = "mcp",
) -> OperationPlan:
    """Consume the one-time token for the exact destructive/critical plan."""
    channel = _validate_channel(channel)
    if not isinstance(plan_id, str) or not plan_id.strip():
        raise InfrastructureOperationError("plan_id is required")
    if not isinstance(confirmation_token, str) or not _CONFIRMATION.fullmatch(confirmation_token):
        raise InfrastructureOperationError("confirmation token is invalid")
    digest = hashlib.sha256(confirmation_token.encode("ascii")).hexdigest()
    now = _now()
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM infrastructure_plans WHERE id = ?", (plan_id,)
        ).fetchone()
        if row is None:
            connection.rollback()
            raise InfrastructureOperationError("operation plan is not registered")
        if row["status"] != "planned" or row["risk"] not in {"destructive", "critical"}:
            connection.rollback()
            raise InfrastructureOperationError("operation plan is not awaiting confirmation")
        target = connection.execute(
            """SELECT enabled, provider, privilege_level, allowed_operations_json, rootful_accepted
               FROM infrastructure_targets WHERE id = ?""",
            (row["target_id"],),
        ).fetchone()
        if target is None or not target["enabled"]:
            connection.rollback()
            raise InfrastructureTargetError("operation target is unknown or disabled")
        if target["provider"] != operation_definition(row["operation_id"]).provider:
            connection.rollback()
            raise InfrastructureTargetError("operation target provider changed")
        try:
            grants = json.loads(target["allowed_operations_json"])
        except (TypeError, ValueError) as exc:
            connection.rollback()
            raise InfrastructureTargetError("stored target permissions are invalid") from exc
        if not isinstance(grants, list) or row["operation_id"] not in grants:
            connection.rollback()
            raise InfrastructureOperationError("operation permission was revoked after planning")
        if (
            target["provider"] == "docker"
            and target["privilege_level"] == "host-admin-equivalent"
            and not target["rootful_accepted"]
        ):
            connection.rollback()
            raise InfrastructureOperationError("rootful Docker privilege acceptance was revoked")
        if row["expires_at"] <= _timestamp(now):
            connection.execute(
                "UPDATE infrastructure_plans SET status = 'expired', updated_at = ? WHERE id = ?",
                (_timestamp(now), plan_id),
            )
            _event(
                connection,
                plan_id=plan_id,
                channel=channel,
                event_type="expired",
                details={"reason": "confirmation_expired"},
            )
            connection.commit()
            raise InfrastructureOperationError("operation plan has expired")
        expected = row["confirmation_sha256"] or ""
        if not hmac.compare_digest(expected, digest):
            connection.rollback()
            raise InfrastructureOperationError("confirmation token does not match this plan")
        connection.execute(
            "UPDATE infrastructure_plans SET status = 'confirmed', updated_at = ? WHERE id = ?",
            (_timestamp(now), plan_id),
        )
        _event(
            connection,
            plan_id=plan_id,
            channel=channel,
            event_type="confirmation_consumed",
            details={"operation_id": row["operation_id"], "risk": row["risk"]},
        )
        confirmed = connection.execute(
            "SELECT * FROM infrastructure_plans WHERE id = ?", (plan_id,)
        ).fetchone()
        connection.commit()
    return _plan(confirmed, reused=False)


_ADAPTERS: dict[str, InfrastructureAdapter] = {}
_RECOVERY_LIMIT_BYTES = 8 * 1024
# The adapter bounds its own stdout at the operation's max_output_bytes; the
# JSON envelope (keys, quotes and escaping) legitimately adds to the stored
# result, so the budget check allows a fixed envelope on top of the raw bound.
_RESULT_ENVELOPE_ALLOWANCE_BYTES = 8 * 1024


def register_provider_adapter(adapter: InfrastructureAdapter) -> InfrastructureAdapter | None:
    """Register one provider adapter; the replaced adapter is returned for restoration."""
    provider = getattr(adapter, "provider", None)
    if not isinstance(provider, str) or provider not in {"docker", "compose", "linux", "network"}:
        raise InfrastructureOperationError("provider adapter declares an invalid provider")
    previous = _ADAPTERS.get(provider)
    _ADAPTERS[provider] = adapter
    return previous


def _build_default_adapter(
    provider: str, target: InfrastructureTarget
) -> InfrastructureAdapter | None:
    """Construct a default provider adapter for a registered target.

    Local targets execute through the shared bounded process runner; SSH
    targets execute through the OpenSSH transport using the target's pinned
    identity and known-hosts files under the private state credentials
    targets execute through the OpenSSH transport using the target's pinned
    identity and known-hosts files under the private state credentials
    directory. Compose projects run on the local Docker engine only (a remote
    compose target is refused), Linux hosts run bounded observations and
    allowlisted service changes, and network targets run bounded diagnostics
    and critical route changes.
    """
    from mcp_lab.infrastructure_compose import ComposeAdapter
    from mcp_lab.infrastructure_docker import DockerAdapter
    from mcp_lab.infrastructure_linux import LinuxAdapter
    from mcp_lab.infrastructure_local import LocalProcessAdapter
    from mcp_lab.infrastructure_network import NetworkAdapter
    from mcp_lab.infrastructure_ssh import RemoteProcessAdapter
    from mcp_lab.state import private_state_dir

    credentials_dir = private_state_dir() / "credentials"
    if provider == "compose":
        return ComposeAdapter()
    if provider == "docker":
        if target.endpoint == "local":
            return DockerAdapter(lambda _target: LocalProcessAdapter("docker"))
        return DockerAdapter(
            lambda _target: RemoteProcessAdapter("docker", credentials_dir=credentials_dir)
        )
    if provider == "linux":
        return LinuxAdapter(credentials_dir=credentials_dir)
    if provider == "network":
        return NetworkAdapter(credentials_dir=credentials_dir)
    return None


def _resolve_adapter(
    provider: str, target: InfrastructureTarget
) -> InfrastructureAdapter | None:
    """Return the registered adapter for a provider, or build the default."""
    adapter = _ADAPTERS.get(provider)
    if adapter is not None:
        return adapter
    return _build_default_adapter(provider, target)


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    target_id: str | None
    operation_id: str
    provider: str | None
    risk: str | None
    allowed: bool
    requires_confirmation: bool
    reasons: tuple[str, ...]


def evaluate_operation(
    target_id: str,
    operation_id: str,
    arguments: dict[str, Any] | None = None,
) -> PolicyDecision:
    """Evaluate the shared target/operation policy; this function never executes or persists."""
    target: InfrastructureTarget | None = None
    try:
        target = get_target(target_id)
    except InfrastructureTargetError:
        target = None
    definition = None
    try:
        definition = operation_definition(operation_id)
    except InfrastructureOperationError:
        definition = None
    reasons: list[str] = []
    if target is None:
        reasons.append("target_not_registered")
    elif not target.enabled:
        reasons.append("target_disabled")
    if definition is None:
        reasons.append("operation_not_registered")
    elif target is not None and target.enabled:
        if target.provider != definition.provider:
            reasons.append("provider_mismatch")
        else:
            try:
                normalize_operation(operation_id, target.provider, arguments)
            except InfrastructureOperationError:
                reasons.append("invalid_arguments")
            else:
                if operation_id not in target.allowed_operations:
                    reasons.append("operation_not_granted")
                elif (
                    target.provider == "docker"
                    and target.privilege_level == "host-admin-equivalent"
                    and definition.risk != "read-only"
                    and not target.rootful_accepted
                ):
                    reasons.append("rootful_privilege_not_accepted")
    allowed = not reasons
    requires_confirmation = (
        allowed and definition is not None and definition.risk in {"destructive", "critical"}
    )
    if requires_confirmation:
        reasons.append("confirmation_required")
    if allowed and definition is not None and definition.risk == "critical":
        reasons.append("recovery_plan_required")
    return PolicyDecision(
        target_id=target.id if target is not None else None,
        operation_id=operation_id if isinstance(operation_id, str) else repr(operation_id),
        provider=definition.provider if definition is not None else None,
        risk=definition.risk if definition is not None else None,
        allowed=allowed,
        requires_confirmation=requires_confirmation,
        reasons=tuple(reasons),
    )


def record_plan_recovery(plan_id: str, recovery: dict[str, Any], *, channel: str = "mcp") -> OperationPlan:
    """Attach the reviewed recovery path a critical plan must carry before execution."""
    channel = _validate_channel(channel)
    if not isinstance(plan_id, str) or not plan_id.strip():
        raise InfrastructureOperationError("plan_id is required")
    if not isinstance(recovery, dict):
        raise InfrastructureOperationError("recovery must be an object")
    encoded = json.dumps(recovery, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > _RECOVERY_LIMIT_BYTES:
        raise InfrastructureOperationError("recovery plan exceeds the 8 KiB budget")
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM infrastructure_plans WHERE id = ?", (plan_id,)
        ).fetchone()
        if row is None:
            connection.rollback()
            raise InfrastructureOperationError("operation plan is not registered")
        if row["status"] not in {"planned", "confirmed"}:
            connection.rollback()
            raise InfrastructureOperationError("recovery can only be recorded before execution")
        connection.execute(
            "UPDATE infrastructure_plans SET recovery_json = ?, updated_at = ? WHERE id = ?",
            (encoded, _timestamp(_now()), plan_id),
        )
        _event(
            connection,
            plan_id=plan_id,
            channel=channel,
            event_type="recovery_recorded",
            details={"operation_id": row["operation_id"], "risk": row["risk"]},
        )
        updated = connection.execute(
            "SELECT * FROM infrastructure_plans WHERE id = ?", (plan_id,)
        ).fetchone()
        connection.commit()
    return _plan(updated, reused=False)


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    plan_id: str
    run_id: str | None
    attempt: int
    status: str
    reused: bool
    result: dict[str, Any] | None = None
    error_code: str | None = None


def execute_operation_plan(plan_id: str, *, channel: str = "mcp") -> ExecutionResult:
    """Execute one confirmed plan through its registered provider adapter and record the outcome."""
    channel = _validate_channel(channel)
    if not isinstance(plan_id, str) or not plan_id.strip():
        raise InfrastructureOperationError("plan_id is required")
    now = _now()
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM infrastructure_plans WHERE id = ?", (plan_id,)
        ).fetchone()
        if row is None:
            connection.rollback()
            raise InfrastructureOperationError("operation plan is not registered")
        if row["status"] == "completed":
            run = connection.execute(
                """SELECT id, attempt, result_json FROM infrastructure_runs
                   WHERE plan_id = ? ORDER BY attempt DESC LIMIT 1""",
                (plan_id,),
            ).fetchone()
            connection.commit()
            return ExecutionResult(
                plan_id=plan_id,
                run_id=run["id"] if run is not None else None,
                attempt=int(run["attempt"]) if run is not None else 0,
                status="completed",
                reused=True,
                result=json.loads(run["result_json"]) if run is not None and run["result_json"] else None,
            )
        if row["status"] in {"failed", "cancelled", "interrupted", "expired"}:
            connection.rollback()
            raise InfrastructureOperationError(f"operation plan is {row['status']}")
        if row["status"] == "running":
            connection.rollback()
            raise InfrastructureOperationError("operation plan is already running")
        try:
            definition = operation_definition(row["operation_id"])
        except InfrastructureOperationError as exc:
            connection.rollback()
            raise InfrastructureOperationError(
                "operation plan references an unregistered operation"
            ) from exc
        stored_digest = hashlib.sha256(row["arguments_json"].encode("utf-8")).hexdigest()
        if stored_digest != row["arguments_sha256"]:
            connection.rollback()
            raise InfrastructureOperationError("stored plan arguments no longer match their digest")
        target_row = connection.execute(
            "SELECT * FROM infrastructure_targets WHERE id = ?", (row["target_id"],)
        ).fetchone()
        if target_row is None or not target_row["enabled"]:
            connection.rollback()
            raise InfrastructureTargetError("operation target is unknown or disabled")
        if target_row["provider"] != definition.provider:
            connection.rollback()
            raise InfrastructureTargetError("operation target provider changed")
        try:
            grants = json.loads(target_row["allowed_operations_json"])
        except (TypeError, ValueError) as exc:
            connection.rollback()
            raise InfrastructureTargetError("stored target permissions are invalid") from exc
        if not isinstance(grants, list) or row["operation_id"] not in grants:
            connection.rollback()
            raise InfrastructureOperationError("operation permission was revoked after planning")
        if (
            target_row["provider"] == "docker"
            and target_row["privilege_level"] == "host-admin-equivalent"
            and definition.risk != "read-only"
            and not target_row["rootful_accepted"]
        ):
            connection.rollback()
            raise InfrastructureOperationError("rootful Docker privilege acceptance was revoked")
        if row["status"] == "planned":
            connection.rollback()
            raise InfrastructureOperationError("operation plan is awaiting confirmation")
        if row["expires_at"] <= _timestamp(now):
            connection.execute(
                "UPDATE infrastructure_plans SET status = 'expired', updated_at = ? WHERE id = ?",
                (_timestamp(now), plan_id),
            )
            _event(
                connection,
                plan_id=plan_id,
                channel=channel,
                event_type="expired",
                details={"reason": "execution_expired"},
            )
            connection.commit()
            raise InfrastructureOperationError("operation plan has expired")
        if definition.risk == "critical" and not row["recovery_json"]:
            connection.rollback()
            raise InfrastructureOperationError("critical operation requires a recorded recovery plan")
        target = _target(target_row)
        adapter = _resolve_adapter(definition.provider, target)
        if adapter is None:
            connection.rollback()
            raise InfrastructureOperationError("no provider adapter is available for this operation")
        arguments = json.loads(row["arguments_json"])
        attempt_row = connection.execute(
            "SELECT COALESCE(MAX(attempt), 0) AS attempt FROM infrastructure_runs WHERE plan_id = ?",
            (plan_id,),
        ).fetchone()
        attempt = int(attempt_row["attempt"]) + 1
        run_id = str(uuid.uuid4())
        started = _timestamp(now)
        lease_expires = _timestamp(now + timedelta(seconds=definition.timeout_seconds + 60))
        lease = connection.execute(
            "SELECT run_id, expires_at FROM infrastructure_leases WHERE target_id = ? AND resource_key = ?",
            (row["target_id"], row["resource_key"]),
        ).fetchone()
        if lease is not None and lease["expires_at"] > _timestamp(now):
            active = connection.execute(
                "SELECT status FROM infrastructure_runs WHERE id = ?", (lease["run_id"],)
            ).fetchone()
            if active is not None and active["status"] == "running":
                connection.rollback()
                raise InfrastructureOperationError("resource is leased by an active run")
        connection.execute(
            """INSERT INTO infrastructure_runs (
                   id, plan_id, attempt, status, started_at, completed_at, result_json, error_code
               ) VALUES (?, ?, ?, 'running', ?, NULL, NULL, NULL)""",
            (run_id, plan_id, attempt, started),
        )
        connection.execute(
            """INSERT INTO infrastructure_leases (target_id, resource_key, run_id, expires_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT (target_id, resource_key) DO UPDATE
               SET run_id = excluded.run_id, expires_at = excluded.expires_at""",
            (row["target_id"], row["resource_key"], run_id, lease_expires),
        )
        connection.execute(
            "UPDATE infrastructure_plans SET status = 'running', updated_at = ? WHERE id = ?",
            (started, plan_id),
        )
        _event(
            connection,
            plan_id=plan_id,
            run_id=run_id,
            channel=channel,
            event_type="execution_started",
            details={
                "operation_id": row["operation_id"],
                "resource_key": row["resource_key"],
                "risk": row["risk"],
                "attempt": attempt,
                "arguments_sha256": row["arguments_sha256"],
            },
        )
        connection.commit()
    outcome: dict[str, Any] | None = None
    result_json: str | None = None
    error_code: str | None = None
    error_detail: str | None = None
    try:
        outcome = adapter.execute(target, definition.id, arguments)
        if not isinstance(outcome, dict):
            raise InfrastructureOperationError("adapter returned an invalid result")
        result_json = json.dumps(outcome, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if len(result_json.encode("utf-8")) > definition.max_output_bytes + _RESULT_ENVELOPE_ALLOWANCE_BYTES:
            raise InfrastructureOperationError("adapter result exceeds the output budget")
    except Exception as exc:
        error_code = exc.__class__.__name__
        error_detail = str(exc)[:256]
        outcome = None
        result_json = None
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        finished = _timestamp(_now())
        run_status = "completed" if error_code is None else "failed"
        connection.execute(
            """UPDATE infrastructure_runs SET status = ?, completed_at = ?, result_json = ?, error_code = ?
               WHERE id = ?""",
            (run_status, finished, result_json, error_code, run_id),
        )
        plan_status = "completed" if error_code is None else "failed"
        connection.execute(
            "UPDATE infrastructure_plans SET status = ?, updated_at = ? WHERE id = ?",
            (plan_status, finished, plan_id),
        )
        connection.execute(
            """DELETE FROM infrastructure_leases
               WHERE target_id = ? AND resource_key = ? AND run_id = ?""",
            (row["target_id"], row["resource_key"], run_id),
        )
        details: dict[str, Any] = {
            "operation_id": row["operation_id"],
            "resource_key": row["resource_key"],
            "risk": row["risk"],
            "attempt": attempt,
        }
        if error_code is None and result_json is not None:
            details["result_sha256"] = hashlib.sha256(result_json.encode("utf-8")).hexdigest()
        else:
            details["error_code"] = error_code
            details["error"] = error_detail
        _event(
            connection,
            plan_id=plan_id,
            run_id=run_id,
            channel=channel,
            event_type="execution_completed" if error_code is None else "execution_failed",
            details=details,
        )
        connection.commit()
    return ExecutionResult(
        plan_id=plan_id,
        run_id=run_id,
        attempt=attempt,
        status=plan_status,
        reused=False,
        result=outcome,
        error_code=error_code,
    )


@dataclass(frozen=True, slots=True)
class ReconciliationRecord:
    plan_id: str
    run_id: str
    attempt: int
    operation_id: str
    risk: str
    effect_observed: bool | None
    run_status: str
    plan_status: str


def reconcile_interrupted_runs(*, channel: str = "mcp") -> tuple[ReconciliationRecord, ...]:
    """Reconcile runs orphaned by a restart; never blindly replay ambiguous work.

    A run counts as orphaned when it is still marked running but its lease has
    expired or is gone, which only happens when the owning process died. Each
    orphan is observed through the provider adapter's reconcile call when one is
    registered: an observed effect completes the plan, otherwise the plan stays
    interrupted and a new plan is required. Read-only plans are not replayed
    automatically either; the operator decides.
    """
    channel = _validate_channel(channel)
    now = _timestamp(_now())
    records: list[ReconciliationRecord] = []
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        orphans = connection.execute(
            """SELECT r.id AS run_id, r.plan_id, r.attempt,
                      p.target_id, p.operation_id, p.risk, p.resource_key, p.arguments_json
               FROM infrastructure_runs r
               JOIN infrastructure_plans p ON p.id = r.plan_id
               LEFT JOIN infrastructure_leases l ON l.run_id = r.id
               WHERE r.status = 'running' AND (l.run_id IS NULL OR l.expires_at <= ?)""",
            (now,),
        ).fetchall()
        for orphan in orphans:
            effect_observed: bool | None = None
            observation_error: str | None = None
            definition = None
            try:
                definition = operation_definition(orphan["operation_id"])
            except InfrastructureOperationError:
                definition = None
            target_row = connection.execute(
                "SELECT * FROM infrastructure_targets WHERE id = ?", (orphan["target_id"],)
            ).fetchone()
            orphan_target = _target(target_row) if target_row is not None else None
            adapter = None
            if definition is not None and orphan_target is not None:
                adapter = _resolve_adapter(definition.provider, orphan_target)
            if adapter is not None and orphan_target is not None and definition is not None:
                try:
                    observation = adapter.reconcile(
                        orphan_target, definition.id, json.loads(orphan["arguments_json"])
                    )
                    if isinstance(observation, dict) and isinstance(
                        observation.get("effect_observed"), bool
                    ):
                        effect_observed = observation["effect_observed"]
                    else:
                        observation_error = "adapter reconcile returned no effect_observed flag"
                except Exception as exc:
                    observation_error = f"{exc.__class__.__name__}: {str(exc)[:256]}"
            observed = effect_observed is True
            run_status = "reconciled" if observed else "interrupted"
            plan_status = "completed" if observed else "interrupted"
            connection.execute(
                "UPDATE infrastructure_runs SET status = ?, completed_at = ?, result_json = ? WHERE id = ?",
                (
                    run_status,
                    now,
                    json.dumps({"effect_observed": effect_observed}) if effect_observed is not None else None,
                    orphan["run_id"],
                ),
            )
            connection.execute(
                "UPDATE infrastructure_plans SET status = ?, updated_at = ? WHERE id = ?",
                (plan_status, now, orphan["plan_id"]),
            )
            connection.execute(
                "DELETE FROM infrastructure_leases WHERE run_id = ? AND expires_at <= ?",
                (orphan["run_id"], now),
            )
            details: dict[str, Any] = {
                "operation_id": orphan["operation_id"],
                "risk": orphan["risk"],
                "attempt": orphan["attempt"],
                "effect_observed": effect_observed,
            }
            if observation_error is not None:
                details["observation_error"] = observation_error
            _event(
                connection,
                plan_id=orphan["plan_id"],
                run_id=orphan["run_id"],
                channel=channel,
                event_type="reconciled",
                details=details,
            )
            records.append(
                ReconciliationRecord(
                    plan_id=orphan["plan_id"],
                    run_id=orphan["run_id"],
                    attempt=int(orphan["attempt"]),
                    operation_id=orphan["operation_id"],
                    risk=orphan["risk"],
                    effect_observed=effect_observed,
                    run_status=run_status,
                    plan_status=plan_status,
                )
            )
        connection.commit()
    return tuple(records)
