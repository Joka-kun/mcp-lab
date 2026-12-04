from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from validate_developer_ecosystem import validate_manifest


class DeveloperEcosystemManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(
            (ROOT / "versions" / "developer-ecosystem.lock.json").read_text(encoding="utf-8")
        )

    def test_committed_manifest_is_valid(self):
        self.assertEqual(validate_manifest(self.manifest), [])

    def test_all_four_mandatory_components_are_required(self):
        data = copy.deepcopy(self.manifest)
        data["components"] = [
            item for item in data["components"] if item["id"] != "beads"
        ]
        self.assertTrue(any("missing mandatory components: beads" in e for e in validate_manifest(data)))

    def test_duplicate_component_ids_are_rejected(self):
        data = copy.deepcopy(self.manifest)
        data["components"].append(copy.deepcopy(data["components"][0]))
        self.assertTrue(any("duplicate component id: beads" in e for e in validate_manifest(data)))

    def test_binary_artifacts_require_both_supported_architectures(self):
        data = copy.deepcopy(self.manifest)
        beads = next(item for item in data["components"] if item["id"] == "beads")
        del beads["delivery"]["artifacts"]["linux/arm64"]
        self.assertTrue(any("artifacts must cover exactly" in e for e in validate_manifest(data)))

    def test_malformed_artifact_digest_is_rejected(self):
        data = copy.deepcopy(self.manifest)
        openspec = next(item for item in data["components"] if item["id"] == "openspec")
        openspec["delivery"]["artifacts"]["linux/amd64"]["sha256"] = "latest"
        self.assertTrue(any("sha256 must be 64 lowercase hex" in e for e in validate_manifest(data)))

    def test_artifact_url_must_match_the_pinned_release(self):
        data = copy.deepcopy(self.manifest)
        cbm = next(item for item in data["components"] if item["id"] == "codebase-memory-mcp")
        cbm["delivery"]["artifacts"]["linux/amd64"]["url"] = "https://example.com/latest.tar.gz"
        self.assertTrue(any("URL must point to the pinned upstream release" in e for e in validate_manifest(data)))

    def test_superpowers_must_remain_an_agent_plugin_not_a_daemon(self):
        data = copy.deepcopy(self.manifest)
        superpowers = next(item for item in data["components"] if item["id"] == "superpowers")
        superpowers["delivery"]["background_service"] = True
        self.assertTrue(any("background_service must be false" in e for e in validate_manifest(data)))

    def test_superpowers_commit_is_pinned(self):
        data = copy.deepcopy(self.manifest)
        superpowers = next(item for item in data["components"] if item["id"] == "superpowers")
        superpowers["upstream"]["commit_sha"] = "main"
        self.assertTrue(any("exact 40-character commit" in e for e in validate_manifest(data)))


if __name__ == "__main__":
    unittest.main()
