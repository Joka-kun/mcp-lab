//! One operator policy for profile discovery and advisory capacity. Never executes it.
use std::{borrow::Cow, collections::BTreeMap, fmt, path::Path};

use serde::{
    Deserialize, Deserializer, Serialize,
    de::{self, MapAccess, SeqAccess, Visitor},
};
use serde_json::value::RawValue;

use crate::{
    Failure, Payload,
    fixture::{Fixture, is_lowercase_canonical_uuid},
};

pub(super) type Config = BTreeMap<String, String>;

const PROFILES: &str = "MCP_LAB_TEST_PROFILES_JSON";
const DEFAULT: &str = "MCP_LAB_DEFAULT_TEST_PROFILE";
const OVERRIDES: &str = "MCP_LAB_WORKSPACE_TEST_PROFILES_JSON";
const OVERLAY: [(&str, &str); 3] = [
    ("node-test", "MCP_LAB_NODE_WORKER_IMAGE"),
    ("rust-test", "MCP_LAB_RUST_WORKER_IMAGE"),
    ("mixed-test", "MCP_LAB_MIXED_WORKER_IMAGE"),
];
const LIMIT: usize = 32_768;

pub(super) enum Cpu {
    Integer(u64),
    Float(f64),
    LargeInteger(Box<str>),
}

pub(super) struct Budget {
    pub(super) cpu: Cpu,
    // Any positive approved integer bigger than u64 exceeds an available
    // byte count in this bounded fixture. It must not be rounded down.
    pub(super) memory: Option<u64>,
}

pub(super) const STANDARD: Budget = Budget {
    cpu: Cpu::Integer(1),
    memory: Some(512 * 1024 * 1024),
};

pub(super) struct Approved {
    pub(super) profiles: BTreeMap<String, Budget>,
    pub(super) default_id: Option<String>,
}

#[derive(Debug)]
pub(super) struct ProfileError {
    id: Option<String>,
    message: &'static str,
}

impl From<&'static str> for ProfileError {
    fn from(message: &'static str) -> Self {
        Self { id: None, message }
    }
}

impl fmt::Display for ProfileError {
    fn fmt(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
        // Only a validated public profile identifier may be dynamic.
        if let Some(id) = &self.id {
            write!(out, "test profile {id} ")?;
        }
        out.write_str(self.message)
    }
}

impl std::error::Error for ProfileError {}

pub(super) fn read_config(fixture: &Fixture<'_>) -> Result<Config, ProfileError> {
    fixture
        .root()
        .optional_private_file("queue-operator.json", 384 * 1024)
        .map_err(|_| ProfileError::from("invalid or unavailable closed operator fixture"))?
        .map(|data| {
            serde_json::from_slice(&data)
                .map_err(|_| ProfileError::from("invalid fixture operator configuration"))
        })
        .transpose()
        .map(Option::unwrap_or_default)
}

// JSON objects use insertion order (including the first position of a
// repeated key) when Python validates them. The discovery response sorts IDs.
struct Ordered<'a>(Vec<(String, &'a RawValue)>);

impl<'de> Deserialize<'de> for Ordered<'de> {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct Object;
        impl<'de> Visitor<'de> for Object {
            type Value = Ordered<'de>;
            fn expecting(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
                out.write_str("an operator configuration object")
            }
            fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Self::Value, M::Error> {
                let mut by_key = BTreeMap::new();
                while let Some((id, raw)) = map.next_entry::<String, &'de RawValue>()? {
                    let pos = by_key.len();
                    by_key.entry(id).or_insert((pos, raw)).1 = raw;
                }
                let mut ordered: Vec<_> = by_key.into_iter().collect();
                ordered.sort_unstable_by_key(|(_, (pos, _))| *pos);
                Ok(Ordered(
                    ordered
                        .into_iter()
                        .map(|(key, (_, raw))| (key, raw))
                        .collect(),
                ))
            }
        }
        deserializer.deserialize_map(Object)
    }
}

fn object<'a>(
    raw: &'a str,
    invalid: &'static str,
    shape: &'static str,
) -> Result<Vec<(String, &'a RawValue)>, ProfileError> {
    // Successful configurations are parsed once; only rejected inputs need
    // the second pass to distinguish invalid JSON from a non-object value.
    serde_json::from_str::<Ordered<'_>>(raw)
        .map(|ordered| ordered.0)
        .map_err(|_| {
            if serde_json::from_str::<&RawValue>(raw).is_ok() {
                shape.into()
            } else {
                invalid.into()
            }
        })
}

fn is_profile_id(id: &str) -> bool {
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

// CPython's JSON integer parser accepts up to 4300 decimal digits.
// Preserve its integer/float distinction; capacity compares exact digits.
fn positive_integer(raw: &str) -> bool {
    raw.len() <= 4300 && raw != "0" && raw.bytes().all(|b| b.is_ascii_digit())
}

// ASCII and short UTF-8 fit by byte length; oversized input cannot fit even
// at four bytes per scalar. Only the bounded middle requires decoding.
fn within_scalar_limit(value: &str, limit: usize) -> bool {
    value.len() <= limit
        || (value.len() <= limit.saturating_mul(4) && value.chars().nth(limit).is_none())
}

// Count Unicode scalar values and reject controls in one bounded pass.
fn bounded_profile_text(value: &str, limit: usize) -> bool {
    !value.is_empty()
        && value
            .chars()
            .enumerate()
            .all(|(index, ch)| index < limit && ch >= ' ')
}

// Borrow ordinary JSON strings directly; only escaped text needs decoding
// into an owned string. No command text survives profile validation.
#[derive(Deserialize)]
struct ProfileText<'a>(#[serde(borrow)] Cow<'a, str>);

// Profile discovery does not execute or retain argv. Validate a decoded
// argument at a time, retaining only the first argument's trust decision.
struct CheckArgv {
    trusted: bool,
}

impl<'de> Deserialize<'de> for CheckArgv {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct Args;
        impl<'de> Visitor<'de> for Args {
            type Value = CheckArgv;

            fn expecting(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
                out.write_str("one to 32 bounded command arguments")
            }

            fn visit_seq<S: SeqAccess<'de>>(self, mut seq: S) -> Result<CheckArgv, S::Error> {
                let first = seq
                    .next_element::<ProfileText<'de>>()?
                    .map(|value| value.0)
                    .filter(|value| bounded_profile_text(value, 4096))
                    .ok_or_else(|| de::Error::custom("invalid argv"))?;
                let executable = Path::new(first.as_ref());
                let shell = ["ash", "bash", "dash", "fish", "ksh", "sh", "tcsh", "zsh"];
                let trusted = executable.is_absolute()
                    && !executable
                        .file_name()
                        .and_then(|v| v.to_str())
                        .is_some_and(|v| shell.contains(&v));
                drop(first);
                let mut count = 1;
                while let Some(ProfileText(value)) = seq.next_element()? {
                    count += 1;
                    if count > 32 || !bounded_profile_text(&value, 4096) {
                        return Err(de::Error::custom("invalid argv"));
                    }
                }
                Ok(CheckArgv { trusted })
            }
        }
        deserializer.deserialize_seq(Args)
    }
}

fn approved(item: &RawValue) -> Result<Budget, &'static str> {
    const FIELDS: &str = "must contain only worker_image and check plus optional memory_bytes, cpus and timeout_seconds";
    let item: BTreeMap<String, &RawValue> = serde_json::from_str(item.get()).map_err(|_| FIELDS)?;
    if !item.contains_key("worker_image")
        || !item.contains_key("check")
        || item.keys().any(|key| {
            !matches!(
                key.as_str(),
                "worker_image" | "check" | "cpus" | "memory_bytes" | "timeout_seconds"
            )
        })
    {
        return Err(FIELDS);
    }
    let memory = match item.get("memory_bytes") {
        None => STANDARD.memory,
        Some(value) => {
            let text = value.get();
            if !positive_integer(text) {
                return Err("memory_bytes must be a positive integer");
            }
            text.parse::<u64>().ok()
        }
    };
    let cpu = match item.get("cpus") {
        None => STANDARD.cpu,
        Some(value) => {
            let text = value.get();
            if positive_integer(text) {
                text.parse::<u64>()
                    .map_or_else(|_| Cpu::LargeInteger(text.into()), Cpu::Integer)
            } else if text.contains(['.', 'e', 'E']) {
                let value = text
                    .parse::<f64>()
                    .ok()
                    .filter(|n| n.is_finite() && *n > 0.0)
                    .ok_or("cpus must be a positive finite number")?;
                Cpu::Float(value)
            } else {
                return Err("cpus must be a positive finite number");
            }
        }
    };
    if item.get("timeout_seconds").is_some_and(|timeout| {
        !timeout
            .get()
            .parse::<u64>()
            .is_ok_and(|value| (1..=3600).contains(&value))
    }) {
        return Err("timeout_seconds must be an integer in 1..3600");
    }
    let ProfileText(image) = serde_json::from_str(item["worker_image"].get())
        .map_err(|_| "has an invalid worker image")?;
    if !bounded_profile_text(&image, 255)
        || image.trim_matches(crate::python_text::is_whitespace) != image
    {
        return Err("has an invalid worker image");
    }
    let check: CheckArgv =
        serde_json::from_str(item["check"].get()).map_err(|_| "has an invalid check argv")?;
    if !check.trusted {
        return Err("choose a trusted absolute executable in the worker image");
    }
    // Never retain an executable, argv or image after checking operator policy.
    Ok(Budget { cpu, memory })
}

fn uuid_shaped(id: &str) -> bool {
    // Match Python's accepted wrapper/hyphen forms for error classification;
    // only is_canonical_uuid authorizes an override.
    if uuid::Uuid::parse_str(id).is_ok() {
        return true;
    }
    let bare = id.replace("urn:", "").replace("uuid:", "");
    let mut count = 0;
    for digit in bare.trim_matches(['{', '}']).bytes().filter(|c| *c != b'-') {
        count += 1;
        if count > 32 || !digit.is_ascii_hexdigit() {
            return false;
        }
    }
    count == 32
}

pub(super) fn load(config: &Config, workspace_id: Option<&str>) -> Result<Approved, ProfileError> {
    let raw = config
        .get(PROFILES)
        .filter(|s| !s.is_empty() && within_scalar_limit(s, LIMIT))
        .ok_or("MCP_LAB_TEST_PROFILES_JSON must define bounded operator-approved profiles")?;
    const PROFILE_SHAPE: &str = "MCP_LAB_TEST_PROFILES_JSON must be a non-empty profile object";
    let configured = object(
        raw,
        "MCP_LAB_TEST_PROFILES_JSON is not valid JSON",
        PROFILE_SHAPE,
    )?;
    if configured.is_empty() {
        return Err(PROFILE_SHAPE.into());
    }
    let overlay = OVERLAY.iter().any(|(_, var)| config.contains_key(*var));
    if overlay {
        if OVERLAY
            .iter()
            .any(|(_, var)| !config.get(*var).is_some_and(|img| digest(img)))
        {
            return Err("all language worker images must be sha256-pinned image IDs".into());
        }
        if configured
            .iter()
            .any(|(id, _)| OVERLAY.iter().any(|(name, _)| id == name))
        {
            return Err("language worker profiles conflict with MCP_LAB_TEST_PROFILES_JSON".into());
        }
    }
    let mut profiles = BTreeMap::new();
    for (id, value) in configured {
        if !is_profile_id(&id) {
            return Err("test profile IDs must be lowercase kebab-case".into());
        }
        match approved(value) {
            Ok(budget) => {
                profiles.insert(id, budget);
            }
            Err(message @ "choose a trusted absolute executable in the worker image") => {
                return Err(message.into());
            }
            Err(message) => {
                return Err(ProfileError {
                    id: Some(id),
                    message,
                });
            }
        }
    }
    if overlay {
        for (id, _) in OVERLAY {
            profiles.insert(
                id.into(),
                Budget {
                    cpu: STANDARD.cpu,
                    memory: Some(1024 * 1024 * 1024),
                },
            );
        }
    }
    let default = config.get(DEFAULT).filter(|id| !id.is_empty());
    if default.is_some_and(|id| !profiles.contains_key(id)) {
        return Err("MCP_LAB_DEFAULT_TEST_PROFILE must name a configured profile".into());
    }
    let mut default_id = default.cloned();
    if let Some(raw) = config.get(OVERRIDES).filter(|map| !map.is_empty()) {
        if !within_scalar_limit(raw, LIMIT) {
            return Err("workspace test profile map exceeds its configuration limit".into());
        }
        let items = object(
            raw,
            "workspace test profile map must be valid JSON",
            "workspace test profile map must be an object",
        )?;
        for (id, value) in items {
            if !uuid_shaped(&id) {
                return Err("workspace test profile map requires canonical workspace IDs".into());
            }
            let selected: Option<String> = serde_json::from_str(value.get()).ok();
            if !is_lowercase_canonical_uuid(&id)
                || !selected.as_ref().is_some_and(|v| profiles.contains_key(v))
            {
                return Err("workspace test profile map must name approved profiles by canonical workspace ID".into());
            }
            if Some(id.as_str()) == workspace_id {
                default_id = selected;
            }
        }
    }
    Ok(Approved {
        profiles,
        default_id,
    })
}

#[derive(Serialize)]
struct ProfileId {
    id: String,
    default: bool,
}

#[derive(Serialize)]
struct Discovery {
    default_profile_id: Option<String>,
    profiles: Vec<ProfileId>,
}

pub(super) fn discover(
    path: &Path,
    enabled: bool,
    args: serde_json::Map<String, serde_json::Value>,
) -> Result<Payload, Failure> {
    let workspace_id = match args.get("workspace_id") {
        None | Some(serde_json::Value::Null) => None,
        Some(serde_json::Value::String(value)) => Some(value.as_str()),
        _ => return Err(ProfileError::from("workspace_id: Input should be a valid string").into()),
    };
    if !enabled {
        return Err(ProfileError::from(
            "dev_test_profiles requires an explicitly enabled closed fixture",
        )
        .into());
    }
    let fixture = Fixture::open_disposable(path, false)
        .map_err(|_| ProfileError::from("invalid or unavailable closed operator fixture"))?;
    // The string is an opaque override key, not a path or a registry lookup.
    // No DB, resource sampling or Broker call is needed even for an unknown ID.
    discovery(&read_config(&fixture)?, workspace_id)
}

pub(super) fn discover_live(workspace_id: Option<&str>) -> Result<Payload, Failure> {
    discovery(&live_config()?, workspace_id)
}
pub(super) fn worker_profile(ws: &str, id: Option<&str>) -> Result<serde_json::Value, Failure> {
    let config = live_config()?;
    let approved = load(&config, Some(ws)).map_err(|e| e.to_string())?;
    let id = id
        .or(approved.default_id.as_deref())
        .ok_or("missing test profile")?;
    if !approved.profiles.contains_key(id) {
        return Err("unapproved profile".into());
    }
    let profiles: serde_json::Value = serde_json::from_str(&config[PROFILES])?;
    Ok(profiles[id].clone())
}
fn live_config() -> Result<Config, Failure> {
    // Read only the operator's approved profile settings, never request data
    // or a fixture file. Do not copy unrelated environment variables.
    let mut config = Config::new();
    for key in [PROFILES, DEFAULT, OVERRIDES]
        .into_iter()
        .chain(OVERLAY.map(|(_, key)| key))
    {
        match std::env::var(key) {
            Ok(value) => {
                config.insert(key.to_owned(), value);
            }
            Err(std::env::VarError::NotPresent) => {}
            Err(std::env::VarError::NotUnicode(_)) => {
                return Err("invalid operator profile configuration".into());
            }
        }
    }
    Ok(config)
}

fn discovery(config: &Config, workspace_id: Option<&str>) -> Result<Payload, Failure> {
    let Approved {
        profiles,
        default_id,
    } = load(config, workspace_id)?;
    let profiles = profiles
        .into_keys()
        .map(|id| ProfileId {
            default: default_id.as_ref() == Some(&id),
            id,
        })
        .collect();
    Payload::object(Discovery {
        default_profile_id: default_id,
        profiles,
    })
}

#[cfg(test)]
mod helper_tests {
    use super::*;

    #[test]
    fn object_preserves_order_duplicates_and_error_classification() {
        let parsed = object(
            r#"{"z":1,"a":2,"z":3,"\u0062":123456789012345678901234567890}"#,
            "invalid",
            "shape",
        )
        .unwrap();
        let pairs: Vec<_> = parsed
            .iter()
            .map(|(key, value)| (key.as_str(), value.get()))
            .collect();
        assert_eq!(
            pairs,
            [
                ("z", "3"),
                ("a", "2"),
                ("b", "123456789012345678901234567890")
            ]
        );
        assert!(object("{}", "invalid", "shape").unwrap().is_empty());
        for raw in ["null", "[]", "true", "1", r#""text""#] {
            assert_eq!(
                object(raw, "invalid", "shape").unwrap_err().to_string(),
                "shape"
            );
        }
        for raw in ["", "{", "{\"a\":}", "{} trailing", "[1,]", "null trailing"] {
            assert_eq!(
                object(raw, "invalid", "shape").unwrap_err().to_string(),
                "invalid"
            );
        }
    }

    #[test]
    fn profile_id_and_uuid_shaped_are_strict() {
        assert!(is_profile_id("python"));
        assert!(!is_profile_id(""));
        assert!(uuid_shaped("caeab876-ff96-4586-84f3-b3c28580ba17"));
        assert!(uuid_shaped("caeab876ff96458684f3b3c28580ba17"));
        assert!(!uuid_shaped("caeab876ff96458684f3b3c28580ba1"));
    }

    #[test]
    fn config_scalar_limit_matches_previous_count() {
        for limit in [0, 1, 32, LIMIT] {
            for scalar in ["a", "é", "界", "🙂", "\t", "\u{2003}"] {
                for length in [0, limit, limit + 1] {
                    let value = scalar.repeat(length);
                    assert_eq!(
                        within_scalar_limit(&value, limit),
                        value.chars().count() <= limit
                    );
                }
            }
        }
        let mixed = format!("{}{}", "a".repeat(LIMIT / 2), "🙂".repeat(LIMIT / 2));
        assert!(within_scalar_limit(&mixed, LIMIT));
        assert!(!within_scalar_limit(&format!("{mixed}a"), LIMIT));
        assert!(!within_scalar_limit(&"🙂".repeat(262_144), LIMIT));
        assert!(!within_scalar_limit(&" ".repeat(1_048_576), LIMIT));
    }

    #[test]
    fn bounded_profile_text_preserves_scalar_and_control_rules() {
        for (text, limit) in [
            ("", 1),
            ("x", 0),
            ("x", 1),
            ("é🙂", 2),
            ("é🙂", 1),
            ("a\t", 2),
            ("\n", 1),
            (" a ", 3),
            ("\u{7f}", 1),
        ] {
            let previous = !text.is_empty()
                && text.chars().count() <= limit
                && !text.chars().any(|ch| ch < ' ');
            assert_eq!(bounded_profile_text(text, limit), previous);
        }
        assert!(bounded_profile_text(&"🙂".repeat(4096), 4096));
        assert!(!bounded_profile_text(&"🙂".repeat(4097), 4096));
    }

    #[test]
    fn profile_text_borrows_unescaped_strings_and_decodes_escaped_strings() {
        let raw = r#""/usr/bin/test🙂""#;
        let ProfileText(plain) = serde_json::from_str(raw).unwrap();
        assert!(matches!(plain, Cow::Borrowed(_)));
        assert_eq!(plain.as_ptr(), raw[1..].as_ptr());
        let ProfileText(escaped) = serde_json::from_str(r#""/usr/bin/te\u0073t""#).unwrap();
        assert!(matches!(escaped, Cow::Owned(_)));
        assert_eq!(escaped, "/usr/bin/test");
        assert!(serde_json::from_str::<ProfileText<'_>>(r#""\ud800""#).is_err());
    }

    #[test]
    fn streaming_argv_matches_previous_validation_and_error_order() {
        fn oracle(raw: &str) -> Result<bool, ()> {
            let check: Vec<String> = serde_json::from_str(raw).map_err(|_| ())?;
            if !(1..=32).contains(&check.len())
                || check.iter().any(|value| !bounded_profile_text(value, 4096))
            {
                return Err(());
            }
            let executable = Path::new(&check[0]);
            let shell = ["ash", "bash", "dash", "fish", "ksh", "sh", "tcsh", "zsh"];
            Ok(executable.is_absolute()
                && !executable
                    .file_name()
                    .and_then(|v| v.to_str())
                    .is_some_and(|v| shell.contains(&v)))
        }
        let mut cases = vec![
            "null".to_owned(),
            "[]".into(),
            "{}".into(),
            r#"["/bin/bash",42]"#.into(),
            r#"["/bin/bash",""]"#.into(),
            r#"["/bin/bash","ok"]"#.into(),
            r#"["relative"]"#.into(),
            r#"["/usr/bin/test","\u0061","🙂"]"#.into(),
            r#"["/usr/bin/test","\t"]"#.into(),
            r#"["/usr/bin/test"] trailing"#.into(),
        ];
        for count in [1, 32, 33] {
            let mut args = vec!["/usr/bin/test"; count];
            if count > 1 {
                args[1] = "arg";
            }
            cases.push(serde_json::to_string(&args).unwrap());
        }
        for count in [4096, 4097] {
            cases.push(
                serde_json::to_string(&vec!["/usr/bin/test".to_owned(), "🙂".repeat(count)])
                    .unwrap(),
            );
        }
        for raw in cases {
            assert_eq!(
                serde_json::from_str::<CheckArgv>(&raw)
                    .map(|v| v.trusted)
                    .map_err(|_| ()),
                oracle(&raw)
            );
        }
    }

    #[test]
    fn positive_integer_and_digest_gate_inputs() {
        assert!(positive_integer("12"));
        assert!(!positive_integer("0"));
        assert!(!positive_integer("-1"));
        assert!(digest(
            "sha256:0000000000000000000000000000000000000000000000000000000000000000"
        ));
        assert!(!digest("sha256:abc"));
    }
}
