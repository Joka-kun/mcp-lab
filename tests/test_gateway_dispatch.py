import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages/contracts/src"))
sys.path.insert(0, str(ROOT / "packages/auth/src"))
sys.path.insert(0, str(ROOT / "services/mcp-gateway/src"))

from mcp_lab_auth import Principal
from mcp_lab_contracts import BackendRegistry, BackendSpec, ToolContract, ToolRoute
from mcp_lab_gateway.backend_client import BackendProtocolError, BackendTimeoutError, StdioBackendClient
from mcp_lab_gateway.gateway import (
    GatewayError,
    GatewayOutputLimitError,
    InvalidToolArgumentsError,
    MCPGateway,
    PermissionDeniedError,
)


FIXTURE = ROOT / "tests/fixtures/fake_mcp_backend.py"


def contract(name, permission, properties=None, required=None, max_output_bytes=65536, timeout_seconds=5):
    return ToolContract(
        name=name,
        description=f"Test contract for {name}",
        permission=permission,
        input_schema={
            "type": "object",
            "properties": properties or {},
            "required": required or [],
            "additionalProperties": False,
        },
        timeout_seconds=timeout_seconds,
        max_output_bytes=max_output_bytes,
    )


class StdioBackendClientTests(unittest.TestCase):
    def test_initialize_discovery_and_tool_call(self):
        spec = BackendSpec(
            id="primary",
            transport="stdio",
            command=(sys.executable, str(FIXTURE)),
            startup_timeout_seconds=5,
            request_timeout_seconds=5,
        )
        with StdioBackendClient(spec) as client:
            self.assertEqual(client.backend_server_info["name"], "fake-backend")
            self.assertEqual({tool["name"] for tool in client.tools}, {"health", "echo", "inspect_env", "slow"})
            result = client.call_tool("health", {})
            self.assertEqual(result["content"][0]["text"], "ok")
        self.assertTrue(client._process.stdin.closed)
        self.assertTrue(client._process.stdout.closed)

    def test_timed_out_backend_is_terminated_to_prevent_stale_response_reuse(self):
        spec = BackendSpec(
            id="primary",
            transport="stdio",
            command=(sys.executable, str(FIXTURE)),
            startup_timeout_seconds=5,
            request_timeout_seconds=1,
        )
        client = StdioBackendClient(spec)
        with self.assertRaises(BackendTimeoutError):
            client.call_tool("slow", {})
        self.assertIsNotNone(client._process.poll())
        client.close()

    def test_backend_message_size_is_bounded(self):
        spec = BackendSpec(
            id="primary",
            transport="stdio",
            command=(sys.executable, str(FIXTURE), "--oversized"),
            startup_timeout_seconds=5,
            request_timeout_seconds=5,
        )
        with self.assertRaisesRegex(BackendProtocolError, "4 MiB limit"):
            StdioBackendClient(spec)

    def test_runtime_key_is_not_forwarded_to_backend(self):
        spec = BackendSpec(
            id="primary",
            transport="stdio",
            command=(sys.executable, str(FIXTURE)),
            env_allowlist=("MCP_LAB_TEST_SAFE_VALUE",),
            startup_timeout_seconds=5,
            request_timeout_seconds=5,
        )
        with patch.dict(os.environ, {
            "CONTROL_PLANE_API_KEY": "synthetic-runtime-secret",
            "MCP_LAB_TEST_SAFE_VALUE": "approved",
        }):
            with StdioBackendClient(spec) as client:
                result = client.call_tool("inspect_env", {})
        details = result["content"][0]["text"]
        self.assertIn('"runtime_key_present": false', details)
        self.assertIn('"safe_value": "approved"', details)
        self.assertNotIn("synthetic-runtime-secret", details)


class MCPGatewayTests(unittest.TestCase):
    def setUp(self):
        self.spec = BackendSpec(
            id="primary",
            transport="stdio",
            command=(sys.executable, str(FIXTURE)),
            env_allowlist=("MCP_LAB_TEST_SAFE_VALUE",),
            startup_timeout_seconds=5,
            request_timeout_seconds=5,
        )
        self.registry = BackendRegistry()
        self.registry.register_backend(self.spec)
        self.registry.register_route(ToolRoute(
            contract("health", "platform:health:read"),
            "primary",
            "health",
        ))
        self.registry.register_route(ToolRoute(
            contract("echo", "platform:echo:use", {"message": {"type": "string"}}, ["message"]),
            "primary",
            "echo",
        ))
        self.registry.freeze()
        self.client = StdioBackendClient(self.spec)
        self.addCleanup(self.client.close)
        self.gateway = MCPGateway(self.registry, {"primary": self.client})

    def test_list_tools_filters_by_exact_capability(self):
        principal = Principal("local-agent", frozenset({"platform:health:read"}))
        tools = self.gateway.list_tools(principal)
        self.assertEqual([tool["name"] for tool in tools], ["health"])
        self.assertIn("inputSchema", tools[0])

    def test_allowed_tool_call_is_forwarded(self):
        principal = Principal("local-agent", frozenset({"platform:health:read"}))
        result = self.gateway.call_tool(principal, "health", {})
        self.assertEqual(result["content"][0]["text"], "ok")

    def test_missing_capability_is_denied_before_backend_call(self):
        principal = Principal("local-agent", frozenset({"platform:health:read"}))
        with self.assertRaises(PermissionDeniedError):
            self.gateway.call_tool(principal, "echo", {"message": "hello"})

    def test_tool_contract_timeout_overrides_backend_default(self):
        registry = BackendRegistry()
        registry.register_backend(self.spec)
        registry.register_route(ToolRoute(
            contract("slow", "platform:slow:use", timeout_seconds=1),
            "primary",
            "slow",
        ))
        registry.freeze()
        gateway = MCPGateway(registry, {"primary": self.client})
        principal = Principal("local-agent", frozenset({"platform:slow:use"}))
        started = time.monotonic()
        with self.assertRaisesRegex(GatewayError, "invocation failed"):
            gateway.call_tool(principal, "slow", {})
        # The backend's default is five seconds and the fixture sleeps for two.
        # The contract's one-second budget must terminate it before completion.
        self.assertLess(time.monotonic() - started, 2.8)
        self.assertIsNotNone(self.client._process.poll())

    def test_invalid_arguments_are_rejected_before_backend_call(self):
        principal = Principal("local-agent", frozenset({"platform:echo:use"}))
        with self.assertRaises(InvalidToolArgumentsError):
            self.gateway.call_tool(principal, "echo", {"message": 42})

    def test_required_arguments_are_enforced(self):
        principal = Principal("local-agent", frozenset({"platform:echo:use"}))
        with self.assertRaises(InvalidToolArgumentsError):
            self.gateway.call_tool(principal, "echo", {})

    def test_output_budget_is_enforced(self):
        registry = BackendRegistry()
        registry.register_backend(self.spec)
        registry.register_route(ToolRoute(
            contract("echo", "platform:echo:use", {"message": {"type": "string"}}, ["message"], max_output_bytes=40),
            "primary",
            "echo",
        ))
        registry.freeze()
        gateway = MCPGateway(registry, {"primary": self.client})
        principal = Principal("local-agent", frozenset({"platform:echo:use"}))
        with self.assertRaises(GatewayOutputLimitError):
            gateway.call_tool(principal, "echo", {"message": "x" * 100})

    def test_unknown_public_tool_is_rejected(self):
        principal = Principal("local-agent", frozenset({"platform:health:read"}))
        with self.assertRaisesRegex(GatewayError, "unknown public tool"):
            self.gateway.call_tool(principal, "missing", {})

    def test_schema_mismatch_blocks_gateway_startup(self):
        registry = BackendRegistry()
        registry.register_backend(self.spec)
        registry.register_route(ToolRoute(
            contract("health", "platform:health:read", {"extra": {"type": "string"}}),
            "primary",
            "health",
        ))
        registry.freeze()
        with self.assertRaisesRegex(GatewayError, "schema mismatch"):
            MCPGateway(registry, {"primary": self.client})

    def test_missing_upstream_tool_blocks_gateway_startup(self):
        registry = BackendRegistry()
        registry.register_backend(self.spec)
        registry.register_route(ToolRoute(
            contract("not-present", "platform:health:read"),
            "primary",
            "does_not_exist",
        ))
        registry.freeze()
        with self.assertRaisesRegex(GatewayError, "does not provide"):
            MCPGateway(registry, {"primary": self.client})


if __name__ == "__main__":
    unittest.main()
