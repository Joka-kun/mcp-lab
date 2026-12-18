use super::*;

#[test]
fn task_write_recovers_after_crash_and_serializes_writers() {
    let home = tempfile::tempdir_in("/tmp").unwrap();
    private(home.path());
    let root = home.path().join("registry");
    let seed = matrix::seed(&root);
    let id = seed["workspace_list"]["result"][0]["id"].as_str().unwrap();
    let args = json!({"workspace_id":id,"title":"crash task","description":"d","idempotency_key":"crashkey01"});
    let mut cmd = Session::command();
    cmd.env("HOME", home.path())
        .env("MCP_LAB_SPIKE_DIR", &root)
        .env("MCP_LAB_SPIKE_QUEUE", "1")
        .env("MCP_LAB_SPIKE_WORKTREE_STATUS", "1")
        .env("MCP_LAB_SPIKE_WRITABLE", "1")
        .env("MCP_LAB_FAULT_INJECT", "task-before-rename");
    let mut session = Session::connect(cmd, &[], true);
    session.send(
        "tools/call",
        json!({"name":"dev_task_create","arguments":args}),
    );
    let deadline = std::time::Instant::now() + Duration::from_secs(10);
    loop {
        if let Some(status) = session.child.try_wait().unwrap() {
            assert_eq!(status.code(), Some(86));
            break;
        }
        assert!(std::time::Instant::now() < deadline);
        thread::sleep(Duration::from_millis(5));
    }
    drop(session);
    let mut workers = vec![];
    for i in 0..2 {
        let root = root.clone();
        let id = id.to_owned();
        workers.push(thread::spawn(move || {
            let mut s=Session::start(&root,&[],false);
            let r=s.call("dev_task_create",json!({"workspace_id":id,"title":format!("parallel-{i}"),"description":"d","idempotency_key":format!("parallelkey{i}")}));
            assert_ne!(r["result"]["isError"],true,"{r}");
        }));
    }
    for worker in workers {
        worker.join().unwrap();
    }
    let mut s = Session::start(&root, &[], false);
    let r = s.call("dev_task_create", args);
    assert_ne!(r["result"]["isError"], true, "{r}");
    let r = s.call("dev_tasks", json!({"workspace_id":id}));
    let body = r.to_string();
    for title in ["parallel-0", "parallel-1", "crash task"] {
        assert!(body.contains(title), "{body}");
    }
}
