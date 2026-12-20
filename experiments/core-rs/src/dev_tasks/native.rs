#![allow(dead_code)]
//! Pinned Beads in an isolated sandbox. Snapshots never receive writable binds.
use super::{PREVIEW_CHARS, digest, task_id_valid};
use crate::{
    Failure, Payload,
    fixture::{Directory, Fixture},
    inventory,
    native_binary::{Pinned, Sealed, system_library},
    native_process::{Output, bounded_utf8},
};
use serde_json::{Map, Value, json};
use std::{
    os::fd::{AsFd, AsRawFd},
    process::Command,
    sync::Mutex,
    time::Duration,
};
use uuid::Uuid;

// Linux/amd64 executable from the 1.4.0 archive in versions/components.lock.json.
const BD: Pinned = Pinned {
    name: "bd",
    size: 162892656,
    sha: "f4c1bb234927f58cb591fe581f27187999fad378a7dca11f114cb27ded5c6d06",
};
static CACHE: Mutex<Option<Sealed>> = Mutex::new(None);
const FIELDS: &[&str] = &[
    "id",
    "title",
    "status",
    "priority",
    "issue_type",
    "assignee",
    "dependency_count",
    "dependent_count",
];
const READY: &[&str] = &["id", "title", "status", "priority", "assignee"];

pub(super) fn registered(root: &Fixture<'_>, id: &str) -> Result<(), Failure> {
    if Uuid::parse_str(id)?.to_string() != id
        || inventory::workspace_by_id_or_name(&root.database()?, id)?.is_none_or(|ws| ws.id != id)
    {
        return Err("unregistered workspace".into());
    }
    Ok(())
}

pub(super) enum Access<'a> {
    Read,
    Write,
    Export(&'a Directory, &'a str),
    Restore(&'a Directory, &'a str),
}

pub(crate) struct Client<'a> {
    pub(super) root: &'a Fixture<'a>,
    pub(super) store: Directory,
    pub(super) _guards: Option<(std::fs::File, std::fs::File)>,
}

fn select_store(
    source: &Directory,
    registry: &Directory,
    id: &str,
) -> Result<(Directory, std::fs::File), Failure> {
    if !source.lexists(".beads")? && !source.lexists(".beads.migrated-recovery")? {
        let parent = registry
            .optional_private_subdir("beads")?
            .ok_or("missing native store")?;
        let gate = crate::observer::private_file(&parent, &format!("{id}.gate.lock"))?;
        gate.try_lock_shared()?;
        let store = parent
            .optional_private_subdir(id)?
            .ok_or("missing external store")?;
        if source.lexists(".beads")? || source.lexists(".beads.migrated-recovery")? {
            return Err("store changed".into());
        }
        return checked_store(store, gate);
    }
    let gate = source.open_file(".beads.gate.lock", 65536)?;
    gate.try_lock_shared()?;
    if source.lexists(".beads.migrated-recovery")?
        || registry
            .optional_subdir("beads")?
            .is_some_and(|parent| parent.lexists(id).unwrap_or(true))
    {
        return Err("competing or quarantined Beads store".into());
    }
    let store = source.subdir(".beads")?;
    checked_store(store, gate)
}
fn checked_store(
    store: Directory,
    gate: std::fs::File,
) -> Result<(Directory, std::fs::File), Failure> {
    store.open_file("config.yaml", 16384)?;
    let metadata = crate::parse_unique_json(&store.read_file("metadata.json", 65536)?)?;
    if metadata["backend"] != "dolt"
        || metadata["dolt_mode"] != "embedded"
        || store.lexists("issues.json")?
    {
        return Err("invalid native workspace store".into());
    }
    store.subdir("embeddeddolt")?;
    Ok((store, gate))
}

fn live_client<'a>(root: &'a Fixture<'a>, id: &str) -> Result<Client<'a>, Failure> {
    use crate::observer::{live_resolve, operator_directory, private_file};
    if !crate::fixture::is_canonical_uuid(id) {
        return Err("invalid workspace".into());
    }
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
        return Err("registry unavailable".into());
    }
    let (base, sources) = root.live_source_base().ok_or("missing source scope")?;
    let (_, _, source) = live_resolve(&root.database()?, base, sources, id)?;
    let (store, gate) = select_store(&source, root.root(), id)?;
    Ok(Client {
        root,
        store,
        _guards: Some((gate, barrier)),
    })
}
impl<'a> Client<'a> {
    fn open(root: &'a Fixture<'a>, id: &str) -> Result<Self, Failure> {
        if root.is_live() {
            return live_client(root, id);
        }
        registered(root, id)?;
        let parent = root
            .root()
            .optional_private_subdir("beads")?
            .ok_or("missing snapshot")?;
        let store = parent
            .optional_private_subdir(id)?
            .ok_or("missing snapshot")?;
        store.open_file("metadata.json", 65536)?;
        store.subdir("embeddeddolt")?;
        Ok(Self {
            root,
            store,
            _guards: None,
        })
    }

    // A registered store may contain separately mounted Dolt directories.
    // Overlayfs cannot reliably use that topology as a lower layer. Stage
    // only the native read inputs under the private registry instead.
    fn read_snapshot(&self) -> Result<super::owner::files::Stage<'_>, Failure> {
        use super::owner::files;
        let dolt = self.store.subdir("embeddeddolt")?;
        let size = files::size(&dolt)?;
        files::space(self.root.root(), size)?;
        let before = files::inventory(&dolt)?;
        let stage = files::Stage::new(self.root.root(), ".native-read-")?;
        files::copy_file(&self.store, "config.yaml", &stage.dir, "config.yaml")?;
        files::copy_file(&self.store, "metadata.json", &stage.dir, "metadata.json")?;
        let dest = files::mkdir(&stage.dir, "embeddeddolt")?;
        files::copy(&dolt, &dest, false)?;
        if files::inventory(&dolt)? != before || files::inventory(&dest)? != before {
            return Err("native store changed while staging a read".into());
        }
        Ok(stage)
    }

    pub(super) fn run(&self, words: &[&str], access: Access<'_>) -> Result<Output, Failure> {
        if self.root.is_live() && matches!(access, Access::Write | Access::Restore(..)) {
            self.root.require_writable()?;
        }
        // Hold the global cache lock only while obtaining an independent
        // read-only descriptor. Never serialize the sandboxed bd processes.
        let bin = {
            let mut state = CACHE.lock().map_err(|_| "Beads binary cache unavailable")?;
            BD.executable(self.root, &mut state)?
        };
        let snapshot = if self.root.is_live() && matches!(access, Access::Read | Access::Export(..))
        {
            Some(self.read_snapshot()?)
        } else {
            None
        };
        let fd = snapshot
            .as_ref()
            .map_or_else(|| self.store.fd(), |s| s.dir.fd());
        // Embedded Dolt opens LOCK for writing even in readonly mode. Only
        // private tmpfs gets writes during reads and exports.
        // Create the network namespace without starting loopback. bwrap's
        // --unshare-net additionally configures lo via NETLINK_ROUTE, which
        // needlessly requires socket access in a disconnected CI runner.
        // Fail closed on either exec or namespace error, never run on host net.
        let mut cmd = Command::new("/usr/bin/unshare");
        cmd.env_clear()
            .current_dir("/")
            .args([
                "--user",
                "--map-current-user",
                "--net",
                "--",
                "/usr/bin/bwrap",
                "--unshare-user",
                "--unshare-ipc",
                "--unshare-pid",
                "--unshare-uts",
                "--unshare-cgroup-try",
                "--die-with-parent",
                "--new-session",
                "--cap-drop",
                "ALL",
                "--clearenv",
                "--proc",
                "/proc",
                "--dev",
                "/dev",
                "--size",
                "67108864",
                "--tmpfs",
                "/tmp",
                "--perms",
                "0555",
                "--file",
            ])
            .arg(bin.as_raw_fd().to_string())
            .arg("/bd");
        let store = format!("/proc/self/fd/{}", fd.as_raw_fd());
        match access {
            Access::Read | Access::Export(..) if snapshot.is_some() => {
                cmd.args(["--bind", &store, "/store"]);
            }
            Access::Read | Access::Export(..) => {
                cmd.args(["--overlay-src", &store, "--tmp-overlay", "/store"]);
            }
            Access::Write | Access::Restore(..) => {
                cmd.args(["--bind", &store, "/store"]);
            }
        }
        let mut pass = vec![bin.as_fd(), fd];
        if let Access::Export(dir, id) | Access::Restore(dir, id) = access {
            if !crate::fixture::is_canonical_uuid(id) {
                return Err("invalid export binding".into());
            }
            // Only a new export directory or a private staged copy, never
            // the published bundle itself.
            let file = dir.fd();
            cmd.arg("--bind")
                .arg(format!("/proc/self/fd/{}", file.as_raw_fd()))
                .arg(format!("/tmp/export/{id}"));
            pass.push(file);
        }
        cmd.args(["--chdir", "/tmp", "--ro-bind"])
            .arg(system_library("ld-linux-x86-64.so.2")?)
            .arg("/lib64/ld-linux-x86-64.so.2")
            .arg("--ro-bind")
            .arg(system_library("libc.so.6")?)
            .arg("/libs/libc.so.6");
        for (k, v) in [
            ("BEADS_DIR", "/store"),
            ("HOME", "/tmp"),
            ("TMPDIR", "/tmp"),
            ("BD_DISABLE_METRICS", "1"),
            ("PATH", "/bin"),
            ("CI", "true"),
            ("BD_NON_INTERACTIVE", "1"),
            ("LD_LIBRARY_PATH", "/libs"),
            ("GIT_CONFIG_GLOBAL", "/dev/null"),
            ("GIT_CONFIG_NOSYSTEM", "1"),
        ] {
            cmd.args(["--setenv", k, v]);
        }
        cmd.args(["--", "/bd", "--sandbox"]);
        if matches!(access, Access::Read) {
            cmd.arg("--readonly");
        }
        let timeout = match words.first() {
            Some(&"init" | &"backup") => 120,
            _ => 30,
        };
        bounded_utf8(
            cmd.args(words),
            &pass,
            Duration::from_secs(timeout),
            1024 * 1024,
        )
        .map_err(|_| "Beads process failed".into())
    }

    pub(super) fn read(&self, words: &[&str]) -> Result<Vec<Value>, Failure> {
        let output = self.run(words, Access::Read)?;
        if output.returncode != 0 {
            return Err("Beads read failed".into());
        }
        decode_native_rows(&output.stdout)
    }
}

pub(super) fn decode_native_object(stdout: &str) -> Result<Value, Failure> {
    let value =
        crate::parse_unique_json(stdout.as_bytes()).map_err(|_| "invalid native Beads JSON")?;
    if !value.is_object() {
        return Err("invalid native Beads receipt".into());
    }
    Ok(value)
}

fn decode_native_rows(stdout: &str) -> Result<Vec<Value>, Failure> {
    let Value::Array(rows) =
        crate::parse_unique_json(stdout.as_bytes()).map_err(|_| "invalid native Beads JSON")?
    else {
        return Err("invalid native Beads task list".into());
    };
    for row in &rows {
        if !row["id"].as_str().is_some_and(task_id_valid) {
            return Err("invalid task id".into());
        }
    }
    Ok(rows)
}

fn fields(row: &Value, keys: &[&str]) -> Value {
    Value::Object(
        keys.iter()
            .filter_map(|&k| row.get(k).map(|v| (k.to_owned(), v.clone())))
            .collect(),
    )
}

pub(super) fn ready(root: &Fixture<'_>, id: &str) -> Result<Payload, Failure> {
    ready_from(&Client::open(root, id)?)
}

pub(super) fn ready_from(client: &Client<'_>) -> Result<Payload, Failure> {
    let rows = client.read(&["ready", "--brief", "--limit", "0", "--json"])?;
    Payload::json_rows(rows.into_iter().map(ready_row).collect())
}

fn ready_row(row: Value) -> Value {
    take_fields(row, READY)
}

fn take_fields(row: Value, keys: &[&str]) -> Value {
    let Value::Object(mut source) = row else {
        return Value::Object(Map::new());
    };
    Value::Object(
        keys.iter()
            .filter_map(|&key| source.remove(key).map(|value| (key.to_owned(), value)))
            .collect(),
    )
}

pub(super) fn preview_text(text: &str) -> (&str, usize) {
    let mut chars = text.chars();
    let prefix_count = chars.by_ref().take(PREVIEW_CHARS).count();
    let end = text.len() - chars.as_str().len();
    (&text[..end], prefix_count + chars.count())
}

fn project(row: &Value, brief: bool, detailed: bool) -> Result<Value, Failure> {
    project_with_mode(row, brief, detailed, false)
}

// Skipped search rows must still pass the same validation, but need no
// cloned fields, previews or digests.
fn project_with_mode(
    row: &Value,
    brief: bool,
    detailed: bool,
    validate_only: bool,
) -> Result<Value, Failure> {
    let mut result = if validate_only {
        Value::Null
    } else {
        fields(row, FIELDS)
    };
    if brief {
        return Ok(result);
    }
    for key in ["dependencies", "dependents"] {
        if let Some(links) = row.get(key) {
            let mut selected = Vec::new();
            for link in links.as_array().ok_or("invalid links")? {
                if !link.is_object() {
                    return Err("invalid link".into());
                }
                if validate_only {
                    continue;
                }
                selected.push(fields(
                    link,
                    &[
                        "id",
                        "title",
                        "status",
                        "priority",
                        "issue_type",
                        "dependency_type",
                        "issue_id",
                        "depends_on_id",
                        "type",
                    ],
                ));
            }
            if !validate_only {
                result[key] = Value::Array(selected);
            }
        }
    }
    if detailed
        && !validate_only
        && row["lease_expires_at"]
            .as_str()
            .is_some_and(|s| s.chars().count() <= 40)
    {
        result["lease_expires_at"] = row["lease_expires_at"].clone();
    }
    for field in ["description", "notes"] {
        if !detailed && (field == "notes" || row.get(field).is_none()) {
            continue;
        }
        let text = text_value(row, field)?;
        if validate_only {
            continue;
        }
        let (preview, count) = preview_text(text);
        result[field] = json!(preview);
        result[format!("{field}_truncated")] = json!(count > PREVIEW_CHARS);
        result[format!("{field}_sha256")] = json!(digest(text));
        result[format!("{field}_length")] = json!(count);
    }
    Ok(result)
}

pub(super) fn search(
    root: &Fixture<'_>,
    id: &str,
    query: &str,
    limit: i64,
    offset: i64,
    brief: bool,
) -> Result<Payload, Failure> {
    Payload::json_rows(search_from(
        &Client::open(root, id)?,
        query,
        limit,
        offset,
        brief,
    )?)
}

fn search_count(limit: i64, offset: i64) -> Result<i64, Failure> {
    if limit < 0 || offset < 0 {
        return Err("task search limit and offset must be nonnegative".into());
    }
    if limit == 0 {
        return Ok(0);
    }
    offset
        .checked_add(limit)
        .ok_or_else(|| "task search page exceeds supported range".into())
}

pub(super) fn search_from(
    reader: &Client<'_>,
    query: &str,
    limit: i64,
    offset: i64,
    brief: bool,
) -> Result<Vec<Value>, Failure> {
    let count = search_count(limit, offset)?.to_string();
    let mut list = vec!["list", "--all"];
    let mut merged = Map::new();
    if !query.is_empty() {
        for row in reader.read(&[
            "search", "--query", query, "--status", "all", "--json", "--limit", &count,
        ])? {
            merged.insert(row["id"].as_str().ok_or("invalid id")?.to_owned(), row);
        }
        list.extend(["--desc-contains", query]);
    }
    list.extend(["--json", "--flat"]);
    if brief {
        list.push("--brief")
    }
    list.extend(["--limit", &count]);
    let rows = reader.read(&list)?;
    if query.is_empty() {
        select_search_page(rows, limit, offset, brief)
    } else {
        for row in rows {
            merged.insert(row["id"].as_str().ok_or("invalid id")?.to_owned(), row);
        }
        select_search_page(merged.into_iter().map(|(_, row)| row), limit, offset, brief)
    }
}

fn select_search_page(
    rows: impl IntoIterator<Item = Value>,
    limit: i64,
    offset: i64,
    brief: bool,
) -> Result<Vec<Value>, Failure> {
    let mut result = Vec::new();
    for (i, row) in rows
        .into_iter()
        .filter(|r| r["title"].is_string())
        .enumerate()
    {
        if i < offset as usize {
            if !brief {
                project_with_mode(&row, false, false, true)?;
            }
            continue;
        }
        result.push(if brief {
            take_fields(row, FIELDS)
        } else {
            project(&row, false, false)?
        });
        if limit > 0 && result.len() == limit as usize {
            break;
        }
    }
    Ok(result)
}

pub(super) fn text_value<'a>(row: &'a Value, field: &str) -> Result<&'a str, Failure> {
    match &row[field] {
        Value::Null => Ok(""),
        Value::String(text) => Ok(text),
        _ => Err("invalid native field".into()),
    }
}

pub(super) fn detail(row: &Value) -> Result<Value, Failure> {
    project(row, false, true)
}
// Preserve the existing JSON adapter only for an unambiguous legacy ledger.
// A local store, a quarantined store or any lookup error must fail closed.
fn legacy_ledger(root: &Fixture<'_>, id: &str) -> Result<bool, Failure> {
    if !crate::fixture::is_canonical_uuid(id) {
        return Ok(false);
    }
    let Some(parent) = root.root().optional_private_subdir("beads")? else {
        return Ok(false);
    };
    let Some(store) = parent.optional_private_subdir(id)? else {
        return Ok(false);
    };
    if store.lexists("metadata.json")?
        || store.lexists("embeddeddolt")?
        || !store.lexists("issues.json")?
    {
        return Ok(false);
    }
    let (base, sources) = root.live_source_base().ok_or("missing source scope")?;
    let (_, _, source) = crate::observer::live_resolve(&root.database()?, base, sources, id)?;
    Ok(!source.lexists(".beads")? && !source.lexists(".beads.migrated-recovery")?)
}

/// Cheap availability probe: the pinned `bd` binary and a native embedded
/// Dolt store must both be present before the real adapter is preferred
/// over the fixture ledger. Never runs `bd` and never mutates the fixture.
pub(super) fn available(root: &Fixture<'_>, id: &str) -> bool {
    if root.is_live() {
        return !legacy_ledger(root, id).unwrap_or(false);
    }
    let binary = root
        .root()
        .subdir("native")
        .and_then(|dir| dir.open_file(BD.name, BD.size))
        .is_ok();
    let store = root
        .root()
        .optional_private_subdir("beads")
        .ok()
        .flatten()
        .and_then(|parent| parent.optional_private_subdir(id).ok().flatten())
        .map(|store| {
            store.open_file("metadata.json", 65536).is_ok() && store.subdir("embeddeddolt").is_ok()
        })
        .unwrap_or(false);
    binary && store
}

/// Open the native client for a registered workspace whose store exists.
pub(super) fn client<'a>(root: &'a Fixture<'a>, id: &str) -> Result<Client<'a>, Failure> {
    Client::open(root, id)
}

/// Provision a disposable embedded Dolt store for `id` by running the pinned
/// `bd init` inside the sandbox, then return the live client. Test-only entry
/// point mirroring the owner path's initialization without backup/publish.
pub(crate) fn provision_store<'a>(
    root: &'a Fixture<'a>,
    id: &str,
    prefix: &str,
) -> Result<Client<'a>, Failure> {
    use std::os::unix::fs::PermissionsExt;
    let beads = root.path().join("beads");
    std::fs::create_dir_all(&beads)?;
    std::fs::set_permissions(&beads, std::fs::Permissions::from_mode(0o700))?;
    let store = beads.join(id);
    std::fs::create_dir(&store)?;
    std::fs::set_permissions(&store, std::fs::Permissions::from_mode(0o700))?;
    let store_dir = root
        .root()
        .optional_private_subdir("beads")?
        .and_then(|parent| parent.optional_private_subdir(id).ok().flatten())
        .ok_or("missing Beads store")?;
    let client = Client {
        _guards: None,
        root,
        store: store_dir,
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
        return Err(format!("native Beads initialization failed: {}", init.stderr.trim()).into());
    }
    // bd 1.4.0 does not persist --prefix in config.yaml. Touch only this
    // freshly initialized, unpublished store, mirroring the owner path.
    let config = String::from_utf8(client.store.read_file("config.yaml", 16_384)?)?;
    if !config
        .lines()
        .any(|line| line.trim_start().starts_with("issue-prefix:"))
    {
        use rustix::fs::{Mode, OFlags, openat};
        use std::io::Write;
        let mut file = std::fs::File::from(openat(
            client.store.fd(),
            "config.yaml",
            OFlags::APPEND | OFlags::WRONLY | OFlags::CLOEXEC | OFlags::NOFOLLOW,
            Mode::empty(),
        )?);
        writeln!(file, "\nissue-prefix: \"{prefix}\"")?;
        file.sync_all()?;
    }
    Ok(client)
}

const ACTOR: &str = "mcp-lab";

fn show(client: &Client<'_>, task: &str) -> Result<Value, Failure> {
    let mut rows = client.read(&["show", task, "--json", "--brief-deps"])?;
    if rows.len() != 1 || rows[0]["id"] != task {
        return Err("Beads did not confirm the exact task ID".into());
    }
    Ok(rows.remove(0))
}

pub(crate) fn create(
    client: &Client<'_>,
    title: &str,
    description: &str,
    key: &str,
    priority: i64,
    kind: &str,
) -> Result<Payload, Failure> {
    let task = format!(
        "{}-{}",
        super::Store::read_prefix(&client.store)?,
        &digest(key)[..16]
    );
    let matches = |row: &Value| {
        row["title"] == title
            && row["description"] == description
            && row["priority"] == priority
            && row["issue_type"] == kind
    };
    let found = client.read(&[
        "list", "--all", "--id", &task, "--json", "--flat", "--limit", "0",
    ])?;
    if found.len() > 1 || found.first().is_some_and(|r| r["id"] != task) {
        return Err("ambiguous Beads task ID".into());
    }
    let created = if found.is_empty() {
        let result = client.run(
            &[
                "--actor",
                ACTOR,
                "create",
                &format!("--title={title}"),
                "--id",
                &task,
                "--type",
                kind,
                "--priority",
                &priority.to_string(),
                &format!("--description={description}"),
                "--json",
            ],
            Access::Write,
        )?;
        result.returncode == 0
    } else {
        false
    };
    let row = show(client, &task)?;
    if !matches(&row) {
        return Err("idempotency key already belongs to a different Beads task".into());
    }
    Payload::object(json!({"created": created, "task": detail(&row)?}))
}

#[allow(clippy::too_many_arguments)]
pub(super) fn edit(
    client: &Client<'_>,
    task: &str,
    expected_status: &str,
    assignee: &str,
    status: Option<&str>,
    priority: Option<i64>,
    title: Option<&str>,
    description: Option<&str>,
    expected_description: Option<&str>,
    append: Option<&str>,
    expected_notes: Option<&str>,
) -> Result<Payload, Failure> {
    let current = show(client, task)?;
    if current["status"] != expected_status || text_value(&current, "assignee")? != assignee {
        return Err("status or assignee changed; refresh dev_context".into());
    }
    let description_now = text_value(&current, "description")?;
    let notes_now = text_value(&current, "notes")?;
    if expected_description.is_some_and(|sha| sha != digest(description_now))
        || expected_notes.is_some_and(|sha| sha != digest(notes_now))
    {
        return Err("task text changed; refresh dev_context".into());
    }
    let mut joined = notes_now.to_owned();
    if let Some(text) = append {
        if !joined.is_empty() {
            joined.push('\n');
        }
        joined.push_str(text);
        if joined.chars().count() > super::MAX_TASK_TEXT {
            return Err("task notes exceed bounded text limit".into());
        }
    }
    let matches = |row: &Value| -> Result<bool, Failure> {
        Ok(status.is_none_or(|s| row["status"] == s)
            && priority.is_none_or(|p| row["priority"] == p)
            && title.is_none_or(|t| row["title"] == t)
            && text_value(row, "description")? == description.unwrap_or(description_now)
            && text_value(row, "notes")? == joined)
    };
    if matches(&current)? {
        return Payload::object(json!({"changed": false, "task": detail(&current)?}));
    }
    let mut words = vec![
        "--actor",
        ACTOR,
        "update",
        task,
        "--if-status",
        expected_status,
        "--if-assignee",
        assignee,
        "--json",
    ];
    let priority_s = priority.map(|v| v.to_string());
    for (flag, value) in [
        ("--status", status),
        ("--priority", priority_s.as_deref()),
        ("--title", title),
        ("--description", description),
        ("--append-notes", append),
    ] {
        if let Some(value) = value {
            words.extend([flag, value]);
        }
    }
    match client.run(&words, Access::Write)?.returncode {
        0 => (),
        13 => return Err("Beads ownership or status changed before the update".into()),
        _ => return Err("native Beads update failed".into()),
    }
    let after = show(client, task)?;
    if !matches(&after)? {
        return Err("Beads did not confirm the requested update".into());
    }
    Payload::object(json!({"changed": true, "task": detail(&after)?}))
}

/// Claim an open native task for `principal`: take the lease, move the task
/// to in_progress, then confirm both through a fresh read of the same store.
pub(super) fn claim(client: &Client<'_>, task: &str, principal: &str) -> Result<Payload, Failure> {
    let current = show(client, task)?;
    if current["status"] != "open" || !text_value(&current, "assignee")?.is_empty() {
        return Err("Beads task is not open; it may already be claimed".into());
    }
    client.run(
        &["--actor", principal, "assign", task, principal],
        Access::Write,
    )?;
    client.run(
        &[
            "--actor",
            principal,
            "update",
            task,
            "--status",
            "in_progress",
            "--if-status",
            "open",
            "--if-assignee",
            principal,
        ],
        Access::Write,
    )?;
    let after = show(client, task)?;
    if after["status"] != "in_progress" || text_value(&after, "assignee")? != principal {
        return Err("Beads did not confirm the requested claim".into());
    }
    Payload::object(json!({"claimed": true, "task": detail(&after)?}))
}

/// Renew the live lease held by `principal`. A stranger's renewal fails.
pub(super) fn heartbeat(client: &Client<'_>, task: &str, principal: &str) -> Result<(), Failure> {
    let output = client.run(&["heartbeat", task, "--actor", principal], Access::Write)?;
    if output.returncode != 0 {
        return Err("Beads lease renewal failed; refresh dev_context".into());
    }
    Ok(())
}

pub(super) fn dependencies(
    client: &Client<'_>,
    task: &str,
) -> Result<Vec<(String, String)>, Failure> {
    let output = client.run(&["dep", "list", task, "--json"], Access::Read)?;
    if output.returncode != 0 {
        return Err("native dependency listing failed".into());
    }
    decode_native_dependencies(&output.stdout, task)
}

fn decode_native_dependencies(stdout: &str, task: &str) -> Result<Vec<(String, String)>, Failure> {
    let data =
        crate::parse_unique_json(stdout.as_bytes()).map_err(|_| "invalid native Beads JSON")?;
    let dependencies = data.get("dependencies");
    let items = data.get("items");
    if let (Some(dependencies), Some(items)) = (dependencies, items)
        && dependencies != items
    {
        return Err("conflicting dependency lists".into());
    }
    let rows = dependencies
        .or(items)
        .unwrap_or(&data)
        .as_array()
        .ok_or("invalid dependency list")?;
    let mut edges = Vec::with_capacity(rows.len());
    for row in rows {
        let issue = (&row["id"], &row["dependency_type"]);
        let edge = (&row["depends_on_id"], &row["type"]);
        if row.get("issue_id").is_some_and(|id| id != task) {
            return Err("wrong dependency source".into());
        }
        let (target, kind) = if row.get("depends_on_id").is_some() || row.get("type").is_some() {
            if (row.get("id").is_some() || row.get("dependency_type").is_some()) && issue != edge {
                return Err("conflicting dependency fields".into());
            }
            edge
        } else {
            issue
        };
        let target = target
            .as_str()
            .filter(|id| task_id_valid(id))
            .ok_or("invalid target")?;
        let kind = kind
            .as_str()
            .filter(|kind| !kind.is_empty())
            .ok_or("invalid dependency type")?;
        edges.push((target.to_owned(), kind.to_owned()));
    }
    Ok(edges)
}

pub(super) fn edge(
    client: &Client<'_>,
    task: &str,
    other: &str,
    kind: &str,
    add: bool,
) -> Result<Payload, Failure> {
    show(client, task)?;
    show(client, other)?;
    let rows = dependencies(client, task)?;
    let receipt = |changed| {
        Payload::object(
            json!({"changed": changed, "task_id": task, "depends_on": other, "type": kind}),
        )
    };
    let pair = (other.to_owned(), kind.to_owned());
    if rows.contains(&pair) == add {
        return receipt(false);
    }
    if !add && rows.iter().filter(|r| r.0 == other).count() != 1 {
        return Err("ambiguous dependency removal".into());
    }
    let output = if add {
        client.run(
            &[
                "--actor", ACTOR, "dep", "add", task, other, "--type", kind, "--json",
            ],
            Access::Write,
        )?
    } else {
        client.run(
            &["--actor", ACTOR, "dep", "remove", task, other],
            Access::Write,
        )?
    };
    let exists = dependencies(client, task)?.contains(&pair);
    if add && output.returncode != 0 && exists {
        return receipt(false);
    }
    if output.returncode != 0 || exists != add {
        return Err("Beads did not confirm the requested edge".into());
    }
    receipt(true)
}

#[cfg(test)]
mod tests {
    use super::{
        PREVIEW_CHARS, READY, decode_native_dependencies, decode_native_object, decode_native_rows,
        fields, preview_text, project, project_with_mode, ready_row, search_count,
        select_search_page,
    };
    use crate::Failure;
    use serde_json::{Value, json};

    #[test]
    fn private_read_snapshot_preserves_source_and_rejects_links() -> Result<(), Failure> {
        use super::Client;
        use crate::fixture::{Directory, Fixture, Live};
        use rustix::fs::{Mode, OFlags, open};
        use std::os::unix::fs::symlink;

        let home = tempfile::tempdir_in("/tmp")?;
        let root = Fixture::live(Live {
            registry_path: home.path().to_owned(),
            root: Directory::from_fd(open(
                home.path(),
                OFlags::RDONLY | OFlags::DIRECTORY,
                Mode::empty(),
            )?),
            writable: false,
            sources: None,
        })?;
        let store = home.path().join("store");
        std::fs::create_dir(&store)?;
        std::fs::create_dir(store.join("embeddeddolt"))?;
        std::fs::write(store.join("config.yaml"), b"config")?;
        std::fs::write(store.join("metadata.json"), b"metadata")?;
        std::fs::write(store.join("embeddeddolt/data"), b"data")?;
        let client = Client {
            root: &root,
            store: root.root().subdir("store")?,
            _guards: None,
        };
        let stage = client.read_snapshot()?;
        assert_eq!(
            stage.dir.subdir("embeddeddolt")?.read_file("data", 10)?,
            b"data"
        );
        let stage_name = stage.name.clone();
        drop(stage);
        assert!(!root.root().lexists(&stage_name)?);
        assert_eq!(std::fs::read(store.join("embeddeddolt/data"))?, b"data");
        symlink("/tmp", store.join("embeddeddolt/escape"))?;
        assert!(client.read_snapshot().is_err());
        Ok(())
    }

    #[test]
    fn native_object_receipts_reject_ambiguous_confirmations() -> Result<(), Failure> {
        assert_eq!(decode_native_object(r#"{"synced":true}"#)?["synced"], true);
        for raw in [
            r#"{"synced":false,"synced":true}"#,
            r#"{"initialized":false,"initialized":true}"#,
            r#"{"restored":false,"restored":true}"#,
            r#"{"dolt":{"backup_url":"wrong","backup_url":"private-native-receipt"}}"#,
            r#"{"synced":false,"\u0073ynced":true}"#,
            "[]",
            "true",
            "null",
        ] {
            let error = decode_native_object(raw).unwrap_err();
            assert!(
                !error.to_string().contains("private-native-receipt"),
                "{error}"
            );
        }
        Ok(())
    }

    #[test]
    fn native_receipts_reject_ambiguous_json_without_echoing_content() -> Result<(), Failure> {
        let marker = "private-native-receipt";
        let rows = decode_native_rows(r#"[{"id":"task-a","title":"valid"}]"#)?;
        assert_eq!(rows[0]["id"], "task-a");
        for raw in [
            format!(r#"[{{"id":"{marker}","id":"task-a"}}]"#),
            format!(r#"[{{"id":"task-a","metadata":{{"secret":"{marker}","secret":"other"}}}}]"#),
            r#"[{"id":"task-a","\u0069d":"task-b"}]"#.to_owned(),
            r#"{"id":"task-a"}"#.to_owned(),
            r#"[{"id":"bad id"}]"#.to_owned(),
        ] {
            let error = decode_native_rows(&raw).unwrap_err();
            assert!(!error.to_string().contains(marker));
        }
        let edges = decode_native_dependencies(
            r#"{"dependencies":[{"issue_id":"task-a","depends_on_id":"task-b","type":"blocks"}]}"#,
            "task-a",
        )?;
        assert_eq!(edges, vec![("task-b".to_owned(), "blocks".to_owned())]);
        let same = r#"{"dependencies":[{"id":"task-b","dependency_type":"blocks"}],"items":[{"id":"task-b","dependency_type":"blocks"}]}"#;
        assert_eq!(decode_native_dependencies(same, "task-a")?, edges);
        let conflict =
            r#"{"dependencies":[],"items":[{"id":"task-b","dependency_type":"blocks"}]}"#;
        assert!(decode_native_dependencies(conflict, "task-a").is_err());
        for raw in [
            r#"[{"id":"task-b","id":"task-c","dependency_type":"blocks"}]"#,
            r#"[{"depends_on_id":"task-b","type":"blocks","type":"related"}]"#,
            r#"{"items":[],"items":[{"id":"task-b","dependency_type":"blocks"}]}"#,
            r#"[{"issue_id":"other","depends_on_id":"task-b","type":"blocks"}]"#,
        ] {
            assert!(decode_native_dependencies(raw, "task-a").is_err(), "{raw}");
        }
        Ok(())
    }

    #[test]
    fn preview_borrows_unicode_prefix_and_preserves_full_length() {
        for unit in ["a", "Я", "🙂", "e\u{301}"] {
            for n in [
                0,
                1,
                PREVIEW_CHARS - 1,
                PREVIEW_CHARS,
                PREVIEW_CHARS + 1,
                2000,
            ] {
                let text = unit.repeat(n);
                let (preview, count) = preview_text(&text);
                assert_eq!(
                    preview,
                    text.chars().take(PREVIEW_CHARS).collect::<String>()
                );
                assert_eq!(count, text.chars().count());
                assert_eq!(preview.as_ptr(), text.as_ptr());
            }
        }
    }

    #[test]
    fn ready_projection_moves_selected_values_without_changing_shape() {
        let row = json!({
            "status": "open",
            "title": "a".repeat(4096),
            "id": "test-a",
            "assignee": null,
            "description": "omitted",
            "priority": 2
        });
        let expected = fields(&row, READY);
        let title_ptr = row["title"].as_str().unwrap().as_ptr();
        let actual = ready_row(row);
        assert_eq!(actual, expected);
        assert_eq!(actual.to_string(), expected.to_string());
        assert_eq!(actual["title"].as_str().unwrap().as_ptr(), title_ptr);
        for row in [json!({"id": "test-b"}), json!(null), json!([])] {
            let expected = fields(&row, READY);
            assert_eq!(ready_row(row), expected);
        }
    }

    #[test]
    fn brief_search_moves_fields_without_changing_projection() {
        let row = json!({
            "status": "open",
            "title": "Я🙂".repeat(4096),
            "id": "test-a",
            "assignee": null,
            "description": "omitted",
            "priority": 2,
            "dependency_count": 1
        });
        let expected = project(&row, true, false).unwrap();
        let title_ptr = row["title"].as_str().unwrap().as_ptr();
        let mut page = select_search_page([row], 1, 0, true).unwrap();
        let actual = page.pop().unwrap();
        assert_eq!(actual, expected);
        assert_eq!(actual.to_string(), expected.to_string());
        assert_eq!(actual["title"].as_str().unwrap().as_ptr(), title_ptr);
    }

    #[test]
    fn skipped_search_rows_validate_without_projecting() {
        let row = json!({
            "id": "test-a",
            "title": "sample",
            "description": "Пример".repeat(1000),
            "dependencies": [{"id": "test-b"}]
        });
        assert_eq!(
            project_with_mode(&row, false, false, true).unwrap(),
            Value::Null
        );
        assert!(project(&row, false, false).unwrap()["description_sha256"].is_string());
        for malformed in [
            json!({"title": "sample", "description": 42}),
            json!({"title": "sample", "dependencies": [42]}),
            json!({"title": "sample", "dependents": {}}),
        ] {
            assert!(project_with_mode(&malformed, false, false, true).is_err());
            assert!(project(&malformed, false, false).is_err());
        }
    }

    #[test]
    fn search_page_preserves_first_position_and_last_value_after_deduplication() {
        let mut merged = serde_json::Map::new();
        for row in [
            json!({"id": "test-z", "title": "first"}),
            json!({"id": "test-a", "title": "second"}),
            json!({"id": "test-z", "title": "updated"}),
            json!({"id": "test-x"}),
            json!({"id": "test-b", "title": "third"}),
        ] {
            merged.insert(row["id"].as_str().unwrap().to_owned(), row);
        }
        let all =
            select_search_page(merged.clone().into_iter().map(|(_, row)| row), 0, 0, true).unwrap();
        assert_eq!(all.len(), 3);
        assert_eq!(all[0]["id"], "test-z");
        assert_eq!(all[0]["title"], "updated");
        assert_eq!(all[1]["id"], "test-a");
        assert_eq!(all[2]["id"], "test-b");
        let page = select_search_page(merged.into_iter().map(|(_, row)| row), 2, 1, true).unwrap();
        assert_eq!(page.len(), 2);
        assert_eq!(page[0]["id"], "test-a");
        assert_eq!(page[1]["id"], "test-b");
    }

    #[test]
    fn search_page_overflow_never_becomes_an_unlimited_native_scan() {
        assert_eq!(search_count(20, 10).unwrap(), 30);
        assert_eq!(search_count(1, i64::MAX - 1).unwrap(), i64::MAX);
        assert_eq!(search_count(0, i64::MAX).unwrap(), 0);
        assert!(search_count(1, i64::MAX).is_err());
        assert!(search_count(i64::MAX, 1).is_err());
        assert!(search_count(-1, 0).is_err());
        assert!(search_count(0, -1).is_err());
    }
}

#[cfg(test)]
mod live_selection {
    use super::*;
    use std::fs::{self, File};
    #[test]
    fn refuses_competing_and_busy_stores_without_provisioning() -> Result<(), Failure> {
        let home = tempfile::tempdir()?;
        let root = home.path();
        let id = "00000000-0000-4000-8000-000000000001";
        let dir = Directory::from_fd(File::open(root)?.into());
        fs::create_dir(root.join("work"))?;
        let work = dir.subdir("work")?;
        assert!(select_store(&work, &dir, id).is_err());
        assert!(!dir.lexists("beads")?);
        let gate = File::create(root.join("work/.beads.gate.lock"))?;
        let store = root.join("work/.beads");
        fs::create_dir_all(store.join("embeddeddolt"))?;
        fs::write(store.join("config.yaml"), "issue-prefix: lab")?;
        fs::write(
            store.join("metadata.json"),
            r#"{"backend":"dolt","dolt_mode":"embedded"}"#,
        )?;
        let selected = select_store(&work, &dir, id)?;
        assert!(selected.0.same_directory(&work.subdir(".beads")?)?);
        assert!(gate.try_lock().is_err());
        drop(selected);
        gate.try_lock()?;
        assert!(select_store(&work, &dir, id).is_err());
        drop(gate);
        fs::create_dir_all(root.join("beads").join(id))?;
        assert!(select_store(&work, &dir, id).is_err());
        Ok(())
    }
}
