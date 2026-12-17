//! Differential harness for the shared v10 run reader and scoped queue adapter.
use std::{
    env,
    path::PathBuf,
    time::{Duration, Instant},
};

use serde::Deserialize;
use serde_json::{Value, json};

use crate::{
    Failure,
    fixture::Fixture,
    queue_ledger,
    scoped_queue::{View, planned_steps, read_registered},
};

fn read_run(fixture: &Fixture<'_>, run_id: &str) -> Result<(Value, Option<String>), Failure> {
    let run = crate::workflow_runs::stored_run(&fixture.database()?, run_id)?
        .ok_or(crate::workflow_runs::RunError::Unknown)?;
    let value = run.data();
    Ok((
        json!({
            "run_id": run_id, "status": run.status(), "task_id": value["beads_task"],
            "review_decision": value["review"]["decision"], "review_verified_tree": value["review"]["verified_tree"],
        }),
        value["dispatch_wait"]["reason"].as_str().map(str::to_owned),
    ))
}

fn fixture_root() -> PathBuf {
    PathBuf::from(env::var_os("MCP_LAB_WORKFLOW_FIXTURE").expect("disposable fixture"))
}

fn ordered(actual: &Value, expected: &Value) {
    // Serialization compares insertion order, arrays and types.
    assert_eq!(
        serde_json::to_string(actual).unwrap(),
        serde_json::to_string(expected).unwrap(),
    );
}

#[derive(Deserialize)]
struct Contract {
    runs: Vec<Value>,
    blocked: String,
    bad_run: String,
}

#[test]
#[ignore = "the real Python MCP fixture is built by check_workflow_contract.py"]
fn matches_actual_python_workflow_fixtures() {
    let root = fixture_root();
    let manifest = Fixture::open_disposable(&root, false).unwrap();
    let contract: Contract = serde_json::from_slice(
        &manifest
            .root()
            .read_file("contract.json", 64 * 1024)
            .unwrap(),
    )
    .unwrap();
    let before = root.join("before");
    let fixture = Fixture::open_disposable(&before, false).unwrap();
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
    for bad in ["linked", "old-schema", "with-sidecar"] {
        let path = root.join(bad);
        assert!(
            Fixture::open_disposable(&path, false)
                .and_then(|f| f.database())
                .is_err(),
            "{bad}"
        );
    }
    let bad = root.join("bad-run");
    let fixture = Fixture::open_disposable(&bad, false).unwrap();
    assert_eq!(
        read_run(&fixture, &contract.bad_run)
            .unwrap_err()
            .to_string(),
        "inconsistent workflow identity in closed fixture"
    );
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Snapshot {
    Before,
    Foreign,
    After,
    Updated,
    Misbound,
}

impl Snapshot {
    fn directory(self) -> &'static str {
        match self {
            Self::Before => "before",
            Self::Foreign => "foreign",
            Self::After => "after",
            Self::Updated => "updated",
            Self::Misbound => "misbound",
        }
    }
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Expectation {
    Page {
        expected: Value,
        emit: Option<String>,
    },
    Refusal {
        reason: String,
    },
}

#[derive(Deserialize)]
struct Request {
    snapshot: Snapshot,
    workspace_id: String,
    view: View,
    cursor: Option<String>,
    limit: i64,
    #[serde(flatten)]
    expectation: Expectation,
}

#[derive(Deserialize)]
struct QueueContract {
    requests: Vec<Request>,
    plan_workspace: Option<String>,
}

#[test]
#[ignore = "check_workflow_contract.py --with-fixture-git builds the actual Git/SQLite fixture"]
fn matches_actual_scoped_queue() {
    let root = fixture_root();
    let fixture = Fixture::open_disposable(&root, false).unwrap();
    let contract: QueueContract =
        serde_json::from_slice(&fixture.root().read_file("queue.json", 128 * 1024).unwrap())
            .unwrap();
    for request in contract.requests {
        let name = request.snapshot.directory();
        let path = root.join(name);
        let snapshot = Fixture::open_disposable(&path, false).unwrap();
        let actual = read_registered(
            &snapshot,
            &fixture,
            &request.workspace_id,
            request.view,
            request.cursor.as_deref(),
            request.limit,
        );
        match request.expectation {
            Expectation::Page { expected, emit } => {
                let actual = actual.unwrap_or_else(|e| panic!("{name} unexpectedly refused: {e}"));
                ordered(&actual, &expected);
                if let Some(label) = emit {
                    println!(
                        "QUEUE_CURSOR {label} {}",
                        actual["next_cursor"].as_str().unwrap()
                    );
                }
            }
            Expectation::Refusal { reason } => {
                assert_eq!(actual.unwrap_err().to_string(), reason, "{name}")
            }
        }
    }
    if let Some(workspace) = contract.plan_workspace {
        let before = root.join("before");
        let before = Fixture::open_disposable(&before, false).unwrap();
        let foreign = root.join("foreign");
        let foreign = Fixture::open_disposable(&foreign, false).unwrap();
        for (name, view) in [
            ("candidates", View::Candidates),
            ("unfinished", View::Unfinished),
        ] {
            let small = planned_steps(&before, &workspace, view);
            let large = planned_steps(&foreign, &workspace, view);
            assert_eq!(small, large, "unrelated history changed VM work for {name}");
            assert!(small.iter().all(|count| *count > 0));
            println!("QUEUE_PLAN {name} {small:?} {large:?}");
        }
    }
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum LedgerFixture {
    Empty,
    Fallback,
    Dense,
    Busy,
    Missing,
    Old,
    UnsafeMode,
    LinkedDb,
    Sidecar,
}

impl LedgerFixture {
    fn directory(&self) -> &'static str {
        match self {
            Self::Empty => "empty",
            Self::Fallback => "fallback",
            Self::Dense => "dense",
            Self::Busy => "busy",
            Self::Missing => "missing",
            Self::Old => "old",
            Self::UnsafeMode => "unsafe-mode",
            Self::LinkedDb => "linked-db",
            Self::Sidecar => "sidecar",
        }
    }
}

#[derive(Deserialize)]
#[serde(untagged)]
enum LedgerExpectation {
    Success { expected: Value },
    Refusal { failure: queue_ledger::Unavailable },
}

#[derive(Deserialize)]
struct LedgerCase {
    fixture: LedgerFixture,
    #[serde(default)]
    expired: bool,
    #[serde(flatten)]
    expectation: LedgerExpectation,
}

#[test]
#[ignore = "check_workflow_contract.py builds the exact Python global queue fixture"]
fn matches_actual_global_queue() {
    let path = fixture_root();
    let root = Fixture::open_disposable(&path, false).unwrap();
    let cases: Vec<LedgerCase> =
        serde_json::from_slice(&root.root().read_file("ledger.json", 64 * 1024).unwrap()).unwrap();
    for case in cases {
        let directory = path.join(case.fixture.directory());
        let rollback = matches!(case.fixture, LedgerFixture::Busy);
        let fixture = Fixture::open_disposable(&directory, rollback).unwrap();
        let now = Instant::now();
        let deadline = if case.expired {
            now
        } else {
            now + Duration::from_secs(2)
        };
        let observed = queue_ledger::read(&fixture, deadline);
        match case.expectation {
            LedgerExpectation::Success { expected } => {
                let snapshot =
                    observed.unwrap_or_else(|e| panic!("{}: {e:?}", case.fixture.directory()));
                ordered(&serde_json::to_value(snapshot).unwrap(), &expected);
            }
            LedgerExpectation::Refusal { failure } => {
                assert_eq!(
                    observed.unwrap_err(),
                    failure,
                    "{}",
                    case.fixture.directory()
                );
            }
        }
        if rollback {
            assert!(
                now.elapsed() < Duration::from_secs(1),
                "fixture lock timeout escaped its bound"
            );
        }
    }
}
