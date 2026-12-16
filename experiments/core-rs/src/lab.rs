#![allow(unused_imports, clippy::unreachable)]
//! Port of the lab and owner-update tools from src/mcp_lab/server.py.
//!
//! `lab_status` and `lab_backup` operate on the disposable fixture root
//! (the spike never consults MCP_LAB_STATE_DIR); the update tools mirror
//! `update_call` over the MCP_LAB_UPDATE_SOCKET Unix socket. Error messages
use std::fs::File;
use std::{
    io::{Read, Write},
    os::fd::{AsRawFd, OwnedFd},
    os::unix::fs::MetadataExt,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

use regex_lite::Regex;
use rustix::fs::{FileType, Mode, OFlags, mkdirat, statat, unlinkat};
use serde::Serialize;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt},
    net::UnixStream,
    time::timeout,
};
use uuid::Uuid;

use crate::{
    Failure, Payload, capacity::global_slots, fixture::Fixture,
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
// The spike has no absolute state path; restore compares against this stamp.
const STATE_DIR_STAMP: &str = "/fixture-state";
const SCHEMA_VERSION: i32 = 10;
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
    let (state_status, workspace_count, queued, running) = match fixture.database() {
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
            (String::from("ready"), count as usize, queued, running)
        }
        Err(_) => (String::from("unavailable"), 0, None, None),
    };
    // Broker capacity is advisory and lazy: the spike has no broker, so it
    // stays None and worker capacity equals the host slots.
    let host = observe_validated_snapshot(fixture);
    let slots = global_slots(Some(&host), None);
    Payload::object(LabStatus {
        access_profile: access_profile.to_string(),
        product: "MCP Lab",
        version: env!("CARGO_PKG_VERSION"),
        core_status: "ready",
        state_status,
        product_stage: "foundation",
        developer_profile_status: "pending",
        developer_component_count: 0,
        installed_developer_component_count: 0,
        component_integrity_status: "not_checked",
        agent_side_developer_component_count: 0,
        qualified_developer_component_count: 0,
        registered_workspace_count: workspace_count,
        schema_version: SCHEMA_VERSION,
        mcp_interface_version: MCP_INTERFACE_VERSION,
        build_git_sha: "unknown",
        workflow_queued_runs: queued,
        workflow_running_runs: running,
        worker_capacity: slots.worker_capacity,
        host_resource_slots: slots.host_resource_slots,
        broker_capacity: None,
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
    fixture: &Fixture<'_>,
    writable: bool,
    action: &str,
    reference: Option<&str>,
    confirmed: bool,
) -> Result<Payload, Failure> {
    match action {
        "list" => Payload::object(json!({ "backups": list_backups(fixture)? })),
        "verify" => {
            let manifest = match reference {
                Some(reference) => verify_backup(fixture, reference)?,
                None => {
                    let items = list_backups(fixture)?;
                    let first = items
                        .first()
                        .ok_or(LabError("no backups found to verify"))?;
                    verify_backup(fixture, first["id"].as_str().unwrap_or_default())?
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
                    let backup = create_backup(fixture)?;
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
                    let backup = restore_backup(fixture, reference)?;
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

fn backups_dir(fixture: &Fixture<'_>) -> Result<OwnedFd, Failure> {
    let root = fixture.root().fd();
    match mkdirat(root, BACKUP_DIR, Mode::from_raw_mode(0o700)) {
        Ok(()) | Err(rustix::io::Errno::EXIST) => {}
        Err(error) => return Err(error.into()),
    }
    rustix::fs::openat(
        root,
        BACKUP_DIR,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(Into::into)
}

fn resolve_backup(fixture: &Fixture<'_>, reference: &str) -> Result<OwnedFd, Failure> {
    let dir = backups_dir(fixture)?;
    match rustix::fs::openat(
        &dir,
        reference,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
    ) {
        Ok(fd) => Ok(fd),
        Err(_) => Err(format!("backup not found: {reference}").into()),
    }
}

fn read_manifest(bundle: &OwnedFd) -> Result<Map<String, Value>, Failure> {
    let file = open_regular(bundle, MANIFEST)?;
    let mut raw = Vec::new();
    file.take(MAX_MANIFEST + 1).read_to_end(&mut raw)?;
    if raw.len() as u64 > MAX_MANIFEST {
        return Err(LabError("backup manifest is oversized").into());
    }
    let manifest: Value = serde_json::from_slice(&raw)?;
    let manifest = manifest
        .as_object()
        .ok_or(LabError("unsupported backup manifest schema version"))?
        .clone();
    if manifest.get("schema") != Some(&json!(1)) {
        return Err(LabError("unsupported backup manifest schema version").into());
    }
    let files = manifest
        .get("files")
        .and_then(Value::as_object)
        .ok_or(LabError("backup manifest or file checksums do not match"))?;
    if !files.keys().any(|key| key.ends_with(".sqlite3")) {
        return Err(LabError("backup manifest or file checksums do not match").into());
    }
    Ok(manifest)
}

fn open_regular(dir: &impl rustix::fd::AsFd, name: &str) -> Result<File, Failure> {
    let file = File::from(rustix::fs::openat(
        dir,
        name,
        OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::empty(),
    )?);
    if !file.metadata()?.is_file() {
        return Err(LabError("backup entry is not a regular file").into());
    }
    Ok(file)
}

fn hash_reader(mut reader: impl Read) -> Result<String, Failure> {
    let mut digest = Sha256::new();
    let mut buffer = [0_u8; 64 * 1024];
    loop {
        let count = reader.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        digest.update(&buffer[..count]);
    }
    Ok(digest
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect())
}

fn inventory(fd: &OwnedFd) -> Result<Map<String, Value>, Failure> {
    let mut records = Map::new();
    for entry in rustix::fs::Dir::read_from(fd)? {
        let entry = entry?;
        let name = entry.file_name().to_string_lossy().into_owned();
        if name == "." || name == ".." {
            continue;
        }
        if entry.file_type() == FileType::Directory {
            let child = rustix::fs::openat(
                fd,
                &name,
                OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                Mode::empty(),
            )?;
            for (key, value) in inventory(&child)? {
                records.insert(format!("{name}/{key}"), value);
            }
        } else {
            let hex = hash_reader(open_regular(fd, &name)?)?;
            records.insert(name, json!(hex));
        }
    }
    Ok(records)
}
fn check_database(fd: &OwnedFd) -> Result<(), Failure> {
    let path = format!("/proc/self/fd/{}", fd.as_raw_fd());
    let db =
        rusqlite::Connection::open_with_flags(path, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    let mut query = db.prepare("PRAGMA quick_check")?;
    let rows = query.query([])?;
    let ok = rows
        .mapped(|row| row.get::<_, String>(0))
        .collect::<Result<Vec<_>, _>>()?;
    if ok != vec!["ok".to_string()] {
        return Err(LabError("backup SQLite integrity check failed").into());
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
        let name = entry.file_name().to_string_lossy().into_owned();
        if name == "." || name == ".." {
            continue;
        }
        if name == skip {
            continue;
        }
        if entry.file_type() == FileType::Directory {
            let child = rustix::fs::openat(
                source,
                &name,
                OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                Mode::empty(),
            )?;
            // A restore merges into a live fixture that already holds these dirs.
            let _ = mkdirat(dest, &name, Mode::from_raw_mode(0o700));
            let created = rustix::fs::openat(
                dest,
                &name,
                OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                Mode::empty(),
            )?;
            copy_tree(&child, &created, skip)?;
        } else {
            let mut input = open_regular(source, &name)?;
            let mut output = File::from(rustix::fs::openat(
                dest,
                &name,
                OFlags::WRONLY
                    | OFlags::CREATE
                    | OFlags::NOFOLLOW
                    | OFlags::NONBLOCK
                    | OFlags::CLOEXEC,
                Mode::from_raw_mode(0o600),
            )?);
            let src = input.metadata()?;
            let dst = output.metadata()?;
            if !dst.is_file()
                || dst.nlink() != 1
                || (src.dev(), src.ino()) == (dst.dev(), dst.ino())
            {
                return Err(
                    LabError("backup destination is not an independent regular file").into(),
                );
            }
            output.set_len(0)?;
            std::io::copy(&mut input, &mut output)?;
        }
    }
    Ok(())
}
fn list_backups(fixture: &Fixture<'_>) -> Result<Vec<Value>, Failure> {
    let root = fixture.root().fd();
    let dir = match rustix::fs::openat(
        root,
        BACKUP_DIR,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
    ) {
        Ok(dir) => dir,
        Err(_) => return Ok(Vec::new()),
    };
    let mut items = Vec::new();
    for entry in rustix::fs::Dir::read_from(&dir)? {
        let entry = entry?;
        if entry.file_type() == FileType::Directory {
            continue;
        }
        let id = entry.file_name().to_string_lossy().into_owned();
        let bundle = match rustix::fs::openat(
            &dir,
            &id,
            OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
            Mode::empty(),
        ) {
            Ok(bundle) => bundle,
            Err(_) => continue,
        };
        let manifest = match read_manifest(&bundle) {
            Ok(manifest) => manifest,
            Err(_) => continue,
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

fn backup_database(content: &OwnedFd) -> Result<OwnedFd, Failure> {
    let database_name = ["workspace-fixture-write.sqlite3", "state.sqlite3"]
        .into_iter()
        .find(|name| {
            rustix::fs::statat(content, *name, rustix::fs::AtFlags::SYMLINK_NOFOLLOW).is_ok()
        })
        .ok_or(LabError("backup manifest or file checksums do not match"))?;
    Ok(open_regular(content, database_name)?.into())
}

fn verify_backup(fixture: &Fixture<'_>, reference: &str) -> Result<Map<String, Value>, Failure> {
    let bundle = resolve_backup(fixture, reference)?;
    let manifest = read_manifest(&bundle)?;
    let content = rustix::fs::openat(
        &bundle,
        "state",
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    if inventory(&content)? != *manifest.get("files").and_then(Value::as_object).unwrap() {
        return Err(LabError("backup manifest or file checksums do not match").into());
    }
    let database = backup_database(&content)?;
    check_database(&database)?;
    Ok(manifest)
}

fn create_backup(fixture: &Fixture<'_>) -> Result<BackupRef, Failure> {
    let root = fixture.root().fd();
    let dir = backups_dir(fixture)?;
    let id = new_backup_id()?;
    if rustix::fs::statat(&dir, &id, rustix::fs::AtFlags::SYMLINK_NOFOLLOW).is_ok() {
        return Err(
            LabError("choose a new backup destination outside the active state directory").into(),
        );
    }
    mkdirat(&dir, &id, Mode::from_raw_mode(0o700))?;
    let dest = rustix::fs::openat(
        &dir,
        &id,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    mkdirat(&dest, "state", Mode::from_raw_mode(0o700))?;
    let content = rustix::fs::openat(
        &dest,
        "state",
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    copy_tree(&root, &content, BACKUP_DIR)?;
    let files = inventory(&content)?;
    let manifest = json!({
        "schema": 1,
        "state_dir": STATE_DIR_STAMP,
        "created_at": SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|since| since.as_secs())
            .unwrap_or_default(),
        "files": files,
    });
    let receipt = rustix::fs::openat(
        &dest,
        MANIFEST,
        OFlags::WRONLY | OFlags::CREATE | OFlags::TRUNC | OFlags::CLOEXEC,
        Mode::from_raw_mode(0o600),
    )?;
    File::from(receipt).write_all(&serde_json::to_vec(&manifest)?)?;
    Ok(BackupRef {
        id: id.clone(),
        path: format!("{BACKUP_DIR}/{id}"),
    })
}

fn restore_backup(fixture: &Fixture<'_>, reference: &str) -> Result<BackupRef, Failure> {
    let bundle = resolve_backup(fixture, reference)?;
    let manifest = read_manifest(&bundle)?;
    if manifest.get("state_dir") != Some(&json!(STATE_DIR_STAMP)) {
        return Err(LabError("restore requires the original absolute MCP Lab state path").into());
    }
    let content = rustix::fs::openat(
        &bundle,
        "state",
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    if inventory(&content)? != *manifest.get("files").and_then(Value::as_object).unwrap() {
        return Err(LabError("backup manifest or file checksums do not match").into());
    }
    // The bundled registry database carries the fixture's write name; fall back
    // to the canonical snapshot name for read-only fixtures.
    let database = backup_database(&content)?;
    check_database(&database)?;
    // Replace the live registry database and runs from the bundle; live
    // migration receipts and Beads stores stay put, matching backup.py.
    let root = fixture.root().fd();
    for name in ["state.sqlite3", "runs"] {
        let _ = unlinkat(root, name, rustix::fs::AtFlags::empty());
    }
    copy_tree(&content, &root, "")?;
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
    let mut raw = serde_json::to_vec(&payload)?;
    if raw.len() + 1 > REQUEST_LIMIT {
        return Err(LabError("host message too large").into());
    }
    raw.push(b'\n');
    let stream = UnixStream::connect(&socket)
        .await
        .map_err(|_| LabError(CHANNEL_UNAVAILABLE))?;
    let (mut reader, mut writer) = stream.into_split();
    let exchange = async {
        writer.write_all(&raw).await?;
        let mut line = Vec::new();
        tokio::io::BufReader::new((&mut reader).take((REPLY_LIMIT + 1) as u64))
            .read_until(b'\n', &mut line)
            .await?;
        Ok::<_, Failure>(line)
    };
    let line = match timeout(UPDATE_TIMEOUT, exchange).await {
        Ok(Ok(line)) => line,
        Ok(Err(_)) | Err(_) => return Err(LabError(CHANNEL_UNAVAILABLE).into()),
    };
    if !line.ends_with(b"\n") || line.len() > REPLY_LIMIT {
        return Err(LabError(CHANNEL_UNAVAILABLE).into());
    }
    let result: Value = serde_json::from_slice(&line).map_err(|_| LabError(CHANNEL_UNAVAILABLE))?;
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
    Regex::new(r"^[a-f0-9]{64}$").is_ok_and(|regex| regex.is_match(value))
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

#[cfg(test)]
mod bounded_io_tests {
    use super::*;

    #[test]
    fn streaming_hash_matches_reference_across_chunks() {
        for size in [0, 1, 65535, 65536, 65537, 200000] {
            let bytes: Vec<u8> = (0..size).map(|i| (i % 251) as u8).collect();
            let expected: String = Sha256::digest(&bytes)
                .iter()
                .map(|b| format!("{b:02x}"))
                .collect();
            assert_eq!(hash_reader(bytes.as_slice()).unwrap(), expected);
        }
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
            copy_tree(&src_fd, &dst_fd, "").unwrap();
            assert_eq!(inventory(&src_fd).unwrap(), inventory(&dst_fd).unwrap());
            std::os::unix::fs::symlink(src.join("payload"), src.join("link")).unwrap();
            assert!(inventory(&src_fd).is_err());
            assert!(copy_tree(&src_fd, &dst_fd, "").is_err());
        }
        std::fs::remove_dir_all(&path).unwrap();
    }
}

#[cfg(test)]
mod backup_tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    fn backup_can_be_verified(writable: bool, database_name: &str) {
        let root = std::env::temp_dir().join(format!("mcp-lab-backup-test-{}", Uuid::new_v4()));
        std::fs::create_dir(&root).unwrap();
        std::fs::set_permissions(&root, std::fs::Permissions::from_mode(0o700)).unwrap();
        let db_path = root.join(database_name);
        let db = rusqlite::Connection::open(&db_path).unwrap();
        db.pragma_update(None, "user_version", SCHEMA_VERSION)
            .unwrap();
        db.execute_batch("CREATE TABLE sample(value INTEGER); INSERT INTO sample VALUES (1);")
            .unwrap();
        drop(db);
        std::fs::set_permissions(&db_path, std::fs::Permissions::from_mode(0o600)).unwrap();
        let fixture = Fixture::open(&root, writable).unwrap();
        let result = create_backup(&fixture).and_then(|backup| verify_backup(&fixture, &backup.id));
        drop(fixture);
        std::fs::remove_dir_all(&root).unwrap();
        assert!(result.is_ok(), "{result:?}");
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
