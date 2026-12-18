//! Etap 7 TRUE-DOCKER end-to-end Developer Workflow qualification.
//!
//! Drives the full 22-step scenario through a REAL Docker Broker + Worker on a
//! fresh temp project: git repo, workspace registration, project creation, real
//! pinned-Beads store, task creation, agent session, claim, source read, real
//! unified diff, patch submit, SQLite verification, the continuous queue handler
//! (`workflow worker --jobs 0`), real Broker dispatch, Docker Worker test run,
//! result + exact Git tree, independent review, publish preview, local publish to
//! the throwaway repo, published-tree == verified-tree confirmation, task
//! completion, stack restart and persisted-result verification. Repeats the
//! workflow for bad patch, failing tests, unavailable Broker, cancellation,
//! mid-run restart and a concurrent claim of one task.
#![forbid(unsafe_code)]

use super::{Session, file, private};
use rusqlite::Connection;
use serde_json::{Value, json};
use std::{
    fs,
    io::Write,
    os::unix::fs::PermissionsExt,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    thread,
    time::{Duration, Instant},
};

/// Serializes the Docker E2E tests: each spawns a real Broker + Docker Worker
/// and polls the shared Docker daemon, so parallel cargo test threads would
/// otherwise contend and flake. The guard is held for the whole test body.
static DOCKER_E2E_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

/// Acquire the shared Docker E2E guard. A poisoned guard still serializes.
fn docker_e2e_guard() -> std::sync::MutexGuard<'static, ()> {
    DOCKER_E2E_LOCK.lock().unwrap_or_else(|e| e.into_inner())
}

/// Pinned Linux/amd64 `bd` source the test copies into the registry's native
/// dir so the live server's `Pinned::executable` resolves it.
fn pinned_bd() -> Option<PathBuf> {
    let scratch = std::env::var_os("PI_SCRATCH_DIR")?;
    let candidate = Path::new(&scratch).join("native-dl").join("bd");
    candidate.is_file().then_some(candidate)
}

fn docker_ready() -> bool {
    Command::new("docker")
        .arg("info")
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

fn git(repo: &Path, args: &[&str]) -> String {
    let output = Command::new("git")
        .arg("-C")
        .arg(repo)
        .args(args)
        .output()
        .unwrap_or_else(|e| panic!("git {args:?} failed: {e}"));
    assert!(
        output.status.success(),
        "git {args:?} failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    String::from_utf8_lossy(&output.stdout).trim().to_owned()
}

/// A disposable stack: private home, live registry, source repo, pinned bd,
/// provisioned Beads store, real Broker and (optionally) the continuous worker.
struct Stack {
    home: tempfile::TempDir,
    registry: PathBuf,
    socket: PathBuf,
    exec: PathBuf,
    data: PathBuf,
    repo: PathBuf,
    workspace_id: String,
    broker: Option<Child>,
    worker: Option<Child>,
    image: String,
    check: Value,
}

impl Stack {
    fn new(sleep: u32, exit: u32) -> Self {
        let home = tempfile::tempdir_in("/tmp").unwrap();
        private(home.path());
        let registry = home.path().join("registry");
        private(&registry);
        let socket = home.path().join("broker.sock");
        let exec = home.path().join("exec");
        let data = home.path().join("broker-data");
        // Live registry: schema v12 plus one registered workspace and project.
        let db_path = registry.join("state.sqlite3");
        let db = Connection::open(&db_path).unwrap();
        db.execute_batch(include_str!("../../src/registry.sql"))
            .unwrap();
        db.pragma_update(None, "user_version", 12).unwrap();
        let workspace_id = uuid::Uuid::new_v4().to_string();
        let project_id = uuid::Uuid::new_v4().to_string();
        let repo = home.path().join("sources").join("demo");
        fs::create_dir_all(&repo).unwrap();
        file(&repo.join("README.md"), "# Demo\nline one\nline two\n");
        git(&repo, &["init", "-q"]);
        git(&repo, &["add", "README.md"]);
        git(
            &repo,
            &[
                "-c",
                "user.name=E2E",
                "-c",
                "user.email=e2e@example.invalid",
                "commit",
                "-q",
                "-m",
                "base",
            ],
        );
        db.execute(
            "INSERT INTO workspaces(id,name,name_key,root_path,created_at) VALUES (?1,'Demo','demo',?2,'2026-01-01')",
            rusqlite::params![workspace_id, repo.to_str().unwrap()],
        )
        .unwrap();
        db.execute(
            "INSERT INTO projects(id,name,workspace_id) VALUES (?1,'Demo',?2)",
            rusqlite::params![project_id, workspace_id],
        )
        .unwrap();
        drop(db);
        fs::set_permissions(&db_path, fs::Permissions::from_mode(0o600)).unwrap();
        // Maintenance lock the live observer requires beside the registry.
        file(&home.path().join("registry.maintenance.lock"), []);
        // Pinned bd into the registry native dir so the live server resolves it.
        let bd = pinned_bd().expect("pinned bd unavailable for TRUE-DOCKER e2e");
        private(&registry.join("native"));
        let bd_dst = registry.join("native").join("bd");
        fs::copy(&bd, &bd_dst).unwrap();
        fs::set_permissions(&bd_dst, fs::Permissions::from_mode(0o500)).unwrap();
        // Real Beads store for the workspace, provisioned with the pinned bd.
        let store = registry.join("beads").join(&workspace_id);
        private(&registry.join("beads"));
        fs::create_dir(&store).unwrap();
        fs::set_permissions(&store, fs::Permissions::from_mode(0o700)).unwrap();
        let init = Command::new(&bd_dst)
            .args([
                "init",
                "--quiet",
                "--stealth",
                "--skip-agents",
                "--skip-hooks",
                "--non-interactive",
                "--init-if-missing",
                "--prefix",
                "ml",
            ])
            .env("BEADS_DIR", &store)
            .current_dir(&store)
            .output()
            .unwrap();
        assert!(
            init.status.success(),
            "beads init failed: {}",
            String::from_utf8_lossy(&init.stderr)
        );
        // bd 1.4.0 does not persist --prefix; declare it like the owner path.
        let cfg = fs::read_to_string(store.join("config.yaml")).unwrap();
        if !cfg
            .lines()
            .any(|l| l.trim_start().starts_with("issue-prefix:"))
        {
            fs::write(
                store.join("config.yaml"),
                format!("{cfg}\nissue-prefix: \"ml\"\n"),
            )
            .unwrap();
        }
        let image = std::env::var("MCP_LAB_E2E_IMAGE").expect("missing production image");
        let check = if sleep > 0 {
            json!(["/usr/bin/sleep", sleep.to_string()])
        } else if exit != 0 {
            json!(["/usr/bin/false"])
        } else {
            json!(["/usr/bin/grep", "-q", "E2E PATCH", "README.md"])
        };
        Self {
            home,
            registry,
            socket,
            exec,
            data,
            repo,
            workspace_id,
            broker: None,
            worker: None,
            image,
            check,
        }
    }

    fn start_broker(&mut self) {
        let child = Command::new(env!("CARGO_BIN_EXE_mcp-lab-core-spike"))
            .args([
                "broker",
                "run",
                "--socket",
                self.socket.to_str().unwrap(),
                "--execution-root",
                self.exec.to_str().unwrap(),
                "--data-dir",
                self.data.to_str().unwrap(),
                "--max-concurrent-workers",
                "1",
                "--image",
                &self.image,
            ])
            .env("MCP_LAB_EXECUTION_MODE", "broker")
            .env("PATH", "/usr/bin:/bin")
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        self.broker = Some(child);
        let deadline = Instant::now() + Duration::from_secs(30);
        while !self.socket.exists() && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(20));
        }
        assert!(self.socket.exists(), "broker socket was not bound");
    }

    fn start_worker(&mut self, stdin: bool) {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_mcp-lab-core-spike"));
        cmd.args([
            "workflow",
            "worker",
            "--jobs",
            "0",
            "--worker-image",
            &self.image,
        ])
        .env("MCP_LAB_PROJECTS_ROOT", self.home.path().join("sources"))
        .env("MCP_LAB_DEFAULT_TEST_PROFILE", "e2e")
        .env(
            "MCP_LAB_TEST_PROFILES_JSON",
            json!({"e2e":{"worker_image":self.image,"check":self.check}}).to_string(),
        )
        .env("MCP_LAB_STATE_DIR", &self.registry)
        .env("MCP_LAB_BROKER_SOCKET", &self.socket)
        .env("MCP_LAB_EXECUTION_ROOT", &self.exec)
        .env("PATH", "/usr/bin:/bin")
        .stdout(Stdio::null())
        .stderr(Stdio::null());
        if stdin {
            cmd.stdin(Stdio::piped());
        } else {
            cmd.stdin(Stdio::null());
        }
        self.worker = Some(cmd.spawn().unwrap());
    }

    fn session(&self) -> Session {
        let mut cmd = Session::command();
        cmd.env("HOME", self.home.path())
            .env("MCP_LAB_STATE_DIR", &self.registry)
            .env("MCP_LAB_BROKER_SOCKET", &self.socket)
            .env("MCP_LAB_PROJECTS_ROOT", self.home.path().join("sources"))
            .args(["server", "run", "--live-writable"]);
        Session::connect(cmd, &[], true)
    }

    /// Create a task in the native store and return its deterministic id.
    fn create_task(&self, s: &mut Session, key: &str) -> String {
        let created = self.call(
            s,
            "dev_task_create",
            json!({"workspace_id": self.workspace_id, "title": "E2E", "description": "d",
                   "idempotency_key": key}),
        );
        created["task"]["id"].as_str().unwrap().to_owned()
    }
    fn call(&self, s: &mut Session, name: &str, args: Value) -> Value {
        let reply = s.call(name, args);
        let result = &reply["result"];
        assert!(result["isError"] != true, "{name} refused: {reply}");
        result["structuredContent"].clone()
    }

    fn run_status(&self, run_id: &str) -> String {
        let db = Connection::open(self.registry.join("state.sqlite3")).unwrap();
        db.query_row(
            "SELECT status FROM workflow_runs WHERE id=?1",
            [run_id],
            |r| r.get(0),
        )
        .unwrap()
    }

    fn current_attempt(&self, run_id: &str) -> String {
        let db = Connection::open(self.registry.join("state.sqlite3")).unwrap();
        db.query_row(
            "SELECT attempt_id FROM workflow_runs WHERE id=?1",
            [run_id],
            |r| r.get(0),
        )
        .unwrap()
    }

    fn attempt_count(&self, run_id: &str) -> i64 {
        let db = Connection::open(self.registry.join("state.sqlite3")).unwrap();
        db.query_row(
            "SELECT json_array_length(payload,'$.attempts') FROM workflow_runs WHERE id=?1",
            [run_id],
            |r| r.get(0),
        )
        .unwrap()
    }
    /// Real unified diff of a tracked-file edit, then revert the worktree.
    fn prepare_patch(&self) -> String {
        let readme = self.repo.join("README.md");
        fs::write(&readme, "# Demo\nline one\nline two\nE2E PATCH\n").unwrap();
        let mut patch = git(&self.repo, &["diff", "--no-color", "--", "README.md"]);
        if !patch.ends_with('\n') {
            patch.push('\n');
        }
        git(&self.repo, &["checkout", "--", "README.md"]);
        assert!(patch.contains("E2E PATCH"), "patch lacks the edit: {patch}");
        patch
    }

    /// Tree the workspace yields after applying the patch to HEAD in a temp index.
    fn expected_tree(&self, patch: &str) -> String {
        let index = self.home.path().join("publish-index");
        let seed = Command::new("git")
            .args(["-C", self.repo.to_str().unwrap(), "read-tree", "HEAD"])
            .env("GIT_INDEX_FILE", &index)
            .output()
            .unwrap();
        assert!(seed.status.success(), "index seed failed");
        let apply = Command::new("git")
            .args([
                "-C",
                self.repo.to_str().unwrap(),
                "apply",
                "--cached",
                "-p1",
                "-",
            ])
            .env("GIT_INDEX_FILE", &index)
            .stdin(Stdio::piped())
            .spawn()
            .unwrap();
        apply
            .stdin
            .as_ref()
            .unwrap()
            .write_all(patch.as_bytes())
            .unwrap();
        let out = apply.wait_with_output().unwrap();
        assert!(
            out.status.success(),
            "patch apply failed: stdout={} stderr={}",
            String::from_utf8_lossy(&out.stdout),
            String::from_utf8_lossy(&out.stderr)
        );
        let tree = Command::new("git")
            .args(["-C", self.repo.to_str().unwrap(), "write-tree"])
            .env("GIT_INDEX_FILE", &index)
            .output()
            .unwrap();
        assert!(tree.status.success(), "write-tree failed");
        let _ = fs::remove_file(&index);
        String::from_utf8_lossy(&tree.stdout).trim().to_owned()
    }
}

impl Drop for Stack {
    fn drop(&mut self) {
        for child in [&mut self.broker, &mut self.worker].into_iter().flatten() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

fn wait_for_status(stack: &Stack, run_id: &str, wanted: &[&str]) -> String {
    let deadline = Instant::now() + Duration::from_secs(180);
    loop {
        let status = stack.run_status(run_id);
        if wanted.contains(&status.as_str()) {
            return status;
        }
        assert!(
            Instant::now() < deadline,
            "run never reached {wanted:?}: {status}"
        );
        thread::sleep(Duration::from_millis(100));
    }
}

/// The full 22-step TRUE-DOCKER happy path.
#[test]
#[ignore = "requires the Docker E2E job"]
fn e2e_true_docker_workflow() {
    let _guard = docker_e2e_guard();
    assert!(docker_ready());
    // Independently compute the expected tree. Only the patch reaches the worker.
    let mut stack = Stack::new(0, 0);
    let patch = stack.prepare_patch();
    let tree = stack.expected_tree(&patch);

    let mut s = stack.session();
    // Step 1-3: repo, workspace and project already registered by Stack::new.
    // Step 4: real Beads store provisioned by Stack::new.
    // Step 5: create task in the native store.
    let created = stack.call(
        &mut s,
        "dev_task_create",
        json!({"workspace_id": stack.workspace_id, "title": "E2E task",
               "description": "true docker", "idempotency_key": "e2e-key-0001"}),
    );
    assert_eq!(created["created"], true, "{created}");
    let task_id = created["task"]["id"].as_str().unwrap().to_owned();
    // Step 6: open an agent session.
    stack.call(&mut s, "dev_session_open", json!({}));
    // Step 7: claim the task.
    let claimed = stack.call(
        &mut s,
        "dev_claim",
        json!({"task_id": task_id, "workspace_id": stack.workspace_id, "agent_id": "e2e-agent"}),
    );
    let run_id = claimed["run_id"].as_str().unwrap().to_owned();
    assert_eq!(claimed["task"]["status"], "in_progress", "{claimed}");
    stack.call(
        &mut s,
        "dev_heartbeat",
        json!({"run_id":run_id,"attempt_id":claimed["attempt_id"]}),
    );
    // Step 8: read a source file.
    let read = stack.call(
        &mut s,
        "dev_read_file",
        json!({"workspace_id": stack.workspace_id, "path": "README.md"}),
    );
    assert!(
        read["content"].as_str().unwrap().contains("line one"),
        "{read}"
    );
    // Step 9-10: submit the real unified diff prepared from the source repository.
    stack.call(
        &mut s,
        "dev_submit_patch",
        json!({"run_id": run_id, "attempt_id": claimed["attempt_id"], "patch": patch}),
    );
    // Step 11: verify the run exists in SQLite after patch submission.
    assert_eq!(stack.run_status(&run_id), "submitted");
    // Step 12-14: continuous queue handler dispatches to the real Broker, which
    // runs the Docker Worker. Start the broker, then the worker.
    stack.start_broker();
    stack.start_worker(false);
    // Step 15: wait for the verified result.
    let status = wait_for_status(&stack, &run_id, &["verified", "failed"]);
    assert_eq!(status, "verified", "run did not verify: {status}");
    let attempt = stack.current_attempt(&run_id);
    // Step 16: independent review of the verified tree.
    let review = stack.call(
        &mut s,
        "dev_review",
        json!({"run_id": run_id, "attempt_id": attempt}),
    );
    assert_eq!(review["decision"], "approved", "{review}");
    assert_eq!(review["verified_tree"], tree, "{review}");
    // Step 17: publish preview.
    let preview = stack.call(&mut s, "dev_publish_preview", json!({"run_id": run_id}));
    assert_eq!(preview["preview"], true, "{preview}");
    // Step 18: publish to the throwaway repo (candidate branch on the workspace).
    let published = stack.call(
        &mut s,
        "dev_publish_local",
        json!({"run_id": run_id, "attempt_id": attempt, "confirmed": true}),
    );
    assert_eq!(published["published"], "local", "{published}");
    // Step 19: published tree equals the verified tree.
    let branch = published["branch"].as_str().unwrap();
    let published_tree = git(&stack.repo, &["rev-parse", &format!("{branch}^{{tree}}")]);
    assert_eq!(published_tree, tree, "published tree != verified tree");
    // Step 20: complete the run.
    let done = stack.call(
        &mut s,
        "dev_complete",
        json!({"run_id": run_id, "attempt_id": attempt}),
    );
    assert_eq!(done["status"], "completed", "{done}");
    // Step 21-22: restart the broker and verify persisted results + history.
    if let Some(mut c) = stack.broker.take() {
        let _ = c.kill();
        let _ = c.wait();
    }
    stack.start_broker();
    let results = stack.call(&mut s, "dev_results", json!({"run_id": run_id}));
    assert!(results.is_object(), "{results}");
    let db = Connection::open(stack.registry.join("state.sqlite3")).unwrap();
    let status: String = db
        .query_row(
            "SELECT status FROM workflow_runs WHERE id=?1",
            [&run_id],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(status, "completed");
    let events: i64 = db
        .query_row(
            "SELECT count(*) FROM workflow_events WHERE run_id=?1",
            [&run_id],
            |r| r.get(0),
        )
        .unwrap();
    assert!(events >= 3, "history too short: {events}");
}

/// Bad patch: the worker verifies, review approves, but local publish fails.
#[test]
#[ignore = "requires the Docker E2E job"]
fn e2e_true_docker_bad_patch() {
    let _guard = docker_e2e_guard();
    assert!(docker_ready());
    let bad = "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n@@ -1,1 +1,2 @@\n-MISSING CONTEXT LINE\n+added line\n";

    let mut stack = Stack::new(0, 0);
    let mut s = stack.session();
    let task_id = stack.create_task(&mut s, "e2e-bad-0001");
    stack.call(&mut s, "dev_session_open", json!({}));
    let claimed = stack.call(
        &mut s,
        "dev_claim",
        json!({"task_id": task_id, "workspace_id": stack.workspace_id}),
    );
    let run_id = claimed["run_id"].as_str().unwrap().to_owned();
    stack.call(
        &mut s,
        "dev_submit_patch",
        json!({"run_id": run_id, "attempt_id": claimed["attempt_id"], "patch": bad}),
    );
    stack.start_broker();
    stack.start_worker(false);
    let status = wait_for_status(&stack, &run_id, &["verified", "failed"]);
    assert_eq!(status, "failed");
    let attempt = stack.current_attempt(&run_id);
    let reply = s.call(
        "dev_publish_local",
        json!({"run_id": run_id, "attempt_id": attempt, "confirmed": true}),
    );
    assert_eq!(
        reply["result"]["isError"], true,
        "bad patch published: {reply}"
    );
}

/// Failing tests: the worker exits non-zero, so the run fails and review refuses.
#[test]
#[ignore = "requires the Docker E2E job"]
fn e2e_true_docker_failing_tests() {
    let _guard = docker_e2e_guard();
    assert!(docker_ready());
    let mut stack = Stack::new(0, 1);
    let patch = stack.prepare_patch();

    let mut s = stack.session();
    let task_id = stack.create_task(&mut s, "e2e-fail-0001");
    stack.call(&mut s, "dev_session_open", json!({}));
    let claimed = stack.call(
        &mut s,
        "dev_claim",
        json!({"task_id": task_id, "workspace_id": stack.workspace_id}),
    );
    let run_id = claimed["run_id"].as_str().unwrap().to_owned();
    stack.call(
        &mut s,
        "dev_submit_patch",
        json!({"run_id": run_id, "attempt_id": claimed["attempt_id"], "patch": patch}),
    );
    stack.start_broker();
    stack.start_worker(false);
    let status = wait_for_status(&stack, &run_id, &["failed", "verified"]);
    assert_eq!(status, "failed");
    let attempt = stack.current_attempt(&run_id);
    let reply = s.call(
        "dev_review",
        json!({"run_id": run_id, "attempt_id": attempt}),
    );
    assert_eq!(
        reply["result"]["isError"], true,
        "review accepted a failed run: {reply}"
    );
}

/// Unavailable Broker: the worker's transport dispatch fails and the run is failed.
#[test]
#[ignore = "requires the Docker E2E job"]
fn e2e_true_docker_unavailable_broker() {
    let _guard = docker_e2e_guard();
    assert!(docker_ready());
    let mut stack = Stack::new(0, 0);
    let patch = stack.prepare_patch();

    // No broker started.
    let mut s = stack.session();
    let task_id = stack.create_task(&mut s, "e2e-nb-0001");
    stack.call(&mut s, "dev_session_open", json!({}));
    let claimed = stack.call(
        &mut s,
        "dev_claim",
        json!({"task_id": task_id, "workspace_id": stack.workspace_id}),
    );
    let run_id = claimed["run_id"].as_str().unwrap().to_owned();
    stack.call(
        &mut s,
        "dev_submit_patch",
        json!({"run_id": run_id, "attempt_id": claimed["attempt_id"], "patch": patch}),
    );
    stack.start_worker(false);
    let status = wait_for_status(&stack, &run_id, &["failed", "verified"]);
    assert_eq!(status, "failed");
    let db = Connection::open(stack.registry.join("state.sqlite3")).unwrap();
    let error: String = db
        .query_row(
            "SELECT json_extract(payload,'$.error') FROM workflow_runs WHERE id=?1",
            [&run_id],
            |r| r.get(0),
        )
        .unwrap();
    assert!(
        error.contains("No such file") || error.contains("broker") || error.contains("connection"),
        "{error}"
    );
}

fn wait_for_container(id: &str) {
    let deadline = Instant::now() + Duration::from_secs(30);
    loop {
        let out = Command::new("docker")
            .args([
                "ps",
                "--no-trunc",
                "--filter",
                "name=mcp-lab-worker-",
                "--format",
                "{{.Command}}",
            ])
            .output()
            .unwrap();
        assert!(out.status.success());
        if String::from_utf8_lossy(&out.stdout).contains(id) {
            return;
        }
        assert!(Instant::now() < deadline, "no Docker worker for {id}");
        thread::sleep(Duration::from_millis(100));
    }
}
/// Cancellation: SIGINT-equivalent stdin close stops the worker mid-run.
#[test]
#[ignore = "requires the Docker E2E job"]
fn e2e_true_docker_cancellation() {
    let _guard = docker_e2e_guard();
    assert!(docker_ready());
    let mut stack = Stack::new(30, 0);
    let patch = stack.prepare_patch();

    let mut s = stack.session();
    let task_id = stack.create_task(&mut s, "e2e-cancel-0001");
    stack.call(&mut s, "dev_session_open", json!({}));
    let claimed = stack.call(
        &mut s,
        "dev_claim",
        json!({"task_id": task_id, "workspace_id": stack.workspace_id}),
    );
    let run_id = claimed["run_id"].as_str().unwrap().to_owned();
    stack.call(
        &mut s,
        "dev_submit_patch",
        json!({"run_id": run_id, "attempt_id": claimed["attempt_id"], "patch": patch}),
    );
    stack.start_broker();
    stack.start_worker(true);
    // Wait until the worker is dispatched and sleeping, then close its stdin
    // to signal the coordinator to stop and cancel the in-flight worker.
    wait_for_container(&run_id);
    if let Some(child) = stack.worker.as_mut() {
        child.stdin.take();
    }
    let status = wait_for_status(&stack, &run_id, &["cancelled", "verified", "failed"]);
    assert_eq!(status, "cancelled");
}

/// Mid-run restart: kill the worker mid-run; the restarted worker recovers it.
#[test]
#[ignore = "requires the Docker E2E job"]
fn e2e_true_docker_midrun_restart() {
    let _guard = docker_e2e_guard();
    assert!(docker_ready());

    let mut stack = Stack::new(5, 0);
    let mut s = stack.session();
    let task_id = stack.create_task(&mut s, "e2e-restart-0001");
    stack.call(&mut s, "dev_session_open", json!({}));
    let claimed = stack.call(
        &mut s,
        "dev_claim",
        json!({"task_id": task_id, "workspace_id": stack.workspace_id}),
    );
    let run_id = claimed["run_id"].as_str().unwrap().to_owned();
    let patch = stack.prepare_patch();
    stack.call(
        &mut s,
        "dev_submit_patch",
        json!({"run_id":run_id,"attempt_id":claimed["attempt_id"],"patch":patch}),
    );
    stack.start_broker();
    stack.start_worker(false);
    // Kill the coordinator once the worker is dispatched and sleeping.
    wait_for_container(&run_id);
    if let Some(child) = stack.worker.as_mut() {
        let _ = child.kill();
        let _ = child.wait();
    }
    stack.worker = None;
    // Restart the continuous worker; it must recover the running run.
    stack.start_worker(false);
    let status = wait_for_status(&stack, &run_id, &["verified", "failed"]);
    assert_eq!(
        status,
        "verified",
        "{}",
        Connection::open(stack.registry.join("state.sqlite3"))
            .unwrap()
            .query_row(
                "SELECT payload FROM workflow_runs WHERE id=?1",
                [&run_id],
                |r| r.get::<_, String>(0)
            )
            .unwrap()
    );
    assert!(
        stack.attempt_count(&run_id) >= 4,
        "restart did not add an attempt"
    );
}

/// Concurrent claim of one task: exactly one agent wins the native Beads lease.
#[test]
#[ignore = "requires the Docker E2E job"]
fn e2e_true_docker_concurrent_claim() {
    let _guard = docker_e2e_guard();
    assert!(docker_ready());
    let stack = Stack::new(0, 0);
    let mut a = stack.session();
    let mut b = stack.session();
    let task_id = stack.create_task(&mut a, "e2e-race-0001");
    let barrier = std::sync::Barrier::new(2);
    let (ra, rb) = thread::scope(|scope| {
        let ha = scope.spawn(|| {
            barrier.wait();
            a.call(
                "dev_claim",
                json!({"task_id": task_id, "workspace_id": stack.workspace_id}),
            )
        });
        let hb = scope.spawn(|| {
            barrier.wait();
            b.call(
                "dev_claim",
                json!({"task_id": task_id, "workspace_id": stack.workspace_id}),
            )
        });
        (ha.join().unwrap(), hb.join().unwrap())
    });
    let ok = |v: &Value| v["result"]["isError"] != true;
    assert_ne!(ok(&ra), ok(&rb), "both or neither claimed: {ra} / {rb}");
}
