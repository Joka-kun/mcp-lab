#![forbid(unsafe_code)]

//! Isolated, read-only MCP stdio experiment. Never consult MCP_LAB_STATE_DIR.
use std::{
    env,
    error::Error,
    os::unix::{ffi::OsStrExt, fs::MetadataExt},
    path::{Path, PathBuf},
};

use percent_encoding::{NON_ALPHANUMERIC, percent_encode};
use rmcp::{
    RoleServer, ServerHandler, ServiceExt,
    model::{
        CallToolRequestParams, CallToolResponse, CallToolResult, ContentBlock, ErrorData,
        Implementation, ListToolsResult, PaginatedRequestParams, ServerCapabilities, ServerConfig,
        Tool,
    },
    service::{NotificationContext, RequestContext},
    transport::stdio,
};
use rusqlite::{Connection, OpenFlags, Row};
use serde::Serialize;

const FILE: &str = "workspace-snapshot.sqlite3";
const SCHEMA: i32 = 10;
const MAX_ROWS: usize = 1000;
const MAX_SNAPSHOT: u64 = 8 * 1024 * 1024;
type Failure = Box<dyn Error + Send + Sync>;
type ReadInventory = fn(&Connection) -> Result<CallToolResult, Failure>;

const DESCRIPTORS: [(&str, ReadInventory); 2] = [
    (include_str!("../workspace_list.json"), workspaces),
    (include_str!("../project_list.json"), projects),
];

#[derive(Serialize)]
struct WorkspaceInfo {
    id: String,
    label: String,
    name: String,
    path: String,
    created_at: String,
}

fn private_snapshot(dir: &Path) -> Result<Connection, Failure> {
    let path = dir.join(FILE);
    let owner = rustix::process::getuid().as_raw();
    let parent = dir.symlink_metadata()?;
    let file = path.symlink_metadata()?;
    if !dir.is_absolute()
        || dir.canonicalize()? != dir
        || !parent.is_dir()
        || !file.is_file()
        || file.nlink() != 1
        || file.len() > MAX_SNAPSHOT
        || [parent, file]
            .iter()
            .any(|m| m.uid() != owner || m.mode() & 0o077 != 0)
    {
        return Err("not a private snapshot".into());
    }
    for suffix in ["-wal", "-shm", "-journal"] {
        if dir.join(format!("{FILE}{suffix}")).try_exists()? {
            return Err("not a closed snapshot".into());
        }
    }

    // Only the test fixture may provide a frozen, standalone database. Never
    // use immutable=1 against a live or concurrently modified SQLite file.
    const ESCAPE: &percent_encoding::AsciiSet = &NON_ALPHANUMERIC.remove(b'/');
    let encoded = percent_encode(path.as_os_str().as_bytes(), ESCAPE);
    let db = Connection::open_with_flags(
        format!("file:{encoded}?mode=ro&immutable=1"),
        OpenFlags::SQLITE_OPEN_READ_ONLY
            | OpenFlags::SQLITE_OPEN_URI
            | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    db.execute_batch(
        "PRAGMA trusted_schema = OFF; PRAGMA query_only = ON; PRAGMA temp_store = MEMORY;",
    )?;
    if db.pragma_query_value(None, "user_version", |row| row.get::<_, i32>(0))? != SCHEMA {
        return Err("unsupported snapshot schema".into());
    }
    Ok(db)
}

fn read_rows<T: Serialize>(
    db: &Connection,
    sql: &str,
    convert: impl Fn(&Row<'_>) -> Result<T, Failure>,
) -> Result<CallToolResult, Failure> {
    let mut query = db.prepare(sql)?;
    let mut rows = query.query([i64::try_from(MAX_ROWS + 1)?])?;
    let mut items = Vec::new();
    let mut text = Vec::new();
    while let Some(row) = rows.next()? {
        if items.len() >= MAX_ROWS {
            return Err("snapshot result exceeds row limit".into());
        }
        let item = convert(row)?;
        text.push(ContentBlock::text(serde_json::to_string_pretty(&item)?));
        items.push(item);
    }
    let mut result = CallToolResult::success(text);
    result.structured_content = Some(serde_json::json!({"result": items}));
    Ok(result)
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

fn workspaces(db: &Connection) -> Result<CallToolResult, Failure> {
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

fn projects(db: &Connection) -> Result<CallToolResult, Failure> {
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

struct Spike {
    dir: PathBuf,
    tools: Vec<(Tool, ReadInventory)>,
}

impl ServerHandler for Spike {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(
            ServerCapabilities::builder()
                .enable_tools()
                .enable_tool_list_changed()
                .build(),
        )
        .with_server_info(Implementation::new(
            env!("CARGO_PKG_NAME"),
            env!("CARGO_PKG_VERSION"),
        ))
        .with_instructions(
            "Experimental workspace and project inventory on a private read-only fixture only.",
        )
    }

    async fn on_initialized(&self, context: NotificationContext<RoleServer>) {
        let _ = context.peer.notify_tool_list_changed().await;
    }

    async fn list_tools(
        &self,
        _: Option<PaginatedRequestParams>,
        _: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, ErrorData> {
        Ok(ListToolsResult::with_all_items(
            self.tools.iter().map(|(tool, _)| tool.clone()).collect(),
        ))
    }

    fn get_tool(&self, name: &str) -> Option<Tool> {
        self.tools
            .iter()
            .find(|(tool, _)| name == tool.name)
            .map(|(tool, _)| tool.clone())
    }

    async fn call_tool(
        &self,
        params: CallToolRequestParams,
        _: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let read = self
            .tools
            .iter()
            .find(|(tool, _)| params.name == tool.name)
            .map(|(_, read)| *read)
            .ok_or_else(|| ErrorData::invalid_params("Unknown tool", None))?;
        if params.arguments.is_some_and(|args| !args.is_empty()) {
            return Err(ErrorData::invalid_params(
                "inventory tools take no arguments",
                None,
            ));
        }
        let dir = self.dir.clone();
        let result = match tokio::task::spawn_blocking(move || read(&private_snapshot(&dir)?)).await
        {
            Ok(Ok(result)) => result,
            _ => CallToolResult::error(vec![ContentBlock::text(
                "Invalid or unavailable registry snapshot",
            )]),
        };
        Ok(result.into())
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), Failure> {
    if env::args_os().len() != 1 {
        return Err("this experiment accepts no arguments".into());
    }
    let server = Spike {
        dir: env::var_os("MCP_LAB_SPIKE_DIR")
            .ok_or("MCP_LAB_SPIKE_DIR is required")?
            .into(),
        tools: DESCRIPTORS
            .iter()
            .map(|(descriptor, read)| Ok((serde_json::from_str(descriptor)?, *read)))
            .collect::<Result<_, serde_json::Error>>()?,
    };
    server.serve(stdio()).await?.waiting().await?;
    Ok(())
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
        let result = workspaces(&db)?.structured_content.unwrap();
        assert_eq!(result["result"][0]["label"], "alpha [01234567]");
        assert_eq!(result["result"][0]["id"], "01234567-b");
        assert_eq!(result["result"][1]["id"], "01234567-a");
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
        assert_eq!(workspaces(&db)?.content.len(), MAX_ROWS);
        insert.execute(["overflow"])?;
        assert!(workspaces(&db).is_err());
        Ok(())
    }
}
