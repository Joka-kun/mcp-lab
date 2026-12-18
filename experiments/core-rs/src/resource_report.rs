//! One-shot Linux resources from trusted kernel files and the selected fixture FD.
//! This test-only adapter does not compute worker slots or dispatch work.
use std::{
    cell::OnceCell,
    fs::File,
    io::Read,
    os::fd::{BorrowedFd, OwnedFd},
};

use rustix::{
    fs::{
        FileType, FsWord, Mode, OFlags, PROC_SUPER_MAGIC, fstat, fstatfs, fstatvfs, open, openat,
        readlinkat,
    },
    thread::sched_getaffinity,
};
use serde::{Deserialize, Serialize};

#[cfg(test)]
use crate::Failure;
use crate::fixture::Fixture;
#[cfg(test)]
use std::path::Path;

const RESERVE: i128 = 128 * 1024 * 1024;
const V1_NO_LIMIT: i128 = 1 << 50;
const SYSFS_MAGIC: FsWord = 0x6265_6572;
const CGROUP_V1_MAGIC: FsWord = 0x0027_e0eb;
const CGROUP_V2_MAGIC: FsWord = 0x6367_7270;
const DIR: OFlags = OFlags::PATH
    .union(OFlags::DIRECTORY)
    .union(OFlags::NOFOLLOW)
    .union(OFlags::CLOEXEC);
const READ: OFlags = OFlags::RDONLY
    .union(OFlags::NOFOLLOW)
    .union(OFlags::CLOEXEC)
    .union(OFlags::NONBLOCK);

#[derive(Debug, Deserialize, PartialEq, Serialize)]
pub(super) struct ResourceReport {
    pub(super) cpu_slots: Option<f64>,
    pub(super) memory_bytes: Option<u64>,
    pub(super) disk_bytes: Option<u64>,
}

#[derive(Clone, Copy)]
enum Input {
    Membership,
    MemAvailable,
    CpuOnline,
    CpuMax,
    CpuSetEffective,
    CpuSet,
    CpuQuotaV1,
    CpuPeriodV1,
    CpuSetEffectiveV1,
    CpuSetV1,
    MemLimit,
    MemCurrent,
    MemLimitV1,
    MemCurrentV1,
}

#[derive(Clone, Copy)]
enum SourceDir {
    SelfProc,
    Proc,
    SysCpu,
    Unified,
    Legacy(&'static str),
}

impl Input {
    fn source(self) -> (SourceDir, &'static str, usize) {
        use SourceDir::*;
        match self {
            Self::Membership => (SelfProc, "cgroup", 16 * 1024),
            Self::MemAvailable => (Proc, "meminfo", 128 * 1024),
            Self::CpuOnline => (SysCpu, "online", 4096),
            Self::CpuMax => (Unified, "cpu.max", 4096),
            Self::CpuSetEffective => (Unified, "cpuset.cpus.effective", 4096),
            Self::CpuSet => (Unified, "cpuset.cpus", 4096),
            Self::CpuQuotaV1 => (Legacy("cpu"), "cpu.cfs_quota_us", 4096),
            Self::CpuPeriodV1 => (Legacy("cpu"), "cpu.cfs_period_us", 4096),
            Self::CpuSetEffectiveV1 => (Legacy("cpuset"), "cpuset.effective_cpus", 4096),
            Self::CpuSetV1 => (Legacy("cpuset"), "cpuset.cpus", 4096),
            Self::MemLimit => (Unified, "memory.max", 4096),
            Self::MemCurrent => (Unified, "memory.current", 4096),
            Self::MemLimitV1 => (Legacy("memory"), "memory.limit_in_bytes", 4096),
            Self::MemCurrentV1 => (Legacy("memory"), "memory.usage_in_bytes", 4096),
        }
    }

    #[cfg(test)]
    fn oracle_path(self, group: &str) -> Option<String> {
        let (source, name, _) = self.source();
        let base = match source {
            SourceDir::SelfProc => "/proc/self".into(),
            SourceDir::Proc => "/proc".into(),
            SourceDir::SysCpu => "/sys/devices/system/cpu".into(),
            SourceDir::Unified => "/sys/fs/cgroup".into(),
            SourceDir::Legacy(controller) => format!("/sys/fs/cgroup/{controller}"),
        };
        let suffix = match source {
            SourceDir::Unified | SourceDir::Legacy(_) => group_path(group)?,
            _ => "",
        };
        let member = if suffix.is_empty() {
            base
        } else {
            format!("{base}/{suffix}")
        };
        Some(format!("{member}/{name}"))
    }
}

trait Probe {
    fn text(&self, input: Input, group: &str) -> Option<String>;
    fn affinity(&self) -> Option<u32>;
    fn disk_free(&self) -> Option<u64>;
}

#[derive(Default)]
struct Groups<'a> {
    v2: Option<&'a str>,
    cpu: Option<&'a str>,
    cpuset: Option<&'a str>,
    memory: Option<&'a str>,
}

fn memberships(text: &str) -> Groups<'_> {
    let mut groups = Groups::default();
    for line in text.lines() {
        let mut fields = line.splitn(3, ':');
        let (Some(id), Some(controllers), Some(path)) =
            (fields.next(), fields.next(), fields.next())
        else {
            continue;
        };
        if id == "0" && controllers.is_empty() {
            groups.v2.get_or_insert(path);
        } else {
            for controller in controllers.split(',') {
                match controller {
                    "cpu" => groups.cpu.get_or_insert(path),
                    "cpuset" => groups.cpuset.get_or_insert(path),
                    "memory" => groups.memory.get_or_insert(path),
                    _ => continue,
                };
            }
        }
    }
    groups
}

fn group_path(group: &str) -> Option<&str> {
    if !group.starts_with('/') || group.len() > 4096 {
        return None;
    }
    let relative = group.trim_matches('/');
    if !relative.is_empty()
        && relative.split('/').enumerate().any(|(index, part)| {
            index >= 64
                || part.is_empty()
                || matches!(part, "." | "..")
                || part.bytes().any(|b| b.is_ascii_control())
        })
    {
        return None;
    }
    Some(relative)
}

fn cpulist(text: &str) -> Option<u32> {
    // Parse strict decimal CPU indices once; reject signs and overflow.
    let index = |s: &str| {
        if s.is_empty() {
            return None;
        }
        s.bytes().try_fold(0u32, |value, byte| {
            if !byte.is_ascii_digit() {
                return None;
            }
            value.checked_mul(10)?.checked_add(u32::from(byte - b'0'))
        })
    };
    let mut count = 0u32;
    let mut last_end = None;
    for range in text.trim().split(',') {
        let (lo, hi) = if let Some((lo, hi)) = range.split_once('-') {
            (index(lo)?, index(hi)?)
        } else {
            let cpu = index(range)?;
            (cpu, cpu)
        };
        // Linux emits ascending, disjoint ranges. Reject corrupt input rather
        // than double-counting CPUs and overstating admission capacity.
        if last_end.is_some_and(|end| lo <= end) {
            return None;
        }
        let width = hi.checked_sub(lo)?.checked_add(1)?;
        count = count.checked_add(width)?;
        last_end = Some(hi);
    }
    (count != 0).then_some(count)
}

#[test]
fn cpulist_counts_disjoint_ranges_and_refuses_invalid_capacity() {
    for (input, expected) in [
        ("0-3,8\n", Some(5)),
        ("0,1-3,7", Some(5)),
        ("4294967295", Some(1)),
        ("0,0", None),
        ("0-3,2-5", None),
        ("0-3,3", None),
        ("8,0-3", None),
        ("9-1", None),
        ("0-4294967295", None),
        ("0,", None),
        ("+1", None),
        ("1-+2", None),
        ("4294967296", None),
        ("000000000000000000000000000000000000001", Some(1)),
        ("０", None),
        ("", None),
    ] {
        assert_eq!(cpulist(input), expected, "{input:?}");
    }
}

#[test]
fn group_path_enforces_component_budget() {
    let valid = format!("/{}", vec!["x"; 64].join("/"));
    let invalid = format!("{valid}/x");
    assert_eq!(group_path(&valid), Some(&valid[1..]));
    assert_eq!(group_path(&invalid), None);
    assert_eq!(group_path("/x//y"), None);
    assert_eq!(group_path("/x/../y"), None);
    assert_eq!(group_path("/x/\x7f"), None);
    assert_eq!(group_path("/"), Some(""));
}

// Only visible, validated cgroup paths are traversed. Never use ".." to
// leave the mounted hierarchy, even in a cgroup namespace.
fn group_ancestors(group: &str) -> impl Iterator<Item = &str> {
    let group = group_path(group).map(|relative| {
        if relative.is_empty() {
            "/"
        } else {
            group.trim_end_matches('/')
        }
    });
    std::iter::successors(group, |path| {
        if *path == "/" {
            None
        } else {
            Some(&path[..path.rfind('/')?.max(1)])
        }
    })
}

fn quota_fraction(quota: i128, period: i128) -> Option<f64> {
    (quota > 0 && period > 0).then(|| (quota as f64) / (period as f64))
}

fn min_known<T: PartialOrd + Copy>(left: Option<T>, right: Option<T>) -> Option<T> {
    match (left, right) {
        (Some(a), Some(b)) => Some(if a <= b { a } else { b }),
        (_, Some(b)) => Some(b),
        (value, None) => value,
    }
}

fn reserve(raw: Option<i128>) -> Option<u64> {
    raw.and_then(|amount| u64::try_from(amount.saturating_sub(RESERVE).max(0)).ok())
}

fn report(probe: &impl Probe) -> ResourceReport {
    use Input::*;
    let journal = probe.text(Membership, "/");
    let group = memberships(journal.as_deref().unwrap_or(""));
    let unified = group.v2.unwrap_or("/");
    let read = |key, path| probe.text(key, path);
    let integer = |key, path| read(key, path)?.trim().parse::<i128>().ok();
    let unified_quota = group_ancestors(unified)
        .filter_map(|path| {
            let text = read(CpuMax, path)?;
            let mut fields = text.split_whitespace();
            let quota = fields.next()?.parse().ok()?;
            let period = fields.next()?.parse().ok()?;
            if fields.next().is_some() {
                return None;
            }
            quota_fraction(quota, period)
        })
        .reduce(f64::min);
    let legacy_quota = group_ancestors(group.cpu.unwrap_or("/"))
        .filter_map(|path| quota_fraction(integer(CpuQuotaV1, path)?, integer(CpuPeriodV1, path)?))
        .reduce(f64::min);
    let quota = min_known(unified_quota, legacy_quota);
    // A named v1 cpuset membership owns this controller even when the
    // process also belongs to the unified hierarchy on a hybrid host.
    let (keys, path) = match (group.cpuset, group.v2) {
        (Some(path), _) => ([CpuSetEffectiveV1, CpuSetV1], path),
        (None, Some(path)) => ([CpuSetEffective, CpuSet], path),
        (None, None) => ([CpuSetEffectiveV1, CpuSetV1], "/"),
    };
    let cpuset = keys.into_iter().find_map(|key| cpulist(&read(key, path)?));
    let affinity = probe
        .affinity()
        .filter(|n| *n != 0)
        .or_else(|| cpulist(&read(CpuOnline, "/")?));
    let cpu_slots = min_known(
        min_known(quota, cpuset.map(f64::from)),
        affinity.map(f64::from),
    );

    // Each finite limit is paired with usage from the same cgroup.
    // Unknown usage cannot establish capacity under a known limit.
    let memory_headroom = |path, limit_key, usage_key, legacy| {
        let limit = integer(limit_key, path)?;
        if limit < 0 || (legacy && limit >= V1_NO_LIMIT) {
            return None;
        }
        let usage = integer(usage_key, path).filter(|usage| *usage >= 0);
        Some(usage.map_or(0, |usage| limit.saturating_sub(usage)))
    };
    let unified_headroom = group_ancestors(unified)
        .filter_map(|path| memory_headroom(path, MemLimit, MemCurrent, false))
        .min();
    let legacy_headroom = group_ancestors(group.memory.unwrap_or("/"))
        .filter_map(|path| memory_headroom(path, MemLimitV1, MemCurrentV1, true))
        .min();
    let headroom = min_known(unified_headroom, legacy_headroom);
    let available = read(MemAvailable, "/").and_then(|text| {
        let field = text.lines().find_map(|line| {
            let (field, value) = line.split_once(':')?;
            (field == "MemAvailable").then_some(value)
        })?;
        field
            .split_whitespace()
            .next()?
            .parse::<i128>()
            .ok()?
            .checked_mul(1024)
    });
    ResourceReport {
        cpu_slots,
        memory_bytes: reserve(min_known(headroom, available)),
        disk_bytes: reserve(probe.disk_free().map(i128::from)),
    }
}

#[test]
fn hybrid_cpuset_uses_explicit_legacy_controller_membership() {
    use std::collections::BTreeMap;

    let mut probe = RecordedProbe {
        files: BTreeMap::from([
            (
                "/proc/self/cgroup".into(),
                "0::/unified/job\n4:cpuset:/legacy/job\n".into(),
            ),
            (
                "/sys/fs/cgroup/unified/job/cpuset.cpus.effective".into(),
                "0-7".into(),
            ),
            (
                "/sys/fs/cgroup/cpuset/legacy/job/cpuset.effective_cpus".into(),
                "2-3".into(),
            ),
            (
                "/sys/fs/cgroup/cpuset/legacy/job/cpuset.cpus".into(),
                "0-3".into(),
            ),
        ]),
        affinity: Some(8),
        disk: None,
    };
    assert_eq!(report(&probe).cpu_slots, Some(2.0));
    probe
        .files
        .remove("/sys/fs/cgroup/cpuset/legacy/job/cpuset.effective_cpus");
    assert_eq!(report(&probe).cpu_slots, Some(4.0));
    probe
        .files
        .insert("/proc/self/cgroup".into(), "0::/unified/job\n".into());
    assert_eq!(report(&probe).cpu_slots, Some(8.0));
}

#[test]
fn parent_cpu_quota_caps_unlimited_and_tighter_descendants() {
    use std::collections::BTreeMap;

    let mut probe = RecordedProbe {
        files: BTreeMap::from([
            ("/proc/self/cgroup".into(), "0::/tenant/job\n".into()),
            (
                "/sys/fs/cgroup/tenant/job/cpu.max".into(),
                "max 100000".into(),
            ),
            (
                "/sys/fs/cgroup/tenant/cpu.max".into(),
                "100000 100000".into(),
            ),
            ("/sys/fs/cgroup/cpu.max".into(), "200000 100000".into()),
        ]),
        affinity: Some(8),
        disk: None,
    };
    assert_eq!(report(&probe).cpu_slots, Some(1.0));
    probe.files.insert(
        "/sys/fs/cgroup/tenant/job/cpu.max".into(),
        "25000 100000".into(),
    );
    assert_eq!(report(&probe).cpu_slots, Some(0.25));
    probe.files = BTreeMap::from([
        (
            "/proc/self/cgroup".into(),
            "3:cpu,cpuacct:/tenant/job\n".into(),
        ),
        (
            "/sys/fs/cgroup/cpu/tenant/job/cpu.cfs_quota_us".into(),
            "-1".into(),
        ),
        (
            "/sys/fs/cgroup/cpu/tenant/cpu.cfs_quota_us".into(),
            "50000".into(),
        ),
        (
            "/sys/fs/cgroup/cpu/tenant/cpu.cfs_period_us".into(),
            "100000".into(),
        ),
    ]);
    assert_eq!(report(&probe).cpu_slots, Some(0.5));
    assert_eq!(
        group_ancestors("/a/b").collect::<Vec<_>>(),
        ["/a/b", "/a", "/"]
    );
    assert_eq!(group_ancestors("/").collect::<Vec<_>>(), ["/"]);
    assert_eq!(group_ancestors("/a/../b").count(), 0);
}

#[test]
fn parent_memory_headroom_counts_siblings() {
    use std::collections::BTreeMap;

    let mut probe = RecordedProbe {
        files: BTreeMap::from([
            ("/proc/self/cgroup".into(), "0::/tenant/job\n".into()),
            ("/sys/fs/cgroup/tenant/job/memory.max".into(), "max".into()),
            (
                "/sys/fs/cgroup/tenant/memory.max".into(),
                "1073741824".into(),
            ),
            (
                "/sys/fs/cgroup/tenant/memory.current".into(),
                "943718400".into(),
            ),
            ("/proc/meminfo".into(), "MemAvailable: 8388608 kB\n".into()),
        ]),
        affinity: Some(8),
        disk: None,
    };
    assert_eq!(report(&probe).memory_bytes, Some(0));
    probe.files.insert(
        "/sys/fs/cgroup/tenant/memory.current".into(),
        "536870912".into(),
    );
    assert_eq!(report(&probe).memory_bytes, Some(384 * 1024 * 1024));
    probe.files.insert(
        "/sys/fs/cgroup/tenant/job/memory.max".into(),
        "268435456".into(),
    );
    probe.files.insert(
        "/sys/fs/cgroup/tenant/job/memory.current".into(),
        "67108864".into(),
    );
    assert_eq!(report(&probe).memory_bytes, Some(64 * 1024 * 1024));
    probe.files.remove("/sys/fs/cgroup/tenant/memory.current");
    assert_eq!(report(&probe).memory_bytes, Some(0));
    probe.files = BTreeMap::from([
        ("/proc/self/cgroup".into(), "5:memory:/tenant/job\n".into()),
        (
            "/sys/fs/cgroup/memory/tenant/job/memory.limit_in_bytes".into(),
            (1i128 << 60).to_string(),
        ),
        (
            "/sys/fs/cgroup/memory/tenant/memory.limit_in_bytes".into(),
            "1073741824".into(),
        ),
        (
            "/sys/fs/cgroup/memory/tenant/memory.usage_in_bytes".into(),
            "536870912".into(),
        ),
    ]);
    assert_eq!(report(&probe).memory_bytes, Some(384 * 1024 * 1024));
}

fn mount(fd: &OwnedFd, expected: FsWord) -> bool {
    fstatfs(fd).is_ok_and(|info| info.f_type == expected)
}

fn subdir(root: &OwnedFd, path: &str) -> Option<OwnedFd> {
    openat(root, path, DIR, Mode::empty()).ok()
}

fn descent(root: &OwnedFd, relative: &str) -> Option<OwnedFd> {
    let mut parts = relative.split('/').filter(|part| !part.is_empty());
    let Some(first) = parts.next() else {
        return subdir(root, ".");
    };
    // The caller already owns a pinned root. Start the walk there instead
    // of opening an extra descriptor for "." on every nonempty path.
    let mut dir = subdir(root, first)?;
    for part in parts {
        dir = subdir(&dir, part)?;
    }
    Some(dir)
}

fn verified_descent(root: &OwnedFd, relative: &str, magic: FsWord) -> Option<OwnedFd> {
    let mut dir = subdir(root, ".").filter(|fd| mount(fd, magic))?;
    for part in relative.split('/').filter(|part| !part.is_empty()) {
        dir = subdir(&dir, part).filter(|fd| mount(fd, magic))?;
    }
    Some(dir)
}

fn read_ascii(dir: &OwnedFd, name: &'static str, limit: usize, expected: FsWord) -> Option<String> {
    let fd = openat(dir, name, READ, Mode::empty()).ok()?;
    if !mount(&fd, expected)
        || FileType::from_raw_mode(fstat(&fd).ok()?.st_mode) != FileType::RegularFile
    {
        return None;
    }
    let mut result = Vec::new();
    File::from(fd)
        .take((limit + 1) as u64)
        .read_to_end(&mut result)
        .ok()?;
    if result.len() > limit || !result.is_ascii() {
        return None;
    }
    String::from_utf8(result).ok()
}

// Keep only the ancestors of one validated membership path, per controller
// and per observation. A missing child does not discard the pinned parents.
struct GroupDirectories {
    relative: String,
    dirs: Vec<OwnedFd>,
}

impl GroupDirectories {
    fn new(root: &OwnedFd, group: &str, magic: FsWord) -> Option<Self> {
        let relative = group_path(group)?;
        let root = subdir(root, ".").filter(|fd| mount(fd, magic))?;
        let mut dirs = vec![root];
        for part in relative.split('/').filter(|part| !part.is_empty()) {
            let Some(child) = subdir(dirs.last()?, part).filter(|fd| mount(fd, magic)) else {
                break;
            };
            dirs.push(child);
        }
        Some(Self {
            relative: relative.to_owned(),
            dirs,
        })
    }

    fn get(&self, group: &str) -> Option<&OwnedFd> {
        let relative = group_path(group)?;
        if relative.is_empty() {
            return self.dirs.first();
        }
        if relative != self.relative
            && !self
                .relative
                .strip_prefix(relative)
                .is_some_and(|suffix| suffix.starts_with('/'))
        {
            return None;
        }
        self.dirs.get(relative.split('/').count())
    }
}

struct LinuxProbe<'a> {
    proc: Option<OwnedFd>,
    sys: Option<OwnedFd>,
    cgroups: Option<OwnedFd>,
    unified_dirs: OnceCell<Option<GroupDirectories>>,
    cpu_dirs: OnceCell<Option<GroupDirectories>>,
    cpuset_dir: OnceCell<Option<OwnedFd>>,
    memory_dirs: OnceCell<Option<GroupDirectories>>,
    registry: BorrowedFd<'a>,
}

impl<'a> LinuxProbe<'a> {
    fn new(registry: BorrowedFd<'a>) -> Self {
        let kernel = |name, magic| {
            open(name, DIR, Mode::empty())
                .ok()
                .filter(|fd| mount(fd, magic))
        };
        let proc = kernel("/proc", PROC_SUPER_MAGIC);
        let sys = kernel("/sys", SYSFS_MAGIC);
        let cgroups = sys.as_ref().and_then(|fd| descent(fd, "fs/cgroup"));
        Self {
            proc,
            sys,
            cgroups,
            unified_dirs: OnceCell::new(),
            cpu_dirs: OnceCell::new(),
            cpuset_dir: OnceCell::new(),
            memory_dirs: OnceCell::new(),
            registry,
        }
    }

    fn controller(&self, controller: &str) -> Option<OwnedFd> {
        let root = self.cgroups.as_ref()?;
        let direct = subdir(root, controller);
        if controller != "cpu" || direct.is_some() {
            return direct;
        }
        // Some v1 kernels co-mount cpu and cpuacct. Accept only that exact
        // in-tree alias; never follow an arbitrary controller symlink.
        let alias = readlinkat(root, "cpu", Vec::new()).ok()?;
        legacy_cpu_alias(alias.to_bytes()).and_then(|name| subdir(root, name))
    }
}

fn legacy_cpu_alias(alias: &[u8]) -> Option<&str> {
    match alias.strip_prefix(b"/sys/fs/cgroup/").unwrap_or(alias) {
        b"cpu,cpuacct" => Some("cpu,cpuacct"),
        b"cpuacct,cpu" => Some("cpuacct,cpu"),
        _ => None,
    }
}

impl Probe for LinuxProbe<'_> {
    fn text(&self, input: Input, group: &str) -> Option<String> {
        let (source, name, limit) = input.source();
        let (dir, magic) = match source {
            SourceDir::SelfProc => (
                subdir(self.proc.as_ref()?, &std::process::id().to_string())?,
                PROC_SUPER_MAGIC,
            ),
            SourceDir::Proc => {
                return read_ascii(self.proc.as_ref()?, name, limit, PROC_SUPER_MAGIC);
            }
            SourceDir::SysCpu => (
                descent(self.sys.as_ref()?, "devices/system/cpu")?,
                SYSFS_MAGIC,
            ),
            SourceDir::Unified => {
                let dirs = self.unified_dirs.get_or_init(|| {
                    GroupDirectories::new(self.cgroups.as_ref()?, group, CGROUP_V2_MAGIC)
                });
                return read_ascii(dirs.as_ref()?.get(group)?, name, limit, CGROUP_V2_MAGIC);
            }
            SourceDir::Legacy("cpuset") => {
                // Both cpuset files are read at the same leaf. Do not retain
                // the entire hierarchy when only one directory is needed.
                let dir = self.cpuset_dir.get_or_init(|| {
                    verified_descent(
                        &self.controller("cpuset")?,
                        group_path(group)?,
                        CGROUP_V1_MAGIC,
                    )
                });
                return read_ascii(dir.as_ref()?, name, limit, CGROUP_V1_MAGIC);
            }
            SourceDir::Legacy(controller) => {
                let cache = match controller {
                    "cpu" => &self.cpu_dirs,
                    "memory" => &self.memory_dirs,
                    _ => return None,
                };
                let dirs = cache.get_or_init(|| {
                    GroupDirectories::new(&self.controller(controller)?, group, CGROUP_V1_MAGIC)
                });
                return read_ascii(dirs.as_ref()?.get(group)?, name, limit, CGROUP_V1_MAGIC);
            }
        };
        read_ascii(&dir, name, limit, magic)
    }

    fn affinity(&self) -> Option<u32> {
        sched_getaffinity(None).ok().map(|mask| mask.count())
    }

    fn disk_free(&self) -> Option<u64> {
        let stat = fstatvfs(self.registry).ok()?;
        stat.f_bavail.checked_mul(stat.f_frsize)
    }
}

/// Validates the fixture once and keeps its exact directory FD for statvfs.
#[cfg(test)]
pub(super) struct RegistrySampler<'a> {
    fixture: Fixture<'a>,
}

#[cfg(test)]
impl<'a> RegistrySampler<'a> {
    pub(super) fn open(path: &'a Path) -> Result<Self, Failure> {
        let fixture = Fixture::open_disposable(path, false)?;
        // An arbitrary private directory is not a registry. Never create it or
        // repair its permissions/schema to obtain a disk number.
        drop(fixture.database()?);
        Ok(Self { fixture })
    }

    pub(super) fn observe(&self) -> ResourceReport {
        observe_validated_snapshot(&self.fixture)
    }
}

/// The caller must have validated its closed database through the same fixture.
pub(super) fn observe_validated_snapshot(fixture: &Fixture<'_>) -> ResourceReport {
    observe_registry(fixture.root().fd())
}

/// Keep resource observation on the same validated registry descriptor.
pub(super) fn observe_registry(directory: BorrowedFd<'_>) -> ResourceReport {
    report(&LinuxProbe::new(directory))
}

#[cfg(test)]
#[derive(Deserialize)]
struct RecordedProbe {
    files: std::collections::BTreeMap<String, String>,
    affinity: Option<u32>,
    disk: Option<u64>,
}

#[cfg(test)]
impl Probe for RecordedProbe {
    fn text(&self, input: Input, group: &str) -> Option<String> {
        let path = input.oracle_path(group)?;
        let text = self.files.get(&path)?;
        (text.is_ascii() && text.len() <= input.source().2).then(|| text.clone())
    }
    fn affinity(&self) -> Option<u32> {
        self.affinity
    }
    fn disk_free(&self) -> Option<u64> {
        self.disk
    }
}

#[cfg(test)]
#[derive(Deserialize)]
struct Oracle {
    name: String,
    #[serde(flatten)]
    probe: RecordedProbe,
    expected: ResourceReport,
}

#[cfg(test)]
fn monotonic_ns() -> u64 {
    use rustix::time::{ClockId, clock_gettime};
    let clock = clock_gettime(ClockId::Monotonic);
    (clock.tv_sec as u64) * 1_000_000_000 + clock.tv_nsec as u64
}

#[test]
#[ignore = "check_resource_report.py supplies real Python oracles and a private registry"]
fn matches_actual_resource_report() {
    use serde_json::json;
    use std::{
        env,
        io::{self, Write},
        path::PathBuf,
    };
    let path = PathBuf::from(env::var_os("MCP_LAB_RESOURCE_FIXTURE").expect("disposable fixture"));
    let sampler = RegistrySampler::open(&path).unwrap();
    let fixture = &sampler.fixture;
    let cases: Vec<Oracle> = serde_json::from_slice(
        &fixture
            .root()
            .read_file("resource-oracles.json", 96 * 1024)
            .unwrap(),
    )
    .unwrap();
    for case in cases {
        assert_eq!(report(&case.probe), case.expected, "{}", case.name);
    }
    let registry = fixture.root().fd();
    let identity = fstat(registry).unwrap();
    println!("RESOURCE_READY");
    io::stdout().flush().unwrap();
    // The test driver issues at most five paired reads; no loops run unprompted.
    let mut input = io::stdin().lock();
    for _ in 0..5 {
        let mut frame = [0; 7];
        match input.read_exact(&mut frame) {
            Ok(()) => assert_eq!(&frame, b"sample\n"),
            Err(refused) if refused.kind() == io::ErrorKind::UnexpectedEof => break,
            Err(refused) => panic!("test driver failed: {refused}"),
        }
        let start = monotonic_ns();
        let report = sampler.observe();
        let end = monotonic_ns();
        println!(
            "RESOURCE_SAMPLE {}",
            json!({
                "report": report, "device": identity.st_dev, "inode": identity.st_ino,
                "start_ns": start, "end_ns": end,
            })
        );
        io::stdout().flush().unwrap();
    }
}

#[test]
fn descent_preserves_root_and_nested_identity_without_following_links() -> Result<(), Failure> {
    let root = open("/proc", DIR, Mode::empty())?;
    let identity = |fd: &OwnedFd| -> Result<_, Failure> {
        let stat = fstat(fd)?;
        Ok((stat.st_dev, stat.st_ino))
    };
    assert_eq!(identity(&descent(&root, "").unwrap())?, identity(&root)?);
    let nested = descent(&root, "sys/kernel").unwrap();
    let direct = open("/proc/sys/kernel", DIR, Mode::empty())?;
    assert_eq!(identity(&nested)?, identity(&direct)?);
    assert!(descent(&root, "self").is_none());
    assert!(descent(&root, "self/fd").is_none());
    Ok(())
}

#[test]
fn kernel_walk_never_uses_cgroup_parent_paths_or_general_aliases() {
    assert_eq!(group_path("/"), Some(""));
    assert_eq!(
        group_path("/user.slice/worker.scope"),
        Some("user.slice/worker.scope")
    );
    for rejected in [
        "relative",
        "/../../host",
        "/group/../host",
        "/./host",
        "/foo//bar",
        "/foo\0bar",
    ] {
        assert!(group_path(rejected).is_none());
    }
    assert_eq!(legacy_cpu_alias(b"cpu,cpuacct"), Some("cpu,cpuacct"));
    assert_eq!(
        legacy_cpu_alias(b"/sys/fs/cgroup/cpuacct,cpu"),
        Some("cpuacct,cpu")
    );
    assert!(legacy_cpu_alias(b"../../../cpu,cpuacct").is_none());
    assert!(legacy_cpu_alias(b"/proc/cpu,cpuacct").is_none());
}

#[test]
fn pinned_group_walk_reuses_ancestors_and_refuses_other_paths() -> Result<(), Failure> {
    use std::{fs, path::PathBuf};
    struct Scratch(PathBuf);
    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    let path = std::env::temp_dir().join(format!("mcp-lab-cgroup-{}", uuid::Uuid::new_v4()));
    fs::create_dir(&path)?;
    let scratch = Scratch(path);
    let root = open(&scratch.0, DIR, Mode::empty())?;
    let magic = fstatfs(&root)?.f_type;
    for depth in [1, 8, 64] {
        let relative = vec!["x"; depth].join("/");
        fs::create_dir_all(scratch.0.join(&relative))?;
        let group = format!("/{relative}");
        let dirs = GroupDirectories::new(&root, &group, magic).unwrap();
        assert_eq!(dirs.dirs.len(), depth + 1);
        let leaf = verified_descent(&root, &relative, magic).unwrap();
        let pinned = dirs.get(&group).unwrap();
        let (left, right) = (fstat(&leaf)?, fstat(pinned)?);
        assert_eq!((left.st_dev, left.st_ino), (right.st_dev, right.st_ino));
        assert!(verified_descent(&root, &relative, magic ^ 1).is_none());
        for ancestor in group_ancestors(&group) {
            let pinned = dirs.get(ancestor).unwrap();
            let direct = descent(&root, group_path(ancestor).unwrap()).unwrap();
            let (left, right) = (fstat(pinned)?, fstat(&direct)?);
            assert_eq!((left.st_dev, left.st_ino), (right.st_dev, right.st_ino));
        }
        assert!(dirs.get("/x-other").is_none());
        assert!(dirs.get("/x/../x").is_none());
    }
    std::os::unix::fs::symlink("x", scratch.0.join("link"))?;
    assert!(verified_descent(&root, "link/child", magic).is_none());
    let dirs = GroupDirectories::new(&root, "/link/child", magic).unwrap();
    assert!(dirs.get("/link/child").is_none());
    assert!(dirs.get("/link").is_none());
    assert!(dirs.get("/").is_some());
    let dirs = GroupDirectories::new(&root, "/x/missing", magic).unwrap();
    assert!(dirs.get("/x/missing").is_none());
    assert!(dirs.get("/x").is_some());
    assert!(GroupDirectories::new(&root, "/../x", magic).is_none());
    Ok(())
}

#[test]
fn live_resource_probe_reuses_verified_kernel_directories() -> Result<(), Failure> {
    use std::os::fd::AsFd;

    let registry = open("/tmp", DIR, Mode::empty())?;
    let probe = LinuxProbe::new(registry.as_fd());
    let membership = probe
        .text(Input::Membership, "/")
        .ok_or("membership unavailable")?;
    let groups = memberships(&membership);
    if let Some(group) = groups.v2 {
        let _ = probe.text(Input::CpuMax, group);
        if let Some(dirs) = probe.unified_dirs.get().and_then(Option::as_ref) {
            for ancestor in group_ancestors(group) {
                let pinned = dirs.get(ancestor);
                let direct = descent(
                    probe.cgroups.as_ref().unwrap(),
                    group_path(ancestor).unwrap(),
                )
                .filter(|fd| mount(fd, CGROUP_V2_MAGIC));
                if let (Some(left), Some(right)) = (pinned, direct.as_ref()) {
                    let (left, right) = (fstat(left)?, fstat(right)?);
                    assert_eq!((left.st_dev, left.st_ino), (right.st_dev, right.st_ino));
                }
            }
        }
    }
    let report = report(&probe);
    assert!(
        report
            .cpu_slots
            .is_some_and(|cpu| cpu > 0.0 && cpu.is_finite())
    );
    assert!(report.disk_bytes.is_some());
    Ok(())
}
