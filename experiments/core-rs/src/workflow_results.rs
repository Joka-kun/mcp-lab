//! Evidence for one fixture run. Never start, resume, claim or renew a workflow.
use std::{
    io::{Read, Seek, SeekFrom},
    sync::LazyLock,
};

use regex_lite::Regex;
use rustix::fs::{FileType, Stat, fstat};
use serde::Deserialize;
use serde_json::{Value, json};

use crate::{
    Failure, Payload,
    fixture::{Directory, Fixture, same_file_version},
    workflow_runs::{self, Run, RunError},
};

const EXCERPT: usize = 512;
const TAIL: usize = 16_384;
pub(super) const ARGUMENTS: [&str; 2] = ["run_id", "session_token"];

#[derive(Deserialize)]
pub(super) struct Request {
    pub(super) run_id: String,
    pub(super) session_token: Option<String>,
}

fn pattern(source: &str) -> Regex {
    Regex::new(source).expect("fixed workflow log pattern")
}

static UNIT_COUNTS: LazyLock<Regex> =
    LazyLock::new(|| pattern(r"(?m)^FAILED \((([a-z ]+=[0-9]{1,6})(?:, [a-z ]+=[0-9]{1,6})*)\)$"));
// The Python _UNITTEST_FAILURE pattern uses re.ASCII. Match its exact
// whitespace set; discovery sentinel splitting is independently Unicode-aware.
static UNIT_FAILURE: LazyLock<Regex> = LazyLock::new(|| {
    pattern(
        r"(?m)^(?:FAIL|ERROR):[\x09-\x0d\x20]+[^\n]*?\(([A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)+)\)[\x09-\x0d\x20]*$",
    )
});
static RUST_COUNTS: LazyLock<Regex> = LazyLock::new(|| {
    pattern(r"(?m)^test result: FAILED\. ([0-9]{1,6}) passed; ([0-9]{1,6}) failed;")
});
static RUST_CODE: LazyLock<Regex> = LazyLock::new(|| pattern(r"(?m)^error\[(E[0-9]{4})\]:"));
static PYTEST_COUNTS: LazyLock<Regex> = LazyLock::new(|| {
    pattern(
        r"(?m)^=+ ([0-9]{1,6}) failed(?:, [0-9]{1,6} passed)?(?:, [0-9]{1,6} skipped)? in [0-9.]+s =+$",
    )
});
static NPM_CODE: LazyLock<Regex> =
    LazyLock::new(|| pattern(r"(?m)^npm (?:ERR!|error) code (E[A-Z0-9]{1,24})$"));

fn excerpt(value: &Value) -> String {
    value.as_str().unwrap_or("").chars().take(EXCERPT).collect()
}

fn step_active(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
        Value::Number(n) => n.as_f64() != Some(0.0),
    }
}

fn bounded_attempt(value: &Value) -> Value {
    let mut result = json!({"id": value["id"]});
    if let Some(base) = value.get("base_commit") {
        result["base_commit"] = base.clone();
    }
    result["status"] = value["status"].clone();
    result["check_exit_code"] = value["check_exit_code"].clone();
    result["verified_tree"] = value["verified_tree"].clone();
    result["error"] = Value::String(excerpt(&value["error"]));
    result
}

// Only three distinct diagnostic identifiers are ever displayed. Keep the
// bounded deduplication state on the stack instead of allocating a Vec.
fn first_three<'a>(items: impl Iterator<Item = &'a str>) -> ([&'a str; 3], usize) {
    let mut ids = [""; 3];
    let mut len = 0;
    for id in items {
        if ids[..len].contains(&id) {
            continue;
        }
        ids[len] = id;
        len += 1;
        if len == ids.len() {
            break;
        }
    }
    (ids, len)
}

fn unit_failure(code: i64, tail: &str) -> Option<String> {
    // Match Python splitlines for the exact discovery-sentinel lines.
    for line in tail.split(crate::python_text::is_line_break) {
        let reason = match line {
            "MCP_LAB_CHECK_DISCOVERY_FAILED" => {
                "test discovery failed; select a matching operator-approved profile"
            }
            "MCP_LAB_CHECK_NO_TESTS" => "no tests discovered",
            "MCP_LAB_CHECK_ALL_SKIPPED" => "all tests skipped",
            "MCP_LAB_CHECK_NO_SUCCESSFUL_TESTS" => "no successful tests",
            _ => continue,
        };
        return Some(format!("Check failed (exit code {code}): {reason}."));
    }
    // A non-matching literal is cheaper than scanning a noisy log with a
    // regex. Keep the regex as the authority for format and precedence.
    if !tail.contains("FAILED (") {
        return None;
    }
    let counts = UNIT_COUNTS.captures(tail)?;
    let (mut failed, mut errors) = (0_u32, 0_u32);
    for field in counts[1].split(", ") {
        let (key, value) = field.split_once('=')?;
        match key {
            "failures" => failed = value.parse().ok()?,
            "errors" => errors = value.parse().ok()?,
            _ => (),
        }
    }
    if failed == 0 && errors == 0 {
        return None;
    }
    let mut result =
        format!("Check failed (exit code {code}): {failed} failures, {errors} errors.");
    let (ids, len) = first_three(UNIT_FAILURE.captures_iter(tail).filter_map(|found| {
        let id = found.get(1)?.as_str();
        (id.len() <= 128 && id.rsplit('.').next()?.starts_with("test")).then_some(id)
    }));
    if len != 0 {
        result.push_str(" Tests: ");
        for (index, id) in ids[..len].iter().enumerate() {
            if index != 0 {
                result.push_str(", ");
            }
            result.push_str(id);
        }
        result.push('.');
    }
    Some(result)
}

fn portable_failure(code: i64, tail: &str) -> Option<String> {
    match code {
        124 => return Some("Check failed (exit code 124): execution timeout.".into()),
        137 => {
            return Some(
                "Check failed (exit code 137): process killed (resource limit or signal).".into(),
            );
        }
        _ => (),
    }
    let prefix = format!("Check failed (exit code {code}):");
    if tail.contains("test result: FAILED. ")
        && let Some(found) = RUST_COUNTS.captures(tail)
    {
        return Some(format!(
            "{prefix} Rust tests: {} passed, {} failed.",
            &found[1], &found[2]
        ));
    }
    if tail.contains("error[E") {
        let (codes, len) = first_three(
            RUST_CODE
                .captures_iter(tail)
                .filter_map(|found| found.get(1).map(|m| m.as_str())),
        );
        if len != 0 {
            let mut result = format!("{prefix} Rust compiler codes: ");
            for (index, code) in codes[..len].iter().enumerate() {
                if index != 0 {
                    result.push_str(", ");
                }
                result.push_str(code);
            }
            result.push('.');
            return Some(result);
        }
    }
    if tail.contains(" failed")
        && let Some(found) = PYTEST_COUNTS.captures(tail)
    {
        return Some(format!("{prefix} pytest: {} failed.", &found[1]));
    }
    if tail.contains(" code E")
        && let Some(found) = NPM_CODE.captures(tail)
        && matches!(
            &found[1],
            "ERESOLVE"
                | "ENOENT"
                | "EACCES"
                | "ENOSPC"
                | "ETIMEDOUT"
                | "ECONNRESET"
                | "EINTEGRITY"
                | "ELIFECYCLE"
        )
    {
        return Some(format!("{prefix} npm code {}.", &found[1]));
    }
    None
}

fn logs_directory(
    fixture: &Fixture<'_>,
    directory: Option<&Directory>,
    run_id: &str,
    attempt: usize,
    stored: &str,
) -> Option<Directory> {
    let leaf = format!("attempt-{attempt}");
    let expected = fixture.path().join("runs").join(run_id).join(&leaf);
    // Compare the exact lexical location, then open the attempt from the
    // selected run FD. Never open a path taken from persisted metadata.
    if expected.to_str()? != stored {
        return None;
    }
    directory?.optional_private_subdir(&leaf).ok()?
}

fn normalized_excerpt(text: &str) -> String {
    let mut chars = text.chars().peekable();
    let mut excerpt = String::with_capacity(text.len().min(EXCERPT));
    for _ in 0..EXCERPT {
        let Some(ch) = chars.next() else { break };
        if ch == '\r' {
            if chars.peek() == Some(&'\n') {
                chars.next();
            }
            excerpt.push('\n');
        } else {
            excerpt.push(ch);
        }
    }
    excerpt
}

fn read_log(directory: &Directory, name: &str, tail: bool) -> Option<String> {
    let mut file = directory.open_file(name, u64::MAX).ok()?;
    let info = fstat(&file).ok()?;
    if info.st_uid != rustix::process::getuid().as_raw()
        || FileType::from_raw_mode(info.st_mode) != FileType::RegularFile
        || info.st_nlink != 1
    {
        return None;
    }
    let bytes = read_log_bytes(&mut file, &info, tail)?;
    Some(if tail {
        crate::decode_lossy_owned(bytes)
    } else {
        normalized_excerpt(&String::from_utf8_lossy(&bytes))
    })
}

fn read_log_bytes(file: &mut std::fs::File, info: &Stat, tail: bool) -> Option<Vec<u8>> {
    let limit = if tail { TAIL } else { EXCERPT * 4 };
    let size = u64::try_from(info.st_size).ok()?;
    let count = size.min(limit as u64) as usize;
    if tail {
        file.seek(SeekFrom::Start(size - count as u64)).ok()?;
    }
    // Allocate only the selected window, never the whole log or a growing Vec.
    let mut bytes = vec![0; count];
    file.read_exact(&mut bytes).ok()?;
    // The selected log window must refer to the same validated file version.
    // On a concurrent write, omit the evidence rather than parse a mixed log.
    same_file_version(info, &fstat(&*file).ok()?).then_some(bytes)
}

fn check_excerpt(
    fixture: &Fixture<'_>,
    directory: Option<&Directory>,
    run_id: &str,
    run: &Run,
) -> String {
    let value = run.data();
    if run.status() == "failed"
        && value["error"]
            .as_str()
            .is_some_and(|error| error.starts_with("resource request is impossible:"))
    {
        // Admission never ran checks for this candidate. Neither obsolete
        // logs nor the raw Broker diagnostic are public evidence.
        return concat!(
            "Verification did not start: the requested resources exceed Broker limits. ",
            "Check the approved test profile and Broker limits before retrying."
        )
        .into();
    }
    let attempts = run.attempts();
    if step_active(&value["rebase_check"]) {
        // Old generation logs are not proof for a rebased candidate.
        if run.status() != "failed" {
            return String::new();
        }
        let error = excerpt(&value["error"]);
        return if error.is_empty() {
            attempts
                .last()
                .map(|a| excerpt(&a["error"]))
                .unwrap_or_default()
        } else {
            error
        };
    }
    let Some(attempt) = attempts.last() else {
        return String::new();
    };
    let code = attempt["check_exit_code"]
        .as_i64()
        .filter(|code| *code != 0);
    let fallback = code.map_or_else(String::new, |code| {
        portable_failure(code, "").unwrap_or_else(|| format!("Check failed (exit code {code})."))
    });
    if matches!(code, Some(124 | 137)) {
        return fallback;
    }
    let Some(directory) = attempt["directory"]
        .as_str()
        .and_then(|path| logs_directory(fixture, directory, run_id, attempts.len(), path))
    else {
        return fallback;
    };
    for name in ["check.stderr.txt", "check.stdout.txt"] {
        let Some(text) = read_log(&directory, name, code.is_some()) else {
            continue;
        };
        if let Some(code) = code {
            if let Some(summary) =
                unit_failure(code, &text).or_else(|| portable_failure(code, &text))
            {
                return summary;
            }
        } else if !text.is_empty() {
            return text;
        }
    }
    fallback
}

// The capability pattern is exactly 32 lowercase hex digits, a dot,
// then 64 lowercase hex digits, unanchored. A bounded-state byte scan
// avoids invoking the regex engine for every public JSON key and string.
fn contains_capability(text: &str) -> bool {
    if text.len() < 97 {
        return false;
    }
    let mut hex = 0usize;
    let mut after_dot = false;
    for byte in text.bytes() {
        match byte {
            b'0'..=b'9' | b'a'..=b'f' => {
                hex += 1;
                if after_dot && hex >= 64 {
                    return true;
                }
            }
            b'.' => {
                after_dot = hex >= 32;
                hex = 0;
            }
            _ => {
                after_dot = false;
                hex = 0;
            }
        }
    }
    false
}

fn has_private(value: &Value, known: &[Option<&str>]) -> bool {
    let private = |text: &str| {
        contains_capability(text)
            || known
                .iter()
                .flatten()
                .any(|token| !token.is_empty() && text.contains(token))
    };
    match value {
        Value::String(text) => private(text),
        Value::Array(items) => items.iter().any(|v| has_private(v, known)),
        Value::Object(items) => items
            .iter()
            .any(|(k, v)| private(k) || has_private(v, known)),
        _ => false,
    }
}

pub(super) fn results(
    fixture: &Fixture<'_>,
    request: &Request,
    principal: &str,
    full: bool,
    writable: bool,
) -> Result<Payload, Failure> {
    let directory = workflow_runs::directory(fixture, &request.run_id)?;
    let run = workflow_runs::read(fixture, directory.as_ref(), &request.run_id, full, writable)?;
    let value = run.data();
    let ownership = value["beads_principal"].as_str().map(|owner| {
        json!({"agent_id": owner, "label": value["beads_label"], "current": principal == owner})
    });
    let attempts = run.attempts();
    let result = json!({
        "run_id": request.run_id,
        "status": run.status(),
        "task_id": value["beads_task"],
        "attempts": attempts[attempts.len().saturating_sub(5)..].iter().map(bounded_attempt).collect::<Vec<_>>(),
        "review_decision": value["review"]["decision"],
        "review_verified_tree": value["review"]["verified_tree"],
        "pull_request": value["delivery"]["pull_request"],
        "local_publication": value["local_publication"],
        "beads_outcome": value["beads_outcome"],
        "ownership": ownership,
        "check_excerpt": check_excerpt(fixture, directory.as_ref(), &request.run_id, &run),
    });
    // These capabilities must never cross the results boundary, even if a
    // malformed fixture duplicated one in a nominally public field or log.
    if has_private(
        &result,
        &[
            value["beads_attempt"].as_str(),
            request.session_token.as_deref(),
        ],
    ) {
        return Err(RunError::PrivateEvidence.into());
    }
    Payload::object(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounded_diagnostics_preserve_first_three_unique_ids() {
        let (ids, len) = first_three(["a", "a", "b", "c", "d"].into_iter());
        assert_eq!(&ids[..len], ["a", "b", "c"]);
        let (ids, len) = first_three(["a", "a"].into_iter());
        assert_eq!(&ids[..len], ["a"]);
        let (_, len) = first_three(std::iter::empty());
        assert_eq!(len, 0);
        let rust =
            "error[E0001]: x\nerror[E0001]: x\nerror[E0002]: x\nerror[E0003]: x\nerror[E0004]: x\n";
        assert_eq!(
            portable_failure(1, rust).as_deref(),
            Some("Check failed (exit code 1): Rust compiler codes: E0001, E0002, E0003.")
        );
        let python = "FAIL: a (suite.test_a)\nFAIL: a (suite.test_a)\nERROR: b (suite.test_b)\nFAIL: c (suite.test_c)\nFAIL: d (suite.test_d)\nFAILED (failures=3, errors=1)\n";
        assert_eq!(
            unit_failure(1, python).as_deref(),
            Some(
                "Check failed (exit code 1): 3 failures, 1 errors. Tests: suite.test_a, suite.test_b, suite.test_c."
            )
        );
    }

    #[test]
    fn capability_scan_matches_previous_regex_at_every_boundary() {
        let oracle = pattern(r"[a-f0-9]{32}\.[a-f0-9]{64}");
        for left in [0, 1, 31, 32, 33, 64, 97] {
            for right in [0, 1, 63, 64, 65, 97] {
                for separator in [".", "..", "/", "Я", "A"] {
                    for prefix in ["", "🙂", "bad.", "0123."] {
                        let text = format!(
                            "{prefix}{}{separator}{}!",
                            "a".repeat(left),
                            "0".repeat(right)
                        );
                        assert_eq!(
                            contains_capability(&text),
                            oracle.is_match(&text),
                            "{text:?}"
                        );
                    }
                }
            }
        }
        let text = format!("{}.{}.{}", "a".repeat(32), "b".repeat(32), "c".repeat(64));
        assert!(contains_capability(&text));
        let nested = json!({"normal": [{"nested": text}]});
        assert!(has_private(&nested, &[]));
        assert!(has_private(
            &json!({"custom": "known-token"}),
            &[Some("known-token")]
        ));
        assert!(!has_private(
            &json!({"custom": "ordinary"}),
            &[Some("known-token")]
        ));
    }

    #[test]
    fn log_capture_rejects_changed_evidence() -> Result<(), Failure> {
        use std::{
            fs::{File, OpenOptions},
            io::Write,
            os::unix::fs::PermissionsExt,
        };
        let root = std::env::temp_dir().join(format!("mcp-lab-log-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir(&root)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&root);
        let path = root.join("check.stderr.txt");
        std::fs::write(&path, b"original")?;
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
        let mut file = File::open(&path)?;
        let info = fstat(&file)?;
        assert_eq!(
            read_log_bytes(&mut file, &info, false).unwrap(),
            b"original"
        );
        let mut file = File::open(&path)?;
        assert_eq!(read_log_bytes(&mut file, &info, true).unwrap(), b"original");
        let large = [vec![b'a'; TAIL], vec![b'b'; TAIL]].concat();
        std::fs::write(&path, &large)?;
        let mut file = File::open(&path)?;
        let info = fstat(&file)?;
        let prefix = read_log_bytes(&mut file, &info, false).unwrap();
        assert_eq!(prefix, vec![b'a'; EXCERPT * 4]);
        assert_eq!(prefix.capacity(), EXCERPT * 4);
        let mut file = File::open(&path)?;
        let tail = read_log_bytes(&mut file, &info, true).unwrap();
        assert_eq!(tail, vec![b'b'; TAIL]);
        assert_eq!(tail.capacity(), TAIL);

        // A full-size window alone cannot establish that its source stayed
        // stable: appending to a large log leaves both read lengths unchanged.
        for tail in [false, true] {
            let mut file = File::open(&path)?;
            let info = fstat(&file)?;
            OpenOptions::new()
                .append(true)
                .open(&path)?
                .write_all(b"new generation")?;
            assert!(
                read_log_bytes(&mut file, &info, tail).is_none(),
                "accepted a complete window from a changed large log"
            );
        }
        // A same-size overwrite must also invalidate the sampled version.
        let mut file = File::open(&path)?;
        let info = fstat(&file)?;
        let mut writer = OpenOptions::new().write(true).open(&path)?;
        writer.write_all(b"replacement")?;
        assert_eq!(fstat(&writer)?.st_size, info.st_size);
        assert!(read_log_bytes(&mut file, &info, false).is_none());

        std::fs::write(&path, b"")?;
        let mut file = File::open(&path)?;
        assert!(
            read_log_bytes(&mut file, &fstat(File::open(&path)?)?, true)
                .unwrap()
                .is_empty()
        );
        std::fs::write(&path, b"original")?;
        let mut file = File::open(&path)?;
        let info = fstat(&file)?;
        OpenOptions::new()
            .append(true)
            .open(&path)?
            .write_all(b"changed")?;
        assert!(
            read_log_bytes(&mut file, &info, true).is_none(),
            "accepted changed log"
        );
        let mut file = File::open(&path)?;
        let info = fstat(&file)?;
        OpenOptions::new().write(true).open(&path)?.set_len(1)?;
        assert!(
            read_log_bytes(&mut file, &info, false).is_none(),
            "accepted truncated log"
        );
        let mut file = File::open(&path)?;
        let info = fstat(&file)?;
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o644))?;
        assert!(
            read_log_bytes(&mut file, &info, false).is_none(),
            "accepted changed mode"
        );
        Ok(())
    }

    #[test]
    fn log_tail_reuses_valid_buffer_and_preserves_lossy_decoding() {
        let bytes = "failure: Я🙂".as_bytes().to_vec();
        let pointer = bytes.as_ptr();
        let decoded = crate::decode_lossy_owned(bytes);
        assert_eq!(decoded, "failure: Я🙂");
        assert_eq!(decoded.as_ptr(), pointer);
        for bytes in [
            vec![],
            vec![0xff, b'a', 0xe2, 0x82],
            vec![0xf0, 0x28, 0x8c, 0xbc],
        ] {
            let expected = String::from_utf8_lossy(&bytes).into_owned();
            assert_eq!(crate::decode_lossy_owned(bytes), expected);
        }
    }

    #[test]
    fn normalized_excerpt_matches_two_pass_reference() {
        let reference = |text: &str| {
            text.replace("\r\n", "\n")
                .replace('\r', "\n")
                .chars()
                .take(EXCERPT)
                .collect::<String>()
        };
        for text in ["", "a\r\nb\rc\n", "\r\r\n", "Я\r\n🙂"] {
            assert_eq!(normalized_excerpt(text), reference(text));
        }
        for text in [
            format!("{}\r\nЯ", "x".repeat(EXCERPT - 1)),
            "🙂\r\nЯ\r".repeat(EXCERPT),
            "x".repeat(EXCERPT * 4),
        ] {
            assert_eq!(normalized_excerpt(&text), reference(&text));
        }
    }

    #[test]
    fn unittest_failure_matches_python_ascii_whitespace() {
        // Python compiles _UNITTEST_FAILURE with re.ASCII, even though
        // the independent discovery sentinel uses Unicode splitlines().
        let summary = "Check failed (exit code 1): 1 failures, 0 errors.";
        let with_id = format!("{summary} Tests: tests.module.test_case.");
        for (prefix, suffix, accepted) in [
            (" ", " ", true),
            ("\t", "\t", true),
            (" ", "\r", true),
            ("\u{a0}", "\u{85}", false),
            ("\u{1c}", " ", false),
            (" ", "\u{2028}", false),
        ] {
            let log = format!(
                "FAIL:{prefix}test_case (tests.module.test_case){suffix}\nFAILED (failures=1)"
            );
            assert_eq!(
                unit_failure(1, &log).as_deref(),
                Some(if accepted { &with_id } else { summary }),
                "{log:?}"
            );
        }
        assert_eq!(
            unit_failure(1, "x\u{2028}MCP_LAB_CHECK_NO_TESTS\u{85}y").as_deref(),
            Some("Check failed (exit code 1): no tests discovered.")
        );
    }

    #[test]
    fn unit_counts_pattern_matches_summary_line() {
        let line = "FAILED (tests=3, errors=1)";
        let caps = UNIT_COUNTS.captures(line).unwrap();
        assert_eq!(caps.get(1).unwrap().as_str(), "tests=3, errors=1");
        assert!(UNIT_COUNTS.captures("FAILED (no caps)").is_none());
    }

    #[test]
    fn rust_counts_pattern_matches_result_line() {
        let line = "test result: FAILED. 12 passed; 2 failed; 0 ignored;";
        let caps = RUST_COUNTS.captures(line).unwrap();
        assert_eq!(caps.get(1).unwrap().as_str(), "12");
        assert_eq!(caps.get(2).unwrap().as_str(), "2");
    }
}
