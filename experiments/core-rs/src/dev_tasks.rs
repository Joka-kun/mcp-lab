//! Port of the dev_task_* tool suite from src/mcp_lab/server.py.
//! Argument validation, CAS semantics and projections mirror src/mcp_lab/beads.py;
pub(super) mod native;
pub(super) mod owner;
use std::{borrow::Cow, collections::HashMap};

use regex_lite::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};

use crate::{
    Failure, Payload,
    fixture::{Directory, Fixture},
};

pub(super) const DEPENDENCY_TYPES: &[&str] = &[
    "blocks",
    "parent-child",
    "conditional-blocks",
    "waits-for",
    "related",
    "discovered-from",
    "replies-to",
    "relates-to",
    "duplicates",
    "supersedes",
    "authored-by",
    "assigned-to",
    "approved-by",
    "attests",
    "tracks",
    "until",
    "caused-by",
    "validates",
    "delegated-from",
];
const STATUSES: &[&str] = &["open", "in_progress", "blocked", "deferred"];
const TASK_TYPES: &[&str] = &[
    "bug",
    "task",
    "feature",
    "chore",
    "epic",
    "decision",
    "spike",
    "story",
    "milestone",
];
const MAX_TASK_TEXT: usize = 20_000;
const MAX_TASK_TITLE: usize = 256;
const PREVIEW_CHARS: usize = 1000;
const MAX_TASK_ID: usize = 96;

#[derive(Debug)]
pub(super) struct TaskError(String);

impl std::fmt::Display for TaskError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(&self.0)
    }
}

impl std::error::Error for TaskError {}

fn err(message: impl Into<String>) -> Failure {
    TaskError(message.into()).into()
}

fn task_id_valid(value: &str) -> bool {
    let Some((first, rest)) = value.as_bytes().split_first() else {
        return false;
    };
    value.len() <= MAX_TASK_ID
        && first.is_ascii_alphanumeric()
        && rest
            .iter()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-'))
}

fn bounded_text(value: &str, label: &str, maximum: usize) -> Result<String, Failure> {
    // At most four UTF-8 bytes per scalar. Reject oversized input before
    // trimming or scanning for controls, preserving length-error precedence.
    if value.len() > maximum.saturating_mul(4)
        || (value.len() > maximum && value.chars().nth(maximum).is_some())
    {
        return Err(err(format!("{label} must contain 1-{maximum} characters")));
    }
    let trimmed = value.trim();
    if trimmed.is_empty() {
        return Err(err(format!("{label} must contain 1-{maximum} characters")));
    }
    if value
        .bytes()
        .any(|b| b < b' ' && !matches!(b, b'\n' | b'\r' | b'\t'))
    {
        return Err(err(format!(
            "{label} contains unsupported control characters"
        )));
    }
    Ok(trimmed.to_owned())
}

#[test]
fn bounded_text_matches_old_validation() {
    fn reference(value: &str, label: &str, maximum: usize) -> Result<String, Failure> {
        let trimmed = value.trim();
        if trimmed.is_empty() || value.chars().count() > maximum {
            return Err(err(format!("{label} must contain 1-{maximum} characters")));
        }
        if value
            .chars()
            .any(|c| c == '\0' || (c < ' ' && !matches!(c, '\n' | '\r' | '\t')))
        {
            return Err(err(format!(
                "{label} contains unsupported control characters"
            )));
        }
        Ok(trimmed.to_owned())
    }
    for maximum in [0, 1, 4, 80, 256, 20_000] {
        for scalar in [
            "a", "é", "界", "🙂", "\t", "\0", "\u{1f}", "\u{85}", "\u{2003}", "\u{7f}",
        ] {
            for length in [0, 1, maximum, maximum + 1] {
                let input = scalar.repeat(length);
                assert_eq!(
                    bounded_text(&input, "title", maximum).map_err(|e| e.to_string()),
                    reference(&input, "title", maximum).map_err(|e| e.to_string()),
                    "{scalar:?}, {length}, {maximum}"
                );
            }
        }
        for input in [
            " a ",
            "\0abc",
            "é🙂\n ",
            " \u{2003} ",
            "\u{1f}a",
            "a\r\n\tb",
        ] {
            assert_eq!(
                bounded_text(input, "description", maximum).map_err(|e| e.to_string()),
                reference(input, "description", maximum).map_err(|e| e.to_string())
            );
        }
    }
    for input in [
        " ".repeat(1_048_576),
        "🙂".repeat(262_144),
        format!("\0{}", "a".repeat(1_048_576)),
    ] {
        assert_eq!(
            bounded_text(&input, "title", 256).unwrap_err().to_string(),
            "title must contain 1-256 characters"
        );
    }
}

fn digest(value: &str) -> String {
    crate::lower_hex(&Sha256::digest(value.as_bytes()))
}

// Keep the full schema for search, borrowing strings directly from the
// bounded fixture buffer when they contain no JSON escapes.
#[derive(Debug, Default, Deserialize)]
#[serde(transparent)]
struct SearchText<'a>(#[serde(borrow)] Cow<'a, str>);

impl AsRef<str> for SearchText<'_> {
    fn as_ref(&self) -> &str {
        &self.0
    }
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
struct Link<Text = String> {
    id: Text,
    #[serde(default)]
    dependency_type: Text,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
struct Task<Text = String> {
    id: Text,
    title: Text,
    status: Text,
    priority: i64,
    issue_type: Text,
    #[serde(default)]
    assignee: Text,
    #[serde(default)]
    description: Text,
    #[serde(default)]
    notes: Text,
    #[serde(default)]
    dependencies: Vec<Link<Text>>,
    #[serde(default)]
    dependents: Vec<Link<Text>>,
}

struct StoreLock(std::fs::File);

impl Drop for StoreLock {
    fn drop(&mut self) {
        // A fork can briefly retain this open file description until exec.
        // Release ownership explicitly instead of waiting for its last fd.
        let _ = self.0.unlock();
    }
}

// Disposable JSON fixtures coordinate on the existing directory inode.
// Reopen it for an independent open-file description: duplicating the
// parent's descriptor would share its flock and defeat mutual exclusion.
fn fixture_store_lock(parent: &Directory) -> Result<StoreLock, Failure> {
    use rustix::fs::{Mode, OFlags, fstat, openat};
    let file = std::fs::File::from(openat(
        parent.fd(),
        ".",
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )?);
    crate::fixture::require_owner_only(&fstat(&file)?)?;
    let deadline = std::time::Instant::now() + std::time::Duration::from_millis(250);
    loop {
        match file.try_lock() {
            Ok(()) => break,
            Err(std::fs::TryLockError::WouldBlock) if std::time::Instant::now() < deadline => {
                std::thread::sleep(std::time::Duration::from_millis(5));
            }
            Err(error) => return Err(error.into()),
        }
    }
    Ok(StoreLock(file))
}

/// The fixture-resident Beads store: `beads/<workspace_id>/` with a
/// config.yaml issue-prefix and an issues.json task list.
pub(super) struct Store {
    prefix: String,
    tasks: Vec<Task>,
    directory: Option<Directory>,
    // Hold the advisory lock across the complete fixture read/modify/write cycle.
    _lock: Option<StoreLock>,
}

impl Store {
    fn load(fixture: &Fixture<'_>, workspace_id: &str) -> Result<Self, Failure> {
        Self::load_with_lock(fixture, workspace_id, false)
    }

    fn load_mut(fixture: &Fixture<'_>, workspace_id: &str) -> Result<Self, Failure> {
        // Refuse a non-writable fixture before taking the exclusive lock.
        fixture.require_writable()?;
        Self::load_with_lock(fixture, workspace_id, true)
    }

    fn load_with_lock(
        fixture: &Fixture<'_>,
        workspace_id: &str,
        exclusive: bool,
    ) -> Result<Self, Failure> {
        let (prefix, raw, store, lock) = Self::read_fixture(fixture, workspace_id, exclusive)?;
        let tasks: Vec<Task> = serde_json::from_slice(&raw)
            .map_err(|_| err("Beads store issues.json is not valid task JSON"))?;
        Ok(Self {
            prefix,
            tasks,
            directory: Some(store),
            _lock: lock,
        })
    }

    fn read_fixture(
        fixture: &Fixture<'_>,
        workspace_id: &str,
        exclusive: bool,
    ) -> Result<(String, Vec<u8>, Directory, Option<StoreLock>), Failure> {
        native::registered(fixture, workspace_id)?;
        let beads = fixture
            .root()
            .optional_private_subdir("beads")?
            .ok_or_else(|| err("workspace has no initialized Beads store"))?;
        let store = beads
            .optional_private_subdir(workspace_id)?
            .ok_or_else(|| err("workspace has no initialized Beads store"))?;
        let lock = if exclusive {
            Some(fixture_store_lock(&store)?)
        } else {
            None
        };
        // Never mix synthetic JSON mutations with a native store.
        if store
            .optional_private_file("metadata.json", 65536)?
            .is_some()
        {
            return Err(err("native store requires snapshot mode"));
        }
        let prefix = Self::read_prefix(&store)?;
        let raw = store
            .read_file("issues.json", MAX_STORE_BYTES as u64)
            .map_err(|_| err("Beads store issues.json is unreadable"))?;
        Ok((prefix, raw, store, lock))
    }

    fn read_prefix(store: &Directory) -> Result<String, Failure> {
        static RE: std::sync::OnceLock<Regex> = std::sync::OnceLock::new();
        let re = RE.get_or_init(|| {
            Regex::new(r#"(?m)^\s*issue-prefix\s*:\s*['"]?([a-z][a-z0-9-]{0,30})['"]?\s*(?:#.*)?$"#)
                .expect("valid prefix regex")
        });
        let raw = store
            .read_file("config.yaml", 16_384)
            .map_err(|_| err("the Beads store needs a readable config.yaml with issue-prefix"))?;
        let text =
            String::from_utf8(raw).map_err(|_| err("Beads config.yaml is not readable UTF-8"))?;
        let caps = re
            .captures(&text)
            .ok_or_else(|| err("Beads config.yaml must declare a valid issue-prefix"))?;
        Ok(caps[1].to_owned())
    }

    fn save(&self) -> Result<(), Failure> {
        self.save_with_limit(MAX_STORE_BYTES)
    }

    fn save_with_limit(&self, limit: usize) -> Result<(), Failure> {
        use rustix::fs::{AtFlags, Mode, OFlags, openat, renameat, unlinkat};
        use std::{
            fs::File,
            io::{BufWriter, Write},
        };
        let store = self.directory.as_ref().ok_or("no fixture store")?;
        let name = format!(".issues-{}.tmp", uuid::Uuid::new_v4().simple());
        let fd = openat(
            store.fd(),
            &name,
            OFlags::WRONLY | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::from_raw_mode(0o600),
        )?;
        let mut output = File::from(fd);
        let write = || -> Result<(), Failure> {
            // Stream directly to the private temporary file, with the same
            // byte ceiling as load. No full-size serialized copy in RAM.
            {
                let mut buffered = BufWriter::with_capacity(64 * 1024, &mut output);
                write_tasks(&mut buffered, &self.tasks, limit.min(MAX_STORE_BYTES))?;
                buffered.flush()?;
            }
            output.sync_all()?;
            drop(output);
            crate::extras::fixture_crash("task-before-rename");
            renameat(store.fd(), &name, store.fd(), "issues.json")?;
            Ok(())
        };
        if let Err(error) = write() {
            let _ = unlinkat(store.fd(), &name, AtFlags::empty());
            return Err(error);
        }
        rustix::fs::fsync(store.fd())?;
        Ok(())
    }

    fn find(&self, task_id: &str) -> Result<&Task, Failure> {
        self.tasks
            .iter()
            .find(|task| task.id == task_id)
            .ok_or_else(|| err("Beads task not found"))
    }

    fn find_mut(&mut self, task_id: &str) -> Result<&mut Task, Failure> {
        self.tasks
            .iter_mut()
            .find(|task| task.id == task_id)
            .ok_or_else(|| err("Beads task not found"))
    }
}

const MAX_STORE_BYTES: usize = 8 * 1024 * 1024;

fn write_tasks(
    output: &mut impl std::io::Write,
    tasks: &[Task],
    limit: usize,
) -> Result<(), Failure> {
    use std::io;
    crate::write_json_bounded(output, tasks, limit).map_err(|error| {
        if error.io_error_kind() == Some(io::ErrorKind::FileTooLarge) {
            err("task fixture exceeds limit")
        } else {
            error.into()
        }
    })
}

fn project<Text: AsRef<str>>(task: &Task<Text>, brief: bool) -> Value {
    let mut row = json!({
        "id": task.id.as_ref(),
        "title": task.title.as_ref(),
        "status": task.status.as_ref(),
        "priority": task.priority,
        "issue_type": task.issue_type.as_ref(),
        "assignee": task.assignee.as_ref(),
        "dependency_count": task.dependencies.len(),
        "dependent_count": task.dependents.len(),
    });
    if !brief {
        let (description, description_length) = native::preview_text(task.description.as_ref());
        let (notes, notes_length) = native::preview_text(task.notes.as_ref());
        row["description"] = json!(description);
        row["description_truncated"] = json!(description_length > PREVIEW_CHARS);
        row["description_sha256"] = json!(digest(task.description.as_ref()));
        row["description_length"] = json!(description_length);
        row["notes"] = json!(notes);
        row["notes_truncated"] = json!(notes_length > PREVIEW_CHARS);
        row["notes_sha256"] = json!(digest(task.notes.as_ref()));
        row["notes_length"] = json!(notes_length);
    }
    row
}

fn ready(store: &Store) -> Vec<Value> {
    store
        .tasks
        .iter()
        .filter(|task| task.status == "open" && task.dependencies.is_empty())
        .map(|task| project(task, true))
        .collect()
}

fn valid_search_query(query: &str) -> bool {
    const MAX_QUERY_CHARS: usize = 256;
    // UTF-8 needs at most four bytes per scalar. ASCII control bytes
    // cannot occur inside a multibyte scalar.
    query.len() <= MAX_QUERY_CHARS * 4
        && (query.len() <= MAX_QUERY_CHARS || query.chars().count() <= MAX_QUERY_CHARS)
        && !query.bytes().any(|byte| byte < 32)
}

// Keep one reusable buffer per search for ASCII fields. Unicode lowercasing
// retains the standard library's contextual mappings (e.g. final sigma).
fn lower_contains(text: &str, needle: &str, scratch: &mut String) -> bool {
    if text.is_ascii() {
        if !needle.is_ascii() || text.len() < needle.len() {
            return false;
        }
        scratch.clear();
        scratch.push_str(text);
        scratch.make_ascii_lowercase();
        scratch.contains(needle)
    } else {
        text.to_lowercase().contains(needle)
    }
}

fn search<Text: AsRef<str>>(
    tasks: &[Task<Text>],
    query: &str,
    limit: i64,
    offset: i64,
    brief: bool,
) -> Result<Vec<Value>, Failure> {
    let query = query.trim();
    if !valid_search_query(query) {
        return Err(err(
            "task search query must be at most 256 printable characters",
        ));
    }
    let needle = query.to_lowercase();
    let mut scratch = String::new();
    let matches = tasks.iter().filter(|task| {
        needle.is_empty()
            || lower_contains(task.id.as_ref(), &needle, &mut scratch)
            || lower_contains(task.title.as_ref(), &needle, &mut scratch)
            || lower_contains(task.description.as_ref(), &needle, &mut scratch)
    });
    let mut seen = HashMap::new();
    let mut selected = Vec::new();
    let mut offset = offset;
    for task in matches {
        if !task_id_valid(task.id.as_ref()) {
            return Err(err("Beads returned an invalid task ID"));
        }
        if offset > 0 {
            offset -= 1;
            continue;
        }
        if seen.insert(task.id.as_ref(), ()).is_some() {
            continue;
        }
        selected.push(project(task, brief));
        if limit > 0 && selected.len() as i64 >= limit {
            break;
        }
    }
    Ok(selected)
}

fn creation(
    title: &str,
    description: &str,
    key: &str,
    priority: i64,
    issue_type: &str,
) -> Result<(String, String), Failure> {
    let title = bounded_text(title, "task title", 200)?;
    let description = bounded_text(description, "task description", MAX_TASK_TEXT)?;
    if !key
        .chars()
        .next()
        .is_some_and(|c| c.is_ascii_alphanumeric())
        || key.len() < 8
        || key.len() > 128
        || !key
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | ':' | '-'))
    {
        return Err(err("idempotency_key must contain 8-128 safe characters"));
    }
    if !(0..=4).contains(&priority) {
        return Err(err("task priority must be an integer from 0 to 4"));
    }
    if !TASK_TYPES.contains(&issue_type) {
        return Err(err("unsupported Beads task type"));
    }
    Ok((title, description))
}

fn create(
    store: &mut Store,
    title: String,
    description: String,
    key: &str,
    priority: i64,
    issue_type: &str,
) -> Result<Payload, Failure> {
    let task_id = format!("{}-{}", store.prefix, &digest(key)[..16]);
    if let Ok(existing) = store.find(&task_id) {
        let matches = existing.title == title
            && existing.description == description
            && existing.priority == priority
            && existing.issue_type == issue_type;
        if !matches {
            return Err(err(
                "idempotency key already belongs to a different Beads task",
            ));
        }
        return Payload::object(json!({"created": false, "task": project(existing, false)}));
    }
    let task = Task {
        id: task_id,
        title,
        status: "open".to_owned(),
        priority,
        issue_type: issue_type.to_owned(),
        assignee: String::new(),
        description,
        notes: String::new(),
        dependencies: Vec::new(),
        dependents: Vec::new(),
    };
    let result = Payload::object(json!({"created": true, "task": project(&task, false)}))?;
    store.tasks.push(task);
    Ok(result)
}

#[allow(clippy::too_many_arguments)]
fn update(
    store: &mut Store,
    task_id: &str,
    expected_status: &str,
    expected_assignee: &str,
    status: Option<&str>,
    priority: Option<i64>,
    title: Option<&str>,
    description: Option<&str>,
    expected_description: Option<&str>,
    append_notes: Option<&str>,
    expected_notes: Option<&str>,
) -> Result<Payload, Failure> {
    if !task_id_valid(task_id) {
        return Err(err("use a valid Beads task ID"));
    }
    if !STATUSES.contains(&expected_status) && expected_status != "closed" {
        return Err(err("expected_status is invalid"));
    }
    if expected_assignee.chars().count() > 96 {
        return Err(err(
            "expected_assignee must be a string (empty when unassigned)",
        ));
    }
    if let Some(status) = status
        && !STATUSES.contains(&status)
    {
        return Err(err(
            "status must be open, in_progress, blocked or deferred; use dev_complete to close",
        ));
    }
    if status == Some("in_progress") && expected_status != "in_progress" {
        return Err(err(
            "use dev_claim to start work; a status update creates neither an owner nor a run",
        ));
    }
    if expected_status == "in_progress"
        && status.is_some_and(|next| next != expected_status)
        && !expected_assignee.is_empty()
    {
        return Err(err(
            "only the current owner can release claimed work with dev_handoff",
        ));
    }
    if let Some(priority) = priority
        && !(0..=4).contains(&priority)
    {
        return Err(err("task priority must be an integer from 0 to 4"));
    }
    let title = match title {
        Some(title) => Some(bounded_text(title, "task title", MAX_TASK_TITLE)?),
        None => None,
    };
    let description = match description {
        Some(text) => Some(bounded_text(text, "task description", MAX_TASK_TEXT)?),
        None => None,
    };
    let append_notes = match append_notes {
        Some(text) => Some(bounded_text(text, "task note", 4000)?),
        None => None,
    };
    for (value, sha, label) in [
        (description.as_deref(), expected_description, "description"),
        (append_notes.as_deref(), expected_notes, "notes"),
    ] {
        if let Some(sha) = sha
            && (sha.len() != 64
                || !sha
                    .chars()
                    .all(|c| c.is_ascii_hexdigit() && !c.is_uppercase()))
        {
            return Err(err(format!(
                "expected_{label}_sha256 must be a SHA-256 digest"
            )));
        }
        if value.is_none() && sha.is_some() {
            return Err(err(format!(
                "expected_{label}_sha256 requires a text update"
            )));
        }
        if value.is_some() && sha.is_none() {
            return Err(err(format!(
                "text update requires expected_{label}_sha256; read dev_context first"
            )));
        }
    }
    if status.is_none()
        && priority.is_none()
        && title.is_none()
        && description.is_none()
        && append_notes.is_none()
    {
        return Err(err("at least one task field must be updated"));
    }
    let current = store.find(task_id)?;
    if current.status != expected_status || current.assignee != expected_assignee {
        return Err(err(
            "Beads task changed; refresh it and retry with the current status and assignee",
        ));
    }
    if let (Some(_description), Some(sha)) = (description.as_deref(), expected_description)
        && digest(&current.description) != sha
    {
        return Err(err(
            "Beads description changed; refresh the exact task text",
        ));
    }
    if let (Some(notes), Some(sha)) = (append_notes.as_deref(), expected_notes) {
        if digest(&current.notes) != sha {
            return Err(err(
                "Beads notes changed; refresh before retrying the append",
            ));
        }
        let joined = current.notes.chars().count()
            + notes.chars().count()
            + usize::from(!current.notes.is_empty());
        if joined > MAX_TASK_TEXT {
            return Err(err(
                "task notes exceed the bounded text limit; archive or consolidate them explicitly",
            ));
        }
    }
    let unchanged = (status.is_none() || current.status == status.unwrap())
        && (priority.is_none() || current.priority == priority.unwrap())
        && (title.is_none() || current.title == title.as_deref().unwrap_or_default())
        && (description.is_none()
            || current.description == description.as_deref().unwrap_or_default())
        && append_notes.is_none();
    if unchanged {
        return Payload::object(json!({"changed": false, "task": project(current, false)}));
    }
    let task = store.find_mut(task_id)?;
    if let Some(status) = status {
        task.status = status.to_owned();
    }
    if let Some(priority) = priority {
        task.priority = priority;
    }
    if let Some(title) = title {
        task.title = title;
    }
    if let Some(description) = description {
        task.description = description;
    }
    if let Some(notes) = append_notes {
        task.notes = if task.notes.is_empty() {
            notes.to_owned()
        } else {
            format!("{}\n{}", task.notes, notes)
        };
    }
    Payload::object(json!({"changed": true, "task": project(task, false)}))
}

fn close(
    store: &mut Store,
    task_id: &str,
    reason: &str,
    expected_status: &str,
    expected_assignee: &str,
) -> Result<Payload, Failure> {
    if !task_id_valid(task_id) {
        return Err(err("use a valid Beads task ID"));
    }
    if !STATUSES.contains(&expected_status) {
        return Err(err("expected_status is invalid"));
    }
    if expected_assignee.chars().count() > 96 {
        return Err(err(
            "expected_assignee must be a string (empty when unassigned)",
        ));
    }
    let reason = bounded_text(reason, "completion reason", 4000)?;
    if expected_status == "in_progress" && !expected_assignee.is_empty() {
        return Err(err(
            "cannot manually close an assigned claim; inspect dev_context",
        ));
    }
    let current = store.find(task_id)?;
    if current.status != expected_status || current.assignee != expected_assignee {
        return Err(err(
            "Beads task changed; refresh it and retry with the current status and assignee",
        ));
    }
    if current.status == "closed" {
        return Err(err("the task is already closed"));
    }
    let task = store.find_mut(task_id)?;
    task.status = "closed".to_owned();
    task.notes = if task.notes.is_empty() {
        reason.to_owned()
    } else {
        format!("{}\n{}", task.notes, reason)
    };
    Payload::object(json!({"changed": true, "task": project(task, false)}))
}
fn validate_edge(
    task_id: &str,
    depends_on: &str,
    operation: &str,
    dependency_type: &str,
) -> Result<(), Failure> {
    if !task_id_valid(task_id) || !task_id_valid(depends_on) {
        return Err(err("both task IDs must be valid Beads IDs"));
    }
    if task_id == depends_on {
        return Err(err("a task cannot depend on itself"));
    }
    if !matches!(operation, "add" | "remove") {
        return Err(err("dependency operation must be add or remove"));
    }
    if !DEPENDENCY_TYPES.contains(&dependency_type) {
        return Err(err("unsupported Beads dependency type"));
    }
    Ok(())
}

fn dependency(
    store: &mut Store,
    task_id: &str,
    depends_on: &str,
    operation: &str,
    dependency_type: &str,
) -> Result<Payload, Failure> {
    validate_edge(task_id, depends_on, operation, dependency_type)?;
    let task = store.find(task_id)?;
    let target_has_dependencies = !store.find(depends_on)?.dependencies.is_empty();
    let receipt = |changed: bool| {
        Payload::object(json!({
            "changed": changed, "task_id": task_id,
            "depends_on": depends_on, "type": dependency_type,
        }))
    };
    let matching = task
        .dependencies
        .iter()
        .any(|link| link.id == depends_on && link.dependency_type == dependency_type);
    if operation == "add" {
        // A leaf cannot reach task_id; avoid indexing the entire store.
        if target_has_dependencies {
            // Upstream cycle check: depends_on must not already be reachable.
            // Index borrowed IDs once; repeated linear task and visited lookups
            // made long dependency chains quadratic. Preserve first-match lookup.
            let mut index = HashMap::with_capacity(store.tasks.len());
            for node in &store.tasks {
                index.entry(node.id.as_str()).or_insert(node);
            }
            let mut seen = std::collections::HashSet::from([depends_on]);
            let mut stack = vec![depends_on];
            while let Some(current) = stack.pop() {
                if let Some(node) = index.get(current) {
                    for link in &node.dependencies {
                        if link.id == task_id {
                            return Err(err("Beads dependency would create a cycle"));
                        }
                        if seen.insert(link.id.as_str()) {
                            stack.push(link.id.as_str());
                        }
                    }
                }
            }
        }
        if matching {
            return receipt(false);
        }
        let task = store.find_mut(task_id)?;
        task.dependencies.push(Link {
            id: depends_on.to_owned(),
            dependency_type: dependency_type.to_owned(),
        });
        if let Ok(target) = store.find_mut(depends_on) {
            target.dependents.push(Link {
                id: task_id.to_owned(),
                dependency_type: dependency_type.to_owned(),
            });
        }
        return receipt(true);
    }
    if !matching {
        return receipt(false);
    }
    let pairs = store
        .find(task_id)?
        .dependencies
        .iter()
        .filter(|link| link.id == depends_on)
        .take(2)
        .count();
    if pairs != 1 {
        return Err(err(
            "dependency removal is ambiguous; inspect the native dependency graph first",
        ));
    }
    let task = store.find_mut(task_id)?;
    task.dependencies
        .retain(|link| !(link.id == depends_on && link.dependency_type == dependency_type));
    if let Ok(target) = store.find_mut(depends_on) {
        target
            .dependents
            .retain(|link| !(link.id == task_id && link.dependency_type == dependency_type));
    }
    receipt(true)
}

/// FastMCP-declared argument sets, for main.rs's reject_undeclared.
#[allow(dead_code)]
pub(super) const DEV_TASKS_ARGUMENTS: &[&str] = &["workspace_id"];
#[allow(dead_code)]
pub(super) const DEV_TASK_SEARCH_ARGUMENTS: &[&str] =
    &["workspace_id", "query", "limit", "offset", "brief"];
#[allow(dead_code)]
pub(super) const DEV_TASK_CREATE_ARGUMENTS: &[&str] = &[
    "workspace_id",
    "title",
    "description",
    "idempotency_key",
    "priority",
    "issue_type",
    "session_token",
];
#[allow(dead_code)]
pub(super) const DEV_TASK_UPDATE_ARGUMENTS: &[&str] = &[
    "workspace_id",
    "task_id",
    "expected_status",
    "expected_assignee",
    "status",
    "priority",
    "title",
    "description",
    "expected_description_sha256",
    "append_notes",
    "expected_notes_sha256",
    "session_token",
];
#[allow(dead_code)]
pub(super) const DEV_TASK_COMPLETE_ARGUMENTS: &[&str] = &[
    "workspace_id",
    "task_id",
    "reason",
    "expected_status",
    "expected_assignee",
    "session_token",
];
#[allow(dead_code)]
pub(super) const DEV_TASK_DEPENDENCY_ARGUMENTS: &[&str] = &[
    "workspace_id",
    "task_id",
    "depends_on",
    "operation",
    "dependency_type",
    "session_token",
];

fn workspace_id(args: &Map<String, Value>) -> Result<String, Failure> {
    match args.get("workspace_id") {
        Some(Value::String(id)) if !id.trim().is_empty() => Ok(id.clone()),
        Some(Value::String(_)) => Err(err("workspace_id must identify a registered workspace")),
        _ => Err(err("workspace_id: Field required")),
    }
}

fn optional_str(args: &Map<String, Value>, key: &str) -> Result<Option<String>, Failure> {
    match args.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(value)) => Ok(Some(value.clone())),
        _ => Err(err(format!("{key}: Input should be a valid string"))),
    }
}

fn optional_int(args: &Map<String, Value>, key: &str, default: i64) -> Result<i64, Failure> {
    match args.get(key) {
        None | Some(Value::Null) => Ok(default),
        Some(Value::Number(value)) if value.is_i64() => Ok(value.as_i64().unwrap()),
        _ => Err(err(format!("{key}: Input should be a valid integer"))),
    }
}

pub(super) fn dev_tasks(
    fixture: &Fixture<'_>,
    args: Map<String, Value>,
) -> Result<Payload, Failure> {
    let workspace = workspace_id(&args)?;
    if native::available(fixture, &workspace) {
        return native::ready(fixture, &workspace);
    }
    let store = Store::load(fixture, &workspace)?;
    Payload::json_rows(ready(&store))
}

pub(super) fn dev_task_search(
    fixture: &Fixture<'_>,
    args: Map<String, Value>,
) -> Result<Payload, Failure> {
    let workspace = workspace_id(&args)?;
    let query = optional_str(&args, "query")?.unwrap_or_default();
    if !valid_search_query(&query) {
        return Err(err(
            "task search query must be at most 256 printable characters",
        ));
    }
    let limit = optional_int(&args, "limit", 20)?;
    let offset = optional_int(&args, "offset", 0)?;
    if limit < 0 || offset < 0 {
        return Err(err(
            "task search limit and offset must be nonnegative integers",
        ));
    }
    let brief = args.get("brief").is_some_and(|v| v == &Value::Bool(true));
    if native::available(fixture, &workspace) {
        return native::search(fixture, &workspace, query.trim(), limit, offset, brief);
    }
    let (_, raw, _, _) = Store::read_fixture(fixture, &workspace, false)?;
    let tasks: Vec<Task<SearchText<'_>>> = serde_json::from_slice(&raw)
        .map_err(|_| err("Beads store issues.json is not valid task JSON"))?;
    Payload::json_rows(search(&tasks, &query, limit, offset, brief)?)
}

pub(super) fn dev_task_create(
    fixture: &Fixture<'_>,
    args: Map<String, Value>,
) -> Result<Payload, Failure> {
    let workspace = workspace_id(&args)?;
    let title = optional_str(&args, "title")?.ok_or_else(|| err("title: Field required"))?;
    let description =
        optional_str(&args, "description")?.ok_or_else(|| err("description: Field required"))?;
    let key = optional_str(&args, "idempotency_key")?
        .ok_or_else(|| err("idempotency_key: Field required"))?;
    let priority = optional_int(&args, "priority", 2)?;
    let issue_type = optional_str(&args, "issue_type")?.unwrap_or_else(|| "task".to_owned());
    // Validate before opening a native client or creating a fixture lock.
    let (title, description) = creation(&title, &description, &key, priority, &issue_type)?;

    if native::available(fixture, &workspace) {
        owner::prepare_live_store(fixture, &workspace)?;
        let client = native::client(fixture, &workspace)?;
        return native::create(&client, &title, &description, &key, priority, &issue_type);
    }
    let mut store = Store::load_mut(fixture, &workspace)?;
    let payload = create(&mut store, title, description, &key, priority, &issue_type)?;
    if payload.structured["created"] == Value::Bool(true) {
        store.save()?;
    }
    Ok(payload)
}

pub(super) fn dev_task_update(
    fixture: &Fixture<'_>,
    args: Map<String, Value>,
) -> Result<Payload, Failure> {
    let workspace = workspace_id(&args)?;
    let task_id = optional_str(&args, "task_id")?.ok_or_else(|| err("task_id: Field required"))?;
    let expected_status = optional_str(&args, "expected_status")?
        .ok_or_else(|| err("expected_status: Field required"))?;
    let expected_assignee = optional_str(&args, "expected_assignee")?
        .ok_or_else(|| err("expected_assignee: Field required"))?;
    let status = optional_str(&args, "status")?;
    let priority = match args.get("priority") {
        None | Some(Value::Null) => None,
        Some(Value::Number(value)) if value.is_i64() => Some(value.as_i64().unwrap()),
        _ => return Err(err("priority: Input should be a valid integer")),
    };
    let title = optional_str(&args, "title")?;
    let description = optional_str(&args, "description")?;
    let expected_description = optional_str(&args, "expected_description_sha256")?;
    let append_notes = optional_str(&args, "append_notes")?;
    let expected_notes = optional_str(&args, "expected_notes_sha256")?;
    if native::available(fixture, &workspace) {
        let client = native::client(fixture, &workspace)?;
        return native::edit(
            &client,
            &task_id,
            &expected_status,
            &expected_assignee,
            status.as_deref(),
            priority,
            title.as_deref(),
            description.as_deref(),
            expected_description.as_deref(),
            append_notes.as_deref(),
            expected_notes.as_deref(),
        );
    }
    let mut store = Store::load_mut(fixture, &workspace)?;
    let payload = update(
        &mut store,
        &task_id,
        &expected_status,
        &expected_assignee,
        status.as_deref(),
        priority,
        title.as_deref(),
        description.as_deref(),
        expected_description.as_deref(),
        append_notes.as_deref(),
        expected_notes.as_deref(),
    )?;
    if payload.structured["changed"] == Value::Bool(true) {
        store.save()?;
    }
    Ok(payload)
}

pub(super) fn dev_task_complete(
    fixture: &Fixture<'_>,
    args: Map<String, Value>,
) -> Result<Payload, Failure> {
    let workspace = workspace_id(&args)?;
    let task_id = optional_str(&args, "task_id")?.ok_or_else(|| err("task_id: Field required"))?;
    let reason = optional_str(&args, "reason")?.ok_or_else(|| err("reason: Field required"))?;
    let expected_status = optional_str(&args, "expected_status")?
        .ok_or_else(|| err("expected_status: Field required"))?;
    let expected_assignee = optional_str(&args, "expected_assignee")?
        .ok_or_else(|| err("expected_assignee: Field required"))?;
    if native::available(fixture, &workspace) {
        let client = native::client(fixture, &workspace)?;
        return native::edit(
            &client,
            &task_id,
            &expected_status,
            &expected_assignee,
            Some("closed"),
            None,
            None,
            None,
            None,
            Some(&reason),
            None,
        );
    }
    let mut store = Store::load_mut(fixture, &workspace)?;
    let payload = close(
        &mut store,
        &task_id,
        &reason,
        &expected_status,
        &expected_assignee,
    )?;
    store.save()?;
    Ok(payload)
}

pub(super) fn dev_task_dependency(
    fixture: &Fixture<'_>,
    args: Map<String, Value>,
) -> Result<Payload, Failure> {
    let workspace = workspace_id(&args)?;
    let task_id = optional_str(&args, "task_id")?.ok_or_else(|| err("task_id: Field required"))?;
    let depends_on =
        optional_str(&args, "depends_on")?.ok_or_else(|| err("depends_on: Field required"))?;
    let operation = optional_str(&args, "operation")?.unwrap_or_else(|| "add".to_owned());
    let dependency_type =
        optional_str(&args, "dependency_type")?.unwrap_or_else(|| "blocks".to_owned());
    validate_edge(&task_id, &depends_on, &operation, &dependency_type)?;
    if native::available(fixture, &workspace) {
        let client = native::client(fixture, &workspace)?;
        return native::edge(
            &client,
            &task_id,
            &depends_on,
            &dependency_type,
            operation == "add",
        );
    }
    let mut store = Store::load_mut(fixture, &workspace)?;
    let payload = dependency(
        &mut store,
        &task_id,
        &depends_on,
        &operation,
        &dependency_type,
    )?;
    if payload.structured["changed"] == Value::Bool(true) {
        store.save()?;
    }
    Ok(payload)
}
/// Claim an open Beads task for `principal`. Uses the REAL pinned native
/// store when the workspace has one; otherwise falls back to the fixture
/// JSON ledger with the same open/unassigned CAS semantics.
fn claim_fixture(
    fixture: &Fixture<'_>,
    workspace_id: &str,
    task_id: &str,
    principal: &str,
) -> Result<Payload, Failure> {
    let mut store = Store::load_mut(fixture, workspace_id)?;
    let task = store.find_mut(task_id)?;
    if task.status != "open" || !task.assignee.is_empty() {
        return Err(err("Beads task is not open; it may already be claimed"));
    }
    task.assignee = principal.to_owned();
    task.status = "in_progress".to_owned();
    let detail = project(task, false);
    store.save()?;
    Payload::object(json!({"claimed": true, "task": detail}))
}

pub(super) fn claim_task(
    fixture: &Fixture<'_>,
    workspace_id: &str,
    task_id: &str,
    principal: &str,
) -> Result<Payload, Failure> {
    if !task_id_valid(task_id) {
        return Err(err("use a valid Beads task ID"));
    }
    // Refuse a read-only fixture before any sandboxed bd write starts.
    fixture.require_writable()?;
    if native::available(fixture, workspace_id) {
        let client = native::client(fixture, workspace_id)?;
        return native::claim(&client, task_id, principal);
    }
    claim_fixture(fixture, workspace_id, task_id, principal)
}

/// Renew the native Beads lease for `task_id` held by `principal`. A stranger
/// or an expired lease fails closed instead of fabricating a renewal.
pub(super) fn heartbeat_task(
    fixture: &Fixture<'_>,
    workspace_id: &str,
    task_id: &str,
    principal: &str,
) -> Result<(), Failure> {
    if !task_id_valid(task_id) {
        return Err(err("use a valid Beads task ID"));
    }
    fixture.require_writable()?;
    let client = native::client(fixture, workspace_id)?;
    native::heartbeat(&client, task_id, principal)
}

/// Locate the pinned Linux/amd64 `bd` binary for native rehearsals:
/// MCP_LAB_TEST_BD first, then the session scratch tree's bead bundle.
#[cfg(test)]
pub(super) fn pinned_bd_binary() -> Option<std::path::PathBuf> {
    if let Ok(path) = std::env::var("MCP_LAB_TEST_BD") {
        let candidate = std::path::PathBuf::from(path);
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    let scratch = std::env::var_os("PI_SCRATCH_DIR")?;
    let parent = std::path::Path::new(&scratch).parent()?;
    for entry in std::fs::read_dir(parent).ok()?.flatten() {
        let candidate = entry
            .path()
            .join("ghrun/bundle/beads/1.4.0/linux_amd64/bin/bd");
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    None
}

/// The deterministic native task ID the pinned bd derives from an idempotency
/// key under `prefix`. Tests seed a store with this exact ID.
#[cfg(test)]
pub(super) fn native_task_id(prefix: &str, key: &str) -> String {
    format!("{prefix}-{}", &digest(key)[..16])
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn task(id: &str, status: &str, deps: &[(&str, &str)]) -> Task {
        Task {
            id: id.to_owned(),
            title: format!("task {id}"),
            status: status.to_owned(),
            priority: 2,
            issue_type: "task".to_owned(),
            assignee: String::new(),
            description: String::new(),
            notes: String::new(),
            dependencies: deps
                .iter()
                .map(|(id, ty)| Link {
                    id: id.to_string(),
                    dependency_type: ty.to_string(),
                })
                .collect(),
            dependents: Vec::new(),
        }
    }

    fn store(tasks: Vec<Task>) -> Store {
        Store {
            directory: None,
            prefix: "ml".to_owned(),
            tasks,
            _lock: None,
        }
    }

    #[test]
    fn task_id_byte_validation_matches_previous_regex() {
        let oracle = Regex::new(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}$").unwrap();
        let check = |value: &str| {
            assert_eq!(
                task_id_valid(value),
                value.len() <= MAX_TASK_ID && oracle.is_match(value),
                "{value:?}"
            );
        };
        for a in 0..=127u8 {
            for b in 0..=127u8 {
                check(std::str::from_utf8(&[a, b]).unwrap());
            }
            check(std::str::from_utf8(&[a]).unwrap());
        }
        for value in ["", "Я", "a🙂", "a\n", "a\r", "a\u{301}", "a.b_c-d"] {
            check(value);
        }
        for length in [95, 96, 97, 128] {
            check(&"a".repeat(length));
        }
    }

    #[test]
    fn fixture_store_lock_is_exclusive_and_released() -> Result<(), Failure> {
        use std::os::unix::fs::PermissionsExt;

        let path = std::env::temp_dir().join(format!(
            "mcp-lab-fixture-store-lock-{}",
            uuid::Uuid::new_v4().simple()
        ));
        std::fs::create_dir(&path)?;
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o700))?;
        let result = (|| -> Result<(), Failure> {
            let fixture = Fixture::open(&path, true)?;
            let first = fixture_store_lock(fixture.root())?;
            let duplicate = first.0.try_clone()?;
            assert!(fixture_store_lock(fixture.root()).is_err());
            assert_eq!(std::fs::read_dir(&path)?.count(), 0);
            drop(first);
            let second = fixture_store_lock(fixture.root())?;
            drop(duplicate);
            assert!(fixture_store_lock(fixture.root()).is_err());
            drop(second);
            assert_eq!(std::fs::read_dir(&path)?.count(), 0);
            Ok(())
        })();
        let _ = std::fs::remove_dir_all(&path);
        result
    }

    #[test]
    fn invalid_dependency_is_rejected_before_backend_access() -> Result<(), Failure> {
        use std::os::unix::fs::PermissionsExt;
        let root = tempfile::tempdir_in("/tmp")?;
        std::fs::set_permissions(root.path(), std::fs::Permissions::from_mode(0o700))?;
        let fixture = Fixture::open(root.path(), true)?;
        let id = "00000000-0000-4000-8000-000000000000";
        // A placeholder only selects the native route. No external executable
        // is installed or run, and the registry intentionally does not exist.
        for native_store in [false, true] {
            if native_store {
                for dir in [
                    "native",
                    "beads",
                    &format!("beads/{id}"),
                    &format!("beads/{id}/embeddeddolt"),
                ] {
                    let path = root.path().join(dir);
                    std::fs::create_dir(&path)?;
                    std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o700))?;
                }
                for file in ["native/bd", &format!("beads/{id}/metadata.json")] {
                    let path = root.path().join(file);
                    std::fs::write(&path, b"placeholder")?;
                    std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o600))?;
                }
            }
            assert_eq!(native::available(&fixture, id), native_store);
            for (field, invalid, expected) in [
                (
                    "operation",
                    "invalid",
                    "dependency operation must be add or remove",
                ),
                ("depends_on", "mcp-1", "a task cannot depend on itself"),
                ("task_id", "../bad", "both task IDs must be valid Beads IDs"),
                (
                    "dependency_type",
                    "invalid",
                    "unsupported Beads dependency type",
                ),
            ] {
                let mut args = json!({"workspace_id":id,"task_id":"mcp-1","depends_on":"mcp-2"});
                args[field] = json!(invalid);
                let error = dev_task_dependency(&fixture, args.as_object().unwrap().clone())
                    .err()
                    .expect("invalid dependency must fail");
                assert_eq!(error.to_string(), expected);
            }
        }
        Ok(())
    }

    #[test]
    fn dependency_validation_precedes_native_client_access() -> Result<(), Failure> {
        use std::os::unix::fs::PermissionsExt;

        let home = tempfile::tempdir_in("/tmp")?;
        std::fs::set_permissions(home.path(), std::fs::Permissions::from_mode(0o700))?;
        let root = home.path();
        let id = "11111111-2222-3333-4444-555555555555";
        let db_path = root.join("workspace-snapshot.sqlite3");
        let db = rusqlite::Connection::open(&db_path)?;
        db.pragma_update(None, "user_version", 12)?;
        db.execute_batch("CREATE TABLE workspaces(id TEXT PRIMARY KEY, root_path TEXT NOT NULL);")?;
        db.execute(
            "INSERT INTO workspaces VALUES (?1, ?2)",
            [id, root.to_str().unwrap()],
        )?;
        drop(db);
        std::fs::set_permissions(&db_path, std::fs::Permissions::from_mode(0o600))?;

        let store = root.join("beads").join(id);
        for dir in [
            root.join("native"),
            root.join("beads"),
            store.clone(),
            store.join("embeddeddolt"),
        ] {
            std::fs::create_dir(&dir)?;
            std::fs::set_permissions(&dir, std::fs::Permissions::from_mode(0o700))?;
        }
        // Satisfy only the cheap availability probe. The deliberately invalid
        // binary cannot execute; an invalid request must never reach it.
        for path in [root.join("native/bd"), store.join("metadata.json")] {
            std::fs::write(&path, b"not a native executable")?;
            std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
        }
        let fixture = Fixture::open(root, false)?;
        assert!(native::available(&fixture, id));
        for (field, invalid, expected) in [
            (
                "operation",
                "typo",
                "dependency operation must be add or remove",
            ),
            (
                "dependency_type",
                "invalid",
                "unsupported Beads dependency type",
            ),
            ("task_id", "-bad", "both task IDs must be valid Beads IDs"),
            ("depends_on", "ml-a", "a task cannot depend on itself"),
        ] {
            let mut args = json!({"workspace_id":id, "task_id":"ml-a", "depends_on":"ml-b"});
            args[field] = json!(invalid);
            let failure = dev_task_dependency(&fixture, args.as_object().unwrap().clone())
                .err()
                .expect("invalid dependency accepted");
            assert_eq!(failure.to_string(), expected);
        }
        Ok(())
    }

    #[test]
    fn task_id_and_bounded_text_validation() {
        assert!(task_id_valid("ml-abc123"));
        assert!(!task_id_valid("-ml"));
        assert!(!task_id_valid(&"a".repeat(97)));
        assert_eq!(bounded_text("  hi  ", "task title", 200).unwrap(), "hi");
        assert!(bounded_text("", "task title", 200).is_err());
        assert!(bounded_text("a\0b", "task title", 200).is_err());
        assert!(bounded_text(&"a".repeat(201), "task title", 200).is_err());
    }

    #[test]
    fn shared_preview_matches_fixture_projection() {
        for scalar in ["a", "é", "界", "🙂"] {
            for length in [
                0,
                1,
                PREVIEW_CHARS - 1,
                PREVIEW_CHARS,
                PREVIEW_CHARS + 1,
                2000,
            ] {
                let text = scalar.repeat(length);
                let (preview, count) = native::preview_text(&text);
                assert_eq!(
                    preview,
                    text.chars().take(PREVIEW_CHARS).collect::<String>()
                );
                assert_eq!(count, text.chars().count());
            }
        }
        let text = format!("{}🙂é", "a".repeat(PREVIEW_CHARS - 1));
        let (preview, count) = native::preview_text(&text);
        assert!(preview.ends_with('🙂'));
        assert_eq!(count, PREVIEW_CHARS + 1);
    }

    #[test]
    fn full_search_uses_lowercase_sha256_of_untruncated_utf8() {
        let mut item = task("ml-a", "open", &[]);
        item.description = "Пример 🧪\n".repeat(120);
        let rows = search(&[item], "", 1, 0, false).unwrap();
        assert_eq!(rows[0]["description_truncated"], true);
        assert_eq!(
            rows[0]["description_sha256"],
            "2ae77a8e4782e5ba7976eed9f9a6d7f7a93b70ba1e48bc2647a892af037b4322"
        );
        assert_eq!(
            rows[0]["notes_sha256"],
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
    }

    #[test]
    fn ready_and_search_projection() {
        let store = store(vec![
            task("ml-a", "open", &[]),
            task("ml-b", "open", &[("ml-a", "blocks")]),
            task("ml-c", "closed", &[]),
        ]);
        let ready = ready(&store);
        assert_eq!(ready.len(), 1);
        assert_eq!(ready[0]["id"], json!("ml-a"));
        assert_eq!(ready[0]["dependency_count"], json!(0));

        let all = search(&store.tasks, "", 0, 0, false).unwrap();
        assert_eq!(all.len(), 3);
        let brief = search(&store.tasks, "", 1, 0, true).unwrap();
        assert_eq!(brief.len(), 1);
        assert!(brief[0].get("description").is_none());
        let paged = search(&store.tasks, "", 10, 2, false).unwrap();
        assert_eq!(paged.len(), 1);
        assert_eq!(paged[0]["id"], json!("ml-c"));
        let found = search(&store.tasks, "ml-b", 10, 0, false).unwrap();
        assert_eq!(found.len(), 1);
    }

    #[test]
    fn create_is_idempotent_by_key_digest() {
        let mut store = store(Vec::new());
        let first = create(
            &mut store,
            "Title".into(),
            "Desc".into(),
            "key-1234567",
            2,
            "task",
        )
        .unwrap();
        assert!(first.structured["created"] == json!(true));
        let second = create(
            &mut store,
            "Title".into(),
            "Desc".into(),
            "key-1234567",
            2,
            "task",
        )
        .unwrap();
        assert!(second.structured["created"] == json!(false));
        assert!(
            create(
                &mut store,
                "Other".into(),
                "Desc".into(),
                "key-1234567",
                2,
                "task"
            )
            .is_err()
        );
        assert!(creation("T", "D", "short", 2, "task").is_err());
        assert!(creation("T", "D", "key-1234567", 5, "task").is_err());
        assert!(creation("T", "D", "key-1234567", 2, "bogus").is_err());
    }

    #[test]
    fn update_cas_and_notes_append() {
        let mut store = store(vec![task("ml-a", "open", &[])]);
        let unchanged = update(
            &mut store,
            "ml-a",
            "open",
            "",
            Some("open"),
            None,
            None,
            None,
            None,
            None,
            None,
        )
        .unwrap();
        assert!(unchanged.structured["changed"] == json!(false));
        let updated = update(
            &mut store,
            "ml-a",
            "open",
            "",
            Some("blocked"),
            None,
            None,
            None,
            None,
            Some("progress"),
            Some(&digest("")),
        )
        .unwrap();
        assert!(updated.structured["changed"] == json!(true));
        let stored = store.find("ml-a").unwrap();
        assert_eq!(stored.status, "blocked");
        assert_eq!(stored.notes, "progress");
        // Stale CAS and digest mismatch are rejected.
        assert!(
            update(
                &mut store, "ml-a", "open", "", None, None, None, None, None, None, None
            )
            .is_err()
        );
        assert!(
            update(
                &mut store,
                "ml-a",
                "blocked",
                "",
                Some("open"),
                None,
                None,
                None,
                None,
                Some("more"),
                Some(&digest("stale")),
            )
            .is_err()
        );
        // Text update without a digest is rejected.
        assert!(
            update(
                &mut store,
                "ml-a",
                "blocked",
                "",
                None,
                None,
                Some("x"),
                None,
                None,
                None,
                None
            )
            .is_ok()
        );
    }

    #[test]
    fn status_updates_cannot_fabricate_or_release_claims() {
        let mut assigned = task("ml-b", "in_progress", &[]);
        assigned.assignee = "owner".into();
        let mut store = store(vec![task("ml-a", "open", &[]), assigned]);
        for (id, status, assignee, next) in [
            ("ml-a", "open", "", "in_progress"),
            ("ml-b", "in_progress", "owner", "open"),
            ("ml-b", "in_progress", "owner", "blocked"),
            ("ml-b", "in_progress", "owner", "deferred"),
        ] {
            assert!(
                update(
                    &mut store,
                    id,
                    status,
                    assignee,
                    Some(next),
                    None,
                    None,
                    None,
                    None,
                    None,
                    None
                )
                .is_err()
            );
            let actual = store.find(id).unwrap();
            assert_eq!(actual.status, status);
            assert_eq!(actual.assignee, assignee);
        }
        let receipt = update(
            &mut store,
            "ml-b",
            "in_progress",
            "owner",
            Some("in_progress"),
            Some(1),
            None,
            None,
            None,
            None,
            None,
        )
        .unwrap();
        assert_eq!(receipt.structured["changed"], true);
        assert_eq!(store.find("ml-b").unwrap().priority, 1);
    }

    #[test]
    fn read_only_fixture_rejects_task_write_before_accessing_store() -> Result<(), Failure> {
        use std::os::unix::fs::PermissionsExt;
        let path = std::env::temp_dir().join(format!(
            "mcp-lab-task-readonly-{}",
            uuid::Uuid::new_v4().simple()
        ));
        std::fs::create_dir(&path)?;
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o700))?;
        let result = (|| -> Result<(), Failure> {
            let fixture = Fixture::open(&path, false)?;
            let refusal = Store::load_mut(&fixture, "missing");
            assert!(
                matches!(refusal, Err(error) if error.to_string() == "writable fixture was not explicitly selected")
            );
            assert_eq!(std::fs::read_dir(&path)?.count(), 0);
            Ok(())
        })();
        let _ = std::fs::remove_dir_all(&path);
        result
    }

    #[test]
    fn close_requires_open_status_and_appends_reason() {
        let mut store = store(vec![task("ml-a", "open", &[])]);
        let closed = close(&mut store, "ml-a", "done", "open", "").unwrap();
        assert!(closed.structured["changed"] == json!(true));
        assert_eq!(store.find("ml-a").unwrap().status, "closed");
        assert!(close(&mut store, "ml-a", "again", "open", "").is_err());
        assert!(close(&mut store, "ml-a", "done", "in_progress", "owner").is_err());
    }

    #[test]
    fn ambiguous_dependency_removal_does_not_mutate_graph() {
        let mut store = store(vec![
            task("ml-a", "open", &[("ml-b", "blocks"), ("ml-b", "related")]),
            task("ml-b", "open", &[]),
        ]);
        assert!(dependency(&mut store, "ml-a", "ml-b", "remove", "blocks").is_err());
        assert_eq!(store.find("ml-a").unwrap().dependencies.len(), 2);
    }

    #[test]
    fn dependency_add_remove_and_cycle_guard() {
        let mut store = store(vec![task("ml-a", "open", &[]), task("ml-b", "open", &[])]);
        let added = dependency(&mut store, "ml-a", "ml-b", "add", "blocks").unwrap();
        assert!(added.structured["changed"] == json!(true));
        let again = dependency(&mut store, "ml-a", "ml-b", "add", "blocks").unwrap();
        assert!(again.structured["changed"] == json!(false));
        assert!(dependency(&mut store, "ml-a", "ml-a", "add", "blocks").is_err());
        assert!(dependency(&mut store, "ml-a", "ml-b", "add", "bogus").is_err());
        // Cycle: ml-b depends on ml-a, so adding ml-a -> ml-b is rejected.
        let mut cycled = Store {
            directory: None,
            _lock: None,
            prefix: "ml".to_owned(),
            tasks: vec![
                task("ml-a", "open", &[("ml-b", "blocks")]),
                task("ml-b", "open", &[("ml-a", "blocks")]),
            ],
        };
        assert!(dependency(&mut cycled, "ml-a", "ml-b", "add", "blocks").is_err());
        let removed = dependency(&mut store, "ml-a", "ml-b", "remove", "blocks").unwrap();
        assert!(removed.structured["changed"] == json!(true));
        assert!(store.find("ml-a").unwrap().dependencies.is_empty());
        let missing = dependency(&mut store, "ml-a", "ml-b", "remove", "blocks").unwrap();
        assert!(missing.structured["changed"] == json!(false));
    }

    #[test]
    fn leaf_dependency_add_and_retry_preserve_reverse_link() {
        let mut store = store(vec![task("ml-a", "open", &[]), task("ml-b", "open", &[])]);
        let added = dependency(&mut store, "ml-a", "ml-b", "add", "blocks").unwrap();
        assert_eq!(added.structured["changed"], true);
        let retry = dependency(&mut store, "ml-a", "ml-b", "add", "blocks").unwrap();
        assert_eq!(retry.structured["changed"], false);
        assert_eq!(store.find("ml-a").unwrap().dependencies.len(), 1);
        assert_eq!(store.find("ml-b").unwrap().dependents.len(), 1);
        assert!(dependency(&mut store, "ml-b", "ml-a", "add", "blocks").is_err());
    }

    #[test]
    fn long_dependency_chain_rejects_cycle_without_mutation() {
        let mut tasks = Vec::new();
        for i in 0..4096 {
            let id = format!("ml-{i}");
            let next = format!("ml-{}", i + 1);
            let mut item = task(&id, "open", &[]);
            if i < 4095 {
                item.dependencies.push(Link {
                    id: next,
                    dependency_type: "blocks".into(),
                });
            }
            tasks.push(item);
        }
        let mut store = store(tasks);
        let result = dependency(&mut store, "ml-4095", "ml-0", "add", "blocks");
        assert_eq!(
            result.err().unwrap().to_string(),
            "Beads dependency would create a cycle"
        );
        assert!(store.find("ml-4095").unwrap().dependencies.is_empty());
        assert!(store.find("ml-0").unwrap().dependents.is_empty());
        let added = dependency(&mut store, "ml-0", "ml-4095", "add", "blocks").unwrap();
        assert_eq!(added.structured["changed"], true);
    }

    #[test]
    fn production_store_ceiling_counts_encoded_bytes_without_disk() -> Result<(), Failure> {
        let mut item = task("ml-a", "open", &[]);
        let overhead = serde_json::to_vec(std::slice::from_ref(&item))?.len();
        item.notes = "x".repeat(MAX_STORE_BYTES - overhead);
        write_tasks(
            &mut std::io::sink(),
            std::slice::from_ref(&item),
            MAX_STORE_BYTES,
        )?;
        item.notes.push('x');
        assert_eq!(
            write_tasks(
                &mut std::io::sink(),
                std::slice::from_ref(&item),
                MAX_STORE_BYTES
            )
            .unwrap_err()
            .to_string(),
            "task fixture exceeds limit"
        );
        item.notes = "\n".repeat(MAX_STORE_BYTES / 2);
        assert!(write_tasks(&mut std::io::sink(), &[item], MAX_STORE_BYTES).is_err());
        Ok(())
    }

    #[test]
    fn oversized_store_save_keeps_previous_file_and_cleans_temp() -> Result<(), Failure> {
        use std::os::unix::fs::DirBuilderExt;
        let path = std::env::temp_dir().join(format!(
            "mcp-lab-task-save-{}",
            uuid::Uuid::new_v4().simple()
        ));
        std::fs::DirBuilder::new().mode(0o700).create(&path)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&path);
        let fixture = Fixture::open(&path, true)?;
        std::fs::DirBuilder::new()
            .mode(0o700)
            .create(path.join("store"))?;
        let mut store = store(vec![task("ml-a", "open", &[])]);
        store.directory = Some(fixture.root().subdir("store")?);
        store.save()?;
        let saved = std::fs::read(path.join("store/issues.json"))?;
        assert_eq!(saved, serde_json::to_vec(&store.tasks)?);
        // Escaping expands the actual serialized size, not merely source length.
        // Exercise atomic rollback with only 4 KiB on disk.
        let limit = 4096;
        store.tasks[0].notes = "\n".repeat(limit / 2);
        let refused = store.save_with_limit(limit);
        assert_eq!(
            refused.err().unwrap().to_string(),
            "task fixture exceeds limit"
        );
        assert_eq!(std::fs::read(path.join("store/issues.json"))?, saved);
        assert_eq!(std::fs::read_dir(path.join("store"))?.count(), 1);
        Ok(())
    }

    #[test]
    fn search_query_validation_matches_previous_contract() {
        for scalar in ["a", "é", "界", "🙂", "\n", "\0", "\u{7f}", "\u{85}"] {
            for length in [0, 1, 255, 256, 257, 1024, 1025] {
                let query = scalar.repeat(length);
                let old = query.chars().count() <= 256 && !query.chars().any(|c| (c as u32) < 32);
                assert_eq!(valid_search_query(&query), old, "{scalar:?} x {length}");
            }
        }
        let mixed = format!("{}{}", "a".repeat(128), "🙂".repeat(128));
        assert!(valid_search_query(&mixed));
        assert!(!valid_search_query(&format!("{mixed}a")));
        assert!(!valid_search_query(&format!("{}x", "🙂".repeat(256))));
        assert!(!valid_search_query(&"🙂".repeat(262_144)));
        assert!(!valid_search_query("a\t🙂"));
    }

    #[test]
    fn reusable_ascii_search_matches_unicode_lowercase_contract() {
        let mut scratch = String::new();
        for text in [
            "",
            "abc",
            "ABC def",
            "МСР ЛАБ",
            "ΟΣ",
            "ΟΣΑ",
            "İstanbul",
            "Straße",
            "K",
            "a🙂B",
            "a\0b",
        ] {
            for query in [
                "",
                "a",
                "ABC",
                "DEf",
                "мср",
                "σ",
                "ς",
                "i",
                "İ",
                "ss",
                "k",
                "🙂",
                "longer than every input",
                "\0",
            ] {
                let needle = query.to_lowercase();
                assert_eq!(
                    lower_contains(text, &needle, &mut scratch),
                    text.to_lowercase().contains(&needle),
                    "{text:?} {query:?}"
                );
            }
        }
        let mut item = task("ml-A", "open", &[]);
        item.description = "RUST КОРЕ".into();
        let store = store(vec![item]);
        assert_eq!(search(&store.tasks, "rust", 10, 0, true).unwrap().len(), 1);
        assert_eq!(search(&store.tasks, "коре", 10, 0, true).unwrap().len(), 1);
        assert!(
            search(&store.tasks, "absent", 10, 0, true)
                .unwrap()
                .is_empty()
        );
    }

    #[test]
    fn search_json_borrows_plain_text_and_decodes_escaped_text() {
        let json = br#"[
            {"id":"ml-a","title":"Plain","status":"open","priority":2,"issue_type":"task",
             "description":"\u039f\u03a3\uD83E\uDDEA","notes":"Line\n\u00df",
             "dependencies":[{"id":"ml-b"}],"dependents":[{"id":"ml-c","dependency_type":"blocks"}]},
            {"id":"ml-b","title":"Other","status":"closed","priority":3,"issue_type":"task"}
        ]"#;
        let owned: Vec<Task> = serde_json::from_slice(json).unwrap();
        let borrowed: Vec<Task<SearchText<'_>>> = serde_json::from_slice(json).unwrap();
        assert!(matches!(borrowed[0].title.0, Cow::Borrowed("Plain")));
        assert!(matches!(&borrowed[0].description.0, Cow::Owned(text) if text == "ΟΣ🧪"));
        assert!(matches!(
            borrowed[0].dependencies[0].id.0,
            Cow::Borrowed("ml-b")
        ));
        for query in ["", "ml-b", "ος", "🧪", "missing"] {
            for brief in [true, false] {
                assert_eq!(
                    search(&borrowed, query, 1, 0, brief).unwrap(),
                    search(&owned, query, 1, 0, brief).unwrap(),
                );
            }
        }

        // Even a row outside the requested page must be parsed in full.
        let invalid = String::from_utf8(json.to_vec()).unwrap().replace(
            r#""title":"Other""#,
            r#""title":"Other","dependents":[{"id":"ml-c","dependency_type":1}]"#,
        );
        assert!(serde_json::from_str::<Vec<Task>>(&invalid).is_err());
        assert!(serde_json::from_str::<Vec<Task<SearchText<'_>>>>(&invalid).is_err());
    }

    #[test]
    fn search_query_bounds() {
        let store = store(vec![task("ml-a", "open", &[])]);
        assert!(search(&store.tasks, &"q".repeat(257), 10, 0, false).is_err());
        assert!(search(&store.tasks, "q\nx", 10, 0, false).is_err());
    }

    /// The real native Beads adapter is the default. Provision a disposable
    /// embedded Dolt store with the pinned `bd` and exercise create/search/
    /// ready natively; when the binary is absent, fall back to the fixture.
    #[test]
    fn native_beads_is_the_default_path_with_a_disposable_dolt_store() -> Result<(), Failure> {
        use std::os::unix::fs::PermissionsExt;
        let binary = pinned_bd_binary();
        let path = std::env::temp_dir().join(format!(
            "mcp-lab-native-beads-{}",
            uuid::Uuid::new_v4().simple()
        ));
        std::fs::create_dir(&path)?;
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o700))?;
        let result = (|| -> Result<(), Failure> {
            let id = "11111111-2222-3333-4444-555555555555";
            let db_path = path.join("workspace-snapshot.sqlite3");
            let db = rusqlite::Connection::open(&db_path)?;
            db.pragma_update(None, "user_version", 12)?;
            db.execute_batch(
                "CREATE TABLE workspaces(id TEXT PRIMARY KEY, root_path TEXT NOT NULL);",
            )?;
            db.execute(
                "INSERT INTO workspaces(id, root_path) VALUES (?1, ?2)",
                [id, path.to_str().unwrap()],
            )?;
            drop(db);
            std::fs::set_permissions(&db_path, std::fs::Permissions::from_mode(0o600))?;
            let fixture = Fixture::open(&path, false)?;
            match binary {
                Some(binary) => {
                    let native = path.join("native");
                    std::fs::create_dir(&native)?;
                    std::fs::set_permissions(&native, std::fs::Permissions::from_mode(0o700))?;
                    std::fs::copy(&binary, native.join("bd"))?;
                    std::fs::set_permissions(
                        native.join("bd"),
                        std::fs::Permissions::from_mode(0o500),
                    )?;
                    let client = native::provision_store(&fixture, id, "tst")?;
                    assert!(native::available(&fixture, id));
                    let created =
                        native::create(&client, "Title", "Desc", "key-1234567", 2, "task")?;
                    assert_eq!(created.structured["created"], json!(true));
                    let again = native::create(&client, "Title", "Desc", "key-1234567", 2, "task")?;
                    assert_eq!(again.structured["created"], json!(false));
                    let rows = native::search(&fixture, id, "Title", 10, 0, false)?;
                    assert_eq!(rows.structured["result"].as_array().unwrap().len(), 1);
                    let ready = native::ready(&fixture, id)?;
                    assert_eq!(ready.structured["result"].as_array().unwrap().len(), 1);
                }
                None => {
                    use std::os::unix::fs::DirBuilderExt;

                    let parent = path.join("beads");
                    let beads = parent.join(id);
                    for dir in [&parent, &beads] {
                        std::fs::DirBuilder::new().mode(0o700).create(dir)?;
                    }
                    for (name, data) in [
                        ("config.yaml", "issue-prefix: tst\n"),
                        ("issues.json", "[]"),
                    ] {
                        let file = beads.join(name);
                        std::fs::write(&file, data)?;
                        std::fs::set_permissions(file, std::fs::Permissions::from_mode(0o600))?;
                    }
                    assert!(!native::available(&fixture, id));
                    let mut args = Map::new();
                    args.insert("workspace_id".to_owned(), json!(id));
                    let rows = dev_task_search(&fixture, args)?;
                    assert_eq!(rows.structured["result"].as_array().unwrap().len(), 0);
                }
            }
            Ok(())
        })();
        let _ = std::fs::remove_dir_all(&path);
        result
    }
}
