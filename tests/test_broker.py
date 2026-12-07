from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab._process import ProcessResult
from mcp_lab.broker import (
    BrokerClient,
    BrokerConfig,
    BrokerError,
    BrokerServer,
    BrokerService,
    _Worker,
)
from mcp_lab.state import register_workspace


def _git(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, timeout=30)
    (repo / "value.txt").write_text("before\n")
    subprocess.run(["git", "add", "value.txt"], cwd=repo, check=True, timeout=30)
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base"],
        cwd=repo, check=True, timeout=30,
    )


class _BrokerTestCase(unittest.TestCase):
    """Shared fixture: a registered workspace, an execution root and a config."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        environment = patch.dict(os.environ, {
            "MCP_LAB_STATE_DIR": str(self.root / "state"),
            "MCP_LAB_ROOT": str(self.root),
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.repo = self.root / "repo"
        _git(self.repo)
        self.workspace_id = register_workspace("local", self.repo).id
        self.execution_root = self.root / "execution"
        self.execution_root.mkdir()
        self.checkout = self.execution_root / "checkout"
        self.checkout.mkdir()
        (self.checkout / "value.txt").write_text("before\n")
        self.config = BrokerConfig(
            socket_path=self.root / "broker.sock",
            execution_root=self.execution_root,
            data_dir=self.root / "broker-data",
            image_allowlist=("fixture:latest",),
        )
        self.launches: list[dict] = []

        def fake_launch(image, argv, workspace, home, variables, **kwargs):
            self.launches.append({"image": image, "argv": argv, "workspace": workspace,
                                  "variables": variables, **kwargs})
            return ProcessResult(0, "checked\n", "")

        self.launch_patch = patch("mcp_lab.docker_worker.launch", side_effect=fake_launch)
        self.launch_patch.start()
        self.addCleanup(self.launch_patch.stop)
        self.remove_patch = patch(
            "mcp_lab.broker.run_bounded_process", return_value=ProcessResult(0, "", ""),
        )
        self.remove_patch.start()
        self.addCleanup(self.remove_patch.stop)

    def start_request(self, **overrides):
        request = {
            "operation": "worker.start",
            "idempotency_key": "run-1:attempt-1",
            "workspace_id": self.workspace_id,
            "image": "fixture:latest",
            "argv": ["/usr/local/bin/python", "-m", "pytest"],
            "checkout": str(self.checkout),
            "limits": {"memory_bytes": 64 * 1024 * 1024, "cpus": 1, "timeout_seconds": 60},
        }
        request.update(overrides)
        return request


class BrokerServiceTests(_BrokerTestCase):
    def setUp(self):
        super().setUp()
        self.service = BrokerService(self.config, home=self.root / "home")
        self.addCleanup(self.service.close)

    def handle(self, request, uid=None):
        return self.service.handle(request, peer_uid=uid, peer_pid=4242)

    def test_a_valid_start_launches_one_worker_and_audits_it(self):
        result = self.handle(self.start_request())
        self.assertEqual(result["state"], "done")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.launches[0]["image"], "fixture:latest")
        with self.service._store._connect() as connection:  # noqa: SLF001
            audits = connection.execute("SELECT operation, outcome FROM broker_audit").fetchall()
        self.assertTrue(any(row["operation"] == "worker.start" and row["outcome"] == "ok" for row in audits))

    def test_an_unallowlisted_image_is_refused(self):
        with self.assertRaisesRegex(BrokerError, "not allowlisted"):
            self.handle(self.start_request(image="evil:latest"))
        self.assertEqual(self.launches, [])

    def test_an_unregistered_workspace_is_refused(self):
        with self.assertRaisesRegex(BrokerError, "not registered"):
            self.handle(self.start_request(workspace_id="no-such-workspace"))
        self.assertEqual(self.launches, [])

    def test_argv_and_limits_are_validated(self):
        with self.assertRaisesRegex(BrokerError, "argv"):
            self.handle(self.start_request(argv=[]))
        with self.assertRaisesRegex(BrokerError, "argv elements"):
            self.handle(self.start_request(argv=["ok\x00bad"]))
        with self.assertRaisesRegex(BrokerError, "memory_bytes"):
            self.handle(self.start_request(limits={"memory_bytes": 10**15}))
        with self.assertRaisesRegex(BrokerError, "timeout_seconds"):
            self.handle(self.start_request(limits={"timeout_seconds": 0}))

    def test_limits_are_optional_and_default(self):
        request = self.start_request()
        del request["limits"]
        result = self.handle(request)
        self.assertEqual(result["state"], "done")
        self.assertEqual(self.launches[0]["memory_bytes"], 512 * 1024 * 1024)

    def test_a_checkout_outside_the_execution_root_is_refused(self):
        outside = self.root / "outside"
        outside.mkdir()
        with self.assertRaisesRegex(BrokerError, "escapes the execution root"):
            self.handle(self.start_request(checkout=str(outside)))
        self.assertEqual(self.launches, [])

    def test_traversal_out_of_the_execution_root_is_refused(self):
        with self.assertRaisesRegex(BrokerError, "escapes the execution root"):
            self.handle(self.start_request(checkout=str(self.execution_root / ".." / "repo")))
        self.assertEqual(self.launches, [])

    def test_a_symlink_escaping_the_execution_root_is_refused(self):
        link = self.execution_root / "escape"
        link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(BrokerError, "escapes the execution root"):
            self.handle(self.start_request(checkout=str(link / "repo")))
        self.assertEqual(self.launches, [])

    def test_a_duplicate_start_does_not_launch_twice(self):
        first = self.handle(self.start_request())
        second = self.handle(self.start_request())
        self.assertEqual(len(self.launches), 1)
        self.assertTrue(second.get("duplicate"))
        self.assertEqual(first["worker_id"], second["worker_id"])

    def test_a_forbidden_peer_is_refused(self):
        config = BrokerConfig(
            socket_path=self.config.socket_path, execution_root=self.config.execution_root,
            data_dir=self.root / "broker-data2", image_allowlist=("fixture:latest",),
            allowed_peer_uids=(1000,),
        )
        service = BrokerService(config, home=self.root / "home2")
        self.addCleanup(service.close)
        with self.assertRaisesRegex(BrokerError, "not allowed"):
            service.handle(self.start_request(), peer_uid=2000, peer_pid=1)
        self.assertEqual(self.launches, [])

    def test_cancelling_a_live_worker_removes_its_container(self):
        live = _Worker(
            worker_id="w-live", idempotency_key="run-1:attempt-1", request_digest="d",
            container="mcp-lab-broker-live", workspace_id=self.workspace_id,
            image="fixture:latest", state="running",
        )
        with self.service._lock:  # noqa: SLF001
            self.service._workers[live.worker_id] = live  # noqa: SLF001
        result = self.service.handle(
            {"operation": "worker.cancel", "worker_id": "w-live"}, peer_uid=None, peer_pid=1,
        )
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["state"], "cancelled")

    def test_recovery_marks_orphaned_intents_interrupted(self):
        orphan = _Worker(
            worker_id="w-orphan", idempotency_key="k", request_digest="d",
            container="mcp-lab-broker-orphan", workspace_id=self.workspace_id,
            image="fixture:latest", state="running",
        )
        self.service._store.record_intent(orphan)  # noqa: SLF001
        # A freshly constructed service reconciles on startup.
        BrokerService(self.config, home=self.root / "home3").close()
        intent = self.service._store.find_intent("k", "d")  # noqa: SLF001
        self.assertEqual(intent["state"], "interrupted")

    def test_a_rootless_daemon_lets_workers_run_as_the_default_user(self):
        def probe(argv, **kwargs):
            if "info" in argv:
                return ProcessResult(0, json.dumps(["name=rootless", "rootless"]), "")
            return ProcessResult(0, "", "")

        with patch("mcp_lab.broker.run_bounded_process", side_effect=probe):
            service = BrokerService(self.config, home=self.root / "home-rootless")
        self.addCleanup(service.close)
        self.assertTrue(service._rootless)  # noqa: SLF001
        service.handle(self.start_request(idempotency_key="run-2:attempt-1"), peer_uid=None, peer_pid=1)
        self.assertTrue(self.launches[-1]["rootless"])

    def test_an_undetectable_daemon_degrades_to_the_rootful_default(self):
        # The shared fixture answers every probe with empty stdout.
        self.assertFalse(self.service._rootless)  # noqa: SLF001

    def test_a_null_security_options_response_degrades_to_rootful(self):
        def probe(argv, **kwargs):
            if "info" in argv:
                return ProcessResult(0, "null", "")
            return ProcessResult(0, "", "")

        with patch("mcp_lab.broker.run_bounded_process", side_effect=probe):
            service = BrokerService(self.config, home=self.root / "home-null")
        self.addCleanup(service.close)
        self.assertFalse(service._rootless)  # noqa: SLF001

    def test_an_empty_image_allowlist_permits_nothing(self):
        # Fail closed: an empty allowlist is a deployment misconfiguration,
        # not an open door.
        from mcp_lab.broker import _validate_image
        with self.assertRaisesRegex(BrokerError, "not allowlisted"):
            _validate_image("fixture:latest", ())

    def test_a_service_without_an_allowlist_refuses_start(self):
        import dataclasses
        config = dataclasses.replace(self.config, image_allowlist=())
        service = BrokerService(config, home=self.root / "home-empty-allowlist")
        self.addCleanup(service.close)
        with self.assertRaisesRegex(BrokerError, "not allowlisted"):
            service.handle(self.start_request(), peer_uid=None, peer_pid=1)

    def test_reusing_an_idempotency_key_for_a_different_payload_is_refused(self):
        # The key is the attempt identity: reusing it for a changed payload
        # is refused instead of launching a second worker under the same key.
        first = self.handle(self.start_request())
        self.assertEqual(first["state"], "done")
        with self.assertRaisesRegex(BrokerError, "already used for a different request"):
            self.handle(self.start_request(argv=["/usr/local/bin/python", "-c", "print('other')"]))

    def test_an_unauditable_state_change_fails_closed_but_reads_survive(self):
        # A successful state-changing operation must never go unrecorded.
        with patch.object(self.service._store, "audit", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(BrokerError, "could not be audited"):
                self.handle(self.start_request())
            health = self.handle({"operation": "health"})
        self.assertEqual(health["status"], "ok")


    def test_the_requested_pids_limit_reaches_the_worker_launch(self):
        # The validated pids budget is part of the launch contract: accepting
        # a limit and silently capping it in the container would be a lie.
        result = self.handle(self.start_request(limits={"pids_limit": 128}))
        self.assertEqual(result["state"], "done")
        self.assertEqual(self.launches[0]["pids_limit"], 128)

    def test_the_default_pids_limit_is_forwarded_explicitly(self):
        self.handle(self.start_request())
        self.assertEqual(self.launches[0]["pids_limit"], 64)


class BrokerSocketTests(_BrokerTestCase):
    def setUp(self):
        super().setUp()
        self.service = BrokerService(self.config, home=self.root / "home")
        self.addCleanup(self.service.close)
        self.server = BrokerServer(self.service, self.config)
        self.server.start()
        self.addCleanup(self.server.stop)

    def test_health_and_start_over_a_real_socket(self):
        client = BrokerClient(self.config.socket_path)
        self.assertEqual(client.call({"operation": "health"}), {"status": "ok"})
        result = client.call({
            "operation": "worker.start", "idempotency_key": "sock-1",
            "workspace_id": self.workspace_id, "image": "fixture:latest",
            "argv": ["/bin/true"], "checkout": str(self.checkout),
        })
        self.assertEqual(result["state"], "done")
        self.assertEqual(result["stdout"], "checked\n")

    def test_the_socket_is_owner_only(self):
        mode = self.config.socket_path.stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_a_malformed_request_is_rejected_not_crashing(self):
        import socket as _socket

        connection = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        connection.connect(str(self.config.socket_path))
        connection.sendall(b"not json\n")
        buffer = b""
        while b"\n" not in buffer:
            chunk = connection.recv(4096)
            if not chunk:
                break
            buffer += chunk
        connection.close()
        payload = json.loads(buffer)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "invalid")

    def test_an_oversized_incomplete_request_is_refused_and_bounded(self):
        # The IPC buffer is bounded before parsing: a peer that never sends
        # a newline must not grow broker memory unboundedly.
        import socket as _socket
        from mcp_lab.broker import _MAX_LINE

        connection = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        connection.connect(str(self.config.socket_path))
        connection.sendall(b"x" * (_MAX_LINE + 4096))
        buffer = b""
        while b"\n" not in buffer:
            chunk = connection.recv(4096)
            if not chunk:
                break
            buffer += chunk
        connection.close()
        self.assertIn(b"request too large", buffer)


    def test_a_connection_beyond_the_cap_is_denied_not_queued_forever(self):
        # Every connection holds a thread; the broker must refuse extra peers
        # instead of growing without bound.
        import socket as _socket
        import time
        from mcp_lab import broker as broker_module

        held = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        self.addCleanup(held.close)
        held.connect(str(self.config.socket_path))
        with patch.object(broker_module, "_MAX_CONNECTIONS", 1):
            deadline = time.monotonic() + 5
            while self.server._connections < 1 and time.monotonic() < deadline:  # noqa: SLF001
                time.sleep(0.01)
            self.assertGreaterEqual(self.server._connections, 1)  # noqa: SLF001
            extra = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
            self.addCleanup(extra.close)
            extra.connect(str(self.config.socket_path))
            extra.settimeout(5)
            buffer = b""
            while b"\n" not in buffer:
                chunk = extra.recv(4096)
                if not chunk:
                    break
                buffer += chunk
        payload = json.loads(buffer)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "denied")
        self.assertIn("broker is busy", payload["error"]["message"])

    def test_a_deadline_turns_a_stalled_broker_into_a_bounded_error(self):
        # The coordinator must never block indefinitely on a peer that accepts
        # the connection but never answers.
        import socket as _socket
        import threading
        import time

        listener = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        listener.bind(str(self.root / "silent.sock"))
        listener.listen(1)
        self.addCleanup(listener.close)

        def accept_and_hold() -> None:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            time.sleep(2.0)
            connection.close()

        threading.Thread(target=accept_and_hold, daemon=True).start()
        client = BrokerClient(self.root / "silent.sock", timeout=0.3)
        started = time.monotonic()
        with self.assertRaises(BrokerError) as raised:
            client.call({"operation": "health"})
        self.assertEqual(raised.exception.code, "timeout")
        self.assertLess(time.monotonic() - started, 5.0)


class OrchestratorBrokerIntegrationTests(_BrokerTestCase):
    def test_the_coordinator_launches_a_docker_worker_through_the_broker(self):
        from mcp_lab import orchestrator
        from mcp_lab.broker import BrokerServer

        service = BrokerService(self.config, home=self.root / "home")
        self.addCleanup(service.close)
        server = BrokerServer(service, self.config)
        server.start()
        self.addCleanup(server.stop)

        with patch.dict(os.environ, {"MCP_LAB_BROKER_SOCKET": str(self.config.socket_path)}):
            result = orchestrator._launch(
                ["/usr/local/bin/python", "-m", "pytest"],
                self.checkout, self.root / "home",
                image="fixture:latest",
                workspace_id=self.workspace_id,
                idempotency_key="run-1:attempt-1:check",
            )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "checked\n")
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.launches[0]["image"], "fixture:latest")


class CoreHasNoDockerSocketTests(unittest.TestCase):
    def test_the_production_compose_topology_mounts_no_docker_socket_into_core(self):
        import re

        root = Path(__file__).resolve().parents[1]
        compose = (root / "compose.yaml").read_text()
        override_path = root / "compose.override.yaml"
        override = override_path.read_text() if override_path.exists() else ""
        for name, text in (("compose.yaml", compose), ("compose.override.yaml", override)):
            self.assertNotIn("docker.sock", text, f"{name} must not mount the Docker socket into Core")
            self.assertNotRegex(text, re.compile(r"/var/run/docker"))


if __name__ == "__main__":
    unittest.main()