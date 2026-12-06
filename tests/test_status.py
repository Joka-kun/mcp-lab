from __future__ import annotations

import unittest

from mcp_lab.status import _developer_profile_status


def component(*, installed: bool, qualification: str) -> dict[str, object]:
    return {"installed": installed, "qualification": qualification}


class DeveloperProfileStatusTests(unittest.TestCase):
    def test_profile_is_pending_without_component_evidence(self):
        self.assertEqual(
            _developer_profile_status([
                component(installed=False, qualification="pending"),
                component(installed=False, qualification="pending"),
            ]),
            "pending",
        )

    def test_partial_component_evidence_does_not_claim_profile_readiness(self):
        self.assertEqual(
            _developer_profile_status([
                component(installed=False, qualification="partial"),
                component(installed=False, qualification="pending"),
            ]),
            "partial",
        )

    def test_unqualified_install_is_partial(self):
        self.assertEqual(
            _developer_profile_status([
                component(installed=True, qualification="pending"),
            ]),
            "partial",
        )

    def test_profile_is_qualified_only_when_every_component_is_installed_and_qualified(self):
        self.assertEqual(
            _developer_profile_status([
                component(installed=True, qualification="qualified"),
                component(installed=True, qualification="qualified"),
            ]),
            "qualified",
        )

    def test_uninstalled_qualified_component_does_not_qualify_profile(self):
        self.assertEqual(
            _developer_profile_status([
                component(installed=False, qualification="qualified"),
            ]),
            "partial",
        )


if __name__ == "__main__":
    unittest.main()
