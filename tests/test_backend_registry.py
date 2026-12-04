import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages/contracts/src"))

from mcp_lab_contracts import (
    BackendConfigurationError,
    BackendNotFoundError,
    BackendRegistry,
    BackendRegistryFrozenError,
    BackendSpec,
    BackendTransport,
    DuplicateBackendError,
    DuplicateRouteError,
    ToolContract,
    ToolRoute,
    ToolRouteNotFoundError,
)


def make_contract(name="health", permission="platform:health:read"):
    return ToolContract(
        name=name,
        description="Read-only platform health",
        permission=permission,
        input_schema={
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
    )


class BackendSpecTests(unittest.TestCase):
    def test_stdio_backend_uses_argv_not_shell_string(self):
        backend = BackendSpec(
            id="primary",
            transport=BackendTransport.STDIO,
            command=("/usr/bin/python3", "/opt/old-server.py"),
        )
        self.assertEqual(backend.transport, BackendTransport.STDIO)
        self.assertEqual(backend.command[0], "/usr/bin/python3")

    def test_shell_command_string_is_rejected(self):
        with self.assertRaisesRegex(BackendConfigurationError, "argv tuple"):
            BackendSpec(id="primary", transport="stdio", command="python server.py")

    def test_missing_command_sequence_is_rejected_cleanly(self):
        with self.assertRaisesRegex(BackendConfigurationError, "argv sequence"):
            BackendSpec(id="primary", transport="stdio", command=None)

    def test_http_backend_requires_https_or_loopback_http(self):
        secure = BackendSpec(
            id="remote",
            transport="streamable-http",
            url="https://mcp.example.test/mcp",
        )
        local = BackendSpec(
            id="local",
            transport="streamable-http",
            url="http://127.0.0.1:8765/mcp",
        )
        self.assertEqual(secure.url, "https://mcp.example.test/mcp")
        self.assertEqual(local.url, "http://127.0.0.1:8765/mcp")

    def test_non_loopback_plain_http_is_rejected(self):
        with self.assertRaisesRegex(BackendConfigurationError, "use HTTPS"):
            BackendSpec(
                id="remote",
                transport="streamable-http",
                url="http://mcp.example.test/mcp",
            )

    def test_embedded_credentials_and_query_are_rejected(self):
        for url in (
            "https://user:password@mcp.example.test/mcp",
            "https://mcp.example.test/mcp?token=secret",
            "https://mcp.example.test/mcp#fragment",
        ):
            with self.subTest(url=url):
                with self.assertRaises(BackendConfigurationError):
                    BackendSpec(id="remote", transport="streamable-http", url=url)

    def test_secret_environment_variables_cannot_be_forwarded(self):
        for name in ("CONTROL_PLANE_API_KEY", "OPENAI_ADMIN_KEY", "AWS_SECRET_ACCESS_KEY", "SERVICE_TOKEN"):
            with self.subTest(name=name):
                with self.assertRaises(BackendConfigurationError):
                    BackendSpec(
                        id="primary",
                        transport="stdio",
                        command=("python", "server.py"),
                        env_allowlist=(name,),
                    )

    def test_environment_allowlist_is_normalized(self):
        backend = BackendSpec(
            id="primary",
            transport="stdio",
            command=("python", "server.py"),
            env_allowlist=("HOMELAB_ARTIFACT_FILE_HOSTS", "PATH"),
        )
        self.assertEqual(backend.env_allowlist, ("HOMELAB_ARTIFACT_FILE_HOSTS", "PATH"))

    def test_invalid_environment_allowlist_is_rejected_cleanly(self):
        with self.assertRaises(BackendConfigurationError):
            BackendSpec(
                id="primary",
                transport="stdio",
                command=("python", "server.py"),
                env_allowlist=(["not", "hashable"],),
            )


class BackendRegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry = BackendRegistry()
        self.original = BackendSpec(
            id="primary",
            transport="stdio",
            command=("/usr/bin/python3", "/opt/old-server.py"),
        )
        self.route = ToolRoute(make_contract(), "primary", "health")
        self.registry.register_backend(self.original)
        self.registry.register_route(self.route)

    def test_route_resolution_uses_stable_public_contract(self):
        self.registry.freeze()
        resolved = self.registry.resolve("health")
        self.assertEqual(resolved.backend.command[-1], "/opt/old-server.py")
        self.assertEqual(resolved.route.contract.name, "health")
        self.assertEqual(resolved.route.upstream_name, "health")

    def test_backend_can_be_replaced_without_changing_public_tool_contract(self):
        public_contract_before = self.route.contract.to_dict()
        replacement = BackendSpec(
            id="primary",
            transport="streamable-http",
            url="https://new-backend.example.test/mcp",
        )
        self.registry.replace_backend(replacement)
        self.registry.freeze()

        resolved = self.registry.resolve("health")
        self.assertEqual(resolved.backend, replacement)
        self.assertEqual(resolved.route.contract.to_dict(), public_contract_before)
        self.assertEqual(resolved.route.upstream_name, "health")

    def test_duplicate_backend_is_rejected(self):
        with self.assertRaises(DuplicateBackendError):
            self.registry.register_backend(self.original)

    def test_duplicate_public_route_is_rejected(self):
        with self.assertRaises(DuplicateRouteError):
            self.registry.register_route(
                ToolRoute(make_contract(), "primary", "different-upstream-name")
            )

    def test_unknown_backend_route_is_rejected(self):
        with self.assertRaises(BackendNotFoundError):
            self.registry.register_route(ToolRoute(make_contract(), "missing", "health"))

    def test_unknown_public_tool_is_explicit(self):
        self.registry.freeze()
        with self.assertRaises(ToolRouteNotFoundError):
            self.registry.resolve("missing")

    def test_registry_must_be_frozen_before_dispatch(self):
        with self.assertRaisesRegex(RuntimeError, "frozen"):
            self.registry.resolve("health")

    def test_frozen_registry_rejects_backend_or_route_mutation(self):
        self.registry.freeze()
        with self.assertRaises(BackendRegistryFrozenError):
            self.registry.replace_backend(
                BackendSpec(id="primary", transport="stdio", command=("python", "new.py"))
            )
        with self.assertRaises(BackendRegistryFrozenError):
            self.registry.register_route(ToolRoute(make_contract("other"), "primary", "other"))

    def test_lists_are_deterministic(self):
        self.registry.register_backend(
            BackendSpec(id="secondary", transport="stdio", command=("python", "secondary.py"))
        )
        self.assertEqual([item.id for item in self.registry.backends()], ["primary", "secondary"])
        self.assertEqual([item.contract.name for item in self.registry.routes()], ["health"])


if __name__ == "__main__":
    unittest.main()
