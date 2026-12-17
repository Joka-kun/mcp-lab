from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import sys
import unittest
from contextlib import asynccontextmanager, closing
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from mcp_lab.state import _SCHEMA_VERSION, _database, _restore_intent_path, maintenance_lock
from tests import HermeticStateMixin

ROOT = Path(__file__).resolve().parents[1]
RUN_ID = "a" * 32
OTHER_ID = "b" * 32
ATTEMPT_TOKEN = "private-ownership-token"
RESTRICTED = ("--read-only", "--project-management")


class WorkflowReadOnlyTests(HermeticStateMixin, unittest.IsolatedAsyncioTestCase):
    @property
    def state(self):
        return Path(os.environ["MCP_LAB_STATE_DIR"])

    @asynccontextmanager
    async def connect(self, *flags, state=None):
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "mcp_lab.cli", "server", "run", *flags],
            env=dict(os.environ) | {
                "MCP_LAB_STATE_DIR": str(state or self.state),
                "PYTHONPATH": str(ROOT / "src"),
            },
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session

    @staticmethod
    def snapshot(root):
        files = {}
        for path in (root, *root.rglob("*")):
            info = path.lstat()
            payload = hashlib.sha256(path.read_bytes()).hexdigest() if stat.S_ISREG(info.st_mode) else None
            files[str(path.relative_to(root))] = info.st_mode, info.st_mtime_ns, payload
        return files

    def history(self):
        with closing(sqlite3.connect(self.state.joinpath("state.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            return (
                db.execute("SELECT id, status, attempt_id FROM workflow_runs ORDER BY id").fetchall(),
                db.execute("SELECT run_id, status, attempt_id FROM workflow_events ORDER BY sequence").fetchall(),
            )

    def legacy(self, run_id=RUN_ID, **fields):
        directory = self.state / "runs" / run_id
        directory.mkdir(mode=0o700, parents=True)
        directory.parent.chmod(0o700)
        receipt = directory / "run.json"
        receipt.write_text(json.dumps({
            "id": run_id, "status": "verified", "beads_task": "demo-1",
            "request": "fixture requirement", "beads_attempt": ATTEMPT_TOKEN,
            "attempts": [{"id": "attempt-1", "status": "verified", "verified_tree": "e" * 40}],
            "review": {"decision": "approved", "verified_tree": "e" * 40},
            **fields,
        }), encoding="utf-8")
        return receipt

    async def test_restricted_results_and_run_context_read_legacy_without_importing(self):
        with _database():
            pass
        receipt = self.legacy()
        self.legacy(OTHER_ID)
        receipt.parent.chmod(0o2700)
        before = self.snapshot(self.state.parent)
        definitions = []
        results = []
        for flag in RESTRICTED:
            async with self.connect(flag) as session:
                definitions.append([tool.model_dump() for tool in (await session.list_tools()).tools])
                outcome = await session.call_tool("dev_results", {"run_id": RUN_ID})
                context = await session.call_tool("dev_context", {"target": OTHER_ID})
                self.assertFalse(outcome.is_error, outcome.content)
                self.assertFalse(context.is_error, context.content)
                self.assertNotIn(ATTEMPT_TOKEN, outcome.model_dump_json())
                self.assertNotIn(ATTEMPT_TOKEN, context.model_dump_json())
                row = outcome.structured_content
                self.assertEqual(row["run_id"], RUN_ID)
                self.assertEqual(row["status"], "verified")
                self.assertEqual(row["review_decision"], "approved")
                self.assertEqual(row["attempts"][0]["id"], "attempt-1")
                self.assertEqual(context.structured_content["request_excerpt"], "fixture requirement")
                self.assertEqual(context.structured_content["handoff"]["tool"], "dev_results")
                results.append(row)
        self.assertEqual(self.history(), ([], []))
        self.assertEqual(self.snapshot(self.state.parent), before)

        async with self.connect() as session:
            definitions.append([tool.model_dump() for tool in (await session.list_tools()).tools])
            self.assertEqual(definitions[1:], [definitions[0], definitions[0]])
            for _ in range(2):
                outcome = await session.call_tool("dev_results", {"run_id": RUN_ID})
                self.assertFalse(outcome.is_error, outcome.content)
                self.assertEqual(outcome.structured_content, results[0])
        imported = [(RUN_ID, "verified", "attempt-1")]
        self.assertEqual(self.history(), (imported, imported))
        self.assertEqual(stat.S_IMODE(receipt.parent.stat().st_mode), 0o700)

    async def test_restricted_cold_call_does_not_create_state_or_lock(self):
        for flag in RESTRICTED:
            with self.subTest(flag=flag):
                state = self.state.parent / flag.removeprefix("--") / "registry"
                async with self.connect(flag, state=state) as session:
                    result = await session.call_tool("dev_results", {"run_id": RUN_ID})
                    self.assertTrue(result.is_error)
                self.assertFalse(state.parent.exists())

    async def test_restricted_database_hit_does_not_create_run_directories(self):
        with _database() as db:
            db.execute(
                "INSERT INTO workflow_runs VALUES (?, 'failed', NULL, ?)",
                (RUN_ID, json.dumps({"id": RUN_ID, "status": "failed", "attempts": []})),
            )
        before = self.snapshot(self.state.parent)
        async with self.connect("--read-only") as session:
            result = await session.call_tool("dev_results", {"run_id": RUN_ID})
            self.assertFalse(result.is_error, result.content)
            self.assertEqual(result.structured_content["status"], "failed")
        self.assertEqual(self.snapshot(self.state.parent), before)

    async def test_restricted_reads_legacy_with_lock_but_no_database(self):
        with maintenance_lock():
            pass
        self.legacy()
        before = self.snapshot(self.state.parent)
        async with self.connect("--read-only") as session:
            result = await session.call_tool("dev_results", {"run_id": RUN_ID})
            self.assertFalse(result.is_error, result.content)
            self.assertEqual(result.structured_content["status"], "verified")
        self.assertEqual(self.snapshot(self.state.parent), before)
        self.assertFalse((self.state / "state.sqlite3").exists())

    async def test_restricted_does_not_upgrade_registries(self):
        with _database() as db:
            db.execute("DROP INDEX workflow_runs_workspace")
            db.execute("DROP INDEX workflow_events_run")
            db.execute("DROP INDEX IF EXISTS workflow_events_verified_run")
            db.execute("DROP INDEX IF EXISTS workflow_events_verified")
            db.execute("PRAGMA user_version=9")
        self.legacy()
        before = self.snapshot(self.state.parent)
        async with self.connect("--read-only") as session:
            result = await session.call_tool("dev_results", {"run_id": RUN_ID})
            self.assertTrue(result.is_error)
            self.assertIn("state schema version 9", result.content[0].text)
        self.assertEqual(self.snapshot(self.state.parent), before)

        async with self.connect() as session:
            result = await session.call_tool("dev_results", {"run_id": RUN_ID})
            self.assertFalse(result.is_error, result.content)
        with closing(sqlite3.connect(self.state.joinpath("state.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], _SCHEMA_VERSION)
            # A matching version alone is not proof that the migration restored
            # the indexes needed by the scoped queue's hot path.
            runs = {row[1]: row for row in db.execute("PRAGMA index_list(workflow_runs)")}
            events = {row[1]: row for row in db.execute("PRAGMA index_list(workflow_events)")}
            self.assertEqual(runs["workflow_runs_workspace"][4], 1)
            self.assertEqual(events["workflow_events_verified_run"][4], 1)
            self.assertEqual(
                [row[2] for row in db.execute("PRAGMA index_info(workflow_events_run)")],
                ["run_id", "sequence"],
            )
            self.assertEqual(
                [row[2] for row in db.execute("PRAGMA index_info(workflow_events_verified_run)")],
                ["run_id"],
            )
            self.assertNotIn("workflow_events_verified", events)
        imported = [(RUN_ID, "verified", "attempt-1")]
        self.assertEqual(self.history(), (imported, imported))

    async def test_restricted_refuses_wal_without_creating_sidecars(self):
        with _database() as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        before = self.snapshot(self.state.parent)
        async with self.connect("--read-only") as session:
            result = await session.call_tool("dev_results", {"run_id": RUN_ID})
            self.assertTrue(result.is_error)
            self.assertIn("rollback-journal registry", result.content[0].text)
        self.assertEqual(self.snapshot(self.state.parent), before)

    async def test_restricted_lookup_preserves_existing_refusals(self):
        with _database():
            pass
        self.legacy(id=OTHER_ID)
        broken = self.legacy(OTHER_ID)
        broken.write_text("{", encoding="utf-8")
        linked_id = "c" * 32
        (broken.parent.parent / linked_id).symlink_to(broken.parent, target_is_directory=True)
        malformed = self.legacy("d" * 32, attempts=None)
        linked_receipt = self.legacy("e" * 32)
        linked_receipt.unlink()
        linked_receipt.symlink_to(malformed)
        unsafe = self.legacy("f" * 32)
        unsafe.parent.chmod(0o750)
        before = self.snapshot(self.state.parent)
        async with self.connect("--read-only") as session:
            for run_id in (RUN_ID, OTHER_ID, linked_id, "../runs", "d" * 32, "e" * 32, "f" * 32, "0" * 32):
                with self.subTest(run_id=run_id):
                    result = await session.call_tool("dev_results", {"run_id": run_id})
                    self.assertTrue(result.is_error, result.structured_content)
            with maintenance_lock(exclusive=True):
                result = await session.call_tool("dev_results", {"run_id": RUN_ID})
                self.assertTrue(result.is_error)
                self.assertIn("busy with maintenance", result.content[0].text)
        self.assertEqual(self.history(), ([], []))
        self.assertEqual(self.snapshot(self.state.parent), before)

    async def test_restricted_lookup_refuses_during_pending_restore(self):
        with _database():
            pass
        self.legacy()
        _restore_intent_path(self.state).touch(mode=0o600)
        before = self.snapshot(self.state.parent)
        async with self.connect("--read-only") as session:
            result = await session.call_tool("dev_results", {"run_id": RUN_ID})
            self.assertTrue(result.is_error)
            self.assertIn("registry restore is incomplete", result.content[0].text)
        self.assertEqual(self.snapshot(self.state.parent), before)
