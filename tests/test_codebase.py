from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.codebase import CodebaseMemoryError, _cbm, _run, index_status, index_workspace, search_graph, trace_path
from mcp_lab.state import register_workspace

HEAD = "a" * 40
STATUS_SHA = hashlib.sha256(b"").hexdigest()
ARTIFACT_SHA = "1" * 64
BINARY_SHA = "2" * 64


class CodebaseReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        base = Path(self.temporary.name)
        self.product = base / "mcp-lab"
        self.workspace = base / "workspace"
        self.product.mkdir()
        source = self.workspace / "src" / "mcp_lab"
        source.mkdir(parents=True)
        (source / "components.py").write_text("def component_summaries(): pass\n", encoding="utf-8")
        self.state_dir = base / "registry-state"
        self.environment = patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(self.state_dir)}, clear=False
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.registered = register_workspace("workspace", self.workspace)
        self.workspace_id = self.registered.id
        self.binary = self.product / "fake-codebase-memory"
        self.binary.write_bytes(b"fixture")
        self.snapshot = {
            "head_sha": HEAD,
            "clean": True,
            "status_sha256": STATUS_SHA,
            "status_preview": "",
        }

    def tearDown(self):
        self.temporary.cleanup()

    def identity(self):
        return self.binary, "0.12.1", ARTIFACT_SHA, BINARY_SHA


    def git_snapshot_runner(self, status="", identity=None):
        identity = identity if identity is not None else f"{self.workspace}{os.linesep}{HEAD}"

        def run(argv, *_args):
            if "rev-parse" in argv:
                return identity
            if "status" in argv:
                return status
            raise AssertionError(f"unexpected Git operation: {argv}")

        return run
    def fake_call(self, binary, workspace, env, tool, arguments, timeout=90):
        if tool == "index_repository":
            return json.dumps({"project": arguments["name"], "status": "indexed"})
        if tool == "index_status":
            return f"{arguments['project']} {workspace} head_sha {HEAD}"
        if tool == "check_index_coverage":
            return f"{arguments['paths'][0]} metadata_match"
        raise AssertionError(f"unexpected Codebase Memory operation: {tool}")

    def index_once(self):
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", side_effect=[self.snapshot, self.snapshot]),
            patch("mcp_lab.codebase._run", return_value="codebase-memory-mcp 0.12.1"),
            patch("mcp_lab.codebase._cbm", side_effect=self.fake_call),
        ):
            return index_workspace(
                self.product,
                self.workspace_id,
                mode="fast",
                coverage_paths=("src/mcp_lab/components.py",),
            )

    def receipt_path(self, workspace=None):
        workspace = workspace or self.workspace
        project_id = "mcp-lab-" + hashlib.sha256(str(workspace.resolve()).encode()).hexdigest()[:16]
        return (
            self.product / ".state" / "codebase-memory" / "receipts"
            / f"{project_id}.json"
        )

    def test_fresh_scout_context_reuses_verified_runtime_and_receipt(self):
        from mcp_lab.codebase import fresh_scout_context

        self.index_once()
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()) as installed,
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch(
                "mcp_lab.codebase._cbm",
                return_value="src/mcp_lab/components.py metadata_match",
            ) as coverage,
        ):
            binary, workspace, env, project_id, receipt = fresh_scout_context(
                self.product,
                self.workspace_id,
                coverage_paths=("src/mcp_lab/components.py",),
            )

        installed.assert_called_once_with(self.product)
        coverage.assert_called_once()
        self.assertEqual(binary, self.binary)
        self.assertEqual(workspace, self.workspace.resolve())
        self.assertEqual(project_id, receipt["project_id"])
        self.assertEqual(receipt["git_head_sha"], HEAD)
        self.assertEqual(env["CBM_ALLOWED_ROOT"], str(self.workspace.resolve()))

    def test_search_graph_uses_scout_profile_and_attaches_revision(self):
        receipt = {
            "project_id": "mcp-lab-0123456789abcdef",
            "git_head_sha": HEAD,
            "indexed_at": "2026-12-05T00:00:00Z",
        }
        env = {"CBM_ALLOWED_ROOT": str(self.workspace.resolve())}
        with (
            patch(
                "mcp_lab.codebase.fresh_scout_context",
                return_value=(self.binary, self.workspace.resolve(), env, receipt["project_id"], receipt),
            ) as fresh,
            patch(
                "mcp_lab.codebase._cbm",
                return_value='{"matches":[{"symbol":"component_summaries"}]}',
            ) as cbm,
        ):
            result = search_graph(
                self.product,
                self.workspace_id,
                " component_summaries ",
                coverage_paths=("src/mcp_lab/components.py",),
                limit=3,
            )
        fresh.assert_called_once_with(
            self.product,
            self.workspace_id,
            coverage_paths=("src/mcp_lab/components.py",),
        )
        self.assertEqual(result["git_head_sha"], HEAD)
        self.assertEqual(result["indexed_at"], receipt["indexed_at"])
        self.assertEqual(result["verified_coverage_paths"], ["src/mcp_lab/components.py"])
        self.assertEqual(result["results"]["matches"][0]["symbol"], "component_summaries")
        self.assertEqual(cbm.call_args.args[3], "search_graph")
        self.assertEqual(cbm.call_args.kwargs["profile"], "scout")

    def test_trace_path_uses_bounded_scout_arguments(self):
        receipt = {
            "project_id": "mcp-lab-0123456789abcdef",
            "git_head_sha": HEAD,
            "indexed_at": "2026-12-05T00:00:00Z",
        }
        env = {"CBM_ALLOWED_ROOT": str(self.workspace.resolve())}
        with (
            patch(
                "mcp_lab.codebase.fresh_scout_context",
                return_value=(self.binary, self.workspace.resolve(), env, receipt["project_id"], receipt),
            ),
            patch(
                "mcp_lab.codebase._cbm",
                return_value='{"paths":[{"function":"component_summaries"}]}',
            ) as cbm,
        ):
            result = trace_path(
                self.product,
                self.workspace_id,
                "component_summaries",
                coverage_paths=("src/mcp_lab/components.py",),
                direction="both",
                depth=4,
                limit=12,
            )
        self.assertEqual(result["results"]["paths"][0]["function"], "component_summaries")
        self.assertEqual(
            cbm.call_args.args[4],
            {
                "project": receipt["project_id"],
                "function_name": "component_summaries",
                "direction": "both",
                "depth": 4,
                "limit": 12,
            },
        )
        self.assertEqual(cbm.call_args.kwargs["profile"], "scout")

    def test_stale_receipt_fails_before_scout_process(self):
        with (
            patch(
                "mcp_lab.codebase.fresh_scout_context",
                side_effect=CodebaseMemoryError("Codebase Memory evidence is stale: working_tree_dirty"),
            ),
            patch("mcp_lab.codebase._cbm") as cbm,
        ):
            with self.assertRaisesRegex(CodebaseMemoryError, "working_tree_dirty"):
                search_graph(
                    self.product,
                    self.workspace_id,
                    "component_summaries",
                    coverage_paths=("src/mcp_lab/components.py",),
                )
        cbm.assert_not_called()

    def test_scout_profile_is_fixed_and_rejects_maintenance_operations(self):
        with patch("mcp_lab.codebase._run", return_value='{"structuredContent":{"result":{"ok":true}}}') as run:
            result = _cbm(
                self.binary,
                self.workspace,
                {"PATH": "/usr/bin"},
                "search_graph",
                {"project": "mcp-lab-0123456789abcdef", "query": "x", "limit": 1},
                profile="scout",
            )
        self.assertEqual(json.loads(result), {"ok": True})
        self.assertIn("--tool-profile=scout", run.call_args.args[0])
        with self.assertRaisesRegex(CodebaseMemoryError, "unsupported"):
            _cbm(
                self.binary,
                self.workspace,
                {"PATH": "/usr/bin"},
                "index_repository",
                {},
                profile="scout",
            )

    def test_graph_arguments_are_bounded_before_freshness_or_process_checks(self):
        with patch("mcp_lab.codebase.fresh_scout_context") as fresh:
            with self.assertRaisesRegex(CodebaseMemoryError, "1–500"):
                search_graph(
                    self.product,
                    self.workspace_id,
                    "x" * 501,
                    coverage_paths=("src/mcp_lab/components.py",),
                )
            with self.assertRaisesRegex(CodebaseMemoryError, "limit"):
                search_graph(
                    self.product,
                    self.workspace_id,
                    "symbol",
                    coverage_paths=("src/mcp_lab/components.py",),
                    limit=0,
                )
            with self.assertRaisesRegex(CodebaseMemoryError, "direction"):
                trace_path(
                    self.product,
                    self.workspace_id,
                    "symbol",
                    coverage_paths=("src/mcp_lab/components.py",),
                    direction="sideways",
                )
            with self.assertRaisesRegex(CodebaseMemoryError, "depth"):
                trace_path(
                    self.product,
                    self.workspace_id,
                    "symbol",
                    coverage_paths=("src/mcp_lab/components.py",),
                    depth=6,
                )
        fresh.assert_not_called()

    def test_index_writes_private_receipt_outside_workspace(self):
        receipt = self.index_once()
        self.assertEqual(receipt["git_head_sha"], HEAD)
        self.assertEqual(receipt["codebase_memory_version"], "0.12.1")
        self.assertEqual(receipt["coverage"], {"src/mcp_lab/components.py": "metadata_match"})
        path = self.receipt_path()
        self.assertTrue(path.is_file())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.workspace / ".state").exists())

    def test_current_git_binary_and_coverage_are_fresh(self):
        self.index_once()
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._cbm", return_value="src/mcp_lab/components.py metadata_match") as cbm,
        ):
            result = index_status(
                self.product, self.workspace_id,
                coverage_paths=("src/mcp_lab/components.py",),
            )
        self.assertTrue(result["fresh"])
        self.assertEqual(result["status"], "fresh")
        cbm.assert_called_once()

    def test_changed_head_rejects_graph_evidence_without_query(self):
        self.index_once()
        changed = dict(self.snapshot, head_sha="b" * 40)
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=changed),
            patch("mcp_lab.codebase._cbm", side_effect=AssertionError("stale graph must not be queried")),
        ):
            result = index_status(
                self.product, self.workspace_id,
                coverage_paths=("src/mcp_lab/components.py",),
            )
        self.assertFalse(result["fresh"])
        self.assertIn("git_revision_mismatch", result["reasons"])

    def test_dirty_workspace_is_rejected_before_index(self):
        dirty = dict(self.snapshot, clean=False, status_preview=" M src/mcp_lab/components.py")
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=dirty),
            patch("mcp_lab.codebase._cbm", side_effect=AssertionError("dirty tree must not be indexed")),
        ):
            with self.assertRaisesRegex(CodebaseMemoryError, "dirty Git working tree"):
                index_workspace(self.product, self.workspace_id, coverage_paths=("src/mcp_lab/components.py",))
        self.assertFalse(self.receipt_path().exists())

    def test_git_change_during_index_prevents_receipt_publication(self):
        changed = dict(self.snapshot, head_sha="b" * 40)
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", side_effect=[self.snapshot, changed]),
            patch("mcp_lab.codebase._run", return_value="codebase-memory-mcp 0.12.1"),
            patch("mcp_lab.codebase._cbm", side_effect=self.fake_call),
        ):
            with self.assertRaisesRegex(CodebaseMemoryError, "Git changed during indexing"):
                index_workspace(self.product, self.workspace_id, coverage_paths=("src/mcp_lab/components.py",))
        self.assertFalse(self.receipt_path().exists())

    def test_failed_reindex_preserves_last_good_receipt(self):
        self.index_once()
        path = self.receipt_path()
        previous = path.read_bytes()
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._run", return_value="0.12.1"),
            patch("mcp_lab.codebase._cbm", side_effect=CodebaseMemoryError("upstream index failed")),
        ):
            with self.assertRaisesRegex(CodebaseMemoryError, "upstream index failed"):
                index_workspace(self.product, self.workspace_id, coverage_paths=("src/mcp_lab/components.py",))
        self.assertEqual(path.read_bytes(), previous)

    def test_failed_upstream_index_result_is_not_recorded(self):
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._run", return_value="0.12.1"),
            patch("mcp_lab.codebase._cbm", return_value='{"status":"failed"}'),
        ):
            with self.assertRaisesRegex(CodebaseMemoryError, "completed index"):
                index_workspace(self.product, self.workspace_id, coverage_paths=("src/mcp_lab/components.py",))
        self.assertFalse(self.receipt_path().exists())

    def test_missing_receipt_status_does_not_create_state(self):
        result = index_status(self.product, self.workspace_id)
        self.assertEqual(result, {
            "status": "missing", "fresh": False, "reasons": ["no_index_receipt"],
        })
        self.assertFalse((self.product / ".state").exists())

    def test_unrecorded_coverage_path_is_stale(self):
        self.index_once()
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._cbm", side_effect=AssertionError("unrecorded path must not query graph")),
        ):
            result = index_status(
                self.product, self.workspace_id,
                coverage_paths=("src/mcp_lab",),
            )
        self.assertFalse(result["fresh"])
        self.assertIn("coverage_not_recorded:src/mcp_lab", result["reasons"])

    def test_receipt_is_scoped_to_workspace(self):
        self.index_once()
        other = self.workspace.parent / "other-workspace"
        other.mkdir()
        other_workspace = register_workspace("other", other)
        result = index_status(self.product, other_workspace.id)
        self.assertEqual(result["status"], "missing")

    def test_unregistered_workspace_id_is_rejected(self):
        with patch("mcp_lab.codebase.get_workspace", return_value=None):
            with self.assertRaisesRegex(CodebaseMemoryError, "workspace is not registered"):
                index_status(self.product, "not-registered")

    def test_registered_workspace_replaced_by_symlink_is_rejected(self):
        original = self.workspace.with_name("workspace-original")
        self.workspace.rename(original)
        replacement = self.workspace.parent / "replacement"
        replacement.mkdir()
        self.workspace.symlink_to(replacement, target_is_directory=True)
        with self.assertRaisesRegex(CodebaseMemoryError, "path changed"):
            index_status(self.product, self.workspace_id)

    def test_run_enforces_bounded_stdout(self):
        command = [sys.executable, "-c", "import sys; sys.stdout.write('x' * 3000000)"]
        with self.assertRaisesRegex(CodebaseMemoryError, "stdout output limit"):
            _run(command, Path.cwd(), os.environ.copy(), 10, "output fixture")

    def test_unsafe_coverage_path_is_rejected(self):
        with patch("mcp_lab.codebase._installed_binary", return_value=self.identity()):
            with self.assertRaisesRegex(CodebaseMemoryError, "unsafe coverage path"):
                index_workspace(self.product, self.workspace_id, coverage_paths=("../../outside",))

    def test_receipt_reader_handles_short_reads(self):
        from mcp_lab.codebase import _read_receipt

        self.index_once()
        read = os.read

        def short_read(descriptor, size):
            return read(descriptor, min(size, 11))

        with patch("mcp_lab.codebase.os.read", side_effect=short_read):
            receipt = _read_receipt(self.receipt_path())

        self.assertEqual(receipt["git_head_sha"], HEAD)
        self.assertEqual(receipt["coverage"], {"src/mcp_lab/components.py": "metadata_match"})

    def test_receipt_permissions_are_owner_only(self):
        self.index_once()
        path = self.receipt_path()
        path.chmod(0o644)
        with self.assertRaisesRegex(CodebaseMemoryError, "exact owner-only mode 0600"):
            index_status(self.product, self.workspace_id)

    def test_symlinked_receipt_is_rejected(self):
        self.index_once()
        path = self.receipt_path()
        outside = self.product / "outside-receipt.json"
        outside.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        path.unlink()
        path.symlink_to(outside)
        with self.assertRaisesRegex(CodebaseMemoryError, "symlink or permission error"):
            index_status(self.product, self.workspace_id)

    def test_special_receipt_file_is_rejected_without_blocking(self):
        import os
        if not hasattr(os, "mkfifo"):
            self.skipTest("FIFO files are not supported on this platform")
        self.index_once()
        path = self.receipt_path()
        path.unlink()
        os.mkfifo(path)
        with self.assertRaisesRegex(CodebaseMemoryError, "not a regular file"):
            index_status(self.product, self.workspace_id)

    def test_unknown_receipt_fields_are_rejected(self):
        self.index_once()
        path = self.receipt_path()
        receipt = json.loads(path.read_text(encoding="utf-8"))
        receipt["unexpected"] = True
        path.write_text(json.dumps(receipt), encoding="utf-8")
        with self.assertRaisesRegex(CodebaseMemoryError, "fields do not match"):
            index_status(self.product, self.workspace_id)

    def test_receipt_timestamp_requires_timezone(self):
        self.index_once()
        path = self.receipt_path()
        receipt = json.loads(path.read_text(encoding="utf-8"))
        receipt["indexed_at"] = "2026-12-05T12:00:00"
        path.write_text(json.dumps(receipt), encoding="utf-8")
        with self.assertRaisesRegex(CodebaseMemoryError, "must include a timezone"):
            index_status(self.product, self.workspace_id)

    def test_state_directories_are_hardened_to_owner_only(self):
        state = self.product / ".state"
        state.mkdir(mode=0o755)
        state.chmod(0o755)
        self.index_once()
        self.assertEqual(state.stat().st_mode & 0o777, 0o700)

    def test_git_snapshot_disables_repository_fsmonitor(self):
        from mcp_lab.codebase import _git_snapshot
        with patch(
            "mcp_lab.codebase._run",
            side_effect=self.git_snapshot_runner(),
        ) as runner:
            _git_snapshot(self.workspace)
        self.assertEqual(runner.call_count, 2)
        self.assertTrue(
            all(call.args[0][:3] == ["git", "-c", "core.fsmonitor=false"] for call in runner.call_args_list)
        )

    def test_symlinked_product_state_is_rejected(self):
        with tempfile.TemporaryDirectory() as outside:
            (self.product / ".state").symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(CodebaseMemoryError, "symlinked MCP Lab state"):
                index_status(self.product, self.workspace_id)


    def test_git_snapshot_uses_two_processes_and_preserves_clean_digest(self):
        from mcp_lab.codebase import _git_snapshot

        with patch(
            "mcp_lab.codebase._run",
            side_effect=self.git_snapshot_runner(),
        ) as run:
            snapshot = _git_snapshot(self.workspace)

        self.assertEqual(run.call_count, 2)
        self.assertEqual(
            run.call_args_list[0].args[0],
            ["git", "-c", "core.fsmonitor=false", "rev-parse", "--show-toplevel", "HEAD"],
        )
        self.assertEqual(
            run.call_args_list[1].args[0],
            ["git", "-c", "core.fsmonitor=false", "status", "--porcelain=v1", "--untracked-files=normal"],
        )
        self.assertEqual(snapshot["head_sha"], HEAD)
        self.assertTrue(snapshot["clean"])
        self.assertEqual(snapshot["status_sha256"], STATUS_SHA)

    def test_git_snapshot_rejects_untracked_directory_without_enumerating_files(self):
        from mcp_lab.codebase import _git_snapshot

        with patch(
            "mcp_lab.codebase._run",
            side_effect=self.git_snapshot_runner("?? build/"),
        ) as run:
            snapshot = _git_snapshot(self.workspace)

        self.assertEqual(run.call_count, 2)
        self.assertFalse(snapshot["clean"])
        self.assertEqual(snapshot["status_preview"], "?? build/")

    def test_git_snapshot_rejects_malformed_combined_identity(self):
        from mcp_lab.codebase import _git_snapshot

        with patch("mcp_lab.codebase._run", return_value=str(self.workspace)):
            with self.assertRaisesRegex(CodebaseMemoryError, "invalid repository identity"):
                _git_snapshot(self.workspace)

if __name__ == "__main__":
    unittest.main()
