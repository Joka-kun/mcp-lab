"""Compare compiled Rust authorization with the canonical Python tool guards.

This checks the Python role ceiling and action-level backup rules against Rust.
Fixture write opt-in is checked with a real stdio server and a filesystem snapshot;
the authenticated network boundary still requires separate E2E tests.
"""
import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from catalog_parity import PROFILES, stdio
from native_test_binary import native_test_binary


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SERVER = ROOT / "src/mcp_lab/server.py"
RUST = HERE / "target/release/mcp-lab-core-spike"


def python_tool_functions(source):
    tree = ast.parse(source)
    factory, = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "create_server"]
    return {f.name: f for f in factory.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}


def python_denial_messages(source):
    """Match the canonical Python error envelope, not a universal error string."""
    functions = python_tool_functions(source)
    return {
        name: (
            f"Error executing tool {name}: this connection does not authorize the requested operation"
            if any(ast.unparse(d) == "_structured_errors" for d in f.decorator_list)
            else f"Error executing tool {name}"
        )
        for name, f in functions.items()
        if any(isinstance(d, ast.Call) and ast.unparse(d.func) == "server.tool" for d in f.decorator_list)
    }


def python_guards(source):
    functions = python_tool_functions(source)
    # A change in the Python ceiling must invalidate this oracle even when
    # every call site stays identical. Do not execute code from the AST.
    guard, = functions["require_write"].body
    if (not isinstance(guard, ast.If)
            or ast.unparse(guard.test) != "read_only or (project_management and (not attachment))"
            or len(guard.body) != 1 or not isinstance(guard.body[0], ast.Raise) or guard.orelse):
        raise AssertionError("review changed require_write semantics")
    tools = {name for name, f in functions.items() if any(
        isinstance(d, ast.Call) and ast.unparse(d.func) == "server.tool" for d in f.decorator_list
    )}
    # Resolve local helpers such as host_call and update_call transitively.
    def guards(name, seen):
        if name in seen:
            return set()
        found = set()
        for call in ast.walk(functions[name]):
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
                continue
            target = call.func.id
            if target == "require_write":
                if not call.args and not call.keywords:
                    found.add("full")
                elif ast.unparse(call) == "require_write(attachment=True)":
                    found.add("attachment")
                else:
                    raise AssertionError(f"unrecognized guard in {name}")
            elif target in functions:
                found.update(guards(target, seen | {name}))
        return found

    result = {}
    for name in tools:
        policy = guards(name, set())
        if len(policy) > 1:
            raise AssertionError(f"review mixed guards in {name}")
        # The default backup request is guarded. Check read exceptions separately.
        result[name] = [True, not policy, "full" not in policy]
    return result


def backup_action_guards(source):
    tree = ast.parse(source)
    matches = [
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "lab_backup"
    ]
    if len(matches) != 1:
        raise AssertionError("expected exactly one Python lab_backup handler")
    body = matches[0].body

    def action_position(action):
        matches = [
            i for i, stmt in enumerate(body)
            if isinstance(stmt, ast.If)
            and ast.dump(stmt.test) == ast.dump(ast.parse(f"action == {action!r}", mode="eval").body)
        ]
        if len(matches) != 1:
            raise AssertionError(f"review changed lab_backup {action} branch")
        return matches[0]

    positions = {action: action_position(action) for action in ("list", "verify", "create", "restore")}
    write_positions = [
        i for i, stmt in enumerate(body)
        if isinstance(stmt, ast.Expr) and ast.unparse(stmt.value) == "require_write()"
    ]
    if len(write_positions) != 1:
        raise AssertionError("lab_backup must have one explicit require_write guard")
    guard = write_positions[0]
    if not (positions["list"] < positions["verify"] < guard < positions["create"] < positions["restore"]):
        raise AssertionError("lab_backup read actions must precede the write guard and mutations must follow it")
    return {"list": "read", "verify": "read", "create": "write", "restore": "write"}


def minimal_arguments(schema, directory):
    definitions = schema.get("$defs", schema.get("definitions", {}))

    def value(spec, name=""):
        if not isinstance(spec, dict):
            return None
        reference = spec.get("$ref")
        if reference:
            return value(definitions.get(reference.rsplit("/", 1)[-1], {}), name)
        if "default" in spec:
            return spec["default"]
        if "const" in spec:
            return spec["const"]
        choices = spec.get("enum")
        if isinstance(choices, list) and choices:
            return choices[0]
        for union in ("anyOf", "oneOf"):
            choices = spec.get(union)
            if isinstance(choices, list) and choices:
                non_null = [item for item in choices if item.get("type") != "null"]
                return value((non_null or choices)[0], name)

        kind = spec.get("type")
        if isinstance(kind, list):
            kind = next((item for item in kind if item != "null"), None)
        if kind == "object" or "properties" in spec:
            properties = spec.get("properties") or {}
            required = spec.get("required") or []
            return {
                field: value(properties[field], field)
                for field in required
                if field in properties
            }
        if kind == "array":
            items = spec.get("items", {})
            return [value(items, name) for _ in range(int(spec.get("minItems", 0)))]
        if kind == "string":
            if name in {"workspace_id", "project_id", "source_workspace_id", "target_workspace_id"}:
                return "00000000-0000-4000-8000-000000000001"
            if spec.get("format") == "uuid":
                return "00000000-0000-4000-8000-000000000001"
            if spec.get("pattern") == "^[a-f0-9]{64}$":
                return "0" * 64
            if name in {"run_id", "attempt_id", "plan_id"}:
                return "0" * 32
            if name in {"commit_sha", "base_commit", "expected_head", "expected_base", "tree_sha"}:
                return "0" * 40
            if name in {"expected_candidate_sha256", "sha256", "host_key_sha256", "checksum"}:
                return "0" * 64
            if name == "confirmation_token":
                return "0" * 64
            if name == "session_token":
                return "0" * 32 + "." + "0" * 64
            if name == "idempotency_key":
                return "permission-probe-0001"
            if name == "path":
                return str(directory / "missing")
            if name == "destination":
                return "permission-probe"
            if name == "source":
                return "https://example.invalid/repo.git"
            if name == "repository":
                return "example/repo"
            if name == "branch":
                return "permission-probe"
            if name in {"task_id", "depends_on"}:
                return "mcplab-probe"
            if name == "collection_id":
                return "probe"
            if name == "action":
                return "create"
            return "p" * max(5, int(spec.get("minLength", 1)))
        if kind == "integer":
            return int(spec.get("minimum", 0))
        if kind == "number":
            return float(spec.get("minimum", 0))
        if kind == "boolean":
            return False
        return None

    return value(schema, "arguments")


def fixture_snapshot(root):
    rows = []
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            rows.append((relative, "symlink", os.readlink(path)))
        elif path.is_dir():
            rows.append((relative, "directory", info.st_mode & 0o777))
        elif path.is_file():
            rows.append((relative, "file", info.st_mode & 0o777, path.read_bytes()))
        else:
            rows.append((relative, "other", info.st_mode))
    return rows


class AccessParity(unittest.TestCase):
    def test_minimal_plan_arguments_follow_declared_length(self):
        for pattern, expected in ((None, 32), ("^[a-f0-9]{64}$", 64)):
            with self.subTest(pattern=pattern):
                spec = {"type": "string"}
                if pattern is not None:
                    spec["pattern"] = pattern
                schema = {
                    "type": "object",
                    "properties": {"plan_id": spec, "run_id": {"type": "string"}},
                    "required": ["plan_id", "run_id"],
                }
                self.assertEqual(
                    minimal_arguments(schema, Path("/tmp")),
                    {"plan_id": "0" * expected, "run_id": "0" * 32},
                )

    def test_plan_probes_use_real_mcp_descriptors(self):
        # The synthetic test above covers the generator. Check the actual
        # wire schemas too, so catalog changes cannot silently invalidate it.
        for tool, length in (("lab_update_apply", 64), ("lab_update_rollback", 64),
                             ("project_git_merge_apply", 32)):
            with self.subTest(tool=tool):
                schema = json.loads((HERE / f"{tool}.json").read_text(encoding="utf-8"))["inputSchema"]
                self.assertIn("plan_id", schema["required"])
                self.assertEqual(schema["properties"]["plan_id"]["type"], "string")
                value = minimal_arguments(schema, ROOT)["plan_id"]
                self.assertEqual(value, "0" * length)
                if pattern := schema["properties"]["plan_id"].get("pattern"):
                    self.assertRegex(value, pattern)

    def test_guard_drift(self):
        source = SERVER.read_text(encoding="utf-8")
        changed = source.replace("project_management and not attachment", "project_management")
        with self.assertRaisesRegex(AssertionError, "require_write semantics"):
            python_guards(changed)

    def test_denial_messages_follow_python_wrappers(self):
        source = SERVER.read_text(encoding="utf-8")
        messages = python_denial_messages(source)
        self.assertEqual(messages["codebase_index"], "Error executing tool codebase_index")
        self.assertEqual(
            messages["dev_read_file"],
            "Error executing tool dev_read_file: this connection does not authorize the requested operation",
        )
        self.assertEqual(set(messages), set(python_guards(source)))

    def test_backup_action_matrix_matches_python(self):
        source = SERVER.read_text(encoding="utf-8")
        guards = backup_action_guards(source)
        proc = subprocess.run(
            [native_test_binary(), "--ignored", "--exact", "--nocapture",
             "access_policy_tests::emit_backup_action_matrix"],
            capture_output=True, text=True, timeout=10, check=True,
        )
        lines = [line for line in proc.stdout.splitlines() if line.startswith("BACKUP_ACTION_MATRIX=")]
        self.assertEqual(len(lines), 1, proc.stdout)
        observed = json.loads(lines[0].split("=", 1)[1])
        expected = {}
        for action, guard in guards.items():
            for writable in (False, True):
                if guard == "read":
                    roles = [True, True, True]
                else:
                    roles = [True, False, False] if writable else [False, False, False]
                expected[f"{action}:writable={str(writable).lower()}"] = roles
        self.assertEqual(observed, expected)

    def test_task_mutations_are_rejected_without_writable_fixture_side_effects(self):
        if not RUST.is_file():
            raise AssertionError("release Rust binary must be built before the access oracle")
        workspace_id = "00000000-0000-4000-8000-000000000001"
        calls = {
            "dev_task_create": {
                "workspace_id": workspace_id,
                "title": "must not be created",
                "description": "read-only fixture guard",
                "idempotency_key": "readonly-create",
            },
            "dev_task_update": {
                "workspace_id": workspace_id,
                "task_id": "task-1",
                "expected_status": "open",
                "expected_assignee": "",
                "title": "must not be updated",
            },
            "dev_task_complete": {
                "workspace_id": workspace_id,
                "task_id": "task-1",
                "reason": "must not be completed",
                "expected_status": "open",
                "expected_assignee": "",
            },
            "dev_task_dependency": {
                "workspace_id": workspace_id,
                "task_id": "task-1",
                "depends_on": "task-2",
            },
        }

        def snapshot(root):
            rows = []
            for path in sorted(root.rglob("*")):
                info = path.lstat()
                if path.is_symlink():
                    rows.append((path.relative_to(root).as_posix(), "symlink", os.readlink(path)))
                elif path.is_dir():
                    rows.append((path.relative_to(root).as_posix(), "directory", info.st_mode & 0o777))
                elif path.is_file():
                    rows.append((path.relative_to(root).as_posix(), "file", info.st_mode & 0o777, path.read_bytes()))
                else:
                    rows.append((path.relative_to(root).as_posix(), "other", info.st_mode))
            return rows

        with tempfile.TemporaryDirectory(prefix="mcp-lab-readonly-", dir="/tmp") as temporary:
            root = Path(temporary)
            env = {
                "HOME": str(root),
                "PATH": os.defpath,
                "MCP_LAB_SPIKE_DIR": str(root),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            with stdio(
                [str(RUST), "server", "run"],
                env,
                10,
                cwd=root,
                stderr=subprocess.DEVNULL,
            ) as (session, _started):
                session.initialize("mcp-lab-readonly-write-guard")
                session.send("notifications/initialized", {})
                tools = session.list_tools()
                self.assertTrue(set(calls) <= tools.keys())
                before = snapshot(root)
                for name, arguments in calls.items():
                    reply = session.rpc("tools/call", {"name": name, "arguments": arguments})
                    result = reply.get("result")
                    self.assertIsInstance(result, dict, reply)
                    self.assertIs(result.get("isError"), True, reply)
                    blocks = result.get("content")
                    self.assertTrue(blocks and blocks[0].get("text") == f"Error executing tool {name}", reply)
                    self.assertEqual(snapshot(root), before, f"{name} changed a read-only fixture")


    def test_direct_filesystem_writes_require_writable_fixture(self):
        if not RUST.is_file():
            raise AssertionError("release Rust binary must be built before the access oracle")
        workspace_a = "00000000-0000-4000-8000-000000000001"
        workspace_b = "00000000-0000-4000-8000-000000000002"
        with tempfile.TemporaryDirectory(prefix="mcp-lab-readonly-fs-", dir="/tmp") as temporary:
            root = Path(temporary)
            (root / "catalog").mkdir(mode=0o700)
            env = {
                "HOME": str(root),
                "PATH": os.defpath,
                "MCP_LAB_SPIKE_DIR": str(root),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            calls = {
                "project_import": {
                    "name": "probe",
                    "source": str(root / "missing.git"),
                    "destination": "probe",
                    "confirmed": True,
                },
                "project_move": {
                    "workspace_id": workspace_a,
                    "destination": "moved",
                    "confirmed": True,
                },
                "project_git_merge_preview": {
                    "target_workspace_id": workspace_a,
                    "source_workspace_id": workspace_b,
                },
                "project_git_merge_apply": {
                    "plan_id": "0" * 32,
                    "confirmed": True,
                },
                "workspace_store_migrate": {
                    "workspace_id": workspace_a,
                    "preview_sha256": "0" * 64,
                    "confirmed": True,
                },
                "workspace_migration_rollback": {
                    "workspace_id": workspace_a,
                    "confirmed": True,
                },
            }
            with stdio(
                [str(RUST), "server", "run"],
                env,
                10,
                cwd=root,
                stderr=subprocess.DEVNULL,
            ) as (session, _started):
                session.initialize("mcp-lab-readonly-filesystem-guard")
                session.send("notifications/initialized", {})
                tools = session.list_tools()
                self.assertTrue(set(calls) <= tools.keys())
                before = fixture_snapshot(root)
                for name, arguments in calls.items():
                    reply = session.rpc("tools/call", {"name": name, "arguments": arguments})
                    result = reply.get("result")
                    self.assertIsInstance(result, dict, (name, reply))
                    self.assertIs(result.get("isError"), True, (name, reply))
                    blocks = result.get("content") or []
                    self.assertTrue(
                        blocks
                        and blocks[0].get("text")
                        == f"Error executing tool {name}: writable fixture was not explicitly selected",
                        (name, reply),
                    )
                    self.assertEqual(
                        fixture_snapshot(root), before,
                        f"{name} changed a read-only fixture",
                    )

    def test_all_restricted_write_invocations_match_python_and_rust(self):
        if not RUST.is_file():
            raise AssertionError("release Rust binary must be built before the access oracle")
        source = SERVER.read_text(encoding="utf-8")
        expected = python_guards(source)
        denial_messages = python_denial_messages(source)
        self.assertEqual(set(expected), set(denial_messages))
        protected = {name: roles for name, roles in expected.items() if not all(roles)}
        self.assertIn("documents_collections", protected)
        self.assertEqual(expected["project_attach"], [True, False, True])

        for profile, role_index in (("read_only", 1), ("project_management", 2)):
            denied = sorted(name for name, roles in protected.items() if not roles[role_index])
            self.assertTrue(denied)
            for runtime in ("python", "rust"):
                with self.subTest(profile=profile, runtime=runtime):
                    with tempfile.TemporaryDirectory(
                        prefix=f"mcp-lab-{runtime}-{profile}-", dir="/tmp"
                    ) as temporary:
                        directory = Path(temporary) / "probe"
                        directory.mkdir(mode=0o700)
                        env = {
                            "HOME": str(directory),
                            "PATH": os.defpath,
                            "PYTHONPATH": str(ROOT / "src"),
                            "PYTHONDONTWRITEBYTECODE": "1",
                            "MCP_LAB_STATE_DIR": str(directory / "registry"),
                            "MCP_LAB_SPIKE_DIR": str(directory),
                            "MCP_LAB_DOCUMENT_COLLECTIONS_JSON": "{}",
                        }
                        if runtime == "rust":
                            # Exercise the profile ceiling, not the fixture's
                            # independent read-only safety gate.
                            env["MCP_LAB_SPIKE_WRITABLE"] = "1"
                            command = [str(RUST), "server", "run", *PROFILES[profile]]
                        else:
                            command = [
                                sys.executable, "-m", "mcp_lab.cli", "--root", str(ROOT),
                                "server", "run", *PROFILES[profile],
                            ]

                        with stdio(command, env, 30, cwd=directory) as (session, _started):
                            session.initialize(f"mcp-lab-{runtime}-{profile}-permission-oracle")
                            session.send("notifications/initialized", {})
                            tools = session.list_tools()
                            self.assertEqual(set(expected), set(tools))
                            before = fixture_snapshot(directory)
                            for name in denied:
                                with self.subTest(tool=name):
                                    arguments = minimal_arguments(tools[name]["inputSchema"], directory)
                                    if name == "lab_backup":
                                        arguments["action"] = "create"
                                    try:
                                        reply = session.rpc(
                                            "tools/call", {"name": name, "arguments": arguments}
                                        )
                                    finally:
                                        # Inspect the fixture even if the RPC fails or
                                        # returns an unexpected authorization envelope.
                                        self.assertEqual(
                                            fixture_snapshot(directory), before,
                                            f"{runtime} {profile} {name} changed a denied fixture",
                                        )
                                    result = reply.get("result")
                                    self.assertIsInstance(result, dict, (runtime, profile, name, reply))
                                    self.assertIs(result.get("isError"), True, (runtime, profile, name, reply))
                                    blocks = result.get("content") or []
                                    expected_error = denial_messages[name]
                                    self.assertTrue(
                                        blocks and blocks[0].get("text") == expected_error,
                                        (runtime, profile, name, reply),
                                    )

                            if profile == "project_management":
                                # The attachment exception is intentional. A
                                # missing path reaches the handler but cannot
                                # create a workspace or alter the fixture.
                                arguments = minimal_arguments(
                                    tools["project_attach"]["inputSchema"], directory
                                )
                                arguments["path"] = str(directory / "not-a-git-root")
                                reply = session.rpc(
                                    "tools/call", {"name": "project_attach", "arguments": arguments}
                                )
                                result = reply.get("result")
                                self.assertIsInstance(result, dict, reply)
                                blocks = result.get("content") or []
                                self.assertFalse(
                                    blocks and "does not authorize" in blocks[0].get("text", ""),
                                    (runtime, profile, reply),
                                )
                                self.assertEqual(fixture_snapshot(directory), before)

                            # The backup read actions are intentionally
                            # available to restricted profiles; mutations are
                            # checked above with action=create.
                            backup = minimal_arguments(tools["lab_backup"]["inputSchema"], directory)
                            for action in ("list", "verify"):
                                arguments = dict(backup, action=action)
                                if action == "verify":
                                    arguments["reference"] = str(directory / "missing-backup")
                                reply = session.rpc(
                                    "tools/call", {"name": "lab_backup", "arguments": arguments}
                                )
                                result = reply.get("result")
                                self.assertIsInstance(result, dict, reply)
                                blocks = result.get("content") or []
                                self.assertFalse(
                                    blocks and "does not authorize" in blocks[0].get("text", ""),
                                    (runtime, profile, action, reply),
                                )
                                # Python backup list initializes a private state directory and
                                # an empty maintenance lock. No other changes are allowed.
                                expected_snapshot = before
                                if runtime == "python":
                                    expected_snapshot = sorted([
                                        *before,
                                        ("registry", "directory", 0o700),
                                        ("registry.maintenance.lock", "file", 0o600, b""),
                                    ])
                                self.assertEqual(fixture_snapshot(directory), expected_snapshot)

    def test_role_ceiling_matches_python(self):
        expected = python_guards(SERVER.read_text(encoding="utf-8"))
        self.assertIn("lab_backup", expected)
        self.assertEqual(expected["project_attach"], [True, False, True])
        self.assertEqual(expected["dev_session_open"], [True, False, False])
        self.assertEqual(expected["lab_status"], [True, True, True])
        proc = subprocess.run(
            [native_test_binary(), "--ignored", "--exact", "--nocapture",
             "access_policy_tests::emit_role_ceiling"],
            capture_output=True, text=True, timeout=10, check=True,
        )
        lines = [line for line in proc.stdout.splitlines() if line.startswith("ROLE_CEILING=")]
        self.assertEqual(len(lines), 1, proc.stdout)
        observed = json.loads(lines[0].split("=", 1)[1])
        self.assertEqual(set(observed), set(expected))
        for name in sorted(expected):
            with self.subTest(tool=name):
                self.assertEqual(observed[name], expected[name])


if __name__ == "__main__":
    unittest.main()
