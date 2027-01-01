"""Driver discovery hook (#183): manifest flag, host enforcement, bundled driver scans and WS."""

import asyncio
import json
import textwrap

import pytest

import state
from plugins import host as host_mod
from plugins import manifest as manifest_mod


def driver_toml(plugin_id="discovery-driver", driver_type="discovery",
                discovery=True, capabilities=("temp_nozzle",)):
    caps = ", ".join(f'"{c}"' for c in capabilities)
    extra = "discovery = true\n" if discovery else ""
    return (
        f'id = "{plugin_id}"\nname = "{plugin_id}"\nversion = "1.0.0"\n'
        f'api_version = 1\nentry = "plugin.py"\n\n'
        f'[driver]\ntype = "{driver_type}"\ncapabilities = [{caps}]\n{extra}'
    )


DISCOVERY_CODE = '''
class DiscoveryDriver:
    label = "Discovery driver"

    @classmethod
    async def discover(cls, known_ips):
        return [
            {"ip": "192.0.2.50", "name": "Workshop", "id": "MB50",
             "access_code": "hunter2", "token": "secret"},
            {"ip": "192.0.2.2", "name": "Known already"},
            {"ip": "192.0.2.50", "name": "Duplicate"},
            {"ip": "", "name": "Missing address"},
            "not a device",
        ]


def setup(core):
    core.drivers.register(DiscoveryDriver)
'''

NO_DISCOVERY_CODE = '''
class NoDiscoveryDriver:
    label = "No discovery"

    @classmethod
    async def discover(cls, known_ips):
        return [{"ip": "192.0.2.60", "name": "Should not run"}]


def setup(core):
    core.drivers.register(NoDiscoveryDriver)
'''


def write_plugin(root, plugin_id="discovery-driver", driver_type="discovery",
                 *, discovery=True, code=DISCOVERY_CODE):
    d = root / plugin_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "plugin.toml").write_text(driver_toml(
        plugin_id, driver_type, discovery=discovery))
    (d / "plugin.py").write_text(textwrap.dedent(code).lstrip("\n"))
    return d


def make_host(tmp_path):
    bundled = tmp_path / "bundled"
    user = tmp_path / "user"
    bundled.mkdir()
    user.mkdir()
    return host_mod.PluginHost(user, bundled_directory=bundled,
                               long_timeout=1.0, short_timeout=1.0)


def test_manifest_accepts_and_validates_the_optional_discovery_flag(tmp_path):
    (tmp_path / "plugin.py").write_text("def setup(core): pass\n")
    m = manifest_mod.parse(driver_toml().encode(), tmp_path)
    assert m.driver is not None and m.driver.discovery is True

    m = manifest_mod.parse(
        driver_toml(discovery=False).encode(), tmp_path)
    assert m.driver is not None and m.driver.discovery is False

    with_brand = driver_toml().replace(
        "discovery = true", 'manufacturer = "Example"\nmodel = "Model X"\n'
                            "discovery = true")
    m = manifest_mod.parse(with_brand.encode(), tmp_path)
    assert m.driver is not None
    assert (m.driver.manufacturer, m.driver.model) == ("Example", "Model X")

    bad = driver_toml().replace("discovery = true", 'discovery = "yes"')
    with pytest.raises(manifest_mod.PluginError, match="discovery"):
        manifest_mod.parse(bad.encode(), tmp_path)
    bad = driver_toml().replace("discovery = true", "manufacturer = 3\ndiscovery = true")
    with pytest.raises(manifest_mod.PluginError, match="manufacturer"):
        manifest_mod.parse(bad.encode(), tmp_path)


async def test_a_plugin_driver_scan_returns_only_clean_new_devices(tmp_path):
    h = make_host(tmp_path)
    write_plugin(tmp_path / "user")
    try:
        assert await h.load_all() == ["discovery-driver"]
        found = await h.discover_devices({"192.0.2.2", "192.0.2.3"})
        assert found == [{
            "type": "discovery", "ip": "192.0.2.50",
            "name": "Workshop", "id": "MB50",
        }]
    finally:
        await h.uninstall("discovery-driver", remove_files=True)


async def test_discovery_requires_the_manifest_flag_and_a_callable_hook(tmp_path):
    h = make_host(tmp_path)
    write_plugin(tmp_path / "user", plugin_id="flagged-off", driver_type="off",
                 discovery=False, code=NO_DISCOVERY_CODE)
    write_plugin(tmp_path / "user", plugin_id="no-hook", driver_type="nohook",
                 discovery=True, code=NO_DISCOVERY_CODE.replace(
                     "    @classmethod\n    async def discover(cls, known_ips):\n"
                     "        return [{\"ip\": \"192.0.2.60\", \"name\": \"Should not run\"}]\n",
                     ""))
    try:
        # The flagged-off driver is loaded but its hook is not part of discovery.
        await h.load_all()
        assert await h.discover_devices() == []
        # A discovery flag without a hook refuses the plugin on load.
        entry = h.catalog_entry("no-hook")
        assert entry["state"] != "started"
        assert "discover" in entry["error"]
    finally:
        await h.uninstall("flagged-off", remove_files=True)
        await h.uninstall("no-hook", remove_files=True)


async def test_scanning_loads_bundled_discovery_drivers_without_persisting_enablement(
        tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    user = tmp_path / "user"
    bundled.mkdir()
    user.mkdir()
    write_plugin(bundled, plugin_id="spooler.printer.example", driver_type="example")
    write_plugin(bundled, plugin_id="spooler.printer.other", driver_type="other")
    # The other bundled driver is explicitly disabled by the user.
    state_file = tmp_path / "plugin-state.json"
    state_file.write_text(json.dumps({"version": 1, "overrides": {
        "spooler.printer.other": False}}))
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    # Point the catalog at this test's plugin-state.json instead of DATA_DIR.
    from plugins import catalog as catalog_mod
    monkeypatch.setattr(catalog_mod, "STATE_PATH", state_file)
    try:
        assert await h.load_all() == []
        found = await h.discover_devices({"192.0.2.2"})
        assert [d["type"] for d in found] == ["example"]
        # The scan did not add the other plugin, and it left the loaded
        # discovery plugin disabled (its default) again afterwards.
        assert "spooler.printer.example" not in h.plugins
        assert "spooler.printer.other" not in h.plugins
        assert h.catalog_entry("spooler.printer.example")["enabled"] is False
        assert h.catalog_entry("spooler.printer.other")["enabled"] is False
        assert catalog_mod.load_overrides() == {"spooler.printer.other": False}
    finally:
        await h.discard("spooler.printer.example")
        await h.discard("spooler.printer.other")


async def test_enabling_a_driver_during_a_scan_keeps_it_enabled(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    user = tmp_path / "user"
    bundled.mkdir()
    user.mkdir()
    slow_code = '''
import asyncio
import threading

started = threading.Event()

class SlowDiscoveryDriver:
    label = "Slow discovery"

    @classmethod
    async def discover(cls, known_ips):
        started.set()
        await asyncio.sleep(0.5)
        return [{"ip": "192.0.2.50", "name": "Workshop"}]

def setup(core):
    core.drivers.register(SlowDiscoveryDriver)
'''
    write_plugin(bundled, plugin_id="spooler.printer.slow", driver_type="slow",
                 code=slow_code)
    from plugins import catalog as catalog_mod
    from printers import registry
    monkeypatch.setattr(catalog_mod, "STATE_PATH", tmp_path / "plugin-state.json")
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    try:
        assert await h.load_all() == []
        scan = asyncio.create_task(h.discover_devices())
        loaded = h.plugins.get("spooler.printer.slow")
        if loaded is None:
            for _ in range(100):
                await asyncio.sleep(0.005)
                loaded = h.plugins.get("spooler.printer.slow")
                if loaded is not None:
                    break
        assert loaded is not None
        assert await asyncio.to_thread(loaded.module.started.wait, 2.0)
        await h.enable_driver_type("slow")
        await scan
        assert "spooler.printer.slow" in h.plugins
        assert registry.has("slow")
        assert catalog_mod.load_overrides() == {"spooler.printer.slow": True}
        assert h.catalog_entry("spooler.printer.slow")["enabled"] is True
    finally:
        await h.discard("spooler.printer.slow")


async def test_a_failing_discovery_driver_load_is_recorded_and_does_not_hide_others(
        tmp_path, monkeypatch, caplog):
    h = make_host(tmp_path)
    write_plugin(tmp_path / "user", plugin_id="good", driver_type="good",
                 code=NO_DISCOVERY_CODE.replace(
                     "192.0.2.60", "192.0.2.61").replace(
                     "Should not run", "Good"))
    broken = NO_DISCOVERY_CODE.replace(
        "def setup(core):\n    core.drivers.register(NoDiscoveryDriver)",
        "def setup(core):\n    raise RuntimeError('cannot load')")
    # The broken one is a bundled discovery provider, loaded only for the scan.
    write_plugin(tmp_path / "bundled", plugin_id="spooler.printer.broken",
                 driver_type="otherbroken", code=broken)
    try:
        await h.load_all()
        found = await h.discover_devices()
        assert found == [{"type": "good", "ip": "192.0.2.61", "name": "Good"}]
        assert "cannot load" in caplog.text
        assert "spooler.printer.broken" not in h.plugins
    finally:
        await h.uninstall("good", remove_files=True)


async def test_discovery_results_are_capped_and_non_list_results_are_logged(
        tmp_path, caplog):
    h = make_host(tmp_path)
    cap_code = NO_DISCOVERY_CODE.replace(
        'return [{"ip": "192.0.2.60", "name": "Should not run"}]',
        'return [{"ip": f"192.0.2.{i}", "name": f"P{i}"} for i in range(1, 100)]')
    bad_code = NO_DISCOVERY_CODE.replace(
        'return [{"ip": "192.0.2.60", "name": "Should not run"}]',
        'return "not a list"')
    write_plugin(tmp_path / "user", plugin_id="many", driver_type="many", code=cap_code)
    write_plugin(tmp_path / "user", plugin_id="bad", driver_type="bad", code=bad_code)
    try:
        await h.load_all()
        found = await h.discover_devices()
        assert len(found) == host_mod.MAX_DISCOVERY_DEVICES
        assert "capped at" in caplog.text
        assert "instead of a list" in caplog.text
    finally:
        await h.uninstall("many", remove_files=True)
        await h.uninstall("bad", remove_files=True)


async def test_a_failing_or_malformed_discovery_hook_does_not_hide_other_drivers(tmp_path, caplog):
    h = make_host(tmp_path)
    write_plugin(tmp_path / "user", plugin_id="fails", driver_type="fails",
                 code=NO_DISCOVERY_CODE.replace(
                     'return [{"ip": "192.0.2.60", "name": "Should not run"}]',
                     'raise RuntimeError("scan broke")'))
    code = NO_DISCOVERY_CODE.replace(
        'return [{"ip": "192.0.2.60", "name": "Should not run"}]',
        'return [{"ip": "192.0.2.61", "name": "Good"}]')
    write_plugin(tmp_path / "user", plugin_id="good", driver_type="good", code=code)
    try:
        await h.load_all()
        found = await h.discover_devices()
        assert found == [{"type": "good", "ip": "192.0.2.61", "name": "Good"}]
        assert "scan broke" in caplog.text
    finally:
        await h.uninstall("fails", remove_files=True)
        await h.uninstall("good", remove_files=True)


async def test_ws_discover_returns_a_generic_list_without_auto_adding_printers(monkeypatch):
    from httpd import ws_handler
    from types import SimpleNamespace as NS

    class WS:
        _spooler_user = ""
        sent = []

        async def send(self, data):
            self.sent.append(json.loads(data))

    seen_known = []

    class FakeHost:
        async def discover_devices(self, known_ips):
            seen_known.append(set(known_ips))
            return [
                {"type": "cc1", "ip": "192.0.2.10", "name": "Already added"},
                {"type": "cc1", "ip": "192.0.2.20", "name": "Existing id", "id": "MBOLD"},
                {"type": "cc2", "ip": "192.0.2.30", "name": "New printer",
                 "access_code": "hunter2", "token": "secret"},
                {"type": "cc1", "ip": "not a host", "name": "Invalid address"},
            ]

    existing = NS(id="p1", ip="192.0.2.10", mainboard_id="MBOLD", printer_type="cc1")
    printers = {existing.id: existing}
    monkeypatch.setattr(state, "printers", printers)
    monkeypatch.setattr(host_mod, "host", FakeHost())
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
    ws = WS()
    await ws_handler.handle_browser_message(ws, json.dumps({"action": "discover"}))
    assert seen_known == [{"192.0.2.10"}]
    result = [m for m in ws.sent if m["type"] == "discovery_result"]
    assert result == [{"type": "discovery_result", "printers": [
        {"type": "cc2", "ip": "192.0.2.30", "name": "New printer"},
    ]}]
    # Nothing was created, enabled or saved behind the user's back; no
    # plugin-supplied secrets or old Elegoo-only message leak through.
    assert set(printers) == {"p1"}
    assert any(m["type"] == "info" and "Found 1" in m["message"] for m in ws.sent)
    assert not any(m["type"] == "cc2_discovered" for m in ws.sent)
    assert "hunter2" not in json.dumps(ws.sent) and "secret" not in json.dumps(ws.sent)


def cc1_reply(ip, **data):
    """What a CC1 answers to the scan. Recorded on a real CC1, firmware V1.4.49, 2026-12-28."""
    return {"Id": "0" * 32, "_ip": ip, "Data": {
        "Name": "Centauri Carbon", "MachineName": "Centauri Carbon", "BrandName": "ELEGOO",
        "MainboardIP": ip, "MainboardID": "MB40", "ProtocolVersion": "V3.0.0",
        "FirmwareVersion": "V1.4.49", **data}}


async def test_cc1_driver_discovery_maps_sdcp_replies(cc1_plugin, monkeypatch):
    loaded = cc1_plugin.plugins["spooler.printer.elegoo.cc1"]
    module = loaded.module
    monkeypatch.setattr(module, "_discover_udp", lambda timeout=3.0: [
        cc1_reply("192.0.2.40", Name="Workshop"),
        cc1_reply("192.0.2.41"),
        cc1_reply("192.0.2.42", Name="", MainboardID="MB42"),
        # the address that answered is the one that can be reached
        cc1_reply("192.0.2.43", MainboardIP="198.51.100.7", MainboardID="MB43"),
        {"_ip": "192.0.2.44", "Data": "odd"},
        {"_ip": "192.0.2.45"},
    ])
    assert await loaded.driver_descriptor.factory.discover({"192.0.2.41"}) == [
        {"ip": "192.0.2.40", "name": "Workshop", "id": "MB40"},
        {"ip": "192.0.2.42", "name": "Centauri Carbon", "id": "MB42"},
        {"ip": "192.0.2.43", "name": "Centauri Carbon", "id": "MB43"},
        {"ip": "192.0.2.44", "name": "CC1 (192.0.2.44)"},
        {"ip": "192.0.2.45", "name": "CC1 (192.0.2.45)"},
    ]


async def test_a_cc1_that_got_a_new_address_is_not_offered_as_a_new_printer(cc1_plugin, monkeypatch):
    from types import SimpleNamespace

    import plugins.host as plugin_host
    from httpd import ws_handler
    module = cc1_plugin.plugins["spooler.printer.elegoo.cc1"].module
    monkeypatch.setattr(module, "_discover_udp", lambda timeout=3.0: [
        cc1_reply("192.0.2.99"), cc1_reply("192.0.2.42", MainboardID="MB42")])
    monkeypatch.setattr(plugin_host, "host", SimpleNamespace(
        discover_devices=cc1_plugin.plugins["spooler.printer.elegoo.cc1"].driver_descriptor.factory.discover))
    monkeypatch.setattr(state, "printers", {
        "p1": SimpleNamespace(id="p1", ip="192.0.2.40", mainboard_id="MB40")})
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
    sent = []

    class WS:
        async def send(self, raw):
            sent.append(json.loads(raw))
    await ws_handler.handle_browser_message(WS(), json.dumps({"action": "discover"}))
    [found] = [m["printers"] for m in sent if m["type"] == "discovery_result"]
    assert [d["ip"] for d in found] == ["192.0.2.42"]


def test_cc1_udp_discovery_parses_replies_and_tolerates_errors(monkeypatch):
    loaded = None
    # Importing through the fixture is heavy; load the module file directly for
    # the pure socket path.
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parent.parent / "plugins/bundled/spooler.printer.elegoo.cc1/plugin.py"
    spec = importlib.util.spec_from_file_location("_cc1_discovery_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Sock:
        sent = []
        def setsockopt(self, *args): pass
        def settimeout(self, *args): pass
        def bind(self, *args): pass
        def sendto(self, data, target):
            self.sent.append((data, target))
        def __init__(self, *args): pass
        def close(self): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def recvfrom(self, n):
            if not Sock.sent:
                raise AssertionError("nothing sent")
            if Sock.sent and not getattr(self, "done", False):
                self.done = True
                return (b'{"Data": {"Name": "Workshop", "MainboardID": "MB40"}}',
                        ("192.0.2.40", 3000))
            raise TimeoutError()

    monkeypatch.setattr(module.socket, "socket", lambda *a, **kw: Sock(*a, **kw))
    found = module._discover_udp(timeout=0.1)
    assert found == [{"Data": {"Name": "Workshop", "MainboardID": "MB40"}, "_ip": "192.0.2.40"}]
    assert Sock.sent[0][0] == b"M99999"

    def broken(*args, **kwargs):
        raise OSError("no network")
    monkeypatch.setattr(module.socket, "socket", broken)
    assert module._discover_udp(timeout=0.01) == []


async def test_cc2_driver_discovery_scans_for_mqtt_hosts(cc2_plugin, monkeypatch):
    loaded = cc2_plugin.plugins["spooler.printer.elegoo.cc2"]
    module = loaded.module
    monkeypatch.setattr(module, "_scan_mqtt", lambda known, timeout=3.0: [
        "192.0.2.70", "192.0.2.71"])
    assert await loaded.driver_descriptor.factory.discover({"192.0.2.71"}) == [
        {"ip": "192.0.2.70", "name": "CC2 (192.0.2.70)"},
    ]


def test_cc2_mqtt_scan_probes_the_local_subnet_on_port_1883(cc2_plugin, monkeypatch):
    loaded = cc2_plugin.plugins["spooler.printer.elegoo.cc2"]
    module = loaded.module
    real_probe = module._probe_mqtt
    monkeypatch.setattr(module, "_get_local_ip", lambda: "192.0.2.1")
    probed = []

    def probe(ip, timeout):
        probed.append(ip)
        return ip == "192.0.2.9"

    monkeypatch.setattr(module, "_probe_mqtt", probe)
    assert module._scan_mqtt({"192.0.2.2"}, timeout=5.0) == ["192.0.2.9"]
    assert len(probed) == 252          # .1 local and .2 known are skipped
    assert "192.0.2.1" not in probed and "192.0.2.2" not in probed

    seen = []
    class Conn:
        def __init__(self, target, timeout=None):
            seen.append((target, timeout))
        def __enter__(self): return self
        def __exit__(self, *args): pass

    monkeypatch.setattr(module.socket, "create_connection",
                        lambda target, timeout=None: Conn(target, timeout))
    assert real_probe("192.0.2.9", 0.4) is True
    assert seen == [(("192.0.2.9", 1883), 0.4)]

    monkeypatch.setattr(module, "_get_local_ip", lambda: "127.0.0.1")
    assert module._scan_mqtt(set()) == []
