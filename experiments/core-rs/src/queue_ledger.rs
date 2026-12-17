//! Shared recent-run metadata on an existing v10 connection; fixture queue overview.
//! No capacity samples, worker admission, legacy import, or MCP descriptor.
use std::{
    sync::LazyLock,
    time::{Duration, Instant},
};

use rusqlite::{Connection, Error, ErrorCode, Row, StatementStatus, types::ValueRef};
use rustix::io::Errno;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};

use crate::{
    Failure,
    fixture::{Fixture, FixtureSchemaError},
};

const RECENT_RUNS: u8 = 10;
const MAX_BUSY_WAIT: Duration = Duration::from_millis(150);

/// The Python candidate and overview projections use the same receipt rule.
pub(super) const DELIVERY_STATUS: &str = "CASE WHEN json_type(payload, '$.delivery') = 'object'
    THEN CASE WHEN json_type(payload, '$.delivery.pull_request') = 'text'
               OR (json_type(payload, '$.delivery.pull_request') = 'object'
                   AND json_type(payload, '$.delivery.pull_request.url') = 'text')
              THEN 'published' ELSE 'pending' END
    WHEN json_extract(payload, '$.local_publication.status') = 'published'
         AND json_type(payload, '$.local_publication.branch') = 'text'
         AND json_type(payload, '$.local_publication.commit_sha') = 'text'
         AND json_type(payload, '$.local_publication.tree_sha') = 'text'
         AND json_type(payload, '$.local_publication.attempt_id') = 'text'
    THEN 'published' END";

const COUNTS: &str = "SELECT status, NULL, COUNT(*) FROM workflow_runs GROUP BY status
    UNION ALL
    SELECT 'failed', CASE
        WHEN json_extract(payload, '$.error')
             GLOB 'resource request is impossible:*' THEN 'resource_impossible'
        WHEN json_extract(payload, '$.error') =
             'attempt limit reached after interruption' THEN 'interruption_limit'
        WHEN error = 'the task ownership was transferred during verification' THEN 'ownership_lost'
        WHEN error GLOB 'verification exited with status *'
             AND json_type(payload, '$.attempts[#-1].check_exit_code') = 'integer'
             AND json_extract(payload, '$.attempts[#-1].check_exit_code') != 0
             THEN 'verification_failed'
        WHEN error LIKE '%pids budget%' THEN 'resource_pids'
        WHEN error LIKE '%memory budget%' THEN 'resource_memory'
        WHEN error LIKE '%cpu%budget%' THEN 'resource_cpu'
        WHEN error GLOB 'resource_impossible:*' THEN 'resource_impossible'
        WHEN error LIKE 'git apply failed:%corrupt patch%' THEN 'patch_corrupt'
        WHEN error LIKE 'git apply failed:%patch does not apply%' THEN 'patch_conflict'
        WHEN error LIKE 'git fetch failed:%dubious ownership%' THEN 'git_ownership'
        WHEN error LIKE 'input % escapes the execution root%' THEN 'input_scope'
        WHEN error LIKE '%checkout does not belong to the registered workspace%' THEN 'workspace_mismatch'
        ELSE 'unknown'
    END AS category, COUNT(*)
    FROM (SELECT payload, json_extract(payload, '$.attempts[#-1].error') AS error
          FROM workflow_runs WHERE status = 'failed') GROUP BY category";

#[derive(Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub(super) enum Unavailable {
    Missing,
    Unsafe,
    WrongSchema,
    Busy,
    Deadline,
}

impl From<Error> for Unavailable {
    fn from(error: Error) -> Self {
        match error.sqlite_error_code() {
            Some(ErrorCode::DatabaseBusy | ErrorCode::DatabaseLocked) => Self::Busy,
            Some(ErrorCode::OperationInterrupted) => Self::Deadline,
            _ => Self::Unsafe,
        }
    }
}

impl From<Failure> for Unavailable {
    fn from(error: Failure) -> Self {
        if error.downcast_ref::<FixtureSchemaError>().is_some() {
            return Self::WrongSchema;
        }
        if error.downcast_ref::<Errno>() == Some(&Errno::NOENT) {
            return Self::Missing;
        }
        match error.downcast::<Error>() {
            Ok(error) => Self::from(*error),
            Err(_) => Self::Unsafe,
        }
    }
}

#[derive(Debug, Serialize)]
pub(super) struct Snapshot {
    pub(super) counts: Map<String, Value>,
    pub(super) failure_counts: Map<String, Value>,
    pub(super) queued: i64,
    pub(super) running: i64,
    pub(super) recent_runs: Vec<Value>,
}

pub(super) fn read(fixture: &Fixture<'_>, deadline: Instant) -> Result<Snapshot, Unavailable> {
    let now = Instant::now();
    if now >= deadline {
        return Err(Unavailable::Deadline);
    }
    let mut db = fixture.database_with_wait((deadline - now).min(MAX_BUSY_WAIT))?;
    // The byte guard bounds the fixture; the progress hook bounds SQLite work
    // under excess duplicate history, rather than calling a partial page empty.
    db.progress_handler(512, Some(move || Instant::now() >= deadline))?;
    let tx = db.transaction()?;
    let snapshot = read_in(&tx)?;
    if Instant::now() >= deadline {
        return Err(Unavailable::Deadline);
    }
    Ok(snapshot)
}

pub(super) fn read_in(db: &Connection) -> Result<Snapshot, Error> {
    let mut counts = Map::new();
    let mut failure_counts = Map::new();
    // Only failed rows enter JSON classification; the main count arm reads status.
    {
        let mut query = db.prepare_cached(COUNTS)?;
        let mut rows = query.query([])?;
        while let Some(row) = rows.next()? {
            let category: Option<String> = row.get(1)?;
            let count: i64 = row.get(2)?;
            if let Some(category) = category {
                failure_counts.insert(category, json!(count));
            } else {
                counts.insert(row.get(0)?, json!(count));
            }
        }
    }
    let queued = counts.get("queued").and_then(Value::as_i64).unwrap_or(0);
    let running = counts.get("running").and_then(Value::as_i64).unwrap_or(0);
    Ok(Snapshot {
        counts,
        failure_counts,
        queued,
        running,
        recent_runs: recent_runs(db, RECENT_RUNS)?,
    })
}

// Keep the initial reverse walk short. In a larger history the indexed
// fallback enumerates all distinct runs, so check a little further first.
// The rowid probe is a cheap size hint, not a row count or a correctness
// condition. Gaps from deleted runs can only change the choice of query.
const RECENT_EVENT_SCAN: usize = 1024;
const RECENT_EVENT_SCAN_LARGE_HISTORY: usize = 2048;
const EXTENDED_SCAN_ROWID_HINT: i64 = 256;
// A reverse seek on (run_id, sequence) yields the newest event for the
// next distinct ID. Carry its sequence forward so ordering does not need
// a second index seek for MAX(sequence) on every historical run.
const DISTINCT_RECENT: &str = "WITH RECURSIVE recent(sequence,run_id) AS (
    SELECT e.sequence, e.run_id FROM workflow_events e
    WHERE e.sequence = (SELECT sequence FROM workflow_events
                        WHERE run_id IS NOT NULL ORDER BY run_id DESC, sequence DESC LIMIT 1)
    UNION ALL
    SELECT e.sequence, e.run_id FROM recent r JOIN workflow_events e
    ON e.sequence = (SELECT sequence FROM workflow_events
                     WHERE run_id < r.run_id ORDER BY run_id DESC, sequence DESC LIMIT 1)
) SELECT run_id FROM recent ORDER BY sequence DESC LIMIT ?1";

pub(super) fn recent_runs(db: &Connection, limit: u8) -> Result<Vec<Value>, Error> {
    let (ids, _) = latest_ids(db, limit)?;
    recent_metadata(db, &ids)
}

/// Newest distinct runs for one registered workspace, then the shared receipt
/// projection. Used by the LIVE scoped dev_queue view.
pub(super) fn recent_runs_for_workspace(
    db: &Connection,
    workspace: &str,
    limit: u8,
) -> Result<Vec<Value>, Error> {
    let mut ids = Vec::with_capacity(usize::from(limit));
    let mut query = db.prepare(
        "SELECT run_id FROM workflow_events e \
         WHERE e.run_id IN (SELECT id FROM workflow_runs \
                            WHERE json_extract(payload, '$.workspace_id') = ?1) \
         ORDER BY e.sequence DESC",
    )?;
    let mut rows = query.query([workspace])?;
    while ids.len() < usize::from(limit) {
        let Some(row) = rows.next()? else { break };
        let id: String = row.get(0)?;
        if !ids.contains(&id) {
            ids.push(id);
        }
    }
    recent_metadata(db, &ids)
}

fn latest_ids(db: &Connection, limit: u8) -> Result<(Vec<String>, i32), Error> {
    let mut ids = Vec::with_capacity(usize::from(limit));
    let mut steps = 0;
    let mut dense_tail = false;
    for (phase, sql) in [
        "SELECT run_id FROM workflow_events ORDER BY sequence DESC",
        DISTINCT_RECENT,
        "SELECT id FROM workflow_runs ORDER BY rowid DESC",
    ]
    .into_iter()
    .enumerate()
    {
        if phase == 1 {
            if !dense_tail {
                continue;
            }
            ids.clear();
        }
        let mut query = db.prepare_cached(sql)?;
        // Cached statements retain their counters across executions.
        query.reset_status(StatementStatus::VmStep);
        let mut rows = if phase == 1 {
            query.query([limit])?
        } else {
            query.query([])?
        };
        let mut scanned = 0;
        let mut scan_limit = RECENT_EVENT_SCAN;
        while ids.len() < usize::from(limit) {
            let Some(row) = rows.next()? else { break };
            // Repeated events need no owned String. Only materialize IDs
            // entering the bounded result; row.get retains the type/UTF-8 checks.
            let repeated = matches!(row.get_ref(0)?, ValueRef::Text(bytes)
                if ids.iter().any(|id: &String| id.as_bytes() == bytes));
            if !repeated {
                ids.push(row.get(0)?);
            }
            if phase == 0 {
                scanned += 1;
                if scanned == scan_limit && ids.len() < usize::from(limit) {
                    if scan_limit == RECENT_EVENT_SCAN {
                        let mut probe = db.prepare_cached(
                            "SELECT EXISTS(SELECT 1 FROM workflow_runs WHERE rowid>=?1)",
                        )?;
                        probe.reset_status(StatementStatus::VmStep);
                        let extend = probe
                            .query_row([EXTENDED_SCAN_ROWID_HINT], |row| row.get::<_, bool>(0))?;
                        steps += probe.get_status(StatementStatus::VmStep);
                        if extend {
                            scan_limit = RECENT_EVENT_SCAN_LARGE_HISTORY;
                            continue;
                        }
                    }
                    dense_tail = true;
                    break;
                }
            }
        }
        drop(rows);
        steps += query.get_status(StatementStatus::VmStep);
        if ids.len() == usize::from(limit) {
            return Ok((ids, steps));
        }
    }
    Ok((ids, steps))
}

const RECENT_FIELDS: [&str; 8] = [
    "id",
    "status",
    "project_id",
    "workspace_id",
    "attempts",
    "beads_task",
    "spec_change",
    "delivery_status",
];
// The recent-run projection SQL is built once per process via LazyLock; this
// avoids a per-request format! allocation and keeps the prepared-statement
// cache stable.
static RECENT_SQL: LazyLock<String> = LazyLock::new(|| {
    format!(
        "SELECT r.id, status, json_extract(payload, '$.project_id'),\n                json_extract(payload, '$.workspace_id'), json_array_length(payload, '$.attempts'),\n                json_extract(payload, '$.beads_task'), json_extract(payload, '$.spec_change'),\n                {DELIVERY_STATUS}\n         FROM json_each(?1) recent CROSS JOIN workflow_runs r ON r.id=recent.value\n         ORDER BY recent.key"
    )
});

fn sql_value(row: &Row<'_>, index: usize) -> rusqlite::Result<Value> {
    // Match the scalar types returned by SQLite to Python. JSON objects/arrays
    // selected by json_extract are SQL text, not entire workflow payloads.
    Ok(match row.get_ref(index)? {
        ValueRef::Null => Value::Null,
        ValueRef::Integer(value) => json!(value),
        ValueRef::Real(value) => json!(value),
        _ => Value::String(row.get(index)?),
    })
}

fn recent_metadata(db: &Connection, ids: &[String]) -> Result<Vec<Value>, Error> {
    if ids.is_empty() {
        return Ok(Vec::new());
    }
    let keys = serde_json::to_string(ids).expect("a bounded list of strings is JSON");
    let mut query = db.prepare_cached(&RECENT_SQL[..])?;
    query
        .query_map([keys], |row| {
            let mut item = Map::new();
            for (index, key) in RECENT_FIELDS.iter().enumerate() {
                let value = sql_value(row, index)?;
                if index < 5 || !value.is_null() {
                    item.insert((*key).into(), value);
                }
            }
            Ok(Value::Object(item))
        })?
        .collect()
}

#[test]
fn repeated_queries_measure_only_the_current_sqlite_work() {
    for rowid in [1, EXTENDED_SCAN_ROWID_HINT] {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE workflow_events(sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL);
             CREATE INDEX workflow_events_run ON workflow_events(run_id, sequence);
             CREATE TABLE workflow_runs(id TEXT PRIMARY KEY);
             INSERT INTO workflow_events(run_id) VALUES ('old'), ('new');
             WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<24000)
             INSERT INTO workflow_events(run_id) SELECT 'new' FROM n;",
        )
        .unwrap();
        db.execute(
            "INSERT INTO workflow_runs(rowid, id) VALUES (?1, 'fallback')",
            [rowid],
        )
        .unwrap();
        let first = latest_ids(&db, RECENT_RUNS).unwrap();
        assert_eq!(first.0, ["new", "old", "fallback"]);
        for _ in 0..3 {
            assert_eq!(latest_ids(&db, RECENT_RUNS).unwrap(), first);
        }
    }
}

#[test]
fn older_events_do_not_change_recent_query_work_when_the_tail_suffices() {
    fn cost(old_rows: u32) -> (Vec<String>, i32) {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE workflow_events(sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL);
                          CREATE TABLE workflow_runs(id TEXT PRIMARY KEY);",
        )
        .unwrap();
        db.execute(
            "WITH RECURSIVE n(i) AS (SELECT 1 WHERE ?1 > 0 UNION ALL SELECT i+1 FROM n WHERE i<?1)
             INSERT INTO workflow_events(run_id) SELECT 'old' FROM n",
            [old_rows],
        )
        .unwrap();
        db.execute_batch(
            "WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i+1 FROM n WHERE i<14)
             INSERT INTO workflow_events(run_id) SELECT printf('%02d',i) FROM n;
             INSERT INTO workflow_events(run_id) VALUES ('14'), ('13'), ('14');",
        )
        .unwrap();
        latest_ids(&db, RECENT_RUNS).unwrap()
    }
    let small = cost(0);
    let large = cost(24_000);
    assert_eq!(
        small.0,
        ["14", "13", "12", "11", "10", "09", "08", "07", "06", "05"]
    );
    assert_eq!(
        large, small,
        "the SQL iterator must stop before older history"
    );
    assert!(large.1 < 100);
}

#[test]
fn short_burst_preserves_recent_order_without_scanning_distinct_history() {
    fn cost(old_rows: u32) -> (Vec<String>, i32) {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE workflow_events(sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL);
             CREATE INDEX workflow_events_run ON workflow_events(run_id, sequence);
             CREATE TABLE workflow_runs(id TEXT PRIMARY KEY);
             INSERT INTO workflow_runs(rowid, id) VALUES (256, 'receipt');",
        )
        .unwrap();
        db.execute(
            "WITH RECURSIVE n(i) AS (SELECT 1 WHERE ?1 > 0 UNION ALL SELECT i+1 FROM n WHERE i<?1)
             INSERT INTO workflow_events(run_id) SELECT printf('old-%06d',i) FROM n",
            [old_rows],
        )
        .unwrap();
        db.execute_batch(
            "WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i+1 FROM n WHERE i<14)
             INSERT INTO workflow_events(run_id) SELECT printf('%02d',i) FROM n;
             WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<1600)
             INSERT INTO workflow_events(run_id) SELECT '14' FROM n;",
        )
        .unwrap();
        latest_ids(&db, RECENT_RUNS).unwrap()
    }
    let small = cost(0);
    let large = cost(24_000);
    assert_eq!(
        small.0,
        ["14", "13", "12", "11", "10", "09", "08", "07", "06", "05"]
    );
    assert_eq!(
        large, small,
        "unrelated distinct history must not be scanned"
    );
    assert!(large.1 < 10_000);
}

#[test]
fn dense_fallback_agrees_with_grouped_history_and_limits_index_work() {
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(
        "CREATE TABLE workflow_events(sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL);
         CREATE INDEX workflow_events_run ON workflow_events(run_id, sequence);
         WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i+1 FROM n WHERE i<999)
         INSERT INTO workflow_events(run_id) SELECT printf('id-%04d',(i*37)%1000) FROM n;
         INSERT INTO workflow_events(run_id) VALUES ('Ω'),('é'),('É'),('Ω'),('id-0000');
         WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<24000)
         INSERT INTO workflow_events(run_id) SELECT 'id-0000' FROM n;",
    )
    .unwrap();
    let mut oracle = db
        .prepare("SELECT run_id FROM workflow_events GROUP BY run_id ORDER BY MAX(sequence) DESC LIMIT ?1")
        .unwrap();
    let mut candidate = db.prepare(DISTINCT_RECENT).unwrap();
    for limit in [1, 10, 100, 1004] {
        let ids = |query: &mut rusqlite::Statement<'_>| {
            query
                .query_map([limit], |row| row.get::<_, String>(0))
                .unwrap()
                .collect::<Result<Vec<_>, _>>()
                .unwrap()
        };
        candidate.reset_status(StatementStatus::VmStep);
        assert_eq!(ids(&mut candidate), ids(&mut oracle));
        if limit == 100 {
            assert!(candidate.get_status(StatementStatus::VmStep) < 42_000);
        }
    }
}

#[test]
fn sqlite_interruption_is_never_an_empty_snapshot() {
    let mut db = Connection::open_in_memory().unwrap();
    db.progress_handler(1, Some(|| true)).unwrap();
    let error = db
        .query_row("SELECT 1", [], |row| row.get::<_, i64>(0))
        .unwrap_err();
    assert_eq!(Unavailable::from(error), Unavailable::Deadline);
}

#[test]
fn repeated_events_keep_unique_order_and_fallback_ids() {
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(
        "CREATE TABLE workflow_events(sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL);
         CREATE INDEX workflow_events_run ON workflow_events(run_id, sequence);
         CREATE TABLE workflow_runs(id TEXT PRIMARY KEY);
         INSERT INTO workflow_runs VALUES ('fallback-old'), ('a'), ('fallback-new'), ('b');
         INSERT INTO workflow_events(run_id) VALUES ('b'), ('a');
         WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<24000)
         INSERT INTO workflow_events(run_id) SELECT 'a' FROM n;",
    )
    .unwrap();
    assert_eq!(
        latest_ids(&db, RECENT_RUNS).unwrap().0,
        ["a", "b", "fallback-new", "fallback-old"]
    );
    db.execute("INSERT INTO workflow_events(run_id) VALUES (x'ff')", [])
        .unwrap();
    assert!(latest_ids(&db, RECENT_RUNS).is_err());
}

#[test]
fn dense_tail_skips_duplicates_and_preserves_receipt_fallback() {
    fn cost(duplicates: u32) -> (Vec<String>, i32) {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE workflow_events(sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL);
             CREATE INDEX workflow_events_run ON workflow_events(run_id, sequence);
             CREATE TABLE workflow_runs(id TEXT PRIMARY KEY);
             INSERT INTO workflow_runs VALUES ('receipt-a'), ('receipt-b');
             INSERT INTO workflow_events(run_id) VALUES ('old'), ('new'), ('old');",
        )
        .unwrap();
        db.execute(
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<?1)
             INSERT INTO workflow_events(run_id) SELECT 'new' FROM n",
            [duplicates],
        )
        .unwrap();
        latest_ids(&db, RECENT_RUNS).unwrap()
    }
    let short = cost(4);
    let dense = cost(24_000);
    let larger = cost(120_000);
    assert_eq!(short.0, ["new", "old", "receipt-b", "receipt-a"]);
    assert_eq!(dense.0, short.0);
    assert_eq!(larger, dense, "indexed fallback must skip repeated events");
    assert!(dense.1 < 10_000);
}
