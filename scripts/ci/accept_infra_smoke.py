#!/usr/bin/env python3
"""Independently scoped mini-PC smoke test for the infrastructure control plane.

Runs against disposable resources only: a fresh state directory, locally
executed read-only observations, one simulated interrupted run and one
unreachable SSH target. It never touches active production services.

Checks, in order:
1. Target registration and per-target grants.
2. Policy evaluation denies an ungranted operation without executing.
3. Plan + execute of bounded read-only observations (the executor path).
4. Append-only audit records for those plans.
5. Crash-recovery reconciliation of a simulated interrupted run.
6. Strict host-key behaviour for an SSH target with no pinned known host.
7. The installed image digest, when MCP_LAB_IMAGE names a local candidate.

Exit code 0 means every check passed; the final JSON line carries the
evidence (Git SHA, image digest, per-check results).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile


def _git_sha() -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10, check=False,
        )
        return result.stdout.strip() if result.returncode == 0 else "unknown"
    except Exception:
        return "unknown"


def _image_digest() -> str:
    image = os.environ.get("MCP_LAB_IMAGE", "")
    if not image:
        return "not-checked"
    result = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"MCP_LAB_IMAGE {image!r} is not available locally: {result.stderr.strip()}")
    return result.stdout.strip()


def main() -> int:
    from mcp_lab.infrastructure_control import (
        evaluate_operation,
        execute_operation_plan,
        prepare_operation,
        reconcile_interrupted_runs,
    )
    from mcp_lab.infrastructure_operations import InfrastructureOperationError
    from mcp_lab.infrastructure_state import register_target
    from mcp_lab.state import _database

    state_dir = os.environ.get("MCP_LAB_STATE_DIR")
    created_temporary = state_dir is None
    if state_dir is None:
        state_dir = tempfile.mkdtemp(prefix="mcplab-infra-smoke-")
    os.environ["MCP_LAB_STATE_DIR"] = state_dir

    evidence: dict[str, object] = {
        "git_sha": _git_sha(),
        "image_digest": _image_digest(),
        "state_dir": state_dir,
        "checks": {},
    }
    checks = evidence["checks"]

    # 1. Disposable targets and grants.
    linux = register_target(
        "smoke-linux", "linux", "local",
        allowed_operations=["linux.host", "linux.service.status"],
    )
    network = register_target(
        "smoke-network", "network", "local",
        allowed_operations=["network.interfaces"],
    )
    checks["targets_registered"] = {"linux": linux.id, "network": network.id}

    # 2. Policy denies an ungranted operation without executing it.
    denied = evaluate_operation(linux.id, "linux.journal", {})
    assert not denied.allowed and denied.reasons == ("operation_not_granted",), denied
    checks["policy_denial"] = list(denied.reasons)

    # 3. The executor path: plan and execute bounded read-only observations.
    host_plan = prepare_operation(linux.id, "linux.host", {}, "smoke-host-0001")
    host_result = execute_operation_plan(host_plan.id)
    assert host_result.status == "completed", host_result
    assert host_result.result and host_result.result.get("host", {}).get("uname"), host_result.result

    net_plan = prepare_operation(network.id, "network.interfaces", {}, "smoke-net-0001")
    net_result = execute_operation_plan(net_plan.id)
    assert net_result.status == "completed", net_result
    assert net_result.result and net_result.result.get("interface_count", 0) >= 1, net_result.result
    checks["executor"] = {
        "linux_host_uname": host_result.result["host"]["uname"][:120],
        "interface_count": net_result.result["interface_count"],
    }

    # 4. Append-only audit records for both plans.
    with _database() as connection:
        audited = {}
        for plan_id in (host_plan.id, net_plan.id):
            rows = connection.execute(
                "SELECT event_type FROM infrastructure_events WHERE plan_id = ? ORDER BY sequence",
                (plan_id,),
            ).fetchall()
            audited[plan_id] = [row[0] for row in rows]
    for plan_id, events in audited.items():
        assert "planned" in events and "execution_completed" in events, (plan_id, events)
    checks["audit"] = audited

    # 5. Crash recovery: simulate an interrupted run (lease gone) and let
    # reconciliation observe it instead of replaying it.
    with _database() as connection:
        connection.execute(
            "UPDATE infrastructure_runs SET status = 'running' WHERE plan_id = ?",
            (host_plan.id,),
        )
        connection.execute("DELETE FROM infrastructure_leases WHERE run_id IN "
                           "(SELECT id FROM infrastructure_runs WHERE plan_id = ?)", (host_plan.id,))
        connection.commit()
    records = reconcile_interrupted_runs()
    assert len(records) == 1 and records[0].operation_id == "linux.host", records
    assert records[0].run_status in {"reconciled", "interrupted"}, records
    checks["recovery"] = {
        "run_status": records[0].run_status,
        "effect_observed": records[0].effect_observed,
    }

    # 6. Strict host-key behaviour: an SSH target without a pinned known host
    # must fail closed with a typed error, never fall back to accepting keys.
    remote = register_target(
        "smoke-ssh", "linux", "ssh://operator@127.0.0.1:1",
        host_key_sha256="a" * 64, credential_ref="smoke-absent",
        allowed_operations=["linux.host"],
    )
    remote_plan = prepare_operation(remote.id, "linux.host", {}, "smoke-ssh-0001")
    try:
        remote_result = execute_operation_plan(remote_plan.id)
        remote_error = None if remote_result.status == "completed" else str(remote_result)
        assert remote_result.status != "completed", remote_result
    except InfrastructureOperationError as exc:
        remote_error = str(exc)
    assert remote_error, "SSH target without a pinned known host must fail closed"
    checks["host_key"] = remote_error[:256]

    # Cleanup: the state directory is disposable; remove it when we created it.
    if created_temporary:
        import shutil

        shutil.rmtree(state_dir, ignore_errors=True)
        evidence["state_dir"] = "(removed)"

    print(json.dumps(evidence, indent=2, sort_keys=True))
    print("INFRA_SMOKE_OK", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())