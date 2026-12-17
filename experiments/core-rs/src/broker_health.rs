//! Experimental proof of the fixed Core→Broker health wire, not a queue handler.
use std::{
    os::fd::{AsFd, AsRawFd, OwnedFd},
    time::{Duration, Instant},
};

use rustix::{
    event::{PollFd, PollFlags, Timespec, poll},
    fs::{AtFlags, FileType, Stat, statat},
    io::Errno,
    net::{
        AddressFamily, RecvFlags, SendFlags, SocketAddrUnix, SocketFlags, SocketType, connect,
        recv, send, socket_with, sockopt,
    },
    process::{Pid, getuid},
};
use serde::Deserialize;

use crate::fixture::Directory;
#[cfg(test)]
use crate::fixture::Fixture;

const NAME: &str = "broker.sock";
const REQUEST: &[u8] = b"{\"operation\":\"health\"}\n";
// The common Broker bound is 4 MiB for patch transfer. This typed, fixed health
// reply needs no patch-sized allocation, even from a broken fixture peer.
const HEALTH_FRAME: usize = 16 * 1024;

#[derive(Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub(super) enum HealthError {
    Missing,
    UnsafeEndpoint,
    WrongPeer,
    Unavailable,
    Timeout,
    Oversize,
    Malformed,
    Busy,
    Forbidden,
    Rejected,
}

#[cfg(test)]
#[derive(Debug, Deserialize, PartialEq)]
struct Usage {
    workers: u64,
    cpus: f64,
    memory_bytes: u64,
    pids: u64,
}

#[cfg(test)]
#[derive(Debug, Deserialize, PartialEq)]
struct Limits {
    max_concurrent_workers: u64,
    max_total_cpus: f64,
    max_total_memory_bytes: u64,
    max_total_pids: u64,
}

#[cfg(test)]
fn nullable_worker_cap<'de, D: serde::Deserializer<'de>>(d: D) -> Result<Option<u64>, D::Error> {
    Option::deserialize(d)
}

#[cfg(test)]
#[derive(Debug, Deserialize, PartialEq)]
struct Available {
    // The field must be present. Null means "resource-only", not zero workers.
    #[serde(deserialize_with = "nullable_worker_cap")]
    workers: Option<u64>,
    cpus: f64,
    memory_bytes: u64,
    pids: u64,
}

#[cfg(test)]
#[derive(Debug, Deserialize, PartialEq)]
struct Health {
    status: String,
    current: Usage,
    limits: Limits,
    available: Available,
    effective_worker_slots: u64,
}

// The capacity consumer intentionally accepts partial objects, but duplicate
// keys must never turn an ambiguous Broker receipt into usable capacity.
struct UniqueValue(serde_json::Value);

impl<'de> Deserialize<'de> for UniqueValue {
    fn deserialize<D: serde::Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        use serde::de::{Error, MapAccess, SeqAccess, Visitor};
        use serde_json::{Map, Value};

        struct Unique;
        impl<'de> Visitor<'de> for Unique {
            type Value = UniqueValue;

            fn expecting(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                formatter.write_str("unambiguous JSON")
            }

            fn visit_bool<E: Error>(self, value: bool) -> Result<Self::Value, E> {
                Ok(UniqueValue(Value::Bool(value)))
            }

            fn visit_i64<E: Error>(self, value: i64) -> Result<Self::Value, E> {
                Ok(UniqueValue(value.into()))
            }

            fn visit_u64<E: Error>(self, value: u64) -> Result<Self::Value, E> {
                Ok(UniqueValue(value.into()))
            }

            fn visit_f64<E: Error>(self, value: f64) -> Result<Self::Value, E> {
                serde_json::Number::from_f64(value)
                    .map(|number| UniqueValue(Value::Number(number)))
                    .ok_or_else(|| E::custom("non-finite JSON number"))
            }

            fn visit_str<E: Error>(self, value: &str) -> Result<Self::Value, E> {
                Ok(UniqueValue(Value::String(value.to_owned())))
            }

            fn visit_string<E: Error>(self, value: String) -> Result<Self::Value, E> {
                Ok(UniqueValue(Value::String(value)))
            }

            fn visit_unit<E: Error>(self) -> Result<Self::Value, E> {
                Ok(UniqueValue(Value::Null))
            }

            fn visit_seq<A: SeqAccess<'de>>(self, mut input: A) -> Result<Self::Value, A::Error> {
                let mut values = Vec::new();
                while let Some(UniqueValue(value)) = input.next_element()? {
                    values.push(value);
                }
                Ok(UniqueValue(Value::Array(values)))
            }

            fn visit_map<A: MapAccess<'de>>(self, mut input: A) -> Result<Self::Value, A::Error> {
                let mut fields = Map::new();
                while let Some(key) = input.next_key::<String>()? {
                    let serde_json::map::Entry::Vacant(entry) = fields.entry(key) else {
                        return Err(A::Error::custom("duplicate Broker response field"));
                    };
                    entry.insert(input.next_value::<UniqueValue>()?.0);
                }
                Ok(UniqueValue(Value::Object(fields)))
            }
        }
        d.deserialize_any(Unique)
    }
}

fn decode_reply<T: serde::de::DeserializeOwned>(frame: &[u8]) -> Result<T, HealthError> {
    let UniqueValue(serde_json::Value::Object(mut reply)) =
        serde_json::from_slice(frame).map_err(|_| HealthError::Malformed)?
    else {
        return Err(HealthError::Malformed);
    };
    match (
        reply.remove("ok").and_then(|value| value.as_bool()),
        reply.remove("result"),
        reply.remove("error"),
    ) {
        (Some(true), Some(result @ serde_json::Value::Object(_)), None) => {
            serde_json::from_value(result).map_err(|_| HealthError::Malformed)
        }
        (Some(false), None, Some(error)) => {
            match error.get("code").and_then(serde_json::Value::as_str) {
                Some("admission") => Err(HealthError::Busy),
                Some("forbidden") => Err(HealthError::Forbidden),
                Some(code) if !code.is_empty() => Err(HealthError::Rejected),
                _ => Err(HealthError::Malformed),
            }
        }
        _ => Err(HealthError::Malformed),
    }
}

#[cfg(test)]
fn decode(frame: &[u8]) -> Result<Health, HealthError> {
    let h: Health = decode_reply(frame)?;
    if h.status == "ok"
        && [h.current.cpus, h.limits.max_total_cpus, h.available.cpus]
            .iter()
            .all(|v| v.is_finite() && *v >= 0.0)
    {
        Ok(h)
    } else {
        Err(HealthError::Malformed)
    }
}

fn socket_stat(directory: &Directory) -> Result<Stat, HealthError> {
    let stat = statat(directory.fd(), NAME, AtFlags::SYMLINK_NOFOLLOW).map_err(|error| {
        if error == Errno::NOENT {
            HealthError::Missing
        } else {
            HealthError::UnsafeEndpoint
        }
    })?;
    if FileType::from_raw_mode(stat.st_mode) != FileType::Socket
        || stat.st_mode & 0o7777 != 0o600
        || stat.st_uid != getuid().as_raw()
        || stat.st_nlink != 1
    {
        return Err(HealthError::UnsafeEndpoint);
    }
    Ok(stat)
}

fn ready(fd: &OwnedFd, interest: PollFlags, deadline: Instant) -> Result<(), HealthError> {
    loop {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(HealthError::Timeout);
        }
        let timeout = Timespec {
            tv_sec: i64::try_from(left.as_secs()).map_err(|_| HealthError::Timeout)?,
            tv_nsec: left.subsec_nanos().into(),
        };
        let mut fds = [PollFd::from_borrowed_fd(fd.as_fd(), interest)];
        match poll(&mut fds, Some(&timeout)) {
            Ok(0) => return Err(HealthError::Timeout),
            Ok(_) => return Ok(()),
            Err(Errno::INTR) => (),
            Err(_) => return Err(HealthError::Unavailable),
        }
    }
}

fn connect_health(
    directory: &Directory,
    peer: Option<Pid>,
    deadline: Instant,
) -> Result<OwnedFd, HealthError> {
    let before = socket_stat(directory)?;
    // Linux connect has no dirfd argument. The opened, owner-private directory
    // FD anchors the only socket name, independent of path aliases.
    let path = format!("/proc/self/fd/{}/{}", directory.fd().as_raw_fd(), NAME);
    let addr = SocketAddrUnix::new(path.as_str()).map_err(|_| HealthError::UnsafeEndpoint)?;
    let fd = socket_with(
        AddressFamily::UNIX,
        SocketType::STREAM,
        SocketFlags::CLOEXEC | SocketFlags::NONBLOCK,
        None,
    )
    .map_err(|_| HealthError::Unavailable)?;
    match connect(&fd, &addr) {
        Ok(()) => (),
        Err(Errno::INPROGRESS | Errno::ALREADY | Errno::INTR) => {
            ready(&fd, PollFlags::OUT, deadline)?;
            sockopt::socket_error(&fd)
                .and_then(|result| result)
                .map_err(|_| HealthError::Unavailable)?;
        }
        Err(Errno::AGAIN) => return Err(HealthError::Busy),
        Err(_) => return Err(HealthError::Unavailable),
    }
    // Send no bytes until the endpoint and peer process are verified.
    let after = socket_stat(directory)?;
    if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino) {
        return Err(HealthError::UnsafeEndpoint);
    }
    verify_peer(&fd, peer)?;
    Ok(fd)
}

// SO_PEERCRED can report PID 0 across container PID namespaces. Tokio
// represents it as a raw pid_t, so the UID check also works in that case.
// The stand-alone fixture probes can run outside the stdio runtime.
fn verify_peer(fd: &OwnedFd, peer: Option<Pid>) -> Result<(), HealthError> {
    let runtime;
    let _guard;
    if tokio::runtime::Handle::try_current().is_err() {
        runtime = tokio::runtime::Builder::new_current_thread()
            .enable_io()
            .build()
            .map_err(|_| HealthError::Unavailable)?;
        _guard = runtime.enter();
    }
    let copy = fd.try_clone().map_err(|_| HealthError::Unavailable)?;
    let socket =
        tokio::net::UnixStream::from_std(copy.into()).map_err(|_| HealthError::Unavailable)?;
    let identity = socket.peer_cred().map_err(|_| HealthError::WrongPeer)?;
    if identity.uid() != getuid().as_raw()
        || peer.is_some_and(|expected| identity.pid() != Some(expected.as_raw_pid()))
    {
        return Err(HealthError::WrongPeer);
    }
    Ok(())
}

fn send_health(fd: &OwnedFd, deadline: Instant) -> Result<(), HealthError> {
    let mut pending = REQUEST;
    while !pending.is_empty() {
        ready(fd, PollFlags::OUT, deadline)?;
        match send(fd, pending, SendFlags::NOSIGNAL) {
            Ok(0) => return Err(HealthError::Unavailable),
            Ok(written) => pending = &pending[written..],
            Err(Errno::AGAIN | Errno::INTR) => (),
            Err(_) => return Err(HealthError::Unavailable),
        }
    }
    Ok(())
}

fn read_frame(fd: &OwnedFd, deadline: Instant) -> Result<Vec<u8>, HealthError> {
    let mut frame = Vec::new();
    // Health replies are usually small. Keep the temporary read buffer small
    // and cap geometric growth, including the newline in the wire budget.
    let mut chunk = [0; 1024];
    loop {
        ready(fd, PollFlags::IN, deadline)?;
        let size = chunk.len().min(HEALTH_FRAME - frame.len());
        let count = match recv(fd, &mut chunk[..size], RecvFlags::empty()) {
            Ok((0, _)) => return Err(HealthError::Malformed),
            Ok((count, _)) => count,
            Err(Errno::AGAIN | Errno::INTR) => continue,
            Err(_) => return Err(HealthError::Unavailable),
        };
        if Instant::now() >= deadline {
            return Err(HealthError::Timeout);
        }
        let bytes = &chunk[..count];
        let newline = bytes.iter().position(|byte| *byte == b'\n');
        if newline.is_some_and(|index| index + 1 != count) {
            return Err(HealthError::Malformed);
        }
        let payload = &bytes[..newline.unwrap_or(count)];
        let needed = frame.len() + payload.len();
        if needed >= HEALTH_FRAME {
            return Err(HealthError::Oversize);
        }
        if needed > frame.capacity() {
            let capacity = needed
                .max(frame.capacity().saturating_mul(2))
                .min(HEALTH_FRAME - 1);
            frame
                .try_reserve_exact(capacity - frame.len())
                .map_err(|_| HealthError::Unavailable)?;
        }
        frame.extend_from_slice(payload);
        if newline.is_some() {
            return Ok(frame);
        }
    }
}

fn exchange(directory: &Directory, peer: Option<Pid>) -> Result<Vec<u8>, HealthError> {
    let deadline = Instant::now() + Duration::from_secs(1);
    let fd = connect_health(directory, peer, deadline)?;
    send_health(&fd, deadline)?;
    read_frame(&fd, deadline)
}

#[cfg(test)]
fn query(directory: &Directory, peer: Pid) -> Result<Health, HealthError> {
    decode(&exchange(directory, Some(peer))?)
}

// The capacity projection validates its fields independently: a partial
// authenticated reply can still prove exhaustion. The strict health test
// above continues to validate the entire canonical Broker response.
pub(super) fn capacity_payload(
    directory: &Directory,
    peer: Option<Pid>,
) -> Result<serde_json::Value, HealthError> {
    decode_reply(&exchange(directory, peer)?)
}

pub(super) fn public_capacity(value: &serde_json::Value) -> Option<serde_json::Value> {
    use serde_json::{Map, Value};
    if value["status"] != "ok" || value.get("stale").is_some_and(|flag| !flag.is_boolean()) {
        return None;
    }
    let mut metadata = Map::new();
    for (key, item) in value.as_object()? {
        match key.as_str() {
            "status" | "stale" => {
                metadata.insert(key.clone(), item.clone());
            }
            "effective_worker_slots" if item.as_u64().is_some() => {
                metadata.insert(key.clone(), item.clone());
            }
            "current" | "limits" | "available" => {
                if let Some(object) = item.as_object() {
                    let mut fields = Map::new();
                    for (field, scalar) in object {
                        let valid = match (key.as_str(), field.as_str()) {
                            ("current" | "available", "workers" | "memory_bytes" | "pids")
                            | (
                                "limits",
                                "max_concurrent_workers"
                                | "max_total_memory_bytes"
                                | "max_total_pids",
                            ) => {
                                scalar.as_u64().is_some()
                                    || key == "available" && field == "workers" && scalar.is_null()
                            }
                            ("current" | "available", "cpus") | ("limits", "max_total_cpus") => {
                                scalar
                                    .as_f64()
                                    .is_some_and(|cpu| cpu.is_finite() && cpu >= 0.0)
                            }
                            _ => false,
                        };
                        if valid {
                            fields.insert(field.clone(), scalar.clone());
                        }
                    }
                    metadata.insert(key.clone(), Value::Object(fields));
                }
            }
            _ => (),
        }
    }
    Some(Value::Object(metadata))
}

#[test]
fn rejects_malformed_or_unbounded_frames_on_one_deadline() {
    assert_eq!(decode(b"not an envelope"), Err(HealthError::Malformed));
    assert_eq!(
        decode(br#"{"ok":true,"result":{}}"#),
        Err(HealthError::Malformed)
    );
    let (reader, writer) = rustix::net::socketpair(
        AddressFamily::UNIX,
        SocketType::STREAM,
        SocketFlags::NONBLOCK | SocketFlags::CLOEXEC,
        None,
    )
    .unwrap();
    assert_eq!(send(&writer, b"{", SendFlags::NOSIGNAL).unwrap(), 1);
    assert_eq!(
        read_frame(&reader, Instant::now() + Duration::from_millis(40)),
        Err(HealthError::Timeout),
    );
    let (reader, writer) = rustix::net::socketpair(
        AddressFamily::UNIX,
        SocketType::STREAM,
        SocketFlags::NONBLOCK | SocketFlags::CLOEXEC,
        None,
    )
    .unwrap();
    let data = vec![b'x'; HEALTH_FRAME + 1];
    assert_eq!(
        send(&writer, &data, SendFlags::NOSIGNAL).unwrap(),
        data.len()
    );
    assert_eq!(
        read_frame(&reader, Instant::now() + Duration::from_millis(100)),
        Err(HealthError::Oversize),
    );
}

#[test]
fn health_frames_preserve_exact_payload_and_wire_limit() {
    fn read(data: &[u8]) -> Result<Vec<u8>, HealthError> {
        let (reader, writer) = rustix::net::socketpair(
            AddressFamily::UNIX,
            SocketType::STREAM,
            SocketFlags::NONBLOCK | SocketFlags::CLOEXEC,
            None,
        )
        .unwrap();
        assert_eq!(
            send(&writer, data, SendFlags::NOSIGNAL).unwrap(),
            data.len()
        );
        read_frame(&reader, Instant::now() + Duration::from_secs(1))
    }

    for length in [1, 1023, 1024, 1025, HEALTH_FRAME - 1] {
        let mut wire = vec![b'x'; length];
        wire.push(b'\n');
        let frame = read(&wire).unwrap();
        assert_eq!(frame, &wire[..length]);
        assert!(frame.capacity() < HEALTH_FRAME);
    }
    let mut oversize = vec![b'x'; HEALTH_FRAME];
    oversize.push(b'\n');
    assert_eq!(read(&oversize), Err(HealthError::Oversize));
    assert_eq!(read(b"{}\n{}\n"), Err(HealthError::Malformed));
    assert_eq!(read(b"{}\n "), Err(HealthError::Malformed));
}

#[test]
fn missing_worker_cap_is_not_resource_only() {
    let mut available =
        serde_json::json!({"workers": null, "cpus": 1.0, "memory_bytes": 4, "pids": 2});
    assert_eq!(
        serde_json::from_value::<Available>(available.clone())
            .unwrap()
            .workers,
        None
    );
    available["workers"] = serde_json::json!(0);
    assert_eq!(
        serde_json::from_value::<Available>(available.clone())
            .unwrap()
            .workers,
        Some(0)
    );
    available.as_object_mut().unwrap().remove("workers");
    assert!(serde_json::from_value::<Available>(available).is_err());
}

#[cfg(test)]
#[derive(Deserialize)]
#[serde(tag = "expect", rename_all = "snake_case")]
enum Oracle {
    Health { result: Health },
    Error { error: HealthError },
}

#[test]
#[ignore = "check_broker_transport.py starts the real Python Broker on a disposable Unix socket"]
fn matches_actual_broker_health() {
    use std::{env, path::PathBuf};
    let path =
        PathBuf::from(env::var_os("MCP_LAB_BROKER_HEALTH_FIXTURE").expect("disposable fixture"));
    let pid = env::var("MCP_LAB_BROKER_HEALTH_PID")
        .unwrap()
        .parse()
        .unwrap();
    let peer = Pid::from_raw(pid).expect("fixture Broker PID");
    let fixture = Fixture::open_disposable(&path, false).unwrap();
    let oracle: Oracle = serde_json::from_slice(
        &fixture
            .root()
            .read_file("oracle.json", HEALTH_FRAME as u64)
            .unwrap(),
    )
    .unwrap();
    let result = query(fixture.root(), peer);
    match oracle {
        Oracle::Health { result: expected } => assert_eq!(result, Ok(expected)),
        Oracle::Error { error } => assert_eq!(result, Err(error)),
    }
}

#[cfg(test)]
mod public_capacity_tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn ambiguous_health_receipts_never_authorize_capacity() {
        for raw in [
            r#"{"ok":true,"ok":true,"result":{}}"#,
            r#"{"ok":true,"result":{"effective_worker_slots":0,"effective_worker_slots":6}}"#,
            r#"{"ok":true,"result":{"available":{"cpus":0,"cpus":8}}}"#,
            r#"{"ok":true,"result":{},"error":null}"#,
            r#"{"ok":false,"result":null,"error":{"code":"admission"}}"#,
            r#"{"ok":false,"error":{"code":"forbidden","code":"admission"}}"#,
            r#"{"ok":true,"result":[]}"#,
            r#"{"ok":false,"error":{"code":""}}"#,
        ] {
            assert_eq!(
                decode_reply::<serde_json::Value>(raw.as_bytes()),
                Err(HealthError::Malformed),
                "{raw}"
            );
        }
        let raw = br#"{"ok":true,"result":{"status":"ok","available":{"workers":null,"cpus":1.5},"effective_worker_slots":0}}"#;
        let result = decode_reply::<serde_json::Value>(raw).unwrap();
        assert_eq!(public_capacity(&result).unwrap(), result);
        assert_eq!(
            decode_reply::<serde_json::Value>(br#"{"ok":false,"error":{"code":"admission"}}"#),
            Err(HealthError::Busy)
        );
        assert_eq!(
            decode_reply::<serde_json::Value>(br#"{"ok":false,"error":{"code":"forbidden"}}"#),
            Err(HealthError::Forbidden)
        );
    }

    #[test]
    fn ok_reply_with_slots_is_kept() {
        let value = json!({"status": "ok", "effective_worker_slots": 4});
        let kept = public_capacity(&value).unwrap();
        assert_eq!(kept["status"], "ok");
        assert_eq!(kept["effective_worker_slots"], 4);
    }

    #[test]
    fn non_ok_or_bad_stale_is_dropped() {
        assert!(public_capacity(&json!({"status": "degraded"})).is_none());
        assert!(public_capacity(&json!({"status": "ok", "stale": 1})).is_none());
    }
}
