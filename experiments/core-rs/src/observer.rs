//! Explicit live observer. Operator paths are never derived from an MCP request.
use crate::{
    Failure, Payload, broker_health, fixture::Fixture, inventory, lab,
    resource_report::observe_validated_snapshot,
};
use rusqlite::{Connection, OpenFlags};
use rustix::{fs::OFlags, process::getuid};
use std::{
    env,
    fs::{self, File, OpenOptions},
    io::Read,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    time::Duration,
};

pub(super) struct Observer {
    pub(super) registry: PathBuf,
    socket_dir: PathBuf,
    // Closing a separate database fd can release POSIX locks held by SQLite in this process.
    reader: std::sync::Mutex<()>,
}

fn private_file(path: &Path) -> Result<File, Failure> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags((OFlags::NOFOLLOW | OFlags::NONBLOCK).bits() as i32)
        .open(path)?;
    let m = file.metadata()?;
    if !m.is_file() || m.nlink() != 1 || m.uid() != getuid().as_raw() || m.mode() & 0o7777 != 0o600
    {
        return Err("expected private registry file".into());
    }
    Ok(file)
}

impl Observer {
    pub(super) fn configured() -> Result<Self, Failure> {
        for name in [
            "MCP_LAB_SPIKE_DIR",
            "MCP_LAB_SPIKE_QUEUE",
            "MCP_LAB_SPIKE_WRITABLE",
        ] {
            if env::var_os(name).is_some() {
                return Err("live and fixture settings are mutually exclusive".into());
            }
        }
        let registry =
            PathBuf::from(env::var_os("MCP_LAB_STATE_DIR").ok_or("missing registry setting")?);
        let socket =
            PathBuf::from(env::var_os("MCP_LAB_BROKER_SOCKET").ok_or("missing Broker setting")?);
        if !registry.is_absolute()
            || registry.file_name().is_none()
            || !socket.is_absolute()
            || !socket.ends_with("broker.sock")
        {
            return Err("invalid live observation settings".into());
        }
        Ok(Self {
            reader: std::sync::Mutex::new(()),
            registry,
            socket_dir: socket.parent().ok_or("missing socket directory")?.into(),
        })
    }

    pub(super) fn supports(name: &str) -> bool {
        matches!(name, "lab_status" | "workspace_list" | "project_list")
    }

    fn read<T>(
        &self,
        f: impl FnOnce(&Connection, &Fixture<'_>) -> Result<T, Failure>,
    ) -> Result<T, Failure> {
        let _reader = self
            .reader
            .lock()
            .map_err(|_| "registry reader unavailable")?;
        let parent = self.registry.parent().ok_or("missing registry parent")?;
        if parent.canonicalize()?.as_os_str() != parent.as_os_str() {
            return Err("unsafe registry parent".into());
        }
        let name = self
            .registry
            .file_name()
            .and_then(|n| n.to_str())
            .ok_or("invalid registry name")?;
        let lock = private_file(&parent.join(format!("{name}.maintenance.lock")))?;
        lock.try_lock_shared()?;
        match fs::symlink_metadata(parent.join(format!("{name}.restore-pending"))) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
            _ => return Err("restore pending".into()),
        }
        let root = Fixture::open(&self.registry, false)?;
        let path = self.registry.join("state.sqlite3");
        for suffix in ["-wal", "-shm", "-journal"] {
            match fs::symlink_metadata(self.registry.join(format!("state.sqlite3{suffix}"))) {
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
                Ok(m)
                    if suffix == "-journal"
                        && m.is_file()
                        && m.nlink() == 1
                        && m.uid() == getuid().as_raw() => {}
                _ => return Err("unexpected registry sidecar".into()),
            }
        }
        let mut file = private_file(&path)?;
        let mut header = [0u8; 20];
        file.read_exact(&mut header)?;
        if &header[..16] != b"SQLite format 3\0" || header[18..] != [1, 1] {
            return Err("expected rollback journal registry".into());
        }
        let db = Connection::open_with_flags(
            &path,
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )?;
        db.busy_timeout(Duration::from_millis(500))?;
        db.execute_batch("PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY; BEGIN DEFERRED;")?;
        let m = file.metadata()?;
        let current = fs::symlink_metadata(&path)?;
        if (m.dev(), m.ino()) != (current.dev(), current.ino())
            || db.pragma_query_value(None, "user_version", |row| row.get::<_, i32>(0))?
                != crate::fixture::SCHEMA
        {
            return Err("invalid live registry".into());
        }
        f(&db, &root)
    }

    pub(super) fn call(&self, name: &str) -> Result<Payload, Failure> {
        match name {
            "workspace_list" => self.read(|db, _| Payload::rows(inventory::workspaces(db)?)),
            "project_list" => self.read(|db, _| Payload::rows(inventory::projects(db)?)),
            "lab_status" => {
                // Close the read transaction and release the barrier before IPC.
                let snapshot = self
                    .read(|db, root| {
                        let counts = db.query_row(
                            "SELECT (SELECT count(*) FROM workspaces),
                                count(*) FILTER (WHERE status='queued'),
                                count(*) FILTER (WHERE status='running')
                         FROM workflow_runs WHERE status IN ('queued','running')",
                            [],
                            |r| Ok((r.get::<_, u32>(0)? as usize, r.get(1)?, r.get(2)?)),
                        )?;
                        Ok((counts, observe_validated_snapshot(root)))
                    })
                    .ok();
                let broker = Fixture::open(&self.socket_dir, false)
                    .ok()
                    .and_then(|root| broker_health::capacity_payload(&root, None).ok())
                    .and_then(|v| broker_health::public_capacity(&v));
                let (counts, host) = snapshot.unzip();
                lab::status_payload("read_only", counts, host.as_ref(), broker)
            }
            _ => Err("unsupported observation".into()),
        }
    }
}
