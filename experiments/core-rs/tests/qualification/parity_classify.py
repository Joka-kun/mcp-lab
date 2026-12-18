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
MATRIX = Path(os.environ.get("PARITY_MATRIX", Path(__file__).parent / "parity_matrix.json"))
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

# The isolated harness does not install native stores, OpenSpec or interactive sudo.
DEPENDENCIES = {"dev_heartbeat": "bd", "openspec_archive": "openspec",
                "openspec_create_change": "openspec", "host_sudo": "interactive_sudo"}
# Tools whose valid call mutates state, mirroring WRITE_TOOLS in parity_harness.py.
WRITE_TOOLS = {
    "workspace_rename", "workspace_store_migrate", "workspace_migration_rollback",
    "openspec_archive", "openspec_create_change", "openspec_write_artifact", "codebase_index",
    "workspace_repair", "workspace_unregister", "project_import", "project_move",
    "project_git_merge_apply", "dev_task_create", "dev_task_update", "dev_task_complete",
    "dev_task_dependency", "dev_submit_patch", "dev_claim", "dev_complete", "dev_handoff",
    "dev_heartbeat", "dev_publish_local", "dev_rebase", "dev_review", "dev_record_publication",
    "dev_resume", "infrastructure_plan", "infrastructure_confirm", "infrastructure_execute",
    "infrastructure_recovery",
    "host_add", "host_remove", "host_sudo", "infrastructure_reconcile",
    "dev_publish_export", "lab_update_apply", "lab_update_rollback", "lab_backup",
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


def denied(msg, name, invalid):
    if is_denial(msg):
        return True
    if msg and msg.get("error", {}).get("message") == "this connection does not authorize the requested write operation":
        return True
    # Some roles redact denial details. Require an identical response even
    # when a required field is missing, proving the gate preceded validation.
    return (_text(msg) == f"Error executing tool {name}" and invalid is not None
            and (msg.get("result") == invalid.get("result") or
                 (not CATALOG[name].get("required") and
                  invalid.get("error", {}).get("message") == "invalid parameters for tools/call")))


def structured(msg):
    return (msg or {}).get("result", {}).get("structuredContent", {})


def persisted(name, pc):
    if errored(pc["write"]) or errored(pc["readback"]):
        return False
    write, read = structured(pc["write"]), structured(pc["readback"])
    rows = read.get("result", [])
    if name.startswith("dev_task_"):
        task = write["task"]
        return any(all(row[k] == task[k] for k in ("id", "status", "title")) for row in rows)
    if name == "workspace_rename":
        return any(r["id"] == write["id"] and r["name"] == write["name"] for r in rows)
    if name == "workspace_unregister":
        return "result" in read and all(r["id"] != write["id"] for r in rows)
    if name == "codebase_index":
        return read.get("fresh") is True and read.get("receipt") == write
    return name == "openspec_create_change" and "parity-change" in read.get("changes", [])


def schema_ok(msg):
    return msg is not None and not ("error" in msg and msg["error"].get("code") == -32602)


def invalid_ok(msg):
    if msg is None:
        return False
    if "error" in msg:
        return msg["error"].get("code") == -32602
    return msg.get("result", {}).get("isError", False)


def functional_ok(msg, name, perm, invalid, missing):
    if not perm:
        return "EXPECTED_DENIAL" if denied(msg, name, invalid) else "FAIL"
    if not msg or "error" in msg or is_denial(msg):
        return "FAIL"
    if is_unimpl(msg):
        return "UNIMPLEMENTED"
    if structured(msg).get("status") == "unavailable":
        return "BLOCKED"
    if errored(msg):
        dependency = DEPENDENCIES.get(name)
        return "BLOCKED" if dependency in missing and _text(msg) == f"Error executing tool {name}" else "FAIL"
    if name == "infrastructure_execute" and structured(msg).get("run_id") != "previous-run":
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
    e2e_tools = {"dev_session_open", "dev_task_create", "dev_task_search"}
    task_id = structured(e2e.get("create")).get("task", {}).get("id")
    e2e_ok = (bool(structured(e2e.get("session")).get("session_id")) and task_id
              and any(row["id"] == task_id for row in structured(e2e.get("search")).get("result", [])))
    missing = entry.get("missing", [])
    for name in sorted(CATALOG):
        t = entry["tools"][name]
        valid, invalid, recovery = t["valid"], t["invalid"], t["recovery"]
        perm = permitted(name, mode)
        functional = functional_ok(valid, name, perm, invalid, missing)
        restored = functional_ok(recovery, name, perm, invalid, missing)
        cell = {
            "catalog": cat,
            "schema": ("N/A" if not perm and functional == "EXPECTED_DENIAL" else
                       ("PASS" if schema_ok(valid) and invalid_ok(invalid) else "FAIL")),
            "permission": ("FAIL" if not valid or is_denial(valid) else "PASS") if perm else functional,
            "functional": functional,
            "recovery": restored if invalid_ok(invalid) else "FAIL",
            "end_to_end": ("PASS" if e2e_ok else "FAIL") if mode == "writable" and name in e2e_tools else "N/A",
            "persistence": "N/A",
        }
        pc = entry["persistence"].get(name)
        if pc is not None:
            cell["persistence"] = "BLOCKED" if restored == "BLOCKED" else ("PASS" if persisted(name, pc) else "FAIL")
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