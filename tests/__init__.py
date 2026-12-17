"""MCP Lab test package for recursive unittest discovery."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from unittest.mock import patch


class HermeticStateMixin:
    """Isolate MCP Lab state from the ambient checkout for every test.

    Without this, ``mcp_lab.state.default_state_dir()`` falls through to
    ``<checkout>/.state/registry`` whenever ``MCP_LAB_STATE_DIR`` is unset and
    the process cwd is the checkout. That directory is operator state: its mode
    depends on the machine (Docker-created 0750, broker 2710, …), so tests that
    never touch the registry still fail on hosts where it is not owner-only.
    Each test therefore gets a fresh 0700 state directory; per-test
    ``patch.dict`` overrides still win.
    """

    def setUp(self) -> None:
        super().setUp()
        temporary = tempfile.TemporaryDirectory(prefix="mcp-lab-hermetic-state-")
        self.addCleanup(temporary.cleanup)
        # The maintenance lock is a sibling of the registry; clean up both.
        sandbox = Path(temporary.name)
        sandbox.chmod(0o700)
        state = sandbox / "registry"
        state.mkdir(mode=0o700)
        state.chmod(0o700)
        patcher = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
