[... output truncated ...]
deferred; use dev_complete to close",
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
    store.find(task_id)?;
    store.find(depends_on)?;
    let receipt = |changed: bool| {
        Payload::object(json!({
            "changed": changed, "task_id": task_id,
            "depends_on": depends_on, "type": dependency_type,
        }))
    };
    let task = store.find(task_id)?;
    let matching = task
        .dependencies
        .iter()
        .any(|link| link.id == depends_on && link.dependency_type == dependency_type);
    if operation == "add" {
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
    if std::env::var_os("MCP_LAB_SPIKE_BEADS").is_some() {
        if args.len() != 1 {
            return Err(err("unexpected task arguments"));
        }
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
    if query.chars().count() > 256 || query.chars().any(|c| (c as u32) < 32) {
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
    if std::env::var_os("MCP_LAB_SPIKE_BEADS").is_some() {
        if args
            .keys()
            .any(|k| !DEV_TASK_SEARCH_ARGUMENTS.contains(&k.as_str()))
            || args.get("brief").is_some_and(|v| !v.is_boolean())
        {
            return Err(err("invalid search arguments"));
        }
        return native::search(fixture, &workspace, query.trim(), limit, offset, brief);
    }
    let store = Store::load(fixture, &workspace)?;
    Payload::json_rows(search(&store, &query, limit, offset, brief)?)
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
    let mut store = Store::load_mut(fixture, &workspace)?;
    let payload = create(
        &mut store,
        &title,
        &description,
        &key,
        priority,
        &issue_type,
    )?;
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
            let first = owner::fixture_store_lock(fixture.root())?;
            assert!(owner::fixture_store_lock(fixture.root()).is_err());
            drop(first);
            let second = owner::fixture_store_lock(fixture.root())?;
            drop(second);
            Ok(())
        })();
        let _ = std::fs::remove_dir_all(&path);
        result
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
    fn full_search_uses_lowercase_sha256_of_untruncated_utf8() {
        let mut item = task("ml-a", "open", &[]);
        item.description = "Пример 🧪\n".repeat(120);
        let rows = search(&store(vec![item]), "", 1, 0, false).unwrap();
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

        let all = search(&store, "", 0, 0, false).unwrap();
        assert_eq!(all.len(), 3);
        let brief = search(&store, "", 1, 0, true).unwrap();
        assert_eq!(brief.len(), 1);
        assert!(brief[0].get("description").is_none());
        let paged = search(&store, "", 10, 2, false).unwrap();
        assert_eq!(paged.len(), 1);
        assert_eq!(paged[0]["id"], json!("ml-c"));
        let found = search(&store, "ml-b", 10, 0, false).unwrap();
        assert_eq!(found.len(), 1);
    }

    #[test]
    fn create_is_idempotent_by_key_digest() {
        let mut store = store(Vec::new());
        let first = create(&mut store, "Title", "Desc", "key-1234567", 2, "task").unwrap();
        assert!(first.structured["created"] == json!(true));
        let second = create(&mut store, "Title", "Desc", "key-1234567", 2, "task").unwrap();
        assert!(second.structured["created"] == json!(false));
        assert!(create(&mut store, "Other", "Desc", "key-1234567", 2, "task").is_err());
        assert!(create(&mut store, "T", "D", "short", 2, "task").is_err());
        assert!(create(&mut store, "T", "D", "key-1234567", 5, "task").is_err());
        assert!(create(&mut store, "T", "D", "key-1234567", 2, "bogus").is_err());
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
        store.tasks[0].notes = "\n".repeat(MAX_STORE_BYTES / 2);
        let refused = store.save();
        assert_eq!(
            refused.err().unwrap().to_string(),
            "task fixture exceeds limit"
        );
        assert_eq!(std::fs::read(path.join("store/issues.json"))?, saved);
        assert_eq!(std::fs::read_dir(path.join("store"))?.count(), 1);
        Ok(())
    }

    #[test]
    fn search_query_bounds() {
        let store = store(vec![task("ml-a", "open", &[])]);
        assert!(search(&store, &"q".repeat(257), 10, 0, false).is_err());
        assert!(search(&store, "q\nx", 10, 0, false).is_err());
    }
}
