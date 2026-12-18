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
    test_profiles::{self, ProfileError},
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
const DEADLINE: &str = "queue fixture read exceeded its deadline";

fn domain(error: Failure) -> Failure {
    if error.is::<ProfileError>() {
        return error;
    }
    if let Some(error) = error.downcast_ref::<rusqlite::Error>() {
        match error.sqlite_error_code() {
            Some(rusqlite::ErrorCode::DatabaseBusy | rusqlite::ErrorCode::DatabaseLocked) => {
                return QueueError(BUSY).into();
            }
            Some(rusqlite::ErrorCode::OperationInterrupted) => {
                return QueueError(DEADLINE).into();
            }
            _ => {}
        }
    }
    // All dynamic paths, SQLite details and operator arguments stay private.
    const SAFE: &[&str] = &[
        "queue cursor does not match this workspace and HEAD",
        "queue changed since the cursor was issued; restart paging",
        "invalid queue cursor",
        DEADLINE,
        "unknown or unavailable registered workspace",
        "capacity requires workspace_id and does not support paging",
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
    // The omitted view is a static default, not an owned string.
    let requested_view = args.remove("view");
    let view = match &requested_view {
        None => "candidates",
        Some(Value::String(view)) => view.as_str(),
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
        if workspace_id
            .as_ref()
            .is_some_and(|id| crate::python_text::is_blank(id))
        {
            return Err(QueueError("a registered workspace ID is required"));
        }
        return Ok(Route::Capacity(capacity::Request {
            workspace_id,
            cursor,
            limit,
        }));
    }
    let view = match view {
        "candidates" => View::Candidates,
        "unfinished" => View::Unfinished,
        _ => {
            return Err(QueueError(
                "view: expected candidates, unfinished or capacity",
            ));
        }
    };
    match workspace_id {
        Some(id) if crate::python_text::is_blank(&id) => Err(QueueError(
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

fn broker(fixture: &Fixture<'_>) -> Result<Option<Value>, Failure> {
    match broker_health::capacity_payload(fixture.root(), None) {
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
pub(super) struct Overview {
    pub(super) counts: Map<String, Value>,
    pub(super) failure_counts: Map<String, Value>,
    pub(super) queued: i64,
    pub(super) running: i64,
    pub(super) worker_capacity: u64,
    pub(super) host_resource_slots: u64,
    pub(super) broker_capacity: Option<Value>,
    pub(super) effective_worker_capacity: u64,
    pub(super) recent_runs: Vec<Value>,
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
            Unavailable::Deadline => QueueError(DEADLINE).into(),
            _ => unavailable(),
        }
    })?;
    let host = observe_validated_snapshot(fixture);
    let broker_capacity = broker(fixture)?.and_then(broker_health::public_capacity);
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
    if !enabled {
        return Err(QueueError("dev_queue requires an explicitly enabled closed fixture").into());
    }
    let route = parse(args)?;
    // Never open the writable fixture, production names, or an arbitrary
    // checkout; this root also bounds the only permitted Broker socket.
    let fixture = Fixture::open_rollback_snapshot(path).map_err(|_| unavailable())?;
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
            let config = test_profiles::read_config(&fixture)?;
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
            ))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn args(value: serde_json::Value) -> Map<String, Value> {
        serde_json::from_value(value).unwrap()
    }

    #[test]
    fn scoped_queue_preserves_deadline_and_redacts_sqlite_details() {
        for (code, expected) in [
            (rusqlite::ffi::SQLITE_INTERRUPT, DEADLINE),
            (rusqlite::ffi::SQLITE_BUSY, BUSY),
            (rusqlite::ffi::SQLITE_LOCKED, BUSY),
            (
                rusqlite::ffi::SQLITE_ERROR,
                "invalid or unavailable closed queue fixture",
            ),
        ] {
            let error = rusqlite::Error::SqliteFailure(
                rusqlite::ffi::Error::new(code),
                Some("private database path".to_owned()),
            );
            assert_eq!(domain(error.into()).to_string(), expected);
        }
        assert_eq!(domain(DEADLINE.into()).to_string(), DEADLINE);
        assert_eq!(
            domain("private database path".into()).to_string(),
            "invalid or unavailable closed queue fixture"
        );
    }

    #[test]
    fn parse_routes_global_scoped_and_capacity() {
        assert!(matches!(parse(args(json!({})).clone()), Ok(Route::Global)));
        let scoped = parse(args(json!({"workspace_id": "w", "view": "unfinished"})).clone());
        assert!(matches!(scoped, Ok(Route::Scoped { .. })));
        let capacity = parse(args(json!({"workspace_id": "w", "view": "capacity"})).clone());
        assert!(matches!(capacity, Ok(Route::Capacity(_))));
    }

    #[test]
    fn omitted_view_matches_explicit_candidates_without_changing_validation() {
        for input in [
            json!({}),
            json!({"view": "candidates"}),
            json!({"ignored": "extra"}),
        ] {
            assert!(matches!(parse(args(input)), Ok(Route::Global)));
        }
        for input in [
            json!({"workspace_id": "w"}),
            json!({"workspace_id": "w", "view": "candidates"}),
            json!({"workspace_id": "w", "view": "candidates", "limit": 20}),
        ] {
            assert!(matches!(
                parse(args(input)),
                Ok(Route::Scoped {
                    view: View::Candidates,
                    limit: 20,
                    cursor: None,
                    ..
                })
            ));
        }
        for view in [json!(null), json!(false), json!(1), json!([]), json!("")] {
            assert_eq!(
                parse(args(json!({"view": view}))).err().unwrap().0,
                "view: expected candidates, unfinished or capacity"
            );
        }
    }

    #[test]
    fn parse_rejects_capacity_paging_and_bad_limits() {
        // Capacity requires workspace_id and forbids paging.
        assert!(
            parse(args(json!({"workspace_id": "w", "view": "capacity", "limit": 5})).clone())
                .is_err()
        );
        assert!(parse(args(json!({"view": "capacity"})).clone()).is_err());
        // Limits must be integers in 1..=100; unknown views are rejected.
        assert!(parse(args(json!({"limit": 0})).clone()).is_err());
        assert!(parse(args(json!({"limit": 101})).clone()).is_err());
        assert!(parse(args(json!({"view": "bogus"})).clone()).is_err());
    }
}
