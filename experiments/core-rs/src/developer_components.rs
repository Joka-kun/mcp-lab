//! One request-local scan for the MCP developer_components inventory and integrity.
//! A fallback binary may be installed without clearing an earlier integrity failure.
use std::{
    collections::{HashMap, HashSet},
    env,
    fs::{self, File},
    io::Read,
    path::{Component, Path, PathBuf},
    sync::LazyLock,
};

use rusqlite::{Connection, OpenFlags};
use rustix::fs::{FileType, Mode, OFlags, fstat, lstat, open, openat};
use serde::Serialize;
use serde_json::{Value, json};
use sha1::{Digest, Sha1};
use sha2::Sha256;

use crate::{
    Failure, Payload,
    fixture::{Fixture, same_file_version},
    lower_hex,
};

const INTEGRITY_VERIFIED: &str = "verified";
const INTEGRITY_MISMATCH: &str = "mismatch";
const INTEGRITY_UNAVAILABLE: &str = "unavailable";
const INTEGRITY_NOT_CHECKED: &str = "not_checked";

// Pinned Superpowers v7.1.0 has 15 SKILL.md files; the largest is 19,980 bytes.
// Keep a small upgrade margin and reject unexpectedly large files before allocation.
const MAX_SKILL_BYTES: u64 = 32 * 1024;

// The pinned component manifest is small (about 22 KiB). Keep ample
// headroom for upgrades but never read an unbounded installed receipt.
pub(super) const MAX_COMPONENT_MANIFEST: u64 = 1024 * 1024;
pub(super) const MAX_COMPONENT_RECEIPT: u64 = 128 * 1024;

pub(super) fn read_component_json(path: &Path, limit: u64) -> Result<Value, Failure> {
    let fd = open(
        path,
        OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    let before = fstat(&fd)?;
    let size = u64::try_from(before.st_size)?;
    if FileType::from_raw_mode(before.st_mode) != FileType::RegularFile
        || before.st_nlink != 1
        || size > limit
    {
        return Err("expected bounded regular component metadata".into());
    }
    let file = File::from(fd);
    let mut bytes = Vec::with_capacity(usize::try_from(size + 1)?);
    (&file).take(size + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 != size || !same_file_version(&before, &fstat(&file)?) {
        return Err("component metadata changed during read".into());
    }
    Ok(crate::parse_unique_json(&bytes)?)
}

#[derive(Serialize)]
struct DeveloperComponent {
    id: String,
    name: String,
    version: String,
    integration: String,
    status: String,
    qualification: String,
    installed: bool,
    integrity_verified: bool,
    integrity: &'static str,
    binary: Option<String>,
    installation_model: &'static str,
}

fn component_payload(rows: Vec<DeveloperComponent>) -> Result<Payload, Failure> {
    let text = rows
        .iter()
        .map(serde_json::to_string_pretty)
        .collect::<Result<Vec<_>, _>>()?;
    let structured = rows
        .into_iter()
        .map(serde_json::to_value)
        .collect::<Result<Vec<_>, _>>()?;
    let structured = Value::Object(
        [("result".into(), Value::Array(structured))]
            .into_iter()
            .collect(),
    );
    Ok(Payload { text, structured })
}

fn sha256_pattern() -> &'static regex_lite::Regex {
    static PATTERN: LazyLock<regex_lite::Regex> =
        LazyLock::new(|| regex_lite::Regex::new(r"^[0-9a-f]{64}$").unwrap());
    &PATTERN
}
fn safe_segment_pattern() -> &'static regex_lite::Regex {
    static PATTERN: LazyLock<regex_lite::Regex> =
        LazyLock::new(|| regex_lite::Regex::new(r"^[a-z0-9][a-z0-9.+_-]{0,63}$").unwrap());
    &PATTERN
}
fn version_pattern() -> &'static regex_lite::Regex {
    static PATTERN: LazyLock<regex_lite::Regex> =
        LazyLock::new(|| regex_lite::Regex::new(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}").unwrap());
    &PATTERN
}

const ARCHITECTURES: [(&str, &str); 4] = [
    ("x86_64", "linux/amd64"),
    ("amd64", "linux/amd64"),
    ("aarch64", "linux/arm64"),
    ("arm64", "linux/arm64"),
];

fn executables(id: &str) -> bool {
    matches!(id, "beads" | "openspec" | "codebase-memory")
}

fn canonical_executable(id: &str) -> &'static str {
    match id {
        "beads" => "bd",
        "openspec" => "openspec",
        "codebase-memory" => "codebase-memory-mcp",
        _ => unreachable!(),
    }
}

fn linux_architecture(system: Option<&str>, machine: Option<&str>) -> Result<String, Failure> {
    let selected_system = system
        .map(str::to_string)
        .unwrap_or_else(|| env::consts::OS.to_string());
    let selected_machine = machine
        .map(|m| m.to_lowercase())
        .unwrap_or_else(|| env::consts::ARCH.to_lowercase());
    ARCHITECTURES
        .iter()
        .find(|(arch, _)| {
            selected_system.eq_ignore_ascii_case("linux") && *arch == selected_machine
        })
        .map(|(_, target)| target.to_string())
        .ok_or_else(|| {
            format!(
                "unsupported host platform: {selected_system}/{selected_machine}; \
                 supported targets are linux/amd64 and linux/arm64"
            )
            .into()
        })
}

fn safe_segment(value: &str) -> Result<(), Failure> {
    if safe_segment_pattern().is_match(value) {
        Ok(())
    } else {
        Err("component identity or version is not a safe path segment".into())
    }
}

/// Inspect each existing state directory with one no-follow metadata lookup.
fn existing_directory_chain(root: &Path, parts: &[&str]) -> Result<Option<PathBuf>, Failure> {
    let mut current = root.to_path_buf();
    for part in parts {
        current = current.join(part);
        match fs::symlink_metadata(&current) {
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(_) => {
                return Err(
                    format!("cannot inspect state directory: {}", current.display()).into(),
                );
            }
            Ok(info) => {
                if info.file_type().is_symlink() {
                    return Err(format!(
                        "refusing symlinked state directory: {}",
                        current.display()
                    )
                    .into());
                }
                if !info.is_dir() {
                    return Err(format!(
                        "state path is not a real directory: {}",
                        current.display()
                    )
                    .into());
                }
            }
        }
    }
    Ok(Some(current))
}

fn project_root(value: &Path) -> Result<PathBuf, Failure> {
    let root = fs::canonicalize(value)?;
    if !root.is_dir() {
        return Err(format!("project root is not a directory: {}", root.display()).into());
    }
    Ok(root)
}

fn artifact_for<'a>(
    component: &'a Value,
    architecture: &str,
    selected_version: &str,
) -> Result<&'a Value, Failure> {
    let artifacts = if component["version"].as_str() == Some(selected_version) {
        &component["artifacts"]
    } else {
        &component["version_catalog"][selected_version]
    };
    let artifact = artifacts.get(architecture);
    let Some(artifact) = artifact.filter(|v| v.is_object()) else {
        return Err(format!(
            "{} version {selected_version} has no trusted artifact for {architecture}",
            component["id"].as_str().unwrap_or_default()
        )
        .into());
    };
    let id = component["id"].as_str().unwrap_or_default();
    let size = artifact.get("size_bytes").and_then(Value::as_i64);
    if size.is_none_or(|size| size <= 0) {
        return Err(format!("{id} artifact has an invalid pinned size").into());
    }
    if artifact
        .get("sha256")
        .and_then(Value::as_str)
        .is_none_or(|sha| !sha256_pattern().is_match(sha))
    {
        return Err(format!("{id} artifact has an invalid SHA-256 pin").into());
    }
    if artifact.get("url").and_then(Value::as_str).is_none() {
        return Err(format!("{id} artifact URL is missing").into());
    }
    let name = artifact
        .get("name")
        .and_then(Value::as_str)
        .unwrap_or_default();
    if !name.ends_with(".tar.gz") {
        return Err(format!("{id} must use a pinned .tar.gz release archive").into());
    }
    Ok(artifact)
}

/// Mirror Python `mcp_lab.state.default_state_dir` without consulting other services.
fn default_state_dir() -> Result<PathBuf, Failure> {
    if let Some(configured) = env::var_os("MCP_LAB_STATE_DIR") {
        let path = PathBuf::from(configured);
        if !path.is_absolute() {
            return Err("MCP_LAB_STATE_DIR must be an absolute path".into());
        }
        return Ok(path);
    }
    let root = match env::var_os("XDG_STATE_HOME") {
        Some(value) => {
            let root = PathBuf::from(value);
            if !root.is_absolute() {
                return Err("XDG_STATE_HOME must be an absolute path".into());
            }
            root
        }
        None => PathBuf::from(env::var_os("HOME").unwrap_or_default())
            .join(".local")
            .join("state"),
    };
    let legacy = root.join("mcp-lab");
    let configured_root = env::var_os("MCP_LAB_ROOT");
    let checkout = match &configured_root {
        Some(value) => fs::canonicalize(value).unwrap_or_else(|_| PathBuf::from(value)),
        None => env::current_dir().unwrap_or_else(|_| PathBuf::from("/")),
    };
    if configured_root.is_some()
        || (checkout.join("compose.yaml").is_file()
            && checkout
                .join("versions")
                .join("components.lock.json")
                .is_file())
    {
        let local = checkout.join(".state").join("registry");
        let local_lock = local.with_file_name(format!(
            "{}.maintenance.lock",
            local
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or_default()
        ));
        if local.exists() || local_lock.exists() || !legacy.join("state.sqlite3").exists() {
            return Ok(local);
        }
    }
    Ok(legacy)
}

// Distinguish an absent activation (use the pin) from an unreadable record.
// A malformed row must not invalidate other components in the same snapshot.
type Activations = HashMap<String, Option<(String, String)>>;

/// Fetch all executable activations in one read-only SQLite snapshot. Drop the
/// connection before opening any payloads so hashing never holds a read lock.
fn component_activations(root: &Path, state: &Path) -> Result<Activations, Failure> {
    if root == Path::new("/") {
        return Err("filesystem root cannot be registered as a workspace".into());
    }
    let database = state.join("state.sqlite3");
    match fs::symlink_metadata(&database) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(Activations::new()),
        Err(error) => return Err(error.into()),
        Ok(info) if !info.is_file() => return Err("invalid component activation database".into()),
        Ok(_) => {}
    }
    let connection = Connection::open_with_flags(
        database,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )?;
    let mut statement = connection.prepare(
        "SELECT component_id, active_version, active_artifact_sha256 FROM component_activations \
         WHERE root_path = ?1 AND component_id IN ('beads', 'openspec', 'codebase-memory')",
    )?;
    let mut rows = statement.query([root.to_string_lossy()])?;
    let mut activations = Activations::new();
    while let Some(row) = rows.next()? {
        let identity = row.get(1).ok().zip(row.get(2).ok());
        if activations.insert(row.get(0)?, identity).is_some() {
            return Err("duplicate component activation".into());
        }
    }
    Ok(activations)
}

fn active_version<'a>(
    activations: &'a Activations,
    component: &'a Value,
    architecture: &str,
) -> Option<&'a str> {
    let Some(record) = activations.get(component["id"].as_str()?) else {
        return component["version"].as_str();
    };
    let (version, sha) = record.as_ref()?;
    let artifact = artifact_for(component, architecture, version).ok()?;
    (artifact["sha256"].as_str()? == sha).then_some(version)
}

fn bundled_components() -> Result<Option<PathBuf>, Failure> {
    let Some(configured) = env::var_os("MCP_LAB_BUNDLED_COMPONENTS_DIR") else {
        return Ok(None);
    };
    let directory = PathBuf::from(configured);
    if !directory.is_absolute() || directory.is_symlink() || !directory.is_dir() {
        return Err("bundled components path must identify a real, absolute directory".into());
    }
    Ok(Some(directory))
}

fn project_components_root(project_root: &Path) -> Result<Option<PathBuf>, Failure> {
    existing_directory_chain(project_root, &[".state", "components"])
}

fn legacy_components_root(state_root: &Path) -> Result<Option<PathBuf>, Failure> {
    match fs::symlink_metadata(state_root) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(_) => Err(format!(
            "cannot inspect legacy component state: {}",
            state_root.display()
        )
        .into()),
        Ok(info) => {
            if info.file_type().is_symlink() || !info.is_dir() {
                return Ok(None);
            }
            existing_directory_chain(state_root, &["components"])
        }
    }
}

fn git_blob_sha(data: &[u8]) -> String {
    let mut digest = Sha1::new();
    digest.update(format!("blob {}\0", data.len()).as_bytes());
    digest.update(data);
    lower_hex(&digest.finalize())
}

/// Hash the opened file once. Reject replacement, concurrent modification,
/// a short read, or a size change instead of relying on repeated path reads.
pub(super) fn verified_binary_sha256(path: &Path, size: u64) -> Result<String, Failure> {
    let mut file = File::from(open(
        path,
        OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::empty(),
    )?);
    let before = fstat(&file)?;
    if FileType::from_raw_mode(before.st_mode) != FileType::RegularFile
        || before.st_size as u64 != size
        || !same_file_version(&before, &lstat(path)?)
    {
        return Err("invalid installed binary".into());
    }
    let mut digest = Sha256::new();
    let mut buffer = [0; 65536];
    let mut remaining = size;
    while remaining > 0 {
        let n = remaining.min(buffer.len() as u64) as usize;
        file.read_exact(&mut buffer[..n])?;
        digest.update(&buffer[..n]);
        remaining -= n as u64;
    }
    if !same_file_version(&before, &fstat(&file)?) || !same_file_version(&before, &lstat(path)?) {
        return Err("installed binary changed during verification".into());
    }
    Ok(lower_hex(&digest.finalize()))
}

fn verified_skill_blob_sha(package_dir: &Path, relative: &str) -> Result<String, Failure> {
    let relative_path = Path::new(relative);
    if relative.is_empty() || relative_path.is_absolute() || relative.contains('\0') {
        return Err("vendored skill path is not package-relative".into());
    }
    let components = relative_path.components().collect::<Vec<_>>();
    if components.is_empty()
        || components
            .iter()
            .any(|part| !matches!(part, Component::Normal(_)))
    {
        return Err("vendored skill path contains an unsafe component".into());
    }

    // Pin the package root, then walk each parent by descriptor. O_NOFOLLOW
    // on the final file alone is insufficient because it does not protect
    // intermediate directories such as _vendor/superpowers/skills.
    let mut directory = open(
        package_dir,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    for component in &components[..components.len() - 1] {
        directory = openat(
            &directory,
            component.as_os_str(),
            OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::empty(),
        )?;
    }
    let name = match components.last().unwrap() {
        Component::Normal(name) => name,
        _ => unreachable!(),
    };
    let mut file = File::from(openat(
        &directory,
        *name,
        OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
        Mode::empty(),
    )?);
    let before = fstat(&file)?;
    if FileType::from_raw_mode(before.st_mode) != FileType::RegularFile
        || before.st_nlink != 1
        || before.st_size < 0
        || before.st_size as u64 > MAX_SKILL_BYTES
    {
        return Err("vendored skill is not a bounded regular file".into());
    }
    let mut data = Vec::with_capacity(before.st_size as usize);
    (&mut file)
        .take(MAX_SKILL_BYTES + 1)
        .read_to_end(&mut data)?;
    if data.len() as u64 != before.st_size as u64 || data.len() as u64 > MAX_SKILL_BYTES {
        return Err("vendored skill exceeds its size limit or changed while reading".into());
    }
    if !same_file_version(&before, &fstat(&file)?) {
        return Err("vendored skill changed during integrity verification".into());
    }
    Ok(git_blob_sha(&data))
}

fn package_directory(root: Option<&Path>) -> Option<PathBuf> {
    if let Some(configured) = env::var_os("MCP_LAB_SKILLS_ROOT") {
        let configured = PathBuf::from(configured);
        return (configured.is_absolute()
            && existing_directory_chain(&configured, &["_vendor", "superpowers", "skills"])
                .ok()
                .flatten()
                .is_some())
        .then_some(configured);
    }
    if let Some(root) = root
        && existing_directory_chain(root, &["_vendor", "superpowers", "skills"])
            .ok()
            .flatten()
            .is_some()
    {
        return Some(root.to_path_buf());
    }
    if let Some(root) = root
        && let Ok(Some(package)) = existing_directory_chain(root, &["src", "mcp_lab"])
    {
        return Some(package);
    }
    let executable = env::current_exe().ok()?;
    for ancestor in executable.ancestors().take(8) {
        if let Ok(Some(package)) = existing_directory_chain(ancestor, &["src", "mcp_lab"]) {
            return Some(package);
        }
        if existing_directory_chain(ancestor, &["_vendor", "superpowers", "skills"])
            .ok()
            .flatten()
            .is_some()
        {
            return Some(ancestor.to_path_buf());
        }
    }
    None
}

fn superpowers_integrity(component: &Value, package_dir: Option<&Path>) -> &'static str {
    let skills = component.get("skills").and_then(Value::as_array);
    let Some(skills) = skills.filter(|skills| !skills.is_empty()) else {
        return INTEGRITY_UNAVAILABLE;
    };
    let Some(package_dir) = package_dir else {
        return INTEGRITY_UNAVAILABLE;
    };
    for skill in skills {
        let Some(relative) = skill["path"].as_str() else {
            return INTEGRITY_UNAVAILABLE;
        };
        let Some(expected) = skill["blob_sha"].as_str() else {
            return INTEGRITY_UNAVAILABLE;
        };
        match verified_skill_blob_sha(package_dir, relative) {
            Ok(actual) if actual == expected => {}
            Ok(_) => return INTEGRITY_MISMATCH,
            Err(_) => return INTEGRITY_UNAVAILABLE,
        }
    }
    INTEGRITY_VERIFIED
}

fn installed_binary(
    verify: bool,
    target: &Path,
    component_id: &str,
    version: &str,
    architecture: &str,
    artifact: &Value,
) -> Result<Option<PathBuf>, Failure> {
    if target.is_symlink() {
        return Err(format!(
            "refusing symlinked component installation: {}",
            target.display()
        )
        .into());
    }
    if !target.exists() {
        return Ok(None);
    }
    let binary_name = canonical_executable(component_id);
    let binary_dir = target.join("bin");
    let binary = binary_dir.join(binary_name);
    let receipt = target.join("install.json");
    if binary_dir.is_symlink() || binary.is_symlink() || receipt.is_symlink() {
        return Err(format!(
            "refusing symlink inside component installation: {}",
            target.display()
        )
        .into());
    }
    if !binary_dir.is_dir() || !receipt.is_file() {
        return Ok(None);
    }
    let Ok(data) = read_component_json(&receipt, MAX_COMPONENT_RECEIPT) else {
        return Ok(None);
    };
    let Some(data) = data.as_object() else {
        return Ok(None);
    };
    let expected = json!({
        "schema_version": 2,
        "component_id": component_id,
        "version": version,
        "platform": architecture,
        "artifact_sha256": artifact["sha256"],
        "binary_path": format!("bin/{binary_name}"),
    });
    let matches = expected
        .as_object()
        .unwrap()
        .iter()
        .all(|(key, value)| data.get(key) == Some(value));
    if !matches {
        return Ok(None);
    }
    let Some(binary_size) = data
        .get("binary_size_bytes")
        .and_then(Value::as_u64)
        .filter(|size| *size > 0)
    else {
        return Err("invalid installed binary size".into());
    };
    let expected_sha = data.get("binary_sha256").and_then(Value::as_str);
    let Some(expected_sha) = expected_sha.filter(|sha| sha256_pattern().is_match(sha)) else {
        return Ok(None);
    };
    if !verify {
        let metadata = binary.symlink_metadata()?;
        use std::os::unix::fs::MetadataExt;
        if !metadata.is_file() || metadata.len() != binary_size || metadata.mode() & 0o111 == 0 {
            return Ok(None);
        }
    } else if verified_binary_sha256(&binary, binary_size)? != expected_sha {
        return Err(format!("installed binary SHA-256 mismatch: {}", binary.display()).into());
    }
    Ok(Some(binary))
}

/// Keep the first installation's integrity verdict, but continue looking for
/// a verified inventory path in lower-priority locations if that one is broken.
fn scan_installations(
    verify: bool,
    locations: &[PathBuf],
    id: &str,
    version: &str,
    architecture: &str,
    artifact: &Value,
) -> (Option<PathBuf>, &'static str) {
    let mut first = None;
    let platform = architecture.replace('/', "_");
    for location in locations {
        let component_dir = match existing_directory_chain(location, &[id]) {
            Ok(Some(dir)) => dir,
            Ok(None) => continue,
            Err(_) => {
                first.get_or_insert(INTEGRITY_MISMATCH);
                continue;
            }
        };
        let version_dir = component_dir.join(version);
        if !version_dir
            .symlink_metadata()
            .is_ok_and(|info| info.is_dir())
        {
            continue;
        }
        let target = version_dir.join(&platform);
        if !target.join("bin").join(canonical_executable(id)).is_file() {
            first.get_or_insert(INTEGRITY_UNAVAILABLE);
            continue;
        }
        match installed_binary(verify, &target, id, version, architecture, artifact) {
            Ok(Some(binary)) => return (Some(binary), first.unwrap_or(INTEGRITY_VERIFIED)),
            Ok(None) | Err(_) => {
                first.get_or_insert(INTEGRITY_MISMATCH);
            }
        }
    }
    (None, first.unwrap_or(INTEGRITY_UNAVAILABLE))
}

fn current_project_root() -> PathBuf {
    env::var_os("MCP_LAB_ROOT")
        .map(PathBuf::from)
        .unwrap_or_else(|| env::current_dir().unwrap_or_else(|_| PathBuf::from(".")))
}

fn inventory(
    verify: bool,
    manifest: &Value,
    root_input: &Path,
    state: Option<&Path>,
    bundled: Option<PathBuf>,
) -> Vec<DeveloperComponent> {
    let root = project_root(root_input).ok();
    let package_dir = package_directory(root.as_deref());
    let activations = root
        .as_deref()
        .zip(state)
        .and_then(|(root, state)| component_activations(root, state).ok());
    let host = linux_architecture(None, None).ok();
    let architecture = host.as_deref().unwrap_or("linux/amd64");
    let mut locations = Vec::with_capacity(3);
    for location in [
        bundled,
        project_components_root(root.as_deref().unwrap_or(root_input))
            .ok()
            .flatten(),
        state.and_then(|state| legacy_components_root(state).ok().flatten()),
    ]
    .into_iter()
    .flatten()
    {
        if !locations.contains(&location) {
            locations.push(location);
        }
    }
    let mut rows = Vec::new();
    for component in manifest["components"].as_array().into_iter().flatten() {
        let id = component["id"].as_str().unwrap_or_default();
        let mut version = component["version"].as_str().unwrap_or_default();
        let mut binary = None;
        let mut integrity = if verify {
            INTEGRITY_UNAVAILABLE
        } else {
            INTEGRITY_NOT_CHECKED
        };
        if id == "superpowers" && verify {
            integrity = superpowers_integrity(component, package_dir.as_deref());
        } else if executables(id) {
            let active = activations
                .as_ref()
                .and_then(|items| active_version(items, component, architecture));
            // An untrusted activation may fall back to the pin for display,
            // never for a positive integrity assertion.
            version = active.unwrap_or(version);
            if safe_segment(version).is_ok()
                && let Ok(artifact) = artifact_for(component, architecture, version)
            {
                let (path, verdict) =
                    scan_installations(verify, &locations, id, version, architecture, artifact);
                binary = path;
                if verify && active.is_some() && host.is_some() {
                    integrity = verdict;
                }
            }
        }
        rows.push(DeveloperComponent {
            id: id.to_string(),
            name: component["name"].as_str().unwrap_or_default().to_string(),
            version: version.to_string(),
            integration: component["integration"]
                .as_str()
                .unwrap_or_default()
                .to_string(),
            status: component["status"].as_str().unwrap_or_default().to_string(),
            // The manifest's qualification evidence applies only to its
            // pinned version, never to an independently activated candidate.
            qualification: if component["version"].as_str() == Some(version) {
                component["verification"]["status"]
                    .as_str()
                    .unwrap_or_default()
            } else {
                "pending"
            }
            .to_string(),
            installed: binary.is_some(),
            integrity_verified: integrity == INTEGRITY_VERIFIED,
            integrity,
            binary: binary.map(|path| path.to_string_lossy().into_owned()),
            installation_model: if id == "superpowers" {
                "agent-side"
            } else {
                "project-local"
            },
        });
    }
    rows
}

fn load_manifest() -> Result<Value, Failure> {
    let path = default_manifest_path()?;
    let name = path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or_default()
        .to_string();
    let manifest = read_component_json(&path, MAX_COMPONENT_MANIFEST)
        .map_err(|_| format!("cannot read component manifest: {name}"))?;
    validate_manifest(&manifest)?;
    Ok(manifest)
}

fn default_manifest_path() -> Result<PathBuf, Failure> {
    if let Some(configured) = env::var_os("MCP_LAB_COMPONENTS_MANIFEST") {
        return Ok(PathBuf::from(configured));
    }
    if let Some(root) = env::var_os("MCP_LAB_ROOT") {
        let manifest = PathBuf::from(root)
            .join("versions")
            .join("components.lock.json");
        if manifest.is_file() {
            return Ok(manifest);
        }
    }
    // The spike lives under the repository's experiments/ tree; mirror Python's
    // source-root fallback by walking up to the checkout that owns versions/.
    let mut candidate = env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| PathBuf::from("."));
    for _ in 0..6 {
        let manifest = candidate.join("versions").join("components.lock.json");
        if manifest.is_file() {
            return Ok(manifest);
        }
        if !candidate.pop() {
            break;
        }
    }
    Err("cannot read component manifest: components.lock.json".into())
}

fn validate_manifest(data: &Value) -> Result<(), Failure> {
    if data.get("schema_version").and_then(Value::as_i64) != Some(1) {
        return Err("component manifest must be a schema_version 1 object".into());
    }
    if data.get("product").and_then(Value::as_str) != Some("MCP Lab") {
        return Err("component manifest product identity mismatch".into());
    }
    let Some(components) = data.get("components").and_then(Value::as_array) else {
        return Err("components must be an array".into());
    };
    if components.iter().any(|item| !item.is_object()) {
        return Err("each component must be an object".into());
    }
    let mut ids: Vec<&str> = Vec::new();
    for component in components {
        let Some(id) = component["id"].as_str().filter(|id| !id.is_empty()) else {
            return Err("each component must have a non-empty string id".into());
        };
        ids.push(id);
        let name = component["name"]
            .as_str()
            .filter(|name| !name.trim().is_empty());
        if name.is_none() {
            return Err(format!("{id}: component must have a non-empty string name").into());
        }
        let integration = component["integration"]
            .as_str()
            .filter(|value| !value.trim().is_empty());
        if integration.is_none() {
            return Err(format!("{id}: component must declare a non-empty integration").into());
        }
        let version = component["version"].as_str();
        if version.is_none_or(|version| !version_pattern().is_match(version)) {
            return Err(format!("{id}: component version must be a safe non-empty string").into());
        }
        if component["status"].as_str() != Some("candidate") {
            return Err(format!("{id}: unverified components must remain candidates").into());
        }
        let Some(verification) = component.get("verification").and_then(Value::as_object) else {
            return Err(format!("{id}: qualification must be an object").into());
        };
        let qualification = verification.get("status").and_then(Value::as_str);
        if !matches!(qualification, Some("pending" | "partial" | "qualified")) {
            return Err(format!(
                "{id}: qualification status must be pending, partial or qualified"
            )
            .into());
        }
        let required = verification.get("required").and_then(Value::as_array);
        if required.is_none_or(|required| {
            required
                .iter()
                .any(|item| item.as_str().is_none_or(|s| s.trim().is_empty()))
        }) {
            return Err(format!(
                "{id}: remaining native checks must be an array of non-empty strings"
            )
            .into());
        }
        let evidence = verification.get("evidence").and_then(Value::as_array);
        if evidence.is_none_or(|evidence| {
            evidence
                .iter()
                .any(|item| item.as_str().is_none_or(|s| s.trim().is_empty()))
        }) {
            return Err(format!(
                "{id}: qualification evidence must be an array of non-empty strings"
            )
            .into());
        }
        match qualification {
            Some("pending") if required.is_none_or(Vec::is_empty) => {
                return Err(format!(
                    "{id}: pending qualification must list remaining native checks"
                )
                .into());
            }
            Some("partial")
                if evidence.is_none_or(Vec::is_empty) || required.is_none_or(Vec::is_empty) =>
            {
                return Err(format!(
                    "{id}: partial qualification requires evidence and remaining native checks"
                )
                .into());
            }
            Some("qualified")
                if evidence.is_none_or(Vec::is_empty) || !required.is_none_or(Vec::is_empty) =>
            {
                return Err(format!(
                    "{id}: qualified components require evidence and no remaining native checks"
                )
                .into());
            }
            _ => {}
        }
        if id == "superpowers" {
            let commit = component["commit"].as_str();
            if commit.is_none_or(|commit| {
                commit.len() != 40 || !commit.chars().all(|c| c.is_ascii_hexdigit())
            }) {
                return Err("superpowers must pin an exact Git commit".into());
            }
            let skills = component["skills"]
                .as_array()
                .filter(|skills| !skills.is_empty());
            let Some(skills) = skills else {
                return Err("superpowers must declare its pinned skill bundle".into());
            };
            let mut skill_ids: Vec<&str> = Vec::new();
            for skill in skills {
                let Some(skill_id) = skill["id"].as_str() else {
                    return Err("each Superpowers skill pin must be an object".into());
                };
                let expected_path = format!("_vendor/superpowers/skills/{skill_id}/SKILL.md");
                if skill["path"].as_str() != Some(expected_path.as_str())
                    || skill["blob_sha"].as_str().is_none_or(|sha| sha.len() != 40)
                {
                    return Err("Superpowers skill pins require a safe ID, package-relative path and Git blob SHA".into());
                }
                skill_ids.push(skill_id);
            }
            if skill_ids.len() != skill_ids.iter().collect::<HashSet<_>>().len() {
                return Err("Superpowers skill IDs must be unique".into());
            }
            continue;
        }
        validate_artifact_map(id, component.get("artifacts"))?;
        let Some(catalog) = component.get("version_catalog").and_then(Value::as_object) else {
            return Err(format!("{id}: version catalog must be a non-empty object").into());
        };
        if catalog.is_empty() {
            return Err(format!("{id}: version catalog must be a non-empty object").into());
        }
        let current = component["version"].as_str().unwrap_or_default();
        if !catalog.contains_key(current) {
            return Err(format!("{id}: current version must be in version catalog").into());
        }
        if catalog.get(current) != component.get("artifacts") {
            return Err(format!("{id}: current artifacts must match the version catalog").into());
        }
    }
    let unique: HashSet<&str> = ids.iter().copied().collect();
    if unique.len() != ids.len()
        || !unique.contains("beads")
        || !unique.contains("openspec")
        || !unique.contains("codebase-memory")
        || !unique.contains("superpowers")
    {
        return Err(
            "manifest must contain exactly the four mandatory Developer Ecosystem components"
                .into(),
        );
    }
    Ok(())
}

fn validate_artifact_map(component_id: &str, artifacts: Option<&Value>) -> Result<(), Failure> {
    let Some(artifacts) = artifacts.and_then(Value::as_object) else {
        return Err(format!("{component_id}: both Linux architectures must be pinned").into());
    };
    if artifacts.len() != 2
        || !artifacts.contains_key("linux/amd64")
        || !artifacts.contains_key("linux/arm64")
    {
        return Err(format!("{component_id}: both Linux architectures must be pinned").into());
    }
    for (architecture, artifact) in artifacts {
        let Some(artifact) = artifact.as_object() else {
            return Err(
                format!("{component_id}/{architecture}: artifact must be an object").into(),
            );
        };
        if artifact
            .get("name")
            .and_then(Value::as_str)
            .is_none_or(str::is_empty)
        {
            return Err(format!("{component_id}/{architecture}: artifact name is required").into());
        }
        if artifact
            .get("size_bytes")
            .and_then(Value::as_i64)
            .is_none_or(|size| size <= 0)
        {
            return Err(format!(
                "{component_id}/{architecture}: positive artifact size is required"
            )
            .into());
        }
        if artifact
            .get("sha256")
            .and_then(Value::as_str)
            .is_none_or(|sha| !sha256_pattern().is_match(sha))
        {
            return Err(
                format!("{component_id}/{architecture}: SHA-256 digest is required").into(),
            );
        }
        if artifact
            .get("url")
            .and_then(Value::as_str)
            .is_none_or(|url| !url.starts_with("https://"))
        {
            return Err(
                format!("{component_id}/{architecture}: HTTPS artifact URL is required").into(),
            );
        }
    }
    Ok(())
}

/// MCP inventory uses reduced assurance. Operator CLI and Codebase Memory
/// retain their independent full-verification paths.
pub(super) fn developer_components(_fixture: &Fixture<'_>) -> Result<Payload, Failure> {
    developer_components_standalone()
}

// Live inventory is environment-driven and uses the same bounded metadata
// scan as status. It never asserts executable or skill integrity.
pub(super) fn developer_components_standalone() -> Result<Payload, Failure> {
    let manifest = load_manifest()?;
    component_payload(inventory(
        false,
        &manifest,
        &current_project_root(),
        default_state_dir().ok().as_deref(),
        bundled_components().ok().flatten(),
    ))
}

// A qualified agent-side component needs no container executable. Native
// components require both an installed receipt and qualification evidence.
fn developer_profile_status(rows: &[DeveloperComponent]) -> &'static str {
    const MANDATORY: [&str; 4] = ["beads", "openspec", "codebase-memory", "superpowers"];
    let selected: Vec<_> = rows
        .iter()
        .filter(|row| MANDATORY.contains(&row.id.as_str()))
        .collect();
    if selected.len() == MANDATORY.len()
        && MANDATORY
            .iter()
            .all(|id| selected.iter().any(|row| row.id == *id))
        && selected.iter().all(|row| {
            row.qualification == "qualified"
                && (row.installed || row.installation_model == "agent-side")
        })
    {
        "qualified"
    } else if selected
        .iter()
        .any(|row| row.installed || matches!(row.qualification.as_str(), "partial" | "qualified"))
    {
        "partial"
    } else {
        "pending"
    }
}

pub(super) fn status_counts() -> Result<(usize, usize, usize, usize, &'static str), Failure> {
    let rows = inventory(
        false,
        &load_manifest()?,
        &current_project_root(),
        default_state_dir().ok().as_deref(),
        bundled_components().ok().flatten(),
    );
    let profile = developer_profile_status(&rows);
    Ok((
        rows.len(),
        rows.iter().filter(|r| r.installed).count(),
        rows.iter()
            .filter(|r| r.installation_model == "agent-side")
            .count(),
        rows.iter()
            .filter(|r| r.qualification == "qualified")
            .count(),
        profile,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use rustix::fs::inotify;
    use std::{
        mem::MaybeUninit,
        os::unix::fs::{DirBuilderExt, PermissionsExt},
    };

    struct Tree(PathBuf);

    impl Drop for Tree {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn tree() -> Tree {
        let path = env::temp_dir().join(format!("components-{}", uuid::Uuid::new_v4()));
        fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
        Tree(path)
    }

    fn install(root: &Path) -> (Value, PathBuf) {
        let manifest: Value =
            serde_json::from_str(include_str!("../../../versions/components.lock.json")).unwrap();
        let beads = manifest["components"]
            .as_array()
            .unwrap()
            .iter()
            .find(|c| c["id"] == "beads")
            .unwrap();
        let architecture = linux_architecture(None, None).unwrap();
        let version = beads["version"].as_str().unwrap();
        let target = root
            .join("beads")
            .join(version)
            .join(architecture.replace('/', "_"));
        fs::create_dir_all(target.join("bin")).unwrap();
        let receipt = json!({
            "schema_version": 2, "component_id": "beads", "version": version,
            "platform": architecture, "artifact_sha256": beads["artifacts"][&architecture]["sha256"],
            "binary_path": "bin/bd", "binary_size_bytes": 4,
            "binary_sha256": lower_hex(&Sha256::digest(b"test")),
        });
        fs::write(target.join("install.json"), receipt.to_string()).unwrap();
        fs::write(target.join("bin/bd"), b"test").unwrap();
        fs::set_permissions(target.join("bin/bd"), fs::Permissions::from_mode(0o700)).unwrap();
        (manifest, target)
    }
    #[test]
    fn profile_requires_all_mandatory_installations_and_qualifications() {
        let home = tree();
        let (manifest, _) = install(&home.0);
        let mut rows = inventory(false, &manifest, &home.0, None, Some(home.0.clone()));
        for row in &mut rows {
            row.installed = false;
            row.qualification = "pending".into();
        }
        assert_eq!(developer_profile_status(&rows), "pending");
        for row in &mut rows {
            row.qualification = "qualified".into();
        }
        assert_eq!(developer_profile_status(&rows), "partial");
        for row in &mut rows {
            row.installed = row.installation_model != "agent-side";
        }
        assert_eq!(developer_profile_status(&rows), "qualified");
        rows.iter_mut()
            .find(|row| row.id == "beads")
            .unwrap()
            .qualification = "partial".into();
        assert_eq!(developer_profile_status(&rows), "partial");
        rows.retain(|row| row.id != "beads");
        assert_eq!(developer_profile_status(&rows), "partial");
    }

    #[test]
    fn reduced_inventory_never_claims_full_integrity() {
        let home = tree();
        let (manifest, _) = install(&home.0);
        let rows = inventory(
            false,
            &manifest,
            &home.0,
            Some(&home.0),
            Some(home.0.clone()),
        );
        assert!(rows.iter().any(|row| row.id == "beads" && row.installed));
        assert!(
            rows.iter()
                .all(|row| !row.integrity_verified && row.integrity == INTEGRITY_NOT_CHECKED)
        );
        let full = inventory(
            true,
            &manifest,
            &home.0,
            Some(&home.0),
            Some(home.0.clone()),
        );
        assert!(
            full.iter()
                .any(|row| row.id == "beads" && row.integrity == INTEGRITY_VERIFIED)
        );
    }

    #[test]
    fn summary_checks_executable_metadata_without_claiming_integrity() {
        let home = tree();
        let (manifest, target) = install(&home.0);
        let summary = || {
            inventory(false, &manifest, &home.0, None, Some(home.0.clone()))
                .into_iter()
                .find(|row| row.id == "beads")
                .unwrap()
        };
        let row = summary();
        assert!(row.installed);
        assert!(!row.integrity_verified);
        fs::set_permissions(target.join("bin/bd"), fs::Permissions::from_mode(0o600)).unwrap();
        assert!(!summary().installed);
    }

    fn beads(root: &Path, manifest: &Value) -> Value {
        serde_json::to_value(
            inventory(true, manifest, root, Some(root), Some(root.join("bundle")))
                .into_iter()
                .find(|row| row.id == "beads")
                .unwrap(),
        )
        .unwrap()
    }

    fn superpowers_manifest(expected_blob: &str) -> Value {
        let mut manifest: Value =
            serde_json::from_str(include_str!("../../../versions/components.lock.json")).unwrap();
        let component = manifest["components"]
            .as_array_mut()
            .unwrap()
            .iter_mut()
            .find(|component| component["id"] == "superpowers")
            .unwrap();
        component["skills"] = json!([{
            "id": "fixture",
            "path": "_vendor/superpowers/skills/fixture/SKILL.md",
            "blob_sha": expected_blob,
        }]);
        manifest
    }

    fn superpowers_row(root: &Path, manifest: &Value) -> DeveloperComponent {
        inventory(true, manifest, root, None, None)
            .into_iter()
            .find(|row| row.id == "superpowers")
            .unwrap()
    }

    #[test]
    fn component_metadata_is_bounded_and_never_follows_final_links() -> Result<(), Failure> {
        use std::os::unix::fs::symlink;
        let root = tree();
        let path = root.0.join("install.json");
        let body = br#"{"version":"1"}"#;
        fs::write(&path, body)?;
        assert_eq!(
            read_component_json(&path, body.len() as u64)?,
            json!({"version":"1"})
        );
        assert!(read_component_json(&path, body.len() as u64 - 1).is_err());
        let alias = root.0.join("alias.json");
        symlink(&path, &alias)?;
        assert!(read_component_json(&alias, MAX_COMPONENT_RECEIPT).is_err());
        fs::hard_link(&path, root.0.join("hard.json"))?;
        assert!(read_component_json(&path, MAX_COMPONENT_RECEIPT).is_err());
        fs::remove_file(root.0.join("hard.json"))?;
        fs::write(&path, b"invalid json")?;
        assert!(read_component_json(&path, MAX_COMPONENT_RECEIPT).is_err());
        for raw in [
            br#"{"version":"untrusted","version":"1"}"#.as_slice(),
            br#"{"artifacts":[{"sha256":"bad","sha256":"good"}]}"#.as_slice(),
        ] {
            fs::write(&path, raw)?;
            assert!(read_component_json(&path, MAX_COMPONENT_RECEIPT).is_err());
            assert_eq!(fs::read(&path)?, raw);
        }
        Ok(())
    }

    #[test]
    fn superpowers_integrity_uses_package_relative_skills_and_python_wire_shape() {
        let Tree(ref root) = tree();
        let skill = root.join("src/mcp_lab/_vendor/superpowers/skills/fixture/SKILL.md");
        fs::create_dir_all(skill.parent().unwrap()).unwrap();
        let content = b"# Fixture skill\n";
        fs::write(&skill, content).unwrap();

        let row = superpowers_row(root, &superpowers_manifest(&git_blob_sha(content)));
        assert_eq!(row.integrity, INTEGRITY_VERIFIED);
        assert!(row.integrity_verified);

        let payload = component_payload(vec![row]).unwrap();
        let text = &payload.text[0];
        let fields = [
            "\"id\"",
            "\"name\"",
            "\"version\"",
            "\"integration\"",
            "\"status\"",
            "\"qualification\"",
            "\"installed\"",
            "\"integrity_verified\"",
            "\"integrity\"",
            "\"binary\"",
            "\"installation_model\"",
        ];
        let positions: Vec<_> = fields
            .iter()
            .map(|field| text.find(field).unwrap())
            .collect();
        assert!(positions.windows(2).all(|pair| pair[0] < pair[1]));
        assert!(!text.contains("candidate_version"));
        assert!(
            payload.structured["result"][0]
                .get("candidate_version")
                .is_none()
        );
    }

    #[test]
    fn superpowers_integrity_rejects_symlinked_skills() {
        let Tree(ref root) = tree();
        let skill = root.join("src/mcp_lab/_vendor/superpowers/skills/fixture/SKILL.md");
        fs::create_dir_all(skill.parent().unwrap()).unwrap();
        let outside = root.join("outside.md");
        fs::write(&outside, b"# Fixture skill\n").unwrap();
        std::os::unix::fs::symlink(&outside, &skill).unwrap();

        let row = superpowers_row(
            root,
            &superpowers_manifest(&git_blob_sha(b"# Fixture skill\n")),
        );
        assert_eq!(row.integrity, INTEGRITY_UNAVAILABLE);
        assert!(!row.integrity_verified);
    }

    #[test]
    fn superpowers_integrity_rejects_symlinked_parent_directories() {
        let Tree(ref root) = tree();
        let package = root.join("src/mcp_lab");
        let superpowers = package.join("_vendor/superpowers");
        let real_skill = superpowers.join("skills-real/fixture/SKILL.md");
        fs::create_dir_all(real_skill.parent().unwrap()).unwrap();
        let content = b"# Fixture skill\n";
        fs::write(&real_skill, content).unwrap();
        std::os::unix::fs::symlink("skills-real", superpowers.join("skills")).unwrap();

        let row = superpowers_row(root, &superpowers_manifest(&git_blob_sha(content)));
        assert_eq!(row.integrity, INTEGRITY_UNAVAILABLE);
        assert!(!row.integrity_verified);
    }

    #[test]
    fn superpowers_integrity_rejects_oversized_skill_before_hashing() {
        let Tree(ref root) = tree();
        let skill = root.join("src/mcp_lab/_vendor/superpowers/skills/fixture/SKILL.md");
        fs::create_dir_all(skill.parent().unwrap()).unwrap();
        fs::write(&skill, vec![b'x'; MAX_SKILL_BYTES as usize + 1]).unwrap();

        let row = superpowers_row(root, &superpowers_manifest(&git_blob_sha(b"unused")));
        assert_eq!(row.integrity, INTEGRITY_UNAVAILABLE);
        assert!(!row.integrity_verified);
    }

    #[test]
    fn superpowers_integrity_reports_pinned_blob_mismatch() {
        let Tree(ref root) = tree();
        let skill = root.join("src/mcp_lab/_vendor/superpowers/skills/fixture/SKILL.md");
        fs::create_dir_all(skill.parent().unwrap()).unwrap();
        fs::write(&skill, b"# Changed skill\n").unwrap();

        let row = superpowers_row(
            root,
            &superpowers_manifest(&git_blob_sha(b"# Original skill\n")),
        );
        assert_eq!(row.integrity, INTEGRITY_MISMATCH);
        assert!(!row.integrity_verified);
    }

    #[test]
    fn one_open_per_snapshot_and_fresh_binary_and_activation_on_next_call() -> Result<(), Failure> {
        let Tree(ref root) = tree();
        let (manifest, target) = install(&root.join("bundle"));
        let db = root.join("state.sqlite3");
        let binary = target.join("bin/bd");
        Connection::open(&db)?.execute_batch(
            "CREATE TABLE component_activations(
            root_path, component_id, active_version, active_artifact_sha256)",
        )?;

        // Watch opens AND closes so successive opens do not get coalesced.
        let fd = inotify::init(inotify::CreateFlags::NONBLOCK | inotify::CreateFlags::CLOEXEC)?;
        let mut counts = HashMap::new();
        for path in [&binary, &target.join("install.json"), &db] {
            let watch = inotify::add_watch(
                &fd,
                path,
                inotify::WatchFlags::OPEN | inotify::WatchFlags::CLOSE,
            )?;
            counts.insert(watch, 0);
        }
        let first = beads(root, &manifest);
        assert_eq!(first["integrity"], INTEGRITY_VERIFIED);
        let mut buf = [MaybeUninit::uninit(); 512];
        let mut events = inotify::Reader::new(fd, &mut buf);
        loop {
            match events.next() {
                Ok(event) if event.events().contains(inotify::ReadFlags::OPEN) => {
                    *counts.get_mut(&event.wd()).unwrap() += 1
                }
                Ok(_) => {}
                Err(rustix::io::Errno::AGAIN) => break,
                Err(error) => return Err(error.into()),
            }
        }
        assert!(counts.values().all(|count| *count == 1), "{counts:?}");

        fs::write(&binary, b"truncated or extended")?;
        assert_eq!(beads(root, &manifest)["integrity"], INTEGRITY_MISMATCH);
        fs::write(&binary, b"best")?;
        assert_eq!(beads(root, &manifest)["integrity"], INTEGRITY_MISMATCH);
        fs::write(&binary, b"test")?;
        Connection::open(&db)?.execute(
            "INSERT INTO component_activations VALUES (?1, 'beads', ?2, ?3)",
            [
                root.canonicalize()?.to_string_lossy().as_ref(),
                first["version"].as_str().unwrap(),
                &"0".repeat(64),
            ],
        )?;
        let row = beads(root, &manifest);
        assert_eq!(row["installed"], true);
        assert_eq!(row["integrity"], INTEGRITY_UNAVAILABLE);
        assert_eq!(row["integrity_verified"], false);
        fs::write(db, b"invalid SQLite")?;
        assert_eq!(beads(root, &manifest)["integrity"], INTEGRITY_UNAVAILABLE);
        Ok(())
    }

    #[test]
    fn inventory_fallback_cannot_clear_a_higher_priority_integrity_failure() {
        let Tree(ref root) = tree();
        let (manifest, target) = install(&root.join("bundle"));
        let (_, local) = install(&root.join(".state/components"));
        fs::write(target.join("install.json"), "{}").unwrap();
        let row = beads(root, &manifest);
        assert_eq!(row["binary"], local.join("bin/bd").to_str().unwrap());
        assert_eq!(row["integrity"], INTEGRITY_MISMATCH);
        assert_eq!(row["integrity_verified"], false);
        fs::remove_file(target.join("bin/bd")).unwrap();
        assert_eq!(beads(root, &manifest)["integrity"], INTEGRITY_UNAVAILABLE);
        assert!(!root.join("state.sqlite3").exists());
    }
}
