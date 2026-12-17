//! Bounded Unix-socket client for the MCP Lab Broker.
//!
//! The Broker remains the authority for workspace binding, image allowlists,
//! resource admission and execution. This client only transports one validated
//! request and translates its receipt into the worker check state machine.
use crate::check::{Operation, Refusal, Reply, Target, Ticket, WorkerId, WorkerState};
use rustix::{
    event::{PollFd, PollFlags, Timespec, poll},
    fs::{AtFlags, FileType, Mode, OFlags, Stat, open, statat},
    io::Errno,
    net::{AddressFamily, SocketAddrUnix, SocketFlags, SocketType, connect, socket_with, sockopt},
    process::geteuid,
};
use serde::{
    Deserialize,
    de::{self, MapAccess, Visitor},
    ser::{Serialize, SerializeMap, Serializer},
};
use serde_json::{Map, Value};
use std::io::{self, Read, Write};
use std::net::Shutdown;
use std::num::NonZeroI32;
use std::os::fd::{AsFd, AsRawFd};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

const MAX_LINE_BYTES: usize = 4 << 20;

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct BrokerError {
    code: String,
    message: String,
}

impl BrokerError {
    fn new(code: impl Into<String>, message: impl Into<String>) -> Self {
        Self {
            code: code.into(),
            message: message.into(),
        }
    }

    fn io(operation: &str, error: io::Error) -> Self {
        let code = match error.kind() {
            io::ErrorKind::TimedOut | io::ErrorKind::WouldBlock => "timeout",
            _ => "transport",
        };
        Self::new(code, format!("broker {operation} failed: {error}"))
    }

    fn protocol(message: impl Into<String>) -> Self {
        Self::new("protocol", message)
    }

    pub fn code(&self) -> &str {
        &self.code
    }

    pub fn message(&self) -> &str {
        &self.message
    }
}

impl std::fmt::Display for BrokerError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(formatter, "{}: {}", self.code, self.message)
    }
}

impl std::error::Error for BrokerError {}

#[derive(Clone, Debug)]
pub struct BrokerClient {
    socket_path: PathBuf,
    timeout: Duration,
}

impl BrokerClient {
    pub fn new(socket_path: impl Into<PathBuf>, timeout: Duration) -> Result<Self, BrokerError> {
        let socket_path = socket_path.into();
        if !socket_path.is_absolute() {
            return Err(BrokerError::new(
                "invalid",
                "broker socket path must be absolute",
            ));
        }
        if timeout.is_zero() {
            return Err(BrokerError::new(
                "invalid",
                "broker timeout must be greater than zero",
            ));
        }
        Ok(Self {
            socket_path,
            timeout,
        })
    }

    /// Send one JSON object and receive one bounded JSON-line response.
    pub fn call(&self, request: &Value) -> Result<Value, BrokerError> {
        if !request.is_object() {
            return Err(BrokerError::new(
                "invalid",
                "broker request must be a JSON object",
            ));
        }
        self.call_encoded::<false>(encode_request(request)?)
    }

    fn call_encoded<const RECEIPT_ONLY: bool>(
        &self,
        encoded: Vec<u8>,
    ) -> Result<Value, BrokerError> {
        // One budget for connect, partial writes and partial reads.
        let started = Instant::now();
        let mut stream = connect_broker(&self.socket_path, started, self.timeout)?;
        write_frame(&mut stream, &encoded, started, self.timeout)?;
        // This client sends one request per connection. Signal EOF so a
        // persistent Broker closes after the reply, allowing us to reject
        // trailing frames regardless of socket read boundaries.
        stream
            .shutdown(Shutdown::Write)
            .map_err(|error| BrokerError::io("request shutdown", error))?;
        // Do not retain up to one wire budget of request bytes while waiting
        // for the reply. The original request remains owned by the caller.
        drop(encoded);
        let mut object = {
            let frame = read_frame(&mut stream, started, self.timeout)?;
            require_response_eof(&mut stream, started, self.timeout)?;
            serde_json::from_slice::<UniqueObject<true, RECEIPT_ONLY>>(&frame)
                .map_err(|_| BrokerError::protocol("broker sent invalid or ambiguous JSON"))?
                .0
        };
        match object.get("ok").and_then(Value::as_bool) {
            Some(true) if !object.contains_key("error") => {
                let result = object
                    .remove("result")
                    .ok_or_else(|| BrokerError::protocol("broker response omitted result"))?;
                if !result.is_object() {
                    return Err(BrokerError::protocol("broker result must be a JSON object"));
                }
                Ok(result)
            }
            Some(false) if !object.contains_key("result") => {
                let error = object
                    .get("error")
                    .and_then(Value::as_object)
                    .ok_or_else(|| BrokerError::protocol("broker response omitted error"))?;
                let code = error
                    .get("code")
                    .and_then(Value::as_str)
                    .filter(|value| !value.is_empty())
                    .ok_or_else(|| BrokerError::protocol("broker error omitted code"))?;
                let message = error
                    .get("message")
                    .and_then(Value::as_str)
                    .ok_or_else(|| BrokerError::protocol("broker error omitted message"))?;
                Err(BrokerError::new(code, message))
            }
            _ => Err(BrokerError::protocol(
                "broker response has an invalid or contradictory envelope",
            )),
        }
    }

    /// Execute the current state-machine ticket. Start-only fields are supplied
    /// by the caller; identity and operation always come from the ticket.
    pub fn exchange(
        &self,
        ticket: &Ticket,
        start_fields: Option<&Value>,
    ) -> Result<Reply, BrokerError> {
        let encoded = encode_ticket(ticket, start_fields)?;
        let result = match self.call_encoded::<true>(encoded) {
            Ok(result) => result,
            Err(error) if ticket.operation() == Operation::Start => {
                let refusal = match error.code() {
                    "admission" => Some(Refusal::Admission),
                    "resource_impossible" => Some(Refusal::Impossible),
                    "launch" => Some(Refusal::Launch),
                    "denied" => Some(Refusal::Denied),
                    _ => None,
                };
                if let Some(reason) = refusal {
                    return Ok(Reply::StartRefused(reason));
                }
                return Err(error);
            }
            Err(error) => return Err(error),
        };
        parse_reply(ticket.operation(), &result)
    }
}

// Validate the full log string without retaining a second owned copy.
// serde_json can borrow unescaped text directly from the wire buffer.
struct DiscardLog;

impl<'de> Deserialize<'de> for DiscardLog {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct LogVisitor;

        impl Visitor<'_> for LogVisitor {
            type Value = DiscardLog;

            fn expecting(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                formatter.write_str("a valid UTF-8 broker log string")
            }

            fn visit_str<E: de::Error>(self, _: &str) -> Result<Self::Value, E> {
                Ok(DiscardLog)
            }
        }

        deserializer.deserialize_str(LogVisitor)
    }
}

// serde_json::Value normally keeps the last value of a repeated key.
// Reject duplicates at the envelope and immediate result/error boundaries,
// where operation, identity and lifecycle evidence are interpreted.
struct UniqueObject<const ENVELOPE: bool, const RECEIPT_ONLY: bool>(Map<String, Value>);

impl<'de, const ENVELOPE: bool, const RECEIPT_ONLY: bool> Deserialize<'de>
    for UniqueObject<ENVELOPE, RECEIPT_ONLY>
{
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct ObjectVisitor<const ENVELOPE: bool, const RECEIPT_ONLY: bool>;

        impl<'de, const ENVELOPE: bool, const RECEIPT_ONLY: bool> Visitor<'de>
            for ObjectVisitor<ENVELOPE, RECEIPT_ONLY>
        {
            type Value = UniqueObject<ENVELOPE, RECEIPT_ONLY>;

            fn expecting(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                formatter.write_str("a JSON object without duplicate keys")
            }

            fn visit_map<A: MapAccess<'de>>(self, mut input: A) -> Result<Self::Value, A::Error> {
                let mut fields = Map::new();
                while let Some(key) = input.next_key::<String>()? {
                    let nested = ENVELOPE && matches!(key.as_str(), "result" | "error");
                    let discard_log =
                        RECEIPT_ONLY && !ENVELOPE && matches!(key.as_str(), "stdout" | "stderr");
                    let serde_json::map::Entry::Vacant(entry) = fields.entry(key) else {
                        return Err(de::Error::custom("duplicate broker response field"));
                    };
                    let value = if nested {
                        Value::Object(input.next_value::<UniqueObject<false, RECEIPT_ONLY>>()?.0)
                    } else if discard_log {
                        // Validate but do not retain the potentially large log.
                        input.next_value::<DiscardLog>()?;
                        Value::Null
                    } else {
                        input.next_value::<Value>()?
                    };
                    entry.insert(value);
                }
                Ok(UniqueObject(fields))
            }
        }

        deserializer.deserialize_map(ObjectVisitor::<ENVELOPE, RECEIPT_ONLY>)
    }
}

// Serialize the caller's validated fields by reference; a large start
// payload must not be cloned just to add operation and lookup identity.
struct TicketRequest<'a> {
    operation: &'static str,
    lookup_name: &'static str,
    lookup: &'a str,
    fields: Option<&'a Map<String, Value>>,
}

impl Serialize for TicketRequest<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut map = serializer.serialize_map(Some(2 + self.fields.map_or(0, Map::len)))?;
        map.serialize_entry("operation", self.operation)?;
        map.serialize_entry(self.lookup_name, self.lookup)?;
        if let Some(fields) = self.fields {
            for (key, value) in fields {
                map.serialize_entry(key, value)?;
            }
        }
        map.end()
    }
}

fn encode_ticket(ticket: &Ticket, start_fields: Option<&Value>) -> Result<Vec<u8>, BrokerError> {
    let fields =
        match (ticket.operation(), start_fields) {
            (Operation::Start, Some(fields)) => Some(fields.as_object().ok_or_else(|| {
                BrokerError::new("invalid", "worker.start fields must be an object")
            })?),
            (Operation::Start, None) => {
                return Err(BrokerError::new(
                    "invalid",
                    "worker.start requires its validated execution fields",
                ));
            }
            (_, Some(_)) => {
                return Err(BrokerError::new(
                    "invalid",
                    "only worker.start accepts execution fields",
                ));
            }
            (_, None) => None,
        };
    if fields.is_some_and(|fields| {
        ["operation", "idempotency_key", "worker_id"]
            .iter()
            .any(|key| fields.contains_key(*key))
    }) {
        return Err(BrokerError::new(
            "invalid",
            "worker request identity fields are owned by the current ticket",
        ));
    }
    let worker_hex;
    let (lookup_name, lookup) = match (ticket.operation(), ticket.target()) {
        // Lost start replies are reconciled by the original key, never relaunch.
        (_, Target::Key(key)) => ("idempotency_key", key.as_str()),
        (Operation::Start, Target::Worker(_)) => {
            return Err(BrokerError::protocol(
                "worker.start ticket must use an idempotency key",
            ));
        }
        (_, Target::Worker(worker)) => {
            // Fixed-width lowercase ASCII, with no intermediate String allocation.
            worker_hex = crate::check::hex_id(*worker);
            (
                "worker_id",
                std::str::from_utf8(&worker_hex).expect("ASCII hex digits"),
            )
        }
    };
    // Field-free tickets have only a fixed-size operation and canonical
    // ASCII identity. Even the longer idempotency key fits within 128 bytes.
    // Keep the generic starting capacity for start requests with payloads.
    let capacity = if fields.is_none() { 128 } else { 256 };
    encode_request_with_capacity(
        &TicketRequest {
            operation: operation_name(ticket.operation()),
            lookup_name,
            lookup,
            fields,
        },
        capacity,
    )
}

// Share the allocation ceiling across both wire directions. Irregular read
// chunks can otherwise make Vec's geometric growth exceed the wire budget.
// Keep one byte available for the terminating newline.
fn append_frame_payload(frame: &mut Vec<u8>, bytes: &[u8]) -> bool {
    let Some(needed) = frame
        .len()
        .checked_add(bytes.len())
        .and_then(|len| len.checked_add(1))
    else {
        return false;
    };
    if needed > MAX_LINE_BYTES {
        return false;
    }
    if needed > frame.capacity() {
        let capacity = frame
            .capacity()
            .saturating_mul(2)
            .max(needed)
            .clamp(256, MAX_LINE_BYTES);
        frame.reserve_exact(capacity - frame.len());
    }
    frame.extend_from_slice(bytes);
    true
}

// Limit encoded bytes during serialization, not after allocating an oversized
// JSON string.
struct RequestFrame(Vec<u8>);

impl Write for RequestFrame {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        if !append_frame_payload(&mut self.0, bytes) {
            return Err(io::Error::other("broker request too large"));
        }
        Ok(bytes.len())
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

fn encode_request(request: &(impl Serialize + ?Sized)) -> Result<Vec<u8>, BrokerError> {
    encode_request_with_capacity(request, 256)
}

fn encode_request_with_capacity(
    request: &(impl Serialize + ?Sized),
    capacity: usize,
) -> Result<Vec<u8>, BrokerError> {
    let mut frame = RequestFrame(Vec::with_capacity(capacity));
    serde_json::to_writer(&mut frame, request)
        .map_err(|error| BrokerError::new("invalid", error.to_string()))?;
    frame.0.push(b'\n');
    Ok(frame.0)
}

fn operation_name(operation: Operation) -> &'static str {
    match operation {
        Operation::Start => "worker.start",
        Operation::Status => "worker.status",
        Operation::Cancel => "worker.cancel",
        Operation::Result => "worker.result",
    }
}

fn remaining_timeout(started: Instant, timeout: Duration) -> Result<Duration, BrokerError> {
    let remaining = timeout.saturating_sub(started.elapsed());
    if remaining.is_zero() {
        return Err(BrokerError::new("timeout", "broker I/O deadline exceeded"));
    }
    Ok(remaining)
}

// Match the existing Broker's owner-only socket contract. This is endpoint
// validation, not authentication of a particular process with the same UID.
fn socket_stat(dir: impl AsFd, name: &Path) -> Result<Stat, BrokerError> {
    let stat = statat(dir, name, AtFlags::SYMLINK_NOFOLLOW)
        .map_err(|error| BrokerError::io("socket metadata", error.into()))?;
    if FileType::from_raw_mode(stat.st_mode) != FileType::Socket
        || stat.st_mode & 0o7777 != 0o600
        || stat.st_uid != geteuid().as_raw()
        || stat.st_nlink != 1
    {
        return Err(BrokerError::new(
            "endpoint",
            "broker socket is not owner-private",
        ));
    }
    Ok(stat)
}

// Linux Unix-socket connect can block when the accept backlog is full.
// Use a nonblocking descriptor; a full backlog is an uncertain transport
// failure, never an authoritative worker admission refusal.
fn connect_broker(
    path: &Path,
    started: Instant,
    timeout: Duration,
) -> Result<UnixStream, BrokerError> {
    remaining_timeout(started, timeout)?;
    let parent = path
        .parent()
        .ok_or_else(|| BrokerError::new("endpoint", "broker socket has no parent"))?;
    let name = Path::new(
        path.file_name()
            .ok_or_else(|| BrokerError::new("endpoint", "broker socket has no filename"))?,
    );
    let dir = open(
        parent,
        OFlags::PATH | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(|error| BrokerError::io("socket directory", error.into()))?;
    let before = socket_stat(&dir, name)?;
    // Linux connect has no dirfd variant. Anchor the socket name to the
    // opened directory, just as Core's existing Broker health probe does.
    let anchored = PathBuf::from(format!("/proc/self/fd/{}", dir.as_raw_fd())).join(name);
    let address = SocketAddrUnix::new(&anchored)
        .map_err(|error| BrokerError::io("socket address", error.into()))?;
    let fd = socket_with(
        AddressFamily::UNIX,
        SocketType::STREAM,
        SocketFlags::CLOEXEC | SocketFlags::NONBLOCK,
        None,
    )
    .map_err(|error| BrokerError::io("socket creation", error.into()))?;
    match connect(&fd, &address) {
        Ok(()) => (),
        Err(Errno::INPROGRESS | Errno::ALREADY | Errno::INTR) => {
            loop {
                let left = remaining_timeout(started, timeout)?;
                let interval = Timespec {
                    tv_sec: i64::try_from(left.as_secs()).unwrap_or(i64::MAX),
                    tv_nsec: left.subsec_nanos().into(),
                };
                let mut fds = [PollFd::new(&fd, PollFlags::OUT)];
                match poll(&mut fds, Some(&interval)) {
                    Ok(0) => {
                        return Err(BrokerError::new(
                            "timeout",
                            "broker connect deadline exceeded",
                        ));
                    }
                    Ok(_) => break,
                    Err(Errno::INTR) => continue,
                    Err(error) => return Err(BrokerError::io("connect poll", error.into())),
                }
            }
            sockopt::socket_error(&fd)
                .and_then(|result| result)
                .map_err(|error| BrokerError::io("connect", error.into()))?;
        }
        Err(error) => return Err(BrokerError::io("connect", error.into())),
    }
    // Path ownership and inode stability do not authenticate the process
    // accepting the connection. Compare the kernel-reported peer UID with
    // the same effective UID required by socket_stat, before any write.
    verify_peer_uid(&fd, geteuid().as_raw())?;
    let after = socket_stat(&dir, name)?;
    if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino) {
        return Err(BrokerError::new(
            "endpoint",
            "broker socket changed during connect",
        ));
    }
    remaining_timeout(started, timeout)?;
    let stream = UnixStream::from(fd);
    stream
        .set_nonblocking(false)
        .map_err(|error| BrokerError::io("socket mode", error))?;
    Ok(stream)
}

fn verify_peer_uid(fd: impl AsFd, expected: u32) -> Result<(), BrokerError> {
    let credentials = sockopt::socket_peercred(fd)
        .map_err(|error| BrokerError::io("peer credentials", error.into()))?;
    if credentials.uid.as_raw() != expected {
        return Err(BrokerError::new(
            "untrusted_peer",
            "broker peer UID mismatch",
        ));
    }
    Ok(())
}

fn write_frame(
    stream: &mut UnixStream,
    mut frame: &[u8],
    started: Instant,
    timeout: Duration,
) -> Result<(), BrokerError> {
    while !frame.is_empty() {
        stream
            .set_write_timeout(Some(remaining_timeout(started, timeout)?))
            .map_err(|error| BrokerError::io("write deadline setup", error))?;
        match stream.write(frame) {
            Ok(0) => {
                return Err(BrokerError::io(
                    "request write",
                    io::ErrorKind::WriteZero.into(),
                ));
            }
            Ok(written) => frame = &frame[written..],
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(BrokerError::io("request write", error)),
        }
    }
    Ok(())
}

fn read_frame(
    stream: &mut UnixStream,
    started: Instant,
    timeout: Duration,
) -> Result<Vec<u8>, BrokerError> {
    // Defer allocation until the first received chunk so a larger initial
    // response does not immediately grow a preallocated small buffer.
    let mut frame = Vec::new();
    let mut chunk = [0_u8; 8192];
    loop {
        stream
            .set_read_timeout(Some(remaining_timeout(started, timeout)?))
            .map_err(|error| BrokerError::io("read deadline setup", error))?;
        let read = match stream.read(&mut chunk) {
            Ok(0) => {
                return Err(BrokerError::protocol(
                    "broker closed the connection before completing its response",
                ));
            }
            Ok(read) => read,
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(BrokerError::io("response read", error)),
        };
        remaining_timeout(started, timeout)?;
        if let Some(newline) = chunk[..read].iter().position(|byte| *byte == b'\n') {
            if newline + 1 != read {
                return Err(BrokerError::protocol(
                    "broker sent more than one response frame",
                ));
            }
            if !append_frame_payload(&mut frame, &chunk[..newline]) {
                return Err(BrokerError::protocol("broker response too large"));
            }
            return Ok(frame);
        }
        if !append_frame_payload(&mut frame, &chunk[..read]) {
            return Err(BrokerError::protocol("broker response too large"));
        }
    }
}

fn require_response_eof(
    stream: &mut UnixStream,
    started: Instant,
    timeout: Duration,
) -> Result<(), BrokerError> {
    let mut extra = [0; 1];
    loop {
        stream
            .set_read_timeout(Some(remaining_timeout(started, timeout)?))
            .map_err(|error| BrokerError::io("read deadline setup", error))?;
        match stream.read(&mut extra) {
            Ok(0) => {
                remaining_timeout(started, timeout)?;
                return Ok(());
            }
            Ok(_) => {
                return Err(BrokerError::protocol(
                    "broker sent more than one response frame",
                ));
            }
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(BrokerError::io("response read", error)),
        }
    }
}

fn parse_reply(operation: Operation, result: &Value) -> Result<Reply, BrokerError> {
    let object = result
        .as_object()
        .ok_or_else(|| BrokerError::protocol("worker result must be a JSON object"))?;
    let worker = parse_worker_id(object)?;
    if operation == Operation::Cancel {
        let accepted = object
            .get("cancelled")
            .and_then(Value::as_bool)
            .ok_or_else(|| BrokerError::protocol("worker.cancel omitted its acknowledgement"))?;
        let state = object
            .get("state")
            .and_then(Value::as_str)
            .ok_or_else(|| BrokerError::protocol("worker.cancel omitted its state"))?;
        // The Broker returns false only for an already-terminal worker.
        if (accepted && state != "cancelled")
            || (!accepted && !matches!(state, "done" | "failed" | "cancelled" | "interrupted"))
        {
            return Err(BrokerError::protocol(
                "worker.cancel acknowledgement and state are inconsistent",
            ));
        }
        return Ok(Reply::CancelAck(worker, accepted));
    }
    Ok(Reply::Report(worker, parse_state(operation, object)?))
}

fn parse_worker_id(object: &Map<String, Value>) -> Result<WorkerId, BrokerError> {
    let raw = object
        .get("worker_id")
        .and_then(Value::as_str)
        .ok_or_else(|| BrokerError::protocol("worker response omitted worker_id"))?;
    const INVALID_ID: &str = "worker_id must be 32 lowercase hexadecimal characters";
    if raw.len() != 32 {
        return Err(BrokerError::protocol(INVALID_ID));
    }
    // Exactly 32 nibbles fit in u128. Validate and decode in one pass,
    // without an additional radix parser or accepting uppercase/signs.
    let mut id = 0u128;
    for byte in raw.bytes() {
        let digit = match byte {
            b'0'..=b'9' => byte - b'0',
            b'a'..=b'f' => byte - b'a' + 10,
            _ => return Err(BrokerError::protocol(INVALID_ID)),
        };
        id = (id << 4) | u128::from(digit);
    }
    Ok(id)
}

fn parse_state(
    operation: Operation,
    object: &Map<String, Value>,
) -> Result<WorkerState, BrokerError> {
    let state = object
        .get("state")
        .and_then(Value::as_str)
        .ok_or_else(|| BrokerError::protocol("worker response omitted state"))?;
    let exit_code = match object.get("exit_code") {
        Some(Value::Null) => None,
        // The current Broker omits exit_code on duplicate running starts.
        None if operation == Operation::Start
            && state == "running"
            && object.get("duplicate").and_then(Value::as_bool) == Some(true) =>
        {
            None
        }
        Some(Value::Number(number)) => {
            let code = number
                .as_i64()
                .and_then(|value| i32::try_from(value).ok())
                .ok_or_else(|| BrokerError::protocol("worker exit_code is not an i32"))?;
            Some(code)
        }
        _ => return Err(BrokerError::protocol("worker response omitted exit_code")),
    };
    match state {
        "running" if exit_code.is_none() => Ok(WorkerState::Running),
        "done" if exit_code == Some(0) => Ok(WorkerState::Done),
        "failed" if exit_code != Some(0) => {
            Ok(WorkerState::Failed(exit_code.and_then(NonZeroI32::new)))
        }
        "cancelled" => Ok(WorkerState::Cancelled(exit_code)),
        // A recovered process has no trustworthy successful exit receipt.
        // A zero exit contradicts the interrupted state; do not normalize it
        // into a failed receipt and thereby release an uncertain reservation.
        "interrupted" if exit_code != Some(0) => {
            Ok(WorkerState::Failed(exit_code.and_then(NonZeroI32::new)))
        }
        _ => Err(BrokerError::protocol(
            "worker state and exit_code are inconsistent or unsupported",
        )),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Supervisor;
    use serde_json::json;
    use std::io::{BufRead, BufReader};
    use std::os::unix::net::UnixListener;
    use std::sync::atomic::{AtomicU64, Ordering};
    use std::thread;

    #[test]
    fn worker_id_decodes_canonical_hex_and_refuses_every_invalid_byte() {
        for id in [0, 1, 15, 16, 1u128 << 127, u128::MAX] {
            let receipt = json!({"worker_id": format!("{id:032x}")});
            assert_eq!(parse_worker_id(receipt.as_object().unwrap()).unwrap(), id);
        }
        let base = "0123456789abcdef".repeat(2);
        for position in 0..32 {
            for byte in 0u8..=127 {
                let mut raw = base.as_bytes().to_vec();
                raw[position] = byte;
                let raw = String::from_utf8(raw).unwrap();
                let expected = raw
                    .bytes()
                    .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase());
                let receipt = json!({"worker_id": raw});
                let actual = parse_worker_id(receipt.as_object().unwrap());
                assert_eq!(actual.is_ok(), expected, "position {position}, byte {byte}");
                if expected {
                    assert_eq!(actual.unwrap(), u128::from_str_radix(&raw, 16).unwrap());
                }
            }
        }
        for raw in [
            "",
            "é",
            "０",
            "0123456789abcdef0123456789abcde",
            "0123456789abcdef0123456789abcdef0",
        ] {
            let receipt = json!({"worker_id": raw});
            assert!(parse_worker_id(receipt.as_object().unwrap()).is_err());
        }
    }

    #[test]
    fn first_response_chunk_reserves_only_required_capacity() {
        for size in [0, 100, 256, 257, 511, 4095] {
            let (mut client, mut peer) = UnixStream::pair().unwrap();
            let mut wire = vec![b'x'; size];
            wire.push(b'\n');
            peer.write_all(&wire).unwrap();
            let frame = read_frame(&mut client, Instant::now(), Duration::from_secs(5)).unwrap();
            assert_eq!(frame.as_slice(), &wire[..size]);
            assert_eq!(frame.capacity(), (size + 1).max(256), "payload {size}");
        }
    }

    #[test]
    fn short_response_uses_small_frame_and_large_response_stays_bounded() {
        for size in [100, 256, 8193, MAX_LINE_BYTES - 1] {
            let (mut client, mut server) = UnixStream::pair().unwrap();
            let sender = thread::spawn(move || {
                let mut wire = vec![b'x'; size];
                wire.push(b'\n');
                server.write_all(&wire).unwrap();
            });
            let frame = read_frame(&mut client, Instant::now(), Duration::from_secs(5)).unwrap();
            sender.join().unwrap();
            assert_eq!(frame.len(), size);
            assert!(frame.iter().all(|byte| *byte == b'x'));
            if size < 256 {
                assert_eq!(frame.capacity(), 256);
            }
            assert!(frame.capacity() <= MAX_LINE_BYTES);
        }
    }

    static NEXT_SOCKET: AtomicU64 = AtomicU64::new(1);

    struct SocketDir(PathBuf);

    impl SocketDir {
        fn new() -> Self {
            let id = NEXT_SOCKET.fetch_add(1, Ordering::Relaxed);
            let path = std::env::temp_dir().join(format!("mcp-wkr-{}-{id}", std::process::id()));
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

    fn serve_once(directory: &SocketDir, response: Vec<u8>) -> thread::JoinHandle<Value> {
        let listener = UnixListener::bind(directory.socket()).unwrap();
        std::fs::set_permissions(
            directory.socket(),
            std::os::unix::fs::PermissionsExt::from_mode(0o600),
        )
        .unwrap();
        thread::spawn(move || {
            let (stream, _) = listener.accept().unwrap();
            let mut reader = BufReader::new(stream);
            let mut line = String::new();
            reader.read_line(&mut line).unwrap();
            let request = serde_json::from_str(&line).unwrap();
            reader.get_mut().write_all(&response).unwrap();
            request
        })
    }

    fn start_ticket() -> (Supervisor, crate::check::Check, Ticket) {
        let mut supervisor = Supervisor::new(1.try_into().unwrap());
        let mut check = supervisor.reserve_check(7, 9).unwrap();
        let ticket = check.take_request().unwrap();
        (supervisor, check, ticket)
    }

    fn start_fields() -> Value {
        json!({
            "argv": ["true"],
            "image": "mcp-lab:test",
            "workspace_id": "00000000-0000-4000-8000-000000000001",
            "checkout": "/tmp/checkout",
            "expected_tree": "0123456789012345678901234567890123456789",
            "inputs": {},
            "limits": {"cpus": 1, "memory_bytes": 1048576, "timeout_seconds": 30, "pids_limit": 16}
        })
    }

    #[test]
    fn full_call_keeps_logs_and_exchange_uses_only_validated_receipt() {
        let wire = b"{\"ok\":true,\"result\":{\"worker_id\":\"0000000000000000000000000000000a\",\"state\":\"done\",\"exit_code\":0,\"stdout\":\"log\",\"stderr\":\"error log\"}}\n";
        let directory = SocketDir::new();
        let server = serve_once(&directory, wire.to_vec());
        let client = BrokerClient::new(directory.socket(), Duration::from_secs(1)).unwrap();
        let result = client.call(&json!({"operation":"worker.result"})).unwrap();
        assert_eq!(result["stdout"], "log");
        assert_eq!(result["stderr"], "error log");
        server.join().unwrap();

        let directory = SocketDir::new();
        let server = serve_once(&directory, wire.to_vec());
        let client = BrokerClient::new(directory.socket(), Duration::from_secs(1)).unwrap();
        let (_supervisor, _check, ticket) = start_ticket();
        assert_eq!(
            client.exchange(&ticket, Some(&start_fields())).unwrap(),
            Reply::Report(10, WorkerState::Done)
        );
        server.join().unwrap();
    }

    #[test]
    fn start_uses_ticket_identity_and_translates_running_receipt() {
        let directory = SocketDir::new();
        let worker = "0000000000000000000000000000000a";
        let server = serve_once(
            &directory,
            format!(
                "{{\"ok\":true,\"result\":{{\"worker_id\":\"{worker}\",\"state\":\"running\",\"exit_code\":null}}}}\n"
            )
            .into_bytes(),
        );
        let client = BrokerClient::new(directory.socket(), Duration::from_secs(1)).unwrap();
        let (_supervisor, _check, ticket) = start_ticket();
        let reply = client.exchange(&ticket, Some(&start_fields())).unwrap();
        let request = server.join().unwrap();
        assert_eq!(request["operation"], "worker.start");
        assert_eq!(
            request["idempotency_key"],
            "00000000000000000000000000000007:00000000000000000000000000000009:check"
        );
        assert_eq!(request["image"], "mcp-lab:test");
        assert_eq!(reply, Reply::Report(10, WorkerState::Running));
    }

    #[test]
    fn start_admission_refusal_is_definitive_but_unknown_failure_is_not() {
        let directory = SocketDir::new();
        let server = serve_once(
            &directory,
            br#"{"ok":false,"error":{"code":"admission","message":"busy"}}"#
                .to_vec()
                .into_iter()
                .chain(std::iter::once(b'\n'))
                .collect(),
        );
        let client = BrokerClient::new(directory.socket(), Duration::from_secs(1)).unwrap();
        let (_supervisor, _check, ticket) = start_ticket();
        assert_eq!(
            client.exchange(&ticket, Some(&start_fields())).unwrap(),
            Reply::StartRefused(Refusal::Admission)
        );
        assert_eq!(server.join().unwrap()["operation"], "worker.start");

        let directory = SocketDir::new();
        let server = serve_once(
            &directory,
            br#"{"ok":false,"error":{"code":"error","message":"audit unavailable"}}"#
                .to_vec()
                .into_iter()
                .chain(std::iter::once(b'\n'))
                .collect(),
        );
        let client = BrokerClient::new(directory.socket(), Duration::from_secs(1)).unwrap();
        let (_supervisor, _check, ticket) = start_ticket();
        let error = client.exchange(&ticket, Some(&start_fields())).unwrap_err();
        assert_eq!(error.code(), "error");
        let _ = server.join().unwrap();
    }

    #[test]
    fn response_field_entry_preserves_duplicate_and_nested_validation() {
        for raw in [
            r#"{"ok":true,"ok":false}"#,
            r#"{"ok":true,"result":{"state":"done","state":"running"}}"#,
            r#"{"ok":false,"error":{"code":"denied","code":"admission"}}"#,
            r#"{"ok":true,"result":null}"#,
        ] {
            assert!(serde_json::from_str::<UniqueObject<true, false>>(raw).is_err());
        }
        let raw = r#"{"ok":true,"result":{"state":"done","exit_code":0,"metadata":{"n":1,"n":2}}}"#;
        let actual = serde_json::from_str::<UniqueObject<true, false>>(raw)
            .unwrap()
            .0;
        assert_eq!(
            Value::Object(actual),
            serde_json::from_str::<Value>(raw).unwrap()
        );
    }

    #[test]
    fn ambiguous_broker_receipts_never_release_an_admitted_check() {
        for response in [
            r#"{"ok":true,"ok":false,"error":{"code":"admission","message":"busy"}}"#,
            r#"{"ok":false,"error":{"code":"error","code":"admission","message":"busy"}}"#,
            r#"{"ok":true,"result":{"worker_id":"0000000000000000000000000000000a","state":"running","state":"done","exit_code":0}}"#,
            r#"{"ok":true,"result":{"worker_id":"0000000000000000000000000000000a","state":"done","exit_code":1,"exit_code":0}}"#,
            r#"{"ok":true,"result":{},"result":{"worker_id":"0000000000000000000000000000000a","state":"done","exit_code":0}}"#,
        ] {
            let directory = SocketDir::new();
            let server = serve_once(&directory, format!("{response}\n").into_bytes());
            let client = BrokerClient::new(directory.socket(), Duration::from_secs(1)).unwrap();
            let (mut supervisor, mut check, ticket) = start_ticket();
            let error = client.exchange(&ticket, Some(&start_fields())).unwrap_err();
            assert_eq!(error.code(), "protocol");
            check.receive(&ticket, Reply::Uncertain).unwrap();
            assert_eq!(check.take_request().unwrap().operation(), Operation::Status);
            assert_eq!(supervisor.in_flight(), 1);
            assert!(supervisor.finish_check(&mut check, |_| panic!()).is_err());
            server.join().unwrap();
        }
    }

    #[test]
    fn lost_start_reply_recovers_by_key_without_relaunch() {
        let directory = SocketDir::new();
        let server = serve_once(
            &directory,
            b"{\"ok\":true,\"result\":{\"worker_id\":\"0000000000000000000000000000000a\",\"state\":\"running\",\"exit_code\":null}}\n"
                .to_vec(),
        );
        let client = BrokerClient::new(directory.socket(), Duration::from_secs(1)).unwrap();
        let (supervisor, mut check, start) = start_ticket();
        check.receive(&start, Reply::Uncertain).unwrap();
        let status = check.take_request().unwrap();
        assert_eq!(status.operation(), Operation::Status);
        let reply = client.exchange(&status, None).unwrap();
        assert_eq!(reply, Reply::Report(10, WorkerState::Running));
        check.receive(&status, reply).unwrap();
        let request = server.join().unwrap();
        assert_eq!(request["operation"], "worker.status");
        assert_eq!(
            request["idempotency_key"],
            "00000000000000000000000000000007:00000000000000000000000000000009:check"
        );
        assert!(request.get("worker_id").is_none());
        assert_eq!(supervisor.in_flight(), 1);
    }

    #[test]
    fn duplicate_running_start_may_omit_exit_code_only_on_start() {
        let receipt = json!({
            "worker_id": "0000000000000000000000000000000a",
            "state": "running",
            "duplicate": true
        });
        assert_eq!(
            parse_reply(Operation::Start, &receipt).unwrap(),
            Reply::Report(10, WorkerState::Running)
        );
        assert!(parse_reply(Operation::Status, &receipt).is_err());
        let mut malformed = receipt;
        malformed["duplicate"] = json!(false);
        assert!(parse_reply(Operation::Start, &malformed).is_err());
    }

    #[test]
    fn cancel_ack_requires_a_worker_and_consistent_state() {
        let directory = SocketDir::new();
        let worker = "0000000000000000000000000000000a";
        let response = format!(
            "{{\"ok\":true,\"result\":{{\"worker_id\":\"{worker}\",\"state\":\"cancelled\",\"cancelled\":true}}}}\n"
        );
        let server = serve_once(&directory, response.into_bytes());
        let client = BrokerClient::new(directory.socket(), Duration::from_secs(1)).unwrap();
        let mut supervisor = Supervisor::new(1.try_into().unwrap());
        let mut check = supervisor.reserve_check(7, 9).unwrap();
        let start = check.take_request().unwrap();
        check
            .receive(&start, Reply::Report(10, WorkerState::Running))
            .unwrap();
        check.request_cancel();
        let cancel = check.take_request().unwrap();
        assert_eq!(
            client.exchange(&cancel, None).unwrap(),
            Reply::CancelAck(10, true)
        );
        assert_eq!(server.join().unwrap()["operation"], "worker.cancel");
    }

    #[test]
    fn cancel_refusal_requires_a_terminal_state() {
        let mut receipt = json!({
            "worker_id": "0000000000000000000000000000000a",
            "cancelled": false
        });
        for state in ["done", "failed", "cancelled", "interrupted"] {
            receipt["state"] = json!(state);
            assert_eq!(
                parse_reply(Operation::Cancel, &receipt).unwrap(),
                Reply::CancelAck(10, false)
            );
        }
        for state in ["running", "unknown", ""] {
            receipt["state"] = json!(state);
            assert!(parse_reply(Operation::Cancel, &receipt).is_err());
        }
    }

    #[test]
    fn worker_id_validation_keeps_canonical_lowercase_hex() {
        let mut receipt = json!({"worker_id": "ffffffffffffffffffffffffffffffff"});
        assert_eq!(
            parse_worker_id(receipt.as_object().unwrap()).unwrap(),
            u128::MAX
        );
        for id in [
            "FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF",
            "0a",
            "+000000000000000000000000000000a",
            "zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz",
        ] {
            receipt["worker_id"] = json!(id);
            assert!(parse_worker_id(receipt.as_object().unwrap()).is_err());
        }
    }

    #[test]
    fn contradictory_start_refusal_cannot_release_a_slot() {
        for response in [
            b"{\"ok\":false,\"error\":{\"code\":\"admission\",\"message\":\"busy\"},\"result\":{}}\n".as_slice(),
            b"{\"ok\":false,\"error\":{\"code\":\"admission\"}}\n",
            b"{\"ok\":true,\"result\":{},\"error\":null}\n",
        ] {
            let directory = SocketDir::new();
            let server = serve_once(&directory, response.to_vec());
            let client = BrokerClient::new(directory.socket(), Duration::from_secs(1)).unwrap();
            let (mut supervisor, mut check, ticket) = start_ticket();
            let error = client.exchange(&ticket, Some(&start_fields())).unwrap_err();
            assert_eq!(error.code(), "protocol");
            server.join().unwrap();
            check.receive(&ticket, Reply::Uncertain).unwrap();
            assert_eq!(check.take_request().unwrap().operation(), Operation::Status);
            supervisor.request_stop();
            assert_eq!(supervisor.in_flight(), 1);
            assert_eq!(supervisor.exit_outcome(), None);
        }
    }

    #[test]
    fn response_eof_rejects_trailing_data_after_a_complete_frame() {
        let (mut client, mut peer) = UnixStream::pair().unwrap();
        peer.write_all(b"{}\n").unwrap();
        let started = Instant::now();
        let timeout = Duration::from_secs(2);
        assert_eq!(read_frame(&mut client, started, timeout).unwrap(), b"{}");
        peer.write_all(b"{}\n").unwrap();
        assert_eq!(
            require_response_eof(&mut client, started, timeout)
                .unwrap_err()
                .code(),
            "protocol"
        );
    }

    #[test]
    fn one_shot_client_signals_eof_and_accepts_exactly_one_response() {
        let directory = SocketDir::new();
        let listener = UnixListener::bind(directory.socket()).unwrap();
        std::fs::set_permissions(
            directory.socket(),
            std::os::unix::fs::PermissionsExt::from_mode(0o600),
        )
        .unwrap();
        let server = thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            stream
                .set_read_timeout(Some(Duration::from_secs(2)))
                .unwrap();
            let mut request = String::new();
            stream.read_to_string(&mut request).unwrap();
            assert_eq!(request, "{\"operation\":\"health\"}\n");
            stream.write_all(b"{\"ok\":true,\"result\":{}}\n").unwrap();
        });
        let client = BrokerClient::new(directory.socket(), Duration::from_secs(2)).unwrap();
        assert_eq!(
            client.call(&json!({"operation":"health"})).unwrap(),
            json!({})
        );
        server.join().unwrap();
    }

    #[test]
    fn response_eof_cannot_extend_the_original_deadline() {
        let (mut client, mut peer) = UnixStream::pair().unwrap();
        peer.write_all(b"{}\n").unwrap();
        let started = Instant::now();
        let timeout = Duration::from_millis(100);
        assert_eq!(read_frame(&mut client, started, timeout).unwrap(), b"{}");
        assert_eq!(
            require_response_eof(&mut client, started, timeout)
                .unwrap_err()
                .code(),
            "timeout"
        );
    }

    #[test]
    fn malformed_and_unterminated_frames_fail_closed() {
        for response in [
            b"not-json\n".to_vec(),
            b"{\"ok\":true}\n".to_vec(),
            b"{\"ok\":true,\"result\":null}\n".to_vec(),
            br#"{"ok":true,"result":{}}"#.to_vec(),
        ] {
            let directory = SocketDir::new();
            let server = serve_once(&directory, response);
            let client = BrokerClient::new(directory.socket(), Duration::from_secs(1)).unwrap();
            let error = client.call(&json!({"operation":"health"})).unwrap_err();
            assert_eq!(error.code(), "protocol");
            let _ = server.join().unwrap();
        }
    }

    #[test]
    fn peer_credentials_must_match_owner_uid() {
        let (client, mut peer) = UnixStream::pair().unwrap();
        let uid = geteuid().as_raw();
        verify_peer_uid(&client, uid).unwrap();
        let error = verify_peer_uid(&client, uid ^ 1).unwrap_err();
        assert_eq!(error.code(), "untrusted_peer");
        drop(client);
        let mut first = [0; 1];
        assert_eq!(peer.read(&mut first).unwrap(), 0);
    }

    #[test]
    fn rejects_nonprivate_and_symlink_endpoints_before_connect() {
        use std::os::unix::fs::{PermissionsExt, symlink};
        let directory = SocketDir::new();
        let path = directory.socket();
        let listener = UnixListener::bind(&path).unwrap();
        listener.set_nonblocking(true).unwrap();
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o666)).unwrap();
        let client = BrokerClient::new(&path, Duration::from_secs(1)).unwrap();
        assert_eq!(
            client
                .call(&json!({"operation":"health"}))
                .unwrap_err()
                .code(),
            "endpoint"
        );
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).unwrap();
        let alias = path.with_file_name("alias.sock");
        symlink(&path, &alias).unwrap();
        let client = BrokerClient::new(alias, Duration::from_secs(1)).unwrap();
        assert_eq!(
            client
                .call(&json!({"operation":"health"}))
                .unwrap_err()
                .code(),
            "endpoint"
        );
        assert_eq!(
            listener.accept().unwrap_err().kind(),
            io::ErrorKind::WouldBlock
        );
    }

    #[test]
    fn full_accept_backlog_never_blocks_connect() {
        use rustix::net::{bind, listen};
        let directory = SocketDir::new();
        let path = directory.socket();
        let listener = socket_with(
            AddressFamily::UNIX,
            SocketType::STREAM,
            SocketFlags::CLOEXEC,
            None,
        )
        .unwrap();
        bind(&listener, &SocketAddrUnix::new(&path).unwrap()).unwrap();
        std::fs::set_permissions(&path, std::os::unix::fs::PermissionsExt::from_mode(0o600))
            .unwrap();
        listen(&listener, 0).unwrap();
        let _pending = UnixStream::connect(&path).unwrap();
        let started = Instant::now();
        let error = connect_broker(&path, started, Duration::from_millis(100)).unwrap_err();
        assert_eq!(error.code(), "timeout");
    }

    #[test]
    fn expired_budget_refuses_connect_before_opening_socket() {
        let directory = SocketDir::new();
        let started = Instant::now() - Duration::from_secs(2);
        let error =
            connect_broker(&directory.socket(), started, Duration::from_secs(1)).unwrap_err();
        assert_eq!(error.code(), "timeout");
    }

    #[test]
    fn partial_response_does_not_extend_io_budget() {
        let (mut client, mut peer) = UnixStream::pair().unwrap();
        let server = thread::spawn(move || {
            for _ in 0..40 {
                if peer.write_all(b" ").is_err() {
                    return;
                }
                thread::sleep(Duration::from_millis(15));
            }
            let _ = peer.write_all(b"\n");
        });
        let error =
            read_frame(&mut client, Instant::now(), Duration::from_millis(150)).unwrap_err();
        assert_eq!(error.code(), "timeout");
        drop(client);
        server.join().unwrap();
    }

    #[test]
    fn expired_budget_refuses_io_even_when_socket_is_ready() {
        let (mut client, mut peer) = UnixStream::pair().unwrap();
        peer.write_all(b"{}\n").unwrap();
        let started = Instant::now() - Duration::from_secs(2);
        let timeout = Duration::from_secs(1);
        assert_eq!(
            read_frame(&mut client, started, timeout)
                .unwrap_err()
                .code(),
            "timeout"
        );
        assert_eq!(
            write_frame(&mut client, b"{}\n", started, timeout)
                .unwrap_err()
                .code(),
            "timeout"
        );
    }

    #[test]
    fn irregular_response_chunks_keep_capacity_within_wire_budget() {
        let mut frame = Vec::with_capacity(4096);
        let chunk = [b'x'; 8192];
        assert!(append_frame_payload(&mut frame, &chunk[..4000]));
        while frame.len() < MAX_LINE_BYTES - 1 {
            let len = (MAX_LINE_BYTES - 1 - frame.len()).min(chunk.len());
            assert!(append_frame_payload(&mut frame, &chunk[..len]));
            assert!(frame.capacity() <= MAX_LINE_BYTES);
        }
        assert_eq!(frame.len(), MAX_LINE_BYTES - 1);
        let capacity = frame.capacity();
        assert!(!append_frame_payload(&mut frame, b"x"));
        assert_eq!(frame.len(), MAX_LINE_BYTES - 1);
        assert_eq!(frame.capacity(), capacity);
    }

    #[test]
    fn response_frame_limit_includes_newline() {
        for payload_len in [MAX_LINE_BYTES - 1, MAX_LINE_BYTES] {
            let (mut client, mut peer) = UnixStream::pair().unwrap();
            let writer = thread::spawn(move || {
                let payload = vec![b'x'; payload_len];
                let _ = peer.write_all(&payload);
                let _ = peer.write_all(b"\n");
            });
            let result = read_frame(&mut client, Instant::now(), Duration::from_secs(5));
            if payload_len < MAX_LINE_BYTES {
                let frame = result.unwrap();
                assert_eq!(frame.len(), payload_len);
                assert!(frame.capacity() <= MAX_LINE_BYTES);
            } else {
                assert_eq!(result.unwrap_err().code(), "protocol");
            }
            drop(client);
            writer.join().unwrap();
        }
    }

    #[test]
    fn request_frame_capacity_stays_within_wire_budget() {
        let mut frame = RequestFrame(Vec::with_capacity(256));
        let chunk = vec![b'a'; MAX_LINE_BYTES * 3 / 4];
        frame.write_all(&chunk).unwrap();
        frame
            .write_all(&vec![b'b'; MAX_LINE_BYTES / 4 - 1])
            .unwrap();
        frame.0.push(b'\n');
        assert_eq!(frame.0.len(), MAX_LINE_BYTES);
        assert!(frame.0.capacity() <= MAX_LINE_BYTES);
    }

    #[test]
    fn request_frame_limit_includes_newline_and_json_escaping() {
        let overhead = b"{\"payload\":\"\"}\n".len();
        let exact = json!({"payload": "x".repeat(MAX_LINE_BYTES - overhead)});
        let frame = encode_request(&exact).unwrap();
        assert_eq!(frame.len(), MAX_LINE_BYTES);
        assert_eq!(frame.last(), Some(&b'\n'));

        let escaped = json!({"payload": "\n".repeat(MAX_LINE_BYTES / 2)});
        assert_eq!(encode_request(&escaped).unwrap_err().code(), "invalid");

        let mut writer = RequestFrame(Vec::new());
        assert!(writer.write(&vec![0; MAX_LINE_BYTES]).is_err());
        assert!(writer.0.is_empty());
    }

    #[test]
    fn large_request_and_response_fit_the_same_io_budget() {
        let directory = SocketDir::new();
        let data = "x".repeat(MAX_LINE_BYTES * 3 / 4);
        let mut reply = serde_json::to_vec(&json!({"ok":true,"result":{"payload":data}})).unwrap();
        reply.push(b'\n');
        let server = serve_once(&directory, reply);
        let client = BrokerClient::new(directory.socket(), Duration::from_secs(5)).unwrap();
        let request = json!({"operation":"health","payload":data});
        let result = client.call(&request).unwrap();
        assert_eq!(result["payload"], request["payload"]);
        assert_eq!(server.join().unwrap(), request);
    }

    #[test]
    fn lifecycle_exchange_and_generic_call_keep_their_contracts() {
        let wire = br#"{"ok":true,"result":{"worker_id":"0000000000000000000000000000000a","state":"done","exit_code":0,"stdout":"example","stderr":"diagnostic"}}
"#.to_vec();
        let directory = SocketDir::new();
        let server = serve_once(&directory, wire.clone());
        let client = BrokerClient::new(directory.socket(), Duration::from_secs(2)).unwrap();
        let result = client.call(&json!({"operation":"worker.result"})).unwrap();
        assert_eq!(result["stdout"], "example");
        assert_eq!(result["stderr"], "diagnostic");
        server.join().unwrap();

        let directory = SocketDir::new();
        let server = serve_once(&directory, wire);
        let client = BrokerClient::new(directory.socket(), Duration::from_secs(2)).unwrap();
        let (_supervisor, _check, ticket) = start_ticket();
        assert_eq!(
            client.exchange(&ticket, Some(&start_fields())).unwrap(),
            Reply::Report(10, WorkerState::Done)
        );
        server.join().unwrap();
    }

    #[test]
    fn lifecycle_receipt_does_not_materialize_unused_logs() {
        let wire = format!(
            r#"{{"ok":true,"result":{{"worker_id":"0000000000000000000000000000000a","state":"done","exit_code":0,"stdout":"{}","stderr":"{}"}}}}"#,
            "x".repeat(2 << 20),
            "y".repeat(1 << 20)
        );
        let complete = serde_json::from_str::<UniqueObject<true, false>>(&wire)
            .unwrap()
            .0;
        let receipt = serde_json::from_str::<UniqueObject<true, true>>(&wire)
            .unwrap()
            .0;
        assert_eq!(
            complete["result"]["stdout"].as_str().unwrap().len(),
            2 << 20
        );
        assert_eq!(
            complete["result"]["stderr"].as_str().unwrap().len(),
            1 << 20
        );
        assert!(receipt["result"]["stdout"].is_null());
        assert!(receipt["result"]["stderr"].is_null());
        assert_eq!(
            parse_reply(Operation::Result, &receipt["result"]).unwrap(),
            Reply::Report(10, WorkerState::Done)
        );
        let escaped = r#"{"ok":true,"result":{"stdout":"\uD83D\uDE00\n","stderr":""}}"#;
        assert!(serde_json::from_str::<UniqueObject<true, true>>(escaped).is_ok());
        let bad_utf8 = b"{\"ok\":true,\"result\":{\"stdout\":\"\xff\"}}";
        assert!(serde_json::from_slice::<UniqueObject<true, true>>(bad_utf8).is_err());
        assert!(serde_json::from_slice::<UniqueObject<true, false>>(bad_utf8).is_err());
        for malformed in [
            r#"{"ok":true,"result":{"stdout":"\uD800"}}"#,
            r#"{"ok":true,"result":{"stdout":"\uDC00"}}"#,
        ] {
            assert!(serde_json::from_str::<UniqueObject<true, true>>(malformed).is_err());
            assert!(serde_json::from_str::<UniqueObject<true, false>>(malformed).is_err());
        }
        let wrong_type = r#"{"ok":true,"result":{"stdout":null}}"#;
        assert!(serde_json::from_str::<UniqueObject<true, true>>(wrong_type).is_err());
        assert!(serde_json::from_str::<UniqueObject<true, false>>(wrong_type).is_ok());
        for wire in [
            r#"{"ok":true,"result":{"stdout":"a","stdout":"b"}}"#,
            r#"{"ok":true,"result":{"stderr": ["bad",]}}"#,
            r#"{"ok":true,"result":{"state":"done","state":"running"}}"#,
        ] {
            assert!(serde_json::from_str::<UniqueObject<true, true>>(wire).is_err());
            assert!(serde_json::from_str::<UniqueObject<true, false>>(wire).is_err());
        }
    }

    #[test]
    fn short_ticket_frames_fit_smaller_capacity_without_wire_changes() {
        let (_supervisor, mut check, start) = start_ticket();
        check.receive(&start, Reply::Uncertain).unwrap();
        let status = check.take_request().unwrap();
        let Target::Key(key) = status.target() else {
            panic!("lost start requires lookup by key");
        };
        let expected =
            format!("{{\"operation\":\"worker.status\",\"idempotency_key\":\"{key}\"}}\n");
        let frame = encode_ticket(&status, None).unwrap();
        assert_eq!(frame, expected.as_bytes());
        assert_eq!(frame.capacity(), 128);

        check
            .receive(&status, Reply::Report(u128::MAX, WorkerState::Running))
            .unwrap();
        let status = check.take_request().unwrap();
        let frame = encode_ticket(&status, None).unwrap();
        assert_eq!(frame, b"{\"operation\":\"worker.status\",\"worker_id\":\"ffffffffffffffffffffffffffffffff\"}\n");
        assert_eq!(frame.capacity(), 128);
    }

    #[test]
    fn worker_lookup_preserves_exact_fixed_width_wire_encoding() {
        for worker in [1, 0x0123_4567_89ab_cdef_fedc_ba98_7654_3210, u128::MAX] {
            let (_supervisor, mut check, start) = start_ticket();
            check
                .receive(&start, Reply::Report(worker, WorkerState::Running))
                .unwrap();
            let status = check.take_request().unwrap();
            let wire =
                format!("{{\"operation\":\"worker.status\",\"worker_id\":\"{worker:032x}\"}}\n");
            assert_eq!(encode_ticket(&status, None).unwrap(), wire.as_bytes());
        }
    }

    #[test]
    fn ticket_serialization_preserves_nested_fields_and_rejects_reserved_keys() {
        let (_supervisor, _check, ticket) = start_ticket();
        let fields =
            json!({"payload": "x".repeat(3 << 20), "nested": [true, null, {"path": "a\\b\nc"}]});
        let encoded = encode_ticket(&ticket, Some(&fields)).unwrap();
        let decoded: Value = serde_json::from_slice(&encoded).unwrap();
        assert_eq!(decoded["payload"], fields["payload"]);
        assert_eq!(decoded["nested"], fields["nested"]);
        assert_eq!(decoded["operation"], "worker.start");
        assert!(decoded["idempotency_key"].is_string());
        for key in ["operation", "idempotency_key", "worker_id"] {
            let mut fields = json!({});
            fields[key] = json!("foreign");
            assert_eq!(
                encode_ticket(&ticket, Some(&fields)).unwrap_err().code(),
                "invalid"
            );
        }
        assert_eq!(
            encode_ticket(
                &ticket,
                Some(&json!({"payload": "x".repeat(MAX_LINE_BYTES)}))
            )
            .unwrap_err()
            .code(),
            "invalid"
        );
    }

    #[test]
    fn oversized_request_is_rejected_before_connecting() {
        let directory = SocketDir::new();
        let client = BrokerClient::new(directory.socket(), Duration::from_secs(1)).unwrap();
        let request = json!({"payload": "x".repeat(MAX_LINE_BYTES)});
        let error = client.call(&request).unwrap_err();
        assert_eq!(error.code(), "invalid");
    }

    #[test]
    fn interrupted_worker_rejects_contradictory_zero_exit() {
        let receipt = json!({"state": "interrupted", "exit_code": 0});
        for operation in [Operation::Start, Operation::Status, Operation::Result] {
            assert_eq!(
                parse_state(operation, receipt.as_object().unwrap())
                    .unwrap_err()
                    .code(),
                "protocol"
            );
        }
    }

    #[test]
    fn interrupted_worker_never_becomes_a_success_receipt() {
        let directory = SocketDir::new();
        let worker = "0000000000000000000000000000000a";
        let server = serve_once(
            &directory,
            format!(
                "{{\"ok\":true,\"result\":{{\"worker_id\":\"{worker}\",\"state\":\"interrupted\",\"exit_code\":null}}}}\n"
            )
            .into_bytes(),
        );
        let client = BrokerClient::new(directory.socket(), Duration::from_secs(1)).unwrap();
        let mut supervisor = Supervisor::new(1.try_into().unwrap());
        let mut check = supervisor.reserve_check(7, 9).unwrap();
        let start = check.take_request().unwrap();
        check
            .receive(&start, Reply::Report(10, WorkerState::Running))
            .unwrap();
        let status = check.take_request().unwrap();
        assert_eq!(
            client.exchange(&status, None).unwrap(),
            Reply::Report(10, WorkerState::Failed(None))
        );
        assert_eq!(server.join().unwrap()["operation"], "worker.status");
        assert_eq!(supervisor.in_flight(), 1);
        assert_eq!(supervisor.exit_outcome(), None);
    }
}
