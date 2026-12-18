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
        Self::spawn_with_backend(max_concurrent_workers, false)
    }

    fn spawn_with_backend(max_concurrent_workers: &str, real_docker: bool) -> Self {
        Self::spawn_with_limits(max_concurrent_workers, real_docker, "0")
    }

    fn spawn_with_limits(
        max_concurrent_workers: &str,
        real_docker: bool,
        max_connections: &str,
    ) -> Self {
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
        // Test double enforces the launch contract before executing the fixture.
        let docker = bin.join("docker");
        std::fs::write(
            &docker,
            "#!/bin/sh\nif [ \"$1\" = kill ]; then\n  [ \"$2\" = --signal=KILL ] || exit 78\n  case \"$3\" in mcp-lab-worker-*) ;; *) exit 78 ;; esac\n  [ ! -f deny-kill ] || exit 1\n  read -r pid < \"$3.pid\" || exit 1\n  if [ -f hold-kill ]; then\n    touch kill-started\n    while [ -f hold-kill ]; do sleep 0.02; done\n  fi\n  kill -KILL \"$pid\" || exit 1\n  rm -f \"$3.pid\"\n  exit 0\nfi\nfor expected in run --rm --pull=never --network=none --cap-drop=ALL --security-opt=no-new-privileges; do\n  [ \"$1\" = \"$expected\" ] || exit 78\n  shift\ndone\ncase \"$1\" in --env=MCP_LAB_ATTEMPT_DIR=*) shift ;; *) exit 78 ;; esac\nfor expected in --cpus=1 --memory=2147483648 --pids-limit=64 --user=65532:65532; do\n  [ \"$1\" = \"$expected\" ] || exit 78\n  shift\ndone\ncase \"$1\" in --name=mcp-lab-worker-*) name=${1#--name=} ;; *) exit 78 ;; esac\nshift\ncase \"$1\" in --mount=type=bind,src=*,dst=/attempt,readonly) shift ;; esac\n[ \"$1\" = mcp-lab:local ] || exit 78\nshift\nprintf '%s\\n' \"$$\" > \"$name.tmp\"\nmv \"$name.tmp\" \"$name.pid\"\nexec \"$@\"\n",
        )
        .unwrap();
        std::fs::set_permissions(&docker, std::fs::Permissions::from_mode(0o755)).unwrap();
        let image = if real_docker {
            "alpine:3.20"
        } else {
            "mcp-lab:local"
        };
        let path = if real_docker {
            "/usr/bin:/bin".to_string()
        } else {
            format!("{}:/usr/bin:/bin", bin.display())
        };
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
                "--max-connections",
                max_connections,
                "--image",
                image,
            ])
            .env("MCP_LAB_EXECUTION_MODE", "broker")
            .env("MCP_LAB_ROOT", root.display().to_string())
            .env("PATH", path)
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
        let mut frame = serde_json::to_vec(request).unwrap();
        frame.push(b'\n');
        self.call_frame(&frame)
    }

    fn call_frame(&self, frame: &[u8]) -> Value {
        let mut stream = UnixStream::connect(&self.socket).unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(5)))
            .unwrap();
        stream.write_all(frame).unwrap();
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
fn broker_rejects_ambiguous_json_before_dispatch() {
    let fixture = BrokerFixture::spawn("1");
    for frame in [
        r#"{"operation":"health","operation":"health"}"#,
        r#"{"operation":"health","extra":{"key":1,"key":2}}"#,
        r#"{"operation":"health","operation":"worker.start"}"#,
    ] {
        let response = fixture.call_frame(format!("{frame}\n").as_bytes());
        assert_eq!(
            response,
            json!({"ok":false,"error":{"code":"protocol","message":"invalid JSON request"}})
        );
    }
    assert!(
        fixture.audit_rows().is_empty(),
        "ambiguous request reached dispatch"
    );
    assert_eq!(fixture.call(&json!({"operation":"health"}))["ok"], true);
    assert_eq!(fixture.audit_rows().len(), 1);
}

#[test]
fn connection_budget_one_allows_worker_start() {
    let fixture = BrokerFixture::spawn_with_limits("1", false, "1");
    let started = fixture.call(&start_request("one-connection", &["sh", "-c", "true"]));
    assert_eq!(started["ok"], json!(true), "{started}");
    let id = started["result"]["worker_id"].as_str().unwrap();
    wait_for_state(&fixture, id, "done");
}

#[test]
fn connection_budget_rejects_idle_excess_and_recovers() {
    let fixture = BrokerFixture::spawn_with_limits("1", false, "1");
    let mut held = UnixStream::connect(&fixture.socket).unwrap();
    held.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
    held.write_all(b"{").unwrap();

    let mut excess = UnixStream::connect(&fixture.socket).unwrap();
    excess
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();
    let mut response = Vec::new();
    excess.read_to_end(&mut response).unwrap();
    let rejected: Value = serde_json::from_slice(&response).unwrap();
    assert_eq!(rejected["ok"], json!(false), "{rejected}");
    assert_eq!(rejected["error"]["code"], json!("admission"));

    held.write_all(b"\"operation\":\"health\"}\n").unwrap();
    response.clear();
    held.read_to_end(&mut response).unwrap();
    let admitted: Value = serde_json::from_slice(&response).unwrap();
    assert_eq!(admitted["ok"], json!(true), "{admitted}");
    assert_eq!(
        fixture.call(&json!({"operation":"health"}))["ok"],
        json!(true)
    );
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

fn verify_output_ceiling(fixture: &BrokerFixture, image: &str) {
    // At the exact limit, a successful command must remain successful.
    // One byte over either pipe must instead fail closed, retaining the
    // other pipe and the real exit status. NUL exercises JSON escaping.
    for (key, script, state, out_len, err_len) in [
        (
            "exact",
            "head -c 262144 /dev/zero; printf ok >&2",
            "done",
            262144,
            2,
        ),
        (
            "stdout",
            "head -c 262145 /dev/zero; printf ok >&2",
            "failed",
            262144,
            2,
        ),
        (
            "stderr",
            "printf ok; head -c 262145 /dev/zero >&2",
            "failed",
            2,
            262144,
        ),
        (
            "both",
            "head -c 524288 /dev/zero; head -c 524288 /dev/zero >&2",
            "failed",
            262144,
            262144,
        ),
    ] {
        let mut request = start_request(key, &["sh", "-ec", script]);
        request["image"] = json!(image);
        let started = fixture.call(&request);
        assert_eq!(started["ok"], true, "{started}");
        let id = started["result"]["worker_id"].as_str().unwrap();
        let terminal = wait_for_state(fixture, id, state);
        assert_eq!(terminal["result"]["exit_code"], 0);
        let result = fixture.call(&json!({"operation":"worker.result","worker_id":id}));
        assert_eq!(result["ok"], true);
        let body = &result["result"];
        assert_eq!(body["state"], state);
        assert_eq!(body["exit_code"], 0);
        assert_eq!(
            body["output_truncated"].as_bool().unwrap_or(false),
            state == "failed"
        );
        for (lane, length) in [("stdout", out_len), ("stderr", err_len)] {
            let bytes = body[lane].as_str().unwrap().as_bytes();
            assert_eq!(bytes.len(), length);
            if length == 2 {
                assert_eq!(bytes, b"ok");
            } else {
                assert!(bytes.iter().all(|&b| b == 0));
            }
        }
        assert!(serde_json::to_vec(&result).unwrap().len() < 4 << 20);
        let health = fixture.call(&json!({"operation":"health"}));
        assert_eq!(health["result"]["current"]["workers"], 0);
        if state == "done" {
            let retry = fixture.call(&request);
            assert_eq!(retry["result"]["duplicate"], true);
            assert_eq!(retry["result"]["worker_id"], id);
            assert_eq!(retry["result"]["stdout"], body["stdout"]);
            assert_ne!(retry["result"]["output_truncated"], true);
        }
    }
}

#[test]
fn output_ceiling_is_enforced_over_broker_socket() {
    verify_output_ceiling(&BrokerFixture::spawn("1"), "mcp-lab:local");
}

#[test]
#[ignore = "requires local Docker and Alpine 3.20"]
fn real_docker_output_ceiling_is_enforced_over_broker_socket() {
    verify_output_ceiling(&BrokerFixture::spawn_with_backend("1", true), "alpine:3.20");
}

// Run explicitly on a Docker host with a locally available Alpine image and cgroup v2.
#[test]
#[ignore = "requires local Docker, Alpine 3.20 and cgroup v2"]
fn real_docker_worker_enforces_resource_and_network_policy() {
    let fixture = BrokerFixture::spawn_with_backend("1", true);
    let mut request = start_request(
        "e2e-real-isolation",
        &[
            "sh",
            "-ec",
            "cat /sys/fs/cgroup/cpu.max /sys/fs/cgroup/memory.max /sys/fs/cgroup/pids.max; id -u; grep '^CapEff:' /proc/self/status; grep '^NoNewPrivs:' /proc/self/status; ls /sys/class/net",
        ],
    );
    request["image"] = json!("alpine:3.20");
    let started = fixture.call(&request);
    assert_eq!(started["ok"], json!(true), "{started}");
    let id = started["result"]["worker_id"].as_str().unwrap();
    let done = wait_for_state(&fixture, id, "done");
    assert_eq!(done["result"]["exit_code"], json!(0));
    let result = fixture.call(&json!({"operation":"worker.result","worker_id":id}));
    let lines: Vec<_> = result["result"]["stdout"]
        .as_str()
        .unwrap()
        .lines()
        .collect();
    let cpu: Vec<u64> = lines[0]
        .split_whitespace()
        .map(|v| v.parse().unwrap())
        .collect();
    assert_eq!(cpu.len(), 2);
    assert!(cpu[0] > 0);
    assert_eq!(cpu[0], cpu[1], "expected one CPU");
    assert_eq!(&lines[1..4], &["2147483648", "64", "65532"]);
    assert_eq!(lines[4].split_whitespace().last(), Some("0000000000000000"));
    assert_eq!(lines[5].split_whitespace().last(), Some("1"));
    assert_eq!(&lines[6..], &["lo"]);
}

fn wait_until(mut predicate: impl FnMut() -> bool) {
    let deadline = Instant::now() + Duration::from_secs(8);
    while !predicate() {
        assert!(Instant::now() < deadline, "condition did not become true");
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[test]
fn cancellation_mid_run_is_terminal_and_frees_the_slot() {
    let fixture = BrokerFixture::spawn("1");
    let request = start_request("e2e-cancel", &["sh", "-c", "exec sleep 30"]);
    let started = fixture.call(&request);
    assert_eq!(started["ok"], true, "{started}");
    let worker_id = started["result"]["worker_id"].as_str().unwrap();
    let exec = fixture._tmp.path().join("exec");
    let pid_file = exec.join(format!("mcp-lab-worker-{worker_id}.pid"));
    wait_until(|| pid_file.exists());
    let cancel_request = json!({"operation":"worker.cancel","worker_id":worker_id});

    // A daemon refusal must not report success or release the reservation.
    std::fs::write(exec.join("deny-kill"), []).unwrap();
    assert_eq!(fixture.call(&cancel_request)["ok"], false);
    assert_eq!(
        fixture.call(&json!({"operation":"worker.status","worker_id":worker_id}))["result"]["state"],
        "running"
    );
    assert_eq!(
        fixture.call(&json!({"operation":"health"}))["result"]["current"]["workers"],
        1
    );
    std::fs::remove_file(exec.join("deny-kill")).unwrap();

    // Hold the stop request in the fake daemon and inspect concurrent requests.
    std::fs::write(exec.join("hold-kill"), []).unwrap();
    std::thread::scope(|scope| {
        let cancel = scope.spawn(|| fixture.call(&cancel_request));
        wait_until(|| exec.join("kill-started").exists());
        assert_eq!(
            fixture.call(&json!({"operation":"worker.status","worker_id":worker_id}))["result"]["state"],
            "cancelling"
        );
        assert_eq!(
            fixture.call(&json!({"operation":"health"}))["result"]["current"]["workers"],
            1
        );
        assert_eq!(
            fixture.call(&start_request("e2e-early", &["sh", "-c", "true"]))["ok"],
            false
        );
        let duplicate = fixture.call(&request);
        assert_eq!(duplicate["result"]["worker_id"], worker_id);
        assert_eq!(duplicate["result"]["duplicate"], true);
        std::fs::remove_file(exec.join("hold-kill")).unwrap();
        let reply = cancel.join().unwrap();
        assert_eq!(reply["ok"], true, "{reply}");
    });
    wait_for_state(&fixture, worker_id, "cancelled");
    assert!(!pid_file.exists());
    assert_eq!(
        fixture.call(&json!({"operation":"health"}))["result"]["current"]["workers"],
        0
    );
    assert_eq!(
        fixture.call(&cancel_request)["result"]["state"],
        "cancelled"
    );
    let next = fixture.call(&start_request("e2e-after-cancel", &["sh", "-c", "true"]));
    assert_eq!(next["ok"], true, "{next}");
    assert!(
        fixture
            .audit_rows()
            .contains(&("worker.cancel".to_string(), "ok".to_string(), None))
    );
}

#[test]
#[ignore = "requires local Docker, Alpine 3.20 and cgroup v2"]
fn real_docker_cancellation_terminates_and_removes_container() {
    let fixture = BrokerFixture::spawn_with_backend("1", true);
    let mut request = start_request("real-cancel", &["sh", "-c", "exec sleep 30"]);
    request["image"] = json!("alpine:3.20");
    let started = fixture.call(&request);
    assert_eq!(started["ok"], true, "{started}");
    let id = started["result"]["worker_id"].as_str().unwrap();
    let name = format!("mcp-lab-worker-{id}");
    let inspect = || {
        Command::new("docker")
            .args([
                "inspect",
                "--type",
                "container",
                "--format",
                "{{.State.Running}}",
                &name,
            ])
            .output()
            .unwrap()
    };
    wait_until(|| {
        let result = inspect();
        result.status.success() && String::from_utf8_lossy(&result.stdout).trim() == "true"
    });
    let reply = fixture.call(&json!({"operation":"worker.cancel","worker_id":id}));
    assert_eq!(reply["ok"], true, "{reply}");
    wait_for_state(&fixture, id, "cancelled");
    wait_until(|| !inspect().status.success());
    assert_eq!(
        fixture.call(&json!({"operation":"health"}))["result"]["current"]["workers"],
        0
    );
    let result = fixture.call(&json!({"operation":"worker.result","worker_id":id}));
    assert_eq!(result["result"]["state"], "cancelled");
    assert_ne!(result["result"]["exit_code"], 0);
    let mut next = start_request("real-after-cancel", &["sh", "-c", "true"]);
    next["image"] = json!("alpine:3.20");
    let next = fixture.call(&next);
    assert_eq!(next["ok"], true, "{next}");
    wait_for_state(
        &fixture,
        next["result"]["worker_id"].as_str().unwrap(),
        "done",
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
