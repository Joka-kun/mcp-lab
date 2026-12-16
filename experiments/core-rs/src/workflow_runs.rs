//! Read one v10 fixture run and, only on an opted-in full call, import its legacy receipt.
use std::fmt;

use rusqlite::{Connection, OptionalExtension, params};
use serde_json::Value;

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

fn validate(run: &Value, id: &str) -> Result<(), RunError> {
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
    Ok(())
}

pub(super) fn stored_run(db: &Connection, run_id: &str) -> Result<Option<Run>, Failure> {
    validate_id(run_id)?;
    let row: Option<(String, Option<String>)> = db
        .query_row(
            "SELECT status, CASE WHEN length(CAST(payload AS BLOB)) <= ?2 THEN payload END
         FROM workflow_runs WHERE id = ?1",
            params![run_id, i64::try_from(MAX_RUN_BYTES)?],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .optional()?;
    let Some((status, payload)) = row else {
        return Ok(None);
    };
    let run: Value =
        serde_json::from_str(&payload.ok_or("fixture workflow row exceeds its size limit")?)?;
    if validate(&run, run_id).is_err() || run["status"].as_str() != Some(status.as_str()) {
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
    let run: Value = serde_json::from_slice(&receipt).map_err(|_| RunError::InvalidReceipt)?;
    validate(&run, run_id)?;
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
    fixture.write(|tx| {
        // Another full process may have imported this receipt while we read it.
        if let Some(run) = stored_run(tx, run_id)? {
            return Ok(run);
        }
        let attempt_id = legacy.attempts().last().and_then(|a| a["id"].as_str());
        tx.execute(
            "INSERT INTO workflow_runs(id, status, attempt_id, payload) VALUES (?1, ?2, ?3, ?4)",
            params![
                run_id,
                legacy.status(),
                attempt_id,
                serde_json::to_string(legacy.data())?
            ],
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
