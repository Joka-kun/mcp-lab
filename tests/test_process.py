from __future__ import annotations

import os
import signal
from unittest.mock import Mock, patch
from pathlib import Path
import sys
import tempfile
import time
import unittest

from mcp_lab._process import ProcessRunnerError, git_environment, run_bounded_process


class BoundedProcessRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.environment = os.environ.copy()

    def tearDown(self):
        self.temporary.cleanup()

    def run_python(self, source: str, **limits):
        return run_bounded_process(
            [sys.executable, "-I", "-S", "-c", source],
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

    def test_nonzero_exit_is_returned_with_native_output(self):
        result = self.run_python(
            "import sys; print('failure', file=sys.stderr); sys.exit(7)",
            max_total_output_bytes=1024,
        )
        self.assertEqual(result.returncode, 7)
        self.assertEqual(result.stderr, "failure\n")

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

    def test_large_stdin_and_simultaneous_output_are_drained_without_deadlock(self):
        size = 200_000
        source = (
            "import sys; sys.stdout.buffer.write(b'o' * 200000); "
            "sys.stderr.buffer.write(b'e' * 200000); "
            "data = sys.stdin.buffer.read(); "
            "sys.stdout.buffer.write(str(len(data)).encode())"
        )
        result = self.run_python(
            source,
            input=b"i" * size,
            max_total_output_bytes=400_010,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(len(result.stdout), size + len(str(size)))
        self.assertEqual(len(result.stderr), size)

    def test_stdin_can_remain_open_for_remote_cancellation(self):
        for data in (b"", b"x"):
            for keep in (False, True):
                with self.subTest(data=data, keep=keep):
                    result = self.run_python(
                        "import sys, select; "
                        f"sys.stdin.buffer.read({len(data)}); "
                        "print(bool(select.select([sys.stdin], [], [], 0.1)[0]))",
                        input=data, keep_stdin_open=keep, max_total_output_bytes=32,
                    )
                    self.assertEqual(result.returncode, 0)
                    self.assertEqual(result.stdout.strip(), str(not keep))

    def test_blocked_stdin_writer_obeys_process_deadline(self):
        with self.assertRaisesRegex(ProcessRunnerError, "timed out"):
            run_bounded_process(
                [sys.executable, "-I", "-S", "-c", "import time; time.sleep(5)"],
                cwd=self.root,
                environment=self.environment,
                timeout_seconds=0.1,
                input=b"x" * 2_000_000,
                max_total_output_bytes=1024,
            )

    def test_tail_capture_keeps_bounded_marked_tail(self):
        result = self.run_python(
            "import sys; sys.stdout.write('x' * 1000)",
            max_stream_output_bytes=40,
            capture_tail=True,
        )
        self.assertEqual(result.returncode, 0)
        self.assertLessEqual(len(result.stdout.encode()), 40)
        self.assertTrue(result.stdout.startswith("[... output truncated ...]"))
        self.assertTrue(result.stdout.endswith("x" * (40 - len("[... output truncated ...]\\n"))))
        self.assertTrue(result.stdout_truncated)
        self.assertFalse(result.stderr_truncated)

    def test_timeout_is_enforced(self):
        with self.assertRaisesRegex(ProcessRunnerError, "timed out"):
            run_bounded_process(
                [sys.executable, "-I", "-S", "-c", "import time; time.sleep(5)"],
                cwd=self.root,
                environment=self.environment,
                timeout_seconds=0.1,
                max_total_output_bytes=1024,
            )

    def test_shutdown_reaps_leader_before_testing_group_existence(self):
        from mcp_lab._process import _terminate_process_group

        process = Mock(pid=1234)
        process.poll.return_value = 0
        signals = []

        def killpg(_pid, sig):
            signals.append(sig)
            if sig == 0 and process.poll.called:
                raise ProcessLookupError

        with patch("mcp_lab._process.os.killpg", side_effect=killpg), \
             patch("mcp_lab._process.time.monotonic", side_effect=[0, 2]):
            _terminate_process_group(process)
        self.assertNotIn(signal.SIGKILL, signals)
        process.wait.assert_called_once()

    def test_output_budget_is_required(self):
        with self.assertRaisesRegex(ProcessRunnerError, "at least one output limit"):
            self.run_python("print('bounded')")

    def test_invalid_argument_vector_is_rejected_before_launch(self):
        for argv in ("not-an-argv", [], [""]):
            with self.subTest(argv=argv), self.assertRaisesRegex(
                ProcessRunnerError, "argument vector"
            ):
                run_bounded_process(
                    argv,
                    cwd=self.root,
                    environment=self.environment,
                    timeout_seconds=1,
                    max_total_output_bytes=1024,
                )

    def test_invalid_timeout_is_rejected_before_launch(self):
        for timeout in (True, 0, -1, float("nan"), float("inf"), 10**1000, -10**1000):
            with self.subTest(timeout=timeout), patch("mcp_lab._process.subprocess.Popen") as launch:
                with self.assertRaises(ProcessRunnerError) as error:
                    run_bounded_process(
                        [sys.executable, "-c", "pass"], cwd=self.root,
                        environment=self.environment, timeout_seconds=timeout,
                        max_total_output_bytes=1024,
                    )
                self.assertEqual(error.exception.kind, "invalid")
                launch.assert_not_called()

    def test_git_environment_preserves_complete_scoped_configuration(self):
        settings = {
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "safe.directory",
            "GIT_CONFIG_VALUE_0": "/repo/one",
            "GIT_CONFIG_KEY_1": "safe.directory",
            "GIT_CONFIG_VALUE_1": "/repo/two",
        }
        with patch.dict(os.environ, settings, clear=True):
            result = git_environment(self.root)
        self.assertEqual({key: result[key] for key in settings}, settings)

    def test_git_environment_rejects_impossible_count_before_iteration(self):
        with patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1000000000"}, clear=True):
            with patch("mcp_lab._process.range", create=True) as iterate:
                with self.assertRaises(ProcessRunnerError) as error:
                    git_environment(self.root)
                self.assertEqual(error.exception.kind, "invalid")
                iterate.assert_not_called()

    def test_invalid_environment_is_rejected_before_launch(self):
        for environment in (None, {"BAD=KEY": "value"}, {"KEY": "bad\x00value"}):
            with self.subTest(environment=environment), self.assertRaisesRegex(
                ProcessRunnerError, "environment"
            ):
                run_bounded_process(
                    [sys.executable, "-I", "-S", "-c", "pass"],
                    cwd=self.root,
                    environment=environment,
                    timeout_seconds=1,
                    max_total_output_bytes=1024,
                )

    def test_successful_leader_does_not_leave_descendants_running(self):
        marker = self.root / "orphan-survived"
        spawned = self.root / "orphan-spawned"
        child = (
            "import time; time.sleep(0.5); "
            f"open({str(marker)!r}, 'w').write('alive')"
        )
        parent = (
            "import subprocess,sys; "
            "subprocess.Popen([sys.executable, '-I', '-S', '-c', sys.argv[1]], "
            "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
            "open(sys.argv[2], 'w').write('spawned')"
        )
        result = run_bounded_process(
            [sys.executable, "-I", "-S", "-c", parent, child, str(spawned)],
            cwd=self.root,
            environment=self.environment,
            timeout_seconds=3,
            max_total_output_bytes=1024,
        )
        self.assertEqual(result.returncode, 0)
        self.assertTrue(spawned.is_file(), "parent did not launch the descendant")
        time.sleep(0.8)
        self.assertFalse(marker.exists(), "descendant survived successful leader cleanup")

    def test_leader_exit_terminates_descendant_that_inherits_output_pipes(self):
        marker = self.root / "orphan-inherited-pipes"
        child = (
            "import sys,time; time.sleep(1.0); "
            "open(sys.argv[1], 'w').write('alive')"
        )
        parent = (
            "import subprocess,sys; "
            "subprocess.Popen([sys.executable, '-I', '-S', '-c', sys.argv[1], sys.argv[2]]); "
            "print('leader-output')"
        )
        result = run_bounded_process(
            [sys.executable, "-I", "-S", "-c", parent, child, str(marker)],
            cwd=self.root,
            environment=self.environment,
            timeout_seconds=3,
            max_total_output_bytes=1024,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "leader-output\n")
        self.assertFalse(marker.exists(), "descendant kept inherited output pipes open after leader exit")

    def test_descendants_receive_graceful_shutdown_after_leader_exits(self):
        marker = self.root / "descendant-shutdown"
        ready = self.root / "descendant-ready"
        child = "\n".join((
            "import signal, time",
            "from pathlib import Path",
            "def stop(_signum, _frame):",
            "    Path(__MARKER__).write_text('graceful', encoding='utf-8')",
            "    raise SystemExit(0)",
            "signal.signal(signal.SIGTERM, stop)",
            "Path(__READY__).write_text('ready', encoding='utf-8')",
            "time.sleep(30)",
        ))
        child = child.replace("__MARKER__", repr(str(marker)))
        child = child.replace("__READY__", repr(str(ready)))
        parent = "\n".join((
            "import os, subprocess, sys, time",
            "subprocess.Popen([sys.executable, '-I', '-S', '-c', sys.argv[1]],",
            "                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)",
            "deadline = time.monotonic() + 2",
            "while not os.path.exists(sys.argv[2]) and time.monotonic() < deadline:",
            "    time.sleep(0.01)",
            "if not os.path.exists(sys.argv[2]):",
            "    raise SystemExit('descendant did not become ready')",
        ))
        result = run_bounded_process(
            [sys.executable, "-I", "-S", "-c", parent, child, str(ready)],
            cwd=self.root,
            environment=self.environment,
            timeout_seconds=3,
            max_total_output_bytes=1024,
        )
        self.assertEqual(result.returncode, 0)
        self.assertTrue(ready.is_file(), "descendant did not install its shutdown handler")
        self.assertEqual(
            marker.read_text(encoding="utf-8"),
            "graceful",
            "descendant was killed before its SIGTERM handler could finish",
        )


if __name__ == "__main__":
    unittest.main()
