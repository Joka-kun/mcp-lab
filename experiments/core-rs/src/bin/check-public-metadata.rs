use regex_lite::Regex;
use std::{
    fs,
    path::Path,
    process::{self, Command},
};

fn main() {
    let root = Command::new("git")
        .args(["rev-parse", "--show-toplevel"])
        .output()
        .expect("git");
    assert!(root.status.success());
    std::env::set_current_dir(String::from_utf8(root.stdout).unwrap().trim()).unwrap();
    let rules = [
        ("user home path", r"/(?:home|Users)/[A-Za-z0-9._-]+(?:/|\b)"),
        ("private mount path", r#"/(?:olympus|run/media|Volumes)/[^\s`'"/]+"#),
        ("private IPv4 address", r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"),
        ("personal email", r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ].map(|(label, pattern)| (label, Regex::new(pattern).unwrap()));
    let output = Command::new("git")
        .args([
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
        ])
        .output()
        .expect("git");
    assert!(output.status.success());
    let paths = String::from_utf8(output.stdout).expect("UTF-8 paths");
    let mut names: Vec<_> = paths.split('\0').collect();
    names.sort_unstable();
    names.dedup();
    let mut count = 0;
    for name in names {
        if !(name.ends_with(".md")
            || name.starts_with(".beads/")
            || matches!(name, "versions/components.lock.json" | ".env.example"))
        {
            continue;
        }
        let path = Path::new(name);
        if !fs::symlink_metadata(path).is_ok_and(|m| m.is_file()) {
            continue;
        }
        let content = fs::read_to_string(path).expect("public metadata must be UTF-8");
        for (line_no, line) in content.lines().enumerate() {
            for (label, rule) in &rules {
                let found = rule.find_iter(line).any(|m| {
                    if *label != "personal email" {
                        return true;
                    }
                    let domain = m.as_str().rsplit('@').next().unwrap().to_ascii_lowercase();
                    ![
                        "example.com",
                        "example.org",
                        "example.net",
                        "example.test",
                        "example.invalid",
                        "users.noreply.github.com",
                    ]
                    .contains(&domain.as_str())
                        && ![".service", ".socket", ".timer"]
                            .iter()
                            .any(|suffix| domain.ends_with(suffix))
                });
                if found {
                    println!("{name}:{}: {label}", line_no + 1);
                    count += 1;
                }
            }
        }
    }
    println!("Public metadata findings: {count}");
    if count > 0 {
        process::exit(1)
    }
}
