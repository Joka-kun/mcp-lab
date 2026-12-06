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
    "docker": ["docker.inventory", "docker.inspect", "docker.logs", "docker.stats"],
    "compose": ["compose.inventory", "compose.config"],
    "linux": ["linux.host", "linux.processes", "linux.services", "linux.journal"],
    "network": ["network.interfaces", "network.routes", "network.dns", "network.connectivity"],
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
    except (TypeError, ValueError) as exc:
        raise InfrastructureTargetError("stored target capabilities are invalid") from exc
    if not isinstance(capabilities, list) or any(not isinstance(item, str) for item in capabilities):
        raise InfrastructureTargetError("stored target capabilities are invalid")
    return InfrastructureTarget(
        id=row["id"],
        name=row["name"],
        provider=row["provider"],
        endpoint=row["endpoint"],
        host_key_sha256=row["host_key_sha256"],
        privilege_level=row["privilege_level"],
        enabled=bool(row["enabled"]),
        capabilities=tuple(capabilities),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def register_target(
    name: str,
    provider: str,
    endpoint: str,
    *,
    host_key_sha256: str | None = None,
    credential_ref: str | None = None,
    privilege_level: str = "unknown",
) -> InfrastructureTarget:
    """Register one operator-provided target without discovery or secret material."""
    values = _validate_target(name, provider, endpoint, host_key_sha256, credential_ref, privilege_level)
    normalized_name, name_key, provider, endpoint, host_key_sha256, credential_ref, privilege_level = values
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
                   privilege_level, enabled, capabilities_json, created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)""",
            (
                target_id, normalized_name, name_key, provider, endpoint, host_key_sha256,
                credential_ref, privilege_level, json.dumps(_REMOTE_OPERATIONS[provider]), now, now,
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


def update_target_connection(
    target_id: str,
    endpoint: str,
    *,
    host_key_sha256: str | None = None,
    credential_ref: str | None = None,
    privilege_level: str = "unknown",
) -> InfrastructureTarget:
    """Rotate a registered target's endpoint identity or credential reference explicitly."""
    if not isinstance(target_id, str) or not target_id.strip():
        raise InfrastructureTargetError("target ID must be a non-empty string")
    with _database() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute(
            "SELECT name, provider FROM infrastructure_targets WHERE id = ?", (target_id,)
        ).fetchone()
        if current is None:
            connection.rollback()
            raise InfrastructureTargetError("infrastructure target is not registered")
        values = _validate_target(
            current["name"], current["provider"], endpoint, host_key_sha256,
            credential_ref, privilege_level,
        )
        _, _, _, endpoint, host_key_sha256, credential_ref, privilege_level = values
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        connection.execute(
            """UPDATE infrastructure_targets
               SET endpoint = ?, host_key_sha256 = ?, credential_ref = ?,
                   privilege_level = ?, updated_at = ?
               WHERE id = ?""",
            (endpoint, host_key_sha256, credential_ref, privilege_level, now, target_id),
        )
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
        row = connection.execute("SELECT * FROM infrastructure_targets WHERE id = ?", (target_id,)).fetchone()
        connection.commit()
    return _target(row)
