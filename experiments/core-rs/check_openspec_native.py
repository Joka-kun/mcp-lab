"""Opt-in real OpenSpec 2.3.0 tests; no download or live state. Linux amd64 fixture only."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

from catalog_parity import PROFILES
from check import CORE, ROOT, SNAPSHOT, call_params, server, successful_read
from mcp_lab.state import register_workspace

LIST, SHOW, VALIDATE = "openspec_list", "openspec_show", "openspec_validate"
INSTRUCTIONS = "openspec_instructions"
INSTRUCTIONS_ERROR = {"isError": True, "content": [{"type": "text", "text": f"Error executing tool {INSTRUCTIONS}"}]}
UNKNOWN = {"isError": True, "content": [{"type": "text", "text": "Error executing tool openspec_show"}]}
VALIDATE_ERROR = {"isError": True, "content": [{"type": "text", "text": "Error executing tool openspec_validate"}]}
PLATFORM = "linux/amd64"
REQ = """### Requirement: Saved label

The synthetic registry SHALL return a saved label.

#### Scenario: An existing label

- **WHEN** a fixture ID is known
- **THEN** the saved label is shown.
"""


def stage_release(archive, destination):
    component = next(c for c in json.loads((ROOT / "versions/components.lock.json").read_text())["components"]
                     if c["id"] == "openspec")
    assert component["version"] == "2.3.0"
    pin = component["artifacts"][PLATFORM]
    with archive.open("rb") as stream:
        assert archive.stat().st_size == pin["size_bytes"]
        assert hashlib.file_digest(stream, "sha256").hexdigest() == pin["sha256"]
    with tarfile.open(archive, "r:gz") as tar:
        matches = [member for member in tar.getmembers() if member.name == "openspec" and member.isfile()]
        assert len(matches) == 1 and matches[0].size == 93_599_712
        with tar.extractfile(matches[0]) as stream, destination.open("xb") as file:
            shutil.copyfileobj(stream, file)
    destination.chmod(0o500)
    with destination.open("rb") as file:
        sha256 = hashlib.file_digest(file, "sha256").hexdigest()
    assert sha256 == "4293cebe178a24a21f9de88ec349fa695e33ec619fbb8f16a3dd0cee92ace5cf"
    return {"schema_version": 2, "component_id": "openspec", "version": "2.3.0", "platform": PLATFORM,
            "artifact_sha256": pin["sha256"], "binary_path": "bin/openspec",
            "binary_sha256": sha256, "binary_size_bytes": destination.stat().st_size}


def create_tree(home):
    specs = home / "openspec" / "specs"
    stable = specs / "registry"
    stable.mkdir(parents=True)
    (stable / "spec.md").write_text("# Registry\n\n## Purpose\n\nSynthetic labels.\n\n## Requirements\n\n" + REQ)
    for idx, name in enumerate(("alpha", "zulu")):
        change = home / "openspec" / "changes" / name
        delta = change / "specs" / "registry"
        delta.mkdir(parents=True)
        (change / ".openspec.yaml").write_text("schema: spec-driven\n")
        (change / "proposal.md").write_text(f"# {name}\n\n## Why\n\nSynthetic change.\n\n## What Changes\n\nMock data.\n")
        (change / "tasks.md").write_text("## 1. Check\n\n- [x] 1.1 Synthetic check\n- [ ] 1.2 Follow-up\n")
        (delta / "spec.md").write_text("## ADDED Requirements\n\n" + REQ)
        stamp = 1_700_000_000 + idx * 100
        for path in [*change.rglob("*"), change]:
            os.utime(path, (stamp, stamp))


@contextmanager
def native_fixture(binary, receipt):
    with tempfile.TemporaryDirectory(prefix="core-spike-native-", dir="/tmp") as tmp:
        base = Path(tmp).resolve()
        fixture = base / "fixture"
        fixture.mkdir(mode=0o700)
        names = ("local", "private", "uninitialized", "conflict", "outside")
        paths = {name: fixture / "registered" / name for name in names}
        paths["outside"] = base / "outside"
        with patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(fixture)}):
            ids = {}
            for name, path in paths.items():
                path.mkdir(parents=True)
                ids[name] = register_workspace(name, path).id
        for name in ("local", "conflict", "outside"):
            create_tree(paths[name])
        private = fixture / "specs"
        private.mkdir(mode=0o700)
        external = private / ids["private"]
        external.mkdir(mode=0o700)
        (external / ".git").mkdir()
        create_tree(external)
        with closing(sqlite3.connect(fixture / "state.sqlite3")) as db:
            db.executemany("INSERT INTO workspace_bindings(workspace_id, private_specs) VALUES (?, 1)",
                           [(ids["private"],), (ids["conflict"],)])
            db.commit()
        shutil.copy(fixture / "state.sqlite3", fixture / SNAPSHOT)
        incoming = fixture / "native" / "openspec"
        env = {"HOME": str(base), "PATH": os.defpath, "LC_ALL": "C.UTF-8",
               "MCP_LAB_STATE_DIR": str(fixture), "MCP_LAB_SPIKE_DIR": str(fixture)}
        if binary is not None:
            incoming.parent.mkdir(mode=0o700)
            shutil.copy2(binary, incoming)
            components = base / "bundle"
            package = components / "openspec" / "2.3.0" / "linux_amd64"
            (package / "bin").mkdir(parents=True)
            shutil.copy2(binary, package / "bin" / "openspec")
            (package / "install.json").write_text(json.dumps(receipt))
            env["MCP_LAB_BUNDLED_COMPONENTS_DIR"] = str(components)
        rust_env = {**env, "MCP_LAB_STATE_DIR": str(base / "must-stay-missing")}
        # Never pass the Python bundled component locator to Rust.
        rust_env.pop("MCP_LAB_BUNDLED_COMPONENTS_DIR", None)
        yield env, rust_env, fixture, ids, paths, external, incoming


def fixture_files(fixture):
    stat = {}
    paths = [fixture / SNAPSHOT, fixture / "native" / "openspec"]
    for folder in ("registered", "specs"):
        paths.extend((fixture / folder).rglob("*"))
    for path in paths:
        if path.exists() or path.is_symlink():
            st = path.lstat()
            stat[path.relative_to(fixture)] = (st.st_mode, st.st_size, st.st_mtime_ns, st.st_nlink)
    return stat


def grab(session, tool, args):
    return session.request("tools/call", call_params(tool, args))


class NativeOpenSpec(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        archive = os.environ.get("MCP_LAB_OPENSPEC_ARCHIVE")
        if not archive:
            raise RuntimeError("Set MCP_LAB_OPENSPEC_ARCHIVE to the official locked linux/amd64 archive")
        cls.work = tempfile.TemporaryDirectory(prefix="core-spike-pinned-openspec-", dir="/tmp")
        cls.addClassCleanup(cls.work.cleanup)
        cls.binary = Path(cls.work.name) / "openspec"
        cls.receipt = stage_release(Path(archive), cls.binary)
        probe_env = {"PATH": os.defpath, "HOME": cls.work.name, "CI": "true", "NO_COLOR": "1",
                     "OPENSPEC_NO_UPDATE_CHECK": "1", "DO_NOT_TRACK": "1"}
        probe = subprocess.run([cls.binary, "--version"], env=probe_env,
                               cwd=cls.work.name, capture_output=True, timeout=5, check=True)
        assert probe.stdout == b"2.3.0\n"

    def test_native_wire_parity_in_three_python_profiles(self):
        with native_fixture(self.binary, self.receipt) as (env, rust_env, fixture, ids, paths, external, _):
            requests = [
                (LIST, {"workspace_id": ids["local"]}),
                (LIST, {"workspace_id": ids["local"], "sort": "name"}),
                (LIST, {"workspace_id": ids["local"], "item_type": "specs"}),
                (SHOW, {"workspace_id": ids["local"], "item_name": "alpha", "item_type": "change"}),
                (SHOW, {"workspace_id": ids["local"], "item_name": "registry", "item_type": "spec"}),
                (SHOW, {"workspace_id": ids["local"], "item_name": "missing"}),
                (LIST, {"workspace_id": ids["private"], "sort": "name"}),
                (LIST, {"workspace_id": ids["private"], "item_type": "specs"}),
                (SHOW, {"workspace_id": ids["private"], "item_name": "zulu", "item_type": None}),
                (LIST, {"workspace_id": ids["uninitialized"]}),
                (LIST, {"workspace_id": ids["uninitialized"], "item_type": "specs"}),
            ]
            before = fixture_files(fixture)
            for profile, flags in PROFILES.items():
                with self.subTest(profile=profile):
                    with server("core", env, [*CORE, *flags]) as (session, _):
                        expected = [successful_read(session, tool, args) for tool, args in requests]
                    with server("rust", rust_env) as (session, _):
                        self.assertEqual([successful_read(session, tool, args) for tool, args in requests], expected)
                    outputs = [result["structuredContent"] for result in expected]
                    self.assertEqual([r["returncode"] for r in outputs], [0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0])
                    recent, alphabetical, specs, change, spec, missing, private = [
                        json.loads(row["stdout"]) for row in outputs[:7]
                    ]
                    self.assertEqual([c["name"] for c in recent["changes"]], ["zulu", "alpha"])
                    self.assertEqual([c["name"] for c in alphabetical["changes"]], ["alpha", "zulu"])
                    self.assertEqual(alphabetical["root"]["path"], str(paths["local"]))
                    self.assertEqual(private["root"]["path"], str(external))
                    self.assertEqual(specs["specs"], [{"id": "registry", "requirementCount": 1}])
                    self.assertEqual((change["id"], change["deltaCount"], spec["id"]), ("alpha", 1, "registry"))
                    self.assertEqual(missing["status"][0]["code"], "unknown_item")
                    self.assertEqual([r["stdout"] for r in outputs[-2:]], ['{"changes":[]}', '{"specs":[]}'])
            self.assertEqual(fixture_files(fixture), before)
            self.assertFalse(Path(rust_env["MCP_LAB_STATE_DIR"]).exists())

    def normalize_validate_time(self, result):
        self.assertFalse(result["isError"])
        payload = result["structuredContent"]
        self.assertEqual(set(payload), {"returncode", "stdout", "stderr"})
        content = {field: payload[field] for field in ("returncode", "stdout", "stderr")}
        # Show that the actual returned text preserves the exact native JSON,
        # including its own independent measurement. Only the comparison
        # removes the non-deterministic values, not the response.
        self.assertEqual(result["content"], [
            {"type": "text", "text": json.dumps(content, ensure_ascii=False, indent=2)},
        ])
        items = json.loads(payload["stdout"]).get("items", [])
        for item in items:
            self.assertIs(type(item["durationMs"]), int)
            self.assertGreaterEqual(item["durationMs"], 0)
        stdout, changes = re.subn(r'(?m)^([ \t]+"durationMs": )[0-9]+(?=,?$)', r'\g<1>0', payload["stdout"])
        self.assertEqual(changes, len(items))
        content["stdout"] = stdout
        return {**result, "structuredContent": content, "content": [
            {"type": "text", "text": json.dumps(content, ensure_ascii=False, indent=2)},
        ]}

    def test_strict_validation_in_three_python_profiles(self):
        with native_fixture(self.binary, self.receipt) as (env, rust_env, fixture, ids, paths, external, _):
            bad_delta = paths["local"] / "openspec" / "changes" / "zulu" / "specs" / "registry" / "spec.md"
            bad_delta.write_text("## ADDED Requirements\n\n### Requirement: Missing scenario\n\nThe item SHALL be tested.\n")
            requests = [{"workspace_id": ids[location], "change": change}
                        for location, change in (("local", "alpha"), ("private", "zulu"), ("local", "zulu"),
                                                 ("local", "registry"), ("local", "missing"))]
            local = requests[0]
            errors = [{"workspace_id": ids[key], "change": "alpha"} for key in ("uninitialized", "conflict")]
            errors += [{"workspace_id": "not-registered", "change": "alpha"},
                       {**local, "change": "--help"}, {**local, "change": "../alpha"}]
            before = fixture_files(fixture)
            for profile, flags in PROFILES.items():
                with self.subTest(profile=profile):
                    with server("core", env, [*CORE, *flags], stderr=subprocess.DEVNULL) as (session, _):
                        expected = [successful_read(session, VALIDATE, args) for args in requests]
                        self.assertEqual([grab(session, VALIDATE, args) for args in errors],
                                         [VALIDATE_ERROR] * len(errors))
                    with server("rust", rust_env) as (session, _):
                        actual = [successful_read(session, VALIDATE, args) for args in requests]
                        self.assertEqual([grab(session, VALIDATE, args) for args in errors],
                                         [VALIDATE_ERROR] * len(errors))
                        self.assertEqual(grab(session, VALIDATE, {"workspace_id": ids["outside"], "change": "alpha"}),
                                         VALIDATE_ERROR)
                        for malformed in ({"workspace_id": ids["local"]}, {**local, "change": None}):
                            self.assertEqual(grab(session, VALIDATE, malformed), VALIDATE_ERROR)
                        extra = session.rpc("tools/call", call_params(VALIDATE, {**local, "artifact": "create"}))
                        self.assertEqual(extra["error"]["code"], -32602)
                    self.assertEqual([self.normalize_validate_time(value) for value in actual],
                                     [self.normalize_validate_time(value) for value in expected])
                    output = [value["structuredContent"] for value in actual]
                    self.assertEqual([item["returncode"] for item in output], [0, 0, 1, 1, 1])
                    alpha, private, invalid, strict, missing = [json.loads(item["stdout"]) for item in output]
                    self.assertEqual(alpha["root"]["path"], str(paths["local"]))
                    self.assertEqual(private["root"]["path"], str(external))
                    self.assertTrue(alpha["items"][0]["valid"])
                    self.assertTrue(private["items"][0]["valid"])
                    self.assertFalse(invalid["items"][0]["valid"])
                    self.assertEqual(invalid["items"][0]["issues"][0]["level"], "ERROR")
                    self.assertFalse(strict["items"][0]["valid"])
                    self.assertEqual(strict["items"][0]["issues"][0]["level"], "WARNING")
                    self.assertEqual(missing["status"][0]["code"], "unknown_item")
            self.assertEqual(fixture_files(fixture), before)
            self.assertFalse(Path(rust_env["MCP_LAB_STATE_DIR"]).exists())

    @staticmethod
    def _take_ephemeral_path(value, fixture):
        output = value["structuredContent"]
        path = Path(json.loads(output["stdout"])["root"]["path"])
        if path.parent != fixture or re.fullmatch(r"tmp[a-z0-9_]{8}", path.name) is None:
            raise AssertionError(f"non-private temporary OpenSpec root: {path}")
        if path.exists() or path.is_symlink():
            raise AssertionError(f"temporary OpenSpec root remains on host: {path}")
        encoded = json.dumps(value)
        if encoded.count(str(path)) != 2:
            raise AssertionError("expected the one native root in both representations")
        return json.loads(encoded.replace(str(path), "<ephemeral root>")), path

    def test_real_instructions_and_scaffold_in_every_profile(self):
        with native_fixture(self.binary, self.receipt) as (env, rust_env, fixture, ids, paths, external, _):
            local = paths["local"] / "openspec"
            marker = "owner fixture context marker"
            (local / "config.yaml").write_text("schema: spec-driven\ncontext: |\n  " + marker + "\n")
            blocked = local / "changes" / "blocked"
            blocked.mkdir()
            (blocked / ".openspec.yaml").write_text("schema: spec-driven\n")
            done = local / "changes" / "done"
            shutil.copytree(local / "changes" / "alpha", done)
            (done / "tasks.md").write_text("## 1. Check\n\n- [x] 1.1 Synthetic check\n")

            def request(place, artifact, **rest):
                return {"workspace_id": ids[place], "artifact": artifact, **rest}

            names = ("proposal", "specs", "design", "tasks", "apply", "archive")
            cases = {artifact: request("local", artifact, change="alpha") for artifact in names}
            cases.update(
                create_local=request("local", "create"),
                create_private=request("private", "create", change=None),
                tasks_private=request("private", "tasks", change="zulu"),
                blocked=request("local", "apply", change="blocked"),
                done=request("local", "apply", change="done"),
                unknown=request("local", "tasks", change="not-found"),
            )
            scaffolds = [request("uninitialized", "create"), request("uninitialized", "create", change=None)]
            database = fixture / "state.sqlite3"
            before = (fixture_files(fixture), database.read_bytes(), set(fixture.iterdir()))
            for profile, flags in PROFILES.items():
                with self.subTest(profile=profile):
                    with server("core", env, [*CORE, *flags], stderr=subprocess.DEVNULL) as (session, _):
                        expected = {key: successful_read(session, INSTRUCTIONS, args) for key, args in cases.items()}
                        python_temp = [successful_read(session, INSTRUCTIONS, args) for args in scaffolds]
                    with server("rust", rust_env) as (session, _):
                        actual = {key: successful_read(session, INSTRUCTIONS, args) for key, args in cases.items()}
                        rust_temp = [successful_read(session, INSTRUCTIONS, args) for args in scaffolds]
                    self.assertEqual(actual, expected)
                    python_pairs = [self._take_ephemeral_path(value, fixture) for value in python_temp]
                    rust_pairs = [self._take_ephemeral_path(value, fixture) for value in rust_temp]
                    self.assertEqual([v for v, _ in python_pairs], [v for v, _ in rust_pairs])
                    self.assertEqual(len({p for _, p in rust_pairs}), 2)
                    payloads = {k: result["structuredContent"] for k, result in actual.items()}
                    bodies = {k: json.loads(result["stdout"]) for k, result in payloads.items()}
                    self.assertEqual(bodies["create_local"]["root"]["path"], str(paths["local"]))
                    self.assertEqual(bodies["create_private"]["root"]["path"], str(external))
                    self.assertEqual(bodies["tasks_private"]["root"]["path"], str(external))
                    self.assertEqual(bodies["archive"]["changeName"], "alpha")
                    self.assertIn(marker, payloads["proposal"]["stdout"])
                    self.assertEqual([(bodies[k]["state"], bodies[k]["progress"]["remaining"])
                                      for k in ("apply", "blocked", "done")],
                                     [("ready", 1), ("blocked", 0), ("all_done", 0)])
                    self.assertEqual(bodies["blocked"]["missingPrerequisites"],
                                     ["proposal", "specs", "design", "tasks"])
                    self.assertEqual([d["done"] for d in bodies["tasks"]["dependencies"]], [True, False])
                    self.assertEqual(payloads["unknown"]["returncode"], 1)
                    self.assertEqual(bodies["unknown"]["status"][0]["code"], "change_error")
            self.assertEqual((fixture_files(fixture), database.read_bytes(), set(fixture.iterdir())), before)
            self.assertFalse(Path(rust_env["MCP_LAB_STATE_DIR"]).exists())

    def test_instruction_validation_scope_and_absence_of_writer(self):
        with native_fixture(self.binary, self.receipt) as (env, rust_env, fixture, ids, paths, _, _):
            valid = {"workspace_id": ids["local"], "artifact": "tasks", "change": "alpha"}
            create = {"workspace_id": ids["uninitialized"], "artifact": "create"}
            extra = {**valid, "extra": "not-an-argument"}
            invalid = [
                {**valid, "artifact": "--help"},
                {**valid, "artifact": "create"},
                {**valid, "change": None},
                {**valid, "change": "../alpha"},
                {**valid, "change": "--help"},
                {**valid, "workspace_id": ids["uninitialized"]},
                {**create, "workspace_id": ids["conflict"]},
                {**create, "workspace_id": "unknown-workspace"},
            ]
            malformed = [{"workspace_id": ids["local"]}, {**valid, "artifact": None}, {**valid, "change": 12}]
            for profile, flags in PROFILES.items():
                with self.subTest(profile=profile):
                    with server("core", env, [*CORE, *flags], stderr=subprocess.DEVNULL) as (session, _):
                        self.assertEqual([grab(session, INSTRUCTIONS, x) for x in invalid],
                                         [INSTRUCTIONS_ERROR] * len(invalid))
                        self.assertEqual(grab(session, INSTRUCTIONS, extra), grab(session, INSTRUCTIONS, valid))
                        for value in malformed:
                            self.assertTrue(grab(session, INSTRUCTIONS, value)["isError"])
                    with server("rust", rust_env) as (session, _):
                        self.assertEqual([grab(session, INSTRUCTIONS, x) for x in invalid + malformed],
                                         [INSTRUCTIONS_ERROR] * (len(invalid) + len(malformed)))
                        self.assertEqual(grab(session, INSTRUCTIONS, {**create, "workspace_id": ids["outside"]}),
                                         INSTRUCTIONS_ERROR)
                        self.assertNotIn("openspec_archive", session.list_tools())
                        rejection = session.rpc("tools/call", call_params(INSTRUCTIONS, extra))
                        self.assertEqual(rejection["error"]["code"], -32602)
            # Even an internal symlink to a readable directory must not stand
            # in for the directory whose type Python checks before native use.
            opened = paths["local"] / "openspec"
            for name in ("changes", "specs"):
                entry = opened / name
                moved = opened / f"{name}-fixture"
                entry.rename(moved)
                entry.symlink_to(moved.name)
                try:
                    with server("core", env, CORE, stderr=subprocess.DEVNULL) as (session, _):
                        self.assertEqual(grab(session, INSTRUCTIONS, valid), INSTRUCTIONS_ERROR)
                    with server("rust", rust_env) as (session, _):
                        self.assertEqual(grab(session, INSTRUCTIONS, valid), INSTRUCTIONS_ERROR)
                finally:
                    entry.unlink()
                    moved.rename(entry)

    def test_native_validation_output_budget(self):
        with native_fixture(self.binary, self.receipt) as (env, rust_env, fixture, ids, paths, _, _):
            delta = paths["local"] / "openspec" / "changes" / "alpha" / "specs" / "registry" / "spec.md"
            delta.write_text("## ADDED Requirements\n\n### Requirement: " + "Q" * 1_100_000
                             + "\n\nThe item SHALL be tested.\n")
            before = fixture_files(fixture)
            args = {"workspace_id": ids["local"], "change": "alpha"}
            with server("core", env, stderr=subprocess.DEVNULL) as (session, _):
                self.assertEqual(grab(session, VALIDATE, args), VALIDATE_ERROR)
            with server("rust", rust_env) as (session, _):
                self.assertEqual(grab(session, VALIDATE, args), VALIDATE_ERROR)
            self.assertEqual(fixture_files(fixture), before)

    def test_errors_and_path_boundary(self):
        with native_fixture(None, None) as (env, rust_env, _, ids, _, _, _):
            requests = [
                {"workspace_id": "not-registered"},
                {"workspace_id": ids["local"], "sort": "unknown"},
                {"workspace_id": ids["local"], "item_type": "unknown"},
                {"workspace_id": ids["conflict"]},
                {"workspace_id": ids["local"]},
            ]
            messages = [
                "Error executing tool openspec_list: openspec.workspace_unavailable: Select an available registered workspace.",
                "Error executing tool openspec_list: openspec.invalid_argument: Use a supported query and sort option.",
                "Error executing tool openspec_list",
                "Error executing tool openspec_list: openspec.metadata_unsafe: Check metadata layout, symlinks and store integrity.",
                "Error executing tool openspec_list: openspec.component_missing: Install and qualify the pinned Developer component.",
            ]
            with server("core", env, stderr=subprocess.DEVNULL) as (session, _):
                expected = [grab(session, LIST, args) for args in requests]
            self.assertEqual(expected, [{"isError": True, "content": [{"type": "text", "text": msg}]}
                                        for msg in messages])
            with server("rust", rust_env) as (session, _):
                self.assertEqual([grab(session, LIST, args) for args in requests], expected)
                self.assertEqual(grab(session, LIST, {"workspace_id": ids["outside"]}), expected[0])
                for name in ("--help", "../alpha"):
                    self.assertEqual(grab(session, SHOW, {"workspace_id": ids["local"], "item_name": name}), UNKNOWN)
                extra = session.rpc("tools/call", call_params(SHOW, {
                    "workspace_id": ids["local"], "item_name": "alpha", "executable": "unlisted",
                }))
                self.assertEqual(extra["error"]["code"], -32602)
                self.assertEqual(grab(session, VALIDATE, {"workspace_id": ids["local"], "change": "alpha"}),
                                 VALIDATE_ERROR)

    def test_cache_refuses_a_modified_executable(self):
        with native_fixture(self.binary, self.receipt) as (_, rust_env, _, ids, _, _, incoming):
            args = {"workspace_id": ids["local"]}
            with server("rust", rust_env) as (session, _):
                self.assertEqual(successful_read(session, LIST, args)["structuredContent"]["returncode"], 0)
                incoming.chmod(0o700)
                with incoming.open("r+b") as file:
                    file.seek(-1, os.SEEK_END)
                    last = file.read(1)
                    file.seek(-1, os.SEEK_END)
                    file.write(bytes([last[0] ^ 1]))
                incoming.chmod(0o500)
                result = grab(session, LIST, args)
                self.assertTrue(result["isError"])
                self.assertIn("openspec.component_missing:", result["content"][0]["text"])

    def test_mount_isolation_and_real_output_budget(self):
        with native_fixture(self.binary, self.receipt) as (env, rust_env, _, ids, paths, _, _):
            inside = paths["local"] / "openspec" / "specs" / "registry" / "spec.md"
            outside = Path(env["HOME"]) / "synthetic-outside.md"
            marker = "CONTENT-OUTSIDE-NATIVE-FIXTURE"
            outside.write_text(inside.read_text() + marker)
            inside.unlink()
            inside.symlink_to(outside)
            args = {"workspace_id": ids["local"], "item_name": "registry", "item_type": "spec"}
            with server("rust", rust_env) as (session, _):
                refused = grab(session, SHOW, args)
                self.assertNotIn(marker, json.dumps(refused))
                self.assertTrue(refused["isError"] or refused["structuredContent"]["returncode"] != 0)
                inside.unlink()
                inside.write_text("# Registry\n\n## Purpose\n\n" + "X" * 1_100_000 + "\n\n## Requirements\n\n" + REQ)
                self.assertEqual(grab(session, SHOW, args), UNKNOWN)
            with server("core", env, stderr=subprocess.DEVNULL) as (session, _):
                self.assertEqual(grab(session, SHOW, args), UNKNOWN)


if __name__ == "__main__":
    unittest.main()
