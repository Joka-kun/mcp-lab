"""Prove the operator CLI → MCP registry lifecycle without adding a registration tool."""

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from uuid import UUID

from catalog_parity import PORTED_TOOLS, PROFILES
from check import CORE, RUST, SNAPSHOT, call_params, server
from check_project_catalog import ATTACH, WRITABLE, attachment, call, error, repo_at, rows
from check_workspace_rename import RENAME, database_state, observe_fixture_open

OPERATOR_NAME = "Café Straße"
FINAL_NAME = "Café Dev"


def add_args(name, path):
    return [*CORE[:-2], "workspace", "add", name, path]


def wait_for_registry_open(processes, database):
    """Prove both CLI calls reached the database while a write was blocked."""
    waiting = {process.pid for process in processes}
    deadline = time.monotonic() + 4
    while waiting and time.monotonic() < deadline:
        for pid in list(waiting):
            for fd in Path(f"/proc/{pid}/fd").glob("*"):
                try:
                    current = fd.readlink()
                except FileNotFoundError:
                    continue
                if current == database:
                    waiting.remove(pid)
                    break
        time.sleep(0.01)
    return waiting


class WorkspaceLifecycle(unittest.TestCase):
    def operator_add(self, name, path, env, *, error_text=None):
        proc = subprocess.run(add_args(name, path), env=env, capture_output=True, text=True, timeout=12)
        if error_text is not None:
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(error_text, proc.stderr)
            return None
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def verify_operator(self, env, database, checkout, alias, plain):
        with observe_fixture_open(checkout) as opened_git, observe_fixture_open(plain) as opened_plain:
            metadata_only = self.operator_add("Metadata only", plain, env)
            self.assertEqual(metadata_only["path"], str(plain))
            self.assertFalse((plain / ".git").exists())
            with closing(sqlite3.connect(database)) as blocker, ExitStack() as children:
                blocker.execute("BEGIN IMMEDIATE")
                processes = []
                try:
                    for _ in range(2):
                        processes.append(children.enter_context(subprocess.Popen(
                            add_args(OPERATOR_NAME, checkout), env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True,
                        )))
                    self.assertFalse(wait_for_registry_open(processes, database))
                finally:
                    blocker.rollback()
                results = []
                for process in processes:
                    try:
                        stdout, stderr = process.communicate(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=2)
                        raise
                    self.assertEqual(process.returncode, 0, stderr)
                    results.append(json.loads(stdout))
            self.assertEqual(*results)
            registered = results[0]
            self.assertEqual(UUID(registered["id"]).version, 4)
            self.assertEqual((registered["name"], registered["path"]), (OPERATOR_NAME, str(checkout)))
            before = database.read_bytes()
            # This is local operator behavior, not an MCP approval to follow links.
            self.assertEqual(self.operator_add("  Cafe\u0301 STRASSE  ", alias, env), registered)
            self.operator_add("Other name", checkout, env, error_text="workspace path is already registered")
            self.operator_add("CAFÉ STRASSE", checkout.parent, env, error_text="workspace name is already in use")
            self.assertEqual(database.read_bytes(), before)
            self.assertFalse(opened_git() or opened_plain(), "operator add read a checkout or its files")
            with (plain / "sentinel.txt").open("rb") as sentinel:
                self.assertEqual(sentinel.read(), b"fixture data only\n")
            self.assertTrue(opened_plain(), "positive control: watch a file deliberately opened by the test")
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (10,))
        state = database_state(database)
        self.assertEqual(len(state["workspaces"]), 2)
        self.assertEqual((state["projects"], state["anchors"]), ([], []))
        self.assertEqual((state["integrity"], state["foreign_keys"]), ([("ok",)], []))
        return registered

    def verify_wire(self, kind, cmd, env, database, registered, checkout, alias, foreign, plain, head):
        before = database.read_bytes()
        rename = {"workspace_id": registered["id"], "name": FINAL_NAME, "confirm_name": OPERATOR_NAME}
        for profile, flags in PROFILES.items():
            with self.subTest(engine=kind, profile=profile), server(
                kind, env, [*cmd, *flags], stderr=subprocess.DEVNULL,
            ) as (session, info):
                self.assertEqual(info["tools"], 89 if kind == "core" else len(PORTED_TOOLS))
                tools = session.list_tools()
                with observe_fixture_open(foreign) as opened_root, observe_fixture_open(foreign / ".git") as opened_git:
                    for unlisted in ("workspace_register", "workspace_add"):
                        self.assertNotIn(unlisted, tools)
                        absent = session.rpc("tools/call", call_params(unlisted, attachment(foreign, "Unlisted")))
                        self.assertTrue("error" in absent or absent.get("result", {}).get("isError") is True)
                    self.assertEqual(call(session, ATTACH, attachment(foreign, OPERATOR_NAME)), error(ATTACH))
                    self.assertFalse(opened_root() or opened_git(), "MCP opened a checkout outside the synthetic catalog")
                with observe_fixture_open(checkout / ".git") as opened:
                    self.assertEqual(call(session, ATTACH, attachment(alias, OPERATOR_NAME)), error(ATTACH))
                    self.assertFalse(opened(), "MCP followed the operator alias into Git")
                self.assertEqual(call(session, ATTACH, attachment(plain, "Metadata only")), error(ATTACH))
                if profile != "full":
                    self.assertEqual(call(session, RENAME, rename), error(RENAME))
                if profile == "read_only":
                    self.assertEqual(call(session, ATTACH, attachment(checkout, OPERATOR_NAME)), error(ATTACH))
                workspaces = rows(call(session, "workspace_list"))
                shown = next(w for w in workspaces if w["id"] == registered["id"])
                self.assertEqual(shown, registered | {"label": f"{OPERATOR_NAME} [{registered['id'][:8]}]"})
            self.assertEqual(database.read_bytes(), before)

        with server(kind, env, [*cmd, *PROFILES["project_management"]], stderr=subprocess.DEVNULL) as (session, _):
            attached = call(session, ATTACH, attachment(checkout, OPERATOR_NAME))["structuredContent"]
            self.assertEqual(UUID(attached["id"]).version, 4)
            self.assertEqual(attached["workspace_id"], registered["id"])
            self.assertEqual(call(session, RENAME, rename), error(RENAME))
            self.assertEqual(rows(call(session, "project_list")), [attached])

        expected_workspace = registered | {"name": FINAL_NAME, "label": f"{FINAL_NAME} [{registered['id'][:8]}]"}
        expected_project = attached | {"name": FINAL_NAME}
        with server(kind, env, [*cmd, *PROFILES["full"]], stderr=subprocess.DEVNULL) as (session, _):
            renamed = call(session, RENAME, rename)
            self.assertEqual(renamed["structuredContent"], expected_workspace)
            self.assertEqual(rows(call(session, "project_list")), [expected_project])

        with server(kind, env, [*cmd, *PROFILES["read_only"]], stderr=subprocess.DEVNULL) as (session, _):
            workspaces = rows(call(session, "workspace_list"))
            self.assertEqual(next(w for w in workspaces if w["id"] == registered["id"]), expected_workspace)
            self.assertEqual(rows(call(session, "project_list")), [expected_project])
        state = database_state(database)
        self.assertEqual(len(state["workspaces"]), 2)
        self.assertEqual(state["projects"], [(attached["id"], FINAL_NAME, registered["id"], None, None)])
        self.assertEqual(state["anchors"], [(registered["id"], head)])
        self.assertEqual((state["integrity"], state["foreign_keys"]), ([("ok",)], []))
        self.assertFalse(Path(f"{database}-journal").exists())
        return renamed

    def test_operator_add_then_attachment_rename_and_restart(self):
        with tempfile.TemporaryDirectory(prefix="core-spike-lifecycle-", dir="/tmp") as tmp:
            base = Path(tmp).resolve()
            source, copy = base / "registry", base / "fixture"
            copy.mkdir(mode=0o700)
            checkout, alias, foreign, plain = (
                copy / "catalog" / "Group" / "checkout", copy / "catalog" / "alias",
                base / "outside-catalog", copy / "metadata-only",
            )
            head = repo_at(base, checkout)
            repo_at(base, foreign)
            alias.symlink_to(checkout, target_is_directory=True)
            plain.mkdir()
            (plain / "sentinel.txt").write_bytes(b"fixture data only\n")
            shared = {"HOME": str(base), "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"}
            py = shared | {"MCP_LAB_STATE_DIR": str(source), "MCP_LAB_PROJECTS_ROOT": str(copy / "catalog")}
            decoy = base / "must-not-open"
            rust = shared | {"MCP_LAB_STATE_DIR": str(decoy), "MCP_LAB_SPIKE_DIR": str(copy),
                             "MCP_LAB_SPIKE_WRITABLE": "1"}
            original = source / "state.sqlite3"
            registered = self.verify_operator(py, original, checkout, alias, plain)
            writable = copy / WRITABLE
            initial_data = original.read_bytes()
            for destination in (writable, copy / SNAPSHOT):
                shutil.copyfile(original, destination)
                destination.chmod(0o600)
            expected = self.verify_wire("core", CORE, py, original, registered, checkout, alias, foreign, plain, head)
            self.assertEqual(writable.read_bytes(), initial_data)
            python_state = original.read_bytes()
            actual = self.verify_wire("rust", [RUST], rust, writable, registered, checkout, alias, foreign, plain, head)
            self.assertEqual(actual, expected)
            self.assertEqual(original.read_bytes(), python_state)
            self.assertEqual((copy / SNAPSHOT).read_bytes(), initial_data)
            self.assertFalse(decoy.exists())


if __name__ == "__main__":
    unittest.main()
