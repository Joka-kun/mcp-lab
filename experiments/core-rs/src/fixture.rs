//! The one filesystem boundary for disposable operator-selected fixtures.
use std::{
    collections::VecDeque,
    ffi::{OsStr, OsString},
    fs::File,
    io::Read,
    os::{
        fd::{AsFd, AsRawFd, BorrowedFd, OwnedFd},
        unix::ffi::{OsStrExt, OsStringExt},
    },
    path::{Component, Path, PathBuf},
    time::Duration,
};

use percent_encoding::{NON_ALPHANUMERIC, percent_encode};
use rusqlite::{Connection, OpenFlags, Transaction, TransactionBehavior};
use rustix::{
    fs::{
        AtFlags, FileType, Mode, OFlags, ResolveFlags, Stat, fstat, open, openat, openat2,
        readlinkat, statat,
    },
    io::Errno,
    process::getuid,
};

use crate::Failure;

const READ_DIRECTORY: OFlags = OFlags::RDONLY
    .union(OFlags::DIRECTORY)
    .union(OFlags::NOFOLLOW)
    .union(OFlags::CLOEXEC);
const DATABASE: &str = "workspace-snapshot.sqlite3";
pub(super) const WRITABLE_DATABASE: &str = "workspace-fixture-write.sqlite3";
pub(super) const SCHEMA: i32 = 12;
const MAX_SNAPSHOT: u64 = 8 * 1024 * 1024;

const BUSY_WAIT: Duration = Duration::from_secs(5);
#[allow(dead_code)]
pub(super) const CLOSED_TREE: ResolveFlags = ResolveFlags::BENEATH
    .union(ResolveFlags::NO_SYMLINKS)
    .union(ResolveFlags::NO_XDEV);

#[derive(Debug)]
pub(super) enum FixtureSchemaError {
    Snapshot,
    Rollback,
}

impl std::fmt::Display for FixtureSchemaError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::Snapshot => "unsupported snapshot schema",
            Self::Rollback => "expected a pre-created compatible rollback-journal fixture",
        })
    }
}

impl std::error::Error for FixtureSchemaError {}

pub(super) struct Fixture<'a> {
    path: &'a Path,
    root: Directory,
    writable: bool,
    rollback_snapshot: bool,
    // Live-mode backing. When present, database()/write()/root()/path() and the
    // workspace resolvers operate on the observer's live registry and sources
    // instead of a disposable fixture directory.
    live: Option<Live>,
}

/// Owned live-state backing for a Fixture. The registry directory and the
/// operator-selected source scope are pinned at construction so every live
/// handler read/write targets the SAME live state the observer guards.
pub(super) struct Live {
    pub(super) registry_path: PathBuf,
    pub(super) root: Directory,
    pub(super) writable: bool,
    pub(super) sources: Option<(PathBuf, Directory)>,
}

impl<'a> Fixture<'a> {
    pub(super) fn open(path: &'a Path, writable: bool) -> Result<Self, Failure> {
        // Every ordinary Fixture is disposable, including read-only fixtures.
        // Live state is available only through the separate live-read-only observer.
        Self::open_scoped(path, writable, true)
    }

    pub(super) fn open_disposable(path: &'a Path, writable: bool) -> Result<Self, Failure> {
        Self::open_scoped(path, writable, true)
    }

    pub(super) fn open_rollback_snapshot(path: &'a Path) -> Result<Self, Failure> {
        let mut fixture = Self::open_disposable(path, false)?;
        fixture.rollback_snapshot = true;
        Ok(fixture)
    }

    /// Construct a live-backed Fixture from the observer's pinned registry and
    /// source scope. The returned Fixture never opens a disposable directory.
    /// `path` is a placeholder: live dispatch reads the registry path through
    /// `path()`/`root()` and the workspace resolvers branch on `live`.
    pub(super) fn live(live: Live) -> Result<Self, Failure> {
        Ok(Self {
            path: Path::new(""),
            root: live.root.clone(),
            writable: live.writable,
            rollback_snapshot: false,
            live: Some(live),
        })
    }
    fn open_scoped(path: &'a Path, writable: bool, under_tmp: bool) -> Result<Self, Failure> {
        if !path.is_absolute() || path == Path::new("/") {
            return Err("expected a private fixture directory".into());
        }
        if under_tmp {
            if path == Path::new("/tmp") || !path.starts_with("/tmp") {
                return Err("disposable fixtures must be below /tmp".into());
            }
            checked_path(
                path.to_str()
                    .ok_or("expected a UTF-8 fixture path")?
                    .to_owned(),
            )?;
        }
        let mut root = Directory(open("/", READ_DIRECTORY, Mode::empty())?);
        for (index, part) in path.components().skip(1).enumerate() {
            let Component::Normal(part) = part else {
                return Err("invalid fixture path".into());
            };
            root = root.subdir(part)?;
            if under_tmp {
                let stat = fstat(&root.0)?;
                if index == 0 {
                    if stat.st_uid != 0 || stat.st_mode & 0o1000 == 0 {
                        return Err("disposable fixtures require a protected /tmp directory".into());
                    }
                } else {
                    // SQLite needs a stable directory entry for its rollback journal.
                    require_owner_only(&stat)?;
                }
            }
        }
        require_owner_only(&fstat(&root.0)?)?;
        Ok(Self {
            path,
            root,
            writable,
            rollback_snapshot: false,
            live: None,
        })
    }

    pub(super) fn path(&self) -> &Path {
        match &self.live {
            Some(live) => &live.registry_path,
            None => self.path,
        }
    }

    pub(super) fn root(&self) -> &Directory {
        match &self.live {
            Some(live) => &live.root,
            None => &self.root,
        }
    }
    /// The project catalog base: the disposable /tmp fixture catalog or the
    /// live operator source scope. Never the registry directory.
    pub(super) fn catalog_base(&self) -> Result<PathBuf, Failure> {
        if let Some(live) = &self.live {
            return live
                .sources
                .as_ref()
                .map(|(base, _)| base.clone())
                .ok_or_else(|| "missing live source scope".into());
        }
        if self.path == Path::new("/tmp") || !self.path.starts_with("/tmp") {
            return Err("expected a disposable Linux amd64 project catalog".into());
        }
        Ok(self.path.join("catalog"))
    }

    /// The catalog descriptor: the fixture catalog subdir or the live source
    /// scope itself, resolved without scanning.
    pub(super) fn catalog_directory(&self) -> Result<Directory, Failure> {
        if let Some(live) = &self.live {
            return live
                .sources
                .as_ref()
                .map(|(_, dir)| dir.clone())
                .ok_or_else(|| "missing live source scope".into());
        }
        self.root.subdir("catalog")
    }
    /// The live source-scope base and directory when this fixture is live,
    /// otherwise None. Workspace-relative resolution in live mode must use the
    /// source scope, never the registry directory.
    pub(super) fn live_source_base(&self) -> Option<(&Path, &Directory)> {
        self.live.as_ref().and_then(|live| {
            live.sources
                .as_ref()
                .map(|(base, dir)| (base.as_path(), dir))
        })
    }

    pub(super) fn workspace_is_dir(&self, path: &Path) -> Result<bool, Failure> {
        Ok(self.workspace_directory(path)?.is_some())
    }

    // Open exactly one registered child path by descriptor, never scan or walk
    // through a link. O_PATH does not read a directory or block on a FIFO.
    pub(super) fn workspace_directory(&self, path: &Path) -> Result<Option<Directory>, Failure> {
        if let Some(live) = &self.live {
            let (base, sources) = live.sources.as_ref().ok_or("missing live source scope")?;
            let relative = path
                .strip_prefix(base)
                .map_err(|_| "workspace path is outside the live source scope")?;
            let mut parts = relative.components().peekable();
            let mut parent = None;
            if parts.peek().is_none() {
                return Err("expected a registered workspace below the live source root".into());
            }
            while let Some(part) = parts.next() {
                let Component::Normal(part) = part else {
                    return Err("invalid registered workspace path".into());
                };
                let at = parent.as_ref().unwrap_or(sources);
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
            return Ok(parent);
        }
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

    // Only the operator CLI may resolve aliases. Read each chosen link
    // through its O_PATH FD and interpret it relative to this fixture;
    // a no-follow walk never opens a file or resolves a path outside it.
    pub(super) fn operator_workspace(
        &self,
        requested: &Path,
    ) -> Result<(String, Directory), &'static str> {
        const SCOPE: &str = "workspace path must stay below the private fixture root";
        const RESOLVE: &str = "workspace path must exist and resolve safely";
        const MAX_LINKS: usize = 40;
        const MAX_STEPS: usize = 512;
        const MAX_PATH_BYTES: usize = 4096;

        enum Step {
            Up,
            Down(String),
        }
        fn steps(path: &Path) -> Result<VecDeque<Step>, &'static str> {
            path.components()
                .filter_map(|part| match part {
                    Component::Normal(name) => Some(
                        name.to_str()
                            .map(|name| Step::Down(name.to_owned()))
                            .ok_or(RESOLVE),
                    ),
                    Component::ParentDir => Some(Ok(Step::Up)),
                    Component::CurDir => None,
                    _ => Some(Err(SCOPE)),
                })
                .collect()
        }
        if !requested.is_absolute() {
            return Err("workspace path must be absolute");
        }
        if requested == Path::new("/") {
            return Err("filesystem root cannot be registered as a workspace");
        }
        if requested.as_os_str().as_bytes().len() > MAX_PATH_BYTES {
            return Err(RESOLVE);
        }
        let mut pending = steps(requested.strip_prefix(self.path).map_err(|_| SCOPE)?)?;
        let mut visited = Vec::new();
        let mut links = 0;
        for _ in 0..MAX_STEPS {
            let Some(step) = pending.pop_front() else {
                let mut canonical = self.path.to_path_buf();
                for (name, _) in &visited {
                    canonical.push(name);
                }
                let (_, dir) = visited.pop().ok_or(SCOPE)?;
                if canonical.as_os_str().as_bytes().len() > MAX_PATH_BYTES {
                    return Err(RESOLVE);
                }
                return Ok((
                    canonical
                        .into_os_string()
                        .into_string()
                        .map_err(|_| RESOLVE)?,
                    dir,
                ));
            };
            let Step::Down(name) = step else {
                visited.pop().ok_or(SCOPE)?;
                continue;
            };
            let parent = visited.last().map_or(&self.root, |(_, dir)| dir);
            let fd = parent.entry_fd(&name).map_err(|_| RESOLVE)?;
            let info = fstat(&fd).map_err(|_| RESOLVE)?;
            match FileType::from_raw_mode(info.st_mode) {
                FileType::Directory => visited.push((name, Directory(fd))),
                FileType::Symlink if links < MAX_LINKS => {
                    links += 1;
                    let raw = readlinkat(&fd, "", Vec::new()).map_err(|_| RESOLVE)?;
                    let bytes = raw.into_bytes();
                    if bytes.len() > MAX_PATH_BYTES {
                        return Err(RESOLVE);
                    }
                    let target = std::path::PathBuf::from(OsString::from_vec(bytes));
                    let target = if target.is_absolute() {
                        visited.clear();
                        target.strip_prefix(self.path).map_err(|_| SCOPE)?
                    } else {
                        target.as_path()
                    };
                    let mut link = steps(target)?;
                    link.append(&mut pending);
                    pending = link;
                }
                FileType::Symlink => return Err(RESOLVE),
                _ if pending.is_empty() => {
                    return Err("workspace path must be an existing directory");
                }
                _ => return Err(RESOLVE),
            }
        }
        Err(RESOLVE)
    }

    fn require_rollback_header(&self, name: &str) -> Result<(), Failure> {
        let mut header = [0u8; 20];
        let (mut file, _) = self.root.open_checked_file(name, MAX_SNAPSHOT, true)?;
        file.read_exact(&mut header)?;
        if &header[..16] != b"SQLite format 3\0" || header[18..20] != [1, 1] {
            return Err(FixtureSchemaError::Rollback.into());
        }
        Ok(())
    }

    // Keep SQLite anchored to the directory inode validated by open_scoped.
    // Re-resolving self.path after statat would allow a parent rename/symlink
    // swap to redirect SQLite to a different database between check and open.
    fn sqlite_path(&self, name: &str) -> PathBuf {
        PathBuf::from(format!("/proc/self/fd/{}/{name}", self.root.0.as_raw_fd()))
    }

    pub(super) fn database(&self) -> Result<Connection, Failure> {
        self.database_with_wait(BUSY_WAIT)
    }

    pub(super) fn database_with_wait(&self, busy_wait: Duration) -> Result<Connection, Failure> {
        if let Some(live) = &self.live {
            return live_database(&live.registry_path, false, busy_wait);
        }
        if self.writable {
            return self.open_writable_database(false, busy_wait);
        }
        let stat = statat(&self.root.0, DATABASE, AtFlags::SYMLINK_NOFOLLOW)?;
        require_regular(&stat, MAX_SNAPSHOT)?;
        require_owner_only(&stat)?;
        let present = sidecars_present(&self.root, DATABASE)?;
        if present[0] || present[1] || present[2] {
            return Err("not a closed snapshot".into());
        }

        let mode = if self.rollback_snapshot {
            // SQLite immutable mode ignores writers' locks. Queue reads
            // use a real read-only rollback reader, and reject a WAL header
            // even if its sidecars were removed (ro WAL can create sidecars).
            self.require_rollback_header(DATABASE)?;
            "mode=ro"
        } else {
            // Older immutable tests do not change or replace their snapshots.
            "mode=ro&immutable=1"
        };

        const ESCAPE: &percent_encoding::AsciiSet = &NON_ALPHANUMERIC.remove(b'/');
        let path = self.sqlite_path(DATABASE);
        let encoded = percent_encode(path.as_os_str().as_bytes(), ESCAPE);
        let db = Connection::open_with_flags(
            format!("file:{encoded}?{mode}"),
            // SQLITE_OPEN_NOFOLLOW also rejects the /proc/self/fd directory
            // anchor. The anchor is an already-open no-follow directory FD;
            // both it and the checked database are private to this UID.
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_URI,
        )?;
        let wait = if self.rollback_snapshot {
            busy_wait.min(Duration::from_millis(150))
        } else {
            busy_wait
        };
        db.busy_timeout(wait)?;
        db.execute_batch(
            "PRAGMA trusted_schema = OFF; PRAGMA query_only = ON; PRAGMA temp_store = MEMORY;",
        )?;
        if db.pragma_query_value(None, "user_version", |row| row.get::<_, i32>(0))? != SCHEMA {
            return Err(FixtureSchemaError::Snapshot.into());
        }
        Ok(db)
    }

    pub(super) fn require_writable(&self) -> Result<(), Failure> {
        if self.writable {
            Ok(())
        } else {
            Err("writable fixture was not explicitly selected".into())
        }
    }

    // Infrastructure operations manage multiple immediate transactions.
    pub(super) fn infrastructure_database(&self) -> Result<Connection, Failure> {
        self.require_writable()?;
        self.open_writable_database(true, BUSY_WAIT)
    }

    pub(super) fn write<T>(
        &self,
        operation: impl FnOnce(&Transaction<'_>) -> Result<T, Failure>,
    ) -> Result<T, Failure> {
        self.require_writable()?;
        let mut db = self.open_writable_database(true, BUSY_WAIT)?;
        let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let result = operation(&tx)?;
        tx.commit()?;
        Ok(result)
    }

    // Only the distinct, pre-created fixture DB is allowed. No creation,
    // migration, journal-mode conversion, or fallback to a snapshot/live name.
    fn open_writable_database(
        &self,
        write: bool,
        busy_wait: Duration,
    ) -> Result<Connection, Failure> {
        if let Some(live) = &self.live {
            return live_database(&live.registry_path, true, busy_wait);
        }
        let stat = statat(&self.root.0, WRITABLE_DATABASE, AtFlags::SYMLINK_NOFOLLOW)?;
        require_regular(&stat, MAX_SNAPSHOT)?;
        require_owner_only(&stat)?;
        let present = sidecars_present(&self.root, WRITABLE_DATABASE)?;
        if present[0] || present[1] {
            return Err("not a rollback-journal fixture".into());
        }
        if present[2] {
            // A concurrent synthetic writer may hold a normal rollback journal.
            let stat = statat(
                &self.root.0,
                format!("{WRITABLE_DATABASE}-journal"),
                AtFlags::SYMLINK_NOFOLLOW,
            )?;
            require_regular(&stat, MAX_SNAPSHOT * 2)?;
            require_owner_only(&stat)?;
        }
        // Even a read-only SQLite connect could create WAL sidecars. Do not
        // open a write adapter on a different journal format in the first place.
        self.require_rollback_header(WRITABLE_DATABASE)?;
        let mode = if write {
            OpenFlags::SQLITE_OPEN_READ_WRITE
        } else {
            OpenFlags::SQLITE_OPEN_READ_ONLY
        };
        // As above, use the stable directory FD. The private directory and
        // no-follow stat/openat checks are the trust boundary for this fixture.
        let db = Connection::open_with_flags(self.sqlite_path(WRITABLE_DATABASE), mode)?;
        if write && db.is_readonly(c"main")? {
            return Err("the write fixture is read-only".into());
        }
        db.busy_timeout(busy_wait)?;
        db.execute_batch(
            "PRAGMA trusted_schema = OFF; PRAGMA temp_store = MEMORY; PRAGMA foreign_keys = ON;",
        )?;
        if db.pragma_query_value(None, "journal_mode", |row| row.get::<_, String>(0))? != "delete" {
            return Err("expected a pre-created compatible rollback-journal fixture".into());
        }
        if db.pragma_query_value(None, "user_version", |row| row.get::<_, i32>(0))? != SCHEMA {
            return Err(FixtureSchemaError::Rollback.into());
        }
        if write {
            db.execute_batch("PRAGMA synchronous = FULL;")?;
            let page_size: i64 = db.pragma_query_value(None, "page_size", |row| row.get(0))?;
            let max_pages = i64::try_from(MAX_SNAPSHOT)?
                .checked_div(page_size)
                .ok_or("invalid fixture page size")?;
            db.pragma_update(None, "max_page_count", max_pages)?;
        } else {
            db.execute_batch("PRAGMA query_only = ON;")?;
        }
        Ok(db)
    }
}

/// Open the live registry's state.sqlite3 for a live-backed Fixture. Mirrors
/// the observer's read/write PRAGMAs and schema gate without a disposable dir.
fn live_database(
    registry_path: &Path,
    write: bool,
    busy_wait: Duration,
) -> Result<Connection, Failure> {
    let path = registry_path.join("state.sqlite3");
    let flags = if write {
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NOFOLLOW
    } else {
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW
    };
    let db = Connection::open_with_flags(&path, flags)?;
    db.busy_timeout(busy_wait)?;
    if write {
        db.execute_batch(
            "PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY; PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL;",
        )?;
        if db.pragma_query_value(None, "journal_mode", |row| row.get::<_, String>(0))? != "delete" {
            return Err("expected DELETE journal mode".into());
        }
    } else {
        db.execute_batch(
            "PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY; PRAGMA query_only=ON;",
        )?;
    }
    if db.pragma_query_value(None, "user_version", |row| row.get::<_, i32>(0))? != SCHEMA {
        return Err("invalid live registry".into());
    }
    Ok(db)
}
impl Clone for Directory {
    fn clone(&self) -> Self {
        // Duplicate the pinned directory FD so the live backing owns its own.
        Self(rustix::io::dup(self.0.as_fd()).expect("duplicate pinned directory fd"))
    }
}
pub(super) struct Directory(OwnedFd);

impl Directory {
    // The full-tree status fixture additionally prohibits mount transitions
    // (including same-device bind mounts). No fallback on older kernels.
    #[allow(dead_code)]
    pub(super) fn closed_subdir(&self, path: &Path) -> Result<Self, Failure> {
        Ok(Self(openat2(
            &self.0,
            path,
            READ_DIRECTORY,
            Mode::empty(),
            CLOSED_TREE,
        )?))
    }

    #[allow(dead_code)]
    pub(super) fn from_fd(fd: OwnedFd) -> Self {
        Self(fd)
    }
    pub(super) fn entry_fd(&self, name: &str) -> Result<OwnedFd, Failure> {
        Ok(openat(
            &self.0,
            segment(name.as_ref())?,
            OFlags::PATH | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::empty(),
        )?)
    }

    // Status probes need lstat semantics even if a known directory is not
    // readable. The pinned FD never follows a link or reads file contents.
    pub(super) fn optional_stat_subdir(
        &self,
        name: &str,
        private: bool,
    ) -> Result<Option<Self>, Failure> {
        let fd = match self.entry_fd(name) {
            Ok(fd) => fd,
            Err(error) if error.downcast_ref::<Errno>() == Some(&Errno::NOENT) => return Ok(None),
            Err(error) => return Err(error),
        };
        let stat = fstat(&fd)?;
        if FileType::from_raw_mode(stat.st_mode) != FileType::Directory {
            return Err(Errno::NOTDIR.into());
        }
        if private {
            require_owner_only(&stat)?;
        }
        Ok(Some(Self(fd)))
    }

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

    pub(super) fn same_directory(&self, other: &Self) -> Result<bool, Failure> {
        let left = fstat(&self.0)?;
        let right = fstat(&other.0)?;
        Ok((left.st_dev, left.st_ino) == (right.st_dev, right.st_ino))
    }

    pub(super) fn entries(&self) -> Result<rustix::fs::Dir, Failure> {
        // Metadata probes intentionally retain O_PATH descriptors. Dir::read_from
        // preserves the original open flags, so getdents on those FDs fails.
        // Reopen "." relative to the pinned inode, never the registered path.
        let fd = openat(&self.0, ".", READ_DIRECTORY, Mode::empty())?;
        Ok(rustix::fs::Dir::new(fd)?)
    }

    pub(super) fn lexists(&self, name: &str) -> Result<bool, Failure> {
        match statat(&self.0, segment(name.as_ref())?, AtFlags::SYMLINK_NOFOLLOW) {
            Ok(_) => Ok(true),
            Err(Errno::NOENT) => Ok(false),
            Err(error) => Err(error.into()),
        }
    }

    pub(super) fn open_file(&self, name: &str, max_bytes: u64) -> Result<File, Failure> {
        self.open_checked_file(name, max_bytes, false)
            .map(|(file, _)| file)
    }

    fn open_checked_file(
        &self,
        name: &str,
        max_bytes: u64,
        private: bool,
    ) -> Result<(File, Stat), Failure> {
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
        Ok((File::from(fd), stat))
    }

    pub(super) fn read_file(&self, name: &str, max_bytes: u64) -> Result<Vec<u8>, Failure> {
        let (file, before) = self.open_checked_file(name, max_bytes, false)?;
        read_bounded(file, &before, max_bytes)
    }

    pub(super) fn optional_private_file(
        &self,
        name: &str,
        max_bytes: u64,
    ) -> Result<Option<Vec<u8>>, Failure> {
        match self.open_checked_file(name, max_bytes, true) {
            Ok((file, before)) => read_bounded(file, &before, max_bytes).map(Some),
            Err(error) if error.downcast_ref::<Errno>() == Some(&Errno::NOENT) => Ok(None),
            Err(error) => Err(error),
        }
    }
}

// Compare inode identity and metadata without access time, which reads may update.
pub(super) fn same_file_version(a: &Stat, b: &Stat) -> bool {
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

fn read_bounded(mut file: File, before: &Stat, max_bytes: u64) -> Result<Vec<u8>, Failure> {
    let size = usize::try_from(before.st_size)?;
    // The open-time size is already validated. Read at most one extra byte
    // to detect growth, rather than allocating up to the entire fixture limit.
    let probe = size
        .checked_add(1)
        .ok_or("file exceeds fixture size limit")?;
    let mut data = Vec::with_capacity(probe);
    (&mut file).take(probe as u64).read_to_end(&mut data)?;
    if data.len() as u64 > max_bytes {
        return Err("file exceeds fixture size limit".into());
    }
    let after = fstat(&file)?;
    if data.len() != size || !same_file_version(before, &after) {
        return Err("fixture file changed while it was being read".into());
    }
    Ok(data)
}

fn segment(name: &OsStr) -> Result<&OsStr, Failure> {
    if matches!(name.as_bytes(), b"" | b"." | b"..") || name.as_bytes().contains(&b'/') {
        return Err("expected one relative fixture path segment".into());
    }
    Ok(name)
}

pub(super) fn require_owner_only(stat: &Stat) -> Result<(), Failure> {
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

fn sidecars_present(root: &Directory, base: &str) -> Result<[bool; 3], Failure> {
    // Probe only the three known names relative to the pinned directory.
    // Avoid a full directory scan on every SQLite connection, and never
    // follow a sidecar symlink (including a dangling symlink).
    Ok([
        root.lexists(&format!("{base}-wal"))?,
        root.lexists(&format!("{base}-shm"))?,
        root.lexists(&format!("{base}-journal"))?,
    ])
}

pub(super) fn check_workspace_id(value: &str) -> Result<(), Failure> {
    if crate::python_text::is_blank(value) {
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

pub(super) fn is_lowercase_canonical_uuid(value: &str) -> bool {
    is_canonical_uuid(value) && !value.bytes().any(|byte| byte.is_ascii_uppercase())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounded_read_refuses_changes_after_validation() -> Result<(), Failure> {
        use std::io::Write;
        let root = temporary_parent();
        struct Cleanup<'a>(&'a Path);
        impl Drop for Cleanup<'_> {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(self.0);
            }
        }
        let _cleanup = Cleanup(&root);
        let fixture = Fixture::open_disposable(&root, false)?;
        let directory = fixture.root();
        let path = root.join("receipt.json");
        std::fs::write(&path, b"original")?;
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600))?;

        let (file, before) = directory.open_checked_file("receipt.json", 64, true)?;
        assert_eq!(read_bounded(file, &before, 64)?, b"original");
        assert_eq!(directory.read_file("receipt.json", 8)?, b"original");
        assert_eq!(
            directory.optional_private_file("receipt.json", 8)?,
            Some(b"original".to_vec())
        );
        std::fs::write(root.join("empty"), b"")?;
        assert!(directory.read_file("empty", 0)?.is_empty());
        let (file, before) = directory.open_checked_file("receipt.json", 64, true)?;
        std::fs::OpenOptions::new()
            .append(true)
            .open(&path)?
            .write_all(b"!")?;
        assert!(
            read_bounded(file, &before, 64).is_err(),
            "accepted appended receipt"
        );
        let (file, before) = directory.open_checked_file("receipt.json", 64, true)?;
        std::fs::OpenOptions::new()
            .write(true)
            .open(&path)?
            .set_len(2)?;
        assert!(
            read_bounded(file, &before, 64).is_err(),
            "accepted truncated receipt"
        );
        let (file, before) = directory.open_checked_file("receipt.json", 64, true)?;
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o644))?;
        assert!(
            read_bounded(file, &before, 64).is_err(),
            "accepted newly public receipt"
        );
        Ok(())
    }

    #[test]
    fn file_version_includes_security_metadata_but_not_access_time() {
        let before = fstat(File::open("/dev/null").unwrap()).unwrap();
        let mut after = before;
        after.st_atime ^= 1;
        assert!(same_file_version(&before, &after));
        after = before;
        after.st_mode ^= 0o100;
        assert!(!same_file_version(&before, &after));
        after = before;
        after.st_uid ^= 1;
        assert!(!same_file_version(&before, &after));
        after = before;
        after.st_nlink ^= 1;
        assert!(!same_file_version(&before, &after));
        after = before;
        after.st_size ^= 1;
        assert!(!same_file_version(&before, &after));
    }

    #[test]
    fn checked_path_accepts_absolute_clean_paths() {
        assert!(checked_path("/tmp/fixture".into()).is_ok());
        assert!(checked_path("/a/b/c".into()).is_ok());
    }

    #[test]
    fn checked_path_rejects_relative_and_traversal() {
        assert!(checked_path("tmp/fixture".into()).is_err());
        assert!(checked_path("/a/../b".into()).is_err());
        assert!(checked_path("/a/./b".into()).is_err());
        assert!(checked_path("/a//b".into()).is_err());
        assert!(checked_path("/a\0b".into()).is_err());
    }

    #[test]
    fn canonical_uuid_accepts_v4_shape_case_insensitive() {
        assert!(is_canonical_uuid("caeab876-ff96-4586-84f3-b3c28580ba17"));
        assert!(!is_canonical_uuid("CAEAB876-FF96-4586-84F3-B3C28580BA17"));
        assert!(!is_canonical_uuid("caeab876ff96458684f3b3c28580ba17"));
        assert!(!is_canonical_uuid("caeab876-ff96-4586-84f3-b3c28580ba1"));
    }

    use std::os::unix::fs::PermissionsExt;

    fn private_directory(path: &Path) {
        std::fs::create_dir(path).unwrap();
        std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o700)).unwrap();
    }

    fn private_database(directory: &Path, name: &str, value: &str) {
        let path = directory.join(name);
        let db = Connection::open(&path).unwrap();
        db.pragma_update(None, "user_version", SCHEMA).unwrap();
        db.execute_batch("CREATE TABLE identity(value TEXT NOT NULL);")
            .unwrap();
        db.execute("INSERT INTO identity(value) VALUES (?1)", [value])
            .unwrap();
        drop(db);
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).unwrap();
    }

    fn temporary_parent() -> PathBuf {
        let path = std::env::temp_dir().join(format!("mcp-lab-fixture-{}", uuid::Uuid::new_v4()));
        private_directory(&path);
        path
    }

    #[test]
    fn path_only_directory_entries_remain_bound_to_the_original_inode() -> Result<(), Failure> {
        let parent = temporary_parent();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = std::fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(parent.clone());
        let workspace = parent.join("workspace");
        private_directory(&workspace);
        std::fs::write(workspace.join("original"), [])?;
        let fixture = Fixture::open(&parent, false)?;
        let dir = fixture.workspace_directory(&workspace)?.unwrap();
        std::fs::rename(&workspace, parent.join("old"))?;
        private_directory(&workspace);
        std::fs::write(workspace.join("replacement"), [])?;
        for _ in 0..2 {
            let entries = dir.entries()?.collect::<Result<Vec<_>, _>>()?;
            assert!(
                entries
                    .iter()
                    .any(|entry| entry.file_name().to_bytes() == b"original")
            );
            assert!(
                !entries
                    .iter()
                    .any(|entry| entry.file_name().to_bytes() == b"replacement")
            );
        }
        Ok(())
    }

    #[test]
    fn sidecar_probes_detect_exact_names_and_dangling_links() {
        let parent = temporary_parent();
        let fixture = Fixture::open(&parent, false).unwrap();
        let dir = fixture.root();
        for name in ["unrelated-wal", "workspace-snapshot.sqlite3-wal.bak"] {
            std::fs::write(parent.join(name), []).unwrap();
        }
        assert_eq!(sidecars_present(dir, DATABASE).unwrap(), [false; 3]);
        std::os::unix::fs::symlink("missing", parent.join(format!("{DATABASE}-wal"))).unwrap();
        std::fs::write(parent.join(format!("{DATABASE}-shm")), []).unwrap();
        std::fs::create_dir(parent.join(format!("{DATABASE}-journal"))).unwrap();
        assert_eq!(sidecars_present(dir, DATABASE).unwrap(), [true; 3]);
        assert_eq!(
            sidecars_present(dir, WRITABLE_DATABASE).unwrap(),
            [false; 3]
        );
        drop(fixture);
        std::fs::remove_dir_all(parent).unwrap();
    }

    #[test]
    fn read_only_fixture_is_also_confined_to_disposable_tmp() {
        assert!(Fixture::open(Path::new("/var/lib/mcp-lab/.state"), false).is_err());
    }

    #[test]
    fn read_only_database_stays_on_the_validated_directory_after_path_replacement() {
        let parent = temporary_parent();
        let root = parent.join("fixture");
        private_directory(&root);
        private_database(&root, DATABASE, "original");

        let fixture = Fixture::open(&root, false).unwrap();
        let moved = parent.join("moved");
        std::fs::rename(&root, &moved).unwrap();
        private_directory(&root);
        private_database(&root, DATABASE, "replacement");

        let db = fixture.database().unwrap();
        drop(fixture);
        let value: String = db
            .query_row("SELECT value FROM identity", [], |row| row.get(0))
            .unwrap();
        drop(db);
        std::fs::remove_dir_all(&parent).unwrap();

        assert_eq!(value, "original");
    }

    #[test]
    fn lowercase_canonical_uuid_is_stricter_than_uuid_shape() {
        assert!(is_lowercase_canonical_uuid(
            "caeab876-ff96-4586-84f3-b3c28580ba17"
        ));
        assert!(!is_lowercase_canonical_uuid(
            "CAEAB876-FF96-4586-84F3-B3C28580BA17"
        ));
    }

    #[test]
    fn writable_database_stays_on_the_validated_directory_after_path_replacement() {
        let parent = temporary_parent();
        let root = parent.join("fixture");
        private_directory(&root);
        private_database(&root, WRITABLE_DATABASE, "original");

        let fixture = Fixture::open(&root, true).unwrap();
        let moved = parent.join("moved");
        std::fs::rename(&root, &moved).unwrap();
        private_directory(&root);
        private_database(&root, WRITABLE_DATABASE, "replacement");

        fixture
            .write(|tx| {
                tx.execute("UPDATE identity SET value = 'updated'", [])?;
                Ok(())
            })
            .unwrap();
        drop(fixture);

        let original: String = Connection::open(moved.join(WRITABLE_DATABASE))
            .unwrap()
            .query_row("SELECT value FROM identity", [], |row| row.get(0))
            .unwrap();
        let replacement: String = Connection::open(root.join(WRITABLE_DATABASE))
            .unwrap()
            .query_row("SELECT value FROM identity", [], |row| row.get(0))
            .unwrap();
        std::fs::remove_dir_all(&parent).unwrap();

        assert_eq!(original, "updated");
        assert_eq!(replacement, "replacement");
    }
}
