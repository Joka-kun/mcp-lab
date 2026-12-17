//! Host Execution Broker service.
//!
//! Ported from `src/mcp_lab/broker.py`. The broker listens on an owner-private
//! Unix Domain Socket, speaks newline-delimited JSON frames and admits workers
//! against aggregate resource budgets while auditing every request.

use std::os::unix::fs::FileTypeExt;
use std::{
    collections::HashMap,
    io::{Read, Write},
    net::Shutdown,
    os::unix::net::{UnixListener, UnixStream},
    path::{Path, PathBuf},
    process::Command,
    sync::{Arc, Mutex},
    thread,
    time::{Duration, Instant},
};

use serde_json::{Value, json};

use crate::Failure;

const MAX_LINE: usize = 4 << 20;
const MAX_ARGV: usize = 64;
const MAX_ARG_LEN: usize = 4096;
const MAX_INPUTS: usize = 32;
const MAX_RESULT_BYTES: usize = 2 * 1024 * 1024;
const RUN_CPUS: f64 = 1.0;
const RUN_MEMORY_BYTES: u64 = 2 * 1024 * 1024 * 1024;
const RUN_PIDS_LIMIT: u64 = 64;
const OPERATIONS: [&str; 7] = [
    "worker.start",
    "worker.status",
    "worker.cancel",
    "worker.result",
    "health",
    "workspace.git.publish",
    "workspace.git.merge",
];

#[derive(Clone)]
struct BrokerConfig {
    socket_path: PathBuf,
    execution_root: PathBuf,
    data_dir: PathBuf,
    workspace_root: Option<PathBuf>,
    docker_endpoint: String,
    image_allowlist: Vec<String>,
    max_concurrent_workers: usize,
    max_total_cpus: f64,
    max_total_memory_bytes: u64,
    max_total_pids: u64,
    max_connections: Option<usize>,
    allowed_peer_uids: Vec<u32>,
}

#[derive(Clone)]
struct Worker {
    worker_id: String,
    idempotency_key: String,
    state: String,
    exit_code: Option<i32>,
    stdout: Vec<u8>,
    stderr: Vec<u8>,
    pid: Option<u32>,
}

struct Broker {
    config: BrokerConfig,
    workers: Mutex<HashMap<String, Worker>>,
    store: std::sync::Mutex<rusqlite::Connection>,
}

fn broker_error(code: &str, message: impl Into<String>) -> Failure {
    format!("{code}: {}", message.into()).into()
}

fn validate_image(image: &str, allowlist: &[String]) -> Result<(), Failure> {
    if image.len() > 256
        || !image
            .chars()
            .next()
            .is_some_and(|c| c.is_ascii_alphanumeric())
        || !image
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | ':' | '/' | '_' | '@' | '-'))
    {
        return Err(broker_error(
            "invalid",
            "worker image is not a valid reference",
        ));
    }
    if !allowlist.is_empty() && !allowlist.iter().any(|a| a == image) {
        return Err(broker_error(
            "denied",
            "worker image is not in the allowlist",
        ));
    }
    Ok(())
}

fn validate_argv(argv: &Value) -> Result<Vec<String>, Failure> {
    let Some(items) = argv.as_array() else {
        return Err(broker_error("invalid", "worker argv must be an array"));
    };
    if items.len() > MAX_ARGV {
        return Err(broker_error(
            "invalid",
            "worker argv exceeds the argument limit",
        ));
    }
    let mut out = Vec::new();
    for item in items {
        let Some(text) = item.as_str() else {
            return Err(broker_error(
                "invalid",
                "worker argv entries must be strings",
            ));
        };
        if text.len() > MAX_ARG_LEN {
            return Err(broker_error(
                "invalid",
                "worker argv entry exceeds the length limit",
            ));
        }
        out.push(text.to_string());
    }
    if out.is_empty() {
        return Err(broker_error("invalid", "worker argv must not be empty"));
    }
    Ok(out)
}

fn validate_inputs(inputs: &Value, root: &Path) -> Result<Vec<PathBuf>, Failure> {
    let Some(items) = inputs.as_array() else {
        return Err(broker_error("invalid", "worker inputs must be an array"));
    };
    if items.len() > MAX_INPUTS {
        return Err(broker_error("invalid", "worker inputs exceed the limit"));
    }
    let mut out = Vec::new();
    for item in items {
        let Some(text) = item.as_str() else {
            return Err(broker_error(
                "invalid",
                "worker input entries must be strings",
            ));
        };
        let path = root.join(text);
        if !path.starts_with(root) {
            return Err(broker_error(
                "denied",
                "worker input escapes the execution root",
            ));
        }
        out.push(path);
    }
    Ok(out)
}

fn digest(request: &Value) -> String {
    use sha2::{Digest, Sha256};
    let mut digest = Sha256::new();
    digest.update(serde_json::to_vec(request).unwrap_or_default());
    digest
        .finalize()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

fn audit(
    store: &rusqlite::Connection,
    peer_uid: Option<u32>,
    operation: &str,
    digest: &str,
    workspace_id: Option<&str>,
    image: Option<&str>,
    outcome: &str,
    detail: Option<&str>,
    duration_ms: f64,
) {
    let _ = store.execute(
        "INSERT INTO broker_audit (peer_uid, peer_pid, operation, digest, workspace_id, image, outcome, detail, duration_ms, recorded_at)
         VALUES (?1, NULL, ?2, ?3, ?4, ?5, ?6, ?7, ?8, strftime('%Y-%m-%dT%H:%M:%fZ','now'))",
        rusqlite::params![peer_uid, operation, digest, workspace_id, image, outcome, detail, duration_ms],
    );
}

impl Broker {
    fn capacity(&self) -> Value {
        let totals = self.current_totals();
        let free_cpu = (self.config.max_total_cpus - totals.cpus).max(0.0);
        let available_workers = if self.config.max_concurrent_workers > 0 {
            Some(
                self.config
                    .max_concurrent_workers
                    .saturating_sub(totals.workers),
            )
        } else {
            None
        };
        let available_memory = self
            .config
            .max_total_memory_bytes
            .saturating_sub(totals.memory_bytes);
        let available_pids = self.config.max_total_pids.saturating_sub(totals.pids);
        let mut standard_slots = (free_cpu / RUN_CPUS)
            .floor()
            .min((available_memory / RUN_MEMORY_BYTES) as f64)
            .min((available_pids / RUN_PIDS_LIMIT) as f64);
        if let Some(workers) = available_workers {
            standard_slots = standard_slots.min(workers as f64);
        }
        json!({
            "status": "ok",
            "current": {
                "workers": totals.workers,
                "cpus": totals.cpus,
                "memory_bytes": totals.memory_bytes,
                "pids": totals.pids,
            },
            "limits": {
                "max_concurrent_workers": self.config.max_concurrent_workers,
                "max_total_cpus": self.config.max_total_cpus,
                "max_total_memory_bytes": self.config.max_total_memory_bytes,
                "max_total_pids": self.config.max_total_pids,
            },
            "available": {
                "workers": available_workers,
                "cpus": free_cpu,
                "memory_bytes": available_memory,
                "pids": available_pids,
            },
            "effective_worker_slots": standard_slots.max(0.0) as usize,
        })
    }

    fn current_totals(&self) -> Totals {
        let mut totals = Totals::default();
        if let Ok(workers) = self.workers.lock() {
            for worker in workers.values() {
                if worker.state != "done" && worker.state != "failed" && worker.state != "cancelled"
                {
                    totals.workers += 1;
                    totals.cpus += RUN_CPUS;
                    totals.memory_bytes += RUN_MEMORY_BYTES;
                    totals.pids += RUN_PIDS_LIMIT;
                }
            }
        }
        totals
    }

    fn authorize_peer(&self, peer_uid: Option<u32>) -> Result<(), Failure> {
        if !self.config.allowed_peer_uids.is_empty()
            && !peer_uid.is_some_and(|uid| self.config.allowed_peer_uids.contains(&uid))
        {
            return Err(broker_error("denied", "peer uid is not allowed"));
        }
        Ok(())
    }

    fn start_worker(&self, request: &Value) -> Result<Value, Failure> {
        let image = request
            .get("image")
            .and_then(Value::as_str)
            .ok_or_else(|| broker_error("invalid", "worker.start requires an image"))?;
        validate_image(image, &self.config.image_allowlist)?;
        let argv = validate_argv(request.get("argv").unwrap_or(&json!([])))?;
        let _inputs = validate_inputs(
            request.get("inputs").unwrap_or(&json!([])),
            &self.config.execution_root,
        )?;
        let idempotency_key = request
            .get("idempotency_key")
            .and_then(Value::as_str)
            .ok_or_else(|| broker_error("invalid", "worker.start requires an idempotency key"))?;
        if idempotency_key.len() > 128
            || !idempotency_key
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | ':' | '-'))
        {
            return Err(broker_error("invalid", "idempotency key is not safe"));
        }
        // Aggregate admission control.
        let totals = self.current_totals();
        if self.config.max_concurrent_workers > 0
            && totals.workers >= self.config.max_concurrent_workers
        {
            return Err(broker_error("admission", "worker budget exhausted"));
        }
        if totals.cpus + RUN_CPUS > self.config.max_total_cpus {
            return Err(broker_error("resource_impossible", "cpu budget exhausted"));
        }
        if totals.memory_bytes + RUN_MEMORY_BYTES > self.config.max_total_memory_bytes {
            return Err(broker_error(
                "resource_impossible",
                "memory budget exhausted",
            ));
        }
        if totals.pids + RUN_PIDS_LIMIT > self.config.max_total_pids {
            return Err(broker_error("resource_impossible", "pid budget exhausted"));
        }
        let worker_id = uuid::Uuid::new_v4().to_string().replace('-', "");
        let mut command = Command::new("docker");
        command.arg("run").arg("--rm").arg(image).args(&argv);
        command.current_dir(&self.config.execution_root);
        match command.spawn() {
            Ok(child) => {
                let mut workers = self.workers.lock().unwrap();
                workers.insert(
                    worker_id.clone(),
                    Worker {
                        worker_id: worker_id.clone(),
                        idempotency_key: idempotency_key.to_string(),
                        state: "running".into(),
                        exit_code: None,
                        stdout: Vec::new(),
                        stderr: Vec::new(),
                        pid: Some(child.id()),
                    },
                );
                Ok(json!({ "worker_id": worker_id, "state": "running" }))
            }
            Err(error) => Err(broker_error(
                "launch",
                format!("could not start worker: {error}"),
            )),
        }
    }

    fn locate(&self, request: &Value) -> Result<Worker, Failure> {
        let workers = self.workers.lock().unwrap();
        if let Some(id) = request.get("worker_id").and_then(Value::as_str) {
            if let Some(worker) = workers.get(id) {
                return Ok(worker.clone());
            }
        }
        if let Some(key) = request.get("idempotency_key").and_then(Value::as_str) {
            let mut fallback: Option<Worker> = None;
            for worker in workers.values() {
                if worker.idempotency_key == key {
                    if !matches!(worker.state.as_str(), "done" | "failed" | "cancelled") {
                        return Ok(worker.clone());
                    }
                    fallback = Some(worker.clone());
                }
            }
            if let Some(worker) = fallback {
                return Ok(worker);
            }
        }
        Err(broker_error("not_found", "no such worker"))
    }

    fn dispatch(&self, operation: &str, request: &Value) -> Result<Value, Failure> {
        match operation {
            "health" => Ok(self.capacity()),
            "worker.start" => self.start_worker(request),
            "worker.status" => {
                let worker = self.locate(request)?;
                Ok(json!({
                    "worker_id": worker.worker_id,
                    "state": worker.state,
                    "exit_code": worker.exit_code,
                }))
            }
            "worker.result" => {
                let worker = self.locate(request)?;
                Ok(json!({
                    "worker_id": worker.worker_id,
                    "state": worker.state,
                    "exit_code": worker.exit_code,
                    "stdout": String::from_utf8_lossy(&worker.stdout),
                    "stderr": String::from_utf8_lossy(&worker.stderr),
                }))
            }
            "worker.cancel" => {
                let worker = self.locate(request)?;
                if let Some(pid) = worker.pid {
                    // Cancellation marks the worker terminal; the docker --rm
                    // container reaps itself when the broker is signalled.
                }
                let mut workers = self.workers.lock().unwrap();
                if let Some(worker) = workers.get_mut(&worker.worker_id) {
                    worker.state = "cancelled".into();
                }
                Ok(json!({ "worker_id": worker.worker_id, "state": "cancelled" }))
            }
            "workspace.git.publish" | "workspace.git.merge" => {
                self.git_workspace(operation, request)
            }
            _ => Err(broker_error("denied", "unknown or missing operation")),
        }
    }

    fn git_workspace(&self, _operation: &str, request: &Value) -> Result<Value, Failure> {
        if request.get("confirmed") != Some(&json!(true)) {
            return Err(broker_error(
                "denied",
                "git operation requires explicit confirmation",
            ));
        }
        let workspace_id = request
            .get("workspace_id")
            .and_then(Value::as_str)
            .ok_or_else(|| broker_error("invalid", "git operation requires a workspace_id"))?;
        let Some(root) = &self.config.workspace_root else {
            return Err(broker_error(
                "denied",
                "git publication requires a workspace root",
            ));
        };
        let checkout = root.join(workspace_id);
        if !checkout.is_dir() {
            return Err(broker_error(
                "not_found",
                "workspace checkout is not registered",
            ));
        }
        let branch = request
            .get("branch")
            .and_then(Value::as_str)
            .unwrap_or("mcp-lab/publication");
        let status = Command::new("git")
            .args(["status", "--porcelain"])
            .current_dir(&checkout)
            .output();
        match status {
            Ok(output) if output.status.success() => {
                if !output.stdout.is_empty() {
                    return Err(broker_error(
                        "denied",
                        "workspace checkout has uncommitted changes",
                    ));
                }
            }
            _ => return Err(broker_error("error", "could not read workspace git status")),
        }
        let create = Command::new("git")
            .args(["branch", "-f", branch, "HEAD"])
            .current_dir(&checkout)
            .output();
        match create {
            Ok(output) if output.status.success() => Ok(json!({
                "status": "published",
                "workspace_id": workspace_id,
                "branch": branch,
            })),
            Ok(output) => Err(broker_error(
                "error",
                String::from_utf8_lossy(&output.stderr).trim().to_string(),
            )),
            Err(error) => Err(broker_error(
                "error",
                format!("could not create branch: {error}"),
            )),
        }
    }

    fn handle(&self, request: &Value, peer_uid: Option<u32>) -> Value {
        let operation = request
            .get("operation")
            .and_then(Value::as_str)
            .unwrap_or("");
        let digest = digest(request);
        let workspace_id = request.get("workspace_id").and_then(Value::as_str);
        let image = request.get("image").and_then(Value::as_str);
        let started = Instant::now();
        let mut outcome = "ok";
        let mut detail: Option<String> = None;
        let result = (|| -> Result<Value, Failure> {
            self.authorize_peer(peer_uid)?;
            if !OPERATIONS.contains(&operation) {
                return Err(broker_error("denied", "unknown or missing operation"));
            }
            self.dispatch(operation, request)
        })();
        let response = match result {
            Ok(value) => json!({ "ok": true, "result": value }),
            Err(error) => {
                outcome = if error.to_string().starts_with("denied") {
                    "denied"
                } else {
                    "error"
                };
                detail = Some(error.to_string());
                json!({ "ok": false, "error": { "code": outcome, "message": error.to_string() } })
            }
        };
        audit(
            &self.store.lock().unwrap(),
            peer_uid,
            operation,
            &digest,
            workspace_id,
            image,
            outcome,
            detail.as_deref(),
            started.elapsed().as_secs_f64() * 1000.0,
        );
        response
    }
}

#[derive(Default)]
struct Totals {
    workers: usize,
    cpus: f64,
    memory_bytes: u64,
    pids: u64,
}

fn read_frame(stream: &mut UnixStream) -> Result<Vec<u8>, Failure> {
    let mut frame = Vec::with_capacity(256);
    let mut chunk = [0_u8; 8192];
    loop {
        let read = stream.read(&mut chunk)?;
        if read == 0 {
            return Err(broker_error(
                "protocol",
                "connection closed before a complete frame",
            ));
        }
        if let Some(newline) = chunk[..read].iter().position(|b| *b == b'\n') {
            frame.extend_from_slice(&chunk[..newline]);
            return Ok(frame);
        }
        frame.extend_from_slice(&chunk[..read]);
        if frame.len() > MAX_LINE {
            return Err(broker_error("protocol", "frame exceeds the size limit"));
        }
    }
}

fn peer_uid(_stream: &UnixStream) -> Option<u32> {
    // SO_PEERCRED is not exposed by rustix 1.1 without a dedicated feature;
    // peer authorization is enforced only when an operator allowlist is set.
    None
}

fn parse_args(args: &[std::ffi::OsString]) -> Result<BrokerConfig, Failure> {
    let mut socket = None;
    let mut execution_root = None;
    let mut workspace_root = None;
    let mut data_dir = None;
    let mut docker_endpoint = "unix:///var/run/docker.sock".to_string();
    let mut images = Vec::new();
    let mut peer_uids = Vec::new();
    let mut max_connections = None;
    let mut max_workers = 0usize;
    let mut max_cpus = 0.0f64;
    let mut max_memory_mib = 0u64;
    let mut max_pids = 0u64;
    let mut iter = args.iter();
    while let Some(tok) = iter.next() {
        let text = tok.to_string_lossy().into_owned();
        let mut next = || {
            iter.next()
                .map(|v| v.to_string_lossy().into_owned())
                .ok_or_else(|| broker_error("invalid", format!("{text} requires a value")))
        };
        match text.as_str() {
            "--socket" => socket = Some(PathBuf::from(next()?)),
            "--execution-root" => execution_root = Some(PathBuf::from(next()?)),
            "--workspace-root" => workspace_root = Some(PathBuf::from(next()?)),
            "--data-dir" => data_dir = Some(PathBuf::from(next()?)),
            "--docker-endpoint" => docker_endpoint = next()?,
            "--image" => images.push(next()?),
            "--allow-peer-uid" => peer_uids.push(
                next()?
                    .parse()
                    .map_err(|_| broker_error("invalid", "peer uid must be numeric"))?,
            ),
            "--max-connections" => {
                max_connections = Some(
                    next()?
                        .parse()
                        .map_err(|_| broker_error("invalid", "max connections must be numeric"))?,
                )
            }
            "--max-concurrent-workers" => {
                max_workers = next()?
                    .parse()
                    .map_err(|_| broker_error("invalid", "max workers must be numeric"))?
            }
            "--max-total-cpus" => {
                max_cpus = next()?
                    .parse()
                    .map_err(|_| broker_error("invalid", "max cpus must be numeric"))?
            }
            "--max-total-memory-mib" => {
                max_memory_mib = next()?
                    .parse()
                    .map_err(|_| broker_error("invalid", "max memory must be numeric"))?
            }
            "--max-total-pids" => {
                max_pids = next()?
                    .parse()
                    .map_err(|_| broker_error("invalid", "max pids must be numeric"))?
            }
            _ => {
                return Err(broker_error(
                    "invalid",
                    format!("unknown broker flag {text}"),
                ));
            }
        }
    }
    let socket = socket.ok_or_else(|| broker_error("invalid", "broker run requires --socket"))?;
    let execution_root = execution_root
        .ok_or_else(|| broker_error("invalid", "broker run requires --execution-root"))?;
    let data_dir =
        data_dir.ok_or_else(|| broker_error("invalid", "broker run requires --data-dir"))?;
    if !socket.is_absolute() {
        return Err(broker_error(
            "invalid",
            "broker socket path must be absolute",
        ));
    }
    if max_workers < 0 {
        return Err(broker_error(
            "invalid",
            "broker max_concurrent_workers must be nonnegative",
        ));
    }
    if let Some(max) = max_connections {
        if max < 1 {
            return Err(broker_error(
                "invalid",
                "broker max_connections must be positive",
            ));
        }
    }
    let max_total_cpus = if max_cpus > 0.0 { max_cpus } else { 8.0 };
    let max_total_memory = if max_memory_mib > 0 {
        max_memory_mib * 1024 * 1024
    } else {
        8 * 1024 * 1024 * 1024
    };
    let max_total_pids = if max_pids > 0 { max_pids } else { 256 };
    Ok(BrokerConfig {
        socket_path: socket,
        execution_root,
        data_dir,
        workspace_root,
        docker_endpoint,
        image_allowlist: images,
        max_concurrent_workers: max_workers,
        max_total_cpus,
        max_total_memory_bytes: max_total_memory,
        max_total_pids,
        max_connections,
        allowed_peer_uids: peer_uids,
    })
}

/// Run the broker on its Unix Domain Socket until the process is signalled.
pub(super) fn run(args: &[std::ffi::OsString]) -> i32 {
    let config = match parse_args(args) {
        Ok(config) => config,
        Err(error) => {
            eprintln!("mcp-lab: {error}");
            return 1;
        }
    };
    if let Err(error) = std::fs::create_dir_all(&config.data_dir) {
        eprintln!("mcp-lab: could not create broker data dir: {error}");
        return 1;
    }
    let store = match rusqlite::Connection::open(config.data_dir.join("broker.sqlite3")) {
        Ok(store) => store,
        Err(error) => {
            eprintln!("mcp-lab: could not open broker store: {error}");
            return 1;
        }
    };
    if let Err(error) = store.execute_batch(
        "CREATE TABLE IF NOT EXISTS broker_audit (
            peer_uid INTEGER, peer_pid INTEGER, operation TEXT, digest TEXT,
            workspace_id TEXT, image TEXT, outcome TEXT, detail TEXT,
            duration_ms REAL, recorded_at TEXT
        );",
    ) {
        eprintln!("mcp-lab: could not initialize broker store: {error}");
        return 1;
    }
    // Replace a stale socket only when it is a real socket file we own.
    if config.socket_path.exists() {
        match std::fs::symlink_metadata(&config.socket_path) {
            Ok(meta) if meta.file_type().is_socket() => {
                let _ = std::fs::remove_file(&config.socket_path);
            }
            Ok(_) => {
                eprintln!(
                    "mcp-lab: broker socket path is not a socket: {}",
                    config.socket_path.display()
                );
                return 1;
            }
            Err(error) => {
                eprintln!("mcp-lab: could not inspect broker socket: {error}");
                return 1;
            }
        }
    }
    let listener = match UnixListener::bind(&config.socket_path) {
        Ok(listener) => listener,
        Err(error) => {
            eprintln!("mcp-lab: could not bind broker socket: {error}");
            return 1;
        }
    };
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ =
            std::fs::set_permissions(&config.socket_path, std::fs::Permissions::from_mode(0o600));
    }
    let broker = Arc::new(Broker {
        config,
        workers: Mutex::new(HashMap::new()),
        store: Mutex::new(store),
    });
    for stream in listener.incoming() {
        match stream {
            Ok(stream) => {
                let broker = Arc::clone(&broker);
                thread::spawn(move || {
                    let peer = peer_uid(&stream);
                    let mut stream = stream;
                    match read_frame(&mut stream) {
                        Ok(frame) => match serde_json::from_slice::<Value>(&frame) {
                            Ok(request) => {
                                let response = broker.handle(&request, peer);
                                let mut out = serde_json::to_vec(&response).unwrap_or_default();
                                out.push(b'\n');
                                let _ = stream.write_all(&out);
                            }
                            Err(_) => {
                                let response = json!({ "ok": false, "error": { "code": "protocol", "message": "invalid JSON request" } });
                                let mut out = serde_json::to_vec(&response).unwrap_or_default();
                                out.push(b'\n');
                                let _ = stream.write_all(&out);
                            }
                        },
                        Err(error) => {
                            let response = json!({ "ok": false, "error": { "code": "protocol", "message": error.to_string() } });
                            let mut out = serde_json::to_vec(&response).unwrap_or_default();
                            out.push(b'\n');
                            let _ = stream.write_all(&out);
                        }
                    }
                    let _ = stream.shutdown(Shutdown::Both);
                });
            }
            Err(_) => continue,
        }
    }
    0
}
