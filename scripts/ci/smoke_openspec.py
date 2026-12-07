#!/usr/bin/env python3
"""Exercise the pinned OpenSpec lifecycle through MCP Lab in registered scratch workspaces."""
from __future__ import annotations

import hashlib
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


def tree_digest(root: Path) -> str:
    """Hash a small project tree without following symlinks."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise RuntimeError(f"unexpected symlink in OpenSpec smoke tree: {path}")
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8"))
        if path.is_dir():
            digest.update(b"\0D")
        elif path.is_file():
            digest.update(b"\0F")
            with path.open("rb") as source:
                digest.update(hashlib.file_digest(source, "sha256").digest())
        else:
            raise RuntimeError(f"unsupported file in OpenSpec smoke tree: {path}")
    return digest.hexdigest()


def register_workspace(name: str, path: Path) -> str:
    record = json.loads(run("workspace", "add", name, str(path)))
    workspace_id = record.get("id") if isinstance(record, dict) else None
    if not isinstance(workspace_id, str) or not workspace_id:
        raise RuntimeError("MCP Lab workspace registration returned no workspace ID")
    return workspace_id


def pick_active_change() -> str:
    """Pick the first active change that carries a verifiable spec delta.

    The smoke must never reference an archived change: active changes come and
    go, so the name is resolved at run time from the repository state.
    """
    changes_root = ROOT / "openspec" / "changes"
    for change in sorted(path for path in changes_root.iterdir()
                         if path.is_dir() and path.name != "archive"):
        delta_root = change / "specs"
        specs = list(delta_root.rglob("spec.md")) if delta_root.is_dir() else []
        if specs and any(
            re.search(r"(?m)^### Requirement: .+$", spec.read_text(encoding="utf-8"))
            for spec in specs
        ):
            return change.name
    raise RuntimeError("no active OpenSpec change with requirement deltas found for the smoke test")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="mcp-lab-openspec-state-") as state:
        os.environ["MCP_LAB_STATE_DIR"] = str(Path(state) / "state")
        workspace_id = register_workspace("openspec-smoke", ROOT)
        change_name = pick_active_change()
        active_repo_change = ROOT / "openspec" / "changes" / change_name
        active_repo_digest = tree_digest(active_repo_change)
        listed = json.loads(run("openspec", "list", "--workspace-id", workspace_id))
        shown = json.loads(
            run("openspec", "show", change_name, "--workspace-id", workspace_id)
        )
        validated = json.loads(
            run("openspec", "validate", change_name, "--workspace-id", workspace_id)
        )
        if not isinstance(listed, (dict, list)) or not isinstance(shown, dict) or not isinstance(validated, dict):
            raise RuntimeError("OpenSpec JSON contract returned an unexpected shape")

        source = ROOT / "openspec"
        with tempfile.TemporaryDirectory(prefix="mcp-lab-openspec-archive-") as temporary:
            scratch = Path(temporary)
            shutil.copytree(source, scratch / "openspec")
            changes = scratch / "openspec" / "changes"
            fixture_name = "archive-smoke-ci"
            source_change = changes / change_name
            delta_root = source_change / "specs"
            delta_specs = list(delta_root.rglob("spec.md"))
            if not delta_specs:
                raise RuntimeError(f"{change_name} has no spec deltas to verify")
            expected_requirements = {
                delta.relative_to(delta_root): re.findall(
                    r"(?m)^### Requirement: .+$",
                    delta.read_text(encoding="utf-8"),
                )
                for delta in delta_specs
            }
            if not any(expected_requirements.values()):
                raise RuntimeError(f"{change_name} delta specs contain no requirement headings to verify")
            shutil.copytree(source_change, changes / fixture_name)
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
            if not active_repo_change.is_dir() or tree_digest(active_repo_change) != active_repo_digest:
                raise RuntimeError("OpenSpec archive smoke modified the repository's active change")

    print("OpenSpec 2.3.0 through MCP Lab: registered workspace list/show/strict-validate/archive: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
