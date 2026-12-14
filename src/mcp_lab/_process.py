"""Shared bounded process supervision for trusted upstream CLI adapters."""
from __future__ import annotations

import os
import selectors
import signal
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

_LEADER_EXIT_POLL_SECONDS = 0.05
# Once the leader exits and the process group is stopped, draining the
# leader's buffered output gets its own bounded budget instead of the
# command deadline, so a slow group teardown cannot be misreported as a
# command timeout under load.
_STOP_PHASE_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class ProcessResult:
    """Captured result of one bounded native process."""

    returncode: int
    stdout: str
    stderr: str
    stdout_truncated: bool = False
    stderr_truncated: bool = False


class ProcessRunnerError(RuntimeError):
    """A native process could not be started or exceeded its execution bounds."""

    def __init__(self, message: str, *, kind: str) -> None:
        super().__init__(message)
        self.kind = kind


def _safe_directory_environment() -> dict[str, str]:
    """Targeted ``safe.directory`` settings declared in the process environment.

    A deployment whose workspace repositories are owned by a different user than
    the Core/broker declares ``GIT_CONFIG_COUNT``/``GIT_CONFIG_KEY_N``/
    ``GIT_CONFIG_VALUE_N`` so Git does not refuse the workspaces as dubious.
    These settings are preserved here because the isolated Git environment
    below otherwise drops them. ``GIT_CONFIG_VALUE_N`` pins exact paths, never
    a blanket wildcard, so the exception stays scoped to the declared workspaces.
    """
    count = os.environ.get("GIT_CONFIG_COUNT")
    if count is None:
        return {}
    try:
        limit = int(count)
    except ValueError:
        return {}
    # Each entry requires two distinct environment variables. Reject an
    # impossible count before iterating or forwarding it to Git.
    if limit > (len(os.environ) - 1) // 2:
        raise ProcessRunnerError("Git configuration count exceeds available environment entries", kind="invalid")
    settings: dict[str, str] = {"GIT_CONFIG_COUNT": count}
    for index in range(max(0, limit)):
        key = os.environ.get(f"GIT_CONFIG_KEY_{index}")
        value = os.environ.get(f"GIT_CONFIG_VALUE_{index}")
        if key is not None:
            settings[f"GIT_CONFIG_KEY_{index}"] = key
        if value is not None:
            settings[f"GIT_CONFIG_VALUE_{index}"] = value
    return settings


def git_environment(home: Path) -> dict[str, str]:
    """Build the minimal isolated host environment used by local Git commands.

    Targeted ``safe.directory`` settings from the process environment are
    preserved so Git can operate on workspaces owned by a different user than
    the Core, without weakening the rest of the isolation.

    ``GIT_CONFIG_GLOBAL`` is respected when a deployment sets it: a local
    ``git fetch`` spawns ``git-upload-pack``, which does not inherit the
    ``GIT_CONFIG_COUNT`` environment variables, so a global config file
    carrying the same targeted ``safe.directory`` entries is what reaches that
    helper. The system config stays disabled (``GIT_CONFIG_NOSYSTEM=1``).
    """
    environment = {
        "PATH": os.defpath,
        "HOME": str(home),
        "TMPDIR": str(home),
        "LC_ALL": "C.UTF-8",
        "GIT_ALLOW_PROTOCOL": "file",
        "GIT_CONFIG_GLOBAL": os.environ.get("GIT_CONFIG_GLOBAL", os.devnull),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    environment.update(_safe_directory_environment())
    return environment


def _reap_leader(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    process.wait()


def _reap_process_group_children(process_group_id: int) -> None:
    """Reap adopted descendants from one isolated process group, when possible."""
    while True:
        try:
            child_pid, _ = os.waitpid(-process_group_id, os.WNOHANG)
        except InterruptedError:
            continue
        except ChildProcessError:
            return
        if child_pid == 0:
            return


def _terminate_process_group(process: subprocess.Popen[bytes]) -> None:
    """Allow the complete group a bounded SIGTERM grace period, then reap it."""
    process_group_id = process.pid
    try:
        os.killpg(process_group_id, signal.SIGTERM)
    except ProcessLookupError:
        _reap_leader(process)
        _reap_process_group_children(process_group_id)
        return

    deadline = time.monotonic() + 1.0
    while True:
        # Reap the leader and any descendants adopted by this process (for
        # example, when the runner is PID 1 in a container).
        if process.poll() is not None:
            _reap_process_group_children(process_group_id)
        try:
            os.killpg(process_group_id, 0)
        except ProcessLookupError:
            break

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            try:
                os.killpg(process_group_id, signal.SIGKILL)
            except ProcessLookupError:
                pass
            break
        time.sleep(min(0.01, remaining))

    _reap_leader(process)
    # Reap descendants that became children only after the group leader exited.
    # This second window is bounded so a stuck process cannot hang shutdown.
    reap_deadline = time.monotonic() + 1.0
    while True:
        _reap_process_group_children(process_group_id)
        try:
            os.killpg(process_group_id, 0)
        except ProcessLookupError:
            break
        remaining = reap_deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.01, remaining))



def run_bounded_process(
    argv: Sequence[str],
    *,
    cwd: Path,
    environment: Mapping[str, str],
    timeout_seconds: float,
    max_total_output_bytes: int | None = None,
    max_stream_output_bytes: int | None = None,
    input: bytes | None = None,
    capture_tail: bool = False,
    stdout_errors: str = "replace",
    cancel_fd: int | None = None,
    keep_stdin_open: bool = False,
) -> ProcessResult:
    """Run fixed argv without a shell, draining both pipes under strict bounds.

    The caller owns argument construction, workspace validation, environment
    policy, domain-specific error mapping and the chosen output limits.
    With capture_tail the per-stream bound limits retention only. A total
    output limit, if set, still terminates the process on overflow.
    A framed protocol can keep stdin open after input to signal cancellation
    through EOF when this runner closes the pipe.
    """
    if isinstance(argv, (str, bytes)) or not isinstance(argv, Sequence):
        raise ProcessRunnerError("invalid process argument vector", kind="invalid")
    arguments = tuple(argv)
    if not arguments or not arguments[0] or any(
        not isinstance(argument, str) or "\x00" in argument for argument in arguments
    ):
        raise ProcessRunnerError("invalid process argument vector", kind="invalid")
    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not 0 < timeout_seconds <= sys.float_info.max
    ):
        raise ProcessRunnerError("timeout must be positive and finite", kind="invalid")
    if not isinstance(environment, Mapping) or any(
        not isinstance(key, str)
        or not key
        or "=" in key
        or "\x00" in key
        or not isinstance(value, str)
        or "\x00" in value
        for key, value in environment.items()
    ):
        raise ProcessRunnerError("environment must map strings to strings", kind="invalid")
    for name, limit in (
        ("total output", max_total_output_bytes),
        ("per-stream output", max_stream_output_bytes),
    ):
        if limit is not None and (type(limit) is not int or limit <= 0):
            raise ProcessRunnerError(f"{name} limit must be a positive integer", kind="invalid")
    if max_total_output_bytes is None and max_stream_output_bytes is None:
        raise ProcessRunnerError("at least one output limit is required", kind="invalid")
    if input is not None and not isinstance(input, bytes):
        raise ProcessRunnerError("input must be bytes when provided", kind="invalid")
    if not isinstance(keep_stdin_open, bool):
        raise ProcessRunnerError("keep_stdin_open must be a boolean", kind="invalid")
    if keep_stdin_open and input is None:
        raise ProcessRunnerError("keep_stdin_open requires input", kind="invalid")
    if not isinstance(capture_tail, bool):
        raise ProcessRunnerError("capture_tail must be a boolean", kind="invalid")
    if capture_tail and max_stream_output_bytes is None:
        raise ProcessRunnerError("tail capture requires a per-stream output limit", kind="invalid")

    selector = selectors.DefaultSelector()
    try:
        process = subprocess.Popen(
            list(arguments),
            cwd=cwd,
            env=dict(environment),
            stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            close_fds=True,
            start_new_session=True,
            bufsize=0,
        )
    except OSError as exc:
        selector.close()
        raise ProcessRunnerError(
            f"could not start process ({type(exc).__name__})",
            kind="start",
        ) from exc
    except BaseException:
        selector.close()
        raise

    streams = {"stdout": process.stdout, "stderr": process.stderr}
    output = {"stdout": bytearray(), "stderr": bytearray()}
    truncated = {"stdout": False, "stderr": False}
    total_bytes = 0
    deadline = time.monotonic() + timeout_seconds
    group_terminated = False
    stop_deadline: float | None = None

    try:
        for name, stream in streams.items():
            if stream is None:
                raise ProcessRunnerError("process output pipe was not created", kind="pipe")
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, name)

        input_offset = 0
        if input is not None:
            if process.stdin is None:
                raise ProcessRunnerError("process input pipe was not created", kind="pipe")
            os.set_blocking(process.stdin.fileno(), False)
            if input:
                selector.register(process.stdin, selectors.EVENT_WRITE, "stdin")
            elif not keep_stdin_open:
                process.stdin.close()

        # A one-shot socket peer closes its write side to cancel, even
        # while stdin is blocked or both output pipes are already closed.
        if cancel_fd is not None:
            selector.register(cancel_fd, selectors.EVENT_READ, "cancel")
        while selector.get_map():
            if cancel_fd is not None and len(selector.get_map()) == 1 and process.poll() is not None:
                break
            # Detect leader exit before the deadline check so a leader that
            # exits at the deadline boundary is not misreported as a timeout.
            if not group_terminated and process.poll() is not None:
                _terminate_process_group(process)
                group_terminated = True
                stop_deadline = time.monotonic() + _STOP_PHASE_SECONDS
                continue
            # The command deadline bounds the leader's lifetime; after the
            # group is stopped, draining uses the separate stop-phase budget.
            effective_deadline = stop_deadline if stop_deadline is not None else deadline
            remaining = effective_deadline - time.monotonic()
            if remaining <= 0:
                raise ProcessRunnerError(
                    f"timed out after {timeout_seconds:g}s",
                    kind="timeout",
                )

            for key, _ in selector.select(min(remaining, _LEADER_EXIT_POLL_SECONDS)):
                name = key.data
                if name == "cancel":
                    raise ProcessRunnerError("peer disconnected", kind="cancelled")
                if name == "stdin":
                    assert input is not None
                    try:
                        written = os.write(key.fd, memoryview(input)[input_offset:input_offset + 65536])
                    except BlockingIOError:
                        continue
                    except BrokenPipeError:
                        written = 0
                    input_offset += written
                    if not written or input_offset >= len(input):
                        selector.unregister(key.fileobj)
                        if not keep_stdin_open or not written:
                            key.fileobj.close()
                    continue
                remaining_limits = []
                if max_total_output_bytes is not None:
                    remaining_limits.append(max_total_output_bytes - total_bytes)
                if max_stream_output_bytes is not None and not capture_tail:
                    remaining_limits.append(max_stream_output_bytes - len(output[name]))
                read_size = min(65536, min(remaining_limits) + 1) if remaining_limits else 65536

                try:
                    chunk = os.read(key.fd, read_size)
                except BlockingIOError:
                    continue

                if not chunk:
                    selector.unregister(key.fileobj)
                    key.fileobj.close()
                    continue

                total_bytes += len(chunk)
                if max_total_output_bytes is not None and total_bytes > max_total_output_bytes:
                    raise ProcessRunnerError("total output limit exceeded", kind="output_limit")
                output[name].extend(chunk)
                if max_stream_output_bytes is not None and len(output[name]) > max_stream_output_bytes:
                    if not capture_tail:
                        raise ProcessRunnerError(f"{name} output limit exceeded", kind="output_limit")
                    truncated[name] = True
                    del output[name][:-max_stream_output_bytes]

        if group_terminated:
            # The leader exited and the group is stopped; reaping the leader
            # is immediate and the drain is bounded by the stop phase.
            remaining = max(0.0, (stop_deadline or deadline) - time.monotonic())
        else:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProcessRunnerError(
                    f"timed out after {timeout_seconds:g}s",
                    kind="timeout",
                )
        try:
            returncode = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            raise ProcessRunnerError(
                f"timed out after {timeout_seconds:g}s",
                kind="timeout",
            ) from exc
    finally:
        for stream in (*streams.values(), process.stdin):
            if stream is not None and not stream.closed:
                stream.close()
        selector.close()
        if not group_terminated:
            _terminate_process_group(process)

    if capture_tail:
        assert max_stream_output_bytes is not None
        marker = b"[... output truncated ...]\n"[:max_stream_output_bytes]
        for name, data in output.items():
            if truncated[name]:
                data[:len(marker)] = marker

    return ProcessResult(
        returncode=returncode,
        stdout=output["stdout"].decode("utf-8", errors=stdout_errors),
        stderr=output["stderr"].decode("utf-8", errors="replace"),
        stdout_truncated=truncated["stdout"],
        stderr_truncated=truncated["stderr"],
    )
