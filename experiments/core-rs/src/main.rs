#![forbid(unsafe_code)]

//! Isolated MCP stdio experiment on disposable fixtures. Never consult MCP_LAB_STATE_DIR.
mod broker_health;
mod capacity;
mod dev_queue;
mod fixture;
mod git_worktree;
mod inventory;
mod migration_receipt;
mod native_process;
mod openspec;
mod openspec_native;
mod project_catalog;
mod project_name;
mod project_remotes;
mod queue_ledger;
mod resource_report;
mod scoped_queue;
mod sessions;
mod skills;
mod store_migration;
mod test_profiles;
mod workflow_results;
mod workflow_runs;
mod workspace_cli;
mod workspace_files;
mod workspace_metadata;

use std::{env, error::Error, path::PathBuf, sync::Arc};
use tokio::sync::Semaphore;

use fixture::Fixture;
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
use serde::Serialize;

type Failure = Box<dyn Error + Send + Sync>;

// Preserve owned UTF-8 allocations while retaining the existing lossy fallback.
fn decode_lossy_owned(bytes: Vec<u8>) -> String {
    String::from_utf8(bytes)
        .unwrap_or_else(|error| String::from_utf8_lossy(error.as_bytes()).into_owned())
}

// Lowercase hexadecimal identities share the same allocation-only encoder.
fn lower_hex(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut result = String::with_capacity(bytes.len() * 2);
    for &byte in bytes {
        result.push(char::from(HEX[usize::from(byte >> 4)]));
        result.push(char::from(HEX[usize::from(byte & 0x0f)]));
    }
    result
}

#[cfg(test)]
#[test]
fn lower_hex_matches_standard_format_for_all_bytes() {
    let bytes: Vec<u8> = (0..=u8::MAX).collect();
    let expected: String = bytes.iter().map(|byte| format!("{byte:02x}")).collect();
    assert_eq!(lower_hex(&bytes), expected);
    assert_eq!(lower_hex(&[]), "");
}

#[derive(Debug)]
struct ArgumentError(&'static str);

impl std::fmt::Display for ArgumentError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(self.0)
    }
}

impl std::error::Error for ArgumentError {}

/// Reject any argument key outside the tool's declared set with a fixed message.
fn reject_undeclared(
    args: &serde_json::Map<String, serde_json::Value>,
    allowed: &[&str],
    message: &'static str,
) -> Result<(), ErrorData> {
    if args.keys().any(|key| !allowed.contains(&key.as_str())) {
        return Err(ErrorData::invalid_params(message, None));
    }
    Ok(())
}

fn workspace_argument(
    args: &serde_json::Map<String, serde_json::Value>,
) -> Result<&str, ArgumentError> {
    match args.get("workspace_id") {
        Some(serde_json::Value::String(id)) => Ok(id),
        None => Err(ArgumentError("workspace_id: Field required")),
        _ => Err(ArgumentError(
            "workspace_id: Input should be a valid string",
        )),
    }
}
#[derive(Clone, Copy)]
enum FixtureTool {
    NoArgs(fn(&Fixture<'_>) -> Result<Payload, Failure>),
    OneString {
        argument: &'static str,
        read: fn(&Fixture<'_>, &str) -> Result<Payload, Failure>,
    },
    OpenSpecArtifact,
    OpenSpecNative(openspec_native::Tool),
    ProjectDiscover,
    ProjectAttach,
    GitWorktree(git_worktree::View),
    ProjectGitBranches,
    ProjectGitHistory,
    ProjectGitRemotes,
    ProjectGitValidate,
    WorkspaceRename,
    DevSessionOpen,
    DevResults,
    DevQueue,
    DevTestProfiles,
    DevReadFile,
    WorkspaceMetadata,
    StoreMigrationPreview,
}

const INVENTORY_ERROR: &str = "Invalid or unavailable registry snapshot";
const DESCRIPTORS: [(&str, FixtureTool, &str); 27] = [
    (
        include_str!("../workspace_list.json"),
        FixtureTool::NoArgs(inventory::workspace_list),
        INVENTORY_ERROR,
    ),
    (
        include_str!("../workspace_unregister_preview.json"),
        FixtureTool::OneString {
            argument: "workspace_id",
            read: inventory::workspace_unregister_preview,
        },
        "Error executing tool workspace_unregister_preview",
    ),
    (
        include_str!("../workspace_store_migration_preview.json"),
        FixtureTool::StoreMigrationPreview,
        "Error executing tool workspace_store_migration_preview",
    ),
    (
        include_str!("../workspace_migration_status.json"),
        FixtureTool::OneString {
            argument: "workspace_id",
            read: migration_receipt::status,
        },
        "Error executing tool workspace_migration_status",
    ),
    (
        include_str!("../workspace_rename.json"),
        FixtureTool::WorkspaceRename,
        "Error executing tool workspace_rename",
    ),
    (
        include_str!("../project_list.json"),
        FixtureTool::NoArgs(inventory::project_list),
        INVENTORY_ERROR,
    ),
    (
        include_str!("../project_discover.json"),
        FixtureTool::ProjectDiscover,
        "Error executing tool project_discover",
    ),
    (
        include_str!("../project_attach.json"),
        FixtureTool::ProjectAttach,
        "Error executing tool project_attach",
    ),
    (
        include_str!("../project_git_inspect.json"),
        FixtureTool::GitWorktree(git_worktree::View::Inspect),
        "Error executing tool project_git_inspect",
    ),
    (
        include_str!("../project_git_branches.json"),
        FixtureTool::ProjectGitBranches,
        "Error executing tool project_git_branches",
    ),
    (
        include_str!("../project_git_history.json"),
        FixtureTool::ProjectGitHistory,
        "Error executing tool project_git_history",
    ),
    (
        include_str!("../project_git_remotes.json"),
        FixtureTool::ProjectGitRemotes,
        "Error executing tool project_git_remotes",
    ),
    (
        include_str!("../project_git_validate.json"),
        FixtureTool::ProjectGitValidate,
        "Error executing tool project_git_validate",
    ),
    (
        include_str!("../dev_test_profiles.json"),
        FixtureTool::DevTestProfiles,
        "Error executing tool dev_test_profiles",
    ),
    (
        include_str!("../workspace_metadata_status.json"),
        FixtureTool::WorkspaceMetadata,
        "Error executing tool workspace_metadata_status",
    ),
    (
        include_str!("../dev_git_status.json"),
        FixtureTool::GitWorktree(git_worktree::View::Status),
        "Error executing tool dev_git_status",
    ),
    (
        include_str!("../dev_read_file.json"),
        FixtureTool::DevReadFile,
        "Error executing tool dev_read_file",
    ),
    (
        include_str!("../openspec_list.json"),
        FixtureTool::OpenSpecNative(openspec_native::Tool::List),
        "Error executing tool openspec_list",
    ),
    (
        include_str!("../openspec_show.json"),
        FixtureTool::OpenSpecNative(openspec_native::Tool::Show),
        "Error executing tool openspec_show",
    ),
    (
        include_str!("../openspec_instructions.json"),
        FixtureTool::OpenSpecNative(openspec_native::Tool::Instructions),
        "Error executing tool openspec_instructions",
    ),
    (
        include_str!("../openspec_read_artifact.json"),
        FixtureTool::OpenSpecArtifact,
        "Error executing tool openspec_read_artifact",
    ),
    (
        include_str!("../openspec_validate.json"),
        FixtureTool::OpenSpecNative(openspec_native::Tool::Validate),
        "Error executing tool openspec_validate",
    ),
    (
        include_str!("../developer_skills_list.json"),
        FixtureTool::NoArgs(skills::developer_skills_list),
        "Error executing tool developer_skills_list",
    ),
    (
        include_str!("../developer_skill_read.json"),
        FixtureTool::OneString {
            argument: "skill_id",
            read: skills::developer_skill_read,
        },
        "Error executing tool developer_skill_read",
    ),
    (
        include_str!("../dev_session_open.json"),
        FixtureTool::DevSessionOpen,
        "Error executing tool dev_session_open",
    ),
    (
        include_str!("../dev_results.json"),
        FixtureTool::DevResults,
        "Error executing tool dev_results",
    ),
    (
        include_str!("../dev_queue.json"),
        FixtureTool::DevQueue,
        "Error executing tool dev_queue",
    ),
];

// Keep old clients' text and structured representations without leaking MCP
// types into the workspace, project, or skill projections.
struct Payload {
    text: Vec<String>,
    structured: serde_json::Value,
}

impl Payload {
    fn object(value: impl Serialize) -> Result<Self, Failure> {
        // Serialize once: the pretty text is derived from the structured value
        // (serde_json preserves key order), halving per-call serialization.
        let structured = serde_json::to_value(value)?;
        Ok(Self {
            text: vec![serde_json::to_string_pretty(&structured)?],
            structured,
        })
    }

    fn rows<T: Serialize>(rows: Vec<T>) -> Result<Self, Failure> {
        // Preserve fallible serialization; json! would panic on a custom
        // serializer error instead of returning the tool's normal error.
        let rows = rows
            .into_iter()
            .map(serde_json::to_value)
            .collect::<Result<Vec<_>, _>>()?;
        let text = rows
            .iter()
            .map(serde_json::to_string_pretty)
            .collect::<Result<_, _>>()?;
        let structured = serde_json::Value::Object(
            [("result".into(), serde_json::Value::Array(rows))]
                .into_iter()
                .collect(),
        );
        Ok(Self { text, structured })
    }

    fn into_result(self) -> CallToolResult {
        let mut result =
            CallToolResult::success(self.text.into_iter().map(ContentBlock::text).collect());
        result.structured_content = Some(self.structured);
        result
    }
}

#[cfg(test)]
mod payload_tests {
    use super::*;
    use std::cell::Cell;

    #[derive(Serialize)]
    struct Row<'a> {
        label: &'a str,
        amount: f64,
        enabled: bool,
    }

    #[test]
    fn payload_preserves_text_and_structured_representation() {
        let row = || Row {
            label: "Пример\n",
            amount: -0.0,
            enabled: true,
        };
        let expected = serde_json::to_string_pretty(&row()).unwrap();
        let value = serde_json::to_value(row()).unwrap();
        let object = Payload::object(row()).unwrap();
        assert_eq!(object.text, vec![expected.clone()]);
        assert_eq!(object.structured, value);
        let rows = Payload::rows(vec![row(), row()]).unwrap();
        assert_eq!(rows.text, vec![expected.clone(), expected]);
        assert_eq!(
            rows.structured,
            serde_json::json!({"result": [value.clone(), value]})
        );
        let empty = Payload::rows(Vec::<Row<'_>>::new()).unwrap();
        assert!(empty.text.is_empty());
        assert_eq!(empty.structured, serde_json::json!({"result": []}));
    }

    struct Fails;
    impl Serialize for Fails {
        fn serialize<S: serde::Serializer>(&self, _: S) -> Result<S::Ok, S::Error> {
            Err(serde::ser::Error::custom("fixture failure"))
        }
    }

    #[test]
    fn serialization_errors_are_returned_without_panicking() {
        assert!(Payload::object(Fails).is_err());
        assert!(Payload::rows(vec![Fails]).is_err());
    }

    struct Counted<'a>(&'a Cell<usize>);
    impl Serialize for Counted<'_> {
        fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
            self.0.set(self.0.get() + 1);
            serializer.serialize_str("once")
        }
    }

    #[test]
    fn each_source_value_is_serialized_once() {
        let count = Cell::new(0);
        Payload::object(Counted(&count)).unwrap();
        assert_eq!(count.get(), 1);
        Payload::rows(vec![Counted(&count), Counted(&count)]).unwrap();
        assert_eq!(count.get(), 3);
    }
}

struct Entry {
    tool: Tool,
    read: FixtureTool,
    unavailable: &'static str,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Profile {
    Full,
    ReadOnly,
    ProjectManagement,
}

// Keep admission with the actual blocking work, even if its MCP request is cancelled.
async fn run_blocking<T: Send + 'static>(
    slots: &Arc<Semaphore>,
    cancelled: impl std::future::Future<Output = ()>,
    work: impl FnOnce() -> T + Send + 'static,
) -> Option<T> {
    // rmcp signals cancellation through RequestContext::ct; the handler future
    // is not necessarily dropped. Do not start a cancelled queued operation.
    let permit = tokio::select! {
        biased;
        _ = cancelled => return None,
        permit = Arc::clone(slots).acquire_owned() => permit.ok()?,
    };
    tokio::task::spawn_blocking(move || {
        let _permit = permit;
        work()
    })
    .await
    .ok()
}

struct Spike {
    dir: PathBuf,
    writable: bool,
    queue_fixture: bool,
    worktree_fixture: bool,
    profile: Profile,
    sessions: sessions::Sessions,
    blocking: Arc<Semaphore>,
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
        .with_instructions("Experimental MCP on private fixtures only; writes require explicit fixture write access.")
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
        context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let Entry {
            read, unavailable, ..
        } = *self
            .entry(&params.name)
            .ok_or_else(|| ErrorData::invalid_params("Unknown tool", None))?;
        let writable = self.writable;
        let permitted = match read {
            FixtureTool::ProjectAttach => writable && self.profile != Profile::ReadOnly,
            FixtureTool::WorkspaceRename => writable && self.profile == Profile::Full,
            FixtureTool::StoreMigrationPreview => writable && self.profile == Profile::Full,
            FixtureTool::DevSessionOpen | FixtureTool::DevReadFile => self.profile == Profile::Full,
            _ => true,
        };
        // Permission must be checked before processing arguments or touching the fixture.
        if !permitted {
            let message = if matches!(
                read,
                FixtureTool::DevSessionOpen
                    | FixtureTool::DevReadFile
                    | FixtureTool::StoreMigrationPreview
            ) {
                format!("{unavailable}: this connection does not authorize the requested operation")
            } else {
                unavailable.into()
            };
            return Ok(CallToolResult::error(vec![ContentBlock::text(message)]).into());
        }
        if matches!(read, FixtureTool::GitWorktree(_)) && !self.worktree_fixture {
            return Ok(CallToolResult::error(vec![ContentBlock::text(format!(
                "{unavailable}: closed synthetic worktree opt-in is required"
            ))])
            .into());
        }
        let dir = self.dir.clone();
        macro_rules! blocking {
            ($work:expr) => {
                run_blocking(&self.blocking, context.ct.cancelled(), $work).await
            };
        }
        let task = match read {
            FixtureTool::DevSessionOpen => {
                if params.arguments.is_some_and(|args| !args.is_empty()) {
                    return Err(ErrorData::invalid_params(
                        "dev_session_open takes no arguments",
                        None,
                    ));
                }
                let result = self.sessions.issue().and_then(Payload::object).map_or_else(
                    |_| CallToolResult::error(vec![ContentBlock::text(unavailable)]),
                    Payload::into_result,
                );
                return Ok(result.into());
            }
            FixtureTool::DevResults => {
                let args = params.arguments.unwrap_or_default();
                reject_undeclared(
                    &args,
                    &workflow_results::ARGUMENTS,
                    "dev_results accepts only declared arguments",
                )?;
                let Ok(request) = serde_json::from_value::<workflow_results::Request>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                let principal = match self.sessions.principal(request.session_token.as_deref()) {
                    Ok(principal) => principal,
                    Err(message) => {
                        return Ok(CallToolResult::error(vec![ContentBlock::text(format!(
                            "{unavailable}: {message}"
                        ))])
                        .into());
                    }
                };
                if let Err(error) = workflow_runs::validate_id(&request.run_id) {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(format!(
                        "{unavailable}: {error}"
                    ))])
                    .into());
                }
                let full = self.profile == Profile::Full;
                blocking!(move || {
                    workflow_results::results(
                        &Fixture::open_disposable(&dir, writable)?,
                        &request,
                        &principal,
                        full,
                        writable,
                    )
                })
            }
            FixtureTool::DevReadFile => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let workspace_id = workspace_argument(&args)?;
                let query = workspace_files::Query::parse(&args)?;
                workspace_files::read(&Fixture::open_rollback_snapshot(&dir)?, workspace_id, query)
            }),
            FixtureTool::GitWorktree(view) => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let workspace_id = workspace_argument(&args)?;
                git_worktree::query(&Fixture::open_rollback_snapshot(&dir)?, workspace_id, view)
            }),
            FixtureTool::WorkspaceMetadata => blocking!(move || {
                workspace_metadata::status(&dir, params.arguments.unwrap_or_default())
            }),
            FixtureTool::StoreMigrationPreview => {
                let args = params.arguments.unwrap_or_default();
                reject_undeclared(
                    &args,
                    &["workspace_id"],
                    "workspace_store_migration_preview accepts only workspace_id",
                )?;
                let Some(serde_json::Value::String(value)) = args.get("workspace_id") else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(
                        "workspace_store_migration_preview requires a string workspace_id",
                    )])
                    .into());
                };
                match store_migration::validate_workspace_id(value) {
                    Ok(()) => {
                        let value = value.clone();
                        blocking!(move || {
                            store_migration::preview(&Fixture::open(&dir, writable)?, &value)
                        })
                    }
                    Err(error) => Some(Err(error.into())),
                }
            }
            FixtureTool::ProjectGitRemotes | FixtureTool::ProjectGitValidate => {
                blocking!(move || {
                    let args = params.arguments.unwrap_or_default();
                    let workspace_id = workspace_argument(&args)?;
                    let fixture = Fixture::open_rollback_snapshot(&dir)?;
                    if matches!(read, FixtureTool::ProjectGitRemotes) {
                        project_catalog::remotes(&fixture, workspace_id)
                    } else {
                        project_catalog::validate(&fixture, workspace_id)
                    }
                })
            }
            FixtureTool::ProjectGitBranches | FixtureTool::ProjectGitHistory => {
                blocking!(move || {
                    let args = params.arguments.unwrap_or_default();
                    let workspace_id = workspace_argument(&args)?;
                    if matches!(read, FixtureTool::ProjectGitBranches) {
                        project_catalog::branches(
                            &Fixture::open_rollback_snapshot(&dir)?,
                            workspace_id,
                        )
                    } else {
                        let query = project_catalog::HistoryQuery::parse(&args)?;
                        project_catalog::history(
                            &Fixture::open_rollback_snapshot(&dir)?,
                            workspace_id,
                            query,
                        )
                    }
                })
            }
            FixtureTool::DevQueue | FixtureTool::DevTestProfiles => {
                let queue_fixture = self.queue_fixture;
                let args = params.arguments.unwrap_or_default();
                blocking!(move || match read {
                    FixtureTool::DevQueue => dev_queue::read(&dir, queue_fixture, args),
                    _ => test_profiles::discover(&dir, queue_fixture, args),
                })
            }
            FixtureTool::ProjectDiscover | FixtureTool::ProjectAttach => {
                let attach = matches!(read, FixtureTool::ProjectAttach);
                let keys: &[&str] = if attach {
                    &["name", "path"]
                } else {
                    &["query"]
                };
                let params = params.arguments.unwrap_or_default();
                reject_undeclared(
                    &params,
                    keys,
                    "project tool accepts only declared arguments",
                )?;
                let params = serde_json::Value::Object(params);
                blocking!(move || {
                    if attach {
                        let request = serde_json::from_value(params)?;
                        project_catalog::attach(&Fixture::open(&dir, writable)?, &request)
                    } else {
                        let request = serde_json::from_value(params)?;
                        project_catalog::discover(&Fixture::open(&dir, writable)?, &request)
                    }
                })
            }
            FixtureTool::WorkspaceRename => {
                let args = params.arguments.unwrap_or_default();
                reject_undeclared(
                    &args,
                    &inventory::RENAME_ARGUMENTS,
                    "workspace_rename accepts only declared arguments",
                )?;
                blocking!(move || {
                    let request = serde_json::from_value(serde_json::Value::Object(args))?;
                    inventory::workspace_rename(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::NoArgs(read) => {
                if params.arguments.is_some_and(|args| !args.is_empty()) {
                    return Err(ErrorData::invalid_params(
                        "inventory tools take no arguments",
                        None,
                    ));
                }
                blocking!(move || read(&Fixture::open(&dir, writable)?))
            }
            FixtureTool::OneString { argument, read } => {
                let mut args = params.arguments.unwrap_or_default();
                if args.keys().any(|key| key != argument) {
                    return Err(ErrorData::invalid_params(
                        format!("{} accepts only {argument}", params.name),
                        None,
                    ));
                }
                let Some(serde_json::Value::String(value)) = args.remove(argument) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(format!(
                        "{} requires a string {argument}",
                        params.name
                    ))])
                    .into());
                };
                blocking!(move || read(&Fixture::open(&dir, writable)?, &value))
            }
            FixtureTool::OpenSpecNative(tool) => {
                let args = params.arguments.unwrap_or_default();
                if args.keys().any(|key| !tool.permits(key)) {
                    return Err(ErrorData::invalid_params(
                        "native OpenSpec tools accept only declared arguments",
                        None,
                    ));
                }
                blocking!(move || {
                    openspec_native::call(
                        &Fixture::open(&dir, writable)?,
                        tool,
                        serde_json::Value::Object(args),
                    )
                })
            }
            FixtureTool::OpenSpecArtifact => {
                let args = params.arguments.unwrap_or_default();
                reject_undeclared(
                    &args,
                    openspec::ARGUMENTS,
                    "openspec_read_artifact accepts only declared arguments",
                )?;
                let Ok(request) = serde_json::from_value(serde_json::Value::Object(args)) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(
                        "openspec_read_artifact requires workspace_id, change and artifact strings; capability is optional",
                    )])
                    .into());
                };
                blocking!(move || {
                    openspec::read_artifact(&Fixture::open(&dir, writable)?, &request)
                })
            }
        };
        let result = match task {
            Some(Ok(payload)) => payload.into_result(),
            Some(Err(error)) => {
                // Expose only fixed domain messages, never parser details or process stderr.
                let message = if matches!(
                    read,
                    FixtureTool::OpenSpecNative(openspec_native::Tool::List)
                ) {
                    error
                        .downcast_ref::<openspec_native::ReadError>()
                        .map_or_else(|| unavailable.into(), ToString::to_string)
                } else if let Some(domain) = error.downcast_ref::<dev_queue::QueueError>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<test_profiles::ProfileError>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<ArgumentError>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<workspace_files::ReadError>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<git_worktree::StatusError>()
                    && matches!(read, FixtureTool::GitWorktree(git_worktree::View::Status))
                {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<migration_receipt::StatusError>()
                {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<store_migration::PreviewError>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<workflow_runs::RunError>() {
                    format!("{unavailable}: {domain}")
                } else {
                    unavailable.into()
                };
                CallToolResult::error(vec![ContentBlock::text(message)])
            }
            _ => CallToolResult::error(vec![ContentBlock::text(unavailable)]),
        };
        Ok(result.into())
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), Failure> {
    let mut args = env::args_os().skip(1);
    let first = args.next();
    if first.as_deref() == Some(std::ffi::OsStr::new("workspace")) {
        std::process::exit(workspace_cli::run(args));
    }
    let profile = match first {
        None => Profile::Full,
        Some(flag) if flag == "--read-only" => Profile::ReadOnly,
        Some(flag) if flag == "--project-management" => Profile::ProjectManagement,
        Some(_) => return Err("unsupported fixture profile".into()),
    };
    if args.next().is_some() {
        return Err("fixture profiles are mutually exclusive".into());
    }
    let writable = match env::var_os("MCP_LAB_SPIKE_WRITABLE") {
        None => false,
        Some(value) if value == "1" => true,
        Some(_) => return Err("MCP_LAB_SPIKE_WRITABLE must be explicitly 1 or unset".into()),
    };
    let server = Spike {
        dir: env::var_os("MCP_LAB_SPIKE_DIR")
            .ok_or("MCP_LAB_SPIKE_DIR is required")?
            .into(),
        writable,
        queue_fixture: env::var_os("MCP_LAB_SPIKE_QUEUE").is_some_and(|value| value == "1"),
        worktree_fixture: env::var_os("MCP_LAB_SPIKE_WORKTREE_STATUS")
            .is_some_and(|value| value == "1"),
        profile,
        sessions: sessions::Sessions::new()?,
        blocking: Arc::new(Semaphore::new(
            std::thread::available_parallelism().map_or(1, |count| count.get()),
        )),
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
mod workflow_contract;

#[cfg(test)]
mod argument_tests {
    use super::*;
    use serde_json::json;

    fn args(value: serde_json::Value) -> serde_json::Map<String, serde_json::Value> {
        serde_json::from_value(value).unwrap()
    }

    #[test]
    fn workspace_argument_requires_a_string_id() {
        assert_eq!(
            workspace_argument(&args(json!({"workspace_id": "w"}))).unwrap(),
            "w"
        );
        assert!(workspace_argument(&args(json!({}))).is_err());
        assert!(workspace_argument(&args(json!({"workspace_id": 42}))).is_err());
    }
}

#[cfg(test)]
mod blocking_admission_tests {
    use super::*;
    use std::{future::Future, task::Poll};
    use tokio::sync::oneshot;

    #[tokio::test]
    async fn cancellation_keeps_slot_until_blocking_work_exits() {
        let slots = Arc::new(Semaphore::new(1));
        let (started_tx, started_rx) = oneshot::channel();
        let (release_tx, release_rx) = std::sync::mpsc::channel();
        let worker_slots = Arc::clone(&slots);
        let request = tokio::spawn(async move {
            run_blocking(&worker_slots, std::future::pending(), move || {
                started_tx.send(()).unwrap();
                release_rx.recv().unwrap();
            })
            .await
        });
        started_rx.await.unwrap();
        request.abort();
        assert!(request.await.unwrap_err().is_cancelled());
        let retained = slots.try_acquire().is_err();
        release_tx.send(()).unwrap();
        assert!(retained);
        assert_eq!(
            run_blocking(&slots, std::future::pending(), || 42).await,
            Some(42)
        );
    }

    #[tokio::test]
    async fn cancelled_waiter_never_starts_blocking_work() {
        let slots = Arc::new(Semaphore::new(1));
        let occupied = slots.acquire().await.unwrap();
        let started = Arc::new(std::sync::atomic::AtomicBool::new(false));
        let flag = Arc::clone(&started);
        let mut queued = Box::pin(run_blocking(&slots, std::future::pending(), move || {
            flag.store(true, std::sync::atomic::Ordering::SeqCst);
        }));
        std::future::poll_fn(|cx| {
            assert!(queued.as_mut().poll(cx).is_pending());
            Poll::Ready(())
        })
        .await;
        drop(queued);
        drop(occupied);
        assert_eq!(
            run_blocking(&slots, std::future::pending(), || 7).await,
            Some(7)
        );
        assert!(!started.load(std::sync::atomic::Ordering::SeqCst));
    }

    #[tokio::test]
    async fn cancellation_signal_prevents_queued_work_without_dropping_handler() {
        let slots = Arc::new(Semaphore::new(1));
        let occupied = slots.acquire().await.unwrap();
        let (cancel_tx, cancel_rx) = oneshot::channel();
        let mut queued = Box::pin(run_blocking(
            &slots,
            async {
                let _ = cancel_rx.await;
            },
            || panic!("cancelled queued operation must not execute"),
        ));
        std::future::poll_fn(|cx| {
            assert!(queued.as_mut().poll(cx).is_pending());
            Poll::Ready(())
        })
        .await;
        cancel_tx.send(()).unwrap();
        assert_eq!(queued.await, None);
        drop(occupied);
        assert_eq!(
            run_blocking(&slots, std::future::ready(()), || 42).await,
            None
        );
        assert_eq!(
            run_blocking(&slots, std::future::pending(), || 42).await,
            Some(42)
        );
    }
}
