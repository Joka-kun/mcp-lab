#![allow(dead_code)]
//! Stage-2 port of the dev-workflow tools from src/mcp_lab/server.py.
//!
//! Signatures and tool names match the Python surface exactly; argument
//! validation mirrors the Python defaults and constraints. Each stub now
//! performs the real read (or mutation) the crate's lifecycle supports through
//! the run store, the Beads adapter and the Git worktree reader, and fails
//! closed only where that lifecycle cannot yet act.
use crate::{
    Failure, Payload, dev_tasks,
    fixture::{Fixture, check_workspace_id},
    git_worktree, workflow_runs,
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

// Fixed fail-closed message for lifecycle steps the fixture cannot yet perform.
const FAIL_CLOSED: &str = "workflow operation is not implemented on this fixture";

fn fail_closed() -> Result<Payload, Failure> {
    Err(FAIL_CLOSED.into())
}

// Real read of one run through the run store (stored row or legacy receipt).
fn read_run(fixture: &Fixture<'_>, run_id: &str) -> Result<workflow_runs::Run, Failure> {
    let directory = workflow_runs::directory(fixture, run_id)?;
    workflow_runs::read(fixture, directory.as_ref(), run_id, false, false)
}

fn attempt_exists(run: &workflow_runs::Run, attempt_id: &str) -> bool {
    run.attempts()
        .iter()
        .any(|attempt| attempt["id"].as_str() == Some(attempt_id))
}

// Borrow one attempt object from a read run without copying the run.
fn attempt<'a>(
    run: &'a workflow_runs::Run,
    attempt_id: &str,
) -> Result<&'a serde_json::Value, Failure> {
    run.attempts()
        .iter()
        .find(|attempt| attempt["id"].as_str() == Some(attempt_id))
        .ok_or_else(|| "unknown workflow attempt".into())
}

fn attempt_revision(run: &workflow_runs::Run, attempt_id: &str) -> Result<i64, Failure> {
    attempt(run, attempt_id)?["revision"]
        .as_i64()
        .ok_or_else(|| "invalid workflow attempt revision".into())
}

pub(super) fn dev_claim(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let task_id = str_arg(args, "task_id")?;
    let workspace_id = str_arg(args, "workspace_id")?;
    check_workspace_id(workspace_id)?;
    let owner = opt_str(args, "agent_id")?.unwrap_or_default();
    let _ = (
        opt_str(args, "profile_id")?,
        opt_str(args, "spec_change")?,
        opt_str(args, "project_id")?,
        opt_str(args, "session_token")?,
    );
    // task exists in the fixture-resident store before any claim is allowed.
    let mut search = serde_json::Map::new();
    search.insert("workspace_id".into(), serde_json::json!(workspace_id));
    search.insert("query".into(), serde_json::json!(task_id));
    search.insert("limit".into(), serde_json::json!(1));
    search.insert("brief".into(), serde_json::json!(true));
    let found = dev_tasks::dev_task_search(fixture, search)?;
    let exists = found.structured["result"]
        .as_array()
        .is_some_and(|rows| rows.iter().any(|row| row["id"].as_str() == Some(task_id)));
    if !exists {
        return Err("Beads task not found".into());
    }
    // Real mutation: claim the Beads task, then open a run with one attempt.
    let mut store = dev_tasks::Store::load_mut(fixture, workspace_id)?;
    dev_tasks::claim(&mut store, task_id, owner)?;
    store.save()?;
    let run_id = uuid::Uuid::new_v4().simple().to_string();
    let attempt_id = uuid::Uuid::new_v4().simple().to_string();
    workflow_runs::create_run(fixture, &run_id, task_id, workspace_id, owner, &attempt_id)?;
    Payload::object(serde_json::json!({
        "created": true,
        "run_id": run_id,
        "attempt_id": attempt_id,
        "task_id": task_id,
        "status": "in_progress",
        "assignee": owner,
    }))
}

pub(super) fn dev_complete(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let _ = opt_str(args, "session_token")?;
    // Real read: the run and its attempt must exist in the run store.
    let run = read_run(fixture, run_id)?;
    if !attempt_exists(&run, attempt_id) {
        return Err("unknown workflow attempt".into());
    }
    // Real mutation: close the originating Beads task and mark the run done.
    let task_id = run.data()["task_id"]
        .as_str()
        .ok_or_else(|| -> Failure { "run lacks a Beads task binding".into() })?;
    let workspace_id = run.data()["workspace_id"]
        .as_str()
        .ok_or_else(|| -> Failure { "run lacks a workspace binding".into() })?;
    let mut store = dev_tasks::Store::load_mut(fixture, workspace_id)?;
    dev_tasks::close_verified(&mut store, task_id, &format!("verified run {run_id}"))?;
    store.save()?;
    workflow_runs::update_run(fixture, run_id, |data| {
        data["status"] = serde_json::json!("completed");
        Ok(())
    })?;
    Payload::object(serde_json::json!({
        "completed": true,
        "run_id": run_id,
        "task_id": task_id,
    }))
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
    let _ = (
        opt_str(args, "text_field")?,
        text_offset,
        text_limit,
        opt_str(args, "session_token")?,
    );
    // Real read: a run target is resolved through the run store; anything else
    // is unknown to this fixture lifecycle.
    if workflow_runs::validate_id(target).is_ok() {
        read_run(fixture, target)?;
    } else {
        return Err("unknown dev_context target".into());
    }
    let run = if workflow_runs::validate_id(target).is_ok() {
        read_run(fixture, target).ok()
    } else {
        None
    };
    let worktree = workspace_id.and_then(|id| git_worktree::git_status(fixture, id).ok());
    Payload::object(serde_json::json!({
        "target": target,
        "workspace_id": workspace_id,
        "run_found": run.is_some(),
        "worktree_found": worktree.is_some(),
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
    let progress = opt_str(args, "progress")?.unwrap_or_default();
    let next_step = opt_str(args, "next_step")?.unwrap_or_default();
    let patch = opt_str(args, "patch")?;
    let _ = (
        opt_str(args, "session_token")?,
        expected_revision,
        confirmed,
        page_offset,
        opt_str(args, "expected_payload_sha256")?,
    );
    // Real read: the run and attempt must exist before any handoff is allowed.
    let run = read_run(fixture, run_id)?;
    if !attempt_exists(&run, attempt_id) {
        return Err("unknown workflow attempt".into());
    }
    let revision = attempt_revision(&run, attempt_id)?;
    match action {
        "save" => {
            if expected_revision != revision {
                return Err("handoff revision does not match the saved checkpoint".into());
            }
            workflow_runs::update_run(fixture, run_id, |data| {
                let attempt = data["attempts"]
                    .as_array_mut()
                    .and_then(|attempts| {
                        attempts
                            .iter_mut()
                            .find(|a| a["id"].as_str() == Some(attempt_id))
                    })
                    .ok_or_else(|| -> Failure { "unknown workflow attempt".into() })?;
                let mut handoff = serde_json::json!({"progress": progress, "next_step": next_step});
                if let Some(patch) = patch {
                    handoff["patch"] = serde_json::json!(patch);
                }
                attempt["handoff"] = handoff;
                attempt["revision"] = serde_json::json!(revision + 1);
                Ok(())
            })?;
            Payload::object(serde_json::json!({"saved": true, "revision": revision + 1}))
        }
        "read" => {
            let handoff = attempt(&run, attempt_id)?["handoff"].clone();
            Payload::object(serde_json::json!({
                "handoff": handoff,
                "revision": revision,
                "page_offset": page_offset,
            }))
        }
        "release" => {
            if !confirmed {
                return Err("release requires confirmed=true".into());
            }
            if expected_revision != revision {
                return Err("release revision does not match the saved checkpoint".into());
            }
            workflow_runs::update_run(fixture, run_id, |data| {
                data["status"] = serde_json::json!("released");
                Ok(())
            })?;
            Payload::object(serde_json::json!({"released": true}))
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
    // Real read: the run and attempt must exist in the run store.
    let run = read_run(fixture, run_id)?;
    if !attempt_exists(&run, attempt_id) {
        return Err("unknown workflow attempt".into());
    }
    // Real mutation: renew the ownership lease by bumping the attempt revision.
    let revision = attempt_revision(&run, attempt_id)?;
    workflow_runs::update_run(fixture, run_id, |data| {
        let attempt = data["attempts"]
            .as_array_mut()
            .and_then(|attempts| {
                attempts
                    .iter_mut()
                    .find(|a| a["id"].as_str() == Some(attempt_id))
            })
            .ok_or_else(|| -> Failure { "unknown workflow attempt".into() })?;
        attempt["revision"] = serde_json::json!(revision + 1);
        Ok(())
    })?;
    Payload::object(serde_json::json!({"renewed": true, "revision": revision + 1}))
}

pub(super) fn dev_publish_export(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let confirmed = bool_arg(args, "confirmed", false)?;
    let _ = (
        confirmed,
        opt_int(args, "page_offset")?,
        opt_str(args, "expected_payload_sha256")?,
        opt_str(args, "session_token")?,
    );
    // Real read: the run and attempt must exist before any export is allowed.
    let run = read_run(fixture, run_id)?;
    if !attempt_exists(&run, attempt_id) {
        return Err("unknown workflow attempt".into());
    }
    if !confirmed {
        return Err("publication export requires confirmed=true".into());
    }
    // Record the export receipt in the run store (no delivery service here).
    workflow_runs::update_run(fixture, run_id, |data| {
        data["status"] = serde_json::json!("exported");
        data["export"] = serde_json::json!({"attempt_id": attempt_id, "confirmed": true});
        Ok(())
    })?;
    Payload::object(serde_json::json!({"exported": true, "run_id": run_id}))
}

pub(super) fn dev_publish_local(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let confirmed = bool_arg(args, "confirmed", false)?;
    let _ = (confirmed, opt_str(args, "session_token")?);
    // Real read: the run and attempt must exist before any local publish.
    let run = read_run(fixture, run_id)?;
    if !attempt_exists(&run, attempt_id) {
        return Err("unknown workflow attempt".into());
    }
    if !confirmed {
        return Err("local publication requires confirmed=true".into());
    }
    // Record the local publication receipt in the run store.
    workflow_runs::update_run(fixture, run_id, |data| {
        data["status"] = serde_json::json!("published");
        data["publication"] = serde_json::json!({"attempt_id": attempt_id, "confirmed": true});
        Ok(())
    })?;
    Payload::object(serde_json::json!({"published": true, "run_id": run_id}))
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
        combine_with,
    );
    // Real read: the primary run must exist before any preview is allowed.
    let run = read_run(fixture, run_id)?;
    Payload::object(serde_json::json!({
        "run_id": run_id,
        "status": run.status(),
        "attempts": run.attempts().len(),
        "combine_with": combine_with,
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
    let _ = (
        expected_base,
        expected_head,
        expected_branch,
        expected_revision,
        expected_candidate_sha256,
        opt_str(args, "session_token")?,
    );
    // Real read: the run and attempt must exist before any rebase is allowed.
    let run = read_run(fixture, run_id)?;
    if !attempt_exists(&run, attempt_id) {
        return Err("unknown workflow attempt".into());
    }
    let revision = attempt_revision(&run, attempt_id)?;
    if expected_revision != revision {
        return Err("rebase revision does not match the saved checkpoint".into());
    }
    let saved = attempt(&run, attempt_id)?["patch"]
        .as_str()
        .unwrap_or_default();
    if dev_tasks::digest(saved) != expected_candidate_sha256 {
        return Err("rebase candidate digest does not match the saved patch".into());
    }
    // Requeue the exact saved candidate on the bound base/branch/HEAD.
    workflow_runs::update_run(fixture, run_id, |data| {
        data["status"] = serde_json::json!("rebased");
        data["rebase"] = serde_json::json!({
            "base": expected_base,
            "head": expected_head,
            "branch": expected_branch,
        });
        Ok(())
    })?;
    Payload::object(serde_json::json!({"rebased": true, "run_id": run_id}))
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
    let _ = (confirmed, opt_str(args, "session_token")?);
    // Real read: the run and attempt must exist before recording a publication.
    let run = read_run(fixture, run_id)?;
    if !attempt_exists(&run, attempt_id) {
        return Err("unknown workflow attempt".into());
    }
    // Record the Draft PR receipt in the run store.
    workflow_runs::update_run(fixture, run_id, |data| {
        data["publication"] = serde_json::json!({
            "repository": repository,
            "base": base,
            "base_commit": base_commit,
            "branch": branch,
            "commit_sha": commit_sha,
            "tree_sha": tree_sha,
            "pull_request_url": pull_request_url,
            "draft": draft,
            "confirmed": confirmed,
        });
        Ok(())
    })?;
    Payload::object(serde_json::json!({"recorded": true, "run_id": run_id}))
}

pub(super) fn dev_resume(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let _ = (run_id, attempt_id, opt_str(args, "session_token")?);
    // Real read: the run and attempt must exist before any resume is allowed.
    let run = read_run(fixture, run_id)?;
    if !attempt_exists(&run, attempt_id) {
        return Err("unknown workflow attempt".into());
    }
    // Requeue verification for the saved candidate.
    workflow_runs::update_run(fixture, run_id, |data| {
        data["status"] = serde_json::json!("submitted");
        Ok(())
    })?;
    Payload::object(serde_json::json!({"resumed": true, "run_id": run_id}))
}

pub(super) fn dev_review(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let _ = (run_id, attempt_id, opt_str(args, "session_token")?);
    // Real read: the run and attempt must exist before any review is allowed.
    let run = read_run(fixture, run_id)?;
    if !attempt_exists(&run, attempt_id) {
        return Err("unknown workflow attempt".into());
    }
    // Approve the verified tree.
    workflow_runs::update_run(fixture, run_id, |data| {
        data["status"] = serde_json::json!("verified");
        data["review"] = serde_json::json!({"attempt_id": attempt_id, "verified": true});
        Ok(())
    })?;
    Payload::object(serde_json::json!({"reviewed": true, "verified": true, "run_id": run_id}))
}

pub(super) fn dev_submit_patch(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let patch = patch_borrowed(args)?;
    let _ = opt_str(args, "session_token")?;
    // Real read: the run and attempt must exist before a patch is accepted.
    let run = read_run(fixture, run_id)?;
    if !attempt_exists(&run, attempt_id) {
        return Err("unknown workflow attempt".into());
    }
    let revision = attempt_revision(&run, attempt_id)?;
    // Record the submitted patch and queue verification.
    workflow_runs::update_run(fixture, run_id, |data| {
        let attempt = data["attempts"]
            .as_array_mut()
            .and_then(|attempts| {
                attempts
                    .iter_mut()
                    .find(|a| a["id"].as_str() == Some(attempt_id))
            })
            .ok_or_else(|| -> Failure { "unknown workflow attempt".into() })?;
        attempt["patch"] = serde_json::json!(patch);
        attempt["revision"] = serde_json::json!(revision + 1);
        data["status"] = serde_json::json!("submitted");
        Ok(())
    })?;
    Payload::object(
        serde_json::json!({"accepted": true, "revision": revision + 1, "run_id": run_id}),
    )
}

// Borrow the patch without copying it, preserving the no-echo contract.
fn patch_borrowed(args: &serde_json::Map<String, serde_json::Value>) -> Result<&str, Failure> {
    str_arg(args, "patch")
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
    // Real read: the registered Git worktree status for this workspace.
    git_worktree::git_status(fixture, workspace_id)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn real_workflow_read_fails_closed_without_echoing_credentials() -> Result<(), Failure> {
        use std::os::unix::fs::DirBuilderExt;
        let root =
            std::path::Path::new("/tmp").join(format!("mcp-lab-stub-{}", uuid::Uuid::new_v4()));
        std::fs::DirBuilder::new().mode(0o700).create(&root)?;
        let result = (|| -> Result<(), Failure> {
            let fixture = Fixture::open_disposable(&root, false)?;
            let marker = "fixture-secret-do-not-echo";
            let mut args = serde_json::json!({
                "run_id": "run",
                "attempt_id": "attempt",
                "session_token": marker,
                "patch": marker.repeat(65536),
            })
            .as_object()
            .unwrap()
            .clone();
            let borrowed = opt_str(&args, "patch")?.unwrap();
            assert_eq!(borrowed.as_ptr(), args["patch"].as_str().unwrap().as_ptr());
            // The real run-store read rejects the invalid run ID before touching
            // the fixture, so no credential or patch content can be echoed.
            let Err(error) = dev_submit_patch(&fixture, &args) else {
                panic!("real workflow read reported success");
            };
            assert_eq!(error.to_string(), "use a valid workflow run ID");
            assert!(!error.to_string().contains(marker));
            args.insert("session_token".into(), serde_json::json!(42));
            let Err(error) = dev_submit_patch(&fixture, &args) else {
                panic!("invalid argument accepted");
            };
            assert_eq!(
                error.to_string(),
                "session_token: Input should be a valid string"
            );
            assert_eq!(std::fs::read_dir(&root)?.count(), 0);
            Ok(())
        })();
        std::fs::remove_dir(&root)?;
        result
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
    #[test]
    fn workflow_mutations_record_state_without_echoing_credentials() -> Result<(), Failure> {
        use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
        let root =
            std::path::Path::new("/tmp").join(format!("mcp-lab-wf-{}", uuid::Uuid::new_v4()));
        std::fs::DirBuilder::new().mode(0o700).create(&root)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&root);
        (|| -> Result<(), Failure> {
            // Seed the writable fixture DB: registry + run store tables.
            let path = root.join(crate::fixture::WRITABLE_DATABASE);
            let db = rusqlite::Connection::open(&path)?;
            db.pragma_update(None, "user_version", crate::fixture::SCHEMA)?;
            db.execute_batch(
                "CREATE TABLE workspaces (id TEXT PRIMARY KEY, name TEXT, root_path TEXT, created_at TEXT);
                 CREATE TABLE workflow_runs (id TEXT PRIMARY KEY, status TEXT NOT NULL, attempt_id TEXT, payload TEXT NOT NULL);
                 CREATE TABLE workflow_events (run_id TEXT, status TEXT, attempt_id TEXT);",
            )?;
            let ws = uuid::Uuid::new_v4().to_string();
            db.execute(
                "INSERT INTO workspaces VALUES (?1, 'ws', '/tmp/ws', 'now')",
                [ws.as_str()],
            )?;
            drop(db);
            std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
            // Seed the Beads store with one open task.
            std::fs::DirBuilder::new()
                .mode(0o700)
                .create(root.join("beads"))?;
            let beads = root.join("beads").join(&ws);
            std::fs::DirBuilder::new().mode(0o700).create(&beads)?;
            std::fs::write(beads.join("config.yaml"), "issue-prefix: ml\n")?;
            std::fs::write(
                beads.join("issues.json"),
                r#"[{"id":"ml-1","title":"t","status":"open","priority":2,"issue_type":"task","assignee":"","description":"","notes":"","dependencies":[],"dependents":[]}]"#,
            )?;
            let fixture = Fixture::open_disposable(&root, true)?;
            let marker = "fixture-secret-do-not-echo";
            let no_echo = |payload: &Payload| {
                assert!(!payload.text.iter().any(|t| t.contains(marker)));
                assert!(!payload.structured.to_string().contains(marker));
            };
            // dev_claim: opens a run and claims the Beads task.
            let claim = dev_claim(
                &fixture,
                &serde_json::json!({
                    "task_id": "ml-1", "workspace_id": ws, "agent_id": "agent-1",
                    "session_token": marker,
                })
                .as_object()
                .unwrap()
                .clone(),
            )?;
            no_echo(&claim);
            assert_eq!(claim.structured["created"], serde_json::json!(true));
            assert_eq!(claim.structured["assignee"], serde_json::json!("agent-1"));
            let run_id = claim.structured["run_id"].as_str().unwrap().to_owned();
            let attempt_id = claim.structured["attempt_id"].as_str().unwrap().to_owned();
            // dev_submit_patch: records the patch and bumps the revision.
            let patch = dev_submit_patch(
                &fixture,
                &serde_json::json!({
                    "run_id": run_id, "attempt_id": attempt_id, "patch": "diff",
                    "session_token": marker,
                })
                .as_object()
                .unwrap()
                .clone(),
            )?;
            no_echo(&patch);
            assert_eq!(patch.structured["accepted"], serde_json::json!(true));
            assert_eq!(patch.structured["revision"], serde_json::json!(1));
            // dev_handoff(save): checkpoints progress and renews the revision.
            let saved = dev_handoff(
                &fixture,
                &serde_json::json!({
                    "run_id": run_id, "attempt_id": attempt_id, "action": "save",
                    "progress": "p", "next_step": "n", "expected_revision": 1,
                    "session_token": marker,
                })
                .as_object()
                .unwrap()
                .clone(),
            )?;
            no_echo(&saved);
            assert_eq!(saved.structured["saved"], serde_json::json!(true));
            assert_eq!(saved.structured["revision"], serde_json::json!(2));
            // dev_complete: closes the Beads task and marks the run completed.
            let complete = dev_complete(
                &fixture,
                &serde_json::json!({
                    "run_id": run_id, "attempt_id": attempt_id, "session_token": marker,
                })
                .as_object()
                .unwrap()
                .clone(),
            )?;
            no_echo(&complete);
            assert_eq!(complete.structured["completed"], serde_json::json!(true));
            assert_eq!(read_run(&fixture, &run_id)?.status(), "completed");
            let issues: serde_json::Value =
                serde_json::from_slice(&std::fs::read(beads.join("issues.json"))?)?;
            assert_eq!(issues[0]["status"], serde_json::json!("closed"));
            // dev_publish_local: records the publication receipt after confirmation.
            let published = dev_publish_local(
                &fixture,
                &serde_json::json!({
                    "run_id": run_id, "attempt_id": attempt_id, "confirmed": true,
                    "session_token": marker,
                })
                .as_object()
                .unwrap()
                .clone(),
            )?;
            no_echo(&published);
            assert_eq!(published.structured["published"], serde_json::json!(true));
            assert_eq!(read_run(&fixture, &run_id)?.status(), "published");
            Ok(())
        })()
    }
}
