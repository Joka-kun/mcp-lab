from pathlib import Path
import tempfile
import unittest

from scripts.check_public_metadata import findings
from scripts.release_notes import release_notes


class PublicationTests(unittest.TestCase):
    def test_metadata_reports_categories_without_values(self):
        text = "/home/person/work\n192.168.10.2\nperson@private.example\n"
        self.assertEqual(findings(text), [
            (1, "user home path"), (2, "private IPv4 address"), (3, "personal email"),
        ])
        self.assertEqual(findings("user@example.com\nunit@desk.service\n"), [])

    def test_release_notes_bind_tag_and_extract_one_section(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n')
            (root / "CHANGELOG.md").write_text(
                "# Changelog\n\n## [1.2.3] - today\n\n### Added\n- Feature\n"
                "\n## [1.2.2] - yesterday\n- Old\n"
            )
            notes = release_notes("v1.2.3", root)
            self.assertIn("Feature", notes)
            self.assertNotIn("Old", notes)
            for tag in ("v1.2.2", "1.2.3", "v1.2.3;exit"):
                with self.assertRaises(ValueError):
                    release_notes(tag, root)
            with (root / "CHANGELOG.md").open("a") as handle:
                handle.write("\n## [1.2.3] - duplicate\n- Again\n")
            with self.assertRaises(ValueError):
                release_notes("v1.2.3", root)
