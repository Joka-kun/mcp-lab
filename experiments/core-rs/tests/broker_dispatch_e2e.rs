//! End-to-end Broker→Worker dispatch over the real Unix Domain Socket.
//!
//! Mirrors `scripts/ci/docker_e2e.sh` without Docker: the real Broker server
//! runs as a child of the Rust binary (`broker run`, the CLI entry at
//! `cli.rs`), bound to a disposable UDS in a fresh /tmp state root. Workers
//! are trivial shell commands executed through a fake `docker` on PATH so no
//! image or daemon is required. Asserts admission under budget, worker spawn,
//! status sampling under the lock, terminal outcome + audit rows, mid-run
//! cancellation and the canonical budget-refusal envelope.
#![forbid(unsafe_code)]

use std::io::{Read, Write};
use std::net::Shutdown;
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::process::Command;
use std::time::{Duration, Instant};

use serde_json::{Value, json};

/// Disposable state root with a fake `docker` worker binary on PATH.
struct BrokerFixture {
    child: std::process::Child,
    socket: PathBuf,
    data_dir: PathBuf,
    _tmp: tempfile::TempDir,
}

impl BrokerFixture {
    fn spawn(max_concurrent_workers: &str) -> Self {
        let tmp = tempfile::Builder::new()
            .prefix("mcp-lab-broker-e2e-")
            .tempdir()
            .unwrap();
        let root = tmp.path();
        std::fs::set_permissions(root, std::fs::Permissions::from_mode(0o700)).unwrap();
        let socket = root.join("run").join("broker.sock");
        let exec = root.join("exec");
        let data_dir = root.join("broker");
        let bin = root.join("bin");
        std::fs::create_dir_all(socket.parent().unwrap()).unwrap();
        std::fs::create_dir_all(&exec).unwrap();
        std::fs::create_dir_all(&data_dir).unwrap();
        std::fs::create_dir_all(&bin).unwrap();
        // Fake `docker run --rm <image> <argv...>`: strip the three fixed
        // tokens and exec the worker argv directly, hermetically.
        let docker = bin.join("docker");
        std::fs::write(&docker, "#!/bin/sh\nshift 3\nexec \"$@\"\n").unwrap();
        std::fs::set_permissions(&docker, std::fs::Permissions::from_mode(0o755)).unwrap();
        let child = Command::new(env!("CARGO_BIN_EXE_mcp-lab-core-spike"))
            .args([
                "broker",
                "run",
                "--socket",
                socket.to_str().unwrap(),
                "--execution-root",
                exec.to_str().unwrap(),
                "--data-dir",
                data_dir.to_str().unwrap(),
                "--max-concurrent-workers",
                max_concurrent_workers,
            ])
            .env("MCP_LAB_EXECUTION_MODE", "broker")
            .env("MCP_LAB_ROOT", root.display().to_string())
            .env("PATH", format!("{}:/usr/bin:/bin", bin.display()))
            .spawn()
            .unwrap();
        let fixture = Self {
            child,
            socket,
            data_dir,
            _tmp: tmp,
        };
        fixture.wait_for_socket();
        fixture
    }

    fn wait_for_socket(&self) {
        let deadline = Instant::now() + Duration::from_secs(10);
        while !self.socket.exists() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(20));
        }
        assert!(self.socket.exists(), "broker socket was not bound");
    }

    fn call(&self, request: &Value) -> Value {
        let mut stream = UnixStream::connect(&self.socket).unwrap();
        let mut frame = serde_json::to_vec(request).unwrap();
        frame.push(b'\n');
        stream.write_all(&frame).unwrap();
        let mut buf = Vec::new();
        stream.read_to_end(&mut buf).unwrap();
        let _ = stream.shutdown(Shutdown::Both);
        serde_json::from_slice(&buf).unwrap()
    }

    fn audit_rows(&self) -> Vec<(String, String, Option<String>)> {
        let store = rusqlite::Connection::open(self.data_dir.join("broker.sqlite3")).unwrap();
        let mut stmt = store
            .prepare("SELECT operation, outcome, detail FROM broker_audit ORDER BY rowid")
            .unwrap();
        let rows = stmt
            .query_map([], |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, String>(1)?,
                    row.get::<_, Option<String>>(2)?,
                ))
            })
            .unwrap();
        rows.map(|row| row.unwrap()).collect()
    }
}

impl Drop for BrokerFixture {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn start_request(key: &str, argv: &[&str]) -> Value {
    json!({
        "operation": "worker.start",
        "image": "mcp-lab:local",
        "argv": argv,
        "idempotency_key": key,
    })
}

fn wait_for_state(fixture: &BrokerFixture, worker_id: &str, state: &str) -> Value {
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        let status = fixture.call(&json!({ "operation": "worker.status", "worker_id": worker_id }));
        assert_eq!(status["ok"], json!(true), "status call failed: {status}");
        if status["result"]["state"] == json!(state) {
            return status;
        }
        assert!(
            Instant::now() < deadline,
            "worker never reached {state}: {status}"
        );
        std::thread::sleep(Duration::from_millis(50));
    }
}

#[test]
fn dispatch_admits_spawns_and_audits_terminal_outcome() {
    let fixture = BrokerFixture::spawn("1");
    let health = fixture.call(&json!({ "operation": "health" }));
    assert_eq!(health["ok"], json!(true));
    assert_eq!(health["result"]["status"], json!("ok"));

    let started = fixture.call(&start_request("e2e-dispatch", &["sh", "-c", "echo e2e-ok"]));
    assert_eq!(
        started["ok"],
        json!(true),
        "worker.start refused: {started}"
    );
    let worker_id = started["result"]["worker_id"].as_str().unwrap().to_string();
    assert_eq!(started["result"]["state"], json!("running"));

    let done = wait_for_state(&fixture, &worker_id, "done");
    assert_eq!(done["result"]["exit_code"], json!(0));
    let result = fixture.call(&json!({ "operation": "worker.result", "worker_id": worker_id }));
    assert_eq!(
        result["result"]["stdout"].as_str().unwrap().trim(),
        "e2e-ok"
    );

    let rows = fixture.audit_rows();
    assert!(
        rows.contains(&("worker.start".to_string(), "ok".to_string(), None)),
        "audit missing worker.start ok row: {rows:?}"
    );
}

#[test]
fn cancellation_mid_run_is_terminal_and_frees_the_slot() {
    let fixture = BrokerFixture::spawn("1");
    let started = fixture.call(&start_request("e2e-cancel", &["sh", "-c", "sleep 30"]));
    assert_eq!(started["ok"], json!(true));
    let worker_id = started["result"]["worker_id"].as_str().unwrap().to_string();

    let cancel = fixture.call(&json!({ "operation": "worker.cancel", "worker_id": worker_id }));
    assert_eq!(cancel["ok"], json!(true));
    assert_eq!(cancel["result"]["state"], json!("cancelled"));

    // Terminal mark survives the still-running child (reaper has not fired).
    std::thread::sleep(Duration::from_millis(300));
    let status = fixture.call(&json!({ "operation": "worker.status", "worker_id": worker_id }));
    assert_eq!(status["result"]["state"], json!("cancelled"));

    // The cancelled worker no longer counts against the single-slot budget.
    let next = fixture.call(&start_request("e2e-after-cancel", &["sh", "-c", "true"]));
    assert_eq!(
        next["ok"],
        json!(true),
        "slot not freed after cancel: {next}"
    );

    let rows = fixture.audit_rows();
    assert!(
        rows.contains(&("worker.cancel".to_string(), "ok".to_string(), None)),
        "audit missing worker.cancel ok row: {rows:?}"
    );
}

#[test]
fn second_admission_beyond_budget_returns_canonical_envelope() {
    let fixture = BrokerFixture::spawn("1");
    let first = fixture.call(&start_request("e2e-budget-a", &["sh", "-c", "sleep 30"]));
    assert_eq!(first["ok"], json!(true));

    let second = fixture.call(&start_request("e2e-budget-b", &["sh", "-c", "true"]));
    assert_eq!(
        second,
        json!({
            "ok": false,
            "error": { "code": "error", "message": "admission: worker budget exhausted" }
        }),
        "unexpected refusal envelope: {second}"
    );

    let rows = fixture.audit_rows();
    assert!(
        rows.iter().any(|(op, outcome, detail)| op == "worker.start"
            && outcome == "error"
            && detail
                .as_deref()
                .is_some_and(|d| d.contains("worker budget exhausted"))),
        "audit missing denied worker.start row: {rows:?}"
    );
    assert_eq!(
        rows.iter()
            .filter(|(op, outcome, _)| op == "worker.start" && outcome == "ok")
            .count(),
        1,
        "admission count drifted: {rows:?}"
    );
}
