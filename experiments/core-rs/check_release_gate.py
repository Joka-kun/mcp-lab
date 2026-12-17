"""The release command must refuse incomplete or schema-only STDIO candidates."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path

from catalog_parity import (
    HERE, PORTED_TOOLS, PROFILES, RELEASE_BLOCKED, Session, expected_session_smoke, probe,
    verify_descriptor_files, workflow_implementation_blockers,
)


CLI = [sys.executable, HERE / "catalog_parity.py"]
RUST = HERE / "target/release/mcp-lab-core-spike"
FAKE_MARKER = "test-stub-diagnostic-must-not-leak"
CONTROL = """
import sys
from mcp import types
from mcp_lab.server import create_server

read_only = "--read-only" in sys.argv
# The changed-role fixture simulates an accidental full-access connection.
server = create_server(read_only=read_only and MODE != "changed_read_only",
                       project_management="--project-management" in sys.argv)
lowlevel = server._lowlevel_server

if MODE == "empty":
    async def empty(_ctx, _params):
        print(MARKER, file=sys.stderr)
        return types.CallToolResult(content=[], structuredContent={})
    lowlevel.add_request_handler("tools/call", types.CallToolRequestParams, empty)
elif MODE == "changed_read_only" and read_only:
    entry = lowlevel.get_request_handler("tools/list")
    async def changed(ctx, params):
        response = await entry.handler(ctx, params)
        tools = [t for t in response.tools if t.name != "codebase_trace"]
        tools[0] = tools[0].model_copy(update={"description": "changed in one profile"})
        return response.model_copy(update={"tools": list(reversed(tools))})
    lowlevel.add_request_handler("tools/list", entry.params_type, changed)

server.run(transport="stdio")
"""


class StdioFrameTests(unittest.TestCase):
    def test_ambiguous_frames_are_rejected(self):
        for frame in (
            b'{"jsonrpc":"1.0","jsonrpc":"2.0","id":1,"result":{}}',
            b'{"jsonrpc":"2.0","id":1,"id":2,"result":{}}',
            b'{"jsonrpc":"2.0","id":1,"result":{"isError":true,"isError":false}}',
            b'{"jsonrpc":"2.0","id":1,"result":{"value":NaN}}',
            b'{"jsonrpc":"2.0","id":1,"result":{"value":Infinity}}',
            b'{"jsonrpc":"2.0","id":1,"result":{"value":-Infinity}}',
        ):
            with self.subTest(frame=frame):
                session = Session(SimpleNamespace(stdout=io.BytesIO(frame + b"\n")))
                with self.assertRaises(ValueError):
                    session.read()

    def test_valid_frame_is_unchanged(self):
        expected = {"jsonrpc": "2.0", "id": 1, "result": {"value": [1, None, True, 2.5]}}
        session = Session(SimpleNamespace(stdout=io.BytesIO(json.dumps(expected).encode() + b"\n")))
        self.assertEqual(session.read(), expected)
        self.assertIsNone(session.read())


class ReleaseGate(unittest.TestCase):
    def test_server_run_keeps_catalog_and_fixture_profiles(self):
        with tempfile.TemporaryDirectory(prefix="core-server-", dir="/tmp") as tmp:
            for profile, flags in PROFILES.items():
                with self.subTest(profile=profile):
                    tools, _, _, smoke = probe(
                        [RUST, "server", "run", *flags], Path(tmp) / profile, 10, release_profile=profile,
                    )
                    self.assertEqual(tuple(tools), PORTED_TOOLS)
                    verify_descriptor_files(tools)
                    self.assertEqual(smoke, expected_session_smoke(profile))

    def test_server_run_rejects_missing_fixture_and_invalid_argv(self):
        with tempfile.TemporaryDirectory(prefix="core-server-", dir="/tmp") as tmp:
            env = {"HOME": tmp, "MCP_LAB_STATE_DIR": str(Path(tmp) / "registry")}
            fixture = env | {"MCP_LAB_SPIKE_DIR": tmp}
            for args, settings, error in (
                (["server", "run"], env, b"MCP_LAB_SPIKE_DIR"),
                (["server"], fixture, b"expected server run"),
                (["server", "other"], fixture, b"expected server run"),
                (["server", "run", "--unknown"], fixture, b"unsupported fixture profile"),
                (["server", "run", "--read-only", "--project-management"], fixture, b"mutually exclusive"),
            ):
                with self.subTest(args=args):
                    result = subprocess.run(
                        [RUST, *args], env=settings, cwd=tmp, input=b"", capture_output=True, timeout=3,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, b"")
                    self.assertIn(error, result.stderr)
            self.assertFalse(any(Path(tmp).iterdir()))

    def execute(self, *args):
        return subprocess.run([*CLI, *args], env={
            "HOME": os.environ["HOME"], "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1",
        }, capture_output=True, text=True, timeout=30)

    def report(self, *args):
        result = self.execute("--release-gate", *args)
        self.assertEqual(result.returncode, RELEASE_BLOCKED, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertNotIn(FAKE_MARKER, result.stdout)
        # Neither the real short-lived capabilities nor their signatures
        # belong in this process's machine-readable output.
        self.assertNotRegex(result.stdout, r"[0-9a-f]{32}\.[0-9a-f]{64}")
        report = json.loads(result.stdout)
        self.assertIs(report["release_ready"], False)
        self.assertEqual(set(report["stdio_by_profile"]), set(PROFILES))
        return report

    def test_descriptor_preflight_does_not_need_rust(self):
        result = self.execute("--check-descriptors", "--rust", "/not-a-test-binary")
        self.assertEqual(result.returncode, 0, result.stderr)
        counts = json.loads(result.stdout)
        self.assertEqual(counts["descriptor_count"], len(PORTED_TOOLS))
        self.assertGreaterEqual(counts["python_tool_count"], counts["descriptor_count"])
        narrowed = self.execute("--check-descriptors", "--expect-tool", PORTED_TOOLS[0])
        self.assertEqual(narrowed.returncode, 2, narrowed.stderr)

    def test_descriptor_preflight_refuses_drift(self):
        reference = {"a": {"name": "a", "inputSchema": {}},
                     "b": {"name": "b", "inputSchema": {}}}
        for case, message in (("schema", "descriptor files differ from Python: a"),
                              ("name", "descriptor files differ from Python: a"),
                              ("order", "descriptor file order"),
                              ("duplicate", "duplicate name"),
                              ("missing", "descriptor files differ"),
                              ("extra", "descriptor files differ"),
                              ("unknown", "unknown Python tools")):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                names = ("a", "b")
                for name, descriptor in reference.items():
                    (root / f"{name}.json").write_text(json.dumps(descriptor))
                if case == "schema":
                    (root / "a.json").write_text(json.dumps({"name": "a"}))
                elif case == "name":
                    (root / "a.json").write_text(json.dumps(reference["b"]))
                elif case == "order":
                    names = ("b", "a")
                elif case == "duplicate":
                    names = ("a", "a", "b")
                elif case == "missing":
                    (root / "a.json").unlink()
                elif case == "extra":
                    (root / "c.json").write_text("{}")
                elif case == "unknown":
                    (root / "b.json").rename(root / "c.json")
                    names = ("a", "c")
                with self.assertRaisesRegex(ValueError, message):
                    verify_descriptor_files(reference, root, names)

    def test_existing_subset_and_real_candidate_release_refusal(self):
        default = self.execute()
        self.assertEqual(default.returncode, 0, default.stderr)
        subset = json.loads(default.stdout)
        declared = set(subset["rust"]["tools"])
        self.assertEqual(declared, set(PORTED_TOOLS))
        # The canonical catalog includes future additions without any manual
        # inventory update. Dump remains a list-only path that does not start Rust.
        dumped = self.execute("--dump-python-catalog", "--rust", "/not-a-test-binary")
        self.assertEqual(dumped.returncode, 0, dumped.stderr)
        reference = {tool["name"] for tool in json.loads(dumped.stdout)["tools"]}
        gate = self.report()
        groups = gate["missing_tools_in_all_profiles_by_feature"]
        missing = [name for names in groups.values() for name in names]
        self.assertEqual(len(set(missing)), len(missing))
        self.assertEqual(set(missing), reference - declared)
        self.assertEqual(gate["python_tool_count"], len(reference))
        self.assertEqual([entry["dev_session_open"] for entry in gate["stdio_by_profile"].values()],
                         ["issuance_verified", "denial_verified", "denial_verified"])
        for entry in gate["stdio_by_profile"].values():
            self.assertEqual(entry["tool_count"], len(declared))
            self.assertTrue(entry["relative_order_matches"])
            self.assertFalse(any(entry["catalog_difference"].values()))
            self.assertEqual(entry["capability_difference"]["missing"],
                             subset["python_only_capabilities"])

    def test_canonical_catalog_without_handlers_still_refused(self):
        with tempfile.TemporaryDirectory(prefix="core-gate-controls-", dir="/tmp") as tmp:
            candidate = self.write_control(tmp, "empty")
            gate = self.report("--rust", candidate)
        self.assertEqual(gate["missing_tools_in_all_profiles_by_feature"], {})
        self.assertEqual([row["dev_session_open"] for row in gate["stdio_by_profile"].values()],
                         ["expected_distinct_process_local_capabilities",
                          "expected_permission_denial", "expected_permission_denial"])
        for entry in gate["stdio_by_profile"].values():
            self.assertEqual(entry["tool_count"], gate["python_tool_count"])
            self.assertTrue(entry["relative_order_matches"])
            self.assertFalse(any(entry["catalog_difference"].values()))
            self.assertFalse(any(entry["capability_difference"].values()))

    def test_even_matching_stdio_keeps_other_release_requirements_missing(self):
        with tempfile.TemporaryDirectory(prefix="core-gate-controls-", dir="/tmp") as tmp:
            candidate = self.write_control(tmp, "canonical")
            gate = self.report("--rust", candidate)
        self.assertEqual(gate["missing_tools_in_all_profiles_by_feature"], {})
        self.assertEqual([entry["dev_session_open"] for entry in gate["stdio_by_profile"].values()],
                         ["issuance_verified", "denial_verified", "denial_verified"])
        remaining = gate["not_exercised_release_requirements"]
        self.assertEqual(gate["implementation_blockers"], workflow_implementation_blockers())
        if gate["implementation_blockers"]["fail_closed_dev_workflow_stubs"]:
            self.assertFalse(gate["release_ready"])
        self.assertIn("native_beads_task_and_lease_lifecycle", remaining["features"])
        self.assertIn("complete_full_read_only_project_management_invocation_matrix", remaining["permissions"])
        self.assertTrue({"streamable_http_mcp", "tunnel_end_to_end"} <= set(remaining["transport"]))
        self.assertTrue({"native_broker_docker_worker_lifecycle", "compose_install_and_single_cutover",
                         "registry_and_beads_backup_restore_with_transactional_rollback"}
                        <= set(remaining["deployment"]))

    def test_profile_only_drift_not_mislabeled_as_globally_missing(self):
        with tempfile.TemporaryDirectory(prefix="core-gate-controls-", dir="/tmp") as tmp:
            gate = self.report("--rust", self.write_control(tmp, "changed_read_only"))
        self.assertEqual(gate["missing_tools_in_all_profiles_by_feature"], {})
        changed = gate["stdio_by_profile"]["read_only"]
        self.assertEqual(changed["catalog_difference"], {
            "missing": ["codebase_trace"], "extra": [], "changed": ["lab_status"],
        })
        self.assertFalse(changed["relative_order_matches"])
        self.assertTrue(gate["stdio_by_profile"]["project_management"]["relative_order_matches"])
        self.assertEqual(changed["dev_session_open"], "expected_permission_denial")
        self.assertEqual(gate["stdio_by_profile"]["project_management"]["dev_session_open"], "denial_verified")

    def test_cli_cannot_substitute_a_subset_for_release(self):
        for flag, *values in (("--expect-tool", "lab_status"), ("--dump-python-catalog",)):
            with self.subTest(flag=flag):
                result = self.execute("--release-gate", flag, *values)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")
        missing_binary = self.execute("--release-gate", "--rust", "/not-a-test-binary")
        self.assertEqual(missing_binary.returncode, 1, missing_binary.stderr)
        self.assertEqual(missing_binary.stdout, "")

    @staticmethod
    def write_control(directory, mode):
        executable = Path(directory) / "mcp-fixture"
        executable.write_text(f"#!{sys.executable}\nMODE={mode!r}\nMARKER={FAKE_MARKER!r}\n{CONTROL}")
        executable.chmod(0o700)
        return executable


if __name__ == "__main__":
    unittest.main()
