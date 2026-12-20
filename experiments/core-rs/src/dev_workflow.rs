//! Stage-2 port of the dev-workflow tools from src/mcp_lab/server.py.
//!
//! Signatures and tool names match the Python surface exactly; argument
//! validation mirrors the Python defaults and constraints. Run receipts live
//! in the real SQLite workflow_runs store. Task and lease state live in the
//! REAL native Beads store (dev_tasks owner/native), never a fixture JSON
//! ledger. Read-only handlers never mutate the fixture.
use rusqlite::params;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

use crate::{
    Failure, Payload, dev_tasks,
    fixture::{Fixture, check_workspace_id},
    git_worktree,
    workflow_runs::{self, Run, RunError},
};

fn str_arg<'a>(
    args: &'a serde_json::Map<String, serde_json::Value>,
    key: &str,
) -> Result<&'a str, Failure> {
    match args.get(key) {
        Some(serde_json::Value::String(value)) => Ok(value),
        None => Err(format!("{key}: Field required").into()),
        _ => Err(format!("{key}: Input should be a valid string").into()),
    }
}

fn opt_str<'a>(
    args: &'a serde_json::Map<String, serde_json::Value>,
    key: &str,
) -> Result<Option<&'a str>, Failure> {
    match args.get(key) {
        None | Some(serde_json::Value::Null) => Ok(None),
        Some(serde_json::Value::String(value)) => Ok(Some(value.as_str())),
        _ => Err(format!("{key}: Input should be a valid string").into()),
    }
}

fn bool_arg(
    args: &serde_json::Map<String, serde_json::Value>,
    key: &str,
    default: bool,
) -> Result<bool, Failure> {
    match args.get(key) {
        None | Some(serde_json::Value::Null) => Ok(default),
        Some(serde_json::Value::Bool(value)) => Ok(*value),
        _ => Err(format!("{key}: Input should be a valid boolean").into()),
    }
}

fn int_arg(
    args: &serde_json::Map<String, serde_json::Value>,
    key: &str,
    default: i64,
    min: i64,
) -> Result<i64, Failure> {
    match args.get(key) {
        None | Some(serde_json::Value::Null) => Ok(default),
        Some(serde_json::Value::Number(value)) => {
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

fn opt_int(
    args: &serde_json::Map<String, serde_json::Value>,
    key: &str,
) -> Result<Option<i64>, Failure> {
    match args.get(key) {
        None | Some(serde_json::Value::Null) => Ok(None),
        Some(serde_json::Value::Number(value)) => value
            .as_i64()
            .map(Some)
            .ok_or_else(|| format!("{key}: not an integer").into()),
        _ => Err(format!("{key}: Input should be a valid integer").into()),
    }
}

fn opt_str_list_len(
    args: &serde_json::Map<String, serde_json::Value>,
    key: &str,
) -> Result<usize, Failure> {
    match args.get(key) {
        None | Some(serde_json::Value::Null) => Ok(0),
        Some(serde_json::Value::Array(items)) if items.iter().all(serde_json::Value::is_string) => {
            Ok(items.len())
        }
        Some(serde_json::Value::Array(_)) => Err(format!("{key}: items must be strings").into()),
        _ => Err(format!("{key}: Input should be a valid array").into()),
    }
}

fn validate_combine_with(
    args: &serde_json::Map<String, serde_json::Value>,
    run_id: &str,
) -> Result<usize, Failure> {
    let count = opt_str_list_len(args, "combine_with")?;
    let Some(items) = args
        .get("combine_with")
        .and_then(serde_json::Value::as_array)
    else {
        return Ok(0);
    };
    // Integration combines the primary run with 1–7 additional distinct runs.
    // Null/omitted selects single-run preview; an explicit empty list does not.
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

const MAX_RUN_BYTES: usize = 1024 * 1024;

// Load one closed-fixture run, rejecting malformed IDs and unknown runs.
fn load_run(fixture: &Fixture<'_>, run_id: &str) -> Result<Run, Failure> {
    workflow_runs::validate_id(run_id)?;
    workflow_runs::stored_run(&fixture.database()?, run_id)?.ok_or(RunError::Unknown.into())
}

fn current_attempt_id(run: &Run) -> Option<&str> {
    run.attempts()
        .last()
        .and_then(|attempt| attempt.get("id"))
        .and_then(Value::as_str)
}

// A trusted worker result carries a verified tree and a zero check exit code.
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

// Single-writer mutation: replace the run receipt and append one event.
fn update_run(
    fixture: &Fixture<'_>,
    run_id: &str,
    status: &str,
    mutate: impl FnOnce(&mut Value),
) -> Result<(), Failure> {
    let db = fixture.database()?;
    let run = workflow_runs::stored_run(&db, run_id)?.ok_or(RunError::Unknown)?;
    let mut value = run.data().clone();
    mutate(&mut value);
    value["status"] = json!(status);
    let payload =
        serde_json::to_string(&value).map_err(|_| "workflow receipt serialization failed")?;
    if payload.len() > MAX_RUN_BYTES {
        return Err("fixture workflow row exceeds its size limit".into());
    }
    let attempt = value["attempts"]
        .as_array()
        .and_then(|attempts| attempts.last())
        .and_then(|attempt| attempt.get("id"))
        .and_then(Value::as_str);
    fixture.write(|tx| {
        tx.execute(
            "UPDATE workflow_runs SET status=?1, payload=?2, attempt_id=?3 WHERE id=?4",
            params![status, payload, attempt, run_id],
        )?;
        tx.execute(
            "INSERT INTO workflow_events(run_id, status, attempt_id) VALUES (?1, ?2, ?3)",
            params![run_id, status, attempt],
        )?;
        Ok(())
    })
}

fn now_millis() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|elapsed| elapsed.as_millis() as i64)
        .unwrap_or(0)
}

pub(super) fn dev_claim(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let task_id = str_arg(args, "task_id")?;
    let workspace_id = str_arg(args, "workspace_id")?;
    check_workspace_id(workspace_id)?;
    let agent_id = opt_str(args, "agent_id")?.unwrap_or("fixture-claimant");
    let _ = (
        opt_str(args, "profile_id")?,
        opt_str(args, "spec_change")?,
        opt_str(args, "project_id")?,
        opt_str(args, "session_token")?,
    );
    let claimed = dev_tasks::claim_task(fixture, workspace_id, task_id, agent_id)?;
    let run_id = uuid::Uuid::new_v4().simple().to_string();
    let attempt_id = uuid::Uuid::new_v4().simple().to_string();
    let receipt = json!({
        "id": run_id, "status": "running", "beads_task": task_id,"profile_id":args.get("profile_id"),
        "workspace_id": workspace_id, "beads_principal": agent_id,
        "attempts": [{
            "id": attempt_id, "revision": 1, "patch": null, "status": "running",
            "check_exit_code": null, "verified_tree": null,
        }],
    });
    let receipt = serde_json::to_string(&receipt)?;
    fixture.write(|tx| {
        tx.execute(
            "INSERT INTO workflow_runs(id, status, attempt_id, payload) VALUES (?1, ?2, ?3, ?4)",
            params![run_id, "running", attempt_id, receipt],
        )?;
        tx.execute(
            "INSERT INTO workflow_events(run_id, status, attempt_id) VALUES (?1, ?2, ?3)",
            params![run_id, "running", attempt_id],
        )?;
        Ok(())
    })?;
    Payload::object(json!({
        "run_id": run_id,
        "attempt_id": attempt_id,
        "task": claimed.structured["task"],
    }))
}

pub(super) fn dev_complete(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let _ = opt_str(args, "session_token")?;
    let run = load_run(fixture, run_id)?;
    // Completion follows verification and approved review; a confirmed local
    // publication may already have moved the run to "published".
    if run.status() != "verified" && run.status() != "published" {
        return Err(format!(
            "run status must be verified or published, got {}",
            run.status()
        )
        .into());
    }
    require_attempt(&run, attempt_id)?;
    require_review(&run)?;
    update_run(fixture, run_id, "completed", |value| {
        value["beads_outcome"] = json!("completed");
    })?;
    Payload::object(json!({"run_id": run_id, "status": "completed"}))
}

pub(super) fn dev_context(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let target = str_arg(args, "target")?;
    let workspace_id = opt_str(args, "workspace_id")?;
    if let Some(id) = workspace_id {
        check_workspace_id(id)?;
    }
    let text_offset = int_arg(args, "text_offset", 0, 0)?;
    let text_limit = int_arg(args, "text_limit", 2000, 0)?;
    let text_field = opt_str(args, "text_field")?;
    let _ = opt_str(args, "session_token")?;
    // The target is the run ID; read-only context never mutates the fixture.
    let run = load_run(fixture, target)?;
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

pub(super) fn dev_git_status(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    if std::env::var_os("MCP_LAB_SPIKE_WORKTREE_STATUS").as_deref()
        != Some(std::ffi::OsStr::new("1"))
    {
        return Err(crate::extras::OptInRequired.into());
    }
    let workspace_id = str_arg(args, "workspace_id")?;
    check_workspace_id(workspace_id)?;
    git_worktree::git_status(fixture, workspace_id)
}

pub(super) fn dev_handoff(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let action = str_arg(args, "action")?;
    if !matches!(action, "save" | "read" | "release") {
        return Err("action: Input should be 'save', 'read' or 'release'".into());
    }
    let expected_revision = int_arg(args, "expected_revision", 0, 0)?;
    let page_offset = int_arg(args, "page_offset", 0, 0)?;
    let confirmed = bool_arg(args, "confirmed", false)?;
    let progress = opt_str(args, "progress")?.unwrap_or_default().to_owned();
    let next_step = opt_str(args, "next_step")?.unwrap_or_default().to_owned();
    let patch = opt_str(args, "patch")?;
    let expected_payload_sha256 = opt_str(args, "expected_payload_sha256")?;
    let _ = opt_str(args, "session_token")?;
    let run = load_run(fixture, run_id)?;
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
            update_run(fixture, run_id, "running", |value| {
                value["progress"] = json!(progress);
                value["next_step"] = json!(next_step);
                if let Some(patch) = patch {
                    value["patch"] = json!(patch);
                }
            })?;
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
            update_run(fixture, run_id, "released", |_| {})?;
            Payload::object(json!({"run_id": run_id, "released": true}))
        }
        _ => unreachable!("action validated above"),
    }
}

pub(super) fn dev_heartbeat(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let _ = opt_str(args, "session_token")?;
    let run = load_run(fixture, run_id)?;
    require_status(&run, "running")?;
    require_attempt(&run, attempt_id)?;
    // The lease itself lives in the REAL native Beads store; the run receipt
    // only records when it was last renewed.
    let receipt = run.data();
    let task_id = receipt["beads_task"]
        .as_str()
        .ok_or("run has no native Beads task to renew")?;
    let principal = receipt["beads_principal"]
        .as_str()
        .ok_or("run has no native Beads principal")?;
    let workspace_id = receipt["workspace_id"]
        .as_str()
        .ok_or("run has no registered workspace")?;
    dev_tasks::heartbeat_task(fixture, workspace_id, task_id, principal)?;
    let renewed_at = now_millis();
    update_run(fixture, run_id, "running", |value| {
        value["lease_renewed_at"] = json!(renewed_at);
    })?;
    Payload::object(json!({"run_id": run_id, "renewed": true}))
}

pub(super) fn dev_publish_export(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let confirmed = bool_arg(args, "confirmed", false)?;
    let _ = (
        opt_int(args, "page_offset")?,
        opt_str(args, "expected_payload_sha256")?,
        opt_str(args, "session_token")?,
    );
    let run = load_run(fixture, run_id)?;
    require_status(&run, "verified")?;
    require_attempt(&run, attempt_id)?;
    require_review(&run)?;
    if !confirmed {
        return Err("export requires confirmed=true".into());
    }
    update_run(fixture, run_id, "published", |value| {
        value["delivery"] = json!({"exported": true});
    })?;
    Payload::object(json!({"run_id": run_id, "published": "export"}))
}

pub(super) fn dev_publish_local(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    // Publication writes Git objects and refs before updating the run receipt.
    fixture.require_writable()?;
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let confirmed = bool_arg(args, "confirmed", false)?;
    let _ = opt_str(args, "session_token")?;
    let run = load_run(fixture, run_id)?;
    require_status(&run, "verified")?;
    require_attempt(&run, attempt_id)?;
    require_review(&run)?;
    if !confirmed {
        return Err("local publication requires confirmed=true".into());
    }
    let receipt = run.data();
    let workspace_id = receipt["workspace_id"]
        .as_str()
        .ok_or("run has no registered workspace")?;
    let patch = receipt["attempts"]
        .as_array()
        .and_then(|attempts| attempts.last())
        .and_then(|attempt| attempt["patch"].as_str())
        .ok_or("run has no patch to publish")?
        .to_owned();
    let root = fixture
        .database()?
        .query_row(
            "SELECT root_path FROM workspaces WHERE id=?1",
            params![workspace_id],
            |row| row.get::<_, String>(0),
        )
        .map_err(|_| "registered workspace root unavailable")?;
    let branch = format!("mcp-lab/candidate/{attempt_id}");
    let verified_tree = receipt["review"]["verified_tree"]
        .as_str()
        .ok_or("run has no verified tree to publish")?
        .to_owned();
    let (commit, tree, base) = publish_local_commit(
        &root,
        &patch,
        &branch,
        &verified_tree,
        receipt["attempts"]
            .as_array()
            .and_then(|a| a.last())
            .and_then(|a| a["base_commit"].as_str())
            .or_else(|| receipt["base_commit"].as_str())
            .ok_or("missing verified base")?,
    )?;
    update_run(fixture, run_id, "published", |value| {
        value["local_publication"] = json!({
            "branch": branch,
            "commit_sha": commit,
            "tree_sha": tree,
            "base_commit": base,
        });
    })?;
    Payload::object(json!({
        "run_id": run_id,
        "published": "local",
        "branch": branch,
        "commit_sha": commit,
        "tree_sha": tree,
        "base_commit": base,
    }))
}

/// Create the deterministic local publication commit with a temporary Git
/// index: the user's worktree and index are never touched.
fn publish_local_commit(
    root: &str,
    patch: &str,
    branch: &str,
    expected_tree: &str,
    expected_base: &str,
) -> Result<(String, String, String), Failure> {
    use std::{
        io::Write,
        process::{Command, Stdio},
    };
    let index = std::env::temp_dir().join(format!("mcp-lab-publish-{}", uuid::Uuid::new_v4()));
    let index_path = index
        .to_str()
        .ok_or("invalid temporary index path")?
        .to_owned();
    let run = |args: &[&str], env: &[(&str, &str)]| -> Result<String, Failure> {
        let mut command = Command::new("git");
        command.args(args);
        for (key, value) in env {
            command.env(key, value);
        }
        let output = command.output()?;
        if !output.status.success() {
            return Err(format!(
                "git {} failed: {}",
                args.join(" "),
                String::from_utf8_lossy(&output.stderr).trim()
            )
            .into());
        }
        Ok(String::from_utf8_lossy(&output.stdout).trim().to_owned())
    };
    run(
        &["-C", root, "read-tree", "HEAD"],
        &[("GIT_INDEX_FILE", &index_path)],
    )?;
    let mut apply = Command::new("git");
    apply.args(["-C", root, "apply", "--cached", "-p1", "-"]);
    apply.env("GIT_INDEX_FILE", &index_path);
    apply.stdin(Stdio::piped());
    let mut child = apply.spawn()?;
    child
        .stdin
        .as_mut()
        .ok_or("git apply stdin unavailable")?
        .write_all(patch.as_bytes())?;
    let output = child.wait_with_output()?;
    if !output.status.success() {
        return Err(format!(
            "git apply failed: {}",
            String::from_utf8_lossy(&output.stderr).trim()
        )
        .into());
    }
    let tree = run(
        &["-C", root, "write-tree"],
        &[("GIT_INDEX_FILE", &index_path)],
    )?;
    // Verified-tree immutability: the publication tree must equal the tree
    // approved by dev_review, never a freshly recomputed one.
    if tree != expected_tree {
        return Err(format!(
            "publication tree {tree} does not match the verified tree {expected_tree}"
        )
        .into());
    }
    let base = run(&["-C", root, "rev-parse", "HEAD"], &[])?;
    if base != expected_base {
        return Err("workspace HEAD moved".into());
    }
    let commit = run(
        &[
            "-C",
            root,
            "commit-tree",
            &tree,
            "-p",
            &base,
            "-m",
            "mcp-lab: local candidate publication",
        ],
        &[
            ("GIT_AUTHOR_NAME", "mcp-lab"),
            ("GIT_AUTHOR_EMAIL", "mcp-lab@localhost"),
            ("GIT_COMMITTER_NAME", "mcp-lab"),
            ("GIT_COMMITTER_EMAIL", "mcp-lab@localhost"),
        ],
    )?;
    // Compare-and-set the namespaced branch: never overwrite an existing
    // ref (user branch or a prior publication) without the exact old value.
    let ref_name = format!("refs/heads/{branch}");
    let previous = run(
        &["-C", root, "rev-parse", "--verify", "--quiet", &ref_name],
        &[],
    )
    .unwrap_or_default();
    let old = if previous.is_empty() {
        "0".repeat(40)
    } else {
        previous
    };
    run(&["-C", root, "update-ref", &ref_name, &commit, &old], &[])?;
    let _ = std::fs::remove_file(&index);
    Ok((commit, tree, base))
}

pub(super) fn dev_publish_preview(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let combine_with = validate_combine_with(args, run_id)?;
    let _ = (
        opt_int(args, "page_offset")?,
        opt_str(args, "expected_payload_sha256")?,
    );
    let run = load_run(fixture, run_id)?;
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

pub(super) fn dev_rebase(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let expected_base = str_arg(args, "expected_base")?;
    let expected_head = str_arg(args, "expected_head")?;
    let expected_branch = str_arg(args, "expected_branch")?;
    let expected_revision = int_arg(args, "expected_revision", 0, 0)?;
    let expected_candidate_sha256 = str_arg(args, "expected_candidate_sha256")?;
    let _ = opt_str(args, "session_token")?;
    let run = load_run(fixture, run_id)?;
    require_attempt(&run, attempt_id)?;
    let rebase = &run.data()["rebase"];
    if rebase.is_null() {
        return Err("run has no pending rebase candidate".into());
    }
    if rebase["base"].as_str() != Some(expected_base)
        || rebase["head"].as_str() != Some(expected_head)
        || rebase["branch"].as_str() != Some(expected_branch)
        || rebase["candidate_sha256"].as_str() != Some(expected_candidate_sha256)
        || rebase["revision"].as_i64() != Some(expected_revision)
    {
        return Err("expected rebase fields do not match the pending candidate".into());
    }
    update_run(fixture, run_id, "running", |value| {
        value["rebase"] = Value::Null;
    })?;
    Payload::object(json!({"run_id": run_id, "rebased": true}))
}

pub(super) fn dev_record_publication(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let repository = str_arg(args, "repository")?;
    let base = str_arg(args, "base")?;
    let base_commit = str_arg(args, "base_commit")?;
    let branch = str_arg(args, "branch")?;
    let commit_sha = str_arg(args, "commit_sha")?;
    let tree_sha = str_arg(args, "tree_sha")?;
    let pull_request_url = str_arg(args, "pull_request_url")?;
    let draft = bool_arg(args, "draft", false)?;
    let confirmed = bool_arg(args, "confirmed", false)?;
    let _ = opt_str(args, "session_token")?;
    let run = load_run(fixture, run_id)?;
    require_status(&run, "verified")?;
    require_attempt(&run, attempt_id)?;
    require_review(&run)?;
    if !confirmed {
        return Err("publication receipt requires confirmed=true".into());
    }
    update_run(fixture, run_id, "published", |value| {
        value["delivery"] = json!({
            "repository": repository, "base": base, "base_commit": base_commit,
            "branch": branch, "commit_sha": commit_sha, "tree_sha": tree_sha,
            "pull_request_url": pull_request_url, "draft": draft,
        });
    })?;
    Payload::object(json!({"run_id": run_id, "pull_request_url": pull_request_url}))
}

pub(super) fn dev_resume(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let _ = opt_str(args, "session_token")?;
    let run = load_run(fixture, run_id)?;
    require_status(&run, "paused")?;
    require_attempt(&run, attempt_id)?;
    update_run(fixture, run_id, "running", |_| {})?;
    Payload::object(json!({"run_id": run_id, "status": "running"}))
}

pub(super) fn dev_review(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let _ = opt_str(args, "session_token")?;
    let run = load_run(fixture, run_id)?;
    require_attempt(&run, attempt_id)?;
    let Some(attempt) = trusted_attempt(&run) else {
        return Err("review requires a verified attempt (verified_tree and exit code 0)".into());
    };
    let verified_tree = attempt["verified_tree"]
        .as_str()
        .unwrap_or_default()
        .to_owned();
    update_run(fixture, run_id, "verified", |value| {
        value["review"] = json!({"decision": "approved", "verified_tree": verified_tree});
    })?;
    Payload::object(json!({
        "run_id": run_id, "decision": "approved", "verified_tree": verified_tree,
    }))
}

pub(super) fn dev_submit_patch(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let patch = str_arg(args, "patch")?;
    let _ = opt_str(args, "session_token")?;
    let run = load_run(fixture, run_id)?;
    require_status(&run, "running")?;
    require_attempt(&run, attempt_id)?;
    let revision = run.attempts().len() as i64 + 1;
    update_run(fixture, run_id, "submitted", |value| {
        let mut attempts = value["attempts"].as_array().cloned().unwrap_or_default();
        attempts.push(json!({
            "id": attempt_id, "revision": revision, "patch": patch,
            "status": "submitted", "check_exit_code": null, "verified_tree": null,
        }));
        value["attempts"] = Value::Array(attempts);
    })?;
    Payload::object(json!({
        "run_id": run_id, "attempt_id": attempt_id, "status": "submitted",
        "revision": revision,
    }))
}

pub(super) fn dev_workspace_context(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let workspace_id = str_arg(args, "workspace_id")?;
    check_workspace_id(workspace_id)?;
    let coverage_paths = opt_str_list_len(args, "coverage_paths")?;
    if coverage_paths > 128 {
        return Err("coverage_paths: at most 128 entries".into());
    }
    // Read-only: require the workspace to be registered in the fixture registry.
    let db = fixture.database()?;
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

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
    use std::path::PathBuf;

    const SCHEMA_TABLES: &str = "CREATE TABLE workspaces (id TEXT PRIMARY KEY, name TEXT, root_path TEXT, created_at TEXT);
         CREATE TABLE workflow_runs (id TEXT PRIMARY KEY, status TEXT NOT NULL, attempt_id TEXT, payload TEXT NOT NULL);
         CREATE TABLE workflow_events (run_id TEXT, status TEXT, attempt_id TEXT);";

    struct Env {
        root: PathBuf,
        run_verified: String,
        run_running: String,
        run_paused: String,
        run_rebase: String,
        run_pub_local: String,
        run_pub_export: String,
        run_pub_record: String,
        attempt_verified: String,
        attempt_running: String,
        attempt_paused: String,
        attempt_rebase: String,
        attempt_pub_local: String,
        attempt_pub_export: String,
        attempt_pub_record: String,
        run_ctx: String,
        task_id: String,
        workspace_id: String,
    }

    fn git(root: &std::path::Path, args: &[&str]) -> Result<String, Failure> {
        let output = std::process::Command::new("git")
            .arg("-C")
            .arg(root)
            .args(args)
            .env_clear()
            .env("PATH", "/usr/bin:/bin")
            .env("HOME", root)
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_CONFIG_GLOBAL", "/dev/null")
            .output()?;
        if !output.status.success() {
            return Err(format!(
                "git {} failed: {}",
                args.join(" "),
                String::from_utf8_lossy(&output.stderr)
            )
            .into());
        }
        Ok(String::from_utf8_lossy(&output.stdout).trim().to_owned())
    }

    impl Env {
        fn new() -> Result<Option<Self>, Failure> {
            let root =
                std::path::Path::new("/tmp").join(format!("mcp-lab-wf-{}", uuid::Uuid::new_v4()));
            std::fs::DirBuilder::new().mode(0o700).create(&root)?;
            let workspace = root.join("workspace");
            std::fs::DirBuilder::new().mode(0o700).create(&workspace)?;
            git(
                &workspace,
                &[
                    "init",
                    "--initial-branch=main",
                    "--object-format=sha1",
                    "--template=",
                ],
            )?;
            git(&workspace, &["config", "user.name", "MCP Lab Test"])?;
            git(&workspace, &["config", "user.email", "test@localhost"])?;
            git(&workspace, &["config", "core.hooksPath", "/dev/null"])?;
            std::fs::write(workspace.join("file.txt"), "before\n")?;
            git(&workspace, &["add", "file.txt"])?;
            git(&workspace, &["commit", "-m", "fixture base"])?;
            let base = git(&workspace, &["rev-parse", "HEAD"])?;
            std::fs::write(workspace.join("file.txt"), "after\n")?;
            git(&workspace, &["add", "file.txt"])?;
            let patch = git(&workspace, &["diff", "--cached", "--binary"])? + "\n";
            let tree = git(&workspace, &["write-tree"])?;
            git(&workspace, &["reset", "--hard", "HEAD"])?;
            let workspace_id = uuid::Uuid::new_v4().to_string();
            let run_verified = "a".repeat(32);
            let run_running = "b".repeat(32);
            let run_paused = "c".repeat(32);
            let run_rebase = "d".repeat(32);
            let attempt_verified = "e".repeat(32);
            let attempt_running = "f".repeat(32);
            let attempt_paused = "0".repeat(32);
            let attempt_rebase = "1".repeat(32);
            let run_pub_local = "7".repeat(32);
            let run_pub_export = "8".repeat(32);
            let run_pub_record = "9".repeat(32);
            let run_ctx = "6".repeat(32);
            let attempt_pub_local = "2".repeat(32);
            let attempt_pub_export = "3".repeat(32);
            let attempt_pub_record = "4".repeat(32);
            let task_id = crate::dev_tasks::native_task_id("ml", "ml-claim");

            let verified = json!({
                "id": run_verified, "status": "verified", "beads_task": task_id,
                "workspace_id": workspace_id, "beads_principal": "owner",
                "attempts": [{"id": attempt_verified, "revision": 1, "patch": "p",
                               "status": "verified", "check_exit_code": 0,
                               "verified_tree": "tree1"}],
                "review": {"decision": "approved", "verified_tree": "tree1"},
            });
            let running = json!({
                "id": run_running, "status": "running", "beads_task": task_id,
                "workspace_id": workspace_id, "beads_principal": "owner",
                "attempts": [{"id": attempt_running, "revision": 1, "patch": null,
                              "status": "running", "check_exit_code": null,
                              "verified_tree": null}],
            });
            let paused = json!({
                "id": run_paused, "status": "paused", "beads_task": task_id,
                "workspace_id": workspace_id, "beads_principal": "owner",
                "attempts": [{"id": attempt_paused, "revision": 1, "patch": null,
                              "status": "paused", "check_exit_code": null,
                              "verified_tree": null}],
            });
            let rebase = json!({
                "id": run_rebase, "status": "running", "beads_task": task_id,
                "workspace_id": workspace_id, "beads_principal": "owner",
                "attempts": [{"id": attempt_rebase, "revision": 1, "patch": null,
                              "status": "running", "check_exit_code": null,
                              "verified_tree": null}],
                "rebase": {"base": "base1", "head": "head1", "branch": "cand",
                           "candidate_sha256": "sha1", "revision": 1},
            });
            let pub_local = json!({
                "id": run_pub_local, "status": "verified", "beads_task": task_id,
                "workspace_id": workspace_id, "beads_principal": "owner",
                "attempts": [{"id": attempt_pub_local, "revision": 1, "patch": patch,
                               "base_commit": base, "status": "verified", "check_exit_code": 0,
                               "verified_tree": tree}],
                "review": {"decision": "approved", "verified_tree": tree},
            });
            let pub_export = json!({
                "id": run_pub_export, "status": "verified", "beads_task": task_id,
                "workspace_id": workspace_id, "beads_principal": "owner",
                "attempts": [{"id": attempt_pub_export, "revision": 1, "patch": "p",
                               "status": "verified", "check_exit_code": 0,
                               "verified_tree": "tree1"}],
                "review": {"decision": "approved", "verified_tree": "tree1"},
            });
            let pub_record = json!({
                "id": run_pub_record, "status": "verified", "beads_task": task_id,
                "workspace_id": workspace_id, "beads_principal": "owner",
                "attempts": [{"id": attempt_pub_record, "revision": 1, "patch": "p",
                               "status": "verified", "check_exit_code": 0,
                               "verified_tree": "tree1"}],
                "review": {"decision": "approved", "verified_tree": "tree1"},
            });
            let ctx = json!({
                "id": run_ctx, "status": "verified", "beads_task": task_id,
                "workspace_id": workspace_id, "beads_principal": "owner",
                "attempts": [{"id": run_ctx, "revision": 1, "patch": "p",
                               "status": "verified", "check_exit_code": 0,
                               "verified_tree": "tree1"}],
                "review": {"decision": "approved", "verified_tree": "tree1"},
            });
            let runs = [
                verified, running, paused, rebase, pub_local, pub_export, pub_record, ctx,
            ];

            // Writable rollback-journal fixture and a closed read-only snapshot.
            for name in [
                crate::fixture::WRITABLE_DATABASE,
                "workspace-snapshot.sqlite3",
            ] {
                let path = root.join(name);
                let db = rusqlite::Connection::open(&path)?;
                db.pragma_update(None, "user_version", crate::fixture::SCHEMA)?;
                db.execute_batch(SCHEMA_TABLES)?;
                db.execute(
                    "INSERT INTO workspaces VALUES (?1, 'ws', ?2, 'now')",
                    params![
                        workspace_id,
                        workspace.to_str().ok_or("invalid fixture path")?
                    ],
                )?;
                for run in &runs {
                    let status = run["status"].as_str().unwrap();
                    let attempt = run["attempts"][0]["id"].as_str().unwrap();
                    let payload = run.to_string();
                    db.execute(
                        "INSERT INTO workflow_runs VALUES (?1, ?2, ?3, ?4)",
                        params![run["id"].as_str().unwrap(), status, attempt, payload],
                    )?;
                }
                drop(db);
                std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
            }

            // REAL native Beads store: the pinned bd provisions an embedded
            // Dolt store and seeds the one open task the workflow claims.
            let binary = match crate::dev_tasks::pinned_bd_binary() {
                Some(binary) => binary,
                None => {
                    eprintln!(
                        "skipping dev_workflow native Beads tests: pinned bd binary unavailable"
                    );
                    return Ok(None);
                }
            };
            let native_dir = root.join("native");
            std::fs::DirBuilder::new().mode(0o700).create(&native_dir)?;
            std::fs::copy(&binary, native_dir.join("bd"))?;
            std::fs::set_permissions(
                native_dir.join("bd"),
                std::fs::Permissions::from_mode(0o500),
            )?;
            let fixture = Fixture::open(&root, true)?;
            let client = crate::dev_tasks::native::provision_store(&fixture, &workspace_id, "ml")?;
            crate::dev_tasks::native::create(
                &client,
                "claim me",
                "seed description",
                "ml-claim",
                2,
                "task",
            )?;

            Ok(Some(Self {
                root,
                run_verified,
                run_running,
                run_paused,
                run_rebase,
                attempt_verified,
                attempt_running,
                attempt_paused,
                attempt_rebase,
                run_pub_local,
                run_pub_export,
                run_pub_record,
                run_ctx,
                attempt_pub_local,
                attempt_pub_export,
                attempt_pub_record,
                task_id,
                workspace_id,
            }))
        }

        fn writable(&self) -> Result<Fixture<'_>, Failure> {
            Fixture::open_disposable(&self.root, true)
        }

        fn readonly(&self) -> Result<Fixture<'_>, Failure> {
            Fixture::open_disposable(&self.root, false)
        }
    }

    impl Drop for Env {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.root);
        }
    }

    type Route =
        fn(&Fixture<'_>, &serde_json::Map<String, serde_json::Value>) -> Result<Payload, Failure>;

    fn args(pairs: &[(&str, Value)]) -> serde_json::Map<String, Value> {
        pairs
            .iter()
            .map(|(key, value)| ((*key).to_owned(), value.clone()))
            .collect()
    }

    /// Provision the disposable native Beads environment, or skip the test
    /// when the pinned bd binary is unavailable. Never falls back to JSON.
    fn env() -> Result<Option<Env>, Failure> {
        Env::new()
    }

    /// Read one task straight from the native store with the pinned bd CLI.
    fn bd_show(env: &Env, task_id: &str) -> Result<Value, Failure> {
        let output = std::process::Command::new(env.root.join("native").join("bd"))
            .args(["--sandbox", "show", task_id, "--json", "--readonly"])
            .env("HOME", &env.root)
            .env("BEADS_DIR", env.root.join("beads").join(&env.workspace_id))
            .env("BD_NON_INTERACTIVE", "1")
            .env("BD_DISABLE_METRICS", "1")
            .env("CI", "true")
            .output()?;
        if !output.status.success() {
            return Err(format!(
                "bd show failed: {}",
                String::from_utf8_lossy(&output.stderr)
            )
            .into());
        }
        let rows: Vec<Value> = serde_json::from_slice(&output.stdout)?;
        rows.into_iter()
            .next()
            .ok_or("bd show returned no task".into())
    }

    // Every mutation handler succeeds on a qualified writable fixture.
    #[test]
    fn qualified_writable_fixture_succeeds_for_each_mutation() -> Result<(), Failure> {
        let Some(env) = env()? else { return Ok(()) };
        let fixture = env.writable()?;
        let cases: Vec<(&str, Route, serde_json::Map<String, Value>)> = vec![
            (
                "dev_claim",
                dev_claim,
                args(&[
                    ("task_id", json!(env.task_id)),
                    ("workspace_id", json!(env.workspace_id)),
                    ("agent_id", json!("owner")),
                ]),
            ),
            (
                "dev_review",
                dev_review,
                args(&[
                    ("run_id", json!(env.run_verified)),
                    ("attempt_id", json!(env.attempt_verified)),
                ]),
            ),
            (
                "dev_publish_local",
                dev_publish_local,
                args(&[
                    ("run_id", json!(env.run_pub_local)),
                    ("attempt_id", json!(env.attempt_pub_local)),
                    ("confirmed", json!(true)),
                ]),
            ),
            (
                "dev_publish_export",
                dev_publish_export,
                args(&[
                    ("run_id", json!(env.run_pub_export)),
                    ("attempt_id", json!(env.attempt_pub_export)),
                    ("confirmed", json!(true)),
                ]),
            ),
            (
                "dev_record_publication",
                dev_record_publication,
                args(&[
                    ("run_id", json!(env.run_pub_record)),
                    ("attempt_id", json!(env.attempt_pub_record)),
                    ("repository", json!("example/repo")),
                    ("base", json!("main")),
                    ("base_commit", json!("c".repeat(40))),
                    ("branch", json!("candidate")),
                    ("commit_sha", json!("f".repeat(40))),
                    ("tree_sha", json!("0".repeat(40))),
                    ("pull_request_url", json!("https://example.invalid/pr/1")),
                    ("confirmed", json!(true)),
                ]),
            ),
            (
                "dev_handoff_save",
                dev_handoff,
                args(&[
                    ("run_id", json!(env.run_running)),
                    ("attempt_id", json!(env.attempt_running)),
                    ("action", json!("save")),
                    ("confirmed", json!(true)),
                    ("expected_revision", json!(1)),
                ]),
            ),
            (
                "dev_heartbeat",
                dev_heartbeat,
                args(&[
                    ("run_id", json!(env.run_running)),
                    ("attempt_id", json!(env.attempt_running)),
                ]),
            ),
            (
                "dev_submit_patch",
                dev_submit_patch,
                args(&[
                    ("run_id", json!(env.run_running)),
                    ("attempt_id", json!(env.attempt_running)),
                    ("patch", json!("diff --git a/x b/x")),
                ]),
            ),
            (
                "dev_resume",
                dev_resume,
                args(&[
                    ("run_id", json!(env.run_paused)),
                    ("attempt_id", json!(env.attempt_paused)),
                ]),
            ),
            (
                "dev_rebase",
                dev_rebase,
                args(&[
                    ("run_id", json!(env.run_rebase)),
                    ("attempt_id", json!(env.attempt_rebase)),
                    ("expected_base", json!("base1")),
                    ("expected_head", json!("head1")),
                    ("expected_branch", json!("cand")),
                    ("expected_revision", json!(1)),
                    ("expected_candidate_sha256", json!("sha1")),
                ]),
            ),
            (
                "dev_complete",
                dev_complete,
                args(&[
                    ("run_id", json!(env.run_verified)),
                    ("attempt_id", json!(env.attempt_verified)),
                ]),
            ),
        ];
        for (name, route, call) in cases {
            let payload = route(&fixture, &call)
                .unwrap_or_else(|error| panic!("{name} refused a qualified run: {error}"));
            assert!(
                payload.structured.is_object(),
                "{name} returned a non-object payload"
            );
        }
        let workspace = env.root.join("workspace");
        let branch = format!("refs/heads/mcp-lab/candidate/{}", env.attempt_pub_local);
        let candidate_tree = git(&workspace, &["rev-parse", &format!("{branch}^{{tree}}")])?;
        assert_eq!(
            git(&workspace, &["show", &format!("{branch}:file.txt")])?,
            "after"
        );
        assert_eq!(git(&workspace, &["show", "HEAD:file.txt"])?, "before");
        assert_eq!(
            std::fs::read_to_string(workspace.join("file.txt"))?,
            "before\n"
        );
        assert_eq!(git(&workspace, &["status", "--porcelain"])?, "");
        assert_ne!(
            candidate_tree,
            git(&workspace, &["rev-parse", "HEAD^{tree}"])?
        );
        assert_eq!(
            git(&workspace, &["rev-parse", &format!("{branch}^")])?,
            git(&workspace, &["rev-parse", "HEAD"])?
        );
        // Read-only handlers succeed without mutating the fixture.
        let context = dev_context(&fixture, &args(&[("target", json!(env.run_ctx))]))?;
        assert_eq!(context.structured["status"], json!("verified"));
        let workspace = dev_workspace_context(
            &fixture,
            &args(&[("workspace_id", json!(env.workspace_id))]),
        )?;
        assert_eq!(workspace.structured["registered"], json!(true));
        Ok(())
    }

    // Wrong role: a read-only fixture refuses every mutation but allows reads.
    #[test]
    fn read_only_fixture_refuses_mutations() -> Result<(), Failure> {
        let Some(env) = env()? else { return Ok(()) };
        let fixture = env.readonly()?;
        let mutations: Vec<(&str, Route, serde_json::Map<String, Value>)> = vec![
            (
                "dev_claim",
                dev_claim,
                args(&[
                    ("task_id", json!(env.task_id)),
                    ("workspace_id", json!(env.workspace_id)),
                ]),
            ),
            (
                "dev_review",
                dev_review,
                args(&[
                    ("run_id", json!(env.run_verified)),
                    ("attempt_id", json!(env.attempt_verified)),
                ]),
            ),
            (
                "dev_complete",
                dev_complete,
                args(&[
                    ("run_id", json!(env.run_verified)),
                    ("attempt_id", json!(env.attempt_verified)),
                ]),
            ),
            (
                "dev_publish_local",
                dev_publish_local,
                args(&[
                    ("run_id", json!(env.run_verified)),
                    ("attempt_id", json!(env.attempt_verified)),
                    ("confirmed", json!(true)),
                ]),
            ),
            (
                "dev_submit_patch",
                dev_submit_patch,
                args(&[
                    ("run_id", json!(env.run_running)),
                    ("attempt_id", json!(env.attempt_running)),
                    ("patch", json!("p")),
                ]),
            ),
            (
                "dev_heartbeat",
                dev_heartbeat,
                args(&[
                    ("run_id", json!(env.run_running)),
                    ("attempt_id", json!(env.attempt_running)),
                ]),
            ),
            (
                "dev_resume",
                dev_resume,
                args(&[
                    ("run_id", json!(env.run_paused)),
                    ("attempt_id", json!(env.attempt_paused)),
                ]),
            ),
        ];
        for (name, route, call) in mutations {
            let error = route(&fixture, &call)
                .err()
                .unwrap_or_else(|| panic!("{name} succeeded on a read-only fixture"));
            assert!(
                error
                    .to_string()
                    .contains("writable fixture was not explicitly selected"),
                "{name} refused for the wrong reason: {error}"
            );
        }
        let workspace = env.root.join("workspace");
        assert_eq!(
            git(
                &workspace,
                &["for-each-ref", "--format=%(refname)", "refs/heads/mcp-lab/"]
            )?,
            ""
        );
        assert_eq!(git(&workspace, &["status", "--porcelain"])?, "");
        // Read-only handlers still succeed on the read-only fixture.
        assert!(dev_context(&fixture, &args(&[("target", json!(env.run_verified))]),).is_ok());
        assert!(
            dev_workspace_context(
                &fixture,
                &args(&[("workspace_id", json!(env.workspace_id))]),
            )
            .is_ok()
        );
        Ok(())
    }

    // Unqualified runs and malformed IDs refuse without mutating the fixture.
    #[test]
    fn unqualified_routes_refuse_without_mutation() -> Result<(), Failure> {
        let Some(env) = env()? else { return Ok(()) };
        let fixture = env.writable()?;
        let before = std::fs::read_dir(&env.root)?.count();
        let routes: [(&str, Route, serde_json::Map<String, Value>); 6] = [
            (
                "dev_complete_unknown",
                dev_complete,
                args(&[
                    ("run_id", json!("f".repeat(32))),
                    ("attempt_id", json!("b".repeat(32))),
                ]),
            ),
            (
                "dev_review_bad_id",
                dev_review,
                args(&[
                    ("run_id", json!("run")),
                    ("attempt_id", json!("b".repeat(32))),
                ]),
            ),
            (
                "dev_submit_bad_status",
                dev_submit_patch,
                args(&[
                    ("run_id", json!(env.run_verified)),
                    ("attempt_id", json!(env.attempt_verified)),
                    ("patch", json!("p")),
                ]),
            ),
            (
                "dev_rebase_no_candidate",
                dev_rebase,
                args(&[
                    ("run_id", json!(env.run_verified)),
                    ("attempt_id", json!(env.attempt_verified)),
                    ("expected_base", json!("b")),
                    ("expected_head", json!("h")),
                    ("expected_branch", json!("c")),
                    ("expected_revision", json!(1)),
                    ("expected_candidate_sha256", json!("s")),
                ]),
            ),
            (
                "dev_handoff_wrong_attempt",
                dev_handoff,
                args(&[
                    ("run_id", json!(env.run_running)),
                    ("attempt_id", json!("9".repeat(32))),
                    ("action", json!("save")),
                    ("confirmed", json!(true)),
                ]),
            ),
            (
                "dev_workspace_unknown",
                dev_workspace_context,
                args(&[("workspace_id", json!("0".repeat(36)))]),
            ),
        ];
        for (name, route, call) in routes {
            assert!(
                route(&fixture, &call).is_err(),
                "{name} accepted an unqualified run"
            );
        }
        assert_eq!(std::fs::read_dir(&env.root)?.count(), before);
        Ok(())
    }

    #[test]
    fn integration_selection_matches_python_bounds_and_uniqueness() -> Result<(), Failure> {
        for args in [
            serde_json::json!({}),
            serde_json::json!({"combine_with": null}),
        ] {
            assert_eq!(
                validate_combine_with(args.as_object().unwrap(), "primary")?,
                0
            );
        }
        for count in 1..=7 {
            let ids: Vec<_> = (0..count).map(|i| format!("run-{i}")).collect();
            let args = serde_json::json!({"combine_with": ids});
            assert_eq!(
                validate_combine_with(args.as_object().unwrap(), "primary")?,
                count
            );
        }
        for items in [
            serde_json::json!([]),
            serde_json::json!(["primary"]),
            serde_json::json!(["a", "a"]),
            serde_json::json!(["a", "b", "c", "d", "e", "f", "g", "h"]),
            serde_json::json!(["a", 42]),
        ] {
            let args = serde_json::json!({"combine_with": items});
            assert!(validate_combine_with(args.as_object().unwrap(), "primary").is_err());
        }
        Ok(())
    }

    #[test]
    fn list_validation_checks_all_elements_without_copying() -> Result<(), Failure> {
        let args = serde_json::json!({"valid": ["a", "b"], "invalid": ["a", 42], "null": null, "scalar": "x"});
        let args = args.as_object().unwrap();
        assert_eq!(opt_str_list_len(args, "valid")?, 2);
        assert_eq!(opt_str_list_len(args, "null")?, 0);
        assert_eq!(opt_str_list_len(args, "missing")?, 0);
        assert_eq!(
            opt_str_list_len(args, "invalid").unwrap_err().to_string(),
            "invalid: items must be strings"
        );
        assert_eq!(
            opt_str_list_len(args, "scalar").unwrap_err().to_string(),
            "scalar: Input should be a valid array"
        );
        Ok(())
    }

    /// The handlers and the pinned `bd` CLI must see the SAME native store
    /// state: a claim taken by dev_claim is visible to bd as in_progress and
    /// owned by the same principal, and dev_heartbeat renews that live lease.
    #[test]
    fn native_store_state_matches_the_bd_cli() -> Result<(), Failure> {
        let Some(env) = env()? else { return Ok(()) };
        let fixture = env.writable()?;
        let claimed = dev_claim(
            &fixture,
            &args(&[
                ("task_id", json!(env.task_id)),
                ("workspace_id", json!(env.workspace_id)),
                ("agent_id", json!("owner")),
            ]),
        )?;
        assert_eq!(claimed.structured["task"]["status"], json!("in_progress"));
        assert_eq!(claimed.structured["task"]["assignee"], json!("owner"));
        let record = bd_show(&env, &env.task_id)?;
        assert_eq!(record["id"], json!(env.task_id));
        assert_eq!(record["status"], json!("in_progress"));
        assert_eq!(record["assignee"], json!("owner"));
        // The run receipt and the native lease agree on the claimant.
        let context = dev_context(&fixture, &args(&[("target", json!(env.run_running))]))?;
        assert_eq!(context.structured["task_id"], json!(env.task_id));
        // The holder renews the live lease; bd still sees the same claim.
        let heartbeat = dev_heartbeat(
            &fixture,
            &args(&[
                ("run_id", json!(env.run_running)),
                ("attempt_id", json!(env.attempt_running)),
            ]),
        )?;
        assert_eq!(heartbeat.structured["renewed"], json!(true));
        let after = bd_show(&env, &env.task_id)?;
        assert_eq!(after["status"], json!("in_progress"));
        assert_eq!(after["assignee"], json!("owner"));
        Ok(())
    }
}
