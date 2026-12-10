from __future__ import annotations

import hashlib
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from mcp_lab import delivery


class DeliveryPreviewTests(unittest.TestCase):
    def test_preview_uses_the_bounded_patch_reader_and_reports_exact_tree(self):
        run_id = "a" * 32
        tree = "b" * 40
        run = {
            "status": "verified",
            "workspace_id": "workspace-1",
            "base_commit": "c" * 40,
            "attempts": [{"verified_tree": tree}],
            "review": {
                "decision": "approved",
                "verified_tree": tree,
                "summary": "Independent review approved the candidate.",
            },
        }
        directory = Path("/tmp/mcp-lab-delivery-test")

        @contextmanager
        def locked(_run_id):
            yield directory, run

        @contextmanager
        def scratch(_directory):
            with tempfile.TemporaryDirectory() as temporary:
                yield Path(temporary)

        git_results = iter((
            "M\0value.txt\0",
            "value.txt | 2 + -\n",
            "+after\n",
        ))
        with (
            patch("mcp_lab.delivery._locked_run", locked),
            patch("mcp_lab.delivery._workflow_scratch", scratch),
            patch(
                "mcp_lab.delivery._snapshot",
                return_value=(Path("/tmp/checkout"), Path("/tmp/home"), Path("/tmp/candidate.patch"), tree),
            ),
            patch("mcp_lab.delivery._git", side_effect=lambda *args, **kwargs: next(git_results)),
            patch("mcp_lab.delivery._read_patch", return_value=b"bounded patch bytes") as read_patch,
        ):
            result = delivery.preview_run(run_id)

        read_patch.assert_called_once_with(Path("/tmp/candidate.patch"))
        self.assertEqual(result["verified_tree"], tree)
        self.assertEqual(result["patch_sha256"], hashlib.sha256(b"bounded patch bytes").hexdigest())
        self.assertEqual(result["files"], [{"status": "M", "path": "value.txt"}])
        self.assertEqual(result["diff_preview"], "+after\n")
        self.assertFalse(result["publication_started"])


if __name__ == "__main__":
    unittest.main()
