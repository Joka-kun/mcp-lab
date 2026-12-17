"""Unit tests for the bounded authenticated GitHub transport."""
from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import github
from mcp_lab._process import ProcessResult


class RepositoryNameTests(unittest.TestCase):
    def test_accepts_and_lowercases_owner_name(self):
        self.assertEqual(github.repository_name("Joka-kun/MCP_Lab-2"), "joka-kun/mcp_lab-2")

    def test_rejects_malformed_and_dot_names(self):
        for value in ("owner", "owner/name/extra", "/name", "owner/", "owner/.", "owner/..", "Owner Name/repo"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                github.repository_name(value)


class GithubEnvironmentTests(unittest.TestCase):
    def test_pins_path_host_and_config_dir(self):
        with patch.dict(os.environ, {"GH_CONFIG_DIR": "/tmp/ghcfg", "GH_TOKEN": "***"}, clear=True):
            environment = github._github_environment("/usr/bin/gh")
        self.assertEqual(environment["PATH"].split(os.pathsep)[0], "/usr/bin")
        self.assertEqual(environment["GH_CONFIG_DIR"], "/tmp/ghcfg")
        self.assertEqual(environment["GH_PROMPT_DISABLED"], "1")
        self.assertEqual(environment["GH_HOST"], "github.com")
        self.assertEqual(environment["GH_TOKEN"], "***")
        self.assertNotIn("GITHUB_TOKEN", environment)

    def test_defaults_config_dir_to_xdg_or_home(self):
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": "/xdg"}, clear=True):
            self.assertEqual(github._github_environment("/usr/bin/gh")["GH_CONFIG_DIR"], "/xdg/gh")


class GithubApiTests(unittest.TestCase):
    def test_returns_parsed_json_on_success(self):
        with patch("mcp_lab.github.run_bounded_process",
                   return_value=ProcessResult(0, '{"ok": true}', "")) as run:
            self.assertEqual(github._github("/usr/bin/gh", Path("/home"), {}, "repo", "view"), {"ok": True})
        argv = run.call_args.args[0]
        self.assertEqual(argv[:4], ["/usr/bin/gh", "api", "--hostname", "github.com"])

    def test_raises_on_nonzero_exit(self):
        with patch("mcp_lab.github.run_bounded_process", return_value=ProcessResult(2, "", "auth failed")):
            with self.assertRaisesRegex(RuntimeError, "GitHub API request failed"):
                github._github("/usr/bin/gh", Path("/home"), {}, "repo", "view")


if __name__ == "__main__":
    unittest.main()