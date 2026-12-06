"""Local infrastructure adapter: bounded fixed-argv execution via the shared runner.

The adapter implements the provider-adapter contract for operations that run on
the local host through the versioned executor protocol. It never builds a shell
command: the operation catalogue supplies fixed argv, the protocol supplies the
validated deadline and output budget, and the shared bounded process runner
enforces both. Provider-specific executable resolution is injectable so tests
and the bundled image can pin exact paths.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from mcp_lab.infrastructure_executor import (
    ExecutorRequest,
    decode_request,
    encode_request,
    resolve_executable,
    run_request,
)
from mcp_lab.infrastructure_operations import (
    InfrastructureOperationError,
    normalize_operation,
)
from mcp_lab.infrastructure_state import InfrastructureTarget


def _local_environment() -> dict[str, str]:
    """Return a minimal isolated environment for local fixed-argv execution."""
    environment = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(Path.home()),
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
    }
    docker_config = os.environ.get("DOCKER_CONFIG")
    if docker_config and Path(docker_config).is_absolute():
        environment["DOCKER_CONFIG"] = docker_config
    return environment


class LocalProcessAdapter:
    """Execute registered operations locally through the bounded process runner."""

    def __init__(
        self,
        provider: str,
        *,
        executable: str | None = None,
        cwd: Path | None = None,
        environment: dict[str, str] | None = None,
    ) -> None:
        if provider not in {"docker", "compose", "linux", "network"}:
            raise InfrastructureOperationError("provider adapter declares an invalid provider")
        self.provider = provider
        self._executable = executable
        self._cwd = cwd
        self._environment = environment

    def _resolve(self) -> str:
        return resolve_executable(self.provider, self._executable)

    def _environment_or_default(self) -> dict[str, str]:
        return self._environment if self._environment is not None else _local_environment()

    def execute(self, target: InfrastructureTarget, operation_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        definition, normalized, _resource_key = normalize_operation(operation_id, self.provider, arguments)
        request = ExecutorRequest(
            operation=definition.id,
            arguments=normalized,
            timeout_seconds=definition.timeout_seconds,
            max_output_bytes=definition.max_output_bytes,
        )
        # Round-trip the request through the wire protocol so the local path
        # enforces exactly the same strict, bounded schema as a remote helper.
        request = decode_request(encode_request(request))
        response = run_request(
            request,
            executable=self._resolve(),
            argv=definition.build_argv(normalized),
            cwd=self._cwd if self._cwd is not None else Path.cwd(),
            environment=self._environment_or_default(),
        )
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

    def reconcile(self, target: InfrastructureTarget, operation_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Observe whether an interrupted operation's effect is present.

        The local adapter reports an unknown effect for now, so the control
        plane keeps an interrupted plan interrupted instead of replaying it.
        Provider adapters in later slices add a bounded read-only inspection.
        """
        normalize_operation(operation_id, self.provider, arguments)
        return {"effect_observed": None, "operation_id": operation_id}