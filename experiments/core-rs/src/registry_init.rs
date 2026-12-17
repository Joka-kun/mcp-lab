//! Installer-only initialization in an empty private Docker bind.
use crate::Failure;
use rusqlite::{Connection, OpenFlags};
use std::{
    fs::{self, OpenOptions},
    os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt},
    path::Path,
};

pub(super) fn initialize(root: &Path) -> Result<(), Failure> {
    let metadata = fs::symlink_metadata(root)?;
    if !metadata.is_dir()
        || metadata.uid() != rustix::process::getuid().as_raw()
        || metadata.mode() & 0o077 != 0
        || fs::read_dir(root)?.next().is_some()
    {
        return Err("registry initialization requires a new private empty state directory".into());
    }
    let stage = tempfile::Builder::new()
        .permissions(fs::Permissions::from_mode(0o700))
        .tempdir_in(root)?;
    let path = stage.path().join("state.sqlite3");
    let file = OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(&path)?;
    let mut db = Connection::open_with_flags(
        &path,
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    db.execute_batch("PRAGMA journal_mode=DELETE; PRAGMA foreign_keys=ON;")?;
    let tx = db.transaction()?;
    tx.execute_batch(include_str!("registry.sql"))?;
    tx.commit()?;
    db.close().map_err(|(_, err)| err)?;
    file.sync_all()?;
    let lock = OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(root.join("registry.maintenance.lock"))?;
    lock.try_lock()?;
    rustix::fs::renameat_with(
        rustix::fs::CWD,
        stage.path(),
        rustix::fs::CWD,
        root.join("registry"),
        rustix::fs::RenameFlags::NOREPLACE,
    )?;
    let _ = stage.keep();
    for dir in ["run", "broker", "projects"] {
        use std::os::unix::fs::DirBuilderExt;
        fs::DirBuilder::new().mode(0o700).create(root.join(dir))?;
    }
    fs::File::open(root)?.sync_all()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn creates_private_registry_once() -> Result<(), Failure> {
        let root = tempfile::tempdir()?;
        fs::set_permissions(root.path(), fs::Permissions::from_mode(0o700))?;
        initialize(root.path())?;
        let path = root.path().join("registry/state.sqlite3");
        let db = Connection::open(&path)?;
        assert_eq!(
            db.pragma_query_value(None, "user_version", |r| r.get::<_, u32>(0))?,
            12
        );
        assert!(crate::inventory::operator_workspaces(&db)?.is_empty());
        assert!(crate::inventory::projects(&db)?.is_empty());
        assert!(crate::queue_ledger::recent_runs(&db, 10)?.is_empty());
        assert_eq!(fs::metadata(&path)?.mode() & 0o777, 0o600);
        let before = fs::read(&path)?;
        assert!(initialize(root.path()).is_err());
        assert_eq!(fs::read(path)?, before);
        Ok(())
    }
}
