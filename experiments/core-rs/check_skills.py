"""Exercise the pinned asset catalog without workspace state, network, or writes."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from check import HERE, ROOT, benchmark, call_params, inventory, server, successful_read
from reference import configure_package_fixture

COMPONENTS = json.loads((ROOT / "versions/components.lock.json").read_text())["components"]
PINS = next(c for c in COMPONENTS if c["id"] == "superpowers")
NAME = "developer_skills_list"
CORE = [sys.executable, HERE / "check_skills.py", "--core-fixture"]


@contextmanager
def skill_fixture(populated=True):
    with tempfile.TemporaryDirectory(prefix="core-spike-skills-") as tmp:
        base = Path(tmp).resolve()
        fixture = base / "assets"
        fixture.mkdir(mode=0o700)
        if populated:
            for pin in PINS["skills"]:
                src = ROOT / "src/mcp_lab" / pin["path"]
                dst = fixture / pin["path"]
                dst.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                dst.write_bytes(src.read_bytes())
            ignored = fixture / "_vendor/superpowers/skills/unlisted/SKILL.md"
            ignored.parent.mkdir()
            ignored.write_text("unlisted fixture, must not be used")
        yield {
            "HOME": str(base),
            "PATH": os.defpath,
            "MCP_LAB_SPIKE_DIR": str(fixture),
            "MCP_LAB_STATE_DIR": str(base / "must-stay-missing"),
            "MCP_LAB_ROOT": str(ROOT),
        }


def snapshot(env):
    return inventory(env, key="HOME")


class SkillContract(unittest.TestCase):
    def test_exact_published_catalog_without_database(self):
        with skill_fixture() as env:
            before = snapshot(env)
            with server("core", env, CORE) as (session, _):
                expected = successful_read(session, NAME)
            payload = expected["structuredContent"]
            self.assertEqual(payload["version"], PINS["version"])
            self.assertEqual(payload["commit"], PINS["commit"])
            self.assertEqual([row["id"] for row in payload["skills"]], [p["id"] for p in PINS["skills"]])
            for row, pin in zip(payload["skills"], PINS["skills"]):
                self.assertEqual(set(row), {"id", "version", "commit", "blob_sha", "size_bytes", "summary"})
                self.assertEqual(row["blob_sha"], pin["blob_sha"])
                self.assertGreater(row["size_bytes"], 0)
                self.assertLessEqual(len(row["summary"]), 160)
            for kind in ("python", "rust"):
                with server(kind, env) as (session, _):
                    self.assertEqual(successful_read(session, NAME), expected)
                    self.assertEqual(successful_read(session, NAME), expected)
            self.assertEqual(snapshot(env), before)
            self.assertFalse(Path(env["MCP_LAB_STATE_DIR"]).exists())

    def test_empty_and_tampered_match_python_refusal(self):
        for populated in (False, True):
            with self.subTest(populated=populated), skill_fixture(populated) as env:
                if populated:
                    path = Path(env["MCP_LAB_SPIKE_DIR"]) / PINS["skills"][0]["path"]
                    data = bytearray(path.read_bytes())
                    data[-1] ^= 1
                    path.write_bytes(data)
                before = snapshot(env)
                with server("core", env, CORE, stderr=subprocess.DEVNULL) as (session, _):
                    expected = session.rpc("tools/call", call_params(NAME))["result"]
                    self.assertTrue(expected["isError"])
                    self.assertNotIn("structuredContent", expected)
                with server("rust", env) as (session, _):
                    self.assertEqual(session.rpc("tools/call", call_params(NAME))["result"], expected)
                self.assertEqual(snapshot(env), before)

    def test_unsafe_assets_fail_closed_without_partial_output(self):
        for case in ("missing", "symlink_file", "symlink_directory", "hardlink",
                     "fifo", "oversize", "symlink_fixture", "public_fixture"):
            with self.subTest(case=case), skill_fixture() as env:
                root = Path(env["MCP_LAB_SPIKE_DIR"])
                path = root / PINS["skills"][-1]["path"]
                outside = Path(env["HOME"]) / "outside"
                if case == "symlink_directory":
                    path.parent.rename(outside)
                    path.parent.symlink_to(outside, target_is_directory=True)
                elif case == "symlink_file":
                    path.rename(outside)
                    path.symlink_to(outside)
                elif case == "hardlink":
                    outside.hardlink_to(path)
                elif case == "oversize":
                    path.write_bytes(b"x" * (64 * 1024 + 1))
                elif case == "symlink_fixture":
                    root.rename(outside)
                    root.symlink_to(outside, target_is_directory=True)
                elif case == "public_fixture":
                    root.chmod(0o755)
                else:
                    path.unlink()
                    if case == "fifo":
                        os.mkfifo(path)
                before = snapshot(env)
                with server("rust", env) as (session, _):
                    error = session.rpc("tools/call", call_params(NAME))["result"]
                    self.assertTrue(error["isError"])
                    self.assertNotIn("structuredContent", error)
                    self.assertNotIn(env["HOME"], json.dumps(error))
                self.assertEqual(snapshot(env), before)

    def test_tool_cannot_choose_paths_or_read_skill_bodies(self):
        with skill_fixture() as env, server("rust", env) as (session, _):
            requests = [
                {"name": NAME, "arguments": {"path": "outside"}},
                {"name": "developer_skill_read", "arguments": {"skill_id": PINS["skills"][0]["id"]}},
            ]
            for request in requests:
                self.assertIn("error", session.rpc("tools/call", request))


if __name__ == "__main__":
    if sys.argv[1:] == ["--core-fixture"]:
        from mcp_lab.server import create_server

        configure_package_fixture()
        create_server(read_only=True).run(transport="stdio")
    elif sys.argv[1:] == ["--bench"]:
        benchmark(name=NAME, make_fixture=skill_fixture, core_command=CORE)
    else:
        unittest.main()
