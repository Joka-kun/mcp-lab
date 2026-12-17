//! Known-answer project/workspace inventory at the real Rust MCP stdio entry.
use std::{
    fs::{self, DirBuilder},
    io::{BufRead, BufReader, Read, Write},
    os::unix::fs::{DirBuilderExt, PermissionsExt},
    path::PathBuf,
    process::{Child, ChildStdin, Command, Stdio},
    sync::mpsc::{self, Receiver},
    thread,
    time::Duration,
};

use rusqlite::{Connection, params};
use serde_json::{Value, json};

type Error = Box<dyn std::error::Error>;

struct FixtureRoot(PathBuf);

impl Drop for FixtureRoot {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

struct StdioServer {
    child: Child,
    input: ChildStdin,
    output: Receiver<Value>,
}

impl StdioServer {
    fn start(root: &FixtureRoot, profile: &[&str]) -> Result<Self, Error> {
        let mut child = Command::new(env!("CARGO_BIN_EXE_mcp-lab-core-spike"))
            .args(["server", "run"])
            .args(profile)
            .current_dir(&root.0)
            .env_clear()
            .env("MCP_LAB_SPIKE_DIR", &root.0)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()?;
        let input = child.stdin.take().expect("piped stdin");
        let stdout = child.stdout.take().expect("piped stdout");
        let (sender, output) = mpsc::sync_channel(4);
        thread::spawn(move || {
            // This exercise emits only a few small frames. Don't allow a
            // malformed response to consume unbounded test-runner memory.
            for line in BufReader::new(stdout.take(64 * 1024)).lines() {
                let Ok(frame) = line.and_then(|line| Ok(serde_json::from_str::<Value>(&line)?))
                else {
                    return;
                };
                if sender.send(frame).is_err() {
                    return;
                }
            }
        });
        Ok(Self {
            child,
            input,
            output,
        })
    }

    fn send(&mut self, frame: Value) -> Result<(), Error> {
        writeln!(self.input, "{frame}")?;
        self.input.flush()?;
        Ok(())
    }

    fn request(&mut self, id: u32, method: &str, params: Value) -> Result<Value, Error> {
        self.send(json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params}))?;
        let frame = self.output.recv_timeout(Duration::from_secs(10))?;
        assert_eq!(frame["id"], id, "{frame}");
        assert!(!frame.as_object().unwrap().contains_key("error"), "{frame}");
        Ok(frame["result"].clone())
    }
}

impl Drop for StdioServer {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn envelope(rows: Vec<Value>) -> Value {
    let content = rows
        .iter()
        .map(|row| json!({"type": "text", "text": serde_json::to_string_pretty(row).unwrap()}))
        .collect::<Vec<_>>();
    json!({"content": content, "structuredContent": {"result": rows}, "isError": false})
}

#[test]
fn read_only_inventory_preserves_saved_metadata_and_order_in_every_stdio_profile()
-> Result<(), Error> {
    let path = PathBuf::from("/tmp").join(format!("mcp-lab-inventory-{}", uuid::Uuid::new_v4()));
    DirBuilder::new().mode(0o700).create(&path)?;
    let root = FixtureRoot(path);
    let database = root.0.join("workspace-snapshot.sqlite3");
    let alpha = root.0.join("offline α");
    let zeta = root.0.join("Зета");
    // The local checkout deliberately doesn't exist: both tools list saved
    // metadata rather than probing files, running Git or contacting a remote.
    {
        let db = Connection::open(&database)?;
        db.execute_batch(
            "PRAGMA user_version=12;
             CREATE TABLE workspaces(id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL,
                                     root_path TEXT NOT NULL, created_at TEXT NOT NULL);
             CREATE TABLE projects(id TEXT PRIMARY KEY, name TEXT NOT NULL, workspace_id TEXT,
                                   repository TEXT, remote TEXT);
             INSERT INTO projects VALUES
               ('z-remote', 'ALPHA', NULL, 'example/remote', NULL),
               ('a-local', 'alpha', 'deadbeef-local', NULL, NULL),
               ('hybrid', 'Зета', 'feedface-zeta', 'example/hybrid', 'origin');",
        )?;
        db.execute(
            "INSERT INTO workspaces VALUES ('feedface-zeta', 'Зета', 'зета', ?1, '2026-01-02T00:00:00+00:00')",
            [zeta.to_str().unwrap()],
        )?;
        db.execute(
            "INSERT INTO workspaces VALUES ('deadbeef-local', 'alpha', 'alpha', ?1, ?2)",
            params![alpha.to_str().unwrap(), "2026-01-01T00:00:00+00:00"],
        )?;
    }
    fs::set_permissions(&database, fs::Permissions::from_mode(0o600))?;
    let original = fs::read(&database)?;
    let workspaces = envelope(vec![
        json!({"id":"deadbeef-local", "label":"alpha [deadbeef]", "name":"alpha",
               "path":alpha, "created_at":"2026-01-01T00:00:00+00:00"}),
        json!({"id":"feedface-zeta", "label":"Зета [feedface]", "name":"Зета",
               "path":zeta, "created_at":"2026-01-02T00:00:00+00:00"}),
    ]);
    let projects = envelope(vec![
        json!({"id":"a-local", "name":"alpha", "mode":"local", "workspace_id":"deadbeef-local",
               "path":alpha, "repository":null, "remote":null}),
        json!({"id":"z-remote", "name":"ALPHA", "mode":"github", "workspace_id":null,
               "path":null, "repository":"example/remote", "remote":null}),
        json!({"id":"hybrid", "name":"Зета", "mode":"hybrid", "workspace_id":"feedface-zeta",
               "path":zeta, "repository":"example/hybrid", "remote":"origin"}),
    ]);
    for profile in [&[][..], &["--read-only"], &["--project-management"]] {
        {
            let mut server = StdioServer::start(&root, profile)?;
            let initialized = server.request(
                1,
                "initialize",
                json!({"protocolVersion":"2025-11-25","capabilities":{},
                       "clientInfo":{"name":"inventory-regression","version":"1"}}),
            )?;
            assert_eq!(initialized["protocolVersion"], "2025-11-25");
            assert_eq!(initialized["capabilities"]["tools"]["listChanged"], true);
            server.send(json!({"jsonrpc":"2.0","method":"notifications/initialized"}))?;
            let changed = server.output.recv_timeout(Duration::from_secs(10))?;
            assert_eq!(
                changed["method"], "notifications/tools/list_changed",
                "{changed}"
            );
            assert!(changed.get("id").is_none(), "{changed}");
            for (id, name, expected) in [
                (2, "workspace_list", &workspaces),
                (3, "project_list", &projects),
            ] {
                let actual =
                    server.request(id, "tools/call", json!({"name":name, "arguments":{}}))?;
                assert_eq!(&actual, expected, "{profile:?} {name}");
            }
        }
        assert_eq!(
            fs::read(&database)?,
            original,
            "{profile:?} rewrote the snapshot"
        );
        let files = fs::read_dir(&root.0)?
            .map(|entry| entry.map(|entry| entry.file_name()))
            .collect::<Result<Vec<_>, _>>()?;
        assert_eq!(files, ["workspace-snapshot.sqlite3"], "{profile:?}");
    }
    Ok(())
}
