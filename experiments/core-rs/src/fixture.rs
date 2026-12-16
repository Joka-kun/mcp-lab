//! The one filesystem boundary for disposable operator-selected fixtures.
use std::{
    ffi::OsStr,
    fs::File,
    io::Read,
    os::{fd::OwnedFd, unix::ffi::OsStrExt},
    path::{Component, Path},
};

use percent_encoding::{NON_ALPHANUMERIC, percent_encode};
use rusqlite::{Connection, OpenFlags};
use rustix::{
    fs::{AtFlags, FileType, Mode, OFlags, Stat, fstat, open, openat, statat},
    io::Errno,
    process::getuid,
};

use crate::Failure;

const READ_DIRECTORY: OFlags = OFlags::RDONLY
    .union(OFlags::DIRECTORY)
    .union(OFlags::NOFOLLOW)
    .union(OFlags::CLOEXEC);
const DATABASE: &str = "workspace-snapshot.sqlite3";
const SCHEMA: i32 = 10;
const MAX_SNAPSHOT: u64 = 8 * 1024 * 1024;

pub(super) struct Fixture<'a> {
    path: &'a Path,
    root: Directory,
}

impl<'a> Fixture<'a> {
    pub(super) fn open(path: &'a Path) -> Result<Self, Failure> {
        if !path.is_absolute() || path == Path::new("/") {
            return Err("expected a private fixture directory".into());
        }
        let mut root = Directory(open("/", READ_DIRECTORY, Mode::empty())?);
        for part in path.components().skip(1) {
            let Component::Normal(part) = part else {
                return Err("invalid fixture path".into());
            };
            root = root.subdir(part)?;
        }
        require_owner_only(&fstat(&root.0)?)?;
        Ok(Self { path, root })
    }

    pub(super) fn root(&self) -> &Directory {
        &self.root
    }

    // Check exactly one registered child path, never scan or read its contents.
    // Outside paths and links in intermediate components cannot be probed.
    pub(super) fn workspace_is_dir(&self, path: &Path) -> Result<bool, Failure> {
        let relative = path
            .strip_prefix(self.path)
            .map_err(|_| "workspace path is outside the private fixture")?;
        let mut parts = relative.components().peekable();
        let mut parent = None;
        while let Some(Component::Normal(part)) = parts.next() {
            let at = parent.as_ref().unwrap_or(&self.root.0);
            if parts.peek().is_none() {
                return Ok(
                    statat(at, part, AtFlags::SYMLINK_NOFOLLOW).is_ok_and(|stat| {
                        FileType::from_raw_mode(stat.st_mode) == FileType::Directory
                    }),
                );
            }
            // O_PATH does not read or block on a file and lets us identify a
            // refused link without following it or probing its target.
            let Ok(fd) = openat(
                at,
                part,
                OFlags::PATH | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                Mode::empty(),
            ) else {
                return Ok(false);
            };
            match FileType::from_raw_mode(fstat(&fd)?.st_mode) {
                FileType::Directory => parent = Some(fd),
                FileType::Symlink => {
                    return Err("workspace path contains an intermediate link".into());
                }
                _ => return Ok(false),
            }
        }
        Err("expected a registered workspace below the fixture root".into())
    }

    pub(super) fn database(&self) -> Result<Connection, Failure> {
        let stat = statat(&self.root.0, DATABASE, AtFlags::SYMLINK_NOFOLLOW)?;
        require_regular(&stat, MAX_SNAPSHOT)?;
        require_owner_only(&stat)?;
        for suffix in ["-wal", "-shm", "-journal"] {
            match statat(
                &self.root.0,
                format!("{DATABASE}{suffix}"),
                AtFlags::SYMLINK_NOFOLLOW,
            ) {
                Err(Errno::NOENT) => (),
                Err(error) => return Err(error.into()),
                Ok(_) => return Err("not a closed snapshot".into()),
            }
        }

        // Snapshot files are never modified or replaced while this test runs.
        // Do not open a live SQLite registry with immutable=1.
        const ESCAPE: &percent_encoding::AsciiSet = &NON_ALPHANUMERIC.remove(b'/');
        let path = self.path.join(DATABASE);
        let encoded = percent_encode(path.as_os_str().as_bytes(), ESCAPE);
        let db = Connection::open_with_flags(
            format!("file:{encoded}?mode=ro&immutable=1"),
            OpenFlags::SQLITE_OPEN_READ_ONLY
                | OpenFlags::SQLITE_OPEN_URI
                | OpenFlags::SQLITE_OPEN_NOFOLLOW,
        )?;
        db.execute_batch(
            "PRAGMA trusted_schema = OFF; PRAGMA query_only = ON; PRAGMA temp_store = MEMORY;",
        )?;
        if db.pragma_query_value(None, "user_version", |row| row.get::<_, i32>(0))? != SCHEMA {
            return Err("unsupported snapshot schema".into());
        }
        Ok(db)
    }
}

pub(super) struct Directory(OwnedFd);

impl Directory {
    pub(super) fn subdir(&self, name: impl AsRef<OsStr>) -> Result<Self, Failure> {
        Ok(Self(openat(
            &self.0,
            segment(name.as_ref())?,
            READ_DIRECTORY,
            Mode::empty(),
        )?))
    }

    pub(super) fn read_file(&self, name: &str, max_bytes: u64) -> Result<Vec<u8>, Failure> {
        let fd = openat(
            &self.0,
            segment(name.as_ref())?,
            OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
            Mode::empty(),
        )?;
        let stat = fstat(&fd)?;
        require_regular(&stat, max_bytes)?;
        let mut data = Vec::new();
        File::from(fd).take(max_bytes + 1).read_to_end(&mut data)?;
        if data.len() as u64 > max_bytes {
            return Err("file exceeds fixture size limit".into());
        }
        Ok(data)
    }
}

fn segment(name: &OsStr) -> Result<&OsStr, Failure> {
    if matches!(name.as_bytes(), b"" | b"." | b"..") || name.as_bytes().contains(&b'/') {
        return Err("expected one relative fixture path segment".into());
    }
    Ok(name)
}

fn require_owner_only(stat: &Stat) -> Result<(), Failure> {
    if stat.st_uid != getuid().as_raw() || stat.st_mode & 0o077 != 0 {
        return Err("fixture must be private and owner-only".into());
    }
    Ok(())
}

fn require_regular(stat: &Stat, max_bytes: u64) -> Result<(), Failure> {
    if FileType::from_raw_mode(stat.st_mode) != FileType::RegularFile
        || stat.st_nlink != 1
        || !u64::try_from(stat.st_size).is_ok_and(|size| size <= max_bytes)
    {
        return Err("expected a bounded single-link regular file".into());
    }
    Ok(())
}
