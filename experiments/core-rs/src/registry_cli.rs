//! Read-only operator commands on a pre-existing, explicitly selected registry.
//! No fixture mode, Python fallback, Broker dependency or checkout discovery.
use crate::{
    Failure, fixture::Directory, inventory, migration_receipt, observer::Registry, queue_ledger,
};
use rusqlite::Connection;
use serde::Serialize;
use serde_json::Value;
use std::{
    ffi::OsString,
    io::{self, BufWriter, Write},
};

const USAGE: &str = "usage: mcp-lab {workspace list | workspace store-status ID | project list | project show ID | workflow list [--limit N]}";
const UNAVAILABLE: &str =
    "mcp-lab: private registry unavailable; check MCP_LAB_STATE_DIR and maintenance status";

enum Read<'a> {
    Workspaces,
    StoreStatus(&'a str),
    Projects,
    Project(&'a str),
    Recent(u8),
}

#[derive(Serialize)]
#[serde(untagged)]
enum Output {
    // Workspace fields are declared in the operator JSON key order.
    Workspaces(Vec<inventory::Workspace>),
    Projects(Vec<inventory::OperatorProject>),
    Project(inventory::OperatorProject),
    Json(Value),
}

impl Read<'_> {
    fn query(&self, db: &Connection, root: &Directory) -> Result<Option<Output>, Failure> {
        let output = match self {
            Self::Workspaces => Output::Workspaces(inventory::operator_workspaces(db)?),
            Self::StoreStatus(id) => Output::Json(migration_receipt::status_value(root, id)?),
            Self::Projects => Output::Projects(
                inventory::projects(db)?
                    .into_iter()
                    .map(inventory::OperatorProject)
                    .collect(),
            ),
            Self::Project(id) => {
                return Ok(inventory::project_by_id(db, id)?
                    .map(inventory::OperatorProject)
                    .map(Output::Project));
            }
            Self::Recent(limit) => {
                Output::Json(Value::Array(queue_ledger::recent_runs(db, *limit)?))
            }
        };
        Ok(Some(output))
    }
}

fn print_json(mut value: Output) -> Result<(), Failure> {
    // Match the sorted, indented operator format, never the MCP envelope.
    if let Output::Json(value) = &mut value {
        value.sort_all_objects();
    }
    // Batch serializer writes instead of flushing every pretty-printed line.
    let mut stdout = BufWriter::new(io::stdout().lock());
    serde_json::to_writer_pretty(&mut stdout, &value)?;
    stdout.write_all(b"\n")?;
    stdout.flush()?;
    Ok(())
}

pub(super) fn run(command: OsString, args: impl Iterator<Item = OsString>) -> i32 {
    let raw = std::iter::once(command)
        .chain(args)
        .take(5)
        .collect::<Vec<_>>();
    let Some(argv) = raw
        .iter()
        .map(|arg| arg.to_str())
        .collect::<Option<Vec<_>>>()
    else {
        eprintln!("{USAGE}");
        return 2;
    };
    let operation = match argv.as_slice() {
        [_, "-h" | "--help"] | [_, "list" | "show", "-h" | "--help"] => {
            println!("{USAGE}");
            return 0;
        }
        ["workspace", "list"] => Read::Workspaces,
        ["workspace", "store-status", id] if !id.starts_with('-') => Read::StoreStatus(id),
        ["project", "list"] => Read::Projects,
        ["project", "show", id] if !id.starts_with('-') => Read::Project(id),
        ["workflow", "list"] => Read::Recent(20),
        ["workflow", "list", tail @ ..] => {
            let raw = match tail {
                ["--limit", value] => Some(*value),
                [opt] => opt.strip_prefix("--limit="),
                _ => None,
            };
            let Some(limit) = raw.and_then(|s| s.parse::<i64>().ok()) else {
                eprintln!("{USAGE}");
                return 2;
            };
            if !(1..=100).contains(&limit) {
                eprintln!("mcp-lab: --limit must be between 1 and 100");
                return 1;
            }
            Read::Recent(limit as u8)
        }
        _ => {
            eprintln!("{USAGE}");
            return 2;
        }
    };
    match Registry::configured()
        .and_then(|registry| registry.read(|db, root| operation.query(db, root)))
    {
        Ok(Some(value)) => {
            if print_json(value).is_ok() {
                return 0;
            }
            eprintln!("mcp-lab: could not write CLI output");
        }
        Ok(None) => eprintln!("mcp-lab: unknown project ID"),
        Err(error) => {
            if let Some(domain) = error.downcast_ref::<migration_receipt::StatusError>() {
                eprintln!("mcp-lab: {domain}");
            } else {
                eprintln!("{UNAVAILABLE}");
            }
        }
    }
    1
}
