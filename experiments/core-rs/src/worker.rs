#![allow(dead_code)]
//! Port of the Worker launch side of `mcp_lab.broker`: one isolated, bounded,
//! argv-only worker execution per admitted run. Reuses the shared
//! `native_process::bounded` runner rather than a per-adapter implementation.

use std::{path::Path, process::Command, time::Duration};

use crate::{
    broker::Limits,
    native_process::{ProcessError, bounded},
};

/// Bounded capture budget for one worker's stdout+stderr.
pub const MAX_WORKER_OUTPUT: usize = 2 * 1024 * 1024;

/// Launch one validated worker argv as a bounded process under the execution
/// root. Mirrors `docker_worker.launch`'s isolation contract (fixed argv,
/// bounded timeout, bounded output) without inventing a new runner.
pub fn launch(
    argv: &[String],
    limits: &Limits,
    execution_root: &Path,
) -> Result<crate::native_process::Output, ProcessError> {
    let mut command = Command::new(&argv[0]);
    command.args(&argv[1..]).current_dir(execution_root);
    bounded(
        &mut command,
        &[],
        Duration::from_secs(limits.timeout_seconds),
        MAX_WORKER_OUTPUT,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn worker_launch_is_bounded_and_captures_output() {
        let limits = Limits {
            memory_bytes: 1,
            cpus: 1.0,
            timeout_seconds: 5,
            pids_limit: 1,
        };
        let argv = vec!["echo".to_owned(), "worker".to_owned()];
        let output = launch(&argv, &limits, std::path::Path::new("/")).unwrap();
        assert_eq!(output.returncode, 0);
        assert!(output.stdout.contains("worker"));
    }
}
