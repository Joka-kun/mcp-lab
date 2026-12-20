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
        None if create => provision(&root, state.root(), &id, &workspace.prefix, None, None)?,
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
    let prefix = prefix_for(&name);
    Ok(Workspace { prefix, path, name })
}

fn prefix_for(name: &str) -> String {
    let prefix: String = crate::project_name::fold(name)
        .chars()
        .filter(char::is_ascii_alphanumeric)
        .take(16)
        .collect();
    if prefix.starts_with(|c: char| c.is_ascii_alphabetic()) {
        prefix
    } else {
        "workspace".to_string()
    }
}

// The first live mutation provisions only the private external store. The
// maintenance barrier and the same gate used by select_store protect staging
// and publication. Reads never create a directory or coordination file.
pub(super) fn prepare_live_store(root: &Fixture<'_>, id: &str) -> Result<(), Failure> {
    if !root.is_live() {
        return Ok(());
    }
    root.require_writable()?;
    if !is_canonical_uuid(id) {
        return Err(err("use a canonical registered workspace ID"));
    }
    use crate::observer::{live_resolve, operator_directory, private_file};
    let path = root.path();
    let parent = operator_directory(path.parent().ok_or("missing registry parent")?, false)?;
    let name = path
        .file_name()
        .and_then(|v| v.to_str())
        .ok_or("invalid registry")?;
    let barrier = private_file(&parent, &format!("{name}.maintenance.lock"))?;
    barrier.try_lock_shared()?;
    if parent.lexists(&format!("{name}.restore-pending"))?
        || !root
            .root()
            .same_directory(&operator_directory(path, true)?)?
    {
        return Err(err("registry unavailable"));
    }
    let (base, sources) = root.live_source_base().ok_or("missing source scope")?;
    let (_, _, source) = live_resolve(&root.database()?, base, sources, id)?;
    // Existing local stores are selected and validated by the native client.
    // Never create a competing external store or adopt quarantined history.
    if source.lexists(".beads")? || source.lexists(".beads.migrated-recovery")? {
        return Ok(());
    }
    let stores = ensure(root.root(), "beads")?;
    // Existing stores use the normal shared gate; reserve the exclusive gate
    // for first initialization only.
    if stores.lexists(id)? {
        return Ok(());
    }
    let _gate = lock(&stores, &format!("{id}.gate.lock"), true, true)?;
    let (_, _, current) = live_resolve(&root.database()?, base, sources, id)?;
    if !source.same_directory(&current)?
        || current.lexists(".beads")?
        || current.lexists(".beads.migrated-recovery")?
    {
        return Err(err("workspace changed during Beads initialization"));
    }
    if stores.lexists(id)? {
        return Ok(());
    }
    let name: String =
        root.database()?
            .query_row("SELECT name FROM workspaces WHERE id=?1", [id], |row| {
                row.get(0)
            })?;
    let _client = provision(
        root,
        root.root(),
        id,
        &prefix_for(&name),
        None,
        Some(&source),
    )?;
    Ok(())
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
    live_source: Option<&Directory>,
) -> Result<Client<'a>, Failure> {
    if root.is_live() != live_source.is_some() {
        return Err(err("invalid Beads provisioning scope"));
    }
    let parent = ensure(state, "beads")?;
    let marker = format!("beads-{id}.ready");
    if state.lexists(&marker)? {
        return Err(err("conflicting Beads readiness receipt"));
    }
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
    if let Some(expected) = live_source {
        use crate::observer::live_resolve;
        let (base, sources) = root.live_source_base().ok_or("missing source scope")?;
        let (_, _, current) = live_resolve(&root.database()?, base, sources, id)?;
        if !expected.same_directory(&current)?
            || current.lexists(".beads")?
            || current.lexists(".beads.migrated-recovery")?
        {
            return Err(err("workspace changed during Beads initialization"));
        }
    }
    stage.publish(id)?;
    write(state, &marker, MARKER)?;
    Ok(client)
}

#[cfg(test)]
mod live_provision_tests {
    use super::*;
    use crate::fixture::Live;
    use rustix::fs::{Mode, OFlags, open};
    use serde_json::json;
    use std::{fs, os::unix::fs::PermissionsExt};

    #[test]
    fn first_live_create_provisions_only_private_store() -> Result<(), Failure> {
        let Some(binary) = crate::dev_tasks::pinned_bd_binary() else {
            return Ok(());
        };
        let temp = tempfile::tempdir_in("/tmp")?;
        let registry = temp.path().join("registry");
        let projects = temp.path().join("projects");
        let source = projects.join("demo");
        for path in [&registry, &projects, &source, &registry.join("native")] {
            fs::create_dir(path)?;
            fs::set_permissions(path, fs::Permissions::from_mode(0o700))?;
        }
        let native = registry.join("native/bd");
        fs::copy(binary, &native)?;
        fs::set_permissions(&native, fs::Permissions::from_mode(0o500))?;
        let barrier = temp.path().join("registry.maintenance.lock");
        fs::write(&barrier, b"")?;
        fs::set_permissions(&barrier, fs::Permissions::from_mode(0o600))?;
        let id = "11111111-2222-3333-4444-555555555555";
        let db = rusqlite::Connection::open(registry.join("state.sqlite3"))?;
        db.pragma_update(None, "user_version", crate::fixture::SCHEMA)?;
        db.execute_batch(
            "CREATE TABLE workspaces(id TEXT PRIMARY KEY, name TEXT, name_key TEXT, root_path TEXT);
             CREATE TABLE workspace_bindings(workspace_id TEXT PRIMARY KEY, private_specs INTEGER);",
        )?;
        db.execute(
            "INSERT INTO workspaces VALUES (?1, 'Demo', 'demo', ?2)",
            rusqlite::params![id, source.to_str().ok_or("invalid path")?],
        )?;
        drop(db);
        let fixture = |writable| -> Result<Fixture<'static>, Failure> {
            let directory = |path: &std::path::Path| -> Result<Directory, Failure> {
                Ok(Directory::from_fd(open(
                    path,
                    OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
                    Mode::empty(),
                )?))
            };
            Fixture::live(Live {
                registry_path: registry.clone(),
                root: directory(&registry)?,
                writable,
                sources: Some((projects.clone(), directory(&projects)?)),
            })
        };
        let ro = fixture(false)?;
        assert!(prepare_live_store(&ro, id).is_err());
        assert!(!registry.join("beads").exists());
        assert!(super::super::native::ready(&ro, id).is_err());
        assert!(!registry.join("beads").exists());
        drop(ro);
        let rw = fixture(true)?;
        let args = || {
            Map::from_iter([
                ("workspace_id".into(), json!(id)),
                ("title".into(), json!("Qualification task")),
                (
                    "description".into(),
                    json!("Disposable live provisioning test"),
                ),
                ("idempotency_key".into(), json!("qualification-1234567")),
            ])
        };
        let first = super::super::dev_task_create(&rw, args())?;
        assert_eq!(first.structured["created"], true);
        let again = super::super::dev_task_create(&rw, args())?;
        assert_eq!(again.structured["created"], false);
        assert!(
            registry
                .join("beads")
                .join(id)
                .join("embeddeddolt")
                .is_dir()
        );
        assert!(!source.join(".beads").exists());
        assert!(registry.join(format!("beads-{id}.ready")).is_file());
        assert_eq!(
            super::super::native::ready(&rw, id)?.structured["result"]
                .as_array()
                .unwrap()
                .len(),
            1
        );
        Ok(())
    }
}
