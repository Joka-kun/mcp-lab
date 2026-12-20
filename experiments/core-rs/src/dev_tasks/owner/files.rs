//! No-follow, single-filesystem operations inside the operator's private fixture.
use super::super::StoreLock;
use crate::{
    Failure,
    fixture::{CLOSED_TREE, Directory},
};
use rustix::{
    fs::{self, FileType, Mode, OFlags},
    io::Errno,
    process::getuid,
};
use std::{
    fs::File,
    io::{Read, Write},
    path::Path,
};
use uuid::Uuid;

const PRIVATE_FILE: Mode = Mode::from_raw_mode(0o600);
const PRIVATE_DIR: Mode = Mode::from_raw_mode(0o700);
const WRITE_FLAGS: OFlags = OFlags::WRONLY
    .union(OFlags::CREATE)
    .union(OFlags::EXCL)
    .union(OFlags::CLOEXEC)
    .union(OFlags::NOFOLLOW)
    .union(OFlags::NONBLOCK);

pub(in crate::dev_tasks) fn lock(
    parent: &Directory,
    name: &str,
    exclusive: bool,
    create: bool,
) -> Result<StoreLock, Failure> {
    let mut flags = OFlags::RDONLY | OFlags::CLOEXEC | OFlags::NOFOLLOW | OFlags::NONBLOCK;
    if create {
        flags |= OFlags::CREATE;
    }
    let file = File::from(fs::openat2(
        parent.fd(),
        name,
        flags,
        if create { PRIVATE_FILE } else { Mode::empty() },
        CLOSED_TREE,
    )?);
    let st = fs::fstat(&file)?;
    if FileType::from_raw_mode(st.st_mode) != FileType::RegularFile
        || st.st_mode & 0o7777 != 0o600
        || st.st_uid != getuid().as_raw()
        || st.st_nlink != 1
    {
        return Err("invalid coordination file".into());
    }
    if exclusive {
        file.try_lock()?;
    } else {
        file.try_lock_shared()?;
    }
    let guard = StoreLock(file);
    let current = fs::fstat(parent.entry_fd(name)?)?;
    if (st.st_dev, st.st_ino) != (current.st_dev, current.st_ino) {
        return Err("coordination file changed".into());
    }
    Ok(guard)
}

#[cfg(test)]
#[test]
fn coordination_lock_releases_despite_duplicate_descriptor() -> Result<(), Failure> {
    let home = tempfile::tempdir()?;
    let root = Directory::from_fd(fs::open(
        home.path(),
        OFlags::PATH | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
    )?);
    let held = lock(&root, ".lock", true, true)?;
    let duplicate = held.0.try_clone()?;
    assert!(lock(&root, ".lock", true, false).is_err());
    drop(held);
    let next = lock(&root, ".lock", true, false)?;
    drop(duplicate);
    assert!(lock(&root, ".lock", true, false).is_err());
    drop(next);
    Ok(())
}

pub(in crate::dev_tasks) fn private(parent: &Directory, name: &str) -> Result<Directory, Failure> {
    let dir = parent.closed_subdir(Path::new(name))?;
    let st = fs::fstat(dir.fd())?;
    if st.st_uid != getuid().as_raw() || st.st_mode & 0o7777 != 0o700 {
        return Err("expected private directory".into());
    }
    Ok(dir)
}

pub(in crate::dev_tasks) fn mkdir(parent: &Directory, name: &str) -> Result<Directory, Failure> {
    fs::mkdirat(parent.fd(), name, PRIVATE_DIR)?;
    private(parent, name)
}

pub(in crate::dev_tasks) fn ensure(parent: &Directory, name: &str) -> Result<Directory, Failure> {
    match fs::mkdirat(parent.fd(), name, PRIVATE_DIR) {
        Ok(()) | Err(Errno::EXIST) => private(parent, name),
        Err(e) => Err(e.into()),
    }
}

pub(super) fn write(parent: &Directory, name: &str, bytes: &[u8]) -> Result<(), Failure> {
    let mut out = File::from(fs::openat(parent.fd(), name, WRITE_FLAGS, PRIVATE_FILE)?);
    out.write_all(bytes)?;
    out.sync_all()?;
    fs::fsync(parent.fd())?;
    Ok(())
}

pub(super) fn names(dir: &Directory) -> Result<Vec<String>, Failure> {
    let mut result = Vec::new();
    for entry in dir.entries()? {
        let entry = entry?;
        let name = entry.file_name().to_str()?;
        if name == "." || name == ".." {
            continue;
        }
        if result.len() >= 16_384 || name.chars().any(|c| c.is_control()) {
            return Err("invalid or oversized directory".into());
        }
        result.push(name.to_owned());
    }
    result.sort_unstable();
    Ok(result)
}

// Writable native binds must not contain links to external files, mounts,
// devices or foreign owners. Bound depth and total work before traversal.
pub(super) fn validate_tree(root: &Directory) -> Result<(), Failure> {
    fn check(dir: &Directory, depth: u8, left: &mut u32) -> Result<(), Failure> {
        if depth > 40 {
            return Err("tree too deep".into());
        }
        for name in names(dir)? {
            *left = left.checked_sub(1).ok_or("too many entries")?;
            let entry = fs::openat2(
                dir.fd(),
                &name,
                OFlags::PATH | OFlags::CLOEXEC,
                Mode::empty(),
                CLOSED_TREE,
            )?;
            let st = fs::fstat(entry)?;
            if st.st_uid != getuid().as_raw() || st.st_mode & 0o7000 != 0 {
                return Err("insecure tree entry".into());
            }
            match FileType::from_raw_mode(st.st_mode) {
                FileType::RegularFile if st.st_nlink == 1 => (),
                FileType::Directory => {
                    check(&dir.closed_subdir(Path::new(&name))?, depth + 1, left)?
                }
                _ => return Err("unexpected tree entry".into()),
            }
        }
        Ok(())
    }
    check(root, 0, &mut 32_768)
}

// Cleanup is restricted to freshly generated private staging directories.
// Once exchange has run the directory is the rollback generation, never scratch.
pub(in crate::dev_tasks) struct Stage<'a> {
    pub dir: Directory,
    pub name: String,
    parent: &'a Directory,
    temporary: bool,
}

impl<'a> Stage<'a> {
    pub fn new(parent: &'a Directory, prefix: &str) -> Result<Self, Failure> {
        let name = format!("{prefix}{}", Uuid::new_v4().simple());
        Ok(Self {
            dir: mkdir(parent, &name)?,
            name,
            parent,
            temporary: true,
        })
    }

    pub fn publish(&mut self, final_name: &str) -> Result<(), Failure> {
        fs::renameat_with(
            self.parent.fd(),
            &self.name,
            self.parent.fd(),
            final_name,
            fs::RenameFlags::NOREPLACE,
        )?;
        self.temporary = false;
        fs::fsync(self.parent.fd())?;
        Ok(())
    }

    pub fn exchange(&mut self, active: &str) -> Result<(), Failure> {
        fs::renameat_with(
            self.parent.fd(),
            &self.name,
            self.parent.fd(),
            active,
            fs::RenameFlags::EXCHANGE,
        )?;
        self.temporary = false;
        Ok(())
    }
}
impl Drop for Stage<'_> {
    fn drop(&mut self) {
        if self.temporary
            && self
                .parent
                .subdir(&self.name)
                .and_then(|current| current.same_directory(&self.dir))
                .unwrap_or(false)
        {
            use std::os::fd::AsRawFd;
            let name = format!(
                "/proc/self/fd/{}/{}",
                self.parent.fd().as_raw_fd(),
                self.name
            );
            let _ = std::fs::remove_dir_all(name);
        }
    }
}

const MAX_BYTES: u64 = 512 << 20;

fn copy_observed(input: &mut impl Read, output: &mut impl Write, size: u64) -> Result<(), Failure> {
    if size > MAX_BYTES {
        return Err("file exceeds staging size limit".into());
    }
    // A growing file is already an invalid snapshot. One extra byte is
    // sufficient to detect it, without filling the staging filesystem.
    let bytes = std::io::copy(&mut input.take(size + 1), output)?;
    if bytes != size {
        return Err("file changed while staging".into());
    }
    Ok(())
}

pub(in crate::dev_tasks) fn copy_file(
    source: &Directory,
    name: &str,
    dest: &Directory,
    target: &str,
) -> Result<(), Failure> {
    let mut input = source.open_file(name, MAX_BYTES)?;
    let before = fs::fstat(&input)?;
    let mut output = File::from(fs::openat(dest.fd(), target, WRITE_FLAGS, PRIVATE_FILE)?);
    copy_observed(&mut input, &mut output, u64::try_from(before.st_size)?)?;
    if !crate::fixture::same_file_version(&before, &fs::fstat(&input)?) {
        return Err("file changed while staging".into());
    }
    output.sync_all()?;
    Ok(())
}

pub(in crate::dev_tasks) fn space(parent: &Directory, bytes: u64) -> Result<(), Failure> {
    let usage = fs::fstatvfs(parent.fd())?;
    if bytes > MAX_BYTES
        || usage.f_bavail.saturating_mul(usage.f_frsize) < bytes.saturating_add(64 << 20)
    {
        return Err(super::err(
            "insufficient space or oversized disposable state",
        ));
    }
    Ok(())
}

// Every recursive caller validates the whole closed source before the first
// descent. Never open symlinks, crossing mounts or overwriting destinations.
pub(in crate::dev_tasks) fn size(dir: &Directory) -> Result<u64, Failure> {
    let mut count = 0u64;
    for name in names(dir)? {
        let st = fs::fstat(dir.entry_fd(&name)?)?;
        let n = if FileType::from_raw_mode(st.st_mode) == FileType::Directory {
            size(&dir.closed_subdir(Path::new(&name))?)?
        } else {
            u64::try_from(st.st_size)?
        };
        count = count.checked_add(n).ok_or("state too large")?;
    }
    Ok(count)
}

pub(in crate::dev_tasks) fn copy(
    source: &Directory,
    dest: &Directory,
    skip_runtime: bool,
) -> Result<(), Failure> {
    for name in names(source)? {
        if skip_runtime && name == "runtime" {
            continue;
        }
        let st = fs::fstat(source.entry_fd(&name)?)?;
        if FileType::from_raw_mode(st.st_mode) == FileType::Directory {
            copy(
                &source.closed_subdir(Path::new(&name))?,
                &mkdir(dest, &name)?,
                skip_runtime,
            )?;
        } else {
            copy_file(source, &name, dest, &name)?;
        }
    }
    fs::fsync(dest.fd())?;
    Ok(())
}

// Bound the bytes actually hashed, not just the earlier metadata snapshot.
fn hash_observed(input: &mut impl Read, size: u64, remaining: &mut u64) -> Result<String, Failure> {
    let next = remaining.checked_sub(size).ok_or("inventory limit")?;
    let limit = size.checked_add(1).ok_or("inventory limit")?;
    let mut bounded = input.take(limit);
    let digest = crate::lab::hash_reader(&mut bounded)?;
    if limit - bounded.limit() != size {
        return Err("file changed while hashing inventory".into());
    }
    *remaining = next;
    Ok(digest)
}

pub(in crate::dev_tasks) fn inventory(dir: &Directory) -> Result<serde_json::Value, Failure> {
    use std::os::fd::AsRawFd;

    fn walk(
        dir: &Directory,
        prefix: &str,
        depth: u8,
        entries: &mut u32,
        remaining: &mut u64,
        out: &mut super::Args,
    ) -> Result<(), Failure> {
        if depth > 40 {
            return Err("tree too deep".into());
        }
        let directory_before = fs::fstat(dir.fd())?;
        for name in names(dir)? {
            *entries = entries.checked_sub(1).ok_or("too many entries")?;
            let path = format!("{prefix}{name}");
            let entry = fs::openat2(
                dir.fd(),
                &name,
                OFlags::PATH | OFlags::CLOEXEC,
                Mode::empty(),
                CLOSED_TREE,
            )?;
            let before = fs::fstat(&entry)?;
            if before.st_uid != getuid().as_raw() || before.st_mode & 0o7000 != 0 {
                return Err("insecure tree entry".into());
            }
            match FileType::from_raw_mode(before.st_mode) {
                FileType::Directory => walk(
                    &Directory::from_fd(entry),
                    &format!("{path}/"),
                    depth + 1,
                    entries,
                    remaining,
                    out,
                )?,
                FileType::RegularFile if before.st_nlink == 1 => {
                    let size = u64::try_from(before.st_size)?;
                    if size > *remaining {
                        return Err("inventory limit".into());
                    }
                    // Reopen only the already verified regular inode, not a
                    // mutable name that could now refer to a different file.
                    let mut file = File::open(format!("/proc/self/fd/{}", entry.as_raw_fd()))?;
                    if !crate::fixture::same_file_version(&before, &fs::fstat(&file)?) {
                        return Err("file changed while hashing inventory".into());
                    }
                    let digest = hash_observed(&mut file, size, remaining)?;
                    if !crate::fixture::same_file_version(&before, &fs::fstat(&file)?) {
                        return Err("file changed while hashing inventory".into());
                    }
                    out.insert(path, digest.into());
                }
                _ => return Err("unexpected tree entry".into()),
            }
        }
        if !crate::fixture::same_file_version(&directory_before, &fs::fstat(dir.fd())?) {
            return Err("directory changed while hashing inventory".into());
        }
        Ok(())
    }

    // One descriptor-relative walk validates entries and enforces the total
    // budget as they are hashed; avoid the two redundant preflight walks.
    let mut out = super::Args::new();
    let mut remaining = MAX_BYTES;
    walk(dir, "", 0, &mut 32_768, &mut remaining, &mut out)?;
    Ok(serde_json::Value::Object(out))
}

pub(super) fn sync_tree(dir: &Directory) -> Result<(), Failure> {
    for name in names(dir)? {
        let st = fs::fstat(dir.entry_fd(&name)?)?;
        if FileType::from_raw_mode(st.st_mode) == FileType::Directory {
            sync_tree(&dir.closed_subdir(Path::new(&name))?)?;
        } else {
            dir.open_file(&name, MAX_BYTES)?.sync_all()?;
        }
    }
    fs::fsync(dir.fd())?;
    Ok(())
}

#[cfg(test)]
mod copy_tests {
    use super::*;
    use std::io::Cursor;

    #[test]
    fn growth_is_bounded_by_observed_size_plus_probe() {
        for size in [0, 8, 4096] {
            let mut input = Cursor::new(vec![b'x'; 128 * 1024]);
            let mut output = Vec::new();
            assert!(copy_observed(&mut input, &mut output, size).is_err());
            assert_eq!(input.position(), size + 1);
            assert_eq!(output.len() as u64, size + 1);
        }
    }

    #[test]
    fn unchanged_shrunk_and_oversized_sources() {
        for size in [0, 8, 4096] {
            let data = vec![b'x'; size];
            let mut output = Vec::new();
            copy_observed(&mut Cursor::new(&data), &mut output, size as u64).unwrap();
            assert_eq!(output, data);
            if size > 0 {
                assert!(
                    copy_observed(
                        &mut Cursor::new(&data[..size - 1]),
                        &mut std::io::sink(),
                        size as u64,
                    )
                    .is_err()
                );
            }
        }
        let mut input = Cursor::new(b"oversized");
        assert!(copy_observed(&mut input, &mut std::io::sink(), MAX_BYTES + 1).is_err());
        assert_eq!(input.position(), 0);
    }
}

#[cfg(test)]
mod inventory_tests {
    use super::*;
    use std::io::Cursor;

    #[test]
    fn inventory_preserves_nested_hashes_and_rejects_links() -> Result<(), Failure> {
        use std::os::unix::fs::{DirBuilderExt, symlink};
        let path =
            std::path::Path::new("/tmp").join(format!("mcp-lab-inventory-{}", Uuid::new_v4()));
        std::fs::DirBuilder::new().mode(0o700).create(&path)?;
        struct Cleanup<'a>(&'a Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&path);
        std::fs::create_dir(path.join("nested"))?;
        std::fs::write(path.join("a"), b"one")?;
        std::fs::write(path.join("nested/b"), b"two")?;
        let root = Directory::from_fd(fs::open(
            &path,
            OFlags::PATH | OFlags::DIRECTORY | OFlags::CLOEXEC,
            Mode::empty(),
        )?);
        assert_eq!(
            inventory(&root)?,
            serde_json::json!({
                "a": crate::lab::hash_reader(b"one".as_slice())?,
                "nested/b": crate::lab::hash_reader(b"two".as_slice())?
            })
        );
        symlink("a", path.join("link"))?;
        assert!(inventory(&root).is_err());
        std::fs::remove_file(path.join("link"))?;
        std::fs::hard_link(path.join("a"), path.join("hard"))?;
        assert!(inventory(&root).is_err());
        Ok(())
    }

    #[test]
    fn hashing_growth_and_total_budget_are_bounded() {
        let mut budget = 8;
        let mut grown = Cursor::new(vec![b'x'; 128 * 1024]);
        assert!(hash_observed(&mut grown, 0, &mut budget).is_err());
        assert_eq!(grown.position(), 1);
        assert_eq!(budget, 8);
        let mut valid = Cursor::new(b"abcdef");
        assert_eq!(
            hash_observed(&mut valid, 6, &mut budget).unwrap(),
            crate::lab::hash_reader(b"abcdef".as_slice()).unwrap()
        );
        assert_eq!(budget, 2);
        let mut over = Cursor::new(b"abc");
        assert!(hash_observed(&mut over, 3, &mut budget).is_err());
        assert_eq!(over.position(), 0);
        let mut shrunk = Cursor::new(b"a");
        assert!(hash_observed(&mut shrunk, 2, &mut budget).is_err());
        assert_eq!(budget, 2);
    }
}
