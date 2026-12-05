"""Shared bounded native process execution for MCP Lab adapters."""
from __future__ import annotations

import math
import os
import selectors
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path


class BoundedProcessError(RuntimeError):
    """A native process could not complete within its resource boundary."""


@dataclass(frozen=True, slots=True)
class BoundedProcessResult:
    returncode: int
    stdout: str
    stderr: str


def _terminate_process_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, 0)
    except ProcessLookupError:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    if process.poll() is None:
        process.wait()


def run_bounded_process(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout_seconds: float,
    max_output_bytes_per_stream: int,
    max_total_output_bytes: int | None = None,
    label: str = "native process",
) -> BoundedProcessResult:
    """Run fixed argv with bounded time/output and terminate its complete process group."""
    if isinstance(argv, (str, bytes)) or not argv or any(
        not isinstance(item, str) or not item or "\x00" in item for item in argv
    ):
        raise BoundedProcessError(f"{label} requires a valid argument vector")
    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise BoundedProcessError(f"{label} timeout must be a positive finite number")
    if type(max_output_bytes_per_stream) is not int or max_output_bytes_per_stream < 1:
        raise BoundedProcessError(f"{label} output limit must be a positive integer")
    if max_total_output_bytes is not None and (
        type(max_total_output_bytes) is not int or max_total_output_bytes < 1
    ):
        raise BoundedProcessError(f"{label} total output limit must be a positive integer")

    if os.name != "posix":
        raise BoundedProcessError(
            f"{label} requires POSIX process-group support; "
            "Windows process-tree supervision is not implemented"
        )

    try:
        process = subprocess.Popen(
            list(argv), cwd=str(cwd), env=dict(env), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, close_fds=True,
            start_new_session=True, bufsize=0,
        )
    except OSError as exc:
        raise BoundedProcessError(f"{label} could not start: {type(exc).__name__}") from exc

    selector: selectors.BaseSelector | None = None
    streams = {"stdout": process.stdout, "stderr": process.stderr}
    output = {"stdout": bytearray(), "stderr": bytearray()}
    total_bytes = 0
    deadline = time.monotonic() + timeout_seconds
    try:
        selector = selectors.DefaultSelector()
        for name, stream in streams.items():
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, name)

        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise BoundedProcessError(
                    f"{label} timed out after {timeout_seconds:g}s (deadline exceeded)"
                )
            for key, _ in selector.select(remaining):
                name = key.data
                read_limit = min(65536, max_output_bytes_per_stream - len(output[name]) + 1)
                if max_total_output_bytes is not None:
                    read_limit = min(read_limit, max_total_output_bytes - total_bytes + 1)
                try:
                    chunk = os.read(key.fd, read_limit)
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(key.fileobj)
                    key.fileobj.close()
                    continue
                if len(output[name]) + len(chunk) > max_output_bytes_per_stream:
                    raise BoundedProcessError(f"{label} exceeded the {name} output limit")
                if (
                    max_total_output_bytes is not None
                    and total_bytes + len(chunk) > max_total_output_bytes
                ):
                    raise BoundedProcessError(f"{label} exceeded the total output limit")
                output[name].extend(chunk)
                total_bytes += len(chunk)

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise BoundedProcessError(
                    f"{label} timed out after {timeout_seconds:g}s (deadline exceeded)"
                )
        try:
            returncode = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            raise BoundedProcessError(
                    f"{label} timed out after {timeout_seconds:g}s (deadline exceeded)"
                ) from exc
        return BoundedProcessResult(
            returncode,
            output["stdout"].decode("utf-8", errors="replace"),
            output["stderr"].decode("utf-8", errors="replace"),
        )
    finally:
        if selector is not None:
            selector.close()
        for stream in streams.values():
            if stream is not None and not stream.closed:
                stream.close()
        _terminate_process_group(process)
