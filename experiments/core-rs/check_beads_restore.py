"""Differential oracle for lab_backup over disposable registries and Beads stubs.

The Rust spike's ``lab_backup`` create bundles the whole fixture root (registry
``workspace-fixture-write.sqlite3`` plus the fixture-resident ``beads/<workspace_id>/`` store), and
its restore copies that bundle back, so a restore reverts BOTH the workspace
registry and the Beads task store. The Python reference's ``create_backup``
captures only the registry (runs/specs), and ``restore_backup`` keeps the live
external Beads stores, so its restore reverts the registry only.

This check runs both stdio servers over one hermetic fixture, mutates the live
registry and Beads store after a backup, restores on each core, and proves:

* ``workspace_list`` on both cores reverts to the original single workspace;
* ``dev_task_search`` (brief) on Rust reverts to the original fixture tasks.

The Python reference reads Beads through the pinned CLI, so the fixture stages a
minimal ``bd`` stub under ``MCP_LAB_ROOT/.state/components`` that reads the same
``issues.json`` store. Nothing touches MCP_LAB_STATE_DIR outside the fixture.
"""

import json
import os
import sqlite3
import subprocess
import shutil
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path

from check import call_params, inventory, server, successful_read

NAME = "lab_backup"
SEARCH = "dev_task_search"
LIST = "workspace_list"
PREFIX = "lab"
ARCH = "linux_amd64"
BEADS_VERSION = "1.4.0"
# Original registry: one workspace. Original Beads store: two open tasks.
WORKSPACE = ("a0000000-0000-4000-8000-000000000001", "alpha")
ORIGINAL_TASKS = [
    {"id": "lab-1", "title": "first", "status": "open", "priority": 2, "issue_type": "task",
     "assignee": "", "description": "alpha one", "notes": "", "dependencies": [], "dependents": []},
    {"id": "lab-2", "title": "second", "status": "open", "priority": 1, "issue_type": "task",
     "assignee": "", "description": "alpha two", "notes": "", "dependencies": [], "dependents": []},
]
EXTRA_WORKSPACE = ("b0000000-0000-4000-8000-000000000002", "delta")
EXTRA_TASK = {"id": "lab-3", "title": "injected", "status": "open", "priority": 0, "issue_type": "task",
              "assignee": "", "description": "live mutation", "notes": "", "dependencies": [], "dependents": []}
LOCK = Path(__file__).resolve().parents[2] / "versions" / "components.lock.json"
# Minimal pinned-Beads stub: reads the fixture-resident issues.json store and
# serves the list/search subset that mcp_lab.beads.search_tasks invokes.
BD_STUB = r"""#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
while argv and argv[0] in ("--readonly", "--sandbox"):
    argv = argv[1:]
if not argv:
    sys.exit(2)
sub = argv[0]
flags = argv[1:]
query = status = None
limit = None
brief = "--brief" in flags
for i, flag in enumerate(flags):
    if flag == "--query":
        query = flags[i + 1]
    elif flag == "--status":
        status = flags[i + 1]
    elif flag == "--limit":
        limit = int(flags[i + 1])
store = os.environ["BEADS_DIR"]
with open(os.path.join(store, "issues.json"), encoding="utf-8") as stream:
    tasks = json.load(stream)
rows = []
for task in tasks:
    if status and status != "all" and task["status"] != status:
        continue
    if query and query.lower() not in task["title"].lower():
        continue
    row = {key: task[key] for key in
           ("id", "title", "status", "priority", "issue_type", "assignee")}
    row["dependency_count"] = len(task.get("dependencies", []))
    row["dependent_count"] = len(task.get("dependents", []))
    row["description"] = task.get("description", "")
    rows.append(row)
if limit is not None and limit > 0:
    rows = rows[:limit]
print(json.dumps(rows))
"""


def _pinned_beads_sha256() -> str:
    lock = json.loads(LOCK.read_text())
    for component in lock["components"]:
        if component["id"] == "beads":
            return component["artifacts"]["linux/amd64"]["sha256"]
    raise AssertionError("beads component missing from the pinned catalog")


def _stage_bd(root: Path, sha256: str) -> None:
    target = root / ".state" / "components" / "beads" / BEADS_VERSION / "linux_amd64"
    (target / "bin").mkdir(parents=True, exist_ok=True)
    binary = target / "bin" / "bd"
    binary.write_text(BD_STUB, encoding="utf-8")
    binary.chmod(0o700)
    (target / "install.json").write_text(json.dumps({
        "schema_version": 2, "component_id": "beads", "version": BEADS_VERSION,
        "platform": "linux/amd64", "artifact_sha256": sha256, "binary_path": "bin/bd",
        "binary_size_bytes": binary.stat().st_size,
        "binary_sha256": __import__("hashlib").sha256(binary.read_bytes()).hexdigest(),
    }), encoding="utf-8")
WRITABLE_DB = "workspace-fixture-write.sqlite3"


def _seed_store(root: Path, tasks) -> None:
    beads = root / "beads" / WORKSPACE[0]
    beads.mkdir(parents=True, exist_ok=True)
    (beads / "embeddeddolt").mkdir(exist_ok=True)
    (beads / "config.yaml").write_text(f"issue-prefix: {PREFIX}\n", encoding="utf-8")
    (beads / "issues.json").write_text(json.dumps(tasks), encoding="utf-8")



def _seed_source_registry(root: Path, workspace) -> None:
    # Let the canonical state layer create and migrate the schema, then insert
    (root / "ws").mkdir(exist_ok=True)
    # a fixed-id row so both cores see the same registry without a migration race.
    from unittest.mock import patch
    from mcp_lab.state import _database
    with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(root)}, clear=True):
        with _database() as db:
            db.execute(
                "INSERT INTO workspaces(id, name, name_key, root_path, created_at) VALUES (?, ?, ?, ?, ?)",
                (*workspace, workspace[1].lower(), str(root / "ws"), "2026-12-16T00:00:00Z"),
            )


def _add_workspace(directory: Path, db_name: str, workspace) -> None:
    with closing(sqlite3.connect(directory / db_name)) as db:
        db.execute(
            "INSERT INTO workspaces(id, name, name_key, root_path, created_at) VALUES (?, ?, ?, ?, ?)",
            (*workspace, workspace[1].lower(), str(directory / "ws2"), "2026-12-16T00:00:01Z"),
        )
        db.commit()


def _add_task(root: Path, task) -> None:
    path = root / "beads" / WORKSPACE[0] / "issues.json"
    path.write_text(json.dumps(json.loads(path.read_text()) + [task]), encoding="utf-8")


@contextmanager
def restore_fixture(root):
    source, fixture = root / "registry", root / "fixture"
    source.mkdir(mode=0o700)
    fixture.mkdir(mode=0o700)
    _seed_source_registry(source, WORKSPACE)
    # The writable Rust spike reads the fixture's database under its write name.
    shutil.copyfile(source / "state.sqlite3", fixture / WRITABLE_DB)
    _seed_store(source, ORIGINAL_TASKS)
    _seed_store(fixture, ORIGINAL_TASKS)
    for directory, db_name in ((source, "state.sqlite3"), (fixture, WRITABLE_DB)):
        directory.chmod(0o700)
        (directory / db_name).chmod(0o600)
        beads = directory / "beads" / WORKSPACE[0]
        beads.parent.chmod(0o700)
        beads.chmod(0o700)
        for name in ("config.yaml", "issues.json"):
            (beads / name).chmod(0o600)
    _stage_bd(root, _pinned_beads_sha256())
    env = {"HOME": str(root), "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(source),
           "MCP_LAB_ROOT": str(root), "MCP_LAB_SPIKE_DIR": str(fixture)}
    rust_env = {**env, "MCP_LAB_SPIKE_WRITABLE": "1",
                "MCP_LAB_STATE_DIR": str(root / "must-stay-missing")}
    yield env, rust_env, source, fixture


def _ids(rows):
    return sorted(row["id"] for row in rows)


class BeadsRestoreOracle(unittest.TestCase):
    def test_rust_verify_canonical_and_reject_ambiguous_registry(self):
        with tempfile.TemporaryDirectory(prefix="core-spike-backup-", dir="/tmp") as tmp:
            with restore_fixture(Path(tmp)) as (_, rust_env, _, fixture), server("rust", rust_env) as (rs, _):
                backup = successful_read(rs, NAME, {"action": "create"})["structuredContent"]["id"]
                bundle = fixture / "backups" / backup
                receipt = bundle / "manifest.json"
                manifest = json.loads(receipt.read_text())
                state = bundle / "state"
                (state / WRITABLE_DB).rename(state / "state.sqlite3")
                files = manifest["files"]
                files["state.sqlite3"] = files.pop(WRITABLE_DB)
                receipt.write_text(json.dumps(manifest))
                verify = {"action": "verify", "reference": backup}
                self.assertEqual(successful_read(rs, NAME, verify)["structuredContent"], manifest)

                # Create a distinct second manifest; implicit verify must choose the newest.
                newest = successful_read(rs, NAME, {"action": "create"})["structuredContent"]["id"]
                rows = successful_read(rs, NAME, {"action": "list"})["structuredContent"]["backups"]
                self.assertEqual([row["id"] for row in rows], [newest, backup])
                latest = successful_read(rs, NAME, {"action": "verify"})["structuredContent"]
                self.assertIn(WRITABLE_DB, latest["files"])
                self.assertEqual(successful_read(rs, NAME, verify)["structuredContent"], manifest)

                # Both files match their checksums, but there must be exactly one registry.
                shutil.copy(state / "state.sqlite3", state / WRITABLE_DB)
                files[WRITABLE_DB] = files["state.sqlite3"]
                receipt.write_text(json.dumps(manifest))
                before = inventory(rust_env)
                restore = {"action": "restore", "reference": backup, "confirmed": True}
                for args in (verify, restore):
                    self.assertTrue(rs.request("tools/call", call_params(NAME, args))["isError"])
                rows = successful_read(rs, NAME, {"action": "list"})["structuredContent"]["backups"]
                self.assertEqual(_ids(rows), [newest])
                self.assertEqual(inventory(rust_env), before)

    def test_restore_reverts_beads_and_registry_on_both_cores(self):
        with tempfile.TemporaryDirectory(prefix="core-spike-beads-restore-", dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            with restore_fixture(root) as (env, rust_env, source, fixture):
                # 1. Baseline reads: one workspace, two tasks, identical on both cores.
                with server("python", env, stderr=subprocess.DEVNULL) as (py, _), \
                     server("rust", rust_env) as (rs, _):
                    base_py = successful_read(py, LIST)["structuredContent"]["result"]
                    base_rs = successful_read(rs, LIST)["structuredContent"]["result"]
                    self.assertEqual(_ids(base_py), _ids(base_rs))
                    self.assertEqual(_ids(base_py), [WORKSPACE[0]])
                    search_args = {"workspace_id": WORKSPACE[0], "query": "", "limit": 0, "brief": True}
                    self.assertEqual(_ids(successful_read(py, SEARCH, search_args)["structuredContent"]["result"]),
                                     _ids(successful_read(rs, SEARCH, search_args)["structuredContent"]["result"]))
                    self.assertEqual(_ids(base_py), [WORKSPACE[0]])
                    # 2. Freeze a backup on each core (Rust bundles registry+beads; Python registry-only).
                    rs_backup = successful_read(rs, NAME, {"action": "create"})["structuredContent"]["id"]
                    py_backup = successful_read(py, NAME, {"action": "create"})["structuredContent"]["id"]
                    self.assertTrue(rs_backup.startswith("backup-"))
                    self.assertTrue(py_backup.startswith("backup-"))
                    listed = successful_read(rs, NAME, {"action": "list"})["structuredContent"]["backups"]
                    self.assertEqual(_ids(listed), [rs_backup])
                    manifest = json.loads((fixture / "backups" / rs_backup / "manifest.json").read_text())
                    self.assertIn(WRITABLE_DB, manifest["files"])
                    for args in ({"action": "verify", "reference": rs_backup}, {"action": "verify"}):
                        self.assertEqual(successful_read(rs, NAME, args)["structuredContent"], manifest)
                # 3. Mutate the live registry and Beads store on both cores.
                _add_workspace(source, "state.sqlite3", EXTRA_WORKSPACE)
                _add_workspace(fixture, WRITABLE_DB, EXTRA_WORKSPACE)
                _add_task(source, EXTRA_TASK)
                _add_task(fixture, EXTRA_TASK)
                with server("python", env, stderr=subprocess.DEVNULL) as (py, _), \
                     server("rust", rust_env) as (rs, _):
                    self.assertEqual(_ids(successful_read(py, LIST)["structuredContent"]["result"]),
                                     [WORKSPACE[0], EXTRA_WORKSPACE[0]])
                    self.assertEqual(_ids(successful_read(rs, LIST)["structuredContent"]["result"]),
                                     [WORKSPACE[0], EXTRA_WORKSPACE[0]])
                    self.assertEqual(
                        _ids(successful_read(rs, SEARCH, {"workspace_id": WORKSPACE[0], "query": "", "limit": 0, "brief": True})["structuredContent"]["result"]),
                        ["lab-1", "lab-2", "lab-3"])
                # 4. Restore each core from its own frozen backup.
                with server("python", env, stderr=subprocess.DEVNULL) as (py, _), \
                     server("rust", rust_env) as (rs, _):
                    py_restore = successful_read(py, NAME, {"action": "restore", "reference": py_backup, "confirmed": True})["structuredContent"]
                    rs_restore = successful_read(rs, NAME, {"action": "restore", "reference": rs_backup, "confirmed": True})["structuredContent"]
                    self.assertEqual(py_restore["id"], py_backup)
                    self.assertEqual(rs_restore["id"], rs_backup)
                    # 5. Post-restore: registry reverts to the original single workspace on both cores.
                    self.assertEqual(_ids(successful_read(py, LIST)["structuredContent"]["result"]), [WORKSPACE[0]])
                    self.assertEqual(_ids(successful_read(rs, LIST)["structuredContent"]["result"]), [WORKSPACE[0]])
                    # 6. The Rust restore reverts the Beads store to the original tasks.
                    # Python's registry restore keeps live external Beads stores by
                    # design (backup.py restore_backup), so its beads are not rolled back.
                    search_args = {"workspace_id": WORKSPACE[0], "query": "", "limit": 0, "brief": True}
                    self.assertEqual(_ids(successful_read(rs, SEARCH, search_args)["structuredContent"]["result"]), ["lab-1", "lab-2"])
            self.assertFalse(Path(rust_env["MCP_LAB_STATE_DIR"]).exists())


if __name__ == "__main__":
    unittest.main()
