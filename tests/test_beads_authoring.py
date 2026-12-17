from __future__ import annotations

import hashlib
import json
import multiprocessing
import os
import stat
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from mcp_lab import backup, beads
from mcp_lab.state import maintenance_lock, register_workspace


class FakeBeads:
    def __init__(self):
        self.tasks: dict[str, dict] = {}
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *args: str):
        if args and args[0] == "--actor":
            args = args[2:]
        self.calls.append(tuple(args))
        if args[0] == "show":
            task_id = args[1]
            task = self.tasks.get(task_id)
            return (0, json.dumps([task]), "") if task else (1, "", "not found")
        if args[0] == "create":
            title = args[1]
            values = dict(zip(args[2::2], args[3::2]))
            task_id = values["--id"]
            self.tasks[task_id] = {
                "id": task_id,
                "title": title,
                "description": values["--description"],
                "priority": int(values["--priority"]),
                "issue_type": values["--type"],
                "status": "open",
                "assignee": None,
                "dependencies": [],
            }
            return 0, "{}", ""
        if args[0] == "update":
            task_id = args[1]
            task = self.tasks[task_id]
            values = dict(zip(args[2::2], args[3::2]))
            if task["status"] != values["--if-status"]:
                return 13, "", "status conflict"
            if (task.get("assignee") or "") != values["--if-assignee"]:
                return 13, "", "assignee conflict"
            if "--status" in values:
                task["status"] = values["--status"]
            if "--priority" in values:
                task["priority"] = int(values["--priority"])
            if "--title" in values:
                task["title"] = values["--title"]
            if "--description" in values:
                task["description"] = values["--description"]
            if "--append-notes" in values:
                old = task.get("notes") or ""
                task["notes"] = (old + "\n" if old else "") + values["--append-notes"]
            return 0, "{}", ""
        if args[0] == "dep":
            operation = args[1]
            if operation == "list":
                rows = self.tasks[args[2]]["dependencies"]
                return 0, json.dumps([
                    {
                        "id": row["depends_on_id"], "title": self.tasks[row["depends_on_id"]]["title"],
                        "status": self.tasks[row["depends_on_id"]]["status"],
                        "issue_type": self.tasks[row["depends_on_id"]]["issue_type"],
                        "dependency_type": row["type"],
                    }
                    for row in rows
                ]), ""
            task_id, depends_on = args[2:4]
            task = self.tasks[task_id]
            if operation == "add":
                dependency_type = args[args.index("--type") + 1]
                edge = {
                    "issue_id": task_id,
                    "depends_on_id": depends_on,
                    "type": dependency_type,
                }
                if edge not in task["dependencies"]:
                    task["dependencies"].append(edge)
            elif operation == "remove":
                task["dependencies"] = [
                    row for row in task["dependencies"]
                    if row["depends_on_id"] != depends_on
                ]
            return 0, "{}", ""
        if args[0] == "list":
            return 0, json.dumps(list(self.tasks.values())), ""
        raise AssertionError(f"unexpected Beads argv: {args}")


def _ensure_external_store_in_child(workspace_id, project_root, gate, results):
    gate.wait(10)
    try:
        store = beads.ensure_workspace_store(Path(project_root), workspace_id)
        results.put(("ok", str(store)))
    except BaseException as exc:
        results.put(("error", f"{type(exc).__name__}: {exc}"))


class BeadsAuthoringTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        state_environment = patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(root / "state")}, clear=False,
        )
        state_environment.start()
        self.addCleanup(state_environment.stop)
        self.workspace = root / "workspace"
        (self.workspace / ".beads").mkdir(parents=True)
        (self.workspace / ".beads" / "config.yaml").write_text(
            "issue-prefix: demo\n", encoding="utf-8"
        )
        self.project_root = root / "mcp-lab"
        self.project_root.mkdir()
        self.workspace_id = register_workspace("Beads authoring fixture", self.workspace).id
        self.fake = FakeBeads()

        @contextmanager
        def writer(*args, **kwargs):
            yield self.fake

        self.writer_patch = patch("mcp_lab.beads._writer", writer)
        self.writer_patch.start()
        self.addCleanup(self.writer_patch.stop)

    def create(self, key="request-001", title="Implement autonomous task flow"):
        return beads.create_task(
            self.project_root,
            self.workspace_id,
            "mcp-lab-test-agent",
            title,
            "Add native task authoring for ChatGPT.",
            idempotency_key=key,
            priority=1,
            issue_type="feature",
        )

    def test_missing_project_store_resolves_to_private_workspace_state(self):
        root = Path(self.temporary.name)
        workspace = root / "workspace-without-beads"
        workspace.mkdir()
        state = root / "external-state"
        with patch.dict("os.environ", {"MCP_LAB_STATE_DIR": str(state)}):
            workspace_id = register_workspace("Example Workspace", workspace)
            store = beads.workspace_store_path(workspace_id.id)
        self.assertEqual(store, state / "beads" / workspace_id.id)
        self.assertFalse((workspace / ".beads").exists())

    def test_private_directory_clears_inherited_setgid_under_setgid_parent(self):
        # A setgid state root propagates the setgid bit to new children; the
        # Beads directory must still end up owner-only (mode 0700), not 0o2700.
        root = Path(self.temporary.name)
        parent = root / "setgid-parent"
        parent.mkdir()
        os.chmod(parent, 0o2710)
        store = parent / "beads"
        self.assertTrue(beads._assert_private_directory(store, create=True))
        self.assertEqual(stat.S_IMODE(store.stat().st_mode), 0o700)

    def test_private_directory_repairs_preexisting_setgid_mode(self):
        # An existing Beads directory left at 0o2700 by an earlier run under a
        # setgid parent is repaired to owner-only instead of failing closed.
        root = Path(self.temporary.name)
        store = root / "beads-repair"
        store.mkdir()
        os.chmod(store, 0o2700)
        self.assertTrue(beads._assert_private_directory(store))
        self.assertEqual(stat.S_IMODE(store.stat().st_mode), 0o700)

    def test_read_only_missing_external_store_does_not_create_lock_state(self):
        root = Path(self.temporary.name)
        workspace = root / "workspace-without-beads-read-only"
        workspace.mkdir()
        state = root / "read-only-state"
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}):
            workspace_id = register_workspace("Read-only Beads fixture", workspace).id
            with self.assertRaisesRegex(ValueError, "no initialized Beads store"):
                with beads._reader(self.project_root, workspace_id, None):
                    self.fail("an uninitialized Beads store must not be readable")
        self.assertFalse((state / f"beads-{workspace_id}.lock").exists())
        self.assertFalse((state / "beads").exists())
        self.assertFalse((workspace / ".beads").exists())

    def test_read_only_resolution_rejects_a_partial_external_store(self):
        root = Path(self.temporary.name)
        workspace = root / "workspace-with-partial-store"
        workspace.mkdir()
        state = root / "partial-state"
        with patch.dict("os.environ", {"MCP_LAB_STATE_DIR": str(state)}):
            workspace_id = register_workspace("Partial store fixture", workspace)
            (state / "beads").mkdir(mode=0o700)
            store = state / "beads" / workspace_id.id
            store.mkdir(mode=0o700)
            with self.assertRaisesRegex(ValueError, "initialization is still in progress"):
                beads.workspace_store_path(workspace_id.id)
        self.assertTrue(store.is_dir())
        self.assertFalse((workspace / ".beads").exists())

    def test_workspace_store_rejects_a_symlinked_local_beads_path(self):
        root = Path(self.temporary.name)
        workspace = root / "workspace-with-beads-link"
        workspace.mkdir()
        outside = root / "outside-beads"
        outside.mkdir()
        (workspace / ".beads").symlink_to(outside, target_is_directory=True)
        state = root / "symlink-state"
        with patch.dict("os.environ", {"MCP_LAB_STATE_DIR": str(state)}):
            workspace_id = register_workspace("Symlink fixture", workspace)
            with self.assertRaisesRegex(ValueError, "symbolic link"):
                beads.workspace_store_path(workspace_id.id)

    def test_local_store_rejects_competing_external_store_before_native_io(self):
        state = Path(os.environ["MCP_LAB_STATE_DIR"])
        store = state / "beads" / self.workspace_id
        (store / "embeddeddolt").mkdir(parents=True, mode=0o700)
        (store / "config.yaml").write_text("issue-prefix: original\n", encoding="utf-8")
        local = self.workspace / ".beads" / "config.yaml"
        before = (local.read_bytes(), (store / "config.yaml").read_bytes())
        with (
            patch("mcp_lab.beads.run_bounded_process") as native,
            self.assertRaisesRegex(ValueError, "both workspace-local and external"),
        ):
            beads.workspace_store_path(self.workspace_id)
        with self.assertRaisesRegex(ValueError, "both workspace-local and external"):
            beads.ensure_workspace_store(self.project_root, self.workspace_id)
        native.assert_not_called()
        self.assertEqual(before, (local.read_bytes(), (store / "config.yaml").read_bytes()))

    def test_local_store_does_not_create_external_metadata(self):
        state = Path(os.environ["MCP_LAB_STATE_DIR"])
        self.assertEqual(beads.workspace_store_path(self.workspace_id), self.workspace / ".beads")
        self.assertFalse((state / "beads").exists())

    def test_local_store_ignores_external_store_of_other_workspace(self):
        state = Path(os.environ["MCP_LAB_STATE_DIR"])
        other = Path(self.temporary.name) / "other"
        other.mkdir()
        key = register_workspace("other fixture", other).id
        (state / "beads" / key).mkdir(parents=True, mode=0o700)
        self.assertEqual(beads.workspace_store_path(self.workspace_id), self.workspace / ".beads")

    def test_local_store_rejects_unsafe_external_metadata_entry(self):
        state = Path(os.environ["MCP_LAB_STATE_DIR"])
        parent = state / "beads"
        parent.mkdir(mode=0o700)
        target = Path(self.temporary.name) / "missing"
        (parent / self.workspace_id).symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            beads.workspace_store_path(self.workspace_id)
        self.assertFalse(target.exists())

    def test_backup_runner_uses_the_resolved_external_beads_store(self):
        root = Path(self.temporary.name)
        store = root / "state" / "beads" / self.workspace_id
        (store / "embeddeddolt").mkdir(parents=True)
        (store / "config.yaml").write_text("issue-prefix: fixture\n", encoding="utf-8")
        response = {"dolt": {"backup_url": "file:///private/beads-backup"}}
        with (
            patch("mcp_lab.beads.workspace_store_path", return_value=store),
            patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")),
            patch(
                "mcp_lab.backup.run_bounded_process",
                return_value=SimpleNamespace(returncode=0, stdout=json.dumps(response), stderr=""),
            ) as process,
        ):
            command = backup._beads_runner(
                self.project_root, self.workspace_id, self.workspace, str(root),
            )
            result = command("status", "--json")
        self.assertEqual(result, response)
        self.assertEqual(process.call_args.kwargs["environment"]["BEADS_DIR"], str(store))
        self.assertEqual(process.call_args.kwargs["cwd"], self.workspace)

    def test_backup_restore_runner_initializes_external_store_before_restore(self):
        root = Path(self.temporary.name)
        store = root / "state" / "beads" / self.workspace_id
        (store / "embeddeddolt").mkdir(parents=True)
        (store / "config.yaml").write_text("issue-prefix: fixture\n", encoding="utf-8")
        with (
            patch("mcp_lab.beads.ensure_workspace_store", return_value=store) as ensure,
            patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")),
            patch(
                "mcp_lab.backup.run_bounded_process",
                return_value=SimpleNamespace(returncode=0, stdout="{}", stderr=""),
            ),
        ):
            command = backup._beads_runner(
                self.project_root, self.workspace_id, self.workspace, str(root), initialize=True,
            )
            command("restore", str(root / "backup"), "--force")
        ensure.assert_called_once_with(self.project_root, self.workspace_id)

    def test_reader_holds_shared_maintenance_and_workspace_locks_for_native_read(self):
        root = Path(self.temporary.name)
        workspace = root / "workspace-reader-barrier"
        (workspace / ".beads").mkdir(parents=True)
        (workspace / ".beads" / "config.yaml").write_text("issue-prefix: fixture\n", encoding="utf-8")
        state = root / "reader-barrier-state"
        held = []

        @contextmanager
        def barrier():
            held.append("maintenance")
            try:
                yield
            finally:
                held.remove("maintenance")

        @contextmanager
        def workspace_lock(*args, **kwargs):
            self.assertEqual(args, (workspace_id,))
            self.assertEqual(kwargs, {"exclusive": False, "create": False})
            held.append("workspace")
            try:
                yield
            finally:
                held.remove("workspace")

        def read_process(*args, **kwargs):
            self.assertEqual(held, ["maintenance", "workspace"])
            return SimpleNamespace(returncode=0, stdout="[]", stderr="")

        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}):
            workspace_id = register_workspace("Reader barrier fixture", workspace).id
            with (
                patch("mcp_lab.beads.maintenance_lock", side_effect=barrier) as maintenance,
                patch("mcp_lab.beads._workspace_store_lock", side_effect=workspace_lock) as lock,
                patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")),
                patch("mcp_lab.beads.run_bounded_process", side_effect=read_process),
            ):
                with beads._reader(self.project_root, workspace_id, None) as read:
                    self.assertEqual(read("list"), [])
                    self.assertEqual(held, ["maintenance", "workspace"])
                self.assertEqual(held, [])
        maintenance.assert_called_once_with()
        lock.assert_called_once_with(workspace_id, exclusive=False, create=False)

    def test_beads_completion_holds_backup_barrier_for_native_update(self):
        root = Path(self.temporary.name)
        state = root / "completion-barrier-state"
        run_directory = root / "completion-run"
        run_directory.mkdir()
        run_id = "a" * 32
        attempt_id = "b" * 32
        base_commit = "c" * 40
        verified_tree = "d" * 40
        expected_reason = f"MCP Lab run {run_id} base {base_commit} tree {verified_tree}"
        run = {
            "status": "verified",
            "workspace_id": self.workspace_id,
            "workspace_path": str(self.workspace),
            "base_commit": base_commit,
            "attempts": [{"id": attempt_id, "verified_tree": verified_tree}],
            "review": {"decision": "approved", "verified_tree": verified_tree},
            "beads_attempt": attempt_id,
            "beads_admission": {"root": str(self.project_root), "manifest": None},
            "beads_task": "demo-1",
            "beads_principal": "fixture-agent",
        }
        held = []
        closed = False

        @contextmanager
        def maintenance():
            held.append("maintenance")
            try:
                yield
            finally:
                held.remove("maintenance")

        @contextmanager
        def workspace_lock(*args, **kwargs):
            self.assertEqual(args, (self.workspace_id,))
            self.assertEqual(kwargs, {"exclusive": False})
            held.append("workspace")
            try:
                yield
            finally:
                held.remove("workspace")

        @contextmanager
        def locked_run(_run_id):
            yield run_directory, run

        def process(argv, **kwargs):
            self.assertEqual(held, ["maintenance", "workspace"])
            nonlocal closed
            if "update" in argv:
                closed = True
                return SimpleNamespace(returncode=0, stdout="{}", stderr="")
            task_status = "closed" if closed else "in_progress"
            notes = expected_reason if closed else ""
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps([{"id": "demo-1", "status": task_status, "notes": notes}]),
                stderr="",
            )

        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}):
            with (
                patch("mcp_lab.orchestrator._locked_run", locked_run),
                patch("mcp_lab.orchestrator._save"),
                patch(
                    "mcp_lab.beads.resolve_workspace",
                    return_value=(SimpleNamespace(name="fixture"), self.workspace),
                ),
                patch("mcp_lab.beads.workspace_store_path", return_value=self.workspace / ".beads"),
                patch("mcp_lab.beads.maintenance_lock", maintenance),
                patch("mcp_lab.beads._workspace_store_lock", workspace_lock),
                patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")),
                patch("mcp_lab.beads.run_bounded_process", side_effect=process),
            ):
                with patch("mcp_lab.openspec.check_spec_evidence", side_effect=ValueError("stale OpenSpec")):
                    with self.assertRaisesRegex(ValueError, "stale OpenSpec"):
                        beads.complete_run(run_id, require_beads_attempt=attempt_id)
                self.assertFalse(closed)
                result = beads.complete_run(run_id, require_beads_attempt=attempt_id)
                with patch("mcp_lab.openspec.check_spec_evidence", side_effect=AssertionError("already closed")):
                    beads.complete_run(run_id, require_beads_attempt=attempt_id)

        self.assertEqual(held, [])
        self.assertEqual(result["beads_outcome"]["reason"], expected_reason)

    def test_reader_rechecks_if_initialization_lock_appears_after_open(self):
        root = Path(self.temporary.name)
        workspace = root / "workspace-reader-lock-race"
        workspace.mkdir()
        state = root / "reader-lock-race-state"
        lock_calls = []

        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}):
            workspace_id = register_workspace("Reader lock race fixture", workspace).id
            store_root = state / "beads"
            store_root.mkdir(mode=0o700)
            store = store_root / workspace_id
            store.mkdir(mode=0o700)
            (store / "embeddeddolt").mkdir(mode=0o700)
            (store / "config.yaml").write_text("issue-prefix: fixture\n", encoding="utf-8")
            lock_path = state / f"beads-{workspace_id}.lock"

            @contextmanager
            def workspace_lock(*args, **kwargs):
                lock_calls.append((args, kwargs))
                if len(lock_calls) == 1:
                    lock_path.write_bytes(b"lock")
                    lock_path.chmod(0o600)
                    yield False
                else:
                    yield True

            def read_process(*args, **kwargs):
                self.assertEqual(len(lock_calls), 2)
                return SimpleNamespace(returncode=0, stdout="[]", stderr="")

            with (
                patch("mcp_lab.beads._workspace_store_lock", side_effect=workspace_lock),
                patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")),
                patch("mcp_lab.beads.run_bounded_process", side_effect=read_process),
            ):
                with beads._reader(self.project_root, workspace_id, None) as read:
                    self.assertEqual(read("list"), [])

        self.assertEqual(len(lock_calls), 2)
        self.assertEqual(lock_calls[0][1], {"exclusive": False, "create": False})
        self.assertEqual(lock_calls[1][1], {"exclusive": False, "create": False})

    def test_writer_holds_shared_maintenance_and_workspace_locks_for_native_command(self):
        self.writer_patch.stop()
        held = []

        @contextmanager
        def maintenance_barrier():
            held.append("maintenance")
            try:
                yield
            finally:
                held.remove("maintenance")

        @contextmanager
        def workspace_lock(*args, **kwargs):
            self.assertEqual(args, (self.workspace_id,))
            self.assertEqual(kwargs, {"exclusive": False})
            held.append("workspace")
            try:
                yield
            finally:
                held.remove("workspace")

        def run_process(*args, **kwargs):
            self.assertEqual(held, ["maintenance", "workspace"])
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")

        with (
            patch("mcp_lab.beads.maintenance_lock", side_effect=maintenance_barrier) as maintenance,
            patch("mcp_lab.beads._workspace_store_lock", side_effect=workspace_lock) as lock,
            patch("mcp_lab.beads.ensure_workspace_store", return_value=self.workspace / ".beads") as ensure,
            patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")),
            patch("mcp_lab.beads.run_bounded_process", side_effect=run_process) as process,
        ):
            with beads._writer(self.project_root, self.workspace_id, None) as run:
                self.assertEqual(held, ["maintenance", "workspace"])
                self.assertEqual(run("status"), (0, "{}", ""))
            self.assertEqual(held, [])

        maintenance.assert_called_once_with()
        lock.assert_called_once_with(self.workspace_id, exclusive=False)
        ensure.assert_called_once_with(self.project_root, self.workspace_id, manifest_path=None)
        process.assert_called_once()

    def test_legacy_valid_external_store_gets_readiness_marker_without_native_init(self):
        root = Path(self.temporary.name)
        workspace = root / "workspace-with-legacy-store"
        workspace.mkdir()
        state = root / "legacy-state"
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}):
            workspace_id = register_workspace("Legacy Beads fixture", workspace)
            store_root = state / "beads"
            store_root.mkdir(mode=0o700)
            store = store_root / workspace_id.id
            store.mkdir(mode=0o700)
            (store / "embeddeddolt").mkdir(mode=0o700)
            (store / "config.yaml").write_text("issue-prefix: fixture\n", encoding="utf-8")
            with (
                patch("mcp_lab.artifacts.component_install_status") as component,
                patch("mcp_lab.beads.run_bounded_process") as initialize,
            ):
                resolved = beads.ensure_workspace_store(self.project_root, workspace_id.id)
            component.assert_not_called()
            initialize.assert_not_called()
            marker = state / f"beads-{workspace_id.id}.ready"
            self.assertEqual(marker.read_bytes(), b"mcp-lab-beads-store-v1")
            self.assertEqual(marker.stat().st_mode & 0o777, 0o600)

        self.assertEqual(resolved, store)
        self.assertFalse((workspace / ".beads").exists())

    def test_interrupted_readiness_marker_is_repaired_for_valid_legacy_store(self):
        root = Path(self.temporary.name)
        workspace = root / "workspace-with-interrupted-marker"
        workspace.mkdir()
        state = root / "interrupted-marker-state"
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}):
            workspace_id = register_workspace("Interrupted marker fixture", workspace)
            store_root = state / "beads"
            store_root.mkdir(mode=0o700)
            store = store_root / workspace_id.id
            store.mkdir(mode=0o700)
            (store / "embeddeddolt").mkdir(mode=0o700)
            (store / "config.yaml").write_text("issue-prefix: fixture\n", encoding="utf-8")
            marker = state / f"beads-{workspace_id.id}.ready"
            marker.write_bytes(b"")
            marker.chmod(0o600)
            with (
                patch("mcp_lab.artifacts.component_install_status") as component,
                patch("mcp_lab.beads.run_bounded_process") as initialize,
            ):
                resolved = beads.ensure_workspace_store(self.project_root, workspace_id.id)
            component.assert_not_called()
            initialize.assert_not_called()
            self.assertEqual(marker.read_bytes(), b"mcp-lab-beads-store-v1")

        self.assertEqual(resolved, store)

    def test_first_external_provisioning_refuses_during_backup_maintenance(self):
        root = Path(self.temporary.name)
        workspace = root / "workspace-during-backup"
        workspace.mkdir()
        state = root / "backup-barrier-state"
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}):
            workspace_id = register_workspace("Backup barrier fixture", workspace).id
            entered = threading.Event()
            release = threading.Event()

            def hold_backup_barrier():
                with maintenance_lock(exclusive=True):
                    entered.set()
                    release.wait(10)

            backup_thread = threading.Thread(target=hold_backup_barrier)
            backup_thread.start()
            try:
                self.assertTrue(entered.wait(5), "backup barrier did not start")
                with patch("mcp_lab.beads.run_bounded_process") as initialize:
                    with self.assertRaisesRegex(RuntimeError, "MCP Lab state is busy with maintenance"):
                        beads.ensure_workspace_store(self.project_root, workspace_id)
                    initialize.assert_not_called()
                self.assertFalse((state / "beads" / workspace_id).exists())
                self.assertFalse((state / f"beads-{workspace_id}.lock").exists())
            finally:
                release.set()
                backup_thread.join(5)
            self.assertFalse(backup_thread.is_alive())

    def test_initialized_external_store_skips_provisioning_lock(self):
        root = Path(self.temporary.name)
        workspace = root / "workspace-with-initialized-beads"
        workspace.mkdir()
        state = root / "initialized-state"
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}):
            workspace_id = register_workspace("Initialized Beads fixture", workspace)
            beads_root = state / "beads"
            beads_root.mkdir(mode=0o700)
            store = beads_root / workspace_id.id
            store.mkdir(mode=0o700)
            (store / "embeddeddolt").mkdir(mode=0o700)
            (store / "config.yaml").write_text("issue-prefix: fixture\n", encoding="utf-8")
            marker = state / f"beads-{workspace_id.id}.ready"
            marker.write_bytes(b"mcp-lab-beads-store-v1")
            marker.chmod(0o600)
            self.assertTrue(beads._external_store_is_initialized(store, workspace_id.id))
            with patch(
                "mcp_lab.beads._workspace_store_lock",
                side_effect=AssertionError("initialized stores must not acquire the provisioning lock"),
            ):
                resolved = beads.ensure_workspace_store(self.project_root, workspace_id.id)

        self.assertEqual(resolved, store)
        self.assertFalse((workspace / ".beads").exists())

    def test_concurrent_first_writes_initialize_one_external_store(self):
        if "fork" not in multiprocessing.get_all_start_methods():
            self.skipTest("the MCP Lab runtime uses Linux process-level flock")

        root = Path(self.temporary.name)
        workspace = root / "workspace-without-beads"
        workspace.mkdir()
        state = root / "external-state"
        counter = root / "beads-init-calls"
        workers = 4
        context = multiprocessing.get_context("fork")
        gate = context.Event()
        results = context.Queue()

        def initialize(*args, environment, **kwargs):
            descriptor = os.open(counter, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
            try:
                os.write(descriptor, b"x")
            finally:
                os.close(descriptor)
            time.sleep(0.2)
            store = Path(environment["BEADS_DIR"])
            (store / "embeddeddolt").mkdir(mode=0o700, exist_ok=True)
            (store / "config.yaml").write_text("issue-prefix: fixture\n", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")

        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}):
            workspace_id = register_workspace("Concurrent Beads fixture", workspace)
            processes = [
                context.Process(
                    target=_ensure_external_store_in_child,
                    args=(workspace_id.id, str(self.project_root), gate, results),
                )
                for _ in range(workers)
            ]
            with (
                patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")),
                patch("mcp_lab.beads.run_bounded_process", side_effect=initialize),
            ):
                try:
                    for process in processes:
                        process.start()
                    gate.set()
                    responses = [results.get(timeout=15) for _ in processes]
                    for process in processes:
                        process.join(15)
                    self.assertTrue(all(process.exitcode == 0 for process in processes))
                finally:
                    gate.set()
                    for process in processes:
                        if process.is_alive():
                            process.terminate()
                        process.join()
                    results.close()
                    results.join_thread()

        expected_store = state / "beads" / workspace_id.id
        self.assertEqual(responses, [("ok", str(expected_store))] * workers)
        self.assertEqual(counter.read_bytes(), b"x")
        self.assertTrue((expected_store / "embeddeddolt").is_dir())
        self.assertTrue((expected_store / "config.yaml").is_file())
        self.assertFalse((workspace / ".beads").exists())

    def test_external_provisioning_persists_issue_prefix_when_native_init_omits_it(self):
        root = Path(self.temporary.name)
        workspace = root / "workspace-without-prefix"
        workspace.mkdir()
        state = root / "prefix-state"

        def initialize(*args, environment, **kwargs):
            store = Path(environment["BEADS_DIR"])
            (store / "embeddeddolt").mkdir(mode=0o700, exist_ok=True)
            # bd 1.3.4 leaves --prefix commented out in config.yaml.
            (store / "config.yaml").write_text(
                '# Beads Configuration File\n# issue-prefix: ""\n', encoding="utf-8"
            )
            (store / "config.yaml").chmod(0o600)
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")

        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}):
            workspace_id = register_workspace("Prefix persistence fixture", workspace)
            with (
                patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")),
                patch("mcp_lab.beads.run_bounded_process", side_effect=initialize),
            ):
                store = beads.ensure_workspace_store(self.project_root, workspace_id.id)

        expected = beads._workspace_prefix("Prefix persistence fixture")
        self.assertEqual(beads._issue_prefix(store), expected)
        config = store / "config.yaml"
        self.assertIn(f'issue-prefix: "{expected}"', config.read_text(encoding="utf-8"))
        self.assertEqual(config.lstat().st_mode & 0o777, 0o600)

    def test_external_provisioning_does_not_duplicate_existing_prefix(self):
        root = Path(self.temporary.name)
        workspace = root / "workspace-with-prefix"
        workspace.mkdir()
        state = root / "duplicate-state"

        def initialize(*args, environment, **kwargs):
            store = Path(environment["BEADS_DIR"])
            (store / "embeddeddolt").mkdir(mode=0o700, exist_ok=True)
            (store / "config.yaml").write_text("issue-prefix: fixture\n", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="{}", stderr="")

        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}):
            workspace_id = register_workspace("Duplicate prefix fixture", workspace)
            with (
                patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")),
                patch("mcp_lab.beads.run_bounded_process", side_effect=initialize),
            ):
                store = beads.ensure_workspace_store(self.project_root, workspace_id.id)

        text = (store / "config.yaml").read_text(encoding="utf-8")
        self.assertEqual(text.count("issue-prefix:"), 1)
        self.assertEqual(beads._issue_prefix(store), "fixture")

    def test_read_failure_surfaces_native_stderr(self):
        root = Path(self.temporary.name)
        workspace = root / "workspace-read-failure"
        workspace.mkdir()
        state = root / "read-failure-state"
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}):
            workspace_id = register_workspace("Read failure fixture", workspace)
            beads_root = state / "beads"
            beads_root.mkdir(mode=0o700)
            store = beads_root / workspace_id.id
            store.mkdir(mode=0o700)
            (store / "embeddeddolt").mkdir(mode=0o700)
            (store / "config.yaml").write_text("issue-prefix: fixture\n", encoding="utf-8")
            marker = state / f"beads-{workspace_id.id}.ready"
            marker.write_bytes(b"mcp-lab-beads-store-v1")
            marker.chmod(0o600)
            with (
                patch("mcp_lab.artifacts.component_install_status", return_value=Path("/usr/bin/bd")),
                patch(
                    "mcp_lab.beads.run_bounded_process",
                    return_value=SimpleNamespace(returncode=1, stdout="", stderr="permission denied"),
                ),
            ):
                with self.assertRaisesRegex(ValueError, "permission denied"):
                    beads.search_tasks(self.project_root, workspace_id.id, "x")

    def test_create_is_idempotent_and_uses_workspace_prefix(self):
        first = self.create()
        second = self.create()
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(first["task"]["id"], second["task"]["id"])
        self.assertTrue(first["task"]["id"].startswith("demo-"))
        self.assertEqual(len(self.fake.tasks), 1)

    def test_create_rejects_reuse_of_key_with_different_content(self):
        self.create()
        with self.assertRaisesRegex(beads.OwnershipError, "different Beads task"):
            self.create(title="A different task")

    def test_update_uses_native_compare_and_swap(self):
        created = self.create()
        task_id = created["task"]["id"]
        result = beads.update_task(
            self.project_root,
            self.workspace_id,
            task_id,
            "mcp-lab-test-agent",
            expected_status="open",
            expected_assignee="",
            status="in_progress",
            priority=2,
        )
        self.assertTrue(result["changed"])
        self.assertEqual(result["task"]["status"], "in_progress")
        revised = beads.update_task(
            self.project_root,
            self.workspace_id,
            task_id,
            "mcp-lab-test-agent",
            expected_status="in_progress",
            expected_assignee="",
            title="Revised task title",
            description="Revised task description.",
            expected_description_sha256=result["task"]["description_sha256"],
        )
        self.assertEqual(revised["task"]["title"], "Revised task title")
        self.assertEqual(revised["task"]["description"], "Revised task description.")
        with self.assertRaisesRegex(beads.OwnershipError, "changed"):
            beads.update_task(
                self.project_root,
                self.workspace_id,
                task_id,
                "mcp-lab-test-agent",
                expected_status="open",
                expected_assignee="",
                status="blocked",
            )

    def test_long_task_text_pages_and_notes_preserve_requirements(self):
        created = self.create()
        task_id = created["task"]["id"]
        task = self.fake.tasks[task_id]
        original = "Ж" * 1500 + "original tail"
        task["description"] = original
        view = beads._task_projection(task)
        self.assertTrue(view["description_truncated"])
        self.assertEqual(len(view["description"]), 1000)
        self.assertEqual(view["description_sha256"], hashlib.sha256(original.encode()).hexdigest())
        first = beads._task_text(task, "description", 0, 1000)
        last = beads._task_text(task, "description", first["next_offset"], 1000)
        self.assertEqual(first["content"] + last["content"], original)
        self.assertEqual(first["sha256"], last["sha256"])
        self.assertIsNone(last["next_offset"])
        args = (self.project_root, self.workspace_id, task_id, "mcp-lab-test-agent")
        guard = {"expected_status": "open", "expected_assignee": ""}
        with self.assertRaisesRegex(ValueError, "expected_description_sha256"):
            beads.update_task(*args, **guard, description=view["description"])
        with self.assertRaisesRegex(beads.OwnershipError, "description changed"):
            beads.update_task(*args, **guard, description="replacement", expected_description_sha256="a"*64)
        self.assertEqual(task["description"], original)
        result = beads.update_task(*args, **guard, append_notes="first progress",
                                   expected_notes_sha256=created["task"]["notes_sha256"])
        self.assertEqual(task["description"], original)
        self.assertEqual(result["task"]["notes"], "first progress")
        with self.assertRaisesRegex(beads.OwnershipError, "notes changed"):
            beads.update_task(*args, **guard, append_notes="first progress",
                              expected_notes_sha256=created["task"]["notes_sha256"])
        result = beads.update_task(*args, **guard, append_notes="second progress",
                                   expected_notes_sha256=result["task"]["notes_sha256"])
        self.assertEqual(result["task"]["notes"], "first progress\nsecond progress")
        self.assertEqual(task["description"], original)

    def test_task_text_rejects_bad_pagination(self):
        task = {"description": "abcdef"}
        for field, offset, limit in (("title",0,10), ("description",-1,10),
                                     ("description",7,10), ("description",0,3001)):
            with self.subTest(field=field, offset=offset, limit=limit), self.assertRaises(ValueError):
                beads._task_text(task, field, offset, limit)

    def test_update_cannot_close_a_task_around_verified_completion(self):
        created = self.create()
        with self.assertRaisesRegex(ValueError, "dev_complete"):
            beads.update_task(
                self.project_root,
                self.workspace_id,
                created["task"]["id"],
                "mcp-lab-test-agent",
                expected_status="open",
                expected_assignee="",
                status="closed",
            )

    def test_dependency_add_and_remove_are_retry_safe(self):
        first = self.create(key="request-001")
        second = self.create(key="request-002", title="Implement the follow-up")
        left, right = first["task"]["id"], second["task"]["id"]
        added = beads.set_dependency(
            self.project_root, self.workspace_id, left, right,
            "mcp-lab-test-agent", operation="add", dependency_type="blocks",
        )
        repeated = beads.set_dependency(
            self.project_root, self.workspace_id, left, right,
            "mcp-lab-test-agent", operation="add", dependency_type="blocks",
        )
        removed = beads.set_dependency(
            self.project_root, self.workspace_id, left, right,
            "mcp-lab-test-agent", operation="remove", dependency_type="blocks",
        )
        repeated_remove = beads.set_dependency(
            self.project_root, self.workspace_id, left, right,
            "mcp-lab-test-agent", operation="remove", dependency_type="blocks",
        )
        self.assertTrue(added["changed"])
        self.assertFalse(repeated["changed"])
        self.assertTrue(removed["changed"])
        self.assertFalse(repeated_remove["changed"])

    def test_dependency_preserves_non_blocks_type_on_retry_and_removal(self):
        first = self.create(key="request-001")
        second = self.create(key="request-002", title="Implement the follow-up")
        left, right = first["task"]["id"], second["task"]["id"]
        added = beads.set_dependency(
            self.project_root, self.workspace_id, left, right,
            "mcp-lab-test-agent", operation="add", dependency_type="related",
        )
        repeated = beads.set_dependency(
            self.project_root, self.workspace_id, left, right,
            "mcp-lab-test-agent", operation="add", dependency_type="related",
        )
        self.assertTrue(added["changed"])
        self.assertFalse(repeated["changed"])
        self.assertEqual(self.fake.tasks[left]["dependencies"][0]["type"], "related")

        wrong = beads.set_dependency(
            self.project_root, self.workspace_id, left, right,
            "mcp-lab-test-agent", operation="remove", dependency_type="blocks",
        )
        self.assertFalse(wrong["changed"])
        self.assertEqual(len(self.fake.tasks[left]["dependencies"]), 1)

    def test_explicit_and_native_dependency_lists_must_agree(self):
        def read(row):
            return beads._dependency_rows(lambda *args: (0, json.dumps([row]), ""), "source")

        edge = {"issue_id": "source", "depends_on_id": "target", "type": "related"}
        self.assertEqual(read(edge), [("target", "related")])
        with self.assertRaisesRegex(beads.OwnershipError, "different task"):
            read({**edge, "issue_id": "target"})
        with self.assertRaisesRegex(beads.OwnershipError, "conflicting"):
            read({**edge, "id": "another", "dependency_type": "related"})

    def test_dependency_list_aliases_must_agree(self):
        edge = {"id": "target", "dependency_type": "blocks"}
        for receipt in (
            {"dependencies": [edge]},
            {"items": [edge]},
            {"dependencies": [edge], "items": [edge]},
        ):
            self.assertEqual(
                beads._dependency_rows(lambda *args: (0, json.dumps(receipt), ""), "source"),
                [("target", "blocks")],
            )
        with self.assertRaises(beads.OwnershipError):
            beads._dependency_rows(
                lambda *args: (0, json.dumps({"dependencies": [], "items": [edge]}), ""),
                "source",
            )

    def test_dependency_rejects_missing_native_edge_identity_or_type(self):
        for row in ({"title": "target", "dependency_type": "blocks"},
                    {"id": "target", "title": "target"}):
            with self.subTest(row=row):
                with self.assertRaisesRegex(beads.OwnershipError, "ambiguous"):
                    beads._dependency_rows(lambda *args, row=row: (0, json.dumps([row]), ""), "source")

    def test_search_is_bounded_and_matches_title_or_description(self):
        self.create()
        calls = []
        with patch("mcp_lab.beads._reader") as reader:
            class Context:
                def __enter__(self):
                    def read(*args):
                        calls.append(args)
                        return list(self_outer.fake.tasks.values())
                    return read
                def __exit__(self, *args):
                    return False
            self_outer = self
            reader.return_value = Context()
            results = beads.search_tasks(
                self.project_root, self.workspace_id, "autonomous", limit=10,
            )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], next(iter(self.fake.tasks)))
        self.assertEqual(calls, [
            ("search", "--query", "autonomous", "--status", "all", "--json", "--limit", "10"),
            ("list", "--all", "--desc-contains", "autonomous", "--json", "--flat", "--limit", "10"),
        ])




class BeadsCloseTaskTests(unittest.TestCase):
    """close_task validates its inputs before it touches the store."""

    def test_close_task_rejects_invalid_inputs(self):
        valid = "mcplab-0000000000000000"
        with self.assertRaisesRegex(ValueError, "valid Beads task ID"):
            beads.close_task(Path("/tmp/x"), "ws", "-invalid", "principal",
                             reason="done", expected_status="open", expected_assignee="")
        with self.assertRaisesRegex(ValueError, "principal is required"):
            beads.close_task(Path("/tmp/x"), "ws", valid, "",
                             reason="done", expected_status="open", expected_assignee="")
        with self.assertRaisesRegex(ValueError, "expected_status is invalid"):
            beads.close_task(Path("/tmp/x"), "ws", valid, "principal",
                             reason="done", expected_status="bogus", expected_assignee="")
        with self.assertRaisesRegex(ValueError, "expected_assignee must be a string"):
            beads.close_task(Path("/tmp/x"), "ws", valid, "principal",
                             reason="done", expected_status="open", expected_assignee="x" * 97)
if __name__ == "__main__":
    unittest.main()
