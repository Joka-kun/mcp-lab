"""Measure MCP Lab CLI and stdio request latency without mutating project state.

Run from a checkout after installing the project dependencies:
    python scripts/benchmarks/benchmark_core.py --iterations 20 --warmups 3
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Sequence

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

_REPEATED_CALLS = 5


def summarize(samples: Sequence[float]) -> dict[str, float | int]:
    """Return stable descriptive latency statistics using nearest-rank p95."""
    values = [float(sample) for sample in samples]
    if not values:
        raise ValueError("at least one sample is required")
    if any(not math.isfinite(value) or value < 0 for value in values):
        raise ValueError("latency samples must be finite and non-negative")

    ordered = sorted(values)
    p95_index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return {
        "count": len(ordered),
        "min_ms": round(ordered[0], 3),
        "median_ms": round(statistics.median(ordered), 3),
        "mean_ms": round(statistics.fmean(ordered), 3),
        "p95_ms": round(ordered[p95_index], 3),
        "max_ms": round(ordered[-1], 3),
    }


def _run_command(command: list[str], *, root: Path, environment: dict[str, str]) -> float:
    started = time.perf_counter()
    result = subprocess.run(
        command,
        cwd=root,
        env=environment,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    elapsed_ms = (time.perf_counter() - started) * 1000
    if result.returncode:
        detail = result.stderr.strip()[-2000:]
        raise RuntimeError(
            f"benchmark command failed ({result.returncode}): {' '.join(command)}\n{detail}"
        )
    return elapsed_ms


def _measure_command(
    command: list[str],
    *,
    root: Path,
    environment: dict[str, str],
    iterations: int,
    warmups: int,
) -> dict[str, object]:
    first_run = _run_command(command, root=root, environment=environment)
    for _ in range(warmups):
        _run_command(command, root=root, environment=environment)
    samples = [
        _run_command(command, root=root, environment=environment)
        for _ in range(iterations)
    ]
    return {
        "first_process_run_ms": round(first_run, 3),
        "steady_state": summarize(samples),
        "samples_ms": [round(sample, 3) for sample in samples],
    }


async def _mcp_sample(
    parameters: StdioServerParameters,
    *,
    timeout_seconds: float,
) -> dict[str, float]:
    total_started = time.perf_counter()
    timings: dict[str, float] = {}
    async with asyncio.timeout(timeout_seconds):
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write) as session:
                started = time.perf_counter()
                await session.initialize()
                timings["initialize"] = (time.perf_counter() - started) * 1000

                started = time.perf_counter()
                tools = await session.list_tools()
                timings["tools_list"] = (time.perf_counter() - started) * 1000
                tool_names = {tool.name for tool in tools.tools}
                required_tools = {"lab_status", "developer_components"}
                missing_tools = required_tools - tool_names
                if missing_tools:
                    raise RuntimeError(f"MCP server is missing benchmark tools: {sorted(missing_tools)}")

                for tool_name in ("lab_status", "developer_components"):
                    started = time.perf_counter()
                    result = await session.call_tool(tool_name, arguments={})
                    timings[f"{tool_name}_call"] = (time.perf_counter() - started) * 1000
                    if result.is_error:
                        raise RuntimeError(f"MCP {tool_name} tool returned an error")

                # Keep the original short-session metric comparable to older reports.
                timings["session_total"] = (time.perf_counter() - total_started) * 1000
                # The same client/process now measures warm calls without a new handshake.
                repeated = {"lab_status": [], "developer_components": []}
                for _ in range(_REPEATED_CALLS):
                    for tool_name, samples in repeated.items():
                        started = time.perf_counter()
                        result = await session.call_tool(tool_name, arguments={})
                        samples.append((time.perf_counter() - started) * 1000)
                        if result.is_error:
                            raise RuntimeError(f"MCP {tool_name} repeated tool call returned an error")
                for tool_name, samples in repeated.items():
                    timings[f"{tool_name}_reused_call_median"] = statistics.median(samples)
    return timings


async def _measure_mcp(
    parameters: StdioServerParameters,
    *,
    iterations: int,
    warmups: int,
    timeout_seconds: float,
) -> dict[str, object]:
    first = await _mcp_sample(parameters, timeout_seconds=timeout_seconds)
    for _ in range(warmups):
        await _mcp_sample(parameters, timeout_seconds=timeout_seconds)

    samples = [
        await _mcp_sample(parameters, timeout_seconds=timeout_seconds)
        for _ in range(iterations)
    ]
    measurements: dict[str, object] = {
        "first_session_ms": {key: round(value, 3) for key, value in first.items()},
        "steady_state": {},
    }
    steady: dict[str, object] = {}
    for key in first:
        values = [sample[key] for sample in samples]
        steady[key] = {
            **summarize(values),
            "samples_ms": [round(value, 3) for value in values],
        }
    measurements["steady_state"] = steady
    return measurements


async def _measure_concurrent_mcp(
    parameters: StdioServerParameters,
    *,
    sessions: int,
    timeout_seconds: float,
) -> dict[str, object]:
    """Run independent stdio clients against shared isolated benchmark state."""
    if sessions < 1:
        raise ValueError("sessions must be positive")
    started = time.perf_counter()
    async with asyncio.TaskGroup() as group:
        tasks = [
            group.create_task(_mcp_sample(parameters, timeout_seconds=timeout_seconds))
            for _ in range(sessions)
        ]
    elapsed = time.perf_counter() - started
    samples = [task.result() for task in tasks]
    return {
        "sessions": sessions,
        "completed": len(samples),
        "elapsed_ms": round(elapsed * 1000, 3),
        "sessions_per_second": round(sessions / elapsed, 3),
        "latency": {
            key: summarize([sample[key] for sample in samples])
            for key in samples[0]
        },
    }


def _git_revision(root: Path) -> str | None:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Benchmark MCP Lab CLI and MCP stdio latency.")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="MCP Lab checkout to benchmark (defaults to this script's repository)",
    )
    parser.add_argument("--iterations", type=int, default=20, help="measured samples per operation")
    parser.add_argument("--warmups", type=int, default=3, help="discarded warm-up samples")
    parser.add_argument("--timeout", type=float, default=30.0, help="timeout per MCP stdio session")
    parser.add_argument(
        "--concurrent-sessions", nargs="+", type=int, default=[],
        help="opt-in simultaneous stdio process counts (e.g. 1 5 10 20 50 100); "
             "run on an isolated host with sufficient RAM and PID budget",
    )
    parser.add_argument("--output", type=Path, help="also write the JSON report to this path")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.iterations < 1 or args.warmups < 0 or args.timeout <= 0:
        raise SystemExit("--iterations must be positive; --warmups non-negative; --timeout positive")

    if any(count < 1 for count in args.concurrent_sessions):
        raise SystemExit("--concurrent-sessions values must be positive")

    root = args.root.expanduser().resolve(strict=True)
    if not (root / "versions" / "components.lock.json").is_file():
        raise SystemExit(f"not an MCP Lab checkout: {root}")

    environment = os.environ.copy()
    environment["MCP_LAB_ROOT"] = str(root)
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(root / "src"), environment.get("PYTHONPATH", "")) if part
    )

    with tempfile.TemporaryDirectory(prefix="mcp-lab-benchmark-") as state_directory:
        environment["MCP_LAB_STATE_DIR"] = state_directory
        cli = [sys.executable, "-m", "mcp_lab.cli", "--root", str(root)]
        cli_measurements = {
            "artifact_import": _measure_command(
                [sys.executable, "-S", "-c", "import mcp_lab.artifacts"],
                root=root,
                environment=environment,
                iterations=args.iterations,
                warmups=args.warmups,
            ),
            "status_import": _measure_command(
                [sys.executable, "-S", "-c", "import mcp_lab.status"],
                root=root,
                environment=environment,
                iterations=args.iterations,
                warmups=args.warmups,
            ),
            "status": _measure_command(
                [*cli, "status"],
                root=root,
                environment=environment,
                iterations=args.iterations,
                warmups=args.warmups,
            ),
            "components_list": _measure_command(
                [*cli, "components", "list"],
                root=root,
                environment=environment,
                iterations=args.iterations,
                warmups=args.warmups,
            ),
        }

        parameters = StdioServerParameters(
            command=sys.executable,
            args=["-m", "mcp_lab.cli", "--root", str(root), "server", "run"],
            env=environment,
        )
        mcp_measurements = asyncio.run(
            _measure_mcp(
                parameters,
                iterations=args.iterations,
                warmups=args.warmups,
                timeout_seconds=args.timeout,
            )
        )

        concurrent_measurements = [
            asyncio.run(_measure_concurrent_mcp(
                parameters, sessions=count, timeout_seconds=args.timeout,
            ))
            for count in args.concurrent_sessions
        ]

    report = {
        "schema_version": 1,
        "revision": _git_revision(root),
        "environment": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "machine": platform.machine(),
            "iterations": args.iterations,
            "warmups": args.warmups,
            "mcp_repeated_calls_per_tool": _REPEATED_CALLS,
            "filesystem_cache": "not flushed; process startup is measured with normal OS caching",
        },
        "cli": cli_measurements,
        "mcp_stdio": mcp_measurements,
    }
    if args.concurrent_sessions:
        report["mcp_stdio_concurrent"] = concurrent_measurements
    rendered = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        output = args.output.expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
