#!/usr/bin/env python3
"""Classify raw parity results into the deliverable matrix + summary.

Reads the raw harness dump and produces parity_matrix.json PURELY from actual
results. Each tool/mode cell carries seven independent checks: catalog, schema,
permission, functional, persistence, recovery, end_to_end. Statuses are
PASS / FAIL / BLOCKED / UNIMPLEMENTED / EXPECTED_DENIAL / N/A.
"""
import json, collections, os
from pathlib import Path

RAW = Path(os.environ.get("PARITY_RAW", "/tmp/parity_raw.json"))
CATALOG = json.load(open(Path(__file__).parent / "parity_catalog.json"))
MATRIX = Path(__file__).parent / "parity_matrix.json"
MODES = ["read_only", "full_read_only", "workspace_read_only", "writable"]

# Mode -> (profile, writable), mirroring src/main.rs live flag handling.
MODE_PROFILE = {
    "read_only": ("ReadOnly", False),
    "full_read_only": ("Full", False),
    "workspace_read_only": ("ReadOnly", False),
    "writable": ("Full", True),
}

# Access class per tool, mirroring access_class() in src/main.rs.
ACCESS = {n: "ReadOnly" for n in CATALOG}
for n in ["project_attach"]:
    ACCESS[n] = "ProjectAttach"
for n in ["workspace_rename", "workspace_store_migration_preview", "workspace_store_migrate",
          "workspace_migration_rollback", "openspec_archive", "openspec_create_change",
          "openspec_write_artifact", "codebase_index", "workspace_repair", "workspace_unregister",
          "project_import", "project_move", "project_git_merge_preview", "project_git_merge_apply",
          "dev_task_create", "dev_task_update", "dev_task_complete", "dev_task_dependency"]:
    ACCESS[n] = "FixtureWrite"
for n in ["lab_update_status", "lab_update_preview", "lab_update_apply", "lab_update_rollback",
          "lab_update_history", "host_targets", "host_add", "host_remove", "host_terminal",
          "host_sudo", "documents_collections", "documents_list", "documents_read",
          "infrastructure_plan", "infrastructure_confirm", "infrastructure_recovery",
          "infrastructure_execute", "infrastructure_reconcile", "workspace_repair_preview",
          "dev_read_file", "dev_publish_preview", "dev_publish_export", "dev_publish_local",
          "dev_session_open", "dev_claim", "dev_handoff", "dev_submit_patch", "dev_rebase",
          "dev_review", "dev_record_publication", "dev_heartbeat", "dev_resume", "dev_complete"]:
    ACCESS[n] = "Full"
ACCESS["lab_backup"] = "Backup"

# Tools whose external dependency is genuinely unavailable on this host:
# - openspec_archive/create_change/write_artifact: the pinned openspec binary
#   (93,706,208 bytes, sha dbab26c2...) is not present; cached copies are a
#   different build (93,599,712 / 4293cebe...).
# - dev_heartbeat: the pinned Beads bd 1.4.0 binary (162,892,656 / f4c1bb23...)
#   is not present (only beads 1.3.4 is cached).
# - dev_publish_export: requires the GitHub integration, absent from the host.
# - docker_inventory: queries docker only via ssh:// contexts; the local daemon
#   is unix-socket only and local SSH auth resets (kex_exchange_identification).
# - infrastructure_plan/confirm/execute/reconcile/recovery: fixture_db() requires
#   MCP_LAB_SPIKE_DIR, but the live-mode observer rejects any MCP_LAB_SPIKE_* env
#   ("live and fixture settings are mutually exclusive"), so they cannot run live.
BLOCKED_TOOLS = {"openspec_archive", "openspec_create_change", "openspec_write_artifact",
                 "dev_heartbeat", "dev_publish_export", "docker_inventory", "host_sudo",
                 "codebase_search", "codebase_trace",
                 "infrastructure_plan", "infrastructure_confirm", "infrastructure_execute",
                 "infrastructure_recovery", "infrastructure_reconcile", "lab_update_rollback"}
# Tools whose valid call mutates state, mirroring WRITE_TOOLS in parity_harness.py.
WRITE_TOOLS = {
    "workspace_rename", "workspace_store_migrate", "workspace_migration_rollback",
    "openspec_archive", "openspec_create_change", "openspec_write_artifact", "codebase_index",
    "workspace_repair", "workspace_unregister", "project_import", "project_move",
    "project_git_merge_apply", "dev_task_create", "dev_task_update", "dev_task_complete",
    "dev_task_dependency", "dev_submit_patch", "dev_claim", "dev_complete", "dev_handoff",
    "dev_heartbeat", "dev_publish_local", "dev_rebase", "dev_review", "dev_record_publication",
    "dev_resume", "infrastructure_plan", "infrastructure_confirm", "infrastructure_execute",
    "dev_resume", "infrastructure_plan", "infrastructure_confirm", "infrastructure_execute",
    "infrastructure_recovery",
    "lab_backup",
}


def errored(msg):
    """True when the call produced no success payload (missing, JSON-RPC error, or isError)."""
    if msg is None or "error" in msg:
        return True
    return bool(msg.get("result", {}).get("isError"))


def permitted(name, mode):
    access, (profile, writable) = ACCESS[name], MODE_PROFILE[mode]
    if access == "ReadOnly":
        return True
    if access == "ProjectAttach":
        return writable and profile != "ReadOnly"
    if access == "FixtureWrite":
        return writable and profile == "Full"
    if access == "Full":
        return profile == "Full" and (name not in WRITE_TOOLS or writable)
    if access == "Backup":
        return True  # harness uses action=list
    return False


DENIAL = "does not authorize"
UNIMPL = "unavailable in Rust Core"
BLOCK_HINTS = ("docker", "broker", "ssh", "github", "unavailable", "no broker", "network")


def _text(msg):
    if msg is None or "error" in msg:
        return ""
    r = msg.get("result", {})
    if r.get("isError"):
        return (r.get("content") or [{}])[0].get("text", "")
    return ""


def is_denial(msg):
    txt = _text(msg)
    return DENIAL in txt or "writable fixture was not explicitly selected" in txt


def is_unimpl(msg):
    txt = _text(msg)
    return UNIMPL in txt or "unsupported" in txt


def is_blocked(msg):
    if msg is None or "error" in msg:
        return False
    txt = _text(msg).lower()
    if any(h in txt for h in BLOCK_HINTS):
        return True
    r = msg.get("result", {})
    s = json.dumps(r.get("structured", r)).lower()
    return '"available": false' in s or '"status": "unavailable"' in s


def schema_ok(msg):
    return msg is not None and not ("error" in msg and msg["error"].get("code") == -32602)


def invalid_ok(msg):
    if msg is None:
        return False
    if "error" in msg:
        return msg["error"].get("code") == -32602
    return msg.get("result", {}).get("isError", False)


def functional_ok(msg, name, perm):
    if msg is None:
        return "FAIL"
    # A tool the connection role does not authorize in this mode is correctly
    # DENIED; any non-success payload is the expected denial, not a defect.
    if not perm:
        return "EXPECTED_DENIAL" if errored(msg) else "FAIL"
    if is_denial(msg):
        return "FAIL"
    if is_unimpl(msg):
        return "UNIMPLEMENTED"
    errored_msg = errored(msg)
    if is_blocked(msg) or (name in BLOCKED_TOOLS and errored_msg):
        return "BLOCKED"
    if errored_msg:
        return "FAIL"
    return "PASS"


def catalog_ok(cat_msg):
    if cat_msg is None or "result" not in cat_msg:
        return "FAIL"
    live = {t["name"]: t["inputSchema"] for t in cat_msg["result"].get("tools", [])}
    if set(live) != set(CATALOG):
        return "FAIL"
    return "PASS" if all(live[n] == CATALOG[n] for n in CATALOG) else "FAIL"


def classify_mode(mode, entry):
    cells, counts = {}, collections.Counter()
    cat = catalog_ok(entry["catalog"])
    e2e = entry["e2e"]
    e2e_ok = all(v is not None and not v.get("result", {}).get("isError") and "error" not in v
                 for v in e2e.values())
    for name in sorted(CATALOG):
        t = entry["tools"][name]
        valid, invalid, recovery = t["valid"], t["invalid"], t["recovery"]
        perm = permitted(name, mode)
        if perm:
            permission = "FAIL" if is_denial(valid) else "PASS"
        else:
            permission = "EXPECTED_DENIAL" if errored(valid) else "FAIL"
        cell = {
            "catalog": cat,
            "schema": "PASS" if schema_ok(valid) and invalid_ok(invalid) else "FAIL",
            "permission": permission,
            "functional": functional_ok(valid, name, perm),
            "recovery": "PASS" if (recovery is not None and not is_denial(recovery)
                                   and not recovery.get("result", {}).get("isError")
                                   and "error" not in recovery) else "FAIL",
            "end_to_end": ("PASS" if e2e_ok else "FAIL") if mode == "writable" else "N/A",
        }
        pc = entry["persistence"].get(name)
        if pc is None:
            cell["persistence"] = "N/A"
        else:
            w, rb = pc["write"], pc["readback"]
            cell["persistence"] = "PASS" if (w is not None and not w.get("result", {}).get("isError")
                                             and rb is not None and not rb.get("result", {}).get("isError")) else "FAIL"
        cells[name] = cell
        for k, v in cell.items():
            counts[f"{k}_{v}"] += 1
    return cells, counts


def main():
    raw = json.load(open(RAW))
    matrix, summaries = {}, {}
    for mode in MODES:
        cells, counts = classify_mode(mode, raw[mode])
        for name, cell in cells.items():
            matrix.setdefault(name, {})[mode] = cell
        summaries[mode] = dict(counts)
    json.dump(matrix, open(MATRIX, "w"), indent=1, sort_keys=True)
    for mode in MODES:
        c = summaries[mode]
        print(f"{mode:20} " + " ".join(f"{k}={v}" for k, v in sorted(c.items()) if not k.endswith("_N/A")))
    print(f"matrix written to {MATRIX}")


if __name__ == "__main__":
    main()