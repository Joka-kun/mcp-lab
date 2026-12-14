"""Network diagnostics adapter: bounded, named checks without host scanning.

The adapter runs named read-only network observations (interfaces, routes,
DNS configuration, one-address connectivity checks) through fixed argv under
the shared bounded process runner for a local target, or through the OpenSSH
host helper for a remote target. Caller input never becomes a shell command;
addresses are single literal IPv4/IPv6 values or hostnames, so a diagnostic
probes exactly the named target and never scans a range. The one named
configuration change (``network.route.add``) is critical-class: it snapshots
the destination's routing state first, and on failure it removes a partially
applied route so the change rolls back automatically. Reconciliation observes
the routing table instead of replaying an interrupted change.
"""
from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Any

from mcp_lab._process import ProcessResult, ProcessRunnerError, run_bounded_process
from mcp_lab.infrastructure_executor import ERROR_NONZERO_EXIT
from mcp_lab.infrastructure_operations import (
    _NETWORK_CIDR,
    InfrastructureOperationError,
    normalize_operation,
    operation_definition,
)
from mcp_lab.infrastructure_runtime import bounded_field, host_environment
from mcp_lab.infrastructure_state import InfrastructureTarget


class NetworkOperationError(InfrastructureOperationError):
    """A network observation or change failed or returned output past its bounds."""


def _parse_interfaces(stdout: str, limit: int) -> dict[str, Any]:
    interfaces = []
    for line in stdout.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        index = fields[0].rstrip(":")
        name = fields[1].split("@")[0]
        family = fields[2]
        address = fields[3]
        interfaces.append(
            {
                "index": bounded_field(index, 16),
                "name": bounded_field(name, 64),
                "family": bounded_field(family, 16),
                "address": bounded_field(address, 128),
            }
        )
        if len(interfaces) >= limit:
            break
    return {"interfaces": interfaces, "interface_count": len(interfaces)}


def _parse_routes(stdout: str, limit: int) -> dict[str, Any]:
    routes = []
    for line in stdout.splitlines():
        fields = line.split()
        if not fields:
            continue
        route = {"destination": bounded_field(fields[0], 128), "via": "", "device": ""}
        for position, token in enumerate(fields[1:], start=1):
            if token == "via" and position + 1 < len(fields):
                route["via"] = bounded_field(fields[position + 1], 128)
            elif token == "dev" and position + 1 < len(fields):
                route["device"] = bounded_field(fields[position + 1], 64)
        routes.append(route)
        if len(routes) >= limit:
            break
    return {"routes": routes, "route_count": len(routes)}


def _parse_dns(stdout: str, limit: int) -> dict[str, Any]:
    nameservers: list[str] = []
    search_domains: list[str] = []
    for line in stdout.splitlines():
        if len(nameservers) >= limit and len(search_domains) >= limit:
            break
        stripped = line.strip()
        if stripped.startswith("nameserver") and len(nameservers) < limit:
            parts = stripped.split(maxsplit=2)
            if len(parts) >= 2:
                nameservers.append(bounded_field(parts[1], 128))
        elif stripped.startswith("search") and len(search_domains) < limit:
            remaining = limit - len(search_domains)
            parts = stripped.split(maxsplit=remaining + 1)
            search_domains.extend(bounded_field(part, 128) for part in parts[1:remaining + 1])
    return {
        "nameservers": nameservers,
        "search_domains": search_domains,
        "nameserver_count": len(nameservers),
    }


_NETWORK_PARSERS: dict[str, Any] = {
    "network.interfaces": _parse_interfaces,
    "network.routes": _parse_routes,
    "network.route.show": _parse_routes,
    "network.dns": _parse_dns,
}


class NetworkAdapter:
    """Provider adapter that runs bounded network diagnostics and route changes."""

    provider = "network"

    def __init__(self, *, credentials_dir: Path | None = None, runner: Any = None) -> None:
        self._credentials_dir = credentials_dir
        self._runner = runner if runner is not None else run_bounded_process

    def _remote(self) -> Any:
        from mcp_lab.infrastructure_ssh import RemoteProcessAdapter

        return RemoteProcessAdapter("network", credentials_dir=self._credentials_dir)

    def _run_local(self, argv: list[str], *, timeout_seconds: float, max_output_bytes: int) -> "ProcessResult | None":
        try:
            return self._runner(
                argv,
                cwd=Path.home(),
                environment=host_environment(),
                timeout_seconds=timeout_seconds,
                max_total_output_bytes=max_output_bytes,
            )
        except ProcessRunnerError:
            return None

    def _run_for_stdout(
        self, target: InfrastructureTarget, operation_id: str, normalized: dict[str, Any]
    ) -> str:
        definition = operation_definition(operation_id)
        if target.endpoint == "local":
            result = self._run_local(
                definition.build_argv(normalized),
                timeout_seconds=definition.timeout_seconds,
                max_output_bytes=definition.max_output_bytes,
            )
            if result is None:
                raise NetworkOperationError(f"{operation_id} could not be executed")
            if result.returncode != 0:
                raise NetworkOperationError(f"{operation_id} failed: {result.stderr.strip()[:256]}")
            return result.stdout
        payload = self._remote().execute(target, operation_id, normalized)
        if payload.get("returncode", 0) != 0:
            raise NetworkOperationError(f"{operation_id} failed on the remote host")
        return str(payload.get("stdout", ""))

    def _route_show(self, target: InfrastructureTarget, destination: str) -> str:
        return self._run_for_stdout(target, "network.route.show", {"destination": destination})

    def _exact_route_present(self, stdout: str, destination: str) -> bool:
        """Whether the output contains a route whose destination is exactly the prefix.

        The comparison does not rely on iproute2 selector semantics: a covering
        or more-specific route alone never counts as this change's effect. Both
        sides are normalized as IP networks, so a destination with host bits
        (``10.0.0.5/8``) matches the normalized route ``10.0.0.0/8`` that
        ``ip route show`` prints.
        """
        try:
            wanted = ipaddress.ip_network(destination, strict=False)
        except ValueError:
            wanted = None
        for line in stdout.splitlines():
            fields = line.split(maxsplit=1)
            if not fields:
                continue
            candidate = fields[0]
            if wanted is not None:
                try:
                    if ipaddress.ip_network(candidate, strict=False) == wanted:
                        return True
                    continue
                except ValueError:
                    pass
            if candidate == destination:
                return True
        return False

    def _connectivity(
        self, target: InfrastructureTarget, normalized: dict[str, Any]
    ) -> dict[str, Any]:
        definition = operation_definition("network.connectivity")
        address = normalized["address"]
        if target.endpoint == "local":
            result = self._run_local(
                definition.build_argv(normalized),
                timeout_seconds=definition.timeout_seconds,
                max_output_bytes=definition.max_output_bytes,
            )
            if result is None:
                return {
                    "reachable": False,
                    "address": address,
                    "reason": "runner_error",
                    "operation_id": "network.connectivity",
                }
            reachable = result.returncode == 0
        else:
            response = self._remote().run_operation(target, "network.connectivity", normalized)
            if response.ok:
                reachable = True
            elif response.error_code == ERROR_NONZERO_EXIT:
                # A failed ping is the observation, not a transport failure.
                reachable = False
            else:
                raise NetworkOperationError(
                    f"network.connectivity failed ({response.error_code}): {response.error}"
                )
        return {"reachable": reachable, "address": address, "operation_id": "network.connectivity"}

    def _route_add(
        self,
        target: InfrastructureTarget,
        normalized: dict[str, Any],
    ) -> dict[str, Any]:
        destination = normalized["destination"]
        try:
            before_present = self._exact_route_present(
                self._route_show(target, destination), destination
            )
        except NetworkOperationError as exc:
            # Without a trustworthy snapshot neither mutation nor rollback
            # can be justified.
            return {
                "ok": False,
                "rolled_back": False,
                "error": str(exc)[:256],
                "destination": destination,
                "operation_id": "network.route.add",
            }
        try:
            self._run_for_stdout(target, "network.route.add", normalized)
        except NetworkOperationError as exc:
            # The change failed (possibly after a partial application, e.g. a
            # connection loss). Observe the routing table and remove a route
            # that landed only because of this attempt, then report honestly.
            rolled_back = False
            try:
                after_present = self._exact_route_present(
                    self._route_show(target, destination), destination
                )
            except NetworkOperationError:
                after_present = False
            if after_present and not before_present:
                try:
                    self._run_for_stdout(
                        target, "network.route.del", {"destination": destination}
                    )
                    rolled_back = True
                except NetworkOperationError:
                    rolled_back = False
            return {
                "ok": False,
                "rolled_back": rolled_back,
                "error": str(exc)[:256],
                "destination": destination,
                "operation_id": "network.route.add",
            }
        return {
            "ok": True,
            "rolled_back": False,
            "destination": destination,
            "operation_id": "network.route.add",
        }

    def execute(self, target: InfrastructureTarget, operation_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        operation_definition(operation_id)
        _definition, normalized, _scope = normalize_operation(operation_id, self.provider, arguments)
        if operation_id == "network.connectivity":
            return self._connectivity(target, normalized)
        if operation_id == "network.route.add":
            return self._route_add(target, normalized)
        limit = normalized.get("limit", 100)
        stdout = self._run_for_stdout(target, operation_id, normalized)
        parser = _NETWORK_PARSERS.get(operation_id)
        parsed = parser(stdout, limit) if parser is not None else {"ok": True}
        parsed["operation_id"] = operation_id
        return parsed

    def reconcile(self, target: InfrastructureTarget, operation_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        operation_definition(operation_id)
        if operation_id != "network.route.add":
            return {"effect_observed": None, "operation_id": operation_id}
        values = arguments if isinstance(arguments, dict) else {}
        destination = values.get("destination")
        if not isinstance(destination, str) or not _NETWORK_CIDR.fullmatch(destination):
            raise NetworkOperationError("reconcile requires an IPv4 CIDR destination")
        try:
            present = self._exact_route_present(
                self._route_show(target, destination), destination
            )
        except NetworkOperationError:
            present = None
        return {
            "effect_observed": present,
            "destination": destination,
            "operation_id": operation_id,
        }