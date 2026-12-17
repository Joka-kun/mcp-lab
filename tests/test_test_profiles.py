from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

from mcp_lab import developer


class OperatorTestProfileTests(unittest.TestCase):
    def profile_environment(self, profiles=None, default="python-tests"):
        values = profiles or {
            "python-tests": {
                "worker_image": "mcp-lab:test-worker",
                "check": ["/usr/local/bin/python", "-m", "pytest"],
            },
            "lint": {
                "worker_image": "mcp-lab:lint-worker",
                "check": ["/usr/local/bin/ruff", "check", "."],
            },
        }
        return patch.dict(os.environ, {
            "MCP_LAB_TEST_PROFILES_JSON": json.dumps(values),
            "MCP_LAB_DEFAULT_TEST_PROFILE": default,
        }, clear=False)

    def test_list_and_resolve_only_operator_configured_profiles(self):
        with self.profile_environment():
            listed = developer.list_test_profiles()
            self.assertEqual(listed["default_profile_id"], "python-tests")
            self.assertEqual(
                listed["profiles"],
                [
                    {"id": "lint", "default": False},
                    {"id": "python-tests", "default": True},
                ],
            )
            serialized = json.dumps(listed)
            self.assertNotIn("worker_image", serialized)
            self.assertNotIn('"check"', serialized)
            self.assertNotIn("/usr/local/bin/python", serialized)
            resolved = developer.resolve_test_profile()
            self.assertEqual(resolved["id"], "python-tests")
            self.assertEqual(resolved["worker_image"], "mcp-lab:test-worker")
            self.assertEqual(resolved["check"], ["/usr/local/bin/python", "-m", "pytest"])
            self.assertEqual(developer.resolve_test_profile("lint")["worker_image"], "mcp-lab:lint-worker")

    def test_workspace_default_is_discoverable_and_explicit_selection_wins(self):
        workspace = "12345678-1234-1234-1234-123456789abc"
        other = "12345678-1234-1234-1234-123456789abd"
        with self.profile_environment(), patch.dict(os.environ, {
            "MCP_LAB_WORKSPACE_TEST_PROFILES_JSON": json.dumps({workspace: "lint"}),
        }):
            self.assertEqual(developer.list_test_profiles(workspace)["default_profile_id"], "lint")
            self.assertEqual(developer.resolve_test_profile(workspace_id=workspace)["id"], "lint")
            self.assertEqual(developer.resolve_test_profile("python-tests", workspace_id=workspace)["id"], "python-tests")
            self.assertEqual(developer.resolve_test_profile(workspace_id=other)["id"], "python-tests")
            self.assertEqual(developer.list_test_profiles()["default_profile_id"], "python-tests")

    def test_workspace_defaults_reject_unknown_profiles_or_invalid_config(self):
        workspace = "12345678-1234-1234-1234-123456789abc"
        for value in ("{", "[]", json.dumps({"bad": "lint"}),
                      json.dumps({workspace: "unapproved"}), json.dumps({workspace: []})):
            with self.subTest(value=value), self.profile_environment(), patch.dict(os.environ, {
                "MCP_LAB_WORKSPACE_TEST_PROFILES_JSON": value,
            }), self.assertRaises(ValueError):
                developer.resolve_test_profile(workspace_id=workspace)

    def test_missing_or_malformed_profile_configuration_fails_closed(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "MCP_LAB_TEST_PROFILES_JSON"):
                developer.list_test_profiles()
        with patch.dict(os.environ, {
            "MCP_LAB_TEST_PROFILES_JSON": "{",
            "MCP_LAB_DEFAULT_TEST_PROFILE": "python-tests",
        }, clear=True):
            with self.assertRaisesRegex(ValueError, "valid JSON"):
                developer.list_test_profiles()

    def test_unknown_profile_fields_and_shell_commands_are_rejected(self):
        with self.profile_environment({
            "python-tests": {
                "worker_image": "mcp-lab:test-worker",
                "check": ["/usr/local/bin/python", "-m", "pytest"],
                "executor": "/tmp/arbitrary",
            },
        }):
            with self.assertRaisesRegex(ValueError, "only worker_image and check"):
                developer.list_test_profiles()
        with self.profile_environment({
            "unsafe": {
                "worker_image": "mcp-lab:test-worker",
                "check": ["/bin/sh", "-c", "echo unsafe"],
            },
        }, default="unsafe"):
            with self.assertRaisesRegex(ValueError, "trusted absolute executable"):
                developer.list_test_profiles()

    def test_workspace_default_and_timeout_are_operator_owned(self):
        profiles = {
            "python-tests": {"worker_image": "mcp-lab:python", "check": ["/usr/bin/python"]},
            "rust-tests": {"worker_image": "mcp-lab:rust", "check": ["/usr/bin/cargo", "test", "--offline"], "timeout_seconds": 900},
        }
        with self.profile_environment(profiles), patch.dict(os.environ, {
            "MCP_LAB_WORKSPACE_TEST_PROFILES_JSON": '{"18b9ce82-5915-4698-b358-2de6a8f6407a":"rust-tests"}',
        }):
            self.assertEqual(developer.list_test_profiles("18b9ce82-5915-4698-b358-2de6a8f6407a")["default_profile_id"], "rust-tests")
            self.assertEqual(developer.resolve_test_profile(workspace_id="18b9ce82-5915-4698-b358-2de6a8f6407a")["timeout_seconds"], 900)
            self.assertEqual(developer.resolve_test_profile("python-tests", workspace_id="18b9ce82-5915-4698-b358-2de6a8f6407a")["id"], "python-tests")
            self.assertEqual(developer.resolve_test_profile(workspace_id="other")["id"], "python-tests")
            self.assertNotIn("timeout_seconds", json.dumps(developer.list_test_profiles("18b9ce82-5915-4698-b358-2de6a8f6407a")))
            existing = {"worker_image": "mcp-lab:rust", "check": ["/usr/bin/cargo", "test", "--offline"], "resource_timeout_seconds": 900}
            with patch("mcp_lab.run_store.find_submission", return_value=existing):
                self.assertEqual(developer.resolve_claim_profile("task", "other")["id"], "rust-tests")
                with self.assertRaisesRegex(ValueError, "explicit profile conflicts"):
                    developer.resolve_claim_profile("task", "other", "python-tests")
            with patch("mcp_lab.run_store.find_submission", return_value={**existing, "resource_timeout_seconds": 1200}):
                with self.assertRaisesRegex(ValueError, "no longer authorized"):
                    developer.resolve_claim_profile("task", "other")

    def test_invalid_mapping_and_timeout_fail_closed(self):
        with self.profile_environment(), patch.dict(os.environ, {
            "MCP_LAB_WORKSPACE_TEST_PROFILES_JSON": '{"18b9ce82-5915-4698-b358-2de6a8f6407a":"unknown"}',
        }):
            with self.assertRaisesRegex(ValueError, "map must name"):
                developer.list_test_profiles()
        for value in (0, -1, 3601, True, 1.5, None):
            with self.subTest(value=value), self.profile_environment({
                "python-tests": {"worker_image": "mcp-lab:test", "check": ["/usr/bin/python"], "timeout_seconds": value},
            }):
                with self.assertRaisesRegex(ValueError, "timeout_seconds"):
                    developer.resolve_test_profile()

    def test_empty_default_profile_is_treated_as_unset(self):
        with self.profile_environment(default=""):
            listed = developer.list_test_profiles()
            self.assertIsNone(listed["default_profile_id"])
            with self.assertRaisesRegex(ValueError, "select a configured test profile"):
                developer.resolve_test_profile()

    def test_invalid_default_and_unlisted_profile_are_rejected(self):
        with self.profile_environment(default="not-configured"):
            with self.assertRaisesRegex(ValueError, "DEFAULT_TEST_PROFILE"):
                developer.list_test_profiles()
        with self.profile_environment():
            with self.assertRaisesRegex(ValueError, "not in the operator-approved allowlist"):
                developer.resolve_test_profile("unlisted")

    def test_profiles_reject_bad_argv_and_image_values(self):
        invalid_profiles = [
            {"python-tests": {"worker_image": " ", "check": ["/usr/bin/python"]}},
            {"python-tests": {"worker_image": "mcp-lab:test", "check": []}},
            {"python-tests": {"worker_image": "mcp-lab:test", "check": ["python"]}},
            {"python-tests": {"worker_image": "mcp-lab:test", "check": ["/usr/bin/python\0bad"]}},
        ]
        for profiles in invalid_profiles:
            with self.subTest(profiles=profiles), self.profile_environment(profiles):
                with self.assertRaises(ValueError):
                    developer.list_test_profiles()


if __name__ == "__main__":
    unittest.main()
