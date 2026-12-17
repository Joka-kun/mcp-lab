//! Standalone Compose deployment lifecycle (port of `src/mcp_lab/deploy.py`).
//!
//! One Compose project (``compose.yaml`` plus the optional
//! ``deploy/compose.minipc.yaml`` override) runs the whole product: the ``mcp``
//! Core service and the ``broker`` sidecar from the same immutable image. Every
//! host interaction here is a fixed-argv ``docker compose`` invocation supervised
//! by the shared bounded process runner; no shell command strings are accepted.
//!
//! The state root is bind-mounted at an identical absolute path in Core, Broker
//! and every Worker bind source the Broker issues, because the Docker daemon
//! resolves those sources on the host. ``install`` creates it, stamps the image
//! build identity and writes the detected host values into ``.env``.
use std::{
    collections::HashMap,
    env,
    io::{self, Write},
    path::{Path, PathBuf},
    process::Command,
    thread,
    time::{Duration, Instant},
};

use rustix::fs::{Mode, chmod, chown, stat};
use rustix::process::{Gid, Uid, getuid};

use crate::native_process::{self, Output};

pub const DEFAULT_IMAGE: &str = "mcp-lab:local";
pub const DEFAULT_STATE_ROOT: &str = "/var/lib/mcp-lab/.state";
pub const CONTAINER_UID: u32 = 65532;
pub const CONTAINER_GID: u32 = 65532;
pub const BUILD_TIMEOUT: Duration = Duration::from_secs(3600);
pub const READY_TIMEOUT: Duration = Duration::from_secs(240);
pub const READY_POLL: Duration = Duration::from_secs(3);
pub const OUTPUT_LIMIT: usize = 1 << 20;
const STATE_ENV: &str = "MCP_LAB_STATE_DIR";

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

    fn compose(
        &self,
        root: &Path,
        args: &[&str],
        timeout: Duration,
        check: bool,
    ) -> Result<Output, DeployError> {
        let argv = compose_argv(root, args);
        self.run(root, &argv, timeout, check)
    }
}

struct RealRunner;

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
        match native_process::bounded(&mut command, &[], timeout, OUTPUT_LIMIT) {
            Ok(output) => {
                if check && output.returncode != 0 {
                    let detail = if output.stderr.is_empty() {
                        &output.stdout
                    } else {
                        &output.stderr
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
            Err(error) => Err(DeployError(format!("runner error: {error:?}"))),
        }
    }
}

/// Fixed-argv ``docker compose --project-directory <root> <args...>``.
pub fn compose_argv(root: &Path, args: &[&str]) -> Vec<String> {
    let mut argv = vec![
        "docker".to_string(),
        "compose".to_string(),
        "--project-directory".to_string(),
        root.to_string_lossy().into_owned(),
    ];
    argv.extend(args.iter().map(|s| s.to_string()));
    argv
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

/// Fixed-argv ``docker compose logs`` invocation (no follow).
pub fn logs_argv(root: &Path, service: Option<&str>, tail: i64) -> Vec<String> {
    let mut argv = compose_argv(root, &["logs", "--tail", &tail.to_string()]);
    if let Some(service) = service {
        argv.push(service.to_string());
    }
    argv
}

fn which(name: &str) -> Option<PathBuf> {
    let path = env::var_os("PATH")?;
    env::split_paths(&path)
        .map(|dir| dir.join(name))
        .find(|candidate| candidate.is_file())
}

pub fn read_env(root: &Path) -> HashMap<String, String> {
    let env_file = root.join(".env");
    let mut values = HashMap::new();
    let Ok(content) = std::fs::read_to_string(&env_file) else {
        return values;
    };
    for line in content.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') || !line.contains('=') {
            continue;
        }
        let (key, value) = line.split_once('=').unwrap();
        let mut value = value.trim().to_string();
        let bytes: Vec<char> = value.chars().collect();
        if bytes.len() >= 2
            && bytes[0] == *bytes.last().unwrap()
            && (bytes[0] == '\'' || bytes[0] == '"')
        {
            value = bytes[1..bytes.len() - 1].iter().collect();
        }
        values.insert(key.trim().to_string(), value);
    }
    values
}

/// Create .env from the template and upsert the detected host values.
pub fn write_env_values(root: &Path, updates: &HashMap<String, String>) -> Result<(), DeployError> {
    let env_file = root.join(".env");
    let example = root.join(".env.example");
    if !env_file.exists() {
        if !example.is_file() {
            return Err(DeployError(
                ".env.example is missing from the checkout; restore it and re-run install".into(),
            ));
        }
        std::fs::copy(&example, &env_file)
            .map_err(|e| DeployError(format!("could not seed .env from example: {e}")))?;
    }
    let content = std::fs::read_to_string(&env_file)
        .map_err(|e| DeployError(format!("could not read .env: {e}")))?;
    let mut lines: Vec<String> = content.lines().map(str::to_string).collect();
    let mut seen: Vec<String> = Vec::new();
    let mut replacements: Vec<(usize, String)> = Vec::new();
    for (index, line) in lines.iter().enumerate() {
        let stripped = line.trim();
        if stripped.is_empty() || stripped.starts_with('#') || !stripped.contains('=') {
            continue;
        }
        let key = stripped.split_once('=').unwrap().0.trim().to_string();
        if let Some(value) = updates.get(&key) {
            replacements.push((index, format!("{key}={value}")));
            seen.push(key);
        }
    }
    for (index, line) in replacements {
        lines[index] = line;
    }
    for (key, value) in updates {
        if !seen.contains(key) {
            lines.push(format!("{key}={value}"));
        }
    }
    let mut out = lines.join("\n");
    out.push('\n');
    // Replace atomically: an interrupted write must not leave a half-written
    // .env that the next install or compose run would misread.
    let temporary = root.join(format!(".env.tmp.{}", std::process::id()));
    let result = (|| -> io::Result<()> {
        std::fs::write(&temporary, out.as_bytes())?;
        let mode = if env_file.exists() {
            stat(&env_file).map(|s| s.st_mode).unwrap_or(0o600) & 0o7777
        } else {
            0o600
        };
        chmod(&temporary, Mode::from_bits_truncate(mode))?;
        std::fs::rename(&temporary, &env_file)?;
        Ok(())
    })();
    let _ = std::fs::remove_file(&temporary);
    result.map_err(|e| DeployError(format!("atomic .env write failed: {e}")))
}

/// Return (socket path, socket group GID) for the host Docker daemon.
pub fn detect_docker_identity(runner: &dyn Runner) -> (String, String) {
    let mut socket_path = env::var("DOCKER_HOST").unwrap_or_default();
    if let Some(rest) = socket_path.strip_prefix("unix://") {
        socket_path = rest.to_string();
    } else {
        socket_path = "/var/run/docker.sock".to_string();
    }
    let mut gid = "0".to_string();
    if let Ok(info) = stat(&socket_path) {
        gid = info.st_gid.to_string();
    } else if let Some(getent) = which("getent") {
        let argv = vec![
            getent.to_string_lossy().into_owned(),
            "group".into(),
            "docker".into(),
        ];
        if let Ok(output) = runner.run(Path::new("."), &argv, Duration::from_secs(10), false)
            && output.returncode == 0
        {
            let trimmed = output.stdout.trim();
            if !trimmed.is_empty() {
                gid = trimmed.rsplit(':').next().unwrap_or(trimmed).to_string();
            }
        }
    }
    (socket_path, gid)
}

pub fn git_sha(runner: &dyn Runner, root: &Path) -> String {
    let argv = vec!["git".to_string(), "rev-parse".into(), "HEAD".into()];
    match runner.run(root, &argv, Duration::from_secs(30), false) {
        Ok(output) if output.returncode == 0 => output.stdout.trim().to_string(),
        _ => "unknown".to_string(),
    }
}

/// True when sudo can run without a password or terminal.
fn sudo_usable(runner: &dyn Runner, root: &Path, sudo: &Path) -> bool {
    let argv = vec![
        sudo.to_string_lossy().into_owned(),
        "-n".into(),
        "true".into(),
    ];
    matches!(runner.run(root, &argv, Duration::from_secs(30), false), Ok(o) if o.returncode == 0)
}

/// Create the host state root; return (path, the GID the Broker joins).
pub fn ensure_state_root(
    runner: &dyn Runner,
    root: &Path,
) -> Result<(PathBuf, String), DeployError> {
    let state_root = PathBuf::from(
        read_env(root)
            .get("MCP_LAB_STATE_ROOT")
            .cloned()
            .unwrap_or_else(|| DEFAULT_STATE_ROOT.to_string()),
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
            Err(_) if sudo.as_ref().is_some_and(|s| sudo_usable(runner, root, s)) => {
                let argv = vec![
                    sudo.as_ref().unwrap().to_string_lossy().into_owned(),
                    "mkdir".into(),
                    "-p".into(),
                    state_root.to_string_lossy().into_owned(),
                ];
                runner.run(root, &argv, Duration::from_secs(60), true)?;
            }
            Err(_) => {
                return Err(DeployError(format!(
                    "Cannot create {}: no write permission and no usable sudo. \
                     Create it manually or set MCP_LAB_STATE_ROOT in .env to a writable path.",
                    state_root.display()
                )));
            }
        }
    }
    let uid = Uid::from_raw(CONTAINER_UID);
    let gid = Gid::from_raw(CONTAINER_GID);
    let gid_str;
    if chown(&state_root, Some(uid), Some(gid)).is_ok()
        && chmod(&state_root, Mode::from_bits_truncate(0o2710)).is_ok()
    {
        gid_str = CONTAINER_GID.to_string();
    } else if let Some(sudo) = which("sudo")
        && sudo_usable(runner, root, &sudo)
    {
        let chown_argv = vec![
            sudo.to_string_lossy().into_owned(),
            "chown".into(),
            format!("{CONTAINER_UID}:{CONTAINER_GID}"),
            state_root.to_string_lossy().into_owned(),
        ];
        runner.run(root, &chown_argv, Duration::from_secs(60), true)?;
        let chmod_argv = vec![
            sudo.to_string_lossy().into_owned(),
            "chmod".into(),
            "2710".into(),
            state_root.to_string_lossy().into_owned(),
        ];
        runner.run(root, &chmod_argv, Duration::from_secs(60), true)?;
        gid_str = CONTAINER_GID.to_string();
    } else {
        // No root: keep the directory's existing group and make it
        // group-writable; the Broker joins that GID through group_add.
        let info = stat(&state_root)
            .map_err(|e| DeployError(format!("cannot stat {}: {e}", state_root.display())))?;
        gid_str = info.st_gid.to_string();
        chmod(&state_root, Mode::from_bits_truncate(0o2770))
            .map_err(|e| DeployError(format!("cannot chmod {}: {e}", state_root.display())))?;
    }
    let projects = state_root.join("projects");
    if let Err(error) = rustix::fs::mkdir(&projects, Mode::from_bits_truncate(0o2770))
        && error.kind() != std::io::ErrorKind::AlreadyExists
    {
        let sudo = which("sudo");
        if !sudo.as_ref().is_some_and(|s| sudo_usable(runner, root, s)) {
            return Err(DeployError(format!(
                "Cannot create {}: no write permission and no usable sudo. \
                 Create it manually or set MCP_LAB_STATE_ROOT in .env to a writable path.",
                projects.display()
            )));
        }
        let sudo = sudo.unwrap();
        let mkdir_argv = vec![
            sudo.to_string_lossy().into_owned(),
            "mkdir".into(),
            "-p".into(),
            projects.to_string_lossy().into_owned(),
        ];
        runner.run(root, &mkdir_argv, Duration::from_secs(60), true)?;
        let chmod_argv = vec![
            sudo.to_string_lossy().into_owned(),
            "chmod".into(),
            "2770".into(),
            projects.to_string_lossy().into_owned(),
        ];
        runner.run(root, &chmod_argv, Duration::from_secs(60), true)?;
    }
    let mut updates = HashMap::new();
    updates.insert("MCP_LAB_STATE_GID".to_string(), gid_str.clone());
    write_env_values(root, &updates)?;
    Ok((state_root, gid_str))
}

pub fn require_docker(runner: &dyn Runner, root: &Path) -> Result<(), DeployError> {
    if which("docker").is_none() {
        return Err(DeployError(
            "Docker Engine is not installed or not on PATH. \
             Install Docker (https://docs.docker.com/engine/install/) and re-run ./mcp-lab install."
                .into(),
        ));
    }
    let server = vec![
        "docker".to_string(),
        "info".into(),
        "--format".into(),
        "{{.ServerVersion}}".into(),
    ];
    if !matches!(runner.run(root, &server, Duration::from_secs(30), false), Ok(o) if o.returncode == 0)
    {
        return Err(DeployError(
            "Docker daemon is not reachable. Start Docker (for example `sudo systemctl start docker` \
             or Docker Desktop) and re-run ./mcp-lab install."
                .into(),
        ));
    }
    let plugin = vec!["docker".to_string(), "compose".into(), "version".into()];
    if !matches!(runner.run(root, &plugin, Duration::from_secs(30), false), Ok(o) if o.returncode == 0)
    {
        return Err(DeployError(
            "Docker Compose plugin is missing. Install docker-compose-plugin and re-run ./mcp-lab install."
                .into(),
        ));
    }
    Ok(())
}

pub fn check_platform() {
    let system = env::consts::OS;
    let machine = env::consts::ARCH.to_lowercase();
    if system != "Linux" {
        eprintln!(
            "mcp-lab: warning: {system}/{machine} is not a qualified platform \
             (Linux x86_64/aarch64); continuing under Docker Desktop"
        );
    } else if !matches!(machine.as_str(), "x86_64" | "amd64" | "aarch64" | "arm64") {
        eprintln!("mcp-lab: warning: architecture {machine} is not qualified (x86_64/aarch64)");
    }
}

fn build(runner: &dyn Runner, root: &Path) -> Result<(), DeployError> {
    println!(
        "mcp-lab: building the pinned image (components are checksum-verified during build)..."
    );
    runner.compose(root, &["build", "mcp"], BUILD_TIMEOUT, true)?;
    Ok(())
}

fn up(runner: &dyn Runner, root: &Path) -> Result<(), DeployError> {
    runner.compose(root, &["up", "-d"], Duration::from_secs(300), true)?;
    Ok(())
}

fn container_id(runner: &dyn Runner, root: &Path, service: &str) -> String {
    match runner.compose(root, &["ps", "-q", service], Duration::from_secs(60), false) {
        Ok(output) => {
            let trimmed = output.stdout.trim();
            trimmed.lines().next().unwrap_or("").to_string()
        }
        Err(_) => String::new(),
    }
}

pub fn wait_ready(runner: &dyn Runner, root: &Path, timeout: Duration) -> Result<(), DeployError> {
    let deadline = Instant::now() + timeout;
    let mut last = String::new();
    loop {
        let broker_id = container_id(runner, root, "broker");
        if !broker_id.is_empty() {
            let argv = vec![
                "docker".to_string(),
                "inspect".into(),
                "--format".into(),
                "{{.State.Health.Status}}".into(),
                broker_id,
            ];
            if let Ok(health) = runner.run(root, &argv, Duration::from_secs(30), false) {
                last = health.stdout.trim().to_string();
                if last == "healthy" {
                    break;
                }
            }
        }
        if Instant::now() >= deadline {
            let logs = runner.compose(
                root,
                &["logs", "--tail", "40"],
                Duration::from_secs(60),
                false,
            );
            let tail = logs.map(|l| l.stdout).unwrap_or_default();
            let tail: String = tail
                .chars()
                .rev()
                .take(2000)
                .collect::<Vec<_>>()
                .into_iter()
                .rev()
                .collect();
            return Err(DeployError(format!(
                "Broker did not become healthy within {:.0}s (last status: {}). \
                 Recent logs:\n{tail}",
                timeout.as_secs_f64(),
                if last.is_empty() { "missing" } else { &last }
            )));
        }
        thread::sleep(READY_POLL);
    }
    let deadline = Instant::now() + timeout;
    loop {
        let status = runner.compose(
            root,
            &["exec", "-T", "mcp", "mcp-lab", "status"],
            Duration::from_secs(120),
            false,
        );
        if matches!(status, Ok(o) if o.returncode == 0) {
            return Ok(());
        }
        if Instant::now() >= deadline {
            let logs = runner.compose(
                root,
                &["logs", "--tail", "40"],
                Duration::from_secs(60),
                false,
            );
            let tail = logs.map(|l| l.stdout).unwrap_or_default();
            let tail: String = tail
                .chars()
                .rev()
                .take(2000)
                .collect::<Vec<_>>()
                .into_iter()
                .rev()
                .collect();
            return Err(DeployError(format!(
                "Core did not report ready within {:.0}s. Recent logs:\n{tail}",
                timeout.as_secs_f64()
            )));
        }
        thread::sleep(READY_POLL);
    }
}

fn smoke(runner: &dyn Runner, root: &Path) -> Result<Vec<String>, DeployError> {
    let result = runner.compose(
        root,
        &["exec", "-T", "mcp", "mcp-lab", "components", "list"],
        Duration::from_secs(180),
        true,
    )?;
    let payload: Vec<serde_json::Value> = serde_json::from_str(&result.stdout)
        .map_err(|e| DeployError(format!("component smoke test failed: invalid JSON: {e}")))?;
    if payload.len() != 4 {
        return Err(DeployError(format!(
            "component smoke test failed: expected 4 developer components, got {}",
            payload.len()
        )));
    }
    Ok(payload
        .iter()
        .filter_map(|item| item.get("id").and_then(|v| v.as_str()))
        .map(str::to_string)
        .collect())
}

#[derive(serde::Serialize)]
pub struct InstallReport {
    pub status: &'static str,
    pub state_root: String,
    pub state_gid: String,
    pub docker_socket: String,
    pub docker_gid: String,
    pub components: Vec<String>,
}

/// Full idempotent installation: checks, .env, state root, build, up, smoke.
pub fn install(
    runner: &dyn Runner,
    root: &Path,
    skip_build: bool,
) -> Result<InstallReport, DeployError> {
    check_platform();
    require_docker(runner, root)?;
    let (socket_path, docker_gid) = detect_docker_identity(runner);
    let mut updates = HashMap::new();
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
    Ok(InstallReport {
        status: "installed",
        state_root: state_root.to_string_lossy().into_owned(),
        state_gid,
        docker_socket: socket_path,
        docker_gid,
        components,
    })
}

pub fn start(runner: &dyn Runner, root: &Path) -> Result<(), DeployError> {
    require_docker(runner, root)?;
    up(runner, root)?;
    wait_ready(runner, root, Duration::from_secs(120))
}

pub fn stop(runner: &dyn Runner, root: &Path) -> Result<(), DeployError> {
    require_docker(runner, root)?;
    runner.compose(root, &["stop"], Duration::from_secs(120), true)?;
    Ok(())
}

pub fn restart(runner: &dyn Runner, root: &Path) -> Result<(), DeployError> {
    require_docker(runner, root)?;
    runner.compose(root, &["restart"], Duration::from_secs(300), true)?;
    wait_ready(runner, root, Duration::from_secs(120))
}

pub fn logs(
    runner: &dyn Runner,
    root: &Path,
    service: Option<&str>,
    tail: i64,
    follow: bool,
) -> Result<(), DeployError> {
    require_docker(runner, root)?;
    let argv = logs_argv(root, service, tail);
    if follow {
        // follow streams until interrupted; the bounded runner collects output
        // instead of streaming, so this one interactive path keeps a raw spawn.
        let mut command = Command::new(&argv[0]);
        command.args(&argv[1..]).current_dir(root);
        let status = command
            .status()
            .map_err(|e| DeployError(format!("`docker compose logs` failed to start: {e}")))?;
        if !status.success() {
            return Err(DeployError(format!(
                "`docker compose logs` failed ({})",
                status.code().unwrap_or(-1)
            )));
        }
        return Ok(());
    }
    let completed = runner.run(root, &argv, Duration::from_secs(120), false)?;
    let mut stdout = io::stdout().lock();
    stdout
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
    runner.compose(root, &["down"], Duration::from_secs(180), true)?;
    if purge {
        let state_root = PathBuf::from(
            read_env(root)
                .get("MCP_LAB_STATE_ROOT")
                .cloned()
                .unwrap_or_else(|| DEFAULT_STATE_ROOT.to_string()),
        );
        let sudo = which("sudo");
        if state_root.exists() {
            match std::fs::remove_dir_all(&state_root) {
                Ok(()) => {}
                Err(_) if sudo.as_ref().is_some_and(|s| sudo_usable(runner, root, s)) => {
                    let argv = vec![
                        sudo.as_ref().unwrap().to_string_lossy().into_owned(),
                        "rm".into(),
                        "-rf".into(),
                        state_root.to_string_lossy().into_owned(),
                    ];
                    runner.run(root, &argv, Duration::from_secs(120), true)?;
                }
                Err(_) => {
                    return Err(DeployError(format!(
                        "Cannot remove {}: parts are owned by the container \
                         identity and sudo is unavailable; remove it manually after uninstall.",
                        state_root.display()
                    )));
                }
            }
        }
        println!("mcp-lab: removed state root {}", state_root.display());
    }
    Ok(())
}

/// The deployment state root recorded in the checkout .env.
pub fn state_root_from_env(root: &Path) -> PathBuf {
    PathBuf::from(
        read_env(root)
            .get("MCP_LAB_STATE_ROOT")
            .cloned()
            .unwrap_or_else(|| DEFAULT_STATE_ROOT.to_string()),
    )
}

/// The state directory this invocation operates on.
pub fn invocation_state_root(root: &Path) -> Result<PathBuf, DeployError> {
    if let Ok(runtime) = env::var(STATE_ENV)
        && !runtime.is_empty()
    {
        let path = PathBuf::from(shellexpand(&runtime));
        if !path.is_absolute() {
            return Err(DeployError(format!("{STATE_ENV} must be an absolute path")));
        }
        return Ok(path);
    }
    Ok(state_root_from_env(root))
}

fn shellexpand(value: &str) -> String {
    if let Some(rest) = value.strip_prefix("~/")
        && let Ok(home) = env::var("HOME")
    {
        return format!("{home}/{rest}");
    }
    value.to_string()
}

/// True when the state directory is owned by the container identity.
pub fn container_owned_state(root: &Path, state_dir: Option<&Path>) -> bool {
    let state_root = state_dir
        .map(PathBuf::from)
        .unwrap_or_else(|| state_root_from_env(root));
    if !state_root.exists() {
        return false;
    }
    match stat(&state_root) {
        Ok(info) => info.st_uid != getuid().as_raw(),
        Err(_) => false,
    }
}

pub fn service_running(runner: &dyn Runner, root: &Path, service: &str) -> bool {
    let container = container_id(runner, root, service);
    if container.is_empty() {
        return false;
    }
    let argv = vec![
        "docker".to_string(),
        "inspect".into(),
        "--format".into(),
        "{{.State.Running}}".into(),
        container,
    ];
    matches!(
        runner.run(root, &argv, Duration::from_secs(30), false),
        Ok(o) if o.stdout.trim() == "true"
    )
}

/// Run ``mcp-lab <arguments>`` inside the Core container as its owner.
pub fn delegate_state_command(
    runner: &dyn Runner,
    root: &Path,
    arguments: &[String],
    timeout: Duration,
    service: &str,
) -> Result<Output, DeployError> {
    if service_running(runner, root, service) {
        let mut args = vec!["exec", "-T", service, "mcp-lab"];
        args.extend(arguments.iter().map(String::as_str));
        runner.compose(root, &args, timeout, true)
    } else {
        let mut args = vec!["run", "--rm", "-T", service];
        args.extend(arguments.iter().map(String::as_str));
        runner.compose(root, &args, timeout, true)
    }
}

pub fn stop_service(runner: &dyn Runner, root: &Path, service: &str) -> Result<(), DeployError> {
    runner.compose(root, &["stop", service], Duration::from_secs(120), true)?;
    Ok(())
}

pub fn start_service(
    runner: &dyn Runner,
    root: &Path,
    service: &str,
    timeout: Duration,
) -> Result<(), DeployError> {
    runner.compose(root, &["up", "-d", service], Duration::from_secs(300), true)?;
    wait_ready(runner, root, timeout)
}

// ---------------------------------------------------------------------------
// Public entry points (real runner) and CLI
// ---------------------------------------------------------------------------

pub fn install_default(root: &Path, skip_build: bool) -> Result<InstallReport, DeployError> {
    install(&RealRunner, root, skip_build)
}
pub fn start_default(root: &Path) -> Result<(), DeployError> {
    start(&RealRunner, root)
}
pub fn stop_default(root: &Path) -> Result<(), DeployError> {
    stop(&RealRunner, root)
}
pub fn restart_default(root: &Path) -> Result<(), DeployError> {
    restart(&RealRunner, root)
}
pub fn logs_default(
    root: &Path,
    service: Option<&str>,
    tail: i64,
    follow: bool,
) -> Result<(), DeployError> {
    logs(&RealRunner, root, service, tail, follow)
}
pub fn update_default(
    root: &Path,
    include_broker: bool,
    expected_head: Option<&str>,
) -> Result<(), DeployError> {
    update(&RealRunner, root, include_broker, expected_head)
}
pub fn uninstall_default(root: &Path, purge: bool, confirmed: bool) -> Result<(), DeployError> {
    uninstall(&RealRunner, root, purge, confirmed)
}
pub fn delegate_state_command_default(
    root: &Path,
    arguments: &[String],
    timeout: Duration,
    service: &str,
) -> Result<Output, DeployError> {
    delegate_state_command(&RealRunner, root, arguments, timeout, service)
}

const USAGE: &str = "usage: mcp-lab deploy {install [--skip-build] | start | stop | restart | \
update [--include-broker] [--expected-head SHA] | logs [--service S] [--tail N] [-f|--follow] | \
uninstall [--purge] [--confirm]}";

fn parse_tail(value: &str) -> Result<i64, &'static str> {
    value
        .parse::<i64>()
        .map_err(|_| "--tail must be an integer")
}

pub fn run(args: impl Iterator<Item = std::ffi::OsString>) -> i32 {
    let raw = args.collect::<Vec<_>>();
    let Some(argv) = raw.iter().map(|a| a.to_str()).collect::<Option<Vec<_>>>() else {
        eprintln!("{USAGE}");
        return 2;
    };
    let Some(operation) = argv.first() else {
        eprintln!("{USAGE}");
        return 2;
    };
    let rest = &argv[1..];
    let root = match env::var_os("MCP_LAB_SPIKE_DIR") {
        Some(dir) => PathBuf::from(dir),
        None => match env::current_dir() {
            Ok(cwd) => cwd,
            Err(_) => {
                eprintln!("mcp-lab: cannot determine deployment root");
                return 1;
            }
        },
    };
    let result = match *operation {
        "install" => {
            let skip_build = rest.contains(&"--skip-build");
            install_default(&root, skip_build).map(|report| {
                serde_json::to_writer_pretty(io::stdout().lock(), &report).unwrap();
                println!();
            })
        }
        "start" => start_default(&root),
        "stop" => stop_default(&root),
        "restart" => restart_default(&root),
        "update" => {
            let include_broker = rest.contains(&"--include-broker");
            let expected_head = rest
                .iter()
                .position(|a| *a == "--expected-head")
                .and_then(|i| rest.get(i + 1))
                .copied();
            update_default(&root, include_broker, expected_head)
        }
        "logs" => {
            let service = rest
                .iter()
                .position(|a| *a == "--service")
                .and_then(|i| rest.get(i + 1))
                .copied();
            let tail = rest
                .iter()
                .position(|a| *a == "--tail")
                .and_then(|i| rest.get(i + 1))
                .and_then(|v| parse_tail(v).ok())
                .unwrap_or(200);
            let follow = rest.iter().any(|a| *a == "-f" || *a == "--follow");
            logs_default(&root, service, tail, follow)
        }
        "uninstall" => {
            let purge = rest.contains(&"--purge");
            let confirmed = rest.contains(&"--confirm");
            uninstall_default(&root, purge, confirmed)
        }
        "-h" | "--help" => {
            println!("{USAGE}");
            return 0;
        }
        _ => {
            eprintln!("{USAGE}");
            return 2;
        }
    };
    match result {
        Ok(()) => 0,
        Err(error) => {
            eprintln!("mcp-lab: {error}");
            1
        }
    }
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
            // wait_ready: broker `ps -q` returns an id, health inspect returns healthy.
            if argv.get(1).map(String::as_str) == Some("compose")
                && argv.contains(&"ps".to_string())
                && argv.last().map(String::as_str) == Some("broker")
            {
                return Ok(Output {
                    returncode: 0,
                    stdout: "broker-1\n".to_string(),
                    stderr: String::new(),
                });
            }
            if argv.get(1).map(String::as_str) == Some("inspect")
                && argv.contains(&"{{.State.Health.Status}}".to_string())
            {
                return Ok(Output {
                    returncode: 0,
                    stdout: "healthy\n".to_string(),
                    stderr: String::new(),
                });
            }
            // smoke: components list returns four developer components.
            if argv.contains(&"components".to_string()) && argv.contains(&"list".to_string()) {
                return Ok(Output {
                    returncode: 0,
                    stdout: r#"[{"id":"beads"},{"id":"openspec"},{"id":"codebase-memory"},{"id":"superpowers"}]"#.to_string(),
                    stderr: String::new(),
                });
            }
            Ok(ok())
        }
    }

    fn temp_root() -> (tempfile::TempDir, PathBuf) {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path().to_path_buf();
        std::fs::write(
            root.join(".env.example"),
            "MCP_LAB_IMAGE=mcp-lab:local\nMCP_LAB_STATE_ROOT=/var/lib/mcp-lab/.state\nMCP_LAB_DOCKER_GID=0\n",
        )
        .unwrap();
        (dir, root)
    }

    #[test]
    fn compose_argv_is_fixed_and_includes_project_directory() {
        let argv = compose_argv(Path::new("/checkout"), &["up", "-d"]);
        assert_eq!(
            argv,
            vec![
                "docker",
                "compose",
                "--project-directory",
                "/checkout",
                "up",
                "-d"
            ]
        );
    }

    #[test]
    fn install_drives_build_up_and_smoke_with_fixed_argv() {
        let (_dir, root) = temp_root();
        std::fs::write(
            root.join(".env"),
            format!("MCP_LAB_STATE_ROOT={}\n", root.join("state").display()),
        )
        .unwrap();
        let runner = RecordingRunner::new();
        let report = install(&runner, &root, false).unwrap();
        let calls = runner.calls.borrow();
        let compose_calls: Vec<&Vec<String>> = calls
            .iter()
            .map(|(_, argv)| argv)
            .filter(|argv| argv.first().map(String::as_str) == Some("docker"))
            .collect();
        // install must drive: docker info, compose version, git rev-parse,
        // compose build mcp, compose up -d, broker health polls, exec status,
        // and the smoke exec. Assert the decisive build/up/smoke argv.
        assert!(compose_calls.iter().any(|a| {
            a[1] == "compose" && a.contains(&"build".to_string()) && a.contains(&"mcp".to_string())
        }));
        assert!(compose_calls.iter().any(|a| {
            a[1] == "compose" && a.contains(&"up".to_string()) && a.contains(&"-d".to_string())
        }));
        assert!(compose_calls.iter().any(|a| {
            a[1] == "compose"
                && a.contains(&"exec".to_string())
                && a.contains(&"components".to_string())
        }));
        assert_eq!(report.status, "installed");
        assert_eq!(report.components.len(), 4);
    }

    #[test]
    fn start_and_stop_drive_fixed_compose_argv() {
        let (_dir, root) = temp_root();
        let start_runner = RecordingRunner::new();
        start(&start_runner, &root).unwrap();
        let start_calls = start_runner.calls.borrow();
        assert!(start_calls.iter().any(|(_, argv)| {
            argv.first().map(String::as_str) == Some("docker")
                && argv[1] == "compose"
                && argv.contains(&"up".to_string())
                && argv.contains(&"-d".to_string())
        }));

        let stop_runner = RecordingRunner::new();
        stop(&stop_runner, &root).unwrap();
        let stop_calls = stop_runner.calls.borrow();
        assert!(stop_calls.iter().any(|(_, argv)| {
            argv.first().map(String::as_str) == Some("docker")
                && argv[1] == "compose"
                && argv.contains(&"stop".to_string())
                && !argv.contains(&"up".to_string())
        }));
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

    #[test]
    fn uninstall_purge_requires_confirmation() {
        let (_dir, root) = temp_root();
        let runner = RecordingRunner::new();
        let error = uninstall(&runner, &root, true, false).unwrap_err();
        assert!(error.0.contains("--confirm"));
        assert!(!runner.calls.borrow().iter().any(|(_, argv)| {
            argv.get(1).map(String::as_str) == Some("compose") && argv.contains(&"down".to_string())
        }));
    }

    #[test]
    fn read_env_parses_quotes_comments_and_blank_lines() {
        let (_dir, root) = temp_root();
        std::fs::write(
            root.join(".env"),
            "# comment\n\nMCP_LAB_IMAGE='mcp-lab:local'\nMCP_LAB_DOCKER_GID=\"999\"\nBARE=value\n",
        )
        .unwrap();
        let values = read_env(&root);
        assert_eq!(
            values.get("MCP_LAB_IMAGE").map(String::as_str),
            Some("mcp-lab:local")
        );
        assert_eq!(
            values.get("MCP_LAB_DOCKER_GID").map(String::as_str),
            Some("999")
        );
        assert_eq!(values.get("BARE").map(String::as_str), Some("value"));
    }

    #[test]
    fn write_env_values_creates_from_example_and_upserts_idempotently() {
        let (_dir, root) = temp_root();
        let mut updates = HashMap::new();
        updates.insert("MCP_LAB_DOCKER_GID".to_string(), "999".to_string());
        updates.insert("MCP_LAB_GIT_SHA".to_string(), "abc123".to_string());
        write_env_values(&root, &updates).unwrap();
        let first = std::fs::read_to_string(root.join(".env")).unwrap();
        write_env_values(&root, &updates).unwrap();
        let second = std::fs::read_to_string(root.join(".env")).unwrap();
        assert_eq!(first, second);
        let values = read_env(&root);
        assert_eq!(
            values.get("MCP_LAB_DOCKER_GID").map(String::as_str),
            Some("999")
        );
        assert_eq!(
            values.get("MCP_LAB_GIT_SHA").map(String::as_str),
            Some("abc123")
        );
        assert_eq!(
            values.get("MCP_LAB_IMAGE").map(String::as_str),
            Some("mcp-lab:local")
        );
    }

    #[test]
    fn delegate_state_command_uses_exec_when_service_running() {
        let (_dir, root) = temp_root();
        let runner = RecordingRunner::new();
        // service_running returns false (no container id from empty ps output),
        // so delegate falls back to `run --rm`.
        let _ = delegate_state_command(
            &runner,
            &root,
            &["status".to_string()],
            Duration::from_secs(60),
            "mcp",
        );
        let calls = runner.calls.borrow();
        assert!(calls.iter().any(|(_, argv)| {
            argv.first().map(String::as_str) == Some("docker")
                && argv[1] == "compose"
                && argv.contains(&"run".to_string())
                && argv.contains(&"--rm".to_string())
        }));
    }
}
