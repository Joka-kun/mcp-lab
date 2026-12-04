"""SDK-independent contracts for replaceable MCP backends and public tool routes."""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlsplit

from .tool import RegistryFrozenError, ToolContract

_BACKEND_ID = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_TOOL_NAME = re.compile(r"^[a-zA-Z0-9_.-]{1,128}$")
_ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]*$")
_SECRET_SUFFIX = re.compile(r"(?:TOKEN|KEY|SECRET|PASSWORD|CREDENTIALS?)$")
_SECRET_PREFIXES = ("OPENAI_", "CONTROL_PLANE_", "TUNNEL_CLIENT_", "AWS_", "GITHUB_", "SSH_")


class BackendTransport(str, Enum):
    """Transport used to communicate with one upstream MCP server."""

    STDIO = "stdio"
    STREAMABLE_HTTP = "streamable-http"


class BackendConfigurationError(ValueError):
    """Raised when a backend target is unsafe or malformed."""


class DuplicateBackendError(ValueError):
    """Raised when a backend ID is registered more than once."""


class DuplicateRouteError(ValueError):
    """Raised when a public tool name is routed more than once."""


class BackendNotFoundError(KeyError):
    """Raised when a route references an unknown backend."""


class ToolRouteNotFoundError(KeyError):
    """Raised when a public tool name has no configured route."""


class BackendRegistryFrozenError(RegistryFrozenError):
    """Raised when a frozen backend registry is modified."""


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _validate_backend_url(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 2048 or any(ch.isspace() for ch in value):
        raise BackendConfigurationError("backend URL must contain 1-2048 non-whitespace characters")
    try:
        parsed = urlsplit(value)
        # Accessing .port also validates malformed/out-of-range ports.
        port = parsed.port
    except ValueError as exc:
        raise BackendConfigurationError("backend URL is malformed") from exc
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        raise BackendConfigurationError("backend URL must be an absolute HTTP(S) URL")
    if parsed.username is not None or parsed.password is not None:
        raise BackendConfigurationError("backend URL must not embed credentials")
    if parsed.query or parsed.fragment:
        raise BackendConfigurationError("backend URL must not contain a query or fragment")
    if parsed.scheme == "http" and not _is_loopback(parsed.hostname):
        raise BackendConfigurationError("non-loopback HTTP backends are forbidden; use HTTPS")
    if port is not None and not 1 <= port <= 65535:
        raise BackendConfigurationError("backend URL port is outside 1-65535")
    return value


def _validate_env_allowlist(values: tuple[str, ...]) -> tuple[str, ...]:
    seen: set[str] = set()
    for name in values:
        if not isinstance(name, str) or not _ENV_NAME.fullmatch(name):
            raise BackendConfigurationError("environment allowlist entries must be uppercase variable names")
        if name in seen:
            raise BackendConfigurationError("environment allowlist contains duplicates")
        seen.add(name)
        if name.startswith(_SECRET_PREFIXES) or _SECRET_SUFFIX.search(name):
            raise BackendConfigurationError(f"secret-bearing environment variable is not passable: {name}")
    return tuple(sorted(seen))


@dataclass(frozen=True, slots=True)
class BackendSpec:
    """Immutable address of an MCP server; it contains references, never credentials.

    A backend ID is stable across implementation swaps. Replacing the command or
    URL behind an existing ID does not alter any public ToolContract.
    """

    id: str
    transport: BackendTransport | str
    command: tuple[str, ...] = ()
    url: str | None = None
    env_allowlist: tuple[str, ...] = ()
    startup_timeout_seconds: int = 15
    request_timeout_seconds: int = 30

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not _BACKEND_ID.fullmatch(self.id):
            raise BackendConfigurationError("backend id must be a lowercase stable identifier")
        try:
            transport = BackendTransport(self.transport)
        except (TypeError, ValueError) as exc:
            raise BackendConfigurationError("transport must be stdio or streamable-http") from exc
        object.__setattr__(self, "transport", transport)

        if isinstance(self.command, str):
            raise BackendConfigurationError("stdio command must be an argv tuple, never a shell string")
        try:
            command = tuple(self.command)
        except TypeError as exc:
            raise BackendConfigurationError("stdio command must be an argv sequence") from exc
        if any(not isinstance(arg, str) or not arg or "\x00" in arg for arg in command):
            raise BackendConfigurationError("stdio command arguments must be non-empty strings without NUL")
        object.__setattr__(self, "command", command)

        if isinstance(self.env_allowlist, str):
            raise BackendConfigurationError("environment allowlist must be a sequence of variable names")
        try:
            allowlist_values = tuple(self.env_allowlist)
        except TypeError as exc:
            raise BackendConfigurationError("environment allowlist must be a sequence of variable names") from exc
        allowlist = _validate_env_allowlist(allowlist_values)
        object.__setattr__(self, "env_allowlist", allowlist)

        if transport is BackendTransport.STDIO:
            if not command:
                raise BackendConfigurationError("stdio backend requires a non-empty argv command")
            if self.url is not None:
                raise BackendConfigurationError("stdio backend cannot also define a URL")
        else:
            if command:
                raise BackendConfigurationError("HTTP backend cannot define a stdio command")
            if allowlist:
                raise BackendConfigurationError("HTTP backend cannot inherit local process environment")
            if self.url is None:
                raise BackendConfigurationError("streamable-http backend requires a URL")
            object.__setattr__(self, "url", _validate_backend_url(self.url))

        for name, value in (
            ("startup_timeout_seconds", self.startup_timeout_seconds),
            ("request_timeout_seconds", self.request_timeout_seconds),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 300:
                raise BackendConfigurationError(f"{name} must be an integer between 1 and 300")


@dataclass(frozen=True, slots=True)
class ToolRoute:
    """Stable public tool contract mapped to one backend's private tool name."""

    contract: ToolContract
    backend_id: str
    upstream_name: str

    def __post_init__(self) -> None:
        if not isinstance(self.contract, ToolContract):
            raise TypeError("route contract must be a ToolContract")
        if not isinstance(self.backend_id, str) or not _BACKEND_ID.fullmatch(self.backend_id):
            raise ValueError("route backend_id must be a lowercase stable identifier")
        if not isinstance(self.upstream_name, str) or not _TOOL_NAME.fullmatch(self.upstream_name):
            raise ValueError("upstream tool name must be a valid MCP tool identifier")


@dataclass(frozen=True, slots=True)
class ResolvedToolRoute:
    """A validated route and the backend target selected for this registry snapshot."""

    backend: BackendSpec
    route: ToolRoute


class BackendRegistry:
    """Deterministic backend/route registry, frozen before serving requests."""

    def __init__(self) -> None:
        self._backends: dict[str, BackendSpec] = {}
        self._routes: dict[str, ToolRoute] = {}
        self._frozen = False

    def _ensure_mutable(self) -> None:
        if self._frozen:
            raise BackendRegistryFrozenError("backend registry is frozen")

    def register_backend(self, backend: BackendSpec) -> None:
        self._ensure_mutable()
        if not isinstance(backend, BackendSpec):
            raise TypeError("only validated BackendSpec instances may be registered")
        if backend.id in self._backends:
            raise DuplicateBackendError(f"backend already registered: {backend.id}")
        self._backends[backend.id] = backend

    def replace_backend(self, backend: BackendSpec) -> None:
        """Replace one implementation target while preserving its public routes."""
        self._ensure_mutable()
        if not isinstance(backend, BackendSpec):
            raise TypeError("only validated BackendSpec instances may be registered")
        if backend.id not in self._backends:
            raise BackendNotFoundError(backend.id)
        self._backends[backend.id] = backend

    def register_route(self, route: ToolRoute) -> None:
        self._ensure_mutable()
        if not isinstance(route, ToolRoute):
            raise TypeError("only validated ToolRoute instances may be registered")
        if route.backend_id not in self._backends:
            raise BackendNotFoundError(route.backend_id)
        public_name = route.contract.name
        if public_name in self._routes:
            raise DuplicateRouteError(f"public tool already routed: {public_name}")
        self._routes[public_name] = route

    def freeze(self) -> None:
        for route in self._routes.values():
            if route.backend_id not in self._backends:
                raise BackendNotFoundError(route.backend_id)
        self._frozen = True

    @property
    def frozen(self) -> bool:
        return self._frozen

    def resolve(self, public_name: str) -> ResolvedToolRoute:
        if not self._frozen:
            raise RuntimeError("backend registry must be frozen before resolving routes")
        try:
            route = self._routes[public_name]
        except KeyError as exc:
            raise ToolRouteNotFoundError(public_name) from exc
        return ResolvedToolRoute(self._backends[route.backend_id], route)

    def backends(self) -> tuple[BackendSpec, ...]:
        return tuple(self._backends[name] for name in sorted(self._backends))

    def routes(self) -> tuple[ToolRoute, ...]:
        return tuple(self._routes[name] for name in sorted(self._routes))

    def list_tools(self) -> tuple[ToolContract, ...]:
        return tuple(route.contract for route in self.routes())

    def __len__(self) -> int:
        return len(self._routes)
