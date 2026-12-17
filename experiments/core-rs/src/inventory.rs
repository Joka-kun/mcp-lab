//! Workspace metadata and registry projections. Only fixtures support mutation.
use std::path::Path;

use rusqlite::{Connection, OptionalExtension, Row, Transaction, params};
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::{
    Failure, Payload,
    fixture::{Fixture, check_workspace_id, checked_path},
    project_name::{fold, name},
};

const MAX_ROWS: usize = 1000;

pub(super) fn workspace_list(fixture: &Fixture<'_>) -> Result<Payload, Failure> {
    Payload::rows(workspaces(&fixture.database()?)?)
}

/// Project only the bound workspace. Never fetch the other registry rows
/// and filter just the structured result: the text response must match.
pub(super) fn scoped_workspace(fixture: &Fixture<'_>, id: &str) -> Result<WorkspaceInfo, Failure> {
    let db = fixture.database()?;
    let mut query =
        db.prepare("SELECT id, name, root_path, created_at FROM workspaces WHERE id = ?1")?;
    let mut rows = query.query([id])?;
    let row = workspace_row(rows.next()?.ok_or("missing transport workspace")?)?;
    if row.id != id || rows.next()?.is_some() || !fixture.workspace_is_dir(Path::new(&row.path))? {
        return Err("invalid transport workspace".into());
    }
    Ok(row)
}

pub(super) fn project_list(fixture: &Fixture<'_>) -> Result<Payload, Failure> {
    Payload::rows(projects(&fixture.database()?)?)
}

#[derive(Serialize)]
pub(super) struct WorkspaceInfo {
    id: String,
    label: String,
    name: String,
    path: String,
    created_at: String,
}

pub(super) fn read_rows<T>(
    db: &Connection,
    sql: &str,
    convert: impl Fn(&Row<'_>) -> Result<T, Failure>,
) -> Result<Vec<T>, Failure> {
    let mut query = db.prepare_cached(sql)?;
    let mut rows = query.query([i64::try_from(MAX_ROWS + 1)?])?;
    let mut items = Vec::new();
    while let Some(row) = rows.next()? {
        if items.len() >= MAX_ROWS {
            return Err("snapshot result exceeds row limit".into());
        }
        items.push(convert(row)?);
    }
    Ok(items)
}

const WORKSPACE_LIST: &str =
    "SELECT id, name, root_path, created_at FROM workspaces ORDER BY name_key, root_path LIMIT ?1";

pub(super) fn workspaces(db: &Connection) -> Result<Vec<WorkspaceInfo>, Failure> {
    read_rows(db, WORKSPACE_LIST, workspace_row)
}

pub(super) fn operator_workspaces(db: &Connection) -> Result<Vec<Workspace>, Failure> {
    read_rows(db, WORKSPACE_LIST, checked_workspace)
}

fn workspace_label(id: &str, name: &str) -> String {
    format!("{name} [{id:.8}]")
}

#[derive(Serialize)]
pub(super) struct Workspace {
    // The operator CLI uses Python's sorted JSON, without an MCP label.
    created_at: String,
    pub(super) id: String,
    name: String,
    path: String,
}

fn workspace_record(row: &Row<'_>) -> rusqlite::Result<Workspace> {
    Ok(Workspace {
        id: row.get(0)?,
        name: row.get(1)?,
        path: row.get(2)?,
        created_at: row.get(3)?,
    })
}

pub(super) struct WorkspaceLookup {
    pub(super) id: String,
    pub(super) path: String,
}

// The row ID takes precedence over a name alias. Callers with an ID-only
// contract keep their narrower queries and explicit canonical-ID checks.
pub(super) fn workspace_by_id_or_name(
    db: &Connection,
    value: &str,
) -> Result<Option<WorkspaceLookup>, Failure> {
    let row = |r: &Row<'_>| {
        Ok(WorkspaceLookup {
            id: r.get(0)?,
            path: r.get(1)?,
        })
    };
    let exact = db
        .query_row(
            "SELECT id, root_path FROM workspaces WHERE id = ?1",
            [value],
            row,
        )
        .optional()?;
    if exact.is_some() {
        return Ok(exact);
    }
    let Ok((_, key)) = name(value) else {
        return Ok(None);
    };
    Ok(db
        .query_row(
            "SELECT id, root_path FROM workspaces WHERE name_key = ?1",
            [&key],
            row,
        )
        .optional()?)
}

fn checked_workspace(row: &Row<'_>) -> Result<Workspace, Failure> {
    let mut record = workspace_record(row)?;
    record.path = checked_path(record.path)?;
    Ok(record)
}

fn workspace_row(row: &Row<'_>) -> Result<WorkspaceInfo, Failure> {
    let Workspace {
        id,
        name,
        path,
        created_at,
    } = checked_workspace(row)?;
    Ok(WorkspaceInfo {
        label: workspace_label(&id, &name),
        id,
        name,
        path,
        created_at,
    })
}

#[derive(Clone, Copy)]
enum Registration {
    Operator,
    ProjectAttachment,
}

#[derive(Debug)]
struct RegisterError(&'static str);

impl std::fmt::Display for RegisterError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(self.0)
    }
}

impl std::error::Error for RegisterError {}

fn register(
    tx: &Transaction<'_>,
    path: &str,
    display: &str,
    name_key: &str,
    caller: Registration,
) -> Result<Workspace, Failure> {
    if let Some(record) = tx
        .query_row(
            "SELECT id, name, root_path, created_at FROM workspaces WHERE root_path = ?1",
            [path],
            workspace_record,
        )
        .optional()?
    {
        if matches!(caller, Registration::Operator) && fold(&record.name) != name_key {
            return Err(
                RegisterError("workspace path is already registered under another name").into(),
            );
        }
        // The MCP attachment may give its project a different name. It
        // does not change or re-register the operator's workspace.
        return Ok(record);
    }
    if tx
        .query_row(
            "SELECT 1 FROM workspaces WHERE name_key = ?1",
            [name_key],
            |_| Ok(()),
        )
        .optional()?
        .is_some()
    {
        return Err(RegisterError("workspace name is already in use").into());
    }
    Ok(tx.query_row(
        "INSERT INTO workspaces(id, name, name_key, root_path, created_at)
         VALUES (?1, ?2, ?3, ?4, strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'))
         RETURNING id, name, root_path, created_at",
        params![Uuid::new_v4().to_string(), display, name_key, path],
        workspace_record,
    )?)
}

pub(super) fn workspace_for_attachment(
    tx: &Transaction<'_>,
    path: &str,
    display: &str,
    name_key: &str,
) -> Result<Workspace, Failure> {
    register(tx, path, display, name_key, Registration::ProjectAttachment)
}

pub(super) fn workspace_add(
    fixture: &Fixture<'_>,
    supplied_name: &str,
    requested: &Path,
) -> Result<Workspace, &'static str> {
    let (canonical, directory) = fixture.operator_workspace(requested)?;
    let (display, key) = name(supplied_name).map_err(|error| error.0)?;
    fixture
        .write(|tx| {
            let changed = || RegisterError("workspace path changed before registration");
            let current = fixture
                .workspace_directory(Path::new(&canonical))
                .map_err(|_| changed())?
                .ok_or_else(changed)?;
            if !directory.same_directory(&current)? {
                return Err(changed().into());
            }
            register(tx, &canonical, &display, &key, Registration::Operator)
        })
        .map_err(|error| {
            if let Some(error) = error.downcast_ref::<RegisterError>() {
                error.0
            } else if error
                .downcast_ref::<rusqlite::Error>()
                .and_then(rusqlite::Error::sqlite_error_code)
                .is_some_and(|code| {
                    matches!(
                        code,
                        rusqlite::ErrorCode::DatabaseBusy | rusqlite::ErrorCode::DatabaseLocked
                    )
                })
            {
                "database is locked"
            } else {
                "workspace add requires a pre-created owner-only writable registry fixture"
            }
        })
}

pub(super) const RENAME_ARGUMENTS: [&str; 3] = ["workspace_id", "name", "confirm_name"];

#[derive(Deserialize)]
pub(super) struct Rename {
    workspace_id: String,
    name: String,
    confirm_name: String,
}

pub(super) fn workspace_rename(
    fixture: &Fixture<'_>,
    request: &Rename,
) -> Result<Payload, Failure> {
    let (label, name_key) = name(&request.name)?;
    if request.confirm_name.is_empty() {
        return Err("exact workspace name confirmation is required".into());
    }
    fixture.write(|tx| {
        let mut workspace = {
            let mut query =
                tx.prepare("SELECT id, name, root_path, created_at FROM workspaces WHERE id = ?1")?;
            let mut rows = query.query([&request.workspace_id])?;
            workspace_row(rows.next()?.ok_or("workspace is not registered")?)?
        };
        // This is the Python ordering: a normalized no-op requires a nonempty
        // confirmation but does not compare it, and never edits a project label.
        if workspace.name == label {
            return Payload::object(workspace);
        }
        if workspace.name != request.confirm_name {
            return Err("workspace confirmation name does not match exactly".into());
        }
        if tx
            .query_row(
                "SELECT 1 FROM workspaces WHERE name_key = ?1 AND id != ?2",
                params![name_key, workspace.id],
                |_| Ok(()),
            )
            .optional()?
            .is_some()
        {
            return Err("workspace name is already in use".into());
        }
        let project_id: Option<String> = tx
            .query_row(
                "SELECT id FROM projects WHERE workspace_id = ?1 AND name = ?2",
                params![workspace.id, workspace.name],
                |row| row.get(0),
            )
            .optional()?;
        if let Some(project_id) = project_id {
            let mut query = tx.prepare("SELECT name FROM projects WHERE id != ?1")?;
            let mut other = query.query([&project_id])?;
            while let Some(row) = other.next()? {
                if fold(&row.get::<_, String>(0)?) == name_key {
                    return Err("project name is already in use".into());
                }
            }
            tx.execute(
                "UPDATE projects SET name = ?1 WHERE id = ?2",
                params![label, project_id],
            )?;
        }
        tx.execute(
            "UPDATE workspaces SET name = ?1, name_key = ?2 WHERE id = ?3",
            params![label, name_key, workspace.id],
        )?;
        workspace.label = workspace_label(&workspace.id, &label);
        workspace.name = label;
        Payload::object(workspace)
    })
}

#[derive(Default, Serialize)]
struct WorkspaceUnregisterPreview<'a> {
    id: &'a str,
    found: bool,
    name: Option<String>,
    path: Option<String>,
    path_available: Option<bool>,
    project_references: i64,
    queued_workflows: i64,
    running_workflows: i64,
    awaiting_candidate_workflows: i64,
    can_unregister: bool,
}

pub(super) fn workspace_unregister_preview(
    fixture: &Fixture<'_>,
    workspace_id: &str,
) -> Result<Payload, Failure> {
    check_workspace_id(workspace_id)?;
    unregister_preview_in(&fixture.database()?, workspace_id, |path| {
        fixture.workspace_is_dir(path)
    })
}

pub(super) fn unregister_preview_in(
    db: &Connection,
    workspace_id: &str,
    available: impl FnOnce(&Path) -> Result<bool, Failure>,
) -> Result<Payload, Failure> {
    let row = db
        .query_row(
            "SELECT name, root_path, (SELECT COUNT(*) FROM projects WHERE workspace_id = ?1)
             FROM workspaces WHERE id = ?1",
            [workspace_id],
            |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, String>(1)?,
                    row.get::<_, i64>(2)?,
                ))
            },
        )
        .optional()?;
    let Some((name, path, project_references)) = row else {
        return Payload::object(WorkspaceUnregisterPreview {
            id: workspace_id,
            ..Default::default()
        });
    };
    let path = checked_path(path)?;
    let path_available = available(Path::new(&path))?;
    // Both queries use one consistent read transaction.
    let (queued_workflows, running_workflows, awaiting_candidate_workflows) =
        workspace_unregister_preview_counts(db, workspace_id)?;
    Payload::object(WorkspaceUnregisterPreview {
        id: workspace_id,
        found: true,
        name: Some(name),
        path: Some(path),
        path_available: Some(path_available),
        project_references,
        queued_workflows,
        running_workflows,
        awaiting_candidate_workflows,
        can_unregister: project_references == 0
            && queued_workflows == 0
            && running_workflows == 0
            && awaiting_candidate_workflows == 0,
    })
}

#[derive(Serialize)]
pub(super) struct ProjectInfo {
    pub(super) id: String,
    pub(super) name: String,
    mode: &'static str,
    pub(super) workspace_id: Option<String>,
    pub(super) path: Option<String>,
    repository: Option<String>,
    remote: Option<String>,
}

// Keep the MCP wire field order above; only the operator CLI uses sorted keys.
#[derive(Serialize)]
#[serde(remote = "ProjectInfo")]
struct OrderedProject {
    id: String,
    mode: &'static str,
    name: String,
    path: Option<String>,
    remote: Option<String>,
    repository: Option<String>,
    workspace_id: Option<String>,
}

#[derive(Serialize)]
#[serde(transparent)]
pub(super) struct OperatorProject(#[serde(with = "OrderedProject")] pub(super) ProjectInfo);

const PROJECT_SELECT: &str =
    "SELECT p.id, p.name, p.workspace_id, w.root_path, p.repository, p.remote
     FROM projects AS p LEFT JOIN workspaces AS w ON w.id = p.workspace_id";

fn project_row(row: &Row<'_>) -> Result<ProjectInfo, Failure> {
    let repository: Option<String> = row.get(4)?;
    let remote: Option<String> = row.get(5)?;
    let mode = if remote.as_ref().is_some_and(|s| !s.is_empty()) {
        "hybrid"
    } else if repository.as_ref().is_some_and(|s| !s.is_empty()) {
        "github"
    } else {
        "local"
    };
    Ok(ProjectInfo {
        id: row.get(0)?,
        name: row.get(1)?,
        mode,
        workspace_id: row.get(2)?,
        path: row
            .get::<_, Option<String>>(3)?
            .map(checked_path)
            .transpose()?,
        repository,
        remote,
    })
}

pub(super) fn project_for_workspace(
    db: &Connection,
    workspace_id: &str,
) -> Result<Option<ProjectInfo>, Failure> {
    let mut query = db.prepare_cached(&format!("{PROJECT_SELECT} WHERE p.workspace_id = ?1"))?;
    let mut rows = query.query([workspace_id])?;
    rows.next()?.map(project_row).transpose()
}

pub(super) fn project_by_id(db: &Connection, id: &str) -> Result<Option<ProjectInfo>, Failure> {
    let mut query = db.prepare_cached(&format!("{PROJECT_SELECT} WHERE p.id = ?1"))?;
    let mut rows = query.query([id])?;
    rows.next()?.map(project_row).transpose()
}

pub(super) fn projects(db: &Connection) -> Result<Vec<ProjectInfo>, Failure> {
    read_rows(
        db,
        &format!("{PROJECT_SELECT} ORDER BY p.name COLLATE NOCASE, p.id LIMIT ?1"),
        project_row,
    )
}

/// Shared active-workflow counts for unregister and store-migration guards.
pub(super) fn workspace_unregister_preview_counts(
    db: &Connection,
    workspace_id: &str,
) -> Result<(i64, i64, i64), Failure> {
    db.query_row(
        "SELECT COUNT(*) FILTER (WHERE status = 'queued'),
                COUNT(*) FILTER (WHERE status = 'running'),
                COUNT(*) FILTER (WHERE status = 'awaiting_candidate')
         FROM workflow_runs
         WHERE status IN ('queued', 'running', 'awaiting_candidate')
           AND json_valid(payload) AND json_extract(payload, '$.workspace_id') = ?1",
        [workspace_id],
        |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
    )
    .map_err(Into::into)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn active_workflow_counts_are_scoped_and_ignore_invalid_receipts() -> Result<(), Failure> {
        let db = Connection::open_in_memory()?;
        db.execute_batch("CREATE TABLE workflow_runs(status TEXT, payload TEXT);")?;
        for (status, payload) in [
            ("queued", r#"{"workspace_id":"a"}"#),
            ("queued", r#"{"workspace_id":"a"}"#),
            ("running", r#"{"workspace_id":"a"}"#),
            ("awaiting_candidate", r#"{"workspace_id":"a"}"#),
            ("verified", r#"{"workspace_id":"a"}"#),
            ("running", r#"{"workspace_id":"b"}"#),
            ("queued", "{}"),
            ("queued", "invalid json"),
        ] {
            db.execute(
                "INSERT INTO workflow_runs VALUES (?1, ?2)",
                params![status, payload],
            )?;
        }
        assert_eq!(workspace_unregister_preview_counts(&db, "a")?, (2, 1, 1));
        assert_eq!(workspace_unregister_preview_counts(&db, "b")?, (0, 1, 0));
        assert_eq!(
            workspace_unregister_preview_counts(&db, "absent")?,
            (0, 0, 0)
        );
        Ok(())
    }

    #[test]
    fn label_is_a_display_prefix_not_a_lookup_key() -> Result<(), Failure> {
        let db = Connection::open_in_memory()?;
        db.execute_batch(
            "CREATE TABLE workspaces(id, name, name_key, root_path, created_at);
             INSERT INTO workspaces VALUES ('01234567-a', 'Beta', 'beta', '/missing/b', 't'),
                                           ('01234567-b', 'alpha', 'alpha', '/missing/a', 't');",
        )?;
        let rows = workspaces(&db)?;
        assert_eq!(rows[0].label, "alpha [01234567]");
        assert_eq!(rows[0].id, "01234567-b");
        assert_eq!(rows[1].id, "01234567-a");
        Ok(())
    }

    #[test]
    fn oversized_results_are_rejected_not_truncated() -> Result<(), Failure> {
        let db = Connection::open_in_memory()?;
        db.execute_batch("CREATE TABLE workspaces(id, name, name_key, root_path, created_at);")?;
        let mut insert =
            db.prepare("INSERT INTO workspaces VALUES (?1, ?1, ?1, '/' || ?1, 't')")?;
        for i in 0..MAX_ROWS {
            insert.execute([i.to_string()])?;
        }
        assert_eq!(workspaces(&db)?.len(), MAX_ROWS);
        insert.execute(["overflow"])?;
        assert!(workspaces(&db).is_err());
        Ok(())
    }

    #[test]
    fn workspace_lookup_prefers_id_over_name_alias() {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE workspaces(id, name, name_key, root_path, created_at);\n\
             INSERT INTO workspaces VALUES ('id-1', 'Beta', 'beta', '/p1', 't');",
        )
        .unwrap();
        // Exact ID wins even though a name alias would also match.
        let by_id = workspace_by_id_or_name(&db, "id-1").unwrap().unwrap();
        assert_eq!(by_id.id, "id-1");
        // Name alias resolves to the same row.
        let by_name = workspace_by_id_or_name(&db, "BETA").unwrap().unwrap();
        assert_eq!(by_name.id, "id-1");
        // Unknown value yields None.
        assert!(workspace_by_id_or_name(&db, "missing").unwrap().is_none());
    }

    #[test]
    fn project_mode_derives_from_repository_and_remote() {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE workspaces(id, name, name_key, root_path, created_at);\n\
             CREATE TABLE projects(id, name, workspace_id, repository, remote);\n\
             INSERT INTO projects VALUES ('p1','a',NULL,NULL,NULL),\n\
                                        ('p2','b',NULL,'org/repo',NULL),\n\
                                        ('p3','c',NULL,'org/repo','upstream');",
        )
        .unwrap();
        let rows = projects(&db).unwrap();
        let mode = |id: &str| rows.iter().find(|r| r.id == id).unwrap().mode;
        assert_eq!(mode("p1"), "local");
        assert_eq!(mode("p2"), "github");
        assert_eq!(mode("p3"), "hybrid");
    }
}
