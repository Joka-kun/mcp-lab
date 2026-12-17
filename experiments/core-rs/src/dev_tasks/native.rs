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

// Linux/amd64 executable from the 1.3.4 archive in versions/components.lock.json.
const BD: Pinned = Pinned {
    name: "bd",
    size: 154568600,
    sha: "9185e9798ba044b288e781f7d57f28a48f558654e94572473e49991826e69930",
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

pub(super) struct Client<'a> {
    pub(super) root: &'a Fixture<'a>,
    pub(super) store: Directory,
}

impl<'a> Client<'a> {
    fn open(root: &'a Fixture<'a>, id: &str) -> Result<Self, Failure> {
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
        Ok(Self { root, store })
    }

    pub(super) fn run(&self, words: &[&str], access: Access<'_>) -> Result<Output, Failure> {
        // Hold the global cache lock only while obtaining an independent
        // read-only descriptor. Never serialize the sandboxed bd processes.
        let bin = {
            let mut state = CACHE.lock().map_err(|_| "Beads binary cache unavailable")?;
            BD.executable(self.root, &mut state)?
        };
        let fd = self.store.fd();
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
        let rows: Vec<Value> = serde_json::from_str(&output.stdout)?;
        for row in &rows {
            if !row["id"].as_str().is_some_and(task_id_valid) {
                return Err("invalid task id".into());
            }
        }
        Ok(rows)
    }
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

#[cfg(test)]
mod tests {
    use super::{
        PREVIEW_CHARS, READY, fields, preview_text, project, project_with_mode, ready_row,
        search_count, select_search_page,
    };
    use serde_json::{Value, json};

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
