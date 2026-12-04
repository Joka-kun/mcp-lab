"""Contract checks for the pinned upstream Developer Ecosystem manifest."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "versions" / "components.lock.json"


class DeveloperComponentManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def test_manifest_identity_and_schema(self):
        self.assertEqual(self.data["schema_version"], 1)
        self.assertEqual(self.data["product"], "MCP Lab")
        self.assertEqual(self.data["repository"], "Joka-kun/mcp-lab")
        self.assertEqual(self.data["updated_at"], "2026-12-04")

    def test_all_four_upstream_components_are_mandatory_candidates(self):
        components = {item["id"]: item for item in self.data["components"]}
        self.assertEqual(set(components), {"beads", "openspec", "codebase-memory", "superpowers"})
        expected = {
            "beads": ("1.3.4", "MIT", "native-cli"),
            "openspec": ("2.3.0", "MIT", "native-cli-and-agent-workflows"),
            "codebase-memory": ("0.12.1", "MIT", "native-cli"),
            "superpowers": ("7.0.2", "MIT", "agent-skills-plugin"),
        }
        for component_id, (version, license_id, integration) in expected.items():
            with self.subTest(component=component_id):
                item = components[component_id]
                self.assertEqual(item["version"], version)
                self.assertEqual(item["license"], license_id)
                self.assertEqual(item["profile"], "developer")
                self.assertEqual(item["integration"], integration)
                self.assertEqual(item["verification"]["status"], "pending")

    def test_binary_components_pin_both_supported_linux_architectures(self):
        components = {item["id"]: item for item in self.data["components"]}
        for component_id in ("beads", "openspec", "codebase-memory"):
            with self.subTest(component=component_id):
                item = components[component_id]
                self.assertEqual(set(item["artifacts"]), {"linux/amd64", "linux/arm64"})
                self.assertTrue(item["checksum_manifest"].startswith("https://"))
                for artifact in item["artifacts"].values():
                    self.assertTrue(artifact["name"])
                    self.assertGreater(artifact["size_bytes"], 0)

    def test_superpowers_is_pinned_to_an_exact_git_commit(self):
        item = next(x for x in self.data["components"] if x["id"] == "superpowers")
        self.assertEqual(item["tag"], "v7.0.2")
        self.assertRegex(item["commit"], re.compile(r"^[0-9a-f]{40}$"))

    def test_platform_dependencies_are_pinned_candidates(self):
        components = {item["id"]: item for item in self.data["platform_components"]}
        self.assertEqual(set(components), {"mcp-python-sdk", "openai-tunnel-client"})
        self.assertEqual(components["mcp-python-sdk"]["version"], "2.3.0")
        self.assertEqual(components["mcp-python-sdk"]["protocol_revision"], "2026-07-28")
        self.assertEqual(components["openai-tunnel-client"]["version"], "0.0.22")
        self.assertEqual(components["openai-tunnel-client"]["status"], "candidate")

    def test_open_spec_change_and_roadmap_exist(self):
        self.assertTrue((ROOT / "openspec/changes/greenfield-platform/proposal.md").is_file())
        self.assertTrue((ROOT / "openspec/changes/greenfield-platform/specs/platform/spec.md").is_file())
        self.assertTrue((ROOT / "openspec/changes/greenfield-platform/tasks.md").is_file())
        roadmap = (ROOT / "ROADMAP.md").read_text(encoding="utf-8")
        self.assertIn("Canonical task tracker:** Beads", roadmap)
        self.assertIn("not yet initialized", roadmap)


if __name__ == "__main__":
    unittest.main()
