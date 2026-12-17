from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab._process import ProcessResult, ProcessRunnerError
from mcp_lab.artifacts import ComponentInstallEvidence, component_health


class ComponentHealthTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.binary = self.root / "component"
        self.binary.write_text("fixture", encoding="utf-8")
        self.evidence = ComponentInstallEvidence(
            binary=self.binary,
            version="1.2.3",
            artifact_sha256="a" * 64,
            binary_sha256="b" * 64,
        )

    def tearDown(self):
        self.temporary.cleanup()

    def test_runs_fixed_bounded_version_probes(self):
        probes = {
            "beads": ("version",),
            "openspec": ("--version",),
            "codebase-memory": ("--version",),
        }
        for component_id, probe in probes.items():
            with self.subTest(component=component_id):
                with (
                    patch("mcp_lab.artifacts.component_install_evidence", return_value=self.evidence),
                    patch(
                        "mcp_lab._process.run_bounded_process",
                        return_value=ProcessResult(0, "tool 1.2.3", ""),
                    ) as runner,
                ):
                    result = component_health(self.root, component_id)
                self.assertEqual(result["status"], "healthy")
                self.assertEqual(
                    runner.call_args.args[0],
                    (str(self.binary), *probe),
                )
                self.assertEqual(runner.call_args.kwargs["cwd"], self.root.resolve())
                self.assertEqual(runner.call_args.kwargs["environment"], {
                    "PATH": os.defpath,
                    "LANG": "C",
                    "LC_ALL": "C",
                })
                self.assertEqual(runner.call_args.kwargs["timeout_seconds"], 15)
                self.assertEqual(runner.call_args.kwargs["max_total_output_bytes"], 8192)

    def test_runs_a_real_local_version_probe_through_the_shared_runner(self):
        self.binary.write_text("#!/bin/sh\nprintf 'tool 1.2.3\\n'\n", encoding="utf-8")
        self.binary.chmod(0o700)
        with patch("mcp_lab.artifacts.component_install_evidence", return_value=self.evidence):
            result = component_health(self.root, "openspec")
        self.assertEqual(result["status"], "healthy")

    def test_reports_missing_component_without_running_it(self):
        with (
            patch("mcp_lab.artifacts.component_install_evidence", return_value=None),
            patch("mcp_lab._process.run_bounded_process") as runner,
        ):
            result = component_health(self.root, "beads")
        self.assertEqual(result["status"], "not_installed")
        runner.assert_not_called()

    def test_rejects_nonmatching_version_and_nonzero_exit(self):
        with (
            patch("mcp_lab.artifacts.component_install_evidence", return_value=self.evidence),
            patch(
                "mcp_lab._process.run_bounded_process",
                side_effect=[
                    ProcessResult(0, "tool 9.9.9", ""),
                    ProcessResult(3, "tool 1.2.3", "failed"),
                ],
            ),
        ):
            mismatch = component_health(self.root, "openspec")
            failure = component_health(self.root, "openspec")
        self.assertEqual(mismatch["reason"], "version_mismatch")
        self.assertEqual(failure["reason"], "nonzero_exit")

    def test_reports_bounded_runner_failure(self):
        with (
            patch("mcp_lab.artifacts.component_install_evidence", return_value=self.evidence),
            patch(
                "mcp_lab._process.run_bounded_process",
                side_effect=ProcessRunnerError("timed out", kind="timeout"),
            ),
        ):
            result = component_health(self.root, "codebase-memory")
        self.assertEqual(result["status"], "unhealthy")
        self.assertEqual(result["reason"], "timeout")


if __name__ == "__main__":
    unittest.main()
