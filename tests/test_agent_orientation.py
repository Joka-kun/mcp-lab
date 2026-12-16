"""The advertised start path must work over the actual MCP transport."""
import os
import subprocess
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

from mcp import Client
from mcp_lab import beads, projects, workspace_files
from mcp_lab.server import create_server
from mcp_lab.state import register_workspace
from tests import HermeticStateMixin


class AgentOrientationTests(HermeticStateMixin, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ws = register_workspace("sample", self.root)
        self.git("init", "-q")
        (self.root / "README.md").write_text("private body")
        (self.root / "pyproject.toml").write_text("[project]")
        (self.root / "AGENTS.md").symlink_to("README.md")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, timeout=15, text=True).strip()

    async def test_onboarding_is_scoped_and_does_not_provision(self):
        for profile in ("full", "read_only", "project_management"):
            async with Client(create_server(**({} if profile == "full" else {profile: True}))) as client:
                result = await client.call_tool("dev_workspace_context", {"workspace_id": self.ws.id})
                self.assertFalse(result.is_error, result.content)
                data = result.structured_content
                self.assertEqual(data["access_profile"], profile)
                self.assertEqual(data["projects"], [])
                self.assertEqual(data["git"]["head_sha"], self.git("rev-parse", "HEAD"))
                self.assertEqual(data["beads"]["status"], "missing")
                self.assertEqual(data["codebase"]["status"], "missing")
                self.assertNotIn("private body", str(data))
                if profile == "full":
                    self.assertEqual(data["entry_points"], ["README.md", "pyproject.toml"])
                    self.assertIn("dev_read_file", data["next_tools"])
                else:
                    self.assertEqual(data["entry_points"], [])
                    for tool in ("dev_claim", "dev_read_file", "dev_task_create", "codebase_index"):
                        self.assertNotIn(tool, data["next_tools"])
                self.assertFalse((self.root / ".beads").exists())
                self.assertFalse((self.root / "openspec").exists())
                self.assertFalse((Path(os.environ["MCP_LAB_STATE_DIR"]) / "beads" / self.ws.id).exists())

    async def test_missing_beads_guides_first_authorized_write_without_provisioning(self):
        workspace = {"workspace_id": self.ws.id}
        for read_only in (False, True):
            with self.subTest(read_only=read_only):
                async with Client(create_server(read_only=read_only)) as client:
                    context = await client.call_tool("dev_workspace_context", workspace)
                    self.assertFalse(context.is_error, context.content)
                    self.assertEqual("dev_task_create" in context.structured_content["next_tools"], not read_only)
                    for tool in ("dev_tasks", "dev_task_search"):
                        result = await client.call_tool(tool, workspace)
                        self.assertTrue(result.is_error)
                        message = result.content[0].text
                        self.assertIn("beads.metadata_missing", message)
                        self.assertIn("first authorized dev_task_create", message)
        state = Path(os.environ["MCP_LAB_STATE_DIR"])
        self.assertFalse((state / "beads").exists())
        self.assertFalse((state / f"beads-{self.ws.id}.lock").exists())
        self.assertFalse((self.root / ".beads").exists())

    async def test_context_only_reads_the_selected_workspace_project(self):
        projects.attach_project("Other", path=None, repository="owner/other", remote=None)
        self.git("remote", "add", "origin", "https://github.com/owner/sample.git")
        project = projects.attach_project("sample", path=self.root, repository="owner/sample", remote="origin")
        async with Client(create_server(read_only=True)) as client:
            with patch.object(projects, "_project", wraps=projects._project) as materialize:
                result = await client.call_tool("dev_workspace_context", {"workspace_id": self.ws.id})
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(result.structured_content["projects"], [
            {"id": project.id, "mode": "hybrid", "repository": "owner/sample"},
        ])
        materialize.assert_called_once()

    async def test_dirty_workspace_never_suggests_index_or_graph_use(self):
        (self.root / "README.md").write_text("staged change")
        self.git("add", "README.md")
        (self.root / "pyproject.toml").write_text("[changed]")
        args = {"workspace_id": self.ws.id}
        async with Client(create_server()) as client:
            with patch.object(workspace_files, "_diff_stat", wraps=workspace_files._diff_stat) as stats:
                response = await client.call_tool("dev_workspace_context", args)
                stats.assert_not_called()
            self.assertFalse(response.is_error, response.content)
            data = response.structured_content
            self.assertFalse(data["git"]["clean"])
            self.assertNotIn("codebase_index", data["next_tools"])
            self.assertNotIn("codebase_search", data["next_tools"])
            self.assertIn("dev_read_file", data["next_tools"])
            detailed = await client.call_tool("dev_git_status", args)
            self.assertFalse(detailed.is_error, detailed.content)
            status = detailed.structured_content
            self.assertEqual(data["git"], {key: status[key] for key in ("head_sha", "branch", "clean", "truncated")})
            self.assertIn("README.md", status["staged_diff_stat"])
            self.assertIn("pyproject.toml", status["unstaged_diff_stat"])

    async def test_uncapped_search_and_offset(self):
        rows = [{"id": f"sample-{n}", "title": f"Task {n}"} for n in range(117)]
        def read(*args):
            count = int(args[args.index("--limit") + 1])
            return rows[:count or None]
        with patch.object(beads, "_reader", return_value=nullcontext(read)):
            async with Client(create_server()) as client:
                for limit, offset, expected in ((100, 0, rows[:100]), (0, 100, rows[100:]), (0, 0, rows)):
                    result = await client.call_tool("dev_task_search", {
                        "workspace_id": self.ws.id, "limit": limit, "offset": offset,
                    })
                    self.assertFalse(result.is_error, result.content)
                    self.assertEqual(result.structured_content["result"], expected)
                for bad in ({"limit": -1}, {"offset": -1}, {"limit": True}):
                    result = await client.call_tool("dev_task_search", {"workspace_id": self.ws.id, **bad})
                    self.assertTrue(result.is_error)

    async def test_only_confirmed_coverage_recommends_graph_navigation(self):
        head = self.git("rev-parse", "HEAD")
        receipt = {"git_head_sha": head, "coverage": {"README.md": "metadata_match"}}
        with patch("mcp_lab.codebase.index_status", return_value={
            "status": "fresh", "fresh": True, "reasons": [], "receipt": receipt,
        }) as check:
            async with Client(create_server()) as client:
                args = {"workspace_id": self.ws.id}
                first = await client.call_tool("dev_workspace_context", args)
                self.assertNotIn("codebase_search", first.structured_content["next_tools"])
                args["coverage_paths"] = ["README.md"]
                view = await client.call_tool("dev_workspace_context", args)
                self.assertFalse(view.is_error, view.content)
                self.assertEqual(check.call_args.kwargs["coverage_paths"], ("README.md",))
                self.assertIn("codebase_trace", view.structured_content["next_tools"])
                receipt["git_head_sha"] = "0" * len(head)
                stale = await client.call_tool("dev_workspace_context", args)
                self.assertNotIn("codebase_search", stale.structured_content["next_tools"])
                self.assertNotEqual(stale.structured_content["codebase"]["status"], "fresh")

    async def test_native_error_does_not_appear_as_an_empty_backlog(self):
        from mcp_lab.workspace_metadata import status
        metadata = status(self.ws.id)
        metadata["beads"]["status"] = "ready"
        with (
            patch("mcp_lab.workspace_metadata.status", return_value=metadata),
            patch("mcp_lab.developer.list_ready_tasks",
                  side_effect=beads.BeadsReadError("sensitive native text", code="timeout")),
        ):
            async with Client(create_server()) as client:
                r = await client.call_tool("dev_workspace_context", {"workspace_id": self.ws.id})
                self.assertEqual(r.structured_content["beads"], {"status": "unavailable", "reason": "timeout"})
                self.assertNotIn("sensitive native text", str(r))
                self.assertNotIn("dev_task_create", r.structured_content["next_tools"])

    def test_search_validates_skipped_rows_but_only_hashes_the_page(self):
        skipped = {"id": "a", "title": "first", "description": "omitted"}
        visible = {"id": "b", "title": "second", "description": "Ж" * 1001}
        rows = [{"id": "untitled"}, skipped, visible]
        with patch.object(beads, "_reader", return_value=nullcontext(lambda *args: rows)):
            expected = beads.search_tasks(self.root, self.ws.id, limit=0)[1:]
            with patch.object(beads, "_text_digest", wraps=beads._text_digest) as digest:
                self.assertEqual(beads.search_tasks(self.root, self.ws.id, offset=1, limit=1), expected)
                digest.assert_called_once_with(visible["description"])
            for invalid, error in (
                ({"id": "-bad"}, "invalid task ID"),
                ({"dependents": [None]}, "Invalid task relationships"),
                ({"description": 42}, "invalid task text"),
                ({"description": "\ud800"}, "surrogates not allowed"),
            ):
                rows[1] = {**skipped, **invalid}
                with self.subTest(field=next(iter(invalid))), self.assertRaisesRegex(ValueError, error):
                    beads.search_tasks(self.root, self.ws.id, offset=1)

    def test_search_pages_preserve_native_union_and_drop_private_fields(self):
        a, b, c = [{"id": name, "title": name, "notes": "private"} for name in "abc"]
        def read(*args):
            return [a, b] if args[0] == "search" else [b, c]
        with patch.object(beads, "_reader", return_value=nullcontext(read)):
            result = beads.search_tasks(self.root, self.ws.id, "text", offset=1, limit=2, brief=True)
        self.assertEqual(result, [{"id": name, "title": name} for name in "bc"])
