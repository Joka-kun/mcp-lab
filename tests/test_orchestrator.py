from __future__ import annotations
from tests.helpers import git

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from mcp_lab import run_store
from mcp_lab.cli import main
from mcp_lab.orchestrator import _git, start_run
from mcp_lab.state import register_workspace


_PATCH = """diff --git a/value.txt b/value.txt
--- a/value.txt
+++ b/value.txt
@@ -1 +1 @@
-before
+after
"""


def _ready(ids, **budgets):
    return [{"id": run_id, **budgets} for run_id in ids]


class LocalWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        # These tests exercise the explicitly selected local development
        # mode (mocked Docker backend); hardened broker execution has its
        # own regression coverage in tests/test_execution_mode.py.
        environment = patch.dict(os.environ, {
            "MCP_LAB_STATE_DIR": str(self.root / "state"),
            "MCP_LAB_EXECUTION_MODE": "direct",
            # Child interpreters must exercise this same candidate, even when
            # the worker image has a different MCP Lab version installed.
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "value.txt").write_text("before\n")
        self.git("add", "value.txt")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.patch = self.root / "candidate.patch"
        self.patch.write_text(_PATCH)
        self.workspace = register_workspace("local", self.repo).id
    def test_local_reviewer_launch_propagates_full_outer_timeout(self):
        from mcp_lab.orchestrator import _launch

        with patch("mcp_lab.orchestrator.run_bounded_process") as bounded:
            _launch(
                ["/usr/bin/python3", "reviewer"], self.repo, self.root,
                image=None, timeout_seconds=900, MCP_LAB_CHECK_FILE="/tmp/check.json",
            )
        self.assertEqual(bounded.call_count, 1)
        kwargs = bounded.call_args.kwargs
        self.assertEqual(kwargs["timeout_seconds"], 900)
        self.assertEqual(kwargs["environment"]["MCP_LAB_CHECK_FILE"], "/tmp/check.json")
        self.assertEqual(kwargs["environment"]["MCP_LAB_REVIEW_BUDGET_SECONDS"], "900")

    def test_directory_clears_inherited_setgid_on_runs(self):
        # A setgid state root propagates the setgid bit to runs/; the run
        # directory must be forced back to owner-only mode 0700.
        from mcp_lab.orchestrator import _directory

        runs = self.root / "state" / "runs"
        runs.mkdir(parents=True)
        os.chmod(runs, 0o2700)
        directory = _directory("a" * 32)
        self.assertEqual(directory, runs / ("a" * 32))
        self.assertEqual(runs.stat().st_mode & 0o7777, 0o700)


    def git(self, *args):
        return git(self.repo, *args, timeout=10)

    def call(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            code = main(["workflow", *args])
        return code, json.loads(output.getvalue())

    def start(self, check):
        code, result = self.call(
            "start", "--workspace-id", self.workspace, "--request", "Update the value",
            "--check", sys.executable, "-c", check,
        )
        self.assertEqual(code, 0)
        self.assertEqual(result["base_commit"], self.base)
        return result["id"]

    def verified(self):
        run_id = self.start("print('checked')")
        code, result = self.call("resume", run_id, "--patch", str(self.patch))
        self.assertEqual(code, 0, result)
        return run_id, result

    def reviewer(self, decision):
        executable = self.root / "reviewer"
        executable.write_text(
            f"#!{sys.executable}\n"
            "from pathlib import Path\n"
            "import json, os\n"
            "assert 'GH_TOKEN' not in os.environ\n"
            "assert Path('value.txt').read_text().strip() == 'after'\n"
            "assert Path(os.environ['MCP_LAB_REQUEST_FILE']).read_text().strip() == 'Update the value'\n"
            "assert Path(os.environ['MCP_LAB_PATCH_FILE']).is_file()\n"
            "assert json.loads(Path(os.environ['MCP_LAB_CHECK_FILE']).read_text())[-2:] == ['-c', \"print('checked')\"]\n"
            f"print(json.dumps({{'decision': {decision!r}, 'summary': 'Reviewed the tested change'}}))\n"
        )
        executable.chmod(0o700)
        return str(executable)

    def test_list_returns_recent_run_receipts_without_request_content(self):
        resumed = self.start("print('checked')")
        waiting = self.start("print('checked')")
        code, result = self.call("resume", resumed, "--patch", str(self.patch))
        self.assertEqual(code, 0, result)
        code, rows = self.call("list", "--limit", "1")
        self.assertEqual(code, 0)
        self.assertEqual(rows, [{
            "id": resumed, "status": "verified", "project_id": None,
            "workspace_id": self.workspace, "attempts": 1,
        }])
        self.assertEqual([row["id"] for row in self.call("list")[1]], [resumed, waiting])

    def test_recent_runs_keep_receipts_without_events_last_in_creation_order(self):
        active, first, second = ("a" * 32, "b" * 32, "c" * 32)
        run_store.save({"id": active, "status": "verified", "attempts": []})
        with run_store._database() as db:
            db.executemany(
                "INSERT INTO workflow_runs(id, status, payload) VALUES (?, 'verified', '{}')",
                [(first,), (second,)],
            )
        self.assertEqual([row["id"] for row in run_store.recent_runs(2)], [active, second])
        self.assertEqual([row["id"] for row in run_store.recent_runs(5)], [active, second, first])

    def test_recent_runs_dense_history_is_bounded_and_keeps_fallback_order(self):
        def cost(duplicates):
            with sqlite3.connect(":memory:") as db:
                db.executescript(
                    "CREATE TABLE workflow_events(sequence INTEGER PRIMARY KEY, run_id TEXT NOT NULL);"
                    "CREATE INDEX workflow_events_run ON workflow_events(run_id, sequence);"
                    "CREATE TABLE workflow_runs(id TEXT PRIMARY KEY);"
                    "INSERT INTO workflow_runs VALUES ('receipt-a'), ('receipt-b');"
                    "INSERT INTO workflow_events(run_id) VALUES ('old'), ('new'), ('old');"
                )
                db.execute(
                    "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<?) "
                    "INSERT INTO workflow_events(run_id) SELECT 'new' FROM n", (duplicates,),
                )
                steps = 0

                def progress():
                    nonlocal steps
                    steps += 100
                    return steps >= 10_000

                db.set_progress_handler(progress, 100)
                return run_store._recent_run_ids(db, 10), steps

        expected = ["new", "old", "receipt-b", "receipt-a"]
        self.assertEqual(cost(4)[0], expected)
        dense = cost(24_000)
        self.assertEqual(dense[0], expected)
        self.assertEqual(cost(120_000), dense)
        self.assertLess(dense[1], 10_000)

    def test_patch_is_verified_on_recorded_base_without_changing_original_worktree(self):
        run_id = self.start(
            "from pathlib import Path; import subprocess; "
            "assert Path('value.txt').read_text().strip() == 'after'; "
            "assert subprocess.check_output(['git', 'remote']) == b''; "
            "assert subprocess.check_output(['git', 'rev-list', '--count', 'HEAD']).strip() == b'1'; "
            "print('checked')"
        )
        (self.repo / "value.txt").write_text("operator edit\n")
        code, run = self.call("resume", run_id, "--patch", str(self.patch))
        self.assertEqual(code, 0, run)
        self.assertEqual(run["status"], "verified")
        self.assertEqual(Path(run["result_patch"]).read_text(), _PATCH)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.assertEqual((self.repo / "value.txt").read_text(), "operator edit\n")
        evidence = Path(run["attempts"][0]["directory"])
        self.assertEqual((evidence / "check.stdout.txt").read_text(), "checked\n")
        self.assertEqual(list(evidence.glob("checkout-*")), [])
        self.assertEqual(self.call("status", run_id)[1], run)

    def test_failed_checks_are_retained_and_do_not_create_a_result(self):
        run_id = self.start("raise SystemExit(4)")
        code, run = self.call("resume", run_id, "--patch", str(self.patch))
        self.assertEqual(code, 1)
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["attempts"][0]["check_exit_code"], 4)
        self.assertNotIn("result_patch", run)
        code, run = self.call("resume", run_id)
        self.assertEqual(code, 1)
        self.assertEqual(len(run["attempts"]), 2)
        code, run = self.call("resume", run_id)
        self.assertEqual((code, len(run["attempts"])), (1, 3))
        stderr = StringIO()
        with redirect_stderr(stderr):
            self.assertEqual(main(["workflow", "resume", run_id]), 1)
        self.assertIn("attempt limit reached", stderr.getvalue())

    def test_interrupted_attempt_can_resume_after_reopening_the_run(self):
        run_id = self.start("print('checked')")
        with patch("mcp_lab.orchestrator._verify", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.call("resume", run_id, "--patch", str(self.patch))
        interrupted = self.call("status", run_id)[1]
        self.assertEqual(interrupted["status"], "running")
        attempt = Path(interrupted["attempts"][0]["directory"])
        stale_checkout = attempt / "checkout-abandoned"
        stale_checkout.mkdir()
        (stale_checkout / "temporary").write_text("discard")
        evidence = attempt / "check.stderr.txt"
        evidence.write_text("retain")
        unrelated = self.root / "unrelated"
        unrelated.mkdir()
        (attempt / "checkout-symlink").symlink_to(unrelated, target_is_directory=True)
        code, run = self.call("resume", run_id)
        self.assertEqual(code, 0)
        self.assertEqual([attempt["status"] for attempt in run["attempts"]], ["interrupted", "verified"])
        self.assertFalse(stale_checkout.exists())
        self.assertTrue(unrelated.is_dir())
        self.assertEqual(evidence.read_text(), "retain")

    def test_process_death_cannot_replace_the_committed_attempt_input(self):
        run_id = self.start("print('checked')")
        with patch("mcp_lab.orchestrator._verify", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.call("resume", run_id, "--patch", str(self.patch))
        committed = self.call("status", run_id)[1]

        replacement = self.root / "replacement.patch"
        replacement.write_text(_PATCH.replace("+after", "+replacement"))
        script = """
import os
import signal
import sys
from pathlib import Path
from unittest.mock import patch
from mcp_lab import run_store
from mcp_lab.orchestrator import resume_run

save = run_store.save
def interrupt(run, *, completing=None):
    if (completing is None) == (sys.argv[2] == "before-attempt"):
        os.kill(os.getpid(), signal.SIGKILL)
    return save(run, completing=completing)

with patch.object(run_store, "save", side_effect=interrupt):
    resume_run(sys.argv[1], Path(sys.argv[3]) if len(sys.argv) > 3 else None, None)
"""
        killed = subprocess.run(
            [sys.executable, "-c", script, run_id, "before-attempt", str(replacement)],
            check=False, timeout=15,
        )
        self.assertEqual(killed.returncode, -9)
        self.assertEqual(self.call("status", run_id)[1], committed)
        abandoned = Path(committed["attempts"][0]["directory"]).parent / "attempt-2"
        self.assertEqual((abandoned / "candidate.patch").read_bytes(), replacement.read_bytes())

        killed = subprocess.run(
            [sys.executable, "-c", script, run_id, "before-completion"],
            check=False, timeout=15,
        )
        self.assertEqual(killed.returncode, -9)
        pending = self.call("status", run_id)[1]
        self.assertEqual(pending["status"], "running")
        self.assertNotIn("result_patch", pending)
        self.assertEqual((abandoned / "candidate.patch").read_text(), _PATCH)

        code, recovered = self.call("resume", run_id)
        self.assertEqual(code, 0)
        self.assertEqual([attempt["status"] for attempt in recovered["attempts"]],
                         ["interrupted", "interrupted", "verified"])
        self.assertEqual(Path(recovered["result_patch"]).read_text(), _PATCH)
        self.assertEqual((self.repo / "value.txt").read_text(), "before\n")

    def test_backup_cleans_uncommitted_submissions_after_process_death(self):
        from mcp_lab.backup import create_backup, verify_backup

        script = """
import os
import signal
import sys
from pathlib import Path
from unittest.mock import patch
from mcp_lab import run_store
from mcp_lab.orchestrator import start_run

enqueue = run_store.enqueue_once
def interrupt(run):
    if sys.argv[3] == "after":
        enqueue(run)
    os.kill(os.getpid(), signal.SIGKILL)

with patch.object(run_store, "enqueue_once", side_effect=interrupt):
    start_run(sys.argv[1], "Update the value", ["/usr/local/bin/python"],
              worker_image="fixture", queue=True, patch=Path(sys.argv[2]),
              request_key="one-change")
"""
        runs = self.root / "state" / "runs"
        for boundary in ("before", "after"):
            killed = subprocess.run(
                [sys.executable, "-c", script, self.workspace, str(self.patch), boundary],
                check=False, timeout=15,
            )
            self.assertEqual(killed.returncode, -9)

        committed = run_store.find_submission(self.workspace, "one-change")
        self.assertIsNotNone(committed)
        markers = list(runs.glob(".submission-*"))
        self.assertEqual(len(markers), 2)
        abandoned = next(marker.name.removeprefix(".submission-") for marker in markers
                         if not marker.name.endswith(committed["id"]))
        legacy = runs / ("a" * 32)
        legacy.mkdir(mode=0o700)
        (legacy / "run.json").touch(mode=0o600)
        # A legacy receipt remains protected even if a pending marker is present.
        (runs / (".submission-" + legacy.name)).touch(mode=0o600)

        bundle = create_backup(self.root / "backup")
        files = verify_backup(bundle)["files"]
        self.assertIn(f"runs/{committed['id']}/candidate.patch", files)
        self.assertIn(f"runs/{legacy.name}/run.json", files)
        self.assertFalse((runs / abandoned).exists())
        self.assertFalse(list(runs.glob(".submission-*")))
        self.assertEqual(
            start_run(self.workspace, "Update the value", ["/usr/local/bin/python"],
                      worker_image="fixture", queue=True, patch=self.patch, request_key="one-change"),
            committed,
        )

    def test_legacy_run_is_imported_once_and_retains_its_history(self):
        run_id, run = self.verified()
        state = self.root / "state"
        legacy = state / "runs" / run_id / "run.json"
        legacy_result = legacy.with_name("result.patch")
        legacy_result.write_bytes(Path(run["result_patch"]).read_bytes())
        run["result_patch"] = str(legacy_result)
        run["attempts"][0].pop("input")
        legacy.write_text(json.dumps(run))
        with sqlite3.connect(state / "state.sqlite3") as db:
            db.execute("DELETE FROM workflow_events")
            db.execute("DELETE FROM workflow_runs")
        self.assertEqual(self.call("status", run_id)[1], run)
        legacy.unlink()
        self.assertEqual(self.call("status", run_id)[1], run)
        with sqlite3.connect(state / "state.sqlite3") as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workflow_events").fetchone()[0], 1)
        code, reviewed = self.call("review", run_id, "--reviewer", self.reviewer("approved"))
        self.assertEqual(code, 0)
        self.assertEqual(reviewed["review"]["decision"], "approved")

    def test_docker_queue_recovers_attempt_and_rejects_stale_completion(self):
        code, queued = self.call(
            "start", "--workspace-id", self.workspace, "--request", "Update the value",
            "--patch", str(self.patch), "--worker-image", "fixture", "--queue",
            "--check", "/usr/local/bin/python", "-c", "print('checked')",
        )
        self.assertEqual((code, queued["status"]), (0, "queued"))
        with patch("mcp_lab.orchestrator._verify", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                main(["workflow", "worker", "--once"])
        stale = self.call("status", queued["id"])[1]
        with patch("mcp_lab.docker_worker.launch", return_value=SimpleNamespace(
            stdout="", stderr="", returncode=0,
        )):
            self.assertEqual(main(["workflow", "worker", "--once"]), 0)
        verified = self.call("status", queued["id"])[1]
        self.assertEqual([row["status"] for row in verified["attempts"]], ["interrupted", "verified"])
        self.assertNotEqual(verified["attempts"][0]["id"], verified["attempts"][1]["id"])
        stale["status"] = "verified"
        with self.assertRaisesRegex(ValueError, "no longer current"):
            run_store.save(stale, completing=stale["attempts"][0]["id"])
        self.assertEqual(self.call("status", queued["id"])[1], verified)

    def test_retrying_the_same_completion_does_not_append_an_event(self):
        _, run = self.verified()
        with sqlite3.connect(self.root / "state" / "state.sqlite3") as db:
            before = db.execute("SELECT COUNT(*) FROM workflow_events").fetchone()[0]
            run_store.save(run, completing=run["attempts"][-1]["id"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workflow_events").fetchone()[0], before)

    def test_v3_migration_preserves_queued_runs_and_their_request_keys(self):
        def submit():
            return start_run(
                self.workspace, "Update value", ["/usr/local/bin/python"], worker_image="fixture",
                queue=True, patch=self.patch, request_key="external-42",
            )

        original = submit()
        database = self.root / "state" / "state.sqlite3"
        with sqlite3.connect(database) as db:
            db.execute("DROP INDEX workflow_request_key")
            db.execute("DROP INDEX workflow_ready")
            db.execute("DROP TRIGGER infrastructure_events_no_update")
            db.execute("DROP TRIGGER infrastructure_events_no_delete")
            db.execute("DROP TABLE infrastructure_events")
            db.execute("DROP TABLE infrastructure_leases")
            db.execute("DROP TABLE infrastructure_runs")
            db.execute("DROP TABLE infrastructure_plans")
            db.execute("DROP TABLE infrastructure_targets")
            db.execute("DROP TABLE component_activations")
            db.execute("DROP TABLE compose_projects")
            db.execute("CREATE INDEX workflow_ready ON workflow_runs(status)")
            db.execute("PRAGMA user_version=3")
        self.assertEqual(submit(), original)
        self.assertEqual([run["id"] for run in run_store.recoverable_runs()], [original["id"]])
        with sqlite3.connect(database) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 12)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM workflow_events").fetchone()[0], 1)

    def test_queued_intake_is_atomic_and_deduplicates_concurrent_retries(self):
        def submit(request):
            return start_run(
                self.workspace, request, ["/usr/local/bin/python"], worker_image="fixture",
                queue=True, patch=self.patch, request_key="external-42",
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(submit, ["Update value", "Update value"]))
        self.assertEqual(first["id"], second["id"])
        state = self.root / "state"
        directories = list((state / "runs").iterdir())
        self.assertEqual([directory.name for directory in directories], [first["id"]])
        self.assertEqual((directories[0] / "candidate.patch").read_text(), _PATCH)
        with sqlite3.connect(state / "state.sqlite3") as db:
            self.assertEqual(db.execute("SELECT status FROM workflow_events").fetchall(), [("queued",)])
        with self.assertRaisesRegex(ValueError, "different submission"):
            submit("Different request")
        self.assertEqual(len(list((state / "runs").iterdir())), 1)

    def test_cancelled_run_is_skipped_and_cannot_be_resumed(self):
        _, queued = self.call(
            "start", "--workspace-id", self.workspace, "--request", "Update the value",
            "--patch", str(self.patch), "--worker-image", "fixture", "--queue",
            "--check", "/usr/local/bin/python",
        )
        self.assertEqual(self.call("cancel", queued["id"])[1]["status"], "cancelled")
        self.assertEqual(self.call("cancel", queued["id"])[1]["status"], "cancelled")
        with patch("mcp_lab.docker_worker.launch") as launch:
            self.assertEqual(main(["workflow", "worker", "--once"]), 0)
            launch.assert_not_called()
        with redirect_stderr(StringIO()) as stderr:
            self.assertEqual(main(["workflow", "resume", queued["id"]]), 1)
        self.assertIn("cannot be resumed", stderr.getvalue())
        self.assertEqual(self.call("status", queued["id"])[1]["attempts"], [])

    def test_retry_queues_saved_candidate_and_preserves_attempt_history(self):
        _, queued = self.call(
            "start", "--workspace-id", self.workspace, "--request", "Update the value",
            "--patch", str(self.patch), "--worker-image", "fixture", "--queue",
            "--check", "/usr/local/bin/python",
        )
        with (
            patch("mcp_lab.docker_worker.launch", return_value=SimpleNamespace(
                stdout="", stderr="", returncode=4,
            )),
            redirect_stderr(StringIO()),
        ):
            self.assertEqual(main(["workflow", "worker", "--once"]), 1)
        self.assertEqual(self.call("retry", queued["id"])[1]["status"], "queued")
        with patch("mcp_lab.docker_worker.launch", return_value=SimpleNamespace(
            stdout="", stderr="", returncode=0,
        )):
            self.assertEqual(main(["workflow", "worker", "--once"]), 0)
        run = self.call("status", queued["id"])[1]
        self.assertEqual(run["base_commit"], self.base)
        self.assertEqual([attempt["status"] for attempt in run["attempts"]], ["failed", "verified"])

    def test_beads_task_links_and_deduplicates_queued_runs(self):
        def submit(change):
            return start_run(
                self.workspace, "Update value", ["/usr/local/bin/python"], worker_image="fixture",
                queue=True, patch=self.patch, beads_task="mcplab-abc", spec_change=change,
            )

        run = submit("recover-local-runs")
        with patch("mcp_lab.orchestrator._git", side_effect=AssertionError("replay accessed Git")):
            self.assertEqual(submit("recover-local-runs"), run)
        with self.assertRaisesRegex(ValueError, "different submission"):
            submit("another-change")
        self.assertEqual(run["request_key"], "beads:mcplab-abc")
        self.assertEqual(self.call("list")[1][0]["beads_task"], "mcplab-abc")
        self.assertEqual(self.call("status", run["id"])[1]["spec_change"], "recover-local-runs")

    def test_beads_task_view_requires_exact_id_and_returns_scoped_run(self):
        (self.repo / ".beads").mkdir()
        run = start_run(
            self.workspace, "Update value", ["/usr/local/bin/python"], worker_image="fixture",
            queue=True, patch=self.patch, beads_task="mcplab-abc",
        )
        with (
            patch("mcp_lab.artifacts.component_install_status", return_value=Path(sys.executable)),
            patch("mcp_lab.beads.run_bounded_process") as reader,
        ):
            reader.return_value = SimpleNamespace(
                returncode=0, stdout=json.dumps([{"id": "mcplab-abc", "title": "Update", "status": "open"}]),
            )
            code, result = self.call("task", "mcplab-abc", "--workspace-id", self.workspace)
            self.assertEqual(code, 0)
            self.assertEqual(result["task"]["status"], "open")
            self.assertEqual(result["run"]["id"], run["id"])
            self.assertEqual(result["run"]["status"], "queued")
            self.assertEqual(reader.call_args.args[0][1:5], ["--readonly", "--sandbox", "show", "mcplab-abc"])
            self.assertEqual(reader.call_args.kwargs["environment"]["BEADS_DIR"], str(self.repo / ".beads"))
            reader.return_value.stdout = '[{"id": "mcplab-other"}]'
            with redirect_stderr(StringIO()) as stderr:
                self.assertEqual(main(["workflow", "task", "mcplab-abc", "--workspace-id", self.workspace]), 1)
            self.assertIn("exact requested task ID", stderr.getvalue())

    def test_from_beads_requires_ready_task_and_replays_original_submission(self):
        (self.repo / ".beads").mkdir()
        arguments = [
            "start", "--workspace-id", self.workspace, "--from-beads", "--beads-task", "mcplab-abc",
            "--worker-image", "fixture", "--queue", "--patch", str(self.patch),
            "--check", "/usr/local/bin/python",
        ]
        with (
            patch("mcp_lab.artifacts.component_install_status", return_value=Path(sys.executable)),
            patch("mcp_lab.beads.run_bounded_process") as reader,
        ):
            reader.return_value = SimpleNamespace(returncode=0, stdout="[]")
            with redirect_stderr(StringIO()) as stderr:
                self.assertEqual(main(["workflow", *arguments]), 1)
            self.assertIn("missing or not ready", stderr.getvalue())
            self.assertEqual(self.call("list")[1], [])
            reader.side_effect = [
                SimpleNamespace(returncode=0, stdout='[{"id":"mcplab-abc"}]'),
                SimpleNamespace(returncode=0, stdout=json.dumps([
                    {"id": "mcplab-abc", "title": "Update", "description": "Use the existing base."},
                ])),
            ]
            code, run = self.call(*arguments)
            self.assertEqual(code, 0)
            self.assertEqual(run["request"], "Update\n\nUse the existing base.")
            self.assertIn("ready", reader.call_args_list[-2].args[0])
            reader.side_effect = AssertionError("replay queried Beads again")
            self.assertEqual(self.call(*arguments)[1], run)

    def test_next_beads_respects_priority_and_skips_submitted_tasks(self):
        (self.repo / ".beads").mkdir()
        arguments = [
            "start", "--workspace-id", self.workspace, "--next-beads",
            "--worker-image", "fixture", "--queue", "--executor", "/opt/fixture",
        ]
        check = ["--check", "/usr/local/bin/python"]
        rows = [
            {"id": "mcplab-late", "priority": 2},
            {"id": "mcplab-b", "priority": 1},
            {"id": "mcplab-a", "priority": 1},
        ]

        def read(argv, **kwargs):
            result = rows if "ready" in argv else [{"id": argv[4], "title": "Work"}]
            return SimpleNamespace(returncode=0, stdout=json.dumps(result))

        with (
            patch("mcp_lab.artifacts.component_install_status", return_value=Path(sys.executable)),
            patch("mcp_lab.beads.run_bounded_process", side_effect=read) as native,
        ):
            code, first = self.call(
                *arguments, "--resource-cpus", "0.25", "--resource-memory-mb", "384",
                "--resource-timeout-seconds", "240", *check,
            )
            self.assertEqual(code, 0)
            self.assertEqual(first["beads_task"], "mcplab-a")
            _, saved = self.call("status", first["id"])
            self.assertEqual(saved["resource_cpus"], 0.25)
            self.assertEqual(saved["resource_memory_bytes"], 384 * 1024**2)
            self.assertEqual(saved["resource_timeout_seconds"], 240)

            _, default = self.call(*arguments, *check)
            self.assertEqual(default["beads_task"], "mcplab-b")
            self.assertFalse(any(key.startswith("resource_") for key in default))
            self.assertEqual(self.call(*arguments, *check)[1]["beads_task"], "mcplab-late")
            self.assertEqual(self.call(*arguments, *check), (0, {"status": "idle"}))
            self.assertEqual(native.call_count, 7)

    def test_next_beads_rejects_invalid_cpu_without_a_submission(self):
        argv = [
            "workflow", "start", "--workspace-id", self.workspace, "--next-beads", "--queue",
            "--worker-image", "fixture", "--executor", "/opt/fixture", "--resource-cpus=nan",
            "--check", "/usr/local/bin/python",
        ]
        with (
            patch("mcp_lab.beads.next_request", return_value=("mcplab-abc", "Update the value")),
            redirect_stderr(StringIO()) as stderr,
            redirect_stdout(StringIO()) as stdout,
        ):
            self.assertEqual(main(argv), 1)
        self.assertIn("resource_cpus must be a positive finite number", stderr.getvalue())
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(self.call("list"), (0, []))

    def test_explicit_inline_patch_is_not_deferred_as_implicit_recovery(self):
        from mcp_lab.orchestrator import resume_run

        queued = start_run(
            self.workspace, "Update value", ["/usr/local/bin/python"], worker_image="fixture",
            queue=True, patch=self.patch, beads_task="mcplab-abc", beads_root=self.root,
        )
        with patch("mcp_lab.orchestrator._wait_for_beads", return_value=True) as wait:
            result = resume_run(queued["id"], None, None, patch_content=self.patch.read_bytes())
        self.assertEqual(result["status"], "queued")
        self.assertFalse(wait.call_args.kwargs["defer"])
        self.assertEqual(result["attempts"], [])

    def test_beads_dispatch_wait_does_not_consume_attempts_and_backs_off(self):
        queued = start_run(
            self.workspace, "Update value", ["/usr/local/bin/python"], worker_image="fixture",
            queue=True, patch=self.patch, beads_task="mcplab-abc", beads_root=self.root,
        )
        with (
            patch("mcp_lab.beads.is_ready", side_effect=[False, True]) as readiness,
            patch("mcp_lab.docker_worker.launch", return_value=SimpleNamespace(
                stdout="", stderr="", returncode=0,
            )) as launch,
            patch("mcp_lab.orchestrator.time.time", return_value=1000) as clock,
        ):
            self.assertEqual(main(["workflow", "worker", "--once"]), 0)
            waiting = self.call("status", queued["id"])[1]
            self.assertEqual(waiting["dispatch_wait"], {"reason": "beads_not_ready", "retry_after": 1030})
            self.assertEqual(waiting["attempts"], [])
            launch.assert_not_called()
            self.assertEqual(main(["workflow", "worker", "--once"]), 0)
            self.assertEqual(readiness.call_count, 1)
            clock.return_value = 1030
            self.assertEqual(main(["workflow", "worker", "--once"]), 0)
        verified = self.call("status", queued["id"])[1]
        self.assertEqual(verified["status"], "verified")
        self.assertNotIn("dispatch_wait", verified)
        self.assertEqual(len(verified["attempts"]), 1)

    def test_unavailable_beads_does_not_allow_dispatch(self):
        queued = start_run(
            self.workspace, "Update value", ["/usr/local/bin/python"], worker_image="fixture",
            queue=True, patch=self.patch, beads_task="mcplab-abc", beads_root=self.root,
        )
        with (
            patch("mcp_lab.beads.is_ready", side_effect=ValueError("test read failure")),
            patch("mcp_lab.docker_worker.launch") as launch,
            redirect_stderr(StringIO()) as stderr,
        ):
            self.assertEqual(main(["workflow", "worker", "--once"]), 1)
            launch.assert_not_called()
        self.assertIn("Beads readiness check failed", stderr.getvalue())
        waiting = self.call("status", queued["id"])[1]
        self.assertEqual(waiting["status"], "queued")
        self.assertEqual(waiting["dispatch_wait"]["reason"], "beads_unavailable")
        self.assertEqual(waiting["attempts"], [])

    def test_worker_pulls_beads_only_after_existing_runnable_work(self):
        _, project = self.call_project("attach", "queue-fixture", "--path", str(self.repo))
        start_run(
            self.workspace, "Queued locally", ["/usr/local/bin/python"], worker_image="fixture",
            queue=True, patch=self.patch,
        )
        worker = [
            "workflow", "worker", "--once", "--pull-beads", project["id"],
            "--worker-image", "fixture", "--executor", "/opt/fixture",
            "--check", "/usr/local/bin/python",
        ]

        def launch(image, argv, *args, **kwargs):
            return SimpleNamespace(
                stdout=_PATCH if argv[0] == "/opt/fixture" else "", stderr="", returncode=0,
            )

        with (
            patch("mcp_lab.beads.next_request", side_effect=[("mcplab-abc", "Pull this task"), None]) as select,
            patch("mcp_lab.beads.is_ready", return_value=True),
            patch("mcp_lab.docker_worker.launch", side_effect=launch),
        ):
            self.assertEqual(main(worker), 0)
            select.assert_not_called()
            self.assertEqual(main(worker), 0)
            self.assertEqual(self.call("list")[1][0]["beads_task"], "mcplab-abc")
            self.assertEqual(self.call("list")[1][0]["status"], "verified")
            self.assertEqual(main(worker), 0)
            self.assertEqual(len(self.call("list")[1]), 2)

    def call_project(self, *args):
        output = StringIO()
        with redirect_stdout(output):
            code = main(["project", *args])
        return code, json.loads(output.getvalue())

    def test_idle_beads_worker_backs_off_without_delaying_sqlite_scans(self):
        from mcp_lab.orchestrator import work_queue

        with (
            patch("mcp_lab.orchestrator.time.monotonic", side_effect=[100, 100, 101, 130, 130]),
            patch("mcp_lab.orchestrator.time.sleep", side_effect=[None, None, KeyboardInterrupt]),
            patch("mcp_lab.run_store.recoverable_runs", return_value=[]) as scan,
            patch("mcp_lab.beads.next_request", return_value=None) as admit,
        ):
            with self.assertRaises(KeyboardInterrupt):
                work_queue(admit=admit)
        self.assertEqual(admit.call_count, 2)
        self.assertEqual(scan.call_count, 3)

    def test_queue_and_recent_runs_report_only_complete_publication_receipts(self):
        receipt = {
            "status": "published", "branch": "candidate/test",
            "commit_sha": "a" * 40, "tree_sha": "b" * 40,
            "attempt_id": "c" * 32,
        }
        cases = (
            ({"local_publication": receipt}, "published"),
            ({"local_publication": {"status": "published"}}, None),
            ({"local_publication": {**receipt, "status": "pending"}}, None),
            ({"local_publication": {**receipt, "tree_sha": None}}, None),
            ({"delivery": {}}, "pending"),
            ({"delivery": {}, "local_publication": receipt}, "pending"),
            ({"delivery": {"pull_request": {}}}, "pending"),
            ({"delivery": {"pull_request": {"url": 42}}}, "pending"),
            ({"delivery": {"pull_request": {"url": "https://github.com/a/b/pull/1"}}}, "published"),
            ({"delivery": {"pull_request": "https://github.com/a/b/pull/1"}}, "published"),
            ({}, None),
        )
        for index, (fields, _) in enumerate(cases):
            run_store.save({
                "id": f"{index + 1:032x}", "status": "verified",
                "base_commit": f"{index + 1:064x}",
                "attempts": [{"id": receipt["attempt_id"], "verified_tree": receipt["tree_sha"]}],
                "workspace_id": self.workspace, **fields,
            })
        rows = {row["id"]: row for row in run_store.recent_runs(len(cases))}
        _, page = run_store.candidate_page(self.workspace, None, 0, len(cases))
        publications = {row["id"]: row["publications"] for row in page}
        for index, (_, expected) in enumerate(cases):
            with self.subTest(index=index):
                row = rows[f"{index + 1:032x}"]
                self.assertEqual(row.get("delivery_status"), expected)
                self.assertEqual(publications[row["id"]], int(expected == "published"))
                if expected is None:
                    self.assertNotIn("delivery_status", row)

    def test_ready_pages_allow_writes_and_defer_new_runs_to_the_next_scan(self):
        def queue(request):
            return start_run(
                self.workspace, request, ["/usr/local/bin/python"], worker_image="fixture",
                queue=True, patch=self.patch,
            )["id"]

        first, second, third = (queue(name) for name in ("first", "second", "third"))
        with patch("mcp_lab.run_store._READY_PAGE_SIZE", 1):
            scan = (run["id"] for run in run_store.recoverable_runs())
            with patch("mcp_lab.run_store._database", wraps=run_store._database) as database:
                self.assertEqual(next(scan), first)
                database.assert_called_once_with()
            fourth = queue("new during scan")
            self.assertEqual(self.call("cancel", second)[0], 0)
            self.assertEqual(list(scan), [third])
            self.assertEqual([run["id"] for run in run_store.recoverable_runs()], [first, third, fourth])

    def test_worker_page_preserves_budget_types_and_excludes_run_contents(self):
        from mcp_lab.orchestrator import _run_budgets

        runs = []
        for index, (memory, cpus) in enumerate(((True, True), (2**65, 0.125), (None, None))):
            run = {
                "id": f"{index + 1:032x}", "workspace_id": self.workspace,
                "status": "running", "attempts": [], "worker_image": "fixture",
                "request": "not part of dispatch", "resource_memory_bytes": memory,
                "resource_cpus": cpus,
            }
            run_store.save(run)
            runs.append(run)
        page = list(run_store.recoverable_runs())
        self.assertEqual([_run_budgets(row) for row in page], [_run_budgets(run) for run in runs])
        for row in page:
            self.assertEqual(set(row), {"id", "resource_memory_bytes", "resource_cpus"})

    def test_worker_reads_budgets_with_each_page_and_backfills_after_large_runs(self):
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        unit = 128 * 1024**2
        for index, (memory, cpus) in enumerate(((unit * 2, 0.25), (unit, 1), (unit, 0.5), (unit, 0.25))):
            run_store.save({
                "id": f"{index + 1:032x}", "workspace_id": self.workspace,
                "status": "queued", "attempts": [], "worker_image": "fixture",
                "resource_memory_bytes": memory, "resource_cpus": cpus,
            })

        with (
            patch("mcp_lab.run_store._READY_PAGE_SIZE", 2),
            patch("mcp_lab.run_store._database", wraps=run_store._database) as database,
            patch("mcp_lab.broker.query_broker_capacity", return_value=None),
            patch("mcp_lab.orchestrator.resume_run", return_value={"status": "verified"}) as resume,
        ):
            self.assertEqual(work_queue(once=True, jobs=1, capacity=lambda: ResourceReport(
                0.25, unit, 1024**3)), 0)
        resume.assert_called_once_with(f"{4:032x}", None, None, recover=True)
        # Two pages. No per-ID reads, even when reconsidering deferred jobs.
        self.assertEqual(database.call_count, 2)

    def test_second_queue_worker_cannot_scan_while_first_is_active(self):
        from mcp_lab.orchestrator import RunBusyError, work_queue

        def reject_second_worker():
            with self.assertRaisesRegex(RunBusyError, "already has a worker"):
                work_queue(once=True)
            return []

        with patch("mcp_lab.run_store.recoverable_runs", side_effect=reject_second_worker):
            self.assertEqual(work_queue(once=True), 0)
        self.assertEqual(work_queue(once=True), 0)

    def test_queue_skips_duplicate_blocked_ids_and_dispatches_fitting_run(self):
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        executed = []
        budget_calls = []

        def budgets(run):
            run_id = run["id"]
            budget_calls.append(run_id)
            return (2 * 1024**3, 1.0) if run_id == "blocked" else (512 * 1024**2, 1.0)

        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready(["blocked"] * 2048 + ["fits"])),
            patch("mcp_lab.orchestrator._run_budgets", side_effect=budgets),
            patch("mcp_lab.orchestrator.resume_run", side_effect=lambda run_id, *_a, **_k: (
                executed.append(run_id) or {"status": "verified"}
            )),
            patch("mcp_lab.broker.query_broker_capacity", return_value=None),
        ):
            capacity = ResourceReport(cpu_slots=1, memory_bytes=1024**3, disk_bytes=1024**3)
            self.assertEqual(work_queue(once=True, jobs=1, capacity=lambda: capacity), 0)

        self.assertEqual(executed, ["fits"])
        # Deferred runs reuse the immutable budget on the next cycle.
        self.assertEqual(budget_calls, ["blocked", "fits"])

    def test_queue_can_retry_runs_on_a_fresh_scan(self):
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        class EndOfScans(Exception):
            pass

        capacity = ResourceReport(cpu_slots=1, memory_bytes=1024**3, disk_bytes=1024**3)
        with (
            patch("mcp_lab.run_store.recoverable_runs", side_effect=[
                _ready(["retry-me"]), _ready(["retry-me"]), EndOfScans,
            ]),
            patch("mcp_lab.orchestrator.resume_run", side_effect=[
                {"status": "queued"}, {"status": "verified"},
            ]) as resume,
            patch("mcp_lab.broker.query_broker_capacity", return_value=None),
            patch("mcp_lab.orchestrator.time.sleep"),
            self.assertRaises(EndOfScans),
        ):
            work_queue(jobs=1, capacity=lambda: capacity)
        self.assertEqual([call.args[0] for call in resume.call_args_list], ["retry-me", "retry-me"])

    def test_dispatcher_limits_concurrency_to_capacity_and_refills(self):
        # One thread per actively running run; queued runs get none. The
        # capacity bounds concurrency and every run still completes.
        import time as _time

        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        state = {"active": 0, "peak": 0, "executed": []}
        lock = Lock()

        def resume(run_id, *_args, **_kwargs):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            _time.sleep(0.05)
            with lock:
                state["active"] -= 1
                state["executed"].append(run_id)
            return {"status": "verified"}

        capacity = ResourceReport(cpu_slots=2, memory_bytes=8 * 1024**3, disk_bytes=8 * 1024**3)
        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready([f"run-{i}" for i in range(6)])),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
        ):
            self.assertEqual(work_queue(once=True, capacity=lambda: capacity), 0)
        self.assertLessEqual(state["peak"], 2)
        self.assertEqual(state["peak"], 2)  # the capacity is actually used
        self.assertEqual(sorted(state["executed"]), [f"run-{i}" for i in range(6)])

    def test_auto_worker_refills_without_reading_the_tail_when_saturated(self):
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import RUN_DISK_BYTES, RUN_MEMORY_BYTES, RUN_PIDS_LIMIT, ResourceReport

        unit = RUN_MEMORY_BYTES // 4
        ample = ResourceReport(8, 32 * unit, 32 * RUN_DISK_BYTES)
        runs = [f"run-{i}" for i in range(16)]
        for resource, report, broker, width in (
            ("cpu", ResourceReport(1, ample.memory_bytes, ample.disk_bytes), {}, 4),
            ("memory", ResourceReport(8, 4 * unit, ample.disk_bytes), {}, 4),
            ("disk", ResourceReport(8, ample.memory_bytes, 4 * RUN_DISK_BYTES), {}, 4),
            ("unknown memory", ResourceReport(8, None, ample.disk_bytes), {}, 1),
            ("unknown cpu", ResourceReport(None, ample.memory_bytes, ample.disk_bytes), {}, 4),
            ("broker cpu", ample, {"cpus": 1}, 4),
            ("broker memory", ample, {"memory_bytes": 4 * unit}, 4),
            ("broker pids", ample, {"pids": 4 * RUN_PIDS_LIMIT}, 4),
            ("broker worker cap", ample, {"workers": 2}, 2),
        ):
            cycles = []

            def available():
                cycles.append([])
                return {"status": "ok", "available": {
                    "workers": None, "cpus": 8, "memory_bytes": 32 * unit,
                    "pids": 32 * RUN_PIDS_LIMIT, **broker,
                }}

            def budgets(run):
                cycles[-1].append(run["id"])
                return unit, 0.25

            with (
                self.subTest(resource=resource),
                patch("mcp_lab.run_store.recoverable_runs", return_value=_ready(runs)),
                patch("mcp_lab.orchestrator._run_budgets", side_effect=budgets),
                patch("mcp_lab.broker.query_broker_capacity", side_effect=available),
                patch("mcp_lab.orchestrator.resume_run", return_value={"status": "verified"}) as resume,
            ):
                self.assertEqual(work_queue(once=True, capacity=lambda: report), 0)
                self.assertEqual(cycles[0], runs[:width])
                self.assertEqual([rid for cycle in cycles for rid in cycle], runs)
                self.assertCountEqual([c.args[0] for c in resume.call_args_list], runs)

    def test_slow_starts_count_toward_hard_limits_not_twice_against_availability(self):
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import RUN_MEMORY_BYTES, RUN_PIDS_LIMIT, ResourceReport

        unit = RUN_MEMORY_BYTES // 4
        runs = ["held", "short", "refill", "tail"]
        report = ResourceReport(8, 32 * unit, 8 * 1024**3)
        for key, ceiling in (
            ("cpus", 0.5), ("memory_bytes", 2 * unit), ("pids", 2 * RUN_PIDS_LIMIT),
            ("workers", 2), ("already counted", 0.5),
        ):
            release = Event()
            cycles = []

            def available():
                # During staging the Broker still sees two free. Once it
                # accounts for the held run, one free must still mean one.
                cycles.append([])
                free = {"cpus": 8, "memory_bytes": 32 * unit,
                        "pids": 32 * RUN_PIDS_LIMIT, "workers": None}
                free["cpus" if key == "already counted" else key] = ceiling
                limits = {"max_total_" + k: free[k] for k in ("cpus", "memory_bytes", "pids")}
                limits["max_concurrent_workers"] = free["workers"] or 0
                if key == "already counted" and len(cycles) == 2:
                    free["cpus"] -= 0.25
                return {"status": "ok", "limits": limits, "available": free}

            def budgets(run):
                cycles[-1].append(run["id"])
                return unit, 0.25

            def resume(run_id, *_args, **_kwargs):
                if run_id == "held":
                    self.assertTrue(release.wait(5))
                elif run_id == "refill":
                    release.set()
                return {"status": "verified"}

            with (
                self.subTest(key=key),
                patch("mcp_lab.run_store.recoverable_runs", return_value=_ready(runs)),
                patch("mcp_lab.orchestrator._run_budgets", side_effect=budgets),
                patch("mcp_lab.broker.query_broker_capacity", side_effect=available),
                patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
            ):
                self.assertEqual(work_queue(once=True, capacity=lambda: report), 0)
                self.assertEqual([batch for batch in cycles if batch], [runs[:2], ["refill"], ["tail"]])

    def test_worker_refills_a_partial_budget_before_scanning_the_backlog(self):
        import threading
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import RUN_MEMORY_BYTES, ResourceReport

        runs = [f"run-{i}" for i in range(32)]
        counts = []
        start = threading.Thread.start

        def finish_first(thread):
            start(thread)
            if thread.name == "mcp-lab-run-run-0":
                thread.join(timeout=5)

        def capacity():
            counts.append(budget.call_count)
            return ResourceReport(1.5, 8 * 1024**3, 8 * 1024**3)

        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready(runs)),
            patch("mcp_lab.orchestrator._run_budgets", return_value=(RUN_MEMORY_BYTES, 1)) as budget,
            patch("mcp_lab.broker.query_broker_capacity", return_value=None),
            patch("mcp_lab.orchestrator.resume_run", return_value={"status": "verified"}) as resume,
            patch.object(threading.Thread, "start", finish_first),
        ):
            self.assertEqual(work_queue(once=True, capacity=capacity), 0)
        self.assertLessEqual(counts[1], 2)
        self.assertEqual([c.args[0] for c in resume.call_args_list], runs)

    def test_auto_worker_reserves_cpu_past_report_lag_and_backfills_smaller_job(self):
        from itertools import count
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        release = Event()
        completed = []

        def resume(run_id, *_args, **_kwargs):
            if run_id == "held":
                self.assertTrue(release.wait(5))
            elif run_id in {"wide", "small"}:
                completed.append(run_id)
                release.set()
            return {"status": "verified"}

        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=[
                {"id": name, "resource_cpus": 2 if name == "wide" else 1}
                for name in ("held", "short", "wide", "small")
            ]),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
            patch("mcp_lab.broker.query_broker_capacity", return_value=None),
            patch("mcp_lab.orchestrator.time.monotonic", side_effect=count(0, 10)),
        ):
            self.assertEqual(work_queue(once=True, capacity=lambda: ResourceReport(
                2, 8 * 1024**3, 8 * 1024**3)), 0)
        self.assertEqual(completed, ["small", "wide"])

    def test_once_returns_when_no_descriptors_are_available(self):
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready(["ready"])),
            patch("mcp_lab.resources.controller_fd_slots", return_value=0),
            patch("mcp_lab.broker.query_broker_capacity", return_value=None),
            patch("mcp_lab.orchestrator.resume_run") as resume,
            patch("mcp_lab.orchestrator.time.sleep", side_effect=AssertionError("busy wait")),
        ):
            self.assertEqual(work_queue(once=True, capacity=lambda: ResourceReport(
                4, 8 * 1024**3, 8 * 1024**3)), 0)
        resume.assert_not_called()

    def test_explicit_slot_count_is_a_desired_maximum_bounded_by_capacity(self):
        import time as _time

        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        def run_case(jobs, capacity, runs):
            state = {"active": 0, "peak": 0}
            lock = Lock()

            def resume(run_id, *_args, **_kwargs):
                with lock:
                    state["active"] += 1
                    state["peak"] = max(state["peak"], state["active"])
                _time.sleep(0.03)
                with lock:
                    state["active"] -= 1
                return {"status": "verified"}

            with (
                patch("mcp_lab.run_store.recoverable_runs", return_value=_ready(runs)),
                patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
            ):
                self.assertEqual(work_queue(once=True, jobs=jobs, capacity=lambda: capacity), 0)
            return state["peak"]

        small = ResourceReport(cpu_slots=1, memory_bytes=1024**3, disk_bytes=1024**3)
        large = ResourceReport(cpu_slots=4, memory_bytes=8 * 1024**3, disk_bytes=8 * 1024**3)
        # The operator maximum cannot exceed the available resources.
        self.assertEqual(run_case(2, small, ["a", "b"]), 1)
        # And the resources cannot exceed the operator maximum.
        self.assertEqual(run_case(1, large, ["a", "b"]), 1)

    def test_zero_capacity_admits_nothing_and_keeps_runs_queued(self):
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        executed = []

        def resume(run_id, *_args, **_kwargs):
            executed.append(run_id)
            return {"status": "verified"}

        exhausted = ResourceReport(cpu_slots=0, memory_bytes=0, disk_bytes=0)
        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready(["run-a", "run-b"])),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
        ):
            self.assertEqual(work_queue(once=True, capacity=lambda: exhausted), 0)
        self.assertEqual(executed, [])

    def test_once_returns_when_legacy_broker_has_no_available_slots(self):
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        capacity = ResourceReport(cpu_slots=4, memory_bytes=8 * 1024**3, disk_bytes=8 * 1024**3)
        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready(["run-a"])),
            patch("mcp_lab.orchestrator.resume_run") as resume,
            patch("mcp_lab.broker.query_broker_capacity", return_value={"status": "ok", "effective_worker_slots": 0}),
            patch("mcp_lab.orchestrator.time.sleep", side_effect=AssertionError("once must not wait")),
        ):
            self.assertEqual(work_queue(once=True, capacity=lambda: capacity), 0)
        resume.assert_not_called()

    def test_hard_impossible_queue_is_classified_without_worker(self):
        from mcp_lab.orchestrator import cancel_run, get_run, retry_run, work_queue
        from mcp_lab.resources import ResourceReport, RUN_PIDS_LIMIT

        for slots, resource, memory, cpus, pids in (
            (2, "CPU", 1024**3, 3.0, RUN_PIDS_LIMIT),
            (0, "memory", 5 * 1024**3, 1.0, RUN_PIDS_LIMIT),
            (0, "PID", 1024**3, 1.0, RUN_PIDS_LIMIT - 1),
        ):
            with self.subTest(resource=resource):
                run = start_run(
                    self.workspace, f"Impossible {resource}", ["/usr/bin/true"],
                    patch=self.patch, worker_image="fixture", queue=True,
                    resource_memory_bytes=memory, resource_cpus=cpus,
                )
                snapshot = {"status": "ok", "effective_worker_slots": slots,
                            "limits": {"max_total_cpus": 2, "max_total_memory_bytes": 4 * 1024**3,
                                       "max_total_pids": pids}}
                with (
                    patch("mcp_lab.broker.query_broker_capacity", return_value=snapshot),
                    patch("mcp_lab.orchestrator.resume_run") as resume,
                ):
                    self.assertEqual(work_queue(once=True, capacity=lambda: ResourceReport(
                        2, 4 * 1024**3, 8 * 1024**3)), 1)
                resume.assert_not_called()
                failed = get_run(run["id"])
                self.assertEqual(failed["status"], "failed")
                self.assertIn(resource, failed["error"])
                self.assertEqual(failed["attempts"], [])
                self.assertEqual(retry_run(run["id"])["status"], "queued")
                cancel_run(run["id"])

    def test_hard_impossible_snapshot_must_still_hold_under_run_lock(self):
        from mcp_lab.orchestrator import get_run, cancel_run, _fail_impossible_queued
        from mcp_lab.resources import RUN_PIDS_LIMIT

        run = start_run(self.workspace, "Stale resource report", ["/usr/bin/true"],
                        patch=self.patch, worker_image="fixture", queue=True,
                        resource_cpus=3.0)
        fits = {"status": "ok", "limits": {"max_total_cpus": 4, "max_total_memory_bytes": 8 * 1024**3,
                                            "max_total_pids": RUN_PIDS_LIMIT}}
        for snapshot in (None, {"status": "ok", "limits": {"max_total_cpus": 1}}, fits):
            with patch("mcp_lab.broker.query_broker_capacity", return_value=snapshot):
                self.assertFalse(_fail_impossible_queued(run["id"], snapshot))
                self.assertEqual(get_run(run["id"])["status"], "queued")
        cancel_run(run["id"])
        with patch("mcp_lab.broker.query_broker_capacity") as query:
            self.assertFalse(_fail_impossible_queued(run["id"], fits))
            query.assert_not_called()
        self.assertEqual(get_run(run["id"])["status"], "cancelled")

    def test_cancel_survives_a_lost_evidence_directory(self):
        """SQLite owns the run; a lost evidence directory must not strand it."""
        import shutil

        from mcp_lab.orchestrator import cancel_run, get_run, _directory

        run = start_run(self.workspace, "Lost evidence", ["/usr/bin/true"],
                        patch=self.patch, worker_image="fixture", queue=True)
        shutil.rmtree(_directory(run["id"]))
        self.assertEqual(cancel_run(run["id"])["status"], "cancelled")
        self.assertEqual(get_run(run["id"])["status"], "cancelled")
        self.assertEqual(cancel_run(run["id"])["status"], "cancelled")
        with self.assertRaisesRegex(ValueError, "unknown local run"):
            cancel_run("0" * 32)

    def test_unknown_resources_admit_one_run_at_a_time(self):
        import time as _time

        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        state = {"active": 0, "peak": 0, "executed": []}

        def resume(run_id, *_args, **_kwargs):
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
            _time.sleep(0.03)
            state["active"] -= 1
            state["executed"].append(run_id)
            return {"status": "verified"}

        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready([f"run-{i}" for i in range(4)])),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
        ):
            self.assertEqual(work_queue(once=True, capacity=lambda: ResourceReport(None, None, None)), 0)
        self.assertEqual(state["peak"], 1)
        self.assertEqual(sorted(state["executed"]), [f"run-{i}" for i in range(4)])

    def test_growing_capacity_resumes_dispatch_without_restart(self):
        # Starts with one slot; after the first run completes the capacity
        # grows and the remaining runs execute concurrently — the old
        # startup-sized pool could never do this.
        import time as _time

        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        narrow = ResourceReport(cpu_slots=1, memory_bytes=8 * 1024**3, disk_bytes=8 * 1024**3)
        wide = ResourceReport(cpu_slots=4, memory_bytes=8 * 1024**3, disk_bytes=8 * 1024**3)
        first_done = Event()
        state = {"active": 0, "peak": 0, "wave2_peak": 0, "executed": []}
        lock = Lock()

        def resume(run_id, *_args, **_kwargs):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
                if run_id != "run-0":
                    state["wave2_peak"] = max(state["wave2_peak"], state["active"])
            _time.sleep(0.25)
            with lock:
                state["active"] -= 1
                state["executed"].append(run_id)
            if run_id == "run-0":
                first_done.set()
            return {"status": "verified"}

        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready([f"run-{i}" for i in range(4)])),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
        ):
            result = work_queue(
                once=True, capacity=lambda: narrow if not first_done.is_set() else wide
            )
        self.assertEqual(result, 0)
        self.assertEqual(state["peak"], 3)
        self.assertEqual(state["wave2_peak"], 3)
        self.assertEqual(sorted(state["executed"]), [f"run-{i}" for i in range(4)])

    def test_per_run_memory_budget_gates_admission(self):
        import signal as signals

        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        capacity = ResourceReport(cpu_slots=8, memory_bytes=2 * 1024**3, disk_bytes=8 * 1024**3)
        budget = 1024**3 + 512 * 1024**2  # two 1.5 GiB runs
        pending = ["big-a", "big-b"]
        state = {"active": 0, "peak": 0, "executed": []}

        def resume(run_id, *_args, **_kwargs):
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
            if run_id in pending:  # a stale deferred entry may re-enter a completed run
                pending.remove(run_id)
            state["executed"].append(run_id)
            state["active"] -= 1
            return {"status": "verified"}

        def terminate_on_sleep(_seconds):
            os.kill(os.getpid(), signals.SIGTERM)

        with (
            patch("mcp_lab.run_store.recoverable_runs", side_effect=lambda: _ready(pending, resource_memory_bytes=budget)),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
            patch("mcp_lab.orchestrator.time.sleep", side_effect=terminate_on_sleep),
        ):
            self.assertEqual(work_queue(capacity=lambda: capacity), 0)
        # 2 GiB of memory admits one 1.5 GiB run at a time, never both, even
        # though eight CPU slots are available.
        self.assertEqual(state["peak"], 1)
        self.assertEqual(sorted(state["executed"]), ["big-a", "big-b"])

    def test_skip_and_continue_dispatches_small_runs_past_a_large_one(self):
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        capacity = ResourceReport(cpu_slots=8, memory_bytes=2 * 1024**3, disk_bytes=8 * 1024**3)
        executed = []

        def resume(run_id, *_args, **_kwargs):
            executed.append(run_id)
            return {"status": "verified"}

        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=[
                {"id": name, "resource_memory_bytes": 3 * 1024**3 if name == "big-a" else 1024**3}
                for name in ("big-a", "small-1", "small-2")
            ]),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
        ):
            self.assertEqual(work_queue(once=True, capacity=lambda: capacity), 0)
        # The large run that does not fit no longer blocks the queue behind it.
        self.assertEqual(sorted(executed), ["small-1", "small-2"])

    def test_repeated_skips_still_dispatch_the_large_run(self):
        import signal as signals

        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        narrow = ResourceReport(cpu_slots=4, memory_bytes=2 * 1024**3, disk_bytes=8 * 1024**3)
        wide = ResourceReport(cpu_slots=4, memory_bytes=4 * 1024**3, disk_bytes=8 * 1024**3)
        state = {"wide": False, "executed": []}

        def resume(run_id, *_args, **_kwargs):
            state["executed"].append(run_id)
            if run_id == "small-2":
                state["wide"] = True
            if run_id == "big-a":
                os.kill(os.getpid(), signals.SIGTERM)
            return {"status": "verified"}

        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=[
                {"id": name, "resource_memory_bytes": 3 * 1024**3 if name == "big-a" else 1024**3}
                for name in ("small-1", "small-2", "big-a")
            ]),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
        ):
            self.assertEqual(work_queue(capacity=lambda: wide if state["wide"] else narrow), 0)
        # big-a never fit the narrow capacity and was skipped without blocking
        # the queue; the deferred priority dispatched it once the wider report
        # allowed it, even though new small runs kept flowing.
        self.assertEqual(state["executed"][:2], ["small-1", "small-2"])
        self.assertIn("big-a", state["executed"])

    def test_reservation_expires_after_the_report_lag(self):
        import signal as signals

        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        capacity = ResourceReport(cpu_slots=2, memory_bytes=1500 * 1024**2, disk_bytes=8 * 1024**3)
        clock = {"now": 0.0}
        state = {"active": 0, "peak": 0, "executed": [], "release": None}
        state["release"] = Event()

        def resume(run_id, *_args, **_kwargs):
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
            state["executed"].append(run_id)
            if run_id == "run-1":
                # The report cannot yet reflect this container; jump the clock
                # past the bounded report lag while the run is still in flight.
                clock["now"] = 10.0
                state["release"].wait(timeout=5)
            if run_id == "run-2":
                state["release"].set()
            state["active"] -= 1
            return {"status": "verified"}

        def terminate_on_sleep(_seconds):
            os.kill(os.getpid(), signals.SIGTERM)

        scans = [["run-1", "run-2"], []]
        calls = {"n": 0}

        def recover():
            calls["n"] += 1
            return _ready(scans[min(calls["n"] - 1, len(scans) - 1)], resource_memory_bytes=1024**3)

        with (
            patch("mcp_lab.run_store.recoverable_runs", side_effect=recover),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
            patch("mcp_lab.orchestrator.time.monotonic", side_effect=lambda: clock["now"]),
            patch("mcp_lab.orchestrator.time.sleep", side_effect=terminate_on_sleep),
        ):
            self.assertEqual(work_queue(capacity=lambda: capacity), 0)
        # While run-1's reservation is fresh it is subtracted once; after the
        # bounded report lag the stale report is authoritative and run-2 is
        # admitted while run-1 is still in flight.
        self.assertGreaterEqual(state["peak"], 2)
        self.assertEqual(sorted(state["executed"]), ["run-1", "run-2"])

    def test_per_run_cpu_budget_gates_admission(self):
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        capacity = ResourceReport(cpu_slots=2, memory_bytes=8 * 1024**3, disk_bytes=8 * 1024**3)
        executed = []

        def resume(run_id, *_args, **_kwargs):
            executed.append(run_id)
            return {"status": "verified"}

        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=[
                {"id": name, "resource_cpus": 3 if name == "wide-a" else 1}
                for name in ("wide-a", "narrow-1", "narrow-2")
            ]),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
        ):
            self.assertEqual(work_queue(once=True, capacity=lambda: capacity), 0)
        # wide-a needs three of the two available slots and is skipped without
        # blocking the single-CPU runs behind it.
        self.assertEqual(sorted(executed), ["narrow-1", "narrow-2"])

    def test_worker_lock_releases_when_a_run_interrupts(self):
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        interruption = KeyboardInterrupt("worker interrupted")
        calls = {"n": 0}

        def resume(run_id, *_args, **_kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise interruption
            return {"status": "verified"}

        # One slot: run-b stays queued while run-a interrupts the first
        # coordinator.
        capacity = lambda: ResourceReport(cpu_slots=1, memory_bytes=8 * 1024**3, disk_bytes=8 * 1024**3)
        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready(["run-a", "run-b"])),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
        ):
            with self.assertRaises(KeyboardInterrupt):
                work_queue(once=True, capacity=capacity)
            # The worker lock released on the exception path: a new
            # coordinator acquires it and recovers the interrupted work.
            self.assertEqual(work_queue(once=True, capacity=capacity), 0)
        self.assertEqual(calls["n"], 3)

    def test_slot_count_validation_rejects_invalid_values(self):
        from mcp_lab.orchestrator import _validate_slot_count

        self.assertEqual(_validate_slot_count(0), 0)
        # No ceiling constant: any positive integer is a valid desired maximum.
        self.assertEqual(_validate_slot_count(257), 257)
        for bad in (-1, 2.5, True, "2", None):
            with self.assertRaises(ValueError):
                _validate_slot_count(bad)

    def test_shutdown_signal_stops_dispatch_and_drains_in_flight(self):
        import signal as signals

        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        executed = []

        def resume(run_id, *_args, **_kwargs):
            executed.append(run_id)
            if run_id == "run-a":
                # The signal lands while the first run is still in flight and
                # queued runs remain: dispatch must stop after this batch.
                os.kill(os.getpid(), signals.SIGTERM)
            return {"status": "verified"}

        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready(["run-a", "run-b", "run-c"])),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
        ):
            capacity = lambda: ResourceReport(cpu_slots=1, memory_bytes=1024**3, disk_bytes=1024**3)
            self.assertEqual(work_queue(capacity=capacity), 0)
        self.assertEqual(executed, ["run-a"])

    def test_shutdown_signal_also_stops_the_idle_loop(self):
        import signal as signals

        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        def terminate_on_sleep(_seconds):
            os.kill(os.getpid(), signals.SIGTERM)

        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=[]),
            patch("mcp_lab.orchestrator.time.sleep", side_effect=terminate_on_sleep),
        ):
            capacity = lambda: ResourceReport(cpu_slots=1, memory_bytes=1024**3, disk_bytes=1024**3)
            self.assertEqual(work_queue(capacity=capacity), 0)

    def test_idle_queue_skips_capacity_probes(self):
        import signal as signals
        from mcp_lab.orchestrator import work_queue

        def terminate_on_sleep(_seconds):
            os.kill(os.getpid(), signals.SIGTERM)

        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=[]),
            patch("mcp_lab.orchestrator.time.sleep", side_effect=terminate_on_sleep),
            patch("mcp_lab.broker.query_broker_capacity") as broker_probe,
        ):
            def unexpected_probe():
                self.fail("an empty queue should not probe resources")
            self.assertEqual(work_queue(capacity=unexpected_probe), 0)
        broker_probe.assert_not_called()

    def test_worker_once_returns_failure_for_a_failed_queued_check(self):
        _, queued = self.call(
            "start", "--workspace-id", self.workspace, "--request", "Update the value",
            "--patch", str(self.patch), "--worker-image", "fixture", "--queue",
            "--check", "/usr/local/bin/python", "-c", "raise SystemExit(4)",
        )
        from mcp_lab.resources import ResourceReport

        with (
            patch("mcp_lab.docker_worker.launch", return_value=SimpleNamespace(
                stdout="", stderr="", returncode=4,
            )),
            patch(
                "mcp_lab.orchestrator.report",
                return_value=ResourceReport(
                    cpu_slots=4, memory_bytes=4 * 1024**3, disk_bytes=4 * 1024**3
                ),
            ),
            redirect_stderr(StringIO()),
        ):
            self.assertEqual(main(["workflow", "worker", "--once"]), 1)
        self.assertEqual(self.call("status", queued["id"])[1]["status"], "failed")

    def test_start_run_accepts_a_per_run_memory_budget(self):
        run = start_run(
            self.workspace, "Update the value", ["/usr/local/bin/python", "-c", "print('ok')"],
            worker_image="fixture", queue=True, patch=self.patch,
            request_key="budget-0001", resource_memory_bytes=1024 * 1024,
        )
        self.assertEqual(run["resource_memory_bytes"], 1024 * 1024)
        with self.assertRaisesRegex(ValueError, "positive integer"):
            start_run(
                self.workspace, "Bad budget", ["/usr/local/bin/python"],
                worker_image="fixture", queue=True, patch=self.patch,
                request_key="budget-0002", resource_memory_bytes=0,
            )
        # The declared budget survives into the dispatcher's admission reads.
        from mcp_lab.orchestrator import _run_budgets

        self.assertEqual(_run_budgets(next(run_store.recoverable_runs()))[0], 1024 * 1024)

    def test_start_run_rejects_nonfinite_cpu_before_persisting(self):
        before = list((self.root / "state" / "runs").glob("*"))
        for invalid in (float("nan"), float("inf"), float("-inf"), True, 0, -1):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(ValueError, "positive finite"):
                    start_run(self.workspace, "Invalid CPU", ["/usr/bin/true"],
                              worker_image="fixture", queue=True, patch=self.patch,
                              resource_cpus=invalid)
        self.assertEqual(list((self.root / "state" / "runs").glob("*")), before)
        run = start_run(self.workspace, "Fractional CPU", ["/usr/bin/true"],
                        worker_image="fixture", queue=True, patch=self.patch,
                        resource_cpus=0.25)
        self.assertEqual(run["resource_cpus"], 0.25)

    def test_workflow_cli_rejects_nonfinite_cpu(self):
        for invalid in ("nan", "inf", "-inf"):
            with self.subTest(invalid=invalid):
                errors, output = StringIO(), StringIO()
                with redirect_stderr(errors), redirect_stdout(output):
                    code = main(["workflow", "start", "--workspace-id", self.workspace,
                                 "--request", "Invalid CPU", "--patch", str(self.patch),
                                 "--worker-image", "fixture", "--queue",
                                 "--resource-cpus=" + invalid, "--check", "/usr/bin/true"])
                self.assertEqual(code, 1)
                self.assertIn("positive finite", errors.getvalue())
                self.assertEqual(output.getvalue(), "")

    def test_workflow_start_cli_passes_the_resource_memory_budget(self):
        code, queued = self.call(
            "start", "--workspace-id", self.workspace, "--request", "CLI budget",
            "--patch", str(self.patch), "--worker-image", "fixture", "--queue",
            "--resource-memory-mb", "256",
            "--check", "/usr/local/bin/python", "-c", "print('ok')",
        )
        self.assertEqual(code, 0)
        status = self.call("status", queued["id"])[1]
        self.assertEqual(status["resource_memory_bytes"], 256 * 1024 * 1024)

    def test_successful_check_that_changes_tracked_files_is_rejected(self):
        run_id = self.start("from pathlib import Path; Path('value.txt').write_text('unexpected')")
        code, run = self.call("resume", run_id, "--patch", str(self.patch))
        self.assertEqual(code, 1)
        self.assertIn("candidate checkout changed", run["attempts"][0]["error"])
        self.assertNotIn("result_patch", run)

    def test_explicit_executor_can_read_request_and_emit_patch(self):
        executor = self.root / "mock-executor"
        executor.write_text(
            f"#!{sys.executable}\n"
            "from pathlib import Path\n"
            "import os\n"
            "request = Path(os.environ['MCP_LAB_REQUEST_FILE']).read_text()\n"
            "assert request.strip() == 'Update the value'\n"
            f"print({_PATCH!r}, end='')\n"
        )
        executor.chmod(0o700)
        code, run = self.call(
            "start", "--workspace-id", self.workspace, "--request", "Update the value", "--executor", str(executor),
            "--check", sys.executable, "-c", "from pathlib import Path; assert Path('value.txt').read_text().strip() == 'after'",
        )
        self.assertEqual(code, 0, run)
        self.assertEqual(Path(run["result_patch"]).read_text(), _PATCH)
        self.assertEqual(self.call("resume", run["id"], "--executor", str(executor)), (0, run))
        with redirect_stderr(StringIO()) as stderr:
            self.assertEqual(main(["workflow", "resume", run["id"], "--executor", sys.executable]), 1)
        self.assertIn("different candidate", stderr.getvalue())

    def test_queued_start_forwards_the_executor(self):
        # Regression: the CLI handler used to drop --executor from the
        # start_run call, so every --queue --executor submission failed with
        # "--queue requires --worker-image and exactly one patch or executor".
        code, queued = self.call(
            "start", "--workspace-id", self.workspace, "--request", "Update the value",
            "--worker-image", "fixture", "--queue", "--executor", "/opt/fixture",
            "--check", "/usr/local/bin/python", "-c", "print('checked')",
        )
        self.assertEqual((code, queued["status"]), (0, "queued"))
        self.assertEqual(queued["executor"], "/opt/fixture")

    def test_queued_start_forwards_the_request_key(self):
        # Regression: the CLI handler used to drop --request-key, so queued
        # submissions silently lost their dedup identity and a repeated
        # submission created a duplicate run instead of replaying.
        arguments = (
            "start", "--workspace-id", self.workspace, "--request", "Update the value",
            "--patch", str(self.patch), "--worker-image", "fixture", "--queue",
            "--request-key", "fixture-request-key",
            "--check", "/usr/local/bin/python", "-c", "print('checked')",
        )
        code, first = self.call(*arguments)
        self.assertEqual(code, 0, first)
        self.assertEqual(first["status"], "queued")
        code, replay = self.call(*arguments)
        self.assertEqual((code, replay["id"]), (0, first["id"]))

    def test_start_rejects_patch_and_executor_together(self):
        # The CLI parser already rejects the combination; this is the
        # defense-in-depth check for direct start_run callers (e.g. MCP tool
        # surfaces), so a stray awaiting_candidate run can never be persisted
        # before resume_run would reject it.
        from mcp_lab.orchestrator import start_run
        with self.assertRaisesRegex(ValueError, "choose either a patch or an executor"):
            start_run(
                self.workspace, "Update the value",
                [sys.executable, "-c", "print('checked')"],
                patch=self.patch, executor="/opt/fixture",
            )

    def test_a_conflicting_patch_fails_typed_and_the_run_stays_recoverable(self):
        # Qualification (brief §10 "Git-конфликты"): a candidate patch that
        # does not apply to the recorded base fails the attempt with the
        # Git error, leaves the original worktree untouched, and the run
        # stays recoverable with a correct candidate patch.
        run_id = self.start("print('checked')")
        conflicting = self.root / "conflicting.patch"
        conflicting.write_text(
            "diff --git a/value.txt b/value.txt\n"
            "--- a/value.txt\n"
            "+++ b/value.txt\n"
            "@@ -1 +1 @@\n"
            "-wrong-context\n"
            "+after\n",
        )
        code, run = self.call("resume", run_id, "--patch", str(conflicting))
        self.assertEqual(code, 1)
        self.assertEqual(run["status"], "failed")
        self.assertIn("patch does not apply", run["attempts"][-1]["error"])
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual((self.repo / "value.txt").read_text(), "before\n")
        code, result = self.call("resume", run_id, "--patch", str(self.patch))
        self.assertEqual(code, 0, result)
        self.assertEqual(result["status"], "verified")

    def test_crashed_review_keeps_logs_and_discards_checkout(self):
        from mcp_lab.backup import create_backup, verify_backup
        from mcp_lab.state import WORKFLOW_SCRATCH

        run_id, verified = self.verified()
        reviewer = self.reviewer("approved")
        script = """
import os
import signal
import sys
from unittest.mock import patch
from mcp_lab import orchestrator

write = orchestrator._write
def crash_after_output(path, content):
    write(path, content)
    if path.name == "review.stdout.txt":
        os.kill(os.getpid(), signal.SIGKILL)

with patch.object(orchestrator, "_write", side_effect=crash_after_output):
    orchestrator.review_run(sys.argv[1], sys.argv[2])
"""
        state = self.root / "state"
        scratch = state / WORKFLOW_SCRATCH / run_id
        for recovery in ("backup", "retry"):
            with self.subTest(recovery=recovery):
                result = subprocess.run(
                    [sys.executable, "-c", script, run_id, reviewer], check=False, timeout=15,
                )
                self.assertEqual(result.returncode, -9)
                interrupted = self.call("status", run_id)[1]
                self.assertEqual(interrupted["review"]["decision"], "running")
                self.assertEqual(interrupted["result_sha256"], verified["result_sha256"])
                output = Path(interrupted["review"]["directory"]) / "review.stdout.txt"
                self.assertTrue(output.is_file())
                self.assertTrue((scratch / "checkout" / ".git").is_dir())
                (scratch / "abandoned").touch()

                if recovery == "backup":
                    bundle = create_backup(self.root / "backup")
                    files = verify_backup(bundle)["files"]
                    self.assertIn(output.relative_to(state).as_posix(), files)
                    self.assertFalse(any("checkout" in name for name in files))
                else:
                    code, reviewed = self.call("review", run_id, "--reviewer", reviewer)
                    self.assertEqual(code, 0)
                    self.assertEqual(reviewed["review"]["decision"], "approved")
                self.assertFalse(scratch.exists())
                self.assertTrue(output.is_file())

    def test_independent_review_is_bound_to_the_tree_and_revision_requires_fresh_review(self):
        run_id, initial = self.verified()
        with patch.dict(os.environ, {"GH_TOKEN": "fixture"}):
            code, rejected = self.call("review", run_id, "--reviewer", self.reviewer("changes_requested"))
        self.assertEqual(code, 1)
        self.assertEqual(rejected["review"]["decision"], "changes_requested")
        self.assertEqual(rejected["review"]["verified_tree"], initial["attempts"][0]["verified_tree"])
        self.assertNotEqual(
            Path(rejected["review"]["directory"]),
            Path(initial["attempts"][0]["directory"]),
        )
        self.assertEqual(list(Path(rejected["review"]["directory"]).glob("checkout-*")), [])
        self.patch.write_text(_PATCH.replace("+after", "+revised"))
        code, revised = self.call("resume", run_id, "--patch", str(self.patch))
        self.assertEqual(code, 0, revised)
        self.assertNotIn("review", revised)
        self.assertNotEqual(revised["attempts"][-1]["verified_tree"], initial["attempts"][0]["verified_tree"])

    def test_publish_requires_confirmation_and_review_before_using_github(self):
        run_id, _ = self.verified()
        with patch("mcp_lab.delivery._github") as github, redirect_stderr(StringIO()) as stderr:
            self.assertEqual(main(["workflow", "publish", run_id, "--repo", "Owner/Project", "--base", "main"]), 1)
            self.assertIn("pass --confirm", stderr.getvalue())
            self.assertEqual(main(["workflow", "publish", run_id, "--repo", "Owner/Project", "--base", "main", "--confirm"]), 1)
            self.assertIn("approved independent review", stderr.getvalue())
        github.assert_not_called()

    def test_publish_retries_without_replacing_branch_or_duplicating_draft(self):
        run_id, run = self.verified()
        references = {"beads_task": "mcplab-abc", "spec_change": "recover-local-runs"}
        run_store.save(dict(run, **references))
        code, reviewed = self.call("review", run_id, "--reviewer", self.reviewer("approved"))
        self.assertEqual(code, 0, reviewed)
        remote = self.root / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        self.git("push", str(remote), "HEAD:refs/heads/main")
        duplicate, duplicate_run = self.verified()
        run_store.save(dict(duplicate_run, **references))
        self.assertEqual(self.call("review", duplicate, "--reviewer", self.reviewer("approved"))[0], 0)
        pushes = []
        requests = []
        created = []

        def git_proxy(cwd, home, *args, environment=None):
            if args[0] in {"push", "ls-remote"}:
                args = tuple(str(remote) if argument == "https://github.com/owner/project.git" else argument for argument in args)
                if args[0] == "push":
                    pushes.append(args)
                return _git(cwd, home, *args)
            return _git(cwd, home, *args, environment=environment)

        def github(gh, home, environment, *args):
            if args[1] == "GET":
                return created
            requests.append(json.loads(Path(args[-1]).read_text()))
            branch = requests[-1]["head"]
            head = subprocess.check_output(["git", "-C", str(remote), "rev-parse", branch], text=True).strip()
            created.append({
                "draft": True, "number": 42, "html_url": "https://github.com/Owner/Project/pull/42",
                "head": {"ref": branch, "sha": head, "repo": {"full_name": "Owner/Project"}},
                "base": {"ref": "main", "repo": {"full_name": "Owner/Project"}},
            })
            raise RuntimeError("connection interrupted after creating the draft")

        with (
            patch("mcp_lab.delivery.shutil", SimpleNamespace(which=lambda name: sys.executable)),
            patch("mcp_lab.delivery._git", side_effect=git_proxy),
            patch("mcp_lab.delivery._github", side_effect=github),
        ):
            arguments = ["workflow", "publish", run_id, "--repo", "Owner/Project", "--base", "main", "--confirm"]
            with redirect_stderr(StringIO()):
                self.assertEqual(main(arguments), 1)
            pending_pr = created.pop()
            pending_code, pending = self.call("reconcile", run_id)
            self.assertEqual(pending_code, 1)
            self.assertNotIn("pull_request", pending["delivery"])
            self.assertEqual(
                next(row for row in run_store.recent_runs(20) if row["id"] == run_id)["delivery_status"],
                "pending",
            )
            created.append(pending_pr)
            expected_head = pending_pr["head"]["sha"]
            pending_pr["head"]["sha"] = "0" * len(expected_head)
            with redirect_stderr(StringIO()) as stderr:
                self.assertEqual(main(["workflow", "reconcile", run_id]), 1)
            self.assertIn("different commit", stderr.getvalue())
            pending_pr["head"]["sha"] = expected_head
            code, published = self.call("reconcile", run_id)
            duplicate_code, duplicate_result = self.call("publish", duplicate, *arguments[3:])
        self.assertEqual(code, 0)
        self.assertEqual(
            next(row for row in run_store.recent_runs(20) if row["id"] == run_id)["delivery_status"],
            "published",
        )
        self.assertEqual(published["delivery"]["pull_request"], {
            "url": "https://github.com/Owner/Project/pull/42", "number": 42, "draft": True,
        })
        self.assertEqual(duplicate_code, 0)
        self.assertEqual(duplicate_result["delivery"]["commit"], published["delivery"]["commit"])
        self.assertEqual(duplicate_result["delivery"]["pull_request"], published["delivery"]["pull_request"])
        self.assertEqual(len(pushes), 1)
        self.assertEqual(len(requests), 1)
        self.assertTrue(requests[0]["draft"])
        self.assertIn("Beads task: `mcplab-abc`", requests[0]["body"])
        self.assertIn("OpenSpec change: `recover-local-runs`", requests[0]["body"])
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)

    def test_publish_refuses_a_moved_base_or_a_conflicting_branch(self):
        for conflict in ("base", "head"):
            with self.subTest(conflict=conflict):
                run_id, _ = self.verified()
                code, reviewed = self.call("review", run_id, "--reviewer", self.reviewer("approved"))
                self.assertEqual(code, 0, reviewed)
                other = "a" * 40
                def remote(_checkout, _home, _environment, _url, base, branch):
                    if conflict == "base":
                        return {f"refs/heads/{base}": other}
                    return {f"refs/heads/{base}": self.base, f"refs/heads/{branch}": other}
                with (
                    patch("mcp_lab.delivery.shutil", SimpleNamespace(which=lambda name: sys.executable)),
                    patch("mcp_lab.delivery._git", side_effect=_git) as git,
                    patch("mcp_lab.delivery._github", return_value=[]) as github,
                    patch("mcp_lab.delivery._remote_heads", side_effect=remote),
                    redirect_stderr(StringIO()) as stderr,
                ):
                    self.assertEqual(main(["workflow", "publish", run_id, "--repo", "Owner/Project", "--base", "main", "--confirm"]), 1)
                self.assertIn("base branch moved" if conflict == "base" else "different commit", stderr.getvalue())
                self.assertTrue(all(call.args[2] != "push" for call in git.call_args_list))
                self.assertTrue(all("POST" not in call.args for call in github.call_args_list))

    def test_admission_refusal_defers_run_instead_of_failing(self):
        # A broker admission refusal must defer the run (bounded backoff) rather
        # than consume an attempt or permanently fail it.
        from mcp_lab.broker import BrokerError
        from mcp_lab.orchestrator import resume_run

        run_id = self.start("print('checked')")
        with patch("mcp_lab.orchestrator._verify", side_effect=BrokerError(
            "the worker PIDs budget would exceed the broker total", code="admission"
        )):
            result = resume_run(run_id, self.patch, None)
        self.assertEqual(result["status"], "queued")
        self.assertIn("dispatch_wait", result)
        self.assertEqual(result["dispatch_wait"]["reason"], "broker_admission")
        self.assertIsInstance(result["dispatch_wait"]["retry_after"], int)
        # The attempt was rolled back: the run has no attempts after deferral.
        self.assertEqual(len(result["attempts"]), 0)
        # A second refusal defers again without accumulating attempts.
        with patch("mcp_lab.orchestrator._verify", side_effect=BrokerError(
            "refused again", code="admission"
        )):
            result2 = resume_run(run_id, self.patch, None)
        self.assertEqual(result2["status"], "queued")
        self.assertEqual(len(result2["attempts"]), 0)
        self.assertEqual(result2["dispatch_wait"]["reason"], "broker_admission")

    def test_dispatch_fractional_workers_beyond_standard_slot_count(self):
        import threading
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        gate = threading.Barrier(8, timeout=5)
        completed = []
        def resume(run_id, *_args, **_kwargs):
            gate.wait()
            completed.append(run_id)
            return {"status": "verified"}

        snapshot = {"status": "ok", "effective_worker_slots": 2, "available": {
            "workers": 8, "cpus": 2, "memory_bytes": 1024**3, "pids": 512,
        }}
        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready(
                [f"run-{i}" for i in range(8)], resource_memory_bytes=128 * 1024**2, resource_cpus=0.25,
            )),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
            patch("mcp_lab.broker.query_broker_capacity", return_value=snapshot),
        ):
            self.assertEqual(work_queue(once=True, jobs=8,
                             capacity=lambda: ResourceReport(8, 8 * 1024**3, 8 * 1024**3)), 0)
        self.assertEqual(len(set(completed)), 8)

    def test_fractional_workers_use_exact_broker_budgets(self):
        from mcp_lab.orchestrator import _broker_dispatch_budget
        snapshot = {"status": "ok", "effective_worker_slots": 16, "available": {
            "workers": 64, "cpus": 16, "memory_bytes": 8 * 1024**3, "pids": 4096,
        }}
        self.assertEqual(_broker_dispatch_budget(snapshot), (64, 16, 8 * 1024**3))
        snapshot["available"]["workers"] = None
        self.assertEqual(_broker_dispatch_budget(snapshot), (64, 16, 8 * 1024**3))
        snapshot["available"]["pids"] = 1024
        self.assertEqual(_broker_dispatch_budget(snapshot)[0], 16)
        snapshot["available"]["cpus"] = float("nan")
        self.assertIsNone(_broker_dispatch_budget(snapshot))
        self.assertIsNone(_broker_dispatch_budget({"effective_worker_slots": 16}))

    def test_work_queue_uses_broker_capacity_per_cycle(self):
        """Verify the coordinator dispatches up to broker_slots NEW workers per
        cycle, not limited by total active count. The broker's effective_worker_slots
        already accounts for the coordinator's own reservations."""
        import threading
        import time as _time

        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        # Gate: workers block until released, allowing the coordinator to
        # dispatch multiple cycles deterministically.
        gate = threading.Event()
        state = {"active": 0, "peak": 0, "dispatched": []}
        lock = Lock()

        def resume(run_id, *_args, **_kwargs):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
                state["dispatched"].append(run_id)
            gate.wait(timeout=5)  # Block until released
            with lock:
                state["active"] -= 1
            return {"status": "verified"}

        capacity = ResourceReport(cpu_slots=8, memory_bytes=8 * 1024**3, disk_bytes=8 * 1024**3)
        # Broker consistently reports 2 available slots per cycle
        broker_snapshot = {"status": "ok", "effective_worker_slots": 2}

        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready([f"run-{i}" for i in range(6)])),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
            patch("mcp_lab.broker.query_broker_capacity", return_value=broker_snapshot),
        ):
            result_holder = []

            def run_wq():
                result_holder.append(work_queue(once=True, capacity=lambda: capacity))

            wq_thread = threading.Thread(target=run_wq)
            wq_thread.start()

            # Wait for first cycle to dispatch (2 workers blocked on gate)
            _time.sleep(0.3)
            with lock:
                first_cycle_count = len(state["dispatched"])
            # Should have dispatched exactly 2 (broker_slots per cycle)
            self.assertEqual(first_cycle_count, 2, "First cycle should dispatch broker_slots workers")

            # Release the gate to let workers complete
            gate.set()
            wq_thread.join(timeout=10)

        # All 6 runs should complete successfully
        self.assertEqual(result_holder, [0])
        with lock:
            self.assertEqual(len(state["dispatched"]), 6, "All runs should be dispatched")
            self.assertGreaterEqual(state["peak"], 2, "Should use at least broker_slots capacity")

    def test_work_queue_continuous_dispatches_all_runs(self):
        """Verify that with broker_slots=2 and 8 queued runs, the coordinator
        dispatches ALL runs across multiple cycles (not just 2 total). This
        proves the per-cycle dispatch counter works correctly: each cycle
        dispatches up to broker_slots NEW workers regardless of how many are
        already active from previous cycles."""
        import time as _time

        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        state = {"active": 0, "peak": 0, "dispatched": []}
        lock = Lock()

        def resume(run_id, *_args, **_kwargs):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
                state["dispatched"].append(run_id)
            _time.sleep(0.01)  # Brief execution to allow overlap
            with lock:
                state["active"] -= 1
            return {"status": "verified"}

        capacity = ResourceReport(cpu_slots=8, memory_bytes=8 * 1024**3, disk_bytes=8 * 1024**3)
        broker_snapshot = {"status": "ok", "effective_worker_slots": 2}

        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready([f"run-{i}" for i in range(8)])),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
            patch("mcp_lab.broker.query_broker_capacity", return_value=broker_snapshot),
        ):
            result = work_queue(once=True, capacity=lambda: capacity)

        self.assertEqual(result, 0, "All runs should complete successfully")
        with lock:
            # CRITICAL: all 8 runs must be dispatched, not just 2.
            # The old bug (len(active) >= broker_slots) would stop after 2.
            self.assertEqual(len(state["dispatched"]), 8,
                             "All 8 runs should be dispatched across multiple cycles")
            # Peak should be >= 2 (efficient use of broker_slots per cycle)
            self.assertGreaterEqual(state["peak"], 2,
                                    "Should use at least broker_slots capacity per cycle")
            # Peak should not be absurdly high (broker bounds it)
            self.assertLess(state["peak"], 8,
                            "Broker should bound concurrency below total queue size")

    def test_work_queue_no_oversubscription_with_broker(self):
        """Verify the coordinator never dispatches more than broker_slots per
        cycle, even when host resources would allow more."""
        import threading
        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        # A constant snapshot grants three *new* slots on every poll. Count
        # starts at dispatch time, independent of OS thread scheduling.
        cycles = []
        start = threading.Thread.start

        def capacity_snapshot():
            cycles.append([])
            return {"status": "ok", "effective_worker_slots": 3}

        def track_start(thread):
            if thread.name.startswith("mcp-lab-run-"):
                cycles[-1].append(thread.name)
            return start(thread)

        report = ResourceReport(cpu_slots=16, memory_bytes=16 * 1024**3, disk_bytes=16 * 1024**3)
        runs = [f"run-{i}" for i in range(9)]
        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready(runs)),
            patch("mcp_lab.orchestrator.resume_run", return_value={"status": "verified"}) as resume,
            patch("mcp_lab.broker.query_broker_capacity", side_effect=capacity_snapshot),
            patch.object(threading.Thread, "start", track_start),
        ):
            self.assertEqual(work_queue(once=True, capacity=lambda: report), 0)

        self.assertEqual(max(map(len, cycles)), 3)
        self.assertCountEqual([call.args[0] for call in resume.call_args_list], runs)

    def test_work_queue_falls_back_to_host_capacity_when_broker_unavailable(self):
        # When the broker is unreachable, the coordinator falls back to host
        # capacity alone and still dispatches runs.
        import time as _time

        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        state = {"active": 0, "peak": 0, "executed": []}
        lock = Lock()

        def resume(run_id, *_args, **_kwargs):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            _time.sleep(0.03)
            with lock:
                state["active"] -= 1
                state["executed"].append(run_id)
            return {"status": "verified"}

        capacity = ResourceReport(cpu_slots=2, memory_bytes=8 * 1024**3, disk_bytes=8 * 1024**3)
        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready([f"run-{i}" for i in range(4)])),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
            patch("mcp_lab.broker.query_broker_capacity", return_value=None),
        ):
            self.assertEqual(work_queue(once=True, capacity=lambda: capacity), 0)
        self.assertLessEqual(state["peak"], 2)
        # Exact peak concurrency varies with thread scheduling under full-suite
        # load; the bound above and the executed assertion below are the guarantees.
        self.assertEqual(sorted(state["executed"]), [f"run-{i}" for i in range(4)])

    def test_work_queue_falls_back_when_broker_does_not_report_capacity(self):
        # A pre-capacity broker returns health as {"status": "ok"} without
        # effective_worker_slots. The coordinator must NOT treat this as zero
        # capacity; it falls back to host-derived capacity and dispatches runs.
        import time as _time

        from mcp_lab.orchestrator import work_queue
        from mcp_lab.resources import ResourceReport

        state = {"active": 0, "peak": 0, "executed": []}
        lock = Lock()

        def resume(run_id, *_args, **_kwargs):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            _time.sleep(0.03)
            with lock:
                state["active"] -= 1
                state["executed"].append(run_id)
            return {"status": "verified"}

        capacity = ResourceReport(cpu_slots=2, memory_bytes=8 * 1024**3, disk_bytes=8 * 1024**3)
        old_broker_health = {"status": "ok"}  # no effective_worker_slots key
        with (
            patch("mcp_lab.run_store.recoverable_runs", return_value=_ready([f"run-{i}" for i in range(4)])),
            patch("mcp_lab.orchestrator.resume_run", side_effect=resume),
            patch("mcp_lab.broker.query_broker_capacity", return_value=old_broker_health),
        ):
            self.assertEqual(work_queue(once=True, capacity=lambda: capacity), 0)
        self.assertLessEqual(state["peak"], 2)
        self.assertGreaterEqual(state["peak"], 1)  # runs dispatched, not zeroed out
        self.assertEqual(sorted(state["executed"]), [f"run-{i}" for i in range(4)])

    def test_resource_impossible_fails_immediately_without_retry(self):
        """A resource_impossible error must fail immediately without retrying."""
        from mcp_lab.broker import BrokerError
        from mcp_lab.orchestrator import resume_run

        run_id = self.start("print('checked')")
        # Simulate the broker refusing with resource_impossible (hard failure)
        with patch("mcp_lab.orchestrator._verify", side_effect=BrokerError(
            "the worker requests 100.0 CPUs but the broker's maximum is 8.0 CPUs — this request can never be satisfied",
            code="resource_impossible"
        )):
            result = resume_run(run_id, self.patch, None)
        # Must fail immediately, not defer or retry
        self.assertEqual(result["status"], "failed")
        self.assertIn("resource request is impossible", result["error"])
        self.assertIn("can never be satisfied", result["error"])
        # No dispatch_wait should be present (no retry scheduled)
        self.assertNotIn("dispatch_wait", result)
        # The attempt was rolled back
        self.assertEqual(len(result["attempts"]), 0)

    def test_beads_wait_must_not_revert_a_deferred_replacement_patch(self):
        from mcp_lab.broker import BrokerError
        from mcp_lab.orchestrator import resume_run

        queued = start_run(
            self.workspace, "Update value", ["/usr/local/bin/python"], worker_image="fixture",
            queue=True, patch=self.patch, beads_task="mcplab-abc", beads_root=self.root,
        )
        run_id = queued["id"]
        replacement = _PATCH.replace("+after", "+replacement").encode()
        with (
            patch("mcp_lab.beads.is_ready", side_effect=[True, True, True, False, True]),
            patch("mcp_lab.docker_worker.launch", side_effect=[
                SimpleNamespace(stdout="", stderr="", returncode=1),
                BrokerError("busy", code="admission"),
                BrokerError("still busy", code="admission"),
                SimpleNamespace(stdout="", stderr="", returncode=0),
            ]),
        ):
            self.assertEqual(resume_run(run_id, None, None, recover=True)["status"], "failed")
            resume_run(run_id, None, None, patch_content=replacement)
            deferred = resume_run(run_id, None, None, recover=True)
            waiting = resume_run(run_id, None, None, recover=True)
            self.assertEqual(waiting["dispatch_wait"]["reason"], "beads_not_ready")
            verified = resume_run(run_id, None, None, recover=True)
        self.assertEqual(verified["status"], "verified")
        self.assertEqual(Path(verified["result_patch"]).read_bytes(), replacement)
        self.assertEqual(deferred["dispatch_wait"]["retry_count"], 2)
        self.assertEqual([a["status"] for a in verified["attempts"]], ["failed", "verified"])
        self.assertNotIn("dispatch_wait", verified)

    def test_impossible_resource_preserves_inline_patch_for_explicit_retry(self):
        from mcp_lab.broker import BrokerError
        from mcp_lab.orchestrator import resume_run

        run_id = start_run(self.workspace, "Update value", ["/usr/bin/true"], worker_image="fixture")["id"]
        with patch("mcp_lab.docker_worker.launch", side_effect=BrokerError("limit", code="resource_impossible")):
            failed = resume_run(run_id, None, None, patch_content=_PATCH.encode())
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["attempts"], [])
        self.assertNotIn("dispatch_wait", failed)
        self.assertEqual(self.call("retry", run_id)[1]["status"], "queued")
        with patch("mcp_lab.docker_worker.launch", return_value=SimpleNamespace(stdout="", stderr="", returncode=0)):
            self.assertEqual(main(["workflow", "worker", "--once"]), 0)
        verified = self.call("status", run_id)[1]
        self.assertEqual(Path(verified["result_patch"]).read_text(), _PATCH)

    def test_refused_check_reuses_the_patch_already_emitted_by_the_executor(self):
        from mcp_lab.broker import BrokerError
        from mcp_lab.orchestrator import resume_run

        run_id = start_run(
            self.workspace, "Update value", ["/usr/bin/true"], worker_image="fixture",
            queue=True, executor="/opt/executor",
        )["id"]
        with patch("mcp_lab.docker_worker.launch", side_effect=[
            SimpleNamespace(stdout=_PATCH, stderr="", returncode=0),
            BrokerError("busy", code="admission"),
            SimpleNamespace(stdout="", stderr="", returncode=0),
        ]) as launch:
            self.assertEqual(resume_run(run_id, None, None, recover=True)["status"], "queued")
            result = resume_run(run_id, None, None, recover=True)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(Path(result["result_patch"]).read_text(), _PATCH)
        self.assertEqual(
            [c.args[1] for c in launch.call_args_list],
            [["/opt/executor"], ["/usr/bin/true"], ["/usr/bin/true"]],
        )

    def test_interruption_before_deferral_commit_keeps_running_attempt_input(self):
        from mcp_lab.broker import BrokerError
        from mcp_lab.orchestrator import resume_run

        run_id = self.start("print('checked')")
        save = run_store.save

        def interrupt(run):
            if run["status"] == "queued":
                raise KeyboardInterrupt
            save(run)

        with (
            patch("mcp_lab.orchestrator._verify", side_effect=BrokerError("busy", code="admission")),
            patch.object(run_store, "save", side_effect=interrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            resume_run(run_id, self.patch, None)
        self.assertEqual(self.call("status", run_id)[1]["status"], "running")
        resumed = resume_run(run_id, None, None, recover=True)
        self.assertEqual(resumed["status"], "verified")
        self.assertEqual(Path(resumed["result_patch"]).read_text(), _PATCH)

    def test_temporary_admission_refusal_preserves_candidate_and_stays_queued(self):
        from mcp_lab.broker import BrokerError
        from mcp_lab.orchestrator import resume_run

        run_id = self.start("print('checked')")
        with patch("mcp_lab.orchestrator._verify", side_effect=BrokerError(
            "temporary resource pressure", code="admission"
        )):
            result = resume_run(run_id, self.patch, None)
            self.assertEqual(result["status"], "queued")
            for _ in range(10):
                # Recovery uses the exact saved patch without resubmitting it.
                result = resume_run(run_id, None, None, recover=True)
                self.assertEqual(result["status"], "queued")
                self.assertEqual(result["attempts"], [])
            self.assertEqual(result["dispatch_wait"]["retry_count"], 11)
            self.assertEqual(result["dispatch_wait"]["reason"], "broker_admission")
        # A later admitted attempt can actually apply and verify the same patch.
        result = resume_run(run_id, None, None, recover=True)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(len(result["attempts"]), 1)
        self.assertNotIn("dispatch_wait", result)

    def test_queue_waits_for_a_busy_maintenance_barrier(self):
        """A backup or store migration must not end the queue or report it drained."""
        from mcp_lab.orchestrator import StateBusy, work_queue
        from mcp_lab.resources import ResourceReport

        attempts = iter([StateBusy("MCP Lab state is busy"), StateBusy("MCP Lab state is busy"), iter(_ready(["run-1"]))])

        def scan():
            value = next(attempts)
            if isinstance(value, StateBusy):
                raise value
            return value

        executed: list[str] = []
        with (
            patch("mcp_lab.run_store.recoverable_runs", side_effect=scan),
            patch("mcp_lab.orchestrator.resume_run", side_effect=lambda run_id, *_a, **_k: (
                executed.append(run_id) or {"status": "verified"}
            )),
            patch("mcp_lab.broker.query_broker_capacity", return_value=None),
            patch("mcp_lab.orchestrator.time.sleep") as sleeps,
        ):
            capacity = ResourceReport(cpu_slots=1, memory_bytes=1024 ** 3, disk_bytes=1024 ** 3)
            self.assertEqual(work_queue(once=True, jobs=1, capacity=lambda: capacity), 0)

        # Two busy cycles waited instead of returning an empty drain.
        self.assertGreaterEqual(sleeps.call_count, 2)
        self.assertEqual(executed, ["run-1"])

    def test_one_shot_queue_gives_up_after_bounded_busy_waits(self):
        from mcp_lab.orchestrator import StateBusy, work_queue

        def scan():
            raise StateBusy("MCP Lab state is busy")

        with (
            patch("mcp_lab.run_store.recoverable_runs", side_effect=scan),
            patch("mcp_lab.orchestrator.time.sleep"),
            redirect_stderr(StringIO()),
        ):
            with self.assertRaises(StateBusy):
                work_queue(once=True)
