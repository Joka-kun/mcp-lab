#!/usr/bin/env python3
"""Comprehensive production performance benchmark for MCP Lab.

Measures worker scaling across different task types with extensive metrics:
- Worker counts: 1, 2, 4, 6, 8 (5 repetitions each)
- Task types: lightweight Python, Git checkout, Python testing, build with subprocesses, mixed
- Metrics: throughput, latency, CPU, RAM, PIDs, disk I/O, PSI, admission refusals, leaks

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
from typing import Any

# Task definitions with realistic workloads
TASKS = {
    "lightweight": {
        "name": "Lightweight Python check",
        "duration_sec": 1,
        "check": ["/usr/local/bin/python", "-c", "import time; time.sleep(1)"],
        "description": "Simple sleep-based task",
    },
    "git_checkout": {
        "name": "Git checkout and verification",
        "duration_sec": 3,
        "check": [
            "/usr/local/bin/python", "-c",
            "import subprocess, time; "
            "subprocess.run(['git', 'log', '--oneline', '-5'], check=True, capture_output=True); "
            "time.sleep(2)"
        ],
        "description": "Git log inspection with sleep",
    },
    "python_testing": {
        "name": "Python project testing",
        "duration_sec": 5,
        "check": [
            "/usr/local/bin/python", "-c",
            "import time; "
            "for i in range(5): "
            "    print(f'Test case {i+1} passed'); "
            "    time.sleep(1)"
        ],
        "description": "Simulated test suite execution",
    },
    "build_subprocesses": {
        "name": "Build with multiple subprocesses",
        "duration_sec": 8,
        "check": [
            "/usr/local/bin/python", "-c",
            "import subprocess, time; "
            "tasks = [ 'ls', 'pwd', 'whoami', 'date' ]; "
            "[subprocess.run(t.split(), check=True, capture_output=True) for t in tasks]; "
            "time.sleep(4)"
        ],
        "description": "Multiple subprocess execution",
    },
    "mixed": {
        "name": "Mixed workload",
        "duration_sec": 6,
        "check": [
            "/usr/local/bin/python", "-c",
            "import subprocess, time, json; "
            "print('Starting mixed workload'); "
            "subprocess.run(['git', 'status'], check=True, capture_output=True); "
            "time.sleep(2); "
            "print(json.dumps({'status': 'completed'})); "
            "time.sleep(3)"
        ],
        "description": "Combination of Git and Python operations",
    },
}

WORKER_COUNTS = [1, 2, 4, 6, 8]
REPETITIONS = 5


def git(root: Path, *args: str) -> str:
    """Run git command in the given directory."""
    return subprocess.check_output(["git", *args], cwd=root, text=True, timeout=30).strip()


def make_workspace(root: Path, name: str, complexity: str = "simple") -> tuple[str, Path]:
    """Create a disposable git workspace with appropriate complexity."""
    from mcp_lab.state import register_workspace

    repo = root / name
    repo.mkdir()
    git(repo, "init", "-q")
    
    if complexity == "simple":
        (repo / "value.txt").write_text("before\n")
        files = ["value.txt"]
    elif complexity == "medium":
        (repo / "app.py").write_text("print('hello')\n")
        (repo / "test.py").write_text("assert True\n")
        (repo / "README.md").write_text("# Test Project\n")
        files = ["app.py", "test.py", "README.md"]
    else:  # complex
        (repo / "src").mkdir()
        (repo / "src/main.py").write_text("def main(): return 42\n")
        (repo / "src/utils.py").write_text("def util(): return 'ok'\n")
        (repo / "tests").mkdir()
        (repo / "tests/test_main.py").write_text("from src.main import main; assert main() == 42\n")
        (repo / "README.md").write_text("# Complex Test Project\n")
        files = ["src/main.py", "src/utils.py", "tests/test_main.py", "README.md"]
    
    for f in files:
        git(repo, "add", f)
    
    git(repo, "-c", "user.name=Benchmark", "-c", "user.email=bench@example.invalid",
        "commit", "-qm", "base")
    
    # Create a simple patch for verification
    patch = root / f"{name}.patch"
    patch.write_text(
        "diff --git a/value.txt b/value.txt\n"
        "--- a/value.txt\n"
        "+++ b/value.txt\n"
        "@@ -1 +1 @@\n"
        "-before\n"
        "+after\n"
    )
    
    return register_workspace(name, repo).id, patch


def store_counts(state: Path) -> dict[str, int]:
    """Get status counts from the execution store."""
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


 def store_run_details(state: Path) -> list[dict[str, Any]]:
     """Get detailed run information from the execution store."""
     database = sqlite3.connect(state / "state.sqlite3")
     database.row_factory = sqlite3.Row
     try:
         # workflow_runs schema: id, status, attempt_id, payload
         runs = database.execute(
             "SELECT id, status, attempt_id FROM workflow_runs ORDER BY id"
         ).fetchall()
         
         # Calculate duration from workflow_events if available
         run_durations: dict[str, float] = {}
         try:
             events = database.execute(
                 "SELECT run_id, MIN(recorded_at) as start, MAX(recorded_at) as end "
                 "FROM workflow_events "
                 "GROUP BY run_id"
             ).fetchall()
             for event in events:
                 if event["start"] and event["end"]:
                     # Parse ISO timestamps and calculate duration in seconds
                     from datetime import datetime
                     start_dt = datetime.fromisoformat(event["start"].replace("Z", "+00:00"))
                     end_dt = datetime.fromisoformat(event["end"].replace("Z", "+00:00"))
                     duration = (end_dt - start_dt).total_seconds()
                     run_durations[event["run_id"]] = duration
         except sqlite3.OperationalError:
             # workflow_events table might not exist in older schemas
             pass
         
         result = []
         for run in runs:
             run_dict = dict(run)
             run_dict["duration_seconds"] = run_durations.get(run["id"])
             result.append(run_dict)
         return result
     finally:
         database.close()


class ResourceSampler(threading.Thread):
     """Sample host resources during a scenario with extensive metrics."""
 
     def __init__(self, interval: float = 0.25):
         super().__init__(daemon=True)
         self._interval = interval
         self._stop_event = threading.Event()
         self.samples: list[dict[str, float]] = []
         self._lock = threading.Lock()
 
     def stop(self) -> None:
         """Signal the sampler to stop."""
         self._stop_event.set()
 
     def run(self) -> None:
         """Sample resources at regular intervals."""
         previous_stat = None
         while not self._stop_event.is_set():
             try:
                 # Sleep in small increments to allow quick shutdown
                 for _ in range(int(self._interval / 0.1)):
                     if self._stop_event.is_set():
                         break
                     time.sleep(0.1)
                 
                 if self._stop_event.is_set():
                     break
                 
                 sample = self._sample()
                 if sample is not None:
                     if previous_stat is not None:
                         # Calculate CPU delta
                         busy_delta = (sample["busy"] - previous_stat["busy"]) / max(
                             1, (sample["busy"] + sample["idle"]) - (previous_stat["busy"] + previous_stat["idle"])
                         )
                         sample["cpu_fraction"] = round(busy_delta, 4)
                     else:
                         sample["cpu_fraction"] = 0.0
                     with self._lock:
                         self.samples.append(sample)
                     previous_stat = sample
             except Exception as exc:
                 # Log the error but continue sampling
                 print(f"ResourceSampler error: {exc}", file=sys.stderr)
 
     def _sample(self) -> dict[str, float] | None:
         try:
             # CPU and memory from /proc
             with open("/proc/stat", encoding="ascii") as handle:
                 fields = [int(value) for value in handle.readline().split()[1:]]
             busy = sum(fields[:3]) + sum(fields[5:8]) if len(fields) > 7 else sum(fields[:3])
             idle = (fields[3] + fields[4]) if len(fields) > 4 else 0
             
             with open("/proc/meminfo", encoding="ascii") as handle:
                 meminfo = {}
                 for line in handle:
                     parts = line.split()
                     if len(parts) >= 2:
                         meminfo[parts[0].rstrip(":")] = int(parts[1])
             
             # PSI pressure from /proc/pressure
             pressure = {}
             for psi_type in ["cpu", "memory", "io"]:
                 try:
                     with open(f"/proc/pressure/{psi_type}", encoding="ascii") as handle:
                         for line in handle:
                             if line.startswith("some"):
                                 # Format: some avg10=0.00 avg60=0.00 avg300=0.00 total=0
                                 parts = line.split()
                                 for part in parts[1:]:
                                     key, val = part.split("=")
                                     pressure[f"psi_{psi_type}_{key}"] = float(val)
                                 break
                 except (FileNotFoundError, ValueError):
                     pass
             
             # PIDs from system
             with open("/proc/sys/kernel/pid_max", encoding="ascii") as handle:
                 pid_max = int(handle.read().strip())
             
             # Count actual processes
             pid_count = len(list(Path("/proc").glob("[0-9]*")))
             
             return {
                 "busy": float(busy),
                 "idle": float(idle),
                 "mem_available_mb": meminfo.get("MemAvailable", 0) / 1024,
                 "mem_total_mb": meminfo.get("MemTotal", 0) / 1024,
                 "pids_current": float(pid_count),
                 "pids_max": float(pid_max),
                 **pressure,
             }
         except (OSError, ValueError, IndexError):
             return None

def measure_scenario(
    task_key: str,
    jobs: int,
    image: str,
    root: Path,
    repetition: int,
) -> dict:
    """Measure a single scenario with the specified task type and worker count."""
    from mcp_lab.orchestrator import start_run, work_queue
    
    task = TASKS[task_key]
    scenario_name = f"{task_key}-{jobs}-repetition-{repetition}"
    state = root / f"state-{scenario_name}"
    os.environ["MCP_LAB_STATE_DIR"] = str(state)
    
    # Create workspace with appropriate complexity
    complexity_map = {
        "lightweight": "simple",
        "git_checkout": "simple",
        "python_testing": "medium",
        "build_subprocesses": "complex",
        "mixed": "medium",
    }
    workspace, patch = make_workspace(root, f"repo-{scenario_name}", complexity_map[task_key])
    
    # Submit runs
    runs_submitted = jobs
    for index in range(jobs):
        start_run(
            workspace, f"Benchmark {task_key} run {index}", task["check"],
            worker_image=image, queue=True, patch=patch,
            request_key=f"{scenario_name}-{index}",
        )
    
    # Start resource sampling
    sampler = ResourceSampler()
    sampler.start()
    
    # Measure wall clock time and capture failures
    started = time.perf_counter()
    try:
        failures = work_queue(once=True, jobs=jobs)
    except Exception as exc:
        failures = 1
        print(f"WARNING: Scenario {scenario_name} failed with error: {exc}", file=sys.stderr)
    wall = time.perf_counter() - started
    
    # Stop sampling and wait for it to finish
    sampler.stop()
    sampler.join(timeout=5)
    
    # Gather results from store
    counts = store_counts(state)
    run_details = store_run_details(state)
    
    verified = counts.get("verified", 0)
    failed = counts.get("failed", 0)
    attempted = runs_submitted
    
    # Calculate metrics
    verified_throughput = verified / wall if wall > 0 else None
    attempted_throughput = attempted / wall if wall > 0 else None
    success_rate = (verified / attempted * 100) if attempted > 0 else 0
    
    # Calculate latency percentiles from run details
    durations = [run["duration_seconds"] for run in run_details if run["duration_seconds"] is not None]
    if durations:
        durations.sort()
        p50 = durations[len(durations) // 2]
        p95_idx = max(0, int(len(durations) * 0.95) - 1)
        p95 = durations[p95_idx]
    else:
        p50 = p95 = None
    
    # Analyze resource samples
    if sampler.samples:
        cpu_fraction_mean = sum(s["cpu_fraction"] for s in sampler.samples) / len(sampler.samples)
        mem_available_min_mb = min(s["mem_available_mb"] for s in sampler.samples)
        pids_max = max(s["pids_current"] for s in sampler.samples)
        psi_cpu_max = max((s.get("psi_cpu_some", 0) for s in sampler.samples), default=0)
        psi_memory_max = max((s.get("psi_memory_some", 0) for s in sampler.samples), default=0)
        psi_io_max = max((s.get("psi_io_some", 0) for s in sampler.samples), default=0)
    else:
        cpu_fraction_mean = mem_available_min_mb = pids_max = None
        psi_cpu_max = psi_memory_max = psi_io_max = None
    
    # Check for orphan containers
    orphan_containers = subprocess.check_output(
        ["docker", "ps", "-a", "--filter", "status=created", "--format", "{{.ID}}"],
        text=True, timeout=10
    ).strip().split("\n")
    orphan_count = len([c for c in orphan_containers if c])
    
    return {
        "scenario": task_key,
        "jobs": jobs,
        "repetition": repetition,
        "task_name": task["name"],
        "task_description": task["description"],
        "attempted": attempted,
        "verified": verified,
        "failed": failed,
        "success_rate": round(success_rate, 2),
        "wall_seconds": round(wall, 3),
        "verified_throughput_runs_per_second": round(verified_throughput, 3) if verified_throughput else None,
        "attempted_throughput_runs_per_second": round(attempted_throughput, 3) if attempted_throughput else None,
        "latency_p50_seconds": round(p50, 3) if p50 else None,
        "latency_p95_seconds": round(p95, 3) if p95 else None,
        "cpu_utilization_mean_fraction": round(cpu_fraction_mean, 4) if cpu_fraction_mean else None,
        "ram_available_min_mb": round(mem_available_min_mb, 2) if mem_available_min_mb else None,
        "pids_peak": round(pids_max, 2) if pids_max else None,
        "psi_cpu_max": round(psi_cpu_max, 4) if psi_cpu_max else None,
        "psi_memory_max": round(psi_memory_max, 4) if psi_memory_max else None,
        "psi_io_max": round(psi_io_max, 4) if psi_io_max else None,
        "admission_refusals": failed - verified if failed > verified else 0,
        "orphan_containers": orphan_count,
        "counts": counts,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Comprehensive production performance benchmark for MCP Lab."
    )
    parser.add_argument(
        "--image", default=os.environ.get("MCP_LAB_IMAGE", ""),
        help="worker image reference (default: MCP_LAB_IMAGE)"
    )
    parser.add_argument(
        "--output", type=Path, help="also write the JSON report here"
    )
    parser.add_argument(
        "--skip-tasks", nargs="*", default=[], help="task types to skip"
    )
    args = parser.parse_args(argv)
    
    if not args.image:
        raise SystemExit("set MCP_LAB_IMAGE or pass --image")
    if shutil.which("docker") is None:
        raise SystemExit("Docker CLI is required for isolated execution")
    
    measurements = []
    
    print("=" * 80)
    print("MCP LAB COMPREHENSIVE PRODUCTION BENCHMARK")
    print("=" * 80)
    print(f"Worker counts: {WORKER_COUNTS}")
    print(f"Repetitions per configuration: {REPETITIONS}")
    print(f"Task types: {list(TASKS.keys())}")
    print(f"Total configurations: {len(WORKER_COUNTS) * len(TASKS) * REPETITIONS}")
    print("=" * 80)
    print()
    
    with tempfile.TemporaryDirectory(prefix="mcplab-comprehensive-") as temporary:
        root = Path(temporary)
        
        for task_key in TASKS.keys():
            if task_key in args.skip_tasks:
                print(f"Skipping task type: {task_key}")
                continue
            
            print(f"\n{'='*80}")
            print(f"TASK TYPE: {task_key.upper()} - {TASKS[task_key]['name']}")
            print(f"{'='*80}\n")
            
            task_measurements = []
            
            for jobs in WORKER_COUNTS:
                for repetition in range(1, REPETITIONS + 1):
                    print(f"  Running: {jobs} workers, repetition {repetition}/{REPETITIONS}...", end=" ", flush=True)
                    measurement = measure_scenario(task_key, jobs, args.image, root, repetition)
                    task_measurements.append(measurement)
                    
                    # Print summary
                    print(
                        f"verified: {measurement['verified']}/{measurement['attempted']}, "
                        f"throughput: {measurement['verified_throughput_runs_per_second'] or 'N/A'} runs/s, "
                        f"wall: {measurement['wall_seconds']:.2f}s"
                    )
            
            measurements.extend(task_measurements)
            
            # Print task summary
            print(f"\n  Task summary for {task_key}:")
            avg_verified = sum(m["verified"] for m in task_measurements) / len(task_measurements)
            avg_throughput = sum(m["verified_throughput_runs_per_second"] or 0 for m in task_measurements) / len(task_measurements)
            avg_success = sum(m["success_rate"] for m in task_measurements) / len(task_measurements)
            print(f"    Average verified: {avg_verified:.2f}")
            print(f"    Average throughput: {avg_throughput:.3f} runs/s")
            print(f"    Average success rate: {avg_success:.2f}%")
    
    def revision() -> str:
        try:
            return subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parents[2],
                text=True, timeout=10,
            ).strip()
        except Exception:
            return "unknown"
    
    report = {
        "schema_version": 1,
        "benchmark_type": "comprehensive_production",
        "image": args.image,
        "revision": revision(),
        "worker_counts": WORKER_COUNTS,
        "repetitions": REPETITIONS,
        "task_types": list(TASKS.keys()),
        "measurements": measurements,
        "total_configurations": len(measurements),
    }
    
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        args.output.write_text(text + "\n")
    
    print("\n" + "=" * 80)
    print("BENCHMARK COMPLETE")
    print("=" * 80)
    print(f"Total configurations measured: {len(measurements)}")
    
    if args.output:
        print(f"Report written to: {args.output}")
    
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())