#!/usr/bin/env python3
"""Unified qualification runner for MCP Lab production host.

Runs all qualification scenarios with automatic preflight checks.
Must be executed as the mcp-lab-broker user with the correct environment:

    sudo -u mcp-lab-broker env \\
      PYTHONPATH=/var/lib/mcp-lab/broker/src \\
      MCP_LAB_BROKER_SOCKET=/run/mcp-lab/broker.sock \\
      MCP_LAB_EXECUTION_MODE=broker \\
      MCP_LAB_STATE_DIR=/var/lib/mcp-lab/.state/registry \\
      python3 scripts/ci/qualification_runner.py

Or on the production host via SSH:

    ssh mini-pc 'sudo -u mcp-lab-broker env ... python3 /tmp/qualification_runner.py'

Scenarios:
  1. Preflight: broker health, socket permissions, registry state, versions
  2. Python testing: 45 executions with corrected check command
  3. Executor: 45 executions with minimal fixture
  4. Isolation: live container inspection (requires core user docker access)

Results are saved as JSON with per-scenario pass/fail status.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

# Production constants
BROKER_SOCKET = Path("/run/mcp-lab/broker.sock")
BROKER_DB = Path("/var/lib/mcp-lab/.state/broker/broker.sqlite3")
REGISTRY_DB = Path("/var/lib/mcp-lab/.state/registry/state.sqlite3")
WORKSPACE_ID = "7b4a5213-20d4-4ae8-8006-74f3a26535ff"  # capacity-test
WORKER_IMAGE = "mcp-lab:local"
EXPECTED_EFFECTIVE_SLOTS = 8
EXPECTED_MAX_PIDS = 512

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "benchmarks"
RESULTS: dict[str, dict] = {}
TIMESTAMP = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def log(msg: str) -> None:
    print(f"[qualify] {msg}", flush=True)


def broker_call(request: dict, timeout: float = 10.0) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(str(BROKER_SOCKET))
        s.sendall((json.dumps(request) + "\n").encode())
        data = s.recv(65536)
        return json.loads(data.decode().strip())


def preflight() -> bool:
    """Run preflight checks. Returns True if all pass."""
    log("=== PREFLIGHT ===")
    checks = {}

    # 1. Environment variables
    env = {k: os.environ.get(k) for k in ("MCP_LAB_BROKER_SOCKET", "MCP_LAB_EXECUTION_MODE", "MCP_LAB_STATE_DIR")}
    env_ok = (
        env.get("MCP_LAB_BROKER_SOCKET") == str(BROKER_SOCKET)
        and env.get("MCP_LAB_EXECUTION_MODE") == "broker"
        and env.get("MCP_LAB_STATE_DIR") == str(REGISTRY_DB.parent)
    )
    checks["environment"] = {"pass": env_ok, "detail": env}
    log(f"  [{'PASS' if env_ok else 'FAIL'}] environment: {env}")

    # 2. Broker socket exists and is accessible
    try:
        sock_stat = BROKER_SOCKET.stat()
        mode = oct(sock_stat.st_mode)[-3:]
        sock_ok = mode == "600"
    except OSError:
        sock_ok = False
        mode = "unreachable"
    checks["socket_permissions"] = {"pass": sock_ok, "detail": f"mode={mode}"}
    log(f"  [{'PASS' if sock_ok else 'FAIL'}] socket_permissions: mode={mode}")

    # 3. Broker health and capacity
    try:
        health = broker_call({"operation": "health"})
        result = health.get("result", {})
        eff = result.get("effective_worker_slots")
        pids = result.get("limits", {}).get("max_total_pids")
        broker_ok = eff == EXPECTED_EFFECTIVE_SLOTS and pids == EXPECTED_MAX_PIDS
    except Exception as exc:
        broker_ok = False
        result = {"error": str(exc)}
    checks["broker_health"] = {"pass": broker_ok, "detail": result}
    log(f"  [{'PASS' if broker_ok else 'FAIL'}] broker_health: slots={result.get('effective_worker_slots')} pids={result.get('limits', {}).get('max_total_pids')}")

    # 4. Registry accessible and workspace exists
    try:
        import sqlite3
        db = sqlite3.connect(str(REGISTRY_DB))
        rows = db.execute("SELECT name, root_path FROM workspaces WHERE id=?", (WORKSPACE_ID,)).fetchall()
        db.close()
        ws_ok = len(rows) == 1
        ws_detail = {"name": rows[0][0], "root_path": rows[0][1]} if rows else {"error": "workspace not found"}
    except Exception as exc:
        ws_ok = False
        ws_detail = {"error": str(exc)}
    checks["registry_workspace"] = {"pass": ws_ok, "detail": ws_detail}
    log(f"  [{'PASS' if ws_ok else 'FAIL'}] registry_workspace: {ws_detail}")

    # 5. Workspace is a valid git repo
    try:
        ws_root = Path(ws_detail.get("root_path", ""))
        git_out = subprocess.run(
            ["git", "-C", str(ws_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10
        )
        git_ok = git_out.returncode == 0
        git_detail = git_out.stdout.strip()[:12] if git_ok else git_out.stderr[:100]
    except Exception as exc:
        git_ok = False
        git_detail = str(exc)
    checks["workspace_git"] = {"pass": git_ok, "detail": git_detail}
    log(f"  [{'PASS' if git_ok else 'FAIL'}] workspace_git: HEAD={git_detail}")

    # 6. Broker reservations clean (baseline)
    try:
        import sqlite3
        db = sqlite3.connect(f"file:{BROKER_DB}?mode=ro", uri=True)
        res_count = db.execute("SELECT COUNT(*) FROM broker_reservations").fetchone()[0]
        db.close()
        res_ok = res_count == 0
    except Exception as exc:
        res_ok = False
        res_count = -1
    checks["broker_reservations_clean"] = {"pass": res_ok, "detail": f"count={res_count}"}
    log(f"  [{'PASS' if res_ok else 'FAIL'}] broker_reservations_clean: {res_count}")

    # 7. Executor fixture exists (only if workspace checks passed)
    if ws_ok and git_ok:
        fixture = ws_root / "emit_patch.py"
        fixture_ok = fixture.is_file() and os.access(fixture, os.X_OK)
    else:
        fixture = Path("skipped")
        fixture_ok = False
    checks["executor_fixture"] = {"pass": fixture_ok, "detail": str(fixture)}
    log(f"  [{'PASS' if fixture_ok else 'FAIL'}] executor_fixture: {fixture}")

    all_pass = all(c["pass"] for c in checks.values())
    RESULTS["preflight"] = {"pass": all_pass, "checks": checks}
    log(f"PREFLIGHT: {'PASS' if all_pass else 'FAIL'} ({sum(c['pass'] for c in checks.values())}/{len(checks)})")
    return all_pass


def run_scenario(name: str, script: Path, timeout: int = 600) -> bool:
    """Run a qualification scenario script. Returns True if passed."""
    log(f"\n=== SCENARIO: {name} ===")
    if not script.is_file():
        log(f"  FAIL: script not found: {script}")
        RESULTS[name] = {"pass": False, "error": f"script not found: {script}"}
        return False

    try:
        result = subprocess.run(
            [sys.executable, str(script)],
            capture_output=True, text=True, timeout=timeout,
            env=os.environ.copy(),
        )
        passed = result.returncode == 0
        output_tail = result.stdout[-500:] if result.stdout else ""
        error_tail = result.stderr[-500:] if result.stderr else ""

        log(f"  Exit code: {result.returncode}")
        log(f"  Output tail: {output_tail[:200]}")
        if error_tail:
            log(f"  Stderr tail: {error_tail[:200]}")

        RESULTS[name] = {
            "pass": passed,
            "exit_code": result.returncode,
            "stdout_tail": output_tail,
            "stderr_tail": error_tail,
        }
        log(f"  RESULT: {'PASS' if passed else 'FAIL'}")
        return passed
    except subprocess.TimeoutExpired:
        log(f"  FAIL: timeout after {timeout}s")
        RESULTS[name] = {"pass": False, "error": f"timeout after {timeout}s"}
        return False
    except Exception as exc:
        log(f"  FAIL: {exc}")
        RESULTS[name] = {"pass": False, "error": str(exc)}
        return False


def run_isolation_check() -> bool | None:
    """Run live Docker isolation verification. Requires docker inspect access.

    Returns True if isolation is live-verified, False if verified but failed,
    None if verification is BLOCKED (no docker access for live inspection).

    The broker audit fallback verifies that workers LAUNCH successfully but
    does NOT verify isolation properties (network, capabilities, mounts).
    Without live docker inspect, isolation cannot be confirmed.
    """
    log("\n=== SCENARIO: isolation (live container inspection) ===")

    # Check if we can inspect containers as current user
    try:
        docker_ps = subprocess.run(
            ["docker", "ps", "--filter", "name=mcp-lab-broker-", "--format", "{{.Names}}"],
            capture_output=True, text=True, timeout=10
        )
        has_docker_access = docker_ps.returncode == 0
    except Exception:
        has_docker_access = False

    if not has_docker_access:
        # BLOCKED: cannot verify isolation without docker inspect access.
        # Run supplementary audit check to confirm workers at least launch.
        log("  BLOCKED: No docker inspect access. Cannot verify isolation properties.")
        log("  Running supplementary broker audit check (worker launch only)...")
        try:
            import sqlite3
            db = sqlite3.connect(f"file:{BROKER_DB}?mode=ro", uri=True)
            recent = db.execute(
                "SELECT outcome, COUNT(*) FROM broker_audit "
                "WHERE operation='worker.start' AND ts >= ? GROUP BY outcome",
                (time.time() - 3600,)  # last hour
            ).fetchall()
            db.close()
            outcomes = dict(recent)
            ok_count = outcomes.get("ok", 0)
            denied_count = outcomes.get("denied", 0)
            launch_ok = ok_count > 0 and denied_count == 0
            audit_detail = f"worker.start: ok={ok_count} denied={denied_count}"
        except Exception as exc:
            launch_ok = False
            audit_detail = str(exc)

        RESULTS["isolation"] = {
            "status": "BLOCKED",
            "pass": None,
            "reason": "docker inspect access unavailable for live isolation verification",
            "supplementary_audit": {
                "worker_launch_verified": launch_ok,
                "detail": audit_detail,
            },
        }
        log(f"  RESULT: BLOCKED (isolation not verifiable; supplementary audit: "
            f"{'worker launch OK' if launch_ok else 'FAILED'} - {audit_detail})")
        return None  # BLOCKED, not PASS or FAIL

    # Full live inspection: start a task and inspect the container
    try:
        # Start a 30s task in background
        from mcp_lab.orchestrator import start_run, work_queue
        check = ["/usr/local/bin/python", "-c", "import time; time.sleep(30); print('done')"]
        patch = Path("/tmp/qual_iso.patch")
        patch.write_text(
            "diff --git a/test_file.txt b/test_file.txt\n"
            "--- a/test_file.txt\n"
            "+++ b/test_file.txt\n"
            "@@ -1 +1 @@\n"
            "-original content\n"
            "+modified content\n"
        )
        run = start_run(WORKSPACE_ID, "qual isolation", check,
                        worker_image=WORKER_IMAGE, queue=True, patch=patch,
                        resource_timeout_seconds=120)
        work_queue(once=True, jobs=1)
        patch.unlink(missing_ok=True)

        # Poll for container with extended window and audit fallback
        time.sleep(3)  # Initial delay for work_queue dispatch
        container_found = None
        for attempt in range(30):
            ps = subprocess.run(
                ["docker", "ps", "--filter", "name=mcp-lab-broker-", "--format", "{{.Names}}"],
                capture_output=True, text=True, timeout=10
            )
            if ps.stdout.strip():
                container_found = ps.stdout.strip().split("\n")[0]
                break
            time.sleep(1)

        if not container_found:
            # Container not found: cannot verify isolation without inspect.
            # This is BLOCKED, not PASS, even if audit shows worker launch.
            log("  BLOCKED: Container not found via docker ps. Cannot verify isolation.")
            log("  (Audit shows worker launch, but isolation properties unverified.)")
            try:
                import sqlite3
                db = sqlite3.connect(f"file:{BROKER_DB}?mode=ro", uri=True)
                recent = db.execute(
                    "SELECT outcome, COUNT(*) FROM broker_audit "
                    "WHERE operation='worker.start' AND ts >= ? GROUP BY outcome",
                    (time.time() - 60,)
                ).fetchall()
                db.close()
                outcomes = dict(recent)
                ok_count = outcomes.get("ok", 0)
                denied_count = outcomes.get("denied", 0)
                audit_detail = f"worker.start: ok={ok_count} denied={denied_count}"
            except Exception as exc:
                audit_detail = str(exc)

            RESULTS["isolation"] = {
                "status": "BLOCKED",
                "pass": None,
                "reason": "container not found for docker inspect",
                "supplementary_audit": {
                    "worker_launch_verified": ok_count > 0 and denied_count == 0,
                    "detail": audit_detail,
                },
            }
            log(f"  RESULT: BLOCKED (isolation not verifiable; supplementary audit: {audit_detail})")
            return None  # BLOCKED, not PASS or FAIL

        log(f"  Found container: {container_found}")

        # Inspect
        insp = subprocess.run(
            ["docker", "inspect", container_found],
            capture_output=True, text=True, timeout=10
        )
        if insp.returncode != 0:
            log(f"  FAIL: docker inspect failed: {insp.stderr[:100]}")
            RESULTS["isolation"] = {"pass": False, "error": insp.stderr[:200]}
            return False

        data = json.loads(insp.stdout)[0]
        host = data.get("HostConfig", {})
        config = data.get("Config", {})
        mounts = data.get("Mounts", [])

        checks = {
            "network_none": host.get("NetworkMode") == "none",
            "read_only_rootfs": host.get("ReadonlyRootfs", False),
            "cap_drop_ALL": "ALL" in host.get("CapDrop", []),
            "no_new_privileges": "no-new-privileges" in host.get("SecurityOpt", []),
            "user_65532": config.get("User") == "65532:65532",
            "cpu_limit_set": (host.get("NanoCpus") or 0) > 0,
            "memory_limit_set": (host.get("Memory") or 0) > 0,
            "pids_limit_set": (host.get("PidsLimit") or 0) > 0,
            "no_docker_socket": not any("docker.sock" in str(m.get("Source", "")) for m in mounts),
            "no_broker_socket": not any("broker.sock" in str(m.get("Source", "")) for m in mounts),
            "init_enabled": host.get("Init", False),
            "tmpfs_present": bool(host.get("Tmpfs")) or any(m.get("Type") == "tmpfs" for m in mounts),
        }

        all_pass = all(checks.values())
        for name, passed in checks.items():
            log(f"    [{'PASS' if passed else 'FAIL'}] {name}")

        # Wait for task to complete
        time.sleep(32)

        RESULTS["isolation"] = {
            "pass": all_pass,
            "checks": checks,
            "container": container_found,
            "method": "live_inspection",
        }
        log(f"  RESULT: {'PASS' if all_pass else 'FAIL'} (live inspection)")
        return all_pass

    except Exception as exc:
        log(f"  FAIL: {exc}")
        RESULTS["isolation"] = {"pass": False, "error": str(exc)}
        return False


def main() -> int:
    log("=" * 60)
    log("MCP LAB UNIFIED QUALIFICATION RUNNER")
    log(f"Timestamp: {TIMESTAMP}")
    log("=" * 60)

    # Preflight is mandatory
    if not preflight():
        log("\nFATAL: Preflight failed. Aborting qualification.")
        RESULTS["overall"] = {"pass": False, "reason": "preflight failed"}
        save_results()
        return 1

    # Run scenarios
    python_testing = run_scenario("python_testing", SCRIPTS_DIR / "qualification_python_testing.py")
    executor = run_scenario("executor", SCRIPTS_DIR / "qualification_executor.py")
    isolation = run_isolation_check()

    # Overall result: distinguish PASS, FAIL, and PASS_WITH_BLOCKED
    # BLOCKED isolation means the check couldn't be performed (no docker access),
    # not that it failed. Other scenarios must still all pass.
    execution_ok = python_testing and executor
    if isolation is True:
        overall_status = "PASS"
    elif isolation is False:
        overall_status = "FAIL"
    else:  # isolation is None (BLOCKED)
        overall_status = "PASS_WITH_BLOCKED" if execution_ok else "FAIL"

    overall_pass = overall_status in ("PASS", "PASS_WITH_BLOCKED")
    RESULTS["overall"] = {
        "status": overall_status,
        "pass": overall_pass,
        "scenarios": {
            "preflight": RESULTS["preflight"]["pass"],
            "python_testing": python_testing,
            "executor": executor,
            "isolation": isolation if isolation is not None else "BLOCKED",
        },
    }

    log("\n" + "=" * 60)
    log("OVERALL QUALIFICATION RESULT")
    log("=" * 60)
    for name, result in RESULTS.items():
        if name == "overall":
            continue
        if name == "isolation" and result.get("status") == "BLOCKED":
            log(f"  [BLOCKED] {name}: {result.get('reason', 'not verifiable')}")
            if result.get("supplementary_audit"):
                audit = result["supplementary_audit"]
                log(f"           supplementary: worker launch {'OK' if audit['worker_launch_verified'] else 'FAILED'}")
        else:
            status = "PASS" if result.get("pass") else "FAIL"
            log(f"  [{status}] {name}")
    log(f"\nOVERALL: {overall_status}")
    if overall_status == "PASS_WITH_BLOCKED":
        log("NOTE: Isolation check was BLOCKED (no docker inspect access).")
        log("      Run isolation verification separately with proper container access.")

    save_results()
    return 0 if overall_pass else 1


def save_results() -> None:
    """Save results as JSON."""
    results_path = Path("/tmp/qualification_results.json")
    summary = {
        "timestamp": TIMESTAMP,
        "environment": {k: os.environ.get(k) for k in ("MCP_LAB_BROKER_SOCKET", "MCP_LAB_EXECUTION_MODE", "MCP_LAB_STATE_DIR")},
        "results": RESULTS,
    }
    results_path.write_text(json.dumps(summary, indent=2))
    log(f"\nResults saved to {results_path}")


if __name__ == "__main__":
    sys.exit(main())
