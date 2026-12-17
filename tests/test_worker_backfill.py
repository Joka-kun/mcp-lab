"""Resource-order regression tests using the real registry, without Docker."""
from __future__ import annotations

import os
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab import broker, orchestrator, run_store
from mcp_lab.resources import RUN_DISK_BYTES, RUN_MEMORY_BYTES, RUN_PIDS_LIMIT, ResourceReport
from mcp_lab.state import register_workspace


class WorkerBackfillTests(unittest.TestCase):
    def schedule(self, names, *, limit="2", cpus=2, jobs=2, after=None, available=None,
                 request_cpu=None, waves=None):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {
                "MCP_LAB_STATE_DIR": directory + "/registry",
            }):
                if limit is None:
                    os.environ.pop("MCP_LAB_WORKER_BACKFILL_LIMIT", None)
                else:
                    os.environ["MCP_LAB_WORKER_BACKFILL_LIMIT"] = limit
                return self._schedule(
                    Path(directory), names, cpus=cpus, jobs=jobs, after=after, available=available,
                    request_cpu=request_cpu, waves=waves,
                )

    def _schedule(self, scratch, names, *, cpus, jobs, after, available, request_cpu, waves):
        project = scratch / "project"
        project.mkdir()
        workspace = register_workspace("worker-fixture", project)
        runs, labels = {}, {}
        # 'wide' takes the whole two-CPU fixture; 'smallN' takes one CPU.
        for index, name in enumerate(names, 1):
            run_id = f"{index:032x}"
            run = {"id": run_id, "status": "queued", "attempts": [],
                   "worker_image": "fixture", "workspace_id": workspace.id}
            if name == "wide":
                run["resource_cpus"] = 2.0
            elif name.startswith("tiny"):
                run["resource_cpus"] = 0.25
            elif name == "memory":
                run["resource_memory_bytes"] = 16 * RUN_MEMORY_BYTES
            elif request_cpu is not None:
                run["resource_cpus"] = request_cpu
            runs[name], labels[run_id] = run, name
            run_store.save(run)
        pending = []
        starts = []

        class DeferredThread:
            def __init__(self, *, target, args, name):
                self.target, self.args = target, args

            def start(self):
                starts.append(labels[self.args[0]])
                pending.append(self)

            def join(self, **_kwargs):
                pass

        class FinishOldestOnWait(queue.SimpleQueue):
            def get(self, *, timeout):
                # The dispatcher yields to the oldest active job only after it
                # has tried every possible refill. No sleeps or races.
                if self.empty():
                    if waves is not None:
                        waves.append(len(pending))
                    thread = pending.pop(0)
                    with patch.object(threading, "current_thread", return_value=thread):
                        thread.target(*thread.args)
                return self.get_nowait()

        def resume(run_id, *_args, **_kwargs):
            name = labels[run_id]
            run = runs[name]
            self.assertIn(run["status"], {"queued", "running"})
            run["status"] = "verified"
            run_store.save(run)
            if after is not None:
                after(name, runs)
            return run

        def capacity():
            value = cpus(starts) if callable(cpus) else cpus
            if isinstance(value, ResourceReport):
                return value
            return ResourceReport(value, 16 * RUN_MEMORY_BYTES, 16 * RUN_DISK_BYTES)

        with (
            patch.object(queue, "SimpleQueue", FinishOldestOnWait),
            patch.object(threading, "Thread", DeferredThread),
            patch.object(orchestrator, "resume_run", resume),
            patch.object(broker, "query_broker_capacity", side_effect=lambda: (
                available(len(pending)) if available is not None else None
            )),
        ):
            self.assertEqual(orchestrator.work_queue(once=True, jobs=jobs, capacity=capacity), 0)
        self.assertFalse(pending)
        return starts, runs

    def test_decimal_cpu_admission_reaches_the_exact_first_wave(self):
        names = [f"fractional-{i}" for i in range(101)]
        memory, disk = 128 * RUN_MEMORY_BYTES, 128 * RUN_DISK_BYTES

        for requested, maximum, expected in (
            (0.13, 13.00, 100),
            (0.13000000000000003, 13.00, 99),
            (0.13, 12.999999999999998, 99),
        ):
            for use_broker in (False, True):
                # Even a repeated poll of the idle snapshot cannot ignore the
                # requests the coordinator is still staging against the total.
                health = {"status": "ok",
                          "limits": {"max_total_cpus": maximum, "max_total_memory_bytes": memory,
                                     "max_total_pids": 128 * RUN_PIDS_LIMIT},
                          "available": {"workers": None, "cpus": maximum, "memory_bytes": memory,
                                        "pids": 128 * RUN_PIDS_LIMIT}}
                capacity = ResourceReport(20 if use_broker else maximum, memory, disk)
                waves = []
                with (self.subTest(requested=requested, maximum=maximum, use_broker=use_broker),
                      patch("mcp_lab.resources.controller_fd_slots", return_value=128)):
                    starts, _ = self.schedule(
                        names, cpus=capacity, jobs=128, request_cpu=requested, waves=waves,
                        available=(lambda _: health) if use_broker else None,
                    )
                    self.assertEqual(len(starts), len(names))
                    self.assertEqual(waves[0], expected)
                    self.assertEqual(max(waves), expected)

    def test_only_two_small_workflows_can_bypass_a_cpu_wide_run(self):
        names = ["small1", "wide", *[f"small{i}" for i in range(2, 9)]]
        starts, runs = self.schedule(names)
        self.assertEqual(starts, ["small1", "small2", "small3", "wide", *names[4:]])
        self.assertEqual({run["status"] for run in runs.values()}, {"verified"})

    def test_explicit_limit_allows_eight_additional_starts(self):
        names = ["small1", "wide", *[f"small{i}" for i in range(2, 33)]]
        starts, _ = self.schedule(names, limit="8")
        self.assertEqual(starts.index("wide"), 9)
        self.assertCountEqual(starts, names)

    def test_unset_empty_and_zero_leave_backfill_unlimited(self):
        names = ["small1", "wide", *[f"small{i}" for i in range(2, 9)]]
        for limit in (None, "", "0"):
            with self.subTest(limit=limit):
                starts, _ = self.schedule(names, limit=limit)
                self.assertEqual(starts, [name for name in names if name != "wide"] + ["wide"])

    def test_stops_refilling_within_the_same_dispatch_batch(self):
        names = ["small1", "wide", "tiny1", "tiny2", "tiny3", "tiny4"]
        starts, _ = self.schedule(names, limit="1", jobs=8)
        self.assertEqual(starts, ["small1", "tiny1", "wide", "tiny2", "tiny3", "tiny4"])

    def test_memory_shortage_does_not_limit_cpu_backfill(self):
        names = ["small1", "memory", "small2", "small3", "small4"]
        starts, _ = self.schedule(names, limit="1")
        self.assertEqual(starts, ["small1", "small2", "small3", "small4", "memory"])

    def test_homogeneous_queue_uses_every_slot_without_extra_readiness_reads(self):
        with patch.object(run_store, "ready_status", side_effect=AssertionError("unexpected readiness read")):
            names = [f"small{i}" for i in range(32)]
            starts, _ = self.schedule(names, limit="1", cpus=4, jobs=4)
        self.assertEqual(starts, names)

    def test_invalid_limit_fails_before_queue_setup(self):
        for limit in ("-1", "1.5", "none"):
            with (
                self.subTest(limit=limit),
                patch.dict(os.environ, {"MCP_LAB_WORKER_BACKFILL_LIMIT": limit}),
                self.assertRaisesRegex(ValueError, "must be a non-negative integer"),
            ):
                orchestrator.work_queue(once=True)

    def test_do_not_drain_for_a_cancelled_or_deferred_candidate(self):
        for state in ("cancelled", "backed-off", "running"):
            with self.subTest(state=state):
                def change_candidate(name, runs):
                    if name != "small2":
                        return
                    run = runs["wide"]
                    run["status"] = state if state != "backed-off" else "queued"
                    if state == "backed-off":
                        run["dispatch_wait"] = {"retry_after": int(time.time()) + 600}
                    run_store.save(run)

                names = ["small1", "wide", "small2", "small3", "small4"]
                starts, _ = self.schedule(names, after=change_candidate)
                expected = [n for n in names if n != "wide"]
                self.assertEqual(starts, expected + (["wide"] if state == "running" else []))

    def test_smaller_work_keeps_flowing_after_cpu_limit_shrinks(self):
        names = ["small1", "wide", "small2", "small3", "small4"]
        starts, runs = self.schedule(
            names, cpus=lambda started: 1 if "small3" in started else 2,
        )
        self.assertEqual(starts, [name for name in names if name != "wide"])
        self.assertEqual(runs["wide"]["status"], "queued")

    def test_backfill_is_bounded_into_a_broker_cpu_envelope(self):
        def available(pending):
            return {
                "status": "ok",
                "limits": {"max_total_cpus": 2, "max_total_memory_bytes": 16 * RUN_MEMORY_BYTES,
                           "max_total_pids": 16 * RUN_PIDS_LIMIT},
                "available": {"workers": None, "cpus": 2 - pending,
                              "memory_bytes": 16 * RUN_MEMORY_BYTES, "pids": 16 * RUN_PIDS_LIMIT},
            }

        names = ["small1", "wide", "small2", "small3", "small4", "small5"]
        starts, _ = self.schedule(names, cpus=8, jobs=8, available=available)
        self.assertEqual(starts, ["small1", "small2", "small3", "wide", "small4", "small5"])

    def test_external_cpu_shortage_does_not_hold_local_slots(self):
        def available(pending):
            return {
                "status": "ok",
                "limits": {"max_total_cpus": 2, "max_total_memory_bytes": 16 * RUN_MEMORY_BYTES,
                           "max_total_pids": 16 * RUN_PIDS_LIMIT},
                "available": {"workers": None, "cpus": 1 - pending,
                              "memory_bytes": 16 * RUN_MEMORY_BYTES, "pids": 16 * RUN_PIDS_LIMIT},
            }

        names = ["small1", "wide", "small2", "small3", "small4"]
        with patch.object(run_store, "ready_status", side_effect=AssertionError("not a drain candidate")):
            starts, runs = self.schedule(names, limit="1", available=available)
        self.assertEqual(starts, [name for name in names if name != "wide"])
        self.assertEqual(runs["wide"]["status"], "queued")
