//! Experimental Linux x86-64 OpenSpec adapter. Fixture-only, no sandbox fallback.
use std::{
    fmt,
    fs::{File, Metadata},
    io::{Read, Seek, Write},
    os::{
        fd::{AsFd, AsRawFd},
        unix::fs::MetadataExt,
    },
    path::{Path, PathBuf},
    process::Command,
    sync::Mutex,
    time::Duration,
};

use rustix::fs::{MemfdFlags, SealFlags, fcntl_add_seals, memfd_create};
use serde::Deserialize;
use sha2::{Digest, Sha256};

use crate::{
    Failure, Payload,
    fixture::Fixture,
    native_process::{Output, ProcessError, bounded},
    openspec::{Selected, StoreError, is_item, select},
};

// ELF from the linux/amd64 v2.3.0 archive in versions/components.lock.json.
// Verify the archive pin before staging; this second pin authenticates the
// actual bytes given to the fixture launcher, not a mutable install receipt.
const BINARY_SIZE: u64 = 93_599_712;
const BINARY_SHA: &str = "4293cebe178a24a21f9de88ec349fa695e33ec619fbb8f16a3dd0cee92ace5cf";
const DEADLINE: Duration = Duration::from_secs(30);
const COMBINED_BYTES: usize = 1_000_000;
const EXEC: &str = "/mcp-native/openspec";
const LOADER: &str = "ld-linux-x86-64.so.2";
const LIBS: &[&str] = &["libc.so.6", "libm.so.6", "libpthread.so.0", "libdl.so.2"];

// One sealed executable and one sandbox at a time; refuse competing native calls.
static NATIVE: Mutex<Option<Sealed>> = Mutex::new(None);

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Tool {
    List,
    Show,
    Validate,
    #[allow(dead_code)]
    Instructions,
}

impl Tool {
    pub(super) fn permits(self, key: &str) -> bool {
        match self {
            Self::List => matches!(key, "workspace_id" | "item_type" | "sort"),
            Self::Show => matches!(key, "workspace_id" | "item_type" | "item_name"),
            Self::Validate => matches!(key, "workspace_id" | "change"),
            Self::Instructions => matches!(key, "workspace_id" | "artifact" | "change"),
        }
    }
}

#[derive(Deserialize)]
struct ListArgs {
    workspace_id: String,
    #[serde(default = "changes")]
    item_type: String,
    #[serde(default = "recent")]
    sort: String,
}

fn changes() -> String {
    "changes".into()
}
fn recent() -> String {
    "recent".into()
}

#[derive(Deserialize)]
struct ShowArgs {
    workspace_id: String,
    item_name: String,
    item_type: Option<String>,
}

#[derive(Deserialize)]
struct ValidateArgs {
    workspace_id: String,
    change: String,
}

#[derive(Deserialize)]
struct InstructionsArgs {
    workspace_id: String,
    artifact: String,
    change: Option<String>,
}

#[derive(Debug)]
pub(super) enum ReadError {
    Generic,
    Workspace,
    Inaccessible,
    Unsafe,
    InvalidArgument,
    MissingComponent,
    Start,
    Timeout,
    OutputLimit,
    Operation,
}

impl fmt::Display for ReadError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let (code, hint) = match self {
            Self::Generic => return f.write_str("Error executing tool openspec_list"),
            Self::Workspace => (
                "workspace_unavailable",
                "Select an available registered workspace.",
            ),
            Self::Inaccessible => (
                "metadata_inaccessible",
                "Check the selected workspace metadata permissions.",
            ),
            Self::Unsafe => (
                "metadata_unsafe",
                "Check metadata layout, symlinks and store integrity.",
            ),
            Self::InvalidArgument => ("invalid_argument", "Use a supported query and sort option."),
            Self::MissingComponent => (
                "component_missing",
                "Install and qualify the pinned Developer component.",
            ),
            Self::Start => (
                "start_failed",
                "The pinned component could not start; check component qualification.",
            ),
            Self::Timeout => (
                "timeout",
                "The native read exceeded its deadline; inspect workspace size and load.",
            ),
            Self::OutputLimit => (
                "output_limit",
                "The native read exceeded its output budget; narrow the query.",
            ),
            Self::Operation => (
                "operation_failed",
                "The bounded native read failed; check workspace and component health.",
            ),
        };
        write!(
            f,
            "Error executing tool openspec_list: openspec.{code}: {hint}"
        )
    }
}

impl std::error::Error for ReadError {}

impl From<StoreError> for ReadError {
    fn from(error: StoreError) -> Self {
        match error {
            StoreError::Workspace => Self::Workspace,
            StoreError::Inaccessible => Self::Inaccessible,
            StoreError::Unsafe
            | StoreError::Unavailable
            | StoreError::Conflict
            | StoreError::Incomplete => Self::Unsafe,
        }
    }
}

impl From<ProcessError> for ReadError {
    fn from(error: ProcessError) -> Self {
        match error {
            ProcessError::Start => Self::Start,
            ProcessError::Timeout => Self::Timeout,
            ProcessError::OutputLimit => Self::OutputLimit,
            ProcessError::Io | ProcessError::Utf8 => Self::Operation,
        }
    }
}

enum AbsentStore {
    Empty(&'static str),
    Scaffold,
}

struct Invocation {
    workspace: String,
    words: Vec<String>,
    absent: Option<AbsentStore>,
}

fn args(tool: Tool, arguments: serde_json::Value) -> Result<Invocation, ReadError> {
    let (workspace, words, absent) = match tool {
        Tool::List => {
            let args: ListArgs =
                serde_json::from_value(arguments).map_err(|_| ReadError::Generic)?;
            let empty = match args.item_type.as_str() {
                "changes" => r#"{"changes":[]}"#,
                "specs" => r#"{"specs":[]}"#,
                _ => return Err(ReadError::Generic),
            };
            if args.sort != "name" && args.sort != "recent" {
                return Err(ReadError::InvalidArgument);
            }
            let mut words = vec!["list".into(), "--json".into(), "--sort".into(), args.sort];
            if args.item_type == "specs" {
                words.push("--specs".into());
            }
            (args.workspace_id, words, Some(AbsentStore::Empty(empty)))
        }
        Tool::Show => {
            let args: ShowArgs =
                serde_json::from_value(arguments).map_err(|_| ReadError::Generic)?;
            if !is_item(&args.item_name) {
                return Err(ReadError::Generic);
            }
            let mut words = vec![
                "show".into(),
                args.item_name,
                "--json".into(),
                "--no-interactive".into(),
            ];
            if let Some(kind) = args.item_type {
                if kind != "change" && kind != "spec" {
                    return Err(ReadError::Generic);
                }
                words.extend(["--type".into(), kind]);
            }
            (args.workspace_id, words, None)
        }
        Tool::Validate => {
            let args: ValidateArgs =
                serde_json::from_value(arguments).map_err(|_| ReadError::Generic)?;
            if !is_item(&args.change) {
                return Err(ReadError::Generic);
            }
            (
                args.workspace_id,
                vec![
                    "validate".into(),
                    args.change,
                    "--strict".into(),
                    "--json".into(),
                    "--no-interactive".into(),
                ],
                None,
            )
        }
        Tool::Instructions => {
            let args: InstructionsArgs =
                serde_json::from_value(arguments).map_err(|_| ReadError::Generic)?;
            let absent = match (args.artifact.as_str(), args.change.as_deref()) {
                ("create", None) => Some(AbsentStore::Scaffold),
                ("proposal" | "specs" | "design" | "tasks" | "apply" | "archive", Some(change))
                    if is_item(change) =>
                {
                    None
                }
                _ => return Err(ReadError::Generic),
            };
            let mut words = vec!["instructions".into(), args.artifact, "--json".into()];
            if let Some(change) = args.change {
                words.extend(["--change".into(), change]);
            }
            (args.workspace_id, words, absent)
        }
    };
    Ok(Invocation {
        workspace,
        words,
        absent,
    })
}

type Identity = (u64, u64, u64, i64, i64, i64, i64, u32);

struct Sealed {
    identity: Identity,
    file: File,
}

fn identity(info: Metadata) -> Identity {
    (
        info.dev(),
        info.ino(),
        info.len(),
        info.mtime(),
        info.mtime_nsec(),
        info.ctime(),
        info.ctime_nsec(),
        info.mode(),
    )
}

fn seal(source: File, before: Identity) -> Result<Sealed, Failure> {
    if before.2 != BINARY_SIZE {
        return Err("wrong pinned OpenSpec binary size".into());
    }
    let mut sealed = File::from(memfd_create(
        "mcp-lab-openspec",
        MemfdFlags::CLOEXEC | MemfdFlags::ALLOW_SEALING,
    )?);
    let mut source = source.take(BINARY_SIZE + 1);
    let mut sha = Sha256::new();
    let mut buffer = [0; 65536];
    loop {
        let n = source.read(&mut buffer)?;
        if n == 0 {
            break;
        }
        sha.update(&buffer[..n]);
        sealed.write_all(&buffer[..n])?;
    }
    let digest = crate::lower_hex(&sha.finalize());
    if digest != BINARY_SHA || identity(source.get_ref().metadata()?) != before {
        return Err("OpenSpec binary did not match its pin".into());
    }
    fcntl_add_seals(
        &sealed,
        SealFlags::WRITE | SealFlags::GROW | SealFlags::SHRINK | SealFlags::SEAL,
    )?;
    Ok(Sealed {
        identity: before,
        file: sealed,
    })
}

fn executable<'a>(
    fixture: &Fixture<'_>,
    cached: &'a mut Option<Sealed>,
) -> Result<&'a File, ReadError> {
    let source = fixture
        .root()
        .subdir("native")
        .and_then(|dir| dir.open_file("openspec", BINARY_SIZE))
        .map_err(|_| ReadError::MissingComponent)?;
    let before = identity(source.metadata().map_err(|_| ReadError::MissingComponent)?);
    if cached.as_ref().is_none_or(|value| value.identity != before) {
        *cached = Some(seal(source, before).map_err(|_| ReadError::MissingComponent)?);
    }
    let file = &mut cached.as_mut().ok_or(ReadError::MissingComponent)?.file;
    file.rewind().map_err(|_| ReadError::Start)?;
    Ok(file)
}

fn system_library(name: &str) -> Result<std::path::PathBuf, ReadError> {
    [
        "/usr/lib/x86_64-linux-gnu",
        "/lib/x86_64-linux-gnu",
        "/lib64",
        "/usr/lib64",
        "/usr/lib",
    ]
    .iter()
    .map(|root| Path::new(root).join(name))
    .find(|path| path.is_file())
    .ok_or(ReadError::Start)
}

pub(super) enum SandboxRoot {
    Selected(Selected),
    Scaffold(PathBuf),
}

pub(super) fn disposable_root(fixture: &Fixture<'_>) -> Result<PathBuf, ReadError> {
    const ALPHABET: &[u8] = b"abcdefghijklmnopqrstuvwxyz0123456789_";
    let mut suffix = [0; 8];
    getrandom::fill(&mut suffix).map_err(|_| ReadError::Start)?;
    let mut leaf = String::from("tmp");
    leaf.extend(suffix.map(|byte| char::from(ALPHABET[usize::from(byte) % ALPHABET.len()])));
    Ok(fixture.path().join(leaf))
}

pub(super) fn run(
    fixture: &Fixture<'_>,
    root: SandboxRoot,
    words: &[String],
) -> Result<Output, ReadError> {
    if let SandboxRoot::Selected(selected) = &root {
        selected.check_native_layout()?;
    }
    let mut state = NATIVE.try_lock().map_err(|_| ReadError::Operation)?;
    let binary = executable(fixture, &mut state)?;
    let mut passed = Vec::with_capacity(2);
    passed.push(binary.as_fd());
    let mut command = Command::new("/usr/bin/bwrap");
    command
        .env_clear()
        .current_dir("/")
        .args([
            "--unshare-all",
            "--unshare-net",
            "--die-with-parent",
            "--new-session",
            "--cap-drop",
            "ALL",
            "--clearenv",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--size",
            "16777216",
            "--tmpfs",
            "/tmp",
            "--perms",
            "0555",
            "--file",
        ])
        .arg(binary.as_raw_fd().to_string())
        .arg(EXEC);
    let workspace = match &root {
        SandboxRoot::Selected(selected) => {
            let fd = selected.openspec.fd();
            command
                .arg("--ro-bind-fd")
                .arg(fd.as_raw_fd().to_string())
                .arg(selected.workspace.join("openspec"));
            passed.push(fd);
            &selected.workspace
        }
        SandboxRoot::Scaffold(path) => {
            // bwrap creates only these empty folders inside the existing
            // private /tmp mount. No directory from the host is bound here.
            let openspec = path.join("openspec");
            command
                .args(["--perms", "0700", "--dir"])
                .arg(path)
                .arg("--dir")
                .arg(&openspec);
            for name in ["changes", "specs"] {
                command
                    .args(["--perms", "0700", "--dir"])
                    .arg(openspec.join(name));
            }
            path
        }
    };
    command
        .arg("--chdir")
        .arg(workspace)
        .arg("--ro-bind")
        .arg(system_library(LOADER)?)
        .arg("/lib64/ld-linux-x86-64.so.2");
    for lib in LIBS {
        command
            .arg("--ro-bind")
            .arg(system_library(lib)?)
            .arg(format!("/libs/{lib}"));
    }
    for (key, value) in [
        ("HOME", "/tmp"),
        ("TMPDIR", "/tmp"),
        ("PATH", "/bin"),
        ("LC_ALL", "C.UTF-8"),
        ("CI", "true"),
        ("NO_COLOR", "1"),
        ("OPENSPEC_NO_UPDATE_CHECK", "1"),
        ("DO_NOT_TRACK", "1"),
        ("LD_LIBRARY_PATH", "/libs"),
    ] {
        command.args(["--setenv", key, value]);
    }
    command.args(["--", EXEC]).args(words);
    let output = bounded(&mut command, &passed, DEADLINE, COMBINED_BYTES)?;
    if output.returncode != 0 && output.stderr.starts_with("bwrap:") {
        return Err(ReadError::Start);
    }
    Ok(output)
}

pub(super) fn call(
    fixture: &Fixture<'_>,
    tool: Tool,
    parameters: serde_json::Value,
) -> Result<Payload, Failure> {
    // This is a throwaway Linux test domain, not an installed-component loader.
    if !cfg!(target_arch = "x86_64")
        || !fixture.path().starts_with("/tmp")
        || fixture.path() == Path::new("/tmp")
    {
        return Err(ReadError::Start.into());
    }
    let Invocation {
        workspace,
        words,
        absent,
    } = args(tool, parameters)?;
    let output = match (
        select(fixture, &workspace).map_err(ReadError::from)?,
        absent,
    ) {
        (Some(selected), _) => run(fixture, SandboxRoot::Selected(selected), &words)?,
        (None, Some(AbsentStore::Scaffold)) => run(
            fixture,
            SandboxRoot::Scaffold(disposable_root(fixture)?),
            &words,
        )?,
        (None, Some(AbsentStore::Empty(stdout))) => Output {
            returncode: 0,
            stdout: stdout.into(),
            stderr: String::new(),
        },
        (None, None) => return Err(ReadError::Generic.into()),
    };
    Payload::object(output)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn list_permits_only_its_declared_keys() {
        assert!(Tool::List.permits("workspace_id"));
        assert!(Tool::List.permits("item_type"));
        assert!(Tool::List.permits("sort"));
        assert!(!Tool::List.permits("item_name"));
        assert!(!Tool::List.permits("change"));
    }

    #[test]
    fn show_and_validate_permits_are_distinct() {
        assert!(Tool::Show.permits("item_name"));
        assert!(!Tool::Show.permits("change"));
        assert!(Tool::Validate.permits("change"));
        assert!(!Tool::Validate.permits("item_name"));
        assert!(!Tool::Validate.permits("sort"));
    }

    #[test]
    fn only_create_can_scaffold_and_never_takes_a_change() {
        assert!(Tool::Instructions.permits("workspace_id"));
        assert!(Tool::Instructions.permits("artifact"));
        assert!(Tool::Instructions.permits("change"));
        assert!(!Tool::Instructions.permits("args"));
        let invocation = |artifact, change| {
            args(
                Tool::Instructions,
                serde_json::json!({
                    "workspace_id": "w", "artifact": artifact, "change": change,
                }),
            )
        };
        let create = invocation("create", None).unwrap();
        assert!(matches!(create.absent, Some(AbsentStore::Scaffold)));
        assert_eq!(create.words, ["instructions", "create", "--json"]);
        let apply = invocation("apply", Some("change")).unwrap();
        assert!(apply.absent.is_none());
        assert_eq!(
            apply.words,
            ["instructions", "apply", "--json", "--change", "change"]
        );
        for (artifact, change) in [
            ("create", Some("unexpected")),
            ("apply", None),
            ("archive", Some("--help")),
            ("design", Some("../outside")),
            ("--help", Some("change")),
        ] {
            assert!(invocation(artifact, change).is_err());
        }
    }
}
