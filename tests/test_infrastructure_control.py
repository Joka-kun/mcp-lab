from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.infrastructure_control import (
    confirm_operation_plan,
    evaluate_operation,
    execute_operation_plan,
    prepare_operation,
    reconcile_interrupted_runs,
    record_plan_recovery,
    register_provider_adapter,
)
from mcp_lab.infrastructure_operations import InfrastructureOperationError
from mcp_lab.infrastructure_state import (
    InfrastructureTargetError,
    register_target,
    set_target_enabled,
    set_target_permissions,
)


class InfrastructurePlanTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.state = Path(self.temporary.name) / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("docker host", "docker", "local", privilege_level="rootless")
        self.target = set_target_permissions(
            self.target.id,
            ["docker.inventory", "docker.container.stop", "docker.container.remove", "docker.volume.remove"],
        )

    def test_read_only_and_ordinary_change_intents_have_no_confirmation_token(self):
        read = prepare_operation(self.target.id, "docker.inventory", {}, "read-req-001")
        change = prepare_operation(
            self.target.id, "docker.container.stop", {"container_id": "a" * 64}, "stop-req-001"
        )
        self.assertEqual(read.status, "confirmed")
        self.assertFalse(read.requires_confirmation)
        self.assertIsNone(read.confirmation_token)
        self.assertEqual(change.status, "confirmed")
        self.assertFalse(change.requires_confirmation)
        self.assertIsNone(change.confirmation_token)

    def test_destructive_and_critical_intents_require_exact_one_time_confirmation(self):
        plan = prepare_operation(
            self.target.id, "docker.container.remove", {"container_id": "b" * 64}, "remove-req-001"
        )
        self.assertEqual(plan.status, "planned")
        self.assertTrue(plan.requires_confirmation)
        self.assertRegex(plan.confirmation_token or "", r"^[0-9a-f]{64}$")

        database = self.state / "state.sqlite3"
        with sqlite3.connect(database) as connection:
            stored_hash = connection.execute(
                "SELECT confirmation_sha256 FROM infrastructure_plans WHERE id = ?", (plan.id,)
            ).fetchone()[0]
            events = connection.execute(
                "SELECT event_type, details_json FROM infrastructure_events WHERE plan_id = ? ORDER BY sequence",
                (plan.id,),
            ).fetchall()
        self.assertEqual(stored_hash, hashlib.sha256(plan.confirmation_token.encode()).hexdigest())
        self.assertNotIn(plan.confirmation_token, str(events))
        with self.assertRaisesRegex(InfrastructureOperationError, "does not match"):
            confirm_operation_plan(plan.id, "0" * 64)
        confirmed = confirm_operation_plan(plan.id, plan.confirmation_token)
        self.assertEqual(confirmed.status, "confirmed")
        with self.assertRaisesRegex(InfrastructureOperationError, "not awaiting"):
            confirm_operation_plan(plan.id, plan.confirmation_token)
        volume = prepare_operation(
            self.target.id, "docker.volume.remove", {"volume": "project-data"}, "volume-req-001"
        )
        self.assertEqual(volume.risk, "critical")
        self.assertEqual(volume.status, "planned")

    def test_idempotent_retry_reuses_plan_but_rejects_changed_intent(self):
        args = {"container_id": "c" * 64}
        original = prepare_operation(self.target.id, "docker.container.remove", args, "retry-req-001")
        retry = prepare_operation(self.target.id, "docker.container.remove", args, "retry-req-001")
        self.assertEqual(retry.id, original.id)
        self.assertTrue(retry.reused)
        self.assertIsNone(retry.confirmation_token)
        with self.assertRaisesRegex(InfrastructureOperationError, "different operation"):
            prepare_operation(
                self.target.id, "docker.container.remove", {"container_id": "d" * 64}, "retry-req-001"
            )

    def test_unknown_disabled_unpermitted_and_rootful_targets_fail_closed(self):
        with self.assertRaisesRegex(InfrastructureTargetError, "unknown or disabled"):
            prepare_operation("unknown", "docker.inventory", {}, "unknown-req-001")
        with self.assertRaisesRegex(InfrastructureOperationError, "not granted"):
            prepare_operation(self.target.id, "docker.images.list", {}, "ungranted-req-001")
        set_target_enabled(self.target.id, False)
        with self.assertRaisesRegex(InfrastructureTargetError, "unknown or disabled"):
            prepare_operation(self.target.id, "docker.inventory", {}, "disabled-req-001")

        rootful = register_target(
            "rootful host", "docker", "local", privilege_level="host-admin-equivalent"
        )
        with self.assertRaisesRegex(InfrastructureTargetError, "privilege acceptance"):
            set_target_permissions(rootful.id, ["docker.container.stop"], rootful_accepted=False)
        with sqlite3.connect(self.state / "state.sqlite3") as connection:
            connection.execute(
                "UPDATE infrastructure_targets SET allowed_operations_json = ? WHERE id = ?",
                (json.dumps(["docker.container.stop"]), rootful.id),
            )
        with self.assertRaisesRegex(InfrastructureOperationError, "acceptance"):
            prepare_operation(
                rootful.id, "docker.container.stop", {"container_id": "e" * 64}, "rootful-req-001"
            )

    def test_expired_confirmation_updates_plan_and_records_event(self):
        plan = prepare_operation(
            self.target.id, "docker.container.remove", {"container_id": "f" * 64}, "expire-req-001"
        )
        with sqlite3.connect(self.state / "state.sqlite3") as connection:
            connection.execute(
                "UPDATE infrastructure_plans SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
                (plan.id,),
            )
        with self.assertRaisesRegex(InfrastructureOperationError, "expired"):
            confirm_operation_plan(plan.id, plan.confirmation_token or "")
        with sqlite3.connect(self.state / "state.sqlite3") as connection:
            status = connection.execute(
                "SELECT status FROM infrastructure_plans WHERE id = ?", (plan.id,)
            ).fetchone()[0]
            event = connection.execute(
                "SELECT event_type FROM infrastructure_events WHERE plan_id = ? ORDER BY sequence DESC LIMIT 1",
                (plan.id,),
            ).fetchone()[0]
        self.assertEqual(status, "expired")
        self.assertEqual(event, "expired")

    def test_target_policy_changes_cancel_unconsumed_confirmation(self):
        plan = prepare_operation(
            self.target.id, "docker.container.remove", {"container_id": "1" * 64}, "policy-req-001"
        )
        set_target_permissions(self.target.id, ["docker.inventory"])
        with self.assertRaisesRegex(InfrastructureOperationError, "not awaiting"):
            confirm_operation_plan(plan.id, plan.confirmation_token or "")
        with sqlite3.connect(self.state / "state.sqlite3") as connection:
            status, details = connection.execute(
                """SELECT p.status, e.details_json FROM infrastructure_plans p
                   JOIN infrastructure_events e ON e.plan_id = p.id
                   WHERE p.id = ? ORDER BY e.sequence DESC LIMIT 1""",
                (plan.id,),
            ).fetchone()
        self.assertEqual(status, "cancelled")
        self.assertEqual(json.loads(details)["reason"], "target_permissions_changed")

    def test_host_key_change_cancels_unconsumed_confirmation(self):
        remote = register_target(
            "remote docker", "docker", "ssh://operator@host",
            host_key_sha256="a" * 64, credential_ref="host-key", privilege_level="rootless",
            allowed_operations=["docker.container.remove"],
        )
        plan = prepare_operation(
            remote.id, "docker.container.remove", {"container_id": "2" * 64}, "hostkey-req-001"
        )
        from mcp_lab.infrastructure_state import update_target_connection

        update_target_connection(
            remote.id, "ssh://operator@host", host_key_sha256="b" * 64,
            credential_ref="host-key", privilege_level="rootless",
        )
        with self.assertRaisesRegex(InfrastructureOperationError, "not awaiting"):
            confirm_operation_plan(plan.id, plan.confirmation_token or "")

    def test_plan_and_confirmation_do_not_execute_a_process(self):
        with patch("subprocess.Popen") as popen, patch("mcp_lab._process.run_bounded_process") as runner:
            plan = prepare_operation(self.target.id, "docker.inventory", {}, "noexec-req-001")
            with self.assertRaises(InfrastructureOperationError):
                confirm_operation_plan(plan.id, "0" * 64)
        popen.assert_not_called()
        runner.assert_not_called()



class _RecordingAdapter:
    provider = "docker"

    def __init__(self, result=None, error=None):
        self.result = {"ok": True} if result is None else result
        self.error = error
        self.calls: list[tuple] = []

    def execute(self, target, operation_id, arguments):
        self.calls.append((target.id, operation_id, arguments))
        if self.error is not None:
            raise self.error
        return self.result

    def reconcile(self, target, operation_id, arguments):
        return {"reconciled": True}


class InfrastructurePolicyAndExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.state = Path(self.temporary.name) / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("docker host", "docker", "local", privilege_level="rootless")
        self.target = set_target_permissions(
            self.target.id,
            ["docker.inventory", "docker.container.stop", "docker.container.remove", "docker.volume.remove"],
        )
        self.adapter = _RecordingAdapter()
        previous = register_provider_adapter(self.adapter)

        def restore():
            import mcp_lab.infrastructure_control as control

            if previous is None:
                control._ADAPTERS.pop("docker", None)
            else:
                control._ADAPTERS["docker"] = previous

        self.addCleanup(restore)

    def database(self):
        return sqlite3.connect(self.state / "state.sqlite3")

    def test_policy_evaluation_reports_allows_and_denial_reasons(self):
        allowed = evaluate_operation(self.target.id, "docker.inventory", {})
        self.assertTrue(allowed.allowed)
        self.assertFalse(allowed.requires_confirmation)
        self.assertEqual(allowed.reasons, ())
        destructive = evaluate_operation(
            self.target.id, "docker.container.remove", {"container_id": "a" * 64}
        )
        self.assertTrue(destructive.allowed)
        self.assertTrue(destructive.requires_confirmation)
        self.assertIn("confirmation_required", destructive.reasons)
        critical = evaluate_operation(self.target.id, "docker.volume.remove", {"volume": "data"})
        self.assertIn("recovery_plan_required", critical.reasons)
        ungranted = evaluate_operation(self.target.id, "docker.images.list", {})
        self.assertFalse(ungranted.allowed)
        self.assertEqual(ungranted.reasons, ("operation_not_granted",))
        unknown_target = evaluate_operation("missing", "docker.inventory", {})
        self.assertEqual(unknown_target.reasons, ("target_not_registered",))
        unknown_operation = evaluate_operation(self.target.id, "docker.nope", {})
        self.assertEqual(unknown_operation.reasons, ("operation_not_registered",))
        bad_arguments = evaluate_operation(
            self.target.id, "docker.container.remove", {"container_id": "not a digest"}
        )
        self.assertEqual(bad_arguments.reasons, ("invalid_arguments",))
        set_target_enabled(self.target.id, False)
        disabled = evaluate_operation(self.target.id, "docker.inventory", {})
        self.assertEqual(disabled.reasons, ("target_disabled",))
        set_target_enabled(self.target.id, True)

        rootful = register_target(
            "rootful host", "docker", "local", privilege_level="host-admin-equivalent",
            allowed_operations=["docker.inventory"],
        )
        with self.database() as connection:
            connection.execute(
                "UPDATE infrastructure_targets SET allowed_operations_json = ? WHERE id = ?",
                (json.dumps(["docker.inventory", "docker.container.stop"]), rootful.id),
            )
        decision = evaluate_operation(
            rootful.id, "docker.container.stop", {"container_id": "e" * 64}
        )
        self.assertEqual(decision.reasons, ("rootful_privilege_not_accepted",))

    def test_linux_service_change_requires_grant(self):
        target = register_target(
            "linux host", "linux", "local",
            allowed_operations=["linux.service.start", "linux.service.status"],
        )
        denied = evaluate_operation(target.id, "linux.service.stop", {"unit": "demo.service"})
        self.assertFalse(denied.allowed)
        self.assertEqual(denied.reasons, ("operation_not_granted",))
        granted = evaluate_operation(target.id, "linux.service.start", {"unit": "demo.service"})
        self.assertTrue(granted.allowed)
        self.assertFalse(granted.requires_confirmation)
        with self.assertRaisesRegex(InfrastructureOperationError, "not granted"):
            prepare_operation(target.id, "linux.service.stop", {"unit": "demo.service"}, "svc-deny-001")
        with self.assertRaisesRegex(InfrastructureOperationError, "systemd unit name"):
            prepare_operation(target.id, "linux.service.start", {"unit": "demo; rm -rf /"}, "svc-bad-001")

    def test_network_route_change_requires_recorded_recovery(self):
        target = register_target(
            "network host", "network", "local",
            allowed_operations=["network.route.add", "network.route.show", "network.route.del"],
        )
        decision = evaluate_operation(
            target.id, "network.route.add",
            {"destination": "192.0.2.0/24", "gateway": "192.168.1.1"},
        )
        self.assertIn("recovery_plan_required", decision.reasons)
        plan = prepare_operation(
            target.id, "network.route.add",
            {"destination": "192.0.2.0/24", "gateway": "192.168.1.1"},
            "route-req-001",
        )
        confirm_operation_plan(plan.id, plan.confirmation_token or "")
        with self.assertRaisesRegex(InfrastructureOperationError, "recovery plan"):
            execute_operation_plan(plan.id)
        recorded = record_plan_recovery(plan.id, {"action": "remove the route again"})
        self.assertEqual(recorded.status, "confirmed")

    def test_execute_without_adapter_fails_closed(self):
        plan = prepare_operation(self.target.id, "docker.inventory", {}, "noadapter-req-001")
        import mcp_lab.infrastructure_control as control

        with patch.dict(control._ADAPTERS, {}, clear=True), patch.object(
            control, "_build_default_adapter", return_value=None
        ):
            with self.assertRaisesRegex(InfrastructureOperationError, "no provider adapter"):
                execute_operation_plan(plan.id)
        with self.database() as connection:
            status = connection.execute(
                "SELECT status FROM infrastructure_plans WHERE id = ?", (plan.id,)
            ).fetchone()[0]
            runs = connection.execute(
                "SELECT COUNT(*) FROM infrastructure_runs WHERE plan_id = ?", (plan.id,)
            ).fetchone()[0]
        self.assertEqual(status, "confirmed")
        self.assertEqual(runs, 0)
        self.assertEqual(self.adapter.calls, [])

    def test_default_provider_adapters_resolve_per_target(self):
        import mcp_lab.infrastructure_control as control
        from mcp_lab.infrastructure_compose import ComposeAdapter
        from mcp_lab.infrastructure_docker import DockerAdapter
        from mcp_lab.infrastructure_linux import LinuxAdapter
        from mcp_lab.infrastructure_network import NetworkAdapter

        with patch.dict(control._ADAPTERS, {}, clear=True):
            local = register_target("dl", "docker", "local", privilege_level="rootless")
            remote = register_target(
                "dr", "docker", "ssh://operator@host", host_key_sha256="a" * 64, credential_ref="k"
            )
            compose = register_target("cp", "compose", "local")
            linux = register_target("lx", "linux", "local")
            network = register_target("nt", "network", "local")
            self.assertIsInstance(control._resolve_adapter("docker", local), DockerAdapter)
            self.assertIsInstance(control._resolve_adapter("docker", remote), DockerAdapter)
            self.assertIsInstance(control._resolve_adapter("compose", compose), ComposeAdapter)
            self.assertIsInstance(control._resolve_adapter("linux", linux), LinuxAdapter)
            self.assertIsInstance(control._resolve_adapter("network", network), NetworkAdapter)

    def test_registered_adapter_takes_precedence_over_default(self):
        import mcp_lab.infrastructure_control as control

        with patch.dict(control._ADAPTERS, {"docker": self.adapter}, clear=True):
            target = register_target("dp", "docker", "local", privilege_level="rootless")
            self.assertIs(control._resolve_adapter("docker", target), self.adapter)

    def test_destructive_execution_requires_confirmation(self):
        plan = prepare_operation(
            self.target.id, "docker.container.remove", {"container_id": "b" * 64}, "missing-req-001"
        )
        with self.assertRaisesRegex(InfrastructureOperationError, "awaiting confirmation"):
            execute_operation_plan(plan.id)
        self.assertEqual(self.adapter.calls, [])
        with self.database() as connection:
            status = connection.execute(
                "SELECT status FROM infrastructure_plans WHERE id = ?", (plan.id,)
            ).fetchone()[0]
        self.assertEqual(status, "planned")

    def test_replayed_and_stale_confirmations_are_rejected(self):
        first = prepare_operation(
            self.target.id, "docker.container.remove", {"container_id": "c" * 64}, "replay-a"
        )
        second = prepare_operation(
            self.target.id, "docker.container.remove", {"container_id": "d" * 64}, "replay-b"
        )
        confirm_operation_plan(first.id, first.confirmation_token or "")
        with self.assertRaisesRegex(InfrastructureOperationError, "does not match"):
            confirm_operation_plan(second.id, first.confirmation_token or "")
        confirm_operation_plan(second.id, second.confirmation_token or "")
        with self.database() as connection:
            connection.execute(
                "UPDATE infrastructure_plans SET expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?",
                (second.id,),
            )
        with self.assertRaisesRegex(InfrastructureOperationError, "expired"):
            execute_operation_plan(second.id)
        with self.database() as connection:
            status = connection.execute(
                "SELECT status FROM infrastructure_plans WHERE id = ?", (second.id,)
            ).fetchone()[0]
        self.assertEqual(status, "expired")
        self.assertEqual(self.adapter.calls, [])
        result = execute_operation_plan(first.id)
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(self.adapter.calls), 1)
        replay = execute_operation_plan(first.id)
        self.assertTrue(replay.reused)
        self.assertEqual(replay.result, {"ok": True})
        self.assertEqual(len(self.adapter.calls), 1)

    def test_execute_flow_records_run_lease_and_events(self):
        self.adapter.result = {"containers": []}
        plan = prepare_operation(self.target.id, "docker.inventory", {}, "flow-req-001")
        result = execute_operation_plan(plan.id)
        self.assertEqual(result.status, "completed")
        self.assertFalse(result.reused)
        self.assertEqual(result.result, {"containers": []})
        self.assertIsNone(result.error_code)
        self.assertEqual(self.adapter.calls, [(self.target.id, "docker.inventory", {})])
        with self.database() as connection:
            plan_status = connection.execute(
                "SELECT status FROM infrastructure_plans WHERE id = ?", (plan.id,)
            ).fetchone()[0]
            run = connection.execute(
                "SELECT status, attempt, result_json FROM infrastructure_runs WHERE plan_id = ?",
                (plan.id,),
            ).fetchone()
            event_types = [
                row[0]
                for row in connection.execute(
                    "SELECT event_type FROM infrastructure_events WHERE plan_id = ? ORDER BY sequence",
                    (plan.id,),
                )
            ]
            leases = connection.execute(
                "SELECT COUNT(*) FROM infrastructure_leases WHERE target_id = ?", (self.target.id,)
            ).fetchone()[0]
        self.assertEqual(plan_status, "completed")
        self.assertEqual(run, ("completed", 1, '{"containers":[]}'))
        self.assertEqual(event_types, ["planned", "intent_confirmed", "execution_started", "execution_completed"])
        self.assertEqual(leases, 0)

    def test_execute_detects_modified_arguments(self):
        plan = prepare_operation(self.target.id, "docker.inventory", {}, "modify-req-001")
        with self.database() as connection:
            connection.execute(
                "UPDATE infrastructure_plans SET arguments_json = '{\"extra\":1}' WHERE id = ?",
                (plan.id,),
            )
        with self.assertRaisesRegex(InfrastructureOperationError, "digest"):
            execute_operation_plan(plan.id)
        self.assertEqual(self.adapter.calls, [])

    def test_critical_execution_requires_recovery_then_succeeds(self):
        plan = prepare_operation(
            self.target.id, "docker.volume.remove", {"volume": "project-data"}, "critical-req-001"
        )
        confirm_operation_plan(plan.id, plan.confirmation_token or "")
        with self.assertRaisesRegex(InfrastructureOperationError, "recovery plan"):
            execute_operation_plan(plan.id)
        with self.assertRaises(InfrastructureOperationError):
            record_plan_recovery(plan.id, ["not", "an", "object"])
        recorded = record_plan_recovery(plan.id, {"action": "restore volume from verified backup"})
        self.assertEqual(recorded.status, "confirmed")
        result = execute_operation_plan(plan.id)
        self.assertEqual(result.status, "completed")
        self.assertEqual(self.adapter.calls, [(self.target.id, "docker.volume.remove", {"volume": "project-data"})])
        with self.assertRaisesRegex(InfrastructureOperationError, "before execution"):
            record_plan_recovery(plan.id, {"action": "again"})

    def test_failed_adapter_execution_is_recorded_and_released(self):
        self.adapter.error = RuntimeError("engine down")
        plan = prepare_operation(self.target.id, "docker.inventory", {}, "fail-req-001")
        result = execute_operation_plan(plan.id)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error_code, "RuntimeError")
        with self.database() as connection:
            plan_status = connection.execute(
                "SELECT status FROM infrastructure_plans WHERE id = ?", (plan.id,)
            ).fetchone()[0]
            run = connection.execute(
                "SELECT status, error_code FROM infrastructure_runs WHERE plan_id = ?", (plan.id,)
            ).fetchone()
            leases = connection.execute(
                "SELECT COUNT(*) FROM infrastructure_leases WHERE target_id = ?", (self.target.id,)
            ).fetchone()[0]
            event = connection.execute(
                """SELECT details_json FROM infrastructure_events
                   WHERE plan_id = ? ORDER BY sequence DESC LIMIT 1""",
                (plan.id,),
            ).fetchone()[0]
        self.assertEqual(plan_status, "failed")
        self.assertEqual(run, ("failed", "RuntimeError"))
        self.assertEqual(leases, 0)
        self.assertEqual(json.loads(event)["error_code"], "RuntimeError")

    def test_active_lease_serializes_concurrent_runs(self):
        plan = prepare_operation(
            self.target.id, "docker.container.stop", {"container_id": "f" * 64}, "lease-req-001"
        )
        with self.database() as connection:
            connection.execute(
                """INSERT INTO infrastructure_runs (id, plan_id, attempt, status, started_at)
                   VALUES ('lease-run', ?, 1, 'running', '2026-01-01T00:00:00+00:00')""",
                (plan.id,),
            )
            connection.execute(
                """INSERT INTO infrastructure_leases (target_id, resource_key, run_id, expires_at)
                   VALUES (?, ?, 'lease-run', '2999-01-01T00:00:00+00:00')""",
                (self.target.id, f"container/{'f' * 64}"),
            )
        with self.assertRaisesRegex(InfrastructureOperationError, "leased"):
            execute_operation_plan(plan.id)
        self.assertEqual(self.adapter.calls, [])
        with self.database() as connection:
            connection.execute("UPDATE infrastructure_runs SET status = 'completed' WHERE id = 'lease-run'")
        result = execute_operation_plan(plan.id)
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(self.adapter.calls), 1)


class InfrastructureReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.state = Path(self.temporary.name) / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("docker host", "docker", "local", privilege_level="rootless")
        self.target = set_target_permissions(
            self.target.id,
            ["docker.inventory", "docker.container.stop", "docker.container.remove", "docker.volume.remove"],
        )
        self.adapter = _RecordingAdapter()
        previous = register_provider_adapter(self.adapter)

        def restore():
            import mcp_lab.infrastructure_control as control

            if previous is None:
                control._ADAPTERS.pop("docker", None)
            else:
                control._ADAPTERS["docker"] = previous

        self.addCleanup(restore)

    def database(self):
        return sqlite3.connect(self.state / "state.sqlite3")

    def _simulate_crash(self, plan, resource_key, *, lease_expires="2020-01-01T00:00:00+00:00"):
        with self.database() as connection:
            connection.execute(
                """INSERT INTO infrastructure_runs (id, plan_id, attempt, status, started_at)
                   VALUES ('crash-run', ?, 1, 'running', '2026-01-01T00:00:00+00:00')""",
                (plan.id,),
            )
            connection.execute(
                """INSERT INTO infrastructure_leases (target_id, resource_key, run_id, expires_at)
                   VALUES (?, ?, 'crash-run', ?)""",
                (self.target.id, resource_key, lease_expires),
            )
            connection.execute(
                "UPDATE infrastructure_plans SET status = 'running' WHERE id = ?", (plan.id,)
            )

    def test_interrupted_destructive_plan_requires_a_new_plan(self):
        plan = prepare_operation(
            self.target.id, "docker.container.remove", {"container_id": "a" * 64}, "crash-req-001"
        )
        confirm_operation_plan(plan.id, plan.confirmation_token)
        self._simulate_crash(plan, f"container/{'a' * 64}")
        records = reconcile_interrupted_runs()
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.run_status, "interrupted")
        self.assertEqual(record.plan_status, "interrupted")
        self.assertIsNone(record.effect_observed)
        with self.assertRaisesRegex(InfrastructureOperationError, "interrupted"):
            execute_operation_plan(plan.id)
        self.assertEqual(self.adapter.calls, [])
        with self.database() as connection:
            leases = connection.execute("SELECT COUNT(*) FROM infrastructure_leases").fetchone()[0]
            events = connection.execute(
                "SELECT details_json FROM infrastructure_events WHERE plan_id = ? AND event_type = 'reconciled'",
                (plan.id,),
            ).fetchall()
        self.assertEqual(leases, 0)
        self.assertEqual(len(events), 1)
        details = json.loads(events[0][0])
        self.assertIsNone(details["effect_observed"])
        self.assertIn("observation_error", details)

    def test_observed_effect_completes_the_interrupted_plan(self):
        self.adapter.reconcile = lambda target, operation_id, arguments: {"effect_observed": True}
        plan = prepare_operation(
            self.target.id, "docker.container.remove", {"container_id": "b" * 64}, "crash-req-002"
        )
        confirm_operation_plan(plan.id, plan.confirmation_token)
        self._simulate_crash(plan, f"container/{'b' * 64}")
        records = reconcile_interrupted_runs()
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0].effect_observed)
        self.assertEqual(records[0].run_status, "reconciled")
        self.assertEqual(records[0].plan_status, "completed")
        with self.database() as connection:
            run = connection.execute(
                "SELECT status, result_json FROM infrastructure_runs WHERE id = 'crash-run'"
            ).fetchone()
            plan_row = connection.execute(
                "SELECT status FROM infrastructure_plans WHERE id = ?", (plan.id,)
            ).fetchone()
        self.assertEqual(run[0], "reconciled")
        self.assertEqual(json.loads(run[1]), {"effect_observed": True})
        self.assertEqual(plan_row[0], "completed")

    def test_run_with_live_lease_is_left_alone(self):
        plan = prepare_operation(
            self.target.id, "docker.container.stop", {"container_id": "c" * 64}, "crash-req-003"
        )
        self._simulate_crash(plan, f"container/{'c' * 64}", lease_expires="2999-01-01T00:00:00+00:00")
        self.assertEqual(reconcile_interrupted_runs(), ())
        with self.database() as connection:
            run = connection.execute("SELECT status FROM infrastructure_runs WHERE id = 'crash-run'").fetchone()
            leases = connection.execute("SELECT COUNT(*) FROM infrastructure_leases").fetchone()[0]
        self.assertEqual(run[0], "running")
        self.assertEqual(leases, 1)

    def test_reconcile_without_adapter_or_target_marks_interrupted(self):
        import mcp_lab.infrastructure_control as control

        control._ADAPTERS.pop("docker", None)
        plan = prepare_operation(
            self.target.id, "docker.inventory", {}, "crash-req-004"
        )
        self._simulate_crash(plan, "inventory")
        records = reconcile_interrupted_runs()
        self.assertEqual(len(records), 1)
        self.assertIsNone(records[0].effect_observed)
        self.assertEqual(records[0].plan_status, "interrupted")
        with self.database() as connection:
            run = connection.execute(
                "SELECT status, result_json FROM infrastructure_runs WHERE id = 'crash-run'"
            ).fetchone()
        self.assertEqual(run[0], "interrupted")
        self.assertIsNone(run[1])
if __name__ == "__main__":
    unittest.main()
