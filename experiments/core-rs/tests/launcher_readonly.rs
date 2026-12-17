//! Exact commands forwarded by the checkout-only Rust launcher.
use std::{
    fs::{self, DirBuilder, OpenOptions},
    os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt},
    path::PathBuf,
    process::Command,
};

use rusqlite::Connection;
use serde_json::{Value, json};

type Error = Box<dyn std::error::Error>;

struct RegistryParent(PathBuf);

impl Drop for RegistryParent {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn launcher_version_preserves_the_core_identifier() -> Result<(), Error> {
    let output = Command::new(env!("CARGO_BIN_EXE_mcp-lab-core-spike"))
        .env_clear()
        .arg("--version")
        .output()?;
    assert!(output.status.success(), "{output:?}");
    assert_eq!(
        output.stdout,
        concat!("mcp-lab-core-spike ", env!("CARGO_PKG_VERSION"), "\n").as_bytes()
    );
    assert!(output.stderr.is_empty(), "{output:?}");
    Ok(())
}

#[test]
fn launcher_workspace_list_uses_the_private_read_only_registry() -> Result<(), Error> {
    let path = PathBuf::from("/tmp").join(format!("mcp-lab-launcher-{}", uuid::Uuid::new_v4()));
    DirBuilder::new().mode(0o700).create(&path)?;
    let parent = RegistryParent(path);
    let registry = parent.0.join("registry");
    DirBuilder::new().mode(0o700).create(&registry)?;
    let lock = parent.0.join("registry.maintenance.lock");
    OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(lock)?;
    let db_path = registry.join("state.sqlite3");
    let checkout = parent.0.join("offline checkout");
    {
        let db = Connection::open(&db_path)?;
        db.execute_batch(
            "PRAGMA user_version=12;
             CREATE TABLE workspaces(id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL,
                                     root_path TEXT NOT NULL, created_at TEXT NOT NULL);",
        )?;
        db.execute(
            "INSERT INTO workspaces VALUES ('42ae213d-1741-4d93-bfed-7368fb6d3143', 'alpha', 'alpha',
                                             ?1, '2026-01-02T00:00:00+00:00')",
            [checkout.to_str().unwrap()],
        )?;
    }
    fs::set_permissions(&db_path, fs::Permissions::from_mode(0o600))?;

    // No writable-fixture database or setup is present. The old operator
    // reader uses the maintenance lock and only the closed state.sqlite3.
    let before = fs::read(&db_path)?;
    let output = Command::new(env!("CARGO_BIN_EXE_mcp-lab-core-spike"))
        .env_clear()
        .env("MCP_LAB_STATE_DIR", &registry)
        .args(["workspace", "list"])
        .output()?;
    assert!(output.status.success(), "{output:?}");
    assert!(output.stderr.is_empty(), "{output:?}");
    assert_eq!(
        serde_json::from_slice::<Value>(&output.stdout)?,
        json!([{"created_at":"2026-01-02T00:00:00+00:00", "id":"42ae213d-1741-4d93-bfed-7368fb6d3143",
                "name":"alpha", "path":checkout}])
    );
    assert_eq!(before, fs::read(&db_path)?);
    let files = fs::read_dir(registry)?
        .map(|entry| entry.map(|entry| entry.file_name()))
        .collect::<Result<Vec<_>, _>>()?;
    assert_eq!(files, ["state.sqlite3"]);
    Ok(())
}
