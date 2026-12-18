//! The pinned, inert Git skill assets; no state or transport.
use std::{collections::HashSet, path::PathBuf, sync::LazyLock};

use serde::{Deserialize, Serialize};
use sha1::{Digest, Sha1};

use crate::{
    Failure, Payload,
    fixture::{Directory, Fixture},
    python_text::{is_line_break, is_whitespace},
};

const MAX_SKILL_BYTES: u64 = 64 * 1024;
const ASSET_MANIFEST: &str = include_str!("../../../versions/components.lock.json");
#[derive(Deserialize)]
struct SkillPin {
    id: String,
    path: String,
    blob_sha: String,
}

#[derive(Deserialize)]
struct SkillBundle {
    version: String,
    commit: String,
    skills: Vec<SkillPin>,
}

static PINS: LazyLock<Result<SkillBundle, Failure>> =
    LazyLock::new(|| read_skill_pins(ASSET_MANIFEST));

fn git_hex(value: &str) -> bool {
    value.len() == 40
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn read_skill_pins(source: &str) -> Result<SkillBundle, Failure> {
    let manifest = crate::parse_unique_json(source.as_bytes())?;
    if manifest["schema_version"] != 1 || manifest["product"] != "MCP Lab" {
        return Err("unsupported component manifest".into());
    }
    let mut matched = manifest["components"]
        .as_array()
        .ok_or("missing components")?
        .iter()
        .filter(|item| item["id"] == "superpowers");
    let bundle = SkillBundle::deserialize(matched.next().ok_or("missing Superpowers pin")?)?;
    if matched.next().is_some()
        || bundle.version.is_empty()
        || !git_hex(&bundle.commit)
        || bundle.skills.is_empty()
        || bundle.skills.len() > 128
    {
        return Err("invalid Superpowers pins".into());
    }
    let mut ids = HashSet::new();
    for pin in &bundle.skills {
        let alnum = |b: u8| b.is_ascii_lowercase() || b.is_ascii_digit();
        if !pin.id.bytes().next().is_some_and(alnum)
            || pin.id.len() > 63
            || !pin.id.bytes().all(|b| alnum(b) || b == b'-')
            || !ids.insert(&pin.id)
            || pin.path != format!("_vendor/superpowers/skills/{}/SKILL.md", pin.id)
            || !git_hex(&pin.blob_sha)
        {
            return Err("invalid or duplicate Superpowers skill pin".into());
        }
    }
    Ok(bundle)
}

fn read_pinned_skill(dir: &Directory, pin: &SkillPin) -> Result<String, Failure> {
    let data = dir
        .subdir(&pin.id)?
        .read_file("SKILL.md", MAX_SKILL_BYTES)?;
    // Git blob identity from the trusted tracked manifest, not an auth check.
    let mut hash = Sha1::new();
    hash.update(format!("blob {}\0", data.len()));
    hash.update(&data);
    let blob = crate::lower_hex(&hash.finalize());
    if blob != pin.blob_sha {
        return Err("skill does not match the pinned Git blob identity".into());
    }
    Ok(String::from_utf8(data)?)
}

fn skill_summary(content: &str) -> String {
    let frontmatter = content
        .strip_prefix("---\n")
        .and_then(|tail| tail.split_once("---"))
        .map_or("", |(frontmatter, _)| frontmatter);
    let mut offset = 0;
    let description = frontmatter.split_inclusive('\n').find_map(|line| {
        let rest = &frontmatter[offset..];
        offset += line.len();
        let value = rest.strip_prefix("description:")?;
        // Python's (?m)^description:\s*(.+)$ may consume leading newlines.
        let value_trimmed = value.trim_start_matches(is_whitespace);
        if value_trimmed.is_empty() {
            return value.chars().any(|c| c != '\n').then_some("");
        }
        value_trimmed.split('\n').next()
    });
    let text = description.map_or_else(
        || {
            // Only heading candidates matter: the empty segment from CRLF
            // (or a trailing separator) cannot match the heading prefix.
            content
                .split(is_line_break)
                .find(|line| line.starts_with("# "))
                .unwrap_or("")
                .trim_matches(is_whitespace)
                .trim_start_matches(['#', ' '])
                .trim_matches(is_whitespace)
        },
        |value| value.trim_matches(is_whitespace).trim_matches(['"', '\'']),
    );
    text.chars().take(160).collect()
}

#[derive(Serialize)]
struct SkillSummary<'a> {
    id: &'a str,
    version: &'a str,
    commit: &'a str,
    blob_sha: &'a str,
    size_bytes: usize,
    summary: String,
}

#[derive(Serialize)]
struct SkillInventory<'a> {
    version: &'a str,
    commit: &'a str,
    skills: Vec<SkillSummary<'a>>,
}

fn skill_directory_in(root: &Directory) -> Result<Directory, Failure> {
    root.subdir("_vendor")?
        .subdir("superpowers")?
        .subdir("skills")
}

fn skill_directory(fixture: &Fixture<'_>) -> Result<Directory, Failure> {
    fixture
        .root()
        .subdir("_vendor")?
        .subdir("superpowers")?
        .subdir("skills")
}

pub(super) fn developer_skills_list(fixture: &Fixture<'_>) -> Result<Payload, Failure> {
    list_from(&skill_directory(fixture)?)
}

fn live_directory() -> Result<Directory, Failure> {
    use rustix::fs::{CWD, Mode, OFlags, ResolveFlags, openat2};
    let root = match std::env::var_os("MCP_LAB_SKILLS_ROOT") {
        Some(path) => PathBuf::from(path),
        None => std::env::current_dir()?,
    };
    let path = root.join("_vendor/superpowers/skills");
    let path =
        crate::fixture::checked_path(path.to_str().ok_or("invalid skills path")?.to_owned())?;
    let fd = openat2(
        CWD,
        path.as_str(),
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::CLOEXEC,
        Mode::empty(),
        ResolveFlags::NO_SYMLINKS,
    )?;
    Ok(Directory::from_fd(fd))
}

pub(super) fn live_list() -> Result<Payload, Failure> {
    list_from(&live_directory()?)
}

pub(super) fn live_read(id: &str) -> Result<Payload, Failure> {
    read_from(&live_directory()?, id)
}

fn list_from(dir: &Directory) -> Result<Payload, Failure> {
    let bundle = PINS.as_ref().map_err(|_| "invalid bundled pins")?;
    let mut skills = Vec::with_capacity(bundle.skills.len());
    for pin in &bundle.skills {
        let content = read_pinned_skill(dir, pin)?;
        skills.push(SkillSummary {
            id: &pin.id,
            version: &bundle.version,
            commit: &bundle.commit,
            blob_sha: &pin.blob_sha,
            size_bytes: content.len(),
            summary: skill_summary(&content),
        });
    }
    Payload::object(SkillInventory {
        version: &bundle.version,
        commit: &bundle.commit,
        skills,
    })
}

// Live registry reuse: inventory the pinned, inert skill assets under a
// product root already resolved by the caller.
pub(super) fn developer_skills_list_in(root: &Directory) -> Result<Payload, Failure> {
    list_from(&skill_directory_in(root)?)
}

#[derive(Serialize)]
struct SkillBody<'a> {
    id: &'a str,
    version: &'a str,
    commit: &'a str,
    blob_sha: &'a str,
    size_bytes: usize,
    content: String,
    executable: bool,
}

pub(super) fn developer_skill_read(
    fixture: &Fixture<'_>,
    skill_id: &str,
) -> Result<Payload, Failure> {
    read_from(&skill_directory(fixture)?, skill_id)
}

fn read_from(dir: &Directory, skill_id: &str) -> Result<Payload, Failure> {
    let bundle = PINS.as_ref().map_err(|_| "invalid bundled pins")?;
    let pin = bundle
        .skills
        .iter()
        .find(|pin| pin.id == skill_id)
        .ok_or("skill ID not pinned")?;
    let content = read_pinned_skill(dir, pin)?;
    Payload::object(SkillBody {
        id: &pin.id,
        version: &bundle.version,
        commit: &bundle.commit,
        blob_sha: &pin.blob_sha,
        size_bytes: content.len(),
        content,
        executable: false,
    })
}

// Live registry reuse: read one pinned skill body under a product root
// already resolved by the caller. Only the validated manifest selects the path.
pub(super) fn developer_skill_read_in(
    root: &Directory,
    skill_id: &str,
) -> Result<Payload, Failure> {
    read_from(&skill_directory_in(root)?, skill_id)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_exact_skill_pins_are_accepted() -> Result<(), Failure> {
        let manifest: serde_json::Value = serde_json::from_str(ASSET_MANIFEST)?;
        assert!(!read_skill_pins(ASSET_MANIFEST)?.skills.is_empty());
        for case in ["redirected", "duplicate", "bad_hash"] {
            let mut manifest = manifest.clone();
            let component = manifest["components"]
                .as_array_mut()
                .unwrap()
                .iter_mut()
                .find(|item| item["id"] == "superpowers")
                .unwrap();
            let skills = component["skills"].as_array_mut().unwrap();
            match case {
                "redirected" => skills[0]["path"] = serde_json::json!("../nearby.md"),
                "duplicate" => skills.push(skills[0].clone()),
                "bad_hash" => skills[0]["blob_sha"] = serde_json::json!("z".repeat(40)),
                _ => unreachable!(),
            }
            assert!(read_skill_pins(&manifest.to_string()).is_err(), "{case}");
        }
        Ok(())
    }

    #[test]
    fn manifest_rejects_duplicate_fields_before_selecting_pins() {
        for (original, ambiguous) in [
            (
                "\"schema_version\": 1",
                "\"schema_version\": 2, \"schema_version\": 1",
            ),
            (
                "\"id\": \"superpowers\"",
                "\"id\": \"other\", \"id\": \"superpowers\"",
            ),
            (
                "\"product\": \"MCP Lab\"",
                "\"product\": \"other\", \"product\": \"MCP Lab\"",
            ),
        ] {
            assert!(ASSET_MANIFEST.contains(original));
            let manifest = ASSET_MANIFEST.replacen(original, ambiguous, 1);
            assert!(read_skill_pins(&manifest).is_err(), "{original}");
        }
    }

    #[test]
    fn summaries_match_frontmatter_and_heading_conventions() {
        assert_eq!(
            skill_summary("---\nname: demo\ndescription:  \"Кратко\"  \n---\n# ignored"),
            "Кратко"
        );
        assert_eq!(
            skill_summary("# Heading\n\nDo not return the body."),
            "Heading"
        );
        assert_eq!(
            skill_summary(&format!("# {}!", "é".repeat(160))),
            "é".repeat(160)
        );
    }

    #[test]
    fn heading_fallback_matches_python_splitlines() {
        for separator in [
            "\n", "\r", "\r\n", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\u{0085}", "\u{2028}",
            "\u{2029}",
        ] {
            assert_eq!(
                skill_summary(&format!("Body{separator}# Heading{separator}More body")),
                "Heading",
                "separator {separator:?}",
            );
        }
        // U+001F is whitespace, but does not split a Python string into lines.
        assert_eq!(skill_summary("Body\x1f# Not a heading"), "");
        assert_eq!(skill_summary("# Heading\x1f"), "Heading");
    }

    #[test]
    fn description_and_heading_trim_python_whitespace() {
        for control in '\x1c'..='\x1f' {
            assert_eq!(
                skill_summary(&format!(
                    "---\nname: demo\ndescription:{control}\"Quoted\"{control}\n---\n# fallback"
                )),
                "Quoted",
            );
        }
        assert_eq!(skill_summary("# \u{2003}Heading\u{3000}"), "Heading");
        assert_eq!(
            skill_summary("# \u{200b}Heading\u{200b}"),
            "\u{200b}Heading\u{200b}"
        );
        // Multiline description keeps the Python regex's LF-only behavior.
        assert_eq!(
            skill_summary("---\nname: demo\ndescription: First\u{2028}Next\n---"),
            "First\u{2028}Next",
        );
    }
}
