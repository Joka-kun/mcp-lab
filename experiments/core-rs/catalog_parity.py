"""Compare the experimental Rust catalog with the real Python Core over stdio.

Run with the repository's Python environment after the locked Rust release build.
Use --dump-python-catalog to extract fresh descriptors without running Rust.
Only initialize/list is exercised: no tool calls, live registry or credentials.
"""

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PROTOCOL = "2025-11-25"
PORTED_TOOLS = {"workspace_list", "project_list"}
TOOL_CAPABILITIES = {"tools": {"listChanged": True}}
PROFILES = {"full": (), "read_only": ("--read-only",), "project_management": ("--project-management",)}
MAX_FRAME = 1024 * 1024
MAX_PAGES = 16


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


class Session:
    def __init__(self, process):
        self.process = process
        self.seq = 0
        self.initialized = False
        self.changed = 0

    def send(self, method, params, **extra):
        msg = {"jsonrpc": "2.0", "method": method, "params": params, **extra}
        self.process.stdin.write(canonical(msg) + b"\n")
        self.process.stdin.flush()

    def read(self):
        raw = self.process.stdout.readline(MAX_FRAME + 1)
        if not raw:
            return None
        require(len(raw) <= MAX_FRAME and raw.endswith(b"\n"), "oversized or unterminated stdio frame")
        try:
            msg = json.loads(raw)
        except (ValueError, RecursionError):
            raise ValueError("non-JSON output on stdio") from None
        require(isinstance(msg, dict) and msg.get("jsonrpc") == "2.0", "invalid JSON-RPC envelope")
        return msg

    def notice(self, msg):
        require(self.initialized and "id" not in msg and msg.get("method") == "notifications/tools/list_changed",
                "unexpected stdio message")
        self.changed += 1
        require(self.changed == 1, "duplicate tools/list_changed notification")

    def request(self, method, params):
        self.seq += 1
        self.send(method, params, id=self.seq)
        while True:
            msg = self.read()
            require(msg is not None, f"server closed before replying to {method}")
            if "method" in msg:
                self.notice(msg)
                continue
            require(type(msg.get("id")) is int and msg["id"] == self.seq, f"wrong response ID for {method}")
            require("error" not in msg and isinstance(msg.get("result"), dict), f"{method} failed on stdio")
            return msg["result"]

    def list_tools(self):
        tools = {}
        cursors = set()
        params = {}
        for _ in range(MAX_PAGES):
            response = self.request("tools/list", params)
            page = response.get("tools")
            require(isinstance(page, list), "tools/list must return an array")
            for tool in page:
                require(isinstance(tool, dict) and isinstance(tool.get("name"), str) and tool["name"]
                        and isinstance(tool.get("inputSchema"), dict), "invalid tool descriptor")
                name = tool["name"]
                require(name not in tools, f"duplicate descriptor: {name}")
                tools[name] = tool
            cursor = response.get("nextCursor")
            if cursor is None:
                return dict(sorted(tools.items()))
            require(isinstance(cursor, str) and cursor and cursor not in cursors, "invalid or repeated tools/list cursor")
            cursors.add(cursor)
            params = {"cursor": cursor}
        raise ValueError("tools/list exceeded its page budget")


def probe(command, directory, seconds):
    def on_timeout(_signum, _frame):
        raise TimeoutError(f"stdio discovery exceeded {seconds} s")

    directory.mkdir(mode=0o700)
    env = {
        "HOME": str(directory),
        "PATH": os.defpath,
        "PYTHONPATH": str(ROOT / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "MCP_LAB_STATE_DIR": str(directory / "registry"),
        "MCP_LAB_SPIKE_DIR": str(directory),
    }
    started = perf_counter()
    handler = signal.signal(signal.SIGALRM, on_timeout)
    signal.alarm(seconds)
    try:
        with subprocess.Popen(command, cwd=directory, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            try:
                session = Session(proc)
                info = session.request("initialize", {
                    "protocolVersion": PROTOCOL, "capabilities": {},
                    "clientInfo": {"name": "mcp-lab-catalog-parity", "version": "1"},
                })
                require(info.get("protocolVersion") == PROTOCOL, "negotiated MCP protocol changed")
                caps = info.get("capabilities")
                tools_cap = caps.get("tools") if isinstance(caps, dict) else None
                require(isinstance(tools_cap, dict) and tools_cap.get("listChanged") is True,
                        "missing tools.listChanged capability")
                session.initialized = True
                session.send("notifications/initialized", {})
                tools = session.list_tools()
                proc.stdin.close()
                while (msg := session.read()) is not None:
                    session.notice(msg)
                require(proc.wait(timeout=2) == 0, "server did not shut down cleanly")
                require(session.changed == 1, "missing tools/list_changed notification")
            finally:
                signal.alarm(0)
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, handler)
    require(not any(directory.iterdir()), "discovery unexpectedly wrote state")
    return tools, caps, round((perf_counter() - started) * 1000, 2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rust", type=Path, default=HERE / "target/release/mcp-lab-core-spike")
    parser.add_argument("--expect-tool", action="append", default=[], metavar="NAME",
                        help="also expect this explicitly ported read tool (repeatable)")
    parser.add_argument("--timeout", type=int, default=10, metavar="SECONDS",
                        help="deadline for each stdio session, including startup and shutdown (default: 10)")
    parser.add_argument("--dump-python-catalog", action="store_true",
                        help="emit the canonical Python tools/list result as JSON and skip Rust")
    args = parser.parse_args()
    if not 1 <= args.timeout <= 30:
        parser.error("--timeout must be between 1 and 30 seconds")

    python_ms = {}
    servers = {}
    label = "Python full"
    try:
        with tempfile.TemporaryDirectory(prefix="mcp-rust-catalog-", dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            for profile, flags in PROFILES.items():
                label = f"Python {profile}"
                command = [sys.executable, "-m", "mcp_lab.cli", "--root", str(ROOT), "server", "run", *flags]
                tools, caps, python_ms[profile] = probe(command, root / profile, args.timeout)
                servers[profile] = tools, caps
            reference, reference_caps = servers["full"]
            for profile in ("read_only", "project_management"):
                label = f"Python {profile}"
                require(canonical(servers[profile]) == canonical((reference, reference_caps)),
                        "catalog or capabilities differ from the full-access profile")
            descriptors = list(reference.values())
            if args.dump_python_catalog:
                print(json.dumps({"tools": descriptors}, ensure_ascii=False, indent=2))
                return 0

            label = "Rust spike"
            rust, rust_caps, rust_ms = probe([args.rust.resolve()], root / "rust", args.timeout)
            expected = PORTED_TOOLS | set(args.expect_tool)
            require(set(rust) == expected, f"unexpected tool set (missing: {sorted(expected - rust.keys())}; "
                    f"extra: {sorted(rust.keys() - expected)})")
            require(expected < reference.keys(), "not a strict subset of the Python catalog")
            require(canonical(rust_caps) == canonical(TOOL_CAPABILITIES),
                    "Rust announced capabilities outside its tools-only scope")
            drift = [name for name in rust if canonical(rust[name]) != canonical(reference[name])]
            require(not drift, f"tool descriptors differ from Python: {', '.join(drift)}")
        print(json.dumps({
            "protocol_version": PROTOCOL,
            "python": {"tool_count": len(reference), "catalog_sha256": hashlib.sha256(canonical(descriptors)).hexdigest(),
                       "capabilities": reference_caps, "elapsed_ms_by_profile": python_ms},
            "rust": {"tools": list(rust), "capabilities": rust_caps, "elapsed_ms": rust_ms},
            "python_only_capabilities": sorted(reference_caps.keys() - rust_caps.keys()),
        }, indent=2))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"catalog parity: {label}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
