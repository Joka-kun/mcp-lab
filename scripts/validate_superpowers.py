#!/usr/bin/env python3
"""Verify the Superpowers marketplace pin and, optionally, a fetched upstream checkout."""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "src"))

from mcp_lab.components import load_manifest  # noqa: E402
from mcp_lab.superpowers import validate_checkout, validate_marketplace  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream-root", type=Path)
    args = parser.parse_args()

    manifest = load_manifest(ROOT / "versions" / "components.lock.json")
    component = next(item for item in manifest["components"] if item["id"] == "superpowers")
    marketplace = validate_marketplace(ROOT, component)
    result = {"marketplace": marketplace}

    if args.upstream_root is not None:
        checkout = args.upstream_root.expanduser().resolve()
        completed = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=10,
        )
        if completed.returncode:
            raise SystemExit(f"cannot resolve upstream Git HEAD: {completed.stderr.strip()}")
        result["upstream"] = validate_checkout(checkout, component, completed.stdout.strip())

    print(json.dumps({"status": "verified", **result}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
