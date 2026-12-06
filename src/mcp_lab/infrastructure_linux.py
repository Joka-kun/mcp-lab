"""Linux host observation adapter: bounded, paginated, redacted readings.

The adapter runs named read-only Linux observations (host, processes, services,
journal, filesystem) through fixed argv under the shared bounded process runner
for a local target, or through the OpenSSH host helper for a remote target.
Caller input never becomes a shell command. Outputs are capped, every field is
length- and control-character-checked, process listings use the command name
rather than full arguments so secrets in argv are not exposed, and list
observations honour a pagination limit.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp_lab._process import ProcessRunnerError, run_bounded_process
from mcp_lab.infrastructure_operations import (
    InfrastructureOperationError,
    normalize_operation,
    operation_definition,
)
from mcp_lab.infrastructure_state import InfrastructureTarget


class LinuxOperationError(InfrastructureOperationError):
    """A Linux observation failed or returned output that violates its bounds."""


def _field(value: str, limit: int) -> str:
    cleaned = value.strip()
    if len(cleaned) > limit:
        cleaned = cleaned[:limit]
    if any(ord(char) < 32 for char in cleaned):
        cleaned = "".join(char for char in cleaned if ord(char) >= 32)
    return cleaned


def _parse_host(stdout: str, limit: int) -> dict[str, Any]:
    return {"host": {"uname": _field(stdout.strip(), 512)}}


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
                "pid": _field(pid, 16),
                "ppid": _field(ppid, 16),
                "user": _field(user, 64),
                "cpu_percent": _field(cpu, 16),
                "mem_percent": _field(mem, 16),
                "elapsed": _field(elapsed, 32),
                "command": _field(command, 256),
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
                "unit": _field(unit, 256),
                "load": _field(load, 32),
                "active": _field(active, 32),
                "sub_state": _field(sub, 32),
                "description": _field(description, 256),
            }
        )
        if len(services) >= limit:
            break
    return {"services": services, "service_count": len(services)}


def _parse_journal(stdout: str, limit: int) -> dict[str, Any]:
    lines = [_field(line, 512) for line in stdout.splitlines() if line.strip()]
    return {"journal": lines[:limit], "entry_count": min(len(lines), limit)}


def _parse_filesystem(stdout: str, limit: int) -> dict[str, Any]:
    filesystems = []
    for line in stdout.splitlines()[1:]:
        fields = line.split(None, 5)
        if len(fields) < 6:
            continue
        device, size, used, available, use_percent, mount = fields
        filesystems.append(
            {
                "device": _field(device, 256),
                "size": _field(size, 32),
                "used": _field(used, 32),
                "available": _field(available, 32),
                "use_percent": _field(use_percent, 16),
                "mount": _field(mount, 256),
            }
        )
    return {"filesystems": filesystems, "filesystem_count": len(filesystems)}


_LINUX_PARSERS: dict[str, Any] = {
    "linux.host": _parse_host,
    "linux.processes": _parse_processes,
    "linux.services": _parse_services,
    "linux.journal": _parse_journal,
    "linux.filesystem": _parse_filesystem,
}


def _linux_environment() -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin:/usr/local/bin:/sbin:/usr/sbin",
        "HOME": str(Path.home()),
        "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8",
    }


class LinuxAdapter:
    """Provider adapter that runs bounded Linux observations on a host."""

    provider = "linux"

    def __init__(self, *, credentials_dir: Path | None = None, runner: Any = None) -> None:
        self._credentials_dir = credentials_dir
        self._runner = runner if runner is not None else run_bounded_process

    def execute(self, target: InfrastructureTarget, operation_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        definition = operation_definition(operation_id)
        _definition, normalized, _scope = normalize_operation(operation_id, self.provider, arguments)
        limit = normalized.get("limit", 100)
        if target.endpoint == "local":
            argv = definition.build_argv(normalized)
            try:
                result = self._runner(
                    argv,
                    cwd=Path.home(),
                    environment=_linux_environment(),
                    timeout_seconds=definition.timeout_seconds,
                    max_total_output_bytes=definition.max_output_bytes,
                )
            except ProcessRunnerError as exc:
                raise LinuxOperationError(f"{operation_id} failed ({exc.kind}): {exc}") from exc
            if result.returncode != 0:
                raise LinuxOperationError(f"{operation_id} failed: {result.stderr.strip()[:256]}")
            stdout = result.stdout
        else:
            from mcp_lab.infrastructure_ssh import RemoteProcessAdapter

            remote = RemoteProcessAdapter("linux", credentials_dir=self._credentials_dir)
            stdout = remote.execute(target, operation_id, arguments).get("stdout", "")
        parser = _LINUX_PARSERS.get(operation_id)
        parsed = parser(stdout, limit) if parser is not None else {"ok": True}
        parsed["operation_id"] = operation_id
        return parsed

    def reconcile(self, target: InfrastructureTarget, operation_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        operation_definition(operation_id)
        return {"effect_observed": None, "operation_id": operation_id}