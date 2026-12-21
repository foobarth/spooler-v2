"""The driver registry/factory and the temporary compatibility adapter."""

import pytest

from printers import PRINTER_TYPES, make_printer, registry
from printers.cc1 import CC1Connection, CC1Driver
from printers.cc2 import CC2Connection
from printers.compat import (
    CC2CompatibilityAdapter, adapter_for, snapshot_from_legacy,
)
from printers.contract import DriverError, DriverMetadata, PrinterDriver
from printers.moonraker import MoonrakerConnection
from printers.prusa import PrusaConnection
from printers.protocol import CMD_DELETE_FILES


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


def test_cc1_is_on_the_contract_and_the_others_are_compat_adapters():
    cc1 = registry.descriptor("cc1")
    assert cc1.compat is False
    assert cc1.silence_timeout_s == CC1Driver.silence_timeout_s == 45
    assert cc1.capabilities == CC1Connection.capabilities
    assert cc1.tray_slots == 4
    p = make_printer("cc1", "p1", "192.0.2.1", "Bench")
    assert isinstance(p, CC1Connection)
    assert isinstance(p.driver, CC1Driver)

    for kind, cls in (("cc2", CC2Connection), ("prusa", PrusaConnection),
                      ("moonraker", MoonrakerConnection)):
        entry = registry.descriptor(kind)
        assert entry.compat is True
        assert adapter_for(kind) is not None
        assert entry.capabilities == frozenset(cls.capabilities)
        obj = make_printer(kind, "p1", "192.0.2.1", "Bench")
        assert isinstance(obj, cls)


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


def test_compatibility_adapter_translates_a_legacy_snapshot_and_speed():
    p = CC2Connection("p1", "192.0.2.1", "Bench")
    p.connected = True
    p.status = {
        "PrintInfo": {"Status": 3, "Filename": "box.gcode", "CurrentLayer": 10,
                      "TotalLayer": 20, "CurrentTicks": 40, "TotalTicks": 100,
                      "PrintTime": 100, "RemainTime": 300, "TotalExtrusion": 500},
        "TempOfNozzle": 210, "TempTargetNozzle": 215,
        "TempOfHotbed": 60, "TempTargetHotbed": 65,
        "SpeedFactor": 130,
    }
    snap = snapshot_from_legacy(p)
    assert snap["state"] == "printing"
    assert snap["print"]["filename"] == "box.gcode"
    assert snap["print"]["progress"] == 40
    assert snap["temps"]["nozzle"] == 210 and snap["temps"]["bed_target"] == 65
    assert snap["speed_factor"] == 130
    assert adapter_for("cc2").snapshot(p)["state"] == "printing"
    d = p.to_dict()
    assert d["state"] == "printing" and d["progress"] == 40
    assert d["nozzle_temp"] == 210 and d["speed_factor"] == 130
    assert d["status"]["PrintInfo"]["Filename"] == "box.gcode"


@pytest.mark.asyncio
async def test_cc2_compat_adapter_speed_modes_and_delete(monkeypatch):
    p = CC2Connection("p1", "192.0.2.1", "Bench")
    sent = []
    deleted = []

    async def send_cmd(cmd, data=None):
        sent.append((cmd, data))
        return True

    async def delete_files(names):
        deleted.append(list(names))
        return True

    monkeypatch.setattr(p, "send_cmd", send_cmd)
    monkeypatch.setattr(p, "delete_files", delete_files)
    adapter = adapter_for("cc2")
    assert isinstance(adapter, CC2CompatibilityAdapter)
    assert await p.set_speed(130) is True
    assert sent[-1] == (1031, {"mode": 2})
    with pytest.raises(DriverError, match="50, 100, 130 or 160"):
        await p.set_speed(120)
    await p.delete_file("a.gcode")
    assert deleted == [["a.gcode"]]


@pytest.mark.asyncio
async def test_prusa_and_moonraker_compat_adapters_delete(monkeypatch):
    pr = PrusaConnection("p1", "192.0.2.1", "Prusa")
    mr = MoonrakerConnection("p2", "192.0.2.2", "Moonraker")
    called = []
    sent = []

    async def prusa_delete(name):
        called.append(("prusa", name))
        return True

    async def moon_delete(name):
        called.append(("moonraker", name))
        return True

    async def send_cmd(cmd, data=None):
        sent.append((cmd, data))
        return True

    monkeypatch.setattr(pr, "delete_file_prusa", prusa_delete)
    monkeypatch.setattr(mr, "delete_file_moonraker", moon_delete)
    monkeypatch.setattr(pr, "send_cmd", send_cmd)
    monkeypatch.setattr(mr, "send_cmd", send_cmd)
    assert await pr.delete_file("a.gcode") is True
    assert await mr.delete_file("b.gcode") is True
    # Bulk delete keeps the old send_cmd path on these two legacy adapters.
    assert await pr.delete_files(["a.gcode", "b.gcode"]) is True
    assert await mr.delete_files(["c.gcode"]) is True
    assert called == [("prusa", "a.gcode"), ("moonraker", "b.gcode")]
    assert sent == [
        (CMD_DELETE_FILES, {"FileList": ["a.gcode", "b.gcode"]}),
        (CMD_DELETE_FILES, {"FileList": ["c.gcode"]}),
    ]
