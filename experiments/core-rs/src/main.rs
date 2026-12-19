#![forbid(unsafe_code)]
//! MCP and operator CLI. Only observation and explicit inventory commands read live state.
mod artifacts;
mod broker;
mod broker_health;
mod capacity;
mod cli;
mod codebase_docs;
mod deploy;
mod dev_queue;
mod dev_tasks;
mod dev_workflow;
mod developer_components;
mod extras;
mod fixture;
mod git_worktree;
mod infrastructure;
mod integration;
mod inventory;
mod lab;
mod live_dev;
mod local_transport;
mod migration_receipt;
mod native_binary;
mod native_process;
mod observer;
mod openspec;
mod openspec_native;
mod orchestrator;
mod project_catalog;
mod project_name;
mod project_remotes;
mod projects_cli;
mod python_text;
mod queue_ledger;
mod registry_cli;
mod registry_init;
mod resource_report;
mod scoped_queue;
mod sessions;
mod skills;
mod store_migration;
mod test_profiles;
mod verify_worker;
mod workflow_results;
mod workflow_runs;
mod workspace_cli;
mod workspace_files;
mod workspace_metadata;

use std::{collections::HashMap, env, error::Error, path::PathBuf, sync::Arc};
use tokio::sync::Semaphore;

use fixture::Fixture;
use rmcp::{
    RoleServer, ServerHandler, ServiceExt,
    model::{
        CallToolRequestParams, CallToolResponse, CallToolResult, ContentBlock, ErrorCode,
        ErrorData, GetPromptRequestParams, GetPromptResponse, Implementation, ListToolsResult,
        PaginatedRequestParams, ReadResourceRequestParams, ReadResourceResponse,
        ServerCapabilities, ServerConfig, Tool,
    },
    service::{NotificationContext, RequestContext},
    transport::stdio,
};
use serde::Serialize;

type Failure = Box<dyn Error + Send + Sync>;

/// Decode once, preserving insertion order and rejecting duplicate keys at every depth.
fn parse_unique_json(bytes: &[u8]) -> Result<serde_json::Value, serde_json::Error> {
    use serde::{
        Deserialize,
        de::{self, MapAccess, SeqAccess, Visitor},
    };
    use serde_json::{Map, Value};
    use std::fmt;

    struct UniqueJsonValue(Value);

    impl<'de> Deserialize<'de> for UniqueJsonValue {
        fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
            struct UniqueJsonVisitor;
            impl<'de> Visitor<'de> for UniqueJsonVisitor {
                type Value = UniqueJsonValue;

                fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                    f.write_str("JSON without duplicate object keys")
                }
                fn visit_bool<E: de::Error>(self, value: bool) -> Result<Self::Value, E> {
                    Ok(UniqueJsonValue(Value::Bool(value)))
                }
                fn visit_i64<E: de::Error>(self, value: i64) -> Result<Self::Value, E> {
                    Ok(UniqueJsonValue(Value::from(value)))
                }
                fn visit_u64<E: de::Error>(self, value: u64) -> Result<Self::Value, E> {
                    Ok(UniqueJsonValue(Value::from(value)))
                }
                fn visit_f64<E: de::Error>(self, value: f64) -> Result<Self::Value, E> {
                    serde_json::Number::from_f64(value)
                        .map(|number| UniqueJsonValue(Value::Number(number)))
                        .ok_or_else(|| E::custom("invalid JSON number"))
                }
                fn visit_str<E: de::Error>(self, value: &str) -> Result<Self::Value, E> {
                    Ok(UniqueJsonValue(Value::String(value.to_owned())))
                }
                fn visit_string<E: de::Error>(self, value: String) -> Result<Self::Value, E> {
                    Ok(UniqueJsonValue(Value::String(value)))
                }
                fn visit_unit<E: de::Error>(self) -> Result<Self::Value, E> {
                    Ok(UniqueJsonValue(Value::Null))
                }
                fn visit_seq<A: SeqAccess<'de>>(
                    self,
                    mut input: A,
                ) -> Result<Self::Value, A::Error> {
                    let mut values = Vec::new();
                    while let Some(UniqueJsonValue(value)) = input.next_element()? {
                        values.push(value);
                    }
                    Ok(UniqueJsonValue(Value::Array(values)))
                }
                fn visit_map<A: MapAccess<'de>>(
                    self,
                    mut input: A,
                ) -> Result<Self::Value, A::Error> {
                    let mut values = Map::new();
                    while let Some(key) = input.next_key::<String>()? {
                        let serde_json::map::Entry::Vacant(entry) = values.entry(key) else {
                            return Err(de::Error::custom("duplicate JSON object key"));
                        };
                        let UniqueJsonValue(value) = input.next_value()?;
                        entry.insert(value);
                    }
                    Ok(UniqueJsonValue(Value::Object(values)))
                }
            }
            deserializer.deserialize_any(UniqueJsonVisitor)
        }
    }

    serde_json::from_slice::<UniqueJsonValue>(bytes).map(|value| value.0)
}

#[test]
fn unique_json_preserves_order_and_rejects_ambiguous_frames() {
    let value = parse_unique_json(br#"{"z":[true,null,1,-2,0.5],"a":"ok"}"#).unwrap();
    assert_eq!(value.to_string(), r#"{"z":[true,null,1,-2,0.5],"a":"ok"}"#);
    for invalid in [
        br#"{"ok":true,"ok":false}"#.as_slice(),
        br#"{"nested":{"a":1,"\u0061":2}}"#,
        br#"[{"x":1,"x":2}]"#,
        br#"{"n":NaN}"#,
        br#"{} {}"#,
        b"{\"s\":\"\xff\"}",
    ] {
        assert!(parse_unique_json(invalid).is_err());
    }
}

/// Serialize with a byte ceiling, including JSON escape expansion. Callers
/// writing to disk must discard their temporary file on failure.
fn write_json_bounded(
    output: &mut impl std::io::Write,
    value: &(impl Serialize + ?Sized),
    limit: usize,
) -> Result<(), serde_json::Error> {
    use std::io::{self, Write};
    struct Limited<'a, W> {
        output: &'a mut W,
        remaining: usize,
    }
    impl<W: Write> Write for Limited<'_, W> {
        fn write(&mut self, data: &[u8]) -> io::Result<usize> {
            if data.len() > self.remaining {
                return Err(io::ErrorKind::FileTooLarge.into());
            }
            let written = self.output.write(data)?;
            self.remaining -= written;
            Ok(written)
        }
        fn flush(&mut self) -> io::Result<()> {
            self.output.flush()
        }
    }
    serde_json::to_writer(
        &mut Limited {
            output,
            remaining: limit,
        },
        value,
    )
}

/// Extend a wire buffer without exceeding its allocation budget. The reserved
/// suffix is counted before any allocation or mutation (e.g. a final newline).
fn extend_bounded(
    bytes: &mut Vec<u8>,
    data: &[u8],
    limit: usize,
    suffix: usize,
) -> std::io::Result<()> {
    use std::io;
    let needed = bytes
        .len()
        .checked_add(data.len())
        .and_then(|len| len.checked_add(suffix))
        .filter(|&len| len <= limit)
        .ok_or(io::ErrorKind::FileTooLarge)?;
    if needed > bytes.capacity() {
        let capacity = needed
            .max(bytes.capacity().saturating_mul(2))
            .max(256)
            .min(limit);
        bytes
            .try_reserve_exact(capacity - bytes.len())
            .map_err(io::Error::other)?;
    }
    bytes.extend_from_slice(data);
    Ok(())
}

/// Serialize a bounded in-memory frame; reserve the delimiter before encoding.
fn json_bytes_bounded(
    value: &(impl Serialize + ?Sized),
    limit: usize,
    newline: bool,
) -> Result<Vec<u8>, serde_json::Error> {
    use std::io::{self, Write};
    struct Buffer {
        bytes: Vec<u8>,
        limit: usize,
        suffix: usize,
    }
    impl Write for Buffer {
        fn write(&mut self, data: &[u8]) -> io::Result<usize> {
            extend_bounded(&mut self.bytes, data, self.limit, self.suffix)?;
            Ok(data.len())
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }
    let suffix = usize::from(newline);
    let mut buffer = Buffer {
        bytes: Vec::new(),
        limit,
        suffix,
    };
    serde_json::to_writer(&mut buffer, value)?;
    if newline {
        buffer.bytes.push(b'\n');
    }
    Ok(buffer.bytes)
}

#[test]
fn shared_wire_buffer_rejects_overflow_without_mutation() {
    for limit in [0, 1, 17, 256, 8193] {
        let mut bytes = Vec::new();
        if limit != 0 {
            extend_bounded(&mut bytes, &vec![b'x'; limit - 1], limit, 1).unwrap();
            assert!(bytes.capacity() <= limit);
            let before = bytes.clone();
            let capacity = bytes.capacity();
            assert!(extend_bounded(&mut bytes, b"y", limit, 1).is_err());
            assert_eq!(bytes, before);
            assert_eq!(bytes.capacity(), capacity);
            extend_bounded(&mut bytes, b"\n", limit, 0).unwrap();
            assert_eq!(bytes.len(), limit);
        }
        let before = bytes.clone();
        let capacity = bytes.capacity();
        assert_eq!(
            extend_bounded(&mut bytes, b"x", limit, usize::MAX)
                .unwrap_err()
                .kind(),
            std::io::ErrorKind::FileTooLarge
        );
        assert_eq!(bytes, before);
        assert_eq!(bytes.capacity(), capacity);
    }
}

#[test]
fn bounded_json_preserves_wire_and_enforces_exact_byte_limit() {
    let value = serde_json::json!({"unicode": "Я🙂", "escaped": "\n\u{0001}", "number": 1.0});
    let expected = serde_json::to_vec(&value).unwrap();
    for newline in [false, true] {
        let limit = expected.len() + usize::from(newline);
        let actual = json_bytes_bounded(&value, limit, newline).unwrap();
        assert_eq!(&actual[..expected.len()], expected);
        assert_eq!(actual.len(), limit);
        assert!(actual.capacity() <= limit);
        if newline {
            assert_eq!(actual.last(), Some(&b'\n'));
        }
        assert_eq!(
            json_bytes_bounded(&value, limit - 1, newline)
                .unwrap_err()
                .io_error_kind(),
            Some(std::io::ErrorKind::FileTooLarge)
        );
    }
    let mut output = Vec::new();
    assert!(write_json_bounded(&mut output, &value, expected.len() - 1).is_err());
    assert!(output.len() < expected.len());
}

const HEX: [u8; 16] = *b"0123456789abcdef";

/// Lowercase hex encoding of a byte slice.
fn lower_hex(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        out.push(HEX[(byte >> 4) as usize] as char);
        out.push(HEX[(byte & 0xf) as usize] as char);
    }
    out
}

/// Lossy UTF-8 decode that consumes the owned buffer.
fn decode_lossy_owned(bytes: Vec<u8>) -> String {
    match String::from_utf8(bytes) {
        Ok(text) => text,
        Err(error) => String::from_utf8_lossy(error.as_bytes()).into_owned(),
    }
}

#[test]
fn owned_lossy_decode_matches_std_for_byte_sequences() {
    // All single- and two-byte combinations, plus longer mixed sequences.
    for a in 0..=u8::MAX {
        let single = vec![a];
        assert_eq!(
            decode_lossy_owned(single.clone()),
            String::from_utf8_lossy(&single)
        );
        for b in 0..=u8::MAX {
            let pair = vec![a, b];
            assert_eq!(
                decode_lossy_owned(pair.clone()),
                String::from_utf8_lossy(&pair)
            );
        }
    }
    for bytes in [
        vec![],
        "MCP Lab: Я🙂".as_bytes().to_vec(),
        vec![0xe2, 0x82, 0xff, b'a', 0xf0, 0x9f, 0x99, 0x82],
        vec![b'x'; 256 * 1024],
    ] {
        let expected = String::from_utf8_lossy(&bytes).into_owned();
        let pointer = bytes.as_ptr();
        let valid = std::str::from_utf8(&bytes).is_ok();
        let actual = decode_lossy_owned(bytes);
        assert_eq!(actual, expected);
        if valid {
            assert_eq!(actual.as_ptr(), pointer);
        }
    }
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

/// Reject any missing required argument key with a fixed message.
fn reject_missing_required(
    args: &serde_json::Map<String, serde_json::Value>,
    required: &[&str],
    message: &'static str,
) -> Result<(), ErrorData> {
    if required.iter().any(|key| !args.contains_key(*key)) {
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

fn arg_string(
    args: &serde_json::Map<String, serde_json::Value>,
    key: &str,
) -> Result<String, ErrorData> {
    match args.get(key) {
        Some(serde_json::Value::String(value)) => Ok(value.clone()),
        None => Err(ErrorData::invalid_params(
            format!("{key}: Field required"),
            None,
        )),
        _ => Err(ErrorData::invalid_params(
            format!("{key}: Input should be a valid string"),
            None,
        )),
    }
}

fn arg_opt_string(
    args: &serde_json::Map<String, serde_json::Value>,
    key: &str,
) -> Result<Option<String>, ErrorData> {
    match args.get(key) {
        None | Some(serde_json::Value::Null) => Ok(None),
        Some(serde_json::Value::String(value)) => Ok(Some(value.clone())),
        _ => Err(ErrorData::invalid_params(
            format!("{key}: Input should be a valid string"),
            None,
        )),
    }
}

fn arg_bool(
    args: &serde_json::Map<String, serde_json::Value>,
    key: &str,
    default: bool,
) -> Result<bool, ErrorData> {
    match args.get(key) {
        None | Some(serde_json::Value::Null) => Ok(default),
        Some(serde_json::Value::Bool(value)) => Ok(*value),
        _ => Err(ErrorData::invalid_params(
            format!("{key}: Input should be a valid boolean"),
            None,
        )),
    }
}

fn arg_i64(
    args: &serde_json::Map<String, serde_json::Value>,
    key: &str,
    default: i64,
) -> Result<i64, ErrorData> {
    match args.get(key) {
        None | Some(serde_json::Value::Null) => Ok(default),
        Some(serde_json::Value::Number(value)) => value
            .as_i64()
            .ok_or_else(|| ErrorData::invalid_params(format!("{key}: not an integer"), None)),
        _ => Err(ErrorData::invalid_params(
            format!("{key}: Input should be a valid integer"),
            None,
        )),
    }
}

fn arg_string_list(
    args: &serde_json::Map<String, serde_json::Value>,
    key: &str,
) -> Result<Vec<String>, ErrorData> {
    match args.get(key) {
        None | Some(serde_json::Value::Null) => Ok(Vec::new()),
        Some(serde_json::Value::Array(items)) => items
            .iter()
            .map(|item| {
                item.as_str().map(str::to_owned).ok_or_else(|| {
                    ErrorData::invalid_params(format!("{key}: items must be strings"), None)
                })
            })
            .collect(),
        _ => Err(ErrorData::invalid_params(
            format!("{key}: Input should be a valid array"),
            None,
        )),
    }
}

fn arg_opt_string_list(
    args: &serde_json::Map<String, serde_json::Value>,
    key: &str,
) -> Result<Option<Vec<String>>, ErrorData> {
    match args.get(key) {
        None | Some(serde_json::Value::Null) => Ok(None),
        Some(serde_json::Value::Array(items)) => items
            .iter()
            .map(|item| {
                item.as_str().map(str::to_owned).ok_or_else(|| {
                    ErrorData::invalid_params(format!("{key}: items must be strings"), None)
                })
            })
            .collect::<Result<Vec<_>, _>>()
            .map(Some),
        _ => Err(ErrorData::invalid_params(
            format!("{key}: Input should be a valid array"),
            None,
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
    DevClaim,
    DevComplete,
    DevContext,
    DevGitStatus,
    DevHandoff,
    DevHeartbeat,
    DevPublishExport,
    DevPublishLocal,
    DevPublishPreview,
    DevRebase,
    DevRecordPublication,
    DevResume,
    DevReview,
    DevSubmitPatch,
    DevWorkspaceContext,
    DevTasks,
    DevTaskSearch,
    DevTaskCreate,
    DevTaskUpdate,
    DevTaskComplete,
    DevTaskDependency,
    DocumentsCollections,
    DocumentsList,
    DocumentsRead,
    CodebaseStatus,
    CodebaseIndex,
    CodebaseSearch,
    CodebaseTrace,
    HostTargets,
    HostAdd,
    HostRemove,
    HostTerminal,
    HostSudo,
    HostDiagnostics,
    DockerInventory,
    InfrastructureTargets,
    InfrastructurePolicy,
    InfrastructurePlan,
    InfrastructureConfirm,
    InfrastructureRecovery,
    InfrastructureExecute,
    InfrastructureReconcile,
    LabStatus,
    LabBackup,
    LabUpdateStatus,
    LabUpdatePreview,
    LabUpdateApply,
    LabUpdateRollback,
    LabUpdateHistory,
    OpenspecArchive,
    OpenspecCreateChange,
    OpenspecInstructions,
    OpenspecWriteArtifact,
    ProjectGitInspect,
    ProjectGitCompare,
    ProjectGitMergePreview,
    ProjectGitMergeApply,
    ProjectImport,
    ProjectMove,
    WorkspaceRepairPreview,
    WorkspaceRepair,
    WorkspaceStoreMigrate,
    WorkspaceMigrationRollback,
    WorkspaceUnregister,
}

fn restricted_denial_message(name: &str, unavailable: &str) -> String {
    // Match the canonical Python MCP error envelope. Only handlers with
    // structured domain errors expose the static permission reason.
    if matches!(
        name,
        "lab_backup"
            | "workspace_repair_preview"
            | "workspace_repair"
            | "workspace_store_migration_preview"
            | "workspace_store_migrate"
            | "workspace_migration_rollback"
            | "project_git_merge_preview"
            | "dev_read_file"
            | "dev_publish_preview"
            | "dev_publish_export"
            | "dev_publish_local"
            | "dev_task_create"
            | "dev_task_update"
            | "dev_task_complete"
            | "dev_task_dependency"
            | "dev_session_open"
            | "dev_claim"
            | "dev_handoff"
            | "dev_submit_patch"
            | "dev_rebase"
            | "dev_review"
            | "dev_record_publication"
            | "dev_heartbeat"
            | "dev_resume"
            | "dev_complete"
    ) {
        format!("{unavailable}: this connection does not authorize the requested operation")
    } else {
        unavailable.into()
    }
}

// The stage-2 fixture lifecycle lacks owner authorization, durable worker
// receipts and real publication. Preserve catalog discovery, but never let
// an experimental state transition impersonate completed verification.
fn unqualified_fixture_workflow(tool: FixtureTool) -> bool {
    matches!(
        tool,
        FixtureTool::DevClaim
            | FixtureTool::DevComplete
            | FixtureTool::DevContext
            | FixtureTool::DevHandoff
            | FixtureTool::DevHeartbeat
            | FixtureTool::DevPublishExport
            | FixtureTool::DevPublishLocal
            | FixtureTool::DevPublishPreview
            | FixtureTool::DevRebase
            | FixtureTool::DevRecordPublication
            | FixtureTool::DevResume
            | FixtureTool::DevReview
            | FixtureTool::DevSubmitPatch
            | FixtureTool::DevWorkspaceContext
    )
}

const INVENTORY_ERROR: &str = "Invalid or unavailable registry snapshot";
#[derive(Clone, Copy)]
struct Descriptor {
    name: &'static str,
    json: &'static str,
    read: FixtureTool,
    unavailable: &'static str,
}

macro_rules! descriptor {
    ($name:literal, $route:expr) => {
        descriptor!($name, $route, concat!("Error executing tool ", $name))
    };
    ($name:literal, $route:expr, $unavailable:expr) => {
        Descriptor {
            name: $name,
            json: include_str!(concat!("../", $name, ".json")),
            read: $route,
            unavailable: $unavailable,
        }
    };
}

const DESCRIPTORS: [Descriptor; 89] = [
    descriptor!("lab_status", FixtureTool::LabStatus),
    descriptor!(
        "developer_components",
        FixtureTool::NoArgs(developer_components::developer_components)
    ),
    descriptor!("lab_backup", FixtureTool::LabBackup),
    descriptor!("lab_update_status", FixtureTool::LabUpdateStatus),
    descriptor!("lab_update_preview", FixtureTool::LabUpdatePreview),
    descriptor!("lab_update_apply", FixtureTool::LabUpdateApply),
    descriptor!("lab_update_rollback", FixtureTool::LabUpdateRollback),
    descriptor!("lab_update_history", FixtureTool::LabUpdateHistory),
    descriptor!("host_targets", FixtureTool::HostTargets),
    descriptor!("host_add", FixtureTool::HostAdd),
    descriptor!("host_remove", FixtureTool::HostRemove),
    descriptor!("host_terminal", FixtureTool::HostTerminal),
    descriptor!("host_sudo", FixtureTool::HostSudo),
    descriptor!("host_diagnostics", FixtureTool::HostDiagnostics),
    descriptor!("docker_inventory", FixtureTool::DockerInventory),
    descriptor!("infrastructure_targets", FixtureTool::InfrastructureTargets),
    descriptor!("infrastructure_policy", FixtureTool::InfrastructurePolicy),
    descriptor!("infrastructure_plan", FixtureTool::InfrastructurePlan),
    descriptor!("infrastructure_confirm", FixtureTool::InfrastructureConfirm),
    descriptor!(
        "infrastructure_recovery",
        FixtureTool::InfrastructureRecovery
    ),
    descriptor!("infrastructure_execute", FixtureTool::InfrastructureExecute),
    descriptor!(
        "infrastructure_reconcile",
        FixtureTool::InfrastructureReconcile
    ),
    descriptor!("documents_collections", FixtureTool::DocumentsCollections),
    descriptor!("documents_list", FixtureTool::DocumentsList),
    descriptor!("documents_read", FixtureTool::DocumentsRead),
    descriptor!(
        "workspace_list",
        FixtureTool::NoArgs(inventory::workspace_list),
        INVENTORY_ERROR
    ),
    descriptor!(
        "workspace_unregister_preview",
        FixtureTool::OneString {
            argument: "workspace_id",
            read: inventory::workspace_unregister_preview,
        }
    ),
    descriptor!(
        "workspace_repair_preview",
        FixtureTool::WorkspaceRepairPreview
    ),
    descriptor!("workspace_repair", FixtureTool::WorkspaceRepair),
    descriptor!(
        "workspace_store_migration_preview",
        FixtureTool::StoreMigrationPreview
    ),
    descriptor!(
        "workspace_store_migrate",
        FixtureTool::WorkspaceStoreMigrate
    ),
    descriptor!(
        "workspace_migration_rollback",
        FixtureTool::WorkspaceMigrationRollback
    ),
    descriptor!(
        "workspace_migration_status",
        FixtureTool::OneString {
            argument: "workspace_id",
            read: migration_receipt::status,
        }
    ),
    descriptor!("workspace_rename", FixtureTool::WorkspaceRename),
    descriptor!("workspace_unregister", FixtureTool::WorkspaceUnregister),
    descriptor!(
        "project_list",
        FixtureTool::NoArgs(inventory::project_list),
        INVENTORY_ERROR
    ),
    descriptor!("project_discover", FixtureTool::ProjectDiscover),
    descriptor!("project_attach", FixtureTool::ProjectAttach),
    descriptor!("project_git_inspect", FixtureTool::ProjectGitInspect),
    descriptor!("project_git_branches", FixtureTool::ProjectGitBranches),
    descriptor!("project_git_history", FixtureTool::ProjectGitHistory),
    descriptor!("project_git_remotes", FixtureTool::ProjectGitRemotes),
    descriptor!("project_git_validate", FixtureTool::ProjectGitValidate),
    descriptor!("project_git_compare", FixtureTool::ProjectGitCompare),
    descriptor!("project_import", FixtureTool::ProjectImport),
    descriptor!("project_move", FixtureTool::ProjectMove),
    descriptor!(
        "project_git_merge_preview",
        FixtureTool::ProjectGitMergePreview
    ),
    descriptor!("project_git_merge_apply", FixtureTool::ProjectGitMergeApply),
    descriptor!("dev_test_profiles", FixtureTool::DevTestProfiles),
    descriptor!("dev_workspace_context", FixtureTool::DevWorkspaceContext),
    descriptor!("dev_tasks", FixtureTool::DevTasks),
    descriptor!("workspace_metadata_status", FixtureTool::WorkspaceMetadata),
    descriptor!("dev_git_status", FixtureTool::DevGitStatus),
    descriptor!("dev_read_file", FixtureTool::DevReadFile),
    descriptor!("dev_publish_preview", FixtureTool::DevPublishPreview),
    descriptor!("dev_publish_export", FixtureTool::DevPublishExport),
    descriptor!("dev_publish_local", FixtureTool::DevPublishLocal),
    descriptor!("dev_task_search", FixtureTool::DevTaskSearch),
    descriptor!(
        "openspec_list",
        FixtureTool::OpenSpecNative(openspec_native::Tool::List)
    ),
    descriptor!(
        "openspec_show",
        FixtureTool::OpenSpecNative(openspec_native::Tool::Show)
    ),
    descriptor!("openspec_instructions", FixtureTool::OpenspecInstructions),
    descriptor!("openspec_read_artifact", FixtureTool::OpenSpecArtifact),
    descriptor!(
        "openspec_validate",
        FixtureTool::OpenSpecNative(openspec_native::Tool::Validate)
    ),
    descriptor!(
        "developer_skills_list",
        FixtureTool::NoArgs(skills::developer_skills_list)
    ),
    descriptor!(
        "developer_skill_read",
        FixtureTool::OneString {
            argument: "skill_id",
            read: skills::developer_skill_read,
        }
    ),
    descriptor!("codebase_status", FixtureTool::CodebaseStatus),
    descriptor!("dev_task_create", FixtureTool::DevTaskCreate),
    descriptor!("dev_task_update", FixtureTool::DevTaskUpdate),
    descriptor!("dev_task_complete", FixtureTool::DevTaskComplete),
    descriptor!("dev_task_dependency", FixtureTool::DevTaskDependency),
    descriptor!("openspec_create_change", FixtureTool::OpenspecCreateChange),
    descriptor!(
        "openspec_write_artifact",
        FixtureTool::OpenspecWriteArtifact
    ),
    descriptor!("openspec_archive", FixtureTool::OpenspecArchive),
    descriptor!("codebase_index", FixtureTool::CodebaseIndex),
    descriptor!("dev_session_open", FixtureTool::DevSessionOpen),
    descriptor!("dev_claim", FixtureTool::DevClaim),
    descriptor!("dev_handoff", FixtureTool::DevHandoff),
    descriptor!("dev_submit_patch", FixtureTool::DevSubmitPatch),
    descriptor!("dev_rebase", FixtureTool::DevRebase),
    descriptor!("dev_review", FixtureTool::DevReview),
    descriptor!("dev_record_publication", FixtureTool::DevRecordPublication),
    descriptor!("dev_heartbeat", FixtureTool::DevHeartbeat),
    descriptor!("dev_resume", FixtureTool::DevResume),
    descriptor!("dev_complete", FixtureTool::DevComplete),
    descriptor!("dev_context", FixtureTool::DevContext),
    descriptor!("dev_results", FixtureTool::DevResults),
    descriptor!("dev_queue", FixtureTool::DevQueue),
    descriptor!("codebase_search", FixtureTool::CodebaseSearch),
    descriptor!("codebase_trace", FixtureTool::CodebaseTrace),
];

// Keep old clients' text and structured representations without leaking MCP
// types into the workspace, project, or skill projections.
struct Payload {
    text: Vec<String>,
    structured: serde_json::Value,
}

impl Payload {
    pub fn to_json(&self) -> Result<String, Failure> {
        serde_json::to_string(&self.structured).map_err(Into::into)
    }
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
        Self::json_rows(rows)
    }

    // Already projected JSON can move straight into structuredContent. Running
    // it through to_value again would rebuild every nested map and string.
    fn json_rows(rows: Vec<serde_json::Value>) -> Result<Self, Failure> {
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

    #[test]
    fn json_rows_reuse_storage_and_preserve_wire_bytes() {
        let rows = vec![
            serde_json::json!({"z": ["Пример\n\"🧪", null, -0.0], "a": {"b": false}}),
            serde_json::json!({}),
        ];
        let expected = Payload::rows(rows.clone()).unwrap().into_result();
        let storage = rows[0]["z"][0].as_str().unwrap().as_ptr();
        let payload = Payload::json_rows(rows).unwrap();
        let text = payload.structured["result"][0]["z"][0].as_str().unwrap();
        assert_eq!(text.as_ptr(), storage);
        assert_eq!(
            serde_json::to_vec(&payload.into_result()).unwrap(),
            serde_json::to_vec(&expected).unwrap()
        );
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

#[derive(Clone)]
struct Entry {
    index: usize,
    access: AccessClass,
    read: FixtureTool,
    unavailable: &'static str,
    required: Vec<String>,
}

/// The ordered descriptors drive tools/list; the index is only for lookup.
struct Catalog {
    tools: Vec<Tool>,
    entries: HashMap<&'static str, Entry>,
}

impl Catalog {
    fn new(descriptors: &[Descriptor], include: impl Fn(&str) -> bool) -> Result<Self, Failure> {
        let mut tools = Vec::with_capacity(descriptors.len());
        let mut entries = HashMap::with_capacity(descriptors.len());
        for &Descriptor {
            name,
            json,
            read,
            unavailable,
        } in descriptors
        {
            // The packaged descriptor filename supplies its declared name.
            // Filter before decoding a schema the profile cannot advertise.
            if !include(name) {
                continue;
            }
            let tool: Tool = serde_json::from_str(json)?;
            if tool.name != name {
                return Err("embedded tool name does not match descriptor".into());
            }
            let required = tool
                .input_schema
                .get("required")
                .and_then(serde_json::Value::as_array)
                .map(|a| {
                    a.iter()
                        .filter_map(|v| v.as_str().map(String::from))
                        .collect()
                })
                .unwrap_or_default();
            let entry = Entry {
                index: tools.len(),
                access: access_class(name).ok_or("missing tool permission policy")?,
                read,
                unavailable,
                required,
            };
            if entries.insert(name, entry).is_some() {
                return Err("duplicate tool descriptor".into());
            }
            tools.push(tool);
        }
        Ok(Self { tools, entries })
    }

    fn entry(&self, name: &str) -> Option<Entry> {
        self.entries.get(name).cloned()
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Profile {
    Full,
    ReadOnly,
    ProjectManagement,
}

// FixtureWrite is separate from Full: local fixture mutations require the
// explicit writable opt-in; Full alone only grants the role ceiling.
#[derive(Clone, Copy, PartialEq, Eq)]
enum AccessClass {
    ReadOnly,
    ProjectAttach,
    FixtureWrite,
    Full,
    Backup,
}

// Every advertised tool needs an explicit policy. Requests for unknown tools
// are rejected before reaching the permission checks.
fn access_class(name: &str) -> Option<AccessClass> {
    use AccessClass::*;
    Some(match name {
        "project_attach" => ProjectAttach,
        "lab_backup" => Backup,
        "workspace_rename"
        | "workspace_store_migration_preview"
        | "workspace_store_migrate"
        | "workspace_migration_rollback"
        | "openspec_archive"
        | "openspec_create_change"
        | "openspec_write_artifact"
        | "codebase_index"
        | "workspace_repair"
        | "workspace_unregister"
        | "project_import"
        | "project_move"
        | "project_git_merge_preview"
        | "project_git_merge_apply"
        | "dev_task_create"
        | "dev_task_update"
        | "dev_task_complete"
        | "dev_task_dependency" => FixtureWrite,
        "lab_update_status"
        | "lab_update_preview"
        | "lab_update_apply"
        | "lab_update_rollback"
        | "lab_update_history"
        | "host_targets"
        | "host_add"
        | "host_remove"
        | "host_terminal"
        | "host_sudo"
        | "documents_collections"
        | "documents_list"
        | "documents_read"
        | "infrastructure_plan"
        | "infrastructure_confirm"
        | "infrastructure_recovery"
        | "infrastructure_execute"
        | "infrastructure_reconcile"
        | "workspace_repair_preview"
        | "dev_read_file"
        | "dev_publish_preview"
        | "dev_publish_export"
        | "dev_publish_local"
        | "dev_session_open"
        | "dev_claim"
        | "dev_handoff"
        | "dev_submit_patch"
        | "dev_rebase"
        | "dev_review"
        | "dev_record_publication"
        | "dev_heartbeat"
        | "dev_resume"
        | "dev_complete" => Full,
        "lab_status"
        | "developer_components"
        | "docker_inventory"
        | "workspace_list"
        | "workspace_unregister_preview"
        | "workspace_migration_status"
        | "project_list"
        | "project_discover"
        | "project_git_inspect"
        | "project_git_branches"
        | "project_git_history"
        | "project_git_remotes"
        | "project_git_validate"
        | "project_git_compare"
        | "dev_test_profiles"
        | "dev_workspace_context"
        | "dev_tasks"
        | "workspace_metadata_status"
        | "dev_git_status"
        | "dev_task_search"
        | "openspec_list"
        | "openspec_show"
        | "openspec_instructions"
        | "openspec_read_artifact"
        | "openspec_validate"
        | "developer_skills_list"
        | "developer_skill_read"
        | "codebase_status"
        | "dev_context"
        | "dev_results"
        | "dev_queue"
        | "codebase_search"
        | "codebase_trace" => ReadOnly,
        "infrastructure_targets" | "infrastructure_policy" | "host_diagnostics" => ReadOnly,
        _ => return None,
    })
}

#[cfg(test)]
fn permission_allowed(
    name: &str,
    profile: Profile,
    writable: bool,
    arguments: Option<&serde_json::Map<String, serde_json::Value>>,
) -> bool {
    permission_allowed_for_class(
        access_class(name).unwrap_or(AccessClass::Full),
        profile,
        writable,
        arguments,
    )
}

fn permission_allowed_for_class(
    access: AccessClass,
    profile: Profile,
    writable: bool,
    arguments: Option<&serde_json::Map<String, serde_json::Value>>,
) -> bool {
    match access {
        AccessClass::ReadOnly => true,
        AccessClass::ProjectAttach => writable && profile != Profile::ReadOnly,
        AccessClass::FixtureWrite => writable && profile == Profile::Full,
        AccessClass::Full => profile == Profile::Full,
        AccessClass::Backup => {
            let action = arguments
                .and_then(|args| args.get("action"))
                .and_then(serde_json::Value::as_str);
            match action {
                Some("list") | Some("verify") => true,
                Some("create") | Some("restore") => writable && profile == Profile::Full,
                _ => false,
            }
        }
    }
}

// Bound the number of RPCs waiting for admission, not only those running. A
// pending permit is acquired before the slots semaphore and released as soon as
// the blocking job starts, so a flood cannot grow the waiting queue without
// bound. Overload is an explicit, fixed rejection.
const MAX_PENDING_ADMISSION: usize = 256;

#[derive(Debug)]
struct Overload;

// Keep admission with the actual blocking work, even if its MCP request is cancelled.
async fn run_blocking<T: Send + 'static>(
    slots: &Arc<Semaphore>,
    pending: &Arc<Semaphore>,
    cancelled: impl std::future::Future<Output = ()>,
    work: impl FnOnce() -> T + Send + 'static,
) -> Result<Option<T>, Overload> {
    let pending_permit = Arc::clone(pending)
        .try_acquire_owned()
        .map_err(|_| Overload)?;
    tokio::select! {
        biased;
        _ = cancelled => Ok(None),
        result = async {
            let permit = Arc::clone(slots).acquire_owned().await.ok()?;
            drop(pending_permit);
            tokio::task::spawn_blocking(move || {
                let _permit = permit;
                work()
            })
            .await
            .ok()
        } => Ok(result),
    }
}

async fn run_async<T: Send + 'static>(
    slots: &Arc<Semaphore>,
    pending: &Arc<Semaphore>,
    cancelled: impl std::future::Future<Output = ()>,
    work: impl std::future::Future<Output = T> + Send + 'static,
) -> Result<Option<T>, Overload> {
    let pending_permit = Arc::clone(pending)
        .try_acquire_owned()
        .map_err(|_| Overload)?;
    tokio::select! {
        biased;
        _ = cancelled => Ok(None),
        result = async {
            let permit = Arc::clone(slots).acquire_owned().await.ok()?;
            drop(pending_permit);
            tokio::spawn(async move {
                let _permit = permit;
                work.await
            }).await.ok()
        } => Ok(result),
    }
}

struct Spike {
    native_owner: bool,
    observer: Option<Arc<observer::Observer>>,
    dir: PathBuf,
    writable: bool,
    queue_fixture: bool,
    profile: Profile,
    sessions: sessions::Sessions,
    blocking: Arc<Semaphore>,
    pending: Arc<Semaphore>,
    catalog: Catalog,
    scope: Option<local_transport::Scope>,
}

impl ServerHandler for Spike {
    fn get_info(&self) -> ServerConfig {
        let mut capabilities = ServerCapabilities::builder()
            .enable_prompts()
            .enable_resources()
            .enable_tools()
            .enable_tool_list_changed()
            .build();
        capabilities
            .prompts
            .as_mut()
            .expect("prompts capability was enabled")
            .list_changed = Some(false);
        let resources = capabilities
            .resources
            .as_mut()
            .expect("resources capability was enabled");
        resources.list_changed = Some(false);
        resources.subscribe = Some(false);
        ServerConfig::new(capabilities)
        .with_server_info(Implementation::new(
            env!("CARGO_PKG_NAME"),
            env!("CARGO_PKG_VERSION"),
        ))
        .with_instructions(if self.scope.is_some() {
            "Single-workspace read-only fixture: workspace_list, workspace_metadata_status, dev_tasks and dev_task_search only."
        } else {
            "Experimental MCP on private fixtures only; writes require explicit fixture write access."
        })
    }

    async fn on_initialized(&self, context: NotificationContext<RoleServer>) {
        let _ = context.peer.notify_tool_list_changed().await;
    }

    async fn get_prompt(
        &self,
        request: GetPromptRequestParams,
        _: RequestContext<RoleServer>,
    ) -> Result<GetPromptResponse, ErrorData> {
        Err(ErrorData::new(
            ErrorCode(0),
            format!("Unknown prompt: {}", request.name),
            None,
        ))
    }

    async fn read_resource(
        &self,
        request: ReadResourceRequestParams,
        _: RequestContext<RoleServer>,
    ) -> Result<ReadResourceResponse, ErrorData> {
        let uri = request.uri;
        Err(ErrorData::invalid_params(
            format!("Unknown resource: {uri}"),
            Some(serde_json::json!({"uri": uri})),
        ))
    }

    async fn list_tools(
        &self,
        _: Option<PaginatedRequestParams>,
        _: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, ErrorData> {
        Ok(ListToolsResult::with_all_items(self.catalog.tools.clone()))
    }

    fn get_tool(&self, name: &str) -> Option<Tool> {
        self.catalog
            .entry(name)
            .map(|entry| self.catalog.tools[entry.index].clone())
    }

    async fn call_tool(
        &self,
        params: CallToolRequestParams,
        context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let Entry {
            read,
            unavailable,
            access,
            required,
            ..
        } = self
            .catalog
            .entry(&params.name)
            .ok_or_else(|| ErrorData::invalid_params("Unknown tool", None))?;
        let writable = self.writable;
        let write_tools = matches!(
            read,
            FixtureTool::WorkspaceStoreMigrate
                | FixtureTool::WorkspaceMigrationRollback
                | FixtureTool::OpenspecArchive
                | FixtureTool::OpenspecCreateChange
                | FixtureTool::OpenspecWriteArtifact
        );
        if matches!(
            read,
            FixtureTool::DevTaskCreate
                | FixtureTool::DevTaskUpdate
                | FixtureTool::DevTaskComplete
                | FixtureTool::DevTaskDependency
        ) && !writable
            && self.profile == Profile::Full
        {
            return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
        }
        let permitted =
            permission_allowed_for_class(access, self.profile, writable, params.arguments.as_ref());
        // Permission must be checked before processing arguments or touching the fixture.
        if !permitted {
            // Role denial takes precedence over the independent fixture gate.
            // Match Python before decoding arguments or accessing any state.
            if self.profile != Profile::Full
                && !permission_allowed_for_class(
                    access,
                    self.profile,
                    true,
                    params.arguments.as_ref(),
                )
            {
                return Ok(CallToolResult::error(vec![ContentBlock::text(
                    restricted_denial_message(&params.name, unavailable),
                )])
                .into());
            }
            // A full-profile request for these filesystem operations can
            // fail the fixture opt-in independently of the connection role.
            // Report the static reason without opening the fixture or
            // processing arguments. Keep legacy role denials separate.
            if self.profile == Profile::Full
                && !writable
                && matches!(
                    read,
                    FixtureTool::ProjectImport
                        | FixtureTool::ProjectMove
                        | FixtureTool::ProjectGitMergePreview
                        | FixtureTool::ProjectGitMergeApply
                        | FixtureTool::WorkspaceStoreMigrate
                        | FixtureTool::WorkspaceMigrationRollback
                )
            {
                return Ok(CallToolResult::error(vec![ContentBlock::text(format!(
                    "{unavailable}: writable fixture was not explicitly selected"
                ))])
                .into());
            }
            if write_tools {
                return Err(ErrorData::invalid_params(
                    "this connection does not authorize the requested write operation",
                    None,
                ));
            }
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
        // Uniform schema-parity gate: after the role check, reject any missing
        // required argument with the MCP SDK's -32602 for every tool.
        if let Some(args) = params.arguments.as_ref() {
            for key in &required {
                if !args.contains_key(key.as_str()) {
                    return Err(ErrorData::invalid_params(
                        format!("{key}: Field required"),
                        None,
                    ));
                }
            }
        }
        // A live full-read-only connection must reject writes before opening any state.
        if self.observer.is_some()
            && !writable
            && (matches!(
                params.name.as_ref(),
                "dev_claim"
                    | "dev_complete"
                    | "dev_heartbeat"
                    | "dev_publish_local"
                    | "dev_publish_export"
                    | "dev_rebase"
                    | "dev_record_publication"
                    | "dev_resume"
                    | "dev_review"
                    | "dev_submit_patch"
                    | "infrastructure_plan"
                    | "infrastructure_confirm"
                    | "infrastructure_execute"
                    | "infrastructure_recovery"
                    | "infrastructure_reconcile"
                    | "host_add"
                    | "host_remove"
                    | "host_sudo"
                    | "lab_update_apply"
                    | "lab_update_rollback"
            ) || (params.name == "dev_handoff"
                && params
                    .arguments
                    .as_ref()
                    .and_then(|a| a.get("action"))
                    .and_then(|v| v.as_str())
                    != Some("read")))
        {
            return Ok(CallToolResult::error(vec![ContentBlock::text(format!(
                "{unavailable}: this connection does not authorize the requested operation"
            ))])
            .into());
        }
        if self
            .scope
            .as_ref()
            .is_some_and(|scope| !scope.permits(&params))
        {
            return Ok(CallToolResult::error(vec![ContentBlock::text(
                "operation outside the read-only workspace scope",
            )])
            .into());
        }
        let dir = self.dir.clone();
        macro_rules! blocking {
            ($work:expr) => {
                run_blocking(&self.blocking, &self.pending, context.ct.cancelled(), $work)
                    .await
                    .unwrap_or(None)
            };
        }
        macro_rules! async_work {
            ($work:expr $(,)?) => {
                run_async(&self.blocking, &self.pending, context.ct.cancelled(), $work)
                    .await
                    .unwrap_or(None)
            };
        }
        if self.native_owner && !matches!(read, FixtureTool::DevSessionOpen) {
            // Role checks above also apply to this restricted catalog. No
            // request can switch the backend, supply an actor or a state path.
            let args = params.arguments.unwrap_or_default();
            let token = arg_opt_string(&args, "session_token")?;
            let Ok(actor) = self.sessions.principal(token.as_deref()) else {
                return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
            };
            let name = params.name;
            let response = blocking!(move || dev_tasks::owner::call(&dir, &name, args, &actor));
            let result = match response {
                Some(Ok(payload)) => payload.into_result(),
                Some(Err(error)) if error.is::<dev_tasks::TaskError>() => CallToolResult::error(
                    vec![ContentBlock::text(format!("{unavailable}: {error}"))],
                ),
                _ => CallToolResult::error(vec![ContentBlock::text(unavailable)]),
            };
            return Ok(result.into());
        }
        // Live dispatch is closed: it must never fall through to Fixture.
        if let Some(obs) = self.observer.clone()
            && observer::Observer::live_dev_tool(&params.name)
        {
            let name = params.name;
            let args = params.arguments.unwrap_or_default();
            let full = self.profile == Profile::Full;
            let result = match blocking!(move || live_dev::call(&obs, &name, &args, full)) {
                Some(Ok(payload)) => payload.into_result(),
                _ => CallToolResult::error(vec![ContentBlock::text(unavailable)]),
            };
            return Ok(result.into());
        }
        // Live dispatch for the tools the observer does not special-case. Reach
        // the same handlers as the fixture path, backed by the live registry and
        // source scope instead of a disposable fixture.
        if let Some(obs) = self.observer.clone() {
            let writable = self.writable;
            let fixture = match obs.live_fixture(writable) {
                Ok(fixture) => fixture,
                Err(_) => {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                }
            };
            let args = params.arguments.clone().unwrap_or_default();
            // The live fixture path serves the dev-workflow mutations too:
            // they dispatch to the shared dev_workflow handlers against the
            // operator's live registry and source scope.
            let task: Option<Result<Payload, Failure>> = match read {
                FixtureTool::DevSessionOpen => {
                    if params
                        .arguments
                        .as_ref()
                        .is_some_and(|args| !args.is_empty())
                    {
                        return Err(ErrorData::invalid_params(
                            "dev_session_open takes no arguments",
                            None,
                        ));
                    }
                    None
                }
                FixtureTool::DevReadFile => blocking!(move || {
                    let workspace_id = workspace_argument(&args)?;
                    let query = workspace_files::Query::parse(&args)?;
                    workspace_files::read(&fixture, workspace_id, query)
                }),
                FixtureTool::DevClaim => {
                    blocking!(move || dev_workflow::dev_claim(&fixture, &args))
                }
                FixtureTool::DevComplete => {
                    blocking!(move || dev_workflow::dev_complete(&fixture, &args))
                }
                FixtureTool::DevHandoff => {
                    blocking!(move || dev_workflow::dev_handoff(&fixture, &args))
                }
                FixtureTool::DevHeartbeat => {
                    blocking!(move || dev_workflow::dev_heartbeat(&fixture, &args))
                }
                FixtureTool::DevPublishExport => {
                    blocking!(move || dev_workflow::dev_publish_export(&fixture, &args))
                }
                FixtureTool::DevPublishLocal => {
                    blocking!(move || dev_workflow::dev_publish_local(&fixture, &args))
                }
                FixtureTool::DevRebase => {
                    blocking!(move || dev_workflow::dev_rebase(&fixture, &args))
                }
                FixtureTool::DevRecordPublication => {
                    blocking!(move || { dev_workflow::dev_record_publication(&fixture, &args) })
                }
                FixtureTool::DevResume => {
                    blocking!(move || dev_workflow::dev_resume(&fixture, &args))
                }
                FixtureTool::DevReview => {
                    blocking!(move || dev_workflow::dev_review(&fixture, &args))
                }
                FixtureTool::DevSubmitPatch => {
                    blocking!(move || dev_workflow::dev_submit_patch(&fixture, &args))
                }
                FixtureTool::DevTasks => blocking!(move || dev_tasks::dev_tasks(&fixture, args)),
                FixtureTool::DevTaskSearch => {
                    blocking!(move || dev_tasks::dev_task_search(&fixture, args))
                }
                FixtureTool::DevTaskCreate => {
                    blocking!(move || dev_tasks::dev_task_create(&fixture, args))
                }
                FixtureTool::DevTaskUpdate => {
                    blocking!(move || dev_tasks::dev_task_update(&fixture, args))
                }
                FixtureTool::DevTaskComplete => {
                    blocking!(move || dev_tasks::dev_task_complete(&fixture, args))
                }
                FixtureTool::DevTaskDependency => {
                    blocking!(move || dev_tasks::dev_task_dependency(&fixture, args))
                }
                FixtureTool::HostAdd => {
                    let Ok(target) = arg_string(&args, "target") else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    let Ok(ssh) = arg_string(&args, "ssh") else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || infrastructure::host_add(&target, &ssh))
                }
                FixtureTool::HostRemove => {
                    let Ok(target) = arg_string(&args, "target") else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    let Ok(confirmed) = arg_bool(&args, "confirmed", false) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || infrastructure::host_remove(&target, confirmed))
                }
                FixtureTool::HostTerminal => {
                    let Ok(request) = serde_json::from_value::<infrastructure::TerminalRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || infrastructure::host_terminal(&request))
                }
                FixtureTool::HostSudo => {
                    let Ok(request) = serde_json::from_value::<infrastructure::SudoRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || infrastructure::host_sudo(&request))
                }
                FixtureTool::InfrastructurePlan => {
                    let Ok(request) = serde_json::from_value::<infrastructure::PlanRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || infrastructure::infrastructure_plan_in(
                        fixture.infrastructure_database()?,
                        &request
                    ))
                }
                FixtureTool::InfrastructureConfirm => {
                    let Ok(request) = serde_json::from_value::<infrastructure::ConfirmRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || infrastructure::infrastructure_confirm_in(
                        fixture.infrastructure_database()?,
                        &request
                    ))
                }
                FixtureTool::InfrastructureRecovery => {
                    let Ok(request) = serde_json::from_value::<infrastructure::RecoveryRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || infrastructure::infrastructure_recovery_in(
                        fixture.infrastructure_database()?,
                        &request
                    ))
                }
                FixtureTool::InfrastructureExecute => {
                    let plan_id = arg_string(&args, "plan_id")?;
                    blocking!(move || infrastructure::infrastructure_execute_in(
                        fixture.infrastructure_database()?,
                        &plan_id
                    ))
                }
                FixtureTool::InfrastructureReconcile => {
                    blocking!(move || infrastructure::infrastructure_reconcile_in(
                        fixture.infrastructure_database()?
                    ))
                }
                FixtureTool::OpenspecArchive => {
                    let Ok(request) = serde_json::from_value::<extras::ArchiveRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || extras::openspec_archive(&fixture, &request))
                }
                FixtureTool::OpenspecCreateChange => {
                    let Ok(request) = serde_json::from_value::<extras::CreateChangeRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || extras::openspec_create_change(&fixture, &request))
                }
                FixtureTool::OpenspecWriteArtifact => {
                    let Ok(request) = serde_json::from_value::<extras::WriteArtifactRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || extras::openspec_write_artifact(&fixture, &request))
                }
                FixtureTool::ProjectAttach => {
                    reject_undeclared(
                        &args,
                        &["name", "path"],
                        "project tool accepts only declared arguments",
                    )?;
                    let Ok(request) = serde_json::from_value::<project_catalog::Attach>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || project_catalog::attach(&fixture, &request))
                }
                FixtureTool::ProjectGitMergePreview => {
                    let Ok(request) = serde_json::from_value::<extras::MergePreviewRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || { extras::project_git_merge_preview(&fixture, &request) })
                }
                FixtureTool::ProjectGitMergeApply => {
                    let plan_id = arg_string(&args, "plan_id")?;
                    let confirmed = arg_bool(&args, "confirmed", false)?;
                    blocking!(move || {
                        extras::project_git_merge_apply(&fixture, &plan_id, confirmed)
                    })
                }
                FixtureTool::ProjectImport => {
                    let Ok(request) = serde_json::from_value::<extras::ImportRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || extras::project_import(&fixture, &request))
                }
                FixtureTool::ProjectMove => {
                    let Ok(request) = serde_json::from_value::<extras::MoveRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || extras::project_move(&fixture, &request))
                }
                FixtureTool::WorkspaceRepairPreview => {
                    let Ok(request) = serde_json::from_value::<extras::RepairPreviewRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || { extras::workspace_repair_preview(&fixture, &request) })
                }
                FixtureTool::WorkspaceRepair => {
                    let Ok(request) = serde_json::from_value::<extras::RepairRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || extras::workspace_repair(&fixture, &request))
                }
                FixtureTool::WorkspaceStoreMigrate => {
                    reject_undeclared(
                        &args,
                        &["workspace_id", "preview_sha256", "confirmed"],
                        "workspace_store_migrate accepts only declared arguments",
                    )?;
                    reject_missing_required(
                        &args,
                        &["workspace_id", "preview_sha256"],
                        "workspace_store_migrate requires workspace_id and preview_sha256",
                    )?;
                    let Ok(request) = serde_json::from_value::<extras::StoreMigrateRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || extras::workspace_store_migrate(&fixture, &request))
                }
                FixtureTool::StoreMigrationPreview => {
                    let workspace_id = arg_string(&args, "workspace_id")?;
                    blocking!(move || crate::store_migration::preview(&fixture, &workspace_id))
                }
                FixtureTool::WorkspaceMigrationRollback => {
                    reject_undeclared(
                        &args,
                        &["workspace_id", "confirmed"],
                        "workspace_migration_rollback accepts only declared arguments",
                    )?;
                    reject_missing_required(
                        &args,
                        &["workspace_id"],
                        "workspace_migration_rollback requires workspace_id",
                    )?;
                    let workspace_id = arg_string(&args, "workspace_id")?;
                    let confirmed = arg_bool(&args, "confirmed", false)?;
                    blocking!(move || {
                        extras::workspace_migration_rollback(&fixture, &workspace_id, confirmed)
                    })
                }
                FixtureTool::WorkspaceUnregister => {
                    let Ok(request) = serde_json::from_value::<extras::UnregisterRequest>(
                        serde_json::Value::Object(args),
                    ) else {
                        return Ok(
                            CallToolResult::error(vec![ContentBlock::text(unavailable)]).into()
                        );
                    };
                    blocking!(move || extras::workspace_unregister(&fixture, &request))
                }
                FixtureTool::CodebaseIndex => blocking!(move || {
                    let workspace_id = arg_string(&args, "workspace_id")?;
                    let expected_head_sha = arg_string(&args, "expected_head_sha")?;
                    let coverage_paths = arg_string_list(&args, "coverage_paths")?;
                    let mode = codebase_docs::defaulted(&args, codebase_docs::INDEX_MODE)?;
                    let reuse_fresh = arg_bool(&args, "reuse_fresh", false)?;
                    codebase_docs::codebase_index(
                        &fixture,
                        &workspace_id,
                        &expected_head_sha,
                        coverage_paths,
                        mode,
                        reuse_fresh,
                    )
                }),
                _ => None,
            };
            if let Some(task) = task {
                let result = match task {
                    Ok(payload) => payload.into_result(),
                    Err(error) => {
                        if error.downcast_ref::<extras::ReceiptAbsent>().is_some() {
                            return Err(ErrorData::invalid_params(
                                "workspace_migration_rollback requires a recorded migration",
                                None,
                            ));
                        }
                        if let Some(domain) = error.downcast_ref::<extras::OptInRequired>() {
                            CallToolResult::error(vec![ContentBlock::text(format!(
                                "{unavailable}: {domain}"
                            ))])
                        } else {
                            // Match the fixture path: handler failures surface the
                            // bare tool error, never the validator detail suffix.
                            CallToolResult::error(vec![ContentBlock::text(unavailable)])
                        }
                    }
                };
                return Ok(result.into());
            }
        }
        if let Some(obs) = self.observer.clone()
            && !matches!(read, FixtureTool::DevSessionOpen)
        {
            let name = params.name;
            let mut args = params.arguments.unwrap_or_default();
            if name == "workspace_rename" && self.profile == Profile::Full && writable {
                reject_undeclared(
                    &args,
                    &inventory::RENAME_ARGUMENTS,
                    "unexpected rename arguments",
                )?;
                let request = serde_json::from_value(serde_json::Value::Object(args))
                    .map_err(|_| ErrorData::invalid_params("invalid rename arguments", None))?;
                let result = match blocking!(move || obs.rename_workspace(&request)) {
                    Some(Ok(payload)) => payload.into_result(),
                    _ => CallToolResult::error(vec![ContentBlock::text(unavailable)]),
                };
                return Ok(result.into());
            }
            if name == "host_targets" && self.profile == Profile::Full {
                reject_undeclared(&args, &["target"], "unexpected host arguments")?;
                let target = arg_opt_string(&args, "target")?;
                let result =
                    match blocking!(move || infrastructure::host_targets(target.as_deref())) {
                        Some(Ok(payload)) => payload.into_result(),
                        _ => CallToolResult::error(vec![ContentBlock::text(unavailable)]),
                    };
                return Ok(result.into());
            }
            if name == "infrastructure_targets" {
                reject_undeclared(
                    &args,
                    &["include_disabled"],
                    "unexpected infrastructure arguments",
                )?;
                let include_disabled = arg_bool(&args, "include_disabled", false)?;
                let result = match blocking!(move || Payload::rows(
                    obs.registry
                        .read(|db, _| infrastructure::list_targets(db, include_disabled))?
                )) {
                    Some(Ok(payload)) => payload.into_result(),
                    _ => CallToolResult::error(vec![ContentBlock::text(unavailable)]),
                };
                return Ok(result.into());
            }
            if name == "openspec_read_artifact" {
                reject_undeclared(&args, openspec::ARGUMENTS, "unexpected artifact arguments")?;
                let request = serde_json::from_value(serde_json::Value::Object(args))
                    .map_err(|_| ErrorData::invalid_params("invalid artifact arguments", None))?;
                let result = match blocking!(move || obs.read_artifact(&request)) {
                    Some(Ok(payload)) => payload.into_result(),
                    _ => CallToolResult::error(vec![ContentBlock::text(unavailable)]),
                };
                return Ok(result.into());
            }
            let id = if observer::Observer::workspace_tool(&name)
                || observer::Observer::source_tool(&name)
                || observer::Observer::observation_tool(&name)
            {
                let Some(serde_json::Value::String(id)) = args.remove("workspace_id") else {
                    return Err(ErrorData::invalid_params("expected workspace_id", None));
                };
                Some(id)
            } else if name == "developer_skill_read" {
                let Some(serde_json::Value::String(id)) = args.remove("skill_id") else {
                    return Err(ErrorData::invalid_params("expected skill_id", None));
                };
                Some(id)
            } else if name == "dev_test_profiles" {
                match args.remove("workspace_id") {
                    None | Some(serde_json::Value::Null) => None,
                    Some(serde_json::Value::String(id)) => Some(id),
                    _ => return Err(ErrorData::invalid_params("expected workspace_id", None)),
                }
            } else {
                None
            };
            // Extract and validate the declared arguments of the live
            // observation tools before dispatch; anything left over is
            // rejected below.
            if name == "lab_backup" {
                reject_undeclared(
                    &args,
                    &["action", "reference", "confirmed"],
                    "unexpected backup arguments",
                )?;
                if !matches!(arg_string(&args, "action")?.as_str(), "list" | "verify") {
                    return Err(ErrorData::invalid_params(
                        "only list and verify are supported on the live registry",
                        None,
                    ));
                }
                arg_opt_string(&args, "reference")?;
                arg_bool(&args, "confirmed", false)?;
            }
            let observed = match name.as_ref() {
                "infrastructure_targets" => {
                    reject_undeclared(
                        &args,
                        &["include_disabled"],
                        "infrastructure_targets accepts only include_disabled",
                    )?;
                    let include_disabled = arg_bool(&args, "include_disabled", false)?;
                    args.remove("include_disabled");
                    serde_json::json!({ "include_disabled": include_disabled })
                }
                "infrastructure_policy" => {
                    reject_undeclared(
                        &args,
                        &["target_id", "operation_id", "arguments"],
                        "infrastructure_policy accepts only target_id, operation_id and arguments",
                    )?;
                    let target_id = arg_string(&args, "target_id")?;
                    let operation_id = arg_string(&args, "operation_id")?;
                    let arguments = args
                        .get("arguments")
                        .filter(|value| !value.is_null())
                        .cloned();
                    args.remove("target_id");
                    args.remove("operation_id");
                    args.remove("arguments");
                    serde_json::json!({
                        "target_id": target_id,
                        "operation_id": operation_id,
                        "arguments": arguments,
                    })
                }
                "documents_collections" | "host_diagnostics" => {
                    reject_undeclared(&args, &[], "observation tool takes no arguments")?;
                    serde_json::json!({})
                }
                "documents_list" => {
                    reject_undeclared(
                        &args,
                        &["collection_id", "path"],
                        "documents_list accepts only collection_id and path",
                    )?;
                    let collection_id = arg_string(&args, "collection_id")?;
                    let path = codebase_docs::defaulted(&args, codebase_docs::LIST_PATH)
                        .map_err(|e| ErrorData::invalid_params(e.to_string(), None))?
                        .to_string();
                    args.remove("collection_id");
                    args.remove("path");
                    serde_json::json!({
                        "collection_id": collection_id,
                        "path": path,
                    })
                }
                "documents_read" => {
                    reject_undeclared(
                        &args,
                        &["collection_id", "path"],
                        "documents_read accepts only collection_id and path",
                    )?;
                    let collection_id = arg_string(&args, "collection_id")?;
                    let path = arg_string(&args, "path")?;
                    args.remove("collection_id");
                    args.remove("path");
                    serde_json::json!({
                        "collection_id": collection_id,
                        "path": path,
                    })
                }
                _ => serde_json::json!({}),
            };
            if !args.is_empty()
                && name != "lab_backup"
                && !observer::Observer::observation_tool(&name)
                && !observer::Observer::source_tool(&name)
                && !observer::Observer::catalog_tool(&name)
                && !observer::Observer::update_tool(&name)
                && !observer::Observer::extra_tool(&name)
            {
                return Err(ErrorData::invalid_params(
                    "unexpected observation arguments",
                    None,
                ));
            }
            let access_profile = if self.profile == Profile::Full {
                "full"
            } else {
                "read_only"
            };
            let observed_map = observed.as_object().cloned().unwrap_or_default();
            let args_for_call = match name.as_ref() {
                "infrastructure_targets"
                | "infrastructure_policy"
                | "documents_collections"
                | "documents_list"
                | "documents_read"
                | "host_diagnostics" => observed_map.clone(),
                _ => args.clone(),
            };
            let result = match blocking!(move || obs.call(
                &name,
                id.unwrap_or_default(),
                access_profile,
                &args_for_call
            )) {
                Some(Ok(payload)) => payload.into_result(),
                _ => CallToolResult::error(vec![ContentBlock::text(unavailable)]),
            };
            return Ok(result.into());
        }
        // Native-owner and observer routes have their own authority above.
        // Fail closed on the incomplete disposable workflow before opening
        // any fixture, even on a full, explicitly writable connection.
        if unqualified_fixture_workflow(read) {
            return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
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
            FixtureTool::WorkspaceMetadata => blocking!(move || {
                workspace_metadata::status(&dir, params.arguments.unwrap_or_default())
            }),
            FixtureTool::StoreMigrationPreview => {
                let mut args = params.arguments.unwrap_or_default();
                reject_undeclared(
                    &args,
                    &["workspace_id"],
                    "workspace_store_migration_preview accepts only workspace_id",
                )?;
                let Some(serde_json::Value::String(value)) = args.remove("workspace_id") else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(
                        "workspace_store_migration_preview requires a string workspace_id",
                    )])
                    .into());
                };
                blocking!(move || {
                    store_migration::preview(&Fixture::open(&dir, writable)?, &value)
                })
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
            FixtureTool::DevClaim => blocking!(move || {
                dev_workflow::dev_claim(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevComplete => blocking!(move || {
                dev_workflow::dev_complete(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevContext => blocking!(move || {
                dev_workflow::dev_context(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevGitStatus => blocking!(move || {
                dev_workflow::dev_git_status(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevHandoff => blocking!(move || {
                dev_workflow::dev_handoff(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevHeartbeat => blocking!(move || {
                dev_workflow::dev_heartbeat(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevPublishExport => blocking!(move || {
                dev_workflow::dev_publish_export(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevPublishLocal => blocking!(move || {
                dev_workflow::dev_publish_local(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevPublishPreview => blocking!(move || {
                dev_workflow::dev_publish_preview(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevRebase => blocking!(move || {
                dev_workflow::dev_rebase(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevRecordPublication => blocking!(move || {
                dev_workflow::dev_record_publication(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevResume => blocking!(move || {
                dev_workflow::dev_resume(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevReview => blocking!(move || {
                dev_workflow::dev_review(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevSubmitPatch => blocking!(move || {
                dev_workflow::dev_submit_patch(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevWorkspaceContext => blocking!(move || {
                dev_workflow::dev_workspace_context(
                    &Fixture::open(&dir, writable)?,
                    &params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevTasks | FixtureTool::DevTaskSearch => {
                let scope = self.scope.clone();
                blocking!(move || {
                    let fixture = match scope {
                        Some(scope) => scope.fixture(&dir)?,
                        None => Fixture::open(&dir, writable)?,
                    };
                    let args = params.arguments.unwrap_or_default();
                    if matches!(read, FixtureTool::DevTasks) {
                        dev_tasks::dev_tasks(&fixture, args)
                    } else {
                        dev_tasks::dev_task_search(&fixture, args)
                    }
                })
            }
            FixtureTool::DevTaskCreate => blocking!(move || {
                dev_tasks::dev_task_create(
                    &Fixture::open(&dir, writable)?,
                    params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevTaskUpdate => blocking!(move || {
                dev_tasks::dev_task_update(
                    &Fixture::open(&dir, writable)?,
                    params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevTaskComplete => blocking!(move || {
                dev_tasks::dev_task_complete(
                    &Fixture::open(&dir, writable)?,
                    params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DevTaskDependency => blocking!(move || {
                dev_tasks::dev_task_dependency(
                    &Fixture::open(&dir, writable)?,
                    params.arguments.unwrap_or_default(),
                )
            }),
            FixtureTool::DocumentsCollections => {
                if params.arguments.is_some_and(|args| !args.is_empty()) {
                    return Err(ErrorData::invalid_params(
                        "documents_collections takes no arguments",
                        None,
                    ));
                }
                blocking!(codebase_docs::documents_collections)
            }
            FixtureTool::DocumentsList => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let collection_id = arg_string(&args, "collection_id")?;
                let path = codebase_docs::defaulted(&args, codebase_docs::LIST_PATH)?;
                codebase_docs::documents_list(&collection_id, path)
            }),
            FixtureTool::DocumentsRead => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let collection_id = arg_string(&args, "collection_id")?;
                let path = arg_string(&args, "path")?;
                codebase_docs::documents_read(&collection_id, &path)
            }),
            FixtureTool::CodebaseStatus => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let workspace_id = arg_string(&args, "workspace_id")?;
                let coverage = arg_opt_string_list(&args, "coverage_paths")?;
                codebase_docs::codebase_status(
                    &Fixture::open(&dir, writable)?,
                    &workspace_id,
                    coverage,
                )
            }),
            FixtureTool::CodebaseIndex => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let workspace_id = arg_string(&args, "workspace_id")?;
                let expected_head_sha = arg_string(&args, "expected_head_sha")?;
                let coverage_paths = arg_string_list(&args, "coverage_paths")?;
                let mode = codebase_docs::defaulted(&args, codebase_docs::INDEX_MODE)?;
                let reuse_fresh = arg_bool(&args, "reuse_fresh", false)?;
                codebase_docs::codebase_index(
                    &Fixture::open(&dir, writable)?,
                    &workspace_id,
                    &expected_head_sha,
                    coverage_paths,
                    mode,
                    reuse_fresh,
                )
            }),
            FixtureTool::CodebaseSearch => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let workspace_id = arg_string(&args, "workspace_id")?;
                let query = arg_string(&args, "query")?;
                let coverage_paths = arg_string_list(&args, "coverage_paths")?;
                let limit = codebase_docs::defaulted(&args, codebase_docs::GRAPH_LIMIT)?;
                let offset = arg_i64(&args, "offset", 0)?;
                codebase_docs::codebase_search(
                    &Fixture::open(&dir, writable)?,
                    &workspace_id,
                    &query,
                    coverage_paths,
                    limit,
                    offset,
                )
            }),
            FixtureTool::CodebaseTrace => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let workspace_id = arg_string(&args, "workspace_id")?;
                let function_name = arg_string(&args, "function_name")?;
                let coverage_paths = arg_string_list(&args, "coverage_paths")?;
                let direction = codebase_docs::defaulted(&args, codebase_docs::TRACE_DIRECTION)?;
                let depth = arg_i64(&args, "depth", 3)?;
                let limit = codebase_docs::defaulted(&args, codebase_docs::GRAPH_LIMIT)?;
                codebase_docs::codebase_trace(
                    &Fixture::open(&dir, writable)?,
                    &workspace_id,
                    &function_name,
                    coverage_paths,
                    direction,
                    depth,
                    limit,
                )
            }),
            FixtureTool::HostTargets => {
                let args = params.arguments.unwrap_or_default();
                let target = arg_opt_string(&args, "target")?;
                blocking!(move || infrastructure::host_targets(target.as_deref()))
            }
            FixtureTool::HostAdd => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let target = arg_string(&args, "target")?;
                let ssh = arg_string(&args, "ssh")?;
                infrastructure::host_add(&target, &ssh)
            }),
            FixtureTool::HostRemove => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let target = arg_string(&args, "target")?;
                let confirmed = arg_bool(&args, "confirmed", false)?;
                infrastructure::host_remove(&target, confirmed)
            }),
            FixtureTool::HostTerminal => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<infrastructure::TerminalRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || infrastructure::host_terminal(&request))
            }
            FixtureTool::HostSudo => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<infrastructure::SudoRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || infrastructure::host_sudo(&request))
            }
            FixtureTool::HostDiagnostics => {
                if params.arguments.is_some_and(|args| !args.is_empty()) {
                    return Err(ErrorData::invalid_params(
                        "host_diagnostics takes no arguments",
                        None,
                    ));
                }
                blocking!(infrastructure::host_diagnostics)
            }
            FixtureTool::DockerInventory => {
                if params.arguments.is_some_and(|args| !args.is_empty()) {
                    return Err(ErrorData::invalid_params(
                        "docker_inventory takes no arguments",
                        None,
                    ));
                }
                blocking!(infrastructure::docker_inventory)
            }
            FixtureTool::InfrastructureTargets => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let include_disabled = arg_bool(&args, "include_disabled", false)?;
                infrastructure::infrastructure_targets(include_disabled)
            }),
            FixtureTool::InfrastructurePolicy => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let target_id = arg_string(&args, "target_id")?;
                let operation_id = arg_string(&args, "operation_id")?;
                let arguments = args.get("arguments").filter(|value| !value.is_null());
                infrastructure::infrastructure_policy(&target_id, &operation_id, arguments)
            }),
            FixtureTool::InfrastructurePlan => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<infrastructure::PlanRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || infrastructure::infrastructure_plan(&request))
            }
            FixtureTool::InfrastructureConfirm => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<infrastructure::ConfirmRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || { infrastructure::infrastructure_confirm(&request) })
            }
            FixtureTool::InfrastructureRecovery => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<infrastructure::RecoveryRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || { infrastructure::infrastructure_recovery(&request) })
            }
            FixtureTool::InfrastructureExecute => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let plan_id = arg_string(&args, "plan_id")?;
                infrastructure::infrastructure_execute(&plan_id)
            }),
            FixtureTool::InfrastructureReconcile => {
                blocking!(infrastructure::infrastructure_reconcile)
            }
            FixtureTool::LabStatus => {
                if params.arguments.is_some_and(|args| !args.is_empty()) {
                    return Err(ErrorData::invalid_params(
                        "lab_status takes no arguments",
                        None,
                    ));
                }
                let access_profile = match self.profile {
                    Profile::Full => "full",
                    Profile::ReadOnly => "read_only",
                    Profile::ProjectManagement => "project_management",
                };
                blocking!(move || lab::lab_status(&Fixture::open(&dir, writable)?, access_profile))
            }
            FixtureTool::LabBackup => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let action = arg_string(&args, "action")?;
                let reference = arg_opt_string(&args, "reference")?;
                let confirmed = arg_bool(&args, "confirmed", false)?;
                lab::lab_backup(
                    Fixture::open(&dir, writable)?.root(),
                    writable,
                    &action,
                    reference.as_deref(),
                    confirmed,
                )
            }),
            FixtureTool::LabUpdateStatus => async_work!(lab::lab_update_status()),
            FixtureTool::LabUpdatePreview => async_work!(lab::lab_update_preview(
                params.arguments.unwrap_or_default(),
            )),
            FixtureTool::LabUpdateApply => {
                async_work!(lab::lab_update_apply(params.arguments.unwrap_or_default()))
            }
            FixtureTool::LabUpdateRollback => async_work!(lab::lab_update_rollback(
                params.arguments.unwrap_or_default(),
            )),
            FixtureTool::LabUpdateHistory => async_work!(lab::lab_update_history(
                params.arguments.unwrap_or_default(),
            )),
            FixtureTool::OpenspecArchive => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::ArchiveRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::openspec_archive(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::OpenspecCreateChange => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::CreateChangeRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::openspec_create_change(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::OpenspecInstructions => {
                let args = params.arguments.unwrap_or_default();
                reject_undeclared(
                    &args,
                    &["workspace_id", "artifact", "change"],
                    "openspec_instructions accepts only declared arguments",
                )?;
                let Ok(request) = serde_json::from_value::<extras::InstructionsRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::openspec_instructions(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::OpenspecWriteArtifact => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::WriteArtifactRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::openspec_write_artifact(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::ProjectGitInspect => blocking!(move || {
                if std::env::var_os("MCP_LAB_SPIKE_WORKTREE_STATUS").as_deref()
                    != Some(std::ffi::OsStr::new("1"))
                {
                    return Err(extras::OptInRequired.into());
                }
                let args = params.arguments.unwrap_or_default();
                let workspace_id = arg_string(&args, "workspace_id")?;
                extras::project_git_inspect(&Fixture::open(&dir, writable)?, &workspace_id)
            }),
            FixtureTool::ProjectGitCompare => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::CompareRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::project_git_compare(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::ProjectGitMergePreview => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::MergePreviewRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::project_git_merge_preview(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::ProjectGitMergeApply => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                let plan_id = arg_string(&args, "plan_id")?;
                let confirmed = arg_bool(&args, "confirmed", false)?;
                extras::project_git_merge_apply(
                    &Fixture::open(&dir, writable)?,
                    &plan_id,
                    confirmed,
                )
            }),
            FixtureTool::ProjectImport => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::ImportRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::project_import(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::ProjectMove => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) =
                    serde_json::from_value::<extras::MoveRequest>(serde_json::Value::Object(args))
                else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::project_move(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::WorkspaceRepairPreview => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::RepairPreviewRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::workspace_repair_preview(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::WorkspaceRepair => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::RepairRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::workspace_repair(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::WorkspaceStoreMigrate => {
                let args = params.arguments.unwrap_or_default();
                reject_undeclared(
                    &args,
                    &["workspace_id", "preview_sha256", "confirmed"],
                    "workspace_store_migrate accepts only declared arguments",
                )?;
                reject_missing_required(
                    &args,
                    &["workspace_id", "preview_sha256"],
                    "workspace_store_migrate requires workspace_id and preview_sha256",
                )?;
                let Ok(request) = serde_json::from_value::<extras::StoreMigrateRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::workspace_store_migrate(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::WorkspaceMigrationRollback => blocking!(move || {
                let args = params.arguments.unwrap_or_default();
                reject_undeclared(
                    &args,
                    &["workspace_id", "confirmed"],
                    "workspace_migration_rollback accepts only declared arguments",
                )?;
                reject_missing_required(
                    &args,
                    &["workspace_id"],
                    "workspace_migration_rollback requires workspace_id",
                )?;
                let workspace_id = arg_string(&args, "workspace_id")?;
                let confirmed = arg_bool(&args, "confirmed", false)?;
                extras::workspace_migration_rollback(
                    &Fixture::open(&dir, writable)?,
                    &workspace_id,
                    confirmed,
                )
            }),
            FixtureTool::WorkspaceUnregister => {
                let args = params.arguments.unwrap_or_default();
                let Ok(request) = serde_json::from_value::<extras::UnregisterRequest>(
                    serde_json::Value::Object(args),
                ) else {
                    return Ok(CallToolResult::error(vec![ContentBlock::text(unavailable)]).into());
                };
                blocking!(move || {
                    extras::workspace_unregister(&Fixture::open(&dir, writable)?, &request)
                })
            }
            FixtureTool::NoArgs(read) => {
                if params.arguments.is_some_and(|args| !args.is_empty()) {
                    return Err(ErrorData::invalid_params(
                        "inventory tools take no arguments",
                        None,
                    ));
                }
                if let Some(scope) = &self.scope {
                    let id = scope.workspace_id.clone();
                    blocking!(move || Payload::rows(vec![inventory::scoped_workspace(
                        &Fixture::open_rollback_snapshot(&dir)?,
                        &id
                    )?]))
                } else {
                    blocking!(move || read(&Fixture::open(&dir, writable)?))
                }
            }
            FixtureTool::OneString { argument, read } => {
                let mut args = params.arguments.unwrap_or_default();
                // The Python receipt reader ignores unknown fields. They never
                // select a path or change the read-only fixture capability.
                if params.name != "workspace_migration_status"
                    && args.keys().any(|key| key != argument)
                {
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
                } else if error.downcast_ref::<extras::ReceiptAbsent>().is_some() {
                    return Err(ErrorData::invalid_params(
                        "workspace_migration_rollback requires a recorded migration",
                        None,
                    ));
                } else if let Some(domain) = error.downcast_ref::<extras::OptInRequired>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<dev_queue::QueueError>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<test_profiles::ProfileError>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<ArgumentError>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<workspace_files::ReadError>() {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<migration_receipt::StatusError>()
                {
                    format!("{unavailable}: {domain}")
                } else if let Some(domain) = error.downcast_ref::<git_worktree::ReadError>() {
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
    let argv: Vec<std::ffi::OsString> = env::args_os().skip(1).collect();
    if argv.first().is_some_and(|a| a == "verify-worker") {
        return verify_worker::run(
            argv.last()
                .and_then(|a| a.to_str())
                .ok_or("missing run id")?,
        );
    }
    if argv == ["registry", "stage-v10"] {
        return registry_init::stage_v10(std::path::Path::new("/state"));
    }
    if argv == ["registry", "init"] {
        return registry_init::initialize(std::path::Path::new("/state"));
    }
    // Operator reads must bypass the writable fixture CLI. Route even malformed
    // arguments for these subcommands to the read-only parser (no fixture fallback).
    match argv.as_slice() {
        [version] if version == "--version" => {
            println!("mcp-lab-core-spike {}", env!("CARGO_PKG_VERSION"));
            return Ok(());
        }
        [command, action, ..]
            if matches!(
                (command.to_str(), action.to_str()),
                (Some("workspace"), Some("list" | "store-status"))
                    | (Some("project"), Some("list" | "show"))
                    | (Some("workflow"), Some("list"))
            ) =>
        {
            std::process::exit(registry_cli::run(
                command.clone(),
                argv[1..].iter().cloned(),
            ))
        }
        _ => {}
    }
    if let Some(first) = argv.first().and_then(|s| s.to_str())
        && cli::is_cli_command(first)
    {
        let state_dir = cli::resolve_state_dir(&argv[1..]);
        std::process::exit(cli::dispatch_to(argv, &state_dir, &mut std::io::stdout()));
    }
    let mut args = argv.into_iter().peekable();
    // Both the canonical stdio argv and the short fixture form use the same guards.
    let flag = match args.next() {
        Some(cmd) if cmd == "workspace" && args.peek().is_some_and(|s| s == "add") => {
            std::process::exit(workspace_cli::run(args))
        }
        Some(cmd) if cmd == "workspace" || cmd == "project" || cmd == "workflow" => {
            std::process::exit(registry_cli::run(cmd, args))
        }
        Some(cmd) if cmd == "server" => {
            if args.next().is_none_or(|action| action != "run") {
                return Err("expected server run".into());
            }
            args.next()
        }
        flag => flag,
    };
    let live_writable = flag.as_deref() == Some(std::ffi::OsStr::new("--live-writable"));
    let workspace_reads =
        flag.as_deref() == Some(std::ffi::OsStr::new("--live-workspace-read-only"));
    let live_read_only = flag.as_deref() == Some(std::ffi::OsStr::new("--live-read-only"));
    let live_full =
        live_writable || flag.as_deref() == Some(std::ffi::OsStr::new("--live-full-read-only"));
    let live = workspace_reads || live_read_only || live_full;
    let scope = local_transport::Scope::select(flag.as_deref())?;
    let profile = match flag {
        _ if live_full => Profile::Full,
        _ if live || scope.is_some() => Profile::ReadOnly,
        None => Profile::Full,
        Some(flag) if flag == "--read-only" => Profile::ReadOnly,
        Some(flag) if flag == "--project-management" => Profile::ProjectManagement,
        Some(_) => return Err("unsupported fixture profile".into()),
    };
    if args.next().is_some() {
        return Err("fixture profiles are mutually exclusive".into());
    }
    let observer = live
        .then(|| {
            // Sources are available whenever the operator supplied
            // MCP_LAB_PROJECTS_ROOT (any live mode), or for the workspace
            // read-only scope which always requires it.
            let sources = workspace_reads || env::var_os("MCP_LAB_PROJECTS_ROOT").is_some();
            observer::Observer::configured(sources)
        })
        .transpose()?
        .map(Arc::new);
    let writable = if live {
        live_writable
    } else {
        match env::var_os("MCP_LAB_SPIKE_WRITABLE") {
            None => false,
            Some(value) if value == "1" => true,
            Some(_) => return Err("MCP_LAB_SPIKE_WRITABLE must be explicitly 1 or unset".into()),
        }
    };
    let native_owner = match env::var_os("MCP_LAB_SPIKE_BEADS") {
        None => false,
        Some(mode) if mode == "1" && !live && !writable => false,
        Some(mode)
            if mode == "owner"
                && !live
                && writable
                && env::var_os("MCP_LAB_SPIKE_QUEUE").is_none()
                && env::var_os("MCP_LAB_STATE_DIR").is_none() =>
        {
            true
        }
        _ => return Err("invalid or conflicting native Beads fixture settings".into()),
    };
    let catalog = Catalog::new(&DESCRIPTORS, |name| {
        !native_owner || dev_tasks::owner::supports(name)
    })?;
    let server = Spike {
        native_owner,
        dir: match &observer {
            Some(o) => o.registry.path.clone(),
            None => env::var_os("MCP_LAB_SPIKE_DIR")
                .ok_or("MCP_LAB_SPIKE_DIR is required")?
                .into(),
        },
        observer,
        writable,
        queue_fixture: env::var_os("MCP_LAB_SPIKE_QUEUE").is_some_and(|value| value == "1"),
        profile,
        sessions: sessions::Sessions::new()?,
        blocking: Arc::new(Semaphore::new(
            std::thread::available_parallelism().map_or(1, |count| count.get()),
        )),
        pending: Arc::new(Semaphore::new(MAX_PENDING_ADMISSION)),
        catalog,
        scope,
    };
    if let Some(scope) = &server.scope {
        scope.fixture(&server.dir)?;
        if scope.http {
            return local_transport::serve_http(server).await;
        }
    }
    server.serve(stdio()).await?.waiting().await?;
    Ok(())
}

#[cfg(test)]
mod workflow_contract;

#[cfg(test)]
mod access_policy_tests {
    use super::*;

    #[test]
    fn restricted_denials_keep_canonical_error_envelopes() {
        for name in [
            "dev_task_create",
            "workspace_store_migrate",
            "lab_backup",
            "dev_claim",
        ] {
            let unavailable = format!("Error executing tool {name}");
            assert_eq!(
                restricted_denial_message(name, &unavailable),
                format!(
                    "{unavailable}: this connection does not authorize the requested operation"
                )
            );
        }
        for name in ["codebase_index", "openspec_archive", "project_import"] {
            let unavailable = format!("Error executing tool {name}");
            assert_eq!(restricted_denial_message(name, &unavailable), unavailable);
        }
    }

    #[test]
    fn incomplete_fixture_workflow_is_not_a_qualified_mcp_route() {
        let catalog = Catalog::new(&DESCRIPTORS, |_| true).unwrap();
        let blocked = [
            "dev_claim",
            "dev_complete",
            "dev_context",
            "dev_handoff",
            "dev_heartbeat",
            "dev_publish_export",
            "dev_publish_local",
            "dev_publish_preview",
            "dev_rebase",
            "dev_record_publication",
            "dev_resume",
            "dev_review",
            "dev_submit_patch",
            "dev_workspace_context",
        ];
        for tool in &catalog.tools {
            let entry = catalog.entry(&tool.name).unwrap();
            assert_eq!(
                unqualified_fixture_workflow(entry.read),
                blocked.contains(&tool.name.as_ref()),
                "{}",
                tool.name
            );
        }
    }

    #[test]
    fn every_descriptor_has_an_explicit_access_class() {
        for descriptor in DESCRIPTORS {
            let tool: Tool = serde_json::from_str(descriptor.json).unwrap();
            assert_eq!(tool.name, descriptor.name);
            assert!(
                access_class(&tool.name).is_some(),
                "missing access policy for {}",
                tool.name
            );
        }
    }

    #[test]
    fn live_catalog_never_advertises_full_only_tools() {
        for descriptor in DESCRIPTORS {
            let name = descriptor.name;
            if observer::Observer::supports(name) || observer::Observer::workspace_tool(name) {
                assert!(
                    access_class(name) == Some(AccessClass::ReadOnly),
                    "live catalog advertises non-read-only tool {name}"
                );
            }
        }
    }

    #[test]
    fn indexed_catalog_preserves_order_routes_and_observer_filter() {
        let full = Catalog::new(&DESCRIPTORS, |_| true).unwrap();
        let observer = Catalog::new(&DESCRIPTORS, observer::Observer::supports).unwrap();
        let expected = DESCRIPTORS
            .iter()
            .map(|descriptor| serde_json::from_str::<Tool>(descriptor.json).unwrap().name)
            .collect::<Vec<_>>();
        assert_eq!(
            full.tools.iter().map(|t| &t.name).collect::<Vec<_>>(),
            expected.iter().collect::<Vec<_>>()
        );
        assert_eq!(
            observer.tools.iter().map(|t| &t.name).collect::<Vec<_>>(),
            expected
                .iter()
                .filter(|n| observer::Observer::supports(n))
                .collect::<Vec<_>>()
        );
        for (
            index,
            (
                Descriptor {
                    read, unavailable, ..
                },
                name,
            ),
        ) in DESCRIPTORS.iter().zip(&expected).enumerate()
        {
            let entry = full.entry(name).unwrap();
            assert_eq!(entry.index, index);
            assert_eq!(
                std::mem::discriminant(&entry.read),
                std::mem::discriminant(read)
            );
            assert_eq!(entry.unavailable, *unavailable);
            assert!(Some(entry.access) == access_class(name));
            assert_eq!(
                observer.entry(name).is_some(),
                observer::Observer::supports(name)
            );
        }
        assert!(full.entry("not_in_the_catalog").is_none());
        assert!(Catalog::new(&[DESCRIPTORS[0], DESCRIPTORS[0]], |_| true).is_err());
        let mismatched = Descriptor {
            json: DESCRIPTORS[1].json,
            ..DESCRIPTORS[0]
        };
        assert!(Catalog::new(&[mismatched], |_| true).is_err());
        let registry_owner = Catalog::new(&DESCRIPTORS, dev_tasks::owner::supports).unwrap();
        assert_eq!(
            registry_owner
                .tools
                .iter()
                .map(|t| &t.name)
                .collect::<Vec<_>>(),
            expected
                .iter()
                .filter(|n| dev_tasks::owner::supports(n))
                .collect::<Vec<_>>()
        );
    }

    #[test]
    #[ignore = "manual release-mode dispatch microbenchmark"]
    fn benchmark_indexed_dispatch() {
        use std::{hint::black_box, time::Instant};
        const PAIRS: usize = 17;
        const ROUNDS: usize = 4096;
        let catalog = Catalog::new(&DESCRIPTORS, |_| true).unwrap();
        let names: Vec<_> = catalog
            .tools
            .iter()
            .map(|tool| tool.name.as_ref())
            .collect();
        let linear = |name: &str| {
            catalog
                .tools
                .iter()
                .find(|tool| tool.name == name)
                .and_then(|tool| access_class(&tool.name))
        };
        let indexed = |name: &str| catalog.entry(name).map(|entry| entry.access);
        for name in &names {
            assert!(indexed(name).is_some() && indexed(name) == linear(name));
        }
        let measure = |lookup: &dyn Fn(&str) -> Option<AccessClass>| {
            let start = Instant::now();
            for _ in 0..ROUNDS {
                for name in &names {
                    black_box(lookup(black_box(name)));
                }
            }
            start.elapsed().as_nanos()
        };
        let (mut before, mut after) = ([0; PAIRS], [0; PAIRS]);
        for i in 0..PAIRS {
            if i % 2 == 0 {
                before[i] = measure(&linear);
                after[i] = measure(&indexed);
            } else {
                after[i] = measure(&indexed);
                before[i] = measure(&linear);
            }
        }
        before.sort_unstable();
        after.sort_unstable();
        let calls = (ROUNDS * names.len()) as f64;
        println!(
            "median ns/lookup over {PAIRS} alternating pairs of {calls} calls: linear={:.2}, indexed={:.2}",
            before[PAIRS / 2] as f64 / calls,
            after[PAIRS / 2] as f64 / calls
        );
    }

    // Test harness only. The Python oracle derives its expectations from
    // create_server independently of DESCRIPTORS and access_class.
    #[test]
    #[ignore = "exercised by check_access_parity.py"]
    fn emit_role_ceiling() {
        let catalog = Catalog::new(&DESCRIPTORS, |_| true).unwrap();
        let mut matrix = std::collections::BTreeMap::new();
        let backup_create = serde_json::json!({"action": "create"});
        for tool in &catalog.tools {
            let entry = catalog.entry(&tool.name).unwrap();
            let arguments =
                (tool.name == "lab_backup").then_some(backup_create.as_object().unwrap());
            let allowed =
                [Profile::Full, Profile::ReadOnly, Profile::ProjectManagement].map(|profile| {
                    permission_allowed_for_class(entry.access, profile, true, arguments)
                });
            assert!(matrix.insert(&tool.name, allowed).is_none());
        }
        println!("ROLE_CEILING={}", serde_json::to_string(&matrix).unwrap());
    }

    #[test]
    #[ignore = "exercised by check_access_parity.py"]
    fn emit_backup_action_matrix() {
        let mut matrix = std::collections::BTreeMap::new();
        for action in ["list", "verify", "create", "restore"] {
            let arguments = serde_json::json!({"action": action});
            for writable in [false, true] {
                let allowed =
                    [Profile::Full, Profile::ReadOnly, Profile::ProjectManagement].map(|profile| {
                        permission_allowed("lab_backup", profile, writable, arguments.as_object())
                    });
                matrix.insert(format!("{action}:writable={writable}"), allowed);
            }
        }
        println!(
            "BACKUP_ACTION_MATRIX={}",
            serde_json::to_string(&matrix).unwrap()
        );
    }

    #[test]
    fn roles_match_the_declared_access_classes() {
        for descriptor in DESCRIPTORS {
            let tool: Tool = serde_json::from_str(descriptor.json).unwrap();
            assert_eq!(tool.name, descriptor.name);
            let class = access_class(&tool.name).unwrap();
            let backup_create = serde_json::json!({"action": "create"});
            let arguments =
                (tool.name == "lab_backup").then_some(backup_create.as_object().unwrap());
            for profile in [Profile::Full, Profile::ReadOnly, Profile::ProjectManagement] {
                let expected = match class {
                    AccessClass::ReadOnly => true,
                    AccessClass::ProjectAttach => profile != Profile::ReadOnly,
                    AccessClass::FixtureWrite | AccessClass::Full => profile == Profile::Full,
                    AccessClass::Backup => profile == Profile::Full,
                };
                assert_eq!(
                    permission_allowed(&tool.name, profile, true, arguments),
                    expected,
                    "wrong permission for {} under {:?}",
                    tool.name,
                    profile
                );
            }
            if class == AccessClass::FixtureWrite {
                assert!(
                    !permission_allowed(&tool.name, Profile::Full, false, None),
                    "{} must reject a non-writable fixture",
                    tool.name
                );
            }
        }
    }

    #[test]
    fn fixture_writes_require_writable_full_access() {
        assert!(!permission_allowed(
            "workspace_rename",
            Profile::Full,
            false,
            None
        ));
        assert!(permission_allowed(
            "workspace_rename",
            Profile::Full,
            true,
            None
        ));
        assert!(!permission_allowed(
            "project_attach",
            Profile::ProjectManagement,
            false,
            None
        ));
        assert!(permission_allowed(
            "project_attach",
            Profile::ProjectManagement,
            true,
            None
        ));
        for name in [
            "workspace_repair",
            "workspace_unregister",
            "project_import",
            "project_move",
            "project_git_merge_preview",
            "project_git_merge_apply",
            "dev_task_create",
            "dev_task_update",
            "dev_task_complete",
            "dev_task_dependency",
            "codebase_index",
        ] {
            assert!(
                !permission_allowed(name, Profile::Full, false, None),
                "{name} must require the explicit writable fixture opt-in"
            );
            assert!(
                permission_allowed(name, Profile::Full, true, None),
                "{name} must remain available to writable Full"
            );
            assert!(
                !permission_allowed(name, Profile::ReadOnly, true, None),
                "{name} must remain unavailable to ReadOnly"
            );
        }
    }

    #[test]
    fn backup_reads_are_allowed_but_mutations_require_full_access() {
        let list = serde_json::json!({"action": "list"});
        let verify = serde_json::json!({"action": "verify"});
        let create = serde_json::json!({"action": "create"});
        let restore = serde_json::json!({"action": "restore"});
        for profile in [Profile::Full, Profile::ReadOnly, Profile::ProjectManagement] {
            for action in [list.as_object(), verify.as_object()] {
                assert!(permission_allowed("lab_backup", profile, false, action));
                assert!(permission_allowed("lab_backup", profile, true, action));
            }
        }
        for profile in [Profile::ReadOnly, Profile::ProjectManagement] {
            assert!(!permission_allowed(
                "lab_backup",
                profile,
                true,
                create.as_object()
            ));
            assert!(!permission_allowed(
                "lab_backup",
                profile,
                true,
                restore.as_object()
            ));
        }
        assert!(permission_allowed(
            "lab_backup",
            Profile::Full,
            true,
            create.as_object()
        ));
        assert!(permission_allowed(
            "lab_backup",
            Profile::Full,
            true,
            restore.as_object()
        ));
        assert!(!permission_allowed(
            "lab_backup",
            Profile::Full,
            false,
            create.as_object()
        ));
        assert!(!permission_allowed(
            "lab_backup",
            Profile::Full,
            false,
            restore.as_object()
        ));
    }

    #[test]
    fn unknown_tools_fail_closed_for_restricted_profiles() {
        assert!(!permission_allowed(
            "future_tool",
            Profile::ReadOnly,
            true,
            None
        ));
        assert!(!permission_allowed(
            "future_tool",
            Profile::ProjectManagement,
            true,
            None
        ));
        assert!(permission_allowed("future_tool", Profile::Full, true, None));
    }
}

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
        let pending = Arc::new(Semaphore::new(MAX_PENDING_ADMISSION));
        let (started_tx, started_rx) = oneshot::channel();
        let (release_tx, release_rx) = std::sync::mpsc::channel();
        let worker_slots = Arc::clone(&slots);
        let pending_for_task = Arc::clone(&pending);
        let request = tokio::spawn(async move {
            run_blocking(
                &worker_slots,
                &pending_for_task,
                std::future::pending(),
                move || {
                    started_tx.send(()).unwrap();
                    release_rx.recv().unwrap();
                },
            )
            .await
        });
        started_rx.await.unwrap();
        request.abort();
        assert!(request.await.unwrap_err().is_cancelled());
        let retained = slots.try_acquire().is_err();
        release_tx.send(()).unwrap();
        assert!(retained);
        assert_eq!(
            run_blocking(&slots, &pending, std::future::pending(), || 42)
                .await
                .unwrap(),
            Some(42)
        );
    }

    #[tokio::test]
    async fn cancelled_waiter_never_starts_blocking_work() {
        let slots = Arc::new(Semaphore::new(1));
        let pending = Arc::new(Semaphore::new(MAX_PENDING_ADMISSION));
        let occupied = slots.acquire().await.unwrap();
        let started = Arc::new(std::sync::atomic::AtomicBool::new(false));
        let flag = Arc::clone(&started);
        let mut queued = Box::pin(run_blocking(
            &slots,
            &pending,
            std::future::pending(),
            move || {
                flag.store(true, std::sync::atomic::Ordering::SeqCst);
            },
        ));
        std::future::poll_fn(|cx| {
            assert!(queued.as_mut().poll(cx).is_pending());
            Poll::Ready(())
        })
        .await;
        drop(queued);
        drop(occupied);
        assert_eq!(
            run_blocking(&slots, &pending, std::future::pending(), || 7)
                .await
                .unwrap(),
            Some(7)
        );
        assert!(!started.load(std::sync::atomic::Ordering::SeqCst));
    }

    #[tokio::test]
    async fn cancellation_signal_prevents_queued_work() {
        let slots = Arc::new(Semaphore::new(1));
        let pending = Arc::new(Semaphore::new(MAX_PENDING_ADMISSION));
        let occupied = slots.acquire().await.unwrap();
        let (cancel_tx, cancel_rx) = oneshot::channel();
        let started = Arc::new(std::sync::atomic::AtomicBool::new(false));
        let flag = Arc::clone(&started);
        let mut queued = Box::pin(run_blocking(
            &slots,
            &pending,
            async {
                let _ = cancel_rx.await;
            },
            move || {
                flag.store(true, std::sync::atomic::Ordering::SeqCst);
            },
        ));
        std::future::poll_fn(|cx| {
            assert!(queued.as_mut().poll(cx).is_pending());
            Poll::Ready(())
        })
        .await;
        cancel_tx.send(()).unwrap();
        drop(occupied);
        assert_eq!(queued.await.unwrap(), None);
        assert!(!started.load(std::sync::atomic::Ordering::SeqCst));
    }

    #[tokio::test]
    async fn cancellation_signal_retains_running_permit() {
        let slots = Arc::new(Semaphore::new(1));
        let pending = Arc::new(Semaphore::new(MAX_PENDING_ADMISSION));
        let (cancel_tx, cancel_rx) = oneshot::channel();
        let (started_tx, started_rx) = oneshot::channel();
        let (release_tx, release_rx) = std::sync::mpsc::channel();
        let worker_slots = Arc::clone(&slots);
        let pending_for_task = Arc::clone(&pending);
        let request = tokio::spawn(async move {
            run_blocking(
                &worker_slots,
                &pending_for_task,
                async {
                    let _ = cancel_rx.await;
                },
                move || {
                    started_tx.send(()).unwrap();
                    release_rx.recv().unwrap();
                },
            )
            .await
        });
        started_rx.await.unwrap();
        cancel_tx.send(()).unwrap();
        assert!(matches!(request.await.unwrap(), Ok(None)));
        let retained = slots.try_acquire().is_err();
        release_tx.send(()).unwrap();
        assert!(retained);
        assert_eq!(
            run_blocking(&slots, &pending, std::future::pending(), || 42)
                .await
                .unwrap(),
            Some(42)
        );
    }

    #[tokio::test]
    async fn pending_queue_is_bounded_and_releases_after_completion() {
        let slots = Arc::new(Semaphore::new(1));
        let pending = Arc::new(Semaphore::new(2));
        let occupied = slots.acquire().await.unwrap();
        let mut q1 = Box::pin(run_blocking(&slots, &pending, std::future::pending(), || 1));
        let mut q2 = Box::pin(run_blocking(&slots, &pending, std::future::pending(), || 2));
        std::future::poll_fn(|cx| {
            assert!(q1.as_mut().poll(cx).is_pending());
            assert!(q2.as_mut().poll(cx).is_pending());
            Poll::Ready(())
        })
        .await;
        // The pending queue is full: a third caller is rejected without starting work.
        assert!(matches!(
            run_blocking(&slots, &pending, std::future::pending(), || 3).await,
            Err(Overload)
        ));
        drop(occupied);
        assert_eq!(q1.await.unwrap(), Some(1));
        assert_eq!(q2.await.unwrap(), Some(2));
        assert_eq!(pending.available_permits(), 2);
    }
}
