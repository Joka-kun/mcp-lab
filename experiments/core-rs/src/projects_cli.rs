//! Project catalog inspection commands: `project show` and `project github`.
//!
//! Ported from `src/mcp_lab/projects.py` (get_project, inspect_github_project).

use std::{process::Command, time::Duration};

use rusqlite::OptionalExtension;
use serde_json::{Value, json};

use crate::{Failure, Payload, fixture::Fixture, native_process};

const GITHUB_SECTIONS: [&str; 7] = [
    "repository",
    "issues",
    "pulls",
    "branches",
    "commits",
    "actions",
    "releases",
];

fn github_fields(section: &str) -> &'static [&'static str] {
    match section {
        "repository" => &[
            "id",
            "full_name",
            "description",
            "private",
            "default_branch",
            "html_url",
            "archived",
            "has_issues",
        ],
        "issues" => &["number", "title", "state", "html_url", "updated_at"],
        "pulls" => &[
            "number",
            "title",
            "state",
            "draft",
            "html_url",
            "updated_at",
        ],
        "branches" => &["name", "protected", "commit"],
        "commits" => &["sha", "commit", "html_url"],
        "actions" => &[
            "id",
            "name",
            "status",
            "conclusion",
            "head_sha",
            "html_url",
            "updated_at",
        ],
        "releases" => &[
            "id",
            "tag_name",
            "name",
            "draft",
            "prerelease",
            "html_url",
            "published_at",
        ],
        _ => &[],
    }
}

fn get_project(fixture: &Fixture<'_>, project_id: &str) -> Result<Value, Failure> {
    let db = fixture.database()?;
    let row = db
        .query_row(
            "SELECT projects.*, workspaces.root_path AS path
             FROM projects LEFT JOIN workspaces ON workspaces.id = projects.workspace_id
             WHERE projects.id = ?1",
            [project_id],
            |row| {
                let remote: Option<String> = row.get("remote")?;
                let repository: Option<String> = row.get("repository")?;
                let mode = if remote.is_some() {
                    "hybrid"
                } else if repository.is_some() {
                    "github"
                } else {
                    "local"
                };
                Ok(json!({
                    "id": row.get::<_, String>("id")?,
                    "name": row.get::<_, String>("name")?,
                    "mode": mode,
                    "workspace_id": row.get::<_, Option<String>>("workspace_id")?,
                    "path": row.get::<_, Option<String>>("path")?,
                    "repository": repository,
                    "remote": remote,
                }))
            },
        )
        .optional()?;
    row.ok_or_else(|| "unknown project ID".into())
}

/// `project show <project_id>`: one catalogued project as a JSON object.
pub(super) fn project_show(fixture: &Fixture<'_>, project_id: &str) -> Result<Payload, Failure> {
    Payload::object(get_project(fixture, project_id)?)
}

/// `project github <project_id> <section> [--limit N]`: bounded GitHub inspection.
pub(super) fn project_github(
    fixture: &Fixture<'_>,
    project_id: &str,
    section: &str,
    limit: u16,
) -> Result<Payload, Failure> {
    if !(1..=20).contains(&limit) {
        return Err("--limit must be between 1 and 20".into());
    }
    if !GITHUB_SECTIONS.contains(&section) {
        return Err("unknown GitHub inspection section".into());
    }
    let project = get_project(fixture, project_id)?;
    let repository = project["repository"]
        .as_str()
        .ok_or("this project has no GitHub connection")?;
    let executable = which_gh().ok_or("GitHub inspection requires the gh CLI")?;
    let mut endpoint = format!("repos/{repository}");
    if section != "repository" {
        if section == "actions" {
            endpoint.push_str("/actions/runs");
        } else {
            endpoint.push('/');
            endpoint.push_str(section);
        }
    }
    let mut command = Command::new(&executable);
    command.args(["--method", "GET", &endpoint]);
    if section != "repository" {
        command.args(["-f", &format!("per_page={limit}")]);
    }
    command.env_clear();
    command.env("PATH", "/usr/bin:/bin");
    command.env("GH_TOKEN", std::env::var("GH_TOKEN").unwrap_or_default());
    let output =
        native_process::bounded(&mut command, &[], Duration::from_secs(30), 2 * 1024 * 1024)
            .map_err(|error| format!("GitHub inspection failed: {error:?}"))?;
    if output.returncode != 0 {
        return Err(format!("GitHub inspection failed: {}", output.stderr.trim()).into());
    }
    let data: Value = serde_json::from_str(&output.stdout)
        .map_err(|_| "unexpected GitHub project response".to_string())?;
    let rows: Vec<Value> = if section == "repository" {
        vec![data]
    } else if section == "actions" {
        data.get("workflow_runs")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default()
    } else {
        data.as_array().cloned().unwrap_or_default()
    };
    let fields = github_fields(section);
    let public_rows: Vec<Value> = rows
        .iter()
        .take(limit as usize)
        .filter(|row| !(section == "issues" && row.get("pull_request").is_some()))
        .map(|row| {
            let mut selected = serde_json::Map::new();
            for field in fields {
                if let Some(value) = row.get(*field) {
                    selected.insert((*field).to_string(), value.clone());
                }
            }
            if matches!(section, "branches" | "commits") {
                if let Some(commit) = selected.get("commit").and_then(Value::as_object) {
                    let keep: &[&str] = if section == "branches" {
                        &["sha"]
                    } else {
                        &["message"]
                    };
                    let mut sub = serde_json::Map::new();
                    for field in keep {
                        if let Some(value) = commit.get(*field) {
                            sub.insert((*field).to_string(), value.clone());
                        }
                    }
                    selected.insert("commit".into(), Value::Object(sub));
                }
            }
            Value::Object(selected)
        })
        .collect();
    let result = if section == "repository" {
        public_rows.into_iter().next().unwrap_or(Value::Null)
    } else {
        Value::Array(public_rows)
    };
    Payload::object(result)
}

fn which_gh() -> Option<std::path::PathBuf> {
    let path = std::env::var_os("PATH")?;
    std::env::split_paths(&path)
        .map(|dir| dir.join("gh"))
        .find(|candidate| candidate.is_file())
}
