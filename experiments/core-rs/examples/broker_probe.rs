//! Docker E2E only. Exercise the real Broker as the unprivileged Core UID.
use rusqlite::{Connection, OpenFlags};
use serde_json::{Value, json};
use std::{
    io::{BufRead, BufReader, Read, Write},
    os::unix::net::UnixStream,
    time::{Duration, Instant},
};

fn call(request: Value) -> Value {
    let mut socket = UnixStream::connect("/state/run/broker.sock").unwrap();
    let timeout = Some(Duration::from_secs(5));
    socket.set_read_timeout(timeout).unwrap();
    socket.set_write_timeout(timeout).unwrap();
    writeln!(socket, "{request}").unwrap();
    let mut line = String::new();
    BufReader::new(socket.take(4 << 20))
        .read_line(&mut line)
        .unwrap();
    let reply: Value = serde_json::from_str(&line).unwrap();
    assert_eq!(reply["ok"], true, "{reply}");
    reply["result"].clone()
}
fn main() {
    let image = std::env::args().nth(1).expect("image");
    call(json!({"operation":"health"}));
    let start = call(
        json!({"operation":"worker.start","image":image,"argv":["--version"],"idempotency_key":"e2e-roundtrip"}),
    );
    let id = start["worker_id"].as_str().unwrap();
    let deadline = Instant::now() + Duration::from_secs(60);
    loop {
        let status = call(json!({"operation":"worker.status","worker_id":id}));
        if status["state"] != "running" {
            break;
        }
        assert!(Instant::now() < deadline, "worker timed out");
        std::thread::sleep(Duration::from_millis(250));
    }
    let result = call(json!({"operation":"worker.result","worker_id":id}));
    assert_eq!(result["state"], "done", "{result}");
    assert_eq!(result["exit_code"], 0);
    assert!(
        result["stdout"]
            .as_str()
            .unwrap()
            .trim()
            .ends_with(env!("CARGO_PKG_VERSION")),
        "{result}"
    );
    let db = Connection::open_with_flags(
        "/state/broker/broker.sqlite3",
        OpenFlags::SQLITE_OPEN_READ_ONLY,
    )
    .unwrap();
    for op in ["health", "worker.start", "worker.status", "worker.result"] {
        let count: i64 = db
            .query_row(
                "SELECT COUNT(*) FROM broker_audit WHERE operation=? AND outcome='ok'",
                [op],
                |r| r.get(0),
            )
            .unwrap();
        assert!(count > 0, "missing audit for {op}");
    }
    println!("Worker {id} completed and all four operations were audited");
}
