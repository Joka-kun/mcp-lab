"""SDK-independent MCP gateway dispatch over stable public tool contracts."""
from __future__ import annotations

import json
import math
from typing import Any, Protocol

from mcp_lab_auth import PermissionPolicy, Principal
from mcp_lab_contracts import BackendRegistry, ToolContract


class GatewayError(RuntimeError):
    """Base error for gateway dispatch failures."""


class PermissionDeniedError(GatewayError):
    """Raised when a principal lacks the exact tool capability."""


class InvalidToolArgumentsError(GatewayError):
    """Raised when tool arguments do not satisfy the public input schema."""


class GatewayOutputLimitError(GatewayError):
    """Raised when an upstream result exceeds the public output budget."""


class BackendInvoker(Protocol):
    tools: tuple[dict[str, Any], ...]

    def call_tool(self, name: str, arguments: dict[str, Any], *, timeout_seconds: int) -> dict[str, Any]: ...


def _is_json_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


def _validate_value(value: Any, schema: dict[str, Any], path: str) -> None:
    expected = schema.get("type")
    matches = {
        "string": lambda v: isinstance(v, str),
        "boolean": lambda v: isinstance(v, bool),
        "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "number": _is_json_number,
        "object": lambda v: isinstance(v, dict),
        "array": lambda v: isinstance(v, list),
        "null": lambda v: v is None,
    }
    if expected in matches and not matches[expected](value):
        raise InvalidToolArgumentsError(f"{path} must be {expected}")
    if "enum" in schema and value not in schema["enum"]:
        raise InvalidToolArgumentsError(f"{path} is not an allowed value")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            raise InvalidToolArgumentsError(f"{path} is shorter than minLength")
        if len(value) > schema.get("maxLength", 2**31):
            raise InvalidToolArgumentsError(f"{path} exceeds maxLength")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise InvalidToolArgumentsError(f"{path} is below minimum")
        if "maximum" in schema and value > schema["maximum"]:
            raise InvalidToolArgumentsError(f"{path} exceeds maximum")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 2**31):
            raise InvalidToolArgumentsError(f"{path} has an invalid number of items")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, item in enumerate(value):
                _validate_value(item, item_schema, f"{path}[{index}]")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, dict) or not isinstance(required, list):
            raise InvalidToolArgumentsError(f"{path} has an invalid object schema")
        missing = [key for key in required if key not in value]
        if missing:
            raise InvalidToolArgumentsError(f"{path} is missing required fields: {', '.join(missing)}")
        if schema.get("additionalProperties", False) is False:
            unknown = sorted(set(value) - set(properties))
            if unknown:
                raise InvalidToolArgumentsError(f"{path} contains unknown fields: {', '.join(unknown)}")
        for key, item in value.items():
            rule = properties.get(key)
            if isinstance(rule, dict):
                _validate_value(item, rule, f"{path}.{key}")


def validate_tool_arguments(contract: ToolContract, arguments: dict[str, Any]) -> None:
    if not isinstance(arguments, dict):
        raise InvalidToolArgumentsError("tool arguments must be an object")
    # ToolContract recursively freezes nested schema mappings. Export a detached
    # JSON-compatible tree before validating invocation values.
    _validate_value(arguments, contract.to_dict()["input_schema"], "arguments")


class MCPGateway:
    """Dispatch public tools through a frozen route registry and exact permissions."""

    def __init__(self, registry: BackendRegistry, backends: dict[str, BackendInvoker]) -> None:
        if not isinstance(registry, BackendRegistry) or not registry.frozen:
            raise ValueError("gateway requires a frozen BackendRegistry")
        if not isinstance(backends, dict):
            raise TypeError("backends must be a mapping of backend IDs to invokers")
        required = {route.backend_id for route in registry.routes()}
        missing = sorted(required - set(backends))
        if missing:
            raise ValueError(f"missing backend clients: {', '.join(missing)}")
        # Reconcile every public route with the discovered upstream catalogue
        # before accepting requests. Exact schema equality is deliberately
        # conservative: a backend upgrade cannot silently widen or narrow the
        # public contract.
        for route in registry.routes():
            client = backends[route.backend_id]
            discovered = getattr(client, "tools", None)
            if not isinstance(discovered, (tuple, list)):
                raise GatewayError(f"backend {route.backend_id} has no discovered tool catalogue")
            upstream_by_name: dict[str, dict[str, Any]] = {}
            for item in discovered:
                if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                    raise GatewayError(f"backend {route.backend_id} returned an invalid tool catalogue")
                if item["name"] in upstream_by_name:
                    raise GatewayError(f"backend {route.backend_id} returned duplicate tool names")
                upstream_by_name[item["name"]] = item
            upstream = upstream_by_name.get(route.upstream_name)
            if upstream is None:
                raise GatewayError(
                    f"backend {route.backend_id} does not provide upstream tool {route.upstream_name}"
                )
            public_schema = route.contract.to_dict()["input_schema"]
            upstream_schema = upstream.get("inputSchema")
            try:
                public_json = json.dumps(public_schema, sort_keys=True, separators=(",", ":"), allow_nan=False)
                upstream_json = json.dumps(upstream_schema, sort_keys=True, separators=(",", ":"), allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise GatewayError("tool schema is not valid JSON") from exc
            if public_json != upstream_json:
                raise GatewayError(
                    f"backend {route.backend_id} schema mismatch for public tool {route.contract.name}"
                )
        self.registry = registry
        self.backends = dict(backends)

    def list_tools(self, principal: Principal) -> tuple[dict[str, Any], ...]:
        if not isinstance(principal, Principal):
            return ()
        visible: list[dict[str, Any]] = []
        for contract in self.registry.list_tools():
            decision = PermissionPolicy.authorize(principal, contract.permission)
            if decision.allowed:
                visible.append({
                    "name": contract.name,
                    "description": contract.description,
                    "inputSchema": contract.to_dict()["input_schema"],
                })
        return tuple(visible)

    def call_tool(self, principal: Principal, public_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(principal, Principal):
            raise PermissionDeniedError("invalid principal")
        try:
            resolved = self.registry.resolve(public_name)
        except KeyError as exc:
            raise GatewayError(f"unknown public tool: {public_name}") from exc

        contract = resolved.route.contract
        decision = PermissionPolicy.authorize(principal, contract.permission)
        if not decision.allowed:
            raise PermissionDeniedError("principal lacks the exact required capability")

        validate_tool_arguments(contract, arguments)
        client = self.backends[resolved.backend.id]
        try:
            result = client.call_tool(
                resolved.route.upstream_name,
                arguments,
                timeout_seconds=contract.timeout_seconds,
            )
        except Exception as exc:
            # Do not leak backend stderr, process environment or raw exception
            # details to a remote MCP caller.
            raise GatewayError(f"backend {resolved.backend.id} invocation failed") from exc
        if not isinstance(result, dict):
            raise GatewayError("backend returned a non-object tool result")
        try:
            encoded = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise GatewayError("backend returned a non-JSON tool result") from exc
        if len(encoded) > contract.max_output_bytes:
            raise GatewayOutputLimitError("backend result exceeds the public tool output budget")
        return result
