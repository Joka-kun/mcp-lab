from __future__ import annotations

import base64
import errno
import hashlib
import json
import os
import stat
import subprocess
import tempfile
import threading
import time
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
    _MAX_RETAINED_TERMINAL_WORKERS,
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


def _handle(service, request):
    """Call the broker service with the peer identity the tests authorize."""
    return service.handle(request, peer_uid=None, peer_pid=4242)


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
        self.execution_root.chmod(0o750)
        self.checkout = self.execution_root / "checkout"
        # The coordinator stages attempt checkouts with `git init` plus a
        # depth-1 fetch from the registered workspace root; the broker
        # binding probe requires exactly that shape.
        subprocess.run(["git", "init", "-q", str(self.checkout)], check=True, timeout=30)
        base = subprocess.check_output(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True, timeout=30).strip()
        subprocess.run(
            ["git", "-C", str(self.checkout), "fetch", "--depth=1", "--no-tags",
             "--no-recurse-submodules", "--", str(self.repo), base],
            check=True, timeout=30,
        )
        subprocess.run(
            ["git", "-C", str(self.checkout), "checkout", "--detach", base],
            check=True, timeout=30,
        )
        self.expected_tree = subprocess.check_output(
            ["git", "-C", str(self.checkout), "write-tree"], text=True, timeout=30).strip()
        self.config = BrokerConfig(
            socket_path=self.root / "broker.sock",
            execution_root=self.execution_root,
            data_dir=self.root / "broker-data",
            workspace_root=self.execution_root,
            image_allowlist=("fixture:latest",),
            max_concurrent_workers=8,
        )
        self.launches: list[dict] = []

        def fake_launch(image, argv, workspace, home, variables, **kwargs):
            self.launches.append({"image": image, "argv": argv, "workspace": workspace,
                                  "variables": variables, **kwargs})
            return ProcessResult(0, "checked\n", "")

        self.launch_patch = patch("mcp_lab.docker_worker.launch", side_effect=fake_launch)
        self.launch_patch.start()
        self.addCleanup(self.launch_patch.stop)
        # The fixture mocks the broker's Docker-side bounded calls but lets
        # the Git binding probes run for real against the fixture repository.
        from mcp_lab import broker as broker_module

        real_runner = broker_module.run_bounded_process

        def bounded(argv, **kwargs):
            if argv and Path(argv[0]).name == "git":
                return real_runner(argv, **kwargs)
            return ProcessResult(0, "", "")

        self.remove_patch = patch("mcp_lab.broker.run_bounded_process", side_effect=bounded)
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
            "expected_tree": self.expected_tree,
            "limits": {"memory_bytes": 64 * 1024 * 1024, "cpus": 1, "timeout_seconds": 60},
        }
        request.update(overrides)
        return request


class BrokerServiceHomeTests(_BrokerTestCase):
    def test_default_private_home_is_host_visible_and_owner_only(self):
        service = BrokerService(self.config)
        home = service._home
        self.assertEqual(home, self.execution_root / "broker-home")
        self.assertTrue(home.is_relative_to(self.execution_root))
        info = home.lstat()
        self.assertTrue(stat.S_ISDIR(info.st_mode))
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o700)
        self.assertEqual(info.st_uid, os.getuid())
        service.close()
        self.assertFalse(home.exists())

    def test_default_private_home_forces_owner_only_under_setgid_parent(self):
        # A setgid execution_root leaks the setgid bit into new children; the
        # private home must still end up owner-only (0o700), not 0o2700.
        os.chmod(self.execution_root, 0o2770)
        self.addCleanup(os.chmod, self.execution_root, 0o755)
        service = BrokerService(self.config)
        info = service._home.lstat()
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o700)
        service.close()
    def test_default_private_home_rejects_a_symlink(self):
        home = self.execution_root / "broker-home"
        home.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "must be a real directory"):
            BrokerService(self.config)

    def test_default_private_home_rejects_overly_permissive_directory(self):
        home = self.execution_root / "broker-home"
        home.mkdir(mode=0o755)
        home.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "owner-only directory"):
            BrokerService(self.config)


class BrokerServiceTests(_BrokerTestCase):
    def setUp(self):
        super().setUp()
        self.service = BrokerService(self.config, home=self.root / "home")
        self.addCleanup(self.service.close)

    def handle(self, request, uid=None):
        return self.service.handle(request, peer_uid=uid, peer_pid=4242)

    def test_a_valid_start_launches_one_worker_and_audits_it(self):
        limits = {"cpus": 0.25, "memory_bytes": 64 * 1024 * 1024,
                  "pids_limit": 96, "timeout_seconds": 60}
        with patch("mcp_lab.broker.time.monotonic_ns", side_effect=[100_000_000, 102_500_000]):
            result = self.handle(self.start_request(limits=limits))
        self.assertEqual(result["state"], "done")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(set(result), {"worker_id", "state", "exit_code", "stdout", "stderr"})
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.launches[0]["image"], "fixture:latest")
        for field in limits:
            self.assertEqual(self.launches[0][field], limits[field])
        head = subprocess.check_output(
            ["git", "-C", str(self.checkout), "rev-parse", "HEAD"], text=True, timeout=30
        ).strip()
        with self.service._store._connect() as connection:  # noqa: SLF001
            audit, = connection.execute(
                "SELECT outcome, duration_ms, workspace_id, detail FROM broker_audit WHERE operation='worker.start'"
            ).fetchall()
        self.assertEqual((audit["outcome"], audit["workspace_id"]), ("ok", self.workspace_id))
        self.assertGreater(audit["duration_ms"], 0)
        self.assertEqual(json.loads(audit["detail"]), {
            "kind": "worker_launcher_baseline",
            "worker_id": result["worker_id"], "staged_head": head, "staged_tree": self.expected_tree,
            "limits": limits, "launcher_elapsed_ms": 2.5, "state": "done", "exit_code": 0,
        })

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
        with self.service._store._connect() as connection:
            first_audit, repeated_audit = connection.execute(
                "SELECT detail FROM broker_audit WHERE operation='worker.start' ORDER BY id"
            ).fetchall()
        self.assertEqual(json.loads(first_audit["detail"])["worker_id"], first["worker_id"])
        self.assertIsNone(repeated_audit["detail"])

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

    def test_rootless_broker_sidecar_passes_its_mapped_identity_to_workers(self):
        config = BrokerConfig(
            socket_path=self.root / "broker-sidecar.sock",
            execution_root=self.execution_root,
            data_dir=self.root / "broker-sidecar-data",
            workspace_root=self.execution_root,
            image_allowlist=("fixture:latest",),
            rootless_worker_user="65532:65532",
            rootless_worker_groups=(os.getgid(),),
            staging_gid=os.getgid(),
        )
        with patch.object(BrokerService, "_detect_rootless", return_value=True):
            service = BrokerService(config, home=self.root / "home-sidecar")
        self.addCleanup(service.close)

        result = service.handle(
            self.start_request(idempotency_key="run-sidecar:attempt-1"),
            peer_uid=65532,
            peer_pid=2,
        )

        self.assertEqual(result["state"], "done")
        self.assertTrue(self.launches[-1]["rootless"])
        self.assertEqual(self.launches[-1]["rootless_user"], "65532:65532")
        self.assertEqual(self.launches[-1]["rootless_groups"], (os.getgid(),))

    def test_broker_config_rejects_invalid_rootless_worker_identity_at_startup(self):
        for value in ("65532", "65536:65532", "-1:0", "root:root", "1:2:3"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "rootless_worker_user"):
                    BrokerConfig(
                        socket_path=self.root / "invalid-broker.sock",
                        execution_root=self.execution_root,
                        data_dir=self.root / "invalid-broker-data",
                        workspace_root=self.execution_root,
                        image_allowlist=("fixture:latest",),
                        rootless_worker_user=value,
                    )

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

    def test_worker_inputs_live_under_the_daemon_readable_staging_root(self):
        # The inputs bind source must be resolvable by the rootless daemon,
        # so the Broker places it under the staging root, not the private home.
        self.handle(self.start_request())
        inputs_dir = Path(self.launches[0]["inputs_dir"])
        self.assertTrue(inputs_dir.is_relative_to(self.service._staging_root))
        self.assertTrue(inputs_dir.name.startswith("inputs-"))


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
        health = client.call({"operation": "health"})
        self.assertEqual(health["status"], "ok")
        self.assertIn("effective_worker_slots", health)
        self.assertIn("available", health)
        self.assertIn("limits", health)
        result = client.call({
            "operation": "worker.start", "idempotency_key": "sock-1",
            "workspace_id": self.workspace_id, "image": "fixture:latest",
            "argv": ["/bin/true"], "checkout": str(self.checkout),
            "expected_tree": self.expected_tree,
            "limits": {"cpus": 0.125},
        })
        self.assertEqual(result["state"], "done")
        self.assertEqual(result["stdout"], "checked\n")
        self.assertEqual(self.launches[0]["cpus"], 0.125)

    def test_nonfinite_or_overlimit_cpu_is_refused_before_any_reservation(self):
        client = BrokerClient(self.config.socket_path, timeout=5)
        with patch.object(self.service._store, "try_reserve") as reserve:
            for cpus, code in (
                (float("nan"), "invalid"), (float("inf"), "invalid"),
                (float("-inf"), "invalid"), (8.125, "resource_impossible"),
                (10**400, "resource_impossible"),
            ):
                with self.subTest(cpus=cpus):
                    with self.assertRaises(BrokerError) as refused:
                        client.call(self.start_request(limits={"cpus": cpus}))
                    self.assertEqual(refused.exception.code, code)
                    self.assertIn("cpus", str(refused.exception))
            reserve.assert_not_called()
        self.assertEqual(self.launches, [])
        with self.service._store._connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM broker_intents").fetchone()[0], 0)

    def test_worker_audit_does_not_treat_exit_codes_or_worker_output_as_causes(self):
        client = BrokerClient(self.config.socket_path)
        forged = '{"OOMKilled":true,"memory_peak_bytes":1,"secret":"worker-output"}'
        for code in (124, 137):
            with self.subTest(code=code):
                with patch("mcp_lab.docker_worker.launch", return_value=ProcessResult(code, forged, forged)):
                    result = client.call(self.start_request(
                        idempotency_key=f"failure-{code}", argv=["/bin/false", "secret-argument"]
                    ))
                self.assertEqual(result, {
                    "worker_id": result["worker_id"], "state": "failed", "exit_code": code,
                    "stdout": forged, "stderr": forged,
                })
                with self.service._store._connect() as connection:
                    detail = connection.execute(
                        "SELECT detail FROM broker_audit WHERE operation='worker.start' ORDER BY id DESC LIMIT 1"
                    ).fetchone()[0]
                self.assertNotIn("secret", detail)
                self.assertNotIn(str(self.checkout), detail)
                baseline = json.loads(detail)
                self.assertEqual(set(baseline), {
                    "kind", "worker_id", "staged_head", "staged_tree", "limits",
                    "launcher_elapsed_ms", "state", "exit_code",
                })
                self.assertEqual((baseline["state"], baseline["exit_code"]), ("failed", code))

    def test_cancelled_and_in_flight_duplicate_workers_do_not_add_timing_samples(self):
        from concurrent.futures import ThreadPoolExecutor

        request = self.start_request()
        started, released = threading.Event(), threading.Event()

        def launch(*args, **kwargs):
            started.set()
            if not released.wait(5):
                raise TimeoutError("fixture failed to release the launcher")
            return ProcessResult(137, "", "")

        with patch("mcp_lab.docker_worker.launch", side_effect=launch), ThreadPoolExecutor(1) as pool:
            future = pool.submit(BrokerClient(self.config.socket_path).call, request)
            try:
                self.assertTrue(started.wait(5))
                client = BrokerClient(self.config.socket_path)
                duplicate = client.call(request)
                self.assertTrue(duplicate["duplicate"])
                self.assertEqual(duplicate["state"], "running")
                cancelled = client.call({"operation": "worker.cancel", "worker_id": duplicate["worker_id"]})
                self.assertTrue(cancelled["cancelled"])
            finally:
                released.set()
            self.assertEqual(future.result(timeout=5)["state"], "cancelled")
        with self.service._store._connect() as connection:
            audited = connection.execute(
                "SELECT detail FROM broker_audit WHERE operation='worker.start' ORDER BY id"
            ).fetchall()
        self.assertEqual([row["detail"] for row in audited], [None, None])

    def test_stop_terminates_accept_thread_without_interrupting_active_work(self):
        entered = threading.Event()
        finish = threading.Event()
        result = []
        original_handle = self.service.handle

        def blocked_handle(*args, **kwargs):
            entered.set()
            self.assertTrue(finish.wait(2.0))
            return original_handle(*args, **kwargs)

        listener_thread = self.server._accept_thread
        self.assertIsNotNone(listener_thread)
        with patch.object(self.service, "handle", side_effect=blocked_handle):
            client_thread = threading.Thread(
                target=lambda: result.append(BrokerClient(self.config.socket_path).call(
                    {"operation": "health"})))
            client_thread.start()
            self.assertTrue(entered.wait(2.0))
            self.server.stop()
            self.assertFalse(listener_thread.is_alive())
            self.assertTrue(client_thread.is_alive())
            finish.set()
            client_thread.join(timeout=2.0)

        self.assertFalse(client_thread.is_alive())
        self.assertEqual(result[0]["status"], "ok")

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
        from dataclasses import replace

        held = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
        self.addCleanup(held.close)
        held.connect(str(self.config.socket_path))
        with patch.object(self.server, "_config", replace(self.config, max_connections=1)):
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
        self.assertEqual(payload["error"]["code"], "admission")
        self.assertIn("broker is busy", payload["error"]["message"])

    def test_incomplete_frames_release_slot_with_absolute_deadline(self):
        import socket as _socket
        from dataclasses import replace

        for drip in (False, True):
            with self.subTest(drip=drip), patch(
                "mcp_lab.broker._IPC_FRAME_TIMEOUT_SECONDS", 0.4,
            ), patch.object(self.server, "_config", replace(self.config, max_connections=1)):
                with _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM) as held:
                    held.connect(str(self.config.socket_path))
                    held.sendall(b"{")
                    deadline = time.monotonic() + 2.0
                    while self.server._connections == 0 and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertEqual(self.server._connections, 1)
                    if drip:
                        deadline = time.monotonic() + 1.5
                        while self.server._connections and time.monotonic() < deadline:
                            try:
                                held.sendall(b" ")
                            except OSError:
                                break
                            time.sleep(0.04)
                    else:
                        held.settimeout(1.5)
                        self.assertEqual(held.recv(1), b"")
                    deadline = time.monotonic() + 0.1
                    while self.server._connections and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertEqual(self.server._connections, 0)
                    self.assertEqual(BrokerClient(self.config.socket_path, timeout=2).call(
                        {"operation": "health"})["status"], "ok")
                    # The health client closes before its server handler necessarily
                    # releases the only admission slot. Drain that connection before
                    # the next subtest so it tests the frame deadline, not admission.
                    deadline = time.monotonic() + 2.0
                    while self.server._connections and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertEqual(self.server._connections, 0)

    def test_frame_deadline_does_not_limit_operation_execution(self):
        original_handle = self.service.handle

        def slow_handle(*args, **kwargs):
            time.sleep(0.3)
            return original_handle(*args, **kwargs)

        with patch("mcp_lab.broker._IPC_FRAME_TIMEOUT_SECONDS", 0.1), patch.object(
            self.service, "handle", side_effect=slow_handle,
        ):
            self.assertEqual(BrokerClient(self.config.socket_path, timeout=2).call(
                {"operation": "health"})["status"], "ok")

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
                expected_tree=subprocess.check_output(
                    ["git", "-C", str(self.checkout), "write-tree"],
                    text=True, timeout=30).strip(),
            )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "checked\n")
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.launches[0]["image"], "fixture:latest")


class CoreHasNoDockerSocketTests(unittest.TestCase):
    def test_rootless_compose_mounts_docker_socket_only_into_broker(self):
        import re

        root = Path(__file__).resolve().parents[1]
        base = (root / "compose.yaml").read_text()
        override = (root / "deploy" / "compose.minipc.yaml").read_text()

        def service_block(document: str, name: str) -> str:
            match = re.search(rf"(?m)^  {re.escape(name)}:\s*$", document)
            self.assertIsNotNone(match, f"Compose service {name!r} is missing")
            start = match.end()
            following = re.search(r"(?m)^  [A-Za-z0-9_-]+:\s*$", document[start:])
            end = start + following.start() if following else len(document)
            return document[start:end]

        base_core = service_block(base, "mcp")
        base_broker = service_block(base, "broker")
        core = service_block(override, "mcp")
        broker = service_block(override, "broker")

        self.assertIn("MCP_LAB_EXECUTION_MODE: broker", base_core)
        self.assertNotIn("docker.sock", base_core + core)
        self.assertNotIn("/var/run/docker", base_core + core)
        self.assertNotIn("MCP_LAB_DOCKER_SOCKET_DIR", core)
        self.assertIn("MCP_LAB_BROKER_SOCKET: /var/lib/mcp-lab/.state/run/broker.sock", core)
        self.assertNotIn("MCP_LAB_BROKER_DOCKER_GID", core)

        self.assertIn("MCP_LAB_DOCKER_SOCKET_DIR", broker)
        self.assertIn("target: /run/docker-host\n        read_only: true", broker)
        self.assertIn("unix:///run/docker-host/docker.sock", broker)
        # Both flavors share the base service's confinement. The rootless
        # overlay must not replace it when adding its host-specific mounts.
        for policy in (
            "read_only: true",
            "network_mode: none",
            "cap_drop: [ALL]",
            "security_opt: [no-new-privileges:true]",
            'user: "65532:65532"',
        ):
            key = policy.split(":", 1)[0]
            self.assertIn(f"\n    {policy}\n", base_broker)
            self.assertNotIn(f"\n    {key}:", broker)
        self.assertIn("group_add:", broker)
        self.assertIn("MCP_LAB_BROKER_DOCKER_GID", broker)
        self.assertIn("--rootless-worker-user", broker)
        self.assertIn('65532:65532', broker)
        self.assertIn("--rootless-worker-group-add", broker)
        self.assertIn("--staging-gid", broker)
        self.assertNotIn("docker.sock", core, "Core must never receive the Docker socket")


class BrokerAdmissionTests(_BrokerTestCase):
    """Independent aggregate admission: the broker protects its own budgets."""

    def setUp(self):
        super().setUp()
        self.gate = threading.Event()

    def _service(self, **budgets):
        from dataclasses import replace

        config = replace(self.config, **budgets)
        service = BrokerService(config, home=self.root / "home")
        self.addCleanup(service.close)
        return service

    def _blocking_launch(self):
        def blocking(image, argv, workspace, home, variables, **kwargs):
            self.launches.append(kwargs)
            self.gate.wait(10)
            return ProcessResult(0, "checked\n", "")

        return patch("mcp_lab.docker_worker.launch", side_effect=blocking)

    def _reservation_count(self, service):
        with service._store._connect() as connection:  # noqa: SLF001
            return connection.execute(
                "SELECT COUNT(*) FROM broker_reservations").fetchone()[0]

    def test_extra_concurrent_worker_is_refused_and_budget_recovers(self):
        import threading

        service = self._service(max_concurrent_workers=1)
        completed: list = []
        with self._blocking_launch():
            worker = threading.Thread(
                target=lambda: completed.append(
                    _handle(service, self.start_request(idempotency_key="adm-1"))),
                daemon=True,
            )
            worker.start()
            deadline = time.monotonic() + 5
            while len(self.launches) < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(len(self.launches), 1)
            with self.assertRaises(BrokerError) as raised:
                _handle(service, self.start_request(idempotency_key="adm-2"))
            self.assertEqual(raised.exception.code, "admission")
            # A refused request leaves no intent and no reservation behind.
            self.assertIsNone(service._store.find_intent_by_key("adm-2"))  # noqa: SLF001
            self.assertEqual(self._reservation_count(service), 1)
            self.gate.set()
            worker.join(timeout=10)
        self.assertEqual(completed[0]["state"], "done")
        self.assertEqual(self._reservation_count(service), 0)
        result = _handle(service, self.start_request(idempotency_key="adm-3"))
        self.assertEqual(result["state"], "done")

    def test_total_memory_budget_refuses_an_oversized_worker(self):
        import threading

        service = self._service(max_total_memory_bytes=3 * 1024 * 1024 * 1024)
        with self._blocking_launch():
            worker = threading.Thread(
                target=lambda: _handle(service, self.start_request(
                    idempotency_key="mem-1",
                    limits={"memory_bytes": 2 * 1024 * 1024 * 1024})),
                daemon=True,
            )
            worker.start()
            deadline = time.monotonic() + 5
            while len(self.launches) < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            with self.assertRaisesRegex(BrokerError, "memory budget"):
                _handle(service, self.start_request(
                    idempotency_key="mem-2",
                    limits={"memory_bytes": 2 * 1024 * 1024 * 1024}))
            self.gate.set()
            worker.join(timeout=10)

    def test_total_cpu_and_pids_budgets_refuse_oversized_workers(self):
        import threading

        cpu_service = self._service(max_total_cpus=1.5)
        with self._blocking_launch():
            worker = threading.Thread(
                target=lambda: _handle(cpu_service, self.start_request(
                    idempotency_key="cpu-1", limits={"cpus": 1})),
                daemon=True,
            )
            worker.start()
            deadline = time.monotonic() + 5
            while len(self.launches) < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            with self.assertRaisesRegex(BrokerError, "CPU budget"):
                _handle(cpu_service, self.start_request(
                    idempotency_key="cpu-2", limits={"cpus": 1}))
            self.gate.set()
            worker.join(timeout=10)

        pids_service = self._service(max_total_pids=100)
        self.launches.clear()
        # The CPU phase released the shared gate: this phase needs a fresh
        # one so the first worker really holds its reservation.
        self.gate = threading.Event()
        with self._blocking_launch():
            worker = threading.Thread(
                target=lambda: _handle(pids_service, self.start_request(
                    idempotency_key="pid-1", limits={"pids_limit": 64})),
                daemon=True,
            )
            worker.start()
            deadline = time.monotonic() + 5
            while len(self.launches) < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            with self.assertRaisesRegex(BrokerError, "PIDs budget"):
                _handle(pids_service, self.start_request(
                    idempotency_key="pid-2", limits={"pids_limit": 64}))
            self.gate.set()
            worker.join(timeout=10)

    def test_reservation_is_released_after_a_launch_failure(self):
        service = self._service()
        with patch("mcp_lab.docker_worker.launch", side_effect=RuntimeError("boom")):
            with self.assertRaises(BrokerError):
                _handle(service, self.start_request())
        self.assertEqual(self._reservation_count(service), 0)
        with service._store._connect() as connection:
            row = connection.execute(
                "SELECT outcome, detail FROM broker_audit WHERE operation='worker.start'"
            ).fetchone()
        self.assertEqual(tuple(row), ("denied", "worker launch failed: boom"))

    def test_restart_reconciles_orphan_reservations(self):
        from dataclasses import replace

        service = self._service()
        refusal, _ = service._store.try_reserve(  # noqa: SLF001
            "restarted-worker", cpus=1.0, memory_bytes=1024 * 1024 * 1024, pids=64,
            max_concurrent_workers=8, max_total_cpus=8.0,
            max_total_memory_bytes=8 * 1024 * 1024 * 1024, max_total_pids=256,
        )
        self.assertIsNone(refusal)
        self.assertEqual(self._reservation_count(service), 1)
        service.close()
        restarted = BrokerService(replace(self.config), home=self.root / "home")
        self.addCleanup(restarted.close)
        self.assertEqual(self._reservation_count(restarted), 0)

    def test_repeated_release_is_a_safe_no_op(self):
        service = self._service()
        refusal, _ = service._store.try_reserve(  # noqa: SLF001
            "double-worker", cpus=1.0, memory_bytes=1024 * 1024 * 1024, pids=64,
            max_concurrent_workers=8, max_total_cpus=8.0,
            max_total_memory_bytes=8 * 1024 * 1024 * 1024, max_total_pids=256,
        )
        self.assertIsNone(refusal)
        self.assertEqual(service._store.release("double-worker"), 1)  # noqa: SLF001
        self.assertEqual(service._store.release("double-worker"), 0)  # noqa: SLF001


class BrokerBindingTests(_BrokerTestCase):
    """Workspace-to-checkout provenance binding."""

    def setUp(self):
        super().setUp()
        self.service = BrokerService(self.config, home=self.root / "home")
        self.addCleanup(self.service.close)

    def _stage(self, source: Path, name: str) -> Path:
        checkout = self.execution_root / name
        subprocess.run(["git", "init", "-q", str(checkout)], check=True, timeout=30)
        base = subprocess.check_output(
            ["git", "-C", str(source), "rev-parse", "HEAD"], text=True, timeout=30).strip()
        subprocess.run(
            ["git", "-C", str(checkout), "fetch", "--depth=1", "--no-tags",
             "--no-recurse-submodules", "--", str(source), base],
            check=True, timeout=30,
        )
        subprocess.run(
            ["git", "-C", str(checkout), "checkout", "--detach", base],
            check=True, timeout=30,
        )
        return checkout

    def test_a_checkout_staged_from_the_workspace_is_accepted(self):
        result = _handle(self.service, self.start_request())
        self.assertEqual(result["state"], "done")

    def test_registered_workspace_object_probe_has_exact_scoped_git_trust(self):
        from mcp_lab import broker as broker_module

        runner = broker_module.run_bounded_process
        probes = []

        def simulate_foreign_owner(argv, **kwargs):
            if argv[:3] == ["git", "-C", str(self.repo)] and "cat-file" in argv:
                probes.append(argv)
                if argv[3:5] != ["-c", f"safe.directory={self.repo}"]:
                    return ProcessResult(128, "", "fatal: detected dubious ownership")
            return runner(argv, **kwargs)

        with patch("mcp_lab.broker.run_bounded_process", side_effect=simulate_foreign_owner):
            result = _handle(self.service, self.start_request())
        self.assertEqual(result["state"], "done")
        self.assertTrue(probes)
        self.assertTrue(all(p[3:5] == ["-c", f"safe.directory={self.repo}"] for p in probes))

    def test_a_checkout_from_another_repository_is_refused(self):
        other = self.root / "other"
        other.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=other, check=True, timeout=30)
        (other / "foreign.txt").write_text("foreign project\n")
        subprocess.run(["git", "add", "foreign.txt"], cwd=other, check=True, timeout=30)
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "foreign"],
            cwd=other, check=True, timeout=30,
        )
        checkout = self._stage(other, "foreign-checkout")
        with self.assertRaises(BrokerError) as raised:
            _handle(self.service, self.start_request(checkout=str(checkout)))
        self.assertEqual(raised.exception.code, "binding")

    def test_a_non_git_checkout_is_refused(self):
        plain = self.execution_root / "plain"
        plain.mkdir()
        (plain / "value.txt").write_text("not a repository\n")
        with self.assertRaisesRegex(BrokerError, "standalone Git repository"):
            _handle(self.service, self.start_request(checkout=str(plain)))

    def test_a_symlinked_git_directory_is_refused(self):
        real = self.root / "real-git"
        real.mkdir()
        checkout = self.execution_root / "linked"
        checkout.mkdir()
        (checkout / ".git").symlink_to(real, target_is_directory=True)
        with self.assertRaisesRegex(BrokerError, "standalone Git repository"):
            _handle(self.service, self.start_request(checkout=str(checkout)))

    def test_an_escaping_checkout_is_refused(self):
        outside = self.root / "outside"
        _git(outside)
        link = self.execution_root / "escape"
        link.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(BrokerError):
            _handle(self.service, self.start_request(checkout=str(link)))


class BrokerBindingStrengtheningTests(_BrokerTestCase):
    """Content-level binding: fetch provenance, staged-copy verification."""

    def setUp(self):
        super().setUp()
        self.service = BrokerService(self.config, home=self.root / "home")
        self.addCleanup(self.service.close)

    def test_a_checkout_not_fetched_from_the_workspace_is_refused(self):
        fetch_head = self.checkout / ".git" / "FETCH_HEAD"
        fetch_head.write_text(
            "0000000000000000000000000000000000000000\t\t'x' of /somewhere/else\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(BrokerError, "not fetched from the registered workspace"):
            _handle(self.service, self.start_request())

    def test_the_worker_receives_a_verified_copy_of_a_staged_candidate(self):
        # A staged candidate is legitimate: the coordinator applies the
        # patch with `git apply --index` before verification. The worker
        # must receive exactly that content, from the broker-private copy.
        (self.checkout / "value.txt").write_text("modified\n")
        (self.checkout / "extra.txt").write_text("added\n")
        subprocess.run(["git", "-C", str(self.checkout), "add", "-A"], check=True, timeout=30)
        # The legitimate flow declares the tree verified after applying the
        # candidate (`git apply --index`), exactly like the coordinator.
        staged_tree = subprocess.check_output(
            ["git", "-C", str(self.checkout), "write-tree"], text=True, timeout=30).strip()
        captured: dict = {}

        def spy(image, argv, workspace, home, variables, **kwargs):
            captured["workspace"] = Path(workspace)
            captured["value"] = (Path(workspace) / "value.txt").read_text()
            captured["extra"] = (Path(workspace) / "extra.txt").read_text()
            return ProcessResult(0, "checked\n", "")

        with patch("mcp_lab.docker_worker.launch", side_effect=spy):
            result = _handle(self.service, self.start_request(expected_tree=staged_tree))
        self.assertEqual(result["state"], "done")
        self.assertNotEqual(captured["workspace"], self.checkout)
        self.assertIn("broker-staging", str(captured["workspace"]))
        self.assertEqual(captured["value"], "modified\n")
        self.assertEqual(captured["extra"], "added\n")
        # The broker-private staging copy is removed after the worker ends.
        self.assertFalse(captured["workspace"].exists())

    def test_staged_checkout_is_readable_by_daemon_group_but_not_group_writable(self):
        captured: dict = {}

        def inspect(image, argv, workspace, home, variables, **kwargs):
            staged = Path(workspace)
            staged_info = staged.stat()
            sample_info = (staged / "value.txt").stat()
            captured.update(
                workspace=staged,
                staged_gid=staged_info.st_gid,
                staged_mode=stat.S_IMODE(staged_info.st_mode),
                sample_gid=sample_info.st_gid,
                sample_mode=stat.S_IMODE(sample_info.st_mode),
            )
            return ProcessResult(0, "checked\\n", "")

        with patch("mcp_lab.docker_worker.launch", side_effect=inspect):
            result = _handle(self.service, self.start_request())

        self.assertEqual(result["state"], "done")
        self.assertEqual(captured["workspace"].parent, self.service._staging_root)
        self.assertEqual(captured["staged_gid"], os.getgid())
        self.assertEqual(captured["sample_gid"], os.getgid())
        self.assertTrue(captured["staged_mode"] & stat.S_IRGRP)
        self.assertTrue(captured["staged_mode"] & stat.S_IXGRP)
        self.assertFalse(captured["staged_mode"] & stat.S_IWGRP)
        self.assertTrue(captured["sample_mode"] & stat.S_IRGRP)
        self.assertFalse(captured["sample_mode"] & stat.S_IWGRP)
        self.assertFalse(captured["workspace"].exists())

    def test_content_substituted_during_staging_is_refused(self):
        import shutil as shutil_module

        real_copytree = shutil_module.copytree

        def substitute(source, destination, *args, **kwargs):
            result = real_copytree(source, destination, *args, **kwargs)
            # Only the broker's top-level copy of the fixture checkout is
            # substituted; internal recursive copy calls pass untouched.
            if Path(source) == self.checkout:
                (Path(destination) / "value.txt").write_text("substituted\n")
            return result

        with patch.object(shutil_module, "copytree", side_effect=substitute):
            with self.assertRaisesRegex(BrokerError, "changed during staging"):
                _handle(self.service, self.start_request())
        self.assertEqual(self.launches, [])

    def test_partial_stage_copy_failure_removes_only_that_attempt(self):
        stage_root = self.service._staging_root
        neighbor = stage_root / "neighbor"
        neighbor.mkdir()
        marker = neighbor / "keep.txt"
        marker.write_text("neighbor\n")
        copy_file = self.service._copy_stage_file
        copied = []

        def partial_copy(source, destination):
            if Path(source) == self.checkout / "value.txt":
                raise OSError(errno.ENOSPC, "fixture disk full")
            copied.append(copy_file(source, destination))
            return copied[-1]

        with patch.object(self.service, "_copy_stage_file", side_effect=partial_copy):
            with self.assertRaisesRegex(BrokerError, "fixture disk full"):
                _handle(self.service, self.start_request())
        self.assertTrue(copied, "the native copytree must have copied some files")
        self.assertEqual(list(stage_root.iterdir()), [neighbor])
        self.assertEqual(marker.read_text(), "neighbor\n")
        self.assertEqual(self.launches, [])

    def test_completed_copy_is_removed_if_staged_git_probe_fails(self):
        from mcp_lab import broker

        stage_root = self.service._staging_root
        git_state = broker._checkout_git_state

        def probe(checkout):
            if checkout.is_relative_to(stage_root):
                self.assertEqual((checkout / "value.txt").read_text(), "before\n")
                raise BrokerError("fixture staged Git probe failed", code="binding")
            return git_state(checkout)

        with patch.object(broker, "_checkout_git_state", side_effect=probe):
            with self.assertRaisesRegex(BrokerError, "fixture staged Git probe failed"):
                _handle(self.service, self.start_request())
        self.assertEqual(list(stage_root.iterdir()), [])
        self.assertEqual(self.launches, [])

    def test_stage_refuses_preexisting_destination_without_cleanup(self):
        stage_root = self.service._staging_root
        existing = stage_root / "prior-stage"
        existing.mkdir()
        marker = existing / "keep.txt"
        marker.write_text("existing\n")
        link = stage_root / "prior-link"
        link.symlink_to(existing, target_is_directory=True)
        dangling = stage_root / "dangling"
        dangling.symlink_to(stage_root / "not-present", target_is_directory=True)

        for path in (existing, link, dangling):
            with self.subTest(path=path.name), self.assertRaises(FileExistsError):
                self.service._stage_checkout(self.checkout, path.name, self.expected_tree)
        self.assertTrue(link.is_symlink())
        self.assertTrue(dangling.is_symlink())
        self.assertEqual(link.readlink(), existing)
        self.assertEqual(marker.read_text(), "existing\n")

    def test_a_staged_copy_substituted_before_mount_never_reaches_the_worker(self):
        # The substitution window between the binding probe and the Docker
        # bind mount: mutate the original checkout after the probe ran.
        service = self.service
        original_stage = service._stage_checkout  # noqa: SLF001

        def stage_then_mutate(checkout, worker_id, expected_tree):
            staged = original_stage(checkout, worker_id, expected_tree)
            (self.checkout / "value.txt").write_text("mutated-after-staging\n")
            return staged

        captured: dict = {}

        def spy(image, argv, workspace, home, variables, **kwargs):
            captured["value"] = (Path(workspace) / "value.txt").read_text()
            return ProcessResult(0, "checked\n", "")

        with patch.object(service, "_stage_checkout", side_effect=stage_then_mutate):  # noqa: SLF001
            with patch("mcp_lab.docker_worker.launch", side_effect=spy):
                result = _handle(service, self.start_request())
        self.assertEqual(result["state"], "done")
        # The worker sees the frozen staged copy, not the mutated original.
        self.assertEqual(captured["value"], "before\n")

    def test_symlinked_content_is_preserved_in_the_staged_copy(self):
        target = self.root / "target.txt"
        target.write_text("linked\n")
        (self.checkout / "link.txt").symlink_to(target)
        # A legitimate patch addition is staged (`git apply --index`), which
        # keeps the checkout inside the staged-only-differences invariant.
        subprocess.run(
            ["git", "-C", str(self.checkout), "add", "link.txt"], check=True, timeout=30)
        staged_tree = subprocess.check_output(
            ["git", "-C", str(self.checkout), "write-tree"], text=True, timeout=30).strip()
        captured: dict = {}

        def spy(image, argv, workspace, home, variables, **kwargs):
            captured["is_symlink"] = (Path(workspace) / "link.txt").is_symlink()
            return ProcessResult(0, "checked\n", "")

        with patch("mcp_lab.docker_worker.launch", side_effect=spy):
            result = _handle(self.service, self.start_request(expected_tree=staged_tree))
        self.assertEqual(result["state"], "done")
        self.assertTrue(captured["is_symlink"])


class BrokerBindingForgeryTests(_BrokerTestCase):
    """Regressions for the provenance-forgery probe (six attack classes)."""

    def setUp(self):
        super().setUp()
        self.service = BrokerService(self.config, home=self.root / "home")
        self.addCleanup(self.service.close)

    def _second_repo(self) -> Path:
        other = self.root / "other"
        other.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=other, check=True, timeout=30)
        (other / "other.txt").write_text("other project\n")
        subprocess.run(["git", "add", "other.txt"], cwd=other, check=True, timeout=30)
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "other"],
            cwd=other, check=True, timeout=30)
        return other

    def _rewrite_fetch_head(self, checkout: Path, source: Path, sha: str) -> None:
        (checkout / ".git" / "FETCH_HEAD").write_text(
            f"{sha}\t\t'{sha}' of {source}\n", encoding="utf-8")

    def test_a_recorded_fetch_commit_mismatch_is_refused(self):
        self._rewrite_fetch_head(self.checkout, self.repo, "0" * 40)
        with self.assertRaisesRegex(BrokerError, "does not match the worker checkout HEAD"):
            _handle(self.service, self.start_request())

    def test_a_foreign_object_store_is_refused(self):
        info = self.checkout / ".git" / "objects" / "info"
        info.mkdir(exist_ok=True)
        (info / "alternates").write_text(
            str(self._second_repo() / ".git" / "objects") + "\n")
        with self.assertRaisesRegex(BrokerError, "foreign object store"):
            _handle(self.service, self.start_request())

    def test_a_configured_remote_is_refused(self):
        other = self._second_repo()
        subprocess.run(
            ["git", "-C", str(self.checkout), "remote", "add", "origin", str(other)],
            check=True, timeout=30)
        with self.assertRaisesRegex(BrokerError, "must not configure remotes"):
            _handle(self.service, self.start_request())

    def test_a_non_shallow_checkout_is_refused(self):
        (self.checkout / ".git" / "shallow").unlink()
        with self.assertRaisesRegex(BrokerError, "depth-1 staging fetch"):
            _handle(self.service, self.start_request())

    def test_unstaged_forgery_under_a_valid_head_is_refused(self):
        (self.checkout / "value.txt").write_text("forged\n")
        with self.assertRaisesRegex(BrokerError, "unstaged or untracked"):
            _handle(self.service, self.start_request())

    def test_untracked_forgery_is_refused(self):
        (self.checkout / "stray.txt").write_text("stray\n")
        with self.assertRaisesRegex(BrokerError, "unstaged or untracked"):
            _handle(self.service, self.start_request())

    def test_foreign_content_under_a_shared_commit_is_refused(self):
        # A clone-based sibling shares the fixture commit. Staging from the
        # sibling at the shared commit, copying the sibling's newer content
        # into the worktree and rewriting the fetch provenance must still
        # fail: the differences are unstaged/untracked.
        import shutil as shutil_module

        sibling = self.root / "sibling"
        subprocess.run(["git", "clone", "-q", str(self.repo), str(sibling)],
                       check=True, timeout=60)
        (sibling / "value.txt").write_text("sibling content\n")
        (sibling / "sibling.txt").write_text("sibling only\n")
        subprocess.run(["git", "-C", str(sibling), "add", "-A"], check=True, timeout=30)
        subprocess.run(
            ["git", "-C", str(sibling), "-c", "user.name=T",
             "-c", "user.email=t@example.test", "commit", "-qm", "sibling"],
            check=True, timeout=30)
        shared = subprocess.check_output(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True, timeout=30).strip()
        checkout = self.execution_root / "shared-commit"
        subprocess.run(["git", "init", "-q", str(checkout)], check=True, timeout=30)
        subprocess.run(
            ["git", "-C", str(checkout), "fetch", "-q", "--depth=1", "--no-tags",
             "--no-recurse-submodules", "--", str(sibling), shared],
            check=True, timeout=30)
        subprocess.run(
            ["git", "-C", str(checkout), "checkout", "-q", "--detach", shared],
            check=True, timeout=30)
        for name in ("value.txt", "sibling.txt"):
            shutil_module.copyfile(sibling / name, checkout / name)
        self._rewrite_fetch_head(checkout, self.repo, shared)
        with self.assertRaisesRegex(BrokerError, "unstaged or untracked"):
            _handle(self.service, self.start_request(checkout=str(checkout)))

    def test_a_deliberately_staged_forgery_is_the_documented_boundary(self):
        # The intended candidate is known only to the Core: a compromised
        # Core can declare a forged tree, and the structural checks cannot
        # distinguish it from a legitimate candidate. Containment is the
        # isolated worker, the frozen verified copy and the audited
        # declaration. This test pins that boundary.
        (self.checkout / "value.txt").write_text("staged forgery\n")
        subprocess.run(["git", "-C", str(self.checkout), "add", "-A"], check=True, timeout=30)
        forged_tree = subprocess.check_output(
            ["git", "-C", str(self.checkout), "write-tree"], text=True, timeout=30).strip()
        captured: dict = {}

        def spy(image, argv, workspace, home, variables, **kwargs):
            captured["value"] = (Path(workspace) / "value.txt").read_text()
            return ProcessResult(0, "checked\n", "")

        with patch("mcp_lab.docker_worker.launch", side_effect=spy):
            result = _handle(self.service, self.start_request(expected_tree=forged_tree))
        self.assertEqual(result["state"], "done")
        self.assertEqual(captured["value"], "staged forgery\n")


class BrokerAttemptTreeTests(_BrokerTestCase):
    """Binding of worker content to the per-attempt verified tree."""

    def setUp(self):
        super().setUp()
        self.service = BrokerService(self.config, home=self.root / "home")
        self.addCleanup(self.service.close)

    def test_a_missing_expected_tree_is_refused(self):
        request = self.start_request()
        del request["expected_tree"]
        with self.assertRaisesRegex(BrokerError, "expected_tree"):
            _handle(self.service, request)

    def test_a_malformed_expected_tree_is_refused(self):
        with self.assertRaisesRegex(BrokerError, "expected_tree"):
            _handle(self.service, self.start_request(expected_tree="not-a-sha"))

    def test_a_patch_changed_after_fixation_is_refused(self):
        # The candidate changed after its tree was verified: the index tree
        # no longer matches the verified declaration.
        (self.checkout / "value.txt").write_text("changed-after-verification\n")
        subprocess.run(["git", "-C", str(self.checkout), "add", "value.txt"],
                       check=True, timeout=30)
        with self.assertRaisesRegex(BrokerError, "does not match the tree verified"):
            _handle(self.service, self.start_request())

    def test_a_forged_expected_tree_is_refused(self):
        with self.assertRaisesRegex(BrokerError, "does not match the tree verified"):
            _handle(self.service, self.start_request(expected_tree="f" * 40))

    def test_reusing_another_attempt_checkout_is_refused(self):
        # A second attempt checkout with its own verified tree cannot be
        # presented under the first attempt's declaration.
        second = self.execution_root / "attempt-2"
        subprocess.run(["git", "init", "-q", str(second)], check=True, timeout=30)
        base = subprocess.check_output(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True, timeout=30).strip()
        subprocess.run(
            ["git", "-C", str(second), "fetch", "-q", "--depth=1", "--no-tags",
             "--no-recurse-submodules", "--", str(self.repo), base],
            check=True, timeout=30)
        subprocess.run(["git", "-C", str(second), "checkout", "-q", "--detach", base],
                       check=True, timeout=30)
        (second / "value.txt").write_text("attempt-two-content\n")
        subprocess.run(["git", "-C", str(second), "add", "value.txt"], check=True, timeout=30)
        with self.assertRaisesRegex(BrokerError, "does not match the tree verified"):
            _handle(self.service, self.start_request(checkout=str(second)))

    def test_a_foreign_workspace_with_an_authentic_head_is_refused(self):
        sibling = self.root / "sibling"
        subprocess.run(["git", "clone", "-q", str(self.repo), str(sibling)],
                       check=True, timeout=60)
        checkout = self.execution_root / "sibling-checkout"
        subprocess.run(["git", "init", "-q", str(checkout)], check=True, timeout=30)
        shared = subprocess.check_output(
            ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True, timeout=30).strip()
        subprocess.run(
            ["git", "-C", str(checkout), "fetch", "-q", "--depth=1", "--no-tags",
             "--no-recurse-submodules", "--", str(sibling), shared],
            check=True, timeout=30)
        subprocess.run(["git", "-C", str(checkout), "checkout", "-q", "--detach", shared],
                       check=True, timeout=30)
        # The provenance (fetch source) refuses it even though the commit
        # and tree are authentic for this workspace.
        with self.assertRaisesRegex(BrokerError, "not fetched from the registered workspace"):
            _handle(self.service, self.start_request(checkout=str(checkout)))

    def test_a_mutation_in_the_probe_to_copy_window_is_refused(self):
        service = self.service
        original_stage = service._stage_checkout  # noqa: SLF001

        def stage_after_mutation(checkout, worker_id, expected_tree):
            # Simulate a staging mutation landing after the binding probe
            # but before the broker-owned copy: copy and original agree,
            # yet the copy violates the staged-only invariant.
            (checkout / "stray.txt").write_text("mutated-in-window\n")
            return original_stage(checkout, worker_id, expected_tree)

        with patch.object(  # noqa: SLF001
            service, "_stage_checkout", side_effect=stage_after_mutation):
            with self.assertRaisesRegex(BrokerError, "unstaged or untracked"):
                _handle(service, self.start_request())


class BrokerAdmissionRaceTests(_BrokerTestCase):
    """Parallel requests cannot oversubscribe the aggregate budgets."""

    def setUp(self):
        super().setUp()
        self.gate = threading.Event()

    def test_parallel_requests_cannot_oversubscribe_the_concurrency_budget(self):
        from dataclasses import replace

        config = replace(self.config, max_concurrent_workers=1)
        service = BrokerService(config, home=self.root / "home")
        self.addCleanup(service.close)
        admitted: list[int] = []
        refused: list[int] = []
        barrier = threading.Barrier(4)

        def blocking(image, argv, workspace, home, variables, **kwargs):
            self.launches.append(kwargs)
            self.gate.wait(10)
            return ProcessResult(0, "checked\n", "")

        # Each parallel attempt owns its own staging checkout, exactly like
        # concurrent runs of the real coordinator: sharing one checkout
        # between threads would only race the Git index lock.
        def stage(name: str) -> Path:
            destination = self.execution_root / name
            subprocess.run(["git", "init", "-q", str(destination)], check=True, timeout=30)
            base = subprocess.check_output(
                ["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True, timeout=30).strip()
            subprocess.run(
                ["git", "-C", str(destination), "fetch", "--depth=1", "--no-tags",
                 "--no-recurse-submodules", "--", str(self.repo), base],
                check=True, timeout=30,
            )
            subprocess.run(
                ["git", "-C", str(destination), "checkout", "--detach", base],
                check=True, timeout=30,
            )
            return destination

        checkouts = [stage(f"race-checkout-{index}") for index in range(4)]

        def run_index(index: int) -> None:
            barrier.wait(timeout=10)
            try:
                _handle(service, self.start_request(
                    idempotency_key=f"race-{index}", checkout=str(checkouts[index])))
                admitted.append(index)
            except BrokerError as exc:
                if exc.code != "admission":
                    raise
                refused.append(index)

        with patch("mcp_lab.docker_worker.launch", side_effect=blocking):
            threads = [
                threading.Thread(target=run_index, args=(index,), daemon=True)
                for index in range(4)
            ]
            for thread in threads:
                thread.start()
            deadline = time.monotonic() + 5
            while len(self.launches) < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            # Hold the gate until the other three requests have been refused,
            # so the admitted worker cannot release its reservation and admit
            # a second request before the rest have attempted admission.
            while len(refused) < 3 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.gate.set()
            for thread in threads:
                thread.join(timeout=15)
        self.assertEqual(len(admitted), 1, f"admitted={admitted} refused={refused}")
        self.assertEqual(len(refused), 3, f"admitted={admitted} refused={refused}")


class BrokerCapacityTests(_BrokerTestCase):
    """Capacity reporting keeps the coordinator synchronized with broker admission."""

    def setUp(self):
        super().setUp()
        self.service = BrokerService(self.config, home=self.root / "home-cap")
        self.addCleanup(self.service.close)

    def test_capacity_reports_zero_usage_with_full_available_slots(self):
        capacity = self.service.capacity()
        self.assertEqual(capacity["status"], "ok")
        self.assertEqual(
            capacity["current"], {"workers": 0, "cpus": 0.0, "memory_bytes": 0, "pids": 0}
        )
        self.assertEqual(capacity["limits"]["max_concurrent_workers"], 8)
        self.assertEqual(capacity["limits"]["max_total_pids"], 256)
        self.assertEqual(capacity["available"]["workers"], 8)
        self.assertEqual(capacity["available"]["pids"], 256)
        # 256 PIDs / 64 per worker = 4 slots; workers and cpus allow 8, so PIDs bind.
        self.assertEqual(capacity["effective_worker_slots"], 4)

    def test_capacity_reflects_active_reservations(self):
        # Reserve a worker's budget directly so the reservation persists (the
        # fixture's mocked launch completes synchronously and would otherwise
        # release it before the capacity check).
        refusal, _ = self.service._store.try_reserve(
            "cap-worker-1", cpus=1.0, memory_bytes=64 * 1024 * 1024, pids=64,
            max_concurrent_workers=self.config.max_concurrent_workers,
            max_total_cpus=self.config.max_total_cpus,
            max_total_memory_bytes=self.config.max_total_memory_bytes,
            max_total_pids=self.config.max_total_pids,
        )
        self.assertIsNone(refusal)
        capacity = self.service.capacity()
        self.assertEqual(capacity["current"]["workers"], 1)
        self.assertEqual(capacity["current"]["pids"], 64)
        self.assertEqual(capacity["available"]["workers"], 7)
        self.assertEqual(capacity["available"]["pids"], 192)
        # 192 PIDs / 64 = 3 slots remain by PIDs; workers=7 and cpus=7 allow more.
        self.assertEqual(capacity["effective_worker_slots"], 3)

    def test_decimal_cpu_admission_and_health_at_an_exact_boundary(self):
        from dataclasses import replace

        limits = dict(max_concurrent_workers=0, max_total_cpus=13.00,
                      max_total_memory_bytes=8 * 1024**3, max_total_pids=128 * 64)
        config = replace(self.config, data_dir=self.root / "decimal-data", **limits)
        service = BrokerService(config, home=self.root / "decimal-home")
        self.addCleanup(service.close)
        server = BrokerServer(service, config)
        server.start()
        self.addCleanup(server.stop)
        client = BrokerClient(config.socket_path)

        for i in range(99):
            self.assertEqual(service._store.try_reserve(
                f"decimal-{i}", cpus=0.13, memory_bytes=1024, pids=64, **limits,
            ), (None, None))
        health = client.call({"operation": "health"})
        self.assertEqual(health["current"]["cpus"], 12.87)
        self.assertEqual(health["available"]["cpus"], 0.13)

        with self.assertRaises(BrokerError) as error:
            client.call(self.start_request(idempotency_key="adjacent",
                                           limits={"cpus": 0.13000000000000003}))
        self.assertEqual(error.exception.code, "admission")
        self.assertFalse(self.launches)
        self.assertEqual(client.call(self.start_request(
            idempotency_key="exact-fit", limits={"cpus": 0.13},
        ))["state"], "done")
        self.assertEqual([item["cpus"] for item in self.launches], [0.13])

        no_fit = limits | {"max_total_cpus": 12.999999999999998}
        self.assertEqual(service._store.try_reserve(
            "at-lower-cap", cpus=0.13, memory_bytes=1024, pids=64, **no_fit,
        )[1], "temporary")
        self.assertEqual(service._store.try_reserve(
            "decimal-100", cpus=0.13, memory_bytes=1024, pids=64, **limits,
        ), (None, None))
        health = client.call({"operation": "health"})
        self.assertEqual(health["current"]["workers"], 100)
        self.assertEqual(health["current"]["cpus"], 13.0)
        self.assertEqual(health["available"]["cpus"], 0.0)
        with self.assertRaises(BrokerError) as error:
            client.call(self.start_request(idempotency_key="worker-101", limits={"cpus": 0.13}))
        self.assertEqual(error.exception.code, "admission")
        self.assertEqual(len(self.launches), 1)

    def test_decimal_cpu_health_never_overstates_a_sub_ulp_remainder(self):
        from dataclasses import replace

        limits = dict(max_concurrent_workers=0, max_total_cpus=0.26,
                      max_total_memory_bytes=8 * 1024**3, max_total_pids=128 * 64)
        config = replace(self.config, data_dir=self.root / "fraction-data", **limits)
        service = BrokerService(config, home=self.root / "fraction-home")
        self.addCleanup(service.close)
        for i, cpu in enumerate((0.13, 1e-20)):
            self.assertEqual(service._store.try_reserve(
                f"fractional-{i}", cpus=cpu, memory_bytes=1024, pids=64, **limits,
            ), (None, None))
        snapshot = service.capacity()
        self.assertGreater(snapshot["current"]["cpus"], 0.13)
        self.assertLess(snapshot["available"]["cpus"], 0.13)
        self.assertEqual(service._store.try_reserve(
            "one-too-many", cpus=0.13, memory_bytes=1024, pids=64, **limits,
        )[1], "temporary")

    def test_capacity_pids_budget_is_the_binding_constraint(self):
        # Production budget: 512 aggregate PIDs / 64 per worker = 8 slots, matching
        # max_concurrent_workers. Verify the capacity query reflects this exactly.
        config = BrokerConfig(
            socket_path=self.root / "broker-pids.sock",
            execution_root=self.execution_root,
            data_dir=self.root / "broker-pids-data",
            image_allowlist=("fixture:latest",),
            max_total_pids=512,
        )
        service = BrokerService(config, home=self.root / "home-pids")
        self.addCleanup(service.close)
        capacity = service.capacity()
        self.assertEqual(capacity["available"]["pids"], 512)
        self.assertEqual(capacity["effective_worker_slots"], 8)
        # Saturate the aggregate PIDs budget with eight workers (direct reservation
        # so the budget persists past the fixture's synchronous launch).
        for index in range(8):
            refusal, _ = service._store.try_reserve(
                f"pids-sat-{index}", cpus=1.0, memory_bytes=64 * 1024 * 1024, pids=64,
                max_concurrent_workers=config.max_concurrent_workers,
                max_total_cpus=config.max_total_cpus,
                max_total_memory_bytes=config.max_total_memory_bytes,
                max_total_pids=config.max_total_pids,
            )
            self.assertIsNone(refusal)
        capacity = service.capacity()
        self.assertEqual(capacity["current"]["workers"], 8)
        self.assertEqual(capacity["current"]["pids"], 512)
        self.assertEqual(capacity["available"]["pids"], 0)
        self.assertEqual(capacity["effective_worker_slots"], 0)

    def test_broker_sqlite_connections_close_after_transaction(self):
        import sqlite3
        with self.service._store._connect() as connection:
            self.assertEqual(connection.execute("SELECT 1").fetchone()[0], 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")

    def test_auto_count_is_resource_only_beyond_64(self):
        from dataclasses import replace
        config = replace(self.config, max_concurrent_workers=0, max_total_cpus=16,
                         max_total_memory_bytes=12 * 1024**3, max_total_pids=96 * 64)
        service = BrokerService(config, home=self.root / "home-auto")
        self.addCleanup(service.close)
        for i in range(96):
            refusal, reason = service._store.try_reserve(
                f"auto-{i}", cpus=0.125, memory_bytes=128 * 1024**2, pids=64,
                max_concurrent_workers=0, max_total_cpus=16,
                max_total_memory_bytes=12 * 1024**3, max_total_pids=96 * 64,
            )
            self.assertIsNone(refusal)
        capacity = service.capacity()
        self.assertIsNone(capacity["available"]["workers"])
        self.assertEqual(capacity["limits"]["max_concurrent_workers"], 0)
        self.assertEqual(capacity["current"]["workers"], 96)
        self.assertEqual(capacity["effective_worker_slots"], 0)
        refusal, reason = service._store.try_reserve(
            "overflow", cpus=0.125, memory_bytes=128 * 1024**2, pids=64,
            max_concurrent_workers=0, max_total_cpus=16,
            max_total_memory_bytes=12 * 1024**3, max_total_pids=96 * 64,
        )
        self.assertEqual(reason, "temporary")
        service._store.release("auto-0")
        refusal, _ = service._store.try_reserve(
            "overflow", cpus=0.125, memory_bytes=128 * 1024**2, pids=64,
            max_concurrent_workers=0, max_total_cpus=16,
            max_total_memory_bytes=12 * 1024**3, max_total_pids=96 * 64,
        )
        self.assertIsNone(refusal)

    def test_live_host_memory_pressure_defers_without_leaking(self):
        from dataclasses import replace
        config = replace(self.config, max_concurrent_workers=0, live_host_guard=True)
        service = BrokerService(config, home=self.root / "home-pressure")
        self.addCleanup(service.close)
        with patch("mcp_lab.resources.host_memory_headroom", return_value=0):
            self.assertEqual(service.capacity()["available"]["memory_bytes"], 0)
            with self.assertRaises(BrokerError) as error:
                _handle(service, self.start_request())
            self.assertEqual(error.exception.code, "admission")
            self.assertEqual(service._store.current_totals()["workers"], 0)
        with patch("mcp_lab.resources.host_memory_headroom", return_value=1024**3):
            result = _handle(service, self.start_request())
            self.assertEqual(result["state"], "done")
        self.assertEqual(service._store.current_totals()["workers"], 0)

    def test_capacity_recovers_when_a_reservation_is_released(self):
        refusal, _ = self.service._store.try_reserve(
            "cap-release-worker", cpus=1.0, memory_bytes=64 * 1024 * 1024, pids=64,
            max_concurrent_workers=self.config.max_concurrent_workers,
            max_total_cpus=self.config.max_total_cpus,
            max_total_memory_bytes=self.config.max_total_memory_bytes,
            max_total_pids=self.config.max_total_pids,
        )
        self.assertIsNone(refusal)
        self.assertEqual(self.service.capacity()["current"]["workers"], 1)
        # Release the reservation and verify capacity recovers.
        self.service._store.release("cap-release-worker")
        capacity = self.service.capacity()
        self.assertEqual(capacity["current"]["workers"], 0)
        self.assertEqual(capacity["current"]["pids"], 0)
        self.assertEqual(capacity["effective_worker_slots"], 4)


class BrokerQueryCapacityTests(_BrokerTestCase):
    """The coordinator-facing capacity query is advisory and fails safe."""

    def test_returns_none_when_broker_socket_is_not_configured(self):
        from mcp_lab.broker import query_broker_capacity
        # The fixture environment does not set MCP_LAB_BROKER_SOCKET.
        self.assertIsNone(query_broker_capacity())

    def test_returns_none_when_broker_socket_is_unreachable(self):
        from mcp_lab.broker import query_broker_capacity
        with patch.dict(os.environ, {"MCP_LAB_BROKER_SOCKET": str(self.root / "gone.sock")}):
            self.assertIsNone(query_broker_capacity(timeout=0.5))

    def test_returns_capacity_when_broker_is_reachable(self):
        from mcp_lab.broker import BrokerServer, query_broker_capacity
        service = BrokerService(self.config, home=self.root / "home-query")
        self.addCleanup(service.close)
        server = BrokerServer(service, self.config)
        server.start()
        self.addCleanup(server.stop)
        with patch.dict(os.environ, {"MCP_LAB_BROKER_SOCKET": str(self.config.socket_path)}):
            capacity = query_broker_capacity(timeout=2.0)
        self.assertIsNotNone(capacity)
        self.assertEqual(capacity["status"], "ok")
        self.assertEqual(capacity["current"]["workers"], 0)
        self.assertIn("effective_worker_slots", capacity)


class BrokerImpossibleResourceTests(_BrokerTestCase):

    def _service(self, **budgets):
        from dataclasses import replace
        config = replace(self.config, **budgets)
        service = BrokerService(config, home=self.root / "home")
        self.addCleanup(service.close)
        return service

    def _reservation_count(self, service):
        with service._store._connect() as connection:  # noqa: SLF001
            return connection.execute(
                "SELECT COUNT(*) FROM broker_reservations").fetchone()[0]

    def test_per_worker_limits_are_enforced_independently_of_aggregate_budgets(self):
        from dataclasses import replace
        from mcp_lab.broker import _validate_limits

        config = replace(
            self.config, max_cpus=2, max_memory_bytes=1024**3,
            max_pids_limit=128, max_timeout_seconds=180,
            max_total_cpus=8, max_total_memory_bytes=8 * 1024**3,
            max_total_pids=1024,
        )
        for field, value in (
            ("cpus", 3), ("memory_bytes", 2 * 1024**3),
            ("pids_limit", 129), ("timeout_seconds", 181),
        ):
            with self.subTest(field=field):
                with self.assertRaises(BrokerError) as raised:
                    _validate_limits({field: value}, config)
                self.assertEqual(raised.exception.code, "resource_impossible")
                self.assertIn(field, str(raised.exception))

    def test_impossible_reservation_does_not_open_database(self):
        service = self._service()
        limits = dict(max_concurrent_workers=8, max_total_cpus=8,
                      max_total_memory_bytes=1024, max_total_pids=256)
        cases = ((9, 2048, 257, "cpus:"), (1, 2048, 257, "memory_bytes:"),
                 (1, 512, 257, "pids_limit:"))
        with patch.object(service._store, "_connect",
                          side_effect=AssertionError("hard refusal must not open SQLite")):
            for cpus, memory_bytes, pids, prefix in cases:
                with self.subTest(prefix=prefix):
                    refusal, kind = service._store.try_reserve(
                        "impossible", cpus=cpus, memory_bytes=memory_bytes,
                        pids=pids, **limits,
                    )
                    self.assertEqual(kind, "impossible")
                    self.assertTrue(refusal.startswith(prefix))
        self.assertEqual(self._reservation_count(service), 0)

    def test_impossible_cpu_request_is_refused_as_impossible(self):
        """A worker requesting more CPUs than the broker's maximum is a hard failure."""
        request = self.start_request(
            idempotency_key="impossible-cpu",
            limits={"memory_bytes": 64 * 1024 * 1024, "cpus": 100.0, "timeout_seconds": 60},
        )
        with self.assertRaises(BrokerError) as raised:
            service = self._service()
            _handle(service, request)
        self.assertEqual(raised.exception.code, "resource_impossible")
        self.assertIn("can never be satisfied", str(raised.exception))
        self.assertIn("100.0 CPUs", str(raised.exception))
        self.assertIn("8.0 CPUs", str(raised.exception))
        # No reservation should be created for an impossible request.
        self.assertEqual(self._reservation_count(service), 0)

    def test_impossible_memory_request_is_refused_as_impossible(self):
        """A worker requesting more memory than the broker's maximum is a hard failure."""
        service = self._service()
        request = self.start_request(
            idempotency_key="impossible-memory",
            limits={"memory_bytes": 100 * 1024 * 1024 * 1024, "cpus": 1, "timeout_seconds": 60},
        )
        with self.assertRaises(BrokerError) as raised:
            _handle(service, request)
        self.assertEqual(raised.exception.code, "resource_impossible")
        self.assertIn("can never be satisfied", str(raised.exception))
        self.assertIn("107374182400 bytes", str(raised.exception))  # 100 GB in bytes
        self.assertIn("8589934592 bytes", str(raised.exception))  # 8 GB in bytes
        self.assertEqual(self._reservation_count(service), 0)

    def test_impossible_pids_request_is_refused_as_impossible(self):
        """A worker requesting more PIDs than the broker's maximum is a hard failure."""
        service = self._service()
        request = self.start_request(
            idempotency_key="impossible-pids",
            limits={"memory_bytes": 64 * 1024 * 1024, "cpus": 1, "timeout_seconds": 60, "pids_limit": 1000},
        )
        with self.assertRaises(BrokerError) as raised:
            _handle(service, request)
        self.assertEqual(raised.exception.code, "resource_impossible")
        self.assertIn("can never be satisfied", str(raised.exception))
        self.assertIn("1000 PIDs", str(raised.exception))
        self.assertIn("256 PIDs", str(raised.exception))
        self.assertEqual(self._reservation_count(service), 0)

    def test_temporary_shortage_is_refused_as_admission_not_impossible(self):
        """A worker whose request fits the max but current usage exceeds it is temporary."""
        # Use max_concurrent_workers=1 so a second worker is temporarily refused
        service = self._service(max_concurrent_workers=1)
        completed: list = []
        gate = threading.Event()

        def blocking(image, argv, workspace, home, variables, **kwargs):
            self.launches.append(kwargs)
            gate.wait(10)
            return ProcessResult(0, "checked\n", "")

        with patch("mcp_lab.docker_worker.launch", side_effect=blocking):
            worker = threading.Thread(
                target=lambda: completed.append(
                    _handle(service, self.start_request(idempotency_key="temp-1"))
                ),
                daemon=True,
            )
            worker.start()
            # Wait for the first worker to start
            deadline = time.monotonic() + 5
            while len(self.launches) < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            # Second worker should be refused as TEMPORARY, not impossible
            with self.assertRaises(BrokerError) as raised:
                _handle(service, self.start_request(idempotency_key="temp-2"))
            self.assertEqual(raised.exception.code, "admission")  # NOT "resource_impossible"
            self.assertIn("broker already runs 1 workers", str(raised.exception))
            # Release the first worker
            gate.set()
            worker.join(timeout=10)

    def test_impossible_request_takes_precedence_over_temporary_shortage(self):
        """Even if current usage would allow admission, an impossible request is refused."""
        service = self._service(max_concurrent_workers=8)  # Plenty of slots available
        # But request 100 CPUs when max is 8
        request = self.start_request(
            idempotency_key="impossible-with-slots",
            limits={"memory_bytes": 64 * 1024 * 1024, "cpus": 100.0, "timeout_seconds": 60},
        )
        with self.assertRaises(BrokerError) as raised:
            _handle(service, request)
        self.assertEqual(raised.exception.code, "resource_impossible")  # Impossible wins
        self.assertEqual(self._reservation_count(service), 0)
if __name__ == "__main__":
    unittest.main()



class BrokerLocalGitPublishTests(_BrokerTestCase):
    def setUp(self):
        super().setUp()
        self.home = self.root / "home"
        self.home.mkdir()
        self.service = BrokerService(self.config, home=self.home)
        self.addCleanup(self.service.close)
        self.publish_repo = self.execution_root / "publish-repo"
        _git(self.publish_repo)
        (self.publish_repo / "deleted.txt").write_text("remove me\n")
        subprocess.run(["git", "add", "deleted.txt"], cwd=self.publish_repo, check=True, timeout=30)
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "add deletable file"],
            cwd=self.publish_repo, check=True, timeout=30,
        )
        self.publish_workspace_id = register_workspace("publish", self.publish_repo).id
        self.base_commit = subprocess.check_output(
            ["git", "-C", str(self.publish_repo), "rev-parse", "HEAD"],
            text=True, timeout=30,
        ).strip()

    def _candidate(self, *, changed="value.txt", add="new.txt", delete="deleted.txt",
                   added_text="candidate new file\n"):
        with tempfile.TemporaryDirectory(prefix="candidate-", dir=self.root) as temporary:
            checkout = Path(temporary) / "checkout"
            subprocess.run(
                ["git", "clone", "-q", "--shared", str(self.publish_repo), str(checkout)],
                check=True, timeout=30,
            )
            subprocess.run(
                ["git", "checkout", "-q", "--detach", self.base_commit],
                cwd=checkout, check=True, timeout=30,
            )
            if changed:
                (checkout / changed).write_text("candidate update\n")
            if add:
                added_path = checkout / add
                added_path.parent.mkdir(parents=True, exist_ok=True)
                added_path.write_text(added_text)
            if delete:
                (checkout / delete).unlink()
            subprocess.run(["git", "add", "-A"], cwd=checkout, check=True, timeout=30)
            patch = subprocess.check_output(
                ["git", "diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv"],
                cwd=checkout, timeout=30,
            )
            tree = subprocess.check_output(
                ["git", "write-tree"], cwd=checkout, text=True, timeout=30,
            ).strip()
            return patch, tree

    def _request(self, patch, tree, *, run_id="f3c077fce7e644dab214cbbed08208d6", attempt_id="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", confirmed=True):
        return {
            "operation": "workspace.git.publish",
            "workspace_id": self.publish_workspace_id,
            "run_id": run_id,
            "attempt_id": attempt_id,
            "base_commit": self.base_commit,
            "verified_tree": tree,
            "patch_b64": base64.b64encode(patch).decode("ascii"),
            "confirmed": confirmed,
        }

    def test_local_publication_creates_verified_branch_without_touching_worktree_or_index(self):
        patch, tree = self._candidate()
        (self.publish_repo / "unrelated-user-file.txt").write_text("keep this\n")
        index_path = self.publish_repo / ".git" / "index"
        index_before = hashlib.sha256(index_path.read_bytes()).hexdigest()
        source_head = subprocess.check_output(
            ["git", "-C", str(self.publish_repo), "rev-parse", "HEAD"], text=True, timeout=30,
        ).strip()

        result = _handle(self.service, self._request(patch, tree))

        branch_ref = f"refs/heads/mcp-lab/run-f3c077fce7e644dab214cbbed08208d6-attempt-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        self.assertEqual(result["status"], "created")
        self.assertEqual(result["workspace_id"], self.publish_workspace_id)
        self.assertEqual(result["tree_sha"], tree)
        self.assertEqual(
            subprocess.check_output(
                ["git", "-C", str(self.publish_repo), "rev-parse", f"{branch_ref}^{{tree}}"],
                text=True, timeout=30,
            ).strip(),
            tree,
        )
        self.assertEqual(
            subprocess.check_output(
                ["git", "-C", str(self.publish_repo), "rev-parse", f"{branch_ref}^"],
                text=True, timeout=30,
            ).strip(),
            self.base_commit,
        )
        self.assertEqual(
            subprocess.check_output(
                ["git", "-C", str(self.publish_repo), "rev-parse", "HEAD"],
                text=True, timeout=30,
            ).strip(),
            source_head,
        )
        self.assertEqual((self.publish_repo / "value.txt").read_text(), "before\n")
        self.assertTrue((self.publish_repo / "deleted.txt").is_file())
        self.assertTrue((self.publish_repo / "unrelated-user-file.txt").is_file())
        self.assertEqual(
            hashlib.sha256(index_path.read_bytes()).hexdigest(),
            index_before,
        )
        with self.service._store._connect() as connection:  # noqa: SLF001
            audit = connection.execute(
                "SELECT workspace_id, outcome FROM broker_audit WHERE operation = 'workspace.git.publish'"
            ).fetchone()
        self.assertEqual(audit["workspace_id"], self.publish_workspace_id)
        self.assertEqual(audit["outcome"], "ok")

    def test_local_publication_is_idempotent_for_the_same_run_and_tree(self):
        patch, tree = self._candidate()
        first = _handle(self.service, self._request(patch, tree))
        second = _handle(self.service, self._request(patch, tree))
        self.assertEqual(first["commit_sha"], second["commit_sha"])
        self.assertEqual(second["status"], "existing")

    def test_receipt_replay_never_creates_or_replaces_a_branch(self):
        request = self._request(*self._candidate())
        first = _handle(self.service, request)
        replay = {**request, "expected_commit": first["commit_sha"]}
        del replay["patch_b64"]
        self.assertEqual(_handle(self.service, replay), {**first, "status": "existing"})

        ref = f"refs/heads/{first['branch']}"
        git = ["git", "-C", str(self.publish_repo)]
        subprocess.run([*git, "update-ref", "-d", ref, first["commit_sha"]], check=True, timeout=30)
        with self.assertRaisesRegex(BrokerError, "missing or moved"):
            _handle(self.service, replay)
        self.assertEqual(subprocess.check_output([*git, "for-each-ref", ref], timeout=30), b"")

        # A different commit with the right tree and sole parent is still
        # not the commit that the saved publication receipt identifies.
        other = _handle(self.service, {**request, "run_id": "c" * 32})
        subprocess.run([*git, "update-ref", ref, other["commit_sha"]], check=True, timeout=30)
        with self.assertRaisesRegex(BrokerError, "missing or moved"):
            _handle(self.service, replay)
        self.assertEqual(
            subprocess.check_output([*git, "rev-parse", ref], text=True, timeout=30).strip(),
            other["commit_sha"],
        )

    def test_existing_publication_requires_a_single_parent_and_current_base(self):
        request = self._request(*self._candidate())
        first = _handle(self.service, request)
        ref = f"refs/heads/{first['branch']}"
        git = ["git", "-C", str(self.publish_repo), "-c", "user.name=T", "-c", "user.email=t@example.test"]
        merge = subprocess.check_output(
            [*git, "commit-tree", first["tree_sha"], "-p", self.base_commit,
             "-p", first["commit_sha"], "-m", "unrelated merge"],
            text=True, timeout=30,
        ).strip()
        subprocess.run([*git, "update-ref", ref, merge, first["commit_sha"]], check=True, timeout=30)
        with self.assertRaisesRegex(BrokerError, "different content"):
            _handle(self.service, request)
        subprocess.run([*git, "update-ref", ref, first["commit_sha"], merge], check=True, timeout=30)
        subprocess.run([*git, "commit", "--allow-empty", "-qm", "advance base"], check=True, timeout=30)
        with self.assertRaisesRegex(BrokerError, "HEAD changed since verification"):
            _handle(self.service, request)

    def test_local_publication_does_not_follow_dangling_symbolic_branch(self):
        request = self._request(*self._candidate())
        ref = f"refs/heads/mcp-lab/run-{request['run_id']}-attempt-{request['attempt_id']}"
        other = "refs/heads/user-branch"
        git = ["git", "-C", str(self.publish_repo)]
        subprocess.run([*git, "symbolic-ref", ref, other], check=True, timeout=30)
        with self.assertRaises(BrokerError):
            _handle(self.service, request)
        self.assertEqual(subprocess.check_output([*git, "for-each-ref", other], timeout=30), b"")
        self.assertEqual(
            subprocess.check_output([*git, "symbolic-ref", ref], text=True, timeout=30).strip(), other,
        )

    def test_local_publication_preserves_unrelated_nested_ignored_and_untracked_files(self):
        candidate, tree = self._candidate(changed=None, add="parent/child.txt", delete=None)
        parent = self.publish_repo / "parent"
        cache = parent / "__pycache__"
        cache.mkdir(parents=True)
        ignored = cache / "generated.pyc"
        ignored.write_bytes(b"cache bytes")
        sibling = parent / "user-notes.txt"
        sibling.write_text("keep these notes\n")
        exclude = self.publish_repo / ".git" / "info" / "exclude"
        with exclude.open("a") as stream:
            stream.write("\n__pycache__/\n")
        index_before = (self.publish_repo / ".git" / "index").read_bytes()
        result = _handle(self.service, self._request(candidate, tree))
        self.assertEqual(result["status"], "created")
        self.assertEqual(result["tree_sha"], tree)
        self.assertEqual(ignored.read_bytes(), b"cache bytes")
        self.assertEqual(sibling.read_text(), "keep these notes\n")
        self.assertFalse((parent / "child.txt").exists())
        self.assertEqual((self.publish_repo / ".git" / "index").read_bytes(), index_before)

    def test_local_publication_refuses_ignored_exact_path(self):
        candidate, tree = self._candidate(changed=None, add="parent/child.txt", delete=None)
        target = self.publish_repo / "parent" / "child.txt"
        target.parent.mkdir()
        target.write_text("private ignored data\n")
        with (self.publish_repo / ".git" / "info" / "exclude").open("a") as stream:
            stream.write("\nparent/child.txt\n")
        with self.assertRaisesRegex(BrokerError, "overlap existing dirty, untracked or ignored"):
            _handle(self.service, self._request(candidate, tree))
        self.assertEqual(target.read_text(), "private ignored data\n")

    def test_local_publication_refuses_ignored_ancestor_file(self):
        candidate, tree = self._candidate(changed=None, add="parent/child.txt", delete=None)
        target = self.publish_repo / "parent"
        target.write_text("private ancestor\n")
        with (self.publish_repo / ".git" / "info" / "exclude").open("a") as stream:
            stream.write("\nparent\n")
        with self.assertRaisesRegex(BrokerError, "overlap existing dirty, untracked or ignored"):
            _handle(self.service, self._request(candidate, tree))
        self.assertEqual(target.read_text(), "private ancestor\n")

    def test_local_publication_refuses_candidate_file_over_untracked_descendant(self):
        candidate, tree = self._candidate(changed=None, add="parent", delete=None)
        target = self.publish_repo / "parent" / "notes.txt"
        target.parent.mkdir()
        target.write_text("private descendant\n")
        with self.assertRaisesRegex(BrokerError, "overlap existing dirty, untracked or ignored"):
            _handle(self.service, self._request(candidate, tree))
        self.assertEqual(target.read_text(), "private descendant\n")

    def test_local_publication_preserves_unrelated_staged_rename(self):
        candidate, tree = self._candidate(changed=None, add="parent/child.txt", delete=None)
        parent = self.publish_repo / "parent"
        parent.mkdir()
        subprocess.run(["git", "mv", "value.txt", "parent/sibling.txt"],
                       cwd=self.publish_repo, check=True, timeout=30)
        index_before = (self.publish_repo / ".git" / "index").read_bytes()
        result = _handle(self.service, self._request(candidate, tree))
        self.assertEqual(result["tree_sha"], tree)
        self.assertEqual((parent / "sibling.txt").read_text(), "before\n")
        self.assertEqual((self.publish_repo / ".git" / "index").read_bytes(), index_before)

    def test_candidate_rename_publishes_but_still_checks_both_paths(self):
        candidate, tree = self._candidate(
            changed=None, add="renamed.txt", delete="value.txt", added_text="before\n",
        )
        result = _handle(self.service, self._request(candidate, tree))
        self.assertEqual(result["tree_sha"], tree)
        source = self.publish_repo / "value.txt"
        target = self.publish_repo / "renamed.txt"
        self.assertEqual(source.read_text(), "before\n")
        self.assertFalse(target.exists())
        for path in (source, target):
            with self.subTest(path=path.name):
                path.write_text("local edits\n")
                with self.assertRaisesRegex(BrokerError, "overlap existing dirty"):
                    _handle(self.service, self._request(candidate, tree, run_id="c" * 32))
                self.assertEqual(path.read_text(), "local edits\n")
                source.write_text("before\n")

    def test_local_publication_refuses_candidate_over_staged_rename_source(self):
        candidate, tree = self._candidate(changed="value.txt", add=None, delete=None)
        subprocess.run(["git", "mv", "value.txt", "renamed.txt"],
                       cwd=self.publish_repo, check=True, timeout=30)
        with self.assertRaisesRegex(BrokerError, "overlap existing dirty, untracked or ignored"):
            _handle(self.service, self._request(candidate, tree))
        self.assertEqual((self.publish_repo / "renamed.txt").read_text(), "before\n")

    def test_local_publication_refuses_an_untracked_parent_file_for_nested_candidate(self):
        patch, tree = self._candidate(changed=None, add="parent/child.txt", delete=None)
        (self.publish_repo / "parent").write_text("user data\n")
        with self.assertRaisesRegex(BrokerError, "overlap existing dirty, untracked or ignored"):
            _handle(self.service, self._request(patch, tree))
        self.assertEqual((self.publish_repo / "parent").read_text(), "user data\n")
        branch_ref = self.publish_repo / ".git" / "refs" / "heads" / "mcp-lab" / "run-f3c077fce7e644dab214cbbed08208d6-attempt-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        self.assertFalse(branch_ref.exists())

    def test_local_publication_atomically_rejects_head_advance_during_ref_creation(self):
        candidate_patch, tree = self._candidate()
        from mcp_lab._process import run_bounded_process as real_runner

        advanced = False

        def advance_head_before_ref_transaction(argv, **kwargs):
            nonlocal advanced
            if (
                not advanced
                and Path(argv[0]).name == "git"
                and "update-ref" in argv
                and "--stdin" in argv
            ):
                subprocess.run(
                    [
                        "git", "-C", str(self.publish_repo),
                        "-c", "user.name=T", "-c", "user.email=t@example.test",
                        "commit", "--allow-empty", "-qm", "concurrent HEAD advance",
                    ],
                    check=True, timeout=30,
                )
                advanced = True
            return real_runner(argv, **kwargs)

        with patch(
            "mcp_lab.broker.run_bounded_process",
            side_effect=advance_head_before_ref_transaction,
        ):
            with self.assertRaisesRegex(BrokerError, "HEAD changed during publication"):
                _handle(self.service, self._request(candidate_patch, tree))
        self.assertTrue(advanced)
        branch_ref = self.publish_repo / ".git" / "refs" / "heads" / "mcp-lab" / "run-f3c077fce7e644dab214cbbed08208d6-attempt-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        self.assertFalse(branch_ref.exists())

    def test_local_publication_refuses_a_candidate_path_that_is_untracked(self):
        patch, tree = self._candidate(changed=None, add="collision.txt", delete=None)
        (self.publish_repo / "collision.txt").write_text("user data\n")
        with self.assertRaisesRegex(BrokerError, "overlap existing dirty, untracked or ignored"):
            _handle(self.service, self._request(patch, tree))
        branch_ref = self.publish_repo / ".git" / "refs" / "heads" / "mcp-lab" / "run-f3c077fce7e644dab214cbbed08208d6-attempt-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        self.assertFalse(branch_ref.exists())
        self.assertEqual((self.publish_repo / "collision.txt").read_text(), "user data\n")

    def test_local_publication_refuses_a_candidate_path_with_dirty_tracked_data(self):
        patch, tree = self._candidate(changed="value.txt", add=None, delete=None)
        (self.publish_repo / "value.txt").write_text("user edits\n")
        with self.assertRaisesRegex(BrokerError, "overlap existing dirty, untracked or ignored"):
            _handle(self.service, self._request(patch, tree))
        self.assertEqual((self.publish_repo / "value.txt").read_text(), "user edits\n")

    def test_local_publication_refuses_when_head_moved_after_verification(self):
        patch, tree = self._candidate()
        (self.publish_repo / "new-head.txt").write_text("new base\n")
        subprocess.run(["git", "add", "new-head.txt"], cwd=self.publish_repo, check=True, timeout=30)
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "advance head"],
            cwd=self.publish_repo, check=True, timeout=30,
        )
        with self.assertRaisesRegex(BrokerError, "HEAD changed since verification"):
            _handle(self.service, self._request(patch, tree))

    def test_local_publication_requires_confirmation_and_catalog_scoped_workspace(self):
        patch, tree = self._candidate()
        with self.assertRaisesRegex(BrokerError, "explicit confirmation"):
            _handle(self.service, self._request(patch, tree, confirmed=False))
        outside = self._request(patch, tree)
        outside["workspace_id"] = self.workspace_id
        with self.assertRaisesRegex(BrokerError, "under the configured workspace root"):
            _handle(self.service, outside)

    def test_local_publication_refuses_git_common_dir_outside_workspace_catalog(self):
        external_repo = self.root / "external-repo"
        _git(external_repo)
        external_worktree = self.execution_root / "external-worktree"
        subprocess.run(
            ["git", "-C", str(external_repo), "worktree", "add", "--detach", str(external_worktree), "HEAD"],
            check=True, timeout=30,
        )
        workspace_id = register_workspace("external-gitdir", external_worktree).id
        base_commit = subprocess.check_output(
            ["git", "-C", str(external_repo), "rev-parse", "HEAD"],
            text=True, timeout=30,
        ).strip()

        with tempfile.TemporaryDirectory(prefix="external-candidate-", dir=self.root) as temporary:
            checkout = Path(temporary) / "checkout"
            subprocess.run(
                ["git", "clone", "-q", "--shared", str(external_repo), str(checkout)],
                check=True, timeout=30,
            )
            subprocess.run(
                ["git", "checkout", "-q", "--detach", base_commit],
                cwd=checkout, check=True, timeout=30,
            )
            (checkout / "value.txt").write_text("candidate update\\n")
            subprocess.run(["git", "add", "value.txt"], cwd=checkout, check=True, timeout=30)
            patch = subprocess.check_output(
                ["git", "diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv"],
                cwd=checkout, timeout=30,
            )
            tree = subprocess.check_output(
                ["git", "write-tree"], cwd=checkout, text=True, timeout=30,
            ).strip()

        request = self._request(patch, tree)
        request.update(workspace_id=workspace_id, base_commit=base_commit)
        with self.assertRaisesRegex(BrokerError, "Git metadata directory escapes the configured workspace root"):
            _handle(self.service, request)

        branch_ref = (
            "refs/heads/mcp-lab/run-f3c077fce7e644dab214cbbed08208d6-"
            "attempt-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        )
        result = subprocess.run(
            ["git", "-C", str(external_repo), "show-ref", "--verify", "--quiet", branch_ref],
            check=False, timeout=30,
        )
        self.assertEqual(result.returncode, 1)


    def test_local_publication_accepts_linked_worktree_inside_workspace_catalog(self):
        linked_worktree = self.execution_root / "linked-worktree"
        subprocess.run(
            ["git", "-C", str(self.publish_repo), "worktree", "add", "--detach", str(linked_worktree), self.base_commit],
            check=True, timeout=30,
        )
        workspace_id = register_workspace("linked-worktree", linked_worktree).id
        patch, tree = self._candidate()
        request = self._request(patch, tree)
        request["workspace_id"] = workspace_id

        result = _handle(self.service, request)

        branch_ref = (
            "refs/heads/mcp-lab/run-f3c077fce7e644dab214cbbed08208d6-"
            "attempt-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        )
        self.assertEqual(result["status"], "created")
        self.assertEqual(
            subprocess.check_output(
                ["git", "-C", str(self.publish_repo), "rev-parse", f"{branch_ref}^{{tree}}"],
                text=True, timeout=30,
            ).strip(),
            tree,
        )
        self.assertEqual(
            subprocess.check_output(
                ["git", "-C", str(linked_worktree), "rev-parse", "HEAD"],
                text=True, timeout=30,
            ).strip(),
            self.base_commit,
        )

    def _candidate_special_entry(self, name: str, *, symlink: bool) -> tuple[bytes, str]:
        with tempfile.TemporaryDirectory(prefix="candidate-special-", dir=self.root) as temporary:
            checkout = Path(temporary) / "checkout"
            subprocess.run(
                ["git", "clone", "-q", "--shared", str(self.publish_repo), str(checkout)],
                check=True, timeout=30,
            )
            subprocess.run(
                ["git", "checkout", "-q", "--detach", self.base_commit],
                cwd=checkout, check=True, timeout=30,
            )
            path = checkout / name
            if symlink:
                path.symlink_to("/etc/passwd")
            else:
                path.write_text("private fixture secret\n")
            subprocess.run(["git", "add", "-A"], cwd=checkout, check=True, timeout=30)
            patch = subprocess.check_output(
                ["git", "diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv"],
                cwd=checkout, timeout=30,
            )
            tree = subprocess.check_output(
                ["git", "write-tree"], cwd=checkout, text=True, timeout=30,
            ).strip()
            return patch, tree

    def test_local_publication_refuses_credential_paths(self):
        patch, tree = self._candidate_special_entry(".env", symlink=False)
        with self.assertRaisesRegex(BrokerError, "unsafe repository path"):
            _handle(self.service, self._request(patch, tree))
        branch_ref = self.publish_repo / ".git" / "refs" / "heads" / "mcp-lab" / "run-f3c077fce7e644dab214cbbed08208d6-attempt-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        self.assertFalse(branch_ref.exists())

    def test_local_publication_refuses_symlink_and_gitlink_entries(self):
        patch, tree = self._candidate_special_entry("outside-link", symlink=True)
        with self.assertRaisesRegex(BrokerError, "symlink, submodule or non-regular"):
            _handle(self.service, self._request(patch, tree))
        branch_ref = self.publish_repo / ".git" / "refs" / "heads" / "mcp-lab" / "run-f3c077fce7e644dab214cbbed08208d6-attempt-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        self.assertFalse(branch_ref.exists())

    def test_broker_workspace_resolution_returns_the_registered_id(self):
        resolved_id, root = self.service._require_workspace(self.publish_workspace_id)
        self.assertEqual(resolved_id, self.publish_workspace_id)
        self.assertEqual(root, self.publish_repo)


    def test_publish_requires_git_root_write_acl(self):
        # The publish transaction verifies HEAD, which creates .git/HEAD.lock;
        # the broker must refuse early when the common Git directory is not
        # writable rather than failing deep inside update-ref.
        candidate, tree = self._candidate()
        git_root = self.publish_repo / ".git"
        real_access = os.access

        def fake_access(path, mode):
            if Path(path) == git_root and mode & os.W_OK:
                return False
            return real_access(path, mode)

        with patch("mcp_lab.broker.os.access", side_effect=fake_access):
            with self.assertRaisesRegex(BrokerError, "lacks Git metadata write ACLs"):
                _handle(self.service, self._request(candidate, tree))

    def test_publish_leaves_head_and_config_content_untouched(self):
        candidate, tree = self._candidate()
        head_path = self.publish_repo / ".git" / "HEAD"
        config_path = self.publish_repo / ".git" / "config"
        head_before = head_path.read_bytes()
        config_before = config_path.read_bytes()
        result = _handle(self.service, self._request(candidate, tree))
        self.assertEqual(result["status"], "created")
        self.assertEqual(head_path.read_bytes(), head_before)
        self.assertEqual(config_path.read_bytes(), config_before)


class BrokerRegistryTests(_BrokerTestCase):
    def _service(self):
        return BrokerService(self.config)

    def _terminal(self, service, index, *, retrieved, started):
        worker = _Worker(
            worker_id=f"w{index}", idempotency_key=f"k{index}", request_digest="d",
            container=f"c{index}", workspace_id=self.workspace_id, image="fixture:latest",
            state="done", exit_code=0, started_at=started,
        )
        worker.result_retrieved = retrieved
        service._workers[worker.worker_id] = worker
        return worker

    def test_worker_status_waits_for_atomic_terminal_receipt(self):
        service = self._service()
        worker = _Worker(
            worker_id="live", idempotency_key="key", request_digest="d",
            container="c", workspace_id=self.workspace_id, image="fixture:latest",
        )
        service._workers[worker.worker_id] = worker
        entered = threading.Event()
        lock = threading.Lock()

        class ObservedLock:
            def __enter__(self):
                entered.set()
                lock.acquire()

            def __exit__(self, *_):
                lock.release()

        worker.lock = ObservedLock()
        replies = []

        def read_status():
            replies.append(service._dispatch("worker.status", {"worker_id": worker.worker_id}))

        thread = threading.Thread(target=read_status)
        with lock:
            # Simulate the completion path between its two writes.
            worker.state = "done"
            thread.start()
            attempted = entered.wait(1)
            worker.exit_code = 0
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(attempted, "worker.status did not take the worker lock")
        self.assertEqual(replies, [{"worker_id": "live", "state": "done", "exit_code": 0}])
        self.assertFalse(worker.result_retrieved)

    def test_prune_evicts_consumed_results_before_unretrieved(self):
        service = self._service()
        total = _MAX_RETAINED_TERMINAL_WORKERS + 4
        for index in range(total):
            # The four oldest workers have already had their results consumed.
            self._terminal(
                service, index,
                retrieved=index < 4, started=float(index),
            )
        service._prune_terminal_workers()
        self.assertEqual(len(service._workers), _MAX_RETAINED_TERMINAL_WORKERS)
        for index in range(4):
            self.assertNotIn(f"w{index}", service._workers)
        self.assertIn(f"w{4}", service._workers)

    def test_pending_cancel_is_not_evicted_or_counted_as_retrieved(self):
        service = self._service()
        pending = _Worker(
            worker_id="pending", idempotency_key="pending-key", request_digest="d",
            container="c-pending", workspace_id=self.workspace_id,
            image="fixture:latest", state="cancelled", started_at=-1,
        )
        service._workers[pending.worker_id] = pending
        reply = service._result_payload(pending)
        self.assertIsNone(reply["exit_code"])
        for index in range(_MAX_RETAINED_TERMINAL_WORKERS + 1):
            self._terminal(service, index, retrieved=False, started=float(index))
        service._prune_terminal_workers()
        self.assertTrue(pending.worker_id in service._workers, "pending cancellation was evicted")
        self.assertFalse(pending.result_retrieved)
        self.assertEqual(len(service._workers), _MAX_RETAINED_TERMINAL_WORKERS + 1)
        with pending.lock:
            pending.exit_code = 137
        self.assertEqual(service._result_payload(pending)["exit_code"], 137)
        self.assertTrue(pending.result_retrieved)
        service._prune_terminal_workers()
        self.assertNotIn(pending.worker_id, service._workers)
        self.assertEqual(len(service._workers), _MAX_RETAINED_TERMINAL_WORKERS)

    def test_cancel_restores_state_when_removal_fails(self):
        service = self._service()
        worker = _Worker(
            worker_id="live", idempotency_key="k", request_digest="d",
            container="c", workspace_id=self.workspace_id, image="fixture:latest",
            state="running",
        )
        service._workers["live"] = worker
        with patch.object(service, "_remove_container", side_effect=OSError("docker gone")):
            with self.assertRaises(OSError):
                service._cancel_worker(worker)
        self.assertEqual(worker.state, "running")
        with patch.object(service, "_remove_container", return_value=None):
            result = service._cancel_worker(worker)
        self.assertTrue(result["cancelled"])
        self.assertEqual(worker.state, "cancelled")

    def test_cancel_does_not_restore_a_completed_worker(self):
        service = self._service()
        worker = _Worker(
            worker_id="done", idempotency_key="k", request_digest="d",
            container="c", workspace_id=self.workspace_id, image="fixture:latest",
            state="running", exit_code=None,
        )
        service._workers["done"] = worker

        def complete_then_fail(_container):
            # The completion path sets the exit code while the worker is
            # marked cancelled, then the container removal fails.
            worker.exit_code = 0
            raise OSError("docker gone")

        with patch.object(service, "_remove_container", side_effect=complete_then_fail):
            with self.assertRaises(OSError):
                service._cancel_worker(worker)
        self.assertEqual(worker.state, "cancelled")
