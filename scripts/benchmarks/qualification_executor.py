#!/usr/bin/env python3
"""P0 Qualification: Executor execution path with minimal deterministic fixture.

Qualifies the full executor workflow: start_run with executor → worker executes
fixture → patch generated → applied → check verifies → run verified.

Fixture: /source/emit_patch.py (committed to capacity-test workspace, mode 755)
Outputs a valid unified diff modifying test_file.txt.

Runs 45 executions: worker counts {1,2,4,8} x 3 repetitions x worker_count concurrent.
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import sys
import time
from pathlib import Path

WORKSPACE_ID = "7b4a5213-20d4-4ae8-8006-74f3a26535ff"  # capacity-test
WORKER_IMAGE = "mcp-lab:local"
BROKER_SOCKET = Path("/run/mcp-lab/broker.sock")
BROKER_DB = Path("/var/lib/mcp-lab/.state/broker/broker.sqlite3")

# Executor fixture path in the worker (mounted at /source from staged checkout)
EXECUTOR_PATH = "/source/emit_patch.py"

# Check verifies the patched content is present (executor generates this patch)
CHECK_CMD = [
    "/usr/local/bin/python", "-c",
    "import sys; sys.exit(0 if open('test_file.txt').read().strip() == 'modified content' else 1)",
]

WORKER_COUNTS = [1, 2, 4, 8]
REPETITIONS = 3
RESULTS: list[dict] = []
SCRATCH = Path("/tmp/executor_qualification")


def log(msg: str) -> None:
    print(f"[execqual] {msg}", flush=True)


def broker_health() -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(10)
        s.connect(str(BROKER_SOCKET))
        s.sendall(b'{"operation": "health"}\n')
        return json.loads(s.recv(65536).decode().strip())["result"]


def broker_reservations() -> int:
    db = sqlite3.connect(f"file:{BROKER_DB}?mode=ro", uri=True)
    try:
        return db.execute("SELECT COUNT(*) FROM broker_reservations").fetchone()[0]
    finally:
        db.close()


def run_config(worker_count: int, rep: int) -> dict:
    from mcp_lab.orchestrator import start_run, work_queue, get_run

    run_ids = []
    start_time = time.time()

    try:
        for i in range(worker_count):
            run = start_run(
                WORKSPACE_ID,
                f"execqual workers={worker_count} rep={rep} i={i}",
                CHECK_CMD,
                worker_image=WORKER_IMAGE,
                queue=True,
                executor=EXECUTOR_PATH,
                resource_timeout_seconds=180,
            )
            run_ids.append(run["id"])

        work_queue(once=True, jobs=worker_count)

        deadline = start_time + 120
        while time.time() < deadline:
            statuses = [get_run(rid).get("status") for rid in run_ids]
            if all(s in ("verified", "failed") for s in statuses):
                break
            time.sleep(0.5)

        duration = time.time() - start_time
        verified = sum(1 for rid in run_ids if get_run(rid).get("status") == "verified")
        failed = worker_count - verified

        # Capture evidence from a verified run
        evidence = {}
        for rid in run_ids:
            r = get_run(rid)
            if r.get("status") == "verified":
                attempts = r.get("attempts", [])
                if attempts:
                    a = attempts[0]
                    evidence = {
                        "attempt_input": a.get("input"),
                        "check_exit_code": a.get("check_exit_code"),
                        "verified_tree": a.get("verified_tree", "")[:16],
                    }
                break

        return {
            "worker_count": worker_count,
            "rep": rep,
            "duration_sec": round(duration, 2),
            "verified": verified,
            "failed": failed,
            "success_rate": verified / worker_count,
            "throughput": round(verified / duration, 2) if duration > 0 else 0,
            "evidence": evidence,
        }

    except Exception as exc:
        return {
            "worker_count": worker_count,
            "rep": rep,
            "duration_sec": round(time.time() - start_time, 2),
            "verified": 0,
            "failed": worker_count,
            "success_rate": 0,
            "throughput": 0,
            "error": str(exc),
        }


def main() -> int:
    log("=== P0: Executor Execution Qualification (minimal fixture) ===")
    log(f"Executor: {EXECUTOR_PATH}")
    log(f"Check: {CHECK_CMD}")
    log(f"Worker counts: {WORKER_COUNTS}, Repetitions: {REPETITIONS}")

    env = {k: os.environ.get(k) for k in ("MCP_LAB_BROKER_SOCKET", "MCP_LAB_EXECUTION_MODE", "MCP_LAB_STATE_DIR")}
    log(f"Environment: {env}")
    if env.get("MCP_LAB_EXECUTION_MODE") != "broker":
        log("FATAL: MCP_LAB_EXECUTION_MODE must be 'broker'")
        return 1

    # Verify fixture exists in workspace
    ws_root = Path("/var/lib/mcp-lab/.state/capacity-test-ws")
    fixture = ws_root / "emit_patch.py"
    if not fixture.is_file() or not os.access(fixture, os.X_OK):
        log(f"FATAL: executor fixture not found or not executable at {fixture}")
        return 1
    log(f"Fixture verified: {fixture} (mode {oct(fixture.stat().st_mode)[-3:]})")

    # Baseline
    try:
        cap = broker_health()
        log(f"Broker baseline: effective_slots={cap['effective_worker_slots']} "
            f"available={cap['available']['workers']} reservations={broker_reservations()}")
    except Exception as exc:
        log(f"FATAL: broker unreachable: {exc}")
        return 1

    total_configs = len(WORKER_COUNTS) * REPETITIONS
    total_executions = sum(wc * REPETITIONS for wc in WORKER_COUNTS)
    log(f"\nRunning {total_configs} configurations ({total_executions} total executions)...")

    config_num = 0
    for wc in WORKER_COUNTS:
        log(f"\n--- Workers: {wc} ---")
        for rep in range(1, REPETITIONS + 1):
            config_num += 1
            log(f"  Config {config_num}/{total_configs}: rep {rep}/{REPETITIONS}")
            result = run_config(wc, rep)
            RESULTS.append(result)
            status = "OK" if result["success_rate"] == 1.0 else f"FAIL({result['verified']}/{wc})"
            log(f"    -> {status} dur={result['duration_sec']}s tp={result['throughput']}/s")
            if result.get("evidence"):
                log(f"       evidence: {result['evidence']}")

    # Aggregate
    log("\n" + "=" * 60)
    log("AGGREGATE RESULTS")
    log("=" * 60)
    total_verified = sum(r["verified"] for r in RESULTS)
    total_attempted = sum(r["worker_count"] for r in RESULTS)
    overall_rate = total_verified / total_attempted if total_attempted > 0 else 0

    for wc in WORKER_COUNTS:
        wc_results = [r for r in RESULTS if r["worker_count"] == wc]
        v = sum(r["verified"] for r in wc_results)
        a = sum(r["worker_count"] for r in wc_results)
        avg_tp = sum(r["throughput"] for r in wc_results) / len(wc_results) if wc_results else 0
        log(f"  Workers={wc}: {v}/{a} ({v/a:.1%}) avg_throughput={avg_tp:.2f}/s")

    log(f"\nOVERALL: {total_verified}/{total_attempted} ({overall_rate:.1%})")

    # Verify all attempts used executor input
    all_executor = all(
        r.get("evidence", {}).get("attempt_input") == "executor"
        for r in RESULTS if r.get("evidence")
    )
    log(f"All attempts used executor input: {all_executor}")

    # Final state check
    try:
        final_cap = broker_health()
        final_res = broker_reservations()
        log(f"\nFinal broker: effective_slots={final_cap['effective_worker_slots']} reservations={final_res}")
    except Exception as exc:
        log(f"WARNING: final broker check failed: {exc}")

    # Save results
    SCRATCH.mkdir(parents=True, exist_ok=True)
    results_file = SCRATCH / "executor_results.json"
    summary = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "executor_path": EXECUTOR_PATH,
        "check_command": CHECK_CMD,
        "worker_counts": WORKER_COUNTS,
        "repetitions": REPETITIONS,
        "total_executions": total_executions,
        "total_verified": total_verified,
        "overall_success_rate": overall_rate,
        "all_executor_input": all_executor,
        "results": RESULTS,
    }
    results_file.write_text(json.dumps(summary, indent=2))
    log(f"\nResults saved to {results_file}")

    all_pass = overall_rate == 1.0 and all_executor
    log(f"\n{'PASS' if all_pass else 'FAIL'}: Executor qualification {'PASSED' if all_pass else 'FAILED'}")
    return 0 if all_pass else 1


if __name__ == "__main__":
    sys.exit(main())
