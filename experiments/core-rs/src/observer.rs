//! Operator-selected registry access. Never open live state as a Fixture.
use crate::{
    Failure, Payload, broker_health,
    fixture::{Directory, checked_path},
    inventory, lab,
    resource_report::observe_registry,
};
use rusqlite::{Connection, OpenFlags};
use rustix::{
    fs::{CWD, Mode, OFlags, ResolveFlags, fstat, openat2},
    process::getuid,
};
use std::{
    env,
    fs::{self, File},
    io::Read,
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

// Live-state compatibility is independent from the disposable fixture schema.
const LIVE_SCHEMA: i32 = 12;

pub(super) struct Observer {
    pub(super) registry: Registry,
    pub(super) socket_dir: PathBuf,
    sources: Option<(PathBuf, Directory)>,
}

pub(super) struct Registry {
    pub(super) path: PathBuf,
    // Closing a separate database fd can release POSIX locks held by SQLite in this process.
    reader: std::sync::Mutex<()>,
}

// Accept the deployed owner/group-traversable state parent (2710) but
// never a shared writer. The registry and Broker directories are private.
// NO_SYMLINKS applies to the whole walk, not just the final component.
pub(super) fn operator_directory(path: &Path, private: bool) -> Result<Directory, Failure> {
    let fd = openat2(
        CWD,
        path,
        OFlags::PATH | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
        ResolveFlags::NO_SYMLINKS,
    )?;
    let stat = fstat(&fd)?;
    let forbidden = if private { 0o077 } else { 0o022 };
    if stat.st_uid != getuid().as_raw() || stat.st_mode & forbidden != 0 {
        return Err("untrusted operator directory".into());
    }
    Ok(Directory::from_fd(fd))
}

fn is_private_file(m: &fs::Metadata) -> bool {
    m.uid() == getuid().as_raw() && m.mode() & 0o7777 == 0o600
}

fn private_file(dir: &Directory, name: &str) -> Result<File, Failure> {
    let file = dir.open_file(name, u64::MAX)?;
    let m = file.metadata()?;
    if !is_private_file(&m) {
        return Err("expected private registry file".into());
    }
    Ok(file)
}

impl Registry {
    pub(super) fn configured() -> Result<Self, Failure> {
        if env::vars_os().any(|(key, _)| key.as_encoded_bytes().starts_with(b"MCP_LAB_SPIKE_")) {
            return Err("live and fixture settings are mutually exclusive".into());
        }
        let path = checked_path(
            env::var("MCP_LAB_STATE_DIR").map_err(|_| "missing or invalid registry setting")?,
        )?;
        Ok(Self {
            reader: std::sync::Mutex::new(()),
            path: path.into(),
        })
    }

    pub(super) fn read<T>(
        &self,
        f: impl FnOnce(&Connection, &Directory) -> Result<T, Failure>,
    ) -> Result<T, Failure> {
        self.transaction(false, f)
    }

    fn write<T>(
        &self,
        f: impl FnOnce(&Connection, &Directory) -> Result<T, Failure>,
    ) -> Result<T, Failure> {
        self.transaction(true, f)
    }

    fn transaction<T>(
        &self,
        write: bool,
        f: impl FnOnce(&Connection, &Directory) -> Result<T, Failure>,
    ) -> Result<T, Failure> {
        let _reader = self
            .reader
            .lock()
            .map_err(|_| "registry reader unavailable")?;
        let parent_path = self.path.parent().ok_or("missing registry parent")?;
        let parent = operator_directory(parent_path, false)?;
        let name = self
            .path
            .file_name()
            .and_then(|n| n.to_str())
            .ok_or("invalid registry name")?;
        let lock_name = format!("{name}.maintenance.lock");
        let lock = private_file(&parent, &lock_name)?;
        if write {
            lock.try_lock()?;
        } else {
            lock.try_lock_shared()?;
        }
        if parent.lexists(&format!("{name}.restore-pending"))? {
            return Err("restore pending".into());
        }
        let root = parent
            .optional_private_subdir(name)?
            .ok_or("missing registry")?;
        if root.lexists("state.sqlite3-wal")? || root.lexists("state.sqlite3-shm")? {
            return Err("unexpected registry sidecar".into());
        }
        if root.lexists("state.sqlite3-journal")? {
            if write {
                return Err("registry journal requires separate recovery".into());
            }
            // A concurrent writer may have a normal rollback journal. SQLite
            // itself must refuse any hot journal requiring write recovery.
            private_file(&root, "state.sqlite3-journal")?;
        }
        let mut file = private_file(&root, "state.sqlite3")?;
        let mut header = [0u8; 20];
        file.read_exact(&mut header)?;
        if &header[..16] != b"SQLite format 3\0" || header[18..] != [1, 1] {
            return Err("expected rollback journal registry".into());
        }
        // Keep SQLite's own NOFOLLOW protection on the canonical path. Compare
        // both names against the pre-opened descriptors before returning data.
        let path = self.path.join("state.sqlite3");
        let check_identity = || -> Result<(), Failure> {
            if !parent.same_directory(&operator_directory(parent_path, false)?)?
                || !root.same_directory(&operator_directory(&self.path, true)?)?
                || parent.lexists(&format!("{name}.restore-pending"))?
            {
                return Err("registry directory changed during transaction".into());
            }
            for (opened, current) in [(&lock, parent_path.join(&lock_name)), (&file, path.clone())]
            {
                let m = opened.metadata()?;
                let now = fs::symlink_metadata(current)?;
                if (m.dev(), m.ino()) != (now.dev(), now.ino())
                    || now.nlink() != 1
                    || !is_private_file(&now)
                {
                    return Err("registry changed during transaction".into());
                }
            }
            Ok(())
        };
        if write {
            check_identity()?;
        }
        let mode = if write {
            OpenFlags::SQLITE_OPEN_READ_WRITE
        } else {
            OpenFlags::SQLITE_OPEN_READ_ONLY
        };
        let mut db = Connection::open_with_flags(&path, mode | OpenFlags::SQLITE_OPEN_NOFOLLOW)?;
        let deadline = Instant::now() + Duration::from_secs(2);
        db.progress_handler(512, Some(move || Instant::now() >= deadline))?;
        db.busy_timeout(Duration::from_millis(500))?;
        db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY;")?;
        if write {
            db.execute_batch("PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL;")?;
            if db.pragma_query_value(None, "journal_mode", |row| row.get::<_, String>(0))?
                != "delete"
            {
                return Err("expected DELETE journal mode".into());
            }
            db.execute_batch("BEGIN IMMEDIATE;")?;
        } else {
            db.execute_batch("PRAGMA query_only=ON; BEGIN DEFERRED;")?;
        }
        if db.pragma_query_value(None, "user_version", |row| row.get::<_, i32>(0))? != LIVE_SCHEMA {
            return Err("invalid live registry".into());
        }
        if write {
            check_identity()?;
        }
        let result = f(&db, &root)?;
        check_identity()?;
        if write {
            db.execute_batch("COMMIT;")?;
        }
        Ok(result)
    }
}

impl Observer {
    pub(super) fn rename_workspace(&self, request: &inventory::Rename) -> Result<Payload, Failure> {
        if !crate::fixture::is_lowercase_canonical_uuid(&request.workspace_id) {
            return Err("invalid workspace".into());
        }
        self.registry
            .write(|db, _| inventory::workspace_rename_in(db, request))
    }
    pub(super) fn configured(workspace_reads: bool) -> Result<Self, Failure> {
        let registry = Registry::configured()?;
        let socket = PathBuf::from(checked_path(
            env::var("MCP_LAB_BROKER_SOCKET").map_err(|_| "missing or invalid Broker setting")?,
        )?);
        if !socket.ends_with("broker.sock") {
            return Err("invalid live observation settings".into());
        }
        let sources = if workspace_reads {
            let path = PathBuf::from(checked_path(env::var("MCP_LAB_PROJECTS_ROOT")?)?);
            if path.starts_with(&registry.path) || registry.path.starts_with(&path) {
                return Err("workspace root and registry must be separate".into());
            }
            let dir = operator_directory(&path, false)?;
            Some((path, dir))
        } else {
            None
        };
        Ok(Self {
            sources,
            registry,
            socket_dir: socket.parent().ok_or("missing socket directory")?.into(),
        })
    }

    pub(super) fn supports(name: &str) -> bool {
        matches!(
            name,
            "lab_status"
                | "workspace_list"
                | "project_list"
                | "dev_test_profiles"
                | "developer_skill_read"
                | "developer_skills_list"
                | "host_targets"
                | "infrastructure_targets"
                | "infrastructure_policy"
                | "documents_collections"
                | "documents_list"
                | "documents_read"
                | "host_diagnostics"
        )
    }

    pub(super) fn workspace_tool(name: &str) -> bool {
        matches!(
            name,
            "workspace_metadata_status"
                | "workspace_migration_status"
                | "workspace_unregister_preview"
                | "openspec_read_artifact"
        )
    }

    pub(super) fn read_artifact(
        &self,
        request: &crate::openspec::ArtifactRequest,
    ) -> Result<Payload, Failure> {
        self.workspace(
            "openspec_read_artifact",
            &request.workspace_id,
            Some(request),
        )
    }

    /// Live-writable subset: advertised only under --live-writable.
    pub(super) fn live_writable(name: &str) -> bool {
        matches!(
            name,
            "dev_task_create"
                | "dev_task_update"
                | "dev_task_complete"
                | "dev_task_dependency"
                | "dev_session_open"
                | "workspace_rename"
                | "workspace_unregister"
                | "project_import"
                | "project_move"
                | "lab_backup"
        )
    }
    // The 10 dev-workflow tools the LIVE Core serves directly from the registry
    // (workflow_runs / workflow_events) plus the Broker socket for dev_queue.
    pub(super) fn live_dev_tool(name: &str) -> bool {
        matches!(
            name,
            "dev_context"
                | "dev_queue"
                | "dev_workspace_context"
                | "dev_results"
                | "dev_handoff"
                | "dev_heartbeat"
                | "dev_review"
                | "dev_publish_preview"
                | "dev_publish_local"
                | "dev_publish_export"
        )
    }
    // Read-only subset: advertised in every LIVE mode. The mutation subset is
    // advertised only under --live-writable, mirroring the access matrix.
    pub(super) fn live_dev_read_only(name: &str) -> bool {
        matches!(
            name,
            "dev_context" | "dev_queue" | "dev_workspace_context" | "dev_results"
        )
    }
    fn workspace(
        &self,
        name: &str,
        id: &str,
        artifact: Option<&crate::openspec::ArtifactRequest>,
    ) -> Result<Payload, Failure> {
        let (base, sources) = self.sources.as_ref().ok_or("missing source scope")?;
        if !crate::fixture::is_lowercase_canonical_uuid(id) {
            return Err("invalid workspace".into());
        }
        self.registry.read(|db, root| {
            let resolve = |path: &Path| -> Result<Option<Directory>, Failure> {
                let current = operator_directory(base, false)?;
                if !sources.same_directory(&current)? {
                    return Err("workspace root changed".into());
                }
                let relative = path.strip_prefix(base)?;
                let fd = openat2(
                    current.fd(),
                    relative,
                    OFlags::PATH | OFlags::DIRECTORY | OFlags::CLOEXEC,
                    Mode::empty(),
                    ResolveFlags::BENEATH | ResolveFlags::NO_SYMLINKS,
                )?;
                Ok(Some(Directory::from_fd(fd)))
            };
            let known = crate::openspec::registered_in(db, id, resolve)
                .map_err(|_| "unavailable registered workspace")?;
            let result = match name {
                "workspace_metadata_status" => {
                    crate::workspace_metadata::status_for(root, &self.registry.path, id, &known)
                }
                "workspace_migration_status" => {
                    Payload::object(crate::migration_receipt::status_value(root, id)?)
                }
                "workspace_unregister_preview" => {
                    inventory::unregister_preview_in(db, id, |p| Ok(p == known.workspace))
                }
                "openspec_read_artifact" => crate::openspec::read_artifact_in(
                    root,
                    &self.registry.path,
                    &known,
                    artifact.ok_or("missing artifact request")?,
                ),
                _ => Err("unsupported observation".into()),
            }?;
            let current = resolve(&known.workspace)?.ok_or("unavailable registered workspace")?;
            if !known.source.same_directory(&current)? {
                return Err("registered workspace changed during read".into());
            }
            Ok(result)
        })
    }

    /// Live read-only dispatch. `id` is the workspace scope for workspace
    /// tools; `args` holds the already-validated declared arguments that
    /// main.rs extracted for each tool (empty for no-argument tools).
    pub(super) fn call(
        &self,
        name: &str,
        id: Option<&str>,
        access_profile: &str,
        args: &serde_json::Map<String, serde_json::Value>,
    ) -> Result<Payload, Failure> {
        if name == "developer_skill_read" {
            return crate::skills::live_read(id.ok_or("missing skill ID")?);
        }
        if name == "developer_skills_list" {
            return crate::skills::live_list();
        }
        if name == "dev_test_profiles" {
            return crate::test_profiles::discover_live(id);
        }
        if let Some(id) = id {
            return self.workspace(name, id, None);
        }
        match name {
            "workspace_list" => {
                Payload::rows(self.registry.read(|db, _| inventory::workspaces(db))?)
            }
            "project_list" => Payload::rows(self.registry.read(|db, _| inventory::projects(db))?),
            "host_targets" => {
                // Read-only registry observation: no mutation, no fixture.
                let rows = self.registry.read(|db, _| {
                    let mut stmt = db.prepare(
                        "SELECT id, name, provider, endpoint, enabled, privilege_level \
                         FROM infrastructure_targets ORDER BY name",
                    )?;
                    stmt.query_map([], |row| {
                        Ok(serde_json::json!({
                            "id": row.get::<_, String>(0)?,
                            "name": row.get::<_, String>(1)?,
                            "provider": row.get::<_, String>(2)?,
                            "endpoint": row.get::<_, String>(3)?,
                            "enabled": row.get::<_, i64>(4)? == 1,
                            "privilege_level": row.get::<_, String>(5)?,
                        }))
                    })?
                    .collect::<Result<Vec<_>, _>>()
                    .map_err(Into::into)
                })?;
                Payload::rows(rows)
            }
            "infrastructure_targets" => {
                let include_disabled = args
                    .get("include_disabled")
                    .and_then(|value| value.as_bool())
                    .unwrap_or(false);
                self.registry.read(|db, _| {
                    crate::infrastructure::infrastructure_targets_live(db, include_disabled)
                })
            }
            "infrastructure_policy" => {
                let target_id = args
                    .get("target_id")
                    .and_then(|value| value.as_str())
                    .ok_or("invalid infrastructure policy arguments")?;
                let operation_id = args
                    .get("operation_id")
                    .and_then(|value| value.as_str())
                    .ok_or("invalid infrastructure policy arguments")?;
                let arguments = args.get("arguments").filter(|value| !value.is_null());
                self.registry.read(|db, _| {
                    crate::infrastructure::infrastructure_policy_live(
                        db,
                        target_id,
                        operation_id,
                        arguments,
                    )
                })
            }
            "documents_collections" => crate::codebase_docs::documents_collections(),
            "documents_list" => {
                let collection_id = args
                    .get("collection_id")
                    .and_then(|value| value.as_str())
                    .ok_or("invalid documents list arguments")?;
                let path = args
                    .get("path")
                    .and_then(|value| value.as_str())
                    .unwrap_or("");
                crate::codebase_docs::documents_list(collection_id, path)
            }
            "documents_read" => {
                let collection_id = args
                    .get("collection_id")
                    .and_then(|value| value.as_str())
                    .ok_or("invalid documents read arguments")?;
                let path = args
                    .get("path")
                    .and_then(|value| value.as_str())
                    .ok_or("invalid documents read arguments")?;
                crate::codebase_docs::documents_read(collection_id, path)
            }
            "host_diagnostics" => crate::infrastructure::host_diagnostics(),
            "lab_status" => {
                // Close the read transaction and release the barrier before IPC.
                let snapshot = self
                    .registry
                    .read(|db, root| {
                        let counts = db.query_row(
                            "SELECT (SELECT count(*) FROM workspaces),
                                count(*) FILTER (WHERE status='queued'),
                                count(*) FILTER (WHERE status='running')
                         FROM workflow_runs WHERE status IN ('queued','running')",
                            [],
                            |r| Ok((r.get::<_, u32>(0)? as usize, r.get(1)?, r.get(2)?)),
                        )?;
                        Ok((counts, observe_registry(root.fd())))
                    })
                    .ok();
                let broker = operator_directory(&self.socket_dir, true)
                    .ok()
                    .and_then(|root| broker_health::capacity_payload(&root, None).ok())
                    .and_then(broker_health::public_capacity);
                let (counts, host) = snapshot.unzip();
                lab::status_payload(access_profile, counts, host.as_ref(), broker)
            }
            _ => Err("unsupported observation".into()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{PermissionsExt, symlink};

    #[test]
    fn registry_rejects_directory_replacement_during_read() -> Result<(), Failure> {
        let home = tempfile::tempdir()?;
        fs::set_permissions(home.path(), fs::Permissions::from_mode(0o700))?;
        let path = home.path().join("registry");
        fs::create_dir(&path)?;
        fs::set_permissions(&path, fs::Permissions::from_mode(0o700))?;
        let lock = home.path().join("registry.maintenance.lock");
        File::create(&lock)?;
        fs::set_permissions(&lock, fs::Permissions::from_mode(0o600))?;
        let db_path = path.join("state.sqlite3");
        let db = Connection::open(&db_path)?;
        db.execute_batch("PRAGMA user_version=12; CREATE TABLE example (value TEXT);")?;
        drop(db);
        fs::set_permissions(&db_path, fs::Permissions::from_mode(0o600))?;
        let registry = Registry {
            path: path.clone(),
            reader: std::sync::Mutex::new(()),
        };
        assert!(registry.read(|_, _| Ok(())).is_ok());
        let saved = home.path().join("saved");
        let result = registry.read(|_, _| {
            fs::rename(&path, &saved)?;
            symlink(&saved, &path)?;
            Ok(())
        });
        assert!(result.is_err(), "accepted replaced registry directory");
        Ok(())
    }

    #[test]
    fn registry_rejects_file_permission_changes_during_read() -> Result<(), Failure> {
        let home = tempfile::tempdir()?;
        fs::set_permissions(home.path(), fs::Permissions::from_mode(0o700))?;
        let path = home.path().join("registry");
        fs::create_dir(&path)?;
        fs::set_permissions(&path, fs::Permissions::from_mode(0o700))?;
        let lock = home.path().join("registry.maintenance.lock");
        File::create(&lock)?;
        fs::set_permissions(&lock, fs::Permissions::from_mode(0o600))?;
        let db_path = path.join("state.sqlite3");
        let db = Connection::open(&db_path)?;
        db.execute_batch("PRAGMA user_version=12; CREATE TABLE example (value TEXT);")?;
        drop(db);
        fs::set_permissions(&db_path, fs::Permissions::from_mode(0o600))?;
        let registry = Registry {
            path,
            reader: std::sync::Mutex::new(()),
        };
        for file in [&lock, &db_path] {
            assert!(registry.read(|_, _| Ok(())).is_ok());
            let result = registry.read(|_, _| {
                fs::set_permissions(file, fs::Permissions::from_mode(0o644))?;
                Ok(())
            });
            fs::set_permissions(file, fs::Permissions::from_mode(0o600))?;
            assert!(result.is_err(), "accepted non-private registry file");
        }
        Ok(())
    }
}
