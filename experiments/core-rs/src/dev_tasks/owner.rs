//! Single native owner for a closed disposable registry. Never opens an
//! operational DB or mounts a source checkout inside the native sandbox.
mod backup;
pub(super) mod files;
mod tasks;

use super::{
    Store, err,
    native::{self, Access, Client},
    workspace_id,
};
use crate::{
    Failure, Payload,
    fixture::{Directory, Fixture, checked_path, is_canonical_uuid},
    inventory,
};
use files::{Stage, ensure, lock, private, validate_tree, write};
use rusqlite::Connection;
use rustix::fs::{self, Mode, OFlags};
use serde_json::{Map, Value};
use std::{io::Write, path::Path};

const MARKER: &[u8] = b"mcp-lab-beads-store-v1";
const ACTIVE: &str = "state";
type Args = Map<String, Value>;

pub(crate) fn supports(name: &str) -> bool {
    matches!(
        name,
        "workspace_list"
            | "project_list"
            | "lab_backup"
            | "dev_session_open"
            | "dev_tasks"
            | "dev_task_search"
            | "dev_task_create"
            | "dev_task_update"
            | "dev_task_dependency"
            | "dev_task_complete"
            | "dev_context"
    )
}

pub(crate) fn call(path: &Path, name: &str, args: Args, actor: &str) -> Result<Payload, Failure> {
    let root = Fixture::open_disposable(path, false)?;
    // The operator pre-creates this inode. It is not part of any generation.
    let is_backup = name == "lab_backup";
    let _barrier = lock(root.root(), "state.maintenance.lock", is_backup, false)?;
    if root.root().lexists("state.restore-pending")? {
        return Err(err("restore pending; operator recovery required"));
    }
    if is_backup {
        return backup::call(&root, &args);
    }
    let active = path.join(ACTIVE);
    let state = Fixture::open(&active, true)?;
    if state.root().lexists("state.sqlite3")?
        || state.root().lexists("workspace-snapshot.sqlite3")?
        || !private(root.root(), ACTIVE)?.same_directory(state.root())?
    {
        return Err("workspace state changed".into());
    }
    let db = state.database()?;
    db.execute_batch("BEGIN DEFERRED")?;
    match name {
        "workspace_list" if args.is_empty() => return Payload::rows(inventory::workspaces(&db)?),
        "project_list" if args.is_empty() => return Payload::rows(inventory::projects(&db)?),
        _ => (),
    }
    let id = workspace_id(&args)?;
    let workspace = workspace(&root, &db, &id)?;
    // Validate before allocating even a workspace lock. A read cannot race
    // first initialization: it fails until the exclusive creator releases.
    let request = tasks::Request::parse(name, &args)?;
    let create = matches!(request, tasks::Request::Create { .. });
    let _guard = lock(
        state.root(),
        &format!("beads-{id}.lock"),
        request.mutates(),
        create,
    )
    .map_err(|_| err("native store missing, unsafe or busy; retry after initialization"))?;
    let client = match existing(&root, state.root(), &id)? {
        Some(client) => client,
        None if create => provision(&root, state.root(), &id, &workspace.prefix, None)?,
        None => return Err(err("the workspace has no initialized Beads store")),
    };
    request.perform(&client, &db, &id, actor)
}

struct Workspace {
    path: String,
    name: String,
    prefix: String,
}

fn workspace(root: &Fixture<'_>, db: &Connection, id: &str) -> Result<Workspace, Failure> {
    if !is_canonical_uuid(id) {
        return Err(err("use a canonical registered workspace ID"));
    }
    let selected = inventory::workspace_by_id_or_name(db, id)?
        .filter(|ws| ws.id == id)
        .ok_or_else(|| err("unregistered workspace"))?;
    let path = checked_path(selected.path)?;
    let relative = Path::new(&path).strip_prefix(root.path().join("workspaces"))?;
    if relative.as_os_str().is_empty() {
        return Err("missing workspace root".into());
    }
    let project = root
        .root()
        .closed_subdir(Path::new("workspaces").join(relative).as_path())?;
    if project.lexists(".beads")? || project.lexists(".beads.migrated-recovery")? {
        return Err(err(
            "local or quarantined Beads history; refusing an external store",
        ));
    }
    let name: String = db.query_row("SELECT name FROM workspaces WHERE id=?1", [id], |row| {
        row.get(0)
    })?;
    let prefix: String = crate::project_name::fold(&name)
        .chars()
        .filter(char::is_ascii_alphanumeric)
        .take(16)
        .collect();
    let prefix = if prefix.starts_with(|c: char| c.is_ascii_alphabetic()) {
        prefix
    } else {
        "workspace".to_string()
    };
    Ok(Workspace { prefix, path, name })
}

fn validate_store(store: &Directory) -> Result<String, Failure> {
    validate_tree(store)?;
    if store.lexists("issues.json")? {
        return Err(err("competing task ledger"));
    }
    let prefix = Store::read_prefix(store)?;
    let metadata = crate::parse_unique_json(&store.read_file("metadata.json", 65536)?)
        .map_err(|_| err("invalid embedded Beads store metadata"))?;
    if metadata["backend"] != "dolt"
        || metadata["dolt_mode"] != "embedded"
        || metadata["dolt_database"] != prefix
    {
        return Err(err("invalid embedded Beads store"));
    }
    store.subdir("embeddeddolt")?.subdir(&prefix)?;
    Ok(prefix)
}

#[cfg(test)]
#[test]
fn store_metadata_rejects_duplicate_keys() -> Result<(), Failure> {
    use std::{fs, os::unix::fs::PermissionsExt};
    let temp = tempfile::tempdir_in("/tmp")?;
    let path = temp.path();
    for dir in [
        path.to_path_buf(),
        path.join("embeddeddolt"),
        path.join("embeddeddolt/mcp"),
    ] {
        fs::create_dir_all(&dir)?;
        fs::set_permissions(&dir, fs::Permissions::from_mode(0o700))?;
    }
    let config = path.join("config.yaml");
    fs::write(&config, b"issue-prefix: mcp\n")?;
    fs::set_permissions(config, fs::Permissions::from_mode(0o600))?;
    let metadata = path.join("metadata.json");
    let valid = r#"{"backend":"dolt","dolt_mode":"embedded","dolt_database":"mcp"}"#;
    fs::write(&metadata, valid)?;
    fs::set_permissions(&metadata, fs::Permissions::from_mode(0o600))?;
    let fixture = Fixture::open(path, false)?;
    assert_eq!(validate_store(fixture.root())?, "mcp");
    for raw in [
        r#"{"backend":"other","backend":"dolt","dolt_mode":"embedded","dolt_database":"mcp"}"#,
        r#"{"backend":"dolt","dolt_mode":"server","dolt_mode":"embedded","dolt_database":"mcp"}"#,
        r#"{"backend":"dolt","dolt_mode":"embedded","dolt_database":"other","dolt_database":"mcp"}"#,
        r#"{"backend":"dolt","dolt_mode":"embedded","dolt_database":"mcp","extra":{"x":1,"x":2}}"#,
    ] {
        fs::write(&metadata, raw)?;
        assert!(validate_store(fixture.root()).is_err(), "{raw}");
        assert_eq!(fs::read_to_string(&metadata)?, raw);
    }
    Ok(())
}

fn existing<'a>(
    root: &'a Fixture<'a>,
    state: &Directory,
    id: &str,
) -> Result<Option<Client<'a>>, Failure> {
    let name = format!("beads-{id}.ready");
    let ready = state.optional_private_file(&name, MARKER.len() as u64)?;
    if ready.is_some() && fs::fstat(state.entry_fd(&name)?)?.st_mode & 0o7777 != 0o600 {
        return Err(err("invalid readiness marker permissions"));
    }
    let store = if state.lexists("beads")? {
        let parent = private(state, "beads")?;
        parent
            .lexists(id)?
            .then(|| private(&parent, id))
            .transpose()?
    } else {
        None
    };
    match (store, ready.as_deref()) {
        (None, None) => Ok(None),
        (Some(store), Some(marker)) if marker == MARKER => {
            validate_store(&store)?;
            Ok(Some(Client {
                root,
                store,
                _guards: None,
            }))
        }
        _ => Err(err(
            "incomplete or inconsistent Beads store; recover it before retrying",
        )),
    }
}

fn remote(id: &str) -> String {
    format!("/tmp/export/{id}")
}

fn provision<'a>(
    root: &'a Fixture<'a>,
    state: &Directory,
    id: &str,
    prefix: &str,
    restore: Option<&Directory>,
) -> Result<Client<'a>, Failure> {
    let parent = ensure(state, "beads")?;
    let mut stage = Stage::new(&parent, ".init-")?;
    let client = Client {
        _guards: None,
        root,
        store: private(&parent, &stage.name)?,
    };
    let init = client.run(
        &[
            "init",
            "--quiet",
            "--stealth",
            "--skip-agents",
            "--skip-hooks",
            "--non-interactive",
            "--init-if-missing",
            "--prefix",
            prefix,
        ],
        Access::Write,
    )?;
    if init.returncode != 0 {
        return Err(err(format!(
            "native Beads initialization failed: {}",
            init.stderr.trim()
        )));
    }
    // 1.4.0 does not persist --prefix in config.yaml. Only touch this freshly
    // initialized, unpublished store. Do not repair or adopt ambiguous state.
    validate_tree(&client.store)?;
    let config = String::from_utf8(client.store.read_file("config.yaml", 16_384)?)?;
    if !config
        .lines()
        .any(|line| line.trim_start().starts_with("issue-prefix:"))
    {
        let mut file = std::fs::File::from(fs::openat(
            client.store.fd(),
            "config.yaml",
            OFlags::APPEND | OFlags::WRONLY | OFlags::CLOEXEC | OFlags::NOFOLLOW,
            Mode::empty(),
        )?);
        writeln!(file, "\nissue-prefix: \"{prefix}\"")?;
        file.sync_all()?;
    }
    let path = remote(id);
    let (result, key) = if let Some(source) = restore {
        (
            client.run(
                &["backup", "restore", &path, "--force", "--json"],
                Access::Restore(source, id),
            )?,
            "restored",
        )
    } else {
        // This is a fixed sandbox-local destination for a NEW store only.
        // Sync binds a fresh export there; never rewrite an existing remote.
        (
            client.run(&["backup", "init", &path, "--json"], Access::Write)?,
            "initialized",
        )
    };
    if result.returncode != 0
        || native::decode_native_object(&result.stdout)?[key] != true
        || validate_store(&client.store)? != prefix
    {
        return Err(err("native Beads did not confirm the requested store"));
    }
    client.read(&["ready", "--limit", "1", "--json"])?;
    files::sync_tree(&client.store)?;
    stage.publish(id)?;
    write(state, &format!("beads-{id}.ready"), MARKER)?;
    Ok(client)
}
