"""Strict runtime loader for the versioned MCP Lab configuration."""
from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

from mcp_lab_auth import Principal
from mcp_lab_contracts import BackendRegistry, BackendSpec, ToolContract, ToolRoute

_TUNNEL_ID = re.compile(r"^tunnel_(?:[a-z0-9]{4}_)?[a-z0-9]{32}$")
_PROFILE_ID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_PRINCIPAL_ID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_SECRET_REF = re.compile(r"^(?:env:[A-Z_][A-Z0-9_]*|file:/[^\s]+)$")
_MAX_CONFIG_BYTES = 1024 * 1024


class ConfigError(ValueError):
    """Raised when the runtime configuration is missing, unsafe or invalid."""


@dataclass(frozen=True, slots=True)
class PlatformConfig:
    path: Path
    tunnel_profile: str
    tunnel_id: str
    runtime_api_key_ref: str
    registry: BackendRegistry
    principals: Mapping[str, Principal]
    transports: tuple[str, ...]
    http_enabled: bool
    http_host: str
    http_port: int


def _reject_constant(value: str) -> None:
    raise ConfigError(f"non-standard JSON numeric constant is forbidden: {value}")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ConfigError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _object(
    value: Any,
    path: str,
    required: set[str],
    optional: set[str] | None = None,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{path} must be an object")
    optional = optional or set()
    missing = required - set(value)
    extra = set(value) - required - optional
    if missing:
        raise ConfigError(f"{path} is missing required fields: {', '.join(sorted(missing))}")
    if extra:
        raise ConfigError(f"{path} contains unsupported fields: {', '.join(sorted(extra))}")
    return value


def _string(value: Any, path: str, *, non_empty: bool = True) -> str:
    if not isinstance(value, str) or (non_empty and not value.strip()) or "\x00" in value:
        raise ConfigError(f"{path} must be a valid string")
    return value


def _load_json(path: Path) -> dict[str, Any]:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise ConfigError(f"configuration file is not accessible or is a symlink: {path}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ConfigError("configuration path must be a regular file")
        if info.st_size > _MAX_CONFIG_BYTES:
            raise ConfigError("configuration file exceeds 1 MiB")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw_bytes = handle.read(_MAX_CONFIG_BYTES + 1)
        if len(raw_bytes) > _MAX_CONFIG_BYTES:
            raise ConfigError("configuration file exceeds 1 MiB")
        raw = raw_bytes.decode("utf-8")
        value = json.loads(
            raw,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ConfigError("configuration file is not valid UTF-8 JSON") from exc
    finally:
        if fd >= 0:
            os.close(fd)
    if not isinstance(value, dict):
        raise ConfigError("configuration root must be an object")
    return value


def load_platform_config(path: str | Path) -> PlatformConfig:
    """Load strict config, build contracts and freeze the backend registry."""
    config_path = Path(path).expanduser()
    data = _load_json(config_path)
    root = _object(data, "config", {"schema_version", "tunnel", "gateway", "agents"})
    if root["schema_version"] != 1:
        raise ConfigError("unsupported config schema_version")

    tunnel = _object(
        root["tunnel"],
        "tunnel",
        {"profile", "tunnel_id", "runtime_api_key_ref"},
    )
    profile = _string(tunnel["profile"], "tunnel.profile")
    tunnel_id = _string(tunnel["tunnel_id"], "tunnel.tunnel_id")
    key_ref = _string(tunnel["runtime_api_key_ref"], "tunnel.runtime_api_key_ref")
    if not _PROFILE_ID.fullmatch(profile):
        raise ConfigError("tunnel.profile is invalid")
    if not _TUNNEL_ID.fullmatch(tunnel_id):
        raise ConfigError("tunnel.tunnel_id is invalid")
    if not _SECRET_REF.fullmatch(key_ref):
        raise ConfigError("tunnel.runtime_api_key_ref must be env:NAME or file:/absolute/path")

    gateway_data = _object(
        root["gateway"],
        "gateway",
        {"backends", "routes"},
        {"startup_timeout_seconds", "request_timeout_seconds"},
    )
    backends_data = gateway_data["backends"]
    routes_data = gateway_data["routes"]
    if not isinstance(backends_data, list) or not backends_data:
        raise ConfigError("gateway.backends must be a non-empty array")
    if not isinstance(routes_data, list):
        raise ConfigError("gateway.routes must be an array")
    default_startup = gateway_data.get("startup_timeout_seconds", 15)
    default_request = gateway_data.get("request_timeout_seconds", 30)
    for name, value in (("startup_timeout_seconds", default_startup), ("request_timeout_seconds", default_request)):
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 300:
            raise ConfigError(f"gateway.{name} must be between 1 and 300")

    registry = BackendRegistry()
    for index, raw_backend in enumerate(backends_data):
        location = f"gateway.backends[{index}]"
        item = _object(
            raw_backend,
            location,
            {"id", "transport"},
            {"command", "url", "env_allowlist", "startup_timeout_seconds", "request_timeout_seconds"},
        )
        kwargs = dict(item)
        kwargs.setdefault("startup_timeout_seconds", default_startup)
        kwargs.setdefault("request_timeout_seconds", default_request)
        if "command" in kwargs:
            if not isinstance(kwargs["command"], list):
                raise ConfigError(f"{location}.command must be an argv array")
            kwargs["command"] = tuple(kwargs["command"])
        if "env_allowlist" in kwargs:
            if not isinstance(kwargs["env_allowlist"], list):
                raise ConfigError(f"{location}.env_allowlist must be an array")
            kwargs["env_allowlist"] = tuple(kwargs["env_allowlist"])
        try:
            registry.register_backend(BackendSpec(**kwargs))
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{location} is invalid: {exc}") from exc

    for index, raw_route in enumerate(routes_data):
        location = f"gateway.routes[{index}]"
        item = _object(raw_route, location, {"contract", "backend_id", "upstream_name"})
        raw_contract = _object(
            item["contract"],
            f"{location}.contract",
            {"name", "description", "permission", "input_schema"},
            {"timeout_seconds", "max_output_bytes"},
        )
        try:
            contract = ToolContract(**raw_contract)
            route = ToolRoute(
                contract=contract,
                backend_id=_string(item["backend_id"], f"{location}.backend_id"),
                upstream_name=_string(item["upstream_name"], f"{location}.upstream_name"),
            )
            registry.register_route(route)
        except (TypeError, ValueError, KeyError) as exc:
            raise ConfigError(f"{location} is invalid: {exc}") from exc
    try:
        registry.freeze()
    except (TypeError, ValueError, KeyError) as exc:
        raise ConfigError(f"gateway route registry is invalid: {exc}") from exc

    agents = _object(
        root["agents"],
        "agents",
        {"default_policy", "transports", "http", "principals"},
    )
    if agents["default_policy"] != "deny":
        raise ConfigError("agents.default_policy must be deny")
    transports = agents["transports"]
    if (
        not isinstance(transports, list)
        or not transports
        or any(not isinstance(item, str) or item not in {"stdio", "streamable-http"} for item in transports)
    ):
        raise ConfigError("agents.transports must be a unique array of supported transports")
    if len(set(transports)) != len(transports):
        raise ConfigError("agents.transports must not contain duplicates")

    http = _object(agents["http"], "agents.http", {"enabled", "host", "port"})
    if not isinstance(http["enabled"], bool):
        raise ConfigError("agents.http.enabled must be boolean")
    http_host = _string(http["host"], "agents.http.host")
    if http_host not in {"127.0.0.1", "::1", "localhost"}:
        raise ConfigError("agents.http.host must be loopback")
    http_port = http["port"]
    if isinstance(http_port, bool) or not isinstance(http_port, int) or not 1024 <= http_port <= 65535:
        raise ConfigError("agents.http.port must be between 1024 and 65535")

    raw_principals = agents["principals"]
    if not isinstance(raw_principals, dict) or not raw_principals:
        raise ConfigError("agents.principals must define at least one principal")
    principals: dict[str, Principal] = {}
    for subject, grants in raw_principals.items():
        if not isinstance(subject, str) or not _PRINCIPAL_ID.fullmatch(subject):
            raise ConfigError("agents.principals contains an invalid subject")
        if not isinstance(grants, list) or any(not isinstance(grant, str) for grant in grants):
            raise ConfigError(f"grants for {subject} must be an array of capability strings")
        if len(set(grants)) != len(grants):
            raise ConfigError(f"grants for {subject} contain duplicates")
        try:
            principals[subject] = Principal(subject, frozenset(grants))
        except ValueError as exc:
            raise ConfigError(f"grants for {subject} are invalid: {exc}") from exc
    for required_principal in ("openai-tunnel", "local-agent"):
        if required_principal not in principals:
            raise ConfigError(f"agents.principals must define {required_principal}")
    for route in registry.routes():
        if not any(route.contract.permission in principal.grants for principal in principals.values()):
            raise ConfigError(f"public tool {route.contract.name} has no principal grant")

    return PlatformConfig(
        path=config_path.resolve(),
        tunnel_profile=profile,
        tunnel_id=tunnel_id,
        runtime_api_key_ref=key_ref,
        registry=registry,
        principals=MappingProxyType(principals),
        transports=tuple(transports),
        http_enabled=http["enabled"],
        http_host=http_host,
        http_port=http_port,
    )
