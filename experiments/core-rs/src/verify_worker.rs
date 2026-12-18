use crate::{Failure, native_process::bounded_input, observer::Registry, project_catalog::git_oid};
use serde_json::{Value, json};
use std::{
    fs,
    io::{Seek, Write},
    path::Path,
    process::{Command, Stdio},
    time::Duration,
};

fn git(dir: &Path, args: &[&str], input: Stdio) -> Result<Vec<u8>, Failure> {
    let mut cmd = Command::new("/usr/bin/git");
    cmd.env_clear()
        .env("PATH", "/usr/bin:/bin")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .env("GIT_CONFIG_GLOBAL", "/dev/null")
        .current_dir(dir)
        .args(["-c", "core.hooksPath=/dev/null", "--no-replace-objects"])
        .args(args);
    let out = bounded_input(
        &mut cmd,
        &[],
        Duration::from_secs(45),
        128 * 1024 * 1024,
        input,
    )
    .map_err(|_| "git snapshot limit exceeded")?;
    if out.returncode != 0 {
        return Err(format!("git {} failed", args[0]).into());
    }
    Ok(out.stdout)
}
fn oid(dir: &Path, args: &[&str]) -> Result<String, Failure> {
    let id = String::from_utf8(git(dir, args, Stdio::null())?)?
        .trim()
        .to_owned();
    if !git_oid(&id) {
        return Err("invalid git object id".into());
    }
    Ok(id)
}
// Import only the committed tree. Never expose the source repository or history to checks.
fn apply(dir: &Path, stage: &Path, tree: &str) -> Result<String, Failure> {
    if !git_oid(tree) {
        return Err("invalid snapshot".into());
    }
    let fmt = if tree.len() == 64 {
        "--object-format=sha256"
    } else {
        "--object-format=sha1"
    };
    git(dir, &["init", "--quiet", "--template=", fmt], Stdio::null())?;
    git(
        dir,
        &["index-pack", "--stdin"],
        fs::File::open(stage.join("pack"))?.into(),
    )?;
    git(dir, &["read-tree", tree], Stdio::null())?;
    git(
        dir,
        &["apply", "--cached", "--whitespace=nowarn", "-"],
        fs::File::open(stage.join("input"))?.into(),
    )?;
    oid(dir, &["write-tree"])
}
pub(super) fn prepare(
    reg: &Registry,
    p: &Value,
    stage: &Path,
    image: &str,
) -> Result<(String, String), Failure> {
    let ws = p["workspace_id"].as_str().ok_or("missing workspace")?;
    let profile = crate::test_profiles::worker_profile(ws, p["profile_id"].as_str())?;
    if profile["worker_image"] != image {
        return Err("profile image mismatch".into());
    }
    let root = reg.read(|db, _| {
        db.query_row("SELECT root_path FROM workspaces WHERE id=?1", [ws], |r| {
            r.get::<_, String>(0)
        })
        .map_err(|_| "workspace unavailable".into())
    })?;
    let root = Path::new(&root);
    let base = fs::canonicalize(std::env::var("MCP_LAB_PROJECTS_ROOT")?)?;
    if root.canonicalize()? != root
        || !root.starts_with(&base)
        || root == base
        || !root.join(".git").symlink_metadata()?.is_dir()
    {
        return Err("untrusted workspace".into());
    }
    let commit = oid(root, &["rev-parse", "HEAD"])?;
    let tree = oid(root, &["rev-parse", &format!("{commit}^{{tree}}")])?;
    let mut rev = tempfile::tempfile()?;
    writeln!(rev, "{tree}")?;
    rev.rewind()?;
    fs::write(
        stage.join("pack"),
        git(root, &["pack-objects", "--stdout", "--revs"], rev.into())?,
    )?;
    fs::write(
        stage.join("job"),
        serde_json::to_vec(
            &json!({"tree":tree,"check":profile["check"],"timeout":profile["timeout_seconds"]}),
        )?,
    )?;
    let tmp = tempfile::tempdir()?;
    Ok((apply(tmp.path(), stage, &tree)?, commit))
}
pub(super) fn run(id: &str) -> Result<(), Failure> {
    crate::workflow_runs::validate_id(id).map_err(|_| "invalid run id")?;
    let stage = Path::new("/attempt/runs").join(id);
    let job: Value = serde_json::from_slice(&fs::read(stage.join("job"))?)?;
    let tmp = tempfile::tempdir()?;
    let dir = tmp.path();
    let tree = apply(dir, &stage, job["tree"].as_str().ok_or("missing tree")?)?;
    git(dir, &["checkout-index", "--all", "--force"], Stdio::null())?;
    let argv: Vec<String> = serde_json::from_value(job["check"].clone())?;
    let mut cmd = Command::new(argv.first().ok_or("empty check")?);
    cmd.args(&argv[1..])
        .current_dir(dir)
        .env_clear()
        .env("PATH", "/usr/local/bin:/usr/bin:/bin")
        .env("HOME", tmp.path().parent().ok_or("missing temporary root")?);
    let out = bounded_input(
        &mut cmd,
        &[],
        Duration::from_secs(job["timeout"].as_u64().unwrap_or(300)),
        4 * 1024 * 1024,
        Stdio::null(),
    )
    .map_err(|_| "worker check limit exceeded")?;
    if out.returncode != 0 {
        return Err("worker check failed".into());
    }
    println!("tree={tree}");
    Ok(())
}
