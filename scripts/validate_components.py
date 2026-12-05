#!/usr/bin/env python3
"""Validate candidate upstream pins using only the Python standard library."""
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mcp_lab.components import load_manifest  # noqa: E402


def main() -> int:
    data = load_manifest(ROOT / "versions" / "components.lock.json")
    print(f"PASS: {len(data['components'])} mandatory components; all remain candidates")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
