//! Installer-only initialization in an empty private Docker bind.
use crate::Failure;
use rusqlite::{Connection, OpenFlags};
use std::{
    fs::{self, OpenOptions},
    os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt},
    path::Path,
};

pub(super) fn initialize(root: &Path) -> Result<(), Failure> {
    build(root, |db| {
        let tx = db.transaction()?;
        tx.execute_batch(include_str!("registry.sql"))?;
        tx.commit()?;
        Ok(())
    })
}

/// Stage just the registry on a fresh bind mount. The source stays read-only;
/// this never switches deployments or copies component stores and secrets.
pub(super) fn stage_v10(root: &Path) -> Result<(), Failure> {
    let source = crate::observer::Registry::configured()?;
    crate::observer::operator_directory(root, true)?;
    if root.starts_with(&source.path) || source.path.starts_with(root) {
        return Err("registry staging requires a separate empty mount".into());
    }
    build(root, |db| source.read(|old, _| copy_v10(old, db)))
}

fn schema(db: &Connection) -> Result<Vec<(String, String)>, Failure> {
    let mut q=db.prepare("SELECT name, sql FROM sqlite_schema WHERE sql IS NOT NULL AND name NOT GLOB 'sqlite_*' ORDER BY name")?;
    let rows = q.query_map([], |r| {
        let sql: String = r.get(1)?;
        // Ignore formatting differences without changing SQL string literals.
        let mut literal = false;
        let normalized = sql
            .chars()
            .filter(|&ch| {
                if ch == '\'' {
                    literal = !literal;
                }
                literal || !ch.is_ascii_whitespace()
            })
            .collect();
        Ok((r.get(0)?, normalized))
    })?;
    Ok(rows.collect::<Result<_, _>>()?)
}

fn copy_v10(old: &Connection, db: &mut Connection) -> Result<(), Failure> {
    if old.pragma_query_value(None, "user_version", |r| r.get::<_, i32>(0))? != 10 {
        return Err("expected registry v10".into());
    }
    let canonical = Connection::open_in_memory()?;
    canonical.execute_batch(include_str!("registry.sql"))?;
    let mut expected = schema(&canonical)?;
    expected.retain(|(name, _)| name != "workflow_events_verified_run");
    if schema(old)? != expected {
        return Err("unexpected v10 registry structure".into());
    }
    let size_bytes = old.query_row(
        "SELECT page_count * page_size FROM pragma_page_count, pragma_page_size",
        [],
        |row| row.get::<_, i64>(0),
    )?;
    if size_bytes > 512 * 1024 * 1024 {
        return Err("registry exceeds staging limit".into());
    }
    use rusqlite::backup::{Backup, StepResult};
    if !matches!(Backup::new(old, db)?.step(-1)?, StepResult::Done) {
        return Err("could not snapshot registry".into());
    }
    db.execute_batch(
        "PRAGMA trusted_schema=OFF; PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL;",
    )?;
    let tx = db.transaction()?;
    tx.execute_batch("CREATE INDEX workflow_events_verified_run ON workflow_events(run_id) WHERE status='verified'; PRAGMA user_version=12;")?;
    if schema(&tx)? != schema(&canonical)?
        || tx.query_row("PRAGMA integrity_check", [], |r| r.get::<_, String>(0))? != "ok"
        || tx.prepare("PRAGMA foreign_key_check")?.exists([])?
    {
        return Err("staged registry failed validation".into());
    }
    tx.commit()?;
    Ok(())
}

fn build(
    root: &Path,
    populate: impl FnOnce(&mut Connection) -> Result<(), Failure>,
) -> Result<(), Failure> {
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
    populate(&mut db)?;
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
    fn staging_preserves_v10_and_rejects_drift() -> Result<(), Failure> {
        let source = tempfile::tempdir()?;
        let path = source.path().join("old.sqlite3");
        let old = Connection::open(&path)?;
        old.execute_batch(include_str!("registry.sql"))?;
        old.execute_batch(
            "DROP INDEX workflow_events_verified_run; PRAGMA user_version=10;
            INSERT INTO workspaces VALUES ('id','Name','name','/project','now');
            INSERT INTO workflow_runs VALUES ('run','verified',NULL,'{}');
            INSERT INTO workflow_events(run_id,status) VALUES ('run','verified');",
        )?;
        drop(old);
        let before = fs::read(&path)?;
        let old = Connection::open_with_flags(&path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
        old.execute_batch("PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; BEGIN DEFERRED;")?;
        let output = tempfile::tempdir()?;
        fs::set_permissions(output.path(), fs::Permissions::from_mode(0o700))?;
        build(output.path(), |db| copy_v10(&old, db))?;
        let staged = Connection::open(output.path().join("registry/state.sqlite3"))?;
        assert_eq!(
            staged.query_row("PRAGMA user_version", [], |r| r.get::<_, i32>(0))?,
            12
        );
        assert_eq!(
            staged.query_row("SELECT name FROM workspaces", [], |r| r.get::<_, String>(0))?,
            "Name"
        );
        assert_eq!(staged.query_row("SELECT run_id FROM workflow_events INDEXED BY workflow_events_verified_run WHERE status='verified'",[],|r|r.get::<_,String>(0))?,"run");
        assert_eq!(fs::read(&path)?, before);
        drop(old);
        let changed = Connection::open(&path)?;
        changed.execute_batch("DROP TABLE workspace_bindings;")?;
        let rejected = tempfile::tempdir()?;
        fs::set_permissions(rejected.path(), fs::Permissions::from_mode(0o700))?;
        assert!(build(rejected.path(), |db| copy_v10(&changed, db)).is_err());
        assert_eq!(fs::read_dir(rejected.path())?.count(), 0);
        Ok(())
    }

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
