//! Read approved Beads receipts and assemble a new proposal, never a publication.
use crate::{
    Failure,
    fixture::{Directory, checked_path, is_canonical_uuid},
    inventory, native_process,
    observer::Registry,
    project_catalog::git_oid,
    workflow_runs,
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::BTreeSet,
    ffi::OsString,
    fs,
    io::Write,
    path::{Path, PathBuf},
    process::Command,
    time::Duration,
};

const LIMIT: usize = 4 << 20;
const OUTPUT: &str = "/var/lib/mcp-integrations";
fn digest(bytes: &[u8]) -> String {
    Sha256::digest(bytes)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

#[derive(PartialEq)]
struct Batch {
    root: PathBuf,
    base: String,
    sources: Vec<Value>,
    patches: Vec<Vec<u8>>,
}

fn git(dir: &Path, args: &[&str]) -> Result<String, Failure> {
    let mut cmd = Command::new("/usr/bin/git");
    cmd.env_clear()
        .env("PATH", "/usr/bin:/bin")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .env("GIT_CONFIG_GLOBAL", "/dev/null")
        .env("GIT_NO_REPLACE_OBJECTS", "1")
        .env("GIT_ALLOW_PROTOCOL", "")
        .env("GIT_TERMINAL_PROMPT", "0")
        .current_dir(dir)
        .args([
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "gc.auto=0",
        ])
        .args(args);
    let output = native_process::bounded_utf8(&mut cmd, &[], Duration::from_secs(10), LIMIT)
        .map_err(|_| "bounded Git operation failed")?;
    if output.returncode != 0 {
        return Err("Git operation failed or conflicting changes".into());
    }
    Ok(output.stdout)
}
fn head(root: &Path) -> Result<String, Failure> {
    let objects = root.join(".git/objects");
    if objects.canonicalize()? != objects
        || objects.join("info/alternates").try_exists()?
        || root.join(".git/commondir").try_exists()?
    {
        return Err("expected standalone repository".into());
    }
    let h = git(
        root,
        &["--git-dir=.git", "rev-parse", "--verify", "HEAD^{commit}"],
    )?;
    if !git_oid(h.trim()) {
        return Err("invalid HEAD".into());
    }
    Ok(h.trim().into())
}
fn patch(dir: &Directory, run: &Value, attempt: &Value) -> Result<Vec<u8>, Failure> {
    let bytes = if let Some(text) = attempt["patch"].as_str() {
        text.as_bytes().to_vec()
    } else {
        let runs = dir
            .optional_private_subdir("runs")?
            .ok_or("missing run store")?;
        let folder = runs
            .optional_private_subdir(run["id"].as_str().ok_or("missing run")?)?
            .ok_or("missing run")?;
        let data = if matches!(attempt["input"].as_str(), Some("patch" | "executor")) {
            let name = format!("attempt-{}", run["attempts"].as_array().unwrap().len());
            folder
                .optional_private_subdir(&name)?
                .ok_or("missing attempt")?
                .optional_private_file("candidate.patch", LIMIT as u64)?
        } else {
            folder.optional_private_file("result.patch", LIMIT as u64)?
        };
        data.ok_or("missing patch")?
    };
    if bytes.is_empty()
        || run
            .get("result_sha256")
            .is_some_and(|v| v != &digest(&bytes))
    {
        return Err("patch checksum mismatch".into());
    }
    Ok(bytes)
}
const CANDIDATES: &str = "SELECT id FROM workflow_runs WHERE status='verified'
 AND json_extract(payload,'$.workspace_id')=?1 AND json_extract(payload,'$.base_commit')=?2
 AND json_extract(payload,'$.review.decision')='approved'
 AND json_extract(payload,'$.beads_task') IS NOT NULL
 AND json_extract(payload,'$.delivery') IS NULL AND json_extract(payload,'$.local_publication') IS NULL
 AND json_extract(payload,'$.beads_outcome') IS NULL ORDER BY id LIMIT 9";

fn snapshot(reg: &Registry, id: &str) -> Result<Batch, Failure> {
    if !is_canonical_uuid(id) {
        return Err("expected workspace UUID".into());
    }
    reg.read(|db, dir| load(db, dir, id))
}
fn load(db: &rusqlite::Connection, dir: &Directory, id: &str) -> Result<Batch, Failure> {
    let ws = inventory::workspace_by_id_or_name(db, id)?
        .filter(|ws| ws.id == id)
        .ok_or("unknown workspace")?;
    let root = PathBuf::from(checked_path(ws.path)?);
    if let Some(parent) = std::env::var_os("MCP_LAB_PROJECTS_ROOT")
        && !root.starts_with(parent)
    {
        return Err("workspace outside project catalog".into());
    }
    if root
        .as_os_str()
        .as_encoded_bytes()
        .iter()
        .any(|b| b.is_ascii_control())
    {
        return Err("unsafe workspace path".into());
    }
    let base = head(&root)?;
    let mut batch = Batch {
        root,
        base,
        sources: vec![],
        patches: vec![],
    };
    let mut q = db.prepare(CANDIDATES)?;
    let ids = q
        .query_map((id, &batch.base), |r| r.get::<_, String>(0))?
        .collect::<Result<Vec<_>, _>>()?;
    if !(2..=8).contains(&ids.len()) {
        return Err("expected 2–8 approved current-base Beads runs".into());
    }
    let mut tasks = BTreeSet::new();
    for rid in ids {
        let stored = workflow_runs::stored_run(db, &rid)?.ok_or("missing run")?;
        let r = stored.data();
        let a = stored.attempts().last().ok_or("missing attempt")?;
        let tree = a["verified_tree"]
            .as_str()
            .filter(|v| git_oid(v))
            .ok_or("missing verified tree")?;
        let task = r["beads_task"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or("missing task")?;
        if r["workspace_id"] != id
            || r["workspace_path"] != batch.root.to_str().unwrap()
            || r["base_commit"] != batch.base
            || r["review"]["verified_tree"] != tree
            || a["check_exit_code"] != 0
            || !tasks.insert(task.to_owned())
            || batch
                .sources
                .first()
                .is_some_and(|s| s["project_id"] != r["project_id"])
        {
            return Err("incompatible project, task or review evidence".into());
        }
        batch.patches.push(patch(dir, r, a)?);
        batch.sources.push(json!({"run_id":rid,"beads_task":task,"project_id":r["project_id"],"attempt_id":a["id"],"verified_tree":tree}));
    }
    Ok(batch)
}

fn assemble(id: &str, b: &Batch) -> Result<Value, Failure> {
    let tmp = tempfile::Builder::new()
        .permissions(std::os::unix::fs::PermissionsExt::from_mode(0o700))
        .prefix("mcp-integration-")
        .tempdir_in("/tmp")?;
    let dir = tmp.path();
    if dir.starts_with(&b.root) {
        return Err("unsafe scratch root".into());
    }
    let format = if b.base.len() == 40 {
        "--object-format=sha1"
    } else {
        "--object-format=sha256"
    };
    git(dir, &["init", "--quiet", "--template=", format])?;
    fs::write(
        dir.join(".git/objects/info/alternates"),
        format!("{}\n", b.root.join(".git/objects").display()),
    )?;
    let reset = || git(dir, &["read-tree", &b.base]);
    let apply = |data: &[u8], three_way: bool| -> Result<String, Failure> {
        fs::write(dir.join("input.patch"), data)?;
        let mut args = vec!["apply", "--cached", "--whitespace=nowarn"];
        if three_way {
            args.push("--3way")
        }
        args.extend(["--", "input.patch"]);
        git(dir, &args)?;
        Ok(git(dir, &["write-tree"])?.trim().to_owned())
    };
    let diff = || {
        git(
            dir,
            &[
                "diff",
                "--cached",
                "--no-ext-diff",
                "--no-textconv",
                "--no-renames",
                "--full-index",
                "--binary",
                &b.base,
                "--",
            ],
        )
    };
    let mut distinct = BTreeSet::new();
    let mut changes = vec![];
    for (source, bytes) in b.sources.iter().zip(&b.patches) {
        reset()?;
        let tree = apply(bytes, false)?;
        if source["verified_tree"] != tree {
            return Err("replayed tree differs from approved tree".into());
        }
        if distinct.insert(tree) {
            changes.push(diff()?);
        }
    }
    reset()?;
    let mut tree = String::new();
    for change in changes {
        tree = apply(change.as_bytes(), true)?;
    }
    let patch = diff()?;
    reset()?;
    if patch.is_empty() || apply(patch.as_bytes(), false)? != tree || head(&b.root)? != b.base {
        return Err("combined replay failed or HEAD moved".into());
    }
    Ok(
        json!({"workspace_id":id,"base_commit":b.base,"sources":b.sources,"proposed_tree":tree,"patch_sha256":digest(patch.as_bytes()),"patch":patch,"verified":false,"requires_review":true}),
    )
}

fn proposal(id: &str) -> Result<Value, Failure> {
    let reg = Registry::configured()?;
    let batch = snapshot(&reg, id)?;
    let result = assemble(id, &batch)?;
    if snapshot(&reg, id)? != batch {
        return Err("source evidence changed".into());
    }
    Ok(result)
}
fn refresh(output: &Path) -> Result<(), Failure> {
    let ids = Registry::configured().and_then(|reg| {
        reg.read(|db, _| {
            let mut query=db.prepare("SELECT json_extract(payload,'$.workspace_id') FROM workflow_runs WHERE status='verified' AND json_extract(payload,'$.review.decision')='approved' AND json_type(payload,'$.beads_task')='text' AND json_extract(payload,'$.delivery') IS NULL AND json_extract(payload,'$.local_publication') IS NULL AND json_extract(payload,'$.beads_outcome') IS NULL GROUP BY 1 HAVING COUNT(*) >= 2")?;
            let candidates=query.query_map([],|r|r.get::<_,Option<String>>(0))?.collect::<Result<Vec<_>,_>>()?;
            Ok(candidates.into_iter().flatten().filter(|s| is_canonical_uuid(s)).collect::<BTreeSet<_>>())
        })
    });
    for entry in fs::read_dir(output)? {
        let path = entry?.path();
        if let Some(id) = path
            .file_stem()
            .and_then(|s| s.to_str())
            .filter(|s| is_canonical_uuid(s))
            && path.extension().is_some_and(|s| s == "json")
            && !ids.as_ref().is_ok_and(|set| set.contains(id))
        {
            fs::remove_file(path)?;
        }
    }
    for id in ids? {
        let path = output.join(format!("{id}.json"));
        let value = match proposal(&id) {
            Ok(value) => value,
            Err(e) => {
                if path.exists() {
                    fs::remove_file(path)?;
                }
                if e.to_string() != "expected 2–8 approved current-base Beads runs" {
                    eprintln!("integration blocked for {id}: {e}");
                }
                continue;
            }
        };
        let bytes = serde_json::to_vec(&value)?;
        if fs::read(&path).ok().as_deref() != Some(&bytes) {
            let mut file = tempfile::NamedTempFile::new_in(output)?;
            file.write_all(&bytes)?;
            file.as_file().sync_all()?;
            file.persist(path)?;
            eprintln!("integration ready for {id} {}", value["proposed_tree"]);
        }
    }
    Ok(())
}
pub(super) fn run(args: &[OsString], out: &mut impl Write) -> i32 {
    let [arg] = args else { return 2 };
    if arg == "--watch" {
        loop {
            if let Err(e) = refresh(Path::new(OUTPUT)) {
                eprintln!("integration waiting: {e}");
            }
            std::thread::sleep(Duration::from_secs(30));
        }
    }
    match proposal(arg.to_str().unwrap_or_default()) {
        Ok(value) => {
            if writeln!(out, "{value}").is_ok() {
                0
            } else {
                1
            }
        }
        Err(e) => {
            eprintln!("integration: {e}");
            1
        }
    }
}
