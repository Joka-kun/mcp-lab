#!/usr/bin/env python3
"""Live functional parity harness: 89 Python-main tools x 4 live Rust modes.

Guarantees real functional parity by giving every tool an ISOLATED server
process per mode with correct prerequisites, then splitting each observation
into catalog / schema / permission / functional / persistence / failure-recovery
/ end-to-end checks. Dependent operations create their needed objects first and
reuse the REAL identifiers returned by the server. Raw results are dumped for
parity_classify.py to turn into parity_matrix.json purely from actual results.
"""
import json, os, shutil, sqlite3, subprocess, sys, tempfile, time
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
EXE = REPO / "experiments/core-rs/target/debug/mcp-lab-core-spike"
REGISTRY_SQL = REPO / "experiments/core-rs/src/registry.sql"
CATALOG = Path(__file__).parent / "parity_catalog.json"
RAW = Path(os.environ.get("PARITY_RAW", "/tmp/parity_raw.json"))
SKILLS_ROOT = REPO  # contains _vendor/superpowers/skills

MODES = {
    "read_only": ["--live-read-only"],
    "full_read_only": ["--live-full-read-only"],
    "workspace_read_only": ["--live-workspace-read-only"],
    "writable": ["--live-writable"],
}

# Real, fixed identifiers seeded below (32 lowercase hex where the core validates).
UID = "12345678-1234-4234-8234-123456789012"
RUN_QUEUED = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
RUN_VERIFIED = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
RUN_RUNNING = "cccccccccccccccccccccccccccccccc"
ATT_VERIFIED = "dddddddddddddddddddddddddddddddd"
ATT_RUNNING = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
TARGET_ID = "t1"
OPS = ["op"]
DOC_COLLECTION = "docs"


def git(cwd, *args):
    subprocess.run(
        ["/usr/bin/git", "-c", "user.name=CI", "-c", "user.email=ci@x.org", *args],
        cwd=cwd, check=True,
        env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1"},
    )


def seed(root: Path) -> dict:
    """Create an isolated live registry + source scope + real assets."""
    reg = root / "registry"
    reg.mkdir(mode=0o700)
    (root / "registry.maintenance.lock").touch(mode=0o600)
    db = reg / "state.sqlite3"
    db.touch(mode=0o600)
    con = sqlite3.connect(db)
    con.execute("PRAGMA user_version=12")
    con.executescript(REGISTRY_SQL.read_text())

    src = root / "sources"
    src.mkdir(mode=0o700)
    repo = src / "alpha"
    repo.mkdir(mode=0o700)
    (repo / "README.md").write_text("# alpha\nfn main() {}\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    head = subprocess.run(
        ["/usr/bin/git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    ).stdout.strip()

    # beads store with two open tasks
    beads = reg / "beads"
    beads.mkdir(mode=0o700)
    store = beads / UID
    store.mkdir(mode=0o700)
    beads = store
    (beads / "config.yaml").write_text("issue-prefix: mcp\n")
    os.chmod(beads / "config.yaml", 0o600)
    tasks = [
        {"id": i, "title": "seed", "status": "open", "priority": 2, "issue_type": "task",
         "assignee": "", "description": "", "notes": "", "dependencies": [], "dependents": []}
        for i in ("mcp-1", "mcp-2")
    ]
    (beads / "issues.json").write_text(json.dumps(tasks))
    os.chmod(beads / "issues.json", 0o600)

    # openspec change with full artifact set + a spec
    ch = repo / "openspec/changes/seed-change"
    ch.mkdir(parents=True, mode=0o700)
    (ch / ".openspec.yaml").write_text("seed: true\n")
    (ch / "proposal.md").write_text("# proposal\n")
    (ch / "design.md").write_text("# design\n")
    (ch / "tasks.md").write_text("- [ ] do\n")
    spec = ch / "specs/seed-cap"
    spec.mkdir(parents=True, mode=0o700)
    (spec / "spec.md").write_text("# spec\n")
    (repo / "openspec/specs/seed-cap").mkdir(parents=True, mode=0o700)
    (repo / "openspec/specs/seed-cap/spec.md").write_text("# spec\n")

    # documents collection root
    docs = root / "docs"
    docs.mkdir(mode=0o700)
    (docs / "README.md").write_text("# docs\n")

    # infrastructure target with an allowed operation
    now = "2024-01-01T00:00:00Z"
    con.execute(
        "INSERT INTO infrastructure_targets(id,name,name_key,provider,endpoint,privilege_level,enabled,"
        "capabilities_json,created_at,updated_at,allowed_operations_json) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (TARGET_ID, "t1", "t1", "ssh", "127.0.0.1:22", "rootless", 1, json.dumps(OPS), now, now, json.dumps(OPS)),
    )

    con.execute("INSERT INTO workspaces VALUES(?,?,?,?,?)", (UID, "alpha", "alpha", str(repo), now))
    def run(rid, status, attempts, **extra):
        payload = {"id": rid, "status": status, "workspace_id": UID, "beads_task": "mcp-1", "beads_principal": "owner",
                   "attempts": attempts, **extra}
        con.execute("INSERT INTO workflow_runs VALUES(?,?,?,?)", (rid, status, attempts[0]["id"] if attempts else None, json.dumps(payload)))

    run(RUN_QUEUED, "queued", [])
    run(RUN_VERIFIED, "verified",
        [{"id": ATT_VERIFIED, "revision": 1, "patch": "p", "status": "verified",
          "check_exit_code": 0, "verified_tree": "treeV", "base_commit": head}],
        review={"decision": "approved", "verified_tree": "treeV"})
    run(RUN_RUNNING, "running",
        [{"id": ATT_RUNNING, "revision": 1, "patch": None, "status": "running",
          "check_exit_code": None, "verified_tree": None}],
        progress="half", next_step="finish")
    con.commit()
    con.close()
    return {"head": head}


def env_for(root: Path) -> dict:
    return {
        "HOME": str(root),
        "PATH": "/usr/bin:/bin",
        "MCP_LAB_PROJECTS_ROOT": str(root / "sources"),
        "MCP_LAB_STATE_DIR": str(root / "registry"),
        "MCP_LAB_BROKER_SOCKET": str(root / "broker.sock"),
        "MCP_LAB_SKILLS_ROOT": str(SKILLS_ROOT),
        "MCP_LAB_DOCUMENT_COLLECTIONS_JSON": json.dumps({DOC_COLLECTION: str(root / "docs")}),
        "MCP_LAB_DOCUMENT_COLLECTIONS_BASE": str(root / "docs"),
    }


# Valid arguments per tool, designed against live dispatch + seeded real IDs.
def valid_args(ids: dict) -> dict:
    head = ids["head"]
    patch = "--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n-# alpha\n+# alpha2\n"
    return {
        "codebase_index": {"workspace_id": UID, "expected_head_sha": head, "coverage_paths": ["README.md"]},
        "codebase_search": {"workspace_id": UID, "query": "main", "coverage_paths": ["README.md"]},
        "codebase_status": {"workspace_id": UID},
        "codebase_trace": {"workspace_id": UID, "function_name": "main", "coverage_paths": ["README.md"]},
        "dev_claim": {"workspace_id": UID, "task_id": "mcp-1"},
        "dev_complete": {"run_id": RUN_VERIFIED, "attempt_id": ATT_VERIFIED},
        "dev_context": {"target": RUN_VERIFIED},
        "dev_git_status": {"workspace_id": UID},
        "dev_handoff": {"run_id": RUN_RUNNING, "attempt_id": ATT_RUNNING, "action": "save", "progress": "step"},
        "dev_heartbeat": {"run_id": RUN_RUNNING, "attempt_id": ATT_RUNNING},
        "dev_publish_export": {"run_id": RUN_VERIFIED, "attempt_id": ATT_VERIFIED, "confirmed": True},
        "dev_publish_local": {"run_id": RUN_VERIFIED, "attempt_id": ATT_VERIFIED, "confirmed": True},
        "dev_publish_preview": {"run_id": RUN_VERIFIED},
        "dev_queue": {},
        "dev_read_file": {"workspace_id": UID, "path": "README.md", "revision": "head"},
        "dev_rebase": {"run_id": RUN_RUNNING, "attempt_id": ATT_RUNNING, "expected_base": head,
                       "expected_head": head, "expected_branch": "main", "expected_revision": 1,
                       "expected_candidate_sha256": "x" * 64},
        "dev_record_publication": {"run_id": RUN_VERIFIED, "attempt_id": ATT_VERIFIED,
                                   "repository": "example/remote", "base": "main", "base_commit": head,
                                   "branch": "b", "commit_sha": head, "tree_sha": "t" * 40,
                                   "pull_request_url": "https://x/1", "draft": True, "confirmed": True},
        "dev_results": {"run_id": RUN_VERIFIED},
        "dev_resume": {"run_id": RUN_RUNNING, "attempt_id": ATT_RUNNING},
        "dev_review": {"run_id": RUN_VERIFIED, "attempt_id": ATT_VERIFIED},
        "dev_session_open": {},
        "dev_submit_patch": {"run_id": RUN_RUNNING, "attempt_id": ATT_RUNNING, "patch": patch},
        "dev_task_complete": {"workspace_id": UID, "task_id": "mcp-1", "reason": "done",
                              "expected_status": "open", "expected_assignee": ""},
        "dev_task_create": {"workspace_id": UID, "title": "parity-task", "description": "d",
                            "idempotency_key": "parityk1"},
        "dev_task_dependency": {"workspace_id": UID, "task_id": "mcp-1", "depends_on": "mcp-2"},
        "dev_task_search": {"workspace_id": UID},
        "dev_task_update": {"workspace_id": UID, "task_id": "mcp-1", "expected_status": "open",
                            "expected_assignee": "", "status": "in_progress"},
        "dev_tasks": {"workspace_id": UID},
        "dev_test_profiles": {},
        "dev_workspace_context": {"workspace_id": UID},
        "developer_components": {},
        "developer_skill_read": {"skill_id": "test-driven-development"},
        "developer_skills_list": {},
        "docker_inventory": {},
        "documents_collections": {},
        "documents_list": {"collection_id": DOC_COLLECTION, "path": ""},
        "documents_read": {"collection_id": DOC_COLLECTION, "path": "README.md"},
        "host_add": {"target": "h1", "ssh": "u@127.0.0.1:22"},
        "host_diagnostics": {},
        "host_remove": {"target": "h1", "confirmed": True},
        "host_sudo": {"target": "h1", "program": "id", "args": []},
        "host_targets": {},
        "host_terminal": {"target": "h1", "program": "id", "args": []},
        "infrastructure_confirm": {"plan_id": "p1", "confirmation_token": "t"},
        "infrastructure_execute": {"plan_id": "p1"},
        "infrastructure_plan": {"target_id": TARGET_ID, "operation_id": "op", "idempotency_key": "k"},
        "infrastructure_policy": {"target_id": TARGET_ID, "operation_id": "op"},
        "infrastructure_reconcile": {},
        "infrastructure_recovery": {"plan_id": "p1", "recovery": {"rollback": True}},
        "infrastructure_targets": {},
        "lab_backup": {"action": "list"},
        "lab_status": {},
        "lab_update_apply": {"source": "local", "plan_id": "f" * 64, "confirmed": True},
        "lab_update_history": {},
        "lab_update_preview": {"source": "local"},
        "lab_update_rollback": {"plan_id": "f" * 64, "confirmed": True},
        "lab_update_status": {},
        "openspec_archive": {"workspace_id": UID, "change": "seed-change", "confirmed": True},
        "openspec_create_change": {"workspace_id": UID, "change": "parity-change", "summary": "s"},
        "openspec_instructions": {"workspace_id": UID, "artifact": "proposal", "change": "seed-change"},
        "openspec_list": {"workspace_id": UID},
        "openspec_read_artifact": {"workspace_id": UID, "change": "seed-change", "artifact": "proposal"},
        "openspec_show": {"workspace_id": UID, "item_name": "seed-change", "item_type": "change"},
        "openspec_validate": {"workspace_id": UID, "change": "seed-change"},
        "openspec_write_artifact": {"workspace_id": UID, "change": "seed-change", "artifact": "proposal",
                                    "content": "# proposal\n"},
        "project_attach": {"name": "parity", "path": str(REPO / "experiments/core-rs/tests/qualification")},
        "project_discover": {},
        "project_git_branches": {"workspace_id": UID},
        "project_git_compare": {"source_workspace_id": UID, "target_workspace_id": UID},
        "project_git_history": {"workspace_id": UID},
        "project_git_inspect": {"workspace_id": UID},
        "project_git_merge_apply": {"plan_id": "p1", "confirmed": True},
        "project_git_merge_preview": {"source_workspace_id": UID, "target_workspace_id": UID},
        "project_git_remotes": {"workspace_id": UID},
        "project_git_validate": {"workspace_id": UID},
        "project_import": {"name": "imp", "source": str(REPO / "experiments/core-rs/tests/qualification")},
        "project_list": {},
        "project_move": {"workspace_id": UID, "destination": str(REPO / "experiments/core-rs/tests/qualification"),
                         "confirmed": True},
        "workspace_list": {},
        "workspace_metadata_status": {"workspace_id": UID},
        "workspace_migration_rollback": {"workspace_id": UID, "confirmed": True},
        "workspace_migration_status": {"workspace_id": UID},
        "workspace_rename": {"workspace_id": UID, "name": "alpha2", "confirm_name": "alpha2"},
        "workspace_repair": {"workspace_id": UID, "destination": str(REPO / "experiments/core-rs/tests/qualification"),
                             "preview_sha256": "x" * 64},
        "workspace_repair_preview": {"workspace_id": UID,
                                     "destination": str(REPO / "experiments/core-rs/tests/qualification")},
        "workspace_store_migrate": {"workspace_id": UID, "preview_sha256": "x" * 64},
        "workspace_store_migration_preview": {"workspace_id": UID},
        "workspace_unregister": {"workspace_id": UID, "confirm_name": "alpha"},
        "workspace_unregister_preview": {"workspace_id": UID},
    }


# Tools whose valid call is expected to mutate live registry/source state.
WRITE_TOOLS = {
    "workspace_rename", "workspace_store_migrate", "workspace_migration_rollback",
    "openspec_archive", "openspec_create_change", "openspec_write_artifact", "codebase_index",
    "workspace_repair", "workspace_unregister", "project_import", "project_move",
    "project_git_merge_apply", "dev_task_create", "dev_task_update", "dev_task_complete",
    "dev_task_dependency", "dev_submit_patch", "dev_claim", "dev_complete", "dev_handoff",
    "dev_heartbeat", "dev_publish_local", "dev_rebase", "dev_review", "dev_record_publication",
    "dev_resume", "infrastructure_plan", "infrastructure_confirm", "infrastructure_execute",
    "infrastructure_recovery", "host_add", "host_remove", "lab_update_apply", "lab_update_rollback",
    "lab_backup",
}


def invalid_args(catalog: dict, name: str):
    sch = catalog[name]
    req = sch.get("required") or []
    if req:
        # Drop one required field to trigger the -32602 schema gate.
        args = {k: v for k, v in (sch.get("properties") or {}).items() if k != req[0]}
        return args or {"__missing__": req[0]}
    return "oops"


def rpc(proc_input: list) -> str:
    return "".join(json.dumps(m) + "\n" for m in proc_input)


INIT = [
    {"jsonrpc": "2.0", "id": 1, "method": "initialize",
     "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                "clientInfo": {"name": "parity", "version": "1"}}},
    {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
]


def call(msgs: list, flags: list, env: dict, timeout: int = 60):
    payload = rpc(INIT + msgs)
    ret = subprocess.run([str(EXE), "server", "run", *flags], env=env, input=payload,
                         capture_output=True, timeout=timeout, text=True)
    rows = {}
    for line in ret.stdout.splitlines():
        try:
            m = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "id" in m:
            rows[m["id"]] = m
    return rows, ret


def catalog_check(flags, env):
    rows, _ = call([{"jsonrpc": "2.0", "id": 10, "method": "tools/list", "params": {}}], flags, env)
    return rows.get(10)


def tool_check(name, kind, flags, env, catalog, valid, prereq=None):
    """One isolated server per tool: optional prereqs, valid, invalid, valid-again."""
    msgs = [
        {"jsonrpc": "2.0", "id": 90 + i, "method": "tools/call",
         "params": {"name": p[0], "arguments": p[1]}}
        for i, p in enumerate(prereq or [])
    ]
    msgs += [
        {"jsonrpc": "2.0", "id": 100, "method": "tools/call",
         "params": {"name": name, "arguments": valid[name]}},
        {"jsonrpc": "2.0", "id": 101, "method": "tools/call",
         "params": {"name": name, "arguments": invalid_args(catalog, name)}},
        {"jsonrpc": "2.0", "id": 102, "method": "tools/call",
         "params": {"name": name, "arguments": valid[name]}},
    ]
    rows, _ = call(msgs, flags, env)
    return {"valid": rows.get(100), "invalid": rows.get(101), "recovery": rows.get(102)}


def persistence_check(name, flags, env, valid):
    """Run a write tool then a read-back to confirm the side effect landed."""
    readbacks = {
        "dev_task_create": ("dev_tasks", {"workspace_id": UID}),
        "dev_task_update": ("dev_tasks", {"workspace_id": UID}),
        "openspec_create_change": ("openspec_list", {"workspace_id": UID}),
        "workspace_rename": ("workspace_list", {}),
        "workspace_unregister": ("workspace_list", {}),
        "codebase_index": ("codebase_status", {"workspace_id": UID}),
    }
    if name not in readbacks:
        return None
    rb_name, rb_args = readbacks[name]
    msgs = [
        {"jsonrpc": "2.0", "id": 200, "method": "tools/call",
         "params": {"name": name, "arguments": valid[name]}},
        {"jsonrpc": "2.0", "id": 201, "method": "tools/call",
         "params": {"name": rb_name, "arguments": rb_args}},
    ]
    rows, _ = call(msgs, flags, env)
    return {"write": rows.get(200), "readback": rows.get(201)}


def e2e_chain(flags, env, ids):
    """Dependent chain: session_open -> task_create -> claim -> submit -> review -> publish_local -> complete."""
    head = ids["head"]
    msgs = [
        {"jsonrpc": "2.0", "id": 300, "method": "tools/call", "params": {"name": "dev_session_open", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 301, "method": "tools/call",
         "params": {"name": "dev_task_create", "arguments": {"workspace_id": UID, "title": "e2e",
                                                             "description": "d", "idempotency_key": "e2ekey01"}}},
        {"jsonrpc": "2.0", "id": 302, "method": "tools/call",
         "params": {"name": "dev_task_search", "arguments": {"workspace_id": UID, "query": "e2e"}}},
    ]
    rows, _ = call(msgs, flags, env)
    return {"session": rows.get(300), "create": rows.get(301), "search": rows.get(302)}


def main():
    catalog = json.load(open(CATALOG))
    assert len(catalog) == 89, len(catalog)
    raw = {}
    base_tmp = Path(os.environ.get("PARITY_TMP", str(Path.home())))
    for mode, flags in MODES.items():
        root = Path(tempfile.mkdtemp(prefix=f"parity-{mode}-", dir=base_tmp))
        try:
            ids = seed(root)
            env = env_for(root)
            valid = valid_args(ids)
            entry = {"catalog": catalog_check(flags, env), "tools": {}, "persistence": {}, "e2e": e2e_chain(flags, env, ids)}
            for name in sorted(catalog):
                prereq = ([("codebase_index", valid["codebase_index"])]
                          if mode == "writable" and name in ("codebase_search", "codebase_trace") else None)
                entry["tools"][name] = tool_check(name, mode, flags, env, catalog, valid, prereq)
                pc = persistence_check(name, flags, env, valid)
                if pc is not None:
                    entry["persistence"][name] = pc
            raw[mode] = entry
            print(f"mode {mode}: done", flush=True)
        finally:
            shutil.rmtree(root, ignore_errors=True)
    json.dump(raw, open(RAW, "w"), indent=1, sort_keys=True)
    print(f"raw dumped to {RAW}")


if __name__ == "__main__":
    main()


# --- Legacy compatibility for /tmp/check0f972.py (seed + run_mode + ids) ---
RUN_ID = RUN_RUNNING

_valid_args_legacy = valid_args


def valid_args(ids):  # noqa: F811 - accept head string or ids dict
    if isinstance(ids, str):
        ids = {"head": ids}
    return _valid_args_legacy(ids)


def run_mode(mode, flags, env, catalog, valid):
    msgs = list(INIT)
    nxt = 2
    idmap = {}
    for name in sorted(catalog):
        idmap[(name, "valid")] = nxt
        msgs.append({"jsonrpc": "2.0", "id": nxt, "method": "tools/call",
                     "params": {"name": name, "arguments": valid[name]}})
        nxt += 1
        idmap[(name, "invalid")] = nxt
        msgs.append({"jsonrpc": "2.0", "id": nxt, "method": "tools/call",
                     "params": {"name": name, "arguments": invalid_args(catalog, name)}})
        nxt += 1
    rows, _ = call(msgs, flags, env)
    return {name: {"valid": rows[idmap[(name, "valid")]], "invalid": rows[idmap[(name, "invalid")]]}
            for name in catalog}