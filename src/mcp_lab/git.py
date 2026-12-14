"""Bounded Git commands for explicitly selected local workspaces."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from mcp_lab._process import git_environment, run_bounded_process


def run_git(
    cwd: Path, home: Path, *args: str, environment: dict[str, str] | None = None,
    exact_text: bool = False, max_output_bytes: int = 65536,
) -> str:
    executable = shutil.which("git", path=os.defpath)
    if executable is None:
        raise ValueError("Git is required for local development runs")
    result = run_bounded_process(
        [executable, "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args],
        cwd=cwd,
        environment=git_environment(home) | (environment or {}),
        timeout_seconds=120,
        max_total_output_bytes=max_output_bytes,
        stdout_errors="strict" if exact_text else "replace",
    )
    if result.returncode:
        raise RuntimeError(f"Git {args[0]} failed: {result.stderr.strip()[:1000]}")
    if exact_text and (result.stdout_truncated or result.stderr_truncated):
        raise ValueError(f"Git {args[0]} returned incomplete exact output")
    return result.stdout if exact_text else result.stdout.removesuffix("\n")

