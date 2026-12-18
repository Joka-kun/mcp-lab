"""Compare the experimental Rust catalog with the real Python Core over stdio.

Run with the repository's Python environment after the locked Rust release build.
Use --dump-python-catalog to extract fresh descriptors without running Rust.
Use --check-descriptors to catch checked-in catalog drift before compiling Rust.
Subset mode only initializes/lists. --release-gate also exercises one
process-local capability route in all three roles. No live state or credentials.
"""

import argparse
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from time import perf_counter, perf_counter_ns

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PROTOCOL = "2025-11-25"
PORTED_TOOLS = (
    "lab_status", "developer_components", "lab_backup", "lab_update_status", "lab_update_preview",
    "lab_update_apply", "lab_update_rollback", "lab_update_history", "host_targets",
    "host_add", "host_remove", "host_terminal", "host_sudo",
    "host_diagnostics", "docker_inventory", "infrastructure_targets", "infrastructure_policy",
    "infrastructure_plan", "infrastructure_confirm", "infrastructure_recovery", "infrastructure_execute",
    "infrastructure_reconcile", "documents_collections", "documents_list", "documents_read",
    "workspace_list", "workspace_unregister_preview", "workspace_repair_preview", "workspace_repair",
    "workspace_store_migration_preview", "workspace_store_migrate", "workspace_migration_rollback", "workspace_migration_status",
    "workspace_rename", "workspace_unregister", "project_list", "project_discover",
    "project_attach", "project_git_inspect", "project_git_branches", "project_git_history",
    "project_git_remotes", "project_git_validate", "project_git_compare", "project_import",
    "project_move", "project_git_merge_preview", "project_git_merge_apply", "dev_test_profiles",
    "dev_workspace_context", "dev_tasks", "workspace_metadata_status", "dev_git_status",
    "dev_read_file", "dev_publish_preview", "dev_publish_export", "dev_publish_local",
    "dev_task_search", "openspec_list", "openspec_show", "openspec_instructions",
    "openspec_read_artifact", "openspec_validate", "developer_skills_list", "developer_skill_read",
    "codebase_status", "dev_task_create", "dev_task_update", "dev_task_complete",
    "dev_task_dependency", "openspec_create_change", "openspec_write_artifact", "openspec_archive",
    "codebase_index", "dev_session_open", "dev_claim", "dev_handoff",
    "dev_submit_patch", "dev_rebase", "dev_review", "dev_record_publication",
    "dev_heartbeat", "dev_resume", "dev_complete", "dev_context",
    "dev_results", "dev_queue", "codebase_search", "codebase_trace",
)
TOOL_CAPABILITIES = {
    "prompts": {"listChanged": False},
    "resources": {"listChanged": False, "subscribe": False},
    "tools": {"listChanged": True},
}
PROFILES = {"full": (), "read_only": ("--read-only",), "project_management": ("--project-management",)}
MAX_FRAME = 1024 * 1024
MAX_PAGES = 16
RELEASE_BLOCKED = 3
SESSION_TOOL = "dev_session_open"
SESSION_DENIAL = "Error executing tool dev_session_open: this connection does not authorize the requested operation"
SESSION_TOKEN = re.compile(r"([0-9a-f]{32})\.[0-9a-f]{64}")

# These are missing integration proofs, not declarations that can be supplied
# by the candidate, an environment variable or an operator assertion. Replace
# each with a measured check when the real release path exists.
NOT_EXERCISED = {
    "features": (
        "every_tool_invocation_result_errors_and_state_effects",
        "native_beads_task_and_lease_lifecycle",
    ),
    "permissions": (
        "complete_full_read_only_project_management_invocation_matrix",
        "authenticated_http_and_tunnel_workspace_scope",
    ),
    "transport": ("streamable_http_mcp", "tunnel_end_to_end"),
    "deployment": (
        "native_broker_docker_worker_lifecycle",
        "compose_install_and_single_cutover",
        "registry_and_beads_backup_restore_with_transactional_rollback",
    ),
}

def verify_registry_schema():
    """Reject Python/Rust registry ABI drift before the expensive Rust build."""
    from mcp_lab.state import _SCHEMA_VERSION

    source = (HERE / "src" / "fixture.rs").read_text(encoding="utf-8")
    match = re.search(r"^pub\(super\) const SCHEMA: i32 = (\d+);$", source, re.MULTILINE)
    require(match is not None, "Rust registry schema declaration is missing")
    rust_schema = int(match.group(1))
    require(rust_schema == _SCHEMA_VERSION,
            f"registry schema mismatch: Python v{_SCHEMA_VERSION}, Rust v{rust_schema}")
    return rust_schema


def workflow_implementation_blockers():
    """Report fail-closed Rust workflow handlers so descriptor parity cannot hide stubs."""
    source = (HERE / "src" / "dev_workflow.rs").read_text(encoding="utf-8")
    lines = source.split("#[cfg(test)]", 1)[0].splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("pub(super) fn ")]
    stubs = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(lines)
        if any(line.strip() == "unsupported_workflow()" for line in lines[start:end]):
            signature = lines[start]
            stubs.append(signature.split("fn ", 1)[1].split("(", 1)[0])
    return {"fail_closed_dev_workflow_stubs": stubs}


# Classify canonical names for the report, never source a second tool catalog.
FEATURES = (
    ("project_git", ("project_git_", "dev_git_")),
    ("workspace_and_project_registry", ("workspace_", "project_")),
    ("requirements", ("openspec_",)),
    ("codebase", ("codebase_",)),
    ("skills", ("developer_skill",)),
    ("tasks", ("dev_task",)),
    ("workflows", ("dev_",)),
    ("core_lifecycle", ("lab_", "developer_components")),
    ("infrastructure", ("host_", "docker_", "infrastructure_")),
    ("documents", ("documents_",)),
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object member")
        result[key] = value
    return result


def reject_json_constant(_value):
    raise ValueError("non-finite JSON constant")


class Session:
    def __init__(self, process):
        self.process = process
        self.seq = 0
        self.list_changed = False
        self.changed = 0

    def send(self, method, params, **extra):
        msg = {"jsonrpc": "2.0", "method": method, "params": params, **extra}
        self.process.stdin.write(json.dumps(msg).encode() + b"\n")
        self.process.stdin.flush()

    def read(self):
        raw = self.process.stdout.readline(MAX_FRAME + 1)
        if not raw:
            return None
        require(len(raw) <= MAX_FRAME and raw.endswith(b"\n"), "oversized or unterminated stdio frame")
        try:
            msg = json.loads(raw, object_pairs_hook=unique_json_object,
                             parse_constant=reject_json_constant)
        except (ValueError, RecursionError):
            raise ValueError("non-JSON output on stdio") from None
        require(isinstance(msg, dict) and msg.get("jsonrpc") == "2.0", "invalid JSON-RPC envelope")
        return msg

    def notice(self, msg):
        require(self.list_changed and "id" not in msg and msg.get("method") == "notifications/tools/list_changed",
                "unexpected stdio message")
        self.changed += 1
        require(self.changed == 1, "duplicate tools/list_changed notification")

    def rpc(self, method, params):
        self.seq += 1
        self.send(method, params, id=self.seq)
        while True:
            msg = self.read()
            require(msg is not None, f"server closed before replying to {method}")
            if "method" in msg:
                self.notice(msg)
                continue
            require(type(msg.get("id")) is int and msg["id"] == self.seq, f"wrong response ID for {method}")
            require(("result" in msg) != ("error" in msg), f"invalid {method} response")
            return msg

    def request(self, method, params):
        msg = self.rpc(method, params)
        require(isinstance(msg.get("result"), dict), f"{method} failed on stdio")
        return msg["result"]

    def initialize(self, name):
        info = self.request("initialize", {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": name, "version": "1"},
        })
        require(info.get("protocolVersion") == PROTOCOL, "negotiated MCP protocol changed")
        caps = info.get("capabilities")
        require(isinstance(caps, dict), "invalid server capabilities")
        tools = caps.get("tools")
        self.list_changed = isinstance(tools, dict) and tools.get("listChanged") is True
        return caps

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
                return tools
            require(isinstance(cursor, str) and cursor and cursor not in cursors, "invalid or repeated tools/list cursor")
            cursors.add(cursor)
            params = {"cursor": cursor}
        raise ValueError("tools/list exceeded its page budget")

    def close(self, seconds):
        self.process.stdin.close()
        require(self.process.wait(timeout=seconds) == 0, "server did not shut down cleanly")
        while (msg := self.read()) is not None:
            self.notice(msg)
        require(self.changed == int(self.list_changed), "missing tools/list_changed notification")


@contextmanager
def stdio(command, env, seconds, *, cwd=None, stderr=None, shutdown_seconds=2):
    """Bound and reap one stdio child; yield its session and spawn timestamp."""
    def on_timeout(_signum, _frame):
        raise TimeoutError(f"stdio exchange exceeded {seconds} s")

    handler = signal.signal(signal.SIGALRM, on_timeout)
    signal.alarm(seconds)
    try:
        started = perf_counter_ns()
        with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=stderr) as proc:
            try:
                session = Session(proc)
                yield session, started
                session.close(shutdown_seconds)
            finally:
                signal.alarm(0)
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, handler)


def session_token(reply):
    if not isinstance(reply, dict) or reply.get("isError") is not False:
        return None
    data = reply.get("structuredContent")
    chunks = reply.get("content")
    if not isinstance(data, dict) or set(data) != {"session_id", "session_token"}:
        return None
    if not isinstance(chunks, list) or len(chunks) != 1 or not isinstance(chunks[0], dict):
        return None
    text = chunks[0].get("text")
    if chunks[0].get("type") != "text" or not isinstance(text, str):
        return None
    try:
        if json.loads(text) != data:
            return None
    except (ValueError, RecursionError):
        return None
    token = data["session_token"]
    match = SESSION_TOKEN.fullmatch(token) if isinstance(token, str) else None
    return token if match and data["session_id"] == f"mcplab-session-{match[1]}" else None


def prompts_resources_smoke(session):
    # The current Python server exposes these MCP surfaces but registers no
    # prompt or resource content. Exercise the empty catalogs and exact misses.
    for method, params, expected in (
        ("prompts/list", {}, {"prompts": []}),
        ("resources/list", {}, {"resources": []}),
        ("resources/templates/list", {}, {"resourceTemplates": []}),
    ):
        require(session.request(method, params) == expected, f"{method} runtime differs")
    name = "__mcp_lab_missing_prompt__"
    prompt = session.rpc("prompts/get", {"name": name, "arguments": {}})
    require(prompt.get("error") == {"code": 0, "message": f"Unknown prompt: {name}"},
            "prompts/get missing-item behavior differs")
    uri = "mcp-lab://__mcp_lab_missing_resource__"
    resource = session.rpc("resources/read", {"uri": uri})
    require(resource.get("error") == {
        "code": -32602, "message": f"Unknown resource: {uri}", "data": {"uri": uri},
    }, "resources/read missing-item behavior differs")


def session_smoke(session, tools, profile):
    # No registry setup, file reads, authenticated external traffic, or token
    # logging. Full is the positive control for both restricted refusals.
    if SESSION_TOOL not in tools:
        return "missing_descriptor"
    prompts_resources_smoke(session)
    params = {"name": SESSION_TOOL, "arguments": {}}
    first = session.rpc("tools/call", params).get("result")
    if profile != "full":
        denied = {"isError": True, "content": [{"text": SESSION_DENIAL, "type": "text"}]}
        return "denial_verified" if first == denied else "expected_permission_denial"
    a = session_token(first)
    b = session_token(session.rpc("tools/call", params).get("result"))
    return "issuance_verified" if a and b and a != b else "expected_distinct_process_local_capabilities"


def probe(command, directory, seconds, *, release_profile=None):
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
    with stdio(command, env, seconds, cwd=directory,
               stderr=subprocess.DEVNULL if release_profile else None) as (session, _):
        caps = session.initialize("mcp-lab-catalog-parity")
        require(session.list_changed, "missing tools.listChanged capability")
        session.send("notifications/initialized", {})
        tools = session.list_tools()
        smoke = session_smoke(session, tools, release_profile) if release_profile else None
    require(not any(directory.iterdir()), "stdio probe unexpectedly wrote state")
    return tools, caps, round((perf_counter() - started) * 1000, 2), smoke


def differences(reference, candidate):
    return {
        "missing": sorted(reference.keys() - candidate.keys()),
        "extra": sorted(candidate.keys() - reference.keys()),
        "changed": [name for name in reference if name in candidate
                    and canonical(reference[name]) != canonical(candidate[name])],
    }


def order_matches(reference, candidate):
    return [k for k in reference if k in candidate] == [k for k in candidate if k in reference]


def verify_descriptor_files(reference, directory=HERE, names=PORTED_TOOLS):
    """Check the ordered, checked-in Rust descriptors against the live Python catalog."""
    require(len(names) == len(set(names)), "duplicate name in PORTED_TOOLS")
    expected = set(names)
    files = {path.stem for path in directory.glob("*.json")}
    require(files == expected, f"descriptor files differ (missing: {sorted(expected - files)}; "
            f"extra: {sorted(files - expected)})")
    candidate = {name: json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))
                 for name in names}
    require(expected <= reference.keys(), f"unknown Python tools: {sorted(expected - reference.keys())}")
    require(order_matches(reference, candidate), "descriptor file order differs from the Python subset")
    drift = differences(reference, candidate)["changed"]
    require(not drift, f"descriptor files differ from Python: {', '.join(drift)}")


def expected_session_smoke(profile):
    return "issuance_verified" if profile == "full" else "denial_verified"


def release_report(reference, reference_caps, candidates):
    require(candidates.keys() == PROFILES.keys(), "not all required STDIO profiles were checked")
    missing_everywhere = set(reference).difference(*(c[0] for c in candidates.values()))
    missing_features = {}
    for name in reference:
        if name in missing_everywhere:
            label = next((domain for domain, prefixes in FEATURES if name.startswith(prefixes)), "unclassified")
            missing_features.setdefault(label, []).append(name)

    implementation_blockers = workflow_implementation_blockers()
    ready = (
        not missing_features
        and not any(NOT_EXERCISED.values())
        and not any(implementation_blockers.values())
    )
    stdio_profiles = {}
    for profile, (tools, caps, _, smoke) in candidates.items():
        tool_delta = differences(reference, tools)
        tool_delta["missing"] = sorted(set(tool_delta["missing"]) - missing_everywhere)
        cap_delta = differences(reference_caps, caps)
        ordered = order_matches(reference, tools)
        smoke_ok = smoke == expected_session_smoke(profile)
        result = {
            "tool_count": len(tools), "catalog_difference": tool_delta, "relative_order_matches": ordered,
            "capability_difference": cap_delta, SESSION_TOOL: smoke,
        }
        ready &= ordered and smoke_ok and not any(tool_delta.values()) and not any(cap_delta.values())
        stdio_profiles[profile] = result

    return {
        "release_ready": ready,
        "protocol_version": PROTOCOL,
        "python_tool_count": len(reference),
        "missing_tools_in_all_profiles_by_feature": missing_features,
        "stdio_by_profile": stdio_profiles,
        "not_exercised_release_requirements": NOT_EXERCISED,
        "implementation_blockers": implementation_blockers,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rust", type=Path, default=HERE / "target/release/mcp-lab-core-spike")
    parser.add_argument("--expect-tool", action="append", default=[], metavar="NAME",
                        help="override the default Rust catalog; repeat for each expected tool")
    parser.add_argument("--timeout", type=int, default=10, metavar="SECONDS",
                        help="deadline for each stdio session, including startup and shutdown (default: 10)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dump-python-catalog", action="store_true",
                      help="emit the canonical Python tools/list result as JSON and skip Rust")
    mode.add_argument("--check-descriptors", action="store_true",
                      help="verify checked-in descriptors against Python without compiling or running Rust")
    mode.add_argument("--release-gate", action="store_true",
                      help="report release blockers across all stdio roles; exit 3 if not qualified")
    args = parser.parse_args()
    if (args.release_gate or args.check_descriptors) and args.expect_tool:
        parser.error("--expect-tool cannot narrow the selected gate")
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
                tools, caps, python_ms[profile], smoke = probe(
                    command, root / profile, args.timeout,
                    release_profile=profile if args.release_gate else None,
                )
                if args.release_gate:
                    require(smoke == expected_session_smoke(profile), "canonical capability smoke did not pass")
                servers[profile] = tools, caps
            reference, reference_caps = servers["full"]
            for profile in ("read_only", "project_management"):
                label = f"Python {profile}"
                tools, caps = servers[profile]
                require(list(tools) == list(reference)
                        and canonical((tools, caps)) == canonical((reference, reference_caps)),
                        "catalog, order or capabilities differ from the full-access profile")
            descriptors = list(reference.values())
            if args.dump_python_catalog:
                print(json.dumps({"tools": descriptors}, ensure_ascii=False, indent=2))
                return 0

            if args.check_descriptors:
                label = "checked-in descriptors"
                verify_descriptor_files(reference)
                verify_registry_schema()
                print(json.dumps({"descriptor_count": len(PORTED_TOOLS), "python_tool_count": len(reference)}))
                return 0

            if args.release_gate:
                candidates = {}
                for profile, flags in PROFILES.items():
                    label = f"release candidate {profile}"
                    candidates[profile] = probe(
                        [args.rust.resolve(), *flags], root / f"candidate-{profile}", args.timeout,
                        release_profile=profile,
                    )
                report = release_report(reference, reference_caps, candidates)
                print(json.dumps(report, ensure_ascii=False, indent=2))
                return 0 if report["release_ready"] else RELEASE_BLOCKED

            label = "Rust spike"
            rust, rust_caps, rust_ms, _ = probe([args.rust.resolve()], root / "rust", args.timeout)
            expected = set(args.expect_tool or PORTED_TOOLS)
            require(set(rust) == expected, f"unexpected tool set (missing: {sorted(expected - rust.keys())}; "
                    f"extra: {sorted(rust.keys() - expected)})")
            require(expected <= reference.keys(), "not a subset of the Python catalog")
            require(order_matches(reference, rust), "Rust tools/list order differs from the Python subset")
            require(canonical(rust_caps) == canonical(TOOL_CAPABILITIES),
                    "Rust announced capabilities outside the canonical MCP scope")
            drift = differences(reference, rust)["changed"]
            require(not drift, f"tool descriptors differ from Python: {', '.join(drift)}")
        print(json.dumps({
            "protocol_version": PROTOCOL,
            # Keep the existing order-independent fingerprint for historical runs.
            "python": {"tool_count": len(reference), "catalog_sha256": hashlib.sha256(
                canonical([reference[name] for name in sorted(reference)])).hexdigest(),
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
