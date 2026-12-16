//! Test-only v10 read projections. No MCP endpoint, Git resolution, Broker,
//! session issuance, log reads, or legacy workflow import.

use std::{
    env,
    path::{Path, PathBuf},
};

use rusqlite::{OptionalExtension, params};
use serde::Deserialize;
use serde_json::{Value, json};

use crate::{
    Failure,
    fixture::{Fixture, is_canonical_uuid},
};

const LAST_EVENT: &str = "SELECT MAX(sequence) FROM workflow_events WHERE run_id = r.id";
const BAD_SCOPE: &str = "queue cursor does not match this workspace and HEAD";
const STALE: &str = "queue changed since the cursor was issued; restart paging";

fn lower_oid(value: &str, lengths: &[usize]) -> bool {
    lengths.contains(&value.len())
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn read_run(fixture: &Fixture<'_>, run_id: &str) -> Result<(Value, Option<String>), Failure> {
    if !lower_oid(run_id, &[32]) {
        return Err("use a valid workflow run ID".into());
    }
    // Project fields from one recorded row, not private run payloads.
    let row = fixture
        .database()?
        .query_row(
            "SELECT status, json_extract(payload, '$.id'), json_extract(payload, '$.status'),
                    json_extract(payload, '$.beads_task'), json_extract(payload, '$.review.decision'),
                    json_extract(payload, '$.review.verified_tree'), json_extract(payload, '$.dispatch_wait.reason')
             FROM workflow_runs WHERE id = ?1",
            [run_id],
            |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, Option<String>>(3)?,
                    r.get::<_, Option<String>>(4)?,
                    r.get::<_, Option<String>>(5)?,
                    r.get::<_, Option<String>>(6)?,
                ))
            },
        )
        .optional()?
        .ok_or("unknown local run")?;
    let (status, payload_id, payload_status, task_id, decision, tree, dispatch_wait) = row;
    if payload_id != run_id || status != payload_status {
        return Err("inconsistent workflow identity in closed fixture".into());
    }
    Ok((
        json!({
            "run_id": run_id, "status": status, "task_id": task_id,
            "review_decision": decision, "review_verified_tree": tree,
        }),
        dispatch_wait,
    ))
}

#[derive(Deserialize)]
struct Scope {
    workspace_id: String,
    head_sha: String,
    view: String,
}

// The differential harness decodes the canonical Python wire cursor. This
// helper checks its decoded scope and watermark, not its base64 representation.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Cursor {
    workspace_id: String,
    head_sha: String,
    view: String,
    sequence: i64,
    offset: i64,
}

fn scoped_offset(scope: &Scope, cursor: Option<&Cursor>, limit: u8) -> Result<i64, Failure> {
    if scope.view != "unfinished"
        || !is_canonical_uuid(&scope.workspace_id)
        || !lower_oid(&scope.head_sha, &[40, 64])
        || !(1..=100).contains(&limit)
    {
        return Err("expected a bounded unfinished view for a synthetic workspace and HEAD".into());
    }
    match cursor {
        None => Ok(0),
        Some(c)
            if c.workspace_id == scope.workspace_id
                && c.head_sha == scope.head_sha
                && c.view == scope.view
                && c.sequence >= 0
                && c.offset >= 0 =>
        {
            Ok(c.offset)
        }
        Some(_) => Err(BAD_SCOPE.into()),
    }
}

fn read_unfinished(
    fixture: &Fixture<'_>,
    scope: &Scope,
    cursor: Option<&Cursor>,
    limit: u8,
) -> Result<Value, Failure> {
    let offset = scoped_offset(scope, cursor, limit)?;
    let mut db = fixture.database()?;
    // The watermark and page must be read from the same SQLite snapshot.
    let tx = db.transaction()?;
    let sequence: i64 = tx.query_row(
        &format!(
            "SELECT COALESCE(MAX(({LAST_EVENT})), 0) FROM workflow_runs r
             WHERE json_extract(r.payload, '$.workspace_id') = ?1"
        ),
        [&scope.workspace_id],
        |r| r.get(0),
    )?;
    if cursor.is_some_and(|c| c.sequence != sequence) {
        return Err(STALE.into());
    }
    let mut query = tx.prepare(&format!(
        "SELECT r.id, r.status, json_extract(payload, '$.base_commit'),
            json_extract(payload, '$.beads_task'), json_extract(payload, '$.checkpoint.revision'),
            json_extract(payload, '$.checkpoint.saved_at'),
            json_extract(payload, '$.checkpoint.sha256') IS NOT NULL
         FROM workflow_runs r
         JOIN workflow_events e ON e.sequence = ({LAST_EVENT})
         WHERE json_extract(payload, '$.workspace_id') = ?1
           AND json_type(payload, '$.beads_task') = 'text'
           AND json_extract(payload, '$.beads_outcome') IS NULL
           AND r.status IN ('awaiting_candidate','queued','running','interrupted','failed','verified')
         ORDER BY e.sequence DESC LIMIT ?2 OFFSET ?3"
    ))?;
    let mut rows = query.query(params![scope.workspace_id, i64::from(limit) + 1, offset])?;
    let mut runs = Vec::new();
    let mut next = None;
    while let Some(row) = rows.next()? {
        if runs.len() == usize::from(limit) {
            next = Some(json!({
                "workspace_id": scope.workspace_id, "head_sha": scope.head_sha, "view": scope.view,
                "sequence": sequence, "offset": offset.checked_add(i64::from(limit)).ok_or("queue offset overflow")?,
            }));
            break;
        }
        let base: Option<String> = row.get(2)?;
        runs.push(json!({
            "run_id": row.get::<_, String>(0)?, "task_id": row.get::<_, String>(3)?,
            "status": row.get::<_, String>(1)?, "base_sha": base,
            "stale_base": base.as_deref() != Some(scope.head_sha.as_str()),
            "revision": row.get::<_, Option<i64>>(4)?.unwrap_or(0), "saved_at": row.get::<_, Option<String>>(5)?,
            "has_draft": row.get::<_, bool>(6)?, "tool": "dev_context",
        }));
    }
    Ok(json!({
        "workspace_id": scope.workspace_id, "head_sha": scope.head_sha,
        "view": scope.view, "runs": runs, "next_cursor": next,
    }))
}

#[derive(Deserialize)]
struct Page {
    snapshot: String,
    scope: Scope,
    cursor: Option<Cursor>,
    limit: u8,
    expected: Value,
}

#[derive(Deserialize)]
struct Refusal {
    snapshot: String,
    scope: Scope,
    cursor: Cursor,
    reason: String,
}

#[derive(Deserialize)]
struct Contract {
    runs: Vec<Value>,
    blocked: String,
    pages: Vec<Page>,
    refusals: Vec<Refusal>,
    bad_run: String,
}

fn ordered(actual: &Value, expected: &Value) {
    // Serialization compares field insertion order as well as arrays and types.
    assert_eq!(
        serde_json::to_string(actual).unwrap(),
        serde_json::to_string(expected).unwrap(),
    );
}

#[test]
fn rejects_unscoped_or_unbounded_pages() {
    let scope = Scope {
        workspace_id: "e733ebf5-dda5-4c0a-b36d-01b58b3a5169".into(),
        head_sha: "a".repeat(40),
        view: "unfinished".into(),
    };
    assert!(scoped_offset(&scope, None, 0).is_err());
    let bad = Cursor {
        workspace_id: scope.workspace_id.clone(),
        head_sha: scope.head_sha.clone(),
        view: scope.view.clone(),
        sequence: 0,
        offset: -1,
    };
    assert_eq!(
        scoped_offset(&scope, Some(&bad), 3)
            .unwrap_err()
            .to_string(),
        BAD_SCOPE
    );
}

#[test]
#[ignore = "the real Python MCP fixture is built by check_workflow_contract.py"]
fn matches_actual_python_workflow_fixtures() {
    let root = PathBuf::from(env::var_os("MCP_LAB_WORKFLOW_FIXTURE").expect("disposable fixture"));
    assert!(root.starts_with("/tmp") && root.as_path() != Path::new("/tmp"));
    let manifest = Fixture::open(&root, false).unwrap();
    let contract: Contract = serde_json::from_slice(
        &manifest
            .root()
            .read_file("contract.json", 64 * 1024)
            .unwrap(),
    )
    .unwrap();
    let before = root.join("before");
    let fixture = Fixture::open(&before, false).unwrap();
    for expected in contract.runs {
        let run_id = expected["run_id"].as_str().unwrap();
        let (actual, wait) = read_run(&fixture, run_id).unwrap();
        ordered(&actual, &expected);
        if run_id == contract.blocked {
            assert_eq!(wait.as_deref(), Some("beads_not_ready"));
            assert_eq!(actual["status"], "queued");
        }
    }
    assert!(read_run(&fixture, "../not-a-run").is_err());
    assert_eq!(
        read_run(&fixture, &"f".repeat(32)).unwrap_err().to_string(),
        "unknown local run"
    );
    for page in contract.pages {
        assert!(["before", "after"].contains(&page.snapshot.as_str()));
        let path = root.join(&page.snapshot);
        let fixture = Fixture::open(&path, false).unwrap();
        ordered(
            &read_unfinished(&fixture, &page.scope, page.cursor.as_ref(), page.limit).unwrap(),
            &page.expected,
        );
    }
    for refusal in contract.refusals {
        assert!(["before", "after"].contains(&refusal.snapshot.as_str()));
        let path = root.join(&refusal.snapshot);
        let fixture = Fixture::open(&path, false).unwrap();
        let error =
            read_unfinished(&fixture, &refusal.scope, Some(&refusal.cursor), 2).unwrap_err();
        assert_eq!(error.to_string(), refusal.reason);
    }
    for bad in ["linked", "old-schema", "with-sidecar"] {
        let path = root.join(bad);
        assert!(
            Fixture::open(&path, false)
                .and_then(|f| f.database())
                .is_err(),
            "{bad}"
        );
    }
    let bad = root.join("bad-run");
    let fixture = Fixture::open(&bad, false).unwrap();
    assert_eq!(
        read_run(&fixture, &contract.bad_run)
            .unwrap_err()
            .to_string(),
        "inconsistent workflow identity in closed fixture"
    );
}
