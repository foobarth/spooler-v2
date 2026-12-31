"""Bundled plugin catalog, explicit enablement and migration foundations (v3).

Manifest-only discovery lists disabled plugins without running their code;
explicit enable/disable persists under DATA_DIR; drivers and dependents obey
the catalog state and the in-use guard.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

import auth
import persistence
import state
from httpd import transport
import users
from plugins import catalog as catalog_mod
from plugins import host as host_mod
from plugins import manifest as manifest_mod


class FakePrinter:
    def __init__(self, pid="p1", ptype="example", name="Printer one"):
        self.id = pid
        self.name = name
        self.printer_type = ptype
        self.capabilities = frozenset()
        self.ip = "192.0.2.5"
        self.access_code = ""
        self.connected = True

    def to_dict(self):
        return {"id": self.id, "name": self.name, "state": "idle",
                "printer_type": self.printer_type, "connected": self.connected}


DRIVER_CODE = '''
class ExampleDriver:
    label = "Factory label"
    access_code_label = "Access code"
    access_code_required = True
    access_code_hint = "From the printer"
    model_hints = ("m1",)

    def __init__(self, config):
        self.config = dict(config)

    async def connect(self, host=None):
        self.host = host
        if host is not None:
            host.connected()

    async def close(self):
        pass


class ExampleDriver2:
    label = "Factory two"
    def __init__(self, config):
        self.config = dict(config)
    async def connect(self, host=None):
        self.host = host
        if host is not None:
            host.connected()
    async def close(self):
        pass


def setup(core):
    cls = ExampleDriver if core._loaded.id != "second-driver" else ExampleDriver2
    core.drivers.register(cls)
'''


def write_plugin(root: Path, plugin_id: str, *, name: str | None = None,
                 version: str = "1.0.0", entry: str | None = None,
                 driver: str = "", requires: list[str] | None = None,
                 extra: str = "") -> Path:
    d = root / plugin_id
    d.mkdir(parents=True, exist_ok=True)
    text = (
        f'id = "{plugin_id}"\nname = "{name or plugin_id.title()}"\n'
        f'version = "{version}"\napi_version = 1\nentry = "plugin.py"\n'
    )
    if requires:
        text += "requires = [" + ", ".join(f'"{r}"' for r in requires) + "]\n"
    text += driver + textwrap.dedent(extra)
    (d / "plugin.toml").write_text(text)
    (d / "plugin.py").write_text(textwrap.dedent(
        entry if entry is not None else "def setup(core):\n    pass\n"))
    return d


def driver_block(driver_type="example", caps=("temp_nozzle", "layer"), *,
                 label="Manifest label", access_code_label="Manifest code",
                 access_code_required=True, access_code_hint="Manifest hint",
                 model_hints=("manifest-m1",), experimental=False) -> str:
    caps_line = ", ".join(f'"{c}"' for c in caps)
    hints = ", ".join(f'"{h}"' for h in model_hints)
    return (
        f'[driver]\ntype = "{driver_type}"\ncapabilities = [{caps_line}]\n'
        f'label = "{label}"\naccess_code_label = "{access_code_label}"\n'
        f'access_code_required = {"true" if access_code_required else "false"}\n'
        f'access_code_hint = "{access_code_hint}"\nmodel_hints = [{hints}]\n'
        f'experimental = {"true" if experimental else "false"}\n'
    )


def make_roots(tmp_path):
    bundled = tmp_path / "bundled"
    user = tmp_path / "user-plugins"
    bundled.mkdir()
    user.mkdir()
    return bundled, user


def make_host(user: Path, bundled: Path, **over):
    values = {"failure_limit": 2, "long_timeout": 1.0, "short_timeout": 1.0}
    values.update(over)
    return host_mod.PluginHost(user, bundled_directory=bundled, **values)


def sentinel_entry(sentinel: Path) -> str:
    return (
        "from pathlib import Path\n"
        f"Path({str(sentinel)!r}).write_text('imported')\n"
        "def setup(core):\n"
        f"    Path({str(sentinel)!r}).write_text('setup')\n"
    )


# ── bundled manifest-only catalog ─────────────────────────────────────────

async def test_bundled_driver_is_listed_from_manifest_only_without_running_code(tmp_path):
    bundled, user = make_roots(tmp_path)
    sentinel = tmp_path / "executed"
    write_plugin(bundled, "bundled-driver", name="Bundled driver",
                 driver=driver_block(), entry=sentinel_entry(sentinel))
    write_plugin(user, "user-plugin", entry=sentinel_entry(tmp_path / "user-ran"))

    h = make_host(user, bundled)
    assert await h.load_all() == ["user-plugin"]
    assert not sentinel.exists()                       # bundled code never ran
    assert (tmp_path / "user-ran").read_text() == "setup"
    assert "bundled-driver" not in h.plugins

    entry = h.catalog_entry("bundled-driver")
    assert entry is not None
    assert (entry["id"], entry["name"], entry["version"], entry["api_version"]) == (
        "bundled-driver", "Bundled driver", "1.0.0", 1)
    assert entry["source"] == "bundled"
    assert entry["enabled"] is False and entry["state"] == "disabled"
    assert entry["error"] is None and entry["refused"] is False
    assert entry["driver"] == {
        "type": "example",
        "capabilities": ["layer", "temp_nozzle"],
        "label": "Manifest label",
        "access_code_label": "Manifest code",
        "access_code_required": True,
        "access_code_hint": "Manifest hint",
        "model_hints": ["manifest-m1"],
        "manufacturer": None,
        "model": None,
        "experimental": False,
    }
    user_entry = h.catalog_entry("user-plugin")
    assert user_entry["source"] == "user" and user_entry["enabled"] is True
    assert user_entry["state"] == "started" and user_entry["driver"] is None

    # Status carries the catalog alongside loaded plugins.
    status = h.status()
    by_id = {p["id"]: p for p in status["plugins"]}
    assert by_id["bundled-driver"]["source"] == "bundled"
    assert by_id["bundled-driver"]["enabled"] is False
    assert by_id["bundled-driver"]["state"] == "disabled"
    assert by_id["bundled-driver"]["driver"]["type"] == "example"
    assert {e["id"] for e in status["catalog"]} == {"bundled-driver", "user-plugin"}

    # The Settings → Plugins list includes manifest-only disabled plugins.
    views = {v["id"]: v for v in h.list_settings_views()}
    assert views["bundled-driver"]["state"] == "disabled"
    assert views["bundled-driver"]["source"] == "bundled"
    assert views["bundled-driver"]["enabled"] is False
    assert views["bundled-driver"]["driver"]["label"] == "Manifest label"
    assert views["bundled-driver"]["fields"] == []
    assert views["user-plugin"]["state"] == "started"


async def test_default_bundled_directory_ships_the_disabled_driver_plugins(tmp_path):
    bundled = host_mod.bundled_plugins_dir()
    assert bundled.is_dir()
    dirs = sorted(p.name for p in bundled.iterdir() if p.is_dir())
    assert dirs == [
        "spooler.notify.discord",
        "spooler.notify.mattermost",
        "spooler.notify.ntfy",
        "spooler.notify.telegram",
        "spooler.notify.webhook",
        "spooler.printer.elegoo.cc1",
        "spooler.printer.elegoo.cc2",
        "spooler.printer.klipper.moonraker",
        "spooler.printer.prusa.prusalink",
    ]
    cc1 = manifest_mod.load(bundled / "spooler.printer.elegoo.cc1")
    assert cc1.id == "spooler.printer.elegoo.cc1"
    assert cc1.name == "CC1"
    assert cc1.version == "1.0.0" and cc1.api_version == 1
    assert cc1.driver is not None
    assert cc1.driver.type == "cc1"
    assert cc1.driver.capabilities == (
        "fan_aux", "fan_chamber", "fan_part", "home", "home_axes", "layer",
        "light", "move", "print_options", "set_fan_aux", "set_fan_chamber",
        "set_fan_part", "set_temp_bed", "set_temp_nozzle", "temp_bed",
        "temp_chamber", "temp_nozzle", "thumbnail", "upload")
    assert cc1.driver.label == "CC1 – Centauri Carbon 1 (WebSocket/SDCP)"
    assert cc1.driver.access_code_label is None
    assert cc1.driver.access_code_required is False
    assert cc1.driver.access_code_hint is None
    assert cc1.driver.model_hints == ("centauri carbon",)
    assert cc1.driver.manufacturer == "Elegoo"
    assert cc1.driver.model == "Centauri Carbon (CC1)"
    assert cc1.driver.discovery is True
    assert cc1.driver.experimental is False
    cc2 = manifest_mod.load(bundled / "spooler.printer.elegoo.cc2")
    assert cc2.id == "spooler.printer.elegoo.cc2"
    assert cc2.name == "CC2"
    assert cc2.version == "1.0.0" and cc2.api_version == 1
    assert cc2.driver is not None
    assert cc2.driver.type == "cc2"
    assert cc2.driver.capabilities == (
        "canvas_records", "fan_aux", "fan_chamber", "fan_part",
        "file_info", "home", "layer", "level", "light", "move", "pid",
        "print_options", "read_back", "set_fan_aux", "set_fan_chamber",
        "set_fan_part", "set_temp_bed", "set_temp_nozzle", "shaper",
        "temp_bed", "temp_chamber", "temp_nozzle", "upload")
    assert cc2.driver.label == "CC2 – Centauri Carbon 2 (MQTT)"
    assert cc2.driver.access_code_label == "MQTT password"
    assert cc2.driver.access_code_required is True
    assert cc2.driver.access_code_hint == "12345"
    assert cc2.driver.model_hints == ("centauri carbon 2",)
    assert cc2.driver.manufacturer == "Elegoo"
    assert cc2.driver.model == "Centauri Carbon 2 (CC2)"
    assert cc2.driver.discovery is True
    assert cc2.driver.experimental is False
    prusa = manifest_mod.load(bundled / "spooler.printer.prusa.prusalink")
    assert prusa.id == "spooler.printer.prusa.prusalink"
    assert prusa.driver is not None and prusa.driver.type == "prusa"
    assert prusa.driver.experimental is True
    moonraker = manifest_mod.load(bundled / "spooler.printer.klipper.moonraker")
    assert moonraker.id == "spooler.printer.klipper.moonraker"
    assert moonraker.name == "Moonraker"
    assert moonraker.version == "1.0.0" and moonraker.api_version == 1
    assert moonraker.driver is not None
    assert moonraker.driver.type == "moonraker"
    assert moonraker.driver.capabilities == ("upload", "temp_nozzle", "temp_bed", "layer")
    assert moonraker.driver.label == "Klipper – Moonraker HTTP API"
    assert moonraker.driver.access_code_label == "API key"
    assert moonraker.driver.access_code_required is False
    assert moonraker.driver.access_code_hint == "API key (optional)"
    assert moonraker.driver.model_hints == ("klipper", "voron", "ratrig")
    assert moonraker.driver.experimental is True
    for key, plugin_id in (("ntfy", "spooler.notify.ntfy"),
                           ("telegram", "spooler.notify.telegram"),
                           ("discord", "spooler.notify.discord"),
                           ("mattermost", "spooler.notify.mattermost"),
                           ("webhook", "spooler.notify.webhook")):
        cm = manifest_mod.load(bundled / plugin_id)
        assert cm.channel is not None and cm.channel.key == key

    user = tmp_path / "user-plugins"
    user.mkdir()
    h = host_mod.PluginHost(user, long_timeout=1.0, short_timeout=1.0)
    assert await h.load_all() == []
    for plugin_id, driver_type in (
            ("spooler.printer.elegoo.cc1", "cc1"),
            ("spooler.printer.elegoo.cc2", "cc2"),
            ("spooler.printer.prusa.prusalink", "prusa"),
            ("spooler.printer.klipper.moonraker", "moonraker")):
        entry = h.catalog_entry(plugin_id)
        assert entry is not None and entry["source"] == "bundled"
        assert entry["enabled"] is False and entry["state"] == "disabled"
        assert entry["driver"]["type"] == driver_type
    from printers import registry
    assert registry.get("cc1") is None
    assert registry.get("cc2") is None
    assert registry.get("prusa") is None
    assert registry.get("moonraker") is None


async def test_reserved_spooler_namespace_is_bundled_only_and_dotted_ids_load(tmp_path):
    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "spooler.printer.example", name="Example printer",
                 entry="def setup(core):\n    core.seen = True\n")
    write_plugin(user, "spooler.printer.fake", name="Fake printer")
    write_plugin(user, "org.example.plugin", name="User plugin",
                 entry="def setup(core):\n    core.seen = True\n")

    h = make_host(user, bundled)
    assert await h.load_all() == ["org.example.plugin"]
    assert "org.example.plugin" in h.plugins
    assert h.catalog_entry("spooler.printer.example")["source"] == "bundled"
    assert h.catalog_entry("spooler.printer.example")["enabled"] is False
    assert h.catalog_entry("spooler.printer.fake") is None
    assert any("reserved" in error for _, error in h.errors)

    # Enabling the bundled dotted id works and persists across a restart.
    assert await h.enable("spooler.printer.example") is h.plugins["spooler.printer.example"]
    h2 = make_host(user, bundled)
    started = await h2.load_all()
    assert set(started) == {"org.example.plugin", "spooler.printer.example"}


def test_legacy_driver_types_are_reserved_for_bundled_plugins_only():
    from printers import registry as driver_registry
    reg = driver_registry.DriverRegistry()
    meta = driver_registry.DriverMetadata(capabilities=frozenset({"temp_nozzle"}))
    with pytest.raises(driver_registry.DriverRegistryError, match="reserved"):
        reg.check_plugin_driver_type("cc1", "org.example.driver", bundled=False)
    with pytest.raises(driver_registry.DriverRegistryError, match="reserved"):
        reg.register_descriptor(driver_registry.DriverDescriptor(
            type="cc1", factory=lambda *a, **k: None, metadata=meta,
            plugin="org.example.driver", source="user"))
    reg.check_plugin_driver_type("cc1", "spooler.printer.elegoo.cc1", bundled=True)
    descriptor = reg.register_descriptor(driver_registry.DriverDescriptor(
        type="cc1", factory=lambda *a, **k: None, metadata=meta,
        plugin="spooler.printer.elegoo.cc1", source="bundled"))
    assert descriptor.source == "bundled"


# ── defaults, persistence and migration ───────────────────────────────────

def _saved_printer(pid="p1", ptype="example", name="Saved printer"):
    return {
        "id": pid, "ip": "192.0.2.5", "name": name,
        "printer_type": ptype, "access_code": "", "auto_light": False,
    }


async def test_saved_printer_auto_enables_only_its_bundled_driver_plugin(tmp_path):
    from printers import registry

    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "bundled-driver", driver=driver_block("example", ("layer",)),
                 entry=DRIVER_CODE)
    write_plugin(bundled, "other-driver", driver=driver_block("other", ("layer",)),
                 entry=DRIVER_CODE)
    write_plugin(bundled, "bundled-feature")
    persistence.PRINTERS_FILE.write_text(json.dumps([_saved_printer(ptype="example")]))

    h = make_host(user, bundled)
    assert await h.load_all() == ["bundled-driver"]
    assert h.plugins["bundled-driver"].state == host_mod.STARTED
    assert registry.get("example").plugin == "bundled-driver"
    assert h.catalog_entry("bundled-driver")["enabled"] is True
    for other in ("other-driver", "bundled-feature"):
        assert h.catalog_entry(other)["enabled"] is False
        assert other not in h.plugins
    assert registry.get("other") is None
    state_file = Path(persistence.DATA_DIR) / catalog_mod.STATE_FILE_NAME
    assert json.loads(state_file.read_text())["overrides"] == {"bundled-driver": True}


async def test_saved_printer_respects_explicitly_disabled_bundled_driver(tmp_path):
    from printers import registry

    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "bundled-driver", driver=driver_block("example", ("layer",)),
                 entry=DRIVER_CODE)
    persistence.PRINTERS_FILE.write_text(json.dumps([_saved_printer(ptype="example")]))
    state_file = Path(persistence.DATA_DIR) / catalog_mod.STATE_FILE_NAME
    state_file.write_text(json.dumps({"version": 1,
                                      "overrides": {"bundled-driver": False}}))

    h = make_host(user, bundled)
    assert await h.load_all() == []
    assert "bundled-driver" not in h.plugins
    assert h.catalog_entry("bundled-driver")["enabled"] is False
    assert registry.get("example") is None
    assert json.loads(state_file.read_text())["overrides"] == {"bundled-driver": False}


async def test_upgrade_auto_enables_bundled_prusalink_for_saved_prusa_printer(tmp_path):
    import shutil

    from printers import registry

    bundled = tmp_path / "bundled"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins"
    user.mkdir()
    persistence.PRINTERS_FILE.write_text(json.dumps([_saved_printer(ptype="prusa")]))

    h = make_host(user, bundled)
    assert await h.load_all() == ["spooler.printer.prusa.prusalink"]
    assert registry.get("prusa").plugin == "spooler.printer.prusa.prusalink"
    assert registry.get("prusa").source == "bundled"
    state_file = Path(persistence.DATA_DIR) / catalog_mod.STATE_FILE_NAME
    assert json.loads(state_file.read_text())["overrides"] == {
        "spooler.printer.prusa.prusalink": True}


async def test_upgrade_auto_enables_only_bundled_moonraker_for_saved_moonraker_printer(
        tmp_path):
    import shutil

    from printers import make_printer, registry

    plugin_id = "spooler.printer.klipper.moonraker"
    bundled = tmp_path / "bundled"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins"
    user.mkdir()
    persistence.PRINTERS_FILE.write_text(json.dumps([_saved_printer(ptype="moonraker")]))

    h = make_host(user, bundled)
    assert await h.load_all() == [plugin_id]
    descriptor = registry.get("moonraker")
    assert descriptor is not None
    assert descriptor.plugin == plugin_id
    assert descriptor.source == "bundled" and descriptor.builtin is False
    assert h.catalog_entry(plugin_id)["enabled"] is True
    other = h.catalog_entry("spooler.printer.prusa.prusalink")
    assert other is not None and other["enabled"] is False
    assert "spooler.printer.prusa.prusalink" not in h.plugins
    assert registry.get("prusa") is None
    p = make_printer("moonraker", "p1", "192.0.2.5", "Saved printer")
    assert p.printer_type == "moonraker" and p.driver.type == "moonraker"
    assert p.capabilities == frozenset({"upload", "temp_nozzle", "temp_bed", "layer"})
    state_file = Path(persistence.DATA_DIR) / catalog_mod.STATE_FILE_NAME
    assert json.loads(state_file.read_text())["overrides"] == {plugin_id: True}


async def test_upgrade_auto_enables_only_bundled_cc1_for_saved_cc1_printer(tmp_path):
    import shutil

    from printers import make_printer, registry

    plugin_id = "spooler.printer.elegoo.cc1"
    bundled = tmp_path / "bundled"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins"
    user.mkdir()
    persistence.PRINTERS_FILE.write_text(json.dumps([_saved_printer(ptype="cc1")]))

    h = make_host(user, bundled)
    try:
        assert await h.load_all() == [plugin_id]
        descriptor = registry.get("cc1")
        assert descriptor is not None
        assert descriptor.plugin == plugin_id
        assert descriptor.source == "bundled" and descriptor.builtin is False
        assert descriptor.capabilities == frozenset({
            "temp_nozzle", "temp_bed", "temp_chamber",
            "fan_part", "fan_aux", "fan_chamber",
            "set_temp_nozzle", "set_temp_bed",
            "set_fan_part", "set_fan_aux", "set_fan_chamber",
            "move", "home", "home_axes", "upload", "light", "layer",
            "print_options", "thumbnail"})
        assert descriptor.firmware_tested == ("V0.4.0-o", "V1.4.49")
        assert [c["code"] for c in descriptor.error_codes] == [
            101, 102, 103, 104, 302, 303, 304, 401, 402, 502, 701, 702, 703]
        assert h.catalog_entry(plugin_id)["enabled"] is True
        for other_id, other_type in (
                ("spooler.printer.prusa.prusalink", "prusa"),
                ("spooler.printer.klipper.moonraker", "moonraker")):
            other = h.catalog_entry(other_id)
            assert other is not None and other["enabled"] is False
            assert other_id not in h.plugins
            assert registry.get(other_type) is None
        p = make_printer("cc1", "p1", "192.0.2.5", "Saved printer")
        assert p.printer_type == "cc1" and p.driver.type == "cc1"
        assert p.driver.label == "CC1 – Centauri Carbon 1 (WebSocket/SDCP)"
        p.connected = True
        p.status = {"CurrentStatus": [0], "PrintInfo": {"Status": 13, "Filename": "box.gcode"}}
        assert p.to_dict()["state"] == "printing"
        state_file = Path(persistence.DATA_DIR) / catalog_mod.STATE_FILE_NAME
        assert json.loads(state_file.read_text())["overrides"] == {plugin_id: True}
    finally:
        await h.discard(plugin_id)


async def test_upgrade_auto_enables_cc1_for_a_legacy_printer_without_a_type(tmp_path):
    import shutil

    from printers import registry

    plugin_id = "spooler.printer.elegoo.cc1"
    bundled = tmp_path / "bundled"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins"
    user.mkdir()
    legacy = _saved_printer(ptype="cc1")
    del legacy["printer_type"]
    persistence.PRINTERS_FILE.write_text(json.dumps([legacy]))

    h = make_host(user, bundled)
    try:
        assert await h.load_all() == [plugin_id]
        assert registry.get("cc1") is not None
        assert h.catalog_entry(plugin_id)["enabled"] is True
        assert persistence.load_printers()[0]["printer_type"] == "cc1"
    finally:
        await h.discard(plugin_id)


async def test_saved_cc1_printer_respects_explicitly_disabled_cc1_plugin(tmp_path):
    import shutil

    from printers import registry

    plugin_id = "spooler.printer.elegoo.cc1"
    bundled = tmp_path / "bundled"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins"
    user.mkdir()
    persistence.PRINTERS_FILE.write_text(json.dumps([_saved_printer(ptype="cc1")]))
    state_file = Path(persistence.DATA_DIR) / catalog_mod.STATE_FILE_NAME
    state_file.write_text(json.dumps({"version": 1, "overrides": {plugin_id: False}}))

    h = make_host(user, bundled)
    assert await h.load_all() == []
    assert plugin_id not in h.plugins
    assert h.catalog_entry(plugin_id)["enabled"] is False
    assert registry.get("cc1") is None
    assert json.loads(state_file.read_text())["overrides"] == {plugin_id: False}


async def test_upgrade_auto_enables_only_bundled_cc2_for_saved_cc2_printer(tmp_path):
    import shutil

    from printers import make_printer, registry

    plugin_id = "spooler.printer.elegoo.cc2"
    bundled = tmp_path / "bundled"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins"
    user.mkdir()
    persistence.PRINTERS_FILE.write_text(json.dumps([_saved_printer(ptype="cc2")]))

    h = make_host(user, bundled)
    try:
        assert await h.load_all() == [plugin_id]
        descriptor = registry.get("cc2")
        assert descriptor is not None
        assert descriptor.plugin == plugin_id
        assert descriptor.source == "bundled" and descriptor.builtin is False
        assert descriptor.capabilities == frozenset({
            "canvas_records", "fan_aux", "fan_chamber", "fan_part",
            "file_info", "home", "layer", "level", "light", "move", "pid",
            "print_options", "read_back", "set_fan_aux", "set_fan_chamber",
            "set_fan_part", "set_temp_bed", "set_temp_nozzle", "shaper",
            "temp_bed", "temp_chamber", "temp_nozzle", "upload"})
        assert descriptor.firmware_tested == (
            "02.01.00.00", "02.01.01.07", "02.01.01.13", "02.02.00.03")
        assert 704 in [c["code"] for c in descriptor.error_codes]
        assert len(descriptor.error_codes) >= 70
        assert h.catalog_entry(plugin_id)["enabled"] is True
        for other_id, other_type in (
                ("spooler.printer.elegoo.cc1", "cc1"),
                ("spooler.printer.prusa.prusalink", "prusa"),
                ("spooler.printer.klipper.moonraker", "moonraker")):
            other = h.catalog_entry(other_id)
            assert other is not None and other["enabled"] is False
            assert other_id not in h.plugins
            assert registry.get(other_type) is None
        p = make_printer("cc2", "p1", "192.0.2.5", "Saved printer")
        assert p.printer_type == "cc2" and p.driver.type == "cc2"
        assert p.driver.label == "CC2 – Centauri Carbon 2 (MQTT)"
        p.connected = True
        p.driver._cc2_state = {
            "print_status": {"state": "printing", "print_duration": 10,
                             "remaining_time_sec": 100, "filename": "box.gcode"},
            "machine_status": {"status": 2, "sub_status": 2075},
        }
        p.driver._apply_cc2_status()
        p.status = p.driver.status
        p._snapshot = None
        assert p.to_dict()["state"] == "printing"
        state_file = Path(persistence.DATA_DIR) / catalog_mod.STATE_FILE_NAME
        assert json.loads(state_file.read_text())["overrides"] == {plugin_id: True}
    finally:
        await h.discard(plugin_id)


async def test_saved_cc2_printer_respects_explicitly_disabled_cc2_plugin(tmp_path):
    import shutil

    from printers import registry

    plugin_id = "spooler.printer.elegoo.cc2"
    bundled = tmp_path / "bundled"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins"
    user.mkdir()
    persistence.PRINTERS_FILE.write_text(json.dumps([_saved_printer(ptype="cc2")]))
    state_file = Path(persistence.DATA_DIR) / catalog_mod.STATE_FILE_NAME
    state_file.write_text(json.dumps({"version": 1, "overrides": {plugin_id: False}}))

    h = make_host(user, bundled)
    assert await h.load_all() == []
    assert plugin_id not in h.plugins
    assert h.catalog_entry(plugin_id)["enabled"] is False
    assert registry.get("cc2") is None
    assert json.loads(state_file.read_text())["overrides"] == {plugin_id: False}


async def test_defaults_are_bundled_disabled_user_enabled_without_state_file(tmp_path):
    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "bundled")
    write_plugin(user, "user-plugin")
    assert list(Path(persistence.DATA_DIR).glob("plugin-state*.json")) == []

    h = make_host(user, bundled)
    assert await h.load_all() == ["user-plugin"]
    assert "bundled" not in h.plugins
    assert list(Path(persistence.DATA_DIR).glob("plugin-state*.json")) == []


async def test_explicit_enable_and_disable_survive_host_restarts(tmp_path):
    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "bundled")
    write_plugin(user, "user-plugin")

    h = make_host(user, bundled)
    assert await h.load_all() == ["user-plugin"]
    assert await h.enable("bundled") is h.plugins["bundled"]
    assert await h.set_enabled("user-plugin", False) is None
    assert "user-plugin" not in h.plugins
    state_file = Path(persistence.DATA_DIR) / catalog_mod.STATE_FILE_NAME
    assert state_file.exists()
    data = json.loads(state_file.read_text())
    assert data["overrides"] == {"bundled": True, "user-plugin": False}

    h2 = make_host(user, bundled)
    assert await h2.load_all() == ["bundled"]
    assert "user-plugin" not in h2.plugins
    assert h2.catalog_entry("bundled")["enabled"] is True
    assert h2.catalog_entry("user-plugin")["enabled"] is False


async def test_unknown_state_entries_and_version_changes_are_kept(tmp_path):
    bundled, user = make_roots(tmp_path)
    write_plugin(user, "keep", version="1.0.0")
    state_file = Path(persistence.DATA_DIR) / catalog_mod.STATE_FILE_NAME
    state_file.write_text(json.dumps({
        "version": 1,
        "overrides": {"future-plugin": True, "keep": True, "bad id": False,
                      "also-bad": "yes"},
    }))

    h = make_host(user, bundled)
    assert await h.load_all() == ["keep"]
    await h.set_enabled("keep", False)
    saved = json.loads(state_file.read_text())["overrides"]
    assert saved["future-plugin"] is True          # unknown valid id kept
    assert "bad id" not in saved and "also-bad" not in saved

    # A version change keeps the same id's explicit enablement and data.
    (user / "keep" / "plugin.toml").write_text(
        (user / "keep" / "plugin.toml").read_text().replace("1.0.0", "2.0.0"))
    await h.set_enabled("keep", True)
    h2 = make_host(user, bundled)
    assert await h2.load_all() == ["keep"]
    assert h2.plugins["keep"].manifest.version == "2.0.0"


async def test_malformed_state_file_falls_back_to_defaults(tmp_path):
    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "bundled")
    write_plugin(user, "user-plugin")
    state_file = Path(persistence.DATA_DIR) / catalog_mod.STATE_FILE_NAME
    state_file.write_text("{not json")
    h = make_host(user, bundled)
    assert await h.load_all() == ["user-plugin"]
    assert "bundled" not in h.plugins


# ── enable/disable behaviour and cleanup ───────────────────────────────────

async def test_enable_disable_are_idempotent_and_clean_up_runtime_state(tmp_path):
    bundled, user = make_roots(tmp_path)
    write_plugin(user, "ui-plugin", entry="""
        import asyncio

        task = None
        setup_calls = 0

        def on_stop(payload):
            pass

        def setup(core):
            global task, setup_calls
            setup_calls += 1
            core.on("lifecycle:stop", on_stop)
            task = core.tasks.spawn(asyncio.sleep(60))
            core.ui.set("nav.page", "main", {
                "permission": "view",
                "components": [{"component": "text", "data": {"text": "hi"}}],
            })
    """, extra='''
        [[ui]]
        slot = "nav.page"
        label = "UI"
        permission = "view"
    ''')
    h = make_host(user, bundled)
    assert await h.load_all() == ["ui-plugin"]
    loaded = h.plugins["ui-plugin"]
    task = loaded.module.task
    assert h.ui_snapshot({"view"}, set())["slots"]

    await h.disable_plugin("ui-plugin", reason="test")
    assert "ui-plugin" not in h.plugins
    assert loaded.state == host_mod.DISABLED
    assert task.cancelled()
    assert h.ui_snapshot({"view"}, set())["slots"] == []
    assert h.catalog_entry("ui-plugin")["state"] == "disabled"
    assert h.catalog_entry("ui-plugin")["enabled"] is False

    # Idempotent second disable, then explicit enable loads it again.
    await h.disable_plugin("ui-plugin")
    await h.set_enabled("ui-plugin", True)
    assert "ui-plugin" in h.plugins
    assert h.plugins["ui-plugin"].state == host_mod.STARTED
    assert h.catalog_entry("ui-plugin")["enabled"] is True
    assert h.ui_snapshot({"view"}, set())["slots"]


async def test_disabling_a_bundled_plugin_before_loading_just_persists(tmp_path):
    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "bundled")
    h = make_host(user, bundled)
    await h.load_all()
    await h.disable_plugin("bundled")                  # already disabled: no-op
    await h.disable_plugin("bundled")
    assert h.catalog_entry("bundled")["enabled"] is False
    assert await h.load_all() == []


async def test_enable_failure_cleans_up_and_reports_readable_error(tmp_path):
    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "broken", entry="""
        def setup(core):
            raise RuntimeError("setup exploded")
    """)
    h = make_host(user, bundled)
    await h.load_all()
    with pytest.raises(host_mod.PluginLoadError, match="setup exploded"):
        await h.enable("broken")
    # A failed enable must not persist enablement and retry on every restart.
    assert h.catalog_entry("broken")["enabled"] is False
    assert "broken" not in catalog_mod.load_overrides()
    assert h.catalog_entry("broken")["state"] == "disabled"
    loaded = h.plugins["broken"]
    assert loaded.state == host_mod.DISABLED
    assert "setup exploded" in (loaded.error or "")
    assert not h.ui_snapshot({"view"}, set())["slots"]
    h2 = make_host(user, bundled)
    assert await h2.load_all() == []
    assert h2.catalog_entry("broken")["enabled"] is False
    # Retry/cleanup does not leave driver state behind.
    await h.disable_plugin("broken")
    assert "broken" not in h.plugins


async def test_dependency_on_disabled_bundled_plugin_is_refused_actionably(tmp_path):
    bundled, user = make_roots(tmp_path)
    dep_sentinel = tmp_path / "dep-ran"
    app_sentinel = tmp_path / "app-ran"
    write_plugin(bundled, "dep", entry=sentinel_entry(dep_sentinel))
    write_plugin(user, "app", requires=["plugin:dep"], entry=sentinel_entry(app_sentinel))

    h = make_host(user, bundled)
    assert await h.load_all() == []
    assert not dep_sentinel.exists() and not app_sentinel.exists()
    assert "app" not in h.plugins and "dep" not in h.plugins
    errors = "\n".join(message for _, message in h.errors)
    assert "disabled" in errors and "enable 'dep' first" in errors
    entry = h.catalog_entry("app")
    assert entry["enabled"] is True and entry["state"] == "disabled"
    assert "disabled" in (entry["error"] or "")

    with pytest.raises(host_mod.PluginLoadError, match="enable 'dep' first"):
        await h.enable("app")
    assert not dep_sentinel.exists() and not app_sentinel.exists()
    assert await h.enable("dep") is h.plugins["dep"]
    assert await h.enable("app") is h.plugins["app"]
    assert dep_sentinel.read_text() == "setup"
    assert app_sentinel.read_text() == "setup"


async def test_enable_loads_enabled_user_dependencies_in_order(tmp_path):
    bundled, user = make_roots(tmp_path)
    order = tmp_path / "order.txt"
    write_plugin(user, "base", entry=(
        f"open({str(order)!r}, 'a').write('a')\n"
        "def setup(core):\n    pass\n"))
    write_plugin(user, "app", requires=["plugin:base"], entry=(
        f"open({str(order)!r}, 'a').write('b')\n"
        "def setup(core):\n    pass\n"))
    h = make_host(user, bundled)
    assert await h.enable("app") is h.plugins["app"]
    assert set(h.plugins) == {"base", "app"}
    assert order.read_text() == "ab"


# ── duplicate ids/types across bundled and user sources ────────────────────

async def test_duplicate_plugin_id_across_sources_refuses_both_copies(tmp_path):
    bundled, user = make_roots(tmp_path)
    b_sentinel = tmp_path / "bundled-ran"
    u_sentinel = tmp_path / "user-ran"
    write_plugin(bundled, "same", name="Bundled copy", entry=sentinel_entry(b_sentinel))
    write_plugin(user, "same", name="User copy", entry=sentinel_entry(u_sentinel))

    h = make_host(user, bundled)
    assert await h.load_all() == []
    assert not b_sentinel.exists() and not u_sentinel.exists()
    assert h.plugins == {}
    status = h.status()
    assert status["plugins"] == []
    refused = {r["directory"]: r["error"] for r in status["refused"]}
    assert set(refused) == {"same"} or len(status["refused"]) == 2
    errors = "\n".join(message for _, message in h.errors)
    assert "duplicate plugin id 'same'" in errors
    assert "bundled" in errors and "user" in errors and "neither copy" in errors


async def test_duplicate_driver_type_across_sources_refuses_both_copies(tmp_path):
    bundled, user = make_roots(tmp_path)
    b_sentinel = tmp_path / "bundled-ran"
    u_sentinel = tmp_path / "user-ran"
    write_plugin(bundled, "bundled-driver", driver=driver_block("shared", ("layer",)),
                 entry=sentinel_entry(b_sentinel))
    write_plugin(user, "user-driver", driver=driver_block("shared", ("layer",)),
                 entry=sentinel_entry(u_sentinel))

    h = make_host(user, bundled)
    assert await h.load_all() == []
    assert not b_sentinel.exists() and not u_sentinel.exists()
    from printers import registry
    assert registry.get("shared") is None
    errors = "\n".join(message for _, message in h.errors)
    assert "duplicate driver type 'shared'" in errors
    assert "bundled" in errors and "user" in errors


# ── driver plugin in-use guard and driver metadata ─────────────────────────

async def test_disabling_driver_plugin_used_by_configured_or_live_printer_is_blocked(tmp_path):
    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "bundled-driver", driver=driver_block(),
                 entry=DRIVER_CODE)
    h = make_host(user, bundled)
    await h.load_all()
    await h.enable("bundled-driver")
    from printers import registry
    assert registry.get("example") is not None

    persistence.PRINTERS_FILE.write_text(json.dumps([{
        "id": "p1", "ip": "192.0.2.5", "name": "Shop printer",
        "printer_type": "example", "access_code": "", "auto_light": False}]))
    with pytest.raises(host_mod.PluginInUse) as caught:
        await h.disable_plugin("bundled-driver")
    message = str(caught.value)
    assert "Shop printer" in message and "p1" in message and "example" in message
    assert h.plugins["bundled-driver"].state == host_mod.STARTED
    assert registry.get("example") is not None
    assert h.catalog_entry("bundled-driver")["enabled"] is True

    persistence.PRINTERS_FILE.write_text("[]")
    state.printers["p2"] = FakePrinter("p2", "example", "Live printer")
    try:
        with pytest.raises(host_mod.PluginInUse, match=r"Live printer.*p2"):
            await h.disable_plugin("bundled-driver")
        state.printers.pop("p2")
        await h.disable_plugin("bundled-driver")
    finally:
        state.printers.clear()
    assert "bundled-driver" not in h.plugins
    assert registry.get("example") is None
    assert h.catalog_entry("bundled-driver")["state"] == "disabled"


def test_driver_manifest_metadata_is_validated_and_kept_optional(tmp_path):
    d = tmp_path / "example"
    d.mkdir()
    (d / "plugin.py").write_text("def setup(core):\n    pass\n")
    base = (
        'id = "example"\nname = "Example"\nversion = "1.0.0"\napi_version = 1\n'
        '[driver]\ntype = "example"\ncapabilities = ["temp_nozzle", "layer"]\n'
    )
    minimal = manifest_mod.parse(base.encode(), d)
    assert minimal.driver is not None
    assert minimal.driver.label is None
    assert minimal.driver.access_code_required is False
    assert minimal.driver.model_hints == ()
    assert minimal.driver.experimental is False

    full = base + (
        'label = "Example printer"\naccess_code_label = "PIN"\n'
        'access_code_required = true\naccess_code_hint = "On the label"\n'
        'model_hints = ["E1", "E2"]\nexperimental = true\n')
    parsed = manifest_mod.parse(full.encode(), d)
    spec = parsed.driver
    assert spec is not None
    assert (spec.label, spec.access_code_label, spec.access_code_required,
            spec.access_code_hint, spec.model_hints, spec.experimental) == (
        "Example printer", "PIN", True, "On the label", ("E1", "E2"), True)

    bad_cases = [
        ('label = 1', "label must be a string"),
        ('label = ""', "label must not be empty"),
        (f'label = "{"x" * 121}"', "label is longer"),
        ('access_code_label = []', "access_code_label must be a string"),
        ('access_code_required = "yes"', "true or false"),
        ('access_code_hint = 3', "access_code_hint must be a string"),
        ('model_hints = "E1"', "model_hints must be a list"),
        ('model_hints = [1]', "only strings"),
        ('model_hints = [""]', "empty strings"),
        ('experimental = "yes"', "true or false"),
        ('model_hints = ["E1", "E1"]', "lists 'E1' twice"),
        (f'model_hints = [{"x" * 81!r}]', "longer than 80"),
        ('access_code_required = true\nextra = 1', "unknown key"),
    ]
    for snippet, message in bad_cases:
        toml = base + snippet + "\n"
        with pytest.raises(manifest_mod.PluginError, match=message):
            manifest_mod.parse(toml.encode(), d)

    too_many = "model_hints = [" + ", ".join(f'"m{i}"' for i in range(33)) + "]\n"
    with pytest.raises(manifest_mod.PluginError, match="at most 32"):
        manifest_mod.parse((base + too_many).encode(), d)


# ── API catalog visibility ─────────────────────────────────────────────────

async def _http_call(method, path, cookie=None, body=None):
    import httpx

    raw = json.dumps(body).encode() if body is not None else None
    headers = {"Cookie": f"{auth.SESSION_COOKIE}={cookie}"} if cookie else {}
    if raw is not None:
        headers["Content-Type"] = "application/json"
    app = transport.create_app()
    async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
            base_url="http://test") as c:
        r = await c.request(method, path, headers=headers, content=raw)
    try:
        data = r.json() if r.content else None
    except Exception:
        data = None
    return r.status_code, data


async def test_plugin_list_api_includes_disabled_catalog_metadata(
        tmp_path, monkeypatch):
    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "bundled-driver", name="Bundled driver",
                 driver=driver_block(), entry=DRIVER_CODE)
    write_plugin(user, "user-plugin", entry="def setup(core):\n    pass\n")
    h = make_host(user, bundled)
    assert await h.load_all() == ["user-plugin"]
    monkeypatch.setattr(host_mod, "host", h)
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("boss", "secret1", "admin")
    cookie = auth._create_session("boss")
    try:
        status, data = await _http_call("GET", "/api/plugins", cookie)
        assert status == 200, data
        by_id = {p["id"]: p for p in data["plugins"]}
        bundled_view = by_id["bundled-driver"]
        assert bundled_view["version"] == "1.0.0"
        assert bundled_view["state"] == "disabled"
        assert bundled_view["source"] == "bundled"
        assert bundled_view["enabled"] is False
        assert bundled_view["driver"]["type"] == "example"
        assert bundled_view["driver"]["capabilities"] == ["layer", "temp_nozzle"]
        assert bundled_view["driver"]["label"] == "Manifest label"
        assert bundled_view["groups"] == [] and bundled_view["fields"] == []
        user_view = by_id["user-plugin"]
        assert user_view["state"] == "started"
        assert user_view["source"] == "user" and user_view["enabled"] is True
    finally:
        auth._sessions.clear()


async def test_printer_types_api_lists_disabled_driver_manifests_and_factory_metadata(
        tmp_path, monkeypatch):
    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "bundled-driver", name="Bundled driver",
                 driver=driver_block(),
                 entry=DRIVER_CODE.replace('    label = "Factory label"\n',
                                           '    label = "Factory label"\n    experimental = True\n'))
    h = make_host(user, bundled)
    assert await h.load_all() == []
    monkeypatch.setattr(host_mod, "host", h)
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)

    status, data = await _http_call("GET", "/api/printer-types")
    assert status == 200, data
    by_type = {item["type"]: item for item in data}
    disabled = by_type["example"]
    assert disabled["name"] == "Manifest label"
    assert disabled["experimental"] is False
    assert disabled["capabilities"] == ["layer", "temp_nozzle"]
    assert disabled["access_code_label"] == "Manifest code"
    assert disabled["access_code_required"] is True
    assert disabled["access_code_hint"] == "Manifest hint"
    assert disabled["model_hints"] == ["manifest-m1"]
    assert disabled["manufacturer"] is None and disabled["model"] is None
    assert disabled["builtin"] is False and disabled["plugin"] == "bundled-driver"
    assert disabled["enabled"] is False and disabled["source"] == "bundled"
    assert set(by_type) == {"example"}

    await h.enable("bundled-driver")
    loaded = h.plugins["bundled-driver"]
    loaded = await h.enable_driver_type("example")
    assert loaded is h.plugins["bundled-driver"]
    assert await h.enable_driver_type("cc1") is None
    from printers import registry
    try:
        assert registry.get("example").metadata.label == "Factory label"
        status, data = await _http_call("GET", "/api/printer-types")
        assert status == 200
        active = {item["type"]: item for item in data}["example"]
        # Active descriptors use the factory's metadata, now enabled and sourced.
        assert active["name"] == "Factory label"
        assert active["access_code_label"] == "Access code"
        assert active["model_hints"] == ["m1"]
        assert active["enabled"] is True and active["source"] == "bundled"
        assert active["plugin"] == "bundled-driver"
        assert active["experimental"] is True
    finally:
        await h.disable_plugin("bundled-driver")


async def test_printer_types_survives_catalog_failure_and_records_it(
        tmp_path, monkeypatch, caplog):
    import diagnostics

    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "bundled-driver", driver=driver_block())
    write_plugin(user, "active-driver", driver=driver_block(driver_type="active"),
                 entry=DRIVER_CODE)
    h = make_host(user, bundled)
    assert await h.load_all() == ["active-driver"]
    monkeypatch.setattr(host_mod, "host", h)

    def broken_catalog():
        raise RuntimeError("catalog exploded")

    monkeypatch.setattr(h, "catalog", broken_catalog)
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    diagnostics.clear_records()
    status, data = await _http_call("GET", "/api/printer-types")
    assert status == 200, data
    types = {item["type"] for item in data}
    assert "active" in types and "example" not in types
    records = [r for r in diagnostics.recent_records()
               if r["subsystem"] == "plugin" and r["code"] == "catalog_failed"]
    assert len(records) == 1 and "catalog exploded" in records[0]["message"]
    assert any("catalog" in r.message and "catalog exploded" in r.message
               for r in caplog.records)


# ── enable/disable API and bundled removal ─────────────────────────────────

async def test_plugin_enable_disable_api_permissions_and_views(tmp_path, monkeypatch):
    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "bundled-feature", name="Bundled feature",
                 entry="def setup(core):\n    pass\n")
    write_plugin(bundled, "other-feature", name="Other feature",
                 entry="def setup(core):\n    pass\n")
    write_plugin(user, "user-feature", name="User feature",
                 entry="def setup(core):\n    pass\n")
    h = make_host(user, bundled)
    assert await h.load_all() == ["user-feature"]
    monkeypatch.setattr(host_mod, "host", h)
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("boss", "secret1", "admin")
    users.create_user("kid", "secret1", "operator")
    boss = auth._create_session("boss")
    kid = auth._create_session("kid")
    try:
        status, data = await _http_call(
            "PATCH", "/api/plugins/bundled-feature", kid, {"enabled": True})
        assert status == 403 and data["need"] == "plugins.install"

        status, data = await _http_call(
            "PATCH", "/api/plugins/bundled-feature", boss, {"enabled": "yes"})
        assert status == 400 and "enabled" in data["error"]
        status, data = await _http_call(
            "PATCH", "/api/plugins/missing", boss, {"enabled": True})
        assert status == 404

        status, view = await _http_call(
            "PATCH", "/api/plugins/bundled-feature", boss, {"enabled": True})
        assert status == 200, view
        assert view["id"] == "bundled-feature"
        assert view["state"] == "started" and view["enabled"] is True
        assert view["source"] == "bundled" and view["fields"] == []
        assert "bundled-feature" in h.plugins
        assert "other-feature" not in h.plugins

        status, data = await _http_call("GET", "/api/plugins", boss)
        assert status == 200
        by_id = {p["id"]: p for p in data["plugins"]}
        assert by_id["other-feature"]["enabled"] is False
        assert by_id["other-feature"]["state"] == "disabled"
        assert by_id["other-feature"]["source"] == "bundled"
        assert by_id["other-feature"]["fields"] == []

        status, view = await _http_call(
            "PATCH", "/api/plugins/bundled-feature", boss, {"enabled": False})
        assert status == 200, view
        assert view["state"] == "disabled" and view["enabled"] is False
        assert view["source"] == "bundled"
        assert "bundled-feature" not in h.plugins
        assert h.catalog_entry("bundled-feature")["enabled"] is False
        # A disabled catalog entry still has a readable settings view.
        status, view = await _http_call(
            "GET", "/api/plugins/bundled-feature/settings", boss)
        assert status == 200 and view["state"] == "disabled"
        assert view["enabled"] is False

        # A disabled user plugin can still be removed from Settings → Plugins.
        status, view = await _http_call(
            "PATCH", "/api/plugins/user-feature", boss, {"enabled": False})
        assert status == 200 and view["state"] == "disabled"
        status, data = await _http_call(
            "DELETE", "/api/plugins/user-feature", boss)
        assert status == 200 and data["ok"] is True
        assert not (user / "user-feature").exists()
        assert "user-feature" not in {p["id"] for p in h.list_settings_views()}

        monkeypatch.setattr(auth, "AUTH_ENABLED", False)
        status, data = await _http_call(
            "PATCH", "/api/plugins/other-feature", None, {"enabled": True})
        assert status == 403 and "login" in data["error"].lower()
        assert "other-feature" not in h.plugins
    finally:
        auth._sessions.clear()


async def test_plugin_patch_refuses_in_use_and_required_cases(tmp_path, monkeypatch):
    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "bundled-driver", name="Bundled driver",
                 driver=driver_block(), entry=DRIVER_CODE)
    write_plugin(bundled, "bundled-dep", name="Bundled dep")
    write_plugin(bundled, "blocked-app", name="Blocked app",
                 requires=["plugin:bundled-dep"])
    write_plugin(user, "base", name="Base")
    write_plugin(user, "app", name="App", requires=["plugin:base"])
    h = make_host(user, bundled)
    assert set(await h.load_all()) == {"base", "app"}
    monkeypatch.setattr(host_mod, "host", h)
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("boss", "secret1", "admin")
    boss = auth._create_session("boss")
    try:
        status, view = await _http_call(
            "PATCH", "/api/plugins/bundled-driver", boss, {"enabled": True})
        assert status == 200, view
        persistence.PRINTERS_FILE.write_text(json.dumps([{
            "id": "p1", "ip": "192.0.2.5", "name": "Shop printer",
            "printer_type": "example", "access_code": "", "auto_light": False}]))
        status, data = await _http_call(
            "PATCH", "/api/plugins/bundled-driver", boss, {"enabled": False})
        assert status == 409
        assert "Shop printer" in data["error"] and "p1" in data["error"]
        assert h.plugins["bundled-driver"].state == host_mod.STARTED
        assert h.catalog_entry("bundled-driver")["enabled"] is True

        persistence.PRINTERS_FILE.write_text("[]")
        status, view = await _http_call(
            "PATCH", "/api/plugins/bundled-driver", boss, {"enabled": False})
        assert status == 200 and view["state"] == "disabled"

        status, data = await _http_call(
            "PATCH", "/api/plugins/base", boss, {"enabled": False})
        assert status == 409 and "app requires plugin 'base'" in data["error"]
        assert "base" in h.plugins

        status, data = await _http_call(
            "PATCH", "/api/plugins/blocked-app", boss, {"enabled": True})
        assert status == 400 and "enable 'bundled-dep' first" in data["error"]
        assert "blocked-app" not in h.plugins
    finally:
        auth._sessions.clear()


async def test_bundled_plugins_cannot_be_removed(tmp_path, monkeypatch):
    from plugins import install as install_mod

    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "bundled", name="Bundled")
    write_plugin(bundled, "bundled-driver", name="Bundled driver",
                 driver=driver_block(), entry=DRIVER_CODE)
    h = make_host(user, bundled)
    assert await h.load_all() == []
    monkeypatch.setattr(host_mod, "host", h)
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("boss", "secret1", "admin")
    boss = auth._create_session("boss")
    try:
        for plugin_id in ("bundled", "bundled-driver"):
            status, data = await _http_call(
                "DELETE", f"/api/plugins/{plugin_id}", boss)
            assert status == 400
            assert "Bundled plugins cannot be removed" in data["error"]
            assert (bundled / plugin_id).is_dir()
            assert h.catalog_entry(plugin_id) is not None
            with pytest.raises(install_mod.PluginInstallError,
                               match="Bundled plugins cannot be removed"):
                await install_mod.uninstall(h, plugin_id)

        # Even while running, a bundled plugin is not removable.
        await h.enable("bundled-driver")
        assert "bundled-driver" in h.plugins
        status, data = await _http_call(
            "DELETE", "/api/plugins/bundled-driver", boss)
        assert status == 400
        assert "Bundled plugins cannot be removed" in data["error"]
        assert "bundled-driver" in h.plugins
        assert (bundled / "bundled-driver").is_dir()
        await h.disable_plugin("bundled-driver")
    finally:
        auth._sessions.clear()


# ── Add printer enables the chosen driver plugin ───────────────────────────

class _WS:
    _spooler_user = ""

    def __init__(self):
        self.sent: list[dict] = []

    async def send(self, data):
        self.sent.append(json.loads(data))


async def _add_printer(ws, printer_type, ip="192.0.2.5", name="Shop printer",
                       access_code="secret"):
    from httpd import ws_handler
    await ws_handler.handle_browser_message(ws, json.dumps({
        "action": "add_printer", "ip": ip, "name": name,
        "printer_type": printer_type, "access_code": access_code}))


async def _cleanup_printers():
    for printer in list(state.printers.values()):
        try:
            await printer.aclose()
        except Exception:
            pass
    state.printers.clear()


async def test_add_printer_enables_the_chosen_disabled_driver_plugin(
        tmp_path, monkeypatch):
    from httpd import ws_handler
    from printers import registry

    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "bundled-driver", name="Bundled driver",
                 driver=driver_block(), entry=DRIVER_CODE)
    write_plugin(bundled, "second-driver", name="Second driver",
                 driver=driver_block("other"), entry=DRIVER_CODE)
    h = make_host(user, bundled)
    assert await h.load_all() == []
    assert registry.get("example") is None and registry.get("other") is None
    monkeypatch.setattr(host_mod, "host", h)
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
    try:
        ws = _WS()
        await _add_printer(ws, "example")
        assert not any(m["type"] == "error" for m in ws.sent), ws.sent
        assert any(m["type"] == "info" and "Adding" in m["message"]
                   for m in ws.sent)
        assert h.catalog_entry("bundled-driver")["enabled"] is True
        assert h.plugins["bundled-driver"].state == host_mod.STARTED
        assert registry.get("example") is not None
        # Only the chosen driver plugin was enabled.
        assert h.catalog_entry("second-driver")["enabled"] is False
        assert "second-driver" not in h.plugins
        assert registry.get("other") is None
        assert len(state.printers) == 1
        printer = next(iter(state.printers.values()))
        assert printer.printer_type == "example"
        assert printer.ip == "192.0.2.5"
        saved = persistence.load_printers()
        assert len(saved) == 1
        assert saved[0]["printer_type"] == "example"
        assert saved[0]["name"] == "Shop printer"
    finally:
        await _cleanup_printers()
        persistence.PRINTERS_FILE.write_text("[]")
        await h.disable_plugin("bundled-driver")


async def test_add_printer_enables_the_bundled_prusalink_plugin(tmp_path, monkeypatch):
    import shutil

    from httpd import ws_handler
    from printers import registry

    bundled = tmp_path / "bundled"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins"
    user.mkdir()
    h = make_host(user, bundled)
    assert await h.load_all() == []
    assert registry.get("prusa") is None
    monkeypatch.setattr(host_mod, "host", h)
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)

    class StubPrinter:
        supports_light = False
        auto_light = False

        def __init__(self, ptype, pid, ip, name, access_code=""):
            self.printer_type, self.id, self.ip, self.name = ptype, pid, ip, name
            self.access_code = access_code
            self._task = None

        async def start(self):
            pass

        async def aclose(self):
            pass

        async def _broadcast_state(self):
            pass

    created = []
    monkeypatch.setattr(
        ws_handler, "make_printer",
        lambda ptype, pid, ip, name, access_code="": created.append(
            StubPrinter(ptype, pid, ip, name, access_code)) or created[-1])
    plugin_id = "spooler.printer.prusa.prusalink"
    try:
        ws = _WS()
        await _add_printer(ws, "prusa", ip="192.0.2.9", name="PrusaLink",
                           access_code="secret")
        assert not any(m["type"] == "error" for m in ws.sent), ws.sent
        assert h.catalog_entry(plugin_id)["enabled"] is True
        assert h.plugins[plugin_id].state == host_mod.STARTED
        descriptor = registry.get("prusa")
        assert descriptor is not None and descriptor.plugin == plugin_id
        assert created and created[0].printer_type == "prusa"
        saved = persistence.load_printers()
        assert len(saved) == 1 and saved[0]["printer_type"] == "prusa"
    finally:
        await _cleanup_printers()
        persistence.PRINTERS_FILE.write_text("[]")
        await h.disable_plugin(plugin_id)


async def test_add_printer_enable_failure_leaves_no_printer_saved(
        tmp_path, monkeypatch):
    from httpd import ws_handler
    from printers import registry

    bundled, user = make_roots(tmp_path)
    write_plugin(bundled, "broken-driver", name="Broken driver",
                 driver=driver_block("broken"), entry="""
        def setup(core):
            raise RuntimeError("setup exploded")
    """)
    h = make_host(user, bundled)
    assert await h.load_all() == []
    monkeypatch.setattr(host_mod, "host", h)
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
    try:
        ws = _WS()
        await _add_printer(ws, "broken")
        errors = [m["message"] for m in ws.sent if m["type"] == "error"]
        assert errors and "setup exploded" in errors[0]
        assert state.printers == {}
        assert persistence.load_printers() == []
        assert registry.get("broken") is None
    finally:
        await _cleanup_printers()


async def test_add_printer_keeps_existing_manual_type_behavior(
        tmp_path, monkeypatch):
    from httpd import ws_handler
    from printers import registry

    import shutil
    bundled = tmp_path / "bundled"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins"
    user.mkdir()
    write_plugin(bundled, "unused", name="Unused",
                 driver=driver_block("unused"), entry=DRIVER_CODE)
    h = make_host(user, bundled)
    assert await h.load_all() == []
    plugin_id = "spooler.printer.elegoo.cc2"
    await h.enable(plugin_id)
    assert registry.get("cc2") is not None
    monkeypatch.setattr(host_mod, "host", h)
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)

    class StubPrinter:
        supports_light = True
        auto_light = False

        def __init__(self, ptype, pid, ip, name, access_code):
            self.printer_type = ptype
            self.id = pid
            self.ip = ip
            self.name = name
            self.access_code = access_code
            self.started = False
            self._task = None

        async def start(self):
            self.started = True

    created = []

    def fake_make_printer(ptype, pid, ip, name, access_code=""):
        printer = StubPrinter(ptype, pid, ip, name, access_code)
        created.append(printer)
        return printer

    monkeypatch.setattr(ws_handler, "make_printer", fake_make_printer)
    try:
        ws = _WS()
        await _add_printer(ws, "cc2", ip="192.0.2.9", name="CC2",
                           access_code="secret")
        assert not any(m["type"] == "error" for m in ws.sent), ws.sent
        assert len(created) == 1
        assert created[0].printer_type == "cc2"
        assert len(state.printers) == 1
        saved = persistence.load_printers()
        assert len(saved) == 1 and saved[0]["printer_type"] == "cc2"
        assert "unused" not in h.plugins
        assert registry.get("unused") is None

        # An unknown type is still refused without saving or enabling anything.
        state.printers.clear()
        persistence.PRINTERS_FILE.write_text("[]")
        ws = _WS()
        await _add_printer(ws, "nope", ip="192.0.2.10")
        assert any(m["type"] == "error" and "Unknown printer type" in m["message"]
                   for m in ws.sent)
        assert state.printers == {}
        assert persistence.load_printers() == []
    finally:
        await _cleanup_printers()
        await h.discard(plugin_id)
