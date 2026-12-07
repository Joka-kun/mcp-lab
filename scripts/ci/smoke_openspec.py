#!/usr/bin/env python3
"""Exercise the pinned OpenSpec lifecycle through MCP Lab in a deterministic
disposable fixture.

The smoke must never depend on whichever OpenSpec changes happen to be active
in the repository: it builds a synthetic change inside a temporary copy of the
repository's openspec tree, registers that copy as the workspace and runs
list/show/validate/archive against the fixture only.
"""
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

FIXTURE_CHANGE = "smoke-fixture-change"
FIXTURE_CAPABILITY = "smoke-capability"

PROPOSAL = """# Proposal: OpenSpec Smoke Fixture

## Why

The CI smoke must exercise the pinned OpenSpec lifecycle deterministically,
without depending on whichever OpenSpec changes happen to be active in the
repository.

## What Changes

- Register a disposable fixture project as an MCP Lab workspace.
- List, show and validate one fixture change.
- Archive the fixture change with confirmation and verify the atomic move and
  the requirement merge.
"""

TASKS = """# Implementation Tasks

## 1. Smoke fixture

- [ ] 1.1 Complete the smoke fixture task.
"""

SPEC = f"""# {FIXTURE_CAPABILITY} Specification

## ADDED Requirements

### Requirement: Smoke fixture requirement

The pinned OpenSpec lifecycle MUST list, show, validate and archive a
registered fixture change through MCP Lab.

#### Scenario: Fixture archive merges requirements

- **WHEN** the fixture change is archived with confirmation
- **THEN** the change moves to the archive atomically
- **AND** its requirement appears in the merged main specification
"""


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


def build_fixture(destination: Path) -> None:
    shutil.copytree(ROOT / "openspec", destination / "openspec")
    change = destination / "openspec" / "changes" / FIXTURE_CHANGE
    (change / "specs" / FIXTURE_CAPABILITY).mkdir(parents=True)
    (change / "proposal.md").write_text(PROPOSAL, encoding="utf-8")
    (change / "tasks.md").write_text(TASKS, encoding="utf-8")
    (change / "specs" / FIXTURE_CAPABILITY / "spec.md").write_text(SPEC, encoding="utf-8")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="mcp-lab-openspec-state-") as state:
        os.environ["MCP_LAB_STATE_DIR"] = str(Path(state) / "state")
        repository_openspec = ROOT / "openspec"
        repository_digest = tree_digest(repository_openspec)
        with tempfile.TemporaryDirectory(prefix="mcp-lab-openspec-fixture-") as temporary:
            fixture = Path(temporary)
            build_fixture(fixture)
            change = fixture / "openspec" / "changes" / FIXTURE_CHANGE
            workspace_id = register_workspace("openspec-smoke", fixture)
            listed = json.loads(run("openspec", "list", "--workspace-id", workspace_id))
            shown = json.loads(
                run("openspec", "show", FIXTURE_CHANGE, "--workspace-id", workspace_id)
            )
            validated = json.loads(
                run("openspec", "validate", FIXTURE_CHANGE, "--workspace-id", workspace_id)
            )
            if not isinstance(listed, (dict, list)) or not isinstance(shown, dict) or not isinstance(validated, dict):
                raise RuntimeError("OpenSpec JSON contract returned an unexpected shape")

            tasks = change / "tasks.md"
            content = tasks.read_text(encoding="utf-8")
            tasks.write_text(re.sub(r"(?m)^(\s*-\s*)\[ \]", r"\1[x]", content), encoding="utf-8")

            run(
                "openspec",
                "archive",
                FIXTURE_CHANGE,
                "--workspace-id",
                workspace_id,
                "--confirm",
                timeout=180,
            )

            active = fixture / "openspec" / "changes" / FIXTURE_CHANGE
            archive_root = fixture / "openspec" / "changes" / "archive"
            archived = list(archive_root.glob(f"*-{FIXTURE_CHANGE}"))
            if active.exists() or len(archived) != 1:
                raise RuntimeError(
                    f"OpenSpec archive did not move the change atomically: "
                    f"active={active.exists()}, archives={len(archived)}"
                )
            merged_spec = fixture / "openspec" / "specs" / FIXTURE_CAPABILITY / "spec.md"
            if not merged_spec.is_file():
                raise RuntimeError("OpenSpec archive did not create the merged spec")
            merged_content = merged_spec.read_text(encoding="utf-8")
            for header in re.findall(r"(?m)^### Requirement: .+$", SPEC):
                if header not in merged_content:
                    raise RuntimeError(f"OpenSpec archive did not merge requirement: {header}")

        if tree_digest(repository_openspec) != repository_digest:
            raise RuntimeError("OpenSpec smoke modified the repository's openspec tree")

    print("OpenSpec 2.3.0 through MCP Lab: deterministic fixture list/show/validate/archive: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
