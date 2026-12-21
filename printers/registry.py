"""The one driver registry/factory.

Built-in protocols and future plugin drivers register here.  Slice 1 keeps CC1
on the driver contract; CC2, Prusa and Moonraker are registered through the
temporary compatibility adapter until slices 3/4.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import capabilities as capability_registry
from printers.contract import DriverMetadata

_TYPE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


class DriverRegistryError(ValueError):
    """Invalid, duplicate or reserved driver registration."""


@dataclass(frozen=True)
class DriverDescriptor:
    type: str
    factory: Callable[..., Any]
    connection_cls: Any = None
    metadata: DriverMetadata = field(default_factory=DriverMetadata)
    builtin: bool = False
    plugin: str | None = None
    compat: bool = False

    @property
    def capabilities(self):
        return self.metadata.capabilities

    @property
    def limits(self):
        return self.metadata.limits

    @property
    def controls_verified(self):
        return self.metadata.controls_verified

    @property
    def estimated_filament(self):
        return self.metadata.estimated_filament

    @property
    def tray_slots(self):
        return self.metadata.tray_slots

    @property
    def silence_timeout_s(self):
        return self.metadata.silence_timeout_s

    @property
    def access_code_label(self):
        return self.metadata.access_code_label

    @property
    def access_code_required(self):
        return self.metadata.access_code_required

    @property
    def model_hints(self):
        return self.metadata.model_hints

    @property
    def levelling_statuses(self):
        return self.metadata.levelling_statuses

    @property
    def upload_unsupported_reason(self):
        return self.metadata.upload_unsupported_reason


def _validate_capabilities(names) -> frozenset[str]:
    out = frozenset(names)
    for name in out:
        if capability_registry.get(f"printer.{name}") is None:
            raise DriverRegistryError(f"unknown printer capability: {name!r}")
    return out


class DriverRegistry:
    def __init__(self):
        self._entries: dict[str, DriverDescriptor] = {}

    def register_descriptor(self, descriptor: DriverDescriptor) -> DriverDescriptor:
        if not _TYPE_RE.match(descriptor.type):
            raise DriverRegistryError(
                f"invalid driver type {descriptor.type!r}: expected [a-z][a-z0-9_-]{{0,31}}")
        if descriptor.type in self._entries:
            if descriptor.plugin is not None and self._entries[descriptor.type].builtin:
                raise DriverRegistryError(
                    f"driver type {descriptor.type!r} is reserved by a built-in driver")
            raise DriverRegistryError(f"driver type {descriptor.type!r} is already registered")
        if descriptor.plugin is not None and descriptor.type in RESERVED_TYPES:
            raise DriverRegistryError(
                f"driver type {descriptor.type!r} is reserved by a built-in driver")
        meta = descriptor.metadata
        caps = _validate_capabilities(meta.capabilities)
        if caps != meta.capabilities:
            meta = DriverMetadata(
                capabilities=caps, limits=meta.limits,
                controls_verified=meta.controls_verified,
                estimated_filament=meta.estimated_filament,
                tray_slots=meta.tray_slots,
                silence_timeout_s=meta.silence_timeout_s,
                access_code_label=meta.access_code_label,
                access_code_required=meta.access_code_required,
                model_hints=meta.model_hints,
                levelling_statuses=meta.levelling_statuses,
                upload_unsupported_reason=meta.upload_unsupported_reason,
            )
            descriptor = DriverDescriptor(
                type=descriptor.type, factory=descriptor.factory,
                connection_cls=descriptor.connection_cls, metadata=meta,
                builtin=descriptor.builtin, plugin=descriptor.plugin,
                compat=descriptor.compat,
            )
        self._entries[descriptor.type] = descriptor
        return descriptor

    def register(self, driver_type: str, factory: Callable[..., Any], *,
                 metadata: DriverMetadata | None = None,
                 connection_cls: type | None = None,
                 builtin: bool = False,
                 plugin: str | None = None,
                 compat: bool = False) -> DriverDescriptor:
        return self.register_descriptor(DriverDescriptor(
            type=driver_type, factory=factory, connection_cls=connection_cls,
            metadata=metadata or DriverMetadata(), builtin=builtin,
            plugin=plugin, compat=compat,
        ))

    def unregister(self, driver_type: str) -> bool:
        entry = self._entries.get(driver_type)
        if entry is None:
            return False
        if entry.builtin:
            raise DriverRegistryError(f"cannot unregister built-in driver {driver_type!r}")
        del self._entries[driver_type]
        return True

    def get(self, driver_type: str) -> DriverDescriptor | None:
        return self._entries.get(driver_type)

    def descriptor(self, driver_type: str) -> DriverDescriptor:
        entry = self._entries.get(driver_type)
        if entry is None:
            raise KeyError(driver_type)
        return entry

    def has(self, driver_type: str) -> bool:
        return driver_type in self._entries

    def types(self) -> tuple[str, ...]:
        return tuple(self._entries)

    def descriptors(self) -> list[DriverDescriptor]:
        return list(self._entries.values())

    def connection_class(self, driver_type: str) -> type:
        entry = self._entries.get(driver_type)
        if entry is None:
            raise KeyError(driver_type)
        if entry.connection_cls is None:
            raise KeyError(driver_type)
        return entry.connection_cls

    def make_printer(self, driver_type: str, *args, **kwargs):
        entry = self._entries.get(driver_type)
        if entry is None:
            raise ValueError(f"Unknown printer type: {driver_type!r}")
        return entry.factory(*args, **kwargs)


REGISTRY = DriverRegistry()

# Types owned by the built-in registry; plugins may not shadow them.
RESERVED_TYPES = frozenset({"cc1", "cc2", "prusa", "moonraker"})

# Backwards-compatible names used by callers.
PRINTER_TYPES_REGISTRY = REGISTRY


def register(*args, **kwargs) -> DriverDescriptor:
    return REGISTRY.register(*args, **kwargs)


def register_descriptor(descriptor: DriverDescriptor) -> DriverDescriptor:
    return REGISTRY.register_descriptor(descriptor)


def unregister(driver_type: str) -> bool:
    return REGISTRY.unregister(driver_type)


def get(driver_type: str) -> DriverDescriptor | None:
    return REGISTRY.get(driver_type)


def get_driver(driver_type: str) -> DriverDescriptor | None:
    return REGISTRY.get(driver_type)


def descriptor(driver_type: str) -> DriverDescriptor:
    return REGISTRY.descriptor(driver_type)


def has(driver_type: str) -> bool:
    return REGISTRY.has(driver_type)


def types() -> tuple[str, ...]:
    return REGISTRY.types()


def descriptors() -> list[DriverDescriptor]:
    return REGISTRY.descriptors()


def make_printer(driver_type: str, *args, **kwargs):
    return REGISTRY.make_printer(driver_type, *args, **kwargs)


def _register_builtins() -> None:
    from printers.cc1 import CC1Connection, CC1Driver
    from printers.cc2 import CC2Connection
    from printers.moonraker import MoonrakerConnection
    from printers.prusa import PrusaConnection

    REGISTRY.register_descriptor(DriverDescriptor(
        type="cc1",
        factory=CC1Connection,
        connection_cls=CC1Connection,
        metadata=CC1Driver.metadata(),
        builtin=True,
    ))

    # Temporary compatibility adapter: these three keep their legacy
    # connection classes until slices 3/4 move them onto the driver contract.
    REGISTRY.register_descriptor(DriverDescriptor(
        type="cc2",
        factory=CC2Connection,
        connection_cls=CC2Connection,
        metadata=DriverMetadata(
            capabilities=frozenset(CC2Connection.capabilities),
            limits=dict(CC2Connection.limits),
            controls_verified=bool(CC2Connection.controls_verified),
            estimated_filament=bool(CC2Connection.estimated_filament),
            tray_slots=int(CC2Connection.tray_slots),
            silence_timeout_s=15,
            levelling_statuses=frozenset(CC2Connection.LEVELLING_STATUSES),
            model_hints=("centauri carbon 2",),
        ),
        builtin=True,
        compat=True,
    ))
    REGISTRY.register_descriptor(DriverDescriptor(
        type="prusa",
        factory=PrusaConnection,
        connection_cls=PrusaConnection,
        metadata=DriverMetadata(
            capabilities=frozenset(PrusaConnection.capabilities),
            limits=dict(getattr(PrusaConnection, "limits", {})),
            controls_verified=bool(getattr(PrusaConnection, "controls_verified", False)),
            estimated_filament=bool(getattr(PrusaConnection, "estimated_filament", False)),
            tray_slots=int(getattr(PrusaConnection, "tray_slots", 0)),
            model_hints=("prusa",),
        ),
        builtin=True,
        compat=True,
    ))
    REGISTRY.register_descriptor(DriverDescriptor(
        type="moonraker",
        factory=MoonrakerConnection,
        connection_cls=MoonrakerConnection,
        metadata=DriverMetadata(
            capabilities=frozenset(MoonrakerConnection.capabilities),
            limits=dict(getattr(MoonrakerConnection, "limits", {})),
            controls_verified=bool(getattr(MoonrakerConnection, "controls_verified", False)),
            estimated_filament=bool(getattr(MoonrakerConnection, "estimated_filament", False)),
            tray_slots=int(getattr(MoonrakerConnection, "tray_slots", 0)),
            model_hints=("klipper", "voron", "ratrig"),
        ),
        builtin=True,
        compat=True,
    ))


_register_builtins()
