#!/usr/bin/env python3
"""Measure coordinator worker scaling and adaptive resource management.

All scenarios drive the real coordinator (``work_queue``) and real Docker
worker runs on the target host; accounting of completed runs is taken from
the SQLite execution store, never from the coordinator exit code alone.

Scenarios:
- ``slots``: fixed desired-maximum throughput baseline (1/2/4/8 by default).
- ``adaptive``: capacity growth, shrink, full exhaustion and recovery while
  the coordinator runs, with per-phase concurrency observed from the store
  and host CPU/memory sampled during the run.
- ``recovery``: a coordinator killed mid-run is recovered by the next scan.
- ``claiming``: concurrent duplicate submissions return one idempotent run.
- ``projects``: multiple workspaces with heterogeneous task durations.
- ``beads_claims``: concurrent real-task claiming through the developer
  services; a contested shared task converges on one run with one winner.
- ``budgets``: heterogeneous per-run CPU and memory budgets under one
  coordinator; every run still completes and admission respects budgets.
- ``clients``: concurrent MCP stdio session scaling (1..32 by default).

Requires a local Docker Engine and the worker image named by MCP_LAB_IMAGE.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

PATCH = """diff --git a/value.txt b/value.txt
--- a/value.txt
+++ b/value.txt
@@ -1 +1 @@
-before
+after
"""


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True, timeout=30).strip()


def make_workspace(root: Path, name: str) -> tuple[str, Path]:
    """Create a disposable git workspace and its candidate patch."""
    from mcp_lab.state import register_workspace

    repo = root / name
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "value.txt").write_text("before\n")
    git(repo, "add", "value.txt")
    git(repo, "-c", "user.name=Benchmark", "-c", "user.email=bench@example.invalid",
        "commit", "-qm", "base")
    patch = root / f"{name}.patch"
    patch.write_text(PATCH)
    return register_workspace(name, repo).id, patch


def check_argv(seconds: int) -> list[str]:
    return [
        "/usr/local/bin/python", "-c",
        f"import time; time.sleep({seconds})",
    ]


def store_counts(state: Path) -> dict[str, int]:
    """Status counts from the execution store — the accounting source."""
    counts: dict[str, int] = {}
    database = sqlite3.connect(state / "state.sqlite3")
    try:
        for status, total in database.execute(
            "SELECT status, COUNT(*) FROM workflow_runs GROUP BY status"
        ):
            counts[status] = total
    finally:
        database.close()
    return counts


def verified_count(state: Path) -> int:
    return store_counts(state).get("verified", 0)


class ResourceSampler(threading.Thread):
    """Sample host CPU utilisation and available memory during a scenario."""

    def __init__(self, interval: float = 0.5):
        super().__init__(daemon=True)
        self._interval = interval
        self._stop_event = threading.Event()
        self.samples: list[dict[str, float]] = []

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        previous = _read_proc_stat()
        while not self._stop_event.is_set():
            time.sleep(self._interval)
            current = _read_proc_stat()
            if current is None or previous is None:
                continue
            busy_delta = (current["busy"] - previous["busy"]) / max(
                1, current["busy"] + current["idle"] - previous["busy"] - previous["idle"]
            )
            self.samples.append({"cpu_fraction": round(busy_delta, 4), "mem_available_mb": current["mem_available_mb"]})
            previous = current



def _read_proc_stat() -> dict[str, float] | None:
    try:
        with open("/proc/stat", encoding="ascii") as handle:
            fields = [int(value) for value in handle.readline().split()[1:]]
        with open("/proc/meminfo", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    mem_available_mb = int(line.split()[1]) / 1024
                    break
            else:
                return None
        # user nice system idle iowait irq softirq steal
        busy = sum(fields[:3]) + sum(fields[5:8]) if len(fields) > 7 else sum(fields[:3])
        idle = (fields[3] + fields[4]) if len(fields) > 4 else 0
        return {"busy": float(busy), "idle": float(idle), "mem_available_mb": mem_available_mb}
    except (OSError, ValueError, IndexError):
        return None


def measure(jobs: int, runs: int, image: str, root: Path) -> dict:
    """Fixed desired-maximum baseline: N slots, N queued runs."""
    from mcp_lab.orchestrator import start_run, work_queue

    state = root / f"state-{jobs}"
    os.environ["MCP_LAB_STATE_DIR"] = str(state)
    workspace, patch = make_workspace(root, f"repo-{jobs}")
    for index in range(runs):
        start_run(
            workspace, f"Benchmark run {index}", check_argv(1),
            worker_image=image, queue=True, patch=patch,
            request_key=f"bench-{jobs}-{index}",
        )
    started = time.perf_counter()
    failures = work_queue(once=True, jobs=jobs)
    wall = time.perf_counter() - started
    verified = verified_count(state)
    return {
        "scenario": "slots", "jobs": jobs, "runs": runs, "failures": failures,
        "verified": verified, "accounting_ok": verified == runs,
        "wall_seconds": round(wall, 3),
        "throughput_runs_per_second": round(runs / wall, 3) if wall > 0 else None,
        "seconds_per_run_amortised": round(wall / runs, 3) if wall > 0 else None,
    }


def measure_adaptive(runs: int, image: str, root: Path) -> dict:
    """Capacity growth, shrink, exhaustion and recovery under a live coordinator."""
    from mcp_lab.orchestrator import start_run, work_queue
    from mcp_lab.resources import ResourceReport

    state = root / "state-adaptive"
    os.environ["MCP_LAB_STATE_DIR"] = str(state)
    control = root / "capacity.json"
    control.write_text(json.dumps({"cpu_slots": 2}))

    def probe() -> ResourceReport:
        slots = json.loads(control.read_text(encoding="utf-8"))["cpu_slots"]
        budget = slots * 512 * 1024 * 1024
        return ResourceReport(cpu_slots=slots, memory_bytes=budget, disk_bytes=budget)

    workspace, patch = make_workspace(root, "repo-adaptive")
    durations = [2, 4, 8]
    for index in range(runs):
        start_run(
            workspace, f"Adaptive run {index}", check_argv(durations[index % 3]),
            worker_image=image, queue=True, patch=patch,
            request_key=f"adaptive-{index}",
        )

    phases = [
        ("baseline-2", 2, 10.0),
        ("grow-8", 8, 10.0),
        ("shrink-1", 1, 10.0),
        ("exhaust-0", 0, 8.0),
        ("recover-4", 4, 90.0),
    ]
    sampler = ResourceSampler()
    sampler.start()
    phase_peaks: dict[str, int] = {}
    coordinator_done = threading.Event()
    coordinator_error: list[BaseException] = []

    def coordinate() -> None:
        try:
            work_queue(capacity=probe)
        except BaseException as exc:  # recorded, then re-raised after the join
            coordinator_error.append(exc)
        finally:
            coordinator_done.set()

    coordinator = threading.Thread(target=coordinate, name="bench-coordinator", daemon=True)
    coordinator.start()
    started = time.perf_counter()
    try:
        for name, slots, duration in phases:
            control.write_text(json.dumps({"cpu_slots": slots}))
            phase_start = time.monotonic()
            peak = 0
            while time.monotonic() - phase_start < duration:
                peak = max(peak, store_counts(state).get("running", 0))
                if coordinator_done.is_set():
                    break
                time.sleep(0.25)
            phase_peaks[name] = peak
            if coordinator_done.is_set():
                break
        # Wait for every submitted run to reach a terminal state in the store.
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            counts = store_counts(state)
            terminal = (
                counts.get("verified", 0) + counts.get("failed", 0)
                + counts.get("interrupted", 0) + counts.get("cancelled", 0)
            )
            if terminal >= runs:
                break
            time.sleep(0.5)
    finally:
        sampler.stop()
        sampler.join(timeout=15)
        coordinator.join(timeout=15)
    wall = time.perf_counter() - started
    counts = store_counts(state)
    verified = counts.get("verified", 0)
    return {
        "scenario": "adaptive", "runs": runs, "phase_peaks": phase_peaks,
        "verified": verified, "counts": counts,
        "accounting_ok": verified == runs,
        "coordinator_error": repr(coordinator_error[0]) if coordinator_error else None,
        "wall_seconds": round(wall, 3),
        "throughput_runs_per_second": round(verified / wall, 3) if wall > 0 else None,
        "host_samples": len(sampler.samples),
        "cpu_fraction_mean": round(
            sum(sample["cpu_fraction"] for sample in sampler.samples) / len(sampler.samples), 4
        ) if sampler.samples else None,
        "mem_available_min_mb": min(
            (sample["mem_available_mb"] for sample in sampler.samples), default=None
        ),
    }


def measure_recovery(runs: int, image: str, root: Path) -> dict:
    """A coordinator killed mid-run is recovered by the next scan."""
    from mcp_lab.orchestrator import start_run

    state = root / "state-recovery"
    os.environ["MCP_LAB_STATE_DIR"] = str(state)
    workspace, patch = make_workspace(root, "repo-recovery")
    for index in range(runs):
        start_run(
            workspace, f"Recovery run {index}", check_argv(2),
            worker_image=image, queue=True, patch=patch,
            request_key=f"recovery-{index}",
        )
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
    environment["MCP_LAB_STATE_DIR"] = str(state)
    killed = subprocess.Popen(
        [sys.executable, "-m", "mcp_lab.cli", "workflow", "worker"],
        cwd=root, env=environment,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    # Wait until the first run is actually executing, then kill the coordinator.
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if store_counts(state).get("running", 0) >= 1:
            break
        time.sleep(0.25)
    killed.kill()
    killed.wait(timeout=30)
    killed_at = time.monotonic()
    recovered = subprocess.Popen(
        [sys.executable, "-m", "mcp_lab.cli", "workflow", "worker", "--once"],
        cwd=root, env=environment,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    recovered.wait(timeout=300)
    wall = time.monotonic() - killed_at
    counts = store_counts(state)
    verified = counts.get("verified", 0)
    return {
        "scenario": "recovery", "runs": runs, "verified": verified,
        "accounting_ok": verified == runs and recovered.returncode == 0,
        "recovery_exit_code": recovered.returncode,
        "seconds_from_kill_to_complete": round(wall, 3),
    }


def measure_claiming(image: str, root: Path) -> dict:
    """Concurrent duplicate submissions return one idempotent run."""
    from mcp_lab.orchestrator import start_run

    state = root / "state-claiming"
    os.environ["MCP_LAB_STATE_DIR"] = str(state)
    workspace, patch = make_workspace(root, "repo-claiming")
    results: list[str] = []
    errors: list[str] = []
    barrier = threading.Barrier(4)

    def submit() -> None:
        barrier.wait(timeout=10)
        try:
            run = start_run(
                workspace, "Contended claim", check_argv(1),
                worker_image=image, queue=True, patch=patch,
                request_key="contended-0001",
            )
            results.append(run["id"])
        except Exception as exc:  # recorded for the report
            errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=submit) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    counts = store_counts(state)
    total = sum(counts.values())
    return {
        "scenario": "claiming", "submissions": 4, "distinct_runs": len(set(results)),
        "store_total_runs": total, "errors": errors,
        "accounting_ok": len(set(results)) == 1 and total == 1 and not errors,
    }


def measure_beads_claims(image: str, root: Path) -> dict:
    """Concurrent real-task claiming through the developer services.

    Several agents claim distinct ready Beads tasks at once while two of them
    contend for one shared task: the request key must converge them on a
    single run with exactly one winner. Every claimed run is then executed by
    the real coordinator and accounted from the store. Only the Beads
    subprocess boundary is faked; claiming, admission and execution are real.
    """
    import json as _json
    from types import SimpleNamespace
    from unittest.mock import patch as mock_patch

    from mcp_lab import developer
    from mcp_lab.orchestrator import work_queue

    state = root / "state-beads-claims"
    os.environ["MCP_LAB_STATE_DIR"] = str(state)
    os.environ["MCP_LAB_ROOT"] = str(Path(__file__).resolve().parents[2])
    workspace, patch = make_workspace(root, "repo-beads-claims")
    (root / "repo-beads-claims" / ".beads").mkdir()

    tasks = [f"bench-task-{index:04d}" for index in range(1, 6)]
    shared = "bench-task-shared"
    all_ids = tasks + [shared]

    def respond(argv, **kwargs):
        if "ready" in argv:
            rows = [
                {"id": task, "title": f"Benchmark task {task}", "status": "open", "priority": 1}
                for task in all_ids
            ]
        else:
            task = argv[argv.index("show") + 1]
            rows = [{
                "id": task, "title": f"Benchmark task {task}",
                "description": "Benchmark body.", "status": "open", "priority": 1,
            }]
        return SimpleNamespace(returncode=0, stdout=_json.dumps(rows))

    assignments = [(f"agent-{letter}", task) for letter, task in zip("abcde", tasks)]
    assignments += [("agent-x", shared), ("agent-y", shared)]
    barrier = threading.Barrier(len(assignments))
    results: list[tuple[str, str, dict]] = []
    errors: list[str] = []

    def claim(agent: str, task: str) -> None:
        barrier.wait(timeout=15)
        try:
            result = developer.claim_task(
                task, workspace, agent, image, check_argv(1), patch_path=patch,
            )
            results.append((agent, task, result))
        except Exception as exc:  # recorded for the report
            errors.append(f"{type(exc).__name__}: {exc}")

    with (
        mock_patch("mcp_lab.beads.run_bounded_process", side_effect=respond),
        mock_patch("mcp_lab.artifacts.component_install_status", return_value=Path(sys.executable)),
    ):
        threads = [threading.Thread(target=claim, args=pair) for pair in assignments]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        started = time.perf_counter()
        failures = work_queue(once=True)
        wall = time.perf_counter() - started

    verified = verified_count(state)
    shared_results = [result for (_, task, result) in results if task == shared]
    shared_winners = [
        result for result in shared_results if result["status"] in {"claimed", "reclaimed"}
    ]
    return {
        "scenario": "beads_claims", "claims": len(results), "errors": errors,
        "distinct_runs": len({result["run_id"] for (_, _, result) in results}),
        "shared_task_winners": len(shared_winners),
        "failures": failures, "verified": verified,
        "accounting_ok": (
            not errors and len(results) == len(assignments)
            and len(shared_winners) == 1
            and len({result["run_id"] for (_, _, result) in results}) == len(all_ids)
            and verified == len(all_ids) and failures == 0
        ),
        "wall_seconds": round(wall, 3),
    }


def measure_budgets(image: str, root: Path) -> dict:
    """Heterogeneous per-run CPU and memory budgets under one coordinator.

    Runs declare individual memory and CPU budgets; admission must respect
    them and every run must still complete. Peak concurrency is observed from
    the execution store while the real coordinator runs.
    """
    from mcp_lab.orchestrator import start_run, work_queue
    from mcp_lab.resources import RUN_MEMORY_BYTES, budget_slots, report

    state = root / "state-budgets"
    os.environ["MCP_LAB_STATE_DIR"] = str(state)
    workspace, patch = make_workspace(root, "repo-budgets")
    budgets = [
        (256 * 1024**2, 0.5, 1),
        (512 * 1024**2, 1, 2),
        (1024**3, 1, 3),
        (2 * 1024**3, 2, 2),
        (256 * 1024**2, 0.5, 1),
        (1024**3, 1, 2),
    ]
    for index, (memory, cpus, seconds) in enumerate(budgets):
        start_run(
            workspace, f"budget run {index}", check_argv(seconds),
            worker_image=image, queue=True, patch=patch,
            request_key=f"budget-{index}",
            resource_memory_bytes=memory, resource_cpus=cpus,
        )
    capacity = budget_slots(report(state), RUN_MEMORY_BYTES)

    peak = {"value": 0}
    watcher_stop = threading.Event()

    def watch() -> None:
        while not watcher_stop.is_set():
            peak["value"] = max(peak["value"], store_counts(state).get("running", 0))
            time.sleep(0.25)

    watcher = threading.Thread(target=watch)
    watcher.start()
    started = time.perf_counter()
    failures = work_queue(once=True)
    wall = time.perf_counter() - started
    watcher_stop.set()
    watcher.join(timeout=5)

    verified = verified_count(state)
    return {
        "scenario": "budgets", "submitted": len(budgets), "verified": verified,
        "failures": failures, "capacity_slots": capacity,
        "peak_concurrency": peak["value"],
        "accounting_ok": verified == len(budgets) and failures == 0 and peak["value"] >= 1,
        "wall_seconds": round(wall, 3),
        "throughput_runs_per_second": round(verified / wall, 3) if wall > 0 else None,
    }

def measure_projects(runs_per_project: int, image: str, root: Path) -> dict:
    """Multiple workspaces with heterogeneous task durations run concurrently."""
    from mcp_lab.orchestrator import start_run, work_queue

    state = root / "state-projects"
    os.environ["MCP_LAB_STATE_DIR"] = str(state)
    submitted = 0
    for name in ("repo-alpha", "repo-beta"):
        workspace, patch = make_workspace(root, name)
        for index in range(runs_per_project):
            start_run(
                workspace, f"{name} run {index}", check_argv(1 + index % 3),
                worker_image=image, queue=True, patch=patch,
                request_key=f"{name}-{index}",
            )
            submitted += 1
    started = time.perf_counter()
    failures = work_queue(once=True)
    wall = time.perf_counter() - started
    verified = verified_count(state)
    return {
        "scenario": "projects", "submitted": submitted, "verified": verified,
        "failures": failures, "accounting_ok": verified == submitted,
        "wall_seconds": round(wall, 3),
        "throughput_runs_per_second": round(verified / wall, 3) if wall > 0 else None,
    }


def measure_clients(counts: list[int], root: Path) -> list[dict]:
    """Concurrent MCP stdio sessions initialize, list tools and read status."""
    import asyncio

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    source = Path(__file__).resolve().parents[2]
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(source / "src")
    environment["MCP_LAB_ROOT"] = str(source)
    results = []
    for count in counts:
        state = root / f"state-clients-{count}"
        environment["MCP_LAB_STATE_DIR"] = str(state)
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "mcp_lab.cli", "server", "run"],
            env=dict(environment),
        )

        async def session_once(index: int) -> dict:
            started = time.perf_counter()
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    initialize_ms = (time.perf_counter() - started) * 1000
                    listed_started = time.perf_counter()
                    listed = await session.list_tools()
                    list_ms = (time.perf_counter() - listed_started) * 1000
                    status_started = time.perf_counter()
                    result = await session.call_tool("lab_status", arguments={})
                    status_ms = (time.perf_counter() - status_started) * 1000
                    payload = result.structured_content or {}
                    return {
                        "index": index, "tools": len(listed.tools),
                        "initialize_ms": round(initialize_ms, 2),
                        "tools_list_ms": round(list_ms, 2),
                        "lab_status_ms": round(status_ms, 2),
                        "core_status": payload.get("core_status"),
                    }

        async def run_all() -> list[dict]:
            return list(await asyncio.gather(*(session_once(i) for i in range(count))))

        summaries = asyncio.run(run_all())
        latencies = sorted(item["initialize_ms"] for item in summaries)
        results.append({
            "scenario": "clients", "sessions": count,
            "all_ready": all(item["core_status"] == "ready" for item in summaries),
            "initialize_p50_ms": latencies[len(latencies) // 2],
            "initialize_p95_ms": latencies[max(0, -(-len(latencies) * 95 // 100) - 1)],
            "worst_lab_status_ms": max(item["lab_status_ms"] for item in summaries),
        })
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Benchmark coordinator scaling and adaptive resources.")
    parser.add_argument("--runs", type=int, default=8, help="queued runs per fixed-slot level")
    parser.add_argument("--jobs", nargs="*", type=int, default=[1, 2, 4, 8],
                        help="desired-maximum slot counts for the baseline scenario")
    parser.add_argument("--adaptive-runs", type=int, default=32, help="runs for the adaptive scenario")
    parser.add_argument("--client-counts", nargs="*", type=int, default=[1, 2, 4, 8, 16, 32],
                        help="concurrent MCP session counts")
    parser.add_argument("--skip-clients", action="store_true", help="skip the client-session scenario")
    parser.add_argument("--image", default=os.environ.get("MCP_LAB_IMAGE", ""),
                        help="worker image reference (default: MCP_LAB_IMAGE)")
    parser.add_argument("--output", type=Path, help="also write the JSON report here")
    args = parser.parse_args(argv)
    if not args.image:
        raise SystemExit("set MCP_LAB_IMAGE or pass --image")
    if shutil.which("docker") is None:
        raise SystemExit("Docker CLI is required for isolated execution")

    measurements = []
    with tempfile.TemporaryDirectory(prefix="mcplab-scaling-") as temporary:
        root = Path(temporary)
        for jobs in args.jobs:
            measurements.append(measure(jobs, args.runs, args.image, root))
            print(json.dumps(measurements[-1]), flush=True)
        measurements.append(measure_adaptive(args.adaptive_runs, args.image, root))
        print(json.dumps(measurements[-1]), flush=True)
        measurements.append(measure_recovery(8, args.image, root))
        print(json.dumps(measurements[-1]), flush=True)
        measurements.append(measure_claiming(args.image, root))
        print(json.dumps(measurements[-1]), flush=True)
        measurements.append(measure_beads_claims(args.image, root))
        print(json.dumps(measurements[-1]), flush=True)
        measurements.append(measure_budgets(args.image, root))
        print(json.dumps(measurements[-1]), flush=True)
        measurements.append(measure_projects(6, args.image, root))
        print(json.dumps(measurements[-1]), flush=True)
        if not args.skip_clients:
            measurements.extend(measure_clients(args.client_counts, root))
            for item in measurements[-len(args.client_counts):]:
                print(json.dumps(item), flush=True)

    def revision() -> str:
        try:
            return subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parents[2],
                text=True, timeout=10,
            ).strip()
        except Exception:
            return "unknown"

    report = {
        "schema_version": 2, "image": args.image, "revision": revision(),
        "measurements": measurements,
        "accounting_ok": all(item.get("accounting_ok", True) for item in measurements),
    }
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        args.output.write_text(text + "\n")
    print(text)
    return 0 if report["accounting_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())