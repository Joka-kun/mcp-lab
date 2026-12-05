#!/usr/bin/env python3
"""Exercise the pinned OpenSpec lifecycle through the MCP Lab CLI in a scratch copy."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[2]


def run(*arguments: str, timeout: int = 120) -> str:
    completed = subprocess.run(
        ["mcp-lab", "--root", str(ROOT), *arguments],
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
    if completed.returncode:
        raise RuntimeError(
            f"mcp-lab {' '.join(arguments)} failed ({completed.returncode}): "
            f"{completed.stderr[-4000:] or completed.stdout[-4000:]}"
        )
    return completed.stdout


def main() -> int:
    listed = json.loads(run("openspec", "list", "--workspace", str(ROOT)))
    shown = json.loads(run("openspec", "show", "greenfield-platform", "--workspace", str(ROOT)))
    validated = json.loads(
        run("openspec", "validate", "greenfield-platform", "--workspace", str(ROOT))
    )
    if not isinstance(listed, (dict, list)) or not isinstance(shown, dict) or not isinstance(validated, dict):
        raise RuntimeError("OpenSpec JSON contract returned an unexpected shape")

    source = ROOT / "openspec"
    with tempfile.TemporaryDirectory(prefix="mcp-lab-openspec-archive-") as temporary:
        scratch = Path(temporary)
        shutil.copytree(source, scratch / "openspec")
        changes = scratch / "openspec" / "changes"
        fixture_name = "archive-smoke-ci"
        source_change = changes / "greenfield-platform"
        delta_root = source_change / "specs"
        delta_specs = list(delta_root.rglob("spec.md"))
        if not delta_specs:
            raise RuntimeError("greenfield-platform has no spec deltas to verify")
        expected_requirements = {
            delta.relative_to(delta_root): re.findall(
                r"(?m)^### Requirement: .+$",
                delta.read_text(encoding="utf-8"),
            )
            for delta in delta_specs
        }
        shutil.copytree(source_change, changes / fixture_name)
        tasks = changes / fixture_name / "tasks.md"
        content = tasks.read_text(encoding="utf-8")
        content = re.sub(r"(?m)^(\s*-\s*)\[ \]", r"\1[x]", content)
        tasks.write_text(content, encoding="utf-8")

        run(
            "openspec",
            "archive",
            fixture_name,
            "--workspace",
            str(scratch),
            "--confirm",
            timeout=180,
        )
        active = changes / fixture_name
        archive_root = changes / "archive"
        archived = list(archive_root.glob(f"*-{fixture_name}"))
        if active.exists() or len(archived) != 1:
            raise RuntimeError(
                f"OpenSpec archive did not move the change atomically: "
                f"active={active.exists()}, archives={len(archived)}"
            )
        merged_specs = scratch / "openspec" / "specs"
        for relative_path, requirement_headers in expected_requirements.items():
            merged_spec = merged_specs / relative_path
            if not merged_spec.is_file():
                raise RuntimeError(f"OpenSpec archive did not create merged spec: {relative_path}")
            merged_content = merged_spec.read_text(encoding="utf-8")
            missing = [header for header in requirement_headers if header not in merged_content]
            if missing:
                raise RuntimeError(
                    f"OpenSpec archive did not merge requirements from {relative_path}: {missing}"
                )

    print("OpenSpec 2.3.0 through MCP Lab: list/show/strict-validate/archive scratch lifecycle: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
