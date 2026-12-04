import copy
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from validate_manifests import read_json, validate_compatibility, validate_stack, validate_all


class ManifestValidationTests(unittest.TestCase):
    def setUp(self):
        self.stack = read_json(ROOT / "versions/stack.lock.json")
        self.compatibility = read_json(ROOT / "versions/compatibility.json")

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

    def test_full_manifest_validation_without_decorative_schema(self):
        self.assertEqual(validate_all(), [])

    def test_invalid_shapes_are_rejected_without_traceback(self):
        for field, value in (("product", None), ("version_states", [[]]), ("schema_version", True), ("generated_at", "2026-02-31")):
            with self.subTest(field=field):
                data = copy.deepcopy(self.stack)
                data[field] = value
                self.assertTrue(validate_stack(data))
        for field, value in (("versions", None), ("status", []), ("qualification", {"status": []}), ("license", {"review_status": []}), ("verified_at", "invalid")):
            with self.subTest(field=field):
                data = copy.deepcopy(self.stack)
                data["components"][0][field] = value
                self.assertTrue(validate_stack(data))

    def test_required_metadata_and_unknown_fields_are_rejected(self):
        data = copy.deepcopy(self.stack)
        del data["components"][0]["name"]
        data["components"][0]["unknown"] = True
        self.assertTrue(any("component fields" in e for e in validate_stack(data)))

    def test_arch_checksum_must_match_primary(self):
        data = copy.deepcopy(self.stack)
        artifact = next(c["artifact"] for c in data["components"] if c.get("artifact") and "sha256_by_arch" in c["artifact"])
        artifact["sha256_by_arch"][artifact["platform"]] = "0" * 64
        self.assertTrue(any("differs" in e for e in validate_stack(data)))

    def test_json_duplicate_keys_and_nonstandard_numbers_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "manifest.json"
            for raw in ('{"a":1,"a":2}', '{"a":NaN}'):
                path.write_text(raw)
                with self.assertRaises(ValueError):
                    read_json(path)

    def test_compatibility_rules_are_valid(self):
        self.assertEqual(validate_compatibility(self.compatibility), [])


if __name__ == "__main__":
    unittest.main()
