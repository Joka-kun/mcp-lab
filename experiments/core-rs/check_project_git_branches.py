"""Real Python/Rust MCP diff for bounded descriptor-mounted Git branch inventory."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

from mcp_lab.state import register_workspace

from catalog_parity import PROFILES
from check import CORE, RUST, git, server
from check_project_catalog import call, error, repo_at
from check_workspace_lifecycle import blank_fixture
from check_workspace_metadata import path_footprint
from check_workspace_rename import observe_fixture_open


TOOL = "project_git_branches"
SECRET = "fixture-secret-not-a-ref"
FORMAT = "%(refname)%09%(objectname)%09%(upstream:short)%09%(upstream:track)"


def invoke_git(base, repo, *argv, input=None):
    return subprocess.run(
        ["git", "-C", repo, *argv], env={
            "HOME": str(base), "PATH": os.defpath, "LC_ALL": "C.UTF-8",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
        },
        check=True, capture_output=True, timeout=10, input=input,
    ).stdout


def register(env, name, path):
    with patch.dict(os.environ, env, clear=True):
        return register_workspace(name, path).id


def refresh(original, snapshot):
    for suffix in ("-wal", "-shm", "-journal"):
        assert not Path(str(original) + suffix).exists()
    shutil.copyfile(original, snapshot)
    snapshot.chmod(0o600)


def tracked_fixture(base, repo):
    root = repo_at(base, repo)
    git(base, repo, "branch", "-M", "main")
    git(base, repo, "remote", "add", "origin", f"https://fixture:{SECRET}@example.invalid/not-contacted.git")
    commit_tree = invoke_git(base, repo, "rev-parse", f"{root}^{{tree}}").strip().decode()
    def commit(label):
        return invoke_git(base, repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                          "-c", "commit.gpgSign=false", "commit-tree", commit_tree, "-p", root,
                          "-m", label).strip().decode()
    local, remote = commit("synthetic local"), commit("synthetic peer")
    for name, ours, theirs in (
        ("ahead", local, root), ("behind", root, remote), ("split", local, remote),
        ("equal", root, root), ("gone", root, None),
    ):
        git(base, repo, "update-ref", f"refs/heads/{name}", ours)
        if theirs is not None:
            git(base, repo, "update-ref", f"refs/remotes/origin/{name}", theirs)
        git(base, repo, "config", f"branch.{name}.remote", "origin")
        git(base, repo, "config", f"branch.{name}.merge", f"refs/heads/{name}")
    git(base, repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/equal")
    git(base, repo, "branch", "feature/Café-Я", local)
    git(base, repo, "tag", "not-a-branch", root)
    git(base, repo, "checkout", "--detach", "-q", root)
    (repo / "do-not-read.txt").write_text(SECRET, encoding="utf-8")
    return root, local, remote


@contextmanager
def paired(python_env, rust_env, flags):
    with (
        server("core", python_env, [*CORE, *flags], stderr=subprocess.DEVNULL) as (py, _),
        server("rust", rust_env, [RUST, *flags], stderr=subprocess.DEVNULL) as (rs, _),
    ):
        yield py, rs

class GitBranchesParity(unittest.TestCase):
    def pair(self, py, rs, **args):
        left = call(py, TOOL, args)
        right = call(rs, TOOL, args)
        self.assertEqual(right, left)  # includes order and full text, not just parsed JSON
        self.assertFalse(right["isError"], right)
        self.assertEqual(len(right["content"]), 1)
        self.assertEqual(json.loads(right["content"][0]["text"]), right["structuredContent"])
        self.assertNotIn(SECRET, right["content"][0]["text"])
        return right["structuredContent"]

    def test_exact_local_remote_and_tracking_all_roles(self):
        with blank_fixture() as (base, fixture, original, writable, snapshot, py_env, rust_env):
            tracked = fixture / "selected"
            base_oid, local, remote = tracked_fixture(base, tracked)
            vid = register(py_env, "Café Straße", tracked)
            sha256 = fixture / "sha256"
            oid256 = repo_at(base, sha256, object_format="sha256")
            # Unrelated tags must not exhaust the branch-only output budget.
            packed = sha256 / ".git" / "packed-refs"
            packed.write_text("# pack-refs with: sorted\n" + "".join(
                f"{oid256} refs/tags/tag-{i:05d}\n" for i in range(9000)
            ), encoding="ascii")
            self.assertGreater(len(invoke_git(base, sha256, "for-each-ref", "--format", FORMAT,
                                              "refs/")), 512 * 1024)
            self.assertLess(len(invoke_git(base, sha256, "for-each-ref", "--format", FORMAT,
                                           "refs/heads/", "refs/remotes/")), 512 * 1024)
            oid_id = register(py_env, "SHA256 repository", sha256)
            unborn = fixture / "unborn"
            repo_at(base, unborn, commit=False)
            # Its name deliberately equals the other workspace ID. ID wins.
            empty_id = register(py_env, vid, unborn)
            refresh(original, snapshot)
            before = path_footprint(base)
            database_bytes = [(p, p.read_bytes()) for p in (original, writable, snapshot)]
            for role, flags in PROFILES.items():
                with self.subTest(role=role), paired(py_env, rust_env, flags) as (py, rs):
                    self.assertEqual(py.list_tools()[TOOL], rs.list_tools()[TOOL])
                    with observe_fixture_open(tracked / "do-not-read.txt") as opened:
                        result = self.pair(py, rs, workspace_id=vid, ignored_extra=SECRET)
                        self.assertEqual(result, self.pair(py, rs, workspace_id="  Cafe\u0301 STRASSE  "))
                        self.assertFalse(opened(), "branch inventory opened worktree contents")
                        self.assertEqual((tracked / "do-not-read.txt").read_text(), SECRET)
                        self.assertTrue(opened(), "positive control: deliberate file read")
                    local_refs = result["local"]
                    self.assertEqual([row["name"] for row in local_refs], [
                        "ahead", "behind", "equal", "feature/Café-Я", "gone", "main", "split",
                    ])
                    observed = {row["name"]: (row["commit"], row["upstream"], row["tracking"]) for row in local_refs}
                    self.assertEqual(observed, {
                        "ahead": (local, "origin/ahead", "[ahead 1]"),
                        "behind": (base_oid, "origin/behind", "[behind 1]"),
                        "equal": (base_oid, "origin/equal", None),
                        "feature/Café-Я": (local, None, None),
                        "gone": (base_oid, "origin/gone", "[gone]"),
                        "main": (base_oid, None, None),
                        "split": (local, "origin/split", "[ahead 1, behind 1]"),
                    })
                    self.assertEqual([row["name"] for row in result["remote"]], [
                        "origin/HEAD", "origin/ahead", "origin/behind", "origin/equal", "origin/split",
                    ])
                    self.assertEqual([row["commit"] for row in result["remote"]],
                                     [base_oid, base_oid, remote, base_oid, remote])
                    self.assertTrue(all(row["upstream"] is None and row["tracking"] is None
                                        for row in result["remote"]))
                    self.assertEqual(self.pair(py, rs, workspace_id=empty_id), {"local": [], "remote": []})
                    bits = self.pair(py, rs, workspace_id=oid_id)
                    self.assertEqual([row["commit"] for row in bits["local"]], [oid256])
                    self.assertEqual(len(oid256), 64)
                    for args, reason in (({"extra": SECRET}, "Field required"),
                                         ({"workspace_id": [SECRET]}, "Input should be a valid string"),
                                         ({"workspace_id": None}, "Input should be a valid string"),
                                         ({"workspace_id": ""}, f"Error executing tool {TOOL}"),
                                         ({"workspace_id": "unregistered"}, f"Error executing tool {TOOL}")):
                        reference, candidate = call(py, TOOL, args), call(rs, TOOL, args)
                        for item in (reference, candidate):
                            self.assertTrue(item["isError"], item)
                            self.assertNotIn("structuredContent", item)
                            self.assertIn(reason, item["content"][0]["text"])
                        self.assertNotIn(SECRET, candidate["content"][0]["text"])
            self.assertEqual(path_footprint(base), before)
            self.assertEqual([(p, p.read_bytes()) for p, _ in database_bytes], database_bytes)

    def test_scope_and_non_self_contained_repositories_refuse_without_reading_outside(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            outside = base / "owned-but-outside"
            repo_at(base, outside)
            no_scope = register(py_env, "Outside", outside)

            impostor = fixture / "linked-git-dir"
            impostor.mkdir()
            (impostor / ".git").write_text(f"gitdir: {outside / '.git'}\n")
            no_link = register(py_env, "Linked", impostor)

            alternate = fixture / "with-alternates"
            repo_at(base, alternate)
            info = alternate / ".git" / "objects" / "info"
            (info / "alternates").write_text(f"{outside / '.git' / 'objects'}\n")
            no_alternates = register(py_env, "Alternate", alternate)

            configured = fixture / "with-include"
            repo_at(base, configured)
            outside_config = outside / ".git" / "config"
            git(base, configured, "config", "include.path", str(outside_config))
            no_include = register(py_env, "Include", configured)

            plain = fixture / "not-git"
            plain.mkdir()
            no_git = register(py_env, "Not Git", plain)
            refresh(original, snapshot)
            before = path_footprint(base)
            for role, flags in PROFILES.items():
                with self.subTest(role=role), paired(py_env, rust_env, flags) as (py, rs):
                    self.assertFalse(call(py, TOOL, {"workspace_id": no_scope})["isError"])
                    self.assertEqual(call(py, TOOL, {"workspace_id": no_git}), error(TOOL))
                    with observe_fixture_open(outside_config) as opened_config:
                        for wid in (no_scope, no_link, no_alternates, no_include, no_git, str(outside)):
                            self.assertEqual(call(rs, TOOL, {"workspace_id": wid}), error(TOOL))
                        self.assertFalse(opened_config())
                        outside_config.read_text()
                        self.assertTrue(opened_config())
            self.assertEqual(path_footprint(base), before)

    def test_unrelated_refs_do_not_use_the_branch_output_budget(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            selected = fixture / "selected"
            sha = repo_at(base, selected)
            git(base, selected, "branch", "-M", "main")
            git(base, selected, "update-ref", "refs/remotes/origin/kept", sha)
            packed = selected / ".git" / "packed-refs"
            packed.write_text("# pack-refs with: sorted\n" + "".join(
                f"{sha} refs/{namespace}/unrelated-{i:04}-{'x' * 125}\n"
                for namespace in ("notes", "tags") for i in range(1800)
            ))
            # Reproduce the old wide call's overflow without changing ref
            # contents or adding fake rows on the MCP transport.
            self.assertGreater(len(invoke_git(base, selected, "for-each-ref", "--format", FORMAT, "refs/")),
                               512 * 1024)
            wid = register(py_env, "Many unrelated refs", selected)
            refresh(original, snapshot)
            before = path_footprint(base)
            for role, flags in PROFILES.items():
                with self.subTest(role=role), paired(py_env, rust_env, flags) as (py, rs):
                    result = self.pair(py, rs, workspace_id=wid)
                    self.assertEqual([x["ref"] for x in result["local"]], ["refs/heads/main"])
                    self.assertEqual([x["ref"] for x in result["remote"]], ["refs/remotes/origin/kept"])
                    self.assertEqual([x["commit"] for x in result["local"] + result["remote"]], [sha, sha])
            self.assertEqual(path_footprint(base), before)

    def test_native_output_bound_and_malformed_ref_shape(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            bulk = fixture / "bulk"
            sha = repo_at(base, bulk)
            giant = bulk / ".git" / "packed-refs"
            giant.write_text("# pack-refs with: sorted\n" + "".join(
                f"{sha} refs/heads/large-{i:04}-{'x' * 125}\n" for i in range(3300)
            ))
            raw = invoke_git(base, bulk, "for-each-ref", "--format", FORMAT, "refs/heads")
            self.assertGreater(len(raw), 512 * 1024)
            self.assertLess(len(raw), 800 * 1024)
            wid = register(py_env, "Large ref fixture", bulk)

            malformed = fixture / "line-separator"
            repo_at(base, malformed)
            git(base, malformed, "branch", "bad\u2028ref")
            invalid = register(py_env, "Non-portable ref text", malformed)
            refresh(original, snapshot)
            before = path_footprint(base)
            with paired(py_env, rust_env, PROFILES["full"]) as (py, rs):
                for wid in (wid, invalid):
                    left, right = call(py, TOOL, {"workspace_id": wid}), call(rs, TOOL, {"workspace_id": wid})
                    self.assertEqual(left, right)
                    self.assertEqual(right, error(TOOL))
            self.assertEqual(path_footprint(base), before)


if __name__ == "__main__":
    unittest.main()
