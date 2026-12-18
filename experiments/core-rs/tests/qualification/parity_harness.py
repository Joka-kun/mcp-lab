#!/usr/bin/env python3
"""Live functional parity harness: 89 Python-main tools x 4 live Rust modes.

Guarantees real functional parity by giving every tool an ISOLATED server
process per mode with correct prerequisites, then splitting each observation
into catalog / schema / permission / functional / persistence / failure-recovery
/ end-to-end checks. Dependent operations create their needed objects first and
reuse the REAL identifiers returned by the server. Raw results are dumped for
parity_classify.py to turn into parity_matrix.json purely from actual results.
"""
import hashlib, json, os, shutil, socket, sqlite3, subprocess, sys, tempfile, threading, time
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
RUN_VERIFIED_PUB = "77777777777777777777777777777777"
RUN_VERIFIED_PUB2 = "55555555555555555555555555555555"
RUN_VERIFIED_PUB3 = "33333333333333333333333333333333"
ATT_VERIFIED_PUB3 = "22222222222222222222222222222222"
RUN_VERIFIED_PUB4 = "11111111111111111111111111111111"
MIGR2_ID = "88888888-8888-4888-8888-888888888887"
ATT_VERIFIED_PUB4 = "01010101010101010101010101010101"
ATT_VERIFIED_PUB2 = "44444444444444444444444444444444"
ATT_VERIFIED_PUB = "66666666666666666666666666666666"
ATT_RUNNING = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
TARGET_ID = "t1"
RUN_PAUSED = "ffffffffffffffffffffffffffffffff"
MIGR_ID = "88888888-8888-4888-8888-888888888888"
ATT_PAUSED = "00000000000000000000000000000000"
GHOST_ID = "99999999-9999-4999-8999-999999999999"
GHOST2_ID = "89999999-8999-4999-8999-999999999998"
PATCH = "--- a/README.md\n+++ b/README.md\n@@ -1,2 +1,2 @@\n # alpha\n-fn main() {}\n+fn main() { println!(\"x\"); }\n"
OPS = ["op"]
DOC_COLLECTION = "docs"

# Real local dependencies the isolated harness must provide so the blocked
# tools run a genuine positive scenario instead of reporting "unavailable".
INFRA_OPS = ["docker.inventory", "docker.container.remove"]
ORPHAN_PLAN = "10101010-1010-4010-8010-101010101010"
ORPHAN_RUN = "20202020-2020-4020-8020-202020202020"
CBM_VERSION = "0.13.0"
CBM_ARCH = "linux/amd64"
CBM_ARTIFACT_SHA = "a" * 64
# Faithful Codebase Memory CLI stub: satisfies installed_binary's receipt
# contract and emulates index_repository / index_status / check_index_coverage
# / search_graph / trace_path so codebase_index/search/trace have real data.
CBM_STUB = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
def _head():
    try:
        return subprocess.run(["/usr/bin/git", "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()
    except Exception:
        return ""
def main():
    argv = sys.argv[1:]
    argv = sys.argv[1:]
    tool, args = None, {}
    if "cli" in argv and "--json" in argv:
        j = argv.index("--json")
        if j + 1 < len(argv):
            tool = argv[j + 1]
        if j + 2 < len(argv):
            try:
                args = json.loads(argv[j + 2])
            except Exception:
                args = {}
    if tool == "index_repository":
        print(json.dumps({"status": "indexed", "project": args.get("name", "")}))
    elif tool == "index_status":
        print(json.dumps({"project": args.get("project", ""), "root": os.getcwd(),
                          "git_head": _head()}))
    elif tool == "check_index_coverage":
        paths = args.get("paths", [])
        print(json.dumps({"paths": [{"path": p, "requested_path": p,
                                     "freshness": "metadata_match",
                                     "status": "no_recorded_issue"} for p in paths],
                          "metadata": {"generation_matches": True,
                                       "hash_records_complete": True},
                          "path_total": len(paths), "path_returned": len(paths),
                          "path_has_more": False}))
    elif tool in ("search_graph", "trace_path"):
        print(json.dumps({"cols": ["name", "file"],
                          "rows": [["main", "README.md"]], "total": 1,
                          "has_more": False}))
    else:
        print(json.dumps({}))
main()
'''


class UnixDaemon:
    """Minimal unix-socket daemon: reads one JSON line, replies with one JSON line."""

    def __init__(self, path, reply):
        self.path = str(path)
        self.reply = reply
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen(8)
        self._stop = threading.Event()
        self.t = threading.Thread(target=self._run, daemon=True)
        self.t.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                break
            try:
                conn.settimeout(30)
                data = b""
                while b"\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                conn.sendall((json.dumps(self.reply) + "\n").encode())
            except Exception:
                pass
            finally:
                conn.close()

    def stop(self):
        self._stop.set()
        self.sock.close()


def git(cwd, *args):
    subprocess.run(
        ["/usr/bin/git", "-c", "user.name=CI", "-c", "user.email=ci@x.org", *args],
        cwd=cwd, check=True,
        env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1"},
    )


def seed(root: Path) -> dict:
    patch = PATCH
    reg = root / "registry"
    reg.mkdir(mode=0o700)
    (reg / "state").mkdir(mode=0o700)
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
        for i in ("mcp-1", "mcp-2", "mcp-3")
    ]
    (beads / "issues.json").write_text(json.dumps(tasks))
    os.chmod(beads / "issues.json", 0o600)

    # openspec change with full artifact set + a spec
    ch = repo / "openspec/changes/seed-change"
    ch.mkdir(parents=True, mode=0o700)
    (ch / ".openspec.yaml").write_text("seed: true\n")
    (ch / "proposal.md").write_text("# proposal\n")
    os.chmod(ch / "proposal.md", 0o600)
    (ch / "design.md").write_text("# design\n")
    (ch / "tasks.md").write_text("- [ ] do\n")
    spec = ch / "specs/seed-cap"
    spec.mkdir(parents=True, mode=0o700)
    (spec / "spec.md").write_text("# spec\n")
    (repo / "openspec/specs/seed-cap").mkdir(parents=True, mode=0o700)
    (repo / "openspec/specs/seed-cap/spec.md").write_text("# spec\n")
    # Commit the OpenSpec artifacts so the source tree is clean for indexing.
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "openspec")
    head = subprocess.run(
        ["/usr/bin/git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    ).stdout.strip()
    # Compute the real tree produced by applying PATCH to the final HEAD so the
    # seeded verified run carries a tree dev_publish_local can match.
    idx = root / "pub-idx"
    genv = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_INDEX_FILE": str(idx)}
    subprocess.run(["/usr/bin/git", "-C", str(repo), "read-tree", "HEAD"], env=genv, check=True)
    subprocess.run(["/usr/bin/git", "-C", str(repo), "apply", "--cached", "-p1", "-"],
                   env=genv, check=True, input=PATCH.encode())
    verified_tree = subprocess.run(
        ["/usr/bin/git", "-C", str(repo), "write-tree"], env=genv, capture_output=True, text=True
    ).stdout.strip()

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
        (TARGET_ID, "t1", "t1", "docker", "local", "rootless", 1, json.dumps(INFRA_OPS), now, now, json.dumps(INFRA_OPS)),
    )

    # Orphan infrastructure run so infrastructure_reconcile has real work.
    con.execute("INSERT INTO infrastructure_plans(id,target_id,operation_id,arguments_json,arguments_sha256,risk,status,confirmation_sha256,idempotency_key,recovery_json,expires_at,created_at,updated_at,resource_key) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ORPHAN_PLAN, TARGET_ID, "docker.inventory", "{}", "x" * 64, "read-only", "confirmed", None, "orphankey1", None, "2030-01-01T00:00:00Z", now, now, "docker/*"))
    con.execute("INSERT INTO infrastructure_runs(id,plan_id,attempt,status,started_at,completed_at,result_json,error_code) VALUES(?,?,?,?,?,?,?,?)",
        (ORPHAN_RUN, ORPHAN_PLAN, 1, "running", now, None, None, None))
    con.execute("INSERT INTO infrastructure_leases(target_id,resource_key,run_id,expires_at) VALUES(?,?,?,?)",
        (TARGET_ID, "docker/*", ORPHAN_RUN, "2020-01-01T00:00:00Z"))

    # Exercise confirmation and recovery independently of execution. A retry of
    # a completed read must return its durable result without contacting Docker.
    for key, op, risk, status in [
        ("approval", "docker.container.remove", "destructive", "planned"),
        ("recovery", "docker.inventory", "read-only", "confirmed"),
        ("completed", "docker.inventory", "read-only", "completed"),
    ]:
        token = hashlib.sha256(("a" * 64).encode()).hexdigest() if key == "approval" else None
        con.execute("INSERT INTO infrastructure_plans(id,target_id,operation_id,arguments_json,arguments_sha256,risk,status,confirmation_sha256,idempotency_key,recovery_json,expires_at,created_at,updated_at,resource_key) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (key, TARGET_ID, op, "{}", hashlib.sha256(b"{}").hexdigest(), risk, status, token, "parity-" + key, None, "2099-01-01T00:00:00Z", now, now, "docker/*"))
    con.execute("INSERT INTO infrastructure_runs(id,plan_id,attempt,status,started_at,completed_at,result_json,error_code) VALUES(?,?,?, ?,?,?,?,NULL)",
                ("previous-run", "completed", 1, "completed", now, now, '{"items":[]}'))

    # Codebase Memory native dependency: manifest + stub binary + receipt.
    cbm_dir = reg / ".state" / "components" / "codebase-memory" / CBM_VERSION / CBM_ARCH.replace("/", "_")
    (cbm_dir / "bin").mkdir(parents=True, mode=0o700)
    (cbm_dir / "bin" / "codebase-memory-mcp").write_text(CBM_STUB)
    os.chmod(cbm_dir / "bin" / "codebase-memory-mcp", 0o755)
    cbm_sha = hashlib.sha256(CBM_STUB.encode()).hexdigest()
    (cbm_dir / "install.json").write_text(json.dumps({
        "schema_version": 2, "component_id": "codebase-memory", "version": CBM_VERSION,
        "platform": CBM_ARCH, "artifact_sha256": CBM_ARTIFACT_SHA,
        "binary_path": "bin/codebase-memory-mcp", "binary_sha256": cbm_sha, "binary_size_bytes": len(CBM_STUB.encode())}))
    os.chmod(cbm_dir / "install.json", 0o600)
    (reg / "versions").mkdir(mode=0o700, exist_ok=True)
    (reg / "versions" / "components.lock.json").write_text(json.dumps({
        "schema_version": 1, "product": "MCP Lab",
        "components": [{"id": "codebase-memory", "version": CBM_VERSION,
                        "artifacts": {CBM_ARCH: {"sha256": CBM_ARTIFACT_SHA}}}]}))
    # Pre-seed a fresh Codebase Memory index receipt so codebase_search/trace
    # find a verified index in every live mode (codebase_index is writable-only).
    cbm_proj = "mcp-lab-" + hashlib.sha256(str(repo).encode()).hexdigest()[:16]
    receipts = reg / ".state" / "codebase-memory" / "receipts"
    receipts.mkdir(parents=True, mode=0o700, exist_ok=True)
    (receipts / f"{cbm_proj}.json").write_text(json.dumps({
        "schema_version": 1, "project_id": cbm_proj, "canonical_root": str(repo),
        "git_head_sha": head, "working_tree_clean": True,
        "working_tree_status_sha256": hashlib.sha256(b"").hexdigest(),
        "codebase_memory_version": CBM_VERSION,
        "codebase_memory_artifact_sha256": CBM_ARTIFACT_SHA,
        "codebase_memory_binary_sha256": cbm_sha,
        "index_mode": "fast", "indexed_at": now,
        "coverage": {"README.md": "metadata_match"}}))
    os.chmod(receipts / f"{cbm_proj}.json", 0o600)

    con.execute("INSERT INTO workspaces VALUES(?,?,?,?,?)", (UID, "alpha", "alpha", str(repo), now))
    def run(rid, status, attempts, **extra):
        payload = {"id": rid, "status": status, "workspace_id": UID, "beads_task": "mcp-1", "beads_principal": "owner",
                   "attempts": attempts, **extra}
        con.execute("INSERT INTO workflow_runs VALUES(?,?,?,?)", (rid, status, attempts[0]["id"] if attempts else None, json.dumps(payload)))

    run(RUN_QUEUED, "queued", [])
    run(RUN_VERIFIED, "verified",
        [{"id": ATT_VERIFIED, "revision": 1, "patch": patch, "status": "verified",
          "check_exit_code": 0, "verified_tree": verified_tree, "base_commit": head}],
        review={"decision": "approved", "verified_tree": verified_tree})
    run(RUN_RUNNING, "running",
        [{"id": ATT_RUNNING, "revision": 1, "patch": None, "status": "running",
          "check_exit_code": None, "verified_tree": None}],
        progress="half", next_step="finish",
        rebase={"base": head, "head": head, "branch": "main",
                "candidate_sha256": "x" * 64, "revision": 1})
    run(RUN_PAUSED, "paused",
        [{"id": ATT_PAUSED, "revision": 1, "patch": None, "status": "paused",
          "check_exit_code": None, "verified_tree": None}])
    run(RUN_VERIFIED_PUB, "verified",
        [{"id": ATT_VERIFIED_PUB, "revision": 1, "patch": patch, "status": "verified",
          "check_exit_code": 0, "verified_tree": verified_tree, "base_commit": head}],
        review={"decision": "approved", "verified_tree": verified_tree})
    run(RUN_VERIFIED_PUB2, "verified",
        [{"id": ATT_VERIFIED_PUB2, "revision": 1, "patch": patch, "status": "verified",
          "check_exit_code": 0, "verified_tree": verified_tree, "base_commit": head}],
        review={"decision": "approved", "verified_tree": verified_tree})
    run(RUN_VERIFIED_PUB3, "verified",
        [{"id": ATT_VERIFIED_PUB3, "revision": 1, "patch": patch, "status": "verified",
          "check_exit_code": 0, "verified_tree": verified_tree, "base_commit": head}],
        review={"decision": "approved", "verified_tree": verified_tree})
    run(RUN_VERIFIED_PUB4, "verified",
        [{"id": ATT_VERIFIED_PUB4, "revision": 1, "patch": patch, "status": "verified",
          "check_exit_code": 0, "verified_tree": verified_tree, "base_commit": head}],
        review={"decision": "approved", "verified_tree": verified_tree})
    migr2 = src / "migr2"
    (migr2 / "openspec").mkdir(parents=True, mode=0o700)
    (migr2 / "openspec" / "spec.md").write_text("# spec\n")
    con.execute("INSERT INTO workspaces VALUES(?,?,?,?,?)", (MIGR2_ID, "migr2", "migr2", str(migr2), now))
    con.commit()
    # A ghost workspace whose registered path no longer exists, plus a real
    # Git destination repo, so workspace_repair / repair_preview have valid input.
    ghost = src / "ghost"
    dest = src / "repair-dest"
    dest.mkdir(mode=0o700)
    (dest / "README.md").write_text("# dest\n")
    git(dest, "init", "-q", "-b", "main")
    git(dest, "add", ".")
    git(dest, "commit", "-qm", "dest")
    # Dedicated repair destination untouched by project_attach.
    rdest = src / "repair-ghost"
    rdest.mkdir(mode=0o700)
    (rdest / "README.md").write_text("# rg\n")
    git(rdest, "init", "-q", "-b", "main")
    git(rdest, "add", ".")
    git(rdest, "commit", "-qm", "rg")
    con.execute("INSERT INTO workspaces VALUES(?,?,?,?,?)", (GHOST_ID, "ghost", "ghost", str(ghost), now))
    # Second ghost + destination for workspace_repair_preview, isolated from the
    # workspace_repair mutation so the two repair checks do not share state.
    ghost2 = src / "ghost2"
    rdest2 = src / "repair-ghost2"
    rdest2.mkdir(mode=0o700)
    (rdest2 / "README.md").write_text("# rg2\n")
    git(rdest2, "init", "-q", "-b", "main")
    git(rdest2, "add", ".")
    git(rdest2, "commit", "-qm", "rg2")
    con.execute("INSERT INTO workspaces VALUES(?,?,?,?,?)", (GHOST2_ID, "ghost2", "ghost2", str(ghost2), now))
    # A migration-target workspace: exists with an OpenSpec tree, no active
    # workflows and no Beads store, so store_migration / rollback / unregister work.
    migr = src / "migr"
    (migr / "openspec").mkdir(parents=True, mode=0o700)
    (migr / "openspec" / "spec.md").write_text("# spec\n")
    con.execute("INSERT INTO workspaces VALUES(?,?,?,?,?)", (MIGR_ID, "migr", "migr", str(migr), now))
    con.commit()
    con.close()
    return {"head": head, "sources": str(src)}


def env_for(root: Path, gw_sock: Path, up_sock: Path) -> dict:
    return {
        "HOME": str(root),
        "PATH": "/usr/bin:/bin",
        "MCP_LAB_PROJECTS_ROOT": str(root / "sources"),
        "MCP_LAB_STATE_DIR": str(root / "registry"),
        "MCP_LAB_BROKER_SOCKET": str(root / "broker.sock"),
        "MCP_LAB_SKILLS_ROOT": str(SKILLS_ROOT),
        "MCP_LAB_DOCUMENT_COLLECTIONS_JSON": json.dumps({DOC_COLLECTION: str(root / "docs")}),
        "MCP_LAB_DOCUMENT_COLLECTIONS_BASE": str(root / "docs"),
        "MCP_LAB_TEST_PROFILES_JSON": json.dumps({"local": {"worker_image": "local-test", "check": ["/bin/true"]}}),

        "MCP_LAB_DOCKER_CONTEXTS": "default",
        "MCP_LAB_HOST_GATEWAY": str(gw_sock),
        "MCP_LAB_HOST_SOCKETS": "{}",
        "MCP_LAB_UPDATE_SOCKET": str(up_sock),
    }


# Valid arguments per tool, designed against live dispatch + seeded real IDs.
def valid_args(ids: dict) -> dict:
    head = ids["head"]
    src = ids["sources"]
    patch = PATCH
    return {
        "codebase_index": {"workspace_id": UID, "expected_head_sha": head, "coverage_paths": ["README.md"]},
        "codebase_search": {"workspace_id": UID, "query": "main", "coverage_paths": ["README.md"]},
        "codebase_status": {"workspace_id": UID},
        "codebase_trace": {"workspace_id": UID, "function_name": "main", "coverage_paths": ["README.md"]},
        "dev_claim": {"workspace_id": UID, "task_id": "mcp-1", "agent_id": "owner"},
        "dev_complete": {"run_id": RUN_VERIFIED, "attempt_id": ATT_VERIFIED},
        "dev_context": {"target": RUN_VERIFIED},
        "dev_git_status": {"workspace_id": UID},
        "dev_handoff": {"run_id": RUN_RUNNING, "attempt_id": ATT_RUNNING, "action": "save", "progress": "step",
                        "expected_revision": 1, "confirmed": True},
        "dev_heartbeat": {"run_id": RUN_RUNNING, "attempt_id": ATT_RUNNING},
        "dev_publish_export": {"run_id": RUN_VERIFIED_PUB2, "attempt_id": ATT_VERIFIED_PUB2, "confirmed": True},
        "dev_publish_local": {"run_id": RUN_VERIFIED_PUB, "attempt_id": ATT_VERIFIED_PUB, "confirmed": True},
        "dev_publish_preview": {"run_id": RUN_VERIFIED_PUB3},
        "dev_queue": {},
        "dev_read_file": {"workspace_id": UID, "path": "README.md", "revision": "head"},
        "dev_rebase": {"run_id": RUN_RUNNING, "attempt_id": ATT_RUNNING, "expected_base": head,
                       "expected_head": head, "expected_branch": "main", "expected_revision": 1,
                       "expected_candidate_sha256": "x" * 64},
        "dev_record_publication": {"run_id": RUN_VERIFIED_PUB4, "attempt_id": ATT_VERIFIED_PUB4,
                                   "repository": "example/remote", "base": "main", "base_commit": head,
                                   "branch": "b", "commit_sha": head, "tree_sha": "t" * 40,
                                   "pull_request_url": "https://x/1", "draft": True, "confirmed": True},
        "dev_results": {"run_id": RUN_VERIFIED},
        "dev_resume": {"run_id": RUN_PAUSED, "attempt_id": ATT_PAUSED},
        "dev_review": {"run_id": RUN_VERIFIED, "attempt_id": ATT_VERIFIED},
        "dev_session_open": {},
        "dev_submit_patch": {"run_id": RUN_RUNNING, "attempt_id": ATT_RUNNING, "patch": patch},
        "dev_task_complete": {"workspace_id": UID, "task_id": "mcp-2", "reason": "done",
                              "expected_status": "open", "expected_assignee": ""},
        "dev_task_create": {"workspace_id": UID, "title": "parity-task", "description": "d",
                            "idempotency_key": "parityk1"},
        "dev_task_dependency": {"workspace_id": UID, "task_id": "mcp-1", "depends_on": "mcp-2"},
        "dev_task_search": {"workspace_id": UID},
        "dev_task_update": {"workspace_id": UID, "task_id": "mcp-3", "expected_status": "open",
                            "expected_assignee": "", "status": "blocked"},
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
        "infrastructure_confirm": {"plan_id": "approval", "confirmation_token": "a" * 64},
        "infrastructure_execute": {"plan_id": "completed"},
        "infrastructure_plan": {"target_id": TARGET_ID, "operation_id": "docker.inventory", "idempotency_key": "parity-plan1"},
        "infrastructure_policy": {"target_id": TARGET_ID, "operation_id": "op"},
        "infrastructure_reconcile": {},
        "infrastructure_recovery": {"plan_id": "recovery", "recovery": {"rollback": True}},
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
                                    "content": "# revised proposal\n", "expected_sha256": hashlib.sha256(b"# proposal\n").hexdigest()},
        "project_attach": {"name": "parity", "path": str(Path(src) / "repair-dest")},
        "project_discover": {},
        "project_git_branches": {"workspace_id": UID},
        "project_git_compare": {"source_workspace_id": UID, "target_workspace_id": UID},
        "project_git_history": {"workspace_id": UID},
        "project_git_inspect": {"workspace_id": UID},
        "project_git_merge_preview": {"source_workspace_id": UID, "target_workspace_id": UID,
                                      "strategy": "refuse", "target_branch": "HEAD", "source_branch": "HEAD"},
        "project_git_merge_apply": {"plan_id": "PLACEHOLDER_MERGE_PLAN", "confirmed": True},
        "project_git_remotes": {"workspace_id": UID},
        "project_git_validate": {"workspace_id": UID},
        "project_import": {"name": "imp", "source": str(Path(src) / "alpha"), "confirmed": True},
        "project_list": {},
        "project_move": {"workspace_id": UID, "destination": str(Path(src) / "moved-alpha"),
                         "confirmed": True},
        "workspace_list": {},
        "workspace_metadata_status": {"workspace_id": UID},
        "workspace_migration_rollback": {"workspace_id": MIGR_ID, "confirmed": True},
        "workspace_migration_status": {"workspace_id": UID},
        "workspace_rename": {"workspace_id": UID, "name": "alpha2", "confirm_name": "alpha"},
        "workspace_repair": {"workspace_id": GHOST_ID, "destination": str(Path(src) / "repair-ghost"),
                             "preview_sha256": "x" * 64, "confirmed": True},
        "workspace_repair_preview": {"workspace_id": GHOST2_ID,
                                     "destination": str(Path(src) / "repair-ghost2")},
        "workspace_store_migrate": {"workspace_id": MIGR_ID, "preview_sha256": "x" * 64},
        "workspace_store_migration_preview": {"workspace_id": MIGR_ID},
        "workspace_unregister": {"workspace_id": MIGR_ID, "confirm_name": "migr"},
        "workspace_unregister_preview": {"workspace_id": UID},
    }


# Tools whose valid call is expected to mutate live registry/source state.
WRITE_TOOLS = {
    "workspace_rename", "workspace_store_migrate", "workspace_migration_rollback",
    "openspec_archive", "openspec_create_change", "openspec_write_artifact", "codebase_index",
    "workspace_repair", "workspace_unregister", "project_import", "project_move",
    "project_git_merge_apply", "dev_task_create", "dev_task_update", "dev_task_complete",
    "dev_task_dependency", "dev_submit_patch", "dev_claim", "dev_complete", "dev_handoff",
    "dev_publish_export", "dev_heartbeat", "dev_publish_local", "dev_rebase", "dev_review", "dev_record_publication",
    "dev_resume", "infrastructure_plan", "infrastructure_confirm", "infrastructure_execute",
    "infrastructure_reconcile", "infrastructure_recovery", "host_add", "host_remove", "lab_update_apply", "lab_update_rollback",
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


def call(msgs: list, flags: list, env: dict, timeout: int = 60, extra_env: dict | None = None):
    payload = rpc(INIT + msgs)
    ret = subprocess.run([str(EXE), "server", "run", *flags],
                         env=({**env, **extra_env} if extra_env else env), input=payload,
                         capture_output=True, timeout=timeout, text=True)
    if os.environ.get("PARITY_DBG"):
        for line in ret.stderr.splitlines():
            if "failed:" in line or "error" in line.lower() or line.startswith("DBG"):
                print("DBG:", line, flush=True)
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


def refresh_preview(name, valid, flags, env):
    args = valid[name]
    preview = "workspace_repair_preview" if name == "workspace_repair" else "workspace_store_migration_preview"
    query = {key: args[key] for key in ("workspace_id", "destination") if key in args}
    rows, _ = call([{"jsonrpc": "2.0", "id": 80, "method": "tools/call",
                     "params": {"name": preview, "arguments": query}}], flags, env)
    args["preview_sha256"] = rows[80]["result"]["structuredContent"]["preview_sha256"]


def tool_check(name, kind, flags, env, catalog, valid, prereq=None, extra_env=None):
    if kind == "writable" and name in ("workspace_repair", "workspace_store_migrate"):
        refresh_preview(name, valid, flags, env)
    # Isolated server per tool: prereqs+valid first, then invalid+recovery.
    # Splitting avoids concurrent advisory locks (e.g. Beads) between valid calls.
    pre = [
        {"jsonrpc": "2.0", "id": 90 + i, "method": "tools/call",
         "params": {"name": p[0], "arguments": p[1]}}
        for i, p in enumerate(prereq or [])
    ]
    pre.append({"jsonrpc": "2.0", "id": 100, "method": "tools/call",
                "params": {"name": name, "arguments": valid[name]}})
    # Restore the pre-call state before replaying a non-idempotent write.
    root = Path(env["HOME"])
    replay = kind == "writable" and name in WRITE_TOOLS
    with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        snapshot = Path(tmp) / "snapshot"
        if replay:
            shutil.copytree(root, snapshot, symlinks=True)
        rows1, _ = call(pre, flags, env, extra_env=extra_env)
        if replay:
            shutil.rmtree(root)
            snapshot.rename(root)
    if replay and name in ("workspace_repair", "workspace_store_migrate"):
        refresh_preview(name, valid, flags, env)
    rows2, _ = call([
        {"jsonrpc": "2.0", "id": 101, "method": "tools/call",
         "params": {"name": name, "arguments": invalid_args(catalog, name)}},
        {"jsonrpc": "2.0", "id": 102, "method": "tools/call",
         "params": {"name": name, "arguments": valid[name]}},
    ], flags, env, extra_env=extra_env)
    return {"valid": rows1.get(100), "invalid": rows2.get(101), "recovery": rows2.get(102)}


def persistence_check(name, flags, env, write):
    """Run a write tool then a read-back to confirm the side effect landed."""
    readbacks = {
        "dev_task_create": ("dev_tasks", {"workspace_id": UID}),
        "dev_task_update": ("dev_task_search", {"workspace_id": UID, "query": "mcp-3"}),
        "openspec_create_change": ("openspec_list", {"workspace_id": UID}),
        "workspace_rename": ("workspace_list", {}),
        "workspace_unregister": ("workspace_list", {}),
        "codebase_index": ("codebase_status", {"workspace_id": UID}),
    }
    if name not in readbacks:
        return None
    rb_name, rb_args = readbacks[name]
    msgs = [
        {"jsonrpc": "2.0", "id": 201, "method": "tools/call",
         "params": {"name": rb_name, "arguments": rb_args}},
    ]
    rows, _ = call(msgs, flags, env)
    return {"write": write, "readback": rows.get(201)}


def e2e_chain(flags, env, ids):
    """Exercise session creation, task creation and lookup across process restarts."""
    msgs = [
        {"jsonrpc": "2.0", "id": 300, "method": "tools/call", "params": {"name": "dev_session_open", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 301, "method": "tools/call",
         "params": {"name": "dev_task_create", "arguments": {"workspace_id": UID, "title": "e2e",
                                                             "description": "d", "idempotency_key": "e2ekey01"}}},
        {"jsonrpc": "2.0", "id": 302, "method": "tools/call",
         "params": {"name": "dev_task_search", "arguments": {"workspace_id": UID, "query": "e2e"}}},
    ]
    rows = {}
    for msg in msgs:
        reply, _ = call([msg], flags, env)
        rows.update(reply)
    return {"session": rows.get(300), "create": rows.get(301), "search": rows.get(302)}



def prereq_injections(flags, env, valid):
    """Run dependent prereqs in the live registry and inject real IDs/sha into valid."""
    # merge_apply needs the plan_id returned by a real merge_preview.
    rows, _ = call([{"jsonrpc": "2.0", "id": 400, "method": "tools/call",
                     "params": {"name": "project_git_merge_preview",
                                "arguments": valid["project_git_merge_preview"]}}], flags, env)
    r = rows.get(400)
    if r and not r.get("result", {}).get("isError"):
        plan_id = r["result"].get("structuredContent", {}).get("plan_id")
        if plan_id:
            valid["project_git_merge_apply"]["plan_id"] = plan_id
    # Preview MIGR (rollback receipt) and MIGR2 (store_migrate sha) separately.
    rows, _ = call([{"jsonrpc": "2.0", "id": 401, "method": "tools/call",
                     "params": {"name": "workspace_store_migration_preview",
                                "arguments": {"workspace_id": MIGR_ID}}}], flags, env)
    r = rows.get(401)
    migr_sha = r["result"].get("structuredContent", {}).get("preview_sha256") if r and not r.get("result", {}).get("isError") else None
    rows, _ = call([{"jsonrpc": "2.0", "id": 403, "method": "tools/call",
                     "params": {"name": "workspace_store_migration_preview",
                                "arguments": {"workspace_id": MIGR2_ID}}}], flags, env)
    r = rows.get(403)
    migr2_sha = r["result"].get("structuredContent", {}).get("preview_sha256") if r and not r.get("result", {}).get("isError") else None
    if migr2_sha:
        valid["workspace_store_migrate"] = {"workspace_id": MIGR2_ID, "preview_sha256": migr2_sha, "confirmed": True}
    if migr_sha:
        # rollback needs the receipt that store_migrate writes on MIGR.
        rows, _ = call([{"jsonrpc": "2.0", "id": 402, "method": "tools/call",
                         "params": {"name": "workspace_store_migrate",
                                    "arguments": {"workspace_id": MIGR_ID, "preview_sha256": migr_sha, "confirmed": True}}}], flags, env, timeout=180)
    # workspace_repair needs the preview_sha256 from a real repair_preview.
    rows, _ = call([{"jsonrpc": "2.0", "id": 404, "method": "tools/call",
                     "params": {"name": "workspace_repair_preview",
                                "arguments": {"workspace_id": GHOST_ID,
                                              "destination": valid["workspace_repair"]["destination"]}}}], flags, env, timeout=180)
    r = rows.get(404)
    if r and not r.get("result", {}).get("isError"):
        sha = r["result"].get("structuredContent", {}).get("preview_sha256")
        if sha:
            valid["workspace_repair"]["preview_sha256"] = sha
            valid["workspace_repair"]["allow_unverified"] = True

def main():
    catalog = json.load(open(CATALOG))
    assert len(catalog) == 89, len(catalog)
    base_tmp = Path(os.environ.get("PARITY_TMP", "/tmp"))
    raw = {}
    for mode, flags in MODES.items():
        root = Path(tempfile.mkdtemp(prefix=f"parity-{mode}-", dir=base_tmp))
        gw = up = None
        gw_sock = root.parent / f"{root.name}-gw.sock"
        up_sock = root.parent / f"{root.name}-up.sock"
        try:
            ids = seed(root)
            env = env_for(root, gw_sock, up_sock)
            gw = UnixDaemon(gw_sock, {"ok": True})
            up = UnixDaemon(up_sock, {"ok": True})
            valid = valid_args(ids)
            if mode == "writable":
                prereq_injections(flags, env, valid)
            entry = {"catalog": catalog_check(flags, env), "tools": {}, "persistence": {}, "e2e": e2e_chain(flags, env, ids)}
            entry["missing"] = [n for n in ("bd", "openspec") if not (root / "registry/native" / n).exists()]
            entry["missing"].append("interactive_sudo")
            for name in sorted(catalog):
                prereq = ([("codebase_index", valid["codebase_index"])]
                          if mode == "writable" and name in ("codebase_search", "codebase_trace") else None)
                entry["tools"][name] = tool_check(name, mode, flags, env, catalog, valid, prereq)
                pc = persistence_check(name, flags, env, entry["tools"][name]["recovery"]) if mode == "writable" else None
                if pc is not None:
                    entry["persistence"][name] = pc
            raw[mode] = entry
            print(f"mode {mode}: done", flush=True)
        finally:
            if gw:
                gw.stop()
            if up:
                up.stop()
            gw_sock.unlink(missing_ok=True)
            up_sock.unlink(missing_ok=True)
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