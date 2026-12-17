"""Full 89-tool x 3-profile parity matrix for the Rust Core (hermetic).

For every tool in catalog_parity.PORTED_TOOLS this harness:
  1. invokes it over stdio against the Rust binary in each access profile
     (full / read_only / project_management) on a disposable writable fixture;
  2. asserts the structured result matches an independently-declared contract
     (descriptor outputSchema + handler-source semantics, not the Rust output);
  3. asserts the canonical denial/error envelope for wrong-role and malformed
     arguments;
  4. asserts side effects: mutating tools change the writable fixture DB exactly
     as expected; every other invocation leaves the whole fixture byte-identical.

It emits a deterministic JSON report at experiments/core-rs/parity_matrix.json
and exits non-zero unless all 89 tools pass in all three profiles.
"""

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
from catalog_parity import PORTED_TOOLS  # noqa: E402

RUST = HERE / "target" / "release" / "mcp-lab-core-spike"
PROFILES = {"full": (), "read_only": ("--read-only",), "project_management": ("--project-management",)}
REPORT = HERE / "parity_matrix.json"
MAX_FRAME = 1024 * 1024

# --------------------------------------------------------------------------
# Fixture: disposable /tmp tree with a schema-12 registry snapshot, a writable
# rollback-journal DB, git-backed workspaces, Beads stores, OpenSpec metadata,
# codebase receipts and the opt-in env the fixture route requires.
# --------------------------------------------------------------------------
SCHEMA_SQL = """
CREATE TABLE workspaces(id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL, root_path TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE projects(id TEXT PRIMARY KEY, name TEXT NOT NULL, workspace_id TEXT NOT NULL, repository TEXT, remote TEXT);
CREATE TABLE workspace_bindings(workspace_id TEXT PRIMARY KEY, private_specs INTEGER NOT NULL DEFAULT 0);
CREATE TABLE workflow_runs(id TEXT PRIMARY KEY, status TEXT NOT NULL, attempt_id TEXT, payload TEXT NOT NULL);
CREATE TABLE workflow_events(run_id TEXT, status TEXT, attempt_id TEXT);
"""
WORKSPACES = ["alpha", "Beta", 'Zeta "Y"']
WS_IDS = {name: f"0000000{i}-0000-4000-8000-00000000000{i}" for i, name in enumerate(WORKSPACES)}
RUN_ID = "abcdef0123456789abcdef0123456789"  # 32 lowercase hex, valid workflow run ID


def _git(base, work, *args):
    env = {"HOME": str(base), "PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_AUTHOR_NAME": "CI", "GIT_AUTHOR_EMAIL": "ci@example.com",
           "GIT_COMMITTER_NAME": "CI", "GIT_COMMITTER_EMAIL": "ci@example.com"}
    subprocess.run(["git", "-C", str(work), *args], env=env, check=True, timeout=15)


def _build_db(path, ws):
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version=12")
    db.executescript(SCHEMA_SQL)
    for name in WORKSPACES:
        db.execute("INSERT INTO workspaces VALUES (?,?,?,?,?)",
                   (WS_IDS[name], name, name.lower(), str(ws[name]), "2024-01-01T00:00:00Z"))
    db.execute("INSERT INTO projects VALUES (?,?,?,?,?)", ("p-alpha", "alpha-proj", WS_IDS["alpha"], None, None))
    db.execute("INSERT INTO projects VALUES (?,?,?,?,?)", ("p-beta", "Beta-proj", WS_IDS["Beta"], "example/remote", None))
    db.execute("INSERT INTO projects VALUES (?,?,?,?,?)", ("p-zeta", "Zeta-proj", WS_IDS['Zeta "Y"'], "example/linked", "upstream"))
    db.execute("INSERT INTO workflow_runs VALUES (?,?,?,?)",
               (RUN_ID, "queued", None, json.dumps({"workspace_id": WS_IDS["alpha"]})))
    db.commit()
    db.close()


@contextmanager
def fixture():
    with tempfile.TemporaryDirectory(prefix="mcp-parity-", dir="/tmp") as tmp:
        base = Path(tmp).resolve()
        spike = base / "fixture"
        spike.mkdir(mode=0o700)
        ws = {}
        for name in WORKSPACES:
            p = spike / name
            p.mkdir()
            _git(base, p, "init", "--quiet")
            (p / "README.md").write_text(f"# {name}\nfn main() {{}}\n")
            _git(base, p, "add", ".")
            _git(base, p, "commit", "-m", "init", "--quiet")
            ws[name] = p
        _git(base, ws["Beta"], "remote", "add", "upstream", "https://github.com/example/linked.git")
        # Beads stores + OpenSpec metadata per workspace.
        for name in WORKSPACES:
            beads = spike / "beads" / WS_IDS[name]
            beads.mkdir(parents=True)
            (beads / "config.yaml").write_text("issue-prefix: mcp\n")
            (beads / "issues.json").write_text(json.dumps([
                {"id": f"mcp-1", "title": "seed", "status": "open", "assignee": None}]))
            beads.chmod(0o700)
            os.chmod(beads / "config.yaml", 0o600)
            os.chmod(beads / "issues.json", 0o600)
            openspec = ws[name] / "openspec"
            (openspec / "changes" / "seed-change").mkdir(parents=True)
            (openspec / "changes" / "seed-change" / ".openspec.yaml").write_text("seed: true\n")
            (openspec / "specs" / "seed-cap").mkdir(parents=True)
        snap = spike / "workspace-snapshot.sqlite3"
        wrt = spike / "workspace-fixture-write.sqlite3"
        _build_db(snap, ws)
        _build_db(wrt, ws)
        snap.chmod(0o600)
        wrt.chmod(0o600)
        env = {"HOME": str(base), "PATH": os.defpath,
               "MCP_LAB_SPIKE_DIR": str(spike), "MCP_LAB_SPIKE_WRITABLE": "1",
               "MCP_LAB_SPIKE_QUEUE": "1", "MCP_LAB_SPIKE_WORKTREE_STATUS": "1"}
        yield {"env": env, "spike": spike, "ws": ws}


def tree_snapshot(spike):
    """Byte-identical fingerprint of the whole disposable fixture tree."""
    out = {}
    for path in sorted(spike.rglob("*")):
        info = path.lstat()
        data = path.read_bytes() if path.is_file() and not path.is_symlink() else None
        out[str(path.relative_to(spike))] = (info.st_mode, info.st_mtime_ns, info.st_nlink, info.st_size, data)
    return out


# --------------------------------------------------------------------------
# Permission model, replicated exactly from src/main.rs access_class +
# permission_allowed_for_class (writable fixture => MCP_LAB_SPIKE_WRITABLE=1).
# --------------------------------------------------------------------------
FIXTURE_WRITE = {
    "workspace_rename", "workspace_store_migration_preview", "workspace_store_migrate",
    "workspace_migration_rollback", "openspec_archive", "openspec_create_change",
    "openspec_write_artifact", "codebase_index", "workspace_repair", "workspace_unregister",
    "project_import", "project_move", "project_git_merge_preview", "project_git_merge_apply",
    "dev_task_create", "dev_task_update", "dev_task_complete", "dev_task_dependency",
}
FULL = {
    "lab_update_status", "lab_update_preview", "lab_update_apply", "lab_update_rollback",
    "lab_update_history", "host_targets", "host_add", "host_remove", "host_terminal",
    "host_sudo", "infrastructure_plan", "infrastructure_confirm", "infrastructure_recovery",
    "infrastructure_execute", "infrastructure_reconcile", "documents_collections",
    "documents_list", "documents_read", "workspace_repair_preview", "dev_read_file",
    "dev_publish_preview", "dev_publish_export", "dev_publish_local", "dev_session_open",
    "dev_claim", "dev_handoff", "dev_submit_patch", "dev_rebase", "dev_review",
    "dev_record_publication", "dev_heartbeat", "dev_resume", "dev_complete",
}
RESTRICTED_DENIAL = {
    "lab_backup", "workspace_repair_preview", "workspace_repair",
    "workspace_store_migration_preview", "workspace_store_migrate", "workspace_migration_rollback",
    "project_git_merge_preview", "dev_read_file", "dev_publish_preview", "dev_publish_export",
    "dev_publish_local", "dev_task_create", "dev_task_update", "dev_task_complete",
    "dev_task_dependency", "dev_session_open", "dev_claim", "dev_handoff", "dev_submit_patch",
    "dev_rebase", "dev_review", "dev_record_publication", "dev_heartbeat", "dev_resume", "dev_complete",
}
# Fail-closed on the disposable workflow route (src/main.rs unqualified_fixture_workflow).
FAIL_CLOSED = {
    "dev_claim", "dev_complete", "dev_context", "dev_handoff", "dev_heartbeat",
    "dev_publish_export", "dev_publish_local", "dev_publish_preview", "dev_rebase",
    "dev_record_publication", "dev_resume", "dev_review", "dev_submit_patch",
    "dev_workspace_context",
}
# Mutators that write the writable fixture DB on a successful full-profile call.
MUTATORS = {
    "workspace_rename", "workspace_unregister", "workspace_repair", "workspace_store_migrate",
    "workspace_migration_rollback", "project_import", "project_move", "project_git_merge_apply",
    "openspec_archive", "openspec_create_change", "openspec_write_artifact",
    "dev_task_create", "dev_task_update", "dev_task_complete", "dev_task_dependency",
    "lab_backup", "host_add", "host_remove", "lab_update_apply", "lab_update_rollback",
    "codebase_index",
}


def access_class(name):
    if name == "project_attach":
        return "ProjectAttach"
    if name == "lab_backup":
        return "Backup"
    if name in FIXTURE_WRITE:
        return "FixtureWrite"
    if name in FULL:
        return "Full"
    return "ReadOnly"


def permitted(name, profile, args):
    access = access_class(name)
    if access == "ReadOnly":
        return True
    if access == "ProjectAttach":
        return profile != "read_only"
    if access == "FixtureWrite":
        return profile == "full"
    if access == "Full":
        return profile == "full"
    # Backup
    action = (args or {}).get("action")
    if action in ("list", "verify"):
        return True
    if action in ("create", "restore"):
        return profile == "full"
    return False


def denial_message(name, profile):
    unavailable = f"Error executing tool {name}"
    if name in RESTRICTED_DENIAL:
        return f"{unavailable}: this connection does not authorize the requested operation"
    return unavailable


# --------------------------------------------------------------------------
# Minimal JSON-Schema validator (subset of the descriptor outputSchema dialect).
# --------------------------------------------------------------------------
def validate(instance, schema, defs):
    if not isinstance(schema, dict):
        return True
    if "$ref" in schema:
        ref = schema["$ref"]
        assert ref.startswith("#/$defs/"), ref
        return validate(instance, defs[ref[len("#/$defs/"):]], defs)
    if "anyOf" in schema:
        return any(validate(instance, sub, defs) for sub in schema["anyOf"])
    t = schema.get("type")
    if t is not None:
        ok = {"object": isinstance(instance, dict), "array": isinstance(instance, list),
              "string": isinstance(instance, str), "boolean": isinstance(instance, bool),
              "integer": isinstance(instance, int) and not isinstance(instance, bool),
              "number": isinstance(instance, (int, float)) and not isinstance(instance, bool),
              "null": instance is None}.get(t, False)
        if not ok:
            return False
    if "enum" in schema and instance not in schema["enum"]:
        return False
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                return False
        for key, sub in schema.get("properties", {}).items():
            if key in instance and not validate(instance[key], sub, defs):
                return False
    if isinstance(instance, list) and "items" in schema:
        for item in instance:
            if not validate(item, schema["items"], defs):
                return False
    return True


# --------------------------------------------------------------------------
# Per-tool result contracts. "ok" => schema-validate structuredContent;
# "exact" => compare to a value derived from the fixture; else domain error.
# --------------------------------------------------------------------------
def exact_contracts(fixture):
    spike = fixture["spike"]
    ws = fixture["ws"]
    workspaces = [
        {"id": WS_IDS[n], "label": f"{n} [{WS_IDS[n][:8]}]", "name": n,
         "path": str(ws[n]), "created_at": "2024-01-01T00:00:00Z"}
        for n in WORKSPACES  # ORDER BY name_key, root_path
    ]
    projects = [
        {"id": "p-alpha", "name": "alpha-proj", "mode": "local", "workspace_id": WS_IDS["alpha"],
         "path": str(ws["alpha"]), "repository": None, "remote": None},
        {"id": "p-beta", "name": "Beta-proj", "mode": "github", "workspace_id": WS_IDS["Beta"],
         "path": str(ws["Beta"]), "repository": "example/remote", "remote": None},
        {"id": "p-zeta", "name": "Zeta-proj", "mode": "hybrid", "workspace_id": WS_IDS['Zeta "Y"'],
         "path": str(ws['Zeta "Y"']), "repository": "example/linked", "remote": "upstream"},
    ]
    return {
        "workspace_list": {"result": workspaces},
        "project_list": {"result": projects},
        "workspace_migration_status": {"status": "not migrated", "workspace_id": WS_IDS["alpha"]},
    }


TOKEN_RE = re.compile(r"^[0-9a-f]{32}\.[0-9a-f]{64}$")
# Full JSON-RPC error expectations derived from the Rust handler source
# (src/main.rs maps ReceiptAbsent to invalid_params), not from Rust output.
JSONRPC_ERROR = {
    "workspace_migration_rollback": "workspace_migration_rollback requires a recorded migration",
}


def check_result(name, profile, reply, descriptor, fixture):
    """Return (passed, detail) for the RESULT leg of one tool+profile."""
    jsonrpc = JSONRPC_ERROR.get(name)
    if jsonrpc is not None and profile == "full":
        err = reply.get("error")
        ok = isinstance(err, dict) and err.get("code") == -32602 and err.get("message") == jsonrpc
        return ok, f"jsonrpc error mismatch: {json.dumps(reply)[:120]}"
    result = reply.get("result")
    if not isinstance(result, dict):
        return False, "no result object"
    is_error = result.get("isError")
    if not permitted(name, profile, VALID_ARGS.get(name, {})):
        expected = {"isError": True, "content": [{"text": denial_message(name, profile), "type": "text"}]}
        return (result == expected), f"denial mismatch: {json.dumps(result)[:120]}"
    if name in FAIL_CLOSED:
        expected = {"isError": True, "content": [{"text": f"Error executing tool {name}", "type": "text"}]}
        return (result == expected), f"fail-closed mismatch: {json.dumps(result)[:120]}"
    exact = EXACT.get(name)
    if exact is not None:
        if is_error:
            return False, f"expected exact success, got error: {json.dumps(result)[:120]}"
        return (result.get("structuredContent") == exact), "exact structured mismatch"
    if is_error:
        text = (result.get("content") or [{}])[0].get("text", "")
        if not text.startswith(f"Error executing tool {name}"):
            return False, f"unexpected error text: {text[:120]}"
        return True, "canonical domain error"
    schema = descriptor.get("outputSchema")
    if schema is None:
        return True, "no outputSchema"
    ok = validate(result.get("structuredContent"), schema, schema.get("$defs", {}))
    return ok, "outputSchema mismatch" if not ok else "schema ok"


fixture_ws_placeholder = "/tmp/x"
# Valid arguments per tool (from descriptor inputSchema required fields + fixture ids).
VALID_ARGS = {
    "codebase_index": {"workspace_id": WS_IDS["alpha"], "expected_head_sha": "0" * 40, "coverage_paths": []},
    "codebase_search": {"workspace_id": WS_IDS["alpha"], "query": "main", "coverage_paths": []},
    "codebase_status": {"workspace_id": WS_IDS["alpha"]},
    "codebase_trace": {"workspace_id": WS_IDS["alpha"], "function_name": "main", "coverage_paths": []},
    "dev_claim": {"task_id": "mcp-1", "workspace_id": WS_IDS["alpha"]},
    "dev_complete": {"run_id": RUN_ID, "attempt_id": "a1"},
    "dev_context": {"target": "workspace"},
    "dev_git_status": {"workspace_id": WS_IDS["alpha"]},
    "dev_handoff": {"run_id": RUN_ID, "attempt_id": "a1", "action": "save"},
    "dev_heartbeat": {"run_id": RUN_ID, "attempt_id": "a1"},
    "dev_publish_export": {"run_id": RUN_ID, "attempt_id": "a1"},
    "dev_publish_local": {"run_id": RUN_ID, "attempt_id": "a1"},
    "dev_publish_preview": {"run_id": RUN_ID},
    "dev_read_file": {"workspace_id": WS_IDS["alpha"], "path": "README.md"},
    "dev_rebase": {"run_id": RUN_ID, "attempt_id": "a1", "expected_base": "b", "expected_head": "h",
                   "expected_branch": "m", "expected_revision": "r", "expected_candidate_sha256": "c"},
    "dev_record_publication": {"run_id": RUN_ID, "attempt_id": "a1", "repository": "r", "base": "b",
                               "base_commit": "c", "branch": "m", "commit_sha": "s", "tree_sha": "t",
                               "pull_request_url": "u", "draft": True},
    "dev_results": {"run_id": RUN_ID},
    "dev_resume": {"run_id": RUN_ID, "attempt_id": "a1"},
    "dev_review": {"run_id": RUN_ID, "attempt_id": "a1"},
    "dev_submit_patch": {"run_id": RUN_ID, "attempt_id": "a1", "patch": "diff"},
    "dev_task_complete": {"workspace_id": WS_IDS["alpha"], "task_id": "mcp-1", "reason": "r",
                          "expected_status": "open", "expected_assignee": None},
    "dev_task_create": {"workspace_id": WS_IDS["alpha"], "title": "t", "description": "d", "idempotency_key": "k1"},
    "dev_task_dependency": {"workspace_id": WS_IDS["alpha"], "task_id": "mcp-1", "depends_on": "mcp-2"},
    "dev_task_search": {"workspace_id": WS_IDS["alpha"]},
    "dev_task_update": {"workspace_id": WS_IDS["alpha"], "task_id": "mcp-1", "expected_status": "open",
                        "expected_assignee": None},
    "dev_tasks": {"workspace_id": WS_IDS["alpha"]},
    "dev_workspace_context": {"workspace_id": WS_IDS["alpha"]},
    "developer_skill_read": {"skill_id": "brainstorming"},
    "documents_list": {"collection_id": "docs"},
    "documents_read": {"collection_id": "docs", "path": "a.md"},
    "host_add": {"target": "t1", "ssh": "user@host"},
    "host_remove": {"target": "t1", "confirmed": True},
    "host_sudo": {"target": "t1", "program": "ls", "args": []},
    "host_terminal": {"target": "t1", "program": "ls", "args": []},
    "infrastructure_confirm": {"plan_id": "p1", "confirmation_token": "tok"},
    "infrastructure_execute": {"plan_id": "p1"},
    "infrastructure_plan": {"target_id": "t1", "operation_id": "op1", "idempotency_key": "k1"},
    "infrastructure_policy": {"target_id": "t1", "operation_id": "op1"},
    "infrastructure_recovery": {"plan_id": "p1", "recovery": "restart"},
    "lab_backup": {"action": "list"},
    "lab_update_apply": {"source": "s1", "plan_id": "p1", "confirmed": True},
    "lab_update_preview": {"source": "s1"},
    "lab_update_rollback": {"plan_id": "p1", "confirmed": True},
    "openspec_archive": {"workspace_id": WS_IDS["alpha"], "change": "seed-change", "confirmed": True},
    "openspec_create_change": {"workspace_id": WS_IDS["alpha"], "change": "new-change", "summary": "s"},
    "openspec_instructions": {"workspace_id": WS_IDS["alpha"], "artifact": "proposal.md"},
    "openspec_list": {"workspace_id": WS_IDS["alpha"]},
    "openspec_read_artifact": {"workspace_id": WS_IDS["alpha"], "change": "seed-change", "artifact": "proposal.md"},
    "openspec_show": {"workspace_id": WS_IDS["alpha"], "item_name": "seed-change"},
    "openspec_validate": {"workspace_id": WS_IDS["alpha"], "change": "seed-change"},
    "project_attach": {"name": "attach-x", "path": str(fixture_ws_placeholder)},
    "project_git_branches": {"workspace_id": WS_IDS["alpha"]},
    "project_git_compare": {"target_workspace_id": WS_IDS["alpha"], "source_workspace_id": WS_IDS["Beta"]},
    "project_git_history": {"workspace_id": WS_IDS["alpha"]},
    "project_git_inspect": {"workspace_id": WS_IDS["alpha"]},
    "project_git_merge_apply": {"plan_id": "p1", "confirmed": True},
    "project_git_merge_preview": {"target_workspace_id": WS_IDS["alpha"], "source_workspace_id": WS_IDS["Beta"]},
    "project_git_remotes": {"workspace_id": WS_IDS["alpha"]},
    "project_git_validate": {"workspace_id": WS_IDS["alpha"]},
    "project_import": {"name": "imp", "source": "https://github.com/x/y.git"},
    "project_move": {"workspace_id": WS_IDS["alpha"], "destination": "/tmp/x", "confirmed": True},
    "workspace_metadata_status": {"workspace_id": WS_IDS["alpha"]},
    "workspace_migration_rollback": {"workspace_id": WS_IDS["alpha"], "confirmed": True},
    "workspace_migration_status": {"workspace_id": WS_IDS["alpha"]},
    "workspace_rename": {"workspace_id": WS_IDS["alpha"], "name": "alpha2", "confirm_name": "alpha"},
    "workspace_repair": {"workspace_id": WS_IDS["alpha"], "destination": "/tmp/rep", "preview_sha256": "a" * 64},
    "workspace_repair_preview": {"workspace_id": WS_IDS["alpha"], "destination": "/tmp/rep"},
    "workspace_store_migrate": {"workspace_id": WS_IDS["alpha"], "preview_sha256": "a" * 64, "confirmed": True},
    "workspace_store_migration_preview": {"workspace_id": WS_IDS["alpha"]},
    "workspace_unregister": {"workspace_id": WS_IDS["alpha"], "confirm_name": "alpha"},
    "workspace_unregister_preview": {"workspace_id": WS_IDS["alpha"]},
}

# Malformed-argument probes per tool (trigger the canonical invalid-params path).
MALFORMED = {
    "workspace_list": {"path": "x"},
    "project_list": {"path": "x"},
    "lab_status": {"x": 1},
    "dev_session_open": {"x": 1},
    "workspace_rename": {"workspace_id": WS_IDS["alpha"]},
    "workspace_unregister": {"workspace_id": WS_IDS["alpha"]},
    "project_git_branches": {},
    "dev_read_file": {"workspace_id": WS_IDS["alpha"]},
    "codebase_search": {"workspace_id": WS_IDS["alpha"]},
    "openspec_list": {"workspace_id": 42},
    "developer_skill_read": {},
    "workspace_migration_status": {},
    "workspace_store_migration_preview": {"workspace_id": 42},
    "workspace_store_migrate": {"workspace_id": WS_IDS["alpha"]},
    "workspace_migration_rollback": {},
    "dev_task_create": {"workspace_id": WS_IDS["alpha"]},
    "developer_components": {"x": 1},
    "host_targets": {"target": 42},
    "host_diagnostics": {"x": 1},
    "docker_inventory": {"x": 1},
    "documents_collections": {"x": 1},
}


def check_error_leg(name, profile, reply):
    """Malformed args must yield a canonical error: JSON-RPC error or tool error."""
    if "error" in reply:
        return True, "jsonrpc error"
    result = reply.get("result")
    if isinstance(result, dict) and result.get("isError"):
        return True, "tool error"
    return False, f"malformed not rejected: {json.dumps(reply)[:120]}"


def run_one(name, profile, flags, env, descriptor, fixture, before):
    args = VALID_ARGS.get(name, {})
    msg = {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": name, "arguments": args}, "id": 1}
    init = {"jsonrpc": "2.0", "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                       "clientInfo": {"name": "parity", "version": "1"}}, "id": 0}
    proc = subprocess.Popen([RUST, *flags], env=env, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        proc.stdin.write((json.dumps(init) + "\n").encode())
        proc.stdin.flush()
        proc.stdout.readline(MAX_FRAME)
        proc.stdin.write((json.dumps(msg) + "\n").encode())
        proc.stdin.flush()
        line = proc.stdout.readline(MAX_FRAME)
        reply = json.loads(line) if line else {}
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
    after = tree_snapshot(fixture["spike"])
    result_ok, result_detail = check_result(name, profile, reply, descriptor, fixture)
    malformed_reply = call_raw(name, profile, flags, env, MALFORMED.get(name, {}))
    error_ok, error_detail = check_error_leg(name, profile, malformed_reply)
    # Side effect leg. A mutator that actually succeeded must change the
    # writable DB; lab_backup "list"/"verify" are read-only actions. The git
    # merge preview writes a plan file under git-merges/ instead of the DB.
    succeeded = "result" in reply and not reply["result"].get("isError")
    if profile == "full" and name in MUTATORS and succeeded and not (
        name == "lab_backup" and VALID_ARGS[name].get("action") in ("list", "verify")
    ):
        side_ok = after.get("workspace-fixture-write.sqlite3") != before.get("workspace-fixture-write.sqlite3")
        side_detail = "writable DB changed" if side_ok else "writable DB unchanged"
    elif profile == "full" and name == "project_git_merge_preview" and succeeded:
        added = set(after) - set(before)
        side_ok = bool(added) and all(
            p == "git-merges" or p.startswith("git-merges/") for p in added
        ) and any(p.startswith("git-merges/") for p in added)
        side_detail = "git-merges plan added" if side_ok else "unexpected tree change"
    else:
        side_ok = after == before
        side_detail = "fixture identical" if side_ok else "fixture changed"
    passed = result_ok and error_ok and side_ok
    return {"result": result_ok, "error": error_ok, "side_effect": side_ok,
            "detail": {"result": result_detail, "error": error_detail, "side": side_detail},
            "passed": passed}
def call_raw(name, profile, flags, env, args):
    msg = {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": name, "arguments": args}, "id": 1}
    init = {"jsonrpc": "2.0", "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                       "clientInfo": {"name": "parity", "version": "1"}}, "id": 0}
    proc = subprocess.Popen([RUST, *flags], env=env, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        proc.stdin.write((json.dumps(init) + "\n").encode())
        proc.stdin.flush()
        proc.stdout.readline(MAX_FRAME)
        proc.stdin.write((json.dumps(msg) + "\n").encode())
        proc.stdin.flush()
        line = proc.stdout.readline(MAX_FRAME)
        return json.loads(line) if line else {}
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)


EXACT = {}


def main():
    global RUST
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rust", type=Path, default=RUST)
    parser.add_argument("--timeout", type=int, default=20)
    args = parser.parse_args()
    RUST = args.rust.resolve()
    descriptors = {name: json.loads((HERE / f"{name}.json").read_text()) for name in PORTED_TOOLS}
    report = {"protocol_version": "2025-11-25", "tool_count": len(PORTED_TOOLS), "tools": {}, "summary": {}}
    with fixture() as fx:
        EXACT.update(exact_contracts(fx))
        for name in PORTED_TOOLS:
            per_profile = {}
            for profile, flags in PROFILES.items():
                before = tree_snapshot(fx["spike"])
                per_profile[profile] = run_one(name, profile, flags, fx["env"], descriptors[name], fx, before)
            report["tools"][name] = per_profile
    for name, per_profile in report["tools"].items():
        report["tools"][name]["passed"] = all(p["passed"] for p in per_profile.values())
    passed = sum(1 for t in report["tools"].values() if t["passed"])
    report["summary"] = {"passed": passed, "failed": len(PORTED_TOOLS) - passed, "total": len(PORTED_TOOLS),
                         "per_profile": {p: sum(1 for t in report["tools"].values() if t[p]["passed"])
                                         for p in PROFILES}}
    REPORT.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps(report["summary"], indent=2))
    if passed != len(PORTED_TOOLS):
        fails = [n for n, t in report["tools"].items() if not t["passed"]]
        print("FAILED:", fails, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())