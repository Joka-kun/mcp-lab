//! Test-only Unix replay of sanitized receipts from check_broker.py.
//! No Docker launch, live registry or actual Broker socket is accessed.
use mcp_lab_worker_lifecycle::{
    Outcome, Supervisor,
    broker::BrokerClient,
    check::{Disposition, Operation, Refusal, Reply, Target},
};
use serde_json::{Value, json};
use std::{
    io::{BufRead, BufReader, Write},
    num::NonZeroI32,
    os::unix::net::UnixListener,
    path::PathBuf,
    thread,
    time::Duration,
};

struct SocketDir(PathBuf);

impl SocketDir {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!("mcp-trace-{}", std::process::id()));
        std::fs::create_dir(&path).unwrap();
        Self(path)
    }

    fn socket(&self) -> PathBuf {
        self.0.join("b.sock")
    }
}

impl Drop for SocketDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

fn replay_once(listener: &UnixListener, reply: &Value) -> thread::JoinHandle<Value> {
    let listener = listener.try_clone().unwrap();
    // Only the envelope is recreated; the actual Broker's sanitized receipt
    // is passed verbatim through the same parser as the real worker client.
    let response = if reply.is_null() {
        None
    } else if let Some(code) = reply.get("error") {
        Some(json!({"ok": false, "error": {"code": code, "message": "disposable fixture"}}))
    } else {
        Some(json!({"ok": true, "result": reply}))
    };
    thread::spawn(move || {
        let (stream, _) = listener.accept().unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(2)))
            .unwrap();
        stream
            .set_write_timeout(Some(Duration::from_secs(2)))
            .unwrap();
        let mut reader = BufReader::new(stream);
        let mut line = String::new();
        reader.read_line(&mut line).unwrap();
        let request = serde_json::from_str(&line).unwrap();
        if let Some(response) = response {
            let stream = reader.get_mut();
            serde_json::to_writer(&mut *stream, &response).unwrap();
            stream.write_all(b"\n").unwrap();
        }
        request
    })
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
    let directory = SocketDir::new();
    let listener = UnixListener::bind(directory.socket()).unwrap();
    std::fs::set_permissions(
        directory.socket(),
        std::os::unix::fs::PermissionsExt::from_mode(0o600),
    )
    .unwrap();
    let client = BrokerClient::new(directory.socket(), Duration::from_secs(2)).unwrap();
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
            let server = replay_once(&listener, &row["reply"]);
            let fields = json!({});
            let reply = client.exchange(
                &ticket,
                (ticket.operation() == Operation::Start).then_some(&fields),
            );
            let reply = if row["reply"].is_null() {
                assert_eq!(reply.unwrap_err().code(), "protocol", "{name}");
                Reply::Uncertain
            } else {
                reply.unwrap_or_else(|error| panic!("{name}: {error}"))
            };
            let mut expected = lookup;
            expected["operation"] = json!(operation);
            assert_eq!(server.join().unwrap(), expected, "{name}");
            check.receive(&ticket, reply).unwrap();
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
