//! Python schema-1 bundles for an operator-owned, offline v10 rehearsal.
//! Never copy an embedded Dolt store or run restore against the active store.
use super::{
    ACTIVE, Access, Args, Client, Connection, Directory, Failure, Fixture, Payload, Stage, Value,
    Workspace, ensure, err, existing,
    files::{copy, copy_file, inventory, mkdir, names, size, space, sync_tree},
    is_canonical_uuid, lock, private, provision, remote, tasks, validate_store, validate_tree,
    workspace, write,
};
use crate::fixture::{SCHEMA, WRITABLE_DATABASE};
use rusqlite::OpenFlags;
use rustix::fs::{self, AtFlags};
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet},
    io::Read,
    os::fd::AsRawFd,
    path::Path,
};
use uuid::Uuid;

const BACKUPS: &str = "backups";
const MANIFEST: &str = "manifest.json";
const DB: &str = "state.sqlite3";
const CBM: &str = "codebase-memory";
const INTENT: &str = "state.restore-pending";
const LIMIT: u64 = 1024 * 1024;
type Registry = BTreeMap<String, Workspace>;

pub(super) fn call(root: &Fixture<'_>, args: &Args) -> Result<Payload, Failure> {
    if args
        .keys()
        .any(|k| !matches!(k.as_str(), "action" | "reference" | "confirmed"))
    {
        return Err(err("undeclared backup argument"));
    }
    let action = tasks::required(args, "action")?;
    let reference = tasks::optional(args, "reference")?;
    let confirmed = match args.get("confirmed") {
        Some(Value::Bool(b)) => *b,
        None => false,
        _ => return Err(err("confirmation must be a boolean")),
    };
    if action == "create" && reference.is_none() {
        return create(root);
    }
    if action == "list" && reference.is_none() {
        return Payload::object(json!({"backups":list(root)?}));
    }
    if action == "restore" && (!confirmed || reference.is_none()) {
        return Err(err(
            "restore requires a selected backup and explicit confirmation",
        ));
    }
    if !matches!(action, "verify" | "restore") {
        return Err(err("invalid backup action or reference"));
    }
    let id = match reference {
        Some(value) => resolve(root, value)?,
        None => list(root)?
            .first()
            .and_then(|row| row["id"].as_str())
            .ok_or_else(|| err("no backups found"))?
            .to_owned(),
    };
    let bundle = private(&private(root.root(), BACKUPS)?, &id)?;
    let manifest = verify(root, &bundle)?;
    if action == "verify" {
        return Payload::object(manifest);
    }
    restore(root, &id, &bundle, &manifest)
}

fn valid_id(id: &str) -> bool {
    let Some((stamp, suffix)) = id.strip_prefix("backup-").and_then(|v| v.split_once('-')) else {
        return false;
    };
    stamp.len() == 16
        && stamp.bytes().all(|b| b.is_ascii_digit())
        && suffix.len() == 32
        && suffix
            .bytes()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
}

fn resolve(root: &Fixture<'_>, value: &str) -> Result<String, Failure> {
    let id = Path::new(value)
        .file_name()
        .and_then(|s| s.to_str())
        .ok_or("invalid backup ID")?;
    if !valid_id(id) || (value != id && root.path().join(BACKUPS).join(id).as_os_str() != value) {
        return Err(err("select an exact backup ID or its path in this fixture"));
    }
    Ok(id.to_owned())
}

fn receipt(root: &Fixture<'_>, bundle: &Directory) -> Result<Value, Failure> {
    let raw = bundle
        .optional_private_file(MANIFEST, LIMIT)?
        .ok_or("missing manifest")?;
    let data = crate::parse_unique_json(&raw).map_err(|_| err("invalid backup manifest JSON"))?;
    if data["schema"] != 1
        || data["owner_version"] != 1
        || data["state_dir"] != json!(root.path().join(ACTIVE))
        || !data["created_at"].is_string()
        || !data["files"].is_object()
    {
        return Err(err("unsupported or cross-root backup"));
    }
    Ok(data)
}

fn list(root: &Fixture<'_>) -> Result<Vec<Value>, Failure> {
    if !root.root().lexists(BACKUPS)? {
        return Ok(vec![]);
    }
    let parent = private(root.root(), BACKUPS)?;
    let mut result = Vec::new();
    for id in names(&parent)?.into_iter().rev().filter(|id| valid_id(id)) {
        let Ok(data) = private(&parent, &id).and_then(|dir| receipt(root, &dir)) else {
            continue;
        };
        result.push(json!({"id":id,"path":root.path().join(BACKUPS).join(&id),
            "created_at":data["created_at"],"state_dir":data["state_dir"],
            "file_count":data["files"].as_object().map_or(0,Args::len),
            "beads_stores":data["beads_stores"].as_object().map_or(0,Args::len),
            "beads_export_skipped":data["beads_export_skipped"].as_array().map_or(0,Vec::len)}));
    }
    Ok(result)
}

fn registry(root: &Fixture<'_>, db: &Connection) -> Result<Registry, Failure> {
    if db.pragma_query_value(None, "user_version", |row| row.get::<_, i32>(0))? != SCHEMA
        || db.query_row("PRAGMA quick_check", [], |row| row.get::<_, String>(0))? != "ok"
        || db.query_row(
            "SELECT EXISTS(SELECT 1 FROM pragma_foreign_key_check)
         OR EXISTS(SELECT 1 FROM workspace_bindings WHERE private_specs=1)
         OR EXISTS(SELECT 1 FROM workflow_runs WHERE status IN ('queued','running'))",
            [],
            |r| r.get::<_, bool>(0),
        )?
    {
        return Err(err("unsupported, active or invalid registry"));
    }
    let mut workspaces = BTreeMap::new();
    let mut statement = db.prepare("SELECT id FROM workspaces ORDER BY id LIMIT 129")?;
    for row in statement.query_map([], |r| r.get::<_, String>(0))? {
        let id = row?;
        let ws = workspace(root, db, &id)?;
        workspaces.insert(id, ws);
        if workspaces.len() > 128 {
            return Err(err("too many fixture workspaces"));
        }
    }
    Ok(workspaces)
}

fn check_active(
    root: &Fixture<'_>,
    state: &Fixture<'_>,
    db: &Connection,
) -> Result<Registry, Failure> {
    if !private(root.root(), ACTIVE)?.same_directory(state.root())? {
        return Err("state changed".into());
    }
    let workspaces = registry(root, db)?;
    let mut allowed: BTreeSet<_> = [WRITABLE_DATABASE, CBM, "beads", "runs"]
        .map(String::from)
        .into();
    for id in workspaces.keys() {
        allowed.insert(format!("beads-{id}.lock"));
        allowed.insert(format!("beads-{id}.ready"));
    }
    // Never silently omit a private OpenSpec store, migration receipt, sidecar
    // or an unregistered native store from the reversible generation.
    if names(state.root())?.iter().any(|n| !allowed.contains(n))
        || (state.root().lexists("beads")?
            && names(&private(state.root(), "beads")?)?.iter().any(|n| {
                !workspaces.contains_key(n)
                    && !workspaces.keys().any(|id| *n == format!("{id}.gate.lock"))
            }))
    {
        return Err(err(
            "unsupported state layout; preserve private stores and migrations",
        ));
    }
    validate_tree(state.root())?;
    Ok(workspaces)
}

// Do not accept a successful native restore of a different (but internally
// consistent) store. Retain only the digest of the pinned all-status view.
fn task_digest(client: &Client<'_>) -> Result<String, Failure> {
    let mut rows = client.read(&["list", "--all", "--json", "--flat", "--limit", "0"])?;
    task_rows_digest(&mut rows)
}

fn task_rows_digest(rows: &mut [Value]) -> Result<String, Failure> {
    rows.sort_unstable_by(|a, b| a["id"].as_str().cmp(&b["id"].as_str()));
    // Hash the same compact JSON bytes without materializing another full
    // copy of the native Beads result. The backup schema stays unchanged.
    struct HashWriter(Sha256);
    impl std::io::Write for HashWriter {
        fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
            self.0.update(bytes);
            Ok(bytes.len())
        }

        fn flush(&mut self) -> std::io::Result<()> {
            Ok(())
        }
    }

    let mut digest = HashWriter(Sha256::new());
    {
        use std::io::Write;
        let mut output = std::io::BufWriter::with_capacity(8192, &mut digest);
        serde_json::to_writer(&mut output, rows)?;
        output.flush()?;
    }
    Ok(crate::lower_hex(&digest.0.finalize()))
}

fn check_remote(client: &Client<'_>, id: &str) -> Result<(), Failure> {
    let result = client.run(&["backup", "status", "--json"], Access::Read)?;
    if result.returncode != 0
        || super::native::decode_native_object(&result.stdout)?["dolt"]["backup_url"]
            != format!("file://{}", remote(id))
    {
        return Err(err(
            "unexpected native backup remote; never rewrite an existing store",
        ));
    }
    Ok(())
}

fn create(root: &Fixture<'_>) -> Result<Payload, Failure> {
    let active = root.path().join(ACTIVE);
    let state = Fixture::open(&active, true)?;
    let db = state.database()?;
    db.execute_batch("BEGIN DEFERRED")?;
    let workspaces = check_active(root, &state, &db)?;
    space(root.root(), size(state.root())?)?;
    let parent = ensure(root.root(), BACKUPS)?;
    let mut stage = Stage::new(&parent, ".creating-")?;
    let bundle = &stage.dir;
    let content = mkdir(bundle, "state")?;
    write(&content, DB, &[])?;
    db.backup(
        c"main",
        format!("/proc/self/fd/{}/{DB}", content.fd().as_raw_fd()),
        None::<fn(_)>,
    )?;
    if state.root().lexists("runs")? {
        copy(
            &private(state.root(), "runs")?,
            &mkdir(&content, "runs")?,
            false,
        )?;
    }
    let stamp = jiff::Timestamp::now();
    let mut manifest = json!({"schema":1,"owner_version":1,"state_dir":active,
        "created_at":stamp.to_string(),"files":inventory(&content)?});
    if state.root().lexists(CBM)? {
        let cbm = mkdir(bundle, CBM)?;
        copy(&private(state.root(), CBM)?, &cbm, true)?;
        manifest["codebase_memory_files"] = inventory(&cbm)?;
    }
    let mut stores = Args::new();
    let mut task_digests = Args::new();
    let mut prefixes = Args::new();
    let mut skipped = Vec::new();
    for (id, ws) in workspaces {
        let Some(client) = existing(root, state.root(), &id)? else {
            skipped.push(json!({"id":id,"name":ws.name,"store":active.join("beads").join(&id)}));
            continue;
        };
        let _guard = lock(state.root(), &format!("beads-{id}.lock"), true, false)?;
        check_remote(&client, &id)?;
        let export = mkdir(&ensure(bundle, "beads")?, &id)?;
        let result = client.run(&["backup", "sync", "--json"], Access::Export(&export, &id))?;
        if result.returncode != 0
            || super::native::decode_native_object(&result.stdout)?["synced"] != true
            || names(&export)?.is_empty()
        {
            return Err(err("native Beads did not confirm backup sync"));
        }
        stores.insert(
            id.clone(),
            json!({"id":id,"path":ws.path,"backup_uri":format!("file://{}",remote(&id))}),
        );
        task_digests.insert(id.clone(), json!(task_digest(&client)?));
        prefixes.insert(id, json!(validate_store(&client.store)?));
    }
    if !stores.is_empty() {
        manifest["beads_files"] = inventory(&private(bundle, "beads")?)?;
        manifest["beads_stores"] = Value::Object(stores);
        manifest["owner_prefixes"] = Value::Object(prefixes);
        manifest["owner_task_digests"] = Value::Object(task_digests);
    }
    manifest["beads_export_skipped"] = Value::Array(skipped);
    write(bundle, MANIFEST, &serde_json::to_vec(&manifest)?)?;
    verify(root, bundle)?;
    sync_tree(bundle)?;
    let id = format!(
        "backup-{:016}-{}",
        stamp.as_microsecond(),
        Uuid::new_v4().simple()
    );
    stage.publish(&id)?;
    Payload::object(json!({"id":id,"path":root.path().join(BACKUPS).join(&id)}))
}

fn backup_registry(root: &Fixture<'_>, content: &Directory) -> Result<Registry, Failure> {
    if names(content)?
        .iter()
        .any(|k| !matches!(k.as_str(), DB | "runs"))
    {
        return Err(err("unsupported registry backup entry"));
    }
    let mut header = [0u8; 20];
    content.open_file(DB, 8 << 20)?.read_exact(&mut header)?;
    if &header[..16] != b"SQLite format 3\0" || header[18..] != [1, 1] {
        return Err(err("expected a closed rollback-journal registry"));
    }
    let db = Connection::open_with_flags(
        format!(
            "file:/proc/self/fd/{}/{DB}?mode=ro&immutable=1",
            content.fd().as_raw_fd()
        ),
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_URI,
    )?;
    db.execute_batch("PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY")?;
    registry(root, &db)
}

fn verify(root: &Fixture<'_>, bundle: &Directory) -> Result<Value, Failure> {
    let data = receipt(root, bundle)?;
    validate_tree(bundle)?;
    if size(bundle)? > 512 << 20 {
        return Err("bundle too large".into());
    }
    if names(bundle)?
        .iter()
        .any(|n| !matches!(n.as_str(), MANIFEST | "state" | "beads" | CBM))
    {
        return Err(err("unexpected bundle entry"));
    }
    let content = private(bundle, "state")?;
    if inventory(&content)? != data["files"] {
        return Err(err("registry backup checksums do not match"));
    }
    let mut registry = backup_registry(root, &content)?;
    for (name, key) in [(CBM, "codebase_memory_files"), ("beads", "beads_files")] {
        if data.get(key).is_some() != bundle.lexists(name)?
            || (bundle.lexists(name)? && inventory(&private(bundle, name)?)? != data[key])
        {
            return Err(err("component backup checksums do not match"));
        }
    }
    if let Some(stores) = data.get("beads_stores") {
        let stores = stores.as_object().ok_or("invalid stores")?;
        let prefixes = data["owner_prefixes"]
            .as_object()
            .ok_or("missing prefixes")?;
        let digests = data["owner_task_digests"]
            .as_object()
            .ok_or("missing native task digests")?;
        let exports = private(bundle, "beads")?;
        if stores.is_empty()
            || stores.len() != names(&exports)?.len()
            || stores.len() != prefixes.len()
            || stores.len() != digests.len()
        {
            return Err(err("native export does not match the manifest"));
        }
        for (id, entry) in stores {
            let ws = registry.remove(id).ok_or("unknown workspace")?;
            let prefix = prefixes
                .get(id)
                .and_then(Value::as_str)
                .ok_or("invalid prefix")?;
            if digests.get(id).and_then(Value::as_str).is_none_or(|s| {
                s.len() != 64
                    || !s
                        .bytes()
                        .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
            }) || !is_canonical_uuid(id)
                || prefix.is_empty()
                || prefix.len() > 31
                || !prefix.starts_with(|c: char| c.is_ascii_lowercase())
                || !prefix
                    .bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
                || entry
                    != &json!({"id":id,"path":ws.path,"backup_uri":format!("file://{}",remote(id))})
                || names(&private(&exports, id)?)?.is_empty()
            {
                return Err(err("invalid native export binding"));
            }
        }
    } else if bundle.lexists("beads")?
        || data.get("owner_prefixes").is_some()
        || data.get("owner_task_digests").is_some()
    {
        return Err(err("unexpected native export"));
    }
    for entry in data["beads_export_skipped"]
        .as_array()
        .ok_or("missing skipped list")?
    {
        let id = entry["id"].as_str().ok_or("missing skipped ID")?;
        let ws = registry.remove(id).ok_or("invalid skipped workspace")?;
        if entry["name"] != ws.name
            || entry["store"] != json!(root.path().join(ACTIVE).join("beads").join(id))
        {
            return Err(err("invalid skipped workspace"));
        }
    }
    if !registry.is_empty() {
        return Err(err("missing native export coverage"));
    }
    Ok(data)
}

fn restore(
    root: &Fixture<'_>,
    id: &str,
    bundle: &Directory,
    data: &Value,
) -> Result<Payload, Failure> {
    let path = root.path().join(ACTIVE);
    let active = Fixture::open(&path, true)?;
    let mut locks = Vec::new();
    let registry = {
        let db = active.database()?;
        check_active(root, &active, &db)?
    };
    for key in registry.keys() {
        if existing(root, active.root(), key)?.is_some() {
            if data["beads_stores"].get(key).is_none() {
                return Err(err("backup omits a current native store"));
            }
            locks.push(lock(
                active.root(),
                &format!("beads-{key}.lock"),
                true,
                false,
            )?);
        }
    }
    space(root.root(), size(bundle)?.saturating_mul(2))?;
    let mut stage = Stage::new(root.root(), "pre-restore-")?;
    let staged = &stage.dir;
    let content = private(bundle, "state")?;
    copy_file(&content, DB, staged, DB)?;
    if content.lexists("runs")? {
        copy(&private(&content, "runs")?, &mkdir(staged, "runs")?, false)?;
    }
    if inventory(staged)? != data["files"] {
        return Err(err("registry changed during restore"));
    }
    backup_registry(root, staged)?;
    fs::renameat_with(
        staged.fd(),
        DB,
        staged.fd(),
        WRITABLE_DATABASE,
        fs::RenameFlags::NOREPLACE,
    )?;
    if bundle.lexists(CBM)? {
        let cbm = mkdir(staged, CBM)?;
        copy(&private(bundle, CBM)?, &cbm, false)?;
        if inventory(&cbm)? != data["codebase_memory_files"] {
            return Err(err("Codebase Memory changed during restore"));
        }
    }
    if let Some(stores) = data["beads_stores"].as_object() {
        let exports = Stage::new(root.root(), ".restore-exports-")?;
        copy(&private(bundle, "beads")?, &exports.dir, false)?;
        if inventory(&exports.dir)? != data["beads_files"] {
            return Err(err("Beads export changed during restore"));
        }
        for (key, entry) in stores {
            if registry.get(key).is_none_or(|ws| entry["path"] != ws.path) {
                return Err(err(
                    "native restore must match the original registered workspace",
                ));
            }
            let _guard = lock(staged, &format!("beads-{key}.lock"), true, true)?;
            let source = private(&exports.dir, key)?;
            let prefix = data["owner_prefixes"][key]
                .as_str()
                .ok_or("missing native prefix")?;
            let restored = provision(root, staged, key, prefix, Some(&source), None)?;
            check_remote(&restored, key)?;
            if data["owner_task_digests"][key] != task_digest(&restored)? {
                return Err(err(
                    "restored native task content does not match the backup",
                ));
            }
        }
    }
    let candidate_path = root.path().join(&stage.name);
    let candidate = Fixture::open(&candidate_path, true)?;
    registry_check(root, &candidate)?;
    validate_tree(staged)?;
    sync_tree(staged)?;
    if !private(root.root(), ACTIVE)?.same_directory(active.root())?
        || !private(root.root(), &stage.name)?.same_directory(staged)?
    {
        return Err(err("generation moved during restore"));
    }
    let result = Payload::object(
        json!({"id":id,"path":path,"previous_state":root.path().join(&stage.name)}),
    )?;
    let intent = json!({"schema":1,"registry":path,"backup":root.path().join(BACKUPS).join(id),
        "exchange":stage.name});
    write(root.root(), INTENT, &serde_json::to_vec(&intent)?)?;
    commit(root.root(), &mut stage, || {
        fs::fsync(root.root().fd()).map_err(Into::into)
    })?;
    Ok(result)
}

fn registry_check(root: &Fixture<'_>, state: &Fixture<'_>) -> Result<(), Failure> {
    let db = state.database()?;
    for id in registry(root, &db)?.keys() {
        existing(root, state.root(), id)?;
    }
    Ok(())
}

fn commit(
    parent: &Directory,
    stage: &mut Stage<'_>,
    sync: impl FnOnce() -> Result<(), Failure>,
) -> Result<(), Failure> {
    let finish = || -> Result<(), Failure> {
        fs::unlinkat(parent.fd(), INTENT, AtFlags::empty())?;
        fs::fsync(parent.fd())?;
        Ok(())
    };
    // A single Linux EXCHANGE selects registry, runs, Beads and CBM together.
    // On ambiguous errors leave the durable fence in place, never discard the
    // previous generation or attempt a copy-over fallback.
    if let Err(error) = stage.exchange(ACTIVE) {
        if private(parent, &stage.name)?.same_directory(&stage.dir)? {
            finish()?;
        }
        return Err(error);
    }
    if let Err(error) = sync() {
        stage.exchange(ACTIVE)?;
        fs::fsync(parent.fd())?;
        finish()?;
        return Err(error);
    }
    finish()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        fs::DirBuilder,
        os::unix::fs::{DirBuilderExt, PermissionsExt},
    };

    #[test]
    fn backup_receipt_rejects_duplicate_keys_without_modifying_bundle() -> Result<(), Failure> {
        let temp = tempfile::Builder::new()
            .permissions(std::fs::Permissions::from_mode(0o700))
            .tempdir_in("/tmp")?;
        let root = Fixture::open(temp.path(), false)?;
        let parent = mkdir(root.root(), BACKUPS)?;
        let id = "backup-1234567890123456-0123456789abcdef0123456789abcdef";
        let bundle = mkdir(&parent, id)?;
        let state_dir = serde_json::to_string(&root.path().join(ACTIVE))?;
        let valid = format!(
            r#"{{"schema":1,"owner_version":1,"state_dir":{state_dir},"created_at":"2026-01-01","files":{{}}}}"#
        );
        write(&bundle, MANIFEST, valid.as_bytes())?;
        assert_eq!(receipt(&root, &bundle)?["schema"], 1);
        assert_eq!(list(&root)?.len(), 1);
        for raw in [
            valid.replacen(r#""schema":1"#, r#""schema":2,"schema":1"#, 1),
            valid.replacen(
                r#""owner_version":1"#,
                r#""owner_version":9,"owner_version":1"#,
                1,
            ),
            valid.replacen(
                r#""files":{}"#,
                r#""files":{"state.sqlite3":"wrong"},"files":{}"#,
                1,
            ),
            valid.replacen(
                r#""files":{}"#,
                r#""files":{"state.sqlite3":{"sha256":"wrong","sha256":"right"}}"#,
                1,
            ),
        ] {
            std::fs::write(temp.path().join(BACKUPS).join(id).join(MANIFEST), &raw)?;
            assert!(receipt(&root, &bundle).is_err(), "{raw}");
            assert!(list(&root)?.is_empty(), "{raw}");
            assert_eq!(bundle.read_file(MANIFEST, LIMIT)?, raw.as_bytes());
        }
        Ok(())
    }

    #[test]
    fn streaming_task_digest_preserves_existing_backup_hash() -> Result<(), Failure> {
        for mut rows in [
            vec![],
            vec![
                json!({"id":"b","text":"line\nЯ🙂","nested":{"x":true}}),
                json!({"id":"a","text":"\u{0001}","number":1.0}),
            ],
            vec![json!({"id":"a","description":"é\n".repeat(65536)})],
        ] {
            let actual = task_rows_digest(&mut rows)?;
            assert_eq!(
                actual,
                crate::dev_tasks::digest(&serde_json::to_string(&rows)?)
            );
            assert!(
                rows.windows(2)
                    .all(|pair| pair[0]["id"].as_str() <= pair[1]["id"].as_str())
            );
        }
        Ok(())
    }

    #[test]
    fn failed_commit_sync_exchanges_the_original_generation_back() {
        let path = std::env::temp_dir().join(format!("owner-exchange-{}", Uuid::new_v4()));
        DirBuilder::new().mode(0o700).create(&path).unwrap();
        {
            let outer = Fixture::open(&path, false).unwrap();
            let root = outer.root();
            let original = mkdir(root, ACTIVE).unwrap();
            write(&original, "value", b"before").unwrap();
            let mut stage = Stage::new(root, "pre-restore-").unwrap();
            write(&stage.dir, "value", b"after").unwrap();
            write(root, INTENT, b"intent").unwrap();
            let result = commit(root, &mut stage, || {
                assert_eq!(private(root, ACTIVE)?.read_file("value", 64)?, b"after");
                assert!(root.lexists(INTENT)?);
                Err("injected post-exchange sync failure".into())
            });
            assert!(result.is_err());
            assert!(
                original
                    .same_directory(&private(root, ACTIVE).unwrap())
                    .unwrap()
            );
            assert_eq!(
                private(root, ACTIVE)
                    .unwrap()
                    .read_file("value", 64)
                    .unwrap(),
                b"before"
            );
            assert!(!root.lexists(INTENT).unwrap());
        }
        std::fs::remove_dir_all(path).unwrap();
    }
}
