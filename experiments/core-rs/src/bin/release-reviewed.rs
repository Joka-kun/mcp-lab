use serde_json::{Value as V, json};
use std::{
    env, fs,
    path::{Path, PathBuf},
    process::Command,
};
type R<T> = Result<T, Box<dyn std::error::Error>>;
fn run(root: &Path, program: &str, args: &[&str]) -> R<String> {
    run_timeout(root, program, args, "120")
}
fn run_timeout(root: &Path, program: &str, args: &[&str], timeout: &str) -> R<String> {
    use std::io::Read;
    use std::process::Stdio;
    let mut child = Command::new("/usr/bin/timeout")
        .arg(timeout)
        .arg(program)
        .args(args)
        .current_dir(root)
        .env("GH_PROMPT_DISABLED", "1")
        .env("GIT_TERMINAL_PROMPT", "0")
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()?;
    let mut bytes = Vec::new();
    child
        .stdout
        .take()
        .ok_or("stdout")?
        .take(1_048_577)
        .read_to_end(&mut bytes)?;
    if bytes.len() > 1_048_576 {
        let _ = child.kill();
        let _ = child.wait();
        return Err("command output exceeded limit".into());
    }
    let status = child.wait()?;
    if !status.success() {
        return Err(format!("{program} failed ({status})").into());
    }
    Ok(String::from_utf8(bytes)?.trim().to_owned())
}
fn git(root: &Path, args: &[&str]) -> R<String> {
    run(root, "git", args)
}
fn gh(root: &Path, args: &[&str]) -> R<V> {
    Ok(serde_json::from_str(&run(root, "gh", args)?)?)
}
fn sha(s: &str) -> bool {
    matches!(s.len(), 40 | 64)
        && s.bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}
fn evidence(root: &Path, repo: &str, head: &str, event: &str) -> R<V> {
    let mut out = json!({});
    for workflow in ["ci.yml", "secrets.yml"] {
        let endpoint = format!(
            "repos/{repo}/actions/workflows/{workflow}/runs?event={event}&head_sha={head}&per_page=1"
        );
        let response = gh(root, &["api", &endpoint])?;
        let r = &response["workflow_runs"][0];
        if r["head_sha"] != head
            || r["event"] != event
            || r["status"] != "completed"
            || r["conclusion"] != "success"
            || r["id"].as_u64().is_none()
            || (event == "push" && r["head_branch"] != "main")
        {
            return Ok(json!({}));
        }
        out[workflow] = r["id"].clone();
    }
    Ok(out)
}
fn main() -> R<()> {
    let mut a = env::args().skip(1);
    let (mut id, mut base, mut head, mut tree) =
        (String::new(), String::new(), String::new(), String::new());
    let mut ci = "github".to_owned();
    let mut mode = "";
    while let Some(k) = a.next() {
        match k.as_str() {
            "--run-id" => id = a.next().ok_or("missing id")?,
            "--base" => base = a.next().ok_or("missing base")?,
            "--head" => head = a.next().ok_or("missing head")?,
            "--tree" => tree = a.next().ok_or("missing tree")?,
            "--ci" => ci = a.next().ok_or("missing ci")?,
            "--confirm-merge" | "--confirm-sync" | "--confirm-deploy" if mode.is_empty() => {
                mode = match k.as_str() {
                    "--confirm-merge" => "merge",
                    "--confirm-sync" => "sync",
                    _ => "deploy",
                }
            }
            _ => return Err("invalid or conflicting arguments".into()),
        }
    }
    if id.len() != 32
        || !id
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        || ![&base, &head, &tree].iter().all(|s| sha(s))
        || base.len() != head.len()
        || head.len() != tree.len()
        || base == head
    {
        return Err("invalid revision or run id".into());
    }
    let root = PathBuf::from(git(Path::new("."), &["rev-parse", "--show-toplevel"])?);
    let branch = format!("mcp-lab/run-{}", &id[..12]);
    if ci == "local" {
        if !mode.is_empty() {
            return Err("local CI cannot publish".into());
        }
        let check = || -> R<()> {
            if !git(&root, &["--no-optional-locks", "status", "--porcelain"])?.is_empty()
                || git(&root, &["rev-parse", "HEAD", "HEAD^{tree}", "HEAD^@"])?
                    .lines()
                    .collect::<Vec<_>>()
                    != [head.as_str(), tree.as_str(), base.as_str()]
            {
                return Err("candidate checkout changed".into());
            }
            Ok(())
        };
        check()?;
        let tmp = tempfile::tempdir()?;
        let status = Command::new("cargo")
            .args([
                "test",
                "--locked",
                "--manifest-path",
                "experiments/core-rs/Cargo.toml",
            ])
            .current_dir(&root)
            .env("MCP_LAB_STATE_DIR", tmp.path())
            .status()?;
        if !status.success() {
            return Err("local tests failed".into());
        }
        check()?;
        println!(
            "{}",
            json!({"status":"local-green","run_id":id,"base":base,"head":head,"tree":tree,"deployment_executed":false})
        );
        return Ok(());
    }
    if ci != "github" {
        return Err("invalid CI mode".into());
    }
    let url = git(&root, &["remote", "get-url", "origin"])?;
    let repo = url
        .strip_prefix("https://github.com/")
        .or_else(|| url.strip_prefix("git@github.com:"))
        .ok_or("invalid origin")?
        .trim_end_matches(".git");
    if repo.split('/').count() != 2
        || !repo.split('/').all(|s| {
            !s.is_empty()
                && !s.starts_with(['.', '-'])
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
        })
    {
        return Err("invalid repository".into());
    }
    let prs = gh(
        &root,
        &[
            "pr", "list", "--repo", repo, "--head", &branch, "--base", "main", "--state", "all",
            "--json", "number",
        ],
    )?;
    let list = prs.as_array().ok_or("invalid PR list")?;
    if list.len() != 1 {
        return Err("expected one PR".into());
    }
    let number = list[0]["number"].as_u64().ok_or("invalid PR number")?;
    let endpoint = format!("repos/{repo}/pulls/{number}");
    let inspect = || -> R<(V, String, V)> {
        let pr = gh(&root, &["api", &endpoint])?;
        for (side, reference, commit) in [
            ("head", branch.as_str(), head.as_str()),
            ("base", "main", base.as_str()),
        ] {
            if pr[side]["ref"] != reference
                || pr[side]["sha"] != commit
                || pr[side]["repo"]["full_name"]
                    .as_str()
                    .unwrap_or("")
                    .to_lowercase()
                    != repo.to_lowercase()
            {
                return Err("PR identity changed".into());
            }
        }
        let commit = gh(&root, &["api", &format!("repos/{repo}/git/commits/{head}")])?;
        if commit["tree"]["sha"] != tree
            || commit["parents"]
                .as_array()
                .is_none_or(|a| a.len() != 1 || a[0]["sha"] != base)
        {
            return Err("candidate tree or parent mismatch".into());
        }
        let current = gh(&root, &["api", &format!("repos/{repo}/branches/main")])?["commit"]["sha"]
            .as_str()
            .ok_or("missing main")?
            .to_owned();
        let (status, ev) = if pr["merged"] == true {
            if pr["merge_commit_sha"] != current {
                return Err("main moved".into());
            }
            let c = gh(
                &root,
                &["api", &format!("repos/{repo}/git/commits/{current}")],
            )?;
            if c["tree"]["sha"] != tree
                || c["parents"]
                    .as_array()
                    .is_none_or(|p| p.len() != 2 || p[0]["sha"] != base || p[1]["sha"] != head)
            {
                return Err("merge tree or parents mismatch".into());
            }
            let ev = evidence(&root, repo, &current, "push")?;
            (
                if ev.as_object().unwrap().is_empty() {
                    "merged-awaiting-green"
                } else {
                    "merged-green"
                },
                ev,
            )
        } else {
            if current != base || pr["state"] != "open" {
                return Err("base moved or PR closed".into());
            }
            let ev = evidence(&root, repo, &head, "pull_request")?;
            (
                if pr["draft"] == true {
                    "draft"
                } else if ev.as_object().unwrap().is_empty() {
                    "awaiting-green"
                } else {
                    "ready-to-merge"
                },
                ev,
            )
        };
        Ok((json!(status), current, ev))
    };
    let (mut status, mut current, mut ev) = inspect()?;
    if mode == "merge" && status == "draft" && !ev.as_object().unwrap().is_empty() {
        run(
            &root,
            "gh",
            &["pr", "ready", &number.to_string(), "--repo", repo],
        )?;
        (status, current, ev) = inspect()?;
    }
    if mode == "merge" && status == "ready-to-merge" {
        run(
            &root,
            "gh",
            &[
                "pr",
                "merge",
                &number.to_string(),
                "--repo",
                repo,
                "--merge",
                "--match-head-commit",
                &head,
            ],
        )?;
        (status, current, ev) = inspect()?;
    }
    if mode == "sync" {
        if status != "merged-green" {
            return Err("sync requires green merge".into());
        }
        if git(&root, &["branch", "--show-current"])? != "main" {
            return Err("sync requires main".into());
        }
        if git(&root, &["rev-parse", "HEAD"])? != base
            || !git(&root, &["status", "--porcelain"])?.is_empty()
        {
            return Err("sync requires clean base checkout".into());
        }
        git(
            &root,
            &[
                "fetch",
                "--no-tags",
                "origin",
                "refs/heads/main:refs/remotes/origin/main",
            ],
        )?;
        if git(&root, &["rev-parse", "refs/remotes/origin/main"])? != current {
            return Err("main moved".into());
        }
        git(&root, &["merge", "--ff-only", &current])?;
    }
    let mut deployment_evidence = json!({});
    if mode == "deploy" {
        if status != "merged-green"
            || git(&root, &["branch", "--show-current"])? != "main"
            || git(&root, &["rev-parse", "HEAD"])? != current
            || git(&root, &["rev-parse", "HEAD^{tree}"])? != tree
            || !git(&root, &["status", "--porcelain"])?.is_empty()
        {
            return Err("deploy requires clean verified main".into());
        }
        let output = run_timeout(
            &root,
            "bash",
            &[
                "scripts/compose-update.sh",
                "--confirm",
                "--expected-head",
                &current,
            ],
            "3600",
        )?;
        for (key, prefix) in [
            ("image", "Updated Core: "),
            ("rollback_image", "Rollback image: "),
            ("state_backup", "State backup: "),
        ] {
            let matches: Vec<_> = output
                .lines()
                .filter_map(|line| line.strip_prefix(prefix))
                .collect();
            if matches.len() != 1 {
                return Err(
                    "deployment returned incomplete evidence; inspect operator receipt".into(),
                );
            }
            let value = if key == "image" {
                matches[0]
                    .split_once(" -> ")
                    .ok_or("invalid image receipt")?
                    .1
            } else {
                matches[0]
            };
            if value.is_empty() || (key == "state_backup" && !value.starts_with('/')) {
                return Err("invalid deployment evidence".into());
            }
            deployment_evidence[key] = json!(value);
        }
    }
    println!(
        "{}",
        json!({"status":status,"main":current,"workflows":ev,"number":number,"run_id":id,"tree":tree,"repository":repo,"branch":branch,"deployment_executed":mode=="deploy","sync_confirmed":mode=="sync","deployment_evidence":deployment_evidence})
    );
    let _ = fs::metadata(&root);
    if mode == "merge" && !status.as_str().unwrap_or("").starts_with("merged-") {
        std::process::exit(2)
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_full_git_object_ids_are_accepted() {
        assert!(sha(&"a".repeat(40)));
        assert!(sha(&"0".repeat(64)));
        assert!(!sha("HEAD"));
        assert!(!sha(&"A".repeat(40)));
        assert!(!sha(&"a".repeat(41)));
    }
}
