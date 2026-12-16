//! The one filesystem boundary for disposable operator-selected fixtures.
use std::{
    ffi::OsStr,
    fs::File,
    io::Read,
    os::{
        fd::{AsFd, BorrowedFd, OwnedFd},
        unix::ffi::OsStrExt,
    },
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

    pub(super) fn path(&self) -> &Path {
        self.path
    }

    pub(super) fn root(&self) -> &Directory {
        &self.root
    }

    pub(super) fn workspace_is_dir(&self, path: &Path) -> Result<bool, Failure> {
        Ok(self.workspace_directory(path)?.is_some())
    }

    // Open exactly one registered child path by descriptor, never scan or walk
    // through a link. O_PATH does not read a directory or block on a FIFO.
    pub(super) fn workspace_directory(&self, path: &Path) -> Result<Option<Directory>, Failure> {
        let relative = path
            .strip_prefix(self.path)
            .map_err(|_| "workspace path is outside the private fixture")?;
        let mut parts = relative.components().peekable();
        let mut parent = None;
        if parts.peek().is_none() {
            return Err("expected a registered workspace below the fixture root".into());
        }
        while let Some(part) = parts.next() {
            let Component::Normal(part) = part else {
                return Err("invalid registered workspace path".into());
            };
            let at = parent.as_ref().unwrap_or(&self.root);
            let Ok(fd) = openat(
                &at.0,
                part,
                OFlags::PATH | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                Mode::empty(),
            ) else {
                return Ok(None);
            };
            match FileType::from_raw_mode(fstat(&fd)?.st_mode) {
                FileType::Directory => parent = Some(Directory(fd)),
                FileType::Symlink if parts.peek().is_some() => {
                    return Err("workspace path contains an intermediate link".into());
                }
                _ => return Ok(None),
            }
        }
        Ok(parent)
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

    pub(super) fn optional_subdir(&self, name: &str) -> Result<Option<Self>, Failure> {
        match self.subdir(name) {
            Ok(dir) => Ok(Some(dir)),
            Err(error) if error.downcast_ref::<Errno>() == Some(&Errno::NOENT) => Ok(None),
            Err(error) => Err(error),
        }
    }

    pub(super) fn optional_private_subdir(&self, name: &str) -> Result<Option<Self>, Failure> {
        let dir = self.optional_subdir(name)?;
        if let Some(dir) = &dir {
            require_owner_only(&fstat(&dir.0)?)?;
        }
        Ok(dir)
    }

    pub(super) fn fd(&self) -> BorrowedFd<'_> {
        self.0.as_fd()
    }

    pub(super) fn open_file(&self, name: &str, max_bytes: u64) -> Result<File, Failure> {
        self.open_checked_file(name, max_bytes, false)
    }

    fn open_checked_file(
        &self,
        name: &str,
        max_bytes: u64,
        private: bool,
    ) -> Result<File, Failure> {
        let fd = openat(
            &self.0,
            segment(name.as_ref())?,
            OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
            Mode::empty(),
        )?;
        let stat = fstat(&fd)?;
        require_regular(&stat, max_bytes)?;
        if private {
            require_owner_only(&stat)?;
        }
        Ok(File::from(fd))
    }

    pub(super) fn read_file(&self, name: &str, max_bytes: u64) -> Result<Vec<u8>, Failure> {
        read_bounded(self.open_file(name, max_bytes)?, max_bytes)
    }

    pub(super) fn optional_private_file(
        &self,
        name: &str,
        max_bytes: u64,
    ) -> Result<Option<Vec<u8>>, Failure> {
        match self.open_checked_file(name, max_bytes, true) {
            Ok(file) => read_bounded(file, max_bytes).map(Some),
            Err(error) if error.downcast_ref::<Errno>() == Some(&Errno::NOENT) => Ok(None),
            Err(error) => Err(error),
        }
    }
}

fn read_bounded(file: File, max_bytes: u64) -> Result<Vec<u8>, Failure> {
    let mut data = Vec::new();
    file.take(max_bytes + 1).read_to_end(&mut data)?;
    if data.len() as u64 > max_bytes {
        return Err("file exceeds fixture size limit".into());
    }
    Ok(data)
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

pub(super) fn check_workspace_id(value: &str) -> Result<(), Failure> {
    if value
        .chars()
        .all(|c| c.is_whitespace() || ('\x1c'..='\x1f').contains(&c))
    {
        return Err("workspace ID must be a non-empty string".into());
    }
    Ok(())
}

pub(super) fn checked_path(path: String) -> Result<String, Failure> {
    // Validate the stored path lexically only: never stat or scan it.
    if !path.starts_with('/')
        || path.contains('\0')
        || path[1..]
            .split('/')
            .any(|part| matches!(part, "" | "." | ".."))
    {
        return Err("invalid snapshot path".into());
    }
    Ok(path)
}

pub(super) fn is_canonical_uuid(value: &str) -> bool {
    value.len() == 36
        && value.bytes().enumerate().all(|(i, b)| match i {
            8 | 13 | 18 | 23 => b == b'-',
            _ => b.is_ascii_digit() || (b'a'..=b'f').contains(&b),
        })
}
