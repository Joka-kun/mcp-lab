from __future__ import annotations

import hashlib
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r"^([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+!-]+)$")


class RuntimeDependencyLockTests(unittest.TestCase):
    def test_application_input_is_exactly_29_reviewed_pins(self) -> None:
        path = ROOT / "lock-input" / "requirements.in"
        entries = [
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        parsed = {}
        for entry in entries:
            match = PIN.fullmatch(entry)
            self.assertIsNotNone(match, entry)
            name, version = match.groups()
            normalized = re.sub(r"[-_.]+", "-", name).lower()
            self.assertNotIn(normalized, parsed, entry)
            parsed[normalized] = version

        self.assertEqual(len(parsed), 29)
        self.assertNotIn("pip", parsed)
        self.assertEqual(parsed["mcp"], "1.30.0")
        self.assertEqual(parsed["cryptography"], "50.0.2")
        self.assertEqual(parsed["pydantic-core"], "2.50.4")
        self.assertEqual(parsed["uvicorn"], "0.54.0")

    def test_committed_universal_hash_lock_is_exact_and_complete(self) -> None:
        path = ROOT / "runtime" / "requirements.lock"
        raw = path.read_bytes()
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(),
            "6d560355f7599322d8417e713e334ee261af33bef86a13191f49c2ab47610cfa",
        )
        lock = raw.decode("utf-8")
        blocks = [
            block for block in re.split(r"(?m)(?=^[A-Za-z0-9_.-]+==)", lock)
            if re.match(r"^[A-Za-z0-9_.-]+==", block)
        ]
        packages = {}
        for block in blocks:
            first = block.splitlines()[0].strip().rstrip(chr(92)).strip()
            match = re.fullmatch(r"([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+!-]+)(?:\s*;\s*(.+))?", first)
            self.assertIsNotNone(match, first)
            name, version, marker = match.groups()
            normalized = re.sub(r"[-_.]+", "-", name).lower()
            self.assertNotIn(normalized, packages)
            hashes = re.findall(r"(?m)^\s*--hash=sha256:[0-9a-f]{64}\s*\\?$", block)
            self.assertGreaterEqual(len(hashes), 1, name)
            packages[normalized] = (version, marker)

        self.assertEqual(len(packages), 30)
        self.assertNotIn("pip", packages)
        self.assertEqual(packages["pywin32"], ("312", "sys_platform == 'win32'"))
        input_path = ROOT / "lock-input" / "requirements.in"
        for entry in input_path.read_text(encoding="utf-8").splitlines():
            value = entry.strip()
            if not value or value.startswith("#"):
                continue
            match = PIN.fullmatch(value)
            self.assertIsNotNone(match, value)
            name, version = match.groups()
            normalized = re.sub(r"[-_.]+", "-", name).lower()
            self.assertEqual(packages[normalized][0], version)

    def test_ci_rebuilds_and_compares_the_committed_lock(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn('cmp runtime/requirements.lock "$RUNNER_TEMP/runtime-requirements.lock"', workflow)

    def test_generator_pins_verified_uv_and_universal_wheel_only_resolution(self) -> None:
        script = ROOT / "scripts" / "compile_runtime_lock.sh"
        content = script.read_text(encoding="utf-8")
        self.assertTrue(script.stat().st_mode & 0o111)
        for token in (
            "0.13.13",
            "f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9",
            "0fde2c32458c8679c6abfd391a99a3c313527d777859ac2331aa9882bff0aa9e",
            "--universal",
            'case "$UV_VERSION" in',
            '"uv 0.13.13"*)',
            "--generate-hashes",
            "--no-build",
            "--python-version 3.12.16",
            "--no-annotate",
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
        self.assertEqual(component["artifact"]["sha256_by_arch"]["linux/amd64"],
                         "f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9")
        self.assertEqual(component["artifact"]["sha256_by_arch"]["linux/arm64"],
                         "0fde2c32458c8679c6abfd391a99a3c313527d777859ac2331aa9882bff0aa9e")


if __name__ == "__main__":
    unittest.main()
