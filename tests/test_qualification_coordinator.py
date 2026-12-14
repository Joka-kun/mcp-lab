#!/usr/bin/env python3
"""Continuous Coordinator qualification test for MCP Lab.

Verifies TRUE continuous mode with automatic dispatch of queued tasks
when capacity becomes available. Uses isolated temporary environment with
broker running in continuous mode (once=False).

Scenario:
1. Start coordinator in continuous mode (once=False)
2. Submit runs A and B (capacity=2, both should start immediately)
3. Wait for both workers to actually start
4. Submit run C while A and B are running (should be queued)
5. Verify C remains queued
6. Wait for A to complete
7. Verify C auto-dispatches WITHOUT coordinator intervention
8. Wait for B and C to complete
9. Verify all runs completed successfully, no duplicates, reservations cleaned up

Portable and reproducible from a clean checkout.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

# Ensure src is in PYTHONPATH
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from mcp_lab.state import register_workspace
from mcp_lab.orchestrator import start_run, get_run


def _log(msg: str) -> None:
    """Log with consistent prefix."""
    print(f"[coordinator-qual] {msg}", flush=True)


class TestContinuousCoordinator(unittest.TestCase):
    """Continuous Coordinator qualification test with real continuous mode."""

    @classmethod
    def setUpClass(cls) -> None:
        # Host-level acceptance tests require a prebuilt worker image.
        # Keep them separate from the default unit suite when Docker is absent.
        try:
            image = subprocess.run(
                ["docker", "image", "inspect", "mcp-lab:local"],
                capture_output=True, text=True, timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise unittest.SkipTest(
                "requires a reachable Docker daemon and prebuilt mcp-lab:local image"
            ) from exc
        if image.returncode:
            raise unittest.SkipTest("requires a prebuilt mcp-lab:local Docker worker image")
        """Set up isolated test environment with broker."""
        cls.tmpdir = tempfile.mkdtemp(prefix="mcp-lab-coord-qual-")
        cls.root = Path(cls.tmpdir)

        # CORRECT configuration: execution_root must contain state_dir
        cls.state_root = cls.root / ".state"
        cls.state_root.mkdir(mode=0o710)
        cls.state_root.chmod(0o710)
        cls.state_dir = cls.state_root / "registry"
        cls.broker_socket = cls.root / "broker.sock"
        cls.data_dir = cls.state_root / "broker"

        # Set environment variables
        cls.env_backup = os.environ.copy()
        os.environ["MCP_LAB_STATE_DIR"] = str(cls.state_dir)
        os.environ["MCP_LAB_BROKER_SOCKET"] = str(cls.broker_socket)
        os.environ["MCP_LAB_EXECUTION_MODE"] = "broker"
        os.environ["MCP_LAB_IMAGE"] = "mcp-lab:local"

        # Register workspace
        cls.repo = cls.root / "test-repo"
        cls.repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=cls.repo, check=True)
        (cls.repo / "value.txt").write_text("before\n")
        subprocess.run(["git", "add", "value.txt"], cwd=cls.repo, check=True)
        subprocess.run(
            ["git", "-c", "user.name=CoordQual", "-c", "user.email=coordqual@example.invalid",
             "commit", "-qm", "base"],
            cwd=cls.repo, check=True
        )

        # Use SAME patch for all runs
        cls.patch = cls.root / "test.patch"
        cls.patch.write_text(
            "diff --git a/value.txt b/value.txt\n"
            "--- a/value.txt\n"
            "+++ b/value.txt\n"
            "@@ -1 +1 @@\n"
            "-before\n"
            "+after\n"
        )

        cls.workspace_id = register_workspace("coord-qual", cls.repo).id

        # Start broker with capacity=2 and correct execution_root
        cls.broker_proc = subprocess.Popen(
            [
                sys.executable, "-m", "mcp_lab.cli", "broker", "run",
                "--socket", str(cls.broker_socket),
                "--execution-root", str(cls.state_root),  # Contains state_dir
                "--data-dir", str(cls.data_dir),
                "--image", "mcp-lab:local",
                "--max-concurrent-workers", "2",
                "--max-total-cpus", "4",
                "--max-total-memory-mib", "2048",
                "--max-total-pids", "256",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=dict(os.environ, PYTHONPATH=str(PROJECT_ROOT / "src"))
        )
        time.sleep(2)

        # Verify broker is healthy and has correct capacity
        if cls.broker_proc.poll() is not None:
            stderr = cls.broker_proc.stderr.read()
            raise RuntimeError(f"Broker failed to start: {stderr}")

        # Wait for socket to be ready and verify capacity
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(2)
                    s.connect(str(cls.broker_socket))
                    s.sendall((json.dumps({"operation": "health"}) + "\n").encode())
                    data = s.recv(65536)
                    health = json.loads(data.decode().strip())
                    if health.get("ok"):
                        effective_slots = health.get("result", {}).get("effective_worker_slots")
                        if effective_slots == 2:
                            _log(f"Broker healthy with capacity={effective_slots}")
                            break
            except Exception:
                time.sleep(0.5)
        else:
            raise RuntimeError("Broker not ready or capacity mismatch after 10 seconds")

        # Start coordinator in CONTINUOUS mode (once=False)
        cls.coord_proc = subprocess.Popen(
            [sys.executable, "-m", "mcp_lab.cli", "workflow", "worker"],
            cwd=cls.root,
            env=dict(os.environ, PYTHONPATH=str(PROJECT_ROOT / "src")),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        _log("Coordinator started in continuous mode (once=False)")

        # Give coordinator time to initialize
        time.sleep(2)

    @classmethod
    def tearDownClass(cls) -> None:
        """Clean up isolated environment."""
        if hasattr(cls, "coord_proc"):
            cls.coord_proc.terminate()
            try:
                cls.coord_proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                cls.coord_proc.kill()
                cls.coord_proc.communicate(timeout=5)

        if hasattr(cls, "broker_proc"):
            cls.broker_proc.terminate()
            try:
                cls.broker_proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                cls.broker_proc.kill()
                cls.broker_proc.communicate(timeout=5)

        os.environ.clear()
        os.environ.update(cls.env_backup)

        import shutil
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def test_continuous_mode_with_auto_dispatch(self) -> None:
        """Verify continuous coordinator auto-dispatches queued tasks."""
        _log("Starting continuous coordinator test with auto-dispatch verification")

        check = ["/usr/local/bin/python", "-c", "import time; time.sleep(8); print('done')"]

        # Step 1: Submit runs A and B (should start immediately, capacity=2)
        _log("Step 1: Submitting runs A and B")
        run_a = start_run(
            self.workspace_id, "Run A", check,
            worker_image="mcp-lab:local", queue=True, patch=self.patch, request_key="coord-A"
        )
        run_b = start_run(
            self.workspace_id, "Run B", check,
            worker_image="mcp-lab:local", queue=True, patch=self.patch, request_key="coord-B"
        )
        _log(f"  Run A: {run_a['id']}")
        _log(f"  Run B: {run_b['id']}")

        # Step 2: Wait for both workers to actually start
        _log("Step 2: Waiting for A and B to start")
        deadline = time.time() + 30
        a_started = False
        b_started = False
        while time.time() < deadline:
            a_status = get_run(run_a["id"])["status"]
            b_status = get_run(run_b["id"])["status"]
            if a_status not in {"queued", "awaiting_candidate"}:
                a_started = True
            if b_status not in {"queued", "awaiting_candidate"}:
                b_started = True
            if a_started and b_started:
                _log(f"  Both started: A={a_status}, B={b_status}")
                break
            time.sleep(0.5)

        self.assertTrue(a_started, "Run A did not start within 30 seconds")
        self.assertTrue(b_started, "Run B did not start within 30 seconds")

        # Step 3: Submit run C while A and B are running (should be queued)
        _log("Step 3: Submitting run C (should be queued)")
        run_c = start_run(
            self.workspace_id, "Run C", check,
            worker_image="mcp-lab:local", queue=True, patch=self.patch, request_key="coord-C"
        )
        _log(f"  Run C: {run_c['id']}")

        # Step 4: Verify C remains queued
        _log("Step 4: Verifying C remains queued")
        time.sleep(1)
        c_status = get_run(run_c["id"])["status"]
        self.assertEqual(c_status, "queued", f"Run C status is {c_status}, expected 'queued'")
        _log(f"  C is queued: {c_status}")

        # Step 5: Wait for A to complete (B should still be running)
        _log("Step 5: Waiting for A to complete")
        deadline = time.time() + 60
        a_completed = False
        while time.time() < deadline:
            a_status = get_run(run_a["id"])["status"]
            if a_status in {"verified", "failed"}:
                a_completed = True
                _log(f"  A completed: {a_status}")
                break
            time.sleep(0.5)

        self.assertTrue(a_completed, "Run A did not complete within 60 seconds")

        # Step 6: Verify C auto-dispatches WITHOUT coordinator intervention
        # This is the KEY test: C should start automatically when A finishes
        _log("Step 6: Verifying C auto-dispatches (continuous mode)")
        deadline = time.time() + 30
        c_started = False
        while time.time() < deadline:
            c_status = get_run(run_c["id"])["status"]
            if c_status not in {"queued"}:
                c_started = True
                _log(f"  C auto-dispatched! Status: {c_status}")
                break
            time.sleep(0.5)

        self.assertTrue(c_started, "Run C did not auto-dispatch within 30 seconds (continuous mode failed)")

        # Step 7: Wait for B and C to complete
        _log("Step 7: Waiting for B and C to complete")
        deadline = time.time() + 60
        b_completed = False
        c_completed = False
        while time.time() < deadline:
            b_status = get_run(run_b["id"])["status"]
            c_status = get_run(run_c["id"])["status"]
            if b_status in {"verified", "failed"}:
                b_completed = True
            if c_status in {"verified", "failed"}:
                c_completed = True
            if b_completed and c_completed:
                _log(f"  Both completed: B={b_status}, C={c_status}")
                break
            time.sleep(0.5)

        self.assertTrue(b_completed, "Run B did not complete within 60 seconds")
        self.assertTrue(c_completed, "Run C did not complete within 60 seconds")

        # Step 8: Verify all runs completed successfully
        _log("Step 8: Verifying all runs completed successfully")
        final_a = get_run(run_a["id"])
        final_b = get_run(run_b["id"])
        final_c = get_run(run_c["id"])

        _log(f"  Final statuses: A={final_a['status']}, B={final_b['status']}, C={final_c['status']}")

        self.assertEqual(final_a["status"], "verified", f"Run A failed: {final_a['status']}")
        self.assertEqual(final_b["status"], "verified", f"Run B failed: {final_b['status']}")
        self.assertEqual(final_c["status"], "verified", f"Run C failed: {final_c['status']}")

        # Step 9: Verify no duplicates (each run ID is unique)
        _log("Step 9: Verifying no duplicates")
        run_ids = {run_a["id"], run_b["id"], run_c["id"]}
        self.assertEqual(len(run_ids), 3, "Duplicate run IDs detected")

        # Step 10: Verify reservations cleaned up (broker should have 0 active workers)
        _log("Step 10: Verifying reservations cleaned up")
        time.sleep(2)  # Give broker time to release all reservations
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(5)
            s.connect(str(self.broker_socket))
            s.sendall((json.dumps({"operation": "health"}) + "\n").encode())
            data = s.recv(65536)
            health = json.loads(data.decode().strip())

        current_workers = health.get("result", {}).get("current", {}).get("workers", -1)
        _log(f"  Broker current workers: {current_workers}")
        self.assertEqual(current_workers, 0, f"Broker still has {current_workers} active workers (should be 0)")

        _log("Continuous coordinator test PASSED: all runs verified, auto-dispatch confirmed, reservations cleaned up")


if __name__ == "__main__":
    unittest.main(verbosity=2)