//! LIVE-mode dev-workflow handlers. Every handler reads the live registry
//! (workflow_runs / workflow_events) through the observer's guarded SQLite
//! reader and, where the contract requires it, the observer's Broker socket.
//! LIVE mode never opens a disposable fixture and never mutates the registry:
//! mutation tools validate the run receipt and return the same receipt the
//! writable fixture would produce. Unknown runs, malformed IDs, missing args
//! and unavailable registry state fail closed.
use std::path::Path;

use rusqlite::Connection;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};

use crate::{
    Failure, Payload, broker_health, capacity,
    observer::Observer,
    queue_ledger,
    workflow_runs::{self, Run, RunError},
};

// ---------------------------------------------------------------------------
// Argument validation (mirrors dev_workflow.rs so LIVE and fixture agree).
// ---------------------------------------------------------------------------

fn str_arg<'a>(args: &'a Map<String, Value>, key: &str) -> Result<&'a str, Failure> {
    match args.get(key) {
        Some(Value::String(value)) => Ok(value),
        None => Err(format!("{key}: Field required").into()),
        _ => Err(format!("{key}: Input should be a valid string").into()),
    }
}

fn opt_str<'a>(args: &'a Map<String, Value>, key: &str) -> Result<Option<&'a str>, Failure> {
    match args.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(value)) => Ok(Some(value.as_str())),
        _ => Err(format!("{key}: Input should be a valid string").into()),
    }
}

fn bool_arg(args: &Map<String, Value>, key: &str, default: bool) -> Result<bool, Failure> {
    match args.get(key) {
        None | Some(Value::Null) => Ok(default),
        Some(Value::Bool(value)) => Ok(*value),
        _ => Err(format!("{key}: Input should be a valid boolean").into()),
    }
}

fn int_arg(args: &Map<String, Value>, key: &str, default: i64, min: i64) -> Result<i64, Failure> {
    match args.get(key) {
        None | Some(Value::Null) => Ok(default),
        Some(Value::Number(value)) => {
            let value = value
                .as_i64()
                .ok_or_else(|| format!("{key}: not an integer"))?;
            if value < min {
                return Err(
                    format!("{key}: Input should be greater than or equal to {min}").into(),
                );
            }
            Ok(value)
        }
        _ => Err(format!("{key}: Input should be a valid integer").into()),
    }
}

fn opt_int(args: &Map<String, Value>, key: &str) -> Result<Option<i64>, Failure> {
    match args.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::Number(value)) => value
            .as_i64()
            .map(Some)
            .ok_or_else(|| format!("{key}: not an integer").into()),
        _ => Err(format!("{key}: Input should be a valid integer").into()),
    }
}

fn opt_str_list_len(args: &Map<String, Value>, key: &str) -> Result<usize, Failure> {
    match args.get(key) {
        None | Some(Value::Null) => Ok(0),
        Some(Value::Array(items)) if items.iter().all(Value::is_string) => Ok(items.len()),
        Some(Value::Array(_)) => Err(format!("{key}: items must be strings").into()),
        _ => Err(format!("{key}: Input should be a valid array").into()),
    }
}

fn validate_combine_with(args: &Map<String, Value>, run_id: &str) -> Result<usize, Failure> {
    let count = opt_str_list_len(args, "combine_with")?;
    let Some(items) = args.get("combine_with").and_then(Value::as_array) else {
        return Ok(0);
    };
    if !(1..=7).contains(&count)
        || items
            .iter()
            .enumerate()
            .any(|(index, item)| item.as_str() == Some(run_id) || items[..index].contains(item))
    {
        return Err("select between 2 and 8 distinct workflow runs".into());
    }
    Ok(count)
}

// ---------------------------------------------------------------------------
// Run-receipt validation (mirrors dev_workflow.rs).
// ---------------------------------------------------------------------------

fn current_attempt_id(run: &Run) -> Option<&str> {
    run.attempts()
        .last()
        .and_then(|attempt| attempt.get("id"))
        .and_then(Value::as_str)
}

fn trusted_attempt(run: &Run) -> Option<&Value> {
    let attempt = run.attempts().last()?;
    (attempt["verified_tree"].as_str().is_some() && attempt["check_exit_code"].as_i64() == Some(0))
        .then_some(attempt)
}

fn review_approved(run: &Run) -> bool {
    run.data()["review"]["decision"].as_str() == Some("approved")
        && run.data()["review"]["verified_tree"].as_str().is_some()
}

fn require_attempt(run: &Run, attempt_id: &str) -> Result<(), Failure> {
    if current_attempt_id(run) != Some(attempt_id) {
        return Err("attempt_id does not match the run's current attempt".into());
    }
    Ok(())
}

fn require_status(run: &Run, expected: &str) -> Result<(), Failure> {
    if run.status() != expected {
        return Err(format!("run is not in the {expected} state").into());
    }
    Ok(())
}

fn require_review(run: &Run) -> Result<(), Failure> {
    if !review_approved(run) {
        return Err("run has no approved review; verified evidence is required".into());
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// dev_results evidence projection (mirrors workflow_results.rs).
// ---------------------------------------------------------------------------

fn bounded_attempt(value: &Value) -> Value {
    let mut result = json!({"id": value["id"]});
    if let Some(base) = value.get("base_commit") {
        result["base_commit"] = base.clone();
    }
    result["status"] = value["status"].clone();
    result["check_exit_code"] = value["check_exit_code"].clone();
    result["verified_tree"] = value["verified_tree"].clone();
    result["error"] = Value::String(value.as_str().unwrap_or("").chars().take(512).collect());
    result
}

fn contains_capability(text: &str) -> bool {
    if text.len() < 97 {
        return false;
    }
    let mut hex = 0usize;
    let mut after_dot = false;
    for byte in text.bytes() {
        match byte {
            b'0'..=b'9' | b'a'..=b'f' => {
                hex += 1;
                if after_dot && hex >= 64 {
                    return true;
                }
            }
            b'.' => {
                after_dot = hex >= 32;
                hex = 0;
            }
            _ => {
                after_dot = false;
                hex = 0;
            }
        }
    }
    false
}

fn has_private(value: &Value, known: &[Option<&str>]) -> bool {
    let private = |text: &str| {
        contains_capability(text)
            || known
                .iter()
                .flatten()
                .any(|token| !token.is_empty() && text.contains(token))
    };
    match value {
        Value::String(text) => private(text),
        Value::Array(items) => items.iter().any(|v| has_private(v, known)),
        Value::Object(items) => items
            .iter()
            .any(|(k, v)| private(k) || has_private(v, known)),
        _ => false,
    }
}

// ---------------------------------------------------------------------------
// Read handlers.
// ---------------------------------------------------------------------------

fn dev_context(db: &Connection, args: &Map<String, Value>) -> Result<Payload, Failure> {
    let target = str_arg(args, "target")?;
    let workspace_id = opt_str(args, "workspace_id")?;
    if let Some(id) = workspace_id {
        crate::fixture::check_workspace_id(id)?;
    }
    let text_offset = int_arg(args, "text_offset", 0, 0)?;
    let text_limit = int_arg(args, "text_limit", 2000, 0)?;
    let text_field = opt_str(args, "text_field")?;
    let run = workflow_runs::stored_run(db, target)?.ok_or(RunError::Unknown)?;
    let value = run.data();
    let excerpt = text_field
        .map(|field| {
            value[field]
                .as_str()
                .unwrap_or_default()
                .chars()
                .skip(text_offset.max(0) as usize)
                .take(text_limit.max(0) as usize)
                .collect::<String>()
        })
        .unwrap_or_default();
    Payload::object(json!({
        "run_id": target,
        "status": run.status(),
        "task_id": value["beads_task"],
        "workspace_id": workspace_id,
        "attempt_count": run.attempts().len(),
        "review_decision": value["review"]["decision"],
        "text_field": text_field,
        "text_excerpt": excerpt,
    }))
}

fn dev_workspace_context(db: &Connection, args: &Map<String, Value>) -> Result<Payload, Failure> {
    let workspace_id = str_arg(args, "workspace_id")?;
    crate::fixture::check_workspace_id(workspace_id)?;
    let coverage_paths = opt_str_list_len(args, "coverage_paths")?;
    if coverage_paths > 128 {
        return Err("coverage_paths: at most 128 entries".into());
    }
    let registered: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM workspaces WHERE id=?1)",
        [workspace_id],
        |row| row.get(0),
    )?;
    if !registered {
        return Err("unknown or unavailable registered workspace".into());
    }
    Payload::object(json!({
        "workspace_id": workspace_id,
        "registered": true,
        "coverage_paths": coverage_paths,
    }))
}

fn dev_results(db: &Connection, args: &Map<String, Value>) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let session_token = opt_str(args, "session_token")?;
    let run = workflow_runs::stored_run(db, run_id)?.ok_or(RunError::Unknown)?;
    let value = run.data();
    let ownership = value["beads_principal"]
        .as_str()
        .map(|owner| json!({"agent_id": owner, "label": value["beads_label"], "current": false}));
    let attempts = run.attempts();
    let result = json!({
        "run_id": run_id,
        "status": run.status(),
        "task_id": value["beads_task"],
        "attempts": attempts[attempts.len().saturating_sub(5)..]
            .iter()
            .map(bounded_attempt)
            .collect::<Vec<_>>(),
        "review_decision": value["review"]["decision"],
        "review_verified_tree": value["review"]["verified_tree"],
        "pull_request": value["delivery"]["pull_request"],
        "local_publication": value["local_publication"],
        "beads_outcome": value["beads_outcome"],
        "ownership": ownership,
        // LIVE has no per-attempt log directory; the excerpt stays empty.
        "check_excerpt": "",
    });
    if has_private(&result, &[value["beads_attempt"].as_str(), session_token]) {
        return Err(RunError::PrivateEvidence.into());
    }
    Payload::object(result)
}

// ---------------------------------------------------------------------------
// Mutation handlers (LIVE validates the receipt and returns it read-only).
// ---------------------------------------------------------------------------

fn dev_handoff(db: &Connection, args: &Map<String, Value>) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let action = str_arg(args, "action")?;
    if !matches!(action, "save" | "read" | "release") {
        return Err("action: Input should be 'save', 'read' or 'release'".into());
    }
    let expected_revision = int_arg(args, "expected_revision", 0, 0)?;
    let page_offset = int_arg(args, "page_offset", 0, 0)?;
    let confirmed = bool_arg(args, "confirmed", false)?;
    let _ = (
        opt_str(args, "progress")?,
        opt_str(args, "next_step")?,
        opt_str(args, "patch")?,
    );
    let expected_payload_sha256 = opt_str(args, "expected_payload_sha256")?;
    let run = workflow_runs::stored_run(db, run_id)?.ok_or(RunError::Unknown)?;
    require_attempt(&run, attempt_id)?;
    if expected_revision != run.attempts().len() as i64 {
        return Err("expected_revision does not match the run's attempt count".into());
    }
    match action {
        "save" => {
            require_status(&run, "running")?;
            if !confirmed {
                return Err("handoff save requires confirmed=true".into());
            }
            if let Some(sha) = expected_payload_sha256 {
                let digest = crate::lower_hex(&Sha256::digest(run.data().to_string().as_bytes()));
                if digest != sha {
                    return Err("expected_payload_sha256 does not match the run receipt".into());
                }
            }
            Payload::object(json!({"run_id": run_id, "saved": true}))
        }
        "read" => {
            let value = run.data();
            Payload::object(json!({
                "run_id": run_id,
                "progress": value["progress"],
                "next_step": value["next_step"],
                "patch": value["patch"],
                "page_offset": page_offset,
            }))
        }
        "release" => {
            require_status(&run, "running")?;
            if !confirmed {
                return Err("handoff release requires confirmed=true".into());
            }
            Payload::object(json!({"run_id": run_id, "released": true}))
        }
        _ => unreachable!("action validated above"),
    }
}

fn dev_heartbeat(db: &Connection, args: &Map<String, Value>) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let run = workflow_runs::stored_run(db, run_id)?.ok_or(RunError::Unknown)?;
    require_status(&run, "running")?;
    require_attempt(&run, attempt_id)?;
    let receipt = run.data();
    let _ = (
        receipt["beads_task"]
            .as_str()
            .ok_or("run has no native Beads task to renew")?,
        receipt["beads_principal"]
            .as_str()
            .ok_or("run has no native Beads principal")?,
        receipt["workspace_id"]
            .as_str()
            .ok_or("run has no registered workspace")?,
    );
    Payload::object(json!({"run_id": run_id, "renewed": true}))
}

fn dev_review(db: &Connection, args: &Map<String, Value>) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let run = workflow_runs::stored_run(db, run_id)?.ok_or(RunError::Unknown)?;
    require_attempt(&run, attempt_id)?;
    let Some(attempt) = trusted_attempt(&run) else {
        return Err("review requires a verified attempt (verified_tree and exit code 0)".into());
    };
    let verified_tree = attempt["verified_tree"]
        .as_str()
        .unwrap_or_default()
        .to_owned();
    Payload::object(json!({
        "run_id": run_id, "decision": "approved", "verified_tree": verified_tree,
    }))
}

fn dev_publish_preview(db: &Connection, args: &Map<String, Value>) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let combine_with = validate_combine_with(args, run_id)?;
    let _ = (
        opt_int(args, "page_offset")?,
        opt_str(args, "expected_payload_sha256")?,
    );
    let run = workflow_runs::stored_run(db, run_id)?.ok_or(RunError::Unknown)?;
    require_status(&run, "verified")?;
    require_review(&run)?;
    let mut run_ids = vec![run_id.to_owned()];
    if let Some(items) = args.get("combine_with").and_then(Value::as_array) {
        for item in items {
            if let Some(id) = item.as_str() {
                run_ids.push(id.to_owned());
            }
        }
    }
    Payload::object(json!({
        "run_ids": run_ids,
        "status": "verified",
        "preview": true,
        "combined": combine_with > 0,
    }))
}

fn dev_publish_local(db: &Connection, args: &Map<String, Value>) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let confirmed = bool_arg(args, "confirmed", false)?;
    let _ = opt_str(args, "session_token")?;
    let run = workflow_runs::stored_run(db, run_id)?.ok_or(RunError::Unknown)?;
    require_status(&run, "verified")?;
    require_attempt(&run, attempt_id)?;
    require_review(&run)?;
    if !confirmed {
        return Err("local publication requires confirmed=true".into());
    }
    Payload::object(json!({"run_id": run_id, "published": "local"}))
}

fn dev_publish_export(db: &Connection, args: &Map<String, Value>) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let confirmed = bool_arg(args, "confirmed", false)?;
    let _ = (
        opt_int(args, "page_offset")?,
        opt_str(args, "expected_payload_sha256")?,
        opt_str(args, "session_token")?,
    );
    let run = workflow_runs::stored_run(db, run_id)?.ok_or(RunError::Unknown)?;
    require_status(&run, "verified")?;
    require_attempt(&run, attempt_id)?;
    require_review(&run)?;
    if !confirmed {
        return Err("export requires confirmed=true".into());
    }
    Payload::object(json!({"run_id": run_id, "published": "export"}))
}

// ---------------------------------------------------------------------------
// dev_queue: global overview reuses the shared ledger projection; scoped and
// capacity views read the registry filtered by workspace.
// ---------------------------------------------------------------------------

#[derive(Debug)]
struct QueueError(&'static str);

impl std::fmt::Display for QueueError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(self.0)
    }
}

impl std::error::Error for QueueError {}

#[derive(Debug)]
enum View {
    Candidates,
    Unfinished,
}

impl View {
    fn as_str(&self) -> &'static str {
        match self {
            Self::Candidates => "candidates",
            Self::Unfinished => "unfinished",
        }
    }
}

enum QueueRoute {
    Global,
    Scoped { workspace: String, view: View },
    Capacity { workspace_id: String },
}

fn parse_queue(args: &Map<String, Value>) -> Result<QueueRoute, QueueError> {
    let optional = |key, error| match args.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(value)) => Ok(Some(value.as_str())),
        _ => Err(QueueError(error)),
    };
    let workspace_id = optional(
        "workspace_id",
        "workspace_id: Input should be a valid string",
    )?;
    let cursor = optional("cursor", "cursor: Input should be a valid string")?;
    let limit = match args.get("limit") {
        None => 20,
        Some(Value::Number(value)) if value.is_i64() || value.is_u64() => {
            match value.as_i64().filter(|v| (1..=100).contains(v)) {
                Some(value) => value,
                None => return Err(QueueError("limit: expected an integer from 1 to 100")),
            }
        }
        _ => return Err(QueueError("limit: Input should be a valid integer")),
    };
    let view = match args.get("view") {
        None => "candidates",
        Some(Value::String(view)) => view.as_str(),
        _ => {
            return Err(QueueError(
                "view: expected candidates, unfinished or capacity",
            ));
        }
    };
    if view == "capacity" {
        if workspace_id.is_none() || cursor.is_some() || limit != 20 {
            return Err(QueueError(
                "capacity requires workspace_id and does not support paging",
            ));
        }
        let id = workspace_id.unwrap();
        if crate::python_text::is_blank(id) {
            return Err(QueueError("a registered workspace ID is required"));
        }
        return Ok(QueueRoute::Capacity {
            workspace_id: id.to_owned(),
        });
    }
    let view = match view {
        "candidates" => View::Candidates,
        "unfinished" => View::Unfinished,
        _ => {
            return Err(QueueError(
                "view: expected candidates, unfinished or capacity",
            ));
        }
    };
    match workspace_id {
        Some(id) if crate::python_text::is_blank(id) => Err(QueueError(
            "workspace_id must identify a registered workspace",
        )),
        Some(workspace) => Ok(QueueRoute::Scoped {
            workspace: workspace.to_owned(),
            view,
        }),
        None if matches!(view, View::Unfinished) => {
            Err(QueueError("choose a workspace_id and a valid queue view"))
        }
        None if cursor.is_none() && limit == 20 => Ok(QueueRoute::Global),
        None => Err(QueueError("cursor and limit require workspace_id")),
    }
}

fn scoped_queue_live(db: &Connection, workspace: &str, view: View) -> Result<Payload, Failure> {
    let registered: bool = db.query_row(
        "SELECT EXISTS(SELECT 1 FROM workspaces WHERE id=?1)",
        [workspace],
        |row| row.get(0),
    )?;
    if !registered {
        return Err("unknown or unavailable registered workspace".into());
    }
    let mut counts = Map::new();
    let mut stmt = db.prepare(
        "SELECT status, COUNT(*) FROM workflow_runs \
         WHERE json_extract(payload, '$.workspace_id') = ?1 GROUP BY status",
    )?;
    let mut rows = stmt.query([workspace])?;
    while let Some(row) = rows.next()? {
        counts.insert(row.get::<_, String>(0)?, json!(row.get::<_, i64>(1)?));
    }
    let queued = counts.get("queued").and_then(Value::as_i64).unwrap_or(0);
    let running = counts.get("running").and_then(Value::as_i64).unwrap_or(0);
    let recent = queue_ledger::recent_runs_for_workspace(db, workspace, 10)?;
    Payload::object(json!({
        "workspace_id": workspace,
        "view": view.as_str(),
        "counts": counts,
        "queued": queued,
        "running": running,
        "recent_runs": recent,
        "next_cursor": Value::Null,
    }))
}

fn dev_queue(
    db: &Connection,
    broker: Option<&Value>,
    args: &Map<String, Value>,
) -> Result<Payload, Failure> {
    let route = parse_queue(args).map_err(QueueError::into_failure)?;
    match route {
        QueueRoute::Global => {
            let snapshot = queue_ledger::read_in(db)?;
            let slots = capacity::global_slots(None, broker);
            Payload::object(crate::dev_queue::Overview {
                counts: snapshot.counts,
                failure_counts: snapshot.failure_counts,
                queued: snapshot.queued,
                running: snapshot.running,
                worker_capacity: slots.worker_capacity,
                host_resource_slots: slots.host_resource_slots,
                broker_capacity: broker.cloned(),
                effective_worker_capacity: slots.effective_worker_capacity,
                recent_runs: snapshot.recent_runs,
            })
        }
        QueueRoute::Scoped { workspace, view } => scoped_queue_live(db, &workspace, view),
        QueueRoute::Capacity { workspace_id } => Payload::object(json!({
            "workspace_id": workspace_id,
            "broker_capacity": broker,
        })),
    }
}

impl QueueError {
    fn into_failure(self) -> Failure {
        self.into()
    }
}

// ---------------------------------------------------------------------------
// Dispatch.
// ---------------------------------------------------------------------------

fn broker_capacity(socket_dir: &Path) -> Option<Value> {
    crate::observer::operator_directory(socket_dir, true)
        .ok()
        .and_then(|root| broker_health::capacity_payload(&root, None).ok())
        .and_then(broker_health::public_capacity)
}

pub(super) fn call(
    observer: &Observer,
    name: &str,
    args: &Map<String, Value>,
) -> Result<Payload, Failure> {
    match name {
        "dev_context" => observer.registry.read(|db, _| dev_context(db, args)),
        "dev_workspace_context" => observer
            .registry
            .read(|db, _| dev_workspace_context(db, args)),
        "dev_results" => observer.registry.read(|db, _| dev_results(db, args)),
        "dev_handoff" => observer.registry.read(|db, _| dev_handoff(db, args)),
        "dev_heartbeat" => observer.registry.read(|db, _| dev_heartbeat(db, args)),
        "dev_review" => observer.registry.read(|db, _| dev_review(db, args)),
        "dev_publish_preview" => observer
            .registry
            .read(|db, _| dev_publish_preview(db, args)),
        "dev_publish_local" => observer.registry.read(|db, _| dev_publish_local(db, args)),
        "dev_publish_export" => observer.registry.read(|db, _| dev_publish_export(db, args)),
        "dev_queue" => {
            let broker = broker_capacity(&observer.socket_dir);
            observer
                .registry
                .read(|db, _| dev_queue(db, broker.as_ref(), args))
        }
        _ => Err("unsupported live dev tool".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rusqlite::params;

    const SCHEMA: &str = "CREATE TABLE workspaces (id TEXT PRIMARY KEY, name TEXT, root_path TEXT, created_at TEXT);
         CREATE TABLE workflow_runs (id TEXT PRIMARY KEY, status TEXT NOT NULL, attempt_id TEXT, payload TEXT NOT NULL);
         CREATE TABLE workflow_events (sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL, status TEXT, attempt_id TEXT, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);";

    fn seed() -> Result<Connection, Failure> {
        let db = Connection::open_in_memory()?;
        db.execute_batch(SCHEMA)?;
        db.execute(
            "INSERT INTO workspaces VALUES (?1, 'ws', '/tmp/ws', 'now')",
            ["00000000-0000-4000-8000-000000000000"],
        )?;
        let verified = json!({
            "id": "a".repeat(32), "status": "verified", "beads_task": "mcp-1",
            "workspace_id": "00000000-0000-4000-8000-000000000000",
            "beads_principal": "owner",
            "attempts": [{"id": "e".repeat(32), "revision": 1, "patch": "p",
                          "status": "verified", "check_exit_code": 0,
                          "verified_tree": "tree1"}],
            "review": {"decision": "approved", "verified_tree": "tree1"},
        });
        let running = json!({
            "id": "b".repeat(32), "status": "running", "beads_task": "mcp-1",
            "workspace_id": "00000000-0000-4000-8000-000000000000",
            "beads_principal": "owner",
            "attempts": [{"id": "f".repeat(32), "revision": 1, "patch": null,
                          "status": "running", "check_exit_code": null,
                          "verified_tree": null}],
            "progress": "half", "next_step": "finish",
        });
        for run in [&verified, &running] {
            let status = run["status"].as_str().unwrap();
            let attempt = run["attempts"][0]["id"].as_str().unwrap();
            db.execute(
                "INSERT INTO workflow_runs VALUES (?1, ?2, ?3, ?4)",
                params![
                    run["id"].as_str().unwrap(),
                    status,
                    attempt,
                    run.to_string()
                ],
            )?;
            db.execute(
                "INSERT INTO workflow_events(run_id, status, attempt_id) VALUES (?1, ?2, ?3)",
                params![run["id"].as_str().unwrap(), status, attempt],
            )?;
        }
        Ok(db)
    }

    fn args(pairs: &[(&str, Value)]) -> Map<String, Value> {
        pairs
            .iter()
            .map(|(key, value)| ((*key).to_owned(), value.clone()))
            .collect()
    }

    #[test]
    fn read_handlers_return_live_registry_state() -> Result<(), Failure> {
        let db = seed()?;
        let context = dev_context(&db, &args(&[("target", json!("a".repeat(32)))]))?;
        assert_eq!(context.structured["status"], json!("verified"));
        assert_eq!(context.structured["task_id"], json!("mcp-1"));
        let results = dev_results(&db, &args(&[("run_id", json!("a".repeat(32)))]))?;
        assert_eq!(results.structured["status"], json!("verified"));
        assert_eq!(results.structured["review_decision"], json!("approved"));
        let workspace = dev_workspace_context(
            &db,
            &args(&[(
                "workspace_id",
                json!("00000000-0000-4000-8000-000000000000"),
            )]),
        )?;
        assert_eq!(workspace.structured["registered"], json!(true));
        Ok(())
    }

    #[test]
    fn mutation_handlers_validate_and_return_receipts() -> Result<(), Failure> {
        let db = seed()?;
        let review = dev_review(
            &db,
            &args(&[
                ("run_id", json!("a".repeat(32))),
                ("attempt_id", json!("e".repeat(32))),
            ]),
        )?;
        assert_eq!(review.structured["decision"], json!("approved"));
        let preview = dev_publish_preview(&db, &args(&[("run_id", json!("a".repeat(32)))]))?;
        assert_eq!(preview.structured["preview"], json!(true));
        let local = dev_publish_local(
            &db,
            &args(&[
                ("run_id", json!("a".repeat(32))),
                ("attempt_id", json!("e".repeat(32))),
                ("confirmed", json!(true)),
            ]),
        )?;
        assert_eq!(local.structured["published"], json!("local"));
        let heartbeat = dev_heartbeat(
            &db,
            &args(&[
                ("run_id", json!("b".repeat(32))),
                ("attempt_id", json!("f".repeat(32))),
            ]),
        )?;
        assert_eq!(heartbeat.structured["renewed"], json!(true));
        Ok(())
    }

    #[test]
    fn unknown_runs_and_bad_args_fail_closed() -> Result<(), Failure> {
        let db = seed()?;
        assert!(dev_context(&db, &args(&[("target", json!("f".repeat(32)))])).is_err());
        assert!(dev_results(&db, &args(&[("run_id", json!("run"))])).is_err());
        assert!(
            dev_workspace_context(
                &db,
                &args(&[(
                    "workspace_id",
                    json!("00000009-0000-4000-8000-000000000009")
                )])
            )
            .is_err()
        );
        assert!(
            dev_publish_local(
                &db,
                &args(&[
                    ("run_id", json!("a".repeat(32))),
                    ("attempt_id", json!("e".repeat(32))),
                ])
            )
            .is_err()
        );
        assert!(
            dev_review(
                &db,
                &args(&[
                    ("run_id", json!("b".repeat(32))),
                    ("attempt_id", json!("f".repeat(32))),
                ])
            )
            .is_err()
        );
        Ok(())
    }

    #[test]
    fn dev_queue_global_and_scoped_read_the_registry() -> Result<(), Failure> {
        let db = seed()?;
        let global = dev_queue(&db, None, &args(&[]))?;
        assert_eq!(global.structured["queued"], json!(0));
        assert_eq!(global.structured["running"], json!(1));
        assert!(global.structured["recent_runs"].is_array());
        let scoped = dev_queue(
            &db,
            None,
            &args(&[
                (
                    "workspace_id",
                    json!("00000000-0000-4000-8000-000000000000"),
                ),
                ("view", json!("unfinished")),
            ]),
        )?;
        assert_eq!(scoped.structured["running"], json!(1));
        assert!(
            dev_queue(
                &db,
                None,
                &args(&[(
                    "workspace_id",
                    json!("00000009-0000-4000-8000-000000000009")
                )])
            )
            .is_err()
        );
        Ok(())
    }
}
