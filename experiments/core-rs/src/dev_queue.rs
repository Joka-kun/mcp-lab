//! The closed-fixture stdio dispatcher; no scheduler, launch, or live registry.
use std::{
    path::Path,
    time::{Duration, Instant},
};

use jiff::{Timestamp, fmt::temporal::DateTimePrinter, tz::Offset};
use serde::Serialize;
use serde_json::{Map, Value};

use crate::{
    Failure, Payload,
    broker_health::{self, HealthError},
    capacity::{self, GlobalSlots},
    fixture::Fixture,
    queue_ledger::{self, Snapshot, Unavailable},
    resource_report::observe_validated_snapshot,
    scoped_queue::{self, View},
};

#[derive(Debug)]
pub(super) struct QueueError(&'static str);

impl std::fmt::Display for QueueError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(self.0)
    }
}

impl std::error::Error for QueueError {}

fn unavailable() -> Failure {
    QueueError("invalid or unavailable closed queue fixture").into()
}

const BUSY: &str = "MCP Lab state is busy with maintenance or active operations";

fn domain(error: Failure) -> Failure {
    if error
        .downcast_ref::<rusqlite::Error>()
        .is_some_and(|error| {
            matches!(
                error.sqlite_error_code(),
                Some(rusqlite::ErrorCode::DatabaseBusy | rusqlite::ErrorCode::DatabaseLocked)
            )
        })
    {
        return QueueError(BUSY).into();
    }
    // All dynamic paths, SQLite details and operator arguments stay private.
    const SAFE: &[&str] = &[
        "queue cursor does not match this workspace and HEAD",
        "queue changed since the cursor was issued; restart paging",
        "invalid queue cursor",
        "unknown or unavailable registered workspace",
        "capacity requires workspace_id and does not support paging",
        "MCP_LAB_TEST_PROFILES_JSON must define bounded operator-approved profiles",
        "MCP_LAB_TEST_PROFILES_JSON is not valid JSON",
        "MCP_LAB_TEST_PROFILES_JSON must be a non-empty profile object",
        "all language worker images must be sha256-pinned image IDs",
        "language worker profiles conflict with MCP_LAB_TEST_PROFILES_JSON",
        "test profile IDs must be lowercase kebab-case",
        "test profile must contain worker_image and check",
        "memory_bytes must be a positive integer",
        "cpus must be a positive finite number in the fixture range",
        "timeout_seconds must be an integer in 1..3600",
        "invalid worker image",
        "invalid check argv",
        "choose a trusted absolute executable in the worker image",
        "MCP_LAB_DEFAULT_TEST_PROFILE must name a configured profile",
        "workspace test profile map exceeds its configuration limit",
        "workspace test profile map must be valid JSON",
        "workspace test profile map must be an object",
        "workspace test profile map requires canonical workspace IDs",
        "workspace test profile map must name approved profiles by canonical workspace ID",
    ];
    let message = error.to_string();
    SAFE.iter()
        .find(|msg| **msg == message)
        .map_or_else(unavailable, |msg| QueueError(msg).into())
}

enum Route {
    Global,
    Scoped {
        workspace: String,
        view: View,
        cursor: Option<String>,
        limit: i64,
    },
    Capacity(capacity::Request),
}

fn parse(mut args: Map<String, Value>) -> Result<Route, QueueError> {
    let mut optional = |key, error| match args.remove(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(value)) => Ok(Some(value)),
        _ => Err(QueueError(error)),
    };
    let workspace_id = optional(
        "workspace_id",
        "workspace_id: Input should be a valid string",
    )?;
    let cursor = optional("cursor", "cursor: Input should be a valid string")?;
    let limit = match args.remove("limit") {
        None => 20,
        Some(Value::Number(value)) if value.is_i64() || value.is_u64() => {
            if let Some(value) = value.as_i64().filter(|v| (1..=100).contains(v)) {
                value
            } else {
                return Err(QueueError("limit: expected an integer from 1 to 100"));
            }
        }
        _ => return Err(QueueError("limit: Input should be a valid integer")),
    };
    let view = match args.remove("view") {
        None => "candidates".to_owned(),
        Some(Value::String(view)) => view,
        _ => {
            return Err(QueueError(
                "view: expected candidates, unfinished or capacity",
            ));
        }
    };
    // FastMCP ignores undeclared arguments to this tool. Do not retain extras.
    if view == "capacity" {
        if workspace_id.is_none() || cursor.is_some() || limit != 20 {
            return Err(QueueError(
                "capacity requires workspace_id and does not support paging",
            ));
        }
        if workspace_id.as_ref().is_some_and(|id| blank(id)) {
            return Err(QueueError("a registered workspace ID is required"));
        }
        return Ok(Route::Capacity(capacity::Request {
            workspace_id,
            cursor,
            limit,
        }));
    }
    let view = match view.as_str() {
        "candidates" => View::Candidates,
        "unfinished" => View::Unfinished,
        _ => {
            return Err(QueueError(
                "view: expected candidates, unfinished or capacity",
            ));
        }
    };
    match workspace_id {
        Some(id) if blank(&id) => Err(QueueError(
            "workspace_id must identify a registered workspace",
        )),
        Some(workspace) => Ok(Route::Scoped {
            workspace,
            view,
            cursor,
            limit,
        }),
        None if matches!(view, View::Unfinished) => {
            Err(QueueError("choose a workspace_id and a valid queue view"))
        }
        None if cursor.is_none() && limit == 20 => Ok(Route::Global),
        None => Err(QueueError("cursor and limit require workspace_id")),
    }
}

fn blank(id: &str) -> bool {
    id.chars()
        .all(|c| c.is_whitespace() || ('\x1c'..='\x1f').contains(&c))
}

fn broker(fixture: &Fixture<'_>) -> Result<Option<Value>, Failure> {
    match broker_health::capacity_payload(fixture, None) {
        Ok(value) => Ok(Some(value)),
        Err(HealthError::UnsafeEndpoint | HealthError::WrongPeer) => {
            Err(QueueError("unsafe fixture Broker endpoint").into())
        }
        Err(_) => Ok(None),
    }
}

fn sampled_at() -> Result<String, Failure> {
    let sampled = Timestamp::now();
    let nanos = sampled.subsec_nanosecond() / 1_000 * 1_000;
    let instant = Timestamp::new(sampled.as_second(), nanos)?;
    Ok(DateTimePrinter::new()
        .precision(Some(if nanos == 0 { 0 } else { 6 }))
        .timestamp_with_offset_to_string(&instant, Offset::UTC))
}

#[derive(Serialize)]
struct Overview {
    counts: Map<String, Value>,
    failure_counts: Map<String, Value>,
    queued: i64,
    running: i64,
    worker_capacity: u64,
    host_resource_slots: u64,
    broker_capacity: Option<Value>,
    effective_worker_capacity: u64,
    recent_runs: Vec<Value>,
}

fn global(fixture: &Fixture<'_>) -> Result<Payload, Failure> {
    let Snapshot {
        counts,
        failure_counts,
        queued,
        running,
        recent_runs,
    } = queue_ledger::read(fixture, Instant::now() + Duration::from_secs(2)).map_err(|error| {
        match error {
            Unavailable::Busy => QueueError(BUSY).into(),
            Unavailable::Deadline => QueueError("queue fixture read exceeded its deadline").into(),
            _ => unavailable(),
        }
    })?;
    let host = observe_validated_snapshot(fixture);
    let broker_capacity = broker(fixture)?
        .as_ref()
        .and_then(broker_health::public_capacity);
    let GlobalSlots {
        worker_capacity,
        host_resource_slots,
        effective_worker_capacity,
    } = capacity::global_slots(Some(&host), broker_capacity.as_ref());
    Payload::object(Overview {
        counts,
        failure_counts,
        queued,
        running,
        worker_capacity,
        host_resource_slots,
        broker_capacity,
        effective_worker_capacity,
        recent_runs,
    })
}

pub(super) fn read(
    path: &Path,
    enabled: bool,
    args: Map<String, Value>,
) -> Result<Payload, Failure> {
    let route = parse(args)?;
    if !enabled {
        return Err(QueueError("dev_queue requires an explicitly enabled closed fixture").into());
    }
    // Never open the writable fixture, production names, or an arbitrary
    // checkout; this root also bounds the only permitted Broker socket.
    let fixture = Fixture::open_queue_snapshot(path).map_err(|_| unavailable())?;
    match route {
        Route::Global => global(&fixture),
        Route::Scoped {
            workspace,
            view,
            cursor,
            limit,
        } => Payload::object(
            scoped_queue::read_registered(
                &fixture,
                &fixture,
                &workspace,
                view,
                cursor.as_deref(),
                limit,
            )
            .map_err(domain)?,
        ),
        Route::Capacity(request) => {
            let config = fixture
                .root()
                .optional_private_file("queue-operator.json", 384 * 1024)
                .map_err(|_| unavailable())?
                .map(|data| {
                    serde_json::from_slice::<capacity::Config>(&data)
                        .map_err(|_| QueueError("invalid fixture operator configuration"))
                })
                .transpose()?
                .unwrap_or_default();
            let prepared =
                capacity::prepare(&fixture, &fixture, &request, &config).map_err(domain)?;
            let stamp = sampled_at()?;
            let host = observe_validated_snapshot(&fixture);
            let reply = broker(&fixture)?;
            Payload::object(capacity::profile_view(
                &prepared,
                Some(&host),
                reply.as_ref(),
                Some(&stamp),
            )?)
        }
    }
}
