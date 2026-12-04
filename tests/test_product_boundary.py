from __future__ import annotations

import ast
import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_MODULES = {"home_lab", "homelab", "lab_ai_dev", "mcp_lab_home_lab"}
FORBIDDEN_EXECUTABLES = {"home-lab", "homelab", "lab-ai-dev", "mcp-lab-home-lab"}
FORBIDDEN_EXECUTABLE_LINE = re.compile(
    r"^\s*(?:exec\s+)?(?:home-lab|homelab|lab-ai-dev|mcp-lab-home-lab)(?:\s|$)",
    re.IGNORECASE | re.MULTILINE,
)


class ProductBoundaryTests(unittest.TestCase):
    def test_runtime_and_bootstrap_code_do_not_import_or_launch_external_control_plane(self):
        violations: list[str] = []
        for code_root in (ROOT / "src", ROOT / "scripts"):
            if not code_root.exists():
                continue
            for source in sorted(code_root.rglob("*.py")):
                tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
                for node in ast.walk(tree):
                    module_names: list[str] = []
                    if isinstance(node, ast.Import):
                        module_names.extend(alias.name.split(".", 1)[0] for alias in node.names)
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        module_names.append(node.module.split(".", 1)[0])
                    if FORBIDDEN_MODULES.intersection(module_names):
                        violations.append(str(source.relative_to(ROOT)))
                        break
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        if node.value.lower() in FORBIDDEN_EXECUTABLES:
                            violations.append(str(source.relative_to(ROOT)))
                            break
            for source in sorted(code_root.rglob("*.sh")):
                if FORBIDDEN_EXECUTABLE_LINE.search(source.read_text(encoding="utf-8")):
                    violations.append(str(source.relative_to(ROOT)))
        self.assertEqual(
            sorted(set(violations)),
            [],
            "MCP Lab runtime/bootstrap code must not import or launch an external Home Lab control plane",
        )

    def test_python_dependencies_do_not_include_home_lab_control_plane_packages(self):
        manifest = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        dependencies = list(manifest.get("project", {}).get("dependencies", []))
        for group in manifest.get("project", {}).get("optional-dependencies", {}).values():
            dependencies.extend(group)
        forbidden = {"home-lab", "homelab", "lab-ai-dev", "mcp-lab-home-lab"}
        found = []
        for requirement in dependencies:
            package = re.split(r"[\s<>=!~;\[]", requirement, maxsplit=1)[0]
            if package.lower().replace("_", "-") in forbidden:
                found.append(package)
        self.assertEqual(
            found,
            [],
            "MCP Lab must bootstrap and operate without external Home Lab packages",
        )

    def test_architecture_decision_record_numbers_are_unique_and_match_filenames(self):
        records = sorted((ROOT / "docs" / "adr").glob("[0-9][0-9][0-9][0-9]-*.md"))
        numbers: list[str] = []
        for record in records:
            filename_number = record.name[:4]
            heading = re.search(
                r"^# ADR (\d{4}):",
                record.read_text(encoding="utf-8"),
                re.MULTILINE,
            )
            self.assertIsNotNone(heading, f"{record} must have an ADR heading")
            self.assertEqual(heading.group(1), filename_number, f"{record} filename and heading must match")
            numbers.append(filename_number)
        self.assertEqual(len(numbers), len(set(numbers)), "ADR numbers must be unique")


if __name__ == "__main__":
    unittest.main()
