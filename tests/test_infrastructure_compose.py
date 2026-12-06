from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.infrastructure_compose import (
    ComposeProjectError,
    get_compose_project,
    list_compose_projects,
    register_compose_project,
    resolve_compose_path,
    resolve_compose_project,
)


class ComposeProjectRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root_path = Path(self.temporary.name)
        self.state = self.root_path / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.project_root = self.root_path / "webapp"
        self.project_root.mkdir()
        (self.project_root / "compose.yaml").write_text(
            "services:\n  web:\n    image: nginx:latest\n", encoding="utf-8"
        )

    def test_registers_canonical_root_and_file_set(self):
        project = register_compose_project("Web App", self.project_root, ["compose.yaml"])
        self.assertTrue(project.id)
        self.assertEqual(project.name, "Web App")
        self.assertEqual(project.files, ("compose.yaml",))
        self.assertEqual(project.root, str(self.project_root.resolve()))
        self.assertEqual(list_compose_projects(), [project])
        self.assertEqual(get_compose_project(project.id), project)
        resolved, root = resolve_compose_project(project.id)
        self.assertEqual(resolved, project)
        self.assertEqual(root, self.project_root.resolve())

    def test_root_must_be_an_existing_absolute_directory(self):
        with self.assertRaisesRegex(ComposeProjectError, "absolute"):
            register_compose_project("rel", "relative/path", ["compose.yaml"])
        with self.assertRaisesRegex(ComposeProjectError, "exist"):
            register_compose_project("missing", self.root_path / "nope", ["compose.yaml"])
        with self.assertRaisesRegex(ComposeProjectError, "directory"):
            register_compose_project("file", self.project_root / "compose.yaml", ["compose.yaml"])

    def test_duplicate_name_is_rejected(self):
        register_compose_project("Web App", self.project_root, ["compose.yaml"])
        with self.assertRaisesRegex(ComposeProjectError, "already registered"):
            register_compose_project("web app", self.project_root, ["compose.yaml"])

    def test_empty_and_invalid_file_sets_are_rejected(self):
        with self.assertRaisesRegex(ComposeProjectError, "at least one file"):
            register_compose_project("empty", self.project_root, [])
        with self.assertRaisesRegex(ComposeProjectError, "non-empty strings"):
            register_compose_project("bad", self.project_root, [""])
        with self.assertRaisesRegex(ComposeProjectError, "relative"):
            register_compose_project("abs", self.project_root, ["/etc/passwd"])

    def test_missing_file_is_rejected(self):
        with self.assertRaisesRegex(ComposeProjectError, "does not exist"):
            register_compose_project("ghost", self.project_root, ["compose.yaml", "ghost.yaml"])

    def test_traversal_file_is_rejected(self):
        outside = self.root_path / "outside.yaml"
        outside.write_text("services: {}\n", encoding="utf-8")
        with self.assertRaisesRegex(ComposeProjectError, "traverses"):
            register_compose_project("trav", self.project_root, ["../outside.yaml"])

    def test_symlink_escaping_root_is_rejected(self):
        outside = self.root_path / "outside.yaml"
        outside.write_text("services: {}\n", encoding="utf-8")
        link = self.project_root / "linked.yaml"
        link.symlink_to(outside)
        with self.assertRaisesRegex(ComposeProjectError, "outside the project root"):
            register_compose_project("link", self.project_root, ["linked.yaml"])

    def test_directory_entry_is_rejected(self):
        (self.project_root / "subdir").mkdir()
        with self.assertRaisesRegex(ComposeProjectError, "not a regular file"):
            register_compose_project("dir", self.project_root, ["subdir"])

    def test_external_include_is_rejected(self):
        (self.project_root / "compose.yaml").write_text(
            "include:\n  - ../shared/base.yaml\nservices:\n  web:\n    image: nginx\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ComposeProjectError, "outside the project root"):
            register_compose_project("inc", self.project_root, ["compose.yaml"])

    def test_internal_include_is_accepted(self):
        shared = self.project_root / "shared"
        shared.mkdir()
        (shared / "base.yaml").write_text("services: {}\n", encoding="utf-8")
        (self.project_root / "compose.yaml").write_text(
            "include:\n  - path: shared/base.yaml\nservices:\n  web:\n    image: nginx\n",
            encoding="utf-8",
        )
        project = register_compose_project("inc-ok", self.project_root, ["compose.yaml"])
        self.assertEqual(project.files, ("compose.yaml",))

    def test_resolve_compose_path_rejects_arbitrary_paths(self):
        register_compose_project("Web App", self.project_root, ["compose.yaml"])
        self.assertEqual(
            resolve_compose_path(self.project_root / "compose.yaml").name, "Web App"
        )
        with self.assertRaisesRegex(ComposeProjectError, "does not belong"):
            resolve_compose_path(self.root_path / "unregistered" / "compose.yaml")

    def test_resolve_unknown_project_is_rejected(self):
        with self.assertRaisesRegex(ComposeProjectError, "not registered"):
            resolve_compose_project("missing-id")


if __name__ == "__main__":
    unittest.main()