//! Real Git status over one explicitly opted-in, closed synthetic worktree.
use std::{
    os::fd::{AsFd, BorrowedFd},
    path::Path,
    time::{Duration, Instant},
};

use rustix::{
    fs::{Dir, FileType, Mode, OFlags, fstat, openat, openat2},
    io::Errno,
    process::getuid,
};
use serde::Serialize;

use crate::{
    Failure, Payload,
    fixture::{CLOSED_TREE, Fixture},
    native_process::{Output, ProcessError, bounded, bounded_utf8},
    project_catalog::{RegisteredGit, fixture_git_command, git_oid, registered_path},
    project_remotes,
};

const STATUS_OUTPUT: usize = 65_536;
const DIFF_OUTPUT: usize = 16_384;
const INSPECT_OUTPUT: usize = 512 * 1024;
const MAX_CHANGES: usize = 500;
const MAX_ENTRIES: usize = 4096;
const MAX_DEPTH: usize = 24;
const MAX_BYTES: u64 = 32 * 1024 * 1024;
const FAILED: StatusError =
    StatusError("Git inspection failed; check the registered repository and its HEAD");
const SCOPE: StatusError = StatusError("expected a bounded, self-contained synthetic Git worktree");
const UNKNOWN: &str = "unknown or unavailable registered workspace";

#[derive(Clone, Copy, Debug)]
pub(super) struct StatusError(&'static str);

impl std::fmt::Display for StatusError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(self.0)
    }
}

impl std::error::Error for StatusError {}

impl From<ProcessError> for StatusError {
    fn from(error: ProcessError) -> Self {
        match error {
            ProcessError::OutputLimit => Self("Git inspection exceeded its output limit"),
            ProcessError::Timeout => {
                Self("Git inspection timed out; retry or check workspace access")
            }
            ProcessError::Utf8 => Self("Git output is not valid UTF-8 text"),
            _ => FAILED,
        }
    }
}

fn remaining(deadline: Instant) -> Result<Duration, ProcessError> {
    let remaining = deadline.saturating_duration_since(Instant::now());
    if remaining.is_zero() {
        Err(ProcessError::Timeout)
    } else {
        Ok(remaining)
    }
}

struct Bounds {
    entries: usize,
    bytes: u64,
    owner: u32,
    deadline: Instant,
}

impl Bounds {
    // O_PATH checks only inode metadata. No file body's contents are copied,
    // no path-component links are followed, and even a same-device submount
    // is refused by the kernel. Any failure precedes the worktree bind.
    fn walk(
        &mut self,
        directory: BorrowedFd<'_>,
        depth: usize,
        git: bool,
    ) -> Result<(), StatusError> {
        if depth > MAX_DEPTH {
            return Err(SCOPE);
        }
        let entries = openat(
            directory,
            ".",
            OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::empty(),
        )
        .and_then(Dir::new)
        .map_err(|_| SCOPE)?;
        for entry in entries {
            remaining(self.deadline)?;
            let entry = entry.map_err(|_| SCOPE)?;
            let name = entry.file_name();
            let bytes = name.to_bytes();
            if matches!(bytes, b"." | b"..") || (!git && depth == 0 && bytes == b".git") {
                continue; // the selected .git is checked separately
            }
            self.entries += 1;
            if self.entries > MAX_ENTRIES
                || bytes == b".git"
                || (git
                    && depth == 0
                    && (matches!(bytes, b"modules" | b"worktrees")
                        || bytes.starts_with(b"sharedindex.")))
            {
                return Err(SCOPE);
            }
            let fd = openat2(
                directory,
                name,
                OFlags::PATH | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                Mode::empty(),
                CLOSED_TREE,
            )
            .map_err(|_| SCOPE)?;
            let info = fstat(&fd).map_err(|_| SCOPE)?;
            if info.st_uid != self.owner || info.st_mode & 0o022 != 0 {
                return Err(SCOPE);
            }
            match FileType::from_raw_mode(info.st_mode) {
                FileType::Directory => self.walk(fd.as_fd(), depth + 1, git)?,
                FileType::RegularFile if info.st_nlink == 1 => {
                    self.bytes = self
                        .bytes
                        .saturating_add(info.st_size.try_into().map_err(|_| SCOPE)?);
                    if self.bytes > MAX_BYTES {
                        return Err(SCOPE);
                    }
                }
                _ => return Err(SCOPE),
            }
        }
        Ok(())
    }
}

#[derive(Clone, Copy)]
pub(super) enum View {
    Inspect,
    Status,
}

struct Worktree {
    repository: RegisteredGit,
    deadline: Instant,
    repository_bytes: u64,
    head: String,
    branch: Option<String>,
    object_format: String,
}

impl Worktree {
    fn open(fixture: &Fixture<'_>, workspace_id: &str, view: View) -> Result<Self, StatusError> {
        let deadline = Instant::now()
            + Duration::from_secs(match view {
                View::Inspect => 60,
                View::Status => 30,
            });
        let (workspace_id, path) =
            registered_path(fixture, workspace_id).map_err(|_| StatusError(UNKNOWN))?;
        let relative = path
            .strip_prefix(fixture.path())
            .ok()
            .filter(|path| !path.as_os_str().is_empty())
            .ok_or(SCOPE)?;
        let worktree = fixture.root().closed_subdir(relative).map_err(|_| SCOPE)?;
        let gitdir = worktree
            .closed_subdir(Path::new(".git"))
            .map_err(|_| SCOPE)?;
        let owner = getuid().as_raw();
        for directory in [&worktree, &gitdir] {
            let info = fstat(directory.fd()).map_err(|_| SCOPE)?;
            if info.st_uid != owner || info.st_mode & 0o022 != 0 {
                return Err(SCOPE);
            }
        }
        let mut bounds = Bounds {
            entries: 0,
            bytes: 0,
            owner,
            deadline,
        };
        bounds.walk(gitdir.fd(), 0, true)?;
        let repository_bytes = bounds.bytes;
        match gitdir.closed_subdir(Path::new("objects/info")) {
            Ok(info) => {
                if info.lexists("alternates").map_err(|_| SCOPE)?
                    || info.lexists("http-alternates").map_err(|_| SCOPE)?
                {
                    return Err(SCOPE);
                }
            }
            Err(error) if error.downcast_ref::<Errno>() == Some(&Errno::NOENT) => (),
            Err(_) => return Err(SCOPE),
        }
        let repository = RegisteredGit {
            workspace_id,
            path,
            worktree,
            gitdir,
        };
        repository
            .check_status_config(remaining(deadline)?)
            .map_err(|_| SCOPE)?;

        let configure = |args: &[&str], max| {
            run(
                &repository,
                deadline,
                args,
                false,
                matches!(view, View::Status),
                max,
                None,
            )
            .and_then(stdout)
            .map_err(StatusError::from)
        };
        let facts = configure(
            &[
                "rev-parse",
                "--show-toplevel",
                "--show-object-format",
                "HEAD",
                "--abbrev-ref",
                "HEAD",
            ],
            STATUS_OUTPUT,
        )?;
        let path = repository.path.to_str().ok_or(FAILED)?;
        let fields = facts
            .strip_prefix(path)
            .and_then(|s| s.strip_prefix('\n'))
            .and_then(|s| s.strip_suffix('\n'))
            .ok_or(FAILED)?;
        let mut fields = fields.split('\n');
        let (Some(format), Some(head), Some(branch), None) =
            (fields.next(), fields.next(), fields.next(), fields.next())
        else {
            return Err(FAILED);
        };
        if !matches!((format, head.len()), ("sha1", 40) | ("sha256", 64)) || !git_oid(head) {
            return Err(FAILED);
        }
        let index = configure(&["ls-files", "--stage", "-z"], INSPECT_OUTPUT)?;
        if index.split('\0').any(|entry| entry.starts_with("160000 ")) {
            return Err(SCOPE); // status must never invoke submodule inspection
        }
        bounds.walk(repository.worktree.fd(), 0, false)?;
        Ok(Self {
            repository,
            deadline,
            repository_bytes,
            head: head.into(),
            branch: (branch != "HEAD").then(|| branch.into()),
            object_format: format.into(),
        })
    }

    fn text(
        &self,
        args: &[&str],
        worktree: bool,
        strict: bool,
        max: usize,
    ) -> Result<String, ProcessError> {
        run(
            &self.repository,
            self.deadline,
            args,
            worktree,
            strict,
            max,
            None,
        )
        .and_then(stdout)
    }

    fn inspect(&self) -> Result<Payload, Failure> {
        let text = |args: &[&str], worktree| {
            self.text(args, worktree, false, INSPECT_OUTPUT)
                .map_err(StatusError::from)
        };
        let dirty = !text(
            &["status", "--porcelain=v1", "-z", "--untracked-files=normal"],
            true,
        )?
        .is_empty();
        let commits = text(&["rev-list", "--count", &self.head], false)?;
        let roots = text(&["rev-list", "--max-parents=0", &self.head], false)?;
        let remotes = project_remotes::project(|words, timeout| {
            run(
                &self.repository,
                self.deadline,
                words,
                false,
                false,
                INSPECT_OUTPUT,
                Some(timeout),
            )
            .map_err(|error| StatusError::from(error).into())
        })?;
        Payload::object(serde_json::json!({
            "workspace_id": self.repository.workspace_id,
            "path": self.repository.path,
            "head_sha": self.head,
            "branch": self.branch,
            "dirty": dirty,
            "commit_count": commits.trim().parse::<u64>().ok(),
            "root_commits": roots.split_whitespace().collect::<Vec<_>>(),
            "object_format": self.object_format,
            "repository_bytes": self.repository_bytes,
            "remotes": remotes,
        }))
    }

    fn developer_status(&self) -> Result<Payload, Failure> {
        let listing = |args: &[&str]| self.text(args, true, true, STATUS_OUTPUT);
        let (raw, detail) = status_listing(listing)?;
        let (changes, mut truncated) = changes(&raw)?;
        truncated |= detail != "all";
        let (unstaged, unstaged_truncated) = self.diff_stat(
            false,
            truncated || changes.iter().any(|change| change.unstaged),
        )?;
        let (staged, staged_truncated) = self.diff_stat(
            true,
            truncated || changes.iter().any(|change| change.staged),
        )?;
        if self
            .text(&["rev-parse", "HEAD"], false, true, STATUS_OUTPUT)
            .map_err(StatusError::from)?
            .trim()
            != self.head
        {
            return Err(StatusError("Git HEAD changed while status was being collected").into());
        }
        Payload::object(serde_json::json!({
            "workspace_id": self.repository.workspace_id,
            "head_sha": self.head,
            "branch": self.branch,
            "clean": changes.is_empty() && !truncated,
            "changed_files": changes,
            "truncated": truncated,
            "status_detail": detail,
            "unstaged_diff_stat": unstaged,
            "staged_diff_stat": staged,
            "unstaged_diff_stat_truncated": unstaged_truncated,
            "staged_diff_stat_truncated": staged_truncated,
        }))
    }

    fn diff_stat(&self, staged: bool, needed: bool) -> Result<(String, bool), StatusError> {
        if !needed {
            return Ok((String::new(), false));
        }
        let mut args = vec!["diff"];
        if staged {
            args.push("--cached");
        }
        args.extend(["--no-ext-diff", "--no-textconv"]);
        let base = args.len();
        args.extend(["--stat", "--"]);
        match self.text(&args, true, true, DIFF_OUTPUT) {
            Ok(text) => return Ok((text, false)),
            Err(ProcessError::OutputLimit) => (),
            Err(error) => return Err(error.into()),
        }
        args.truncate(base);
        args.extend(["--stat-width=100", "--stat-count=64", "--"]);
        match self.text(&args, true, true, DIFF_OUTPUT) {
            Ok(text) => Ok((text, true)),
            Err(ProcessError::OutputLimit) => {
                Ok(("[diff stat omitted: output limit exceeded]".into(), true))
            }
            Err(error) => Err(error.into()),
        }
    }
}

fn run(
    repository: &RegisteredGit,
    deadline: Instant,
    args: &[&str],
    worktree: bool,
    strict: bool,
    max: usize,
    cap: Option<Duration>,
) -> Result<Output, ProcessError> {
    let left = remaining(deadline)?;
    let mut command = fixture_git_command(
        &repository.path,
        &repository.gitdir,
        worktree.then_some(&repository.worktree),
    )
    .map_err(|_| ProcessError::Start)?;
    command.args(args);
    let pass = [repository.gitdir.fd(), repository.worktree.fd()];
    let capture = if strict { bounded_utf8 } else { bounded };
    capture(
        &mut command,
        &pass[..if worktree { 2 } else { 1 }],
        cap.map_or(left, |cap| cap.min(left)),
        max,
    )
}

fn stdout(result: Output) -> Result<String, ProcessError> {
    if result.returncode == 0 {
        Ok(result.stdout)
    } else {
        Err(ProcessError::Io)
    }
}

fn status_listing(
    mut read: impl FnMut(&[&str]) -> Result<String, ProcessError>,
) -> Result<(String, &'static str), StatusError> {
    for (mode, detail) in [
        ("--untracked-files=all", "all"),
        ("--untracked-files=normal", "collapsed-untracked"),
        ("--untracked-files=no", "tracked-only"),
    ] {
        match read(&["status", "--porcelain=v1", "-z", mode]) {
            Ok(raw) => return Ok((raw, detail)),
            Err(ProcessError::OutputLimit) => (),
            Err(error) => return Err(error.into()),
        }
    }
    Ok((String::new(), "omitted"))
}

#[derive(Serialize)]
struct Change<'a> {
    path: &'a str,
    index_status: char,
    worktree_status: char,
    staged: bool,
    unstaged: bool,
    untracked: bool,
}

fn changes(raw: &str) -> Result<(Vec<Change<'_>>, bool), StatusError> {
    let invalid = StatusError("Git returned an invalid porcelain status entry");
    let mut rows = raw.split('\0').take_while(|row| !row.is_empty()).peekable();
    let mut changes = Vec::new();
    while let Some(row) = rows.next() {
        let [index, worktree, b' ', ..] = row.as_bytes() else {
            return Err(invalid);
        };
        let path = row
            .get(3..)
            .filter(|path| !path.is_empty())
            .ok_or(invalid)?;
        if path.bytes().any(|byte| byte < 32) {
            return Err(StatusError(
                "Git status contains a path with unsupported control characters",
            ));
        }
        if [index, worktree].iter().any(|c| matches!(c, b'R' | b'C')) {
            rows.next().ok_or(invalid)?; // renamed/copied original path follows
        }
        changes.push(Change {
            path,
            index_status: (*index).into(),
            worktree_status: (*worktree).into(),
            staged: !matches!(index, b' ' | b'?'),
            unstaged: !matches!(worktree, b' ' | b'?'),
            untracked: (*index, *worktree) == (b'?', b'?'),
        });
        if changes.len() == MAX_CHANGES {
            break;
        }
    }
    Ok((changes, rows.peek().is_some()))
}

pub(super) fn query(fixture: &Fixture<'_>, id: &str, view: View) -> Result<Payload, Failure> {
    let worktree = Worktree::open(fixture, id, view)?;
    match view {
        View::Inspect => worktree.inspect(),
        View::Status => worktree.developer_status(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_capture_overflow_degrades_status_detail() {
        let mut calls = 0;
        let failed = status_listing(|args| {
            calls += 1;
            if calls == 1 {
                assert_eq!(args.last(), Some(&"--untracked-files=all"));
                return Err(ProcessError::OutputLimit);
            }
            assert_eq!(args.last(), Some(&"--untracked-files=normal"));
            Err(ProcessError::Timeout)
        });
        assert_eq!(calls, 2);
        assert_eq!(
            failed.unwrap_err().0,
            "Git inspection timed out; retry or check workspace access"
        );
        assert_eq!(remaining(Instant::now()), Err(ProcessError::Timeout));
    }

    #[test]
    fn exactly_500_rows_are_not_truncated_and_original_rename_path_is_skipped() {
        let raw = format!("R  new\0old\0{}", "?? untracked\0".repeat(499));
        let (changes, truncated) = super::changes(&raw).unwrap();
        assert_eq!(changes.len(), MAX_CHANGES);
        assert_eq!(changes[0].path, "new");
        assert!(changes[0].staged && changes[1].untracked);
        assert!(!truncated);
        let longer = raw + "?? extra\0";
        assert!(super::changes(&longer).unwrap().1);
    }
}
