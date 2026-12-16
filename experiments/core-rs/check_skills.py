"""Exercise the pinned asset catalog without workspace state, network, or writes."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from catalog_parity import PROFILES
from check import HERE, ROOT, benchmark, call_params, inventory, server, successful_read
from reference import configure_package_fixture

COMPONENTS = json.loads((ROOT / "versions/components.lock.json").read_text())["components"]
PINS = next(c for c in COMPONENTS if c["id"] == "superpowers")
NAME = "developer_skills_list"
READ = "developer_skill_read"
CORE = [sys.executable, HERE / "check_skills.py", "--core-fixture"]
CORE_READ_ONLY = [*CORE, *PROFILES["read_only"]]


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
            with server("core", env, CORE_READ_ONLY) as (session, _):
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

    def test_exact_published_reads_for_every_profile(self):
        with skill_fixture() as env:
            before = snapshot(env)
            for profile, flags in PROFILES.items():
                with self.subTest(profile=profile):
                    with server("core", env, [*CORE, *flags]) as (session, _):
                        expected = {}
                        for pin in PINS["skills"]:
                            skill_id = pin["id"]
                            result = successful_read(session, READ, {"skill_id": skill_id})
                            data = (Path(env["MCP_LAB_SPIKE_DIR"]) / pin["path"]).read_bytes()
                            self.assertEqual(result["structuredContent"], {
                                "id": skill_id, "version": PINS["version"], "commit": PINS["commit"],
                                "blob_sha": pin["blob_sha"], "size_bytes": len(data),
                                "content": data.decode("utf-8"), "executable": False,
                            })
                            expected[skill_id] = result
                    with server("rust", env) as (session, _):
                        for skill_id, result in expected.items():
                            with self.subTest(skill_id=skill_id):
                                self.assertEqual(successful_read(session, READ, {"skill_id": skill_id}), result)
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
                requests = [call_params(NAME), call_params(READ, {"skill_id": PINS["skills"][0]["id"]})]
                with server("core", env, CORE_READ_ONLY, stderr=subprocess.DEVNULL) as (session, _):
                    expected = [session.request("tools/call", params) for params in requests]
                    for error in expected:
                        self.assertTrue(error["isError"])
                        self.assertNotIn("structuredContent", error)
                with server("rust", env) as (session, _):
                    self.assertEqual([session.request("tools/call", params) for params in requests], expected)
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
                    requests = (call_params(NAME), call_params(READ, {"skill_id": PINS["skills"][-1]["id"]}))
                    for params in requests:
                        error = session.request("tools/call", params)
                        self.assertTrue(error["isError"])
                        self.assertNotIn("structuredContent", error)
                        self.assertNotIn(env["HOME"], json.dumps(error))
                self.assertEqual(snapshot(env), before)

    def test_read_refuses_invalid_arguments_and_unlisted_ids(self):
        domain_errors = [{"skill_id": item} for item in ("unlisted", "../brainstorming", "")]
        malformed = [{}, {"skill_id": None}, {"skill_id": 123}, {"skill_id": ["brainstorming"]}]
        with skill_fixture() as env:
            before = snapshot(env)
            skill_id = PINS["skills"][0]["id"]
            valid = {"skill_id": skill_id}
            with server("core", env, CORE_READ_ONLY, stderr=subprocess.DEVNULL) as (session, _):
                expected = [session.request("tools/call", call_params(READ, args)) for args in domain_errors]
                for error in expected:
                    self.assertTrue(error["isError"])
                    self.assertNotIn("structuredContent", error)
                # The Python SDK ignores extra properties; Rust deliberately does not.
                self.assertEqual(successful_read(session, READ, valid),
                                 successful_read(session, READ, {**valid, "path": "outside"}))
                for args in malformed:
                    error = session.request("tools/call", call_params(READ, args))
                    self.assertTrue(error["isError"])
                    self.assertNotIn("structuredContent", error)
            with server("rust", env) as (session, _):
                self.assertEqual([session.request("tools/call", call_params(READ, args))
                                  for args in domain_errors], expected)
                for args in malformed:
                    error = session.request("tools/call", call_params(READ, args))
                    self.assertEqual(error, {"isError": True, "content": [{
                        "type": "text", "text": "developer_skill_read requires a string skill_id",
                    }]})
                requests = (call_params(NAME, {"path": "outside"}),
                            call_params(READ, {"path": "outside"}),
                            call_params(READ, {**valid, "path": "outside"}))
                for params in requests:
                    self.assertEqual(session.rpc("tools/call", params)["error"]["code"], -32602)
            self.assertEqual(snapshot(env), before)

    def test_selected_file_is_reverified_without_opening_other_pins(self):
        with skill_fixture() as env, server("rust", env) as (session, _):
            first, second = PINS["skills"][:2]
            target = Path(env["MCP_LAB_SPIKE_DIR"]) / first["path"]
            good = successful_read(session, READ, {"skill_id": second["id"]})
            successful_read(session, READ, {"skill_id": first["id"]})
            target.write_bytes(target.read_bytes() + b"\nchanged\n")
            before = snapshot(env)
            error = session.request("tools/call", call_params(READ, {"skill_id": first["id"]}))
            self.assertEqual(error, {"isError": True, "content": [{
                "type": "text", "text": "Error executing tool developer_skill_read",
            }]})
            self.assertTrue(session.request("tools/call", call_params(NAME))["isError"])
            self.assertEqual(successful_read(session, READ, {"skill_id": second["id"]}), good)
            self.assertEqual(snapshot(env), before)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--core-fixture"] and tuple(sys.argv[2:]) in PROFILES.values():
        from mcp_lab.server import create_server

        configure_package_fixture()
        create_server(read_only="--read-only" in sys.argv[2:],
                      project_management="--project-management" in sys.argv[2:]).run(transport="stdio")
    elif sys.argv[1:] == ["--bench"]:
        benchmark(name=NAME, make_fixture=skill_fixture, core_command=CORE_READ_ONLY)
    else:
        unittest.main()
