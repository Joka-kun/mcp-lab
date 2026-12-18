//! Independent black-box checks. CI selects the exact release binary via env.
use serde_json::{Value, json};
use std::{
    fs,
    io::{BufRead, BufReader, Read, Write},
    os::unix::fs::PermissionsExt,
    path::Path,
    process::{Child, Command, Stdio},
    sync::mpsc::{self, Receiver},
    thread,
    time::Duration,
};

#[path = "qualification/beads.rs"]
mod beads;
#[path = "qualification/e2e_workflow_docker.rs"]
mod e2e_workflow_docker;
#[path = "qualification/live.rs"]
mod live;
#[path = "qualification/matrix.rs"]
mod matrix;
#[path = "qualification/restart.rs"]
mod restart;

fn private(path: &Path) {
    fs::create_dir_all(path).unwrap();
    fs::set_permissions(path, fs::Permissions::from_mode(0o700)).unwrap();
}
fn file(path: &Path, data: impl AsRef<[u8]>) {
    fs::write(path, data).unwrap();
    fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
}

struct Session {
    child: Child,
    rx: Receiver<Value>,
    id: u32,
}
impl Session {
    fn command() -> Command {
        let program = std::env::var_os("MCP_LAB_STDIO_COMMAND")
            .unwrap_or_else(|| env!("CARGO_BIN_EXE_mcp-lab-core-spike").into());
        let mut cmd = Command::new(program);
        cmd.env_clear()
            .env("PATH", "/usr/bin:/bin")
            .env("LANG", "C");
        cmd
    }
    fn start(root: &Path, flags: &[&str], owner: bool) -> Self {
        let mut cmd = Self::command();
        cmd.env("HOME", root.parent().unwrap())
            .env("MCP_LAB_SPIKE_DIR", root)
            .env("MCP_LAB_SPIKE_WRITABLE", "1");
        if owner {
            cmd.args(["server", "run"])
                .env("MCP_LAB_SPIKE_BEADS", "owner");
        } else {
            cmd.env("MCP_LAB_SPIKE_QUEUE", "1")
                .env("MCP_LAB_SPIKE_WORKTREE_STATUS", "1");
        }
        Self::connect(cmd, flags, owner)
    }
    fn connect(mut cmd: Command, flags: &[&str], initialized: bool) -> Self {
        let mut child = cmd
            .args(flags)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let mut reader = BufReader::new(child.stdout.take().unwrap());
        let (tx, rx) = mpsc::sync_channel(4);
        thread::spawn(move || {
            loop {
                let mut line = String::new();
                if reader.by_ref().take(1 << 20).read_line(&mut line).is_err()
                    || !line.ends_with('\n')
                {
                    break;
                }
                let Ok(frame) = serde_json::from_str(&line) else {
                    break;
                };
                if tx.send(frame).is_err() {
                    break;
                }
            }
        });
        let mut session = Self { child, rx, id: 0 };
        session.send("initialize",json!({"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"qualification","version":"1"}}));
        assert_eq!(session.receive()["result"]["protocolVersion"], "2025-11-25");
        if initialized {
            writeln!(
                session.child.stdin.as_mut().unwrap(),
                "{}",
                json!({"jsonrpc":"2.0","method":"notifications/initialized","params":{}})
            )
            .unwrap();
        }
        session
    }
    fn send(&mut self, method: &str, params: Value) {
        self.id += 1;
        let input = self.child.stdin.as_mut().unwrap();
        writeln!(
            input,
            "{}",
            json!({"jsonrpc":"2.0","id":self.id,"method":method,"params":params})
        )
        .unwrap();
        input.flush().unwrap();
    }
    fn receive(&self) -> Value {
        for _ in 0..4 {
            let frame = self
                .rx
                .recv_timeout(Duration::from_secs(60))
                .expect("missing MCP reply");
            if frame.get("id").is_none() {
                assert_eq!(frame["method"], "notifications/tools/list_changed");
                continue;
            }
            assert_eq!(frame["id"], self.id);
            return frame;
        }
        panic!("too many notifications")
    }
    fn call(&mut self, name: &str, args: Value) -> Value {
        self.send("tools/call", json!({"name":name,"arguments":args}));
        self.receive()
    }
}
impl Drop for Session {
    fn drop(&mut self) {
        self.child.stdin.take();
        for _ in 0..100 {
            if self.child.try_wait().ok().flatten().is_some() {
                return;
            }
            thread::sleep(Duration::from_millis(2));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}
