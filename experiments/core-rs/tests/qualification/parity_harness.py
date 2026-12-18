#!/usr/bin/env python3
"""Live functional parity harness: 89 Python-main tools x 4 live Rust modes.

Seeds a fixture registry (real git repo Alpha, beads tasks, openspec change,
workflow run), then for every tool issues a valid authorized call and an
invalid-arg call against the live Rust Core in each mode. Dumps raw results
and a preliminary matrix.
"""
import json, os, subprocess, sqlite3, sys, tempfile
from pathlib import Path
REPO = Path(__file__).resolve().parents[4]

EXE = REPO / "experiments/core-rs/target/debug/mcp-lab-core-spike"
REGISTRY_SQL = REPO / "experiments/core-rs/src/registry.sql"

UID = "12345678-1234-4234-8234-123456789012"
RUN_ID = "abcdef0123456789abcdef0123456789"
ATTEMPT = "att0000000000000000000000000000000000000000000000000000000001"

MODES = {
    "read_only": ["--live-read-only"],
    "full_read_only": ["--live-full-read-only"],
    "workspace_read_only": ["--live-workspace-read-only"],
    "writable": ["--live-writable"],
}

def git(cwd, *args):
    subprocess.run(["/usr/bin/git", "-c", "user.name=CI", "-c", "user.email=ci@x.org", *args],
                   cwd=cwd, check=True, env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1"})


def seed(root: Path):
    reg = root / "registry"
    reg.mkdir(mode=0o700)
    (root / "registry.maintenance.lock").touch(mode=0o600)
    db = reg / "state.sqlite3"
    db.touch(mode=0o600)
    con = sqlite3.connect(db)
    con.execute("PRAGMA user_version=12")
    con.executescript(REGISTRY_SQL.read_text())
    # workspace alpha with real git repo under MCP_LAB_PROJECTS_ROOT
    src = root / "sources"
    src.mkdir(mode=0o700)
    repo = src / "alpha"
    repo.mkdir(mode=0o700)
    (repo / "README.md").write_text("# alpha\nfn main() {}\n")
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    # beads store
    beads = reg / "beads" / UID
    beads.mkdir(parents=True, mode=0o700)
    (beads / "config.yaml").write_text("issue-prefix: mcp\n")
    tasks = [{"id": i, "title": "seed", "status": "open", "priority": 2, "issue_type": "task",
              "assignee": "", "description": "", "notes": "", "dependencies": [], "dependents": []}
             for i in ("mcp-1", "mcp-2")]
    (beads / "issues.json").write_text(json.dumps(tasks))
    # openspec change + spec
    ch = repo / "openspec/changes/seed-change"
    ch.mkdir(parents=True, mode=0o700)
    (ch / ".openspec.yaml").write_text("seed: true\n")
    (repo / "openspec/specs/seed-cap").mkdir(parents=True, mode=0o700)
    con.execute("INSERT INTO workspaces VALUES(?,?,?,?,?)", (UID, "alpha", "alpha", str(repo), "2024-01-01T00:00:00Z"))
    con.execute("INSERT INTO projects VALUES(?,?,?,?,?)", ("p-alpha", "alpha-proj", UID, "example/remote", "origin"))
    con.execute("INSERT INTO workflow_runs VALUES(?,?,?,?)",
                (RUN_ID, "queued", None, json.dumps({"workspace_id": UID})))
    con.commit()
    con.close()
    return head


# valid arguments per tool (designed against origin/main schemas + fixture data)
def valid_args(head):
    a = {
        "codebase_index": {"workspace_id": UID, "expected_head_sha": head, "coverage_paths": ["README.md"]},
        "codebase_search": {"workspace_id": UID, "query": "main", "coverage_paths": ["README.md"]},
        "codebase_status": {"workspace_id": UID},
        "codebase_trace": {"workspace_id": UID, "function_name": "main", "coverage_paths": ["README.md"]},
        "dev_claim": {"workspace_id": UID, "task_id": "mcp-1", "profile_id": "local"},
        "dev_complete": {"run_id": RUN_ID, "attempt_id": ATTEMPT},
        "dev_context": {"target": f"run:{RUN_ID}"},
        "dev_git_status": {"workspace_id": UID},
        "dev_handoff": {"run_id": RUN_ID, "attempt_id": ATTEMPT, "action": "save"},
        "dev_heartbeat": {"run_id": RUN_ID, "attempt_id": ATTEMPT},
        "dev_publish_export": {"run_id": RUN_ID, "attempt_id": ATTEMPT},
        "dev_publish_local": {"run_id": RUN_ID, "attempt_id": ATTEMPT, "confirmed": True},
        "dev_publish_preview": {"run_id": RUN_ID},
        "dev_queue": {},
        "dev_read_file": {"workspace_id": UID, "path": "README.md", "revision": "head"},
        "dev_rebase": {"run_id": RUN_ID, "attempt_id": ATTEMPT, "expected_base": head, "expected_head": head,
                       "expected_branch": "main", "expected_revision": head, "expected_candidate_sha256": "x" * 64},
        "dev_record_publication": {"run_id": RUN_ID, "attempt_id": ATTEMPT, "repository": "example/remote",
                                   "base": "main", "base_commit": head, "branch": "b", "commit_sha": head,
                                   "tree_sha": head, "pull_request_url": "https://x/1", "draft": True},
        "dev_results": {"run_id": RUN_ID},
        "dev_resume": {"run_id": RUN_ID, "attempt_id": ATTEMPT},
        "dev_review": {"run_id": RUN_ID, "attempt_id": ATTEMPT},
        "dev_session_open": {},
        "dev_submit_patch": {"run_id": RUN_ID, "attempt_id": ATTEMPT,
                             "patch": "--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n-# alpha\n+# alpha2\n"},
        "dev_task_complete": {"workspace_id": UID, "task_id": "mcp-1", "reason": "done",
                              "expected_status": "open", "expected_assignee": ""},
        "dev_task_create": {"workspace_id": UID, "title": "t", "description": "d", "idempotency_key": "k1"},
        "dev_task_dependency": {"workspace_id": UID, "task_id": "mcp-1", "depends_on": "mcp-2", "operation": "add"},
        "dev_task_search": {"workspace_id": UID},
        "dev_task_update": {"workspace_id": UID, "task_id": "mcp-1", "expected_status": "open",
                            "expected_assignee": "", "status": "in_progress"},
        "dev_tasks": {"workspace_id": UID},
        "dev_test_profiles": {},
        "dev_workspace_context": {"workspace_id": UID},
        "developer_components": {},
        "developer_skill_read": {"skill_id": "superpowers:test-driven-development"},
        "developer_skills_list": {},
        "docker_inventory": {},
        "documents_collections": {},
        "documents_list": {"collection_id": "fixture-only"},
        "documents_read": {"collection_id": "fixture-only", "path": "README.md"},
        "host_add": {"target": "h1", "ssh": {"host": "127.0.0.1", "user": "u", "port": 22}},
        "host_diagnostics": {},
        "host_remove": {"target": "h1", "confirmed": True},
        "host_sudo": {"target": "h1", "program": "id", "args": []},
        "host_targets": {},
        "host_terminal": {"target": "h1", "program": "id", "args": []},
        "infrastructure_confirm": {"plan_id": "p1", "confirmation_token": "t"},
        "infrastructure_execute": {"plan_id": "p1"},
        "infrastructure_plan": {"target_id": "t1", "operation_id": "op", "idempotency_key": "k"},
        "infrastructure_policy": {"target_id": "t1", "operation_id": "op"},
        "infrastructure_reconcile": {},
        "infrastructure_recovery": {"plan_id": "p1", "recovery": "rollback"},
        "infrastructure_targets": {},
        "lab_backup": {"action": "list"},
        "lab_status": {},
        "lab_update_apply": {"source": "s1", "plan_id": "p1", "confirmed": True},
        "lab_update_history": {},
        "lab_update_preview": {"source": "s1"},
        "lab_update_rollback": {"plan_id": "p1", "confirmed": True},
        "lab_update_status": {},
        "openspec_archive": {"workspace_id": UID, "change": "seed-change", "confirmed": True},
        "openspec_create_change": {"workspace_id": UID, "change": "new-change", "summary": "s"},
        "openspec_instructions": {"workspace_id": UID, "artifact": "proposal", "change": "seed-change"},
        "openspec_list": {"workspace_id": UID},
        "openspec_read_artifact": {"workspace_id": UID, "change": "seed-change", "artifact": "proposal"},
        "openspec_show": {"workspace_id": UID, "item_name": "seed-change", "item_type": "change"},
        "openspec_validate": {"workspace_id": UID, "change": "seed-change"},
        "openspec_write_artifact": {"workspace_id": UID, "change": "seed-change", "artifact": "proposal", "content": "x"},
        "project_attach": {"name": "new", "path": str(REPO / "experiments/core-rs/tests/qualification/../../..")},
        "project_discover": {},
        "project_git_branches": {"workspace_id": UID},
        "project_git_compare": {"source_workspace_id": UID, "target_workspace_id": UID},
        "project_git_history": {"workspace_id": UID},
        "project_git_inspect": {"workspace_id": UID},
        "project_git_merge_apply": {"plan_id": "p1", "confirmed": True},
        "project_git_merge_preview": {"source_workspace_id": UID, "target_workspace_id": UID},
        "project_git_remotes": {"workspace_id": UID},
        "project_git_validate": {"workspace_id": UID},
        "project_import": {"name": "imp", "source": str(REPO / "experiments/core-rs/tests/qualification/../../..")},
        "project_list": {},
        "project_move": {"workspace_id": UID, "destination": str(REPO), "confirmed": True},
        "workspace_list": {},
        "workspace_metadata_status": {"workspace_id": UID},
        "workspace_migration_rollback": {"workspace_id": UID, "confirmed": True},
        "workspace_migration_status": {"workspace_id": UID},
        "workspace_rename": {"workspace_id": UID, "name": "alpha2", "confirm_name": "alpha2"},
        "workspace_repair": {"workspace_id": UID, "destination": str(REPO), "preview_sha256": "x" * 64},
        "workspace_repair_preview": {"workspace_id": UID, "destination": str(REPO)},
        "workspace_store_migrate": {"workspace_id": UID, "preview_sha256": "x" * 64},
        "workspace_store_migration_preview": {"workspace_id": UID},
        "workspace_unregister": {"workspace_id": UID, "confirm_name": "alpha"},
        "workspace_unregister_preview": {"workspace_id": UID},
    }
    return a


def invalid_args(catalog, name):
    sch = catalog[name]
    req = sch.get("required") or []
    if req:
        args = {k: v for k, v in (sch.get("properties") or {}).items() if k != req[0]}
        return args or "oops"
    return "oops"


def run_mode(mode, flags, env, catalog, valid):
    msgs = [("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                            "clientInfo": {"name": "parity", "version": "1"}}),
            ("notifications/initialized", {})]
    idmap = {}
    for name in sorted(catalog):
        idmap[(name, "valid")] = len(msgs)
        msgs.append(("tools/call", {"name": name, "arguments": valid[name]}))
        idmap[(name, "invalid")] = len(msgs)
        msgs.append(("tools/call", {"name": name, "arguments": invalid_args(catalog, name)}))
    payload = "".join(json.dumps(dict(jsonrpc="2.0", method=m, params=p, **({} if i == 1 else {"id": i}))) + "\n"
                      for i, (m, p) in enumerate(msgs))
    ret = subprocess.run([str(EXE), "server", "run", *flags], env=env, input=payload,
                         capture_output=True, timeout=120, text=True)
    assert ret.returncode == 0, ret.stderr[-500:]
    rows = {m["id"]: m for m in map(json.loads, ret.stdout.splitlines()) if "id" in m}
    out = {}
    for (name, kind), rid in idmap.items():
        out.setdefault(name, {})[kind] = rows.get(rid)
    return out


def main():
    with tempfile.TemporaryDirectory(dir="/home/admin/AI") as td:
        root = Path(td)
        head = seed(root)
        catalog = json.load(open(Path(__file__).parent / "parity_catalog.json"))
        assert len(catalog) == 89, len(catalog)
        valid = valid_args(head)
        raw = {}
        for mode, flags in MODES.items():
            env = {"HOME": td, "PATH": "/usr/bin:/bin",
                   "MCP_LAB_PROJECTS_ROOT": str(root / "sources"),
                   "MCP_LAB_STATE_DIR": str(root / "registry"),
                   "MCP_LAB_BROKER_SOCKET": str(root / "broker.sock")}
            raw[mode] = run_mode(mode, flags, env, catalog, valid)
        json.dump(raw, open(os.environ.get("PARITY_RAW", "/tmp/parity_raw.json"), "w"), indent=1, sort_keys=True)
        print("raw dumped")


if __name__ == "__main__":
    main()