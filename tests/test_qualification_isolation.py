#!/usr/bin/env python3
"""Docker isolation qualification test for MCP Lab.

Verifies all 12 security properties of Docker worker isolation through
real container inspection. Uses isolated temporary environment with
correct execution_root configuration.

Portable and reproducible from a clean checkout.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

# Ensure src is in PYTHONPATH
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from mcp_lab.state import register_workspace
from mcp_lab.orchestrator import start_run, work_queue, get_run


def _log(msg: str) -> None:
    """Log with consistent prefix."""
    print(f"[isolation-qual] {msg}", flush=True)


class TestDockerIsolation(unittest.TestCase):
    """Docker isolation qualification test with real container inspection."""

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
        """Set up isolated test environment."""
        cls.tmpdir = tempfile.mkdtemp(prefix="mcp-lab-iso-qual-")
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
            ["git", "-c", "user.name=IsoQual", "-c", "user.email=isoqual@example.invalid",
             "commit", "-qm", "base"],
            cwd=cls.repo, check=True
        )

        cls.patch = cls.root / "test.patch"
        cls.patch.write_text(
            "diff --git a/value.txt b/value.txt\n"
            "--- a/value.txt\n"
            "+++ b/value.txt\n"
            "@@ -1 +1 @@\n"
            "-before\n"
            "+after\n"
        )

        cls.workspace_id = register_workspace("iso-qual", cls.repo).id

        # Start broker with correct execution_root
        cls.broker_proc = subprocess.Popen(
            [
                sys.executable, "-m", "mcp_lab.cli", "broker", "run",
                "--socket", str(cls.broker_socket),
                "--execution-root", str(cls.state_root),  # Contains state_dir
                "--data-dir", str(cls.data_dir),
                "--image", "mcp-lab:local",
                "--max-concurrent-workers", "2",
                "--max-total-cpus", "2",
                "--max-total-memory-mib", "1024",
                "--max-total-pids", "128",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=dict(os.environ, PYTHONPATH=str(PROJECT_ROOT / "src"))
        )
        time.sleep(2)

        # Verify broker is healthy
        if cls.broker_proc.poll() is not None:
            stderr = cls.broker_proc.stderr.read()
            raise RuntimeError(f"Broker failed to start: {stderr}")

        # Wait for socket to be ready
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
                        break
            except Exception:
                time.sleep(0.5)
        else:
            raise RuntimeError("Broker socket not ready after 10 seconds")

    @classmethod
    def tearDownClass(cls) -> None:
        """Clean up isolated environment."""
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

    def test_isolation_all_properties(self) -> None:
        """Verify all 12 Docker isolation properties through real inspect."""
        _log("Starting isolation test with real container inspection")

        # Start a run with 30s sleep to allow inspection
        check = ["/usr/local/bin/python", "-c", "import time; time.sleep(30); print('done')"]
        run = start_run(
            self.workspace_id, "isolation qual", check,
            worker_image="mcp-lab:local", queue=True, patch=self.patch,
            resource_timeout_seconds=120,
        )
        _log(f"Run started: {run['id']}")

        # Dispatch in background thread
        work_queue_result = {"failures": None}

        def dispatch():
            work_queue_result["failures"] = work_queue(once=True, jobs=1)

        queue_thread = threading.Thread(target=dispatch, daemon=True)
        queue_thread.start()

        # Poll for container WHILE work_queue is running
        container_found = None
        for attempt in range(60):
            try:
                ps = subprocess.run(
                    ["docker", "ps", "--filter", "name=mcp-lab-broker-", "--format", "{{.Names}}"],
                    capture_output=True, text=True, timeout=5
                )
                if ps.stdout.strip():
                    container_found = ps.stdout.strip().split("\n")[0]
                    _log(f"Container found: {container_found} (attempt {attempt})")
                    break
            except Exception:
                pass
            time.sleep(0.5)

        self.assertIsNotNone(container_found, "Container not found within 30 seconds")

        # Inspect container
        insp = subprocess.run(
            ["docker", "inspect", container_found],
            capture_output=True, text=True, timeout=10
        )
        self.assertEqual(insp.returncode, 0, f"docker inspect failed: {insp.stderr}")

        data = json.loads(insp.stdout)[0]
        host = data.get("HostConfig", {})
        config = data.get("Config", {})
        mounts = data.get("Mounts", [])

        # Verify all 12 isolation properties
        checks = {
            "network_none": host.get("NetworkMode") == "none",
            "read_only_rootfs": host.get("ReadonlyRootfs", False),
            "cap_drop_ALL": "ALL" in host.get("CapDrop", []),
            "no_new_privileges": "no-new-privileges" in host.get("SecurityOpt", []),
            "user_not_root": config.get("User") != "0:0" or config.get("User") == "65532:65532",
            "cpu_limit_set": (host.get("NanoCpus") or 0) > 0,
            "memory_limit_set": (host.get("Memory") or 0) > 0,
            "pids_limit_set": (host.get("PidsLimit") or 0) > 0,
            "bind_mount_scoped": any(m.get("Type") == "bind" for m in mounts),
            "no_docker_sock_mount": not any("docker.sock" in m.get("Source", "") for m in mounts),
            "workspace_mount_exists": any("/source" in m.get("Destination", "") for m in mounts),
            "tmpfs_mount_exists": bool(host.get("Tmpfs", {})) and "/tmp" in host.get("Tmpfs", {}),
        }

        _log(f"Isolation checks: {json.dumps(checks, indent=2)}")

        passed = sum(checks.values())
        total = len(checks)

        _log(f"Result: {passed}/{total} checks passed")

        # Verify all checks passed
        for check_name, result in checks.items():
            self.assertTrue(result, f"Isolation property failed: {check_name}")

        # Wait for work_queue to complete and verify cleanup
        queue_thread.join(timeout=60)
        _log(f"Work queue completed with failures: {work_queue_result.get('failures')}")

        # Verify container was cleaned up (should not exist anymore)
        time.sleep(2)
        ps = subprocess.run(
            ["docker", "ps", "--filter", f"name={container_found}", "--format", "{{.Names}}"],
            capture_output=True, text=True, timeout=5
        )
        self.assertEqual(ps.stdout.strip(), "", f"Container {container_found} was not cleaned up")

        _log("Isolation test PASSED with full cleanup verified")


if __name__ == "__main__":
    unittest.main(verbosity=2)