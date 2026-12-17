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
    path::{Path, PathBuf},
    process::Command,
    time::Duration,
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
}
