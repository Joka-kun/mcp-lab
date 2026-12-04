from __future__ import annotations

import unittest
from pathlib import Path

from mcp_lab.components import load_manifest, validate_manifest

ROOT = Path(__file__).resolve().parents[1]


class ComponentManifestTests(unittest.TestCase):
    def test_manifest_has_exactly_four_mandatory_components(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        self.assertEqual(
            {item["id"] for item in data["components"]},
            {"beads", "openspec", "codebase-memory", "superpowers"},
        )

    def test_every_component_is_pending_until_native_qualification(self):
        data = load_manifest(ROOT / "versions/components.lock.json")
        for component in data["components"]:
            with self.subTest(component=component["id"]):
                self.assertEqual(component["status"], "candidate")
                self.assertEqual(component["verification"]["status"], "pending")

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


if __name__ == "__main__":
    unittest.main()
