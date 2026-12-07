#!/usr/bin/env python3
"""Disposable DBOS 3.7.0 SQLite screening, never production state.

Run in a separate venv containing the exact DBOS version:
  python scripts/benchmarks/qualify_dbos_sqlite.py
The parent imposes process-level deadlines and removes all fixture data.
This is a candidate-library test, not MCP Lab integration qualification.
"""
from __future__ import annotations

import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

VERSION = "3.7.0"
QUEUE = "qualification"
WORKFLOW_ID = "qualification-recovery"


def child(mode: str, root: Path) -> None:
    from dbos import DBOS, SetWorkflowID

    if importlib.metadata.version("dbos") != VERSION:
        raise RuntimeError(f"qualification requires dbos=={VERSION}")

    DBOS(config={"name": "mcp-lab-db-probe", "system_database_url": f"sqlite:///{root / 'dbos.sqlite3'}"})
    started = threading.Semaphore(0)
    release = threading.Event()

    @DBOS.workflow()
    def blocking(i: int) -> int:
        started.release()
        if not release.wait(25):
            raise TimeoutError("dynamic concurrency gate")
        return i

    @DBOS.step()
    def checkpoint() -> int:
        with (root / "checkpoint.log").open("a", encoding="utf-8") as handle:
            handle.write("checkpoint\n")
            handle.flush()
            os.fsync(handle.fileno())
        return 7

    @DBOS.step()
    def interruptible() -> int:
        if not (root / "allow-finish").exists():
            (root / "in-flight").touch()
            deadline = time.monotonic() + 60
            while not (root / "allow-finish").exists():
                if time.monotonic() > deadline:
                    raise TimeoutError("parent did not interrupt")
                time.sleep(0.05)
        return 11

    @DBOS.workflow()
    def recovery() -> int:
        return checkpoint() + interruptible()

    DBOS.launch()
    try:
        if mode == "dynamic":
            queue = DBOS.register_queue(QUEUE, global_concurrency=1, polling_interval_sec=0.1)
            handles = [DBOS.enqueue_workflow(QUEUE, blocking, i) for i in range(3)]
            try:
                assert started.acquire(timeout=10), "first run did not start"
                assert not started.acquire(timeout=1), "initial limit was exceeded"
                queue.set_global_concurrency(3)
                assert started.acquire(timeout=10), "second run did not start"
                assert started.acquire(timeout=10), "third run did not start"
            finally:
                release.set()
            assert [handle.get_result() for handle in handles] == [0, 1, 2]
        elif mode == "crash":
            with SetWorkflowID(WORKFLOW_ID):
                DBOS.start_workflow(recovery).get_result()
            raise AssertionError("crash fixture unexpectedly completed")
        elif mode == "recover":
            assert DBOS.retrieve_workflow(WORKFLOW_ID).get_result() == 18
            assert (root / "checkpoint.log").read_text().splitlines() == ["checkpoint"]
        else:
            raise ValueError(mode)
    finally:
        DBOS.destroy()


def run_parent() -> None:
    if importlib.metadata.version("dbos") != VERSION:
        raise RuntimeError(f"qualification requires dbos=={VERSION}")
    with tempfile.TemporaryDirectory(prefix="mcp-lab-dbos-") as directory:
        root = Path(directory)
        script = str(Path(__file__).resolve())
        def command(mode: str, state: Path) -> list[str]:
            return [sys.executable, script, mode, str(state)]
        dynamic = root / "dynamic"
        dynamic.mkdir()
        t0 = time.monotonic()
        subprocess.run(command("dynamic", dynamic), check=True, timeout=60)
        dynamic_seconds = time.monotonic() - t0
        recovery_root = root / "recovery"
        recovery_root.mkdir()
        process = subprocess.Popen(command("crash", recovery_root))
        try:
            deadline = time.monotonic() + 30
            while not (recovery_root / "in-flight").exists():
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("workflow never reached interruptible step")
                time.sleep(0.05)
            process.kill()
            process.wait(timeout=10)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
        (recovery_root / "allow-finish").touch()
        t0 = time.monotonic()
        subprocess.run(command("recover", recovery_root), check=True, timeout=60)
        print(json.dumps({"dbos": VERSION, "sqlite_dynamic_1_to_3": "PASS",
                          "sigkill_checkpoint_recovery": "PASS",
                          "dynamic_seconds": round(dynamic_seconds, 3),
                          "recovery_seconds": round(time.monotonic() - t0, 3),
                          "scope": "library screening only"}))


if __name__ == "__main__":
    if len(sys.argv) == 1:
        run_parent()
    elif len(sys.argv) == 3:
        child(sys.argv[1], Path(sys.argv[2]))
    else:
        raise SystemExit("invalid fixture arguments")
