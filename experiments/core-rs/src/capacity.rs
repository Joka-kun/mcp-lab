//! Test-only capacity estimates. No command construction, admission or MCP route.
use std::{collections::BTreeMap, path::Path};

use rusqlite::OptionalExtension;
use serde::{Deserialize, Serialize};
use serde_json::{Number, Value, value::RawValue};

use crate::{
    Failure,
    fixture::{Fixture, checked_path, is_canonical_uuid},
    resource_report::ResourceReport,
};

const MEMORY: u64 = 512 * 1024 * 1024;
const DISK: u64 = 512 * 1024 * 1024;
const PIDS: u64 = 64;
const PROFILES: &str = "MCP_LAB_TEST_PROFILES_JSON";
const DEFAULT: &str = "MCP_LAB_DEFAULT_TEST_PROFILE";
const OVERRIDES: &str = "MCP_LAB_WORKSPACE_TEST_PROFILES_JSON";
const OVERLAY: [(&str, &str); 3] = [
    ("node-test", "MCP_LAB_NODE_WORKER_IMAGE"),
    ("rust-test", "MCP_LAB_RUST_WORKER_IMAGE"),
    ("mixed-test", "MCP_LAB_MIXED_WORKER_IMAGE"),
];

const PAGING: &str = "capacity requires workspace_id and does not support paging";
const WORKSPACE: &str = "unknown or unavailable registered workspace";

pub(super) type Config = BTreeMap<String, String>;

// Python uses Fraction(str(value)), not binary f64 subtraction/division.
// Keep a finite f64's shortest decimal (or an exact bounded JSON integer)
// and compare capacity against integers without quantizing fractional CPUs.
#[derive(Clone, Copy, Debug, Default)]
struct Decimal {
    coefficient: u128,
    exponent: i16,
}

impl Decimal {
    const ONE: Self = Self {
        coefficient: 1,
        exponent: 0,
    };

    fn whole(value: u64) -> Self {
        Self {
            coefficient: u128::from(value),
            exponent: 0,
        }
    }

    fn from_float(value: f64) -> Option<Self> {
        if value == 0.0 {
            return Some(Self::default());
        }
        if !value.is_finite() || value < 0.0 {
            return None;
        }
        // The pinned JSON float formatter uses round-to-even for shortest
        // tie cases, unlike Rust's Display/scientific formatter.
        let text = serde_json::to_string(&value).ok()?;
        let (mantissa, exponent) = text.split_once('e').unwrap_or((&text, "0"));
        let fraction_len = mantissa.split_once('.').map_or(0, |(_, tail)| tail.len());
        let digits = mantissa.replace('.', "");
        let significant = digits.trim_end_matches('0');
        let removed = digits.len() - significant.len();
        let coefficient = significant.parse().ok()?;
        let exponent = exponent.parse::<i16>().ok()? + i16::try_from(removed).ok()?
            - i16::try_from(fraction_len).ok()?;
        Some(Self {
            coefficient,
            exponent,
        })
    }

    fn from_number(value: &Number) -> Option<Self> {
        if let Some(value) = value.as_u64() {
            return Some(Self::whole(value));
        }
        Self::from_float(value.as_f64()?)
    }

    fn from_operator(token: &RawValue) -> Option<Self> {
        let raw = token.get();
        if raw.contains(['.', 'e', 'E']) {
            Self::from_float(raw.parse().ok()?)
        } else {
            // Approved integer CPU budgets must fit exactly. Do not silently
            // turn an oversized JSON integer into a nearby float.
            raw.parse::<u64>().ok().map(Self::whole)
        }
    }

    fn scaled(self, slots: u64) -> Self {
        // Profile coefficients have <= 20 digits (u64 or finite f64).
        // Even a full u64 slot count fits in u128; known bounds include disk.
        Self {
            coefficient: self.coefficient * u128::from(slots),
            exponent: self.exponent,
        }
    }
}

fn fits_sum(limit: Decimal, consumed: Decimal, requested: Decimal) -> bool {
    let mut operands = [limit, consumed, requested];
    let mut position = operands
        .iter()
        .filter(|n| n.coefficient != 0)
        .map(|n| n.exponent)
        .min()
        .unwrap_or(0);
    // Exact compare by decimal subtraction from least significant digit.
    // Avoid materializing enormous Fraction quotients for subnormal profiles.
    let mut borrow = 0i8;
    while operands.iter().any(|n| n.coefficient != 0) {
        let [a, b, c] = operands.each_mut().map(|n| {
            if position < n.exponent {
                0
            } else {
                let digit = (n.coefficient % 10) as i8;
                n.coefficient /= 10;
                digit
            }
        });
        borrow = -(a - b - c - borrow).div_euclid(10);
        position += 1;
    }
    borrow == 0
}

#[derive(Clone, Copy)]
struct Budget {
    cpu: Decimal,
    // Any positive approved integer bigger than u64 exceeds an available
    // byte count in this bounded fixture. It must not be rounded down.
    memory: Option<u64>,
}

const STANDARD: Budget = Budget {
    cpu: Decimal::ONE,
    memory: Some(MEMORY),
};

fn profile_id(id: &str) -> bool {
    let simple = |byte: u8| byte.is_ascii_lowercase() || byte.is_ascii_digit();
    (1..=63).contains(&id.len())
        && id.bytes().next().is_some_and(simple)
        && id.bytes().all(|byte| simple(byte) || byte == b'-')
}

fn digest(image: &str) -> bool {
    image.strip_prefix("sha256:").is_some_and(|body| {
        body.len() == 64
            && body
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    })
}

fn approved(item: &RawValue) -> Result<Budget, &'static str> {
    let item: BTreeMap<String, &RawValue> = serde_json::from_str(item.get())
        .map_err(|_| "test profile must contain worker_image and check")?;
    if !item.contains_key("worker_image")
        || !item.contains_key("check")
        || item.keys().any(|key| {
            !matches!(
                key.as_str(),
                "worker_image" | "check" | "cpus" | "memory_bytes" | "timeout_seconds"
            )
        })
    {
        return Err("test profile must contain worker_image and check");
    }
    let memory = match item.get("memory_bytes") {
        None => STANDARD.memory,
        Some(value) => {
            let text = value.get();
            if text == "0" || !text.bytes().all(|b| b.is_ascii_digit()) {
                return Err("memory_bytes must be a positive integer");
            }
            text.parse::<u64>().ok()
        }
    };
    let cpu = match item.get("cpus") {
        None => STANDARD.cpu,
        Some(n) => Decimal::from_operator(n)
            .filter(|n| n.coefficient != 0)
            .ok_or("cpus must be a positive finite number in the fixture range")?,
    };
    if item.get("timeout_seconds").is_some_and(|timeout| {
        !timeout
            .get()
            .parse::<u64>()
            .is_ok_and(|value| (1..=3600).contains(&value))
    }) {
        return Err("timeout_seconds must be an integer in 1..3600");
    }
    let image: String =
        serde_json::from_str(item["worker_image"].get()).map_err(|_| "invalid worker image")?;
    if image.is_empty()
        || image.chars().count() > 255
        || image.trim_matches(|c: char| c.is_whitespace() || ('\x1c'..='\x1f').contains(&c))
            != image
        || image.chars().any(|c| c < ' ')
    {
        return Err("invalid worker image");
    }
    let check: Vec<String> =
        serde_json::from_str(item["check"].get()).map_err(|_| "invalid check argv")?;
    if !(1..=32).contains(&check.len())
        || check.iter().any(|value| {
            value.is_empty() || value.chars().count() > 4096 || value.chars().any(|c| c < ' ')
        })
    {
        return Err("invalid check argv");
    }
    let executable = Path::new(&check[0]);
    let shell = ["ash", "bash", "dash", "fish", "ksh", "sh", "tcsh", "zsh"];
    if !executable.is_absolute()
        || executable
            .file_name()
            .and_then(|v| v.to_str())
            .is_some_and(|v| shell.contains(&v))
    {
        return Err("choose a trusted absolute executable in the worker image");
    }
    // Never retain an executable, argv or image after checking operator policy.
    Ok(Budget { cpu, memory })
}

fn configured(
    config: &Config,
    workspace_id: &str,
) -> Result<(BTreeMap<String, Budget>, Option<String>), &'static str> {
    let raw = config
        .get(PROFILES)
        .filter(|s| !s.is_empty() && s.chars().count() <= 32_768)
        .ok_or("MCP_LAB_TEST_PROFILES_JSON must define bounded operator-approved profiles")?;
    let raw: &RawValue =
        serde_json::from_str(raw).map_err(|_| "MCP_LAB_TEST_PROFILES_JSON is not valid JSON")?;
    let configured: BTreeMap<String, &RawValue> = serde_json::from_str(raw.get())
        .map_err(|_| "MCP_LAB_TEST_PROFILES_JSON must be a non-empty profile object")?;
    if configured.is_empty() {
        return Err("MCP_LAB_TEST_PROFILES_JSON must be a non-empty profile object");
    }
    let overlay = OVERLAY.iter().any(|(_, var)| config.contains_key(*var));
    if overlay {
        if OVERLAY
            .iter()
            .any(|(_, var)| !config.get(*var).is_some_and(|img| digest(img)))
        {
            return Err("all language worker images must be sha256-pinned image IDs");
        }
        if OVERLAY.iter().any(|(id, _)| configured.contains_key(*id)) {
            return Err("language worker profiles conflict with MCP_LAB_TEST_PROFILES_JSON");
        }
    }
    let mut profiles = BTreeMap::new();
    for (id, value) in configured {
        if !profile_id(&id) {
            return Err("test profile IDs must be lowercase kebab-case");
        }
        profiles.insert(id, approved(value)?);
    }
    if overlay {
        for (id, _) in OVERLAY {
            profiles.insert(
                id.into(),
                Budget {
                    cpu: Decimal::ONE,
                    memory: Some(1024 * 1024 * 1024),
                },
            );
        }
    }
    let default = config.get(DEFAULT).filter(|id| !id.is_empty());
    if default.is_some_and(|id| !profiles.contains_key(id)) {
        return Err("MCP_LAB_DEFAULT_TEST_PROFILE must name a configured profile");
    }
    let mut default = default.cloned();
    if let Some(raw) = config.get(OVERRIDES).filter(|map| !map.is_empty()) {
        if raw.chars().count() > 32_768 {
            return Err("workspace test profile map exceeds its configuration limit");
        }
        let overrides: Value = serde_json::from_str(raw)
            .map_err(|_| "workspace test profile map must be valid JSON")?;
        let overrides = overrides
            .as_object()
            .ok_or("workspace test profile map must be an object")?;
        for (id, value) in overrides {
            if uuid::Uuid::parse_str(id).is_err() {
                return Err("workspace test profile map requires canonical workspace IDs");
            }
            if !is_canonical_uuid(id)
                || !value
                    .as_str()
                    .is_some_and(|profile| profiles.contains_key(profile))
            {
                return Err(
                    "workspace test profile map must name approved profiles by canonical workspace ID",
                );
            }
            if id == workspace_id {
                default = value.as_str().map(str::to_owned);
            }
        }
    }
    Ok((profiles, default))
}

#[derive(Deserialize)]
pub(super) struct Request {
    pub(super) workspace_id: Option<String>,
    pub(super) cursor: Option<String>,
    #[serde(default = "default_limit")]
    pub(super) limit: i64,
}

fn default_limit() -> i64 {
    20
}

pub(super) struct Prepared {
    workspace_id: String,
    profiles: BTreeMap<String, Budget>,
    default_profile_id: Option<String>,
}

pub(super) fn prepare(
    registry: &Fixture<'_>,
    checkout_root: &Fixture<'_>,
    request: &Request,
    config: &Config,
) -> Result<Prepared, Failure> {
    let id = request.workspace_id.as_deref().ok_or(PAGING)?;
    if request.cursor.is_some() || request.limit != 20 {
        return Err(PAGING.into());
    }
    if !is_canonical_uuid(id) {
        return Err(WORKSPACE.into());
    }
    // The capacity request uses canonical IDs, unlike the scoped Git
    // queue views which also accept a workspace name. No Git is inspected.
    let path: String = registry
        .database()?
        .query_row("SELECT root_path FROM workspaces WHERE id=?1", [id], |r| {
            r.get(0)
        })
        .optional()?
        .ok_or(WORKSPACE)?;
    let path = checked_path(path).map_err(|_| WORKSPACE)?;
    checkout_root
        .workspace_directory(Path::new(&path))
        .map_err(|_| WORKSPACE)?
        .ok_or(WORKSPACE)?;
    let (profiles, default_profile_id) = configured(config, id)?;
    Ok(Prepared {
        workspace_id: id.into(),
        profiles,
        default_profile_id,
    })
}

#[derive(Default)]
struct BrokerSignal {
    remaining: Option<Remaining>,
    reserved_cpu: Option<Decimal>,
    missing_worker_cap: bool,
}

struct Remaining {
    slots: u64,
    cpu: Decimal,
    memory: u64,
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(v) => *v,
        Value::Number(v) => v.as_f64() != Some(0.0),
        Value::String(v) => !v.is_empty(),
        Value::Array(v) => !v.is_empty(),
        Value::Object(v) => !v.is_empty(),
    }
}

fn broker_signal(value: Option<&Value>) -> BrokerSignal {
    let Some(value) = value.filter(|v| v["status"] == "ok" && !truthy(&v["stale"])) else {
        return BrokerSignal::default();
    };
    let available = value["available"].as_object();
    let remaining = (|| {
        let available = available?;
        let cap = match available.get("workers") {
            None | Some(Value::Null) => None,
            Some(workers) => Some(workers.as_u64()?),
        };
        let pid_slots = available.get("pids")?.as_u64()? / PIDS;
        Some(Remaining {
            slots: cap.map_or(pid_slots, |workers| workers.min(pid_slots)),
            cpu: Decimal::from_number(available.get("cpus")?.as_number()?)?,
            memory: available.get("memory_bytes")?.as_u64()?,
        })
    })();
    BrokerSignal {
        remaining,
        reserved_cpu: value["current"]["cpus"]
            .as_number()
            .and_then(Decimal::from_number),
        missing_worker_cap: available.is_none_or(|fields| !fields.contains_key("workers")),
    }
}

#[derive(Serialize)]
struct Estimate<'a> {
    workspace_id: &'a str,
    view: &'static str,
    default_profile_id: Option<&'a str>,
    advisory: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    sampled_at: Option<&'a str>,
    unknown_sources: Vec<&'static str>,
    standard_worker_slots: Option<u64>,
    profile_slots: BTreeMap<&'a str, Option<u64>>,
}

fn estimate<'a>(
    prepared: &'a Prepared,
    host: &ResourceReport,
    broker: &BrokerSignal,
    sampled_at: Option<&'a str>,
) -> Estimate<'a> {
    let cpu = host.cpu_slots.and_then(Decimal::from_float);
    let host_unknown = cpu.is_none() || host.memory_bytes.is_none() || host.disk_bytes.is_none();
    let broker_unknown =
        broker.remaining.is_none() || broker.missing_worker_cap || broker.reserved_cpu.is_none();
    let mut unknown_sources = Vec::new();
    if host_unknown {
        unknown_sources.push("host");
    }
    if broker_unknown {
        unknown_sources.push("broker");
    }
    let reserved = if broker_unknown {
        Decimal::default()
    } else {
        broker.reserved_cpu.unwrap_or_default()
    };
    let disk = host.disk_bytes.map(|disk| disk / DISK);
    let memory = [
        host.memory_bytes,
        broker.remaining.as_ref().map(|b| b.memory),
    ]
    .into_iter()
    .flatten()
    .min();

    let ceiling = |profile: Budget| {
        let memory = memory.map(|bytes| profile.memory.map_or(0, |need| bytes / need));
        let slots = [disk, memory, broker.remaining.as_ref().map(|b| b.slots)]
            .into_iter()
            .flatten()
            .min();
        let allows = |count| {
            let requested = profile.cpu.scaled(count);
            cpu.is_none_or(|limit| fits_sum(limit, reserved, requested))
                && broker
                    .remaining
                    .as_ref()
                    .is_none_or(|b| fits_sum(b.cpu, Decimal::default(), requested))
        };
        if slots == Some(0) || !allows(1) {
            return Some(0);
        }
        if host_unknown || broker_unknown {
            return None;
        }
        // Known disk bytes bound the search regardless of fractional CPU size.
        let mut upper = slots.unwrap_or(0);
        let mut lower = 1;
        while lower < upper {
            let candidate = lower + (upper - lower).div_ceil(2);
            if allows(candidate) {
                lower = candidate;
            } else {
                upper = candidate - 1;
            }
        }
        Some(lower)
    };
    Estimate {
        workspace_id: &prepared.workspace_id,
        view: "capacity",
        default_profile_id: prepared.default_profile_id.as_deref(),
        advisory: true,
        sampled_at,
        unknown_sources,
        standard_worker_slots: ceiling(STANDARD),
        profile_slots: prepared
            .profiles
            .iter()
            .map(|(id, budget)| (id.as_str(), ceiling(*budget)))
            .collect(),
    }
}

fn standard_host_slots(host: &ResourceReport) -> u64 {
    let cpu = host.cpu_slots.map_or(1, |cpu| cpu.floor() as u64);
    let memory = host.memory_bytes.map_or(1, |bytes| bytes / MEMORY);
    let disk = host.disk_bytes.map_or(1, |bytes| bytes / DISK);
    cpu.min(memory).min(disk)
}

#[derive(Serialize)]
pub(super) struct GlobalSlots {
    pub(super) worker_capacity: u64,
    pub(super) host_resource_slots: u64,
    pub(super) effective_worker_capacity: u64,
}

pub(super) fn global_slots(host: Option<&ResourceReport>, broker: Option<&Value>) -> GlobalSlots {
    let host_slots = host.map_or(1, standard_host_slots);
    let effective = broker
        .and_then(|capacity| capacity["effective_worker_slots"].as_u64())
        .map_or(host_slots, |slot| host_slots.min(slot));
    GlobalSlots {
        worker_capacity: effective,
        host_resource_slots: host_slots,
        effective_worker_capacity: effective,
    }
}

pub(super) fn profile_view(
    prepared: &Prepared,
    host: Option<&ResourceReport>,
    reply: Option<&Value>,
    sampled_at: Option<&str>,
) -> Result<Value, Failure> {
    let broker = broker_signal(reply);
    let unknown = ResourceReport {
        cpu_slots: None,
        memory_bytes: None,
        disk_bytes: None,
    };
    Ok(serde_json::to_value(estimate(
        prepared,
        host.unwrap_or(&unknown),
        &broker,
        sampled_at,
    ))?)
}

#[test]
fn cpu_comparison_keeps_decimal_boundaries_and_extreme_f64_quotients() {
    let decimal = |f| Decimal::from_float(f).unwrap();
    assert!(fits_sum(decimal(0.3), decimal(0.1), decimal(0.1).scaled(2)));
    assert!(!fits_sum(
        decimal(0.29999999999999993),
        decimal(0.1),
        decimal(0.1).scaled(2)
    ));
    assert!(fits_sum(
        decimal(f64::MAX),
        decimal(5e-324),
        decimal(5e-324).scaled(u64::MAX)
    ));
    assert!(!fits_sum(
        decimal(5e-324),
        decimal(0.0),
        decimal(5e-324).scaled(2)
    ));
    assert!(!fits_sum(decimal(0.01), decimal(0.1), decimal(0.01)));
    let tied = decimal(f64::from_bits(0x4318_0b29_f979_ca9d));
    let reserve = Decimal::whole(1_691_918_587_032_231);
    assert!(fits_sum(tied, reserve, decimal(0.1).scaled(2)));
    assert!(!fits_sum(tied, reserve, decimal(0.1).scaled(3)));
}

#[cfg(test)]
#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Endpoint {
    Real,
    Missing,
    Unconfigured,
}

#[cfg(test)]
#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
enum Sources {
    Recorded {
        host: Option<ResourceReport>,
        broker: Option<Value>,
    },
    Real {
        endpoint: Endpoint,
    },
    Refused {
        reason: String,
    },
}

#[cfg(test)]
#[derive(Deserialize)]
struct Comparison {
    profile: Value,
    global: Value,
}

#[cfg(test)]
#[derive(Deserialize)]
struct Oracle {
    name: String,
    request: Request,
    config: Config,
    sources: Sources,
    expected: Option<Comparison>,
}

#[cfg(test)]
fn evaluate(
    request: &Request,
    config: &Config,
    registry: &Fixture<'_>,
    root: &Fixture<'_>,
    probe: impl FnOnce() -> (Option<ResourceReport>, Option<Value>),
) -> Result<(Value, Value), Failure> {
    let prepared = prepare(registry, root, request, config)?;
    let (observed, reply) = probe();
    let profile = profile_view(&prepared, observed.as_ref(), reply.as_ref(), None)?;
    let broker = reply
        .as_ref()
        .and_then(crate::broker_health::public_capacity);
    Ok((
        profile,
        serde_json::to_value(global_slots(observed.as_ref(), broker.as_ref()))?,
    ))
}

#[test]
#[ignore = "check_capacity.py makes the paired Python MCP/Broker and recorded fixtures"]
fn matches_actual_queue_capacity() {
    use crate::{
        broker_health::{HealthError, capacity_payload},
        resource_report::RegistrySampler,
    };
    use rustix::process::Pid;
    use std::{env, path::PathBuf};

    let path = PathBuf::from(env::var_os("MCP_LAB_CAPACITY_FIXTURE").expect("disposable fixture"));
    let root = Fixture::open_disposable(&path, false).unwrap();
    let state = path.join("state");
    let registry = Fixture::open_disposable(&state, false).unwrap();
    let manifest = root.root().read_file("capacity.json", 192 * 1024).unwrap();
    let cases: Vec<Oracle> = serde_json::from_slice(&manifest).unwrap();
    for case in cases {
        let result = evaluate(
            &case.request,
            &case.config,
            &registry,
            &root,
            || match &case.sources {
                Sources::Recorded { host, broker } => (
                    host.as_ref().map(|value| ResourceReport {
                        cpu_slots: value.cpu_slots,
                        memory_bytes: value.memory_bytes,
                        disk_bytes: value.disk_bytes,
                    }),
                    broker.clone(),
                ),
                Sources::Real { endpoint } => {
                    let observed = RegistrySampler::open(&state).unwrap().observe();
                    let broker = match endpoint {
                        Endpoint::Unconfigured => None,
                        endpoint => {
                            let broker_root = match endpoint {
                                Endpoint::Real => PathBuf::from(
                                    env::var_os("MCP_LAB_CAPACITY_BROKER_FIXTURE").unwrap(),
                                ),
                                _ => path.join("absent-broker"),
                            };
                            let broker_fixture =
                                Fixture::open_disposable(&broker_root, false).unwrap();
                            let pid = Pid::from_raw(
                                env::var("MCP_LAB_CAPACITY_BROKER_PID")
                                    .unwrap()
                                    .parse()
                                    .unwrap(),
                            )
                            .unwrap();
                            match (endpoint, capacity_payload(&broker_fixture, Some(pid))) {
                                (Endpoint::Real, Ok(reply)) => Some(reply),
                                (Endpoint::Missing, Err(HealthError::Missing)) => None,
                                _ => {
                                    panic!(
                                        "fixture Broker transport did not match the selected proof"
                                    )
                                }
                            }
                        }
                    };
                    (Some(observed), broker)
                }
                Sources::Refused { .. } => panic!("an invalid request reached its probes"),
            },
        );
        if let Sources::Refused { reason } = &case.sources {
            assert!(
                result.unwrap_err().to_string().contains(reason),
                "{}",
                case.name
            );
        } else {
            let (profile, global) = result.unwrap_or_else(|e| panic!("{}: {e}", case.name));
            let expected = case.expected.unwrap();
            assert_eq!(
                profile.to_string(),
                expected.profile.to_string(),
                "profile {}",
                case.name
            );
            assert_eq!(global, expected.global, "global {}", case.name);
        }
    }
}
