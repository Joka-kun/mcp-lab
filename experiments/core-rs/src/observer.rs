//! Operator-selected registry access. Never open live state as a Fixture.
use crate::{
    Failure, Payload, broker_health,
    fixture::{Directory, checked_path},
    inventory, lab,
    resource_report::observe_registry,
};
use rusqlite::{Connection, OpenFlags};
use rustix::{
    fs::{AtFlags, CWD, FileType, Mode, OFlags, ResolveFlags, fstat, openat2, statat},
    process::getuid,
};
use sha2::{Digest, Sha256};
use std::{
    env,
    fs::{self, File},
    io::Read,
    os::unix::{ffi::OsStrExt, fs::MetadataExt},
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
    // Also owns the cached read-only connection reused across live reads.
    reader: std::sync::Mutex<ReaderState>,
}

struct ReaderState {
    // Cached read-only connection, keyed by the registry file's (dev, ino) so a
    // replaced file is never read through a stale connection.
    read_conn: Option<(Connection, u64, u64)>,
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

// Resolve a registered workspace id to (id, absolute path, worktree directory)
// through the live registry and the operator-selected source scope. Mirrors
// Observer::workspace's no-symlink resolution without opening a Fixture.
fn live_resolve(
    db: &Connection,
    base: &Path,
    sources: &Directory,
    id: &str,
) -> Result<(String, PathBuf, Directory), Failure> {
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
    Ok((id.to_string(), known.workspace, known.source))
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
            reader: std::sync::Mutex::new(ReaderState { read_conn: None }),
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
        let mut reader = self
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
        let result = if write {
            let deadline = Instant::now() + Duration::from_secs(2);
            let mut db = Connection::open_with_flags(
                &path,
                OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW,
            )?;
            db.progress_handler(512, Some(move || Instant::now() >= deadline))?;
            db.busy_timeout(Duration::from_millis(500))?;
            db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY;")?;
            db.execute_batch("PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL;")?;
            if db.pragma_query_value(None, "journal_mode", |row| row.get::<_, String>(0))?
                != "delete"
            {
                return Err("expected DELETE journal mode".into());
            }
            db.execute_batch("BEGIN IMMEDIATE;")?;
            if db.pragma_query_value(None, "user_version", |row| row.get::<_, i32>(0))?
                != LIVE_SCHEMA
            {
                return Err("invalid live registry".into());
            }
            check_identity()?;
            let result = f(&db, &root)?;
            check_identity()?;
            db.execute_batch("COMMIT;")?;
            result
        } else {
            // Reuse a cached read-only connection when it still points at the
            // current registry file; otherwise open and cache one.
            let (fdev, fino) = {
                let m = file.metadata()?;
                (m.dev(), m.ino())
            };
            let stale = match &reader.read_conn {
                Some((_, cdev, cino)) => *cdev != fdev || *cino != fino,
                None => true,
            };
            let deadline = Instant::now() + Duration::from_secs(2);
            let expired = move || Instant::now() >= deadline;
            if stale {
                let mut db = Connection::open_with_flags(
                    &path,
                    OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
                )?;
                db.progress_handler(512, Some(expired))?;
                db.busy_timeout(Duration::from_millis(500))?;
                db.execute_batch(
                    "PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY; PRAGMA query_only=ON;",
                )?;
                reader.read_conn = Some((db, fdev, fino));
            } else if let Some((db, _, _)) = &mut reader.read_conn {
                // A cached connection still needs a fresh deadline for this read.
                db.progress_handler(512, Some(expired))?;
            }
            let db = match &reader.read_conn {
                Some((db, _, _)) => db,
                None => return Err("registry reader unavailable".into()),
            };
            let result = (|| -> Result<T, Failure> {
                db.execute_batch("BEGIN DEFERRED;")?;
                if db.pragma_query_value(None, "user_version", |row| row.get::<_, i32>(0))?
                    != LIVE_SCHEMA
                {
                    return Err("invalid live registry".into());
                }
                let result = f(db, &root)?;
                check_identity()?;
                Ok(result)
            })();
            // Always release the read snapshot so the cached connection stays
            // reusable, even when the transaction body failed.
            let _ = db.execute_batch("ROLLBACK;");
            result?
        };
        Ok(result)
    }
}

fn observation_args(
    args: &serde_json::Map<String, serde_json::Value>,
    allowed: &[&str],
) -> Result<(), Failure> {
    if args.keys().any(|key| !allowed.contains(&key.as_str())) {
        return Err("unexpected observation arguments".into());
    }
    Ok(())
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
                | "docker_inventory"
                | "developer_components"
        )
    }

    // Workspace-scoped Git tools and dev_git_status. They resolve a registered
    // workspace through the live registry and probe its worktree, so they are
    // advertised only when the operator selected the source scope.
    // Workspace-scoped observation tools served from live registry state.
    // Gated on --live-workspace-read-only like the EXTRA workspace tools.
    pub(super) fn observation_tool(name: &str) -> bool {
        matches!(
            name,
            "openspec_list"
                | "openspec_show"
                | "openspec_instructions"
                | "openspec_read_artifact"
                | "openspec_validate"
                | "codebase_status"
                | "codebase_search"
                | "codebase_trace"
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

    // Workspace-scoped Git tools and dev_git_status. They resolve a registered
    // workspace through the live registry and probe its worktree, so they are
    // advertised only when the operator selected the source scope.
    pub(super) fn source_tool(name: &str) -> bool {
        matches!(
            name,
            "project_git_inspect"
                | "project_git_branches"
                | "project_git_history"
                | "project_git_remotes"
                | "project_git_validate"
                | "dev_git_status"
        )
    }

    // Catalog discovery scans the configured project root; no workspace_id.
    pub(super) fn catalog_tool(name: &str) -> bool {
        name == "project_discover"
    }

    // Owner-update tools are Full access; advertise only under --live-writable.
    pub(super) fn update_tool(name: &str) -> bool {
        matches!(
            name,
            "lab_update_status" | "lab_update_preview" | "lab_update_apply" | "lab_update_history"
        )
    }

    // Tools that accept extra arguments beyond a required workspace_id.
    fn extra_tool(name: &str) -> bool {
        matches!(
            name,
            "project_git_history"
                | "project_git_compare"
                | "project_discover"
                | "lab_update_preview"
                | "lab_update_apply"
                | "lab_update_history"
                | "lab_backup"
        )
    }

    /// Live-writable subset: advertised only under --live-writable.
    // Tools the live Core may mutate when the operator explicitly selects
    // --live-writable. Native Beads task tools plus registry write operations.
    // Gated in main by the same fail-closed permission matrix as fixtures.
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
                | "host_add"
                | "host_remove"
                | "host_terminal"
                | "workspace_repair"
                | "project_attach"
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

    // Product root (state root) is the parent of the registry directory; it
    // holds _vendor/superpowers, .state/codebase-memory and versions/.
    fn product(&self) -> Result<Directory, Failure> {
        let root = self
            .registry
            .path
            .parent()
            .ok_or("missing registry parent")?;
        operator_directory(root, true)
    }

    // Resolve a registered workspace's OpenSpec store from live registry
    // state, mirroring the fixture selection without opening a Fixture.
    fn openspec_store(
        &self,
        db: &Connection,
        root: &Directory,
        id: &str,
    ) -> Result<Option<crate::openspec::Selected>, Failure> {
        let (base, sources) = self.sources.as_ref().ok_or("missing source scope")?;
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
        let state = self
            .registry
            .path
            .parent()
            .ok_or("missing registry parent")?;
        crate::openspec::select_in(root, state, id, &known)
            .map_err(|_| "OpenSpec storage is unavailable or unsafe".into())
    }

    fn workspace_path(&self, db: &Connection, id: &str) -> Result<PathBuf, Failure> {
        crate::fixture::check_workspace_id(id)
            .map_err(|_| "unknown or unavailable registered workspace")?;
        let path: String = db
            .query_row(
                "SELECT root_path FROM workspaces WHERE id = ?1",
                [id],
                |r| r.get(0),
            )
            .map_err(|_| "unknown or unavailable registered workspace")?;
        Ok(PathBuf::from(crate::fixture::checked_path(path)?))
    }

    fn openspec_list(
        &self,
        id: &str,
        args: &serde_json::Map<String, serde_json::Value>,
    ) -> Result<Payload, Failure> {
        let item_type = args
            .get("item_type")
            .and_then(|v| v.as_str())
            .unwrap_or("changes");
        let sort = args
            .get("sort")
            .and_then(|v| v.as_str())
            .unwrap_or("recent");
        if !matches!(item_type, "changes" | "specs") {
            return Err("invalid OpenSpec item_type".into());
        }
        if !matches!(sort, "name" | "recent") {
            return Err("invalid OpenSpec sort".into());
        }
        crate::observer::observation_args(args, &["workspace_id", "item_type", "sort"])?;
        self.registry.read(|db, root| {
            let store = self
                .openspec_store(db, root, id)?
                .ok_or("no OpenSpec store")?;
            let dir = store.openspec.subdir(item_type)?;
            let mut names = Vec::new();
            for entry in dir.entries()? {
                let entry = entry?;
                let name = std::ffi::OsStr::from_bytes(entry.file_name().to_bytes());
                if name == "." || name == ".." {
                    continue;
                }
                let info = statat(dir.fd(), name, AtFlags::SYMLINK_NOFOLLOW)?;
                if FileType::from_raw_mode(info.st_mode) == FileType::Directory {
                    names.push(name.to_string_lossy().into_owned());
                }
            }
            names.sort();
            Payload::object(serde_json::json!({ item_type: names }))
        })
    }

    fn openspec_show(
        &self,
        id: &str,
        args: &serde_json::Map<String, serde_json::Value>,
    ) -> Result<Payload, Failure> {
        let item_name = args
            .get("item_name")
            .and_then(|v| v.as_str())
            .ok_or("expected item_name")?;
        if !crate::openspec::is_item(item_name) {
            return Err("invalid OpenSpec change".into());
        }
        crate::observer::observation_args(args, &["workspace_id", "item_name", "item_type"])?;
        self.registry.read(|db, root| {
            let store = self
                .openspec_store(db, root, id)?
                .ok_or("no OpenSpec store")?;
            let change_dir = store.openspec.subdir("changes")?.subdir(item_name)?;
            // Native OpenSpec change marker, read through the same bounded directory.
            std::str::from_utf8(
                &change_dir.read_file(".openspec.yaml", crate::openspec::MAX_ARTIFACT)?,
            )?;
            let mut artifacts = Vec::new();
            for (artifact, filename) in [
                ("proposal", "proposal.md"),
                ("design", "design.md"),
                ("tasks", "tasks.md"),
            ] {
                if let Ok(data) = change_dir.read_file(filename, crate::openspec::MAX_ARTIFACT) {
                    artifacts.push(serde_json::json!({
                        "artifact": artifact,
                        "capability": null,
                        "sha256": crate::lower_hex(&Sha256::digest(&data)),
                        "size_bytes": data.len(),
                    }));
                }
            }
            if let Ok(specs) = change_dir.subdir("specs") {
                for entry in specs.entries()? {
                    let entry = entry?;
                    let cap = std::ffi::OsStr::from_bytes(entry.file_name().to_bytes());
                    if cap == "." || cap == ".." {
                        continue;
                    }
                    let info = statat(specs.fd(), cap, AtFlags::SYMLINK_NOFOLLOW)?;
                    if FileType::from_raw_mode(info.st_mode) != FileType::Directory {
                        continue;
                    }
                    if let Ok(data) = specs
                        .subdir(cap)?
                        .read_file("spec.md", crate::openspec::MAX_ARTIFACT)
                    {
                        artifacts.push(serde_json::json!({
                            "artifact": "spec_delta",
                            "capability": cap.to_string_lossy(),
                            "sha256": crate::lower_hex(&Sha256::digest(&data)),
                            "size_bytes": data.len(),
                        }));
                    }
                }
            }
            Payload::object(serde_json::json!({ "change": item_name, "artifacts": artifacts }))
        })
    }

    fn openspec_instructions(
        &self,
        id: &str,
        args: &serde_json::Map<String, serde_json::Value>,
    ) -> Result<Payload, Failure> {
        let artifact = args
            .get("artifact")
            .and_then(|v| v.as_str())
            .ok_or("expected artifact")?;
        crate::observer::observation_args(args, &["workspace_id", "artifact", "change"])?;
        // Embedded static instruction text for the seven standard kinds.
        let instructions = match artifact {
            "create" => {
                "Create a new OpenSpec change under openspec/changes/<id> with proposal, design, tasks and spec deltas."
            }
            "proposal" => "Write proposal.md: why the change is needed and what it delivers.",
            "specs" => "Write spec deltas under openspec/changes/<id>/specs/<capability>/spec.md.",
            "design" => "Write design.md: technical approach, decisions and trade-offs.",
            "tasks" => "Write tasks.md: an ordered, checklist-ready implementation plan.",
            "apply" => "Implement the change tasks in order and keep spec deltas current.",
            "archive" => {
                "Archive the completed change into openspec/changes/archive after validation."
            }
            _ => return Err("invalid OpenSpec artifact".into()),
        };
        let _ = id;
        Payload::object(serde_json::json!({ "artifact": artifact, "instructions": instructions }))
    }

    fn openspec_read_artifact(
        &self,
        id: &str,
        args: &serde_json::Map<String, serde_json::Value>,
    ) -> Result<Payload, Failure> {
        let request = serde_json::from_value::<crate::openspec::ArtifactRequest>(serde_json::Value::Object(args.clone()))
            .map_err(|_| "openspec_read_artifact requires workspace_id, change and artifact strings; capability is optional")?;
        crate::observer::observation_args(
            args,
            &["workspace_id", "change", "artifact", "capability"],
        )?;
        if request.workspace_id != id {
            return Err("workspace_id mismatch".into());
        }
        self.registry.read(|db, root| {
            let store = self
                .openspec_store(db, root, id)?
                .ok_or("no OpenSpec store")?;
            crate::openspec::read_artifact_in_store(store, &request)
        })
    }

    fn openspec_validate(
        &self,
        id: &str,
        args: &serde_json::Map<String, serde_json::Value>,
    ) -> Result<Payload, Failure> {
        let change = args
            .get("change")
            .and_then(|v| v.as_str())
            .ok_or("expected change")?;
        if !crate::openspec::is_item(change) {
            return Err("invalid OpenSpec change".into());
        }
        crate::observer::observation_args(args, &["workspace_id", "change"])?;
        self.registry.read(|db, root| {
            let store = self
                .openspec_store(db, root, id)?
                .ok_or("no OpenSpec store")?;
            let change_dir = store.openspec.subdir("changes")?.subdir(change)?;
            let mut issues = Vec::new();
            // Native OpenSpec change marker must be present and UTF-8.
            match change_dir.read_file(".openspec.yaml", crate::openspec::MAX_ARTIFACT) {
                Ok(data) => {
                    if std::str::from_utf8(&data).is_err() {
                        issues.push("marker is not UTF-8".to_owned());
                    }
                }
                Err(_) => issues.push("missing .openspec.yaml marker".to_owned()),
            }
            for name in ["changes", "specs"] {
                if store.openspec.subdir(name).is_err() {
                    issues.push(format!("missing {name}/ store directory"));
                }
            }
            Payload::object(serde_json::json!({
                "change": change,
                "valid": issues.is_empty(),
                "issues": issues,
            }))
        })
    }

    fn codebase(
        &self,
        id: &str,
        args: &serde_json::Map<String, serde_json::Value>,
        operation: &str,
    ) -> Result<Payload, Failure> {
        let product = self
            .registry
            .path
            .parent()
            .ok_or("missing registry parent")?
            .to_path_buf();
        self.registry.read(|db, _root| {
            let workspace = self.workspace_path(db, id)?;
            match operation {
                "status" => {
                    let coverage = args
                        .get("coverage_paths")
                        .and_then(|v| v.as_array())
                        .map(|a| {
                            a.iter()
                                .filter_map(|v| v.as_str())
                                .map(str::to_owned)
                                .collect::<Vec<_>>()
                        });
                    crate::codebase_docs::codebase_status_at(&product, &workspace, coverage)
                }
                "search" => {
                    let query = args
                        .get("query")
                        .and_then(|v| v.as_str())
                        .ok_or("expected query")?;
                    let coverage = args
                        .get("coverage_paths")
                        .and_then(|v| v.as_array())
                        .ok_or("expected coverage_paths")?
                        .iter()
                        .filter_map(|v| v.as_str())
                        .map(str::to_owned)
                        .collect::<Vec<_>>();
                    let limit = args.get("limit").and_then(|v| v.as_i64()).unwrap_or(20);
                    let offset = args.get("offset").and_then(|v| v.as_i64()).unwrap_or(0);
                    crate::codebase_docs::graph_read_at(
                        &product,
                        &workspace,
                        id,
                        "search_graph",
                        coverage,
                        query,
                        "",
                        "both",
                        3,
                        limit,
                        offset,
                    )
                }
                "trace" => {
                    let function_name = args
                        .get("function_name")
                        .and_then(|v| v.as_str())
                        .ok_or("expected function_name")?;
                    let coverage = args
                        .get("coverage_paths")
                        .and_then(|v| v.as_array())
                        .ok_or("expected coverage_paths")?
                        .iter()
                        .filter_map(|v| v.as_str())
                        .map(str::to_owned)
                        .collect::<Vec<_>>();
                    let direction = args
                        .get("direction")
                        .and_then(|v| v.as_str())
                        .unwrap_or("both");
                    let depth = args.get("depth").and_then(|v| v.as_i64()).unwrap_or(3);
                    let limit = args.get("limit").and_then(|v| v.as_i64()).unwrap_or(20);
                    crate::codebase_docs::graph_read_at(
                        &product,
                        &workspace,
                        id,
                        "trace_path",
                        coverage,
                        "",
                        function_name,
                        direction,
                        depth,
                        limit,
                        0,
                    )
                }
                _ => Err("unsupported observation".into()),
            }
        })
    }

    /// Live read-only dispatch. `id` is the workspace scope for workspace
    /// tools (empty string when unscoped); `args` holds the declared arguments.
    pub(super) fn call(
        &self,
        name: &str,
        id: String,
        access_profile: &str,
        args: &serde_json::Map<String, serde_json::Value>,
    ) -> Result<Payload, Failure> {
        if name == "dev_test_profiles" {
            return crate::test_profiles::discover_live(if id.is_empty() {
                None
            } else {
                Some(id.as_str())
            });
        }
        let scoped = Self::workspace_tool(name) || Self::source_tool(name);
        if !scoped && !Self::extra_tool(name) && !args.is_empty() {
            return Err("unexpected observation arguments".into());
        }
        if !id.is_empty() {
            if Self::source_tool(name) {
                return self.git_tool(name, id.as_str(), args);
            }
            return self.workspace(name, id.as_str(), None);
        }
        match name {
            "project_git_compare" => self.git_compare(args),
            "project_discover" => self.git_discover(args),
            "lab_backup" => self.git_backup(args),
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
            "docker_inventory" => crate::infrastructure::docker_inventory(),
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
            "lab_update_status" | "lab_update_preview" | "lab_update_apply"
            | "lab_update_history" => {
                tokio::runtime::Handle::current().block_on(lab::lab_update_live(name, args))
            }
            _ => Err("unsupported observation".into()),
        }
    }

    // Resolve a registered workspace through the live registry and source
    // scope, then run the shared bounded Git core against its worktree.
    fn git_tool(
        &self,
        name: &str,
        id: &str,
        args: &serde_json::Map<String, serde_json::Value>,
    ) -> Result<Payload, Failure> {
        let (base, sources) = self.sources.as_ref().ok_or("missing source scope")?;
        self.registry.read(|db, _| {
            let resolve = |id: &str| live_resolve(db, base, sources, id);
            match name {
                "project_git_inspect" => crate::extras::project_git_inspect_from(
                    crate::project_catalog::registered_git_from(resolve, id)?,
                ),
                "project_git_branches" => {
                    let (_, path, gitdir) =
                        crate::project_catalog::registered_repository_from(resolve, id)?;
                    crate::project_catalog::branches_from(&path, &gitdir)
                }
                "project_git_history" => {
                    let query = crate::project_catalog::HistoryQuery::parse(args)?;
                    let (_, path, gitdir) =
                        crate::project_catalog::registered_repository_from(resolve, id)?;
                    crate::project_catalog::history_from(&path, &gitdir, query)
                }
                "project_git_remotes" => {
                    let (_, path, gitdir) =
                        crate::project_catalog::registered_repository_from(resolve, id)?;
                    crate::project_catalog::remotes_from(&path, &gitdir)
                }
                "project_git_validate" => {
                    let (_, path, gitdir) =
                        crate::project_catalog::registered_repository_from(resolve, id)?;
                    crate::project_catalog::validate_from(&path, &gitdir, id.to_string())
                }
                "dev_git_status" => crate::git_worktree::git_status_from(
                    crate::project_catalog::registered_git_from(resolve, id)?,
                ),
                _ => Err("unsupported observation".into()),
            }
        })
    }

    fn git_compare(
        &self,
        args: &serde_json::Map<String, serde_json::Value>,
    ) -> Result<Payload, Failure> {
        let request = serde_json::from_value::<crate::extras::CompareRequest>(
            serde_json::Value::Object(args.clone()),
        )?;
        let (base, sources) = self.sources.as_ref().ok_or("missing source scope")?;
        self.registry.read(|db, _| {
            let resolve = |id: &str| live_resolve(db, base, sources, id);
            let target = crate::extras::resolve_repo_from(resolve, &request.target_workspace_id)?;
            let source = crate::extras::resolve_repo_from(resolve, &request.source_workspace_id)?;
            crate::extras::compare_repos(&target, &source, &std::env::temp_dir(), &request)
        })
    }

    fn git_discover(
        &self,
        args: &serde_json::Map<String, serde_json::Value>,
    ) -> Result<Payload, Failure> {
        let request = serde_json::from_value::<crate::project_catalog::Discover>(
            serde_json::Value::Object(args.clone()),
        )?;
        let (base, sources) = self.sources.as_ref().ok_or("missing source scope")?;
        self.registry.read(|db, _| {
            let known: std::collections::HashMap<String, crate::inventory::ProjectInfo> =
                inventory::projects(db)?
                    .into_iter()
                    .filter_map(|project| Some((project.path.clone()?, project)))
                    .collect();
            crate::project_catalog::discover_from(base, sources, &known, &request)
        })
    }

    fn git_backup(
        &self,
        args: &serde_json::Map<String, serde_json::Value>,
    ) -> Result<Payload, Failure> {
        let action = args
            .get("action")
            .and_then(serde_json::Value::as_str)
            .ok_or("lab_backup requires a string action")?;
        let reference = args.get("reference").and_then(serde_json::Value::as_str);
        let confirmed = args
            .get("confirmed")
            .and_then(serde_json::Value::as_bool)
            .unwrap_or(false);
        self.registry
            .read(|_, root| lab::lab_backup(root, false, action, reference, confirmed))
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
            reader: std::sync::Mutex::new(ReaderState { read_conn: None }),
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
            reader: std::sync::Mutex::new(ReaderState { read_conn: None }),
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
