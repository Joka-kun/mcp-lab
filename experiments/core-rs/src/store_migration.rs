//! Bounded, read-only migration preview on private disposable fixtures.
use crate::{
    Failure, Payload,
    fixture::{
        CLOSED_TREE, Directory, Fixture, checked_path, is_canonical_uuid, same_file_version,
    },
    inventory::workspace_unregister_preview_counts,
    lower_hex,
};
use rusqlite::OptionalExtension;
use rustix::{
    fs::{Dir, FileType, Mode, OFlags, Stat, fchmod, fstat, fsync, mkdirat, openat, openat2},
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
    path::{Component, Path},
    sync::Mutex,
};

const MAX_FILE: u64 = 8 * 1024 * 1024;
const MAX_TOTAL: u64 = 32 * 1024 * 1024;
const MAX_COUNT: usize = 4096;
const MAX_DEPTH: usize = 32;
const MAX_PATH: usize = 4096;
const MAX_PATH_TOTAL: usize = 2 * 1024 * 1024;
const READ_DIRECTORY: OFlags = OFlags::RDONLY
    .union(OFlags::DIRECTORY)
    .union(OFlags::NOFOLLOW)
    .union(OFlags::CLOEXEC);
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
        CLOSED_TREE,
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

#[derive(Default)]
struct Budget {
    entries: usize,
    paths: usize,
    bytes: u64,
}

fn file_digest(fd: OwnedFd, info: &Stat, budget: &mut Budget) -> Result<String, Failure> {
    let remaining = MAX_FILE.min(MAX_TOTAL - budget.bytes);
    let size = u64::try_from(info.st_size)?;
    if info.st_uid != getuid().as_raw()
        || info.st_nlink != 1
        || size > remaining
        || info.st_mode & 0o7000 != 0
    {
        return Err("expected an owned bounded single-link regular file".into());
    }
    // Reopen only this regular inode through the kernel's own pinned FD.
    let file = File::open(format!("/proc/self/fd/{}", fd.as_raw_fd()))?;
    if !same_file_version(info, &fstat(&file)?) {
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
    if bytes != size || !same_file_version(info, &fstat(&file)?) {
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
    if !owned_directory(&before) || before.st_mode & 0o7000 != 0 || depth > MAX_DEPTH {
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
        account_path(budget, &relative, name)?;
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
    if !same_file_version(&before, &fstat(fd)?) {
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

fn account_path(budget: &mut Budget, relative: &str, name: &str) -> Result<(), Failure> {
    budget.entries += 1;
    budget.paths += relative.len();
    if budget.entries > MAX_COUNT
        || budget.paths > MAX_PATH_TOTAL
        || relative.len() > MAX_PATH
        || name.chars().any(char::is_control)
    {
        return Err("migration preview fixture metadata limit exceeded".into());
    }
    Ok(())
}

pub(super) fn tree_digest_path(
    fixture: &Fixture<'_>,
    path: &Path,
    beads: bool,
) -> Result<String, Failure> {
    let relative = path
        .strip_prefix(fixture.path())
        .map_err(|_| "migration path is outside the private fixture")?;
    if relative.as_os_str().is_empty() {
        return Err("migration path must be below the private fixture".into());
    }
    let fd = pin(fixture.root().fd(), relative)?;
    let mut budget = Budget::default();
    tree_digest(&fd, beads, &mut budget)
}

fn ensure_private_child(parent: &Directory, name: &str) -> Result<Directory, Failure> {
    match mkdirat(parent.fd(), name, Mode::from_raw_mode(0o700)) {
        Ok(()) | Err(Errno::EXIST) => (),
        Err(error) => return Err(error.into()),
    }
    let fd = openat2(
        parent.fd(),
        Path::new(name),
        READ_DIRECTORY,
        Mode::empty(),
        CLOSED_TREE,
    )?;
    let directory = Directory::from_fd(fd);
    let info = fstat(directory.fd())?;
    if !owned_directory(&info) || info.st_mode & 0o077 != 0 {
        return Err("private migration target directory is unsafe".into());
    }
    Ok(directory)
}

fn ensure_private_chain(fixture: &Fixture<'_>, relative: &Path) -> Result<Directory, Failure> {
    let mut current = fixture.root().closed_subdir(Path::new("."))?;
    for component in relative.components() {
        let Component::Normal(part) = component else {
            return Err("migration target path is not canonical".into());
        };
        let name = part
            .to_str()
            .ok_or("migration target path is not valid UTF-8")?;
        if name.is_empty() || name.chars().any(char::is_control) {
            return Err("migration target path contains an invalid component".into());
        }
        current = ensure_private_child(&current, name)?;
    }
    Ok(current)
}

fn copy_regular(
    source: &OwnedFd,
    info: &Stat,
    target: &Directory,
    name: &str,
    budget: &mut Budget,
) -> Result<(), Failure> {
    let size = u64::try_from(info.st_size)?;
    let remaining = MAX_TOTAL.saturating_sub(budget.bytes);
    if info.st_uid != getuid().as_raw()
        || info.st_nlink != 1
        || size > MAX_FILE.min(remaining)
        || info.st_mode & 0o7000 != 0
    {
        return Err("expected an owned bounded single-link regular file".into());
    }

    // Reopen the pinned inode, never the source pathname.
    let input_file = File::open(format!("/proc/self/fd/{}", source.as_raw_fd()))?;
    if !same_file_version(info, &fstat(&input_file)?) {
        return Err("fixture changed before copying".into());
    }
    let fd = openat(
        target.fd(),
        name,
        OFlags::WRONLY
            .union(OFlags::CREATE)
            .union(OFlags::EXCL)
            .union(OFlags::NOFOLLOW)
            .union(OFlags::CLOEXEC),
        Mode::from_raw_mode(0o600),
    )?;
    let mut output = File::from(fd);
    let mut input = (&input_file).take(size + 1);
    let mut buffer = [0; 8192];
    let mut bytes = 0u64;
    loop {
        let count = input.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        bytes += count as u64;
        if bytes > size {
            return Err("fixture grew while copying".into());
        }
        output.write_all(&buffer[..count])?;
    }
    if bytes != size
        || !same_file_version(info, &fstat(&input_file)?)
        || !same_file_version(info, &fstat(source)?)
    {
        return Err("fixture changed while copying".into());
    }
    output.sync_all()?;
    fchmod(&output, Mode::from_raw_mode(info.st_mode & 0o777))?;
    output.sync_all()?;
    budget.bytes += bytes;
    Ok(())
}

fn copy_directory(
    source: &OwnedFd,
    target: &Directory,
    prefix: &str,
    depth: usize,
    budget: &mut Budget,
) -> Result<(), Failure> {
    let before = fstat(source)?;
    if !owned_directory(&before) || before.st_mode & 0o7000 != 0 || depth > MAX_DEPTH {
        return Err("expected an owned bounded migration fixture tree".into());
    }
    let readable = openat(
        source,
        ".",
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    for entry in Dir::read_from(&readable)? {
        let entry = entry?;
        let name = entry
            .file_name()
            .to_str()
            .map_err(|_| "migration path is not valid UTF-8")?;
        if matches!(name, "." | "..") {
            continue;
        }
        let relative = if prefix.is_empty() {
            name.to_owned()
        } else {
            format!("{prefix}/{name}")
        };
        account_path(budget, &relative, name)?;
        let child = pin(source.as_fd(), Path::new(name))?;
        let info = fstat(&child)?;
        match FileType::from_raw_mode(info.st_mode) {
            FileType::Directory => {
                if !owned_directory(&info) || info.st_mode & 0o7000 != 0 {
                    return Err("migration directory is not owned or has special mode bits".into());
                }
                mkdirat(target.fd(), name, Mode::from_raw_mode(0o700))?;
                let fd = openat2(
                    target.fd(),
                    Path::new(name),
                    READ_DIRECTORY,
                    Mode::empty(),
                    CLOSED_TREE,
                )?;
                let destination = Directory::from_fd(fd);
                copy_directory(&child, &destination, &relative, depth + 1, budget)?;
            }
            FileType::RegularFile => copy_regular(&child, &info, target, name, budget)?,
            _ => {
                return Err(
                    "migration copy requires real directories and regular files only".into(),
                );
            }
        }
    }
    if !same_file_version(&before, &fstat(source)?) {
        return Err("fixture changed while copying its tree".into());
    }
    fchmod(target.fd(), Mode::from_raw_mode(before.st_mode & 0o777))?;
    fsync(target.fd())?;
    Ok(())
}

pub(super) fn copy_tree_path(
    fixture: &Fixture<'_>,
    source: &Path,
    target: &Path,
    beads: bool,
    expected_digest: &str,
) -> Result<(), Failure> {
    let source_relative = source
        .strip_prefix(fixture.path())
        .map_err(|_| "migration source is outside the private fixture")?;
    let source_fd = pin(fixture.root().fd(), source_relative)?;
    let mut before_budget = Budget::default();
    if tree_digest(&source_fd, beads, &mut before_budget)? != expected_digest {
        return Err("migration source changed after preview".into());
    }

    let target_relative = target
        .strip_prefix(fixture.path())
        .map_err(|_| "migration target is outside the private fixture")?;
    let parent_relative = target_relative
        .parent()
        .ok_or("migration target has no parent")?;
    let name = target_relative
        .file_name()
        .and_then(|part| part.to_str())
        .ok_or("migration target has an invalid name")?;
    if name.is_empty() || matches!(name, "." | "..") || name.chars().any(char::is_control) {
        return Err("migration target has an invalid name".into());
    }
    let parent = ensure_private_chain(fixture, parent_relative)?;
    mkdirat(parent.fd(), name, Mode::from_raw_mode(0o700))?;

    let result = (|| -> Result<(), Failure> {
        let fd = openat2(
            parent.fd(),
            Path::new(name),
            READ_DIRECTORY,
            Mode::empty(),
            CLOSED_TREE,
        )?;
        let destination = Directory::from_fd(fd);
        let mut copy_budget = Budget::default();
        copy_directory(&source_fd, &destination, "", 0, &mut copy_budget)?;

        let staged_fd = pin(parent.fd(), Path::new(name))?;
        let mut staged_budget = Budget::default();
        let staged_digest = tree_digest(&staged_fd, beads, &mut staged_budget)?;
        let mut after_budget = Budget::default();
        let source_digest = tree_digest(&source_fd, beads, &mut after_budget)?;
        if staged_digest != expected_digest || source_digest != expected_digest {
            return Err("migration source changed or staged copy differs from preview".into());
        }
        fsync(parent.fd())?;
        Ok(())
    })();
    if result.is_err() {
        let _ = std::fs::remove_dir_all(target);
    }
    result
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
    if !same_file_version(&root_info, &fstat(pin(base, relative)?)?) {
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

    #[test]
    fn rooted_copy_preserves_regular_files_and_rejects_nested_symlinks() -> Result<(), Failure> {
        use std::os::unix::fs::{PermissionsExt, symlink};

        let root = std::env::temp_dir().join(format!(
            "mcp-lab-rooted-migration-{}",
            uuid::Uuid::new_v4().simple()
        ));
        std::fs::create_dir(&root)?;
        std::fs::set_permissions(&root, std::fs::Permissions::from_mode(0o700))?;
        let source = root.join("source");
        std::fs::create_dir(&source)?;
        std::fs::set_permissions(&source, std::fs::Permissions::from_mode(0o700))?;
        let nested = source.join("nested");
        std::fs::create_dir(&nested)?;
        std::fs::write(nested.join("a.md"), b"bounded migration fixture")?;

        let result = (|| -> Result<(), Failure> {
            let fixture = Fixture::open(&root, true)?;
            let digest = tree_digest_path(&fixture, &source, false)?;
            let target = root.join("state/specs/staged/openspec");
            copy_tree_path(&fixture, &source, &target, false, &digest)?;
            assert_eq!(
                std::fs::read(target.join("nested/a.md"))?,
                b"bounded migration fixture"
            );

            let outside = root.join("outside.txt");
            std::fs::write(&outside, b"must not be copied")?;
            symlink(&outside, nested.join("leak.txt"))?;
            assert!(tree_digest_path(&fixture, &source, false).is_err());
            let blocked = root.join("state/specs/staged/blocked");
            assert!(copy_tree_path(&fixture, &source, &blocked, false, &digest).is_err());
            assert!(!blocked.exists());

            let source_fd = pin(fixture.root().fd(), Path::new("source"))?;
            let parent = ensure_private_chain(&fixture, Path::new("state/specs/staged"))?;
            mkdirat(parent.fd(), "direct", Mode::from_raw_mode(0o700))?;
            let target_fd = openat2(
                parent.fd(),
                Path::new("direct"),
                READ_DIRECTORY,
                Mode::empty(),
                CLOSED_TREE,
            )?;
            let destination = Directory::from_fd(target_fd);
            let mut budget = Budget::default();
            assert!(copy_directory(&source_fd, &destination, "", 0, &mut budget).is_err());
            drop(destination);
            assert_eq!(std::fs::read(&outside)?, b"must not be copied");
            let _ = std::fs::remove_dir_all(root.join("state/specs/staged/direct"));
            Ok(())
        })();
        let _ = std::fs::remove_dir_all(&root);
        result
    }

    #[test]
    fn rooted_digest_rejects_oversized_files() -> Result<(), Failure> {
        use std::os::unix::fs::PermissionsExt;

        let root = std::env::temp_dir().join(format!(
            "mcp-lab-migration-size-{}",
            uuid::Uuid::new_v4().simple()
        ));
        std::fs::create_dir(&root)?;
        std::fs::set_permissions(&root, std::fs::Permissions::from_mode(0o700))?;
        let source = root.join("source");
        std::fs::create_dir(&source)?;
        let result = (|| -> Result<(), Failure> {
            let file = std::fs::File::create(source.join("large.bin"))?;
            file.set_len(MAX_FILE + 1)?;
            let fixture = Fixture::open(&root, true)?;
            assert!(tree_digest_path(&fixture, &source, false).is_err());
            Ok(())
        })();
        let _ = std::fs::remove_dir_all(&root);
        result
    }
}
