from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

from mcp_lab._process import ProcessRunnerError, run_bounded_process


class BoundedProcessRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.environment = os.environ.copy()

    def tearDown(self):
        self.temporary.cleanup()

    def run_python(self, source: str, **limits):
        return run_bounded_process(
            [sys.executable, "-c", source],
            cwd=self.root,
            environment=self.environment,
            timeout_seconds=3,
            **limits,
        )

    def test_captures_stdout_and_stderr_concurrently(self):
        result = self.run_python(
            "import sys; print('out'); print('err', file=sys.stderr)",
            max_total_output_bytes=1024,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "out\n")
        self.assertEqual(result.stderr, "err\n")

    def test_total_limit_counts_both_output_streams(self):
        source = "import sys; sys.stdout.write('a' * 60); sys.stderr.write('b' * 60)"
        with self.assertRaisesRegex(ProcessRunnerError, "total output limit"):
            self.run_python(source, max_total_output_bytes=100)

    def test_per_stream_limit_is_enforced(self):
        with self.assertRaisesRegex(ProcessRunnerError, "stdout output limit"):
            self.run_python(
                "import sys; sys.stdout.write('x' * 101)",
                max_stream_output_bytes=100,
            )

    def test_invalid_argument_vector_is_rejected_before_launch(self):
        with self.assertRaisesRegex(ProcessRunnerError, "argument vector"):
            run_bounded_process(
                "not-an-argv",
                cwd=self.root,
                environment=self.environment,
                timeout_seconds=1,
            )

    def test_timeout_terminates_the_process(self):
        with self.assertRaisesRegex(ProcessRunnerError, "timed out"):
            run_bounded_process(
                [sys.executable, "-c", "import time; time.sleep(2)"],
                cwd=self.root,
                environment=self.environment,
                timeout_seconds=0.1,
                max_total_output_bytes=1024,
            )

    def test_timeout_kills_descendant_that_keeps_output_pipe_open(self):
        marker = self.root / "orphan-survived"
        spawned = self.root / "orphan-spawned"
        child = (
            "import time; time.sleep(1.0); "
            f"open({str(marker)!r}, 'w').write('alive')"
        )
        parent = (
            "import subprocess,sys; "
            "subprocess.Popen([sys.executable, '-c', sys.argv[1]]); "
            "open(sys.argv[2], 'w').write('spawned')"
        )
        with self.assertRaisesRegex(ProcessRunnerError, "timed out"):
            run_bounded_process(
                [sys.executable, "-c", parent, child, str(spawned)],
                cwd=self.root,
                environment=self.environment,
                timeout_seconds=0.5,
                max_total_output_bytes=1024,
            )
        self.assertTrue(spawned.is_file(), "parent did not launch the descendant before timeout")
        time.sleep(1.2)
        self.assertFalse(marker.exists(), "descendant survived timeout cleanup")

    def test_successful_leader_does_not_leave_descendants_running(self):
        marker = self.root / "orphan-survived"
        spawned = self.root / "orphan-spawned"
        child = (
            "import time; time.sleep(0.5); "
            f"open({str(marker)!r}, 'w').write('alive')"
        )
        parent = (
            "import subprocess,sys; "
            "subprocess.Popen([sys.executable, '-c', sys.argv[1]], "
            "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
            "open(sys.argv[2], 'w').write('spawned')"
        )
        result = run_bounded_process(
            [sys.executable, "-c", parent, child, str(spawned)],
            cwd=self.root,
            environment=self.environment,
            timeout_seconds=3,
            max_total_output_bytes=1024,
        )
        self.assertEqual(result.returncode, 0)
        self.assertTrue(spawned.is_file(), "parent did not launch the descendant")
        time.sleep(0.8)
        self.assertFalse(marker.exists(), "descendant survived successful leader cleanup")


if __name__ == "__main__":
    unittest.main()
