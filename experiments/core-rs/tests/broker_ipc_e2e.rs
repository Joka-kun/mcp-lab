//! End-to-end orchestrator→Broker IPC over a true Rust broker on a Unix socket.
//!
//! Exercises the orchestrator's IPC client through the real `workflow worker`
//! CLI against the real broker binary: newline-framed requests, full writes,
//! fragmented response reassembly, terminal-state polling and bounded failure
//! on unavailable broker, corrupt frames and silent peers. Mocks are not used
//! for the broker itself; only the Docker launch is faked via PATH.
#![forbid(unsafe_code)]

use std::io::{Read, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::PathBuf;
use std::process::Command;
use std::thread;
use std::time::{Duration, Instant};

use rusqlite::Connection;
use serde_json::{Value, json};

const RUN_ID: &str = "abcdef0123456789abcdef0123456789";
const WORKSPACE_ID: &str = "12345678-1234-4234-8234-123456789012";
/// Larger than the client's 8 KiB read chunk so the response arrives fragmented.
const BIG_OUTPUT: usize = 100_000;

/// Disposable state root: 0700 registry dir with a seeded queued run, fake
/// `docker` on PATH and the worker launch environment.
struct Fixture {
    tmp: tempfile::TempDir,
    state: PathBuf,
    socket: PathBuf,
    exec: PathBuf,
    bin: PathBuf,
    broker: Option<std::process::Child>,
}

impl Fixture {
    /// Seed the registry and fake launch environment. The broker child is only
    /// spawned when `spawn_broker` is true; the pathological-frame tests bind
    /// their own raw listener at the same socket path instead.
    fn new(spawn_broker: bool) -> Self {
        let tmp = tempfile::Builder::new()
            .prefix("mcp-lab-ipc-e2e-")
            .tempdir()
            .unwrap();
        let root = tmp.path();
        let state = root.join("registry");
        let socket = root.join("broker.sock");
        let exec = root.join("exec");
        let data_dir = root.join("data");
        let bin = root.join("bin");
        std::fs::create_dir_all(&state).unwrap();
        std::fs::set_permissions(&state, std::fs::Permissions::from_mode(0o700)).unwrap();
        std::fs::create_dir_all(&exec).unwrap();
        std::fs::create_dir_all(&data_dir).unwrap();
        std::fs::create_dir_all(&bin).unwrap();
        // Seed a queued run carrying the real workspace_id in its payload.
        let db = Connection::open(state.join("state.sqlite3")).unwrap();
        db.execute_batch(
            "CREATE TABLE workflow_runs (
                id TEXT PRIMARY KEY, status TEXT NOT NULL, attempt_id TEXT, payload TEXT NOT NULL
            );
            PRAGMA user_version=12;
            CREATE TABLE workflow_events (
                sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL,
                status TEXT NOT NULL, attempt_id TEXT,
                recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );",
        )
        .unwrap();
        db.execute(
            "INSERT INTO workflow_runs VALUES (?1, 'queued', NULL, ?2)",
            rusqlite::params![
                RUN_ID,
                json!({
                    "id": RUN_ID,
                    "workspace_id": WORKSPACE_ID,
                    "status": "queued",
                    "worker_image": "mcp-lab:local",
                    "attempts": [],
                })
                .to_string()
            ],
        )
        .unwrap();
        // The registry contract requires owner-private state and a maintenance
        // lock beside it, exactly as the qualification harness seeds them.
        std::fs::set_permissions(
            state.join("state.sqlite3"),
            std::fs::Permissions::from_mode(0o600),
        )
        .unwrap();
        std::fs::write(root.join("registry.maintenance.lock"), []).unwrap();
        std::fs::set_permissions(
            root.join("registry.maintenance.lock"),
            std::fs::Permissions::from_mode(0o600),
        )
        .unwrap();
        drop(db);
        // Test double enforcing the Docker launch contract before exec'ing argv.
        let docker = bin.join("docker");
        std::fs::write(
            &docker,
            "#!/bin/sh\nfor expected in run --rm --pull=never --network=none --cap-drop=ALL --security-opt=no-new-privileges; do\n  [ \"$1\" = \"$expected\" ] || exit 78\n  shift\ndone\ncase \"$1\" in --env=MCP_LAB_ATTEMPT_DIR=*) shift ;; *) exit 78 ;; esac\nfor expected in --cpus=1 --memory=2147483648 --pids-limit=64 --user=65532:65532; do\n  [ \"$1\" = \"$expected\" ] || exit 78\n  shift\ndone\ncase \"$1\" in --name=mcp-lab-worker-*) ;; *) exit 78 ;; esac\nshift\ncase \"$1\" in --mount=type=bind,src=*,dst=/attempt,readonly) shift ;; esac\n[ \"$1\" = mcp-lab:local ] || exit 78\nshift\nexec \"$@\"\n",
        )
        .unwrap();
        std::fs::set_permissions(&docker, std::fs::Permissions::from_mode(0o755)).unwrap();
        let mut fixture = Self {
            tmp,
            state,
            socket,
            exec,
            bin,
            broker: None,
        };
        if spawn_broker {
            let child = Command::new(env!("CARGO_BIN_EXE_mcp-lab-core-spike"))
                .args([
                    "broker",
                    "run",
                    "--socket",
                    fixture.socket.to_str().unwrap(),
                    "--execution-root",
                    fixture.exec.to_str().unwrap(),
                    "--data-dir",
                    fixture.tmp.path().join("data").to_str().unwrap(),
                    "--max-concurrent-workers",
                    "1",
                    "--image",
                    "mcp-lab:local",
                ])
                .env("MCP_LAB_EXECUTION_MODE", "broker")
                .env("PATH", format!("{}:/usr/bin:/bin", fixture.bin.display()))
                .spawn()
                .unwrap();
            fixture.broker = Some(child);
            let deadline = Instant::now() + Duration::from_secs(10);
            while !fixture.socket.exists() && Instant::now() < deadline {
                thread::sleep(Duration::from_millis(20));
            }
            assert!(fixture.socket.exists(), "broker socket was not bound");
        }
        fixture
    }

    fn run_worker(&self, executor: Option<&str>) -> std::process::Output {
        let mut args = vec!["workflow", "worker", "--once", "--jobs", "1"];
        if let Some(executor) = executor {
            args.extend(["--executor", executor]);
        }
        Command::new(env!("CARGO_BIN_EXE_mcp-lab-core-spike"))
            .args(args)
            .env("MCP_LAB_STATE_DIR", &self.state)
            .env("MCP_LAB_BROKER_SOCKET", &self.socket)
            .env("MCP_LAB_EXECUTION_ROOT", &self.exec)
            .env("PATH", format!("{}:/usr/bin:/bin", self.bin.display()))
            .output()
            .unwrap()
    }

    fn run_state(&self) -> (String, Value) {
        let db = Connection::open(self.state.join("state.sqlite3")).unwrap();
        let (status, payload): (String, String) = db
            .query_row(
                "SELECT status, payload FROM workflow_runs WHERE id=?1",
                [RUN_ID],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .unwrap();
        (status, serde_json::from_str(&payload).unwrap())
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        if let Some(child) = &mut self.broker {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

/// Bind a raw listener at the fixture socket and serve one connection with the
/// given response behaviour. Used for corrupt-frame and silent-peer cases.
fn raw_listener(fixture: &Fixture, respond: impl FnOnce(&mut UnixStream) + Send + 'static) {
    let socket = fixture.socket.clone();
    thread::spawn(move || {
        let listener = UnixListener::bind(&socket).unwrap();
        let (mut stream, _) = listener.accept().unwrap();
        // Read exactly one newline-delimited frame; read_to_end would block
        // because the client keeps the connection open awaiting its reply.
        let mut frame = Vec::new();
        let mut byte = [0u8; 1];
        loop {
            match stream.read(&mut byte) {
                Ok(0) => break,
                Ok(_) => {
                    frame.push(byte[0]);
                    if byte[0] == b'\n' {
                        break;
                    }
                }
                Err(_) => break,
            }
        }
        assert!(frame.ends_with(b"\n"), "request frame lacked the newline");
        respond(&mut stream);
    });
}

#[test]
fn run_reaches_terminal_state_over_real_broker() {
    let fixture = Fixture::new(true);
    // Exit zero without a verified tree must fail closed.
    let output = fixture.run_worker(Some("/bin/echo"));
    assert!(
        output.status.success(),
        "worker exited {:?}: {}",
        output.status.code(),
        String::from_utf8_lossy(&output.stderr)
    );
    let (status, payload) = fixture.run_state();
    assert_eq!(status, "failed", "run stuck or failed: {payload}");
    assert_eq!(payload["status"], "failed");
    // The broker audit must record the real workspace_id, not the run id.
    let db = Connection::open(fixture.tmp.path().join("data").join("broker.sqlite3")).unwrap();
    let workspace: String = db
        .query_row(
            "SELECT workspace_id FROM broker_audit WHERE operation='worker.start'",
            [],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(workspace, WORKSPACE_ID);
}

#[test]
fn fragmented_broker_response_is_reassembled() {
    let fixture = Fixture::new(true);
    // A worker emitting 100 KiB forces the broker's reply past the client's
    // 8 KiB read chunk; the client must reassemble the full frame.
    let worker = fixture.bin.join("bigworker");
    std::fs::write(&worker, "#!/bin/sh\nhead -c 100000 /dev/zero\n").unwrap();
    std::fs::set_permissions(&worker, std::fs::Permissions::from_mode(0o755)).unwrap();
    let output = Command::new(env!("CARGO_BIN_EXE_mcp-lab-core-spike"))
        .args([
            "workflow",
            "worker",
            "--once",
            "--jobs",
            "1",
            "--executor",
            worker.to_str().unwrap(),
        ])
        .env("MCP_LAB_STATE_DIR", &fixture.state)
        .env("MCP_LAB_BROKER_SOCKET", &fixture.socket)
        .env("MCP_LAB_EXECUTION_ROOT", &fixture.exec)
        .env("PATH", format!("{}:/usr/bin:/bin", fixture.bin.display()))
        .output()
        .unwrap();
    assert!(output.status.success(), "{:?}", output.status);
    let (status, payload) = fixture.run_state();
    assert_eq!(status, "failed", "run stuck or failed: {payload}");
    let stdout = payload["result"]["stdout"].as_str().unwrap();
    assert_eq!(
        stdout.len(),
        BIG_OUTPUT,
        "fragmented response was truncated"
    );
}

#[test]
fn unavailable_broker_fails_the_run_fast() {
    // No broker spawned: the socket path does not exist.
    let fixture = Fixture::new(false);
    let started = Instant::now();
    let _output = fixture.run_worker(Some("/bin/echo"));
    assert!(
        started.elapsed() < Duration::from_secs(10),
        "worker blocked on an unavailable broker"
    );
    let (status, payload) = fixture.run_state();
    assert_eq!(status, "failed", "run stuck: {payload}");
    assert!(
        payload["error"]
            .as_str()
            .unwrap()
            .contains("broker connect failed: Unavailable"),
        "unexpected transport error: {payload}"
    );
}

#[test]
fn corrupt_frame_fails_the_run_without_hanging() {
    let fixture = Fixture::new(false);
    raw_listener(&fixture, |stream| {
        stream.write_all(b"not-json\n").unwrap();
    });
    let started = Instant::now();
    let _output = fixture.run_worker(Some("/bin/echo"));
    assert!(started.elapsed() < Duration::from_secs(10));
    let (status, payload) = fixture.run_state();
    assert_eq!(status, "failed", "run stuck: {payload}");
    assert_eq!(
        payload["error"].as_str().unwrap(),
        "broker reply is not valid JSON"
    );
}

#[test]
fn silent_broker_triggers_the_client_deadline() {
    let fixture = Fixture::new(false);
    // Accept and read the request, then never respond: the client's per-
    // operation deadline must fire instead of blocking forever.
    // Hold the connection open past the client's 5s deadline so the deadline,
    // not a premature close, is what fails the run.
    raw_listener(&fixture, |_stream| thread::sleep(Duration::from_secs(8)));
    let started = Instant::now();
    let _output = fixture.run_worker(Some("/bin/echo"));
    let elapsed = started.elapsed();
    assert!(
        elapsed < Duration::from_secs(10),
        "silent broker blocked the worker for {elapsed:?}"
    );
    let (status, payload) = fixture.run_state();
    assert_eq!(status, "failed", "run stuck: {payload}");
    assert!(
        payload["error"].as_str().unwrap().contains("deadline"),
        "unexpected timeout error: {payload}"
    );
}
