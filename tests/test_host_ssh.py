from __future__ import annotations

import io
import json
import os
import shlex
import stat
import struct
import sys
import tempfile
from pathlib import Path
import unittest
import zipfile
from unittest.mock import patch

from mcp_lab.host_ssh import _BOOTSTRAP, _bundle, _destination, dispatch, run_remote
from mcp_lab.host_terminal import HostError
from mcp_lab._process import run_bounded_process
from tests import HermeticStateMixin


class HostSshTests(HermeticStateMixin, unittest.TestCase):
    def test_destination_accepts_alias_and_user_host_only(self):
        self.assertEqual(_destination("build"), "build")
        self.assertEqual(_destination("user@example.org"), "user@example.org")
        for value in ("-oProxyCommand=x", "user@host;id", "user name@host", "user@host/path", "a@b@c"):
            with self.subTest(value=value), self.assertRaises(HostError):
                _destination(value)

    def test_bundle_contains_only_transport_runtime_and_entrypoint(self):
        with zipfile.ZipFile(io.BytesIO(_bundle())) as archive:
            self.assertEqual(set(archive.namelist()), {
                "mcp_lab/__init__.py", "mcp_lab/_process.py",
                "mcp_lab/host_terminal.py", "__main__.py",
            })
            self.assertEqual(archive.read("mcp_lab/__init__.py"), b"")
            self.assertEqual(archive.read("__main__.py"),
                             b"import mcp_lab.host_terminal\nmcp_lab.host_terminal.main()\n")

    @patch("mcp_lab.host_ssh.run_bounded_process")
    def test_uses_fixed_ssh_and_framed_bundle_request(self, run):
        run.return_value.stdout = '{"ok":true}\n'
        run.return_value.returncode = 0
        run.return_value.stdout_truncated = False
        self.assertEqual(run_remote("me@host", {"x": "; id"}), {"ok": True})
        args, kwargs = run.call_args
        self.assertEqual(args[0][0:2], ["/usr/bin/ssh", "-T"])
        self.assertIn("--", args[0])
        self.assertEqual(args[0][-2], "me@host")
        self.assertTrue(kwargs["keep_stdin_open"])
        self.assertEqual(kwargs["stdout_errors"], "strict")
        payload = kwargs["input"]
        size = struct.unpack(">I", payload[:4])[0]
        bundle = payload[4:4 + size]
        self.assertTrue(payload[4 + size:].endswith(b"\n"))
        with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
            self.assertEqual(set(archive.namelist()), {
                "mcp_lab/__init__.py", "mcp_lab/_process.py",
                "mcp_lab/host_terminal.py", "__main__.py",
            })
        self.assertEqual(shlex.split(args[0][-1]), ["/usr/bin/python3", "-ISB", "-c", _BOOTSTRAP])
        self.assertEqual(json.loads(payload[4 + size:]), {"x": "; id"})
        self.assertNotIn("; id", args[0][-1])
        for option in ("StrictHostKeyChecking=yes", "BatchMode=yes", "ClearAllForwardings=yes",
                       "ForwardAgent=no", "UpdateHostKeys=no", "ConnectTimeout=7"):
            self.assertIn(option, args[0])

    def test_bootstrap_runs_requested_program_and_cleans_up(self):
        # Exercise the actual frame and remote entry point without a network or shell.
        with tempfile.TemporaryDirectory() as tmp:
            def local(argv, **kwargs):
                kwargs["environment"]["TMPDIR"] = tmp
                return run_bounded_process([sys.executable, *shlex.split(argv[-1])[1:]], **kwargs)

            with patch("mcp_lab.host_ssh.run_bounded_process", side_effect=local):
                value = "text * $HOME ' \nконец"
                result = run_remote("desk", {"program": "cat", "stdin_text": value, "cwd": "/"})
                self.assertEqual(result["stdout"], value)
                self.assertEqual(result["returncode"], 0)
                self.assertEqual(list(Path(tmp).iterdir()), [])

    @patch("mcp_lab.host_ssh.run_bounded_process")
    def test_preserves_timeout_and_reports_fixed_failure(self, run):
        run.return_value.returncode = 255
        run.return_value.stderr = "private stderr"
        with self.assertRaisesRegex(HostError, "SSH") as error:
            run_remote("desk", {"program": "id", "timeout_seconds": 600}, cancel_fd=11)
        self.assertNotIn("private", str(error.exception))
        self.assertEqual(run.call_args.kwargs["cancel_fd"], 11)
        self.assertGreaterEqual(run.call_args.kwargs["timeout_seconds"], 600)


    @patch("mcp_lab.host_ssh.run_bounded_process")
    def test_rejects_bad_response(self, run):
        run.return_value.stdout = "not-json\n"
        run.return_value.returncode = 0
        run.return_value.stdout_truncated = False
        with self.assertRaises(HostError):
            run_remote("alias", {})

    @patch("mcp_lab.host_ssh.run_bounded_process")
    def test_exact_response_rejects_truncation_and_invalid_utf8(self, run):
        run.return_value.returncode = 0
        run.return_value.stdout = '{"ok":true,"stdout":"\uFFFD"}\n'
        run.return_value.stdout_truncated = False
        self.assertEqual(run_remote("desk", {})["stdout"], "\uFFFD")
        run.return_value.stdout_truncated = True
        with self.assertRaisesRegex(HostError, "outcome unknown"):
            run_remote("desk", {})
        run.side_effect = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid")
        with self.assertRaisesRegex(HostError, "outcome unknown"):
            run_remote("desk", {})


class HostDevicesTests(HermeticStateMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.home = Path(os.environ["MCP_LAB_STATE_DIR"])
        self.enterContext(patch("pathlib.Path.home", return_value=self.home))
        self.path = self.home / ".local/state/mcp-lab/ssh-devices.json"
        self.enterContext(patch("mcp_lab.host_ssh.run_remote", side_effect=self.remote))
        self.calls = []

    def remote(self, ssh, request, *, cancel_fd=None):
        self.calls.append((ssh, request, cancel_fd))
        return {"ok": True, "host": "desk", "user": "me"}

    def add(self, target="Мой ПК", ssh="me@desk"):
        return dispatch({"action": "add", "target": target, "ssh": ssh})

    def test_add_probe_storage_and_devices_reads(self):
        self.assertEqual(self.add(), {"ok": True, "target": "Мой ПК", "user": "me", "host": "desk", "changed": True})
        self.assertEqual(self.calls[0][:2], ("me@desk", {"action": "list"}))
        path = self.path
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(json.loads(path.read_text()), {"Мой ПК": "me@desk"})
        before = path.stat().st_mtime_ns
        self.assertEqual(dispatch({"action": "devices"}),
                         {"ok": True, "targets": ["Мой ПК"]})
        self.assertEqual(path.stat().st_mtime_ns, before)

    def test_idempotent_and_conflict(self):
        self.add()
        self.assertFalse(self.add()["changed"])
        with self.assertRaises(HostError):
            self.add(ssh="other@desk")
        self.assertEqual(len(self.calls), 2)

    def test_failed_probe_does_not_store_or_reveal_destination(self):
        def failed(ssh, request, *, cancel_fd=None):
            return {"ok": False, "error": ssh}
        with patch("mcp_lab.host_ssh.run_remote", side_effect=failed), self.assertRaises(HostError) as caught:
            dispatch({"action": "add", "target": "desk", "ssh": "secret@host"})
        self.assertNotIn("secret@host", str(caught.exception))
        self.assertFalse(self.path.exists())

    def test_remote_uses_only_enrolled_destination_and_nested_request(self):
        self.add()
        self.calls.clear()
        request = {"action": "run", "program": "whoami"}
        dispatch({"action": "remote", "target": "Мой ПК", "request": request},
                 cancel_fd=12)
        self.assertEqual(self.calls, [("me@desk", request, 12)])

    def test_remove_requires_confirmation(self):
        self.add()
        with self.assertRaises(HostError):
            dispatch({"action": "remove", "target": "Мой ПК", "confirmed": False})
        self.assertEqual(dispatch({"action": "remove", "target": "Мой ПК", "confirmed": True}), {"ok": True, "target": "Мой ПК"})
        self.assertEqual(dispatch({"action": "devices"}), {"ok": True, "targets": []})

    def test_alias_may_also_be_the_label_and_reads_do_not_create_state(self):
        self.assertEqual(dispatch({"action": "devices"})["targets"], [])
        self.assertFalse(self.path.parent.exists())
        self.assertTrue(self.add("desk", "desk")["ok"])

    def test_invalid_destination_user_or_label_never_registered(self):
        for target, ssh in (("", "desk"), ("desk", "-V"), ("desk", "u:p@box"),
                            ("desk", "other@desk"), ("bad/name", "desk")):
            with self.subTest(target=target), self.assertRaises(HostError):
                self.add(target, ssh)
        self.assertFalse(self.path.exists())

    def test_conflict_after_probe_does_not_replace_a_concurrent_enrollment(self):
        def probe(*args, **kwargs):
            with patch("mcp_lab.host_ssh.run_remote", side_effect=self.remote):
                self.add("desk", "other")
            return {"ok": True, "host": "x", "user": "me"}

        with patch("mcp_lab.host_ssh.run_remote", side_effect=probe), self.assertRaises(HostError):
            self.add("desk", "first")
        self.assertEqual(json.loads(self.path.read_text()), {"desk": "other"})

    def test_nested_gateway_actions_and_removed_target_never_run(self):
        self.add("desk", "desk")
        with self.assertRaises(HostError):
            dispatch({"action": "remote", "target": "desk", "request": {"action": "devices"}})
        dispatch({"action": "remove", "target": "desk", "confirmed": True})
        with self.assertRaises(HostError):
            dispatch({"action": "remote", "target": "desk", "request": {"program": "id"}})
        self.assertEqual(len(self.calls), 1)

    def test_damaged_or_symlink_registry_is_not_used_or_replaced(self):
        self.path.parent.mkdir(parents=True)
        for data in ("[]", "not-json", '{"desk":"-V"}'):
            self.path.write_text(data)
            self.path.chmod(0o600)
            with self.assertRaises(HostError):
                self.add()
            self.assertEqual(self.path.read_text(), data)
        self.path.unlink()
        self.path.symlink_to(self.home / "missing")
        with self.assertRaises(HostError):
            self.add()
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(self.calls, [])
