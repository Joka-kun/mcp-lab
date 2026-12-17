//! Test-only adapter for check_broker.py. No transport or worker launch.
use mcp_lab_worker_lifecycle::{
    Outcome, Supervisor,
    check::{Disposition, Operation, Refusal, Reply, Target, WorkerState},
};
use serde_json::{Value, json};
use std::num::NonZeroI32;

fn receipt(json: &Value) -> Reply {
    if json.is_null() {
        return Reply::Uncertain;
    }
    if let Some(reason) = json.get("error") {
        return Reply::StartRefused(match reason.as_str().unwrap() {
            "admission" => Refusal::Admission,
            "resource_impossible" => Refusal::Impossible,
            "launch" => Refusal::Launch,
            _ => panic!("unexpected Broker error"),
        });
    }
    let id = json["worker_id"].as_str().unwrap();
    let worker = u128::from_str_radix(id, 16).unwrap();
    assert_eq!(format!("{worker:032x}"), id);
    let state = json["state"].as_str().unwrap();
    if let Some(cancelled) = json.get("cancelled") {
        let accepted = cancelled.as_bool().unwrap();
        assert!(!accepted || state == "cancelled");
        return Reply::CancelAck(worker, accepted);
    }
    let exit = match &json["exit_code"] {
        Value::Null => None,
        n => Some(i32::try_from(n.as_i64().unwrap()).unwrap()),
    };
    Reply::Report(
        worker,
        match (state, exit) {
            ("done", Some(0)) => WorkerState::Done,
            ("running", None) => WorkerState::Running,
            ("failed", Some(0)) => panic!("failed with zero exit"),
            ("failed", code) => WorkerState::Failed(code.and_then(NonZeroI32::new)),
            ("cancelled", code) => WorkerState::Cancelled(code),
            _ => panic!("inconsistent worker result"),
        },
    )
}

#[test]
#[ignore = "requires check_broker.py disposable BrokerService trace"]
fn replay_disposable_broker_trace() {
    use Disposition::*;
    let data = std::env::var("MCP_LAB_TEST_CHECK_TRACES").unwrap();
    assert!(data.len() < 16384);
    let traces: Value = serde_json::from_str(&data).unwrap();
    let cases = [
        ("success", 1, Passed),
        ("cached", 1, Passed),
        ("failed", 2, Failed(NonZeroI32::new(4))),
        ("timeout", 3, Failed(NonZeroI32::new(124))),
        ("launch", 4, Refused(Refusal::Launch)),
        ("impossible", 5, Refused(Refusal::Impossible)),
        ("recovered", 6, Passed),
        ("cancelled", 7, Cancelled),
        ("admission", 8, Deferred),
        ("already_finished", 9, Passed),
        ("cancelled_launch_failure", 10, Failed(None)),
    ];
    assert_eq!(traces.as_object().unwrap().len(), cases.len());
    for (name, attempt, expected) in cases {
        let mut dispatcher = Supervisor::new(1.try_into().unwrap());
        let mut check = dispatcher.reserve_check(10, attempt).unwrap();
        dispatcher.request_stop();
        for row in traces[name].as_array().unwrap() {
            if row["operation"] == "worker.cancel" {
                check.request_cancel();
            }
            let ticket = check.take_request().unwrap();
            let operation = match ticket.operation() {
                Operation::Start => "worker.start",
                Operation::Status => "worker.status",
                Operation::Cancel => "worker.cancel",
                Operation::Result => "worker.result",
            };
            let lookup = match ticket.target() {
                Target::Key(key) => json!({"idempotency_key":key}),
                Target::Worker(worker) => json!({"worker_id":format!("{worker:032x}")}),
            };
            assert_eq!(row["operation"], operation, "{name}");
            assert_eq!(row["lookup"], lookup, "{name}");
            check.receive(&ticket, receipt(&row["reply"])).unwrap();
            assert_eq!(dispatcher.in_flight(), 1);
        }
        dispatcher
            .finish_check(&mut check, |result| {
                assert_eq!(result.attempt_id, attempt);
                assert_eq!(result.disposition, expected, "{name}");
                true
            })
            .unwrap();
        assert_eq!(
            dispatcher.exit_outcome(),
            Some(match expected {
                Passed | Deferred => Outcome::Clean,
                _ => Outcome::Failed,
            })
        );
    }
}
