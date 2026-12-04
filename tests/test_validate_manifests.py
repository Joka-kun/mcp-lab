import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from validate_manifests import (
    read_json,
    validate_actions,
    validate_compatibility,
    validate_mcp_lab_config,
    validate_mcp_lab_schema,
    validate_stack,
)


class ManifestValidationTests(unittest.TestCase):
    def setUp(self):
        self.stack = read_json(ROOT / "versions/stack.lock.json")
        self.compatibility = read_json(ROOT / "versions/compatibility.json")
        self.actions = read_json(ROOT / "versions/actions.lock.json")
        self.mcp_schema = read_json(ROOT / "schemas/mcp-lab-config.schema.json")
        self.mcp_example = read_json(ROOT / "schemas/examples/mcp-lab.example.json")

    def test_current_stack_is_valid(self):
        self.assertEqual(validate_stack(self.stack), [])

    def test_duplicate_component_id_is_rejected(self):
        data = copy.deepcopy(self.stack)
        data["components"].append(copy.deepcopy(data["components"][0]))
        self.assertTrue(any("duplicates" in item for item in validate_stack(data)))

    def test_invalid_artifact_checksum_is_rejected(self):
        data = copy.deepcopy(self.stack)
        component = next(item for item in data["components"] if item["artifact"] is not None)
        component["artifact"]["sha256"] = "not-a-checksum"
        self.assertTrue(any("SHA-256" in item for item in validate_stack(data)))

    def test_compatibility_rules_are_valid(self):
        self.assertEqual(validate_compatibility(self.compatibility), [])

    def test_action_refs_match_full_sha_lock(self):
        workflows = sorted((ROOT / ".github/workflows").glob("*.yml"))
        workflows += sorted((ROOT / ".github/workflows").glob("*.yaml"))
        self.assertEqual(validate_actions(self.actions, workflows), [])

    def test_mcp_lab_config_schema_is_closed_and_versioned(self):
        self.assertEqual(validate_mcp_lab_schema(self.mcp_schema), [])

    def test_mcp_lab_example_contains_no_literal_runtime_key(self):
        self.assertEqual(validate_mcp_lab_config(self.mcp_example), [])
        self.assertTrue(self.mcp_example["tunnel"]["runtime_api_key_ref"].startswith(("env:", "file:")))

    def test_mcp_lab_rejects_non_loopback_plain_http_backend(self):
        data = copy.deepcopy(self.mcp_example)
        backend = data["gateway"]["backends"][0]
        backend.clear()
        backend.update({
            "id": "primary",
            "transport": "streamable-http",
            "url": "http://backend.example.test/mcp",
        })
        self.assertTrue(any("plain HTTP must be loopback" in item for item in validate_mcp_lab_config(data)))

    def test_mcp_lab_rejects_tunnel_key_literal(self):
        data = copy.deepcopy(self.mcp_example)
        data["tunnel"]["runtime_api_key_ref"] = "sk-live-not-a-reference"
        self.assertTrue(any("runtime_api_key_ref" in item for item in validate_mcp_lab_config(data)))

    def test_mcp_lab_rejects_secret_environment_forwarding(self):
        data = copy.deepcopy(self.mcp_example)
        data["gateway"]["backends"][0]["env_allowlist"] = ["OPENAI_API_KEY"]
        self.assertTrue(any("secret-bearing" in item for item in validate_mcp_lab_config(data)))

    def test_mcp_lab_rejects_route_to_unknown_backend(self):
        data = copy.deepcopy(self.mcp_example)
        data["gateway"]["routes"][0]["backend_id"] = "missing"
        self.assertTrue(any("unknown backend" in item for item in validate_mcp_lab_config(data)))

    def test_mcp_lab_requires_default_deny(self):
        data = copy.deepcopy(self.mcp_example)
        data["agents"]["default_policy"] = "allow"
        self.assertTrue(any("default_policy must be deny" in item for item in validate_mcp_lab_config(data)))

    def test_mcp_lab_requires_explicit_principal_grants(self):
        data = copy.deepcopy(self.mcp_example)
        data["agents"]["principals"]["local-agent"] = ["*"]
        self.assertTrue(any("invalid capability grant" in item for item in validate_mcp_lab_config(data)))

    def test_mcp_lab_rejects_unknown_principal_shape(self):
        data = copy.deepcopy(self.mcp_example)
        data["agents"]["principals"] = {}
        self.assertTrue(any("must define at least one principal" in item for item in validate_mcp_lab_config(data)))


if __name__ == "__main__":
    unittest.main()
