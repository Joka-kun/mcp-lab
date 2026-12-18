use serde_json::{Value, json};
use std::{fs, os::unix::fs::symlink, process::Command};

#[test]
fn beads_plan_uses_mapped_store_for_backup_mounts_and_rejects_links() {
    let dir = tempfile::tempdir().unwrap();
    let catalog = dir.path().join("catalog");
    let workspace = catalog.join("alpha");
    let store = workspace.join(".beads");
    fs::create_dir_all(store.join("embeddeddolt")).unwrap();
    fs::create_dir(store.join("backup")).unwrap();
    for p in [
        store.join("config.yaml"),
        store.join("embeddeddolt.gate.lock"),
        workspace.join(".beads.gate.lock"),
        store.join("backup.lock"),
        store.join("dolt-backup.json"),
    ] {
        fs::write(p, []).unwrap();
    }
    let id = "12345678-1234-4234-8234-123456789012";
    let registry = dir.path().join("registry.json");
    fs::write(&registry, json!([{"id":id,"path":workspace}]).to_string()).unwrap();
    let access = dir.path().join("access");
    let run = || {
        Command::new(env!("CARGO_BIN_EXE_plan-beads-access"))
            .args([
                "--registry",
                registry.to_str().unwrap(),
                "--catalog",
                catalog.to_str().unwrap(),
                "--access-root",
                access.to_str().unwrap(),
                "--owner-uid",
                &rustix::process::getuid().as_raw().to_string(),
                "--owner-gid",
                &rustix::process::getgid().as_raw().to_string(),
            ])
            .output()
            .unwrap()
    };
    let output = run();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let plan: Value = serde_json::from_slice(&output.stdout).unwrap();
    let volumes = plan["compose"]["services"]["mcp"]["volumes"]
        .as_array()
        .unwrap();
    assert_eq!(volumes.len(), 7);
    assert_eq!(
        volumes[4]["source"],
        access
            .join("workspaces")
            .join(id)
            .join("backup")
            .to_str()
            .unwrap()
    );
    fs::remove_file(store.join("config.yaml")).unwrap();
    symlink(store.join("backup.lock"), store.join("config.yaml")).unwrap();
    assert!(!run().status.success());
}
