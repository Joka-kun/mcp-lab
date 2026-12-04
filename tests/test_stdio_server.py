import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages/contracts/src"))
sys.path.insert(0, str(ROOT / "packages/auth/src"))
sys.path.insert(0, str(ROOT / "services/mcp-gateway/src"))

from mcp_lab_auth import Principal
from mcp_lab_contracts import BackendRegistry, BackendSpec, ToolContract, ToolRoute
from mcp_lab_gateway.backend_client import StdioBackendClient
from mcp_lab_gateway.gateway import MCPGateway
from mcp_lab_gateway.server import MCPStdioServer

FIXTURE = ROOT / "tests/fixtures/fake_mcp_backend.py"


class MCPStdioServerTests(unittest.TestCase):
    def setUp(self):
        backend = BackendSpec(
            id="primary",
            transport="stdio",
            command=(sys.executable, str(FIXTURE)),
            startup_timeout_seconds=5,
            request_timeout_seconds=5,
        )
        registry = BackendRegistry()
        registry.register_backend(backend)
        registry.register_route(ToolRoute(
            ToolContract(
                name="health",
                description="Read-only health",
                permission="platform:health:read",
                input_schema={
                    "type": "object",
                    "properties": {},
                    "required": [],
                    "additionalProperties": False,
                },
            ),
            "primary",
            "health",
        ))
        registry.register_route(ToolRoute(
            ToolContract(
                name="echo",
                description="Echo",
                permission="platform:echo:use",
                input_schema={
                    "type": "object",
                    "properties": {"message": {"type": "string"}},
                    "required": ["message"],
                    "additionalProperties": False,
                },
            ),
            "primary",
            "echo",
        ))
        registry.freeze()
        self.client = StdioBackendClient(backend)
        self.addCleanup(self.client.close)
        self.gateway = MCPGateway(registry, {"primary": self.client})
        self.principal = Principal("local-agent", frozenset({"platform:health:read"}))

    def test_initialize_list_call_permission_and_ping(self):
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "health", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "echo", "arguments": {"message": "blocked"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "ping", "params": {}},
            {"jsonrpc": "2.0", "id": 6, "method": "not-supported", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {}},
        ]
        input_stream = io.StringIO("".join(json.dumps(item) + "\n" for item in messages))
        output_stream = io.StringIO()
        server = MCPStdioServer(self.gateway, self.principal, input_stream, output_stream, io.StringIO())
        self.assertEqual(server.serve(), 0)
        responses = [json.loads(line) for line in output_stream.getvalue().splitlines()]

        self.assertEqual([item["id"] for item in responses], [1, 2, 3, 4, 5, 6])
        self.assertEqual(responses[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual([tool["name"] for tool in responses[1]["result"]["tools"]], ["health"])
        self.assertEqual(responses[2]["result"]["content"][0]["text"], "ok")
        self.assertTrue(responses[3]["result"]["isError"])
        self.assertEqual(responses[4]["result"], {})
        self.assertEqual(responses[5]["error"]["code"], -32601)

    def test_unknown_notification_is_ignored(self):
        server = MCPStdioServer(self.gateway, self.principal, io.StringIO(
            '{"jsonrpc":"2.0","method":"notifications/vendor-specific"}\n'
        ), io.StringIO(), io.StringIO())
        self.assertEqual(server.serve(), 0)

    def test_invalid_json_returns_parse_error(self):
        output = io.StringIO()
        server = MCPStdioServer(self.gateway, self.principal, io.StringIO("{not-json}\n"), output, io.StringIO())
        self.assertEqual(server.serve(), 0)
        response = json.loads(output.getvalue())
        self.assertEqual(response["error"]["code"], -32700)

    def test_tools_call_before_initialize_is_rejected(self):
        output = io.StringIO()
        server = MCPStdioServer(self.gateway, self.principal, io.StringIO(
            '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"health","arguments":{}}}\n'
        ), output, io.StringIO())
        self.assertEqual(server.serve(), 0)
        response = json.loads(output.getvalue())
        self.assertEqual(response["error"]["code"], -32002)


if __name__ == "__main__":
    unittest.main()
