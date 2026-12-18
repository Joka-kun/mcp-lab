use serde_json::{Value as V, json};
use std::{
    env, fs,
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
};
type R<T> = Result<T, Box<dyn std::error::Error>>;
fn canonical(p: &Path) -> R<()> {
    if !p.is_absolute() || p.canonicalize()? != p {
        return Err(format!("noncanonical path: {}", p.display()).into());
    }
    Ok(())
}
fn check(p: &Path, dir: bool, uid: u32, gid: u32) -> R<()> {
    let m = fs::symlink_metadata(p)?;
    if (dir && !m.is_dir())
        || (!dir && !m.is_file())
        || m.uid() != uid
        || m.gid() != gid
        || m.mode() & 0o022 != 0
        || (!dir && m.nlink() != 1)
    {
        return Err(format!("unsafe store entry: {}", p.display()).into());
    }
    Ok(())
}
fn main() -> R<()> {
    let mut args = env::args().skip(1);
    let mut registry = None;
    let mut catalog = None;
    let mut access = None;
    let mut uid = rustix::process::getuid().as_raw();
    let mut gid = rustix::process::getgid().as_raw();
    let mut format = "plan".to_owned();
    while let Some(k) = args.next() {
        let v = args.next().ok_or("missing value")?;
        match k.as_str() {
            "--registry" => registry = Some(PathBuf::from(v)),
            "--catalog" => catalog = Some(PathBuf::from(v)),
            "--access-root" => access = Some(PathBuf::from(v)),
            "--owner-uid" => uid = v.parse()?,
            "--owner-gid" => gid = v.parse()?,
            "--format" if matches!(v.as_str(), "plan" | "compose") => format = v,
            _ => return Err(format!("unknown option: {k}").into()),
        }
    }
    let catalog = catalog.ok_or("--catalog required")?;
    canonical(&catalog)?;
    let access = access.ok_or("--access-root required")?;
    // Resolve the existing ancestor to reject symlinked access roots, even before creation.
    let mut ancestor = access.as_path();
    while !ancestor.exists() {
        ancestor = ancestor.parent().ok_or("invalid access root")?;
    }
    canonical(ancestor)?;
    if !access.is_absolute()
        || access
            .components()
            .any(|c| matches!(c, std::path::Component::ParentDir))
        || access == Path::new("/")
        || access.starts_with(&catalog)
        || catalog.starts_with(&access)
        || uid == 0
        || gid == 0
    {
        return Err("unsafe access root or identity".into());
    }
    let registry: V = serde_json::from_slice(&fs::read(registry.ok_or("--registry required")?)?)?;
    let rows = if registry.is_array() {
        &registry
    } else {
        &registry["result"]
    };
    let mut rows = rows.as_array().ok_or("invalid registry")?.clone();
    rows.sort_by_key(|r| r["id"].as_str().unwrap_or("").to_owned());
    let (mut mounts, mut volumes, mut skipped, mut planned) = (vec![], vec![], vec![], vec![]);
    let (mut ids, mut paths) = (
        std::collections::BTreeSet::new(),
        std::collections::BTreeSet::new(),
    );
    for row in rows {
        let id = row["id"].as_str().ok_or("missing id")?;
        if uuid::Uuid::parse_str(id)?.to_string() != id || !ids.insert(id.to_owned()) {
            return Err("invalid or duplicate id".into());
        }
        let root = PathBuf::from(row["path"].as_str().ok_or("missing path")?);
        if !root.is_absolute()
            || root
                .components()
                .any(|c| matches!(c, std::path::Component::ParentDir))
            || !paths.insert(root.clone())
        {
            return Err("invalid or duplicate path".into());
        }
        if root == catalog || !root.starts_with(&catalog) {
            skipped.push(json!({"workspace_id":id,"reason":"outside_catalog"}));
            continue;
        }
        canonical(&root)?;
        let store = root.join(".beads");
        if fs::symlink_metadata(&store).is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound) {
            skipped.push(json!({"workspace_id":id,"reason":"no_local_store"}));
            continue;
        }
        let db = store.join("embeddeddolt");
        let gate = root.join(".beads.gate.lock");
        let dg = store.join("embeddeddolt.gate.lock");
        for (p, d) in [
            (&store, true),
            (&db, true),
            (&store.join("config.yaml"), false),
            (&dg, false),
            (&gate, false),
        ] {
            check(p, d, uid, gid)?
        }
        let backups = [
            store.join("backup"),
            store.join("backup.lock"),
            store.join("dolt-backup.json"),
        ];
        let present = backups
            .iter()
            .filter(|p| fs::symlink_metadata(p).is_ok())
            .count();
        if present != 0 && present != 3 {
            return Err("partially prepared backup".into());
        }
        let ready = present == 3;
        if ready {
            for (i, p) in backups.iter().enumerate() {
                check(p, i == 0, uid, gid)?
            }
        }
        let mapped = access.join("workspaces").join(id);
        for (source, target) in [(&store, mapped.join("store")), (&gate, mapped.join("gate"))] {
            mounts.push(json!({"workspace_id":id,"source":source,"target":target,"uid_map":format!("{uid}:65532:1"),"gid_map":format!("{gid}:65532:1")}));
        }
        let ms = mapped.join("store");
        let mut binds = vec![
            (ms.clone(), store.clone(), true),
            (ms.join("embeddeddolt"), db, false),
            (ms.join("embeddeddolt.gate.lock"), dg, false),
            (mapped.join("gate"), gate, false),
        ];
        if ready {
            for p in &backups {
                binds.push((mapped.join(p.file_name().unwrap()), p.clone(), false))
            }
        }
        for (source, target, ro) in binds {
            volumes.push(json!({"type":"bind","source":source,"target":target,"read_only":ro,"bind":{"create_host_path":false}}))
        }
        planned.push(json!({"workspace_id":id,"backup_ready":ready}));
    }
    let compose = json!({"services":{"mcp":{"volumes":volumes}}});
    let plan =
        json!({"host_mounts":mounts,"skipped":skipped,"workspaces":planned,"compose":compose});
    println!(
        "{}",
        serde_json::to_string_pretty(if format == "compose" {
            &plan["compose"]
        } else {
            &plan
        })?
    );
    Ok(())
}
