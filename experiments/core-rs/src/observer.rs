//! Operator-selected, non-provisioning reads. Never open live state as a Fixture.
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
    socket_dir: PathBuf,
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
fn operator_directory(path: &Path, private: bool) -> Result<Directory, Failure> {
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
        lock.try_lock_shared()?;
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
        let mut db = Connection::open_with_flags(
            &path,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )?;
        let deadline = Instant::now() + Duration::from_secs(2);
        db.progress_handler(512, Some(move || Instant::now() >= deadline))?;
        db.busy_timeout(Duration::from_millis(500))?;
        db.execute_batch("PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY; BEGIN DEFERRED;")?;
        if db.pragma_query_value(None, "user_version", |row| row.get::<_, i32>(0))? != LIVE_SCHEMA {
            return Err("invalid live registry".into());
        }
        let result = f(&db, &root)?;
        // Matching file inodes alone does not detect replacement of an
        // ancestor by a symlink to the original directory. Reopen the
        // directory paths without following symlinks before returning data.
        if !parent.same_directory(&operator_directory(parent_path, false)?)?
            || !root.same_directory(&operator_directory(&self.path, true)?)?
        {
            return Err("registry directory changed during read".into());
        }
        for (opened, current) in [(&lock, parent_path.join(lock_name)), (&file, path)] {
            let m = opened.metadata()?;
            let now = fs::symlink_metadata(current)?;
            if (m.dev(), m.ino()) != (now.dev(), now.ino())
                || now.nlink() != 1
                || !is_private_file(&now)
            {
                return Err("registry changed during read".into());
            }
        }
        Ok(result)
    }
}

impl Observer {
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
            "lab_status" | "workspace_list" | "project_list" | "dev_test_profiles" | "host_targets"
        )
    }

    pub(super) fn workspace_tool(name: &str) -> bool {
        matches!(
            name,
            "workspace_metadata_status"
                | "workspace_migration_status"
                | "workspace_unregister_preview"
        )
    }

    // Tools the live Core may mutate when the operator explicitly selects
    // --live-writable. Native Beads task tools plus registry write operations.
    // Gated in main by the same fail-closed permission matrix as fixtures.
    pub(super) fn live_writable(name: &str) -> bool {
        matches!(
            name,
            "dev_tasks"
                | "dev_task_search"
                | "dev_task_create"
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
    fn workspace(&self, name: &str, id: &str) -> Result<Payload, Failure> {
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
                    let value = crate::migration_receipt::status_value(root, id)?;
                    if value.get("workspace_id").and_then(|v| v.as_str()) != Some(id) {
                        return Err("receipt mismatch".into());
                    }
                    Payload::object(value)
                }
                "workspace_unregister_preview" => {
                    inventory::unregister_preview_in(db, id, |p| Ok(p == known.workspace))
                }
                _ => Err("unsupported observation".into()),
            }?;
            let current = resolve(&known.workspace)?.ok_or("unavailable registered workspace")?;
            if !known.source.same_directory(&current)? {
                return Err("registered workspace changed during read".into());
            }
            Ok(result)
        })
    }

    pub(super) fn call(&self, name: &str, id: Option<&str>) -> Result<Payload, Failure> {
        if name == "dev_test_profiles" {
            return crate::test_profiles::discover_live(id);
        }
        if let Some(id) = id {
            return self.workspace(name, id);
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
                lab::status_payload("read_only", counts, host.as_ref(), broker)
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
