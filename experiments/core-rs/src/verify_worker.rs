use crate::{
    Failure,
    native_process::bounded_input,
    observer::Registry,
    project_catalog::{RegisteredGit, fixture_git_command, git_oid, registered_git_from},
};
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
// Source reads use the registered Git boundary. Only .git is mounted, and
// Git's safe.directory applies to this exact verified root inside the sandbox.
fn source_git(repository: &RegisteredGit, args: &[&str], input: Stdio) -> Result<Vec<u8>, Failure> {
    let mut cmd = fixture_git_command(&repository.path, &repository.gitdir, None)?;
    cmd.args(["--no-replace-objects"]).args(args);
    let out = bounded_input(
        &mut cmd,
        &[repository.gitdir.fd()],
        Duration::from_secs(45),
        128 * 1024 * 1024,
        input,
    )
    .map_err(|_| "registered Git snapshot limit exceeded")?;
    if out.returncode != 0 {
        return Err(format!("registered git {} failed", args[0]).into());
    }
    Ok(out.stdout)
}

fn source_oid(repository: &RegisteredGit, args: &[&str]) -> Result<String, Failure> {
    let id = String::from_utf8(source_git(repository, args, Stdio::null())?)?
        .trim()
        .to_owned();
    if !git_oid(&id) {
        return Err("invalid git object id".into());
    }
    Ok(id)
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
    // Make the imported base tree the synthetic HEAD. Checks can then use
    // git diff --cached against exactly the candidate changes, even when
    // the original repository's history is unavailable.
    let base_commit = String::from_utf8(git(
        dir,
        &[
            "-c",
            "user.name=MCP Lab",
            "-c",
            "user.email=worker@example.invalid",
            "commit-tree",
            tree,
            "-m",
            "Verification base",
        ],
        Stdio::null(),
    )?)?
    .trim()
    .to_owned();
    if !git_oid(&base_commit) {
        return Err("invalid synthetic base commit".into());
    }
    git(dir, &["update-ref", "HEAD", &base_commit], Stdio::null())?;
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
    let repository = reg.read(|db, _| {
        let base = std::path::PathBuf::from(crate::fixture::checked_path(std::env::var(
            "MCP_LAB_PROJECTS_ROOT",
        )?)?);
        if base.starts_with(&reg.path) || reg.path.starts_with(&base) {
            return Err("workspace root and registry must be separate".into());
        }
        let sources = crate::observer::projects_directory(&base)?;
        registered_git_from(
            |id| crate::observer::live_resolve(db, &base, &sources, id),
            ws,
        )
    })?;
    let commit = repository.verified_head(Duration::from_secs(10), false)?;
    let tree = source_oid(&repository, &["rev-parse", &format!("{commit}^{{tree}}")])?;
    let mut rev = tempfile::tempfile()?;
    writeln!(rev, "{tree}")?;
    rev.rewind()?;
    fs::write(
        stage.join("pack"),
        source_git(
            &repository,
            &["pack-objects", "--stdout", "--revs"],
            rev.into(),
        )?,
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

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{fixture::Directory, project_catalog::registered_git_from};
    use rustix::fs::{Mode, OFlags, open};

    #[test]
    fn cached_diff_checks_only_candidate_changes() -> Result<(), Failure> {
        let source = tempfile::tempdir()?;
        let root = source.path();
        git(root, &["init", "--quiet", "--template="], Stdio::null())?;
        fs::write(root.join("existing"), b"preexisting whitespace  \n")?;
        git(root, &["add", "existing"], Stdio::null())?;
        let tree = oid(root, &["write-tree"])?;
        let mut rev = tempfile::tempfile()?;
        writeln!(rev, "{tree}")?;
        rev.rewind()?;
        let pack = git(root, &["pack-objects", "--stdout", "--revs"], rev.into())?;

        for (line, valid) in [("+clean", true), ("+bad  ", false)] {
            let stage = tempfile::tempdir()?;
            fs::write(stage.path().join("pack"), &pack)?;
            let patch = format!(
                "diff --git a/new b/new\nnew file mode 100644\n--- /dev/null\n+++ b/new\n@@ -0,0 +1 @@\n{line}\n"
            );
            fs::write(stage.path().join("input"), patch)?;
            let destination = tempfile::tempdir()?;
            apply(destination.path(), stage.path(), &tree)?;
            git(
                destination.path(),
                &["checkout-index", "--all", "--force"],
                Stdio::null(),
            )?;
            assert_eq!(
                git(
                    destination.path(),
                    &["diff", "--cached", "--check"],
                    Stdio::null()
                )
                .is_ok(),
                valid
            );
        }
        Ok(())
    }

    #[test]
    fn registered_source_git_accepts_exact_foreign_owned_root() -> Result<(), Failure> {
        let temp = tempfile::tempdir()?;
        let root = temp.path().canonicalize()?;
        let setup = |args: &[&str]| -> Result<std::process::Output, Failure> {
            Ok(Command::new("/usr/bin/git")
                .env_clear()
                .env("PATH", "/usr/bin:/bin")
                .env("GIT_CONFIG_NOSYSTEM", "1")
                .env("GIT_CONFIG_GLOBAL", "/dev/null")
                .current_dir(&root)
                .args(args)
                .output()?)
        };
        assert!(setup(&["init", "--quiet", "--template="])?.status.success());
        assert!(
            setup(&[
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "--allow-empty",
                "-qm",
                "initial"
            ])?
            .status
            .success()
        );

        // Git's built-in test switch simulates a checkout owned by another UID.
        let unsafe_result = Command::new("/usr/bin/git")
            .env_clear()
            .env("PATH", "/usr/bin:/bin")
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_CONFIG_GLOBAL", "/dev/null")
            .env("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
            .current_dir(&root)
            .args(["rev-parse", "HEAD"])
            .output()?;
        assert!(!unsafe_result.status.success());

        let worktree = Directory::from_fd(open(
            &root,
            OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW,
            Mode::empty(),
        )?);
        let repository =
            registered_git_from(|_| Ok(("test".into(), root.clone(), worktree)), "test")?;
        let commit = repository.verified_head(Duration::from_secs(10), false)?;
        let tree = source_oid(&repository, &["rev-parse", &format!("{commit}^{{tree}}")])?;

        // Inject the same ownership simulation inside the existing sandbox
        // before its fixed -- separator, keeping the production Git argv.
        let original = fixture_git_command(&repository.path, &repository.gitdir, None)?;
        let mut simulated = Command::new("/usr/bin/bwrap");
        let mut separator_seen = false;
        for arg in original.get_args() {
            if !separator_seen && arg == "--" {
                simulated.args(["--setenv", "GIT_TEST_ASSUME_DIFFERENT_OWNER", "1"]);
                separator_seen = true;
            }
            simulated.arg(arg);
        }
        assert!(separator_seen);
        simulated.args(["rev-parse", "HEAD"]);
        let result = bounded_input(
            &mut simulated,
            &[repository.gitdir.fd()],
            Duration::from_secs(10),
            65536,
            Stdio::null(),
        )
        .map_err(|_| "simulated registered Git failed")?;
        assert_eq!(result.returncode, 0);
        assert_eq!(String::from_utf8(result.stdout)?.trim(), commit);

        let mut rev = tempfile::tempfile()?;
        writeln!(rev, "{tree}")?;
        rev.rewind()?;
        let pack = source_git(
            &repository,
            &["pack-objects", "--stdout", "--revs"],
            rev.into(),
        )?;
        let destination = tempfile::tempdir()?;
        git(
            destination.path(),
            &["init", "--quiet", "--template="],
            Stdio::null(),
        )?;
        let mut pack_input = tempfile::tempfile()?;
        pack_input.write_all(&pack)?;
        pack_input.rewind()?;
        git(
            destination.path(),
            &["index-pack", "--stdin"],
            pack_input.into(),
        )?;
        git(destination.path(), &["read-tree", &tree], Stdio::null())?;
        assert_eq!(oid(destination.path(), &["write-tree"])?, tree);
        Ok(())
    }
}
