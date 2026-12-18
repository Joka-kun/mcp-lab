//! Operator setup for the dedicated rootless Docker socket.
use serde_json::{Value, json};
use std::{
    env, fs,
    io::Write,
    os::unix::fs::{MetadataExt, PermissionsExt},
    path::{Path, PathBuf},
    process::Command,
};
type R<T> = Result<T, Box<dyn std::error::Error>>;
fn run(program: &str, args: &[&str]) -> R<String> {
    let o = Command::new("/usr/bin/timeout")
        .arg("300")
        .arg(program)
        .args(args)
        .output()?;
    if !o.status.success() {
        return Err(format!("{program} failed ({})", o.status).into());
    }
    Ok(String::from_utf8(o.stdout)?.trim().to_owned())
}
fn sudo(args: &[&str]) -> R<()> {
    run("sudo", args)?;
    Ok(())
}
fn atomic(path: &Path, data: &str) -> R<()> {
    if fs::symlink_metadata(path).is_ok_and(|m| !m.is_file() || m.nlink() != 1) {
        return Err("unsafe output file".into());
    }
    let dir = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut tmp = tempfile::NamedTempFile::new_in(dir)?;
    tmp.as_file()
        .set_permissions(fs::Permissions::from_mode(0o600))?;
    tmp.write_all(data.as_bytes())?;
    tmp.as_file().sync_all()?;
    tmp.persist(path)?;
    fs::File::open(dir)?.sync_all()?;
    Ok(())
}
fn env_update(path: &Path, values: &[(&str, &str)], remove: &[&str]) -> R<()> {
    if fs::symlink_metadata(path).is_ok_and(|m| !m.is_file() || m.nlink() != 1) {
        return Err("unsafe env file".into());
    }
    let old = fs::read_to_string(path).unwrap_or_default();
    let mut lines: Vec<String> = old
        .lines()
        .filter(|line| {
            !values
                .iter()
                .map(|(k, _)| *k)
                .chain(remove.iter().copied())
                .any(|k| line.strip_prefix(k).is_some_and(|s| s.starts_with('=')))
        })
        .map(str::to_owned)
        .collect();
    for (k, v) in values {
        if v.contains(['\n', '\r', '\'']) {
            return Err("invalid env value".into());
        }
        lines.push(format!("{k}='{v}'"))
    }
    atomic(path, &(lines.join("\n") + "\n"))
}
fn main() -> R<()> {
    let mut a = env::args().skip(1);
    let (mut apply, mut rollback) = (false, false);
    let (mut socket, mut projects, mut state, mut repo) = (None, None, None, None);
    let mut image = env::var("MCP_LAB_IMAGE").unwrap_or("mcp-lab:local".into());
    let mut envfile = PathBuf::from(".env");
    let mut receipt = PathBuf::from(".mcp-lab-rootless-broker.json");
    let (mut uid, mut gid) = (65532u32, 65532u32);
    while let Some(k) = a.next() {
        match k.as_str() {
            "--apply" => apply = true,
            "--rollback" => rollback = true,
            _ => {
                let v = a.next().ok_or("missing value")?;
                match k.as_str() {
                    "--docker-socket-dir" => socket = Some(PathBuf::from(v)),
                    "--projects-root" => projects = Some(PathBuf::from(v)),
                    "--state-root" => state = Some(PathBuf::from(v)),
                    "--probe-repo" => repo = Some(PathBuf::from(v)),
                    "--image" => image = v,
                    "--env-file" => envfile = v.into(),
                    "--receipt-file" => receipt = v.into(),
                    "--container-uid" => uid = v.parse()?,
                    "--container-gid" => gid = v.parse()?,
                    _ => return Err("unknown option".into()),
                }
            }
        }
    }
    if apply == rollback {
        return Err("select exactly one of --apply or --rollback".into());
    }
    let keys = [
        "MCP_LAB_DOCKER_SOCKET_DIR",
        "MCP_LAB_BROKER_DOCKER_GID",
        "MCP_LAB_ROOTLESS_WORKER_GID",
    ];
    if rollback {
        let meta = fs::symlink_metadata(&receipt)?;
        if !meta.is_file()
            || meta.nlink() != 1
            || meta.uid() != rustix::process::getuid().as_raw()
            || meta.mode() & 0o077 != 0
        {
            return Err("unsafe receipt".into());
        }
        let r: Value = serde_json::from_slice(&fs::read(&receipt)?)?;
        let host = r["broker_host_uid"].as_u64().ok_or("invalid receipt")?;
        if host == 0 {
            return Err("invalid host uid".into());
        }
        let p = r["projects_root"].as_str().ok_or("invalid projects")?;
        let s = r["state_root"].as_str().ok_or("invalid state")?;
        for path in [p, s] {
            let p = Path::new(path);
            if !p.is_absolute() || p == Path::new("/") || p.canonicalize()? != p {
                return Err("unsafe receipt path".into());
            }
        }
        sudo(&["setfacl", "-R", "-x", &format!("u:{host}"), p])?;
        sudo(&[
            "find",
            p,
            "-type",
            "d",
            "-exec",
            "setfacl",
            "-x",
            &format!("d:u:{host}"),
            "{}",
            "+",
        ])?;
        sudo(&["setfacl", "-x", &format!("u:{host}"), s])?;
        sudo(&[
            "find",
            s,
            "-mindepth",
            "1",
            "(",
            "-path",
            &format!("{s}/broker-home"),
            "-o",
            "-path",
            &format!("{s}/broker-staging"),
            ")",
            "-prune",
            "-o",
            "(",
            "-type",
            "d",
            "-o",
            "-type",
            "f",
            ")",
            "-exec",
            "setfacl",
            "-x",
            &format!("u:{host}"),
            "{}",
            "+",
        ])?;
        let before = &r["state_root_before"];
        sudo(&[
            "chown",
            &format!(
                "{}:{}",
                before["state_root_uid"].as_u64().ok_or("uid")?,
                before["state_root_gid"].as_u64().ok_or("gid")?
            ),
            s,
        ])?;
        sudo(&[
            "chmod",
            &format!("{:o}", before["state_root_mode"].as_u64().ok_or("mode")?),
            s,
        ])?;
        env_update(&envfile, &[], &keys)?;
        fs::remove_file(receipt)?;
        println!("ACL rollback complete");
        return Ok(());
    }
    if rustix::process::geteuid().is_root() {
        return Err("run as rootless operator".into());
    }
    let socket = socket
        .ok_or("--docker-socket-dir required")?
        .canonicalize()?;
    let projects = projects
        .or_else(|| env::var_os("MCP_LAB_PROJECTS_ROOT").map(PathBuf::from))
        .ok_or("--projects-root required")?
        .canonicalize()?;
    let state = state.unwrap_or_else(|| PathBuf::from("/var/lib/mcp-lab/.state"));
    if !state.is_absolute()
        || state == Path::new("/")
        || fs::symlink_metadata(&state).is_ok_and(|m| !m.is_dir())
        || [&socket, &projects, &state]
            .iter()
            .any(|p| p.to_string_lossy().contains(','))
    {
        return Err("unsafe paths".into());
    }
    let probe = repo
        .unwrap_or_else(|| projects.join("MCP_Lab"))
        .canonicalize()?;
    if !probe.starts_with(&projects) {
        return Err("probe outside catalog".into());
    }
    let exe = env::current_exe()?.with_file_name("rootless-broker-preflight");
    let o = Command::new(exe)
        .args([
            "--docker-socket-dir",
            socket.to_str().ok_or("path")?,
            "--image",
            &image,
            "--container-uid",
            &uid.to_string(),
            "--container-gid",
            &gid.to_string(),
        ])
        .output()?;
    if !o.status.success() {
        return Err("rootless preflight failed".into());
    }
    let info: Value = serde_json::from_slice(&o.stdout)?;
    let host = info["host_uid"]
        .as_u64()
        .filter(|n| *n > 0)
        .ok_or("host uid")?;
    let sg = info["socket_host_gid"].as_u64().ok_or("socket gid")?;
    let cg = info["container_socket_gid"]
        .as_u64()
        .ok_or("container gid")?;
    let parent = fs::metadata(state.parent().ok_or("parent")?)?;
    let prior = fs::metadata(&state).ok();
    for name in ["broker-home", "broker-staging"] {
        if let Ok(m) = fs::symlink_metadata(state.join(name))
            && (!m.is_dir() || m.uid() as u64 != host)
        {
            return Err("unsafe transient directory".into());
        }
    }
    let before = json!({"state_root_existed":prior.is_some(),"state_root_uid":prior.as_ref().map_or(parent.uid(),|m|m.uid()),"state_root_gid":prior.as_ref().map_or(parent.gid(),|m|m.gid()),"state_root_mode":prior.as_ref().map_or(0o700,|m|m.mode()&0o7777)});
    if receipt.exists() {
        return Err("existing receipt must be rolled back before applying".into());
    }
    let record = json!({"docker_socket_dir":socket,"broker_host_uid":host,"socket_host_gid":sg,"projects_root":projects,"state_root":state,"state_root_before":before,"qualified":false});
    atomic(&receipt, &serde_json::to_string_pretty(&record)?)?;
    let s = state.to_str().ok_or("path")?;
    let p = projects.to_str().ok_or("path")?;
    sudo(&[
        "install",
        "-d",
        "-o",
        &parent.uid().to_string(),
        "-g",
        &sg.to_string(),
        "-m",
        "2710",
        s,
    ])?;
    sudo(&["setfacl", "-m", &format!("u:{host}:rwx,m::rwx"), s])?;
    sudo(&[
        "find",
        s,
        "-mindepth",
        "1",
        "(",
        "-path",
        &format!("{s}/broker-home"),
        "-o",
        "-path",
        &format!("{s}/broker-staging"),
        ")",
        "-prune",
        "-o",
        "(",
        "-type",
        "d",
        "-o",
        "-type",
        "f",
        ")",
        "-exec",
        "setfacl",
        "-m",
        &format!("u:{host}:rwX"),
        "{}",
        "+",
    ])?;
    let script =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../../scripts/grant-git-publish-acl.sh");
    sudo(&[
        "env",
        &format!("MCP_LAB_BROKER_UID={host}"),
        "bash",
        script.to_str().ok_or("script")?,
        p,
    ])?;
    // Preserve the receipt for rollback if any subsequent qualification fails.
    let mut r = record;
    r["docker_server"] = json!({"cgroup_version":"2","cgroup_driver":"systemd"});
    r["docker_image"] = json!(image);
    r["docker_image_id"] = info["image_id"].clone();
    r["broker_container_uid"] = json!(uid);
    r["broker_container_gid"] = json!(cg);
    r["probe_repository"] = json!(probe);
    // Qualify access from the exact mapped container identity before publishing
    // the environment. The probe directory is uniquely named and removed below.
    let probe_dir = state.join(format!(
        ".mcp-lab-bind-probe-{}",
        uuid::Uuid::new_v4().simple()
    ));
    let probe_path = probe_dir.to_str().ok_or("probe path")?;
    sudo(&[
        "install",
        "-d",
        "-o",
        &host.to_string(),
        "-g",
        &sg.to_string(),
        "-m",
        "2750",
        probe_path,
    ])?;
    let probe_result = (|| -> R<()> {
        let mut tmp = tempfile::NamedTempFile::new()?;
        tmp.write_all(b"bind-source-ok")?;
        tmp.flush()?;
        let marker = probe_dir.join("readable.txt");
        sudo(&[
            "install",
            "-o",
            &host.to_string(),
            "-g",
            &sg.to_string(),
            "-m",
            "0640",
            tmp.path().to_str().ok_or("temp path")?,
            marker.to_str().ok_or("marker")?,
        ])?;
        let script = r#"set -eu
test "$(id -u)" = "$MCP_LAB_PROBE_UID"
test "$(id -g)" = "$MCP_LAB_PROBE_GID"
id -G | tr ' ' '\n' | grep -Fx "$MCP_LAB_SOCKET_GID" >/dev/null
test -w "$MCP_LAB_STATE_ROOT" && test -x "$MCP_LAB_STATE_ROOT"
test -r "$MCP_LAB_PROJECTS_ROOT" && test -x "$MCP_LAB_PROJECTS_ROOT"
! test -w "$MCP_LAB_PROJECTS_ROOT"
test "$(cat "$MCP_LAB_STAGE_PROBE/readable.txt")" = bind-source-ok
common=$(git -c safe.directory="$MCP_LAB_PROBE_REPO" -C "$MCP_LAB_PROBE_REPO" rev-parse --git-common-dir)
case "$common" in /*) ;; *) common="$MCP_LAB_PROBE_REPO/$common";; esac
common=$(realpath "$common")
case "$common" in "$MCP_LAB_PROJECTS_ROOT"/*) ;; *) exit 1;; esac
for n in objects refs logs; do test -d "$common/$n" && test -w "$common/$n" && test -x "$common/$n"; done
for p in "$MCP_LAB_PROBE_REPO" "$MCP_LAB_PROBE_REPO/README.md" "$common/index" "$common/config" "$common/hooks"; do
 if test -e "$p"; then ! test -w "$p"; fi
done
f=$(mktemp "$MCP_LAB_STATE_ROOT/.mcp-lab-state-probe.XXXXXXXX")
rm -- "$f"
/usr/bin/docker --host unix:///run/docker-host/docker.sock info --format '{{.ID}}' >/dev/null
"#;
        let host = format!("unix://{}/docker.sock", socket.display());
        let mounts = [
            format!("type=bind,src={s},dst={s}"),
            format!("type=bind,src={p},dst={p}"),
            format!(
                "type=bind,src={},dst=/run/docker-host,readonly",
                socket.display()
            ),
        ];
        let vars = [
            format!("MCP_LAB_STATE_ROOT={s}"),
            format!("MCP_LAB_PROJECTS_ROOT={p}"),
            format!("MCP_LAB_PROBE_REPO={}", probe.display()),
            format!("MCP_LAB_STAGE_PROBE={probe_path}"),
            format!("MCP_LAB_PROBE_UID={uid}"),
            format!("MCP_LAB_PROBE_GID={gid}"),
            format!("MCP_LAB_SOCKET_GID={cg}"),
        ];
        let mut cmd = Command::new("/usr/bin/timeout");
        cmd.args([
            "90",
            "docker",
            "--host",
            &host,
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user",
            &format!("{uid}:{gid}"),
            "--group-add",
            &cg.to_string(),
        ]);
        for m in &mounts {
            cmd.args(["--mount", m]);
        }
        for v in &vars {
            cmd.args(["--env", v]);
        }
        let status = cmd
            .args(["--entrypoint", "/bin/sh", &image, "-ec", script])
            .status()?;
        if !status.success() {
            return Err("filesystem qualification failed".into());
        }
        Ok(())
    })();
    sudo(&["rm", "-rf", "--", probe_path])?;
    probe_result?;
    let sp = socket.to_str().ok_or("socket path")?;
    let sgstr = sg.to_string();
    let cgstr = cg.to_string();
    env_update(
        &envfile,
        &[(keys[0], sp), (keys[1], &sgstr), (keys[2], &cgstr)],
        &[],
    )?;
    // Full filesystem qualification is required before marking the receipt.
    r["qualified"] = json!(true);
    atomic(&receipt, &serde_json::to_string_pretty(&r)?)?;
    println!(
        "ACLs prepared. Qualification remains pending; receipt {}",
        receipt.display()
    );
    Ok(())
}
