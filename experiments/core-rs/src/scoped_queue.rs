//! Fixture-only scoped queue read. No global overview, capacity or MCP route.
use std::{collections::BTreeMap, path::Path};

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
    let mut output = String::new();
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

fn decode_cursor(token: &str, scope: Scope<'_>) -> Result<Cursor, &'static str> {
    let bytes = decode_base64_url(token)?;
    let raw: &RawValue = serde_json::from_slice(&bytes).map_err(|_| BAD_CURSOR)?;
    let object: BTreeMap<String, &RawValue> =
        serde_json::from_str(raw.get()).map_err(|_| BAD_SCOPE)?;
    let text = |key| serde_json::from_str::<String>(object.get(key)?.get()).ok();
    let matches_view = match scope.view {
        None => !object.contains_key("view"),
        Some(view) => text("view").as_deref() == Some(view),
    };
    if object.len() != 4 + usize::from(scope.view.is_some())
        || text("workspace_id").as_deref() != Some(scope.workspace_id)
        || text("head_sha").as_deref() != Some(scope.head_sha)
        || !matches_view
    {
        return Err(BAD_SCOPE);
    }
    Ok(Cursor {
        sequence: nonnegative_integer(object.get("sequence").ok_or(BAD_SCOPE)?)?,
        offset: nonnegative_integer(object.get("offset").ok_or(BAD_SCOPE)?)?.ok_or(BAD_SCOPE)?,
    })
}

const LAST_EVENT: &str = "SELECT MAX(sequence) FROM workflow_events
    INDEXED BY workflow_events_run WHERE run_id=r.id";
const CANDIDATE_ACTIVITY: &str = "AND (r.status='verified' OR EXISTS (
    SELECT 1 FROM workflow_events v INDEXED BY workflow_events_run
    WHERE v.run_id=r.id AND v.status='verified'
))";

fn watermark_sql(view: View) -> String {
    let history = match view {
        View::Candidates => CANDIDATE_ACTIVITY,
        View::Unfinished => "",
    };
    format!(
        "SELECT COALESCE(MAX(({LAST_EVENT})), 0)
         FROM workflow_runs AS r INDEXED BY workflow_runs_workspace
         WHERE json_extract(r.payload, '$.workspace_id')=?1 {history}"
    )
}

fn page_sql(view: View) -> String {
    match view {
        View::Unfinished => format!(
            "SELECT r.id, r.status, json_extract(r.payload,'$.base_commit'),
                    json_extract(r.payload,'$.beads_task'),
                    json_extract(r.payload,'$.checkpoint.revision'),
                    json_extract(r.payload,'$.checkpoint.saved_at'),
                    json_extract(r.payload,'$.checkpoint.sha256') IS NOT NULL
             FROM workflow_runs r INDEXED BY workflow_runs_workspace
             JOIN workflow_events e ON e.sequence=({LAST_EVENT})
             WHERE json_extract(r.payload,'$.workspace_id')=?1
               AND json_type(r.payload,'$.beads_task')='text'
               AND json_extract(r.payload,'$.beads_outcome') IS NULL
               AND r.status IN ('awaiting_candidate','queued','running','interrupted','failed','verified')
             ORDER BY e.sequence DESC LIMIT ?2 OFFSET ?3"
        ),
        View::Candidates => format!(
            "
            WITH receipts AS MATERIALIZED (
                SELECT id, json_extract(payload,'$.base_commit') AS base,
                       json_extract(payload,'$.attempts[#-1].verified_tree') AS tree,
                       json_extract(payload,'$.review.verified_tree') AS reviewed,
                       json_extract(payload,'$.review.decision') AS verdict,
                       CASE WHEN ({DELIVERY_STATUS})='published' THEN 1 ELSE 0 END AS published
                FROM workflow_runs INDEXED BY workflow_runs_workspace
                WHERE status='verified' AND json_extract(payload,'$.workspace_id')=?1
            ), scoped AS (
                SELECT id,base,tree,published,
                       CASE WHEN verdict IN ('approved','changes_requested','rejected') THEN verdict END AS decision,
                       CASE WHEN verdict='approved' AND reviewed IS NOT tree THEN 1 ELSE 0 END AS invalid
                FROM receipts
                WHERE typeof(base)='text' AND length(base) IN (40,64) AND base NOT GLOB '*[^0-9a-f]*'
                  AND typeof(tree)='text' AND length(tree) IN (40,64) AND tree NOT GLOB '*[^0-9a-f]*'
            ), ranked AS (
                SELECT id,base,tree,decision,COUNT(*) OVER g AS copies,
                       SUM(published) OVER g AS publications,MAX(invalid) OVER g AS mismatch,
                       MAX(decision='approved') OVER g AS approved,
                       MAX(decision IN ('changes_requested','rejected')) OVER g AS opposed,
                       ROW_NUMBER() OVER (g ORDER BY (decision='approved') DESC,
                                         invalid,published DESC,id) AS rank
                FROM scoped WINDOW g AS (PARTITION BY base,tree)
            ) SELECT id,base,tree,decision,copies,publications,mismatch,approved,opposed
              FROM ranked WHERE rank=1 ORDER BY base,tree LIMIT ?2 OFFSET ?3"
        ),
    }
}

fn row_value(view: View, row: &Row<'_>, head: &str) -> rusqlite::Result<Value> {
    Ok(match view {
        View::Unfinished => {
            let base: Option<String> = row.get(2)?;
            // Native checkpoints use Unix seconds; retain legacy text values.
            let saved_at = match row.get_ref(5)? {
                rusqlite::types::ValueRef::Text(_) => json!(row.get::<_, String>(5)?),
                _ => json!(row.get::<_, Option<i64>>(5)?),
            };
            json!({
                "run_id": row.get::<_, String>(0)?, "task_id": row.get::<_, String>(3)?,
                "status": row.get::<_, String>(1)?, "base_sha": base,
                "stale_base": base.as_deref() != Some(head), "revision": row.get::<_, Option<i64>>(4)?.unwrap_or(0),
                "saved_at": saved_at, "has_draft": row.get::<_, bool>(6)?, "tool": "dev_context",
            })
        }
        View::Candidates => {
            let base: String = row.get(1)?;
            let publications: i64 = row.get(5)?;
            let conflict = row.get::<_, bool>(6)?
                || (row.get::<_, Option<bool>>(7)?.unwrap_or(false)
                    && row.get::<_, Option<bool>>(8)?.unwrap_or(false));
            let decision = if conflict {
                None
            } else {
                row.get::<_, Option<String>>(3)?
            };
            json!({
                "run_id": row.get::<_, String>(0)?, "base_sha": base, "tree_sha": row.get::<_, String>(2)?,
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
    read_page(&tx, view, view.scope(&canonical_id, &head), token, limit)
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
    let sequence: i64 =
        db.query_row(&watermark_sql(view), [scope.workspace_id], |row| row.get(0))?;
    if cursor.is_some_and(|value| value.sequence != Some(sequence)) {
        return Err(STALE.into());
    }
    let mut query = db.prepare(&page_sql(view))?;
    let mut rows = query.query(params![scope.workspace_id, limit + 1, offset])?;
    let mut page = Vec::new();
    while page.len() < limit as usize {
        let Some(row) = rows.next()? else { break };
        page.push(row_value(view, row, scope.head_sha)?);
    }
    let next = if rows.next()?.is_some() {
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
        let mut statement = db.prepare(&sql).unwrap();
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
