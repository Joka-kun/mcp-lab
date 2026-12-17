"""Compare native and incumbent stdio using one disposable registry and a real isolated Broker."""
from check_broker_transport import broker_fixture, records, HEALTH_DIGEST
import os
from pathlib import Path
import unittest

from catalog_parity import stdio
from check_live_observer import invoke
from check import CORE, RUST, fixture


class BrokerIntegration(unittest.TestCase):
    def collect(self, cmd, env):
        with stdio(cmd, env, 15) as (session, _):
            session.initialize("observer-integration")
            session.send("notifications/initialized", {})
            return {k: invoke(session, k) for k in ("lab_status", "workspace_list", "project_list")}

    def test_real_broker_against_both_cores(self):
        for allowed in [True, False]:
            with self.subTest(allowed=allowed), fixture() as env, broker_fixture((os.getuid() + int(not allowed),)) as (_, service):
                env.pop("MCP_LAB_SPIKE_DIR")
                env["MCP_LAB_BROKER_SOCKET"] = str(service.config.socket_path)
                env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
                py = self.collect([*CORE, "--read-only"], env)
                rs = self.collect([RUST, "server", "run", "--live-read-only"], env)
                for k in ("workspace_list", "project_list"):
                    self.assertEqual(py[k], rs[k])
                for k in ("registered_workspace_count", "state_status", "core_status", "schema_version",
                          "workflow_queued_runs", "workflow_running_runs", "access_profile", "mcp_interface_version",
                          "broker_capacity", "effective_worker_capacity"):
                    self.assertEqual(py["lab_status"][k], rs["lab_status"][k], k)
                capacity = rs["lab_status"]["broker_capacity"]
                if allowed:
                    self.assertEqual(capacity["status"], "ok")
                    self.assertEqual(capacity["effective_worker_slots"], 2)
                else:
                    self.assertIsNone(capacity)
                audits, reservations, intents = records(service)
                self.assertEqual((reservations, intents), ([], []))
                self.assertEqual(len(audits), 2)
                for uid, pid, op, digest, workspace, image, outcome in audits:
                    self.assertEqual((uid, op, digest, workspace, image),
                                     (os.getuid(), "health", HEALTH_DIGEST, None, None))
                    self.assertEqual(outcome, "ok" if allowed else "denied")


if __name__ == "__main__":
    unittest.main()
