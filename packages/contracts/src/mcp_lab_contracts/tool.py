"""Stable tool contracts and registry primitives.

This module defines metadata and registration rules only. A transport adapter
must still validate invocation payloads with a complete JSON Schema validator.
"""
from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

TOOL_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
PERMISSION = re.compile(r"^[a-z][a-z0-9-]*(?::[a-z][a-z0-9-]*){1,4}$")
PROPERTY_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
MAX_TIMEOUT_SECONDS = 300
MAX_OUTPUT_BYTES = 10 * 1024 * 1024


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


def _validate_object_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(schema, Mapping):
        raise TypeError("input_schema must be a mapping")
    normalized = copy.deepcopy(dict(schema))
    if normalized.get("type") != "object":
        raise ValueError("tool input_schema must have type='object'")
    properties = normalized.get("properties")
    if not isinstance(properties, dict):
        raise ValueError("tool input_schema.properties must be an object")
    if normalized.get("additionalProperties") is not False:
        raise ValueError("tool input_schema must set additionalProperties=false")
    required = normalized.get("required", [])
    if not isinstance(required, list) or any(not isinstance(item, str) for item in required):
        raise ValueError("tool input_schema.required must be an array of strings")
    if len(required) != len(set(required)):
        raise ValueError("tool input_schema.required must not contain duplicates")
    if not set(required).issubset(properties):
        raise ValueError("tool input_schema.required must reference declared properties")
    for name, rule in properties.items():
        if not isinstance(name, str) or not PROPERTY_NAME.fullmatch(name):
            raise ValueError(f"invalid input property name: {name!r}")
        if not isinstance(rule, dict) or not isinstance(rule.get("type"), str):
            raise ValueError(f"property {name!r} must declare a JSON Schema type")
    try:
        json.dumps(normalized, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("tool input_schema must be JSON serializable") from exc
    return normalized


@dataclass(frozen=True, slots=True)
class ToolContract:
    """Immutable public contract for one callable platform tool."""

    name: str
    description: str
    permission: str
    input_schema: Mapping[str, Any]
    timeout_seconds: int = 30
    max_output_bytes: int = 65_536

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not TOOL_NAME.fullmatch(self.name):
            raise ValueError("tool name must be 1-64 lowercase letters, digits, dot, underscore or hyphen")
        if not isinstance(self.description, str) or not self.description.strip() or len(self.description) > 1024:
            raise ValueError("tool description must contain 1-1024 characters")
        if not isinstance(self.permission, str) or not PERMISSION.fullmatch(self.permission):
            raise ValueError("permission must be an explicit colon-separated capability")
        if isinstance(self.timeout_seconds, bool) or not isinstance(self.timeout_seconds, int):
            raise TypeError("timeout_seconds must be an integer")
        if not 1 <= self.timeout_seconds <= MAX_TIMEOUT_SECONDS:
            raise ValueError(f"timeout_seconds must be between 1 and {MAX_TIMEOUT_SECONDS}")
        if isinstance(self.max_output_bytes, bool) or not isinstance(self.max_output_bytes, int):
            raise TypeError("max_output_bytes must be an integer")
        if not 1 <= self.max_output_bytes <= MAX_OUTPUT_BYTES:
            raise ValueError(f"max_output_bytes must be between 1 and {MAX_OUTPUT_BYTES}")
        schema = _validate_object_schema(self.input_schema)
        object.__setattr__(self, "input_schema", _freeze(schema))

    def to_dict(self) -> dict[str, Any]:
        """Return a detached JSON-compatible representation."""
        return {
            "name": self.name,
            "description": self.description,
            "permission": self.permission,
            "input_schema": _thaw(self.input_schema),
            "timeout_seconds": self.timeout_seconds,
            "max_output_bytes": self.max_output_bytes,
        }


class DuplicateToolError(ValueError):
    """Raised when a registry receives a second contract with the same name."""


class RegistryFrozenError(RuntimeError):
    """Raised when registration is attempted after startup freeze."""


class ToolNotFoundError(KeyError):
    """Raised when a requested tool is not registered."""


class ToolRegistry:
    """Startup-time registry; freeze it before accepting requests."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolContract] = {}
        self._frozen = False

    def register(self, contract: ToolContract) -> None:
        if self._frozen:
            raise RegistryFrozenError("tool registry is frozen")
        if not isinstance(contract, ToolContract):
            raise TypeError("only validated ToolContract instances may be registered")
        if contract.name in self._tools:
            raise DuplicateToolError(f"tool already registered: {contract.name}")
        self._tools[contract.name] = contract

    def freeze(self) -> None:
        self._frozen = True

    @property
    def frozen(self) -> bool:
        return self._frozen

    def get(self, name: str) -> ToolContract:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise ToolNotFoundError(name) from exc

    def list(self) -> tuple[ToolContract, ...]:
        return tuple(self._tools[name] for name in sorted(self._tools))

    def __len__(self) -> int:
        return len(self._tools)
