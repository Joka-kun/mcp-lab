"""Profile/global capacity math against Python and the real bounded Unix fixtures."""

import json
import math
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from mcp_lab import broker, developer, resources
from mcp_lab.state import register_workspace

from catalog_parity import PROFILES
from check import CORE, SNAPSHOT, server
from check_broker_transport import broker_fixture, records
from check_project_catalog import call
from native_test_binary import native_test_binary


MIB = 1024**2
PROFILES_JSON = "MCP_LAB_TEST_PROFILES_JSON"
DEFAULT = "MCP_LAB_DEFAULT_TEST_PROFILE"
OVERRIDES = "MCP_LAB_WORKSPACE_TEST_PROFILES_JSON"
LANGUAGES = ["MCP_LAB_NODE_WORKER_IMAGE", "MCP_LAB_RUST_WORKER_IMAGE", "MCP_LAB_MIXED_WORKER_IMAGE"]
TEST = "capacity::matches_actual_queue_capacity"
PRIVATE = "fixture-secret-check-argument-do-not-return"
GLOBAL_FIELDS = ("worker_capacity", "host_resource_slots", "effective_worker_capacity")


def budget_fixture(**extra):
    return {"worker_image": "fixture-image", "check": ["/usr/bin/fixture-check", PRIVATE], **extra}


def config_for(primary):
    return {
        PROFILES_JSON: json.dumps({
            "base": budget_fixture(),
            "tiny": budget_fixture(cpus=0.1, memory_bytes=128 * MIB),
            "half": budget_fixture(cpus=0.5, memory_bytes=256 * MIB),
            "micro": budget_fixture(cpus=5e-324, memory_bytes=1),
            "huge": budget_fixture(memory_bytes=1 << 80),
        }),
        DEFAULT: "base",
        OVERRIDES: json.dumps({primary: "tiny"}),
        **{key: "sha256:" + str(i + 1) * 64 for i, key in enumerate(LANGUAGES)},
    }


@contextmanager
def local_fixture():
    with tempfile.TemporaryDirectory(prefix="core-spike-capacity-", dir="/tmp") as tmp:
        base = Path(tmp)
        state = base / "state"
        env = {"HOME": tmp, "PATH": os.defpath, "MCP_LAB_STATE_DIR": str(state), "PYTHONDONTWRITEBYTECODE": "1",
               "MCP_LAB_VENV": "/home/admin/.local/share/mcp-lab/venv/core-rs-3830491549"}
        roots = [base / "checkout-a", base / "checkout-b"]
        for root in roots:
            root.mkdir(mode=0o700)
        with patch.dict(os.environ, env, clear=True):
            ids = [register_workspace(name, path).id for name, path in zip(("Fixture A", "Fixture B"), roots)]
        snapshot = state / SNAPSHOT
        shutil.copyfile(state / "state.sqlite3", snapshot)
        snapshot.chmod(0o600)
        (base / "absent-broker").mkdir(mode=0o700)
        yield base, env, ids


def host(cpu, memory=4096 * MIB, disk=4096 * MIB):
    return {"cpu_slots": cpu, "memory_bytes": memory, "disk_bytes": disk}


def health(*, reserved=0.1, cpu=1.5, memory=4096 * MIB, pids=256, workers=None, effective=1):
    return {"status": "ok", "current": {"cpus": reserved}, "available": {
        "workers": workers, "cpus": cpu, "memory_bytes": memory, "pids": pids,
    }, "effective_worker_slots": effective}


def comparison(profile, global_value):
    # Python's own wall-clock field is checked, not supplied to the Rust
    # estimate or used to disguise a missing MCP packaging layer.
    instant = datetime.fromisoformat(profile["sampled_at"])
    assert instant.utcoffset().total_seconds() == 0
    assert PRIVATE not in json.dumps(profile)
    return {"profile": {k: v for k, v in profile.items() if k != "sampled_at"},
            "global": {k: global_value[k] for k in GLOBAL_FIELDS}}


def python_recorded(env, request, config, sample, reply, *, stale_global_fallback=False):
    with (
        patch.dict(os.environ, env | config, clear=True),
        patch.object(developer, "report") as native_report,
        patch.object(broker, "query_broker_capacity", return_value=reply) as query,
    ):
        if sample is None:
            native_report.side_effect = OSError("fixture no host sample")
        else:
            native_report.return_value = resources.ResourceReport(**sample)
        profile = developer.queue_view(view="capacity", **request)
        if stale_global_fallback:
            # The prototype deliberately discards non-canonical global
            # values; compare with the authoritative no-Broker fallback.
            query.return_value = None
        return comparison(profile, developer.queue_view())


class QueueCapacity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = native_test_binary()

    def native(self, root, cases, socket_root=None):
        (root / "capacity.json").write_text(json.dumps(cases))
        env = {"HOME": str(root), "PATH": os.defpath, "MCP_LAB_CAPACITY_FIXTURE": str(root),
               "MCP_LAB_CAPACITY_BROKER_PID": str(os.getpid()),
               "MCP_LAB_STATE_DIR": str(root / "must-not-open")}
        if socket_root is not None:
            env["MCP_LAB_CAPACITY_BROKER_FIXTURE"] = str(socket_root)
        result = subprocess.run([self.binary, "--ignored", "--exact", TEST],
                                env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("1 passed", result.stdout)
        self.assertFalse((root / "must-not-open").exists())

    def test_exact_recorded_cpu_math_and_refusal_before_any_probes(self):
        with local_fixture() as (root, env, (primary, secondary)):
            config = config_for(primary)
            left = {"workspace_id": primary}
            right = {"workspace_id": secondary}
            original = (root / "state" / SNAPSHOT).read_bytes()
            absent_cap = health(pids=63)
            del absent_cap["available"]["workers"]
            absent_cap_positive = health()
            del absent_cap_positive["available"]["workers"]
            unknown_reservation = health(reserved="bad", cpu=0)
            unknown_reservation["current"] = {}
            rows = [
                ("0.3 - 0.1 = two tenths", host(0.3), health(), left, False),
                ("next f64 below boundary is one", host(math.nextafter(0.3, 0.0)), health(), right, False),
                ("subnormal profile stays exact under known ceiling", host(1e308), health(cpu=1e308), left, False),
                ("reserved CPU underflow saturates", host(0.3), health(reserved=math.nextafter(0.3, math.inf)), left, False),
                ("workers zero differs from null", host(None), health(workers=0, effective=0), left, False),
                ("absent workers with conclusive PID zero", host(4), absent_cap, left, False),
                ("absent workers makes positive result unknown", host(4), absent_cap_positive, left, False),
                ("missing reservation but available CPU zero", host(4), unknown_reservation, left, False),
                ("bad PID type can't prove zero", host(4), health(pids=True), left, False),
                ("bad integer memory type can't prove shortage", host(4), health(memory=0.0), left, False),
                ("stale even with worker zero", host(4), health(workers=0, effective=0) | {"stale": True}, left, False),
                ("unknown status", host(4), health(workers=0, effective=0) | {"status": "old"}, left, True),
                ("known disk zero without Broker", host(4, disk=0), None, left, False),
                ("missing Broker with host fallback", host(4), None, left, False),
                ("host source missing despite finite Broker", host(None, memory=None), health(), left, False),
                ("exception in host probe and no Broker", None, None, left, False),
                ("net available bounded by PID", host(9), health(reserved=0, cpu=9, pids=128, effective=2), left, False),
                ("net memory isn't double-reserved", host(9, memory=256 * MIB),
                 health(reserved=0, cpu=9, memory=256 * MIB, pids=384, effective=0), left, False),
            ]
            cases = []
            for name, sample, reply, request, stale in rows:
                cases.append({"name": name, "request": request, "config": config,
                              "sources": {"kind": "recorded", "host": sample, "broker": reply},
                              "expected": python_recorded(env, request, config, sample, reply, stale_global_fallback=stale)})
            self.assertEqual(cases[0]["expected"]["profile"]["profile_slots"]["tiny"], 2)
            self.assertEqual(cases[1]["expected"]["profile"]["profile_slots"]["tiny"], 1)
            self.assertEqual(cases[2]["expected"]["profile"]["profile_slots"]["micro"], 4)
            self.assertEqual(cases[5]["expected"]["profile"]["profile_slots"]["tiny"], 0)
            self.assertIsNone(cases[6]["expected"]["profile"]["profile_slots"]["tiny"])
            self.assertEqual(cases[10]["expected"]["profile"]["unknown_sources"], ["broker"])
            self.assertEqual(cases[13]["expected"]["global"]["effective_worker_capacity"], 4)
            self.assertEqual(cases[16]["expected"]["profile"]["profile_slots"]["tiny"], 2)
            self.assertEqual(cases[17]["expected"]["profile"]["profile_slots"]["tiny"], 2)

            tied_host = host(float("1691918587032231.2"))
            tie_broker = health(reserved=1691918587032231)
            tied = python_recorded(env, left, config, tied_host, tie_broker)
            self.assertEqual(tied["profile"]["profile_slots"]["tiny"], 2)
            cases.append({"name": "shortest decimal tie must use even", "request": left, "config": config,
                          "sources": {"kind": "recorded", "host": tied_host, "broker": tie_broker}, "expected": tied})
            # The discovery loader accepts Python positive integers wider
            # than u64. The same budgets must not be rounded through f64 in capacity.
            exact = 18_446_744_073_709_552_000
            large = {**json.loads(config[PROFILES_JSON]),
                     "edge-fit": budget_fixture(cpus=exact),
                     "edge-miss": budget_fixture(cpus=exact + 1),
                     "beyond-float": budget_fixture(cpus=10**400)}
            operator = config | {PROFILES_JSON: json.dumps(large)}
            sample = host(float(exact))
            reply = health(reserved=0, cpu=float(exact))
            wide = python_recorded(env, left, operator, sample, reply)
            self.assertEqual({name: wide["profile"]["profile_slots"][name]
                              for name in ("edge-fit", "edge-miss", "beyond-float")},
                             {"edge-fit": 1, "edge-miss": 0, "beyond-float": 0})
            cases.append({"name": "exact integer quota beyond u64", "request": left, "config": operator,
                          "sources": {"kind": "recorded", "host": sample, "broker": reply}, "expected": wide})
            no_default = {k: v for k, v in config.items() if k not in (DEFAULT, OVERRIDES)}
            unselected = python_recorded(env, left, no_default, host(4), health())
            self.assertIsNone(unselected["profile"]["default_profile_id"])
            cases.append({"name": "no operator default", "request": left, "config": no_default,
                          "sources": {"kind": "recorded", "host": host(4), "broker": health()}, "expected": unselected})

            bad = [
                ("cursor supplied", left | {"cursor": ""}, config, "does not support paging"),
                ("limit supplied", left | {"limit": 1}, config, "does not support paging"),
                ("missing workspace", {}, config, "does not support paging"),
                ("name not accepted", {"workspace_id": "Fixture A"}, config, "workspace"),
                ("unregistered", {"workspace_id": "00000000-0000-4000-8000-000000000000"}, config, "workspace"),
                ("bad json", left, config | {PROFILES_JSON: "not-json"}, "not valid JSON"),
                ("empty config", left, config | {PROFILES_JSON: ""}, "bounded operator-approved profiles"),
                ("oversize config", left, config | {PROFILES_JSON: " " * 32_769}, "bounded operator-approved profiles"),
                ("missing overlay field", left, {k: v for k, v in config.items() if k != LANGUAGES[0]}, "sha256-pinned"),
                ("overlay collision", left, config | {PROFILES_JSON: json.dumps({"node-test": budget_fixture()})}, "profiles conflict"),
                ("default names no profile", left, config | {DEFAULT: "bad"}, "must name a configured profile"),
                ("override not uuid", left, config | {OVERRIDES: '{"not-uuid":"tiny"}'}, "canonical workspace IDs"),
                ("fractional memory rejected", left, config | {PROFILES_JSON: json.dumps({"base": budget_fixture(memory_bytes=1.5)})},
                 "memory_bytes must be a positive integer"),
                ("boolean CPU rejected", left, config | {PROFILES_JSON: json.dumps({"base": budget_fixture(cpus=True)})},
                 "cpus must be a positive finite number"),
                ("timeout rejected", left, config | {PROFILES_JSON: json.dumps({"base": budget_fixture(timeout_seconds=0)})},
                 "timeout_seconds must be an integer"),
                ("invalid fixture executable", left,
                 config | {PROFILES_JSON: json.dumps({"base": budget_fixture(check=["not-absolute", PRIVATE])})},
                 "choose a trusted absolute executable"),
            ]
            for name, request, operator, reason in bad:
                with (
                    self.subTest(case=name),
                    patch.dict(os.environ, env | operator, clear=True),
                    patch.object(developer, "report", side_effect=AssertionError("unexpected host probe")),
                    patch.object(broker, "query_broker_capacity", side_effect=AssertionError("unexpected Broker probe")),
                ):
                    with self.assertRaises((ValueError, RuntimeError)) as caught:
                        developer.queue_view(view="capacity", **request)
                    self.assertIn(reason, str(caught.exception))
                    self.assertNotIn(PRIVATE, str(caught.exception))
                cases.append({"name": name, "request": request, "config": operator,
                              "sources": {"kind": "refused", "reason": reason}})
            self.native(root, cases)
            self.assertEqual((root / "state" / SNAPSHOT).read_bytes(), original)

    def test_actual_mcp_roles_and_same_synthetic_unix_broker(self):
        with local_fixture() as (root, env, (primary, _)), broker_fixture((os.getuid(),)) as (socket_root, service):
            config = config_for(primary)
            request = {"workspace_id": primary}
            expected = []
            for endpoint in ("real", "missing", "unconfigured"):
                session_env = env | config
                if endpoint == "real":
                    session_env["MCP_LAB_BROKER_SOCKET"] = str(service.config.socket_path)
                elif endpoint == "missing":
                    session_env["MCP_LAB_BROKER_SOCKET"] = str(root / "absent-broker" / "broker.sock")
                reference = None
                for role, flags in PROFILES.items():
                    with self.subTest(role=role, endpoint=endpoint), server(
                        "core", session_env, [*CORE, *flags], stderr=subprocess.DEVNULL,
                    ) as (session, _):
                        out = call(session, "dev_queue", request | {"view": "capacity"})
                        global_out = call(session, "dev_queue", {})
                        self.assertFalse(out["isError"], out)
                        self.assertFalse(global_out["isError"], global_out)
                        sample = comparison(out["structuredContent"], global_out["structuredContent"])
                        if reference is None:
                            reference = sample
                        self.assertEqual(sample, reference)
                        if endpoint != "real":
                            self.assertIsNone(global_out["structuredContent"]["broker_capacity"])
                        if endpoint == "real":
                            self.assertIsNotNone(global_out["structuredContent"]["broker_capacity"])
                            before = records(service)
                            for bad in ({"limit": 20.0}, {"cursor": ""}, {"limit": 19}, {"workspace_id": None}):
                                value = call(session, "dev_queue", request | {"view": "capacity"} | bad)
                                self.assertTrue(value["isError"])
                                self.assertNotIn(PRIVATE, json.dumps(value))
                            self.assertEqual(records(service), before)
                expected.append({"name": endpoint, "request": request, "config": config,
                                 "sources": {"kind": "real", "endpoint": endpoint}, "expected": reference})

            with server("core", env | config | {DEFAULT: "not-configured",
                        "MCP_LAB_BROKER_SOCKET": str(service.config.socket_path)}, [*CORE, "--read-only"],
                        stderr=subprocess.DEVNULL) as (session, _):
                before = records(service)
                bad = call(session, "dev_queue", request | {"view": "capacity"})
                self.assertTrue(bad["isError"])
                self.assertIn("must name a configured profile", bad["content"][0]["text"])
                self.assertEqual(records(service), before)

            ledger = records(service)
            self.assertEqual(len(ledger[0]), 6)
            self.native(root, expected, socket_root=socket_root)
            after = records(service)
            self.assertEqual(len(after[0]), len(ledger[0]) + 1)
            self.assertEqual(after[1:], ledger[1:])
            self.assertTrue(all(row[2] == "health" and row[-1] == "ok" for row in after[0]))
            self.assertEqual(after[1:], ([], []))


if __name__ == "__main__":
    unittest.main()
