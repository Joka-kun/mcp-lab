//! Advisory status of known metadata paths. Never open Beads/OpenSpec contents.
use std::os::fd::{AsFd, AsRawFd, BorrowedFd};
use std::path::Path;

use rustix::{
    fs::{Access, AtFlags, CWD, FileType, StatVfsMountFlags, accessat, fstat, fstatvfs},
    io::Errno,
};
use serde::Serialize;
use serde_json::{Map, Value, json};

use crate::{
    Failure, Payload,
    fixture::{Directory, Fixture},
    openspec::{self, Registered, StoreError},
};

#[derive(Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Status {
    Unsafe,
    PermissionDenied,
    Unavailable,
    ReadOnly,
    Missing,
    Incomplete,
    Conflict,
    Ready,
}

impl From<StoreError> for Status {
    fn from(error: StoreError) -> Self {
        match error {
            StoreError::Unsafe => Self::Unsafe,
            StoreError::Inaccessible => Self::PermissionDenied,
            StoreError::Unavailable | StoreError::Workspace => Self::Unavailable,
            StoreError::Conflict => Self::Conflict,
            StoreError::Incomplete => Self::Incomplete,
        }
    }
}

fn syscall_status(error: Errno) -> Status {
    match error {
        Errno::NOENT => Status::Missing,
        Errno::ACCESS | Errno::PERM => Status::PermissionDenied,
        Errno::LOOP | Errno::NOTDIR => Status::Unsafe,
        _ => Status::Unavailable,
    }
}

fn open_status(error: Failure) -> Status {
    error
        .downcast_ref::<Errno>()
        .copied()
        .map_or(Status::Unsafe, syscall_status)
}

fn permissions(fd: BorrowedFd<'_>, directory: bool, write: bool) -> (Status, Status) {
    // access(2) uses the real UID/GID and honours ACLs. The only link resolved
    // here is the kernel's own descriptor link; no path supplied by a caller
    // or mutable filesystem entry is followed after the no-follow open.
    let pinned = format!("/proc/self/fd/{}", fd.as_raw_fd());
    let read = if directory {
        Access::READ_OK | Access::EXEC_OK
    } else {
        Access::READ_OK
    };
    let allowed = |access| accessat(CWD, pinned.as_str(), access, AtFlags::empty());
    if let Err(error) = allowed(read) {
        let status = match error {
            // The entry is still referenced by FD. Missing procfs isn't a
            // missing Beads/OpenSpec file.
            Errno::NOENT => Status::Unavailable,
            other => syscall_status(other),
        };
        return (status, status);
    }
    if !write {
        return (Status::Ready, Status::Ready);
    }
    let status = match fstatvfs(fd) {
        Ok(flags) if flags.f_flag.contains(StatVfsMountFlags::RDONLY) => Status::ReadOnly,
        Ok(_) => allowed(Access::WRITE_OK)
            .err()
            .map_or(Status::Ready, |error| {
                if error == Errno::NOENT {
                    Status::Unavailable
                } else {
                    syscall_status(error)
                }
            }),
        Err(error) => syscall_status(error),
    };
    (Status::Ready, status)
}

fn directory(parent: &Directory, name: &str) -> (Status, Option<Directory>) {
    match parent.optional_stat_subdir(name, false) {
        Ok(Some(dir)) => (permissions(dir.fd(), true, false).0, Some(dir)),
        Ok(None) => (Status::Missing, None),
        Err(error) => (open_status(error), None),
    }
}

fn at(parent: &Directory, name: &str, kind: FileType, write: bool) -> (Status, Status) {
    let result = (|| {
        let fd = parent.entry_fd(name).map_err(open_status)?;
        let stat = fstat(&fd).map_err(syscall_status)?;
        if FileType::from_raw_mode(stat.st_mode) != kind
            || kind == FileType::RegularFile && stat.st_nlink != 1
        {
            return Err(Status::Unsafe);
        }
        Ok(permissions(fd.as_fd(), kind == FileType::Directory, write))
    })();
    result.unwrap_or_else(|status| (status, status))
}

fn gate(parent: &Directory, name: &str) -> Status {
    let (_, gate) = at(parent, name, FileType::RegularFile, true);
    if gate == Status::Missing {
        permissions(parent.fd(), true, true).1
    } else {
        gate
    }
}

fn aggregate<const N: usize>(checks: [Status; N]) -> Status {
    // Missing is reported as incomplete only for known initialized stores.
    for status in [
        Status::Unsafe,
        Status::PermissionDenied,
        Status::Unavailable,
        Status::ReadOnly,
        Status::Missing,
    ] {
        if checks.contains(&status) {
            return if status == Status::Missing {
                Status::Incomplete
            } else {
                status
            };
        }
    }
    Status::Ready
}

fn beads(fixture: &Fixture<'_>, workspace_id: &str, known: &Registered) -> Value {
    let (local, local_dir) = directory(&known.source, ".beads");
    let (parent, external_parent) = directory(fixture.root(), "beads");
    let (external, external_dir) = match external_parent.as_ref() {
        Some(dir) if parent == Status::Ready => directory(dir, workspace_id),
        _ => (parent, None),
    };
    let (location, initial, selected) = if local != Status::Missing {
        ("workspace", local, local_dir.as_ref())
    } else {
        ("external", external, external_dir.as_ref())
    };
    let (status, checks) = if local == Status::Ready && external != Status::Missing {
        (
            if external == Status::Ready {
                Status::Conflict
            } else {
                external
            },
            json!({}),
        )
    } else if let Some(store) = selected.filter(|_| initial == Status::Ready) {
        let config = at(store, "config.yaml", FileType::RegularFile, false).0;
        let dolt = at(store, "embeddeddolt", FileType::Directory, true).1;
        let workspace_gate = if location == "workspace" {
            gate(&known.source, ".beads.gate.lock")
        } else {
            gate(
                external_parent.as_ref().expect("selected external parent"),
                &format!("{workspace_id}.gate.lock"),
            )
        };
        let dolt_gate = gate(store, "embeddeddolt.gate.lock");
        (
            aggregate([config, dolt, workspace_gate, dolt_gate]),
            json!({
                "config": config, "dolt": dolt, "workspace_gate": workspace_gate, "dolt_gate": dolt_gate,
            }),
        )
    } else {
        (initial, json!({}))
    };
    json!({"location": location, "status": status, "local": local, "external": external, "checks": checks})
}

fn specs(fixture: &Fixture<'_>, workspace_id: &str, known: &Registered) -> Value {
    let (status, readable, checks, location) =
        match openspec::probe_store(fixture, workspace_id, known) {
            Ok(Some(selected)) => {
                let initial = permissions(selected.openspec.fd(), true, false).0;
                let location = if selected.workspace == known.workspace {
                    "workspace"
                } else {
                    "external"
                };
                if initial != Status::Ready {
                    (initial, false, json!({}), location)
                } else {
                    let (read_changes, changes) =
                        at(&selected.openspec, "changes", FileType::Directory, true);
                    let (read_specs, specs) =
                        at(&selected.openspec, "specs", FileType::Directory, true);
                    let readable = [read_changes, read_specs]
                        .into_iter()
                        .all(|status| matches!(status, Status::Ready | Status::Missing));
                    (
                        aggregate([changes, specs]),
                        readable,
                        json!({"changes": changes, "specs": specs}),
                        location,
                    )
                }
            }
            Ok(None) => (Status::Missing, false, json!({}), "external"),
            Err(error) => {
                return json!({"location": "unknown", "status": Status::from(error),
                                       "readable": false, "checks": {}});
            }
        };
    json!({"status": status, "readable": readable, "checks": checks, "location": location})
}

#[derive(Debug)]
pub(super) struct ArgumentError(&'static str);

impl std::fmt::Display for ArgumentError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(self.0)
    }
}

impl std::error::Error for ArgumentError {}

pub(super) fn status(path: &Path, args: Map<String, Value>) -> Result<Payload, Failure> {
    let workspace_id = match args.get("workspace_id") {
        Some(Value::String(id)) => id.as_str(),
        None => return Err(ArgumentError("workspace_id: Field required").into()),
        _ => return Err(ArgumentError("workspace_id: Input should be a valid string").into()),
    };
    // Never use the writable fixture or ordinary operator state even if the
    // process has another MCP tool that writes to a separate disposable DB.
    let fixture = Fixture::open_rollback_snapshot(path)?;
    let known = openspec::registered(&fixture, workspace_id)
        .map_err(|_| "unavailable fixture workspace")?;
    let spec = specs(&fixture, workspace_id, &known);
    Payload::object(json!({
        "workspace_id": workspace_id, "beads": beads(&fixture, workspace_id, &known), "openspec": spec,
    }))
}
