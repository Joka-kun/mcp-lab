from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from mcp_lab.state import _database, register_workspace
from mcp_lab.run_store import save


class RunStoreContentionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.environment = patch.dict(
            os.environ,
            {"MCP_LAB_STATE_DIR": str(self.root / "state")},
            clear=False,
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        workspace_path = self.root / "workspace"
        workspace_path.mkdir()
        self.workspace = register_workspace("contention", workspace_path)

    def test_64_completions_in_concurrent_waves_are_saved_once(self):
        runs = []
        for _ in range(64):
            run_id = uuid.uuid4().hex
            attempt_id = uuid.uuid4().hex
            run = {
                "id": run_id,
                "workspace_id": self.workspace.id,
                "status": "running",
                "attempts": [{"id": attempt_id, "status": "running"}],
            }
            save(run)
            completed = {
                **run,
                "status": "verified",
                "attempts": [{"id": attempt_id, "status": "completed"}],
            }
            runs.append((completed, attempt_id))

        # Leave room for the test runner and helper processes under a 64-PID
        # worker limit. The reusable barrier forces four concurrent waves.
        barrier = threading.Barrier(16, timeout=15)

        def complete(item):
            barrier.wait()
            run, attempt_id = item
            save(run, completing=attempt_id)

        with ThreadPoolExecutor(max_workers=barrier.parties) as pool:
            futures = [pool.submit(complete, item) for item in runs]
            for future in futures:
                future.result(timeout=30)

        expected_ids = {run["id"] for run, _ in runs}
        with _database() as db:
            rows = db.execute(
                "SELECT id, status, attempt_id, payload FROM workflow_runs",
            ).fetchall()
            events = db.execute(
                "SELECT run_id, COUNT(*) AS count FROM workflow_events "
                "GROUP BY run_id",
            ).fetchall()
        saved = {row["id"]: row for row in rows if row["id"] in expected_ids}
        self.assertEqual(set(saved), expected_ids)
        self.assertEqual({row["status"] for row in saved.values()}, {"verified"})
        self.assertEqual(
            {row["run_id"]: row["count"] for row in events if row["run_id"] in expected_ids},
            {run_id: 2 for run_id in expected_ids},
        )
        self.assertTrue(all(json.loads(row["payload"])["attempts"][0]["status"] == "completed"
                            for row in saved.values()))

    def test_stale_completion_cas_error_is_not_swallowed(self):
        run_id = uuid.uuid4().hex
        current_attempt = uuid.uuid4().hex
        stale_attempt = uuid.uuid4().hex
        running = {
            "id": run_id,
            "workspace_id": self.workspace.id,
            "status": "running",
            "attempts": [{"id": current_attempt, "status": "running"}],
        }
        save(running)
        completed = {**running, "status": "verified"}
        with self.assertRaisesRegex(ValueError, "attempt is no longer current"):
            save(completed, completing=stale_attempt)


if __name__ == "__main__":
    unittest.main()
