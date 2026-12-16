//! One allowlisted artifact from a registered, disposable OpenSpec fixture.
use std::{fmt::Write as _, path::Path};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::{
    Failure, Payload,
    fixture::{Directory, Fixture, check_workspace_id, checked_path},
};

const MAX_ARTIFACT: u64 = 256 * 1024;
pub(super) const ARGUMENTS: &[&str] = &["workspace_id", "change", "artifact", "capability"];

#[derive(Deserialize)]
pub(super) struct ArtifactRequest {
    workspace_id: String,
    change: String,
    artifact: String,
    capability: Option<String>,
}

#[derive(Serialize)]
struct Artifact<'a> {
    workspace_id: &'a str,
    change: &'a str,
    artifact: &'a str,
    capability: Option<&'a str>,
    path: String,
    content: String,
    sha256: String,
    size_bytes: usize,
}

fn is_item(value: &str) -> bool {
    let alnum = |b: u8| b.is_ascii_lowercase() || b.is_ascii_digit();
    value.len() <= 63
        && value.bytes().next().is_some_and(alnum)
        && value.bytes().all(|b| alnum(b) || b == b'-')
}

fn is_canonical_uuid(value: &str) -> bool {
    value.len() == 36
        && value.bytes().enumerate().all(|(i, b)| match i {
            8 | 13 | 18 | 23 => b == b'-',
            _ => b.is_ascii_digit() || (b'a'..=b'f').contains(&b),
        })
}

fn select(fixture: &Fixture<'_>, workspace_id: &str) -> Result<Directory, Failure> {
    check_workspace_id(workspace_id)?;
    let db = fixture.database()?;
    let (path, binding) = db.query_row(
        "SELECT w.root_path, COALESCE(b.private_specs, 0)
         FROM workspaces AS w LEFT JOIN workspace_bindings AS b ON w.id = b.workspace_id
         WHERE w.id = ?1",
        [workspace_id],
        |row| Ok((row.get::<_, String>(0)?, row.get::<_, i64>(1)?)),
    )?;
    let path = checked_path(path)?;
    let source = fixture
        .workspace_directory(Path::new(&path))?
        .ok_or("registered workspace is unavailable")?;
    let local = source.optional_subdir("openspec")?;
    // A non-canonical legacy ID cannot select a private state directory.
    if !is_canonical_uuid(workspace_id) {
        return local.ok_or_else(|| "no local OpenSpec".into());
    }
    let private = match fixture.root().optional_private_subdir("specs")? {
        Some(dir) => dir.optional_private_subdir(workspace_id)?,
        None => None,
    };
    match (local, private, binding) {
        (Some(openspec), None, 0) => Ok(openspec),
        (None, Some(private), 1) => {
            private.subdir(".git")?;
            let openspec = private.subdir("openspec")?;
            openspec.subdir("changes")?;
            openspec.subdir("specs")?;
            Ok(openspec)
        }
        _ => Err("OpenSpec is not initialized or its binding is inconsistent".into()),
    }
}

pub(super) fn read_artifact(
    fixture: &Fixture<'_>,
    request: &ArtifactRequest,
) -> Result<Payload, Failure> {
    let change = request.change.as_str();
    if !is_item(change) {
        return Err("invalid OpenSpec change".into());
    }
    let artifact = request.artifact.as_str();
    let capability = request.capability.as_deref();
    let (tail, filename) = match (artifact, capability) {
        ("proposal", None) => (None, "proposal.md"),
        ("design", None) => (None, "design.md"),
        ("tasks", None) => (None, "tasks.md"),
        ("spec_delta", Some(cap)) if is_item(cap) => (Some(cap), "spec.md"),
        _ => return Err("invalid OpenSpec artifact or capability".into()),
    };
    let change_dir = select(fixture, &request.workspace_id)?
        .subdir("changes")?
        .subdir(change)?;
    // Native OpenSpec change marker, read through the same bounded directory.
    std::str::from_utf8(&change_dir.read_file(".openspec.yaml", MAX_ARTIFACT)?)?;
    let (parent, path) = match tail {
        Some(cap) => (
            change_dir.subdir("specs")?.subdir(cap)?,
            format!("openspec/changes/{change}/specs/{cap}/{filename}"),
        ),
        None => (change_dir, format!("openspec/changes/{change}/{filename}")),
    };
    let data = parent.read_file(filename, MAX_ARTIFACT)?;
    if data.contains(&0) {
        return Err("artifact is not UTF-8 text".into());
    }
    let size_bytes = data.len();
    let mut sha256 = String::with_capacity(64);
    for byte in Sha256::digest(&data) {
        write!(sha256, "{byte:02x}")?;
    }
    Payload::object(Artifact {
        workspace_id: &request.workspace_id,
        change,
        artifact,
        capability,
        path,
        content: String::from_utf8(data)?,
        sha256,
        size_bytes,
    })
}
