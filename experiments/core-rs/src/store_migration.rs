//! Bounded, read-only migration preview on private disposable fixtures.
use crate::{
    Failure, Payload,
    fixture::{Fixture, checked_path, is_canonical_uuid},
    inventory::workspace_unregister_preview_counts,
    lower_hex,
};
use rusqlite::OptionalExtension;
use rustix::{
    fs::{Dir, FileType, Mode, OFlags, ResolveFlags, Stat, fstat, openat, openat2},
    io::Errno,
    process::getuid,
};
use serde::Serialize;
use serde_json::{Serializer, ser::Formatter};
use sha2::{Digest, Sha256};
use std::{
    fmt,
    fs::File,
    io::{self, Read, Write},
    os::fd::{AsFd, AsRawFd, BorrowedFd, OwnedFd},
    path::Path,
    sync::Mutex,
};

const MAX_FILE: u64 = 8 * 1024 * 1024;
const MAX_TOTAL: u64 = 32 * 1024 * 1024;
const MAX_COUNT: usize = 4096;
const MAX_DEPTH: usize = 32;
const MAX_PATH: usize = 4096;
const MAX_PATH_TOTAL: usize = 2 * 1024 * 1024;
static PREVIEW: Mutex<()> = Mutex::new(());

#[derive(Debug)]
pub(super) struct PreviewError(&'static str);

impl fmt::Display for PreviewError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.0)
    }
}
impl std::error::Error for PreviewError {}

#[derive(Serialize)]
struct Kind {
    kind: &'static str,
    source: String,
    target: String,
    digest: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    tracked: Option<bool>,
}

#[derive(Serialize)]
struct Plan<'a> {
    workspace_id: &'a str,
    name: &'a str,
    path: &'a str,
    kinds: Vec<Kind>,
    state_dir: &'a str,
    status: &'static str,
}

// All untrusted lookup starts at the pinned fixture, never at a DB-provided
// absolute path. No link, mount traversal, or pathname reopen is allowed.
fn pin(parent: BorrowedFd<'_>, path: &Path) -> rustix::io::Result<OwnedFd> {
    openat2(
        parent,
        path,
        OFlags::PATH | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
        ResolveFlags::BENEATH | ResolveFlags::NO_SYMLINKS | ResolveFlags::NO_XDEV,
    )
}

fn optional(parent: BorrowedFd<'_>, path: &str) -> Result<Option<OwnedFd>, Failure> {
    match pin(parent, Path::new(path)) {
        Ok(fd) => Ok(Some(fd)),
        Err(Errno::NOENT) => Ok(None),
        Err(error) => Err(error.into()),
    }
}

fn owned_directory(info: &Stat) -> bool {
    FileType::from_raw_mode(info.st_mode) == FileType::Directory && info.st_uid == getuid().as_raw()
}

fn legacy(parent: BorrowedFd<'_>, name: &str) -> Result<Option<OwnedFd>, Failure> {
    let Some(fd) = optional(parent, name)? else {
        return Ok(None);
    };
    let info = fstat(&fd)?;
    let (kind, owner) = if name == ".beads" {
        (
            "the workspace .beads path is not a real directory",
            "the workspace .beads path is not owned by the current user",
        )
    } else {
        (
            "the workspace openspec path is not a real directory",
            "the workspace openspec path is not owned by the current user",
        )
    };
    if FileType::from_raw_mode(info.st_mode) != FileType::Directory {
        return Err(PreviewError(kind).into());
    }
    if info.st_uid != getuid().as_raw() {
        return Err(PreviewError(owner).into());
    }
    Ok(Some(fd))
}

fn private_directory(fd: &OwnedFd) -> Result<(), Failure> {
    let info = fstat(fd)?;
    if !owned_directory(&info) || info.st_mode & 0o077 != 0 {
        return Err("private migration fixture directory is unsafe".into());
    }
    Ok(())
}

fn target_exists(state: BorrowedFd<'_>, kind: &str, id: &str) -> Result<bool, Failure> {
    let Some(parent) = optional(state, kind)? else {
        return Ok(false);
    };
    private_directory(&parent)?;
    // The leaf is checked for presence only (including a dangling link).
    Ok(optional(parent.as_fd(), id)?.is_some())
}

fn same_version(a: &Stat, b: &Stat) -> bool {
    (
        a.st_dev,
        a.st_ino,
        a.st_uid,
        a.st_mode,
        a.st_nlink,
        a.st_size,
        a.st_mtime,
        a.st_mtime_nsec,
        a.st_ctime,
        a.st_ctime_nsec,
    ) == (
        b.st_dev,
        b.st_ino,
        b.st_uid,
        b.st_mode,
        b.st_nlink,
        b.st_size,
        b.st_mtime,
        b.st_mtime_nsec,
        b.st_ctime,
        b.st_ctime_nsec,
    )
}

#[derive(Default)]
struct Budget {
    entries: usize,
    paths: usize,
    bytes: u64,
}

fn file_digest(fd: OwnedFd, info: &Stat, budget: &mut Budget) -> Result<String, Failure> {
    let remaining = MAX_FILE.min(MAX_TOTAL - budget.bytes);
    let size = u64::try_from(info.st_size)?;
    if info.st_uid != getuid().as_raw() || info.st_nlink != 1 || size > remaining {
        return Err("expected an owned bounded single-link regular file".into());
    }
    // Reopen only this regular inode through the kernel's own pinned FD.
    let file = File::open(format!("/proc/self/fd/{}", fd.as_raw_fd()))?;
    if !same_version(info, &fstat(&file)?) {
        return Err("fixture changed before hashing".into());
    }
    let mut read = (&file).take(size + 1);
    let mut digest = Sha256::new();
    let mut buffer = [0; 8192];
    let mut bytes = 0;
    loop {
        let count = read.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        bytes += count as u64;
        digest.update(&buffer[..count]);
    }
    if bytes != size || !same_version(info, &fstat(&file)?) {
        return Err("fixture changed while hashing".into());
    }
    budget.bytes += bytes;
    Ok(lower_hex(&digest.finalize()))
}

fn tree(
    fd: &OwnedFd,
    prefix: &str,
    depth: usize,
    beads: bool,
    budget: &mut Budget,
    records: &mut Vec<(String, String)>,
) -> Result<(), Failure> {
    let before = fstat(fd)?;
    if !owned_directory(&before) || depth > MAX_DEPTH {
        return Err("expected an owned bounded migration fixture tree".into());
    }
    // Open "." on the pinned directory, not its original name.
    let readable = openat(
        fd,
        ".",
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    let (mut embedded, mut config) = (false, false);
    for entry in Dir::read_from(&readable)? {
        let entry = entry?;
        let name = entry.file_name().to_str()?;
        if matches!(name, "." | "..") {
            continue;
        }
        let relative = if prefix.is_empty() {
            name.to_owned()
        } else {
            format!("{prefix}/{name}")
        };
        budget.entries += 1;
        budget.paths += relative.len();
        if budget.entries > MAX_COUNT
            || budget.paths > MAX_PATH_TOTAL
            || relative.len() > MAX_PATH
            || name.chars().any(char::is_control)
        {
            return Err("migration preview fixture metadata limit exceeded".into());
        }
        let child = pin(fd.as_fd(), Path::new(name))?;
        let info = fstat(&child)?;
        match FileType::from_raw_mode(info.st_mode) {
            FileType::Directory => {
                tree(&child, &relative, depth + 1, false, budget, records)?;
                embedded |= name == "embeddeddolt";
            }
            FileType::RegularFile => {
                records.push((relative, file_digest(child, &info, budget)?));
                config |= name == "config.yaml";
            }
            _ => {
                return Err(
                    "migration preview requires a tree of real directories and regular files"
                        .into(),
                );
            }
        }
    }
    if !same_version(&before, &fstat(fd)?) {
        return Err("fixture changed while enumerating its tree".into());
    }
    if beads && !(embedded && config) {
        return Err(
            PreviewError("the workspace-local .beads tree is not a valid Beads store").into(),
        );
    }
    Ok(())
}

fn tree_digest(fd: &OwnedFd, beads: bool, budget: &mut Budget) -> Result<String, Failure> {
    let mut records = Vec::new();
    tree(fd, "", 0, beads, budget, &mut records)?;
    records.sort_unstable();
    let mut signature = Sha256::new();
    for (index, (path, digest)) in records.iter().enumerate() {
        if index != 0 {
            if records[index - 1].0 == *path {
                return Err("duplicate path in migration preview fixture tree".into());
            }
            signature.update(b"\n");
        }
        signature.update(path);
        signature.update(b"\t");
        signature.update(digest);
    }
    Ok(lower_hex(&signature.finalize()))
}

// Match json.dumps(..., sort_keys=True) for the canonical Python plan digest.
struct PythonJson;
impl Formatter for PythonJson {
    fn begin_array_value<W: ?Sized + Write>(
        &mut self,
        writer: &mut W,
        first: bool,
    ) -> io::Result<()> {
        if first {
            Ok(())
        } else {
            writer.write_all(b", ")
        }
    }
    fn begin_object_key<W: ?Sized + Write>(
        &mut self,
        writer: &mut W,
        first: bool,
    ) -> io::Result<()> {
        self.begin_array_value(writer, first)
    }
    fn begin_object_value<W: ?Sized + Write>(&mut self, writer: &mut W) -> io::Result<()> {
        writer.write_all(b": ")
    }
    fn write_string_fragment<W: ?Sized + Write>(
        &mut self,
        writer: &mut W,
        text: &str,
    ) -> io::Result<()> {
        for code in text.encode_utf16() {
            if code < 0x7f {
                writer.write_all(&[code as u8])?;
            } else {
                write!(writer, "\\u{code:04x}")?;
            }
        }
        Ok(())
    }
}

fn signature(plan: &Plan<'_>, root: &Stat) -> Result<String, Failure> {
    let mut value = serde_json::to_value((plan, plan.name, root.st_dev, root.st_ino))?;
    value.sort_all_objects();
    let mut serialized = Vec::new();
    value.serialize(&mut Serializer::with_formatter(&mut serialized, PythonJson))?;
    Ok(lower_hex(&Sha256::digest(serialized)))
}

pub(super) fn validate_workspace_id(workspace_id: &str) -> Result<(), PreviewError> {
    if !is_canonical_uuid(workspace_id) {
        return Err(PreviewError(
            "a canonical registered workspace ID is required",
        ));
    }
    Ok(())
}

pub(super) fn preview(fixture: &Fixture<'_>, workspace_id: &str) -> Result<Payload, Failure> {
    validate_workspace_id(workspace_id)?;
    let _guard = PREVIEW
        .try_lock()
        .map_err(|_| "migration preview is busy")?;
    let db = fixture.database()?;
    db.execute_batch("BEGIN")?;
    let (name, path, private_specs): (String, String, bool) = db
        .query_row(
            "SELECT w.name, w.root_path, COALESCE(b.private_specs, 0)
         FROM workspaces AS w LEFT JOIN workspace_bindings AS b ON b.workspace_id = w.id
         WHERE w.id = ?1",
            [workspace_id],
            |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
        )
        .optional()?
        .ok_or(PreviewError("a registered workspace ID is required"))?;
    if workspace_unregister_preview_counts(&db, workspace_id)? != (0, 0, 0) {
        return Err(PreviewError("workspace has active workflows").into());
    }
    if path.len() > MAX_PATH || name.len() > 1024 {
        return Err("migration preview fixture metadata limit exceeded".into());
    }
    let path = checked_path(path)?;
    let root = Path::new(&path);
    let relative = root
        .strip_prefix(fixture.path())
        .map_err(|_| "workspace is outside the private fixture")?;
    if relative.as_os_str().is_empty() {
        return Err("workspace must be below the private fixture".into());
    }
    let state_path = fixture.path().join("state");
    if root.starts_with(&state_path) || state_path.starts_with(root) {
        return Err(PreviewError("workspace and private state must not overlap").into());
    }
    let base = fixture.root().fd();
    let source = pin(base, relative)?;
    let root_info = fstat(&source)?;
    if !owned_directory(&root_info) {
        return Err("expected an owned registered workspace directory".into());
    }
    let beads = legacy(source.as_fd(), ".beads")?;
    let specs = legacy(source.as_fd(), "openspec")?;
    if beads.is_none() && specs.is_none() {
        return Err(
            PreviewError("nothing to migrate: no workspace-local Beads or OpenSpec tree").into(),
        );
    }
    let state = pin(base, Path::new("state"))?;
    private_directory(&state)?;
    if beads.is_some() && target_exists(state.as_fd(), "beads", workspace_id)? {
        return Err(PreviewError("both workspace-local and external Beads stores exist").into());
    }
    if specs.is_some() {
        if target_exists(state.as_fd(), "specs", workspace_id)? {
            return Err(
                PreviewError("both workspace-local and private OpenSpec trees exist").into(),
            );
        }
        // Python's select returns the local source only when no private binding exists.
        if private_specs {
            return Err(PreviewError("OpenSpec storage is conflict for this workspace").into());
        }
    }
    let mut kinds = Vec::new();
    let mut budget = Budget::default();
    for (fd, kind, legacy_name, tracked) in [
        (beads.as_ref(), "beads", ".beads", None),
        (specs.as_ref(), "specs", "openspec", Some(true)),
    ] {
        if let Some(fd) = fd {
            kinds.push(Kind {
                kind,
                source: root
                    .join(legacy_name)
                    .to_str()
                    .ok_or("invalid fixture path")?
                    .into(),
                target: state_path
                    .join(kind)
                    .join(workspace_id)
                    .to_str()
                    .ok_or("invalid fixture path")?
                    .into(),
                digest: tree_digest(fd, kind == "beads", &mut budget)?,
                tracked,
            });
        }
    }
    if !same_version(&root_info, &fstat(pin(base, relative)?)?) {
        return Err("registered fixture changed during migration preview".into());
    }
    let plan = Plan {
        workspace_id,
        name: &name,
        path: &path,
        kinds,
        state_dir: state_path.to_str().ok_or("invalid fixture path")?,
        status: "previewed",
    };
    let digest = signature(&plan, &root_info)?;
    let mut result = serde_json::to_value(plan)?;
    result
        .as_object_mut()
        .ok_or("invalid migration plan")?
        .insert("preview_sha256".into(), digest.into());
    Payload::object(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_hash_serialization_preserves_ascii_escapes_and_spacing() -> Result<(), Failure> {
        let mut value = serde_json::json!([{"z": "Ё 🌿\u{7f}", "a": "tab\t\\\""}, true, 7]);
        value.sort_all_objects();
        let mut bytes = Vec::new();
        value.serialize(&mut Serializer::with_formatter(&mut bytes, PythonJson))?;
        assert_eq!(
            String::from_utf8(bytes)?,
            r#"[{"a": "tab\t\\\"", "z": "\u0401 \ud83c\udf3f\u007f"}, true, 7]"#
        );
        Ok(())
    }
}
