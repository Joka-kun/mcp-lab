"""Operator-only worker image configuration; exact membership stays enforced."""
from __future__ import annotations

import json
import os
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from mcp_lab.broker import BrokerError, _validate_image, configured_worker_images
from mcp_lab.cli import main


class WorkerImageAllowlistTests(unittest.TestCase):
    def test_existing_flags_and_empty_environment_remain_compatible(self):
        for raw in ("", "[]"):
            self.assertEqual(configured_worker_images(["mcp-lab:local"], raw), ("mcp-lab:local",))
        self.assertEqual(configured_worker_images([]), ())
        with self.assertRaises(BrokerError):
            _validate_image("mcp-lab:local", configured_worker_images([]))

    def test_multiple_exact_images_and_deduplication(self):
        digest = "worker/rust@sha256:" + "a" * 64
        images = configured_worker_images(
            ["mcp-lab:local"], json.dumps([digest, "worker/node:22", "mcp-lab:local", digest]),
        )
        self.assertEqual(images, ("mcp-lab:local", digest, "worker/node:22"))
        for image in images:
            self.assertEqual(_validate_image(image, images), image)
        with self.assertRaisesRegex(BrokerError, "not allowlisted"):
            _validate_image("worker/node:23", images)

    def test_bad_configuration_fails_closed(self):
        for raw in ("{", "null", "{}", '"worker:1"', "[true]", "[1]", "[{}]",
                    '["*"]', '["--privileged"]', '["worker:1;cmd"]',
                    '["worker:1 extra"]', json.dumps(["worker:1"] * 129), " " * 32769):
            with self.subTest(raw=raw[:80]), self.assertRaises(ValueError):
                configured_worker_images(["mcp-lab:local"], raw)
        with self.assertRaises(ValueError):
            configured_worker_images(["*"], "[]")

    def test_cli_wires_operator_config_before_starting_service(self):
        argv = ["broker", "run", "--socket", "/tmp/broker.sock",
                "--execution-root", "/tmp", "--data-dir", "/tmp/broker-data",
                "--image", "mcp-lab:local"]
        with patch.dict(os.environ, {"MCP_LAB_WORKER_IMAGES_JSON": '["worker:1"]'}), \
                patch("mcp_lab.broker.BrokerService", side_effect=ValueError("test stop")) as service, \
                redirect_stderr(StringIO()):
            self.assertEqual(main(argv), 1)
        self.assertEqual(service.call_args.args[0].image_allowlist, ("mcp-lab:local", "worker:1"))
        with patch.dict(os.environ, {"MCP_LAB_WORKER_IMAGES_JSON": '["*"]'}), \
                patch("mcp_lab.broker.BrokerService") as service, redirect_stderr(StringIO()):
            self.assertEqual(main(argv), 1)
        service.assert_not_called()

    def test_compose_only_passes_additional_images_to_broker(self):
        root = Path(__file__).resolve().parents[1]
        base = (root / "compose.yaml").read_text()
        core, broker = base.split("\n  broker:", 1)
        self.assertNotIn("MCP_LAB_WORKER_IMAGES_JSON", core)
        self.assertIn("MCP_LAB_WORKER_IMAGES_JSON: ${MCP_LAB_WORKER_IMAGES_JSON:-}", broker)
        self.assertIn("--image", broker)
        # Compose merges environment mappings; the machine override need not duplicate it.
        self.assertIn("MCP_LAB_WORKER_IMAGES_JSON=", (root / ".env.example").read_text())


if __name__ == "__main__":
    unittest.main()
