from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import docker_worker
from mcp_lab._process import ProcessResult


class DockerWorkerLaunchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)

    def _launch(self, **kwargs):
        captured = {}

        def fake_run(argv, **run_kwargs):
            captured["argv"] = list(argv)
            captured["run_kwargs"] = run_kwargs
            return ProcessResult(0, "", "")

        with (
            patch("mcp_lab.docker_worker.run_bounded_process", side_effect=fake_run),
            patch("mcp_lab.docker_worker.shutil.which", return_value="/usr/bin/docker"),
        ):
            result = docker_worker.launch(
                "fixture:latest", ["/usr/bin/true"], self.home, self.home, {}, **kwargs
            )
        self.assertEqual(result.returncode, 0)
        return captured["argv"]

    def test_default_memory_flag_comes_from_the_shared_budget(self):
        argv = self._launch()
        self.assertIn("--memory=512m", argv)
        self.assertIn("--cpus=1", argv)
        self.assertIn("--pids-limit=64", argv)

    def test_individual_memory_budget_reaches_the_container_flags(self):
        argv = self._launch(memory_bytes=1024 * 1024 * 1024)
        self.assertIn("--memory=1024m", argv)

    def test_memory_below_one_mebibyte_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "at least 1 MiB"):
            self._launch(memory_bytes=512 * 1024)


if __name__ == "__main__":
    unittest.main()