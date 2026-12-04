import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from validate_manifests import read_json, validate_actions, validate_compatibility, validate_stack


class ManifestValidationTests(unittest.TestCase):
    def setUp(self):
        self.stack = read_json(ROOT / "versions/stack.lock.json")
        self.compatibility = read_json(ROOT / "versions/compatibility.json")
        self.actions = read_json(ROOT / "versions/actions.lock.json")

    def test_current_stack_is_valid(self):
        self.assertEqual(validate_stack(self.stack), [])

    def test_host_uv_is_not_a_product_component(self):
        self.assertNotIn("uv",{item["id"] for item in self.stack["components"]})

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


if __name__ == "__main__":
    unittest.main()
