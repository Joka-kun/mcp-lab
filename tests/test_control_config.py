import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages/contracts/src"))
sys.path.insert(0, str(ROOT / "packages/auth/src"))
sys.path.insert(0, str(ROOT / "apps/control-plane/src"))

from mcp_lab_control.config import ConfigError, load_platform_config

FIXTURE = ROOT / "tests/fixtures/fake_mcp_backend.py"


def valid_config():
    return {
        "schema_version": 1,
        "tunnel": {
            "profile": "mcp-lab",
            "tunnel_id": "tunnel_0123456789abcdef0123456789abcdef",
            "runtime_api_key_ref": "file:/run/secrets/mcp-lab-runtime-api-key",
        },
        "gateway": {
            "backends": [{
                "id": "primary",
                "transport": "stdio",
                "command": [sys.executable, str(FIXTURE)],
                "env_allowlist": [],
                "startup_timeout_seconds": 5,
                "request_timeout_seconds": 5,
            }],
            "routes": [{
                "contract": {
                    "name": "health",
                    "description": "Read-only health",
                    "permission": "platform:health:read",
                    "input_schema": {
                        "type": "object",
                        "properties": {},
                        "required": [],
                        "additionalProperties": False,
                    },
                    "timeout_seconds": 5,
                    "max_output_bytes": 65536,
                },
                "backend_id": "primary",
                "upstream_name": "health",
            }],
        },
        "agents": {
            "default_policy": "deny",
            "transports": ["stdio", "streamable-http"],
            "http": {"enabled": False, "host": "127.0.0.1", "port": 8765},
            "principals": {
                "openai-tunnel": ["platform:health:read"],
                "local-agent": ["platform:health:read"],
            },
        },
    }


class ConfigLoaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mcp-lab-config-")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "config.json"

    def write(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.path.chmod(0o600)
        return self.path

    def test_loads_config_and_freezes_registry(self):
        config = load_platform_config(self.write(valid_config()))
        self.assertTrue(config.registry.frozen)
        self.assertEqual(config.tunnel_profile, "mcp-lab")
        self.assertEqual(config.tunnel_id, "tunnel_0123456789abcdef0123456789abcdef")
        self.assertEqual(config.principals["local-agent"].grants, frozenset({"platform:health:read"}))
        self.assertEqual(len(config.registry), 1)

    def test_rejects_literal_runtime_key(self):
        data = valid_config()
        data["tunnel"]["runtime_api_key_ref"] = "sk-live-do-not-store"
        with self.assertRaisesRegex(ConfigError, "runtime_api_key_ref"):
            load_platform_config(self.write(data))

    def test_rejects_unknown_fields(self):
        data = valid_config()
        data["gateway"]["shell"] = "not-allowed"
        with self.assertRaisesRegex(ConfigError, "unsupported fields"):
            load_platform_config(self.write(data))

    def test_rejects_route_without_principal_grant(self):
        data = valid_config()
        data["agents"]["principals"]["openai-tunnel"] = []
        data["agents"]["principals"]["local-agent"] = []
        with self.assertRaisesRegex(ConfigError, "no principal grant"):
            load_platform_config(self.write(data))

    def test_requires_both_standard_principals(self):
        data = valid_config()
        del data["agents"]["principals"]["local-agent"]
        with self.assertRaisesRegex(ConfigError, "must define local-agent"):
            load_platform_config(self.write(data))

    def test_rejects_duplicate_json_keys(self):
        self.path.write_text(
            '{"schema_version":1,"schema_version":1,"tunnel":{},"gateway":{},"agents":{}}',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ConfigError, "duplicate JSON key"):
            load_platform_config(self.path)

    def test_rejects_symlink_config_file(self):
        target = self.write(valid_config())
        link = Path(self.temp.name) / "config-link.json"
        link.symlink_to(target)
        with self.assertRaises(ConfigError):
            load_platform_config(link)


if __name__ == "__main__":
    unittest.main()
