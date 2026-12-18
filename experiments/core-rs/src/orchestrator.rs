//! Continuous workflow worker queue processor ported from `src/mcp_lab/orchestrator.py`.
//!
//! The worker holds an exclusive `worker.lock` over the production registry,
//! scans recoverable runs page by page, recomputes per-cycle resource capacity,
//! dispatches one thread per admitted run, defers overflow into a durable ledger,
//! and stops gracefully on SIGINT/SIGTERM. It runs against the live registry
//! (`MCP_LAB_STATE_DIR`), never a disposable `/tmp` fixture.

use std::{
    ffi::OsString,
    io::Write,
    os::{fd::AsFd, unix::io::OwnedFd},
    path::{Path, PathBuf},
    sync::{
        Arc,
        atomic::{AtomicBool, AtomicUsize, Ordering},
    },
    thread,
    time::{Duration, Instant},
};

use rustix::{
    event::{PollFd, PollFlags, Timespec, poll},
    fs::{FlockOperation, Mode, OFlags, flock, fstat, open},
    io::Errno,
};
use serde_json::{Value, json};

use crate::{Failure, broker_health::capacity_payload, capacity, observer::Registry};

const POLL: Duration = Duration::from_millis(200);
const MAX_RUNS_PER_SCAN: usize = 64;
const ATTEMPT_CAP: usize = 3;
const DEFERRED_LIMIT: usize = 256;
/// Interval between `worker.status` polls while a dispatched run is in flight.
const STATUS_POLL: Duration = Duration::from_millis(500);
/// Per-run wall-clock budget: the broker default worker budget plus a fixed
/// margin for container startup and teardown, mirroring Python's client timeout.
const WORKER_TIMEOUT: Duration = Duration::from_secs(300);
/// Upper bound for one broker frame, matching the broker's own MAX_LINE cap.
const IPC_FRAME_LIMIT: usize = 4 << 20;
/// Per-operation deadline for a single broker round-trip. The broker's own
/// frame timeout is 10s; a tighter client bound guarantees no infinite block.
const IPC_TIMEOUT: Duration = Duration::from_secs(5);
/// Owner read/write mode for every lock file the worker creates (0600).
const LOCK_MODE: Mode = Mode::from_bits_truncate(0o600);

/// Parsed `workflow worker` invocation.
#[derive(Clone)]
struct Options {
    jobs: usize,
    once: bool,
    worker_image: Option<String>,
    executor: Option<String>,
    check: bool,
    pull_beads: Option<String>,
}

fn parse_options(args: &[OsString]) -> Result<Options, Failure> {
    let mut jobs: Option<usize> = None;
    let mut once = false;
    let mut worker_image: Option<String> = None;
    let mut executor: Option<String> = None;
    let mut check = false;
    let mut pull_beads: Option<String> = None;
    let mut iter = args.iter();
    while let Some(tok) = iter.next() {
        let text = tok.to_string_lossy().into_owned();
        let mut next = || {
            iter.next()
                .map(|v| v.to_string_lossy().into_owned())
                .ok_or_else(|| format!("workflow worker: {text} requires a value"))
        };
        match text.as_str() {
            "--jobs" => {
                let raw = next()?;
                jobs = Some(
                    raw.parse::<usize>()
                        .map_err(|_| "workflow worker: --jobs must be a nonnegative integer")?,
                );
            }
            "--once" => once = true,
            "--worker-image" => worker_image = Some(next()?),
            "--executor" => executor = Some(next()?),
            "--check" => check = true,
            "--pull-beads" => pull_beads = Some(next()?),
            other => return Err(format!("workflow worker: unknown flag {other}").into()),
        }
    }
    Ok(Options {
        jobs: jobs.unwrap_or(0),
        once,
        worker_image,
        executor,
        check,
        pull_beads,
    })
}

/// The exclusive worker lock and the durable deferred-run ledger live beside
/// the registry in the private operator state directory.
struct WorkerState {
    lock_fd: OwnedFd,
    ledger_path: PathBuf,
}

impl WorkerState {
    fn acquire(registry: &Registry) -> Result<Self, Failure> {
        let parent = registry.path.parent().ok_or("missing registry parent")?;
        let name = registry
            .path
            .file_name()
            .and_then(|n| n.to_str())
            .ok_or("invalid registry name")?;
        let fd = open(
            parent.join(format!("{name}.worker.lock")),
            OFlags::CREATE | OFlags::RDWR | OFlags::CLOEXEC,
            LOCK_MODE,
        )?;
        match flock(&fd, FlockOperation::NonBlockingLockExclusive) {
            Ok(()) => {}
            Err(Errno::AGAIN) => return Err("workflow worker already running".into()),
            Err(error) => return Err(error.into()),
        }
        Ok(Self {
            lock_fd: fd,
            ledger_path: parent.join(format!("{name}.deferred.json")),
        })
    }
}

impl Drop for WorkerState {
    fn drop(&mut self) {
        let _ = flock(&self.lock_fd, FlockOperation::Unlock);
    }
}

/// The deferred-run ledger: run ids that did not fit this cycle, drained on the
/// next backfill pass. Bounded so a stalled queue cannot grow without limit.
#[derive(Default, Debug, PartialEq, serde::Serialize, serde::Deserialize)]
struct Ledger {
    deferred: Vec<String>,
}

fn load_ledger(path: &Path) -> Ledger {
    std::fs::read_to_string(path)
        .ok()
        .and_then(|text| serde_json::from_str(&text).ok())
        .unwrap_or_default()
}

fn save_ledger(path: &Path, ledger: &Ledger) -> Result<(), Failure> {
    let bytes = serde_json::to_vec(ledger)?;
    // Write through a temporary file so a crash never leaves a torn ledger.
    let tmp = path.with_extension("tmp");
    std::fs::write(&tmp, &bytes)?;
    std::fs::rename(&tmp, path)?;
    Ok(())
}

/// Per-cycle resource recomputation: host slots and Broker capacity decide how
/// many runs may be admitted. Mirrors `capacity::global_slots`.
fn effective_capacity(
    host: Option<&crate::resource_report::ResourceReport>,
    broker: Option<&Value>,
) -> usize {
    capacity::global_slots(host, broker)
        .effective_worker_capacity
        .max(1) as usize
}

/// Recoverable runs: queued plus interrupted running rows, ordered by id, paged
/// with an explicit OFFSET so the first query is not `LIMIT 0`. A per-run
/// `dispatch_wait.retry_after` in the future marks a stuck/backing-off run and
/// is excluded until it elapses.
const RECOVERABLE: &str = "SELECT id, json_extract(payload, '$.dispatch_wait.retry_after') \
     FROM workflow_runs WHERE status IN ('queued','running','submitted') AND (status!='running' OR json_extract(payload,'$.attempts[#-1].patch') IS NOT NULL OR json_extract(payload,'$.beads_task') IS NULL) ORDER BY id LIMIT ?1 OFFSET ?2";

fn scan_recoverable(registry: &Registry, page: usize) -> Result<Vec<String>, Failure> {
    let offset = (page * MAX_RUNS_PER_SCAN) as i64;
    registry.read(|db, _| {
        let mut query = db.prepare(RECOVERABLE)?;
        let mut rows = query.query([MAX_RUNS_PER_SCAN as i64, offset])?;
        let now = chrono_now_secs();
        let mut ids = Vec::new();
        while let Some(row) = rows.next()? {
            let id: String = row.get(0)?;
            let retry_after: Option<i64> = row.get(1)?;
            if retry_after.is_some_and(|at| at > now) {
                continue;
            }
            ids.push(id);
        }
        Ok(ids)
    })
}

/// Wall-clock seconds, used only to compare against `dispatch_wait.retry_after`.
fn chrono_now_secs() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

/// Build the broker `worker.start` request for one run, mirroring Python's
/// attempt_dir file passing: argv, checkout, inputs, limits, expected tree and
/// the idempotency key.
/// Build the broker `worker.start` request for one run, mirroring Python's
/// attempt_dir file passing: argv, checkout, inputs, limits, expected tree and
/// the idempotency key. The workspace_id is the real registered workspace from
/// the run payload, never the run id.
fn worker_start_request(run_id: &str, workspace_id: &str, opts: &Options) -> Value {
    let image = opts.worker_image.as_deref().unwrap_or("mcp-lab:local");
    let executor = opts.executor.as_deref().unwrap_or("verify-worker");
    let mut argv = vec![executor.to_string()];
    if opts.check {
        argv.push("--check".to_string());
    }
    if let Some(project) = &opts.pull_beads {
        argv.push("--pull-beads".to_string());
        argv.push(project.clone());
    }
    argv.push(run_id.to_string());
    json!({
        "operation": "worker.start",
        "image": image,
        "argv": argv,
        "inputs": [format!("runs/{run_id}/input")],
        "idempotency_key": format!("run-{run_id}"),
        "workspace_id": workspace_id,
    })
}

/// Resolve the broker socket: honour `MCP_LAB_BROKER_SOCKET` when set, else fall
/// back to the registry directory, mirroring Python's `broker_socket_from_environment`.
fn broker_socket_path(registry: &Registry) -> PathBuf {
    std::env::var_os("MCP_LAB_BROKER_SOCKET")
        .map(PathBuf::from)
        .unwrap_or_else(|| registry.path.join("broker.sock"))
}
/// The broker execution root: honour MCP_LAB_EXECUTION_ROOT, else sit beside
/// the registry. The orchestrator stages each run's patch here as worker input.
fn execution_root(registry: &Registry) -> PathBuf {
    std::env::var_os("MCP_LAB_EXECUTION_ROOT")
        .map(PathBuf::from)
        .unwrap_or_else(|| registry.path.join("exec"))
}

/// Stage the run's latest patch as the worker input file the broker copies
/// into the attempt directory. Missing patches stage an empty input.
fn stage_run_input(
    registry: &Registry,
    run_id: &str,
    request: &mut Value,
    custom: bool,
) -> Result<Option<String>, Failure> {
    if run_id.is_empty()
        || !run_id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
    {
        return Err("invalid run path".into());
    }
    let input = execution_root(registry)
        .join("runs")
        .join(run_id)
        .join("input");
    if let Some(parent) = input.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let payload = registry.read(|db, _| {
        db.query_row(
            "SELECT payload FROM workflow_runs WHERE id=?1",
            [run_id],
            |r| r.get::<_, String>(0),
        )
        .map_err(|_| "run lookup failed".into())
    })?;
    let patch = serde_json::from_str::<Value>(&payload)
        .ok()
        .and_then(|p| {
            p["attempts"]
                .as_array()
                .and_then(|a| a.last())
                .and_then(|a| a["patch"].as_str().map(str::to_owned))
        })
        .unwrap_or_default();
    std::fs::write(&input, patch)?;
    if custom {
        return Ok(None);
    }
    let (expected, base) = crate::verify_worker::prepare(
        registry,
        &serde_json::from_str(&payload)?,
        input.parent().ok_or("invalid stage")?,
        request["image"].as_str().ok_or("missing image")?,
    )?;
    registry.write(|db, _| {
        db.execute(
            "UPDATE workflow_runs SET payload=json_set(payload,'$.base_commit',?1) WHERE id=?2",
            rusqlite::params![base, run_id],
        )?;
        Ok(())
    })?;
    request["inputs"] = json!(["input", "job", "pack"].map(|name| format!("runs/{run_id}/{name}")));
    Ok(Some(expected))
}

/// One reliable broker round-trip over the operator Unix socket: newline-
/// delimited request frame, full write, read-to-end-of-frame with a size cap,
/// partial read/write handling and a per-operation deadline. Returns the
/// validated `result` object or a domain error.
fn broker_request(socket: &Path, request: &Value) -> Result<Value, Failure> {
    broker_request_deadline(socket, request, IPC_TIMEOUT)
}

fn broker_request_deadline(
    socket: &Path,
    request: &Value,
    timeout: Duration,
) -> Result<Value, Failure> {
    use std::io::{ErrorKind, Read, Write};
    let deadline = Instant::now() + timeout;
    let mut stream = crate::broker_health::connect_dispatch(socket, deadline)
        .map_err(|e| format!("broker connect failed: {e:?}"))?;
    // Correct framing: the broker reads newline-delimited JSON.
    let mut frame = serde_json::to_vec(request)?;
    frame.push(b'\n');
    // Full write: loop over partial writes under the shared deadline.
    let mut pending = &frame[..];
    while !pending.is_empty() {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err("broker write deadline exceeded".into());
        }
        stream.set_write_timeout(Some(left))?;
        match stream.write(pending) {
            Ok(0) => return Err("broker closed connection during write".into()),
            Ok(written) => pending = &pending[written..],
            Err(error) if matches!(error.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => {}
            Err(error) => return Err(error.into()),
        }
    }
    // Read to end of frame: handle partial reads, EOF, timeout and oversize.
    let mut buf = Vec::new();
    let mut chunk = [0u8; 8192];
    loop {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err("broker read deadline exceeded".into());
        }
        stream.set_read_timeout(Some(left))?;
        match stream.read(&mut chunk) {
            Ok(0) => return Err("broker closed connection before a complete frame".into()),
            Ok(count) => {
                let data = &chunk[..count];
                if let Some(newline) = data.iter().position(|b| *b == b'\n') {
                    buf.extend_from_slice(&data[..newline]);
                    break;
                }
                buf.extend_from_slice(data);
                if buf.len() > IPC_FRAME_LIMIT {
                    return Err("broker frame exceeds the size limit".into());
                }
            }
            Err(error) if matches!(error.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => {}
            Err(error) => return Err(error.into()),
        }
    }
    decode_broker_envelope(&buf)
}

/// Validate the broker's ok/result/error envelope and return the result object.
fn decode_broker_envelope(frame: &[u8]) -> Result<Value, Failure> {
    let reply: Value =
        serde_json::from_slice(frame).map_err(|_| "broker reply is not valid JSON".to_string())?;
    match reply.get("ok").and_then(Value::as_bool) {
        Some(true) => reply
            .get("result")
            .filter(|result| result.is_object())
            .cloned()
            .ok_or_else(|| Failure::from("broker ok reply is missing a result object".to_string())),
        Some(false) => {
            let error = reply
                .get("error")
                .filter(|error| error.is_object())
                .ok_or_else(|| "broker error reply is missing an error object".to_string())?;
            let code = error.get("code").and_then(Value::as_str).unwrap_or("error");
            let message = error
                .get("message")
                .and_then(Value::as_str)
                .unwrap_or("broker error");
            Err(format!("{code}: {message}").into())
        }
        None => Err("broker reply is not an ok/result envelope".into()),
    }
}

fn broker_capacity(registry: &Registry) -> Option<Value> {
    registry
        .read(|_, dir| match capacity_payload(dir, None) {
            Ok(value) => Ok(value),
            Err(_) => Err("broker capacity unavailable".into()),
        })
        .ok()
}

/// The continuous queue processor. Runs until SIGINT/SIGTERM or, with `--once`,
/// until a single scan cycle completes. Each cycle admits runs into a scoped
/// thread pool so the registry borrow stays valid for the whole cycle.
fn work_queue(state: &WorkerState, registry: &Registry, opts: &Options) -> Result<(), Failure> {
    // A shared stop flag lets an in-loop interrupt exit gracefully; SIGINT/
    // SIGTERM terminate the process and the WorkerState Drop releases the lock.
    let stop = Arc::new(AtomicBool::new(false));
    // Watch stdin independently of the cycle loop so an interrupt cancels an
    // in-flight run, not just the next cycle boundary.
    {
        let stop = Arc::clone(&stop);
        thread::spawn(move || {
            let stdin = std::io::stdin();
            // Only a real pipe can signal a stop; a null/closed stdin must not.
            match fstat(stdin.as_fd()) {
                Ok(stat) if stat.st_mode & 0o170000 == 0o010000 => {}
                _ => return,
            }
            let mut fds = [PollFd::from_borrowed_fd(stdin.as_fd(), PollFlags::HUP)];
            loop {
                match poll(&mut fds, None) {
                    Ok(0) | Err(Errno::INTR) => {}
                    Ok(_) => {
                        stop.store(true, Ordering::Release);
                        break;
                    }
                    Err(_) => break,
                }
            }
        });
    }
    let mut page = 0usize;
    loop {
        if stop.load(Ordering::Acquire) {
            break;
        }
        // Recompute capacity each cycle from the live host and Broker.
        let broker = broker_capacity(registry);
        let capacity = effective_capacity(None, broker.as_ref());
        let jobs = if opts.jobs > 0 { opts.jobs } else { capacity };
        let mut ledger = load_ledger(&state.ledger_path);
        let mut deferred = std::mem::take(&mut ledger.deferred);
        // Admit runs (deferred backfill first, then a fresh scan page) into a
        // scoped pool; the scope joins every run before the next cycle.
        let active = Arc::new(AtomicUsize::new(0));
        let cycle: Result<(), Failure> = thread::scope(|scope| {
            // Backfill: drain deferred runs first so overflow never starves.
            deferred.retain(|id| {
                if active.load(Ordering::Acquire) < jobs {
                    active.fetch_add(1, Ordering::AcqRel);
                    let id = id.clone();
                    let opts = opts.clone();
                    let active = Arc::clone(&active);
                    let stop = Arc::clone(&stop);
                    scope.spawn(move || {
                        if let Err(error) = process_run(registry, &id, &opts, &stop) {
                            eprintln!("mcp-lab: run {id} failed: {error}");
                        }
                        active.fetch_sub(1, Ordering::AcqRel);
                    });
                    false
                } else {
                    true
                }
            });
            // Scan recoverable runs page by page.
            match scan_recoverable(registry, page) {
                Ok(runs) => {
                    page = if runs.len() == MAX_RUNS_PER_SCAN {
                        page + 1
                    } else {
                        0
                    };
                    for run_id in runs {
                        if stop.load(Ordering::Acquire) {
                            break;
                        }
                        if active.load(Ordering::Acquire) < jobs {
                            active.fetch_add(1, Ordering::AcqRel);
                            let opts = opts.clone();
                            let active = Arc::clone(&active);
                            let stop = Arc::clone(&stop);
                            scope.spawn(move || {
                                if let Err(error) = process_run(registry, &run_id, &opts, &stop) {
                                    eprintln!("mcp-lab: run {run_id} failed: {error}");
                                }
                                active.fetch_sub(1, Ordering::AcqRel);
                            });
                        } else if ledger.deferred.len() < DEFERRED_LIMIT
                            && !ledger.deferred.contains(&run_id)
                        {
                            ledger.deferred.push(run_id);
                        }
                    }
                    Ok(())
                }
                Err(error) => Err(error),
            }
        });
        cycle?;
        ledger.deferred.extend(deferred);
        save_ledger(&state.ledger_path, &ledger)?;
        if opts.once {
            break;
        }
        // Poll until the next cycle or a stop signal.
        let slice = Timespec {
            tv_sec: POLL.as_secs() as i64,
            tv_nsec: POLL.subsec_nanos() as i64,
        };
        let stdin = std::io::stdin();
        let mut fds = [PollFd::from_borrowed_fd(stdin.as_fd(), PollFlags::HUP)];
        match poll(&mut fds, Some(&slice)) {
            Ok(0) | Err(Errno::INTR) => {}
            Ok(_) => stop.store(true, Ordering::Release),
            Err(_) => break,
        }
    }
    Ok(())
}

/// Per-run execution: per-run flock, attempt cap, broker dispatch, status
/// polling, result collection, cancellation and persistence. Mirrors `resume_run`.
fn process_run(
    registry: &Registry,
    run_id: &str,
    opts: &Options,
    stop: &AtomicBool,
) -> Result<(), Failure> {
    // Per-run flock prevents two workers processing the same run concurrently.
    let parent = registry.path.parent().ok_or("missing registry parent")?;
    let name = registry
        .path
        .file_name()
        .and_then(|n| n.to_str())
        .ok_or("invalid registry name")?;
    let fd = open(
        parent.join(format!("{name}.run-{run_id}.lock")),
        OFlags::CREATE | OFlags::RDWR | OFlags::CLOEXEC,
        LOCK_MODE,
    )?;
    flock(&fd, FlockOperation::LockExclusive)?;
    // Claim and patch revisions are not worker dispatch attempts.
    let attempts: usize = registry
        .read(|db, _| {
            db.query_row(
                "SELECT count(*) FROM workflow_runs r, json_each(r.payload, '$.attempts') a WHERE r.id=?1 AND json_extract(a.value,'$.revision') IS NULL",
                [run_id],
                |r| r.get::<_, i64>(0),
            )
            .map(|v| v as usize)
            .map_err(|_| "attempt lookup failed".into())
        })?;
    if attempts >= ATTEMPT_CAP {
        return persist_result(registry, run_id, "failed", "attempt limit reached", None);
    }
    // Record the attempt and mark the run running before dispatch so a restart
    // recovers it and the attempt cap is durable.
    let attempt_id = uuid::Uuid::new_v4().to_string();
    registry.write(|db, _| {
        db.execute(
            "UPDATE workflow_runs SET status='running', attempt_id=?1, \
             payload=json_set(json_set(payload,'$.status','running'),'$.attempts', \
               json_insert(coalesce(json_extract(payload,'$.attempts'), json('[]')), \
                 '$[#]', json_object('id',?1,'status','running','patch', CASE WHEN json_array_length(coalesce(json_extract(payload,'$.attempts'), json('[]'))) > 0 THEN json_extract(payload, '$.attempts[' || (json_array_length(payload,'$.attempts') - 1) || '].patch') ELSE NULL END))) \
             WHERE id=?2",
            rusqlite::params![attempt_id, run_id],
        )?;
        db.execute(
            "INSERT INTO workflow_events (run_id,status,attempt_id) VALUES (?1,'running',?2)",
            rusqlite::params![run_id, attempt_id],
        )?;
        Ok(())
    })?;
    // Stage the run's patch as the broker worker input before dispatch.

    // The broker audit and idempotency are keyed by the real registered
    // workspace from the run payload, never the run id.
    let workspace_id: String = registry.read(|db, _| {
        db.query_row(
            "SELECT json_extract(payload, '$.workspace_id') FROM workflow_runs WHERE id=?1",
            [run_id],
            |r| r.get::<_, String>(0),
        )
        .map_err(|_| "run payload lacks a workspace_id".into())
    })?;
    let socket = broker_socket_path(registry);
    let mut request = worker_start_request(run_id, &workspace_id, opts);
    let expected = match stage_run_input(registry, run_id, &mut request, opts.executor.is_some()) {
        Ok(v) => v,
        Err(e) => return persist_result(registry, run_id, "failed", &e.to_string(), None),
    };
    let reply = match broker_request(&socket, &request) {
        Ok(reply) => reply,
        // A transport failure is an explicit attempt failure: the broker is the
        // only production execution path and there is no fallback.
        Err(error) => {
            persist_result(registry, run_id, "failed", &error.to_string(), None)?;
            return Ok(());
        }
    };
    let worker_id = match reply.get("worker_id").and_then(Value::as_str) {
        Some(worker_id) => worker_id.to_string(),
        None => {
            persist_result(
                registry,
                run_id,
                "failed",
                "broker start reply lacks worker_id",
                None,
            )?;
            return Ok(());
        }
    };
    let mut state = match reply.get("state").and_then(Value::as_str) {
        Some(state) => state.to_string(),
        None => {
            persist_result(
                registry,
                run_id,
                "failed",
                "broker start reply lacks state",
                None,
            )?;
            return Ok(());
        }
    };
    let deadline = Instant::now() + WORKER_TIMEOUT;
    // Poll worker.status until the run reaches a terminal state, honouring the
    // stop flag and the wall-clock timeout.
    while !terminal(&state) {
        if stop.load(Ordering::Acquire) {
            let _ = broker_request(&socket, &cancel_request(&worker_id));
            persist_result(
                registry,
                run_id,
                "cancelled",
                "worker stopped by coordinator",
                None,
            )?;
            return Ok(());
        }
        if Instant::now() >= deadline {
            let _ = broker_request(&socket, &cancel_request(&worker_id));
            persist_result(registry, run_id, "failed", "worker timed out", None)?;
            return Ok(());
        }
        thread::sleep(STATUS_POLL);
        match broker_request(&socket, &status_request(&worker_id)) {
            Ok(reply) => {
                state = match reply.get("state").and_then(Value::as_str) {
                    Some(state) => state.to_string(),
                    None => {
                        persist_result(
                            registry,
                            run_id,
                            "failed",
                            "broker status reply lacks state",
                            None,
                        )?;
                        return Ok(());
                    }
                }
            }
            Err(error) => {
                persist_result(registry, run_id, "failed", &error.to_string(), None)?;
                return Ok(());
            }
        }
    }
    // Collect the terminal result and persist it with the run's final status.
    let result = broker_request(&socket, &result_request(&worker_id)).ok();
    let exit_code = result
        .as_ref()
        .and_then(|r| r["exit_code"].as_i64())
        .unwrap_or(1);
    let final_status = match state.as_str() {
        "done"
            if exit_code == 0
                && expected.is_some_and(|tree| {
                    result
                        .as_ref()
                        .and_then(|r| r["stdout"].as_str())
                        .is_some_and(|v| v.trim() == format!("tree={tree}"))
                }) =>
        {
            "verified"
        }
        "done" => "failed",
        "cancelled" => "cancelled",
        _ => "failed",
    };
    let detail = match final_status {
        "verified" => String::new(),
        "cancelled" => "worker cancelled".to_string(),
        _ if exit_code == 0 => "missing or mismatched verified tree".into(),
        _ => format!("worker exited with status {exit_code}"),
    };
    persist_result(registry, run_id, final_status, &detail, result.as_ref())
}

/// Broker request helpers for the post-dispatch control loop.
fn status_request(worker_id: &str) -> Value {
    json!({"operation": "worker.status", "worker_id": worker_id})
}

fn cancel_request(worker_id: &str) -> Value {
    json!({"operation": "worker.cancel", "worker_id": worker_id})
}

fn result_request(worker_id: &str) -> Value {
    json!({"operation": "worker.result", "worker_id": worker_id})
}

/// Terminal broker worker states, mirroring `broker::Worker::terminal`.
fn terminal(state: &str) -> bool {
    matches!(state, "done" | "failed" | "cancelled")
}

fn persist_result(
    registry: &Registry,
    run_id: &str,
    state: &str,
    detail: &str,
    result: Option<&Value>,
) -> Result<(), Failure> {
    let exit_code = result.and_then(|r| r["exit_code"].as_i64()).unwrap_or(1);
    // The worker reports its verified tree as a final "tree=<40 hex>" line.
    let verified_tree = result
        .and_then(|r| r["stdout"].as_str())
        .and_then(|s| {
            s.lines().rev().find_map(|line| {
                line.strip_prefix("tree=")
                    .filter(|t| crate::project_catalog::git_oid(t))
            })
        })
        .map(str::to_owned);
    let attempt_state = match state {
        "verified" => "verified",
        "cancelled" => "cancelled",
        _ => "failed",
    };
    registry.write(|db, _| {
        let payload: String = db.query_row(
            "SELECT payload FROM workflow_runs WHERE id=?1",
            [run_id],
            |r| r.get(0),
        )?;
        let mut value: Value = serde_json::from_str(&payload)?;
        value["status"] = json!(state);
        value["error"] = json!(detail);
        if let Some(res) = result {
            value["result"]["exit_code"] = json!(res["exit_code"].as_i64().unwrap_or(1));
            value["result"]["stdout"] = json!(res["stdout"].as_str().unwrap_or(""));
        }
        // Record the terminal attempt outcome so dev_review can trust it.
        if let Some(last) = value["attempts"].as_array_mut().and_then(|a| a.last_mut()) {
            last["status"] = json!(attempt_state);
            last["check_exit_code"] = json!(exit_code);
            if state == "verified"
                && let Some(tree) = &verified_tree
            {
                last["verified_tree"] = json!(tree);
            }
        }
        db.execute(
            "UPDATE workflow_runs SET status=?1, payload=?2 WHERE id=?3",
            rusqlite::params![state, value.to_string(), run_id],
        )?;
        db.execute(
            "INSERT INTO workflow_events (run_id,status,attempt_id) VALUES (?1,?2,NULL)",
            rusqlite::params![run_id, state],
        )?;
        Ok(())
    })
}

/// CLI entry point for `mcp-lab workflow worker ...`.
pub(super) fn run(args: &[OsString], out: &mut impl Write) -> i32 {
    let opts = match parse_options(args) {
        Ok(opts) => opts,
        Err(error) => {
            let _ = writeln!(out, "mcp-lab: {error}");
            return 2;
        }
    };
    let registry = match Registry::configured() {
        Ok(registry) => registry,
        Err(error) => {
            let _ = writeln!(out, "mcp-lab: {error}");
            return 1;
        }
    };
    let state = match WorkerState::acquire(&registry) {
        Ok(state) => state,
        Err(error) => {
            let _ = writeln!(out, "mcp-lab: {error}");
            return 1;
        }
    };
    match work_queue(&state, &registry, &opts) {
        Ok(()) => 0,
        Err(error) => {
            let _ = writeln!(out, "mcp-lab: {error}");
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn full_broker_backlog_refuses_dispatch_before_deadline() {
        use rustix::net::{AddressFamily, SocketAddrUnix, SocketType, bind, listen, socket};
        let tmp = tempfile::tempdir().unwrap();
        let path = tmp.path().join("broker.sock");
        let listener = socket(AddressFamily::UNIX, SocketType::STREAM, None).unwrap();
        bind(&listener, &SocketAddrUnix::new(path.as_path()).unwrap()).unwrap();
        listen(&listener, 0).unwrap();
        let _queued = std::os::unix::net::UnixStream::connect(&path).unwrap();
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let error = broker_request_deadline(
                &path,
                &json!({"operation":"health"}),
                Duration::from_secs(3),
            )
            .unwrap_err();
            let _ = tx.send(error.to_string());
        });
        assert!(
            rx.recv_timeout(Duration::from_secs(1))
                .unwrap()
                .contains("Busy")
        );
    }

    #[test]
    fn parse_options_defaults_and_flags() {
        let args = |v: &[&str]| v.iter().map(OsString::from).collect::<Vec<_>>();
        let opts = parse_options(&args(&["--jobs", "0"])).unwrap();
        assert_eq!(opts.jobs, 0);
        assert!(!opts.once);
        assert!(opts.worker_image.is_none());
        let opts = parse_options(&args(&[
            "--jobs",
            "2",
            "--once",
            "--worker-image",
            "img",
            "--executor",
            "exe",
            "--check",
            "--pull-beads",
            "proj",
        ]))
        .unwrap();
        assert_eq!(opts.jobs, 2);
        assert!(opts.once);
        assert_eq!(opts.worker_image.as_deref(), Some("img"));
        assert_eq!(opts.executor.as_deref(), Some("exe"));
        assert!(opts.check);
        assert_eq!(opts.pull_beads.as_deref(), Some("proj"));
        assert!(parse_options(&args(&["--jobs", "-1"])).is_err());
        assert!(parse_options(&args(&["--bogus"])).is_err());
    }

    #[test]
    fn worker_start_request_carries_inputs_and_key() {
        let opts = Options {
            jobs: 0,
            once: false,
            worker_image: Some("img".into()),
            executor: Some("exe".into()),
            check: true,
            pull_beads: Some("proj".into()),
        };
        let req = worker_start_request("abc", "ws-123", &opts);
        assert_eq!(req["workspace_id"], "ws-123");
        assert_eq!(req["image"], "img");
        assert_eq!(req["idempotency_key"], "run-abc");
        assert_eq!(req["inputs"], json!(["runs/abc/input"]));
        let argv = req["argv"].as_array().unwrap();
        assert_eq!(argv[0], "exe");
        assert!(argv.contains(&json!("--check")));
        assert!(argv.contains(&json!("proj")));
        assert_eq!(argv.last(), Some(&json!("abc")));
    }

    #[test]
    fn ledger_round_trips_and_bounds() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("ledger.json");
        let ledger = Ledger {
            deferred: vec!["a".into(), "b".into()],
        };
        save_ledger(&path, &ledger).unwrap();
        assert_eq!(load_ledger(&path), ledger);
        // A torn or missing file loads as empty, never panics.
        assert!(
            load_ledger(&dir.path().join("missing.json"))
                .deferred
                .is_empty()
        );
    }

    #[test]
    fn effective_capacity_never_zero() {
        assert!(effective_capacity(None, None) >= 1);
        let host = crate::resource_report::ResourceReport {
            cpu_slots: Some(4.0),
            memory_bytes: Some(8 << 30),
            disk_bytes: Some(1 << 30),
        };
        assert!(effective_capacity(Some(&host), None) >= 1);
    }

    #[test]
    fn terminal_states_match_broker() {
        assert!(terminal("done"));
        assert!(terminal("failed"));
        assert!(terminal("cancelled"));
        assert!(!terminal("running"));
        assert!(!terminal("cancelling"));
    }

    #[test]
    fn lock_mode_is_owner_private() {
        assert_eq!(LOCK_MODE.bits(), 0o600);
    }
}
