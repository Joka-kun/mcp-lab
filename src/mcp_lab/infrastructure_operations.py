"""Typed infrastructure operation catalogue and fixed Docker argv builders."""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Protocol

if TYPE_CHECKING:
    # Annotation-only use (Protocol signatures); keeps the runtime import
    # graph acyclic — infrastructure_state reaches this module lazily.
    from mcp_lab.infrastructure_state import InfrastructureTarget

_CONTAINER_ID = re.compile(r"[0-9a-f]{64}\Z")
_RESOURCE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_IMAGE_REF = re.compile(
    r"(?:[A-Za-z0-9.-]+(?::[0-9]{1,5})?/)?"
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?(?:@sha256:[0-9a-f]{64})?\Z"
)


@dataclass(frozen=True, slots=True)
class OperationDefinition:
    id: str
    provider: str
    risk: str
    argument_names: tuple[str, ...]
    resource_argument: str | None
    timeout_seconds: float
    max_output_bytes: int
    cancellation_supported: bool
    build_argv: Callable[[dict[str, Any]], list[str]]


class InfrastructureAdapter(Protocol):
    """Provider adapter boundary: typed requests only, never command strings."""

    provider: str

    def execute(self, target: InfrastructureTarget, operation_id: str, arguments: dict[str, Any]) -> dict[str, Any]: ...

    def reconcile(self, target: InfrastructureTarget, operation_id: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


class InfrastructureOperationError(ValueError):
    """An operation ID, provider or typed argument is unsupported or invalid."""


def _container_id(arguments: dict[str, Any]) -> str:
    value = arguments.get("container_id")
    if not isinstance(value, str) or not _CONTAINER_ID.fullmatch(value):
        raise InfrastructureOperationError("container_id must be a full or abbreviated hexadecimal Docker ID")
    return value


def _resource_name(arguments: dict[str, Any], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or value in {".", ".."} or not _RESOURCE_NAME.fullmatch(value):
        raise InfrastructureOperationError(f"{key} must be a safe Docker resource name")
    return value


def _image_ref(arguments: dict[str, Any]) -> str:
    value = arguments.get("image")
    if not isinstance(value, str) or not (_IMAGE_REF.fullmatch(value) or re.fullmatch(r"sha256:[0-9a-f]{64}", value)):
        raise InfrastructureOperationError("image must be a valid bounded image reference")
    return value


def _tail(arguments: dict[str, Any]) -> int:
    value = arguments.get("tail", 100)
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 2000:
        raise InfrastructureOperationError("tail must be an integer from 1 through 2000")
    return value


def _simple_container(action: str, risk: str) -> OperationDefinition:
    return OperationDefinition(
        id=f"docker.container.{action}", provider="docker", risk=risk,
        argument_names=("container_id",), resource_argument="container_id",
        timeout_seconds=20, max_output_bytes=16 * 1024, cancellation_supported=False,
        build_argv=lambda args: [action, _container_id(args)],
    )


_DEFINITIONS: dict[str, OperationDefinition] = {}


def _add(definition: OperationDefinition) -> None:
    if definition.id in _DEFINITIONS:
        raise RuntimeError(f"duplicate infrastructure operation: {definition.id}")
    _DEFINITIONS[definition.id] = definition


_add(OperationDefinition(
    id="docker.inventory", provider="docker", risk="read-only", argument_names=(),
    resource_argument=None, timeout_seconds=8, max_output_bytes=512 * 1024,
    cancellation_supported=True,
    build_argv=lambda args: ["ps", "--all", "--no-trunc", "--format", "{{.ID}}\\t{{.Image}}\\t{{.Names}}\\t{{.State}}\\t{{.Status}}\\t{{.Ports}}"],
))
_add(OperationDefinition(
    id="docker.privilege", provider="docker", risk="read-only", argument_names=(),
    resource_argument=None, timeout_seconds=8, max_output_bytes=16 * 1024,
    cancellation_supported=True,
    build_argv=lambda args: ["info", "--format", "{{.ServerVersion}}\\t{{.OperatingSystem}}\\t{{.Architecture}}\\t{{.DockerRootDir}}\\t{{.CgroupDriver}}\\t{{.CgroupVersion}}\\t{{json .SecurityOptions}}"],
))
_add(OperationDefinition(
    id="docker.container.inspect", provider="docker", risk="read-only", argument_names=("container_id",),
    resource_argument="container_id", timeout_seconds=8, max_output_bytes=32 * 1024,
    cancellation_supported=True,
    build_argv=lambda args: ["inspect", "--format", "{{.Id}}\\t{{.Image}}\\t{{.Name}}\\t{{.State.Status}}\\t{{.RestartCount}}", _container_id(args)],
))
_add(OperationDefinition(
    id="docker.container.logs", provider="docker", risk="read-only", argument_names=("container_id", "tail"),
    resource_argument="container_id", timeout_seconds=8, max_output_bytes=64 * 1024,
    cancellation_supported=True,
    build_argv=lambda args: ["logs", "--timestamps", "--tail", str(_tail(args)), _container_id(args)],
))
_add(OperationDefinition(
    id="docker.container.stats", provider="docker", risk="read-only", argument_names=("container_id",),
    resource_argument="container_id", timeout_seconds=8, max_output_bytes=16 * 1024,
    cancellation_supported=True,
    build_argv=lambda args: ["stats", "--no-stream", "--format", "{{.ID}}\\t{{.CPUPerc}}\\t{{.MemUsage}}\\t{{.MemPerc}}\\t{{.NetIO}}\\t{{.BlockIO}}", _container_id(args)],
))

for _action in ("start", "stop", "restart", "pause", "unpause"):
    _add(_simple_container(_action, "change"))

_add(OperationDefinition(
    id="docker.container.remove", provider="docker", risk="destructive", argument_names=("container_id",),
    resource_argument="container_id", timeout_seconds=20, max_output_bytes=16 * 1024,
    cancellation_supported=False,
    build_argv=lambda args: ["rm", _container_id(args)],
))
_add(OperationDefinition(
    id="docker.images.list", provider="docker", risk="read-only", argument_names=(), resource_argument=None,
    timeout_seconds=10, max_output_bytes=128 * 1024, cancellation_supported=True,
    build_argv=lambda args: ["images", "--digests", "--format", "{{.ID}}\\t{{.Repository}}\\t{{.Tag}}\\t{{.Size}}"],
))
_add(OperationDefinition(
    id="docker.image.pull", provider="docker", risk="change", argument_names=("image",),
    resource_argument="image", timeout_seconds=300, max_output_bytes=64 * 1024, cancellation_supported=False,
    build_argv=lambda args: ["pull", _image_ref(args)],
))
_add(OperationDefinition(
    id="docker.image.remove", provider="docker", risk="destructive", argument_names=("image",),
    resource_argument="image", timeout_seconds=30, max_output_bytes=16 * 1024, cancellation_supported=False,
    build_argv=lambda args: ["image", "rm", _image_ref(args)],
))
_add(OperationDefinition(
    id="docker.networks.list", provider="docker", risk="read-only", argument_names=(), resource_argument=None,
    timeout_seconds=10, max_output_bytes=128 * 1024, cancellation_supported=True,
    build_argv=lambda args: ["network", "ls", "--no-trunc", "--format", "{{.ID}}\\t{{.Name}}\\t{{.Driver}}\\t{{.Scope}}\\t{{.IPv6}}"],
))
_add(OperationDefinition(
    id="docker.network.remove", provider="docker", risk="destructive", argument_names=("network",),
    resource_argument="network", timeout_seconds=30, max_output_bytes=16 * 1024, cancellation_supported=False,
    build_argv=lambda args: ["network", "rm", _resource_name(args, "network")],
))
_add(OperationDefinition(
    id="docker.volumes.list", provider="docker", risk="read-only", argument_names=(), resource_argument=None,
    timeout_seconds=10, max_output_bytes=128 * 1024, cancellation_supported=True,
    build_argv=lambda args: ["volume", "ls", "--format", "{{.Name}}\\t{{.Driver}}\\t{{.Scope}}"],
))
_add(OperationDefinition(
    id="docker.volume.remove", provider="docker", risk="critical", argument_names=("volume",),
    resource_argument="volume", timeout_seconds=30, max_output_bytes=16 * 1024, cancellation_supported=False,
    build_argv=lambda args: ["volume", "rm", _resource_name(args, "volume")],
))


_PROJECT_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")


def _project_ref(arguments: dict[str, Any]) -> str:
    value = arguments.get("project")
    if not isinstance(value, str) or not _PROJECT_REF.fullmatch(value):
        raise InfrastructureOperationError("project must be a registered project reference")
    return value


def _compose_build(command: list[str]):
    def build(args: dict[str, Any]) -> list[str]:
        _project_ref(args)
        return ["compose", *command]
    return build


_add(OperationDefinition(
    id="compose.config", provider="compose", risk="read-only", argument_names=("project",),
    resource_argument="project", timeout_seconds=20, max_output_bytes=256 * 1024,
    cancellation_supported=True, build_argv=_compose_build(["config"]),
))
_add(OperationDefinition(
    id="compose.ps", provider="compose", risk="read-only", argument_names=("project",),
    resource_argument="project", timeout_seconds=15, max_output_bytes=64 * 1024,
    cancellation_supported=True, build_argv=_compose_build(["ps", "--all", "--format", "json"]),
))
_add(OperationDefinition(
    id="compose.up", provider="compose", risk="change", argument_names=("project",),
    resource_argument="project", timeout_seconds=180, max_output_bytes=64 * 1024,
    cancellation_supported=False, build_argv=_compose_build(["up", "-d"]),
))
_add(OperationDefinition(
    id="compose.restart", provider="compose", risk="change", argument_names=("project",),
    resource_argument="project", timeout_seconds=120, max_output_bytes=64 * 1024,
    cancellation_supported=False, build_argv=_compose_build(["restart"]),
))
_add(OperationDefinition(
    id="compose.stop", provider="compose", risk="change", argument_names=("project",),
    resource_argument="project", timeout_seconds=60, max_output_bytes=32 * 1024,
    cancellation_supported=False, build_argv=_compose_build(["stop"]),
))
_add(OperationDefinition(
    id="compose.down", provider="compose", risk="destructive", argument_names=("project",),
    resource_argument="project", timeout_seconds=90, max_output_bytes=64 * 1024,
    cancellation_supported=False, build_argv=_compose_build(["down"]),
))
_add(OperationDefinition(
    id="compose.pull", provider="compose", risk="change", argument_names=("project",),
    resource_argument="project", timeout_seconds=300, max_output_bytes=64 * 1024,
    cancellation_supported=False, build_argv=_compose_build(["pull"]),
))


def _linux_limit(arguments: dict[str, Any]) -> int:
    value = arguments.get("limit", 100)
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 1000:
        raise InfrastructureOperationError("limit must be an integer from 1 through 1000")
    return value


def _linux_fixed(command: list[str]):
    def build(args: dict[str, Any]) -> list[str]:
        return list(command)
    return build


def _linux_processes_build(args: dict[str, Any]) -> list[str]:
    _linux_limit(args)
    return ["ps", "-eo", "pid,ppid,user,pcpu,pmem,etime,comm", "--no-headers"]


def _linux_services_build(args: dict[str, Any]) -> list[str]:
    _linux_limit(args)
    return ["systemctl", "list-units", "--type=service", "--all", "--no-pager", "--plain", "--full"]


def _linux_journal_build(args: dict[str, Any]) -> list[str]:
    return ["journalctl", "--no-pager", "--output=short", "--reverse", "-n", str(_linux_limit(args))]


_add(OperationDefinition(
    id="linux.host", provider="linux", risk="read-only", argument_names=(),
    resource_argument=None, timeout_seconds=10, max_output_bytes=32 * 1024,
    cancellation_supported=True, build_argv=_linux_fixed(["uname", "-a"]),
))
_add(OperationDefinition(
    id="linux.modules", provider="linux", risk="read-only", argument_names=(),
    resource_argument=None, timeout_seconds=10, max_output_bytes=64 * 1024,
    cancellation_supported=True, build_argv=_linux_fixed(["cat", "/proc/modules"]),
))
_add(OperationDefinition(
    id="linux.processes", provider="linux", risk="read-only", argument_names=("limit",),
    resource_argument=None, timeout_seconds=10, max_output_bytes=128 * 1024,
    cancellation_supported=True, build_argv=_linux_processes_build,
))
_add(OperationDefinition(
    id="linux.services", provider="linux", risk="read-only", argument_names=("limit",),
    resource_argument=None, timeout_seconds=15, max_output_bytes=128 * 1024,
    cancellation_supported=True, build_argv=_linux_services_build,
))
_add(OperationDefinition(
    id="linux.journal", provider="linux", risk="read-only", argument_names=("limit",),
    resource_argument=None, timeout_seconds=15, max_output_bytes=128 * 1024,
    cancellation_supported=True, build_argv=_linux_journal_build,
))
_add(OperationDefinition(
    id="linux.filesystem", provider="linux", risk="read-only", argument_names=(),
    resource_argument=None, timeout_seconds=10, max_output_bytes=64 * 1024,
    cancellation_supported=True, build_argv=_linux_fixed(["df", "-hTP"]),
))

_LINUX_UNIT = re.compile(r"[A-Za-z0-9_@:.\-]{1,255}\.(?:service|timer|socket|target|path|mount|slice)\Z")


def _linux_unit(arguments: dict[str, Any]) -> str:
    value = arguments.get("unit")
    if not isinstance(value, str) or not _LINUX_UNIT.fullmatch(value):
        raise InfrastructureOperationError(
            "unit must be a systemd unit name ending in .service, .timer, .socket, "
            ".target, .path, .mount or .slice"
        )
    return value


def _linux_service_build(action: str):
    def build(args: dict[str, Any]) -> list[str]:
        return ["systemctl", action, _linux_unit(args)]
    return build


def _linux_service_status_build(args: dict[str, Any]) -> list[str]:
    return [
        "systemctl", "show", _linux_unit(args),
        "--property=ActiveState", "--property=SubState", "--property=UnitFileState",
        "--no-pager",
    ]


for _action in ("start", "stop", "restart", "enable", "disable"):
    _add(OperationDefinition(
        id=f"linux.service.{_action}", provider="linux", risk="change", argument_names=("unit",),
        resource_argument="unit", timeout_seconds=30, max_output_bytes=16 * 1024,
        cancellation_supported=False, build_argv=_linux_service_build(_action),
    ))

_add(OperationDefinition(
    id="linux.service.status", provider="linux", risk="read-only", argument_names=("unit",),
    resource_argument="unit", timeout_seconds=10, max_output_bytes=16 * 1024,
    cancellation_supported=True, build_argv=_linux_service_status_build,
))

_NETWORK_ADDRESS = re.compile(
    r"(?:\d{1,3}(?:\.\d{1,3}){3}"
    r"|[0-9A-Fa-f:]{2,45}"
    r"|[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*)\Z"
)
_NETWORK_CIDR = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}/\d{1,2}\Z")
_NETWORK_INTERFACE = re.compile(r"[A-Za-z0-9]{1,15}\Z")


def _network_address(arguments: dict[str, Any], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not _NETWORK_ADDRESS.fullmatch(value):
        raise InfrastructureOperationError(
            f"{key} must be one literal IPv4/IPv6 address or hostname; ranges and lists are rejected"
        )
    if ":" in value:
        try:
            ipaddress.ip_address(value)
        except ValueError as exc:
            raise InfrastructureOperationError(
                f"{key} must be one literal IPv4/IPv6 address or hostname"
            ) from exc
    elif value.count(".") == 3 and value.replace(".", "").isdigit():
        if any(int(part) > 255 for part in value.split(".")):
            raise InfrastructureOperationError(
                f"{key} must be one literal IPv4/IPv6 address or hostname"
            )
    return value


def _network_cidr(arguments: dict[str, Any], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not _NETWORK_CIDR.fullmatch(value):
        raise InfrastructureOperationError(f"{key} must be an IPv4 CIDR prefix")
    try:
        network = ipaddress.ip_network(value, strict=False)
    except ValueError as exc:
        raise InfrastructureOperationError(f"{key} must be an IPv4 CIDR prefix") from exc
    if network.prefixlen > 32:
        raise InfrastructureOperationError(f"{key} must be an IPv4 CIDR prefix")
    return value


def _network_device(arguments: dict[str, Any]) -> str | None:
    value = arguments.get("device")
    if value is None:
        return None
    if not isinstance(value, str) or not _NETWORK_INTERFACE.fullmatch(value):
        raise InfrastructureOperationError("device must be a bounded interface name")
    return value


def _network_route_add_build(args: dict[str, Any]) -> list[str]:
    destination = _network_cidr(args, "destination")
    gateway = _network_address(args, "gateway")
    argv = ["ip", "route", "add", destination, "via", gateway]
    device = _network_device(args)
    if device is not None:
        argv.extend(["dev", device])
    return argv


_add(OperationDefinition(
    id="network.interfaces", provider="network", risk="read-only", argument_names=(),
    resource_argument=None, timeout_seconds=10, max_output_bytes=64 * 1024,
    cancellation_supported=True, build_argv=_linux_fixed(["ip", "-o", "addr", "show"]),
))
_add(OperationDefinition(
    id="network.routes", provider="network", risk="read-only", argument_names=(),
    resource_argument=None, timeout_seconds=10, max_output_bytes=64 * 1024,
    cancellation_supported=True, build_argv=_linux_fixed(["ip", "-o", "route", "show"]),
))
_add(OperationDefinition(
    id="network.dns", provider="network", risk="read-only", argument_names=(),
    resource_argument=None, timeout_seconds=10, max_output_bytes=16 * 1024,
    cancellation_supported=True, build_argv=_linux_fixed(["cat", "/etc/resolv.conf"]),
))
_add(OperationDefinition(
    id="network.connectivity", provider="network", risk="read-only", argument_names=("address",),
    resource_argument="address", timeout_seconds=15, max_output_bytes=16 * 1024,
    cancellation_supported=False,
    build_argv=lambda args: ["ping", "-c", "1", "-W", "3", _network_address(args, "address")],
))
_add(OperationDefinition(
    id="network.route.add", provider="network", risk="critical", argument_names=("destination", "gateway", "device"),
    resource_argument="destination", timeout_seconds=20, max_output_bytes=16 * 1024,
    cancellation_supported=False, build_argv=_network_route_add_build,
))
_add(OperationDefinition(
    id="network.route.show", provider="network", risk="read-only", argument_names=("destination",),
    resource_argument="destination", timeout_seconds=10, max_output_bytes=16 * 1024,
    cancellation_supported=True,
    build_argv=lambda args: ["ip", "-o", "route", "show", _network_cidr(args, "destination")],
))
_add(OperationDefinition(
    id="network.route.del", provider="network", risk="change", argument_names=("destination",),
    resource_argument="destination", timeout_seconds=20, max_output_bytes=16 * 1024,
    cancellation_supported=False,
    build_argv=lambda args: ["ip", "route", "del", _network_cidr(args, "destination")],
))


def operation_definition(operation_id: str) -> OperationDefinition:
    if not isinstance(operation_id, str) or operation_id not in _DEFINITIONS:
        raise InfrastructureOperationError("infrastructure operation is not registered")
    return _DEFINITIONS[operation_id]


def normalize_operation(
    operation_id: str,
    provider: str,
    arguments: dict[str, Any] | None = None,
) -> tuple[OperationDefinition, dict[str, Any], str]:
    """Validate typed operation input and return its lock scope; no process is started."""
    definition = operation_definition(operation_id)
    if provider != definition.provider:
        raise InfrastructureOperationError("operation is not supported by this target provider")
    values = {} if arguments is None else arguments
    if not isinstance(values, dict):
        raise InfrastructureOperationError("operation arguments must be an object")
    if set(values) - set(definition.argument_names):
        raise InfrastructureOperationError("operation contains an undeclared argument")
    argv = definition.build_argv(values)
    if not isinstance(argv, list) or not argv or any(not isinstance(value, str) for value in argv):
        raise RuntimeError("operation builder returned an invalid argv")
    if definition.resource_argument:
        scope = values.get(definition.resource_argument)
        if operation_id.startswith("docker.container."):
            scope = _container_id({"container_id": scope})
            resource_key = f"container/{scope}"
        elif operation_id.startswith("docker.image."):
            scope = _image_ref({"image": scope})
            resource_key = f"image/{scope}"
        elif operation_id.startswith("docker.network."):
            scope = _resource_name({"network": scope}, "network")
            resource_key = f"network/{scope}"
        elif operation_id.startswith("docker.volume."):
            scope = _resource_name({"volume": scope}, "volume")
            resource_key = f"volume/{scope}"
        elif operation_id.startswith("linux.service."):
            scope = _linux_unit({"unit": scope})
            resource_key = f"linux/service/{scope}"
        else:
            resource_key = f"{definition.provider}/{scope}"
    else:
        resource_key = f"{definition.provider}/*"
    normalized = {key: values[key] for key in definition.argument_names if key in values}
    if operation_id == "docker.container.logs":
        normalized.setdefault("tail", 100)
    return definition, normalized, resource_key


def operation_catalog(provider: str | None = None) -> list[OperationDefinition]:
    if provider is not None and (not isinstance(provider, str) or provider not in {"docker", "compose", "linux", "network"}):
        raise InfrastructureOperationError("provider is invalid")
    return [definition for definition in _DEFINITIONS.values() if provider is None or definition.provider == provider]
