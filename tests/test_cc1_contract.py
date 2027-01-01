"""CC1 as a bundled first-party driver plugin on the driver contract."""

import asyncio
import json
import time

import pytest

import state
from printers import make_printer, registry
from printers.base import PluginDriverConnection
from printers.contract import PrinterDriver, STATES
from printers.protocol import (
    CMD_DELETE_FILES, CMD_HOME_AXIS, CMD_LIGHT, CMD_LIST_FILES,
    CMD_MOVE_AXIS, CMD_PAUSE, CMD_RESUME, CMD_SET_STATUS, CMD_START, CMD_STATUS, CMD_STOP,
)
from uploads import UploadError

CC1_PLUGIN_ID = "spooler.printer.elegoo.cc1"


class FakeWs:
    def __init__(self):
        self.sent = []
        self.closed = False

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    async def close(self):
        self.closed = True


def plugin_module(host):
    return host.plugins[CC1_PLUGIN_ID].module


def connected_cc1(host):
    p = make_printer("cc1", "p1", "192.0.2.10", "Bench")
    p.connected = True
    p.driver.ws = FakeWs()
    return p


def test_cc1_is_a_bundled_plugin_driver_with_unchanged_metadata(cc1_plugin):
    CC1Driver = plugin_module(cc1_plugin).CC1Driver
    p = make_printer("cc1", "p1", "192.0.2.10", "Bench")
    assert isinstance(p, PluginDriverConnection)
    assert isinstance(p.driver, CC1Driver)
    assert isinstance(p.driver, PrinterDriver)
    assert p.driver.type == "cc1"
    assert p.silence_timeout_s == 45
    assert p.driver.silence_timeout_s == 45
    assert p.capabilities == CC1Driver.capabilities == frozenset({
        "temp_nozzle", "temp_bed", "temp_chamber",
        "fan_part", "fan_aux", "fan_chamber",
        "set_temp_nozzle", "set_temp_bed",
        "set_fan_part", "set_fan_aux", "set_fan_chamber",
        "move", "home", "home_axes", "upload", "light", "layer",
        "print_options", "thumbnail"})
    assert p.tray_slots == 4 and p.limits == CC1Driver.limits
    assert p.host is p.driver.host

    d = registry.descriptor("cc1")
    assert d.builtin is False
    assert d.plugin == CC1_PLUGIN_ID and d.source == "bundled"
    assert d.connection_cls is None
    assert d.capabilities == CC1Driver.capabilities
    assert d.label == "CC1 – Centauri Carbon 1 (WebSocket/SDCP)"
    assert d.model_hints == ("centauri carbon",)
    assert d.manufacturer == "Elegoo"
    assert d.model == "Centauri Carbon (CC1)"
    assert d.access_code_label is None
    assert d.access_code_required is False
    assert d.access_code_hint is None
    assert d.silence_timeout_s == 45
    assert d.tray_slots == 4
    assert d.levelling_statuses == frozenset({20})
    # Hardware claims stay unchanged: tested firmware and the CC1 screen codes.
    assert d.firmware_tested == ("V0.4.0-o", "V1.4.49")
    assert d.firmware_notes == {
        "V0.4.0-o": "OpenCentauri patched firmware",
        "V1.4.49": "OpenCentauri firmware; status, files, camera and advanced control (temperatures) tested 2026-11",
    }
    assert d.error_codes == CC1Driver.error_codes
    # Slice 1 keeps the old fixed 5 s retry cadence.
    assert d.retry_backoff is False
    assert [p._retry_delay(i) for i in range(5)] == [5.0] * 5

    made = make_printer("cc1", "p1", "192.0.2.10", "Bench")
    assert isinstance(made, PluginDriverConnection)
    assert isinstance(made.driver, CC1Driver)
    assert made.retry_backoff is False


def test_cc1_translation_produces_a_complete_canonical_snapshot(cc1_plugin):
    p = connected_cc1(cc1_plugin)
    # A real SDCP status shape with hex-encoded PrintInfo keys and ticks.
    hex_total = " ".join(f"{b:02X}" for b in b"TotalExtrusion")
    hex_name = " ".join(f"{b:02X}" for b in b"Filename")
    p.status = {
        "CurrentStatus": [0],
        "TempOfNozzle": 0, "TempTargetNozzle": 0,
        "TempOfHotbed": 55, "TempTargetHotbed": 60,
        "TempOfBox": 30, "TempTargetBox": None,
        "CurrentFanSpeed": {"ModelFan": 85, "AuxiliaryFan": 0, "BoxFan": 100},
        "FanSpeed": {"part": 85, "aux": 0, "chamber": 100},
        "PrintInfo": {
            "Status": 13, "CurrentLayer": 12, "TotalLayer": 100,
            "CurrentTicks": 600, "TotalTicks": 1800,
            "Progress": 33, "PrintSpeedPct": 120,
            hex_total: 0, hex_name: "box.gcode",
        },
    }
    snap = p.driver.translate_status(p.status, p.attrs, p.connected)
    assert snap["state"] == "printing" and snap["print_state"] == "printing"
    assert set(snap) >= {
        "state", "print_state", "phase", "print", "temps", "fans", "speed_factor",
        "canvas", "reason", "firmware_version", "camera_url", "camera_connected",
        "attrs", "raw_status", "levelling",
    }
    assert snap["state"] in STATES
    assert snap["print"] == {
        "filename": "box.gcode", "progress": 33, "layer": 12, "total_layer": 100,
        "time_elapsed_s": 600, "time_remaining_s": 1200, "time_total_s": 1800,
        "filament_mm": 0,
    }
    assert snap["temps"]["nozzle"] == 0 and snap["temps"]["nozzle_target"] == 0
    assert snap["temps"]["chamber_target"] is None
    assert snap["fans"] == {"part": 85, "aux": 0, "chamber": 100}
    assert snap["speed_factor"] == 120
    assert snap["raw_status"]["PrintInfo"]["TotalExtrusion"] == 0
    d = p.to_dict()
    assert d["state"] == "printing"
    assert (d["nozzle_temp"], d["bed_temp"], d["chamber_temp"]) == (0, 55, 30)
    assert (d["fan_part"], d["fan_aux"], d["fan_chamber"]) == (85, 0, 100)
    assert d["status"]["PrintInfo"]["Filename"] == "box.gcode"
    assert d["status"]["PrintInfo"]["PrintTime"] == 600


def test_cc1_service_and_recovering_print_states_are_distinct(cc1_plugin):
    p = connected_cc1(cc1_plugin)
    p.status = {"CurrentStatus": [0], "PrintInfo": {"Status": 23}}
    snap = p.driver.translate_status(p.status, p.attrs, p.connected)
    assert snap["state"] == "preparing" and snap["print_state"] == "service"
    p.status = {"CurrentStatus": [9], "PrintInfo": {"Status": 0}}
    snap = p.driver.translate_status(p.status, p.attrs, p.connected)
    assert snap["state"] == "preparing" and snap["print_state"] == "idle"
    p.status = {"CurrentStatus": [0], "PrintInfo": {"Status": 12}}
    snap = p.driver.translate_status(p.status, p.attrs, p.connected)
    assert snap["state"] == "printing" and snap["print_state"] == "recovering"


def test_cc1_keeps_the_fixed_five_second_retry_delay(cc1_plugin):
    p = make_printer("cc1", "p1", "192.0.2.10", "Bench")
    assert [p._retry_delay(i) for i in range(5)] == [5.0] * 5


def test_cc1_phase_and_reason_hints_come_from_the_driver(cc1_plugin):
    p = connected_cc1(cc1_plugin)
    p.status = {"CurrentStatus": [5], "PrintInfo": {"Status": 0}}
    assert p.to_dict()["phase"] == "Leveling"
    assert p.to_dict()["state"] == "preparing"
    p.status = {"CurrentStatus": [0], "PrintInfo": {"Status": 14, "ErrorNumber": 0}}
    hint = p.driver.reason_hint(p.status)
    assert hint["category"] == "unknown" and "screen" in hint["message"]
    d = p.to_dict()
    assert d["state"] == "error"
    assert d["levelling"] is False
    p.status = {"CurrentStatus": [0], "PrintInfo": {"Status": 20}}
    assert p.to_dict()["levelling"] is True


@pytest.mark.asyncio
async def test_cc1_semantic_commands_go_out_over_the_transport(cc1_plugin, monkeypatch):
    p = connected_cc1(cc1_plugin)
    cc1_mod = plugin_module(cc1_plugin)

    async def no_sleep(_t):
        return None
    monkeypatch.setattr(cc1_mod.asyncio, "sleep", no_sleep)
    assert await p.pause() is True
    assert await p.resume() is True
    assert await p.stop_print() is True
    assert await p.request_status() is True
    assert await p.camera_on() is True
    assert await p.set_light(True) is True
    assert await p.after_light_change() is None
    assert await p.set_speed(130) is True
    assert await p.set_temperature("nozzle", 215) is True
    assert await p.heaters_off(["nozzle", "bed"]) is True
    assert await p.set_fan("part", 55) is True
    assert await p.move_axis("x", -5) is True
    assert await p.home("XYZ") is True
    assert await p.request_file_list() is True
    assert await p.delete_files(["a.gcode"]) is True
    sent = [(m["Data"]["Cmd"], m["Data"]["Data"]) for m in p.driver.ws.sent]
    assert (CMD_PAUSE, {}) in sent
    assert (CMD_RESUME, {}) in sent
    assert (CMD_STOP, {}) in sent
    assert (CMD_LIGHT, {"PrintSpeedPct": 130}) in sent
    assert (CMD_SET_STATUS, {"TempTargetNozzle": 215}) in sent
    assert (CMD_SET_STATUS, {"TempTargetNozzle": 0, "TempTargetHotbed": 0}) in sent
    assert (CMD_SET_STATUS, {"TargetFanSpeed": {"ModelFan": 55}}) in sent
    assert (CMD_MOVE_AXIS, {"Axis": "X", "Step": -5}) in sent
    assert (CMD_HOME_AXIS, {"Axis": "XYZ"}) in sent
    assert (CMD_LIST_FILES, {"Url": "/", "IsDir": True}) in sent
    assert (CMD_DELETE_FILES, {"FileList": ["a.gcode"]}) in sent
    assert sum(1 for c, _ in sent if c == CMD_STATUS) >= 2


@pytest.mark.asyncio
async def test_cc1_file_list_and_start_retry_use_host_callbacks(cc1_plugin, monkeypatch):
    p = connected_cc1(cc1_plugin)
    sent = []

    async def browsers(msg):
        sent.append(msg)
    monkeypatch.setattr(state, "broadcast_to_browsers", browsers)
    raw = json.dumps({"Data": {"Cmd": CMD_LIST_FILES, "Data": {"FileList": [
        {"name": "a_1h2m3s.gcode", "FileSize": 123, "TotalLayers": 40, "EstFilamentLength": 900},
        {"name": "/usb/b.gcode", "FileSize": 55},
    ]}}})
    await p.driver.handle_message(raw)
    files = next(m for m in sent if m.get("type") == "file_list")
    assert files["printer_id"] == "p1"
    assert files["files"][0]["name"] == "a_1h2m3s.gcode"
    assert files["files"][0]["print_time"] == 3723
    assert files["files"][0]["layers"] == 40
    assert files["files"][0]["filament_mm"] == 900
    assert files["files"][1]["path"] == "/usb/b.gcode"

    # A start right after upload gets Ack 2 then succeeds: the driver retries,
    # the Ack travels through the same message handler.
    cc1_mod = plugin_module(cc1_plugin)
    monkeypatch.setattr(cc1_mod, "START_RETRY_DELAY", 0)
    monkeypatch.setattr(cc1_mod, "START_ACK_TIMEOUT", 0.05)
    outcomes = [2, 0]
    real_send = p.driver.send_cmd

    async def fake_send(cmd, data=None):
        await real_send(cmd, data)
        if cmd == CMD_START:
            ack = outcomes.pop(0)
            asyncio.get_running_loop().call_soon(
                lambda ack=ack: asyncio.ensure_future(p.driver.handle_message(
                    json.dumps({"Data": {"Cmd": CMD_START, "Data": {"Ack": ack}}}))))
        return True

    monkeypatch.setattr(p.driver, "send_cmd", fake_send)
    assert await p.start_print_file("a.gcode", {"leveling": True}) is True
    starts = [m["Data"]["Data"] for m in p.driver.ws.sent if m["Data"]["Cmd"] == CMD_START]
    assert len(starts) == 2
    assert starts[0]["Filename"] == "a.gcode" and starts[0]["Calibration_switch"] == 1


@pytest.mark.asyncio
async def test_cc1_upload_uses_http_and_can_start(cc1_plugin, monkeypatch, tmp_path):
    cc1_mod = plugin_module(cc1_plugin)
    p = connected_cc1(cc1_plugin)
    path = tmp_path / "a.gcode"
    path.write_bytes(b"G28\n")
    calls = []

    def fake_chunked(host, port, endpoint, local_path, remote_name, **kw):
        calls.append((host, port, endpoint, local_path, remote_name, kw))

    monkeypatch.setattr(cc1_mod, "post_multipart_chunked", fake_chunked)
    assert await p.upload_file(path, "a.gcode") is True
    assert calls and calls[0][:3] == ("192.0.2.10", 80, "/uploadFile/upload")
    assert calls[0][4] == "a.gcode"

    started = []

    async def fake_start(filename, opts=None):
        started.append((filename, opts))
        return True

    monkeypatch.setattr(p.driver, "start_file", fake_start)
    assert await p.upload_file(path, "a.gcode", start_after=True) is True
    assert started == [("a.gcode", None)]

    def refuse(*a, **kw):
        raise OSError("down")
    monkeypatch.setattr(cc1_mod, "post_multipart_chunked", refuse)
    with pytest.raises(UploadError, match="Could not reach the printer"):
        await p.upload_file(path, "a.gcode")


class ScriptedWs(FakeWs):
    def __init__(self, messages=()):
        super().__init__()
        self.messages = list(messages)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.messages:
            return self.messages.pop(0)
        raise StopAsyncIteration


async def test_cc1_connect_does_not_treat_attributes_or_connect_as_idle(cc1_plugin, monkeypatch):
    """A Spooler restart mid-print must wait for the first status frame before
    running the state machine: attributes can arrive first, and the empty
    status at connect must not flush the saved active print as cancelled."""
    cc1_mod = plugin_module(cc1_plugin)
    from printaccount import PrintAccounting, load_active, save_active

    saved = PrintAccounting(filename="box.gcode", started_at=time.time() - 60)
    saved.observe(120)
    save_active("p1", saved)

    ws = ScriptedWs([json.dumps({"Attributes": {"MainboardID": "MB"}})])
    async def fake_connect(url, **kw):
        return ws
    monkeypatch.setattr(cc1_mod, "ws_connect", fake_connect)
    p = make_printer("cc1", "p1", "192.0.2.10", "Bench")
    await p.connect()

    assert p._last_print_state is None
    assert p.attrs.get("MainboardID") == "MB"
    active = load_active("p1")
    assert active is not None and active.print_id == saved.print_id


async def test_cc1_connect_uses_an_updated_ip_and_access_code(cc1_plugin, monkeypatch):
    cc1_mod = plugin_module(cc1_plugin)

    seen = {}

    async def fake_connect(url, **kw):
        seen["url"] = url
        return ScriptedWs()
    monkeypatch.setattr(cc1_mod, "ws_connect", fake_connect)
    p = make_printer("cc1", "p1", "192.0.2.10", "Bench")
    p.ip = "192.0.2.77"
    p.access_code = "new-secret"
    await p.connect()
    assert seen["url"] == "ws://192.0.2.77:3030/websocket"
    assert p.driver.ip == "192.0.2.77" and p.driver.access_code == "new-secret"


@pytest.mark.asyncio
async def test_cc1_fetches_the_web_thumbnail(cc1_plugin, monkeypatch):
    mod = plugin_module(cc1_plugin)
    seen = []

    class Resp:
        status = 200

        def read(self, n=-1):
            return b"png-bytes"

        def getheader(self, name, default=None):
            return "image/png"

    class Conn:
        def __init__(self, host, port, timeout=None):
            seen.append(("connect", host, port))

        def request(self, method, path, headers=None):
            seen.append(("request", method, path))

        def getresponse(self):
            return Resp()

        def close(self):
            pass

    monkeypatch.setattr(mod.http.client, "HTTPConnection",
                        lambda host, port, timeout=None: Conn(host, port, timeout))
    p = connected_cc1(cc1_plugin)
    assert await p.fetch_thumbnail_data("x y.png") == (b"png-bytes", "image/png")
    assert seen == [("connect", "192.0.2.10", 80), ("request", "GET", "/thumbnail/x%20y.png")]
    seen.clear()
    for bad in ("../other.png", "dir/x.png", "dir\\x.png", "a\x00b.png", "",
                "a" * 256 + ".png"):
        assert await p.fetch_thumbnail_data(bad) is None
    assert seen == []
