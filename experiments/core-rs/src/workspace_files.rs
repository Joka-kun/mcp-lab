//! One authorized bounded read from a verified Git object or fixture worktree file.
use std::{fs::File, io::Read, os::fd::AsRawFd, time::Duration};

use rustix::{
    fs::{FileType, fstat},
    io::Errno,
};
use serde::Serialize;
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};

use crate::{
    ArgumentError, Failure, Payload,
    fixture::{Directory, Fixture, same_file_version},
    native_process::{ProcessError, bounded_utf8},
    project_catalog::{RegisteredGit, fixture_git_command, git_oid, registered_git},
    project_name::fold_into,
};

const MAX_FILE: usize = 256 * 1024;
const MAX_TREE: usize = 16_384;
const MAX_IDENTITY: usize = 65_536;
const GIT_TIMEOUT: Duration = Duration::from_secs(30);
const GIT_FAILED: ReadError =
    ReadError("Git inspection failed; check the registered repository and its HEAD");
const GIT_TREE_ENTRY: ReadError = ReadError("Git returned an invalid tree entry");
const MISSING_FILE: ReadError = ReadError("file is missing, a symlink or not readable");
const NONREGULAR: ReadError = ReadError("only regular single-link files can be read");
const PATH_ESCAPE: ReadError = ReadError("path must stay inside the selected workspace");
const NOT_VISIBLE: ReadError =
    ReadError("file is not tracked or visible as a non-ignored untracked file");
const UNKNOWN_WORKSPACE: &str = "unknown or unavailable registered workspace";

#[derive(Clone, Copy, Debug)]
pub(super) struct ReadError(&'static str);

impl std::fmt::Display for ReadError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        out.write_str(self.0)
    }
}

impl std::error::Error for ReadError {}

#[derive(Clone, Copy)]
enum Revision {
    Head,
    Worktree,
}

pub(super) struct Query<'a> {
    path: &'a str,
    parts: Vec<&'a str>,
    revision: Revision,
}

impl<'a> Query<'a> {
    pub(super) fn parse(args: &'a Map<String, Value>) -> Result<Self, Failure> {
        let path = match args.get("path") {
            Some(Value::String(path)) => path,
            None => return Err(ArgumentError("path: Field required").into()),
            _ => return Err(ArgumentError("path: Input should be a valid string").into()),
        };
        let revision = match args.get("revision") {
            None => Revision::Head,
            Some(Value::String(name)) if name == "head" => Revision::Head,
            Some(Value::String(name)) if name == "worktree" => Revision::Worktree,
            _ => {
                return Err(ArgumentError("revision: Input should be 'head' or 'worktree'").into());
            }
        };
        Ok(Self {
            path,
            parts: safe_relative_path(path)?,
            revision,
        })
    }
}

fn safe_relative_path(path: &str) -> Result<Vec<&str>, ReadError> {
    const MAX_PATH_CHARS: usize = 1024;
    if path.is_empty()
        || path.len() > MAX_PATH_CHARS * 4
        || (path.len() > MAX_PATH_CHARS
            && path.chars().take(MAX_PATH_CHARS + 1).count() > MAX_PATH_CHARS)
    {
        return Err(ReadError(
            "path must be a non-empty relative path of at most 1024 characters",
        ));
    }
    if path.bytes().any(|byte| byte < 32 || byte == b'\\') {
        return Err(ReadError("path contains unsupported characters"));
    }
    let parts: Vec<_> = path
        .split('/')
        .filter(|part| !matches!(*part, "" | "."))
        .collect();
    if path.starts_with('/') || parts.is_empty() || parts.contains(&"..") {
        return Err(PATH_ESCAPE);
    }
    // Keep the folded final component for the filename policy below.
    let mut name = String::new();
    for component in &parts {
        fold_into(component, &mut name);
        if matches!(
            name.as_str(),
            ".git"
                | ".beads"
                | ".state"
                | ".mcp-lab"
                | ".ssh"
                | ".aws"
                | ".azure"
                | ".kube"
                | "credentials"
                | "secrets"
        ) || name.starts_with(".beads.migrated-")
        {
            return Err(ReadError(
                "workspace metadata, control and credential directories are not readable",
            ));
        }
    }
    if matches!(
        name.as_str(),
        ".env"
            | ".envrc"
            | ".npmrc"
            | ".pypirc"
            | ".netrc"
            | ".git-credentials"
            | "credentials.json"
            | "secrets.json"
            | "id_rsa"
            | "id_ed25519"
            | "known_hosts"
    ) || (name.starts_with(".env.")
        && !matches!(
            name.as_str(),
            ".env.example" | ".env.sample" | ".env.template"
        ))
    {
        return Err(ReadError(
            "credential and environment files are not readable",
        ));
    }
    if [".pem", ".key", ".p12", ".pfx", ".kubeconfig", ".token"]
        .iter()
        .any(|suffix| name.ends_with(suffix))
    {
        return Err(ReadError("credential and key files are not readable"));
    }
    Ok(parts)
}

fn git(
    repository: &RegisteredGit,
    arguments: &[&str],
    max: usize,
    worktree: bool,
) -> Result<String, ReadError> {
    let mut command = fixture_git_command(
        &repository.path,
        &repository.gitdir,
        worktree.then_some(&repository.worktree),
    )
    .map_err(|_| GIT_FAILED)?;
    command.args(arguments);
    let pass = [repository.gitdir.fd(), repository.worktree.fd()];
    let result = bounded_utf8(
        &mut command,
        &pass[..if worktree { 2 } else { 1 }],
        GIT_TIMEOUT,
        max,
    )
    .map_err(|error| match error {
        ProcessError::OutputLimit => ReadError("Git inspection exceeded its output limit"),
        ProcessError::Timeout => {
            ReadError("Git inspection timed out; retry or check workspace access")
        }
        ProcessError::Utf8 => ReadError("Git output is not valid UTF-8 text"),
        _ => GIT_FAILED,
    })?;
    if result.returncode != 0 {
        return Err(GIT_FAILED);
    }
    Ok(result.stdout)
}

// Fixed, cross-harness navigation candidates. Only regular blobs in the
// selected committed tree are returned; untracked files never become instructions.
pub(super) fn tracked_entry_points(
    repository: &RegisteredGit,
) -> Result<Vec<&'static str>, Failure> {
    const CANDIDATES: &[&str] = &[
        "AGENTS.md",
        "CLAUDE.md",
        "GEMINI.md",
        ".github/copilot-instructions.md",
        "README.md",
        "README.rst",
        "ROADMAP.md",
        "CONTRIBUTING.md",
        "Cargo.toml",
        "package.json",
        "pyproject.toml",
        "go.mod",
        "pom.xml",
        "build.gradle",
        "Makefile",
        "Dockerfile",
        "compose.yaml",
        "src/main.rs",
        "src/lib.rs",
        "src/main.py",
        "src/index.ts",
    ];
    let head = repository.verified_head(GIT_TIMEOUT, false)?;
    let mut args = vec!["ls-tree", "-z", &head, "--"];
    args.extend_from_slice(CANDIDATES);
    let listing = git(repository, &args, MAX_TREE, false)?;
    let mut found = std::collections::HashSet::new();
    for row in listing.split('\0').filter(|row| !row.is_empty()) {
        let (meta, path) = row.split_once('\t').ok_or(GIT_TREE_ENTRY)?;
        let mut fields = meta.split(' ');
        let (Some(mode), Some(kind), Some(oid), None) =
            (fields.next(), fields.next(), fields.next(), fields.next())
        else {
            return Err(GIT_TREE_ENTRY.into());
        };
        if !git_oid(oid) || !CANDIDATES.contains(&path) {
            return Err(GIT_TREE_ENTRY.into());
        }
        if kind == "blob" && matches!(mode, "100644" | "100755") {
            found.insert(path.to_owned());
        }
    }
    if git(repository, &["rev-parse", "HEAD"], MAX_IDENTITY, false)?.trim() != head {
        return Err(ReadError("Git HEAD changed while entry points were collected").into());
    }
    Ok(CANDIDATES
        .iter()
        .copied()
        .filter(|path| found.contains(*path))
        .collect())
}

fn head_blob(
    repository: &RegisteredGit,
    path: &str,
    pathspec: &str,
    head: &str,
) -> Result<String, ReadError> {
    let listing = git(
        repository,
        &["ls-tree", "-z", head, "--", pathspec],
        MAX_TREE,
        false,
    )?;
    let Some((row, _)) = listing.split_once('\0') else {
        return Err(if listing.is_empty() {
            ReadError("file does not exist in the current Git HEAD")
        } else {
            GIT_TREE_ENTRY
        });
    };
    let (meta, listed) = row.split_once('\t').ok_or(GIT_TREE_ENTRY)?;
    let mut fields = meta.split(' ');
    let (Some(mode), Some(kind), Some(oid), None) =
        (fields.next(), fields.next(), fields.next(), fields.next())
    else {
        return Err(GIT_TREE_ENTRY);
    };
    if listed != path || kind != "blob" || !matches!(mode, "100644" | "100755") || !git_oid(oid) {
        return Err(ReadError(
            "only committed regular text files can be read from HEAD",
        ));
    }
    git(
        repository,
        &["cat-file", "blob", oid],
        MAX_FILE + 1024,
        false,
    )
}

fn regular_entry(directory: &Directory, name: &str) -> Result<(), ReadError> {
    let fd = match directory.entry_fd(name) {
        Ok(fd) => fd,
        Err(error) if error.downcast_ref::<Errno>() == Some(&Errno::NOENT) => return Ok(()),
        Err(_) => return Err(GIT_FAILED),
    };
    let info = fstat(&fd).map_err(|_| GIT_FAILED)?;
    if FileType::from_raw_mode(info.st_mode) != FileType::RegularFile || info.st_nlink != 1 {
        return Err(GIT_FAILED);
    }
    Ok(())
}

// The caller has validated the size of the pinned regular file.
fn read_observed_size(reader: impl Read, size: usize) -> Result<Vec<u8>, ReadError> {
    // Growth invalidates the snapshot. Read only one byte beyond the
    // observed size, not the entire global budget for a changed file.
    let mut output = Vec::with_capacity(size + 1);
    reader
        .take((size + 1) as u64)
        .read_to_end(&mut output)
        .map_err(|_| MISSING_FILE)?;
    if output.len() > MAX_FILE {
        return Err(ReadError("file exceeds the 256 KiB read limit"));
    }
    if output.len() != size {
        return Err(ReadError("file changed while it was being read"));
    }
    Ok(output)
}

fn worktree_bytes(root: &Directory, parts: &[&str]) -> Result<Vec<u8>, ReadError> {
    let (name, parents) = parts.split_last().ok_or(PATH_ESCAPE)?;
    let mut current = None;
    for part in parents {
        current = Some(
            current
                .as_ref()
                .unwrap_or(root)
                .subdir(part)
                .map_err(|_| ReadError("file path contains a symlink or missing directory"))?,
        );
    }
    let fd = current
        .as_ref()
        .unwrap_or(root)
        .entry_fd(name)
        .map_err(|_| MISSING_FILE)?;
    let before = fstat(&fd).map_err(|_| MISSING_FILE)?;
    match FileType::from_raw_mode(before.st_mode) {
        FileType::Symlink => return Err(MISSING_FILE),
        FileType::RegularFile if before.st_nlink == 1 => (),
        _ => return Err(NONREGULAR),
    }
    let size = usize::try_from(before.st_size)
        .ok()
        .filter(|&bytes| bytes <= MAX_FILE)
        .ok_or(ReadError("file exceeds the 256 KiB read limit"))?;
    // Reopen only this pinned regular inode through the kernel's own FD link.
    // No pathname race, symlink resolution, FIFO opening or directory walk.
    let mut file =
        File::open(format!("/proc/self/fd/{}", fd.as_raw_fd())).map_err(|_| MISSING_FILE)?;
    let changed = ReadError("file changed while it was being read");
    let output = read_observed_size(&mut file, size)?;
    let after = fstat(&file).map_err(|_| changed)?;
    if !same_file_version(&before, &after) || after.st_size != output.len() as i64 {
        return Err(changed);
    }
    Ok(output)
}

fn check_worktree_ignores(root: &Directory, parts: &[&str]) -> Result<(), ReadError> {
    let (leaf, parents) = parts.split_last().ok_or(PATH_ESCAPE)?;
    regular_entry(root, ".gitignore")?;
    let mut current = None;
    for part in parents {
        let next = current
            .as_ref()
            .unwrap_or(root)
            .optional_subdir(part)
            .map_err(|_| GIT_FAILED)?;
        let Some(next) = next else {
            return Ok(());
        };
        regular_entry(&next, ".gitignore")?;
        current = Some(next);
    }
    // A directory can turn a literal ls-files into a subtree enumeration.
    // This tool can never return a directory, so don't run that query.
    if let Ok(fd) = current.as_ref().unwrap_or(root).entry_fd(leaf)
        && FileType::from_raw_mode(fstat(&fd).map_err(|_| GIT_FAILED)?.st_mode)
            == FileType::Directory
    {
        return Err(NOT_VISIBLE);
    }
    Ok(())
}

fn worktree_blob(
    repository: &RegisteredGit,
    query: &Query<'_>,
    pathspec: &str,
) -> Result<Vec<u8>, ReadError> {
    // Refuse redirected visibility metadata. For an ordinary fixture,
    // a fixed literal ls-files handles Git's actual ignore rules.
    regular_entry(&repository.gitdir, "index")?;
    // A persisted split index can still load sharedindex.* even if
    // core.splitIndex was unset. Bound the exact .git top-level check.
    for (count, entry) in repository
        .gitdir
        .entries()
        .map_err(|_| GIT_FAILED)?
        .enumerate()
    {
        let entry = entry.map_err(|_| GIT_FAILED)?;
        if count >= 1024 || entry.file_name().to_bytes().starts_with(b"sharedindex.") {
            return Err(GIT_FAILED);
        }
    }
    check_worktree_ignores(&repository.worktree, &query.parts)?;
    if let Some(info) = repository
        .gitdir
        .optional_subdir("info")
        .map_err(|_| GIT_FAILED)?
    {
        regular_entry(&info, "exclude")?;
    }
    let listing = git(
        repository,
        &[
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
            "--no-recurse-submodules",
            "-z",
            "--",
            pathspec,
        ],
        MAX_TREE,
        true,
    )?;
    if !listing.split('\0').any(|entry| entry == query.path) {
        return Err(NOT_VISIBLE);
    }
    worktree_bytes(&repository.worktree, &query.parts)
}

#[derive(Serialize)]
struct ReadFile<'a> {
    workspace_id: &'a str,
    path: &'a str,
    source: &'static str,
    head_sha: &'a str,
    file_sha256: String,
    size_bytes: usize,
    content: &'a str,
}

pub(super) fn read(
    fixture: &Fixture<'_>,
    workspace_id: &str,
    query: Query<'_>,
) -> Result<Payload, Failure> {
    let repository = registered_git(fixture, workspace_id).map_err(|error| {
        if error.to_string() == UNKNOWN_WORKSPACE {
            ReadError(UNKNOWN_WORKSPACE)
        } else {
            GIT_FAILED
        }
    })?;
    let head = repository
        .verified_head(GIT_TIMEOUT, matches!(query.revision, Revision::Worktree))
        .map_err(|_| GIT_FAILED)?;
    let pathspec = format!(":(literal){}", query.path);
    let (source, decoded) = match query.revision {
        Revision::Head => (
            "head",
            Ok(head_blob(&repository, query.path, &pathspec, &head)?),
        ),
        Revision::Worktree => (
            "worktree",
            String::from_utf8(worktree_blob(&repository, &query, &pathspec)?),
        ),
    };
    if git(&repository, &["rev-parse", "HEAD"], MAX_IDENTITY, false)?.trim() != head {
        return Err(ReadError("Git HEAD changed while the file was being read").into());
    }
    // HEAD is already strict UTF-8. Preserve the binary/size error's precedence
    // over worktree UTF-8 errors, including the original bytes on invalid UTF-8.
    let bytes = match &decoded {
        Ok(text) => text.as_bytes(),
        Err(error) => error.as_bytes(),
    };
    if bytes.len() > MAX_FILE || bytes.contains(&0) {
        return Err(ReadError("file is binary or exceeds the 256 KiB text limit").into());
    }
    let content = decoded
        .as_deref()
        .map_err(|_| ReadError("file is not UTF-8 text"))?;
    let file_sha256 = crate::lower_hex(&Sha256::digest(bytes));
    Payload::object(ReadFile {
        workspace_id: &repository.workspace_id,
        path: query.path,
        source,
        head_sha: &head,
        file_sha256,
        size_bytes: bytes.len(),
        content,
    })
}

#[cfg(test)]
mod snapshot_tests {
    use super::*;
    use std::io::Cursor;

    #[test]
    fn entry_points_only_include_committed_regular_files() -> Result<(), Failure> {
        use rustix::fs::{Mode, OFlags, open};
        use std::{os::unix::fs::symlink, process::Command};
        let temp = tempfile::tempdir()?;
        let root = temp.path();
        let git = |args: &[&str]| -> Result<(), Failure> {
            let status = Command::new("/usr/bin/git")
                .current_dir(root)
                .env_clear()
                .env("PATH", "/usr/bin:/bin")
                .env("HOME", root)
                .env("GIT_CONFIG_NOSYSTEM", "1")
                .env("GIT_CONFIG_GLOBAL", "/dev/null")
                .args([
                    "-c",
                    "core.hooksPath=/dev/null",
                    "-c",
                    "user.name=Test",
                    "-c",
                    "user.email=test@localhost",
                ])
                .args(args)
                .status()?;
            if !status.success() {
                return Err("fixture Git failed".into());
            }
            Ok(())
        };
        git(&["init", "--quiet", "--template=", "--initial-branch=main"])?;
        std::fs::write(root.join("README.md"), "readme")?;
        symlink("README.md", root.join("CLAUDE.md"))?;
        git(&["add", "README.md", "CLAUDE.md"])?;
        git(&["commit", "--quiet", "-m", "fixture"])?;
        std::fs::write(root.join("AGENTS.md"), "untracked")?;
        let worktree = Directory::from_fd(open(
            root,
            OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
            Mode::empty(),
        )?);
        let gitdir = worktree.subdir(".git")?;
        let repository = RegisteredGit {
            workspace_id: "fixture".into(),
            path: root.to_path_buf(),
            worktree,
            gitdir,
        };
        assert_eq!(tracked_entry_points(&repository)?, ["README.md"]);
        Ok(())
    }

    #[test]
    fn path_bounds_and_folded_filename_policy() {
        for scalar in ["a", "é", "界", "🙂"] {
            assert!(safe_relative_path(&scalar.repeat(1024)).is_ok());
            assert!(safe_relative_path(&scalar.repeat(1025)).is_err());
        }
        assert!(safe_relative_path(&"a".repeat(1024 * 1024)).is_err());
        assert_eq!(
            safe_relative_path("src//./README.md").unwrap(),
            ["src", "README.md"]
        );
        for blocked in [
            ".GIT/config",
            "src/ſecrets/data",
            "src/.ENV",
            "src/.env.local",
            "src/id_ED25519",
            "src/file.PEM",
            "src/../file",
            "/src/file",
            "src/\\file",
        ] {
            assert!(safe_relative_path(blocked).is_err(), "{blocked:?}");
        }
        assert!(safe_relative_path("src/.ENV.Example").is_ok());
        assert!(safe_relative_path("src/ſafe.txt").is_ok());
        let deep = format!("{}/README.md", "src/".repeat(200).trim_end_matches('/'));
        assert_eq!(safe_relative_path(&deep).unwrap().len(), 201);
        assert!(safe_relative_path(&format!("{deep}/ſecrets/file")).is_err());
        assert!(safe_relative_path("long-component/A/.ENV").is_err());
    }

    #[test]
    fn growth_reads_only_one_byte_past_observed_size() {
        for size in [0, 8, 4096, MAX_FILE] {
            let mut reader = Cursor::new(vec![b'x'; MAX_FILE + 1]);
            assert!(read_observed_size(&mut reader, size).is_err());
            assert_eq!(reader.position(), (size + 1) as u64);
        }
    }

    #[test]
    fn exact_size_and_shrink_preserve_snapshot_contract() {
        for size in [0, 8, MAX_FILE] {
            let data = vec![b'x'; size];
            assert_eq!(read_observed_size(Cursor::new(&data), size).unwrap(), data);
            if size > 0 {
                let err = read_observed_size(Cursor::new(&data[..size - 1]), size).unwrap_err();
                assert_eq!(err.0, "file changed while it was being read");
            }
        }
        let err = read_observed_size(Cursor::new(vec![0; MAX_FILE + 1]), MAX_FILE).unwrap_err();
        assert_eq!(err.0, "file exceeds the 256 KiB read limit");
    }
}
