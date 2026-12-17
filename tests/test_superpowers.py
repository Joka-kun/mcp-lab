from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import superpowers


class SuperpowersSkillTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.package = self.root / "mcp_lab"
        self.skill_path = self.package / "_vendor" / "superpowers" / "skills" / "test-skill" / "SKILL.md"
        self.skill_path.parent.mkdir(parents=True)
        self.content = "---\nname: test-skill\ndescription: A pinned fixture skill.\n---\n\nUse a test-first workflow.\n"
        self.skill_path.write_text(self.content, encoding="utf-8")
        data = self.content.encode("utf-8")
        blob_sha = hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()
        self.manifest = {
            "components": [{
                "id": "superpowers",
                "version": "7.0.2",
                "commit": "a" * 40,
                "skills": [{
                    "id": "test-skill",
                    "path": "_vendor/superpowers/skills/test-skill/SKILL.md",
                    "blob_sha": blob_sha,
                }],
            }]
        }
        self.manifest_patch = patch("mcp_lab.superpowers.load_manifest", return_value=self.manifest)
        self.manifest_patch.start()
        self.addCleanup(self.manifest_patch.stop)
        self.file_patch = patch("mcp_lab.superpowers.__file__", str(self.package / "superpowers.py"))
        self.file_patch.start()
        self.addCleanup(self.file_patch.stop)

    def test_list_and_read_return_only_verified_pinned_skill_content(self):
        listed = superpowers.list_skills()
        self.assertEqual(listed["version"], "7.0.2")
        self.assertEqual([item["id"] for item in listed["skills"]], ["test-skill"])
        self.assertEqual(listed["skills"][0]["summary"], "A pinned fixture skill.")
        read = superpowers.read_skill("test-skill")
        self.assertEqual(read["content"], self.content)
        self.assertFalse(read["executable"])

    def test_tampered_skill_is_rejected(self):
        self.skill_path.write_text(self.content + "\nchanged\n", encoding="utf-8")
        for operation in (superpowers.list_skills, lambda: superpowers.read_skill("test-skill")):
            with self.assertRaisesRegex(superpowers.SuperpowersSkillError, "Git blob SHA"):
                operation()

    def test_both_entrypoints_reject_invalid_or_duplicate_pins(self):
        skills = self.manifest["components"][0]["skills"]
        original = dict(skills[0])
        for bad in ([original, dict(original)], [dict(original, blob_sha=None)],
                    [dict(original, path="README.md")], [None]):
            with self.subTest(pins=bad):
                skills[:] = bad
                for operation in (superpowers.list_skills, lambda: superpowers.read_skill("test-skill")):
                    with self.assertRaises(superpowers.SuperpowersSkillError):
                        operation()
        skills[:] = [original]

    def test_unlisted_and_unsafe_skill_ids_are_rejected(self):
        with self.assertRaisesRegex(superpowers.SuperpowersSkillError, "invalid"):
            superpowers.read_skill("../test-skill")
        with self.assertRaisesRegex(superpowers.SuperpowersSkillError, "allowlist"):
            superpowers.read_skill("not-pinned")

    def test_symlinked_skill_parent_directory_is_rejected(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "SKILL.md").write_text(self.content, encoding="utf-8")
        skill_dir = self.skill_path.parent
        self.skill_path.unlink()
        skill_dir.rmdir()
        skill_dir.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(superpowers.SuperpowersSkillError, "symlink"):
            superpowers.read_skill("test-skill")

    def test_manifest_cannot_redirect_a_skill_to_another_package_file(self):
        self.manifest["components"][0]["skills"][0]["path"] = "README.md"
        with self.assertRaisesRegex(superpowers.SuperpowersSkillError, "pin"):
            superpowers.read_skill("test-skill")

    def test_fifo_skill_file_is_rejected_without_blocking(self):
        self.skill_path.unlink()
        os.mkfifo(self.skill_path)
        with self.assertRaisesRegex(superpowers.SuperpowersSkillError, "regular file"):
            superpowers.read_skill("test-skill")

    def test_symlinked_skill_file_is_rejected(self):
        outside = self.root / "outside.md"
        outside.write_text(self.content, encoding="utf-8")
        self.skill_path.unlink()
        self.skill_path.symlink_to(outside)
        with self.assertRaisesRegex(superpowers.SuperpowersSkillError, "symlink"):
            superpowers.read_skill("test-skill")


if __name__ == "__main__":
    unittest.main()
