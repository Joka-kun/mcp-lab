from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.infrastructure_control import confirm_operation_plan, prepare_operation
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


if __name__ == "__main__":
    unittest.main()
