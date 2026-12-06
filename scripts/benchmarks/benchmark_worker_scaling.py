#!/usr/bin/env python3
"""Measure coordinator worker scaling on the target host.

Creates a disposable git workspace, a candidate patch and N queued Docker
runs per slot count, then drives the real coordinator (work_queue) with
explicit slot counts and reports wall time and throughput. Requires a
local Docker Engine and the worker image named by MCP_LAB_IMAGE.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

PATCH = """diff --git a/value.txt b/value.txt
--- a/value.txt
+++ b/value.txt
@@ -1 +1 @@
-before
+after
"""

CHECK = [
    "/usr/local/bin/python", "-c",
    "from pathlib import Path; assert Path('value.txt').read_text() == 'after\\n'",
]


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True, timeout=30).strip()


def measure(jobs: int, runs: int, image: str, root: Path) -> dict:
    # A fresh disposable state and workspace per measurement.
    state = root / f"state-{jobs}"
    os.environ["MCP_LAB_STATE_DIR"] = str(state)
    repo = root / f"repo-{jobs}"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "value.txt").write_text("before\n")
    git(repo, "add", "value.txt")
    git(repo, "-c", "user.name=Benchmark", "-c", "user.email=bench@example.invalid",
        "commit", "-qm", "base")
    patch = root / f"candidate-{jobs}.patch"
    patch.write_text(PATCH)

    from mcp_lab.orchestrator import start_run, work_queue
    from mcp_lab.state import register_workspace

    workspace = register_workspace(f"bench-{jobs}", repo).id
    for index in range(runs):
        start_run(
            workspace, f"Benchmark run {index}", CHECK,
            worker_image=image, queue=True, patch=patch,
            request_key=f"bench-{jobs}-{index}",
        )
    started = time.perf_counter()
    failures = work_queue(once=True, jobs=jobs)
    wall = time.perf_counter() - started
    return {
        "jobs": jobs,
        "runs": runs,
        "failures": failures,
        "wall_seconds": round(wall, 3),
        "throughput_runs_per_second": round(runs / wall, 3) if wall > 0 else None,
        "seconds_per_run_amortised": round(wall / runs, 3) if wall > 0 else None,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark coordinator worker scaling.")
    parser.add_argument("--runs", type=int, default=8, help="queued runs per slot count")
    parser.add_argument("--jobs", nargs="*", type=int, default=[1, 2, 4, 8],
                        help="slot counts to measure")
    parser.add_argument("--image", default=os.environ.get("MCP_LAB_IMAGE", ""),
                        help="worker image reference (default: MCP_LAB_IMAGE)")
    parser.add_argument("--output", type=Path, help="also write the JSON report here")
    args = parser.parse_args(argv)
    if not args.image:
        raise SystemExit("set MCP_LAB_IMAGE or pass --image")
    if shutil.which("docker") is None:
        raise SystemExit("Docker CLI is required for isolated execution")
    results = []
    with tempfile.TemporaryDirectory(prefix="mcplab-scaling-") as temporary:
        root = Path(temporary)
        for jobs in args.jobs:
            results.append(measure(jobs, args.runs, args.image, root))
            print(json.dumps(results[-1]), flush=True)
    report = {"schema_version": 1, "image": args.image, "measurements": results}
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        args.output.write_text(text + "\n")
    print(text)
    return 0 if all(item["failures"] == 0 for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())