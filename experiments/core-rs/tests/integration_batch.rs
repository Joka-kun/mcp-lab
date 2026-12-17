//! Exercise the real read-only v12 operator boundary and an isolated Git index.
use rusqlite::{Connection, params};
use serde_json::{Value, json};
use std::{fs, os::unix::fs::PermissionsExt, path::Path, process::Command};

fn git(root: &Path, args: &[&str]) -> String {
    let out = Command::new("/usr/bin/git")
        .current_dir(root)
        .env_clear()
        .env("PATH", "/usr/bin:/bin")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .args([
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
        ])
        .args(args)
        .output()
        .unwrap();
    assert!(out.status.success(), "{:?}", out.stderr);
    String::from_utf8(out.stdout).unwrap()
}

#[test]
fn automatic_batch_is_bound_to_current_approved_results() {
    let tmp = tempfile::tempdir().unwrap();
    let dir = tmp.path();
    let registry = dir.join("registry");
    let repo = dir.join("repo");
    fs::create_dir(&registry).unwrap();
    fs::create_dir(&repo).unwrap();
    for p in [dir, &registry] {
        fs::set_permissions(p, fs::Permissions::from_mode(0o700)).unwrap();
    }
    let lock = dir.join("registry.maintenance.lock");
    fs::write(&lock, []).unwrap();
    let path = registry.join("state.sqlite3");
    let db = Connection::open(&path).unwrap();
    for p in [lock, path] {
        fs::set_permissions(p, fs::Permissions::from_mode(0o600)).unwrap();
    }
    db.execute_batch("PRAGMA user_version=12; CREATE TABLE workspaces(id TEXT PRIMARY KEY,root_path TEXT,name_key TEXT); CREATE TABLE workflow_runs(id TEXT PRIMARY KEY,status TEXT,payload TEXT,attempt_id TEXT);").unwrap();
    let ws = "a0000000-0000-4000-8000-000000000001";
    db.execute(
        "INSERT INTO workspaces VALUES(?1,?2,'repo')",
        params![ws, repo.to_str().unwrap()],
    )
    .unwrap();
    git(&repo, &["init", "-q"]);
    git(&repo, &["commit", "--allow-empty", "-qm", "base"]);
    let base = git(&repo, &["rev-parse", "HEAD"]);
    let run = || {
        Command::new(env!("CARGO_BIN_EXE_mcp-lab-core-spike"))
            .env_clear()
            .env("MCP_LAB_STATE_DIR", &registry)
            .env("MCP_LAB_PROJECTS_ROOT", dir)
            .args(["workflow", "integrate", ws])
            .output()
            .unwrap()
    };
    let mut receipts = vec![];
    for (n, name, text) in [
        (1, "one", "first"),
        (2, "two", "second"),
        (3, "one", "first"),
        (4, "one", "conflict"),
    ] {
        fs::write(repo.join(name), text).unwrap();
        git(&repo, &["add", name]);
        let patch = git(&repo, &["diff", "--cached", "--full-index"]);
        let tree = git(&repo, &["write-tree"]);
        git(&repo, &["reset", "-q", "HEAD", "--", name]);
        fs::remove_file(repo.join(name)).unwrap();
        let rid = format!("{n:032x}");
        let value = json!({"id":rid,"workspace_id":ws,"workspace_path":repo,"base_commit":base.trim(),"beads_task":format!("lab-{n}"),"status":"verified","review":{"decision":"approved","verified_tree":tree.trim()},"attempts":[{"id":"attempt","patch":patch,"verified_tree":tree.trim(),"check_exit_code":0}]});
        receipts.push(value);
    }
    let save = |v: &Value| {
        db.execute(
            "INSERT OR REPLACE INTO workflow_runs VALUES(?1,'verified',?2,'attempt')",
            params![v["id"].as_str(), v.to_string()],
        )
        .unwrap();
    };
    save(&receipts[0]);
    assert!(!run().status.success());
    save(&receipts[1]);
    fs::write(repo.join("user"), "preserve").unwrap();
    git(&repo, &["add", "user"]);
    let index = git(&repo, &["write-tree"]);
    let check = || {
        let result = run();
        assert!(
            result.status.success(),
            "{}",
            String::from_utf8_lossy(&result.stderr)
        );
        serde_json::from_slice::<Value>(&result.stdout).unwrap()
    };
    let first = check();
    assert_eq!(first["verified"], false);
    for name in ["one", "two"] {
        assert!(
            first["patch"]
                .as_str()
                .unwrap()
                .contains(&format!("b/{name}"))
        );
    }
    save(&receipts[2]);
    let duplicate = check();
    assert_eq!(first["proposed_tree"], duplicate["proposed_tree"]);
    assert_eq!(duplicate["sources"].as_array().unwrap().len(), 3);
    for field in ["review", "result_sha256", "project_id"] {
        let mut bad = receipts[2].clone();
        if field == "review" {
            bad["review"]["verified_tree"] = json!("wrong")
        } else {
            bad[field] = json!("wrong")
        }
        save(&bad);
        assert!(!run().status.success(), "{field}");
    }
    save(&receipts[2]);
    save(&receipts[3]);
    assert!(!run().status.success());
    assert_eq!(git(&repo, &["write-tree"]), index);
    assert_eq!(fs::read_to_string(repo.join("user")).unwrap(), "preserve");
    assert!(!repo.join("one").exists());
    db.execute(
        "DELETE FROM workflow_runs WHERE id=?1",
        [receipts[3]["id"].as_str()],
    )
    .unwrap();
    git(&repo, &["commit", "-qm", "moved"]);
    assert!(!run().status.success());
}
