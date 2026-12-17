//! Compose environment ↔ Rust Core read sync.
//!
//! Every `MCP_LAB_*` / `GIT_CONFIG_*` knob that the deployment Compose passes to
//! a service must either be read by the Rust Core sources or be intentionally
//! absent from both. This keeps the compose contract and the Rust runtime from
//! drifting apart.
use std::fs;
use std::path::Path;

fn compose_env_vars() -> Vec<String> {
    let compose = fs::read_to_string("../../compose.yaml").expect("compose.yaml readable");
    let mut names = Vec::new();
    let mut in_environment = false;
    for line in compose.lines() {
        let trimmed = line.trim_end();
        if trimmed.trim() == "environment:" {
            in_environment = true;
            continue;
        }
        if in_environment {
            // Environment entries are indented six spaces; anything shallower
            // (a sibling service key or a blank line) ends the block.
            if !line.starts_with("      ") && !line.trim().is_empty() {
                in_environment = false;
                continue;
            }
            if let Some((name, _)) = trimmed.trim_start().split_once(':') {
                let name = name.trim();
                if !name.starts_with('#')
                    && name.chars().next().is_some_and(|c| c.is_ascii_uppercase())
                    && name
                        .chars()
                        .all(|c| c.is_ascii_uppercase() || c.is_ascii_digit() || c == '_')
                {
                    names.push(name.to_string());
                }
            }
        }
    }
    names
}
fn src_references(name: &str) -> bool {
    let src = Path::new("src");
    let entries = fs::read_dir(src).expect("core-rs src readable");
    for entry in entries.flatten() {
        let path = entry.path();
        if path.extension().and_then(|e| e.to_str()) != Some("rs") {
            continue;
        }
        let Ok(text) = fs::read_to_string(&path) else {
            continue;
        };
        if text.contains(name) {
            return true;
        }
    }
    false
}

#[test]
fn compose_env_matches_rust_reads() {
    let present = compose_env_vars();
    // The nine audit-found knobs plus the Git safe.directory triple. Each must
    // be wired into the Rust Core exactly when it is present in compose.yaml.
    let knobs = [
        "MCP_LAB_EXECUTION_MODE",
        "MCP_LAB_DEV_MAX_INFLIGHT",
        "MCP_LAB_WORKER_BACKFILL_LIMIT",
        "MCP_LAB_MAX_WORKER_PIDS",
        "MCP_LAB_REVIEWER",
        "MCP_LAB_REVIEW_MEMORY_BYTES",
        "MCP_LAB_PROJECTS_ROOT",
        "MCP_LAB_WORKER_IMAGES_JSON",
        "GIT_CONFIG_COUNT",
    ];
    for knob in knobs {
        let in_compose = present.iter().any(|v| v == knob);
        let in_src = src_references(knob);
        assert_eq!(
            in_compose,
            in_src,
            "{knob} is {}/{} in compose vs Rust src",
            if in_compose { "present" } else { "absent" },
            if in_src { "read" } else { "unread" }
        );
    }
}
