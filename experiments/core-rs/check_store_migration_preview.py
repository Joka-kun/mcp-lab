"""Compare a closed migration preview fixture with canonical Python stdio."""
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from catalog_parity import PROFILES, stdio
from check import CORE, HERE, RUST, call_params, inventory
from mcp_lab.state import register_workspace

NAME = "workspace_store_migration_preview"
ERROR = f"Error executing tool {NAME}"
TEST_RUST = Path(os.environ.get("MCP_LAB_SPIKE_MIGRATION_TEST_BINARY", RUST))


@contextmanager
def prepared():
    with tempfile.TemporaryDirectory(prefix="core-spike-migration-preview-", dir="/tmp") as tmp:
        root = Path(tmp).resolve()
        state, source = root / "state", root / "Ёж 🌿"
        state.mkdir(mode=0o700)
        source.mkdir(mode=0o700)
        (source / ".beads/embeddeddolt").mkdir(parents=True)
        (source / ".beads/config.yaml").write_text("synthetic: true\n", encoding="utf-8")
        (source / ".beads/embeddeddolt/a").write_bytes(b"closed Beads fixture\n")
        (source / "openspec/specs").mkdir(parents=True)
        (source / "openspec/specs/Ёж.md").write_text("Синтетические данные\n", encoding="utf-8")
        (source / "openspec/specs/a.md").write_bytes(b"test\n")
        env = {"HOME": str(root), "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(state),
               "PYTHONPATH": str(HERE.parents[1] / "src")}
        with patch.dict(os.environ, env, clear=True):
            workspace = register_workspace('Ёж "🌿"', source)
        rust_env = env | {
            "MCP_LAB_SPIKE_DIR": str(root), "MCP_LAB_SPIKE_WRITABLE": "1",
            "MCP_LAB_STATE_DIR": str(root / "unused"),
        }
        with closing(sqlite3.connect(state / "state.sqlite3")) as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        snapshot = root / "workspace-fixture-write.sqlite3"
        shutil.copyfile(state / "state.sqlite3", snapshot)
        snapshot.chmod(0o600)
        with closing(sqlite3.connect(snapshot)) as db:
            db.execute("PRAGMA journal_mode=DELETE")
        yield env, rust_env, source, state, workspace.id


@contextmanager
def session_for(command, env):
    with stdio(command, env, 12, shutdown_seconds=3) as (session, _):
        session.initialize("migration preview fixture")
        session.send("notifications/initialized", {})
        yield session


def call(session, workspace_id):
    return session.request("tools/call", call_params(NAME, {"workspace_id": workspace_id}))


def refused(text=ERROR):
    return {"isError": True, "content": [{"type": "text", "text": text}]}


class MigrationPreview(unittest.TestCase):
    def test_exact_descriptor_result_signature_and_profile_denial(self):
        with prepared() as (py_env, rust_env, source, state, workspace_id):
            for profile, flags in PROFILES.items():
                with session_for([*CORE, *flags], py_env) as python:
                    expected_tool = python.list_tools()[NAME]
                    expected = call(python, workspace_id)
                before = inventory(rust_env)
                with session_for([TEST_RUST, *flags], rust_env) as rust:
                    self.assertEqual(rust.list_tools()[NAME], expected_tool)
                    self.assertEqual(call(rust, workspace_id), expected)
                self.assertEqual(inventory(rust_env), before)
                if profile == "full":
                    result = expected["structuredContent"]
                    self.assertEqual(result["path"], str(source))
                    self.assertEqual(result["state_dir"], str(state))
                    self.assertEqual(result["status"], "previewed")
                    self.assertEqual([entry["kind"] for entry in result["kinds"]], ["beads", "specs"])
                    self.assertTrue(result["kinds"][1]["tracked"])
                    self.assertRegex(result["preview_sha256"], r"^[0-9a-f]{64}$")
                else:
                    self.assertEqual(expected, refused(f"{ERROR}: this connection does not authorize the requested operation"))
            with session_for([TEST_RUST], {k: v for k, v in rust_env.items() if k != "MCP_LAB_SPIKE_WRITABLE"}) as rust:
                self.assertTrue(call(rust, workspace_id)["isError"])
            self.assertFalse(Path(rust_env["MCP_LAB_STATE_DIR"]).exists())

    def test_active_work_and_private_binding_match_python(self):
        for kind in ("active", "binding"):
            with self.subTest(kind=kind), prepared() as (py_env, rust_env, _, state, workspace_id):
                root = Path(rust_env["MCP_LAB_SPIKE_DIR"])
                for database in (state / "state.sqlite3", root / "workspace-fixture-write.sqlite3"):
                    with closing(sqlite3.connect(database)) as conn:
                        if kind == "active":
                            conn.execute(
                                "INSERT INTO workflow_runs(id, status, payload) VALUES (?, 'queued', ?)",
                                ("synthetic", json.dumps({"workspace_id": workspace_id})),
                            )
                        else:
                            conn.execute("INSERT INTO workspace_bindings(workspace_id, private_specs) VALUES(?, 1)",
                                         [workspace_id])
                        conn.commit()
                with session_for(CORE, py_env) as python:
                    expected = call(python, workspace_id)
                before = inventory(rust_env)
                with session_for([TEST_RUST], rust_env) as rust:
                    self.assertEqual(call(rust, workspace_id), expected)
                self.assertTrue(expected["isError"])
                self.assertEqual(inventory(rust_env), before)

    def test_registered_workspace_cannot_escape_private_fixture(self):
        for shape in ("outside", "intermediate-link"):
            with self.subTest(shape=shape), prepared() as (_, env, source, _, workspace_id), tempfile.TemporaryDirectory(
                prefix="core-spike-outside-", dir="/tmp"
            ) as external:
                outside = Path(external)
                marker = outside / "openspec" / "spec.md"
                marker.parent.mkdir()
                marker.write_text("synthetic outside data", encoding="utf-8")
                root = Path(env["MCP_LAB_SPIKE_DIR"])
                if shape == "outside":
                    escaped = outside
                else:
                    alias = root / "alias"
                    alias.symlink_to(outside.parent, target_is_directory=True)
                    escaped = alias / outside.name
                database = root / "workspace-fixture-write.sqlite3"
                with closing(sqlite3.connect(database)) as conn:
                    conn.execute(
                        "UPDATE workspaces SET root_path=? WHERE id=?",
                        (str(escaped), workspace_id),
                    )
                    conn.commit()
                before = inventory(env)
                with session_for([TEST_RUST], env) as rust:
                    result = call(rust, workspace_id)
                    self.assertTrue(result["isError"])
                    self.assertNotIn("structuredContent", result)
                self.assertEqual(inventory(env), before)
                self.assertEqual(marker.read_text(encoding="utf-8"), "synthetic outside data")

    def test_unsafe_fixture_shapes_fail_closed_without_state_changes(self):
        for shape in ("linked-file", "linked-directory", "too-large", "overlap"):
            with self.subTest(shape=shape), prepared() as (_, env, source, state, workspace_id):
                spec = source / "openspec/specs/a.md"
                if shape == "linked-file":
                    # Both names refer to test bytes under the same owned fixture.
                    (source / "openspec/specs/b.md").hardlink_to(spec)
                elif shape == "linked-directory":
                    (source / "openspec/alias").symlink_to(source / "openspec/specs", target_is_directory=True)
                elif shape == "too-large":
                    with spec.open("wb") as output:
                        output.truncate(8 * 1024 * 1024 + 1)
                else:
                    overlap = state / "nested-workspace"
                    overlap.mkdir()
                    database = Path(env["MCP_LAB_SPIKE_DIR"]) / "workspace-fixture-write.sqlite3"
                    with closing(sqlite3.connect(database)) as conn:
                        conn.execute("UPDATE workspaces SET root_path=? WHERE id=?", (str(overlap), workspace_id))
                        conn.commit()
                before = inventory(env)
                with session_for([TEST_RUST], env) as rust:
                    result = call(rust, workspace_id)
                    self.assertTrue(result["isError"])
                    self.assertNotIn("structuredContent", result)
                self.assertEqual(inventory(env), before)


if __name__ == "__main__":
    unittest.main()
