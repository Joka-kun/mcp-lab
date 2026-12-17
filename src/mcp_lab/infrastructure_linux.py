"""Linux host adapter: bounded observations and allowlisted service changes.

The adapter runs named read-only Linux observations (host, processes, services,
journal, filesystem) and named systemd service changes (start, stop, restart,
enable, disable, status) through fixed argv under the shared bounded process
runner for a local target, or through the OpenSSH host helper for a remote
target. Caller input never becomes a shell command; unit names are validated
against a strict systemd unit-name allowlist. Outputs are capped, every field
is length- and control-character-checked, process listings use the command name
rather than full arguments so secrets in argv are not exposed, and list
observations honour a pagination limit. Service-change reconciliation observes
the unit's real state so a restarted control plane never replays ambiguous
work.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from mcp_lab._process import ProcessRunnerError, run_bounded_process
from mcp_lab.infrastructure_operations import (
    _LINUX_UNIT,
    InfrastructureOperationError,
    normalize_operation,
    operation_definition,
)
from mcp_lab.infrastructure_runtime import bounded_field, host_environment
from mcp_lab.infrastructure_state import InfrastructureTarget


class LinuxOperationError(InfrastructureOperationError):
    """A Linux observation or service change failed or violated its bounds."""


def _parse_host(stdout: str, limit: int) -> dict[str, Any]:
    return {"host": {"uname": bounded_field(stdout.strip(), 512)}}


def _parse_modules(stdout: str, limit: int) -> dict[str, Any]:
    modules = []
    lines = stdout.splitlines()
    for line in lines[:limit]:
        fields = line.split()
        if len(fields) < 3 or not all(value.isascii() and value.isdigit() for value in fields[1:3]):
            continue
        modules.append({
            "name": bounded_field(fields[0], 128),
            "size_bytes": int(bounded_field(fields[1], 16)),
            "references": int(bounded_field(fields[2], 16)),
        })
    return {"modules": modules, "module_count": len(modules), "truncated": len(lines) > limit}


def _parse_processes(stdout: str, limit: int) -> dict[str, Any]:
    processes = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        fields = line.split(None, 6)
        if len(fields) < 7:
            continue
        pid, ppid, user, cpu, mem, elapsed, command = fields
        processes.append(
            {
                "pid": bounded_field(pid, 16),
                "ppid": bounded_field(ppid, 16),
                "user": bounded_field(user, 64),
                "cpu_percent": bounded_field(cpu, 16),
                "mem_percent": bounded_field(mem, 16),
                "elapsed": bounded_field(elapsed, 32),
                "command": bounded_field(command, 256),
            }
        )
        if len(processes) >= limit:
            break
    return {"processes": processes, "process_count": len(processes)}


def _parse_services(stdout: str, limit: int) -> dict[str, Any]:
    services = []
    for line in stdout.splitlines():
        stripped = line.strip().lstrip("●").strip()
        if not stripped or stripped.startswith("UNIT"):
            continue
        fields = stripped.split(None, 4)
        if len(fields) < 4:
            continue
        unit, load, active, sub = fields[0], fields[1], fields[2], fields[3]
        description = fields[4] if len(fields) > 4 else ""
        services.append(
            {
                "unit": bounded_field(unit, 256),
                "load": bounded_field(load, 32),
                "active": bounded_field(active, 32),
                "sub_state": bounded_field(sub, 32),
                "description": bounded_field(description, 256),
            }
        )
        if len(services) >= limit:
            break
    return {"services": services, "service_count": len(services)}


def _parse_journal(stdout: str, limit: int) -> dict[str, Any]:
    lines = []
    for line in stdout.splitlines():
        if len(lines) >= limit:
            break
        if line.strip():
            lines.append(bounded_field(line, 512))
    return {"journal": lines, "entry_count": len(lines)}


def _parse_filesystem(stdout: str, limit: int) -> dict[str, Any]:
    filesystems = []
    for line in stdout.splitlines()[1:]:
        fields = line.split(None, 6)
        if len(fields) < 7:
            continue
        device, _fs_type, size, used, available, use_percent, mount = fields
        filesystems.append(
            {
                "device": bounded_field(device, 256),
                "size": bounded_field(size, 32),
                "used": bounded_field(used, 32),
                "available": bounded_field(available, 32),
                "use_percent": bounded_field(use_percent, 16),
                "mount": bounded_field(mount, 256),
            }
        )
    return {"filesystems": filesystems, "filesystem_count": len(filesystems)}


_STATUS_PROPERTIES = {"ActiveState", "SubState", "UnitFileState"}


def parse_service_status(stdout: str) -> dict[str, str]:
    """Parse bounded ``systemctl show --property=...`` output into states."""
    values: dict[str, str] = {}
    for line in stdout.splitlines():
        key, separator, value = line.strip().partition("=")
        if separator and key in _STATUS_PROPERTIES:
            values[key.lower()] = bounded_field(value, 64)
    return {
        "active_state": values.get("activestate", ""),
        "sub_state": values.get("substate", ""),
        "unit_file_state": values.get("unitfilestate", ""),
    }


def _service_status_argv(unit: str) -> list[str]:
    return [
        "systemctl", "show", unit,
        "--property=ActiveState", "--property=SubState", "--property=UnitFileState",
        "--no-pager",
    ]


# The effect each named service change must produce, judged against the real
# observed unit state during reconciliation.
_SERVICE_EFFECTS: dict[str, Callable[[dict[str, str]], bool | None]] = {
    "linux.service.start": lambda state: state["active_state"] == "active",
    # ActiveState alone cannot distinguish a completed restart from a unit
    # that was already active before the interrupted operation.
    "linux.service.restart": lambda state: None if state["active_state"] == "active" else False,
    "linux.service.stop": lambda state: state["active_state"] == "inactive",
    "linux.service.enable": lambda state: state["unit_file_state"] == "enabled",
    "linux.service.disable": lambda state: state["unit_file_state"]
    in {"disabled", "disabled-runtime"},
}

_LINUX_PARSERS: dict[str, Any] = {
    "linux.host": _parse_host,
    "linux.modules": _parse_modules,
    "linux.processes": _parse_processes,
    "linux.services": _parse_services,
    "linux.journal": _parse_journal,
    "linux.filesystem": _parse_filesystem,
    "linux.service.status": lambda stdout, limit: parse_service_status(stdout),
}


class LinuxAdapter:
    """Provider adapter that runs bounded Linux observations and service changes.

    ``service_prefix`` is prepended to every locally executed argv; a host that
    grants service changes through a non-interactive privilege broker can pass
    e.g. ``("sudo", "-n")`` without any caller input becoming a command.
    """

    provider = "linux"

    def __init__(
        self,
        *,
        credentials_dir: Path | None = None,
        runner: Any = None,
        service_prefix: tuple[str, ...] = (),
    ) -> None:
        self._credentials_dir = credentials_dir
        self._runner = runner if runner is not None else run_bounded_process
        self._service_prefix = tuple(service_prefix)

    def _remote(self) -> Any:
        from mcp_lab.infrastructure_ssh import RemoteProcessAdapter

        return RemoteProcessAdapter("linux", credentials_dir=self._credentials_dir)

    def _run_local(self, argv: list[str], *, timeout_seconds: float, max_output_bytes: int) -> str:
        try:
            result = self._runner(
                argv,
                cwd=Path.home(),
                environment=host_environment(),
                timeout_seconds=timeout_seconds,
                max_total_output_bytes=max_output_bytes,
            )
        except ProcessRunnerError as exc:
            raise LinuxOperationError(f"linux operation failed ({exc.kind}): {exc}") from exc
        if result.returncode != 0:
            raise LinuxOperationError(f"linux operation failed: {result.stderr.strip()[:256]}")
        return result.stdout

    def execute(self, target: InfrastructureTarget, operation_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        definition = operation_definition(operation_id)
        _definition, normalized, _scope = normalize_operation(operation_id, self.provider, arguments)
        limit = normalized.get("limit", 256 if operation_id == "linux.modules" else 100)
        if target.endpoint == "local":
            argv = [*self._service_prefix, *definition.build_argv(normalized)]
            stdout = self._run_local(
                argv,
                timeout_seconds=definition.timeout_seconds,
                max_output_bytes=definition.max_output_bytes,
            )
        else:
            stdout = self._remote().execute(target, operation_id, arguments).get("stdout", "")
        parser = _LINUX_PARSERS.get(operation_id)
        parsed = parser(stdout, limit) if parser is not None else {"ok": True}
        if "unit" in normalized:
            parsed["unit"] = normalized["unit"]
        parsed["operation_id"] = operation_id
        return parsed

    def reconcile(self, target: InfrastructureTarget, operation_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        operation_definition(operation_id)
        if operation_id not in _SERVICE_EFFECTS:
            return {"effect_observed": None, "operation_id": operation_id}
        values = arguments if isinstance(arguments, dict) else {}
        unit = values.get("unit")
        if not isinstance(unit, str) or not _LINUX_UNIT.fullmatch(unit):
            raise LinuxOperationError("reconcile requires a valid systemd unit name")
        if target.endpoint == "local":
            argv = [*self._service_prefix, *_service_status_argv(unit)]
            stdout = self._run_local(argv, timeout_seconds=10, max_output_bytes=16 * 1024)
        else:
            stdout = self._remote().execute(
                target, "linux.service.status", {"unit": unit}
            ).get("stdout", "")
        state = parse_service_status(stdout)
        observed = _SERVICE_EFFECTS[operation_id](state)
        return {
            "effect_observed": observed,
            "unit": unit,
            "active_state": state["active_state"],
            "sub_state": state["sub_state"],
            "unit_file_state": state["unit_file_state"],
            "operation_id": operation_id,
        }
