//! Advisory capacity math, consuming the shared operator-approved profile policy.
use std::{collections::BTreeMap, path::Path};

use rusqlite::OptionalExtension;
use serde::{Deserialize, Serialize};
use serde_json::{Number, Value};

use crate::{
    Failure,
    fixture::{Fixture, checked_path, is_canonical_uuid},
    resource_report::ResourceReport,
    test_profiles::{self, Approved, Budget, Config, Cpu, STANDARD},
};

const MEMORY: u64 = STANDARD.memory.unwrap();
const DISK: u64 = 512 * 1024 * 1024;
const PIDS: u64 = 64;
const PAGING: &str = "capacity requires workspace_id and does not support paging";
const WORKSPACE: &str = "unknown or unavailable registered workspace";

// Python uses Fraction(str(value)), not binary f64 subtraction/division.
// Keep a finite f64's shortest decimal (or an exact bounded JSON integer)
// and compare capacity against integers without quantizing fractional CPUs.
#[derive(Clone, Copy, Debug, Default)]
struct Decimal {
    coefficient: u128,
    exponent: i16,
}

impl Decimal {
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
        // A shortest finite f64 JSON representation fits in 32 bytes.
        // Use the same formatter, but write into a stack buffer and parse
        // the mantissa directly rather than allocate two temporary strings.
        let mut buffer = [0u8; 32];
        let mut remaining = buffer.as_mut_slice();
        serde_json::to_writer(&mut remaining, &value).ok()?;
        let length = 32 - remaining.len();
        let text = std::str::from_utf8(&buffer[..length]).ok()?;
        let (mantissa, exponent) = text.split_once('e').unwrap_or((text, "0"));
        let fraction_len = mantissa.split_once('.').map_or(0, |(_, tail)| tail.len());
        let mut coefficient = 0u128;
        for byte in mantissa.bytes().filter(|byte| *byte != b'.') {
            coefficient = coefficient
                .checked_mul(10)?
                .checked_add(u128::from(byte - b'0'))?;
        }
        let mut exponent = exponent.parse::<i16>().ok()? - i16::try_from(fraction_len).ok()?;
        while coefficient != 0 && coefficient.is_multiple_of(10) {
            coefficient /= 10;
            exponent += 1;
        }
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

    fn scaled(self, slots: u64) -> Self {
        // Profile coefficients have <= 20 digits (u64 or finite f64).
        // Even a full u64 slot count fits in u128; known bounds include disk.
        Self {
            coefficient: self.coefficient * u128::from(slots),
            exponent: self.exponent,
        }
    }
}

fn digits(mut number: u128) -> impl Iterator<Item = i8> {
    std::iter::from_fn(move || {
        (number != 0).then(|| {
            let digit = (number % 10) as i8;
            number /= 10;
            digit
        })
    })
}

fn scaled_integer_digits(number: &str, scale: u64) -> impl Iterator<Item = i8> + '_ {
    let mut number = number.bytes().rev();
    let mut carry = 0u128;
    std::iter::from_fn(move || {
        if let Some(digit) = number.next() {
            carry += u128::from(digit - b'0') * u128::from(scale);
        } else if carry == 0 {
            return None;
        }
        let digit = (carry % 10) as i8;
        carry /= 10;
        Some(digit)
    })
}

fn fits_digits(
    limit: Decimal,
    consumed: Decimal,
    request_exponent: i16,
    request: impl Iterator<Item = i8>,
) -> bool {
    let start = limit.exponent.min(consumed.exponent).min(request_exponent);
    let aligned = |exponent| std::iter::repeat_n(0, (exponent - start) as usize);
    let mut limit = aligned(limit.exponent).chain(digits(limit.coefficient));
    let mut consumed = aligned(consumed.exponent).chain(digits(consumed.coefficient));
    let mut request = aligned(request_exponent).chain(request);

    // Exact decimal subtraction from least significant digit. A borrow
    // left at the end proves the request does not fit, without division,
    // quantization, or rounding large approved Python integers to f64.
    let mut borrow = 0i8;
    loop {
        match (limit.next(), consumed.next(), request.next()) {
            (None, None, None) => return borrow == 0,
            (a, b, c) => {
                borrow =
                    -(a.unwrap_or(0) - b.unwrap_or(0) - c.unwrap_or(0) - borrow).div_euclid(10);
            }
        }
    }
}

fn aligned_coefficient(value: Decimal, exponent: i16) -> Option<u128> {
    if value.coefficient == 0 || value.exponent == exponent {
        return Some(value.coefficient);
    }
    let shift = u32::try_from(i32::from(value.exponent) - i32::from(exponent)).ok()?;
    value.coefficient.checked_mul(10_u128.checked_pow(shift)?)
}

fn fits_sum(limit: Decimal, consumed: Decimal, requested: Decimal) -> bool {
    // Common integral budgets (and equal-scale fractional budgets) do not
    // need digit-by-digit subtraction. Subtract first to avoid u128 overflow.
    if limit.coefficient == 0 {
        return consumed.coefficient == 0 && requested.coefficient == 0;
    }
    if (consumed.coefficient == 0 || consumed.exponent == limit.exponent)
        && (requested.coefficient == 0 || requested.exponent == limit.exponent)
    {
        return limit
            .coefficient
            .checked_sub(consumed.coefficient)
            .is_some_and(|remaining| requested.coefficient <= remaining);
    }
    // Mixed decimal scales (for example 1 CPU minus 0.1 reserved)
    // can also use exact checked integer arithmetic when alignment fits.
    // Keep the digit path for extreme exponents and multiplication overflow.
    let scale = limit
        .exponent
        .min(consumed.exponent)
        .min(requested.exponent);
    if let (Some(limit), Some(consumed), Some(requested)) = (
        aligned_coefficient(limit, scale),
        aligned_coefficient(consumed, scale),
        aligned_coefficient(requested, scale),
    ) {
        return limit
            .checked_sub(consumed)
            .is_some_and(|left| left >= requested);
    }
    fits_digits(
        limit,
        consumed,
        requested.exponent,
        digits(requested.coefficient),
    )
}

enum Demand<'a> {
    Small(Decimal),
    Large(&'a str),
}

impl<'a> From<&'a Cpu> for Demand<'a> {
    fn from(cpu: &'a Cpu) -> Self {
        match cpu {
            Cpu::Integer(value) => Self::Small(Decimal::whole(*value)),
            Cpu::Float(value) => {
                Self::Small(Decimal::from_float(*value).expect("approved finite positive CPU"))
            }
            Cpu::LargeInteger(text) => Self::Large(text),
        }
    }
}

impl Demand<'_> {
    fn fits(&self, limit: Decimal, reserved: Decimal, slots: u64) -> bool {
        match self {
            Self::Small(cpu) => fits_sum(limit, reserved, cpu.scaled(slots)),
            Self::Large(number) => {
                // Even before scaling, a decimal with too many digits
                // cannot fit the host or Broker's finite bound.
                limit.coefficient != 0
                    && number.len() as i32
                        <= limit.coefficient.ilog10() as i32 + i32::from(limit.exponent) + 1
                    && fits_digits(limit, reserved, 0, scaled_integer_digits(number, slots))
            }
        }
    }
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
    approved: Approved,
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
    let approved = test_profiles::load(config, Some(id))?;
    Ok(Prepared {
        workspace_id: id.into(),
        approved,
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
pub(super) struct Estimate<'a> {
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

pub(super) fn profile_view<'a>(
    prepared: &'a Prepared,
    host: Option<&ResourceReport>,
    reply: Option<&Value>,
    sampled_at: Option<&'a str>,
) -> Estimate<'a> {
    let broker = broker_signal(reply);
    let unknown = ResourceReport {
        cpu_slots: None,
        memory_bytes: None,
        disk_bytes: None,
    };
    let host = host.unwrap_or(&unknown);
    let cpu = host.cpu_slots.and_then(Decimal::from_float);
    let host_unknown = cpu.is_none() || host.memory_bytes.is_none() || host.disk_bytes.is_none();
    let broker_unknown =
        broker.remaining.is_none() || broker.missing_worker_cap || broker.reserved_cpu.is_none();
    let mut unknown_sources = Vec::with_capacity(2);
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

    let ceiling = |profile: &Budget| {
        let demand = Demand::from(&profile.cpu);
        let memory = memory.map(|bytes| profile.memory.map_or(0, |need| bytes / need));
        let slots = [disk, memory, broker.remaining.as_ref().map(|b| b.slots)]
            .into_iter()
            .flatten()
            .min();
        let allows = |count| {
            cpu.is_none_or(|limit| demand.fits(limit, reserved, count))
                && broker
                    .remaining
                    .as_ref()
                    .is_none_or(|b| demand.fits(b.cpu, Decimal::default(), count))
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
        default_profile_id: prepared.approved.default_id.as_deref(),
        advisory: true,
        sampled_at,
        unknown_sources,
        standard_worker_slots: ceiling(&STANDARD),
        profile_slots: prepared
            .approved
            .profiles
            .iter()
            .map(|(id, budget)| (id.as_str(), ceiling(budget)))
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
    let profile = profile_view(&prepared, observed.as_ref(), reply.as_ref(), None);
    let broker = reply
        .as_ref()
        .and_then(crate::broker_health::public_capacity);
    Ok((
        serde_json::to_value(profile)?,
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
                            match (endpoint, capacity_payload(broker_fixture.root(), Some(pid))) {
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

#[cfg(test)]
mod decimal_tests {
    use super::*;

    #[test]
    fn from_float_preserves_shortest_decimal() {
        let zero = Decimal::from_float(0.0).unwrap();
        assert_eq!(zero.coefficient, 0);
        let half = Decimal::from_float(0.5).unwrap();
        assert_eq!(half.coefficient, 5);
        assert_eq!(half.exponent, -1);
        let big = Decimal::from_float(1234.0).unwrap();
        assert_eq!(big.coefficient, 1234);
        assert_eq!(big.exponent, 0);
    }

    #[test]
    fn stack_decimal_matches_previous_formatter_across_f64_range() {
        fn reference(value: f64) -> Option<(u128, i16)> {
            if value == 0.0 {
                return Some((0, 0));
            }
            if !value.is_finite() || value < 0.0 {
                return None;
            }
            let text = serde_json::to_string(&value).ok()?;
            let (mantissa, exponent) = text.split_once('e').unwrap_or((&text, "0"));
            let fraction_len = mantissa.split_once('.').map_or(0, |(_, tail)| tail.len());
            let digits = mantissa.replace('.', "");
            let significant = digits.trim_end_matches('0');
            let removed = digits.len() - significant.len();
            Some((
                significant.parse().ok()?,
                exponent.parse::<i16>().ok()? + i16::try_from(removed).ok()?
                    - i16::try_from(fraction_len).ok()?,
            ))
        }
        let check = |value| {
            assert_eq!(
                Decimal::from_float(value).map(|d| (d.coefficient, d.exponent)),
                reference(value),
                "{value:?}"
            );
        };
        for value in [
            0.0,
            -0.0,
            0.1,
            0.25,
            1.0,
            1024.0,
            f64::MIN_POSITIVE,
            f64::from_bits(1),
            f64::MAX,
            f64::INFINITY,
            f64::NAN,
            -1.0,
        ] {
            check(value);
        }
        // Exercise every binary exponent with boundary and mixed mantissas.
        for exponent in 0..2047u64 {
            for mantissa in [0, 1, (1 << 51) - 1, 1 << 51, (1 << 52) - 1] {
                check(f64::from_bits((exponent << 52) | mantissa));
            }
        }
        let mut bits = 1u64;
        for _ in 0..100_000 {
            bits = bits.wrapping_mul(6364136223846793005).wrapping_add(1);
            check(f64::from_bits(bits & (u64::MAX >> 1)));
        }
    }

    #[test]
    fn from_float_rejects_negative_and_infinite() {
        assert!(Decimal::from_float(-1.0).is_none());
        assert!(Decimal::from_float(f64::NAN).is_none());
        assert!(Decimal::from_float(f64::INFINITY).is_none());
    }

    #[test]
    fn fast_sum_matches_exact_digit_oracle() {
        let coefficients = [0, 1, 2, 9, 10, 99, u64::MAX as u128, u128::MAX];
        for exponent in [-324, -2, 0, 1, 308] {
            for a in coefficients {
                for b in coefficients {
                    for c in coefficients {
                        let limit = Decimal {
                            coefficient: a,
                            exponent,
                        };
                        let consumed = Decimal {
                            coefficient: b,
                            exponent,
                        };
                        let requested = Decimal {
                            coefficient: c,
                            exponent,
                        };
                        for consumed in [
                            consumed,
                            Decimal {
                                exponent: 0,
                                ..consumed
                            },
                        ] {
                            assert_eq!(
                                fits_sum(limit, consumed, requested),
                                fits_digits(limit, consumed, requested.exponent, digits(c)),
                                "{limit:?} - {consumed:?} >= {requested:?}"
                            );
                        }
                    }
                }
            }
        }
        let limit = Decimal::from_float(1.0).unwrap();
        let consumed = Decimal::from_float(0.9).unwrap();
        assert!(fits_sum(limit, consumed, Decimal::from_float(0.1).unwrap()));
        assert!(!fits_sum(
            limit,
            consumed,
            Decimal::from_float(0.2).unwrap()
        ));
    }

    #[test]
    fn mixed_scale_fast_path_matches_exact_digit_oracle() {
        let cases: Vec<Decimal> = [0, 1, 3, 10, u64::MAX as u128, u128::MAX]
            .into_iter()
            .flat_map(|coefficient| {
                [-324, -2, 0, 2, 308]
                    .into_iter()
                    .map(move |exponent| Decimal {
                        coefficient,
                        exponent,
                    })
            })
            .collect();
        for &limit in &cases {
            for &consumed in &cases {
                for &requested in &cases {
                    if limit.exponent == consumed.exponent && limit.exponent == requested.exponent {
                        continue;
                    }
                    assert_eq!(
                        fits_sum(limit, consumed, requested),
                        fits_digits(
                            limit,
                            consumed,
                            requested.exponent,
                            digits(requested.coefficient)
                        ),
                        "{limit:?} - {consumed:?} >= {requested:?}"
                    );
                }
            }
        }
        assert_eq!(aligned_coefficient(Decimal::whole(1), -1), Some(10));
        assert_eq!(aligned_coefficient(Decimal::whole(1), -324), None);
    }

    #[test]
    fn scaled_multiplies_coefficient() {
        let base = Decimal::whole(3);
        let scaled = base.scaled(4);
        assert_eq!(scaled.coefficient, 12);
        assert_eq!(scaled.exponent, 0);
    }
}
