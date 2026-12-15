from __future__ import annotations

import base64
import json
import os
import stat
import tempfile
import unittest
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch

from mcp_lab.infrastructure_executor import ExecutorRequest, ExecutorResponse
from mcp_lab.infrastructure_host_helper import handle_request, main
from mcp_lab.infrastructure_operations import InfrastructureOperationError
from mcp_lab.infrastructure_ssh import (
    RemoteProcessAdapter,
    SshTransport,
    parse_endpoint,
)
from mcp_lab.infrastructure_state import register_target, set_target_permissions

_FAKE_SSH = """#!/bin/sh
cat > /dev/null
mode="${FAKE_SSH_MODE:-ok}"
case "$mode" in
  mismatch)
    echo "Host key verification failed." >&2
    exit 255
    ;;
  interruption)
    echo "ssh: connect: Connection reset by peer" >&2
    exit 255
    ;;
  hang)
    sleep 5
    ;;
  badjson)
    printf 'not json'
    exit 0
    ;;
  *)
    printf '{"protocol":1,"ok":true,"result":{"returncode":0,"stdout":"remote-ok"},"error_code":null,"error":null}'
    exit 0
    ;;
esac
"""


def _write_fake_ssh(directory: Path, mode: str) -> str:
    script = directory / "fake-ssh"
    script.write_text(_FAKE_SSH)
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(script)


def _request(**overrides) -> ExecutorRequest:
    fields = {
        "operation": "docker.inventory",
        "arguments": {},
        "timeout_seconds": 8,
        "max_output_bytes": 4096,
    }
    fields.update(overrides)
    return ExecutorRequest(**fields)


class HostHelperTests(unittest.TestCase):
    def test_valid_request_runs_fixed_argv(self):
        response = handle_request(
            json.dumps(
                {
                    "protocol": 1,
                    "operation": "docker.container.stop",
                    "arguments": {"container_id": "a" * 64},
                    "timeout_seconds": 20,
                    "max_output_bytes": 16384,
                }
            ),
            executable_resolver=lambda provider: "/bin/echo",
        )
        self.assertTrue(response.ok)
        self.assertIn("stop", response.result["stdout"])

    def test_network_request_uses_full_command_argv(self):
        # A network operation carries its whole fixed command in argv; the
        # helper must split argv[0] as the executable and never consult the
        # per-provider executable resolver.
        response = handle_request(
            json.dumps(
                {
                    "protocol": 1,
                    "operation": "network.dns",
                    "arguments": {},
                    "timeout_seconds": 10,
                    "max_output_bytes": 16384,
                }
            ),
            executable_resolver=lambda provider: self.fail("network must not use the provider resolver"),
        )
        self.assertTrue(response.ok)

    def test_unknown_protocol_is_rejected(self):
        response = handle_request(
            json.dumps({"protocol": 99, "operation": "docker.inventory", "arguments": {}}),
            executable_resolver=lambda provider: "/bin/echo",
        )
        self.assertFalse(response.ok)
        self.assertEqual(response.error_code, "unsupported_protocol")

    def test_invalid_typed_arguments_are_rejected(self):
        response = handle_request(
            json.dumps(
                {
                    "protocol": 1,
                    "operation": "docker.container.stop",
                    "arguments": {"container_id": "not a hex id; rm -rf /"},
                }
            ),
            executable_resolver=lambda provider: "/bin/echo",
        )
        self.assertFalse(response.ok)
        self.assertEqual(response.error_code, "invalid_arguments")

    def test_main_reads_stdin_and_writes_response(self):
        request = json.dumps(
            {"protocol": 1, "operation": "docker.inventory", "arguments": {}}
        )
        out = StringIO()
        with patch("mcp_lab.infrastructure_host_helper.handle_request") as handler:
            handler.return_value = ExecutorResponse(
                ok=True, result={"returncode": 0, "stdout": "x"}, error_code=None, error=None
            )
            code = main([], stdin=StringIO(request), stdout=out, environ={})
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out.getvalue())["ok"])
        handler.assert_called_once()

    def test_main_bounds_input_before_request_handler(self):
        for stream in (StringIO("x" * 100000), BytesIO(b"x" * 100000)):
            out = StringIO()
            with patch("mcp_lab.infrastructure_host_helper.handle_request") as handler:
                code = main([], stdin=stream, stdout=out, environ={})
            self.assertEqual(code, 1)
            self.assertEqual(stream.tell(), 64 * 1024 + 1)
            self.assertEqual(json.loads(out.getvalue())["error_code"], "invalid_request")
            handler.assert_not_called()

    def test_main_rejects_invalid_utf8_bytes(self):
        raw = b'{"protocol":1,"operation":"docker.inventory","arguments":{"bad":"\xff"}}'
        out = StringIO()
        with patch("mcp_lab.infrastructure_host_helper.run_request") as runner:
            code = main([], stdin=BytesIO(raw), stdout=out, environ={})
        self.assertEqual(code, 1)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["error_code"], "invalid_request")
        self.assertIn("UTF-8", payload["error"])
        runner.assert_not_called()

    def test_main_rejects_extra_command_arguments(self):
        out = StringIO()
        code = main(["rm", "-rf", "/"], stdin=StringIO(""), stdout=out, environ={})
        self.assertEqual(code, 1)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error_code"], "invalid_request")

    def test_main_rejects_ssh_original_command(self):
        out = StringIO()
        code = main(
            [],
            stdin=StringIO(""),
            stdout=out,
            environ={"SSH_ORIGINAL_COMMAND": "rm -rf /"},
        )
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out.getvalue())["ok"])


class ParseEndpointTests(unittest.TestCase):
    def test_parses_user_host_port(self):
        self.assertEqual(parse_endpoint("ssh://operator@test-host:2222"), ("operator", "test-host", 2222))
        self.assertEqual(parse_endpoint("ssh://test-host"), ("", "test-host", None))

    def test_rejects_paths_passwords_and_non_ssh(self):
        for endpoint in (
            "http://test-host",
            "ssh://operator@test-host/path",
            "ssh://operator:secret@test-host",
            "ssh://test-host?proxy=x",
        ):
            with self.subTest(endpoint=endpoint), self.assertRaises(InfrastructureOperationError):
                parse_endpoint(endpoint)


class SshTransportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.state = self.root / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target(
            "remote docker",
            "docker",
            "ssh://operator@test-host:2222",
            host_key_sha256="a" * 64,
            credential_ref="test-host-key",
        )

    def _transport(self, mode: str, *, connect_timeout: int = 10) -> SshTransport:
        ssh = _write_fake_ssh(self.root, mode)
        environment = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(self.root),
            "FAKE_SSH_MODE": mode,
        }
        return SshTransport(
            ssh_binary=ssh,
            known_hosts_path=str(self.root / "known_hosts"),
            identity_path=str(self.root / "id_key"),
            connect_timeout=connect_timeout,
            environment=environment,
        )

    def test_build_argv_disables_pty_forwarding_and_pins_identity(self):
        transport = self._transport("ok")
        argv = transport.build_argv(self.target)
        self.assertIn("-T", argv)
        self.assertIn("StrictHostKeyChecking=yes", argv)
        self.assertIn("ClearAllForwardings=yes", argv)
        self.assertIn("IdentitiesOnly=yes", argv)
        self.assertIn("-p", argv)
        self.assertIn("2222", argv)
        self.assertIn("operator@test-host", argv)
        self.assertTrue(any(item.startswith("UserKnownHostsFile=") for item in argv))
        self.assertIn("-i", argv)

    def test_destination_cannot_be_parsed_as_an_option(self):
        from dataclasses import replace

        target = replace(self.target, endpoint="ssh://-test@test-host:2222")
        argv = self._transport("ok").build_argv(target)
        self.assertEqual(argv[-2:], ["--", "-test@test-host"])
        target = replace(self.target, endpoint="ssh://operator@[2001:db8::1]:2222")
        argv = self._transport("ok").build_argv(target)
        self.assertEqual(argv[-2:], ["--", "operator@2001:db8::1"])

    def test_successful_transport_returns_helper_response(self):
        response = self._transport("ok").run(self.target, _request())
        self.assertTrue(response.ok)
        self.assertIn("remote-ok", response.result["stdout"])

    def test_host_key_mismatch_is_mapped(self):
        response = self._transport("mismatch").run(self.target, _request())
        self.assertFalse(response.ok)
        self.assertEqual(response.error_code, "host_identity_error")

    def test_transport_interruption_is_mapped(self):
        response = self._transport("interruption").run(self.target, _request())
        self.assertFalse(response.ok)
        self.assertEqual(response.error_code, "transport_error")

    def test_timeout_is_mapped(self):
        response = self._transport("hang", connect_timeout=1).run(
            self.target, _request(timeout_seconds=1)
        )
        self.assertFalse(response.ok)
        self.assertEqual(response.error_code, "timeout")

    def test_invalid_helper_response_is_mapped(self):
        response = self._transport("badjson").run(self.target, _request())
        self.assertFalse(response.ok)
        self.assertEqual(response.error_code, "invalid_response")


class _StubTransport:
    def __init__(self, response: ExecutorResponse):
        self._response = response
        self.calls: list = []

    def run(self, target, request):
        self.calls.append((target.id, request.operation))
        return self._response


class RemoteAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        state = Path(self.temporary.name) / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.target = register_target(
            "remote docker",
            "docker",
            "ssh://operator@test-host",
            host_key_sha256="a" * 64,
            credential_ref="test-host-key",
        )
        set_target_permissions(self.target.id, ["docker.inventory"])

    def test_execute_delegates_to_transport(self):
        transport = _StubTransport(
            ExecutorResponse(
                ok=True, result={"returncode": 0, "stdout": "remote-ok\n"}, error_code=None, error=None
            )
        )
        adapter = RemoteProcessAdapter("docker", transport=transport)
        result = adapter.execute(self.target, "docker.inventory", {})
        self.assertEqual(result["operation_id"], "docker.inventory")
        self.assertIn("remote-ok", result["stdout"])
        self.assertEqual(transport.calls, [(self.target.id, "docker.inventory")])

    def test_execute_failure_raises_typed_error(self):
        transport = _StubTransport(
            ExecutorResponse(ok=False, result=None, error_code="host_identity_error", error="key mismatch")
        )
        adapter = RemoteProcessAdapter("docker", transport=transport)
        with self.assertRaisesRegex(InfrastructureOperationError, "host_identity_error"):
            adapter.execute(self.target, "docker.inventory", {})

    def test_reconcile_reports_unknown_effect(self):
        adapter = RemoteProcessAdapter(
            "docker",
            transport=_StubTransport(
                ExecutorResponse(ok=True, result={}, error_code=None, error=None)
            ),
        )
        observation = adapter.reconcile(self.target, "docker.inventory", {})
        self.assertIsNone(observation["effect_observed"])

    def test_invalid_provider_is_rejected(self):
        with self.assertRaises(InfrastructureOperationError):
            RemoteProcessAdapter("quantum")



_FAKE_SSH_KEYGEN = """#!/bin/sh
# Usage: ssh-keygen -F <pattern> -f <file> -E sha256
pattern="$2"
if [ "$pattern" = "$FAKE_KH_PATTERN" ]; then
  echo "256 $FAKE_KH_FINGERPRINT fake-key (ED25519)"
  exit 0
fi
exit 1
"""


class PinnedHostKeyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.state = self.root / "state"
        self.environment = patch.dict(os.environ, {"MCP_LAB_STATE_DIR": str(self.state)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.pin = "ab" * 32
        self.expected = "SHA256:" + base64.b64encode(bytes.fromhex(self.pin)).decode().rstrip("=")
        self.target = register_target(
            "pinned host", "docker", "ssh://operator@test-host:2222",
            host_key_sha256=self.pin, credential_ref="k",
        )
        self.bin = self.root / "bin"
        self.bin.mkdir()
        script = self.bin / "ssh-keygen"
        script.write_text(_FAKE_SSH_KEYGEN)
        script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    def _transport(self, *, pattern, fingerprint, known_hosts):
        environment = {
            "PATH": str(self.bin), "HOME": str(self.root), "LC_ALL": "C.UTF-8",
            "FAKE_KH_PATTERN": pattern, "FAKE_KH_FINGERPRINT": fingerprint,
        }
        return SshTransport(known_hosts_path=known_hosts, environment=environment)

    def test_matching_entry_for_target_host_passes(self):
        known = self.root / "known_hosts"
        known.write_text("[test-host]:2222 ssh-ed25519 AAAA\n")
        transport = self._transport(pattern="[test-host]:2222", fingerprint=self.expected, known_hosts=str(known))
        self.assertIsNone(transport._verify_pinned_host_key(self.target))

    def test_mismatched_fingerprint_fails(self):
        known = self.root / "known_hosts"
        known.write_text("[test-host]:2222 ssh-ed25519 AAAA\n")
        transport = self._transport(pattern="[test-host]:2222", fingerprint="SHA256:wrong", known_hosts=str(known))
        result = transport._verify_pinned_host_key(self.target)
        self.assertIsNotNone(result)
        self.assertIn("does not match", result)

    def test_entry_for_another_host_does_not_satisfy_the_pin(self):
        known = self.root / "known_hosts"
        known.write_text("[other]:22 ssh-ed25519 AAAA\n")
        transport = self._transport(pattern="[other]:22", fingerprint=self.expected, known_hosts=str(known))
        # The fake only answers for [other]:22; the target pattern has no entry.
        transport._environment["FAKE_KH_PATTERN"] = "[nomatch]"
        result = transport._verify_pinned_host_key(self.target)
        self.assertIsNotNone(result)
        self.assertIn("no entry", result)

    def test_missing_known_hosts_file_is_left_to_ssh(self):
        transport = self._transport(
            pattern="[test-host]:2222", fingerprint=self.expected,
            known_hosts=str(self.root / "absent"),
        )
        self.assertIsNone(transport._verify_pinned_host_key(self.target))

    def test_pin_without_known_hosts_file_fails_loudly(self):
        transport = self._transport(pattern="[test-host]:2222", fingerprint=self.expected, known_hosts=None)
        result = transport._verify_pinned_host_key(self.target)
        self.assertIsNotNone(result)
        self.assertIn("no known-hosts file", result)


if __name__ == "__main__":
    unittest.main()