"""Rust health probe against the real Broker on a disposable Linux Unix socket."""

import hashlib
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from mcp_lab import broker
from mcp_lab.resources import RUN_CPUS, RUN_MEMORY_BYTES, RUN_PIDS_LIMIT

from native_test_binary import native_test_binary


HEALTH_DIGEST = hashlib.sha256(b'{"operation":"health"}').hexdigest()


@contextmanager
def broker_fixture(allowed_peer_uids, *, socket_dir=None):
    with tempfile.TemporaryDirectory(prefix="core-broker-", dir="/tmp") as tmp:
        root = Path(tmp)
        config = broker.BrokerConfig(
            socket_path=(root if socket_dir is None else socket_dir) / "broker.sock",
            execution_root=root / "execution",
            data_dir=root / "broker-state",
            docker_endpoint=f"unix://{root / 'must-not-open-docker.sock'}",
            max_total_cpus=3.5 * RUN_CPUS,
            max_total_memory_bytes=4 * RUN_MEMORY_BYTES,
            max_total_pids=2 * RUN_PIDS_LIMIT,
            max_connections=4,
            live_host_guard=False,
            allowed_peer_uids=allowed_peer_uids,
        )
        decoy = root / "must-not-open-registry"
        env = {"HOME": tmp, "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(decoy),
               "MCP_LAB_BROKER_SOCKET": str(config.socket_path)}
        # The real Broker probes Docker during construction. Refuse that probe
        # and fail any attempt to launch a process. Do not stub the wire or store.
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(broker.BrokerService, "_docker_cli", side_effect=broker.BrokerError("fixture forbids Docker")) as cli,
            patch.object(broker, "run_bounded_process", side_effect=AssertionError("fixture launched a process")) as launch,
        ):
            service = broker.BrokerService(config)
            server = broker.BrokerServer(service, config)
            try:
                server.start()
                yield root, service
            finally:
                server.stop()
                service.close()
            cli.assert_called_once()
            launch.assert_not_called()
            if decoy.exists():
                raise AssertionError("Broker opened a Core registry during health checks")


def records(service):
    db = service.config.data_dir / "broker.sqlite3"
    with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as conn:
        return (
            conn.execute(
                "SELECT peer_uid,peer_pid,operation,request_digest,workspace_id,image,outcome "
                "FROM broker_audit ORDER BY id"
            ).fetchall(),
            conn.execute("SELECT * FROM broker_reservations ORDER BY worker_id").fetchall(),
            conn.execute("SELECT * FROM broker_intents ORDER BY worker_id").fetchall(),
        )


class BrokerTransport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = native_test_binary()

    def native(self, root, *, error=None, result=None, peer=None):
        expected = {"expect": "error", "error": error} if error else {"expect": "health", "result": result}
        oracle = root / "oracle.json"
        oracle.touch(mode=0o600, exist_ok=True)
        oracle.write_text(json.dumps(expected))
        child = subprocess.Popen(
            [self.binary, "--ignored", "--exact", "broker_health::matches_actual_broker_health"],
            env={"HOME": str(root), "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(root / "must-not-open-registry"),
                 "MCP_LAB_BROKER_HEALTH_FIXTURE": str(root), "MCP_LAB_BROKER_HEALTH_PID": str(peer or os.getpid())},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        with child:
            try:
                stdout, stderr = child.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.communicate()
                raise
        self.assertEqual(child.returncode, 0, stdout + stderr)
        self.assertIn("1 passed", stdout)
        self.assertFalse((root / "must-not-open-registry").exists())
        return child.pid

    def audit_pair(self, rust_pid, outcome):
        return [(os.getuid(), pid, "health", HEALTH_DIGEST, None, None, outcome)
                for pid in (os.getpid(), rust_pid)]

    def compare_read(self, root, service, *, slots, current_cpu):
        before, reservations, intents = records(service)
        value = broker.query_broker_capacity(timeout=1)
        self.assertIsNotNone(value)
        self.assertIsNone(value["available"]["workers"])
        self.assertEqual(value["effective_worker_slots"], slots)
        self.assertEqual(value["current"]["cpus"], current_cpu)
        rust_pid = self.native(root, result=value)
        self.assertEqual(records(service), (before + self.audit_pair(rust_pid, "ok"), reservations, intents))

    def test_real_wire_tracks_reservations_without_changing_them(self):
        with broker_fixture((os.getuid(),)) as (root, service):
            config = service.config
            # Seed the actual temporary reservation table, without launching a worker.
            self.assertEqual(service._store.try_reserve(
                "synthetic-pid-budget", cpus=1.5 * RUN_CPUS,
                memory_bytes=RUN_MEMORY_BYTES, pids=config.max_total_pids,
                max_concurrent_workers=config.max_concurrent_workers, max_total_cpus=config.max_total_cpus,
                max_total_memory_bytes=config.max_total_memory_bytes, max_total_pids=config.max_total_pids,
            ), (None, None))
            self.compare_read(root, service, slots=0, current_cpu=1.5 * RUN_CPUS)
            self.assertEqual(service._store.release("synthetic-pid-budget"), 1)
            self.compare_read(root, service, slots=2, current_cpu=0)

            before = records(service)
            self.native(root, error="wrong_peer", peer=os.getpid() + 1)
            endpoint = config.socket_path
            endpoint.chmod(0o660)
            try:
                self.native(root, error="unsafe_endpoint")
            finally:
                endpoint.chmod(0o600)
            other = root / "other"
            other.mkdir(mode=0o700)
            self.native(other, error="missing")
            (other / endpoint.name).symlink_to(endpoint)
            self.native(other, error="unsafe_endpoint")
            self.assertEqual(records(service), before)

    def test_real_broker_denies_uid_without_touching_reservations(self):
        with broker_fixture((os.getuid() + 1,)) as (root, service):
            self.assertEqual(records(service), ([], [], []))
            self.assertIsNone(broker.query_broker_capacity(timeout=1))
            rust_pid = self.native(root, error="forbidden")
            self.assertEqual(records(service), (self.audit_pair(rust_pid, "denied"), [], []))


if __name__ == "__main__":
    unittest.main()
