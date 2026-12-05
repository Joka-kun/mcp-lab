from __future__ import annotations

import ast
import unittest
from pathlib import Path


_FORBIDDEN_IMPORTS = {"subprocess", "selectors"}
_FORBIDDEN_OS_IMPORTS = {"killpg", "system", "popen"}
_FORBIDDEN_ASYNCIO_IMPORTS = {"create_subprocess_exec", "create_subprocess_shell"}
_FORBIDDEN_CALLS = {
    "subprocess.Popen",
    "subprocess.run",
    "subprocess.call",
    "subprocess.check_call",
    "subprocess.check_output",
    "os.killpg",
    "os.system",
    "os.popen",
    "selectors.DefaultSelector",
    "asyncio.create_subprocess_exec",
    "asyncio.create_subprocess_shell",
}


def _dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return ""


class ArchitectureFitnessTests(unittest.TestCase):
    def test_native_process_supervision_is_centralized(self):
        source_root = Path(__file__).resolve().parents[1] / "src" / "mcp_lab"
        self.assertTrue(source_root.is_dir(), "MCP Lab source package is missing")
        offenders = []

        for path in sorted(source_root.rglob("*.py")):
            if path.name == "process.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name in _FORBIDDEN_IMPORTS:
                            offenders.append(f"{path.name}:{node.lineno}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    if node.module in _FORBIDDEN_IMPORTS:
                        offenders.append(f"{path.name}:{node.lineno}: from {node.module} import ...")
                    if node.module == "os" and any(
                        alias.name in _FORBIDDEN_OS_IMPORTS for alias in node.names
                    ):
                        offenders.append(f"{path.name}:{node.lineno}: direct os process API import")
                    if node.module == "asyncio" and any(
                        alias.name in _FORBIDDEN_ASYNCIO_IMPORTS for alias in node.names
                    ):
                        offenders.append(f"{path.name}:{node.lineno}: direct asyncio subprocess import")
                elif isinstance(node, ast.Call):
                    call_name = _dotted_name(node.func)
                    if call_name in _FORBIDDEN_CALLS:
                        offenders.append(f"{path.name}:{node.lineno}: {call_name}()")
                    if any(keyword.arg == "start_new_session" for keyword in node.keywords):
                        offenders.append(f"{path.name}:{node.lineno}: start_new_session process group")

        self.assertEqual(
            offenders,
            [],
            "Native process supervision must be centralized in mcp_lab.process:\n"
            + "\n".join(offenders),
        )


if __name__ == "__main__":
    unittest.main()
