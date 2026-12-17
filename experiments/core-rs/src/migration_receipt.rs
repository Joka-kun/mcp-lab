//! One owner-private receipt inside the experiment fixture. No registry or migration.
use std::fmt;

use serde_json::{Value, json};

use crate::{
    Failure, Payload,
    fixture::{Fixture, is_lowercase_canonical_uuid},
};

const MAX_RECEIPT: u64 = 128 * 1024;

#[derive(Debug)]
pub(super) enum StatusError {
    InvalidId,
    Schema,
}

impl fmt::Display for StatusError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::InvalidId => "a canonical registered workspace ID is required",
            Self::Schema => "unsupported migration receipt schema",
        })
    }
}

impl std::error::Error for StatusError {}

pub(super) fn status(fixture: &Fixture<'_>, workspace_id: &str) -> Result<Payload, Failure> {
    if !is_lowercase_canonical_uuid(workspace_id) {
        return Err(StatusError::InvalidId.into());
    }
    let missing =
        || Payload::object(json!({"status": "not migrated", "workspace_id": workspace_id}));
    let Some(parent) = fixture.root().optional_private_subdir("migrated")? else {
        return missing();
    };
    let Some(workspace) = parent.optional_private_subdir(workspace_id)? else {
        return missing();
    };
    let Some(data) = workspace.optional_private_file("receipt.json", MAX_RECEIPT)? else {
        return missing();
    };

    let receipt: Value = serde_json::from_slice(&data)?;
    // Preserve the Python equality check, including JSON true == 1.
    match receipt.get("schema") {
        Some(Value::Bool(true)) => (),
        Some(Value::Number(schema)) if schema.as_f64() == Some(1.0) => (),
        _ => return Err(StatusError::Schema.into()),
    }
    // Paths and other data in the receipt are returned as data, never opened.
    Payload::object(receipt)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn status_error_messages_are_fixed() {
        assert_eq!(
            StatusError::InvalidId.to_string(),
            "a canonical registered workspace ID is required"
        );
        assert_eq!(
            StatusError::Schema.to_string(),
            "unsupported migration receipt schema"
        );
    }
}
