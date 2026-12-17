//! Read one v10 fixture run and, only on an opted-in full call, import its legacy receipt.
use std::fmt;

use rusqlite::{Connection, params, types::ValueRef};
use serde::{
    Deserialize,
    de::{self, MapAccess, SeqAccess, Visitor},
};
use serde_json::{Map, Value};

use rustix::io::Errno;

use crate::{
    Failure,
    fixture::{Directory, Fixture},
};

const MAX_RUN_BYTES: usize = 1024 * 1024;

#[derive(Clone, Copy, Debug)]
pub(super) enum RunError {
    InvalidId,
    Unknown,
    InvalidDirectory,
    InvalidReceipt,
    WrongReceiptId,
    UnavailableReceipt,
    WriteOptInRequired,
    PrivateEvidence,
}

impl fmt::Display for RunError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::InvalidId => "use a valid workflow run ID",
            Self::Unknown => "unknown local run",
            Self::InvalidDirectory => "invalid local run directory",
            Self::InvalidReceipt => "invalid legacy workflow receipt",
            Self::WrongReceiptId => "legacy workflow ID does not match its directory",
            Self::UnavailableReceipt => "legacy workflow receipt is unavailable or unsafe",
            Self::WriteOptInRequired => "legacy workflow import requires a writable fixture",
            Self::PrivateEvidence => "workflow evidence contains private material",
        })
    }
}

impl std::error::Error for RunError {}

pub(super) fn validate_id(id: &str) -> Result<(), RunError> {
    if id.len() == 32
        && id
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
    {
        Ok(())
    } else {
        Err(RunError::InvalidId)
    }
}

pub(super) struct Run(Value);

impl Run {
    pub(super) fn data(&self) -> &Value {
        &self.0
    }

    pub(super) fn status(&self) -> &str {
        self.0["status"].as_str().expect("checked workflow status")
    }

    pub(super) fn attempts(&self) -> &[Value] {
        self.0["attempts"].as_array().expect("checked attempts")
    }
}

// Decode once, preserving insertion order, but never let repeated fields
// silently override workflow identity or evidence at any nesting level.
struct ReceiptValue(Value);

impl<'de> Deserialize<'de> for ReceiptValue {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct ReceiptVisitor;
        impl<'de> Visitor<'de> for ReceiptVisitor {
            type Value = ReceiptValue;

            fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str("JSON without duplicate object keys")
            }
            fn visit_bool<E: de::Error>(self, value: bool) -> Result<Self::Value, E> {
                Ok(ReceiptValue(Value::Bool(value)))
            }
            fn visit_i64<E: de::Error>(self, value: i64) -> Result<Self::Value, E> {
                Ok(ReceiptValue(Value::from(value)))
            }
            fn visit_u64<E: de::Error>(self, value: u64) -> Result<Self::Value, E> {
                Ok(ReceiptValue(Value::from(value)))
            }
            fn visit_f64<E: de::Error>(self, value: f64) -> Result<Self::Value, E> {
                serde_json::Number::from_f64(value)
                    .map(|number| ReceiptValue(Value::Number(number)))
                    .ok_or_else(|| E::custom("invalid workflow number"))
            }
            fn visit_str<E: de::Error>(self, value: &str) -> Result<Self::Value, E> {
                Ok(ReceiptValue(Value::String(value.to_owned())))
            }
            fn visit_string<E: de::Error>(self, value: String) -> Result<Self::Value, E> {
                Ok(ReceiptValue(Value::String(value)))
            }
            fn visit_unit<E: de::Error>(self) -> Result<Self::Value, E> {
                Ok(ReceiptValue(Value::Null))
            }
            fn visit_seq<A: SeqAccess<'de>>(self, mut input: A) -> Result<Self::Value, A::Error> {
                let mut values = Vec::new();
                while let Some(ReceiptValue(value)) = input.next_element()? {
                    values.push(value);
                }
                Ok(ReceiptValue(Value::Array(values)))
            }
            fn visit_map<A: MapAccess<'de>>(self, mut input: A) -> Result<Self::Value, A::Error> {
                let mut values = Map::new();
                while let Some(key) = input.next_key::<String>()? {
                    let serde_json::map::Entry::Vacant(entry) = values.entry(key) else {
                        return Err(de::Error::custom("duplicate workflow receipt field"));
                    };
                    let ReceiptValue(value) = input.next_value()?;
                    entry.insert(value);
                }
                Ok(ReceiptValue(Value::Object(values)))
            }
        }
        deserializer.deserialize_any(ReceiptVisitor)
    }
}

pub(super) fn parse_unique_json(bytes: &[u8]) -> Result<Value, serde_json::Error> {
    serde_json::from_slice::<ReceiptValue>(bytes).map(|value| value.0)
}

fn parse_receipt(bytes: &[u8]) -> Result<Value, RunError> {
    parse_unique_json(bytes).map_err(|_| RunError::InvalidReceipt)
}

fn validate<'a>(run: &'a Value, id: &str) -> Result<Option<&'a str>, RunError> {
    if !run.is_object() || run["id"].as_str() != Some(id) {
        return Err(RunError::WrongReceiptId);
    }
    if run["status"].as_str().is_none()
        || !run["attempts"]
            .as_array()
            .is_some_and(|values| values.iter().all(Value::is_object))
    {
        return Err(RunError::InvalidReceipt);
    }
    current_attempt(run)
}

// The SQLite attempt index is also used for compare-and-swap completion.
// A malformed or mismatched index must not become workflow authority.
fn current_attempt(run: &Value) -> Result<Option<&str>, RunError> {
    match run["attempts"]
        .as_array()
        .and_then(|a| a.last())
        .and_then(|a| a.get("id"))
    {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(id)) => Ok(Some(id.as_str())),
        _ => Err(RunError::InvalidReceipt),
    }
}

pub(super) fn stored_run(db: &Connection, run_id: &str) -> Result<Option<Run>, Failure> {
    validate_id(run_id)?;
    let mut statement = db.prepare(
        "SELECT status, CASE WHEN length(CAST(payload AS BLOB)) <= ?2 THEN payload END, attempt_id
         FROM workflow_runs WHERE id = ?1",
    )?;
    let mut rows = statement.query(params![run_id, i64::try_from(MAX_RUN_BYTES)?])?;
    let Some(row) = rows.next()? else {
        return Ok(None);
    };
    // SQLite owns these column buffers until the next step. Parse the TEXT
    // bytes in place: the JSON decoder checks UTF-8 while decoding strings,
    // so a separate whole-receipt UTF-8 pass is unnecessary.
    let status = row.get_ref(0)?.as_str()?;
    let payload = match row.get_ref(1)? {
        ValueRef::Null => return Err("fixture workflow row exceeds its size limit".into()),
        ValueRef::Text(bytes) => bytes,
        _ => return Err(RunError::InvalidReceipt.into()),
    };
    let run = parse_receipt(payload)?;
    let attempt = match row.get_ref(2)? {
        ValueRef::Null => None,
        value => Some(value.as_str()?),
    };
    if validate(&run, run_id).ok() != Some(attempt) || run["status"].as_str() != Some(status) {
        return Err("inconsistent workflow identity in closed fixture".into());
    }
    Ok(Some(Run(run)))
}

pub(super) fn directory(fixture: &Fixture<'_>, run_id: &str) -> Result<Option<Directory>, Failure> {
    validate_id(run_id)?;
    fn child(parent: &Directory, name: &str) -> Result<Option<Directory>, Failure> {
        parent
            .optional_private_subdir(name)
            .map_err(|error| match error.downcast_ref::<Errno>() {
                Some(&Errno::NOTDIR | &Errno::LOOP) => RunError::InvalidDirectory.into(),
                _ => error,
            })
    }
    let Some(runs) = child(fixture.root(), "runs")? else {
        return Ok(None);
    };
    child(&runs, run_id)
}

fn legacy_run(directory: Option<&Directory>, run_id: &str) -> Result<Run, Failure> {
    let directory = directory.ok_or(RunError::Unknown)?;
    let receipt = directory
        .optional_private_file("run.json", MAX_RUN_BYTES as u64)
        .map_err(|_| RunError::UnavailableReceipt)?
        .ok_or(RunError::Unknown)?;
    let run = parse_receipt(&receipt)?;
    let _ = validate(&run, run_id)?;
    Ok(Run(run))
}

pub(super) fn read(
    fixture: &Fixture<'_>,
    directory: Option<&Directory>,
    run_id: &str,
    full: bool,
    writable: bool,
) -> Result<Run, Failure> {
    if let Some(run) = stored_run(&fixture.database()?, run_id)? {
        return Ok(run);
    }

    let legacy = legacy_run(directory, run_id)?;
    if !full {
        return Ok(legacy);
    }
    if !writable {
        return Err(RunError::WriteOptInRequired.into());
    }
    // JSON normalization can expand a receipt (for example 1e1 -> 10.0).
    // Never persist a row that stored_run cannot subsequently read. Serialize
    // before acquiring the writer lock so large receipts do not extend it.
    let payload = crate::json_bytes_bounded(legacy.data(), MAX_RUN_BYTES, false).map_err(
        |error| -> Failure {
            if error.io_error_kind() == Some(std::io::ErrorKind::FileTooLarge) {
                "fixture workflow row exceeds its size limit".into()
            } else {
                error.into()
            }
        },
    )?;
    let payload = String::from_utf8(payload)?;
    fixture.write(|tx| {
        // Another full process may have imported this receipt while we read it.
        if let Some(run) = stored_run(tx, run_id)? {
            return Ok(run);
        }
        let attempt_id = current_attempt(legacy.data())?;
        tx.execute(
            "INSERT INTO workflow_runs(id, status, attempt_id, payload) VALUES (?1, ?2, ?3, ?4)",
            params![run_id, legacy.status(), attempt_id, payload],
        )?;
        tx.execute(
            "INSERT INTO workflow_events(run_id, status, attempt_id) VALUES (?1, ?2, ?3)",
            params![run_id, legacy.status(), attempt_id],
        )?;
        Ok(legacy)
    })
}
#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn expanded_legacy_receipt_is_rejected_without_writing() -> Result<(), Failure> {
        use std::os::unix::fs::{DirBuilderExt, PermissionsExt};

        let root =
            std::path::Path::new("/tmp").join(format!("mcp-lab-run-size-{}", uuid::Uuid::new_v4()));
        std::fs::DirBuilder::new().mode(0o700).create(&root)?;
        struct Cleanup<'a>(&'a std::path::Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&root);
        (|| -> Result<(), Failure> {
            let path = root.join(crate::fixture::WRITABLE_DATABASE);
            let db = Connection::open(&path)?;
            std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;
            db.pragma_update(None, "user_version", crate::fixture::SCHEMA)?;
            db.execute_batch(
                "CREATE TABLE workflow_runs (id TEXT PRIMARY KEY, status TEXT NOT NULL, attempt_id TEXT, payload TEXT NOT NULL);
                 CREATE TABLE workflow_events (run_id TEXT, status TEXT, attempt_id TEXT);",
            )?;
            drop(db);
            let id = "a".repeat(32);
            let runs = root.join("runs");
            let run_path = runs.join(&id);
            for dir in [&runs, &run_path] {
                std::fs::DirBuilder::new().mode(0o700).create(dir)?;
            }
            let receipt = format!(
                r#"{{"id":"{id}","status":"verified","attempts":[],"extra":[{}0]}}"#,
                "1e1,".repeat(225_000)
            );
            assert!(receipt.len() < MAX_RUN_BYTES);
            let parsed: Value = serde_json::from_str(&receipt)?;
            assert!(serde_json::to_string(&parsed)?.len() > MAX_RUN_BYTES);
            let file = run_path.join("run.json");
            std::fs::write(&file, receipt)?;
            std::fs::set_permissions(&file, std::fs::Permissions::from_mode(0o600))?;

            let fixture = Fixture::open_disposable(&root, true)?;
            let dir = directory(&fixture, &id)?;
            assert!(read(&fixture, dir.as_ref(), &id, false, false).is_ok());
            let refused = read(&fixture, dir.as_ref(), &id, true, true);
            let db = fixture.database()?;
            for table in ["workflow_runs", "workflow_events"] {
                let count: i64 =
                    db.query_row(&format!("SELECT COUNT(*) FROM {table}"), [], |r| r.get(0))?;
                assert_eq!(count, 0, "oversized import mutated {table}");
            }
            let Err(error) = refused else {
                panic!("oversized import reported success");
            };
            assert_eq!(
                error.to_string(),
                "fixture workflow row exceeds its size limit"
            );

            // A smaller receipt must still import exactly once and remain readable.
            std::fs::write(
                &file,
                format!(r#"{{"id":"{id}","status":"verified","attempts":[]}}"#),
            )?;
            read(&fixture, dir.as_ref(), &id, true, true)?;
            read(&fixture, dir.as_ref(), &id, true, true)?;
            assert!(stored_run(&db, &id)?.is_some());
            let count: i64 =
                db.query_row("SELECT COUNT(*) FROM workflow_events", [], |r| r.get(0))?;
            assert_eq!(count, 1);
            Ok(())
        })()
    }

    #[test]
    fn stored_run_checks_byte_budget_and_identity_without_copying_columns() -> Result<(), Failure> {
        let db = Connection::open_in_memory()?;
        db.execute_batch(
            "CREATE TABLE workflow_runs (id TEXT PRIMARY KEY, status TEXT, payload TEXT, attempt_id TEXT);",
        )?;
        let id = "b".repeat(32);
        assert!(stored_run(&db, &id)?.is_none());
        let prefix = format!(r#"{{"id":"{id}","status":"verified","attempts":[],"extra":""#);
        let suffix = "\"}";
        let mut payload = format!(
            "{prefix}{}{suffix}",
            "x".repeat(MAX_RUN_BYTES - prefix.len() - suffix.len())
        );
        db.execute(
            "INSERT INTO workflow_runs VALUES (?1, 'verified', ?2, NULL)",
            params![id, payload],
        )?;
        assert_eq!(stored_run(&db, &id)?.unwrap().status(), "verified");

        // A Unicode replacement has the same character count, but exceeds
        // the byte budget; the SQL guard must reject before parsing.
        payload.replace_range(prefix.len()..prefix.len() + 1, "Я");
        db.execute("UPDATE workflow_runs SET payload=?1", [&payload])?;
        assert_eq!(
            stored_run(&db, &id).err().unwrap().to_string(),
            "fixture workflow row exceeds its size limit"
        );
        db.execute("UPDATE workflow_runs SET payload='not json'", [])?;
        assert!(stored_run(&db, &id).is_err());
        let valid = format!(r#"{{"id":"{id}","status":"verified","attempts":[]}}"#);
        db.execute(
            "UPDATE workflow_runs SET payload=?1, status='failed'",
            [&valid],
        )?;
        assert_eq!(
            stored_run(&db, &id).err().unwrap().to_string(),
            "inconsistent workflow identity in closed fixture"
        );
        Ok(())
    }

    #[test]
    fn stored_receipt_text_bytes_still_require_valid_utf8() -> Result<(), Failure> {
        let db = Connection::open_in_memory()?;
        db.execute_batch(
            "CREATE TABLE workflow_runs (id TEXT PRIMARY KEY, status TEXT, payload TEXT, attempt_id TEXT);",
        )?;
        let id = "d".repeat(32);
        let valid = serde_json::json!({
            "id": id, "status": "running", "attempts": [{"id":"current"}],
            "evidence": "日本語🙂"
        })
        .to_string();
        db.execute(
            "INSERT INTO workflow_runs VALUES (?1, 'running', ?2, 'current')",
            params![id, valid],
        )?;
        assert_eq!(
            stored_run(&db, &id)?.unwrap().data()["evidence"],
            "日本語🙂"
        );
        let mut invalid = valid.into_bytes();
        let index = invalid.iter().position(|byte| !byte.is_ascii()).unwrap();
        invalid[index] = 0xff;
        db.execute(
            "UPDATE workflow_runs SET payload=CAST(?1 AS TEXT)",
            [&invalid],
        )?;
        assert!(stored_run(&db, &id).is_err());
        let blob = serde_json::json!({
            "id": id, "status": "running", "attempts": [{"id":"current"}]
        })
        .to_string()
        .into_bytes();
        db.execute("UPDATE workflow_runs SET payload=?1", [&blob])?;
        assert!(stored_run(&db, &id).is_err());
        Ok(())
    }

    #[test]
    fn stored_run_refuses_duplicate_workflow_evidence() -> Result<(), Failure> {
        let db = Connection::open_in_memory()?;
        db.execute_batch("CREATE TABLE workflow_runs (id TEXT PRIMARY KEY, status TEXT, payload TEXT, attempt_id TEXT);")?;
        let id = "c".repeat(32);
        for fields in [
            r#""status":"failed","status":"running","attempts":[{"id":"current"}]"#,
            r#""status":"running","attempts":[{"id":"old","id":"current"}]"#,
            r#""status":"running","attempts":[{"id":"current"}],"review":{"decision":"rejected","decision":"approved"}"#,
            r#""status":"running","attempts":[{"id":"current"}],"evidence":[{"x":0,"\u0078":1}]"#,
        ] {
            let payload = format!(r#"{{"id":"{id}",{fields}}}"#);
            db.execute(
                "INSERT OR REPLACE INTO workflow_runs VALUES (?1, 'running', ?2, 'current')",
                params![id, payload],
            )?;
            assert!(
                stored_run(&db, &id).is_err(),
                "ambiguous evidence accepted: {fields}"
            );
            assert!(parse_receipt(format!(r#"{{"id":"{id}",{fields}}}"#).as_bytes()).is_err());
        }
        let payload = serde_json::json!({"id": id, "status": "running", "attempts": [{"id":"current"}], "evidence":[true, null, -1, 1.25, {"x":1}, {"x":2}]}).to_string();
        db.execute(
            "INSERT OR REPLACE INTO workflow_runs VALUES (?1, 'running', ?2, 'current')",
            params![id, payload],
        )?;
        assert!(stored_run(&db, &id)?.is_some());
        Ok(())
    }

    #[test]
    fn stored_run_refuses_mismatched_attempt_index() -> Result<(), Failure> {
        let db = Connection::open_in_memory()?;
        db.execute_batch("CREATE TABLE workflow_runs (id TEXT PRIMARY KEY, status TEXT, payload TEXT, attempt_id TEXT);")?;
        let id = "c".repeat(32);
        let payload = serde_json::json!({"id": id, "status": "running", "attempts": [{"id":"old"}, {"id":"current"}]}).to_string();
        db.execute(
            "INSERT INTO workflow_runs VALUES (?1, 'running', ?2, 'current')",
            params![id, payload],
        )?;
        assert!(stored_run(&db, &id)?.is_some());
        for attempt in [Some("old"), Some("foreign"), None] {
            db.execute("UPDATE workflow_runs SET attempt_id=?1", [attempt])?;
            assert_eq!(
                stored_run(&db, &id).err().unwrap().to_string(),
                "inconsistent workflow identity in closed fixture"
            );
        }
        let malformed =
            serde_json::json!({"id": id, "status":"running", "attempts":[{"id":42}]}).to_string();
        db.execute(
            "UPDATE workflow_runs SET payload=?1, attempt_id=NULL",
            [malformed],
        )?;
        assert!(stored_run(&db, &id).is_err());
        Ok(())
    }

    #[test]
    fn validate_id_accepts_32_lowercase_hex() {
        assert!(validate_id(&"0".repeat(32)).is_ok());
        assert!(validate_id("abcdef0123456789abcdef0123456789").is_ok());
    }

    #[test]
    fn validate_id_rejects_wrong_length_and_case() {
        assert!(validate_id(&"0".repeat(31)).is_err());
        assert!(validate_id(&"0".repeat(33)).is_err());
        assert!(validate_id(&"A".repeat(32)).is_err());
        assert!(validate_id("").is_err());
    }
}
