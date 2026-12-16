//! Fixed Git inventory over ordinary Git roots in the explicit synthetic fixture.
use std::{
    collections::HashMap,
    os::fd::AsRawFd,
    path::{Path, PathBuf},
    process::Command,
    time::{Duration, Instant},
};

use rusqlite::params;
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::{
    Failure, Payload,
    fixture::{Directory, Fixture, check_workspace_id, checked_path},
    inventory::{
        project_for_workspace, projects, workspace_by_id_or_name, workspace_for_attachment,
    },
    native_process::bounded,
    project_name::{fold, name, query},
};

const MAX_ENTRIES: usize = 1024;
const GIT_TIMEOUT: Duration = Duration::from_secs(120);
const GIT_OUTPUT: usize = 65_536;
const DISCOVERY_TIMEOUT: Duration = Duration::from_secs(30);

#[derive(Deserialize)]
pub(super) struct Discover {
    #[serde(default)]
    query: String,
}

#[derive(Deserialize)]
pub(super) struct Attach {
    name: String,
    path: String,
}

#[derive(Serialize)]
struct Candidate {
    name: String,
    path: String,
    project_id: Option<String>,
    workspace_id: Option<String>,
}

fn catalog(fixture: &Fixture<'_>) -> Result<(PathBuf, Directory), Failure> {
    // Match the native fixture platform, not the deployment's configured Git.
    if !cfg!(target_arch = "x86_64")
        || fixture.path() == Path::new("/tmp")
        || !fixture.path().starts_with("/tmp")
    {
        return Err("expected a disposable Linux amd64 project catalog".into());
    }
    Ok((
        fixture.path().join("catalog"),
        fixture.root().subdir("catalog")?,
    ))
}

fn library(name: &str) -> Option<PathBuf> {
    [
        "/usr/lib/x86_64-linux-gnu",
        "/lib/x86_64-linux-gnu",
        "/lib64",
        "/usr/lib64",
        "/usr/lib",
    ]
    .into_iter()
    .map(|root| Path::new(root).join(name))
    .find(|path| path.is_file())
}

fn git_command(path: &Path, gitdir: &Directory) -> Result<Command, Failure> {
    let loader = library("ld-linux-x86-64.so.2").ok_or("missing fixture Git loader")?;
    let fd = gitdir.fd();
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
        ])
        .arg("--ro-bind-fd")
        .arg(fd.as_raw_fd().to_string())
        .arg(path.join(".git"))
        .args(["--ro-bind", "/usr/bin/git", "/usr/bin/git"])
        .arg("--ro-bind")
        .arg(loader)
        .arg("/lib64/ld-linux-x86-64.so.2")
        .arg("--chdir")
        .arg(path);
    for lib in ["libc.so.6", "libpcre2-8.so.0", "libz-ng.so.2", "libz.so.1"] {
        if let Some(source) = library(lib) {
            command
                .arg("--ro-bind")
                .arg(source)
                .arg(format!("/libs/{lib}"));
        }
    }
    for (key, value) in [
        ("PATH", "/usr/bin"),
        ("HOME", "/tmp"),
        ("TMPDIR", "/tmp"),
        ("LC_ALL", "C.UTF-8"),
        ("LD_LIBRARY_PATH", "/libs"),
        ("GIT_CONFIG_NOSYSTEM", "1"),
        ("GIT_CONFIG_GLOBAL", "/dev/null"),
        ("GIT_TERMINAL_PROMPT", "0"),
        ("GIT_ALLOW_PROTOCOL", "file"),
    ] {
        command.args(["--setenv", key, value]);
    }
    let canonical = path.to_str().ok_or("fixture Git root is not UTF-8")?;
    command
        .args([
            "--",
            "/usr/bin/git",
            "--no-optional-locks",
            "--no-lazy-fetch",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-c",
        ])
        .arg(format!("safe.directory={canonical}"));
    Ok(command)
}

fn git_root(
    path: &Path,
    gitdir: &Directory,
    head: bool,
    timeout: Duration,
) -> Result<Option<String>, Failure> {
    if gitdir.lexists("commondir")? || gitdir.lexists("config.worktree")? {
        return Err("only a self-contained synthetic Git directory is supported".into());
    }
    let deadline = Instant::now() + timeout;
    let fd = gitdir.fd();
    // Reject config that depends on files outside the extracted .git mount.
    // Ask Git's own config parser, with includes explicitly disabled.
    let mut config = git_command(path, gitdir)?;
    config.args([
        "config",
        "--no-includes",
        "--file",
        ".git/config",
        "--null",
        "--name-only",
        "--list",
    ]);
    let result = bounded(&mut config, &[fd], timeout, GIT_OUTPUT)
        .map_err(|_| "bounded fixture Git configuration check failed")?;
    if result.returncode != 0
        || result
            .stdout
            .split('\0')
            .any(|key| key == "include.path" || key.starts_with("includeif."))
    {
        return Err("expected a self-contained fixture Git configuration".into());
    }

    let canonical = path.to_str().ok_or("fixture Git root is not UTF-8")?;
    let remaining = deadline.saturating_duration_since(Instant::now());
    if remaining.is_zero() {
        return Err("fixture Git verification budget expired".into());
    }
    let mut command = git_command(path, gitdir)?;
    command.args(["rev-parse", "--show-toplevel"]);
    if head {
        // Git emits the top level and optional HEAD in this fixed probe. In
        // particular --revs-only returns no HEAD for a real unborn branch.
        command.args(["--revs-only", "HEAD"]);
    }

    let result = bounded(&mut command, &[fd], remaining, GIT_OUTPUT)
        .map_err(|_| "bounded fixture Git failed")?;
    if result.returncode != 0 {
        return Err("fixture Git root could not be verified".into());
    }
    let tail = result
        .stdout
        .strip_prefix(canonical)
        .and_then(|s| s.strip_prefix('\n'))
        .ok_or("Git did not identify the selected canonical fixture root")?;
    if tail.is_empty() {
        return Ok(None);
    }
    let oid = tail.strip_suffix('\n').unwrap_or(tail);
    if head
        && matches!(oid.len(), 40 | 64)
        && oid
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return Ok(Some(oid.into()));
    }
    Err("unexpected fixture Git output".into())
}

fn fixture_git_directory(fixture: &Fixture<'_>, path: &Path) -> Result<Directory, Failure> {
    let workspace = fixture
        .workspace_directory(path)
        .map_err(|_| "unknown or unavailable registered workspace")?
        .ok_or("unknown or unavailable registered workspace")?;
    workspace
        .optional_subdir(".git")
        .map_err(|_| "expected a self-contained synthetic Git directory")?
        .ok_or_else(|| "expected a self-contained synthetic Git directory".into())
}

pub(super) fn fixture_git_head(fixture: &Fixture<'_>, path: &Path) -> Result<String, Failure> {
    let gitdir = fixture_git_directory(fixture, path)?;
    git_root(path, &gitdir, true, Duration::from_secs(3))?
        .ok_or_else(|| "Git did not return a valid HEAD object ID".into())
}

#[derive(Serialize)]
struct Branch<'a> {
    #[serde(rename = "ref")]
    reference: &'a str,
    name: &'a str,
    commit: &'a str,
    upstream: Option<&'a str>,
    tracking: Option<&'a str>,
}

#[derive(Serialize)]
struct Branches<'a> {
    local: Vec<Branch<'a>>,
    remote: Vec<Branch<'a>>,
}

const REF_FORMAT: &str = "%(refname)%09%(objectname)%09%(upstream:short)%09%(upstream:track)";
const REF_TIMEOUT: Duration = Duration::from_secs(60);
const REF_OUTPUT: usize = 512 * 1024;

#[derive(Clone, Copy)]
enum RefKind {
    Local,
    Remote,
}

impl RefKind {
    fn root(self) -> &'static str {
        match self {
            Self::Local => "refs/heads",
            Self::Remote => "refs/remotes",
        }
    }

    fn prefix(self) -> &'static str {
        match self {
            Self::Local => "refs/heads/",
            Self::Remote => "refs/remotes/",
        }
    }

    fn read(self, path: &Path, gitdir: &Directory) -> Result<String, Failure> {
        let mut command = git_command(path, gitdir)?;
        command.args(["for-each-ref", "--format", REF_FORMAT, self.root()]);
        let result = bounded(&mut command, &[gitdir.fd()], REF_TIMEOUT, REF_OUTPUT)
            .map_err(|_| "bounded fixture Git ref inventory failed")?;
        if result.returncode != 0 {
            return Err("fixture Git ref inventory failed".into());
        }
        Ok(result.stdout)
    }

    fn parse(self, raw: &str) -> Result<Vec<Branch<'_>>, Failure> {
        // Match Python splitlines and whitespace for the native text protocol;
        // a line separator embedded in a ref is not a valid projected row.
        raw.split(
            |c| matches!(c, '\n'..='\r' | '\x1c'..='\x1e' | '\u{0085}' | '\u{2028}' | '\u{2029}'),
        )
        .filter(|line| {
            !line
                .trim_matches(|c: char| c.is_whitespace() || ('\x1c'..='\x1f').contains(&c))
                .is_empty()
        })
        .map(|line| {
            let mut fields = line.split('\t');
            let (Some(reference), Some(commit), Some(upstream), Some(tracking), None) = (
                fields.next(),
                fields.next(),
                fields.next(),
                fields.next(),
                fields.next(),
            ) else {
                return Err("invalid fixture Git ref inventory".into());
            };
            let name = reference
                .strip_prefix(self.prefix())
                .ok_or("invalid fixture Git ref namespace")?;
            Ok(Branch {
                reference,
                name,
                commit,
                upstream: (!upstream.is_empty()).then_some(upstream),
                tracking: (!tracking.is_empty()).then_some(tracking),
            })
        })
        .collect()
    }
}

pub(super) fn branches(fixture: &Fixture<'_>, workspace_id: &str) -> Result<Payload, Failure> {
    check_workspace_id(workspace_id)?;
    let path = workspace_by_id_or_name(&fixture.database()?, workspace_id)?
        .ok_or("unknown or unavailable registered workspace")?
        .path;
    let path = PathBuf::from(checked_path(path)?);
    let gitdir = fixture_git_directory(fixture, &path)?;
    // Tracking counts traverse objects: no shared object store, even one
    // named in an otherwise valid synthetic repository's alternates file.
    if let Some(info) = gitdir.subdir("objects")?.optional_subdir("info")?
        && (info.lexists("alternates")? || info.lexists("http-alternates")?)
    {
        return Err("expected a self-contained synthetic Git object store".into());
    }
    // A real unborn repository still has a Git top level and empty refs.
    git_root(&path, &gitdir, false, REF_TIMEOUT)?;
    let local = RefKind::Local.read(&path, &gitdir)?;
    let remote = RefKind::Remote.read(&path, &gitdir)?;
    Payload::object(Branches {
        local: RefKind::Local.parse(&local)?,
        remote: RefKind::Remote.parse(&remote)?,
    })
}

pub(super) fn discover(fixture: &Fixture<'_>, request: &Discover) -> Result<Payload, Failure> {
    let (catalog, directory) = catalog(fixture)?;
    let query = query(&request.query)?;
    let deadline = Instant::now() + DISCOVERY_TIMEOUT;
    // Do not keep a SQLite connection open while probing repositories.
    let known: HashMap<_, _> = projects(&fixture.database()?)?
        .into_iter()
        .filter_map(|project| Some((project.path.clone()?, project)))
        .collect();
    let mut pending = vec![(catalog.clone(), directory, 0)];
    let mut result = Vec::new();
    let mut visited = 0;
    while let Some((parent, directory, depth)) = pending.pop() {
        for entry in directory.entries()? {
            let entry = entry?;
            let component = entry.file_name().to_bytes();
            if matches!(component, b"." | b"..") {
                continue;
            }
            visited += 1;
            if visited > MAX_ENTRIES {
                return Err("fixture catalog exceeds the discovery entry limit".into());
            }
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                return Err("fixture discovery exceeded its time budget".into());
            }
            let Ok(component) = std::str::from_utf8(component) else {
                continue;
            };
            if component.starts_with('.') {
                continue;
            }
            let Ok(candidate) = directory.subdir(component) else {
                continue;
            };
            let path = parent.join(component);
            match candidate.optional_subdir(".git") {
                Ok(Some(gitdir)) => {
                    let relative = path
                        .strip_prefix(&catalog)?
                        .to_str()
                        .ok_or("invalid fixture path")?;
                    let absolute = path.to_str().ok_or("invalid fixture path")?;
                    let project = known.get(absolute);
                    let selected_name = project.map_or(relative, |p| p.name.as_str());
                    if (!fold(relative).contains(&query) && !fold(selected_name).contains(&query))
                        || name(selected_name).is_err()
                        || git_root(&path, &gitdir, false, remaining.min(GIT_TIMEOUT)).is_err()
                    {
                        continue;
                    }
                    result.push(Candidate {
                        name: selected_name.into(),
                        path: absolute.into(),
                        project_id: project.map(|p| p.id.clone()),
                        workspace_id: project.and_then(|p| p.workspace_id.clone()),
                    });
                }
                Ok(None) if depth == 0 && !candidate.lexists(".git")? => {
                    pending.push((path, candidate, 1))
                }
                _ => (),
            }
        }
    }
    if Instant::now() >= deadline {
        return Err("fixture discovery exceeded its time budget".into());
    }
    result.sort_unstable_by(|a, b| a.path.cmp(&b.path));
    Payload::rows(result)
}

pub(super) fn attach(fixture: &Fixture<'_>, request: &Attach) -> Result<Payload, Failure> {
    let (display_name, name_key) = name(&request.name)?;
    let path = checked_path(request.path.clone())?;
    let path_value = Path::new(&path);
    let (catalog, _) = catalog(fixture)?;
    let relative = path_value.strip_prefix(&catalog)?;
    let parts: Vec<_> = relative.iter().collect();
    if !(1..=2).contains(&parts.len())
        || parts
            .iter()
            .any(|part| part.as_encoded_bytes().starts_with(b"."))
    {
        return Err("select an ordinary Git root in the synthetic catalog".into());
    }
    let root = fixture
        .workspace_directory(path_value)?
        .ok_or("fixture Git root unavailable")?;
    let gitdir = root.subdir(".git")?;
    let anchor = git_root(path_value, &gitdir, true, GIT_TIMEOUT)?;

    fixture.write(|tx| {
        let current = fixture
            .workspace_directory(path_value)?
            .ok_or("fixture Git root disappeared")?;
        if !root.same_directory(&current)? || !gitdir.same_directory(&current.subdir(".git")?)? {
            return Err("fixture Git root changed during attachment".into());
        }
        let workspace_id = workspace_for_attachment(tx, &path, &display_name, &name_key)?.id;
        if let Some(anchor) = anchor {
            tx.execute(
                "INSERT INTO workspace_bindings(workspace_id, git_anchor) VALUES (?1, ?2)
                 ON CONFLICT(workspace_id) DO UPDATE SET git_anchor = excluded.git_anchor
                 WHERE git_anchor IS NULL",
                params![workspace_id, anchor],
            )?;
        }
        let attached = match project_for_workspace(tx, &workspace_id)? {
            Some(project) if fold(&project.name) == name_key => project,
            Some(_) => return Err("project attachment conflicts with an existing binding".into()),
            None => {
                tx.execute(
                    "INSERT INTO projects(id, name, workspace_id, repository, remote) VALUES (?1, ?2, ?3, NULL, NULL)",
                    params![Uuid::new_v4().to_string(), display_name, workspace_id],
                )?;
                project_for_workspace(tx, &workspace_id)?
                    .ok_or("fixture attachment was not recorded")?
            }
        };
        Payload::object(attached)
    })
}
