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

// Until the actual lifecycle is ported, validate borrowed arguments without
// materializing another JSON object containing credentials or patch contents.
fn unsupported_workflow() -> Result<Payload, Failure> {
    Err("workflow operation is not implemented on this fixture".into())
}

pub(super) fn dev_claim(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let task_id = str_arg(args, "task_id")?;
    let workspace_id = str_arg(args, "workspace_id")?;
    check_workspace_id(workspace_id)?;
    let _ = (
        task_id,
        workspace_id,
        opt_str(args, "profile_id")?,
        opt_str(args, "agent_id")?,
        opt_str(args, "spec_change")?,
        opt_str(args, "project_id")?,
        opt_str(args, "session_token")?,
    );
    unsupported_workflow()
}

pub(super) fn dev_complete(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let _ = (run_id, attempt_id, opt_str(args, "session_token")?);
    unsupported_workflow()
}

pub(super) fn dev_context(
    _fixture: &Fixture<'_>,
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
        target,
        workspace_id,
        opt_str(args, "text_field")?,
        text_offset,
        text_limit,
        opt_str(args, "session_token")?,
    );
    unsupported_workflow()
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
    let _ = (
        run_id,
        attempt_id,
        action,
        opt_str(args, "session_token")?,
        opt_str(args, "progress")?.unwrap_or_default(),
        opt_str(args, "next_step")?.unwrap_or_default(),
        opt_str(args, "patch")?,
        expected_revision,
        bool_arg(args, "confirmed", false)?,
        page_offset,
        opt_str(args, "expected_payload_sha256")?,
    );
    unsupported_workflow()
}

pub(super) fn dev_heartbeat(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let _ = (run_id, attempt_id, opt_str(args, "session_token")?);
    unsupported_workflow()
}

pub(super) fn dev_publish_export(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let _ = (
        run_id,
        attempt_id,
        bool_arg(args, "confirmed", false)?,
        opt_int(args, "page_offset")?,
        opt_str(args, "expected_payload_sha256")?,
        opt_str(args, "session_token")?,
    );
    unsupported_workflow()
}

pub(super) fn dev_publish_local(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let _ = (
        run_id,
        attempt_id,
        bool_arg(args, "confirmed", false)?,
        opt_str(args, "session_token")?,
    );
    unsupported_workflow()
}

pub(super) fn dev_publish_preview(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let combine_with = validate_combine_with(args, run_id)?;
    let _ = (
        run_id,
        opt_int(args, "page_offset")?,
        opt_str(args, "expected_payload_sha256")?,
        combine_with,
    );
    unsupported_workflow()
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
    let _ = (
        run_id,
        attempt_id,
        expected_base,
        expected_head,
        expected_branch,
        expected_revision,
        expected_candidate_sha256,
        opt_str(args, "session_token")?,
    );
    unsupported_workflow()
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
    let _ = (
        run_id,
        attempt_id,
        repository,
        base,
        base_commit,
        branch,
        commit_sha,
        tree_sha,
        pull_request_url,
        draft,
        bool_arg(args, "confirmed", false)?,
        opt_str(args, "session_token")?,
    );
    unsupported_workflow()
}

pub(super) fn dev_resume(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let _ = (run_id, attempt_id, opt_str(args, "session_token")?);
    unsupported_workflow()
}

pub(super) fn dev_review(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let _ = (run_id, attempt_id, opt_str(args, "session_token")?);
    unsupported_workflow()
}

pub(super) fn dev_submit_patch(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let run_id = str_arg(args, "run_id")?;
    let attempt_id = str_arg(args, "attempt_id")?;
    let patch = str_arg(args, "patch")?;
    let _ = (run_id, attempt_id, patch, opt_str(args, "session_token")?);
    unsupported_workflow()
}

pub(super) fn dev_workspace_context(
    _fixture: &Fixture<'_>,
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let workspace_id = str_arg(args, "workspace_id")?;
    check_workspace_id(workspace_id)?;
    let coverage_paths = opt_str_list_len(args, "coverage_paths")?;
    if coverage_paths > 128 {
        return Err("coverage_paths: at most 128 entries".into());
    }
    let _ = (workspace_id, coverage_paths);
    unsupported_workflow()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unimplemented_workflow_never_returns_success_or_echoes_credentials() -> Result<(), Failure> {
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
            let Err(error) = dev_submit_patch(&fixture, &args) else {
                panic!("unimplemented workflow reported success");
            };
            assert_eq!(
                error.to_string(),
                "workflow operation is not implemented on this fixture"
            );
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
    fn status_without_evidence_cannot_authorize_workflow_mutation() -> Result<(), Failure> {
        use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
        let root = std::path::Path::new("/tmp")
            .join(format!("mcp-lab-unverified-{}", uuid::Uuid::new_v4()));
        std::fs::DirBuilder::new().mode(0o700).create(&root)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&root);
        let path = root.join(crate::fixture::WRITABLE_DATABASE);
        let db = rusqlite::Connection::open(&path)?;
        db.pragma_update(None, "user_version", crate::fixture::SCHEMA)?;
        db.execute_batch(
            "CREATE TABLE workspaces (id TEXT PRIMARY KEY, name TEXT, root_path TEXT, created_at TEXT);
             CREATE TABLE workflow_runs (id TEXT PRIMARY KEY, status TEXT NOT NULL, attempt_id TEXT, payload TEXT NOT NULL);
             CREATE TABLE workflow_events (run_id TEXT, status TEXT, attempt_id TEXT);",
        )?;
        let id = "a".repeat(32);
        let attempt = "b".repeat(32);
        let workspace_id = uuid::Uuid::new_v4().to_string();
        db.execute(
            "INSERT INTO workspaces VALUES (?1, 'guard', '/tmp/ws', 'now')",
            [&workspace_id],
        )?;
        let payload = serde_json::json!({
            "id": id, "status": "submitted", "task_id": "ml-1",
            "beads_task": "ml-1", "workspace_id": workspace_id,
            "attempts": [{"id": attempt, "revision": 1, "patch": "unverified patch"}],
        })
        .to_string();
        db.execute(
            "INSERT INTO workflow_runs VALUES (?1, 'submitted', ?2, ?3)",
            rusqlite::params![id, attempt, payload],
        )?;
        drop(db);
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
        let beads = root.join("beads").join(&workspace_id);
        for dir in [root.join("beads"), beads.clone()] {
            std::fs::DirBuilder::new().mode(0o700).create(dir)?;
        }
        std::fs::write(beads.join("config.yaml"), "issue-prefix: ml\n")?;
        let issue_path = beads.join("issues.json");
        let issues = br#"[{"id":"ml-1","title":"guard","status":"in_progress","priority":2,"issue_type":"task","assignee":"owner","description":"","notes":"","dependencies":[],"dependents":[]}]"#;
        std::fs::write(&issue_path, issues)?;

        let fixture = Fixture::open_disposable(&root, true)?;
        let db = fixture.database()?;
        // Positive control: the run exists and can be loaded by the real store.
        assert_eq!(
            crate::workflow_runs::stored_run(&db, &id)?
                .unwrap()
                .status(),
            "submitted"
        );
        let marker = "foreign-session-not-an-owner";
        let args = serde_json::json!({
            "run_id": id, "attempt_id": attempt, "confirmed": true,
            "session_token": marker, "draft": true,
            "repository": "example/project", "base": "main",
            "base_commit": "1".repeat(40), "branch": "candidate",
            "commit_sha": "2".repeat(40), "tree_sha": "3".repeat(40),
            "pull_request_url": "https://github.com/example/project/pull/1",
            "workspace_id": workspace_id, "task_id": "ml-1",
            "action": "save", "expected_revision": 1,
            "progress": "foreign progress", "next_step": "foreign next step",
            "patch": "foreign replacement patch",
            "expected_base": "1".repeat(40), "expected_head": "2".repeat(40),
            "expected_branch": "candidate", "expected_candidate_sha256": "4".repeat(64),
        });
        let args = args.as_object().unwrap();
        // A status string is not a trusted worker result or publication receipt.
        for status in ["submitted", "verified"] {
            let mut row: serde_json::Value = serde_json::from_str(&payload)?;
            row["status"] = serde_json::json!(status);
            let baseline = row.to_string();
            fixture.write(|tx| {
                tx.execute(
                    "UPDATE workflow_runs SET status=?1, payload=?2 WHERE id=?3",
                    rusqlite::params![status, baseline, id],
                )?;
                Ok(())
            })?;
            assert_eq!(
                crate::workflow_runs::stored_run(&db, &id)?
                    .unwrap()
                    .status(),
                status
            );
            for (name, handler) in [
                (
                    "review",
                    dev_review
                        as fn(
                            &Fixture<'_>,
                            &serde_json::Map<String, serde_json::Value>,
                        ) -> Result<Payload, Failure>,
                ),
                ("complete", dev_complete),
                ("local", dev_publish_local),
                ("export", dev_publish_export),
                ("receipt", dev_record_publication),
                ("claim", dev_claim),
                ("heartbeat", dev_heartbeat),
                ("resume", dev_resume),
                ("rebase", dev_rebase),
                ("submit", dev_submit_patch),
                ("handoff-save", dev_handoff),
            ] {
                let error = handler(&fixture, args)
                    .err()
                    .unwrap_or_else(|| panic!("{name} accepted {status} without evidence"));
                assert!(!error.to_string().contains(marker));
                assert_eq!(std::fs::read(&issue_path)?, issues, "{name} modified Beads");
                let stored: (String, String, Option<String>) = db.query_row(
                    "SELECT status, payload, attempt_id FROM workflow_runs WHERE id=?1",
                    [&id],
                    |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
                )?;
                assert_eq!(stored.0, status);
                assert_eq!(stored.1, baseline);
                assert_eq!(stored.2.as_deref(), Some(attempt.as_str()));
                let events: i64 =
                    db.query_row("SELECT COUNT(*) FROM workflow_events", [], |r| r.get(0))?;
                assert_eq!(events, 0, "{name} wrote a workflow event");
            }
            let mut release = args.clone();
            release.insert("action".into(), serde_json::json!("release"));
            let error = dev_handoff(&fixture, &release)
                .err()
                .expect("foreign release must fail");
            assert!(!error.to_string().contains(marker));
            assert_eq!(std::fs::read(&issue_path)?, issues);
            let stored: (String, String, Option<String>) = db.query_row(
                "SELECT status, payload, attempt_id FROM workflow_runs WHERE id=?1",
                [&id],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )?;
            assert_eq!(stored.0, status);
            assert_eq!(stored.1, baseline);
            assert_eq!(stored.2.as_deref(), Some(attempt.as_str()));
            let events: i64 =
                db.query_row("SELECT COUNT(*) FROM workflow_events", [], |r| r.get(0))?;
            assert_eq!(events, 0);
        }
        Ok(())
    }

    #[test]
    fn all_unqualified_routes_refuse_even_with_writable_fixture() -> Result<(), Failure> {
        use std::os::unix::fs::DirBuilderExt;
        type Route = fn(
            &Fixture<'_>,
            &serde_json::Map<String, serde_json::Value>,
        ) -> Result<Payload, Failure>;
        let root = std::path::Path::new("/tmp")
            .join(format!("mcp-lab-wf-refusal-{}", uuid::Uuid::new_v4()));
        std::fs::DirBuilder::new().mode(0o700).create(&root)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&root);
        let fixture = Fixture::open_disposable(&root, true)?;
        let args = serde_json::json!({
            "workspace_id": "00000000-0000-4000-8000-000000000001",
            "run_id": "a".repeat(32), "attempt_id": "b".repeat(32),
            "session_token": "fixture-only-capability",
            "task_id": "ml-1", "target": "run", "action": "save",
            "patch": "fixture patch", "confirmed": true,
            "expected_base": "c".repeat(40), "expected_head": "d".repeat(40),
            "expected_branch": "main", "expected_candidate_sha256": "e".repeat(64),
            "repository": "example/repo", "base": "main",
            "base_commit": "c".repeat(40), "branch": "candidate",
            "commit_sha": "f".repeat(40), "tree_sha": "0".repeat(40),
            "pull_request_url": "https://example.invalid/pr/1",
        });
        let args = args.as_object().unwrap();
        let routes: [(&str, Route); 14] = [
            ("dev_claim", dev_claim),
            ("dev_complete", dev_complete),
            ("dev_context", dev_context),
            ("dev_handoff", dev_handoff),
            ("dev_heartbeat", dev_heartbeat),
            ("dev_publish_export", dev_publish_export),
            ("dev_publish_local", dev_publish_local),
            ("dev_publish_preview", dev_publish_preview),
            ("dev_rebase", dev_rebase),
            ("dev_record_publication", dev_record_publication),
            ("dev_resume", dev_resume),
            ("dev_review", dev_review),
            ("dev_submit_patch", dev_submit_patch),
            ("dev_workspace_context", dev_workspace_context),
        ];
        for (name, route) in routes {
            let Err(error) = route(&fixture, args) else {
                panic!("{name} reported success without a qualified lifecycle");
            };
            assert_eq!(
                error.to_string(),
                "workflow operation is not implemented on this fixture",
                "{name}"
            );
            assert_eq!(
                std::fs::read_dir(&root)?.count(),
                0,
                "{name} modified fixture"
            );
        }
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
}
