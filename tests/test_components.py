from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.components import component_summaries, default_manifest_path, load_manifest, validate_manifest

ROOT = Path(__file__).resolve().parents[1]


class ComponentManifestTests(unittest.TestCase):
    def test_manifest_has_exactly_four_mandatory_components(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        self.assertEqual(
            {item["id"] for item in data["components"]},
            {"beads", "openspec", "codebase-memory", "superpowers"},
        )

    def test_components_remain_candidates_until_native_qualification(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        for component in data["components"]:
            with self.subTest(component=component["id"]):
                self.assertEqual(component["status"], "candidate")
                self.assertIn(component["verification"]["status"], {"pending", "partial", "qualified"})
                if component["verification"]["status"] == "partial":
                    self.assertTrue(component["verification"]["evidence"])
                    self.assertTrue(component["verification"]["required"])
                if component["verification"]["status"] == "qualified":
                    self.assertTrue(component["verification"]["evidence"])
                    self.assertEqual(component["verification"]["required"], [])

    def test_partial_qualification_without_evidence_is_rejected(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        component = data["components"][0]
        component["verification"]["status"] = "partial"
        component["verification"].pop("evidence", None)
        with self.assertRaisesRegex(ValueError, "partial qualification requires evidence"):
            validate_manifest(data)

    def test_qualified_component_requires_evidence_and_no_remaining_checks(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        component = data["components"][0]
        component["verification"] = {
            "status": "qualified",
            "evidence": ["native workflow passed on the supported target"],
            "required": [],
        }
        validate_manifest(data)

    def test_qualified_component_with_open_checks_is_rejected(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        component = data["components"][2]
        component["verification"]["status"] = "qualified"
        component["verification"]["required"] = ["native check on the supported target"]
        with self.assertRaisesRegex(ValueError, "no remaining native checks"):
            validate_manifest(data)

    def test_qualified_component_without_evidence_is_rejected(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        component = data["components"][0]
        component["verification"] = {
            "status": "qualified",
            "evidence": [],
            "required": [],
        }
        with self.assertRaisesRegex(ValueError, "require evidence"):
            validate_manifest(data)

    def test_component_id_must_be_a_non_empty_string(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        data["components"][0]["id"] = []
        with self.assertRaisesRegex(ValueError, "non-empty string id"):
            validate_manifest(data)

    def test_non_string_qualification_status_is_rejected(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        data["components"][0]["verification"]["status"] = []
        with self.assertRaisesRegex(ValueError, "qualification status must be"):
            validate_manifest(data)

    def test_platform_component_id_must_be_a_non_empty_string(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        data["platform_components"][0]["id"] = []
        with self.assertRaisesRegex(ValueError, "platform component must have a non-empty string id"):
            validate_manifest(data)

    def test_boolean_artifact_size_is_rejected(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        artifact = data["components"][0]["artifacts"]["linux/amd64"]
        artifact["size_bytes"] = True
        with self.assertRaisesRegex(ValueError, "positive artifact size"):
            validate_manifest(data)

    def test_binary_artifacts_pin_sha256_and_both_architectures(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        for component in data["components"]:
            if component["id"] == "superpowers":
                continue
            with self.subTest(component=component["id"]):
                self.assertEqual(set(component["artifacts"]), {"linux/amd64", "linux/arm64"})
                for artifact in component["artifacts"].values():
                    self.assertRegex(artifact["sha256"], r"^[0-9a-f]{64}$")
                    self.assertGreater(artifact["size_bytes"], 0)

    def test_component_version_must_be_a_safe_string(self):
        for component_id in ("beads", "openspec", "codebase-memory", "superpowers"):
            for version in (None, [], {}, True, "", "../invalid", "v" * 65):
                with self.subTest(component=component_id, version=version):
                    data = load_manifest(ROOT / "versions/components.lock.json")
                    component = next(item for item in data["components"] if item["id"] == component_id)
                    component["version"] = version
                    with self.assertRaisesRegex(ValueError, "component version"):
                        validate_manifest(data)
            with self.subTest(component=component_id, version="missing"):
                data = load_manifest(ROOT / "versions/components.lock.json")
                component = next(item for item in data["components"] if item["id"] == component_id)
                del component["version"]
                with self.assertRaisesRegex(ValueError, "component version"):
                    validate_manifest(data)

    def test_native_version_catalog_contains_current_pin_and_trusted_rollback(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        beads = next(item for item in data["components"] if item["id"] == "beads")
        catalog = beads["version_catalog"]
        self.assertIn(beads["version"], catalog)
        self.assertIn("1.3.3", catalog)
        self.assertEqual(catalog[beads["version"]], beads["artifacts"])

    def test_beads_1_4_is_catalogued_without_switching_existing_deployments(self):
        manifest = load_manifest(ROOT / "versions/components.lock.json")
        beads = next(item for item in manifest["components"] if item["id"] == "beads")
        self.assertEqual(beads["version"], "1.3.4")
        staged = beads["version_catalog"]["1.4.0"]
        self.assertEqual(set(staged), {"linux/amd64", "linux/arm64"})
        for arch in ("amd64", "arm64"):
            artifact = staged[f"linux/{arch}"]
            self.assertEqual(artifact["name"], f"beads_1.4.0_linux_{arch}.tar.gz")
            self.assertEqual(
                artifact["url"],
                f"https://github.com/gastownhall/beads/releases/download/v1.4.0/{artifact['name']}",
            )

    def test_version_catalog_rejects_bad_digest_and_unpinned_current_version(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        beads = next(item for item in data["components"] if item["id"] == "beads")
        beads["version_catalog"]["1.3.3"]["linux/amd64"]["sha256"] = "bad"
        with self.assertRaisesRegex(ValueError, "beads/1.3.3.*SHA-256"):
            validate_manifest(data)
        data = load_manifest(ROOT / "versions/components.lock.json")
        beads = next(item for item in data["components"] if item["id"] == "beads")
        del beads["version_catalog"][beads["version"]]
        with self.assertRaisesRegex(ValueError, "current version must be in version catalog"):
            validate_manifest(data)

    def test_platform_runtime_dependencies_remain_candidates(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        platform = {item["id"]: item for item in data["platform_components"]}
        self.assertEqual(set(platform), {"mcp-python-sdk", "openai-tunnel-client"})
        self.assertEqual(platform["mcp-python-sdk"]["version"], "2.3.0")
        self.assertEqual(platform["mcp-python-sdk"]["status"], "candidate")
        self.assertEqual(platform["openai-tunnel-client"]["version"], "0.0.22")
        self.assertEqual(platform["openai-tunnel-client"]["status"], "candidate")

    def test_unqualified_component_cannot_be_promoted_in_manifest(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        data["components"][0]["status"] = "active"
        with self.assertRaisesRegex(ValueError, "must remain candidates"):
            validate_manifest(data)

    def test_boolean_schema_version_is_rejected(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        data["schema_version"] = True
        with self.assertRaisesRegex(ValueError, "schema_version 1"):
            validate_manifest(data)

    def test_missing_product_root_manifest_falls_back_to_source_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict(os.environ, {"MCP_LAB_ROOT": temporary}, clear=True):
                self.assertEqual(
                    default_manifest_path(),
                    ROOT / "versions" / "components.lock.json",
                )

    def test_component_summaries_are_fresh_objects(self):
        with patch.dict(os.environ, {"MCP_LAB_ROOT": str(ROOT)}, clear=False):
            first = component_summaries()
            first[0]["name"] = "caller mutation"
            self.assertNotEqual(component_summaries()[0]["name"], "caller mutation")


if __name__ == "__main__":
    unittest.main()
