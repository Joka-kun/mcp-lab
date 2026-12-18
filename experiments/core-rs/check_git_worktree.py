"""Real Git status/inspect MCP parity, only over explicitly closed fixtures."""

import json
import os
import subprocess
import unittest

from catalog_parity import PROFILES
from check import RUST, git, server
from check_dev_read_file import commit, write
from check_project_catalog import call, error, repo_at
from check_project_git_branches import paired, refresh, register
from check_workspace_lifecycle import blank_fixture
from check_workspace_metadata import path_footprint
from check_workspace_rename import observe_fixture_open

INSPECT = "project_git_inspect"
STATUS = "dev_git_status"
OPT_IN = "MCP_LAB_SPIKE_WORKTREE_STATUS"
SECRET = "dummy-secret-never-returned"
TRACKED = "docs/Café source.txt"


def public_error(tool, detail):
    return {"isError": True, "content": [{"text": f"Error executing tool {tool}: {detail}", "type": "text"}]}


def allowed(rust_env):
    return {key: value for key, value in rust_env.items() if key != "MCP_LAB_SPIKE_WRITABLE"} | {OPT_IN: "1"}


class GitWorktreeParity(unittest.TestCase):
    def exact(self, py, rs, tool, workspace):
        args = {"workspace_id": workspace, "ignored_extra": True}
        left, right = call(py, tool, args), call(rs, tool, args)
        self.assertFalse(any(SECRET in json.dumps(result) for result in (left, right)), "secret in MCP")
        self.assertEqual(right, left)  # includes the JSON text and key order
        return right

    def test_real_dirty_clean_detached_and_redacted_remotes_all_profiles(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            root = fixture / "selected Git fixture"
            first = repo_at(base, root)
            git(base, root, "branch", "-M", "feature/Café")
            write(root / TRACKED, b"initial\n")
            write(root / "before rename.txt", b"unchanged rename body\n")
            write(root / ".gitignore", b"ignored-tree/\n")
            head = commit(base, root, "Initial worktree files")
            git(base, root, "remote", "add", "origin",
                f"https://{SECRET}@fixture.invalid/project.git?token={SECRET}#ignored")
            git(base, root, "config", f"url.ssh://{SECRET}@mirror.invalid/fixture/.insteadOf", "mirror:")
            git(base, root, "config", "remote.rewrite.url", f"mirror:project.git?token={SECRET}")
            ignored = root / "ignored-tree" / "ignored.txt"
            write(ignored, SECRET.encode())
            wid = register(py_env, "Café Straße", root)

            clean = fixture / "detached"
            oid256 = repo_at(base, clean, object_format="sha256")
            git(base, clean, "checkout", "--detach", "-q", oid256)
            detached = register(py_env, "Detached", clean)
            refresh(original, snapshot)
            before = path_footprint(base)
            with paired(py_env, allowed(rust_env), ()) as (py, rs):
                initial = self.exact(py, rs, INSPECT, wid)["structuredContent"]
                self.assertFalse(initial["dirty"], "ignored-only changes must not set dirty")
                self.assertTrue(self.exact(py, rs, STATUS, wid)["structuredContent"]["clean"])
            self.assertEqual(path_footprint(base), before)

            write(root / TRACKED, b"staged!\n")
            git(base, root, "add", "--", TRACKED)
            write(root / TRACKED, b"modified")
            git(base, root, "mv", "--", "before rename.txt", "after rename.txt")
            write(root / "visible-tree" / "untracked.txt", b"do not return file content")
            config = (root / ".git/config").read_bytes()
            before = path_footprint(base)
            for role, flags in PROFILES.items():
                with self.subTest(role=role), paired(py_env, allowed(rust_env), flags) as (py, rs):
                    for tool in INSPECT, STATUS:
                        self.assertEqual(py.list_tools()[tool], rs.list_tools()[tool])
                    with observe_fixture_open(ignored) as opened:
                        inspected = self.exact(py, rs, INSPECT, "  Cafe\u0301 STRASSE  ")["structuredContent"]
                        changed = self.exact(py, rs, STATUS, wid)["structuredContent"]
                        self.assertFalse(opened(), "Git opened the ignored file's body")
                    with observe_fixture_open(root / TRACKED) as opened:
                        native = call(rs, STATUS, {"workspace_id": wid})
                        self.assertEqual(native["structuredContent"], changed)
                        self.assertTrue(opened(), "native diff stats must read the actual changed file")
                    self.assertEqual(inspected["workspace_id"], wid)
                    self.assertEqual(inspected["path"], str(root))
                    self.assertEqual(inspected["head_sha"], head)
                    self.assertEqual(inspected["branch"], "feature/Café")
                    self.assertEqual(inspected["root_commits"], [first])
                    self.assertEqual(inspected["commit_count"], 2)
                    self.assertEqual(inspected["object_format"], "sha1")
                    self.assertTrue(inspected["dirty"])
                    self.assertEqual(inspected["remotes"], [
                        {"name": name, "fetch_url": url, "push_url": url} for name, url in (
                            ("origin", "https://fixture.invalid/project.git"),
                            ("rewrite", "ssh://mirror.invalid/fixture/project.git"),
                        )
                    ])
                    self.assertFalse(changed["clean"])
                    self.assertFalse(changed["truncated"])
                    self.assertEqual(changed["status_detail"], "all")
                    self.assertTrue(changed["unstaged_diff_stat"] and changed["staged_diff_stat"])
                    entries = {item["path"]: item for item in changed["changed_files"]}
                    self.assertEqual(len(entries), 3)
                    self.assertTrue(entries[TRACKED]["staged"] and entries[TRACKED]["unstaged"])
                    self.assertEqual(entries["after rename.txt"]["index_status"], "R")
                    self.assertTrue(entries["visible-tree/untracked.txt"]["untracked"])
                    for tool, field in ((INSPECT, "dirty"), (STATUS, "clean")):
                        reply = self.exact(py, rs, tool, detached)["structuredContent"]
                        self.assertEqual(reply["head_sha"], oid256)
                        self.assertIsNone(reply["branch"])
                        self.assertEqual(reply[field], tool == STATUS)
            self.assertTrue((root / ".git/config").read_bytes() == config, "modified Git config")
            self.assertEqual(path_footprint(base), before)

    def test_overflow_fallback_never_reports_false_clean(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            cases = []
            for level in ("collapsed-untracked", "tracked-only", "omitted"):
                root = fixture / level
                repo_at(base, root)
                wid = register(py_env, level, root)
                for i in range(600):
                    directory = root / "large" if level == "collapsed-untracked" else root
                    write(directory / (f"{i:04}-" + "x" * 115 + ".txt"), b"worktree fixture\n")
                if level == "omitted":
                    commit(base, root, "Many short tracked file contents")
                    for path in root.glob("*.txt"):
                        path.write_bytes(b"modified differently\n")
                cases.append((wid, level))
            root = fixture / "max-rows"
            repo_at(base, root)
            row_limit = register(py_env, "Max rows", root)
            for i in range(501):
                (root / f"u-{i:03}.txt").touch()
            refresh(original, snapshot)
            before = path_footprint(base)
            for role, flags in PROFILES.items():
                with self.subTest(role=role), paired(py_env, allowed(rust_env), flags) as (py, rs):
                    for wid, detail in cases:
                        result = self.exact(py, rs, STATUS, wid)["structuredContent"]
                        self.assertTrue(result["truncated"])
                        self.assertFalse(result["clean"])
                        self.assertEqual(result["status_detail"], detail)
                        self.assertEqual(len(result["changed_files"]), int(detail == "collapsed-untracked"))
                        if detail == "omitted":
                            self.assertTrue(result["unstaged_diff_stat_truncated"])
                            self.assertLessEqual(len(result["unstaged_diff_stat"].encode()), 16_384)
                    result = self.exact(py, rs, STATUS, row_limit)["structuredContent"]
                    self.assertEqual(result["status_detail"], "all")
                    self.assertEqual(len(result["changed_files"]), 500)
                    self.assertTrue(result["truncated"])
            self.assertEqual(path_footprint(base), before)

    def test_large_index_cannot_hide_missing_gitlink(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            root = fixture / "large-index"
            repo_at(base, root)
            for i in range(2800):
                write(root / (f"{i:04}-" + "x" * 155 + ".txt"), b"fixture\n")
            head = commit(base, root, "Large index")
            wid = register(py_env, "Large index", root)
            refresh(original, snapshot)
            with paired(py_env, allowed(rust_env), ()) as (py, rs):
                self.assertTrue(self.exact(py, rs, STATUS, wid)["structuredContent"]["clean"])
                self.assertFalse(self.exact(py, rs, INSPECT, wid)["structuredContent"]["dirty"])
            git(base, root, "update-index", "--add", "--cacheinfo", f"160000,{head},zz-missing-submodule")
            self.assertFalse((root / "zz-missing-submodule").exists())
            git_env = {"HOME": str(base), "PATH": os.defpath,
                       "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
            index = subprocess.check_output(["git", "-C", str(root), "ls-files", "--stage"],
                                            env=git_env, timeout=5)
            self.assertGreater(index.index(b"160000 "), 512 * 1024)
            modes = subprocess.check_output(["git", "-C", str(root), "ls-files",
                                             "--format=%(objectmode)"], env=git_env, timeout=5)
            self.assertIn(b"160000", modes.splitlines())
            self.assertLess(len(modes), 65_536)
            before = path_footprint(base)
            for role, flags in PROFILES.items():
                with self.subTest(role=role), paired(py_env, allowed(rust_env), flags) as (_, rs):
                    for tool in (STATUS, INSPECT):
                        result = call(rs, tool, {"workspace_id": wid})
                        self.assertTrue(result.get("isError"), f"{tool}: large index hid a gitlink")
            self.assertEqual(path_footprint(base), before)

    def test_scope_and_opt_in_precede_file_contents(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            outside = base / "outside"
            repo_at(base, outside)
            outside_id = register(py_env, "Outside", outside)
            outside_config = outside / ".git/config"
            outside_blob = outside / "sentinel.txt"
            write(outside_blob, SECRET.encode())
            rejected = [outside_id]
            for violation in ("root-link", "nested", "linked", "hardlink", "include", "filter", "alternate",
                              "gitlink", "too-large"):
                root = fixture / violation
                if violation == "linked":
                    git(base, outside, "worktree", "add", "--detach", "-q", str(root))
                    rejected.append(register(py_env, violation, root))
                    continue
                head = repo_at(base, root)
                wid = register(py_env, violation, root)
                if violation == "root-link":
                    root.rename(fixture / "old-root")
                    root.symlink_to(outside, target_is_directory=True)
                elif violation == "nested":
                    repo_at(base, root / "child")
                elif violation == "hardlink":
                    os.link(outside_blob, root / "linked-body.txt")
                elif violation == "include":
                    git(base, root, "config", "include.path", str(outside_config))
                elif violation == "filter":
                    git(base, root, "config", "filter.fixture.clean", str(outside_blob))
                    write(root / ".gitattributes", b"*.txt filter=fixture\n")
                elif violation == "alternate":
                    write(root / ".git" / "objects" / "info" / "alternates",
                          os.fsencode(outside / ".git" / "objects") + b"\n")
                elif violation == "gitlink":
                    git(base, root, "update-index", "--add", "--cacheinfo", f"160000,{head},nested-fixture")
                elif violation == "too-large":
                    with (root / "oversize-fixture").open("wb") as file:
                        file.truncate(32 * 1024 * 1024 + 1)
                rejected.append(wid)
            refresh(original, snapshot)
            before = path_footprint(base)
            for role, flags in PROFILES.items():
                with (
                    self.subTest(role=role),
                    observe_fixture_open(snapshot) as db_opened,
                    server("rust", rust_env, [RUST, *flags], stderr=subprocess.DEVNULL) as (rs, _),
                ):
                    for tool in INSPECT, STATUS:
                        result = call(rs, tool, {"workspace_id": [SECRET]})
                        self.assertEqual(result, public_error(tool, "closed synthetic worktree opt-in is required"))
                    self.assertFalse(db_opened())
                    snapshot.read_bytes()
                    self.assertTrue(db_opened(), "positive control: deliberate snapshot read")
                with (
                    observe_fixture_open(outside_config) as config_opened,
                    observe_fixture_open(outside_blob) as blob_opened,
                    server("rust", allowed(rust_env), [RUST, *flags], stderr=subprocess.DEVNULL) as (rs, _),
                ):
                    for workspace in rejected:
                        self.assertEqual(call(rs, INSPECT, {"workspace_id": workspace}), error(INSPECT))
                        result = call(rs, STATUS, {"workspace_id": workspace})
                        self.assertTrue(result["isError"], "unsafe worktree was accepted")
                        self.assertFalse(SECRET in json.dumps(result), "secret in scope error")
                    self.assertFalse(config_opened() or blob_opened(), "read contents outside selected worktree")
                    outside_config.read_bytes()
                    outside_blob.read_bytes()
                    self.assertTrue(config_opened() and blob_opened(), "positive control: deliberate outside reads")
            self.assertEqual(path_footprint(base), before)

    def test_inspect_refuses_failed_status_instead_of_reporting_clean(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            root = fixture / "missing-tree"
            repo_at(base, root)
            write(root / "tracked.txt", b"nonempty tree\n")
            commit(base, root, "Nonempty tree")
            wid = register(py_env, "Missing tree", root)
            tree = subprocess.check_output(
                ["git", "-C", str(root), "rev-parse", "HEAD^{tree}"], text=True,
            ).strip()
            (root / ".git" / "objects" / tree[:2] / tree[2:]).unlink()
            # rev-parse and history still work, but status cannot inspect HEAD.
            probe = subprocess.run(
                ["git", "-C", str(root), "status", "--porcelain=v1", "-z"],
                capture_output=True, check=False,
            )
            self.assertNotEqual(probe.returncode, 0)
            self.assertEqual(probe.stdout, b"")
            refresh(original, snapshot)
            before = path_footprint(base)
            with paired(py_env, allowed(rust_env), ()) as (py, rs):
                self.assertTrue(call(py, INSPECT, {"workspace_id": wid})["isError"])
                self.assertEqual(call(rs, INSPECT, {"workspace_id": wid}), error(INSPECT))
            self.assertEqual(path_footprint(base), before)

    def test_status_encoding_matches_python(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            root = fixture / "encoding"
            repo_at(base, root)
            wid = register(py_env, "Encoding", root)
            with open(os.fsencode(root) + b"/invalid-\xff.txt", "wb") as file:
                file.write(b"inert")
            unborn = fixture / "unborn"
            repo_at(base, unborn, commit=False)
            empty = register(py_env, "Unborn", unborn)
            refresh(original, snapshot)
            with paired(py_env, allowed(rust_env), ()) as (py, rs):
                self.assertEqual(self.exact(py, rs, STATUS, wid),
                                 public_error(STATUS, "Git output is not valid UTF-8 text"))
                self.assertTrue(self.exact(py, rs, INSPECT, wid)["structuredContent"]["dirty"])
                self.assertEqual(self.exact(py, rs, INSPECT, empty), error(INSPECT))
                self.assertEqual(self.exact(py, rs, STATUS, empty),
                                 public_error(STATUS, "Git inspection failed; check the registered repository and its HEAD"))


if __name__ == "__main__":
    unittest.main()
