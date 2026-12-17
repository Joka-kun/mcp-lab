//! Checksum-pinned upstream component installer and inspector.
//!
//! Ported from `src/mcp_lab/artifacts.py` and `src/mcp_lab/components.py`.
//! Only verified release archives are read: the installer downloads the
//! pinned `.tar.gz`, extracts one allowlisted regular-file member into a
//! versioned project-local directory and writes an installation receipt.

#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
use std::{
    fs,
    io::{Read, Write},
    path::{Path, PathBuf},
    process::Command,
    time::Duration,
};

use serde_json::{Value, json};
use sha2::{Digest, Sha256};

use crate::{Failure, Payload, native_process};

const MAX_ARCHIVE_BYTES: u64 = 256 * 1024 * 1024;
const MAX_BINARY_BYTES: u64 = 512 * 1024 * 1024;
const MAX_RECEIPT_BYTES: u64 = 64 * 1024;
const IO_CHUNK: usize = 1024 * 1024;
const DOWNLOAD_ATTEMPTS: u32 = 3;
const BOOTSTRAP_COMPONENTS: [&str; 3] = ["beads", "openspec", "codebase-memory"];
const REQUIRED_COMPONENTS: [&str; 4] = ["beads", "openspec", "codebase-memory", "superpowers"];

fn executable_names(id: &str) -> &'static [&'static str] {
    match id {
        "beads" => &["bd"],
        "openspec" => &["openspec", "openspec-linux-x64", "openspec-linux-arm64"],
        "codebase-memory" => &["codebase-memory-mcp"],
        _ => &[],
    }
}

fn canonical_executable(id: &str) -> &'static str {
    match id {
        "beads" => "bd",
        "openspec" => "openspec",
        "codebase-memory" => "codebase-memory-mcp",
        _ => "",
    }
}

fn health_arguments(id: &str) -> Option<&'static [&'static str]> {
    match id {
        "beads" => Some(&["version"]),
        "openspec" => Some(&["--version"]),
        "codebase-memory" => Some(&["--version"]),
        _ => None,
    }
}

/// Manifest key for the current Linux host architecture.
pub(super) fn linux_architecture() -> Result<&'static str, Failure> {
    match std::env::consts::ARCH {
        "x86_64" | "aarch64" => Ok(if std::env::consts::ARCH == "x86_64" {
            "linux/amd64"
        } else {
            "linux/arm64"
        }),
        other => Err(format!(
            "unsupported host platform: linux/{other}; supported targets are linux/amd64 and linux/arm64"
        )
        .into()),
    }
}

fn safe_segment(value: &str) -> Result<(), Failure> {
    let bytes = value.as_bytes();
    if bytes.is_empty()
        || bytes.len() > 64
        || !bytes[0].is_ascii_lowercase() && !bytes[0].is_ascii_digit()
    {
        return Err("component identity or version is not a safe path segment".into());
    }
    if !bytes.iter().all(|b| {
        b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'.' | b'+' | b'_' | b'-')
    }) {
        return Err("component identity or version is not a safe path segment".into());
    }
    Ok(())
}

fn sha256_path(path: &Path) -> Result<String, Failure> {
    let mut file = fs::File::open(path)?;
    let mut digest = Sha256::new();
    let mut chunk = vec![0_u8; IO_CHUNK];
    loop {
        let read = file.read(&mut chunk)?;
        if read == 0 {
            break;
        }
        digest.update(&chunk[..read]);
    }
    Ok(digest
        .finalize()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect())
}

fn sha256_valid(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

/// Load and validate the pinned component manifest for a project root.
fn load_manifest(project_root: &Path) -> Result<Value, Failure> {
    let path = project_root.join("versions").join("components.lock.json");
    let raw = fs::read(&path)
        .map_err(|_| format!("cannot read component manifest: {}", path.display()))?;
    let data: Value = serde_json::from_slice(&raw)
        .map_err(|_| format!("cannot read component manifest: {}", path.display()))?;
    validate_manifest(&data)?;
    Ok(data)
}

fn validate_manifest(data: &Value) -> Result<(), Failure> {
    let Value::Object(map) = data else {
        return Err("component manifest must be a schema_version 1 object".into());
    };
    if map.get("schema_version") != Some(&json!(1)) {
        return Err("component manifest must be a schema_version 1 object".into());
    }
    if map.get("product") != Some(&json!("MCP Lab")) {
        return Err("component manifest product identity mismatch".into());
    }
    let Some(components) = map.get("components").and_then(Value::as_array) else {
        return Err("components must be an array".into());
    };
    let mut ids: Vec<&str> = Vec::new();
    for item in components {
        let Some(id) = item.get("id").and_then(Value::as_str) else {
            return Err("each component must have a non-empty string id".into());
        };
        if id.is_empty() {
            return Err("each component must have a non-empty string id".into());
        }
        if item
            .get("name")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .is_empty()
        {
            return Err(format!("{id}: component must have a non-empty string name").into());
        }
        if item
            .get("integration")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .is_empty()
        {
            return Err(format!("{id}: component must declare a non-empty integration").into());
        }
        match item.get("version").and_then(Value::as_str) {
            Some(version)
                if version.len() <= 64
                    && version.bytes().all(|b| {
                        b.is_ascii_alphanumeric() || matches!(b, b'.' | b'+' | b'_' | b'-')
                    }) => {}
            _ => {
                return Err(
                    format!("{id}: component version must be a safe non-empty string").into(),
                );
            }
        }
        if item.get("status") != Some(&json!("candidate")) {
            return Err(format!("{id}: component status must be candidate").into());
        }
        if item
            .get("verification")
            .and_then(|v| v.get("status"))
            .is_none()
        {
            return Err(format!("{id}: component must declare a verification status").into());
        }
        ids.push(id);
    }
    if ids.len() != REQUIRED_COMPONENTS.len()
        || !REQUIRED_COMPONENTS.iter().all(|r| ids.contains(r))
    {
        return Err(
            "manifest must contain exactly the four mandatory Developer Ecosystem components"
                .into(),
        );
    }
    Ok(())
}

fn component<'a>(manifest: &'a Value, id: &str) -> Result<&'a Value, Failure> {
    if id == "superpowers" {
        return Err(
            "Superpowers is agent-side; install it through the selected agent harness".into(),
        );
    }
    manifest
        .get("components")
        .and_then(Value::as_array)
        .and_then(|items| {
            items
                .iter()
                .find(|item| item.get("id").and_then(Value::as_str) == Some(id))
        })
        .ok_or_else(|| format!("unsupported Developer Ecosystem component: {id}").into())
}

/// Architecture pins for a component version, honoring the trusted catalog.
fn artifact_for(
    component: &Value,
    architecture: &str,
    version: Option<&str>,
) -> Result<Value, Failure> {
    let id = component.get("id").and_then(Value::as_str).unwrap_or("?");
    let candidate = component
        .get("version")
        .and_then(Value::as_str)
        .unwrap_or("");
    let selected = version.unwrap_or(candidate);
    let artifacts = if selected == candidate {
        component.get("artifacts")
    } else {
        component
            .get("version_catalog")
            .and_then(Value::as_object)
            .and_then(|catalog| catalog.get(selected))
    };
    let artifact = artifacts
        .and_then(Value::as_object)
        .and_then(|m| m.get(architecture));
    let Some(artifact) = artifact.and_then(Value::as_object) else {
        return Err(
            format!("{id} version {selected} has no trusted artifact for {architecture}").into(),
        );
    };
    match artifact.get("size_bytes").and_then(Value::as_u64) {
        Some(size) if size > 0 => {}
        _ => return Err(format!("{id} artifact has an invalid pinned size").into()),
    }
    match artifact.get("sha256").and_then(Value::as_str) {
        Some(sha) if sha256_valid(sha) => {}
        _ => return Err(format!("{id} artifact has an invalid SHA-256 pin").into()),
    }
    if artifact.get("url").and_then(Value::as_str).is_none() {
        return Err(format!("{id} artifact URL is missing").into());
    }
    match artifact.get("name").and_then(Value::as_str) {
        Some(name) if name.ends_with(".tar.gz") => {}
        _ => return Err(format!("{id} must use a pinned .tar.gz release archive").into()),
    }
    Ok(Value::Object(artifact.clone()))
}

fn validate_release_url(url: &str) -> Result<(), Failure> {
    let Some(rest) = url.strip_prefix("https://") else {
        return Err("artifact URL must be an official HTTPS GitHub release asset URL".into());
    };
    let (host, path) = match rest.split_once('/') {
        Some((host, path)) => (host, path),
        None => {
            return Err("artifact URL must be an official HTTPS GitHub release asset URL".into());
        }
    };
    if host != "github.com" || !path.contains("/releases/download/") {
        return Err("artifact URL must be an official HTTPS GitHub release asset URL".into());
    }
    Ok(())
}

fn download_verified(
    url: &str,
    expected_size: u64,
    expected_sha256: &str,
    destination: &Path,
) -> Result<(), Failure> {
    validate_release_url(url)?;
    if expected_size > MAX_ARCHIVE_BYTES {
        return Err("pinned archive exceeds the installer size limit".into());
    }
    let mut last_error: Option<Failure> = None;
    for _ in 0..DOWNLOAD_ATTEMPTS {
        if destination.exists() {
            let _ = fs::remove_file(destination);
        }
        let request = ureq::get(url)
            .set("Accept", "application/octet-stream")
            .set("User-Agent", "MCP-Lab-artifact-installer/0.1")
            .call();
        let response = match request {
            Ok(response) => response,
            Err(error) => {
                last_error = Some(format!("could not download pinned artifact: {error}").into());
                continue;
            }
        };
        let mut reader = response.into_reader();
        let mut out = match fs::File::create(destination) {
            Ok(file) => file,
            Err(error) => {
                last_error = Some(format!("could not write pinned artifact: {error}").into());
                continue;
            }
        };
        let mut hasher = Sha256::new();
        let mut written: u64 = 0;
        let mut failed = false;
        let mut chunk = vec![0_u8; IO_CHUNK];
        loop {
            match reader.read(&mut chunk) {
                Ok(0) => break,
                Ok(n) => {
                    written += n as u64;
                    if written > expected_size {
                        last_error = Some(
                            format!("artifact size mismatch: expected {expected_size}, received {written}")
                                .into(),
                        );
                        failed = true;
                        break;
                    }
                    hasher.update(&chunk[..n]);
                    if let Err(error) = out.write_all(&chunk[..n]) {
                        last_error =
                            Some(format!("could not write pinned artifact: {error}").into());
                        failed = true;
                        break;
                    }
                }
                Err(error) => {
                    last_error =
                        Some(format!("could not download pinned artifact: {error}").into());
                    failed = true;
                    break;
                }
            }
        }
        if failed {
            let _ = fs::remove_file(destination);
            continue;
        }
        if written != expected_size {
            last_error = Some(
                format!("artifact size mismatch: expected {expected_size}, received {written}")
                    .into(),
            );
            let _ = fs::remove_file(destination);
            continue;
        }
        let digest_hex: String = hasher
            .finalize()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        if digest_hex != expected_sha256 {
            last_error = Some("artifact SHA-256 does not match the pinned digest".into());
            let _ = fs::remove_file(destination);
            continue;
        }
        return Ok(());
    }
    Err(format!(
        "could not download pinned artifact after {DOWNLOAD_ATTEMPTS} attempts: {}",
        last_error.map(|e| e.to_string()).unwrap_or_default()
    )
    .into())
}

/// Extract one allowlisted regular-file member from a gzip tar archive.
fn extract_executable(archive: &Path, destination: &Path, allowed: &[&str]) -> Result<(), Failure> {
    let file = fs::File::open(archive)?;
    let mut decoder = flate2::read::GzDecoder::new(file);
    let mut header = [0_u8; 512];
    let mut expanded: u64 = 0;
    let mut entries: u32 = 0;
    loop {
        if decoder.read_exact(&mut header).is_err() {
            break;
        }
        entries += 1;
        if entries > 10_000 {
            return Err("archive contains too many entries".into());
        }
        if header[..512].iter().all(|b| *b == 0) {
            break;
        }
        let name = String::from_utf8_lossy(&header[..100])
            .trim_end_matches('\0')
            .to_string();
        let size_field = &header[124..136];
        let lossy = String::from_utf8_lossy(size_field);
        let octal = lossy.trim().trim_matches('\0');
        let size = match u64::from_str_radix(octal, 8) {
            Ok(size) => size,
            Err(_) if size_field.first() == Some(&0xFF) => {
                // GNU base-256 big-endian size for entries too large for octal.
                let mut value: u64 = 0;
                for &byte in &size_field[1..12] {
                    value = (value << 8) | u64::from(byte);
                }
                value
            }
            Err(_) => return Err("archive header size is invalid".into()),
        };
        let typeflag = header[156];
        expanded += size;
        if expanded > 1024 * 1024 * 1024 {
            return Err("archive expansion exceeded the installer limit".into());
        }
        if typeflag == b'0' && allowed.contains(&name.as_str()) {
            let mut remaining = size;
            let mut out = fs::File::create(destination)?;
            let mut chunk = vec![0_u8; IO_CHUNK.min(size as usize).max(1)];
            while remaining > 0 {
                let take = chunk.len().min(remaining as usize);
                decoder.read_exact(&mut chunk[..take])?;
                out.write_all(&chunk[..take])?;
                remaining -= take as u64;
            }
            out.flush()?;
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                fs::set_permissions(destination, fs::Permissions::from_mode(0o755))?;
            }
            return Ok(());
        }
        // Skip the member payload (padded to a 512-byte boundary).
        let mut remaining = size + (512 - (size % 512)) % 512;
        let mut chunk = vec![0_u8; 8192];
        while remaining > 0 {
            let take = chunk.len().min(remaining as usize);
            let read = decoder.read(&mut chunk[..take])?;
            if read == 0 {
                break;
            }
            remaining -= read as u64;
        }
    }
    Err("archive does not contain the expected executable".into())
}

fn existing_directory_chain(root: &Path, parts: &[&str]) -> Option<PathBuf> {
    let mut current = root.to_path_buf();
    for part in parts {
        current = current.join(part);
        let info = fs::symlink_metadata(&current).ok()?;
        if info.file_type().is_symlink() || !info.is_dir() {
            return None;
        }
    }
    Some(current)
}

fn safe_directory_chain(root: &Path, parts: &[&str]) -> Result<PathBuf, Failure> {
    let mut current = root.to_path_buf();
    for part in parts {
        current = current.join(part);
        if fs::symlink_metadata(&current)
            .map(|i| i.file_type().is_symlink())
            .unwrap_or(false)
        {
            return Err(
                format!("refusing symlinked state directory: {}", current.display()).into(),
            );
        }
        if let Err(error) = fs::create_dir(&current)
            && error.kind() != std::io::ErrorKind::AlreadyExists
        {
            return Err(error.into());
        }
        if !current.is_dir() {
            return Err(
                format!("state path is not a real directory: {}", current.display()).into(),
            );
        }
        fs::set_permissions(&current, fs::Permissions::from_mode(0o700))?;
    }
    Ok(current)
}

fn bundled_components() -> Result<Option<PathBuf>, Failure> {
    let Some(configured) = std::env::var_os("MCP_LAB_BUNDLED_COMPONENTS_DIR") else {
        return Ok(None);
    };
    let directory = PathBuf::from(configured);
    if !directory.is_absolute()
        || fs::symlink_metadata(&directory)
            .map(|i| i.file_type().is_symlink())
            .unwrap_or(true)
        || !directory.is_dir()
    {
        return Err("bundled components path must identify a real, absolute directory".into());
    }
    Ok(Some(directory))
}

fn project_components_root(project_root: &Path) -> Option<PathBuf> {
    existing_directory_chain(project_root, &[".state", "components"])
}

fn legacy_components_root() -> Option<PathBuf> {
    let state_root = default_state_dir();
    let info = fs::symlink_metadata(&state_root).ok()?;
    if info.file_type().is_symlink() || !info.is_dir() {
        return None;
    }
    existing_directory_chain(&state_root, &["components"])
}

fn default_state_dir() -> PathBuf {
    std::env::var_os("MCP_LAB_STATE_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")))
}

fn installed_binary(
    target: &Path,
    component_id: &str,
    version: &str,
    architecture: &str,
    artifact: &Value,
    verify_integrity: bool,
) -> Result<Option<PathBuf>, Failure> {
    if fs::symlink_metadata(target)
        .map(|i| i.file_type().is_symlink())
        .unwrap_or(false)
    {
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
    for path in [&binary_dir, &binary, &receipt] {
        if fs::symlink_metadata(path)
            .map(|i| i.file_type().is_symlink())
            .unwrap_or(false)
        {
            return Err(format!(
                "refusing symlink inside component installation: {}",
                target.display()
            )
            .into());
        }
    }
    if !binary_dir.is_dir() || !receipt.is_file() {
        return Ok(None);
    }
    let receipt_meta = fs::metadata(&receipt)?;
    if receipt_meta.len() > MAX_RECEIPT_BYTES {
        return Ok(None);
    }
    let data: Value = match fs::read(&receipt) {
        Ok(raw) => match serde_json::from_slice(&raw) {
            Ok(data) => data,
            Err(_) => return Ok(None),
        },
        Err(_) => return Ok(None),
    };
    let expected = json!({
        "schema_version": 2,
        "component_id": component_id,
        "version": version,
        "platform": architecture,
        "artifact_sha256": artifact["sha256"],
        "binary_path": format!("bin/{binary_name}"),
    });
    let Value::Object(map) = &data else {
        return Ok(None);
    };
    if !expected
        .as_object()
        .unwrap()
        .iter()
        .all(|(key, value)| map.get(key) == Some(value))
    {
        return Ok(None);
    }
    if !binary.is_file() {
        return Ok(None);
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if fs::metadata(&binary)?.permissions().mode() & 0o111 == 0 {
            return Ok(None);
        }
    }
    let binary_size = fs::metadata(&binary)?.len();
    if binary_size == 0 || binary_size > MAX_BINARY_BYTES {
        return Err(format!("installed binary has an invalid size: {}", binary.display()).into());
    }
    if map.get("binary_size_bytes").and_then(Value::as_u64) != Some(binary_size) {
        return Err(format!(
            "installed binary size does not match its receipt: {}",
            binary.display()
        )
        .into());
    }
    let expected_sha = map.get("binary_sha256").and_then(Value::as_str);
    let Some(expected_sha) = expected_sha.filter(|sha| sha256_valid(sha)) else {
        return Ok(None);
    };
    if verify_integrity && sha256_path(&binary)? != expected_sha {
        return Err(format!("installed binary SHA-256 mismatch: {}", binary.display()).into());
    }
    Ok(Some(binary))
}

fn find_installed(
    components_root: Option<&Path>,
    component_id: &str,
    version: &str,
    architecture: &str,
    artifact: &Value,
    verify_integrity: bool,
) -> Result<Option<PathBuf>, Failure> {
    let Some(root) = components_root else {
        return Ok(None);
    };
    let Some(target) = existing_directory_chain(root, &[component_id, version]) else {
        return Ok(None);
    };
    installed_binary(
        &target.join(architecture.replace('/', "_")),
        component_id,
        version,
        architecture,
        artifact,
        verify_integrity,
    )
}

/// Resolve an activated version only when SQLite and the trusted catalog agree.
fn active_version(root: &Path, component: &Value, architecture: &str) -> Result<String, Failure> {
    let database = default_state_dir().join("state.sqlite3");
    if !database.is_file()
        || fs::symlink_metadata(&database)
            .map(|i| i.file_type().is_symlink())
            .unwrap_or(true)
    {
        return Ok(component["version"].as_str().unwrap_or("").to_string());
    }
    let id = component["id"].as_str().unwrap_or("");
    let activation = get_component_activation(root, id)?;
    let Some(activation) = activation else {
        return Ok(component["version"].as_str().unwrap_or("").to_string());
    };
    let version = activation["active_version"]
        .as_str()
        .unwrap_or("")
        .to_string();
    let artifact = artifact_for(component, architecture, Some(&version))?;
    if activation["active_artifact_sha256"].as_str() != artifact["sha256"].as_str() {
        return Err("active component identity does not match the trusted version catalog".into());
    }
    Ok(version)
}

fn get_component_activation(root: &Path, component_id: &str) -> Result<Option<Value>, Failure> {
    let database = default_state_dir().join("state.sqlite3");
    if !database.is_file() {
        return Ok(None);
    }
    let connection = rusqlite::Connection::open(&database)?;
    connection.execute_batch(
        "CREATE TABLE IF NOT EXISTS component_activations (
            root_path TEXT NOT NULL,
            component_id TEXT NOT NULL,
            active_version TEXT,
            active_artifact_sha256 TEXT,
            previous_version TEXT,
            previous_artifact_sha256 TEXT,
            PRIMARY KEY (root_path, component_id)
        );",
    )?;
    let canonical = std::fs::canonicalize(root)?;
    let mut statement = connection.prepare(
        "SELECT active_version, active_artifact_sha256, previous_version, previous_artifact_sha256
         FROM component_activations WHERE root_path = ?1 AND component_id = ?2",
    )?;
    let row = statement.query_row(
        [canonical.display().to_string(), component_id.to_string()],
        |row| {
            Ok(json!({
                "active_version": row.get::<_, Option<String>>(0)?,
                "active_artifact_sha256": row.get::<_, Option<String>>(1)?,
                "previous_version": row.get::<_, Option<String>>(2)?,
                "previous_artifact_sha256": row.get::<_, Option<String>>(3)?,
            }))
        },
    );
    Ok(row.ok())
}

fn activate_component_version(
    root: &Path,
    component_id: &str,
    version: &str,
    artifact_sha256: &str,
    expected_active: Option<(String, String)>,
) -> Result<(), Failure> {
    let database = default_state_dir().join("state.sqlite3");
    let connection = rusqlite::Connection::open(&database)?;
    connection.execute_batch(
        "CREATE TABLE IF NOT EXISTS component_activations (
            root_path TEXT NOT NULL,
            component_id TEXT NOT NULL,
            active_version TEXT,
            active_artifact_sha256 TEXT,
            previous_version TEXT,
            previous_artifact_sha256 TEXT,
            PRIMARY KEY (root_path, component_id)
        );",
    )?;
    let canonical = std::fs::canonicalize(root)?.display().to_string();
    let prior = get_component_activation(root, component_id)?;
    let (previous_version, previous_sha) = match (&prior, expected_active) {
        (Some(prior), Some(expected)) => {
            if prior["active_version"].as_str() != Some(expected.0.as_str())
                || prior["active_artifact_sha256"].as_str() != Some(expected.1.as_str())
            {
                return Err("component activation state changed during activation".into());
            }
            (
                prior["active_version"].as_str().map(str::to_string),
                prior["active_artifact_sha256"].as_str().map(str::to_string),
            )
        }
        (None, None) => (None, None),
        _ => return Err("component activation state changed during activation".into()),
    };
    connection.execute(
        "INSERT INTO component_activations
            (root_path, component_id, active_version, active_artifact_sha256, previous_version, previous_artifact_sha256)
         VALUES (?1, ?2, ?3, ?4, ?5, ?6)
         ON CONFLICT(root_path, component_id) DO UPDATE SET
            active_version = excluded.active_version,
            active_artifact_sha256 = excluded.active_artifact_sha256,
            previous_version = excluded.previous_version,
            previous_artifact_sha256 = excluded.previous_artifact_sha256",
        rusqlite::params![
            canonical,
            component_id,
            version,
            artifact_sha256,
            previous_version,
            previous_sha
        ],
    )?;
    Ok(())
}

/// Full pinned-component inventory for a project root.
pub(super) fn component_inventory(project_root: &Path) -> Result<Payload, Failure> {
    let manifest = load_manifest(project_root)?;
    let architecture = linux_architecture()?;
    let root = project_root.to_path_buf();
    let bundled = bundled_components()?;
    let project_root_components = project_components_root(&root);
    let mut legacy_checked = false;
    let mut legacy: Option<PathBuf> = None;
    let mut inventory = Vec::new();
    let components = manifest["components"]
        .as_array()
        .ok_or("components must be an array")?;
    for component in components {
        let id = component["id"].as_str().ok_or("component id missing")?;
        safe_segment(id)?;
        let executable = !executable_names(id).is_empty();
        let active = if executable {
            active_version(&root, component, architecture)?
        } else {
            component["version"].as_str().unwrap_or("").to_string()
        };
        safe_segment(&active)?;
        let mut binary: Option<PathBuf> = None;
        if executable {
            let artifact = artifact_for(component, architecture, Some(&active))?;
            for location in [bundled.as_deref(), project_root_components.as_deref()] {
                if let Some(found) =
                    find_installed(location, id, &active, architecture, &artifact, true)?
                {
                    binary = Some(found);
                    break;
                }
            }
            if binary.is_none() {
                if !legacy_checked {
                    legacy = legacy_components_root();
                    legacy_checked = true;
                }
                if let Some(found) = find_installed(
                    legacy.as_deref(),
                    id,
                    &active,
                    architecture,
                    &artifact,
                    true,
                )? {
                    binary = Some(found);
                }
            }
        }
        inventory.push(json!({
            "id": id,
            "name": component["name"],
            "version": active,
            "candidate_version": component["version"],
            "integration": component["integration"],
            "status": component["status"],
            "qualification": component["verification"]["status"],
            "installed": binary.is_some(),
            "integrity_verified": binary.is_some(),
            "binary": binary.map(|b| b.display().to_string()),
            "installation_model": if id == "superpowers" { "agent-side" } else { "project-local" },
        }));
    }
    Payload::rows(inventory)
}

/// Install one verified candidate without activating or qualifying it.
pub(super) fn install_component(
    project_root: &Path,
    component_id: &str,
    version: Option<&str>,
) -> Result<PathBuf, Failure> {
    let manifest = load_manifest(project_root)?;
    let comp = component(&manifest, component_id)?;
    safe_segment(component_id)?;
    let selected = version.unwrap_or_else(|| comp["version"].as_str().unwrap_or(""));
    safe_segment(selected)?;
    let architecture = linux_architecture()?;
    let artifact = artifact_for(comp, architecture, Some(selected))?;
    let root = project_root.to_path_buf();

    for location in [
        bundled_components()?,
        project_components_root(&root),
        legacy_components_root(),
    ] {
        if let Some(found) = find_installed(
            location.as_deref(),
            component_id,
            selected,
            architecture,
            &artifact,
            true,
        )? {
            return Ok(found);
        }
    }

    let version_root =
        safe_directory_chain(&root, &[".state", "components", component_id, selected])?;
    let target = version_root.join(architecture.replace('/', "_"));
    // Installation lock: a single owner-only lock file per target directory.
    let lock_path = version_root.join(".install.lock");
    let _lock = fs::OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(false)
        .open(&lock_path)?;
    if let Some(existing) = installed_binary(
        &target,
        component_id,
        selected,
        architecture,
        &artifact,
        true,
    )? {
        return Ok(existing);
    }
    if target.exists() || fs::symlink_metadata(&target).is_ok() {
        return Err(format!(
            "installation path has no valid integrity receipt; refusing to overwrite: {}",
            target.display()
        )
        .into());
    }

    let stage = version_root.join(format!(".install-{}", std::process::id()));
    fs::create_dir(&stage)?;
    let result = (|| -> Result<(), Failure> {
        let archive_path = stage.join("artifact.tar.gz");
        download_verified(
            artifact["url"].as_str().ok_or("artifact URL missing")?,
            artifact["size_bytes"]
                .as_u64()
                .ok_or("artifact size missing")?,
            artifact["sha256"]
                .as_str()
                .ok_or("artifact sha256 missing")?,
            &archive_path,
        )?;
        let binary_dir = stage.join("bin");
        fs::create_dir(&binary_dir)?;
        fs::set_permissions(&binary_dir, fs::Permissions::from_mode(0o700))?;
        let binary_path = binary_dir.join(canonical_executable(component_id));
        extract_executable(&archive_path, &binary_path, executable_names(component_id))?;
        fs::remove_file(&archive_path)?;
        let binary_size = fs::metadata(&binary_path)?.len();
        let receipt = json!({
            "schema_version": 2,
            "component_id": component_id,
            "version": selected,
            "platform": architecture,
            "artifact_name": artifact["name"],
            "artifact_sha256": artifact["sha256"],
            "binary_path": format!("bin/{}", canonical_executable(component_id)),
            "binary_size_bytes": binary_size,
            "binary_sha256": sha256_path(&binary_path)?,
        });
        let receipt_path = stage.join("install.json");
        let mut output = fs::File::create(&receipt_path)?;
        serde_json::to_writer(&mut output, &receipt)?;
        output.write_all(b"\n")?;
        output.flush()?;
        fs::set_permissions(&receipt_path, fs::Permissions::from_mode(0o600))?;
        fs::rename(&stage, &target)?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_dir_all(&stage);
    }
    result?;
    let installed = installed_binary(
        &target,
        component_id,
        selected,
        architecture,
        &artifact,
        true,
    )?
    .ok_or("installed candidate failed its post-install receipt check")?;
    Ok(installed)
}

/// Verify one installed component and run its fixed, bounded version probe.
pub(super) fn component_health(
    project_root: &Path,
    component_id: &str,
    version: Option<&str>,
) -> Result<Value, Failure> {
    let manifest = load_manifest(project_root)?;
    let comp = component(&manifest, component_id)?;
    let architecture = linux_architecture()?;
    let active = if let Some(version) = version {
        version.to_string()
    } else {
        active_version(project_root, comp, architecture)?
    };
    let artifact = artifact_for(comp, architecture, Some(&active))?;
    // Locate the installed binary across bundled/project/legacy roots.
    let mut binary: Option<PathBuf> = None;
    for location in [
        bundled_components()?,
        project_components_root(project_root),
        legacy_components_root(),
    ] {
        if let Some(found) = find_installed(
            location.as_deref(),
            component_id,
            &active,
            architecture,
            &artifact,
            true,
        )? {
            binary = Some(found);
            break;
        }
    }
    let Some(binary) = binary else {
        return Ok(json!({
            "component": component_id,
            "expected_version": null,
            "status": "not_installed",
        }));
    };
    let Some(arguments) = health_arguments(component_id) else {
        return Err(format!("component has no supported health probe: {component_id}").into());
    };
    let mut command = Command::new(&binary);
    command.args(arguments).current_dir(project_root);
    command.env_clear();
    command.env("PATH", "/usr/bin:/bin");
    command.env("LANG", "C");
    command.env("LC_ALL", "C");
    let output = native_process::bounded(&mut command, &[], Duration::from_secs(15), 8192)
        .map_err(|error| -> Failure { format!("health probe failed: {error:?}").into() })?;
    let combined = format!("{}\n{}", output.stdout, output.stderr);
    if output.returncode == 0 && combined.contains(&active) {
        return Ok(json!({
            "component": component_id,
            "expected_version": active,
            "status": "healthy",
        }));
    }
    Ok(json!({
        "component": component_id,
        "expected_version": active,
        "status": "unhealthy",
        "reason": if output.returncode == 0 { "version_mismatch" } else { "nonzero_exit" },
    }))
}

/// Activate a catalogued version only after its fixed health probe succeeds.
pub(super) fn activate_component(
    project_root: &Path,
    component_id: &str,
    version: &str,
    confirm: bool,
) -> Result<Value, Failure> {
    if !confirm {
        return Err("component activation requires explicit confirmation".into());
    }
    let manifest = load_manifest(project_root)?;
    let comp = component(&manifest, component_id)?;
    let architecture = linux_architecture()?;
    let artifact = artifact_for(comp, architecture, Some(version))?;
    let prior = get_component_activation(project_root, component_id)?;
    let expected_active = prior.as_ref().map(|prior| {
        (
            prior["active_version"].as_str().unwrap_or("").to_string(),
            prior["active_artifact_sha256"]
                .as_str()
                .unwrap_or("")
                .to_string(),
        )
    });
    let evidence_binary = find_installed(
        project_components_root(project_root).as_deref(),
        component_id,
        version,
        architecture,
        &artifact,
        true,
    )?
    .or_else(|| {
        find_installed(
            legacy_components_root().as_deref(),
            component_id,
            version,
            architecture,
            &artifact,
            true,
        )
        .ok()
        .flatten()
    });
    match evidence_binary {
        None => return Err("component candidate is not installed from the trusted catalog".into()),
        Some(_) => {}
    }
    let health = component_health(project_root, component_id, Some(version))?;
    if health["status"] != "healthy" {
        return Err(format!(
            "component activation refused: health probe failed ({})",
            health["reason"]
                .as_str()
                .unwrap_or(&health["status"].to_string())
        )
        .into());
    }
    activate_component_version(
        project_root,
        component_id,
        version,
        artifact["sha256"].as_str().unwrap_or(""),
        expected_active,
    )?;
    Ok(health)
}

/// Restore the previous catalogued and healthy component version after confirmation.
pub(super) fn rollback_component(
    project_root: &Path,
    component_id: &str,
    confirm: bool,
) -> Result<Value, Failure> {
    if !confirm {
        return Err("component rollback requires explicit confirmation".into());
    }
    let activation = get_component_activation(project_root, component_id)?
        .ok_or("component has no previous activation to roll back to")?;
    let previous_version = activation["previous_version"]
        .as_str()
        .ok_or("component has no previous activation to roll back to")?
        .to_string();
    let manifest = load_manifest(project_root)?;
    let comp = component(&manifest, component_id)?;
    let architecture = linux_architecture()?;
    let previous_artifact = artifact_for(comp, architecture, Some(&previous_version))?;
    if activation["previous_artifact_sha256"].as_str() != previous_artifact["sha256"].as_str() {
        return Err(
            "previous component identity does not match the trusted version catalog".into(),
        );
    }
    let result = activate_component(project_root, component_id, &previous_version, true)?;
    if result["expected_version"].as_str() != Some(previous_version.as_str()) {
        return Err("component rollback identity changed during activation".into());
    }
    Ok(result)
}

/// Install the full developer profile and report the installed candidates.
pub(super) fn bootstrap(project_root: &Path) -> Result<Value, Failure> {
    let mut installed = Vec::new();
    for component_id in BOOTSTRAP_COMPONENTS {
        let binary = install_component(project_root, component_id, None)?;
        installed
            .push(json!({ "component": component_id, "binary": binary.display().to_string() }));
    }
    Ok(json!({ "profile": "developer", "installed": installed }))
}

/// Locate the installed binary for a component without running a probe.
pub(super) fn component_binary(
    project_root: &Path,
    component_id: &str,
) -> Result<PathBuf, Failure> {
    let manifest = load_manifest(project_root)?;
    let comp = component(&manifest, component_id)?;
    let architecture = linux_architecture()?;
    let active = active_version(project_root, comp, architecture)?;
    let artifact = artifact_for(comp, architecture, Some(&active))?;
    for location in [
        bundled_components()?,
        project_components_root(project_root),
        legacy_components_root(),
    ] {
        if let Some(found) = find_installed(
            location.as_deref(),
            component_id,
            &active,
            architecture,
            &artifact,
            false,
        )? {
            return Ok(found);
        }
    }
    Err(format!("component {component_id} is not installed").into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn safe_directory_chain_preserves_existing_directory_and_private_mode() -> Result<(), Failure> {
        let root = tempfile::tempdir()?;
        let existing = root.path().join("existing");
        fs::create_dir(&existing)?;
        fs::set_permissions(&existing, fs::Permissions::from_mode(0o755))?;
        let sentinel = existing.join("keep");
        fs::write(&sentinel, b"existing content")?;

        let nested = safe_directory_chain(root.path(), &["existing", "nested"])?;
        assert_eq!(nested, existing.join("nested"));
        for path in [&existing, &nested] {
            assert_eq!(fs::metadata(path)?.permissions().mode() & 0o777, 0o700);
        }
        assert_eq!(fs::read(sentinel)?, b"existing content");
        Ok(())
    }

    #[test]
    fn safe_directory_chain_refuses_symlink_without_touching_target() -> Result<(), Failure> {
        let root = tempfile::tempdir()?;
        let target = tempfile::tempdir()?;
        let sentinel = target.path().join("untouched");
        fs::write(&sentinel, b"outside")?;
        fs::set_permissions(target.path(), fs::Permissions::from_mode(0o755))?;
        std::os::unix::fs::symlink(target.path(), root.path().join("link"))?;

        let error = safe_directory_chain(root.path(), &["link", "child"]).unwrap_err();
        assert!(
            error
                .to_string()
                .starts_with("refusing symlinked state directory:")
        );
        assert!(!target.path().join("child").exists());
        assert_eq!(
            fs::metadata(target.path())?.permissions().mode() & 0o777,
            0o755
        );
        assert_eq!(fs::read(sentinel)?, b"outside");
        Ok(())
    }

    #[test]
    fn safe_directory_chain_propagates_create_error_other_than_already_exists()
    -> Result<(), Failure> {
        let root = tempfile::tempdir()?;
        let error =
            safe_directory_chain(&root.path().join("missing-root"), &["child"]).unwrap_err();
        assert_eq!(
            error
                .downcast_ref::<std::io::Error>()
                .map(std::io::Error::kind),
            Some(std::io::ErrorKind::NotFound)
        );
        assert!(!root.path().join("missing-root").exists());
        Ok(())
    }
}
