//! Known-answer registry, catalog and read error checks at the Rust MCP stdio entry.
use std::{
    collections::HashSet,
    fs::{self, DirBuilder},
    io::{BufRead, BufReader, Read, Write},
    os::unix::fs::{DirBuilderExt, MetadataExt, PermissionsExt},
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
            // Allow one full catalog and several small responses, but don't
            // let a malformed response consume unbounded test-runner memory.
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

    fn request_frame(&mut self, id: u32, method: &str, params: Value) -> Result<Value, Error> {
        self.send(json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params}))?;
        let frame = self.output.recv_timeout(Duration::from_secs(10))?;
        assert_eq!(frame["id"], id, "{frame}");
        Ok(frame)
    }

    fn request(&mut self, id: u32, method: &str, params: Value) -> Result<Value, Error> {
        let frame = self.request_frame(id, method, params)?;
        assert!(!frame.as_object().unwrap().contains_key("error"), "{frame}");
        Ok(frame["result"].clone())
    }

    fn initialize(&mut self) -> Result<(), Error> {
        let initialized = self.request(
            1,
            "initialize",
            json!({"protocolVersion":"2025-11-25","capabilities":{},
                   "clientInfo":{"name":"stdio-regression","version":"1"}}),
        )?;
        assert_eq!(initialized["protocolVersion"], "2025-11-25");
        assert_eq!(initialized["capabilities"]["tools"]["listChanged"], true);
        self.send(json!({"jsonrpc":"2.0","method":"notifications/initialized"}))?;
        let changed = self.output.recv_timeout(Duration::from_secs(10))?;
        assert_eq!(
            changed["method"], "notifications/tools/list_changed",
            "{changed}"
        );
        assert!(changed.get("id").is_none(), "{changed}");
        Ok(())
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
            server.initialize()?;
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

fn tool_error(message: &str) -> Value {
    json!({"content":[{"type":"text","text":message}],"isError":true})
}

// Ignore atime: it can legitimately change when SQLite reads the snapshot.
fn file_identity(path: &std::path::Path) -> std::io::Result<(u64, u64, u32, i64, i64, i64, i64)> {
    let m = fs::metadata(path)?;
    Ok((
        m.dev(),
        m.ino(),
        m.mode(),
        m.mtime(),
        m.mtime_nsec(),
        m.ctime(),
        m.ctime_nsec(),
    ))
}

#[test]
fn catalog_and_read_error_boundaries_are_stable_across_stdio_profiles() -> Result<(), Error> {
    let path = PathBuf::from("/tmp").join(format!("mcp-lab-access-{}", uuid::Uuid::new_v4()));
    DirBuilder::new().mode(0o700).create(&path)?;
    let root = FixtureRoot(path);
    let database = root.0.join("workspace-snapshot.sqlite3");
    Connection::open(&database)?.execute_batch(
        "PRAGMA user_version=12;
         CREATE TABLE workspaces(id TEXT PRIMARY KEY, root_path TEXT NOT NULL);
         CREATE TABLE workspace_bindings(workspace_id TEXT PRIMARY KEY, private_specs INTEGER NOT NULL);",
    )?;
    fs::set_permissions(&database, fs::Permissions::from_mode(0o600))?;
    let original = fs::read(&database)?;
    let original_identity = file_identity(&database)?;
    let mut full_catalog = None;
    for profile in [&[][..], &["--read-only"], &["--project-management"]] {
        {
            let mut server = StdioServer::start(&root, profile)?;
            server.initialize()?;
            let catalog = server.request(2, "tools/list", json!({}))?;
            if let Some(expected) = &full_catalog {
                assert_eq!(
                    &catalog, expected,
                    "{profile:?} advertised a different catalog"
                );
            } else {
                let tools = catalog["tools"].as_array().expect("tool descriptor array");
                let names: HashSet<_> = tools
                    .iter()
                    .map(|tool| tool["name"].as_str().expect("tool name"))
                    .collect();
                assert_eq!(names.len(), tools.len(), "duplicate tool names");
                for tool in ["dev_read_file", "workspace_metadata_status"] {
                    assert!(names.contains(tool), "missing {tool} descriptor");
                }
                full_catalog = Some(catalog);
            }

            let unknown = server.request_frame(
                3,
                "tools/call",
                json!({"name":"unregistered_stdio_test_tool","arguments":{}}),
            )?;
            assert_eq!(
                unknown,
                json!({"jsonrpc":"2.0","id":3,
                                       "error":{"code":-32602,"message":"Unknown tool"}})
            );

            // Full validates the request with the MCP SDK's -32602. Restricted
            // roles refuse before exposing argument diagnostics or opening any
            // workspace files.
            if profile.is_empty() {
                let protected = server.request_frame(
                    4,
                    "tools/call",
                    json!({"name":"dev_read_file","arguments":{}}),
                )?;
                assert_eq!(
                    protected,
                    json!({"jsonrpc":"2.0","id":4,
                           "error":{"code":-32602,"message":"workspace_id: Field required"}}),
                    "{profile:?}"
                );
            } else {
                let protected = server.request(
                    4,
                    "tools/call",
                    json!({"name":"dev_read_file","arguments":{}}),
                )?;
                assert_eq!(
                    protected,
                    tool_error(
                        "Error executing tool dev_read_file: this connection does not authorize the requested operation"
                    ),
                    "{profile:?}"
                );
            }

            // This read-only tool validates arguments and permits a registry
            // lookup in every role, but never provisions missing metadata.
            let wrong_shape = server.request(
                5,
                "tools/call",
                json!({"name":"workspace_metadata_status","arguments":{"workspace_id":42}}),
            )?;
            assert_eq!(
                wrong_shape,
                tool_error(
                    "Error executing tool workspace_metadata_status: workspace_id: Input should be a valid string"
                ),
                "{profile:?}"
            );
            let missing = server.request(
                6,
                "tools/call",
                json!({"name":"workspace_metadata_status",
                       "arguments":{"workspace_id":"7218594b-2d38-4e16-999f-4e8dff8abce3"}}),
            )?;
            assert_eq!(
                missing,
                tool_error("Error executing tool workspace_metadata_status"),
                "{profile:?}"
            );
        }
        assert_eq!(
            fs::read(&database)?,
            original,
            "{profile:?} rewrote the snapshot"
        );
        assert_eq!(
            file_identity(&database)?,
            original_identity,
            "{profile:?} modified snapshot metadata"
        );
        let files = fs::read_dir(&root.0)?
            .map(|entry| entry.map(|entry| entry.file_name()))
            .collect::<Result<Vec<_>, _>>()?;
        assert_eq!(files, ["workspace-snapshot.sqlite3"], "{profile:?}");
    }
    Ok(())
}
