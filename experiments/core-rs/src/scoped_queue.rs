//! Fixture-only scoped queue read. No global overview, capacity or MCP route.
use std::{
    path::Path,
    sync::LazyLock,
    time::{Duration, Instant},
};

use rusqlite::{Connection, Row, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json, value::RawValue};

use crate::{
    Failure,
    fixture::{Fixture, checked_path, is_canonical_uuid},
    inventory::{WorkspaceLookup, workspace_by_id_or_name},
    project_catalog::fixture_git_head,
    queue_ledger::DELIVERY_STATUS,
};

const BAD_CURSOR: &str = "invalid queue cursor";
const BAD_SCOPE: &str = "queue cursor does not match this workspace and HEAD";
const STALE: &str = "queue changed since the cursor was issued; restart paging";
const BAD_LIMIT: &str = "limit must be an integer from 1 to 100";
const UNKNOWN: &str = "unknown or unavailable registered workspace";
const MAX_CURSOR: usize = 512;
const B64: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum View {
    Candidates,
    Unfinished,
}

#[derive(Clone, Copy, Serialize)]
struct Scope<'a> {
    workspace_id: &'a str,
    head_sha: &'a str,
    // Legacy candidate cursors/replies have no view key.
    #[serde(skip_serializing_if = "Option::is_none")]
    view: Option<&'static str>,
}

impl View {
    fn scope<'a>(self, workspace_id: &'a str, head_sha: &'a str) -> Scope<'a> {
        Scope {
            workspace_id,
            head_sha,
            view: match self {
                Self::Candidates => None,
                Self::Unfinished => Some("unfinished"),
            },
        }
    }

    fn key(self) -> &'static str {
        match self {
            Self::Candidates => "candidates",
            Self::Unfinished => "runs",
        }
    }
}

fn base64_url(bytes: &[u8]) -> String {
    // Output length is bounded by 4 * ceil(len/3); reserve it once instead of
    // letting the String grow through per-char reallocations.
    let mut output = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let bits = u32::from_be_bytes([
            0,
            chunk[0],
            chunk.get(1).copied().unwrap_or(0),
            chunk.get(2).copied().unwrap_or(0),
        ]);
        for shift in [18, 12, 6, 0].into_iter().take(chunk.len() + 1) {
            output.push(char::from(B64[((bits >> shift) & 63) as usize]));
        }
    }
    output
}

fn decode_base64_url(token: &str) -> Result<Vec<u8>, &'static str> {
    if token.is_empty() || token.len() > MAX_CURSOR || token.len() % 4 == 1 {
        return Err(BAD_CURSOR);
    }
    let mut output = Vec::with_capacity(token.len() * 3 / 4);
    let mut bits = 0u16;
    let mut pending = 0;
    for byte in token.bytes() {
        let index = match byte {
            b'A'..=b'Z' => byte - b'A',
            b'a'..=b'z' => byte - b'a' + 26,
            b'0'..=b'9' => byte - b'0' + 52,
            b'-' => 62,
            b'_' => 63,
            _ => return Err(BAD_CURSOR),
        };
        bits = (bits << 6) | u16::from(index);
        pending += 6;
        if pending >= 8 {
            pending -= 8;
            output.push((bits >> pending) as u8);
        }
    }
    // Like the Python decoder on unpadded input, unused tail bits are ignored.
    Ok(output)
}

#[derive(Serialize)]
struct WireCursor<'a> {
    #[serde(flatten)]
    scope: Scope<'a>,
    sequence: i64,
    offset: i64,
}

#[derive(Debug)]
struct Cursor {
    // Python accepts unbounded nonnegative integers for sequence; anything
    // above SQLite's integer range can only be stale, unlike a large offset.
    sequence: Option<i64>,
    offset: i64,
}

fn nonnegative_integer(raw: &RawValue) -> Result<Option<i64>, &'static str> {
    let decimal = raw.get();
    if decimal == "-0" {
        return Ok(Some(0));
    }
    if decimal.is_empty() || !decimal.bytes().all(|byte| byte.is_ascii_digit()) {
        return Err(BAD_SCOPE);
    }
    Ok(decimal.parse().ok())
}

// Keep the fixed wire schema instead of allocating a map and four owned
// keys per request. Raw integer tokens preserve Python's large sequence
// semantics; an explicit null view is not the same as an absent view.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CursorFields<'a> {
    #[serde(borrow)]
    workspace_id: &'a RawValue,
    #[serde(borrow)]
    head_sha: &'a RawValue,
    #[serde(borrow)]
    sequence: &'a RawValue,
    #[serde(borrow)]
    offset: &'a RawValue,
    #[serde(borrow, default, deserialize_with = "present_raw")]
    view: Option<&'a RawValue>,
}

fn present_raw<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<Option<&'de RawValue>, D::Error> {
    <&RawValue>::deserialize(deserializer).map(Some)
}

fn cursor_text_matches(raw: &RawValue, expected: &str) -> bool {
    // The usual UUID, SHA and view strings contain no JSON escapes.
    // Borrow them directly; escaped spellings still use the JSON decoder.
    if let Some(text) = raw
        .get()
        .strip_prefix('"')
        .and_then(|s| s.strip_suffix('"'))
        && !text.as_bytes().contains(&b'\\')
    {
        return text == expected;
    }
    serde_json::from_str::<String>(raw.get()).is_ok_and(|text| text == expected)
}

fn decode_cursor(token: &str, scope: Scope<'_>) -> Result<Cursor, &'static str> {
    let bytes = decode_base64_url(token)?;
    let bad_shape = || {
        if serde_json::from_slice::<Value>(&bytes).is_ok() {
            BAD_SCOPE
        } else {
            BAD_CURSOR
        }
    };
    // Serde structs also accept positional arrays; this protocol is an
    // object only. The error-path parse preserves the existing diagnostics.
    if bytes.iter().find(|byte| !byte.is_ascii_whitespace()) != Some(&b'{') {
        return Err(bad_shape());
    }
    let fields: CursorFields<'_> = serde_json::from_slice(&bytes).map_err(|_| bad_shape())?;

    let matches_view = match (scope.view, fields.view) {
        (None, None) => true,
        (Some(view), Some(raw)) => cursor_text_matches(raw, view),
        _ => false,
    };
    if !cursor_text_matches(fields.workspace_id, scope.workspace_id)
        || !cursor_text_matches(fields.head_sha, scope.head_sha)
        || !matches_view
    {
        return Err(BAD_SCOPE);
    }
    Ok(Cursor {
        sequence: nonnegative_integer(fields.sequence)?,
        offset: nonnegative_integer(fields.offset)?.ok_or(BAD_SCOPE)?,
    })
}

const LAST_EVENT: &str = "SELECT MAX(sequence) FROM workflow_events
    INDEXED BY workflow_events_run WHERE run_id=r.id";
// Let SQLite select the partial verified-event index when present (v11/v12).
// Older snapshots can still use the general run/sequence index.
const CANDIDATE_ACTIVITY: &str = "AND (r.status='verified' OR EXISTS (
    SELECT 1 FROM workflow_events v
    WHERE v.run_id=r.id AND v.status='verified'
))";
// View-specific SQL is built once per process via LazyLock; watermark_sql and
// page_sql return &'static str so the prepared-statement cache stays stable and
// no per-request format! allocation occurs.
static WATERMARK_CANDIDATES: LazyLock<String> =
    LazyLock::new(|| scoped_watermark(CANDIDATE_ACTIVITY));
static WATERMARK_UNFINISHED: LazyLock<String> = LazyLock::new(|| scoped_watermark(""));

fn scoped_watermark(activity: &str) -> String {
    // A match in the newest window is newer than every event outside it.
    // The fallback still accounts for every run in the selected workspace,
    // including hidden or terminal runs in the unfinished view.
    format!(
        "WITH recent AS (
             SELECT run_id, MAX(sequence) AS sequence
             FROM workflow_events NOT INDEXED
             WHERE sequence > (SELECT MAX(sequence) - 128 FROM workflow_events)
             GROUP BY run_id
         )
         SELECT COALESCE((
             SELECT MAX(e.sequence) FROM recent e
             WHERE EXISTS (
                 SELECT 1 FROM workflow_runs r
                 WHERE r.id=e.run_id AND json_extract(r.payload, '$.workspace_id')=?1
                   {activity}
             )
         ), (
             SELECT MAX(({LAST_EVENT}))
             FROM workflow_runs AS r INDEXED BY workflow_runs_workspace
             WHERE json_extract(r.payload, '$.workspace_id')=?1 {activity}
         ), 0)"
    )
}
static PAGE_UNFINISHED: LazyLock<String> = LazyLock::new(|| {
    format!(
        "SELECT r.id, r.status, json_extract(r.payload,'$.base_commit'),\n                    json_extract(r.payload,'$.beads_task'),\n                    json_extract(r.payload,'$.checkpoint.revision'),\n                    json_extract(r.payload,'$.checkpoint.saved_at'),\n                    json_extract(r.payload,'$.checkpoint.sha256') IS NOT NULL\n             FROM workflow_runs r INDEXED BY workflow_runs_workspace\n             JOIN workflow_events e ON e.sequence=({LAST_EVENT})\n             WHERE json_extract(r.payload,'$.workspace_id')=?1\n               AND json_type(r.payload,'$.beads_task')='text'\n               AND json_extract(r.payload,'$.beads_outcome') IS NULL\n               AND r.status IN ('awaiting_candidate','queued','running','interrupted','failed','verified')\n             ORDER BY e.sequence DESC LIMIT ?2 OFFSET ?3"
    )
});
static PAGE_CANDIDATES: LazyLock<String> = LazyLock::new(|| {
    format!(
        "\n            WITH receipts AS MATERIALIZED (\n                SELECT id, json_extract(payload,'$.base_commit') AS base,\n                       json_extract(payload,'$.attempts[#-1].verified_tree') AS tree,\n                       json_extract(payload,'$.review.verified_tree') AS reviewed,\n                       json_extract(payload,'$.review.decision') AS verdict,\n                       CASE WHEN ({DELIVERY_STATUS})='published' THEN 1 ELSE 0 END AS published\n                FROM workflow_runs INDEXED BY workflow_runs_workspace\n                WHERE status='verified' AND json_extract(payload,'$.workspace_id')=?1\n            ), scoped AS (\n                SELECT id,base,tree,published,\n                       CASE WHEN verdict IN ('approved','changes_requested','rejected') THEN verdict END AS decision,\n                       CASE WHEN verdict='approved' AND reviewed IS NOT tree THEN 1 ELSE 0 END AS invalid\n                FROM receipts\n                WHERE typeof(base)='text' AND length(base) IN (40,64) AND base NOT GLOB '*[^0-9a-f]*'\n                  AND typeof(tree)='text' AND length(tree) IN (40,64) AND tree NOT GLOB '*[^0-9a-f]*'\n            ), ranked AS (\n                SELECT id,base,tree,decision,COUNT(*) OVER g AS copies,\n                       SUM(published) OVER g AS publications,MAX(invalid) OVER g AS mismatch,\n                       MAX(decision='approved') OVER g AS approved,\n                       MAX(decision IN ('changes_requested','rejected')) OVER g AS opposed,\n                       ROW_NUMBER() OVER (g ORDER BY (decision='approved') DESC,\n                                         invalid,published DESC,id) AS rank\n                FROM scoped WINDOW g AS (PARTITION BY base,tree)\n            ) SELECT id,base,tree,decision,copies,publications,mismatch,approved,opposed\n              FROM ranked WHERE rank=1 ORDER BY base,tree LIMIT ?2 OFFSET ?3"
    )
});

fn watermark_sql(view: View) -> &'static str {
    match view {
        View::Candidates => &WATERMARK_CANDIDATES,
        View::Unfinished => &WATERMARK_UNFINISHED,
    }
}

fn page_sql(view: View) -> &'static str {
    match view {
        View::Unfinished => &PAGE_UNFINISHED,
        View::Candidates => &PAGE_CANDIDATES,
    }
}

// SQLite owns text until the next step. Borrow it during JSON projection
// rather than allocating a temporary String for every text column.
fn optional_text<'row>(row: &'row Row<'_>, index: usize) -> rusqlite::Result<Option<&'row str>> {
    let value = row.get_ref(index)?;
    // On invalid text/type, use the original typed getter's error mapping.
    // The successful path never allocates an intermediate String.
    value.as_str_or_null().map_err(|error| {
        row.get::<_, Option<String>>(index)
            .err()
            .unwrap_or_else(|| {
                rusqlite::Error::FromSqlConversionFailure(index, value.data_type(), Box::new(error))
            })
    })
}

fn required_text<'row>(row: &'row Row<'_>, index: usize) -> rusqlite::Result<&'row str> {
    optional_text(row, index)?.ok_or_else(|| {
        rusqlite::Error::InvalidColumnType(
            index,
            row.as_ref().column_name(index).unwrap_or("").to_owned(),
            rusqlite::types::Type::Null,
        )
    })
}

fn row_value(view: View, row: &Row<'_>, head: &str) -> rusqlite::Result<Value> {
    Ok(match view {
        View::Unfinished => {
            let base = optional_text(row, 2)?;
            // Native checkpoints use Unix seconds; retain legacy text values.
            let saved_at = match row.get_ref(5)? {
                rusqlite::types::ValueRef::Text(_) => json!(required_text(row, 5)?),
                _ => json!(row.get::<_, Option<i64>>(5)?),
            };
            json!({
                "run_id": required_text(row, 0)?, "task_id": required_text(row, 3)?,
                "status": required_text(row, 1)?, "base_sha": base,
                "stale_base": base != Some(head), "revision": row.get::<_, Option<i64>>(4)?.unwrap_or(0),
                "saved_at": saved_at, "has_draft": row.get::<_, bool>(6)?, "tool": "dev_context",
            })
        }
        View::Candidates => {
            let base = required_text(row, 1)?;
            let publications: i64 = row.get(5)?;
            let conflict = row.get::<_, bool>(6)?
                || (row.get::<_, Option<bool>>(7)?.unwrap_or(false)
                    && row.get::<_, Option<bool>>(8)?.unwrap_or(false));
            let decision = if conflict {
                None
            } else {
                optional_text(row, 3)?
            };
            json!({
                "run_id": required_text(row, 0)?, "base_sha": base, "tree_sha": required_text(row, 2)?,
                "review_decision": decision, "conflict": conflict, "published": publications != 0,
                "publication_count": publications, "stale_base": base != head, "merged": null,
                "deployed": null, "duplicate_count": row.get::<_, i64>(4)? - 1,
            })
        }
    })
}

pub(super) fn read_registered(
    snapshot: &Fixture<'_>,
    checkout_root: &Fixture<'_>,
    workspace_id: &str,
    view: View,
    token: Option<&str>,
    limit: i64,
) -> Result<Value, Failure> {
    let mut db = snapshot.database()?;
    // Match the global queue's bounded SQLite scan. The Git probe has its
    // own process timeout; its elapsed time also consumes this page budget.
    let deadline = Instant::now() + Duration::from_secs(2);
    install_page_deadline(&mut db, deadline)?;
    // The registry anchor, watermark and results refer to the same closed v10
    // DB. Git itself is a separate fixed read from the pinned directory.
    let tx = db.transaction()?;
    let WorkspaceLookup {
        id: canonical_id,
        path,
    } = workspace_by_id_or_name(&tx, workspace_id)?.ok_or(UNKNOWN)?;
    if !is_canonical_uuid(&canonical_id) {
        return Err(UNKNOWN.into());
    }
    let path = checked_path(path).map_err(|_| UNKNOWN)?;
    let head = fixture_git_head(checkout_root, Path::new(&path))?;
    if Instant::now() >= deadline {
        return Err("queue fixture read exceeded its deadline".into());
    }
    let page = read_page(&tx, view, view.scope(&canonical_id, &head), token, limit)?;
    if Instant::now() >= deadline {
        return Err("queue fixture read exceeded its deadline".into());
    }
    Ok(page)
}

fn install_page_deadline(db: &mut Connection, deadline: Instant) -> Result<(), Failure> {
    db.progress_handler(512, Some(move || Instant::now() >= deadline))?;
    Ok(())
}

fn read_page(
    db: &Connection,
    view: View,
    scope: Scope<'_>,
    token: Option<&str>,
    limit: i64,
) -> Result<Value, Failure> {
    if !(1..=100).contains(&limit) {
        return Err(BAD_LIMIT.into());
    }
    let cursor = token.map(|token| decode_cursor(token, scope)).transpose()?;
    let offset = cursor.as_ref().map_or(0, |value| value.offset);
    // The watermark is only needed for the staleness check (cursor present) and
    // for the next-cursor sequence. Skip the workspace scan on the common
    // terminal page where no next cursor is issued.
    let mut sequence: Option<i64> = None;
    if let Some(cursor) = &cursor {
        sequence = Some(db.query_row(watermark_sql(view), [scope.workspace_id], |row| row.get(0))?);
        if cursor.sequence != sequence {
            return Err(STALE.into());
        }
    }
    // prepare_cached reuses the parsed statement across requests instead of
    // re-parsing the fixed view SQL on every call.
    let mut query = db.prepare_cached(page_sql(view))?;
    let mut rows = query.query(params![scope.workspace_id, limit + 1, offset])?;
    let mut page = Vec::with_capacity(limit as usize);
    while page.len() < limit as usize {
        let Some(row) = rows.next()? else { break };
        page.push(row_value(view, row, scope.head_sha)?);
    }
    let next = if rows.next()?.is_some() {
        let sequence = match sequence {
            Some(value) => value,
            None => db.query_row(watermark_sql(view), [scope.workspace_id], |row| row.get(0))?,
        };
        let offset = offset
            .checked_add(page.len() as i64)
            .ok_or("queue offset overflow")?;
        Some(base64_url(&serde_json::to_vec(&WireCursor {
            scope,
            sequence,
            offset,
        })?))
    } else {
        None
    };
    let mut output = serde_json::to_value(scope)?;
    output[view.key()] = Value::Array(page);
    output["next_cursor"] = json!(next);
    Ok(output)
}

// The differential harness compares VM work for these exact statements before
// and after adding unrelated history. The EXPLAIN rows also check the seeks
// selected by the bundled SQLite, rather than a copy of the native SQL.
#[cfg(test)]
pub(super) fn planned_steps(fixture: &Fixture<'_>, workspace_id: &str, view: View) -> Vec<i32> {
    let db = fixture.database().unwrap();
    let mut steps = Vec::new();
    for (i, (sql, args)) in [
        (
            watermark_sql(view),
            vec![rusqlite::types::Value::from(workspace_id.to_owned())],
        ),
        (
            page_sql(view),
            vec![workspace_id.to_owned().into(), 3i64.into(), 0i64.into()],
        ),
    ]
    .into_iter()
    .enumerate()
    {
        let mut explain = db.prepare(&format!("EXPLAIN QUERY PLAN {sql}")).unwrap();
        let details = explain
            .query_map(rusqlite::params_from_iter(&args), |r| r.get::<_, String>(3))
            .unwrap()
            .collect::<Result<Vec<_>, _>>()
            .unwrap();
        assert!(
            details
                .iter()
                .any(|d| d.contains("SEARCH") && d.contains("workflow_runs_workspace")),
            "{details:?}"
        );
        assert!(
            !details.iter().any(|d| d.contains("SCAN workflow_events")
                || d.contains("SCAN workflow_runs")
                || d.contains("SCAN r ")
                || d.contains("SCAN v ")
                || d.contains("SCAN e ")),
            "{details:?}"
        );
        if i == 0 || matches!(view, View::Unfinished) {
            assert!(
                details
                    .iter()
                    .any(|d| d.contains("SEARCH") && d.contains("workflow_events_run")),
                "{details:?}"
            );
        }
        let mut statement = db.prepare(sql).unwrap();
        let mut rows = statement.query(rusqlite::params_from_iter(&args)).unwrap();
        while rows.next().unwrap().is_some() {}
        drop(rows);
        steps.push(statement.get_status(rusqlite::StatementStatus::VmStep));
    }
    steps
}

#[test]
fn rejects_unscoped_or_unbounded_cursors() {
    let head = "b".repeat(40);
    let scope = View::Unfinished.scope("caeab876-ff96-4586-84f3-b3c28580ba17", &head);
    let wire = WireCursor {
        scope,
        sequence: 0,
        offset: -1,
    };
    let token = base64_url(&serde_json::to_vec(&wire).unwrap());
    assert_eq!(decode_cursor(&token, scope).unwrap_err(), BAD_SCOPE);
    assert_eq!(decode_cursor("", scope).unwrap_err(), BAD_CURSOR);
    for seed in [b"".as_slice(), b"f", b"fo", b"foo", &[0xff, 0xef]] {
        if seed.is_empty() {
            assert_eq!(base64_url(seed), "");
        } else {
            assert_eq!(decode_base64_url(&base64_url(seed)).unwrap(), seed);
        }
    }
}

#[cfg(test)]
mod view_tests {
    use super::*;

    #[test]
    fn page_deadline_interrupts_sql_inside_transaction() -> Result<(), Failure> {
        let mut db = Connection::open_in_memory()?;
        install_page_deadline(&mut db, Instant::now() + Duration::from_secs(2))?;
        {
            let tx = db.transaction()?;
            let value: i64 = tx.query_row("SELECT 1", [], |row| row.get(0))?;
            assert_eq!(value, 1);
        }
        install_page_deadline(&mut db, Instant::now())?;
        let tx = db.transaction()?;
        let error = tx
            .query_row::<i64, _, _>(
                "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<1000000)
                 SELECT SUM(i) FROM n",
                [],
                |row| row.get(0),
            )
            .unwrap_err();
        assert_eq!(
            error.sqlite_error_code(),
            Some(rusqlite::ErrorCode::OperationInterrupted)
        );
        Ok(())
    }

    #[test]
    fn candidate_watermark_uses_partial_index_when_available() {
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(
            "CREATE TABLE workflow_runs(id TEXT PRIMARY KEY, status TEXT, payload TEXT);
             CREATE TABLE workflow_events(sequence INTEGER PRIMARY KEY, run_id TEXT, status TEXT);
             CREATE INDEX workflow_runs_workspace
                 ON workflow_runs(json_extract(payload, '$.workspace_id'))
                 WHERE json_extract(payload, '$.workspace_id') IS NOT NULL;
             CREATE INDEX workflow_events_run ON workflow_events(run_id, sequence);
             INSERT INTO workflow_runs VALUES
                 ('candidate', 'failed', '{\"workspace_id\":\"w\"}'),
                 ('unverified', 'failed', '{\"workspace_id\":\"w\"}'),
                 ('foreign', 'verified', '{\"workspace_id\":\"other\"}');
             INSERT INTO workflow_events VALUES
                 (1, 'candidate', 'verified'),
                 (2, 'candidate', 'failed'),
                 (3, 'unverified', 'failed'),
                 (4, 'foreign', 'verified');",
        )
        .unwrap();
        let sql = watermark_sql(View::Candidates);
        let watermark = || {
            db.query_row(sql, ["w"], |row| row.get::<_, i64>(0))
                .unwrap()
        };
        assert_eq!(watermark(), 2);
        db.execute_batch(
            "CREATE INDEX workflow_events_verified_run
             ON workflow_events(run_id) WHERE status='verified';",
        )
        .unwrap();
        assert_eq!(watermark(), 2);
        // A busy unrelated workspace can push all relevant events out of
        // the recent window. The indexed fallback must remain exact.
        db.execute_batch(
            "WITH RECURSIVE n(i) AS (SELECT 5 UNION ALL SELECT i+1 FROM n WHERE i<140)
             INSERT INTO workflow_events SELECT i, 'foreign', 'verified' FROM n;",
        )
        .unwrap();
        assert_eq!(watermark(), 2);
        db.execute_batch("INSERT INTO workflow_events VALUES (141, 'candidate', 'failed');")
            .unwrap();
        assert_eq!(watermark(), 141);
        let empty: i64 = db.query_row(sql, ["absent"], |row| row.get(0)).unwrap();
        assert_eq!(empty, 0);
        let mut explain = db.prepare(&format!("EXPLAIN QUERY PLAN {sql}")).unwrap();
        let details = explain
            .query_map(["w"], |row| row.get::<_, String>(3))
            .unwrap()
            .collect::<Result<Vec<_>, _>>()
            .unwrap();
        assert!(
            details
                .iter()
                .any(|d| d.contains("SEARCH v ") && d.contains("workflow_events_verified_run")),
            "{details:?}"
        );
    }

    #[test]
    fn unfinished_watermark_includes_hidden_runs_and_exact_fallback() -> Result<(), Failure> {
        let db = Connection::open_in_memory()?;
        db.execute_batch(
            "CREATE TABLE workflow_runs(id TEXT PRIMARY KEY, status TEXT, payload TEXT);
             CREATE TABLE workflow_events(sequence INTEGER PRIMARY KEY, run_id TEXT, status TEXT);
             CREATE INDEX workflow_runs_workspace
                 ON workflow_runs(json_extract(payload, '$.workspace_id'))
                 WHERE json_extract(payload, '$.workspace_id') IS NOT NULL;
             CREATE INDEX workflow_events_run ON workflow_events(run_id, sequence);
             INSERT INTO workflow_runs VALUES
                 ('visible', 'running', '{\"workspace_id\":\"w\",\"beads_task\":\"task\"}'),
                 ('hidden', 'completed', '{\"workspace_id\":\"w\"}'),
                 ('foreign', 'running', '{\"workspace_id\":\"other\"}');
             INSERT INTO workflow_events VALUES
                 (1, 'visible', 'running'), (2, 'hidden', 'completed');
             WITH RECURSIVE n(i) AS (SELECT 3 UNION ALL SELECT i+1 FROM n WHERE i<140)
             INSERT INTO workflow_events SELECT i, 'foreign', 'running' FROM n;",
        )?;
        let sql = watermark_sql(View::Unfinished);
        let watermark = || db.query_row(sql, ["w"], |row| row.get::<_, i64>(0));
        assert_eq!(watermark()?, 2);
        db.execute_batch(
            "INSERT INTO workflow_events VALUES
                 (141, 'hidden', 'completed'), (142, 'orphan', 'running');",
        )?;
        assert_eq!(watermark()?, 141);
        let absent: i64 = db.query_row(sql, ["absent"], |row| row.get(0))?;
        assert_eq!(absent, 0);
        let empty = Connection::open_in_memory()?;
        empty.execute_batch(
            "CREATE TABLE workflow_runs(id TEXT PRIMARY KEY, status TEXT, payload TEXT);
             CREATE TABLE workflow_events(sequence INTEGER PRIMARY KEY, run_id TEXT, status TEXT);
             CREATE INDEX workflow_runs_workspace
                 ON workflow_runs(json_extract(payload, '$.workspace_id'))
                 WHERE json_extract(payload, '$.workspace_id') IS NOT NULL;
             CREATE INDEX workflow_events_run ON workflow_events(run_id, sequence);",
        )?;
        let watermark: i64 = empty.query_row(sql, ["w"], |row| row.get(0))?;
        assert_eq!(watermark, 0);
        Ok(())
    }

    #[test]
    fn unfinished_checkpoint_preserves_native_and_legacy_timestamps() {
        let db = Connection::open_in_memory().unwrap();
        for (input, expected) in [
            (
                rusqlite::types::Value::Integer(1797405585),
                json!(1797405585),
            ),
            (
                rusqlite::types::Value::Text("2026-01-02T03:04:05Z".into()),
                json!("2026-01-02T03:04:05Z"),
            ),
            (rusqlite::types::Value::Null, Value::Null),
        ] {
            let value = db
                .query_row(
                    "SELECT 'run', 'queued', 'base', 'task', 3, ?1, 1",
                    [input],
                    |row| row_value(View::Unfinished, row, "base"),
                )
                .unwrap();
            assert_eq!(value["saved_at"], expected);
        }
    }

    #[test]
    fn borrowed_queue_text_preserves_projection_and_type_errors() {
        let db = Connection::open_in_memory().unwrap();
        let unfinished = db
            .query_row(
                "SELECT 'run', 'queued', NULL, 'task-界', NULL, 'legacy', 0",
                [],
                |row| row_value(View::Unfinished, row, "base"),
            )
            .unwrap();
        assert_eq!(
            unfinished,
            json!({
                "run_id": "run", "task_id": "task-界", "status": "queued",
                "base_sha": null, "stale_base": true, "revision": 0,
                "saved_at": "legacy", "has_draft": false, "tool": "dev_context",
            })
        );
        let candidate = db
            .query_row(
                "SELECT 'run', 'base', 'tree', 'approved', 2, 1, 0, 1, 0",
                [],
                |row| row_value(View::Candidates, row, "base"),
            )
            .unwrap();
        assert_eq!(
            candidate,
            json!({
                "run_id": "run", "base_sha": "base", "tree_sha": "tree",
                "review_decision": "approved", "conflict": false, "published": true,
                "publication_count": 1, "stale_base": false,
                "merged": null, "deployed": null, "duplicate_count": 1,
            })
        );
        for sql in [
            "SELECT NULL",
            "SELECT 12",
            "SELECT x'FF'",
            "SELECT CAST(x'FF' AS TEXT)",
        ] {
            db.query_row(sql, [], |row| {
                let previous = row.get::<_, String>(0);
                let current = required_text(row, 0);
                assert_eq!(
                    previous.unwrap_err().to_string(),
                    current.unwrap_err().to_string()
                );
                Ok(())
            })
            .unwrap();
        }
    }

    #[test]
    fn unfinished_cursor_round_trips_with_view_key() {
        let head = "c".repeat(40);
        let scope = View::Unfinished.scope("w", &head);
        let wire = WireCursor {
            scope,
            sequence: 7,
            offset: 3,
        };
        let token = base64_url(&serde_json::to_vec(&wire).unwrap());
        let decoded = decode_cursor(&token, scope).unwrap();
        assert_eq!(decoded.sequence, Some(7));
        assert_eq!(decoded.offset, 3);
    }

    #[test]
    fn cursor_text_comparison_preserves_json_string_semantics() {
        for (encoded, expected) in [
            (r#""workspace""#, "workspace"),
            (r#""w\u006frkspace""#, "workspace"),
            (r#""日本語🙂""#, "日本語🙂"),
            (r#""\ud83d\ude42""#, "🙂"),
            (r#""a\\b""#, "a\\b"),
            (r#""a\"b""#, "a\"b"),
            (r#""a\/b""#, "a/b"),
            (r#""""#, ""),
            (r#""other""#, "workspace"),
            ("null", "null"),
            ("42", "42"),
            (r#"["workspace"]"#, "workspace"),
            (r#"{"text":"workspace"}"#, "workspace"),
            (r#""\ud800""#, "�"),
        ] {
            let raw: &RawValue = serde_json::from_str(encoded).unwrap();
            assert_eq!(
                cursor_text_matches(raw, expected),
                serde_json::from_str::<String>(encoded).is_ok_and(|text| text == expected),
                "{encoded}"
            );
        }
        let raw = r#"{"workspace_id":"\u0077","head_sha":"\u0068","sequence":0,"offset":0,"view":"unfinish\u0065d"}"#;
        assert!(
            decode_cursor(
                &base64_url(raw.as_bytes()),
                View::Unfinished.scope("w", "h")
            )
            .is_ok()
        );
    }

    #[test]
    fn ambiguous_cursor_fields_are_rejected() {
        let scope = View::Candidates.scope("w", "h");
        for raw in [
            r#"{"workspace_id":"other","workspace_id":"w","head_sha":"h","sequence":0,"offset":0}"#,
            r#"{"workspace_id":"w","head_sha":"other","head_sha":"h","sequence":0,"offset":0}"#,
            r#"{"workspace_id":"w","head_sha":"h","sequence":9,"sequence":0,"offset":0}"#,
            r#"{"workspace_id":"w","head_sha":"h","sequence":0,"offset":9,"off\u0073et":0}"#,
        ] {
            assert_eq!(
                decode_cursor(&base64_url(raw.as_bytes()), scope).unwrap_err(),
                BAD_SCOPE,
                "{raw}"
            );
        }
        for raw in [
            r#"{"workspace_id":"w","head_sha":"h","sequence":0,"offset":0,"view":null}"#,
            r#"["w","h",0,0]"#,
            r#"{"workspace_id":"w","head_sha":"h","sequence":0}"#,
        ] {
            assert_eq!(
                decode_cursor(&base64_url(raw.as_bytes()), scope).unwrap_err(),
                BAD_SCOPE
            );
        }
        let unfinished = View::Unfinished.scope("w", "h");
        let raw = r#"{"workspace_id":"w","head_sha":"h","sequence":0,"offset":0,"view":"unfinished","view":"unfinished"}"#;
        assert_eq!(
            decode_cursor(&base64_url(raw.as_bytes()), unfinished).unwrap_err(),
            BAD_SCOPE
        );
        let raw = r#"{"workspace_id":"w","head_sha":"h","sequence":9999999999999999999999999999,"offset":0}"#;
        assert_eq!(
            decode_cursor(&base64_url(raw.as_bytes()), scope)
                .unwrap()
                .sequence,
            None
        );
        let valid = r#"{"workspace_id":"w","head_sha":"h","sequence":0,"offset":0}"#;
        assert_eq!(
            decode_cursor(&base64_url(valid.as_bytes()), scope)
                .unwrap()
                .offset,
            0
        );
    }

    #[test]
    fn cross_view_cursor_is_rejected() {
        let head = "d".repeat(40);
        let unfinished = View::Unfinished.scope("w", &head);
        let candidates = View::Candidates.scope("w", &head);
        let wire = WireCursor {
            scope: unfinished,
            sequence: 0,
            offset: 0,
        };
        let token = base64_url(&serde_json::to_vec(&wire).unwrap());
        assert_eq!(decode_cursor(&token, candidates).unwrap_err(), BAD_SCOPE);
    }
}
