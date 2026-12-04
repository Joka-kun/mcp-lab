import unittest
from pathlib import Path

from scripts.verify_developer_ecosystem import extract_beads_id, find_project_name, parse_json_output


class DeveloperEcosystemHelpersTests(unittest.TestCase):
    def test_extracts_beads_task_id(self):
        self.assertEqual(extract_beads_id("Created task bd-a3f8.1.1 successfully"), "bd-a3f8.1.1")
        self.assertEqual(extract_beads_id("Created issue: mcp-lab-ozn — smoke task"), "mcp-lab-ozn")

    def test_rejects_output_without_beads_id(self):
        with self.assertRaises(RuntimeError):
            extract_beads_id("Created a task but no identifier was printed")

    def test_parses_project_json(self):
        payload = parse_json_output('{"projects": [{"name": "mcp-lab"}]}')
        self.assertEqual(payload["projects"][0]["name"], "mcp-lab")

    def test_matches_codebase_memory_project_by_root(self):
        payload = {"projects": [{"name": "mcp-lab-ci", "root_path": "/tmp/mcp-lab-worktree"}]}
        self.assertEqual(find_project_name(payload, Path("/tmp/mcp-lab-worktree")), "mcp-lab-ci")


if __name__ == "__main__":
    unittest.main()
