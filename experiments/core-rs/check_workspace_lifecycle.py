"""Prove the operator CLI → MCP registry lifecycle without adding a registration tool."""

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID
from unittest.mock import patch

from mcp_lab.state import list_workspaces

from catalog_parity import PORTED_TOOLS, PROFILES
from check import CORE, RUST, SCHEMA_VERSION, SNAPSHOT, call_params, server
from check_project_catalog import ATTACH, WRITABLE, attachment, call, error, repo_at, rows
from check_workspace_rename import RENAME, database_state, observe_fixture_open

OPERATOR_NAME = "Café Straße"
FINAL_NAME = "Café Dev"


PY_OPERATOR = [*CORE[:-2], "workspace", "add"]
RS_OPERATOR = [RUST, "workspace", "add"]
FIXTURE_GATE = "workspace add requires MCP_LAB_SPIKE_DIR and MCP_LAB_SPIKE_WRITABLE=1"
WRITE_GATE = "workspace add requires a pre-created owner-only writable registry fixture"
SCOPE = "workspace path must stay below the private fixture root"


@contextmanager
def blank_fixture():
    with tempfile.TemporaryDirectory(prefix="core-spike-lifecycle-", dir="/tmp") as tmp:
        base = Path(tmp).resolve()
        source, copy = base / "registry", base / "fixture"
        copy.mkdir(mode=0o700)
        shared = {"HOME": str(base), "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"}
        py = shared | {"MCP_LAB_STATE_DIR": str(source), "MCP_LAB_PROJECTS_ROOT": str(copy / "catalog")}
        rust = shared | {"MCP_LAB_STATE_DIR": str(base / "must-not-open"), "MCP_LAB_SPIKE_DIR": str(copy),
                         "MCP_LAB_SPIKE_WRITABLE": "1", "MCP_LAB_ROOT": str(base / "must-not-use-root")}
        with patch.dict(os.environ, py, clear=True):
            assert list_workspaces() == []  # Synthetic setup only; the Rust command cannot bootstrap it.
        original = source / "state.sqlite3"
        writable, snapshot = copy / WRITABLE, copy / SNAPSHOT
        blank = original.read_bytes()
        for destination in (writable, snapshot):
            destination.write_bytes(blank)
            destination.chmod(0o600)
        yield base, copy, original, writable, snapshot, py, rust
        assert not (base / "must-not-open").exists() and not (base / "must-not-use-root").exists()


def cli(command, env, *args):
    return subprocess.run([*command, *args], env=env, capture_output=True, text=True, timeout=12)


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
    def operator_add(self, command, name, path, env, *, error_text=None):
        proc = cli(command, env, name, path)
        if error_text is not None:
            self.assertEqual(proc.returncode, 1, (proc.stdout, proc.stderr))
            self.assertEqual(proc.stdout, "")
            self.assertEqual(proc.stderr, f"mcp-lab: {error_text}\n")
            return None
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        value = json.loads(proc.stdout)
        self.assertEqual(set(value), {"created_at", "id", "name", "path"})
        self.assertEqual(proc.stdout, json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
        return value

    def race_adds(self, command, env, database, requests):
        with closing(sqlite3.connect(database)) as blocker, ExitStack() as children:
            blocker.execute("BEGIN IMMEDIATE")
            processes = []
            try:
                for args in requests:
                    processes.append(children.enter_context(subprocess.Popen(
                        [*command, *args], env=env, stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE, text=True,
                    )))
                self.assertFalse(wait_for_registry_open(processes, database))
            finally:
                blocker.rollback()
            replies = []
            for process in processes:
                try:
                    stdout, stderr = process.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
                    raise
                replies.append((process.returncode, stdout, stderr))
            return replies

    def verify_operator(self, command, env, database, checkout, aliases, plain):
        with (observe_fixture_open(checkout) as opened_git,
              observe_fixture_open(checkout / ".git") as opened_gitdir,
              observe_fixture_open(plain) as opened_plain):
            metadata_only = self.operator_add(command, "Metadata only", plain, env)
            self.assertEqual(metadata_only["path"], str(plain))
            self.assertFalse((plain / ".git").exists())
            start = datetime.now(timezone.utc).replace(microsecond=0)
            results = []
            for returncode, stdout, stderr in self.race_adds(
                command, env, database, [(OPERATOR_NAME, checkout)] * 2,
            ):
                self.assertEqual(returncode, 0, stderr)
                self.assertEqual(stderr, "")
                results.append(json.loads(stdout))
            self.assertEqual(*results)
            registered = results[0]
            self.assertEqual(UUID(registered["id"]).version, 4)
            self.assertEqual((registered["name"], registered["path"]), (OPERATOR_NAME, str(checkout)))
            stamp = datetime.fromisoformat(registered["created_at"])
            self.assertEqual(registered["created_at"], stamp.isoformat(timespec="seconds"))
            self.assertEqual(stamp.utcoffset().total_seconds(), 0)
            self.assertLessEqual(start, stamp)
            self.assertLessEqual(stamp, datetime.now(timezone.utc))
            before = database.read_bytes()
            # This is local operator behavior, not an MCP approval to follow links.
            for alias in aliases:
                self.assertEqual(self.operator_add(command, "  Cafe\u0301 STRASSE  ", alias, env), registered)
            self.operator_add(command, "Other name", checkout, env,
                              error_text="workspace path is already registered under another name")
            self.operator_add(command, "CAFÉ STRASSE", checkout.parent, env,
                              error_text="workspace name is already in use")
            self.assertEqual(database.read_bytes(), before)
            self.assertFalse(opened_git() or opened_gitdir() or opened_plain(),
                             "operator add opened a checkout or its files")
            with (plain / "sentinel.txt").open("rb") as sentinel:
                self.assertEqual(sentinel.read(), b"fixture data only\n")
            self.assertTrue(opened_plain(), "positive control: watch a file deliberately opened by the test")
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (SCHEMA_VERSION,))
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
        with blank_fixture() as (base, copy, original, writable, snapshot, py, rust):
            checkout, alias, relative, foreign, plain = (
                copy / "catalog" / "Group" / "checkout", copy / "catalog" / "alias",
                copy / "catalog" / "relative", base / "outside-catalog", copy / "metadata-only",
            )
            head = repo_at(base, checkout)
            repo_at(base, foreign)
            alias.symlink_to(checkout, target_is_directory=True)
            relative.symlink_to("Group/../alias", target_is_directory=True)
            plain.mkdir()
            (plain / "sentinel.txt").write_bytes(b"fixture data only\n")
            aliases = (alias, relative, f"{checkout}/../checkout///.")

            empty_snapshot = snapshot.read_bytes()
            python_row = self.verify_operator(PY_OPERATOR, py, original, checkout, aliases, plain)
            snapshot_python = original.read_bytes()
            rust_row = self.verify_operator(RS_OPERATOR, rust, writable, checkout, aliases, plain)
            self.assertNotEqual(python_row["id"], rust_row["id"])
            self.assertEqual(original.read_bytes(), snapshot_python)
            self.assertEqual(snapshot.read_bytes(), empty_snapshot)

            expected = self.verify_wire("core", CORE, py, original, python_row, checkout, alias, foreign, plain, head)
            after_python = original.read_bytes()
            actual = self.verify_wire("rust", [RUST], rust, writable, rust_row, checkout, alias, foreign, plain, head)
            self.assertEqual(original.read_bytes(), after_python)
            self.assertEqual(snapshot.read_bytes(), empty_snapshot)
            for record in (expected, actual):
                value = record["structuredContent"]
                # Different authoritative IDs and timestamps were checked above
                # and against every restart. Compare the same projected content.
                value.update(id="<workspace>", created_at="<created>", label="<label>")
                text = record["content"][0]["text"]
                record["content"][0]["text"] = json.dumps(value, ensure_ascii=False, indent=2)
                self.assertIn(FINAL_NAME, text)
            self.assertEqual(actual, expected)

    def test_cli_args_errors_and_explicit_fixture_gate(self):
        with blank_fixture() as (base, copy, _, writable, _, py, rust):
            target = copy / "plain"
            target.mkdir()
            regular = copy / "not-directory"
            regular.write_bytes(b"not checked as project content")
            for args in (("--help",), ("-h",), (), ("OnlyName",)):
                with self.subTest(args=args):
                    left = cli(PY_OPERATOR, py, *args)
                    right = cli(RS_OPERATOR, {}, *args)
                    self.assertEqual((right.returncode, right.stdout, right.stderr),
                                     (left.returncode, left.stdout, left.stderr))
            for args in (("x", target, "secret-extra"), ("--read-only", "x", target),
                         ("--project-management", "x", target), ("--root", "secret-extra", "x", target)):
                with observe_fixture_open(writable) as opened:
                    refused = cli(RS_OPERATOR, rust, *args)
                    self.assertEqual(refused.returncode, 2, refused)
                    self.assertEqual(refused.stdout, "")
                    self.assertNotIn("secret-extra", refused.stderr)
                    self.assertFalse(opened())
            for name, path, error_text in (
                ("Label", "relative/path", "workspace path must be absolute"),
                ("Label", "/", "filesystem root cannot be registered as a workspace"),
                ("Label", regular, "workspace path must be an existing directory"),
                ("Label", copy / "missing", "workspace path must exist and resolve safely"),
                ("", target, "workspace name must contain 1-80 characters"),
                ("x" * 81, target, "workspace name must contain 1-80 characters"),
                ("bad\x07name", target, "workspace name must not contain control characters"),
            ):
                self.operator_add(PY_OPERATOR, name, path, py, error_text=error_text)
                self.operator_add(RS_OPERATOR, name, path, rust, error_text=error_text)

            for omit in ("MCP_LAB_SPIKE_DIR", "MCP_LAB_SPIKE_WRITABLE"):
                without = {k: v for k, v in rust.items() if k != omit}
                with observe_fixture_open(writable) as opened:
                    self.operator_add(RS_OPERATOR, "Name", target, without, error_text=FIXTURE_GATE)
                    self.assertFalse(opened())
            self.operator_add(RS_OPERATOR, "Name", target, rust | {"MCP_LAB_SPIKE_WRITABLE": "0"},
                              error_text=FIXTURE_GATE)

            escaped = base / "outside"
            escaped.mkdir()
            redirect = copy / "absolute-link"
            redirect.symlink_to(escaped)
            relative = copy / "relative-link"
            relative.symlink_to("../outside")
            outside_and_back = f"{copy}/../fixture/plain"
            for path in (escaped, redirect, relative, outside_and_back, copy):
                self.operator_add(RS_OPERATOR, "Label", path, rust, error_text=SCOPE)
            cycle = copy / "cycle"
            cycle.symlink_to("cycle")
            self.operator_add(RS_OPERATOR, "Label", cycle, rust,
                              error_text="workspace path must exist and resolve safely")
            self.assertEqual(database_state(writable)["workspaces"], [])

            decimal = cli(RS_OPERATOR, rust, "-1", target)
            self.assertEqual(decimal.returncode, 0, decimal.stderr)
            self.assertEqual(json.loads(decimal.stdout)["name"], "-1")
            another = copy / "more"
            another.mkdir()
            dash = cli(RS_OPERATOR, rust, "--", "--literal", another)
            self.assertEqual(dash.returncode, 0, dash.stderr)
            self.assertEqual(json.loads(dash.stdout)["name"], "--literal")

    def test_missing_readonly_symlink_and_incompatible_snapshot_never_write(self):
        with blank_fixture() as (base, copy, original, writable, snapshot, _, rust):
            target = copy / "target"
            target.mkdir()
            # A real readonly file even for an otherwise idempotent repeat.
            row = self.operator_add(RS_OPERATOR, "Existing", target, rust)
            writable.chmod(0o400)
            registered = writable.read_bytes()
            try:
                self.operator_add(RS_OPERATOR, row["name"], target, rust, error_text=WRITE_GATE)
                self.assertEqual(writable.read_bytes(), registered)
                self.assertFalse(Path(f"{writable}-journal").exists())
            finally:
                writable.chmod(0o600)
            writable.unlink()

            before = snapshot.read_bytes()
            # The closed MCP snapshot and canonical Python name are never fallback targets.
            decoy = copy / "state.sqlite3"
            shutil.copyfile(original, decoy)
            self.operator_add(RS_OPERATOR, "Name", target, rust, error_text=WRITE_GATE)
            self.assertEqual(decoy.read_bytes(), before)
            self.assertEqual(snapshot.read_bytes(), before)
            self.assertFalse(writable.exists())
            for make in (lambda: writable.symlink_to(original), lambda: writable.hardlink_to(original)):
                make()
                with observe_fixture_open(original) as opened:
                    self.operator_add(RS_OPERATOR, "Name", target, rust, error_text=WRITE_GATE)
                    self.assertFalse(opened())
                writable.unlink()
                self.assertEqual(original.read_bytes(), before)

            for pragma in ("PRAGMA user_version=9", "PRAGMA journal_mode=WAL"):
                writable.write_bytes(before)
                writable.chmod(0o600)
                with closing(sqlite3.connect(writable)) as db:
                    db.execute(pragma).fetchall()
                wrong = writable.read_bytes()
                self.operator_add(RS_OPERATOR, "Name", target, rust, error_text=WRITE_GATE)
                self.assertEqual(writable.read_bytes(), wrong)
                self.assertTrue(all(not Path(f"{writable}{suffix}").exists()
                                    for suffix in ("-wal", "-shm", "-journal")))

    def test_replaced_selected_directory_is_not_registered_after_wait(self):
        with blank_fixture() as (_, copy, _, writable, _, _, rust):
            target = copy / "selected"
            target.mkdir()
            with closing(sqlite3.connect(writable)) as blocker, ExitStack() as stack:
                blocker.execute("BEGIN IMMEDIATE")
                process = stack.enter_context(subprocess.Popen(
                    [*RS_OPERATOR, "Fixture race", target], env=rust,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                ))
                try:
                    self.assertFalse(wait_for_registry_open([process], writable))
                    target.rename(copy / "former-selection")
                    target.mkdir()
                finally:
                    blocker.rollback()
                stdout, stderr = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 1, (stdout, stderr))
                self.assertEqual(stdout, "")
                self.assertIn("workspace path changed before registration", stderr)
            self.assertEqual(database_state(writable)["workspaces"], [])
            result = self.operator_add(RS_OPERATOR, "Fixture race", target, rust)
            self.assertEqual(result["path"], str(target))

    def test_concurrent_unicode_name_collision_has_one_commit(self):
        with blank_fixture() as (_, copy, original, writable, snapshot, py, rust):
            left, right = copy / "left", copy / "right"
            left.mkdir()
            right.mkdir()
            requests = [("Café Straße", left), ("  CAFE\u0301 STRASSE  ", right)]
            immutable = snapshot.read_bytes()
            for command, env, database in ((PY_OPERATOR, py, original), (RS_OPERATOR, rust, writable)):
                replies = self.race_adds(command, env, database, requests)
                self.assertEqual(sorted(status for status, _, _ in replies), [0, 1], replies)
                winner = next(json.loads(output) for status, output, _ in replies if status == 0)
                loser = next((output, err) for status, output, err in replies if status == 1)
                self.assertEqual(loser, ("", "mcp-lab: workspace name is already in use\n"))
                self.assertIn(winner["path"], (str(left), str(right)))
                state = database_state(database)
                self.assertEqual(state["workspaces"], [
                    (winner["id"], winner["name"], "café strasse", winner["path"], winner["created_at"]),
                ])
                self.assertEqual((state["projects"], state["anchors"]), ([], []))
                self.assertEqual((state["integrity"], state["foreign_keys"]), ([("ok",)], []))
            self.assertEqual(snapshot.read_bytes(), immutable)

    def test_attachment_can_keep_a_distinct_operator_label(self):
        with blank_fixture() as (base, copy, _, writable, _, _, rust):
            checkout = copy / "catalog" / "checkout"
            head = repo_at(base, checkout)
            registered = self.operator_add(RS_OPERATOR, "Operator label", checkout, rust)
            with server("rust", rust, [RUST], stderr=subprocess.DEVNULL) as (session, _):
                attached = call(session, ATTACH, attachment(checkout, "Different project name"))
                self.assertFalse(attached["isError"], attached)
                self.assertEqual(attached["structuredContent"]["workspace_id"], registered["id"])
                workspaces = rows(call(session, "workspace_list"))
                self.assertEqual(workspaces, [registered | {"label": f"Operator label [{registered['id'][:8]}]"}])
            state = database_state(writable)
            self.assertEqual(state["anchors"], [(registered["id"], head)])
            self.assertEqual(state["projects"][0][1:3], ("Different project name", registered["id"]))


if __name__ == "__main__":
    unittest.main()
