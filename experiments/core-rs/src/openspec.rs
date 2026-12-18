//! Bounded artifact reads from registered OpenSpec stores.
use std::path::PathBuf;

use rustix::io::Errno;

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::{
    Failure, Payload,
    fixture::{Directory, Fixture, check_workspace_id, checked_path, is_canonical_uuid},
};

pub(super) const MAX_ARTIFACT: u64 = 256 * 1024;
pub(super) const ARGUMENTS: &[&str] = &["workspace_id", "change", "artifact", "capability"];

#[derive(Deserialize)]
pub(super) struct ArtifactRequest {
    pub(super) workspace_id: String,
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

pub(super) fn is_item(value: &str) -> bool {
    let alnum = |b: u8| b.is_ascii_lowercase() || b.is_ascii_digit();
    value.len() <= 63
        && value.bytes().next().is_some_and(alnum)
        && value.bytes().all(|b| alnum(b) || b == b'-')
}

#[derive(Debug)]
pub(super) enum StoreError {
    Workspace,
    Inaccessible,
    Unsafe,
    Unavailable,
    Conflict,
    Incomplete,
}

fn access_error(error: Failure) -> StoreError {
    match error.downcast_ref::<Errno>().copied() {
        Some(Errno::ACCESS | Errno::PERM) => StoreError::Inaccessible,
        Some(Errno::NOTDIR | Errno::LOOP) | None => StoreError::Unsafe,
        Some(_) => StoreError::Unavailable,
    }
}

pub(super) struct Registered {
    pub(super) workspace: PathBuf,
    pub(super) source: Directory,
    binding: bool,
}

pub(super) struct Selected {
    pub(super) openspec: Directory,
    pub(super) workspace: PathBuf,
}

impl Selected {
    pub(super) fn check_native_layout(&self) -> Result<(), StoreError> {
        for name in ["changes", "specs"] {
            self.openspec
                .optional_stat_subdir(name, false)
                .map_err(access_error)?;
        }
        Ok(())
    }
}

pub(super) fn registered(
    fixture: &Fixture<'_>,
    workspace_id: &str,
) -> Result<Registered, StoreError> {
    let db = fixture.database().map_err(|_| StoreError::Workspace)?;
    registered_in(&db, workspace_id, |path| fixture.workspace_directory(path))
}

pub(super) fn registered_in(
    db: &rusqlite::Connection,
    workspace_id: &str,
    resolve: impl FnOnce(&std::path::Path) -> Result<Option<Directory>, Failure>,
) -> Result<Registered, StoreError> {
    let unavailable = |_| StoreError::Workspace;
    check_workspace_id(workspace_id).map_err(unavailable)?;
    let (path, binding) = db
        .query_row(
            "SELECT w.root_path, COALESCE(b.private_specs, 0)
         FROM workspaces AS w LEFT JOIN workspace_bindings AS b ON w.id = b.workspace_id
         WHERE w.id = ?1",
            [workspace_id],
            |row| Ok((row.get::<_, String>(0)?, row.get::<_, bool>(1)?)),
        )
        .map_err(|_| StoreError::Workspace)?;
    let workspace = PathBuf::from(checked_path(path).map_err(unavailable)?);
    let source = resolve(&workspace)
        .map_err(unavailable)?
        .ok_or(StoreError::Workspace)?;
    Ok(Registered {
        workspace,
        source,
        binding,
    })
}

fn selected(
    root: &Directory,
    state: &std::path::Path,
    workspace_id: &str,
    known: &Registered,
    metadata_only: bool,
) -> Result<Option<Selected>, StoreError> {
    let dir = |parent: &Directory, name, private| {
        if metadata_only {
            parent.optional_stat_subdir(name, private)
        } else if private {
            parent.optional_private_subdir(name)
        } else {
            parent.optional_subdir(name)
        }
        .map_err(access_error)
    };
    let local = dir(&known.source, "openspec", false)?;
    let local_home = |openspec| Selected {
        openspec,
        workspace: known.workspace.clone(),
    };
    // A non-canonical legacy ID cannot select a private state directory.
    if !is_canonical_uuid(workspace_id) {
        return local
            .map(|openspec| Some(local_home(openspec)))
            .ok_or(StoreError::Unsafe);
    }
    let private = match dir(root, "specs", true)? {
        Some(parent) => dir(&parent, workspace_id, true)?,
        None => None,
    };
    match (local, private, known.binding) {
        (Some(openspec), None, false) => Ok(Some(local_home(openspec))),
        (Some(_), _, _) => Err(StoreError::Conflict),
        (None, None, false) => Ok(None),
        (None, Some(private), true) => {
            dir(&private, ".git", false)?.ok_or(StoreError::Incomplete)?;
            let openspec = dir(&private, "openspec", false)?.ok_or(StoreError::Incomplete)?;
            dir(&openspec, "changes", false)?.ok_or(StoreError::Incomplete)?;
            dir(&openspec, "specs", false)?.ok_or(StoreError::Incomplete)?;
            Ok(Some(Selected {
                openspec,
                workspace: state.join("specs").join(workspace_id),
            }))
        }
        _ => Err(StoreError::Incomplete),
    }
}

pub(super) fn probe_store(
    root: &Directory,
    state: &std::path::Path,
    workspace_id: &str,
    known: &Registered,
) -> Result<Option<Selected>, StoreError> {
    selected(root, state, workspace_id, known, true)
}

pub(super) fn select(
    fixture: &Fixture<'_>,
    workspace_id: &str,
) -> Result<Option<Selected>, StoreError> {
    selected(
        fixture.root(),
        fixture.path(),
        workspace_id,
        &registered(fixture, workspace_id)?,
        false,
    )
}

// Live registry reuse: select the OpenSpec store for a workspace whose
// registration and directory were already resolved by the caller.
pub(super) fn select_in(
    root: &Directory,
    state: &std::path::Path,
    workspace_id: &str,
    known: &Registered,
) -> Result<Option<Selected>, StoreError> {
    selected(root, state, workspace_id, known, false)
}

pub(super) fn read_artifact(
    fixture: &Fixture<'_>,
    request: &ArtifactRequest,
) -> Result<Payload, Failure> {
    read_artifact_from(request, || select(fixture, &request.workspace_id))
}

pub(super) fn read_artifact_in(
    root: &Directory,
    state: &std::path::Path,
    known: &Registered,
    request: &ArtifactRequest,
) -> Result<Payload, Failure> {
    read_artifact_from(request, || {
        selected(root, state, &request.workspace_id, known, false)
    })
}

fn read_artifact_from(
    request: &ArtifactRequest,
    mut select_home: impl FnMut() -> Result<Option<Selected>, StoreError>,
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
    let home = select_home()
        .map_err(|_| "OpenSpec storage is unavailable or unsafe")?
        .ok_or("no OpenSpec store")?;
    let change_dir = home.openspec.subdir("changes")?.subdir(change)?;
    // Native OpenSpec change marker, read through the same bounded directory.
    std::str::from_utf8(&change_dir.read_file(".openspec.yaml", MAX_ARTIFACT)?)?;
    let capability_dir = tail
        .map(|cap| change_dir.subdir("specs")?.subdir(cap))
        .transpose()?;
    let parent = capability_dir.as_ref().unwrap_or(&change_dir);
    let path = match tail {
        Some(cap) => format!("openspec/changes/{change}/specs/{cap}/{filename}"),
        None => format!("openspec/changes/{change}/{filename}"),
    };
    let data = parent.read_file(filename, MAX_ARTIFACT)?;
    if data.contains(&0) {
        return Err("artifact is not UTF-8 text".into());
    }
    // The pinned descriptor prevents traversal into a replacement, but it
    // does not prove that the store is still selected by the registered path.
    let current = select_home()
        .map_err(|_| "OpenSpec storage changed during read")?
        .ok_or("OpenSpec storage disappeared during read")?;
    if current.workspace != home.workspace || !home.openspec.same_directory(&current.openspec)? {
        return Err("OpenSpec storage changed during read".into());
    }
    let current_change = current.openspec.subdir("changes")?.subdir(change)?;
    if !change_dir.same_directory(&current_change)? {
        return Err("OpenSpec change changed during read".into());
    }
    if let Some(cap) = tail {
        let current_parent = current_change.subdir("specs")?.subdir(cap)?;
        if !parent.same_directory(&current_parent)? {
            return Err("OpenSpec artifact directory changed during read".into());
        }
    }
    let size_bytes = data.len();
    let sha256 = crate::lower_hex(&Sha256::digest(&data));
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

// Live registry reuse: read one bounded artifact from an already-selected
// OpenSpec store. The store and workspace were resolved by the caller.
pub(super) fn read_artifact_in_store(
    home: Selected,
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
    let change_dir = home.openspec.subdir("changes")?.subdir(change)?;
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
    let sha256 = crate::lower_hex(&Sha256::digest(&data));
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn artifact_reader_rejects_replaced_store_before_return() {
        use rustix::fs::{Mode, OFlags, open};
        use std::{cell::Cell, fs};

        let temp = tempfile::tempdir().unwrap();
        let original = temp.path().join("original");
        let replacement = temp.path().join("replacement");
        for dir in [&original, &replacement] {
            let change = dir.join("changes/seed-change");
            fs::create_dir_all(&change).unwrap();
            fs::write(change.join(".openspec.yaml"), "seed: true\n").unwrap();
            fs::write(change.join("proposal.md"), "# Proposal\n").unwrap();
        }
        let request = ArtifactRequest {
            workspace_id: "00000000-0000-4000-8000-000000000000".into(),
            change: "seed-change".into(),
            artifact: "proposal".into(),
            capability: None,
        };
        let selection = |path: &std::path::Path| {
            Ok(Some(Selected {
                openspec: Directory::from_fd(
                    open(
                        path,
                        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
                        Mode::empty(),
                    )
                    .unwrap(),
                ),
                workspace: temp.path().to_owned(),
            }))
        };
        assert!(read_artifact_from(&request, || selection(&original)).is_ok());
        let calls = Cell::new(0);
        let result = read_artifact_from(&request, || {
            let previous = calls.replace(calls.get() + 1);
            selection(if previous == 0 {
                &original
            } else {
                &replacement
            })
        });
        assert!(
            result.is_err(),
            "returned data from a replaced OpenSpec store"
        );

        for nested in ["changes/seed-change", "changes/seed-change/specs/seed-cap"] {
            let change = original.join("changes/seed-change");
            let cap = change.join("specs/seed-cap");
            fs::create_dir_all(&cap).unwrap();
            fs::write(change.join(".openspec.yaml"), "seed: true\n").unwrap();
            fs::write(cap.join("spec.md"), "# Delta\n").unwrap();
            let delta = ArtifactRequest {
                workspace_id: request.workspace_id.clone(),
                change: request.change.clone(),
                artifact: "spec_delta".into(),
                capability: Some("seed-cap".into()),
            };
            assert!(read_artifact_from(&delta, || selection(&original)).is_ok());
            let target = original.join(nested);
            let saved = temp.path().join("saved");
            let calls = Cell::new(0);
            let result = read_artifact_from(&delta, || {
                if calls.replace(calls.get() + 1) == 1 {
                    fs::rename(&target, &saved).unwrap();
                    fs::create_dir_all(&cap).unwrap();
                }
                selection(&original)
            });
            assert!(result.is_err(), "returned data after replacing {nested}");
            fs::remove_dir_all(&target).unwrap();
            fs::rename(&saved, &target).unwrap();
        }
    }

    #[test]
    fn artifact_arguments_are_exactly_the_declared_set() {
        assert_eq!(
            ARGUMENTS,
            &["workspace_id", "change", "artifact", "capability"][..]
        );
        assert!(!ARGUMENTS.contains(&"limit"));
    }
}
