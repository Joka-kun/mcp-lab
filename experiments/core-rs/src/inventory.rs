//! Read-only registry projections and dependency checks on v10 snapshots.
use std::path::Path;

use rusqlite::{Connection, OptionalExtension, Row};
use serde::Serialize;

use crate::{Failure, Payload, fixture::Fixture};

const MAX_ROWS: usize = 1000;

pub(super) fn workspace_list(fixture: &Fixture<'_>) -> Result<Payload, Failure> {
    Payload::rows(workspaces(&fixture.database()?)?)
}

pub(super) fn project_list(fixture: &Fixture<'_>) -> Result<Payload, Failure> {
    Payload::rows(projects(&fixture.database()?)?)
}

#[derive(Serialize)]
struct WorkspaceInfo {
    id: String,
    label: String,
    name: String,
    path: String,
    created_at: String,
}

fn read_rows<T>(
    db: &Connection,
    sql: &str,
    convert: impl Fn(&Row<'_>) -> Result<T, Failure>,
) -> Result<Vec<T>, Failure> {
    let mut query = db.prepare(sql)?;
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

fn checked_path(path: String) -> Result<String, Failure> {
    // Validate the stored path lexically only: never stat or scan it.
    if !path.starts_with('/')
        || path.contains('\0')
        || path[1..]
            .split('/')
            .any(|part| matches!(part, "" | "." | ".."))
    {
        return Err("invalid snapshot path".into());
    }
    Ok(path)
}

fn workspaces(db: &Connection) -> Result<Vec<WorkspaceInfo>, Failure> {
    read_rows(
        db,
        "SELECT id, name, root_path, created_at FROM workspaces ORDER BY name_key, root_path LIMIT ?1",
        |row| {
            let id: String = row.get(0)?;
            let name: String = row.get(1)?;
            Ok(WorkspaceInfo {
                label: format!("{name} [{:.8}]", id),
                id,
                name,
                path: checked_path(row.get(2)?)?,
                created_at: row.get(3)?,
            })
        },
    )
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
    if workspace_id
        .chars()
        .all(|c| c.is_whitespace() || ('\x1c'..='\x1f').contains(&c))
    {
        return Err("workspace ID must be a non-empty string".into());
    }
    let db = fixture.database()?;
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
    let path_available = fixture.workspace_is_dir(Path::new(&path))?;
    // Both queries read the same operator-provided closed SQLite snapshot.
    let (queued_workflows, running_workflows, awaiting_candidate_workflows) = db.query_row(
        "SELECT COUNT(*) FILTER (WHERE status = 'queued'),
                COUNT(*) FILTER (WHERE status = 'running'),
                COUNT(*) FILTER (WHERE status = 'awaiting_candidate')
         FROM workflow_runs
         WHERE status IN ('queued', 'running', 'awaiting_candidate')
           AND json_valid(payload) AND json_extract(payload, '$.workspace_id') = ?1",
        [workspace_id],
        |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
    )?;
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
struct ProjectInfo {
    id: String,
    name: String,
    mode: &'static str,
    workspace_id: Option<String>,
    path: Option<String>,
    repository: Option<String>,
    remote: Option<String>,
}

fn projects(db: &Connection) -> Result<Vec<ProjectInfo>, Failure> {
    read_rows(
        db,
        "SELECT p.id, p.name, p.workspace_id, w.root_path, p.repository, p.remote
         FROM projects AS p LEFT JOIN workspaces AS w ON w.id = p.workspace_id
         ORDER BY p.name COLLATE NOCASE, p.id LIMIT ?1",
        |row| {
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
        },
    )
}

#[cfg(test)]
mod tests {
    use super::*;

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
}
