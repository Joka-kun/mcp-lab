from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab.state import private_state_dir
from tests import HermeticStateMixin


class HermeticStateTests(unittest.TestCase):
    def test_cleanup_removes_registry_and_sibling_lock(self):
        class Fixture(HermeticStateMixin, unittest.TestCase):
            def runTest(self):
                state = private_state_dir()
                self.assertTrue(state.is_dir())
                self.assertTrue(state.with_name(state.name + ".maintenance.lock").is_file())

        original_state = os.environ.get("MCP_LAB_STATE_DIR")
        with tempfile.TemporaryDirectory() as parent, patch.object(tempfile, "tempdir", parent):
            result = Fixture().run()
            self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
            self.assertEqual(os.environ.get("MCP_LAB_STATE_DIR"), original_state)
            self.assertEqual(list(Path(parent).iterdir()), [])
