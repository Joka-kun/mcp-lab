"""Git project lifecycle regression coverage.

Covers the Project Manager read operations, the two-repository comparison and
the two-phase merge, including the safety guarantees: source worktrees and
indexes are never modified, existing branches are never overwritten, and a
moved HEAD between preview and apply is refused.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from mcp_lab import cli, project_git
from mcp_lab.broker import BrokerClient, BrokerConfig, BrokerServer, BrokerService
from mcp_lab.project_git import ProjectGitError
from mcp_lab.state import register_workspace


def _git(root: Path, *arguments: str) -> str:
    return subprocess.check_output(["git", *arguments], cwd=root, text=True, timeout=30)


def _commit(root: Path, message: str) -> None:
    _git(root, "add", ".")
    _git(root, "-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", message)


class ProjectGitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.catalog = self.root / "catalog"
        self.catalog.mkdir()
        environment = patch.dict(os.environ, {
            "MCP_LAB_STATE_DIR": str(self.root / "state"),
            "MCP_LAB_BROKER_SOCKET": str(self.root / "broker.sock"),
            "MCP_LAB_PROJECTS_ROOT": str(self.catalog),
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.execution_root = self.root / "exec"
        self.execution_root.mkdir()
        self.execution_root.chmod(0o750)
        self.config = BrokerConfig(
            socket_path=self.root / "broker.sock",
            execution_root=self.execution_root,
            data_dir=self.root / "broker-data",
            workspace_root=self.root,
        )
        self.service = BrokerService(self.config)
        self.server = BrokerServer(self.service, self.config)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.addCleanup(self.service.close)

    def repository(self, name: str, files: dict[str, str], message: str = "base") -> tuple[str, Path]:
        root = self.root / name
        root.mkdir()
        _git(root, "init", "-q", "-b", "main")
        for path, content in files.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        _commit(root, message)
        return register_workspace(name, root).id, root

    def snapshot(self, root: Path) -> tuple[str, str, str]:
        return (
            _git(root, "rev-parse", "HEAD"),
            _git(root, "status", "--porcelain=v1", "--untracked-files=all"),
            _git(root, "ls-files", "-s"),
        )

    # -- read operations -------------------------------------------------
    def test_inspect_branches_history_and_remotes_are_bounded_and_read_only(self):
        workspace_id, root = self.repository("alpha", {"f.txt": "a\n"})
        _git(root, "remote", "add", "origin", "https://user:secret@example.test/repo.git")
        before = self.snapshot(root)
        index = root / ".git" / "index"
        index_before = index.read_bytes()
        # A stat-only change normally makes git status refresh the index.
        path = root / "f.txt"
        stat = path.stat()
        os.utime(path, (stat.st_atime, stat.st_mtime + 30))
        with patch.object(project_git, "_repository", wraps=project_git._repository) as resolve:
            inspected = project_git.inspect_source(workspace_id)
        resolve.assert_called_once_with(workspace_id)
        self.assertEqual(index.read_bytes(), index_before)
        self.assertEqual(inspected["head_sha"], _git(root, "rev-parse", "HEAD").strip())
        self.assertEqual(inspected["branch"], "main")
        self.assertFalse(inspected["dirty"])
        self.assertEqual(inspected["commit_count"], 1)
        branches = project_git.list_branches(workspace_id)
        self.assertEqual([branch["name"] for branch in branches["local"]], ["main"])
        history = project_git.list_history(workspace_id, limit=5)
        self.assertEqual(len(history["commits"]), 1)
        remotes = project_git.list_remotes(workspace_id)
        self.assertNotIn("secret", str(remotes))
        self.assertIn("***@", remotes["remotes"][0]["fetch_url"])
        self.assertEqual(self.snapshot(root), before)

    def test_inspect_detached_dirty_checkout_skips_metadata_symlinks(self):
        workspace_id, root = self.repository("detached", {"a": "original"})
        _git(root, "switch", "-q", "--detach")
        (root / "out").mkdir()
        (root / "out" / "new").write_text("untracked")
        before = project_git.inspect_source(workspace_id)
        (root / ".git" / "link").symlink_to(root / "out" / "new")
        after = project_git.inspect_source(workspace_id)
        self.assertEqual(after, before)
        self.assertIsNone(after["branch"])
        self.assertTrue(after["dirty"])
        self.assertEqual(after["object_format"], _git(root, "rev-parse", "--show-object-format").strip())
        self.assertEqual(after["root_commits"], [after["head_sha"]])

    def test_remote_query_credentials_are_masked_in_both_read_operations(self):
        workspace_id, root = self.repository("query", {"f.txt": "a\n"})
        _git(root, "remote", "add", "origin",
             "https://user:sentinel-user@example.test/repo.git?token=sentinel-token"
             "&safe=ok&Password=sentinel-password&auth=sentinel-auth&key=sentinel-key#frag")
        for report in (project_git.list_remotes(workspace_id),
                       project_git.inspect_source(workspace_id)):
            for remote in report["remotes"]:
                for url in (remote["fetch_url"], remote["push_url"]):
                    self.assertNotIn("sentinel", url)
                    self.assertEqual(
                        url, "https://***@example.test/repo.git?token=***"
                        "&safe=ok&Password=***&auth=***&key=***#frag",
                    )

    def test_validate_reports_integrity_and_rollback_capability(self):
        workspace_id, root = self.repository("beta", {"f.txt": "a\n"})
        before = self.snapshot(root)
        report = project_git.validate_repository(workspace_id)
        self.assertEqual(report["integrity"], "ok")
        self.assertFalse(report["rollback_available"])
        self.assertEqual(self.snapshot(root), before)
        (root / "f.txt").write_text("b\n")
        _commit(root, "second commit")
        before = self.snapshot(root)
        self.assertTrue(project_git.validate_repository(workspace_id)["rollback_available"])
        self.assertEqual(self.snapshot(root), before)

    def test_history_limit_is_bounded(self):
        workspace_id, _ = self.repository("gamma", {"f.txt": "a\n"})
        with self.assertRaises(ProjectGitError):
            project_git.list_history(workspace_id, limit=0)
        with self.assertRaises(ProjectGitError):
            project_git.list_history(workspace_id, limit=project_git._MAX_HISTORY + 1)

    # -- comparison ------------------------------------------------------
    def test_compare_one_repository_fetches_both_branch_tips_together(self):
        workspace, root = self.repository("pair", {"base": "same"})
        _git(root, "switch", "-q", "-c", "candidate/one")
        (root / "new").write_text("added")
        _commit(root, "second")
        before = self.snapshot(root)
        for source_branch in ("main", "candidate/one"):
            with self.subTest(source=source_branch), patch.object(project_git, "_git", wraps=project_git._git) as calls:
                result = project_git.compare_repositories(
                    workspace, workspace, target_branch="main", source_branch=source_branch,
                )
                self.assertEqual(sum(call.args[1] == "fetch" for call in calls.call_args_list), 1)
                self.assertEqual(result["identical_trees"], source_branch == "main")
                self.assertEqual(result["behind"], int(source_branch != "main"))
                self.assertEqual(result["merge_base"], _git(root, "rev-parse", "main").strip())
                self.assertEqual(self.snapshot(root), before)

    def test_compare_does_not_report_failed_probes_as_unrelated_or_unchanged(self):
        workspace, _ = self.repository("failed-probe", {"f": "base"})
        original = project_git._git
        for command in ("merge-base", "rev-list", "diff"):
            def failed(root, *args, **kwargs):
                if args[0] == command:
                    return project_git.ProcessResult(128, "", "failure")
                return original(root, *args, **kwargs)
            with self.subTest(command=command), patch.object(project_git, "_git", side_effect=failed):
                with self.assertRaises(ProjectGitError):
                    project_git.compare_repositories(workspace, workspace)

    def test_compare_shared_history_reports_merge_base_and_differences(self):
        target_id, target = self.repository("shared-target", {"f.txt": "a\n"})
        source = self.root / "shared-source"
        _git(self.root, "clone", "-q", str(target), str(source))
        (source / "g.txt").write_text("b\n")
        _commit(source, "indep")
        source_id = register_workspace("shared-source", source).id
        comparison = project_git.compare_repositories(target_id, source_id)
        self.assertFalse(comparison["unrelated_histories"])
        self.assertIsNotNone(comparison["merge_base"])
        self.assertTrue(comparison["duplicate_clone"] or comparison["changed_files"])

    def test_compare_independent_history_reports_unrelated_and_duplicate_evidence(self):
        target_id, target = self.repository("indep-target", {"f.txt": "a\n"})
        source_id, source = self.repository("indep-source", {"h.txt": "c\n"}, "other")
        comparison = project_git.compare_repositories(target_id, source_id)
        self.assertTrue(comparison["unrelated_histories"])
        self.assertFalse(comparison["duplicate_clone"])
        self.assertEqual(comparison["shared_root_commits"], [])

    def test_compare_detects_duplicate_clones_of_one_project(self):
        target_id, target = self.repository("dup-target", {"f.txt": "a\n"})
        clone = self.root / "dup-clone"
        _git(self.root, "clone", "-q", str(target), str(clone))
        source_id = register_workspace("dup-clone", clone).id
        comparison = project_git.compare_repositories(target_id, source_id)
        self.assertTrue(comparison["duplicate_clone"])
        self.assertTrue(comparison["shared_root_commits"])

    # -- merge -----------------------------------------------------------
    def test_cli_listed_local_publication_is_a_usable_merge_source(self):
        workspace, root = self.repository("local", {"f.txt": "base\n"})
        branch = "mcp-lab/run-example-attempt-1"
        _git(root, "switch", "-q", "-c", branch)
        (root / "f.txt").write_text("reviewed\n")
        _commit(root, "reviewed")
        _git(root, "switch", "-q", "main")
        before = self.snapshot(root)

        def run(*args):
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(cli.main(["project", "git", *args]), 0)
            return json.loads(output.getvalue())

        branches = run("branches", workspace)["local"]
        listed = next(item for item in branches if item["ref"] == f"refs/heads/{branch}")
        self.assertEqual(listed["name"], branch)
        preview = run("merge-preview", workspace, workspace,
                      "--target-branch", "main", "--source-branch", listed["name"])
        receipt = run("merge-apply", preview["plan_id"], "--confirm")["receipt"]
        self.assertEqual(receipt["source_head"], listed["commit"])
        self.assertEqual(_git(root, "show", f"{receipt['branch']}:f.txt"), "reviewed\n")
        self.assertEqual(self.snapshot(root), before)

    def test_merge_shared_history_creates_branch_and_preserves_both_histories(self):
        target_id, target = self.repository("m-target", {"f.txt": "a\n"})
        source_id, source = self.repository("m-source", {"f.txt": "a\n", "g.txt": "b\n"}, "indep")
        target_before, source_before = self.snapshot(target), self.snapshot(source)
        preview = project_git.merge_preview(target_id, source_id)
        plan = preview["plan"]
        self.assertEqual(plan["conflicts"], [])
        applied = project_git.merge_apply(plan["plan_id"], confirmed=True)
        self.assertEqual(applied["status"], "created")
        receipt = applied["receipt"]
        self.assertEqual(receipt["tree_sha"], plan["result_tree"])
        self.assertFalse(receipt["worktree_modified"])
        self.assertFalse(receipt["index_modified"])
        branches = [branch["name"] for branch in project_git.list_branches(target_id)["local"]]
        self.assertIn(receipt["branch"], branches)
        # Both histories are reachable from the result branch.
        self.assertEqual(
            _git(target, "rev-list", "--count", receipt["commit_sha"]).strip(), "3",
        )
        self.assertEqual(self.snapshot(target), target_before)
        self.assertEqual(self.snapshot(source), source_before)

    def test_merge_independent_history_allows_unrelated_histories(self):
        target_id, target = self.repository("u-target", {"f.txt": "a\n"})
        source_id, source = self.repository("u-source", {"h.txt": "c\n"}, "unrelated")
        preview = project_git.merge_preview(target_id, source_id)
        self.assertIsNone(preview["plan"]["merge_base"])
        applied = project_git.merge_apply(preview["plan_id"], confirmed=True)
        self.assertEqual(applied["status"], "created")
        self.assertEqual(_git(target, "rev-list", "--count", applied["receipt"]["commit_sha"]).strip(), "3")

    def test_merge_into_subdirectory_places_source_under_prefix(self):
        target_id, target = self.repository("d-target", {"f.txt": "a\n"})
        source_id, _ = self.repository("d-source", {"pkg/x.txt": "x\n"}, "pkg")
        preview = project_git.merge_preview(target_id, source_id, destination="vendor/pkg")
        applied = project_git.merge_apply(preview["plan_id"], confirmed=True)
        listing = _git(target, "ls-tree", "-r", "--name-only", applied["receipt"]["commit_sha"])
        self.assertIn("vendor/pkg/pkg/x.txt", listing)

    def test_conflicting_merge_is_refused_without_a_strategy(self):
        target_id, _ = self.repository("c-target", {"f.txt": "target\n"})
        source_id, _ = self.repository("c-source", {"f.txt": "source\n"}, "s")
        preview = project_git.merge_preview(target_id, source_id)
        self.assertEqual(preview["plan"]["conflicts"], ["f.txt"])
        with self.assertRaisesRegex(ProjectGitError, "conflict"):
            project_git.merge_apply(preview["plan_id"], confirmed=True)

    def test_merge_preview_refuses_failed_or_incomplete_git_output(self):
        target_id, _ = self.repository("bad-target", {"a.txt": "a\n"})
        source_id, _ = self.repository("bad-source", {"b.txt": "b\n"})
        original = project_git._git
        for command, result in (
            ("merge-base", project_git.ProcessResult(128, "", "failure")),
            ("merge-tree", project_git.ProcessResult(128, "a" * 40 + "\n", "")),
            ("merge-tree", project_git.ProcessResult(1, "a" * 40 + "\n", "")),
            ("merge-tree", project_git.ProcessResult(0, "a" * 40 + "\n", "", True)),
            ("diff", project_git.ProcessResult(128, "", "failure")),
        ):
            with self.subTest(command=command, result=result):
                def faulty(root, *args, **kwargs):
                    if args[0] == command:
                        return result
                    return original(root, *args, **kwargs)
                with patch.object(project_git, "_git", side_effect=faulty):
                    with self.assertRaises(ProjectGitError):
                        project_git.merge_preview(target_id, source_id)

    def test_merge_preview_refuses_refs_changed_during_fetch(self):
        target_id, target = self.repository("race-target", {"a.txt": "a\n"})
        source_id, _ = self.repository("race-source", {"b.txt": "b\n"})
        original = project_git._fetch_pair

        def moved(*args):
            (target / "a.txt").write_text("new\n")
            _commit(target, "new target")
            return original(*args)

        with patch.object(project_git, "_fetch_pair", side_effect=moved):
            with self.assertRaisesRegex(ProjectGitError, "fetched Git refs changed"):
                project_git.merge_preview(target_id, source_id)

    def test_conflict_strategy_selects_one_side(self):
        target_id, target = self.repository("s-target", {"f.txt": "target\n"})
        source_id, _ = self.repository("s-source", {"f.txt": "source\n"}, "s")
        preview = project_git.merge_preview(target_id, source_id, strategy="source")
        self.assertEqual(preview["plan"]["resolved"], ["f.txt"])
        applied = project_git.merge_apply(preview["plan_id"], confirmed=True)
        content = _git(target, "show", f"{applied['receipt']['commit_sha']}:f.txt")
        self.assertEqual(content, "source\n")

    def test_merge_resolves_literal_paths_and_modify_delete_in_scratch_only(self):
        paths = ["имя файла.txt", " spaces ", "line\nbreak", "*"]
        target_id, target = self.repository("literal", {"removed": "base\n"})
        _git(target, "switch", "-q", "-c", "candidate")
        (target / "removed").unlink()
        for path in paths:
            (target / path).write_text("source\n")
        _commit(target, "source")
        _git(target, "switch", "-q", "main")
        for path in [*paths, "removed", "target-only"]:
            (target / path).write_text("target\n")
        _commit(target, "target")
        before = self.snapshot(target)
        preview = project_git.merge_preview(
            target_id, target_id, source_branch="candidate", strategy="source",
        )
        self.assertCountEqual(preview["plan"]["resolved"], [*paths, "removed"])
        self.assertCountEqual(preview["plan"]["changed_files"], [*paths, "removed"])
        applied = project_git.merge_apply(preview["plan_id"], confirmed=True)
        commit = applied["receipt"]["commit_sha"]
        for path in paths:
            self.assertEqual(_git(target, "show", f"{commit}:{path}"), "source\n")
        self.assertEqual(_git(target, "ls-tree", commit, "--", "removed"), "")
        self.assertEqual(_git(target, "show", f"{commit}:target-only"), "target\n")
        self.assertEqual(self.snapshot(target), before)

    def test_same_branch_names_in_both_repositories_do_not_collide(self):
        target_id, _ = self.repository("n-target", {"f.txt": "a\n"})
        source_id, _ = self.repository("n-source", {"g.txt": "b\n"}, "s")
        preview = project_git.merge_preview(
            target_id, source_id, target_branch="main", source_branch="main",
        )
        applied = project_git.merge_apply(preview["plan_id"], confirmed=True)
        self.assertEqual(applied["status"], "created")

    def test_merge_sha256_repositories_uses_matching_scratch_format(self):
        with patch.dict(os.environ, {"GIT_DEFAULT_HASH": "sha256"}):
            target_id, target = self.repository("sha256-target", {"a.txt": "a\n"})
            source_id, _ = self.repository("sha256-source", {"b.txt": "b\n"})
        before = self.snapshot(target)
        self.assertEqual(len(before[0].strip()), 64)
        preview = project_git.merge_preview(target_id, source_id)
        result = project_git.merge_apply(preview["plan_id"], confirmed=True)
        self.assertEqual(result["status"], "created")
        self.assertEqual(len(result["receipt"]["commit_sha"]), 64)
        self.assertEqual(self.snapshot(target), before)

    def test_merge_refuses_mixed_git_formats_before_fetch(self):
        with patch.dict(os.environ, {"GIT_DEFAULT_HASH": "sha256"}):
            target_id, target = self.repository("sha256-mixed", {"a.txt": "a\n"})
        with patch.dict(os.environ, {"GIT_DEFAULT_HASH": "sha1"}):
            source_id, source = self.repository("sha1-mixed", {"b.txt": "b\n"})
        before = self.snapshot(target), self.snapshot(source)
        with self.assertRaisesRegex(ProjectGitError, "different object formats"):
            project_git.merge_preview(target_id, source_id)
        self.assertEqual((self.snapshot(target), self.snapshot(source)), before)

    def test_merge_selected_noncurrent_branch_preserves_head_and_fetch_head(self):
        target_id, target = self.repository("branch-target", {"a.txt": "a\n"})
        source_id, _ = self.repository("branch-source", {"b.txt": "b\n"})
        base = _git(target, "rev-parse", "main").strip()
        _git(target, "checkout", "-b", "other")
        (target / "other.txt").write_text("other\n")
        _commit(target, "other")
        before = self.snapshot(target)
        fetch_head = target / ".git" / "FETCH_HEAD"
        fetch_head.write_text("unchanged\n")
        preview = project_git.merge_preview(target_id, source_id, target_branch="main")
        result = project_git.merge_apply(preview["plan_id"], confirmed=True)
        self.assertEqual(result["status"], "created")
        self.assertEqual(result["receipt"]["target_head"], base)
        self.assertEqual(self.snapshot(target), before)
        self.assertEqual(fetch_head.read_text(), "unchanged\n")

    def test_merge_ref_race_on_noncurrent_branch_is_refused(self):
        target_id, target = self.repository("race-branch-target", {"a.txt": "a\n"})
        source_id, _ = self.repository("race-branch-source", {"b.txt": "b\n"})
        _git(target, "checkout", "-b", "other")
        (target / "other.txt").write_text("other\n")
        _commit(target, "other")
        preview = project_git.merge_preview(target_id, source_id, target_branch="main")
        original = BrokerService._git_run

        def moved(service, root, arguments, **kwargs):
            if (root == target and arguments[:2] == ["update-ref", "--stdin"]
                    and b"create " in (kwargs.get("input_data") or b"")):
                _git(target, "branch", "-f", "main", "other")
            return original(service, root, arguments, **kwargs)

        with patch.object(BrokerService, "_git_run", new=moved):
            with self.assertRaises(ProjectGitError):
                project_git.merge_apply(preview["plan_id"], confirmed=True)
        branches = [item["name"] for item in project_git.list_branches(target_id)["local"]]
        self.assertNotIn(f"mcp-lab/merge-{preview['plan_id'][:12]}", branches)

    def test_merge_checks_both_local_refs_in_the_create_transaction(self):
        for source_branch in ("candidate", "HEAD"):
            with self.subTest(source=source_branch):
                workspace, root = self.repository(f"source-race-{source_branch}", {"f": "base\n"})
                _git(root, "switch", "-q", "-c", "candidate")
                (root / "f").write_text("candidate\n")
                _commit(root, "candidate")
                if source_branch != "HEAD":
                    _git(root, "switch", "-q", "main")
                plan = project_git.merge_preview(
                    workspace, workspace, target_branch="main", source_branch=source_branch, branch="result",
                )
                original = BrokerService._git_run

                def moved(service, path, args, **kwargs):
                    if path == root and b"create refs/heads/result " in (kwargs.get("input_data") or b""):
                        _git(root, "update-ref", "refs/heads/candidate", "main")
                    return original(service, path, args, **kwargs)

                with patch.object(BrokerService, "_git_run", moved), self.assertRaises(ProjectGitError):
                    project_git.merge_apply(plan["plan_id"], confirmed=True)
                self.assertEqual(_git(root, "for-each-ref", "refs/heads/result"), "")

    def test_merge_rechecks_external_source_after_object_transfer(self):
        target_id, target = self.repository("late-target", {"a": "a\n"})
        source_id, source = self.repository("late-source", {"b": "b\n"})
        plan = project_git.merge_preview(target_id, source_id, branch="result")
        original = BrokerService._git_run

        def moved(service, path, args, **kwargs):
            result = original(service, path, args, **kwargs)
            if path == target and args[0] == "fetch":
                (source / "b").write_text("next\n")
                _commit(source, "source advanced")
            return result

        with patch.object(BrokerService, "_git_run", moved), self.assertRaises(ProjectGitError):
            project_git.merge_apply(plan["plan_id"], confirmed=True)
        self.assertEqual(_git(target, "for-each-ref", "refs/heads/result"), "")

    def test_merge_postcheck_refuses_same_tree_substitution_without_overwriting_it(self):
        workspace, root = self.repository("substitution", {"a": "a\n"})
        _git(root, "switch", "-q", "-c", "candidate")
        (root / "a").write_text("candidate\n")
        _commit(root, "candidate")
        plan = project_git.merge_preview(workspace, workspace, target_branch="main", branch="result")
        original = BrokerService._git_run

        def moved(service, path, args, **kwargs):
            result = original(service, path, args, **kwargs)
            if path == root and b"create refs/heads/result " in (kwargs.get("input_data") or b""):
                _git(root, "update-ref", "refs/heads/result", "candidate")
            return result

        with patch.object(BrokerService, "_git_run", moved), self.assertRaises(ProjectGitError):
            project_git.merge_apply(plan["plan_id"], confirmed=True)
        self.assertEqual(_git(root, "rev-parse", "result"), _git(root, "rev-parse", "candidate"))
        self.assertEqual(project_git._load_plan(plan["plan_id"])["status"], "previewed")

    def test_merge_does_not_follow_dangling_result_ref_or_double_verify_head_alias(self):
        workspace, root = self.repository("alias", {"a": "a\n"})
        _git(root, "symbolic-ref", "refs/heads/result", "refs/heads/unexpected")
        plan = project_git.merge_preview(workspace, workspace, source_branch="main", branch="result")
        with self.assertRaises(ProjectGitError):
            project_git.merge_apply(plan["plan_id"], confirmed=True)
        self.assertEqual(_git(root, "for-each-ref", "refs/heads/unexpected"), "")
        self.assertEqual(_git(root, "symbolic-ref", "refs/heads/result").strip(), "refs/heads/unexpected")
        plan = project_git.merge_preview(workspace, workspace, source_branch="main")
        self.assertEqual(project_git.merge_apply(plan["plan_id"], confirmed=True)["status"], "created")

    def test_merge_retries_after_lost_receipt(self):
        target_id, _ = self.repository("retry-target", {"a.txt": "a\n"})
        source_id, _ = self.repository("retry-source", {"b.txt": "b\n"})
        preview = project_git.merge_preview(target_id, source_id)
        original = project_git._load_plan(preview["plan_id"])
        first = project_git.merge_apply(preview["plan_id"], confirmed=True)
        (project_git._plan_directory() / f"{preview['plan_id']}.json").write_text(
            __import__("json").dumps(original), encoding="utf-8",
        )
        second = project_git.merge_apply(preview["plan_id"], confirmed=True)
        self.assertEqual(second["status"], "existing")
        self.assertEqual(second["receipt"]["commit_sha"], first["receipt"]["commit_sha"])

    def test_uncommitted_source_changes_do_not_block_a_merge(self):
        target_id, _ = self.repository("dirt-target", {"f.txt": "a\n"})
        source_id, source = self.repository("dirt-source", {"f.txt": "a\n", "g.txt": "b\n"}, "s")
        (source / "g.txt").write_text("dirty\n")
        preview = project_git.merge_preview(target_id, source_id)
        applied = project_git.merge_apply(preview["plan_id"], confirmed=True)
        self.assertEqual(applied["status"], "created")
        self.assertIn(" M g.txt", _git(source, "status", "--porcelain=v1", "--untracked-files=all"))

    def test_head_moved_between_preview_and_apply_is_refused(self):
        target_id, target = self.repository("h-target", {"f.txt": "a\n"})
        source_id, source = self.repository("h-source", {"g.txt": "b\n"}, "s")
        preview = project_git.merge_preview(target_id, source_id)
        (target / "f.txt").write_text("moved\n")
        _commit(target, "move")
        with self.assertRaisesRegex(ProjectGitError, "HEAD changed"):
            project_git.merge_apply(preview["plan_id"], confirmed=True)
        branches = [branch["name"] for branch in project_git.list_branches(target_id)["local"]]
        self.assertNotIn(f"mcp-lab/merge-{preview['plan_id'][:12]}", branches)

    def test_repeated_apply_returns_the_existing_receipt(self):
        target_id, _ = self.repository("r-target", {"f.txt": "a\n"})
        source_id, _ = self.repository("r-source", {"g.txt": "b\n"}, "s")
        preview = project_git.merge_preview(target_id, source_id)
        first = project_git.merge_apply(preview["plan_id"], confirmed=True)
        second = project_git.merge_apply(preview["plan_id"], confirmed=True)
        self.assertEqual(second["status"], "existing")
        self.assertEqual(second["receipt"]["commit_sha"], first["receipt"]["commit_sha"])

    def test_repeated_apply_refuses_a_moved_or_deleted_merge_result(self):
        target_id, target = self.repository("stale-target", {"a": "a\n"})
        source_id, _ = self.repository("stale-source", {"b": "b\n"})
        plan_id = project_git.merge_preview(target_id, source_id)["plan_id"]
        branch = project_git.merge_apply(plan_id, confirmed=True)["receipt"]["branch"]
        ref = f"refs/heads/{branch}"
        for args in (("update-ref", ref, "main"), ("update-ref", "-d", ref)):
            _git(target, *args)
            before = _git(target, "show-ref")
            with self.subTest(args=args), self.assertRaisesRegex(ProjectGitError, "merge result branch"):
                project_git.merge_apply(plan_id, confirmed=True)
            self.assertEqual(_git(target, "show-ref"), before)

    def test_existing_result_branch_is_never_overwritten(self):
        target_id, target = self.repository("e-target", {"f.txt": "a\n"})
        source_id, _ = self.repository("e-source", {"g.txt": "b\n"}, "s")
        preview = project_git.merge_preview(target_id, source_id, branch="mcp-lab/merge-fixed")
        _git(target, "branch", "mcp-lab/merge-fixed", "main")
        with self.assertRaisesRegex(ProjectGitError, "already exists"):
            project_git.merge_apply(preview["plan_id"], confirmed=True)

    def test_unavailable_source_repository_is_refused(self):
        target_id, _ = self.repository("x-target", {"f.txt": "a\n"})
        source_id, source = self.repository("x-source", {"g.txt": "b\n"}, "s")
        preview = project_git.merge_preview(target_id, source_id)
        source.rmdir() if not any(source.iterdir()) else None
        for path in source.rglob("*"):
            if path.is_file():
                path.unlink()
        for path in sorted(source.rglob("*"), reverse=True):
            if path.is_dir():
                path.rmdir()
        source.rmdir()
        with self.assertRaises(ProjectGitError):
            project_git.merge_apply(preview["plan_id"], confirmed=True)

    def test_substituted_workspace_root_is_refused(self):
        target_id, target = self.repository("p-target", {"f.txt": "a\n"})
        source_id, _ = self.repository("p-source", {"g.txt": "b\n"}, "s")
        preview = project_git.merge_preview(target_id, source_id)
        replacement = self.root / "p-target-replaced"
        replacement.mkdir()
        _git(replacement, "init", "-q", "-b", "main")
        (replacement / "f.txt").write_text("other\n")
        _commit(replacement, "other")
        target.rename(self.root / "p-target-old")
        replacement.rename(target)
        with self.assertRaises(ProjectGitError):
            project_git.merge_apply(preview["plan_id"], confirmed=True)

    def test_apply_requires_explicit_confirmation(self):
        target_id, _ = self.repository("k-target", {"f.txt": "a\n"})
        source_id, _ = self.repository("k-source", {"g.txt": "b\n"}, "s")
        preview = project_git.merge_preview(target_id, source_id)
        with self.assertRaises(ProjectGitError):
            project_git.merge_apply(preview["plan_id"], confirmed=False)

    def test_unknown_plan_is_refused(self):
        with self.assertRaises(ProjectGitError):
            project_git.merge_apply("0" * 32, confirmed=True)

    def test_expired_plan_is_refused(self):
        target_id, _ = self.repository("t-target", {"f.txt": "a\n"})
        source_id, _ = self.repository("t-source", {"g.txt": "b\n"}, "s")
        preview = project_git.merge_preview(target_id, source_id)
        plan = project_git._load_plan(preview["plan_id"])
        plan["expires_at"] = 0
        (project_git._plan_directory() / f"{preview['plan_id']}.json").write_text(
            __import__("json").dumps(plan), encoding="utf-8",
        )
        with self.assertRaisesRegex(ProjectGitError, "expired"):
            project_git.merge_apply(preview["plan_id"], confirmed=True)

    def test_interrupted_apply_leaves_no_branch_and_can_recover(self):
        target_id, target = self.repository("i-target", {"f.txt": "a\n"})
        source_id, _ = self.repository("i-source", {"g.txt": "b\n"}, "s")
        preview = project_git.merge_preview(target_id, source_id)
        with patch.object(BrokerService, "_merge_workspace_branch", side_effect=ProjectGitError("interrupted")):
            with self.assertRaises(ProjectGitError):
                project_git.merge_apply(preview["plan_id"], confirmed=True)
        branches = [branch["name"] for branch in project_git.list_branches(target_id)["local"]]
        self.assertNotIn(f"mcp-lab/merge-{preview['plan_id'][:12]}", branches)
        applied = project_git.merge_apply(preview["plan_id"], confirmed=True)
        self.assertEqual(applied["status"], "created")

    def test_broker_refuses_unconfirmed_merge(self):
        target_id, _ = self.repository("b-target", {"f.txt": "a\n"})
        source_id, _ = self.repository("b-source", {"g.txt": "b\n"}, "s")
        preview = project_git.merge_preview(target_id, source_id)
        request = {
            "operation": "workspace.git.merge",
            "plan_id": preview["plan_id"],
            "target_workspace_id": target_id,
            "source_workspace_id": source_id,
            "confirmed": False,
        }
        with self.assertRaisesRegex(Exception, "confirmation"):
            BrokerClient(self.config.socket_path, timeout=30).call(request)

    def test_broker_audits_the_merge_operation(self):
        target_id, _ = self.repository("a-target", {"f.txt": "a\n"})
        source_id, _ = self.repository("a-source", {"g.txt": "b\n"}, "s")
        preview = project_git.merge_preview(target_id, source_id)
        project_git.merge_apply(preview["plan_id"], confirmed=True)
        with self.service._store._connect() as connection:
            operations = [
                row[0] for row in connection.execute(
                    "SELECT operation FROM broker_audit WHERE operation = 'workspace.git.merge'"
                )
            ]
        self.assertTrue(operations)


    # -- import and move -------------------------------------------------
    def test_import_clones_history_branches_and_tags_and_is_idempotent(self):
        source = self.root / "src-repo"
        source.mkdir()
        _git(source, "init", "-q", "-b", "main")
        (source / "f.txt").write_text("a\n")
        _commit(source, "base")
        _git(source, "tag", "v1")
        _git(source, "checkout", "-q", "-b", "feature")
        (source / "g.txt").write_text("b\n")
        _commit(source, "feature")
        before = self.snapshot(source)
        with patch("mcp_lab.state.list_workspaces", side_effect=AssertionError("unexpected registry scan")):
            first = project_git.import_repository("imported", str(source), confirm=True)
        self.assertEqual(first["status"], "imported")
        target = Path(first["path"])
        self.assertTrue((target / ".git").is_dir())
        tags = _git(target, "tag", "-l")
        self.assertIn("v1", tags)
        branches = [b["name"] for b in project_git.list_branches(first["workspace_id"])["local"]]
        self.assertIn("feature", branches)
        second = project_git.import_repository("imported", str(source), confirm=True)
        self.assertEqual(second["status"], "existing")
        self.assertEqual(second["path"], first["path"])
        self.assertEqual(second["workspace_id"], first["workspace_id"])
        from mcp_lab.state import list_workspaces

        rows = [w for w in list_workspaces() if w.path == first["path"]]
        self.assertEqual(len(rows), 1)
        self.assertEqual(self.snapshot(source), before)

    def test_import_refuses_a_different_repository_in_the_destination(self):
        source = self.root / "src-a"
        source.mkdir()
        _git(source, "init", "-q", "-b", "main")
        (source / "f.txt").write_text("a\n")
        _commit(source, "base")
        other = self.root / "src-b"
        other.mkdir()
        _git(other, "init", "-q", "-b", "main")
        (other / "h.txt").write_text("h\n")
        _commit(other, "other")
        project_git.import_repository("taken", str(source), confirm=True)
        with self.assertRaisesRegex(ProjectGitError, "different repository"):
            project_git.import_repository("taken", str(other), confirm=True)

    def test_import_requires_confirmation(self):
        source = self.root / "src-c"
        source.mkdir()
        _git(source, "init", "-q", "-b", "main")
        (source / "f.txt").write_text("a\n")
        _commit(source, "base")
        with self.assertRaises(ProjectGitError):
            project_git.import_repository("c", str(source), confirm=False)

    def test_move_relocates_without_replacing_registration(self):
        workspace_id, root = self.repository("move-me", {"f.txt": "a\n"})
        destination = self.catalog / "moved"
        result = project_git.move_project(workspace_id, str(destination), confirm=True)
        self.assertEqual(result["status"], "moved")
        self.assertEqual(result["workspace_id"], workspace_id)
        self.assertTrue((destination / ".git").is_dir())
        self.assertFalse(root.exists())
        inspected = project_git.inspect_source(result["workspace_id"])
        self.assertEqual(inspected["path"], str(destination))

    def test_move_requires_confirmation(self):
        workspace_id, _ = self.repository("move-nc", {"f.txt": "a\n"})
        with self.assertRaises(ProjectGitError):
            project_git.move_project(workspace_id, str(self.catalog / "x"), confirm=False)


    def test_move_rolls_back_registration_when_move_fails(self):
        workspace_id, root = self.repository("move-fail", {"f.txt": "a\n"})
        destination = self.catalog / "moved"
        with patch.object(Path, "rename", side_effect=OSError("disk gone")):
            with self.assertRaisesRegex(ProjectGitError, "project move failed"):
                project_git.move_project(workspace_id, str(destination), confirm=True)
        from mcp_lab.state import get_workspace

        workspace = get_workspace(workspace_id)
        self.assertIsNotNone(workspace)
        self.assertEqual(workspace.path, str(root))
        self.assertTrue(root.is_dir())

    def test_import_url_source_accepts_matching_origin(self):
        target = self.catalog / "url-import"
        target.mkdir()
        _git(target, "init", "-q", "-b", "main")
        (target / "f.txt").write_text("a\n")
        _commit(target, "base")
        url = "https://example.test/repo.git"
        _git(target, "remote", "add", "origin", url)
        result = project_git.import_repository("url-import", url, destination=str(target), confirm=True)
        self.assertEqual(result["status"], "existing")
        self.assertEqual(project_git.inspect_source(result["workspace_id"])["path"], str(target))

    def test_import_url_source_refuses_foreign_repository(self):
        target = self.catalog / "url-foreign"
        target.mkdir()
        _git(target, "init", "-q", "-b", "main")
        (target / "f.txt").write_text("a\n")
        _commit(target, "base")
        _git(target, "remote", "add", "origin", "https://example.test/other.git")
        with self.assertRaisesRegex(ProjectGitError, "different repository"):
            project_git.import_repository(
                "url-foreign", "https://example.test/repo.git",
                destination=str(target), confirm=True,
            )


if __name__ == "__main__":
    unittest.main()
