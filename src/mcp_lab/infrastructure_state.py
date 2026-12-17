"""MCP Lab-owned registry metadata for explicitly configured infrastructure targets."""
from __future__ import annotations

import json
import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit

from mcp_lab.state import _database

_PROVIDERS = {"docker", "compose", "linux", "network"}
_PRIVILEGE_LEVELS = {"unknown", "rootless", "host-admin-equivalent"}
_NAME = re.compile(r"[\w][\w .-]{0,63}\Z", re.UNICODE)
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_REMOTE_OPERATIONS = {
    "docker": [
        "docker.inventory",
        "docker.container.inspect",
        "docker.container.logs",
        "docker.container.stats",
        "docker.images.list",
        "docker.networks.list",
        "docker.volumes.list",
        "docker.privilege",
    ],
    "compose": ["compose.ps", "compose.config"],
    "linux": [
        "linux.host",
        "linux.modules",
        "linux.processes",
        "linux.services",
        "linux.journal",
        "linux.filesystem",
        "linux.service.status",
        "linux.service.start",
        "linux.service.stop",
        "linux.service.restart",
        "linux.service.enable",
        "linux.service.disable",
    ],
    "network": [
        "network.interfaces",
        "network.routes",
        "network.dns",
        "network.connectivity",
        "network.route.add",
        "network.route.show",
        "network.route.del",
    ],
}


@dataclass(frozen=True, slots=True)
class InfrastructureTarget:
    id: str
    name: str
    provider: str
    endpoint: str
    host_key_sha256: str | None
    privilege_level: str
    enabled: bool
    capabilities: tuple[str, ...]
    allowed_operations: tuple[str, ...]
    rootful_accepted: bool
    created_at: str
    updated_at: str


class InfrastructureTargetError(ValueError):
    """A target is invalid, unregistered or cannot be safely changed."""


def _validate_target(
    name: str,
    provider: str,
    endpoint: str,
    host_key_sha256: str | None,
    credential_ref: str | None,
    privilege_level: str,
) -> tuple[str, str, str, str, str | None, str | None, str]:
    if not isinstance(name, str):
        raise InfrastructureTargetError("target name must be a string")
    normalized_name = unicodedata.normalize("NFC", name.strip())
    if not _NAME.fullmatch(normalized_name) or any(ord(char) < 32 for char in normalized_name):
        raise InfrastructureTargetError("target name must contain 1-64 safe characters")
    if not isinstance(provider, str) or provider not in _PROVIDERS:
        raise InfrastructureTargetError("provider must be docker, compose, linux or network")
    if not isinstance(endpoint, str) or len(endpoint) > 512:
        raise InfrastructureTargetError("target endpoint is invalid")
    if endpoint == "local":
        if host_key_sha256 is not None or credential_ref is not None:
            raise InfrastructureTargetError("local targets cannot use SSH host keys or credentials")
    else:
        try:
            parsed = urlsplit(endpoint)
            host = parsed.hostname
            port = parsed.port
        except ValueError as exc:
            raise InfrastructureTargetError("SSH target endpoint is invalid") from exc
        if (
            parsed.scheme != "ssh"
            or not host
            or not parsed.username
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise InfrastructureTargetError("remote targets require ssh://user@host[:port] without paths or options")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", parsed.username):
            raise InfrastructureTargetError("SSH username is invalid")
        if port is not None and not 1 <= port <= 65535:
            raise InfrastructureTargetError("SSH port is invalid")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,253}", host):
            raise InfrastructureTargetError("SSH hostname is invalid")
        if not isinstance(host_key_sha256, str) or not _SHA256.fullmatch(host_key_sha256):
            raise InfrastructureTargetError("remote targets require a pinned host-key SHA-256")
        if not isinstance(credential_ref, str) or not _IDENTIFIER.fullmatch(credential_ref):
            raise InfrastructureTargetError("remote targets require a valid credential reference")
    if not isinstance(privilege_level, str) or privilege_level not in _PRIVILEGE_LEVELS:
        raise InfrastructureTargetError("target privilege level is invalid")
    return (
        normalized_name,
        normalized_name.casefold(),
        provider,
        endpoint,
        host_key_sha256,
        credential_ref,
        privilege_level,
    )


def _target(row) -> InfrastructureTarget:
    try:
        capabilities = json.loads(row["capabilities_json"])
        allowed_operations = json.loads(row["allowed_operations_json"])
    except (TypeError, ValueError) as exc:
        raise InfrastructureTargetError("stored target operation metadata is invalid") from exc
    if (
        not isinstance(capabilities, list)
        or any(not isinstance(item, str) for item in capabilities)
        or not isinstance(allowed_operations, list)
        or any(not isinstance(item, str) for item in allowed_operations)
    ):
        raise InfrastructureTargetError("stored target operation metadata is invalid")
    return InfrastructureTarget(
        id=row["id"],
        name=row["name"],
        provider=row["provider"],
        endpoint=row["endpoint"],
        host_key_sha256=row["host_key_sha256"],
        privilege_level=row["privilege_level"],
        enabled=bool(row["enabled"]),
        capabilities=tuple(capabilities),
        allowed_operations=tuple(allowed_operations),
        rootful_accepted=bool(row["rootful_accepted"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _validate_grants(
    provider: str,
    operations: list[str] | tuple[str, ...],
    privilege_level: str,
    rootful_accepted: bool,
) -> tuple[str, ...]:
    from mcp_lab.infrastructure_operations import operation_catalog

    if not isinstance(operations, (list, tuple)) or any(not isinstance(item, str) for item in operations):
        raise InfrastructureTargetError("allowed operations must be a list of operation IDs")
    if len(set(operations)) != len(operations):
        raise InfrastructureTargetError("allowed operations must not contain duplicates")
    definitions = {item.id: item for item in operation_catalog(provider)}
    if any(item not in definitions for item in operations):
        raise InfrastructureTargetError("allowed operation is not supported by this provider")
    if not isinstance(rootful_accepted, bool):
        raise InfrastructureTargetError("rootful acceptance must be a boolean")
    if rootful_accepted and (provider != "docker" or privilege_level != "host-admin-equivalent"):
        raise InfrastructureTargetError("rootful acceptance applies only to a rootful Docker target")
    if (
        provider == "docker"
        and privilege_level == "host-admin-equivalent"
        and not rootful_accepted
        and any(definitions[item].risk != "read-only" for item in operations)
    ):
        raise InfrastructureTargetError("state-changing grants on rootful Docker require explicit privilege acceptance")
    return tuple(sorted(operations))


def _cancel_pending_plans(connection, target_id: str, now: str, reason: str) -> None:
    """Invalidate unconsumed confirmations whenever their target policy changes."""
    # The caller holds BEGIN IMMEDIATE: event creation and status changes
    # select the same plans and commit or roll back together.
    inserted = connection.execute(
        """INSERT INTO infrastructure_events (
               plan_id, run_id, actor, channel, event_type, details_json, recorded_at
           )
           SELECT id, NULL, 'local-operator', 'cli', 'cancelled', ?, ?
           FROM infrastructure_plans WHERE target_id = ? AND status = 'planned'""",
        (json.dumps({"reason": reason}, separators=(",", ":")), now, target_id),
    )
    if inserted.rowcount == 0:
        return
    connection.execute(
        "UPDATE infrastructure_plans SET status = 'cancelled', updated_at = ? WHERE target_id = ? AND status = 'planned'",
        (now, target_id),
    )


def register_target(
    name: str,
    provider: str,
    endpoint: str,
    *,
    host_key_sha256: str | None = None,
    credential_ref: str | None = None,
    privilege_level: str = "unknown",
    allowed_operations: list[str] | tuple[str, ...] = (),
    rootful_accepted: bool = False,
) -> InfrastructureTarget:
    """Register one operator-provided target without discovery or secret material."""
    values = _validate_target(name, provider, endpoint, host_key_sha256, credential_ref, privilege_level)
    normalized_name, name_key, provider, endpoint, host_key_sha256, credential_ref, privilege_level = values
    grants = _validate_grants(provider, allowed_operations, privilege_level, rootful_accepted)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    target_id = str(uuid.uuid4())
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute(
            "SELECT id FROM infrastructure_targets WHERE name_key = ?", (name_key,)
        ).fetchone()
        if existing is not None:
            connection.rollback()
            raise InfrastructureTargetError("target name is already registered")
        connection.execute(
            """INSERT INTO infrastructure_targets (
                   id, name, name_key, provider, endpoint, host_key_sha256, credential_ref,
                   privilege_level, enabled, capabilities_json, allowed_operations_json,
                   rootful_accepted, created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)""",
            (
                target_id, normalized_name, name_key, provider, endpoint, host_key_sha256,
                credential_ref, privilege_level, json.dumps(_REMOTE_OPERATIONS[provider]),
                json.dumps(grants), int(rootful_accepted), now, now,
            ),
        )
        row = connection.execute("SELECT * FROM infrastructure_targets WHERE id = ?", (target_id,)).fetchone()
        connection.commit()
    return _target(row)


def get_target(target_id: str) -> InfrastructureTarget | None:
    if not isinstance(target_id, str) or not target_id.strip():
        raise InfrastructureTargetError("target ID must be a non-empty string")
    with _database() as connection:
        row = connection.execute("SELECT * FROM infrastructure_targets WHERE id = ?", (target_id,)).fetchone()
    return _target(row) if row is not None else None


def get_credential_ref(target_id: str) -> str | None:
    """Return the non-secret credential reference for a target, or None.

    The reference names an owner-only identity/known-hosts file under the state
    directory; the secret key material itself is never stored in SQLite.
    """
    if not isinstance(target_id, str) or not target_id.strip():
        raise InfrastructureTargetError("target ID must be a non-empty string")
    with _database() as connection:
        row = connection.execute(
            "SELECT credential_ref FROM infrastructure_targets WHERE id = ?", (target_id,)
        ).fetchone()
    return row["credential_ref"] if row is not None else None

def update_target_connection(
    target_id: str,
    endpoint: str,
    *,
    host_key_sha256: str | None = None,
    credential_ref: str | None = None,
    privilege_level: str | None = None,
    rootful_accepted: bool | None = None,
) -> InfrastructureTarget:
    """Rotate a registered target's endpoint identity or credential reference explicitly."""
    if not isinstance(target_id, str) or not target_id.strip():
        raise InfrastructureTargetError("target ID must be a non-empty string")
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute(
            "SELECT * FROM infrastructure_targets WHERE id = ?", (target_id,)
        ).fetchone()
        if current is None:
            connection.rollback()
            raise InfrastructureTargetError("infrastructure target is not registered")
        selected_privilege = current["privilege_level"] if privilege_level is None else privilege_level
        values = _validate_target(
            current["name"], current["provider"], endpoint, host_key_sha256,
            credential_ref, selected_privilege,
        )
        _, _, _, endpoint, host_key_sha256, credential_ref, privilege_level = values
        accepted = bool(current["rootful_accepted"]) if rootful_accepted is None else rootful_accepted
        grants = tuple(json.loads(current["allowed_operations_json"]))
        _validate_grants(current["provider"], grants, privilege_level, accepted)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        connection.execute(
            """UPDATE infrastructure_targets
               SET endpoint = ?, host_key_sha256 = ?, credential_ref = ?,
                   privilege_level = ?, rootful_accepted = ?, updated_at = ?
               WHERE id = ?""",
            (endpoint, host_key_sha256, credential_ref, privilege_level, int(accepted), now, target_id),
        )
        _cancel_pending_plans(connection, target_id, now, "target_connection_changed")
        row = connection.execute("SELECT * FROM infrastructure_targets WHERE id = ?", (target_id,)).fetchone()
        connection.commit()
    return _target(row)


def set_target_permissions(
    target_id: str,
    allowed_operations: list[str] | tuple[str, ...],
    *,
    rootful_accepted: bool = False,
) -> InfrastructureTarget:
    """Set the operator-approved operation allowlist for one registered target."""
    if not isinstance(target_id, str) or not target_id.strip():
        raise InfrastructureTargetError("target ID must be a non-empty string")
    if not isinstance(rootful_accepted, bool):
        raise InfrastructureTargetError("rootful acceptance must be a boolean")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute(
            "SELECT provider, privilege_level FROM infrastructure_targets WHERE id = ?", (target_id,)
        ).fetchone()
        if current is None:
            connection.rollback()
            raise InfrastructureTargetError("infrastructure target is not registered")
        grants = _validate_grants(current["provider"], allowed_operations, current["privilege_level"], rootful_accepted)
        connection.execute(
            """UPDATE infrastructure_targets
               SET allowed_operations_json = ?, rootful_accepted = ?, updated_at = ?
               WHERE id = ?""",
            (json.dumps(grants), int(rootful_accepted), now, target_id),
        )
        _cancel_pending_plans(connection, target_id, now, "target_permissions_changed")
        row = connection.execute("SELECT * FROM infrastructure_targets WHERE id = ?", (target_id,)).fetchone()
        connection.commit()
    return _target(row)


def list_targets(*, include_disabled: bool = False) -> list[InfrastructureTarget]:
    query = "SELECT * FROM infrastructure_targets"
    if not include_disabled:
        query += " WHERE enabled = 1"
    query += " ORDER BY name_key"
    with _database() as connection:
        rows = connection.execute(query).fetchall()
    return [_target(row) for row in rows]


def set_target_enabled(target_id: str, enabled: bool) -> InfrastructureTarget:
    if not isinstance(target_id, str) or not target_id.strip():
        raise InfrastructureTargetError("target ID must be a non-empty string")
    if not isinstance(enabled, bool):
        raise InfrastructureTargetError("enabled must be a boolean")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            "UPDATE infrastructure_targets SET enabled = ?, updated_at = ? WHERE id = ?",
            (int(enabled), now, target_id),
        )
        if not cursor.rowcount:
            connection.rollback()
            raise InfrastructureTargetError("infrastructure target is not registered")
        if not enabled:
            _cancel_pending_plans(connection, target_id, now, "target_disabled")
        row = connection.execute("SELECT * FROM infrastructure_targets WHERE id = ?", (target_id,)).fetchone()
        connection.commit()
    return _target(row)
