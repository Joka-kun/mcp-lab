//! Operator CLI surface ported from `src/mcp_lab/cli.py`.
//!
//! Parses the same subcommand tree as the Python launcher and delegates to the
//! existing Rust modules. Output is JSON-compatible with the Python CLI:
//! single-object commands print the structured object, list commands print the
//! bare array (unwrapping the MCP `{"result": [...]}` envelope), and native
//! OpenSpec commands emit the captured stdout/stderr and return code.

use std::{
    collections::HashMap,
    io::{self, BufRead, Write},
    path::PathBuf,
};

use serde_json::{Value, json};

use crate::{
    Failure, Payload, artifacts, broker, codebase_docs, deploy, extras, fixture::Fixture,
    infrastructure, inventory, lab, migration_receipt, openspec_native, project_catalog,
    projects_cli, registry_cli, store_migration, workspace_cli,
};
/// Top-level commands the CLI owns. `server run` stays on the main.rs path.
const COMMANDS: &[&str] = &[
    "status",
    "doctor",
    "infra",
    "backup",
    "restore",
    "components",
    "bootstrap",
    "documents",
    "workspace",
    "project",
    "codebase",
    "openspec",
    "workflow",
    "broker",
    "install",
    "start",
    "stop",
    "restart",
    "update",
    "logs",
    "uninstall",
    "--version",
];

pub(super) fn is_cli_command(first: &str) -> bool {
    COMMANDS.contains(&first)
}

/// Build a private-field request struct from a JSON object, mirroring the
/// canonical MCP dispatch in main.rs. On a decode error, report and bail out.
macro_rules! req {
    ($out:expr, $ty:ty, $json:expr) => {
        match serde_json::from_value::<$ty>($json) {
            Ok(request) => request,
            Err(error) => {
                let _ = writeln!($out, "mcp-lab: {error}");
                return 1;
            }
        }
    };
}

/// Collected positional arguments and repeated/optional flags for one command.
struct Parsed {
    pos: Vec<String>,
    flags: HashMap<String, Vec<String>>,
}

impl Parsed {
    /// `parse` stores each flag under its dash-stripped name, so a lookup key
    /// must be stripped the same way to match it.
    fn flag(&self, key: &str) -> Option<&str> {
        self.flags
            .get(key.strip_prefix("--").unwrap_or(key))
            .and_then(|v| v.last())
            .map(String::as_str)
    }
    fn flag_bool(&self, key: &str) -> bool {
        self.flags
            .contains_key(key.strip_prefix("--").unwrap_or(key))
    }
    fn flag_list(&self, key: &str) -> Vec<String> {
        self.flags
            .get(key.strip_prefix("--").unwrap_or(key))
            .cloned()
            .unwrap_or_default()
    }
    fn pos_at(&self, index: usize) -> Option<&str> {
        self.pos.get(index).map(String::as_str)
    }
}

fn parse(rest: &[std::ffi::OsString]) -> Parsed {
    let mut pos = Vec::new();
    let mut flags: HashMap<String, Vec<String>> = HashMap::new();
    let mut iter = rest.iter();
    while let Some(tok) = iter.next() {
        let text = tok.to_string_lossy().into_owned();
        if let Some(key) = text.strip_prefix("--") {
            // `--flag value` unless the next token is another flag or absent.
            let value = match iter.next() {
                Some(next) if !next.to_string_lossy().starts_with("--") => {
                    Some(next.to_string_lossy().into_owned())
                }
                _ => None,
            };
            flags
                .entry(key.to_owned())
                .or_default()
                .push(value.unwrap_or_default());
        } else {
            pos.push(text);
        }
    }
    Parsed { pos, flags }
}

fn emit(out: &mut impl Write, value: &Value) -> i32 {
    match serde_json::to_string_pretty(value) {
        Ok(text) => {
            let _ = writeln!(out, "{text}");
            0
        }
        Err(_) => {
            let _ = writeln!(out, "null");
            1
        }
    }
}

fn emit_obj(out: &mut impl Write, payload: Result<Payload, Failure>) -> i32 {
    match payload {
        Ok(p) => emit(out, &p.structured),
        Err(e) => {
            let _ = writeln!(out, "mcp-lab: {e}");
            1
        }
    }
}

/// List-shaped commands print the bare array, matching Python `_print_json(list)`.
fn emit_list(out: &mut impl Write, payload: Result<Payload, Failure>) -> i32 {
    match payload {
        Ok(p) => emit(out, &p.structured["result"]),
        Err(e) => {
            let _ = writeln!(out, "mcp-lab: {e}");
            1
        }
    }
}

pub(super) fn resolve_state_dir(rest: &[std::ffi::OsString]) -> PathBuf {
    let args = parse(rest);
    if let Some(root) = args.flag("--root") {
        return PathBuf::from(root);
    }
    if let Ok(root) = std::env::var("MCP_LAB_ROOT") {
        return PathBuf::from(root);
    }
    if let Ok(state) = std::env::var("MCP_LAB_STATE_DIR") {
        return PathBuf::from(state);
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

/// Dispatch one parsed CLI invocation against `state_dir`. Returns the exit code.
pub(super) fn dispatch_to(
    args: Vec<std::ffi::OsString>,
    state_dir: &std::path::Path,
    out: &mut impl Write,
) -> i32 {
    let command = args[0].to_string_lossy().into_owned();
    let rest = &args[1..];
    let parsed = parse(rest);
    if command == "--version" {
        let _ = writeln!(out, "mcp-lab {}", env!("CARGO_PKG_VERSION"));
        return 0;
    }
    // Broker validates its own socket and execution roots, independent of fixtures.
    if command == "broker" {
        return broker::run(rest);
    }
    if command == "workflow" && rest.first().is_some_and(|s| s == "integrate") {
        return crate::integration::run(&rest[1..], out);
    }
    if command == "workflow" && rest.first().is_some_and(|s| s == "worker") {
        return crate::orchestrator::run(&rest[1..], out);
    }
    // A selected live registry is never opened as a disposable fixture.
    // Status uses the same bounded observer as the live MCP surface.
    if command == "status" && !state_dir.starts_with("/tmp") {
        let result = (|| -> Result<Payload, Failure> {
            let observer = crate::observer::Observer::configured(false)?;
            observer.call("lab_status", String::new(), "full", &Default::default())
        })();
        return match result {
            Ok(payload) => {
                let ready = payload.structured["state_status"] == "ready";
                emit(out, &payload.structured);
                if ready { 0 } else { 1 }
            }
            Err(error) => {
                let _ = writeln!(out, "mcp-lab: {error}");
                1
            }
        };
    }
    if command == "components"
        && matches!(parsed.pos_at(0), Some("health" | "list"))
        && !state_dir.starts_with("/tmp")
    {
        let root = std::path::Path::new("/opt/mcp-lab");
        return components(out, &parsed, root);
    }
    let writable = matches!(
        command.as_str(),
        "backup" | "restore" | "workspace" | "project" | "codebase" | "openspec" | "workflow"
    );
    let fixture = match Fixture::open(state_dir, writable) {
        Ok(f) => f,
        Err(e) => {
            let _ = writeln!(out, "mcp-lab: {e}");
            return 1;
        }
    };
    match command.as_str() {
        "--version" => {
            let _ = writeln!(out, "mcp-lab {}", env!("CARGO_PKG_VERSION"));
            0
        }
        "status" => status(out, &fixture),
        "doctor" => doctor(out, state_dir),
        "infra" => infra(out, &parsed),
        "backup" => backup(out, &fixture, &parsed, writable),
        "restore" => restore(out, &fixture, &parsed, writable),
        "documents" => documents(out, &parsed),
        "workspace" => workspace(out, &fixture, &parsed, args),
        "project" => project(out, &fixture, &parsed),
        "codebase" => codebase(out, &fixture, &parsed),
        "openspec" => openspec(out, &fixture, &parsed),
        "workflow" => registry_cli::run("workflow".into(), rest.iter().cloned()),
        "components" => components(out, &parsed, state_dir),
        "bootstrap" => bootstrap(out, state_dir),
        "host-terminal" => host_terminal_cli(out),
        "self-update" => self_update_cli(),
        "install" | "start" | "stop" | "restart" | "update" | "logs" | "uninstall" => {
            deploy_cli(out, command.as_str(), &parsed)
        }
        _ => {
            let _ = writeln!(out, "mcp-lab: unknown command {command}");
            2
        }
    }
}

fn status(out: &mut impl Write, fixture: &Fixture<'_>) -> i32 {
    match lab::lab_status(fixture, "full") {
        Ok(payload) => {
            let ready = payload.structured["state_status"] == "ready";
            emit(out, &payload.structured);
            if ready { 0 } else { 1 }
        }
        Err(e) => {
            let _ = writeln!(out, "mcp-lab: {e}");
            1
        }
    }
}

/// Fixed host and state-directory indicators without initializing state,
/// matching `mcp_lab.diagnostics.host_snapshot`.
fn doctor(out: &mut impl Write, state_dir: &std::path::Path) -> i32 {
    let state = if !state_dir.exists() {
        "missing"
    } else if state_dir
        .metadata()
        .map(|m| m.permissions().readonly())
        .unwrap_or(true)
    {
        "unavailable"
    } else {
        "available"
    };
    let docker_cli = which("docker").is_some();
    let docker_socket = docker_socket_state();
    let value = json!({
        "os": std::env::consts::OS,
        "architecture": std::env::consts::ARCH,
        "logical_cpu_count": std::thread::available_parallelism().ok().map(|n| n.get()),
        "state_directory": state,
        "state_free_bytes": null,
        "docker_cli": docker_cli,
        "docker_socket": docker_socket,
    });
    emit(out, &value)
}

fn which(name: &str) -> Option<PathBuf> {
    let path = std::env::var_os("PATH")?;
    std::env::split_paths(&path)
        .map(|dir| dir.join(name))
        .find(|candidate| candidate.is_file())
}

fn docker_socket_state() -> &'static str {
    let socket = std::path::Path::new("/var/run/docker.sock");
    match socket.metadata() {
        Ok(_) => {
            if socket.is_file() {
                "writable"
            } else {
                "unavailable"
            }
        }
        Err(_) => "missing",
    }
}

fn infra(out: &mut impl Write, parsed: &Parsed) -> i32 {
    match parsed.pos_at(0) {
        Some("status") => emit_obj(out, infrastructure::host_diagnostics()),
        Some("docker") => match infrastructure::docker_inventory() {
            Ok(p) => {
                let available = p.structured["status"] == "available";
                emit(out, &p.structured);
                if available { 0 } else { 1 }
            }
            Err(e) => {
                let _ = writeln!(out, "mcp-lab: {e}");
                1
            }
        },
        Some("targets") => emit_list(
            out,
            infrastructure::infrastructure_targets(parsed.flag_bool("--include-disabled")),
        ),
        Some("policy") => {
            let (Some(target), Some(operation)) = (parsed.pos_at(1), parsed.pos_at(2)) else {
                return missing(out, "infra policy target_id operation_id");
            };
            let arguments = parsed
                .flag("--arguments")
                .and_then(|raw| serde_json::from_str::<Value>(raw).ok());
            match infrastructure::infrastructure_policy(target, operation, arguments.as_ref()) {
                Ok(p) => {
                    let allowed = p.structured["allowed"] == true;
                    emit(out, &p.structured);
                    if allowed { 0 } else { 1 }
                }
                Err(e) => {
                    let _ = writeln!(out, "mcp-lab: {e}");
                    1
                }
            }
        }
        Some("plan") => {
            let (Some(target), Some(operation)) = (parsed.pos_at(1), parsed.pos_at(2)) else {
                return missing(out, "infra plan target_id operation_id");
            };
            let Some(key) = parsed.flag("--key") else {
                return missing(out, "infra plan --key");
            };
            let arguments = parsed
                .flag("--arguments")
                .and_then(|raw| serde_json::from_str::<Value>(raw).ok());
            let ttl = parsed
                .flag("--ttl")
                .and_then(|v| v.parse::<i64>().ok())
                .unwrap_or(300);
            let request = req!(
                out,
                infrastructure::PlanRequest,
                json!({
                    "target_id": target,
                    "operation_id": operation,
                    "idempotency_key": key,
                    "arguments": arguments,
                    "ttl_seconds": ttl,
                })
            );
            emit_obj(out, infrastructure::infrastructure_plan(&request))
        }
        Some("confirm") => {
            let Some(plan_id) = parsed.pos_at(1) else {
                return missing(out, "infra confirm plan_id");
            };
            let Some(token) = parsed.flag("--token") else {
                return missing(out, "infra confirm --token");
            };
            let request = req!(
                out,
                infrastructure::ConfirmRequest,
                json!({"plan_id": plan_id, "confirmation_token": token})
            );
            emit_obj(out, infrastructure::infrastructure_confirm(&request))
        }
        Some("recover") => {
            let Some(plan_id) = parsed.pos_at(1) else {
                return missing(out, "infra recover plan_id");
            };
            let Some(recovery) = parsed.flag("--recovery") else {
                return missing(out, "infra recover --recovery");
            };
            let Ok(recovery) = serde_json::from_str::<Value>(recovery) else {
                let _ = writeln!(out, "mcp-lab: --recovery must be a JSON object");
                return 1;
            };
            let request = req!(
                out,
                infrastructure::RecoveryRequest,
                json!({"plan_id": plan_id, "recovery": recovery})
            );
            emit_obj(out, infrastructure::infrastructure_recovery(&request))
        }
        Some("execute") => {
            let Some(plan_id) = parsed.pos_at(1) else {
                return missing(out, "infra execute plan_id");
            };
            match infrastructure::infrastructure_execute(plan_id) {
                Ok(p) => {
                    let done = p.structured["status"] == "completed";
                    emit(out, &p.structured);
                    if done { 0 } else { 1 }
                }
                Err(e) => {
                    let _ = writeln!(out, "mcp-lab: {e}");
                    1
                }
            }
        }
        Some("reconcile") => emit_list(out, infrastructure::infrastructure_reconcile()),
        Some("register") => infra_register(out, parsed),
        _ => missing(
            out,
            "infra <status|docker|targets|register|policy|plan|confirm|recover|execute|reconcile>",
        ),
    }
}

fn backup(out: &mut impl Write, fixture: &Fixture<'_>, parsed: &Parsed, writable: bool) -> i32 {
    match parsed.pos_at(0) {
        Some("list") => emit_list_obj(
            out,
            lab::lab_backup(fixture.root(), false, "list", None, false),
        ),
        Some("verify") => emit_obj(
            out,
            lab::lab_backup(fixture.root(), false, "verify", parsed.pos_at(1), false),
        ),
        Some("create") => emit_obj(
            out,
            lab::lab_backup(fixture.root(), writable, "create", None, false),
        ),
        Some("restore") => {
            let Some(path) = parsed.pos_at(1) else {
                return missing(out, "backup restore path");
            };
            emit_obj(
                out,
                lab::lab_backup(fixture.root(), writable, "restore", Some(path), true),
            )
        }
        Some("restore-beads") => {
            let (Some(path), Some(workspace)) = (parsed.pos_at(1), parsed.flag("--workspace-id"))
            else {
                return missing(out, "backup restore-beads path --workspace-id");
            };
            emit_obj(
                out,
                lab::lab_restore_beads(
                    fixture,
                    workspace,
                    path,
                    parsed.flag_bool("--beads-quiesced"),
                ),
            )
        }
        _ => missing(out, "backup <create|list|verify|restore|restore-beads>"),
    }
}

/// backup list prints the bare `backups` array in Python.
fn emit_list_obj(out: &mut impl Write, payload: Result<Payload, Failure>) -> i32 {
    match payload {
        Ok(p) => emit(out, &p.structured["backups"]),
        Err(e) => {
            let _ = writeln!(out, "mcp-lab: {e}");
            1
        }
    }
}

fn restore(out: &mut impl Write, fixture: &Fixture<'_>, parsed: &Parsed, writable: bool) -> i32 {
    let Some(backup) = parsed.pos_at(0) else {
        return missing(out, "restore backup");
    };
    emit_obj(
        out,
        lab::lab_backup(fixture.root(), writable, "restore", Some(backup), true),
    )
}

fn documents(out: &mut impl Write, parsed: &Parsed) -> i32 {
    match parsed.pos_at(0) {
        Some("collections") => emit_list(out, codebase_docs::documents_collections()),
        Some("list") => {
            let Some(collection) = parsed.pos_at(1) else {
                return missing(out, "documents list collection_id");
            };
            let path = parsed.pos_at(2).unwrap_or("");
            emit_list(out, codebase_docs::documents_list(collection, path))
        }
        Some("read") => {
            let (Some(collection), Some(path)) = (parsed.pos_at(1), parsed.pos_at(2)) else {
                return missing(out, "documents read collection_id path");
            };
            match codebase_docs::documents_read(collection, path) {
                Ok(p) => {
                    let _ = write!(out, "{}", p.structured["content"].as_str().unwrap_or(""));
                    0
                }
                Err(e) => {
                    let _ = writeln!(out, "mcp-lab: {e}");
                    1
                }
            }
        }
        _ => missing(out, "documents <collections|list|read>"),
    }
}

fn workspace(
    out: &mut impl Write,
    fixture: &Fixture<'_>,
    parsed: &Parsed,
    args: Vec<std::ffi::OsString>,
) -> i32 {
    match parsed.pos_at(0) {
        Some("list") => emit_list(out, inventory::workspace_list(fixture)),
        Some("add") => workspace_cli::run(args.into_iter().skip(1)),
        Some("rename") => {
            let (Some(id), Some(name)) = (parsed.pos_at(1), parsed.pos_at(2)) else {
                return missing(out, "workspace rename workspace_id name");
            };
            let Some(confirm) = parsed.flag("--confirm-name") else {
                return missing(out, "workspace rename --confirm-name");
            };
            let request = req!(
                out,
                inventory::Rename,
                json!({"workspace_id": id, "name": name, "confirm_name": confirm})
            );
            emit_obj(out, inventory::workspace_rename(fixture, &request))
        }
        Some("repair") => {
            let (Some(id), Some(destination)) = (parsed.pos_at(1), parsed.pos_at(2)) else {
                return missing(out, "workspace repair workspace_id destination");
            };
            match parsed.flag("--confirm-preview") {
                None => {
                    let request = req!(
                        out,
                        extras::RepairPreviewRequest,
                        json!({"workspace_id": id, "destination": destination})
                    );
                    emit_obj(out, extras::workspace_repair_preview(fixture, &request))
                }
                Some(sha) => {
                    let request = req!(
                        out,
                        extras::RepairRequest,
                        json!({
                            "workspace_id": id,
                            "destination": destination,
                            "preview_sha256": sha,
                            "confirmed": true,
                            "allow_unverified": parsed.flag_bool("--allow-unverified"),
                        })
                    );
                    emit_obj(out, extras::workspace_repair(fixture, &request))
                }
            }
        }
        Some("store-migrate") => {
            let Some(id) = parsed.pos_at(1) else {
                return missing(out, "workspace store-migrate workspace_id");
            };
            match parsed.flag("--confirm-preview") {
                None => emit_obj(out, store_migration::preview(fixture, id)),
                Some(sha) => {
                    let request = req!(
                        out,
                        extras::StoreMigrateRequest,
                        json!({"workspace_id": id, "preview_sha256": sha, "confirmed": true})
                    );
                    emit_obj(out, extras::workspace_store_migrate(fixture, &request))
                }
            }
        }
        Some("store-rollback") => {
            let Some(id) = parsed.pos_at(1) else {
                return missing(out, "workspace store-rollback workspace_id");
            };
            emit_obj(
                out,
                extras::workspace_migration_rollback(fixture, id, parsed.flag_bool("--confirm")),
            )
        }
        Some("store-status") => {
            let Some(id) = parsed.pos_at(1) else {
                return missing(out, "workspace store-status workspace_id");
            };
            match migration_receipt::status(fixture, id) {
                Ok(p) => emit(out, &p.structured),
                Err(_) => emit(out, &json!({"status": "not migrated", "workspace_id": id})),
            }
        }
        Some("remove") => {
            let Some(id) = parsed.pos_at(1) else {
                return missing(out, "workspace remove workspace_id");
            };
            match parsed.flag("--confirm-name") {
                None => emit_obj(out, inventory::workspace_unregister_preview(fixture, id)),
                Some(confirm) => {
                    let request = req!(
                        out,
                        extras::UnregisterRequest,
                        json!({"workspace_id": id, "confirm_name": confirm})
                    );
                    emit_obj(out, extras::workspace_unregister(fixture, &request))
                }
            }
        }
        _ => missing(
            out,
            "workspace <list|add|rename|repair|store-migrate|store-rollback|store-status|remove>",
        ),
    }
}

fn project(out: &mut impl Write, fixture: &Fixture<'_>, parsed: &Parsed) -> i32 {
    match parsed.pos_at(0) {
        Some("attach") => {
            let Some(name) = parsed.pos_at(1) else {
                return missing(out, "project attach name");
            };
            let path = parsed.flag("--path").unwrap_or("");
            let request = req!(
                out,
                project_catalog::Attach,
                json!({"name": name, "path": path})
            );
            emit_obj(out, project_catalog::attach(fixture, &request))
        }
        Some("list") => emit_list(out, inventory::project_list(fixture)),
        Some("git") => project_git(out, fixture, parsed),
        Some("import") => {
            let (Some(name), Some(source)) = (parsed.pos_at(1), parsed.pos_at(2)) else {
                return missing(out, "project import name source");
            };
            let request = req!(
                out,
                extras::ImportRequest,
                json!({
                    "name": name,
                    "source": source,
                    "destination": parsed.flag("--destination"),
                    "branch": parsed.flag("--branch"),
                    "confirmed": parsed.flag_bool("--confirm"),
                })
            );
            emit_obj(out, extras::project_import(fixture, &request))
        }
        Some("move") => {
            let (Some(id), Some(destination)) = (parsed.pos_at(1), parsed.pos_at(2)) else {
                return missing(out, "project move workspace_id destination");
            };
            let request = req!(
                out,
                extras::MoveRequest,
                json!({
                    "workspace_id": id,
                    "destination": destination,
                    "confirmed": parsed.flag_bool("--confirm"),
                })
            );
            emit_obj(out, extras::project_move(fixture, &request))
        }
        Some("show") => {
            let Some(id) = parsed.pos_at(1) else {
                return missing(out, "project show project_id");
            };
            emit_obj(out, projects_cli::project_show(fixture, id))
        }
        Some("github") => {
            let (Some(id), Some(section)) = (parsed.pos_at(1), parsed.pos_at(2)) else {
                return missing(out, "project github project_id section");
            };
            let limit = parsed
                .flag("--limit")
                .and_then(|v| v.parse::<u16>().ok())
                .unwrap_or(20);
            emit_obj(
                out,
                projects_cli::project_github(fixture, id, section, limit),
            )
        }
        _ => missing(out, "project <attach|list|show|github|git|import|move>"),
    }
}

fn project_git(out: &mut impl Write, fixture: &Fixture<'_>, parsed: &Parsed) -> i32 {
    match parsed.pos_at(1) {
        Some("inspect") => {
            let Some(id) = parsed.pos_at(2) else {
                return missing(out, "project git inspect workspace_id");
            };
            emit_obj(out, extras::project_git_inspect(fixture, id))
        }
        Some("branches") => {
            let Some(id) = parsed.pos_at(2) else {
                return missing(out, "project git branches workspace_id");
            };
            emit_obj(out, project_catalog::branches(fixture, id))
        }
        Some("history") => {
            let Some(id) = parsed.pos_at(2) else {
                return missing(out, "project git history workspace_id");
            };
            let limit = parsed
                .flag("--limit")
                .and_then(|v| v.parse::<u16>().ok())
                .unwrap_or(20);
            let path = parsed.flag("--path");
            let mut map = serde_json::Map::new();
            map.insert("limit".into(), json!(limit));
            if let Some(path) = path {
                map.insert("path".into(), json!(path));
            }
            let query = match project_catalog::HistoryQuery::parse(&map) {
                Ok(query) => query,
                Err(error) => {
                    let _ = writeln!(out, "mcp-lab: {error}");
                    return 1;
                }
            };
            emit_obj(out, project_catalog::history(fixture, id, query))
        }
        Some("remotes") => {
            let Some(id) = parsed.pos_at(2) else {
                return missing(out, "project git remotes workspace_id");
            };
            emit_obj(out, project_catalog::remotes(fixture, id))
        }
        Some("validate") => {
            let Some(id) = parsed.pos_at(2) else {
                return missing(out, "project git validate workspace_id");
            };
            emit_obj(out, project_catalog::validate(fixture, id))
        }
        Some("compare") => {
            let (Some(target), Some(source)) = (parsed.pos_at(2), parsed.pos_at(3)) else {
                return missing(out, "project git compare target source");
            };
            let request = req!(
                out,
                extras::CompareRequest,
                json!({
                    "target_workspace_id": target,
                    "source_workspace_id": source,
                    "target_branch": parsed.flag("--target-branch").unwrap_or("HEAD"),
                    "source_branch": parsed.flag("--source-branch").unwrap_or("HEAD"),
                })
            );
            emit_obj(out, extras::project_git_compare(fixture, &request))
        }
        Some("merge-preview") => {
            let (Some(target), Some(source)) = (parsed.pos_at(2), parsed.pos_at(3)) else {
                return missing(out, "project git merge-preview target source");
            };
            let request = req!(
                out,
                extras::MergePreviewRequest,
                json!({
                    "target_workspace_id": target,
                    "source_workspace_id": source,
                    "target_branch": parsed.flag("--target-branch").unwrap_or("HEAD"),
                    "source_branch": parsed.flag("--source-branch").unwrap_or("HEAD"),
                    "destination": parsed.flag("--destination"),
                    "strategy": parsed.flag("--strategy").unwrap_or("refuse"),
                    "branch": parsed.flag("--branch"),
                })
            );
            emit_obj(out, extras::project_git_merge_preview(fixture, &request))
        }
        Some("merge-apply") => {
            let Some(plan_id) = parsed.pos_at(2) else {
                return missing(out, "project git merge-apply plan_id");
            };
            emit_obj(
                out,
                extras::project_git_merge_apply(fixture, plan_id, parsed.flag_bool("--confirm")),
            )
        }
        _ => missing(
            out,
            "project git <inspect|branches|history|remotes|validate|compare|merge-preview|merge-apply>",
        ),
    }
}

fn codebase(out: &mut impl Write, fixture: &Fixture<'_>, parsed: &Parsed) -> i32 {
    match parsed.pos_at(0) {
        Some("index") => {
            let Some(id) = parsed.pos_at(1) else {
                return missing(out, "codebase index workspace_id");
            };
            let coverage = parsed.flag_list("--coverage-path");
            if coverage.is_empty() {
                return missing(out, "codebase index --coverage-path");
            }
            let mode = parsed.flag("--mode").unwrap_or("fast");
            match codebase_docs::codebase_index(fixture, id, "unknown", coverage, mode, false) {
                Ok(p) => emit(out, &json!({"status": "indexed", "receipt": p.structured})),
                Err(e) => {
                    let _ = writeln!(out, "mcp-lab: {e}");
                    1
                }
            }
        }
        Some("status") => {
            let Some(id) = parsed.pos_at(1) else {
                return missing(out, "codebase status workspace_id");
            };
            let coverage = parsed.flag_list("--coverage-path");
            let require_fresh = parsed.flag_bool("--require-fresh");
            if require_fresh && coverage.is_empty() {
                let _ = writeln!(
                    out,
                    "mcp-lab: --require-fresh needs at least one --coverage-path"
                );
                return 2;
            }
            match codebase_docs::codebase_status(
                fixture,
                id,
                if coverage.is_empty() {
                    None
                } else {
                    Some(coverage)
                },
            ) {
                Ok(p) => {
                    let fresh = p.structured["fresh"] == true;
                    emit(out, &p.structured);
                    if require_fresh && !fresh { 2 } else { 0 }
                }
                Err(e) => {
                    let _ = writeln!(out, "mcp-lab: {e}");
                    1
                }
            }
        }
        _ => missing(out, "codebase <index|status>"),
    }
}

fn openspec(out: &mut impl Write, fixture: &Fixture<'_>, parsed: &Parsed) -> i32 {
    let workspace_id = match parsed.flag("--workspace-id") {
        Some(id) => id,
        None => return missing(out, "openspec --workspace-id"),
    };
    match parsed.pos_at(0) {
        Some("list") => {
            let mut args = serde_json::Map::new();
            args.insert("workspace_id".into(), json!(workspace_id));
            if parsed.flag_bool("--specs") {
                args.insert("specs".into(), json!(true));
            }
            args.insert(
                "sort".into(),
                json!(parsed.flag("--sort").unwrap_or("recent")),
            );
            emit_native(
                out,
                openspec_native::call(fixture, openspec_native::Tool::List, Value::Object(args)),
            )
        }
        Some("show") => {
            let Some(item) = parsed.pos_at(1) else {
                return missing(out, "openspec show item");
            };
            let mut args = serde_json::Map::new();
            args.insert("workspace_id".into(), json!(workspace_id));
            args.insert("item".into(), json!(item));
            if let Some(ty) = parsed.flag("--type") {
                args.insert("type".into(), json!(ty));
            }
            emit_native(
                out,
                openspec_native::call(fixture, openspec_native::Tool::Show, Value::Object(args)),
            )
        }
        Some("validate") => {
            let Some(item) = parsed.pos_at(1) else {
                return missing(out, "openspec validate item");
            };
            let mut args = serde_json::Map::new();
            args.insert("workspace_id".into(), json!(workspace_id));
            args.insert("item".into(), json!(item));
            emit_native(
                out,
                openspec_native::call(
                    fixture,
                    openspec_native::Tool::Validate,
                    Value::Object(args),
                ),
            )
        }
        Some("archive") => {
            let Some(change) = parsed.pos_at(1) else {
                return missing(out, "openspec archive change");
            };
            if !parsed.flag_bool("--confirm") {
                let _ = writeln!(
                    out,
                    "mcp-lab: OpenSpec archive merges delta specs and moves the change; review the registered workspace and pass --confirm"
                );
                return 2;
            }
            let request = req!(
                out,
                extras::ArchiveRequest,
                json!({"workspace_id": workspace_id, "change": change, "confirmed": true})
            );
            emit_obj(out, extras::openspec_archive(fixture, &request))
        }
        _ => missing(out, "openspec <list|show|validate|archive>"),
    }
}

/// Native OpenSpec commands emit captured stdout/stderr and the return code.
fn emit_native(out: &mut impl Write, result: Result<Payload, Failure>) -> i32 {
    match result {
        Ok(p) => {
            let stdout = p.structured["stdout"].as_str().unwrap_or("");
            let stderr = p.structured["stderr"].as_str().unwrap_or("");
            let _ = write!(out, "{stdout}");
            let _ = write!(io::stderr(), "{stderr}");
            p.structured["returncode"].as_i64().unwrap_or(0) as i32
        }
        Err(e) => {
            let _ = writeln!(out, "mcp-lab: {e}");
            1
        }
    }
}

/// `components <list|install|health|activate|rollback>` against the checkout root.
fn components(out: &mut impl Write, parsed: &Parsed, project_root: &std::path::Path) -> i32 {
    match parsed.pos_at(0) {
        Some("list") => emit_list(out, artifacts::component_inventory(project_root)),
        Some("install") => {
            let Some(component) = parsed.pos_at(1) else {
                return missing(out, "components install component");
            };
            match artifacts::install_component(project_root, component, parsed.flag("--version")) {
                Ok(binary) => {
                    let _ = writeln!(
                        out,
                        "Installed candidate: {component} -> {}",
                        binary.display()
                    );
                    let _ = writeln!(
                        out,
                        "The candidate is not activated or qualified by installation alone."
                    );
                    0
                }
                Err(e) => {
                    let _ = writeln!(out, "mcp-lab: {e}");
                    1
                }
            }
        }
        Some("health") => {
            let component = parsed.pos_at(1).unwrap_or("beads");
            let ids: Vec<&str> = match parsed.pos_at(1) {
                Some(_) => vec![component],
                None => vec!["beads", "openspec", "codebase-memory"],
            };
            let mut results = Vec::new();
            let mut healthy = true;
            for id in ids {
                match artifacts::component_health(project_root, id, None) {
                    Ok(value) => {
                        healthy &= value["status"] == "healthy";
                        results.push(value);
                    }
                    Err(e) => {
                        let _ = writeln!(out, "mcp-lab: {e}");
                        return 1;
                    }
                }
            }
            emit(out, &Value::Array(results));
            if healthy { 0 } else { 1 }
        }
        Some("activate") => {
            let (Some(component), Some(version)) = (parsed.pos_at(1), parsed.flag("--version"))
            else {
                return missing(out, "components activate component --version");
            };
            if !parsed.flag_bool("--confirm") {
                let _ = writeln!(
                    out,
                    "mcp-lab: component activation requires explicit confirmation"
                );
                return 2;
            }
            match artifacts::activate_component(project_root, component, version, true) {
                Ok(value) => emit(out, &value),
                Err(e) => {
                    let _ = writeln!(out, "mcp-lab: {e}");
                    1
                }
            }
        }
        Some("rollback") => {
            let Some(component) = parsed.pos_at(1) else {
                return missing(out, "components rollback component");
            };
            if !parsed.flag_bool("--confirm") {
                let _ = writeln!(
                    out,
                    "mcp-lab: component rollback requires explicit confirmation"
                );
                return 2;
            }
            match artifacts::rollback_component(project_root, component, true) {
                Ok(value) => emit(out, &value),
                Err(e) => {
                    let _ = writeln!(out, "mcp-lab: {e}");
                    1
                }
            }
        }
        _ => missing(out, "components <list|install|health|activate|rollback>"),
    }
}

/// `bootstrap` installs the full developer profile.
fn bootstrap(out: &mut impl Write, project_root: &std::path::Path) -> i32 {
    match artifacts::bootstrap(project_root) {
        Ok(value) => {
            let _ = writeln!(
                out,
                "Superpowers remains agent-side and is not installed as a daemon."
            );
            emit(out, &value);
            let _ = writeln!(
                out,
                "Installation does not imply native qualification or activation."
            );
            0
        }
        Err(e) => {
            let _ = writeln!(out, "mcp-lab: {e}");
            1
        }
    }
}

/// `infra register name --provider ... --endpoint ... --operation ...`
fn infra_register(out: &mut impl Write, parsed: &Parsed) -> i32 {
    let (Some(name), Some(provider), Some(endpoint)) = (
        parsed.pos_at(0),
        parsed.flag("--provider"),
        parsed.flag("--endpoint"),
    ) else {
        return missing(out, "infra register name --provider --endpoint");
    };
    let operations = parsed.flag_list("--operation");
    if operations.is_empty() {
        return missing(out, "infra register --operation");
    }
    emit_obj(
        out,
        infrastructure::infrastructure_register(
            name,
            provider,
            endpoint,
            parsed.flag("--host-key-sha256"),
            parsed.flag("--credential-ref"),
            &operations,
        ),
    )
}
fn unported(out: &mut impl Write, command: &str) -> i32 {
    let _ = writeln!(out, "mcp-lab: {command} is not yet Rust-native");
    2
}

/// Compose lifecycle commands: dispatch each to `deploy` and emit the status object.
fn deploy_cli(out: &mut impl Write, command: &str, parsed: &Parsed) -> i32 {
    let root = std::env::var("MCP_LAB_ROOT")
        .map(PathBuf::from)
        .unwrap_or_else(|_| std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")));
    let runner = &deploy::RealRunner;
    match command {
        "install" => match deploy::install(runner, &root, parsed.flag_bool("--skip-build")) {
            Ok(value) => {
                emit(out, &value);
                let _ = writeln!(
                    out,
                    "mcp-lab: deployment ready.\n  MCP client stdio: docker compose exec -T mcp mcp-lab server run\n  ChatGPT tunnel:   bind the official tunnel-client to that command\n  Operator CLI:     ./mcp-lab status | doctor | logs | backup create <path>"
                );
                0
            }
            Err(e) => {
                let _ = writeln!(out, "mcp-lab: {e}");
                1
            }
        },
        "start" => match deploy::start(runner, &root) {
            Ok(()) => {
                emit(out, &json!({"status": "started"}));
                0
            }
            Err(e) => {
                let _ = writeln!(out, "mcp-lab: {e}");
                1
            }
        },
        "stop" => match deploy::stop(runner, &root) {
            Ok(()) => {
                emit(out, &json!({"status": "stopped"}));
                0
            }
            Err(e) => {
                let _ = writeln!(out, "mcp-lab: {e}");
                1
            }
        },
        "restart" => match deploy::restart(runner, &root) {
            Ok(()) => {
                emit(out, &json!({"status": "restarted"}));
                0
            }
            Err(e) => {
                let _ = writeln!(out, "mcp-lab: {e}");
                1
            }
        },
        "update" => match deploy::update(
            runner,
            &root,
            parsed.flag_bool("--include-broker"),
            parsed.flag("--expected-head"),
        ) {
            Ok(()) => {
                emit(out, &json!({"status": "updated"}));
                0
            }
            Err(e) => {
                let _ = writeln!(out, "mcp-lab: {e}");
                1
            }
        },
        "logs" => {
            let tail = parsed
                .flag("--tail")
                .and_then(|v| v.parse::<i64>().ok())
                .unwrap_or(200);
            match deploy::logs(
                runner,
                &root,
                parsed.flag("--service"),
                tail,
                parsed.flag_bool("--follow"),
            ) {
                Ok(()) => 0,
                Err(e) => {
                    let _ = writeln!(out, "mcp-lab: {e}");
                    1
                }
            }
        }
        "uninstall" => {
            let purge = parsed.flag_bool("--purge");
            match deploy::uninstall(runner, &root, purge, parsed.flag_bool("--confirm")) {
                Ok(()) => {
                    emit(out, &json!({"status": "uninstalled", "purged": purge}));
                    0
                }
                Err(e) => {
                    let _ = writeln!(out, "mcp-lab: {e}");
                    1
                }
            }
        }
        _ => unported(out, command),
    }
}

fn missing(out: &mut impl Write, usage: &str) -> i32 {
    let _ = writeln!(out, "mcp-lab: missing arguments; usage: {usage}");
    2
}

/// Host-terminal daemon: read JSON requests from stdin, run each against the
/// host terminal transport and write the JSON response to stdout.
fn host_terminal_cli(out: &mut impl Write) -> i32 {
    let stdin = std::io::stdin();
    for line in stdin.lock().lines() {
        let line = match line {
            Ok(line) => line,
            Err(_) => break,
        };
        if line.trim().is_empty() {
            continue;
        }
        match crate::infrastructure::host_terminal_from_json(&line) {
            Ok(json) => {
                let _ = writeln!(out, "{json}");
            }
            Err(error) => {
                let _ = writeln!(out, "mcp-lab: {error}");
            }
        }
    }
    0
}

/// Owner self-update: run the Compose deployment update against MCP_LAB_ROOT.
fn self_update_cli() -> i32 {
    let root = std::env::var("MCP_LAB_ROOT")
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|_| {
            std::env::current_dir().unwrap_or_else(|_| std::path::PathBuf::from("."))
        });
    match crate::deploy::update_default(&root, false, None) {
        Ok(()) => 0,
        Err(error) => {
            eprintln!("mcp-lab: {error}");
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fixture::SCHEMA;
    use rusqlite::Connection;
    use std::os::unix::fs::PermissionsExt;
    use std::path::PathBuf;

    fn hermetic_dir() -> PathBuf {
        let path = std::env::temp_dir().join(format!("mcp-lab-cli-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir(&path).unwrap();
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o700)).unwrap();
        path
    }

    fn seed_db(dir: &std::path::Path, workspace: Option<(&str, &str)>) {
        for name in [
            "workspace-snapshot.sqlite3",
            crate::fixture::WRITABLE_DATABASE,
        ] {
            let db = Connection::open(dir.join(name)).unwrap();
            db.pragma_update(None, "user_version", SCHEMA).unwrap();
            db.execute_batch(
                "CREATE TABLE workspaces(id TEXT PRIMARY KEY, name TEXT, name_key TEXT, root_path TEXT, created_at TEXT);
                 CREATE TABLE workflow_runs(id TEXT PRIMARY KEY, status TEXT);",
            )
            .unwrap();
            if let Some((id, name)) = workspace {
                db.execute(
                    "INSERT INTO workspaces(id, name, name_key, root_path, created_at) VALUES (?1, ?2, ?3, ?4, ?5)",
                    rusqlite::params![id, name, name, "/tmp/x", "2026-01-01T00:00:00Z"],
                )
                .unwrap();
            }
            drop(db);
            std::fs::set_permissions(dir.join(name), std::fs::Permissions::from_mode(0o600))
                .unwrap();
        }
        std::fs::set_permissions(
            dir.join("workspace-snapshot.sqlite3"),
            std::fs::Permissions::from_mode(0o600),
        )
        .unwrap();
    }

    fn run(args: &[&str], dir: &std::path::Path) -> (i32, String) {
        let mut out = Vec::new();
        let code = dispatch_to(
            args.iter().map(|s| std::ffi::OsString::from(*s)).collect(),
            dir,
            &mut out,
        );
        (code, String::from_utf8(out).unwrap())
    }

    #[test]
    fn status_reports_ready_against_a_seeded_state() {
        let dir = hermetic_dir();
        seed_db(&dir, None);
        let (code, text) = run(&["status"], &dir);
        assert_eq!(code, 0);
        let value: Value = serde_json::from_str(&text).unwrap();
        assert_eq!(value["state_status"], "ready");
        assert_eq!(value["product"], "MCP Lab");
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn doctor_reports_fixed_host_and_state_indicators() {
        let dir = hermetic_dir();
        let (code, text) = run(&["doctor"], &dir);
        assert_eq!(code, 0);
        let value: Value = serde_json::from_str(&text).unwrap();
        assert!(value["os"].is_string());
        assert!(value["docker_cli"].is_boolean());
        assert!(value["state_directory"].is_string());
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn workspace_list_prints_the_bare_array() {
        let dir = hermetic_dir();
        seed_db(
            &dir,
            Some(("a1b2c3d4-0000-4000-8000-000000000001", "alpha")),
        );
        let (code, text) = run(&["workspace", "list"], &dir);
        assert_eq!(code, 0);
        let value: Value = serde_json::from_str(&text).unwrap();
        assert!(value.is_array());
        assert_eq!(value[0]["name"], "alpha");
        std::fs::remove_dir_all(&dir).ok();
    }

    /// A migration-ready fixture: registered workspace with an OpenSpec store
    /// below the fixture and a private `state` directory, plus the tables the
    /// preview/apply paths query.
    fn seed_migration_fixture(dir: &std::path::Path, id: &str) {
        for name in [
            "workspace-snapshot.sqlite3",
            crate::fixture::WRITABLE_DATABASE,
        ] {
            let db = Connection::open(dir.join(name)).unwrap();
            db.pragma_update(None, "user_version", SCHEMA).unwrap();
            db.execute_batch(
                "CREATE TABLE workspaces(id TEXT PRIMARY KEY, name TEXT, name_key TEXT, root_path TEXT, created_at TEXT);
                 CREATE TABLE workflow_runs(id TEXT PRIMARY KEY, status TEXT, payload TEXT);
                 CREATE TABLE workspace_bindings(workspace_id TEXT PRIMARY KEY, private_specs INTEGER);",
            )
            .unwrap();
            db.execute(
                "INSERT INTO workspaces(id, name, name_key, root_path, created_at) VALUES (?1, ?2, ?3, ?4, ?5)",
                rusqlite::params![
                    id,
                    "alpha",
                    "alpha",
                    dir.join("ws").to_str().unwrap(),
                    "2026-01-01T00:00:00Z"
                ],
            )
            .unwrap();
            drop(db);
            std::fs::set_permissions(dir.join(name), std::fs::Permissions::from_mode(0o600))
                .unwrap();
        }
        let ws = dir.join("ws");
        std::fs::create_dir_all(ws.join("openspec").join("changes")).unwrap();
        std::fs::write(ws.join("openspec").join("changes").join("a.md"), b"fixture").unwrap();
        let state = dir.join("state");
        std::fs::create_dir(&state).unwrap();
        std::fs::set_permissions(&state, std::fs::Permissions::from_mode(0o700)).unwrap();
    }

    #[test]
    fn parse_strips_dashes_and_flag_lookup_matches_the_stored_key() {
        let parsed = parse(&[
            std::ffi::OsString::from("--confirm-preview"),
            std::ffi::OsString::from("abc"),
            std::ffi::OsString::from("--confirm"),
        ]);
        assert_eq!(parsed.flag("--confirm-preview"), Some("abc"));
        assert!(parsed.flag_bool("--confirm"));
        assert_eq!(parsed.flag("--confirm"), Some(""));
        assert!(!parsed.flag_bool("--nope"));
    }

    #[test]
    fn store_rollback_confirm_flag_engages_the_confirm_path() {
        let dir = hermetic_dir();
        let id = "a1b2c3d4-0000-4000-8000-000000000001";
        seed_migration_fixture(&dir, id);
        // Without --confirm the command refuses at the confirmation gate.
        let (code, text) = run(&["workspace", "store-rollback", id], &dir);
        assert_eq!(code, 1);
        assert!(text.contains("requires explicit confirmation"), "{text}");
        // With --confirm the gate is passed and a later, different outcome runs.
        let (code, text) = run(&["workspace", "store-rollback", id, "--confirm"], &dir);
        assert_eq!(code, 1);
        assert!(!text.contains("requires explicit confirmation"), "{text}");
        assert!(text.contains("no recorded migration"), "{text}");
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn store_migrate_confirm_preview_flag_engages_the_confirm_path() {
        let dir = hermetic_dir();
        let id = "a1b2c3d4-0000-4000-8000-000000000001";
        seed_migration_fixture(&dir, id);
        // Preview (no flag) reports a previewed plan and exposes the digest.
        let (code, text) = run(&["workspace", "store-migrate", id], &dir);
        assert_eq!(code, 0);
        let preview: Value = serde_json::from_str(&text).unwrap();
        assert_eq!(preview["status"], "previewed");
        let sha = preview["preview_sha256"].as_str().unwrap().to_owned();
        // The same argv with --confirm-preview migrates instead of previewing.
        let (code, text) = run(
            &["workspace", "store-migrate", id, "--confirm-preview", &sha],
            &dir,
        );
        assert_eq!(code, 0);
        let migrated: Value = serde_json::from_str(&text).unwrap();
        assert_eq!(migrated["status"], "migrated");
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn unknown_flags_do_not_engage_confirm_paths() {
        let dir = hermetic_dir();
        let id = "a1b2c3d4-0000-4000-8000-000000000001";
        seed_migration_fixture(&dir, id);
        // An unknown flag must not satisfy store-rollback's --confirm gate.
        let (code, text) = run(&["workspace", "store-rollback", id, "--nope"], &dir);
        assert_eq!(code, 1);
        assert!(text.contains("requires explicit confirmation"), "{text}");
        std::fs::remove_dir_all(&dir).ok();
    }
}
