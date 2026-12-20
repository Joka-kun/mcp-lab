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
// Seven bytes per index entry, including LF; allow all three conflict stages.
const MAX_INDEX_MODES: usize = 2 * 1024 * 1024;
const STATUS_OUTPUT: usize = 65_536;
const DIFF_OUTPUT: usize = 16_384;
const GIT_TIMEOUT: Duration = Duration::from_secs(30);
const GIT_FAILED: ReadError =
    ReadError("Git inspection failed; check the registered repository and its HEAD");
const OUTPUT_LIMIT: &str = "Git inspection exceeded its output limit";
const UNKNOWN_WORKSPACE: &str = "unknown or unavailable registered workspace";
const STATUS_FALLBACKS: [(&str, &str); 3] = [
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

// A truncated or invalid index cannot prove that the worktree has no gitlinks.
fn check_index_modes(index: Result<String, ReadError>) -> Result<(), ReadError> {
    let index = index?;
    if index
        .lines()
        .any(|mode| !matches!(mode, "100644" | "100755" | "120000"))
    {
        return Err(GIT_FAILED);
    }
    Ok(())
}

// Both worktree readers must reject gitlinks using the same bounded proof.
pub(super) fn check_repository_index(repository: &RegisteredGit) -> Result<(), ReadError> {
    check_index_modes(git(
        repository,
        &["ls-files", "--format=%(objectmode)"],
        MAX_INDEX_MODES,
        false,
    ))
}

// A full tree scan may encounter large ignored build caches. A tracked-only
// fallback validates the exact index paths without following symlinks or
// crossing mounts. Missing paths are legitimate tracked deletions.
fn validate_tracked_paths(root: &crate::fixture::Directory, paths: &str) -> Result<(), ReadError> {
    use rustix::fs::{FileType, Mode, OFlags, fstat, openat2};
    use rustix::io::Errno;
    use std::path::{Component, Path};

    let mut remaining = 65_536usize;
    for name in paths.split_terminator('\0') {
        remaining = remaining.checked_sub(1).ok_or(ReadError(OUTPUT_LIMIT))?;
        let path = Path::new(name);
        if name.is_empty()
            || path
                .components()
                .any(|part| !matches!(part, Component::Normal(n) if n != ".git"))
        {
            return Err(GIT_FAILED);
        }
        let fd = match openat2(
            root.fd(),
            path,
            OFlags::PATH | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::empty(),
            crate::fixture::CLOSED_TREE,
        ) {
            Ok(fd) => fd,
            Err(Errno::NOENT) => continue,
            Err(_) => return Err(GIT_FAILED),
        };
        let stat = fstat(fd).map_err(|_| GIT_FAILED)?;
        match FileType::from_raw_mode(stat.st_mode) {
            FileType::RegularFile if stat.st_nlink == 1 && stat.st_size <= 32 * 1024 * 1024 => (),
            FileType::Symlink => (),
            _ => return Err(GIT_FAILED),
        }
    }
    if !paths.is_empty() && !paths.ends_with('\0') {
        return Err(GIT_FAILED);
    }
    Ok(())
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

fn parse_status<'a>(
    raw: &'a str,
    detail: &str,
) -> Result<(Vec<StatusChange<'a>>, bool), ReadError> {
    let mut changes = Vec::new();
    let mut truncated = detail != "all";
    if raw.is_empty() {
        return Ok((changes, truncated));
    }
    // Porcelain -z terminates every record with NUL. Strip exactly the
    // final delimiter; an empty record inside the stream is not end-of-data.
    let records = raw
        .strip_suffix('\0')
        .ok_or(ReadError("Git returned an invalid porcelain status entry"))?;
    let mut entries = records.split('\0');
    while let Some(entry) = entries.next() {
        let bytes = entry.as_bytes();
        if bytes.len() < 4 || !bytes[..2].is_ascii() || bytes[2] != b' ' {
            return Err(ReadError("Git returned an invalid porcelain status entry"));
        }
        let xy = &entry[..2];
        let path = &entry[3..];
        if path.bytes().any(|byte| byte < 32) {
            return Err(ReadError(
                "Git status contains a path with unsupported control characters",
            ));
        }
        if (xy.contains('R') || xy.contains('C')) && entries.next().is_none_or(str::is_empty) {
            return Err(ReadError("Git returned an invalid porcelain status entry"));
        }
        changes.push(StatusChange {
            path,
            index_status: &entry[..1],
            worktree_status: &entry[1..2],
            staged: bytes[0] != b' ' && bytes[0] != b'?',
            unstaged: bytes[1] != b' ' && bytes[1] != b'?',
            untracked: xy == "??",
        });
        if changes.len() >= MAX_STATUS {
            truncated = truncated || entries.next().is_some();
            break;
        }
    }
    Ok((changes, truncated))
}

pub(super) fn git_status_from(repository: RegisteredGit) -> Result<Payload, Failure> {
    let tracked_only = crate::extras::nested_repository(&repository.worktree);
    // _workspace(workspace_id, include_branch=True): toplevel, HEAD, branch.
    repository.check_status_config(std::time::Duration::from_secs(60))?;
    // Do not materialize paths or object IDs just to check the index mode.
    // In contrast to ordinary status detail, incomplete safety evidence must fail closed.
    check_repository_index(&repository)?;
    if tracked_only {
        let paths = git(
            &repository,
            &["ls-files", "--cached", "-z", "--", ".", ":(exclude).beads"],
            MAX_INDEX_MODES,
            false,
        )?;
        validate_tracked_paths(&repository.worktree, &paths)?;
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
    let (raw, detail) = if tracked_only {
        (
            git(
                &repository,
                &[
                    "status",
                    "--porcelain=v1",
                    "-z",
                    "--untracked-files=no",
                    "--",
                    ".",
                    ":(exclude).beads",
                ],
                STATUS_OUTPUT,
                true,
            )?,
            "tracked-only",
        )
    } else {
        status_listing(&repository)?
    };
    let (changes, truncated) = parse_status(&raw, detail)?;
    let mut unstaged_stat = String::new();
    let mut staged_stat = String::new();
    let mut unstaged_truncated = tracked_only;
    let mut staged_truncated = tracked_only;
    if !tracked_only && (truncated || changes.iter().any(|change| change.unstaged)) {
        let (stat, cut) = diff_stat(&repository, false)?;
        unstaged_stat = stat;
        unstaged_truncated = cut;
    }
    if !tracked_only && (truncated || changes.iter().any(|change| change.staged)) {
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

pub(super) fn git_status(fixture: &Fixture<'_>, workspace_id: &str) -> Result<Payload, Failure> {
    let repository = registered_git(fixture, workspace_id).map_err(|error| {
        if error.to_string() == UNKNOWN_WORKSPACE {
            ReadError(UNKNOWN_WORKSPACE)
        } else {
            GIT_FAILED
        }
    })?;
    git_status_from(repository)
}

#[cfg(test)]
mod tests {
    use super::{
        GIT_FAILED, MAX_STATUS, OUTPUT_LIMIT, ReadError, STATUS_FALLBACKS, check_index_modes,
        parse_status,
    };

    #[test]
    fn tracked_fallback_rejects_unsafe_paths() {
        use super::validate_tracked_paths;
        use crate::fixture::Directory;
        use rustix::fs::{Mode, OFlags, open};
        use std::os::unix::fs::symlink;

        let temp = tempfile::tempdir().unwrap();
        std::fs::write(temp.path().join("file"), b"tracked").unwrap();
        symlink("file", temp.path().join("link")).unwrap();
        symlink("/tmp", temp.path().join("parent")).unwrap();
        let root = Directory::from_fd(
            open(
                temp.path(),
                OFlags::RDONLY | OFlags::DIRECTORY,
                Mode::empty(),
            )
            .unwrap(),
        );
        assert!(validate_tracked_paths(&root, "file\0link\0deleted\0").is_ok());
        assert!(validate_tracked_paths(&root, "parent/file\0").is_err());
        assert!(validate_tracked_paths(&root, "../file\0").is_err());
        std::fs::hard_link(temp.path().join("file"), temp.path().join("hard")).unwrap();
        assert!(validate_tracked_paths(&root, "file\0").is_err());
    }

    #[test]
    fn streaming_status_preserves_rename_unicode_and_truncation() {
        let (changes, truncated) =
            parse_status("R  новое\0old\0?? 🙂\0 M tracked\0", "all").unwrap();
        assert!(!truncated);
        assert_eq!(changes.len(), 3);
        assert_eq!(changes[0].path, "новое");
        assert!(changes[0].staged);
        assert_eq!(changes[1].path, "🙂");
        assert!(changes[1].untracked);
        assert!(changes[2].unstaged);
        let exact = "?? file\0".repeat(MAX_STATUS);
        let (changes, truncated) = parse_status(&exact, "all").unwrap();
        assert_eq!(changes.len(), MAX_STATUS);
        assert!(!truncated);
        let extra = exact + "?? another\0";
        let (changes, truncated) = parse_status(&extra, "all").unwrap();
        assert_eq!(changes.len(), MAX_STATUS);
        assert!(truncated);
        assert!(parse_status("", "omitted").unwrap().1);
    }

    #[test]
    fn malformed_status_returns_error_instead_of_panicking() {
        for raw in [
            "Я? file\0",
            "?🙂 file\0",
            "??xfile\0",
            "R  renamed\0",
            "?? bad\npath\0",
            "?? unterminated",
            "\0",
            "?? visible\0\0",
            "\0?? hidden\0",
            "?? visible\0\0?? hidden\0",
            "R  renamed\0old",
        ] {
            assert!(parse_status(raw, "all").is_err(), "{raw:?}");
        }
    }

    #[test]
    fn index_modes_require_complete_safe_evidence() {
        assert!(check_index_modes(Ok(String::new())).is_ok());
        assert!(check_index_modes(Ok("100644\n100755\n120000\n".into())).is_ok());
        let mut modes = "100644\n".repeat(65_536);
        modes.push_str("160000\n");
        assert_eq!(check_index_modes(Ok(modes)).unwrap_err().0, GIT_FAILED.0);
        assert_eq!(
            check_index_modes(Ok("bad\n".into())).unwrap_err().0,
            GIT_FAILED.0
        );
        assert_eq!(
            check_index_modes(Err(ReadError(OUTPUT_LIMIT)))
                .unwrap_err()
                .0,
            OUTPUT_LIMIT
        );
    }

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
