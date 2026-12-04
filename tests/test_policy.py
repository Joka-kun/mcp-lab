import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages/auth/src"))

from mcp_lab_auth import Decision, PermissionPolicy, Principal


class PermissionPolicyTests(unittest.TestCase):
    def test_default_is_deny(self):
        principal = Principal(subject="agent:readonly")
        result = PermissionPolicy.authorize(principal, "host:health:read")
        self.assertIs(result.decision, Decision.DENY)
        self.assertEqual(result.reason, "missing_explicit_grant")

    def test_exact_grant_allows(self):
        principal = Principal(subject="agent:readonly", grants=frozenset({"host:health:read"}))
        result = PermissionPolicy.authorize(principal, "host:health:read")
        self.assertTrue(result.allowed)
        self.assertEqual(result.reason, "exact_grant")

    def test_prefix_grant_does_not_allow_child_permission(self):
        principal = Principal(subject="agent:readonly", grants=frozenset({"host:health"}))
        result = PermissionPolicy.authorize(principal, "host:health:read")
        self.assertFalse(result.allowed)

    def test_wildcard_grant_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "wildcard"):
            Principal(subject="agent:admin", grants=frozenset({"*"}))

    def test_invalid_permission_is_denied(self):
        principal = Principal(subject="agent:readonly", grants=frozenset({"host:health:read"}))
        result = PermissionPolicy.authorize(principal, "*")
        self.assertFalse(result.allowed)
        self.assertEqual(result.reason, "invalid_permission")


if __name__ == "__main__":
    unittest.main()
