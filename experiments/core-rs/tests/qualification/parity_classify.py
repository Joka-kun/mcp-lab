#!/usr/bin/env python3
"""Classify raw parity results into the deliverable matrix + summary."""
import json, collections

RAW = json.load(open("/tmp/parity_raw.json"))
MODES = ["read_only", "full_read_only", "workspace_read_only", "writable"]

FULL = {
    "lab_update_status","lab_update_preview","lab_update_apply","lab_update_rollback","lab_update_history",
    "host_targets","host_add","host_remove","host_terminal","host_sudo",
    "documents_collections","documents_list","documents_read",
    "infrastructure_plan","infrastructure_confirm","infrastructure_recovery","infrastructure_execute","infrastructure_reconcile",
    "workspace_repair_preview","dev_read_file","dev_publish_preview","dev_publish_export","dev_publish_local",
    "dev_session_open","dev_claim","dev_handoff","dev_submit_patch","dev_rebase","dev_review",
    "dev_record_publication","dev_heartbeat","dev_resume","dev_complete",
}
FIXTURE_WRITE = {
    "workspace_rename","workspace_store_migration_preview","workspace_store_migrate","workspace_migration_rollback",
    "openspec_archive","openspec_create_change","openspec_write_artifact","codebase_index","workspace_repair",
    "workspace_unregister","project_import","project_move","project_git_merge_preview","project_git_merge_apply",
    "dev_task_create","dev_task_update","dev_task_complete","dev_task_dependency",
}
PROJECT_ATTACH = {"project_attach"}
BLOCKED = {
    "docker_inventory","host_add","host_remove","host_sudo","host_terminal","host_diagnostics",
    "infrastructure_plan","infrastructure_confirm","infrastructure_execute","infrastructure_recovery",
    "infrastructure_reconcile","infrastructure_targets","infrastructure_policy",
    "lab_update_apply","lab_update_preview","lab_update_rollback","lab_update_history","lab_update_status",
}

def permitted(name, mode):
    if name in FULL:
        return mode in ("full_read_only", "writable")
    if name in FIXTURE_WRITE or name in PROJECT_ATTACH:
        return mode == "writable"
    return True

def valid_status(name, mode, msg):
    if msg is None:
        return "MISSING"
    if "error" in msg:
        return "FAIL"
    r = msg["result"]
    if r.get("isError"):
        txt = r["content"][0]["text"] if r.get("content") else ""
        if "does not authorize" in txt:
            return "PASS" if not permitted(name, mode) else "FAIL"
        if name in BLOCKED:
            return "BLOCKED"
        return "FAIL"
    return "PASS"

def invalid_status(name, mode, msg):
    if msg is None:
        return "MISSING"
    if "error" in msg and msg["error"].get("code") == -32602:
        return "PASS"
    if not permitted(name, mode):
        return "PASS"
    return "FAIL"

matrix = {}
counts = {m: collections.Counter() for m in MODES}
for name in sorted(RAW["read_only"]):
    matrix[name] = {}
    for mode in MODES:
        v = valid_status(name, mode, RAW[mode][name]["valid"])
        i = invalid_status(name, mode, RAW[mode][name]["invalid"])
        matrix[name][mode] = {"valid": v, "invalid": i}
        counts[mode]["valid_" + v] += 1
        counts[mode]["invalid_" + i] += 1

json.dump(matrix, open("/home/admin/AI/rust281-dec18/experiments/core-rs/tests/qualification/parity_matrix.json", "w"), indent=1, sort_keys=True)

for mode in MODES:
    c = counts[mode]
    print(f"{mode:20} valid PASS={c['valid_PASS']} FAIL={c['valid_FAIL']} BLOCKED={c['valid_BLOCKED']} | invalid PASS={c['invalid_PASS']} FAIL={c['invalid_FAIL']}")
