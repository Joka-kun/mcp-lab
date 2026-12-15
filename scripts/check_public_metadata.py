#!/usr/bin/env python3
"""Check public documentation and configuration for common private metadata."""
from __future__ import annotations

from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
RULES = {
    "user home path": re.compile(r"/(?:home|Users)/[A-Za-z0-9._-]+(?:/|\b)"),
    "private mount path": re.compile(r"/(?:olympus|run/media|Volumes)/[^\s`'\"/]+"),
    "private IPv4 address": re.compile(r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"),
    "personal email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
}
EXAMPLE_DOMAINS = ("example.com", "example.org", "example.net", "example.test",
                   "example.invalid", "users.noreply.github.com")


def findings(text: str) -> list[tuple[int, str]]:
    result = []
    for number, line in enumerate(text.splitlines(), 1):
        for label, pattern in RULES.items():
            for match in pattern.finditer(line):
                if label == "personal email":
                    domain = match.group().rsplit("@", 1)[1].lower()
                    if domain in EXAMPLE_DOMAINS or domain.endswith((".service", ".socket", ".timer")):
                        continue
                result.append((number, label))
                break
    return result


def main() -> int:
    paths = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT
    ).decode().split("\0")
    count = 0
    for name in sorted(set(paths)):
        if not name or not (name.endswith(".md") or name.startswith(".beads/")
                            or name in {"versions/components.lock.json", ".env.example"}):
            continue
        path = ROOT / name
        if not path.is_file() or path.is_symlink():
            continue
        for line, label in findings(path.read_text(encoding="utf-8")):
            print(f"{name}:{line}: {label}")
            count += 1
    print(f"Public metadata findings: {count}")
    return int(count > 0)


if __name__ == "__main__":
    raise SystemExit(main())
