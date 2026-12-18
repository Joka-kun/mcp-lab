#![allow(unused_imports, unused_mut, unused_variables, clippy::unreachable)]
//! Remaining lifecycle tools ported from src/mcp_lab/server.py onto disposable fixtures.
//!
//! Each tool keeps the Python contract (fixed argv, bounded output, explicit
//! confirmation, credential redaction) but reads and writes only the private
//! fixture selected by the operator. No host state is consulted.

#[derive(Debug)]
pub(super) struct ReceiptAbsent;

impl std::fmt::Display for ReceiptAbsent {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str("this workspace has no recorded migration")
    }
}

impl std::error::Error for ReceiptAbsent {}
#[derive(Debug)]
pub(super) struct OptInRequired;

impl std::fmt::Display for OptInRequired {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str("closed synthetic worktree opt-in is required")
    }
}

impl std::error::Error for OptInRequired {}
use std::{
    fmt::Write as _,
    fs,
    io::Write,
    os::unix::{
        fs::OpenOptionsExt,
        io::{AsRawFd, OwnedFd},
        process::CommandExt,
    },
    path::{Component, Path, PathBuf},
    process::Command,
    sync::OnceLock,
    time::Duration,
};

use rusqlite::{OptionalExtension, params};
use rustix::fs::{
    AtFlags, FileType, Mode, OFlags, RenameFlags, fdatasync, fstat, fsync, mkdirat, openat,
    renameat, renameat_with, unlinkat,
};
use rustix::io::Errno;
use serde::Deserialize;
use std::os::unix::fs::MetadataExt;
use uuid::Uuid;

use crate::{
    Failure, Payload,
    fixture::{Directory, Fixture, check_workspace_id, checked_path},
    inventory::workspace_by_id_or_name,
    native_process::{Output, bounded, bounded_utf8},
    openspec::{is_item, select},
    openspec_native::{ReadError, SandboxRoot, disposable_root, run as native_run},
    project_catalog::{attach_pinned, fixture_git_command, git_oid, python_git_lines},
    project_name::name,
};
use sha2::{Digest, Sha256};

const GIT_TIMEOUT: Duration = Duration::from_secs(60);
const GIT_OUTPUT: usize = 512 * 1024;
const MAX_ARTIFACT: u64 = 256 * 1024;
const MAX_PATHS: usize = 500;
const MAX_DISPLAY_REMOTES: usize = 64;
const PLAN_TTL_SECONDS: i64 = 1800;
const MAX_MERGE_PLAN_BYTES: u64 = 8 * 1024 * 1024;
const REDACTED: &str = "[redacted remote URL]";

fn hex(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        write!(out, "{byte:02x}").unwrap();
    }
    out
}

fn sha256_hex(bytes: &[u8]) -> String {
    hex(&Sha256::digest(bytes))
}

// Python's json.dumps(..., sort_keys=True) canonicalization for digest inputs.
fn canonical_json(value: &serde_json::Value) -> String {
    match value {
        serde_json::Value::Object(map) => {
            let mut sorted: Vec<(&String, &serde_json::Value)> = map.iter().collect();
            sorted.sort_by_key(|(key, _)| key.as_str());
            let body: Vec<String> = sorted
                .iter()
                .map(|(key, value)| {
                    format!(
                        "{}:{}",
                        serde_json::to_string(key).unwrap(),
                        canonical_json(value)
                    )
                })
                .collect();
            format!("{{{}}}", body.join(","))
        }
        serde_json::Value::Array(items) => {
            let body: Vec<String> = items.iter().map(canonical_json).collect();
            format!("[{}]", body.join(","))
        }
        other => serde_json::to_string(other).unwrap(),
    }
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

fn git_libraries() -> Result<(PathBuf, Vec<PathBuf>), Failure> {
    static CACHE: OnceLock<(PathBuf, Vec<PathBuf>)> = OnceLock::new();
    if let Some(cached) = CACHE.get() {
        return Ok(cached.clone());
    }
    let loader = library("ld-linux-x86-64.so.2")
        .ok_or_else(|| -> Failure { "missing fixture Git loader".into() })?;
    let libs = [
        "libc.so.6",
        "libpcre2-8.so.0",
        "libz-ng.so.2",
        "libz.so.1",
        // /bin/sh is dash on Debian/Ubuntu and bash on other Linux hosts.
        "libreadline.so.8",
        "libncursesw.so.6",
        "libtinfo.so.6",
    ]
    .into_iter()
    .filter_map(library)
    .collect();
    let value = (loader, libs);
    CACHE.set(value.clone()).ok();
    Ok(value)
}

// Local Git transport invokes upload-pack through a shell. Mount only the
// pinned source Git directory and fixed executables, never the source tree.
fn bind_local_git_source(command: &mut Command, source: &Directory, at: &Path) {
    command
        .arg("--ro-bind-fd")
        .arg(source.fd().as_raw_fd().to_string())
        .arg(at)
        .args([
            "--ro-bind",
            "/bin/sh",
            "/bin/sh",
            "--symlink",
            "/usr/bin/git",
            "/usr/bin/git-upload-pack",
            "--setenv",
            "GIT_EXEC_PATH",
            "/usr/bin",
        ]);
}

// Scratch repositories need a writable .git mount; reader commands stay read-only.
fn scratch_command(
    path: &Path,
    gitdir: &Directory,
    read_source: Option<&Directory>,
) -> Result<Command, Failure> {
    let (loader, libs) = git_libraries()?;
    let fd = gitdir.fd();
    let bind_fd = fd.as_raw_fd().to_string();
    let git_root = path.join(".git").display().to_string();
    let loader_path = loader.display().to_string();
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
        "--bind-fd",
        bind_fd.as_str(),
        git_root.as_str(),
        "--ro-bind",
        "/usr/bin/git",
        "/usr/bin/git",
        "--ro-bind",
        loader_path.as_str(),
        "/lib64/ld-linux-x86-64.so.2",
        "--chdir",
        path.display().to_string().as_str(),
    ]);
    if let Some(source) = read_source {
        bind_local_git_source(&mut command, source, Path::new("/mcp-source.git"));
    }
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
    let canonical = path.to_str().ok_or("scratch Git root is not UTF-8")?;
    command.args([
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
    ]);
    command.arg(format!("safe.directory={canonical}"));
    Ok(command)
}

fn git_run(path: &Path, gitdir: &Directory, arguments: &[&str]) -> Result<Output, Failure> {
    let mut command = fixture_git_command(path, gitdir, None)?;
    command.args(arguments);
    bounded(&mut command, &[gitdir.fd()], GIT_TIMEOUT, GIT_OUTPUT)
        .map_err(|_| "bounded fixture Git operation failed".into())
}

fn scratch_run(path: &Path, gitdir: &Directory, arguments: &[&str]) -> Result<Output, Failure> {
    let mut command = scratch_command(path, gitdir, None)?;
    command.args(arguments);
    bounded(&mut command, &[gitdir.fd()], GIT_TIMEOUT, GIT_OUTPUT)
        .map_err(|_| "bounded scratch Git operation failed".into())
}

fn scratch_run_utf8(
    path: &Path,
    gitdir: &Directory,
    arguments: &[&str],
) -> Result<Output, Failure> {
    let mut command = scratch_command(path, gitdir, None)?;
    command.args(arguments);
    bounded_utf8(&mut command, &[gitdir.fd()], GIT_TIMEOUT, GIT_OUTPUT)
        .map_err(|_| "bounded scratch Git operation failed or returned invalid UTF-8".into())
}

fn git_checked(path: &Path, gitdir: &Directory, arguments: &[&str]) -> Result<String, Failure> {
    let result = git_run(path, gitdir, arguments)?;
    if result.returncode != 0 {
        let detail = if result.stderr.is_empty() {
            &result.stdout
        } else {
            &result.stderr
        };
        return Err(format!(
            "Git {} failed: {}",
            arguments.first().copied().unwrap_or("op"),
            detail.trim()
        )
        .into());
    }
    Ok(result.stdout)
}

fn git_write_checked(gitdir: &Directory, arguments: &[&str]) -> Result<String, Failure> {
    let mut command = Vec::with_capacity(arguments.len() + 1);
    command.push("--git-dir=/tmp/.git");
    command.extend_from_slice(arguments);
    scratch_checked(Path::new("/tmp"), gitdir, &command)
}

fn scratch_checked(path: &Path, gitdir: &Directory, arguments: &[&str]) -> Result<String, Failure> {
    let result = scratch_run(path, gitdir, arguments)?;
    if result.returncode != 0 {
        let detail = if result.stderr.is_empty() {
            &result.stdout
        } else {
            &result.stderr
        };
        return Err(format!("scratch Git {} failed: {}", arguments[0], detail.trim()).into());
    }
    Ok(result.stdout)
}

fn sha(value: &str) -> Result<String, Failure> {
    let value = value.trim();
    if !git_oid(value) {
        return Err("Git did not return a valid object ID".into());
    }
    Ok(value.into())
}

fn branch_name(value: &str, label: &str) -> Result<(), Failure> {
    let invalid = |message: &str| format!("{label}: {message}");
    if value.is_empty() || value.len() > 201 {
        return Err(invalid("must be a valid Git branch name").into());
    }
    let bytes = value.as_bytes();
    if !(bytes[0].is_ascii_alphanumeric())
        || !bytes
            .iter()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'/' | b'-'))
    {
        return Err(invalid("must be a valid Git branch name").into());
    }
    if value.ends_with('/') || value.ends_with('.') {
        return Err(invalid("must not end with a slash or dot").into());
    }
    if value.contains("..") || value.contains("//") {
        return Err(invalid("must not contain empty path segments").into());
    }
    if value
        .chars()
        .any(|c| matches!(c, '~' | '^' | ':' | '?' | '*' | '[' | ']' | '\\'))
    {
        return Err(invalid("contains an unsupported Git ref character").into());
    }
    Ok(())
}

fn branch_ref(branch: &str) -> String {
    if branch == "HEAD" {
        "HEAD".into()
    } else {
        format!("refs/heads/{branch}")
    }
}

fn redact_url(url: &str) -> String {
    if url.is_empty()
        || url.len() > 16_384
        || url != url.trim()
        || !url.chars().all(|c| !c.is_control())
        || url.contains('\\')
    {
        return REDACTED.into();
    }
    let endpoint = url.split(['?', '#']).next().unwrap_or(url);
    if let Some((scheme, rest)) = endpoint.split_once("://") {
        let schemes = [
            "http", "https", "ssh", "git", "file", "ftp", "ftps", "git+ssh", "ssh+git",
        ];
        if !schemes.contains(&scheme)
            || rest.matches('@').count() > 1
            || rest.chars().any(|c| c.is_whitespace())
        {
            return REDACTED.into();
        }
        let (authority, path) = match rest.split_once('/') {
            Some((authority, path)) => (authority, format!("/{path}")),
            None => (rest, String::new()),
        };
        if scheme == "file" {
            if !path.starts_with('/') || path.starts_with("//") || path.contains(':') {
                return REDACTED.into();
            }
            if authority.is_empty() {
                return format!("file://{path}");
            }
        }
        let host_port = authority.rsplit('@').next().unwrap_or(authority);
        if !host_port.is_empty()
            && host_port.chars().all(|c| {
                c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-' | '[' | ']' | ':')
            })
        {
            return format!("{scheme}://{host_port}{path}");
        }
        return REDACTED.into();
    }
    // SCP-style host:path syntax.
    if let Some((host, path)) = endpoint.split_once(':') {
        let host = host.rsplit('@').next().unwrap_or(host);
        if !host.is_empty()
            && !path.is_empty()
            && !path.starts_with(':')
            && !path.contains('@')
            && host.chars().all(|c| {
                c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-' | '[' | ']' | ':')
            })
        {
            return format!("{host}:{path}");
        }
    }
    if !endpoint.starts_with("//") && !endpoint.contains('@') && !endpoint.contains(':') {
        return endpoint.into();
    }
    REDACTED.into()
}

pub(super) struct Repo {
    id: String,
    root: PathBuf,
    gitdir: Directory,
}

pub fn resolve_repo_from(
    resolve: impl FnOnce(&str) -> Result<(String, PathBuf, Directory), Failure>,
    value: &str,
) -> Result<Repo, Failure> {
    let (id, root, worktree) = resolve(value)?;
    let gitdir = Directory::from_fd(worktree.entry_fd(".git")?);
    let top = git_checked(&root, &gitdir, &["rev-parse", "--show-toplevel"])?;
    if top.trim() != root.display().to_string() {
        return Err("registered workspace is not the Git repository root".into());
    }
    Ok(Repo { id, root, gitdir })
}

fn resolve_repo(fixture: &Fixture<'_>, value: &str) -> Result<Repo, Failure> {
    resolve_repo_from(
        |id| {
            let db = fixture.database()?;
            let lookup = workspace_by_id_or_name(&db, id)?
                .ok_or("unknown or unavailable registered workspace")?;
            let root = PathBuf::from(checked_path(lookup.path.clone())?);
            let worktree = fixture
                .workspace_directory(&root)?
                .ok_or("unknown or unavailable registered workspace")?;
            Ok((lookup.id, root, worktree))
        },
        value,
    )
}

const REMOTE_CONFIG: &str = r"^(remote\..*\.(url|pushurl)|url\..*\.(insteadof|pushinsteadof))$";
const MAX_EFFECTIVE_LOOKUPS: usize = 16;
const EFFECTIVE_LOOKUP_SECONDS: Duration = Duration::from_secs(3);

fn remote_name_ok(name: &str) -> bool {
    let bytes = name.as_bytes();
    !bytes.is_empty()
        && bytes.len() <= 256
        && (bytes[0].is_ascii_alphanumeric() || bytes[0] == b'_')
        && bytes[1..]
            .iter()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'/' | b'-'))
}

fn list_remotes(repo: &Repo) -> Result<Vec<serde_json::Value>, Failure> {
    let snapshot = git_run(
        &repo.root,
        &repo.gitdir,
        &[
            "config",
            "--null",
            "--includes",
            "--get-regexp",
            REMOTE_CONFIG,
        ],
    )?;
    if snapshot.returncode == 1 && snapshot.stdout.is_empty() && snapshot.stderr.is_empty() {
        return Ok(Vec::new());
    }
    if snapshot.returncode != 0 || !snapshot.stdout.ends_with('\0') {
        return Err("could not read Git remotes for display".into());
    }
    let mut remotes: std::collections::BTreeMap<String, (Vec<String>, Vec<String>)> =
        std::collections::BTreeMap::new();
    let mut rewrite_prefixes: Vec<String> = Vec::new();
    for record in snapshot.stdout[..snapshot.stdout.len() - 1].split('\0') {
        let Some((key, value)) = record.split_once('\n') else {
            // A selected key without a value cannot opt in to the fast path.
            rewrite_prefixes.push(String::new());
            continue;
        };
        if let Some(rest) = key.strip_prefix("remote.") {
            let Some((name, field)) = rest.rsplit_once('.') else {
                continue;
            };
            if !matches!(field, "url" | "pushurl") || !remote_name_ok(name) {
                continue;
            }
            let (fetch, push) = remotes.entry(name.into()).or_default();
            if field == "url" {
                fetch.push(value.into());
            } else {
                push.push(value.into());
            }
        } else {
            let known = key.starts_with("url.")
                && (key.ends_with(".insteadof") || key.ends_with(".pushinsteadof"));
            rewrite_prefixes.push(if known { value.into() } else { String::new() });
        }
    }
    let deadline = std::time::Instant::now() + EFFECTIVE_LOOKUP_SECONDS;
    let mut probes = 0usize;
    let mut effective = |name: &str, push: bool| -> String {
        let remaining = deadline.saturating_duration_since(std::time::Instant::now());
        if probes >= MAX_EFFECTIVE_LOOKUPS || remaining.is_zero() {
            return REDACTED.into();
        }
        probes += 1;
        let mut command = fixture_git_command(&repo.root, &repo.gitdir, None);
        let Ok(mut command) = command else {
            return REDACTED.into();
        };
        command.arg("remote").arg("get-url");
        if push {
            command.arg("--push");
        }
        command.args(["--", name]);
        let Ok(result) = bounded(
            &mut command,
            &[repo.gitdir.fd()],
            remaining.min(Duration::from_secs(1)),
            GIT_OUTPUT,
        ) else {
            return REDACTED.into();
        };
        if result.returncode != 0 || !result.stdout.ends_with('\n') {
            return REDACTED.into();
        }
        redact_url(&result.stdout[..result.stdout.len() - 1])
    };
    let mut output = Vec::new();
    for (name, (fetch, push)) in remotes.into_iter().take(MAX_DISPLAY_REMOTES) {
        let no_rewrite = fetch.len() == 1
            && !fetch[0].is_empty()
            && push.len() <= 1
            && push.iter().all(|url| !url.is_empty())
            && !fetch.iter().chain(push.iter()).any(|url| {
                rewrite_prefixes
                    .iter()
                    .any(|prefix| url.starts_with(prefix.as_str()))
            });
        let (fetch_url, push_url) = if no_rewrite {
            (
                redact_url(&fetch[0]),
                redact_url(push.first().unwrap_or(&fetch[0])),
            )
        } else {
            (effective(&name, false), effective(&name, true))
        };
        output
            .push(serde_json::json!({"name": name, "fetch_url": fetch_url, "push_url": push_url}));
    }
    Ok(output)
}

// A registered workspace must be the sole Git root of its subtree: no nested
// repository may live inside the selected worktree.
const MAX_NESTED_SCAN: usize = 65_536;
const MAX_NESTED_DEPTH: usize = 128;

// Exhaustion and I/O errors are not evidence of a safe worktree. Traverse
// from pinned directory descriptors, never follow worktree symlinks, and
// bound both the number of entries and the number of open ancestor FDs.
pub(super) fn nested_repository(root: &Directory) -> bool {
    let mut remaining = MAX_NESTED_SCAN;
    scan_worktree(root, &mut remaining, 0).unwrap_or(true)
}

fn scan_worktree(
    directory: &Directory,
    remaining: &mut usize,
    depth: usize,
) -> Result<bool, Failure> {
    use rustix::fs::{AtFlags, FileType, fstat, statat};
    use std::os::unix::ffi::OsStrExt;

    if depth > MAX_NESTED_DEPTH {
        return Err("worktree scan depth exceeded".into());
    }
    for entry in directory.entries()? {
        let entry = entry?;
        let name = std::ffi::OsStr::from_bytes(entry.file_name().to_bytes());
        if name == "." || name == ".." {
            continue;
        }
        *remaining = remaining
            .checked_sub(1)
            .ok_or("worktree scan entry budget exceeded")?;
        if name == ".git" {
            if depth != 0 {
                return Ok(true);
            }
            continue;
        }
        let info = statat(directory.fd(), name, AtFlags::SYMLINK_NOFOLLOW)?;
        match FileType::from_raw_mode(info.st_mode) {
            FileType::RegularFile => {
                if info.st_nlink > 1 || info.st_size > 32 * 1024 * 1024 {
                    return Ok(true);
                }
            }
            FileType::Directory => {
                let child = directory.closed_subdir(Path::new(name))?;
                let opened = fstat(child.fd())?;
                if !crate::fixture::same_file_version(&info, &opened) {
                    return Err("worktree entry changed during scan".into());
                }
                if scan_worktree(&child, remaining, depth + 1)? {
                    return Ok(true);
                }
            }
            FileType::Symlink => {}
            _ => return Ok(true),
        }
    }
    Ok(false)
}

// Python inspect_source counts regular files with lstat, not symlink targets.
// Keep the traversal within the pinned Git directory and refuse incomplete scans.
fn repository_bytes(gitdir: &Directory) -> Result<u64, Failure> {
    let mut remaining = MAX_NESTED_SCAN;
    scan_repository_bytes(gitdir, &mut remaining, 0)
}

fn scan_repository_bytes(
    directory: &Directory,
    remaining: &mut usize,
    depth: usize,
) -> Result<u64, Failure> {
    use rustix::fs::{AtFlags, statat};
    use std::os::unix::ffi::OsStrExt;

    if depth > MAX_NESTED_DEPTH {
        return Err("Git metadata scan depth exceeded".into());
    }
    let mut size = 0u64;
    for entry in directory.entries()? {
        let entry = entry?;
        let name = std::ffi::OsStr::from_bytes(entry.file_name().to_bytes());
        if name == "." || name == ".." {
            continue;
        }
        *remaining = remaining
            .checked_sub(1)
            .ok_or("Git metadata scan entry budget exceeded")?;
        let info = statat(directory.fd(), name, AtFlags::SYMLINK_NOFOLLOW)?;
        match FileType::from_raw_mode(info.st_mode) {
            FileType::RegularFile => {
                size = size.saturating_add(u64::try_from(info.st_size)?);
            }
            FileType::Directory => {
                let child = directory.closed_subdir(Path::new(name))?;
                if !crate::fixture::same_file_version(&info, &fstat(child.fd())?) {
                    return Err("Git metadata entry changed during scan".into());
                }
                size = size.saturating_add(scan_repository_bytes(&child, remaining, depth + 1)?);
            }
            _ => (),
        }
    }
    Ok(size)
}
struct Scratch {
    path: PathBuf,
    gitdir: Directory,
}

impl Scratch {
    fn new_at(base: &Path, object_format: &str) -> Result<Self, Failure> {
        let path = base.join(format!("git-lifecycle-{}", Uuid::new_v4().simple()));
        fs::create_dir(&path)?;
        let gitdir = match (|| -> Result<Directory, Failure> {
            fs::create_dir(path.join(".git"))?;
            Ok(Directory::from_fd(rustix::fs::open(
                path.join(".git"),
                OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW,
                Mode::empty(),
            )?))
        })() {
            Ok(directory) => directory,
            Err(error) => {
                fs::remove_dir_all(&path)?;
                return Err(error);
            }
        };
        // Establish the cleanup owner before running init, including failure.
        let scratch = Self { path, gitdir };
        scratch_checked(
            &scratch.path,
            &scratch.gitdir,
            &[
                "init",
                "-q",
                "-b",
                "result",
                &format!("--object-format={object_format}"),
            ],
        )?;
        Ok(scratch)
    }

    fn new(fixture: &Fixture<'_>, object_format: &str) -> Result<Self, Failure> {
        Self::new_at(fixture.path(), object_format)
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.path);
    }
}

fn object_format(target: &Repo, source: &Repo) -> Result<String, Failure> {
    let target_format = git_checked(
        &target.root,
        &target.gitdir,
        &["rev-parse", "--show-object-format"],
    )?;
    let source_format = git_checked(
        &source.root,
        &source.gitdir,
        &["rev-parse", "--show-object-format"],
    )?;
    let format = target_format.trim();
    if format != source_format.trim() || !matches!(format, "sha1" | "sha256") {
        return Err("Git repositories use different or unknown object formats".into());
    }
    Ok(format.to_owned())
}

fn fetch_objects(
    path: &Path,
    destination: &Directory,
    source: &Directory,
    refspec: &str,
) -> Result<(), Failure> {
    let mut command = scratch_command(path, destination, Some(source))?;
    command.args([
        "fetch",
        "-q",
        "--no-tags",
        "--no-write-fetch-head",
        "--no-recurse-submodules",
        "--no-auto-maintenance",
        "--upload-pack=/usr/bin/git-upload-pack",
        "/mcp-source.git",
        "--refmap=",
        refspec,
    ]);
    let result = bounded(
        &mut command,
        &[destination.fd(), source.fd()],
        GIT_TIMEOUT,
        GIT_OUTPUT,
    )
    .map_err(|_| "bounded scratch Git fetch failed")?;
    if result.returncode != 0 {
        return Err("scratch Git fetch failed".into());
    }
    Ok(())
}

fn fetch_repo(
    scratch: &Scratch,
    repo: &Repo,
    branch: &str,
    namespace: &str,
) -> Result<(), Failure> {
    let refspec = format!("{}:refs/remotes/{namespace}/{branch}", branch_ref(branch));
    fetch_objects(&scratch.path, &scratch.gitdir, &repo.gitdir, &refspec)
}

fn fetch_pair(
    scratch: &Scratch,
    target: &Repo,
    target_branch: &str,
    source: &Repo,
    source_branch: &str,
) -> Result<(), Failure> {
    fetch_repo(scratch, target, target_branch, "target")?;
    fetch_repo(scratch, source, source_branch, "source")
}

fn merge_base(
    scratch: &Scratch,
    target_ref: &str,
    source_ref: &str,
) -> Result<Option<String>, Failure> {
    let result = scratch_run(
        &scratch.path,
        &scratch.gitdir,
        &["merge-base", target_ref, source_ref],
    )?;
    match result.returncode {
        0 => Ok(Some(sha(&result.stdout)?)),
        1 => Ok(None),
        _ => Err("Git merge-base failed or returned incomplete output".into()),
    }
}

// ---------------------------------------------------------------------------
// OpenSpec lifecycle tools
// ---------------------------------------------------------------------------

#[derive(Deserialize)]
pub(super) struct ArchiveRequest {
    workspace_id: String,
    change: String,
    confirmed: bool,
}

pub(super) fn openspec_archive(
    fixture: &Fixture<'_>,
    request: &ArchiveRequest,
) -> Result<Payload, Failure> {
    if !request.confirmed {
        return Err("archiving merges delta specs and moves the change; review the workspace and pass --confirm".into());
    }
    if !is_item(&request.change) {
        return Err(
            "OpenSpec item names must be lowercase kebab-case without paths or options".into(),
        );
    }
    let selected = select(fixture, &request.workspace_id)
        .map_err(|_| "OpenSpec storage is unavailable or unsafe")?
        .ok_or("OpenSpec is not initialized")?;
    let output = native_run(
        fixture,
        SandboxRoot::Selected(selected),
        &["archive".into(), request.change.clone(), "--yes".into()],
        true,
    )?;
    if output.returncode != 0 {
        return Err("OpenSpec archive failed".into());
    }
    Payload::object(output)
}

#[derive(Deserialize)]
pub(super) struct CreateChangeRequest {
    workspace_id: String,
    change: String,
    summary: String,
}

pub(super) fn openspec_create_change(
    fixture: &Fixture<'_>,
    request: &CreateChangeRequest,
) -> Result<Payload, Failure> {
    if !is_item(&request.change) {
        return Err(
            "OpenSpec item names must be lowercase kebab-case without paths or options".into(),
        );
    }
    let summary = request.summary.trim();
    if summary.is_empty() || summary.chars().count() > 512 {
        return Err("change summary must contain 1-512 characters".into());
    }
    if summary
        .chars()
        .any(|c| c.is_control() && !matches!(c, '\n' | '\r' | '\t'))
    {
        return Err("change summary contains unsupported control characters".into());
    }
    let selected = select(fixture, &request.workspace_id)
        .map_err(|_| "OpenSpec storage is unavailable or unsafe")?
        .ok_or("OpenSpec is not initialized")?;
    let changes = selected.openspec.subdir("changes")?;
    if let Some(existing) = changes.optional_subdir(&request.change)? {
        existing.read_file(".openspec.yaml", MAX_ARTIFACT)?;
        return Payload::object(serde_json::json!({
            "created": false, "change": request.change, "path": format!("openspec/changes/{}", request.change),
        }));
    }
    let output = native_run(
        fixture,
        SandboxRoot::Selected(selected),
        &[
            "new".into(),
            "change".into(),
            request.change.clone(),
            "--goal".into(),
            summary.into(),
        ],
        true,
    )?;
    if output.returncode != 0 {
        let detail = if output.stderr.is_empty() {
            &output.stdout
        } else {
            &output.stderr
        };
        let detail: String = detail
            .chars()
            .rev()
            .take(2000)
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
            .collect();
        return Err(format!(
            "OpenSpec new change failed (exit {}): {detail}",
            output.returncode
        )
        .into());
    }
    if !changes.subdir(&request.change)?.lexists(".openspec.yaml")? {
        return Err("OpenSpec did not create the requested change directory".into());
    }
    let stdout: String = output
        .stdout
        .chars()
        .rev()
        .take(4000)
        .collect::<Vec<_>>()
        .into_iter()
        .rev()
        .collect();
    Payload::object(serde_json::json!({
        "created": true, "change": request.change, "path": format!("openspec/changes/{}", request.change),
        "stdout": stdout,
    }))
}

#[derive(Deserialize)]
pub(super) struct InstructionsRequest {
    workspace_id: String,
    artifact: String,
    change: Option<String>,
}

pub(super) fn openspec_instructions(
    fixture: &Fixture<'_>,
    request: &InstructionsRequest,
) -> Result<Payload, Failure> {
    if !matches!(
        request.artifact.as_str(),
        "create" | "proposal" | "specs" | "design" | "tasks" | "apply" | "archive"
    ) {
        return Err("unsupported OpenSpec instructions artifact".into());
    }
    let mut words = vec![
        "instructions".into(),
        request.artifact.clone(),
        "--json".into(),
    ];
    if request.artifact != "create" {
        let change = request
            .change
            .as_deref()
            .ok_or("a change name is required for this OpenSpec instruction")?;
        if !is_item(change) {
            return Err(
                "OpenSpec item names must be lowercase kebab-case without paths or options".into(),
            );
        }
        words.extend(["--change".into(), change.into()]);
    } else if request.change.is_some() {
        return Err("the create instruction does not accept a change name".into());
    }
    let root = match select(fixture, &request.workspace_id)
        .map_err(|_| "OpenSpec storage is unavailable or unsafe")?
    {
        Some(selected) => SandboxRoot::Selected(selected),
        // Parity with the Python instructions path: an uninitialized
        // workspace scaffolds a disposable private root for "create".
        None if request.artifact == "create" => SandboxRoot::Scaffold(disposable_root(fixture)?),
        None => return Err("OpenSpec is not initialized".into()),
    };
    let output = native_run(fixture, root, &words, true)?;
    Payload::object(output)
}

#[derive(Deserialize)]
pub(super) struct WriteArtifactRequest {
    workspace_id: String,
    change: String,
    artifact: String,
    content: String,
    expected_sha256: Option<String>,
    capability: Option<String>,
}

fn artifact_target(
    change: &str,
    artifact: &str,
    capability: Option<&str>,
) -> Result<(Vec<String>, &'static str), Failure> {
    if !is_item(change) {
        return Err(
            "OpenSpec item names must be lowercase kebab-case without paths or options".into(),
        );
    }
    match (artifact, capability) {
        ("proposal" | "design" | "tasks", None) => Ok((
            Vec::new(),
            match artifact {
                "proposal" => "proposal.md",
                "design" => "design.md",
                _ => "tasks.md",
            },
        )),
        ("spec_delta", Some(cap)) if is_item(cap) => {
            Ok((vec!["specs".to_string(), cap.to_owned()], "spec.md"))
        }
        ("spec_delta", None) => Err("spec_delta requires a lowercase kebab-case capability".into()),
        ("proposal" | "design" | "tasks", Some(_)) => {
            Err("capability is valid only for a spec_delta artifact".into())
        }
        _ => Err("artifact must be proposal, design, tasks or spec_delta".into()),
    }
}

fn open_chain(base: &Directory, parts: &[&str], create_last: bool) -> Result<Directory, Failure> {
    let mut current = Directory::from_fd(base.fd().try_clone_to_owned()?);
    for (index, part) in parts.iter().enumerate() {
        let fd = match openat(
            current.fd(),
            *part,
            OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::empty(),
        ) {
            Ok(fd) => fd,
            Err(error) if error == Errno::NOENT && create_last && index == parts.len() - 1 => {
                mkdirat(current.fd(), *part, Mode::from_raw_mode(0o700))?;
                openat(
                    current.fd(),
                    *part,
                    OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                    Mode::empty(),
                )?
            }
            Err(_) => return Err("OpenSpec directory is missing or unsafe".into()),
        };
        current = Directory::from_fd(fd);
    }
    Ok(current)
}

pub(super) fn openspec_write_artifact(
    fixture: &Fixture<'_>,
    request: &WriteArtifactRequest,
) -> Result<Payload, Failure> {
    let (tail, filename) = artifact_target(
        &request.change,
        &request.artifact,
        request.capability.as_deref(),
    )?;
    let content = &request.content;
    if content.trim().is_empty() {
        return Err("OpenSpec artifact content must be non-empty UTF-8 text".into());
    }
    let payload = content.as_bytes();
    if payload.len() as u64 > MAX_ARTIFACT {
        return Err("OpenSpec artifact exceeds the 256 KiB safety limit".into());
    }
    if payload.contains(&0) {
        return Err("OpenSpec artifact contains a NUL byte".into());
    }
    if content
        .chars()
        .any(|c| c.is_control() && !matches!(c, '\n' | '\r' | '\t'))
    {
        return Err("OpenSpec artifact contains unsupported control characters".into());
    }
    if let Some(expected) = &request.expected_sha256
        && (expected.len() != 64
            || !expected
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)))
    {
        return Err("expected_sha256 must be a lowercase SHA-256 digest or null for create".into());
    }
    let selected = select(fixture, &request.workspace_id)
        .map_err(|_| "OpenSpec storage is unavailable or unsafe")?
        .ok_or("OpenSpec is not initialized")?;
    let mut parts: Vec<String> = vec!["changes".into(), request.change.clone()];
    parts.extend(tail.clone());
    let part_refs: Vec<&str> = parts.iter().map(String::as_str).collect();
    let parent = open_chain(
        &selected.openspec,
        &part_refs,
        request.artifact == "spec_delta",
    )?;
    // Native change marker must exist on the same descriptor chain.
    let change_dir = open_chain(
        &selected.openspec,
        &["changes", request.change.as_str()],
        false,
    )?;
    change_dir.read_file(".openspec.yaml", MAX_ARTIFACT)?;
    let current = parent.optional_private_file(filename, MAX_ARTIFACT)?;
    let current_sha = current.as_deref().map(sha256_hex);
    match (&request.expected_sha256, &current_sha) {
        (None, Some(_)) => {
            return Err(
                "OpenSpec artifact already exists; read it and supply expected_sha256 to update"
                    .into(),
            );
        }
        (Some(expected), actual) if actual.as_deref() != Some(expected.as_str()) => {
            return Err(
                "OpenSpec artifact changed; refresh its content and expected_sha256".into(),
            );
        }
        _ => {}
    }
    let temp = format!(".mcp-lab-{}.tmp", Uuid::new_v4().simple());
    let fd = openat(
        parent.fd(),
        &temp,
        OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::from_raw_mode(0o600),
    )?;
    let mut file = fs::File::from(fd);
    file.write_all(payload)?;
    file.sync_all()?;
    drop(file);
    renameat(parent.fd(), &temp, parent.fd(), filename)?;
    fdatasync(parent.fd())?;
    let written = parent.read_file(filename, MAX_ARTIFACT)?;
    if written != payload {
        return Err("OpenSpec artifact read-back did not match the written content".into());
    }
    let relative = match tail.is_empty() {
        true => format!("openspec/changes/{}/{}", request.change, filename),
        false => format!(
            "openspec/changes/{}/specs/{}/{}",
            request.change, tail[1], filename
        ),
    };
    Payload::object(serde_json::json!({
        "workspace_id": request.workspace_id,
        "change": request.change,
        "artifact": request.artifact,
        "capability": request.capability,
        "path": relative,
        "status": if request.expected_sha256.is_none() { "created" } else { "updated" },
        "sha256": sha256_hex(payload),
        "size_bytes": payload.len(),
    }))
}

// ---------------------------------------------------------------------------
// Project Git lifecycle tools
// ---------------------------------------------------------------------------

pub(super) fn project_git_inspect_from(
    scope: crate::project_catalog::RegisteredGit,
) -> Result<Payload, Failure> {
    if nested_repository(&scope.worktree) {
        return Err("registered workspace is not the sole Git repository root".into());
    }
    scope.check_status_config(GIT_TIMEOUT)?;
    crate::git_worktree::check_repository_index(&scope)
        .map_err(|_| "registered workspace index could not be verified")?;
    let crate::project_catalog::RegisteredGit {
        workspace_id: id,
        path: root,
        worktree,
        gitdir,
    } = scope;
    let top = git_checked(&root, &gitdir, &["rev-parse", "--show-toplevel"])?;
    if top.trim() != root.display().to_string() {
        return Err("registered workspace is not the Git repository root".into());
    }
    let repo = Repo { id, root, gitdir };
    let facts = git_checked(
        &repo.root,
        &repo.gitdir,
        &[
            "rev-parse",
            "--show-object-format",
            "HEAD",
            "--abbrev-ref",
            "HEAD",
        ],
    )?;
    let mut lines = python_git_lines(&facts);
    let object_format = lines
        .next()
        .ok_or("Git did not return repository metadata")?;
    let revision = sha(lines
        .next()
        .ok_or("Git did not return repository metadata")?)?;
    let branch = lines
        .next()
        .ok_or("Git did not return repository metadata")?;
    let branch = if branch == "HEAD" { None } else { Some(branch) };
    // Parity with the Python oracle: status must see the worktree, not just
    // .git, so untracked-only and ignored-tree changes report correctly.
    let mut command = fixture_git_command(&repo.root, &repo.gitdir, Some(&worktree))?;
    command.args([
        "--no-optional-locks",
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=normal",
    ]);
    let output: Result<_, Failure> = bounded(
        &mut command,
        &[repo.gitdir.fd(), worktree.fd()],
        GIT_TIMEOUT,
        GIT_OUTPUT,
    )
    .map_err(|_| "bounded fixture Git operation failed".into());
    let status = output?;
    if status.returncode != 0 {
        return Err("Git worktree status failed".into());
    }
    let commits = git_checked(
        &repo.root,
        &repo.gitdir,
        &["rev-list", "--count", &revision],
    )?;
    let roots: Vec<String> = git_checked(
        &repo.root,
        &repo.gitdir,
        &["rev-list", "--max-parents=0", &revision],
    )?
    .split_whitespace()
    .map(str::to_owned)
    .collect();
    let size = repository_bytes(&repo.gitdir)?;
    Payload::object(serde_json::json!({
        "workspace_id": repo.id,
        "path": repo.root.display().to_string(),
        "head_sha": revision,
        "branch": branch,
        "dirty": !status.stdout.is_empty(),
        "commit_count": commits.trim().parse::<i64>().ok().filter(|_| commits.trim().bytes().all(|b| b.is_ascii_digit())),
        "root_commits": roots,
        "object_format": object_format.trim(),
        "repository_bytes": size,
        "remotes": list_remotes(&repo)?,
    }))
}

pub(super) fn project_git_inspect(
    fixture: &Fixture<'_>,
    workspace_id: &str,
) -> Result<Payload, Failure> {
    project_git_inspect_from(crate::project_catalog::registered_git(
        fixture,
        workspace_id,
    )?)
}

#[derive(Deserialize)]
pub(super) struct CompareRequest {
    pub(super) target_workspace_id: String,
    pub(super) source_workspace_id: String,
    #[serde(default = "head")]
    target_branch: String,
    #[serde(default = "head")]
    source_branch: String,
}

fn head() -> String {
    "HEAD".into()
}

fn comparison_counts(output: &str) -> Result<(i64, i64), Failure> {
    let mut fields = output.split_whitespace();
    let mut count = || -> Result<i64, Failure> {
        let field = fields
            .next()
            .ok_or("Git did not return both revision counts")?;
        if !field.bytes().all(|byte| byte.is_ascii_digit()) {
            return Err("Git returned an invalid revision count".into());
        }
        Ok(field.parse()?)
    };
    let pair = (count()?, count()?);
    if fields.next().is_some() {
        return Err("Git returned extra revision counts".into());
    }
    Ok(pair)
}

fn comparison_paths(output: &str) -> Vec<serde_json::Value> {
    python_git_lines(output)
        .filter_map(|line| {
            // Match Python's first/last tab fields (including rename/copy
            // records), without allocating a temporary Vec for each path.
            if line.trim().is_empty() {
                return None;
            }
            let (status, rest) = line.split_once('\t')?;
            let path = rest.rsplit('\t').next()?;
            Some(serde_json::json!({"status": status, "path": path}))
        })
        .take(MAX_PATHS)
        .collect()
}

fn comparison_trees(output: &str) -> Result<(&str, &str), Failure> {
    let mut fields = output.split_whitespace();
    let target = fields.next().ok_or("missing target tree")?;
    let source = fields.next().ok_or("missing source tree")?;
    if fields.next().is_some()
        || !git_oid(target)
        || !git_oid(source)
        || target.len() != source.len()
    {
        return Err("Git returned invalid comparison trees".into());
    }
    Ok((target, source))
}

pub fn compare_repos(
    target: &Repo,
    source: &Repo,
    scratch_base: &Path,
    request: &CompareRequest,
) -> Result<Payload, Failure> {
    if request.target_branch != "HEAD" {
        branch_name(&request.target_branch, "target branch")?;
    }
    if request.source_branch != "HEAD" {
        branch_name(&request.source_branch, "source branch")?;
    }
    let scratch = Scratch::new_at(scratch_base, &object_format(target, source)?)?;
    fetch_pair(
        &scratch,
        target,
        &request.target_branch,
        source,
        &request.source_branch,
    )?;
    let target_ref = format!("refs/remotes/target/{}", request.target_branch);
    let source_ref = format!("refs/remotes/source/{}", request.source_branch);
    let merge_base = merge_base(&scratch, &target_ref, &source_ref)?;
    let counts = scratch_checked(
        &scratch.path,
        &scratch.gitdir,
        &[
            "rev-list",
            "--left-right",
            "--count",
            format!("{target_ref}...{source_ref}").as_str(),
        ],
    )?;
    let (ahead, behind) = comparison_counts(&counts)?;
    let differences = scratch_checked(
        &scratch.path,
        &scratch.gitdir,
        &["diff", "--name-status", &target_ref, &source_ref],
    )?;
    let changed_files = comparison_paths(&differences);
    let trees = scratch_checked(
        &scratch.path,
        &scratch.gitdir,
        &[
            "rev-parse",
            &format!("{target_ref}^{{tree}}"),
            &format!("{source_ref}^{{tree}}"),
        ],
    )?;
    let (target_tree, source_tree) = comparison_trees(&trees)?;
    let target_roots = scratch_checked(
        &scratch.path,
        &scratch.gitdir,
        &["rev-list", "--max-parents=0", &target_ref],
    )?;
    let source_roots = scratch_checked(
        &scratch.path,
        &scratch.gitdir,
        &["rev-list", "--max-parents=0", &source_ref],
    )?;
    let target_roots: std::collections::BTreeSet<&str> = target_roots.split_whitespace().collect();
    let source_roots: std::collections::BTreeSet<&str> = source_roots.split_whitespace().collect();
    let shared: Vec<&str> = target_roots.intersection(&source_roots).copied().collect();
    Payload::object(serde_json::json!({
        "target_workspace_id": target.id,
        "source_workspace_id": source.id,
        "merge_base": merge_base,
        "unrelated_histories": merge_base.is_none(),
        "ahead": ahead,
        "behind": behind,
        "identical_trees": target_tree == source_tree,
        "changed_files": changed_files,
        "shared_root_commits": shared,
        "duplicate_clone": !shared.is_empty() || target_tree == source_tree,
    }))
}

pub(super) fn project_git_compare(
    fixture: &Fixture<'_>,
    request: &CompareRequest,
) -> Result<Payload, Failure> {
    let target = resolve_repo(fixture, &request.target_workspace_id)?;
    let source = resolve_repo(fixture, &request.source_workspace_id)?;
    compare_repos(&target, &source, fixture.path(), request)
}

#[derive(Deserialize)]
pub(super) struct MergePreviewRequest {
    target_workspace_id: String,
    source_workspace_id: String,
    #[serde(default = "head")]
    target_branch: String,
    #[serde(default = "head")]
    source_branch: String,
    destination: Option<String>,
    #[serde(default = "refuse")]
    strategy: String,
    branch: Option<String>,
}

fn refuse() -> String {
    "refuse".into()
}

fn plan_directory(fixture: &Fixture<'_>) -> Result<Directory, Failure> {
    match mkdirat(
        fixture.root().fd(),
        "git-merges",
        Mode::from_raw_mode(0o700),
    ) {
        Ok(()) | Err(Errno::EXIST) => {}
        Err(error) => return Err(error.into()),
    }
    fixture
        .root()
        .optional_private_subdir("git-merges")?
        .ok_or_else(|| "merge plan directory is unavailable".into())
}

fn validate_plan_id(plan_id: &str) -> Result<(), Failure> {
    if plan_id.len() != 32
        || !plan_id
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return Err("merge plan ID must be a canonical 32-character hexadecimal ID".into());
    }
    Ok(())
}

fn lock_merge_plan(fixture: &Fixture<'_>, plan_id: &str) -> Result<fs::File, Failure> {
    validate_plan_id(plan_id)?;
    let directory = plan_directory(fixture)?;
    if !directory.lexists(&format!("{plan_id}.json"))? {
        return Err("unknown merge plan".into());
    }
    // A stable lock inode serializes retries of this plan, not unrelated merges.
    // Never unlink it while another process could hold or acquire the lock.
    let fd = openat(
        directory.fd(),
        format!(".{plan_id}.lock").as_str(),
        OFlags::RDWR | OFlags::CREATE | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::from_raw_mode(0o600),
    )?;
    let file = fs::File::from(fd);
    let info = fstat(&file)?;
    if FileType::from_raw_mode(info.st_mode) != FileType::RegularFile
        || info.st_uid != rustix::process::getuid().as_raw()
        || info.st_nlink != 1
        || info.st_mode & 0o077 != 0
    {
        return Err("merge plan lock is unsafe".into());
    }
    file.try_lock()
        .map_err(|_| "another apply of this merge plan is in progress")?;
    Ok(file)
}

fn load_plan(fixture: &Fixture<'_>, plan_id: &str) -> Result<serde_json::Value, Failure> {
    validate_plan_id(plan_id)?;
    let directory = plan_directory(fixture)?;
    let bytes = directory
        .read_file(&format!("{plan_id}.json"), MAX_MERGE_PLAN_BYTES)
        .map_err(|_| "unknown merge plan")?;
    crate::parse_unique_json(&bytes).map_err(|_| "merge plan is unreadable or malformed".into())
}

fn save_plan(
    fixture: &Fixture<'_>,
    plan_id: &str,
    plan: &serde_json::Value,
) -> Result<(), Failure> {
    validate_plan_id(plan_id)?;
    let directory = plan_directory(fixture)?;
    let destination = format!("{plan_id}.json");
    let temporary = format!(".{plan_id}.{}.tmp", Uuid::new_v4().simple());
    let fd = openat(
        directory.fd(),
        temporary.as_str(),
        OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::from_raw_mode(0o600),
    )?;
    let mut file = fs::File::from(fd);
    let result = (|| -> Result<(), Failure> {
        // Bound escape expansion during serialization, not after allocating
        // the complete JSON document. Buffer writes to avoid per-token syscalls.
        {
            let mut output = std::io::BufWriter::new(&mut file);
            crate::write_json_bounded(&mut output, plan, MAX_MERGE_PLAN_BYTES as usize).map_err(
                |error| -> Failure {
                    if error.io_error_kind() == Some(std::io::ErrorKind::FileTooLarge) {
                        "merge plan exceeds fixture size limit".into()
                    } else {
                        error.into()
                    }
                },
            )?;
            output.flush()?;
        }
        file.sync_all()?;
        renameat(
            directory.fd(),
            temporary.as_str(),
            directory.fd(),
            destination.as_str(),
        )?;
        fsync(directory.fd())?;
        Ok(())
    })();
    if result.is_err() {
        let _ = unlinkat(directory.fd(), temporary.as_str(), AtFlags::empty());
    }
    result
}

fn existing_merge_result(
    target: &Repo,
    reference: &str,
    prepared_commit: Option<&str>,
) -> Result<Option<String>, Failure> {
    let current = git_run(
        &target.root,
        &target.gitdir,
        &["rev-parse", "--verify", "--quiet", reference],
    )?;
    if current.returncode == 1 && current.stdout.trim().is_empty() {
        return Ok(None);
    }
    if current.returncode != 0 {
        return Err(format!(
            "could not inspect merge result ref: {}",
            current.stderr.trim()
        )
        .into());
    }

    let commit = sha(&current.stdout)?;
    if prepared_commit == Some(commit.as_str()) {
        return Ok(Some(commit));
    }
    Err("merge result branch already exists and does not match this plan".into())
}

fn finish_merge_apply(
    fixture: &Fixture<'_>,
    plan_id: &str,
    mut plan: serde_json::Value,
    branch: &str,
    commit: &str,
    status: &str,
) -> Result<Payload, Failure> {
    let receipt = serde_json::json!({
        "status": "created",
        "branch": branch,
        "commit_sha": commit
    });
    plan["status"] = serde_json::json!("applied");
    plan["receipt"] = receipt.clone();
    save_plan(fixture, plan_id, &plan)?;
    Payload::object(serde_json::json!({
        "plan_id": plan_id,
        "status": status,
        "receipt": receipt
    }))
}

fn parse_merge_tree(returncode: i32, stdout: &str) -> Result<(String, Vec<String>), Failure> {
    let Some(records) = stdout.strip_suffix('\0') else {
        return Err("Git merge-tree failed or returned incomplete output".into());
    };
    if !matches!(returncode, 0 | 1) {
        return Err("Git merge-tree failed or returned incomplete output".into());
    }
    let mut records = records.split('\0');
    let tree = sha(records
        .next()
        .ok_or("Git merge-tree did not return an object ID")?)?;
    let conflicts = records
        .map(|path| {
            if path.is_empty() {
                Err("Git merge-tree returned an empty conflict path".into())
            } else {
                Ok(path.to_owned())
            }
        })
        .collect::<Result<Vec<_>, Failure>>()?;
    if conflicts.is_empty() != (returncode == 0) {
        return Err("Git merge-tree returned inconsistent conflict evidence".into());
    }
    Ok((tree, conflicts))
}

fn resolve_conflict_paths(
    tree: &str,
    conflicts: &[String],
    side: &str,
    mut checked: impl FnMut(&[&str]) -> Result<String, Failure>,
) -> Result<String, Failure> {
    checked(&["read-tree", tree])?;
    let source = format!("--source={side}");
    // The bounded runner closes stdin. Pass exact paths as literal argv,
    // after "--", and fail on any restore error rather than claiming success.
    let mut args = vec!["--literal-pathspecs", "restore", "--staged", &source, "--"];
    args.extend(conflicts.iter().map(String::as_str));
    checked(&args)?;
    sha(&checked(&["write-tree"])?)
}

struct ComputedMerge {
    tree: String,
    merge_base: Option<String>,
    conflicts: Vec<String>,
    resolved: Vec<String>,
}

fn compute_merge(
    scratch: &Scratch,
    target: &Repo,
    source: &Repo,
    request: &MergePreviewRequest,
    heads: (&str, &str),
    destination: Option<&str>,
) -> Result<ComputedMerge, Failure> {
    let (target_head, source_head) = heads;
    fetch_pair(
        scratch,
        target,
        &request.target_branch,
        source,
        &request.source_branch,
    )?;
    let target_ref = format!("refs/remotes/target/{}", request.target_branch);
    let source_ref = format!("refs/remotes/source/{}", request.source_branch);
    for (reference, expected) in [(&target_ref, target_head), (&source_ref, source_head)] {
        let fetched = sha(&scratch_checked(
            &scratch.path,
            &scratch.gitdir,
            &["rev-parse", reference],
        )?)?;
        if fetched != expected {
            return Err("fetched Git refs changed during merge preparation".into());
        }
    }
    let merge_base = merge_base(scratch, &target_ref, &source_ref)?;
    let mut merge_ref = source_ref.clone();
    if let Some(dest) = destination {
        scratch_checked(
            &scratch.path,
            &scratch.gitdir,
            &[
                "read-tree",
                format!("--prefix={dest}/").as_str(),
                &source_ref,
            ],
        )?;
        let tree = scratch_checked(&scratch.path, &scratch.gitdir, &["write-tree"])?;
        merge_ref = scratch_checked(
            &scratch.path,
            &scratch.gitdir,
            &[
                "-c",
                "user.name=MCP Lab",
                "-c",
                "user.email=mcp-lab@localhost",
                "commit-tree",
                tree.trim(),
                "-p",
                source_head,
                "-m",
                format!("MCP Lab: place {} under {dest}", request.source_branch).as_str(),
            ],
        )?
        .trim()
        .to_owned();
    }
    let mut arguments: Vec<&str> = vec![
        "merge-tree",
        "--write-tree",
        "--name-only",
        "--no-messages",
        "-z",
    ];
    if merge_base.is_none() {
        arguments.push("--allow-unrelated-histories");
    }
    arguments.extend([target_ref.as_str(), merge_ref.as_str()]);
    let result = scratch_run_utf8(&scratch.path, &scratch.gitdir, &arguments)?;
    let (mut tree, mut conflicts) = parse_merge_tree(result.returncode, &result.stdout)?;
    let mut resolved = Vec::new();
    if !conflicts.is_empty() && matches!(request.strategy.as_str(), "target" | "source") {
        let side = if request.strategy == "target" {
            target_ref.as_str()
        } else {
            merge_ref.as_str()
        };
        tree = resolve_conflict_paths(&tree, &conflicts, side, |args| {
            scratch_checked(&scratch.path, &scratch.gitdir, args)
        })?;
        resolved = std::mem::take(&mut conflicts);
    }
    Ok(ComputedMerge {
        tree,
        merge_base,
        conflicts,
        resolved,
    })
}

// Only preview needs a changed-path report. Apply verifies the tree and
// conflicts, so it must not spawn a redundant diff or allocate path strings.
fn merge_changed_files(
    scratch: &Scratch,
    target_head: &str,
    tree: &str,
) -> Result<Vec<String>, Failure> {
    let changed = scratch_run_utf8(
        &scratch.path,
        &scratch.gitdir,
        &["diff", "--name-only", "-z", target_head, tree],
    )?;
    if changed.returncode != 0 || (!changed.stdout.is_empty() && !changed.stdout.ends_with('\0')) {
        return Err("Git merge diff failed or returned incomplete output".into());
    }
    Ok(changed
        .stdout
        .split_terminator('\0')
        .take(MAX_PATHS)
        .map(str::to_owned)
        .collect())
}

pub(super) fn project_git_merge_preview(
    fixture: &Fixture<'_>,
    request: &MergePreviewRequest,
) -> Result<Payload, Failure> {
    fixture.require_writable()?;
    if !matches!(request.strategy.as_str(), "refuse" | "target" | "source") {
        return Err("conflict strategy must be refuse, target or source".into());
    }
    let destination = request
        .destination
        .as_deref()
        .map(|d| d.trim_matches('/').to_owned());
    if let Some(dest) = &destination
        && (dest.is_empty()
            || !dest
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'/' | b'-')))
    {
        return Err("destination must be a plain relative path".into());
    }
    let target = resolve_repo(fixture, &request.target_workspace_id)?;
    let source = resolve_repo(fixture, &request.source_workspace_id)?;
    if request.target_branch != "HEAD" {
        branch_name(&request.target_branch, "target branch")?;
    }
    if request.source_branch != "HEAD" {
        branch_name(&request.source_branch, "source branch")?;
    }
    let target_head = sha(&git_checked(
        &target.root,
        &target.gitdir,
        &["rev-parse", &branch_ref(&request.target_branch)],
    )?)?;
    let source_head = sha(&git_checked(
        &source.root,
        &source.gitdir,
        &["rev-parse", &branch_ref(&request.source_branch)],
    )?)?;
    let scratch = Scratch::new(fixture, &object_format(&target, &source)?)?;
    let ComputedMerge {
        tree,
        merge_base,
        conflicts,
        resolved,
    } = compute_merge(
        &scratch,
        &target,
        &source,
        request,
        (&target_head, &source_head),
        destination.as_deref(),
    )?;
    let changed_files = merge_changed_files(&scratch, &target_head, &tree)?;
    let plan_id = Uuid::new_v4().simple().to_string();
    let created = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let plan = serde_json::json!({
        "plan_id": plan_id,
        "target_workspace_id": target.id,
        "source_workspace_id": source.id,
        "target_root": target.root.display().to_string(),
        "source_root": source.root.display().to_string(),
        "target_branch": request.target_branch,
        "source_branch": request.source_branch,
        "target_head": target_head,
        "source_head": source_head,
        "destination": destination,
        "strategy": request.strategy,
        "branch": request.branch,
        "result_tree": tree,
        "merge_base": merge_base,
        "conflicts": conflicts,
        "resolved": resolved,
        "changed_files": changed_files,
        "status": "previewed",
        "created_at": created,
        "expires_at": created + PLAN_TTL_SECONDS,
    });
    save_plan(fixture, &plan_id, &plan)?;
    Payload::object(serde_json::json!({"plan": plan, "plan_id": plan_id}))
}

// A preview containing conflicts is evidence for review, not permission
// to publish a tree containing Git's conflict-marker blobs.
fn require_resolved_merge(plan: &serde_json::Value) -> Result<(), Failure> {
    let conflicts = plan
        .get("conflicts")
        .and_then(serde_json::Value::as_array)
        .ok_or("malformed merge conflict evidence")?;
    if !conflicts.is_empty() {
        return Err("merge plan contains unresolved conflicts".into());
    }
    Ok(())
}

fn require_plan_repository(
    plan: &serde_json::Value,
    id_key: &str,
    root_key: &str,
    id: &str,
    root: &Path,
) -> Result<(), Failure> {
    if plan.get(id_key).and_then(serde_json::Value::as_str) != Some(id)
        || plan.get(root_key).and_then(serde_json::Value::as_str) != root.to_str()
        || root.to_str().is_none()
    {
        return Err("merge workspace binding changed since preview; create a new preview".into());
    }
    Ok(())
}

pub(super) fn project_git_merge_apply(
    fixture: &Fixture<'_>,
    plan_id: &str,
    confirmed: bool,
) -> Result<Payload, Failure> {
    if !confirmed {
        return Err("merge apply requires explicit confirmation".into());
    }
    fixture.require_writable()?;
    let _lock = lock_merge_plan(fixture, plan_id)?;
    let mut plan = load_plan(fixture, plan_id)?;
    if plan.get("plan_id").and_then(|v| v.as_str()) != Some(plan_id) {
        return Err("merge plan identity mismatch".into());
    }
    let status = plan.get("status").and_then(|v| v.as_str()).unwrap_or("");
    let branch = plan
        .get("branch")
        .and_then(|v| v.as_str())
        .map(str::to_owned)
        .unwrap_or_else(|| format!("mcp-lab/merge-{plan_id}"));
    branch_name(&branch, "result branch")?;
    let target = resolve_repo(
        fixture,
        plan.get("target_workspace_id")
            .and_then(|v| v.as_str())
            .ok_or("malformed plan")?,
    )?;
    require_plan_repository(
        &plan,
        "target_workspace_id",
        "target_root",
        &target.id,
        &target.root,
    )?;
    let tree_value = plan
        .get("result_tree")
        .and_then(|v| v.as_str())
        .ok_or("malformed plan")?;
    let tree = sha(tree_value)?;
    let target_head_value = plan
        .get("target_head")
        .and_then(|v| v.as_str())
        .ok_or("malformed plan")?;
    let target_head = sha(target_head_value)?;
    let result_ref = format!("refs/heads/{branch}");

    if status == "applied" {
        let receipt = plan.get("receipt").ok_or("invalid saved merge receipt")?;
        let receipt_branch = receipt
            .get("branch")
            .and_then(|v| v.as_str())
            .ok_or("invalid saved merge receipt")?;
        let commit_value = receipt
            .get("commit_sha")
            .and_then(|v| v.as_str())
            .ok_or("invalid saved merge receipt")?;
        let commit = sha(commit_value)?;
        let current = git_run(
            &target.root,
            &target.gitdir,
            &[
                "show-ref",
                "--verify",
                "--hash",
                format!("refs/heads/{receipt_branch}").as_str(),
            ],
        )?;
        if receipt_branch != branch || current.returncode != 0 || sha(&current.stdout)? != commit {
            return Err(
                "merge result branch is missing or has changed; no branch was written".into(),
            );
        }
        return Payload::object(
            serde_json::json!({"plan_id": plan_id, "status": "existing", "receipt": receipt}),
        );
    }
    if status != "previewed" {
        return Err("merge plan is not applicable".into());
    }
    require_resolved_merge(&plan)?;

    let expires = plan
        .get("expires_at")
        .and_then(|v| v.as_i64())
        .ok_or("malformed plan")?;
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let prepared = plan
        .get("prepared_commit")
        .map(|v| sha(v.as_str().ok_or("invalid prepared merge commit")?))
        .transpose()?;
    // Only the exact durably prepared commit may recover a published ref.
    // Recovery of an already-published ref is safe even after preview expiry.
    if let Some(commit) = existing_merge_result(&target, &result_ref, prepared.as_deref())? {
        return finish_merge_apply(fixture, plan_id, plan, &branch, &commit, "recovered");
    }
    if now > expires {
        return Err("merge plan has expired".into());
    }

    let target_branch = plan
        .get("target_branch")
        .and_then(|v| v.as_str())
        .ok_or("malformed plan")?;
    if target_branch != "HEAD" {
        branch_name(target_branch, "target branch")?;
    }
    let current_target = sha(&git_checked(
        &target.root,
        &target.gitdir,
        &["rev-parse", &branch_ref(target_branch)],
    )?)?;
    if current_target != target_head {
        return Err("merge target branch changed since preview; create a new preview".into());
    }

    let source = resolve_repo(
        fixture,
        plan.get("source_workspace_id")
            .and_then(|v| v.as_str())
            .ok_or("malformed plan")?,
    )?;
    require_plan_repository(
        &plan,
        "source_workspace_id",
        "source_root",
        &source.id,
        &source.root,
    )?;
    let source_branch = plan
        .get("source_branch")
        .and_then(|v| v.as_str())
        .ok_or("malformed plan")?;
    if source_branch != "HEAD" {
        branch_name(source_branch, "source branch")?;
    }
    let source_head = sha(plan
        .get("source_head")
        .and_then(|v| v.as_str())
        .ok_or("malformed plan")?)?;
    let current_source = sha(&git_checked(
        &source.root,
        &source.gitdir,
        &["rev-parse", &branch_ref(source_branch)],
    )?)?;
    if current_source != source_head {
        return Err("merge source branch changed since preview; create a new preview".into());
    }

    let request = MergePreviewRequest {
        target_workspace_id: target.id.clone(),
        source_workspace_id: source.id.clone(),
        target_branch: target_branch.to_owned(),
        source_branch: source_branch.to_owned(),
        destination: plan
            .get("destination")
            .and_then(|v| v.as_str())
            .map(str::to_owned),
        strategy: plan
            .get("strategy")
            .and_then(|v| v.as_str())
            .ok_or("malformed plan")?
            .to_owned(),
        branch: Some(branch.clone()),
    };
    if !matches!(request.strategy.as_str(), "refuse" | "target" | "source") {
        return Err("invalid merge strategy in plan".into());
    }
    let scratch = Scratch::new(fixture, &object_format(&target, &source)?)?;
    let computed = compute_merge(
        &scratch,
        &target,
        &source,
        &request,
        (&target_head, &source_head),
        request.destination.as_deref(),
    )?;
    if computed.tree != tree || !computed.conflicts.is_empty() {
        return Err("merge result changed since preview; create a new preview".into());
    }
    let commit = sha(&scratch_checked(
        &scratch.path,
        &scratch.gitdir,
        &[
            "-c",
            "user.name=MCP Lab",
            "-c",
            "user.email=mcp-lab@localhost",
            "commit-tree",
            &tree,
            "-p",
            &target_head,
            "-m",
            "MCP Lab: merge",
            "-m",
            &format!("MCP-Lab-Plan: {plan_id}"),
        ],
    )?)?;
    // Import the exact commit and its reachable objects, not a branch or
    // FETCH_HEAD. The only visible ref is published by the CAS below.
    fetch_objects(Path::new("/tmp"), &target.gitdir, &scratch.gitdir, &commit)?;
    // Persist the exact intent before publishing the ref. A crash before
    // this write cannot leave a published result; a crash after CAS can recover.
    plan["prepared_commit"] = serde_json::json!(commit);
    save_plan(fixture, plan_id, &plan)?;
    // The all-zero old value makes creation conditional on the result ref
    // still being absent. A concurrent publisher can never be overwritten.
    let absent = "0".repeat(target_head.len());
    if let Err(error) = git_write_checked(
        &target.gitdir,
        &["update-ref", &result_ref, &commit, &absent],
    ) {
        if let Some(recovered) = existing_merge_result(&target, &result_ref, Some(&commit))? {
            return finish_merge_apply(fixture, plan_id, plan, &branch, &recovered, "recovered");
        }
        return Err(error);
    }

    fixture_crash("merge-after-ref");
    finish_merge_apply(fixture, plan_id, plan, &branch, &commit, "created")
}

struct CatalogTarget {
    path: PathBuf,
    parent: Directory,
    leaf: String,
}

fn catalog_import_lock(parent: &Directory) -> Result<std::fs::File, Failure> {
    let fd = openat(
        parent.fd(),
        ".mcp-import.lock",
        OFlags::RDWR | OFlags::CREATE | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::from_raw_mode(0o600),
    )?;
    let file = std::fs::File::from(fd);
    let info = fstat(&file)?;
    if FileType::from_raw_mode(info.st_mode) != FileType::RegularFile
        || info.st_uid != rustix::process::getuid().as_raw()
        || info.st_nlink != 1
        || info.st_mode & 0o077 != 0
    {
        return Err("project import lock is unsafe".into());
    }
    file.try_lock()
        .map_err(|_| "another project import is in progress")?;
    Ok(file)
}

// The catalog parent is already pinned and owner-checked. Resolve cleanup
// relative to that live descriptor, never through a replaceable catalog path.
fn cleanup_import(parent: &Directory, name: &str) -> Result<(), Failure> {
    if !parent.lexists(name)? {
        return Ok(());
    }
    let fd = crate::store_migration::pin(parent.fd(), Path::new(name))?;
    if FileType::from_raw_mode(fstat(&fd)?.st_mode) != FileType::Directory {
        unlinkat(parent.fd(), name, AtFlags::empty())?;
        fsync(parent.closed_subdir(Path::new("."))?.fd())?;
        return Ok(());
    }
    crate::store_migration::remove_pinned_tree(parent, name, &fd)
}
fn dir_identity(dir: &Directory) -> Result<serde_json::Value, Failure> {
    let info = fstat(dir.fd())?;
    Ok(serde_json::json!([info.st_dev, info.st_ino]))
}
fn cleanup_stale_imports(parent: &Directory) -> Result<(), Failure> {
    for entry in parent.entries()? {
        let entry = entry?;
        let file_name = entry.file_name();
        let Ok(name) = file_name.to_str() else {
            continue;
        };
        let Some(suffix) = name.strip_prefix(".mcp-import-") else {
            continue;
        };
        if suffix.len() != 32
            || !suffix
                .bytes()
                .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
        {
            continue;
        }
        cleanup_import(parent, name)?;
    }
    Ok(())
}

fn rename_noreplace(
    from_parent: &Directory,
    from_leaf: &str,
    to_parent: &Directory,
    to_leaf: &str,
) -> Result<(), Failure> {
    match renameat_with(
        from_parent.fd(),
        from_leaf,
        to_parent.fd(),
        to_leaf,
        RenameFlags::NOREPLACE,
    ) {
        Ok(()) => Ok(()),
        Err(error) if error == Errno::EXIST => Err("rename destination already exists".into()),
        Err(error) => Err(error.into()),
    }
}

struct ImportStaging<'a> {
    parent: &'a Directory,
    final_leaf: String,
    staging_leaf: String,
    published: bool,
    committed: bool,
}

impl<'a> ImportStaging<'a> {
    fn new(parent: &'a Directory, final_leaf: &str, staging_leaf: String) -> Self {
        Self {
            parent,
            final_leaf: final_leaf.to_owned(),
            staging_leaf,
            published: false,
            committed: false,
        }
    }

    fn rollback(&mut self) -> Result<(), Failure> {
        if self.committed {
            return Ok(());
        }
        if self.published {
            rename_noreplace(
                self.parent,
                self.final_leaf.as_str(),
                self.parent,
                self.staging_leaf.as_str(),
            )?;
            self.published = false;
        }
        cleanup_import(self.parent, &self.staging_leaf)?;
        self.committed = true;
        Ok(())
    }

    fn commit(&mut self) {
        self.committed = true;
    }
}

impl Drop for ImportStaging<'_> {
    fn drop(&mut self) {
        let _ = self.rollback();
    }
}

// Catalog paths are deliberately shallow and descriptor-relative. A lexical
// prefix check alone accepts ".." components and follows symlinked parents.
fn catalog_target(
    fixture: &Fixture<'_>,
    destination: &str,
    create_parents: bool,
) -> Result<CatalogTarget, Failure> {
    let catalog_path = fixture.catalog_base()?;
    let catalog_dir = fixture.catalog_directory()?;
    let requested = Path::new(destination);
    let target = if requested.is_absolute() {
        requested.to_path_buf()
    } else {
        catalog_path.join(requested)
    };
    let target = PathBuf::from(checked_path(
        target
            .to_str()
            .ok_or("destination is not UTF-8")?
            .to_owned(),
    )?);
    let relative = target
        .strip_prefix(&catalog_path)
        .map_err(|_| "destination must be inside the project catalog")?;
    let mut parts = Vec::new();
    for component in relative.components() {
        let Component::Normal(segment) = component else {
            return Err("destination must be a canonical path in the project catalog".into());
        };
        let segment = segment.to_str().ok_or("destination is not UTF-8")?;
        if segment.starts_with('.') {
            return Err("destination must not contain hidden path segments".into());
        }
        parts.push(segment.to_owned());
    }
    if !(1..=2).contains(&parts.len()) {
        return Err("destination must contain one or two catalog path segments".into());
    }
    let leaf = parts.pop().ok_or("destination must name a project")?;
    let mut parent = catalog_dir;
    for segment in parts {
        let next = match parent.closed_subdir(Path::new(&segment)) {
            Ok(next) => next,
            Err(error) if error.downcast_ref::<Errno>() == Some(&Errno::NOENT) => {
                if !create_parents {
                    return Err(error);
                }
                match mkdirat(parent.fd(), segment.as_str(), Mode::from_raw_mode(0o700)) {
                    Ok(()) | Err(Errno::EXIST) => {}
                    Err(error) => return Err(error.into()),
                }
                parent.closed_subdir(Path::new(&segment))?
            }
            Err(error) => return Err(error),
        };
        parent = next;
    }
    Ok(CatalogTarget {
        path: target,
        parent,
        leaf,
    })
}

fn optional_closed_subdir(parent: &Directory, name: &str) -> Result<Option<Directory>, Failure> {
    match parent.closed_subdir(Path::new(name)) {
        Ok(directory) => Ok(Some(directory)),
        Err(error) if error.downcast_ref::<Errno>() == Some(&Errno::NOENT) => Ok(None),
        Err(error) if error.downcast_ref::<Errno>() == Some(&Errno::NOTDIR) => Ok(None),
        Err(error) => Err(error),
    }
}

fn git_checked_worktree(
    path: &Path,
    gitdir: &Directory,
    worktree: &Directory,
    arguments: &[&str],
) -> Result<String, Failure> {
    let mut command = fixture_git_command(path, gitdir, Some(worktree))?;
    command.args(arguments);
    let descriptors = [gitdir.fd(), worktree.fd()];
    let result = bounded(&mut command, &descriptors, GIT_TIMEOUT, GIT_OUTPUT)
        .map_err(|_| "bounded fixture Git operation failed")?;
    if result.returncode != 0 {
        let detail = if result.stderr.is_empty() {
            &result.stdout
        } else {
            &result.stderr
        };
        return Err(format!(
            "Git {} failed: {}",
            arguments.first().copied().unwrap_or("op"),
            detail.trim()
        )
        .into());
    }
    Ok(result.stdout)
}

#[derive(Deserialize)]
pub(super) struct ImportRequest {
    name: String,
    source: String,
    destination: Option<String>,
    branch: Option<String>,
    confirmed: bool,
}

pub(super) fn project_import(
    fixture: &Fixture<'_>,
    request: &ImportRequest,
) -> Result<Payload, Failure> {
    if !request.confirmed {
        return Err("project import requires explicit confirmation".into());
    }
    fixture.require_writable()?;
    let (display, name_key) = name(&request.name).map_err(|error| error.0)?;
    let source_path = PathBuf::from(checked_path(request.source.clone())?);
    let source_root = if let Some((base, dir)) = fixture.live_source_base() {
        dir.closed_subdir(source_path.strip_prefix(base)?)?
    } else {
        let source_scope = fixture
            .path()
            .parent()
            .ok_or("import fixture has no parent")?;
        let source_fixture = Fixture::open_disposable(source_scope, false)?;
        source_fixture
            .root()
            .closed_subdir(source_path.strip_prefix(source_scope)?)?
    };
    let source_git = source_root.closed_subdir(Path::new(".git"))?;
    let source_commit = sha(git_checked(
        &source_path,
        &source_git,
        &["rev-list", "--max-parents=0", "HEAD"],
    )?
    .split_whitespace()
    .next()
    .ok_or("import source has no history")?)?;
    let requested_destination = request.destination.as_deref().unwrap_or(&display);
    let target = catalog_target(fixture, requested_destination, true)?;
    let parent_path = target
        .path
        .parent()
        .ok_or("import destination has no parent")?;
    let _catalog_lock = catalog_import_lock(&target.parent)?;
    let _move_lock = migration_lock(fixture)?;
    let journal = format!(
        "import-{}.pending",
        sha256_hex(target.path.as_os_str().as_encoded_bytes())
    );
    let pending = read_intent(fixture.root(), &journal)?;
    if let Some(record) = &pending {
        if record["source"] != request.source
            || record["commit"] != source_commit
            || record["name"] != display
            || record["target"] != serde_json::to_value(&target.path)?
        {
            return Err("pending import request changed".into());
        }
        if target.parent.lexists(&target.leaf)? {
            let existing = target.parent.closed_subdir(Path::new(&target.leaf))?;
            if record["identity"] != dir_identity(&existing)? {
                return Err("pending import destination changed".into());
            }
        } else {
            clear_intent(fixture.root(), &journal)?;
        }
    }
    cleanup_stale_imports(&target.parent)?;
    let mut staging_guard = None;
    let (result, imported_gitdir) = if target.parent.lexists(&target.leaf)? {
        let target_dir = target.parent.closed_subdir(Path::new(&target.leaf))?;
        let gitdir = optional_closed_subdir(&target_dir, ".git")?
            .ok_or("import destination exists and is not a Git repository")?;
        let root_commit = git_checked_worktree(
            &target.path,
            &gitdir,
            &target_dir,
            &["rev-list", "--max-parents=0", "HEAD"],
        )?
        .split_whitespace()
        .next()
        .map(str::to_owned);
        if root_commit.as_deref() != Some(source_commit.as_str()) {
            return Err("import destination already holds a different repository".into());
        }
        (serde_json::json!({"status": "existing"}), gitdir)
    } else {
        let staging_leaf = format!(".mcp-import-{}", Uuid::new_v4().simple());
        let staging_path = parent_path.join(&staging_leaf);
        let mut arguments: Vec<&str> = vec![
            "clone",
            "--no-single-branch",
            "--no-local",
            "--no-recurse-submodules",
            "--template=",
            "--upload-pack=/usr/bin/git-upload-pack",
        ];
        if let Some(branch) = &request.branch {
            branch_name(branch, "branch")?;
            arguments.extend(["--branch", branch]);
        }
        arguments.extend(["--", &request.source, "."]);
        mkdirat(
            target.parent.fd(),
            staging_leaf.as_str(),
            Mode::from_raw_mode(0o700),
        )?;
        let mut guard = ImportStaging::new(&target.parent, &target.leaf, staging_leaf.clone());
        let staging_dir = target.parent.closed_subdir(Path::new(&staging_leaf))?;
        let staging_fd = staging_dir.fd().as_raw_fd().to_string();
        let mut command = Command::new("/usr/bin/bwrap");
        let (loader, libs) = git_libraries()?;
        let loader_path = loader.display().to_string();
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
            "--bind-fd",
            staging_fd.as_str(),
            "/destination",
            "--ro-bind",
            "/usr/bin/git",
            "/usr/bin/git",
            "--ro-bind",
            loader_path.as_str(),
            "/lib64/ld-linux-x86-64.so.2",
            "--chdir",
            "/destination",
        ]);
        bind_local_git_source(&mut command, &source_git, &source_path.join(".git"));
        for source in &libs {
            let lib_name = source
                .file_name()
                .and_then(|n| n.to_str())
                .ok_or("invalid Git library name")?;
            command
                .arg("--ro-bind")
                .arg(source)
                .arg(format!("/libs/{lib_name}"));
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
        command
            .args([
                "--",
                "/usr/bin/git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.attributesFile=/dev/null",
            ])
            .args(arguments);
        let destination_fds = [staging_dir.fd(), source_git.fd()];
        let output = bounded(&mut command, &destination_fds, GIT_TIMEOUT, GIT_OUTPUT)
            .map_err(|_| Failure::from("bounded Git clone failed"))?;
        if output.returncode != 0 {
            return Err(format!("Git clone failed: {}", output.stderr.trim()).into());
        }
        let current_staging = target.parent.closed_subdir(Path::new(&staging_leaf))?;
        if !current_staging.same_directory(&staging_dir)? {
            return Err("import staging directory changed identity".into());
        }
        let staging_gitdir = staging_dir.closed_subdir(Path::new(".git"))?;
        let root_commit = sha(git_checked_worktree(
            &staging_path,
            &staging_gitdir,
            &staging_dir,
            &["rev-list", "--max-parents=0", "HEAD"],
        )?
        .split_whitespace()
        .next()
        .ok_or("imported repository lost its history")?)?;
        if root_commit != source_commit {
            return Err("imported history does not match the source repository".into());
        }
        write_intent(
            fixture.root(),
            &journal,
            serde_json::json!({"source":request.source,"commit":source_commit,"target":target.path,"name":display,"identity":dir_identity(&staging_dir)?}),
        )?;
        rename_noreplace(
            &target.parent,
            staging_leaf.as_str(),
            &target.parent,
            target.leaf.as_str(),
        )?;
        guard.published = true;
        fsync(target.parent.closed_subdir(Path::new("."))?.fd())?;
        fixture_crash("import-after-rename");
        let target_dir = target.parent.closed_subdir(Path::new(&target.leaf))?;
        let gitdir = target_dir.closed_subdir(Path::new(".git"))?;
        if !gitdir.same_directory(&staging_gitdir)? {
            return Err("published import changed identity".into());
        }
        staging_guard = Some(guard);
        (
            serde_json::json!({
                "status": "imported",
                "root_commit": root_commit,
                "source": request.source
            }),
            gitdir,
        )
    };
    let verified_parent = catalog_target(fixture, requested_destination, false)?;
    if !verified_parent.parent.same_directory(&target.parent)? {
        return Err("import destination changed during operation".into());
    }
    let verified_target = target.parent.closed_subdir(Path::new(&target.leaf))?;
    let verified_gitdir = verified_target.closed_subdir(Path::new(".git"))?;
    if !verified_gitdir.same_directory(&imported_gitdir)? {
        return Err("import destination changed during operation".into());
    }
    let path = target
        .path
        .to_str()
        .ok_or("import destination is not UTF-8")?;
    let project = match attach_pinned(
        fixture,
        path,
        &display,
        &name_key,
        &verified_target,
        &verified_gitdir,
    ) {
        Ok(project) => project,
        Err(error) => {
            if let Some(guard) = staging_guard.as_mut()
                && let Err(rollback_error) = guard.rollback()
            {
                return Err(format!(
                    "project import registration failed ({error}); filesystem rollback failed ({rollback_error})"
                )
                .into());
            }
            return Err(error);
        }
    };
    if let Some(guard) = staging_guard.as_mut() {
        guard.commit();
    }
    if fixture.root().lexists(&journal)? {
        clear_intent(fixture.root(), &journal)?;
    }
    let mut result = result.as_object().cloned().unwrap_or_default();
    result.insert(
        "workspace_id".into(),
        serde_json::json!(project.workspace_id),
    );
    result.insert(
        "path".into(),
        serde_json::json!(target.path.display().to_string()),
    );
    Payload::object(result)
}
struct MoveRollback<'a> {
    source_parent: &'a Directory,
    source_leaf: String,
    target_parent: &'a Directory,
    target_leaf: String,
    moved: bool,
    committed: bool,
}

impl<'a> MoveRollback<'a> {
    fn new(
        source_parent: &'a Directory,
        source_leaf: &str,
        target_parent: &'a Directory,
        target_leaf: &str,
    ) -> Self {
        Self {
            source_parent,
            source_leaf: source_leaf.to_owned(),
            target_parent,
            target_leaf: target_leaf.to_owned(),
            moved: false,
            committed: false,
        }
    }

    fn rollback(&mut self) -> Result<(), Failure> {
        if self.committed {
            return Ok(());
        }
        if self.moved {
            rename_noreplace(
                self.target_parent,
                self.target_leaf.as_str(),
                self.source_parent,
                self.source_leaf.as_str(),
            )?;
            self.moved = false;
        }
        self.committed = true;
        Ok(())
    }

    fn commit(&mut self) {
        self.committed = true;
    }
}

impl Drop for MoveRollback<'_> {
    fn drop(&mut self) {
        let _ = self.rollback();
    }
}

#[derive(Deserialize)]
pub(super) struct MoveRequest {
    workspace_id: String,
    destination: String,
    confirmed: bool,
}

pub(super) fn project_move(
    fixture: &Fixture<'_>,
    request: &MoveRequest,
) -> Result<Payload, Failure> {
    if !request.confirmed {
        return Err("project move requires explicit confirmation".into());
    }
    fixture.require_writable()?;
    check_workspace_id(&request.workspace_id)?;
    let _move_lock = migration_lock(fixture)?;
    let target = catalog_target(fixture, &request.destination, true)?;
    let _target_lock = std::fs::File::from(openat(
        target.parent.fd(),
        ".",
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
    )?);
    _target_lock.try_lock()?;
    let journal = format!("move-{}.pending", request.workspace_id);
    if let Some(intent) = read_intent(fixture.root(), &journal)? {
        let registered: String = fixture.database()?.query_row(
            "SELECT root_path FROM workspaces WHERE id=?1",
            [&request.workspace_id],
            |row| row.get(0),
        )?;
        let source = intent["source"].as_str().ok_or("missing move source")?;
        if intent["target"] != serde_json::to_value(&target.path)?
            || intent["workspace"] != request.workspace_id
        {
            return Err("pending move request changed".into());
        }
        let original = catalog_target(fixture, source, false)?;
        if target.parent.lexists(&target.leaf)? {
            let dir = target.parent.closed_subdir(Path::new(&target.leaf))?;
            if dir_identity(&dir)? != intent["identity"]
                || original.parent.lexists(&original.leaf)?
            {
                return Err("pending move destination changed".into());
            }
            let git = dir.closed_subdir(Path::new(".git"))?;
            let head = sha(&git_checked_worktree(
                &target.path,
                &git,
                &dir,
                &["rev-parse", "HEAD"],
            )?)?;
            if intent["head"] != head {
                return Err("pending move HEAD changed".into());
            }
            if Path::new(&registered) == target.path {
                let root = sha(git_checked_worktree(
                    &target.path,
                    &git,
                    &dir,
                    &["rev-list", "--max-parents=0", "HEAD"],
                )?
                .split_whitespace()
                .next()
                .ok_or("missing Git root")?)?;
                clear_intent(fixture.root(), &journal)?;
                return Payload::object(
                    serde_json::json!({"status":"moved","workspace_id":request.workspace_id,"path":registered,"root_commit":root}),
                );
            }
            if registered != source {
                return Err("pending move registration changed".into());
            }
            rename_noreplace(
                &target.parent,
                &target.leaf,
                &original.parent,
                &original.leaf,
            )?;
            fsync(target.parent.closed_subdir(Path::new("."))?.fd())?;
            fsync(original.parent.closed_subdir(Path::new("."))?.fd())?;
        }
        if registered != source
            || dir_identity(&original.parent.closed_subdir(Path::new(&original.leaf))?)?
                != intent["identity"]
        {
            return Err("pending move source changed".into());
        }
        clear_intent(fixture.root(), &journal)?;
    }
    let repo = resolve_repo(fixture, &request.workspace_id)?;
    if target.parent.lexists(&target.leaf)? || target.path.starts_with(&repo.root) {
        return Err("move destination exists or is within the source".into());
    }
    let catalog_path = fixture.catalog_base()?;
    if target.path.parent() != Some(catalog_path.as_path()) && target.parent.lexists(".git")? {
        return Err("destination cannot be nested inside a Git project".into());
    }

    let source_parent_path = repo
        .root
        .parent()
        .ok_or("registered repository has no parent")?;
    let source_relative = source_parent_path
        .strip_prefix(&catalog_path)
        .map_err(|_| "registered repository is outside the project catalog")?;
    let source_parent =
        if source_relative.as_os_str().is_empty() || source_relative == Path::new(".") {
            fixture.catalog_directory()?
        } else {
            fixture
                .catalog_directory()?
                .closed_subdir(source_relative)?
        };
    let source_leaf = repo
        .root
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or("registered repository name is not UTF-8")?;
    let source_dir = source_parent.closed_subdir(Path::new(source_leaf))?;
    let source_gitdir = source_dir.closed_subdir(Path::new(".git"))?;
    if !source_gitdir.same_directory(&repo.gitdir)? {
        return Err("registered repository changed during move".into());
    }
    let head = sha(&git_checked_worktree(
        &repo.root,
        &source_gitdir,
        &source_dir,
        &["rev-parse", "HEAD"],
    )?)?;

    let mut guard = MoveRollback::new(&source_parent, source_leaf, &target.parent, &target.leaf);
    let moved_root_commit = fixture.write(|tx| {
        // Never split a parent workspace from a nested registered workspace,
        // or move a repository into/through another registered workspace.
        let mut statement = tx.prepare_cached("SELECT root_path FROM workspaces WHERE id <> ?1")?;
        let mut rows = statement.query([repo.id.as_str()])?;
        while let Some(row) = rows.next()? {
            let other_root: String = row.get(0)?;
            let other = Path::new(&other_root);
            if other.starts_with(&repo.root) || repo.root.starts_with(other) {
                return Err(
                    "cannot move a workspace that overlaps another registered workspace".into(),
                );
            }
            if other.starts_with(&target.path) || target.path.starts_with(other) {
                return Err("move destination overlaps another registered workspace".into());
            }
        }

        // Linked worktrees share the common Git directory and must be detached
        // or removed before the main worktree can be relocated.
        if repo.gitdir.lexists("worktrees")? {
            let worktrees = repo.gitdir.closed_subdir(Path::new("worktrees"))?;
            let mut entries = worktrees.entries()?;
            if entries.next().transpose()?.is_some() {
                return Err("repository has linked worktrees and cannot be moved".into());
            }
        }

        write_intent(
            fixture.root(),
            &journal,
            serde_json::json!({
                "workspace": repo.id, "source": repo.root, "target": target.path,
                "head": head, "identity": dir_identity(&source_dir)?
            }),
        )?;
        rename_noreplace(
            &source_parent,
            source_leaf,
            &target.parent,
            target.leaf.as_str(),
        )?;
        guard.moved = true;
        fsync(source_parent.closed_subdir(Path::new("."))?.fd())?;
        fsync(target.parent.closed_subdir(Path::new("."))?.fd())?;
        fixture_crash("move-after-rename");

        let moved_dir = target.parent.closed_subdir(Path::new(&target.leaf))?;
        let moved_gitdir = moved_dir.closed_subdir(Path::new(".git"))?;
        if !moved_gitdir.same_directory(&repo.gitdir)? {
            return Err("moved repository changed identity".into());
        }
        let moved_head = sha(&git_checked_worktree(
            &target.path,
            &moved_gitdir,
            &moved_dir,
            &["rev-parse", "HEAD"],
        )?)?;
        if moved_head != head {
            return Err("moved repository changed identity".into());
        }
        let root_commit = sha(git_checked_worktree(
            &target.path,
            &moved_gitdir,
            &moved_dir,
            &["rev-list", "--max-parents=0", "HEAD"],
        )?
        .split_whitespace()
        .next()
        .ok_or("moved repository lost its history")?)?;

        let verified_parent = catalog_target(fixture, &request.destination, false)?;
        if !verified_parent.parent.same_directory(&target.parent)? {
            return Err("move destination changed during operation".into());
        }
        let verified_dir = verified_parent
            .parent
            .closed_subdir(Path::new(&verified_parent.leaf))?;
        if !verified_dir.same_directory(&moved_dir)? {
            return Err("move destination changed during operation".into());
        }
        let verified_gitdir = verified_dir.closed_subdir(Path::new(".git"))?;
        if !verified_gitdir.same_directory(&repo.gitdir)? {
            return Err("move destination changed during operation".into());
        }

        let updated = tx.execute(
            "UPDATE workspaces SET root_path = ?1 WHERE id = ?2 AND root_path = ?3",
            params![
                target.path.display().to_string(),
                repo.id,
                repo.root.display().to_string()
            ],
        )?;
        if updated != 1 {
            return Err("workspace registration changed".into());
        }
        tx.execute(
            "INSERT INTO workspace_bindings (workspace_id, git_anchor) VALUES (?1, ?2)
             ON CONFLICT(workspace_id) DO UPDATE SET git_anchor = excluded.git_anchor",
            params![repo.id, head],
        )?;
        Ok(root_commit)
    });
    let root_commit = match moved_root_commit {
        Ok(root_commit) => {
            guard.commit();
            fixture_crash("move-after-commit");
            clear_intent(fixture.root(), &journal)?;
            root_commit
        }
        Err(error) => {
            if let Err(rollback_error) = guard.rollback() {
                return Err(format!(
                    "project move failed ({error}); no-replace rollback failed ({rollback_error}); manual reconciliation required"
                )
                .into());
            }
            return Err(error);
        }
    };
    Payload::object(serde_json::json!({
        "status": "moved",
        "workspace_id": repo.id,
        "path": target.path.display().to_string(),
        "root_commit": root_commit,
    }))
}
// ---------------------------------------------------------------------------
// Workspace repair and store migration tools
// ---------------------------------------------------------------------------

#[derive(Deserialize)]
pub(super) struct RepairPreviewRequest {
    workspace_id: String,
    destination: String,
}

fn repair_plan(
    fixture: &Fixture<'_>,
    workspace_id: &str,
    destination: &str,
) -> Result<(serde_json::Value, PathBuf), Failure> {
    let db = fixture.database()?;
    let row = db
        .query_row(
            "SELECT id, name, root_path, (SELECT remote FROM projects WHERE workspace_id = w.id),
                    (SELECT git_anchor FROM workspace_bindings WHERE workspace_id = w.id)
             FROM workspaces AS w WHERE id = ?1",
            [workspace_id],
            |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, String>(1)?,
                    row.get::<_, String>(2)?,
                    row.get::<_, Option<String>>(3)?,
                    row.get::<_, Option<String>>(4)?,
                ))
            },
        )
        .optional()?
        .ok_or("a registered workspace ID is required")?;
    let (id, name, previous, remote, anchor) = row;
    let previous = PathBuf::from(checked_path(previous.clone())?);
    if previous.exists() || previous.symlink_metadata().is_ok() {
        return Err(
            "registered path still exists; use project move or retain the original separately"
                .into(),
        );
    }
    let target = catalog_target(fixture, destination, false)?;
    let target_dir = target.parent.closed_subdir(Path::new(&target.leaf))?;
    let verified_parent = catalog_target(fixture, destination, false)?;
    if !verified_parent.parent.same_directory(&target.parent)? {
        return Err("repair target changed during operation".into());
    }
    let verified_dir = verified_parent
        .parent
        .closed_subdir(Path::new(&verified_parent.leaf))?;
    if !verified_dir.same_directory(&target_dir)? {
        return Err("repair target changed during operation".into());
    }
    let gitdir = target_dir.closed_subdir(Path::new(".git"))?;
    let head = sha(&git_checked_worktree(
        &target.path,
        &gitdir,
        &target_dir,
        &["rev-parse", "HEAD"],
    )?)
    .map_err(|_| "repair target has no HEAD")?;
    let mut evidence = "unverified";
    if remote.as_deref().is_some_and(|r| !r.is_empty()) {
        evidence = "remote";
    }
    let anchor = anchor.filter(|a| !a.is_empty() && git_oid(a));
    if anchor.is_some() {
        evidence = if evidence == "remote" {
            "commit+remote"
        } else {
            "commit"
        };
    }
    let plan = serde_json::json!({
        "workspace_id": id,
        "name": name,
        "previous_path": previous.display().to_string(),
        "path": target.path.display().to_string(),
        "head": head,
        "recorded_commit": anchor,
        "repository": remote,
        "evidence": evidence,
        "specs": "missing",
        "beads": "missing",
    });
    let info = rustix::fs::fstat(target_dir.fd())?;
    let signature = canonical_json(&serde_json::json!([plan, info.st_dev, info.st_ino, remote]));
    let mut plan = plan.as_object().cloned().unwrap();
    plan.insert(
        "preview_sha256".into(),
        serde_json::json!(sha256_hex(signature.as_bytes())),
    );
    Ok((serde_json::Value::Object(plan), target.path))
}

pub(super) fn workspace_repair_preview(
    fixture: &Fixture<'_>,
    request: &RepairPreviewRequest,
) -> Result<Payload, Failure> {
    let (plan, _) = repair_plan(fixture, &request.workspace_id, &request.destination)?;
    Payload::object(plan)
}

#[derive(Deserialize)]
pub(super) struct RepairRequest {
    workspace_id: String,
    destination: String,
    preview_sha256: String,
    confirmed: bool,
    allow_unverified: bool,
}

pub(super) fn workspace_repair(
    fixture: &Fixture<'_>,
    request: &RepairRequest,
) -> Result<Payload, Failure> {
    if !request.confirmed {
        return Err("workspace repair requires explicit confirmation".into());
    }
    let (plan, target) = repair_plan(fixture, &request.workspace_id, &request.destination)?;
    let digest = plan
        .get("preview_sha256")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    if digest != request.preview_sha256 {
        return Err("stale repair preview; preview the current binding again".into());
    }
    let evidence = plan.get("evidence").and_then(|v| v.as_str()).unwrap_or("");
    if evidence == "unverified" && !request.allow_unverified {
        return Err("unverified local repository requires separate operator consent".into());
    }
    let head = plan.get("head").and_then(|v| v.as_str()).unwrap_or("");
    fixture.write(|tx| {
        let updated = tx.execute(
            "UPDATE workspaces SET root_path = ?1 WHERE id = ?2",
            params![target.display().to_string(), request.workspace_id],
        )?;
        if updated != 1 {
            return Err("workspace registration changed".into());
        }
        tx.execute(
            "INSERT INTO workspace_bindings (workspace_id, git_anchor) VALUES (?1, ?2)
             ON CONFLICT(workspace_id) DO UPDATE SET git_anchor = excluded.git_anchor",
            params![request.workspace_id, head],
        )?;
        Ok(())
    })?;
    let mut result = plan.as_object().cloned().unwrap();
    result.insert("status".into(), serde_json::json!("repaired"));
    Payload::object(serde_json::Value::Object(result))
}

#[derive(Deserialize)]
pub(super) struct StoreMigrateRequest {
    workspace_id: String,
    preview_sha256: String,
    confirmed: bool,
}

fn migrate_plan(
    fixture: &Fixture<'_>,
    workspace_id: &str,
) -> Result<(serde_json::Value, PathBuf), Failure> {
    // The apply path must consume the exact same bounded, no-follow preview
    // and digest that the caller reviewed.
    let plan = crate::store_migration::preview(fixture, workspace_id)?.structured;
    let root = PathBuf::from(
        plan.get("path")
            .and_then(serde_json::Value::as_str)
            .ok_or("migration preview has no workspace path")?,
    );
    Ok((plan, root))
}

// A failed no-replace rename may mean a competing publisher owns the target,
// or that rename succeeded but the following fsync failed. Neither outcome
// authorizes deleting a directory by name. Preserve the evidence and restore
// the original when possible; durable cross-kind recovery is a separate gate.
// Once publication may have taken place, a pathname is not proof of
// ownership. Preserve every remaining copy if verification or rename fails.
fn migration_publication_failure(
    fixture: &Fixture<'_>,
    source: &Path,
    quarantine: &Path,
    error: impl std::fmt::Display,
) -> Failure {
    match crate::store_migration::rename_path(fixture, quarantine, source) {
        Ok(()) => format!(
            "migration publication failed ({error}); original restored; staging and target preserved for reconciliation"
        ).into(),
        Err(rollback) => format!(
            "migration publication failed ({error}); original restore failed ({rollback}); all remaining trees preserved for reconciliation"
        ).into(),
    }
}

#[cfg(test)]
fn quarantine_verified_stage(
    fixture: &Fixture<'_>,
    source: &Path,
    quarantine: &Path,
    staged: &Path,
    kind_name: &str,
    snapshot: &str,
) -> Result<(), Failure> {
    let pinned = crate::store_migration::MigrationSource::open(fixture, source)?;
    quarantine_pinned(fixture, &pinned, quarantine, staged, kind_name, snapshot)
}
fn quarantine_pinned(
    fixture: &Fixture<'_>,
    pinned: &crate::store_migration::MigrationSource,
    quarantine: &Path,
    staged: &Path,
    kind_name: &str,
    snapshot: &str,
) -> Result<(), Failure> {
    let beads = kind_name == "beads";
    let preserve = |error: Failure| -> Failure {
        format!("{error}; migration trees preserved for reconciliation").into()
    };
    let staged_digest =
        crate::store_migration::tree_digest_path(fixture, staged, beads).map_err(preserve)?;
    if staged_digest != snapshot {
        return Err(preserve(
            format!("{kind_name} changed while staging").into(),
        ));
    }
    pinned.quarantine(fixture, quarantine).map_err(preserve)?;
    // The source might have changed after the copy was verified. Do not
    // publish a stale copy or delete any tree in that case.
    let original_digest =
        crate::store_migration::tree_digest_path(fixture, quarantine, beads).map_err(preserve)?;
    if original_digest != snapshot {
        return Err(preserve(
            format!("{kind_name} changed before publication").into(),
        ));
    }
    Ok(())
}

fn publish_migration_stage(
    fixture: &Fixture<'_>,
    source: &Path,
    quarantine: &Path,
    staged: &Path,
    target: &Path,
) -> Result<(), Failure> {
    crate::store_migration::rename_path(fixture, staged, target)
        .map_err(|error| migration_publication_failure(fixture, source, quarantine, error))
}

fn verify_published_migration(
    fixture: &Fixture<'_>,
    source: &Path,
    quarantine: &Path,
    target: &Path,
    kind_name: &str,
    snapshot: &str,
) -> Result<String, Failure> {
    let digest = crate::store_migration::tree_digest_path(fixture, target, kind_name == "beads")
        .map_err(|error| migration_publication_failure(fixture, source, quarantine, error))?;
    if digest != snapshot {
        return Err(migration_publication_failure(
            fixture,
            source,
            quarantine,
            format!("{kind_name} changed after publication"),
        ));
    }
    Ok(digest)
}

// Serialize migration and rollback across disposable MCP processes without
// creating a lock file that could survive a rejected operation.
struct MigrationLock(fs::File);

impl Drop for MigrationLock {
    fn drop(&mut self) {
        let _ = self.0.unlock();
    }
}

fn migration_lock(fixture: &Fixture<'_>) -> Result<MigrationLock, Failure> {
    let fd = openat(
        fixture.root().fd(),
        ".",
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    let file = fs::File::from(fd);
    crate::fixture::require_owner_only(&fstat(&file)?)?;
    file.try_lock()
        .map_err(|_| "another store migration or rollback is in progress")?;
    Ok(MigrationLock(file))
}

fn prepare_migration_receipt(
    fixture: &Fixture<'_>,
    workspace_id: &str,
) -> Result<Directory, Failure> {
    check_workspace_id(workspace_id)?;
    let mut parent = fixture.root().closed_subdir(Path::new("."))?;
    for name in ["state", "migrated", workspace_id] {
        let created = match mkdirat(parent.fd(), name, Mode::from_raw_mode(0o700)) {
            Ok(()) => true,
            Err(Errno::EXIST) => false,
            Err(error) => return Err(error.into()),
        };
        let child = parent.closed_subdir(Path::new(name))?;
        let info = fstat(child.fd())?;
        if info.st_uid != rustix::process::getuid().as_raw() || info.st_mode & 0o077 != 0 {
            return Err("migration receipt directory is unsafe".into());
        }
        if created {
            fsync(parent.fd())?;
        }
        parent = child;
    }
    if parent.lexists("receipt.json")? && !parent.lexists("apply.pending")? {
        return Err("this workspace already has a recorded migration".into());
    }
    if parent.lexists("rollback")? {
        return Err("previous rollback cleanup is pending; preserve remaining copies".into());
    }
    Ok(parent)
}

fn publish_migration_receipt(
    parent: &Directory,
    receipt: &serde_json::Value,
) -> Result<(), Failure> {
    let bytes = crate::json_bytes_bounded(
        receipt,
        crate::migration_receipt::MAX_RECEIPT as usize,
        false,
    )
    .map_err(|_| "migration receipt exceeds the size limit")?;
    publish_new_file(parent.fd(), "receipt.json", &bytes)
}

/// Publish a complete, synced file under a previously unused name.
pub(super) fn publish_new_file(
    parent: impl rustix::fd::AsFd,
    name: &str,
    bytes: &[u8],
) -> Result<(), Failure> {
    let temporary = format!(".receipt-{}.tmp", Uuid::new_v4().simple());
    let fd = openat(
        &parent,
        &temporary,
        OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::from_raw_mode(0o600),
    )?;
    let result = (|| -> Result<(), Failure> {
        let mut file = fs::File::from(fd);
        file.write_all(bytes)?;
        file.sync_all()?;
        drop(file);
        match renameat_with(&parent, &temporary, &parent, name, RenameFlags::NOREPLACE) {
            Ok(()) => Ok(()),
            Err(error) if error == Errno::EXIST => Err("rename destination already exists".into()),
            Err(error) => Err(error.into()),
        }
    })();
    if result.is_err() {
        let _ = unlinkat(&parent, &temporary, AtFlags::empty());
    }
    result?;
    fsync(openat(
        &parent,
        ".",
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
    )?)?;
    Ok(())
}

fn read_intent(parent: &Directory, name: &str) -> Result<Option<serde_json::Value>, Failure> {
    parent
        .optional_private_file(name, crate::migration_receipt::MAX_RECEIPT)?
        .map(|b| Ok(serde_json::from_slice(&b)?))
        .transpose()
}
fn write_intent(parent: &Directory, name: &str, value: serde_json::Value) -> Result<(), Failure> {
    let bytes = crate::json_bytes_bounded(
        &value,
        crate::migration_receipt::MAX_RECEIPT as usize,
        false,
    )?;
    publish_new_file(parent.fd(), name, &bytes)
}
fn clear_intent(parent: &Directory, name: &str) -> Result<(), Failure> {
    unlinkat(parent.fd(), name, AtFlags::empty())?;
    fsync(parent.closed_subdir(Path::new("."))?.fd())?;
    Ok(())
}
pub(super) fn workspace_store_migrate(
    fixture: &Fixture<'_>,
    request: &StoreMigrateRequest,
) -> Result<Payload, Failure> {
    if !request.confirmed {
        return Err("workspace migration requires explicit confirmation".into());
    }
    if request.preview_sha256.len() != 64
        || !request
            .preview_sha256
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return Err("a preview digest from workspace_store_migration_preview is required".into());
    }
    fixture.require_writable()?;
    let _migration_lock = migration_lock(fixture)?;
    check_workspace_id(&request.workspace_id)?;
    let pending = match fixture
        .root()
        .closed_subdir(&Path::new("state/migrated").join(&request.workspace_id))
    {
        Ok(parent) => read_intent(&parent, "apply.pending")?,
        Err(e) if e.downcast_ref::<Errno>() == Some(&Errno::NOENT) => None,
        Err(e) => return Err(e),
    };
    let (plan, root) = if let Some(intent) = &pending {
        let plan = intent["plan"].clone();
        let root = crate::store_migration::validate_resume(fixture, &request.workspace_id, &plan)?;
        (plan, root)
    } else {
        migrate_plan(fixture, &request.workspace_id)?
    };
    let digest = plan
        .get("preview_sha256")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    if digest != request.preview_sha256 {
        return Err("stale migration preview; preview the workspace again".into());
    }
    let receipt_parent = prepare_migration_receipt(fixture, &request.workspace_id)?;
    let receipt_dir = fixture
        .path()
        .join("state")
        .join("migrated")
        .join(&request.workspace_id);
    let state = fixture.path().join("state");
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| format!("{}Z", d.as_micros()))
        .unwrap_or_else(|_| "0Z".into());
    let stamp = if let Some(intent) = &pending {
        let stamp = intent["stamp"].as_str().ok_or("missing migration stamp")?;
        stamp
            .strip_suffix('Z')
            .ok_or("invalid migration stamp")?
            .parse::<u64>()?;
        stamp.to_owned()
    } else {
        write_intent(
            &receipt_parent,
            "apply.pending",
            serde_json::json!({"plan":plan,"stamp":stamp}),
        )?;
        stamp
    };
    let kinds = plan
        .get("kinds")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let mut receipt_kinds = serde_json::Map::new();
    for kind in &kinds {
        let kind_name = kind.get("kind").and_then(|v| v.as_str()).unwrap_or("");
        let source = PathBuf::from(kind.get("source").and_then(|v| v.as_str()).unwrap_or(""));
        let target = PathBuf::from(kind.get("target").and_then(|v| v.as_str()).unwrap_or(""));
        let snapshot = kind.get("digest").and_then(|v| v.as_str()).unwrap_or("");
        let beads = kind_name == "beads";
        // A retained failed stage blocks only its own workspace/store.
        let staged = state
            .join(kind_name)
            .join(format!(".staged-{}", request.workspace_id));
        let quarantine = if kind_name == "beads" {
            root.join(".migrated")
        } else {
            root.join(format!("openspec.migrated-{stamp}"))
        };
        use crate::store_migration::{MigrationSource, path_exists};
        if path_exists(fixture, &quarantine)? {
            if pending.is_none() || path_exists(fixture, &source)? {
                return Err("conflicting quarantine".into());
            }
            MigrationSource::open(fixture, &quarantine)?.verify(beads, snapshot)?;
        } else {
            let pinned = MigrationSource::open(fixture, &source)?;
            pinned.verify(beads, snapshot)?;
            if pending.is_none()
                || !match path_exists(fixture, &staged) {
                    Ok(found) => found,
                    Err(e) if e.downcast_ref::<Errno>() == Some(&Errno::NOENT) => false,
                    Err(e) => return Err(e),
                }
            {
                crate::store_migration::copy_tree_path(fixture, &source, &staged, beads, snapshot)?;
            }
            quarantine_pinned(fixture, &pinned, &quarantine, &staged, kind_name, snapshot)?;
            fixture_crash(&format!("apply-{kind_name}-quarantine"));
        }
        if pending.is_none() || !path_exists(fixture, &target)? {
            publish_migration_stage(fixture, &source, &quarantine, &staged, &target)?;
            fixture_crash(&format!("apply-{kind_name}-publish"));
        } else if path_exists(fixture, &staged)? {
            return Err("conflicting migration stage".into());
        }
        let target_digest = verify_published_migration(
            fixture,
            &source,
            &quarantine,
            &target,
            kind_name,
            snapshot,
        )?;
        receipt_kinds.insert(
            kind_name.to_owned(),
            serde_json::json!({
                "target": target.display().to_string(),
                "quarantine": quarantine.display().to_string(),
                "digest": target_digest,
                "snapshot": snapshot,
            }),
        );
    }
    let receipt = serde_json::json!({
        "schema": 1,
        "workspace_id": request.workspace_id,
        "name": plan.get("name"),
        "path": root.display().to_string(),
        "created_at": stamp,
        "preview_sha256": request.preview_sha256,
        "kinds": receipt_kinds,
        "binding": {"exists": false, "private_specs": 0, "git_anchor": null},
        "marker_added": false,
    });
    let current = fixture
        .root()
        .closed_subdir(&Path::new("state/migrated").join(&request.workspace_id))?;
    if !current.same_directory(&receipt_parent)? {
        return Err("migration receipt directory changed; reconcile the relocated stores".into());
    }
    fixture_crash("apply-before-receipt");
    if let Some(existing) = read_intent(&receipt_parent, "receipt.json")? {
        if existing != receipt {
            return Err("migration receipt changed".into());
        }
    } else {
        publish_migration_receipt(&receipt_parent, &receipt)?;
    }
    fixture_crash("apply-after-receipt");
    if receipt_kinds.contains_key("specs") {
        fixture.write(|tx| {
            tx.execute(
                "INSERT INTO workspace_bindings (workspace_id, private_specs) VALUES (?1, 1)
                 ON CONFLICT(workspace_id) DO UPDATE SET private_specs = 1",
                [&request.workspace_id],
            )?;
            fixture_crash("apply-before-commit");
            Ok(())
        })?;
    }
    fixture_crash("apply-after-commit");
    clear_intent(&receipt_parent, "apply.pending")?;
    let mut result = plan.as_object().cloned().unwrap();
    result.insert("status".into(), serde_json::json!("migrated"));
    result.insert(
        "receipt".into(),
        serde_json::json!(receipt_dir.join("receipt.json").display().to_string()),
    );
    Payload::object(serde_json::Value::Object(result))
}

pub(super) fn workspace_migration_rollback(
    fixture: &Fixture<'_>,
    workspace_id: &str,
    confirmed: bool,
) -> Result<Payload, Failure> {
    if !confirmed {
        return Err("migration rollback requires explicit confirmation".into());
    }
    check_workspace_id(workspace_id)?;
    fixture.require_writable()?;
    let _migration_lock = migration_lock(fixture)?;
    // Resolve the receipt below the pinned fixture, without following links
    // or crossing mounts. Missing and unsafe receipts are distinct failures.
    let missing = |error: Failure| -> Failure {
        if error.downcast_ref::<Errno>() == Some(&Errno::NOENT) {
            ReceiptAbsent.into()
        } else {
            error
        }
    };
    let parent = fixture
        .root()
        .closed_subdir(Path::new("state/migrated"))
        .map_err(missing)?;
    let receipt_dir = parent
        .closed_subdir(Path::new(workspace_id))
        .map_err(missing)?;
    if receipt_dir.lexists("apply.pending")? {
        return Err("resume pending migration before rollback".into());
    }
    let data = receipt_dir
        .read_file("receipt.json", crate::migration_receipt::MAX_RECEIPT)
        .map_err(missing)?;
    let recorded: serde_json::Value =
        crate::parse_unique_json(&data).map_err(|_| "unsupported migration receipt schema")?;
    if recorded.get("schema").and_then(|v| v.as_i64()) != Some(1) {
        return Err("unsupported migration receipt schema".into());
    }
    if recorded.get("workspace_id").and_then(|v| v.as_str()) != Some(workspace_id) {
        return Err("migration receipt workspace identity mismatch".into());
    }
    let mut created = false;
    let mut completed = Vec::new();
    // Opening the write transaction also lets SQLite recover a hot rollback
    // journal left by the interrupted attempt. Keep the active-work check
    // and binding update in the same transaction as the filesystem moves.
    let result = fixture.write(|tx| {
        let root = tx
            .query_row(
                "SELECT root_path FROM workspaces WHERE id = ?1",
                [workspace_id],
                |row| row.get::<_, String>(0),
            )
            .optional()?
            .map(PathBuf::from)
            .ok_or("a registered workspace ID is required")?;
        if crate::inventory::workspace_unregister_preview_counts(tx, workspace_id)? != (0, 0, 0) {
            return Err("workspace has active workflows".into());
        }
        if recorded.get("path").and_then(|v| v.as_str())
            != Some(root.display().to_string().as_str())
        {
            return Err("the workspace path changed since the migration".into());
        }
        let kinds = recorded
            .get("kinds")
            .and_then(|v| v.as_object())
            .ok_or("the migration receipt lists no relocated trees")?;
        if kinds.is_empty()
            || !kinds
                .keys()
                .all(|k| matches!(k.as_str(), "beads" | "specs"))
        {
            return Err("the migration receipt lists an unknown tree".into());
        }
        let state = fixture.path().join("state");
        let retired_path = state.join("migrated").join(workspace_id).join("rollback");
        let existing = if receipt_dir.lexists("rollback")? {
            let dir = receipt_dir.closed_subdir(Path::new("rollback"))?;
            crate::fixture::require_owner_only(&fstat(dir.fd())?)?;
            for entry in dir.entries()? {
                let entry = entry?;
                let name = entry.file_name().to_str()?;
                if !matches!(name, "." | "..") && !kinds.contains_key(name) {
                    return Err("unexpected entry in rollback directory".into());
                }
            }
            Some(dir)
        } else {
            None
        };
        // Validate every recorded store before creating or moving anything.
        // A changed second store must not partially restore the first one.
        let mut moves = Vec::with_capacity(kinds.len());
        for (kind, entry) in kinds {
            let target = PathBuf::from(
                entry
                    .get("target")
                    .and_then(|v| v.as_str())
                    .ok_or("malformed receipt")?,
            );
            let quarantine = PathBuf::from(
                entry
                    .get("quarantine")
                    .and_then(|v| v.as_str())
                    .ok_or("malformed receipt")?,
            );
            let source = root.join(if kind == "beads" {
                ".beads"
            } else {
                "openspec"
            });
            if target != state.join(kind).join(workspace_id) {
                return Err("the private store path changed since the migration".into());
            }
            let expected_quarantine = if kind == "beads" {
                root.join(".migrated")
            } else {
                let stamp = recorded
                    .get("created_at")
                    .and_then(|v| v.as_str())
                    .filter(|stamp| {
                        !stamp.is_empty()
                            && stamp.len() <= 64
                            && stamp.bytes().all(|b| {
                                b.is_ascii_alphanumeric()
                                    || matches!(b, b'-' | b'_' | b':' | b'.' | b'+')
                            })
                    })
                    .ok_or("malformed migration quarantine timestamp")?;
                root.join(format!("openspec.migrated-{stamp}"))
            };
            if quarantine != expected_quarantine {
                return Err("quarantine path does not match the recorded migration".into());
            }
            let retired_target = retired_path.join(kind);
            let already_retired = match &existing {
                Some(dir) => dir.lexists(kind)?,
                None => false,
            };
            let target_exists = crate::store_migration::path_exists(fixture, &target)?;
            let source_exists = crate::store_migration::path_exists(fixture, &source)?;
            let quarantine_exists = crate::store_migration::path_exists(fixture, &quarantine)?;
            if target_exists == already_retired
                || source_exists == quarantine_exists
                || (source_exists && !already_retired)
            {
                return Err("ambiguous migration rollback state; preserve all trees".into());
            }
            let private_copy = if already_retired {
                &retired_target
            } else {
                &target
            };
            if crate::store_migration::tree_digest_path(fixture, private_copy, kind == "beads")?
                != entry.get("digest").and_then(|v| v.as_str()).unwrap_or("")
            {
                return Err(format!(
                    "{kind} changed after migration; export the private store before rolling back"
                )
                .into());
            }
            let original = if source_exists { &source } else { &quarantine };
            if crate::store_migration::tree_digest_path(fixture, original, kind == "beads")?
                != entry.get("snapshot").and_then(|v| v.as_str()).unwrap_or("")
            {
                return Err(format!(
                    "{kind} quarantine changed after migration; inspect both paths"
                )
                .into());
            }
            moves.push((
                kind,
                target,
                quarantine,
                source,
                retired_target,
                already_retired,
                source_exists,
            ));
        }
        // A private, receipt-relative directory is the durable rollback intent.
        // Its children encode progress without a second per-step journal.
        let retired = match existing {
            Some(dir) => dir,
            None => {
                mkdirat(receipt_dir.fd(), "rollback", Mode::from_raw_mode(0o700))?;
                created = true;
                fsync(receipt_dir.fd())?;
                receipt_dir.closed_subdir(Path::new("rollback"))?
            }
        };
        if kinds.contains_key("specs") {
            // Legacy Rust receipts did not capture the original binding.
            // Release the private claim without deleting an existing Git anchor.
            tx.execute(
                "UPDATE workspace_bindings SET private_specs = 0 WHERE workspace_id = ?1",
                [workspace_id],
            )?;
        }
        let mut restored = serde_json::Map::new();
        for (kind, target, quarantine, source, retired_target, already_retired, already_restored) in
            moves
        {
            if !already_retired {
                crate::store_migration::rename_path(fixture, &target, &retired_target)?;
                completed.push((target, retired_target));
                fixture_crash("rollback-crash-after-retire");
            }
            if !already_restored {
                crate::store_migration::rename_path(fixture, &quarantine, &source)?;
                completed.push((quarantine, source.clone()));
                fixture_crash("rollback-crash-after-restore");
            }
            restored.insert(
                kind.clone(),
                serde_json::json!(source.display().to_string()),
            );
        }
        Ok((restored, retired, retired_path))
    });
    let (restored, retired, retired_path) = match result {
        Ok(value) => value,
        Err(error) => {
            // Undo only the moves completed in this attempt. Older partial
            // progress remains recorded and can be retried explicitly.
            for (old, new) in completed.into_iter().rev() {
                if let Err(undo) = crate::store_migration::rename_path(fixture, &new, &old) {
                    return Err(format!(
                        "{error}; rollback compensation failed: {undo}; receipt retained"
                    )
                    .into());
                }
            }
            if created {
                let _ = unlinkat(receipt_dir.fd(), "rollback", AtFlags::REMOVEDIR);
                let _ = fsync(receipt_dir.fd());
            }
            return Err(error);
        }
    };
    fixture_crash("rollback-crash-after-commit");
    let current = parent.closed_subdir(Path::new(workspace_id))?;
    if !current.same_directory(&receipt_dir)?
        || !retired.same_directory(&receipt_dir.closed_subdir(Path::new("rollback"))?)?
    {
        return Err("rollback receipt directory changed; preserve all remaining copies".into());
    }
    if receipt_dir.read_file("receipt.json", crate::migration_receipt::MAX_RECEIPT)? != data {
        return Err("rollback receipt changed; preserve all remaining copies".into());
    }
    for (kind, source) in &restored {
        let entry = &recorded["kinds"][kind];
        let source = Path::new(source.as_str().ok_or("invalid restored path")?);
        if crate::store_migration::tree_digest_path(fixture, source, kind == "beads")?
            != entry["snapshot"].as_str().unwrap_or("")
        {
            return Err("restored tree changed; preserve all remaining copies".into());
        }
    }
    // Do not discard the retired copies until receipt deletion is durable.
    unlinkat(receipt_dir.fd(), "receipt.json", AtFlags::empty())?;
    fsync(receipt_dir.fd())?;
    let cleanup = (|| -> Result<(), Failure> {
        for kind in restored.keys() {
            let copy = retired_path.join(kind);
            if crate::store_migration::tree_digest_path(fixture, &copy, kind == "beads")?
                != recorded["kinds"][kind]["digest"].as_str().unwrap_or("")
            {
                return Err("retired tree changed; preserve remaining copies".into());
            }
            crate::store_migration::remove_tree_path(fixture, &copy)?;
        }
        unlinkat(receipt_dir.fd(), "rollback", AtFlags::REMOVEDIR)?;
        fsync(receipt_dir.fd())?;
        Ok(())
    })();
    let mut payload = serde_json::json!({
        "status": "rolled back",
        "workspace_id": workspace_id,
        "restored": restored,
    });
    if cleanup.is_err() {
        payload["cleanup_pending"] = serde_json::json!(retired_path);
    } else if let Ok(current) = parent.closed_subdir(Path::new(workspace_id))
        && current.same_directory(&receipt_dir).unwrap_or(false)
    {
        let _ = unlinkat(parent.fd(), workspace_id, AtFlags::REMOVEDIR);
        let _ = fsync(parent.fd());
    }
    Payload::object(payload)
}

pub(super) fn fixture_crash(stage: &str) {
    // Fault injection is only reached from the explicitly writable,
    // disposable fixture. Exit without running transaction destructors.
    if crate::store_migration::fault_inject(stage) {
        std::process::exit(86);
    }
}

#[derive(Deserialize)]
pub(super) struct UnregisterRequest {
    workspace_id: String,
    confirm_name: String,
}

pub(super) fn workspace_unregister(
    fixture: &Fixture<'_>,
    request: &UnregisterRequest,
) -> Result<Payload, Failure> {
    check_workspace_id(&request.workspace_id)?;
    if request.confirm_name.is_empty() {
        return Err("exact workspace name confirmation is required".into());
    }
    fixture.write(|tx| {
        let row = tx
            .query_row(
                "SELECT id, name, root_path, created_at FROM workspaces WHERE id = ?1",
                [&request.workspace_id],
                |row| {
                    Ok((
                        row.get::<_, String>(0)?,
                        row.get::<_, String>(1)?,
                        row.get::<_, String>(2)?,
                        row.get::<_, String>(3)?,
                    ))
                },
            )
            .optional()?;
        let Some((id, name, path, created_at)) = row else {
            return Err("workspace is not registered".into());
        };
        if request.confirm_name != name {
            return Err("workspace confirmation name does not match exactly".into());
        }
        let project_references: i64 = tx.query_row(
            "SELECT COUNT(*) FROM projects WHERE workspace_id = ?1",
            [&id],
            |row| row.get(0),
        )?;
        let (queued, running, awaiting) = tx.query_row(
            "SELECT COUNT(*) FILTER (WHERE status = 'queued'),
                    COUNT(*) FILTER (WHERE status = 'running'),
                    COUNT(*) FILTER (WHERE status = 'awaiting_candidate')
             FROM workflow_runs
             WHERE status IN ('queued', 'running', 'awaiting_candidate')
               AND json_valid(payload) AND json_extract(payload, '$.workspace_id') = ?1",
            [&id],
            |row| {
                Ok((
                    row.get::<_, i64>(0)?,
                    row.get::<_, i64>(1)?,
                    row.get::<_, i64>(2)?,
                ))
            },
        )?;
        if project_references != 0 || queued != 0 || running != 0 || awaiting != 0 {
            return Err("workspace cannot be unregistered: dependencies remain".into());
        }
        let deleted = tx.execute("DELETE FROM workspaces WHERE id = ?1", [&id])?;
        if deleted != 1 {
            return Err("workspace registration changed during unregister".into());
        }
        Payload::object(serde_json::json!({
            "id": id,
            "label": format!("{name} [{:.8}]", id),
            "name": name,
            "path": checked_path(path.clone())?,
            "created_at": created_at,
        }))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn worktree_scan_bounds_entries_and_does_not_follow_symlinks() -> Result<(), Failure> {
        let root = private_catalog_fixture();
        let result = (|| -> Result<(), Failure> {
            let catalog = root.join("catalog");
            let outside = root.join("outside");
            fs::create_dir_all(outside.join(".git"))?;
            fs::write(catalog.join("a"), b"a")?;
            fs::write(catalog.join("b"), b"b")?;
            std::os::unix::fs::symlink(&outside, catalog.join("link"))?;
            let fixture = Fixture::open_disposable(&root, false)?;
            let tree = fixture.root().closed_subdir(Path::new("catalog"))?;
            let mut small_budget = 1;
            assert!(scan_worktree(&tree, &mut small_budget, 0).is_err());
            assert!(!nested_repository(&tree));
            fs::create_dir_all(catalog.join("child/.git"))?;
            assert!(nested_repository(&tree));
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }

    #[test]
    fn worktree_scan_accepts_non_utf8_names_but_keeps_safety_guards() -> Result<(), Failure> {
        use std::{ffi::OsStr, os::unix::ffi::OsStrExt};

        let root = private_catalog_fixture();
        let result = (|| -> Result<(), Failure> {
            let catalog = root.join("catalog");
            let file = catalog.join(OsStr::from_bytes(b"file-\xff"));
            let child = catalog.join(OsStr::from_bytes(b"dir-\xfe"));
            let link = catalog.join(OsStr::from_bytes(b"link-\xfd"));
            fs::write(&file, b"inert")?;
            fs::create_dir(&child)?;
            fs::write(child.join("ordinary"), b"inert")?;
            std::os::unix::fs::symlink(&child, &link)?;
            let tree = Directory::from_fd(rustix::fs::open(
                &catalog,
                OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW,
                Mode::empty(),
            )?);
            assert!(!nested_repository(&tree));
            let alias = child.join("alias");
            fs::hard_link(&file, &alias)?;
            assert!(nested_repository(&tree));
            fs::remove_file(alias)?;
            assert!(!nested_repository(&tree));
            fs::create_dir(child.join(".git"))?;
            assert!(nested_repository(&tree));
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }

    #[test]
    fn conflict_resolution_uses_literal_paths_and_returns_the_new_tree() {
        let old = "0123456789012345678901234567890123456789";
        let new = "abcdef0123456789abcdef0123456789abcdef01";
        let paths = vec![
            "-leading".to_owned(),
            "line\nname".to_owned(),
            "a[1]".to_owned(),
        ];
        let mut calls = Vec::new();
        let tree = resolve_conflict_paths(old, &paths, "HEAD", |args| {
            calls.push(args.iter().map(|arg| (*arg).to_owned()).collect::<Vec<_>>());
            Ok(if args == ["write-tree"] {
                format!("{new}\n")
            } else {
                String::new()
            })
        })
        .unwrap();
        assert_eq!(tree, new);
        assert_eq!(calls[0], ["read-tree", old]);
        assert_eq!(
            calls[1],
            [
                "--literal-pathspecs",
                "restore",
                "--staged",
                "--source=HEAD",
                "--",
                "-leading",
                "line\nname",
                "a[1]"
            ]
        );
        assert_eq!(calls[2], ["write-tree"]);

        let mut count = 0;
        assert!(
            resolve_conflict_paths(old, &paths, "HEAD", |_| {
                count += 1;
                if count == 2 {
                    Err("restore failed".into())
                } else {
                    Ok(String::new())
                }
            })
            .is_err()
        );
        assert_eq!(count, 2, "must never publish a tree after restore fails");
    }

    #[test]
    #[ignore = "requires working bubblewrap user namespaces and the fixture Git runtime"]
    fn scratch_fetch_matches_both_object_formats_and_cleans_failed_init() -> Result<(), Failure> {
        let root = private_catalog_fixture();
        let result = (|| -> Result<(), Failure> {
            let fixture = Fixture::open_disposable(&root, false)?;
            for format in ["sha1", "sha256"] {
                let source = Scratch::new(&fixture, format)?;
                scratch_checked(
                    &source.path,
                    &source.gitdir,
                    &[
                        "-c",
                        "user.name=Fixture",
                        "-c",
                        "user.email=fixture@example.invalid",
                        "commit",
                        "-q",
                        "--allow-empty",
                        "-m",
                        "source",
                    ],
                )?;
                let expected = sha(&scratch_checked(
                    &source.path,
                    &source.gitdir,
                    &["rev-parse", "HEAD"],
                )?)?;
                let repo = Repo {
                    id: String::new(),
                    root: source.path.clone(),
                    gitdir: Directory::from_fd(source.gitdir.fd().try_clone_to_owned()?),
                };
                assert_eq!(object_format(&repo, &repo)?, format);
                let destination = Scratch::new(&fixture, format)?;
                fetch_repo(&destination, &repo, "HEAD", "source")?;
                let actual = sha(&scratch_checked(
                    &destination.path,
                    &destination.gitdir,
                    &["rev-parse", "refs/remotes/source/HEAD"],
                )?)?;
                assert_eq!(actual, expected);
                assert_eq!(expected.len(), if format == "sha1" { 40 } else { 64 });
                assert_eq!(
                    sha(&scratch_checked(
                        &source.path,
                        &source.gitdir,
                        &["rev-parse", "HEAD"],
                    )?)?,
                    expected
                );
                assert!(fetch_repo(&destination, &repo, "missing-branch", "source").is_err());
                let path = destination.path.clone();
                drop(destination);
                assert!(!path.exists());
            }
            let before = fs::read_dir(&root)?.count();
            assert!(Scratch::new(&fixture, "invalid-format").is_err());
            assert_eq!(fs::read_dir(&root)?.count(), before);
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }

    #[test]
    #[ignore = "requires working bubblewrap user namespaces and the fixture Git runtime"]
    fn merge_transfers_new_objects_without_publishing_refs() -> Result<(), Failure> {
        let root = private_catalog_fixture();
        let result = (|| -> Result<(), Failure> {
            let fixture = Fixture::open_disposable(&root, false)?;
            for format in ["sha1", "sha256"] {
                let target = Scratch::new(&fixture, format)?;
                let source = Scratch::new(&fixture, format)?;
                let commit = |repo: &Scratch, message: &str| {
                    scratch_checked(
                        &repo.path,
                        &repo.gitdir,
                        &[
                            "-c",
                            "user.name=Fixture",
                            "-c",
                            "user.email=fixture@example.invalid",
                            "commit",
                            "-q",
                            "--allow-empty",
                            "-m",
                            message,
                        ],
                    )
                };
                commit(&target, "target")?;
                fs::write(source.path.join(".git/test-blob"), b"new source content")?;
                let blob = sha(&scratch_checked(
                    &source.path,
                    &source.gitdir,
                    &["hash-object", "-w", ".git/test-blob"],
                )?)?;
                scratch_checked(
                    &source.path,
                    &source.gitdir,
                    &[
                        "update-index",
                        "--add",
                        "--cacheinfo",
                        &format!("100644,{blob},new.txt"),
                    ],
                )?;
                commit(&source, "source")?;
                let head = |repo: &Scratch| {
                    sha(&scratch_checked(
                        &repo.path,
                        &repo.gitdir,
                        &["rev-parse", "HEAD"],
                    )?)
                };
                let target_head = head(&target)?;
                let source_head = head(&source)?;
                let as_repo = |repo: &Scratch| -> Result<Repo, Failure> {
                    Ok(Repo {
                        id: String::new(),
                        root: repo.path.clone(),
                        gitdir: Directory::from_fd(repo.gitdir.fd().try_clone_to_owned()?),
                    })
                };
                let target_repo = as_repo(&target)?;
                let source_repo = as_repo(&source)?;
                let request = MergePreviewRequest {
                    target_workspace_id: String::new(),
                    source_workspace_id: String::new(),
                    target_branch: "HEAD".into(),
                    source_branch: "HEAD".into(),
                    destination: None,
                    strategy: "refuse".into(),
                    branch: None,
                };
                let scratch = Scratch::new(&fixture, format)?;
                let computed = compute_merge(
                    &scratch,
                    &target_repo,
                    &source_repo,
                    &request,
                    (&target_head, &source_head),
                    None,
                )?;
                assert!(computed.conflicts.is_empty());
                assert_eq!(
                    merge_changed_files(&scratch, &target_head, &computed.tree)?,
                    ["new.txt"]
                );
                assert!(
                    scratch_checked(
                        &target.path,
                        &target.gitdir,
                        &["cat-file", "-e", &computed.tree]
                    )
                    .is_err()
                );
                let refs = scratch_checked(&target.path, &target.gitdir, &["show-ref"])?;
                let commit = sha(&scratch_checked(
                    &scratch.path,
                    &scratch.gitdir,
                    &[
                        "-c",
                        "user.name=MCP Lab",
                        "-c",
                        "user.email=mcp-lab@localhost",
                        "commit-tree",
                        &computed.tree,
                        "-p",
                        &target_head,
                        "-m",
                        "MCP Lab: merge",
                    ],
                )?)?;
                fetch_objects(Path::new("/tmp"), &target.gitdir, &scratch.gitdir, &commit)?;
                assert_eq!(
                    scratch_checked(&target.path, &target.gitdir, &["show-ref"])?,
                    refs
                );
                assert!(!target.path.join(".git/FETCH_HEAD").exists());
                assert_eq!(
                    scratch_checked(
                        &target.path,
                        &target.gitdir,
                        &["show", &format!("{commit}:new.txt")]
                    )?,
                    "new source content"
                );
                assert_eq!(head(&target)?, target_head);
                assert_eq!(head(&source)?, source_head);
            }
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }

    #[test]
    fn merge_plan_requires_exact_registered_workspace_binding() {
        let plan = serde_json::json!({"target_workspace_id": "id", "target_root": "/tmp/repo"});
        let check = |plan: &serde_json::Value, id: &str, path: &str| {
            require_plan_repository(
                plan,
                "target_workspace_id",
                "target_root",
                id,
                Path::new(path),
            )
        };
        assert!(check(&plan, "id", "/tmp/repo").is_ok());
        assert!(check(&plan, "id", "/tmp/moved").is_err());
        assert!(check(&plan, "other", "/tmp/repo").is_err());
        assert!(
            check(
                &serde_json::json!({"target_workspace_id": "id"}),
                "id",
                "/tmp/repo"
            )
            .is_err()
        );
    }

    #[test]
    fn merge_apply_requires_explicit_empty_conflict_evidence() {
        for plan in [
            serde_json::json!({}),
            serde_json::json!({"conflicts": null}),
            serde_json::json!({"conflicts": ""}),
            serde_json::json!({"conflicts": ["a", "b"]}),
        ] {
            assert!(require_resolved_merge(&plan).is_err());
        }
        assert!(require_resolved_merge(&serde_json::json!({"conflicts": []})).is_ok());
    }

    #[test]
    fn merge_tree_parses_clean_and_all_conflicting_paths() {
        let oid = "0123456789012345678901234567890123456789";
        assert_eq!(
            parse_merge_tree(0, &format!("{oid}\0")).unwrap(),
            (oid.to_owned(), Vec::new())
        );
        assert_eq!(
            parse_merge_tree(1, &format!("{oid}\0a\0dir/b\0line\nname\0")).unwrap(),
            (
                oid.to_owned(),
                vec!["a".to_owned(), "dir/b".to_owned(), "line\nname".to_owned()]
            )
        );
        let oid256 = "0123456789abcdef".repeat(4);
        assert_eq!(
            parse_merge_tree(0, &format!("{oid256}\0")).unwrap().0,
            oid256
        );
    }

    #[test]
    fn merge_tree_rejects_incomplete_or_inconsistent_evidence() {
        let oid = "0123456789012345678901234567890123456789";
        for (code, output) in [
            (0, oid.to_owned()),
            (0, format!("{oid}\0a\0")),
            (1, format!("{oid}\0")),
            (1, format!("{oid}\0a\0\0")),
            (2, format!("{oid}\0")),
            (0, "invalid\0".to_owned()),
        ] {
            assert!(
                parse_merge_tree(code, &output).is_err(),
                "{code}: {output:?}"
            );
        }
    }

    #[test]
    fn comparison_parsing_matches_python_fields_and_rejects_bad_counts() {
        assert_eq!(comparison_counts("0\t42\n").unwrap(), (0, 42));
        for malformed in ["1", "1 2 3", "-1 2", "+1 2", "1 x", "9223372036854775808 0"] {
            assert!(comparison_counts(malformed).is_err(), "{malformed}");
        }
        assert_eq!(
            comparison_paths("M\tfile\nR100\told\tnew\ninvalid\n\nA\tquoted path\n"),
            vec![
                serde_json::json!({"status": "M", "path": "file"}),
                serde_json::json!({"status": "R100", "path": "new"}),
                serde_json::json!({"status": "A", "path": "quoted path"})
            ]
        );
        assert_eq!(
            comparison_paths(&"M\tfile\n".repeat(MAX_PATHS + 2)).len(),
            MAX_PATHS
        );
        for size in [40, 64] {
            let one = "a".repeat(size);
            let two = "b".repeat(size);
            let output = format!("{one}\n{two}\n");
            assert_eq!(
                comparison_trees(&output).unwrap(),
                (one.as_str(), two.as_str())
            );
            assert!(comparison_trees(&format!("{output}{one}")).is_err());
        }
        assert!(comparison_trees(&format!("{} {}", "a".repeat(40), "b".repeat(64))).is_err());
    }

    #[test]
    fn branch_names_reject_ref_metacharacters_and_empty_segments() {
        assert!(branch_name("feature/x", "branch").is_ok());
        assert!(branch_name("feat..x", "branch").is_err());
        assert!(branch_name("feat~1", "branch").is_err());
        assert!(branch_name("feat/", "branch").is_err());
        assert!(branch_name("feat.", "branch").is_err());
    }

    #[test]
    fn remote_urls_are_redacted_only_for_unsupported_syntax() {
        assert_eq!(
            redact_url("https://github.com/org/repo.git"),
            "https://github.com/org/repo.git"
        );
        assert_eq!(
            redact_url("git@github.com:org/repo.git"),
            "github.com:org/repo.git"
        );
        assert_eq!(redact_url("file:///tmp/repo"), "file:///tmp/repo");
        assert_eq!(
            redact_url("https://user:pass@host/repo"),
            "https://host/repo"
        );
        assert_eq!(redact_url("weird scheme://x"), REDACTED);
    }

    #[test]
    fn canonical_json_sorts_object_keys() {
        let value = serde_json::json!({"b": 1, "a": {"d": 2, "c": 3}});
        assert_eq!(canonical_json(&value), "{\"a\":{\"c\":3,\"d\":2},\"b\":1}");
    }

    #[test]
    fn worktree_scan_preserves_non_utf8_names_without_relaxing_guards() -> Result<(), Failure> {
        use std::{ffi::OsStr, os::unix::ffi::OsStrExt};

        let root = private_catalog_fixture();
        let result = (|| -> Result<(), Failure> {
            let path = root.join("catalog");
            let child = path.join(OsStr::from_bytes(b"dir-\xff"));
            fs::create_dir(&child)?;
            let file = child.join(OsStr::from_bytes(b"file-\xfe"));
            fs::write(&file, b"inert")?;
            let fixture = Fixture::open_disposable(&root, false)?;
            let worktree = fixture.root().closed_subdir(Path::new("catalog"))?;
            assert!(!nested_repository(&worktree));
            fs::hard_link(&file, path.join("hardlink"))?;
            assert!(nested_repository(&worktree));
            fs::remove_file(path.join("hardlink"))?;
            fs::create_dir(child.join(".git"))?;
            assert!(nested_repository(&worktree));
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }

    #[test]
    fn git_metadata_size_ignores_links_and_refuses_incomplete_scan() -> Result<(), Failure> {
        use std::os::unix::fs::symlink;
        let root = private_catalog_fixture();
        let result = (|| -> Result<(), Failure> {
            let git = root.join("catalog");
            fs::create_dir(git.join("objects"))?;
            fs::write(git.join("objects/object"), b"abc")?;
            fs::write(git.join("config"), b"de")?;
            fs::write(root.join("outside"), b"not part of Git metadata")?;
            symlink(root.join("outside"), git.join("link"))?;
            symlink(&git, git.join("cycle"))?;
            let fixture = Fixture::open_disposable(&root, false)?;
            let gitdir = fixture.root().closed_subdir(Path::new("catalog"))?;
            assert_eq!(repository_bytes(&gitdir)?, 5);
            assert!(scan_repository_bytes(&gitdir, &mut 1, 0).is_err());
            assert!(scan_repository_bytes(&gitdir, &mut 1, MAX_NESTED_DEPTH + 1).is_err());
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }

    #[test]
    fn rollback_validates_every_store_before_moving_any() -> Result<(), Failure> {
        use std::os::unix::fs::PermissionsExt;
        let root = private_catalog_fixture();
        let result = (|| -> Result<(), Failure> {
            let workspace_id = Uuid::new_v4().to_string();
            let workspace = root.join("catalog/repo");
            let state = root.join("state");
            let receipt_dir = state.join("migrated").join(&workspace_id);
            fs::create_dir_all(&workspace)?;
            fs::create_dir_all(&receipt_dir)?;
            let db_path = root.join(crate::fixture::WRITABLE_DATABASE);
            let db = rusqlite::Connection::open(&db_path)?;
            db.pragma_update(None, "user_version", crate::fixture::SCHEMA)?;
            db.execute_batch(
                "CREATE TABLE workspaces(id TEXT PRIMARY KEY, root_path TEXT);
                              CREATE TABLE workflow_runs(status TEXT, payload TEXT);
                              CREATE TABLE workspace_bindings(workspace_id TEXT PRIMARY KEY, private_specs INTEGER NOT NULL)",
            )?;
            db.execute(
                "INSERT INTO workspaces VALUES (?1, ?2)",
                rusqlite::params![workspace_id, workspace.to_str().unwrap()],
            )?;
            drop(db);
            fs::set_permissions(&db_path, fs::Permissions::from_mode(0o600))?;
            let fixture = Fixture::open(&root, true)?;
            let mut kinds = serde_json::Map::new();
            for (kind, quarantine) in [
                ("beads", workspace.join(".migrated")),
                ("specs", workspace.join("openspec.migrated-123Z")),
            ] {
                let target = state.join(kind).join(&workspace_id);
                fs::create_dir_all(&target)?;
                fs::create_dir(&quarantine)?;
                fs::write(target.join("data"), b"private")?;
                fs::write(quarantine.join("data"), b"original")?;
                let beads = kind == "beads";
                if beads {
                    for store in [&target, &quarantine] {
                        fs::create_dir(store.join("embeddeddolt"))?;
                        fs::write(store.join("config.yaml"), b"fixture")?;
                    }
                }
                kinds.insert(kind.into(), serde_json::json!({
                    "target": target,
                    "quarantine": quarantine,
                    "digest": crate::store_migration::tree_digest_path(&fixture, &target, beads)?,
                    "snapshot": crate::store_migration::tree_digest_path(&fixture, &quarantine, beads)?,
                }));
            }
            let receipt = receipt_dir.join("receipt.json");
            fs::write(
                &receipt,
                serde_json::to_vec(&serde_json::json!({
                    "schema": 1, "workspace_id": workspace_id, "created_at": "123Z", "path": workspace, "kinds": kinds,
                }))?,
            )?;
            // Match Python's active-work ceiling before touching either store.
            for status in ["queued", "running", "awaiting_candidate"] {
                let db = rusqlite::Connection::open(&db_path)?;
                db.execute(
                    "INSERT INTO workflow_runs VALUES (?1, ?2)",
                    rusqlite::params![
                        status,
                        serde_json::json!({"workspace_id": workspace_id}).to_string()
                    ],
                )?;
                drop(db);
                let error = workspace_migration_rollback(&fixture, &workspace_id, true)
                    .err()
                    .expect("active workflow must prevent rollback");
                assert!(
                    error.to_string().contains("workspace has active workflows"),
                    "{error}"
                );
                assert!(receipt.is_file());
                assert_eq!(
                    fs::read(state.join("beads").join(&workspace_id).join("data"))?,
                    b"private"
                );
                assert_eq!(fs::read(workspace.join(".migrated/data"))?, b"original");
                assert_eq!(
                    fs::read(state.join("specs").join(&workspace_id).join("data"))?,
                    b"private"
                );
                assert_eq!(
                    fs::read(workspace.join("openspec.migrated-123Z/data"))?,
                    b"original"
                );
                assert!(!workspace.join(".beads").exists());
                assert!(!workspace.join("openspec").exists());
                assert!(!fs::read_dir(&state)?.any(|entry| {
                    entry
                        .unwrap()
                        .file_name()
                        .to_string_lossy()
                        .starts_with("rollback-")
                }));
                let db = rusqlite::Connection::open(&db_path)?;
                db.execute("DELETE FROM workflow_runs", [])?;
            }
            // Terminal work and active work in another workspace do not block.
            let db = rusqlite::Connection::open(&db_path)?;
            for (status, id) in [
                ("verified", workspace_id.clone()),
                ("running", Uuid::new_v4().to_string()),
            ] {
                db.execute(
                    "INSERT INTO workflow_runs VALUES (?1, ?2)",
                    rusqlite::params![status, serde_json::json!({"workspace_id": id}).to_string()],
                )?;
            }
            drop(db);
            // A valid receipt reached through a link must not authorize moves.
            let original_receipt = fs::read(&receipt)?;
            // A duplicate authority field must fail before any store is moved.
            let mut duplicate = b"{\"schema\":0,".to_vec();
            duplicate.extend_from_slice(&original_receipt[1..]);
            fs::write(&receipt, &duplicate)?;
            assert!(workspace_migration_rollback(&fixture, &workspace_id, true).is_err());
            assert!(!workspace.join(".beads").exists());
            assert!(!workspace.join("openspec").exists());
            assert_eq!(fs::read(&receipt)?, duplicate);
            fs::write(&receipt, &original_receipt)?;
            let other = root.join("other-receipt.json");
            fs::rename(&receipt, &other)?;
            std::os::unix::fs::symlink(&other, &receipt)?;
            if workspace_migration_rollback(&fixture, &workspace_id, true).is_ok() {
                return Err("rollback accepted a symlink receipt".into());
            }
            assert!(receipt.is_symlink());
            fs::remove_file(&receipt)?;
            fs::hard_link(&other, &receipt)?;
            if workspace_migration_rollback(&fixture, &workspace_id, true).is_ok() {
                return Err("rollback accepted a hard-linked receipt".into());
            }
            fs::remove_file(&receipt)?;
            let mut oversized = original_receipt.clone();
            oversized.resize(128 * 1024 + 1, b' ');
            fs::write(&receipt, oversized)?;
            if workspace_migration_rollback(&fixture, &workspace_id, true).is_ok() {
                return Err("rollback accepted an oversized receipt".into());
            }
            fs::write(&receipt, &original_receipt)?;
            let relocated = root.join("other-receipt-directory");
            fs::rename(&receipt_dir, &relocated)?;
            std::os::unix::fs::symlink(&relocated, &receipt_dir)?;
            if workspace_migration_rollback(&fixture, &workspace_id, true).is_ok() {
                return Err("rollback accepted a symlink receipt directory".into());
            }
            fs::remove_file(&receipt_dir)?;
            fs::rename(&relocated, &receipt_dir)?;
            assert!(!workspace.join(".beads").exists());
            assert!(!workspace.join("openspec").exists());
            assert!(receipt.is_file());
            let mut wrong_workspace: serde_json::Value = serde_json::from_slice(&original_receipt)?;
            wrong_workspace["workspace_id"] = serde_json::json!(Uuid::new_v4().to_string());
            fs::write(&receipt, serde_json::to_vec(&wrong_workspace)?)?;
            let failure = workspace_migration_rollback(&fixture, &workspace_id, true)
                .err()
                .expect("receipt for another workspace must be refused");
            assert!(
                failure.to_string().contains("workspace identity"),
                "{failure}"
            );
            let unrelated = workspace.join("unrelated");
            fs::create_dir(&unrelated)?;
            fs::write(unrelated.join("data"), b"original")?;
            let mut corrupted: serde_json::Value = serde_json::from_slice(&original_receipt)?;
            corrupted["kinds"]["specs"]["quarantine"] = serde_json::json!(unrelated);
            fs::write(&receipt, serde_json::to_vec(&corrupted)?)?;
            let failure = workspace_migration_rollback(&fixture, &workspace_id, true)
                .err()
                .expect("unrelated directory must not authorize rollback");
            assert!(failure.to_string().contains("quarantine"), "{failure}");
            assert_eq!(fs::read(unrelated.join("data"))?, b"original");
            assert_eq!(
                fs::read(workspace.join("openspec.migrated-123Z/data"))?,
                b"original"
            );
            assert!(!workspace.join(".beads").exists());
            assert!(!workspace.join("openspec").exists());
            fs::write(&receipt, &original_receipt)?;
            let specs = state.join("specs").join(&workspace_id);
            fs::write(specs.join("data"), b"changed")?;
            let error = workspace_migration_rollback(&fixture, &workspace_id, true)
                .err()
                .expect("changed specs must refuse rollback");
            assert!(
                error.to_string().contains("specs changed after migration"),
                "{error}"
            );
            assert_eq!(
                fs::read(state.join("beads").join(&workspace_id).join("data"))?,
                b"private"
            );
            assert_eq!(fs::read(workspace.join(".migrated/data"))?, b"original");
            assert!(!workspace.join(".beads").exists());
            assert!(!workspace.join("openspec").exists());
            assert!(receipt.is_file());
            assert!(!fs::read_dir(&state)?.any(|entry| {
                entry
                    .unwrap()
                    .file_name()
                    .to_string_lossy()
                    .starts_with("rollback-")
            }));
            // Once both stores match the receipt, the same request succeeds.
            fs::write(specs.join("data"), b"private")?;
            workspace_migration_rollback(&fixture, &workspace_id, true)?;
            assert_eq!(fs::read(workspace.join(".beads/data"))?, b"original");
            assert_eq!(fs::read(workspace.join("openspec/data"))?, b"original");
            assert!(!receipt.exists());
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }

    #[test]
    fn migration_publication_collision_preserves_all_owned_trees() -> Result<(), Failure> {
        let root = private_catalog_fixture();
        let result = (|| -> Result<(), Failure> {
            let fixture = Fixture::open(&root, true)?;
            let source = root.join("source");
            let quarantine = root.join("quarantine");
            let staged = root.join("staged");
            let target = root.join("target");
            for (dir, data) in [
                (&quarantine, b"original".as_slice()),
                (&staged, b"staged".as_slice()),
                (&target, b"competing".as_slice()),
            ] {
                fs::create_dir(dir)?;
                fs::write(dir.join("data"), data)?;
            }
            let error = publish_migration_stage(&fixture, &source, &quarantine, &staged, &target)
                .unwrap_err();
            assert!(error.to_string().contains("original restored"));
            assert_eq!(fs::read(source.join("data"))?, b"original");
            assert_eq!(fs::read(staged.join("data"))?, b"staged");
            assert_eq!(fs::read(target.join("data"))?, b"competing");
            assert!(!quarantine.exists());
            // If another writer also occupies the original name, leave the
            // quarantine intact and report that recovery needs reconciliation.
            fs::create_dir(&quarantine)?;
            fs::write(quarantine.join("data"), b"retained")?;
            let error = publish_migration_stage(&fixture, &source, &quarantine, &staged, &target)
                .unwrap_err();
            assert!(error.to_string().contains("original restore failed"));
            assert_eq!(fs::read(quarantine.join("data"))?, b"retained");
            assert_eq!(fs::read(source.join("data"))?, b"original");
            assert_eq!(fs::read(staged.join("data"))?, b"staged");
            assert_eq!(fs::read(target.join("data"))?, b"competing");
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }

    #[test]
    fn published_migration_verification_preserves_changed_target() -> Result<(), Failure> {
        let root = private_catalog_fixture();
        let result = (|| -> Result<(), Failure> {
            let fixture = Fixture::open(&root, true)?;
            let source = root.join("source");
            let quarantine = root.join("quarantine");
            let target = root.join("target");
            fs::create_dir(&quarantine)?;
            fs::write(quarantine.join("data"), b"original")?;
            fs::create_dir(&target)?;
            fs::write(target.join("data"), b"original")?;
            let digest = crate::store_migration::tree_digest_path(&fixture, &target, false)?;
            assert_eq!(
                verify_published_migration(
                    &fixture,
                    &source,
                    &quarantine,
                    &target,
                    "specs",
                    &digest
                )?,
                digest
            );
            assert!(!source.exists());

            fs::write(target.join("data"), b"new data")?;
            let error = verify_published_migration(
                &fixture,
                &source,
                &quarantine,
                &target,
                "specs",
                &digest,
            )
            .unwrap_err();
            assert_eq!(fs::read(target.join("data"))?, b"new data");
            assert_eq!(fs::read(source.join("data"))?, b"original");
            assert!(error.to_string().contains("original restored"));
            assert!(!quarantine.exists());

            // Unreadable/invalid target and an occupied original name are
            // also recovery failures; neither tree may be destroyed.
            fs::create_dir(&quarantine)?;
            fs::write(quarantine.join("data"), b"retained")?;
            std::os::unix::fs::symlink(&source, target.join("invalid"))?;
            let error = verify_published_migration(
                &fixture,
                &source,
                &quarantine,
                &target,
                "specs",
                &digest,
            )
            .unwrap_err();
            assert!(error.to_string().contains("original restore failed"));
            assert_eq!(fs::read(target.join("data"))?, b"new data");
            assert!(target.join("invalid").is_symlink());
            assert_eq!(fs::read(source.join("data"))?, b"original");
            assert_eq!(fs::read(quarantine.join("data"))?, b"retained");
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }

    #[test]
    fn migration_receipt_publication_is_bounded_and_never_replaces_existing_entry()
    -> Result<(), Failure> {
        use std::os::unix::fs::PermissionsExt;
        let root = private_catalog_fixture();
        let result = (|| -> Result<(), Failure> {
            let fixture = Fixture::open(&root, true)?;
            let id = Uuid::new_v4().to_string();
            let parent = prepare_migration_receipt(&fixture, &id)?;
            let directory = root.join("state/migrated").join(&id);
            let path = directory.join("receipt.json");
            let oversized = serde_json::json!({"data": "\n".repeat(128 * 1024)});
            assert!(publish_migration_receipt(&parent, &oversized).is_err());
            assert_eq!(fs::read_dir(&directory)?.count(), 0);
            let unrelated = root.join("unrelated");
            fs::write(&unrelated, b"preserve")?;
            std::os::unix::fs::symlink(&unrelated, &path)?;
            assert!(prepare_migration_receipt(&fixture, &id).is_err());
            let receipt = serde_json::json!({"schema": 1, "workspace_id": id});
            assert!(publish_migration_receipt(&parent, &receipt).is_err());
            assert_eq!(fs::read(&unrelated)?, b"preserve");
            assert!(path.is_symlink());
            assert_eq!(fs::read_dir(&directory)?.count(), 1);
            fs::remove_file(&path)?;
            publish_migration_receipt(&parent, &receipt)?;
            assert_eq!(
                serde_json::from_slice::<serde_json::Value>(&fs::read(&path)?)?,
                receipt
            );
            assert_eq!(fs::metadata(&path)?.permissions().mode() & 0o777, 0o600);
            assert!(publish_migration_receipt(&parent, &serde_json::json!({"schema": 2})).is_err());
            assert_eq!(
                serde_json::from_slice::<serde_json::Value>(&fs::read(&path)?)?,
                receipt
            );
            assert_eq!(fs::read_dir(&directory)?.count(), 1);
            let other = Uuid::new_v4().to_string();
            std::os::unix::fs::symlink(&directory, root.join("state/migrated").join(&other))?;
            assert!(prepare_migration_receipt(&fixture, &other).is_err());
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }

    #[test]
    fn migration_prepublication_preserves_unverified_stage() -> Result<(), Failure> {
        let root = private_catalog_fixture();
        let result = (|| -> Result<(), Failure> {
            let fixture = Fixture::open(&root, true)?;
            let source = root.join("source");
            let quarantine = root.join("quarantine");
            let staged = root.join("staged");
            for dir in [&source, &staged] {
                fs::create_dir(dir)?;
                fs::write(dir.join("data"), b"original")?;
            }
            let digest = crate::store_migration::tree_digest_path(&fixture, &source, false)?;
            fs::write(staged.join("data"), b"competing")?;
            assert!(
                quarantine_verified_stage(
                    &fixture,
                    &source,
                    &quarantine,
                    &staged,
                    "specs",
                    &digest
                )
                .is_err()
            );
            assert_eq!(fs::read(staged.join("data"))?, b"competing");
            assert_eq!(fs::read(source.join("data"))?, b"original");
            assert!(!quarantine.exists());
            fs::write(staged.join("data"), b"original")?;
            fs::create_dir(&quarantine)?;
            fs::write(quarantine.join("data"), b"existing")?;
            assert!(
                quarantine_verified_stage(
                    &fixture,
                    &source,
                    &quarantine,
                    &staged,
                    "specs",
                    &digest
                )
                .is_err()
            );
            assert_eq!(fs::read(staged.join("data"))?, b"original");
            assert_eq!(fs::read(quarantine.join("data"))?, b"existing");
            assert_eq!(fs::read(source.join("data"))?, b"original");
            fs::remove_dir_all(&quarantine)?;
            fs::write(source.join("data"), b"new source")?;
            let error = quarantine_verified_stage(
                &fixture,
                &source,
                &quarantine,
                &staged,
                "specs",
                &digest,
            )
            .unwrap_err();
            assert!(error.to_string().contains("changed before publication"));
            assert_eq!(fs::read(quarantine.join("data"))?, b"new source");
            assert_eq!(fs::read(staged.join("data"))?, b"original");
            assert!(!source.exists());
            fs::rename(&quarantine, &source)?;
            fs::write(source.join("data"), b"original")?;
            quarantine_verified_stage(&fixture, &source, &quarantine, &staged, "specs", &digest)?;
            assert_eq!(fs::read(quarantine.join("data"))?, b"original");
            assert_eq!(fs::read(staged.join("data"))?, b"original");
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }

    fn private_catalog_fixture() -> PathBuf {
        use std::os::unix::fs::PermissionsExt;

        let root = std::env::temp_dir().join(format!("mcp-lab-catalog-{}", Uuid::new_v4()));
        std::fs::create_dir(&root).unwrap();
        std::fs::set_permissions(&root, std::fs::Permissions::from_mode(0o700)).unwrap();
        let catalog = root.join("catalog");
        std::fs::create_dir(&catalog).unwrap();
        std::fs::set_permissions(&catalog, std::fs::Permissions::from_mode(0o700)).unwrap();
        root
    }

    #[test]
    fn catalog_target_rejects_traversal_hidden_deep_and_symlink_paths() {
        let root = private_catalog_fixture();
        let outside = root.join("outside");
        std::fs::create_dir(&outside).unwrap();
        std::os::unix::fs::symlink(&outside, root.join("catalog/escape")).unwrap();
        let fixture = Fixture::open_disposable(&root, false).unwrap();

        for destination in [
            "../../outside",
            "Group/../outside",
            "Group//Repo",
            ".hidden",
            "Group/.hidden",
            "Group/Repo/extra",
            "/tmp/outside",
            "escape/Repo",
        ] {
            assert!(
                catalog_target(&fixture, destination, true).is_err(),
                "accepted unsafe destination: {destination}"
            );
        }
        let valid = catalog_target(&fixture, "Group/Repo", true).unwrap();
        assert_eq!(valid.path, root.join("catalog/Group/Repo"));
        drop(valid);
        drop(fixture);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn catalog_parent_fd_is_pinned_across_path_replacement() {
        let root = private_catalog_fixture();
        let outside = root.join("outside");
        std::fs::create_dir(&outside).unwrap();
        let fixture = Fixture::open_disposable(&root, false).unwrap();
        let target = catalog_target(&fixture, "Group/Repo", true).unwrap();
        let group = root.join("catalog/Group");
        let retired = root.join("catalog/Group-original");

        std::fs::rename(&group, &retired).unwrap();
        std::os::unix::fs::symlink(&outside, &group).unwrap();
        mkdirat(target.parent.fd(), "Repo", Mode::from_raw_mode(0o700)).unwrap();

        assert!(retired.join("Repo").is_dir());
        assert!(!outside.join("Repo").exists());
        drop(target);
        drop(fixture);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn import_cleanup_stays_in_pinned_parent_after_replacement() -> Result<(), Failure> {
        use std::os::unix::fs::symlink;

        let root = private_catalog_fixture();
        let result = (|| -> Result<(), Failure> {
            let fixture = Fixture::open_disposable(&root, false)?;
            let target = catalog_target(&fixture, "Group/Repo", true)?;
            let group = root.join("catalog/Group");
            let retired = root.join("catalog/Group-original");
            let outside = root.join("outside");
            fs::create_dir(&outside)?;
            let stale = format!(".mcp-import-{}", "a".repeat(32));
            let pending = format!(".mcp-import-{}", "b".repeat(32));

            for parent in [&group, &outside] {
                for name in [&stale, &pending] {
                    fs::create_dir(parent.join(name))?;
                    fs::write(parent.join(name).join("sentinel"), b"keep")?;
                }
            }
            fs::rename(&group, &retired)?;
            symlink(&outside, &group)?;

            cleanup_stale_imports(&target.parent)?;
            assert!(outside.join(&stale).join("sentinel").is_file());
            assert!(outside.join(&pending).join("sentinel").is_file());
            assert!(!retired.join(&stale).exists());

            fs::create_dir(retired.join(&pending))?;
            let mut guard = ImportStaging::new(&target.parent, &target.leaf, pending.clone());
            guard.rollback()?;
            assert!(outside.join(&pending).join("sentinel").is_file());
            assert!(!retired.join(&pending).exists());
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }

    #[test]
    fn oversized_merge_plan_preserves_previous_receipt_and_cleans_temp() -> Result<(), Failure> {
        let root = private_catalog_fixture();
        let result = (|| -> Result<(), Failure> {
            let fixture = Fixture::open_disposable(&root, true)?;
            let plan_id = "0123456789abcdef0123456789abcdef";
            let original = serde_json::json!({"status": "prepared", "commit": "abc"});
            save_plan(&fixture, plan_id, &original)?;
            let path = root.join("git-merges").join(format!("{plan_id}.json"));
            let bytes = fs::read(&path)?;
            // Each control character expands to six JSON bytes. The input
            // itself is well below the ceiling, but the encoded form is not.
            let oversized = serde_json::json!({
                "patch": "\u{0001}".repeat(MAX_MERGE_PLAN_BYTES as usize / 6 + 1)
            });
            assert_eq!(
                save_plan(&fixture, plan_id, &oversized)
                    .unwrap_err()
                    .to_string(),
                "merge plan exceeds fixture size limit"
            );
            assert_eq!(fs::read(&path)?, bytes);
            assert_eq!(load_plan(&fixture, plan_id)?, original);
            for raw in [
                br#"{"status":"blocked","status":"prepared"}"#.as_slice(),
                br#"{"receipt":{"commit":"bad","commit":"abc"}}"#.as_slice(),
            ] {
                fs::write(&path, raw)?;
                assert!(load_plan(&fixture, plan_id).is_err());
                assert_eq!(fs::read(&path)?, raw);
            }
            assert_eq!(fs::read_dir(root.join("git-merges"))?.count(), 1);
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }

    #[test]
    fn merge_plan_storage_is_descriptor_relative_and_refuses_symlinks() -> Result<(), Failure> {
        use std::os::unix::fs::{PermissionsExt, symlink};

        let root = private_catalog_fixture();
        let result = (|| -> Result<(), Failure> {
            let outside = root.join("outside");
            fs::create_dir(&outside)?;
            let sentinel = outside.join("sentinel");
            fs::write(&sentinel, b"unchanged")?;
            let plan_id = "0123456789abcdef0123456789abcdef";

            symlink(&outside, root.join("git-merges"))?;
            let fixture = Fixture::open_disposable(&root, false)?;
            assert!(save_plan(&fixture, plan_id, &serde_json::json!({"safe": true})).is_err());
            assert!(load_plan(&fixture, plan_id).is_err());
            assert!(!outside.join(format!("{plan_id}.json")).exists());
            drop(fixture);

            fs::remove_file(root.join("git-merges"))?;
            let directory_path = root.join("git-merges");
            fs::create_dir(&directory_path)?;
            fs::set_permissions(&directory_path, fs::Permissions::from_mode(0o700))?;
            let fixture = Fixture::open_disposable(&root, false)?;
            let linked_id = "abcdef0123456789abcdef0123456789";
            symlink(&sentinel, directory_path.join(format!("{linked_id}.json")))?;
            assert!(load_plan(&fixture, linked_id).is_err());

            let expected = serde_json::json!({"status": "applied", "commit": "abc"});
            save_plan(&fixture, linked_id, &expected)?;
            assert_eq!(load_plan(&fixture, linked_id)?, expected);
            assert_eq!(fs::read(&sentinel)?, b"unchanged");
            drop(fixture);
            Ok(())
        })();
        let _ = fs::remove_dir_all(&root);
        result
    }
}
