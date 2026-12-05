"""Exact-version registry for provider-neutral executor adapters."""
from __future__ import annotations

from collections.abc import Iterable

from .protocol import (
    AdapterDescriptor,
    Capability,
    ExecutorAdapter,
    REQUIRED_CAPABILITIES,
    UnsupportedCapability,
)


class DuplicateAdapterRegistration(ValueError):
    """An adapter ID/version pair is already registered."""


class UnknownAdapter(LookupError):
    """An exact adapter ID/version pair is not registered."""


class ExecutorRegistry:
    """Resolve only explicitly registered adapter versions and capabilities."""

    def __init__(self) -> None:
        self._adapters: dict[tuple[str, str], ExecutorAdapter] = {}

    def register(self, adapter: ExecutorAdapter) -> AdapterDescriptor:
        descriptor = adapter.descriptor
        key = (descriptor.adapter_id, descriptor.adapter_version)
        if key in self._adapters:
            raise DuplicateAdapterRegistration(
                f"executor adapter {descriptor.adapter_id}@{descriptor.adapter_version} is already registered"
            )
        if not REQUIRED_CAPABILITIES.issubset(descriptor.capabilities):
            raise UnsupportedCapability("adapter descriptor omits required MVP capabilities")
        self._adapters[key] = adapter
        return descriptor

    def resolve(
        self,
        adapter_id: str,
        adapter_version: str,
        *,
        required_capabilities: Iterable[Capability] = (),
    ) -> ExecutorAdapter:
        key = (adapter_id, adapter_version)
        try:
            adapter = self._adapters[key]
        except KeyError as exc:
            raise UnknownAdapter(f"executor adapter {adapter_id}@{adapter_version} is not registered") from exc
        required = frozenset(required_capabilities) | REQUIRED_CAPABILITIES
        missing = required - adapter.descriptor.capabilities
        if missing:
            names = ", ".join(sorted(item.value for item in missing))
            raise UnsupportedCapability(f"adapter {adapter_id}@{adapter_version} lacks: {names}")
        return adapter

    def descriptors(self) -> tuple[AdapterDescriptor, ...]:
        return tuple(
            self._adapters[key].descriptor
            for key in sorted(self._adapters)
        )

    def __len__(self) -> int:
        return len(self._adapters)
