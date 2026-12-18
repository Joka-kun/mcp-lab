//! Standalone Compose deployment lifecycle (port of `src/mcp_lab/deploy.py`).
//!
//! One Compose project (``compose.yaml`` plus the optional
//! ``deploy/compose.minipc.yaml`` override) runs the whole product: the ``mcp``
//! Core service and the ``broker`` sidecar from the same immutable image. Every
//! host interaction here is a fixed-argv ``docker compose`` invocation supervised
//! by the shared bounded process runner; no shell command strings are accepted.
use std::{
    env,
    io::{self, Write},
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    process::Command,
    thread,
    time::{Duration, Instant},
};

use rustix::{
    fs::{Mode, chmod, chown},
    process::{Gid, RawGid, RawUid, Uid},
};

use crate::native_process::{self, Output};

pub const BUILD_TIMEOUT: Duration = Duration::from_secs(3600);
pub const OUTPUT_LIMIT: usize = 1 << 20;

/// A deployment step failed; the message is operator-actionable.
#[derive(Debug)]
pub struct DeployError(pub String);

impl std::fmt::Display for DeployError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for DeployError {}

/// Injected process boundary so argument construction is unit-testable without
/// touching Docker. The real runner is [`RealRunner`]; tests record argv.
pub trait Runner {
    fn run(
        &self,
        root: &Path,
        argv: &[String],
        timeout: Duration,
        check: bool,
    ) -> Result<Output, DeployError>;
}
pub struct RealRunner;
impl Runner for RealRunner {
    fn run(
        &self,
        root: &Path,
        argv: &[String],
        timeout: Duration,
        check: bool,
    ) -> Result<Output, DeployError> {
        let mut command = Command::new(&argv[0]);
        command.args(&argv[1..]).current_dir(root);
        let output = native_process::bounded(&mut command, &[], timeout, OUTPUT_LIMIT)
            .map_err(|error| DeployError(format!("runner error: {error:?}")))?;
        if check && output.returncode != 0 {
            let detail = if output.stderr.is_empty() {
                output.stdout
            } else {
                output.stderr
            };
            let detail = detail.trim();
            let chars: Vec<char> = detail.chars().collect();
            let start = chars.len().saturating_sub(1500);
            let tail: String = chars[start..].iter().collect();
            let head: String = argv.iter().take(5).cloned().collect::<Vec<_>>().join(" ");
            return Err(DeployError(format!(
                "`{head}` failed ({}): {tail}",
                output.returncode
            )));
        }
        Ok(output)
    }
}

/// Fixed-argv update invocation: ``bash <script> --confirm [flags]``.
pub fn update_argv(
    script: &Path,
    include_broker: bool,
    expected_head: Option<&str>,
) -> Vec<String> {
    let mut argv = vec![
        "bash".to_string(),
        script.to_string_lossy().into_owned(),
        "--confirm".to_string(),
    ];
    if include_broker {
        argv.push("--include-broker".to_string());
    }
    if let Some(head) = expected_head {
        argv.push("--expected-head".to_string());
        argv.push(head.to_string());
    }
    argv
}

fn which(name: &str) -> Option<PathBuf> {
    let path = env::var_os("PATH")?;
    env::split_paths(&path)
        .map(|dir| dir.join(name))
        .find(|candidate| candidate.is_file())
}

pub fn require_docker(runner: &dyn Runner, root: &Path) -> Result<(), DeployError> {
    if which("docker").is_none() {
        return Err(DeployError(
            "Docker Engine is not installed or not on PATH. Install Docker (https://docs.docker.com/engine/install/) and re-run ./mcp-lab install."
                .into(),
        ));
    }
    let server = vec![
        "docker".to_string(),
        "info".into(),
        "--format".into(),
        "{{.ServerVersion}}".into(),
    ];
    let info = runner.run(root, &server, Duration::from_secs(30), false)?;
    if info.returncode != 0 {
        return Err(DeployError(
            "Docker daemon is not reachable. Start Docker (for example `sudo systemctl start docker` or Docker Desktop) and re-run ./mcp-lab install."
                .into(),
        ));
    }
    let plugin = vec!["docker".to_string(), "compose".into(), "version".into()];
    let version = runner.run(root, &plugin, Duration::from_secs(30), false)?;
    if version.returncode != 0 {
        return Err(DeployError(
            "Docker Compose plugin is missing. Install docker-compose-plugin and re-run ./mcp-lab install."
                .into(),
        ));
    }
    Ok(())
}

pub fn update(
    runner: &dyn Runner,
    root: &Path,
    include_broker: bool,
    expected_head: Option<&str>,
) -> Result<(), DeployError> {
    require_docker(runner, root)?;
    let script = root.join("scripts").join("compose-update.sh");
    if !script.is_file() {
        return Err(DeployError(
            "scripts/compose-update.sh is missing from the checkout".into(),
        ));
    }
    let argv = update_argv(&script, include_broker, expected_head);
    let result = runner.run(root, &argv, BUILD_TIMEOUT, false)?;
    let mut stdout = io::stdout().lock();
    stdout
        .write_all(result.stdout.as_bytes())
        .map_err(|e| DeployError(format!("could not write update output: {e}")))?;
    if !result.stderr.is_empty() {
        io::stderr()
            .lock()
            .write_all(result.stderr.as_bytes())
            .map_err(|e| DeployError(format!("could not write update stderr: {e}")))?;
    }
    if result.returncode != 0 {
        return Err(DeployError(format!(
            "update failed ({}); compose-update.sh retains a rollback image and state snapshot",
            result.returncode
        )));
    }
    Ok(())
}

pub fn update_default(
    root: &Path,
    include_broker: bool,
    expected_head: Option<&str>,
) -> Result<(), DeployError> {
    update(&RealRunner, root, include_broker, expected_head)
}

pub const DEFAULT_STATE_ROOT: &str = "/var/lib/mcp-lab/.state";
const CONTAINER_UID: RawUid = 65532;
const CONTAINER_GID: RawGid = 65532;
pub const READY_TIMEOUT: Duration = Duration::from_secs(240);
const READY_POLL: Duration = Duration::from_secs(3);

/// Fixed-argv Compose invocation: ``docker compose --project-directory <root> <args...>``.
fn compose(
    runner: &dyn Runner,
    root: &Path,
    args: &[&str],
    timeout: Duration,
    check: bool,
) -> Result<Output, DeployError> {
    let mut argv = vec![
        "docker".to_string(),
        "compose".to_string(),
        "--project-directory".to_string(),
        root.to_string_lossy().into_owned(),
    ];
    argv.extend(args.iter().map(|s| (*s).to_string()));
    runner.run(root, &argv, timeout, check)
}

/// Warn when the host is not a qualified platform (Linux x86_64/aarch64).
fn check_platform() {
    let system = std::env::consts::OS;
    let machine = std::env::consts::ARCH.to_lowercase();
    if system != "linux" {
        eprintln!(
            "mcp-lab: warning: {system}/{machine} is not a qualified platform \
(Linux x86_64/aarch64); continuing under Docker Desktop"
        );
    } else if !matches!(machine.as_str(), "x86_64" | "amd64" | "aarch64" | "arm64") {
        eprintln!("mcp-lab: warning: architecture {machine} is not qualified (x86_64/aarch64)");
    }
}

/// Parse the checkout ``.env`` into key/value pairs, stripping quotes and comments.
fn read_env(root: &Path) -> std::collections::HashMap<String, String> {
    let mut values = std::collections::HashMap::new();
    let env_file = root.join(".env");
    let Ok(text) = std::fs::read_to_string(&env_file) else {
        return values;
    };
    for line in text.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') || !line.contains('=') {
            continue;
        }
        let (key, value) = line.split_once('=').unwrap();
        let mut value = value.trim().to_string();
        if value.len() >= 2 {
            let bytes = value.as_bytes();
            if bytes[0] == bytes[value.len() - 1] && (bytes[0] == b'\'' || bytes[0] == b'"') {
                value = value[1..value.len() - 1].to_string();
            }
        }
        values.insert(key.trim().to_string(), value);
    }
    values
}

/// Create ``.env`` from the template and upsert the detected host values atomically.
fn write_env_values(
    root: &Path,
    updates: &std::collections::HashMap<String, String>,
) -> Result<(), DeployError> {
    let env_file = root.join(".env");
    let example = root.join(".env.example");
    if !env_file.exists() {
        if !example.is_file() {
            return Err(DeployError(
                ".env.example is missing from the checkout; restore it and re-run install".into(),
            ));
        }
        std::fs::copy(&example, &env_file)
            .map_err(|e| DeployError(format!("could not copy .env.example: {e}")))?;
    }
    let text = std::fs::read_to_string(&env_file)
        .map_err(|e| DeployError(format!("could not read .env: {e}")))?;
    let mut lines: Vec<String> = text.lines().map(String::from).collect();
    let mut seen = std::collections::HashSet::new();
    for line in lines.iter_mut() {
        let stripped = line.trim();
        if stripped.is_empty() || stripped.starts_with('#') || !stripped.contains('=') {
            continue;
        }
        let key = stripped.split('=').next().unwrap().trim().to_string();
        if let Some(value) = updates.get(&key) {
            *line = format!("{key}={value}");
            seen.insert(key);
        }
    }
    for (key, value) in updates {
        if !seen.contains(key) {
            lines.push(format!("{key}={value}"));
        }
    }
    let mut content = lines.join("\n");
    content.push('\n');
    let temporary = env_file.with_file_name(format!(".env.tmp.{}", std::process::id()));
    let result = (|| -> Result<(), std::io::Error> {
        std::fs::write(&temporary, &content)?;
        let mode = if env_file.exists() {
            std::fs::metadata(&env_file)?.permissions().mode()
        } else {
            0o600
        };
        chmod(&temporary, Mode::from_bits_truncate(mode))?;
        std::fs::rename(&temporary, &env_file)?;
        Ok(())
    })();
    let _ = std::fs::remove_file(&temporary);
    result.map_err(|e| DeployError(format!("could not write .env: {e}")))
}

/// Return ``(socket path, socket group GID)`` for the host Docker daemon.
fn detect_docker_identity(runner: &dyn Runner, root: &Path) -> (String, String) {
    let socket_path = match env::var("DOCKER_HOST")
        .unwrap_or_default()
        .strip_prefix("unix://")
    {
        Some(rest) => rest.to_string(),
        None => "/var/run/docker.sock".to_string(),
    };
    let mut gid = "0".to_string();
    match rustix::fs::stat(&socket_path) {
        Ok(stat) => gid = stat.st_gid.to_string(),
        Err(_) => {
            if let Some(getent) = which("getent")
                && let Ok(result) = runner.run(
                    root,
                    &[
                        getent.to_string_lossy().into_owned(),
                        "group".to_string(),
                        "docker".to_string(),
                    ],
                    Duration::from_secs(10),
                    false,
                )
                && result.returncode == 0
            {
                let trimmed = result.stdout.trim();
                if !trimmed.is_empty() {
                    gid = trimmed.rsplit(':').next().unwrap_or("0").to_string();
                }
            }
        }
    }
    (socket_path, gid)
}

/// The full Git commit SHA of the checkout, or ``unknown`` when Git is unavailable.
fn git_sha(runner: &dyn Runner, root: &Path) -> String {
    let argv = vec![
        "git".to_string(),
        "rev-parse".to_string(),
        "HEAD".to_string(),
    ];
    match runner.run(root, &argv, Duration::from_secs(30), false) {
        Ok(result) if result.returncode == 0 => result.stdout.trim().to_string(),
        _ => "unknown".to_string(),
    }
}

/// True when sudo can run without a password or terminal.
fn sudo_usable(runner: &dyn Runner, root: &Path, sudo: &str) -> bool {
    let argv = vec![sudo.to_string(), "-n".to_string(), "true".to_string()];
    runner
        .run(root, &argv, Duration::from_secs(30), false)
        .map(|r| r.returncode == 0)
        .unwrap_or(false)
}

/// Create the host state root; return ``(path, the GID the Broker joins)``.
fn ensure_state_root(runner: &dyn Runner, root: &Path) -> Result<(PathBuf, String), DeployError> {
    let state_root = PathBuf::from(
        read_env(root)
            .get("MCP_LAB_STATE_ROOT")
            .map(String::as_str)
            .unwrap_or(DEFAULT_STATE_ROOT),
    );
    if !state_root.is_absolute() {
        return Err(DeployError(
            "MCP_LAB_STATE_ROOT must be an absolute path".into(),
        ));
    }
    if !state_root.exists() {
        let sudo = which("sudo");
        match std::fs::create_dir_all(&state_root) {
            Ok(()) => {}
            Err(_) => {
                let sudo = sudo.ok_or_else(|| no_sudo_error(&state_root))?;
                if !sudo_usable(runner, root, &sudo.to_string_lossy()) {
                    return Err(no_sudo_error(&state_root));
                }
                let argv = vec![
                    sudo.to_string_lossy().into_owned(),
                    "mkdir".to_string(),
                    "-p".to_string(),
                    state_root.to_string_lossy().into_owned(),
                ];
                runner.run(root, &argv, Duration::from_secs(60), true)?;
            }
        }
    }
    let gid;
    if chown(
        &state_root,
        Some(Uid::from_raw(CONTAINER_UID)),
        Some(Gid::from_raw(CONTAINER_GID)),
    )
    .is_ok()
        && chmod(&state_root, Mode::from_bits_truncate(0o2710)).is_ok()
    {
        gid = CONTAINER_GID.to_string();
    } else if let Some(sudo) = which("sudo")
        && sudo_usable(runner, root, &sudo.to_string_lossy())
    {
        let sudo = sudo.to_string_lossy().into_owned();
        runner.run(
            root,
            &[
                sudo.clone(),
                "chown".to_string(),
                format!("{CONTAINER_UID}:{CONTAINER_GID}"),
                state_root.to_string_lossy().into_owned(),
            ],
            Duration::from_secs(60),
            true,
        )?;
        runner.run(
            root,
            &[
                sudo,
                "chmod".to_string(),
                "2710".to_string(),
                state_root.to_string_lossy().into_owned(),
            ],
            Duration::from_secs(60),
            true,
        )?;
        gid = CONTAINER_GID.to_string();
    } else {
        let stat = rustix::fs::stat(&state_root)
            .map_err(|e| DeployError(format!("cannot stat {}: {e}", state_root.display())))?;
        gid = stat.st_gid.to_string();
        chmod(&state_root, Mode::from_bits_truncate(0o2770))
            .map_err(|e| DeployError(format!("cannot chmod {}: {e}", state_root.display())))?;
    }
    let projects = state_root.join("projects");
    match std::fs::create_dir_all(&projects) {
        Ok(()) => {
            let _ = chmod(&projects, Mode::from_bits_truncate(0o2770));
        }
        Err(_) => {
            let sudo = which("sudo").ok_or_else(|| no_sudo_error(&projects))?;
            if !sudo_usable(runner, root, &sudo.to_string_lossy()) {
                return Err(no_sudo_error(&projects));
            }
            let sudo = sudo.to_string_lossy().into_owned();
            runner.run(
                root,
                &[
                    sudo.clone(),
                    "mkdir".to_string(),
                    "-p".to_string(),
                    projects.to_string_lossy().into_owned(),
                ],
                Duration::from_secs(60),
                true,
            )?;
            runner.run(
                root,
                &[
                    sudo,
                    "chmod".to_string(),
                    "2770".to_string(),
                    projects.to_string_lossy().into_owned(),
                ],
                Duration::from_secs(60),
                true,
            )?;
        }
    }
    let mut updates = std::collections::HashMap::new();
    updates.insert("MCP_LAB_STATE_GID".to_string(), gid.clone());
    write_env_values(root, &updates)?;
    Ok((state_root, gid))
}

fn no_sudo_error(path: &Path) -> DeployError {
    DeployError(format!(
        "Cannot create {}: no write permission and no usable sudo. \
Create it manually or set MCP_LAB_STATE_ROOT in .env to a writable path.",
        path.display()
    ))
}

/// Build the pinned image (components are checksum-verified during build).
fn build(runner: &dyn Runner, root: &Path) -> Result<(), DeployError> {
    println!(
        "mcp-lab: building the pinned image (components are checksum-verified during build)..."
    );
    compose(runner, root, &["build", "mcp"], BUILD_TIMEOUT, true)?;
    Ok(())
}

/// Bring the Compose stack up detached.
fn up(runner: &dyn Runner, root: &Path) -> Result<(), DeployError> {
    compose(runner, root, &["up", "-d"], Duration::from_secs(300), true)?;
    Ok(())
}

/// The first container ID for a service, or empty when the service is not running.
fn container_id(runner: &dyn Runner, root: &Path, service: &str) -> Result<String, DeployError> {
    let result = compose(
        runner,
        root,
        &["ps", "-q", service],
        Duration::from_secs(60),
        false,
    )?;
    let trimmed = result.stdout.trim();
    Ok(trimmed.lines().next().unwrap_or("").to_string())
}

fn last_or<'a>(value: &'a str, fallback: &'a str) -> &'a str {
    if value.is_empty() { fallback } else { value }
}

fn last_tail(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let start = chars.len().saturating_sub(2000);
    chars[start..].iter().collect()
}

/// Poll broker health then Core status until both report ready, or time out.
fn wait_ready(runner: &dyn Runner, root: &Path, timeout: Duration) -> Result<(), DeployError> {
    let deadline = Instant::now() + timeout;
    let mut last = String::new();
    loop {
        if Instant::now() >= deadline {
            let logs = compose(
                runner,
                root,
                &["logs", "--tail", "40"],
                Duration::from_secs(60),
                false,
            )?;
            return Err(DeployError(format!(
                "Broker did not become healthy within {}s (last status: {}). Recent logs:\n{}",
                timeout.as_secs(),
                last_or(&last, "missing"),
                last_tail(&logs.stdout)
            )));
        }
        let broker_id = container_id(runner, root, "broker")?;
        if !broker_id.is_empty() {
            let health = runner.run(
                root,
                &[
                    "docker".to_string(),
                    "inspect".to_string(),
                    "--format".to_string(),
                    "{{.State.Health.Status}}".to_string(),
                    broker_id,
                ],
                Duration::from_secs(30),
                false,
            )?;
            last = health.stdout.trim().to_string();
            if last == "healthy" {
                break;
            }
        }
        thread::sleep(READY_POLL);
    }
    let deadline = Instant::now() + timeout;
    loop {
        if Instant::now() >= deadline {
            let logs = compose(
                runner,
                root,
                &["logs", "--tail", "40"],
                Duration::from_secs(60),
                false,
            )?;
            return Err(DeployError(format!(
                "Core did not report ready within {}s. Recent logs:\n{}",
                timeout.as_secs(),
                last_tail(&logs.stdout)
            )));
        }
        let status = compose(
            runner,
            root,
            &["exec", "-T", "mcp", "mcp-lab", "status"],
            Duration::from_secs(120),
            false,
        )?;
        if status.returncode == 0 {
            return Ok(());
        }
        thread::sleep(READY_POLL);
    }
}

/// Smoke test: the Core must report exactly four developer components.
fn smoke(runner: &dyn Runner, root: &Path) -> Result<Vec<String>, DeployError> {
    let result = compose(
        runner,
        root,
        &["exec", "-T", "mcp", "mcp-lab", "components", "list"],
        Duration::from_secs(180),
        true,
    )?;
    let payload: serde_json::Value = serde_json::from_str(&result.stdout)
        .map_err(|e| DeployError(format!("component smoke test: invalid JSON: {e}")))?;
    let items = payload.as_array().ok_or_else(|| {
        DeployError(format!(
            "component smoke test failed: expected a list, got {payload}"
        ))
    })?;
    if items.len() != 4 {
        return Err(DeployError(format!(
            "component smoke test failed: expected 4 developer components, got {payload}"
        )));
    }
    Ok(items
        .iter()
        .filter_map(|item| item.get("id").and_then(|v| v.as_str()).map(String::from))
        .collect())
}

/// Full idempotent installation: checks, .env, state root, build, up, smoke.
pub fn install(
    runner: &dyn Runner,
    root: &Path,
    skip_build: bool,
) -> Result<serde_json::Value, DeployError> {
    check_platform();
    require_docker(runner, root)?;
    let (socket_path, docker_gid) = detect_docker_identity(runner, root);
    let mut updates = std::collections::HashMap::new();
    updates.insert("MCP_LAB_DOCKER_SOCKET".to_string(), socket_path.clone());
    updates.insert("MCP_LAB_DOCKER_GID".to_string(), docker_gid.clone());
    updates.insert("MCP_LAB_GIT_SHA".to_string(), git_sha(runner, root));
    write_env_values(root, &updates)?;
    let (state_root, state_gid) = ensure_state_root(runner, root)?;
    if !skip_build {
        build(runner, root)?;
    }
    up(runner, root)?;
    wait_ready(runner, root, READY_TIMEOUT)?;
    let components = smoke(runner, root)?;
    Ok(serde_json::json!({
        "status": "installed",
        "state_root": state_root.to_string_lossy(),
        "state_gid": state_gid,
        "docker_socket": socket_path,
        "docker_gid": docker_gid,
        "components": components,
    }))
}

/// Start the stack and wait for readiness with a shorter budget.
pub fn start(runner: &dyn Runner, root: &Path) -> Result<(), DeployError> {
    require_docker(runner, root)?;
    up(runner, root)?;
    wait_ready(runner, root, Duration::from_secs(120))
}

/// Stop the whole Compose stack.
pub fn stop(runner: &dyn Runner, root: &Path) -> Result<(), DeployError> {
    require_docker(runner, root)?;
    compose(runner, root, &["stop"], Duration::from_secs(120), true)?;
    Ok(())
}

/// Restart the stack and wait for readiness with a shorter budget.
pub fn restart(runner: &dyn Runner, root: &Path) -> Result<(), DeployError> {
    require_docker(runner, root)?;
    compose(runner, root, &["restart"], Duration::from_secs(300), true)?;
    wait_ready(runner, root, Duration::from_secs(120))
}

/// Stream or capture Compose logs for one service with a line tail.
pub fn logs(
    runner: &dyn Runner,
    root: &Path,
    service: Option<&str>,
    tail: i64,
    follow: bool,
) -> Result<(), DeployError> {
    require_docker(runner, root)?;
    let mut argv = vec![
        "docker".to_string(),
        "compose".to_string(),
        "--project-directory".to_string(),
        root.to_string_lossy().into_owned(),
        "logs".to_string(),
        "--tail".to_string(),
        tail.to_string(),
    ];
    if let Some(service) = service {
        argv.push(service.to_string());
    }
    if follow {
        // follow streams until interrupted; the bounded runner collects output
        // instead of streaming, so this one interactive path keeps Popen.
        let mut command = Command::new(&argv[0]);
        command.args(&argv[1..]).current_dir(root);
        let mut child = command
            .spawn()
            .map_err(|e| DeployError(format!("could not spawn logs follow: {e}")))?;
        let _ = child.wait();
        return Ok(());
    }
    let completed = runner.run(root, &argv, Duration::from_secs(120), false)?;
    io::stdout()
        .lock()
        .write_all(completed.stdout.as_bytes())
        .map_err(|e| DeployError(format!("could not write logs output: {e}")))?;
    if !completed.stderr.is_empty() {
        io::stderr()
            .lock()
            .write_all(completed.stderr.as_bytes())
            .map_err(|e| DeployError(format!("could not write logs stderr: {e}")))?;
    }
    if completed.returncode != 0 {
        return Err(DeployError(format!(
            "`docker compose logs` failed ({})",
            completed.returncode
        )));
    }
    Ok(())
}

/// Tear the stack down; ``purge`` also removes the host state root when confirmed.
pub fn uninstall(
    runner: &dyn Runner,
    root: &Path,
    purge: bool,
    confirmed: bool,
) -> Result<(), DeployError> {
    require_docker(runner, root)?;
    if purge && !confirmed {
        return Err(DeployError(
            "uninstall --purge removes the state root; re-run with --confirm".into(),
        ));
    }
    compose(runner, root, &["down"], Duration::from_secs(180), true)?;
    if purge {
        let state_root = PathBuf::from(
            read_env(root)
                .get("MCP_LAB_STATE_ROOT")
                .map(String::as_str)
                .unwrap_or(DEFAULT_STATE_ROOT),
        );
        let sudo = which("sudo");
        if state_root.exists() {
            match std::fs::remove_dir_all(&state_root) {
                Ok(()) => {}
                Err(_) => {
                    let sudo = sudo.ok_or_else(|| {
                        DeployError(format!(
                            "Cannot remove {}: parts are owned by the container \
identity and sudo is unavailable; remove it manually after uninstall.",
                            state_root.display()
                        ))
                    })?;
                    if !sudo_usable(runner, root, &sudo.to_string_lossy()) {
                        return Err(DeployError(format!(
                            "Cannot remove {}: parts are owned by the container \
identity and sudo is unavailable; remove it manually after uninstall.",
                            state_root.display()
                        )));
                    }
                    runner.run(
                        root,
                        &[
                            sudo.to_string_lossy().into_owned(),
                            "rm".to_string(),
                            "-rf".to_string(),
                            state_root.to_string_lossy().into_owned(),
                        ],
                        Duration::from_secs(120),
                        true,
                    )?;
                }
            }
        }
        println!("mcp-lab: removed state root {}", state_root.display());
    }
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    fn ok() -> Output {
        Output {
            returncode: 0,
            stdout: String::new(),
            stderr: String::new(),
        }
    }

    struct RecordingRunner {
        calls: RefCell<Vec<(PathBuf, Vec<String>)>>,
        fail_script: bool,
    }

    impl RecordingRunner {
        fn new() -> Self {
            Self {
                calls: RefCell::new(Vec::new()),
                fail_script: false,
            }
        }
    }

    impl Runner for RecordingRunner {
        fn run(
            &self,
            root: &Path,
            argv: &[String],
            _timeout: Duration,
            _check: bool,
        ) -> Result<Output, DeployError> {
            self.calls
                .borrow_mut()
                .push((root.to_path_buf(), argv.to_vec()));
            if self.fail_script && argv.first().map(String::as_str) == Some("bash") {
                return Ok(Output {
                    returncode: 1,
                    stdout: String::new(),
                    stderr: String::new(),
                });
            }
            Ok(ok())
        }
    }

    fn temp_root() -> (tempfile::TempDir, PathBuf) {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path().to_path_buf();
        (dir, root)
    }

    #[test]
    fn update_passes_expected_head_as_literal_argument() {
        let (_dir, root) = temp_root();
        std::fs::create_dir_all(root.join("scripts")).unwrap();
        std::fs::write(
            root.join("scripts").join("compose-update.sh"),
            "#!/bin/sh\n",
        )
        .unwrap();
        let head = "a".repeat(40);
        let runner = RecordingRunner::new();
        update(&runner, &root, false, Some(&head)).unwrap();
        let calls = runner.calls.borrow();
        let bash_call = calls
            .iter()
            .find(|(_, argv)| argv.first().map(String::as_str) == Some("bash"))
            .expect("bash update call");
        assert_eq!(
            bash_call.1,
            vec![
                "bash",
                &root
                    .join("scripts")
                    .join("compose-update.sh")
                    .to_string_lossy(),
                "--confirm",
                "--expected-head",
                &head
            ]
        );
    }

    #[test]
    fn update_failure_carries_the_rollback_receipt() {
        let (_dir, root) = temp_root();
        std::fs::create_dir_all(root.join("scripts")).unwrap();
        std::fs::write(
            root.join("scripts").join("compose-update.sh"),
            "#!/bin/sh\n",
        )
        .unwrap();
        let runner = RecordingRunner {
            calls: RefCell::new(Vec::new()),
            fail_script: true,
        };
        let error = update(&runner, &root, false, None).unwrap_err();
        assert!(error.0.contains("rollback image and state snapshot"));
    }

    #[test]
    fn update_requires_the_update_script() {
        let (_dir, root) = temp_root();
        let runner = RecordingRunner::new();
        let error = update(&runner, &root, false, None).unwrap_err();
        assert!(error.0.contains("compose-update.sh is missing"));
    }

    /// A lifecycle runner that records every argv and answers the readiness
    /// probes so ``wait_ready``/``smoke`` exit on the first poll.
    struct LifecycleRunner {
        calls: RefCell<Vec<Vec<String>>>,
    }

    impl LifecycleRunner {
        fn new() -> Self {
            Self {
                calls: RefCell::new(Vec::new()),
            }
        }
        fn has(&self, argv: &[&str]) -> bool {
            self.calls
                .borrow()
                .iter()
                .any(|call| call.len() == argv.len() && call.iter().zip(argv).all(|(a, b)| a == b))
        }
    }

    impl Runner for LifecycleRunner {
        fn run(
            &self,
            _root: &Path,
            argv: &[String],
            _timeout: Duration,
            _check: bool,
        ) -> Result<Output, DeployError> {
            self.calls.borrow_mut().push(argv.to_vec());
            let joined: Vec<&str> = argv.iter().map(String::as_str).collect();
            // Docker daemon + Compose plugin reachability probes.
            if joined == ["docker", "info", "--format", "{{.ServerVersion}}"]
                || joined == ["docker", "compose", "version"]
            {
                return Ok(ok());
            }
            // Broker container id + health probe.
            if joined.contains(&"ps") && joined.contains(&"-q") && joined.contains(&"broker") {
                return Ok(Output {
                    returncode: 0,
                    stdout: "brokerid\n".into(),
                    stderr: String::new(),
                });
            }
            if joined.contains(&"inspect") && joined.contains(&"{{.State.Health.Status}}") {
                return Ok(Output {
                    returncode: 0,
                    stdout: "healthy\n".into(),
                    stderr: String::new(),
                });
            }
            // Core readiness probe.
            if joined.contains(&"status") && joined.contains(&"mcp-lab") {
                return Ok(ok());
            }
            // Component smoke test: exactly four developer components.
            if joined.contains(&"components") && joined.contains(&"list") {
                return Ok(Output {
                    returncode: 0,
                    stdout: r#"[{"id":"beads"},{"id":"openspec"},{"id":"codebase-memory"},{"id":"superpowers"}]"#.into(),
                    stderr: String::new(),
                });
            }
            Ok(ok())
        }
    }

    /// A root with ``.env.example`` and a writable state root recorded in ``.env``.
    fn lifecycle_root() -> (tempfile::TempDir, PathBuf, PathBuf) {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path().to_path_buf();
        let state = root.join("state");
        std::fs::create_dir_all(&state).unwrap();
        std::fs::write(root.join(".env.example"), "MCP_LAB_STATE_ROOT=\n").unwrap();
        std::fs::write(
            root.join(".env"),
            format!("MCP_LAB_STATE_ROOT={}\n", state.display()),
        )
        .unwrap();
        (dir, root, state)
    }

    #[test]
    fn install_builds_up_and_smokes_then_reports_installed() {
        let (_dir, root, _state) = lifecycle_root();
        let runner = LifecycleRunner::new();
        let result = install(&runner, &root, false).unwrap();
        assert_eq!(result["status"], "installed");
        assert_eq!(result["components"].as_array().unwrap().len(), 4);
        let root_str = root.to_string_lossy().into_owned();
        assert!(runner.has(&[
            "docker",
            "compose",
            "--project-directory",
            &root_str,
            "build",
            "mcp"
        ]));
        assert!(runner.has(&[
            "docker",
            "compose",
            "--project-directory",
            &root_str,
            "up",
            "-d"
        ]));
    }

    #[test]
    fn install_skip_build_omits_the_build_step() {
        let (_dir, root, _state) = lifecycle_root();
        let runner = LifecycleRunner::new();
        install(&runner, &root, true).unwrap();
        let root_str = root.to_string_lossy().into_owned();
        assert!(!runner.has(&[
            "docker",
            "compose",
            "--project-directory",
            &root_str,
            "build",
            "mcp"
        ]));
        assert!(runner.has(&[
            "docker",
            "compose",
            "--project-directory",
            &root_str,
            "up",
            "-d"
        ]));
    }

    #[test]
    fn start_brings_the_stack_up_and_waits() {
        let (_dir, root, _state) = lifecycle_root();
        let runner = LifecycleRunner::new();
        start(&runner, &root).unwrap();
        let root_str = root.to_string_lossy().into_owned();
        assert!(runner.has(&[
            "docker",
            "compose",
            "--project-directory",
            &root_str,
            "up",
            "-d"
        ]));
    }

    #[test]
    fn stop_runs_compose_stop() {
        let (_dir, root, _state) = lifecycle_root();
        let runner = LifecycleRunner::new();
        stop(&runner, &root).unwrap();
        let root_str = root.to_string_lossy().into_owned();
        assert!(runner.has(&[
            "docker",
            "compose",
            "--project-directory",
            &root_str,
            "stop"
        ]));
    }

    #[test]
    fn restart_runs_compose_restart_then_waits() {
        let (_dir, root, _state) = lifecycle_root();
        let runner = LifecycleRunner::new();
        restart(&runner, &root).unwrap();
        let root_str = root.to_string_lossy().into_owned();
        assert!(runner.has(&[
            "docker",
            "compose",
            "--project-directory",
            &root_str,
            "restart"
        ]));
    }

    #[test]
    fn uninstall_purge_without_confirm_is_refused() {
        let (_dir, root, _state) = lifecycle_root();
        let runner = LifecycleRunner::new();
        let error = uninstall(&runner, &root, true, false).unwrap_err();
        assert!(error.0.contains("re-run with --confirm"));
        // The confirmation gate fires before any Compose ``down`` call.
        assert!(!runner.has(&[
            "docker",
            "compose",
            "--project-directory",
            root.to_str().unwrap(),
            "down"
        ]));
    }

    #[test]
    fn uninstall_purge_with_confirm_downs_and_removes_state() {
        let (_dir, root, state) = lifecycle_root();
        let runner = LifecycleRunner::new();
        uninstall(&runner, &root, true, true).unwrap();
        let root_str = root.to_string_lossy().into_owned();
        assert!(runner.has(&[
            "docker",
            "compose",
            "--project-directory",
            &root_str,
            "down"
        ]));
        assert!(!state.exists());
    }

    #[test]
    fn logs_builds_the_tail_and_service_argv() {
        let (_dir, root, _state) = lifecycle_root();
        let runner = LifecycleRunner::new();
        logs(&runner, &root, Some("mcp"), 200, false).unwrap();
        let root_str = root.to_string_lossy().into_owned();
        assert!(runner.has(&[
            "docker",
            "compose",
            "--project-directory",
            &root_str,
            "logs",
            "--tail",
            "200",
            "mcp"
        ]));
    }

    #[test]
    fn logs_without_service_omits_the_service_argument() {
        let (_dir, root, _state) = lifecycle_root();
        let runner = LifecycleRunner::new();
        logs(&runner, &root, None, 50, false).unwrap();
        let root_str = root.to_string_lossy().into_owned();
        assert!(runner.has(&[
            "docker",
            "compose",
            "--project-directory",
            &root_str,
            "logs",
            "--tail",
            "50"
        ]));
    }
}
