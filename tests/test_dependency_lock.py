from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r"^([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+!-]+)$")


def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


class RuntimeDependencyLockTests(unittest.TestCase):
    def _requirements(self) -> dict[str, str]:
        path = ROOT / "lock-input" / "requirements.in"
        parsed: dict[str, str] = {}
        for raw in path.read_text(encoding="utf-8").splitlines():
            entry = raw.strip()
            if not entry or entry.startswith("#"):
                continue
            match = PIN.fullmatch(entry)
            self.assertIsNotNone(match, entry)
            name, version = match.groups()
            normalized = _normalized(name)
            self.assertNotIn(normalized, parsed, entry)
            parsed[normalized] = version
        return parsed

    def test_application_input_contains_only_direct_core_dependencies(self) -> None:
        self.assertEqual(self._requirements(), {"mcp": "2.3.0"})

    def test_committed_universal_hash_lock_is_complete_and_matches_direct_pins(self) -> None:
        lock = (ROOT / "runtime" / "requirements.lock").read_text(encoding="utf-8")
        blocks = [
            block for block in re.split(r"(?m)(?=^[A-Za-z0-9_.-]+==)", lock)
            if re.match(r"^[A-Za-z0-9_.-]+==", block)
        ]
        packages: dict[str, tuple[str, str | None]] = {}
        for block in blocks:
            first = block.splitlines()[0].strip().rstrip(chr(92)).strip()
            match = re.fullmatch(
                r"([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+!-]+)(?:\s*;\s*(.+))?",
                first,
            )
            self.assertIsNotNone(match, first)
            name, version, marker = match.groups()
            normalized = _normalized(name)
            self.assertNotIn(normalized, packages)
            hashes = re.findall(r"(?m)^\s*--hash=sha256:[0-9a-f]{64}\s*\\?$", block)
            self.assertGreaterEqual(len(hashes), 1, name)
            packages[normalized] = (version, marker)

        direct = self._requirements()
        self.assertIn("mcp", packages)
        self.assertEqual(packages["mcp"][0], direct["mcp"])
        self.assertNotIn("pip", packages)
        self.assertGreaterEqual(len(packages), len(direct))

    def test_ci_rebuilds_and_compares_the_committed_lock(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn('cmp runtime/requirements.lock "$RUNNER_TEMP/runtime-requirements.lock"', workflow)
        self.assertIn("--expected-count 2 --timeout 20", workflow)

    def test_generator_pins_verified_uv_and_universal_wheel_only_resolution(self) -> None:
        script = ROOT / "scripts" / "compile_runtime_lock.sh"
        content = script.read_text(encoding="utf-8")
        self.assertTrue(script.stat().st_mode & 0o111)
        for token in (
            "0.13.13",
            "f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9",
            "0fde2c32458c8679c6abfd391a99a3c313527d777859ac2331aa9882bff0aa9e",
            "--universal",
            "--generate-hashes",
            "--no-build",
            "--python-version 3.12.16",
            "--default-index https://pypi.org/simple",
            'python3 "$ROOT/scripts/fetch_pinned_artifact.py"',
            "--archive-format tar.gz",
            "--member uv",
            '--output "$UV_BIN"',
            '--sha256 "$UV_SHA256"',
        ):
            self.assertIn(token, content)
        for redundant_host_tool in ("curl ", "tar -x", "sha256sum"):
            self.assertNotIn(redundant_host_tool, content)

        stack = json.loads((ROOT / "versions" / "stack.lock.json").read_text(encoding="utf-8"))
        component = next(item for item in stack["components"] if item["id"] == "uv-lock-generator")
        self.assertEqual(component["versions"]["candidate"], "0.13.13")
        self.assertEqual(
            component["artifact"]["sha256_by_arch"]["linux/amd64"],
            "f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9",
        )
        self.assertEqual(
            component["artifact"]["sha256_by_arch"]["linux/arm64"],
            "0fde2c32458c8679c6abfd391a99a3c313527d777859ac2331aa9882bff0aa9e",
        )


if __name__ == "__main__":
    unittest.main()
