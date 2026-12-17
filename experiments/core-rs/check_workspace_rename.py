"""Differential workspace rename through real MCP stdio on private registry fixtures."""

import ctypes
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from catalog_parity import PORTED_TOOLS, PROFILES
from check import CORE, RUST, SCHEMA_VERSION, SNAPSHOT, call_params, server
from check_project_catalog import WRITABLE, call, error, rows
from mcp_lab.state import register_workspace

RENAME = "workspace_rename"
NAMES = {"matching": "Build Café", "different": "Alternate Label", "collision": "Straße"}


@contextmanager
def fixture():
    with tempfile.TemporaryDirectory(prefix="core-spike-rename-", dir="/tmp") as tmp:
        base = Path(tmp).resolve()
        source, copy = base / "registry", base / "fixture"
        copy.mkdir(mode=0o700)
        workspaces = {}
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(source)}):
            for key, name in NAMES.items():
                path = copy / key
                path.mkdir()
                workspaces[key] = register_workspace(name, path)
                path.rmdir()  # A registered but unavailable checkout can be renamed.
        original = source / "state.sqlite3"
        with closing(sqlite3.connect(original)) as db:
            if db.execute("PRAGMA user_version").fetchone() != (SCHEMA_VERSION,):
                raise AssertionError(f"not a real SQLite v{SCHEMA_VERSION} fixture")
            db.executemany("INSERT INTO projects(id, name, workspace_id, repository) VALUES (?, ?, ?, ?)", [
                ("matching-project", NAMES["matching"], workspaces["matching"].id, None),
                ("different-project", NAMES["different"].upper(), workspaces["different"].id, None),
                ("remote-project", "DÉJÀ VU", None, "fixture/synthetic"),
            ])
            db.executemany("INSERT INTO workspace_bindings(workspace_id, git_anchor) VALUES (?, ?)", [
                (workspaces["matching"].id, "a" * 40),
                (workspaces["different"].id, "b" * 64),
            ])
            # Abort after the matching project was already updated, not before.
            db.execute("""
                CREATE TRIGGER reject_fixture_rename BEFORE UPDATE OF name ON workspaces
                WHEN NEW.name = 'Injected fail' AND EXISTS (
                    SELECT 1 FROM projects WHERE workspace_id = OLD.id AND name = NEW.name
                )
                BEGIN SELECT RAISE(ABORT, 'fixture rename rollback'); END
            """)
            db.commit()
        for filename in (SNAPSHOT, WRITABLE):
            path = copy / filename
            shutil.copyfile(original, path)
            path.chmod(0o600)
        shared = {"HOME": str(base), "PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"}
        py = shared | {"MCP_LAB_STATE_DIR": str(source)}
        rust = shared | {"MCP_LAB_STATE_DIR": str(base / "must-not-open"), "MCP_LAB_SPIKE_DIR": str(copy),
                         "MCP_LAB_SPIKE_WRITABLE": "1"}
        yield copy, original, py, rust, workspaces


def database_state(path):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        return {
            "workspaces": db.execute("SELECT id, name, name_key, root_path, created_at FROM workspaces ORDER BY id").fetchall(),
            "projects": db.execute("SELECT id, name, workspace_id, repository, remote FROM projects ORDER BY id").fetchall(),
            "anchors": db.execute("SELECT workspace_id, git_anchor FROM workspace_bindings ORDER BY workspace_id").fetchall(),
            "integrity": db.execute("PRAGMA integrity_check").fetchall(),
            "foreign_keys": db.execute("PRAGMA foreign_key_check").fetchall(),
        }


@contextmanager
def observe_fixture_open(path):
    """Linux inotify: independent proof the permission gate runs before fixture I/O."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if fd < 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))
    try:
        if libc.inotify_add_watch(fd, os.fsencode(path), 0x20) < 0:  # IN_OPEN
            errno = ctypes.get_errno()
            raise OSError(errno, os.strerror(errno))

        def opened():
            seen = False
            while True:
                try:
                    seen = bool(os.read(fd, 8192)) or seen
                except BlockingIOError:
                    return seen

        yield opened
    finally:
        os.close(fd)


class WorkspaceRename(unittest.TestCase):
    def exercise(self, command, kind, env, database, workspaces, profile):
        transcript = []
        before = database_state(database)
        original_bytes = database.read_bytes()
        with server(kind, env, command, stderr=subprocess.DEVNULL) as (session, info):
            self.assertEqual(info["tools"], 89 if kind == "core" else len(PORTED_TOOLS))

            def record(tool, args=None, *, failed=False):
                result = call(session, tool, args)
                if failed:
                    self.assertEqual(result, error(tool))
                else:
                    self.assertFalse(result["isError"], (tool, args, result))
                transcript.append((tool, result))
                return result

            def rename(key, name, confirmed, *, failed=False, stable=False):
                old = database.read_bytes() if failed or stable else None
                args = {"workspace_id": workspaces[key].id, "name": name, "confirm_name": confirmed}
                result = record(RENAME, args, failed=failed)
                if old is not None:
                    self.assertEqual(database.read_bytes(), old)
                return result

            initial_workspaces = rows(record("workspace_list"))
            initial_projects = rows(record("project_list"))
            old_name = NAMES["matching"]
            if profile != "full":
                rename("matching", "Not allowed", old_name, failed=True)
                self.assertEqual(rows(record("workspace_list")), initial_workspaces)
                self.assertEqual(rows(record("project_list")), initial_projects)
                self.assertEqual(database_state(database), before)
                self.assertEqual(database.read_bytes(), original_bytes)
                return transcript

            self.assertEqual(
                rename("matching", " Build Cafe\u0301 ", "stale nonempty confirmation", stable=True)["structuredContent"]["name"],
                old_name,
            )
            rename("matching", old_name, "", failed=True)
            rename("matching", "Changed", "BUILD CAFÉ", failed=True)
            rename("matching", "Changed", old_name + " ", failed=True)
            rename("matching", "STRASSE", old_name, failed=True)
            rename("matching", "de\u0301ja\u0300 vu", old_name, failed=True)
            rename("matching", "Injected fail", old_name, failed=True)
            rename("matching", "Invalid\u0000name", old_name, failed=True)
            rename("matching", "x" * 81, old_name, failed=True)
            record(RENAME, {"workspace_id": "missing", "name": "Changed", "confirm_name": old_name}, failed=True)
            self.assertEqual(database_state(database), before)
            self.assertEqual(database.read_bytes(), original_bytes)

            # A real malformed-call difference: the Python SDK includes the
            # Pydantic diagnostics, while the Rust fixture never echoes input.
            for args in (
                {"workspace_id": workspaces["matching"].id, "name": "Changed"},
                {"workspace_id": workspaces["matching"].id, "name": "Changed", "confirm_name": 123},
            ):
                answer = call(session, RENAME, args)
                if kind == "core":
                    self.assertTrue(answer["isError"])
                    self.assertIn("validation error", answer["content"][0]["text"].lower())
                else:
                    self.assertEqual(answer, error(RENAME))
                self.assertEqual(database.read_bytes(), original_bytes)

            expected_names = {"matching": "Café delta", "different": "déjà vu", "collision": NAMES["collision"]}
            for key, requested in (("matching", "  Cafe\u0301 delta  "), ("different", "de\u0301ja\u0300 vu")):
                changed = rename(key, requested, NAMES[key])["structuredContent"]
                original = next(row for row in initial_workspaces if row["id"] == workspaces[key].id)
                expected = expected_names[key]
                self.assertEqual(changed, original | {"name": expected, "label": f"{expected} [{original['id'][:8]}]"})
            # The second workspace was attached under a label which differs in
            # case only. Rename changes its workspace but not that project label.
            labels = {p["id"]: p["name"] for p in rows(record("project_list"))}
            self.assertEqual(labels, {
                "matching-project": "Café delta", "different-project": "ALTERNATE LABEL", "remote-project": "DÉJÀ VU",
            })
            current_workspaces = record("workspace_list")
            current_projects = record("project_list")
            self.assertEqual({row["id"]: row["name"] for row in rows(current_workspaces)},
                             {workspaces[k].id: value for k, value in expected_names.items()})
            durable = database_state(database)
            expected_db = before | {
                "workspaces": [(identifier, expected_names[key], expected_names[key].casefold(), path, created)
                               for identifier, old, _, path, created in before["workspaces"]
                               for key in workspaces if workspaces[key].id == identifier],
                "projects": [(identifier, labels[identifier], workspace, repository, remote)
                             for identifier, _, workspace, repository, remote in before["projects"]],
            }
            self.assertEqual(durable, expected_db)
            self.assertEqual(durable["integrity"], [("ok",)])
            self.assertEqual(durable["foreign_keys"], [])
            self.assertFalse(Path(f"{database}-journal").exists())

        with server(kind, env, command, stderr=subprocess.DEVNULL) as (session, _):
            reloaded = [("workspace_list", call(session, "workspace_list")), ("project_list", call(session, "project_list"))]
            self.assertEqual(reloaded, [("workspace_list", current_workspaces), ("project_list", current_projects)])
            transcript.extend(reloaded)
        return transcript

    def test_real_stdio_three_profiles_transaction_and_restart(self):
        for profile, flags in PROFILES.items():
            with self.subTest(profile=profile), fixture() as data:
                copy, original, py, rust, workspaces = data
                immutable = (copy / SNAPSHOT).read_bytes()
                writable = copy / WRITABLE
                before_rust = writable.read_bytes()
                expected = self.exercise([*CORE, *flags], "core", py, original, workspaces, profile)
                self.assertEqual(writable.read_bytes(), before_rust)
                after_python = original.read_bytes()
                actual = self.exercise([RUST, *flags], "rust", rust, writable, workspaces, profile)
                self.assertEqual(actual, expected)
                self.assertEqual(original.read_bytes(), after_python)
                self.assertEqual((copy / SNAPSHOT).read_bytes(), immutable)
                self.assertFalse(Path(rust["MCP_LAB_STATE_DIR"]).exists())

    def test_rust_permission_ceiling_before_argument_validation_or_io(self):
        with fixture() as data:
            copy, _, _, rust, workspaces = data
            args = {"workspace_id": workspaces["matching"].id, "name": "Changed", "confirm_name": NAMES["matching"]}
            original = (copy / WRITABLE).read_bytes()
            snapshot = (copy / SNAPSHOT).read_bytes()
            no_opt_in = {k: v for k, v in rust.items() if k != "MCP_LAB_SPIKE_WRITABLE"}
            for flags, env in (
                (PROFILES["read_only"], rust), (PROFILES["project_management"], rust), ((), no_opt_in),
            ):
                with self.subTest(flags=flags), observe_fixture_open(copy) as opened:
                    with server("rust", env, [RUST, *flags]) as (session, _):
                        self.assertEqual(call(session, RENAME, args), error(RENAME))
                        self.assertEqual(call(session, RENAME, args | {"unexpected": True}), error(RENAME))
                        self.assertFalse(opened(), "a forbidden caller opened the fixture")
                        self.assertFalse(call(session, "workspace_list")["isError"])
                        self.assertTrue(opened(), "positive control: inotify must observe a real fixture read")
            self.assertEqual((copy / WRITABLE).read_bytes(), original)
            self.assertEqual((copy / SNAPSHOT).read_bytes(), snapshot)
            with server("rust", rust, [RUST]) as (session, _):
                reply = session.rpc("tools/call", call_params(RENAME, args | {"unexpected": True}))
                self.assertEqual(reply["error"]["code"], -32602)
            self.assertEqual((copy / WRITABLE).read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
