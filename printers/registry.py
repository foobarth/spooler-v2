"""The one driver registry/factory.

Built-in protocols and future plugin drivers register here.  Slice 1 keeps CC1
on the driver contract; CC2, Prusa and Moonraker are registered through the
temporary compatibility adapter until slices 3/4.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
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

    @property
    def label(self):
        return self.metadata.label

    @property
    def access_code_hint(self):
        return self.metadata.access_code_hint

    @property
    def firmware_tested(self):
        return self.metadata.firmware_tested

    @property
    def firmware_notes(self):
        return self.metadata.firmware_notes

    @property
    def error_codes(self):
        return self.metadata.error_codes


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
            meta = replace(meta, capabilities=caps)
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

    def check_plugin_driver_type(self, driver_type: str,
                                 plugin_id: str | None = None) -> None:
        """Validate a plugin's `[driver].type` before install/load.

        The plugin's own currently active entry is allowed (an upgrade preview
        validates its new manifest before the old copy is stopped)."""
        if not isinstance(driver_type, str) or not _TYPE_RE.fullmatch(driver_type):
            raise DriverRegistryError(
                f"invalid driver type {driver_type!r}: expected [a-z][a-z0-9_-]{{0,31}}")
        if driver_type in RESERVED_TYPES:
            raise DriverRegistryError(
                f"driver type {driver_type!r} is reserved by a built-in driver")
        entry = self._entries.get(driver_type)
        if entry is not None and entry.plugin != plugin_id:
            if entry.builtin:
                raise DriverRegistryError(
                    f"driver type {driver_type!r} is reserved by a built-in driver")
            raise DriverRegistryError(f"driver type {driver_type!r} is already registered")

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
        if entry.connection_cls is not None:
            return entry.connection_cls
        from printers.base import PluginDriverConnection
        return PluginDriverConnection

    def make_printer(self, driver_type: str, *args, **kwargs):
        entry = self._entries.get(driver_type)
        if entry is None:
            raise ValueError(f"Unknown printer type: {driver_type!r}")
        if entry.connection_cls is not None:
            return entry.factory(*args, **kwargs)
        if entry.plugin is None:
            return entry.factory(*args, **kwargs)
        # Plugin drivers register a factory taking the connection config dict;
        # the core wraps it in the same PrinterConnection lifecycle as built-ins.
        from printers.base import PluginDriverConnection
        config = _connection_config(args, kwargs)
        return PluginDriverConnection(
            config["id"], config["ip"], config["name"],
            printer_type=driver_type, driver_factory=entry.factory,
            metadata=entry.metadata, plugin_id=entry.plugin,
            mainboard_id=config["mainboard_id"], access_code=config["access_code"])


def _connection_config(args: tuple, kwargs: dict) -> dict:
    """Accept the existing make_printer positional/keyword signature."""
    names = ("id", "ip", "name", "mainboard_id", "access_code")
    if len(args) > len(names):
        raise TypeError("too many printer arguments")
    values = dict(zip(names, args))
    unknown = set(kwargs) - {"printer_id", *names}
    if unknown:
        raise TypeError(f"unexpected printer argument(s): {', '.join(sorted(unknown))}")
    if "printer_id" in kwargs:
        if "id" in values or "id" in kwargs:
            raise TypeError("printer id given twice")
        values["id"] = kwargs["printer_id"]
    values.update({k: v for k, v in kwargs.items() if k in names})
    if "id" not in values:
        raise TypeError("printer id is required")
    out = {key: "" for key in names}
    out.update({key: value for key, value in values.items() if value is not None})
    out["id"] = str(out["id"])
    out["ip"] = str(out["ip"])
    out["name"] = str(out["name"])
    out["mainboard_id"] = str(out.get("mainboard_id") or "")
    out["access_code"] = str(out.get("access_code") or "")
    return out


def metadata_from_factory(factory: Any, capabilities: Iterable[str], *,
                          label: str | None = None) -> DriverMetadata:
    """Build validated descriptor metadata from a plugin's driver factory.

    The factory carries the optional metadata as attributes (a class or a
    function). The manifest is authoritative for capabilities; an explicit
    non-empty `capabilities` attribute on the factory must agree with it."""
    caps = _validate_capabilities(capabilities)
    declared_caps = getattr(factory, "capabilities", None)
    if declared_caps:
        try:
            declared = frozenset(declared_caps)
        except TypeError as e:
            raise DriverRegistryError("driver capabilities must be a list of names") from e
        if declared != caps:
            raise DriverRegistryError(
                "driver factory capabilities do not match the manifest's [driver] capabilities")

    def get(name: str, default: Any = None) -> Any:
        return getattr(factory, name, default)

    def boolean(name: str) -> bool:
        value = get(name, False)
        if value is None:
            return False
        if not isinstance(value, bool):
            raise DriverRegistryError(f"driver metadata {name} must be true or false")
        return value

    def text(name: str, default: str | None = None) -> str | None:
        value = get(name, default)
        if value is None:
            return None
        if not isinstance(value, str):
            raise DriverRegistryError(f"driver metadata {name} must be a string")
        return value.strip() or None

    limits = get("limits", {})
    if limits is None:
        limits = {}
    if not isinstance(limits, dict):
        raise DriverRegistryError("driver metadata limits must be a table")
    tray_slots = get("tray_slots", 0)
    if isinstance(tray_slots, bool) or not isinstance(tray_slots, int) or tray_slots < 0:
        raise DriverRegistryError("driver metadata tray_slots must be a whole number >= 0")
    silence = get("silence_timeout_s", None)
    if silence is not None and (
            isinstance(silence, bool) or not isinstance(silence, (int, float))
            or not math.isfinite(float(silence)) or silence <= 0):
        raise DriverRegistryError(
            "driver metadata silence_timeout_s must be a positive number or null")
    hints = get("model_hints", ())
    if hints is None:
        hints = ()
    if (isinstance(hints, str) or not isinstance(hints, (list, tuple))
            or any(not isinstance(h, str) or not h for h in hints)):
        raise DriverRegistryError("driver metadata model_hints must be a list of strings")
    levelling = get("levelling_statuses", ())
    if levelling is None:
        levelling = ()
    if isinstance(levelling, (str, bytes)):
        raise DriverRegistryError("driver metadata levelling_statuses must be a list of numbers")
    try:
        levelling_set = frozenset(levelling)
    except TypeError as e:
        raise DriverRegistryError(
            "driver metadata levelling_statuses must be a list of numbers") from e
    if any(isinstance(n, bool) or not isinstance(n, int) for n in levelling_set):
        raise DriverRegistryError("driver metadata levelling_statuses must be a list of numbers")
    reason = get("upload_unsupported_reason",
                 "File upload is not supported for this printer type.")
    if not isinstance(reason, str):
        raise DriverRegistryError("driver metadata upload_unsupported_reason must be a string")
    firmware_tested = get("firmware_tested", ())
    if firmware_tested is None:
        firmware_tested = ()
    if (isinstance(firmware_tested, str) or
            not isinstance(firmware_tested, (list, tuple))
            or any(not isinstance(v, str) for v in firmware_tested)):
        raise DriverRegistryError("driver metadata firmware_tested must be a list of strings")
    firmware_notes = get("firmware_notes", {})
    if firmware_notes is None:
        firmware_notes = {}
    if (not isinstance(firmware_notes, dict)
            or any(not isinstance(k, str) or not isinstance(v, str)
                   for k, v in firmware_notes.items())):
        raise DriverRegistryError(
            "driver metadata firmware_notes must be a table of strings")
    error_codes = get("error_codes", ())
    if error_codes is None:
        error_codes = ()
    if (isinstance(error_codes, dict) or not isinstance(error_codes, (list, tuple))
            or any(not isinstance(item, dict) for item in error_codes)):
        raise DriverRegistryError("driver metadata error_codes must be a list of tables")

    return DriverMetadata(
        capabilities=caps,
        limits=dict(limits),
        controls_verified=boolean("controls_verified"),
        estimated_filament=boolean("estimated_filament"),
        tray_slots=tray_slots,
        silence_timeout_s=float(silence) if silence is not None else None,
        access_code_label=text("access_code_label"),
        access_code_required=boolean("access_code_required"),
        access_code_hint=text("access_code_hint"),
        model_hints=tuple(hints),
        levelling_statuses=levelling_set,
        upload_unsupported_reason=reason,
        label=text("label", label),
        firmware_tested=tuple(firmware_tested),
        firmware_notes=dict(firmware_notes),
        error_codes=tuple(dict(item) for item in error_codes),
    )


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


def _builtin_metadata(kind: str, metadata: DriverMetadata, **extra: Any) -> DriverMetadata:
    import firmware
    from printers import error_codes

    fw = firmware.spec(kind)
    values = {
        "label": extra.pop("label", None),
        "firmware_tested": tuple(fw.get("tested") or ()),
        "firmware_notes": dict(fw.get("notes") or {}),
        "error_codes": tuple(error_codes.reference_table(kind)),
        **extra,
    }
    return replace(metadata, **values)


def _register_builtins() -> None:
    from printers.cc1 import CC1Connection, CC1Driver
    from printers.cc2 import CC2Connection
    from printers.moonraker import MoonrakerConnection
    from printers.prusa import PrusaConnection

    REGISTRY.register_descriptor(DriverDescriptor(
        type="cc1",
        factory=CC1Connection,
        connection_cls=CC1Connection,
        metadata=_builtin_metadata(
            "cc1", CC1Driver.metadata(),
            label="CC1 – Centauri Carbon 1 (WebSocket/SDCP)",
            access_code_label=None, access_code_required=False, access_code_hint=None),
        builtin=True,
    ))

    # Temporary compatibility adapter: these three keep their legacy
    # connection classes until slices 3/4 move them onto the driver contract.
    REGISTRY.register_descriptor(DriverDescriptor(
        type="cc2",
        factory=CC2Connection,
        connection_cls=CC2Connection,
        metadata=_builtin_metadata(
            "cc2",
            DriverMetadata(
                capabilities=frozenset(CC2Connection.capabilities),
                limits=dict(CC2Connection.limits),
                controls_verified=bool(CC2Connection.controls_verified),
                estimated_filament=bool(CC2Connection.estimated_filament),
                tray_slots=int(CC2Connection.tray_slots),
                silence_timeout_s=15,
                levelling_statuses=frozenset(CC2Connection.LEVELLING_STATUSES),
                model_hints=("centauri carbon 2",),
            ),
            label="CC2 – Centauri Carbon 2 (MQTT)",
            access_code_label="MQTT password", access_code_required=True,
            access_code_hint="12345"),
        builtin=True,
        compat=True,
    ))
    REGISTRY.register_descriptor(DriverDescriptor(
        type="prusa",
        factory=PrusaConnection,
        connection_cls=PrusaConnection,
        metadata=_builtin_metadata(
            "prusa",
            DriverMetadata(
                capabilities=frozenset(PrusaConnection.capabilities),
                limits=dict(getattr(PrusaConnection, "limits", {})),
                controls_verified=bool(getattr(PrusaConnection, "controls_verified", False)),
                estimated_filament=bool(getattr(PrusaConnection, "estimated_filament", False)),
                tray_slots=int(getattr(PrusaConnection, "tray_slots", 0)),
                model_hints=("prusa",),
            ),
            label="Prusa – PrusaLink HTTP API",
            access_code_label="API key", access_code_required=True,
            access_code_hint="API key from PrusaLink settings"),
        builtin=True,
        compat=True,
    ))
    REGISTRY.register_descriptor(DriverDescriptor(
        type="moonraker",
        factory=MoonrakerConnection,
        connection_cls=MoonrakerConnection,
        metadata=_builtin_metadata(
            "moonraker",
            DriverMetadata(
                capabilities=frozenset(MoonrakerConnection.capabilities),
                limits=dict(getattr(MoonrakerConnection, "limits", {})),
                controls_verified=bool(getattr(MoonrakerConnection, "controls_verified", False)),
                estimated_filament=bool(getattr(MoonrakerConnection, "estimated_filament", False)),
                tray_slots=int(getattr(MoonrakerConnection, "tray_slots", 0)),
                model_hints=("klipper", "voron", "ratrig"),
            ),
            label="Klipper – Moonraker HTTP API",
            access_code_label="API key", access_code_required=False,
            access_code_hint="API key (optional)"),
        builtin=True,
        compat=True,
    ))


_register_builtins()
