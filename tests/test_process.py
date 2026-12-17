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

    def test_group_reaping_preserves_leader_exit_status_during_poll_race(self):
        import subprocess
        from mcp_lab._process import _terminate_process_group

        if not hasattr(os, "waitid"):
            self.skipTest("waitid is required for deterministic race reproduction")
        source = (
            "import signal,sys; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print('ready', flush=True); sys.stdin.buffer.read(1); sys.exit(37)"
        )
        with subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", source],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            start_new_session=True,
        ) as process:
            try:
                self.assertEqual(process.stdout.readline(), b"ready\n")
                original_poll = process.poll
                race_exercised = False

                def poll_before_exit():
                    nonlocal race_exercised
                    value = original_poll()
                    if not race_exercised and value is None:
                        race_exercised = True
                        process.stdin.write(b"x")
                        process.stdin.flush()
                        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
                    return value

                with patch.object(process, "poll", side_effect=poll_before_exit):
                    _terminate_process_group(process)
                self.assertTrue(race_exercised)
                self.assertEqual(process.returncode, 37)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()

    def _assert_subreaper_reaps_descendant(self, child_source: str):
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        prctl = getattr(libc, "prctl", None)
        if prctl is None:
            self.skipTest("PR_SET_CHILD_SUBREAPER is Linux-specific")
        prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
        prctl.restype = ctypes.c_int
        previous = ctypes.c_int()
        if prctl(37, ctypes.addressof(previous), 0, 0, 0) != 0:
            self.skipTest("could not read child-subreaper state")
        if prctl(36, 1, 0, 0, 0) != 0:
            self.skipTest("could not enable child-subreaper state")

        identity = self.root / "orphan-identity"
        child = (
            "import os,pathlib,signal,sys,time; "
            + (child_source + "; " if child_source else "")
            + "pathlib.Path(sys.argv[1]).write_text(f'{os.getpid()} {os.getpgrp()}', encoding='ascii'); "
            "time.sleep(30)"
        )
        parent = "\n".join((
            "import os,subprocess,sys,time",
            "subprocess.Popen([sys.executable, '-I', '-S', '-c', sys.argv[1], sys.argv[2]],",
            "                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)",
            "deadline = time.monotonic() + 2",
            "while not os.path.exists(sys.argv[2]) and time.monotonic() < deadline:",
            "    time.sleep(0.01)",
            "if not os.path.exists(sys.argv[2]):",
            "    raise SystemExit('descendant did not start')",
        ))
        child_pid = 0
        try:
            result = run_bounded_process(
                [sys.executable, "-I", "-S", "-c", parent, child, str(identity)],
                cwd=self.root,
                environment=self.environment,
                timeout_seconds=3,
                max_total_output_bytes=1024,
            )
            self.assertEqual(result.returncode, 0)
            child_pid, group_id = map(int, identity.read_text(encoding="ascii").split())
            try:
                remaining, _ = os.waitpid(-group_id, os.WNOHANG)
            except ChildProcessError:
                remaining = -1
            self.assertEqual(remaining, -1, "terminated process group left an adopted child unreaped")
        finally:
            if identity.exists():
                try:
                    child_pid = int(identity.read_text(encoding="ascii").split()[0])
                except (ValueError, OSError):
                    child_pid = 0
            if child_pid:
                try:
                    still_running, _ = os.waitpid(child_pid, os.WNOHANG)
                except ChildProcessError:
                    pass
                else:
                    if still_running == 0:
                        try:
                            os.kill(child_pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        os.waitpid(child_pid, 0)
            prctl(36, previous.value, 0, 0, 0)

    def test_leader_exit_reaps_adopted_descendants_when_caller_is_subreaper(self):
        self._assert_subreaper_reaps_descendant("")

    def test_sigkill_fallback_reaps_adopted_descendants_when_caller_is_subreaper(self):
        self._assert_subreaper_reaps_descendant("signal.signal(signal.SIGTERM, signal.SIG_IGN)")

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

class StopPhaseBudgetTests(unittest.TestCase):
    """Regression tests for the separate stop-phase budget and the
    leader-exit-before-deadline ordering in run_bounded_process.

    Every timing target is an absolute wall-clock instant captured by the
    test before launch; each process waits until its target instant
    instead of sleeping a relative duration. Exit times therefore do not
    depend on interpreter start-up latency or sleep granularity, and the
    margins below are measured against the runner's own clocks.
    """

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.environment = os.environ.copy()

    def tearDown(self):
        self.temporary.cleanup()

    @staticmethod
    def _epoch(offset: float) -> float:
        return time.time() + offset

    def test_leader_exiting_near_timeout_is_not_misreported(self):
        # Timeout 3.0s; the leader exits at ~0.9*timeout = 2.7s. The runner
        # polls the leader every _LEADER_EXIT_POLL_SECONDS (0.05s), so exit
        # detection lands in [2.7, ~2.76]s, strictly before the 3.0s
        # deadline. The leader-exit check runs before the deadline check,
        # so the run must succeed instead of raising a false
        # ProcessRunnerError. Python start-up (~1.6s here) only delays the
        # leader's first instruction; the absolute target still dominates.
        timeout = 3.0
        exit_at = self._epoch(timeout * 0.9)
        marker = self.root / "descendant-finished"
        leader = (
            "import subprocess, sys, time\n"
            "subprocess.Popen(['sh', '-c', "
            f"'sleep 0.2; touch {marker}'])\n"
            "target = float(sys.argv[1])\n"
            "while time.time() < target:\n"
            "    time.sleep(0.02)\n"
            "print('done')\n"
        )
        result = run_bounded_process(
            [sys.executable, "-I", "-S", "-c", leader, repr(exit_at)],
            cwd=self.root,
            environment=self.environment,
            timeout_seconds=timeout,
            max_total_output_bytes=1024,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "done\n")
        self.assertTrue(marker.is_file(), "descendant never completed")

    def test_drain_after_leader_exit_uses_stop_phase_budget(self):
        # Command deadline 3.0s. The leader exits at 2.5s; a descendant
        # holding the inherited stdout pipe ignores SIGTERM and exits at
        # 3.3s -- past the command deadline but far inside the 5.0s
        # _STOP_PHASE_SECONDS. The post-leader drain must therefore wait
        # under the separate stop budget instead of raising the leader's
        # timeout. The marker proves the descendant outlived the deadline
        # while the drain was still waiting on its pipe.
        timeout = 3.0
        leader_exit_at = self._epoch(2.5)
        descendant_exit_ns = int(self._epoch(3.3) * 1_000_000_000)
        marker = self.root / "descendant-finished"
        descendant = (
            "trap '' TERM\n"
            f"end={descendant_exit_ns}\n"
            'while [ "$(date +%s%N)" -lt "$end" ]; do sleep 0.05; done\n'
            f"touch {marker}\n"
        )
        leader = (
            "import subprocess, sys, time\n"
            "subprocess.Popen(['sh', '-c', sys.argv[1]])\n"
            "target = float(sys.argv[2])\n"
            "while time.time() < target:\n"
            "    time.sleep(0.02)\n"
            "print('leader-done')\n"
        )
        result = run_bounded_process(
            [sys.executable, "-I", "-S", "-c", leader, descendant,
             repr(leader_exit_at)],
            cwd=self.root,
            environment=self.environment,
            timeout_seconds=timeout,
            max_total_output_bytes=1024,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "leader-done\n")
        self.assertTrue(
            marker.is_file(),
            "descendant was killed before the stop-phase drain could finish",
        )

    def test_deadline_still_fires_when_leader_outlives_timeout(self):
        # The leader sleeps 10s, far beyond the 0.5s timeout, so the
        # leader-exit branch can never preempt the deadline check: the
        # command timeout must still fire with kind="timeout".
        with self.assertRaises(ProcessRunnerError) as error:
            run_bounded_process(
                [sys.executable, "-I", "-S", "-c", "import time; time.sleep(10)"],
                cwd=self.root,
                environment=self.environment,
                timeout_seconds=0.5,
                max_total_output_bytes=1024,
            )
        self.assertEqual(error.exception.kind, "timeout")
        self.assertIn("timed out", str(error.exception))
