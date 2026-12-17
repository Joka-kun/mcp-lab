"""Compare compiled Rust authorization with the canonical Python tool guards.

This checks the role ceiling before dispatch. It does not exercise side effects,
fixture writability or the authenticated network boundary.
"""
import ast
import json
from pathlib import Path
import subprocess
import unittest

from native_test_binary import native_test_binary


SERVER = Path(__file__).resolve().parents[2] / "src/mcp_lab/server.py"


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


class AccessParity(unittest.TestCase):
    def test_guard_drift(self):
        source = SERVER.read_text(encoding="utf-8")
        changed = source.replace("project_management and not attachment", "project_management")
        with self.assertRaisesRegex(AssertionError, "require_write semantics"):
            python_guards(changed)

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
