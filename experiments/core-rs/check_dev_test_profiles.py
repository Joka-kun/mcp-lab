"""Compare real dev_test_profiles over stdio on no-registry, no-engine fixtures."""

import json
import os
import socket
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path

from catalog_parity import PROFILES
from check import CORE, RUST, SNAPSHOT, server
from check_capacity import DEFAULT, LANGUAGES, OVERRIDES, PRIVATE, PROFILES_JSON, budget_fixture, config_for
from check_project_catalog import call


TOOL = "dev_test_profiles"
OPERATOR = "queue-operator.json"
PRIMARY = "aaffeedd-aaaa-4444-8444-111122223333"
SECONDARY = "aaffeedd-bbbb-4444-8444-111122223333"
UNKNOWN = "aaffeedd-cccc-4444-8444-111122223333"
MISSING_CONFIG = "MCP_LAB_TEST_PROFILES_JSON must define bounded operator-approved profiles"


@contextmanager
def isolated():
    with tempfile.TemporaryDirectory(prefix="core-spike-profiles-", dir="/tmp") as tmp:
        base = Path(tmp)
        root = base / "fixture"
        root.mkdir(mode=0o700)
        needles = ["broker.sock", "runtime.sock"]
        with ExitStack() as stack:
            endpoints = [stack.enter_context(socket.socket(socket.AF_UNIX)) for _ in needles]
            for endpoint, name in zip(endpoints, needles):
                endpoint.bind(str(root / name))
                endpoint.listen(1)
                endpoint.setblocking(False)
            environment = {
                "HOME": tmp,
                "PATH": os.defpath,
                "MCP_LAB_STATE_DIR": str(base / "must-not-open-registry"),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            python_env = environment | {"MCP_LAB_BROKER_SOCKET": str(root / "runtime.sock")}
            rust_env = environment | {
                "MCP_LAB_SPIKE_DIR": str(root),
                "MCP_LAB_SPIKE_QUEUE": "1",
                "MCP_LAB_BROKER_SOCKET": str(root / "runtime.sock"),
                # The shared closed config is the *only* execution-policy source for Rust.
                PROFILES_JSON: "not JSON and never read",
                DEFAULT: "not-an-approved-profile",
            }
            # Neither a physical registry nor an available queue snapshot is
            # required. A snapshot probe would see an invalid canned file.
            invalid_snapshot = root / SNAPSHOT
            invalid_snapshot.write_bytes(b"this is not SQLite")
            invalid_snapshot.chmod(0o600)
            before = (invalid_snapshot.read_bytes(), invalid_snapshot.stat().st_mtime_ns)
            yield base, root, python_env, rust_env
            assert not (base / "must-not-open-registry").exists()
            assert (invalid_snapshot.read_bytes(), invalid_snapshot.stat().st_mtime_ns) == before
            assert not (root / "workspace-fixture-write.sqlite3").exists()
            for endpoint in endpoints:
                try:
                    sock, _ = endpoint.accept()
                except BlockingIOError:
                    continue
                sock.close()
                raise AssertionError("profile discovery unexpectedly contacted a Broker endpoint")


def write_config(root, config):
    path = root / OPERATOR
    path.write_text(json.dumps(config, ensure_ascii=False))
    path.chmod(0o600)


def profile_rows(ids, default):
    return {"default_profile_id": default,
            "profiles": [{"id": name, "default": name == default} for name in sorted(ids)]}


class ProfileStdio(unittest.TestCase):
    @contextmanager
    def paired(self, python_env, rust_env, flags):
        with ExitStack() as stack:
            py, _ = stack.enter_context(server("core", python_env, [*CORE, *flags], stderr=subprocess.DEVNULL))
            rs, _ = stack.enter_context(server("rust", rust_env, [RUST, *flags], stderr=subprocess.DEVNULL))
            yield py, rs

    def assert_private(self, result):
        wire = json.dumps(result, ensure_ascii=False)
        for word in (PRIVATE, "/usr/bin/fixture-check", "fixture-image", "sha256:", "private-model-input"):
            self.assertNotIn(word, wire)

    def assert_refused(self, result, reason):
        self.assertTrue(result["isError"], result)
        self.assertEqual(len(result["content"]), 1)
        self.assertNotIn("structuredContent", result)
        self.assertIn(reason, result["content"][0]["text"])
        self.assert_private(result)

    def pair(self, py, rs, args, expected):
        python = call(py, TOOL, args)
        rust = call(rs, TOOL, args)
        self.assertEqual(rust, python)  # checks the ordered text as well as structured JSON
        self.assertFalse(rust["isError"], rust)
        self.assertEqual(len(rust["content"]), 1)
        self.assertEqual(json.loads(rust["content"][0]["text"]), expected)
        self.assertEqual(rust["structuredContent"], expected)
        self.assert_private(rust)

    def test_operator_defaults_and_opaque_workspaces_all_roles(self):
        with isolated() as (base, root, python_env, rust_env):
            config = config_for(PRIMARY)
            config[OVERRIDES] = json.dumps({PRIMARY: "tiny", SECONDARY: "rust-test"})
            ids = set(json.loads(config[PROFILES_JSON])) | {"rust-test", "node-test", "mixed-test"}
            variants = [
                (config, ids, "base", "tiny", "rust-test"),
                ({k: v for k, v in config.items() if k != DEFAULT}, ids, None, "tiny", "rust-test"),
                ({k: v for k, v in config.items() if k not in LANGUAGES + [OVERRIDES]},
                 ids - {"rust-test", "node-test", "mixed-test"}, "base", "base", "base"),
            ]
            # An opaque path-like selection is not resolved even if it is an
            # actual link in the test. Its target stays unused and absent.
            target = base / "must-not-open-workspace"
            link = root / "argument-not-a-path"
            link.symlink_to(target)
            extras = {"check": ["private-model-input"], "worker_image": "private-model-input",
                      "profile_id": "private-model-input"}
            for role, flags in PROFILES.items():
                for config, ids, default, primary, secondary in variants:
                    with self.subTest(role=role, default=default, profile_count=len(ids)):
                        write_config(root, config)
                        before = (root / OPERATOR).read_bytes()
                        with self.paired(python_env | config, rust_env, flags) as (py, rs):
                            self.assertEqual(py.list_tools()[TOOL], rs.list_tools()[TOOL])
                            for args, selected in (
                                ({}, default), ({"workspace_id": None}, default),
                                ({"workspace_id": PRIMARY}, primary), ({"workspace_id": SECONDARY}, secondary),
                                ({"workspace_id": UNKNOWN}, default), ({"workspace_id": PRIMARY.upper()}, default),
                                ({"workspace_id": ""}, default), ({"workspace_id": str(link)}, default),
                                ({"workspace_id": PRIMARY} | extras, primary),
                            ):
                                self.pair(py, rs, args, profile_rows(ids, selected))
                        self.assertEqual((root / OPERATOR).read_bytes(), before)
            self.assertFalse(target.exists())

    def test_exact_configuration_errors_and_order(self):
        with isolated() as (_, root, python_env, rust_env):
            cfg = {PROFILES_JSON: json.dumps({"base": budget_fixture()}), DEFAULT: "base"}
            overlay = {var: "sha256:" + str(idx + 1) * 64 for idx, var in enumerate(LANGUAGES)}
            cases = [
                ({}, MISSING_CONFIG),
                (cfg | {PROFILES_JSON: ""}, MISSING_CONFIG),
                (cfg | {PROFILES_JSON: " " * 32_769}, MISSING_CONFIG),
                (cfg | {PROFILES_JSON: "{broken"}, "MCP_LAB_TEST_PROFILES_JSON is not valid JSON"),
                (cfg | {PROFILES_JSON: "[]"}, "must be a non-empty profile object"),
                (cfg | {PROFILES_JSON: "{}"}, "must be a non-empty profile object"),
                (cfg | {LANGUAGES[0]: overlay[LANGUAGES[0]]}, "all language worker images must be sha256-pinned"),
                (cfg | overlay | {LANGUAGES[1]: "sha256:" + "A" * 64}, "all language worker images must be sha256-pinned"),
                (cfg | overlay | {PROFILES_JSON: json.dumps({"node-test": budget_fixture()})},
                 "language worker profiles conflict"),
                (cfg | {PROFILES_JSON: json.dumps({"BAD": {}})}, "test profile IDs must be lowercase kebab-case"),
                (cfg | {PROFILES_JSON: json.dumps({"base": {"worker_image": "fixture-image"}})},
                 "test profile base must contain only worker_image and check"),
                (cfg | {PROFILES_JSON: json.dumps({"base": budget_fixture(secret="private-model-input")})},
                 "test profile base must contain only worker_image and check"),
                (cfg | {DEFAULT: "private-model-input"}, "MCP_LAB_DEFAULT_TEST_PROFILE must name a configured profile"),
                (cfg | {OVERRIDES: " " * 32_769}, "workspace test profile map exceeds its configuration limit"),
                (cfg | {OVERRIDES: "{"}, "workspace test profile map must be valid JSON"),
                (cfg | {OVERRIDES: "null"}, "workspace test profile map must be an object"),
                (cfg | {OVERRIDES: '{"not-a-uuid":"base"}'}, "workspace test profile map requires canonical"),
                (cfg | {OVERRIDES: json.dumps({PRIMARY.upper(): "base"})}, "must name approved profiles by canonical"),
                (cfg | {OVERRIDES: json.dumps({"urn:uuid:{" + PRIMARY + "}": "base"})},
                 "must name approved profiles by canonical"),
                (cfg | {OVERRIDES: json.dumps({PRIMARY: 1})}, "must name approved profiles by canonical"),
                (cfg | {OVERRIDES: json.dumps({PRIMARY: "base", SECONDARY: "private-model-input"})},
                 "must name approved profiles by canonical"),
                (cfg | {PROFILES_JSON: '{"z":{"check":[],"worker_image":"ok"},"a":{}}'},
                 "test profile z has an invalid check argv"),
                # Python keeps the first key's position but last definition.
                (cfg | {PROFILES_JSON: '{"z":{},"a":{},"z":{"check":[],"worker_image":"ok"}}'},
                 "test profile z has an invalid check argv"),
            ]
            for payload, reason in [
                (budget_fixture(memory_bytes=True), "memory_bytes must be a positive integer"),
                (budget_fixture(memory_bytes=1.0), "memory_bytes must be a positive integer"),
                (budget_fixture(cpus=False), "cpus must be a positive finite number"),
                (budget_fixture(cpus=0.0), "cpus must be a positive finite number"),
                (budget_fixture(timeout_seconds="60"), "timeout_seconds must be an integer in 1..3600"),
                (budget_fixture(timeout_seconds=3601), "timeout_seconds must be an integer in 1..3600"),
                (budget_fixture(worker_image=" fixture-image "), "has an invalid worker image"),
                (budget_fixture(worker_image="fixture\x00image"), "has an invalid worker image"),
                (budget_fixture(check=["/usr/bin/fixture-check", "bad\x00input"]), "has an invalid check argv"),
                (budget_fixture(check=["/usr/bin/fixture-check"] + ["a"] * 32), "has an invalid check argv"),
                (budget_fixture(check=["fixture-check"]), "choose a trusted absolute executable"),
                (budget_fixture(check=["/usr/bin/./bash/", PRIVATE]), "choose a trusted absolute executable"),
            ]:
                cases.append((cfg | {PROFILES_JSON: json.dumps({"base": payload})}, reason))
            cases.append((cfg | {PROFILES_JSON: '{"base":{"worker_image":"ok","check":["/x"],"cpus":1e309}}'},
                          "cpus must be a positive finite number"))
            for role, flags in PROFILES.items():
                for operator, reason in cases:
                    with self.subTest(role=role, reason=reason):
                        write_config(root, operator)
                        with self.paired(python_env | operator, rust_env, flags) as (py, rs):
                            python = call(py, TOOL, {"workspace_id": PRIMARY})
                            rust = call(rs, TOOL, {"workspace_id": PRIMARY})
                            self.assert_refused(rust, reason)
                            self.assertEqual(rust, python)

    def test_numeric_unicode_bounds_validate_without_state(self):
        with isolated() as (_, root, python_env, rust_env):
            unsafe_to_publish = "\U0001f9ea" * 4096
            items = {"z-extreme": budget_fixture(check=["/usr/bin/fixture-check", unsafe_to_publish],
                                               cpus=10**400, memory_bytes=10**500, timeout_seconds=3600),
                     "a-min": budget_fixture(cpus=5e-324, memory_bytes=1)}
            raw = json.dumps(items, ensure_ascii=False)
            raw += " " * (32_768 - len(raw))
            override = json.dumps({PRIMARY: "a-min"})
            override += " " * (32_768 - len(override))
            config = {PROFILES_JSON: raw, OVERRIDES: override, DEFAULT: ""}
            write_config(root, config)
            for role, flags in PROFILES.items():
                with self.subTest(role=role), self.paired(python_env | config, rust_env, flags) as (py, rs):
                    self.pair(py, rs, {}, profile_rows(items, None))
                    self.pair(py, rs, {"workspace_id": PRIMARY}, profile_rows(items, "a-min"))

    def test_invalid_args_are_redacted_before_any_fixture_access(self):
        with isolated() as (_, root, python_env, rust_env):
            # A good environment and no Rust operator file: bad types still
            # return validation, not missing configuration. Extras are ignored.
            config = {PROFILES_JSON: json.dumps({"base": budget_fixture()})}
            for role, flags in PROFILES.items():
                with self.subTest(role=role), self.paired(python_env | config, rust_env, flags) as (py, rs):
                    for invalid in (3, True, 0.1, ["private-model-input"], {"private-model-input": False}):
                        args = {"workspace_id": invalid, "check": ["private-model-input"]}
                        python = call(py, TOOL, args)
                        self.assertTrue(python["isError"])
                        self.assertIn("Input should be a valid string", python["content"][0]["text"])
                        self.assert_refused(call(rs, TOOL, args), "workspace_id: Input should be a valid string")
                    self.assert_refused(call(rs, TOOL, {}), MISSING_CONFIG)
            self.assertFalse((root / OPERATOR).exists())

    def test_private_explicit_fixture_only(self):
        with isolated() as (base, root, _, rust_env):
            valid = {PROFILES_JSON: json.dumps({"base": budget_fixture()})}
            write_config(root, valid)
            configured = root / OPERATOR
            outside = base / "outside-policy.json"
            outside.write_bytes(configured.read_bytes())
            outside.chmod(0o600)
            for role, flags in PROFILES.items():
                with self.subTest(role=role):
                    inactive = {k: v for k, v in rust_env.items() if k != "MCP_LAB_SPIKE_QUEUE"}
                    with server("rust", inactive, [RUST, *flags], stderr=subprocess.DEVNULL) as (rs, _):
                        self.assertIn(TOOL, rs.list_tools())
                        self.assert_refused(call(rs, TOOL, {}), "explicitly enabled closed fixture")
                    for path in ("/tmp", str(base / "missing")):
                        with server("rust", rust_env | {"MCP_LAB_SPIKE_DIR": path}, [RUST, *flags],
                                    stderr=subprocess.DEVNULL) as (rs, _):
                            self.assert_refused(call(rs, TOOL, {}), "invalid or unavailable closed operator fixture")
                    with server("rust", rust_env, [RUST, *flags], stderr=subprocess.DEVNULL) as (rs, _):
                        for make in (
                            lambda: configured.symlink_to(outside),
                            lambda: os.link(outside, configured),
                            lambda: os.mkfifo(configured, mode=0o600),
                            lambda: configured.mkdir(mode=0o700),
                            lambda: (configured.write_bytes(b"x" * (384 * 1024 + 1)), configured.chmod(0o600)),
                            lambda: (configured.write_bytes(outside.read_bytes()), configured.chmod(0o644)),
                        ):
                            configured.unlink()
                            make()
                            self.assert_refused(call(rs, TOOL, {}), "invalid or unavailable closed operator fixture")
                            if configured.is_dir():
                                configured.rmdir()
                                configured.touch(mode=0o600)
                        configured.write_text('{"MCP_LAB_TEST_PROFILES_JSON": ["private-model-input"]}')
                        configured.chmod(0o600)
                        self.assert_refused(call(rs, TOOL, {}), "invalid fixture operator configuration")
                    write_config(root, valid)
            self.assertEqual(outside.read_bytes(), configured.read_bytes())


if __name__ == "__main__":
    unittest.main()
