use super::*;
use rusqlite::Connection;
use sha2::{Digest, Sha256};
use std::{fs::TryLockError, os::unix::fs::MetadataExt, path::PathBuf, time::Instant};

const WID: &str = "a0000000-0000-4000-8000-000000000001";
const DIGEST: &str = "f4c1bb234927f58cb591fe581f27187999fad378a7dca11f114cb27ded5c6d06";
fn sha(data: &[u8]) -> String {
    Sha256::digest(data)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

struct Owner {
    _base: tempfile::TempDir,
    root: PathBuf,
    state: PathBuf,
    bd: PathBuf,
}
impl Owner {
    fn new() -> Self {
        let base = tempfile::Builder::new()
            .prefix("native-owner-")
            .tempdir_in("/tmp")
            .unwrap();
        private(base.path());
        let root = base.path().join("owner");
        private(&root);
        let state = root.join("state");
        private(&state);
        let workspace = root.join("workspaces/alpha");
        private(&workspace);
        file(&root.join("state.maintenance.lock"), []);
        let dbpath = state.join("workspace-fixture-write.sqlite3");
        file(&dbpath, []);
        let db = Connection::open(dbpath).unwrap();
        db.execute_batch("PRAGMA user_version=12;
 CREATE TABLE workspaces(id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL, root_path TEXT NOT NULL, created_at TEXT NOT NULL);
 CREATE TABLE workflow_runs(id TEXT PRIMARY KEY, status TEXT NOT NULL, payload TEXT);
 CREATE TABLE workspace_bindings(private_specs INTEGER);").unwrap();
        db.execute(
            "INSERT INTO workspaces VALUES(?1,'alpha','alpha',?2,'2026-12-16T00:00:00Z')",
            [WID, workspace.to_str().unwrap()],
        )
        .unwrap();
        private(&root.join("native"));
        let bd = root.join("native/bd");
        let source = std::env::var_os("MCP_LAB_TEST_BD")
            .expect("set MCP_LAB_TEST_BD to pinned linux amd64 bd");
        fs::copy(source, &bd).unwrap();
        assert_eq!(sha(&fs::read(&bd).unwrap()), DIGEST, "untrusted bd");
        fs::set_permissions(&bd, fs::Permissions::from_mode(0o500)).unwrap();
        Self {
            _base: base,
            root,
            state,
            bd,
        }
    }
    fn connect(&self) -> Session {
        Session::start(&self.root, &[], true)
    }
    fn cli(&self, args: &[&str], success: bool) -> String {
        let base = self.root.parent().unwrap();
        let out = Command::new("/usr/bin/timeout")
            .args(["--kill-after=2", "60"])
            .arg(&self.bd)
            .arg("--sandbox")
            .args(args)
            .env_clear()
            .env("PATH", "/usr/bin:/bin")
            .env("HOME", base)
            .env("BEADS_DIR", self.state.join("beads").join(WID))
            .env("BD_NON_INTERACTIVE", "1")
            .env("BD_DISABLE_METRICS", "1")
            .env("CI", "true")
            .current_dir(base)
            .output()
            .unwrap();
        let code = out.status.code().expect("bd terminated by signal");
        let err = String::from_utf8_lossy(&out.stderr);
        assert!(
            code < 124 && out.status.success() == success,
            "bd {args:?} code {code}: {err}"
        );
        let mut text = String::from_utf8(out.stdout).unwrap();
        if !success {
            text.push_str(&err)
        }
        text
    }
    fn show(&self, id: &str) -> Value {
        let rows: Vec<Value> =
            serde_json::from_str(&self.cli(&["show", id, "--json", "--readonly"], true)).unwrap();
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0]["id"], id);
        rows.into_iter().next().unwrap()
    }
    fn claim(&self, id: &str) {
        self.cli(&["assign", id, "w1"], true);
        self.cli(&["update", id, "--status", "in_progress"], true);
    }
    fn recover(&self, id: &str) {
        thread::sleep(Duration::from_secs(4));
        self.cli(&["assign", id, "w2", "--force"], true);
        claimed(&self.show(id), "w2");
    }
}
fn claimed(task: &Value, actor: &str) {
    assert_eq!(task["status"], "in_progress");
    assert_eq!(task["assignee"], actor);
}
fn ok(session: &mut Session, name: &str, args: Value) -> Value {
    let frame = session.call(name, args);
    assert!(
        frame.get("error").is_none() && frame["result"]["isError"] != true,
        "{name}: {frame}"
    );
    frame["result"]["structuredContent"].clone()
}
fn create(session: &mut Session, key: &str, title: &str) -> String {
    let value = ok(
        session,
        "dev_task_create",
        json!({"workspace_id":WID,"title":title,"description":"native e2e","idempotency_key":key}),
    );
    assert_eq!(value["created"], true);
    let id = format!("alpha-{}", &sha(key.as_bytes())[..16]);
    assert_eq!(value["task"]["id"], id);
    id
}
fn search(session: &mut Session, id: &str) {
    let result = ok(
        session,
        "dev_task_search",
        json!({"workspace_id":WID,"brief":true}),
    );
    let rows = result["result"].as_array().unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0]["id"], id);
}

#[test]
#[ignore = "requires checksum-verified native bd and isolated namespaces"]
fn lifecycle_and_restore() {
    let owner = Owner::new();
    let mut session = owner.connect();
    let s = &mut session;
    let id = create(s, "e2e-lifecycle-one", "e2e task");
    assert_eq!(
        fs::read(owner.state.join(format!("beads-{WID}.ready"))).unwrap(),
        b"mcp-lab-beads-store-v1"
    );
    assert!(
        !owner
            .state
            .join("beads")
            .join(WID)
            .join("issues.json")
            .exists()
    );
    search(s, &id);
    let row = owner.show(&id);
    assert_eq!(row["title"], "e2e task");
    assert_eq!(row["status"], "open");
    owner.claim(&id);
    claimed(&owner.show(&id), "w1");
    claimed(
        &ok(s, "dev_context", json!({"workspace_id":WID,"target":id}))["task"],
        "w1",
    );
    assert!(owner.cli(&["assign", &id, "w2"], false).contains("held by"));
    owner.cli(&["heartbeat", &id, "--actor", "w1"], true);
    owner.cli(&["heartbeat", &id, "--actor", "w2"], false);
    owner.cli(&["unclaim", &id, "--actor", "w1"], true);
    let closed = ok(
        s,
        "dev_task_complete",
        json!({"workspace_id":WID,"task_id":id,"expected_status":"open","expected_assignee":"","reason":"e2e done"}),
    );
    assert_eq!(closed["task"]["status"], "closed");
    assert_eq!(closed["task"]["notes"], "e2e done");
    let lease = create(s, "e2e-lease-expiry", "lease");
    owner.cli(&["config", "set", "claim.ttl", "2s"], true);
    owner.claim(&lease);
    owner.cli(&["assign", &lease, "w2"], false);
    owner.recover(&lease);
    let saved = ok(s, "lab_backup", json!({"action":"create"}));
    let manifest = Path::new(saved["path"].as_str().unwrap()).join("manifest.json");
    let value: Value = serde_json::from_slice(&fs::read(manifest).unwrap()).unwrap();
    let stores = &value["beads_stores"];
    assert!(
        stores.get(WID).is_some()
            || stores
                .as_array()
                .is_some_and(|a| a.iter().any(|v| v == WID))
    );
    let inode = owner.state.metadata().unwrap().ino();
    let restored = ok(
        s,
        "lab_backup",
        json!({"action":"restore","reference":saved["id"],"confirmed":true}),
    );
    assert_eq!(
        fs::metadata(restored["previous_state"].as_str().unwrap())
            .unwrap()
            .ino(),
        inode
    );
    claimed(&owner.show(&lease), "w2");
}

#[test]
#[ignore = "requires checksum-verified native bd and isolated namespaces"]
fn interrupted_update_preserves_lease() {
    let owner = Owner::new();
    let id = create(&mut owner.connect(), "e2e-fault", "fault");
    owner.claim(&id);
    let mut session = owner.connect();
    let lock = fs::File::open(owner.state.join(format!("beads-{WID}.lock"))).unwrap();
    session.send("tools/call",json!({"name":"dev_task_update","arguments":{"workspace_id":WID,"task_id":id,"expected_status":"in_progress","expected_assignee":"w1","expected_notes_sha256":sha(b""),"append_notes":"fault-injected"}}));
    // Observe the actual exclusive mutation lock. Waiting for the RPC reply
    // would only test a normal completed write followed by process shutdown.
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        match lock.try_lock_shared() {
            Err(TryLockError::WouldBlock) => break,
            Err(e) => panic!("{e}"),
            Ok(()) => lock.unlock().unwrap(),
        }
        assert!(
            Instant::now() < deadline,
            "update did not acquire the store lock"
        );
        thread::sleep(Duration::from_millis(1));
    }
    session.child.kill().unwrap();
    session.child.wait().unwrap();
    drop(session);
    search(&mut owner.connect(), &id);
    claimed(&owner.show(&id), "w1");
    owner.cli(&["config", "set", "claim.ttl", "2s"], true);
    owner.recover(&id);
}
