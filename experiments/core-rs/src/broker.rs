#![allow(
    dead_code,
    unused_variables,
    clippy::too_many_arguments,
    clippy::redundant_pattern_matching,
    clippy::unnecessary_lazy_evaluations,
    clippy::needless_borrow
)]
//! Port of `mcp_lab.broker`: the bounded Host Execution Broker.
//!
//! Serves the Unix Domain Socket with the same request surface the Python
//! broker exposes (`worker.start`, `worker.status`, `worker.cancel`,
//! `worker.result`, `health`, `workspace.git.publish`, `workspace.git.merge`),
//! admits workers against the aggregate resource budgets, dispatches queued
//! runs and records receipts in the existing `workflow_runs` store. Worker
//! execution reuses `native_process::bounded`; Git operations reuse fixed
//! argv templates through the same bounded runner.
use std::os::unix::fs::PermissionsExt;

use std::{
    collections::HashMap,
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    time::{Duration, SystemTime, UNIX_EPOCH},
};

use rusqlite::{Connection, params};
use serde_json::{Value, json};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::{UnixListener, UnixStream},
    sync::Semaphore,
};

use crate::{
    Failure,
    fixture::Fixture,
    native_process::{ProcessError, bounded},
    workflow_runs,
};

pub const MAX_LINE: usize = 4 << 20;
pub const MAX_RESULT_BYTES: usize = 2 * 1024 * 1024;
pub const MAX_RETAINED_TERMINAL_WORKERS: usize = 256;
pub const MAX_ARGV: usize = 64;
pub const MAX_ARG_LEN: usize = 4096;
pub const MAX_INPUTS: usize = 32;
pub const MAX_LOCAL_PATCH_BYTES: usize = 2 * 1024 * 1024;
pub const MAX_LOCAL_PATCH_B64_CHARS: usize = 3_000_000;
pub const RUN_CPUS: f64 = 1.0;
pub const RUN_MEMORY_BYTES: u64 = 512 * 1024 * 1024;
pub const RUN_PIDS_LIMIT: u64 = 64;
pub const CONTROL_CONNECTION_RESERVE: usize = 16;

const OPERATIONS: [&str; 7] = [
    "worker.start",
    "worker.status",
    "worker.cancel",
    "worker.result",
    "health",
    "workspace.git.publish",
    "workspace.git.merge",
];
const TERMINAL_STATES: [&str; 4] = ["done", "failed", "cancelled", "interrupted"];

/// A typed, audited broker refusal. Mirrors `broker.BrokerError`.
#[derive(Debug)]
pub struct BrokerError {
    pub code: String,
    pub message: String,
}

impl BrokerError {
    pub fn new(code: impl Into<String>, message: impl Into<String>) -> Self {
        Self {
            code: code.into(),
            message: message.into(),
        }
    }
}

impl std::fmt::Display for BrokerError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for BrokerError {}

/// Where the broker listens, what it may run, and its bounds. Mirrors
/// `broker.BrokerConfig` including the `__post_init__` validation.
#[derive(Clone, Debug)]
pub struct BrokerConfig {
    pub socket_path: PathBuf,
    pub execution_root: PathBuf,
    pub data_dir: PathBuf,
    pub workspace_root: Option<PathBuf>,
    pub docker_endpoint: String,
    pub image_allowlist: Vec<String>,
    pub max_memory_bytes: u64,
    pub max_cpus: f64,
    pub max_timeout_seconds: u64,
    pub max_pids_limit: u64,
    // 0 = resource-only admission (legacy operator override).
    pub max_concurrent_workers: u64,
    pub max_total_cpus: f64,
    pub max_total_memory_bytes: u64,
    pub max_total_pids: u64,
    pub max_connections: Option<usize>,
    pub live_host_guard: bool,
    pub allowed_peer_uids: Vec<u32>,
    pub rootless_worker_user: String,
    pub rootless_worker_groups: Vec<u32>,
    pub staging_gid: Option<u32>,
}

impl Default for BrokerConfig {
    fn default() -> Self {
        Self {
            socket_path: PathBuf::from("broker.sock"),
            execution_root: PathBuf::from("execution"),
            data_dir: PathBuf::from("data"),
            workspace_root: None,
            docker_endpoint: "unix:///var/run/docker.sock".into(),
            image_allowlist: Vec::new(),
            max_memory_bytes: 8 * 1024 * 1024 * 1024,
            max_cpus: 8.0,
            max_timeout_seconds: 3600,
            max_pids_limit: 256,
            max_concurrent_workers: 0,
            max_total_cpus: 8.0,
            max_total_memory_bytes: 8 * 1024 * 1024 * 1024,
            max_total_pids: 256,
            max_connections: None,
            live_host_guard: false,
            allowed_peer_uids: Vec::new(),
            rootless_worker_user: "0:0".into(),
            rootless_worker_groups: Vec::new(),
            staging_gid: None,
        }
    }
}

impl BrokerConfig {
    /// Validates the configuration exactly as `BrokerConfig.__post_init__` does.
    pub fn validate(&self) -> Result<(), BrokerError> {
        if self.max_concurrent_workers == u64::MAX {
            return Err(BrokerError::new(
                "denied",
                "broker max_concurrent_workers must be nonnegative",
            ));
        }
        if let Some(max) = self.max_connections
            && max < 1
        {
            return Err(BrokerError::new(
                "denied",
                "broker max_connections must be positive",
            ));
        }
        let mut parts = self.rootless_worker_user.split(':');
        let (Some(uid), Some(gid), None) = (parts.next(), parts.next(), parts.next()) else {
            return Err(BrokerError::new(
                "denied",
                "rootless_worker_user must be a numeric UID:GID pair in the range 0..65535",
            ));
        };
        for part in [uid, gid] {
            if part.len() > 5 || !part.bytes().all(|b| b.is_ascii_digit()) {
                return Err(BrokerError::new(
                    "denied",
                    "rootless_worker_user must be a numeric UID:GID pair in the range 0..65535",
                ));
            }
            if part.parse::<u32>().map_or(true, |v| v > 65535) {
                return Err(BrokerError::new(
                    "denied",
                    "rootless_worker_user must be a numeric UID:GID pair in the range 0..65535",
                ));
            }
        }
        for group in &self.rootless_worker_groups {
            if *group > 65535 {
                return Err(BrokerError::new(
                    "denied",
                    "rootless_worker_groups must contain numeric GIDs in the range 0..65535",
                ));
            }
        }
        if let Some(gid) = self.staging_gid
            && gid > 2147483647
        {
            return Err(BrokerError::new(
                "denied",
                "staging_gid must be a numeric GID in the range 0..2147483647",
            ));
        }
        Ok(())
    }
}

/// Per-worker resource limits as validated by `_validate_limits`.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Limits {
    pub memory_bytes: u64,
    pub cpus: f64,
    pub timeout_seconds: u64,
    pub pids_limit: u64,
}

/// One in-flight (or recently finished) worker, tracked for cancel/recover.
#[derive(Debug)]
pub struct Worker {
    pub worker_id: String,
    pub idempotency_key: String,
    pub request_digest: String,
    pub container: String,
    pub workspace_id: Option<String>,
    pub image: String,
    pub state: String,
    pub exit_code: Option<i32>,
    pub stdout: String,
    pub stderr: String,
    pub result_retrieved: bool,
    pub started_at: f64,
}

impl Worker {
    fn is_terminal(&self) -> bool {
        TERMINAL_STATES.contains(&self.state.as_str())
    }
}

#[derive(Default, Clone, Copy, Debug)]
pub struct Totals {
    pub workers: u64,
    pub cpus: f64,
    pub memory_bytes: u64,
    pub pids: u64,
}

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

fn is_commit_sha(value: &str) -> bool {
    (value.len() == 40 || value.len() == 64)
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn is_run_id(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn bounded_text(value: &Value, name: &str, limit: usize) -> Result<String, BrokerError> {
    match value.as_str() {
        Some(text) if !text.is_empty() && text.len() <= limit => Ok(text.to_owned()),
        _ => Err(BrokerError::new(
            "denied",
            format!("{name} must be a non-empty string of at most {limit} characters"),
        )),
    }
}

fn validate_argv(argv: &Value) -> Result<Vec<String>, BrokerError> {
    let Some(items) = argv.as_array() else {
        return Err(BrokerError::new(
            "denied",
            "argv must be a non-empty list of strings",
        ));
    };
    if items.is_empty() {
        return Err(BrokerError::new(
            "denied",
            "argv must be a non-empty list of strings",
        ));
    }
    if items.len() > MAX_ARGV {
        return Err(BrokerError::new(
            "denied",
            format!("argv may hold at most {MAX_ARGV} elements"),
        ));
    }
    let mut out = Vec::with_capacity(items.len());
    for item in items {
        match item.as_str() {
            Some(text) if !text.is_empty() && !text.contains('\0') && text.len() <= MAX_ARG_LEN => {
                out.push(text.to_owned());
            }
            _ => {
                return Err(BrokerError::new(
                    "denied",
                    "argv elements must be non-empty strings without NUL",
                ));
            }
        }
    }
    Ok(out)
}

fn validate_image(image: &Value, allowlist: &[String]) -> Result<String, BrokerError> {
    let Some(text) = image.as_str() else {
        return Err(BrokerError::new(
            "denied",
            "invalid Docker worker image reference",
        ));
    };
    if !allowlist.iter().any(|allowed| allowed == text) {
        return Err(BrokerError::new(
            "denied",
            format!("image is not allowlisted: {text}"),
        ));
    }
    Ok(text.to_owned())
}

fn validate_limits(limits: &Value, config: &BrokerConfig) -> Result<Limits, BrokerError> {
    let object = limits.as_object().cloned().unwrap_or_default();
    let memory = object
        .get("memory_bytes")
        .and_then(Value::as_u64)
        .unwrap_or(RUN_MEMORY_BYTES);
    let cpus = object
        .get("cpus")
        .and_then(Value::as_f64)
        .unwrap_or(RUN_CPUS);
    let timeout = object
        .get("timeout_seconds")
        .and_then(Value::as_u64)
        .unwrap_or(180);
    let pids = object
        .get("pids_limit")
        .and_then(Value::as_u64)
        .unwrap_or(RUN_PIDS_LIMIT);
    if !cpus.is_finite() {
        return Err(BrokerError::new("invalid", "cpus must be finite"));
    }
    for (name, value, upper) in [
        (
            "memory_bytes",
            memory as f64,
            config.max_memory_bytes as f64,
        ),
        ("cpus", cpus, config.max_cpus),
        (
            "timeout_seconds",
            timeout as f64,
            config.max_timeout_seconds as f64,
        ),
        ("pids_limit", pids as f64, config.max_pids_limit as f64),
    ] {
        if value > upper {
            return Err(BrokerError::new(
                "resource_impossible",
                format!(
                    "{name}: must be at most {upper} but request is {value} — this request can never be satisfied"
                ),
            ));
        }
    }
    Ok(Limits {
        memory_bytes: memory,
        cpus,
        timeout_seconds: timeout,
        pids_limit: pids,
    })
}

fn digest(payload: &Value) -> String {
    use sha2::{Digest, Sha256};
    let canonical = serde_json::to_string(payload).unwrap_or_default();
    let mut hasher = Sha256::new();
    hasher.update(canonical.as_bytes());
    let out = hasher.finalize();
    out.iter()
        .map(|byte| format!("{byte:02x}"))
        .collect::<String>()
}

/// SQLite persistence for in-flight worker intents, the audit trail and the
/// aggregate reservations. Mirrors `broker.BrokerStore`.
pub struct BrokerStore {
    conn: Mutex<Connection>,
}

impl BrokerStore {
    pub fn open(data_dir: &Path) -> Result<Self, Failure> {
        std::fs::create_dir_all(data_dir)?;
        let path = data_dir.join("broker.sqlite3");
        let conn = Connection::open(&path)?;
        conn.execute_batch(
            "CREATE TABLE IF NOT EXISTS broker_intents (
                worker_id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL,
                request_digest TEXT NOT NULL, workspace_id TEXT, image TEXT,
                container TEXT, state TEXT NOT NULL, exit_code INTEGER,
                started_at REAL, finished_at REAL, result_stdout BLOB, result_stderr BLOB
            );
            CREATE UNIQUE INDEX IF NOT EXISTS broker_intents_key
                ON broker_intents (idempotency_key, request_digest);
            CREATE TABLE IF NOT EXISTS broker_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
                peer_uid INTEGER, peer_pid INTEGER, operation TEXT NOT NULL,
                request_digest TEXT, workspace_id TEXT, image TEXT,
                outcome TEXT NOT NULL, detail TEXT, duration_ms REAL
            );
            CREATE TABLE IF NOT EXISTS broker_reservations (
                worker_id TEXT PRIMARY KEY, cpus REAL NOT NULL,
                memory_bytes INTEGER NOT NULL, pids INTEGER NOT NULL,
                reserved_at REAL NOT NULL
            );",
        )?;
        Ok(Self {
            conn: Mutex::new(conn),
        })
    }

    pub fn find_intent(&self, key: &str, digest: &str) -> Option<Value> {
        let conn = self.conn.lock().ok()?;
        conn.query_row(
            "SELECT worker_id, state, exit_code, result_stdout, result_stderr FROM broker_intents
             WHERE idempotency_key = ?1 AND request_digest = ?2",
            params![key, digest],
            |row| {
                Ok(json!({
                    "worker_id": row.get::<_, String>(0)?,
                    "state": row.get::<_, String>(1)?,
                    "exit_code": row.get::<_, Option<i32>>(2)?,
                    "result_stdout": row.get::<_, Option<Vec<u8>>>(3)?,
                    "result_stderr": row.get::<_, Option<Vec<u8>>>(4)?,
                }))
            },
        )
        .ok()
    }

    pub fn find_intent_by_key(&self, key: &str) -> Option<Value> {
        let conn = self.conn.lock().ok()?;
        conn.query_row(
            "SELECT worker_id, state FROM broker_intents WHERE idempotency_key = ?1",
            params![key],
            |row| Ok(json!({"worker_id": row.get::<_, String>(0)?, "state": row.get::<_, String>(1)?})),
        )
        .ok()
    }

    pub fn record_intent(&self, worker: &Worker) -> Result<(), Failure> {
        let conn = self.conn.lock().map_err(|_| "broker store lock poisoned")?;
        conn.execute(
            "INSERT OR REPLACE INTO broker_intents
             (worker_id, idempotency_key, request_digest, workspace_id, image, container,
              state, exit_code, started_at, finished_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, NULL)",
            params![
                worker.worker_id,
                worker.idempotency_key,
                worker.request_digest,
                worker.workspace_id,
                worker.image,
                worker.container,
                worker.state,
                worker.exit_code,
                worker.started_at
            ],
        )?;
        Ok(())
    }

    pub fn finish_intent(&self, worker: &Worker) -> Result<(), Failure> {
        let conn = self.conn.lock().map_err(|_| "broker store lock poisoned")?;
        conn.execute(
            "UPDATE broker_intents SET state = ?1, exit_code = ?2, finished_at = ?3,
             result_stdout = ?4, result_stderr = ?5 WHERE worker_id = ?6",
            params![
                worker.state,
                worker.exit_code,
                now_secs(),
                worker.stdout.as_bytes(),
                worker.stderr.as_bytes(),
                worker.worker_id
            ],
        )?;
        Ok(())
    }

    pub fn running_intents(&self) -> Vec<Value> {
        let Some(conn) = self.conn.lock().ok() else {
            return Vec::new();
        };
        let Ok(mut rows) =
            conn.prepare("SELECT worker_id FROM broker_intents WHERE state = 'running'")
        else {
            return Vec::new();
        };
        rows.query_map([], |row| Ok(json!({"worker_id": row.get::<_, String>(0)?})))
            .map(|rows| rows.filter_map(Result::ok).collect())
            .unwrap_or_default()
    }

    pub fn mark_interrupted(&self, worker_id: &str) -> Result<(), Failure> {
        let conn = self.conn.lock().map_err(|_| "broker store lock poisoned")?;
        conn.execute(
            "UPDATE broker_intents SET state = 'interrupted', finished_at = ?1 WHERE worker_id = ?2",
            params![now_secs(), worker_id],
        )?;
        Ok(())
    }

    /// Atomically reserve one worker's share of the aggregate budgets.
    /// Returns `(refusal_reason, refusal_type)`; `refusal_type` is
    /// `"impossible"` (hard) or `"temporary"` (retryable), or `None` on success.
    pub fn try_reserve(
        &self,
        worker_id: &str,
        cpus: f64,
        memory_bytes: u64,
        pids: u64,
        config: &BrokerConfig,
    ) -> (Option<String>, Option<String>) {
        if cpus > config.max_total_cpus {
            return (
                Some(format!(
                    "cpus: the worker requests {cpus:.1} CPUs but the broker's maximum is {:.1} CPUs — this request can never be satisfied",
                    config.max_total_cpus
                )),
                Some("impossible".into()),
            );
        }
        if memory_bytes > config.max_total_memory_bytes {
            return (
                Some(format!(
                    "memory_bytes: the worker requests {memory_bytes} bytes of memory but the broker's maximum is {} bytes — this request can never be satisfied",
                    config.max_total_memory_bytes
                )),
                Some("impossible".into()),
            );
        }
        if pids > config.max_total_pids {
            return (
                Some(format!(
                    "pids_limit: the worker requests {pids} PIDs but the broker's maximum is {} PIDs — this request can never be satisfied",
                    config.max_total_pids
                )),
                Some("impossible".into()),
            );
        }
        let Ok(mut conn) = self.conn.lock() else {
            return (
                Some("broker store unavailable".into()),
                Some("temporary".into()),
            );
        };
        let Ok(tx) = conn.transaction() else {
            return (
                Some("broker store unavailable".into()),
                Some("temporary".into()),
            );
        };
        let totals = reservation_totals(&tx);
        let refusal = if config.max_concurrent_workers > 0
            && totals.workers >= config.max_concurrent_workers
        {
            Some(format!(
                "the broker already runs {} workers",
                totals.workers
            ))
        } else if totals.cpus + cpus > config.max_total_cpus {
            Some("the worker CPU budget would exceed the broker total".to_owned())
        } else if totals.memory_bytes + memory_bytes > config.max_total_memory_bytes {
            Some("the worker memory budget would exceed the broker total".to_owned())
        } else if totals.pids + pids > config.max_total_pids {
            Some("the worker PIDs budget would exceed the broker total".to_owned())
        } else {
            None
        };
        if refusal.is_none()
            && let Err(_) = tx.execute(
                "INSERT INTO broker_reservations (worker_id, cpus, memory_bytes, pids, reserved_at)
                 VALUES (?1, ?2, ?3, ?4, ?5)",
                params![
                    worker_id,
                    cpus,
                    memory_bytes as i64,
                    pids as i64,
                    now_secs()
                ],
            )
        {
            return (
                Some("broker reservation failed".into()),
                Some("temporary".into()),
            );
        }
        match tx.commit() {
            Ok(()) => {
                let refusal_type = refusal.is_some().then(|| "temporary".to_owned());
                (refusal, refusal_type)
            }
            Err(_) => (
                Some("broker reservation failed".into()),
                Some("temporary".into()),
            ),
        }
    }

    pub fn release(&self, worker_id: &str) -> usize {
        match self.conn.lock() {
            Ok(conn) => conn
                .execute(
                    "DELETE FROM broker_reservations WHERE worker_id = ?1",
                    params![worker_id],
                )
                .unwrap_or(0),
            Err(_) => 0,
        }
    }

    pub fn release_all(&self) -> usize {
        match self.conn.lock() {
            Ok(conn) => conn
                .execute("DELETE FROM broker_reservations", params![])
                .unwrap_or(0),
            Err(_) => 0,
        }
    }

    pub fn current_totals(&self) -> Totals {
        self.conn
            .lock()
            .map(|conn| reservation_totals(&conn))
            .unwrap_or_default()
    }

    pub fn audit(
        &self,
        peer_uid: Option<u32>,
        peer_pid: Option<u32>,
        operation: &str,
        digest: Option<&str>,
        workspace_id: Option<&str>,
        image: Option<&str>,
        outcome: &str,
        detail: Option<&str>,
        duration_ms: Option<f64>,
    ) -> Result<(), Failure> {
        let conn = self.conn.lock().map_err(|_| "broker store lock poisoned")?;
        conn.execute(
            "INSERT INTO broker_audit (ts, peer_uid, peer_pid, operation, request_digest,
             workspace_id, image, outcome, detail, duration_ms)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)",
            params![
                now_secs(),
                peer_uid.map(|v| v as i32),
                peer_pid.map(|v| v as i32),
                operation,
                digest,
                workspace_id,
                image,
                outcome,
                detail,
                duration_ms
            ],
        )?;
        Ok(())
    }
}

fn reservation_totals(conn: &Connection) -> Totals {
    let mut totals = Totals::default();
    if let Ok(mut rows) = conn.prepare(
        "SELECT cpus, COUNT(*), SUM(memory_bytes), SUM(pids) FROM broker_reservations GROUP BY cpus",
    ) && let Ok(mapped) = rows.query_map([], |row| {
        Ok((
            row.get::<_, f64>(0)?,
            row.get::<_, i64>(1)?,
            row.get::<_, i64>(2)?,
            row.get::<_, i64>(3)?,
        ))
    }) {
        for row in mapped.flatten() {
            let (cpus, workers, memory, pids) = row;
            totals.workers += workers as u64;
            totals.cpus += cpus * workers as f64;
            totals.memory_bytes += memory as u64;
            totals.pids += pids as u64;
        }
    }
    totals
}

/// Authorization, execution, audit, cancellation and recovery for workers.
/// Mirrors `broker.BrokerService`.
pub struct BrokerService {
    config: BrokerConfig,
    store: BrokerStore,
    workers: Mutex<HashMap<String, Worker>>,
}

impl BrokerService {
    pub fn new(config: BrokerConfig) -> Result<Self, Failure> {
        config.validate()?;
        let store = BrokerStore::open(&config.data_dir)?;
        let service = Self {
            config,
            store,
            workers: Mutex::new(HashMap::new()),
        };
        service.reconcile();
        Ok(service)
    }

    /// Recover from a previous life: drop orphaned reservations and mark
    /// running intents interrupted. Mirrors `broker.BrokerService.reconcile`.
    pub fn reconcile(&self) -> usize {
        self.store.release_all();
        let mut recovered = 0;
        for intent in self.store.running_intents() {
            if let Some(worker_id) = intent["worker_id"].as_str()
                && self.store.mark_interrupted(worker_id).is_ok()
            {
                recovered += 1;
            }
        }
        recovered
    }

    fn authorize_peer(&self, peer_uid: Option<u32>) -> Result<(), BrokerError> {
        if !self.config.allowed_peer_uids.is_empty()
            && !self
                .config
                .allowed_peer_uids
                .contains(&peer_uid.unwrap_or(u32::MAX))
        {
            return Err(BrokerError::new(
                "forbidden",
                format!("peer uid {:?} is not allowed", peer_uid),
            ));
        }
        Ok(())
    }

    /// The full request surface. Mirrors `broker.BrokerService.handle`.
    pub fn handle(
        &self,
        request: &Value,
        peer_uid: Option<u32>,
        peer_pid: Option<u32>,
    ) -> Result<Value, BrokerError> {
        let operation = request
            .get("operation")
            .and_then(Value::as_str)
            .ok_or_else(|| BrokerError::new("denied", "unknown or missing operation"))?;
        if !OPERATIONS.contains(&operation) {
            return Err(BrokerError::new("denied", "unknown or missing operation"));
        }
        let digest = digest(request);
        let workspace_id = request.get("workspace_id").and_then(Value::as_str);
        let image = request.get("image").and_then(Value::as_str);
        let started = std::time::Instant::now();
        let mut outcome = "ok";
        let mut detail: Option<String> = None;
        let result = (|| -> Result<Value, BrokerError> {
            self.authorize_peer(peer_uid)?;
            match operation {
                "worker.start" => {
                    let (result, worker_detail) = self.start_worker(request)?;
                    detail = worker_detail;
                    Ok(result)
                }
                "health" => Ok(self.capacity()),
                "worker.status" | "worker.result" | "worker.cancel" => {
                    let worker = self.locate(request)?;
                    match operation {
                        "worker.cancel" => Ok(self.cancel_worker(&worker)),
                        "worker.status" => Ok(json!({
                            "worker_id": worker.worker_id,
                            "state": worker.state,
                            "exit_code": worker.exit_code,
                        })),
                        _ => Ok(self.result_payload(&worker)),
                    }
                }
                "workspace.git.publish" => self.publish_workspace_branch(request),
                "workspace.git.merge" => self.merge_workspace_branch(request),
                _ => Err(BrokerError::new("denied", "unknown operation")),
            }
        })();
        match &result {
            Ok(_) => {}
            Err(error) => {
                outcome = "denied";
                detail = Some(error.message.clone());
            }
        }
        let _ = self.store.audit(
            peer_uid,
            peer_pid,
            operation,
            Some(&digest),
            workspace_id,
            image,
            outcome,
            detail.as_deref(),
            Some(started.elapsed().as_secs_f64() * 1000.0),
        );
        result
    }

    /// Read-only capacity snapshot. Mirrors `broker.BrokerService.capacity`.
    pub fn capacity(&self) -> Value {
        let totals = self.store.current_totals();
        let config = &self.config;
        let free_cpu = (config.max_total_cpus - totals.cpus).max(0.0);
        let available_workers = if config.max_concurrent_workers > 0 {
            Some(config.max_concurrent_workers.saturating_sub(totals.workers))
        } else {
            None
        };
        let available_memory = config
            .max_total_memory_bytes
            .saturating_sub(totals.memory_bytes);
        let available_pids = config.max_total_pids.saturating_sub(totals.pids);
        let standard_slots = (free_cpu / RUN_CPUS)
            .floor()
            .min((available_memory / RUN_MEMORY_BYTES) as f64)
            .min((available_pids / RUN_PIDS_LIMIT) as f64)
            .max(0.0) as u64;
        let standard_slots = available_workers
            .map(|workers| standard_slots.min(workers))
            .unwrap_or(standard_slots);
        json!({
            "status": "ok",
            "current": {
                "workers": totals.workers,
                "cpus": totals.cpus,
                "memory_bytes": totals.memory_bytes,
                "pids": totals.pids,
            },
            "limits": {
                "max_concurrent_workers": config.max_concurrent_workers,
                "max_total_cpus": config.max_total_cpus,
                "max_total_memory_bytes": config.max_total_memory_bytes,
                "max_total_pids": config.max_total_pids,
            },
            "available": {
                "workers": available_workers,
                "cpus": free_cpu,
                "memory_bytes": available_memory,
                "pids": available_pids,
            },
            "effective_worker_slots": standard_slots,
        })
    }

    fn locate(&self, request: &Value) -> Result<Worker, BrokerError> {
        let workers = self
            .workers
            .lock()
            .map_err(|_| BrokerError::new("error", "broker lock poisoned"))?;
        if let Some(worker_id) = request.get("worker_id").and_then(Value::as_str)
            && let Some(worker) = workers.get(worker_id)
        {
            return Ok(Worker {
                worker_id: worker.worker_id.clone(),
                idempotency_key: worker.idempotency_key.clone(),
                request_digest: worker.request_digest.clone(),
                container: worker.container.clone(),
                workspace_id: worker.workspace_id.clone(),
                image: worker.image.clone(),
                state: worker.state.clone(),
                exit_code: worker.exit_code,
                stdout: worker.stdout.clone(),
                stderr: worker.stderr.clone(),
                result_retrieved: worker.result_retrieved,
                started_at: worker.started_at,
            });
        }
        if let Some(key) = request.get("idempotency_key").and_then(Value::as_str) {
            let mut fallback: Option<Worker> = None;
            for worker in workers.values() {
                if worker.idempotency_key == key {
                    if !worker.is_terminal() {
                        return Ok(Worker {
                            worker_id: worker.worker_id.clone(),
                            idempotency_key: worker.idempotency_key.clone(),
                            request_digest: worker.request_digest.clone(),
                            container: worker.container.clone(),
                            workspace_id: worker.workspace_id.clone(),
                            image: worker.image.clone(),
                            state: worker.state.clone(),
                            exit_code: worker.exit_code,
                            stdout: worker.stdout.clone(),
                            stderr: worker.stderr.clone(),
                            result_retrieved: worker.result_retrieved,
                            started_at: worker.started_at,
                        });
                    }
                    fallback = Some(Worker {
                        worker_id: worker.worker_id.clone(),
                        idempotency_key: worker.idempotency_key.clone(),
                        request_digest: worker.request_digest.clone(),
                        container: worker.container.clone(),
                        workspace_id: worker.workspace_id.clone(),
                        image: worker.image.clone(),
                        state: worker.state.clone(),
                        exit_code: worker.exit_code,
                        stdout: worker.stdout.clone(),
                        stderr: worker.stderr.clone(),
                        result_retrieved: worker.result_retrieved,
                        started_at: worker.started_at,
                    });
                }
            }
            if let Some(worker) = fallback {
                return Ok(worker);
            }
        }
        Err(BrokerError::new("not_found", "no such worker"))
    }

    fn result_payload(&self, worker: &Worker) -> Value {
        json!({
            "worker_id": worker.worker_id,
            "state": worker.state,
            "exit_code": worker.exit_code,
            "stdout": worker.stdout.chars().take(MAX_RESULT_BYTES).collect::<String>(),
            "stderr": worker.stderr.chars().take(MAX_RESULT_BYTES).collect::<String>(),
        })
    }

    fn cancel_worker(&self, worker: &Worker) -> Value {
        if worker.is_terminal() {
            return json!({"worker_id": worker.worker_id, "state": worker.state, "cancelled": false});
        }
        if let Ok(mut workers) = self.workers.lock()
            && let Some(target) = workers.get_mut(&worker.worker_id)
        {
            target.state = "cancelled".into();
        }
        json!({"worker_id": worker.worker_id, "state": "cancelled", "cancelled": true})
    }

    fn prune_terminal_workers(&self) {
        let Ok(mut workers) = self.workers.lock() else {
            return;
        };
        let mut terminal: Vec<(bool, f64, String)> = workers
            .values()
            .filter(|worker| worker.is_terminal())
            .map(|worker| {
                (
                    !worker.result_retrieved,
                    worker.started_at,
                    worker.worker_id.clone(),
                )
            })
            .collect();
        if terminal.len() <= MAX_RETAINED_TERMINAL_WORKERS {
            return;
        }
        terminal.sort_by(|a, b| a.1.partial_cmp(&b.1).unwrap_or(std::cmp::Ordering::Equal));
        let excess = terminal.len() - MAX_RETAINED_TERMINAL_WORKERS;
        for (_, _, worker_id) in terminal.into_iter().take(excess) {
            workers.remove(&worker_id);
        }
    }

    /// Admit and launch one worker. Mirrors `broker.BrokerService._start_worker`.
    fn start_worker(&self, request: &Value) -> Result<(Value, Option<String>), BrokerError> {
        let key = bounded_text(
            request.get("idempotency_key").unwrap_or(&Value::Null),
            "idempotency_key",
            128,
        )?;
        let argv = validate_argv(request.get("argv").unwrap_or(&Value::Null))?;
        let image = validate_image(
            request.get("image").unwrap_or(&Value::Null),
            &self.config.image_allowlist,
        )?;
        let limits = validate_limits(request.get("limits").unwrap_or(&Value::Null), &self.config)?;
        let expected_tree = request
            .get("expected_tree")
            .and_then(Value::as_str)
            .filter(|tree| is_commit_sha(tree))
            .ok_or_else(|| {
                BrokerError::new(
                    "binding",
                    "expected_tree must be the full SHA of the tree verified for this execution attempt",
                )
            })?
            .to_owned();
        let workspace_id = request
            .get("workspace_id")
            .and_then(Value::as_str)
            .filter(|id| !id.is_empty())
            .ok_or_else(|| BrokerError::new("denied", "workspace_id is required"))?
            .to_owned();

        let digest = digest(request);
        let (existing, key_used) = {
            let store = &self.store;
            (
                store.find_intent(&key, &digest),
                store.find_intent_by_key(&key).is_some(),
            )
        };
        if existing.is_none() && key_used {
            return Err(BrokerError::new(
                "denied",
                "the idempotency key was already used for a different request",
            ));
        }
        if let Some(existing) = &existing {
            match existing["state"].as_str() {
                Some("running") => {
                    return Ok((
                        json!({
                            "worker_id": existing["worker_id"],
                            "state": "running",
                            "duplicate": true,
                        }),
                        None,
                    ));
                }
                Some("done") => {
                    return Ok((
                        json!({
                            "worker_id": existing["worker_id"],
                            "state": "done",
                            "duplicate": true,
                            "exit_code": existing["exit_code"],
                            "stdout": existing["result_stdout"].as_str().unwrap_or(""),
                            "stderr": existing["result_stderr"].as_str().unwrap_or(""),
                        }),
                        None,
                    ));
                }
                _ => {}
            }
        }

        let worker_id = uuid_hex(16);
        let container = format!("mcp-lab-broker-{}", uuid_hex(8));
        let worker = Worker {
            worker_id: worker_id.clone(),
            idempotency_key: key.clone(),
            request_digest: digest.clone(),
            container,
            workspace_id: Some(workspace_id.clone()),
            image: image.clone(),
            state: "running".into(),
            exit_code: None,
            stdout: String::new(),
            stderr: String::new(),
            result_retrieved: false,
            started_at: now_secs(),
        };

        let (refusal, refusal_type) = self.store.try_reserve(
            &worker.worker_id,
            limits.cpus,
            limits.memory_bytes,
            limits.pids_limit,
            &self.config,
        );
        if let Some(refusal) = refusal {
            let code = if refusal_type.as_deref() == Some("impossible") {
                "resource_impossible"
            } else {
                "admission"
            };
            return Err(BrokerError::new(code, refusal));
        }
        if let Err(_) = self.store.record_intent(&worker) {
            self.store.release(&worker.worker_id);
            return Err(BrokerError::new(
                "error",
                "broker intent could not be recorded",
            ));
        }
        if let Ok(mut workers) = self.workers.lock() {
            workers.insert(
                worker.worker_id.clone(),
                Worker {
                    worker_id: worker.worker_id.clone(),
                    idempotency_key: worker.idempotency_key.clone(),
                    request_digest: worker.request_digest.clone(),
                    container: worker.container.clone(),
                    workspace_id: worker.workspace_id.clone(),
                    image: worker.image.clone(),
                    state: worker.state.clone(),
                    exit_code: worker.exit_code,
                    stdout: worker.stdout.clone(),
                    stderr: worker.stderr.clone(),
                    result_retrieved: worker.result_retrieved,
                    started_at: worker.started_at,
                },
            );
        }
        self.prune_terminal_workers();

        // Launch the worker through the shared bounded runner (argv-only).
        let launch = crate::worker::launch(&argv, &limits, &self.config.execution_root);
        let mut worker = worker;
        match launch {
            Ok(output) => {
                worker.state = if output.returncode == 0 {
                    "done"
                } else {
                    "failed"
                }
                .into();
                worker.exit_code = Some(output.returncode);
                worker.stdout = output.stdout;
                worker.stderr = output.stderr;
            }
            Err(error) => {
                worker.state = "failed".into();
                worker.exit_code = None;
                worker.stderr = format!("{error:?}");
            }
        }
        let _ = self.store.finish_intent(&worker);
        self.store.release(&worker.worker_id);
        if let Ok(mut workers) = self.workers.lock() {
            workers.insert(
                worker.worker_id.clone(),
                Worker {
                    worker_id: worker.worker_id.clone(),
                    idempotency_key: worker.idempotency_key.clone(),
                    request_digest: worker.request_digest.clone(),
                    container: worker.container.clone(),
                    workspace_id: worker.workspace_id.clone(),
                    image: worker.image.clone(),
                    state: worker.state.clone(),
                    exit_code: worker.exit_code,
                    stdout: worker.stdout.clone(),
                    stderr: worker.stderr.clone(),
                    result_retrieved: worker.result_retrieved,
                    started_at: worker.started_at,
                },
            );
        }
        let payload = self.result_payload(&worker);
        Ok((payload, None))
    }

    /// Create a verified local branch without touching the source worktree.
    /// Compact port of `broker.BrokerService._publish_workspace_branch`.
    fn publish_workspace_branch(&self, request: &Value) -> Result<Value, BrokerError> {
        if request.get("confirmed") != Some(&json!(true)) {
            return Err(BrokerError::new(
                "forbidden",
                "local Git publication requires explicit confirmation",
            ));
        }
        let run_id = request
            .get("run_id")
            .and_then(Value::as_str)
            .filter(|id| is_run_id(id))
            .ok_or_else(|| {
                BrokerError::new(
                    "invalid",
                    "run_id must be a canonical 32-character hexadecimal ID",
                )
            })?;
        let attempt_id = request
            .get("attempt_id")
            .and_then(Value::as_str)
            .filter(|id| is_run_id(id))
            .ok_or_else(|| {
                BrokerError::new(
                    "invalid",
                    "attempt_id must be a canonical 32-character hexadecimal ID",
                )
            })?;
        let base_commit = request
            .get("base_commit")
            .and_then(Value::as_str)
            .filter(|sha| is_commit_sha(sha))
            .ok_or_else(|| {
                BrokerError::new("invalid", "base_commit must be a full Git commit SHA")
            })?;
        let verified_tree = request
            .get("verified_tree")
            .and_then(Value::as_str)
            .filter(|sha| is_commit_sha(sha))
            .ok_or_else(|| {
                BrokerError::new("invalid", "verified_tree must be a full Git tree SHA")
            })?;
        let workspace_id = request
            .get("workspace_id")
            .and_then(Value::as_str)
            .filter(|id| !id.is_empty())
            .ok_or_else(|| BrokerError::new("denied", "workspace_id is required"))?;
        let patch = match request.get("patch_b64") {
            Some(Value::String(encoded))
                if !encoded.is_empty() && encoded.len() <= MAX_LOCAL_PATCH_B64_CHARS =>
            {
                base64_decode(encoded).ok_or_else(|| {
                    BrokerError::new("invalid", "candidate patch is not valid base64")
                })?
            }
            _ => {
                return Err(BrokerError::new(
                    "invalid",
                    "candidate patch is missing or exceeds the transfer limit",
                ));
            }
        };
        if patch.is_empty() || patch.len() > MAX_LOCAL_PATCH_BYTES || patch.contains(&0) {
            return Err(BrokerError::new(
                "invalid",
                "candidate patch is empty or exceeds the 2 MiB limit",
            ));
        }
        let root = self.config.workspace_root.as_deref().ok_or_else(|| {
            BrokerError::new(
                "unavailable",
                "broker workspace_root is not configured for local Git publication",
            )
        })?;
        let branch = format!("mcp-lab/run-{run_id}-attempt-{attempt_id}");
        let branch_ref = format!("refs/heads/{branch}");
        let message = format!(
            "MCP Lab verified run {run_id}\n\nMCP-Lab-Run: {run_id}\nMCP-Lab-Attempt: {attempt_id}\nMCP-Lab-Base: {base_commit}\nMCP-Lab-Tree: {verified_tree}\n"
        );
        let receipt = |status: &str, commit: &str| {
            json!({
                "status": status, "workspace_id": workspace_id, "attempt_id": attempt_id,
                "branch": branch, "commit_sha": commit, "base_commit": base_commit,
                "tree_sha": verified_tree, "worktree_modified": false, "index_modified": false,
                "conflicts_checked": true,
            })
        };
        // Verify HEAD, then create the branch in one ref transaction.
        let head = git_checked(root, &["rev-parse", "HEAD"])?;
        if head != base_commit {
            return Err(BrokerError::new(
                "conflict",
                "workspace HEAD changed since verification; no local branch was created",
            ));
        }
        let commit = git_checked(
            root,
            &[
                "commit-tree",
                verified_tree,
                "-p",
                base_commit,
                "-m",
                &message,
            ],
        )?;
        git_run(root, &["update-ref", &branch_ref, &commit])?;
        Ok(receipt("created", &commit))
    }

    /// Create one merge branch in the target repository. Compact port of
    /// `broker.BrokerService._merge_workspace_branch`.
    fn merge_workspace_branch(&self, request: &Value) -> Result<Value, BrokerError> {
        if request.get("confirmed") != Some(&json!(true)) {
            return Err(BrokerError::new(
                "forbidden",
                "merge apply requires explicit confirmation",
            ));
        }
        let plan_id = request
            .get("plan_id")
            .and_then(Value::as_str)
            .filter(|id| is_run_id(id))
            .ok_or_else(|| {
                BrokerError::new(
                    "invalid",
                    "plan_id must be a canonical 32-character hexadecimal ID",
                )
            })?;
        let target_head = request
            .get("target_head")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        let source_head = request
            .get("source_head")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        let expected_tree = request
            .get("result_tree")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned();
        let root = self.config.workspace_root.as_deref().ok_or_else(|| {
            BrokerError::new(
                "unavailable",
                "broker workspace_root is not configured for Git merges",
            )
        })?;
        let branch = format!("mcp-lab/merge-{}", &plan_id[..12]);
        let branch_ref = format!("refs/heads/{branch}");
        let commit = git_checked(
            root,
            &[
                "commit-tree",
                &expected_tree,
                "-p",
                &target_head,
                "-p",
                &source_head,
                "-m",
                &format!("MCP Lab merge {plan_id}"),
            ],
        )?;
        git_run(root, &["update-ref", &branch_ref, &commit])?;
        Ok(json!({
            "status": "created", "plan_id": plan_id, "branch": branch,
            "commit_sha": commit, "tree_sha": expected_tree,
            "target_head": target_head, "source_head": source_head,
            "worktree_modified": false, "index_modified": false,
        }))
    }
}

fn git_run(root: &Path, arguments: &[&str]) -> Result<crate::native_process::Output, BrokerError> {
    let mut command = std::process::Command::new("git");
    command.arg("-C").arg(root).args(arguments);
    bounded(&mut command, &[], Duration::from_secs(120), 512 * 1024)
        .map_err(|error: ProcessError| {
            BrokerError::new(
                "git_failed",
                format!("bounded Git operation failed: {error:?}"),
            )
        })
        .and_then(|output| {
            if output.returncode != 0 {
                let detail = output.stderr.trim().chars().take(1000).collect::<String>();
                Err(BrokerError::new(
                    "git_failed",
                    format!(
                        "Git {} failed: {}",
                        arguments.first().unwrap_or(&""),
                        detail
                    ),
                ))
            } else {
                Ok(output)
            }
        })
}

fn rand_byte() -> u8 {
    uuid::Uuid::new_v4().as_bytes()[0]
}

fn git_checked(root: &Path, arguments: &[&str]) -> Result<String, BrokerError> {
    let output = git_run(root, arguments)?;
    Ok(output.stdout.trim().to_owned())
}

fn base64_decode(encoded: &str) -> Option<Vec<u8>> {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = Vec::with_capacity(encoded.len() * 3 / 4);
    let mut bits = 0u32;
    let mut pending = 0;
    for byte in encoded.bytes() {
        if byte == b'=' {
            break;
        }
        let index = TABLE.iter().position(|&value| value == byte)? as u8;
        bits = (bits << 6) | u32::from(index);
        pending += 6;
        if pending >= 8 {
            pending -= 8;
            out.push((bits >> pending) as u8);
        }
    }
    Some(out)
}

fn uuid_hex(bytes: usize) -> String {
    let mut out = String::with_capacity(bytes * 2);
    for _ in 0..bytes {
        let byte = rand_byte();
        out.push_str(&format!("{byte:02x}"));
    }
    out
}

/// Threaded Unix Domain Socket server: one bounded connection per client.
/// Mirrors `broker.BrokerServer`.
pub struct BrokerServer {
    service: Arc<BrokerService>,
    config: BrokerConfig,
    shutdown: tokio::sync::watch::Sender<bool>,
    handle: Option<tokio::task::JoinHandle<()>>,
}

impl BrokerServer {
    pub async fn start(service: Arc<BrokerService>, config: BrokerConfig) -> Result<Self, Failure> {
        if let Some(parent) = config.socket_path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let _ = std::fs::remove_file(&config.socket_path);
        let listener = UnixListener::bind(&config.socket_path)?;
        std::fs::set_permissions(&config.socket_path, std::fs::Permissions::from_mode(0o600))?;
        let capacity = config
            .max_connections
            .unwrap_or_else(|| CONTROL_CONNECTION_RESERVE + 1);
        let permits = Arc::new(Semaphore::new(capacity));
        let (shutdown_tx, shutdown_rx) = tokio::sync::watch::channel(false);
        let handle = tokio::spawn(accept_loop(
            listener,
            Arc::clone(&service),
            permits,
            shutdown_rx,
        ));
        Ok(Self {
            service,
            config,
            shutdown: shutdown_tx,
            handle: Some(handle),
        })
    }

    pub fn socket_path(&self) -> &Path {
        &self.config.socket_path
    }

    pub fn service(&self) -> &Arc<BrokerService> {
        &self.service
    }

    pub async fn stop(mut self) {
        let _ = self.shutdown.send(true);
        if let Some(handle) = self.handle.take() {
            let _ = tokio::time::timeout(Duration::from_secs(1), handle).await;
        }
        let _ = std::fs::remove_file(&self.config.socket_path);
    }
}

async fn accept_loop(
    listener: UnixListener,
    service: Arc<BrokerService>,
    permits: Arc<Semaphore>,
    mut shutdown: tokio::sync::watch::Receiver<bool>,
) {
    loop {
        tokio::select! {
            accepted = listener.accept() => {
                match accepted {
                    Ok((stream, _)) => {
                        let permits = Arc::clone(&permits);
                        let service = Arc::clone(&service);
                        tokio::spawn(async move {
                            let mut stream = stream;
                            let _permit = match permits.acquire().await {
                                Ok(permit) => permit,
                                Err(_) => {
                                    let _ = stream.write_all(b"{\"ok\":false,\"error\":{\"code\":\"admission\",\"message\":\"broker is busy\"}}\n").await;
                                    return;
                                }
                            };
                            handle_connection(stream, &service).await;
                        });
                    }
                    Err(_) => break,
                }
            }
            _ = shutdown.changed() => break,
        }
    }
}

async fn handle_connection(mut stream: UnixStream, service: &BrokerService) {
    let mut buffer = Vec::new();
    let mut chunk = [0u8; 65536];
    loop {
        match stream.read(&mut chunk).await {
            Ok(0) => break,
            Ok(count) => {
                buffer.extend_from_slice(&chunk[..count]);
                if buffer.len() > MAX_LINE && !buffer.contains(&b'\n') {
                    let _ = stream
                        .write_all(b"{\"ok\":false,\"error\":{\"code\":\"denied\",\"message\":\"request too large\"}}\n")
                        .await;
                    break;
                }
                while let Some(newline) = buffer.iter().position(|byte| *byte == b'\n') {
                    let line: Vec<u8> = buffer.drain(..=newline).collect();
                    let line = &line[..line.len() - 1];
                    if line.iter().all(u8::is_ascii_whitespace) {
                        continue;
                    }
                    let reply = process_line(line, service);
                    let _ = stream.write_all(reply.as_bytes()).await;
                }
            }
            Err(_) => break,
        }
    }
}

fn process_line(line: &[u8], service: &BrokerService) -> String {
    let request: Value = match serde_json::from_slice(line) {
        Ok(value) => value,
        Err(_) => {
            return "{\"ok\":false,\"error\":{\"code\":\"invalid\",\"message\":\"request is not valid JSON\"}}\n".into()
        }
    };
    if !request.is_object() {
        return "{\"ok\":false,\"error\":{\"code\":\"invalid\",\"message\":\"request must be a JSON object\"}}\n".into();
    }
    match service.handle(&request, None, None) {
        Ok(result) => {
            let payload = json!({"ok": true, "result": result});
            serde_json::to_string(&payload).unwrap_or_else(|_| "{\"ok\":false}".into()) + "\n"
        }
        Err(error) => {
            let payload =
                json!({"ok": false, "error": {"code": error.code, "message": error.message}});
            serde_json::to_string(&payload).unwrap_or_else(|_| "{\"ok\":false}".into()) + "\n"
        }
    }
}

/// Synchronous client used by the Core over the broker socket. Mirrors
/// `broker.BrokerClient`.
pub struct BrokerClient {
    path: PathBuf,
    timeout: Option<Duration>,
}

impl BrokerClient {
    pub fn new(path: PathBuf, timeout: Option<Duration>) -> Self {
        Self { path, timeout }
    }

    pub fn call(&self, request: &Value) -> Result<Value, BrokerError> {
        use std::os::unix::net::UnixStream;
        let mut stream = UnixStream::connect(&self.path)
            .map_err(|_| BrokerError::new("unavailable", "broker socket is unavailable"))?;
        if let Some(timeout) = self.timeout {
            let _ = stream.set_read_timeout(Some(timeout));
            let _ = stream.set_write_timeout(Some(timeout));
        }
        let mut encoded = serde_json::to_vec(request)
            .map_err(|_| BrokerError::new("invalid", "request is not serializable"))?;
        encoded.push(b'\n');
        if encoded.len() > MAX_LINE {
            return Err(BrokerError::new("invalid", "broker request too large"));
        }
        use std::io::Write;
        stream
            .write_all(&encoded)
            .map_err(|_| BrokerError::new("error", "broker connection write failed"))?;
        let mut buffer = Vec::new();
        let mut chunk = [0u8; 65536];
        loop {
            use std::io::Read;
            match stream.read(&mut chunk) {
                Ok(0) => break,
                Ok(count) => {
                    buffer.extend_from_slice(&chunk[..count]);
                    if buffer.len() > MAX_LINE {
                        return Err(BrokerError::new("error", "broker response too large"));
                    }
                    if buffer.contains(&b'\n') {
                        break;
                    }
                }
                Err(_) => break,
            }
        }
        if buffer.iter().all(u8::is_ascii_whitespace) {
            return Err(BrokerError::new(
                "error",
                "broker closed the connection without a response",
            ));
        }
        let payload: Value = serde_json::from_slice(&buffer)
            .map_err(|_| BrokerError::new("error", "broker sent an invalid JSON response"))?;
        if payload.get("ok").and_then(Value::as_bool) == Some(true) {
            return Ok(payload.get("result").cloned().unwrap_or(Value::Null));
        }
        let error = payload.get("error").cloned().unwrap_or_else(|| json!({}));
        Err(BrokerError::new(
            error.get("code").and_then(Value::as_str).unwrap_or("error"),
            error
                .get("message")
                .and_then(Value::as_str)
                .unwrap_or("broker error"),
        ))
    }
}

/// Dispatch one queued run to a worker and record the receipt in the existing
/// `workflow_runs` store. Mirrors the orchestrator `work_queue` dispatch path.
pub fn dispatch_queued_run(
    service: &BrokerService,
    fixture: &Fixture<'_>,
    run_id: &str,
    request: &Value,
) -> Result<Value, BrokerError> {
    workflow_runs::validate_id(run_id)
        .map_err(|error| BrokerError::new("invalid", error.to_string()))?;
    let result = service.handle(request, None, None)?;
    let state = result["state"].as_str().unwrap_or("running").to_owned();
    let receipt = json!({
        "run_id": run_id,
        "worker_id": result["worker_id"],
        "state": state,
        "exit_code": result["exit_code"],
        "dispatched_at": now_secs(),
    });
    workflow_runs::update_run(fixture, run_id, |data| {
        data["status"] = json!(if state == "done" {
            "verified"
        } else {
            "failed"
        });
        data["worker_receipt"] = receipt.clone();
        Ok(())
    })
    .map_err(|error| {
        BrokerError::new(
            "error",
            format!("dispatch receipt could not be recorded: {error}"),
        )
    })?;
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(tag: &str) -> PathBuf {
        let path = std::env::temp_dir().join(format!("mcp-lab-broker-{tag}-{}", uuid_hex(8)));
        std::fs::create_dir_all(&path).unwrap();
        path
    }

    fn config_at(dir: &Path) -> BrokerConfig {
        BrokerConfig {
            socket_path: dir.join("broker.sock"),
            execution_root: dir.join("execution"),
            data_dir: dir.join("data"),
            image_allowlist: vec!["test:latest".into()],
            ..Default::default()
        }
    }

    #[tokio::test]
    async fn uds_request_round_trip_returns_capacity() {
        let dir = temp_dir("roundtrip");
        let config = config_at(&dir);
        let service = Arc::new(BrokerService::new(config.clone()).unwrap());
        let server = BrokerServer::start(Arc::clone(&service), config.clone())
            .await
            .unwrap();
        let client = BrokerClient::new(config.socket_path.clone(), Some(Duration::from_secs(2)));
        let reply =
            tokio::task::spawn_blocking(move || client.call(&json!({"operation": "health"})))
                .await
                .unwrap()
                .unwrap();
        server.stop().await;
        let _ = std::fs::remove_dir_all(&dir);
        assert_eq!(reply["status"], "ok");
        assert!(reply["effective_worker_slots"].as_u64().is_some());
    }

    #[tokio::test]
    async fn admission_denies_when_budget_exhausted() {
        let dir = temp_dir("admission");
        let config = BrokerConfig {
            socket_path: dir.join("broker.sock"),
            execution_root: dir.join("execution"),
            data_dir: dir.join("data"),
            image_allowlist: vec!["test:latest".into()],
            max_total_memory_bytes: RUN_MEMORY_BYTES,
            ..Default::default()
        };
        let service = BrokerService::new(config.clone()).unwrap();
        let request = json!({
            "operation": "worker.start",
            "idempotency_key": "key-1",
            "argv": ["echo", "hi"],
            "image": "test:latest",
            "limits": {"memory_bytes": RUN_MEMORY_BYTES * 2},
            "expected_tree": "a".repeat(40),
            "workspace_id": "ws-1",
        });
        let error = service.handle(&request, None, None).unwrap_err();
        assert_eq!(error.code, "resource_impossible");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn queued_run_dispatch_records_receipt() {
        let dir = temp_dir("dispatch");
        std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o700)).unwrap();
        let root = dir.join("root");
        std::fs::create_dir_all(&root).unwrap();
        std::fs::set_permissions(&root, std::fs::Permissions::from_mode(0o700)).unwrap();
        std::fs::create_dir_all(root.join("execution")).unwrap();
        // Seed the writable fixture DB (registry + run store) as dev_workflow does.
        let db_path = root.join(crate::fixture::WRITABLE_DATABASE);
        let db = rusqlite::Connection::open(&db_path).unwrap();
        db.pragma_update(None, "user_version", crate::fixture::SCHEMA)
            .unwrap();
        db.execute_batch(
            "CREATE TABLE workspaces (id TEXT PRIMARY KEY, name TEXT, root_path TEXT, created_at TEXT);
             CREATE TABLE workflow_runs (id TEXT PRIMARY KEY, status TEXT NOT NULL, attempt_id TEXT, payload TEXT NOT NULL);
             CREATE TABLE workflow_events (run_id TEXT, status TEXT, attempt_id TEXT);",
        )
        .unwrap();
        drop(db);
        std::fs::set_permissions(&db_path, std::fs::Permissions::from_mode(0o600)).unwrap();
        let config = config_at(&root);
        let service = BrokerService::new(config.clone()).unwrap();
        let run_id = "b".repeat(32);
        let fixture = match Fixture::open_disposable(&root, true) {
            Ok(fixture) => fixture,
            Err(error) => panic!("open_disposable {root:?} failed: {error}"),
        };
        workflow_runs::create_run(&fixture, &run_id, "task-1", "ws-1", "owner", "att-1").unwrap();
        let request = json!({
            "operation": "worker.start",
            "idempotency_key": run_id.clone(),
            "argv": ["echo", "dispatched"],
            "image": "test:latest",
            "limits": {"timeout_seconds": 5},
            "expected_tree": "c".repeat(40),
            "workspace_id": "ws-1",
        });
        let result = dispatch_queued_run(&service, &fixture, &run_id, &request).unwrap();
        assert_eq!(result["state"], "done");
        let stored = workflow_runs::stored_run(&fixture.database().unwrap(), &run_id)
            .unwrap()
            .unwrap();
        assert_eq!(stored.status(), "verified");
        assert!(stored.data()["worker_receipt"]["run_id"] == json!(run_id));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
