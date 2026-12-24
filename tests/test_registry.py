"""The driver registry/factory."""

import importlib.util
from pathlib import Path

import pytest

from printers import PRINTER_TYPES, make_printer, registry
from printers.cc1 import CC1Connection, CC1Driver
from printers.cc2 import CC2Connection, CC2Driver
from printers.contract import DriverMetadata, PrinterDriver
from printers.moonraker import MoonrakerConnection, MoonrakerDriver
from printers.prusa import PrusaConnection, PrusaDriver


def test_builtin_types_are_registered_descriptors():
    assert set(PRINTER_TYPES) == {"cc1", "cc2", "prusa", "moonraker"}
    assert set(registry.types()) == set(PRINTER_TYPES)
    for driver_type in PRINTER_TYPES:
        d = registry.get(driver_type)
        assert d is not None and d.type == driver_type and d.builtin is True
        assert d.capabilities
    assert PRINTER_TYPES["cc1"] is CC1Connection
    assert registry.get("cc2").connection_cls is CC2Connection
    assert registry.get("prusa").connection_cls is PrusaConnection
    assert registry.get("moonraker").connection_cls is MoonrakerConnection


def test_builtin_drivers_on_the_contract():
    cc1 = registry.descriptor("cc1")
    assert cc1.silence_timeout_s == CC1Driver.silence_timeout_s == 45
    assert cc1.capabilities == CC1Connection.capabilities
    assert cc1.tray_slots == 4
    p = make_printer("cc1", "p1", "192.0.2.1", "Bench")
    assert isinstance(p, CC1Connection)
    assert isinstance(p.driver, CC1Driver)

    cc2 = registry.descriptor("cc2")
    assert cc2.silence_timeout_s == CC2Driver.silence_timeout_s == 15
    assert cc2.capabilities == CC2Connection.capabilities
    assert cc2.tray_slots == 4
    assert cc2.access_code_label == "MQTT password" and cc2.access_code_required is True
    obj2 = make_printer("cc2", "p1", "192.0.2.1", "Bench")
    assert isinstance(obj2, CC2Connection)
    assert isinstance(obj2.driver, CC2Driver)

    for kind, cls, driver_cls in (
            ("prusa", PrusaConnection, PrusaDriver),
            ("moonraker", MoonrakerConnection, MoonrakerDriver)):
        entry = registry.descriptor(kind)
        assert entry.capabilities == frozenset(cls.capabilities)
        obj = make_printer(kind, "p1", "192.0.2.1", "Bench")
        assert isinstance(obj, cls)
        assert isinstance(obj.driver, driver_cls)


def test_unknown_type_raises_readable_error():
    with pytest.raises(ValueError, match="Unknown printer type"):
        make_printer("nope", "p1", "192.0.2.1", "Bench")
    assert registry.get("nope") is None


def test_registry_refuses_duplicate_reserved_and_invalid_drivers():
    reg = registry.DriverRegistry()

    class Dummy(PrinterDriver):
        type = "dummy"
        capabilities = frozenset({"temp_nozzle"})

    meta = Dummy.metadata()
    first = reg.register("dummy", lambda *a, **k: None, metadata=meta)
    assert first.type == "dummy" and not first.builtin
    with pytest.raises(registry.DriverRegistryError, match="already registered"):
        reg.register("dummy", lambda *a, **k: None, metadata=meta)
    with pytest.raises(registry.DriverRegistryError, match="reserved"):
        reg.register("cc1", lambda *a, **k: None, metadata=meta, plugin="plug")
    with pytest.raises(registry.DriverRegistryError, match="invalid driver type"):
        reg.register("Bad Type", lambda *a, **k: None, metadata=meta)
    with pytest.raises(registry.DriverRegistryError, match="unknown printer capability"):
        reg.register("other", lambda *a, **k: None,
                     metadata=DriverMetadata(capabilities=frozenset({"not_a_capability"})))
    assert reg.unregister("dummy") is True
    assert reg.unregister("dummy") is False
    with pytest.raises(ValueError):
        reg.make_printer("dummy")


def test_builtin_driver_cannot_be_unregistered_or_shadowed_by_a_plugin():
    with pytest.raises(registry.DriverRegistryError, match="built-in"):
        registry.unregister("cc1")
    with pytest.raises(registry.DriverRegistryError, match="reserved"):
        registry.register_descriptor(registry.DriverDescriptor(
            type="cc1", factory=lambda *a, **k: None, metadata=CC1Driver.metadata(),
            plugin="shadow",
        ))
    assert registry.has("cc1")


def test_the_temporary_compat_layer_is_gone():
    assert importlib.util.find_spec("printers.compat") is None
    import printers.base
    import printers.contract
    import printers.registry
    for module in (printers.base, printers.contract, printers.registry):
        source = Path(module.__file__).read_text()
        assert "printers.compat" not in source, module.__name__
        assert "adapter_for" not in source, module.__name__
    for descriptor in registry.descriptors():
        assert not hasattr(descriptor, "compat")
    assert "compat" not in registry.DriverRegistry.register.__code__.co_varnames


def test_connection_without_a_driver_has_no_legacy_fallback():
    from printers.base import PrinterConnection
    from printers.contract import normalize_snapshot

    p = PrinterConnection("p1", "192.0.2.10", "Bench")
    p.status = {"PrintInfo": {"Status": 13, "Filename": "a.gcode"}}
    assert p.snapshot() == normalize_snapshot(None)
    assert p._decoded_printinfo() == {}


@pytest.mark.asyncio
async def test_connection_without_a_driver_does_not_fall_back_to_send_cmd():
    from printers.base import PrinterConnection

    p = PrinterConnection("p1", "192.0.2.10", "Bench")
    called = []

    async def send_cmd(cmd, data=None):
        called.append((cmd, data))
        return True

    p.send_cmd = send_cmd
    assert await p.pause() is False
    assert await p.resume() is False
    assert await p.stop_print() is False
    assert await p.request_status() is False
    assert await p.camera_on() is False
    assert await p.request_file_list() is False
    assert await p.start_print_file("a.gcode") is False
    assert await p.delete_file("a.gcode") is False
    assert await p.set_speed(100) is False
    assert await p.after_light_change() is None
    assert called == []


@pytest.mark.asyncio
async def test_prusa_and_moonraker_delete_through_their_drivers(monkeypatch):
    pr = PrusaConnection("p1", "192.0.2.1", "Prusa")
    mr = MoonrakerConnection("p2", "192.0.2.2", "Moonraker")
    called = []

    async def prusa_req(method, path, body=None):
        called.append(("prusa", method, path))
        return {}

    async def moon_req(method, path, body=None):
        called.append(("moonraker", method, path))
        return {}

    monkeypatch.setattr(pr.driver, "_req", prusa_req)
    monkeypatch.setattr(mr.driver, "_req", moon_req)
    assert await pr.delete_file("a.gcode") is True
    assert await mr.delete_file("b.gcode") is True
    assert called == [
        ("prusa", "DELETE", "/api/v1/files/usb/a.gcode"),
        ("moonraker", "DELETE", "/server/files/gcodes/b.gcode"),
    ]
