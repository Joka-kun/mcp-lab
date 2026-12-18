//! End-to-end coverage for the experimental HTTP and Tunnel transports.
//!
//! The HTTP transport (`--fixture-http-read-only`) and the Tunnel transport
//! (`--fixture-tunnel-read-only`) are scoped, read-only transports. Each is
//! driven through a full MCP round-trip — initialize, tools/list, a successful
//! tools/call and a refused mutation — against a disposable /tmp fixture. The
//! stdio oracle runs the same round-trip in all three profiles as the parity
//! baseline, and oversized/malformed frames are rejected at the transport
//! boundary. Everything stays on localhost with no Docker and no network.
use std::{
    collections::HashSet,
    fs::{self, DirBuilder},
    io::{BufRead, BufReader, Read, Write},
    os::unix::fs::{DirBuilderExt, PermissionsExt},
    path::{Path, PathBuf},
    process::{Child, ChildStdin, Command, Stdio},
    sync::mpsc::{self, Receiver},
    thread,
    time::Duration,
};

use rusqlite::{Connection, params};
use serde_json::{Value, json};
use uuid::Uuid;

type Error = Box<dyn std::error::Error>;

const PROTOCOL: &str = "2025-11-25";
const HTTP_FLAG: &str = "--fixture-http-read-only";
const TUNNEL_FLAG: &str = "--fixture-tunnel-read-only";
// The HTTP endpoint rejects request bodies above 64 KiB (local_transport.rs).
const MAX_HTTP_BODY: usize = 64 * 1024;
// Full ported catalog size; the scoped transports still advertise all of it.
const TOOL_COUNT: usize = 89;
const SCOPED_TOOLS: [&str; 5] = [
    "workspace_list",
    "workspace_metadata_status",
    "dev_tasks",
    "dev_task_search",
    "dev_task_create",
];
// The HTTP transport reads this 32-byte secret from its private stdin pipe.
// The test client and server agree on it without putting it in argv or env.
const HTTP_SECRET: [u8; 32] = [
    0x01, 0x23, 0x45, 0x67, 0x89, 0xab, 0xcd, 0xef, 0xfe, 0xdc, 0xba, 0x98, 0x76, 0x54, 0x32, 0x10,
    0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x88, 0x99, 0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff, 0x00,
];

fn secret_hex() -> String {
    HTTP_SECRET
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

/// A disposable scoped read-only fixture: two registered workspaces, each with
/// a Beads store, plus the closed rollback-journal snapshot the transports open.
struct Fixture {
    root: PathBuf,
    selected: String,
    snapshot: PathBuf,
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

fn private_dir(path: &Path) -> Result<(), Error> {
    DirBuilder::new().mode(0o700).create(path)?;
    Ok(())
}

fn private_file(path: &Path, bytes: &[u8]) -> Result<(), Error> {
    fs::write(path, bytes)?;
    fs::set_permissions(path, fs::Permissions::from_mode(0o600))?;
    Ok(())
}

impl Fixture {
    fn new() -> Result<Self, Error> {
        let root = PathBuf::from("/tmp").join(format!("mcp-lab-transport-{}", Uuid::new_v4()));
        private_dir(&root)?;
        let selected = Uuid::new_v4().to_string();
        let other = Uuid::new_v4().to_string();
        let selected_dir = root.join("selected");
        let other_dir = root.join("other");
        private_dir(&selected_dir)?;
        private_dir(&other_dir)?;
        // Closed rollback-journal snapshot (header bytes 18..20 == [1, 1]).
        let snapshot = root.join("workspace-snapshot.sqlite3");
        {
            let db = Connection::open(&snapshot)?;
            db.execute_batch(
                "PRAGMA user_version=12;
                 CREATE TABLE workspaces(id TEXT PRIMARY KEY, name TEXT NOT NULL,
                                         name_key TEXT NOT NULL, root_path TEXT NOT NULL,
                                         created_at TEXT NOT NULL);",
            )?;
            db.execute(
                "INSERT INTO workspaces VALUES (?1, 'selected', 'selected', ?2, '2026-01-01T00:00:00+00:00')",
                params![selected, selected_dir.to_str().expect("UTF-8 path")],
            )?;
            db.execute(
                "INSERT INTO workspaces VALUES (?1, 'other', 'other', ?2, '2026-01-02T00:00:00+00:00')",
                params![other, other_dir.to_str().expect("UTF-8 path")],
            )?;
        }
        fs::set_permissions(&snapshot, fs::Permissions::from_mode(0o600))?;
        // Beads stores for both workspaces so dev_tasks/dev_task_search succeed.
        private_dir(&root.join("beads"))?;
        for (id, title) in [(&selected, "selected"), (&other, "other")] {
            let store = root.join("beads").join(id);
            private_dir(&store)?;
            private_file(&store.join("config.yaml"), b"issue-prefix: demo\n")?;
            private_file(
                &store.join("issues.json"),
                format!(
                    r#"[{{"id": "demo-{title}", "status": "open", "priority": 2, "title": "{title}", "issue_type": "task"}}]"#
                )
                .as_bytes(),
            )?;
        }
        Ok(Self {
            root,
            selected,
            snapshot,
        })
    }

    fn snapshot_bytes(&self) -> Result<Vec<u8>, Error> {
        fs::read(&self.snapshot).map_err(Into::into)
    }

    fn assert_unchanged(&self, before: &[u8], label: &str) {
        assert_eq!(
            self.snapshot_bytes().expect("snapshot read"),
            before,
            "{label} rewrote the snapshot"
        );
    }
}

/// The stdio transport driven by newline-delimited JSON-RPC frames.
struct StdioServer {
    child: Child,
    input: ChildStdin,
    output: Receiver<Value>,
}

impl StdioServer {
    fn start(fixture: &Fixture, flags: &[&str], workspace: Option<&str>) -> Result<Self, Error> {
        let mut command = Command::new(env!("CARGO_BIN_EXE_mcp-lab-core-spike"));
        command
            .args(["server", "run"])
            .args(flags)
            .current_dir(&fixture.root)
            .env_clear()
            .env("HOME", &fixture.root)
            .env("PATH", "/usr/bin:/bin")
            .env("MCP_LAB_SPIKE_DIR", &fixture.root);
        if let Some(workspace) = workspace {
            command.env("MCP_LAB_SPIKE_WORKSPACE", workspace);
        }
        let mut child = command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()?;
        let input = child.stdin.take().expect("piped stdin");
        let stdout = child.stdout.take().expect("piped stdout");
        let (sender, output) = mpsc::sync_channel(8);
        thread::spawn(move || {
            for line in BufReader::new(stdout.take(512 * 1024)).lines() {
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

    /// Write a raw frame that is not valid JSON, to exercise rejection.
    fn send_raw(&mut self, bytes: &[u8]) -> Result<(), Error> {
        self.input.write_all(bytes)?;
        self.input.write_all(b"\n")?;
        self.input.flush()?;
        Ok(())
    }

    fn request(&mut self, id: u32, method: &str, params: Value) -> Result<Value, Error> {
        self.send(json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params}))?;
        let frame = self.output.recv_timeout(Duration::from_secs(10))?;
        assert_eq!(frame["id"], id, "{frame}");
        assert!(
            !frame
                .as_object()
                .expect("frame object")
                .contains_key("error"),
            "{frame}"
        );
        Ok(frame["result"].clone())
    }

    fn initialize(&mut self) -> Result<(), Error> {
        let init = self.request(
            1,
            "initialize",
            json!({"protocolVersion": PROTOCOL, "capabilities": {},
                   "clientInfo": {"name": "transport-e2e", "version": "1"}}),
        )?;
        assert_eq!(init["protocolVersion"], PROTOCOL);
        self.send(json!({"jsonrpc": "2.0", "method": "notifications/initialized"}))?;
        // on_initialized emits a tools/list_changed notification; consume it so
        // subsequent request frames align with their responses.
        let changed = self.output.recv_timeout(Duration::from_secs(10))?;
        assert_eq!(
            changed["method"], "notifications/tools/list_changed",
            "{changed}"
        );
        Ok(())
    }
}

impl Drop for StdioServer {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// The HTTP transport driven over a private loopback port with Bearer auth.
struct HttpServer {
    child: Child,
    #[allow(dead_code)]
    stdin: ChildStdin,
    port: u16,
}
impl HttpServer {
    fn start(fixture: &Fixture) -> Result<Self, Error> {
        let mut child = Command::new(env!("CARGO_BIN_EXE_mcp-lab-core-spike"))
            .args(["server", "run", HTTP_FLAG])
            .current_dir(&fixture.root)
            .env_clear()
            .env("HOME", &fixture.root)
            .env("PATH", "/usr/bin:/bin")
            .env("MCP_LAB_SPIKE_DIR", &fixture.root)
            .env("MCP_LAB_SPIKE_WORKSPACE", &fixture.selected)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()?;
        let mut stdin = child.stdin.take().expect("piped stdin");
        stdin.write_all(&HTTP_SECRET)?;
        stdin.flush()?;
        let mut reader = BufReader::new(child.stdout.take().expect("piped stdout"));
        let mut line = String::new();
        let port = loop {
            line.clear();
            if reader.read_line(&mut line)? == 0 {
                return Err("HTTP transport did not print a port".into());
            }
            let trimmed = line.trim();
            if !trimmed.is_empty() && trimmed.bytes().all(|b| b.is_ascii_digit()) {
                break trimmed
                    .parse::<u16>()
                    .map_err(|_| "invalid HTTP port line".to_string())?;
            }
        };
        Ok(Self { child, stdin, port })
    }

    fn url(&self) -> String {
        format!("http://127.0.0.1:{}/mcp", self.port)
    }
}

impl Drop for HttpServer {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// A small streamable-HTTP client: POST JSON, parse the SSE data line.
struct Http {
    agent: ureq::Agent,
    url: String,
    auth: String,
    session: Option<String>,
}

impl Http {
    fn new(server: &HttpServer) -> Self {
        Self {
            agent: ureq::Agent::config_builder()
                .timeout_global(Some(Duration::from_secs(5)))
                .build()
                .into(),
            url: server.url(),
            auth: format!("Bearer {}", secret_hex()),
            session: None,
        }
    }

    #[allow(clippy::result_large_err)]
    fn post(
        &self,
        body: &str,
    ) -> std::result::Result<ureq::http::Response<ureq::Body>, ureq::Error> {
        let mut req = self
            .agent
            .post(&self.url)
            .header("Authorization", &self.auth)
            .header("Accept", "application/json, text/event-stream")
            .header("Content-Type", "application/json")
            .header("Connection", "close");
        if let Some(session) = &self.session {
            req = req
                .header("Mcp-Session-Id", session)
                .header("Mcp-Protocol-Version", PROTOCOL);
        }
        req.send(body.as_bytes())
    }

    fn request(&mut self, id: u32, method: &str, params: Value) -> Result<Value, Error> {
        if id == 1 {
            // initialize allocates the session; capture it from the response.
            let response = self.post(
                &json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params})
                    .to_string(),
            )?;
            assert_eq!(response.status(), 200, "initialize status");
            self.session = response
                .headers()
                .get("mcp-session-id")
                .and_then(|v| v.to_str().ok())
                .map(str::to_owned);
            assert!(self.session.is_some(), "missing mcp-session-id");
            return Ok(sse_result(&response.into_body().read_to_string()?)?["result"].clone());
        }
        let body = json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params});
        Ok(
            sse_result(&self.post(&body.to_string())?.into_body().read_to_string()?)?["result"]
                .clone(),
        )
    }
}

/// Parse the first `data:` line of a streamable-HTTP SSE response.
fn sse_result(body: &str) -> Result<Value, Error> {
    for line in body.lines() {
        if let Some(payload) = line.strip_prefix("data:") {
            let payload = payload.trim();
            if !payload.is_empty() {
                return Ok(serde_json::from_str(payload)?);
            }
        }
    }
    Err("no SSE data line in HTTP response".into())
}

/// Assert the advertised catalog is the full ported surface.
fn assert_catalog(catalog: &Value, label: &str) {
    let tools = catalog["tools"].as_array().expect("tool descriptor array");
    let names: HashSet<_> = tools
        .iter()
        .map(|tool| tool["name"].as_str().expect("tool name"))
        .collect();
    assert_eq!(names.len(), TOOL_COUNT, "{label}: catalog size drift");
    for tool in SCOPED_TOOLS {
        assert!(names.contains(tool), "{label}: missing {tool} descriptor");
    }
}

/// The shared round-trip: initialize, tools/list, a successful read and a
/// refused mutation. `workspace` is the scoped workspace the mutation targets.
fn round_trip(
    mut read: impl FnMut(u32, &str, Value) -> Result<Value, Error>,
    workspace: &str,
    label: &str,
) -> Result<(), Error> {
    let init = read(
        1,
        "initialize",
        json!({"protocolVersion": PROTOCOL, "capabilities": {},
               "clientInfo": {"name": "transport-e2e", "version": "1"}}),
    )?;
    assert_eq!(init["protocolVersion"], PROTOCOL, "{label}");
    assert_catalog(&read(2, "tools/list", json!({}))?, label);
    let listing = read(
        3,
        "tools/call",
        json!({"name": "workspace_list", "arguments": {}}),
    )?;
    assert!(
        !listing["isError"].as_bool().expect("isError flag"),
        "{label}: workspace_list failed"
    );
    let refused = read(
        4,
        "tools/call",
        json!({"name": "dev_task_create", "arguments": {"workspace_id": workspace}}),
    )?;
    assert!(
        refused["isError"].as_bool().expect("isError flag"),
        "{label}: mutation was not refused"
    );
    Ok(())
}

#[test]
fn http_transport_round_trip() -> Result<(), Error> {
    let fixture = Fixture::new()?;
    let before = fixture.snapshot_bytes()?;
    let server = HttpServer::start(&fixture)?;
    let mut http = Http::new(&server);
    round_trip(
        |id, method, params| http.request(id, method, params),
        &fixture.selected,
        "http",
    )?;
    fixture.assert_unchanged(&before, "http");
    Ok(())
}

#[test]
fn tunnel_transport_round_trip() -> Result<(), Error> {
    let fixture = Fixture::new()?;
    let before = fixture.snapshot_bytes()?;
    let mut server = StdioServer::start(&fixture, &[TUNNEL_FLAG], Some(&fixture.selected))?;
    round_trip(
        |id, method, params| server.request(id, method, params),
        &fixture.selected,
        "tunnel",
    )?;
    fixture.assert_unchanged(&before, "tunnel");
    Ok(())
}

#[test]
fn stdio_oracle_round_trip_all_profiles() -> Result<(), Error> {
    let fixture = Fixture::new()?;
    let before = fixture.snapshot_bytes()?;
    for (label, flags) in [
        ("full", &[][..]),
        ("read_only", &["--read-only"][..]),
        ("project_management", &["--project-management"][..]),
    ] {
        let mut server = StdioServer::start(&fixture, flags, None)?;
        round_trip(
            |id, method, params| server.request(id, method, params),
            &fixture.selected,
            label,
        )?;
    }
    fixture.assert_unchanged(&before, "stdio oracle");
    Ok(())
}

#[test]
fn read_only_mutations_refused_over_both_transports() -> Result<(), Error> {
    let fixture = Fixture::new()?;
    let before = fixture.snapshot_bytes()?;
    let mutations = [
        json!({"name": "dev_task_create", "arguments": {"workspace_id": fixture.selected}}),
        json!({"name": "workspace_rename", "arguments": {"workspace_id": fixture.selected, "new_name": "x"}}),
        json!({"name": "lab_backup", "arguments": {"action": "create"}}),
    ];
    {
        let server = HttpServer::start(&fixture)?;
        let mut http = Http::new(&server);
        http.request(1, "initialize", json!({"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "transport-e2e", "version": "1"}}))?;
        for params in &mutations {
            let reply = http.request(
                3,
                "tools/call",
                json!({"name": params["name"], "arguments": params["arguments"]}),
            )?;
            assert!(
                reply["isError"].as_bool().expect("isError flag"),
                "http refused {}",
                params["name"]
            );
        }
    }
    {
        let mut server = StdioServer::start(&fixture, &[TUNNEL_FLAG], Some(&fixture.selected))?;
        server.initialize()?;
        for params in &mutations {
            let reply = server.request(9, "tools/call", params.clone())?;
            assert!(
                reply["isError"].as_bool().expect("isError flag"),
                "tunnel refused {}",
                params["name"]
            );
        }
    }
    fixture.assert_unchanged(&before, "mutation refusal");
    Ok(())
}

#[test]
fn oversized_and_malformed_frames_are_rejected() -> Result<(), Error> {
    let fixture = Fixture::new()?;
    let before = fixture.snapshot_bytes()?;
    let server = HttpServer::start(&fixture)?;
    let http = Http::new(&server);
    // Oversized body exceeds the 64 KiB endpoint limit.
    let oversized = "x".repeat(MAX_HTTP_BODY + 1);
    let oversized_rejected = matches!(http.post(&oversized), Err(ureq::Error::StatusCode(413)));
    assert!(
        oversized_rejected,
        "oversized HTTP frame not rejected with 413"
    );
    // Malformed JSON body is rejected before any MCP processing.
    let malformed_rejected =
        matches!(http.post("not-json"), Err(ureq::Error::StatusCode(status)) if status >= 400);
    assert!(malformed_rejected, "malformed HTTP frame not rejected");
    // The stdio oracle rejects a truncated frame without emitting a result.
    let mut stdio = StdioServer::start(&fixture, &[TUNNEL_FLAG], Some(&fixture.selected))?;
    stdio.initialize()?;
    stdio.send_raw(
        b"{\"jsonrpc\": \"2.0\", \"id\": 99, \"method\": \"tools/list\", \"params\": {",
    )?;
    let rejected = stdio.output.recv_timeout(Duration::from_secs(2)).is_err();
    assert!(rejected, "stdio accepted a malformed frame");
    fixture.assert_unchanged(&before, "frame rejection");
    Ok(())
}

#[test]
fn incomplete_post_does_not_hold_session_admission() -> Result<(), Error> {
    let fixture = Fixture::new()?;
    let before = fixture.snapshot_bytes()?;
    let server = HttpServer::start(&fixture)?;
    let address = format!("127.0.0.1:{}", server.port);
    let mut slow = std::net::TcpStream::connect(&address)?;
    slow.set_read_timeout(Some(Duration::from_secs(8)))?;
    write!(
        slow,
        "POST /mcp HTTP/1.1\r\nHost: {address}\r\nAuthorization: Bearer {}\r\nAccept: application/json, text/event-stream\r\nContent-Type: application/json\r\nContent-Length: 1024\r\nExpect: 100-continue\r\nConnection: close\r\n\r\n",
        secret_hex()
    )?;
    slow.flush()?;
    let mut reader = BufReader::new(&mut slow);
    let mut line = String::new();
    reader.read_line(&mut line)?;
    assert!(line.starts_with("HTTP/1.1 100 "), "{line:?}");
    loop {
        line.clear();
        assert_ne!(reader.read_line(&mut line)?, 0);
        if line == "\r\n" {
            break;
        }
    }
    // 100 Continue proves Hyper has started polling the incomplete body.
    // An unrelated authorized initialize must not wait for that body.
    let mut http = Http::new(&server);
    http.agent = ureq::Agent::config_builder()
        .timeout_global(Some(Duration::from_secs(2)))
        .build()
        .into();
    let result = http.request(
        1,
        "initialize",
        json!({"protocolVersion": PROTOCOL, "capabilities": {},
               "clientInfo": {"name": "admission-e2e", "version": "1"}}),
    )?;
    assert_eq!(result["protocolVersion"], PROTOCOL);
    line.clear();
    reader.read_line(&mut line)?;
    assert!(line.starts_with("HTTP/1.1 408 "), "{line:?}");
    fixture.assert_unchanged(&before, "incomplete body");
    Ok(())
}
