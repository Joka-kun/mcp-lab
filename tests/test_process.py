from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.process import BoundedProcessError, run_bounded_process


class BoundedProcessTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.environment = {"PATH": os.environ.get("PATH", "")}

    def tearDown(self):
        self.temporary.cleanup()

    def run_python(self, source: str, **limits):
        return run_bounded_process(
            [sys.executable, "-c", source],
            cwd=self.root,
            env=self.environment,
            timeout_seconds=limits.pop("timeout_seconds", 3),
            max_output_bytes_per_stream=limits.pop("max_output_bytes_per_stream", 1024),
            **limits,
        )

    def test_captures_stdout_and_stderr_concurrently(self):
        result = self.run_python("import sys; print('out'); print('err', file=sys.stderr)")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "out\n")
        self.assertEqual(result.stderr, "err\n")

    def test_enforces_per_stream_output_limit(self):
        with self.assertRaisesRegex(BoundedProcessError, "stdout output limit"):
            self.run_python("print('x' * 1000)", max_output_bytes_per_stream=100)

    def test_enforces_combined_output_limit(self):
        source = "import sys; sys.stdout.write('a' * 60); sys.stderr.write('b' * 60)"
        with self.assertRaisesRegex(BoundedProcessError, "total output limit"):
            self.run_python(source, max_output_bytes_per_stream=100, max_total_output_bytes=100)

    def test_rejects_command_strings(self):
        with self.assertRaisesRegex(BoundedProcessError, "argument vector"):
            run_bounded_process(
                "echo unsafe", cwd=self.root, env=self.environment,
                timeout_seconds=1, max_output_bytes_per_stream=100,
            )

    def test_timeout_terminates_process(self):
        with self.assertRaisesRegex(BoundedProcessError, "deadline exceeded"):
            self.run_python("import time; time.sleep(2)", timeout_seconds=0.1)

    def test_leader_exit_does_not_leave_descendant_running(self):
        marker = self.root / "orphan-survived"
        spawned = self.root / "orphan-spawned"
        child = f"import time; time.sleep(1.8); open({str(marker)!r}, 'w').write('alive')"
        parent = (
            f"import subprocess,sys; subprocess.Popen([sys.executable, '-c', {child!r}]); "
            f"open({str(spawned)!r}, 'w').write('spawned')"
        )
        with self.assertRaisesRegex(BoundedProcessError, "deadline exceeded"):
            self.run_python(parent, timeout_seconds=1.0)
        self.assertTrue(spawned.exists(), "parent did not launch the descendant")
        time.sleep(2.0)
        self.assertFalse(marker.exists(), "descendant survived its bounded parent command")

    def test_successful_leader_exit_cleans_descendant_without_inherited_pipes(self):
        marker = self.root / "detached-stdio-descendant"
        child = f"import time; time.sleep(1.0); open({str(marker)!r}, 'w').write('alive')"
        parent = (
            f"import subprocess,sys; subprocess.Popen([sys.executable, '-c', {child!r}], "
            "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"
        )
        result = self.run_python(parent)
        self.assertEqual(result.returncode, 0)
        time.sleep(1.2)
        self.assertFalse(marker.exists(), "descendant survived after the native leader exited")


    def test_non_posix_platform_fails_before_spawning(self):
        with patch("mcp_lab.process.os.name", "nt"):
            with self.assertRaisesRegex(BoundedProcessError, "POSIX process-group support"):
                self.run_python("print('must not start')")


if __name__ == "__main__":
    unittest.main()
