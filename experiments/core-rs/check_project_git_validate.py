"""Exact MCP stdio Git validation on closed, disposable Git/SQLite fixtures."""

import json
import subprocess
import unittest

from catalog_parity import PROFILES
from check import RUST, git, server
from check_project_catalog import call, error, repo_at
from check_project_git_branches import invoke_git, paired, register, refresh
from check_workspace_lifecycle import blank_fixture
from check_workspace_metadata import path_footprint
from check_workspace_rename import observe_fixture_open


TOOL = "project_git_validate"
MARKER = "only-synthetic-do-not-read"


class GitValidateParity(unittest.TestCase):
    def exact(self, py, rs, **args):
        baseline, candidate = call(py, TOOL, args), call(rs, TOOL, args)
        self.assertEqual(candidate, baseline)  # includes exact content text
        self.assertNotIn(MARKER, json.dumps(candidate))
        return candidate

    def read(self, py, rs, **args):
        result = self.exact(py, rs, **args)
        self.assertFalse(result["isError"], result)
        data = result["structuredContent"]
        self.assertEqual(json.loads(result["content"][0]["text"]), data)
        self.assertEqual(list(data), [
            "workspace_id", "head_sha", "ref_count", "integrity", "integrity_detail", "rollback_available",
        ])
        return data

    def test_exact_integrity_and_reflog_all_profiles(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            normal = fixture / "selected"
            old = repo_at(base, normal)
            git(base, normal, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-q", "--allow-empty", "-m", "second synthetic commit")
            head = invoke_git(base, normal, "rev-parse", "HEAD").strip().decode()
            git(base, normal, "tag", "release-fixture", old)
            git(base, normal, "remote", "add", "synthetic",
                f"https://{MARKER}@example.invalid/not-contacted.git")
            git(base, normal, "update-ref", "refs/remotes/synthetic/main", old)
            wid = register(py_env, "Café Straße", normal)
            content = normal / "untracked"
            content.write_text(MARKER)

            detached = fixture / "detached"
            oid256 = repo_at(base, detached, object_format="sha256")
            git(base, detached, "checkout", "-q", "--detach", oid256)
            detached_id = register(py_env, "Detached SHA-256", detached)
            self.assertEqual(invoke_git(base, detached, "rev-parse", "HEAD@{1}").strip().decode(), oid256)

            corrupt = fixture / "bad-ref"
            broken_head = repo_at(base, corrupt)
            broken_id = register(py_env, "Broken ref", corrupt)
            # HEAD resolves. Broken synthetic refs exercise the Unicode
            # diagnostic cap without touching any object files.
            bad = "a" * 40
            for i in range(12):
                (corrupt / f".git/refs/heads/broken-{i}-{'雪' * 40}").write_text(f"{bad}\n")
            unborn = fixture / "unborn"
            repo_at(base, unborn, commit=False)
            empty_id = register(py_env, wid, unborn)  # canonical ID wins over another workspace's name
            refresh(original, snapshot)
            before = path_footprint(base)
            snapshot_bytes = snapshot.read_bytes()

            for role, flags in PROFILES.items():
                with self.subTest(role=role), paired(py_env, rust_env, flags) as (py, rs):
                    self.assertEqual(py.list_tools()[TOOL], rs.list_tools()[TOOL])
                    with observe_fixture_open(content) as opened:
                        self.assertEqual(self.read(py, rs, workspace_id=wid, ignored_extra=MARKER), {
                            "workspace_id": wid, "head_sha": head, "ref_count": 3,
                            "integrity": "ok", "integrity_detail": None, "rollback_available": True,
                        })
                        self.assertEqual(self.read(py, rs, workspace_id="  Cafe\u0301 STRASSE  ")["workspace_id"], wid)
                        self.assertFalse(opened(), "validation opened the worktree")
                        content.read_bytes()
                        self.assertTrue(opened(), "positive control: deliberate worktree read")
                    self.assertEqual(self.read(py, rs, workspace_id=detached_id), {
                        "workspace_id": detached_id, "head_sha": oid256, "ref_count": 1,
                        "integrity": "ok", "integrity_detail": None, "rollback_available": False,
                    })
                    failed = self.read(py, rs, workspace_id=broken_id)
                    self.assertEqual(failed["head_sha"], broken_head)
                    self.assertEqual(failed["integrity"], "failed")
                    self.assertIn(bad, failed["integrity_detail"])
                    self.assertIn("雪", failed["integrity_detail"])
                    self.assertEqual(len(failed["integrity_detail"]), 1000)
                    self.assertFalse(failed["rollback_available"])
                    for missing in (empty_id, "Unregistered"):
                        self.assertEqual(self.exact(py, rs, workspace_id=missing), error(TOOL))
            self.assertEqual(path_footprint(base), before)
            self.assertEqual(snapshot.read_bytes(), snapshot_bytes)

    def test_outside_and_alternate_object_store_are_not_opened(self):
        with blank_fixture() as (base, fixture, original, _, snapshot, py_env, rust_env):
            outside = base / "outside"
            oid = repo_at(base, outside)
            outside_id = register(py_env, "Outside", outside)
            outsider_object = outside / ".git/objects" / oid[:2] / oid[2:]
            within = fixture / "alternate"
            repo_at(base, within)
            inside_id = register(py_env, "Alternate", within)
            (within / ".git/objects/info/alternates").write_text(f"{outsider_object.parents[1]}\n")
            refresh(original, snapshot)
            before = path_footprint(base)
            for role, flags in PROFILES.items():
                with self.subTest(role=role), server("rust", rust_env, [RUST, *flags], stderr=subprocess.DEVNULL) as (rs, _):
                    with observe_fixture_open(outsider_object) as opened:
                        for rejected in (outside_id, inside_id):
                            self.assertEqual(call(rs, TOOL, {"workspace_id": rejected}), error(TOOL))
                        self.assertFalse(opened())
                        outsider_object.read_bytes()
                        self.assertTrue(opened())
            self.assertEqual(path_footprint(base), before)


if __name__ == "__main__":
    unittest.main()
