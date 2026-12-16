#![forbid(unsafe_code)]

//! Isolated, read-only MCP stdio experiment. Never consult MCP_LAB_STATE_DIR.
mod fixture;
mod inventory;
mod migration_receipt;
mod native_process;
mod openspec;
mod openspec_native;
mod skills;

use std::{env, error::Error, path::PathBuf};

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
#[derive(Clone, Copy)]
enum ReadFixture {
    NoArgs(fn(&Fixture<'_>) -> Result<Payload, Failure>),
    OneString {
        argument: &'static str,
        read: fn(&Fixture<'_>, &str) -> Result<Payload, Failure>,
    },
    OpenSpecArtifact,
    OpenSpecNative(openspec_native::Tool),
}

const INVENTORY_ERROR: &str = "Invalid or unavailable registry snapshot";
const DESCRIPTORS: [(&str, ReadFixture, &str); 10] = [
    (
        include_str!("../workspace_list.json"),
        ReadFixture::NoArgs(inventory::workspace_list),
        INVENTORY_ERROR,
    ),
    (
        include_str!("../workspace_unregister_preview.json"),
        ReadFixture::OneString {
            argument: "workspace_id",
            read: inventory::workspace_unregister_preview,
        },
        "Error executing tool workspace_unregister_preview",
    ),
    (
        include_str!("../workspace_migration_status.json"),
        ReadFixture::OneString {
            argument: "workspace_id",
            read: migration_receipt::status,
        },
        "Error executing tool workspace_migration_status",
    ),
    (
        include_str!("../project_list.json"),
        ReadFixture::NoArgs(inventory::project_list),
        INVENTORY_ERROR,
    ),
    (
        include_str!("../openspec_list.json"),
        ReadFixture::OpenSpecNative(openspec_native::Tool::List),
        "Error executing tool openspec_list",
    ),
    (
        include_str!("../openspec_show.json"),
        ReadFixture::OpenSpecNative(openspec_native::Tool::Show),
        "Error executing tool openspec_show",
    ),
    (
        include_str!("../openspec_read_artifact.json"),
        ReadFixture::OpenSpecArtifact,
        "Error executing tool openspec_read_artifact",
    ),
    (
        include_str!("../openspec_validate.json"),
        ReadFixture::OpenSpecNative(openspec_native::Tool::Validate),
        "Error executing tool openspec_validate",
    ),
    (
        include_str!("../developer_skills_list.json"),
        ReadFixture::NoArgs(skills::developer_skills_list),
        "Error executing tool developer_skills_list",
    ),
    (
        include_str!("../developer_skill_read.json"),
        ReadFixture::OneString {
            argument: "skill_id",
            read: skills::developer_skill_read,
        },
        "Error executing tool developer_skill_read",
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
        Ok(Self {
            text: vec![serde_json::to_string_pretty(&value)?],
            structured: serde_json::to_value(value)?,
        })
    }

    fn rows<T: Serialize>(rows: Vec<T>) -> Result<Self, Failure> {
        Ok(Self {
            text: rows
                .iter()
                .map(serde_json::to_string_pretty)
                .collect::<Result<_, _>>()?,
            structured: serde_json::json!({"result": rows}),
        })
    }

    fn into_result(self) -> CallToolResult {
        let mut result =
            CallToolResult::success(self.text.into_iter().map(ContentBlock::text).collect());
        result.structured_content = Some(self.structured);
        result
    }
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
        .with_instructions("Experimental reads on private read-only fixtures only.")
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
        let dir = self.dir.clone();
        let task = match read {
            ReadFixture::NoArgs(read) => {
                if params.arguments.is_some_and(|args| !args.is_empty()) {
                    return Err(ErrorData::invalid_params(
                        "inventory tools take no arguments",
                        None,
                    ));
                }
                tokio::task::spawn_blocking(move || read(&Fixture::open(&dir)?))
            }
            ReadFixture::OneString { argument, read } => {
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
                tokio::task::spawn_blocking(move || read(&Fixture::open(&dir)?, &value))
            }
            ReadFixture::OpenSpecNative(tool) => {
                let args = params.arguments.unwrap_or_default();
                if args.keys().any(|key| !tool.permits(key)) {
                    return Err(ErrorData::invalid_params(
                        "native OpenSpec tools accept only declared arguments",
                        None,
                    ));
                }
                tokio::task::spawn_blocking(move || {
                    openspec_native::call(
                        &Fixture::open(&dir)?,
                        tool,
                        serde_json::Value::Object(args),
                    )
                })
            }
            ReadFixture::OpenSpecArtifact => {
                let args = params.arguments.unwrap_or_default();
                if args
                    .keys()
                    .any(|key| !openspec::ARGUMENTS.contains(&key.as_str()))
                {
                    return Err(ErrorData::invalid_params(
                        "openspec_read_artifact accepts only declared arguments",
                        None,
                    ));
                }
                let Ok(request) = serde_json::from_value(serde_json::Value::Object(args)) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(
                        "openspec_read_artifact requires workspace_id, change and artifact strings; capability is optional",
                    )])
                    .into());
                };
                tokio::task::spawn_blocking(move || {
                    openspec::read_artifact(&Fixture::open(&dir)?, &request)
                })
            }
        };
        let result = match task.await {
            Ok(Ok(payload)) => payload.into_result(),
            Ok(Err(error)) => {
                // Expose only fixed domain messages, never parser details or process stderr.
                let message = if matches!(
                    read,
                    ReadFixture::OpenSpecNative(openspec_native::Tool::List)
                ) {
                    error
                        .downcast_ref::<openspec_native::ReadError>()
                        .map_or_else(|| unavailable.into(), ToString::to_string)
                } else if let Some(domain) = error.downcast_ref::<migration_receipt::StatusError>()
                {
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
