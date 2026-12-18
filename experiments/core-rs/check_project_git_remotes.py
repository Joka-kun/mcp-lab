"""MCP stdio remote display against the redacted Python contract (PR #302)."""

import json
import os
import subprocess
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path

from catalog_parity import PROFILES, ROOT
from check import RUST, server
from check_project_catalog import call, error, repo_at
from check_project_git_branches import invoke_git, refresh, register
from check_workspace_lifecycle import blank_fixture
from check_workspace_metadata import path_footprint
from check_workspace_rename import observe_fixture_open

TOOL = "project_git_remotes"
REDACTED = "[redacted remote URL]"
SECRET = "dummy-sentinel-must-not-reach-display"
PY_ROOT = Path(os.environ.get("MCP_LAB_REMOTES_PYTHON_ROOT", ROOT)).resolve()


@contextmanager
def paired(python_env, rust_env, flags):
    command = [sys.executable, "-m", "mcp_lab.cli", "--root", PY_ROOT, "server", "run", *flags]
    with (
        server("core", python_env | {"PYTHONPATH": str(PY_ROOT / "src")}, command,
               stderr=subprocess.DEVNULL) as (py, _),
        server("rust", rust_env, [RUST, *flags], stderr=subprocess.DEVNULL) as (rs, _),
    ):
        yield py, rs


def set_config(base, repo, key, value):
    invoke_git(base, repo, "config", "--add", key, value)


class RemoteParity(unittest.TestCase):
    def assert_no_secret(self, result):
        self.assertFalse(SECRET in json.dumps(result), "synthetic credentials reached MCP")

    def exact(self, py, rs, **args):
        left, right = call(py, TOOL, args), call(rs, TOOL, args)
        for result in left, right:
            self.assert_no_secret(result)
        self.assertEqual(right, left)
        return right

    def read(self, py, rs, **args):
        result = self.exact(py, rs, **args)
        self.assertFalse(result["isError"], result)
        return result["structuredContent"]["remotes"]

    def test_exact_remote_display_all_profiles(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            root = fixture / "selected"
            repo_at(base, root)
            workspace = register(py_env, "Café Straße", root)
            empty = fixture / "unborn"
            repo_at(base, empty, object_format="sha256", commit=False)
            empty_id = register(py_env, "No remotes", empty)
            rewrite = f"fixture:repo.git?arbitrary={SECRET}#ignored"
            set_config(base, root, f"url.https://{SECRET}@rewritten.invalid/short/.insteadOf", "fixture:")
            set_config(base, root, f"url.https://user:{SECRET}@rewritten.invalid/long/.insteadOf", "fixture:repo")
            set_config(base, root, f"url.ssh://{SECRET}@push-rewrite.invalid/team/.pushInsteadOf", "fixture:")
            cases = (
                ("local", "../ordinary workspace/repo.git", "../ordinary workspace/repo.git", None, None),
                ("plain", "https://public.invalid/owner/repo.git", "https://public.invalid/owner/repo.git", None, None),
                ("uri", f"Git+SSH://user:{SECRET}@[2001:db8::1]:0022/repo@v1.git?b={SECRET}#{SECRET}",
                 "git+ssh://[2001:db8::1]:0022/repo@v1.git", None, None),
                ("scp", f"{SECRET}@ssh.invalid:owner/repo.git?x={SECRET}", "ssh.invalid:owner/repo.git",
                 f"ssh://{SECRET}@push.invalid:2201/owner/repo.git", "ssh://push.invalid:2201/owner/repo.git"),
                ("rewrite", rewrite, "https://rewritten.invalid/long/.git", None,
                 "ssh://push-rewrite.invalid/team/repo.git"),
                ("explicit-push", rewrite, "https://rewritten.invalid/long/.git",
                 f"ssh://{SECRET}@visible.invalid/explicit.git?x={SECRET}", "ssh://visible.invalid/explicit.git"),
                ("file", f"file:///tmp/checkout%20folder/repo.git?auth={SECRET}",
                 "file:///tmp/checkout%20folder/repo.git", None, None),
                ("bad-file", f"file://public.invalid:22/repo.git?auth={SECRET}", REDACTED, None, None),
                ("malformed", f"https://public.invalid/repo.git\n{SECRET}", REDACTED, None, None),
                ("tab", f"https://public.invalid/repo.git\t{SECRET}", REDACTED, None, None),
                ("helper", f"helper::{SECRET}", REDACTED, None, None),
                ("multiauth", f"https://{SECRET}@@host.invalid", REDACTED, None, None),
                ("oversize", f"https://{SECRET}@public.invalid/" + "p" * 16_384, REDACTED, None, None),
                ("dépôt-雪", f"https://{SECRET}@public.invalid/Le-dépôt/雪.git#ignored",
                 "https://public.invalid/Le-dépôt/雪.git", None, None),
                ("unicode-control", f"https://public.invalid/repo\u200d.git/{SECRET}", REDACTED, None, None),
                ("unicode-space", f"./local\u00a0repo/{SECRET}", REDACTED, None, None),
                ("unicode-authority", f"https://℀{SECRET}@public.invalid/repo.git", REDACTED, None, None),
                ("invalid-ip", f"ssh://{SECRET}@[invalid]:22", REDACTED, None, None),
                ("invalid-port", f"ssh://{SECRET}@public.invalid:65536/repo", REDACTED, None, None),
                ("duplicate", f"https://{SECRET}@primary.invalid/first.git",
                 "https://primary.invalid/first.git", None, None),
            )
            expected = []
            for name, fetch, display, push, push_display in sorted(cases):
                set_config(base, root, f"remote.{name}.url", fetch)
                if push:
                    set_config(base, root, f"remote.{name}.pushurl", push)
                expected.append({"name": name, "fetch_url": display, "push_url": push_display or display})
            set_config(base, root, "remote.duplicate.url", f"https://{SECRET}@second.invalid/ignored.git")
            set_config(base, root, "remote.Invalid\u0345.url", f"https://{SECRET}@public.invalid/not-selected.git")
            refresh(original, snapshot)
            config = (root / ".git/config").read_bytes()
            bytes_before, paths_before = snapshot.read_bytes(), path_footprint(base)
            for role, flags in PROFILES.items():
                with self.subTest(role=role), paired(py_env, rust_env, flags) as (py, rs):
                    self.assertEqual(py.list_tools()[TOOL], rs.list_tools()[TOOL])
                    self.assertEqual(self.read(py, rs, workspace_id=workspace, ignored_extra=True), expected)
                    self.assertEqual(self.read(py, rs, workspace_id="  Cafe\u0301 STRASSE  "), expected)
                    self.assertEqual(self.read(py, rs, workspace_id=empty_id), [])
                    self.assertEqual(self.exact(py, rs, workspace_id="Unregistered"), error(TOOL))
            self.assertTrue((root / ".git/config").read_bytes() == config, "Git config changed")
            self.assertEqual(snapshot.read_bytes(), bytes_before)
            self.assertEqual(path_footprint(base), paths_before)

    def test_boundary_and_record_cap_all_profiles(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            repo = fixture / "cap"
            repo_at(base, repo)
            wid = register(py_env, "Many rewrites", repo)
            for i in range(70):
                set_config(base, repo, f"remote.one{i:02}.url", f"fixture:path{i:02}.git?x={SECRET}")
            set_config(base, repo, f"url.https://{SECRET}@public.invalid/.insteadOf", "fixture:")
            ignored = repo / "worktree-only.txt"
            ignored.write_text(SECRET)

            external = base / "outside"
            repo_at(base, external)
            outside_id = register(py_env, "Other directory", external)
            outside_config = external / ".git/config"
            symlinked = fixture / "via-link"
            repo_at(base, symlinked)
            symlink_id = register(py_env, "Link config", symlinked)
            (symlinked / ".git/config").unlink()
            (symlinked / ".git/config").symlink_to(outside_config)
            included = fixture / "via-include"
            repo_at(base, included)
            include_id = register(py_env, "Include config", included)
            set_config(base, included, "include.path", str(outside_config))
            refresh(original, snapshot)
            before = path_footprint(base)

            for role, flags in PROFILES.items():
                with self.subTest(role=role), paired(py_env, rust_env, flags) as (py, rs):
                    with observe_fixture_open(ignored) as opened:
                        rows = self.read(py, rs, workspace_id=wid)
                        self.assertEqual(len(rows), 64)
                        for i, row in enumerate(rows):
                            display = f"https://public.invalid/path{i:02}.git" if i < 8 else REDACTED
                            self.assertEqual(row, {"name": f"one{i:02}", "fetch_url": display, "push_url": display})
                        self.assertFalse(opened(), "opened a worktree file")
                    with observe_fixture_open(outside_config) as opened:
                        for wid_refused in outside_id, symlink_id, include_id:
                            self.assertEqual(call(rs, TOOL, {"workspace_id": wid_refused}), error(TOOL))
                        self.assertFalse(opened(), "opened config outside the descriptor mount")
                        outside_config.read_bytes()
                        self.assertTrue(opened(), "positive control: deliberate outside fixture read")
            self.assertEqual(path_footprint(base), before)


if __name__ == "__main__":
    unittest.main()
