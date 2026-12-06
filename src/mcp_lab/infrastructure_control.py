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
    InfrastructureOperationError,
    normalize_operation,
    operation_definition,
)
from mcp_lab.infrastructure_state import InfrastructureTargetError, get_target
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
