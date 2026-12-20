//! Live black-box parity harness. Fixtures contain only synthetic data.
use serde_json::{Value as V, json};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    io::{Read, Write},
    os::unix::{fs::PermissionsExt, net::UnixListener},
    path::Path,
    process::{Command, Stdio},
    thread,
};
type R<T> = Result<T, Box<dyn std::error::Error>>;
const TEMPLATE: &[u8] = include_bytes!("../../tests/qualification/parity-fixture.tar");
fn walk(path: &Path, f: &mut impl FnMut(&Path) -> R<()>) -> R<()> {
    for e in fs::read_dir(path)? {
        let e = e?;
        let p = e.path();
        if e.file_name() == ".git" {
            continue;
        }
        if e.file_type()?.is_dir() {
            walk(&p, f)?
        } else if e.file_type()?.is_file() {
            f(&p)?
        }
    }
    Ok(())
}
fn replace(p: &Path, from: &str, to: &str) -> R<()> {
    if let Ok(s) = fs::read_to_string(p)
        && s.contains(from)
    {
        fs::write(p, s.replace(from, to))?
    }
    Ok(())
}
fn sha(bytes: &[u8]) -> String {
    Sha256::digest(bytes)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}
fn stub() -> R<()> {
    let a: Vec<_> = env::args().collect();
    let pos = a.iter().position(|v| v == "--json");
    let tool = pos
        .and_then(|i| a.get(i + 1))
        .map(String::as_str)
        .unwrap_or("");
    let args: V = pos
        .and_then(|i| a.get(i + 2))
        .and_then(|s| serde_json::from_str(s).ok())
        .unwrap_or(json!({}));
    let head = Command::new("/usr/bin/git")
        .args(["rev-parse", "HEAD"])
        .output()
        .ok()
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_owned())
        .unwrap_or_default();
    let result = match tool {
        "index_repository" => json!({"status":"indexed","project":args["name"]}),
        "index_status" => {
            json!({"project":args["project"],"root":env::current_dir()?,"git_head":head})
        }
        "check_index_coverage" => {
            let paths = args["paths"].as_array().cloned().unwrap_or_default();
            json!({"paths":paths.iter().map(|p|json!({"path":p,"requested_path":p,"freshness":"metadata_match","status":"no_recorded_issue"})).collect::<Vec<_>>(),"metadata":{"generation_matches":true,"hash_records_complete":true},"path_total":paths.len(),"path_returned":paths.len(),"path_has_more":false})
        }
        "search_graph" | "trace_path" => {
            json!({"cols":["name","file"],"rows":[["main","README.md"]],"total":1,"has_more":false})
        }
        _ => json!({}),
    };
    println!("{}", result);
    Ok(())
}
fn seed(root: &Path) -> R<()> {
    let archive = root.join("fixture.tar");
    fs::write(&archive, TEMPLATE)?;
    let s = Command::new("tar")
        .args(["--no-same-owner", "-xf"])
        .arg(&archive)
        .arg("-C")
        .arg(root)
        .status()?;
    if !s.success() {
        return Err("fixture extraction failed".into());
    }
    fs::remove_file(archive)?;
    let rootstr = root.to_str().ok_or("non-UTF8 root")?;
    walk(root, &mut |p| {
        if p.extension().is_some_and(|x| x == "json" || x == "yaml") {
            replace(p, "@@ROOT@@", rootstr)?
        }
        Ok(())
    })?;
    // Supply the complete validated manifest while retaining the synthetic
    // Codebase Memory artifact identity used by the archived fixture receipts.
    let manifest_path = root.join("registry/versions/components.lock.json");
    let fixture_manifest: V = serde_json::from_slice(&fs::read(&manifest_path)?)?;
    let artifact_sha =
        fixture_manifest["components"][0]["artifacts"]["linux/amd64"]["sha256"].clone();
    let mut manifest: V =
        serde_json::from_str(include_str!("../../../../versions/components.lock.json"))?;
    let component = manifest["components"]
        .as_array_mut()
        .ok_or("components")?
        .iter_mut()
        .find(|c| c["id"] == "codebase-memory")
        .ok_or("codebase component")?;
    let version = component["version"].as_str().ok_or("version")?.to_owned();
    component["artifacts"]["linux/amd64"]["sha256"] = artifact_sha.clone();
    component["version_catalog"][&version]["linux/amd64"]["sha256"] = artifact_sha;
    fs::write(manifest_path, serde_json::to_vec(&manifest)?)?;
    let db = rusqlite::Connection::open(root.join("registry/state.sqlite3"))?;
    let tables: Vec<String> = {
        let mut s = db.prepare(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'",
        )?;
        s.query_map([], |r| r.get(0))?.collect::<Result<_, _>>()?
    };
    for t in tables {
        let q = format!("PRAGMA table_info(\"{}\")", t.replace('"', "\"\""));
        let cols: Vec<String> = {
            let mut s = db.prepare(&q)?;
            s.query_map([], |r| r.get(1))?.collect::<Result<_, _>>()?
        };
        for c in cols {
            let t = t.replace('"', "\"\"");
            let c = c.replace('"', "\"\"");
            db.execute(&format!("UPDATE \"{t}\" SET \"{c}\"=replace(\"{c}\",?1,?2) WHERE typeof(\"{c}\")='text' AND instr(\"{c}\",?1)>0"),["@@ROOT@@",rootstr])?;
        }
    }
    drop(db);
    // The archived fixture must satisfy the live private-state directory contract.
    fs::set_permissions(
        root.join("registry/.state/codebase-memory"),
        fs::Permissions::from_mode(0o700),
    )?;
    let receipts = root.join("registry/.state/codebase-memory/receipts");
    let project = format!(
        "mcp-lab-{}",
        &sha(root.join("sources/alpha").to_string_lossy().as_bytes())[..16]
    );
    for entry in fs::read_dir(&receipts)? {
        let path = entry?.path();
        if path.extension().is_some_and(|x| x == "json") {
            let mut receipt: V = serde_json::from_slice(&fs::read(&path)?)?;
            receipt["project_id"] = json!(project);
            fs::write(&path, serde_json::to_vec(&receipt)?)?;
            fs::rename(&path, receipts.join(format!("{project}.json")))?;
        }
    }

    let mut binaries = vec![];
    walk(root, &mut |p| {
        if p.file_name().is_some_and(|n| n == "codebase-memory-mcp") {
            binaries.push(p.to_owned())
        }
        Ok(())
    })?;
    for binary in binaries {
        let old = fs::read(&binary)?;
        let oldsha = sha(&old);
        let new = fs::read(env::current_exe()?)?;
        let newsha = sha(&new);
        fs::write(&binary, &new)?;
        fs::set_permissions(&binary, fs::Permissions::from_mode(0o755))?;
        walk(root, &mut |p| {
            if p.extension().is_some_and(|x| x == "json")
                && let Ok(raw) = fs::read(p)
                && let Ok(mut v) = serde_json::from_slice::<V>(&raw)
            {
                fn fix(v: &mut V, old: &str, new: &str, size: usize) {
                    match v {
                        V::Object(m) => {
                            for (k, x) in m.iter_mut() {
                                if k == "binary_size_bytes" && x.as_u64().is_some() {
                                    *x = json!(size)
                                } else {
                                    fix(x, old, new, size)
                                }
                            }
                        }
                        V::Array(a) => {
                            for x in a {
                                fix(x, old, new, size)
                            }
                        }
                        V::String(s) if s == old => *s = new.into(),
                        _ => (),
                    }
                }
                if raw.windows(oldsha.len()).any(|w| w == oldsha.as_bytes()) {
                    fix(&mut v, &oldsha, &newsha, new.len());
                    fs::write(p, serde_json::to_vec(&v)?)?;
                }
            }
            Ok(())
        })?;
    }
    Ok(())
}
fn call(root: &Path, mode: &str, msgs: Vec<V>) -> R<V> {
    let exe = env::current_exe()?.with_file_name("mcp-lab-core-spike");
    let mut child = Command::new("/usr/bin/timeout")
        .arg("60")
        .arg(exe)
        .args(["server", "run", mode])
        .env_clear()
        .env("PATH", "/usr/bin:/bin")
        .env("HOME", root)
        .env("MCP_LAB_PROJECTS_ROOT", root.join("sources"))
        .env("MCP_LAB_STATE_DIR", root.join("registry"))
        .env("MCP_LAB_ROOT", root.join("registry"))
        .env("MCP_LAB_BROKER_SOCKET", root.join("broker.sock"))
        .env(
            "MCP_LAB_SKILLS_ROOT",
            env::current_dir()?.join("../..").canonicalize()?,
        )
        .env(
            "MCP_LAB_DOCUMENT_COLLECTIONS_JSON",
            json!({"docs":root.join("docs")}).to_string(),
        )
        .env("MCP_LAB_DOCUMENT_COLLECTIONS_BASE", root.join("docs"))
        .env(
            "MCP_LAB_TEST_PROFILES_JSON",
            r#"{"local":{"worker_image":"local-test","check":["/bin/true"]}}"#,
        )
        .env("MCP_LAB_DOCKER_CONTEXTS", "default")
        .env(
            "MCP_LAB_HOST_GATEWAY",
            root.parent().unwrap().join("gw.sock"),
        )
        .env("MCP_LAB_HOST_SOCKETS", "{}")
        .env(
            "MCP_LAB_UPDATE_SOCKET",
            root.parent().unwrap().join("up.sock"),
        )
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()?;
    let init = vec![
        json!({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"parity","version":"1"}}}),
        json!({"jsonrpc":"2.0","method":"notifications/initialized","params":{}}),
    ];
    {
        let mut input = child.stdin.take().ok_or("stdin")?;
        for m in init.into_iter().chain(msgs) {
            writeln!(input, "{m}")?;
        }
    }
    let output = child.wait_with_output()?;
    if !output.status.success() {
        return Err("MCP process failed".into());
    }
    let mut rows = json!({});
    for line in String::from_utf8(output.stdout)?.lines() {
        if let Ok(v) = serde_json::from_str::<V>(line)
            && let Some(id) = v["id"].as_u64()
        {
            rows[id.to_string()] = v
        }
    }
    Ok(rows)
}
fn request(id: u64, name: &str, args: V) -> V {
    json!({"jsonrpc":"2.0","id":id,"method":"tools/call","params":{"name":name,"arguments":args}})
}
fn one(root: &Path, mode: &str, id: u64, name: &str, args: V) -> R<V> {
    Ok(call(root, mode, vec![request(id, name, args)])?[id.to_string()].clone())
}
fn copy_tree(src: &Path, dst: &Path) -> R<()> {
    let s = Command::new("cp")
        .args(["-a", "--"])
        .arg(src)
        .arg(dst)
        .status()?;
    if !s.success() {
        return Err("fixture snapshot failed".into());
    }
    Ok(())
}
fn main() -> R<()> {
    if env::args().next().is_some_and(|s| {
        Path::new(&s)
            .file_name()
            .is_some_and(|n| n == "codebase-memory-mcp")
    }) {
        return stub();
    }
    let catalog: V = serde_json::from_str(include_str!(
        "../../tests/qualification/parity_catalog.json"
    ))?;
    let template = include_str!("../../tests/qualification/parity-args.json");
    let mut raw = json!({});
    let modes = [
        ("read_only", "--live-read-only"),
        ("full_read_only", "--live-full-read-only"),
        ("workspace_read_only", "--live-workspace-read-only"),
        ("writable", "--live-writable"),
    ];
    for (label, mode) in modes {
        let tmp = tempfile::Builder::new()
            .prefix("parity-rust-")
            .tempdir_in("/tmp")?;
        fs::set_permissions(tmp.path(), fs::Permissions::from_mode(0o700))?;
        let root = tmp.path().join("fixture");
        fs::create_dir(&root)?;
        seed(&root)?;
        let mut args: V =
            serde_json::from_str(&template.replace("@@ROOT@@", root.to_str().unwrap()))?;
        let mut listeners = vec![];
        for name in ["gw.sock", "up.sock"] {
            let l = UnixListener::bind(tmp.path().join(name))?;
            l.set_nonblocking(true)?;
            let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
            let flag = stop.clone();
            let join = thread::spawn(move || {
                while !flag.load(std::sync::atomic::Ordering::Relaxed) {
                    match l.accept() {
                        Ok((mut s, _)) => {
                            let _ = s.set_read_timeout(Some(std::time::Duration::from_secs(2)));
                            let mut buf = [0; 4096];
                            let _ = s.read(&mut buf);
                            let _ = s.write_all(b"{\"ok\":true}\n");
                        }
                        Err(_) => thread::sleep(std::time::Duration::from_millis(5)),
                    }
                }
            });
            listeners.push((stop, join));
        }
        if label == "writable" {
            let r = one(
                &root,
                mode,
                400,
                "project_git_merge_preview",
                args["project_git_merge_preview"].clone(),
            )?;
            if let Some(id) = r["result"]["structuredContent"]["plan_id"].as_str() {
                args["project_git_merge_apply"]["plan_id"] = json!(id)
            }
            for (id, key) in [
                (401, "workspace_migration_rollback"),
                (403, "workspace_store_migrate"),
            ] {
                let workspace_id = if id == 403 {
                    "88888888-8888-4888-8888-888888888887".to_owned()
                } else {
                    args[key]["workspace_id"]
                        .as_str()
                        .ok_or("workspace id")?
                        .to_owned()
                };
                let r = one(
                    &root,
                    mode,
                    id,
                    "workspace_store_migration_preview",
                    json!({"workspace_id":workspace_id}),
                )?;
                if let Some(d) = r["result"]["structuredContent"]["preview_sha256"].as_str() {
                    if id == 401 {
                        let _ = one(
                            &root,
                            mode,
                            402,
                            "workspace_store_migrate",
                            json!({"workspace_id":args[key]["workspace_id"],"preview_sha256":d,"confirmed":true}),
                        )?;
                    } else {
                        args[key]["workspace_id"] = json!(workspace_id);
                        args[key]["preview_sha256"] = json!(d);
                        args[key]["confirmed"] = json!(true);
                    }
                }
            }
            let r = one(
                &root,
                mode,
                404,
                "workspace_repair_preview",
                json!({"workspace_id":args["workspace_repair"]["workspace_id"],"destination":args["workspace_repair"]["destination"]}),
            )?;
            if let Some(d) = r["result"]["structuredContent"]["preview_sha256"].as_str() {
                args["workspace_repair"]["preview_sha256"] = json!(d);
                args["workspace_repair"]["allow_unverified"] = json!(true);
            }
        }
        let cat = call(
            &root,
            mode,
            vec![json!({"jsonrpc":"2.0","id":10,"method":"tools/list","params":{}})],
        )?["10"]
            .clone();
        let mut e2 = json!({});
        for (key, id, name, a) in [
            ("session", 300, "dev_session_open", json!({})),
            (
                "create",
                301,
                "dev_task_create",
                json!({"workspace_id":"12345678-1234-4234-8234-123456789012","title":"e2e","description":"d","idempotency_key":"e2ekey01"}),
            ),
            (
                "search",
                302,
                "dev_task_search",
                json!({"workspace_id":"12345678-1234-4234-8234-123456789012","query":"e2e"}),
            ),
        ] {
            e2[key] = one(&root, mode, id, name, a)?;
        }
        let mut tools = json!({});
        let mut persistence = json!({});
        for (name, sch) in catalog.as_object().unwrap() {
            let policy: V =
                serde_json::from_str(include_str!("../../tests/qualification/parity_policy.json"))?;
            if label == "writable"
                && matches!(
                    name.as_str(),
                    "workspace_repair" | "workspace_store_migrate"
                )
            {
                let preview = if name == "workspace_repair" {
                    "workspace_repair_preview"
                } else {
                    "workspace_store_migration_preview"
                };
                let r = one(
                    &root,
                    mode,
                    80,
                    preview,
                    json!({"workspace_id":args[name]["workspace_id"],"destination":args[name]["destination"]}),
                )?;
                if let Some(d) = r["result"]["structuredContent"]["preview_sha256"].as_str() {
                    args[name]["preview_sha256"] = json!(d)
                }
            }
            let replay = label == "writable" && policy[name]["write"] == true;
            let snapshot = tmp.path().join("snapshot");
            if replay {
                copy_tree(&root, &snapshot)?
            }
            let mut pre = vec![];
            if label == "writable" && matches!(name.as_str(), "codebase_search" | "codebase_trace")
            {
                pre.push(request(
                    90,
                    "codebase_index",
                    args["codebase_index"].clone(),
                ));
            }
            pre.push(request(100, name, args[name].clone()));
            let first = call(&root, mode, pre)?;
            if replay {
                fs::remove_dir_all(&root)?;
                fs::rename(&snapshot, &root)?;
            }
            let invalid = if let Some(req) = sch["required"].as_array().filter(|a| !a.is_empty()) {
                let mut p = sch["properties"].as_object().cloned().unwrap_or_default();
                if let Some(k) = req[0].as_str() {
                    p.remove(k);
                }
                if p.is_empty() {
                    json!({"__missing__":req[0]})
                } else {
                    V::Object(p)
                }
            } else {
                json!("oops")
            };
            if replay
                && matches!(
                    name.as_str(),
                    "workspace_repair" | "workspace_store_migrate"
                )
            {
                let preview = if name == "workspace_repair" {
                    "workspace_repair_preview"
                } else {
                    "workspace_store_migration_preview"
                };
                let r = one(
                    &root,
                    mode,
                    80,
                    preview,
                    json!({"workspace_id":args[name]["workspace_id"],"destination":args[name]["destination"]}),
                )?;
                if let Some(d) = r["result"]["structuredContent"]["preview_sha256"].as_str() {
                    args[name]["preview_sha256"] = json!(d);
                }
            }
            let second = call(
                &root,
                mode,
                vec![
                    request(101, name, invalid),
                    request(102, name, args[name].clone()),
                ],
            )?;
            tools[name] =
                json!({"valid":first["100"],"invalid":second["101"],"recovery":second["102"]});
            if label == "writable" {
                let rb = match name.as_str() {
                    "dev_task_create" => Some((
                        "dev_tasks",
                        json!({"workspace_id":args["dev_task_create"]["workspace_id"]}),
                    )),
                    "dev_task_update" => Some((
                        "dev_task_search",
                        json!({"workspace_id":args["dev_task_update"]["workspace_id"],"query":"mcp-3"}),
                    )),
                    "openspec_create_change" => Some((
                        "openspec_list",
                        json!({"workspace_id":args[name]["workspace_id"]}),
                    )),
                    "workspace_rename" | "workspace_unregister" => {
                        Some(("workspace_list", json!({})))
                    }
                    "codebase_index" => Some((
                        "codebase_status",
                        json!({"workspace_id":args[name]["workspace_id"]}),
                    )),
                    _ => None,
                };
                if let Some((n, a)) = rb {
                    let read = one(&root, mode, 201, n, a)?;
                    persistence[name] = json!({"write":first["100"],"readback":read});
                }
            }
        }
        let mut missing = vec!["interactive_sudo"];
        for n in ["bd", "openspec"] {
            if !root.join("registry/native").join(n).exists() {
                missing.push(n)
            }
        }
        raw[label] = json!({"catalog":cat,"tools":tools,"persistence":persistence,"e2e":e2,"missing":missing});
        for (flag, j) in listeners {
            flag.store(true, std::sync::atomic::Ordering::Relaxed);
            let _ = j.join();
        }
        eprintln!("mode {label}: done");
    }
    fs::write(
        env::var("PARITY_RAW").unwrap_or("/tmp/parity_raw.json".into()),
        serde_json::to_vec(&raw)?,
    )?;
    Ok(())
}
