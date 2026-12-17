"""Per-target OpenSSH transport for the remote infrastructure executor.

The transport runs one versioned JSON request through OpenSSH to a target's
forced-command host helper. It enforces strict pinned host keys, a per-target
identity file, no PTY and no forwarding, and maps host-identity mismatches,
transport interruptions and timeouts to typed error codes. Caller input never
becomes a remote shell command; the helper selects fixed argv on the host.
"""
from __future__ import annotations

import base64
import os
from pathlib import Path
from urllib.parse import urlsplit

from mcp_lab._process import ProcessRunnerError, run_bounded_process
from mcp_lab.infrastructure_executor import (
    ExecutorProtocolError,
    ExecutorRequest,
    ExecutorResponse,
    decode_response,
    encode_request,
)
from mcp_lab.infrastructure_operations import (
    InfrastructureOperationError,
    normalize_operation,
)
from mcp_lab.infrastructure_state import InfrastructureTarget, get_credential_ref

_SSH_BINARY_DEFAULT = "/usr/bin/ssh"
_TRANSPORT_ERROR = "transport_error"
_HOST_IDENTITY_ERROR = "host_identity_error"
_INVALID_RESPONSE = "invalid_response"
_RESPONSE_OVERHEAD_BYTES = 64 * 1024


def parse_endpoint(endpoint: str) -> tuple[str, str, int | None]:
    """Parse ``ssh://user@host[:port]`` into its parts; reject paths and options."""
    if not isinstance(endpoint, str):
        raise InfrastructureOperationError("target endpoint must be a string")
    parsed = urlsplit(endpoint)
    if parsed.scheme != "ssh":
        raise InfrastructureOperationError("target endpoint is not an ssh endpoint")
    host = parsed.hostname
    if not host or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise InfrastructureOperationError(
            "target endpoint must not carry paths, queries or fragments"
        )
    if parsed.password is not None:
        raise InfrastructureOperationError("target endpoint must not carry a password")
    user = parsed.username
    if user is not None and ("\x00" in user or len(user) > 64):
        raise InfrastructureOperationError("target endpoint user is invalid")
    return user or "", host, parsed.port


def _ssh_environment() -> dict[str, str]:
    environment = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(Path.home()),
        "LC_ALL": "C.UTF-8",
    }
    agent = os.environ.get("SSH_AUTH_SOCK")
    if agent and Path(agent).exists():
        environment["SSH_AUTH_SOCK"] = agent
    return environment


def _map_runner_error(exc: ProcessRunnerError) -> str:
    return {"timeout": "timeout", "output_limit": "output_limit"}.get(exc.kind, _TRANSPORT_ERROR)


class SshTransport:
    """Run one validated request through OpenSSH to a forced-command helper."""

    def __init__(
        self,
        *,
        ssh_binary: str = _SSH_BINARY_DEFAULT,
        known_hosts_path: str | None = None,
        identity_path: str | None = None,
        connect_timeout: int = 10,
        environment: dict[str, str] | None = None,
    ) -> None:
        if not isinstance(ssh_binary, str) or not ssh_binary:
            raise InfrastructureOperationError("ssh binary must be a non-empty path")
        self._ssh = ssh_binary
        self._known_hosts = known_hosts_path
        self._identity = identity_path
        self._connect_timeout = connect_timeout
        self._environment = environment

    def build_argv(self, target: InfrastructureTarget) -> list[str]:
        user, host, port = parse_endpoint(target.endpoint)
        destination = f"{user}@{host}" if user else host
        argv = [
            self._ssh,
            "-T",
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes",
            "-o", "ClearAllForwardings=yes",
            "-o", f"ConnectTimeout={self._connect_timeout}",
            "-o", "IdentitiesOnly=yes",
        ]
        if port is not None:
            argv += ["-p", str(port)]
        if self._known_hosts:
            argv += ["-o", f"UserKnownHostsFile={self._known_hosts}"]
        if self._identity:
            argv += ["-i", self._identity]
        argv.extend(["--", destination])
        return argv

    def _verify_pinned_host_key(self, target: InfrastructureTarget) -> str | None:
        """Verify the known-hosts entry for the target carries its pinned key.

        ``StrictHostKeyChecking=yes`` only trusts whatever the known-hosts file
        says; a replaced or recreated file would silently change the trusted
        key. This selects the target's own known-hosts entry (by host and port)
        and compares its fingerprint against the pinned SHA-256 recorded at
        registration, so a matching key under another host's entry does not
        pass. A missing file is left to ssh itself, which fails closed under
        strict checking.
        """
        if not target.host_key_sha256:
            return None
        if not self._known_hosts:
            return "the target pins a host key but no known-hosts file is configured"
        if not Path(self._known_hosts).exists():
            return None
        _user, host, port = parse_endpoint(target.endpoint)
        pattern = f"[{host}]:{port}" if port is not None else host
        try:
            result = run_bounded_process(
                ["ssh-keygen", "-F", pattern, "-f", self._known_hosts, "-E", "sha256"],
                cwd=Path.cwd(),
                environment=self._environment if self._environment is not None else _ssh_environment(),
                timeout_seconds=10,
                max_total_output_bytes=16 * 1024,
            )
        except ProcessRunnerError as exc:
            return f"pinned host key could not be verified: {exc}"[:512]
        if result.returncode != 0:
            return f"the known-hosts file has no entry for the target host {pattern!r}"
        expected = "SHA256:" + base64.b64encode(
            bytes.fromhex(target.host_key_sha256)
        ).decode("ascii").rstrip("=")
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[1] == expected:
                return None
        return "the target host key does not match the pinned SHA-256"

    def run(self, target: InfrastructureTarget, request: ExecutorRequest) -> ExecutorResponse:
        mismatch = self._verify_pinned_host_key(target)
        if mismatch is not None:
            return ExecutorResponse(
                ok=False, result=None, error_code=_HOST_IDENTITY_ERROR, error=mismatch
            )
        payload = encode_request(request).encode("utf-8")
        try:
            result = run_bounded_process(
                self.build_argv(target),
                cwd=Path.cwd(),
                environment=self._environment if self._environment is not None else _ssh_environment(),
                timeout_seconds=request.timeout_seconds + self._connect_timeout + 2,
                max_total_output_bytes=request.max_output_bytes + _RESPONSE_OVERHEAD_BYTES,
                input=payload,
            )
        except ProcessRunnerError as exc:
            return ExecutorResponse(
                ok=False, result=None, error_code=_map_runner_error(exc), error=str(exc)[:512]
            )
        if result.returncode != 0:
            stderr = result.stderr.strip()
            code = _HOST_IDENTITY_ERROR if "host key" in stderr.lower() else _TRANSPORT_ERROR
            return ExecutorResponse(
                ok=False,
                result=None,
                error_code=code,
                error=f"ssh exit {result.returncode}: {stderr[:512]}",
            )
        try:
            return decode_response(result.stdout)
        except ExecutorProtocolError as exc:
            return ExecutorResponse(
                ok=False, result=None, error_code=_INVALID_RESPONSE, error=str(exc)[:512]
            )


class RemoteProcessAdapter:
    """Provider adapter that runs operations on a remote host through OpenSSH."""

    def __init__(
        self,
        provider: str,
        *,
        credentials_dir: Path | None = None,
        transport: SshTransport | None = None,
    ) -> None:
        if provider not in {"docker", "compose", "linux", "network"}:
            raise InfrastructureOperationError("provider adapter declares an invalid provider")
        self.provider = provider
        self._credentials_dir = credentials_dir
        self._transport = transport

    def _transport_for(self, target: InfrastructureTarget) -> SshTransport:
        if self._transport is not None:
            return self._transport
        identity: str | None = None
        known_hosts: str | None = None
        credential_ref = get_credential_ref(target.id)
        if self._credentials_dir is not None and credential_ref:
            identity = str(self._credentials_dir / f"{credential_ref}.key")
            known_hosts = str(self._credentials_dir / f"{credential_ref}.known_hosts")
        return SshTransport(identity_path=identity, known_hosts_path=known_hosts)

    def run_operation(
        self, target: InfrastructureTarget, operation_id: str, arguments: dict
    ) -> ExecutorResponse:
        """Run one operation and return the raw transport response.

        Unlike :meth:`execute` this never raises for a failed operation, so
        observation operations (for example a connectivity ping whose nonzero
        exit is the answer) can inspect the typed error code themselves.
        """
        definition, normalized, _scope = normalize_operation(operation_id, self.provider, arguments)
        request = ExecutorRequest(
            operation=definition.id,
            arguments=normalized,
            timeout_seconds=definition.timeout_seconds,
            max_output_bytes=definition.max_output_bytes,
        )
        return self._transport_for(target).run(target, request)

    def execute(
        self, target: InfrastructureTarget, operation_id: str, arguments: dict
    ) -> dict:
        response = self.run_operation(target, operation_id, arguments)
        if not response.ok:
            raise InfrastructureOperationError(
                f"{operation_id} failed ({response.error_code}): {response.error}"
            )
        result = response.result or {}
        return {
            "operation_id": operation_id,
            "returncode": result.get("returncode", 0),
            "stdout": result.get("stdout", ""),
        }

    def reconcile(
        self, target: InfrastructureTarget, operation_id: str, arguments: dict
    ) -> dict:
        normalize_operation(operation_id, self.provider, arguments)
        return {"effect_observed": None, "operation_id": operation_id}