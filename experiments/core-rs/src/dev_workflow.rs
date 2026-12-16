//! Stage-1 fixture-only port of the dev-workflow tools from src/mcp_lab/server.py.
//!
//! Signatures and tool names match the Python surface exactly; argument
//! validation mirrors the Python defaults and constraints. Output parity is
//! deferred to a later stage. Until then all placeholders fail closed.
use crate::{
    Failure, Payload,
    fixture::{Fixture, check_workspace_id},
    git_worktree,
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

fn opt_str(
    args: &serde_json::Map<String, serde_json::Value>,
    key: &str,
) -> Result<Option<String>, Failure> {
    match args.get(key) {
        None | Some(serde_json::Value::Null) => Ok(None),
        Some(serde_json::Value::String(value)) => Ok(Some(value.clone())),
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

fn opt_str_list(
    args: &serde_json::Map<String, serde_json::Value>,
    key: &str,
) -> Result<Vec<String>, Failure> {
    match args.get(key) {
        None | Some(serde_json::Value::Null) => Ok(Vec::new()),
        Some(serde_json::Value::Array(items)) => items
            .iter()
            .map(|item| {
                item.as_str()
                    .map(str::to_owned)
                    .ok_or_else(|| format!("{key}: items must be strings").into())
            })
            .collect(),
        _ => Err(format!("{key}: Input should be a valid array").into()),
    }
}

fn echo(_args: serde_json::Value) -> Result<Payload, Failure> {
    Err("workflow operation is not implemented on this fixture".into())
}

pub(super) fn dev_claim(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let task_id = str_arg(args, "task_id")?;
    let workspace_id = str_arg(args, "workspace_id")?;
    check_workspace_id(workspace_id)?;
    echo(serde_json::json!({
        "task_id": task_id,
        "workspace_id": workspace_id,
        "profile_id": opt_str(args, "profile_id")?,
        "agent_id": opt_str(args, "agent_id")?,
        "spec_change": opt_str(args, "spec_change")?,
        "project_id": opt_str(args, "project_id")?,
        "session_token": opt_str(args, "session_token")?,
    }))
}

pub(super) fn dev_complete(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    echo(serde_json::json!({
        "run_id": run_id,
        "attempt_id": attempt_id,
        "session_token": opt_str(args, "session_token")?,
    }))
}

pub(super) fn dev_context(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let target = str_arg(args, "target")?;
    let workspace_id = opt_str(args, "workspace_id")?;
    if let Some(id) = &workspace_id {
        check_workspace_id(id)?;
    }
    let text_offset = int_arg(args, "text_offset", 0, 0)?;
    let text_limit = int_arg(args, "text_limit", 2000, 0)?;
    echo(serde_json::json!({
        "target": target,
        "workspace_id": workspace_id,
        "text_field": opt_str(args, "text_field")?,
        "text_offset": text_offset,
        "text_limit": text_limit,
        "session_token": opt_str(args, "session_token")?,
    }))
}

pub(super) fn dev_git_status(
    fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let workspace_id = str_arg(args, "workspace_id")?;
    check_workspace_id(workspace_id)?;
    if std::env::var_os("MCP_LAB_SPIKE_WORKTREE_STATUS").as_deref()
        != Some(std::ffi::OsStr::new("1"))
    {
        return Err("closed synthetic worktree opt-in is required".into());
    }
    git_worktree::git_status(fixture, workspace_id)
}

pub(super) fn dev_handoff(
    _fixture: &Fixture<'_>,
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
    echo(serde_json::json!({
        "run_id": run_id,
        "attempt_id": attempt_id,
        "action": action,
        "session_token": opt_str(args, "session_token")?,
        "progress": opt_str(args, "progress")?.unwrap_or_default(),
        "next_step": opt_str(args, "next_step")?.unwrap_or_default(),
        "patch": opt_str(args, "patch")?,
        "expected_revision": expected_revision,
        "confirmed": bool_arg(args, "confirmed", false)?,
        "page_offset": page_offset,
        "expected_payload_sha256": opt_str(args, "expected_payload_sha256")?,
    }))
}

pub(super) fn dev_heartbeat(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    echo(serde_json::json!({
        "run_id": run_id,
        "attempt_id": attempt_id,
        "session_token": opt_str(args, "session_token")?,
    }))
}

pub(super) fn dev_publish_export(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    echo(serde_json::json!({
        "run_id": run_id,
        "attempt_id": attempt_id,
        "confirmed": bool_arg(args, "confirmed", false)?,
        "page_offset": opt_int(args, "page_offset")?,
        "expected_payload_sha256": opt_str(args, "expected_payload_sha256")?,
        "session_token": opt_str(args, "session_token")?,
    }))
}

pub(super) fn dev_publish_local(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    echo(serde_json::json!({
        "run_id": run_id,
        "attempt_id": attempt_id,
        "confirmed": bool_arg(args, "confirmed", false)?,
        "session_token": opt_str(args, "session_token")?,
    }))
}

pub(super) fn dev_publish_preview(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let combine_with = opt_str_list(args, "combine_with")?;
    if !combine_with.is_empty() && !(2..=8).contains(&combine_with.len()) {
        return Err("combine_with: expected between 2 and 8 run IDs".into());
    }
    echo(serde_json::json!({
        "run_id": run_id,
        "page_offset": opt_int(args, "page_offset")?,
        "expected_payload_sha256": opt_str(args, "expected_payload_sha256")?,
        "combine_with": combine_with,
    }))
}

pub(super) fn dev_rebase(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let expected_base = str_arg(args, "expected_base")?;
    let expected_head = str_arg(args, "expected_head")?;
    let expected_branch = str_arg(args, "expected_branch")?;
    let expected_revision = int_arg(args, "expected_revision", 0, 0)?;
    let expected_candidate_sha256 = str_arg(args, "expected_candidate_sha256")?;
    echo(serde_json::json!({
        "run_id": run_id,
        "attempt_id": attempt_id,
        "expected_base": expected_base,
        "expected_head": expected_head,
        "expected_branch": expected_branch,
        "expected_revision": expected_revision,
        "expected_candidate_sha256": expected_candidate_sha256,
        "session_token": opt_str(args, "session_token")?,
    }))
}

pub(super) fn dev_record_publication(
    _fixture: &Fixture<'_>,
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
    echo(serde_json::json!({
        "run_id": run_id,
        "attempt_id": attempt_id,
        "repository": repository,
        "base": base,
        "base_commit": base_commit,
        "branch": branch,
        "commit_sha": commit_sha,
        "tree_sha": tree_sha,
        "pull_request_url": pull_request_url,
        "draft": draft,
        "confirmed": bool_arg(args, "confirmed", false)?,
        "session_token": opt_str(args, "session_token")?,
    }))
}

pub(super) fn dev_resume(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    echo(serde_json::json!({
        "run_id": run_id,
        "attempt_id": attempt_id,
        "session_token": opt_str(args, "session_token")?,
    }))
}

pub(super) fn dev_review(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    echo(serde_json::json!({
        "run_id": run_id,
        "attempt_id": attempt_id,
        "session_token": opt_str(args, "session_token")?,
    }))
}

pub(super) fn dev_submit_patch(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let patch = str_arg(args, "patch")?;
    echo(serde_json::json!({
        "run_id": run_id,
        "attempt_id": attempt_id,
        "patch": patch,
        "session_token": opt_str(args, "session_token")?,
    }))
}

pub(super) fn dev_workspace_context(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let workspace_id = str_arg(args, "workspace_id")?;
    check_workspace_id(workspace_id)?;
    let coverage_paths = opt_str_list(args, "coverage_paths")?;
    if coverage_paths.len() > 128 {
        return Err("coverage_paths: at most 128 entries".into());
    }
    echo(serde_json::json!({
        "workspace_id": workspace_id,
        "coverage_paths": coverage_paths,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unimplemented_workflow_never_returns_success_or_echoes_credentials() {
        let marker = "fixture-secret-do-not-echo";
        let result = echo(serde_json::json!({"session_token": marker, "patch": marker}));
        match result {
            Err(error) => {
                assert_eq!(
                    error.to_string(),
                    "workflow operation is not implemented on this fixture"
                );
                assert!(!error.to_string().contains(marker));
            }
            Ok(_) => panic!("unimplemented workflow reported success"),
        }
    }
}
