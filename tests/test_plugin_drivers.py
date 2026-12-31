"""Plugin drivers (#183 slice 2): manifest, registration, lifecycle and API."""

import asyncio
import io
import json
import textwrap
import zipfile

import pytest

import auth
import persistence
import state
from plugins import host as host_mod
from plugins import manifest as manifest_mod
from printers import registry
from printers.base import PluginDriverConnection


def driver_toml(plugin_id="example-driver", driver_type="example",
                capabilities=("temp_nozzle", "layer"), name="Example driver",
                version="1.0.0"):
    caps = ", ".join(f'"{c}"' for c in capabilities)
    return (
        f'id = "{plugin_id}"\nname = "{name}"\nversion = "{version}"\n'
        f'api_version = 1\nentry = "plugin.py"\n\n'
        f'[driver]\ntype = "{driver_type}"\ncapabilities = [{caps}]\n'
    )


DRIVER_CODE = '''
import asyncio


class ExampleDriver:
    error_class = None
    label = "Example - simulated printer"
    limits = {"nozzle": {"max": 300, "assumed": True}}
    controls_verified = True
    estimated_filament = False
    experimental = True
    tray_slots = 0
    silence_timeout_s = 30
    access_code_label = "Access code"
    access_code_required = True
    model_hints = ("example",)
    firmware_tested = ("1.*",)
    firmware_notes = {"1.*": "Tested firmware"}
    error_codes = ({"code": 7, "category": "example", "message": "Simulated fault",
                    "action": "Check the example."},)

    def __init__(self, config):
        self.config = dict(config)
        self.host = None
        self.commands = []
        self.events = []
        self._stop = None
        self.ready = asyncio.Event()
        self.error = None

    async def connect(self, host=None):
        if host is not None:
            self.host = host
        self._stop = asyncio.Event()
        self.ready.clear()
        self.host.connected()
        await self.host.update({
            "state": "idle",
            "temps": {"nozzle": 21.0, "bed": 20.0},
            "print": {"filename": None},
            "firmware_version": "1.0",
        })
        self.ready.set()
        await self._stop.wait()

    async def close(self):
        self.events.append("close")
        if self._stop is not None:
            self._stop.set()

    async def set_light(self, on):
        if self.error:
            raise self.error_class(self.error)
        self.commands.append(("light", on))
        return True

    async def pause(self):
        self.commands.append(("pause", None))
        return True


def setup(core):
    ExampleDriver.error_class = core.drivers.DriverError
    core.drivers.register(ExampleDriver)
'''


def make_driver_plugin(root, plugin_id="example-driver", driver_type="example",
                       capabilities=("temp_nozzle", "layer"),
                       entry=DRIVER_CODE, name="Example driver",
                       version="1.0.0"):
    d = root / plugin_id
    d.mkdir(exist_ok=True)
    toml = driver_toml(plugin_id, driver_type, capabilities, name, version)
    (d / "plugin.toml").write_text(toml)
    (d / "plugin.py").write_text(textwrap.dedent(entry).lstrip("\n"))
    return d


def saved_printers(entries):
    persistence.PRINTERS_FILE.write_text(json.dumps(entries))


def printer_entry(pid="ex1", ptype="example"):
    return {"id": pid, "ip": "192.0.2.5", "name": "Example one",
            "printer_type": ptype, "access_code": "secret", "auto_light": False}


async def until(check, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not check():
        if loop.time() > end:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


@pytest.fixture
def plugins_root(tmp_path):
    root = tmp_path / "plugins"
    root.mkdir()
    return root


async def _cleanup_printers():
    for p in list(state.printers.values()):
        try:
            await p.aclose()
        except Exception:
            pass


@pytest.mark.asyncio
async def test_example_plugin_driver_loads_starts_a_printer_and_survives_suspend(
        plugins_root):
    import shutil
    from pathlib import Path
    source = Path(__file__).resolve().parent.parent / "examples" / "plugins" / "example-driver"
    shutil.copytree(source, plugins_root / "example-driver")
    saved_printers([printer_entry()])
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    try:
        assert await h.load_all() == ["example-driver"]
        from printers import runtime
        assert await runtime.load_saved_printers() == ["ex1"]
        descriptor = registry.get("example")
        assert descriptor is not None
        assert descriptor.plugin == "example-driver" and descriptor.builtin is False
        assert descriptor.metadata.label == "Example - simulated printer"
        assert descriptor.metadata.controls_verified is True
        assert descriptor.metadata.experimental is False
        assert descriptor.metadata.access_code_label == "Access code"
        assert descriptor.metadata.access_code_required is True
        assert descriptor.capabilities == frozenset({
            "temp_nozzle", "temp_bed", "layer", "light"})

        p = state.printers["ex1"]
        assert isinstance(p, PluginDriverConnection)
        assert p.printer_type == "example"
        assert p.capabilities == frozenset({
            "temp_nozzle", "temp_bed", "layer", "light"})
        assert p._driver_metadata.label == "Example - simulated printer"
        assert p._driver_metadata.limits == {"nozzle": {"max": 300, "assumed": True}}
        assert p._driver_metadata.controls_verified is True
        assert p._driver_metadata.experimental is False
        assert p._driver_metadata.access_code_label == "Access code"
        assert p._driver_metadata.access_code_required is True
        assert p._driver_metadata.model_hints == ("example",)
        assert p.silence_timeout_s == 30
        await until(lambda: p.connected and p.driver.ready.is_set())
        assert p.driver.config["id"] == "ex1"
        assert p.driver.config["ip"] == "192.0.2.5"
        assert p.driver.config["name"] == "Example one"
        assert p.driver.config["access_code"] == "secret"
        data = p.to_dict()
        assert data["state"] == "idle" and data["nozzle_temp"] == 21.0
        assert data["capabilities"] == ["layer", "light", "temp_bed", "temp_nozzle"]
        assert await p.set_light(True) is True
        assert p.driver.light is True

        await h.suspend("example-driver")
        assert registry.get("example") is None
        assert "ex1" in state.printers and state.printers["ex1"].offline_reason is not None
        assert persistence.load_printers() == [printer_entry()]
        assert h.plugins["example-driver"].state == host_mod.SUSPENDED

        await h.resume("example-driver")
        assert registry.get("example") is not None
        p2 = state.printers["ex1"]
        await until(lambda: p2.connected and p2.driver.ready.is_set())

        await h.uninstall("example-driver")
        assert registry.get("example") is None
        # The config and the visible printer stay; only the session stops.
        assert persistence.load_printers() == [printer_entry()]
        assert "ex1" in state.printers and state.printers["ex1"].connected is False
    finally:
        await _cleanup_printers()
        await h.uninstall("example-driver")


@pytest.mark.asyncio
async def test_a_driver_plugin_must_register_a_factory_during_setup(plugins_root):
    make_driver_plugin(plugins_root, entry="def setup(core):\n    pass\n")
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    await h.load_all()
    loaded = h.plugins["example-driver"]
    assert loaded.state == host_mod.DISABLED
    assert "core.drivers.register" in (loaded.error or "")
    assert registry.get("example") is None


@pytest.mark.asyncio
async def test_driver_registration_is_refused_twice_or_without_a_driver_manifest(plugins_root):
    twice = """
        def setup(core):
            core.drivers.register(object)
            core.drivers.register(object)
    """
    make_driver_plugin(plugins_root, "twice", "twice", ("layer",), entry=twice)
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    await h.load_all()
    assert h.plugins["twice"].state == host_mod.DISABLED
    assert "twice" in (h.plugins["twice"].error or "").lower()
    assert registry.get("twice") is None

    d = plugins_root / "plain"
    d.mkdir()
    (d / "plugin.toml").write_text(
        'id = "plain"\nname = "Plain"\nversion = "1.0.0"\napi_version = 1\nentry = "plugin.py"\n')
    (d / "plugin.py").write_text("def setup(core):\n    core.drivers.register(object)\n")
    h2 = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    await h2.load_all()
    assert h2.plugins["plain"].state == host_mod.DISABLED
    assert "[driver]" in (h2.plugins["plain"].error or "")


@pytest.mark.asyncio
async def test_reserved_and_duplicate_driver_types_are_refused(plugins_root):
    make_driver_plugin(plugins_root, "shadow", "cc1", ("layer",))
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    assert await h.load_all() == []
    assert any("reserved" in error for _, error in h.errors)

    make_driver_plugin(plugins_root, "first", "dupe", ("layer",))
    make_driver_plugin(plugins_root, "second", "dupe", ("layer",))
    h2 = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    await h2.load_all()
    states = {pid: p.state for pid, p in h2.plugins.items() if pid in ("first", "second")}
    assert list(states.values()).count(host_mod.STARTED) == 1
    assert registry.get("dupe").plugin in ("first", "second")
    await h2.uninstall("first", remove_files=True)
    await h2.uninstall("second", remove_files=True)


def test_driver_manifest_is_parsed_and_validated(tmp_path):
    d = tmp_path / "example"
    d.mkdir()
    (d / "plugin.py").write_text("def setup(core):\n    pass\n")
    base = (
        'id = "example"\nname = "Example"\nversion = "1.0.0"\napi_version = 1\n'
        '[driver]\ntype = "example"\ncapabilities = ["temp_nozzle", "layer"]\n'
    )
    m = manifest_mod.parse(base.encode(), d)
    assert m.driver is not None
    assert (m.driver.type, m.driver.capabilities) == ("example", ("temp_nozzle", "layer"))

    for bad, message in [
        ('type = "example"\ncapabilities = ["teleport"]', "capability"),
        ('type = "Bad Type"\ncapabilities = ["layer"]', "driver type"),
        ('type = "example"\ncapabilities = ["layer", "layer"]', "twice"),
        ('type = "example"\ncapabilities = "layer"', "list"),
        ('type = "example"\ncapabilities = ["layer"]\nextra = 1', "unknown key"),
    ]:
        toml = (
            'id = "example"\nname = "Example"\nversion = "1.0.0"\napi_version = 1\n'
            '[driver]\n' + bad + '\n'
        )
        with pytest.raises(manifest_mod.PluginError, match=message):
            manifest_mod.parse(toml.encode(), d)


# ── the registered type list API used by Settings → Printers ────────────────

def _http_call(method, path, cookie=None):
    import httpx
    from httpd import transport
    headers = {"Content-Length": "0"}
    if cookie:
        headers["Cookie"] = f"{auth.SESSION_COOKIE}={cookie}"

    async def go():
        app = transport.create_app()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
                base_url="http://test") as c:
            return await c.request(method, path, headers=headers)

    r = asyncio.run(go())
    try:
        data = r.json() if r.content else None
    except Exception:
        data = None
    return r.status_code, data


def test_printer_types_api_lists_bundled_and_plugin_drivers(plugins_root, monkeypatch):
    make_driver_plugin(plugins_root)
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    asyncio.run(h.load_all())
    monkeypatch.setattr(host_mod, "host", h)
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    try:
        status, data = _http_call("GET", "/api/printer-types")
        assert status == 200, data
        by_type = {item["type"]: item for item in data}
        cc1 = by_type["cc1"]
        assert cc1["name"] == "CC1 – Centauri Carbon 1 (WebSocket/SDCP)"
        assert cc1["capabilities"] and "temp_nozzle" in cc1["capabilities"]
        assert cc1["access_code_required"] is False and cc1["builtin"] is False
        assert cc1["plugin"] == "spooler.printer.elegoo.cc1"
        assert cc1["enabled"] is False and cc1["source"] == "bundled"
        assert cc1["manufacturer"] == "Elegoo"
        assert cc1["model"] == "Centauri Carbon (CC1)"
        assert cc1["experimental"] is False
        cc2 = by_type["cc2"]
        assert cc2["builtin"] is False and cc2["enabled"] is False
        assert cc2["plugin"] == "spooler.printer.elegoo.cc2"
        assert cc2["source"] == "bundled"
        assert cc2["manufacturer"] == "Elegoo"
        assert cc2["model"] == "Centauri Carbon 2 (CC2)"
        assert cc2["experimental"] is False
        assert by_type["moonraker"]["experimental"] is True
        assert by_type["prusa"]["experimental"] is True
        assert cc2["access_code_label"] == "MQTT password"
        assert cc2["access_code_required"] is True
        assert cc2["access_code_hint"] == "12345"
        assert cc2["model_hints"] == ["centauri carbon 2"]
        plugin = by_type["example"]
        assert plugin["name"] == "Example - simulated printer"
        assert plugin["plugin"] == "example-driver" and plugin["builtin"] is False
        assert plugin["capabilities"] == ["layer", "temp_nozzle"]
        assert plugin["experimental"] is True
        assert plugin["access_code_label"] == "Access code"
        assert plugin["access_code_required"] is True
    finally:
        asyncio.run(h.uninstall("example-driver", remove_files=True))


def test_example_driver_directory_is_usable():
    from pathlib import Path
    source = Path(__file__).resolve().parent.parent / "examples" / "plugins" / "example-driver"
    m = manifest_mod.load(source)
    assert m.driver is not None and m.driver.type == "example"


@pytest.mark.asyncio
async def test_driver_plugin_upgrade_reconnects_printers_and_rollback_restores_them(
        plugins_root, tmp_path):
    from plugins import install as install_mod

    def driver_zip(version="1.0.0", label="Example V1", entry=DRIVER_CODE, name="example.zip"):
        toml = driver_toml(version=version)
        code = textwrap.dedent(entry).lstrip("\n")
        if label:
            code = code.replace('label = "Example - simulated printer"', f'label = "{label}"')
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("plugin.toml", toml)
            zf.writestr("plugin.py", code)
        path = tmp_path / name
        path.write_bytes(buf.getvalue())
        return path

    saved_printers([printer_entry()])
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    try:
        preview = install_mod.stage(h, driver_zip(), "v1.zip")
        result = await install_mod.confirm(h, preview["token"])
        assert result["ok"] is True
        assert registry.get("example").metadata.label == "Example V1"
        p = state.printers["ex1"]
        await until(lambda: p.connected and p.driver.ready.is_set())

        preview = install_mod.stage(
            h, driver_zip("1.1.0", "Example V2", name="v2.zip"), "v2.zip")
        result = await install_mod.confirm(h, preview["token"])
        assert result["ok"] is True
        assert registry.get("example").metadata.label == "Example V2"
        p2 = state.printers["ex1"]
        assert p2 is not p
        await until(lambda: p2.connected and p2.driver.ready.is_set())
        assert persistence.load_printers() == [printer_entry()]

        broken = "def setup(core):\n    raise RuntimeError('broken driver plugin')\n"
        preview = install_mod.stage(h, driver_zip("2.0.0", "", broken, "v3.zip"), "v3.zip")
        with pytest.raises(install_mod.PluginInstallError):
            await install_mod.confirm(h, preview["token"])
        assert h.plugins["example-driver"].manifest.version == "1.1.0"
        assert h.plugins["example-driver"].state == host_mod.STARTED
        assert registry.get("example").metadata.label == "Example V2"
        p3 = state.printers["ex1"]
        await until(lambda: p3.connected and p3.driver.ready.is_set())
    finally:
        await _cleanup_printers()
        await h.uninstall("example-driver", remove_files=True)


def test_fake_host_records_driver_registration_and_matches_the_real_contract(tmp_path):
    from plugins.testing import FakeHost
    entry = tmp_path / "driver_plugin.py"
    entry.write_text(
        "class D:\n    pass\ndef setup(core):\n"
        "    core.drivers.register(D)\n")
    host = FakeHost()
    host.load(entry)
    assert host.drivers.registered and callable(host.drivers.registered[0])
    assert hasattr(host.drivers, "DriverError")

    kwargs_entry = tmp_path / "kwargs_driver.py"
    kwargs_entry.write_text(
        "class D:\n    pass\ndef setup(core):\n"
        "    core.drivers.register(D, label='no')\n")
    with pytest.raises(TypeError):
        FakeHost().load(kwargs_entry)

    twice_entry = tmp_path / "twice_driver.py"
    twice_entry.write_text(
        "class D:\n    pass\ndef setup(core):\n"
        "    core.drivers.register(D)\n    core.drivers.register(D)\n")
    with pytest.raises((ValueError, RuntimeError), match="already"):
        FakeHost().load(twice_entry)


@pytest.mark.asyncio
async def test_saved_printer_loading_skips_unknown_types_and_does_not_duplicate(
        plugins_root, caplog):
    from printers import runtime
    saved_printers([printer_entry("missing1", "not-installed")])
    assert await runtime.load_saved_printers() == []
    assert "Skipping unknown printer type 'not-installed'" in caplog.text
    assert persistence.load_printers() == [printer_entry("missing1", "not-installed")]

    make_driver_plugin(plugins_root)
    saved_printers([printer_entry()])
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    try:
        await h.load_all()
        assert "ex1" not in state.printers
        assert await runtime.load_saved_printers() == ["ex1"]
        assert await runtime.load_saved_printers() == []
        await until(lambda: state.printers["ex1"].connected)
    finally:
        await _cleanup_printers()
        await h.uninstall("example-driver", remove_files=True)


def test_printer_types_api_requires_the_view_permission(monkeypatch):
    import users
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_role("blank", [])
    users.create_user("empty", "secret1", "blank")
    cookie = auth._create_session("empty")
    try:
        status, data = _http_call("GET", "/api/printer-types", cookie)
        assert status == 403 and data["need"] == "view"
        status, data = _http_call("GET", "/api/printer-types")
        assert status == 401
    finally:
        auth._sessions.clear()


@pytest.mark.parametrize("attrs, message", [
    ({"limits": []}, "limits"),
    ({"controls_verified": "yes"}, "true or false"),
    ({"estimated_filament": 1}, "true or false"),
    ({"experimental": "yes"}, "true or false"),
    ({"tray_slots": -1}, "tray_slots"),
    ({"silence_timeout_s": 0}, "silence_timeout_s"),
    ({"silence_timeout_s": True}, "silence_timeout_s"),
    ({"model_hints": "x"}, "model_hints"),
    ({"levelling_statuses": ["x"]}, "levelling_statuses"),
    ({"upload_unsupported_reason": 1}, "upload_unsupported_reason"),
    ({"firmware_tested": "x"}, "firmware_tested"),
    ({"firmware_notes": []}, "firmware_notes"),
    ({"error_codes": {}}, "error_codes"),
    ({"label": 3}, "label"),
    ({"manufacturer": 3}, "manufacturer"),
    ({"model": []}, "model"),
    ({"access_code_required": "yes"}, "true or false"),
    ({"retry_backoff": "yes"}, "true or false"),
])
def test_driver_metadata_rejects_bad_values(attrs, message):
    class Factory:
        pass
    for key, value in attrs.items():
        setattr(Factory, key, value)
    with pytest.raises(registry.DriverRegistryError, match=message):
        registry.metadata_from_factory(Factory, ["layer"])


def test_driver_metadata_checks_capabilities_and_label_default():
    class WrongCaps:
        capabilities = ("upload",)
    with pytest.raises(registry.DriverRegistryError, match="do not match"):
        registry.metadata_from_factory(WrongCaps, ["layer"])

    class Good:
        label = "Good"
        limits = {"nozzle": {"max": 200}}
    meta = registry.metadata_from_factory(Good, ["layer"])
    assert meta.label == "Good" and meta.limits == {"nozzle": {"max": 200}}
    class Plain:
        pass
    assert registry.metadata_from_factory(Plain, ["layer"], label="Plugin name").label == "Plugin name"
    assert registry.metadata_from_factory(Plain, ["layer"]).retry_backoff is True
    assert registry.metadata_from_factory(Plain, ["layer"]).experimental is False

    class Experimental:
        experimental = True
    assert registry.metadata_from_factory(Experimental, ["layer"]).experimental is True

    class FixedRetry:
        retry_backoff = False
    assert registry.metadata_from_factory(FixedRetry, ["layer"]).retry_backoff is False

    class Device:
        manufacturer = "Elegoo"
        model = "Model X"
    meta = registry.metadata_from_factory(Device, ["layer"])
    assert meta.manufacturer == "Elegoo" and meta.model == "Model X"


@pytest.mark.asyncio
async def test_plugin_driver_retry_backoff_metadata_reaches_the_connection(plugins_root):
    from printers import runtime
    code = DRIVER_CODE.replace(
        '    controls_verified = True\n',
        '    controls_verified = True\n    retry_backoff = False\n')
    make_driver_plugin(plugins_root, entry=code)
    saved_printers([printer_entry()])
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    try:
        await h.load_all()
        assert registry.get("example").metadata.retry_backoff is False
        await runtime.load_saved_printers()
        p = state.printers["ex1"]
        await until(lambda: p.connected and p.driver.ready.is_set())
        assert p.retry_backoff is False
        assert [p._retry_delay(i) for i in range(5)] == [5.0] * 5
    finally:
        await _cleanup_printers()
        await h.uninstall("example-driver", remove_files=True)


@pytest.mark.asyncio
async def test_startup_wiring_loads_plugins_then_printers_and_wires_the_bus(plugins_root, monkeypatch):
    import shutil
    from pathlib import Path
    from printers import runtime
    source = Path(__file__).resolve().parent.parent / "examples" / "plugins" / "example-driver"
    shutil.copytree(source, plugins_root / "example-driver")
    saved_printers([printer_entry()])
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    monkeypatch.setattr(host_mod, "host", h)
    from httpd import common as http_common
    monkeypatch.setattr(state, "remember_loop", lambda: None)
    monkeypatch.setattr(http_common, "set_ws_loop", lambda loop: None)
    state.reset_subscriptions()
    try:
        started = await runtime.startup()
        assert started == ["ex1"]
        assert registry.has("example") and "ex1" in state.printers
        p = state.printers["ex1"]
        await until(lambda: p.connected and p.driver.ready.is_set())
    finally:
        await _cleanup_printers()
        await h.uninstall("example-driver", remove_files=True)
        state.reset_subscriptions()
        from notify import channels
        channels.wire()


@pytest.mark.asyncio
async def test_driver_plugin_with_unsupported_api_version_is_refused(plugins_root):
    make_driver_plugin(plugins_root)
    toml = plugins_root / "example-driver" / "plugin.toml"
    toml.write_text(toml.read_text().replace("api_version = 1", "api_version = 2"))
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    assert await h.load_all() == []
    assert any("api_version 2" in error for _, error in h.errors)
    assert registry.get("example") is None


@pytest.mark.asyncio
async def test_a_suspended_plugin_still_reserves_its_driver_type(plugins_root):
    make_driver_plugin(plugins_root, "original", "shared", ("layer",))
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    try:
        assert await h.load_all() == ["original"]
        await h.suspend("original")
        assert registry.get("shared") is None
        other_dir = make_driver_plugin(plugins_root, "other", "shared", ("layer",))
        with pytest.raises(manifest_mod.PluginError, match="already declared"):
            h.validate_manifest(other_dir)
        with pytest.raises(host_mod.PluginLoadError, match="already declared"):
            await h.load_one(other_dir)
        await h.uninstall("original", remove_files=True)
        # Once uninstalled, another plugin may take the type.
        h.validate_manifest(other_dir)
    finally:
        for pid in ("original", "other"):
            try:
                await h.uninstall(pid, remove_files=True)
            except Exception:
                pass


@pytest.mark.asyncio
async def test_plugin_driver_metadata_drives_firmware_verdicts_and_error_reference(
        plugins_root):
    import service
    from printers import runtime
    make_driver_plugin(plugins_root)
    saved_printers([printer_entry()])
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    try:
        await h.load_all()
        await runtime.load_saved_printers()
        p = state.printers["ex1"]
        await until(lambda: p.connected and p.driver.ready.is_set())
        data = p.to_dict()
        assert data["firmware_version"] == "1.0"
        assert data["firmware_tested"] is True
        assert data["firmware_note"] == "Tested firmware"
        assert p._firmware_tested("2.0") is False
        ref = service.overview({"ex1": {"name": "Example one", "type": "example"}})
        assert [c["code"] for c in ref["error_code_reference"]["example"]] == [7]
    finally:
        await _cleanup_printers()
        await h.uninstall("example-driver", remove_files=True)


@pytest.mark.asyncio
async def test_skipped_plugin_printer_survives_another_printer_save(plugins_root):
    from types import SimpleNamespace
    saved_printers([printer_entry("missing1", "example")])
    assert await __import__("printers.runtime", fromlist=["load_saved_printers"]).load_saved_printers() == []
    other = SimpleNamespace(id="b1", ip="192.0.2.8", name="Built in", printer_type="cc1",
                            access_code="", auto_light=False)
    persistence.save_printers({"b1": other})
    entries = {e["id"]: e for e in persistence.load_printers()}
    assert "b1" in entries
    assert entries["missing1"] == printer_entry("missing1", "example")


@pytest.mark.asyncio
async def test_a_failing_driver_factory_is_reported_per_printer_and_does_not_stop_others(
        plugins_root, caplog):
    from printers import runtime
    code = DRIVER_CODE.replace(
        '        self.config = dict(config)\n',
        '        self.config = dict(config)\n'
        '        if self.config.get("ip") == "bad":\n'
        '            raise RuntimeError("factory broke")\n')
    make_driver_plugin(plugins_root, entry=code)
    saved_printers([
        {**printer_entry("bad1"), "ip": "bad"},
        printer_entry("good1"),
        {"id": "", "ip": "192.0.2.1", "name": "invalid", "printer_type": "example"},
    ])
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    try:
        await h.load_all()
        assert await runtime.load_saved_printers() == ["good1"]
        assert "bad1" not in state.printers and "good1" in state.printers
        assert "factory broke" in caplog.text
        assert "invalid" in caplog.text or "Skipping" in caplog.text
        p = state.printers["good1"]
        await until(lambda: p.connected and p.driver.ready.is_set())
        # Saving the good printer must keep the config whose factory failed.
        persistence.save_printers(state.printers)
        saved_ids = {e["id"] for e in persistence.load_printers()}
        assert saved_ids == {"good1", "bad1"}
    finally:
        await _cleanup_printers()
        await h.uninstall("example-driver", remove_files=True)


@pytest.mark.asyncio
async def test_update_printer_does_not_restart_a_suspended_driver(plugins_root, monkeypatch):
    from httpd import ws_handler
    from printers import runtime
    make_driver_plugin(plugins_root)
    saved_printers([printer_entry()])
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    try:
        await h.load_all()
        await runtime.load_saved_printers()
        p = state.printers["ex1"]
        await until(lambda: p.connected and p.driver.ready.is_set())
        await h.suspend("example-driver")
        assert not registry.has("example")
        assert p._task is None

        class WS:
            _spooler_user = ""
            sent = []
            async def send(self, data):
                self.sent.append(data)

        async def no_broadcast(msg):
            pass
        monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
        monkeypatch.setattr(state, "broadcast_to_browsers", no_broadcast)
        await ws_handler.handle_browser_message(
            WS(), json.dumps({"action": "update_printer", "printer_id": "ex1",
                              "ip": "192.0.2.9"}))
        assert p.ip == "192.0.2.9"
        assert persistence.load_printers() == [{**printer_entry(), "ip": "192.0.2.9"}]
        assert p._task is None
        assert not registry.has("example")
        await h.resume("example-driver")
        await until(lambda: "ex1" in state.printers and state.printers["ex1"].driver is not None)
        p2 = state.printers["ex1"]
        await until(lambda: p2.connected and p2.driver.ready.is_set())
        assert p2.driver.config["ip"] == "192.0.2.9"
    finally:
        await _cleanup_printers()
        await h.uninstall("example-driver", remove_files=True)


@pytest.mark.asyncio
async def test_removing_a_printer_while_its_driver_is_suspended_stays_removed(
        plugins_root, monkeypatch):
    from httpd import ws_handler
    from printers import runtime
    make_driver_plugin(plugins_root)
    saved_printers([printer_entry()])
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    try:
        await h.load_all()
        await runtime.load_saved_printers()
        p = state.printers["ex1"]
        await until(lambda: p.connected and p.driver.ready.is_set())
        await h.suspend("example-driver")

        class WS:
            _spooler_user = ""
            sent = []
            async def send(self, data):
                self.sent.append(data)

        async def no_broadcast(msg):
            pass
        monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
        monkeypatch.setattr(state, "broadcast_to_browsers", no_broadcast)
        await ws_handler.handle_browser_message(
            WS(), json.dumps({"action": "remove_printer", "printer_id": "ex1"}))
        assert persistence.load_printers() == []
        await h.resume("example-driver")
        assert "ex1" not in state.printers
    finally:
        await _cleanup_printers()
        await h.uninstall("example-driver", remove_files=True)


@pytest.mark.asyncio
async def test_plugin_driver_errors_reach_the_user_message(plugins_root):
    import printer_actions as pa
    from printers import runtime
    make_driver_plugin(plugins_root)
    saved_printers([printer_entry()])
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    try:
        await h.load_all()
        await runtime.load_saved_printers()
        p = state.printers["ex1"]
        await until(lambda: p.connected and p.driver.ready.is_set())
        assert p.driver.error_class is not None
        p.driver.error = "The light is not supported on this printer"
        assert await pa.set_light(p, True) == "The light is not supported on this printer"
        p.driver.error_class = ValueError
        p.driver.error = "Light broke while switching"
        assert await pa.set_light(p, False) == "Light broke while switching"
    finally:
        await _cleanup_printers()
        await h.uninstall("example-driver", remove_files=True)


@pytest.mark.asyncio
async def test_plugin_driver_storage_lives_in_the_plugin_data_folder(plugins_root):
    from printers import runtime
    make_driver_plugin(plugins_root)
    saved_printers([printer_entry()])
    h = host_mod.PluginHost(plugins_root, long_timeout=1, short_timeout=1)
    try:
        await h.load_all()
        await runtime.load_saved_printers()
        p = state.printers["ex1"]
        p.host.storage.set("serial", "ABC")
        data_root = persistence.DATA_DIR / "plugin-data" / "example-driver"
        assert list(data_root.rglob("*.json")), "driver storage should be under plugin-data/<id>"
        assert not list((persistence.DATA_DIR / "drivers").rglob("*.json"))
        await h.uninstall("example-driver", remove_data=True)
        assert not data_root.exists()
    finally:
        await _cleanup_printers()
        await h.uninstall("example-driver", remove_files=True)
