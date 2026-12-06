"""Docker provider adapter: bounded typed inventory over the executor protocol.

The adapter runs the pinned Docker operation catalogue through a base executor
adapter (a local fixed-argv adapter or a remote OpenSSH adapter) and parses the
bounded tab-separated stdout into typed records. Every list is capped, every
field is length- and control-character-checked, and no labels, secrets or
environment values are returned. Lifecycle operations return a bounded outcome
instead of a parsed inventory.
"""
from __future__ import annotations

from typing import Any, Callable

from mcp_lab.infrastructure_operations import (
    InfrastructureOperationError,
    operation_definition,
)
from mcp_lab.infrastructure_state import InfrastructureTarget

_MAX_CONTAINERS = 512
_MAX_IMAGES = 256
_MAX_NETWORKS = 256
_MAX_VOLUMES = 256
_MAX_LOG_BYTES = 64 * 1024
_FIELD_LIMITS = {
    "id": 128,
    "image": 256,
    "name": 256,
    "state": 64,
    "status": 256,
    "ports": 512,
    "repository": 256,
    "tag": 128,
    "size": 64,
    "driver": 64,
    "scope": 32,
    "ipv6": 8,
    "cpu": 32,
    "mem_usage": 64,
    "mem_perc": 32,
    "net_io": 64,
    "block_io": 64,
    "restart_count": 16,
}


class DockerAdapterError(InfrastructureOperationError):
    """A Docker operation returned output that violates its bounded schema."""


def _field(value: str, key: str) -> str:
    limit = _FIELD_LIMITS.get(key, 256)
    cleaned = value.strip()
    if len(cleaned) > limit:
        raise DockerAdapterError(f"docker {key} exceeds {limit} characters")
    if any(ord(char) < 32 and char != "\t" for char in cleaned):
        raise DockerAdapterError(f"docker {key} contains a control character")
    return cleaned


def _rows(stdout: str, column_count: int) -> list[list[str]]:
    rows = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        columns = line.split("\t")
        if len(columns) != column_count:
            raise DockerAdapterError("docker response has an unexpected column count")
        rows.append(columns)
    return rows


def _parse_containers(stdout: str) -> dict[str, Any]:
    containers = []
    for columns in _rows(stdout, 6)[:_MAX_CONTAINERS]:
        identifier, image, name, state, status, ports = columns
        containers.append(
            {
                "id": _field(identifier, "id")[:12],
                "image": _field(image, "image"),
                "name": _field(name, "name"),
                "state": _field(state, "state"),
                "status": _field(status, "status"),
                "ports": _field(ports, "ports"),
            }
        )
    return {"containers": containers, "container_count": len(containers)}


def _parse_images(stdout: str) -> dict[str, Any]:
    images = []
    for columns in _rows(stdout, 4)[:_MAX_IMAGES]:
        identifier, repository, tag, size = columns
        images.append(
            {
                "id": _field(identifier, "id")[:12],
                "repository": _field(repository, "repository"),
                "tag": _field(tag, "tag"),
                "size": _field(size, "size"),
            }
        )
    return {"images": images, "image_count": len(images)}


def _parse_networks(stdout: str) -> dict[str, Any]:
    networks = []
    for columns in _rows(stdout, 5)[:_MAX_NETWORKS]:
        identifier, name, driver, scope, ipv6 = columns
        networks.append(
            {
                "id": _field(identifier, "id")[:12],
                "name": _field(name, "name"),
                "driver": _field(driver, "driver"),
                "scope": _field(scope, "scope"),
                "ipv6": _field(ipv6, "ipv6") == "true",
            }
        )
    return {"networks": networks, "network_count": len(networks)}


def _parse_volumes(stdout: str) -> dict[str, Any]:
    volumes = []
    for columns in _rows(stdout, 3)[:_MAX_VOLUMES]:
        name, driver, scope = columns
        volumes.append(
            {
                "name": _field(name, "name"),
                "driver": _field(driver, "driver"),
                "scope": _field(scope, "scope"),
            }
        )
    return {"volumes": volumes, "volume_count": len(volumes)}


def _parse_inspect(stdout: str) -> dict[str, Any]:
    columns = _rows(stdout, 5)
    if not columns:
        raise DockerAdapterError("docker inspect returned no record")
    identifier, image, name, state, restart_count = columns[0]
    return {
        "inspect": {
            "id": _field(identifier, "id"),
            "image": _field(image, "image"),
            "name": _field(name, "name").lstrip("/"),
            "state": _field(state, "state"),
            "restart_count": int(_field(restart_count, "restart_count")),
        }
    }


def _parse_stats(stdout: str) -> dict[str, Any]:
    columns = _rows(stdout, 6)
    if not columns:
        raise DockerAdapterError("docker stats returned no record")
    identifier, cpu, mem_usage, mem_perc, net_io, block_io = columns[0]
    return {
        "stats": {
            "id": _field(identifier, "id")[:12],
            "cpu_percent": _field(cpu, "cpu"),
            "mem_usage": _field(mem_usage, "mem_usage"),
            "mem_percent": _field(mem_perc, "mem_perc"),
            "net_io": _field(net_io, "net_io"),
            "block_io": _field(block_io, "block_io"),
        }
    }


def _parse_logs(stdout: str) -> dict[str, Any]:
    text = stdout
    if len(text.encode("utf-8")) > _MAX_LOG_BYTES:
        text = text.encode("utf-8")[:_MAX_LOG_BYTES].decode("utf-8", errors="replace")
    return {"logs": text}


_PARSERS: dict[str, Callable[[str], dict[str, Any]]] = {
    "docker.inventory": _parse_containers,
    "docker.images.list": _parse_images,
    "docker.networks.list": _parse_networks,
    "docker.volumes.list": _parse_volumes,
    "docker.container.inspect": _parse_inspect,
    "docker.container.stats": _parse_stats,
    "docker.container.logs": _parse_logs,
}


class DockerAdapter:
    """Provider adapter that turns bounded Docker output into typed records."""

    provider = "docker"

    def __init__(self, base_resolver: Callable[[InfrastructureTarget], Any]) -> None:
        if not callable(base_resolver):
            raise InfrastructureOperationError("docker adapter requires a base resolver")
        self._base_resolver = base_resolver

    def _base(self, target: InfrastructureTarget) -> Any:
        base = self._base_resolver(target)
        if base is None:
            raise InfrastructureOperationError("no executor is available for this target")
        return base

    def execute(self, target: InfrastructureTarget, operation_id: str, arguments: dict) -> dict:
        operation_definition(operation_id)
        raw = self._base(target).execute(target, operation_id, arguments)
        if not isinstance(raw, dict):
            raise DockerAdapterError("executor returned an invalid result")
        parser = _PARSERS.get(operation_id)
        if parser is None:
            return {"operation_id": operation_id, "ok": raw.get("returncode", 0) == 0}
        parsed = parser(raw.get("stdout", ""))
        parsed["operation_id"] = operation_id
        return parsed

    def reconcile(self, target: InfrastructureTarget, operation_id: str, arguments: dict) -> dict:
        operation_definition(operation_id)
        return {"effect_observed": None, "operation_id": operation_id}