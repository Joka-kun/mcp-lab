//! Fixed Git inventory over ordinary Git roots in the explicit synthetic fixture.
use std::{
    collections::HashMap,
    os::fd::AsRawFd,
    path::{Path, PathBuf},
    process::Command,
    time::{Duration, Instant},
};

use rusqlite::params;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use uuid::Uuid;

use crate::{
    ArgumentError, Failure, Payload,
    fixture::{Directory, Fixture, check_workspace_id, checked_path},
    inventory::{
        ProjectInfo, project_for_workspace, projects, workspace_by_id_or_name,
        workspace_for_attachment,
    },
    native_process::{bounded, bounded_bytes},
    project_name::{fold, fold_into, name, query},
};

const MAX_ENTRIES: usize = 1024;
const GIT_TIMEOUT: Duration = Duration::from_secs(120);
const GIT_OUTPUT: usize = 65_536;
const DISCOVERY_TIMEOUT: Duration = Duration::from_secs(30);
const PROJECT_READ_TIMEOUT: Duration = Duration::from_secs(60);
const PROJECT_READ_OUTPUT: usize = 512 * 1024;

#[derive(Deserialize)]
pub(super) struct Discover {
    #[serde(default)]
    query: String,
}

#[derive(Deserialize)]
pub(super) struct Attach {
    name: String,
    path: String,
}

#[derive(Serialize)]
struct Candidate {
    name: String,
    path: String,
    project_id: Option<String>,
    workspace_id: Option<String>,
}

fn catalog(fixture: &Fixture<'_>) -> Result<(PathBuf, Directory), Failure> {
    // Match the native fixture platform, not the deployment's configured Git.
    if !cfg!(target_arch = "x86_64")
        || fixture.path() == Path::new("/tmp")
        || !fixture.path().starts_with("/tmp")
    {
        return Err("expected a disposable Linux amd64 project catalog".into());
    }
    Ok((
        fixture.path().join("catalog"),
        fixture.root().subdir("catalog")?,
    ))
}

fn library(name: &str) -> Option<PathBuf> {
    [
        "/usr/lib/x86_64-linux-gnu",
        "/lib/x86_64-linux-gnu",
        "/lib64",
        "/usr/lib64",
        "/usr/lib",
    ]
    .into_iter()
    .map(|root| Path::new(root).join(name))
    .find(|path| path.is_file())
}

// The loader and optional Git libraries are fixed for the whole process.
// Cache them once so per-candidate Git probes skip repeated stat calls.
fn git_libraries() -> Result<(PathBuf, Vec<PathBuf>), Failure> {
    static CACHE: std::sync::OnceLock<Result<(PathBuf, Vec<PathBuf>), &'static str>> =
        std::sync::OnceLock::new();
    let cached = CACHE.get_or_init(|| {
        let loader = library("ld-linux-x86-64.so.2").ok_or("missing fixture Git loader")?;
        let libs = ["libc.so.6", "libpcre2-8.so.0", "libz-ng.so.2", "libz.so.1"]
            .into_iter()
            .filter_map(library)
            .collect();
        Ok((loader, libs))
    });
    let (loader, libs) = cached.as_ref().map_err(|error| Failure::from(*error))?;
    Ok((loader.clone(), libs.clone()))
}

fn git_command(path: &Path, gitdir: &Directory) -> Result<Command, Failure> {
    fixture_git_command(path, gitdir, None)
}

pub(super) fn fixture_git_command(
    path: &Path,
    gitdir: &Directory,
    worktree: Option<&Directory>,
) -> Result<Command, Failure> {
    let (loader, libs) = git_libraries()?;
    let fd = gitdir.fd();
    let mut command = Command::new("/usr/bin/bwrap");
    command.env_clear().current_dir("/").args([
        "--unshare-all",
        "--unshare-net",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--clearenv",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--size",
        "16777216",
        "--tmpfs",
        "/tmp",
    ]);
    if let Some(worktree) = worktree {
        // Only the literal visibility check and the explicitly opted-in
        // status adapter may mount a worktree. Other readers get .git alone.
        command
            .arg("--ro-bind-fd")
            .arg(worktree.fd().as_raw_fd().to_string())
            .arg(path);
    }
    command
        .arg("--ro-bind-fd")
        .arg(fd.as_raw_fd().to_string())
        .arg(path.join(".git"))
        .args(["--ro-bind", "/usr/bin/git", "/usr/bin/git"])
        .arg("--ro-bind")
        .arg(loader)
        .arg("/lib64/ld-linux-x86-64.so.2")
        .arg("--chdir")
        .arg(path);
    for source in &libs {
        let name = source
            .file_name()
            .and_then(|name| name.to_str())
            .ok_or("invalid fixture Git library name")?;
        command
            .arg("--ro-bind")
            .arg(source)
            .arg(format!("/libs/{name}"));
    }
    for (key, value) in [
        ("PATH", "/usr/bin"),
        ("HOME", "/tmp"),
        ("TMPDIR", "/tmp"),
        ("LC_ALL", "C.UTF-8"),
        ("LD_LIBRARY_PATH", "/libs"),
        ("GIT_CONFIG_NOSYSTEM", "1"),
        ("GIT_CONFIG_GLOBAL", "/dev/null"),
        ("GIT_TERMINAL_PROMPT", "0"),
        ("GIT_ALLOW_PROTOCOL", "file"),
    ] {
        command.args(["--setenv", key, value]);
    }
    let canonical = path.to_str().ok_or("fixture Git root is not UTF-8")?;
    command
        .args([
            "--",
            "/usr/bin/git",
            "--no-pager",
            "--no-optional-locks",
            "--no-lazy-fetch",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.attributesFile=/dev/null",
            "-c",
        ])
        .arg(format!("safe.directory={canonical}"));
    Ok(command)
}

fn git_root(
    path: &Path,
    gitdir: &Directory,
    head: bool,
    timeout: Duration,
) -> Result<Option<String>, Failure> {
    verify_git_root(path, gitdir, head, timeout, false)
}

fn verify_git_root(
    path: &Path,
    gitdir: &Directory,
    head: bool,
    timeout: Duration,
    worktree_visibility: bool,
) -> Result<Option<String>, Failure> {
    let deadline = Instant::now() + timeout;
    let scope = if worktree_visibility {
        ConfigScope::LiteralPath
    } else {
        ConfigScope::GitOnly
    };
    check_git_config(path, gitdir, timeout, scope)?;
    let fd = gitdir.fd();
    let canonical = path.to_str().ok_or("fixture Git root is not UTF-8")?;
    let remaining = deadline.saturating_duration_since(Instant::now());
    if remaining.is_zero() {
        return Err("fixture Git verification budget expired".into());
    }
    let mut command = git_command(path, gitdir)?;
    command.args(["rev-parse", "--show-toplevel"]);
    if head {
        // Git emits the top level and optional HEAD in this fixed probe. In
        // particular --revs-only returns no HEAD for a real unborn branch.
        command.args(["--revs-only", "HEAD"]);
    }

    let result = bounded(&mut command, &[fd], remaining, GIT_OUTPUT)
        .map_err(|_| "bounded fixture Git failed")?;
    if result.returncode != 0 {
        return Err("fixture Git root could not be verified".into());
    }
    let tail = result
        .stdout
        .strip_prefix(canonical)
        .and_then(|s| s.strip_prefix('\n'))
        .ok_or("Git did not identify the selected canonical fixture root")?;
    if tail.is_empty() {
        return Ok(None);
    }
    let oid = tail.strip_suffix('\n').unwrap_or(tail);
    if head && git_oid(oid) {
        return Ok(Some(oid.into()));
    }
    Err("unexpected fixture Git output".into())
}

#[derive(Clone, Copy)]
enum ConfigScope {
    GitOnly,
    LiteralPath,
    #[allow(dead_code)]
    WorktreeStatus,
}

fn check_git_config(
    path: &Path,
    gitdir: &Directory,
    timeout: Duration,
    scope: ConfigScope,
) -> Result<(), Failure> {
    if gitdir.lexists("commondir")? || gitdir.lexists("config.worktree")? {
        return Err("only a self-contained synthetic Git directory is supported".into());
    }
    // Do not accept a symlink, hardlink or non-file as local Git config.
    gitdir.open_file("config", PROJECT_READ_OUTPUT as u64)?;
    let fd = gitdir.fd();
    // Reject config that depends on files outside the extracted .git mount.
    // Ask Git's own config parser, with includes explicitly disabled.
    let mut config = git_command(path, gitdir)?;
    config.args([
        "config",
        "--no-includes",
        "--file",
        ".git/config",
        "--null",
        "--name-only",
        "--list",
    ]);
    let result = bounded(&mut config, &[fd], timeout, GIT_OUTPUT)
        .map_err(|_| "bounded fixture Git configuration check failed")?;
    if result.returncode != 0
        || result.stdout.split('\0').any(|key| {
            key == "include.path"
                || key.starts_with("includeif.")
                || (!matches!(scope, ConfigScope::GitOnly)
                    && matches!(key, "core.excludesfile" | "core.splitindex"))
                || (matches!(scope, ConfigScope::WorktreeStatus)
                    && (matches!(
                        key,
                        "core.worktree"
                            | "core.attributesfile"
                            | "core.alternaterefscommand"
                            | "extensions.worktreeconfig"
                            | "extensions.partialclone"
                            | "diff.external"
                    ) || key.starts_with("filter.")
                        || (key.starts_with("diff.") && key.ends_with(".command"))
                        || (key.starts_with("remote.") && key.ends_with(".promisor"))))
        })
    {
        return Err("expected a self-contained fixture Git configuration".into());
    }

    Ok(())
}

pub(super) fn git_oid(oid: &str) -> bool {
    matches!(oid.len(), 40 | 64)
        && oid
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

// Git's legacy line projections are split using Python str.splitlines().
pub(super) fn python_git_lines(raw: &str) -> impl Iterator<Item = &str> {
    raw.split(crate::python_text::is_line_break)
        .filter(|line| !crate::python_text::is_blank(line))
}

fn python_git_strip(raw: &str) -> &str {
    raw.trim_matches(crate::python_text::is_whitespace)
}

fn exact_git_fields<const N: usize>(line: &str, separator: char) -> Option<[&str; N]> {
    let mut fields = line.split(separator);
    let mut row = [""; N];
    for field in &mut row {
        *field = fields.next()?;
    }
    fields.next().is_none().then_some(row)
}

fn fixture_worktree(fixture: &Fixture<'_>, path: &Path) -> Result<Directory, Failure> {
    fixture
        .workspace_directory(path)
        .map_err(|_| "unknown or unavailable registered workspace")?
        .ok_or_else(|| "unknown or unavailable registered workspace".into())
}

fn fixture_git_directory(fixture: &Fixture<'_>, path: &Path) -> Result<Directory, Failure> {
    ordinary_git_directory(&fixture_worktree(fixture, path)?)
}

fn ordinary_git_directory(workspace: &Directory) -> Result<Directory, Failure> {
    workspace
        .optional_subdir(".git")
        .map_err(|_| "expected a self-contained synthetic Git directory")?
        .ok_or_else(|| "expected a self-contained synthetic Git directory".into())
}

pub(super) fn fixture_git_head(fixture: &Fixture<'_>, path: &Path) -> Result<String, Failure> {
    let gitdir = fixture_git_directory(fixture, path)?;
    git_root(path, &gitdir, true, Duration::from_secs(3))?
        .ok_or_else(|| "Git did not return a valid HEAD object ID".into())
}

#[derive(Serialize)]
struct Branch<'a> {
    #[serde(rename = "ref")]
    reference: &'a str,
    name: &'a str,
    commit: &'a str,
    upstream: Option<&'a str>,
    tracking: Option<&'a str>,
}

#[derive(Serialize)]
struct Branches<'a> {
    local: Vec<Branch<'a>>,
    remote: Vec<Branch<'a>>,
}

const REF_FORMAT: &str = "%(refname)%09%(objectname)%09%(upstream:short)%09%(upstream:track)";

#[derive(Clone, Copy)]
enum RefKind {
    Local,
    Remote,
}

impl RefKind {
    fn prefix(self) -> &'static str {
        match self {
            Self::Local => "refs/heads/",
            Self::Remote => "refs/remotes/",
        }
    }

    // One subprocess, but only the two namespaces in the MCP contract.
    // Split the raw capture before decoding to keep both 512 KiB budgets.
    fn read_all(path: &Path, gitdir: &Directory) -> Result<[String; 2], Failure> {
        let mut command = git_command(path, gitdir)?;
        command.args([
            "for-each-ref",
            "--sort=refname",
            "--format",
            REF_FORMAT,
            "refs/heads/",
            "refs/remotes/",
        ]);
        let result = bounded_bytes(
            &mut command,
            &[gitdir.fd()],
            PROJECT_READ_TIMEOUT,
            2 * PROJECT_READ_OUTPUT,
        )
        .map_err(|_| "bounded fixture Git ref inventory failed")?;
        if result.returncode != 0 {
            return Err("fixture Git ref inventory failed".into());
        }
        Ok(
            branch_namespaces(&result.stdout, result.stderr.len(), PROJECT_READ_OUTPUT)?
                .map(|raw| String::from_utf8_lossy(raw).into_owned()),
        )
    }

    fn parse(self, raw: &str) -> Result<Vec<Branch<'_>>, Failure> {
        python_git_lines(raw)
            .filter(|line| line.starts_with(self.prefix()))
            .map(|line| {
                let Some([reference, commit, upstream, tracking]) = exact_git_fields(line, '\t')
                else {
                    return Err("invalid fixture Git ref inventory".into());
                };
                let name = reference
                    .strip_prefix(self.prefix())
                    .ok_or("invalid fixture Git ref namespace")?;
                Ok(Branch {
                    reference,
                    name,
                    commit,
                    upstream: (!upstream.is_empty()).then_some(upstream),
                    tracking: (!tracking.is_empty()).then_some(tracking),
                })
            })
            .collect()
    }
}

fn branch_namespaces(
    stdout: &[u8],
    stderr_len: usize,
    limit: usize,
) -> Result<[&[u8]; 2], Failure> {
    let locals = stdout
        .split_inclusive(|byte| *byte == b'\n')
        .take_while(|line| line.starts_with(RefKind::Local.prefix().as_bytes()))
        .map(|line| line.len())
        .sum();
    let (local, remote) = stdout.split_at(locals);
    if !remote
        .split_inclusive(|byte| *byte == b'\n')
        .all(|line| line.starts_with(RefKind::Remote.prefix().as_bytes()))
    {
        return Err("invalid fixture Git ref namespace".into());
    }
    // Git cannot attribute a shared stderr warning to one namespace; count
    // it against both rather than letting either borrow the other's budget.
    if [local, remote]
        .iter()
        .any(|slice| slice.len().saturating_add(stderr_len) > limit)
    {
        return Err("bounded fixture Git ref inventory failed".into());
    }
    Ok([local, remote])
}

pub(super) struct RegisteredGit {
    pub(super) workspace_id: String,
    pub(super) path: PathBuf,
    pub(super) worktree: Directory,
    pub(super) gitdir: Directory,
}

impl RegisteredGit {
    #[allow(dead_code)]
    pub(super) fn check_status_config(&self, timeout: Duration) -> Result<(), Failure> {
        check_git_config(
            &self.path,
            &self.gitdir,
            timeout,
            ConfigScope::WorktreeStatus,
        )
    }

    pub(super) fn verified_head(
        &self,
        timeout: Duration,
        worktree: bool,
    ) -> Result<String, Failure> {
        verify_git_root(&self.path, &self.gitdir, true, timeout, worktree)?
            .ok_or_else(|| "Git did not return a valid HEAD object ID".into())
    }
}

pub(super) fn registered_path(
    fixture: &Fixture<'_>,
    workspace_id: &str,
) -> Result<(String, PathBuf), Failure> {
    check_workspace_id(workspace_id).map_err(|_| "unknown or unavailable registered workspace")?;
    let selected = workspace_by_id_or_name(&fixture.database()?, workspace_id)?
        .ok_or("unknown or unavailable registered workspace")?;
    Ok((selected.id, PathBuf::from(checked_path(selected.path)?)))
}

/// Resolve a workspace id to its canonical id, absolute path and worktree
/// directory. The disposable fixture and the live observer each supply their
/// own resolver; the Git core below is shared by both.
pub(super) fn registered_git_from(
    resolve: impl FnOnce(&str) -> Result<(String, PathBuf, Directory), Failure>,
    workspace_id: &str,
) -> Result<RegisteredGit, Failure> {
    let (workspace_id, path, worktree) = resolve(workspace_id)?;
    let gitdir = ordinary_git_directory(&worktree)?;
    // History and tracking counts traverse commits: no shared object store,
    // even one named in an otherwise valid fixture's alternates file.
    if let Some(info) = gitdir.subdir("objects")?.optional_subdir("info")?
        && (info.lexists("alternates")? || info.lexists("http-alternates")?)
    {
        return Err("expected a self-contained synthetic Git object store".into());
    }
    Ok(RegisteredGit {
        workspace_id,
        path,
        worktree,
        gitdir,
    })
}

pub(super) fn registered_git(
    fixture: &Fixture<'_>,
    workspace_id: &str,
) -> Result<RegisteredGit, Failure> {
    registered_git_from(
        |id| {
            let (id, path) = registered_path(fixture, id)?;
            let worktree = fixture_worktree(fixture, &path)?;
            Ok((id, path, worktree))
        },
        workspace_id,
    )
}

pub(super) fn registered_repository_from(
    resolve: impl FnOnce(&str) -> Result<(String, PathBuf, Directory), Failure>,
    workspace_id: &str,
) -> Result<(String, PathBuf, Directory), Failure> {
    let repository = registered_git_from(resolve, workspace_id)?;
    // An unborn repository can still be a registered repository root.
    git_root(
        &repository.path,
        &repository.gitdir,
        false,
        PROJECT_READ_TIMEOUT,
    )?;
    Ok((repository.workspace_id, repository.path, repository.gitdir))
}

fn registered_repository(
    fixture: &Fixture<'_>,
    workspace_id: &str,
) -> Result<(String, PathBuf, Directory), Failure> {
    registered_repository_from(
        |id| {
            let (id, path) = registered_path(fixture, id)?;
            let worktree = fixture_worktree(fixture, &path)?;
            Ok((id, path, worktree))
        },
        workspace_id,
    )
}

pub(super) fn branches_from(path: &Path, gitdir: &Directory) -> Result<Payload, Failure> {
    let [local_text, remote_text] = RefKind::read_all(path, gitdir)?;
    let local = RefKind::Local.parse(&local_text)?;
    let remote = RefKind::Remote.parse(&remote_text)?;
    Payload::object(Branches { local, remote })
}

pub(super) fn branches(fixture: &Fixture<'_>, workspace_id: &str) -> Result<Payload, Failure> {
    let (_, path, gitdir) = registered_repository(fixture, workspace_id)?;
    branches_from(&path, &gitdir)
}

pub(super) fn remotes_from(path: &Path, gitdir: &Directory) -> Result<Payload, Failure> {
    crate::project_remotes::read(|words, timeout| {
        let mut command = git_command(path, gitdir)?;
        command.args(words);
        bounded(&mut command, &[gitdir.fd()], timeout, PROJECT_READ_OUTPUT)
            .map_err(|_| "bounded fixture Git remote projection failed".into())
    })
}

pub(super) fn remotes(fixture: &Fixture<'_>, workspace_id: &str) -> Result<Payload, Failure> {
    let (_, path, gitdir) = registered_repository(fixture, workspace_id)?;
    remotes_from(&path, &gitdir)
}

#[derive(Serialize)]
struct Validation<'a> {
    workspace_id: String,
    head_sha: &'a str,
    ref_count: usize,
    integrity: &'static str,
    integrity_detail: Option<String>,
    rollback_available: bool,
}

pub(super) fn validate_from(
    path: &Path,
    gitdir: &Directory,
    workspace_id: String,
) -> Result<Payload, Failure> {
    let run = |arguments: &[&str], timeout| -> Result<_, Failure> {
        let mut command = git_command(path, gitdir)?;
        command.args(arguments);
        bounded(&mut command, &[gitdir.fd()], timeout, PROJECT_READ_OUTPUT)
            .map_err(|_| "bounded fixture Git validation failed".into())
    };
    // The four probes are independent; run them concurrently to cut wall time.
    let (revision, refs, fsck, reflog) = std::thread::scope(|scope| {
        let rev = scope.spawn(|| run(&["rev-parse", "HEAD"], PROJECT_READ_TIMEOUT));
        let refs = scope.spawn(|| {
            run(
                &["for-each-ref", "--format=%(refname)"],
                PROJECT_READ_TIMEOUT,
            )
        });
        let fsck = scope.spawn(|| {
            run(
                &["fsck", "--connectivity-only", "--no-dangling"],
                GIT_TIMEOUT,
            )
        });
        let reflog = scope.spawn(|| {
            run(
                &["rev-parse", "--verify", "--quiet", "HEAD@{1}^{commit}"],
                PROJECT_READ_TIMEOUT,
            )
        });
        (
            rev.join().unwrap(),
            refs.join().unwrap(),
            fsck.join().unwrap(),
            reflog.join().unwrap(),
        )
    });
    let revision = revision?;
    let refs = refs?;
    let fsck = fsck?;
    let reflog = reflog?;
    let head_sha = python_git_strip(&revision.stdout);
    if revision.returncode != 0 || !git_oid(head_sha) {
        return Err("Git did not return a valid HEAD object ID".into());
    }
    if refs.returncode != 0 {
        return Err("Git did not return repository refs".into());
    }
    // The fixed Git command checks reachability in the mounted .git only.
    if fsck.stderr.starts_with("bwrap:") {
        return Err("fixture Git connectivity check could not run".into());
    }
    let healthy = fsck.returncode == 0;
    let detail = if fsck.stderr.is_empty() {
        &fsck.stdout
    } else {
        &fsck.stderr
    };
    let previous = python_git_strip(&reflog.stdout);
    Payload::object(Validation {
        workspace_id,
        head_sha,
        ref_count: python_git_lines(&refs.stdout).count(),
        integrity: if healthy { "ok" } else { "failed" },
        integrity_detail: (!healthy).then(|| python_git_strip(detail).chars().take(1000).collect()),
        rollback_available: reflog.returncode == 0 && git_oid(previous) && previous != head_sha,
    })
}

pub(super) fn validate(fixture: &Fixture<'_>, workspace_id: &str) -> Result<Payload, Failure> {
    let (workspace_id, path, gitdir) = registered_repository(fixture, workspace_id)?;
    validate_from(&path, &gitdir, workspace_id)
}

const HISTORY_FORMAT: &str = "--format=%H%x1f%an%x1f%aI%x1f%s";
const MAX_HISTORY: u16 = 200;

#[derive(Serialize)]
struct Commit<'a> {
    sha: &'a str,
    author: &'a str,
    date: &'a str,
    subject: &'a str,
}

#[derive(Serialize)]
struct History<'a> {
    commits: Vec<Commit<'a>>,
    limit: u16,
    path: Option<&'a str>,
}

pub(super) struct HistoryQuery<'a> {
    limit: u16,
    path: Option<&'a str>,
}

// FastMCP's Python int accepts e.g. "+010", "1_0", and "10.0".
// Saturate only after checking grammar, so large inputs cannot wrap to an
// allowed limit, and decimal strings with a fractional part cannot round in.
fn string_integer(value: &str) -> Option<i16> {
    let value = value.trim();
    let (negative, unsigned) = match value.as_bytes().first() {
        Some(b'-') => (true, &value[1..]),
        Some(b'+') => (false, &value[1..]),
        _ => (false, value),
    };
    let whole = if let Some((whole, fraction)) = unsigned.split_once('.') {
        if fraction.is_empty() || fraction.bytes().any(|b| b != b'0') {
            return None;
        }
        whole
    } else {
        unsigned
    };
    let mut total = 0i16;
    for digits in whole.split('_') {
        if digits.is_empty() {
            return None;
        }
        for b in digits.bytes() {
            if !b.is_ascii_digit() {
                return None;
            }
            total = total.saturating_mul(10).saturating_add(i16::from(b - b'0'));
        }
    }
    Some(if negative { -total } else { total })
}

impl<'a> HistoryQuery<'a> {
    pub(super) fn parse(args: &'a Map<String, Value>) -> Result<Self, Failure> {
        let path = match args.get("path") {
            None | Some(Value::Null) => None,
            Some(Value::String(path)) => Some(path.as_str()),
            _ => return Err(ArgumentError("path: Input should be a valid string").into()),
        };
        let limit = match args.get("limit") {
            None => 20.,
            Some(Value::Bool(b)) => f64::from(u8::from(*b)),
            Some(Value::Number(raw)) => raw
                .as_f64()
                .ok_or(ArgumentError("limit: Input should be a valid integer"))?,
            Some(Value::String(raw)) => f64::from(
                string_integer(raw)
                    .ok_or(ArgumentError("limit: Input should be a valid integer"))?,
            ),
            _ => return Err(ArgumentError("limit: Input should be a valid integer").into()),
        };
        if limit.fract() != 0. {
            return Err(ArgumentError("limit: Input should be a valid integer").into());
        }
        if !(1. ..=f64::from(MAX_HISTORY)).contains(&limit) {
            return Err("limit must be between 1 and 200".into());
        }
        // Pathspec magic requiring worktree attributes isn't a query on
        // closed commit data. Keep only the native path-only magic.
        if path.is_some_and(|path| {
            path.contains('\0')
                || path.strip_prefix(":(").is_some_and(|magic| {
                    magic.split_once(')').is_none_or(|(list, _)| {
                        list.split(',').any(|item| {
                            !matches!(item, "" | "top" | "literal" | "icase" | "glob" | "exclude")
                        })
                    })
                })
        }) {
            return Err("invalid or worktree-dependent history path".into());
        }
        Ok(Self {
            limit: limit as u16,
            path,
        })
    }
}

pub(super) fn history_from(
    path: &Path,
    gitdir: &Directory,
    query: HistoryQuery<'_>,
) -> Result<Payload, Failure> {
    let mut command = git_command(path, gitdir)?;
    command
        .args(["log", HISTORY_FORMAT, "--no-merges"])
        .arg(format!("--max-count={}", query.limit))
        // Observing history must not run a signature program, external diff,
        // or a text-conversion filter from the fixture's configuration.
        .args([
            "--no-show-signature",
            "--no-ext-diff",
            "--no-textconv",
            "--no-notes",
            "--no-use-mailmap",
        ]);
    if let Some(pathspec) = query.path.filter(|value| !value.is_empty()) {
        command.args(["--", pathspec]);
    }
    let result = bounded(
        &mut command,
        &[gitdir.fd()],
        PROJECT_READ_TIMEOUT,
        PROJECT_READ_OUTPUT,
    )
    .map_err(|_| "bounded fixture Git history failed")?;
    if result.returncode != 0 {
        return Err("fixture Git history failed".into());
    }
    let commits = python_git_lines(&result.stdout)
        .map(|line| {
            let Some([sha, author, date, subject]) = exact_git_fields(line, '\x1f') else {
                return Err("invalid fixture Git history");
            };
            if !git_oid(sha) {
                return Err("invalid fixture Git history object ID");
            }
            Ok(Commit {
                sha,
                author,
                date,
                subject,
            })
        })
        .collect::<Result<_, _>>()?;
    Payload::object(History {
        commits,
        limit: query.limit,
        path: query.path,
    })
}

pub(super) fn history(
    fixture: &Fixture<'_>,
    workspace_id: &str,
    query: HistoryQuery<'_>,
) -> Result<Payload, Failure> {
    let (_, path, gitdir) = registered_repository(fixture, workspace_id)?;
    history_from(&path, &gitdir, query)
}

// An empty normalized query matches every name. Avoid normalizing paths
// twice for unregistered repositories, where the display name is the path.
fn matches_discovery_query(
    relative: &str,
    selected: &str,
    query: &str,
    scratch: &mut String,
) -> bool {
    if query.is_empty() {
        return true;
    }
    fold_into(relative, scratch);
    if scratch.contains(query) {
        return true;
    }
    if relative == selected {
        return false;
    }
    fold_into(selected, scratch);
    scratch.contains(query)
}

pub(super) fn discover_from(
    catalog: &Path,
    directory: &Directory,
    known: &HashMap<String, ProjectInfo>,
    request: &Discover,
) -> Result<Payload, Failure> {
    let query = query(&request.query)?;
    let deadline = Instant::now() + DISCOVERY_TIMEOUT;
    let mut pending = vec![(
        catalog.to_path_buf(),
        Directory::from_fd(directory.fd().try_clone_to_owned()?),
        0,
    )];
    let mut result = Vec::new();
    let mut visited = 0;
    let mut scratch = String::new();
    while let Some((parent, directory, depth)) = pending.pop() {
        for entry in directory.entries()? {
            let entry = entry?;
            let component = entry.file_name().to_bytes();
            if matches!(component, b"." | b"..") {
                continue;
            }
            visited += 1;
            if visited > MAX_ENTRIES {
                return Err("fixture catalog exceeds the discovery entry limit".into());
            }
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                return Err("fixture discovery exceeded its time budget".into());
            }
            let Ok(component) = std::str::from_utf8(component) else {
                continue;
            };
            if component.starts_with('.') {
                continue;
            }
            let Ok(candidate) = directory.subdir(component) else {
                continue;
            };
            let path = parent.join(component);
            match candidate.optional_subdir(".git") {
                Ok(Some(gitdir)) => {
                    let relative = path
                        .strip_prefix(catalog)?
                        .to_str()
                        .ok_or("invalid fixture path")?;
                    let absolute = path.to_str().ok_or("invalid fixture path")?;
                    let project = known.get(absolute);
                    let selected_name = project.map_or(relative, |p| p.name.as_str());
                    if !matches_discovery_query(relative, selected_name, &query, &mut scratch)
                        || name(selected_name).is_err()
                        || git_root(&path, &gitdir, false, remaining.min(GIT_TIMEOUT)).is_err()
                    {
                        continue;
                    }
                    result.push(Candidate {
                        name: selected_name.into(),
                        path: absolute.into(),
                        project_id: project.map(|p| p.id.clone()),
                        workspace_id: project.and_then(|p| p.workspace_id.clone()),
                    });
                }
                Ok(None) if depth == 0 && !candidate.lexists(".git")? => {
                    pending.push((path, candidate, 1))
                }
                _ => (),
            }
        }
    }
    if Instant::now() >= deadline {
        return Err("fixture discovery exceeded its time budget".into());
    }
    result.sort_unstable_by(|a, b| a.path.cmp(&b.path));
    Payload::rows(result)
}

pub(super) fn discover(fixture: &Fixture<'_>, request: &Discover) -> Result<Payload, Failure> {
    let (catalog, directory) = catalog(fixture)?;
    // Do not keep a SQLite connection open while probing repositories.
    let known: HashMap<_, _> = projects(&fixture.database()?)?
        .into_iter()
        .filter_map(|project| Some((project.path.clone()?, project)))
        .collect();
    discover_from(&catalog, &directory, &known, request)
}

pub(super) fn attach(fixture: &Fixture<'_>, request: &Attach) -> Result<Payload, Failure> {
    let (display_name, name_key) = name(&request.name)?;
    let path = checked_path(request.path.clone())?;
    let path_value = Path::new(&path);
    let (catalog, _) = catalog(fixture)?;
    let relative = path_value.strip_prefix(&catalog)?;
    let parts: Vec<_> = relative.iter().collect();
    if !(1..=2).contains(&parts.len())
        || parts
            .iter()
            .any(|part| part.as_encoded_bytes().starts_with(b"."))
    {
        return Err("select an ordinary Git root in the synthetic catalog".into());
    }
    let root = fixture
        .workspace_directory(path_value)?
        .ok_or("fixture Git root unavailable")?;
    let gitdir = root.subdir(".git")?;
    Payload::object(attach_pinned(
        fixture,
        &path,
        &display_name,
        &name_key,
        &root,
        &gitdir,
    )?)
}

// Share the registration transaction with project_import. Callers must pin
// an ordinary catalog root and its Git directory before invoking this helper.
pub(super) fn attach_pinned(
    fixture: &Fixture<'_>,
    path: &str,
    display_name: &str,
    name_key: &str,
    root: &Directory,
    gitdir: &Directory,
) -> Result<ProjectInfo, Failure> {
    let path_value = Path::new(path);
    let anchor = git_root(path_value, gitdir, true, GIT_TIMEOUT)?;
    fixture.write(|tx| {
        let current = fixture
            .workspace_directory(path_value)?
            .ok_or("fixture Git root disappeared")?;
        if !root.same_directory(&current)? || !gitdir.same_directory(&current.subdir(".git")?)? {
            return Err("fixture Git root changed during attachment".into());
        }
        let workspace_id = workspace_for_attachment(tx, path, display_name, name_key)?.id;
        if let Some(anchor) = anchor {
            tx.execute(
                "INSERT INTO workspace_bindings(workspace_id, git_anchor) VALUES (?1, ?2)
                 ON CONFLICT(workspace_id) DO UPDATE SET git_anchor = excluded.git_anchor
                 WHERE git_anchor IS NULL",
                params![workspace_id, anchor],
            )?;
        }
        let attached = match project_for_workspace(tx, &workspace_id)? {
            Some(project) if fold(&project.name) == name_key => project,
            Some(_) => return Err("project attachment conflicts with an existing binding".into()),
            None => {
                tx.execute(
                    "INSERT INTO projects(id, name, workspace_id, repository, remote) VALUES (?1, ?2, ?3, NULL, NULL)",
                    params![Uuid::new_v4().to_string(), display_name, workspace_id],
                )?;
                project_for_workspace(tx, &workspace_id)?
                    .ok_or("fixture attachment was not recorded")?
            }
        };
        Ok(attached)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn discovery_query_matches_previous_unicode_filter() {
        let mut scratch = String::new();
        for relative in ["", "Group/Repo", "Straße", "Ångström", "Проект", "東京"] {
            for selected in [relative, "Alias", "STRASSE", "a\u{30a}ngstro\u{308}m"] {
                for needle in [
                    "", "repo", "alias", "strasse", "ång", "ПРО", "東", "missing",
                ] {
                    let needle = fold(needle);
                    let expected =
                        fold(relative).contains(&needle) || fold(selected).contains(&needle);
                    assert_eq!(
                        matches_discovery_query(relative, selected, &needle, &mut scratch),
                        expected
                    );
                }
            }
        }
    }

    #[test]
    fn discovery_reuses_fold_storage_without_stale_matches() {
        let mut scratch = String::new();
        assert!(matches_discovery_query(
            "a/long-repository",
            "Straße",
            "strasse",
            &mut scratch
        ));
        let capacity = scratch.capacity();
        for _ in 0..1024 {
            assert!(!matches_discovery_query(
                "a/b",
                "Alias",
                "strasse",
                &mut scratch
            ));
            assert!(matches_discovery_query(
                "a/b",
                "Alias",
                "alias",
                &mut scratch
            ));
            assert_eq!(scratch.capacity(), capacity);
        }
    }

    #[test]
    fn ref_inventory_filters_by_namespace_prefix() {
        let raw = "refs/heads/main\tabc\t\t\n\
                   refs/tags/v1\tdef\t\t\n\
                   refs/remotes/origin/main\tghi\torigin/main\t[ahead 1]\n";
        let local = RefKind::Local.parse(raw).unwrap();
        assert_eq!(local.len(), 1);
        assert_eq!(local[0].name, "main");
        assert_eq!(local[0].commit, "abc");
        let remote = RefKind::Remote.parse(raw).unwrap();
        assert_eq!(remote.len(), 1);
        assert_eq!(remote[0].name, "origin/main");
        assert_eq!(remote[0].tracking, Some("[ahead 1]"));
    }

    #[test]
    fn branch_budget_is_independent_and_counts_unattributed_warnings() {
        let local = b"refs/heads/l\tcommit\t\t\n";
        let remote = b"refs/remotes/origin/r\tcommit\t\t\n";
        let limit = remote.len() + 1;
        let output = [local.as_slice(), remote.as_slice()].concat();
        assert!(output.len() > limit);
        assert_eq!(
            branch_namespaces(&output, 1, limit).unwrap(),
            [local.as_slice(), remote.as_slice()],
        );
        assert!(branch_namespaces(&output, 2, limit).is_err());
        assert!(
            branch_namespaces(&[local.as_slice(), local.as_slice()].concat(), 0, limit).is_err()
        );
        assert!(branch_namespaces(b"refs/tags/t\tcommit\t\t\n", 0, limit).is_err());
    }
}
