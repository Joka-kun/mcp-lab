from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mcp_lab.components import load_manifest
from mcp_lab.superpowers import (
    REQUIRED_SKILLS,
    SuperpowersValidationError,
    validate_checkout,
    validate_marketplace,
)

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = next(
    item for item in load_manifest(ROOT / "versions" / "components.lock.json")["components"]
    if item["id"] == "superpowers"
)


class SuperpowersMarketplaceTests(unittest.TestCase):
    def test_codex_marketplace_is_pinned_and_opt_in(self):
        result = validate_marketplace(ROOT, COMPONENT)
        self.assertEqual(result["marketplace"], "mcp-lab-developer")
        self.assertEqual(result["version"], "7.0.2")
        self.assertEqual(result["installation"], "AVAILABLE")

    def test_upstream_checkout_requires_exact_commit_and_native_skills(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".codex-plugin").mkdir()
            (root / ".codex-plugin" / "plugin.json").write_text(
                json.dumps({"name": "superpowers", "version": COMPONENT["version"], "skills": "./skills/"}),
                encoding="utf-8",
            )
            (root / "LICENSE").write_text("MIT License\n", encoding="utf-8")
            for name in REQUIRED_SKILLS:
                directory = root / "skills" / name
                directory.mkdir(parents=True)
                (directory / "SKILL.md").write_text(
                    f"---\nname: {name}\ndescription: test fixture\n---\nSkill body\n",
                    encoding="utf-8",
                )

            result = validate_checkout(root, COMPONENT, COMPONENT["commit"])
            self.assertEqual(result["commit"], COMPONENT["commit"])
            self.assertEqual(result["version"], "7.0.2")
            self.assertEqual(len(result["skills_verified"]), len(REQUIRED_SKILLS))

    def test_rejects_a_moving_or_unpinned_commit(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(SuperpowersValidationError, "Git commit"):
                validate_checkout(Path(temporary), COMPONENT, "0" * 40)

    def test_rejects_wrong_upstream_plugin_version(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".codex-plugin").mkdir()
            (root / ".codex-plugin" / "plugin.json").write_text(
                json.dumps({"name": "superpowers", "version": "6.3.0", "skills": "./skills/"}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(SuperpowersValidationError, "version"):
                validate_checkout(root, COMPONENT, COMPONENT["commit"])

    def test_rejects_symlinked_skill_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".codex-plugin").mkdir()
            (root / ".codex-plugin" / "plugin.json").write_text(
                json.dumps({"name": "superpowers", "version": COMPONENT["version"], "skills": "./skills/"}),
                encoding="utf-8",
            )
            (root / "LICENSE").write_text("MIT License\n", encoding="utf-8")
            skills_root = root / "skills"
            skills_root.mkdir()
            outside = root / "outside"
            outside.mkdir()
            (outside / "SKILL.md").write_text(
                "---\nname: using-superpowers\ndescription: test fixture\n---\nSkill body\n",
                encoding="utf-8",
            )
            for name in REQUIRED_SKILLS:
                directory = skills_root / name
                if name == "using-superpowers":
                    directory.symlink_to(outside, target_is_directory=True)
                    continue
                directory.mkdir()
                (directory / "SKILL.md").write_text(
                    f"---\nname: {name}\ndescription: test fixture\n---\nSkill body\n",
                    encoding="utf-8",
                )
            with self.assertRaisesRegex(SuperpowersValidationError, "must not be a symlink"):
                validate_checkout(root, COMPONENT, COMPONENT["commit"])

    def test_rejects_missing_required_skill(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".codex-plugin").mkdir()
            (root / ".codex-plugin" / "plugin.json").write_text(
                json.dumps({"name": "superpowers", "version": COMPONENT["version"], "skills": "./skills/"}),
                encoding="utf-8",
            )
            (root / "skills").mkdir()
            with self.assertRaisesRegex(SuperpowersValidationError, "required upstream skill"):
                validate_checkout(root, COMPONENT, COMPONENT["commit"])

    def test_marketplace_never_auto_installs_or_tracks_a_branch(self):
        marketplace = json.loads(
            (ROOT / ".agents" / "plugins" / "marketplace.json").read_text(encoding="utf-8")
        )
        entry = next(item for item in marketplace["plugins"] if item["name"] == "superpowers")
        self.assertEqual(entry["policy"]["installation"], "AVAILABLE")
        self.assertIn("sha", entry["source"])
        self.assertNotIn("ref", entry["source"])


if __name__ == "__main__":
    unittest.main()
