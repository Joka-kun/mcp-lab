use super::{
    Args, Connection, Failure, Payload, err,
    native::{self, Access, Client, detail, text_value},
};
use crate::dev_tasks::{
    DEV_TASK_COMPLETE_ARGUMENTS, DEV_TASK_CREATE_ARGUMENTS, DEV_TASK_DEPENDENCY_ARGUMENTS,
    DEV_TASK_SEARCH_ARGUMENTS, DEV_TASK_UPDATE_ARGUMENTS, DEV_TASKS_ARGUMENTS, MAX_TASK_TEXT,
    MAX_TASK_TITLE, STATUSES, Store, bounded_text, creation, digest, task_id_valid, validate_edge,
};
use serde_json::{Value, json};

pub(super) enum Request<'a> {
    Ready,
    Search {
        query: &'a str,
        limit: i64,
        offset: i64,
        brief: bool,
    },
    Context {
        target: &'a str,
        field: Option<&'a str>,
        offset: usize,
        limit: usize,
    },
    Create {
        title: String,
        description: String,
        key: &'a str,
        priority: i64,
        kind: &'a str,
    },
    Edit(Edit<'a>),
    Edge {
        task: &'a str,
        other: &'a str,
        operation: &'a str,
        kind: &'a str,
    },
}
pub(super) struct Edit<'a> {
    task: &'a str,
    expected_status: &'a str,
    assignee: &'a str,
    status: Option<&'a str>,
    priority: Option<i64>,
    title: Option<String>,
    description: Option<String>,
    expected_description: Option<&'a str>,
    append: Option<String>,
    expected_notes: Option<&'a str>,
    close: bool,
}

fn allowed(args: &Args, fields: &[&str]) -> Result<(), Failure> {
    if args.keys().any(|k| !fields.contains(&k.as_str())) {
        return Err(err("undeclared task argument"));
    }
    Ok(())
}

pub(super) fn optional<'a>(args: &'a Args, key: &str) -> Result<Option<&'a str>, Failure> {
    match args.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(s)) => Ok(Some(s)),
        _ => Err(err("expected a string")),
    }
}
pub(super) fn required<'a>(args: &'a Args, key: &str) -> Result<&'a str, Failure> {
    optional(args, key)?.ok_or_else(|| err("missing required argument"))
}
fn number(args: &Args, key: &str, default: i64) -> Result<i64, Failure> {
    match args.get(key) {
        None => Ok(default),
        Some(n) => n
            .as_i64()
            .filter(|n| *n >= 0)
            .ok_or_else(|| err("expected a nonnegative integer")),
    }
}

impl<'a> Request<'a> {
    pub fn parse(name: &str, args: &'a Args) -> Result<Self, Failure> {
        let get = |key: &str| required(args, key);
        let default = |key: &str, fallback: &'static str| {
            if args.contains_key(key) {
                get(key)
            } else {
                Ok(fallback)
            }
        };
        Ok(match name {
            "dev_tasks" => {
                allowed(args, DEV_TASKS_ARGUMENTS)?;
                Self::Ready
            }
            "dev_task_search" => {
                allowed(args, DEV_TASK_SEARCH_ARGUMENTS)?;
                let query = default("query", "")?;
                if query.chars().count() > 256 || query.chars().any(|c| c < ' ') {
                    return Err(err("invalid search query"));
                }
                let brief = match args.get("brief") {
                    None => false,
                    Some(Value::Bool(v)) => *v,
                    _ => return Err(err("expected a boolean")),
                };
                let limit = number(args, "limit", 20)?;
                let offset = number(args, "offset", 0)?;
                Self::Search {
                    query: query.trim(),
                    limit,
                    offset,
                    brief,
                }
            }
            "dev_context" => {
                allowed(
                    args,
                    &[
                        "workspace_id",
                        "target",
                        "session_token",
                        "text_field",
                        "text_limit",
                        "text_offset",
                    ],
                )?;
                let field = optional(args, "text_field")?;
                let offset = usize::try_from(number(args, "text_offset", 0)?)?;
                let limit = usize::try_from(number(args, "text_limit", 2000)?)?;
                let target = get("target")?;
                if !task_id_valid(target)
                    || !matches!(field, None | Some("description" | "notes"))
                    || !(1..=3000).contains(&limit)
                    || (field.is_none() && (limit != 2000 || offset != 0))
                {
                    return Err(err("invalid native task context or text page"));
                }
                Self::Context {
                    target,
                    field,
                    offset,
                    limit,
                }
            }
            "dev_task_create" => {
                allowed(args, DEV_TASK_CREATE_ARGUMENTS)?;
                let key = get("idempotency_key")?;
                let priority = number(args, "priority", 2)?;
                let kind = default("issue_type", "task")?;
                let (title, description) =
                    creation(get("title")?, get("description")?, key, priority, kind)?;
                Self::Create {
                    title,
                    description,
                    key,
                    priority,
                    kind,
                }
            }
            "dev_task_update" | "dev_task_complete" => {
                Self::Edit(Edit::parse(args, name == "dev_task_complete")?)
            }
            "dev_task_dependency" => {
                allowed(args, DEV_TASK_DEPENDENCY_ARGUMENTS)?;
                let task = get("task_id")?;
                let other = get("depends_on")?;
                let operation = default("operation", "add")?;
                let kind = default("dependency_type", "blocks")?;
                validate_edge(task, other, operation, kind)?;
                Self::Edge {
                    task,
                    other,
                    operation,
                    kind,
                }
            }
            _ => return Err(err("unsupported native task operation")),
        })
    }

    pub fn mutates(&self) -> bool {
        matches!(
            self,
            Self::Create { .. } | Self::Edit(_) | Self::Edge { .. }
        )
    }

    pub fn perform(
        self,
        client: &Client<'_>,
        db: &Connection,
        id: &str,
        actor: &str,
    ) -> Result<Payload, Failure> {
        match self {
            Self::Ready => native::ready_from(client),
            Self::Search {
                query,
                limit,
                offset,
                brief,
            } => {
                let mut rows = native::search_from(client, query, limit, offset, brief)?;
                let mut statement = db.prepare(
                    "SELECT id,status FROM workflow_runs
                    WHERE json_extract(payload,'$.workspace_id')=?1
                    AND json_type(payload,'$.request_key')='text'
                    AND json_extract(payload,'$.request_key')='beads:' || ?2
                    AND json_extract(payload,'$.beads_task')=?2",
                )?;
                for row in &mut rows {
                    let task = row["id"].as_str().ok_or("missing task ID")?;
                    let mut runs = statement.query([id, task])?;
                    if let Some(run) = runs.next()? {
                        row["run"] =
                            json!({"id":run.get::<_,String>(0)?,"status":run.get::<_,String>(1)?});
                        if runs.next()?.is_some() {
                            return Err(err("ambiguous task execution history"));
                        }
                    }
                }
                Payload::json_rows(rows)
            }
            Self::Create {
                title,
                description,
                key,
                priority,
                kind,
            } => {
                let task = format!(
                    "{}-{}",
                    Store::read_prefix(&client.store)?,
                    &digest(key)[..16]
                );
                let matches = |row: &Value| {
                    row["title"] == title
                        && row["description"] == description
                        && row["priority"] == priority
                        && row["issue_type"] == kind
                };
                // Never turn a failed show/process error into a new mutation.
                let found = client.read(&[
                    "list", "--all", "--id", &task, "--json", "--flat", "--limit", "0",
                ])?;
                if found.len() > 1 || found.first().is_some_and(|r| r["id"] != task) {
                    return Err(err("ambiguous Beads task ID"));
                }
                let created = if found.is_empty() {
                    let result = client.run(
                        &[
                            "--actor",
                            actor,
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
                let row = show(client, &task, false)?;
                if !matches(&row) {
                    return Err(err(
                        "idempotency key already belongs to a different Beads task",
                    ));
                }
                Payload::object(json!({"created":created,"task":detail(&row)?}))
            }
            Self::Edit(update) => update.apply(client, db, id, actor),
            Self::Edge {
                task,
                other,
                operation,
                kind,
            } => edge(client, actor, task, other, kind, operation == "add"),
            Self::Context {
                target,
                field,
                offset,
                limit,
            } => {
                // This slice does not implement workflow handoffs. Never report
                // run:null when a matching execution record exists.
                if run_bound(db, id, target)? {
                    return Err(err("run-bound context requires the workflow service"));
                }
                let row = show(client, target, true)?;
                let mut task = detail(&row)?;
                for direction in ["dependencies", "dependents"] {
                    if task.get(direction).is_none() {
                        task[direction] = json!([]);
                    }
                }
                let mut reply = json!({"kind":"task","task":task,"run":null});
                if let Some(field) = field {
                    let text = text_value(&row, field)?;
                    let length = text.chars().count();
                    if offset > length {
                        return Err(err("text offset exceeds task length"));
                    }
                    let end = (offset + limit).min(length);
                    reply["text"] = json!({"field":field,"content":text.chars().skip(offset).take(limit).collect::<String>(),
                        "offset":offset,"next_offset":(end<length).then_some(end),"length":length,"sha256":digest(text)});
                }
                Payload::object(reply)
            }
        }
    }
}

fn run_bound(db: &Connection, id: &str, task: &str) -> Result<bool, Failure> {
    Ok(db.query_row("SELECT EXISTS(SELECT 1 FROM workflow_runs
        WHERE json_extract(payload,'$.workspace_id')=?1
        AND json_type(payload,'$.request_key')='text' AND json_extract(payload,'$.request_key')=?2)",
        [id,&format!("beads:{task}")], |row|row.get(0))?)
}

fn show(client: &Client<'_>, task: &str, dependents: bool) -> Result<Value, Failure> {
    let mut args = vec!["show", task, "--json", "--brief-deps"];
    if dependents {
        args.push("--include-dependents");
    }
    let mut rows = client.read(&args)?;
    if rows.len() != 1 || rows[0]["id"] != task {
        return Err(err("Beads did not confirm the exact task ID"));
    }
    Ok(rows.remove(0))
}

impl<'a> Edit<'a> {
    fn parse(args: &'a Args, close: bool) -> Result<Self, Failure> {
        allowed(
            args,
            if close {
                DEV_TASK_COMPLETE_ARGUMENTS
            } else {
                DEV_TASK_UPDATE_ARGUMENTS
            },
        )?;
        let task = required(args, "task_id")?;
        let expected_status = required(args, "expected_status")?;
        let assignee = required(args, "expected_assignee")?;
        let status = optional(args, "status")?;
        if !task_id_valid(task)
            || assignee.chars().count() > 96
            || assignee.contains('\0')
            || !(STATUSES.contains(&expected_status) || (!close && expected_status == "closed"))
            || status.is_some_and(|s| !STATUSES.contains(&s))
        {
            return Err(err("invalid task ID, status or assignee"));
        }
        if status == Some("in_progress") && expected_status != "in_progress" {
            return Err(err("use dev_claim to start work"));
        }
        if expected_status == "in_progress"
            && !assignee.is_empty()
            && (close || status.is_some_and(|s| s != expected_status))
        {
            return Err(err("use dev_handoff or dev_complete for an assigned claim"));
        }
        let priority = match args.get("priority") {
            None | Some(Value::Null) => None,
            _ => Some(number(args, "priority", 2)?),
        };
        if priority.is_some_and(|p| p > 4) {
            return Err(err("invalid task priority"));
        }
        let text = |key: &str, max: usize| {
            optional(args, key)?
                .map(|s| bounded_text(s, key, max))
                .transpose()
        };
        let title = text("title", MAX_TASK_TITLE)?;
        let description = text("description", MAX_TASK_TEXT)?;
        let mut append = text("append_notes", 4000)?;
        let expected_description = optional(args, "expected_description_sha256")?;
        let expected_notes = optional(args, "expected_notes_sha256")?;
        for (field, sha) in [
            (&description, expected_description),
            (&append, expected_notes),
        ] {
            if field.is_some() != sha.is_some()
                || sha.is_some_and(|s| {
                    s.len() != 64
                        || !s
                            .bytes()
                            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
                })
            {
                return Err(err(
                    "text updates require a matching SHA-256; refresh dev_context",
                ));
            }
        }
        let status = if close {
            append = Some(bounded_text(
                required(args, "reason")?,
                "completion reason",
                4000,
            )?);
            Some("closed")
        } else {
            status
        };
        if status.is_none()
            && title.is_none()
            && priority.is_none()
            && description.is_none()
            && append.is_none()
        {
            return Err(err("at least one task field must be updated"));
        }
        Ok(Self {
            task,
            expected_status,
            assignee,
            status,
            priority,
            title,
            description,
            expected_description,
            append,
            expected_notes,
            close,
        })
    }

    fn apply(
        self,
        client: &Client<'_>,
        db: &Connection,
        id: &str,
        actor: &str,
    ) -> Result<Payload, Failure> {
        if self.close && run_bound(db, id, self.task)? {
            return Err(err(
                "run-bound tasks require dev_complete after verification and approved review",
            ));
        }
        let current = show(client, self.task, false)?;
        if current["status"] != self.expected_status
            || text_value(&current, "assignee")? != self.assignee
        {
            return Err(err("status or assignee changed; refresh dev_context"));
        }
        let description = text_value(&current, "description")?;
        let notes = text_value(&current, "notes")?;
        if self
            .expected_description
            .is_some_and(|sha| sha != digest(description))
            || self.expected_notes.is_some_and(|sha| sha != digest(notes))
        {
            return Err(err("task text changed; refresh dev_context"));
        }
        let mut joined = notes.to_owned();
        if let Some(text) = &self.append {
            if !joined.is_empty() {
                joined.push('\n');
            }
            joined.push_str(text);
            if joined.chars().count() > MAX_TASK_TEXT {
                return Err(err("task notes exceed bounded text limit"));
            }
        }
        let matches = |row: &Value| -> Result<bool, Failure> {
            Ok(self.status.is_none_or(|s| row["status"] == s)
                && self.priority.is_none_or(|p| row["priority"] == p)
                && self.title.as_deref().is_none_or(|t| row["title"] == t)
                && text_value(row, "description")?
                    == self.description.as_deref().unwrap_or(description)
                && text_value(row, "notes")? == joined)
        };
        if matches(&current)? {
            return Payload::object(json!({"changed":false,"task":detail(&current)?}));
        }
        let mut words = vec![
            "--actor",
            actor,
            "update",
            self.task,
            "--if-status",
            self.expected_status,
            "--if-assignee",
            self.assignee,
            "--json",
        ];
        let priority = self.priority.map(|v| v.to_string());
        for (flag, value) in [
            ("--status", self.status),
            ("--priority", priority.as_deref()),
            ("--title", self.title.as_deref()),
            ("--description", self.description.as_deref()),
            ("--append-notes", self.append.as_deref()),
        ] {
            if let Some(value) = value {
                words.extend([flag, value]);
            }
        }
        match client.run(&words, Access::Write)?.returncode {
            0 => (),
            13 => return Err(err("Beads ownership or status changed before the update")),
            _ => return Err(err("native Beads update failed")),
        }
        let after = show(client, self.task, false)?;
        if !matches(&after)? {
            return Err(err("Beads did not confirm the requested update"));
        }
        Payload::object(json!({"changed":true,"task":detail(&after)?}))
    }
}

fn dependencies(client: &Client<'_>, task: &str) -> Result<Vec<(String, String)>, Failure> {
    let output = client.run(&["dep", "list", task, "--json"], Access::Read)?;
    if output.returncode != 0 {
        return Err(err("native dependency listing failed"));
    }
    let data: Value = serde_json::from_str(&output.stdout)?;
    let rows = data
        .get("dependencies")
        .or_else(|| data.get("items"))
        .unwrap_or(&data)
        .as_array()
        .ok_or("invalid dependency list")?;
    let mut edges = Vec::new();
    for row in rows {
        let issue = (&row["id"], &row["dependency_type"]);
        let edge = (&row["depends_on_id"], &row["type"]);
        if row.get("issue_id").is_some_and(|id| id != task) {
            return Err(err("wrong dependency source"));
        }
        let (target, kind) = if row.get("depends_on_id").is_some() || row.get("type").is_some() {
            if (row.get("id").is_some() || row.get("dependency_type").is_some()) && issue != edge {
                return Err(err("conflicting dependency fields"));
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

fn edge(
    client: &Client<'_>,
    actor: &str,
    task: &str,
    other: &str,
    kind: &str,
    add: bool,
) -> Result<Payload, Failure> {
    show(client, task, false)?;
    show(client, other, false)?;
    let rows = dependencies(client, task)?;
    let receipt = |changed| {
        Payload::object(json!({"changed":changed,"task_id":task,"depends_on":other,"type":kind}))
    };
    let pair = (other.to_owned(), kind.to_owned());
    if rows.contains(&pair) == add {
        return receipt(false);
    }
    if !add && rows.iter().filter(|r| r.0 == other).count() != 1 {
        return Err(err("ambiguous dependency removal"));
    }
    let output = if add {
        client.run(
            &[
                "--actor", actor, "dep", "add", task, other, "--type", kind, "--json",
            ],
            Access::Write,
        )?
    } else {
        client.run(
            &["--actor", actor, "dep", "remove", task, other],
            Access::Write,
        )?
    };
    let exists = dependencies(client, task)?.contains(&pair);
    if add && output.returncode != 0 && exists {
        return receipt(false);
    }
    if output.returncode != 0 || exists != add {
        return Err(err("Beads did not confirm the requested edge"));
    }
    receipt(true)
}
