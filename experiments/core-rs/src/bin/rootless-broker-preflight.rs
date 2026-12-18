//! Read-only rootless Broker qualification. ACL application remains in the operator script.
use serde_json::{Value, json};
use std::{
    env, fs,
    os::unix::fs::{FileTypeExt, MetadataExt},
    path::PathBuf,
    process::Command,
};
type R<T> = Result<T, Box<dyn std::error::Error>>;
fn command(program: &str, args: &[&str]) -> R<String> {
    let o = Command::new("/usr/bin/timeout")
        .arg("30")
        .arg(program)
        .args(args)
        .output()?;
    if !o.status.success() {
        return Err(format!("{program} failed").into());
    }
    Ok(String::from_utf8(o.stdout)?.trim().to_owned())
}
fn mapped(value: u32, rows: &str, reverse: bool) -> R<u32> {
    let mut matches = vec![];
    for line in rows.lines() {
        let r = line
            .split_whitespace()
            .map(str::parse::<u32>)
            .collect::<Result<Vec<_>, _>>()?;
        if r.len() != 3 || r[2] == 0 {
            return Err("invalid namespace map".into());
        }
        let (from, to) = if reverse { (r[1], r[0]) } else { (r[0], r[1]) };
        if let Some(delta) = value.checked_sub(from)
            && delta < r[2]
        {
            matches.push(to.checked_add(delta).ok_or("namespace map overflow")?);
        }
    }
    if matches.len() != 1 {
        return Err("identity must map exactly once".into());
    }
    Ok(matches[0])
}
fn main() -> R<()> {
    let mut a = env::args().skip(1);
    let mut socket = None;
    let mut image = "mcp-lab:local".to_owned();
    let mut uid = 65532u32;
    let mut gid = 65532u32;
    while let Some(k) = a.next() {
        let v = a.next().ok_or("missing value")?;
        match k.as_str() {
            "--docker-socket-dir" => socket = Some(PathBuf::from(v)),
            "--image" => image = v,
            "--container-uid" => uid = v.parse()?,
            "--container-gid" => gid = v.parse()?,
            _ => return Err("unknown option".into()),
        }
    }
    if rustix::process::geteuid().is_root() || uid == 0 || gid == 0 {
        return Err("non-root operator and container identities required".into());
    }
    let dir = socket.ok_or("--docker-socket-dir required")?;
    if dir.canonicalize()? != dir {
        return Err("noncanonical socket directory".into());
    }
    let d = fs::symlink_metadata(&dir)?;
    let p = dir.join("docker.sock");
    let s = fs::symlink_metadata(&p)?;
    let owner = rustix::process::getuid().as_raw();
    if !d.is_dir()
        || !s.file_type().is_socket()
        || d.uid() != owner
        || s.uid() != owner
        || d.gid() != s.gid()
        || d.mode() & 0o700 != 0o700
        || d.mode() & 0o027 != 0
        || s.mode() & 0o660 != 0o660
        || s.mode() & 0o007 != 0
        || fs::read_dir(&dir)?.count() != 1
    {
        return Err("unsafe dedicated Docker socket".into());
    }
    let host = format!("unix://{}", p.display());
    let docker = |args: &[&str]| {
        let mut v = vec!["--host", host.as_str()];
        v.extend_from_slice(args);
        command("docker", &v)
    };
    let security: Value =
        serde_json::from_str(&docker(&["info", "--format", "{{json .SecurityOptions}}"])?)?;
    if !security.as_array().is_some_and(|a| {
        a.iter().any(|v| {
            v.as_str()
                .is_some_and(|s| s.to_lowercase().contains("rootless"))
        })
    }) {
        return Err("rootless Docker required".into());
    }
    if docker(&["info", "--format", "{{.CgroupVersion}}"])? != "2"
        || docker(&["info", "--format", "{{.CgroupDriver}}"])? != "systemd"
    {
        return Err("cgroup v2/systemd required".into());
    }
    let image_id = docker(&["image", "inspect", "--format", "{{.Id}}", &image])?;
    let user = format!("{uid}:{gid}");
    let maps = |name: &str| {
        docker(&[
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user",
            &user,
            "--entrypoint",
            "/bin/cat",
            &image,
            name,
        ])
    };
    let host_uid = mapped(uid, &maps("/proc/self/uid_map")?, false)?;
    let socket_gid = mapped(s.gid(), &maps("/proc/self/gid_map")?, true)?;
    if host_uid == 0 {
        return Err("container UID maps to host root".into());
    }
    let mount = format!(
        "type=bind,src={},dst=/run/docker-host,readonly",
        dir.display()
    );
    if dir.to_string_lossy().contains(',') {
        return Err("unsupported socket path".into());
    }
    docker(&[
        "run",
        "--rm",
        "--network",
        "none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user",
        &user,
        "--group-add",
        &socket_gid.to_string(),
        "--mount",
        &mount,
        "--entrypoint",
        "/usr/bin/docker",
        &image,
        "--host",
        "unix:///run/docker-host/docker.sock",
        "info",
        "--format",
        "{{.ID}}",
    ])?;
    println!(
        "{}",
        json!({"host_uid":host_uid,"container_socket_gid":socket_gid,"socket_host_gid":s.gid(),"image_id":image_id,"socket_dir":dir})
    );
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn namespace_mapping_is_unique_and_bounded() {
        let map = "0 1000 1\n1 100000 65536\n";
        assert_eq!(mapped(65532, map, false).unwrap(), 165531);
        assert_eq!(mapped(165531, map, true).unwrap(), 65532);
        assert!(mapped(90000, map, false).is_err());
        assert!(mapped(1, "0 100 3\n1 200 3\n", false).is_err());
        assert!(mapped(0, "0 1 0\n", false).is_err());
    }
}
