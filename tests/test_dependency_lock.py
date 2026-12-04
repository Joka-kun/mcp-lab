from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r"^([A-Za-z0-9_.-]+)==([A-Za-z0-9_.+!-]+)$")


class RuntimeDependencyLockTests(unittest.TestCase):
    def test_application_input_is_exactly_29_reviewed_pins(self) -> None:
        path = ROOT / "runtime" / "requirements.in"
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
        ):
            self.assertIn(token, content)

        stack = json.loads((ROOT / "versions" / "stack.lock.json").read_text(encoding="utf-8"))
        component = next(item for item in stack["components"] if item["id"] == "uv-lock-generator")
        self.assertEqual(component["versions"]["candidate"], "0.13.13")
        self.assertEqual(component["artifact"]["sha256_by_arch"]["linux/amd64"],
                         "f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9")
        self.assertEqual(component["artifact"]["sha256_by_arch"]["linux/arm64"],
                         "0fde2c32458c8679c6abfd391a99a3c313527d777859ac2331aa9882bff0aa9e")


if __name__ == "__main__":
    unittest.main()
