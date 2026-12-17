from __future__ import annotations

import base64
import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import delivery, developer, run_store
from mcp_lab.integration import prepare_integration
from mcp_lab.orchestrator import _directory
from mcp_lab.state import register_workspace


class IntegrationPreparationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.root / "state")})
        environment.start()
        self.addCleanup(environment.stop)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "base.txt").write_text("base\n")
        self.git("add", "base.txt")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.workspace_id = register_workspace("local", self.repo).id

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=self.repo, check=True, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ).stdout.strip()

    def add_run(self, run_id: str, filename: str, content: str, *, workspace_id: str | None = None):
        patch_bytes = (
            f"diff --git a/{filename} b/{filename}\n"
            f"new file mode 100644\n"
            f"--- /dev/null\n+++ b/{filename}\n"
            f"@@ -0,0 +1 @@\n+{content}\n"
        ).encode()
        # Construct the tree through Git so each stored receipt records an
        # independently reproducible, genuine candidate tree.
        work = self.root / f"work-{run_id}"
        subprocess.run(["git", "clone", "-q", str(self.repo), str(work)], check=True)
        target = work / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content + "\n")
        subprocess.run(["git", "-C", str(work), "add", filename], check=True)
        tree = subprocess.run(
            ["git", "-C", str(work), "write-tree"], check=True, text=True,
            stdout=subprocess.PIPE,
        ).stdout.strip()
        directory = _directory(run_id)
        attempt = directory / "attempt-1"
        attempt.parent.mkdir(mode=0o700)
        attempt.mkdir()
        (attempt / "candidate.patch").write_bytes(patch_bytes)
        run_store.save({
            "id": run_id,
            "workspace_id": workspace_id or self.workspace_id,
            "workspace_path": str(self.repo),
            "base_commit": self.base,
            "status": "verified",
            "attempts": [{"id": "attempt", "input": "patch", "verified_tree": tree}],
            "review": {"decision": "approved", "verified_tree": tree},
        })
        return tree

    def test_merges_compatible_approved_runs_without_persisting(self):
        ids = ["a" * 32, "b" * 32]
        self.add_run(ids[0], "one.txt", "one")
        self.add_run(ids[1], "two.txt", "two")
        result = prepare_integration(ids)
        self.assertEqual(result["run_ids"], ids)
        self.assertEqual(result["base_commit"], self.base)
        self.assertEqual(result["workspace_id"], self.workspace_id)
        self.assertFalse(result["verified"])
        self.assertIn("one.txt", result["patch"])
        self.assertIn("two.txt", result["patch"])
        self.assertEqual(len(result["tree"]), len(self.base))

    def commit_files(self, **files: str) -> str:
        for name, content in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content + "\n")
        self.git("add", "--all")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "move")
        return self.git("rev-parse", "HEAD")

    def test_preview_recovery_distinguishes_content_from_delivery(self):
        run_id = "5" * 32
        self.add_run(run_id, "a/new.txt", "expected")
        self.assertEqual(developer.publish_preview(run_id)["head_preflight"],
                         {"head_sha": self.base, "status": "current"})
        original = run_store.load(_directory(run_id))
        for files, expected in (
            ({"a/other.txt": "sibling"}, "unchanged_paths"),
            ({"a/new.txt": "different"}, "overlapping_changes"),
            ({"a/new.txt": "expected"}, "content_present"),
        ):
            with self.subTest(expected):
                head = self.commit_files(**files)
                (self.repo / "base.txt").write_text("staged\n")
                self.git("add", "base.txt")
                (self.repo / "base.txt").write_text("private\n")
                index = self.git("write-tree")
                preview = developer.publish_preview(run_id)
                self.assertEqual(preview["head_preflight"], {"head_sha": head, "status": expected})
                self.assertFalse(preview["publication_started"])
                self.assertEqual(preview["base_commit"], self.base)
                self.assertEqual(self.git("rev-parse", "HEAD"), head)
                self.assertEqual(self.git("write-tree"), index)
                self.assertEqual((self.repo / "base.txt").read_text(), "private\n")
                self.assertEqual(run_store.load(_directory(run_id)), original)

    def test_preview_recovery_checks_path_boundaries_and_modes(self):
        for number, name in enumerate(("data/new", "out", "mode", "data2"), 6):
            self.add_run(str(number) * 32, name, "expected")
        (self.repo / "mode").write_text("expected\n")
        (self.repo / "mode").chmod(0o755)
        head = self.commit_files(**{"data": "blocks parent", "out/child": "blocks file"})
        for number in (6, 7, 8, 9):
            status = "unchanged_paths" if number == 9 else "overlapping_changes"
            self.assertEqual(developer.publish_preview(str(number) * 32)["head_preflight"],
                             {"head_sha": head, "status": status})

    def test_preview_recovery_fails_closed_without_breaking_original_preview(self):
        run_id = "f" * 32
        tree = self.add_run(run_id, "new", "value")
        self.commit_files(unrelated="unrelated")
        with patch("mcp_lab.delivery._compare_rebase_paths", side_effect=ValueError("private")):
            result = developer.publish_preview(run_id)
            self.assertEqual(result["head_preflight"], {"status": "unknown"})
            self.assertEqual(result["verified_tree"], tree)
            self.assertNotIn("head_preflight", developer.publish_preview(run_id, page_offset=0))
        run = run_store.load(_directory(run_id))
        run["status"] = "cancelled"
        run_store.save(run)
        with self.assertRaisesRegex(ValueError, "verification"):
            developer.publish_preview(run_id)

    def test_preflight_refuses_non_ancestor_wrong_head_and_malformed_deltas(self):
        run_id = "e" * 32
        self.add_run(run_id, "new", "value")
        previous = self.commit_files(first="first")
        self.commit_files(second="second")
        work = self.root / f"work-{run_id}"
        for base, head in ((self.base, previous), ("HEAD", previous), (self.base, self.base)):
            with self.subTest(head=head), self.assertRaises(ValueError):
                delivery._compare_rebase_paths(self.repo, self.root, base, head, work)
        self.git("checkout", "--orphan", "other-root")
        self.commit_files(unrelated="orphan")
        self.assertEqual(developer.publish_preview(run_id)["head_preflight"], {"status": "unknown"})
        for width in (40, 64):
            change = f":100644 100755 {'a' * width} {'b' * width} M\0file\0"
            for bad in (change[:-1], change + change, change.replace(" M", " R100"), "junk\0x\0"):
                with self.subTest(width=width, bad=bad), self.assertRaises(ValueError):
                    delivery._raw_changes(bad, width)

    def test_rejects_stale_workspace_head_and_unapproved_receipt(self):
        run_id = "a" * 32
        self.add_run(run_id, "one.txt", "one")
        self.add_run("b" * 32, "two.txt", "two")
        (self.repo / "untracked").write_text("head changes only if committed\n")
        self.git("add", "untracked")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "new head")
        with self.assertRaises(ValueError):
            prepare_integration([run_id, "b" * 32])

        self.git("reset", "--hard", self.base)
        run = run_store.load(_directory(run_id))
        run["review"]["decision"] = "changes_requested"
        run_store.save(run)
        with self.assertRaises(ValueError):
            prepare_integration([run_id, "b" * 32])

    def test_conflicting_patches_are_rejected(self):
        ids = ["c" * 32, "d" * 32]
        for run_id, value in zip(ids, ("first", "second")):
            work = self.root / f"work-{run_id}"
            subprocess.run(["git", "clone", "-q", str(self.repo), str(work)], check=True)
            (work / "base.txt").write_text(value + "\n")
            subprocess.run(["git", "-C", str(work), "add", "base.txt"], check=True)
            patch_bytes = subprocess.run(
                ["git", "-C", str(work), "diff", "--cached"], check=True,
                stdout=subprocess.PIPE,
            ).stdout
            tree = subprocess.run(
                ["git", "-C", str(work), "write-tree"], check=True, text=True,
                stdout=subprocess.PIPE,
            ).stdout.strip()
            directory = _directory(run_id)
            attempt = directory / "attempt-1"
            attempt.parent.mkdir(mode=0o700)
            attempt.mkdir()
            (attempt / "candidate.patch").write_bytes(patch_bytes)
            run_store.save({
                "id": run_id, "workspace_id": self.workspace_id,
                "workspace_path": str(self.repo), "base_commit": self.base,
                "status": "verified",
                "attempts": [{"id": "attempt", "input": "patch", "verified_tree": tree}],
                "review": {"decision": "approved", "verified_tree": tree},
            })
        with self.assertRaises((ValueError, RuntimeError)):
            prepare_integration(ids)

    def test_chat_pages_reproduce_new_proposal_and_preserve_sources(self):
        ids = ["1" * 32, "2" * 32]
        self.add_run(ids[0], "large.txt", "a" * 70000)
        self.add_run(ids[1], "small.txt", "b")
        data = bytearray()
        digest = offset = None
        while True:
            page = developer.publish_preview(ids[0], combine_with=ids[1:], page_offset=offset,
                                             expected_payload_sha256=digest)
            self.assertFalse(page["verified"])
            self.assertEqual(page["run_ids"], ids)
            digest = page["payload_sha256"]
            data.extend(base64.b64decode(page["data"], validate=True))
            offset = page["next_offset"]
            if offset is None:
                break
        self.assertGreater(len(data), 65536)
        self.assertEqual(hashlib.sha256(data).hexdigest(), digest)
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.assertTrue(all(run_store.load(_directory(i))["status"] == "verified" for i in ids))

    def test_rejects_foreign_workspace_and_mismatched_review(self):
        ids = ["3" * 32, "4" * 32]
        self.add_run(ids[0], "a", "foo")
        self.add_run(ids[1], "b", "bar", workspace_id="other")
        with self.assertRaisesRegex(ValueError, "different workspaces"):
            prepare_integration(ids)
        run = run_store.load(_directory(ids[1]))
        run["workspace_id"] = self.workspace_id
        run["review"]["verified_tree"] = "0" * len(self.base)
        run_store.save(run)
        with self.assertRaisesRegex(ValueError, "approved"):
            prepare_integration(ids)

    def test_requires_distinct_selected_runs(self):
        with self.assertRaises(ValueError):
            prepare_integration(["a" * 32, "a" * 32])
