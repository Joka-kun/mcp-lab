"""Real Python/Rust MCP parity for one authorized, path-scoped developer read."""

import hashlib
import json
import os
import subprocess
import threading
import time
import unittest

from catalog_parity import PROFILES
from check import CORE, RUST, git, server
from check_project_catalog import call, repo_at
from check_project_git_branches import invoke_git, paired, refresh, register
from check_workspace_lifecycle import blank_fixture
from check_workspace_metadata import path_footprint
from check_workspace_rename import observe_fixture_open


TOOL = "dev_read_file"
DENIED = "this connection does not authorize the requested operation"
SECRET = "synthetic-allowed-only-as-test-data"
TRACKED = "docs/Café [guide].md"
MAX_FILE = 256 * 1024


def public_error(detail):
    return {"isError": True, "content": [{"text": f"Error executing tool {TOOL}: {detail}", "type": "text"}]}


def commit(base, repo, subject):
    git(base, repo, "add", "--all")
    git(base, repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgSign=false", "commit", "-qm", subject)
    return invoke_git(base, repo, "rev-parse", "HEAD").strip().decode()


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def read_args(workspace, path, revision="head"):
    return {"workspace_id": workspace, "path": path, "revision": revision}


class DeveloperReadFile(unittest.TestCase):
    def assert_read(self, result, workspace_id, path, source, oid, expected):
        self.assertFalse(result["isError"], result)
        self.assertEqual(result["structuredContent"], {
            "workspace_id": workspace_id, "path": path, "source": source, "head_sha": oid,
            "file_sha256": hashlib.sha256(expected).hexdigest(),
            "size_bytes": len(expected), "content": expected.decode(),
        })
        self.assertEqual(list(json.loads(result["content"][0]["text"])), [
            "workspace_id", "path", "source", "head_sha", "file_sha256", "size_bytes", "content",
        ])

    def exact(self, py, rs, **args):
        want = call(py, TOOL, args)
        got = call(rs, TOOL, args)
        self.assertEqual(got, want)  # includes the JSON text and structured data
        return got

    def test_selected_file_bytes_literal_paths_and_three_permissions(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            local = fixture / "selected"
            repo_at(base, local)
            head = "Снег 🌨\r\n".encode()
            dirty = "текущая версия\n".encode()
            write(local / TRACKED, head)
            write(local / "--all", b"literal, not a command argument")
            write(local / ".env.example", b"ALLOWED_EXAMPLE=1\n")
            write(local / ".gitignore", b"ignored.txt\n")
            write(local / "unrelated.txt", b"do not open the adjacent file")
            oid = commit(base, local, "Tracked fixtures")
            write(local / TRACKED, dirty)
            write(local / "untracked.txt", b"visible")
            write(local / "ignored.txt", SECRET.encode())
            write(local / ".gitattributes", b"docs/* filter=synthetic\n")
            helper = local / ".git/never-run"
            helper.write_text("#!/usr/bin/git --version\n")
            helper.chmod(0o700)
            git(base, local, "config", "filter.synthetic.clean", str(helper))
            git(base, local, "config", "filter.synthetic.required", "true")
            self.assertEqual(invoke_git(base, local, "remote").strip(), b"")
            workspace = register(py_env, "Café Straße", local)

            sha256 = fixture / "detached"
            repo_at(base, sha256, object_format="sha256")
            write(sha256 / "file.txt", b"sha256 object")
            oid256 = commit(base, sha256, "SHA-256 file")
            git(base, sha256, "checkout", "--detach", "-q", oid256)
            other = register(py_env, workspace, sha256)  # ID wins over another scope's name.
            refresh(original, snapshot)
            rust_env.pop("MCP_LAB_SPIKE_WRITABLE")  # no experimental write opt-in needed
            before = path_footprint(base)
            database_bytes = [p.read_bytes() for p in (original, snapshot)]
            for role, flags in PROFILES.items():
                with self.subTest(role=role), paired(py_env, rust_env, flags) as (py, rs):
                    self.assertEqual(py.list_tools()[TOOL], rs.list_tools()[TOOL])
                    if role != "full":
                        with (observe_fixture_open(snapshot) as db_opened,
                              observe_fixture_open(local / TRACKED) as source_opened):
                            result = self.exact(py, rs, **read_args(workspace, TRACKED, "worktree"))
                            self.assertEqual(result, public_error(DENIED))
                            self.assertEqual(call(rs, TOOL, {"path": [SECRET]}), public_error(DENIED))
                            self.assertFalse(db_opened() or source_opened())
                            snapshot.read_bytes()
                            (local / TRACKED).read_bytes()
                            self.assertTrue(db_opened() and source_opened())
                        continue
                    with observe_fixture_open(local / TRACKED) as source_opened:
                        got = self.exact(py, rs, workspace_id=workspace, path=TRACKED, ignored_extra=True)
                        self.assert_read(got, workspace, TRACKED, "head", oid, head)
                        self.assertFalse(source_opened(), "Git HEAD does not open the checkout file")
                    with (observe_fixture_open(local / TRACKED) as source_opened,
                          observe_fixture_open(local / "unrelated.txt") as unrelated,
                          observe_fixture_open(helper) as invoked):
                        got = self.exact(py, rs, **read_args(" Cafe\u0301 STRASSE ", TRACKED, "worktree"))
                        self.assert_read(got, workspace, TRACKED, "worktree", oid, dirty)
                        self.assertTrue(source_opened())
                        self.assertFalse(unrelated() or invoked())
                        helper.read_bytes()
                        (local / "unrelated.txt").read_bytes()
                        self.assertTrue(unrelated() and invoked())
                    for path, revision, content in (
                        ("--all", "head", b"literal, not a command argument"),
                        (".env.example", "worktree", b"ALLOWED_EXAMPLE=1\n"),
                        ("untracked.txt", "worktree", b"visible"),
                    ):
                        self.assert_read(self.exact(py, rs, **read_args(workspace, path, revision)),
                                         workspace, path, revision, oid, content)
                    self.assert_read(self.exact(py, rs, **read_args(other, "file.txt")),
                                     other, "file.txt", "head", oid256, b"sha256 object")
                    self.assertEqual(len(oid256), 64)
                    self.assertEqual(self.exact(py, rs, **read_args(workspace, "ignored.txt", "worktree")),
                                     public_error("file is not tracked or visible as a non-ignored untracked file"))
            self.assertEqual(path_footprint(base), before)
            self.assertEqual([p.read_bytes() for p in (original, snapshot)], database_bytes)

    def test_exact_refusals_encoding_bounds_and_links(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            local = fixture / "selected"
            repo_at(base, local)
            external = base / "outside.txt"
            external.write_text(SECRET)
            write(local / "normal.txt", b"tracked")
            write(local / "hard.txt", b"to be replaced after commit")
            write(local / "invalid.txt", b"\xff")
            write(local / "invalid-binary.txt", b"\xff\x00")
            write(local / "empty.txt", b"")
            write(local / "binary.txt", b"first\x00last")
            write(local / "exact.txt", b"x" * MAX_FILE)
            write(local / "oversize.txt", b"x" * (MAX_FILE + 1))
            write(local / "over-cap.txt", b"x" * (MAX_FILE + 2048))
            (local / "link.txt").symlink_to(external)
            oid = commit(base, local, "Potential path and byte objections")
            (local / "hard.txt").unlink()
            os.link(external, local / "hard.txt")
            os.mkfifo(local / "fifo")
            workspace = register(py_env, "Scope", local)
            refresh(original, snapshot)
            before = path_footprint(base)
            with paired(py_env, rust_env, PROFILES["full"]) as (py, rs):
                for mode in ("head", "worktree"):
                    good = self.exact(py, rs, **read_args(workspace, "exact.txt", mode))
                    self.assert_read(good, workspace, "exact.txt", mode, oid, b"x" * MAX_FILE)
                    empty = self.exact(py, rs, **read_args(workspace, "empty.txt", mode))
                    self.assert_read(empty, workspace, "empty.txt", mode, oid, b"")
                for path, revision, reason in (
                    ("missing", "head", "file does not exist in the current Git HEAD"),
                    ("./normal.txt", "head", "only committed regular text files can be read from HEAD"),
                    ("./normal.txt", "worktree", "file is not tracked or visible as a non-ignored untracked file"),
                    ("link.txt", "head", "only committed regular text files can be read from HEAD"),
                    ("link.txt", "worktree", "file is missing, a symlink or not readable"),
                    ("hard.txt", "worktree", "only regular single-link files can be read"),
                    ("invalid.txt", "head", "Git output is not valid UTF-8 text"),
                    ("invalid.txt", "worktree", "file is not UTF-8 text"),
                    ("invalid-binary.txt", "head", "Git output is not valid UTF-8 text"),
                    ("invalid-binary.txt", "worktree", "file is binary or exceeds the 256 KiB text limit"),
                    ("binary.txt", "head", "file is binary or exceeds the 256 KiB text limit"),
                    ("oversize.txt", "head", "file is binary or exceeds the 256 KiB text limit"),
                    ("oversize.txt", "worktree", "file exceeds the 256 KiB read limit"),
                    ("over-cap.txt", "head", "Git inspection exceeded its output limit"),
                ):
                    with self.subTest(path=path, revision=revision):
                        args = read_args(workspace, path, revision)
                        reference = call(py, TOOL, args)
                        # Python may open a hardlinked inode before checking
                        # st_nlink. Rust classifies via O_PATH, before data open.
                        with observe_fixture_open(external) as opened:
                            result = call(rs, TOOL, args)
                            self.assertFalse(opened())
                            external.read_bytes()
                            self.assertTrue(opened())
                        self.assertEqual(result, reference)
                        self.assertEqual(result, public_error(reason))
                        self.assertNotIn(SECRET, json.dumps(result))
                self.assertTrue(self.exact(py, rs, **read_args(workspace, "fifo", "worktree"))["isError"])
                for path, reason in (
                    ("", "path must be a non-empty relative path of at most 1024 characters"),
                    ("я" * 1025, "path must be a non-empty relative path of at most 1024 characters"),
                    (str(external), "path must stay inside the selected workspace"),
                    ("sub/../normal.txt", "path must stay inside the selected workspace"),
                    (".", "path must stay inside the selected workspace"),
                    ("bad\\name", "path contains unsupported characters"),
                    ("bad\0name", "path contains unsupported characters"),
                    (".GIT/config", "workspace metadata, control and credential directories are not readable"),
                    (".Beads.Migrated-abc/task", "workspace metadata, control and credential directories are not readable"),
                    ("ſecrets/goal.txt", "workspace metadata, control and credential directories are not readable"),
                    ("sub/.ENV.local", "credential and environment files are not readable"),
                    (".NETRC", "credential and environment files are not readable"),
                    ("sub/identity.PEM", "credential and key files are not readable"),
                ):
                    with self.subTest(path=path[:40]), observe_fixture_open(snapshot) as opened:
                        result = self.exact(py, rs, **read_args(workspace, path, "worktree"))
                        self.assertEqual(result, public_error(reason))
                        self.assertFalse(opened())
                for argument, value, reason in (
                    ("path", [SECRET], "Input should be a valid string"),
                    ("revision", SECRET, "Input should be 'head' or 'worktree'"),
                ):
                    args = read_args(workspace, "normal.txt") | {argument: value}
                    expected, candidate = [call(s, TOOL, args) for s in (py, rs)]
                    for result in (expected, candidate):
                        self.assertTrue(result["isError"])
                        self.assertIn(reason, result["content"][0]["text"])
                    self.assertNotIn(SECRET, json.dumps(candidate))
            self.assertEqual(path_footprint(base), before)

    def test_scope_and_redirected_visibility_metadata_fail_without_outside_reads(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            outside = base / "outside"
            repo_at(base, outside)
            write(outside / "file.txt", SECRET.encode())
            marker = outside / "ignore"
            marker.write_text("file.txt\n")
            outside_id = register(py_env, "Outside", outside)
            repos = {}
            for name in ("config-excludes", "link-exclude", "link-index", "hard-ignore", "split-index"):
                repo = fixture / name
                repo_at(base, repo)
                write(repo / "file.txt", b"ordinary local content")
                oid = commit(base, repo, "Blob")
                if name == "config-excludes":
                    git(base, repo, "config", "core.excludesFile", str(marker))
                elif name == "link-exclude":
                    excludes = repo / ".git/info/exclude"
                    excludes.unlink()
                    excludes.symlink_to(marker)
                elif name == "link-index":
                    index = repo / ".git/index"
                    index.unlink()
                    index.symlink_to(marker)
                elif name == "hard-ignore":
                    os.link(marker, repo / ".gitignore")
                else:
                    git(base, repo, "update-index", "--split-index")
                    self.assertTrue(list((repo / ".git").glob("sharedindex.*")))
                repos[name] = (register(py_env, name, repo), oid)
            refresh(original, snapshot)
            before = path_footprint(base)
            with server("rust", rust_env, [RUST], stderr=subprocess.DEVNULL) as (rs, _):
                with (observe_fixture_open(marker) as metadata_read,
                      observe_fixture_open(outside / "file.txt") as outside_read):
                    self.assertEqual(call(rs, TOOL, read_args(outside_id, "file.txt", "worktree")),
                                     public_error("unknown or unavailable registered workspace"))
                    for name, (wid, oid) in repos.items():
                        # Committed blobs don't need or consult the worktree's visibility inputs.
                        self.assert_read(call(rs, TOOL, read_args(wid, "file.txt")),
                                         wid, "file.txt", "head", oid, b"ordinary local content")
                        fail = call(rs, TOOL, read_args(wid, "file.txt", "worktree"))
                        self.assertTrue(fail["isError"], name)
                        self.assertNotIn(SECRET, json.dumps(fail))
                    self.assertFalse(metadata_read() or outside_read())
                    marker.read_bytes()
                    (outside / "file.txt").read_bytes()
                    self.assertTrue(metadata_read() and outside_read())
            self.assertEqual(path_footprint(base), before)

    def test_head_advancing_during_worktree_read_is_not_reported(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            local = fixture / "move-head"
            repo_at(base, local)
            path = local / "file.txt"
            write(path, b"old")
            first = commit(base, local, "Initial")
            write(path, b"new")
            second = commit(base, local, "Advance")
            workspace = register(py_env, "HEAD race", local)
            head = local / ".git/HEAD"
            change = local / ".git/fixture-next-head"
            refresh(original, snapshot)

            def race(observed, moved):
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    if observed():
                        os.replace(change, head)
                        moved.set()
                        return
                    time.sleep(0.0002)

            for kind, env, command in (("core", py_env, CORE), ("rust", rust_env, [RUST])):
                with self.subTest(kind=kind), server(kind, env, command, stderr=subprocess.DEVNULL) as (sess, _):
                    head.write_text(first + "\n")
                    change.write_text(second + "\n")
                    moved = threading.Event()
                    with observe_fixture_open(path) as seen:
                        worker = threading.Thread(target=race, args=(seen, moved), daemon=True)
                        worker.start()
                        reply = call(sess, TOOL, read_args(workspace, "file.txt", "worktree"))
                        worker.join(timeout=4)
                    self.assertTrue(moved.is_set(), "positive control: actual file open moved Git HEAD")
                    self.assertEqual(reply, public_error("Git HEAD changed while the file was being read"))
                    self.assert_read(call(sess, TOOL, read_args(workspace, "file.txt", "worktree")),
                                     workspace, "file.txt", "worktree", second, b"new")


if __name__ == "__main__":
    unittest.main()
