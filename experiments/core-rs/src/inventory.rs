//! Read-only projections of existing v10 workspace and project rows.
use rusqlite::{Connection, Row};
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
