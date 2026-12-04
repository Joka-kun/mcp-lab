import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages/contracts/src"))
sys.path.insert(0, str(ROOT / "packages/auth/src"))
sys.path.insert(0, str(ROOT / "services/mcp-gateway/src"))
sys.path.insert(0, str(ROOT / "apps/control-plane/src"))

from mcp_lab_control.cli import main


class ControlCliTests(unittest.TestCase):
    def test_agent_config_emits_generic_stdio_mcp_client_shape(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = main([
                "agent", "config",
                "--transport", "stdio",
                "--principal", "local-agent",
                "--config", "/tmp/mcp-lab-test-config.json",
            ])
        self.assertEqual(result, 0)
        data = json.loads(output.getvalue())
        server = data["mcpServers"]["mcp-lab"]
        self.assertEqual(server["command"], sys.executable)
        self.assertEqual(server["args"][1:4], ["agent", "serve", "--transport"])
        self.assertIn("--principal", server["args"])
        self.assertIn("local-agent", server["args"])
        self.assertNotIn("api_key", output.getvalue().lower())


if __name__ == "__main__":
    unittest.main()
