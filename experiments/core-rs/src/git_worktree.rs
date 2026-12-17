//! Bounded Git status for dev_git_status, mirroring mcp_lab.workspace_files.git_status.
use std::time::Duration;

use serde::Serialize;

use crate::{
    Failure, Payload,
    fixture::Fixture,
    native_process::{ProcessError, bounded_utf8},
    project_catalog::{RegisteredGit, fixture_git_command, git_oid, registered_git},
};
const MAX_STATUS: usize = 500;
const MAX_IDENTITY: usize = 65_536;
const STATUS_OUTPUT: usize = 65_536;
const DIFF_OUTPUT: usize = 16_384;
const GIT_TIMEOUT: Duration = Duration::from_secs(30);
const GIT_FAILED: ReadError =
    ReadError("Git inspection failed; check the registered repository and its HEAD");
const OUTPUT_LIMIT: &str = "Git inspection exceeded its output limit";
const UNKNOWN_WORKSPACE: &str = "unknown or unavailable registered workspace";
const STATUS_FALLBACKS: [(&'static str, &'static str); 3] = [
    ("--untracked-files=all", "all"),
    ("--untracked-files=normal", "collapsed-untracked"),
    ("--untracked-files=no", "tracked-only"),
];

#[derive(Clone, Copy, Debug)]
pub(super) struct ReadError(&'static str);

impl std::fmt::Display for ReadError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(self.0)
    }
}

impl std::error::Error for ReadError {}

#[derive(Serialize)]
struct StatusChange<'a> {
    path: &'a str,
    index_status: &'a str,
    worktree_status: &'a str,
    staged: bool,
    unstaged: bool,
    untracked: bool,
}

#[derive(Serialize)]
struct GitStatus<'a> {
    workspace_id: &'a str,
    head_sha: String,
    branch: Option<&'a str>,
    clean: bool,
    changed_files: Vec<StatusChange<'a>>,
    truncated: bool,
    status_detail: &'static str,
    unstaged_diff_stat: String,
    staged_diff_stat: String,
    unstaged_diff_stat_truncated: bool,
    staged_diff_stat_truncated: bool,
}

fn git(
    repository: &RegisteredGit,
    arguments: &[&str],
    max: usize,
    worktree: bool,
) -> Result<String, ReadError> {
    let mut command = fixture_git_command(
        &repository.path,
        &repository.gitdir,
        worktree.then_some(&repository.worktree),
    )
    .map_err(|_| GIT_FAILED)?;
    command.args(arguments);
    let pass = [repository.gitdir.fd(), repository.worktree.fd()];
    let result = bounded_utf8(
        &mut command,
        &pass[..if worktree { 2 } else { 1 }],
        GIT_TIMEOUT,
        max,
    )
    .map_err(|error| match error {
        ProcessError::OutputLimit => ReadError(OUTPUT_LIMIT),
        ProcessError::Timeout => {
            ReadError("Git inspection timed out; retry or check workspace access")
        }
        ProcessError::Utf8 => ReadError("Git output is not valid UTF-8 text"),
        _ => GIT_FAILED,
    })?;
    if result.returncode != 0 {
        return Err(GIT_FAILED);
    }
    Ok(result.stdout)
}

// Only output overflow justifies reduced detail. Do not mask Git errors.
fn status_listing(repository: &RegisteredGit) -> Result<(String, &'static str), ReadError> {
    for (mode_arg, detail) in STATUS_FALLBACKS {
        let arguments = ["status", "--porcelain=v1", "-z", mode_arg];
        match git(repository, &arguments, STATUS_OUTPUT, true) {
            Ok(raw) => return Ok((raw, detail)),
            Err(ReadError(OUTPUT_LIMIT)) => continue,
            Err(error) => return Err(error),
        }
    }
    Ok((String::new(), "omitted"))
}

fn diff_stat(repository: &RegisteredGit, cached: bool) -> Result<(String, bool), ReadError> {
    let mut base: Vec<&str> = vec!["diff"];
    if cached {
        base.push("--cached");
    }
    base.extend(["--no-ext-diff", "--no-textconv"]);
    let mut full = base.clone();
    full.extend(["--stat", "--"]);
    match git(repository, &full, DIFF_OUTPUT, true) {
        Ok(stat) => return Ok((stat, false)),
        Err(ReadError(OUTPUT_LIMIT)) => (),
        Err(error) => return Err(error),
    }
    let mut narrow = base;
    narrow.extend(["--stat-width=100", "--stat-count=64", "--"]);
    match git(repository, &narrow, DIFF_OUTPUT, true) {
        Ok(stat) => Ok((stat, true)),
        Err(ReadError(OUTPUT_LIMIT)) => {
            Ok(("[diff stat omitted: output limit exceeded]".into(), true))
        }
        Err(error) => Err(error),
    }
}

pub(super) fn git_status(fixture: &Fixture<'_>, workspace_id: &str) -> Result<Payload, Failure> {
    let repository = registered_git(fixture, workspace_id).map_err(|error| {
        if error.to_string() == UNKNOWN_WORKSPACE {
            ReadError(UNKNOWN_WORKSPACE)
        } else {
            GIT_FAILED
        }
    })?;
    if crate::extras::nested_repository(&repository.path) {
        return Err(GIT_FAILED.into());
    }
    // _workspace(workspace_id, include_branch=True): toplevel, HEAD, branch.
    repository.check_status_config(std::time::Duration::from_secs(60))?;
    // A bounded overflow must not mask status detail: skip the gitlink probe
    // rather than erroring, mirroring the Python oracle's git_status.
    let index = match git(&repository, &["ls-files", "--stage"], MAX_IDENTITY, false) {
        Ok(index) => index,
        Err(ReadError(OUTPUT_LIMIT)) => String::new(),
        Err(error) => return Err(error.into()),
    };
    if index.lines().any(|line| line.starts_with("160000 ")) {
        return Err(GIT_FAILED.into());
    }
    let identity = git(
        &repository,
        &[
            "rev-parse",
            "--show-toplevel",
            "HEAD",
            "--abbrev-ref",
            "HEAD",
        ],
        MAX_IDENTITY,
        false,
    )?;
    let identity = identity.strip_suffix('\n').unwrap_or(identity.as_str());
    let mut parts = identity.rsplitn(3, '\n');
    let (Some(branch_field), Some(head_field), Some(top_field)) =
        (parts.next(), parts.next(), parts.next())
    else {
        return Err(ReadError("Git did not return a valid workspace and HEAD identity").into());
    };
    let root_str = repository.path.to_str().ok_or(ReadError(
        "Git did not return a valid workspace and HEAD identity",
    ))?;
    if top_field != root_str {
        return Err(ReadError("registered workspace is not the Git repository root").into());
    }
    if !git_oid(head_field) {
        return Err(ReadError("Git did not return a valid HEAD object ID").into());
    }
    let branch = (branch_field != "HEAD").then_some(branch_field);
    let (raw, detail) = status_listing(&repository)?;
    let entries: Vec<&str> = raw.split('\0').collect();
    let mut changes: Vec<StatusChange<'_>> = Vec::new();
    let mut index = 0;
    let mut truncated = detail != "all";
    while index < entries.len() && !entries[index].is_empty() {
        let entry = entries[index];
        index += 1;
        if entry.len() < 4 {
            return Err(ReadError("Git returned an invalid porcelain status entry").into());
        }
        let xy = &entry[0..2];
        let path = &entry[3..];
        if path.bytes().any(|byte| byte < 32) {
            return Err(ReadError(
                "Git status contains a path with unsupported control characters",
            )
            .into());
        }
        let staged = xy[0..1] != *" " && xy[0..1] != *"?";
        let unstaged = xy[1..2] != *" " && xy[1..2] != *"?";
        let untracked = xy == "??";
        if xy.contains('R') || xy.contains('C') {
            index += 1;
        }
        changes.push(StatusChange {
            path,
            index_status: &entry[0..1],
            worktree_status: &entry[1..2],
            staged,
            unstaged,
            untracked,
        });
        if changes.len() >= MAX_STATUS {
            truncated = truncated || entries[index..].iter().any(|entry| !entry.is_empty());
            break;
        }
    }
    let mut unstaged_stat = String::new();
    let mut staged_stat = String::new();
    let mut unstaged_truncated = false;
    let mut staged_truncated = false;
    if truncated || changes.iter().any(|change| change.unstaged) {
        let (stat, cut) = diff_stat(&repository, false)?;
        unstaged_stat = stat;
        unstaged_truncated = cut;
    }
    if truncated || changes.iter().any(|change| change.staged) {
        let (stat, cut) = diff_stat(&repository, true)?;
        staged_stat = stat;
        staged_truncated = cut;
    }
    if git(&repository, &["rev-parse", "HEAD"], MAX_IDENTITY, false)?.trim() != head_field {
        return Err(ReadError("Git HEAD changed while status was being collected").into());
    }
    Payload::object(GitStatus {
        workspace_id: &repository.workspace_id,
        head_sha: head_field.to_string(),
        branch,
        clean: changes.is_empty() && !truncated,
        changed_files: changes,
        truncated,
        status_detail: detail,
        unstaged_diff_stat: unstaged_stat,
        staged_diff_stat: staged_stat,
        unstaged_diff_stat_truncated: unstaged_truncated,
        staged_diff_stat_truncated: staged_truncated,
    })
}

#[cfg(test)]
mod tests {
    use super::STATUS_FALLBACKS;

    #[test]
    fn status_fallbacks_are_static_and_preserve_detail_order() {
        assert_eq!(
            STATUS_FALLBACKS,
            [
                ("--untracked-files=all", "all"),
                ("--untracked-files=normal", "collapsed-untracked"),
                ("--untracked-files=no", "tracked-only"),
            ]
        );
    }
}
