use super::*;
use rusqlite::Connection;
use std::{
    os::unix::{fs::symlink, net::UnixListener},
    path::PathBuf,
    time::Instant,
};

struct Lab {
    _home: tempfile::TempDir,
    root: PathBuf,
    socket: PathBuf,
    db: PathBuf,
    lock: PathBuf,
}
impl Lab {
    fn new() -> Self {
        let home = tempfile::tempdir_in("/tmp").unwrap();
        private(home.path());
        let root = home.path().join("registry");
        matrix::seed(&root);
        let db = root.join("state.sqlite3");
        fs::copy(root.join(matrix::WRITE), &db).unwrap();
        let lock = root.with_extension("maintenance.lock");
        file(&lock, []);
        Self {
            root,
            socket: home.path().join("broker.sock"),
            db,
            lock,
            _home: home,
        }
    }
    fn command(&self) -> Command {
        let mut cmd = Session::command();
        cmd.env("HOME", self._home.path())
            .env("MCP_LAB_STATE_DIR", &self.root)
            .env("MCP_LAB_BROKER_SOCKET", &self.socket)
            .args(["server", "run", "--live-read-only"]);
        cmd
    }
    fn observe(&self) -> Session {
        Session::connect(self.command(), &[], true)
    }
    fn refused(&self, s: &mut Session) {
        for name in ["workspace_list", "project_list"] {
            let frame = s.call(name, json!({}));
            assert_eq!(frame["result"]["isError"], true, "{frame}");
            assert!(!frame.to_string().contains(self.root.to_str().unwrap()));
        }
        assert_eq!(invoke(s, "lab_status")["state_status"], "unavailable");
    }
}
fn invoke(s: &mut Session, name: &str) -> Value {
    let v = s.call(name, json!({}));
    assert!(v["result"]["structuredContent"].is_object(), "{v}");
    v["result"]["structuredContent"].clone()
}

#[test]
fn profiles_and_mode_separation() {
    let lab = Lab::new();
    for (profile, flags) in matrix::PROFILES {
        let mut cmd = Session::command();
        cmd.args(["server", "run"])
            .env("HOME", lab._home.path())
            .env("MCP_LAB_SPIKE_DIR", &lab.root);
        let mut s = Session::connect(cmd, flags, true);
        let status = invoke(&mut s, "lab_status");
        assert_eq!(status["access_profile"], profile);
        assert_eq!(status["schema_version"], 12);
        assert!(
            s.call("lab_status", json!({"access_profile":"full"}))
                .get("error")
                .is_some()
        );
    }
    for key in [
        "MCP_LAB_SPIKE_DIR",
        "MCP_LAB_SPIKE_WRITABLE",
        "MCP_LAB_SPIKE_QUEUE",
    ] {
        let output = lab.command().env(key, "1").output().unwrap();
        assert!(!output.status.success());
        assert!(
            String::from_utf8_lossy(&output.stderr).contains("mutually exclusive"),
            "{output:?}"
        );
    }
}

#[test]
fn inventory_and_health() {
    let lab = Lab::new();
    let mut s = lab.observe();
    s.send("tools/list", json!({}));
    let catalog = s.receive();
    let mut names: Vec<_> = catalog["result"]["tools"]
        .as_array()
        .unwrap()
        .iter()
        .map(|t| t["name"].as_str().unwrap())
        .collect();
    names.sort();
    assert_eq!(names, ["lab_status", "project_list", "workspace_list"]);
    let before = fs::read(&lab.db).unwrap();
    assert_eq!(&before[60..64], &12u32.to_be_bytes());
    let server = UnixListener::bind(&lab.socket).unwrap();
    fs::set_permissions(&lab.socket, fs::Permissions::from_mode(0o600)).unwrap();
    server.set_nonblocking(true).unwrap();
    let worker = thread::spawn(move || {
        let start = Instant::now();
        let mut client = loop {
            match server.accept() {
                Ok((client, _)) => break client,
                Err(e)
                    if e.kind() == std::io::ErrorKind::WouldBlock
                        && start.elapsed() < Duration::from_secs(5) =>
                {
                    thread::sleep(Duration::from_millis(2))
                }
                Err(e) => panic!("{e}"),
            }
        };
        client
            .set_read_timeout(Some(Duration::from_secs(3)))
            .unwrap();
        let mut request = String::new();
        BufReader::new((&client).take(128))
            .read_line(&mut request)
            .unwrap();
        assert_eq!(
            serde_json::from_str::<Value>(&request).unwrap(),
            json!({"operation":"health"})
        );
        writeln!(client,"{}",json!({"ok":true,"result":{"status":"ok","effective_worker_slots":0,"private":"hidden"}})).unwrap();
    });
    let status = invoke(&mut s, "lab_status");
    worker.join().unwrap();
    assert_eq!(status["access_profile"], "read_only");
    assert_eq!(
        status["broker_capacity"],
        json!({"status":"ok","effective_worker_slots":0})
    );
    assert_eq!(status["effective_worker_capacity"], 0);
    assert_eq!(status["registered_workspace_count"], 3);
    for name in ["workspace_list", "project_list"] {
        assert_eq!(invoke(&mut s, name)["result"].as_array().unwrap().len(), 3);
    }
    assert_eq!(fs::read(&lab.db).unwrap(), before);
    Connection::open(&lab.db)
        .unwrap()
        .execute_batch("UPDATE workspaces SET name='updated' WHERE name='alpha'")
        .unwrap();
    assert!(
        invoke(&mut s, "workspace_list")["result"]
            .as_array()
            .unwrap()
            .iter()
            .any(|r| r["name"] == "updated")
    );
}

#[test]
fn missing_broker_and_client_overrides() {
    let lab = Lab::new();
    let mut s = lab.observe();
    assert_eq!(
        invoke(&mut s, "lab_status").get("broker_capacity"),
        Some(&Value::Null)
    );
    for (name, args) in [
        ("lab_status", json!({"access_profile":"full"})),
        ("workspace_list", json!({"path":"/tmp"})),
        ("workspace_unregister", json!({})),
    ] {
        let v = s.call(name, args);
        assert!(v.get("error").is_some() || v["result"]["isError"] == true);
    }
    assert!(!lab.socket.exists());
}

#[test]
fn maintenance_restore_missing_and_symlink() {
    let lab = Lab::new();
    let mut s = lab.observe();
    let lock = fs::File::open(&lab.lock).unwrap();
    lock.try_lock().unwrap();
    lab.refused(&mut s);
    drop(lock);
    let marker = lab.root.with_extension("restore-pending");
    file(&marker, []);
    lab.refused(&mut s);
    fs::remove_file(marker).unwrap();
    let journal = lab.root.join("state.sqlite3-journal");
    symlink(&lab.db, &journal).unwrap();
    lab.refused(&mut s);
    fs::remove_file(journal).unwrap();
    fs::set_permissions(&lab.db, fs::Permissions::from_mode(0o644)).unwrap();
    lab.refused(&mut s);
    fs::set_permissions(&lab.db, fs::Permissions::from_mode(0o600)).unwrap();
    let saved = lab.root.join("saved");
    fs::rename(&lab.db, &saved).unwrap();
    lab.refused(&mut s);
    assert!(!lab.db.exists());
    symlink(&saved, &lab.db).unwrap();
    lab.refused(&mut s);
    fs::remove_file(&lab.db).unwrap();
    fs::rename(saved, &lab.db).unwrap();
    assert_eq!(
        invoke(&mut s, "lab_status")["registered_workspace_count"],
        3
    );
    fs::remove_file(&lab.lock).unwrap();
    lab.refused(&mut s);
    assert!(!lab.lock.exists());
}

#[test]
fn wrong_schema_and_wal() {
    let lab = Lab::new();
    let mut s = lab.observe();
    let db = Connection::open(&lab.db).unwrap();
    for version in [11, 13] {
        db.pragma_update(None, "user_version", version).unwrap();
        lab.refused(&mut s);
    }
    db.execute_batch("PRAGMA user_version=12; PRAGMA journal_mode=WAL;")
        .unwrap();
    drop(db);
    let entries = || {
        fs::read_dir(&lab.root)
            .unwrap()
            .map(|f| f.unwrap().file_name())
            .collect::<std::collections::BTreeSet<_>>()
    };
    let before = entries();
    lab.refused(&mut s);
    assert_eq!(entries(), before);
}

// Exit with dirty pages on disk, bypassing SQLite's normal rollback on drop.
// The child only works on a newly created copy, never an existing registry.
#[test]
fn interrupted_transaction() {
    if std::env::var_os("QUALIFICATION_CRASH_WRITER").is_some() {
        let mut out = fs::File::create_new("crash.sqlite3").unwrap();
        out.set_permissions(fs::Permissions::from_mode(0o600))
            .unwrap();
        {
            let source = Lab::new();
            out.write_all(&fs::read(source.db).unwrap()).unwrap();
        }
        drop(out);
        let db = Connection::open("crash.sqlite3").unwrap();
        db.execute_batch(
            "PRAGMA journal_mode=DELETE; PRAGMA synchronous=FULL;
            PRAGMA cache_size=2; BEGIN EXCLUSIVE;
            UPDATE workspaces SET name='uncommitted';
            CREATE TABLE spill AS SELECT zeroblob(131072);",
        )
        .unwrap();
        db.cache_flush().unwrap();
        std::process::exit(42);
    }
    let lab = Lab::new();
    let mut s = lab.observe();
    let writer = Command::new(std::env::current_exe().unwrap())
        .args(["--exact", "live::interrupted_transaction"])
        .env_clear()
        .env("QUALIFICATION_CRASH_WRITER", "1")
        .current_dir(&lab.root)
        .output()
        .unwrap();
    assert_eq!(writer.status.code(), Some(42), "{writer:?}");
    let journal = lab.root.join("state.sqlite3-journal");
    fs::rename(lab.root.join("crash.sqlite3"), &lab.db).unwrap();
    fs::rename(lab.root.join("crash.sqlite3-journal"), &journal).unwrap();
    let before = fs::read(&lab.db).unwrap();
    let log = fs::read(&journal).unwrap();
    assert!(log.len() > 512 && log[0] != 0);
    lab.refused(&mut s);
    assert_eq!(fs::read(&lab.db).unwrap(), before);
    assert_eq!(fs::read(&journal).unwrap(), log);
    // An independent writable connection can still perform crash recovery.
    let db = Connection::open(&lab.db).unwrap();
    let count: i64 = db
        .query_row(
            "SELECT count(*) FROM workspaces WHERE name='alpha'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(count, 1);
    drop(db);
    assert!(!journal.exists());
    assert_eq!(
        invoke(&mut s, "lab_status")["registered_workspace_count"],
        3
    );
}
