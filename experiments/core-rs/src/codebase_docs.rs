#![allow(unused_imports, unused_mut, clippy::unreachable, unreachable_patterns)]
//! Rust port of the Codebase Memory and document-collection MCP tools from
//! `src/mcp_lab/server.py`. Argument validation mirrors FastMCP; domain checks
//! mirror `mcp_lab.codebase` and `mcp_lab.documents`. Native work reuses the
//! shared bounded process runner and the private fixture boundary.
use std::{
    collections::{BTreeMap, BTreeSet},
    env,
    io::Read,
    io::Write,
    os::unix::io::OwnedFd,
    path::{Component, Path, PathBuf},
    process::Command,
    time::Duration,
};

use regex_lite::Regex;
use rustix::{
    fs::{
        AtFlags, FileType, Mode, OFlags, Stat, fstat, mkdirat, open, openat, renameat, statat,
        unlinkat,
    },
    io::Errno,
    process::getuid,
};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};

use crate::{
    Failure, Payload,
    fixture::{Fixture, check_workspace_id},
    native_process,
    project_catalog::{RegisteredGit, fixture_git_command, registered_git},
};

/// Fixed domain error for every codebase/documents tool failure.
#[derive(Debug)]
pub(super) struct CodebaseDocsError(pub String);

impl std::fmt::Display for CodebaseDocsError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(&self.0)
    }
}

impl std::error::Error for CodebaseDocsError {}

fn fail(message: impl Into<String>) -> Failure {
    CodebaseDocsError(message.into()).into()
}

// ---------------------------------------------------------------------------
// Argument parsing (mirrors FastMCP signatures and Python domain checks).
// ---------------------------------------------------------------------------

pub(super) const LIST_PATH: (&str, &str) = ("path", "");
pub(super) const INDEX_MODE: (&str, &str) = ("mode", "fast");
pub(super) const TRACE_DIRECTION: (&str, &str) = ("direction", "both");
pub(super) const GRAPH_LIMIT: (&str, i64) = ("limit", 20);

/// Only an omitted field gets its default. In particular, JSON null is a type error.
pub(super) fn defaulted<'a, T: serde::Deserialize<'a>>(
    args: &'a Map<String, Value>,
    (key, default): (&str, T),
) -> Result<T, serde_json::Error> {
    args.get(key).map_or(Ok(default), T::deserialize)
}

#[allow(dead_code)]
fn string_arg(args: &mut Map<String, Value>, key: &str, required: bool) -> Result<String, Failure> {
    match args.remove(key) {
        None | Some(Value::Null) if !required => Ok(String::new()),
        None | Some(Value::Null) => Err(fail(format!("{key}: Field required"))),
        Some(Value::String(value)) => Ok(value),
        _ => Err(fail(format!("{key}: Input should be a valid string"))),
    }
}

#[allow(dead_code)]
fn optional_string_list(
    args: &mut Map<String, Value>,
    key: &str,
) -> Result<Option<Vec<String>>, Failure> {
    match args.remove(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::Array(items)) => items
            .into_iter()
            .map(|item| match item {
                Value::String(value) => Ok(value),
                _ => Err(fail(format!("{key}: Input should be a valid list"))),
            })
            .collect::<Result<Vec<_>, _>>()
            .map(Some),
        _ => Err(fail(format!("{key}: Input should be a valid list"))),
    }
}

#[allow(dead_code)]
fn required_string_list(args: &mut Map<String, Value>, key: &str) -> Result<Vec<String>, Failure> {
    match args.remove(key) {
        Some(Value::Array(items)) if !items.is_empty() => items
            .into_iter()
            .map(|item| match item {
                Value::String(value) => Ok(value),
                _ => Err(fail(format!("{key}: Input should be a valid list"))),
            })
            .collect(),
        Some(Value::Array(_)) => Err(fail(format!(
            "{key}: at least one coverage path is required"
        ))),
        Some(_) | None => Err(fail(format!("{key}: Field required"))),
    }
}

#[allow(dead_code)]
fn int_arg(
    args: &mut Map<String, Value>,
    key: &str,
    default: i64,
    min: i64,
    max: i64,
) -> Result<i64, Failure> {
    match args.remove(key) {
        None | Some(Value::Null) => Ok(default),
        Some(Value::Number(value)) if value.is_i64() || value.is_u64() => {
            let value = value.as_i64().unwrap_or(i64::MAX);
            if (min..=max).contains(&value) {
                Ok(value)
            } else {
                Err(fail(format!(
                    "{key}: expected an integer from {min} to {max}"
                )))
            }
        }
        _ => Err(fail(format!("{key}: Input should be a valid integer"))),
    }
}

#[allow(dead_code)]
fn bool_arg(args: &mut Map<String, Value>, key: &str, default: bool) -> Result<bool, Failure> {
    match args.remove(key) {
        None | Some(Value::Null) => Ok(default),
        Some(Value::Bool(value)) => Ok(value),
        _ => Err(fail(format!("{key}: Input should be a valid boolean"))),
    }
}

#[allow(dead_code)]
fn enum_arg(
    args: &mut Map<String, Value>,
    key: &str,
    default: &str,
    allowed: &[&str],
) -> Result<String, Failure> {
    match args.remove(key) {
        None | Some(Value::Null) => Ok(default.to_owned()),
        Some(Value::String(value)) if allowed.contains(&value.as_str()) => Ok(value),
        Some(_) | None => Err(fail(format!("{key}: expected {}", allowed.join(", ")))),
    }
}

// ---------------------------------------------------------------------------
// Document collections (port of mcp_lab.documents).
// ---------------------------------------------------------------------------

const DOC_ENV: &str = "MCP_LAB_DOCUMENT_COLLECTIONS_JSON";
const DOC_BASE: &str = "MCP_LAB_DOCUMENT_COLLECTIONS_BASE";
const DOC_MAX_CONFIG: usize = 16 * 1024;
const DOC_MAX_FILE: i64 = 256 * 1024;
const DOC_MAX_PATH: usize = 1024;
const DOC_MAX_PARTS: usize = 32;

static DOC_ID: once_like::Regex = once_like::Regex::new(r"^[a-z][a-z0-9_-]{0,31}$");
static DOC_SENSITIVE: once_like::Regex = once_like::Regex::new(
    r"(?:^|[._-])(?:secrets?|credentials?|passwords?|tokens?|api[_-]?key|private[_-]?key|id_rsa|id_ed25519|kubeconfig)(?:[._-]|$)",
);

const DOC_SUFFIXES: &[&str] = &[
    ".md",
    ".markdown",
    ".txt",
    ".rst",
    ".org",
    ".csv",
    ".tsv",
    ".json",
    ".yaml",
    ".yml",
    ".xml",
    ".html",
    ".htm",
    ".log",
    ".toml",
    ".ini",
    ".conf",
];
const DOC_BLOCKED: &[&str] = &[
    ".git",
    ".beads",
    ".state",
    ".mcp-lab",
    ".ssh",
    ".aws",
    ".azure",
    ".kube",
    "secrets",
    "credentials",
    "node_modules",
];
const DOC_SECRET: &[&str] = &[
    ".env",
    ".envrc",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".git-credentials",
    "credentials.json",
    "secrets.json",
    "id_rsa",
    "id_ed25519",
    "known_hosts",
];
const DOC_SECRET_SUFFIX: &[&str] = &[".pem", ".key", ".p12", ".pfx", ".kubeconfig", ".token"];

/// Minimal lazily-compiled regex holder (regex-lite has no built-in OnceLock).
mod once_like {
    use std::sync::OnceLock;
    pub struct Regex(&'static str, OnceLock<regex_lite::Regex>);
    impl Regex {
        pub const fn new(pattern: &'static str) -> Self {
            Self(pattern, OnceLock::new())
        }
        pub fn is_match(&self, value: &str) -> bool {
            self.1
                .get_or_init(|| regex_lite::Regex::new(self.0).expect("static regex"))
                .is_match(value)
        }
    }
}

fn doc_root(raw: &str) -> Result<PathBuf, Failure> {
    if raw.is_empty() || raw.len() > 1024 || raw.contains('\0') || !Path::new(raw).is_absolute() {
        return Err(fail("collection roots must be explicit absolute paths"));
    }
    let path = Path::new(raw);
    let canonical = path.to_str() == Some(raw)
        && path.components().count() >= 3
        && path != Path::new("/home/admin")
        && !path.components().any(|c| c == Component::ParentDir);
    if !canonical {
        return Err(fail("collection root is too broad or non-canonical"));
    }
    let stat = statat_at(path).map_err(|_| fail("collection root is unavailable"))?;
    if !matches!(FileType::from_raw_mode(stat.st_mode), FileType::Directory) {
        return Err(fail(
            "collection root must be a real directory without symlink components",
        ));
    }
    Ok(path.to_path_buf())
}

fn statat_at(path: &Path) -> Result<Stat, Errno> {
    // Resolve the parent by descriptor and stat the final component no-follow.
    let parent = path.parent().unwrap_or(Path::new("/"));
    let name = path.file_name().ok_or(Errno::NOENT)?;
    let dir = openat_parent(parent)?;
    statat(&dir, name, AtFlags::SYMLINK_NOFOLLOW)
}

fn openat_parent(path: &Path) -> Result<OwnedFd, Errno> {
    // All callers pass absolute state paths. Anchor traversal at /, not at the
    // process working directory, then refuse symlinks in every parent segment.
    let mut fd = open(
        "/",
        OFlags::RDONLY
            .union(OFlags::DIRECTORY)
            .union(OFlags::NOFOLLOW)
            .union(OFlags::CLOEXEC),
        Mode::empty(),
    )?;
    for part in path.components().skip(1) {
        let Component::Normal(part) = part else {
            return Err(Errno::NOTDIR);
        };
        let child = openat(
            &fd,
            part,
            OFlags::RDONLY
                .union(OFlags::DIRECTORY)
                .union(OFlags::NOFOLLOW),
            Mode::empty(),
        )?;
        drop(fd);
        fd = child;
    }
    Ok(fd)
}

fn doc_path_length_valid(value: &str) -> bool {
    // At most four UTF-8 bytes per scalar. Avoid scanning huge invalid input.
    value.len() <= DOC_MAX_PATH * 4
        && (value.len() <= DOC_MAX_PATH || value.chars().nth(DOC_MAX_PATH).is_none())
}

fn doc_parts(value: &str, empty: bool) -> Result<Vec<String>, Failure> {
    if !doc_path_length_valid(value) {
        return Err(fail("path must be a bounded relative path"));
    }
    if value.is_empty() && empty {
        return Ok(Vec::new());
    }
    if value.is_empty() || value.starts_with('/') || value.contains('\\') || value.contains('\0') {
        return Err(fail("path must stay inside the collection"));
    }
    let parts: Vec<&str> = value.split('/').collect();
    if parts.len() > DOC_MAX_PARTS {
        return Err(fail("path has too many components"));
    }
    for part in &parts {
        doc_component(part)?;
    }
    Ok(parts.into_iter().map(str::to_owned).collect())
}

/// Validate one component and retain exactly the same Unicode casefold for
/// suffix checks and sorting in the directory listing.
fn doc_component(part: &str) -> Result<String, Failure> {
    let name = crate::project_name::fold(part);
    if part.is_empty()
        || part == "."
        || part == ".."
        || part.starts_with('.')
        || DOC_BLOCKED.contains(&name.as_str())
        || DOC_SECRET.contains(&name.as_str())
        || part.chars().any(|c| (c as u32) < 32)
    {
        return Err(fail(
            "hidden, credential and metadata paths are not readable",
        ));
    }
    if DOC_SECRET_SUFFIX.iter().any(|s| name.ends_with(s)) || DOC_SENSITIVE.is_match(&name) {
        return Err(fail("credential and key files are not readable"));
    }
    Ok(name)
}

fn doc_configured() -> Result<BTreeMap<String, PathBuf>, Failure> {
    let raw = env::var(DOC_ENV).unwrap_or_default();
    if raw.is_empty() {
        return Ok(BTreeMap::new());
    }
    if raw.len() > DOC_MAX_CONFIG {
        return Err(fail(
            "collection configuration must be a bounded JSON object",
        ));
    }
    let values: Value = serde_json::from_str(&raw)
        .map_err(|_| fail("collection configuration must be a bounded JSON object"))?;
    let map = values
        .as_object()
        .ok_or_else(|| fail("collection configuration must be a bounded JSON object"))?;
    if map.len() > 16 {
        return Err(fail("at most 16 named collections are supported"));
    }
    let base = env::var(DOC_BASE)
        .ok()
        .filter(|s| !s.is_empty())
        .map(|s| doc_root(&s))
        .transpose()?;
    let mut roots: BTreeMap<String, PathBuf> = BTreeMap::new();
    for (name, value) in map {
        if !DOC_ID.is_match(name) {
            return Err(fail("collection names must be lowercase identifiers"));
        }
        let path_str = value
            .as_str()
            .ok_or_else(|| fail("collection roots must be explicit absolute paths"))?;
        let path = doc_root(path_str)?;
        if let Some(base) = &base
            && !path.starts_with(base)
        {
            return Err(fail("collection root is outside its configured base"));
        }
        for old in roots.values() {
            if path == *old || path.starts_with(old) || old.starts_with(&path) {
                return Err(fail("collection roots must not overlap"));
            }
        }
        roots.insert(name.clone(), path);
    }
    Ok(roots)
}

fn doc_collection(name: &str) -> Result<PathBuf, Failure> {
    if !DOC_ID.is_match(name) {
        return Err(fail("invalid collection ID"));
    }
    doc_configured()?
        .get(name)
        .cloned()
        .ok_or_else(|| fail("unknown or unconfigured collection"))
}

/// Open a directory by descriptor relative to the collection root, no-follow.
fn doc_open_dir(root: &Path, parts: &[String]) -> Result<OwnedFd, Failure> {
    let mut fd = open(
        "/",
        OFlags::RDONLY
            .union(OFlags::DIRECTORY)
            .union(OFlags::NOFOLLOW),
        Mode::empty(),
    )
    .map_err(|_| fail("collection directory is unavailable or contains a symlink"))?;
    let walk = root
        .components()
        .skip(1)
        .chain(parts.iter().flat_map(|p| Path::new(p).components()));
    for part in walk {
        let Component::Normal(part) = part else {
            drop(fd);
            return Err(fail(
                "collection directory is unavailable or contains a symlink",
            ));
        };
        let child = openat(
            &fd,
            part,
            OFlags::RDONLY
                .union(OFlags::DIRECTORY)
                .union(OFlags::NOFOLLOW),
            Mode::empty(),
        );
        match child {
            Ok(child) => {
                drop(fd);
                fd = child;
            }
            Err(_) => {
                drop(fd);
                return Err(fail(
                    "collection directory is unavailable or contains a symlink",
                ));
            }
        }
    }
    Ok(fd)
}

pub(super) fn documents_collections() -> Result<Payload, Failure> {
    let collections: Vec<String> = doc_configured()?.keys().cloned().collect();
    Payload::object(json!({ "collections": collections }))
}

fn document_child_budget(path: &str, part_count: usize) -> usize {
    if part_count < DOC_MAX_PARTS {
        DOC_MAX_PATH.saturating_sub(path.chars().count() + usize::from(!path.is_empty()))
    } else {
        0
    }
}

pub(super) fn documents_list(collection_id: &str, path: &str) -> Result<Payload, Failure> {
    let root = doc_collection(collection_id)?;
    let parts = doc_parts(path, true)?;
    let max_child_length = document_child_budget(path, parts.len());
    let fd = doc_open_dir(&root, &parts)?;
    let (entries, truncated) = list_document_entries(fd, max_child_length)?;
    Payload::object(json!({
        "collection_id": collection_id,
        "path": path,
        "entries": entries,
        "truncated": truncated,
    }))
}

fn list_document_entries(
    fd: OwnedFd,
    max_child_length: usize,
) -> Result<(Vec<Value>, bool), Failure> {
    let mut entries: Vec<(String, Value)> = Vec::new();
    let mut truncated = false;
    let dir = rustix::fs::Dir::read_from(&fd);
    let dir = match dir {
        Ok(dir) => dir,
        Err(_) => {
            drop(fd);
            return Err(fail("collection directory is unavailable"));
        }
    };
    let mut scanned = 0;
    for entry in dir {
        if scanned >= 5000 || entries.len() >= 200 {
            truncated = true;
            break;
        }
        let Ok(entry) = entry else {
            continue;
        };
        let filename = entry.file_name();
        // Dir includes dot entries, unlike Python scandir.
        if matches!(filename.to_bytes(), b"." | b"..") {
            continue;
        }
        scanned += 1;
        // Never advertise a lossy alias for an inaccessible Linux filename.
        let Ok(name) = filename.to_str() else {
            continue;
        };
        // A directory entry cannot contain a slash or NUL. The collection
        // contract still rejects backslashes and enforces the path budget.
        if name.chars().count() > max_child_length.min(DOC_MAX_PATH) || name.contains('\\') {
            continue;
        }
        let is_dir = matches!(entry.file_type(), rustix::fs::FileType::Directory);
        // Reject only ASCII nondoc names here. Unicode casefolding can change
        // a suffix, and directory names do not need a document suffix.
        if !is_dir
            && name.is_ascii()
            && !DOC_SUFFIXES.iter().any(|suffix| {
                name.as_bytes()
                    .get(name.len().saturating_sub(suffix.len())..)
                    .is_some_and(|tail| tail.eq_ignore_ascii_case(suffix.as_bytes()))
            })
        {
            continue;
        }
        let Ok(folded) = doc_component(name) else {
            continue;
        };
        let allowed_suffix = DOC_SUFFIXES.iter().any(|suffix| folded.ends_with(suffix));
        if !allowed_suffix && !is_dir {
            continue;
        }
        let stat = match rustix::fs::statat(&fd, entry.file_name(), AtFlags::SYMLINK_NOFOLLOW) {
            Ok(stat) => stat,
            Err(_) => {
                drop(fd);
                return Err(fail("collection changed while listing"));
            }
        };
        if matches!(FileType::from_raw_mode(stat.st_mode), FileType::Directory) {
            entries.push((folded, json!({ "name": name, "kind": "directory" })));
        } else if matches!(FileType::from_raw_mode(stat.st_mode), FileType::RegularFile)
            && stat.st_nlink == 1
            && allowed_suffix
        {
            entries.push((
                folded,
                json!({
                    "name": name,
                    "kind": "file",
                    "size_bytes": stat.st_size,
                    "readable": stat.st_size <= DOC_MAX_FILE,
                }),
            ));
        }
    }
    drop(fd);
    entries.sort_by(|(left_key, left), (right_key, right)| {
        left_key
            .cmp(right_key)
            .then_with(|| left["name"].as_str().cmp(&right["name"].as_str()))
    });
    Ok((
        entries.into_iter().map(|(_, entry)| entry).collect(),
        truncated,
    ))
}

fn read_document_data(mut file: std::fs::File, before: &Stat) -> Result<Vec<u8>, Failure> {
    let size = usize::try_from(before.st_size)
        .ok()
        .filter(|&size| size <= DOC_MAX_FILE as usize)
        .ok_or_else(|| fail("document exceeds the 256 KiB read limit"))?;
    // Reserve the one-byte overflow probe as well as the validated file size.
    let mut data = Vec::with_capacity(size + 1);
    (&mut file)
        .take((DOC_MAX_FILE + 1) as u64)
        .read_to_end(&mut data)
        .map_err(|_| fail("document is unavailable, unsafe or unreadable"))?;
    if data.len() as i64 > DOC_MAX_FILE {
        return Err(fail("document exceeds the 256 KiB read limit"));
    }
    let after = fstat(&file).map_err(|_| fail("document is unavailable, unsafe or unreadable"))?;
    if data.len() as i64 != after.st_size || !crate::fixture::same_file_version(before, &after) {
        return Err(fail("document changed while being read"));
    }
    Ok(data)
}

pub(super) fn documents_read(collection_id: &str, path: &str) -> Result<Payload, Failure> {
    let root = doc_collection(collection_id)?;
    let parts = doc_parts(path, false)?;
    let name = parts
        .last()
        .ok_or_else(|| fail("only allowlisted UTF-8 text formats are readable"))?;
    let folded = crate::project_name::fold(name);
    let suffix_ok = DOC_SUFFIXES.iter().any(|suffix| folded.ends_with(suffix));
    if !suffix_ok {
        return Err(fail("only allowlisted UTF-8 text formats are readable"));
    }
    let parent_parts = &parts[..parts.len() - 1];
    let parent = doc_open_dir(&root, parent_parts)?;
    let fd = openat(
        &parent,
        name.as_bytes(),
        OFlags::RDONLY
            .union(OFlags::NOFOLLOW)
            .union(OFlags::NONBLOCK),
        Mode::empty(),
    )
    .map_err(|_| fail("document is unavailable, unsafe or unreadable"))?;
    drop(parent);
    let before = fstat(&fd).map_err(|_| fail("document is unavailable, unsafe or unreadable"))?;
    if !matches!(
        FileType::from_raw_mode(before.st_mode),
        FileType::RegularFile
    ) || before.st_nlink != 1
    {
        drop(fd);
        return Err(fail("only regular single-link documents can be read"));
    }
    let data = read_document_data(std::fs::File::from(fd), &before)?;
    if data.contains(&0) {
        return Err(fail("binary documents are not readable as text"));
    }
    let content = String::from_utf8(data).map_err(|_| fail("document is not valid UTF-8 text"))?;
    let sha = Sha256::digest(content.as_bytes());
    Payload::object(json!({
        "collection_id": collection_id,
        "path": path,
        "size_bytes": content.len(),
        "sha256": crate::lower_hex(&sha),
        "content": content,
    }))
}

// ---------------------------------------------------------------------------
// Codebase Memory (port of mcp_lab.codebase).
// ---------------------------------------------------------------------------

const CBM_SCHEMA: i64 = 1;
const CBM_MAX_RECEIPT: i64 = 64 * 1024;
const CBM_MAX_OUTPUT: usize = 2 * 1024 * 1024;
const CBM_MODES: &[&str] = &["fast", "moderate", "full"];
const CBM_TIMEOUT: Duration = Duration::from_secs(90);
const CBM_INDEX_TIMEOUT: Duration = Duration::from_secs(900);

static CBM_SHA256: once_like::Regex = once_like::Regex::new(r"^[0-9a-f]{64}$");
static CBM_GIT_SHA: once_like::Regex = once_like::Regex::new(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$");

fn git_snapshot(repository: &RegisteredGit) -> Result<Value, Failure> {
    // Use the same restricted Git boundary as the workspace status adapter.
    // Git status may run configured filters, so validate before mounting the
    // worktree and reject gitlinks before examining its contents.
    repository.check_status_config(Duration::from_secs(10))?;
    crate::git_worktree::check_repository_index(repository)
        .map_err(|_| fail("Git index is unsafe or unavailable"))?;
    let head = repository.verified_head(Duration::from_secs(10), true)?;
    let mut command = fixture_git_command(
        &repository.path,
        &repository.gitdir,
        Some(&repository.worktree),
    )?;
    command.args(["status", "--porcelain=v1", "--untracked-files=normal"]);
    let status = native_process::bounded_utf8(
        &mut command,
        &[repository.gitdir.fd(), repository.worktree.fd()],
        Duration::from_secs(20),
        CBM_MAX_OUTPUT,
    )
    .map_err(|_| fail("Git working tree failed"))?;
    if status.returncode != 0 {
        return Err(fail("Git working tree failed"));
    }
    let status = status
        .stdout
        .trim_matches(crate::python_text::is_whitespace);
    let status_sha = crate::lower_hex(&Sha256::digest(status.as_bytes()));
    Ok(json!({
        "head_sha": head,
        "clean": status.is_empty(),
        "status_sha256": status_sha,
        "status_preview": status.chars().take(2000).collect::<String>(),
    }))
}

fn project_id_for(workspace: &Path) -> String {
    let digest = Sha256::digest(workspace.to_string_lossy().as_bytes());
    format!("mcp-lab-{}", &crate::lower_hex(&digest)[..16])
}

fn cbm_state(product: &Path, workspace: &Path) -> (PathBuf, PathBuf, PathBuf) {
    let state = product.join(".state").join("codebase-memory");
    let receipts = state.join("receipts");
    let project_id = project_id_for(workspace);
    (
        state,
        receipts.join(format!("{project_id}.json")),
        receipts.join(format!("{project_id}.lock")),
    )
}

fn validate_receipt(data: &Value) -> Result<(), Failure> {
    let required: &[&str] = &[
        "schema_version",
        "project_id",
        "canonical_root",
        "git_head_sha",
        "working_tree_clean",
        "working_tree_status_sha256",
        "codebase_memory_version",
        "codebase_memory_artifact_sha256",
        "codebase_memory_binary_sha256",
        "index_mode",
        "indexed_at",
        "coverage",
    ];
    let map = data
        .as_object()
        .ok_or_else(|| fail("Codebase Memory receipt fields do not match schema version 1"))?;
    if map.len() != required.len() || !required.iter().all(|k| map.contains_key(*k)) {
        return Err(fail(
            "Codebase Memory receipt fields do not match schema version 1",
        ));
    }
    if map["schema_version"].as_i64() != Some(CBM_SCHEMA) {
        return Err(fail("Codebase Memory receipt has an unsupported schema"));
    }
    let project_id = map["project_id"]
        .as_str()
        .ok_or_else(|| fail("Codebase Memory receipt has an invalid project identity"))?;
    if !Regex::new(r"^mcp-lab-[0-9a-f]{16}$")
        .unwrap()
        .is_match(project_id)
    {
        return Err(fail(
            "Codebase Memory receipt has an invalid project identity",
        ));
    }
    let root = map["canonical_root"]
        .as_str()
        .ok_or_else(|| fail("Codebase Memory receipt has an invalid canonical root"))?;
    if !Path::new(root).is_absolute() {
        return Err(fail(
            "Codebase Memory receipt has an invalid canonical root",
        ));
    }
    let head = map["git_head_sha"]
        .as_str()
        .ok_or_else(|| fail("Codebase Memory receipt has an invalid Git HEAD"))?;
    if !CBM_GIT_SHA.is_match(head) {
        return Err(fail("Codebase Memory receipt has an invalid Git HEAD"));
    }
    if map["working_tree_clean"].as_bool() != Some(true) {
        return Err(fail(
            "Codebase Memory receipt does not describe a clean working tree",
        ));
    }
    let empty_sha = crate::lower_hex(&Sha256::digest([]));
    if map["working_tree_status_sha256"].as_str() != Some(empty_sha.as_str()) {
        return Err(fail(
            "clean Codebase Memory receipt has an invalid working-tree digest",
        ));
    }
    for key in [
        "codebase_memory_artifact_sha256",
        "codebase_memory_binary_sha256",
    ] {
        let value = map[key]
            .as_str()
            .ok_or_else(|| fail(format!("Codebase Memory receipt has an invalid {key}")))?;
        if !CBM_SHA256.is_match(value) {
            return Err(fail(format!(
                "Codebase Memory receipt has an invalid {key}"
            )));
        }
    }
    let version = map["codebase_memory_version"]
        .as_str()
        .ok_or_else(|| fail("Codebase Memory receipt has an invalid component version"))?;
    if version.is_empty() || version.len() > 64 {
        return Err(fail(
            "Codebase Memory receipt has an invalid component version",
        ));
    }
    let mode = map["index_mode"]
        .as_str()
        .ok_or_else(|| fail("Codebase Memory receipt has an invalid index mode"))?;
    if !CBM_MODES.contains(&mode) {
        return Err(fail("Codebase Memory receipt has an invalid index mode"));
    }
    let indexed_at = map["indexed_at"]
        .as_str()
        .ok_or_else(|| fail("Codebase Memory receipt has an invalid index timestamp"))?;
    if !indexed_at.ends_with('Z') && !indexed_at.contains('+') {
        return Err(fail(
            "Codebase Memory receipt timestamp must include a timezone",
        ));
    }
    let coverage = map["coverage"]
        .as_object()
        .ok_or_else(|| fail("Codebase Memory receipt must contain verified coverage"))?;
    if coverage.is_empty() {
        return Err(fail(
            "Codebase Memory receipt must contain verified coverage",
        ));
    }
    for (path, result) in coverage {
        if path.is_empty() || path.contains('\0') || path.contains('\\') || path.starts_with('-') {
            return Err(fail(
                "Codebase Memory receipt contains unsafe or unverified coverage",
            ));
        }
        if result.as_str() != Some("metadata_match") {
            return Err(fail(
                "Codebase Memory receipt contains unsafe or unverified coverage",
            ));
        }
        let relative = Path::new(path);
        if relative.is_absolute()
            || relative.components().any(|c| c == Component::ParentDir)
            || relative.to_string_lossy().into_owned() != *path
        {
            return Err(fail(
                "Codebase Memory receipt contains unsafe coverage path",
            ));
        }
    }
    Ok(())
}

fn read_receipt(path: &Path) -> Result<Option<Value>, Failure> {
    // Open once, then validate the exact object that will be read.
    let fd = match openat_at(path) {
        Ok(fd) => fd,
        Err(Errno::NOENT) => return Ok(None),
        Err(_) => {
            return Err(fail(
                "Codebase Memory receipt cannot be safely opened (symlink or permission error)",
            ));
        }
    };
    let stat = fstat(&fd).map_err(|_| fail("Codebase Memory receipt cannot be safely read"))?;
    if !matches!(FileType::from_raw_mode(stat.st_mode), FileType::RegularFile) {
        return Err(fail("Codebase Memory receipt is not a regular file"));
    }
    if stat.st_uid != getuid().as_raw() {
        return Err(fail(
            "Codebase Memory receipt is not owned by the current user",
        ));
    }
    if stat.st_mode & 0o777 != 0o600 {
        return Err(fail(
            "Codebase Memory receipt must have exact owner-only mode 0600",
        ));
    }
    if !(0..=CBM_MAX_RECEIPT).contains(&stat.st_size) {
        return Err(fail("Codebase Memory receipt exceeds its size limit"));
    }
    let file = std::fs::File::from(fd);
    let data = read_receipt_bytes(&file, stat.st_size as usize)?;
    let after = fstat(&file).map_err(|_| fail("Codebase Memory receipt cannot be safely read"))?;
    if data.len() as i64 != stat.st_size || !crate::fixture::same_file_version(&stat, &after) {
        return Err(fail("Codebase Memory receipt changed while being read"));
    }
    let value: Value = serde_json::from_slice(&data)
        .map_err(|_| fail("Codebase Memory receipt is malformed UTF-8 JSON"))?;
    validate_receipt(&value)?;
    Ok(Some(value))
}

// Cap the actual read, not only the pre-open stat: a receipt may grow or
// be replaced between inspection and reading.
fn read_receipt_bytes(reader: impl Read, initial_size: usize) -> Result<Vec<u8>, Failure> {
    let mut data = Vec::with_capacity(initial_size.min(CBM_MAX_RECEIPT as usize));
    reader
        .take(CBM_MAX_RECEIPT as u64 + 1)
        .read_to_end(&mut data)
        .map_err(|_| fail("Codebase Memory receipt cannot be safely read"))?;
    if data.len() as i64 > CBM_MAX_RECEIPT {
        return Err(fail("Codebase Memory receipt exceeds its size limit"));
    }
    Ok(data)
}

fn openat_at(path: &Path) -> Result<OwnedFd, Errno> {
    let parent = path.parent().unwrap_or(Path::new("/"));
    let name = path.file_name().ok_or(Errno::NOENT)?;
    let dir = openat_parent(parent)?;
    openat(
        &dir,
        name,
        OFlags::RDONLY
            .union(OFlags::NOFOLLOW)
            .union(OFlags::NONBLOCK)
            .union(OFlags::CLOEXEC),
        Mode::empty(),
    )
}

fn coverage_path(workspace: &Path, value: &str) -> Result<String, Failure> {
    if value.trim().is_empty() || value.contains('\0') || value.contains('\\') {
        return Err(fail("coverage paths must be repository-relative"));
    }
    let relative = Path::new(value);
    if relative.is_absolute()
        || relative.components().any(|c| c == Component::ParentDir)
        || value.starts_with('-')
    {
        return Err(fail(format!("unsafe coverage path: {value}")));
    }
    let mut current = workspace.to_path_buf();
    for part in relative.components() {
        let Component::Normal(part) = part else {
            return Err(fail(format!("unsafe coverage path: {value}")));
        };
        current.push(part);
        if current
            .symlink_metadata()
            .map(|m| m.file_type().is_symlink())
            .unwrap_or(false)
        {
            return Err(fail(format!("coverage path crosses a symlink: {value}")));
        }
    }
    if !current.exists() {
        return Err(fail(format!(
            "coverage path does not exist or cannot resolve safely: {value}"
        )));
    }
    // The path came from a UTF-8 &str; retain its spelling without a second copy.
    Ok(value.to_owned())
}

fn dedup_coverage(mut paths: Vec<String>) -> Vec<String> {
    if paths.len() < 2 {
        return paths;
    }
    // Borrow the existing strings; only record duplicate positions. The
    // original vector and its first-occurrence order are preserved.
    let duplicates = {
        let mut seen = BTreeSet::new();
        paths
            .iter()
            .enumerate()
            .filter_map(|(index, path)| (!seen.insert(path.as_str())).then_some(index))
            .collect::<Vec<_>>()
    };
    if duplicates.is_empty() {
        return paths;
    }
    let mut duplicates = duplicates.into_iter().peekable();
    let mut index = 0;
    paths.retain(|_| {
        let keep = duplicates.peek() != Some(&index);
        if !keep {
            duplicates.next();
        }
        index += 1;
        keep
    });
    paths
}

fn hash_component_binary(path: &Path, size: u64) -> Result<String, Failure> {
    if !(1..=512 * 1024 * 1024).contains(&size) {
        return Err(fail("invalid Codebase Memory binary size"));
    }
    crate::developer_components::verified_binary_sha256(path, size)
}

/// Live registries and the product state root are distinct directories.
pub(super) fn live_product_root() -> Result<PathBuf, Failure> {
    let root = env::var_os("MCP_LAB_ROOT")
        .map(PathBuf::from)
        .filter(|root| root.is_absolute() && root != Path::new("/"))
        .ok_or_else(|| fail("missing or invalid live MCP Lab product root"))?;
    Ok(root)
}

// Resolve a pinned component in the bundled directory when present, otherwise
// use the product's private component store. Never follow directory symlinks.
fn component_target(
    product: &Path,
    bundled: Option<&Path>,
    version: &str,
    arch: &str,
) -> Result<PathBuf, Failure> {
    let suffix = Path::new("codebase-memory")
        .join(version)
        .join(arch.replace('/', "_"));
    if let Some(bundled) = bundled {
        if !bundled.is_absolute() {
            return Err(fail("invalid bundled component directory"));
        }
        let target = bundled.join(&suffix);
        match openat_parent(&target) {
            Ok(_) => return Ok(target),
            Err(Errno::NOENT) => (),
            Err(_) => return Err(fail("unsafe bundled component directory")),
        }
    }
    let target = product.join(".state").join("components").join(suffix);
    openat_parent(&target).map_err(|_| fail("Codebase Memory is not installed"))?;
    Ok(target)
}

fn installed_binary(product: &Path) -> Result<(PathBuf, String, String, String), Failure> {
    // Fixture products must remain independent of live operator settings.
    let live = env::var_os("MCP_LAB_ROOT").is_some_and(|root| Path::new(&root) == product);
    let manifest = if live {
        env::var_os("MCP_LAB_COMPONENTS_MANIFEST")
            .map(PathBuf::from)
            .unwrap_or_else(|| product.join("versions").join("components.lock.json"))
    } else {
        product.join("versions").join("components.lock.json")
    };
    if !manifest.is_absolute() {
        return Err(fail("invalid component manifest path"));
    }
    let manifest = crate::developer_components::read_component_json(
        &manifest,
        crate::developer_components::MAX_COMPONENT_MANIFEST,
    )
    .map_err(|_| {
        fail("Codebase Memory is not installed; run mcp-lab components install codebase-memory")
    })?;
    let components = manifest["components"]
        .as_array()
        .ok_or_else(|| fail("Codebase Memory is not installed"))?;
    let component = components
        .iter()
        .find(|c| c["id"].as_str() == Some("codebase-memory"))
        .ok_or_else(|| fail("Codebase Memory is not installed"))?;
    let version = component["version"]
        .as_str()
        .filter(|value| {
            let bytes = value.as_bytes();
            (1..=64).contains(&bytes.len())
                && bytes[0].is_ascii_alphanumeric()
                && bytes
                    .iter()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'+' | b'_' | b'-'))
        })
        .ok_or_else(|| fail("Codebase Memory is not installed"))?;
    let arch = match (std::env::consts::OS, std::env::consts::ARCH) {
        ("linux", "x86_64") => "linux/amd64",
        ("linux", "aarch64") => "linux/arm64",
        _ => return Err(fail("unsupported host platform")),
    };
    let artifacts = component["artifacts"]
        .as_object()
        .ok_or_else(|| fail("Codebase Memory is not installed"))?;
    let artifact = artifacts
        .get(arch)
        .ok_or_else(|| fail("Codebase Memory is not installed"))?;
    let artifact_sha = artifact["sha256"]
        .as_str()
        .ok_or_else(|| fail("Codebase Memory is not installed"))?;
    let bundled = if live {
        env::var_os("MCP_LAB_BUNDLED_COMPONENTS_DIR").map(PathBuf::from)
    } else {
        None
    };
    let target = component_target(product, bundled.as_deref(), version, arch)?;
    let binary = target.join("bin").join("codebase-memory-mcp");
    let receipt = target.join("install.json");
    let receipt = crate::developer_components::read_component_json(
        &receipt,
        crate::developer_components::MAX_COMPONENT_RECEIPT,
    )
    .map_err(|_| fail("Codebase Memory is not installed"))?;
    let expected = json!({
        "schema_version": 2,
        "component_id": "codebase-memory",
        "version": version,
        "platform": arch,
        "artifact_sha256": artifact_sha,
        "binary_path": "bin/codebase-memory-mcp",
    });
    let obj = receipt
        .as_object()
        .ok_or_else(|| fail("Codebase Memory is not installed"))?;
    for (k, v) in expected.as_object().unwrap() {
        if obj.get(k) != Some(v) {
            return Err(fail("Codebase Memory is not installed"));
        }
    }
    let binary_sha = receipt["binary_sha256"]
        .as_str()
        .ok_or_else(|| fail("Codebase Memory is not installed"))?;
    if !CBM_SHA256.is_match(binary_sha) {
        return Err(fail("Codebase Memory is not installed"));
    }
    let size = receipt["binary_size_bytes"]
        .as_u64()
        .ok_or_else(|| fail("missing Codebase Memory binary size"))?;
    if hash_component_binary(&binary, size)? != binary_sha {
        return Err(fail("Codebase Memory is not installed"));
    }
    Ok((
        binary,
        version.to_owned(),
        artifact_sha.to_owned(),
        binary_sha.to_owned(),
    ))
}

// Create private runtime directories through pinned descriptors. Never chmod or
// follow an existing path that belongs to another user.
fn private_child_dir(parent: &OwnedFd, name: &str) -> Result<OwnedFd, Failure> {
    match mkdirat(parent, name, Mode::from_raw_mode(0o700)) {
        Ok(()) | Err(Errno::EXIST) => (),
        Err(_) => return Err(fail("cannot create private Codebase Memory directory")),
    }
    let dir = openat(
        parent,
        name,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(|_| fail("unsafe Codebase Memory directory"))?;
    let info = fstat(&dir).map_err(|_| fail("cannot inspect Codebase Memory directory"))?;
    // A setgid parent may cause Linux to inherit setgid on a new directory.
    // The group and other permission bits must still be zero.
    if info.st_uid != getuid().as_raw() || !matches!(info.st_mode & 0o7777, 0o700 | 0o2700) {
        return Err(fail(
            "Codebase Memory directory must be owned by the current user with mode 0700 or 2700",
        ));
    }
    Ok(dir)
}

struct ScoutGitConfig {
    directory: OwnedFd,
    name: String,
    path: PathBuf,
}

impl Drop for ScoutGitConfig {
    fn drop(&mut self) {
        let _ = unlinkat(&self.directory, self.name.as_str(), AtFlags::empty());
    }
}

struct ScoutRuntime {
    home: PathBuf,
    cache: PathBuf,
    runtime: PathBuf,
    git_config: ScoutGitConfig,
}

fn scout_runtime(product: &Path, workspace: &Path) -> Result<ScoutRuntime, Failure> {
    let state_parent = openat_parent(&product.join(".state"))
        .map_err(|_| fail("cannot open private Codebase Memory state root"))?;
    let state = private_child_dir(&state_parent, "codebase-memory")?;
    let state_path = product.join(".state/codebase-memory");
    private_child_dir(&state, "receipts")?;
    private_child_dir(&state, "home")?;
    private_child_dir(&state, "cache")?;
    let normal_runtime = state_path.join("runtime");
    // Upstream uses Unix sockets under this path. Keep it short enough for
    // its socket suffix, as the Python adapter does.
    let (runtime, runtime_fd) = if normal_runtime.as_os_str().as_encoded_bytes().len() <= 48 {
        let fd = private_child_dir(&state, "runtime")?;
        (normal_runtime, fd)
    } else {
        let tmp = openat_parent(Path::new("/tmp"))
            .map_err(|_| fail("cannot open Codebase Memory temporary directory"))?;
        let digest = crate::lower_hex(&Sha256::digest(product.as_os_str().as_encoded_bytes()));
        let name = format!("mcp-lab-cbm-{}-{}", getuid().as_raw(), &digest[..16]);
        let fd = private_child_dir(&tmp, &name)?;
        (Path::new("/tmp").join(name), fd)
    };
    let workspace_text = workspace
        .to_str()
        .filter(|s| !s.chars().any(|c| c.is_control()))
        .ok_or_else(|| fail("invalid Codebase Memory workspace path"))?;
    let escaped = workspace_text.replace('\\', "\\\\").replace('"', "\\\"");
    let name = format!("safe-{}.gitconfig", uuid::Uuid::new_v4().simple());
    let fd = openat(
        &runtime_fd,
        name.as_str(),
        OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::from_raw_mode(0o600),
    )
    .map_err(|_| fail("cannot create private Codebase Memory Git configuration"))?;
    let config = ScoutGitConfig {
        directory: runtime_fd,
        path: runtime.join(&name),
        name,
    };
    let mut file = std::fs::File::from(fd);
    file.write_all(
        format!("[core]\n\tfsmonitor = false\n[safe]\n\tdirectory = \"{escaped}\"\n").as_bytes(),
    )?;
    drop(file);
    Ok(ScoutRuntime {
        home: state_path.join("home"),
        cache: state_path.join("cache"),
        runtime,
        git_config: config,
    })
}

fn cbm_run(
    product: &Path,
    binary: &Path,
    workspace: &Path,
    tool: &str,
    arguments: Value,
    timeout: Duration,
) -> Result<Value, Failure> {
    let profile = match tool {
        "index_repository" => "all",
        "index_status" | "check_index_coverage" | "search_graph" | "trace_path" => "scout",
        _ => {
            return Err(fail(format!(
                "unsupported Codebase Memory operation: {tool}"
            )));
        }
    };
    let runtime = scout_runtime(product, workspace)?;
    let mut command = Command::new(binary);
    command
        .arg(format!("--tool-profile={profile}"))
        .args(["cli", "--quiet", "--json", tool])
        .arg(serde_json::to_string(&arguments).unwrap())
        .current_dir(workspace)
        .env_clear()
        .env("PATH", "/usr/bin:/bin")
        .env("HOME", &runtime.home)
        .env("TMPDIR", &runtime.runtime)
        .env("CBM_CACHE_DIR", &runtime.cache)
        .env("CBM_RUNTIME_DIR", &runtime.runtime)
        .env("CBM_ALLOWED_ROOT", workspace)
        .env("CBM_LOG_LEVEL", "warn")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .env("GIT_CONFIG_GLOBAL", &runtime.git_config.path)
        .env("GIT_OPTIONAL_LOCKS", "0")
        .env("GIT_TERMINAL_PROMPT", "0");
    let output = native_process::bounded(&mut command, &[], timeout, CBM_MAX_OUTPUT)
        .map_err(|_| fail(format!("Codebase Memory {tool} failed")))?;
    if output.returncode != 0 {
        return Err(fail(format!(
            "Codebase Memory {tool} failed (exit {})",
            output.returncode
        )));
    }
    serde_json::from_str(&output.stdout)
        .map_err(|_| fail(format!("Codebase Memory {tool} returned invalid JSON")))
}

fn validate_coverage_response(paths: &[String], raw: &Value) -> Result<(), Failure> {
    if paths.is_empty() {
        return Ok(());
    }
    if paths.len() > 128 {
        return Err(fail(
            "at most 128 exact coverage paths can be checked in one request",
        ));
    }
    let mut remaining: BTreeSet<&str> = paths.iter().map(String::as_str).collect();
    if remaining.len() != paths.len() {
        return Err(fail(
            "requested Codebase Memory coverage paths must be unique",
        ));
    }
    if raw["paths"].as_array().is_none() {
        return Err(fail(
            "Codebase Memory coverage response has no path results",
        ));
    }
    let metadata = &raw["metadata"];
    if metadata["generation_matches"].as_bool() != Some(true)
        || metadata["hash_records_complete"].as_bool() != Some(true)
        || raw["path_total"].as_i64() != Some(paths.len() as i64)
        || raw["path_returned"].as_i64() != Some(paths.len() as i64)
        || raw["path_has_more"].as_bool() != Some(false)
    {
        return Err(fail(
            "Codebase Memory coverage metadata or exact path totals are incomplete or do not match the request",
        ));
    }
    let rows = raw["paths"].as_array().unwrap();
    if rows.len() != paths.len() {
        return Err(fail(
            "Codebase Memory coverage must return exactly one row per requested path",
        ));
    }
    for item in rows {
        let path = item["path"]
            .as_str()
            .ok_or_else(|| fail("Codebase Memory coverage contains a malformed path row"))?;
        if !remaining.remove(path) {
            let kind = if paths.iter().any(|requested| requested == path) {
                "a duplicate"
            } else {
                "an unrequested"
            };
            return Err(fail(format!(
                "Codebase Memory coverage returned {kind} path: {path}"
            )));
        }
        if item["requested_path"].as_str() != Some(path) {
            return Err(fail(format!(
                "Codebase Memory coverage request/path mismatch for {path}"
            )));
        }
        if item["freshness"].as_str() != Some("metadata_match")
            || item["status"].as_str() != Some("no_recorded_issue")
        {
            return Err(fail(format!(
                "Codebase Memory coverage is not fresh and complete for {path}"
            )));
        }
    }
    Ok(())
}

fn coverage_status_map(
    product: &Path,
    binary: &Path,
    workspace: &Path,
    project_id: &str,
    paths: &[String],
) -> Result<(), Failure> {
    if paths.is_empty() {
        return Ok(());
    }
    if paths.len() > 128 {
        return Err(fail(
            "at most 128 exact coverage paths can be checked in one request",
        ));
    }
    if BTreeSet::<&String>::from_iter(paths.iter()).len() != paths.len() {
        return Err(fail(
            "requested Codebase Memory coverage paths must be unique",
        ));
    }
    let raw = cbm_run(
        product,
        binary,
        workspace,
        "check_index_coverage",
        json!({
            "project": project_id,
            "paths": paths,
            "path_limit": paths.len(),
            "format": "json",
        }),
        CBM_TIMEOUT,
    )?;
    validate_coverage_response(paths, &raw)
}

fn index_status_resolved(
    product: &Path,
    repository: &RegisteredGit,
    coverage_paths: &[String],
) -> Result<(Value, Option<PathBuf>), Failure> {
    let workspace = &repository.path;
    let receipt_path = cbm_state(product, workspace).1;
    let receipt = read_receipt(&receipt_path)?;
    let receipt = match receipt {
        None => {
            return Ok((
                json!({ "status": "missing", "fresh": false, "reasons": ["no_index_receipt"] }),
                None,
            ));
        }
        Some(receipt) => receipt,
    };
    let mut reasons: Vec<String> = Vec::new();
    let installed = installed_binary(product).ok();
    if installed.is_none() {
        reasons.push("component_unavailable".to_owned());
    }
    let project_id = project_id_for(workspace);
    if receipt["canonical_root"].as_str() != Some(workspace.to_string_lossy().as_ref()) {
        reasons.push("workspace_root_mismatch".to_owned());
    }
    if receipt["project_id"].as_str() != Some(project_id.as_str()) {
        reasons.push("project_id_mismatch".to_owned());
    }
    if receipt["working_tree_clean"].as_bool() != Some(true) {
        reasons.push("receipt_not_clean".to_owned());
    }
    if let Some((_, version, artifact_sha, binary_sha)) = installed.as_ref() {
        if receipt["codebase_memory_version"].as_str() != Some(version.as_str()) {
            reasons.push("component_version_mismatch".to_owned());
        }
        if receipt["codebase_memory_artifact_sha256"].as_str() != Some(artifact_sha.as_str()) {
            reasons.push("component_artifact_mismatch".to_owned());
        }
        if receipt["codebase_memory_binary_sha256"].as_str() != Some(binary_sha.as_str()) {
            reasons.push("component_binary_mismatch".to_owned());
        }
    }
    let snapshot = git_snapshot(repository)?;
    if snapshot["clean"].as_bool() != Some(true) {
        reasons.push("working_tree_dirty".to_owned());
    }
    if receipt["git_head_sha"].as_str() != snapshot["head_sha"].as_str() {
        reasons.push("git_revision_mismatch".to_owned());
    }
    if receipt["working_tree_status_sha256"].as_str() != snapshot["status_sha256"].as_str() {
        reasons.push("working_tree_state_mismatch".to_owned());
    }
    let requested = dedup_coverage(coverage_paths.to_vec());
    if requested.len() > 128 {
        return Err(fail(
            "at most 128 exact coverage paths can be checked in one request",
        ));
    }
    if !requested.is_empty() && reasons.is_empty() {
        for path in &requested {
            if receipt["coverage"][path].as_str() != Some("metadata_match") {
                reasons.push(format!("coverage_not_recorded:{path}"));
            }
        }
        if reasons.is_empty() {
            let (binary, ..) = installed
                .as_ref()
                .ok_or_else(|| fail("verified Codebase Memory binary is unavailable"))?;
            let _ = coverage_status_map(product, binary, workspace, &project_id, &requested)
                .map_err(|_| {
                    reasons.extend(requested.iter().map(|p| format!("coverage_stale:{p}")))
                });
        }
    }
    let fresh = reasons.is_empty();
    Ok((
        json!({
            "status": if fresh { "fresh" } else { "stale" },
            "fresh": fresh,
            "reasons": reasons,
            "receipt": receipt,
        }),
        if fresh {
            installed.map(|(binary, ..)| binary)
        } else {
            None
        },
    ))
}

pub(super) fn codebase_status(
    fixture: &Fixture<'_>,
    workspace_id: &str,
    coverage_paths: Option<Vec<String>>,
) -> Result<Payload, Failure> {
    check_workspace_id(workspace_id)
        .map_err(|_| fail("unknown or unavailable registered workspace"))?;
    let repository = registered_git(fixture, workspace_id)?;
    let product = if fixture.is_live() {
        live_product_root()?
    } else {
        fixture.path().to_path_buf()
    };
    codebase_status_at(&product, &repository, coverage_paths)
}

// Live registry reuse: resolve Codebase Memory status for a workspace path
// and product root already resolved by the caller.
pub(super) fn codebase_status_at(
    product: &Path,
    repository: &RegisteredGit,
    coverage_paths: Option<Vec<String>>,
) -> Result<Payload, Failure> {
    let workspace = &repository.path;
    let requested = coverage_paths
        .map(|paths| {
            paths
                .iter()
                .map(|p| coverage_path(workspace, p))
                .collect::<Result<Vec<_>, _>>()
        })
        .transpose()?
        .map(dedup_coverage)
        .unwrap_or_default();
    let (status, _) = index_status_resolved(product, repository, &requested)?;
    Payload::object(status)
}

pub(super) fn codebase_index(
    fixture: &Fixture<'_>,
    workspace_id: &str,
    expected_head_sha: &str,
    coverage_paths: Vec<String>,
    mode: &str,
    reuse_fresh: bool,
) -> Result<Payload, Failure> {
    check_workspace_id(workspace_id)
        .map_err(|_| fail("unknown or unavailable registered workspace"))?;
    if !CBM_MODES.contains(&mode) {
        return Err(fail(format!("unsupported index mode: {mode}")));
    }
    if !CBM_GIT_SHA.is_match(expected_head_sha) {
        return Err(fail("expected_head_sha must be a full Git object ID"));
    }
    let repository = registered_git(fixture, workspace_id)?;
    let workspace = &repository.path;
    let paths = coverage_paths
        .iter()
        .map(|p| coverage_path(workspace, p))
        .collect::<Result<Vec<_>, _>>()?;
    let paths = dedup_coverage(paths);
    if paths.is_empty() {
        return Err(fail("at least one coverage path is required"));
    }
    if paths.len() > 128 {
        return Err(fail(
            "at most 128 exact coverage paths can be indexed in one request",
        ));
    }
    let product = if fixture.is_live() {
        live_product_root()?
    } else {
        fixture.path().to_path_buf()
    };
    let (_, receipt_path, _) = cbm_state(&product, workspace);
    let project_id = project_id_for(workspace);
    let before = git_snapshot(&repository)?;
    if before["clean"].as_bool() != Some(true) {
        return Err(fail(format!(
            "refusing to index a dirty Git working tree: {}",
            before["status_preview"].as_str().unwrap_or("")
        )));
    }
    if before["head_sha"].as_str() != Some(expected_head_sha) {
        return Err(fail(
            "Git HEAD differs from expected_head_sha; refresh the workspace context before indexing",
        ));
    }
    if reuse_fresh {
        let (status, _) = index_status_resolved(&product, &repository, &paths)?;
        if status["fresh"].as_bool() == Some(true) {
            let receipt = &status["receipt"];
            if receipt["index_mode"].as_str() == Some(mode) {
                let after = git_snapshot(&repository)?;
                if after["head_sha"].as_str() != before["head_sha"].as_str()
                    || after["clean"].as_bool() != Some(true)
                    || after["status_sha256"].as_str() != before["status_sha256"].as_str()
                    || receipt["git_head_sha"].as_str() != before["head_sha"].as_str()
                {
                    return Err(fail(
                        "Git changed during index reuse; refresh workspace context",
                    ));
                }
                return Payload::object(receipt.clone());
            }
        }
    }
    let (binary, version, artifact_sha, binary_sha) = installed_binary(&product)?;
    let indexed = cbm_run(
        &product,
        &binary,
        workspace,
        "index_repository",
        json!({ "repo_path": workspace.to_string_lossy(), "name": project_id, "mode": mode, "persistence": false }),
        CBM_INDEX_TIMEOUT,
    )?;
    if indexed["status"].as_str() != Some("indexed") {
        return Err(fail("Codebase Memory did not confirm a completed index"));
    }
    if indexed["project"].as_str().is_some_and(|p| p != project_id) {
        return Err(fail("Codebase Memory indexed an unexpected project"));
    }
    let status = cbm_run(
        &product,
        &binary,
        workspace,
        "index_status",
        json!({ "project": project_id, "verbose": true, "format": "json" }),
        CBM_TIMEOUT,
    )?;
    let status_text = status.to_string();
    if !status_text.contains(project_id.as_str())
        || !status_text.contains(workspace.to_string_lossy().as_ref())
        || !status_text.contains(before["head_sha"].as_str().unwrap_or(""))
    {
        return Err(fail(
            "Codebase Memory status did not confirm the exact workspace and Git revision",
        ));
    }
    coverage_status_map(&product, &binary, workspace, &project_id, &paths)?;
    let coverage: Map<String, Value> = paths
        .iter()
        .map(|p| (p.clone(), json!("metadata_match")))
        .collect();
    let after = git_snapshot(&repository)?;
    if after["head_sha"].as_str() != before["head_sha"].as_str()
        || after["clean"].as_bool() != Some(true)
        || after["status_sha256"].as_str() != before["status_sha256"].as_str()
    {
        return Err(fail(
            "Git changed during indexing; no freshness receipt was published",
        ));
    }
    let receipt = json!({
        "schema_version": CBM_SCHEMA,
        "project_id": project_id,
        "canonical_root": workspace.to_string_lossy(),
        "git_head_sha": before["head_sha"],
        "working_tree_clean": true,
        "working_tree_status_sha256": before["status_sha256"],
        "codebase_memory_version": version,
        "codebase_memory_artifact_sha256": artifact_sha,
        "codebase_memory_binary_sha256": binary_sha,
        "index_mode": mode,
        "indexed_at": chrono_now_z(),
        "coverage": coverage,
    });
    write_receipt(&receipt_path, &receipt)?;
    Payload::object(receipt)
}

fn chrono_now_z() -> String {
    // Second-precision UTC ISO-8601 with Z suffix, matching Python isoformat.
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    let days = secs / 86_400;
    let time = secs % 86_400;
    let (year, month, day) = civil_from_days(days as i64);
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}Z",
        time / 3600,
        (time % 3600) / 60,
        time % 60
    )
}

fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (y + if m <= 2 { 1 } else { 0 }, m, d)
}

fn write_receipt(path: &Path, receipt: &Value) -> Result<(), Failure> {
    validate_receipt(receipt)?;
    let mut encoded =
        serde_json::to_string(receipt).map_err(|_| fail("receipt serialization failed"))?;
    encoded.push('\n');
    if encoded.len() as i64 > CBM_MAX_RECEIPT {
        return Err(fail("Codebase Memory receipt exceeds its size limit"));
    }
    let parent = path.parent().ok_or_else(|| fail("invalid receipt path"))?;
    let name = path
        .file_name()
        .ok_or_else(|| fail("invalid receipt path"))?;
    let dir = openat_parent(parent)
        .map_err(|_| fail("cannot inspect existing Codebase Memory receipt"))?;
    // Inspect the destination in the same pinned parent used for publication.
    match statat(&dir, name, AtFlags::SYMLINK_NOFOLLOW) {
        Ok(existing) => {
            if FileType::from_raw_mode(existing.st_mode) != FileType::RegularFile {
                return Err(fail(
                    "existing Codebase Memory receipt must be a regular file",
                ));
            }
            if existing.st_uid != getuid().as_raw() {
                return Err(fail(
                    "existing Codebase Memory receipt is not owned by the current user",
                ));
            }
            if existing.st_mode & 0o7777 != 0o600 {
                return Err(fail(
                    "existing Codebase Memory receipt must have exact owner-only mode 0600",
                ));
            }
        }
        Err(Errno::NOENT) => (),
        Err(_) => return Err(fail("cannot inspect existing Codebase Memory receipt")),
    }
    let temp_name = format!(
        ".index-receipt-{}-{}",
        std::process::id(),
        uuid::Uuid::new_v4().simple()
    );
    let temp = openat(
        &dir,
        temp_name.as_str(),
        OFlags::WRONLY
            .union(OFlags::CREATE)
            .union(OFlags::EXCL)
            .union(OFlags::NOFOLLOW)
            .union(OFlags::CLOEXEC),
        Mode::from_bits_truncate(0o600),
    )
    .map_err(|_| fail("cannot create Codebase Memory receipt"))?;
    if rustix::fs::fchmod(&temp, Mode::from_bits_truncate(0o600)).is_err() {
        let _ = unlinkat(&dir, temp_name.as_str(), AtFlags::empty());
        return Err(fail("cannot set Codebase Memory receipt permissions"));
    }
    let mut file = std::fs::File::from(temp);
    if file.write_all(encoded.as_bytes()).is_err() || file.sync_all().is_err() {
        let _ = unlinkat(&dir, temp_name.as_str(), AtFlags::empty());
        return Err(fail("cannot write Codebase Memory receipt"));
    }
    drop(file);
    if renameat(&dir, temp_name.as_str(), &dir, name).is_err() {
        let _ = unlinkat(&dir, temp_name.as_str(), AtFlags::empty());
        return Err(fail("cannot publish Codebase Memory receipt"));
    }
    std::fs::File::from(dir)
        .sync_all()
        .map_err(|_| fail("cannot sync Codebase Memory receipt directory"))?;
    Ok(())
}

fn filter_graph_page(
    result: &mut Value,
    workspace: &Path,
    paths: &[String],
    offset: i64,
) -> Result<(), Failure> {
    let columns = result["cols"]
        .as_array()
        .ok_or_else(|| fail("Codebase Memory search returned an unsupported row schema"))?;
    let file_index = ["file", "file_path", "path"]
        .iter()
        .find_map(|name| columns.iter().position(|c| c.as_str() == Some(name)))
        .ok_or_else(|| fail("Codebase Memory search result has no file-path column"))?;
    let upstream_has_more = result["has_more"]
        .as_bool()
        .ok_or_else(|| fail("Codebase Memory search returned invalid pagination metadata"))?;
    let rows = result["rows"]
        .as_array_mut()
        .ok_or_else(|| fail("Codebase Memory search returned an unsupported row schema"))?;
    if upstream_has_more && rows.is_empty() {
        return Err(fail("Codebase Memory returned a non-advancing page"));
    }
    let next_offset = if upstream_has_more {
        Some(
            offset
                .checked_add(i64::try_from(rows.len())?)
                .ok_or_else(|| fail("invalid Scout page offset"))?,
        )
    } else {
        None
    };
    let allowed: BTreeSet<&str> = paths.iter().map(String::as_str).collect();
    // Keep the original JSON row buffers. Malformed rows are skipped, as in
    // the Python oracle; pagination counts all upstream rows, not survivors.
    rows.retain(|row| {
        let Some(value) = row
            .as_array()
            .and_then(|row| row.get(file_index))
            .and_then(Value::as_str)
        else {
            return false;
        };
        let candidate = Path::new(value);
        let relative = if candidate.is_absolute() {
            candidate
                .strip_prefix(workspace)
                .ok()
                .and_then(Path::to_str)
        } else {
            Some(value.trim_start_matches("./"))
        };
        relative.is_some_and(|path| allowed.contains(path))
    });
    let count = rows.len();
    let result = result.as_object_mut().expect("checked search object");
    let total = result
        .get_mut("total")
        .map(std::mem::take)
        .unwrap_or(Value::Null);
    result.insert("next_offset".into(), next_offset.into());
    result.insert("unfiltered_total".into(), total);
    result.insert("unfiltered_has_more".into(), json!(upstream_has_more));
    result.insert("total".into(), json!(count));
    result.insert("returned".into(), json!(count));
    result.insert("count".into(), json!(count));
    result.insert(
        "total_relation".into(),
        json!(if upstream_has_more { "gte" } else { "eq" }),
    );
    result.insert("has_more".into(), json!(upstream_has_more));
    result.insert("truncated".into(), json!(upstream_has_more));
    result.insert("verified_only".into(), json!(true));
    result.insert(
        "verified_results_complete".into(),
        json!(offset == 0 && !upstream_has_more),
    );
    Ok(())
}

#[allow(clippy::too_many_arguments)]
pub(super) fn graph_read(
    fixture: &Fixture<'_>,
    workspace_id: &str,
    operation: &str,
    coverage_paths: Vec<String>,
    query: &str,
    function_name: &str,
    direction: &str,
    depth: i64,
    limit: i64,
    offset: i64,
) -> Result<Payload, Failure> {
    check_workspace_id(workspace_id)
        .map_err(|_| fail("unknown or unavailable registered workspace"))?;
    let registered = registered_git(fixture, workspace_id)?;
    let product = if fixture.is_live() {
        live_product_root()?
    } else {
        fixture.path().to_path_buf()
    };
    graph_read_at(
        &product,
        &registered,
        &registered.workspace_id,
        operation,
        coverage_paths,
        query,
        function_name,
        direction,
        depth,
        limit,
        offset,
    )
}

// Live registry reuse: run a bounded Codebase Memory graph operation for a
// workspace path, id and product root already resolved by the caller.
#[allow(clippy::too_many_arguments)]
pub(super) fn graph_read_at(
    product: &Path,
    repository: &RegisteredGit,
    workspace_id: &str,
    operation: &str,
    coverage_paths: Vec<String>,
    query: &str,
    function_name: &str,
    direction: &str,
    depth: i64,
    limit: i64,
    offset: i64,
) -> Result<Payload, Failure> {
    let workspace = &repository.path;
    let paths = coverage_paths
        .iter()
        .map(|p| coverage_path(workspace, p))
        .collect::<Result<Vec<_>, _>>()?;
    let paths = dedup_coverage(paths);
    if paths.is_empty() || paths.len() > 128 {
        return Err(fail("one to 128 verified coverage paths are required"));
    }
    match operation {
        "search_graph" => {
            if query.trim().is_empty() || query.len() > 512 {
                return Err(fail("search query must contain 1-512 characters"));
            }
            if query.chars().any(|c| (c as u32) < 32 || c as u32 == 127) {
                return Err(fail("search query must not contain control characters"));
            }
            if !(1..=500).contains(&limit) {
                return Err(fail("search limit must be an integer from 1 to 500"));
            }
            if offset < 0 || offset > i64::MAX - limit {
                return Err(fail("invalid Scout page offset"));
            }
        }
        "trace_path" => {
            if function_name.trim().is_empty() || function_name.len() > 256 {
                return Err(fail("function name must contain 1-256 characters"));
            }
            if function_name
                .chars()
                .any(|c| (c as u32) < 32 || c as u32 == 127)
            {
                return Err(fail("function name must not contain control characters"));
            }
            if !["inbound", "outbound", "both"].contains(&direction) {
                return Err(fail("trace direction must be inbound, outbound or both"));
            }
            if offset != 0 {
                return Err(fail("offset applies only to graph search"));
            }
            if !(1..=15).contains(&depth) {
                return Err(fail("trace depth must be an integer from 1 to 15"));
            }
            if !(1..=5000).contains(&limit) {
                return Err(fail("trace limit must be an integer from 1 to 5000"));
            }
        }
        _ => return Err(fail(format!("unsupported graph operation: {operation}"))),
    }
    let (status, binary) = index_status_resolved(product, repository, &[])?;
    if status["fresh"].as_bool() != Some(true) {
        let reasons = status["reasons"]
            .as_array()
            .map(|r| {
                r.iter()
                    .filter_map(Value::as_str)
                    .collect::<Vec<_>>()
                    .join(", ")
            })
            .unwrap_or_default();
        return Err(fail(format!(
            "Codebase Memory evidence is stale: {reasons}"
        )));
    }
    let binary = binary.ok_or_else(|| fail("verified Codebase Memory binary is unavailable"))?;
    let receipt = &status["receipt"];
    let project_id = receipt["project_id"]
        .as_str()
        .ok_or_else(|| fail("receipt lacks project id"))?;
    let missing: Vec<&String> = paths
        .iter()
        .filter(|p| receipt["coverage"][p.as_str()].as_str() != Some("metadata_match"))
        .collect();
    if !missing.is_empty() {
        let reasons = missing
            .iter()
            .map(|p| format!("coverage_not_recorded:{p}"))
            .collect::<Vec<_>>()
            .join(", ");
        return Err(fail(format!(
            "Codebase Memory evidence is stale: {reasons}"
        )));
    }
    let arguments = match operation {
        "search_graph" => json!({
            "project": project_id, "format": "json", "query": query, "limit": limit, "offset": offset,
        }),
        _ => json!({
            "project": project_id, "format": "json", "function_name": function_name,
            "direction": direction, "depth": depth, "limit": limit,
        }),
    };
    // Coverage validation then the graph operation, mirroring _scout_query.
    coverage_status_map(product, &binary, workspace, project_id, &paths)?;
    let result = cbm_run(
        product,
        &binary,
        workspace,
        operation,
        arguments,
        CBM_TIMEOUT,
    )?;
    let mut result = result;
    if operation == "search_graph" {
        filter_graph_page(&mut result, workspace, &paths, offset)?;
    }
    Payload::object(json!({
        "workspace_id": workspace_id,
        "workspace_name": workspace_id,
        "project_id": project_id,
        "git_head_sha": receipt["git_head_sha"],
        "verified_coverage": paths,
        "navigation_only": operation == "trace_path",
        "graph_result": result,
    }))
}

pub(super) fn codebase_search(
    fixture: &Fixture<'_>,
    workspace_id: &str,
    query: &str,
    coverage_paths: Vec<String>,
    limit: i64,
    offset: i64,
) -> Result<Payload, Failure> {
    graph_read(
        fixture,
        workspace_id,
        "search_graph",
        coverage_paths,
        query,
        "",
        "both",
        3,
        limit,
        offset,
    )
}

pub(super) fn codebase_trace(
    fixture: &Fixture<'_>,
    workspace_id: &str,
    function_name: &str,
    coverage_paths: Vec<String>,
    direction: &str,
    depth: i64,
    limit: i64,
) -> Result<Payload, Failure> {
    graph_read(
        fixture,
        workspace_id,
        "trace_path",
        coverage_paths,
        "",
        function_name,
        direction,
        depth,
        limit,
        0,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn graph_page_filters_in_place_and_checks_pagination() -> Result<(), Failure> {
        let paths = vec!["src/a.rs".to_owned(), "src/b.rs".to_owned()];
        let workspace = Path::new("/workspace");
        let mut result = json!({
            "cols": ["name","file"], "rows": [
                ["keep", "src/a.rs"], ["drop","other.rs"], ["absolute","/workspace/src/b.rs"],
                ["outside","/other/src/a.rs"], ["malformed"], null, ["also malformed",1]
            ], "total": 42, "has_more": true,
        });
        let buffer = result["rows"].as_array().unwrap().as_ptr();
        let first = result["rows"][0][0].as_str().unwrap().as_ptr();
        filter_graph_page(&mut result, workspace, &paths, 10)?;
        assert_eq!(
            result["rows"],
            json!([["keep", "src/a.rs"], ["absolute", "/workspace/src/b.rs"]])
        );
        assert_eq!(result["rows"].as_array().unwrap().as_ptr(), buffer);
        assert_eq!(result["rows"][0][0].as_str().unwrap().as_ptr(), first);
        assert_eq!(result["next_offset"], 17);
        assert_eq!(result["unfiltered_total"], 42);
        assert_eq!(result["total"], 2);
        assert_eq!(result["verified_results_complete"], false);
        let mut empty = json!({"cols":["file"],"rows":[],"has_more":true});
        assert!(filter_graph_page(&mut empty, workspace, &paths, 0).is_err());
        let mut overflow =
            json!({"cols":["file"],"rows":[["src/a.rs"],["src/b.rs"]],"has_more":true});
        assert_eq!(
            filter_graph_page(&mut overflow, workspace, &paths, i64::MAX - 1)
                .unwrap_err()
                .to_string(),
            "invalid Scout page offset"
        );
        let mut final_page = json!({"cols":["file"],"rows":[["./src/a.rs"]],"has_more":false});
        filter_graph_page(&mut final_page, workspace, &paths, 0)?;
        assert_eq!(final_page["next_offset"], Value::Null);
        assert_eq!(final_page["verified_results_complete"], true);
        assert_eq!(final_page["count"], 1);
        Ok(())
    }

    #[test]
    fn coverage_dedup_preserves_first_occurrences_and_allocation() {
        for input in [
            vec![],
            vec!["src"],
            vec!["src", "tests", "src", "docs", "tests", "src"],
            vec!["", "", "é", "e\u{301}", "é", "SRC", "src"],
        ] {
            let paths: Vec<String> = input.into_iter().map(str::to_owned).collect();
            let allocation = paths.as_ptr();
            let mut seen = BTreeSet::new();
            let expected: Vec<_> = paths
                .iter()
                .filter(|path| seen.insert(*path))
                .cloned()
                .collect();
            let result = dedup_coverage(paths);
            assert_eq!(result, expected);
            assert_eq!(result.as_ptr(), allocation);
        }
        let paths: Vec<_> = (0..4096)
            .map(|i| format!("dir/{}/file.rs", i % 127))
            .collect();
        let result = dedup_coverage(paths);
        assert_eq!(
            result,
            (0..127)
                .map(|i| format!("dir/{i}/file.rs"))
                .collect::<Vec<_>>()
        );
    }

    #[test]
    fn document_read_rejects_changed_file_version() -> Result<(), Failure> {
        let fixture = TestDirectory::new("mcp-lab-doc-version")?;
        let path = fixture.0.join("document.txt");
        let mut writer = std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&path)?;
        writer.write_all(b"original")?;
        let file = std::fs::File::open(&path)?;
        let before = fstat(&file)?;
        assert_eq!(read_document_data(file, &before)?, b"original");
        let file = std::fs::File::open(&path)?;
        let before = fstat(&file)?;
        writer.write_all(b" appended")?;
        assert_eq!(
            read_document_data(file, &before).unwrap_err().to_string(),
            "document changed while being read"
        );
        let file = std::fs::File::open(&path)?;
        let before = fstat(&file)?;
        writer.set_len(1)?;
        assert_eq!(
            read_document_data(file, &before).unwrap_err().to_string(),
            "document changed while being read"
        );
        Ok(())
    }

    #[test]
    fn document_read_rejects_invalid_size_before_allocating() -> Result<(), Failure> {
        let fixture = TestDirectory::new("mcp-lab-doc-size")?;
        let path = fixture.0.join("document.txt");
        std::fs::write(&path, vec![b'x'; DOC_MAX_FILE as usize])?;
        let file = std::fs::File::open(&path)?;
        let before = fstat(&file)?;
        let data = read_document_data(file, &before)?;
        assert_eq!(data.len(), DOC_MAX_FILE as usize);
        assert!(data.iter().all(|&byte| byte == b'x'));
        for invalid_size in [-1, DOC_MAX_FILE + 1, i64::MAX] {
            let file = std::fs::File::open(&path)?;
            let mut invalid = fstat(&file)?;
            invalid.st_size = invalid_size;
            assert_eq!(
                read_document_data(file, &invalid).unwrap_err().to_string(),
                "document exceeds the 256 KiB read limit"
            );
        }
        // Growth after the original size check is still bounded.
        let file = std::fs::File::open(&path)?;
        let before = fstat(&file)?;
        std::fs::OpenOptions::new()
            .write(true)
            .open(&path)?
            .set_len((DOC_MAX_FILE + 1) as u64)?;
        assert_eq!(
            read_document_data(file, &before).unwrap_err().to_string(),
            "document exceeds the 256 KiB read limit"
        );
        Ok(())
    }

    // Fixtures are private and removed even when an assertion panics.
    struct TestDirectory(PathBuf);

    impl TestDirectory {
        fn new(prefix: &str) -> std::io::Result<Self> {
            use std::os::unix::fs::DirBuilderExt;

            let root = std::env::temp_dir().join(format!("{prefix}-{}", uuid::Uuid::new_v4()));
            std::fs::DirBuilder::new().mode(0o700).create(&root)?;
            Ok(Self(root))
        }
    }

    impl Drop for TestDirectory {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn temporary_fixture_is_private_and_removed_during_unwind() {
        use std::os::unix::fs::PermissionsExt;

        let fixture = TestDirectory::new("mcp-lab-cbm-cleanup").unwrap();
        let path = fixture.0.clone();
        assert_eq!(
            std::fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            0o700
        );
        let caught = std::panic::catch_unwind(move || {
            let _fixture = fixture;
            panic!("simulated test failure");
        });
        assert!(caught.is_err());
        assert!(!path.exists());
    }

    fn test_repository(path: &Path) -> Result<RegisteredGit, Failure> {
        let worktree = crate::fixture::Directory::from_fd(openat_parent(path)?);
        let gitdir = worktree.subdir(".git")?;
        Ok(RegisteredGit {
            workspace_id: "test".into(),
            path: path.to_path_buf(),
            worktree,
            gitdir,
        })
    }

    #[test]
    fn git_snapshot_matches_trimmed_porcelain() -> Result<(), Failure> {
        let fixture = TestDirectory::new("mcp-lab-cbm-status")?;
        let root = fixture.0.canonicalize()?;
        let git = |args: &[&str]| {
            let output = Command::new("git")
                .args(args)
                .current_dir(&root)
                .env_clear()
                .env("PATH", "/usr/bin:/bin")
                .env("GIT_CONFIG_NOSYSTEM", "1")
                .env("GIT_CONFIG_GLOBAL", "/dev/null")
                .output()
                .unwrap();
            assert!(output.status.success());
            String::from_utf8(output.stdout).unwrap()
        };
        git(&["init", "-q"]);
        std::fs::write(root.join("tracked"), b"before")?;
        git(&["add", "tracked"]);
        git(&[
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "initial",
        ]);
        assert_eq!(
            git_snapshot(&test_repository(&root).unwrap())?["clean"],
            true
        );
        std::fs::write(root.join("tracked"), b"after")?;
        std::fs::write(root.join("untracked"), b"new")?;
        let raw = git(&["status", "--porcelain=v1", "--untracked-files=normal"]);
        assert_eq!(raw, " M tracked\n?? untracked\n");
        let expected = "M tracked\n?? untracked";
        let snapshot = git_snapshot(&test_repository(&root).unwrap())?;
        assert_eq!(snapshot["clean"], false);
        assert_eq!(snapshot["status_preview"], expected);
        assert_eq!(
            snapshot["status_sha256"],
            crate::lower_hex(&Sha256::digest(expected.as_bytes()))
        );
        Ok(())
    }

    #[test]
    fn git_snapshot_rejects_failed_status() {
        let fixture = TestDirectory::new("mcp-lab-cbm-git").unwrap();
        let root = fixture.0.canonicalize().unwrap();
        let git = |args: &[&str]| {
            Command::new("git")
                .args(args)
                .current_dir(&root)
                .env_clear()
                .env("PATH", "/usr/bin:/bin")
                .env("GIT_CONFIG_NOSYSTEM", "1")
                .env("GIT_CONFIG_GLOBAL", "/dev/null")
                .output()
                .unwrap()
        };
        assert!(git(&["init", "-q"]).status.success());
        assert!(
            git(&[
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "--allow-empty",
                "-qm",
                "initial",
            ])
            .status
            .success()
        );
        let clean = git_snapshot(&test_repository(&root).unwrap()).unwrap();
        assert_eq!(clean["clean"], true);
        std::fs::write(root.join(".git/index"), b"broken index").unwrap();
        assert!(!git(&["status", "--porcelain=v1"]).status.success());
        let result = git_snapshot(&test_repository(&root).unwrap());
        assert!(result.is_err(), "failed Git status is not a clean snapshot");
    }

    #[test]
    fn private_runtime_directories_accept_inherited_setgid_only() -> Result<(), Failure> {
        use std::os::unix::fs::PermissionsExt;

        let fixture = TestDirectory::new("mcp-lab-cbm-setgid")?;
        std::fs::set_permissions(&fixture.0, std::fs::Permissions::from_mode(0o2700))?;
        let parent = openat_parent(&fixture.0)?;
        let child = private_child_dir(&parent, "inherited")?;
        let mode = fstat(&child)?.st_mode & 0o7777;
        assert_eq!(mode, 0o2700);
        drop(child);

        for (name, mode, accepted) in [
            ("private", 0o700, true),
            ("setgid", 0o2700, true),
            ("group_read", 0o740, false),
            ("other_execute", 0o701, false),
            ("sticky", 0o1700, false),
            ("setuid", 0o4700, false),
        ] {
            let path = fixture.0.join(name);
            std::fs::create_dir(&path)?;
            std::fs::set_permissions(&path, std::fs::Permissions::from_mode(mode))?;
            assert_eq!(private_child_dir(&parent, name).is_ok(), accepted, "{name}");
        }
        Ok(())
    }

    #[test]
    fn git_snapshot_rejects_executable_configuration_without_running_it() -> Result<(), Failure> {
        let fixture = TestDirectory::new("mcp-lab-cbm-filter")?;
        let root = fixture.0.canonicalize()?;
        let git = |args: &[&str]| {
            Command::new("git")
                .args(args)
                .current_dir(&root)
                .env_clear()
                .env("PATH", "/usr/bin:/bin")
                .env("GIT_CONFIG_NOSYSTEM", "1")
                .env("GIT_CONFIG_GLOBAL", "/dev/null")
                .output()
                .unwrap()
        };
        assert!(git(&["init", "-q"]).status.success());
        assert!(
            git(&[
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "--allow-empty",
                "-qm",
                "initial"
            ])
            .status
            .success()
        );
        let repository = test_repository(&root)?;
        assert_eq!(git_snapshot(&repository)?["clean"], true);
        let marker = root.join("filter-was-executed");
        let command = format!("/usr/bin/touch {}", marker.display());
        assert!(
            git(&["config", "filter.evil.clean", &command])
                .status
                .success()
        );
        std::fs::write(root.join(".gitattributes"), b"tracked filter=evil\n")?;
        std::fs::write(root.join("tracked"), b"content")?;
        assert!(git_snapshot(&repository).is_err());
        assert!(!marker.exists());
        Ok(())
    }

    #[test]
    fn git_snapshot_rejects_gitlinks() -> Result<(), Failure> {
        let fixture = TestDirectory::new("mcp-lab-cbm-gitlink")?;
        let root = fixture.0.canonicalize()?;
        let git = |args: &[&str]| {
            Command::new("git")
                .args(args)
                .current_dir(&root)
                .env_clear()
                .env("PATH", "/usr/bin:/bin")
                .env("GIT_CONFIG_NOSYSTEM", "1")
                .env("GIT_CONFIG_GLOBAL", "/dev/null")
                .output()
                .unwrap()
        };
        assert!(git(&["init", "-q"]).status.success());
        assert!(
            git(&[
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "--allow-empty",
                "-qm",
                "initial"
            ])
            .status
            .success()
        );
        let head = String::from_utf8(git(&["rev-parse", "HEAD"]).stdout)?
            .trim()
            .to_owned();
        assert!(
            git(&[
                "update-index",
                "--add",
                "--cacheinfo",
                "160000",
                &head,
                "submodule"
            ])
            .status
            .success()
        );
        assert!(git_snapshot(&test_repository(&root)?).is_err());
        Ok(())
    }

    #[test]
    fn component_hash_streams_regular_files_and_rejects_unsafe_sizes() -> Result<(), Failure> {
        let fixture = TestDirectory::new("mcp-lab-cbm-hash")?;
        let root = &fixture.0;
        let binary = root.join("binary");
        let bytes = vec![42; 200_000];
        std::fs::write(&binary, &bytes)?;
        assert_eq!(
            hash_component_binary(&binary, bytes.len() as u64)?,
            crate::lower_hex(&Sha256::digest(&bytes))
        );
        assert!(hash_component_binary(&binary, 1).is_err());
        assert!(hash_component_binary(&binary, 0).is_err());
        assert!(hash_component_binary(&binary, 512 * 1024 * 1024 + 1).is_err());
        let link = root.join("link");
        std::os::unix::fs::symlink(&binary, &link)?;
        assert!(hash_component_binary(&link, bytes.len() as u64).is_err());
        assert!(hash_component_binary(root, 1).is_err());
        let file = std::fs::File::create(&binary)?;
        assert!(hash_component_binary(&binary, bytes.len() as u64).is_err());
        file.set_len(512 * 1024 * 1024 + 1)?;
        assert!(hash_component_binary(&binary, bytes.len() as u64).is_err());
        Ok(())
    }

    #[test]
    fn defaults_apply_only_to_omitted_arguments() {
        let explicit = json!({"path": "", "mode": "fast", "direction": "both", "limit": 20});
        for args in [&Map::new(), explicit.as_object().unwrap()] {
            assert_eq!(defaulted(args, LIST_PATH).unwrap(), "");
            assert_eq!(defaulted(args, INDEX_MODE).unwrap(), "fast");
            assert_eq!(defaulted(args, TRACE_DIRECTION).unwrap(), "both");
            assert_eq!(defaulted(args, GRAPH_LIMIT).unwrap(), 20);
        }
        let overrides =
            json!({"path": "docs", "mode": "full", "direction": "outbound", "limit": 7});
        let args = overrides.as_object().unwrap();
        assert_eq!(defaulted(args, LIST_PATH).unwrap(), "docs");
        assert_eq!(defaulted(args, INDEX_MODE).unwrap(), "full");
        assert_eq!(defaulted(args, TRACE_DIRECTION).unwrap(), "outbound");
        assert_eq!(defaulted(args, GRAPH_LIMIT).unwrap(), 7);
        for invalid in [Value::Null, json!(false)] {
            let args =
                json!({"path": invalid, "mode": invalid, "direction": invalid, "limit": invalid});
            let args = args.as_object().unwrap();
            assert!(defaulted(args, LIST_PATH).is_err());
            assert!(defaulted(args, INDEX_MODE).is_err());
            assert!(defaulted(args, TRACE_DIRECTION).is_err());
            assert!(defaulted(args, GRAPH_LIMIT).is_err());
        }
    }

    #[test]
    fn receipt_read_validates_opened_file_and_refuses_unsafe_entries() -> Result<(), Failure> {
        use std::os::unix::fs::{PermissionsExt, symlink};
        let fixture = TestDirectory::new("mcp-lab-cbm-open")?;
        let path = fixture.0.join("receipt.json");
        assert!(read_receipt(&path)?.is_none());
        let receipt = sample_receipt();
        write_receipt(&path, &receipt)?;
        assert_eq!(read_receipt(&path)?, Some(receipt));
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o644))?;
        assert_eq!(
            read_receipt(&path).unwrap_err().to_string(),
            "Codebase Memory receipt must have exact owner-only mode 0600"
        );
        let target = fixture.0.join("target.json");
        std::fs::rename(&path, &target)?;
        std::fs::set_permissions(&target, std::fs::Permissions::from_mode(0o600))?;
        symlink(&target, &path)?;
        assert!(read_receipt(&path).is_err());
        std::fs::remove_file(&path)?;
        std::fs::create_dir(&path)?;
        assert_eq!(
            read_receipt(&path).unwrap_err().to_string(),
            "Codebase Memory receipt is not a regular file"
        );
        std::fs::remove_dir(&path)?;
        std::fs::write(&path, vec![b' '; CBM_MAX_RECEIPT as usize + 1])?;
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
        assert_eq!(
            read_receipt(&path).unwrap_err().to_string(),
            "Codebase Memory receipt exceeds its size limit"
        );
        Ok(())
    }

    #[test]
    fn receipt_read_caps_actual_bytes_even_if_metadata_is_stale() {
        let limit = CBM_MAX_RECEIPT as usize;
        let mut exact = std::io::repeat(0).take(limit as u64);
        assert_eq!(read_receipt_bytes(&mut exact, 0).unwrap().len(), limit);
        let mut growing = std::io::repeat(0).take((limit * 2) as u64);
        let err = read_receipt_bytes(&mut growing, 1).unwrap_err();
        assert_eq!(
            err.to_string(),
            "Codebase Memory receipt exceeds its size limit"
        );
        assert_eq!(growing.limit(), (limit - 1) as u64);
    }

    #[test]
    fn bounded_document_path_length_matches_scalar_count() {
        for scalar in ["a", "é", "界", "🙂"] {
            for length in [0, 1, DOC_MAX_PATH - 1, DOC_MAX_PATH, DOC_MAX_PATH + 1] {
                let value = scalar.repeat(length);
                assert_eq!(
                    doc_path_length_valid(&value),
                    value.chars().count() <= DOC_MAX_PATH
                );
            }
        }
        assert!(!doc_path_length_valid(&"a".repeat(1024 * 1024)));
        assert!(doc_path_length_valid(&format!(
            "{}🙂",
            "a".repeat(DOC_MAX_PATH - 1)
        )));
    }

    #[test]
    fn document_child_budget_handles_path_boundaries() -> Result<(), Failure> {
        // Five 204-character components plus four slashes reach the exact limit.
        let path = (0..5)
            .map(|_| "a".repeat(204))
            .collect::<Vec<_>>()
            .join("/");
        assert_eq!(path.len(), DOC_MAX_PATH);
        assert!(doc_parts(&path, false).is_ok());
        assert_eq!(document_child_budget(&path, 5), 0);
        assert_eq!(document_child_budget(&path[..1023], 5), 0);
        assert_eq!(document_child_budget(&path[..1022], 5), 1);
        assert_eq!(document_child_budget("", 0), DOC_MAX_PATH);
        assert_eq!(document_child_budget("a", DOC_MAX_PARTS), 0);
        let unicode_path = path.replace('a', "é");
        assert!(unicode_path.len() > DOC_MAX_PATH);
        assert!(doc_parts(&unicode_path, false).is_ok());
        assert_eq!(document_child_budget(&unicode_path, 5), 0);
        assert!(doc_parts(&(unicode_path + "é"), false).is_err());
        Ok(())
    }

    #[test]
    fn document_listing_counts_unicode_child_characters() -> Result<(), Failure> {
        let fixture = TestDirectory::new("mcp-lab-doc-budget")?;
        let root = &fixture.0;
        std::fs::write(root.join("é.txt"), b"ok")?;
        let fd = open(root, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty())?;
        let (entries, truncated) = list_document_entries(fd, 5)?;
        assert!(!truncated);
        assert_eq!(entries.len(), 1);
        assert_eq!(entries[0]["name"], "é.txt");
        let fd = open(root, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty())?;
        let (entries, truncated) = list_document_entries(fd, 0)?;
        assert!(entries.is_empty());
        assert!(!truncated);
        Ok(())
    }

    #[test]
    fn documents_reject_casefolded_protected_names() {
        assert!(doc_parts("ſecrets/notes.txt", false).is_err());
        assert!(doc_parts("paſsword.txt", false).is_err());
        assert!(doc_parts("ordinary.txt", false).is_ok());
    }

    #[test]
    fn documents_directory_traversal_starts_at_root_and_never_follows_links() -> Result<(), Failure>
    {
        let root = TestDirectory::new("mcp-lab-doc-root")?;
        std::fs::create_dir(root.0.join("notes"))?;
        std::fs::write(root.0.join("notes/hello.txt"), b"hello")?;
        std::os::unix::fs::symlink("notes", root.0.join("alias"))?;
        let root_fd = doc_open_dir(&root.0, &[])?;
        let (root_entries, _) = list_document_entries(root_fd, DOC_MAX_PATH)?;
        assert_eq!(
            root_entries,
            vec![json!({"name":"notes","kind":"directory"})]
        );
        let nested = doc_parts("notes", false)?;
        let fd = doc_open_dir(&root.0, &nested)?;
        let (entries, _) = list_document_entries(fd, DOC_MAX_PATH)?;
        assert_eq!(entries[0]["name"], "hello.txt");
        assert!(doc_open_dir(&root.0, &doc_parts("alias", false)?).is_err());
        Ok(())
    }

    #[test]
    fn documents_casefold_suffixes_and_sort_order() -> Result<(), Failure> {
        let root = TestDirectory::new("mcp-lab-doc-fold")?;
        for name in [
            "ß.txt",
            "t.txt",
            "report.cſv",
            "paſsword.txt",
            "A.txt",
            "a.txt",
            "a\\b.txt",
        ] {
            std::fs::write(root.0.join(name), b"data")?;
        }
        let fd = open(&root.0, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty())?;
        let (entries, truncated) = list_document_entries(fd, DOC_MAX_PATH)?;
        assert!(!truncated);
        let names: Vec<_> = entries
            .iter()
            .map(|entry| entry["name"].as_str().unwrap())
            .collect();
        assert_eq!(names, ["A.txt", "a.txt", "report.cſv", "ß.txt", "t.txt"]);
        Ok(())
    }

    #[test]
    fn documents_list_does_not_alias_non_utf8_names() -> Result<(), Failure> {
        use std::{ffi::OsStr, os::unix::ffi::OsStrExt};
        let fixture = TestDirectory::new("mcp-lab-doc-list")?;
        let root = &fixture.0;
        std::fs::write(root.join(OsStr::from_bytes(b"notes\xff.txt")), b"invalid")?;
        std::fs::write(root.join("notes\u{fffd}.txt"), b"valid")?;
        let fd = open(root, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty())?;
        let (entries, truncated) = list_document_entries(fd, DOC_MAX_PATH)?;
        assert!(!truncated);
        assert_eq!(
            entries,
            vec![json!({
                "name": "notes\u{fffd}.txt", "kind": "file",
                "size_bytes": 5, "readable": true
            })]
        );
        Ok(())
    }

    #[test]
    fn doc_parts_reject_hidden_and_credential_paths() {
        assert!(doc_parts(".env", false).is_err());
        assert!(doc_parts("secrets/key.pem", false).is_err());
        assert!(doc_parts("a/../b", false).is_err());
        assert!(doc_parts("", true).is_ok());
        assert!(doc_parts("notes.md", false).is_ok());
    }

    #[test]
    fn doc_id_regex_matches_lowercase_identifiers() {
        assert!(DOC_ID.is_match("notes"));
        assert!(DOC_ID.is_match("a-b_c"));
        assert!(!DOC_ID.is_match("Notes"));
        assert!(!DOC_ID.is_match(""));
    }

    #[test]
    fn coverage_requires_exactly_one_row_per_requested_path() {
        let paths = vec!["src/a.rs".to_string(), "src/b.rs".to_string()];
        let row = |path: &str| {
            json!({
                "path": path,
                "requested_path": path,
                "freshness": "metadata_match",
                "status": "no_recorded_issue"
            })
        };
        let response = |first: &str, second: &str| {
            json!({
                "metadata": {"generation_matches": true, "hash_records_complete": true},
                "path_total": 2,
                "path_returned": 2,
                "path_has_more": false,
                "paths": [row(first), row(second)]
            })
        };
        assert!(validate_coverage_response(&paths, &response("src/b.rs", "src/a.rs")).is_ok());
        let duplicate =
            validate_coverage_response(&paths, &response("src/a.rs", "src/a.rs")).unwrap_err();
        assert_eq!(
            duplicate.to_string(),
            "Codebase Memory coverage returned a duplicate path: src/a.rs"
        );
        let unknown =
            validate_coverage_response(&paths, &response("src/a.rs", "src/c.rs")).unwrap_err();
        assert_eq!(
            unknown.to_string(),
            "Codebase Memory coverage returned an unrequested path: src/c.rs"
        );
        let duplicate_request = vec![paths[0].clone(), paths[0].clone()];
        assert!(
            validate_coverage_response(&duplicate_request, &response("src/a.rs", "src/a.rs"))
                .is_err()
        );
    }

    #[test]
    fn coverage_path_preserves_utf8_spelling_without_recopying() -> Result<(), Failure> {
        let root = TestDirectory::new("coverage-spelling")?;
        std::fs::create_dir(root.0.join("src"))?;
        std::fs::write(root.0.join("src/é.rs"), b"")?;
        for path in ["src/é.rs", "src//é.rs", "src/./é.rs"] {
            assert_eq!(coverage_path(&root.0, path)?, path);
        }
        Ok(())
    }

    #[test]
    fn coverage_path_rejects_traversal_and_absolute() {
        let ws = Path::new("/tmp/ws");
        assert!(coverage_path(ws, "../src").is_err());
        assert!(coverage_path(ws, "/abs").is_err());
        assert!(coverage_path(ws, "-flag").is_err());
    }

    fn sample_receipt() -> Value {
        json!({
            "schema_version": CBM_SCHEMA,
            "project_id": "mcp-lab-0123456789abcdef",
            "canonical_root": "/tmp/workspace",
            "git_head_sha": "0123456789012345678901234567890123456789",
            "working_tree_clean": true,
            "working_tree_status_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            "codebase_memory_version": "0.13.0",
            "codebase_memory_artifact_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "codebase_memory_binary_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            "index_mode": "fast",
            "indexed_at": "2026-12-17T00:00:00Z",
            "coverage": {"src": "metadata_match"}
        })
    }

    #[test]
    fn scout_runtime_is_private_and_git_configuration_is_removed() -> Result<(), Failure> {
        use std::os::unix::fs::{MetadataExt, PermissionsExt};
        let fixture = TestDirectory::new("mcp-lab-cbm-runtime")?;
        let product = fixture.0.join("product");
        let workspace = fixture.0.join("workspace \"quoted\" \\ name");
        std::fs::create_dir_all(product.join(".state"))?;
        std::fs::create_dir(&workspace)?;
        let runtime = scout_runtime(&product, &workspace)?;
        let config_path = runtime.git_config.path.clone();
        let runtime_path = runtime.runtime.clone();
        for path in [&runtime.home, &runtime.cache, &runtime.runtime] {
            let metadata = std::fs::metadata(path)?;
            assert_eq!(metadata.mode() & 0o7777, 0o700);
            assert_eq!(metadata.uid(), getuid().as_raw());
        }
        let output = Command::new("git")
            .args(["config", "--file"])
            .arg(&config_path)
            .args(["--get", "safe.directory"])
            .output()?;
        assert!(output.status.success());
        assert_eq!(
            String::from_utf8_lossy(&output.stdout).trim_end(),
            workspace.to_str().unwrap()
        );
        drop(runtime);
        assert!(!config_path.exists());

        let binary = fixture.0.join("fake-scout");
        std::fs::write(&binary, b"#!/bin/sh\nset -eu\ntest -d \"$HOME\"\ntest -d \"$CBM_CACHE_DIR\"\ntest -d \"$CBM_RUNTIME_DIR\"\ntest \"$TMPDIR\" = \"$CBM_RUNTIME_DIR\"\ntest \"$CBM_ALLOWED_ROOT\" = \"$PWD\"\ntest \"$(git config --global --get safe.directory)\" = \"$PWD\"\nprintf '{\"ok\":true}\\n'\n")?;
        std::fs::set_permissions(&binary, std::fs::Permissions::from_mode(0o700))?;
        let result = cbm_run(
            &product,
            &binary,
            &workspace,
            "index_status",
            json!({}),
            CBM_TIMEOUT,
        )?;
        assert_eq!(result, json!({"ok": true}));
        if !runtime_path.starts_with(&product) {
            assert_eq!(runtime_path.parent(), Some(Path::new("/tmp")));
            assert!(
                runtime_path
                    .file_name()
                    .unwrap()
                    .to_string_lossy()
                    .starts_with("mcp-lab-cbm-")
            );
            std::fs::remove_dir_all(runtime_path)?;
        }
        Ok(())
    }

    #[test]
    fn scout_runtime_rejects_symlinked_state() -> Result<(), Failure> {
        use std::os::unix::fs::symlink;
        let fixture = TestDirectory::new("mcp-lab-cbm-runtime-link")?;
        let product = fixture.0.join("product");
        let elsewhere = fixture.0.join("elsewhere");
        std::fs::create_dir_all(product.join(".state"))?;
        std::fs::create_dir(&elsewhere)?;
        symlink(&elsewhere, product.join(".state/codebase-memory"))?;
        assert!(scout_runtime(&product, &fixture.0).is_err());
        assert!(std::fs::read_dir(elsewhere)?.next().is_none());
        Ok(())
    }

    #[test]
    fn component_target_resolves_bundle_then_private_store_without_symlinks() -> Result<(), Failure>
    {
        use std::os::unix::fs::symlink;
        let fixture = TestDirectory::new("mcp-lab-cbm-layout")?;
        let product = fixture.0.join("product");
        let bundled = fixture.0.join("bundled");
        let suffix = Path::new("codebase-memory/0.13.0/linux_amd64");
        let private_target = product.join(".state/components").join(suffix);
        let bundled_target = bundled.join(suffix);
        std::fs::create_dir_all(&private_target)?;
        assert_eq!(
            component_target(&product, Some(&bundled), "0.13.0", "linux/amd64")?,
            private_target
        );
        std::fs::create_dir_all(&bundled_target)?;
        assert_eq!(
            component_target(&product, Some(&bundled), "0.13.0", "linux/amd64")?,
            bundled_target
        );
        std::fs::remove_dir(&bundled_target)?;
        symlink(&private_target, &bundled_target)?;
        assert!(component_target(&product, Some(&bundled), "0.13.0", "linux/amd64").is_err());
        assert_eq!(
            component_target(&product, None, "0.13.0", "linux/amd64")?,
            private_target
        );
        Ok(())
    }

    #[test]
    fn fresh_index_returns_verified_binary_only() -> Result<(), Failure> {
        let fixture = TestDirectory::new("mcp-lab-cbm-fresh")?;
        let product = fixture.0.join("product");
        let workspace = fixture.0.join("workspace");
        std::fs::create_dir_all(&workspace)?;
        for args in [
            vec!["init", "--quiet"],
            vec![
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "--allow-empty",
                "--quiet",
                "-m",
                "fixture",
            ],
        ] {
            let status = Command::new("git")
                .args(args)
                .current_dir(&workspace)
                .env_clear()
                .env("PATH", "/usr/bin:/bin")
                .env("HOME", &fixture.0)
                .env("GIT_CONFIG_NOSYSTEM", "1")
                .env("GIT_CONFIG_GLOBAL", "/dev/null")
                .status()?;
            assert!(status.success());
        }
        let arch = match std::env::consts::ARCH {
            "x86_64" => "linux/amd64",
            "aarch64" => "linux/arm64",
            _ => return Ok(()),
        };
        let version = "0.13.0";
        let artifact_sha = "a".repeat(64);
        let binary_data = b"fixture binary (never executed)";
        let binary_sha = crate::lower_hex(&Sha256::digest(binary_data));
        let target = product
            .join(".state/components/codebase-memory")
            .join(version)
            .join(arch.replace('/', "_"));
        let binary = target.join("bin/codebase-memory-mcp");
        std::fs::create_dir_all(binary.parent().unwrap())?;
        std::fs::write(&binary, binary_data)?;
        std::fs::create_dir_all(product.join("versions"))?;
        let mut artifacts = Map::new();
        artifacts.insert(arch.into(), json!({"sha256": artifact_sha}));
        std::fs::write(
            product.join("versions/components.lock.json"),
            serde_json::to_vec(&json!({
                "components": [{"id": "codebase-memory", "version": version, "artifacts": artifacts}]
            }))?,
        )?;
        std::fs::write(
            target.join("install.json"),
            serde_json::to_vec(&json!({
                "schema_version": 2, "component_id": "codebase-memory", "version": version,
                "platform": arch, "artifact_sha256": artifact_sha,
                "binary_path": "bin/codebase-memory-mcp", "binary_sha256": binary_sha,"binary_size_bytes":binary_data.len()
            }))?,
        )?;
        let repository = test_repository(&workspace)?;
        let snapshot = git_snapshot(&repository)?;
        let mut receipt = sample_receipt();
        receipt["project_id"] = json!(project_id_for(&workspace));
        receipt["canonical_root"] = json!(workspace);
        receipt["git_head_sha"] = snapshot["head_sha"].clone();
        receipt["working_tree_status_sha256"] = snapshot["status_sha256"].clone();
        receipt["codebase_memory_artifact_sha256"] = json!(artifact_sha);
        receipt["codebase_memory_binary_sha256"] = json!(binary_sha);
        let path = cbm_state(&product, &workspace).1;
        std::fs::create_dir_all(path.parent().unwrap())?;
        write_receipt(&path, &receipt)?;

        let (status, verified) = index_status_resolved(&product, &repository, &[])?;
        assert_eq!(status["fresh"], true);
        assert_eq!(verified.as_deref(), Some(binary.as_path()));

        std::fs::write(workspace.join("dirty"), b"untracked")?;
        let (status, verified) = index_status_resolved(&product, &repository, &[])?;
        assert_eq!(status["fresh"], false);
        assert!(verified.is_none());
        std::fs::remove_file(workspace.join("dirty"))?;

        std::fs::remove_file(&binary)?;
        let (status, verified) = index_status_resolved(&product, &repository, &[])?;
        assert_eq!(status["fresh"], false);
        assert!(verified.is_none());
        assert_eq!(status["reasons"], json!(["component_unavailable"]));
        Ok(())
    }

    #[test]
    fn receipt_is_atomically_published_at_its_canonical_path() {
        let fixture = TestDirectory::new("mcp-lab-cbm").unwrap();
        let receipts = fixture.0.join("codebase-memory").join("receipts");
        std::fs::create_dir_all(&receipts).unwrap();
        let path = receipts.join("mcp-lab-0123456789abcdef.json");

        let first = sample_receipt();
        write_receipt(&path, &first).unwrap();
        assert_eq!(read_receipt(&path).unwrap(), Some(first.clone()));

        let mut replacement = first.clone();
        replacement["index_mode"] = json!("moderate");
        write_receipt(&path, &replacement).unwrap();
        assert_eq!(read_receipt(&path).unwrap(), Some(replacement));

        let entries = std::fs::read_dir(&receipts)
            .unwrap()
            .map(|entry| entry.unwrap().file_name())
            .collect::<Vec<_>>();
        assert_eq!(entries, vec![path.file_name().unwrap().to_os_string()]);
    }

    #[test]
    fn receipt_writer_refuses_unsafe_existing_entries_without_mutation() -> Result<(), Failure> {
        use std::os::unix::fs::{PermissionsExt, symlink};
        std::thread::scope(|scope| {
            let workers: Vec<_> = (0..5)
                .map(|case| {
                    scope.spawn(move || -> Result<(), Failure> {
                        let fixture = TestDirectory::new("mcp-lab-cbm-write-guard")?;
                        let path = fixture.0.join("receipt.json");
                        let target = fixture.0.join("target.json");
                        let receipt = sample_receipt();
                        match case {
                            0 => {
                                std::fs::write(&path, b"preserve public")?;
                                std::fs::set_permissions(
                                    &path,
                                    std::fs::Permissions::from_mode(0o644),
                                )?;
                            }
                            1 => {
                                std::fs::write(&target, b"preserve target")?;
                                symlink(&target, &path)?;
                            }
                            2 => std::fs::create_dir(&path)?,
                            3 => {
                                std::fs::write(&path, b"preserve special mode")?;
                                std::fs::set_permissions(
                                    &path,
                                    std::fs::Permissions::from_mode(0o1600),
                                )?;
                            }
                            _ => {
                                write_receipt(&path, &receipt)?;
                                let mut updated = receipt.clone();
                                updated["index_mode"] = json!("moderate");
                                write_receipt(&path, &updated)?;
                                assert_eq!(
                                    serde_json::from_slice::<Value>(&std::fs::read(&path)?)?,
                                    updated
                                );
                                assert_eq!(
                                    std::fs::metadata(&path)?.permissions().mode() & 0o7777,
                                    0o600
                                );
                                assert_eq!(std::fs::read_dir(&fixture.0)?.count(), 1);
                                return Ok(());
                            }
                        }
                        let before = std::fs::symlink_metadata(&path)?;
                        let error = write_receipt(&path, &receipt).unwrap_err();
                        let expected = if case == 0 || case == 3 {
                            "existing Codebase Memory receipt must have exact owner-only mode 0600"
                        } else {
                            "existing Codebase Memory receipt must be a regular file"
                        };
                        assert_eq!(error.to_string(), expected);
                        let after = std::fs::symlink_metadata(&path)?;
                        assert_eq!(before.permissions().mode(), after.permissions().mode());
                        match case {
                            0 => assert_eq!(std::fs::read(&path)?, b"preserve public"),
                            1 => {
                                assert_eq!(std::fs::read_link(&path)?, target);
                                assert_eq!(std::fs::read(&target)?, b"preserve target");
                            }
                            2 => assert!(after.is_dir()),
                            3 => assert_eq!(std::fs::read(&path)?, b"preserve special mode"),
                            _ => unreachable!(),
                        }
                        assert_eq!(
                            std::fs::read_dir(&fixture.0)?.count(),
                            if case == 1 { 2 } else { 1 }
                        );
                        Ok(())
                    })
                })
                .collect();
            for worker in workers {
                worker.join().expect("receipt worker panicked")?;
            }
            Ok(())
        })
    }

    #[test]
    fn invalid_receipt_does_not_replace_the_last_valid_receipt() {
        let fixture = TestDirectory::new("mcp-lab-cbm").unwrap();
        let receipts = fixture.0.join("codebase-memory").join("receipts");
        std::fs::create_dir_all(&receipts).unwrap();
        let path = receipts.join("mcp-lab-0123456789abcdef.json");

        let valid = sample_receipt();
        write_receipt(&path, &valid).unwrap();
        let invalid = json!({"schema_version": 999});
        assert!(write_receipt(&path, &invalid).is_err());
        assert_eq!(read_receipt(&path).unwrap(), Some(valid));
    }

    #[test]
    fn int_and_bool_arg_enforce_bounds() {
        let mut args = Map::new();
        args.insert("limit".into(), json!(0));
        assert!(int_arg(&mut args, "limit", 20, 1, 500).is_err());
        args.insert("limit".into(), json!(20));
        assert!(int_arg(&mut args, "limit", 20, 1, 500).is_ok());
        args.insert("flag".into(), json!("yes"));
        assert!(bool_arg(&mut args, "flag", false).is_err());
    }
}
