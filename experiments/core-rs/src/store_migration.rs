//! Fixture-only preview of moving workspace-local Beads/OpenSpec into private storage.
use crate::{
    Failure, Payload,
    fixture::{Fixture, check_workspace_id},
    inventory::workspace_unregister_preview_counts,
};
use rusqlite::OptionalExtension;
use serde::Serialize;
use sha2::Digest;
use std::{
    fs,
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
};

const BEADS_KIND: &str = "beads";
const SPECS_KIND: &str = "specs";

#[derive(Serialize)]
struct Kind {
    kind: &'static str,
    source: String,
    target: String,
    digest: String,
}

#[derive(Serialize)]
struct Preview {
    workspace_id: String,
    root: String,
    kinds: Vec<Kind>,
}

fn regular_directory(path: &Path, label: &str) -> Result<bool, Failure> {
    let info = match fs::symlink_metadata(path) {
        Ok(info) => info,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(false),
        Err(error) => return Err(error.into()),
    };
    if !info.is_dir() {
        return Err(format!("{label} is not a real directory").into());
    }
    if info.uid() != rustix::process::getuid().as_raw() {
        return Err(format!("{label} is not owned by the current user").into());
    }
    Ok(true)
}

fn external_store_is_valid(store: &Path) -> bool {
    !store.is_symlink()
        && store.is_dir()
        && !store.join("embeddeddolt").is_symlink()
        && store.join("embeddeddolt").is_dir()
        && !store.join("config.yaml").is_symlink()
        && store.join("config.yaml").is_file()
}

fn tree_digest(root: &Path) -> Result<String, Failure> {
    let mut records: Vec<(String, String)> = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        for entry in fs::read_dir(&dir)? {
            let entry = entry?;
            let path = entry.path();
            let metadata = fs::symlink_metadata(&path)?;
            if metadata.is_dir() {
                stack.push(path);
            } else if metadata.is_file() {
                let digest = hex(&sha2::Sha256::digest(fs::read(&path)?));
                let relative = path.strip_prefix(root).map_err(|_| "digest path")?;
                records.push((relative.to_string_lossy().into_owned(), digest));
            }
        }
    }
    records.sort();
    let signature = records
        .iter()
        .map(|(path, digest)| format!("{path}\t{digest}"))
        .collect::<Vec<_>>()
        .join("\n");
    Ok(hex(&sha2::Sha256::digest(signature.as_bytes())))
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

pub(super) fn preview(fixture: &Fixture<'_>, workspace_id: &str) -> Result<Payload, Failure> {
    check_workspace_id(workspace_id)?;
    let db = fixture.database()?;
    let row = db
        .query_row(
            "SELECT id, name, root_path FROM workspaces WHERE id = ?1",
            [workspace_id],
            |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(2)?)),
        )
        .optional()?
        .ok_or("a registered workspace ID is required")?;
    let (id, root) = row;
    let counts = workspace_unregister_preview_counts(&db, &id)?;
    if counts.0 != 0 || counts.1 != 0 || counts.2 != 0 {
        return Err("workspace has active workflows".into());
    }
    let root = PathBuf::from(root);
    let state = fixture.path().join("state");
    let legacy_beads = root.join(".beads");
    let legacy_specs = root.join("openspec");
    let beads_exists = regular_directory(&legacy_beads, "the workspace .beads path")?;
    let specs_exists = regular_directory(&legacy_specs, "the workspace openspec path")?;
    if !beads_exists && !specs_exists {
        return Err("nothing to migrate: no workspace-local Beads or OpenSpec tree".into());
    }
    let target_beads = state.join("beads").join(&id);
    let target_specs = state.join("specs").join(&id);
    if target_beads.exists() && beads_exists {
        return Err("both workspace-local and external Beads stores exist".into());
    }
    if target_specs.exists() && specs_exists {
        return Err("both workspace-local and private OpenSpec trees exist".into());
    }
    if beads_exists && !external_store_is_valid(&legacy_beads) {
        return Err("the workspace-local .beads tree is not a valid Beads store".into());
    }
    let mut kinds = Vec::new();
    if beads_exists {
        kinds.push(Kind {
            kind: BEADS_KIND,
            source: legacy_beads.display().to_string(),
            target: target_beads.display().to_string(),
            digest: tree_digest(&legacy_beads)?,
        });
    }
    if specs_exists {
        kinds.push(Kind {
            kind: SPECS_KIND,
            source: legacy_specs.display().to_string(),
            target: target_specs.display().to_string(),
            digest: tree_digest(&legacy_specs)?,
        });
    }
    Payload::object(Preview {
        workspace_id: id,
        root: root.display().to_string(),
        kinds,
    })
}
