from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# External Home Lab control-plane modules are not product dependencies.
FORBIDDEN_IMPORT = re.compile(
    r"^\s*(?:from|import)\s+(?:home_lab|homelab|lab_ai_dev|mcp_lab_home_lab)(?:\.|\s|$)",
    re.MULTILINE,
)


class ProductBoundaryTests(unittest.TestCase):
    def test_runtime_has_no_external_home_lab_control_plane_imports(self):
        violations: list[str] = []
        for source in sorted((ROOT / "src").rglob("*.py")):
            matches = FORBIDDEN_IMPORT.findall(source.read_text(encoding="utf-8"))
            if matches:
                violations.append(str(source.relative_to(ROOT)))
        self.assertEqual(
            violations,
            [],
            "MCP Lab runtime must not import an installed Home Lab control plane",
        )

    def test_python_dependencies_do_not_include_home_lab_control_plane_packages(self):
        manifest = (ROOT / "pyproject.toml").read_text(encoding="utf-8").lower()
        forbidden = ("home-lab", "homelab", "lab-ai-dev", "mcp-lab-home-lab")
        found = [name for name in forbidden if name in manifest]
        self.assertEqual(
            found,
            [],
            "MCP Lab must bootstrap and operate without external Home Lab packages",
        )


if __name__ == "__main__":
    unittest.main()
