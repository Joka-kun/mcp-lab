#![allow(unused_imports, clippy::unreachable)]
//! Port of the lab and owner-update tools from src/mcp_lab/server.py.
//!
//! The observer shares the status projection only. Backups remain fixture-only.
//! The update tools mirror
//! `update_call` over the MCP_LAB_UPDATE_SOCKET Unix socket. Error messages
use std::fs::File;
use std::{
    io::{Read, Write},
    os::fd::{AsRawFd, OwnedFd},
    os::unix::fs::MetadataExt,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

use rustix::fs::{FileType, Mode, OFlags, mkdirat, unlinkat};
use serde::Serialize;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use tokio::{
    io::{AsyncRead, AsyncReadExt, AsyncWriteExt},
    net::UnixStream,
    time::timeout,
};
use uuid::Uuid;

use crate::{
    Failure, Payload,
    capacity::global_slots,
    fixture::{Directory, Fixture, SCHEMA, WRITABLE_DATABASE},
    resource_report::observe_validated_snapshot,
};

/// Fixed, caller-safe reason. Never include request or config content.
#[derive(Debug)]
pub(super) struct LabError(&'static str);

impl std::fmt::Display for LabError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(self.0)
    }
}

impl std::error::Error for LabError {}

const WRITE_REFUSED: &str = "this connection does not authorize the requested operation";
const BACKUP_DIR: &str = "backups";
const BACKUP_ID_PREFIX: &str = "backup-";
const MANIFEST: &str = "manifest.json";
const MAX_MANIFEST: u64 = 1024 * 1024;
const STATE_DATABASE: &str = "state.sqlite3";
// The spike has no absolute state path; restore compares against this stamp.
const STATE_DIR_STAMP: &str = "/fixture-state";
const MCP_INTERFACE_VERSION: i32 = 16;

// ---------------------------------------------------------------------------
// lab_status
// ---------------------------------------------------------------------------

#[derive(Serialize)]
struct LabStatus {
    access_profile: String,
    product: &'static str,
    version: &'static str,
    core_status: &'static str,
    state_status: String,
    product_stage: &'static str,
    developer_profile_status: &'static str,
    developer_component_count: usize,
    installed_developer_component_count: usize,
    component_integrity_status: &'static str,
    agent_side_developer_component_count: usize,
    qualified_developer_component_count: usize,
    registered_workspace_count: usize,
    schema_version: i32,
    mcp_interface_version: i32,
    build_git_sha: &'static str,
    workflow_queued_runs: Option<i64>,
    workflow_running_runs: Option<i64>,
    worker_capacity: u64,
    host_resource_slots: u64,
    broker_capacity: Option<Value>,
    effective_worker_capacity: u64,
}

pub(super) fn lab_status(fixture: &Fixture<'_>, access_profile: &str) -> Result<Payload, Failure> {
    if !matches!(access_profile, "full" | "read_only" | "project_management") {
        return Err(
            LabError("access_profile must be 'full', 'read_only' or 'project_management'").into(),
        );
    }
    // The spike carries no pinned component inventory: degrade exactly like
    // status.py does when the snapshot fails (empty list, not_checked).
    let counts = match fixture.database() {
        Ok(db) => {
            let count: i64 =
                db.query_row("SELECT COUNT(*) FROM workspaces", [], |row| row.get(0))?;
            let queued = db
                .query_row(
                    "SELECT COUNT(*) FROM workflow_runs WHERE status = 'queued'",
                    [],
                    |row| row.get(0),
                )
                .unwrap_or(None);
            let running = db
                .query_row(
                    "SELECT COUNT(*) FROM workflow_runs WHERE status = 'running'",
                    [],
                    |row| row.get(0),
                )
                .unwrap_or(None);
            Some((count as usize, queued, running))
        }
        Err(_) => None,
    };
    let host = observe_validated_snapshot(fixture);
    status_payload(access_profile, counts, Some(&host), None, SCHEMA)
}

pub(super) fn status_payload(
    access_profile: &str,
    counts: Option<(usize, Option<i64>, Option<i64>)>,
    host: Option<&crate::resource_report::ResourceReport>,
    broker: Option<Value>,
    schema_version: i32,
) -> Result<Payload, Failure> {
    let state_status = if counts.is_some() {
        "ready"
    } else {
        "unavailable"
    }
    .to_owned();
    let (workspace_count, queued, running) = counts.unwrap_or_default();
    let slots = global_slots(host, broker.as_ref());
    let (total, installed, agent, qualified, profile) = counts
        .and_then(|_| crate::developer_components::status_counts().ok())
        .unwrap_or((0, 0, 0, 0, "pending"));
    Payload::object(LabStatus {
        access_profile: access_profile.to_string(),
        product: "MCP Lab",
        version: env!("CARGO_PKG_VERSION"),
        core_status: "ready",
        state_status,
        product_stage: "foundation",
        developer_profile_status: profile,
        developer_component_count: total,
        installed_developer_component_count: installed,
        component_integrity_status: "not_checked",
        agent_side_developer_component_count: agent,
        qualified_developer_component_count: qualified,
        registered_workspace_count: workspace_count,
        schema_version,
        mcp_interface_version: MCP_INTERFACE_VERSION,
        build_git_sha: option_env!("MCP_LAB_GIT_SHA").unwrap_or("unknown"),
        workflow_queued_runs: queued,
        workflow_running_runs: running,
        worker_capacity: slots.worker_capacity,
        host_resource_slots: slots.host_resource_slots,
        broker_capacity: broker,
        effective_worker_capacity: slots.effective_worker_capacity,
    })
}

// ---------------------------------------------------------------------------
// lab_backup
// ---------------------------------------------------------------------------

#[derive(Serialize)]
struct BackupRef {
    id: String,
    path: String,
}

pub(super) fn lab_backup(
    root: &Directory,
    writable: bool,
    action: &str,
    reference: Option<&str>,
    confirmed: bool,
) -> Result<Payload, Failure> {
    match action {
        "list" => Payload::object(json!({ "backups": list_backups(root)? })),
        "verify" => {
            let manifest = match reference {
                Some(reference) => verify_backup(root, reference)?,
                None => {
                    let id =
                        latest_backup_id(root)?.ok_or(LabError("no backups found to verify"))?;
                    verify_backup(root, &id)?
                }
            };
            Payload::object(manifest)
        }
        "create" | "restore" => {
            if !writable {
                return Err(LabError(WRITE_REFUSED).into());
            }
            match action {
                "create" => {
                    let backup = create_backup(root)?;
                    Payload::object(backup)
                }
                "restore" => {
                    let Some(reference) = reference else {
                        return Err(
                            LabError("restore requires a backup ID or absolute path").into()
                        );
                    };
                    if !confirmed {
                        return Err(LabError(
                            "restore requires explicit confirmation of the selected backup",
                        )
                        .into());
                    }
                    let backup = restore_backup(root, reference)?;
                    Payload::object(backup)
                }
                _ => unreachable!(),
            }
        }
        _ => Err(format!("unknown backup action: {action}").into()),
    }
}

fn new_backup_id() -> Result<String, Failure> {
    let stamp = SystemTime::now().duration_since(UNIX_EPOCH)?.as_micros();
    Ok(format!(
        "{BACKUP_ID_PREFIX}{stamp}-{}",
        &Uuid::new_v4().simple().to_string()[..4]
    ))
}

fn backups_dir(root: &Directory) -> Result<Directory, Failure> {
    match mkdirat(root.fd(), BACKUP_DIR, Mode::from_raw_mode(0o700)) {
        Ok(()) | Err(rustix::io::Errno::EXIST) => {}
        Err(error) => return Err(error.into()),
    }
    root.optional_private_subdir(BACKUP_DIR)?
        .ok_or_else(|| LabError("backup directory is unavailable").into())
}

fn resolve_backup(root: &Directory, reference: &str) -> Result<Directory, Failure> {
    if !std::path::Path::new(reference).is_absolute() {
        return root.subdir(BACKUP_DIR)?.subdir(reference);
    }
    // An explicit absolute bundle does not require creating the default directory.
    match rustix::fs::open(
        reference,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    ) {
        Ok(fd) => Ok(Directory::from_fd(fd)),
        Err(_) => Err(format!("backup not found: {reference}").into()),
    }
}

fn read_manifest(bundle: &Directory) -> Result<(Map<String, Value>, &'static str), Failure> {
    let raw = bundle.read_file(MANIFEST, MAX_MANIFEST)?;
    parse_backup_manifest(&raw)
}

fn read_verified_manifest(
    bundle: &Directory,
) -> Result<(Map<String, Value>, &'static str), Failure> {
    crate::fixture::require_owner_only(&rustix::fs::fstat(bundle.fd())?)?;
    let raw = bundle
        .optional_private_file(MANIFEST, MAX_MANIFEST)?
        .ok_or(LabError("backup manifest is missing"))?;
    parse_backup_manifest(&raw)
}

fn parse_backup_manifest(raw: &[u8]) -> Result<(Map<String, Value>, &'static str), Failure> {
    let Value::Object(manifest) = crate::parse_unique_json(raw)? else {
        return Err(LabError("unsupported backup manifest schema version").into());
    };
    if manifest.get("schema") != Some(&json!(1)) {
        return Err(LabError("unsupported backup manifest schema version").into());
    }
    let files = manifest
        .get("files")
        .and_then(Value::as_object)
        .ok_or(LabError("backup manifest or file checksums do not match"))?;
    let database = backup_database(files)?;
    Ok((manifest, database))
}

fn backup_database(files: &Map<String, Value>) -> Result<&'static str, Failure> {
    // Exactly one root registry. Never guess from a suffix or prefer one of two.
    match (
        files.contains_key(WRITABLE_DATABASE),
        files.contains_key(STATE_DATABASE),
    ) {
        (true, false) => Ok(WRITABLE_DATABASE),
        (false, true) => Ok(STATE_DATABASE),
        _ => Err(LabError("backup manifest or file checksums do not match").into()),
    }
}

fn open_regular(
    dir: &impl rustix::fd::AsFd,
    name: &str,
) -> Result<(File, rustix::fs::Stat), Failure> {
    let file = File::from(rustix::fs::openat(
        dir,
        name,
        OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::empty(),
    )?);
    let info = rustix::fs::fstat(&file)?;
    if FileType::from_raw_mode(info.st_mode) != FileType::RegularFile
        || info.st_nlink != 1
        || info.st_uid != rustix::process::getuid().as_raw()
    {
        return Err(LabError("backup entry is not an owned single-link regular file").into());
    }
    Ok((file, info))
}

const HASH_BUFFER_SIZE: usize = 64 * 1024;

pub(super) fn hash_reader(reader: impl Read) -> Result<String, Failure> {
    hash_reader_with_buffer(reader, &mut [0; HASH_BUFFER_SIZE])
}

fn hash_reader_with_buffer(
    mut reader: impl Read,
    buffer: &mut [u8; HASH_BUFFER_SIZE],
) -> Result<String, Failure> {
    let mut digest = Sha256::new();
    loop {
        let count = reader.read(buffer)?;
        if count == 0 {
            break;
        }
        digest.update(&buffer[..count]);
    }
    Ok(crate::lower_hex(&digest.finalize()))
}

fn hash_backup_file(
    file: File,
    before: &rustix::fs::Stat,
    buffer: &mut [u8; HASH_BUFFER_SIZE],
) -> Result<String, Failure> {
    let size = u64::try_from(before.st_size)?;
    if FileType::from_raw_mode(before.st_mode) != FileType::RegularFile || before.st_nlink != 1 {
        return Err(LabError("backup entry is not a single-link regular file").into());
    }
    let limit = size
        .checked_add(1)
        .ok_or(LabError("backup file is too large"))?;
    let mut bounded = file.take(limit);
    let digest = hash_reader_with_buffer(&mut bounded, buffer)?;
    let after = rustix::fs::fstat(bounded.get_ref())?;
    if limit - bounded.limit() != size || !crate::fixture::same_file_version(before, &after) {
        return Err(LabError("backup file changed while being hashed").into());
    }
    Ok(digest)
}

fn inventory(dir: &Directory) -> Result<Map<String, Value>, Failure> {
    // One map and reusable path/read buffers for the whole traversal.
    let mut records = Map::new();
    inventory_with_buffer(
        dir,
        &mut [0; HASH_BUFFER_SIZE],
        &mut String::new(),
        &mut records,
    )?;
    Ok(records)
}

fn inventory_with_buffer(
    dir: &Directory,
    buffer: &mut [u8; HASH_BUFFER_SIZE],
    path: &mut String,
    records: &mut Map<String, Value>,
) -> Result<(), Failure> {
    for entry in dir.entries()? {
        let entry = entry?;
        let name = entry.file_name().to_str()?;
        if name == "." || name == ".." {
            continue;
        }
        let parent_len = path.len();
        path.push_str(name);
        if entry.file_type() == FileType::Directory {
            path.push('/');
            inventory_with_buffer(&dir.subdir(name)?, buffer, path, records)?;
        } else {
            let file = dir.open_file(name, u64::MAX)?;
            let before = rustix::fs::fstat(&file)?;
            let digest = hash_backup_file(file, &before, buffer)?;
            records.insert(path.clone(), json!(digest));
        }
        path.truncate(parent_len);
    }
    Ok(())
}
fn check_database(fd: &File) -> Result<(), Failure> {
    let path = format!("/proc/self/fd/{}", fd.as_raw_fd());
    let db =
        rusqlite::Connection::open_with_flags(path, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    let mut query = db.prepare("PRAGMA quick_check")?;
    let mut rows = query.query([])?;
    let ok = match rows.next()? {
        Some(row) => row.get_ref(0)?.as_str()? == "ok",
        None => false,
    };
    if !ok || rows.next()?.is_some() {
        return Err(LabError("backup SQLite integrity check failed").into());
    }
    Ok(())
}

fn copy_backup_file(
    input: File,
    before: &rustix::fs::Stat,
    output: &mut File,
) -> Result<(), Failure> {
    let dst = rustix::fs::fstat(&*output)?;
    if FileType::from_raw_mode(dst.st_mode) != FileType::RegularFile
        || dst.st_nlink != 1
        || (before.st_dev, before.st_ino) == (dst.st_dev, dst.st_ino)
    {
        return Err(LabError("backup destination is not an independent regular file").into());
    }
    let size = u64::try_from(before.st_size)?;
    output.set_len(0)?;
    if crate::store_migration::fault_inject("backup-mid-copy") {
        return Err(LabError("injected backup copy failure").into());
    }
    let mut bounded = input.take(size);
    let copied = std::io::copy(&mut bounded, output)?;
    let after = rustix::fs::fstat(bounded.get_ref())?;
    if copied != size || !crate::fixture::same_file_version(before, &after) {
        return Err(LabError("backup source changed while being copied").into());
    }
    Ok(())
}

fn copy_tree(
    source: &impl rustix::fd::AsFd,
    dest: &impl rustix::fd::AsFd,
    skip: &str,
) -> Result<(), Failure> {
    for entry in rustix::fs::Dir::read_from(source)? {
        let entry = entry?;
        let name = entry
            .file_name()
            .to_str()
            .map_err(|_| LabError("backup entry name is not valid UTF-8"))?;
        if name == "." || name == ".." {
            continue;
        }
        if name == skip {
            continue;
        }
        if entry.file_type() == FileType::Directory {
            let child = rustix::fs::openat(
                source,
                name,
                OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                Mode::empty(),
            )?;
            // A restore merges into a live fixture that already holds these dirs.
            let _ = mkdirat(dest, name, Mode::from_raw_mode(0o700));
            let created = rustix::fs::openat(
                dest,
                name,
                OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                Mode::empty(),
            )?;
            // Exclude only the top-level backup destination, not nested data.
            copy_tree(&child, &created, "")?;
        } else {
            let (input, before) = open_regular(source, name)?;
            let mut output = File::from(rustix::fs::openat(
                dest,
                name,
                OFlags::WRONLY
                    | OFlags::CREATE
                    | OFlags::NOFOLLOW
                    | OFlags::NONBLOCK
                    | OFlags::CLOEXEC,
                Mode::from_raw_mode(0o600),
            )?);
            copy_backup_file(input, &before, &mut output)?;
        }
    }
    Ok(())
}
/// Match the first row of the descending backup inventory, without decoding
/// older manifests after we find the newest structurally valid one.
fn latest_backup_id(root: &Directory) -> Result<Option<String>, Failure> {
    let Some(dir) = root.optional_subdir(BACKUP_DIR)? else {
        return Ok(None);
    };
    let mut ids = Vec::new();
    for entry in dir.entries()? {
        let entry = entry?;
        if let Ok(id) = entry.file_name().to_str() {
            ids.push(id.to_owned());
        }
    }
    ids.sort_unstable_by(|left, right| right.cmp(left));
    Ok(ids.into_iter().find(|id| {
        dir.subdir(id)
            .is_ok_and(|bundle| read_manifest(&bundle).is_ok())
    }))
}

fn list_backups(root: &Directory) -> Result<Vec<Value>, Failure> {
    let Some(dir) = root.optional_subdir(BACKUP_DIR)? else {
        return Ok(Vec::new());
    };
    let mut items = Vec::new();
    for entry in dir.entries()? {
        let entry = entry?;
        let Ok(id) = entry.file_name().to_str() else {
            continue;
        };
        let Ok(bundle) = dir.subdir(id) else {
            continue;
        };
        let Ok((manifest, _)) = read_manifest(&bundle) else {
            continue;
        };
        items.push(json!({
            "id": id,
            "path": format!("{BACKUP_DIR}/{id}"),
            "created_at": manifest.get("created_at"),
            "state_dir": manifest.get("state_dir"),
            "beads_stores": manifest.get("beads_stores").and_then(Value::as_object).map_or(0, Map::len),
            "file_count": manifest.get("files").and_then(Value::as_object).map_or(0, Map::len),
            "beads_export_skipped": manifest.get("beads_export_skipped").and_then(Value::as_array).map_or(0, Vec::len),
        }));
    }
    items.sort_by(|left, right| {
        right["id"]
            .as_str()
            .unwrap_or_default()
            .cmp(left["id"].as_str().unwrap_or_default())
    });
    Ok(items)
}

fn verified_content(
    bundle: &Directory,
    manifest: &Map<String, Value>,
    database: &str,
) -> Result<Directory, Failure> {
    let content = bundle.subdir("state")?;
    if manifest.get("files").and_then(Value::as_object) != Some(&inventory(&content)?) {
        return Err(LabError("backup manifest or file checksums do not match").into());
    }
    check_database(&content.open_file(database, u64::MAX)?)?;
    Ok(content)
}

fn verify_backup(root: &Directory, reference: &str) -> Result<Map<String, Value>, Failure> {
    let bundle = resolve_backup(root, reference)?;
    let (manifest, database) = read_verified_manifest(&bundle)?;
    verified_content(&bundle, &manifest, database)?;
    Ok(manifest)
}

fn write_backup_manifest(dest: &impl rustix::fd::AsFd, manifest: &Value) -> Result<(), Failure> {
    let raw = crate::json_bytes_bounded(manifest, MAX_MANIFEST as usize, false)
        .map_err(|_| LabError("backup manifest exceeds size limit"))?;
    crate::extras::publish_new_file(dest, MANIFEST, &raw)
}

fn create_backup(root: &Directory) -> Result<BackupRef, Failure> {
    let dir = backups_dir(root)?;
    let id = new_backup_id()?;
    match mkdirat(dir.fd(), &id, Mode::from_raw_mode(0o700)) {
        Ok(()) => {}
        Err(rustix::io::Errno::EXIST) => {
            return Err(LabError(
                "choose a new backup destination outside the active state directory",
            )
            .into());
        }
        Err(error) => return Err(error.into()),
    }
    let dest = rustix::fs::openat(
        dir.fd(),
        &id,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    if let Err(error) = populate_backup(root, &dest) {
        // Remove only the directory created for this attempt, never an alias
        // or a pre-existing backup. Preserve the original failure on success.
        crate::store_migration::remove_pinned_tree(&dir, &id, &dest)
            .map_err(|_| LabError("backup creation failed; cleanup requires reconciliation"))?;
        return Err(error);
    }
    Ok(BackupRef {
        path: format!("{BACKUP_DIR}/{id}"),
        id,
    })
}

fn populate_backup(root: &Directory, dest: &OwnedFd) -> Result<(), Failure> {
    mkdirat(dest, "state", Mode::from_raw_mode(0o700))?;
    let content = rustix::fs::openat(
        dest,
        "state",
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    copy_tree(&root.fd(), &content, BACKUP_DIR)?;
    let content = Directory::from_fd(content);
    let files = inventory(&content)?;
    // Reject an unverifiable registry before publishing the manifest.
    let database = backup_database(&files)?;
    check_database(&content.open_file(database, u64::MAX)?)?;
    let manifest = json!({
        "schema": 1,
        "state_dir": STATE_DIR_STAMP,
        "created_at": SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|since| since.as_secs())
            .unwrap_or_default(),
        "files": files,
    });
    write_backup_manifest(dest, &manifest)
}

fn restore_backup(root: &Directory, reference: &str) -> Result<BackupRef, Failure> {
    let bundle = resolve_backup(root, reference)?;
    let (manifest, database) = read_verified_manifest(&bundle)?;
    if manifest.get("state_dir") != Some(&json!(STATE_DIR_STAMP)) {
        return Err(LabError("restore requires the original absolute MCP Lab state path").into());
    }
    let content = verified_content(&bundle, &manifest, database)?;
    if crate::store_migration::fault_inject("restore-before-mutation") {
        return Err(LabError("injected restore failure before live mutation").into());
    }
    // This fixture merges the whole bundled tree, including its synthetic Beads store.
    let root_fd = root.fd();
    for name in [STATE_DATABASE, "runs"] {
        let _ = unlinkat(root_fd, name, rustix::fs::AtFlags::empty());
    }
    copy_tree(&content.fd(), &root_fd, "")?;
    Ok(BackupRef {
        id: reference.to_string(),
        path: format!("{BACKUP_DIR}/{reference}"),
    })
}

// ---------------------------------------------------------------------------
// owner-update tools
// ---------------------------------------------------------------------------

const REQUEST_LIMIT: usize = 64 * 1024;
const REPLY_LIMIT: usize = 512 * 1024;
const UPDATE_TIMEOUT: Duration = Duration::from_secs(90);
const CHANNEL_UNAVAILABLE: &str =
    "Update channel unavailable. Check lab_update_history before retrying.";
const APPROVAL_REQUIRED: &str = "Obtain explicit approval for this exact production preview";
const REFUSED: &str = "Update refused. Check owner configuration, history and preview.";

async fn update_call(action: &str, fields: Map<String, Value>) -> Result<Value, Failure> {
    let socket = std::env::var("MCP_LAB_UPDATE_SOCKET").unwrap_or_default();
    if !socket.starts_with('/') {
        return Err(LabError("Owner update connection is not configured").into());
    }
    let mut payload = fields;
    payload.insert("action".into(), json!(action));
    let raw = crate::json_bytes_bounded(&payload, REQUEST_LIMIT, true)
        .map_err(|_| LabError("host message too large"))?;
    update_exchange(&socket, raw, UPDATE_TIMEOUT).await
}

// A newline is part of the wire budget. Never allocate more than that
// budget, even for arbitrarily fragmented replies.
async fn read_update_frame(mut reader: impl AsyncRead + Unpin) -> Result<Vec<u8>, Failure> {
    let mut line = Vec::new();
    let mut chunk = [0_u8; 8192];
    while line.len() < REPLY_LIMIT {
        let remaining = (REPLY_LIMIT - line.len()).min(chunk.len());
        let count = reader.read(&mut chunk[..remaining]).await?;
        if count == 0 {
            break;
        }
        let newline = chunk[..count].iter().position(|byte| *byte == b'\n');
        let used = newline.map_or(count, |index| index + 1);
        crate::extend_bounded(&mut line, &chunk[..used], REPLY_LIMIT, 0)?;
        if newline.is_some() {
            return Ok(line);
        }
    }
    Err(LabError(CHANNEL_UNAVAILABLE).into())
}

async fn update_exchange(socket: &str, raw: Vec<u8>, budget: Duration) -> Result<Value, Failure> {
    let exchange = async {
        let mut stream = UnixStream::connect(socket).await?;
        stream.write_all(&raw).await?;
        drop(raw);
        read_update_frame(stream).await
    };
    let line = match timeout(budget, exchange).await {
        Ok(Ok(line)) => line,
        Ok(Err(_)) | Err(_) => return Err(LabError(CHANNEL_UNAVAILABLE).into()),
    };
    let result = crate::parse_unique_json(&line).map_err(|_| LabError(CHANNEL_UNAVAILABLE))?;
    let ok = result
        .as_object()
        .and_then(|object| object.get("ok"))
        .and_then(Value::as_bool);
    if ok.is_none() {
        return Err(LabError(CHANNEL_UNAVAILABLE).into());
    }
    if ok != Some(true) {
        return Err(LabError(REFUSED).into());
    }
    Ok(result)
}

fn plan_id_error() -> Failure {
    LabError("plan_id: String should match '^[a-f0-9]{64}$'").into()
}

fn valid_plan_id(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
}

fn source_error() -> Failure {
    LabError("source: Input should be 'local', 'github' or 'rollback'").into()
}

pub(super) async fn lab_update_status() -> Result<Payload, Failure> {
    Payload::object(update_call("status", Map::new()).await?)
}

pub(super) async fn lab_update_preview(args: Map<String, Value>) -> Result<Payload, Failure> {
    let source = args
        .get("source")
        .and_then(Value::as_str)
        .filter(|source| matches!(*source, "local" | "github" | "rollback"))
        .ok_or_else(source_error)?;
    Payload::object(
        update_call(
            "preview",
            Map::from_iter([("source".into(), json!(source))]),
        )
        .await?,
    )
}

pub(super) async fn lab_update_apply(args: Map<String, Value>) -> Result<Payload, Failure> {
    let source = args
        .get("source")
        .and_then(Value::as_str)
        .filter(|source| matches!(*source, "local" | "github"))
        .ok_or_else(source_error)?;
    let plan_id = args
        .get("plan_id")
        .and_then(Value::as_str)
        .filter(|plan_id| valid_plan_id(plan_id))
        .ok_or_else(plan_id_error)?;
    let confirmed = args
        .get("confirmed")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    if !confirmed {
        return Err(LabError(APPROVAL_REQUIRED).into());
    }
    Payload::object(
        update_call(
            "apply",
            Map::from_iter([
                ("source".into(), json!(source)),
                ("plan_id".into(), json!(plan_id)),
                ("confirmed".into(), json!(confirmed)),
            ]),
        )
        .await?,
    )
}

pub(super) async fn lab_update_rollback(args: Map<String, Value>) -> Result<Payload, Failure> {
    let plan_id = args
        .get("plan_id")
        .and_then(Value::as_str)
        .filter(|plan_id| valid_plan_id(plan_id))
        .ok_or_else(plan_id_error)?;
    let confirmed = args
        .get("confirmed")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    if !confirmed {
        return Err(LabError(APPROVAL_REQUIRED).into());
    }
    Payload::object(
        update_call(
            "rollback",
            Map::from_iter([
                ("source".into(), json!("rollback")),
                ("plan_id".into(), json!(plan_id)),
                ("confirmed".into(), json!(confirmed)),
            ]),
        )
        .await?,
    )
}

pub(super) async fn lab_update_history(args: Map<String, Value>) -> Result<Payload, Failure> {
    let offset = match args.get("offset") {
        None => 0,
        Some(Value::Number(number)) if number.as_i64().is_some_and(|value| value >= 0) => {
            number.as_i64().unwrap()
        }
        _ => return Err(LabError("offset: Input should be a valid integer").into()),
    };
    Payload::object(
        update_call(
            "history",
            Map::from_iter([("offset".into(), json!(offset))]),
        )
        .await?,
    )
}

/// Live-mode owner-update dispatch. The observer route calls this for the
/// Full-access update tools; it reuses the same bounded owner-socket exchange.
pub(super) async fn lab_update_live(
    name: &str,
    args: &Map<String, Value>,
) -> Result<Payload, Failure> {
    match name {
        "lab_update_status" => lab_update_status().await,
        "lab_update_preview" => lab_update_preview(args.clone()).await,
        "lab_update_apply" => lab_update_apply(args.clone()).await,
        "lab_update_rollback" => lab_update_rollback(args.clone()).await,
        "lab_update_history" => lab_update_history(args.clone()).await,
        _ => Err(LabError("unsupported update action").into()),
    }
}

#[cfg(test)]
mod bounded_io_tests {
    use super::*;

    #[test]
    fn update_plan_id_matches_regex_contract() {
        let oracle = regex_lite::Regex::new(r"^[a-f0-9]{64}$").unwrap();
        for size in 0..=128 {
            let input = "a".repeat(size);
            assert_eq!(valid_plan_id(&input), oracle.is_match(&input));
        }
        let mut bytes = [b'a'; 64];
        for index in 0..bytes.len() {
            for byte in 0..=127 {
                bytes[index] = byte;
                let input = std::str::from_utf8(&bytes).unwrap();
                assert_eq!(valid_plan_id(input), oracle.is_match(input), "{input:?}");
            }
            bytes[index] = b'a';
        }
        for input in [
            "é".repeat(32),
            "０".repeat(64),
            "a".repeat(63) + "\n",
            "a".repeat(64) + "\n",
            "0".repeat(64),
            "f".repeat(64),
        ] {
            assert_eq!(valid_plan_id(&input), oracle.is_match(&input), "{input:?}");
        }
    }

    #[tokio::test]
    async fn update_frame_bounds_capacity_for_fragmented_replies() -> Result<(), Failure> {
        for size in [1, 17, 8191, 8192, 8193, REPLY_LIMIT - 1, REPLY_LIMIT] {
            let mut input = vec![b'x'; size];
            input[size - 1] = b'\n';
            let (mut writer, reader) = tokio::io::duplex(3001);
            let send = async {
                writer.write_all(&input).await?;
                Ok::<_, std::io::Error>(())
            };
            let (frame, sent) = tokio::join!(read_update_frame(reader), send);
            sent?;
            let frame = frame?;
            assert_eq!(frame, input);
            assert!(frame.capacity() <= REPLY_LIMIT);
        }
        for size in [0, REPLY_LIMIT - 1, REPLY_LIMIT, REPLY_LIMIT + 1] {
            let input = vec![b'x'; size];
            assert!(read_update_frame(input.as_slice()).await.is_err());
        }
        let mut oversized = vec![b'x'; REPLY_LIMIT];
        oversized.push(b'\n');
        assert!(read_update_frame(oversized.as_slice()).await.is_err());
        assert_eq!(read_update_frame(b"{}\nignored".as_slice()).await?, b"{}\n");
        Ok(())
    }

    #[tokio::test]
    async fn update_exchange_checks_frames_and_shared_deadline() -> Result<(), Failure> {
        let root = std::env::temp_dir().join(format!("mcp-lab-update-{}", Uuid::new_v4()));
        std::fs::create_dir(&root)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&root);
        let path = root.join("socket");
        let listener = tokio::net::UnixListener::bind(&path)?;
        let socket = path.to_str().unwrap();
        let request = b"{\"action\":\"status\"}\n";
        for (frame, expected) in [
            (b"{\"ok\":true}\n".as_slice(), None),
            (b"{\"ok\":false}\n".as_slice(), Some(REFUSED)),
            (b"{\"ok\":true}".as_slice(), Some(CHANNEL_UNAVAILABLE)),
            (b"{\"ok\":1}\n".as_slice(), Some(CHANNEL_UNAVAILABLE)),
            (
                b"{\"ok\":false,\"ok\":true}\n".as_slice(),
                Some(CHANNEL_UNAVAILABLE),
            ),
            (
                b"{\"ok\":true,\"ok\":false}\n".as_slice(),
                Some(CHANNEL_UNAVAILABLE),
            ),
            (
                b"{\"ok\":true,\"\\u006fk\":true}\n".as_slice(),
                Some(CHANNEL_UNAVAILABLE),
            ),
            (
                b"{\"ok\":true,\"result\":{\"status\":\"failed\",\"status\":\"done\"}}\n"
                    .as_slice(),
                Some(CHANNEL_UNAVAILABLE),
            ),
        ] {
            let server = async {
                let (mut stream, _) = listener.accept().await?;
                let mut received = vec![0; request.len()];
                stream.read_exact(&mut received).await?;
                assert_eq!(received, request);
                stream.write_all(frame).await?;
                Ok::<_, Failure>(())
            };
            let (response, served) = tokio::join!(
                update_exchange(socket, request.to_vec(), Duration::from_secs(2)),
                server
            );
            served?;
            match expected {
                Some(message) => assert_eq!(response.unwrap_err().to_string(), message),
                None => assert_eq!(response?["ok"], true),
            }
        }
        let server = async {
            let (mut stream, _) = listener.accept().await?;
            let mut received = vec![0; request.len()];
            stream.read_exact(&mut received).await?;
            assert_eq!(received, request);
            tokio::time::sleep(Duration::from_millis(100)).await;
            Ok::<_, Failure>(())
        };
        let (response, served) = tokio::join!(
            update_exchange(socket, request.to_vec(), Duration::from_millis(20)),
            server
        );
        served?;
        assert_eq!(response.unwrap_err().to_string(), CHANNEL_UNAVAILABLE);
        Ok(())
    }

    #[test]
    fn backup_hash_rejects_changed_file_version() -> Result<(), Failure> {
        let root = std::env::temp_dir().join(format!("mcp-lab-backup-hash-{}", Uuid::new_v4()));
        std::fs::create_dir(&root)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&root);
        let path = root.join("payload");
        let mut buffer = [0; HASH_BUFFER_SIZE];
        std::fs::write(&path, b"original")?;
        let file = File::open(&path)?;
        let before = rustix::fs::fstat(&file)?;
        assert_eq!(
            hash_backup_file(file, &before, &mut buffer)?,
            hash_reader(b"original".as_slice())?
        );
        let file = File::open(&path)?;
        let before = rustix::fs::fstat(&file)?;
        std::fs::OpenOptions::new()
            .append(true)
            .open(&path)?
            .write_all(b" appended")?;
        assert!(hash_backup_file(file, &before, &mut buffer).is_err());
        let file = File::open(&path)?;
        let before = rustix::fs::fstat(&file)?;
        std::fs::OpenOptions::new()
            .write(true)
            .open(&path)?
            .set_len(1)?;
        assert!(hash_backup_file(file, &before, &mut buffer).is_err());
        let file = File::open(&path)?;
        let before = rustix::fs::fstat(&file)?;
        std::fs::hard_link(&path, root.join("alias"))?;
        assert!(hash_backup_file(file, &before, &mut buffer).is_err());
        Ok(())
    }

    #[test]
    fn streaming_hash_matches_reference_across_chunks() {
        let mut buffer = [0; HASH_BUFFER_SIZE];
        for size in [200000, 65537, 65536, 65535, 1, 0] {
            let bytes: Vec<u8> = (0..size).map(|i| (i % 251) as u8).collect();
            let expected: String = Sha256::digest(&bytes)
                .iter()
                .map(|b| format!("{b:02x}"))
                .collect();
            assert_eq!(hash_reader(bytes.as_slice()).unwrap(), expected);
            assert_eq!(
                hash_reader_with_buffer(bytes.as_slice(), &mut buffer).unwrap(),
                expected
            );
        }
    }

    #[test]
    fn backup_copy_rejects_changed_source_version() -> Result<(), Failure> {
        let root = std::env::temp_dir().join(format!("mcp-lab-copy-version-{}", Uuid::new_v4()));
        std::fs::create_dir(&root)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&root);
        let source = root.join("source");
        let target = root.join("target");
        let dir = rustix::fs::open(&root, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty())?;
        for data in [b"original".as_slice(), b"".as_slice()] {
            std::fs::write(&source, data)?;
            let (input, before) = open_regular(&dir, "source")?;
            let mut output = File::create(&target)?;
            copy_backup_file(input, &before, &mut output)?;
            assert_eq!(std::fs::read(&target)?, data);
        }
        std::fs::write(&source, b"original")?;
        let (input, before) = open_regular(&dir, "source")?;
        std::fs::OpenOptions::new()
            .append(true)
            .open(&source)?
            .write_all(b" appended")?;
        let mut output = File::create(&target)?;
        assert!(copy_backup_file(input, &before, &mut output).is_err());
        assert_eq!(std::fs::read(&target)?, b"original");
        let (input, before) = open_regular(&dir, "source")?;
        std::fs::OpenOptions::new()
            .write(true)
            .open(&source)?
            .set_len(1)?;
        let mut output = File::create(&target)?;
        assert!(copy_backup_file(input, &before, &mut output).is_err());
        let (input, before) = open_regular(&dir, "source")?;
        std::fs::hard_link(&source, root.join("alias"))?;
        let mut output = File::create(&target)?;
        assert!(copy_backup_file(input, &before, &mut output).is_err());
        Ok(())
    }

    #[test]
    fn backup_copy_rejects_external_hardlink_before_writing() -> Result<(), Failure> {
        let path = std::env::temp_dir().join(format!("mcp-lab-backup-test-{}", Uuid::new_v4()));
        std::fs::create_dir(&path)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&path);
        let src = path.join("src");
        let dst = path.join("dst");
        std::fs::create_dir(&src)?;
        std::fs::create_dir(&dst)?;
        std::fs::write(path.join("outside"), b"outside")?;
        std::fs::hard_link(path.join("outside"), src.join("payload"))?;
        std::fs::write(dst.join("payload"), b"keep")?;
        let src_fd = rustix::fs::open(&src, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty())?;
        let dst_fd = rustix::fs::open(&dst, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty())?;
        assert!(copy_tree(&src_fd, &dst_fd, "").is_err());
        assert_eq!(std::fs::read(dst.join("payload"))?, b"keep");
        assert_eq!(std::fs::read(path.join("outside"))?, b"outside");
        std::fs::remove_file(src.join("payload"))?;
        std::fs::write(src.join("payload"), b"owned")?;
        copy_tree(&src_fd, &dst_fd, "")?;
        assert_eq!(std::fs::read(dst.join("payload"))?, b"owned");
        Ok(())
    }

    #[test]
    fn backup_copy_skips_only_root_backup_directory() {
        let path = std::env::temp_dir().join(format!("mcp-lab-backup-test-{}", Uuid::new_v4()));
        std::fs::create_dir(&path).unwrap();
        let src = path.join("src");
        let dst = path.join("dst");
        std::fs::create_dir_all(src.join("backups")).unwrap();
        std::fs::create_dir_all(src.join("nested/backups")).unwrap();
        std::fs::create_dir(&dst).unwrap();
        std::fs::write(src.join("backups/old"), b"exclude").unwrap();
        std::fs::write(src.join("nested/backups/data"), b"preserve").unwrap();
        let src_fd =
            rustix::fs::open(&src, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty()).unwrap();
        let dst_fd =
            rustix::fs::open(&dst, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty()).unwrap();
        let result = copy_tree(&src_fd, &dst_fd, "backups");
        let nested = std::fs::read(dst.join("nested/backups/data"));
        let excluded = !dst.join("backups").exists();
        drop(src_fd);
        drop(dst_fd);
        std::fs::remove_dir_all(&path).unwrap();
        result.unwrap();
        assert_eq!(nested.unwrap(), b"preserve");
        assert!(excluded);
    }

    #[test]
    fn backup_copy_rejects_non_utf8_name_alias() {
        use std::{ffi::OsStr, os::unix::ffi::OsStrExt};

        let path = std::env::temp_dir().join(format!("mcp-lab-backup-test-{}", Uuid::new_v4()));
        std::fs::create_dir(&path).unwrap();
        let src = path.join("src");
        let dst = path.join("dst");
        std::fs::create_dir(&src).unwrap();
        std::fs::create_dir(&dst).unwrap();
        // Lossy conversion would open the valid name instead of the invalid one.
        std::fs::write(src.join("payload\u{fffd}"), b"valid").unwrap();
        std::fs::write(src.join(OsStr::from_bytes(b"payload\xff")), b"invalid").unwrap();
        let src_fd =
            rustix::fs::open(&src, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty()).unwrap();
        let dst_fd =
            rustix::fs::open(&dst, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty()).unwrap();
        let result = copy_tree(&src_fd, &dst_fd, "");
        drop(src_fd);
        drop(dst_fd);
        std::fs::remove_dir_all(&path).unwrap();
        assert!(
            result.is_err(),
            "non-UTF-8 name must not alias a valid entry"
        );
    }

    #[test]
    fn backup_copy_and_hash_reject_symlink() {
        let path = std::env::temp_dir().join(format!("mcp-lab-backup-test-{}", Uuid::new_v4()));
        std::fs::create_dir(&path).unwrap();
        {
            let src = path.join("src");
            let dst = path.join("dst");
            std::fs::create_dir(&src).unwrap();
            std::fs::create_dir(&dst).unwrap();
            std::fs::write(src.join("payload"), vec![42; 200000]).unwrap();
            let src_fd =
                rustix::fs::open(&src, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty()).unwrap();
            let dst_fd =
                rustix::fs::open(&dst, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty()).unwrap();
            let src_dir = Directory::from_fd(src_fd);
            let dst_dir = Directory::from_fd(dst_fd);
            copy_tree(&src_dir.fd(), &dst_dir.fd(), "").unwrap();
            assert_eq!(inventory(&src_dir).unwrap(), inventory(&dst_dir).unwrap());
            std::os::unix::fs::symlink(src.join("payload"), src.join("link")).unwrap();
            assert!(inventory(&src_dir).is_err());
            assert!(copy_tree(&src_dir.fd(), &dst_dir.fd(), "").is_err());
        }
        std::fs::remove_dir_all(&path).unwrap();
    }
}

#[cfg(test)]
mod backup_tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    #[test]
    fn backup_inventory_preserves_nested_paths_and_digests() -> Result<(), Failure> {
        let root = std::env::temp_dir().join(format!("mcp-lab-inventory-{}", Uuid::new_v4()));
        std::fs::create_dir(&root)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&root);
        std::fs::create_dir_all(root.join("alpha/日本語/deep"))?;
        std::fs::create_dir_all(root.join("beta/empty"))?;
        let files = [
            ("root.txt", b"root".as_slice()),
            ("alpha/leaf.txt", b"first".as_slice()),
            ("alpha/日本語/deep/leaf.txt", b"nested".as_slice()),
            ("beta/leaf.txt", b"".as_slice()),
        ];
        let mut expected = Map::new();
        for (name, data) in files {
            std::fs::write(root.join(name), data)?;
            expected.insert(name.to_owned(), json!(hash_reader(data)?));
        }
        let fd = rustix::fs::open(
            &root,
            OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::empty(),
        )?;
        let directory = Directory::from_fd(fd);
        assert_eq!(inventory(&directory)?, expected);
        Ok(())
    }

    #[test]
    fn backup_manifest_rejects_duplicate_fields() -> Result<(), Failure> {
        for raw in [
            br#"{"schema":2,"schema":1,"files":{"state.sqlite3":"digest"}}"#.as_slice(),
            br#"{"schema":1,"files":{},"files":{"state.sqlite3":"digest"}}"#.as_slice(),
            br#"{"schema":1,"files":{"state.sqlite3":"wrong","state.sqlite3":"digest"}}"#
                .as_slice(),
            br#"{"schema":1,"files":{"state.sqlite3":"wrong","state\u002esqlite3":"digest"}}"#
                .as_slice(),
        ] {
            assert!(
                parse_backup_manifest(raw).is_err(),
                "duplicate manifest field accepted"
            );
        }
        let (manifest, database) = parse_backup_manifest(
            br#"{"schema":1,"files":{"state.sqlite3":"digest"},"created_at":1}"#,
        )?;
        assert_eq!(database, STATE_DATABASE);
        assert_eq!(manifest["files"][STATE_DATABASE], "digest");
        let (_, database) = parse_backup_manifest(
            br#"{"schema":1,"files":{"workspace-fixture-write.sqlite3":"digest"}}"#,
        )?;
        assert_eq!(database, WRITABLE_DATABASE);
        Ok(())
    }

    #[test]
    fn backup_quick_check_rejects_multiple_integrity_errors() -> Result<(), Failure> {
        let root = std::env::temp_dir().join(format!("mcp-lab-sqlite-check-{}", Uuid::new_v4()));
        std::fs::create_dir(&root)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&root);
        let path = root.join("state.sqlite3");
        let db = rusqlite::Connection::open(&path)?;
        db.execute_batch(
            "CREATE TABLE sample(value INTEGER); INSERT INTO sample VALUES (NULL), (NULL);",
        )?;
        check_database(&File::open(&path)?)?;
        // Simulate inconsistent on-disk schema without modifying a live database.
        db.execute_batch(
            "PRAGMA writable_schema=ON; UPDATE sqlite_schema SET sql='CREATE TABLE sample(value INTEGER NOT NULL)' WHERE name='sample'; PRAGMA writable_schema=OFF;",
        )?;
        drop(db);
        let db = rusqlite::Connection::open_with_flags(
            &path,
            rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
        )?;
        let mut query = db.prepare("PRAGMA quick_check")?;
        let errors = query
            .query_map([], |row| row.get::<_, String>(0))?
            .collect::<Result<Vec<_>, _>>()?;
        assert!(errors.len() >= 2, "{errors:?}");
        assert_eq!(
            check_database(&File::open(&path)?).unwrap_err().to_string(),
            "backup SQLite integrity check failed"
        );
        Ok(())
    }

    #[test]
    fn backup_manifest_write_enforces_reader_limit_and_no_replace() -> Result<(), Failure> {
        let root = std::env::temp_dir().join(format!("mcp-lab-manifest-{}", Uuid::new_v4()));
        std::fs::create_dir(&root)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&root);
        let fd = rustix::fs::open(&root, OFlags::RDONLY | OFlags::DIRECTORY, Mode::empty())?;
        // Escaping expands each newline to two bytes; the encoded limit matters.
        let oversized = json!({"files": "\n".repeat(MAX_MANIFEST as usize / 2)});
        assert!(write_backup_manifest(&fd, &oversized).is_err());
        assert!(!root.join(MANIFEST).exists());
        let valid = json!("a".repeat(MAX_MANIFEST as usize - 2));
        write_backup_manifest(&fd, &valid)?;
        let bytes = std::fs::read(root.join(MANIFEST))?;
        assert_eq!(bytes.len(), MAX_MANIFEST as usize);
        assert_eq!(serde_json::from_slice::<Value>(&bytes)?, valid);
        assert!(write_backup_manifest(&fd, &json!({})).is_err());
        assert_eq!(std::fs::read(root.join(MANIFEST))?, bytes);
        assert_eq!(std::fs::read_dir(&root)?.count(), 1);
        std::fs::remove_file(root.join(MANIFEST))?;
        let outside = root.join("outside");
        std::fs::write(&outside, b"keep")?;
        std::os::unix::fs::symlink(&outside, root.join(MANIFEST))?;
        assert!(write_backup_manifest(&fd, &json!({})).is_err());
        assert_eq!(std::fs::read(&outside)?, b"keep");
        assert!(std::fs::symlink_metadata(root.join(MANIFEST))?.is_symlink());
        assert_eq!(std::fs::read_dir(&root)?.count(), 2);
        Ok(())
    }

    #[test]
    fn backup_verification_requires_private_manifest_and_bundle() -> Result<(), Failure> {
        use std::os::unix::fs::DirBuilderExt;

        let root = std::env::temp_dir().join(format!("mcp-lab-backup-reader-{}", Uuid::new_v4()));
        std::fs::DirBuilder::new().mode(0o700).create(&root)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&root);
        let db_path = root.join(STATE_DATABASE);
        let db = rusqlite::Connection::open(&db_path)?;
        db.pragma_update(None, "user_version", SCHEMA)?;
        db.execute_batch("CREATE TABLE sample(value INTEGER); INSERT INTO sample VALUES (1);")?;
        drop(db);
        std::fs::set_permissions(&db_path, std::fs::Permissions::from_mode(0o600))?;

        let fixture = Fixture::open(&root, false)?;
        let backup = create_backup(fixture.root())?;
        let bundle = root.join(BACKUP_DIR).join(&backup.id);
        let receipt = bundle.join(MANIFEST);
        verify_backup(fixture.root(), &backup.id)?;
        let db = rusqlite::Connection::open(&db_path)?;
        db.execute_batch("UPDATE sample SET value=2;")?;
        drop(db);
        let live = std::fs::read(&db_path)?;
        for (path, unsafe_mode, private_mode) in [(&receipt, 0o644, 0o600), (&bundle, 0o755, 0o700)]
        {
            std::fs::set_permissions(path, std::fs::Permissions::from_mode(unsafe_mode))?;
            assert!(verify_backup(fixture.root(), &backup.id).is_err());
            assert!(verify_backup(fixture.root(), bundle.to_str().unwrap()).is_err());
            assert!(restore_backup(fixture.root(), &backup.id).is_err());
            assert_eq!(std::fs::read(&db_path)?, live);
            assert_eq!(list_backups(fixture.root())?[0]["id"], backup.id);
            assert_eq!(std::fs::metadata(path)?.mode() & 0o777, unsafe_mode);
            std::fs::set_permissions(path, std::fs::Permissions::from_mode(private_mode))?;
            verify_backup(fixture.root(), &backup.id)?;
        }
        Ok(())
    }

    #[test]
    fn backup_create_requires_private_destination() -> Result<(), Failure> {
        use std::os::unix::fs::DirBuilderExt;

        let root = std::env::temp_dir().join(format!("mcp-lab-backup-private-{}", Uuid::new_v4()));
        std::fs::DirBuilder::new().mode(0o700).create(&root)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&root);
        let db_path = root.join(STATE_DATABASE);
        let db = rusqlite::Connection::open(&db_path)?;
        db.pragma_update(None, "user_version", SCHEMA)?;
        db.execute_batch("CREATE TABLE sample(value INTEGER);")?;
        drop(db);
        std::fs::set_permissions(&db_path, std::fs::Permissions::from_mode(0o600))?;

        let backup_root = root.join(BACKUP_DIR);
        std::fs::create_dir(&backup_root)?;
        std::fs::set_permissions(&backup_root, std::fs::Permissions::from_mode(0o755))?;
        let fixture = Fixture::open(&root, false)?;
        assert!(create_backup(fixture.root()).is_err());
        assert_eq!(std::fs::read_dir(&backup_root)?.count(), 0);
        assert_eq!(std::fs::metadata(&backup_root)?.mode() & 0o777, 0o755);
        std::fs::set_permissions(&backup_root, std::fs::Permissions::from_mode(0o700))?;
        let backup = create_backup(fixture.root())?;
        verify_backup(fixture.root(), &backup.id)?;
        Ok(())
    }

    #[test]
    fn backup_create_refuses_invalid_registry_before_manifest() -> Result<(), Failure> {
        use std::os::unix::fs::DirBuilderExt;

        for scenario in ["missing", "ambiguous", "corrupt"] {
            let root = std::env::temp_dir().join(format!("mcp-lab-backup-test-{}", Uuid::new_v4()));
            std::fs::DirBuilder::new().mode(0o700).create(&root)?;
            struct Cleanup<'a>(&'a std::path::Path);
            impl Drop for Cleanup<'_> {
                fn drop(&mut self) {
                    let _ = std::fs::remove_dir_all(self.0);
                }
            }
            let _cleanup = Cleanup(&root);
            if scenario == "ambiguous" {
                for name in [STATE_DATABASE, WRITABLE_DATABASE] {
                    let db = rusqlite::Connection::open(root.join(name))?;
                    db.execute_batch("CREATE TABLE sample(value INTEGER);")?;
                }
            } else if scenario == "corrupt" {
                std::fs::write(root.join(STATE_DATABASE), vec![0x42; 4096])?;
            }
            let fixture = Fixture::open(&root, false)?;
            let previous = root.join(BACKUP_DIR).join("previous");
            std::fs::DirBuilder::new()
                .recursive(true)
                .mode(0o700)
                .create(&previous)?;
            std::fs::write(previous.join("sentinel"), b"keep")?;
            assert!(create_backup(fixture.root()).is_err(), "{scenario}");
            assert!(list_backups(fixture.root())?.is_empty(), "{scenario}");
            assert_eq!(std::fs::read(previous.join("sentinel"))?, b"keep");
            assert_eq!(std::fs::read_dir(root.join(BACKUP_DIR))?.count(), 1);
            assert_eq!(std::fs::read_dir(&previous)?.count(), 1);
        }
        Ok(())
    }

    fn backup_can_be_verified(writable: bool, database_name: &str) {
        let root = std::env::temp_dir().join(format!("mcp-lab-backup-test-{}", Uuid::new_v4()));
        std::fs::create_dir(&root).unwrap();
        std::fs::set_permissions(&root, std::fs::Permissions::from_mode(0o700)).unwrap();
        let db_path = root.join(database_name);
        let db = rusqlite::Connection::open(&db_path).unwrap();
        db.pragma_update(None, "user_version", SCHEMA).unwrap();
        db.execute_batch("CREATE TABLE sample(value INTEGER); INSERT INTO sample VALUES (1);")
            .unwrap();
        drop(db);
        std::fs::set_permissions(&db_path, std::fs::Permissions::from_mode(0o600)).unwrap();
        let fixture = Fixture::open(&root, writable).unwrap();
        let result = create_backup(fixture.root())
            .and_then(|backup| verify_backup(fixture.root(), &backup.id));
        drop(fixture);
        std::fs::remove_dir_all(&root).unwrap();
        assert!(result.is_ok(), "{result:?}");
    }

    #[test]
    fn implicit_backup_verify_uses_latest_listable_bundle() -> Result<(), Failure> {
        let root = std::env::temp_dir().join(format!("mcp-lab-backup-test-{}", Uuid::new_v4()));
        std::fs::create_dir(&root)?;
        struct Cleanup(std::path::PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(root.clone());
        std::fs::set_permissions(&root, std::fs::Permissions::from_mode(0o700))?;
        let db_path = root.join(STATE_DATABASE);
        let db = rusqlite::Connection::open(&db_path)?;
        db.pragma_update(None, "user_version", SCHEMA)?;
        db.execute_batch("CREATE TABLE sample(value INTEGER);")?;
        drop(db);
        std::fs::set_permissions(&db_path, std::fs::Permissions::from_mode(0o600))?;

        let fixture = Fixture::open(&root, false)?;
        assert_eq!(latest_backup_id(fixture.root())?, None);
        let created = create_backup(fixture.root())?;
        let backup_root = root.join(BACKUP_DIR);
        std::fs::create_dir(backup_root.join("zzz-malformed"))?;
        std::fs::write(backup_root.join("zzz-malformed").join(MANIFEST), b"{")?;
        std::fs::write(backup_root.join("zzz-not-directory"), b"")?;
        assert_eq!(
            latest_backup_id(fixture.root())?.as_deref(),
            Some(created.id.as_str())
        );
        assert!(lab_backup(fixture.root(), false, "verify", None, false).is_ok());

        // A structurally valid newer manifest with bad checksums is selected
        // and fails verification; do not silently fall back to an older backup.
        let bad = backup_root.join("zzz-corrupt");
        std::fs::create_dir(&bad)?;
        std::fs::copy(
            backup_root.join(&created.id).join(MANIFEST),
            bad.join(MANIFEST),
        )?;
        assert_eq!(list_backups(fixture.root())?[0]["id"], "zzz-corrupt");
        assert_eq!(
            latest_backup_id(fixture.root())?.as_deref(),
            Some("zzz-corrupt")
        );
        assert!(lab_backup(fixture.root(), false, "verify", None, false).is_err());
        Ok(())
    }

    #[test]
    fn writable_backup_can_be_verified() {
        backup_can_be_verified(true, "workspace-fixture-write.sqlite3");
    }

    #[test]
    fn canonical_backup_can_be_verified() {
        backup_can_be_verified(false, "state.sqlite3");
    }
}
/// Restore one workspace's Beads store from a backup bundle.
///
/// Mirrors `src/mcp_lab/backup.py` restore_beads: verify the bundle manifest,
/// select the workspace's export (or the legacy managed backup), stage it and
/// run the pinned Beads restore.
pub(super) fn lab_restore_beads(
    fixture: &Fixture<'_>,
    workspace_id: &str,
    bundle: &str,
    quiesced: bool,
) -> Result<Payload, Failure> {
    if !quiesced {
        return Err(
            "stop independent Beads writers and pass --beads-quiesced to confirm replacement"
                .into(),
        );
    }
    let manifest = verify_backup(fixture.root(), bundle)?;
    let workspace_root: String = {
        let db = fixture.database()?;
        db.query_row(
            "SELECT root_path FROM workspaces WHERE id = ?1",
            [workspace_id],
            |row| row.get::<_, String>(0),
        )
        .map_err(|_| "unknown workspace ID".to_string())?
    };
    let (source, _records): (std::path::PathBuf, Map<String, Value>) =
        if let Some(stores) = manifest.get("beads_stores").and_then(Value::as_object) {
            let entry = stores.get(workspace_id).and_then(Value::as_object).ok_or(
                "Beads restore requires an export captured for the original registered workspace",
            )?;
            if entry.get("path").and_then(Value::as_str) != Some(workspace_root.as_str()) {
                return Err(
                "Beads restore requires an export captured for the original registered workspace"
                    .into(),
            );
            }
            let prefix = format!("{workspace_id}/");
            let records: Map<String, Value> = manifest
                .get("beads_files")
                .and_then(Value::as_object)
                .map(|files| {
                    files
                        .iter()
                        .filter(|(key, _)| key.starts_with(&prefix))
                        .map(|(key, value)| (key[prefix.len()..].to_string(), value.clone()))
                        .collect()
                })
                .unwrap_or_default();
            if records.is_empty() {
                return Err("the bundle does not contain this workspace's Beads backup".into());
            }
            (
                std::path::Path::new(bundle)
                    .join("beads")
                    .join(workspace_id),
                records,
            )
        } else {
            let managed = manifest.get("beads_workspace");
            let expected = json!({ "id": workspace_id, "path": workspace_root });
            if managed != Some(&expected) {
                return Err(
                    "Beads restore requires a managed backup for the original registered workspace"
                        .into(),
                );
            }
            let records = manifest
                .get("beads_files")
                .and_then(Value::as_object)
                .ok_or("the bundle does not contain a Beads backup")?
                .clone();
            if records.is_empty() {
                return Err("the bundle does not contain a Beads backup".into());
            }
            (std::path::Path::new(bundle).join("beads"), records)
        };
    if !source.is_dir() {
        return Err("the bundle does not contain this workspace's Beads backup".into());
    }
    let staged = fixture.path().join("restore-beads-tmp").join("beads");
    copy_beads_tree(&source, &staged)?;
    let binary = crate::artifacts::component_binary(fixture.path(), "beads")?;
    let mut command = std::process::Command::new(binary);
    command.arg("restore").arg(&staged).arg("--force");
    command.current_dir(fixture.path());
    let output = crate::native_process::bounded(&mut command, &[], Duration::from_secs(120), 8192)
        .map_err(|error| format!("Beads restore failed: {error:?}"))?;
    if output.returncode != 0 {
        return Err(format!("Beads restore failed: {}", output.stderr.trim()).into());
    }
    let _ = std::fs::remove_dir_all(&staged);
    Payload::object(json!({ "workspace_id": workspace_id, "restored": true }))
}

fn copy_beads_tree(source: &std::path::Path, destination: &std::path::Path) -> Result<(), Failure> {
    std::fs::create_dir_all(destination)?;
    for entry in std::fs::read_dir(source)? {
        let entry = entry?;
        let path = entry.path();
        let target = destination.join(entry.file_name());
        if path.is_dir() {
            copy_beads_tree(&path, &target)?;
        } else {
            std::fs::copy(&path, &target)?;
        }
    }
    Ok(())
}
