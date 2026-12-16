from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from mcp_lab.cli import main
from mcp_lab.state import get_workspace, list_workspaces


class ProjectTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.state = root / "state"
        environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)})
        environment.start()
        self.addCleanup(environment.stop)
        self.repo = root / "external"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "example.txt").write_text("before\n")
        self.git("add", "example.txt")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "base")
        self.patch = root / "change.patch"
        self.patch.write_text(
            "diff --git a/example.txt b/example.txt\n--- a/example.txt\n+++ b/example.txt\n"
            "@@ -1 +1 @@\n-before\n+after\n",
        )

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True, timeout=10).strip()

    def cli(self, *args):
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(list(args))
        if code:
            return code, stderr.getvalue()
        return code, json.loads(stdout.getvalue())

    def start(self, project_id):
        return self.cli(
            "workflow", "start", "--project-id", project_id, "--request", "Update the value",
            "--patch", str(self.patch), "--check", sys.executable, "-c",
            "from pathlib import Path; assert Path('example.txt').read_text() == 'after\\n'",
        )

    def test_local_attachment_runs_without_remote_and_leaves_third_party_repo_untouched(self):
        with patch("mcp_lab.projects._github", side_effect=AssertionError("unexpected network")):
            code, project = self.cli("project", "attach", "External", "--path", str(self.repo))
            self.assertEqual(code, 0, project)
            self.assertEqual(project["mode"], "local")
            code, run = self.start(project["id"])
        self.assertEqual(code, 0, run)
        self.assertEqual(run["status"], "verified")
        self.assertEqual(run["project_id"], project["id"])
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("remote"), "")

    def test_discovery_limits_lookup_to_catalog_paths(self):
        from contextlib import nullcontext
        from mcp_lab import projects, state

        with patch.dict(os.environ, {"MCP_LAB_PROJECTS_ROOT": str(self.repo.parent)}):
            attached = projects.attach_project("My Alias", path=self.repo, repository=None, remote=None)
            with state._database() as db:
                db.execute("BEGIN")
                db.executemany(
                    "INSERT INTO projects(id,name,repository) VALUES (?,?,?)",
                    ((f"p{i}", f"name{i}", f"owner/repo{i}") for i in range(1000)),
                )
                db.commit()
                db.execute("PRAGMA query_only=ON")
                # One path lookup is cheap. Abort an accidental full scan or sort.
                db.set_progress_handler(lambda: 1, 1000)
                with patch.object(projects, "_database", return_value=nullcontext(db)):
                    self.assertEqual(projects.discover_local_projects("my alias"), [{
                        "name": "My Alias", "path": str(self.repo),
                        "project_id": attached.id, "workspace_id": attached.workspace_id,
                    }])

    def test_attaching_a_plain_folder_is_refused_with_explicit_git_guidance(self):
        plain = self.repo.parent / "plain"
        plain.mkdir()
        code, error = self.cli("project", "attach", "Plain", "--path", str(plain))
        self.assertNotEqual(code, 0)
        self.assertIn("Git repository", error)
        self.assertIn("git init", error)
        self.assertFalse((plain / ".git").exists())
        code, projects = self.cli("project", "list")
        self.assertEqual(code, 0, projects)
        self.assertEqual(projects, [])

    def test_a_git_failure_that_is_not_about_repos_propagates(self):
        with patch("mcp_lab.projects._git",
                   side_effect=RuntimeError("Git rev-parse failed: timed out")):
            code, error = self.cli("project", "attach", "Timeout", "--path", str(self.repo))
        self.assertEqual(code, 1)
        self.assertIn("timed out", error)
        self.assertNotIn("Git repository", error)

    def test_a_git_worktree_attaches_as_a_local_project(self):
        worktree = self.repo.parent / "worktree"
        subprocess.check_output(
            ["git", "worktree", "add", "-q", "-b", "feature", str(worktree), "HEAD"],
            cwd=self.repo, timeout=30,
        )
        code, project = self.cli("project", "attach", "Worktree", "--path", str(worktree))
        self.assertEqual(code, 0, project)
        self.assertEqual(project["mode"], "local")
        self.assertEqual(project["path"], str(worktree.resolve()))

    def test_github_reads_without_creating_a_workspace_or_checkout(self):
        with patch("mcp_lab.projects._github") as request:
            code, project = self.cli("project", "attach", "Remote", "--repo", "Owner/Project")
            self.assertEqual(code, 0, project)
            request.assert_not_called()
            request.side_effect = [{"has_issues": True}, [{"number": 7}, {"number": 8, "pull_request": {}}]]
            with patch("mcp_lab.projects.shutil.which", return_value=sys.executable):
                result, issues = self.cli("project", "github", project["id"], "--section", "issues")
            self.assertEqual(result, 0, issues)
            self.assertEqual(issues, [{"number": 7}])
            self.assertEqual(request.call_args.args[3:], ("--method", "GET", "repos/owner/project/issues", "-f", "per_page=20"))
            request.side_effect = None
            request.return_value = {"full_name": "Owner/Project", "temp_clone_token": "credential"}
            with patch("mcp_lab.projects.shutil.which", return_value=sys.executable):
                metadata_code, metadata = self.cli("project", "github", project["id"], "--section", "repository")
            self.assertEqual(metadata_code, 0)
            self.assertEqual(metadata, {"full_name": "Owner/Project"})
        self.assertEqual(list_workspaces(), [])
        self.assertFalse(any(self.state.glob("github-*")))
        code, error = self.start(project["id"])
        self.assertEqual(code, 1)
        self.assertIn("needs a local checkout", error)

    def test_disabled_issues_do_not_block_actions(self):
        _, project = self.cli("project", "attach", "Remote", "--repo", "owner/project")
        with (
            patch("mcp_lab.projects._github", side_effect=[
                {"has_issues": False}, {"workflow_runs": [{"id": 97}]},
            ]) as request,
            patch("mcp_lab.projects.shutil.which", return_value=sys.executable),
        ):
            self.assertEqual(self.cli("project", "github", project["id"], "--section", "issues"),
                             (0, {"status": "disabled", "issues": []}))
            self.assertEqual(self.cli("project", "github", project["id"], "--section", "actions"),
                             (0, [{"id": 97}]))
            self.assertEqual([call.args[5] for call in request.call_args_list],
                             ["repos/owner/project", "repos/owner/project/actions/runs"])

    def test_github_limits_rows_at_the_remote_request(self):
        _, project = self.cli("project", "attach", "Remote", "--repo", "owner/project")
        with (
            patch("mcp_lab.projects._github", return_value=[
                {"name": "main"}, {"name": "extra"},
            ]) as request,
            patch("mcp_lab.projects.shutil.which", return_value=sys.executable),
        ):
            status, rows = self.cli("project", "github", project["id"], "--section", "branches", "--limit", "1")
            self.assertEqual(status, 0)
            self.assertEqual(rows, [{"name": "main"}])
            self.assertEqual(request.call_args.args[3:], (
                "--method", "GET", "repos/owner/project/branches", "-f", "per_page=1",
            ))
            status, error = self.cli("project", "github", project["id"], "--limit", "21")
            self.assertEqual(status, 1)
            self.assertIn("between 1 and 20", error)
            request.assert_called_once()

    def test_hybrid_promotes_remote_attachment_and_rechecks_remote_without_network(self):
        self.git("remote", "add", "origin", "git@github.com:Owner/Project.git")
        with patch("mcp_lab.projects._github", side_effect=AssertionError("unexpected network")):
            _, remote = self.cli("project", "attach", "Mixed", "--repo", "Owner/Project")
            code, hybrid = self.cli("project", "attach", "Mixed", "--path", str(self.repo), "--repo", "owner/project")
            self.assertEqual(code, 0, hybrid)
            self.assertEqual((hybrid["id"], hybrid["mode"]), (remote["id"], "hybrid"))
            code, run = self.start(hybrid["id"])
            self.assertEqual(code, 0, run)
            self.assertEqual(run["status"], "verified")
            self.git("remote", "set-url", "--push", "origin", "https://github.com/owner/other.git")
            code, error = self.start(hybrid["id"])
        self.assertEqual(code, 1)
        self.assertIn("does not match owner/project", error)

    def test_mismatch_and_conflicting_attachments_leave_existing_state_intact(self):
        self.git("remote", "add", "origin", "https://github.com/another/project")
        code, _ = self.cli("project", "attach", "External", "--path", str(self.repo), "--repo", "owner/project")
        self.assertEqual(code, 1)
        self.assertEqual(list_workspaces(), [])
        self.git("remote", "set-url", "origin", "https://github.com/owner/project.git")
        _, local = self.cli("project", "attach", "External", "--path", str(self.repo))
        _, remote = self.cli("project", "attach", "Remote", "--repo", "owner/project")
        code, error = self.cli("project", "attach", "External", "--path", str(self.repo), "--repo", "owner/project")
        self.assertEqual(code, 1)
        self.assertIn("different project records", error)
        self.assertEqual(self.cli("project", "list")[1], [local, remote])

    def test_v1_database_retains_workspace_id_on_project_attachment(self):
        self.state.mkdir(mode=0o700)
        database = self.state / "state.sqlite3"
        with sqlite3.connect(database) as connection:
            connection.execute(
                """CREATE TABLE workspaces (id TEXT PRIMARY KEY, name TEXT NOT NULL,
                   name_key TEXT NOT NULL UNIQUE, root_path TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL)""",
            )
            connection.execute("PRAGMA user_version=1")
            connection.execute(
                "INSERT INTO workspaces VALUES (?, ?, ?, ?, ?)",
                ("previous-id", "Existing", "existing", str(self.repo), "2026-01-01"),
            )
        database.chmod(0o600)
        code, project = self.cli("project", "attach", "New Label", "--path", str(self.repo))
        self.assertEqual(code, 0, project)
        self.assertEqual(project["workspace_id"], "previous-id")
        self.assertEqual(get_workspace("previous-id").name, "Existing")
