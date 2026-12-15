#!/usr/bin/env python3
"""Extract the changelog section for a release tag after checking package versions."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parents[1]
TAG = re.compile(r"v(\d+\.\d+\.\d+)\Z")


def release_notes(tag: str, root: Path = ROOT) -> str:
    match = TAG.fullmatch(tag)
    if not match:
        raise ValueError("release tag must have the form vMAJOR.MINOR.PATCH")
    version = match.group(1)
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    if project["project"]["version"] != version:
        raise ValueError("release tag does not match the package version")
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    heading = re.compile(r"^## \[" + re.escape(version) + r"\](?:\s|$)", re.MULTILINE)
    found = list(heading.finditer(changelog))
    if len(found) != 1:
        raise ValueError("expected exactly one matching changelog section")
    section = changelog[found[0].start():]
    next_heading = re.search(r"^## \[", section[1:], re.MULTILINE)
    if next_heading:
        section = section[:next_heading.start() + 1]
    if not section.partition("\n")[2].strip():
        raise ValueError("release changelog section is empty")
    return section.strip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    args = parser.parse_args()
    try:
        print(release_notes(args.tag), end="")
    except (ValueError, KeyError, OSError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
