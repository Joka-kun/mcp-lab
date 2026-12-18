//! A display projection of local Git configuration. Never transport URLs.
use std::{
    collections::BTreeMap,
    net::Ipv6Addr,
    time::{Duration, Instant},
};

use serde::Serialize;
use unicode_normalization::UnicodeNormalization;

use crate::{
    Failure, Payload,
    native_process::Output,
    project_name::{python_printable, python_word},
};

const CONFIG: &[&str] = &[
    "config",
    "--null",
    "--includes",
    "--get-regexp",
    r"^(remote\..*\.(url|pushurl)|url\..*\.(insteadof|pushinsteadof))$",
];
const REDACTED: &str = "[redacted remote URL]";
const MAX_REMOTES: usize = 64;
const MAX_LOOKUPS: usize = 16;
const LOOKUP_BUDGET: Duration = Duration::from_secs(3);

#[derive(Serialize)]
pub(super) struct Remote {
    name: String,
    fetch_url: String,
    push_url: String,
}

fn valid_name(name: &str) -> bool {
    let mut chars = name.chars();
    chars.next().is_some_and(python_word)
        && chars.clone().take(256).count() <= 255
        && chars.all(|c| python_word(c) || matches!(c, '.' | '/' | '-'))
}

fn host_valid(host: &str) -> bool {
    if let Some(ip) = host.strip_prefix('[').and_then(|s| s.strip_suffix(']')) {
        return ip.parse::<Ipv6Addr>().is_ok();
    }
    let mut bytes = host.bytes();
    bytes
        .next()
        .is_some_and(|b| b.is_ascii_alphanumeric() || b == b'_')
        && bytes.all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'-'))
        && !host.contains("..")
}

fn host_and_tail(value: &str) -> Option<(&str, &str)> {
    let size = if value.starts_with('[') {
        value.find(']')? + 1
    } else {
        value.find(':').unwrap_or(value.len())
    };
    Some(value.split_at(size))
}

fn uri_addr(endpoint: &str) -> Option<String> {
    let (scheme, address) = endpoint.split_once("://")?;
    let scheme = scheme.to_ascii_lowercase();
    if !matches!(
        scheme.as_str(),
        "http" | "https" | "ssh" | "git" | "file" | "ftp" | "ftps" | "git+ssh" | "ssh+git"
    ) || endpoint.contains(char::is_whitespace)
    {
        return None;
    }
    let (authority, path) = address.split_at(address.find('/').unwrap_or(address.len()));
    let host_port = match authority.split_once('@') {
        Some((_, host)) if !host.contains('@') => host,
        Some(_) => return None,
        None => authority,
    };
    // Match the projected URI boundary of urllib.parse: compatibility
    // characters in a discarded user name cannot be authority delimiters.
    if !authority.is_ascii()
        && authority
            .chars()
            .filter(|c| !matches!(c, '@' | ':' | '?' | '#'))
            .nfkc()
            .any(|c| matches!(c, '/' | '?' | '#' | '@' | ':'))
    {
        return None;
    }
    if authority.contains('[') != authority.contains(']')
        || (authority.contains('[') && !host_port.starts_with('['))
    {
        return None;
    }
    if scheme == "file" {
        if !path.starts_with('/') || path.starts_with("//") {
            return None;
        }
        if authority.is_empty() {
            return Some(format!("file://{path}"));
        }
    }
    let (host, tail) = host_and_tail(host_port)?;
    if !host_valid(host) {
        return None;
    }
    if !tail.is_empty() {
        let port = tail.strip_prefix(':')?;
        if scheme == "file"
            || port.is_empty()
            || port.len() > 5
            || !port.bytes().all(|b| b.is_ascii_digit())
            || port.parse::<u16>().ok().filter(|n| *n > 0).is_none()
        {
            return None;
        }
    }
    Some(format!("{scheme}://{host_port}{path}"))
}

fn scp_addr(endpoint: &str) -> Option<&str> {
    let address = match endpoint.split_once('@') {
        Some((user, address))
            if !user.is_empty()
                && user
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"_.%+~-".contains(&b)) =>
        {
            address
        }
        Some(_) => return None,
        None => endpoint,
    };
    let (host, tail) = host_and_tail(address)?;
    let path = tail.strip_prefix(':')?;
    (host_valid(host) && !path.is_empty() && !path.starts_with(':') && !path.contains('@'))
        .then_some(address)
}

fn redact(url: &str) -> String {
    if url.is_empty()
        || url.chars().take(16_385).count() > 16_384
        || url.trim() != url
        || url.contains(['\\', '\u{fffd}'])
        || !url.chars().all(python_printable)
    {
        return REDACTED.into();
    }
    let end = url.find(['?', '#']).unwrap_or(url.len());
    let endpoint = &url[..end];
    if endpoint.contains("://") {
        return uri_addr(endpoint).unwrap_or_else(|| REDACTED.into());
    }
    if let Some(address) = scp_addr(endpoint) {
        return address.into();
    }
    // A colon before any slash is SCP/helper syntax, never a local path.
    if !endpoint.is_empty()
        && !endpoint.starts_with("//")
        && !endpoint[..endpoint.find('/').unwrap_or(endpoint.len())].contains(':')
        && !endpoint.contains('@')
    {
        return endpoint.into();
    }
    REDACTED.into()
}

#[derive(Default)]
struct Urls<'a> {
    fetch: Option<&'a str>,
    push: Option<&'a str>,
    multiple: bool,
}

impl<'a> Urls<'a> {
    fn record(&mut self, field: &str, value: &'a str) {
        let slot = match field {
            "url" => &mut self.fetch,
            "pushurl" => &mut self.push,
            _ => return,
        };
        if slot.is_some() {
            self.multiple = true;
        } else {
            *slot = Some(value);
        }
    }
}

pub(super) fn read(
    run: impl FnMut(&[&str], Duration) -> Result<Output, Failure>,
) -> Result<Payload, Failure> {
    #[derive(Serialize)]
    struct Remotes {
        remotes: Vec<Remote>,
    }
    Payload::object(Remotes {
        remotes: project(run)?,
    })
}

// A prefix covers a contiguous lexical interval. Once nested intervals
// are removed, only the immediate predecessor can match a URL.
enum Rewrites<'a> {
    Small(Vec<&'a str>),
    Sorted(Vec<&'a str>),
}
impl<'a> Rewrites<'a> {
    fn new(mut values: Vec<&'a str>) -> Self {
        if values.len() <= 16 {
            return Self::Small(values);
        }
        values.sort_unstable();
        values.dedup_by(|next, prev| next.starts_with(*prev));
        Self::Sorted(values)
    }
    fn matches(&self, url: &str) -> bool {
        match self {
            Self::Small(values) => values.iter().any(|p| url.starts_with(p)),
            Self::Sorted(values) => values
                .partition_point(|p| *p <= url)
                .checked_sub(1)
                .is_some_and(|i| url.starts_with(values[i])),
        }
    }
}

pub(super) fn project(
    mut run: impl FnMut(&[&str], Duration) -> Result<Output, Failure>,
) -> Result<Vec<Remote>, Failure> {
    let config = run(CONFIG, Duration::from_secs(5))?;
    if config.returncode == 1 && config.stdout.is_empty() && config.stderr.is_empty() {
        return Ok(Vec::new());
    }
    let data = config
        .stdout
        .strip_suffix('\0')
        .filter(|_| config.returncode == 0)
        .ok_or("could not read Git remotes for display")?;
    let mut remotes = BTreeMap::<&str, Urls<'_>>::new();
    let mut prefixes = Vec::new();
    for record in data.split('\0') {
        let (key, value) = record.split_once('\n').unwrap_or((record, ""));
        let Some(remote) = key.strip_prefix("remote.") else {
            let rewrite = key.starts_with("url.")
                && (key.ends_with(".insteadof") || key.ends_with(".pushinsteadof"));
            // Ambiguous records can only force the native rewrite path.
            prefixes.push(if rewrite { value } else { "" });
            continue;
        };
        let Some((name, field)) = remote.rsplit_once('.') else {
            continue;
        };
        if !record.contains('\n') || !valid_name(name) {
            continue;
        }
        if !matches!(field, "url" | "pushurl") {
            continue;
        }
        // Only the first MAX_REMOTES names in lexical order are observable.
        // Once evicted, a name cannot become eligible again: the cutoff only
        // decreases. Retain one URL per field and an ambiguity bit.
        if remotes.len() == MAX_REMOTES
            && remotes
                .last_key_value()
                .is_some_and(|(last, _)| name > *last)
        {
            continue;
        }
        remotes.entry(name).or_default().record(field, value);
        if remotes.len() > MAX_REMOTES {
            remotes.pop_last();
        }
    }

    let deadline = Instant::now() + LOOKUP_BUDGET;
    let mut probes = 0;
    let mut effective = |name, push| {
        let left = deadline.saturating_duration_since(Instant::now());
        if probes >= MAX_LOOKUPS || left.is_zero() {
            return REDACTED.into();
        }
        probes += 1;
        let words: &[&str] = if push {
            &["remote", "get-url", "--push", "--", name]
        } else {
            &["remote", "get-url", "--", name]
        };
        run(words, left.min(Duration::from_secs(1)))
            .ok()
            .filter(|output| output.returncode == 0)
            // Drop exactly one delimiter; an embedded LF must not be hidden.
            .and_then(|output| output.stdout.strip_suffix('\n').map(redact))
            .unwrap_or_else(|| REDACTED.into())
    };
    let rewrites = Rewrites::new(prefixes);
    Ok(remotes
        .into_iter()
        .take(MAX_REMOTES)
        .map(|(name, urls)| {
            let (fetch_url, push_url) = match urls.fetch {
                Some(fetch)
                    if !urls.multiple
                        && !fetch.is_empty()
                        && urls.push.is_none_or(|url| !url.is_empty())
                        && !std::iter::once(fetch)
                            .chain(urls.push)
                            .any(|url| rewrites.matches(url)) =>
                {
                    let fetch_url = redact(fetch);
                    let push_url = match urls.push {
                        Some(push) if push != fetch => redact(push),
                        _ => fetch_url.clone(),
                    };
                    (fetch_url, push_url)
                }
                _ => (effective(name, false), effective(name, true)),
            };
            Remote {
                name: name.into(),
                fetch_url,
                push_url,
            }
        })
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rewrite_index_matches_linear_scan() {
        let mut prefixes = vec![
            "ssh:", "ssh://", "git@", "git@x", "https://", "é", "a", "aa", "a/b", "b", "br", "bx",
            "c", "d", "e", "f", "g", "z", "a", "xyz", "",
        ];
        while !prefixes.is_empty() {
            let index = Rewrites::new(prefixes.clone());
            for url in [
                "", "0", "ssh://x", "git@x", "git", "https://", "éx", "a!", "ab", "bb", "br", "by",
                "zz", "xyza",
            ] {
                assert_eq!(
                    index.matches(url),
                    prefixes.iter().any(|p| url.starts_with(p)),
                    "{url}"
                );
            }
            prefixes.pop();
        }
    }

    #[test]
    fn identical_fetch_and_push_keep_redaction() {
        for (url, expected) in [
            (
                "https://user:secret@public.invalid/repo?token=hidden",
                "https://public.invalid/repo",
            ),
            ("https://public.invalid/repo", "https://public.invalid/repo"),
            ("bad\\url", REDACTED),
        ] {
            for push in ["", url] {
                let mut config = format!("remote.origin.url\n{url}\0");
                if !push.is_empty() {
                    config.push_str(&format!("remote.origin.pushurl\n{push}\0"));
                }
                let rows = project(|words, _| {
                    assert_eq!(words, CONFIG);
                    Ok(Output {
                        returncode: 0,
                        stdout: std::mem::take(&mut config),
                        stderr: String::new(),
                    })
                })
                .unwrap();
                assert_eq!(rows.len(), 1);
                assert_eq!(rows[0].fetch_url, expected);
                assert_eq!(rows[0].push_url, expected);
            }
        }
    }

    #[test]
    fn no_rewrite_uses_one_config_read() {
        let mut calls = 0;
        let mut config: String = (0..32)
            .map(|i| format!("remote.origin{i}.url\nhttps://public.invalid/{i}\0"))
            .collect();
        config.push_str("url.https://elsewhere.invalid/.pushinsteadof\nunrelated:\0");
        let result = read(|words, _| {
            calls += 1;
            assert_eq!(words, CONFIG);
            Ok(Output {
                returncode: 0,
                stdout: std::mem::take(&mut config),
                stderr: String::new(),
            })
        })
        .unwrap();
        assert_eq!(calls, 1);
        assert_eq!(result.structured["remotes"].as_array().unwrap().len(), 32);
    }

    #[test]
    fn bounded_inventory_preserves_lexical_selection_and_duplicate_fallback() {
        let mut config: String = (0..100)
            .rev()
            .map(|i| format!("remote.origin{i:03}.url\nhttps://public.invalid/{i}\0"))
            .collect();
        // A retained name can have a later push URL or duplicate fetch URL.
        config.push_str("remote.origin001.pushurl\nssh://push.invalid/one\0");
        config.push_str("remote.origin002.url\nhttps://duplicate.invalid/two\0");
        // An evicted name cannot re-enter the displayed prefix.
        config.push_str("remote.origin099.pushurl\nssh://ignored.invalid/ninety-nine\0");
        let mut calls = Vec::new();
        let rows = project(|words, _| {
            if words == CONFIG {
                return Ok(Output {
                    returncode: 0,
                    stdout: std::mem::take(&mut config),
                    stderr: String::new(),
                });
            }
            calls.push(
                words
                    .iter()
                    .map(|word| word.to_string())
                    .collect::<Vec<_>>(),
            );
            Ok(Output {
                returncode: 0,
                stdout: "https://resolved.invalid/two\n".into(),
                stderr: String::new(),
            })
        })
        .unwrap();
        assert_eq!(rows.len(), MAX_REMOTES);
        for (i, row) in rows.iter().enumerate() {
            assert_eq!(row.name, format!("origin{i:03}"));
        }
        assert_eq!(rows[1].push_url, "ssh://push.invalid/one");
        assert_eq!(rows[2].fetch_url, "https://resolved.invalid/two");
        assert_eq!(rows[2].push_url, "https://resolved.invalid/two");
        assert_eq!(calls.len(), 2);
        assert!(calls.iter().all(|args| args.last().unwrap() == "origin002"));
    }

    #[test]
    fn lookup_budget_and_failure_do_not_display_raw_process_output() {
        let mut commands = 0;
        let mut config: String = (0..100)
            .map(|i| format!("remote.origin{i:03}.url\nfixture:{i}\0"))
            .collect();
        config.push_str("url.https://public.invalid/.insteadof\nfixture:\0");
        let result = read(|words, timeout| {
            commands += 1;
            let output = if words == CONFIG {
                Output {
                    returncode: 0,
                    stdout: std::mem::take(&mut config),
                    stderr: String::new(),
                }
            } else {
                assert!(timeout <= Duration::from_secs(1));
                assert_eq!(&words[..2], &["remote", "get-url"]);
                Output {
                    returncode: 128,
                    stdout: "synthetic-stdout".into(),
                    stderr: "synthetic-stderr".into(),
                }
            };
            Ok(output)
        })
        .unwrap();
        assert_eq!(commands, 1 + MAX_LOOKUPS);
        let rows = result.structured["remotes"].as_array().unwrap();
        assert_eq!(rows.len(), MAX_REMOTES);
        assert!(
            rows.iter()
                .all(|row| row["fetch_url"] == REDACTED && row["push_url"] == REDACTED)
        );
    }
}
