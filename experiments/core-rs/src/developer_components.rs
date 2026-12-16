//! Faithful port of Python `mcp_lab.artifacts.component_snapshot` plus the
//! `developer_components` MCP tool from `mcp_lab.server`. Mirrors manifest
//! load/validation, per-component integrity aggregation and the inventory
//! projection without introducing a second registry or runtime state.
use std::{
    collections::HashSet,
    env,
    fs::{self, File},
    io::Read,
    path::{Path, PathBuf},
    sync::LazyLock,
};

use rusqlite::{Connection, OptionalExtension};
use serde_json::{Map, Value, json};
use sha1::{Digest, Sha1};
use sha2::Sha256;

use crate::{Failure, Payload, fixture::Fixture};

const INTEGRITY_VERIFIED: &str = "verified";
const INTEGRITY_MISMATCH: &str = "mismatch";
const INTEGRITY_UNAVAILABLE: &str = "unavailable";
static SHA256: std::sync::LazyLock<regex_lite::Regex> = std::sync::LazyLock::new(|| {
    regex_lite::Regex::new(r"^[0-9a-f]{64}$").expect("valid SHA-256 pattern")
});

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

fn component<'a>(manifest: &'a Value, component_id: &str) -> Result<&'a Value, Failure> {
    if component_id == "superpowers" {
        return Err(
            "Superpowers is agent-side; install it through the selected agent harness".into(),
        );
    }
    manifest["components"]
        .as_array()
        .and_then(|items| {
            items
                .iter()
                .find(|item| item["id"].as_str() == Some(component_id))
        })
        .ok_or_else(|| format!("unsupported Developer Ecosystem component: {component_id}").into())
}

fn trusted_component_artifacts<'a>(
    component: &'a Value,
    version: &str,
) -> Option<&'a Map<String, Value>> {
    let catalog = component.get("version_catalog")?;
    if let Some(catalog) = catalog.as_object() {
        return catalog.get(version).and_then(Value::as_object);
    }
    if version == component["version"].as_str().unwrap_or_default() {
        component.get("artifacts").and_then(Value::as_object)
    } else {
        None
    }
}

fn artifact_for(
    component: &Value,
    architecture: &str,
    version: Option<&str>,
) -> Result<Value, Failure> {
    let selected_version =
        version.unwrap_or_else(|| component["version"].as_str().unwrap_or_default());
    let artifacts: Option<&Map<String, Value>> =
        if selected_version == component["version"].as_str().unwrap_or_default() {
            component.get("artifacts").and_then(Value::as_object)
        } else {
            trusted_component_artifacts(component, selected_version)
        };
    let artifact = artifacts.and_then(|map| map.get(architecture));
    let Some(artifact) = artifact.and_then(Value::as_object) else {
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
    Ok(Value::Object(artifact.clone()))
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

fn canonical_workspace_path(path: &Path) -> Result<PathBuf, Failure> {
    if !path.is_absolute() {
        return Err("workspace path must be absolute".into());
    }
    let canonical = fs::canonicalize(path)
        .map_err(|_| "workspace path must exist and resolve safely".to_string())?;
    if !canonical.is_dir() {
        return Err("workspace path must be an existing directory".into());
    }
    if canonical == Path::new("/") {
        return Err("filesystem root cannot be registered as a workspace".into());
    }
    Ok(canonical)
}

/// Mirror Python `mcp_lab.state.get_component_activation` for one component.
fn component_activation(
    root: &Path,
    component_id: &str,
) -> Result<Option<(String, String)>, Failure> {
    let canonical = canonical_workspace_path(root)?;
    let state_dir = default_state_dir()?;
    let database = state_dir.join("state.sqlite3");
    if !database.is_file() {
        return Ok(None);
    }
    let connection = Connection::open(database)?;
    let row = connection.query_row(
        "SELECT active_version, active_artifact_sha256 FROM component_activations \
         WHERE root_path = ?1 AND component_id = ?2",
        rusqlite::params![canonical.to_string_lossy(), component_id],
        |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)),
    );
    Ok(row.optional()?)
}

fn active_version(root: &Path, component: &Value, architecture: &str) -> Result<String, Failure> {
    let id = component["id"].as_str().unwrap_or_default();
    let pinned = component["version"]
        .as_str()
        .unwrap_or_default()
        .to_string();
    let Some((version, sha)) = component_activation(root, id)? else {
        return Ok(pinned);
    };
    let artifact = artifact_for(component, architecture, Some(&version))?;
    if artifact["sha256"].as_str().unwrap_or_default() != sha {
        return Err("active component identity does not match the trusted version catalog".into());
    }
    Ok(version)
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

fn legacy_components_root() -> Result<Option<PathBuf>, Failure> {
    let state_root = default_state_dir()?;
    match fs::symlink_metadata(&state_root) {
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
            existing_directory_chain(&state_root, &["components"])
        }
    }
}

fn sha256_file(path: &Path) -> Result<String, Failure> {
    let mut file = File::open(path)?;
    let mut digest = Sha256::new();
    let mut buffer = vec![0u8; 1024 * 1024];
    loop {
        let read = file.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        digest.update(&buffer[..read]);
    }
    Ok(lower_hex(&digest.finalize()))
}

fn lower_hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn git_blob_sha(data: &[u8]) -> String {
    let mut digest = Sha1::new();
    digest.update(format!("blob {}\0", data.len()).as_bytes());
    digest.update(data);
    lower_hex(&digest.finalize())
}

fn verified_binary_sha256(path: &Path) -> Result<String, Failure> {
    let info = fs::symlink_metadata(path)?;
    if !info.is_file() {
        return Err(format!("installed binary is not a regular file: {}", path.display()).into());
    }
    sha256_file(path)
}

fn verified_skill_blob_sha(path: &Path) -> Result<String, Failure> {
    let info = fs::symlink_metadata(path)?;
    if !info.is_file() {
        return Err(format!("vendored skill is not a regular file: {}", path.display()).into());
    }
    let mut file = File::open(path)?;
    let mut data = Vec::new();
    file.read_to_end(&mut data)?;
    Ok(git_blob_sha(&data))
}

fn superpowers_integrity(component: &Value) -> Value {
    let skills = component.get("skills").and_then(Value::as_array);
    let Some(skills) = skills.filter(|skills| !skills.is_empty()) else {
        return json!({"state": INTEGRITY_UNAVAILABLE, "component": "superpowers",
                      "reason": "no pinned skills in the manifest"});
    };
    // The spike ships no vendored Superpowers bundle; mirror Python's
    // package-relative resolution, which fails closed on a missing skill.
    let package_dir = env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| PathBuf::from("."));
    for skill in skills {
        let Some(skill_id) = skill["id"].as_str() else {
            continue;
        };
        let path = package_dir.join(skill["path"].as_str().unwrap_or_default());
        if !path.is_file() {
            return json!({"state": INTEGRITY_UNAVAILABLE, "component": "superpowers",
                          "reason": format!("missing vendored skill: {skill_id}")});
        }
        if verified_skill_blob_sha(&path).ok().as_deref() != skill["blob_sha"].as_str() {
            return json!({"state": INTEGRITY_MISMATCH, "component": "superpowers",
                          "reason": format!("vendored skill blob SHA mismatch: {skill_id}")});
        }
    }
    json!({"state": INTEGRITY_VERIFIED, "component": "superpowers",
           "version": component.get("version"), "commit": component.get("commit"),
           "skills": skills.len()})
}

fn installed_binary(
    target: &Path,
    component_id: &str,
    version: &str,
    architecture: &str,
    artifact: &Value,
) -> Result<Option<(PathBuf, Value)>, Failure> {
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
    let Ok(data) = fs::read_to_string(&receipt) else {
        return Ok(None);
    };
    let Ok(data) = serde_json::from_str::<Value>(&data) else {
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
    if !binary.is_file() {
        return Ok(None);
    }
    let binary_size = fs::metadata(&binary)?.len();
    if binary_size == 0 {
        return Err(format!("installed binary has an invalid size: {}", binary.display()).into());
    }
    if data.get("binary_size_bytes").and_then(Value::as_u64) != Some(binary_size) {
        return Err(format!(
            "installed binary size does not match its receipt: {}",
            binary.display()
        )
        .into());
    }
    let expected_sha = data.get("binary_sha256").and_then(Value::as_str);
    let Some(expected_sha) = expected_sha.filter(|sha| sha256_pattern().is_match(sha)) else {
        return Ok(None);
    };
    if verified_binary_sha256(&binary)? != expected_sha {
        return Err(format!("installed binary SHA-256 mismatch: {}", binary.display()).into());
    }
    Ok(Some((binary, Value::Object(data.clone()))))
}

fn find_installed(
    components_root: Option<&Path>,
    component_id: &str,
    version: &str,
    architecture: &str,
    artifact: &Value,
) -> Result<Option<(PathBuf, Value)>, Failure> {
    let Some(components_root) = components_root else {
        return Ok(None);
    };
    let Some(target) = existing_directory_chain(components_root, &[component_id, version])? else {
        return Ok(None);
    };
    let arch_dir = target.join(architecture.replace('/', "_"));
    installed_binary(&arch_dir, component_id, version, architecture, artifact)
}

fn component_integrity_from_manifest(
    root_input: &Path,
    component_id: &str,
    manifest: &Value,
) -> Value {
    if safe_segment(component_id).is_err() {
        return json!({"state": INTEGRITY_UNAVAILABLE, "component": component_id,
                      "reason": "component identity or version is not a safe path segment"});
    }
    if component_id == "superpowers" {
        let component = manifest["components"].as_array().and_then(|items| {
            items
                .iter()
                .find(|item| item["id"].as_str() == Some("superpowers"))
        });
        return match component {
            Some(component) => superpowers_integrity(component),
            None => json!({"state": INTEGRITY_UNAVAILABLE, "component": "superpowers",
                           "reason": "unsupported Developer Ecosystem component: superpowers"}),
        };
    }
    let component = match component(manifest, component_id) {
        Ok(component) => component,
        Err(error) => {
            return json!({"state": INTEGRITY_UNAVAILABLE, "component": component_id,
                          "reason": error.to_string()});
        }
    };
    let root = match project_root(root_input) {
        Ok(root) => root,
        Err(error) => {
            return json!({"state": INTEGRITY_UNAVAILABLE, "component": component_id,
                          "reason": error.to_string()});
        }
    };
    let architecture = match linux_architecture(None, None) {
        Ok(architecture) => architecture,
        Err(error) => {
            return json!({"state": INTEGRITY_UNAVAILABLE, "component": component_id,
                          "reason": error.to_string()});
        }
    };
    let version = match active_version(&root, component, &architecture) {
        Ok(version) => version,
        Err(error) => {
            return json!({"state": INTEGRITY_UNAVAILABLE, "component": component_id,
                          "reason": error.to_string()});
        }
    };
    if safe_segment(&version).is_err() {
        return json!({"state": INTEGRITY_UNAVAILABLE, "component": component_id,
                      "reason": "component identity or version is not a safe path segment"});
    }
    let artifact = match artifact_for(component, &architecture, Some(&version)) {
        Ok(artifact) => artifact,
        Err(error) => {
            return json!({"state": INTEGRITY_UNAVAILABLE, "component": component_id,
                          "reason": error.to_string()});
        }
    };
    let locations = [
        bundled_components().ok().flatten(),
        project_components_root(&root).ok().flatten(),
        legacy_components_root().ok().flatten(),
    ];
    for location in locations.iter().flatten() {
        let version_dir = location.join(component_id).join(&version);
        if !version_dir.is_dir() || version_dir.is_symlink() {
            continue;
        }
        let binary_path = version_dir
            .join(architecture.replace('/', "_"))
            .join("bin")
            .join(canonical_executable(component_id));
        if !binary_path.is_file() {
            return json!({"state": INTEGRITY_UNAVAILABLE, "component": component_id,
                          "reason": "installed binary file is missing"});
        }
        match find_installed(
            Some(location),
            component_id,
            &version,
            &architecture,
            &artifact,
        ) {
            Ok(None) => {
                return json!({"state": INTEGRITY_MISMATCH, "component": component_id,
                              "reason": "installation does not match the pinned receipt"});
            }
            Ok(Some((binary, receipt))) => {
                let actual = verified_binary_sha256(&binary).unwrap_or_default();
                if actual != receipt["binary_sha256"].as_str().unwrap_or_default() {
                    return json!({"state": INTEGRITY_MISMATCH, "component": component_id,
                                  "reason": "installed binary SHA-256 mismatch"});
                }
                return json!({"state": INTEGRITY_VERIFIED, "component": component_id,
                              "version": version, "binary_sha256": actual});
            }
            Err(error) => {
                return json!({"state": INTEGRITY_MISMATCH, "component": component_id,
                              "reason": error.to_string()});
            }
        }
    }
    json!({"state": INTEGRITY_UNAVAILABLE, "component": component_id,
           "reason": "no installed binary for the pinned version and architecture"})
}

fn current_project_root() -> PathBuf {
    env::var_os("MCP_LAB_ROOT")
        .map(PathBuf::from)
        .unwrap_or_else(|| env::current_dir().unwrap_or_else(|_| PathBuf::from(".")))
}

fn aggregate_integrity(manifest: &Value) -> Value {
    let mut states = Map::new();
    if let Some(components) = manifest["components"].as_array() {
        for component in components {
            let Some(component_id) = component["id"].as_str() else {
                continue;
            };
            states.insert(
                component_id.to_string(),
                component_integrity_from_manifest(&current_project_root(), component_id, manifest),
            );
        }
    }
    let values: Vec<&str> = states
        .values()
        .filter_map(|item| item["state"].as_str())
        .collect();
    let status = if values.contains(&INTEGRITY_MISMATCH) {
        "failed"
    } else if !values.is_empty() && values.iter().all(|value| *value == INTEGRITY_VERIFIED) {
        "verified"
    } else {
        "partial"
    };
    json!({"components": states, "status": status})
}

fn inventory(manifest: &Value) -> Vec<Value> {
    let root = project_root(&current_project_root()).unwrap_or_else(|_| current_project_root());
    let architecture = linux_architecture(None, None).unwrap_or_else(|_| "linux/amd64".to_string());
    let bundled = bundled_components().ok().flatten();
    let project_components = project_components_root(&root).ok().flatten();
    let mut legacy = legacy_components_root().ok().flatten();
    let mut legacy_checked = false;
    let mut rows = Vec::new();
    if let Some(components) = manifest["components"].as_array() {
        for component in components {
            let Some(component_id) = component["id"].as_str() else {
                continue;
            };
            let active_version = if executables(component_id) {
                active_version(&root, component, &architecture).unwrap_or_else(|_| {
                    component["version"]
                        .as_str()
                        .unwrap_or_default()
                        .to_string()
                })
            } else {
                component["version"]
                    .as_str()
                    .unwrap_or_default()
                    .to_string()
            };
            let mut binary: Option<PathBuf> = None;
            if executables(component_id)
                && let Ok(artifact) = artifact_for(component, &architecture, Some(&active_version))
            {
                for location in [bundled.clone(), project_components.clone()]
                    .iter()
                    .flatten()
                {
                    if let Ok(Some(installed)) = find_installed(
                        Some(location),
                        component_id,
                        &active_version,
                        &architecture,
                        &artifact,
                    ) {
                        binary = Some(installed.0);
                        break;
                    }
                }
                if binary.is_none() {
                    if !legacy_checked {
                        legacy = legacy_components_root().ok().flatten();
                        legacy_checked = true;
                    }
                    if let Ok(Some(installed)) = find_installed(
                        legacy.as_deref(),
                        component_id,
                        &active_version,
                        &architecture,
                        &artifact,
                    ) {
                        binary = Some(installed.0);
                    }
                }
            }
            rows.push(json!({
                "id": component_id,
                "name": component["name"],
                "version": active_version,
                "candidate_version": component["version"],
                "integration": component["integration"],
                "status": component["status"],
                "qualification": component["verification"]["status"],
                "installed": binary.is_some(),
                "integrity_verified": binary.is_some(),
                "binary": binary.as_ref().map(|path| path.to_string_lossy().into_owned()),
                "installation_model": if component_id == "superpowers" { "agent-side" } else { "project-local" },
            }));
        }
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
    let data =
        fs::read_to_string(&path).map_err(|_| format!("cannot read component manifest: {name}"))?;
    let manifest: Value = serde_json::from_str(&data)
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

/// Python `developer_components`: inventory plus real per-component integrity.
pub(super) fn developer_components(_fixture: &Fixture<'_>) -> Result<Payload, Failure> {
    let manifest = load_manifest()?;
    let integrity = aggregate_integrity(&manifest);
    let mut result = Vec::new();
    for item in inventory(&manifest) {
        let state = integrity["components"][item["id"].as_str().unwrap_or_default()]["state"]
            .as_str()
            .unwrap_or(INTEGRITY_UNAVAILABLE)
            .to_string();
        let mut row = item.as_object().unwrap().clone();
        row.remove("integrity_verified");
        row.insert("integrity".into(), json!(state));
        row.insert(
            "integrity_verified".into(),
            json!(state == INTEGRITY_VERIFIED),
        );
        result.push(Value::Object(row));
    }
    Payload::rows(result)
}
