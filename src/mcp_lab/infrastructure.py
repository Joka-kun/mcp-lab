"""Bounded, read-only host, network and Docker observations."""
from __future__ import annotations

import ipaddress
import math
import os
import re
import shutil
import socket
import struct
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mcp_lab._process import ProcessRunnerError, run_bounded_process
from mcp_lab.diagnostics import host_snapshot

_CONTEXT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}\Z")
_CONTAINER_ID = re.compile(r"[0-9a-f]{12,64}\Z")
_DOCKER_TIMEOUT = 8.0
_MAX_DOCKER_BYTES = 512 * 1024
_MAX_CONTAINERS = 512
_MAX_NETWORKS = 256


def _read(path: Path, limit: int = 64 * 1024) -> str:
    try:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError:
        return ""
    if len(data) > limit:
        return ""
    return data.decode("ascii", errors="replace")


def _container_scope() -> bool:
    if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
        return True
    cgroup = _read(Path("/proc/1/cgroup"), 16 * 1024)
    return any(marker in cgroup for marker in ("/docker/", "/containerd/", "/kubepods/", "/libpod-"))


def _cpu_quota() -> int | None:
    fields = _read(Path("/sys/fs/cgroup/cpu.max"), 256).split()
    if len(fields) != 2 or fields[0] == "max":
        return None
    try:
        quota, period = map(int, fields)
    except ValueError:
        return None
    if quota <= 0 or period <= 0:
        return None
    return max(1, math.ceil(quota / period))


def _memory_limit() -> int | None:
    value = _read(Path("/sys/fs/cgroup/memory.max"), 256).strip()
    if value and value != "max":
        try:
            amount = int(value)
        except ValueError:
            return None
        return amount if amount > 0 else None
    for row in _read(Path("/proc/meminfo"), 16 * 1024).splitlines():
        if row.startswith("MemTotal:"):
            try:
                return int(row.split()[1]) * 1024
            except (IndexError, ValueError):
                return None
    return None


def _interfaces() -> list[dict[str, Any]]:
    rows = []
    try:
        names = socket.if_nameindex()
    except OSError:
        return rows
    try:
        import fcntl

        ioctl_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except (ImportError, OSError):
        ioctl_socket = None
    ipv6_by_name: dict[str, list[str]] = {}
    for row in _read(Path("/proc/net/if_inet6"), 64 * 1024).splitlines():
        columns = row.split()
        if len(columns) != 6:
            continue
        try:
            address = ipaddress.IPv6Address(bytes.fromhex(columns[0]))
        except (ValueError, ipaddress.AddressValueError):
            continue
        if not address.is_unspecified and not address.is_loopback:
            ipv6_by_name.setdefault(columns[5], []).append(str(address))
    for index, name in names[:64]:
        if not name or len(name) > 64 or any(ord(char) < 33 for char in name):
            continue
        base = Path("/sys/class/net") / name
        state = _read(base / "operstate", 128).strip()
        ipv4 = []
        if ioctl_socket is not None:
            try:
                request = struct.pack("256s", name.encode("ascii")[:15])
                response = fcntl.ioctl(ioctl_socket.fileno(), 0x8915, request)
                ipv4.append(socket.inet_ntoa(response[20:24]))
            except (OSError, UnicodeEncodeError, struct.error):
                pass
        rows.append(
            {
                "name": name,
                "index": index,
                "state": state or "unknown",
                "ipv4_addresses": ipv4,
                "ipv6_addresses": ipv6_by_name.get(name, [])[:16],
            }
        )
    if ioctl_socket is not None:
        ioctl_socket.close()
    return rows


def _default_routes() -> list[dict[str, str]]:
    routes = []
    for row in _read(Path("/proc/net/route"), 64 * 1024).splitlines()[1:]:
        columns = row.split()
        if len(columns) < 8 or columns[1] != "00000000":
            continue
        try:
            flags = int(columns[3], 16)
            gateway = socket.inet_ntoa(struct.pack("<I", int(columns[2], 16)))
        except (OSError, ValueError, struct.error):
            continue
        if flags & 1:
            routes.append({"interface": columns[0][:64], "gateway": gateway})
            if len(routes) == 16:
                break
    return routes


def host_network_snapshot() -> dict[str, Any]:
    """Return fixed facts about the current process namespace, never probe targets."""
    result = host_snapshot()
    containerized = _container_scope()
    cpu_quota = _cpu_quota()
    result.update(
        {
            "execution_scope": "container" if containerized else "unknown",
            "memory_limit_bytes": _memory_limit(),
            "effective_cpu_count": cpu_quota or result["logical_cpu_count"],
            "network": {
                "interfaces": _interfaces(),
                "default_ipv4_routes": _default_routes(),
            },
        }
    )
    return result


def _process_environment() -> dict[str, str]:
    environment = {
        "PATH": os.defpath,
        "HOME": str(Path.home()),
        "LC_ALL": "C.UTF-8",
    }
    docker_config = os.environ.get("DOCKER_CONFIG")
    if docker_config and Path(docker_config).is_absolute():
        environment["DOCKER_CONFIG"] = docker_config
    agent_socket = os.environ.get("SSH_AUTH_SOCK")
    if agent_socket and Path(agent_socket).is_absolute() and Path(agent_socket).exists():
        environment["SSH_AUTH_SOCK"] = agent_socket
    return environment


def _docker_context_endpoint(binary: str, context: str) -> str | None:
    try:
        result = run_bounded_process(
            [binary, "context", "inspect", "--format", "{{json .Endpoints.docker}}", context],
            cwd=Path.cwd(),
            environment=_process_environment(),
            timeout_seconds=_DOCKER_TIMEOUT,
            max_total_output_bytes=16 * 1024,
        )
    except (OSError, ProcessRunnerError):
        return None
    if result.returncode:
        return None
    import json

    try:
        payload = json.loads(result.stdout)
    except (TypeError, ValueError):
        return None
    endpoint = payload.get("Host") if isinstance(payload, dict) else None
    if not isinstance(endpoint, str) or len(endpoint) > 512:
        return None
    try:
        parsed = urlsplit(endpoint)
        hostname = parsed.hostname
        port = parsed.port
        username = parsed.username
        password = parsed.password
    except ValueError:
        return None
    if (
        parsed.scheme != "ssh"
        or not hostname
        or (username is not None and not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", username))
        or password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        return None
    try:
        ipaddress.ip_address(hostname)
        valid_host = True
    except ValueError:
        valid_host = bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,253}", hostname))
    if not valid_host or (port is not None and not 1 <= port <= 65535):
        return None
    return endpoint


def _unavailable(reason: str) -> dict[str, Any]:
    return {
        "status": "unavailable",
        "reason": reason,
        "container_count": 0,
        "containers": [],
        "network_count": 0,
        "networks": [],
    }

def configured_docker_contexts() -> dict[str, Any]:
    """List only operator-configured context names; never discover Docker hosts."""
    raw = os.environ.get("MCP_LAB_DOCKER_CONTEXTS")
    if raw is None:
        raw = os.environ.get("MCP_LAB_DOCKER_CONTEXT", "")
    contexts = [item.strip() for item in raw.split(",") if item.strip()]
    if any(not _CONTEXT_NAME.fullmatch(item) for item in contexts) or len(set(contexts)) != len(contexts):
        return {"status": "unavailable", "reason": "ssh_context_configuration_invalid", "contexts": []}
    if not contexts:
        return {"status": "unavailable", "reason": "ssh_context_not_configured", "contexts": []}
    return {"status": "available", "contexts": contexts}


def _run_docker(binary: str, context: str, args: list[str], max_output: int) -> str | None:
    try:
        result = run_bounded_process(
            [binary, "--context", context, *args],
            cwd=Path.cwd(),
            environment=_process_environment(),
            timeout_seconds=_DOCKER_TIMEOUT,
            max_total_output_bytes=max_output,
        )
    except (OSError, ProcessRunnerError):
        return None
    return result.stdout if result.returncode == 0 else None


def docker_inventory(context_name: str | None = None) -> dict[str, Any]:
    """Read bounded host, container and network inventory via one configured SSH context."""
    configured = configured_docker_contexts()
    contexts = configured["contexts"]
    if context_name is None:
        if len(contexts) != 1:
            reason = configured["reason"] if configured["status"] != "available" else "ssh_context_required"
            return _unavailable(reason)
        context = contexts[0]
    else:
        if context_name not in contexts:
            return _unavailable("ssh_context_not_configured")
        context = context_name
    binary = shutil.which("docker", path=os.defpath)
    if not binary:
        return _unavailable("docker_cli_missing")
    if not _docker_context_endpoint(binary, context):
        return _unavailable("ssh_context_unavailable_or_invalid")

    host_template = "{{.ServerVersion}}\\t{{.OperatingSystem}}\\t{{.Architecture}}\\t{{.NCPU}}\\t{{.MemTotal}}"
    host_output = _run_docker(binary, context, ["info", "--format", host_template], 16 * 1024)
    if host_output is None:
        return _unavailable("ssh_context_unavailable")
    host_fields = host_output.strip().split("\t")
    if len(host_fields) != 5:
        return _unavailable("docker_response_invalid")
    if any(len(value) > limit or any(ord(char) < 32 for char in value) for value, limit in zip(host_fields[:3], (64, 128, 64))):
        return _unavailable("docker_response_invalid")
    try:
        cpu_count, memory_bytes = int(host_fields[3]), int(host_fields[4])
    except ValueError:
        return _unavailable("docker_response_invalid")
    if cpu_count <= 0 or memory_bytes < 0:
        return _unavailable("docker_response_invalid")

    container_template = "{{.ID}}\\t{{.Image}}\\t{{.Names}}\\t{{.State}}\\t{{.Status}}\\t{{.Ports}}"
    container_output = _run_docker(
        binary,
        context,
        ["ps", "--all", "--no-trunc", "--format", container_template],
        _MAX_DOCKER_BYTES,
    )
    if container_output is None:
        return _unavailable("ssh_context_unavailable")

    containers = []
    for row in container_output.splitlines():
        fields = row.split("\t")
        if len(fields) != 6 or not _CONTAINER_ID.fullmatch(fields[0]):
            return _unavailable("docker_response_invalid")
        identifier, image, name, state, status, ports = fields
        values = (image, name, state, status, ports)
        if any(len(value) > limit or any(ord(char) < 32 for char in value) for value, limit in zip(values, (256, 128, 32, 256, 512))):
            return _unavailable("docker_response_invalid")
        containers.append(
            {
                "id": identifier[:12],
                "image": image,
                "name": name,
                "state": state,
                "status": status,
                "ports": ports,
            }
        )
        if len(containers) > _MAX_CONTAINERS:
            return _unavailable("docker_response_too_large")
    network_template = "{{.ID}}\\t{{.Name}}\\t{{.Driver}}\\t{{.Scope}}\\t{{.IPv6}}"
    network_output = _run_docker(
        binary,
        context,
        ["network", "ls", "--no-trunc", "--format", network_template],
        128 * 1024,
    )
    if network_output is None:
        return _unavailable("ssh_context_unavailable")
    networks = []
    for row in network_output.splitlines():
        fields = row.split("\t")
        if len(fields) != 5 or not _CONTAINER_ID.fullmatch(fields[0]) or fields[4] not in {"true", "false"}:
            return _unavailable("docker_response_invalid")
        identifier, name, driver, scope, ipv6 = fields
        if any(len(value) > limit or any(ord(char) < 32 for char in value) for value, limit in zip((name, driver, scope), (128, 64, 32))):
            return _unavailable("docker_response_invalid")
        networks.append({"id": identifier[:12], "name": name, "driver": driver, "scope": scope, "ipv6": ipv6 == "true"})
        if len(networks) > _MAX_NETWORKS:
            return _unavailable("docker_response_too_large")

    return {
        "status": "available",
        "context": context,
        "host": {
            "server_version": host_fields[0][:64],
            "operating_system": host_fields[1][:128],
            "architecture": host_fields[2][:64],
            "cpu_count": cpu_count,
            "memory_bytes": memory_bytes,
        },
        "container_count": len(containers),
        "containers": containers,
        "network_count": len(networks),
        "networks": networks,
    }
