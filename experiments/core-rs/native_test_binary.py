"""Locate the exact compiled test-only Rust Core artifact."""

import json
import subprocess
from pathlib import Path


HERE = Path(__file__).resolve().parent


def native_test_binary():
    """Find the exact test binary without adding an experimental runtime command."""
    build = subprocess.run(
        ["cargo", "test", "--release", "--locked", "--offline", "--no-run", "--message-format=json"],
        cwd=HERE, capture_output=True, text=True, timeout=100,
    )
    if build.returncode:
        raise AssertionError(build.stderr or build.stdout)
    artifacts = [json.loads(line) for line in build.stdout.splitlines()]
    targets = [
        item["executable"] for item in artifacts if item.get("reason") == "compiler-artifact"
        and item.get("executable") and item["target"]["name"] == "mcp-lab-core-spike"
        and item["profile"]["test"]
    ]
    if len(targets) != 1:
        raise AssertionError("expected one test-only Rust binary")
    return targets[0]
