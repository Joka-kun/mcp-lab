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
    sync::{Arc, Mutex, mpsc},
    thread,
    time::{Duration, Instant},
};

use serde_json::{Value, json};

use crate::{Failure, fixture::is_lowercase_canonical_uuid, native_process};

const MAX_LINE: usize = 4 << 20;
const IPC_FRAME_TIMEOUT: Duration = Duration::from_secs(10);
const GIT_COMMAND_TIMEOUT: Duration = Duration::from_secs(30);
const GIT_OUTPUT_LIMIT: usize = 1 << 20;
const CONTROL_CONNECTION_RESERVE: u64 = 16;
// Worst-case JSON escaping of two retained streams fits the response frame.
const MAX_WORKER_STREAM: usize = 256 << 10;
const MAX_ARGV: usize = 64;
const MAX_ARG_LEN: usize = 4096;
const MAX_INPUTS: usize = 32;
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
    image_allowlist: Vec<String>,
    max_concurrent_workers: usize,
    max_total_cpus: f64,
    max_total_memory_bytes: u64,
    max_total_pids: u64,
    max_connections: usize,
    docker_endpoint: Option<String>,
    #[allow(dead_code)]
    staging_gid: Option<u32>,
    rootless_worker_user: Option<String>,
    rootless_worker_groups: Vec<u32>,
    #[cfg(test)]
    worker_bin: String,
    allowed_peer_uids: Vec<u32>,
}

#[derive(Clone)]
struct Worker {
    worker_id: String,
    idempotency_key: String,
    request_digest: String,
    state: String,
    exit_code: Option<i32>,
    stdout: Vec<u8>,
    stderr: Vec<u8>,
    output_truncated: bool,
    cancel_pending: bool,
}

impl Worker {
    fn public_state(&self) -> &str {
        if self.cancel_pending {
            "cancelling"
        } else {
            &self.state
        }
    }

    fn terminal(&self) -> bool {
        matches!(self.state.as_str(), "done" | "failed" | "cancelled")
    }
}

struct Broker {
    config: BrokerConfig,
    workers: Arc<Mutex<HashMap<String, Worker>>>,
    active_connections: std::sync::atomic::AtomicUsize,
    store: std::sync::Mutex<rusqlite::Connection>,
}

// Own a reservation from accept until the handler has finished. Dropping
// the handler (including a failed thread spawn) must release its slot.
struct ConnectionPermit(Arc<Broker>);

impl Drop for ConnectionPermit {
    fn drop(&mut self) {
        self.0
            .active_connections
            .fetch_sub(1, std::sync::atomic::Ordering::Relaxed);
    }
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
        let parts: Vec<_> = text.split('/').collect();
        if !matches!(parts.as_slice(),["runs",id,"input"|"pack"|"job"] if !id.is_empty() && id.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-'||b==b'_'))
            || root.as_os_str().as_encoded_bytes().contains(&b',')
        {
            return Err(broker_error(
                "denied",
                "worker input escapes the execution root",
            ));
        }
        out.push(path);
    }
    Ok(out)
}

/// Stage validated inputs into a per-worker attempt directory under the
/// execution root, mirroring Python's attempt_dir file passing. The worker
/// reads them via the `MCP_LAB_ATTEMPT_DIR` environment variable.
fn stage_inputs(
    execution_root: &Path,
    worker_id: &str,
    inputs: &[PathBuf],
) -> Result<PathBuf, Failure> {
    let attempt_dir = execution_root.join(".worker-attempts").join(worker_id);
    if inputs.is_empty() {
        return Ok(attempt_dir);
    }
    std::fs::create_dir_all(&attempt_dir)
        .map_err(|e| broker_error("launch", format!("could not stage worker inputs: {e}")))?;
    for input in inputs {
        // Preserve the relative layout under the execution root so collisions
        // between same-basename inputs cannot overwrite each other.
        let relative = input.strip_prefix(execution_root).unwrap_or(input);
        let dest = attempt_dir.join(relative);
        if let Some(parent) = dest.parent() {
            std::fs::create_dir_all(parent).map_err(|e| {
                broker_error("launch", format!("could not stage worker inputs: {e}"))
            })?;
        }
        use rustix::fs::{CWD, Mode, OFlags, ResolveFlags, openat2};
        let fd = openat2(
            CWD,
            input,
            OFlags::RDONLY | OFlags::CLOEXEC | OFlags::NONBLOCK,
            Mode::empty(),
            ResolveFlags::NO_SYMLINKS,
        )?;
        let mut source = std::fs::File::from(fd);
        let meta = source.metadata()?;
        if !meta.is_file() || meta.len() > 128 * 1024 * 1024 {
            return Err(broker_error("invalid", "invalid worker input"));
        }
        let mut dest = std::fs::File::create_new(dest)?;
        std::io::copy(&mut source, &mut dest)?;
    }
    Ok(attempt_dir)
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

#[allow(clippy::too_many_arguments)]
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

/// Git commands inherit the operator's targeted safe.directory exceptions
/// (GIT_CONFIG_COUNT / GIT_CONFIG_KEY_0 / GIT_CONFIG_VALUE_0) so workspace
/// repositories owned by another user resolve inside Core/Broker.
fn git_command() -> Command {
    let mut command = Command::new("git");
    command
        .env_clear()
        .env("PATH", "/usr/bin:/bin")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .env("GIT_CONFIG_GLOBAL", "/dev/null")
        .env("GIT_NO_REPLACE_OBJECTS", "1")
        .env("GIT_OPTIONAL_LOCKS", "0")
        .args([
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "--git-dir=.git",
            "--work-tree=.",
        ]);
    if std::env::var("GIT_CONFIG_KEY_0").as_deref() == Ok("safe.directory")
        && let Ok(value) = std::env::var("GIT_CONFIG_VALUE_0")
        && Path::new(&value).is_absolute()
        && !value.contains('*')
    {
        command
            .env("GIT_CONFIG_COUNT", "1")
            .env("GIT_CONFIG_KEY_0", "safe.directory")
            .env("GIT_CONFIG_VALUE_0", value);
    }
    command
}

fn capture_worker_stream(mut reader: impl Read) -> std::io::Result<(Vec<u8>, bool)> {
    let mut retained = Vec::new();
    (&mut reader)
        .take(MAX_WORKER_STREAM as u64)
        .read_to_end(&mut retained)?;
    let excess = std::io::copy(&mut reader, &mut std::io::sink())?;
    Ok((retained, excess != 0))
}

impl Broker {
    fn reserve_connection(self: &Arc<Self>) -> Option<ConnectionPermit> {
        use std::sync::atomic::Ordering;
        self.active_connections
            .try_update(Ordering::Relaxed, Ordering::Relaxed, |active| {
                if self.config.max_connections > 0 && active >= self.config.max_connections {
                    None
                } else {
                    active.checked_add(1)
                }
            })
            .ok()?;
        Some(ConnectionPermit(Arc::clone(self)))
    }

    fn capacity(&self) -> Value {
        let totals = Self::current_totals(&self.workers.lock().unwrap());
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

    fn current_totals(workers: &HashMap<String, Worker>) -> Totals {
        let mut totals = Totals::default();
        for worker in workers.values() {
            if worker.cancel_pending || !worker.terminal() {
                totals.workers += 1;
                totals.cpus += RUN_CPUS;
                totals.memory_bytes += RUN_MEMORY_BYTES;
                totals.pids += RUN_PIDS_LIMIT;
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

    fn worker_command(
        &self,
        worker_id: &str,
        image: &str,
        argv: &[String],
        attempt_dir: &Path,
    ) -> Command {
        // Host execution is available only in the unit-test binary.
        #[cfg(test)]
        if self.config.worker_bin != "docker" {
            let mut command = Command::new(&self.config.worker_bin);
            command.args(argv);
            return command;
        }
        let mut command = Command::new("docker");
        if let Some(endpoint) = &self.config.docker_endpoint {
            command.arg("--host").arg(endpoint);
        }
        command.args([
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
        ]);
        command.arg("--env=MCP_LAB_ATTEMPT_DIR=/attempt");
        command
            .arg(format!("--cpus={RUN_CPUS}"))
            .arg(format!("--memory={RUN_MEMORY_BYTES}"))
            .arg(format!("--pids-limit={RUN_PIDS_LIMIT}"))
            .arg(format!(
                "--user={}",
                self.config
                    .rootless_worker_user
                    .as_deref()
                    .unwrap_or("65532:65532")
            ))
            .arg(format!("--name=mcp-lab-worker-{worker_id}"));
        if attempt_dir.is_dir() {
            command.arg(format!(
                "--mount=type=bind,src={},dst=/attempt,readonly",
                attempt_dir.display()
            ));
        }
        for gid in &self.config.rootless_worker_groups {
            command.arg(format!("--group-add={gid}"));
        }
        command.arg(image).args(argv);
        command
    }

    fn start_worker(&self, request: &Value, request_digest: &str) -> Result<Value, Failure> {
        let image = request
            .get("image")
            .and_then(Value::as_str)
            .ok_or_else(|| broker_error("invalid", "worker.start requires an image"))?;
        validate_image(image, &self.config.image_allowlist)?;
        let argv = validate_argv(request.get("argv").unwrap_or(&json!([])))?;
        let inputs = validate_inputs(
            request.get("inputs").unwrap_or(&json!([])),
            &self.config.execution_root,
        )?;
        let idempotency_key = request
            .get("idempotency_key")
            .and_then(Value::as_str)
            .ok_or_else(|| broker_error("invalid", "worker.start requires an idempotency key"))?;
        if idempotency_key.is_empty()
            || idempotency_key.len() > 128
            || !idempotency_key
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | ':' | '-'))
        {
            return Err(broker_error("invalid", "idempotency key is not safe"));
        }
        // Keep lookup, admission, spawn and registration under the same lock.
        // The lock is never held while waiting for a worker to finish.
        let mut workers = self.workers.lock().unwrap();
        let previous = if let Some(worker) = workers
            .values()
            .find(|w| w.idempotency_key == idempotency_key)
        {
            if worker.request_digest != request_digest {
                return Err(broker_error(
                    "invalid",
                    "the idempotency key was already used for a different request",
                ));
            }
            match worker.public_state() {
                "running" | "cancelling" => {
                    return Ok(json!({
                        "worker_id": worker.worker_id,
                        "state": worker.public_state(),
                        "duplicate": true,
                    }));
                }
                "done" => {
                    return Ok(json!({
                        "worker_id": worker.worker_id,
                        "state": "done",
                        "duplicate": true,
                        "exit_code": worker.exit_code,
                        "stdout": String::from_utf8_lossy(&worker.stdout),
                        "stderr": String::from_utf8_lossy(&worker.stderr),
                    }));
                }
                // Explicit retry of a failed or cancelled attempt.
                _ => {}
            }
            Some(worker.worker_id.clone())
        } else {
            None
        };
        let totals = Self::current_totals(&workers);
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
        let attempt_dir = stage_inputs(&self.config.execution_root, &worker_id, &inputs)?;
        let mut command = self.worker_command(&worker_id, image, &argv, &attempt_dir);
        command.current_dir(&self.config.execution_root);
        command.env("MCP_LAB_ATTEMPT_DIR", &attempt_dir);
        command.stdout(std::process::Stdio::piped());
        command.stderr(std::process::Stdio::piped());
        match command.spawn() {
            Ok(mut child) => {
                // Replace a previous terminal retry only after a successful spawn.
                if let Some(previous) = previous {
                    workers.remove(&previous);
                }
                workers.insert(
                    worker_id.clone(),
                    Worker {
                        worker_id: worker_id.clone(),
                        idempotency_key: idempotency_key.to_string(),
                        request_digest: request_digest.to_string(),
                        state: "running".into(),
                        exit_code: None,
                        stdout: Vec::new(),
                        stderr: Vec::new(),
                        output_truncated: false,
                        cancel_pending: false,
                    },
                );
                drop(workers);
                let workers = Arc::clone(&self.workers);
                let reaper_id = worker_id.clone();
                let attempt_dir = attempt_dir.clone();
                thread::spawn(move || {
                    // Drain both pipes concurrently, including discarded bytes,
                    // so hitting the capture ceiling cannot deadlock the worker.
                    let stdout = child.stdout.take().expect("piped stdout");
                    let stderr = child.stderr.take().expect("piped stderr");
                    let (stdout, stderr) = thread::scope(|scope| {
                        let error = scope.spawn(|| capture_worker_stream(stderr));
                        (capture_worker_stream(stdout), error.join())
                    });
                    let status = child.wait();
                    let _ = std::fs::remove_dir_all(&attempt_dir);
                    let mut workers = workers.lock().unwrap();
                    let Some(worker) = workers.get_mut(&reaper_id) else {
                        return;
                    };
                    match (status, stdout, stderr) {
                        (Ok(status), Ok((stdout, out_limited)), Ok(Ok((stderr, err_limited)))) => {
                            worker.output_truncated = out_limited || err_limited;
                            worker.state = if worker.state == "cancelling" {
                                "cancelled"
                            } else if status.success() && !worker.output_truncated {
                                "done"
                            } else {
                                "failed"
                            }
                            .into();
                            worker.exit_code = status.code();
                            worker.stdout = stdout;
                            worker.stderr = stderr;
                        }
                        _ => {
                            worker.state = if worker.state == "cancelling" {
                                "cancelled"
                            } else {
                                "failed"
                            }
                            .into();
                        }
                    }
                });
                Ok(json!({ "worker_id": worker_id, "state": "running" }))
            }
            Err(error) => Err(broker_error(
                "launch",
                format!("could not start worker: {error}"),
            )),
        }
    }
    fn with_worker<T>(
        &self,
        request: &Value,
        project: impl FnOnce(&Worker) -> T,
    ) -> Result<T, Failure> {
        let workers = self.workers.lock().unwrap();
        if let Some(id) = request.get("worker_id").and_then(Value::as_str)
            && let Some(worker) = workers.get(id)
        {
            return Ok(project(worker));
        }
        if let Some(key) = request.get("idempotency_key").and_then(Value::as_str) {
            let mut fallback = None;
            for worker in workers.values() {
                if worker.idempotency_key == key {
                    if worker.cancel_pending || !worker.terminal() {
                        return Ok(project(worker));
                    }
                    fallback = Some(worker);
                }
            }
            if let Some(worker) = fallback {
                return Ok(project(worker));
            }
        }
        Err(broker_error("not_found", "no such worker"))
    }

    fn kill_worker_container(&self, worker_id: &str) -> Result<(), Failure> {
        // Only the internally generated name is sent to Docker. The test-only
        // host launcher has no container, and must not pretend to cancel one.
        #[cfg(test)]
        if self.config.worker_bin != "docker" {
            return Err(broker_error(
                "unavailable",
                "worker has no Docker container",
            ));
        }
        let mut command = Command::new("docker");
        if let Some(endpoint) = &self.config.docker_endpoint {
            command.arg("--host").arg(endpoint);
        }
        command
            .args(["kill", "--signal=KILL"])
            .arg(format!("mcp-lab-worker-{worker_id}"))
            .current_dir(&self.config.execution_root);
        let result = crate::native_process::bounded(
            &mut command,
            &[],
            std::time::Duration::from_secs(3),
            16 * 1024,
        );
        match result {
            Ok(output) if output.returncode == 0 => Ok(()),
            _ => Err(broker_error("unavailable", "container stop not confirmed")),
        }
    }

    fn cancel_worker(&self, request: &Value) -> Result<Value, Failure> {
        let id = self.with_worker(request, |worker| worker.worker_id.clone())?;
        {
            let mut workers = self.workers.lock().unwrap();
            let worker = workers
                .get_mut(&id)
                .ok_or_else(|| broker_error("not_found", "no such worker"))?;
            if worker.cancel_pending || worker.state == "cancelling" || worker.terminal() {
                return Ok(json!({"worker_id":id, "state":worker.public_state()}));
            }
            worker.cancel_pending = true;
        }
        // Never hold the worker map while invoking Docker. A pending stop keeps
        // its reservation and prevents an idempotent retry from replacing it.
        let result = self.kill_worker_container(&id);
        let mut workers = self.workers.lock().unwrap();
        let worker = workers
            .get_mut(&id)
            .ok_or_else(|| broker_error("not_found", "no such worker"))?;
        worker.cancel_pending = false;
        result?;
        // A successful kill is not enough to release resources: the reaper
        // must finish draining pipes and waiting for the launch process.
        worker.state = if worker.terminal() {
            "cancelled"
        } else {
            "cancelling"
        }
        .into();
        Ok(json!({"worker_id":id, "state":worker.public_state()}))
    }

    fn dispatch(
        &self,
        operation: &str,
        request: &Value,
        request_digest: &str,
    ) -> Result<Value, Failure> {
        match operation {
            "health" => Ok(self.capacity()),
            "worker.start" => self.start_worker(request, request_digest),
            "worker.status" => self.with_worker(request, |worker| {
                json!({
                    "worker_id": worker.worker_id,
                    "state": worker.public_state(),
                    "exit_code": worker.exit_code,
                })
            }),
            "worker.result" => {
                // Capture one snapshot; decode potentially large output after unlocking.
                let worker = self.with_worker(request, Clone::clone)?;
                let mut result = json!({
                    "worker_id": worker.worker_id,
                    "state": worker.public_state(),
                    "exit_code": worker.exit_code,
                    "stdout": String::from_utf8_lossy(&worker.stdout),
                    "stderr": String::from_utf8_lossy(&worker.stderr),
                });
                if worker.output_truncated {
                    result["output_truncated"] = json!(true);
                }
                Ok(result)
            }
            "worker.cancel" => self.cancel_worker(request),
            "workspace.git.publish" | "workspace.git.merge" => {
                self.git_workspace(operation, request)
            }
            _ => Err(broker_error("denied", "unknown or missing operation")),
        }
    }
    /// Git branch names must not be empty, start with `-` (option injection) or
    /// contain whitespace/control characters. The `--` separator in the publish
    /// command is defence in depth.
    fn valid_branch(name: &str) -> bool {
        !name.is_empty()
            && !name.starts_with('-')
            && !name
                .bytes()
                .any(|b| b.is_ascii_whitespace() || b.is_ascii_control())
    }
    fn git_workspace(&self, operation: &str, request: &Value) -> Result<Value, Failure> {
        if operation != "workspace.git.publish" {
            return Err(broker_error(
                "denied",
                "merge requires a reviewed integration",
            ));
        }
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
        if !is_lowercase_canonical_uuid(workspace_id) {
            return Err(broker_error(
                "invalid",
                "workspace_id is not a canonical lowercase UUID",
            ));
        }
        let Some(root) = &self.config.workspace_root else {
            return Err(broker_error(
                "denied",
                "git publication requires a workspace root",
            ));
        };
        let checkout = root.join(workspace_id);
        let git_dir = checkout.join(".git");
        if !git_dir.is_dir()
            || git_dir.canonicalize().ok().as_ref() != Some(&git_dir)
            || git_dir.join("commondir").try_exists()?
        {
            return Err(broker_error(
                "not_found",
                "workspace checkout is not registered",
            ));
        }
        let branch = match request.get("branch") {
            None => "mcp-lab/publication",
            Some(Value::String(name)) => name.as_str(),
            _ => return Err(broker_error("invalid", "expected a branch name")),
        };
        if !Self::valid_branch(branch) {
            return Err(broker_error("invalid", "branch name is not a safe git ref"));
        }
        let mut status_cmd = git_command();
        status_cmd
            .args(["status", "--porcelain"])
            .current_dir(&checkout);
        let status =
            native_process::bounded(&mut status_cmd, &[], GIT_COMMAND_TIMEOUT, GIT_OUTPUT_LIMIT);
        match status {
            Ok(output) if output.returncode == 0 => {
                if !output.stdout.is_empty() {
                    return Err(broker_error(
                        "denied",
                        "workspace checkout has uncommitted changes",
                    ));
                }
            }
            _ => return Err(broker_error("error", "could not read workspace git status")),
        }
        // Resolve once. A concurrent checkout cannot redirect publication.
        let mut resolve = git_command();
        resolve
            .args(["rev-parse", "--verify", "HEAD^{commit}"])
            .current_dir(&checkout);
        let head =
            native_process::bounded(&mut resolve, &[], GIT_COMMAND_TIMEOUT, GIT_OUTPUT_LIMIT)
                .map_err(|_| broker_error("error", "could not resolve publication commit"))?;
        let commit = head.stdout.trim();
        if head.returncode != 0
            || !crate::project_catalog::git_oid(commit)
            || request
                .get("base_commit")
                .is_some_and(|expected| expected.as_str() != Some(commit))
        {
            return Err(broker_error(
                "denied",
                "publication base does not match HEAD",
            ));
        }
        let mut create_cmd = git_command();
        create_cmd
            .args(["branch", "--no-track", "--", branch, commit])
            .current_dir(&checkout);
        let create =
            native_process::bounded(&mut create_cmd, &[], GIT_COMMAND_TIMEOUT, GIT_OUTPUT_LIMIT);
        match create {
            Ok(output) if output.returncode == 0 => Ok(json!({
                "status": "published",
                "commit": commit,
                "workspace_id": workspace_id,
                "branch": branch,
            })),
            Ok(output) => Err(broker_error("error", output.stderr.trim().to_string())),
            Err(error) => Err(broker_error(
                "error",
                format!("could not create branch: {error:?}"),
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
            self.dispatch(operation, request, &digest)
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

fn read_frame(
    mut read_chunk: impl FnMut(&mut [u8]) -> std::io::Result<usize>,
) -> Result<Vec<u8>, Failure> {
    let mut frame = Vec::with_capacity(256);
    let mut chunk = [0_u8; 8192];
    loop {
        let read = read_chunk(&mut chunk)?;
        if read == 0 {
            return Err(broker_error(
                "protocol",
                "connection closed before a complete frame",
            ));
        }
        let newline = chunk[..read].iter().position(|b| *b == b'\n');
        let count = newline.unwrap_or(read);
        if count > MAX_LINE - frame.len() {
            return Err(broker_error("protocol", "frame exceeds the size limit"));
        }
        frame.extend_from_slice(&chunk[..count]);
        if newline.is_some() {
            return Ok(frame);
        }
    }
}

fn read_socket_frame(stream: &mut UnixStream, timeout: Duration) -> Result<Vec<u8>, Failure> {
    let deadline = Instant::now() + timeout;
    read_frame(|chunk| {
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err(std::io::Error::new(
                std::io::ErrorKind::TimedOut,
                "frame deadline exceeded",
            ));
        }
        stream.set_read_timeout(Some(remaining))?;
        stream.read(chunk)
    })
}

fn connection_capacity(config: &BrokerConfig) -> usize {
    let worker_slots = (config.max_total_pids / RUN_PIDS_LIMIT).max(1);
    // Keep the existing soft fd limit; reserve descriptors for subprocesses.
    let fd_slots = rustix::process::getrlimit(rustix::process::Resource::Nofile)
        .current
        .map_or(worker_slots, |soft| soft.saturating_sub(128) / 32);
    let automatic = worker_slots
        .min(fd_slots)
        .saturating_add(CONTROL_CONNECTION_RESERVE);
    let capacity = if config.max_connections == 0 {
        automatic
    } else {
        (config.max_connections as u64).min(fd_slots.saturating_add(CONTROL_CONNECTION_RESERVE))
    };
    usize::try_from(capacity).unwrap_or(usize::MAX)
}

#[cfg(target_os = "linux")]
fn peer_uid(stream: &UnixStream) -> Option<u32> {
    rustix::net::sockopt::socket_peercred(stream)
        .ok()
        .map(|credentials| credentials.uid.as_raw())
}

#[cfg(not(target_os = "linux"))]
fn peer_uid(_stream: &UnixStream) -> Option<u32> {
    // An unsupported credential mechanism must never authorize an allowlisted peer.
    None
}

fn parse_args(args: &[std::ffi::OsString]) -> Result<BrokerConfig, Failure> {
    let mut socket = None;
    let mut execution_root = None;
    let mut workspace_root = None;
    let mut data_dir = None;
    let mut images = Vec::new();
    let mut peer_uids = Vec::new();
    let mut max_workers = 0usize;
    let mut max_cpus = 0.0f64;
    let mut max_memory_mib = 0u64;
    let mut max_pids = 0u64;
    let mut max_connections = 0usize;
    let mut docker_endpoint = None;
    let mut staging_gid = None;
    let mut rootless_worker_user = None;
    let mut rootless_worker_groups: Vec<u32> = Vec::new();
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
            "--image" => images.push(next()?),
            "--allow-peer-uid" => peer_uids.push(
                next()?
                    .parse()
                    .map_err(|_| broker_error("invalid", "peer uid must be numeric"))?,
            ),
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
            "--max-connections" => {
                max_connections = next()?
                    .parse()
                    .map_err(|_| broker_error("invalid", "max connections must be numeric"))?
            }
            "--docker-endpoint" => docker_endpoint = Some(next()?),
            "--staging-gid" => {
                staging_gid = Some(
                    next()?
                        .parse()
                        .map_err(|_| broker_error("invalid", "staging gid must be numeric"))?,
                )
            }
            "--rootless-worker-user" => rootless_worker_user = Some(next()?),
            "--rootless-worker-group-add" => {
                rootless_worker_groups.push(next()?.parse().map_err(|_| {
                    broker_error("invalid", "rootless worker group must be numeric")
                })?)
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
    if !max_cpus.is_finite() || max_cpus < 0.0 {
        return Err(broker_error(
            "invalid",
            "max cpus must be finite and nonnegative",
        ));
    }
    let max_total_cpus = if max_cpus > 0.0 { max_cpus } else { 8.0 };
    let max_total_memory = if max_memory_mib > 0 {
        max_memory_mib
            .checked_mul(1024 * 1024)
            .ok_or_else(|| broker_error("invalid", "max memory exceeds byte range"))?
    } else {
        8 * 1024 * 1024 * 1024
    };
    let max_total_pids = if max_pids > 0 { max_pids } else { 256 };
    Ok(BrokerConfig {
        socket_path: socket,
        execution_root,
        data_dir,
        workspace_root,
        image_allowlist: images,
        max_concurrent_workers: max_workers,
        max_total_cpus,
        max_total_memory_bytes: max_total_memory,
        max_total_pids,
        max_connections,
        docker_endpoint,
        staging_gid,
        rootless_worker_user,
        rootless_worker_groups,
        #[cfg(test)]
        worker_bin: "docker".to_string(),
        allowed_peer_uids: peer_uids,
    })
}

/// Run the broker on its Unix Domain Socket until the process is signalled.
pub(super) fn run(args: &[std::ffi::OsString]) -> i32 {
    run_inner(args, None, false)
}

/// Test-only entry point: hermetic (ignores operator env overlays) and signals
/// readiness through `ready` exactly once the socket is bound, so callers never
/// race the bind with a poll.
#[cfg(test)]
pub(super) fn run_with_ready(args: &[std::ffi::OsString], ready: mpsc::Sender<()>) -> i32 {
    run_inner(args, Some(ready), true)
}

fn run_inner(args: &[std::ffi::OsString], ready: Option<mpsc::Sender<()>>, hermetic: bool) -> i32 {
    // The Compose command line carries the `run` verb; strip it before parsing.
    let args = if args.first().is_some_and(|a| a == "run") {
        &args[1..]
    } else {
        args
    };
    let mut config = match parse_args(args) {
        Ok(config) => config,
        Err(error) => {
            eprintln!("mcp-lab: {error}");
            return 1;
        }
    };
    // Operator env overlays: hardened execution mode gate, broker-only worker
    // image allowlist, projects-root fallback and worker pid budget. Skipped
    // when hermetic so unit tests are deterministic against CI's environment.
    if !hermetic {
        if let Ok(mode) = std::env::var("MCP_LAB_EXECUTION_MODE")
            && mode != "broker"
        {
            eprintln!("mcp-lab: broker service requires MCP_LAB_EXECUTION_MODE=broker, got {mode}");
            return 1;
        }
        if let Ok(images) = std::env::var("MCP_LAB_WORKER_IMAGES_JSON")
            && !images.trim().is_empty()
        {
            match serde_json::from_str::<Vec<String>>(&images) {
                Ok(extra) => config.image_allowlist.extend(extra),
                Err(_) => {
                    eprintln!("mcp-lab: MCP_LAB_WORKER_IMAGES_JSON is not a JSON array");
                    return 1;
                }
            }
        }
        if config.workspace_root.is_none()
            && let Ok(root) = std::env::var("MCP_LAB_PROJECTS_ROOT")
            && !root.is_empty()
        {
            config.workspace_root = Some(PathBuf::from(root));
        }
        if let Ok(pids) = std::env::var("MCP_LAB_MAX_WORKER_PIDS")
            && let Ok(n) = pids.parse::<u64>()
            && n > 0
        {
            config.max_total_pids = n;
        }
    }
    config.max_connections = connection_capacity(&config);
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
        if let Err(error) =
            std::fs::set_permissions(&config.socket_path, std::fs::Permissions::from_mode(0o600))
        {
            eprintln!("mcp-lab: could not secure broker socket permissions: {error}");
            let _ = std::fs::remove_file(&config.socket_path);
            return 1;
        }
    }
    let broker = Arc::new(Broker {
        config,
        workers: Arc::new(Mutex::new(HashMap::new())),
        active_connections: std::sync::atomic::AtomicUsize::new(0),
        store: Mutex::new(store),
    });
    if let Some(ready) = ready {
        let _ = ready.send(());
    }
    for stream in listener.incoming() {
        match stream {
            Ok(mut stream) => {
                let Some(permit) = broker.reserve_connection() else {
                    // This is an unparsed connection, not a handled operation.
                    // Never let an excess peer block the accept loop.
                    if stream.set_nonblocking(true).is_ok() {
                        let _ = stream.write_all(
                            b"{\"ok\":false,\"error\":{\"code\":\"admission\",\"message\":\"admission: connection budget exhausted\"}}\n",
                        );
                    }
                    let _ = stream.shutdown(Shutdown::Both);
                    continue;
                };
                let _ = thread::Builder::new().spawn(move || {
                    let broker = &permit.0;
                    let peer = peer_uid(&stream);
                    let response = match read_socket_frame(&mut stream, IPC_FRAME_TIMEOUT) {
                        Ok(frame) => match crate::parse_unique_json(&frame) {
                            Ok(request) => broker.handle(&request, peer),
                            Err(_) => json!({ "ok": false, "error": { "code": "protocol", "message": "invalid JSON request" } }),
                        },
                        Err(error) => json!({ "ok": false, "error": { "code": "protocol", "message": error.to_string() } }),
                    };
                    let mut out = serde_json::to_vec(&response).unwrap_or_default();
                    out.push(b'\n');
                    if stream.set_write_timeout(Some(IPC_FRAME_TIMEOUT)).is_ok() {
                        let _ = stream.write_all(&out);
                    }
                    drop(permit);
                    let _ = stream.shutdown(Shutdown::Both);
                });
            }
            Err(_) => continue,
        }
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::OsString;
    use std::sync::atomic::Ordering;

    fn scratch(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "mcp-lab-broker-test-{tag}-{}",
            uuid::Uuid::new_v4()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn test_broker(
        socket: &Path,
        max_workers: usize,
        max_cpus: f64,
        max_mem: u64,
        max_pids: u64,
        max_conn: usize,
    ) -> Broker {
        let root = scratch("cfg");
        let store = rusqlite::Connection::open_in_memory().unwrap();
        store
            .execute_batch(
                "CREATE TABLE broker_audit (peer_uid INTEGER, peer_pid INTEGER, operation TEXT, digest TEXT, workspace_id TEXT, image TEXT, outcome TEXT, detail TEXT, duration_ms REAL, recorded_at TEXT);",
            )
            .unwrap();
        Broker {
            config: BrokerConfig {
                socket_path: socket.to_path_buf(),
                execution_root: root.clone(),
                data_dir: root,
                workspace_root: None,
                image_allowlist: Vec::new(),
                max_concurrent_workers: max_workers,
                max_total_cpus: max_cpus,
                max_total_memory_bytes: max_mem,
                max_total_pids: max_pids,
                max_connections: max_conn,
                docker_endpoint: None,
                staging_gid: None,
                rootless_worker_user: None,
                rootless_worker_groups: Vec::new(),
                worker_bin: "/bin/sh".into(),
                allowed_peer_uids: Vec::new(),
            },
            workers: Arc::new(Mutex::new(HashMap::new())),
            active_connections: std::sync::atomic::AtomicUsize::new(0),
            store: Mutex::new(store),
        }
    }

    #[test]
    fn broker_rejects_invalid_resource_limits() {
        let parse = |flag: &str, value: &str| {
            let args = [
                "--socket",
                "/tmp/broker.sock",
                "--execution-root",
                "/tmp",
                "--data-dir",
                "/tmp",
                flag,
                value,
            ]
            .map(OsString::from);
            parse_args(&args)
        };
        for value in ["NaN", "inf", "-inf", "-1", "1e999"] {
            assert!(parse("--max-total-cpus", value).is_err(), "{value}");
        }
        assert!(parse("--max-total-memory-mib", "18446744073709551615").is_err());
        assert_eq!(parse("--max-total-cpus", "0").unwrap().max_total_cpus, 8.0);
        assert_eq!(
            parse("--max-total-cpus", "0.5").unwrap().max_total_cpus,
            0.5
        );
        assert_eq!(
            parse("--max-total-memory-mib", "2048")
                .unwrap()
                .max_total_memory_bytes,
            2 << 30
        );
    }

    fn start_request(worker_id: &str, argv: &[&str]) -> Value {
        json!({
            "operation": "worker.start",
            "image": "mcp-lab:local",
            "argv": argv,
            "idempotency_key": worker_id,
        })
    }

    #[test]
    fn socket_bind_and_listen_lifecycle() {
        let root = scratch("lifecycle");
        let socket = root.join("broker.sock");
        let args: Vec<std::ffi::OsString> = [
            "--socket",
            socket.to_str().unwrap(),
            "--execution-root",
            root.to_str().unwrap(),
            "--data-dir",
            root.to_str().unwrap(),
        ]
        .iter()
        .map(std::ffi::OsStr::new)
        .map(OsString::from)
        .collect();
        let (ready_tx, ready_rx) = mpsc::channel();
        thread::spawn(move || run_with_ready(&args, ready_tx));
        // Readiness is signalled exactly after bind; never poll the socket path.
        assert!(
            ready_rx
                .recv_timeout(std::time::Duration::from_secs(5))
                .is_ok(),
            "broker socket was not bound"
        );
        // Bound the connect retry so a slow listener cannot hang the test.
        let deadline = Instant::now() + std::time::Duration::from_secs(5);
        let mut stream = loop {
            match UnixStream::connect(&socket) {
                Ok(stream) => break stream,
                Err(error) if Instant::now() < deadline => {
                    thread::sleep(std::time::Duration::from_millis(20));
                    let _ = error;
                }
                Err(error) => panic!("could not connect to broker socket: {error}"),
            }
        };
        let mut out = serde_json::to_vec(&json!({ "operation": "health" })).unwrap();
        out.push(b'\n');
        stream.write_all(&out).unwrap();
        let mut buf = Vec::new();
        stream.read_to_end(&mut buf).unwrap();
        let response: Value = serde_json::from_slice(&buf).unwrap();
        assert_eq!(response["ok"], json!(true));
        assert_eq!(response["result"]["status"], json!("ok"));
        drop(stream);
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn socket_peer_uid_is_kernel_authenticated() {
        let (client, server) = UnixStream::pair().unwrap();
        let uid = rustix::process::geteuid().as_raw();
        assert_eq!(peer_uid(&server), Some(uid));
        assert_eq!(peer_uid(&client), Some(uid));
        let mut broker = test_broker(Path::new("/tmp/x.sock"), 0, 8.0, 8 << 30, 256, 0);
        broker.config.allowed_peer_uids = vec![uid];
        let request = json!({"operation":"health", "peer_uid": uid.wrapping_add(1)});
        assert_eq!(broker.handle(&request, peer_uid(&server))["ok"], true);
        let recorded: u32 = broker
            .store
            .lock()
            .unwrap()
            .query_row("SELECT peer_uid FROM broker_audit", [], |row| row.get(0))
            .unwrap();
        assert_eq!(recorded, uid);
        broker.config.allowed_peer_uids = vec![uid.wrapping_add(1)];
        assert_eq!(broker.handle(&request, peer_uid(&server))["ok"], false);
        assert_eq!(broker.handle(&request, None)["ok"], false);
    }

    #[test]
    fn frame_limit_includes_bytes_before_newline() {
        for (len, accepted) in [(MAX_LINE, true), (MAX_LINE + 1, false)] {
            // Place the newline in the same read as the excess byte, not a later chunk.
            let mut data = vec![b'x'; len];
            data.push(b'\n');
            let mut input = std::io::Cursor::new(data);
            let result = read_frame(|chunk| input.read(chunk));
            if accepted {
                assert_eq!(result.unwrap().len(), len);
            } else {
                assert!(result.unwrap_err().to_string().contains("size limit"));
            }
        }
    }

    #[test]
    fn automatic_connection_capacity_reserves_management_slots() {
        let mut broker = test_broker(Path::new("/tmp/x.sock"), 0, 8.0, 8 << 30, 256, 0);
        let capacity = connection_capacity(&broker.config);
        assert!((16..=20).contains(&capacity));
        broker.config.max_connections = capacity;
        let broker = Arc::new(broker);
        let permits: Vec<_> = (0..capacity)
            .map(|_| broker.reserve_connection().unwrap())
            .collect();
        assert!(broker.reserve_connection().is_none());
        drop(permits);
        assert!(broker.reserve_connection().is_some());
    }

    #[test]
    fn incomplete_frame_has_an_absolute_deadline() {
        let (mut client, mut server) = UnixStream::pair().unwrap();
        let writer = thread::spawn(move || {
            for _ in 0..100 {
                if client.write_all(b"x").is_err() {
                    break;
                }
                thread::sleep(Duration::from_millis(5));
            }
        });
        let started = Instant::now();
        assert!(read_socket_frame(&mut server, Duration::from_millis(50)).is_err());
        assert!(started.elapsed() < Duration::from_millis(400));
        drop(server);
        writer.join().unwrap();
    }

    #[test]
    fn max_connections_admission_refuses() {
        let broker = Arc::new(test_broker(
            Path::new("/tmp/x.sock"),
            0,
            8.0,
            8 << 30,
            256,
            1,
        ));
        let permit = broker.reserve_connection().unwrap();
        assert_eq!(broker.active_connections.load(Ordering::Relaxed), 1);
        assert!(broker.reserve_connection().is_none());
        drop(permit);
        assert_eq!(broker.active_connections.load(Ordering::Relaxed), 0);
        assert!(broker.reserve_connection().is_some());
        assert_eq!(broker.active_connections.load(Ordering::Relaxed), 0);
    }

    #[test]
    fn worker_budgets_enforced() {
        for (workers, cpus, memory, pids, expected) in [
            (1, 8.0, 8 << 30, 256, "worker budget exhausted"),
            (0, 1.0, 8 << 30, 256, "cpu budget exhausted"),
            (0, 8.0, RUN_MEMORY_BYTES, 256, "memory budget exhausted"),
            (0, 8.0, 8 << 30, RUN_PIDS_LIMIT, "pid budget exhausted"),
        ] {
            let broker = test_broker(Path::new("/tmp/x.sock"), workers, cpus, memory, pids, 0);
            let worker = Worker {
                worker_id: "w1".into(),
                idempotency_key: "w1".into(),
                request_digest: String::new(),
                state: "running".into(),
                exit_code: None,
                stdout: Vec::new(),
                stderr: Vec::new(),
                output_truncated: false,
                cancel_pending: false,
            };
            // Hold the first reservation in a known state rather than race a short-lived child.
            broker
                .workers
                .lock()
                .unwrap()
                .insert(worker.worker_id.clone(), worker);

            let request = start_request("w2", &["-c", "true"]);
            let denied = broker.handle(&request, None);
            assert_eq!(denied["ok"], json!(false), "{expected}: {denied}");
            assert!(
                denied["error"]["message"]
                    .as_str()
                    .is_some_and(|message| message.ends_with(expected)),
                "{expected}: {denied}"
            );
            assert_eq!(broker.workers.lock().unwrap().len(), 1);

            // Terminal records do not consume the same budgets; exercise the real start path.
            broker.workers.lock().unwrap().get_mut("w1").unwrap().state = "done".into();
            let admitted = broker.handle(&request, None);
            assert_eq!(admitted["ok"], json!(true), "{expected}: {admitted}");
        }
    }

    #[test]
    fn worker_status_projects_metadata_and_preserves_lookup_order() {
        let broker = test_broker(Path::new("/tmp/x.sock"), 0, 8.0, 8 << 30, 256, 0);
        let mut workers = broker.workers.lock().unwrap();
        for (id, key, state, exit) in [
            ("a", "terminal", "done", Some(0)),
            ("b", "terminal", "failed", Some(7)),
            ("c", "terminal", "cancelled", None),
            ("d", "group", "running", None),
            ("e", "group", "running", None),
            ("f", "group", "done", Some(0)),
        ] {
            workers.insert(
                id.into(),
                Worker {
                    worker_id: id.into(),
                    idempotency_key: key.into(),
                    request_digest: "private digest".into(),
                    state: state.into(),
                    exit_code: exit,
                    stdout: b"out\xff".to_vec(),
                    stderr: b"err\x00".to_vec(),
                    output_truncated: false,
                    cancel_pending: false,
                },
            );
        }
        // HashMap iteration order is unspecified; selection within that order is not.
        let first_active = workers
            .values()
            .find(|w| w.state == "running")
            .unwrap()
            .worker_id
            .clone();
        let last_terminal = workers
            .values()
            .filter(|w| w.idempotency_key == "terminal")
            .last()
            .unwrap()
            .worker_id
            .clone();
        drop(workers);
        let status = |mut req: Value| {
            req["operation"] = json!("worker.status");
            broker.handle(&req, None)
        };
        let by_id = |id: &str| status(json!({"worker_id": id}));
        let by_key = |key: &str| status(json!({"idempotency_key": key}));
        assert_eq!(
            status(json!({"worker_id":"b","idempotency_key":"group"})),
            json!({"ok":true,"result":{"worker_id":"b","state":"failed","exit_code":7}})
        );
        assert_eq!(by_key("group"), by_id(&first_active));
        assert_eq!(by_key("terminal"), by_id(&last_terminal));
        for id in [json!("missing"), json!(42)] {
            assert_eq!(
                status(json!({"worker_id":id,"idempotency_key":"group"})),
                by_id(&first_active)
            );
        }
        assert_eq!(
            status(json!({"idempotency_key":"missing"})),
            json!({"ok":false,"error":{"code":"error","message":"not_found: no such worker"}})
        );
        assert_eq!(
            broker.handle(&json!({"operation":"worker.result","worker_id":"b"}), None),
            json!({"ok":true,"result":{"worker_id":"b","state":"failed","exit_code":7,"stdout":"out\u{fffd}","stderr":"err\0"}})
        );
    }

    #[test]
    fn oversized_worker_output_is_bounded_and_not_a_success() {
        let broker = test_broker(Path::new("/tmp/x.sock"), 1, 8.0, 8 << 30, 256, 0);
        // More than the per-stream ceiling on both pipes. NUL bytes also
        // exercise worst-case JSON escaping (six bytes per input byte).
        let request = start_request(
            "large-output",
            &[
                "-c",
                "head -c 524288 /dev/zero; head -c 524288 /dev/zero >&2",
            ],
        );
        let started = broker.handle(&request, None);
        assert_eq!(started["ok"], true, "{started}");
        let id = &started["result"]["worker_id"];
        let deadline = Instant::now() + std::time::Duration::from_secs(5);
        loop {
            let reply = broker.handle(&json!({"operation":"worker.status","worker_id":id}), None);
            if reply["result"]["state"] != "running" {
                assert_eq!(reply["result"]["state"], "failed");
                break;
            }
            assert!(Instant::now() < deadline, "output pipes did not drain");
            thread::sleep(std::time::Duration::from_millis(10));
        }
        let reply = broker.handle(&json!({"operation":"worker.result","worker_id":id}), None);
        assert_eq!(reply["result"]["output_truncated"], true);
        assert_eq!(reply["result"]["stdout"].as_str().unwrap().len(), 256 << 10);
        assert_eq!(reply["result"]["stderr"].as_str().unwrap().len(), 256 << 10);
        assert!(serde_json::to_vec(&reply).unwrap().len() < MAX_LINE);
        assert_eq!(broker.capacity()["current"]["workers"], 0);
    }

    #[test]
    fn worker_spawn_status_and_cancel_under_lock() {
        let broker = test_broker(Path::new("/tmp/x.sock"), 0, 8.0, 8 << 30, 256, 0);
        let started = broker.handle(&start_request("w1", &["-c", "sleep 0.3; echo hi"]), None);
        assert_eq!(started["ok"], json!(true));
        let worker_id = started["result"]["worker_id"].as_str().unwrap().to_string();
        let status = broker.handle(
            &json!({ "operation": "worker.status", "worker_id": worker_id }),
            None,
        );
        assert_eq!(status["result"]["state"], json!("running"));
        assert_eq!(status["result"]["exit_code"], json!(null));
        // Poll for terminal state instead of a fixed sleep so a loaded CI
        // runner cannot flake the transition.
        let deadline = Instant::now() + std::time::Duration::from_secs(5);
        let status = loop {
            let status = broker.handle(
                &json!({ "operation": "worker.status", "worker_id": worker_id }),
                None,
            );
            if status["result"]["state"] == json!("done") {
                break status;
            }
            if Instant::now() >= deadline {
                panic!("worker did not reach done within 5s");
            }
            thread::sleep(std::time::Duration::from_millis(20));
        };
        assert_eq!(status["result"]["state"], json!("done"));
        assert_eq!(status["result"]["exit_code"], json!(0));
        let result = broker.handle(
            &json!({ "operation": "worker.result", "worker_id": worker_id }),
            None,
        );
        assert_eq!(result["result"]["stdout"].as_str().unwrap().trim(), "hi");

        // A finished worker cannot be retroactively cancelled.
        let done = broker.handle(
            &json!({"operation":"worker.cancel","worker_id":worker_id}),
            None,
        );
        assert_eq!(done["result"]["state"], "done");

        // This test-only host launcher has no container. An unconfirmed
        // cancellation must preserve the reservation, not fabricate success.
        let broker = test_broker(Path::new("/tmp/x.sock"), 1, 8.0, 8 << 30, 256, 0);
        let started = broker.handle(&start_request("w2", &["-c", "sleep 1"]), None);
        let worker_id = started["result"]["worker_id"].as_str().unwrap().to_string();
        let cancel = broker.handle(
            &json!({ "operation": "worker.cancel", "worker_id": worker_id }),
            None,
        );
        assert_eq!(cancel["ok"], false, "{cancel}");
        let status = broker.handle(
            &json!({ "operation": "worker.status", "worker_id": worker_id }),
            None,
        );
        assert_eq!(status["result"]["state"], "running");
        assert_eq!(broker.capacity()["current"]["workers"], 1);
        assert_eq!(
            broker.handle(&start_request("w3", &["-c", "true"]), None)["ok"],
            false
        );
    }

    #[test]
    fn concurrent_starts_share_one_budget() {
        let broker = test_broker(Path::new("/tmp/x.sock"), 1, 8.0, 8 << 30, 256, 0);
        let barrier = std::sync::Barrier::new(12);
        let replies = thread::scope(|scope| {
            let handles: Vec<_> = (0..12)
                .map(|n| {
                    let broker = &broker;
                    let barrier = &barrier;
                    scope.spawn(move || {
                        let request = start_request(
                            &format!("parallel-{n}"),
                            &["-c", "while [ ! -f release ]; do sleep 0.02; done"],
                        );
                        barrier.wait();
                        broker.handle(&request, None)
                    })
                })
                .collect();
            handles
                .into_iter()
                .map(|h| h.join().unwrap())
                .collect::<Vec<_>>()
        });
        std::fs::write(broker.config.execution_root.join("release"), b"").unwrap();
        assert_eq!(
            replies.iter().filter(|r| r["ok"] == true).count(),
            1,
            "{replies:?}"
        );
        assert_eq!(broker.workers.lock().unwrap().len(), 1);
        for reply in replies.iter().filter(|r| r["ok"] != true) {
            assert!(
                reply["error"]["message"]
                    .as_str()
                    .unwrap()
                    .contains("worker budget exhausted")
            );
        }
    }

    #[test]
    fn repeated_start_is_bound_to_the_same_request() {
        let broker = test_broker(Path::new("/tmp/x.sock"), 1, 8.0, 8 << 30, 256, 0);
        let request = start_request(
            "retry",
            &[
                "-c",
                "while [ ! -f release ]; do sleep 0.02; done; printf once",
            ],
        );
        let first = broker.handle(&request, None);
        let duplicate = broker.handle(&request, None);
        let conflict = broker.handle(&start_request("retry", &["-c", "true"]), None);
        std::fs::write(broker.config.execution_root.join("release"), b"").unwrap();
        assert_eq!(first["ok"], true);
        assert_eq!(duplicate["ok"], true, "{duplicate}");
        assert_eq!(duplicate["result"]["duplicate"], true);
        assert_eq!(
            duplicate["result"]["worker_id"],
            first["result"]["worker_id"]
        );
        assert_eq!(conflict["ok"], false, "{conflict}");
        assert!(
            conflict["error"]["message"]
                .as_str()
                .unwrap()
                .contains("different request")
        );
        let deadline = Instant::now() + std::time::Duration::from_secs(5);
        loop {
            let reply = broker.handle(&request, None);
            assert_eq!(reply["result"]["worker_id"], first["result"]["worker_id"]);
            if reply["result"]["state"] == "done" {
                assert_eq!(reply["result"]["duplicate"], true);
                assert_eq!(reply["result"]["exit_code"], 0);
                assert_eq!(reply["result"]["stdout"], "once");
                break;
            }
            assert!(Instant::now() < deadline, "{reply}");
            thread::sleep(std::time::Duration::from_millis(20));
        }
        assert_eq!(broker.workers.lock().unwrap().len(), 1);
    }

    #[test]
    fn simultaneous_retries_return_one_worker() {
        let broker = test_broker(Path::new("/tmp/x.sock"), 1, 8.0, 8 << 30, 256, 0);
        let request = start_request(
            "same-key",
            &["-c", "while [ ! -f release ]; do sleep 0.02; done"],
        );
        let barrier = std::sync::Barrier::new(8);
        let replies = thread::scope(|scope| {
            let handles: Vec<_> = (0..8)
                .map(|_| {
                    let broker = &broker;
                    let barrier = &barrier;
                    let request = &request;
                    scope.spawn(move || {
                        barrier.wait();
                        broker.handle(request, None)
                    })
                })
                .collect();
            handles
                .into_iter()
                .map(|h| h.join().unwrap())
                .collect::<Vec<_>>()
        });
        std::fs::write(broker.config.execution_root.join("release"), b"").unwrap();
        assert!(replies.iter().all(|r| r["ok"] == true), "{replies:?}");
        let id = &replies[0]["result"]["worker_id"];
        assert!(id.is_string());
        assert!(replies.iter().all(|r| &r["result"]["worker_id"] == id));
        assert_eq!(
            replies
                .iter()
                .filter(|r| r["result"]["duplicate"] == true)
                .count(),
            7
        );
        assert_eq!(broker.workers.lock().unwrap().len(), 1);
    }

    #[test]
    fn failed_attempt_retries_only_the_identical_payload() {
        let broker = test_broker(Path::new("/tmp/x.sock"), 1, 8.0, 8 << 30, 256, 0);
        let request = start_request(
            "retry-failure",
            &[
                "-c",
                "if [ -f tried ]; then printf recovered; else touch tried; exit 1; fi",
            ],
        );
        let first = broker.handle(&request, None);
        assert_eq!(first["ok"], true);
        let id = &first["result"]["worker_id"];
        let deadline = Instant::now() + std::time::Duration::from_secs(5);
        loop {
            let reply = broker.handle(&json!({"operation":"worker.status","worker_id":id}), None);
            if reply["result"]["state"] == "failed" {
                assert_eq!(reply["result"]["exit_code"], 1);
                break;
            }
            assert!(Instant::now() < deadline, "{reply}");
            thread::sleep(std::time::Duration::from_millis(20));
        }
        let conflict = broker.handle(&start_request("retry-failure", &["-c", "true"]), None);
        assert_eq!(conflict["ok"], false, "{conflict}");
        let retry = broker.handle(&request, None);
        assert_eq!(retry["ok"], true, "{retry}");
        assert_ne!(&retry["result"]["worker_id"], id);
        let deadline = Instant::now() + std::time::Duration::from_secs(5);
        loop {
            let reply = broker.handle(&request, None);
            assert_eq!(reply["result"]["worker_id"], retry["result"]["worker_id"]);
            if reply["result"]["state"] == "done" {
                assert_eq!(reply["result"]["stdout"], "recovered");
                break;
            }
            assert!(Instant::now() < deadline, "{reply}");
            thread::sleep(std::time::Duration::from_millis(20));
        }
        assert_eq!(broker.workers.lock().unwrap().len(), 1);
    }

    #[test]
    fn restrict_worker_mount_to_run_artifacts() {
        for name in [
            "registry/registry.sqlite3",
            "runs/../input",
            "runs/id/secret",
            "/runs/id/input",
            "runs/id/../../job",
        ] {
            assert!(validate_inputs(&json!([name]), Path::new("/state")).is_err());
        }
    }

    #[test]
    fn stage_inputs_copies_files_and_preserves_relative_layout() {
        let root = scratch("stage");
        std::fs::create_dir_all(root.join("runs/abc")).unwrap();
        std::fs::write(root.join("runs/abc/input"), b"payload").unwrap();
        let dir = stage_inputs(&root, "w1", &[root.join("runs/abc/input")]).unwrap();
        assert_eq!(dir, root.join(".worker-attempts/w1"));
        assert_eq!(
            std::fs::read(dir.join("runs/abc/input")).unwrap(),
            b"payload"
        );
        // Empty inputs never create the directory.
        let dir = stage_inputs(&root, "w2", &[]).unwrap();
        assert!(!dir.exists());
    }

    #[test]
    fn worker_reads_staged_inputs_via_attempt_dir_env() {
        let broker = test_broker(Path::new("/tmp/x.sock"), 1, 8.0, 8 << 30, 256, 0);
        std::fs::create_dir_all(broker.config.execution_root.join("runs/abc")).unwrap();
        std::fs::write(broker.config.execution_root.join("runs/abc/input"), b"seed").unwrap();
        let mut request = start_request(
            "abc",
            &["-c", "cat \"$MCP_LAB_ATTEMPT_DIR/runs/abc/input\""],
        );
        request["inputs"] = json!(["runs/abc/input"]);
        let started = broker.handle(&request, None);
        assert_eq!(started["ok"], true, "{started}");
        let id = &started["result"]["worker_id"];
        let deadline = Instant::now() + std::time::Duration::from_secs(5);
        loop {
            let reply = broker.handle(&json!({"operation":"worker.result","worker_id":id}), None);
            if reply["result"]["state"] != "running" {
                assert_eq!(reply["result"]["state"], "done");
                assert_eq!(reply["result"]["stdout"], "seed");
                break;
            }
            assert!(Instant::now() < deadline, "{reply}");
            thread::sleep(std::time::Duration::from_millis(20));
        }
        // The attempt directory is cleaned up after the worker exits.
        assert!(
            !broker
                .config
                .execution_root
                .join(".worker-attempts")
                .join(id.as_str().unwrap())
                .exists()
        );
    }

    #[test]
    fn audit_emission_records_every_request() {
        let broker = test_broker(Path::new("/tmp/x.sock"), 0, 8.0, 8 << 30, 256, 0);
        broker.handle(&json!({ "operation": "health" }), None);
        broker.handle(&start_request("w1", &["-c", "true"]), None);
        broker.handle(&json!({ "operation": "bogus" }), None);
        let count: i64 = broker
            .store
            .lock()
            .unwrap()
            .query_row("SELECT COUNT(*) FROM broker_audit", [], |row| row.get(0))
            .unwrap();
        assert_eq!(count, 3);
    }

    fn git_workspace_broker(socket: &Path, workspace_root: &Path) -> Broker {
        let store = rusqlite::Connection::open_in_memory().unwrap();
        store
            .execute_batch(
                "CREATE TABLE broker_audit (peer_uid INTEGER, peer_pid INTEGER, operation TEXT, digest TEXT, workspace_id TEXT, image TEXT, outcome TEXT, detail TEXT, duration_ms REAL, recorded_at TEXT);",
            )
            .unwrap();
        Broker {
            config: BrokerConfig {
                socket_path: socket.to_path_buf(),
                execution_root: workspace_root.to_path_buf(),
                data_dir: workspace_root.to_path_buf(),
                workspace_root: Some(workspace_root.to_path_buf()),
                image_allowlist: Vec::new(),
                max_concurrent_workers: 1,
                max_total_cpus: 1.0,
                max_total_memory_bytes: 1 << 30,
                max_total_pids: 64,
                max_connections: 4,
                docker_endpoint: None,
                staging_gid: None,
                rootless_worker_user: None,
                rootless_worker_groups: Vec::new(),
                worker_bin: "/bin/sh".into(),
                allowed_peer_uids: Vec::new(),
            },
            workers: Arc::new(Mutex::new(HashMap::new())),
            active_connections: std::sync::atomic::AtomicUsize::new(0),
            store: Mutex::new(store),
        }
    }

    fn init_git_repo(dir: &Path) {
        let status = std::process::Command::new("git")
            .args(["init", "-q"])
            .current_dir(dir)
            .status()
            .unwrap();
        assert!(status.success(), "git init failed in {}", dir.display());
        let status = std::process::Command::new("git")
            .args([
                "-c",
                "user.email=test@example.com",
                "-c",
                "user.name=test",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "init",
            ])
            .current_dir(dir)
            .status()
            .unwrap();
        assert!(status.success(), "git commit failed in {}", dir.display());
    }

    #[test]
    fn git_workspace_rejects_path_traversal_workspace_id() {
        let root = scratch("git-traversal");
        let broker = git_workspace_broker(&root.join("b.sock"), &root);
        // A traversal id must be rejected as invalid, never joined into the root.
        let err = broker
            .git_workspace(
                "workspace.git.publish",
                &json!({ "confirmed": true, "workspace_id": "../evil" }),
            )
            .unwrap_err();
        assert!(err.to_string().starts_with("invalid:"));
        // Uppercase UUID is rejected: canonical lowercase is required.
        let err = broker
            .git_workspace(
                "workspace.git.publish",
                &json!({ "confirmed": true, "workspace_id": "CAEAB876-FF96-4586-84F3-B3C28580BA17" }),
            )
            .unwrap_err();
        assert!(err.to_string().starts_with("invalid:"));
    }

    #[test]
    fn git_workspace_rejects_branch_option_injection() {
        let root = scratch("git-branch");
        let id = uuid::Uuid::new_v4().to_string();
        let ws = root.join(&id);
        std::fs::create_dir_all(&ws).unwrap();
        init_git_repo(&ws);
        let broker = git_workspace_broker(&root.join("b.sock"), &root);
        // A leading-dash branch must be rejected, not passed through as a git option.
        let err = broker
            .git_workspace(
                "workspace.git.publish",
                &json!({ "confirmed": true, "workspace_id": id, "branch": "--help" }),
            )
            .unwrap_err();
        assert!(err.to_string().starts_with("invalid:"));
        // Whitespace in a branch name is rejected.
        let err = broker
            .git_workspace(
                "workspace.git.publish",
                &json!({ "confirmed": true, "workspace_id": id, "branch": "a b" }),
            )
            .unwrap_err();
        assert!(err.to_string().starts_with("invalid:"));
    }

    #[test]
    fn git_workspace_publishes_clean_repo_with_default_branch() {
        let root = scratch("git-publish");
        let id = uuid::Uuid::new_v4().to_string();
        let ws = root.join(&id);
        std::fs::create_dir_all(&ws).unwrap();
        init_git_repo(&ws);
        let broker = git_workspace_broker(&root.join("b.sock"), &root);
        let result = broker
            .git_workspace(
                "workspace.git.publish",
                &json!({ "confirmed": true, "workspace_id": id }),
            )
            .unwrap();
        assert_eq!(result["status"], "published");
        assert_eq!(result["branch"], "mcp-lab/publication");
        // The bounded publish path must have actually created the branch.
        let out = std::process::Command::new("git")
            .args(["rev-parse", "--verify", "mcp-lab/publication"])
            .current_dir(&ws)
            .output()
            .unwrap();
        assert!(out.status.success(), "publication branch missing");
    }

    #[test]
    fn git_workspace_refuses_conflicts_merges_and_symlinks() {
        let root = tempfile::tempdir().unwrap();
        let id = uuid::Uuid::new_v4().to_string();
        let ws = root.path().join(&id);
        std::fs::create_dir(&ws).unwrap();
        init_git_repo(&ws);
        let broker = git_workspace_broker(&root.path().join("b.sock"), root.path());
        let mut args = json!({"workspace_id":id,"confirmed":true,"branch":"reviewed"});
        assert!(broker.git_workspace("workspace.git.merge", &args).is_err());
        args["base_commit"] = json!("0".repeat(40));
        assert!(
            broker
                .git_workspace("workspace.git.publish", &args)
                .is_err()
        );
        args.as_object_mut().unwrap().remove("base_commit");
        let first = broker
            .git_workspace("workspace.git.publish", &args)
            .unwrap();
        init_git_repo(&ws);
        assert!(
            broker
                .git_workspace("workspace.git.publish", &args)
                .is_err()
        );
        let unchanged = Command::new("git")
            .args(["rev-parse", "refs/heads/reviewed"])
            .current_dir(&ws)
            .output()
            .unwrap();
        assert_eq!(
            String::from_utf8(unchanged.stdout).unwrap().trim(),
            first["commit"]
        );
        let alias = uuid::Uuid::new_v4().to_string();
        std::os::unix::fs::symlink(&ws, root.path().join(&alias)).unwrap();
        assert!(
            broker
                .git_workspace(
                    "workspace.git.publish",
                    &json!({"workspace_id":alias,"confirmed":true})
                )
                .is_err()
        );
    }

    #[test]
    fn git_workspace_denies_uncommitted_changes() {
        let root = scratch("git-dirty");
        let id = uuid::Uuid::new_v4().to_string();
        let ws = root.join(&id);
        std::fs::create_dir_all(&ws).unwrap();
        init_git_repo(&ws);
        std::fs::write(ws.join("dirty.txt"), "x").unwrap();
        let broker = git_workspace_broker(&root.join("b.sock"), &root);
        let err = broker
            .git_workspace(
                "workspace.git.publish",
                &json!({ "confirmed": true, "workspace_id": id }),
            )
            .unwrap_err();
        assert!(err.to_string().starts_with("denied:"));
    }

    #[test]
    fn broker_socket_is_owner_private() {
        let root = scratch("sock-perm");
        let socket = root.join("b.sock");
        let (ready_tx, ready_rx) = mpsc::channel();
        let args = [
            "--socket",
            socket.to_str().unwrap(),
            "--execution-root",
            root.to_str().unwrap(),
            "--data-dir",
            root.to_str().unwrap(),
        ]
        .map(OsString::from);
        // run_with_ready signals only after the socket is bound AND permissions
        // are applied, so the mode check below observes the hardened state.
        let _handle = thread::spawn(move || run_with_ready(&args, ready_tx));
        ready_rx
            .recv_timeout(std::time::Duration::from_secs(5))
            .expect("broker did not signal readiness");
        #[cfg(unix)]
        {
            use std::os::unix::fs::MetadataExt;
            let mode = std::fs::metadata(&socket).unwrap().mode() & 0o777;
            assert_eq!(mode, 0o600, "broker socket must be owner-private 0600");
        }
    }
}
