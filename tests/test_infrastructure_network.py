from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_lab._process import ProcessResult
from mcp_lab.infrastructure_network import NetworkAdapter, NetworkOperationError
from mcp_lab.infrastructure_operations import (
    InfrastructureOperationError,
    normalize_operation,
    operation_definition,
)
from mcp_lab.infrastructure_state import register_target, set_target_permissions

_NETWORK_OPERATIONS = [
    "network.interfaces",
    "network.routes",
    "network.dns",
    "network.connectivity",
    "network.route.add",
    "network.route.show",
    "network.route.del",
]


class _FakeRunner:
    """A fake runner whose responses can vary per argv."""

    def __init__(self, responder=None):
        self._responder = responder if responder is not None else (lambda argv: ProcessResult(0, "", ""))
        self.calls: list[list[str]] = []

    def __call__(self, argv, *, cwd, environment, timeout_seconds, max_total_output_bytes):
        self.calls.append(list(argv))
        return self._responder(list(argv))


class NetworkAdapterUnitTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.environment = patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(Path(self.temporary.name) / "state")}
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("nt", "network", "local")
        set_target_permissions(self.target.id, _NETWORK_OPERATIONS)

    def test_interfaces_parse_with_bounds(self):
        stdout = (
            "1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever\n"
            "2: eth0@if3    inet 192.168.1.5/24 metric 100\n"
            "3: wlan0    inet6 fe80::1/64 scope link\n"
        )
        adapter = NetworkAdapter(runner=_FakeRunner(lambda argv: ProcessResult(0, stdout, "")))
        result = adapter.execute(self.target, "network.interfaces", {})
        self.assertEqual(result["interface_count"], 3)
        self.assertEqual(result["interfaces"][1]["name"], "eth0")
        self.assertEqual(result["interfaces"][1]["family"], "inet")
        self.assertEqual(result["interfaces"][2]["family"], "inet6")

    def test_routes_parse_default_and_cidr(self):
        stdout = (
            "default via 192.168.1.1 dev eth0 proto dhcp metric 100\n"
            "10.0.0.0/24 dev eth0 proto kernel scope link src 192.168.1.5\n"
        )
        adapter = NetworkAdapter(runner=_FakeRunner(lambda argv: ProcessResult(0, stdout, "")))
        result = adapter.execute(self.target, "network.routes", {})
        self.assertEqual(result["route_count"], 2)
        self.assertEqual(result["routes"][0]["destination"], "default")
        self.assertEqual(result["routes"][0]["via"], "192.168.1.1")
        self.assertEqual(result["routes"][0]["device"], "eth0")
        self.assertEqual(result["routes"][1]["destination"], "10.0.0.0/24")

    def test_dns_parse_nameservers_and_search(self):
        stdout = (
            "# managed\nnameserver 192.168.1.1\nnameserver 1.1.1.1\n"
            "search lan.example lab.example\noptions edns0\n"
        )
        adapter = NetworkAdapter(runner=_FakeRunner(lambda argv: ProcessResult(0, stdout, "")))
        result = adapter.execute(self.target, "network.dns", {})
        self.assertEqual(result["nameservers"], ["192.168.1.1", "1.1.1.1"])
        self.assertEqual(result["search_domains"], ["lan.example", "lab.example"])

    def test_dns_bounds_keep_independent_ordered_prefixes(self):
        from mcp_lab.infrastructure_network import _parse_dns

        for stdout in (
            "search a.example b.example c.example d.example\n"
            "nameserver 192.0.2.1\nnameserver 192.0.2.2\nnameserver 192.0.2.3\n",
            "nameserver 192.0.2.1\nnameserver 192.0.2.2\nnameserver 192.0.2.3\n"
            "search a.example\nsearch b.example c.example d.example\n",
        ):
            with self.subTest(stdout=stdout):
                result = _parse_dns(stdout, 2)
                self.assertEqual(result["nameservers"], ["192.0.2.1", "192.0.2.2"])
                self.assertEqual(result["nameserver_count"], 2)
                self.assertEqual(result["search_domains"], ["a.example", "b.example"])

    def test_connectivity_probes_exactly_one_named_address(self):
        runner = _FakeRunner(lambda argv: ProcessResult(0, "1 packets transmitted", ""))
        adapter = NetworkAdapter(runner=runner)
        result = adapter.execute(self.target, "network.connectivity", {"address": "192.0.2.1"})
        self.assertTrue(result["reachable"])
        self.assertEqual(runner.calls[0], ["ping", "-c", "1", "-W", "3", "192.0.2.1"])
        unreachable = NetworkAdapter(
            runner=_FakeRunner(lambda argv: ProcessResult(1, "", "Destination Host Unreachable"))
        )
        result = unreachable.execute(self.target, "network.connectivity", {"address": "192.0.2.99"})
        self.assertFalse(result["reachable"])

    def test_connectivity_rejects_ranges_lists_and_injection(self):
        for bad in ("192.0.2.0/8", "192.0.2.1,192.0.2.2", "10.0.0.*", "host name", "", "x; rm -rf /", "a|b"):
            with self.assertRaises(InfrastructureOperationError):
                normalize_operation("network.connectivity", "network", {"address": bad})

    def test_route_change_argv_and_validation(self):
        runner = _FakeRunner(lambda argv: ProcessResult(0, "", ""))
        adapter = NetworkAdapter(runner=runner)
        result = adapter.execute(
            self.target, "network.route.add",
            {"destination": "192.0.2.0/24", "gateway": "192.168.1.1", "device": "eth0"},
        )
        self.assertTrue(result["ok"])
        self.assertFalse(result["rolled_back"])
        add_calls = [call for call in runner.calls if "add" in call]
        self.assertEqual(add_calls[0], ["ip", "route", "add", "192.0.2.0/24", "via", "192.168.1.1", "dev", "eth0"])
        for bad in (
            {"destination": "192.0.2.0/24", "gateway": "not a gateway"},
            {"destination": "192.0.2.0", "gateway": "192.168.1.1"},
            {"destination": "192.0.2.0/24", "gateway": "192.168.1.1", "device": "eth 0"},
        ):
            with self.assertRaises(InfrastructureOperationError):
                normalize_operation("network.route.add", "network", bad)
        self.assertEqual(operation_definition("network.route.add").risk, "critical")

    def test_route_add_rolls_back_a_partially_applied_route(self):
        # Simulate a connection loss: the add command fails, yet the route
        # nevertheless landed; the adapter must observe it and remove it.
        state = {"route_present": False}

        def responder(argv):
            if argv[:3] == ["ip", "-o", "route"] or argv[:4] == ["ip", "route", "show"]:
                return ProcessResult(0, "192.0.2.0/24 via 192.168.1.1 dev eth0\n" if state["route_present"] else "", "")
            if argv[:3] == ["ip", "route", "add"]:
                state["route_present"] = True
                return ProcessResult(1, "", "Network is unreachable")
            if argv[:3] == ["ip", "route", "del"]:
                state["route_present"] = False
                return ProcessResult(0, "", "")
            return ProcessResult(0, "", "")

        runner = _FakeRunner(responder)
        adapter = NetworkAdapter(runner=runner)
        result = adapter.execute(
            self.target, "network.route.add",
            {"destination": "192.0.2.0/24", "gateway": "192.168.1.1"},
        )
        self.assertFalse(result["ok"])
        self.assertTrue(result["rolled_back"])
        del_calls = [call for call in runner.calls if call[:3] == ["ip", "route", "del"]]
        self.assertEqual(del_calls, [["ip", "route", "del", "192.0.2.0/24"]])
        self.assertFalse(state["route_present"])

    def test_route_add_failure_without_partial_route_does_not_delete(self):
        def responder(argv):
            if argv[:3] in (["ip", "-o", "route"], ["ip", "route", "show"]):
                return ProcessResult(0, "", "")
            if argv[:3] == ["ip", "route", "add"]:
                return ProcessResult(1, "", "RTNETLINK answers: File exists")
            return ProcessResult(0, "", "")

        adapter = NetworkAdapter(runner=_FakeRunner(responder))
        result = adapter.execute(
            self.target, "network.route.add",
            {"destination": "192.0.2.0/24", "gateway": "192.168.1.1"},
        )
        self.assertFalse(result["ok"])
        self.assertFalse(result["rolled_back"])

    def test_reconcile_observes_routing_table(self):
        present = NetworkAdapter(
            runner=_FakeRunner(lambda argv: ProcessResult(0, "192.0.2.0/24 via 192.168.1.1 dev eth0\n", ""))
        )
        observation = present.reconcile(
            self.target, "network.route.add", {"destination": "192.0.2.0/24"}
        )
        self.assertTrue(observation["effect_observed"])
        absent = NetworkAdapter(runner=_FakeRunner(lambda argv: ProcessResult(0, "", "")))
        observation = absent.reconcile(
            self.target, "network.route.add", {"destination": "192.0.2.0/24"}
        )
        self.assertFalse(observation["effect_observed"])
        read_only = NetworkAdapter(runner=_FakeRunner())
        self.assertIsNone(
            read_only.reconcile(self.target, "network.routes", {})["effect_observed"]
        )
        with self.assertRaises(NetworkOperationError):
            absent.reconcile(self.target, "network.route.add", {"destination": "not a cidr"})

    def test_reconcile_ignores_covering_routes(self):
        # A real routing table may hold a covering default route while the
        # exact destination is absent; only an exact destination counts as
        # this change's effect.
        adapter = NetworkAdapter(
            runner=_FakeRunner(lambda argv: ProcessResult(0, "default via 192.168.1.1 dev eth0\n", ""))
        )
        observation = adapter.reconcile(
            self.target, "network.route.add", {"destination": "192.0.2.0/24"}
        )
        self.assertFalse(observation["effect_observed"])

    def test_exact_route_checks_entire_bounded_response(self):
        destination = "192.0.2.0/24"
        adapter = NetworkAdapter()
        unrelated = "\n  \n" + "default\n" * 1001 + "192.0.2.128/25 dev eth0\n"
        self.assertFalse(adapter._exact_route_present(unrelated, destination))
        self.assertTrue(adapter._exact_route_present(unrelated + "  192.0.2.0/24 dev eth0\n", destination))

    def test_route_add_snapshot_failure_does_not_delete(self):
        state = {"show_calls": 0}

        def responder(argv):
            if argv[:3] == ["ip", "-o", "route"] or argv[:4] == ["ip", "route", "show"]:
                state["show_calls"] += 1
                if state["show_calls"] == 1:
                    # The pre-change snapshot is untrustworthy.
                    return ProcessResult(1, "", "snapshot failed")
                return ProcessResult(0, "192.0.2.0/24 via 192.168.1.1 dev eth0\n", "")
            if argv[:3] == ["ip", "route", "add"]:
                return ProcessResult(1, "", "Network is unreachable")
            if argv[:3] == ["ip", "route", "del"]:
                return ProcessResult(0, "", "")
            return ProcessResult(0, "", "")

        runner = _FakeRunner(responder)
        adapter = NetworkAdapter(runner=runner)
        result = adapter.execute(
            self.target, "network.route.add",
            {"destination": "192.0.2.0/24", "gateway": "192.168.1.1"},
        )
        self.assertFalse(result["ok"])
        # A failed preflight must not issue either mutation.
        self.assertFalse(result["rolled_back"])
        self.assertIn("snapshot failed", result["error"])
        self.assertEqual(len(runner.calls), 1)
        self.assertFalse(any(call[:3] in (["ip", "route", "add"], ["ip", "route", "del"]) for call in runner.calls))

    def test_reconcile_failed_observation_is_unknown(self):
        runner = _FakeRunner(lambda argv: ProcessResult(1, "", "snapshot failed"))
        observation = NetworkAdapter(runner=runner).reconcile(
            self.target, "network.route.add", {"destination": "192.0.2.0/24"}
        )
        self.assertIsNone(observation["effect_observed"])
        self.assertEqual(len(runner.calls), 1)

    def test_address_and_cidr_range_validation(self):
        for bad in ("999.999.999.999/99", "192.0.2.0/33", "256.1.1.0/24"):
            with self.assertRaises(InfrastructureOperationError):
                normalize_operation(
                    "network.route.add", "network", {"destination": bad, "gateway": "192.168.1.1"}
                )
        for bad in ("::::", "192.0.2.999"):
            with self.assertRaises(InfrastructureOperationError):
                normalize_operation("network.connectivity", "network", {"address": bad})
        # Valid values still pass, hostnames included.
        _definition, normalized, _scope = normalize_operation(
            "network.connectivity", "network", {"address": "2001:db8::1"}
        )
        self.assertEqual(normalized["address"], "2001:db8::1")
        _definition, normalized, _scope = normalize_operation(
            "network.connectivity", "network", {"address": "router.local"}
        )
        self.assertEqual(normalized["address"], "router.local")

    def test_remote_target_uses_ssh_transport(self):
        remote = register_target(
            "ntr", "network", "ssh://operator@host", host_key_sha256="a" * 64, credential_ref="k"
        )
        set_target_permissions(remote.id, _NETWORK_OPERATIONS)

        class _StubRemote:
            def __init__(self, provider, *, credentials_dir=None):
                self.provider = provider

            def execute(self, target, operation_id, arguments):
                return {"operation_id": operation_id, "returncode": 0, "stdout": "default via 10.0.0.1 dev eth0\n"}

        with patch("mcp_lab.infrastructure_ssh.RemoteProcessAdapter", _StubRemote):
            adapter = NetworkAdapter()
            result = adapter.execute(remote, "network.routes", {})
        self.assertEqual(result["routes"][0]["via"], "10.0.0.1")


@unittest.skipUnless(shutil.which("ip"), "iproute2 unavailable")
class NetworkAdapterIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.environment = patch.dict(
            os.environ, {"MCP_LAB_STATE_DIR": str(Path(self.temporary.name) / "state")}
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target("nt-real", "network", "local")
        set_target_permissions(self.target.id, _NETWORK_OPERATIONS)
        self.adapter = NetworkAdapter()

    def test_real_host_diagnostics(self):
        interfaces = self.adapter.execute(self.target, "network.interfaces", {})
        self.assertGreaterEqual(interfaces["interface_count"], 1)
        for entry in interfaces["interfaces"]:
            self.assertTrue(entry["name"])
        routes = self.adapter.execute(self.target, "network.routes", {})
        self.assertGreaterEqual(routes["route_count"], 1)
        dns = self.adapter.execute(self.target, "network.dns", {})
        self.assertIsInstance(dns["nameservers"], list)

    def test_loopback_connectivity_never_scans(self):
        result = self.adapter.execute(self.target, "network.connectivity", {"address": "127.0.0.1"})
        self.assertTrue(result["reachable"])


if __name__ == "__main__":
    unittest.main()