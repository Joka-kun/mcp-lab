//! The existing operator command's workspace-add fragment, for closed fixtures only.
use std::{
    env,
    ffi::{OsStr, OsString},
    io::{self, Write},
    path::PathBuf,
};

use crate::{fixture::Fixture, inventory};

const USAGE: &str = "usage: mcp-lab workspace add [-h] name path";
const HELP: &str = "usage: mcp-lab workspace add [-h] name path\n\
\npositional arguments:\n  name\n  path\n\
\noptions:\n  -h, --help  show this help message and exit\n";
const FIXTURE_GATE: &str = "workspace add requires MCP_LAB_SPIKE_DIR and MCP_LAB_SPIKE_WRITABLE=1";

enum Command {
    Help,
    Add { name: String, path: PathBuf },
}

fn negative_argument(value: &str) -> bool {
    let Some(value) = value.strip_prefix('-') else {
        return false;
    };
    let digits = |part: &str| part.bytes().all(|byte| byte.is_ascii_digit());
    match value.split_once('.') {
        Some((integer, fraction)) => !fraction.is_empty() && digits(integer) && digits(fraction),
        None => !value.is_empty() && digits(value),
    }
}

fn parse(mut args: impl Iterator<Item = OsString>) -> Result<Command, &'static str> {
    if args.next().as_deref() != Some(OsStr::new("add")) {
        return Err("only workspace add is supported by this fixture CLI");
    }
    let mut name = None;
    let mut path = None;
    let mut extra = false;
    let mut options = true;
    for arg in args {
        let value = arg.into_string().map_err(|_| "arguments must be UTF-8")?;
        if options {
            match value.as_str() {
                "-h" | "--h" | "--he" | "--hel" | "--help" => return Ok(Command::Help),
                "--" => {
                    options = false;
                    continue;
                }
                _ if value.starts_with('-') && value != "-" && !negative_argument(&value) => {
                    extra = true;
                    continue;
                }
                _ => {}
            }
        }
        if name.is_none() {
            name = Some(value);
        } else if path.is_none() {
            path = Some(PathBuf::from(value));
        } else {
            extra = true;
        }
    }
    match (name, path) {
        (None, _) => Err("the following arguments are required: name, path"),
        (Some(_), None) => Err("the following arguments are required: path"),
        (Some(_), Some(_)) if extra => Err("unrecognized arguments"),
        (Some(name), Some(path)) => Ok(Command::Add { name, path }),
    }
}

fn execute(command: Command) -> Result<(), &'static str> {
    let mut out = io::stdout().lock();
    match command {
        Command::Help => out.write_all(HELP.as_bytes()),
        Command::Add { name, path } => {
            if env::var_os("MCP_LAB_SPIKE_WRITABLE").as_deref() != Some(OsStr::new("1")) {
                return Err(FIXTURE_GATE);
            }
            // Never consult MCP_LAB_STATE_DIR, MCP_LAB_ROOT, or the cwd.
            let root = env::var_os("MCP_LAB_SPIKE_DIR").ok_or(FIXTURE_GATE)?;
            let path_root = PathBuf::from(root);
            let fixture = Fixture::open_disposable(&path_root, true)
                .map_err(|_| "workspace add requires a private fixture below /tmp")?;
            let result = inventory::workspace_add(&fixture, &name, &path)?;
            serde_json::to_writer_pretty(&mut out, &result)
                .map_err(|_| "could not write workspace JSON")?;
            out.write_all(b"\n")
        }
    }
    .and_then(|_| out.flush())
    .map_err(|_| "could not write workspace CLI output")
}

pub(super) fn run(args: impl Iterator<Item = OsString>) -> i32 {
    let command = match parse(args) {
        Ok(command) => command,
        Err(message) => {
            eprintln!("{USAGE}\nmcp-lab workspace add: error: {message}");
            return 2;
        }
    };
    if let Err(message) = execute(command) {
        eprintln!("mcp-lab: {message}");
        1
    } else {
        0
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::OsString;

    fn parse_args(args: &[&str]) -> Result<Command, &'static str> {
        parse(args.iter().copied().map(OsString::from))
    }

    #[test]
    fn help_shortcuts_are_recognized() {
        for flag in ["-h", "--help"] {
            assert!(matches!(parse_args(&["add", flag]), Ok(Command::Help)));
        }
    }

    #[test]
    fn add_requires_name_and_path_without_extras() {
        assert!(matches!(
            parse_args(&["add", "proj", "/tmp/proj"]),
            Ok(Command::Add { .. })
        ));
        assert!(parse_args(&["add", "proj"]).is_err());
        assert!(parse_args(&["add"]).is_err());
        assert!(parse_args(&["add", "proj", "/tmp/proj", "extra"]).is_err());

    }
}
