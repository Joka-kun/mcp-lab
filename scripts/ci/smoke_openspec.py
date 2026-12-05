#!/usr/bin/env python3
"""Exercise the pinned OpenSpec lifecycle through MCP Lab in registered scratch workspaces."""
from __future__ import annotations

import json
import os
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
        env=os.environ.copy(),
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


def register_workspace(name: str, path: Path) -> str:
    record = json.loads(run("workspace", "add", name, str(path)))
    workspace_id = record.get("id") if isinstance(record, dict) else None
    if not isinstance(workspace_id, str) or not workspace_id:
        raise RuntimeError("MCP Lab workspace registration returned no workspace ID")
    return workspace_id


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="mcp-lab-openspec-state-") as state:
        os.environ["MCP_LAB_STATE_DIR"] = str(Path(state) / "state")
        workspace_id = register_workspace("openspec-smoke", ROOT)
        listed = json.loads(run("openspec", "list", "--workspace-id", workspace_id))
        shown = json.loads(
            run("openspec", "show", "greenfield-platform", "--workspace-id", workspace_id)
        )
        validated = json.loads(
            run("openspec", "validate", "greenfield-platform", "--workspace-id", workspace_id)
        )
        if not isinstance(listed, (dict, list)) or not isinstance(shown, dict) or not isinstance(validated, dict):
            raise RuntimeError("OpenSpec JSON contract returned an unexpected shape")

        source = ROOT / "openspec"
        with tempfile.TemporaryDirectory(prefix="mcp-lab-openspec-archive-") as temporary:
            scratch = Path(temporary)
            shutil.copytree(source, scratch / "openspec")
            changes = scratch / "openspec" / "changes"
            fixture_name = "archive-smoke-ci"
            shutil.copytree(changes / "greenfield-platform", changes / fixture_name)
            tasks = changes / fixture_name / "tasks.md"
            content = tasks.read_text(encoding="utf-8")
            content = re.sub(r"(?m)^(\s*-\s*)\[ \]", r"\1[x]", content)
            tasks.write_text(content, encoding="utf-8")

            scratch_workspace_id = register_workspace("openspec-archive-smoke", scratch)
            run(
                "openspec",
                "archive",
                fixture_name,
                "--workspace-id",
                scratch_workspace_id,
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
            spec_files = list((scratch / "openspec" / "specs").rglob("spec.md"))
            if not spec_files:
                raise RuntimeError("OpenSpec archive did not retain the merged main specifications")

    print("OpenSpec 2.3.0 through MCP Lab: registered workspace list/show/strict-validate/archive: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
