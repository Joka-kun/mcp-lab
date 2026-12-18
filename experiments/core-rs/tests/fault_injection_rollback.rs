//! Deterministic fault-injection coverage for migration, backup, restore and
//! rollback integrity. Each scenario injects exactly one named failure via
//! MCP_LAB_FAULT_INJECT (no sleeps, no race timing) and asserts the rollback
//! contract holds on the private /tmp fixture.
//!
//! Workspace tools are driven through the stdio MCP server (the CLI's flag
//! parser drops `--` prefixes, so `--confirm-preview`/`--confirm` never match);
//! backup/restore use the flagless CLI.
use std::{
    fs,
    io::{BufRead, BufReader, Read, Write},
    os::unix::fs::PermissionsExt,
    path::Path,
    process::{Child, ChildStdin, Command, Stdio},
    sync::mpsc,
    thread,
    time::Duration,
};

use rusqlite::{Connection, params};
use serde_json::{Value, json};

const WORKSPACE_ID: &str = "a0000000-0000-4000-8000-000000000001";
const ORIGINAL: &[u8] = b"original openspec tree\n";
const BIN: &str = env!("CARGO_BIN_EXE_mcp-lab-core-spike");

struct Fixture {
    _tmp: tempfile::TempDir,
    root: std::path::PathBuf,
}

impl Fixture {
    fn new() -> Self {
        let tmp = tempfile::tempdir().expect("private fixture below /tmp");
        let root = tmp.path().to_path_buf();
        fs::set_permissions(&root, fs::Permissions::from_mode(0o700)).unwrap();
        let ws = root.join("ws");
        fs::create_dir(&ws).unwrap();
        fs::set_permissions(&ws, fs::Permissions::from_mode(0o700)).unwrap();
        let state = root.join("state");
        fs::create_dir(&state).unwrap();
        fs::set_permissions(&state, fs::Permissions::from_mode(0o700)).unwrap();
        let openspec = ws.join("openspec");
        fs::create_dir(&openspec).unwrap();
        fs::set_permissions(&openspec, fs::Permissions::from_mode(0o700)).unwrap();
        fs::write(openspec.join("spec.md"), ORIGINAL).unwrap();
        // Registry with exactly the tables the migration/rollback path queries.
        let db_path = root.join("workspace-fixture-write.sqlite3");
        let db = Connection::open(&db_path).unwrap();
        db.pragma_update(None, "user_version", 12).unwrap();
        db.execute_batch(
            "CREATE TABLE workspaces(id TEXT PRIMARY KEY, name TEXT, name_key TEXT, root_path TEXT, created_at TEXT);
             CREATE TABLE workflow_runs(id TEXT PRIMARY KEY, status TEXT, payload TEXT);
             CREATE TABLE workspace_bindings(workspace_id TEXT PRIMARY KEY, private_specs INTEGER DEFAULT 0, git_anchor TEXT);",
        )
        .unwrap();
        db.execute(
            "INSERT INTO workspaces VALUES (?1, ?2, ?3, ?4, ?5)",
            params![
                WORKSPACE_ID,
                "Fault Fixture",
                "fault-fixture",
                ws.to_str().unwrap(),
                "20260101T000000Z"
            ],
        )
        .unwrap();
        drop(db);
        fs::set_permissions(&db_path, fs::Permissions::from_mode(0o600)).unwrap();
        Self { _tmp: tmp, root }
    }

    fn ws(&self) -> std::path::PathBuf {
        self.root.join("ws")
    }
    fn state(&self) -> std::path::PathBuf {
        self.root.join("state")
    }
    fn receipt(&self) -> std::path::PathBuf {
        self.state()
            .join("migrated")
            .join(WORKSPACE_ID)
            .join("receipt.json")
    }
    fn target(&self) -> std::path::PathBuf {
        self.state().join("specs").join(WORKSPACE_ID)
    }
    fn staged(&self) -> std::path::PathBuf {
        self.state()
            .join("specs")
            .join(format!(".staged-{WORKSPACE_ID}"))
    }
    fn db(&self) -> std::path::PathBuf {
        self.root.join("workspace-fixture-write.sqlite3")
    }
}

/// Flagless CLI for backup create/verify/restore.
fn cli(fixture: &Fixture, inject: Option<&str>, args: &[&str]) -> (i32, String, String) {
    let mut cmd = Command::new(BIN);
    cmd.args(args);
    cmd.env("HOME", &fixture.root);
    cmd.env("MCP_LAB_ROOT", &fixture.root);
    cmd.env("PATH", "/usr/bin:/bin");
    if let Some(stage) = inject {
        cmd.env("MCP_LAB_FAULT_INJECT", stage);
    }
    let out = cmd.output().expect("cli run");
    (
        out.status.code().unwrap_or(-1),
        String::from_utf8_lossy(&out.stdout).into_owned(),
        String::from_utf8_lossy(&out.stderr).into_owned(),
    )
}

struct Server {
    child: Child,
    input: ChildStdin,
    output: mpsc::Receiver<Value>,
}

impl Server {
    fn start(fixture: &Fixture, inject: Option<&str>) -> Self {
        let mut cmd = Command::new(BIN);
        cmd.arg("server")
            .arg("run")
            .current_dir(&fixture.root)
            .env_clear()
            .env("MCP_LAB_SPIKE_DIR", &fixture.root)
            .env("MCP_LAB_SPIKE_WRITABLE", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped());
        if let Some(stage) = inject {
            cmd.env("MCP_LAB_FAULT_INJECT", stage);
        }
        let mut child = cmd.spawn().expect("stdio server spawn");
        let input = child.stdin.take().expect("piped stdin");
        let stdout = child.stdout.take().expect("piped stdout");
        let (sender, output) = mpsc::sync_channel(4);
        thread::spawn(move || {
            for line in BufReader::new(stdout.take(256 * 1024)).lines() {
                let Ok(frame) = line.and_then(|line| Ok(serde_json::from_str::<Value>(&line)?))
                else {
                    return;
                };
                if sender.send(frame).is_err() {
                    return;
                }
            }
        });
        let mut server = Self {
            child,
            input,
            output,
        };
        server.initialize();
        server
    }

    fn send(&mut self, frame: Value) {
        writeln!(self.input, "{frame}").expect("server stdin");
        self.input.flush().expect("server stdin flush");
    }

    fn initialize(&mut self) {
        self.send(json!({"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                       "clientInfo": {"name": "fault-injection", "version": "1"}}}));
        let frame = loop {
            let frame = self
                .output
                .recv_timeout(Duration::from_secs(10))
                .expect("initialize");
            if frame.get("id").and_then(Value::as_u64) == Some(1) {
                break frame;
            }
        };
        assert_eq!(frame["id"], 1, "{frame}");
        self.send(json!({"jsonrpc": "2.0", "method": "notifications/initialized"}));
    }

    /// Returns (is_error, detail-or-structuredContent).
    fn call(&mut self, id: u32, tool: &str, args: Value) -> (bool, Value) {
        self.send(json!({"jsonrpc": "2.0", "id": id, "method": "tools/call",
            "params": {"name": tool, "arguments": args}}));
        let frame = loop {
            let frame = self
                .output
                .recv_timeout(Duration::from_secs(10))
                .expect("tool response");
            if frame.get("id").and_then(Value::as_u64) == Some(u64::from(id)) {
                break frame;
            }
        };
        assert_eq!(frame["id"], id, "{frame}");
        let result = &frame["result"];
        let is_error = result["isError"].as_bool().unwrap_or(false);
        if is_error {
            let text = result["content"][0]["text"]
                .as_str()
                .unwrap_or("")
                .to_string();
            (true, Value::String(text))
        } else {
            (false, result["structuredContent"].clone())
        }
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn preview_sha(server: &mut Server) -> String {
    let (is_error, payload) = server.call(
        1,
        "workspace_store_migration_preview",
        json!({"workspace_id": WORKSPACE_ID}),
    );
    assert!(!is_error, "preview failed: {payload}");
    payload["preview_sha256"]
        .as_str()
        .expect("preview digest")
        .to_string()
}

fn migrate(server: &mut Server) -> (bool, Value) {
    let sha = preview_sha(server);
    server.call(
        2,
        "workspace_store_migrate",
        json!({"workspace_id": WORKSPACE_ID, "preview_sha256": sha, "confirmed": true}),
    )
}

/// Stage 1: digest check fails after staging. The staged copy is cleaned, the
/// original snapshot is untouched, and no receipt or target is published.
#[test]
fn migration_digest_failure_after_staging_preserves_original_and_withholds_receipt() {
    let fixture = Fixture::new();
    let mut server = Server::start(&fixture, Some("migration-digest-after-staging"));
    let (is_error, detail) = migrate(&mut server);
    assert!(is_error, "injected failure must abort migration");
    assert!(
        detail
            .as_str()
            .unwrap()
            .contains("Error executing tool workspace_store_migrate"),
        "{detail}"
    );
    assert_eq!(
        fs::read(fixture.ws().join("openspec/spec.md")).unwrap(),
        ORIGINAL
    );
    assert!(
        !fixture.staged().exists(),
        "staging must be cleaned on failure"
    );
    assert!(!fixture.target().exists(), "no target may be published");
    assert!(!fixture.receipt().exists(), "receipt must not be published");
}

/// Stage 2: the quarantine rename fails after the digest checks passed. The
/// staging tree is preserved for reconciliation and the original is intact.
#[test]
fn migration_quarantine_rename_failure_holds_staging_and_original() {
    let fixture = Fixture::new();
    let mut server = Server::start(&fixture, Some("migration-quarantine-rename"));
    let (is_error, detail) = migrate(&mut server);
    assert!(is_error, "injected failure must abort migration");
    assert!(
        detail
            .as_str()
            .unwrap()
            .contains("Error executing tool workspace_store_migrate"),
        "{detail}"
    );
    assert_eq!(
        fs::read(fixture.ws().join("openspec/spec.md")).unwrap(),
        ORIGINAL
    );
    assert!(
        fixture.staged().is_dir(),
        "staging must be preserved on rename failure"
    );
    assert_eq!(
        fs::read(fixture.staged().join("spec.md")).unwrap(),
        ORIGINAL
    );
    assert!(!fixture.target().exists(), "no target may be published");
    assert!(!fixture.receipt().exists(), "receipt must not be published");
}

/// Stage 3: backup copy fails mid-copy. The partial bundle is removed and no
/// manifest is published.
#[test]
fn backup_mid_copy_failure_leaves_no_published_bundle() {
    let fixture = Fixture::new();
    let (code, out, err) = cli(&fixture, Some("backup-mid-copy"), &["backup", "create"]);
    assert_ne!(code, 0, "injected failure must abort backup");
    assert!(out.contains("injected backup copy failure"), "{out} {err}");
    let backups = fixture.root.join("backups");
    assert!(backups.is_dir());
    assert!(
        !fs::read_dir(&backups).unwrap().any(|entry| entry.is_ok()),
        "partial bundle must be cleaned"
    );
}

/// Stage 4: restore fails before any live SQLite mutation. The live database
/// is byte-identical and the bundle remains verifiable.
#[test]
fn restore_failure_before_mutation_leaves_live_db_unchanged() {
    let fixture = Fixture::new();
    let (code, out, err) = cli(&fixture, None, &["backup", "create"]);
    assert_eq!(code, 0, "baseline backup failed: {err}");
    let created: Value = serde_json::from_str(&out).expect("backup create JSON");
    let id = created["id"].as_str().expect("backup id").to_string();
    let before = fs::read(fixture.db()).unwrap();
    let (code, out, err) = cli(
        &fixture,
        Some("restore-before-mutation"),
        &["backup", "restore", &id],
    );
    assert_ne!(code, 0, "injected failure must abort restore");
    assert!(
        out.contains("injected restore failure before live mutation"),
        "{out} {err}"
    );
    assert_eq!(
        fs::read(fixture.db()).unwrap(),
        before,
        "live DB must be unchanged"
    );
    assert!(
        !fixture.root.join("runs").exists(),
        "no live tree may be mutated"
    );
    let (code, _, err) = cli(&fixture, None, &["backup", "verify", &id]);
    assert_eq!(code, 0, "bundle must remain verifiable: {err}");
}

/// Stage 5: rollback fails after the state move. The receipt stays intact and
/// authoritative, the published target is restored in place, and the quarantine
/// tree is preserved.
#[test]
fn rollback_after_state_move_keeps_receipt_and_restores_target() {
    let fixture = Fixture::new();
    let mut server = Server::start(&fixture, None);
    let (is_error, detail) = migrate(&mut server);
    assert!(!is_error, "baseline migration failed: {detail}");
    let receipt_before = fs::read(fixture.receipt()).unwrap();
    let receipt: Value = serde_json::from_slice(&receipt_before).unwrap();
    let quarantine = receipt["kinds"]["specs"]["quarantine"]
        .as_str()
        .expect("quarantine path")
        .to_string();
    let mut injected = Server::start(&fixture, Some("rollback-restore-rename"));
    let (is_error, detail) = injected.call(
        3,
        "workspace_migration_rollback",
        json!({"workspace_id": WORKSPACE_ID, "confirmed": true}),
    );
    assert!(is_error, "injected failure must abort rollback");
    assert!(
        detail
            .as_str()
            .unwrap()
            .contains("Error executing tool workspace_migration_rollback"),
        "{detail}"
    );
    assert_eq!(
        fs::read(fixture.receipt()).unwrap(),
        receipt_before,
        "receipt must be untouched"
    );
    assert_eq!(
        fs::read(fixture.target().join("spec.md")).unwrap(),
        ORIGINAL,
        "target must be restored in place"
    );
    assert_eq!(
        fs::read(Path::new(&quarantine).join("spec.md")).unwrap(),
        ORIGINAL,
        "quarantine must be preserved"
    );
    assert!(
        !fixture.ws().join("openspec").exists(),
        "original not restored yet"
    );
}

/// Control: without injection the migration publishes and the rollback fully
/// restores the original layout, proving the harness exercises the real paths.
#[test]
fn control_migration_publishes_and_rollback_restores_original_layout() {
    let fixture = Fixture::new();
    Connection::open(fixture.db()).unwrap().execute(
        "INSERT INTO workspace_bindings(workspace_id, private_specs, git_anchor) VALUES (?1,0,'anchor')",
        [WORKSPACE_ID],
    ).unwrap();
    let mut server = Server::start(&fixture, None);
    let (is_error, detail) = migrate(&mut server);
    assert!(!is_error, "migration failed: {detail}");
    assert!(fixture.receipt().is_file());
    assert_eq!(
        fs::read(fixture.target().join("spec.md")).unwrap(),
        ORIGINAL
    );
    assert!(!fixture.ws().join("openspec").exists());
    let (is_error, detail) = server.call(
        4,
        "workspace_migration_rollback",
        json!({"workspace_id": WORKSPACE_ID, "confirmed": true}),
    );
    assert!(!is_error, "rollback failed: {detail}");
    assert!(
        !fixture.receipt().exists(),
        "receipt must be removed on rollback"
    );
    assert_eq!(
        fs::read(fixture.ws().join("openspec/spec.md")).unwrap(),
        ORIGINAL
    );
    assert!(
        !fixture.target().exists(),
        "target must be removed on rollback"
    );
    let db = Connection::open(fixture.db()).unwrap();
    let private: i64 = db
        .query_row(
            "SELECT COALESCE((SELECT private_specs FROM workspace_bindings WHERE workspace_id=?1),0)",
            [WORKSPACE_ID],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(
        private, 0,
        "rollback must release the private OpenSpec binding"
    );
    let anchor: String = db
        .query_row(
            "SELECT git_anchor FROM workspace_bindings WHERE workspace_id=?1",
            [WORKSPACE_ID],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(anchor, "anchor");
}

#[test]
fn rollback_binding_failure_preserves_published_store_and_receipt() {
    let fixture = Fixture::new();
    let mut server = Server::start(&fixture, None);
    let (is_error, detail) = migrate(&mut server);
    assert!(!is_error, "migration failed: {detail}");
    let receipt_before = fs::read(fixture.receipt()).unwrap();
    let receipt: Value = serde_json::from_slice(&receipt_before).unwrap();
    let quarantine = Path::new(receipt["kinds"]["specs"]["quarantine"].as_str().unwrap());
    let db = Connection::open(fixture.db()).unwrap();
    db.execute_batch(
        "CREATE TRIGGER refuse_binding BEFORE UPDATE OF private_specs ON workspace_bindings
         WHEN NEW.private_specs=0 BEGIN SELECT RAISE(ABORT,'injected binding failure'); END;",
    )
    .unwrap();
    drop(db);
    let (is_error, detail) = server.call(
        4,
        "workspace_migration_rollback",
        json!({"workspace_id":WORKSPACE_ID,"confirmed":true}),
    );
    assert!(is_error, "rollback must fail: {detail}");
    assert_eq!(fs::read(fixture.receipt()).unwrap(), receipt_before);
    assert_eq!(
        fs::read(fixture.target().join("spec.md")).unwrap(),
        ORIGINAL
    );
    assert_eq!(fs::read(quarantine.join("spec.md")).unwrap(), ORIGINAL);
    assert!(!fixture.ws().join("openspec").exists());
    let db = Connection::open(fixture.db()).unwrap();
    let private: i64 = db
        .query_row(
            "SELECT private_specs FROM workspace_bindings WHERE workspace_id=?1",
            [WORKSPACE_ID],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(private, 1);
}

#[test]
fn rollback_resumes_after_interrupted_renames_and_commit() {
    for phase in ["retired", "restored", "committed"] {
        let fixture = Fixture::new();
        let mut server = Server::start(&fixture, None);
        let (is_error, detail) = migrate(&mut server);
        assert!(!is_error, "migration failed: {detail}");
        drop(server);
        let receipt_path = fixture.receipt();
        let receipt: Value = serde_json::from_slice(&fs::read(&receipt_path).unwrap()).unwrap();
        let quarantine = Path::new(receipt["kinds"]["specs"]["quarantine"].as_str().unwrap());
        let retired = receipt_path.parent().unwrap().join("rollback");
        fs::create_dir(&retired).unwrap();
        fs::set_permissions(&retired, fs::Permissions::from_mode(0o700)).unwrap();
        fs::rename(fixture.target(), retired.join("specs")).unwrap();
        if phase != "retired" {
            fs::rename(quarantine, fixture.ws().join("openspec")).unwrap();
        }
        if phase == "committed" {
            Connection::open(fixture.db())
                .unwrap()
                .execute(
                    "UPDATE workspace_bindings SET private_specs=0 WHERE workspace_id=?1",
                    [WORKSPACE_ID],
                )
                .unwrap();
        }
        let mut restarted = Server::start(&fixture, None);
        let (is_error, detail) = restarted.call(
            4,
            "workspace_migration_rollback",
            json!({"workspace_id":WORKSPACE_ID,"confirmed":true}),
        );
        assert!(!is_error, "{phase}: {detail}");
        assert_eq!(
            fs::read(fixture.ws().join("openspec/spec.md")).unwrap(),
            ORIGINAL
        );
        assert!(!fixture.target().exists());
        assert!(!receipt_path.exists());
        assert!(!retired.exists());
        let private: i64 = Connection::open(fixture.db())
            .unwrap()
            .query_row(
                "SELECT private_specs FROM workspace_bindings WHERE workspace_id=?1",
                [WORKSPACE_ID],
                |row| row.get(0),
            )
            .unwrap();
        assert_eq!(private, 0);
    }
}

fn stop_during_rollback(fixture: &Fixture, stage: &str) {
    let mut server = Server::start(fixture, Some(stage));
    server.send(json!({"jsonrpc":"2.0","id":4,"method":"tools/call",
        "params":{"name":"workspace_migration_rollback","arguments":{
            "workspace_id":WORKSPACE_ID,"confirmed":true}}}));
    let deadline = std::time::Instant::now() + Duration::from_secs(10);
    loop {
        if let Some(status) = server.child.try_wait().unwrap() {
            assert_eq!(status.code(), Some(86), "{stage}: {status}");
            return;
        }
        assert!(
            std::time::Instant::now() < deadline,
            "{stage}: process did not exit"
        );
        thread::sleep(Duration::from_millis(5));
    }
}

#[test]
fn rollback_recovers_after_real_process_exit_for_one_and_two_stores() {
    for with_beads in [false, true] {
        for stage in [
            "rollback-crash-after-retire",
            "rollback-crash-after-restore",
            "rollback-crash-after-commit",
        ] {
            let fixture = Fixture::new();
            if with_beads {
                let beads = fixture.ws().join(".beads");
                fs::create_dir_all(beads.join("embeddeddolt")).unwrap();
                fs::write(beads.join("config.yaml"), b"fixture: true\n").unwrap();
                fs::write(beads.join("embeddeddolt/data"), b"beads original").unwrap();
            }
            let mut initial = Server::start(&fixture, None);
            let (is_error, detail) = migrate(&mut initial);
            assert!(!is_error, "migration failed: {detail}");
            drop(initial);
            let receipt_before = fs::read(fixture.receipt()).unwrap();
            stop_during_rollback(&fixture, stage);
            assert_eq!(fs::read(fixture.receipt()).unwrap(), receipt_before);
            let retired = fixture.receipt().parent().unwrap().join("rollback");
            let first = if with_beads { "beads" } else { "specs" };
            assert!(retired.join(first).is_dir(), "{stage}: no durable progress");
            // Do not open the database here: the new MCP process must
            // recover any rollback journal left by the original process.
            let mut restarted = Server::start(&fixture, None);
            let (is_error, detail) = restarted.call(
                4,
                "workspace_migration_rollback",
                json!({"workspace_id":WORKSPACE_ID,"confirmed":true}),
            );
            assert!(!is_error, "{stage}, beads={with_beads}: {detail}");
            assert_eq!(
                fs::read(fixture.ws().join("openspec/spec.md")).unwrap(),
                ORIGINAL
            );
            if with_beads {
                assert_eq!(
                    fs::read(fixture.ws().join(".beads/embeddeddolt/data")).unwrap(),
                    b"beads original"
                );
                assert!(!fixture.state().join("beads").join(WORKSPACE_ID).exists());
            }
            assert!(!fixture.target().exists());
            assert!(!fixture.receipt().exists());
            assert!(!retired.exists());
            let private: i64 = Connection::open(fixture.db())
                .unwrap()
                .query_row(
                    "SELECT private_specs FROM workspace_bindings WHERE workspace_id=?1",
                    [WORKSPACE_ID],
                    |row| row.get(0),
                )
                .unwrap();
            assert_eq!(private, 0);
        }
    }
}

#[test]
fn rollback_refuses_changed_retired_copy_after_process_exit() {
    let fixture = Fixture::new();
    let mut server = Server::start(&fixture, None);
    let (is_error, detail) = migrate(&mut server);
    assert!(!is_error, "migration failed: {detail}");
    drop(server);
    let receipt_before = fs::read(fixture.receipt()).unwrap();
    let receipt: Value = serde_json::from_slice(&receipt_before).unwrap();
    let quarantine = Path::new(receipt["kinds"]["specs"]["quarantine"].as_str().unwrap());
    stop_during_rollback(&fixture, "rollback-crash-after-retire");
    let retired = fixture
        .receipt()
        .parent()
        .unwrap()
        .join("rollback/specs/spec.md");
    fs::write(&retired, b"changed after interruption").unwrap();
    let mut restarted = Server::start(&fixture, None);
    let (is_error, detail) = restarted.call(
        4,
        "workspace_migration_rollback",
        json!({"workspace_id":WORKSPACE_ID,"confirmed":true}),
    );
    assert!(is_error, "unexpected recovery: {detail}");
    assert_eq!(fs::read(&retired).unwrap(), b"changed after interruption");
    assert_eq!(fs::read(quarantine.join("spec.md")).unwrap(), ORIGINAL);
    assert_eq!(fs::read(fixture.receipt()).unwrap(), receipt_before);
    assert!(!fixture.ws().join("openspec").exists());
    assert!(!fixture.target().exists());
}

#[test]
fn rollback_refuses_concurrent_migration_lock_without_side_effects() {
    let fixture = Fixture::new();
    let mut server = Server::start(&fixture, None);
    let (is_error, detail) = migrate(&mut server);
    assert!(!is_error, "migration failed: {detail}");
    let receipt_before = fs::read(fixture.receipt()).unwrap();
    let lock = fs::File::open(&fixture.root).unwrap();
    lock.try_lock().unwrap();
    let (is_error, detail) = server.call(
        4,
        "workspace_migration_rollback",
        json!({"workspace_id":WORKSPACE_ID,"confirmed":true}),
    );
    assert!(is_error, "unexpected rollback: {detail}");
    assert_eq!(fs::read(fixture.receipt()).unwrap(), receipt_before);
    assert!(fixture.target().is_dir());
    assert!(
        !fixture
            .receipt()
            .parent()
            .unwrap()
            .join("rollback")
            .exists()
    );
    lock.unlock().unwrap();
    let (is_error, detail) = server.call(
        5,
        "workspace_migration_rollback",
        json!({"workspace_id":WORKSPACE_ID,"confirmed":true}),
    );
    assert!(!is_error, "rollback after unlock failed: {detail}");
}

#[test]
fn forward_migration_survives_process_exit_across_both_stores() {
    for point in [
        "apply-beads-quarantine",
        "apply-beads-publish",
        "apply-specs-quarantine",
        "apply-specs-publish",
        "apply-before-receipt",
        "apply-after-receipt",
        "apply-before-commit",
        "apply-after-commit",
    ] {
        let fixture = Fixture::new();
        let beads = fixture.ws().join(".beads");
        fs::create_dir_all(beads.join("embeddeddolt")).unwrap();
        fs::write(beads.join("config.yaml"), b"fixture: true\n").unwrap();
        fs::write(beads.join("embeddeddolt/data"), b"beads original").unwrap();
        let mut server = Server::start(&fixture, Some(point));
        let args = json!({"workspace_id":WORKSPACE_ID,"preview_sha256":preview_sha(&mut server),"confirmed":true});
        server.send(json!({"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"workspace_store_migrate","arguments":args}}));
        let deadline = std::time::Instant::now() + Duration::from_secs(10);
        while server.child.try_wait().unwrap().is_none() {
            assert!(std::time::Instant::now() < deadline, "{point}");
            thread::sleep(Duration::from_millis(5));
        }
        assert_eq!(server.child.wait().unwrap().code(), Some(86), "{point}");
        let mut retry = Server::start(&fixture, None);
        let (error, result) = retry.call(3, "workspace_store_migrate", args);
        assert!(!error, "{point}: {result}");
        let (error, result) = retry.call(
            4,
            "workspace_migration_rollback",
            json!({"workspace_id":WORKSPACE_ID,"confirmed":true}),
        );
        assert!(!error, "{point}: {result}");
        assert_eq!(
            fs::read(beads.join("embeddeddolt/data")).unwrap(),
            b"beads original"
        );
    }
}
