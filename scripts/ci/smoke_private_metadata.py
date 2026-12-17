"""Check both private stores with pinned binaries and a disposable Git clone."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile

from mcp_lab import backup, beads, openspec, project_git, projects
from smoke_openspec import FIXTURE_CAPABILITY, FIXTURE_CHANGE, PROPOSAL, ROOT, SPEC, TASKS


def smoke(root: Path) -> None:
    catalog = root / "catalog"
    source = catalog / "fixture"
    source.mkdir(parents=True)
    os.environ.update(MCP_LAB_STATE_DIR=str(root / "state"), MCP_LAB_PROJECTS_ROOT=str(catalog))

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@localhost", *args],
            cwd=source, timeout=30, text=True,
        ).strip()

    git("init", "-q")
    git("commit", "--allow-empty", "-qm", "base")
    head = git("rev-parse", "HEAD")
    project = projects.attach_project("Fixture", path=source, repository=None, remote=None)
    wid = project.workspace_id
    source.chmod(0o555)
    try:
        assert openspec.instructions(ROOT, wid, "create").returncode == 0
        assert openspec.create_change(ROOT, wid, FIXTURE_CHANGE, "Private metadata smoke")["created"]
        for artifact, content in (("proposal", PROPOSAL), ("tasks", TASKS.replace("[ ]", "[x]")),
                                  ("spec_delta", SPEC)):
            openspec.write_artifact(wid, FIXTURE_CHANGE, artifact, content,
                                    capability=FIXTURE_CAPABILITY if artifact == "spec_delta" else None)
        checked = openspec.validate_item(ROOT, wid, FIXTURE_CHANGE)
        assert not checked.returncode, checked.stdout + checked.stderr
        print("Private OpenSpec authoring and validation passed", flush=True)
        task = beads.create_task(ROOT, wid, "fixture", "Test private metadata", "Disposable",
                                 idempotency_key="private-metadata-test")["task"]
        assert git("rev-parse", "HEAD") == head
        assert {item.name for item in source.iterdir()} == {".git"}
        print("Private Beads task creation passed", flush=True)
    finally:
        source.chmod(0o755)
    target = catalog / "recovered"
    source.rename(target)
    plan = project_git.repair_preview(wid, str(target))
    project_git.repair_workspace(wid, str(target), plan["preview_sha256"], confirm=True)
    archived = openspec.archive_change(ROOT, wid, FIXTURE_CHANGE, confirmed=True)
    assert not archived.returncode, archived.stdout + archived.stderr
    bundle = backup.create_backup()
    backup.verify_backup(bundle)
    backup.restore_backup(bundle)
    assert any(item["id"] == task["id"] for item in beads.search_tasks(ROOT, wid))
    specs = json.loads(openspec.list_items(ROOT, wid, specs=True).stdout)["specs"]
    assert FIXTURE_CAPABILITY in {item["id"] for item in specs}
    assert {item.name for item in target.iterdir()} == {".git"}
    print("Repair, native archive and registry restore passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        smoke(Path(temp))
