#![allow(unused_mut, unused_variables, non_snake_case)]
//! Ported host and infrastructure tools from src/mcp_lab/server.py.
//!
//! Covers host_call, host_targets, host_add, host_remove, host_terminal,
//! host_sudo, host_diagnostics, docker_inventory, infrastructure_targets,
//! infrastructure_policy, infrastructure_plan, infrastructure_confirm,
//! infrastructure_recovery, infrastructure_execute and infrastructure_reconcile.
//! The control plane, operation catalogue and provider adapters are ported
//! alongside the tool layer so every tool keeps its Python behaviour.
use std::os::unix::fs::MetadataExt;
use std::{
    collections::BTreeMap,
    io::{self, Read, Write},
    net::Shutdown,
    os::unix::net::UnixStream,
    path::{Path, PathBuf},
    sync::LazyLock,
    time::{Duration, Instant},
};

use regex_lite::Regex;
use rusqlite::{Connection, OptionalExtension, Row, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

use crate::{Failure, Payload};

// Compile fixed validation patterns once, retaining the exact accepted inputs.
static SSH_USERNAME_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[A-Za-z0-9_.-]{1,64}$").unwrap());
static SSH_HOSTNAME_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[A-Za-z0-9_.-]{1,253}$").unwrap());
static DOCKER_CONTEXT_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$").unwrap());
static DOCKER_ID_RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[0-9a-f]{12,64}$").unwrap());
static DOCKER_RESOURCE_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$").unwrap());
static IMAGE_REF_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"^(?:[A-Za-z0-9.-]+(?::[0-9]{1,5})?/)?[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?(?:@sha256:[0-9a-f]{64})?$").unwrap()
});
static IMAGE_DIGEST_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^sha256:[0-9a-f]{64}$").unwrap());
static SYSTEMD_UNIT_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"^[A-Za-z0-9_@:.\-]{1,255}\.(?:service|timer|socket|target|path|mount|slice)$")
        .unwrap()
});
static NETWORK_ADDRESS_RE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"^(?:\d{1,3}(?:\.\d{1,3}){3}|[0-9A-Fa-f:]{2,45}|[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*)$").unwrap()
});
static NETWORK_CIDR_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^\d{1,3}(?:\.\d{1,3}){3}/\d{1,2}$").unwrap());
static PROJECT_REF_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$").unwrap());
static INTERFACE_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[A-Za-z0-9]{1,15}$").unwrap());
static IDEMPOTENCY_KEY_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{7,127}$").unwrap());
static CONFIRMATION_TOKEN_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[0-9a-f]{64}$").unwrap());

const REQUEST_LIMIT: usize = 64 * 1024;
const REPLY_LIMIT: usize = 512 * 1024;
#[allow(dead_code)]
const CAPTURE_LIMIT: usize = 32 * 1024;
const DOCKER_TIMEOUT: Duration = Duration::from_secs(8);
const MAX_DOCKER_BYTES: usize = 512 * 1024;
const MAX_CONTAINERS: usize = 512;
const MAX_NETWORKS: usize = 256;
const RECOVERY_LIMIT: usize = 8 * 1024;
const RESULT_ENVELOPE: usize = 8 * 1024;
#[allow(dead_code)]
const MAX_ERROR_TEXT: usize = 512;

// ---------------------------------------------------------------------------
// Domain errors. Each maps to a fixed caller-safe message, never request text.
// ---------------------------------------------------------------------------

#[derive(Debug)]
pub struct HostError(&'static str);

impl std::fmt::Display for HostError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(self.0)
    }
}
impl std::error::Error for HostError {}

#[derive(Debug)]
pub struct OperationError(&'static str);

impl std::fmt::Display for OperationError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(self.0)
    }
}
impl std::error::Error for OperationError {}

#[derive(Debug)]
pub struct TargetError(&'static str);

impl std::fmt::Display for TargetError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(self.0)
    }
}
impl std::error::Error for TargetError {}

// ---------------------------------------------------------------------------
// Host terminal transport (src/mcp_lab/host_terminal.py).
// ---------------------------------------------------------------------------

fn host_name(value: &str) -> Result<String, HostError> {
    // Python re.fullmatch(r"[^\W_][\w .-]{0,63}", value) is Unicode-aware.
    // Reuse the pinned Python word table instead of regex-lite's ASCII \w.
    let mut chars = value.chars();
    let Some(first) = chars.next() else {
        return Err(HostError("invalid host alias"));
    };
    if first == '_'
        || !crate::project_name::python_word(first)
        || value.ends_with(' ')
        || !chars.enumerate().all(|(index, ch)| {
            index < 63 && (matches!(ch, ' ' | '.' | '-') || crate::project_name::python_word(ch))
        })
    {
        return Err(HostError("invalid host alias"));
    }
    Ok(value.to_string())
}

fn sockets() -> Result<BTreeMap<String, String>, HostError> {
    let raw = std::env::var("MCP_LAB_HOST_SOCKETS").unwrap_or_else(|_| "{}".to_string());
    let parsed: Value =
        serde_json::from_str(&raw).map_err(|_| HostError("invalid host socket configuration"))?;
    let Some(map) = parsed.as_object() else {
        return Err(HostError("expected a host socket map"));
    };
    let mut targets = BTreeMap::new();
    for (key, path) in map {
        host_name(key)?;
        let Some(path) = path.as_str() else {
            return Err(HostError("invalid host socket path"));
        };
        if !path.starts_with('/') || path.contains('\0') {
            return Err(HostError("invalid host socket path"));
        }
        targets.insert(key.clone(), path.to_string());
    }
    Ok(targets)
}

fn gateway_socket() -> Result<Option<String>, HostError> {
    match std::env::var("MCP_LAB_HOST_GATEWAY") {
        Ok(path) if !path.is_empty() => {
            if !path.starts_with('/') || path.contains('\0') {
                return Err(HostError("invalid host gateway socket"));
            }
            Ok(Some(path))
        }
        _ => Ok(None),
    }
}

fn line(payload: &Value, limit: usize) -> Result<Vec<u8>, HostError> {
    crate::json_bytes_bounded(payload, limit, true).map_err(|_| HostError("host message too large"))
}

const HOST_UNAVAILABLE: HostError = HostError("host unavailable, check state before retrying");

fn remaining_host_time(deadline: Instant) -> io::Result<Duration> {
    let remaining = deadline.saturating_duration_since(Instant::now());
    if remaining.is_zero() {
        return Err(io::ErrorKind::TimedOut.into());
    }
    Ok(remaining)
}

fn connect_host(path: &str, deadline: Instant) -> Result<UnixStream, HostError> {
    use rustix::{
        event::{PollFd, PollFlags, Timespec, poll},
        io::Errno,
        net::{
            AddressFamily, SocketAddrUnix, SocketFlags, SocketType, connect, socket_with, sockopt,
        },
    };
    remaining_host_time(deadline).map_err(|_| HOST_UNAVAILABLE)?;
    let address = SocketAddrUnix::new(path).map_err(|_| HOST_UNAVAILABLE)?;
    let fd = socket_with(
        AddressFamily::UNIX,
        SocketType::STREAM,
        SocketFlags::CLOEXEC | SocketFlags::NONBLOCK,
        None,
    )
    .map_err(|_| HOST_UNAVAILABLE)?;
    match connect(&fd, &address) {
        Ok(()) => (),
        Err(Errno::INPROGRESS | Errno::ALREADY | Errno::INTR) => loop {
            let left = remaining_host_time(deadline).map_err(|_| HOST_UNAVAILABLE)?;
            let interval = Timespec {
                tv_sec: left.as_secs().min(i64::MAX as u64) as i64,
                tv_nsec: left.subsec_nanos().into(),
            };
            let mut fds = [PollFd::new(&fd, PollFlags::OUT)];
            match poll(&mut fds, Some(&interval)) {
                Ok(0) => return Err(HOST_UNAVAILABLE),
                Ok(_) => {
                    sockopt::socket_error(&fd)
                        .and_then(|result| result)
                        .map_err(|_| HOST_UNAVAILABLE)?;
                    break;
                }
                Err(Errno::INTR) => continue,
                Err(_) => return Err(HOST_UNAVAILABLE),
            }
        },
        // A full Unix listen backlog must not block or retry a host operation.
        Err(_) => return Err(HOST_UNAVAILABLE),
    }
    let stream = UnixStream::from(fd);
    stream
        .set_nonblocking(false)
        .map_err(|_| HOST_UNAVAILABLE)?;
    remaining_host_time(deadline).map_err(|_| HOST_UNAVAILABLE)?;
    Ok(stream)
}

struct DeadlineStream {
    stream: UnixStream,
    deadline: Instant,
}

impl Read for DeadlineStream {
    fn read(&mut self, data: &mut [u8]) -> io::Result<usize> {
        self.stream
            .set_read_timeout(Some(remaining_host_time(self.deadline)?))?;
        let read = self.stream.read(data)?;
        remaining_host_time(self.deadline)?;
        Ok(read)
    }
}

impl Write for DeadlineStream {
    fn write(&mut self, data: &[u8]) -> io::Result<usize> {
        self.stream
            .set_write_timeout(Some(remaining_host_time(self.deadline)?))?;
        let written = self.stream.write(data)?;
        remaining_host_time(self.deadline)?;
        Ok(written)
    }
    fn flush(&mut self) -> io::Result<()> {
        remaining_host_time(self.deadline)?;
        self.stream.flush()
    }
}

fn exchange(path: &str, payload: &Value, timeout: Duration) -> Result<Value, HostError> {
    let raw = line(payload, REQUEST_LIMIT)?;
    let deadline = Instant::now() + timeout;
    let mut stream = DeadlineStream {
        stream: connect_host(path, deadline)?,
        deadline,
    };
    stream.write_all(&raw).map_err(|_| HOST_UNAVAILABLE)?;
    stream.flush().map_err(|_| HOST_UNAVAILABLE)?;
    let response = read_host_frame(&mut stream)?;
    let _ = stream.stream.shutdown(Shutdown::Both);
    parse_reply(&response)
}

fn read_host_frame(mut reader: impl Read) -> Result<Vec<u8>, HostError> {
    // One sentinel byte distinguishes a full frame from an oversized one.
    // Bound capacity as well as length, and avoid a second heap read buffer.
    const CAP: usize = REPLY_LIMIT + 1;
    let mut response = Vec::new();
    let mut chunk = [0_u8; 8192];
    while response.len() < CAP {
        let remaining = (CAP - response.len()).min(chunk.len());
        let count = match reader.read(&mut chunk[..remaining]) {
            Ok(0) => break,
            Ok(count) => count,
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => return Err(HOST_UNAVAILABLE),
        };
        let newline = chunk[..count].iter().position(|byte| *byte == b'\n');
        let used = newline.map_or(count, |index| index + 1);
        crate::extend_bounded(&mut response, &chunk[..used], CAP, 0)
            .map_err(|_| HOST_UNAVAILABLE)?;
        if newline.is_some() {
            break;
        }
    }
    if response.len() > REPLY_LIMIT && !response.ends_with(b"\n") {
        return Err(HostError("invalid or oversized host response"));
    }
    Ok(response)
}

fn parse_reply(response: &[u8]) -> Result<Value, HostError> {
    if !response.ends_with(b"\n") || response.len() > REPLY_LIMIT {
        return Err(HostError("incomplete or oversized host response"));
    }
    let result =
        crate::parse_unique_json(response).map_err(|_| HostError("invalid host response"))?;
    let Some(map) = result.as_object() else {
        return Err(HostError("invalid host response"));
    };
    if !map.get("ok").is_some_and(Value::is_boolean) {
        return Err(HostError("invalid host response"));
    }
    Ok(result)
}

fn timeout_of(payload: &Value) -> Result<u64, HostError> {
    let invalid = || HostError("timeout must be between 1 and 600 seconds");
    let seconds = match payload.get("timeout_seconds") {
        None => 30,
        Some(value) => value.as_u64().ok_or_else(invalid)?,
    };
    if !(1..=600).contains(&seconds) {
        return Err(invalid());
    }
    Ok(seconds)
}

fn gateway_device_names(
    static_sockets: &BTreeMap<String, String>,
    reply: &Value,
) -> Result<Vec<String>, HostError> {
    let targets = reply
        .get("targets")
        .and_then(Value::as_array)
        .filter(|_| reply["ok"] == Value::Bool(true))
        .ok_or(HostError("invalid SSH device list"))?;
    let mut names: std::collections::BTreeSet<String> = static_sockets.keys().cloned().collect();
    for target in targets {
        names.insert(host_name(
            target
                .as_str()
                .ok_or(HostError("invalid SSH device list"))?,
        )?);
    }
    Ok(names.into_iter().collect())
}

fn host_request(target: Option<&str>, payload: &Value) -> Result<Value, HostError> {
    let static_sockets = sockets()?;
    let gateway = gateway_socket()?;
    let action = payload.get("action").and_then(Value::as_str);
    if target.is_none() && action == Some("devices") {
        if let Some(gateway) = &gateway {
            match exchange(
                gateway,
                &json!({"action": "devices"}),
                Duration::from_secs(5),
            )
            .and_then(|reply| gateway_device_names(&static_sockets, &reply))
            {
                Ok(names) => return Ok(json!({"targets": names})),
                Err(_) => {
                    return Ok(json!({
                        "targets": sorted(&static_sockets),
                        "warning": "SSH list unavailable, showing static hosts only",
                    }));
                }
            }
        }
        return Ok(json!({"targets": sorted(&static_sockets)}));
    }
    let name = host_name(target.ok_or(HostError("unknown host target"))?)?;
    if matches!(action, Some("add") | Some("remove")) {
        if static_sockets.contains_key(&name) {
            return Err(HostError("a configured socket already owns this host name"));
        }
        let Some(gateway) = gateway else {
            return Err(HostError(
                "SSH device enrollment is disabled on this installation",
            ));
        };
        if action == Some("remove") && payload.get("confirmed") != Some(&Value::Bool(true)) {
            return Err(HostError("device removal requires confirmation"));
        }
        let mut framed = payload.clone();
        framed
            .as_object_mut()
            .unwrap()
            .insert("target".into(), json!(name));
        return exchange(&gateway, &framed, Duration::from_secs(43));
    }
    let timeout = timeout_of(payload)?;
    if let Some(path) = static_sockets.get(&name) {
        return exchange(path, payload, Duration::from_secs(timeout + 3));
    }
    let Some(gateway) = gateway else {
        return Err(HostError("unknown host target"));
    };
    exchange(
        &gateway,
        &json!({"action": "remote", "target": name, "request": payload}),
        Duration::from_secs(timeout + 13),
    )
}

fn sorted(map: &BTreeMap<String, String>) -> Vec<String> {
    map.keys().cloned().collect()
}

/// host_call: require write is enforced by the caller profile in main.rs.
pub(super) fn host_call(target: Option<&str>, payload: &Value) -> Result<Payload, Failure> {
    Payload::object(host_request(target, payload)?)
}

pub(super) fn host_targets(target: Option<&str>) -> Result<Payload, Failure> {
    let payload = match target {
        None => json!({"action": "devices"}),
        Some(_) => json!({"action": "list"}),
    };
    host_call(target, &payload)
}

pub(super) fn host_add(target: &str, ssh: &str) -> Result<Payload, Failure> {
    host_call(Some(target), &json!({"action": "add", "ssh": ssh}))
}

pub(super) fn host_remove(target: &str, confirmed: bool) -> Result<Payload, Failure> {
    host_call(
        Some(target),
        &json!({"action": "remove", "confirmed": confirmed}),
    )
}

#[derive(Deserialize)]
pub(super) struct TerminalRequest {
    target: String,
    program: String,
    args: Vec<String>,
    #[serde(default)]
    cwd: Option<String>,
    #[serde(default = "default_timeout")]
    timeout_seconds: u64,
    #[serde(default)]
    stdin_text: String,
}

fn default_timeout() -> u64 {
    30
}

pub(super) fn host_terminal(request: &TerminalRequest) -> Result<Payload, Failure> {
    host_call(
        Some(&request.target),
        &json!({
            "program": request.program,
            "args": request.args,
            "cwd": request.cwd,
            "timeout_seconds": request.timeout_seconds,
            "stdin_text": request.stdin_text,
        }),
    )
}

/// Host-terminal daemon entrypoint: deserialize one JSON request, run it
/// against the host terminal transport and return the JSON payload.
pub fn host_terminal_from_json(json: &str) -> Result<String, Failure> {
    let request: TerminalRequest = serde_json::from_str(json)
        .map_err(|e| Failure::from(format!("invalid host-terminal request: {e}")))?;
    let payload = host_terminal(&request)?;
    payload.to_json()
}

#[derive(Deserialize)]
pub(super) struct SudoRequest {
    target: String,
    program: String,
    args: Vec<String>,
}

pub(super) fn host_sudo(request: &SudoRequest) -> Result<Payload, Failure> {
    // The Rust stdio harness does not yet implement the negotiated MCP
    // input_required approval round-trip. Never treat caller-supplied JSON as
    // proof that a person approved an exact privileged command.
    let _ = (&request.target, &request.program, &request.args);
    Err(
        HostError("host sudo requires trusted interactive approval; unavailable in Rust Core")
            .into(),
    )
}

// ---------------------------------------------------------------------------
// Host and network diagnostics (src/mcp_lab/diagnostics.py + infrastructure.py).
// ---------------------------------------------------------------------------

fn default_state_dir() -> PathBuf {
    std::env::var_os("MCP_LAB_STATE_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/var/lib/mcp-lab"))
}

fn state_access(path: &Path) -> &'static str {
    match std::fs::metadata(path) {
        Ok(meta) => {
            if meta.uid() != rustix::process::getuid().as_raw() || !meta.is_dir() {
                return "unavailable";
            }
            if rustix::fs::Mode::from_bits_truncate(meta.mode()).contains(rustix::fs::Mode::RWXU) {
                return "unavailable";
            }
            "available"
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => "missing",
        Err(_) => "unavailable",
    }
}

fn docker_socket_state() -> &'static str {
    let path = Path::new("/var/run/docker.sock");
    match std::fs::symlink_metadata(path) {
        Ok(meta) => {
            if meta.mode() & 0o170000 != 0o140000 {
                return "unavailable";
            }
            if rustix::fs::access(path, rustix::fs::Access::WRITE_OK).is_ok() {
                "writable"
            } else {
                "not_writable"
            }
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => "missing",
        Err(_) => "unavailable",
    }
}

fn which_docker() -> bool {
    for dir in ["/bin", "/usr/bin"] {
        if std::fs::metadata(Path::new(dir).join("docker")).is_ok() {
            return true;
        }
    }
    false
}

fn host_snapshot() -> Value {
    let root = default_state_dir();
    let state = state_access(&root);
    let free = if state == "available" {
        rustix::fs::statvfs(&root)
            .ok()
            .map(|s| s.f_bavail * s.f_frsize)
    } else {
        None
    };
    json!({
        "os": std::env::consts::OS,
        "architecture": std::env::consts::ARCH,
        "logical_cpu_count": std::thread::available_parallelism().map(|n| n.get()).ok(),
        "state_directory": state,
        "state_free_bytes": free,
        "docker_cli": which_docker(),
        "docker_socket": docker_socket_state(),
    })
}

fn read_limited(path: &Path, limit: usize) -> String {
    match std::fs::read(path) {
        Ok(data) if data.len() <= limit => String::from_utf8_lossy(&data).into_owned(),
        _ => String::new(),
    }
}

fn container_scope() -> bool {
    if Path::new("/.dockerenv").exists() || Path::new("/run/.containerenv").exists() {
        return true;
    }
    let cgroup = read_limited(Path::new("/proc/1/cgroup"), 16 * 1024);
    ["/docker/", "/containerd/", "/kubepods/", "/libpod-"]
        .iter()
        .any(|marker| cgroup.contains(marker))
}

fn cpu_quota() -> Option<u64> {
    let text = read_limited(Path::new("/sys/fs/cgroup/cpu.max"), 256);
    let fields: Vec<&str> = text.split_whitespace().collect();
    if fields.len() != 2 || fields[0] == "max" {
        return None;
    }
    let quota: u64 = fields[0].parse().ok()?;
    let period: u64 = fields[1].parse().ok()?;
    if quota == 0 || period == 0 {
        return None;
    }
    Some(quota.div_ceil(period).max(1))
}

fn memory_limit() -> Option<u64> {
    let value = read_limited(Path::new("/sys/fs/cgroup/memory.max"), 256)
        .trim()
        .to_string();
    if !value.is_empty() && value != "max" {
        let amount: u64 = value.parse().ok()?;
        return if amount > 0 { Some(amount) } else { None };
    }
    for row in read_limited(Path::new("/proc/meminfo"), 16 * 1024).lines() {
        if let Some(rest) = row.strip_prefix("MemTotal:") {
            let kb: u64 = rest.split_whitespace().next()?.parse().ok()?;
            return Some(kb * 1024);
        }
    }
    None
}

fn interface_names() -> Vec<(i32, String)> {
    let Ok(entries) = std::fs::read_dir("/sys/class/net") else {
        return Vec::new();
    };
    let mut names: Vec<(i32, String)> = Vec::new();
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        let index = read_limited(&Path::new("/sys/class/net").join(&name).join("ifindex"), 16)
            .trim()
            .parse()
            .unwrap_or(0);
        names.push((index, name));
    }
    names.sort();
    names
}

fn ipv6_by_name() -> BTreeMap<String, Vec<String>> {
    let mut map: BTreeMap<String, Vec<String>> = BTreeMap::new();
    for row in read_limited(Path::new("/proc/net/if_inet6"), 64 * 1024).lines() {
        let columns: Vec<&str> = row.split_whitespace().collect();
        if columns.len() != 6 {
            continue;
        }
        let Some(bytes) = (0..columns[0].len())
            .step_by(2)
            .try_fold(Vec::new(), |mut acc, i| {
                acc.push(u8::from_str_radix(&columns[0][i..i + 2], 16).ok()?);
                Some(acc)
            })
        else {
            continue;
        };
        if bytes.iter().all(|b| *b == 0) || bytes[0] == 0 && bytes[1..].iter().all(|b| *b == 0) {
            continue;
        }
        map.entry(columns[5].to_string())
            .or_default()
            .push(format_ipv6(&bytes));
    }
    map
}

fn format_ipv6(bytes: &[u8]) -> String {
    let mut groups: Vec<String> = bytes
        .chunks(2)
        .map(|c| format!("{:02x}{:02x}", c[0], c[1]))
        .collect();
    // Collapse the longest run of zero groups, mirroring inet_ntop loosely.
    let mut best = (0, 0);
    let mut cur = (0, 0);
    for (i, g) in groups.iter().enumerate() {
        if *g == "0000" {
            if cur.0 == 0 {
                cur.0 = i;
            }
            cur.1 = i;
        } else if cur.1 > cur.0 && cur.1 - cur.0 + 1 > best.1 - best.0 + 1 {
            best = cur;
        }
        cur.0 = 0;
    }
    if best.1 > best.0 && best.1 - best.0 + 1 >= 2 {
        let mut out = String::new();
        for (i, g) in groups.iter().enumerate() {
            if i == best.0 {
                out.push(':');
                continue;
            }
            if i == best.0 + 1 {
                continue;
            }
            if !out.is_empty() && !out.ends_with(':') {
                out.push(':');
            }
            out.push_str(g);
        }
        out.push(':');
        return out;
    }
    groups.join(":")
}

fn interfaces() -> Vec<Value> {
    let ipv6 = ipv6_by_name();
    let mut rows = Vec::new();
    for (index, name) in interface_names().into_iter().take(64) {
        if name.is_empty() || name.len() > 64 || name.chars().any(|c| (c as u32) < 33) {
            continue;
        }
        let base = Path::new("/sys/class/net").join(&name);
        let state = read_limited(&base.join("operstate"), 128)
            .trim()
            .to_string();
        let ipv4: Vec<String> = Vec::new();
        rows.push(json!({
            "name": name,
            "index": index,
            "state": if state.is_empty() { "unknown" } else { &state },
            "ipv4_addresses": ipv4,
            "ipv6_addresses": ipv6.get(&name).cloned().unwrap_or_default().into_iter().take(16).collect::<Vec<_>>(),
        }));
    }
    rows
}

fn default_routes() -> Vec<Value> {
    let mut routes = Vec::new();
    for row in read_limited(Path::new("/proc/net/route"), 64 * 1024)
        .lines()
        .skip(1)
    {
        let columns: Vec<&str> = row.split_whitespace().collect();
        if columns.len() < 8 || columns[1] != "00000000" {
            continue;
        }
        let Ok(flags) = u32::from_str_radix(columns[3], 16) else {
            continue;
        };
        let Ok(gateway) = u32::from_str_radix(columns[2], 16) else {
            continue;
        };
        if flags & 1 != 0 {
            routes.push(json!({
                "interface": &columns[0][..columns[0].len().min(64)],
                "gateway": format!("{}.{}.{}.{}", gateway & 0xff, (gateway >> 8) & 0xff, (gateway >> 16) & 0xff, (gateway >> 24) & 0xff),
            }));
            if routes.len() == 16 {
                break;
            }
        }
    }
    routes
}

pub(super) fn host_diagnostics() -> Result<Payload, Failure> {
    let mut result = host_snapshot();
    let cpu_quota = cpu_quota();
    let logical = result["logical_cpu_count"].as_u64().unwrap_or(0);
    let map = result.as_object_mut().unwrap();
    map.insert(
        "execution_scope".into(),
        json!(if container_scope() {
            "container"
        } else {
            "unknown"
        }),
    );
    map.insert("memory_limit_bytes".into(), json!(memory_limit()));
    map.insert(
        "effective_cpu_count".into(),
        json!(cpu_quota.unwrap_or(logical)),
    );
    map.insert(
        "network".into(),
        json!({
            "interfaces": interfaces(),
            "default_ipv4_routes": default_routes(),
        }),
    );
    Payload::object(result)
}

// ---------------------------------------------------------------------------
// Docker inventory (src/mcp_lab/infrastructure.py).
// ---------------------------------------------------------------------------

fn process_environment() -> Vec<(String, String)> {
    let mut env = vec![
        ("PATH".to_string(), ":/bin:/usr/bin".to_string()),
        ("HOME".to_string(), home_dir()),
        ("LC_ALL".to_string(), "C.UTF-8".to_string()),
    ];
    if let Ok(config) = std::env::var("DOCKER_CONFIG")
        && Path::new(&config).is_absolute()
    {
        env.push(("DOCKER_CONFIG".to_string(), config));
    }
    if let Ok(agent) = std::env::var("SSH_AUTH_SOCK")
        && Path::new(&agent).is_absolute()
        && Path::new(&agent).exists()
    {
        env.push(("SSH_AUTH_SOCK".to_string(), agent));
    }
    env
}

fn home_dir() -> String {
    std::env::var("HOME").unwrap_or_else(|_| "/root".to_string())
}

fn run_docker(binary: &str, context: &str, args: &[&str], max_output: usize) -> Option<String> {
    let mut command = std::process::Command::new(binary);
    command.arg("--context").arg(context).args(args);
    command.current_dir(std::env::current_dir().ok()?);
    command.env_clear();
    for (key, value) in process_environment() {
        command.env(key, value);
    }
    let output =
        crate::native_process::bounded(&mut command, &[], DOCKER_TIMEOUT, max_output).ok()?;
    if output.returncode == 0 {
        Some(output.stdout)
    } else {
        None
    }
}

fn docker_context_endpoint(binary: &str, context: &str) -> Option<String> {
    let mut command = std::process::Command::new(binary);
    command.args([
        "context",
        "inspect",
        "--format",
        "{{json .Endpoints.docker}}",
        context,
    ]);
    command.current_dir(std::env::current_dir().ok()?);
    command.env_clear();
    for (key, value) in process_environment() {
        command.env(key, value);
    }
    let output =
        crate::native_process::bounded(&mut command, &[], DOCKER_TIMEOUT, 16 * 1024).ok()?;
    if output.returncode != 0 {
        return None;
    }
    let payload: Value = serde_json::from_str(&output.stdout).ok()?;
    let endpoint = payload.get("Host").and_then(Value::as_str)?;
    if endpoint.len() > 512 {
        return None;
    }
    let parsed = ssh_endpoint_parts(endpoint)?;
    let (hostname, port, username, password) = parsed;
    if username.is_some_and(|u| !SSH_USERNAME_RE.is_match(u)) {
        return None;
    }
    if password.is_some() {
        return None;
    }
    let valid_host =
        hostname.parse::<std::net::IpAddr>().is_ok() || SSH_HOSTNAME_RE.is_match(hostname);
    if !valid_host || port.is_some_and(|p| !(1..=65535).contains(&p)) {
        return None;
    }
    Some(endpoint.to_string())
}

#[allow(clippy::type_complexity)]
fn ssh_endpoint_parts(endpoint: &str) -> Option<(&str, Option<u16>, Option<&str>, Option<&str>)> {
    let rest = endpoint.strip_prefix("ssh://")?;
    let (authority, tail) = rest.split_once('/').unwrap_or((rest, ""));
    if !tail.is_empty() && tail != "/" {
        return None;
    }
    let (userinfo, hostport) = authority.split_once('@').unwrap_or(("", authority));
    let (host, port) = hostport
        .rsplit_once(':')
        .map_or((hostport, None), |(h, p)| (h, p.parse::<u16>().ok()));
    let username = if userinfo.is_empty() {
        None
    } else {
        Some(userinfo)
    };
    let password = userinfo.split_once(':').map(|(_, p)| p);
    Some((host, port, username, password))
}

fn configured_docker_contexts() -> Value {
    let raw = std::env::var("MCP_LAB_DOCKER_CONTEXTS")
        .or_else(|_| std::env::var("MCP_LAB_DOCKER_CONTEXT"))
        .unwrap_or_default();
    let contexts: Vec<String> = raw
        .split(',')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    if contexts.iter().any(|c| !DOCKER_CONTEXT_RE.is_match(c)) || {
        let mut set: Vec<&String> = contexts.iter().collect();
        set.sort();
        set.dedup();
        set.len() != contexts.len()
    } {
        return json!({"status": "unavailable", "reason": "ssh_context_configuration_invalid", "contexts": []});
    }
    if contexts.is_empty() {
        return json!({"status": "unavailable", "reason": "ssh_context_not_configured", "contexts": []});
    }
    json!({"status": "available", "contexts": contexts})
}

fn docker_unavailable(reason: &str) -> Value {
    json!({
        "status": "unavailable",
        "reason": reason,
        "container_count": 0,
        "containers": [],
        "network_count": 0,
        "networks": [],
    })
}

pub(super) fn docker_inventory() -> Result<Payload, Failure> {
    let configured = configured_docker_contexts();
    let contexts = configured["contexts"]
        .as_array()
        .cloned()
        .unwrap_or_default();
    let context = if contexts.len() == 1 {
        contexts[0].as_str().unwrap().to_string()
    } else {
        let reason = if configured["status"] != "available" {
            configured["reason"].as_str().unwrap().to_string()
        } else {
            "ssh_context_required".to_string()
        };
        return Payload::object(docker_unavailable(&reason));
    };
    let Some(binary) = ["docker"].iter().find_map(|b| {
        (["/bin", "/usr/bin"]
            .iter()
            .map(|d| Path::new(d).join(b))
            .any(|p| p.exists()))
        .then(|| b.to_string())
    }) else {
        return Payload::object(docker_unavailable("docker_cli_missing"));
    };
    if docker_context_endpoint(&binary, &context).is_none() {
        return Payload::object(docker_unavailable("ssh_context_unavailable_or_invalid"));
    }
    let host_template =
        "{{.ServerVersion}}\\t{{.OperatingSystem}}\\t{{.Architecture}}\\t{{.NCPU}}\\t{{.MemTotal}}";
    let Some(host_output) = run_docker(
        &binary,
        &context,
        &["info", "--format", host_template],
        16 * 1024,
    ) else {
        return Payload::object(docker_unavailable("ssh_context_unavailable"));
    };
    let host_fields: Vec<&str> = host_output.trim().split('\t').collect();
    if host_fields.len() != 5
        || host_fields[..3]
            .iter()
            .zip([64, 128, 64])
            .any(|(v, l)| v.len() > l as usize || v.chars().any(|c| (c as u32) < 32))
    {
        return Payload::object(docker_unavailable("docker_response_invalid"));
    }
    let cpu_count: i64 = host_fields[3].parse().unwrap_or(-1);
    let memory_bytes: i64 = host_fields[4].parse().unwrap_or(-1);
    if cpu_count <= 0 || memory_bytes < 0 {
        return Payload::object(docker_unavailable("docker_response_invalid"));
    }
    let container_template =
        "{{.ID}}\\t{{.Image}}\\t{{.Names}}\\t{{.State}}\\t{{.Status}}\\t{{.Ports}}";
    let Some(container_output) = run_docker(
        &binary,
        &context,
        &["ps", "--all", "--no-trunc", "--format", container_template],
        MAX_DOCKER_BYTES,
    ) else {
        return Payload::object(docker_unavailable("ssh_context_unavailable"));
    };
    let mut containers = Vec::new();
    for row in container_output.lines() {
        let fields: Vec<&str> = row.split('\t').collect();
        if fields.len() != 6 || !DOCKER_ID_RE.is_match(fields[0]) {
            return Payload::object(docker_unavailable("docker_response_invalid"));
        }
        let values = [&fields[1], &fields[2], &fields[3], &fields[4], &fields[5]];
        if values
            .iter()
            .zip([256, 128, 32, 256, 512])
            .any(|(v, l)| v.len() > l as usize || v.chars().any(|c| (c as u32) < 32))
        {
            return Payload::object(docker_unavailable("docker_response_invalid"));
        }
        containers.push(json!({
            "id": &fields[0][..12], "image": fields[1], "name": fields[2],
            "state": fields[3], "status": fields[4], "ports": fields[5],
        }));
        if containers.len() > MAX_CONTAINERS {
            return Payload::object(docker_unavailable("docker_response_too_large"));
        }
    }
    let network_template = "{{.ID}}\\t{{.Name}}\\t{{.Driver}}\\t{{.Scope}}\\t{{.IPv6}}";
    let Some(network_output) = run_docker(
        &binary,
        &context,
        &["network", "ls", "--no-trunc", "--format", network_template],
        128 * 1024,
    ) else {
        return Payload::object(docker_unavailable("ssh_context_unavailable"));
    };
    let mut networks = Vec::new();
    for row in network_output.lines() {
        let fields: Vec<&str> = row.split('\t').collect();
        if fields.len() != 5
            || !DOCKER_ID_RE.is_match(fields[0])
            || !matches!(fields[4], "true" | "false")
        {
            return Payload::object(docker_unavailable("docker_response_invalid"));
        }
        if [&fields[1], &fields[2], &fields[3]]
            .iter()
            .zip([128, 64, 32])
            .any(|(v, l)| v.len() > l as usize || v.chars().any(|c| (c as u32) < 32))
        {
            return Payload::object(docker_unavailable("docker_response_invalid"));
        }
        networks.push(json!({
            "id": &fields[0][..12], "name": fields[1], "driver": fields[2],
            "scope": fields[3], "ipv6": fields[4] == "true",
        }));
        if networks.len() > MAX_NETWORKS {
            return Payload::object(docker_unavailable("docker_response_too_large"));
        }
    }
    Payload::object(json!({
        "status": "available",
        "context": context,
        "host": {
            "server_version": &host_fields[0][..host_fields[0].len().min(64)],
            "operating_system": &host_fields[1][..host_fields[1].len().min(128)],
            "architecture": &host_fields[2][..host_fields[2].len().min(64)],
            "cpu_count": cpu_count,
            "memory_bytes": memory_bytes,
        },
        "container_count": containers.len(),
        "containers": containers,
        "network_count": networks.len(),
        "networks": networks,
    }))
}

// ---------------------------------------------------------------------------
// Operation catalogue (src/mcp_lab/infrastructure_operations.py).
// ---------------------------------------------------------------------------

#[derive(Clone, Copy)]
pub struct OperationDefinition {
    pub id: &'static str,
    pub provider: &'static str,
    pub risk: &'static str,
    pub argument_names: &'static [&'static str],
    pub resource_argument: Option<&'static str>,
    pub timeout_seconds: f64,
    pub max_output_bytes: usize,
    #[allow(dead_code)]
    pub cancellation_supported: bool,
}

const DEFINITIONS: &[OperationDefinition] = &[
    OperationDefinition {
        id: "docker.inventory",
        provider: "docker",
        risk: "read-only",
        argument_names: &[],
        resource_argument: None,
        timeout_seconds: 8.0,
        max_output_bytes: 512 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "docker.privilege",
        provider: "docker",
        risk: "read-only",
        argument_names: &[],
        resource_argument: None,
        timeout_seconds: 8.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "docker.container.inspect",
        provider: "docker",
        risk: "read-only",
        argument_names: &["container_id"],
        resource_argument: Some("container_id"),
        timeout_seconds: 8.0,
        max_output_bytes: 32 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "docker.container.logs",
        provider: "docker",
        risk: "read-only",
        argument_names: &["container_id", "tail"],
        resource_argument: Some("container_id"),
        timeout_seconds: 8.0,
        max_output_bytes: 64 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "docker.container.stats",
        provider: "docker",
        risk: "read-only",
        argument_names: &["container_id"],
        resource_argument: Some("container_id"),
        timeout_seconds: 8.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "docker.container.start",
        provider: "docker",
        risk: "change",
        argument_names: &["container_id"],
        resource_argument: Some("container_id"),
        timeout_seconds: 20.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "docker.container.stop",
        provider: "docker",
        risk: "change",
        argument_names: &["container_id"],
        resource_argument: Some("container_id"),
        timeout_seconds: 20.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "docker.container.restart",
        provider: "docker",
        risk: "change",
        argument_names: &["container_id"],
        resource_argument: Some("container_id"),
        timeout_seconds: 20.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "docker.container.pause",
        provider: "docker",
        risk: "change",
        argument_names: &["container_id"],
        resource_argument: Some("container_id"),
        timeout_seconds: 20.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "docker.container.unpause",
        provider: "docker",
        risk: "change",
        argument_names: &["container_id"],
        resource_argument: Some("container_id"),
        timeout_seconds: 20.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "docker.container.remove",
        provider: "docker",
        risk: "destructive",
        argument_names: &["container_id"],
        resource_argument: Some("container_id"),
        timeout_seconds: 20.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "docker.images.list",
        provider: "docker",
        risk: "read-only",
        argument_names: &[],
        resource_argument: None,
        timeout_seconds: 10.0,
        max_output_bytes: 128 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "docker.image.pull",
        provider: "docker",
        risk: "change",
        argument_names: &["image"],
        resource_argument: Some("image"),
        timeout_seconds: 300.0,
        max_output_bytes: 64 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "docker.image.remove",
        provider: "docker",
        risk: "destructive",
        argument_names: &["image"],
        resource_argument: Some("image"),
        timeout_seconds: 30.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "docker.networks.list",
        provider: "docker",
        risk: "read-only",
        argument_names: &[],
        resource_argument: None,
        timeout_seconds: 10.0,
        max_output_bytes: 128 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "docker.network.remove",
        provider: "docker",
        risk: "destructive",
        argument_names: &["network"],
        resource_argument: Some("network"),
        timeout_seconds: 30.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "docker.volumes.list",
        provider: "docker",
        risk: "read-only",
        argument_names: &[],
        resource_argument: None,
        timeout_seconds: 10.0,
        max_output_bytes: 128 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "docker.volume.remove",
        provider: "docker",
        risk: "critical",
        argument_names: &["volume"],
        resource_argument: Some("volume"),
        timeout_seconds: 30.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "compose.config",
        provider: "compose",
        risk: "read-only",
        argument_names: &["project"],
        resource_argument: Some("project"),
        timeout_seconds: 20.0,
        max_output_bytes: 256 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "compose.ps",
        provider: "compose",
        risk: "read-only",
        argument_names: &["project"],
        resource_argument: Some("project"),
        timeout_seconds: 15.0,
        max_output_bytes: 64 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "compose.up",
        provider: "compose",
        risk: "change",
        argument_names: &["project"],
        resource_argument: Some("project"),
        timeout_seconds: 180.0,
        max_output_bytes: 64 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "compose.restart",
        provider: "compose",
        risk: "change",
        argument_names: &["project"],
        resource_argument: Some("project"),
        timeout_seconds: 120.0,
        max_output_bytes: 64 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "compose.stop",
        provider: "compose",
        risk: "change",
        argument_names: &["project"],
        resource_argument: Some("project"),
        timeout_seconds: 60.0,
        max_output_bytes: 32 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "compose.down",
        provider: "compose",
        risk: "destructive",
        argument_names: &["project"],
        resource_argument: Some("project"),
        timeout_seconds: 90.0,
        max_output_bytes: 64 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "compose.pull",
        provider: "compose",
        risk: "change",
        argument_names: &["project"],
        resource_argument: Some("project"),
        timeout_seconds: 300.0,
        max_output_bytes: 64 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "linux.host",
        provider: "linux",
        risk: "read-only",
        argument_names: &[],
        resource_argument: None,
        timeout_seconds: 10.0,
        max_output_bytes: 32 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "linux.modules",
        provider: "linux",
        risk: "read-only",
        argument_names: &[],
        resource_argument: None,
        timeout_seconds: 10.0,
        max_output_bytes: 64 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "linux.processes",
        provider: "linux",
        risk: "read-only",
        argument_names: &["limit"],
        resource_argument: None,
        timeout_seconds: 10.0,
        max_output_bytes: 128 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "linux.services",
        provider: "linux",
        risk: "read-only",
        argument_names: &["limit"],
        resource_argument: None,
        timeout_seconds: 15.0,
        max_output_bytes: 128 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "linux.journal",
        provider: "linux",
        risk: "read-only",
        argument_names: &["limit"],
        resource_argument: None,
        timeout_seconds: 15.0,
        max_output_bytes: 128 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "linux.filesystem",
        provider: "linux",
        risk: "read-only",
        argument_names: &[],
        resource_argument: None,
        timeout_seconds: 10.0,
        max_output_bytes: 64 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "linux.service.start",
        provider: "linux",
        risk: "change",
        argument_names: &["unit"],
        resource_argument: Some("unit"),
        timeout_seconds: 30.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "linux.service.stop",
        provider: "linux",
        risk: "change",
        argument_names: &["unit"],
        resource_argument: Some("unit"),
        timeout_seconds: 30.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "linux.service.restart",
        provider: "linux",
        risk: "change",
        argument_names: &["unit"],
        resource_argument: Some("unit"),
        timeout_seconds: 30.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "linux.service.enable",
        provider: "linux",
        risk: "change",
        argument_names: &["unit"],
        resource_argument: Some("unit"),
        timeout_seconds: 30.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "linux.service.disable",
        provider: "linux",
        risk: "change",
        argument_names: &["unit"],
        resource_argument: Some("unit"),
        timeout_seconds: 30.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "linux.service.status",
        provider: "linux",
        risk: "read-only",
        argument_names: &["unit"],
        resource_argument: Some("unit"),
        timeout_seconds: 10.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "network.interfaces",
        provider: "network",
        risk: "read-only",
        argument_names: &[],
        resource_argument: None,
        timeout_seconds: 10.0,
        max_output_bytes: 64 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "network.routes",
        provider: "network",
        risk: "read-only",
        argument_names: &[],
        resource_argument: None,
        timeout_seconds: 10.0,
        max_output_bytes: 64 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "network.dns",
        provider: "network",
        risk: "read-only",
        argument_names: &[],
        resource_argument: None,
        timeout_seconds: 10.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "network.connectivity",
        provider: "network",
        risk: "read-only",
        argument_names: &["address"],
        resource_argument: Some("address"),
        timeout_seconds: 15.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "network.route.add",
        provider: "network",
        risk: "critical",
        argument_names: &["destination", "gateway", "device"],
        resource_argument: Some("destination"),
        timeout_seconds: 20.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
    OperationDefinition {
        id: "network.route.show",
        provider: "network",
        risk: "read-only",
        argument_names: &["destination"],
        resource_argument: Some("destination"),
        timeout_seconds: 10.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: true,
    },
    OperationDefinition {
        id: "network.route.del",
        provider: "network",
        risk: "change",
        argument_names: &["destination"],
        resource_argument: Some("destination"),
        timeout_seconds: 20.0,
        max_output_bytes: 16 * 1024,
        cancellation_supported: false,
    },
];

fn operation_definition(id: &str) -> Result<&'static OperationDefinition, OperationError> {
    DEFINITIONS
        .iter()
        .find(|d| d.id == id)
        .ok_or(OperationError("infrastructure operation is not registered"))
}

fn container_id(args: &Value) -> Result<String, OperationError> {
    let value = args
        .get("container_id")
        .and_then(Value::as_str)
        .ok_or(OperationError(
            "container_id must be a full or abbreviated hexadecimal Docker ID",
        ))?;
    if !DOCKER_ID_RE.is_match(value) {
        return Err(OperationError(
            "container_id must be a full or abbreviated hexadecimal Docker ID",
        ));
    }
    Ok(value.to_string())
}

fn resource_name(args: &Value, key: &str) -> Result<String, OperationError> {
    let value = args
        .get(key)
        .and_then(Value::as_str)
        .ok_or(OperationError("safe Docker resource name required"))?;
    if value == "." || value == ".." || !DOCKER_RESOURCE_RE.is_match(value) {
        return Err(OperationError("safe Docker resource name required"));
    }
    Ok(value.to_string())
}

fn image_ref(args: &Value) -> Result<String, OperationError> {
    let value = args
        .get("image")
        .and_then(Value::as_str)
        .ok_or(OperationError(
            "image must be a valid bounded image reference",
        ))?;
    let ok = IMAGE_REF_RE.is_match(value) || IMAGE_DIGEST_RE.is_match(value);
    if !ok {
        return Err(OperationError(
            "image must be a valid bounded image reference",
        ));
    }
    Ok(value.to_string())
}

fn tail(args: &Value) -> Result<i64, OperationError> {
    let value = args.get("tail").and_then(Value::as_i64).unwrap_or(100);
    if !(1..=2000).contains(&value) {
        return Err(OperationError(
            "tail must be an integer from 1 through 2000",
        ));
    }
    Ok(value)
}

fn linux_limit(args: &Value) -> Result<i64, OperationError> {
    let value = args.get("limit").and_then(Value::as_i64).unwrap_or(100);
    if !(1..=1000).contains(&value) {
        return Err(OperationError(
            "limit must be an integer from 1 through 1000",
        ));
    }
    Ok(value)
}

fn linux_unit(args: &Value) -> Result<String, OperationError> {
    let value = args
        .get("unit")
        .and_then(Value::as_str)
        .ok_or(OperationError("unit must be a systemd unit name"))?;
    if !SYSTEMD_UNIT_RE.is_match(value) {
        return Err(OperationError(
            "unit must be a systemd unit name ending in .service, .timer, .socket, .target, .path, .mount or .slice",
        ));
    }
    Ok(value.to_string())
}

fn network_address(args: &Value, key: &str) -> Result<String, OperationError> {
    let value = args.get(key).and_then(Value::as_str).ok_or(OperationError(
        "address must be one literal IPv4/IPv6 address or hostname",
    ))?;
    if !NETWORK_ADDRESS_RE.is_match(value) {
        return Err(OperationError(
            "address must be one literal IPv4/IPv6 address or hostname",
        ));
    }
    if value.contains(':') && value.parse::<std::net::IpAddr>().is_err() {
        return Err(OperationError(
            "address must be one literal IPv4/IPv6 address or hostname",
        ));
    }
    if value.matches('.').count() == 3
        && value.replace('.', "").chars().all(|c| c.is_ascii_digit())
        && value
            .split('.')
            .any(|p| p.parse::<u16>().map_or(true, |n| n > 255))
    {
        return Err(OperationError(
            "address must be one literal IPv4/IPv6 address or hostname",
        ));
    }
    Ok(value.to_string())
}

fn network_cidr(args: &Value, key: &str) -> Result<String, OperationError> {
    let value = args
        .get(key)
        .and_then(Value::as_str)
        .ok_or(OperationError("destination must be an IPv4 CIDR prefix"))?;
    if !NETWORK_CIDR_RE.is_match(value) {
        return Err(OperationError("destination must be an IPv4 CIDR prefix"));
    }
    Ok(value.to_string())
}

fn project_ref(args: &Value) -> Result<String, OperationError> {
    let value = args
        .get("project")
        .and_then(Value::as_str)
        .ok_or(OperationError(
            "project must be a registered project reference",
        ))?;
    if !PROJECT_REF_RE.is_match(value) {
        return Err(OperationError(
            "project must be a registered project reference",
        ));
    }
    Ok(value.to_string())
}

fn build_argv(def: &OperationDefinition, args: &Value) -> Result<Vec<String>, OperationError> {
    let s = |v: Vec<&str>| v.into_iter().map(String::from).collect::<Vec<String>>();
    Ok(match def.id {
        "docker.inventory" => s(vec![
            "ps",
            "--all",
            "--no-trunc",
            "--format",
            "{{.ID}}\\t{{.Image}}\\t{{.Names}}\\t{{.State}}\\t{{.Status}}\\t{{.Ports}}",
        ]),
        "docker.images.list" => s(vec![
            "images",
            "--digests",
            "--format",
            "{{.ID}}\\t{{.Repository}}\\t{{.Tag}}\\t{{.Size}}",
        ]),
        "docker.networks.list" => s(vec![
            "network",
            "ls",
            "--no-trunc",
            "--format",
            "{{.ID}}\\t{{.Name}}\\t{{.Driver}}\\t{{.Scope}}\\t{{.IPv6}}",
        ]),
        "docker.volumes.list" => s(vec![
            "volume",
            "ls",
            "--format",
            "{{.Name}}\\t{{.Driver}}\\t{{.Scope}}",
        ]),
        "docker.privilege" => s(vec![
            "info",
            "--format",
            "{{.ServerVersion}}\\t{{.OperatingSystem}}\\t{{.Architecture}}\\t{{.DockerRootDir}}\\t{{.CgroupDriver}}\\t{{.CgroupVersion}}\\t{{json .SecurityOptions}}",
        ]),
        "docker.container.inspect" => {
            let mut v = s(vec![
                "inspect",
                "--format",
                "{{.Id}}\\t{{.Image}}\\t{{.Name}}\\t{{.State.Status}}\\t{{.RestartCount}}",
            ]);
            v.push(container_id(args)?);
            v
        }
        "docker.container.logs" => {
            let mut v = s(vec!["logs", "--timestamps", "--tail"]);
            v.push(tail(args)?.to_string());
            v.push(container_id(args)?);
            v
        }
        "docker.container.stats" => {
            let mut v = s(vec![
                "stats",
                "--no-stream",
                "--format",
                "{{.ID}}\\t{{.CPUPerc}}\\t{{.MemUsage}}\\t{{.MemPerc}}\\t{{.NetIO}}\\t{{.BlockIO}}",
            ]);
            v.push(container_id(args)?);
            v
        }
        "docker.container.start"
        | "docker.container.stop"
        | "docker.container.restart"
        | "docker.container.pause"
        | "docker.container.unpause" => {
            let mut v = s(vec![""]);
            v[0] = def.id.trim_start_matches("docker.container.").to_string();
            v.push(container_id(args)?);
            v
        }
        "docker.container.remove" => {
            let mut v = s(vec!["rm"]);
            v.push(container_id(args)?);
            v
        }
        "docker.image.pull" => {
            let mut v = s(vec!["pull"]);
            v.push(image_ref(args)?);
            v
        }
        "docker.image.remove" => {
            let mut v = s(vec!["image", "rm"]);
            v.push(image_ref(args)?);
            v
        }
        "docker.network.remove" => {
            let mut v = s(vec!["network", "rm"]);
            v.push(resource_name(args, "network")?);
            v
        }
        "docker.volume.remove" => {
            let mut v = s(vec!["volume", "rm"]);
            v.push(resource_name(args, "volume")?);
            v
        }
        id if id.starts_with("compose.") => {
            project_ref(args)?;
            let mut argv = s(vec!["compose"]);
            argv.extend(match id {
                "compose.config" => s(vec!["config"]),
                "compose.ps" => s(vec!["ps", "--all", "--format", "json"]),
                "compose.up" => s(vec!["up", "-d"]),
                "compose.restart" => s(vec!["restart"]),
                "compose.stop" => s(vec!["stop"]),
                "compose.down" => s(vec!["down"]),
                _ => s(vec!["pull"]),
            });
            argv
        }
        "linux.host" => s(vec!["uname", "-a"]),
        "linux.modules" => s(vec!["cat", "/proc/modules"]),
        "linux.processes" => {
            linux_limit(args)?;
            s(vec![
                "ps",
                "-eo",
                "pid,ppid,user,pcpu,pmem,etime,comm",
                "--no-headers",
            ])
        }
        "linux.services" => {
            linux_limit(args)?;
            s(vec![
                "systemctl",
                "list-units",
                "--type=service",
                "--all",
                "--no-pager",
                "--plain",
                "--full",
            ])
        }
        "linux.journal" => {
            let mut v = s(vec![
                "journalctl",
                "--no-pager",
                "--output=short",
                "--reverse",
                "-n",
            ]);
            v.push(linux_limit(args)?.to_string());
            v
        }
        "linux.filesystem" => s(vec!["df", "-hTP"]),
        id if id.starts_with("linux.service.") && id != "linux.service.status" => {
            let mut v = s(vec!["systemctl", id.trim_start_matches("linux.service.")]);
            v.push(linux_unit(args)?);
            v
        }
        "linux.service.status" => {
            let mut v = s(vec!["systemctl", "show"]);
            v.push(linux_unit(args)?);
            v.extend(s(vec![
                "--property=ActiveState",
                "--property=SubState",
                "--property=UnitFileState",
                "--no-pager",
            ]));
            v
        }
        "network.interfaces" => s(vec!["ip", "-o", "addr", "show"]),
        "network.routes" => s(vec!["ip", "-o", "route", "show"]),
        "network.dns" => s(vec!["cat", "/etc/resolv.conf"]),
        "network.connectivity" => {
            let mut v = s(vec!["ping", "-c", "1", "-W", "3"]);
            v.push(network_address(args, "address")?);
            v
        }
        "network.route.add" => {
            let mut argv = s(vec!["ip", "route", "add"]);
            argv.push(network_cidr(args, "destination")?);
            argv.push("via".to_string());
            argv.push(network_address(args, "gateway")?);
            if let Some(device) = args.get("device").and_then(Value::as_str) {
                if !INTERFACE_RE.is_match(device) {
                    return Err(OperationError("device must be a bounded interface name"));
                }
                argv.extend(s(vec!["dev", device]));
            }
            argv
        }
        "network.route.show" => {
            let mut v = s(vec!["ip", "-o", "route", "show"]);
            v.push(network_cidr(args, "destination")?);
            v
        }
        "network.route.del" => {
            let mut v = s(vec!["ip", "route", "del"]);
            v.push(network_cidr(args, "destination")?);
            v
        }
        _ => return Err(OperationError("infrastructure operation is not registered")),
    })
}

fn normalize_operation(
    id: &str,
    provider: &str,
    arguments: Option<&Value>,
) -> Result<(&'static OperationDefinition, Value, String), OperationError> {
    let definition = operation_definition(id)?;
    if provider != definition.provider {
        return Err(OperationError(
            "operation is not supported by this target provider",
        ));
    }
    let values = arguments.cloned().unwrap_or_else(|| json!({}));
    let Some(obj) = values.as_object() else {
        return Err(OperationError("operation arguments must be an object"));
    };
    if obj
        .keys()
        .any(|k| !definition.argument_names.contains(&k.as_str()))
    {
        return Err(OperationError("operation contains an undeclared argument"));
    }
    build_argv(definition, &values)?;
    let resource_key = match definition.resource_argument {
        Some(arg) => {
            let scope = values.get(arg).cloned().unwrap_or(Value::Null);
            if id.starts_with("docker.container.") {
                format!(
                    "container/{}",
                    container_id(&json!({"container_id": scope}))?
                )
            } else if id.starts_with("docker.image.") {
                format!("image/{}", image_ref(&json!({"image": scope}))?)
            } else if id.starts_with("docker.network.") {
                format!(
                    "network/{}",
                    resource_name(&json!({"network": scope}), "network")?
                )
            } else if id.starts_with("docker.volume.") {
                format!(
                    "volume/{}",
                    resource_name(&json!({"volume": scope}), "volume")?
                )
            } else if id.starts_with("linux.service.") {
                format!("linux/service/{}", linux_unit(&json!({"unit": scope}))?)
            } else {
                format!(
                    "{}/{}",
                    provider,
                    scope
                        .as_str()
                        .ok_or(OperationError("resource argument required"))?
                )
            }
        }
        None => format!("{provider}/*"),
    };
    let mut normalized = serde_json::Map::new();
    for key in definition.argument_names {
        if let Some(value) = obj.get(*key) {
            normalized.insert((*key).to_string(), value.clone());
        }
    }
    if id == "docker.container.logs" {
        normalized.entry("tail".to_string()).or_insert(json!(100));
    }
    Ok((definition, Value::Object(normalized), resource_key))
}

#[allow(dead_code)]
fn operation_catalog(
    provider: Option<&str>,
) -> Result<Vec<&'static OperationDefinition>, OperationError> {
    if let Some(provider) = provider {
        if !matches!(provider, "docker" | "compose" | "linux" | "network") {
            return Err(OperationError("provider is invalid"));
        }
        return Ok(DEFINITIONS
            .iter()
            .filter(|d| d.provider == provider)
            .collect());
    }
    Ok(DEFINITIONS.iter().collect())
}

// ---------------------------------------------------------------------------
// Infrastructure target registry (src/mcp_lab/infrastructure_state.py).
// ---------------------------------------------------------------------------

#[derive(Serialize)]
pub struct TargetInfo {
    id: String,
    name: String,
    provider: String,
    endpoint: String,
    host_key_sha256: Option<String>,
    privilege_level: String,
    enabled: bool,
    capabilities: Vec<String>,
    allowed_operations: Vec<String>,
    rootful_accepted: bool,
    created_at: String,
    updated_at: String,
}

fn target_from_row(row: &Row<'_>) -> rusqlite::Result<TargetInfo> {
    let bad = || {
        rusqlite::Error::FromSqlConversionFailure(
            9,
            rusqlite::types::Type::Text,
            "stored target operation metadata is invalid".into(),
        )
    };
    let capabilities: Vec<String> =
        serde_json::from_str(row.get::<_, String>(9)?.as_str()).map_err(|_| bad())?;
    let allowed: Vec<String> =
        serde_json::from_str(row.get::<_, String>(10)?.as_str()).map_err(|_| bad())?;
    Ok(TargetInfo {
        id: row.get(0)?,
        name: row.get(1)?,
        provider: row.get(2)?,
        endpoint: row.get(3)?,
        host_key_sha256: row.get(4)?,
        privilege_level: row.get(5)?,
        enabled: row.get(6)?,
        capabilities,
        allowed_operations: allowed,
        rootful_accepted: row.get(7)?,
        created_at: row.get(8)?,
        updated_at: row.get(11)?,
    })
}

const TARGET_SELECT: &str = "SELECT id, name, provider, endpoint, host_key_sha256, privilege_level, enabled, rootful_accepted, created_at, capabilities_json, allowed_operations_json, updated_at FROM infrastructure_targets";

pub(super) fn list_targets(
    db: &Connection,
    include_disabled: bool,
) -> Result<Vec<TargetInfo>, Failure> {
    let sql = format!(
        "{TARGET_SELECT}{} ORDER BY name_key LIMIT ?1",
        if include_disabled {
            ""
        } else {
            " WHERE enabled = 1"
        }
    );
    crate::inventory::read_rows(db, &sql, |row| Ok(target_from_row(row)?))
}

fn get_target(db: &Connection, id: &str) -> Result<Option<TargetInfo>, Failure> {
    db.query_row(
        &format!("{TARGET_SELECT} WHERE id = ?1"),
        [id],
        target_from_row,
    )
    .optional()
    .map_err(Into::into)
}

#[allow(dead_code)]
fn get_credential_ref(db: &Connection, id: &str) -> Result<Option<String>, Failure> {
    db.query_row(
        "SELECT credential_ref FROM infrastructure_targets WHERE id = ?1",
        [id],
        |r| r.get::<_, Option<String>>(0),
    )
    .optional()
    .map_err(Into::into)
    .map(|o| o.flatten())
}

pub(super) fn infrastructure_targets(include_disabled: bool) -> Result<Payload, Failure> {
    let dir = std::env::var_os("MCP_LAB_SPIKE_DIR").ok_or("MCP_LAB_SPIKE_DIR is required")?;
    let db = crate::fixture::Fixture::open(Path::new(&dir), false)?.database()?;
    Payload::rows(list_targets(&db, include_disabled)?)
}

/// Live read-only variant: list targets from an already-open live registry.
pub(super) fn infrastructure_targets_live(
    db: &Connection,
    include_disabled: bool,
) -> Result<Payload, Failure> {
    Payload::rows(list_targets(db, include_disabled)?)
}

// ---------------------------------------------------------------------------
// Control plane (src/mcp_lab/infrastructure_control.py).
// ---------------------------------------------------------------------------

#[derive(Serialize)]
pub struct PolicyInfo {
    target_id: Option<String>,
    operation_id: String,
    provider: Option<String>,
    risk: Option<String>,
    allowed: bool,
    requires_confirmation: bool,
    reasons: Vec<String>,
}

#[derive(Serialize)]
pub struct PlanInfo {
    id: String,
    target_id: String,
    operation_id: String,
    risk: String,
    status: String,
    resource_key: String,
    expires_at: String,
    reused: bool,
    requires_confirmation: bool,
    confirmation_token: Option<String>,
}

#[derive(Serialize)]
pub struct ExecutionInfo {
    plan_id: String,
    run_id: Option<String>,
    attempt: i64,
    status: String,
    reused: bool,
    result: Option<Value>,
    error_code: Option<String>,
}

#[derive(Serialize)]
pub struct ReconciliationInfo {
    plan_id: String,
    run_id: String,
    attempt: i64,
    operation_id: String,
    risk: String,
    effect_observed: Option<bool>,
    run_status: String,
    plan_status: String,
}

fn now_utc() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs();
    let (y, mo, d, h, mi, s) = civil_from_unix(secs as i64);
    format!("{y:04}-{mo:02}-{d:02}T{h:02}:{mi:02}:{s:02}+00:00")
}

fn civil_from_unix(secs: i64) -> (i64, u32, u32, u32, u32, u32) {
    let z = secs.div_euclid(86400) + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    let y = if m <= 2 { y + 1 } else { y };
    let sod = secs.rem_euclid(86400);
    (
        y,
        m,
        d,
        (sod / 3600) as u32,
        ((sod % 3600) / 60) as u32,
        (sod % 60) as u32,
    )
}

fn expires_at(ttl: i64) -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs() as i64
        + ttl;
    let (y, mo, d, h, mi, s) = civil_from_unix(secs);
    format!("{y:04}-{mo:02}-{d:02}T{h:02}:{mi:02}:{s:02}+00:00")
}

fn sha256_hex(text: &str) -> String {
    crate::lower_hex(&Sha256::digest(text.as_bytes()))
}

fn canonical_json(value: &Value) -> String {
    // Serialize sorted keys directly into one bounded writer instead of
    // deep-cloning the Value and re-sorting it. Matches Python's
    // ensure_ascii=False, sort_keys=True, compact digest contract.
    let mut out = String::with_capacity(128);
    write_canonical_json(value, &mut out);
    out
}

fn write_canonical_json(value: &Value, out: &mut String) {
    match value {
        Value::Object(map) => {
            out.push('{');
            let mut sorted: Vec<(&String, &Value)> = map.iter().collect();
            sorted.sort_by_key(|(key, _)| key.as_str());
            for (index, (key, value)) in sorted.iter().enumerate() {
                if index > 0 {
                    out.push(',');
                }
                out.push_str(&serde_json::to_string(key).unwrap());
                out.push(':');
                write_canonical_json(value, out);
            }
            out.push('}');
        }
        Value::Array(items) => {
            out.push('[');
            for (index, item) in items.iter().enumerate() {
                if index > 0 {
                    out.push(',');
                }
                write_canonical_json(item, out);
            }
            out.push(']');
        }
        other => out.push_str(&serde_json::to_string(other).unwrap()),
    }
}

fn event(
    tx: &Connection,
    plan_id: &str,
    run_id: Option<&str>,
    channel: &str,
    event_type: &str,
    details: &Value,
) -> Result<(), Failure> {
    let actor = if channel == "cli" {
        "local-operator"
    } else {
        "mcp-client"
    };
    tx.execute(
        "INSERT INTO infrastructure_events (plan_id, run_id, actor, channel, event_type, details_json, recorded_at) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
        params![plan_id, run_id, actor, channel, event_type, canonical_json(details), now_utc()],
    )?;
    Ok(())
}

fn plan_from_row(row: &Row<'_>, reused: bool, token: Option<String>) -> rusqlite::Result<PlanInfo> {
    let risk: String = row.get(3)?;
    let requires = matches!(risk.as_str(), "destructive" | "critical");
    Ok(PlanInfo {
        id: row.get(0)?,
        target_id: row.get(1)?,
        operation_id: row.get(2)?,
        risk,
        status: row.get(4)?,
        resource_key: row.get(5)?,
        expires_at: row.get(6)?,
        reused,
        requires_confirmation: requires,
        confirmation_token: token,
    })
}

const PLAN_SELECT: &str = "SELECT id, target_id, operation_id, risk, status, resource_key, expires_at FROM infrastructure_plans";

fn policy_for(
    target: Option<&TargetInfo>,
    definition: Option<&OperationDefinition>,
    operation_id: &str,
    arguments: Option<&Value>,
) -> PolicyInfo {
    let mut reasons = Vec::new();
    let (target_id_out, provider, risk) = match (target, definition) {
        (None, _) => {
            reasons.push("target_not_registered".into());
            (None, None, None)
        }
        (Some(t), None) => {
            reasons.push("operation_not_registered".into());
            (Some(t.id.clone()), None, None)
        }
        (Some(t), Some(def)) => {
            if t.provider != def.provider {
                reasons.push("provider_mismatch".into());
            } else {
                match normalize_operation(operation_id, &t.provider, arguments) {
                    Err(_) => reasons.push("invalid_arguments".into()),
                    Ok(_) => {
                        if !t.allowed_operations.iter().any(|o| o == operation_id) {
                            reasons.push("operation_not_granted".into());
                        } else if t.provider == "docker"
                            && t.privilege_level == "host-admin-equivalent"
                            && def.risk != "read-only"
                            && !t.rootful_accepted
                        {
                            reasons.push("rootful_privilege_not_accepted".into());
                        }
                    }
                }
            }
            (
                Some(t.id.clone()),
                Some(def.provider.to_string()),
                Some(def.risk.to_string()),
            )
        }
    };
    let allowed = reasons.is_empty();
    let mut requires_confirmation = false;
    if allowed
        && definition.is_some()
        && matches!(definition.unwrap().risk, "destructive" | "critical")
    {
        requires_confirmation = true;
        reasons.push("confirmation_required".into());
    }
    if allowed && definition.is_some() && definition.unwrap().risk == "critical" {
        reasons.push("recovery_plan_required".into());
    }
    PolicyInfo {
        target_id: target_id_out,
        operation_id: operation_id.to_string(),
        provider,
        risk,
        allowed,
        requires_confirmation,
        reasons,
    }
}

pub(super) fn infrastructure_policy(
    target_id: &str,
    operation_id: &str,
    arguments: Option<&Value>,
) -> Result<Payload, Failure> {
    let db = fixture_db()?;
    let target = get_target(&db, target_id).ok().flatten();
    let definition = operation_definition(operation_id).ok();
    Payload::object(policy_for(
        target.as_ref(),
        definition,
        operation_id,
        arguments,
    ))
}

/// Live read-only variant: evaluate policy against an already-open live
/// registry's infrastructure targets.
pub(super) fn infrastructure_policy_live(
    db: &Connection,
    target_id: &str,
    operation_id: &str,
    arguments: Option<&Value>,
) -> Result<Payload, Failure> {
    let target = get_target(db, target_id).ok().flatten();
    let definition = operation_definition(operation_id).ok();
    Payload::object(policy_for(
        target.as_ref(),
        definition,
        operation_id,
        arguments,
    ))
}

fn fixture_db() -> Result<Connection, Failure> {
    let dir = std::env::var_os("MCP_LAB_SPIKE_DIR").ok_or("MCP_LAB_SPIKE_DIR is required")?;
    crate::fixture::Fixture::open(Path::new(&dir), false)?.database()
}

#[derive(Deserialize)]
pub(super) struct PlanRequest {
    target_id: String,
    operation_id: String,
    idempotency_key: String,
    #[serde(default)]
    arguments: Option<Value>,
    #[serde(default = "default_ttl")]
    ttl_seconds: i64,
}

fn default_ttl() -> i64 {
    300
}

pub(super) fn infrastructure_plan(request: &PlanRequest) -> Result<Payload, Failure> {
    infrastructure_plan_in(fixture_db()?, request)
}
pub(super) fn infrastructure_plan_in(
    db: Connection,
    request: &PlanRequest,
) -> Result<Payload, Failure> {
    if !IDEMPOTENCY_KEY_RE.is_match(&request.idempotency_key) {
        return Err(OperationError("idempotency_key must contain 8-128 safe characters").into());
    }
    if !(30..=900).contains(&request.ttl_seconds) {
        return Err(
            OperationError("plan lifetime must be an integer from 30 through 900 seconds").into(),
        );
    }
    let target = get_target(&db, &request.target_id)?
        .ok_or(TargetError("infrastructure target is unknown or disabled"))?;
    if !target.enabled {
        return Err(TargetError("infrastructure target is unknown or disabled").into());
    }
    let (definition, normalized, resource_key) = normalize_operation(
        &request.operation_id,
        &target.provider,
        request.arguments.as_ref(),
    )?;
    if !target
        .allowed_operations
        .iter()
        .any(|o| o == &request.operation_id)
    {
        return Err(OperationError("operation is not granted to this target").into());
    }
    if target.provider == "docker"
        && target.privilege_level == "host-admin-equivalent"
        && definition.risk != "read-only"
        && !target.rootful_accepted
    {
        return Err(OperationError(
            "state-changing operation lacks rootful Docker privilege acceptance",
        )
        .into());
    }
    let encoded = canonical_json(&normalized);
    let arguments_sha256 = sha256_hex(&encoded);
    let plan_id = uuid::Uuid::new_v4().to_string();
    let requires_confirmation = matches!(definition.risk, "destructive" | "critical");
    let token = if requires_confirmation {
        let mut bytes = [0u8; 32];
        getrandom::fill(&mut bytes)
            .map_err(|_| Failure::from("confirmation token generation failed"))?;
        Some(bytes.iter().map(|b| format!("{b:02x}")).collect::<String>())
    } else {
        None
    };
    let confirmation_sha256 = token.as_deref().map(sha256_hex);
    let status = if requires_confirmation {
        "planned"
    } else {
        "confirmed"
    };
    let now = now_utc();
    let expires = expires_at(request.ttl_seconds);
    db.execute("BEGIN IMMEDIATE", [])?;
    let current: Option<(bool, String, String, String, bool)> = db.query_row(
        "SELECT enabled, provider, privilege_level, allowed_operations_json, rootful_accepted FROM infrastructure_targets WHERE id = ?1",
        [&target.id], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?))).optional()?;
    let Some(current) = current.filter(|c| c.0) else {
        db.execute("ROLLBACK", [])?;
        return Err(TargetError("infrastructure target is unknown or disabled").into());
    };
    if current.1 != target.provider {
        db.execute("ROLLBACK", [])?;
        return Err(TargetError("target provider changed; reload target before planning").into());
    }
    let grants: Vec<String> = serde_json::from_str(&current.3)
        .map_err(|_| TargetError("stored target permissions are invalid"))?;
    if !grants.iter().any(|g| g == &request.operation_id) {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("operation grant changed; reload target permissions").into());
    }
    if current.1 == "docker"
        && current.2 == "host-admin-equivalent"
        && definition.risk != "read-only"
        && !current.4
    {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError(
            "rootful Docker privilege acceptance changed; reload target policy",
        )
        .into());
    }
    let existing: Option<(String, String)> = db.query_row(
        "SELECT operation_id, arguments_sha256 FROM infrastructure_plans WHERE target_id = ?1 AND idempotency_key = ?2",
        params![&target.id, &request.idempotency_key], |r| Ok((r.get(0)?, r.get(1)?))).optional()?;
    if let Some(existing) = existing {
        if existing.0 != request.operation_id || existing.1 != arguments_sha256 {
            db.execute("ROLLBACK", [])?;
            return Err(OperationError(
                "idempotency key was already used for a different operation",
            )
            .into());
        }
        let row = db.query_row(&format!("{PLAN_SELECT} WHERE id = (SELECT id FROM infrastructure_plans WHERE target_id = ?1 AND idempotency_key = ?2)"), params![&target.id, &request.idempotency_key], |r| plan_from_row(r, true, None))?;
        db.execute("COMMIT", [])?;
        return Payload::object(row);
    }
    db.execute(
        "INSERT INTO infrastructure_plans (id, target_id, operation_id, arguments_json, arguments_sha256, risk, status, confirmation_sha256, idempotency_key, recovery_json, expires_at, created_at, updated_at, resource_key) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, NULL, ?10, ?11, ?11, ?12)",
        params![&plan_id, &target.id, definition.id, encoded, arguments_sha256, definition.risk, status, confirmation_sha256, &request.idempotency_key, expires, now, resource_key],
    )?;
    event(
        &db,
        &plan_id,
        None,
        "mcp",
        "planned",
        &json!({"arguments_sha256": arguments_sha256, "operation_id": definition.id, "resource_key": resource_key, "risk": definition.risk}),
    )?;
    if status == "confirmed" {
        event(
            &db,
            &plan_id,
            None,
            "mcp",
            "intent_confirmed",
            &json!({"operation_id": definition.id, "risk": definition.risk}),
        )?;
    }
    let row = db.query_row(&format!("{PLAN_SELECT} WHERE id = ?1"), [&plan_id], |r| {
        plan_from_row(r, false, token.clone())
    })?;
    db.execute("COMMIT", [])?;
    Payload::object(row)
}

#[derive(Deserialize)]
pub(super) struct ConfirmRequest {
    plan_id: String,
    confirmation_token: String,
}

pub(super) fn infrastructure_confirm(request: &ConfirmRequest) -> Result<Payload, Failure> {
    infrastructure_confirm_in(fixture_db()?, request)
}
pub(super) fn infrastructure_confirm_in(
    db: Connection,
    request: &ConfirmRequest,
) -> Result<Payload, Failure> {
    if request.plan_id.trim().is_empty() {
        return Err(OperationError("plan_id is required").into());
    }
    if !CONFIRMATION_TOKEN_RE.is_match(&request.confirmation_token) {
        return Err(OperationError("confirmation token is invalid").into());
    }
    let digest = sha256_hex(&request.confirmation_token);
    db.execute("BEGIN IMMEDIATE", [])?;
    let row: Option<Value> = db.query_row("SELECT id, target_id, operation_id, risk, status, resource_key, expires_at, confirmation_sha256 FROM infrastructure_plans WHERE id = ?1", [&request.plan_id], |r| -> rusqlite::Result<Value> { Ok(json!({"id": r.get::<_,String>(0)?, "target_id": r.get::<_,String>(1)?, "operation_id": r.get::<_,String>(2)?, "risk": r.get::<_,String>(3)?, "status": r.get::<_,String>(4)?, "expires_at": r.get::<_,String>(6)?, "confirmation_sha256": r.get::<_,Option<String>>(7)?})) }).optional()?;
    let Some(row) = row else {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("operation plan is not registered").into());
    };
    if row["status"] != "planned"
        || !matches!(row["risk"].as_str(), Some("destructive") | Some("critical"))
    {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("operation plan is not awaiting confirmation").into());
    }
    let target: Option<(bool, String, String, String, bool)> = db.query_row("SELECT enabled, provider, privilege_level, allowed_operations_json, rootful_accepted FROM infrastructure_targets WHERE id = ?1", [row["target_id"].as_str().unwrap()], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?))).optional()?;
    let Some(target) = target.filter(|t| t.0) else {
        db.execute("ROLLBACK", [])?;
        return Err(TargetError("operation target is unknown or disabled").into());
    };
    let def = operation_definition(row["operation_id"].as_str().unwrap())?;
    if target.1 != def.provider {
        db.execute("ROLLBACK", [])?;
        return Err(TargetError("operation target provider changed").into());
    }
    let grants: Vec<String> = serde_json::from_str(&target.3)
        .map_err(|_| TargetError("stored target permissions are invalid"))?;
    if !grants
        .iter()
        .any(|g| g == row["operation_id"].as_str().unwrap())
    {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("operation permission was revoked after planning").into());
    }
    if target.1 == "docker" && target.2 == "host-admin-equivalent" && !target.4 {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("rootful Docker privilege acceptance was revoked").into());
    }
    let now = now_utc();
    if row["expires_at"].as_str().unwrap() <= now.as_str() {
        db.execute(
            "UPDATE infrastructure_plans SET status = 'expired', updated_at = ?1 WHERE id = ?2",
            params![now, &request.plan_id],
        )?;
        event(
            &db,
            &request.plan_id,
            None,
            "mcp",
            "expired",
            &json!({"reason": "confirmation_expired"}),
        )?;
        db.execute("COMMIT", [])?;
        return Err(OperationError("operation plan has expired").into());
    }
    let expected = row["confirmation_sha256"].as_str().unwrap_or("");
    if !constant_time_eq(expected, &digest) {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("confirmation token does not match this plan").into());
    }
    db.execute(
        "UPDATE infrastructure_plans SET status = 'confirmed', updated_at = ?1 WHERE id = ?2",
        params![now, &request.plan_id],
    )?;
    event(
        &db,
        &request.plan_id,
        None,
        "mcp",
        "confirmation_consumed",
        &json!({"operation_id": row["operation_id"], "risk": row["risk"]}),
    )?;
    let confirmed = db.query_row(
        &format!("{PLAN_SELECT} WHERE id = ?1"),
        [&request.plan_id],
        |r| plan_from_row(r, false, None),
    )?;
    db.execute("COMMIT", [])?;
    Payload::object(confirmed)
}

fn constant_time_eq(a: &str, b: &str) -> bool {
    let a = a.as_bytes();
    let b = b.as_bytes();
    if a.len() != b.len() {
        return false;
    }
    a.iter().zip(b).fold(0u8, |acc, (x, y)| acc | (x ^ y)) == 0
}

#[derive(Deserialize)]
pub(super) struct RecoveryRequest {
    plan_id: String,
    recovery: Value,
}

pub(super) fn infrastructure_recovery(request: &RecoveryRequest) -> Result<Payload, Failure> {
    infrastructure_recovery_in(fixture_db()?, request)
}
pub(super) fn infrastructure_recovery_in(
    db: Connection,
    request: &RecoveryRequest,
) -> Result<Payload, Failure> {
    if request.plan_id.trim().is_empty() {
        return Err(OperationError("plan_id is required").into());
    }
    if !request.recovery.is_object() {
        return Err(OperationError("recovery must be an object").into());
    }
    let encoded = canonical_json(&request.recovery);
    if encoded.len() > RECOVERY_LIMIT {
        return Err(OperationError("recovery plan exceeds the 8 KiB budget").into());
    }
    db.execute("BEGIN IMMEDIATE", [])?;
    let row: Option<String> = db
        .query_row(
            "SELECT status FROM infrastructure_plans WHERE id = ?1",
            [&request.plan_id],
            |r| r.get(0),
        )
        .optional()?;
    let Some(status) = row else {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("operation plan is not registered").into());
    };
    if !matches!(status.as_str(), "planned" | "confirmed") {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("recovery can only be recorded before execution").into());
    }
    let now = now_utc();
    db.execute(
        "UPDATE infrastructure_plans SET recovery_json = ?1, updated_at = ?2 WHERE id = ?3",
        params![encoded, now, &request.plan_id],
    )?;
    let risk: String = db.query_row(
        "SELECT risk FROM infrastructure_plans WHERE id = ?1",
        [&request.plan_id],
        |r| r.get(0),
    )?;
    let op: String = db.query_row(
        "SELECT operation_id FROM infrastructure_plans WHERE id = ?1",
        [&request.plan_id],
        |r| r.get(0),
    )?;
    event(
        &db,
        &request.plan_id,
        None,
        "mcp",
        "recovery_recorded",
        &json!({"operation_id": op, "risk": risk}),
    )?;
    let updated = db.query_row(
        &format!("{PLAN_SELECT} WHERE id = ?1"),
        [&request.plan_id],
        |r| plan_from_row(r, false, None),
    )?;
    db.execute("COMMIT", [])?;
    Payload::object(updated)
}

pub(super) fn infrastructure_execute(plan_id: &str) -> Result<Payload, Failure> {
    infrastructure_execute_in(fixture_db()?, plan_id)
}
pub(super) fn infrastructure_execute_in(db: Connection, plan_id: &str) -> Result<Payload, Failure> {
    if plan_id.trim().is_empty() {
        return Err(OperationError("plan_id is required").into());
    }
    db.execute("BEGIN IMMEDIATE", [])?;
    let row: Option<Value> = db.query_row("SELECT id, target_id, operation_id, risk, status, resource_key, expires_at, arguments_json, arguments_sha256, recovery_json FROM infrastructure_plans WHERE id = ?1", [plan_id], |r| -> rusqlite::Result<Value> { Ok(json!({"id": r.get::<_,String>(0)?, "target_id": r.get::<_,String>(1)?, "operation_id": r.get::<_,String>(2)?, "risk": r.get::<_,String>(3)?, "status": r.get::<_,String>(4)?, "resource_key": r.get::<_,String>(5)?, "expires_at": r.get::<_,String>(6)?, "arguments_json": r.get::<_,String>(7)?, "arguments_sha256": r.get::<_,String>(8)?, "recovery_json": r.get::<_,Option<String>>(9)?})) }).optional()?;
    let Some(row) = row else {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("operation plan is not registered").into());
    };
    if row["status"] == "completed" {
        let run: Option<(String, i64, Option<String>)> = db.query_row("SELECT id, attempt, result_json FROM infrastructure_runs WHERE plan_id = ?1 ORDER BY attempt DESC LIMIT 1", [plan_id], |r| Ok((r.get(0)?, r.get(1)?, r.get::<_,Option<String>>(2)?))).optional()?;
        db.execute("COMMIT", [])?;
        return Payload::object(ExecutionInfo {
            plan_id: plan_id.to_string(),
            run_id: run.as_ref().map(|r| r.0.clone()),
            attempt: run.as_ref().map_or(0, |r| r.1),
            status: "completed".into(),
            reused: true,
            result: run.and_then(|r| r.2.and_then(|j| serde_json::from_str(&j).ok())),
            error_code: None,
        });
    }
    if matches!(
        row["status"].as_str(),
        Some("failed") | Some("cancelled") | Some("interrupted") | Some("expired")
    ) {
        db.execute("ROLLBACK", [])?;
        return Err(format!("operation plan is {}", row["status"].as_str().unwrap()).into());
    }
    if row["status"].as_str() == Some("running") {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("operation plan is already running").into());
    }
    let def = operation_definition(row["operation_id"].as_str().unwrap())
        .map_err(|_| OperationError("operation plan references an unregistered operation"))?;
    if sha256_hex(row["arguments_json"].as_str().unwrap())
        != row["arguments_sha256"].as_str().unwrap()
    {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("stored plan arguments no longer match their digest").into());
    }
    let target: Option<TargetInfo> = db
        .query_row(
            &format!("{TARGET_SELECT} WHERE id = ?1"),
            [row["target_id"].as_str().unwrap()],
            target_from_row,
        )
        .optional()?;
    let Some(target) = target.filter(|t| t.enabled) else {
        db.execute("ROLLBACK", [])?;
        return Err(TargetError("operation target is unknown or disabled").into());
    };
    if target.provider != def.provider {
        db.execute("ROLLBACK", [])?;
        return Err(TargetError("operation target provider changed").into());
    }
    if !target
        .allowed_operations
        .iter()
        .any(|o| o == row["operation_id"].as_str().unwrap())
    {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("operation permission was revoked after planning").into());
    }
    if target.provider == "docker"
        && target.privilege_level == "host-admin-equivalent"
        && def.risk != "read-only"
        && !target.rootful_accepted
    {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("rootful Docker privilege acceptance was revoked").into());
    }
    if row["status"] == "planned" {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("operation plan is awaiting confirmation").into());
    }
    let now = now_utc();
    if row["expires_at"].as_str().unwrap() <= now.as_str() {
        db.execute(
            "UPDATE infrastructure_plans SET status = 'expired', updated_at = ?1 WHERE id = ?2",
            params![now, plan_id],
        )?;
        event(
            &db,
            plan_id,
            None,
            "mcp",
            "expired",
            &json!({"reason": "execution_expired"}),
        )?;
        db.execute("COMMIT", [])?;
        return Err(OperationError("operation plan has expired").into());
    }
    if def.risk == "critical" && row["recovery_json"].is_null() {
        db.execute("ROLLBACK", [])?;
        return Err(OperationError("critical operation requires a recorded recovery plan").into());
    }
    let arguments: Value = serde_json::from_str(row["arguments_json"].as_str().unwrap())?;
    let attempt: i64 = db.query_row(
        "SELECT COALESCE(MAX(attempt), 0) FROM infrastructure_runs WHERE plan_id = ?1",
        [plan_id],
        |r| r.get::<_, i64>(0),
    )? + 1;
    let run_id = uuid::Uuid::new_v4().to_string();
    let lease_expires = expires_at((def.timeout_seconds as i64) + 60);
    let lease: Option<(String, String)> = db.query_row("SELECT run_id, expires_at FROM infrastructure_leases WHERE target_id = ?1 AND resource_key = ?2", params![&target.id, row["resource_key"].as_str().unwrap()], |r| Ok((r.get(0)?, r.get(1)?))).optional()?;
    if let Some(lease) = &lease
        && lease.1 > now
    {
        let active: Option<String> = db
            .query_row(
                "SELECT status FROM infrastructure_runs WHERE id = ?1",
                [&lease.0],
                |r| r.get(0),
            )
            .optional()?;
        if active.as_deref() == Some("running") {
            db.execute("ROLLBACK", [])?;
            return Err(OperationError("resource is leased by an active run").into());
        }
    }
    db.execute("INSERT INTO infrastructure_runs (id, plan_id, attempt, status, started_at, completed_at, result_json, error_code) VALUES (?1, ?2, ?3, 'running', ?4, NULL, NULL, NULL)", params![&run_id, plan_id, attempt, now])?;
    db.execute("INSERT INTO infrastructure_leases (target_id, resource_key, run_id, expires_at) VALUES (?1, ?2, ?3, ?4) ON CONFLICT (target_id, resource_key) DO UPDATE SET run_id = excluded.run_id, expires_at = excluded.expires_at", params![&target.id, row["resource_key"].as_str().unwrap(), &run_id, lease_expires])?;
    db.execute(
        "UPDATE infrastructure_plans SET status = 'running', updated_at = ?1 WHERE id = ?2",
        params![now, plan_id],
    )?;
    event(
        &db,
        plan_id,
        Some(&run_id),
        "mcp",
        "execution_started",
        &json!({"operation_id": row["operation_id"], "resource_key": row["resource_key"], "risk": row["risk"], "attempt": attempt, "arguments_sha256": row["arguments_sha256"]}),
    )?;
    db.execute("COMMIT", [])?;
    let outcome = adapter_execute(&target, def.id, &arguments);
    let (result_json, error_code) = match outcome {
        Ok(value) => {
            let json = canonical_json(&value);
            if json.len() > def.max_output_bytes + RESULT_ENVELOPE {
                (None, Some("OutputLimit".to_string()))
            } else {
                (Some(json), None)
            }
        }
        Err(err) => (None, Some(err)),
    };
    let finished = now_utc();
    let run_status = if error_code.is_none() {
        "completed"
    } else {
        "failed"
    };
    let plan_status = run_status;
    db.execute("BEGIN IMMEDIATE", [])?;
    db.execute("UPDATE infrastructure_runs SET status = ?1, completed_at = ?2, result_json = ?3, error_code = ?4 WHERE id = ?5", params![run_status, finished, result_json, error_code, &run_id])?;
    db.execute(
        "UPDATE infrastructure_plans SET status = ?1, updated_at = ?2 WHERE id = ?3",
        params![plan_status, finished, plan_id],
    )?;
    db.execute("DELETE FROM infrastructure_leases WHERE target_id = ?1 AND resource_key = ?2 AND run_id = ?3", params![&target.id, row["resource_key"].as_str().unwrap(), &run_id])?;
    let mut details = json!({"operation_id": row["operation_id"], "resource_key": row["resource_key"], "risk": row["risk"], "attempt": attempt});
    if let Some(json) = &result_json {
        details["result_sha256"] = json!(sha256_hex(json));
    } else {
        details["error_code"] = json!(error_code.clone());
        details["error"] = json!(null);
    }
    event(
        &db,
        plan_id,
        Some(&run_id),
        "mcp",
        if error_code.is_none() {
            "execution_completed"
        } else {
            "execution_failed"
        },
        &details,
    )?;
    db.execute("COMMIT", [])?;
    Payload::object(ExecutionInfo {
        plan_id: plan_id.to_string(),
        run_id: Some(run_id),
        attempt,
        status: plan_status.to_string(),
        reused: false,
        result: result_json.and_then(|j| serde_json::from_str(&j).ok()),
        error_code,
    })
}

pub(super) fn infrastructure_reconcile() -> Result<Payload, Failure> {
    infrastructure_reconcile_in(fixture_db()?)
}
pub(super) fn infrastructure_reconcile_in(db: Connection) -> Result<Payload, Failure> {
    let now = now_utc();
    db.execute("BEGIN IMMEDIATE", [])?;
    let orphans: Vec<Value> = {
        let mut query = db.prepare_cached("SELECT r.id AS run_id, r.plan_id, r.attempt, p.target_id, p.operation_id, p.risk, p.resource_key, p.arguments_json FROM infrastructure_runs r JOIN infrastructure_plans p ON p.id = r.plan_id LEFT JOIN infrastructure_leases l ON l.run_id = r.id WHERE r.status = 'running' AND (l.run_id IS NULL OR l.expires_at <= ?1)")?;
        let mut rows = query.query([&now])?;
        let mut out = Vec::new();
        while let Some(row) = rows.next()? {
            out.push(json!({"run_id": row.get::<_,String>(0)?, "plan_id": row.get::<_,String>(1)?, "attempt": row.get::<_,i64>(2)?, "target_id": row.get::<_,String>(3)?, "operation_id": row.get::<_,String>(4)?, "risk": row.get::<_,String>(5)?, "arguments_json": row.get::<_,String>(7)?}));
        }
        out
    };
    let mut records = Vec::new();
    for orphan in &orphans {
        let def = operation_definition(orphan["operation_id"].as_str().unwrap()).ok();
        let target: Option<TargetInfo> = db
            .query_row(
                &format!("{TARGET_SELECT} WHERE id = ?1"),
                [orphan["target_id"].as_str().unwrap()],
                target_from_row,
            )
            .optional()?;
        let mut effect_observed: Option<bool> = None;
        if let (Some(def), Some(target)) = (def, target.as_ref()) {
            let arguments: Value = serde_json::from_str(orphan["arguments_json"].as_str().unwrap())
                .unwrap_or_else(|_| json!({}));
            if let Ok(observation) = adapter_reconcile(target, def.id, &arguments) {
                effect_observed = observation.get("effect_observed").and_then(Value::as_bool);
            }
        }
        let observed = effect_observed == Some(true);
        let run_status = if observed {
            "reconciled"
        } else {
            "interrupted"
        };
        let plan_status = if observed { "completed" } else { "interrupted" };
        let result_json = effect_observed.map(|b| json!({"effect_observed": b}).to_string());
        db.execute("UPDATE infrastructure_runs SET status = ?1, completed_at = ?2, result_json = ?3 WHERE id = ?4", params![run_status, now, result_json, orphan["run_id"].as_str().unwrap()])?;
        db.execute(
            "UPDATE infrastructure_plans SET status = ?1, updated_at = ?2 WHERE id = ?3",
            params![plan_status, now, orphan["plan_id"].as_str().unwrap()],
        )?;
        db.execute(
            "DELETE FROM infrastructure_leases WHERE run_id = ?1 AND expires_at <= ?2",
            params![orphan["run_id"].as_str().unwrap(), now],
        )?;
        event(
            &db,
            orphan["plan_id"].as_str().unwrap(),
            Some(orphan["run_id"].as_str().unwrap()),
            "mcp",
            "reconciled",
            &json!({"operation_id": orphan["operation_id"], "risk": orphan["risk"], "attempt": orphan["attempt"], "effect_observed": effect_observed}),
        )?;
        records.push(ReconciliationInfo {
            plan_id: orphan["plan_id"].as_str().unwrap().to_string(),
            run_id: orphan["run_id"].as_str().unwrap().to_string(),
            attempt: orphan["attempt"].as_i64().unwrap(),
            operation_id: orphan["operation_id"].as_str().unwrap().to_string(),
            risk: orphan["risk"].as_str().unwrap().to_string(),
            effect_observed,
            run_status: run_status.to_string(),
            plan_status: plan_status.to_string(),
        });
    }
    db.execute("COMMIT", [])?;
    Payload::rows(records)
}

// ---------------------------------------------------------------------------
// Provider adapters (default set from src/mcp_lab/infrastructure_control.py).
// ---------------------------------------------------------------------------

fn adapter_execute(
    target: &TargetInfo,
    operation_id: &str,
    arguments: &Value,
) -> Result<Value, String> {
    match target.provider.as_str() {
        "docker" => {
            let raw = if target.endpoint == "local" {
                local_execute("docker", operation_id, arguments)
            } else {
                remote_execute(target, operation_id, arguments)
            };
            docker_parse(operation_id, &raw?)
        }
        "compose" => compose_execute(target, operation_id, arguments),
        "linux" => {
            if target.endpoint == "local" {
                linux_execute(operation_id, arguments)
            } else {
                linux_remote(target, operation_id, arguments)
            }
        }
        "network" => {
            if target.endpoint == "local" {
                network_execute(operation_id, arguments)
            } else {
                network_remote(target, operation_id, arguments)
            }
        }
        _ => Err("no provider adapter is available for this operation".into()),
    }
}

fn adapter_reconcile(
    target: &TargetInfo,
    operation_id: &str,
    arguments: &Value,
) -> Result<Value, String> {
    match target.provider.as_str() {
        "linux"
            if matches!(
                operation_id,
                "linux.service.start"
                    | "linux.service.restart"
                    | "linux.service.stop"
                    | "linux.service.enable"
                    | "linux.service.disable"
            ) =>
        {
            let unit = arguments
                .get("unit")
                .and_then(Value::as_str)
                .ok_or("reconcile requires a valid systemd unit name")?;
            let stdout = if target.endpoint == "local" {
                local_run(
                    &[
                        "systemctl",
                        "show",
                        unit,
                        "--property=ActiveState",
                        "--property=SubState",
                        "--property=UnitFileState",
                        "--no-pager",
                    ],
                    10,
                    16 * 1024,
                )?
            } else {
                remote_stdout(target, "linux.service.status", &json!({"unit": unit}))?
            };
            let state = parse_service_status(&stdout);
            let observed: Option<bool> = match operation_id {
                "linux.service.start" => Some(state.0.as_str() == "active"),
                "linux.service.restart" => {
                    if state.0.as_str() == "active" {
                        None
                    } else {
                        Some(false)
                    }
                }
                "linux.service.stop" => Some(state.0.as_str() == "inactive"),
                "linux.service.enable" => Some(state.2.as_str() == "enabled"),
                _ => Some(matches!(state.2.as_str(), "disabled" | "disabled-runtime")),
            };
            Ok(
                json!({"effect_observed": observed, "unit": unit, "active_state": state.0, "sub_state": state.1, "unit_file_state": state.2, "operation_id": operation_id}),
            )
        }
        "network" if operation_id == "network.route.add" => {
            let destination = arguments
                .get("destination")
                .and_then(Value::as_str)
                .ok_or("reconcile requires an IPv4 CIDR destination")?;
            let present = network_route_show(target, destination)
                .ok()
                .and_then(|stdout| exact_route_present(&stdout, destination));
            Ok(
                json!({"effect_observed": present, "destination": destination, "operation_id": operation_id}),
            )
        }
        _ => Ok(json!({"effect_observed": null, "operation_id": operation_id})),
    }
}

fn local_run(argv: &[&str], timeout: u64, max: usize) -> Result<String, String> {
    let mut command = std::process::Command::new(argv[0]);
    command.args(&argv[1..]).current_dir(home_dir()).env_clear();
    for (k, v) in [
        (
            "PATH",
            "/usr/bin:/bin:/usr/local/bin:/sbin:/usr/sbin".to_string(),
        ),
        ("HOME", home_dir()),
        ("LC_ALL", "C.UTF-8".to_string()),
        ("LANG", "C.UTF-8".to_string()),
    ] {
        command.env(k, v);
    }
    let out = crate::native_process::bounded(&mut command, &[], Duration::from_secs(timeout), max)
        .map_err(|_| "runner_error".to_string())?;
    if out.returncode != 0 {
        return Err(format!("failed: {}", out.stderr.trim()));
    }
    Ok(out.stdout)
}

fn local_execute(provider: &str, operation_id: &str, arguments: &Value) -> Result<Value, String> {
    let def = operation_definition(operation_id).map_err(|e| e.to_string())?;
    let argv = build_argv(def, arguments).map_err(|e| e.to_string())?;
    let mut full = vec![provider];
    full.extend(argv.iter().map(String::as_str));
    let stdout = local_run(&full, def.timeout_seconds as u64, def.max_output_bytes)?;
    Ok(json!({"operation_id": operation_id, "returncode": 0, "stdout": stdout}))
}

fn remote_execute(
    target: &TargetInfo,
    operation_id: &str,
    arguments: &Value,
) -> Result<Value, String> {
    let response = remote_run(target, operation_id, arguments)?;
    if response["ok"] != Value::Bool(true) {
        return Err(format!(
            "{} failed ({}): {}",
            operation_id, response["error_code"], response["error"]
        ));
    }
    let result = response["result"].as_object().cloned().unwrap_or_default();
    Ok(
        json!({"operation_id": operation_id, "returncode": result.get("returncode").and_then(Value::as_i64).unwrap_or(0), "stdout": result.get("stdout").and_then(Value::as_str).unwrap_or("")}),
    )
}

fn remote_stdout(
    target: &TargetInfo,
    operation_id: &str,
    arguments: &Value,
) -> Result<String, String> {
    let response = remote_run(target, operation_id, arguments)?;
    if response["returncode"].as_i64().unwrap_or(0) != 0 {
        return Err("failed on the remote host".into());
    }
    Ok(response["stdout"].as_str().unwrap_or("").to_string())
}

fn remote_run(target: &TargetInfo, operation_id: &str, arguments: &Value) -> Result<Value, String> {
    let def = operation_definition(operation_id).map_err(|e| e.to_string())?;
    let argv = build_argv(def, arguments).map_err(|e| e.to_string())?;
    let (user, host, port) =
        ssh_endpoint(target.endpoint.as_str()).ok_or("target endpoint is not an ssh endpoint")?;
    let mut command = std::process::Command::new("/usr/bin/ssh");
    command.args([
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "IdentitiesOnly=yes",
    ]);
    if let Some(port) = port {
        command.args(["-p", &port.to_string()]);
    }
    command.args(["--", &format!("{}@{}", user, host)]);
    command.args(argv);
    command
        .current_dir(std::env::current_dir().map_err(|_| "cwd".to_string())?)
        .env_clear();
    for (k, v) in [
        ("PATH", "/usr/bin:/bin:/usr/local/bin".to_string()),
        ("HOME", home_dir()),
        ("LC_ALL", "C.UTF-8".to_string()),
    ] {
        command.env(k, v);
    }
    let out = crate::native_process::bounded(
        &mut command,
        &[],
        Duration::from_secs(def.timeout_seconds as u64 + 12),
        def.max_output_bytes + 64 * 1024,
    )
    .map_err(|_| "transport_error".to_string())?;
    if out.returncode != 0 {
        return Err(format!(
            "ssh exit {}: {}",
            out.returncode,
            out.stderr.trim()
        ));
    }
    Ok(json!({"returncode": 0, "stdout": out.stdout}))
}

fn ssh_endpoint(endpoint: &str) -> Option<(String, &str, Option<u16>)> {
    let rest = endpoint.strip_prefix("ssh://")?;
    let (authority, _) = rest.split_once('/').unwrap_or((rest, ""));
    let (userinfo, hostport) = authority.split_once('@')?;
    let (host, port) = hostport
        .rsplit_once(':')
        .map_or((hostport, None), |(h, p)| (h, p.parse().ok()));
    Some((userinfo.to_string(), host, port))
}

fn docker_parse(operation_id: &str, raw: &Value) -> Result<Value, String> {
    let stdout = raw["stdout"].as_str().unwrap_or("");
    let field = |v: &str, limit: usize| {
        let c = v.trim();
        if c.len() > limit {
            return Err(format!("docker field exceeds {limit}"));
        }
        if c.chars().any(|ch| (ch as u32) < 32 && ch != '\t') {
            return Err("docker field contains a control character".into());
        }
        Ok(c.to_string())
    };
    let rows = |stdout: &str, n: usize| -> Result<Vec<Vec<String>>, String> {
        stdout
            .lines()
            .filter(|l| !l.trim().is_empty())
            .map(|l| {
                let cols: Vec<String> = l
                    .replace("\\t", "\t")
                    .split('\t')
                    .map(String::from)
                    .collect();
                if cols.len() != n {
                    return Err("unexpected column count".into());
                }
                Ok(cols)
            })
            .collect()
    };
    Ok(match operation_id {
        "docker.inventory" => {
            let cs = rows(stdout, 6)?.into_iter().take(MAX_CONTAINERS).map(|c| -> Result<Value, String> { Ok(json!({"id": c[0].trim()[..12.min(c[0].trim().len())], "image": field(&c[1], 256)?, "name": field(&c[2], 256)?, "state": field(&c[3], 64)?, "status": field(&c[4], 256)?, "ports": field(&c[5], 512)?})) }).collect::<Result<Vec<_>, _>>()?;
            json!({"containers": cs, "container_count": cs.len()})
        }
        "docker.images.list" => {
            let cs = rows(stdout, 4)?.into_iter().take(256).map(|c| -> Result<Value, String> { Ok(json!({"id": c[0].trim()[..12.min(c[0].trim().len())], "repository": field(&c[1], 256)?, "tag": field(&c[2], 128)?, "size": field(&c[3], 64)?})) }).collect::<Result<Vec<_>, _>>()?;
            json!({"images": cs, "image_count": cs.len()})
        }
        "docker.networks.list" => {
            let cs = rows(stdout, 5)?.into_iter().take(MAX_NETWORKS).map(|c| -> Result<Value, String> { Ok(json!({"id": c[0].trim()[..12.min(c[0].trim().len())], "name": field(&c[1], 128)?, "driver": field(&c[2], 64)?, "scope": field(&c[3], 32)?, "ipv6": c[4] == "true"})) }).collect::<Result<Vec<_>, _>>()?;
            json!({"networks": cs, "network_count": cs.len()})
        }
        "docker.volumes.list" => {
            let cs = rows(stdout, 3)?.into_iter().take(256).map(|c| -> Result<Value, String> { Ok(json!({"name": field(&c[0], 256)?, "driver": field(&c[1], 64)?, "scope": field(&c[2], 32)?})) }).collect::<Result<Vec<_>, _>>()?;
            json!({"volumes": cs, "volume_count": cs.len()})
        }
        "docker.container.inspect" => {
            let rows5 = rows(stdout, 5)?;
            let c = rows5.first().ok_or("docker inspect returned no record")?;
            json!({"inspect": {"id": field(&c[0], 128)?, "image": field(&c[1], 256)?, "name": field(&c[2], 256)?.trim_start_matches('/').to_string(), "state": field(&c[3], 64)?, "restart_count": field(&c[4], 16)?.parse::<i64>().map_err(|_| "bad restart count")?}})
        }
        "docker.container.stats" => {
            let rows6 = rows(stdout, 6)?;
            let c = rows6.first().ok_or("docker stats returned no record")?;
            json!({"stats": {"id": c[0].trim()[..12.min(c[0].trim().len())], "cpu_percent": field(&c[1], 32)?, "mem_usage": field(&c[2], 64)?, "mem_percent": field(&c[3], 32)?, "net_io": field(&c[4], 64)?, "block_io": field(&c[5], 64)?}})
        }
        "docker.container.logs" => {
            json!({"logs": stdout.chars().take(64 * 1024).collect::<String>()})
        }
        "docker.privilege" => {
            let rows7 = rows(stdout, 7)?;
            let c = rows7
                .first()
                .ok_or("docker info must return exactly one record")?;
            let opts: Vec<String> =
                serde_json::from_str(&c[6]).map_err(|_| "invalid security options")?;
            json!({"privilege": {"server_version": field(&c[0], 256)?, "operating_system": field(&c[1], 256)?, "architecture": field(&c[2], 256)?, "docker_root_dir": field(&c[3], 256)?, "cgroup_driver": field(&c[4], 256)?, "cgroup_version": field(&c[5], 256)?, "rootless": opts.iter().any(|o| o.split(',').next() == Some("name=rootless") || o == "rootless")}})
        }
        _ => {
            json!({"operation_id": operation_id, "ok": raw["returncode"].as_i64().unwrap_or(0) == 0})
        }
    })
}

fn compose_execute(
    target: &TargetInfo,
    operation_id: &str,
    arguments: &Value,
) -> Result<Value, String> {
    if target.endpoint != "local" {
        return Err("compose operations execute on the local Docker engine; a remote compose target is not supported".into());
    }
    let project = arguments
        .get("project")
        .and_then(Value::as_str)
        .ok_or("compose project is not registered")?;
    let def = operation_definition(operation_id).map_err(|e| e.to_string())?;
    let base = build_argv(def, arguments).map_err(|e| e.to_string())?;
    let mut argv = vec!["docker".to_string()];
    argv.extend(base.into_iter().flat_map(|a| vec!["-f".to_string(), a]));
    let stdout = local_run(
        &argv.iter().map(String::as_str).collect::<Vec<_>>(),
        def.timeout_seconds as u64,
        def.max_output_bytes,
    )?;
    Ok(match operation_id {
        "compose.config" => json!({"config": stdout, "operation_id": operation_id}),
        "compose.ps" => {
            let services = compose_ps(&stdout);
            json!({"services": services, "service_count": services.len(), "operation_id": operation_id})
        }
        _ => json!({"ok": true, "operation_id": operation_id}),
    })
}

fn compose_ps(stdout: &str) -> Vec<Value> {
    let text = stdout.trim();
    if text.is_empty() {
        return Vec::new();
    }
    let mut records: Vec<Value> = Vec::new();
    if let Ok(parsed) = serde_json::from_str::<Value>(text) {
        if parsed.is_array() {
            records = parsed.as_array().cloned().unwrap_or_default();
        } else {
            records.push(parsed);
        }
    } else {
        for line in text.lines() {
            if let Ok(v) = serde_json::from_str::<Value>(line.trim()) {
                records.push(v);
            }
        }
    }
    records.iter().map(|r| {
        let pick = |names: &[&str]| names.iter().find_map(|n| r.get(*n).and_then(Value::as_str)).unwrap_or("").chars().take(256).collect::<String>();
        json!({"service": pick(&["Service", "service"]), "name": pick(&["Name", "name"]), "state": pick(&["State", "state", "Status"]), "health": pick(&["Health", "health"])})
    }).collect()
}

fn linux_execute(operation_id: &str, arguments: &Value) -> Result<Value, String> {
    let def = operation_definition(operation_id).map_err(|e| e.to_string())?;
    let argv = build_argv(def, arguments).map_err(|e| e.to_string())?;
    let limit = arguments.get("limit").and_then(Value::as_i64).unwrap_or(
        if operation_id == "linux.modules" {
            256
        } else {
            100
        },
    );
    let stdout = local_run(
        &argv.iter().map(String::as_str).collect::<Vec<_>>(),
        def.timeout_seconds as u64,
        def.max_output_bytes,
    )?;
    Ok(linux_parse(operation_id, &stdout, limit))
}

fn linux_remote(
    target: &TargetInfo,
    operation_id: &str,
    arguments: &Value,
) -> Result<Value, String> {
    let stdout = remote_stdout(target, operation_id, arguments)?;
    let limit = arguments.get("limit").and_then(Value::as_i64).unwrap_or(
        if operation_id == "linux.modules" {
            256
        } else {
            100
        },
    );
    Ok(linux_parse(operation_id, &stdout, limit))
}

fn linux_parse(operation_id: &str, stdout: &str, limit: i64) -> Value {
    let bf = |v: &str, limit: usize| {
        v.trim()
            .chars()
            .take(limit)
            .filter(|c| (*c as u32) >= 32)
            .collect::<String>()
    };
    match operation_id {
        "linux.host" => json!({"host": {"uname": bf(stdout.trim(), 512)}}),
        "linux.modules" => {
            let mods: Vec<Value> = stdout.lines().take(limit as usize).filter_map(|l| { let f: Vec<&str> = l.split_whitespace().collect(); if f.len() < 3 || !f[1].chars().all(|c| c.is_ascii_digit()) || !f[2].chars().all(|c| c.is_ascii_digit()) { return None; } Some(json!({"name": bf(f[0], 128), "size_bytes": f[1].parse::<u64>().ok()?, "references": f[2].parse::<u64>().ok()?})) }).collect();
            json!({"modules": mods, "module_count": mods.len(), "truncated": stdout.lines().count() > limit as usize})
        }
        "linux.processes" => {
            let ps: Vec<Value> = stdout.lines().filter(|l| !l.trim().is_empty()).take(limit as usize).filter_map(|l| { let f: Vec<&str> = l.splitn(7, ' ').collect(); if f.len() < 7 { return None; } Some(json!({"pid": bf(f[0], 16), "ppid": bf(f[1], 16), "user": bf(f[2], 64), "cpu_percent": bf(f[3], 16), "mem_percent": bf(f[4], 16), "elapsed": bf(f[5], 32), "command": bf(f[6], 256)})) }).collect();
            json!({"processes": ps, "process_count": ps.len()})
        }
        "linux.services" => {
            let sv: Vec<Value> = stdout.lines().filter_map(|l| { let s = l.trim().trim_start_matches('●').trim(); if s.is_empty() || s.starts_with("UNIT") { return None; } let f: Vec<&str> = s.splitn(5, ' ').collect(); if f.len() < 4 { return None; } Some(json!({"unit": bf(f[0], 256), "load": bf(f[1], 32), "active": bf(f[2], 32), "sub_state": bf(f[3], 32), "description": bf(f.get(4).copied().unwrap_or(""), 256)})) }).take(limit as usize).collect();
            json!({"services": sv, "service_count": sv.len()})
        }
        "linux.journal" => {
            let lines: Vec<Value> = stdout
                .lines()
                .take(limit as usize)
                .filter(|l| !l.trim().is_empty())
                .map(|l| json!(bf(l, 512)))
                .collect();
            json!({"journal": lines, "entry_count": lines.len()})
        }
        "linux.filesystem" => {
            let fs: Vec<Value> = stdout.lines().skip(1).filter_map(|l| { let f: Vec<&str> = l.splitn(7, ' ').collect(); if f.len() < 7 { return None; } Some(json!({"device": bf(f[0], 256), "size": bf(f[2], 32), "used": bf(f[3], 32), "available": bf(f[4], 32), "use_percent": bf(f[5], 16), "mount": bf(f[6], 256)})) }).collect();
            json!({"filesystems": fs, "filesystem_count": fs.len()})
        }
        "linux.service.status" => {
            let s = parse_service_status(stdout);
            json!({"active_state": s.0, "sub_state": s.1, "unit_file_state": s.2})
        }
        _ => json!({"ok": true}),
    }
}

fn parse_service_status(stdout: &str) -> (String, String, String) {
    let mut active = String::new();
    let mut sub = String::new();
    let mut unit = String::new();
    for line in stdout.lines() {
        let (key, rest) = line.trim().split_once('=').unwrap_or(("", ""));
        match key {
            "ActiveState" => active = rest.chars().take(64).collect(),
            "SubState" => sub = rest.chars().take(64).collect(),
            "UnitFileState" => unit = rest.chars().take(64).collect(),
            _ => {}
        }
    }
    (active, sub, unit)
}

fn network_execute(operation_id: &str, arguments: &Value) -> Result<Value, String> {
    let def = operation_definition(operation_id).map_err(|e| e.to_string())?;
    let argv = build_argv(def, arguments).map_err(|e| e.to_string())?;
    let limit = arguments
        .get("limit")
        .and_then(Value::as_i64)
        .unwrap_or(100);
    let stdout = local_run(
        &argv.iter().map(String::as_str).collect::<Vec<_>>(),
        def.timeout_seconds as u64,
        def.max_output_bytes,
    )?;
    Ok(network_parse(operation_id, &stdout, limit))
}

fn network_remote(
    target: &TargetInfo,
    operation_id: &str,
    arguments: &Value,
) -> Result<Value, String> {
    let stdout = remote_stdout(target, operation_id, arguments)?;
    let limit = arguments
        .get("limit")
        .and_then(Value::as_i64)
        .unwrap_or(100);
    Ok(network_parse(operation_id, &stdout, limit))
}

fn network_parse(operation_id: &str, stdout: &str, limit: i64) -> Value {
    let bf = |v: &str, limit: usize| {
        v.trim()
            .chars()
            .take(limit)
            .filter(|c| (*c as u32) >= 32)
            .collect::<String>()
    };
    match operation_id {
        "network.interfaces" => {
            let ifs: Vec<Value> = stdout.lines().filter_map(|l| { let f: Vec<&str> = l.split_whitespace().collect(); if f.len() < 4 { return None; } Some(json!({"index": bf(f[0].trim_end_matches(':'), 16), "name": bf(f[1].split('@').next().unwrap(), 64), "family": bf(f[2], 16), "address": bf(f[3], 128)})) }).take(limit as usize).collect();
            json!({"interfaces": ifs, "interface_count": ifs.len()})
        }
        "network.routes" | "network.route.show" => {
            let rt: Vec<Value> = stdout
                .lines()
                .filter(|l| !l.is_empty())
                .take(limit as usize)
                .map(|l| {
                    let f: Vec<&str> = l.split_whitespace().collect();
                    let mut via = String::new();
                    let mut dev = String::new();
                    for (i, t) in f[1..].iter().enumerate() {
                        if *t == "via" && i + 1 < f.len() - 1 {
                            via = bf(f[i + 2], 128);
                        } else if *t == "dev" && i + 1 < f.len() - 1 {
                            dev = bf(f[i + 2], 64);
                        }
                    }
                    json!({"destination": bf(f[0], 128), "via": via, "device": dev})
                })
                .collect();
            json!({"routes": rt, "route_count": rt.len()})
        }
        "network.dns" => {
            let mut ns = Vec::new();
            let mut sd = Vec::new();
            for line in stdout.lines() {
                let s = line.trim();
                if s.starts_with("nameserver") && ns.len() < limit as usize {
                    if let Some(a) = s.split_whitespace().nth(1) {
                        ns.push(bf(a, 128));
                    }
                } else if s.starts_with("search") && sd.len() < limit as usize {
                    sd.extend(s.split_whitespace().skip(1).map(|p| bf(p, 128)));
                }
            }
            json!({"nameservers": ns, "search_domains": sd, "nameserver_count": ns.len()})
        }
        _ => json!({"ok": true}),
    }
}

fn network_route_show(target: &TargetInfo, destination: &str) -> Result<String, String> {
    if target.endpoint == "local" {
        local_run(&["ip", "-o", "route", "show", destination], 10, 16 * 1024)
    } else {
        remote_stdout(
            target,
            "network.route.show",
            &json!({"destination": destination}),
        )
    }
}

fn exact_route_present(stdout: &str, destination: &str) -> Option<bool> {
    for line in stdout.lines() {
        let candidate = line.split_whitespace().next()?;
        if candidate == destination {
            return Some(true);
        }
    }
    Some(false)
}

#[cfg(test)]
mod host_frame_tests {
    use super::*;
    use std::io::Cursor;

    #[test]
    fn host_alias_matches_python_unicode_word_contract() {
        for alias in ["минипк", "пк", "東京", "Étage 2", "²-node", "A_b.c-d", "x"] {
            assert_eq!(host_name(alias).unwrap(), alias);
        }
        for alias in [
            "", "_node", "-node", ".node", " node", "node ", "node\n", "node\t", "a\u{301}", "a🙂",
            "a\u{a0}b", "a/b", "a\\b",
        ] {
            assert!(host_name(alias).is_err(), "{alias:?}");
        }
        assert!(host_name(&"я".repeat(64)).is_ok());
        assert!(host_name(&"я".repeat(65)).is_err());
    }

    #[test]
    fn host_timeout_rejects_explicit_non_integer_values() {
        assert_eq!(timeout_of(&json!({})).unwrap(), 30);
        for seconds in [1, 30, 600] {
            assert_eq!(
                timeout_of(&json!({"timeout_seconds": seconds})).unwrap(),
                seconds
            );
        }
        for invalid in [
            json!(null),
            json!(true),
            json!("30"),
            json!(30.0),
            json!(0),
            json!(-1),
            json!(601),
            json!(u64::MAX),
        ] {
            assert!(timeout_of(&json!({"timeout_seconds": invalid})).is_err());
        }
    }

    #[test]
    fn gateway_devices_deduplicate_and_reject_invalid_lists() {
        let sockets = BTreeMap::from([
            ("alpha".to_owned(), "/tmp/a".to_owned()),
            ("минипк".to_owned(), "/tmp/b".to_owned()),
        ]);
        assert_eq!(
            gateway_device_names(
                &sockets,
                &json!({"ok":true,"targets":["alpha","beta","beta","минипк"]})
            )
            .unwrap(),
            ["alpha", "beta", "минипк"]
        );
        for invalid in [
            json!({"ok":false,"targets":[]}),
            json!({"ok":true,"targets":null}),
            json!({"ok":true,"targets":["valid",42]}),
            json!({"ok":true,"targets":["valid","_bad"]}),
        ] {
            assert!(gateway_device_names(&sockets, &invalid).is_err());
        }
        assert_eq!(sorted(&sockets), ["alpha", "минипк"]);
    }

    #[test]
    fn slow_host_reply_cannot_extend_deadline() {
        let (client, mut peer) = UnixStream::pair().unwrap();
        let server = std::thread::spawn(move || {
            for _ in 0..40 {
                if peer.write_all(b" ").is_err() {
                    break;
                }
                std::thread::sleep(Duration::from_millis(15));
            }
        });
        let mut stream = DeadlineStream {
            stream: client,
            deadline: Instant::now() + Duration::from_millis(120),
        };
        let error = read_host_frame(&mut stream).unwrap_err();
        assert_eq!(error.0, HOST_UNAVAILABLE.0);
        drop(stream);
        server.join().unwrap();
    }

    #[test]
    fn expired_host_deadline_rejects_ready_read_and_write() {
        let (client, mut peer) = UnixStream::pair().unwrap();
        peer.write_all(b"{\"ok\":true}\n").unwrap();
        let mut stream = DeadlineStream {
            stream: client,
            deadline: Instant::now(),
        };
        assert_eq!(
            stream.write(b"request").unwrap_err().kind(),
            io::ErrorKind::TimedOut
        );
        assert_eq!(
            stream.read(&mut [0; 32]).unwrap_err().kind(),
            io::ErrorKind::TimedOut
        );
    }

    #[test]
    fn fragmented_host_frames_bound_allocated_capacity() {
        struct Fragmented {
            remaining: usize,
            interrupted: bool,
        }
        impl Read for Fragmented {
            fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
                if !self.interrupted {
                    self.interrupted = true;
                    return Err(io::ErrorKind::Interrupted.into());
                }
                let count = self.remaining.min(out.len()).min(3001);
                out[..count].fill(b'x');
                self.remaining -= count;
                if self.remaining == 0 && count != 0 {
                    out[count - 1] = b'\n';
                }
                Ok(count)
            }
        }
        for size in [17, 8193, REPLY_LIMIT - 1, REPLY_LIMIT, REPLY_LIMIT + 1] {
            let frame = read_host_frame(Fragmented {
                remaining: size,
                interrupted: false,
            })
            .unwrap();
            assert_eq!(frame.len(), size);
            assert!(frame.ends_with(b"\n"));
            assert!(frame.capacity() <= REPLY_LIMIT + 1);
        }
        assert!(
            read_host_frame(Fragmented {
                remaining: REPLY_LIMIT + 2,
                interrupted: false
            })
            .is_err()
        );
    }

    #[test]
    fn buffered_frame_preserves_boundaries_and_errors() {
        for size in [
            0,
            1,
            8191,
            8192,
            8193,
            REPLY_LIMIT - 1,
            REPLY_LIMIT,
            REPLY_LIMIT + 1,
        ] {
            for newline in [false, true] {
                let mut input = vec![b'x'; size];
                if newline {
                    input.push(b'\n');
                    input.extend_from_slice(b"trailing");
                }
                let actual = read_host_frame(Cursor::new(&input));
                if size > REPLY_LIMIT {
                    assert_eq!(actual.unwrap_err().0, "invalid or oversized host response");
                } else {
                    let frame = actual.unwrap();
                    assert_eq!(frame.len(), size + usize::from(newline));
                    assert!(frame.capacity() <= REPLY_LIMIT + 1);
                    assert_eq!(frame.ends_with(b"\n"), newline);
                }
            }
        }
        let frame = read_host_frame(Cursor::new(b"{\"ok\":true}\nignored")).unwrap();
        assert_eq!(parse_reply(&frame).unwrap(), json!({"ok": true}));
        assert!(parse_reply(&read_host_frame(Cursor::new(b"{\"ok\":true}")).unwrap()).is_err());
    }
}

#[test]
fn host_reply_rejects_duplicate_json_fields_at_every_depth() {
    for reply in [
        "{\"ok\":false,\"ok\":true}\n",
        "{\"ok\":true,\"data\":{\"id\":1,\"id\":2}}\n",
        "{\"ok\":true,\"data\":[{\"x\":1,\"x\":2}]}\n",
        "{\"ok\":true,\"\\u006fk\":false}\n",
        "{\"ok\":true} {}\n",
    ] {
        assert_eq!(
            parse_reply(reply.as_bytes()).unwrap_err().0,
            "invalid host response"
        );
    }
    let valid = "{\"ok\":true,\"data\":[{\"id\":1},{\"id\":2}],\"text\":\"Привет\"}\n";
    assert_eq!(
        parse_reply(valid.as_bytes()).unwrap(),
        serde_json::from_str::<Value>(valid).unwrap()
    );
}

#[cfg(test)]
mod canonical_json_tests {
    use super::*;

    #[test]
    fn infrastructure_canonical_json_sorts_recursively() {
        let a: Value =
            serde_json::from_str(r#"{"z":[{"β":2,"a":1},3],"a":{"y":true,"x":null}}"#).unwrap();
        let b: Value =
            serde_json::from_str(r#"{"a":{"x":null,"y":true},"z":[{"a":1,"β":2},3]}"#).unwrap();
        let expected = r#"{"a":{"x":null,"y":true},"z":[{"a":1,"β":2},3]}"#;
        assert_eq!(canonical_json(&a), expected);
        assert_eq!(canonical_json(&a), canonical_json(&b));
        assert_eq!(
            sha256_hex(&canonical_json(&a)),
            sha256_hex(&canonical_json(&b))
        );
        assert_eq!(
            sha256_hex(expected),
            "10ce1010eb866d813c4d2cf1e0cc242b4e6bf3c44511ac3ffb70e7cbe46c8ffd"
        );
        assert_eq!(a.as_object().unwrap().keys().next().unwrap(), "z");
    }
}

#[cfg(test)]
mod sudo_consent_tests {
    use super::*;

    #[test]
    fn caller_supplied_approval_fields_never_authorize_host_sudo() {
        let request: SudoRequest = serde_json::from_value(json!({
            "target": "mini-pc",
            "program": "systemctl",
            "args": ["restart", "example.service"],
            "command": {"argv": ["systemctl", "restart", "example.service"]},
            "consent": {"approved": true}
        }))
        .unwrap();
        let error = host_sudo(&request).err().unwrap();
        assert_eq!(
            error.to_string(),
            "host sudo requires trusted interactive approval; unavailable in Rust Core"
        );
    }
}
// ---------------------------------------------------------------------------
// Target registration (src/mcp_lab/infrastructure_state.py register_target).
// ---------------------------------------------------------------------------

/// Read-only operation IDs a provider may grant, mirroring the trusted catalog.
fn provider_read_only_operations(provider: &str) -> &'static [&'static str] {
    match provider {
        "docker" => &[
            "docker.inventory",
            "docker.privilege",
            "docker.container.inspect",
            "docker.container.logs",
            "docker.container.stats",
            "docker.images.list",
            "docker.networks.list",
            "docker.volumes.list",
        ],
        "compose" => &["compose.config", "compose.ps"],
        "linux" => &[
            "linux.host",
            "linux.modules",
            "linux.processes",
            "linux.services",
            "linux.journal",
            "linux.filesystem",
            "linux.service.status",
        ],
        "network" => &[
            "network.interfaces",
            "network.routes",
            "network.dns",
            "network.connectivity",
            "network.route.show",
        ],
        _ => &[],
    }
}

fn provider_capabilities(provider: &str) -> &'static [&'static str] {
    match provider {
        "docker" => &[
            "docker.inventory",
            "docker.container.inspect",
            "docker.container.logs",
            "docker.container.stats",
            "docker.images.list",
            "docker.networks.list",
            "docker.volumes.list",
            "docker.privilege",
        ],
        "compose" => &["compose.ps", "compose.config"],
        "linux" => &[
            "linux.host",
            "linux.modules",
            "linux.processes",
            "linux.services",
            "linux.journal",
            "linux.filesystem",
            "linux.service.status",
            "linux.service.start",
            "linux.service.stop",
            "linux.service.restart",
            "linux.service.enable",
            "linux.service.disable",
        ],
        "network" => &[
            "network.interfaces",
            "network.routes",
            "network.dns",
            "network.connectivity",
            "network.route.add",
            "network.route.show",
            "network.route.del",
        ],
        _ => &[],
    }
}

fn name_key(value: &str) -> String {
    value.chars().flat_map(char::to_lowercase).collect()
}

fn validate_name(name: &str) -> Result<String, Failure> {
    let normalized = name.to_string();
    let trimmed = normalized.trim();
    let mut chars = trimmed.chars();
    let Some(first) = chars.next() else {
        return Err("target name must contain 1-64 safe characters".into());
    };
    if !first.is_alphanumeric() && first != '_' {
        return Err("target name must contain 1-64 safe characters".into());
    }
    let rest: String = chars.collect();
    if trimmed.chars().count() > 64
        || !rest
            .chars()
            .all(|c| c.is_alphanumeric() || c == '_' || c == ' ' || c == '.' || c == '-')
        || trimmed.chars().any(|c| (c as u32) < 32)
    {
        return Err("target name must contain 1-64 safe characters".into());
    }
    Ok(trimmed.to_string())
}

fn validate_endpoint(endpoint: &str) -> Result<(), Failure> {
    if endpoint.len() > 512 {
        return Err("target endpoint is invalid".into());
    }
    if endpoint == "local" {
        return Ok(());
    }
    let Some(rest) = endpoint.strip_prefix("ssh://") else {
        return Err("SSH target endpoint is invalid".into());
    };
    let (userinfo, hostport) = rest
        .split_once('@')
        .ok_or("SSH target endpoint is invalid")?;
    let (host, port) = match hostport.split_once(':') {
        Some((host, port)) => (host, Some(port)),
        None => (hostport, None),
    };
    if userinfo.is_empty()
        || !userinfo
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '.' || c == '-')
        || host.is_empty()
        || !host
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '.' || c == '-')
    {
        return Err(
            "remote targets require ssh://user@host[:port] without paths or options".into(),
        );
    }
    if let Some(port) = port {
        let Ok(port) = port.parse::<u16>() else {
            return Err("SSH port is invalid".into());
        };
        if port == 0 {
            return Err("SSH port is invalid".into());
        }
    }
    Ok(())
}

fn sha256_valid(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

fn identifier_valid(value: &str) -> bool {
    let mut chars = value.chars();
    matches!(chars.next(), Some(c) if c.is_ascii_alphanumeric())
        && value.len() <= 64
        && value
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '.' || c == '-')
}

/// Register one operator-provided read-only diagnostic target.
pub(super) fn infrastructure_register(
    name: &str,
    provider: &str,
    endpoint: &str,
    host_key_sha256: Option<&str>,
    credential_ref: Option<&str>,
    operations: &[String],
) -> Result<Payload, Failure> {
    if !matches!(provider, "docker" | "compose" | "linux" | "network") {
        return Err("provider must be docker, compose, linux or network".into());
    }
    let normalized_name = validate_name(name)?;
    validate_endpoint(endpoint)?;
    if endpoint != "local" {
        if !host_key_sha256.is_some_and(sha256_valid) {
            return Err("remote targets require a pinned host-key SHA-256".into());
        }
        if !credential_ref.is_some_and(identifier_valid) {
            return Err("remote targets require a valid credential reference".into());
        }
    } else if host_key_sha256.is_some() || credential_ref.is_some() {
        return Err("local targets cannot use SSH host keys or credentials".into());
    }
    // The CLI grants only read-only operations; validate membership and duplicates.
    let allowed = provider_read_only_operations(provider);
    let mut sorted: Vec<String> = operations.to_vec();
    sorted.sort();
    if sorted.len() != operations.len() {
        return Err("allowed operations must not contain duplicates".into());
    }
    for op in &sorted {
        if !allowed.contains(&op.as_str()) {
            return Err("allowed operation is not supported by this provider".into());
        }
    }
    let now = now_utc();
    let target_id = uuid::Uuid::new_v4().to_string();
    let mut db = register_database()?;
    let transaction = db.transaction()?;
    let existing: Option<String> = transaction
        .query_row(
            "SELECT id FROM infrastructure_targets WHERE name_key = ?1",
            [name_key(&normalized_name)],
            |r| r.get(0),
        )
        .optional()?;
    if existing.is_some() {
        return Err("target name is already registered".into());
    }
    transaction.execute(
        "INSERT INTO infrastructure_targets (
            id, name, name_key, provider, endpoint, host_key_sha256, credential_ref,
            privilege_level, enabled, capabilities_json, allowed_operations_json,
            rootful_accepted, created_at, updated_at
        ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, 1, ?9, ?10, 0, ?11, ?11)",
        params![
            target_id,
            normalized_name,
            name_key(&normalized_name),
            provider,
            endpoint,
            host_key_sha256,
            credential_ref,
            "unknown",
            serde_json::to_string(provider_capabilities(provider))?,
            serde_json::to_string(&sorted)?,
            now,
        ],
    )?;
    transaction.commit()?;
    let created = get_target(&db, &target_id)?.ok_or("registered target disappeared")?;
    Payload::object(serde_json::to_value(created)?)
}

fn register_database() -> Result<Connection, Failure> {
    let dir = std::env::var_os("MCP_LAB_SPIKE_DIR").ok_or("MCP_LAB_SPIKE_DIR is required")?;
    crate::fixture::Fixture::open(Path::new(&dir), true)?.database()
}
