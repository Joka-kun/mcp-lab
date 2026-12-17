"""Replay in-process Python BrokerService receipts through the Rust supervisor.

Uses the project's private disposable Git fixture. Docker launch and removal
are fakes. Never invokes a check or uses a live registry. Rust replays sanitized receipts
through a private test-only Unix socket, never the live Broker.
"""

import json
import os
import subprocess
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "tests"))

import test_broker
from mcp_lab import broker
from mcp_lab._process import ProcessResult

FIELDS = {"worker_id", "state", "exit_code", "duplicate", "cancelled"}


def key(attempt):
    return f"{10:032x}:{attempt:032x}:check"


class Traces(test_broker._BrokerTestCase):
    def setUp(self):
        super().setUp()
        # Even the Docker identity probe and removal are replaced here.
        self.enterContext(patch.object(broker.BrokerService, "_docker_cli",
                                       side_effect=broker.BrokerError("fixture has no Docker")))
        self.remove = self.enterContext(patch.object(broker.BrokerService, "_remove_container"))
        config = replace(self.config, allowed_peer_uids=(os.getuid(),),
                         docker_endpoint=f"unix://{self.root}/unused.sock",
                         max_concurrent_workers=1, max_total_cpus=1.0)
        self.service = broker.BrokerService(config)
        self.addCleanup(self.service.close)
        self.traces = {}

    def record(self, attempt, op="worker.start", *, worker_id=None, lost=False, cpus=1):
        lookup = ({"idempotency_key": key(attempt)} if worker_id is None
                  else {"worker_id": worker_id})
        request = {"operation": op, **lookup}
        if op == "worker.start":
            # The fixture has one fixed, mocked check. Never accept argv,
            # images, paths or additional arguments from the trace.
            request = self.start_request(**lookup)
            request["limits"]["cpus"] = cpus
        try:
            raw = self.service.handle(request, peer_uid=os.getuid(), peer_pid=os.getpid())
            observed = {k: v for k, v in raw.items() if k in FIELDS}
        except broker.BrokerError as error:
            observed = {"error": error.code}
        if lost:
            self.assertEqual(observed["state"], "done")
        return {"operation": op, "lookup": lookup, "reply": None if lost else observed}

    def test_isolated_broker_decisions(self):
        first = self.record(1)
        repeated = self.record(1)
        self.assertEqual(len(self.launches), 1)
        self.assertTrue(repeated["reply"]["duplicate"])
        self.assertEqual(repeated["reply"]["worker_id"], first["reply"]["worker_id"])
        self.traces.update(success=[first], cached=[repeated])
        for attempt, case, code in [(2, "failed", 4), (3, "timeout", 124)]:
            with patch("mcp_lab.docker_worker.launch", return_value=ProcessResult(code, "", "")):
                self.traces[case] = [self.record(attempt)]
        with patch("mcp_lab.docker_worker.launch", side_effect=OSError("fixture-only failure")):
            self.traces["launch"] = [self.record(4)]
        self.traces["impossible"] = [self.record(5, cpus=2)]

        start = self.record(6, lost=True)
        status = self.record(6, "worker.status")
        receipt = self.record(6, "worker.result", worker_id=status["reply"]["worker_id"])
        self.traces["recovered"] = [start, status, receipt]

        # A second start while the first is waiting is deduplicated. A
        # cancellation ack precedes the final launcher receipt and slot release.
        entered, finish = threading.Event(), threading.Event()

        def blocked(*_a, **_kw):
            entered.set()
            if not finish.wait(10):
                raise AssertionError("bounded mock launcher wait expired")
            return ProcessResult(137, "", "")

        with patch("mcp_lab.docker_worker.launch", side_effect=blocked) as launcher, \
             ThreadPoolExecutor(max_workers=1) as pool:
            in_flight = pool.submit(self.record, 7)
            try:
                self.assertTrue(entered.wait(5))
                duplicate = self.record(7)
                self.assertTrue(duplicate["reply"]["duplicate"])
                wid = duplicate["reply"]["worker_id"]
                running = self.record(7, "worker.status", worker_id=wid)
                self.assertEqual(running["reply"]["state"], "running")
                self.traces["admission"] = [self.record(8)]
                ack = self.record(7, "worker.cancel", worker_id=wid)
                pending = self.record(7, "worker.result", worker_id=wid)
                self.assertTrue(ack["reply"]["cancelled"])
                self.assertIsNone(pending["reply"]["exit_code"])
                self.assertEqual(self.service._store.current_totals()["workers"], 1)
            finally:
                finish.set()
            original = in_flight.result(timeout=5)
            final = self.record(7, "worker.result", worker_id=wid)
            self.assertEqual(final["reply"], original["reply"])
            launcher.assert_called_once()
            self.remove.assert_called_once()
            self.traces["cancelled"] = [duplicate, running, ack, pending, final]

        start = self.record(9, lost=True)
        cancel = self.record(9, "worker.cancel")
        self.assertFalse(cancel["reply"]["cancelled"])
        receipt = self.record(9, "worker.result", worker_id=cancel["reply"]["worker_id"])
        self.traces["already_finished"] = [start, cancel, receipt]

        # A launcher may raise after the cancellation acknowledgment. The
        # actual Broker then records failed/null rather than cancelled/exit.
        entered.clear()
        finish.clear()

        def blocked_failure(*_a, **_kw):
            entered.set()
            if not finish.wait(10):
                raise AssertionError("bounded mock launcher wait expired")
            raise OSError("fixture-only failure after cancellation")

        with patch("mcp_lab.docker_worker.launch", side_effect=blocked_failure), \
             ThreadPoolExecutor(max_workers=1) as pool:
            in_flight = pool.submit(self.record, 10)
            try:
                self.assertTrue(entered.wait(5))
                duplicate = self.record(10)
                self.assertTrue(duplicate["reply"]["duplicate"])
                wid = duplicate["reply"]["worker_id"]
                ack = self.record(10, "worker.cancel", worker_id=wid)
                self.assertTrue(ack["reply"]["cancelled"])
                pending = self.record(10, "worker.result", worker_id=wid)
                self.assertEqual(pending["reply"]["state"], "cancelled")
                self.assertIsNone(pending["reply"]["exit_code"])
                self.assertEqual(self.service._store.current_totals()["workers"], 1)
                # Force retention pressure before the final launcher receipt.
                # A pending cancellation must remain addressable by worker ID.
                with patch.object(broker, "_MAX_RETAINED_TERMINAL_WORKERS", 0), self.service._lock:
                    self.service._prune_terminal_workers()
                    self.assertEqual(set(self.service._workers), {wid})
                    self.assertFalse(self.service._workers[wid].result_retrieved)
            finally:
                finish.set()
            self.assertEqual(in_flight.result(timeout=5)["reply"], {"error": "launch"})
            final = self.record(10, "worker.result", worker_id=wid)
            self.assertEqual(final["reply"]["state"], "failed")
            self.assertIsNone(final["reply"]["exit_code"])
            self.traces["cancelled_launch_failure"] = [duplicate, ack, pending, final]
        self.assertEqual(self.service._store.current_totals()["workers"], 0)
        self.assertEqual(self.service._store.running_intents(), [])
        with self.service._store._connect() as db:
            audited, = db.execute("SELECT COUNT(*) FROM broker_audit").fetchone()
            self.assertEqual(audited, 2 + sum(map(len, self.traces.values())))
        self.assertFalse(any(self.service._staging_root.iterdir()))

        # Only bounded, disposable, output-free evidence goes to a test target.
        data = json.dumps(self.traces, separators=(",", ":"), allow_nan=False)
        self.assertLess(len(data), 16384)
        run = subprocess.run(
            ["cargo", "test", "--offline", "--locked", "--test", "broker_trace",
             "--", "--ignored", "--exact", "replay_disposable_broker_trace"],
            cwd=HERE, env={**os.environ, "MCP_LAB_TEST_CHECK_TRACES": data},
            capture_output=True, timeout=90, text=True,
        )
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
        self.assertIn("1 passed", run.stdout)
        print(f"Compared {len(self.traces)} traces against {audited} audited calls through private Rust replay socket; no Docker or live Broker socket.")


if __name__ == "__main__":
    unittest.main()
