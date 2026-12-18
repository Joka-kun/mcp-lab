use super::*;
use rusqlite::{Connection, params};
use std::{collections::BTreeMap, os::unix::fs::MetadataExt, path::PathBuf};
pub(super) const WRITE: &str = "workspace-fixture-write.sqlite3";
pub(super) const PROFILES: [(&str, &[&str]); 3] = [
    ("full", &[]),
    ("read_only", &["--read-only"]),
    ("project_management", &["--project-management"]),
];
fn git(dir: &Path, args: &[&str]) {
    assert!(
        Command::new("/usr/bin/timeout")
            .args([
                "15",
                "/usr/bin/git",
                "-c",
                "user.name=CI",
                "-c",
                "user.email=ci@example.org"
            ])
            .args(args)
            .current_dir(dir)
            .env_clear()
            .env("PATH", "/usr/bin:/bin")
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .status()
            .unwrap()
            .success()
    );
}
pub(super) fn seed(root: &Path) -> Value {
    private(root);
    private(&root.join("beads"));
    let mut workspaces = vec![];
    let mut projects = vec![];
    let db = Connection::open(root.join(WRITE)).unwrap();
    db.execute_batch("PRAGMA user_version=12;").unwrap();
    db.execute_batch(include_str!("fixture.sql")).unwrap();
    for (i, (name, key, mode, repo, remote)) in [
        ("alpha", "alpha", "local", None, None),
        ("Beta", "beta", "github", Some("example/remote"), None),
        (
            "Zeta \"Y\"",
            "zeta",
            "hybrid",
            Some("example/linked"),
            Some("upstream"),
        ),
    ]
    .into_iter()
    .enumerate()
    {
        let id = format!("0000000{i}-0000-4000-8000-00000000000{i}");
        let path = root.join(name);
        private(&path);
        git(&path, &["init", "-q"]);
        file(
            &path.join("README.md"),
            format!("# {name}\nfn main() {{}}\n"),
        );
        git(&path, &["add", "."]);
        git(&path, &["commit", "-qm", "init"]);
        if i == 1 {
            git(
                &path,
                &[
                    "remote",
                    "add",
                    "upstream",
                    "https://github.com/example/linked.git",
                ],
            );
        }
        let beads = root.join("beads").join(&id);
        private(&beads);
        file(&beads.join("config.yaml"), "issue-prefix: mcp\n");
        let tasks: Vec<_> = ["mcp-1", "mcp-2"]
            .into_iter()
            .map(|id| {
                json!({"id":id,"title":"seed","status":"open","priority":2,
                "issue_type":"task","assignee":"","description":"","notes":"",
                "dependencies":[],"dependents":[]})
            })
            .collect();
        file(
            &beads.join("issues.json"),
            serde_json::to_vec(&tasks).unwrap(),
        );
        let change = path.join("openspec/changes/seed-change");
        private(&change);
        private(&path.join("openspec/specs/seed-cap"));
        file(&change.join(".openspec.yaml"), "seed: true\n");
        let date = "2024-01-01T00:00:00Z";
        db.execute(
            "INSERT INTO workspaces VALUES(?,?,?,?,?)",
            params![id, name, name.to_lowercase(), path.to_str(), date],
        )
        .unwrap();
        let pid = format!("p-{key}");
        let title = if i == 2 {
            "Zeta-proj".to_owned()
        } else {
            format!("{name}-proj")
        };
        db.execute(
            "INSERT INTO projects VALUES(?,?,?,?,?)",
            params![pid, title, id, repo, remote],
        )
        .unwrap();
        workspaces.push(json!({"id":id,"label":format!("{name} [{}]",&id[..8]),"name":name,"path":path,"created_at":date}));
        projects.push(json!({"id":pid,"name":title,"mode":mode,"workspace_id":id,"path":path,"repository":repo,"remote":remote}));
    }
    let alpha = &workspaces[0]["id"];
    db.execute(
        "INSERT INTO workflow_runs VALUES('abcdef0123456789abcdef0123456789','queued',NULL,?)",
        [json!({"workspace_id":alpha}).to_string()],
    )
    .unwrap();
    drop(db);
    fs::set_permissions(root.join(WRITE), fs::Permissions::from_mode(0o600)).unwrap();
    fs::copy(root.join(WRITE), root.join("workspace-snapshot.sqlite3")).unwrap();
    json!({"workspace_list":{"result":workspaces},"project_list":{"result":projects},"workspace_migration_status":{"status":"not migrated","workspace_id":alpha}})
}

#[derive(PartialEq)]
struct Entry {
    mode: u32,
    mtime: (i64, i64),
    links: u64,
    size: u64,
    data: Vec<u8>,
}
type Snapshot = BTreeMap<PathBuf, Entry>;
fn snapshot(root: &Path) -> Snapshot {
    let mut files = Snapshot::new();
    let mut pending = vec![root.to_owned()];
    while let Some(dir) = pending.pop() {
        for entry in fs::read_dir(dir).unwrap() {
            let path = entry.unwrap().path();
            let m = fs::symlink_metadata(&path).unwrap();
            if m.is_dir() {
                pending.push(path.clone());
            }
            let data = if m.is_file() {
                fs::read(&path).unwrap()
            } else {
                vec![]
            };
            files.insert(
                path.strip_prefix(root).unwrap().to_owned(),
                Entry {
                    mode: m.mode(),
                    mtime: (m.mtime(), m.mtime_nsec()),
                    links: m.nlink(),
                    size: m.len(),
                    data,
                },
            );
        }
    }
    files
}
fn beads_mutation(name: &str, before: &Snapshot, after: &Snapshot, reply: &Value) {
    use sha2::{Digest, Sha256};
    let store = Path::new("beads/00000000-0000-4000-8000-000000000000");
    let issues = store.join("issues.json");
    assert!(
        before.keys().eq(after.keys()),
        "unexpected path change: {name}"
    );
    for (path, entry) in before {
        let current = &after[path];
        if path == store || path == &issues {
            // Atomic replacement may change directory metadata and file size/mtime.
            assert_eq!(entry.mode, current.mode);
            assert_eq!(entry.links, current.links);
        } else {
            assert!(entry == current, "unexpected change: {name}/{path:?}");
        }
    }
    let mut expected: Vec<Value> = serde_json::from_slice(&before[&issues].data).unwrap();
    let actual: Vec<Value> = serde_json::from_slice(&after[&issues].data).unwrap();
    let receipt = &reply["result"]["structuredContent"];
    match name {
        "dev_task_create" => {
            let hash: String = Sha256::digest(b"matrix-create-1")[..8]
                .iter()
                .map(|b| format!("{b:02x}"))
                .collect();
            let id = format!("mcp-{hash}");
            assert_eq!(receipt["created"], true);
            assert_eq!(receipt["task"]["id"], id);
            expected.push(json!({"id":id,"title":"t","status":"open","priority":2,
                "issue_type":"task","assignee":"","description":"d","notes":"",
                "dependencies":[],"dependents":[]}));
        }
        "dev_task_update" => {
            assert_eq!(receipt["changed"], true);
            expected[0]["title"] = json!("updated");
        }
        "dev_task_complete" => {
            assert_eq!(receipt["changed"], true);
            expected[0]["status"] = json!("closed");
            expected[0]["notes"] = json!("r");
        }
        "dev_task_dependency" => {
            assert_eq!(receipt["changed"], true);
            expected[0]["dependencies"] = json!([{"id":"mcp-2","dependency_type":"blocks"}]);
            expected[1]["dependents"] = json!([{"id":"mcp-1","dependency_type":"blocks"}]);
        }
        _ => unreachable!(),
    }
    assert_ne!(before[&issues].data, after[&issues].data);
    assert_eq!(actual, expected, "incorrect Beads state: {name}");
}

fn validates(v: &Value, s: &Value, root: &Value) -> bool {
    if let Some(key) = s["$ref"].as_str() {
        let schema = root
            .pointer(key.strip_prefix('#').unwrap())
            .expect("unresolved schema reference");
        return validates(v, schema, root);
    }
    if let Some(choices) = s["anyOf"].as_array() {
        return choices.iter().any(|c| validates(v, c, root));
    }
    let type_ok = match s["type"].as_str() {
        None => true,
        Some("object") => v.is_object(),
        Some("array") => v.is_array(),
        Some("string") => v.is_string(),
        Some("boolean") => v.is_boolean(),
        Some("integer") => v.is_i64() || v.is_u64(),
        Some("number") => v.is_number(),
        Some("null") => v.is_null(),
        _ => false,
    };
    if !type_ok
        || s["enum"]
            .as_array()
            .is_some_and(|values| !values.contains(v))
    {
        return false;
    }
    if v.is_object() {
        for key in s["required"].as_array().into_iter().flatten() {
            if v.get(key.as_str().unwrap()).is_none() {
                return false;
            }
        }
        for (key, sub) in s["properties"].as_object().into_iter().flatten() {
            if v.get(key).is_some_and(|x| !validates(x, sub, root)) {
                return false;
            }
        }
    }
    v.as_array()
        .is_none_or(|items| items.iter().all(|x| validates(x, &s["items"], root)))
}
fn contract(
    name: &str,
    profile: &str,
    case: &Value,
    reply: &Value,
    exact: &Value,
    schema: &Value,
) -> &'static str {
    let r = &reply["result"];
    if name == "workspace_migration_rollback" && profile == "full" {
        assert_eq!(reply["error"]["code"], -32602);
        assert_eq!(
            reply["error"]["message"],
            "workspace_migration_rollback requires a recorded migration"
        );
        return "jsonrpc error";
    }
    // A case whose vectors.json entry omits "args" is invoked with an empty
    // object; on an ALLOWED profile the uniform required-arg gate legitimately
    // rejects it with -32602 "{key}: Field required". Assert that schema.
    if case.get("args").is_none()
        && let Some(err) = reply.get("error")
    {
        assert_eq!(err["code"], -32602, "{reply}");
        assert!(
            err["message"]
                .as_str()
                .is_some_and(|m| m.ends_with(": Field required")),
            "{reply}"
        );
        return "jsonrpc error";
    }
    assert!(r.is_object(), "{reply}");
    let denied = case["allowed"]
        .as_array()
        .is_some_and(|roles| !roles.iter().any(|x| x == profile));
    let prefix = format!("Error executing tool {name}");
    if denied || case["closed"] == true {
        let msg = if denied && case["explicit_denial"] == true {
            format!("{prefix}: this connection does not authorize the requested operation")
        } else {
            prefix
        };
        assert_eq!(
            r,
            &json!({"isError":true,"content":[{"type":"text","text":msg}]})
        );
        return if denied { "denied" } else { "fail closed" };
    }
    if let Some(expected) = exact.get(name) {
        assert_ne!(r["isError"], true, "{reply}");
        assert_eq!(&r["structuredContent"], expected);
        return "exact";
    }
    if r["isError"] == true {
        assert!(
            r["content"][0]["text"]
                .as_str()
                .unwrap()
                .starts_with(&prefix)
        );
        return "canonical domain error";
    }
    if schema.is_null() {
        return "no outputSchema";
    }
    assert!(
        validates(&r["structuredContent"], schema, schema),
        "{name}: invalid output"
    );
    "schema ok"
}

#[test]
fn rejected_task_creation_leaves_fixture_unchanged() {
    let dir = tempfile::tempdir_in("/tmp").unwrap();
    private(dir.path());
    let root = dir.path().join("fixture");
    seed(&root);
    let valid = json!({
        "workspace_id":"00000000-0000-4000-8000-000000000000",
        "title":"task", "description":"description",
        "idempotency_key":"valid-key"
    });
    for (field, invalid) in [
        ("idempotency_key", json!("k1")),
        ("title", json!(" ")),
        ("priority", json!(5)),
        ("issue_type", json!("invalid")),
    ] {
        let before = snapshot(&root);
        let mut args = valid.clone();
        args[field] = invalid;
        let reply = Session::start(&root, &[], false).call("dev_task_create", args);
        assert_eq!(reply["result"]["isError"], true, "{reply}");
        assert!(
            before == snapshot(&root),
            "rejected {field} changed fixture"
        );
    }
}

#[test]
fn rejected_task_dependency_leaves_fixture_unchanged() {
    let dir = tempfile::tempdir_in("/tmp").unwrap();
    private(dir.path());
    let root = dir.path().join("fixture");
    seed(&root);
    let valid = json!({
        "workspace_id":"00000000-0000-4000-8000-000000000000",
        "task_id":"mcp-1", "depends_on":"mcp-2"
    });
    for args in [
        json!({"workspace_id":valid["workspace_id"],"task_id":"mcp-1","depends_on":"mcp-missing"}),
        json!({"workspace_id":valid["workspace_id"],"task_id":"mcp-1","depends_on":"mcp-1"}),
        json!({"workspace_id":valid["workspace_id"],"task_id":"mcp-1","depends_on":"mcp-2","operation":"invalid"}),
    ] {
        let before = snapshot(&root);
        let reply = Session::start(&root, &[], false).call("dev_task_dependency", args);
        assert_eq!(reply["result"]["isError"], true, "{reply}");
        assert!(
            before == snapshot(&root),
            "rejected dependency changed fixture"
        );
    }
}

// A successful mutation in the matrix does not prove idempotent retries.
#[test]
fn task_creation_retry_and_conflict_leave_fixture_unchanged() {
    let dir = tempfile::tempdir_in("/tmp").unwrap();
    private(dir.path());
    let root = dir.path().join("fixture");
    seed(&root);
    let args = json!({
        "workspace_id":"00000000-0000-4000-8000-000000000000",
        "title":"t", "description":"d", "idempotency_key":"matrix-create-1"
    });
    let before = snapshot(&root);
    let reply = Session::start(&root, &[], false).call("dev_task_create", args.clone());
    assert_ne!(reply["result"]["isError"], true, "{reply}");
    let after = snapshot(&root);
    beads_mutation("dev_task_create", &before, &after, &reply);
    let retry = Session::start(&root, &[], false).call("dev_task_create", args.clone());
    assert_ne!(retry["result"]["isError"], true, "{retry}");
    assert_eq!(retry["result"]["structuredContent"]["created"], false);
    assert_eq!(
        retry["result"]["structuredContent"]["task"],
        reply["result"]["structuredContent"]["task"]
    );
    assert!(snapshot(&root) == after, "retry changed fixture");
    for (field, value) in [
        ("title", json!("different title")),
        ("description", json!("different description")),
        ("priority", json!(1)),
        ("issue_type", json!("bug")),
    ] {
        let mut conflict = args.clone();
        conflict[field] = value;
        let reply = Session::start(&root, &[], false).call("dev_task_create", conflict);
        assert_eq!(reply["result"]["isError"], true, "{reply}");
        assert!(snapshot(&root) == after, "{field} conflict changed fixture");
    }
}

#[test]
fn fixture_directory_lock_is_scoped_across_mcp_processes() {
    let dir = tempfile::tempdir_in("/tmp").unwrap();
    private(dir.path());
    let root = dir.path().join("fixture");
    seed(&root);
    let alpha = "00000000-0000-4000-8000-000000000000";
    let beta = "00000001-0000-4000-8000-000000000001";
    for id in [alpha, beta] {
        file(&root.join("beads").join(id).join("issues.json"), "[]");
    }
    let args = |id| {
        json!({"workspace_id":id,"title":"task","description":"description",
               "idempotency_key":"valid-lock-key"})
    };
    let store = root.join("beads").join(alpha);
    let guard = fs::File::open(&store).unwrap();
    guard.try_lock().unwrap();
    let before = snapshot(&root);
    // Two independent MCP processes must respect the same directory inode.
    for _ in 0..2 {
        let reply = Session::start(&root, &[], false).call("dev_task_create", args(alpha));
        assert_eq!(reply["result"]["isError"], true, "{reply}");
        assert!(before == snapshot(&root), "busy store changed");
    }
    // Contention in alpha must not prevent a write in beta.
    let reply = Session::start(&root, &[], false).call("dev_task_create", args(beta));
    assert_eq!(
        reply["result"]["structuredContent"]["created"], true,
        "{reply}"
    );
    assert_eq!(fs::read(store.join("issues.json")).unwrap(), b"[]");
    drop(guard);
    let reply = Session::start(&root, &[], false).call("dev_task_create", args(alpha));
    assert_eq!(
        reply["result"]["structuredContent"]["created"], true,
        "{reply}"
    );
    let tasks: Value =
        serde_json::from_slice(&fs::read(store.join("issues.json")).unwrap()).unwrap();
    assert_eq!(tasks.as_array().unwrap().len(), 1);
    assert_eq!(tasks[0]["title"], "task");
    assert!(!store.join(".issues.lock").exists());
    assert!(!root.join("beads").join(beta).join(".issues.lock").exists());
}

#[test]
fn rejected_task_edits_leave_fixture_unchanged() {
    let dir = tempfile::tempdir_in("/tmp").unwrap();
    private(dir.path());
    let root = dir.path().join("fixture");
    seed(&root);
    for (name, args) in [
        (
            "dev_task_update",
            json!({
                "task_id":"mcp-1", "expected_status":"closed",
                "expected_assignee":"", "status":"blocked"
            }),
        ),
        (
            "dev_task_complete",
            json!({
                "task_id":"mcp-1", "expected_status":"closed",
                "expected_assignee":"", "reason":"done"
            }),
        ),
        (
            "dev_task_update",
            json!({
                "task_id":"mcp-missing", "expected_status":"open",
                "expected_assignee":"", "status":"blocked"
            }),
        ),
    ] {
        let before = snapshot(&root);
        let mut args = args;
        args["workspace_id"] = json!("00000000-0000-4000-8000-000000000000");
        let reply = Session::start(&root, &[], false).call(name, args);
        assert_eq!(reply["result"]["isError"], true, "{reply}");
        assert!(before == snapshot(&root), "{name} changed rejected fixture");
    }
}

#[test]
#[ignore = "run explicitly against the CI-selected binary"]
fn parity_matrix() {
    let dir = tempfile::Builder::new()
        .prefix("mcp-parity-")
        .tempdir_in("/tmp")
        .unwrap();
    private(dir.path());
    let root = dir.path().join("fixture");
    let exact = seed(&root);
    let cases: Value = serde_json::from_str(include_str!("vectors.json")).unwrap();
    assert_eq!(cases.as_object().unwrap().len(), 89);
    let mut report = json!({"protocol_version":"2025-11-25","tool_count":89,"tools":{}});
    for (name, case) in cases.as_object().unwrap() {
        let descriptor: Value =
            serde_json::from_slice(&fs::read(format!("{name}.json")).unwrap()).unwrap();
        assert_eq!(descriptor["name"], *name);
        for (profile, flags) in PROFILES {
            eprintln!("{profile}/{name}");
            let invoke = |key: &str| {
                Session::start(&root, flags, false)
                    .call(name, case.get(key).cloned().unwrap_or_else(|| json!({})))
            };
            let before = snapshot(&root);
            let reply = invoke("args");
            let after = snapshot(&root);
            let result = contract(
                name,
                profile,
                case,
                &reply,
                &exact,
                &descriptor["outputSchema"],
            );
            let success = reply["result"].is_object() && reply["result"]["isError"] != true;
            let side = if profile == "full"
                && matches!(
                    name.as_str(),
                    "dev_task_create"
                        | "dev_task_update"
                        | "dev_task_complete"
                        | "dev_task_dependency"
                ) {
                assert!(
                    success,
                    "{name}: expected successful fixture mutation: {reply}"
                );
                beads_mutation(name, &before, &after, &reply);
                "Beads fixture changed exactly"
            } else if profile == "full" && success && case["mutator"] == true {
                assert!(before.get(Path::new(WRITE)) != after.get(Path::new(WRITE)));
                "writable DB changed"
            } else if profile == "full" && success && name == "project_git_merge_preview" {
                assert!(before.iter().all(|(p, v)| after.get(p) == Some(v)));
                let added: Vec<_> = after.keys().filter(|p| !before.contains_key(*p)).collect();
                assert!(
                    added.iter().all(|p| p.starts_with("git-merges"))
                        && added.iter().any(|p| p.components().count() > 1)
                );
                "git-merges plan added"
            } else {
                assert!(before == after, "unexpected side effect: {profile}/{name}");
                "fixture identical"
            };
            let invalid = invoke("invalid");
            let error = if invalid["error"].is_object() {
                "jsonrpc error"
            } else {
                assert_eq!(invalid["result"]["isError"], true, "{invalid}");
                "tool error"
            };
            assert!(
                snapshot(&root) == after,
                "invalid arguments modified {profile}/{name}"
            );
            report["tools"][name][profile] = json!({"result":true,"error":true,"side_effect":true,"passed":true,"detail":{"result":result,"error":error,"side":side}});
        }
        report["tools"][name]["passed"] = json!(true);
    }
    let n = report["tools"].as_object().unwrap().len();
    report["summary"] = json!({"total":n,"passed":n,"failed":0,"per_profile":{"full":n,"read_only":n,"project_management":n}});
    if let Some(path) = std::env::var_os("MCP_LAB_PARITY_REPORT") {
        fs::write(path, serde_json::to_vec_pretty(&report).unwrap()).unwrap();
    }
    println!("{}", report["summary"]);
}
