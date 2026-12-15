from __future__ import annotations

import dataclasses
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.infrastructure_state import (
    InfrastructureTargetError,
    get_target,
    list_targets,
    register_target,
    set_target_enabled,
    set_target_permissions,
    update_target_connection,
)


class InfrastructureTargetRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.state = Path(self.temporary.name) / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_registration_is_explicit_stable_and_lists_no_credentials(self):
        target = register_target("Example Target", "docker", "local", privilege_level="rootless")
        self.assertTrue(target.id)
        self.assertEqual(target.endpoint, "local")
        self.assertEqual(target.privilege_level, "rootless")
        self.assertEqual(list_targets(), [target])
        self.assertEqual(get_target(target.id), target)
        self.assertIsNone(get_target("unknown"))

        with sqlite3.connect(self.state / "state.sqlite3") as connection:
            stored = connection.execute(
                "SELECT credential_ref, capabilities_json FROM infrastructure_targets WHERE id = ?",
                (target.id,),
            ).fetchone()
        self.assertIsNone(stored[0])
        self.assertIn("docker.inventory", stored[1])
        self.assertNotIn("credential_ref", dataclasses.asdict(target))

    def test_target_names_are_unique_case_insensitively(self):
        register_target("Example Host", "linux", "local")
        with self.assertRaisesRegex(InfrastructureTargetError, "already registered"):
            register_target("example host", "linux", "local")

    def test_remote_target_requires_pinned_host_key_and_credential_reference(self):
        fingerprint = "a" * 64
        target = register_target(
            "remote", "docker", "ssh://operator@test-host:22",
            host_key_sha256=fingerprint, credential_ref="test-host-key",
        )
        self.assertEqual(target.host_key_sha256, fingerprint)
        self.assertNotIn("test-host-key", repr(target))
        with sqlite3.connect(self.state / "state.sqlite3") as connection:
            self.assertEqual(
                connection.execute("SELECT credential_ref FROM infrastructure_targets WHERE id = ?", (target.id,)).fetchone()[0],
                "test-host-key",
            )

    def test_invalid_provider_endpoint_credentials_and_host_key_fail_closed(self):
        cases = [
            ("bad", "shell", "local", None, None),
            ("bad", "docker", "ssh://operator@test-host", None, "key"),
            ("bad", "docker", "ssh://operator@test-host", "a" * 64, None),
            ("bad", "docker", "ssh://operator:password@test-host", "a" * 64, "key"),
            ("bad", "docker", "ssh://operator@test-host?proxy=x", "a" * 64, "key"),
            ("bad", "docker", "local", "a" * 64, "key"),
            ("bad", "docker", "ssh://operator@test-host", "z" * 64, "key"),
            ("bad", "docker", "ssh://operator@test-host", "a" * 64, "../key"),
        ]
        for name, provider, endpoint, host_key, credential in cases:
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(InfrastructureTargetError):
                    register_target(
                        name, provider, endpoint,
                        host_key_sha256=host_key, credential_ref=credential,
                    )
        self.assertEqual(list_targets(), [])

    def test_target_can_be_disabled_and_reenabled_by_stable_id(self):
        target = register_target("nas", "network", "local")
        disabled = set_target_enabled(target.id, False)
        self.assertFalse(disabled.enabled)
        self.assertEqual(list_targets(), [])
        self.assertEqual(list_targets(include_disabled=True), [disabled])
        enabled = set_target_enabled(target.id, True)
        self.assertTrue(enabled.enabled)
        with self.assertRaisesRegex(InfrastructureTargetError, "not registered"):
            set_target_enabled("unknown", True)

    def test_remote_endpoint_and_credential_rotation_keeps_target_id(self):
        target = register_target("server", "linux", "local")
        updated = update_target_connection(
            target.id, "ssh://operator@test-host:22", host_key_sha256="b" * 64,
            credential_ref="rotated-key", privilege_level="rootless",
        )
        self.assertEqual(updated.id, target.id)
        self.assertEqual(updated.endpoint, "ssh://operator@test-host:22")
        self.assertEqual(updated.host_key_sha256, "b" * 64)
        self.assertEqual(updated.privilege_level, "rootless")
        rotated = update_target_connection(
            target.id, "ssh://operator@test-host:22", host_key_sha256="c" * 64,
            credential_ref="rotated-key",
        )
        self.assertEqual(rotated.privilege_level, "rootless")
        with sqlite3.connect(self.state / "state.sqlite3") as connection:
            self.assertEqual(
                connection.execute("SELECT credential_ref FROM infrastructure_targets WHERE id = ?", (target.id,)).fetchone()[0],
                "rotated-key",
            )
        with self.assertRaises(InfrastructureTargetError):
            update_target_connection(target.id, "ssh://operator@test-host", credential_ref="rotated-key")
        self.assertEqual(get_target(target.id), rotated)

    def test_allowed_operation_grants_are_typed_and_empty_by_default(self):
        target = register_target("local docker", "docker", "local", privilege_level="rootless")
        self.assertEqual(target.allowed_operations, ())
        updated = set_target_permissions(target.id, ["docker.inventory", "docker.container.stop"])
        self.assertEqual(updated.allowed_operations, ("docker.container.stop", "docker.inventory"))
        with self.assertRaisesRegex(InfrastructureTargetError, "not supported"):
            set_target_permissions(target.id, ["docker.container.exec"])
        with self.assertRaisesRegex(InfrastructureTargetError, "duplicates"):
            set_target_permissions(target.id, ["docker.inventory", "docker.inventory"])
        self.assertEqual(get_target(target.id), updated)

    def test_batch_cancellation_preserves_other_targets_and_confirmed_plans(self):
        from mcp_lab.infrastructure_control import prepare_operation
        from mcp_lab.infrastructure_state import _cancel_pending_plans

        grants = ["docker.inventory", "docker.container.remove"]
        target = register_target("first", "docker", "local", privilege_level="rootless",
                                 allowed_operations=grants)
        other = register_target("second", "docker", "local", privilege_level="rootless",
                                allowed_operations=grants)
        def pending(target_id, key, character):
            return prepare_operation(target_id, "docker.container.remove",
                                     {"container_id": character * 64}, key).id

        cancelled = [pending(target.id, "cancel-one", "a"),
                     pending(target.id, "cancel-two", "b")]
        untouched = pending(other.id, "other-one", "c")
        confirmed = prepare_operation(target.id, "docker.inventory", {}, "read-one").id
        with sqlite3.connect(self.state / "state.sqlite3") as connection:
            def snapshot():
                return (
                    connection.execute("SELECT id, status, updated_at FROM infrastructure_plans ORDER BY id").fetchall(),
                    connection.execute("SELECT * FROM infrastructure_events ORDER BY sequence").fetchall(),
                )
            before = snapshot()
            connection.execute("BEGIN IMMEDIATE")
            _cancel_pending_plans(connection, target.id, "test-time", "test-reason")
            connection.rollback()
            self.assertEqual(snapshot(), before)

        set_target_enabled(target.id, False)
        set_target_enabled(target.id, False)
        with sqlite3.connect(self.state / "state.sqlite3") as connection:
            plans = dict(connection.execute("SELECT id, status FROM infrastructure_plans"))
            self.assertEqual(plans, {cancelled[0]: "cancelled", cancelled[1]: "cancelled",
                                     untouched: "planned", confirmed: "confirmed"})
            events = connection.execute(
                """SELECT e.plan_id, e.run_id, e.actor, e.channel, e.details_json,
                          e.recorded_at = p.updated_at
                   FROM infrastructure_events e JOIN infrastructure_plans p ON p.id = e.plan_id
                   WHERE e.event_type = 'cancelled' ORDER BY e.plan_id"""
            ).fetchall()
            self.assertEqual(events, [
                (plan_id, None, "local-operator", "cli", '{"reason":"target_disabled"}', 1)
                for plan_id in sorted(cancelled)
            ])

    def test_rootful_docker_mutations_need_separate_privilege_acceptance(self):
        target = register_target("rootful", "docker", "local", privilege_level="host-admin-equivalent")
        with self.assertRaisesRegex(InfrastructureTargetError, "privilege acceptance"):
            set_target_permissions(target.id, ["docker.container.stop"])
        read_only = set_target_permissions(target.id, ["docker.inventory"])
        self.assertFalse(read_only.rootful_accepted)
        accepted = set_target_permissions(
            target.id, ["docker.inventory", "docker.container.stop"], rootful_accepted=True
        )
        self.assertTrue(accepted.rootful_accepted)
        self.assertEqual(accepted.allowed_operations, ("docker.container.stop", "docker.inventory"))


if __name__ == "__main__":
    unittest.main()
