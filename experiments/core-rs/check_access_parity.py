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
import tempfile
import unittest

from catalog_parity import stdio
from native_test_binary import native_test_binary


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SERVER = ROOT / "src/mcp_lab/server.py"
RUST = HERE / "target/release/mcp-lab-core-spike"


def python_guards(source):
    tree = ast.parse(source)
    factory, = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "create_server"]
    functions = {f.name: f for f in factory.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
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


class AccessParity(unittest.TestCase):
    def test_guard_drift(self):
        source = SERVER.read_text(encoding="utf-8")
        changed = source.replace("project_management and not attachment", "project_management")
        with self.assertRaisesRegex(AssertionError, "require_write semantics"):
            python_guards(changed)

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
