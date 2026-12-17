//! Offline Beads qualification on closed stores only. No live lock sharing.
use super::{PREVIEW_CHARS, digest, task_id_valid};
use crate::{
    Failure, Payload,
    fixture::{Directory, Fixture},
    inventory,
    native_binary::{Pinned, Sealed, system_library},
    native_process::bounded_utf8,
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

struct Reader<'a> {
    root: &'a Fixture<'a>,
    store: Directory,
}

impl<'a> Reader<'a> {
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

    fn read(&self, words: &[&str]) -> Result<Vec<Value>, Failure> {
        let mut state = CACHE.try_lock().map_err(|_| "Beads busy")?;
        let bin = BD.executable(self.root, &mut state)?;
        let fd = self.store.fd();
        // Embedded Dolt opens LOCK for writing even in readonly mode. Only
        // private tmpfs gets writes. Never substitute a live directory bind.
        let mut cmd = Command::new("/usr/bin/bwrap");
        cmd.env_clear()
            .current_dir("/")
            .args([
                "--unshare-all",
                "--unshare-net",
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
            .arg("/bd")
            .arg("--overlay-src")
            .arg(format!("/proc/self/fd/{}", fd.as_raw_fd()))
            .args(["--tmp-overlay", "/store", "--chdir", "/tmp", "--ro-bind"])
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
            ("LD_LIBRARY_PATH", "/libs"),
            ("GIT_CONFIG_GLOBAL", "/dev/null"),
            ("GIT_CONFIG_NOSYSTEM", "1"),
        ] {
            cmd.args(["--setenv", k, v]);
        }
        cmd.args(["--", "/bd", "--readonly", "--sandbox"])
            .args(words);
        let output = bounded_utf8(
            &mut cmd,
            &[bin.as_fd(), fd],
            Duration::from_secs(30),
            1024 * 1024,
        )
        .map_err(|_| "Beads process failed")?;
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
    let rows = Reader::open(root, id)?.read(&["ready", "--brief", "--limit", "0", "--json"])?;
    Payload::json_rows(rows.iter().map(|r| fields(r, READY)).collect())
}

fn project(row: &Value, brief: bool) -> Result<Value, Failure> {
    let mut result = fields(row, FIELDS);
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
            result[key] = Value::Array(selected);
        }
    }
    if let Some(value) = row.get("description") {
        let text = if value.is_null() {
            ""
        } else {
            value.as_str().ok_or("invalid description")?
        };
        let count = text.chars().count();
        result["description"] = json!(text.chars().take(PREVIEW_CHARS).collect::<String>());
        result["description_truncated"] = json!(count > PREVIEW_CHARS);
        result["description_sha256"] = json!(digest(text));
        result["description_length"] = json!(count);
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
    let reader = Reader::open(root, id)?;
    let count = if limit == 0 {
        0
    } else {
        offset.checked_add(limit).unwrap_or_default()
    }
    .to_string();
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
    let mut rows = reader.read(&list)?;
    if !query.is_empty() {
        for row in rows {
            merged.insert(row["id"].as_str().ok_or("invalid id")?.to_owned(), row);
        }
        rows = merged.into_iter().map(|(_, row)| row).collect();
    }
    let mut result = Vec::new();
    for (i, row) in rows.iter().filter(|r| r["title"].is_string()).enumerate() {
        let value = project(row, brief)?;
        if i < offset as usize {
            continue;
        }
        result.push(value);
        if limit > 0 && result.len() == limit as usize {
            break;
        }
    }
    Payload::json_rows(result)
}
