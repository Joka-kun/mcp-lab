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
fn cached_workspace_list_renews_its_query_budget_after_idle() {
    let lab = Lab::new();
    // Enough saved rows for workspace_list to invoke SQLite’s progress handler.
    let db = Connection::open(&lab.db).unwrap();
    db.execute_batch(
        "WITH RECURSIVE items(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM items WHERE n<128)
         INSERT INTO workspaces(id,name,name_key,root_path,created_at)
         SELECT printf('10000000-0000-4000-8000-%012d', n), printf('item-%03d', n),
                printf('item-%03d', n), printf('/synthetic/item-%03d', n),
                '2026-01-01T00:00:00+00:00' FROM items;",
    )
    .unwrap();
    drop(db);
    let before = fs::read(&lab.db).unwrap();
    let mut session = lab.observe();
    let first = session.call("workspace_list", json!({}));
    let result = &first["result"];
    assert_eq!(result["isError"], false);
    assert_eq!(
        result["structuredContent"]["result"]
            .as_array()
            .unwrap()
            .len(),
        131
    );
    // The limit is for a transaction, not the age of the server or connection.
    thread::sleep(Duration::from_millis(2100));
    assert_eq!(session.call("workspace_list", json!({}))["result"], *result);
    assert_eq!(fs::read(&lab.db).unwrap(), before);
}

#[test]
fn live_status_profile_is_server_selected_even_when_registry_is_unavailable() {
    let lab = Lab::new();
    let mut full = Session::command();
    full.env("HOME", lab._home.path())
        .env("MCP_LAB_STATE_DIR", &lab.root)
        .env("MCP_LAB_BROKER_SOCKET", &lab.socket)
        .args(["server", "run", "--live-full-read-only"]);
    let mut full = Session::connect(full, &[], true);
    let mut read = lab.observe();
    let mut scoped = lab.scoped();
    let before = fs::read(&lab.db).unwrap();
    for (session, profile) in [
        (&mut full, "full"),
        (&mut read, "read_only"),
        (&mut scoped, "read_only"),
    ] {
        assert_eq!(invoke(session, "lab_status")["access_profile"], profile);
        for requested in ["full", "read_only", "project_management"] {
            let reply = session.call("lab_status", json!({"access_profile": requested}));
            assert_eq!(reply["error"]["code"], -32602, "{reply}");
        }
        assert_eq!(invoke(session, "lab_status")["access_profile"], profile);
    }
    assert_eq!(fs::read(&lab.db).unwrap(), before);
    let lock = fs::File::open(&lab.lock).unwrap();
    lock.try_lock().unwrap();
    for (session, profile) in [
        (&mut full, "full"),
        (&mut read, "read_only"),
        (&mut scoped, "read_only"),
    ] {
        let status = invoke(session, "lab_status");
        assert_eq!(status["state_status"], "unavailable");
        assert_eq!(status["access_profile"], profile);
    }
    drop(lock);
    assert_eq!(fs::read(&lab.db).unwrap(), before);
}

#[test]
fn document_catalog_and_invocation_respect_mode_and_role() {
    let lab = Lab::new();
    private(&lab._home.path().join("sources"));
    let docs = lab._home.path().join("collection");
    private(&docs);
    let config = json!({"fixture-only": &docs}).to_string();
    // Every mode advertises the full 89-tool catalog; permissions are
    // enforced at invocation, not by catalog filtering.
    let mut cases = vec![
        (lab.command(), true, false),
        (lab.scoped_command(), true, false),
    ];
    for (profile, flags) in matrix::PROFILES {
        let mut cmd = Session::command();
        cmd.env("MCP_LAB_SPIKE_DIR", &lab.root).args(flags);
        cases.push((cmd, true, profile == "full"));
    }
    for mode in ["--live-full-read-only", "--live-writable"] {
        let mut cmd = Session::command();
        cmd.env("MCP_LAB_STATE_DIR", &lab.root)
            .env("MCP_LAB_BROKER_SOCKET", &lab.socket)
            .args(["server", "run", mode]);
        cases.push((cmd, true, true));
    }
    for (mut cmd, listed, allowed) in cases {
        cmd.env("HOME", lab._home.path())
            .env("MCP_LAB_DOCUMENT_COLLECTIONS_JSON", &config)
            .env("MCP_LAB_DOCUMENT_COLLECTIONS_BASE", &docs);
        let mut session = Session::connect(cmd, &[], true);
        session.send("tools/list", json!({}));
        let catalog = session.receive();
        let tools = catalog["result"]["tools"].as_array().unwrap();
        for name in ["documents_collections", "documents_list", "documents_read"] {
            assert_eq!(
                tools.iter().any(|tool| tool["name"] == name),
                listed,
                "{name}"
            );
            if !allowed {
                // Refuse before validating a collection or path. No document is read.
                let reply = session.call(name, json!({}));
                if listed {
                    assert_eq!(
                        reply["result"],
                        json!({"isError":true,"content":[{"type":"text","text":format!("Error executing tool {name}")}]}),
                        "{reply}"
                    );
                } else {
                    assert_eq!(reply["error"]["code"], -32602, "{reply}");
                    assert!(reply.get("result").is_none(), "{reply}");
                }
            }
        }
        if allowed {
            assert_eq!(
                invoke(&mut session, "documents_collections"),
                json!({"collections":["fixture-only"]})
            );
        }
    }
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
    assert_eq!(
        names,
        [
            "codebase_index",
            "codebase_search",
            "codebase_status",
            "codebase_trace",
            "dev_claim",
            "dev_complete",
            "dev_context",
            "dev_git_status",
            "dev_handoff",
            "dev_heartbeat",
            "dev_publish_export",
            "dev_publish_local",
            "dev_publish_preview",
            "dev_queue",
            "dev_read_file",
            "dev_rebase",
            "dev_record_publication",
            "dev_results",
            "dev_resume",
            "dev_review",
            "dev_session_open",
            "dev_submit_patch",
            "dev_task_complete",
            "dev_task_create",
            "dev_task_dependency",
            "dev_task_search",
            "dev_task_update",
            "dev_tasks",
            "dev_test_profiles",
            "dev_workspace_context",
            "developer_components",
            "developer_skill_read",
            "developer_skills_list",
            "docker_inventory",
            "documents_collections",
            "documents_list",
            "documents_read",
            "host_add",
            "host_diagnostics",
            "host_remove",
            "host_sudo",
            "host_targets",
            "host_terminal",
            "infrastructure_confirm",
            "infrastructure_execute",
            "infrastructure_plan",
            "infrastructure_policy",
            "infrastructure_reconcile",
            "infrastructure_recovery",
            "infrastructure_targets",
            "lab_backup",
            "lab_status",
            "lab_update_apply",
            "lab_update_history",
            "lab_update_preview",
            "lab_update_rollback",
            "lab_update_status",
            "openspec_archive",
            "openspec_create_change",
            "openspec_instructions",
            "openspec_list",
            "openspec_read_artifact",
            "openspec_show",
            "openspec_validate",
            "openspec_write_artifact",
            "project_attach",
            "project_discover",
            "project_git_branches",
            "project_git_compare",
            "project_git_history",
            "project_git_inspect",
            "project_git_merge_apply",
            "project_git_merge_preview",
            "project_git_remotes",
            "project_git_validate",
            "project_import",
            "project_list",
            "project_move",
            "workspace_list",
            "workspace_metadata_status",
            "workspace_migration_rollback",
            "workspace_migration_status",
            "workspace_rename",
            "workspace_repair",
            "workspace_repair_preview",
            "workspace_store_migrate",
            "workspace_store_migration_preview",
            "workspace_unregister",
            "workspace_unregister_preview"
        ]
    );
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
        ("host_targets", json!({})),
        ("host_targets", json!({"target":"untrusted"})),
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
fn deployed_v10_inventory_is_read_only() {
    let lab = Lab::new();
    Connection::open(&lab.db)
        .unwrap()
        .execute_batch("DROP INDEX IF EXISTS workflow_events_verified_run; PRAGMA user_version=10;")
        .unwrap();
    let before = fs::read(&lab.db).unwrap();
    let mut session = lab.observe();
    assert!(invoke(&mut session, "workspace_list")["result"].is_array());
    assert_eq!(invoke(&mut session, "lab_status")["schema_version"], 10);
    assert_eq!(before, fs::read(&lab.db).unwrap());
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

const ID: &str = "00000000-0000-4000-8000-000000000000";
const EXTRA: [&str; 3] = [
    "workspace_metadata_status",
    "workspace_migration_status",
    "workspace_unregister_preview",
];

impl Lab {
    fn scoped_command(&self) -> Command {
        let mut cmd = Session::command();
        cmd.env("HOME", self._home.path())
            .env("MCP_LAB_STATE_DIR", &self.root)
            .env("MCP_LAB_BROKER_SOCKET", &self.socket)
            .env("MCP_LAB_PROJECTS_ROOT", self._home.path().join("sources"))
            .args(["server", "run", "--live-workspace-read-only"]);
        cmd
    }
    fn scoped(&self) -> Session {
        let sources = self._home.path().join("sources");
        private(&sources);
        let alpha = sources.join("alpha");
        fs::rename(self.root.join("alpha"), &alpha).unwrap();
        Connection::open(&self.db)
            .unwrap()
            .execute(
                "UPDATE workspaces SET root_path=?1 WHERE id=?2",
                [alpha.to_str().unwrap(), ID],
            )
            .unwrap();
        Session::connect(self.scoped_command(), &[], true)
    }
}

fn rejected(s: &mut Session, args: Value) {
    for name in EXTRA {
        let v = s.call(name, args.clone());
        assert!(
            v.get("error").is_some() || v["result"]["isError"] == true,
            "{name}: {v}"
        );
        assert!(!v.to_string().contains("/tmp/"));
    }
}

#[test]
fn scoped_inventory_and_receipts() {
    let lab = Lab::new();
    let mut s = lab.scoped();
    let before = fs::read(&lab.db).unwrap();
    s.send("tools/list", json!({}));
    let catalog = s.receive();
    let mut names: Vec<_> = catalog["result"]["tools"]
        .as_array()
        .unwrap()
        .iter()
        .map(|t| t["name"].as_str().unwrap())
        .collect();
    names.sort();
    assert_eq!(
        names,
        [
            "codebase_index",
            "codebase_search",
            "codebase_status",
            "codebase_trace",
            "dev_claim",
            "dev_complete",
            "dev_context",
            "dev_git_status",
            "dev_handoff",
            "dev_heartbeat",
            "dev_publish_export",
            "dev_publish_local",
            "dev_publish_preview",
            "dev_queue",
            "dev_read_file",
            "dev_rebase",
            "dev_record_publication",
            "dev_results",
            "dev_resume",
            "dev_review",
            "dev_session_open",
            "dev_submit_patch",
            "dev_task_complete",
            "dev_task_create",
            "dev_task_dependency",
            "dev_task_search",
            "dev_task_update",
            "dev_tasks",
            "dev_test_profiles",
            "dev_workspace_context",
            "developer_components",
            "developer_skill_read",
            "developer_skills_list",
            "docker_inventory",
            "documents_collections",
            "documents_list",
            "documents_read",
            "host_add",
            "host_diagnostics",
            "host_remove",
            "host_sudo",
            "host_targets",
            "host_terminal",
            "infrastructure_confirm",
            "infrastructure_execute",
            "infrastructure_plan",
            "infrastructure_policy",
            "infrastructure_reconcile",
            "infrastructure_recovery",
            "infrastructure_targets",
            "lab_backup",
            "lab_status",
            "lab_update_apply",
            "lab_update_history",
            "lab_update_preview",
            "lab_update_rollback",
            "lab_update_status",
            "openspec_archive",
            "openspec_create_change",
            "openspec_instructions",
            "openspec_list",
            "openspec_read_artifact",
            "openspec_show",
            "openspec_validate",
            "openspec_write_artifact",
            "project_attach",
            "project_discover",
            "project_git_branches",
            "project_git_compare",
            "project_git_history",
            "project_git_inspect",
            "project_git_merge_apply",
            "project_git_merge_preview",
            "project_git_remotes",
            "project_git_validate",
            "project_import",
            "project_list",
            "project_move",
            "workspace_list",
            "workspace_metadata_status",
            "workspace_migration_rollback",
            "workspace_migration_status",
            "workspace_rename",
            "workspace_repair",
            "workspace_repair_preview",
            "workspace_store_migrate",
            "workspace_store_migration_preview",
            "workspace_unregister",
            "workspace_unregister_preview"
        ]
    );
    let args = json!({"workspace_id":ID});
    let meta = s.call(EXTRA[0], args.clone());
    let m = &meta["result"]["structuredContent"];
    assert_eq!(m["beads"]["location"], "external", "{meta}");
    assert_eq!(m["openspec"]["location"], "workspace");
    assert!(!lab._home.path().join("sources/alpha/.beads").exists());
    assert_eq!(
        s.call(EXTRA[1], args.clone())["result"]["structuredContent"],
        json!({"status":"not migrated","workspace_id":ID})
    );
    let preview = s.call(EXTRA[2], args.clone());
    let p = &preview["result"]["structuredContent"];
    assert_eq!(p["project_references"], 1, "{preview}");
    assert_eq!(p["queued_workflows"], 1);
    assert_eq!(p["can_unregister"], false);
    assert_eq!(p["path_available"], true);
    let parent = lab.root.join("migrated");
    assert!(!parent.exists());
    private(&parent);
    let dir = parent.join(ID);
    private(&dir);
    let receipt = dir.join("receipt.json");
    let expected = json!({"workspace_id":ID,"schema":1,"status":"complete"});
    file(&receipt, expected.to_string());
    assert_eq!(
        s.call(EXTRA[1], args.clone())["result"]["structuredContent"],
        expected
    );
    for malformed in [
        r#"{"schema":1,"status":"complete"}"#.to_owned(),
        r#"{"schema":1,"workspace_id":null}"#.to_owned(),
        r#"{"schema":1,"workspace_id":42}"#.to_owned(),
        r#"{"schema":2,"schema":1,"status":"complete"}"#.to_owned(),
        format!(r#"{{"schema":1,"workspace_id":"other","workspace_id":"{ID}"}}"#),
        r#"{"schema":1,"details":{"state":"pending","state":"complete"}}"#.to_owned(),
    ] {
        file(&receipt, &malformed);
        assert_eq!(
            s.call(EXTRA[1], args.clone())["result"]["isError"],
            true,
            "{malformed}"
        );
        assert_eq!(fs::read_to_string(&receipt).unwrap(), malformed);
    }
    file(
        &receipt,
        json!({"schema":1,"workspace_id":"other"}).to_string(),
    );
    assert_eq!(s.call(EXTRA[1], args.clone())["result"]["isError"], true);
    fs::remove_file(&receipt).unwrap();
    symlink(&lab.db, &receipt).unwrap();
    assert_eq!(s.call(EXTRA[1], args)["result"]["isError"], true);
    assert_eq!(fs::read(&lab.db).unwrap(), before);
}

#[test]
fn scoped_reads_refuse_untrusted_inputs() {
    let lab = Lab::new();
    assert!(
        !lab.scoped_command()
            .env_remove("MCP_LAB_PROJECTS_ROOT")
            .output()
            .unwrap()
            .status
            .success()
    );
    assert!(
        !lab.scoped_command()
            .env("MCP_LAB_PROJECTS_ROOT", &lab.root)
            .output()
            .unwrap()
            .status
            .success()
    );
    let mut s = lab.scoped();
    for args in [
        json!({}),
        json!({"workspace_id":"../alpha"}),
        json!({"workspace_id":1}),
        json!({"workspace_id":ID,"path":"/tmp"}),
        json!({"workspace_id":ID,"access_profile":"full"}),
        json!({"workspace_id":"00000001-0000-4000-8000-000000000001"}),
        json!({"workspace_id":"00000009-0000-4000-8000-000000000009"}),
    ] {
        rejected(&mut s, args);
    }
    let args = json!({"workspace_id":ID});
    let lock = fs::File::open(&lab.lock).unwrap();
    lock.try_lock().unwrap();
    rejected(&mut s, args.clone());
    drop(lock);
    let alpha = lab._home.path().join("sources/alpha");
    let saved = alpha.with_file_name("saved");
    fs::rename(&alpha, &saved).unwrap();
    rejected(&mut s, args.clone());
    symlink(saved, alpha).unwrap();
    rejected(&mut s, args);
}

#[test]
fn scoped_reads_refuse_replaced_source_root() {
    let lab = Lab::new();
    let mut s = lab.scoped();
    let args = json!({"workspace_id":ID});
    let before = fs::read(&lab.db).unwrap();
    assert_eq!(
        s.call(EXTRA[2], args.clone())["result"]["structuredContent"]["path_available"],
        true
    );
    let sources = lab._home.path().join("sources");
    let saved = lab._home.path().join("saved-sources");
    fs::rename(&sources, &saved).unwrap();
    rejected(&mut s, args.clone());
    private(&sources);
    private(&sources.join("alpha"));
    rejected(&mut s, args.clone());
    fs::remove_dir(sources.join("alpha")).unwrap();
    fs::remove_dir(&sources).unwrap();
    symlink(&saved, &sources).unwrap();
    rejected(&mut s, args.clone());
    fs::remove_file(&sources).unwrap();
    fs::rename(&saved, &sources).unwrap();
    fs::set_permissions(&sources, fs::Permissions::from_mode(0o777)).unwrap();
    rejected(&mut s, args.clone());
    fs::set_permissions(&sources, fs::Permissions::from_mode(0o700)).unwrap();
    assert_eq!(
        s.call(EXTRA[2], args)["result"]["structuredContent"]["path_available"],
        true
    );
    assert_eq!(fs::read(&lab.db).unwrap(), before);
}

#[test]
fn live_test_profiles_use_operator_policy_only() {
    let lab = Lab::new();
    let before = fs::read(&lab.db).unwrap();
    let policy = json!({
        "rust-test":{"worker_image":"private-image","check":["/usr/bin/private-check"]},
        "mixed-test":{"worker_image":"other-image","check":["/usr/bin/other-check"]}
    });
    let mut cmd = lab.command();
    cmd.env("MCP_LAB_TEST_PROFILES_JSON", policy.to_string())
        .env("MCP_LAB_DEFAULT_TEST_PROFILE", "rust-test")
        .env(
            "MCP_LAB_WORKSPACE_TEST_PROFILES_JSON",
            json!({(ID):"mixed-test"}).to_string(),
        );
    let mut s = Session::connect(cmd, &[], true);
    for (args, default) in [
        (json!({}), "rust-test"),
        (json!({"workspace_id":null}), "rust-test"),
        (json!({"workspace_id":ID}), "mixed-test"),
        (json!({"workspace_id":"unknown"}), "rust-test"),
    ] {
        let reply = s.call("dev_test_profiles", args);
        assert_eq!(
            reply["result"]["structuredContent"],
            json!({"default_profile_id":default,"profiles":[
                {"id":"mixed-test","default":default=="mixed-test"},
                {"id":"rust-test","default":default=="rust-test"}
            ]}),
            "{reply}"
        );
        assert!(!reply.to_string().contains("private-image"));
        assert!(!reply.to_string().contains("private-check"));
    }
    for args in [
        json!({"workspace_id":1}),
        json!({"MCP_LAB_TEST_PROFILES_JSON":policy}),
        json!({"access_profile":"full"}),
    ] {
        let reply = s.call("dev_test_profiles", args);
        assert!(reply.get("error").is_some() || reply["result"]["isError"] == true);
    }
    assert_eq!(fs::read(&lab.db).unwrap(), before);
    fs::remove_file(&lab.db).unwrap();
    assert_eq!(
        invoke(&mut s, "dev_test_profiles")["default_profile_id"],
        "rust-test"
    );
    let mut missing = lab.observe();
    assert_eq!(
        missing.call("dev_test_profiles", json!({}))["result"]["isError"],
        true
    );
    let mut cmd = lab.command();
    cmd.env("MCP_LAB_TEST_PROFILES_JSON", "not-json");
    let mut invalid = Session::connect(cmd, &[], true);
    assert_eq!(
        invalid.call("dev_test_profiles", json!({}))["result"]["isError"],
        true
    );
}

#[test]
fn live_writable_renames_only_canonical_registry() {
    // The operational database must work outside the disposable fixture
    // prefix. CI and mini-PC both run from a writable checkout.
    let home = tempfile::tempdir_in(std::env::current_dir().unwrap()).unwrap();
    private(home.path());
    let root = home.path().join("registry");
    private(&root);
    let path = root.join("state.sqlite3");
    file(&path, []);
    let lock_path = home.path().join("registry.maintenance.lock");
    file(&lock_path, []);
    let db = Connection::open(&path).unwrap();
    db.execute_batch(include_str!("../../src/registry.sql"))
        .unwrap();
    db.execute(
        "INSERT INTO workspaces VALUES (?1,'Alpha','alpha','/workspace/alpha','2026-01-01')",
        [ID],
    )
    .unwrap();
    db.execute("INSERT INTO workspaces VALUES ('00000001-0000-4000-8000-000000000001','Beta','beta','/workspace/beta','2026-01-01')", []).unwrap();
    db.execute(
        "INSERT INTO projects(id,name,workspace_id) VALUES ('project','Alpha',?1)",
        [ID],
    )
    .unwrap();
    drop(db);
    let command = |mode: &str| {
        let mut cmd = Session::command();
        cmd.env("HOME", home.path())
            .env("MCP_LAB_STATE_DIR", &root)
            .env("MCP_LAB_BROKER_SOCKET", home.path().join("broker.sock"))
            .args(["server", "run", mode]);
        cmd
    };
    let mut full = Session::connect(command("--live-writable"), &[], true);
    full.send("tools/list", json!({}));
    let reply = full.receive();
    let mut names = reply["result"]["tools"]
        .as_array()
        .unwrap()
        .iter()
        .map(|t| t["name"].as_str().unwrap())
        .collect::<Vec<_>>();
    names.sort();
    assert_eq!(
        names,
        [
            "codebase_index",
            "codebase_search",
            "codebase_status",
            "codebase_trace",
            "dev_claim",
            "dev_complete",
            "dev_context",
            "dev_git_status",
            "dev_handoff",
            "dev_heartbeat",
            "dev_publish_export",
            "dev_publish_local",
            "dev_publish_preview",
            "dev_queue",
            "dev_read_file",
            "dev_rebase",
            "dev_record_publication",
            "dev_results",
            "dev_resume",
            "dev_review",
            "dev_session_open",
            "dev_submit_patch",
            "dev_task_complete",
            "dev_task_create",
            "dev_task_dependency",
            "dev_task_search",
            "dev_task_update",
            "dev_tasks",
            "dev_test_profiles",
            "dev_workspace_context",
            "developer_components",
            "developer_skill_read",
            "developer_skills_list",
            "docker_inventory",
            "documents_collections",
            "documents_list",
            "documents_read",
            "host_add",
            "host_diagnostics",
            "host_remove",
            "host_sudo",
            "host_targets",
            "host_terminal",
            "infrastructure_confirm",
            "infrastructure_execute",
            "infrastructure_plan",
            "infrastructure_policy",
            "infrastructure_reconcile",
            "infrastructure_recovery",
            "infrastructure_targets",
            "lab_backup",
            "lab_status",
            "lab_update_apply",
            "lab_update_history",
            "lab_update_preview",
            "lab_update_rollback",
            "lab_update_status",
            "openspec_archive",
            "openspec_create_change",
            "openspec_instructions",
            "openspec_list",
            "openspec_read_artifact",
            "openspec_show",
            "openspec_validate",
            "openspec_write_artifact",
            "project_attach",
            "project_discover",
            "project_git_branches",
            "project_git_compare",
            "project_git_history",
            "project_git_inspect",
            "project_git_merge_apply",
            "project_git_merge_preview",
            "project_git_remotes",
            "project_git_validate",
            "project_import",
            "project_list",
            "project_move",
            "workspace_list",
            "workspace_metadata_status",
            "workspace_migration_rollback",
            "workspace_migration_status",
            "workspace_rename",
            "workspace_repair",
            "workspace_repair_preview",
            "workspace_store_migrate",
            "workspace_store_migration_preview",
            "workspace_unregister",
            "workspace_unregister_preview"
        ]
    );
    assert!(full.call("dev_session_open", json!({}))["result"]["structuredContent"].is_object());
    assert_eq!(
        full.call("lab_backup", json!({"action":"create"}))["error"]["code"],
        -32602
    );
    let mut read = Session::connect(command("--live-full-read-only"), &[], true);
    let args = json!({"workspace_id":ID,"name":"Gamma","confirm_name":"Alpha"});
    let before = fs::read(&path).unwrap();
    let decoys = [
        root.join(matrix::WRITE),
        root.join("workspace-snapshot.sqlite3"),
    ];
    for decoy in &decoys {
        file(decoy, &before);
    }
    assert_eq!(
        read.call("workspace_rename", args.clone())["result"]["isError"],
        true
    );
    for (field, value) in [
        ("confirm_name", json!("stale")),
        ("name", json!("Beta")),
        ("workspace_id", json!("../alpha")),
        ("access_profile", json!("full")),
    ] {
        let mut invalid = args.clone();
        invalid[field] = value;
        let r = full.call("workspace_rename", invalid);
        assert!(
            r.get("error").is_some() || r["result"]["isError"] == true,
            "{r}"
        );
        assert_eq!(fs::read(&path).unwrap(), before);
    }
    let lock = fs::File::open(&lock_path).unwrap();
    lock.try_lock_shared().unwrap();
    assert_eq!(
        full.call("workspace_rename", args.clone())["result"]["isError"],
        true
    );
    drop(lock);
    let pending = home.path().join("registry.restore-pending");
    file(&pending, []);
    assert_eq!(
        full.call("workspace_rename", args.clone())["result"]["isError"],
        true
    );
    fs::remove_file(pending).unwrap();
    for suffix in ["journal", "wal", "shm"] {
        let sidecar = root.join(format!("state.sqlite3-{suffix}"));
        file(&sidecar, b"recovery required");
        assert_eq!(
            full.call("workspace_rename", args.clone())["result"]["isError"],
            true
        );
        assert_eq!(fs::read(&sidecar).unwrap(), b"recovery required");
        fs::remove_file(sidecar).unwrap();
    }
    assert_eq!(fs::read(&path).unwrap(), before);
    // The project label is updated before the workspace. A late SQL error
    // must roll both changes back, not leave a partially renamed project.
    let db = Connection::open(&path).unwrap();
    db.execute_batch(
        "CREATE TRIGGER reject_rename BEFORE UPDATE ON workspaces
         BEGIN SELECT RAISE(ABORT, 'injected failure'); END;",
    )
    .unwrap();
    drop(db);
    let rejected = fs::read(&path).unwrap();
    assert_eq!(
        full.call("workspace_rename", args.clone())["result"]["isError"],
        true
    );
    assert_eq!(fs::read(&path).unwrap(), rejected);
    let db = Connection::open(&path).unwrap();
    assert_eq!(
        db.query_row("SELECT name FROM projects WHERE id='project'", [], |r| {
            r.get::<_, String>(0)
        })
        .unwrap(),
        "Alpha"
    );
    db.execute_batch("DROP TRIGGER reject_rename; PRAGMA user_version=10;")
        .unwrap();
    drop(db);
    let incompatible = fs::read(&path).unwrap();
    assert_eq!(
        full.call("workspace_rename", args.clone())["result"]["isError"],
        true
    );
    assert_eq!(fs::read(&path).unwrap(), incompatible);
    Connection::open(&path)
        .unwrap()
        .pragma_update(None, "user_version", 12)
        .unwrap();
    fs::set_permissions(&path, fs::Permissions::from_mode(0o644)).unwrap();
    let unchanged = fs::read(&path).unwrap();
    assert_eq!(
        full.call("workspace_rename", args.clone())["result"]["isError"],
        true
    );
    assert_eq!(fs::read(&path).unwrap(), unchanged);
    fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
    let alias = home.path().join("db-alias");
    fs::hard_link(&path, &alias).unwrap();
    assert_eq!(
        full.call("workspace_rename", args.clone())["result"]["isError"],
        true
    );
    fs::remove_file(alias).unwrap();
    let original = root.join("original.sqlite3");
    fs::rename(&path, &original).unwrap();
    assert_eq!(
        full.call("workspace_rename", args.clone())["result"]["isError"],
        true
    );
    assert!(!path.exists(), "writer must not create a registry");
    symlink(&original, &path).unwrap();
    assert_eq!(
        full.call("workspace_rename", args.clone())["result"]["isError"],
        true
    );
    assert_eq!(fs::read(&original).unwrap(), unchanged);
    fs::remove_file(&path).unwrap();
    fs::rename(&original, &path).unwrap();
    assert_eq!(fs::read(&path).unwrap(), unchanged);
    let reply = full.call("workspace_rename", args.clone());
    assert_eq!(
        reply["result"]["structuredContent"]["name"], "Gamma",
        "{reply}"
    );
    let db = Connection::open(&path).unwrap();
    assert_eq!(
        db.query_row(
            "SELECT name,name_key FROM workspaces WHERE id=?1",
            [ID],
            |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))
        )
        .unwrap(),
        ("Gamma".into(), "gamma".into())
    );
    assert_eq!(
        db.query_row("SELECT name FROM projects WHERE id='project'", [], |r| {
            r.get::<_, String>(0)
        })
        .unwrap(),
        "Gamma"
    );
    assert_eq!(
        db.query_row("PRAGMA integrity_check", [], |r| r.get::<_, String>(0))
            .unwrap(),
        "ok"
    );
    drop(db);
    let after = fs::read(&path).unwrap();
    assert_eq!(
        full.call("workspace_rename", args)["result"]["structuredContent"]["name"],
        "Gamma"
    );
    assert_eq!(fs::read(&path).unwrap(), after);
    // Two independently initialized MCP processes cannot both rename the
    // same old label to different names. The loser must either observe busy
    // maintenance or fail the stale confirmation; no partial project change.
    let mut second = Session::connect(command("--live-writable"), &[], true);
    let barrier = std::sync::Barrier::new(2);
    let (a, b) = thread::scope(|scope| {
        let first = scope.spawn(|| {
            barrier.wait();
            full.call(
                "workspace_rename",
                json!({"workspace_id":ID,"name":"Delta","confirm_name":"Gamma"}),
            )
        });
        barrier.wait();
        let b = second.call(
            "workspace_rename",
            json!({"workspace_id":ID,"name":"Epsilon","confirm_name":"Gamma"}),
        );
        (first.join().unwrap(), b)
    });
    let ok = |reply: &Value| reply["result"]["structuredContent"]["name"].is_string();
    assert_ne!(ok(&a), ok(&b), "{a} / {b}");
    let expected = if ok(&a) { "Delta" } else { "Epsilon" };
    let db = Connection::open(&path).unwrap();
    let row: (String,String,String) = db.query_row(
        "SELECT w.name,w.name_key,p.name FROM workspaces w JOIN projects p ON p.workspace_id=w.id WHERE w.id=?1",
        [ID], |r| Ok((r.get(0)?,r.get(1)?,r.get(2)?))
    ).unwrap();
    assert_eq!(
        row,
        (expected.into(), expected.to_lowercase(), expected.into())
    );
    assert_eq!(
        db.query_row("PRAGMA integrity_check", [], |r| r.get::<_, String>(0))
            .unwrap(),
        "ok"
    );
    drop(db);
    let final_bytes = fs::read(&path).unwrap();
    for name in [
        "dev_task_create",
        "workspace_unregister",
        "project_import",
        "lab_backup",
        "host_add",
    ] {
        let rejected = full.call(name, json!({"unexpected":true}));
        assert!(
            rejected["error"]["code"] == -32602 || rejected["result"]["isError"] == true,
            "{name}: {rejected}"
        );
    }
    assert_eq!(fs::read(&path).unwrap(), final_bytes);
    assert!(
        invoke(&mut read, "workspace_list")["result"]
            .as_array()
            .unwrap()
            .iter()
            .any(|row| row["id"] == ID && row["name"] == expected)
    );
    for decoy in &decoys {
        assert_eq!(fs::read(decoy).unwrap(), before);
    }
    assert_eq!(fs::read_dir(&root).unwrap().count(), 3);
    assert!(
        !command("--live-writable")
            .env("MCP_LAB_SPIKE_DIR", &root)
            .output()
            .unwrap()
            .status
            .success()
    );
}

#[test]
fn scoped_openspec_artifact_reads_without_mutation() {
    let lab = Lab::new();
    let mut s = lab.scoped();
    let change = lab
        ._home
        .path()
        .join("sources/alpha/openspec/changes/seed-change");
    let proposal = change.join("proposal.md");
    file(&proposal, "# Proposal\n");
    let before = fs::read(&lab.db).unwrap();
    let args = json!({"workspace_id":ID,"change":"seed-change","artifact":"proposal"});
    let reply = s.call("openspec_read_artifact", args.clone());
    let result = &reply["result"]["structuredContent"];
    assert_eq!(result["content"], "# Proposal\n", "{reply}");
    assert_eq!(result["workspace_id"], ID);
    assert_eq!(result["size_bytes"], 11);
    assert_eq!(
        result["sha256"],
        "03862585012a9c8e770ee36871f6483b00d93503a33b6f66acfd564dc1a64910"
    );
    for (artifact, relative, capability) in [
        ("design", "design.md", None),
        ("tasks", "tasks.md", None),
        ("spec_delta", "specs/demo/spec.md", Some("demo")),
    ] {
        let path = change.join(relative);
        private(path.parent().unwrap());
        file(&path, "# Proposal\n");
        let reply = s.call(
            "openspec_read_artifact",
            json!({"workspace_id":ID,"change":"seed-change","artifact":artifact,"capability":capability}),
        );
        let value = &reply["result"]["structuredContent"];
        assert_eq!(value["content"], "# Proposal\n", "{reply}");
        assert_eq!(value["sha256"], result["sha256"], "{reply}");
        assert_eq!(
            value["path"],
            format!("openspec/changes/seed-change/{relative}")
        );
    }
    file(&proposal, "# Updated\n");
    let updated = s.call("openspec_read_artifact", args.clone());
    assert_eq!(
        updated["result"]["structuredContent"]["content"],
        "# Updated\n"
    );
    assert_ne!(
        updated["result"]["structuredContent"]["sha256"],
        result["sha256"]
    );
    for (field, invalid) in [
        ("change", json!("../seed-change")),
        ("artifact", json!("../../README.md")),
        (
            "workspace_id",
            json!("00000001-0000-4000-8000-000000000001"),
        ),
        ("path", json!("/tmp")),
        ("capability", json!("seed-cap")),
    ] {
        let mut bad = args.clone();
        bad[field] = invalid;
        let reply = s.call("openspec_read_artifact", bad);
        assert!(
            reply.get("error").is_some() || reply["result"]["isError"] == true,
            "{reply}"
        );
    }
    fs::remove_file(&proposal).unwrap();
    symlink(&lab.db, &proposal).unwrap();
    assert_eq!(
        s.call("openspec_read_artifact", args.clone())["result"]["isError"],
        true
    );
    assert_eq!(fs::read(&lab.db).unwrap(), before);
    // Private OpenSpec stores require the registered binding and no local copy.
    fs::remove_file(&proposal).unwrap();
    fs::hard_link(&lab.db, &proposal).unwrap();
    assert_eq!(
        s.call("openspec_read_artifact", args.clone())["result"]["isError"],
        true
    );
    fs::remove_file(&proposal).unwrap();
    for invalid in [
        vec![b'x'; 256 * 1024 + 1],
        vec![0xff],
        b"bad\0text".to_vec(),
    ] {
        file(&proposal, &invalid);
        assert_eq!(
            s.call("openspec_read_artifact", args.clone())["result"]["isError"],
            true
        );
        assert_eq!(fs::read(&proposal).unwrap(), invalid);
    }
    file(&proposal, "# Proposal\n");
    let marker = change.join(".openspec.yaml");
    fs::remove_file(&marker).unwrap();
    assert_eq!(
        s.call("openspec_read_artifact", args.clone())["result"]["isError"],
        true
    );
    assert!(!marker.exists());
    file(&marker, "seed: true\n");
    assert_eq!(fs::read(&lab.db).unwrap(), before);
    fs::remove_file(&proposal).unwrap();
    let local = lab._home.path().join("sources/alpha/openspec");
    let stores = lab.root.join("specs");
    private(&stores);
    let store = stores.join(ID);
    private(&store);
    private(&store.join(".git"));
    fs::rename(&local, store.join("openspec")).unwrap();
    let private_proposal = store.join("openspec/changes/seed-change/proposal.md");
    file(&private_proposal, "# Proposal\n");
    assert_eq!(
        s.call("openspec_read_artifact", args.clone())["result"]["isError"],
        true
    );
    Connection::open(&lab.db)
        .unwrap()
        .execute(
            "INSERT INTO workspace_bindings(workspace_id, private_specs) VALUES (?1, 1)",
            [ID],
        )
        .unwrap();
    let bound = fs::read(&lab.db).unwrap();
    let reply = s.call("openspec_read_artifact", args.clone());
    assert_eq!(
        reply["result"]["structuredContent"]["content"], "# Proposal\n",
        "{reply}"
    );
    private(&local);
    assert_eq!(
        s.call("openspec_read_artifact", args.clone())["result"]["isError"],
        true
    );
    fs::remove_dir(&local).unwrap();
    let lock = fs::File::open(&lab.lock).unwrap();
    lock.try_lock().unwrap();
    assert_eq!(
        s.call("openspec_read_artifact", args.clone())["result"]["isError"],
        true
    );
    drop(lock);
    assert_eq!(fs::read(&lab.db).unwrap(), bound);
    assert_eq!(
        fs::read_to_string(private_proposal).unwrap(),
        "# Proposal\n"
    );
    let mut basic = lab.observe();
    let reply = basic.call("openspec_read_artifact", args);
    assert!(reply.get("error").is_some() || reply["result"]["isError"] == true);
}

#[test]
fn fixture_host_targets_respects_role_without_contacting_hosts() {
    let home = tempfile::tempdir().unwrap();
    // Listing a static alias needs neither a socket nor an actual host.
    let config = json!({"fixture-only":home.path().join("unused.sock")}).to_string();
    for writable in [false, true] {
        for (profile, flags) in matrix::PROFILES {
            let mut cmd = Session::command();
            cmd.env("HOME", home.path())
                .env("MCP_LAB_SPIKE_DIR", home.path())
                .env("MCP_LAB_HOST_SOCKETS", &config);
            if writable {
                cmd.env("MCP_LAB_SPIKE_WRITABLE", "1");
            }
            let mut session = Session::connect(cmd, flags, true);
            let result = session.call("host_targets", json!({}))["result"].clone();
            if profile == "full" {
                assert_eq!(
                    result["structuredContent"],
                    json!({"targets":["fixture-only"]}),
                    "{result}"
                );
            } else {
                assert_eq!(result["isError"], true, "{result}");
                assert_eq!(
                    result["content"][0]["text"],
                    "Error executing tool host_targets"
                );
                assert!(result.get("structuredContent").is_none(), "{result}");
            }
        }
    }
}

#[test]
fn full_only_host_targets_is_advertised_but_denied_in_live_read_only() {
    let lab = Lab::new();
    let scoped = lab.scoped();
    let before = fs::read(&lab.db).unwrap();
    for mut session in [lab.observe(), scoped] {
        session.send("tools/list", json!({}));
        let reply = session.receive();
        // Full-catalog exposure: host_targets is advertised in every live mode.
        assert!(
            reply["result"]["tools"]
                .as_array()
                .unwrap()
                .iter()
                .any(|tool| tool["name"] == "host_targets"),
            "{reply}"
        );
        // The permission gate, not catalog filtering, denies the invocation.
        for args in [json!({}), json!({"target":null}), json!({"target":"alpha"})] {
            let reply = session.call("host_targets", args);
            assert_eq!(reply["result"]["isError"], true, "{reply}");
            assert_eq!(
                reply["result"]["content"][0]["text"],
                "Error executing tool host_targets"
            );
        }
    }
    assert_eq!(fs::read(&lab.db).unwrap(), before);
}

#[test]
fn live_full_host_targets_uses_gateway_and_preserves_role_boundary() {
    let lab = Lab::new();
    let before = fs::read(&lab.db).unwrap();
    let gateway = lab._home.path().join("gateway.sock");
    let listener = UnixListener::bind(&gateway).unwrap();
    listener.set_nonblocking(true).unwrap();
    let static_socket = lab._home.path().join("static.sock");
    let config = json!({"static": static_socket});
    let mut ro = lab.command();
    ro.env("MCP_LAB_HOST_GATEWAY", &gateway)
        .env("MCP_LAB_HOST_SOCKETS", config.to_string());
    let mut s = Session::connect(ro, &[], true);
    for args in [json!({}), json!({"target":"remote"})] {
        let reply = s.call("host_targets", args);
        assert!(reply.get("error").is_some() || reply["result"]["isError"] == true);
    }
    assert_eq!(
        listener.accept().unwrap_err().kind(),
        std::io::ErrorKind::WouldBlock
    );
    drop(s);

    let mut cmd = Session::command();
    cmd.env("HOME", lab._home.path())
        .env("MCP_LAB_STATE_DIR", &lab.root)
        .env("MCP_LAB_BROKER_SOCKET", &lab.socket)
        .env("MCP_LAB_HOST_GATEWAY", &gateway)
        .env("MCP_LAB_HOST_SOCKETS", config.to_string())
        .args(["server", "run", "--live-full-read-only"]);
    let mut s = Session::connect(cmd, &[], true);
    s.send("tools/list", json!({}));
    let catalog = s.receive();
    let mut names: Vec<_> = catalog["result"]["tools"]
        .as_array()
        .unwrap()
        .iter()
        .map(|t| t["name"].as_str().unwrap())
        .collect();
    names.sort();
    assert_eq!(
        names,
        [
            "codebase_index",
            "codebase_search",
            "codebase_status",
            "codebase_trace",
            "dev_claim",
            "dev_complete",
            "dev_context",
            "dev_git_status",
            "dev_handoff",
            "dev_heartbeat",
            "dev_publish_export",
            "dev_publish_local",
            "dev_publish_preview",
            "dev_queue",
            "dev_read_file",
            "dev_rebase",
            "dev_record_publication",
            "dev_results",
            "dev_resume",
            "dev_review",
            "dev_session_open",
            "dev_submit_patch",
            "dev_task_complete",
            "dev_task_create",
            "dev_task_dependency",
            "dev_task_search",
            "dev_task_update",
            "dev_tasks",
            "dev_test_profiles",
            "dev_workspace_context",
            "developer_components",
            "developer_skill_read",
            "developer_skills_list",
            "docker_inventory",
            "documents_collections",
            "documents_list",
            "documents_read",
            "host_add",
            "host_diagnostics",
            "host_remove",
            "host_sudo",
            "host_targets",
            "host_terminal",
            "infrastructure_confirm",
            "infrastructure_execute",
            "infrastructure_plan",
            "infrastructure_policy",
            "infrastructure_reconcile",
            "infrastructure_recovery",
            "infrastructure_targets",
            "lab_backup",
            "lab_status",
            "lab_update_apply",
            "lab_update_history",
            "lab_update_preview",
            "lab_update_rollback",
            "lab_update_status",
            "openspec_archive",
            "openspec_create_change",
            "openspec_instructions",
            "openspec_list",
            "openspec_read_artifact",
            "openspec_show",
            "openspec_validate",
            "openspec_write_artifact",
            "project_attach",
            "project_discover",
            "project_git_branches",
            "project_git_compare",
            "project_git_history",
            "project_git_inspect",
            "project_git_merge_apply",
            "project_git_merge_preview",
            "project_git_remotes",
            "project_git_validate",
            "project_import",
            "project_list",
            "project_move",
            "workspace_list",
            "workspace_metadata_status",
            "workspace_migration_rollback",
            "workspace_migration_status",
            "workspace_rename",
            "workspace_repair",
            "workspace_repair_preview",
            "workspace_store_migrate",
            "workspace_store_migration_preview",
            "workspace_unregister",
            "workspace_unregister_preview"
        ]
    );
    assert_eq!(invoke(&mut s, "lab_status")["access_profile"], "full");
    for (name, key) in [("dev_tasks", "workspace_id"), ("host_add", "target")] {
        let reply = s.call(name, json!({}));
        assert_eq!(reply["error"]["code"], -32602, "{reply}");
        assert_eq!(
            reply["error"]["message"],
            format!("{key}: Field required"),
            "{reply}"
        );
    }
    for name in ["dev_task_create", "workspace_rename"] {
        let reply = s.call(name, json!({}));
        assert_eq!(reply["result"]["isError"], true, "{reply}");
        assert_eq!(
            reply["result"]["content"][0]["text"],
            format!("Error executing tool {name}")
        );
    }
    let reply = s.call("lab_backup", json!({}));
    assert_eq!(reply["result"]["isError"], true, "{reply}");
    assert_eq!(
        reply["result"]["content"][0]["text"],
        "Error executing tool lab_backup"
    );
    for args in [
        json!({"target":42}),
        json!({"target":"../remote"}),
        json!({"gateway":"/tmp/forbidden.sock"}),
        json!({"target":"remote","action":"add"}),
    ] {
        let reply = s.call("host_targets", args);
        assert!(
            reply.get("error").is_some() || reply["result"]["isError"] == true,
            "{reply}"
        );
    }
    assert_eq!(
        listener.accept().unwrap_err().kind(),
        std::io::ErrorKind::WouldBlock
    );
    let worker = thread::spawn(move || {
        for (request, response) in [
            (
                json!({"action":"devices"}),
                json!({"ok":true,"targets":["remote","static"]}),
            ),
            (
                json!({"action":"devices"}),
                json!({"ok":true,"targets":["remote","static"]}),
            ),
            (
                json!({"action":"remote","target":"remote","request":{"action":"list"}}),
                json!({"ok":true,"host":"test-host","user":"test-user"}),
            ),
        ] {
            let start = Instant::now();
            let mut client = loop {
                match listener.accept() {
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
            let mut line = String::new();
            BufReader::new((&client).take(1024))
                .read_line(&mut line)
                .unwrap();
            assert_eq!(serde_json::from_str::<Value>(&line).unwrap(), request);
            writeln!(client, "{response}").unwrap();
        }
    });
    for args in [json!({}), json!({"target":null})] {
        let reply = s.call("host_targets", args);
        assert_eq!(
            reply["result"]["structuredContent"],
            json!({"targets":["remote","static"]}),
            "{reply}"
        );
    }
    let reply = s.call("host_targets", json!({"target":"remote"}));
    assert_eq!(
        reply["result"]["structuredContent"],
        json!({"ok":true,"host":"test-host","user":"test-user"}),
        "{reply}"
    );
    worker.join().unwrap();
    assert_eq!(fs::read(&lab.db).unwrap(), before);
    assert!(!lab.socket.exists());
}

#[test]
fn live_full_host_targets_without_gateway_uses_static_socket() {
    let lab = Lab::new();
    let socket = lab._home.path().join("host.sock");
    let listener = UnixListener::bind(&socket).unwrap();
    listener.set_nonblocking(true).unwrap();
    let config =
        json!({"test-host":socket, "another":lab._home.path().join("unused.sock")}).to_string();
    let before = fs::read(&lab.db).unwrap();

    let mut cmd = Session::command();
    cmd.env("HOME", lab._home.path())
        .env("MCP_LAB_STATE_DIR", &lab.root)
        .env("MCP_LAB_BROKER_SOCKET", &lab.socket)
        .env("MCP_LAB_HOST_SOCKETS", &config)
        .args(["server", "run", "--live-full-read-only"]);
    let mut full = Session::connect(cmd, &[], true);
    let expected = json!({"targets":["another","test-host"]});
    assert_eq!(invoke(&mut full, "host_targets"), expected);
    assert_eq!(
        full.call("host_targets", json!({"target":null}))["result"]["structuredContent"],
        expected
    );
    let worker = thread::spawn(move || {
        let start = Instant::now();
        let mut client = loop {
            match listener.accept() {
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
        let mut line = String::new();
        BufReader::new(&client).read_line(&mut line).unwrap();
        assert_eq!(
            serde_json::from_str::<Value>(&line).unwrap(),
            json!({"action":"list"})
        );
        writeln!(
            client,
            "{}",
            json!({"ok":true,"host":"isolated","user":"test","home":"/home/test","os":"Linux"})
        )
        .unwrap();
    });
    let reply = full.call("host_targets", json!({"target":"test-host"}));
    worker.join().unwrap();
    assert_eq!(
        reply["result"]["structuredContent"],
        json!({"ok":true,"host":"isolated","user":"test","home":"/home/test","os":"Linux"})
    );
    assert_eq!(fs::read(&lab.db).unwrap(), before);
}

#[test]
fn live_infrastructure_targets_reads_registry_without_credentials() {
    let lab = Lab::new();
    let db = Connection::open(&lab.db).unwrap();
    let schema = include_str!("../../src/registry.sql");
    let table = schema
        .split_once("CREATE TABLE infrastructure_targets (")
        .unwrap()
        .1;
    let definition = table.split_once(");").unwrap().0;
    db.execute_batch(&format!(
        "CREATE TABLE infrastructure_targets ({definition});"
    ))
    .unwrap();
    for (id, name, key, enabled) in [("t1", "Zulu", "zulu", 1), ("t2", "Alpha", "alpha", 0)] {
        db.execute(
            "INSERT INTO infrastructure_targets (id,name,name_key,provider,endpoint,credential_ref,enabled,capabilities_json,allowed_operations_json,created_at,updated_at) VALUES (?1,?2,?3,'docker','local','private-credential',?4,'[\"inspect\"]','[\"docker.inspect\"]','created','updated')",
            rusqlite::params![id,name,key,enabled],
        ).unwrap();
    }
    drop(db);
    let before = fs::read(&lab.db).unwrap();
    let mut s = lab.observe();
    let expected = json!({"id":"t1","name":"Zulu","provider":"docker","endpoint":"local","host_key_sha256":null,"privilege_level":"unknown","enabled":true,"capabilities":["inspect"],"allowed_operations":["docker.inspect"],"rootful_accepted":false,"created_at":"created","updated_at":"updated"});
    for args in [
        json!({}),
        json!({"include_disabled":null}),
        json!({"include_disabled":false}),
    ] {
        let reply = s.call("infrastructure_targets", args);
        assert_eq!(
            reply["result"]["structuredContent"]["result"],
            json!([expected.clone()]),
            "{reply}"
        );
        assert!(!reply.to_string().contains("private-credential"));
        assert!(!reply.to_string().contains("credential_ref"));
    }
    let reply = s.call("infrastructure_targets", json!({"include_disabled":true}));
    let mut disabled = expected.clone();
    disabled["id"] = json!("t2");
    disabled["name"] = json!("Alpha");
    disabled["enabled"] = json!(false);
    assert_eq!(
        reply["result"]["structuredContent"]["result"],
        json!([disabled, expected]),
        "{reply}"
    );
    for args in [
        json!({"include_disabled":1}),
        json!({"path":"/tmp"}),
        json!({"access_profile":"full"}),
    ] {
        let reply = s.call("infrastructure_targets", args);
        assert!(
            reply.get("error").is_some() || reply["result"]["isError"] == true,
            "{reply}"
        );
    }
    let lock = fs::File::open(&lab.lock).unwrap();
    lock.try_lock().unwrap();
    assert_eq!(
        s.call("infrastructure_targets", json!({}))["result"]["isError"],
        true
    );
    drop(lock);
    assert_eq!(fs::read(&lab.db).unwrap(), before);
    assert!(!lab.socket.exists());
    let db = Connection::open(&lab.db).unwrap();
    db.execute(
        "UPDATE infrastructure_targets SET capabilities_json='invalid' WHERE id='t1'",
        [],
    )
    .unwrap();
    drop(db);
    let corrupt = fs::read(&lab.db).unwrap();
    assert_eq!(
        s.call("infrastructure_targets", json!({}))["result"]["isError"],
        true
    );
    assert_eq!(fs::read(&lab.db).unwrap(), corrupt);
}

#[test]
fn live_infrastructure_inventory_limit_applies_after_filtering() {
    let lab = Lab::new();
    fs::remove_file(&lab.db).unwrap();
    file(&lab.db, []);
    let db = Connection::open(&lab.db).unwrap();
    db.execute_batch(include_str!("../../src/registry.sql"))
        .unwrap();
    db.pragma_update(None, "user_version", 12).unwrap();
    db.execute_batch(
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<1001)
         INSERT INTO infrastructure_targets
           (id,name,name_key,provider,endpoint,enabled,created_at,updated_at)
         SELECT printf('%04d',i),printf('%04d',i),printf('%04d',i),
                'linux','local',i=1001,'c','u' FROM n;",
    )
    .unwrap();
    db.execute(
        "UPDATE infrastructure_targets SET host_key_sha256=?1,
         privilege_level='host-admin-equivalent',rootful_accepted=1,
         credential_ref='never-export-this' WHERE id='1001'",
        ["a".repeat(64)],
    )
    .unwrap();
    drop(db);
    let before = fs::read(&lab.db).unwrap();
    let mut session = lab.observe();
    let enabled = invoke(&mut session, "infrastructure_targets");
    let rows = enabled["result"].as_array().unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0]["id"], "1001");
    assert_eq!(rows[0]["host_key_sha256"], "a".repeat(64));
    assert_eq!(rows[0]["rootful_accepted"], true);
    assert!(rows[0].get("credential_ref").is_none());
    let rejected = session.call("infrastructure_targets", json!({"include_disabled":true}));
    assert_eq!(
        rejected["result"]["isError"], true,
        "oversized inventory was returned"
    );
    assert!(rejected["result"].get("structuredContent").is_none());
    assert_eq!(fs::read(&lab.db).unwrap(), before);
    let db = Connection::open(&lab.db).unwrap();
    db.execute("DELETE FROM infrastructure_targets WHERE id='0001'", [])
        .unwrap();
    drop(db);
    let before = fs::read(&lab.db).unwrap();
    let all = session.call("infrastructure_targets", json!({"include_disabled":true}));
    assert_eq!(
        all["result"]["isError"], false,
        "bounded inventory was refused"
    );
    let rows = all["result"]["structuredContent"]["result"]
        .as_array()
        .unwrap();
    assert_eq!(rows.len(), 1000);
    assert_eq!(rows[0]["id"], "0002");
    assert_eq!(rows[999]["id"], "1001");
    assert!(!all.to_string().contains("never-export-this"));
    assert_eq!(fs::read(&lab.db).unwrap(), before);
}

#[test]
fn live_read_only_infrastructure_and_documents() {
    let lab = Lab::new();
    // The seeded registry lacks infrastructure_targets; add the live schema
    // table and rows the observer must read without mutating.
    let db = Connection::open(&lab.db).unwrap();
    db.execute_batch(
        "CREATE TABLE infrastructure_targets (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
            provider TEXT NOT NULL, endpoint TEXT NOT NULL, host_key_sha256 TEXT,
            credential_ref TEXT, privilege_level TEXT NOT NULL DEFAULT 'unknown',
            enabled INTEGER NOT NULL DEFAULT 1, capabilities_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            allowed_operations_json TEXT NOT NULL DEFAULT '[]',
            rootful_accepted INTEGER NOT NULL DEFAULT 0
        );",
    )
    .unwrap();
    for (id, name, key, provider, enabled, ops) in [
        (
            "t-docker",
            "Docker",
            "docker",
            "docker",
            1,
            r#"["docker.inventory"]"#,
        ),
        (
            "t-linux",
            "Linux",
            "linux",
            "linux",
            1,
            r#"["linux.service.status"]"#,
        ),
        ("t-off", "Off", "off", "docker", 0, "[]"),
    ] {
        db.execute(
            "INSERT INTO infrastructure_targets (id, name, name_key, provider, endpoint, privilege_level, enabled, created_at, updated_at, allowed_operations_json)
             VALUES (?1, ?2, ?3, ?4, 'unix:///var/run/docker.sock', 'rootless', ?5, '2024-01-01T00:00:00Z', '2024-01-01T00:00:00Z', ?6)",
            rusqlite::params![id, name, key, provider, enabled, ops],
        )
        .unwrap();
    }
    drop(db);
    // Documents come from operator environment, never from the registry.
    let docs = lab._home.path().join("docs");
    private(&docs);
    file(&docs.join("guide.md"), "# Guide\n");
    let before = fs::read(&lab.db).unwrap();
    // documents_* are Full-only in the shared access matrix, so exercise the
    // live observer under an explicitly writable live connection.
    let mut cmd = Session::command();
    cmd.env("HOME", lab._home.path())
        .env("MCP_LAB_STATE_DIR", &lab.root)
        .env("MCP_LAB_BROKER_SOCKET", &lab.socket)
        .args(["server", "run", "--live-writable"]);
    cmd.env(
        "MCP_LAB_DOCUMENT_COLLECTIONS_JSON",
        json!({"docs": docs.to_str().unwrap()}).to_string(),
    )
    .env("MCP_LAB_DOCUMENT_COLLECTIONS_BASE", docs.to_str().unwrap());
    let mut s = Session::connect(cmd, &[], true);
    // infrastructure_targets: enabled-only by default, ordered by name_key.
    let targets = invoke(&mut s, "infrastructure_targets");
    let ids: Vec<_> = targets["result"]
        .as_array()
        .unwrap()
        .iter()
        .map(|t| t["id"].as_str().unwrap())
        .collect();
    assert_eq!(ids, ["t-docker", "t-linux"], "{targets}");
    let all = s.call("infrastructure_targets", json!({"include_disabled": true}));
    assert_eq!(
        all["result"]["structuredContent"]["result"]
            .as_array()
            .unwrap()
            .len(),
        3,
        "{all}"
    );
    // infrastructure_policy against the live registry's targets.
    let allowed = s.call(
        "infrastructure_policy",
        json!({"target_id": "t-docker", "operation_id": "docker.inventory"}),
    );
    assert_eq!(
        allowed["result"]["structuredContent"],
        json!({
            "target_id": "t-docker",
            "operation_id": "docker.inventory",
            "provider": "docker",
            "risk": "read-only",
            "allowed": true,
            "requires_confirmation": false,
            "reasons": []
        }),
        "{allowed}"
    );
    let unknown_target = s.call(
        "infrastructure_policy",
        json!({"target_id": "t-unknown", "operation_id": "docker.inventory"}),
    );
    assert_eq!(
        unknown_target["result"]["structuredContent"]["reasons"],
        json!(["target_not_registered"]),
        "{unknown_target}"
    );
    let unknown_op = s.call(
        "infrastructure_policy",
        json!({"target_id": "t-docker", "operation_id": "docker.unknown"}),
    );
    assert_eq!(
        unknown_op["result"]["structuredContent"]["reasons"],
        json!(["operation_not_registered"]),
        "{unknown_op}"
    );
    let mismatch = s.call(
        "infrastructure_policy",
        json!({"target_id": "t-docker", "operation_id": "linux.service.status"}),
    );
    assert_eq!(
        mismatch["result"]["structuredContent"]["reasons"],
        json!(["provider_mismatch"]),
        "{mismatch}"
    );
    // documents_collections / documents_list / documents_read.
    let collections = invoke(&mut s, "documents_collections");
    assert_eq!(
        collections,
        json!({"collections": ["docs"]}),
        "{collections}"
    );
    let listing = s.call("documents_list", json!({"collection_id": "docs"}));
    assert_eq!(
        listing["result"]["structuredContent"],
        json!({
            "collection_id": "docs",
            "path": "",
            "entries": [{"name": "guide.md", "kind": "file", "size_bytes": 8, "readable": true}],
            "truncated": false
        }),
        "{listing}"
    );
    let read = s.call(
        "documents_read",
        json!({"collection_id": "docs", "path": "guide.md"}),
    );
    let content = &read["result"]["structuredContent"];
    assert_eq!(content["content"].as_str().unwrap(), "# Guide\n", "{read}");
    assert_eq!(content["size_bytes"], 8);
    assert_eq!(content["sha256"].as_str().unwrap().len(), 64);
    // host_diagnostics is host-local and needs no registry.
    let diagnostics = invoke(&mut s, "host_diagnostics");
    assert!(diagnostics["execution_scope"].is_string(), "{diagnostics}");
    // Undeclared or missing arguments fail closed before any read.
    for (name, args) in [
        ("infrastructure_targets", json!({"x": 1})),
        ("infrastructure_policy", json!({"target_id": "t-docker"})),
        ("documents_read", json!({"collection_id": "docs"})),
        ("host_diagnostics", json!({"x": 1})),
    ] {
        let v = s.call(name, args);
        assert!(
            v.get("error").is_some() || v["result"]["isError"] == true,
            "{name}: {v}"
        );
    }
    assert_eq!(fs::read(&lab.db).unwrap(), before);
}

#[test]
fn live_dev_tools_serve_from_registry_and_fail_closed() {
    let lab = Lab::new();
    // Add a verified, reviewed run so mutation tools have qualified evidence.
    let run_id = "c".repeat(32);
    let attempt_id = "d".repeat(32);
    let receipt = json!({
        "id": run_id, "status": "verified", "beads_task": "mcp-1",
        "workspace_id": "00000000-0000-4000-8000-000000000000",
        "beads_principal": "owner",
        "attempts": [{"id": attempt_id, "revision": 1, "patch": "p",
                      "status": "verified", "check_exit_code": 0,
                      "verified_tree": "tree1"}],
        "review": {"decision": "approved", "verified_tree": "tree1"},
    });
    Connection::open(&lab.db)
        .unwrap()
        .execute(
            "INSERT INTO workflow_runs VALUES (?1, 'verified', ?2, ?3)",
            rusqlite::params![run_id.as_str(), attempt_id.as_str(), receipt.to_string()],
        )
        .unwrap();
    let before = fs::read(&lab.db).unwrap();

    // Read-only LIVE serves the read tools from the registry.
    let mut ro = lab.observe();
    let ctx = ro.call("dev_context", json!({"target": run_id}));
    assert!(ctx["result"]["structuredContent"].is_object(), "{ctx}");
    assert_eq!(
        ctx["result"]["structuredContent"]["status"],
        json!("verified")
    );
    let queue = ro.call("dev_queue", json!({}));
    assert!(queue["result"]["structuredContent"].is_object(), "{queue}");
    let ws = ro.call(
        "dev_workspace_context",
        json!({"workspace_id": "00000000-0000-4000-8000-000000000000"}),
    );
    assert_eq!(ws["result"]["structuredContent"]["registered"], json!(true));
    let res = ro.call("dev_results", json!({"run_id": run_id}));
    assert!(res["result"]["structuredContent"].is_object(), "{res}");
    // Unknown run fails closed.
    let unknown = ro.call("dev_context", json!({"target": "f".repeat(32)}));
    assert_eq!(unknown["result"]["isError"], true, "{unknown}");

    // Write tools ARE advertised in read-only LIVE; the permission gate
    // denies their invocation.
    ro.send("tools/list", json!({}));
    let ro_names: Vec<String> = ro.receive()["result"]["tools"]
        .as_array()
        .unwrap()
        .iter()
        .map(|t| t["name"].as_str().unwrap().to_owned())
        .collect();
    assert!(ro_names.iter().any(|n| n == "dev_review"));
    let denied = ro.call("dev_review", json!({}));
    assert_eq!(denied["result"]["isError"], true, "{denied}");
    // Read-only LIVE never mutates the registry.
    assert_eq!(fs::read(&lab.db).unwrap(), before);

    // Writable LIVE can preview evidence without simulating a publication.
    let mut cmd = Session::command();
    cmd.env("HOME", lab._home.path())
        .env("MCP_LAB_STATE_DIR", &lab.root)
        .env("MCP_LAB_BROKER_SOCKET", &lab.socket)
        .args(["server", "run", "--live-writable"]);
    let mut w = Session::connect(cmd, &[], true);
    let preview = w.call("dev_publish_preview", json!({"run_id": run_id}));
    assert_eq!(
        preview["result"]["structuredContent"]["preview"],
        json!(true),
        "{preview}"
    );
    // A validated receipt cannot substitute for an actual write: the live
    // dispatch either rejects missing required args (-32602) or fails closed
    // because no session/heartbeat state exists for the run.
    // dev_handoff lacks the required "action" argument: uniform -32602 gate.
    let reply = w.call(
        "dev_handoff",
        json!({"run_id":run_id,"attempt_id":attempt_id,"confirmed":true}),
    );
    assert_eq!(reply["error"]["code"], -32602, "dev_handoff: {reply}");
    assert_eq!(
        reply["error"]["message"], "action: Field required",
        "dev_handoff: {reply}"
    );
    // dev_heartbeat and dev_publish_local fail closed without session/host state.
    for name in ["dev_heartbeat", "dev_publish_local"] {
        let reply = w.call(
            name,
            json!({"run_id":run_id,"attempt_id":attempt_id,"confirmed":true}),
        );
        assert_eq!(reply["result"]["isError"], true, "{name}: {reply}");
    }
    // dev_review and dev_publish_export succeed against the live registry.
    let reply = w.call(
        "dev_review",
        json!({"run_id":run_id,"attempt_id":attempt_id,"confirmed":true}),
    );
    assert_eq!(
        reply["result"]["structuredContent"],
        json!({"run_id":run_id,"decision":"approved","verified_tree":"tree1"}),
        "dev_review: {reply}"
    );
    let reply = w.call(
        "dev_publish_export",
        json!({"run_id":run_id,"attempt_id":attempt_id,"confirmed":true}),
    );
    assert_eq!(
        reply["result"]["structuredContent"],
        json!({"run_id":run_id,"published":"export"}),
        "dev_publish_export: {reply}"
    );
    // Writable LIVE applies the successful dev_review/dev_publish_export
    // mutations to the live registry.
    assert_ne!(fs::read(&lab.db).unwrap(), before);
}
#[test]
fn live_source_and_update_tools_are_served() {
    let lab = Lab::new();
    let mut s = lab.scoped();
    let discover = s.call("project_discover", json!({"query": "alpha"}));
    assert!(
        discover["result"]["structuredContent"].is_object(),
        "{discover}"
    );
    // Update tools are Full-access: refused on the read-only scoped connection.
    let update = s.call("lab_update_status", json!({}));
    assert!(
        update.get("error").is_some() || update["result"]["isError"] == true,
        "{update}"
    );
}

#[test]
fn live_skill_reads_use_the_pinned_package() {
    let lab = Lab::new();
    let mut cmd = lab.command();
    let package = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .ancestors()
        .nth(2)
        .unwrap();
    cmd.env("MCP_LAB_SKILLS_ROOT", package);
    let mut s = Session::connect(cmd, &[], true);
    let list = invoke(&mut s, "developer_skills_list");
    let skills = list["skills"].as_array().unwrap();
    assert!(!skills.is_empty());
    for skill in skills {
        let reply = s.call("developer_skill_read", json!({"skill_id":skill["id"]}));
        let body = &reply["result"]["structuredContent"];
        assert_eq!(body["executable"], false);
        assert_eq!(body["blob_sha"], skill["blob_sha"]);
    }
    assert_eq!(
        s.call("developer_skill_read", json!({"skill_id":"../unknown"}))["result"]["isError"],
        true
    );
}
