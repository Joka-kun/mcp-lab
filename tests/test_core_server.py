from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    import mcp.server.mcpserver  # noqa: F401
except ModuleNotFoundError as exc:
    if exc.name == "mcp":
        raise unittest.SkipTest("MCP Core contract tests require the pinned SDK 2.3.0 environment") from exc
    raise

from runtime.server import create_server


class CoreServerTests(unittest.TestCase):
    def _tools(self, profile: str = "core"):
        server = create_server(profile)
        return asyncio.run(server.list_tools())

    def _call_json(self, tool_name: str, profile: str = "core"):
        server = create_server(profile)
        result = asyncio.run(server.call_tool(tool_name, {}))
        self.assertFalse(result.is_error)
        self.assertTrue(result.content)
        self.assertIsInstance(result.content[0].text, str)
        return json.loads(result.content[0].text)

    def test_public_catalogue_contains_only_the_two_read_only_core_tools(self):
        names = {tool.name for tool in self._tools()}
        self.assertEqual(names, {"health", "capabilities"})

    def test_health_payload_is_small_and_does_not_disclose_runtime_secrets(self):
        payload = self._call_json("health")
        self.assertEqual(
            payload,
            {
                "product": "MCP Lab",
                "profile": "core",
                "status": "ok",
                "version": "0.1.0",
            },
        )

    def test_capability_inventory_reports_only_implemented_read_only_tools(self):
        payload = self._call_json("capabilities")
        self.assertEqual(payload["profile"], "core")
        self.assertEqual(
            payload["capabilities"],
            [
                {"id": "core.capabilities", "read_only": True, "state": "ready"},
                {"id": "core.health", "read_only": True, "state": "ready"},
            ],
        )

    def test_all_supported_profiles_keep_the_same_safe_core_surface(self):
        for profile in ("core", "developer", "infrastructure", "full"):
            with self.subTest(profile=profile):
                names = {tool.name for tool in self._tools(profile)}
                self.assertEqual(names, {"health", "capabilities"})

    def test_unknown_profile_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unsupported MCP Lab profile"):
            create_server("root")

    def test_stdio_protocol_exposes_exactly_two_tools(self):
        environment = os.environ.copy()
        # The verifier canonicalizes absolute executable paths; use PATH so
        # the child keeps this isolated SDK v2 virtual environment.
        environment["PATH"] = (
            str(Path(sys.executable).parent) + os.pathsep + environment.get("PATH", "")
        )
        command = [
            sys.executable,
            str(ROOT / "scripts" / "verify_runtime.py"),
            "--command-json",
            json.dumps(["python", str(ROOT / "runtime" / "server.py")]),
            "--expected-count",
            "2",
            "--timeout",
            "20",
        ]
        result = subprocess.run(
            command,
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["tool_names"], ["capabilities", "health"])
        self.assertEqual(report["tools_called"], 0)


if __name__ == "__main__":
    unittest.main()
