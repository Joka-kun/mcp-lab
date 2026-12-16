from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.artifacts import ComponentInstallEvidence
from mcp_lab.codebase import CodebaseMemoryError, _cbm, _coverage_path, _env, _flock_unheld, _reap_stale_runtime, _root, _run, index_status, index_workspace, query_graph
from mcp_lab.state import WorkspaceResolutionError, register_workspace, resolve_workspace

HEAD = "a" * 40
STATUS_SHA = hashlib.sha256(b"").hexdigest()
ARTIFACT_SHA = "1" * 64
BINARY_SHA = "2" * 64


class CodebaseReceiptTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.product = base / "mcp-lab"
        self._track_scout_fallback(self.product)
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

    def _track_scout_fallback(self, product: Path) -> Path:
        # Scout puts long-path runtimes outside the temporary product root.
        identity = hashlib.sha256(os.fsencode(str(product))).hexdigest()[:16]
        runtime = Path("/tmp") / f"mcp-lab-cbm-{os.getuid()}-{identity}"
        self.assertFalse(os.path.lexists(runtime), "Scout test fallback must be new")

        def cleanup():
            if os.path.lexists(runtime):
                shutil.rmtree(runtime)

        self.addCleanup(cleanup)
        return runtime

    def identity(self):
        return self.binary, "0.12.1", ARTIFACT_SHA, BINARY_SHA

    def test_long_product_path_uses_private_short_runtime_without_relocating_cache(self):
        product = self.product / ("nested-" * 12)
        product.mkdir()
        runtime = self._track_scout_fallback(product)
        env = _env(product, self.workspace)
        self.assertEqual(env["CBM_RUNTIME_DIR"], str(runtime))
        self.assertEqual(runtime.parent, Path("/tmp"))
        self.assertLess(len(os.fsencode(runtime)), 48)
        self.assertEqual(runtime.stat().st_mode & 0o777, 0o700)
        self.assertEqual(env["TMPDIR"], str(runtime))
        self.assertEqual(env["CBM_CACHE_DIR"], str(product / ".state" / "codebase-memory" / "cache"))
        self.assertEqual(_env(product, self.workspace)["CBM_RUNTIME_DIR"], str(runtime))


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
            paths = arguments["paths"]
            return json.dumps({
                "metadata": {"generation_matches": True, "hash_records_complete": True},
                "path_total": len(paths),
                "path_returned": len(paths),
                "path_has_more": False,
                "paths": [
                    {
                        "requested_path": path,
                        "path": path,
                        "status": "no_recorded_issue",
                        "freshness": "metadata_match",
                    }
                    for path in paths
                ],
            })
        if tool == "search_graph":
            return json.dumps({
                "cols": ["qn", "label", "file", "lines", "rank"],
                "rows": [
                    ["mcp_lab.components.component_summaries", "component_summaries", "src/mcp_lab/components.py", "1-4", 1],
                    ["mcp_lab.server.other", "other", "src/mcp_lab/server.py", "5-9", 2],
                ],
                "total": 2,
                "returned": 2,
                "count": 2,
                "has_more": False,
                "truncated": False,
            })
        if tool == "trace_path":
            return json.dumps({"function": "component_summaries", "callers": {"groups": []}})
        raise AssertionError(f"unexpected Codebase Memory operation: {tool}")

    def fake_scout_query(self, binary, workspace, env, project_id, coverage_paths, operation, arguments):
        return self.fake_call(binary, workspace, env, operation, arguments)

    def run_scoped_scout_fixture(self, coverage_payload, graph_payload):
        from contextlib import asynccontextmanager
        from unittest.mock import patch
        from mcp_lab.codebase import _scout_query

        events = []
        parameters = []
        self._scout_fixture_events = events
        self._scout_fixture_parameters = parameters

        class FakeSession:
            async def __aenter__(self):
                events.append("session_enter")
                return self

            async def __aexit__(self, *_exc):
                events.append("session_exit")

            async def initialize(self):
                events.append("initialize")

            async def call_tool(self, name, arguments):
                events.append((name, arguments))
                payload = coverage_payload if name == "check_index_coverage" else graph_payload
                if payload == "__wait_for_timeout__":
                    import anyio
                    await anyio.sleep(10)
                if isinstance(payload, BaseException):
                    raise payload
                return payload

        @asynccontextmanager
        async def fake_stdio(params):
            parameters.append(params)
            events.append("stdio_enter")
            try:
                yield object(), object()
            finally:
                events.append("stdio_exit")

        with (
            patch("mcp_lab.codebase.stdio_client", side_effect=fake_stdio),
            patch("mcp_lab.codebase.ClientSession", side_effect=lambda *_streams: FakeSession()),
        ):
            result = _scout_query(
                self.binary,
                self.workspace,
                {"PATH": "/usr/bin", "CBM_ALLOWED_ROOT": str(self.workspace)},
                "mcp-lab-test",
                ("src/mcp_lab/components.py",),
                "search_graph",
                {"project": "mcp-lab-test", "query": "component_summaries", "format": "json"},
            )
        return result, events, parameters

    def coverage_tool_result(self, *, stale=False):
        result = {
            "metadata": {"generation_matches": True, "hash_records_complete": True},
            "path_total": 1,
            "path_returned": 1,
            "path_has_more": False,
            "paths": [{
                "requested_path": "src/mcp_lab/components.py",
                "path": "src/mcp_lab/components.py",
                "status": "no_recorded_issue",
                "freshness": "stale" if stale else "metadata_match",
            }],
        }
        return type("ToolResult", (), {
            "is_error": False,
            "structured_content": None,
            "content": [type("Text", (), {"type": "text", "text": json.dumps(result)})()],
        })()

    def test_scoped_scout_session_reuses_transport_and_closes_on_success_and_failure(self):
        structured_graph = type("ToolResult", (), {
            "is_error": False,
            "structured_content": {"rows": [], "has_more": False},
            "content": [],
        })()
        result, events, params = self.run_scoped_scout_fixture(
            self.coverage_tool_result(), structured_graph
        )
        self.assertEqual(json.loads(result), {"rows": [], "has_more": False})
        self.assertEqual([event[0] for event in events if isinstance(event, tuple)],
                         ["check_index_coverage", "search_graph"])
        self.assertEqual(events[-2:], ["session_exit", "stdio_exit"])
        self.assertEqual(params[0].args, ["--tool-profile=scout"])
        self.assertEqual(params[0].cwd, str(self.workspace))
        self.assertEqual(params[0].env["CBM_ALLOWED_ROOT"], str(self.workspace))

        with self.assertRaisesRegex(CodebaseMemoryError, "not fresh"):
            self.run_scoped_scout_fixture(
                self.coverage_tool_result(stale=True), structured_graph
            )
        events = self._scout_fixture_events
        self.assertEqual(events[-2:], ["session_exit", "stdio_exit"])
        self.assertEqual([event[0] for event in events if isinstance(event, tuple)],
                         ["check_index_coverage"])

    def test_scoped_scout_session_bounds_text_output_and_cleans_up_on_timeout(self):
        text_graph = type("ToolResult", (), {
            "is_error": False,
            "structured_content": None,
            "content": [type("Text", (), {
                "type": "text",
                "text": '{"rows":[],"has_more":false}',
            })()],
        })()
        result, events, _params = self.run_scoped_scout_fixture(
            self.coverage_tool_result(), text_graph
        )
        self.assertEqual(json.loads(result)["rows"], [])
        self.assertEqual(events[-2:], ["session_exit", "stdio_exit"])

        oversized = type("ToolResult", (), {
            "is_error": False,
            "structured_content": {"payload": "x" * (2 * 1024 * 1024 + 1)},
            "content": [],
        })()
        with self.assertRaisesRegex(CodebaseMemoryError, "output limit"):
            self.run_scoped_scout_fixture(self.coverage_tool_result(), oversized)
        events = self._scout_fixture_events
        self.assertEqual(events[-2:], ["session_exit", "stdio_exit"])

        with self.assertRaisesRegex(CodebaseMemoryError, "timed out"):
            self.run_scoped_scout_fixture(
                self.coverage_tool_result(), TimeoutError("fixture timeout")
            )
        events = self._scout_fixture_events
        self.assertEqual(events[-2:], ["session_exit", "stdio_exit"])

        error_graph = type("ToolResult", (), {
            "is_error": True,
            "structured_content": None,
            "content": [],
        })()
        with self.assertRaisesRegex(CodebaseMemoryError, "MCP error"):
            self.run_scoped_scout_fixture(self.coverage_tool_result(), error_graph)
        self.assertEqual(self._scout_fixture_events[-2:], ["session_exit", "stdio_exit"])

        with (
            patch("mcp_lab.codebase._SCOUT_TOOL_TIMEOUT", 0.01),
            self.assertRaisesRegex(CodebaseMemoryError, "timed out"),
        ):
            self.run_scoped_scout_fixture(
                self.coverage_tool_result(), "__wait_for_timeout__"
            )
        self.assertEqual(self._scout_fixture_events[-2:], ["session_exit", "stdio_exit"])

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

    def test_index_writes_private_receipt_outside_workspace(self):
        receipt = self.index_once()
        self.assertEqual(receipt["git_head_sha"], HEAD)
        self.assertEqual(receipt["codebase_memory_version"], "0.12.1")
        self.assertEqual(receipt["coverage"], {"src/mcp_lab/components.py": "metadata_match"})
        path = self.receipt_path()
        self.assertTrue(path.is_file())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.workspace / ".state").exists())

    def test_reuse_fresh_index_skips_native_reindex_and_preserves_receipt(self):
        original = self.index_once()
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._run") as run,
            patch("mcp_lab.codebase._cbm", side_effect=self.fake_call) as cbm,
        ):
            receipt = index_workspace(self.product, self.workspace_id,
                coverage_paths=("src/mcp_lab/components.py",), reuse_fresh=True,
                expected_head_sha=HEAD)
        self.assertEqual(receipt, original)
        run.assert_not_called()
        self.assertEqual([c.args[3] for c in cbm.call_args_list], ["check_index_coverage"])

    def test_reuse_fresh_refuses_git_change_during_verification(self):
        self.index_once()
        changed = dict(self.snapshot, head_sha="b" * 40)
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", side_effect=[self.snapshot, self.snapshot, changed]),
            patch("mcp_lab.codebase._cbm", side_effect=self.fake_call),
        ):
            with self.assertRaisesRegex(CodebaseMemoryError, "Git changed during index reuse"):
                index_workspace(self.product, self.workspace_id,
                    coverage_paths=("src/mcp_lab/components.py",), reuse_fresh=True)

    def test_reuse_fresh_missing_coverage_reindexes(self):
        self.index_once()
        second = self.workspace / "src/mcp_lab/server.py"
        second.write_text("def create_server(): pass\n")
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._run", return_value="0.12.1"),
            patch("mcp_lab.codebase._cbm", side_effect=self.fake_call) as cbm,
        ):
            receipt = index_workspace(self.product, self.workspace_id,
                coverage_paths=("src/mcp_lab/server.py",), reuse_fresh=True)
        self.assertIn("index_repository", [c.args[3] for c in cbm.call_args_list])
        self.assertIn("src/mcp_lab/server.py", receipt["coverage"])

    def test_graph_search_is_freshness_gated_and_scoped_to_verified_files(self):
        receipt = self.index_once()
        with (
            patch("mcp_lab.codebase._root", wraps=_root) as root_check,
            patch("mcp_lab.codebase.resolve_workspace", wraps=resolve_workspace) as workspace_lookup,
            patch("mcp_lab.codebase._coverage_path", wraps=_coverage_path) as coverage_check,
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._env", return_value={}) as env_builder,
            patch("mcp_lab.codebase._scout_query", side_effect=self.fake_scout_query) as scout,
        ):
            result = query_graph(
                self.product,
                self.workspace_id,
                operation="search_graph",
                query="component_summaries",
                coverage_paths=("src/mcp_lab/components.py",),
                limit=5,
            )
        root_check.assert_called_once_with(self.product)
        workspace_lookup.assert_called_once_with(self.workspace_id)
        coverage_check.assert_called_once_with(self.workspace, "src/mcp_lab/components.py")
        env_builder.assert_called_once_with(self.product, self.workspace)
        self.assertEqual(result["workspace_id"], self.workspace_id)
        self.assertEqual(result["workspace_name"], "workspace")
        self.assertEqual(result["git_head_sha"], receipt["git_head_sha"])
        self.assertEqual(result["verified_coverage"], ["src/mcp_lab/components.py"])
        self.assertFalse(result["navigation_only"])
        scout.assert_called_once()
        self.assertEqual(scout.call_args.args[4], ("src/mcp_lab/components.py",))
        self.assertEqual(scout.call_args.args[5], "search_graph")
        arguments = scout.call_args.args[6]
        self.assertEqual(arguments["project"], receipt["project_id"])
        self.assertNotIn("file_pattern", arguments)
        graph_result = result["graph_result"]
        self.assertEqual(len(graph_result["rows"]), 1)
        self.assertEqual(graph_result["rows"][0][2], "src/mcp_lab/components.py")
        self.assertTrue(graph_result["verified_only"])

    def test_graph_accepts_native_coverage_and_page_sizes(self):
        paths = tuple(f"unit{i}.py" for i in range(12))
        for path in paths:
            (self.workspace / path).write_text("pass")
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._run", return_value="codebase-memory-mcp 0.12.1"),
            patch("mcp_lab.codebase._cbm", side_effect=self.fake_call),
            patch("mcp_lab.codebase._scout_query", side_effect=self.fake_scout_query) as scout,
        ):
            index_workspace(self.product, self.workspace_id, mode="fast", coverage_paths=paths)
            query_graph(self.product, self.workspace_id, operation="search_graph",
                        query="component", coverage_paths=paths, limit=500, offset=120)
            self.assertEqual(scout.call_args.args[6]["offset"], 120)
            query_graph(self.product, self.workspace_id, operation="trace_path",
                        function_name="component", coverage_paths=paths, limit=5000, depth=15)
            self.assertEqual(scout.call_args.args[6]["limit"], 5000)

    def test_graph_search_preserves_incomplete_pagination_after_path_filtering(self):
        self.index_once()

        def paginated_call(binary, workspace, env, tool, arguments, timeout=90):
            if tool != "search_graph":
                return self.fake_call(binary, workspace, env, tool, arguments, timeout)
            result = json.loads(self.fake_call(binary, workspace, env, tool, arguments, timeout))
            result["total"] = 42
            result["has_more"] = True
            return json.dumps(result)

        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._env", return_value={}),
            patch("mcp_lab.codebase._scout_query", side_effect=lambda binary, workspace, env, project, paths, operation, args: paginated_call(binary, workspace, env, operation, args)),
        ):
            result = query_graph(
                self.product,
                self.workspace_id,
                operation="search_graph",
                query="component_summaries",
                coverage_paths=("src/mcp_lab/components.py",),
                limit=5,
            )

        graph = result["graph_result"]
        self.assertEqual(graph["returned"], 1)
        self.assertEqual(graph["unfiltered_total"], 42)
        self.assertEqual(graph["next_offset"], 2)
        self.assertTrue(graph["unfiltered_has_more"])
        self.assertTrue(graph["has_more"])
        self.assertTrue(graph["truncated"])
        self.assertEqual(graph["total_relation"], "gte")
        self.assertFalse(graph["verified_results_complete"])

    def test_graph_search_rejects_missing_pagination_metadata(self):
        self.index_once()

        def malformed_call(binary, workspace, env, tool, arguments, timeout=90):
            if tool != "search_graph":
                return self.fake_call(binary, workspace, env, tool, arguments, timeout)
            result = json.loads(self.fake_call(binary, workspace, env, tool, arguments, timeout))
            result.pop("has_more")
            return json.dumps(result)

        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._env", return_value={}),
            patch("mcp_lab.codebase._scout_query", side_effect=lambda binary, workspace, env, project, paths, operation, args: malformed_call(binary, workspace, env, operation, args)),
        ):
            with self.assertRaisesRegex(CodebaseMemoryError, "pagination metadata"):
                query_graph(
                    self.product,
                    self.workspace_id,
                    operation="search_graph",
                    query="component_summaries",
                    coverage_paths=("src/mcp_lab/components.py",),
                )

    def test_graph_trace_is_navigation_only(self):
        self.index_once()
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._env", return_value={}),
            patch("mcp_lab.codebase._scout_query", side_effect=self.fake_scout_query) as scout,
        ):
            result = query_graph(
                self.product,
                self.workspace_id,
                operation="trace_path",
                function_name="component_summaries",
                coverage_paths=("src/mcp_lab/components.py",),
            )
        self.assertTrue(result["navigation_only"])
        scout.assert_called_once()
        self.assertEqual(scout.call_args.args[5], "trace_path")

    def test_graph_query_rejects_stale_workspace_before_graph_call(self):
        self.index_once()
        dirty = {**self.snapshot, "clean": False, "status_preview": " M src/mcp_lab/components.py"}
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=dirty),
            patch("mcp_lab.codebase._env", return_value={}),
            patch("mcp_lab.codebase._scout_query", side_effect=self.fake_scout_query) as scout,
        ):
            with self.assertRaisesRegex(CodebaseMemoryError, "evidence is stale"):
                query_graph(
                    self.product,
                    self.workspace_id,
                    operation="search_graph",
                    query="component_summaries",
                    coverage_paths=("src/mcp_lab/components.py",),
                )
        scout.assert_not_called()

    def test_scout_profile_is_used_for_read_only_graph_queries(self):
        with patch(
            "mcp_lab.codebase._run",
            return_value=json.dumps({"structuredContent": {"result": {"ok": True}}}),
        ) as runner:
            _cbm(self.binary, self.workspace, {}, "search_graph", {"project": "test"})
        self.assertEqual(runner.call_args.args[0][1], "--tool-profile=scout")

    def test_mutating_upstream_operation_is_not_allowlisted(self):
        with self.assertRaisesRegex(CodebaseMemoryError, "unsupported Codebase Memory operation"):
            _cbm(self.binary, self.workspace, {}, "delete_project", {"project": "test"})

    def test_installed_binary_uses_centralized_component_evidence(self):
        from mcp_lab.codebase import _installed_binary

        evidence = ComponentInstallEvidence(
            binary=self.product / ".state" / "components" / "codebase-memory" / "0.12.1" / "linux_amd64" / "bin" / "codebase-memory-mcp",
            version="0.12.1",
            artifact_sha256=ARTIFACT_SHA,
            binary_sha256=BINARY_SHA,
        )
        with patch("mcp_lab.codebase.component_install_evidence", return_value=evidence) as lookup:
            result = _installed_binary(self.product)
        self.assertEqual(
            result,
            (
                evidence.binary,
                evidence.version,
                evidence.artifact_sha256,
                evidence.binary_sha256,
            ),
        )
        lookup.assert_called_once_with(
            self.product,
            "codebase-memory",
            manifest_path=None,
        )

    def test_current_git_binary_and_coverage_are_fresh(self):
        self.index_once()
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch(
                "mcp_lab.codebase._cbm",
                return_value=json.dumps({
                    "metadata": {"generation_matches": True, "hash_records_complete": True},
                    "path_total": 1,
                    "path_returned": 1,
                    "path_has_more": False,
                    "paths": [{
                        "requested_path": "src/mcp_lab/components.py",
                        "path": "src/mcp_lab/components.py",
                        "status": "no_recorded_issue",
                        "freshness": "metadata_match",
                    }],
                }),
            ) as cbm,
        ):
            result = index_status(
                self.product, self.workspace_id,
                coverage_paths=("src/mcp_lab/components.py",),
            )
        self.assertTrue(result["fresh"])
        self.assertEqual(result["status"], "fresh")
        cbm.assert_called_once()

    def test_coverage_response_must_match_exact_requested_path_set(self):
        from mcp_lab.codebase import _coverage_status_map

        paths = ("src/mcp_lab/components.py", "src/mcp_lab/server.py")

        def row(path):
            return {
                "requested_path": path,
                "path": path,
                "status": "no_recorded_issue",
                "freshness": "metadata_match",
            }

        def response(rows, **overrides):
            payload = {
                "metadata": {"generation_matches": True, "hash_records_complete": True},
                "path_total": len(paths),
                "path_returned": len(paths),
                "path_has_more": False,
                "paths": rows,
            }
            payload.update(overrides)
            return json.dumps(payload)

        cases = {
            "duplicate path": response([row(paths[0]), row(paths[0])]),
            "unrequested path": response([row(paths[0]), row("src/other.py")]),
            "malformed row": response([row(paths[0]), None]),
            "missing row": response([row(paths[0])]),
            "truncated page": response([row(paths[0]), row(paths[1])], path_has_more=True),
            "missing pagination flag": response([row(paths[0]), row(paths[1])], path_has_more=None),
            "incorrect total": response([row(paths[0]), row(paths[1])], path_total=3),
            "incorrect returned count": response([row(paths[0]), row(paths[1])], path_returned=1),
            "request/path mismatch": response([
                {**row(paths[0]), "requested_path": "src/other.py"},
                row(paths[1]),
            ]),
        }

        for case, payload in cases.items():
            with self.subTest(case=case):
                with patch("mcp_lab.codebase._cbm", return_value=payload):
                    with self.assertRaises(CodebaseMemoryError):
                        _coverage_status_map(
                            self.binary, self.workspace, {}, "mcp-lab-test", paths
                        )

    def test_duplicate_coverage_request_is_rejected_before_native_call(self):
        from mcp_lab.codebase import _coverage_status_map

        path = "src/mcp_lab/components.py"
        with patch("mcp_lab.codebase._cbm") as cbm:
            with self.assertRaisesRegex(CodebaseMemoryError, "must be unique"):
                _coverage_status_map(
                    self.binary, self.workspace, {}, "mcp-lab-test", (path, path)
                )
        cbm.assert_not_called()

    def test_index_workspace_batches_coverage_paths_into_one_native_call(self):
        second = self.workspace / "src" / "mcp_lab" / "server.py"
        second.write_text("def create_server(): pass\n", encoding="utf-8")
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", side_effect=[self.snapshot, self.snapshot]),
            patch("mcp_lab.codebase._run", return_value="codebase-memory-mcp 0.12.1"),
            patch("mcp_lab.codebase._cbm", side_effect=self.fake_call) as cbm,
        ):
            receipt = index_workspace(
                self.product,
                self.workspace_id,
                mode="fast",
                coverage_paths=("src/mcp_lab/components.py", "src/mcp_lab/server.py"),
            )
        coverage_calls = [call for call in cbm.call_args_list if call.args[3] == "check_index_coverage"]
        self.assertEqual(len(coverage_calls), 1)
        self.assertEqual(
            coverage_calls[0].args[4]["paths"],
            ["src/mcp_lab/components.py", "src/mcp_lab/server.py"],
        )
        self.assertEqual(len(receipt["coverage"]), 2)

    def test_index_status_batches_coverage_paths_into_one_native_call(self):
        second = self.workspace / "src" / "mcp_lab" / "server.py"
        second.write_text("def create_server(): pass\n", encoding="utf-8")
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", side_effect=[self.snapshot, self.snapshot]),
            patch("mcp_lab.codebase._run", return_value="codebase-memory-mcp 0.12.1"),
            patch("mcp_lab.codebase._cbm", side_effect=self.fake_call),
        ):
            index_workspace(
                self.product,
                self.workspace_id,
                mode="fast",
                coverage_paths=("src/mcp_lab/components.py", "src/mcp_lab/server.py"),
            )
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._cbm", side_effect=self.fake_call) as cbm,
        ):
            result = index_status(
                self.product,
                self.workspace_id,
                coverage_paths=("src/mcp_lab/components.py", "src/mcp_lab/server.py"),
            )
        coverage_calls = [call for call in cbm.call_args_list if call.args[3] == "check_index_coverage"]
        self.assertTrue(result["fresh"])
        self.assertEqual(len(coverage_calls), 1)
        self.assertEqual(
            coverage_calls[0].args[4]["paths"],
            ["src/mcp_lab/components.py", "src/mcp_lab/server.py"],
        )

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

    def test_index_workspace_rejects_stale_expected_head_before_native_index(self):
        with (
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._installed_binary", side_effect=AssertionError("stale HEAD must fail before binary lookup")),
            patch("mcp_lab.codebase._cbm", side_effect=AssertionError("stale HEAD must not index")),
        ):
            with self.assertRaisesRegex(CodebaseMemoryError, "differs from expected_head_sha"):
                index_workspace(
                    self.product,
                    self.workspace_id,
                    coverage_paths=("src/mcp_lab/components.py",),
                    expected_head_sha="b" * 40,
                )
        self.assertFalse(self.receipt_path().exists())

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

    def remove_scout_reap_lock(self):
        runtime = Path(_env(self.product, self.workspace)["CBM_RUNTIME_DIR"])
        path = runtime / ".mcp-lab-reap.lock"
        path.unlink()
        return path

    def test_receipt_only_status_leaves_scout_runtime_untouched(self):
        receipt = self.index_once()
        reap_lock = self.remove_scout_reap_lock()
        daemon = reap_lock.parent / "cbm-daemon-fixture"
        daemon.mkdir()
        stale = daemon / "unused.lock"
        stale.touch()
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()) as binary,
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot) as git,
        ):
            result = index_status(self.product, self.workspace_id)
        self.assertTrue(result["fresh"])
        self.assertEqual(result["receipt"], receipt)
        binary.assert_called_once_with(self.product)
        git.assert_called_once_with(self.workspace)
        self.assertTrue(stale.exists())
        self.assertFalse(reap_lock.exists())

    def test_unrecorded_coverage_path_is_stale(self):
        self.index_once()
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._env", side_effect=AssertionError("unrecorded path must not prepare Scout")),
            patch("mcp_lab.codebase._cbm", side_effect=AssertionError("unrecorded path must not query graph")),
        ):
            result = index_status(
                self.product, self.workspace_id,
                coverage_paths=("src/mcp_lab",),
            )
            with self.assertRaisesRegex(CodebaseMemoryError, "coverage_not_recorded:src/mcp_lab"):
                query_graph(self.product, self.workspace_id, operation="search_graph",
                            query="component", coverage_paths=("src/mcp_lab",))
        self.assertFalse(result["fresh"])
        self.assertIn("coverage_not_recorded:src/mcp_lab", result["reasons"])

    def test_covered_requests_reject_symlinked_scout_lock_before_native_call(self):
        self.index_once()
        self.remove_scout_reap_lock().symlink_to(self.binary)
        paths = ("src/mcp_lab/components.py",)
        with (
            patch("mcp_lab.codebase._installed_binary", return_value=self.identity()),
            patch("mcp_lab.codebase._git_snapshot", return_value=self.snapshot),
            patch("mcp_lab.codebase._cbm") as cbm,
            patch("mcp_lab.codebase._scout_query") as scout,
        ):
            with self.assertRaisesRegex(CodebaseMemoryError, "cannot safely open"):
                index_status(self.product, self.workspace_id, coverage_paths=paths)
            with self.assertRaisesRegex(CodebaseMemoryError, "cannot safely open"):
                query_graph(self.product, self.workspace_id, operation="search_graph",
                            query="component", coverage_paths=paths)
        cbm.assert_not_called()
        scout.assert_not_called()

    def test_receipt_is_scoped_to_workspace(self):
        self.index_once()
        other = self.workspace.parent / "other-workspace"
        other.mkdir()
        other_workspace = register_workspace("other", other)
        result = index_status(self.product, other_workspace.id)
        self.assertEqual(result["status"], "missing")

    def test_unregistered_workspace_id_is_rejected(self):
        with patch(
            "mcp_lab.codebase.resolve_workspace",
            side_effect=WorkspaceResolutionError("workspace is not registered: not-registered"),
        ):
            with self.assertRaisesRegex(CodebaseMemoryError, "workspace is not registered"):
                index_status(self.product, "not-registered")

    def test_workspace_replaced_by_symlink_after_resolution_is_rejected(self):
        from mcp_lab.codebase import _registered_workspace

        self.index_once()
        original_resolver = _registered_workspace

        def resolve_then_replace(workspace_id):
            record, root = original_resolver(workspace_id)
            original = root.with_name("workspace-original")
            root.rename(original)
            replacement = root.parent / "replacement"
            replacement.mkdir()
            root.symlink_to(replacement, target_is_directory=True)
            return record, root

        with (
            patch("mcp_lab.codebase._registered_workspace", side_effect=resolve_then_replace) as resolver,
            patch("mcp_lab.codebase._cbm", side_effect=AssertionError("replaced workspace must not be queried")),
        ):
            with self.assertRaisesRegex(CodebaseMemoryError, "no longer a real directory"):
                index_status(self.product, self.workspace_id)

        resolver.assert_called_once_with(self.workspace_id)

    def test_registered_workspace_replaced_by_symlink_is_rejected(self):
        original = self.workspace.with_name("workspace-original")
        self.workspace.rename(original)
        replacement = self.workspace.parent / "replacement"
        replacement.mkdir()
        self.workspace.symlink_to(replacement, target_is_directory=True)
        with self.assertRaisesRegex(CodebaseMemoryError, "path changed"):
            index_status(self.product, self.workspace_id)

    def test_run_terminates_descendants_when_leader_exits_with_pipes_open(self):
        with tempfile.TemporaryDirectory() as temporary:
            pid_file = Path(temporary) / "child.pid"
            child = (
                "import os,sys,time; "
                "open(sys.argv[1], 'w').write(str(os.getpid())); "
                "time.sleep(30)"
            )
            parent = (
                "import os,subprocess,sys,time; "
                "subprocess.Popen([sys.executable, '-c', sys.argv[2], sys.argv[1]]); "
                "[time.sleep(0.005) for _ in range(200) if not os.path.exists(sys.argv[1])]; "
                "print('leader-exited', flush=True)"
            )
            command = [sys.executable, "-c", parent, str(pid_file), child]
            output = _run(command, Path(temporary), os.environ.copy(), 3, "process group fixture")
            self.assertEqual(output, "leader-exited")

            self.assertTrue(pid_file.is_file())
            child_pid = int(pid_file.read_text(encoding="utf-8"))
            # A killed orphan can briefly remain as a zombie until init reaps it.
            for _ in range(40):
                try:
                    state = Path(f"/proc/{child_pid}/stat").read_text(encoding="utf-8").split()[2]
                except FileNotFoundError:
                    break
                if state == "Z":
                    break
                time.sleep(0.05)
            else:
                self.fail(f"Codebase Memory child process {child_pid} survived timeout cleanup")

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

    def test_shared_state_root_preserves_broker_mode_and_codebase_state_is_private(self):
        state = self.product / ".state"
        state.mkdir(mode=0o700)
        state.chmod(0o2710)
        self.index_once()
        self.assertEqual(state.stat().st_mode & 0o7777, 0o2710)
        private = state / "codebase-memory"
        for directory in (private, private / "home", private / "cache", private / "receipts"):
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700, str(directory))
        runtime = Path(_env(self.product, self.workspace)["CBM_RUNTIME_DIR"])
        self.assertEqual(runtime.stat().st_mode & 0o777, 0o700)

    def test_shared_state_root_rejects_broad_permissions_without_chmod(self):
        state = self.product / ".state"
        state.mkdir(mode=0o755)
        state.chmod(0o755)
        with self.assertRaisesRegex(CodebaseMemoryError, "safe mode 0700 or 2710"):
            _env(self.product, self.workspace)
        self.assertEqual(state.stat().st_mode & 0o777, 0o755)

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

    def test_git_snapshot_trusts_only_the_selected_catalog_checkout(self):
        from mcp_lab.codebase import _git_snapshot

        with (
            patch("mcp_lab.codebase.catalog_git_paths", return_value=(self.workspace, self.workspace / ".git")),
            patch("mcp_lab.codebase._run", side_effect=self.git_snapshot_runner()) as run,
        ):
            _git_snapshot(self.workspace)

        for call in run.call_args_list:
            self.assertEqual(call.args[0][3:5], ["-c", f"safe.directory={self.workspace}"])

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



class CodebaseRuntimeReapTests(unittest.TestCase):
    """Stale Codebase Memory daemon locks are reaped safely after failures."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.runtime = Path(temporary.name) / "runtime"
        self.daemon = self.runtime / "cbm-daemon-1000"
        self.daemon.mkdir(parents=True)

    def _write_locks(self, names=("a.lock", "a.rw", "a.turn", "b.lock")):
        for name in names:
            (self.daemon / name).write_bytes(b"")

    def _hold(self, name):
        """Start a subprocess that holds an exclusive flock on daemon/name."""
        script = (
            "import fcntl,os,sys,time;"
            "fd=os.open(sys.argv[1],os.O_RDWR);"
            "fcntl.flock(fd,fcntl.LOCK_EX);"
            "time.sleep(10)"
        )
        return subprocess.Popen(
            [sys.executable, "-c", script, str(self.daemon / name)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def _await_held(self, name):
        deadline = time.time() + 5
        while time.time() < deadline and _flock_unheld(self.daemon / name):
            time.sleep(0.05)

    def test_reap_removes_unheld_daemon_locks(self):
        self._write_locks()
        removed = _reap_stale_runtime(self.runtime)
        self.assertEqual(removed, 4)
        self.assertEqual(list(self.daemon.iterdir()), [])

    def test_reap_keeps_directory_with_held_lock(self):
        self._write_locks()
        holder = self._hold("a.lock")
        self.addCleanup(holder.wait)
        self._await_held("a.lock")
        removed = _reap_stale_runtime(self.runtime)
        self.assertEqual(removed, 0)
        self.assertTrue((self.daemon / "a.lock").exists())
        holder.send_signal(signal.SIGKILL)
        holder.wait()

    def test_reap_after_forced_kill_releases_locks(self):
        self._write_locks()
        holder = self._hold("a.lock")
        self._await_held("a.lock")
        holder.send_signal(signal.SIGKILL)
        holder.wait()
        removed = _reap_stale_runtime(self.runtime)
        self.assertEqual(removed, 4)
        self.assertEqual(list(self.daemon.iterdir()), [])

    def test_reap_after_reboot_simulation_clears_everything(self):
        # After a host reboot no process holds any flock; every lock is stale.
        self._write_locks(("x.lock", "x.rw", "y.lock", "y.turn", "z.lifetime.lock"))
        removed = _reap_stale_runtime(self.runtime)
        self.assertEqual(removed, 5)
        self.assertEqual(list(self.daemon.iterdir()), [])

    def test_reap_pid_reuse_does_not_reap_a_held_lock(self):
        # A recycled PID holding the lock must not cause a reap: the flock,
        # not the PID, decides staleness.
        self._write_locks()
        holder = self._hold("b.lock")
        self.addCleanup(holder.wait)
        self._await_held("b.lock")
        removed = _reap_stale_runtime(self.runtime)
        self.assertEqual(removed, 0)
        holder.send_signal(signal.SIGKILL)
        holder.wait()

    def test_reap_parallel_calls_are_serialized_and_idempotent(self):
        self._write_locks()
        results = []

        def run():
            results.append(_reap_stale_runtime(self.runtime))

        threads = [threading.Thread(target=run) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        # The reap lock serializes the reapers; exactly one removes the files.
        self.assertEqual(sum(results), 4)
        self.assertEqual(list(self.daemon.iterdir()), [])

    def test_reap_preserves_receipts_and_cache(self):
        self._write_locks()
        receipts = self.runtime.parent / "receipts"
        cache = self.runtime.parent / "cache"
        receipts.mkdir()
        cache.mkdir()
        (receipts / "p.json").write_text("{}")
        (cache / "db").write_bytes(b"x")
        _reap_stale_runtime(self.runtime)
        self.assertTrue((receipts / "p.json").exists())
        self.assertTrue((cache / "db").exists())

    def test_reap_missing_runtime_is_noop(self):
        self.assertEqual(_reap_stale_runtime(self.runtime.parent / "nope"), 0)

if __name__ == "__main__":
    unittest.main()
