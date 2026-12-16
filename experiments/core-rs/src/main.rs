#![forbid(unsafe_code)]

//! Isolated, read-only MCP stdio experiment. Never consult MCP_LAB_STATE_DIR.
use std::{
    collections::HashSet,
    env,
    error::Error,
    fmt::Write as _,
    fs::File,
    io::Read,
    os::{
        fd::OwnedFd,
        unix::{ffi::OsStrExt, fs::MetadataExt},
    },
    path::{Component, Path, PathBuf},
    sync::LazyLock,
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
use rustix::fs::{Mode, OFlags, open, openat};
use serde::{Deserialize, Serialize};
use sha1::{Digest, Sha1};

const FILE: &str = "workspace-snapshot.sqlite3";
const SCHEMA: i32 = 10;
const MAX_ROWS: usize = 1000;
const MAX_SNAPSHOT: u64 = 8 * 1024 * 1024;
type Failure = Box<dyn Error + Send + Sync>;
type ReadFixture = fn(&Path) -> Result<CallToolResult, Failure>;

const INVENTORY_ERROR: &str = "Invalid or unavailable registry snapshot";
const DESCRIPTORS: [(&str, ReadFixture, &str); 3] = [
    (
        include_str!("../workspace_list.json"),
        |dir| workspaces(&private_snapshot(dir)?),
        INVENTORY_ERROR,
    ),
    (
        include_str!("../project_list.json"),
        |dir| projects(&private_snapshot(dir)?),
        INVENTORY_ERROR,
    ),
    (
        include_str!("../developer_skills_list.json"),
        developer_skills,
        "Error executing tool developer_skills_list",
    ),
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

const MAX_SKILL_BYTES: u64 = 64 * 1024;
const ASSET_MANIFEST: &str = include_str!("../../../versions/components.lock.json");
const READ_DIRECTORY: OFlags = OFlags::RDONLY
    .union(OFlags::DIRECTORY)
    .union(OFlags::NOFOLLOW)
    .union(OFlags::CLOEXEC);

#[derive(Deserialize)]
struct SkillPin {
    id: String,
    path: String,
    blob_sha: String,
}

#[derive(Deserialize)]
struct SkillBundle {
    version: String,
    commit: String,
    skills: Vec<SkillPin>,
}

static PINS: LazyLock<Result<SkillBundle, Failure>> =
    LazyLock::new(|| read_skill_pins(ASSET_MANIFEST));

fn git_hex(value: &str) -> bool {
    value.len() == 40
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn read_skill_pins(source: &str) -> Result<SkillBundle, Failure> {
    let manifest: serde_json::Value = serde_json::from_str(source)?;
    if manifest["schema_version"] != 1 || manifest["product"] != "MCP Lab" {
        return Err("unsupported component manifest".into());
    }
    let mut matched = manifest["components"]
        .as_array()
        .ok_or("missing components")?
        .iter()
        .filter(|item| item["id"] == "superpowers");
    let bundle = SkillBundle::deserialize(matched.next().ok_or("missing Superpowers pin")?)?;
    if matched.next().is_some()
        || bundle.version.is_empty()
        || !git_hex(&bundle.commit)
        || bundle.skills.is_empty()
        || bundle.skills.len() > 128
    {
        return Err("invalid Superpowers pins".into());
    }
    let mut ids = HashSet::new();
    for pin in &bundle.skills {
        let alnum = |b: u8| b.is_ascii_lowercase() || b.is_ascii_digit();
        if !pin.id.bytes().next().is_some_and(alnum)
            || pin.id.len() > 63
            || !pin.id.bytes().all(|b| alnum(b) || b == b'-')
            || !ids.insert(&pin.id)
            || pin.path != format!("_vendor/superpowers/skills/{}/SKILL.md", pin.id)
            || !git_hex(&pin.blob_sha)
        {
            return Err("invalid or duplicate Superpowers skill pin".into());
        }
    }
    Ok(bundle)
}

fn private_fixture_dir(path: &Path) -> Result<OwnedFd, Failure> {
    if !path.is_absolute() || path == Path::new("/") {
        return Err("expected a private fixture directory".into());
    }
    let mut dir = open("/", READ_DIRECTORY, Mode::empty())?;
    for part in path.components().skip(1) {
        let Component::Normal(part) = part else {
            return Err("invalid fixture path".into());
        };
        dir = openat(&dir, part, READ_DIRECTORY, Mode::empty())?;
    }
    let stat = rustix::fs::fstat(&dir)?;
    if stat.st_uid != rustix::process::getuid().as_raw() || stat.st_mode & 0o077 != 0 {
        return Err("fixture must be private and owner-only".into());
    }
    Ok(dir)
}

fn read_pinned_skill(dir: &OwnedFd, pin: &SkillPin) -> Result<String, Failure> {
    let folder = openat(dir, pin.id.as_str(), READ_DIRECTORY, Mode::empty())?;
    let file = File::from(openat(
        &folder,
        "SKILL.md",
        OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::empty(),
    )?);
    let meta = file.metadata()?;
    if !meta.is_file() || meta.nlink() != 1 || meta.len() > MAX_SKILL_BYTES {
        return Err("not a bounded single-link regular skill file".into());
    }
    let mut data = Vec::new();
    file.take(MAX_SKILL_BYTES + 1).read_to_end(&mut data)?;
    if data.len() as u64 > MAX_SKILL_BYTES {
        return Err("skill length exceeds limit".into());
    }
    // Git blob identity from the trusted tracked manifest, not an auth check.
    let mut hash = Sha1::new();
    hash.update(format!("blob {}\0", data.len()));
    hash.update(&data);
    let mut blob = String::with_capacity(40);
    for byte in hash.finalize() {
        write!(blob, "{byte:02x}")?;
    }
    if blob != pin.blob_sha {
        return Err("skill does not match the pinned Git blob identity".into());
    }
    Ok(String::from_utf8(data)?)
}

fn skill_summary(content: &str) -> String {
    let frontmatter = content
        .strip_prefix("---\n")
        .and_then(|tail| tail.split_once("---"))
        .map_or("", |(frontmatter, _)| frontmatter);
    let mut offset = 0;
    let description = frontmatter.split_inclusive('\n').find_map(|line| {
        let rest = &frontmatter[offset..];
        offset += line.len();
        let value = rest.strip_prefix("description:")?;
        // Python's (?m)^description:\s*(.+)$ may consume leading newlines.
        let value_trimmed =
            value.trim_start_matches(|c: char| c.is_whitespace() || ('\x1c'..='\x1f').contains(&c));
        if value_trimmed.is_empty() {
            return value.chars().any(|c| c != '\n').then_some("");
        }
        value_trimmed.split('\n').next()
    });
    let text = description.map_or_else(
        || {
            content
                .lines()
                .find(|line| line.starts_with("# "))
                .unwrap_or("")
                .trim()
                .trim_start_matches(['#', ' '])
                .trim()
        },
        |value| value.trim().trim_matches(['"', '\'']),
    );
    text.chars().take(160).collect()
}

#[derive(Serialize)]
struct SkillSummary<'a> {
    id: &'a str,
    version: &'a str,
    commit: &'a str,
    blob_sha: &'a str,
    size_bytes: usize,
    summary: String,
}

#[derive(Serialize)]
struct SkillInventory<'a> {
    version: &'a str,
    commit: &'a str,
    skills: Vec<SkillSummary<'a>>,
}

fn developer_skills(dir: &Path) -> Result<CallToolResult, Failure> {
    let bundle = PINS.as_ref().map_err(|_| "invalid bundled pins")?;
    let dir = ["_vendor", "superpowers", "skills"]
        .into_iter()
        .try_fold(private_fixture_dir(dir)?, |dir, part| {
            openat(&dir, part, READ_DIRECTORY, Mode::empty())
        })?;
    let mut skills = Vec::with_capacity(bundle.skills.len());
    for pin in &bundle.skills {
        let content = read_pinned_skill(&dir, pin)?;
        skills.push(SkillSummary {
            id: &pin.id,
            version: &bundle.version,
            commit: &bundle.commit,
            blob_sha: &pin.blob_sha,
            size_bytes: content.len(),
            summary: skill_summary(&content),
        });
    }
    let value = SkillInventory {
        version: &bundle.version,
        commit: &bundle.commit,
        skills,
    };
    let mut result = CallToolResult::success(vec![ContentBlock::text(
        serde_json::to_string_pretty(&value)?,
    )]);
    result.structured_content = Some(serde_json::to_value(value)?);
    Ok(result)
}

struct Entry {
    tool: Tool,
    read: ReadFixture,
    unavailable: &'static str,
}

struct Spike {
    dir: PathBuf,
    tools: Vec<Entry>,
}

impl Spike {
    fn entry(&self, name: &str) -> Option<&Entry> {
        self.tools.iter().find(|entry| name == entry.tool.name)
    }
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
        .with_instructions("Experimental inventory on private read-only fixtures only.")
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
            self.tools.iter().map(|entry| entry.tool.clone()).collect(),
        ))
    }

    fn get_tool(&self, name: &str) -> Option<Tool> {
        self.entry(name).map(|entry| entry.tool.clone())
    }

    async fn call_tool(
        &self,
        params: CallToolRequestParams,
        _: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let Entry {
            read, unavailable, ..
        } = *self
            .entry(&params.name)
            .ok_or_else(|| ErrorData::invalid_params("Unknown tool", None))?;
        if params.arguments.is_some_and(|args| !args.is_empty()) {
            return Err(ErrorData::invalid_params(
                "inventory tools take no arguments",
                None,
            ));
        }
        let dir = self.dir.clone();
        let result = match tokio::task::spawn_blocking(move || read(&dir)).await {
            Ok(Ok(result)) => result,
            _ => CallToolResult::error(vec![ContentBlock::text(unavailable)]),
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
            .map(|(descriptor, read, unavailable)| {
                Ok(Entry {
                    tool: serde_json::from_str(descriptor)?,
                    read: *read,
                    unavailable,
                })
            })
            .collect::<Result<_, serde_json::Error>>()?,
    };
    server.serve(stdio()).await?.waiting().await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_exact_skill_pins_are_accepted() -> Result<(), Failure> {
        let manifest: serde_json::Value = serde_json::from_str(ASSET_MANIFEST)?;
        assert!(!read_skill_pins(ASSET_MANIFEST)?.skills.is_empty());
        for case in ["redirected", "duplicate", "bad_hash"] {
            let mut manifest = manifest.clone();
            let component = manifest["components"]
                .as_array_mut()
                .unwrap()
                .iter_mut()
                .find(|item| item["id"] == "superpowers")
                .unwrap();
            let skills = component["skills"].as_array_mut().unwrap();
            match case {
                "redirected" => skills[0]["path"] = serde_json::json!("../nearby.md"),
                "duplicate" => skills.push(skills[0].clone()),
                "bad_hash" => skills[0]["blob_sha"] = serde_json::json!("z".repeat(40)),
                _ => unreachable!(),
            }
            assert!(read_skill_pins(&manifest.to_string()).is_err(), "{case}");
        }
        Ok(())
    }

    #[test]
    fn summaries_match_frontmatter_and_heading_conventions() {
        assert_eq!(
            skill_summary("---\nname: demo\ndescription:  \"Кратко\"  \n---\n# ignored"),
            "Кратко"
        );
        assert_eq!(
            skill_summary("# Heading\n\nDo not return the body."),
            "Heading"
        );
        assert_eq!(
            skill_summary(&format!("# {}!", "é".repeat(160))),
            "é".repeat(160)
        );
    }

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
