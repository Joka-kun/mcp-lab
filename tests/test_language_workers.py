"""Hermetic coverage for the optional language worker profiles and verdicts."""
from __future__ import annotations

import json
import os
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import unittest
from unittest.mock import patch

from mcp_lab import _process, developer, language_workers
from mcp_lab.cli import main as cli_main

PINS = {key: "sha256:" + letter * 64 for key, letter in zip(
    ("MCP_LAB_NODE_WORKER_IMAGE", "MCP_LAB_RUST_WORKER_IMAGE", "MCP_LAB_MIXED_WORKER_IMAGE"),
    "abc",
)}


class LanguageWorkerConfigTests(unittest.TestCase):
    def test_absent_configuration_is_disabled(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(language_workers.language_profiles(), {})

    def test_all_images_must_be_lowercase_sha256_ids(self):
        valid = PINS
        with patch.dict(os.environ, valid, clear=True):
            profiles = language_workers.language_profiles()
        self.assertEqual(set(profiles), {"node-test", "rust-test", "mixed-test"})
        for profile, image in zip(profiles.values(), valid.values()):
            self.assertEqual(profile["worker_image"], image)
            language = profile["check"][-1]
            self.assertEqual(profile["check"], [
                "/opt/mcp-lab/.venv/bin/python", "-I", "-m", "mcp_lab.language_workers", language,
            ])
        for changed in ({**valid, "MCP_LAB_RUST_WORKER_IMAGE": "tag:latest"},
                        {key: value for key, value in valid.items() if key != "MCP_LAB_MIXED_WORKER_IMAGE"},
                        {**valid, "MCP_LAB_NODE_WORKER_IMAGE": "sha256:" + "A" * 64}):
            with patch.dict(os.environ, changed, clear=True), self.assertRaises(ValueError):
                language_workers.language_profiles()

    def test_profile_resolution_honours_rotated_and_revoked_language_images(self):
        base = {"python": {"worker_image": "mcp-lab:local", "check": ["/usr/bin/python"]}}
        with patch.dict(os.environ, {"MCP_LAB_TEST_PROFILES_JSON": json.dumps(base)}, clear=True):
            with patch.dict(os.environ, PINS):
                developer.resolve_test_profile("python")["check"].append("-V")
                self.assertEqual(developer.resolve_test_profile("python")["check"], base["python"]["check"])
                self.assertEqual(developer.resolve_test_profile("node-test")["worker_image"],
                                 PINS["MCP_LAB_NODE_WORKER_IMAGE"])
                replacement = "sha256:" + "d" * 64
                os.environ["MCP_LAB_NODE_WORKER_IMAGE"] = replacement
                self.assertEqual(developer.resolve_test_profile("node-test")["worker_image"], replacement)
            with self.assertRaisesRegex(ValueError, "allowlist"):
                developer.resolve_test_profile("node-test")

    def test_optional_overlay_injects_only_operator_pins(self):
        overlay = Path(__file__).resolve().parents[1] / "deploy" / "compose.languages.yaml"
        settings = [line.strip() for line in overlay.read_text().splitlines() if line.startswith("      ")]
        for key in PINS:
            self.assertEqual(sum(line.startswith(key + ": ${" + key + ":?") for line in settings), 2)
        self.assertEqual(len(settings), 2 * len(PINS))

    def test_existing_defaults_allowlist_and_execution_contract_are_preserved(self):
        workspace = "12345678-1234-1234-1234-123456789abc"
        base = {"worker_image": "mcp-lab:local", "check": ["/usr/local/bin/python", "-V"]}
        env = {
            **PINS,
            "MCP_LAB_TEST_PROFILES_JSON": json.dumps({"python-unit": base, "custom": base}),
            "MCP_LAB_DEFAULT_TEST_PROFILE": "custom",
            "MCP_LAB_WORKSPACE_TEST_PROFILES_JSON": json.dumps({workspace: "mixed-test"}),
            "MCP_LAB_WORKER_IMAGES_JSON": '["custom:1"]',
        }
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(developer.resolve_test_profile(), {"id": "custom", **base})
            self.assertEqual(developer.resolve_test_profile(workspace_id=workspace)["id"], "mixed-test")
            self.assertEqual(developer.resolve_test_profile("node-test", workspace_id=workspace)["id"], "node-test")
            items = developer.list_test_profiles()["profiles"]
            self.assertEqual({item["id"] for item in items}, {"python-unit", "custom", "node-test", "rust-test", "mixed-test"})
            self.assertTrue(all(set(item) == {"id", "default"} for item in items))
            with patch("mcp_lab.broker.BrokerService", side_effect=ValueError("test stop")) as service, \
                    redirect_stderr(StringIO()):
                cli_main(["broker", "run", "--socket", "/tmp/broker.sock", "--execution-root", "/tmp",
                          "--data-dir", "/tmp/broker-data", "--image", "mcp-lab:local"])
            self.assertEqual(set(service.call_args.args[0].image_allowlist),
                             {"mcp-lab:local", "custom:1", *PINS.values()})
            os.environ["MCP_LAB_TEST_PROFILES_JSON"] = json.dumps({"node-test": base})
            with self.assertRaisesRegex(ValueError, "conflict"):
                developer.list_test_profiles()


class LanguageWorkerVerdictTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(redirect_stderr(StringIO()))

    def test_node_requires_a_real_success_and_complete_counts(self):
        self.assertTrue(language_workers._node_tests_passed(
            "# tests 3\n# pass 2\n# fail 0\n# skipped 1\n"))
        for output in ("", "# tests 0\n# pass 0\n# fail 0\n# skipped 0\n",
                       "# tests 2\n# pass 0\n# fail 0\n# skipped 2\n",
                       "# tests 2\n# pass 1\n# fail 1\n# skipped 0\n"):
            self.assertFalse(language_workers._node_tests_passed(output))

    def test_rust_requires_a_passed_test_and_no_failure(self):
        self.assertTrue(language_workers._rust_tests_passed(
            "test result: ok. 2 passed; 0 failed; 1 ignored; 0 measured; 0 filtered out"))
        for output in ("", "test result: ok. 0 passed; 0 failed; 3 ignored; 0 measured; 0 filtered out",
                       "test result: FAILED. 1 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out"):
            self.assertFalse(language_workers._rust_tests_passed(output))

    def test_mixed_runs_every_fixed_command_in_order(self):
        outcomes = [(True, "# tests 1\n# pass 1\n# fail 0\n# skipped 0\n"),
                    (True, "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out"),
                    (True, "")]
        with patch.object(language_workers, "_run", side_effect=outcomes) as run:
            self.assertEqual(language_workers.main(["mixed"]), 0)
        self.assertEqual([call.args[0] for call in run.call_args_list], [
            ["/usr/local/bin/node", "--test-reporter=tap", "--input-type=module"],
            ["/opt/rust/bin/cargo", "test", "--locked", "--offline", "--jobs", "1",
             "--target-dir", "/tmp/rust-target"],
            ["/opt/mcp-lab/.venv/bin/python", "-I", "-B", "-m", "mcp_lab.unittest_check"],
        ])

    def test_node_uses_installed_discovery_with_bounded_output_and_no_host_environment(self):
        result = _process.ProcessResult(0, "# tests 1\n# pass 1\n# fail 0\n# skipped 0\n", "")
        with patch.dict(os.environ, {"HOST_ONLY": "private"}), \
                patch.object(_process, "run_bounded_process", return_value=result) as runner:
            self.assertEqual(language_workers.main(["node"]), 0)
        options = runner.call_args.kwargs
        self.assertNotIn("HOST_ONLY", options["environment"])
        self.assertIn(b"await import", options["input"])
        self.assertTrue(options["capture_tail"])
        self.assertLessEqual(options["max_stream_output_bytes"], 65536)

    def test_supervision_failure_is_separate_from_a_failing_suite(self):
        failure = _process.ProcessRunnerError("test start", kind="start")
        with patch.object(_process, "run_bounded_process", side_effect=failure):
            self.assertEqual(language_workers.main(["mixed"]), 2)

    def test_nonzero_process_and_invalid_command_fail(self):
        with patch.object(language_workers, "_run", return_value=(False, "")):
            self.assertEqual(language_workers.main(["node"]), 1)
        self.assertEqual(language_workers.main(["sh", "-c", "true"]), 2)


if __name__ == "__main__":
    unittest.main()
