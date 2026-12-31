"""CC2 as a bundled first-party driver plugin on the driver contract."""

import json

import pytest

from printers import make_printer, registry
from printers.base import PluginDriverConnection
from printers.contract import DriverError, PrinterDriver, STATES

CC2_PLUGIN_ID = "spooler.printer.elegoo.cc2"


class _Msg:
    def __init__(self, topic: str, data: dict):
        self.topic = topic
        self.payload = json.dumps(data).encode()


def plugin_module(host):
    return host.plugins[CC2_PLUGIN_ID].module


def _apply(p):
    d = p.driver
    d._apply_cc2_status()
    p.status = d.status
    p.attrs = d.attrs
    p.phase = d.phase
    p.camera_url = d.camera_url
    p.camera_connected = d.camera_connected
    p._snapshot = None


def test_cc2_is_a_bundled_plugin_driver_with_unchanged_metadata(cc2_plugin):
    CC2Driver = plugin_module(cc2_plugin).CC2Driver
    p = make_printer("cc2", "p1", "192.0.2.10", "Bench")
    assert isinstance(p, PluginDriverConnection)
    assert isinstance(p.driver, CC2Driver)
    assert isinstance(p.driver, PrinterDriver)
    assert p.driver.type == "cc2"
    assert p.silence_timeout_s == 15 and p.driver.silence_timeout_s == 15
    assert p.capabilities == CC2Driver.capabilities == frozenset({
        "temp_nozzle", "temp_bed", "temp_chamber",
        "fan_part", "fan_aux", "fan_chamber",
        "set_temp_nozzle", "set_temp_bed",
        "set_fan_part", "set_fan_aux", "set_fan_chamber",
        "move", "home", "level", "pid", "shaper",
        "upload", "light", "layer", "canvas_records", "file_info",
        "print_options", "read_back"})
    assert p.tray_slots == 4 and p.limits == CC2Driver.limits
    assert p.controls_verified is True and p.estimated_filament is True
    assert CC2Driver.access_code_label == "MQTT password"
    assert CC2Driver.access_code_required is True
    assert CC2Driver.access_code_hint == "12345"
    assert CC2Driver.model_hints == ("centauri carbon 2",)
    assert p.host is p.driver.host
    assert p.to_dict()["time_remaining"] is None

    d = registry.descriptor("cc2")
    assert d.builtin is False
    assert d.plugin == CC2_PLUGIN_ID and d.source == "bundled"
    assert d.connection_cls is None
    assert d.capabilities == CC2Driver.capabilities
    assert d.label == "CC2 – Centauri Carbon 2 (MQTT)"
    assert d.silence_timeout_s == 15 and d.tray_slots == 4
    assert d.levelling_statuses == frozenset({20})
    assert d.access_code_label == "MQTT password"
    assert d.access_code_required is True
    assert d.access_code_hint == "12345"
    assert d.model_hints == ("centauri carbon 2",)
    assert d.manufacturer == "Elegoo"
    assert d.model == "Centauri Carbon 2 (CC2)"
    # Hardware claims stay unchanged: tested firmware and the CC2 error table.
    assert d.firmware_tested == ("02.01.00.00", "02.01.01.07", "02.01.01.13", "02.02.00.03")
    assert d.firmware_notes == {
        "02.02.00.03": "Status, a full print and NFC tag reads/Canvas auto-linking tested 2026-12",
    }
    assert d.error_codes == CC2Driver.error_codes
    # CC2 keeps its fixed 5 s reconnect cadence.
    assert d.retry_backoff is False
    assert [p._retry_delay(i) for i in range(5)] == [5.0] * 5

    made = make_printer("cc2", "p1", "192.0.2.10", "Bench")
    assert isinstance(made, PluginDriverConnection)
    assert isinstance(made.driver, CC2Driver)
    assert made.retry_backoff is False


def test_cc2_translation_produces_a_complete_canonical_snapshot(cc2_plugin):
    p = make_printer("cc2", "p1", "192.0.2.10", "Bench")
    p.connected = True
    p.driver.attrs = {"FirmwareVersion": "02.02.00.03", "Model": "Centauri Carbon 2"}
    p.driver.camera_connected = True
    p.driver.camera_url = "http://192.0.2.10:8080/mjpeg"
    p.driver._cc2_state = {
        "print_status": {
            "state": "printing", "filename": "box.gcode", "print_duration": 120,
            "remaining_time_sec": 300, "current_layer": 5, "total_layer": 40,
        },
        "machine_status": {"status": 2, "sub_status": 2075, "progress": 42},
        "extruder": {"temperature": 210, "target": 215},
        "heater_bed": {"temperature": 60, "target": 65},
        "ztemperature_sensor": {"temperature": 30},
        "fans": {"fan": {"speed": 128}, "aux_fan": {"speed": 0}, "box_fan": {"speed": 255}},
        "gcode_move": {"speed_mode": 2, "speed": 4800},
        "led": {"status": 1},
        "canvas_info": {"active_tray_id": 0, "canvas_list": [{
            "canvas_id": 0, "connected": 1,
            "tray_list": [{"tray_id": 0, "status": 1, "filament_type": "PLA"}]}]},
    }
    _apply(p)
    snap = p.driver.translate_status(p.status, p.attrs, p.connected)
    assert set(snap) >= {
        "state", "print_state", "phase", "print", "temps", "fans", "speed_factor",
        "canvas", "reason", "firmware_version", "camera_url", "camera_connected",
        "attrs", "raw_status", "levelling",
    }
    assert snap["state"] == "printing" and snap["state"] in STATES
    assert snap["print_state"] == "printing"
    assert snap["print"]["filename"] == "box.gcode"
    assert snap["print"]["progress"] == 42
    assert (snap["print"]["layer"], snap["print"]["total_layer"]) == (5, 40)
    assert snap["temps"] == {
        "nozzle": 210, "nozzle_target": 215, "bed": 60, "bed_target": 65,
        "chamber": 30, "chamber_target": None,
    }
    assert snap["fans"] == {"part": 50, "aux": 0, "chamber": 100}
    assert snap["speed_factor"] == 130
    assert snap["firmware_version"] == "02.02.00.03"
    assert snap["camera_url"] == "http://192.0.2.10:8080/mjpeg"
    assert snap["camera_connected"] is True
    assert snap["canvas"]["active_tray"] == 0
    assert snap["canvas"]["trays"][0]["material"] == "PLA"
    assert snap["raw_status"]["PrintInfo"]["Status"] == 3
    d = p.to_dict()
    assert d["state"] == "printing" and d["progress"] == 42
    assert d["nozzle_temp"] == 210 and d["fan_part"] == 50


def test_cc2_translation_keeps_unknown_as_null_and_reported_zero_as_zero(cc2_plugin):
    p = make_printer("cc2", "p1", "192.0.2.10", "Bench")
    p.connected = True
    p.driver._cc2_state = {
        "print_status": {"state": "complete", "print_duration": 0,
                         "remaining_time_sec": 0, "current_layer": 0, "total_layer": 0},
        "machine_status": {"status": 2, "sub_status": 0},
        "extruder": {"temperature": 0, "target": 0},
        "heater_bed": {"temperature": 0, "target": 0},
        "gcode_move": {"speed_factor": 0},
    }
    _apply(p)
    snap = p.driver.translate_status(p.status, p.attrs, p.connected)
    assert snap["temps"]["nozzle"] == 0 and snap["temps"]["chamber"] is None
    assert snap["print"]["layer"] == 0 and snap["print"]["time_remaining_s"] == 0
    assert snap["speed_factor"] == 0
    assert snap["fans"] == {"part": None, "aux": None, "chamber": None}


@pytest.mark.asyncio
async def test_cc2_discovered_serial_is_stored_in_driver_storage(cc2_plugin, caplog):
    p = make_printer("cc2", "p1", "192.0.2.10", "Bench")
    p.connected = True
    p.driver._mqtt_client_id = "cli1"
    p.driver._mqtt_request_id = "req1"
    p.driver._mqtt_serial = None
    p.driver._mqtt_registered = False
    with caplog.at_level("INFO"):
        await p.driver._handle_mqtt_message(_Msg(
            "elegoo/SN777/api_status", {"result": {"machine_status": {"status": 1}}}))
    assert p.driver._mqtt_serial == "SN777"
    assert p.driver.host.storage.get("serial") == "SN777"
    assert "SN777" not in caplog.text


@pytest.mark.asyncio
async def test_cc2_connect_uses_serial_from_driver_storage(cc2_plugin, monkeypatch, caplog):
    cc2_mod = plugin_module(cc2_plugin)
    seen = {"subscribe": [], "publish": []}

    class _Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def subscribe(self, topic, *a, **kw):
            seen["subscribe"].append(topic)

        async def publish(self, topic, payload, *a, **kw):
            seen["publish"].append(topic)

        @property
        def messages(self):
            async def empty():
                if False:
                    yield None
            return empty()

    monkeypatch.setattr(cc2_mod.aiomqtt, "Client", _Client)
    p = make_printer("cc2", "p1", "192.0.2.10", "Bench")
    p.driver.host.storage.set("serial", "SNCACHED")
    with caplog.at_level("INFO"):
        await p.connect()
    assert "elegoo/SNCACHED/api_status" in seen["subscribe"]
    assert "elegoo/SNCACHED/api_register" in seen["publish"]
    assert "SNCACHED" not in caplog.text


@pytest.mark.asyncio
async def test_cc2_camera_url_response_reaches_the_core_snapshot(cc2_plugin):
    p = make_printer("cc2", "p1", "192.0.2.10", "Bench")
    p.connected = True
    p.driver._mqtt_serial = "SN1"
    p.driver._mqtt_client_id = "cli1"
    await p.driver._handle_mqtt_message(_Msg(
        "elegoo/SN1/cli1/api_response",
        {"method": 1042, "result": {"url": "http://192.0.2.10:8080/cam"}}))
    assert p.driver.camera_url == "http://192.0.2.10:8080/cam"
    assert p.to_dict()["camera_url"] == "http://192.0.2.10:8080/cam"


@pytest.mark.asyncio
async def test_cc2_camera_url_for_another_host_is_ignored(cc2_plugin):
    p = make_printer("cc2", "p1", "192.0.2.10", "Bench")
    p.connected = True
    p.driver._mqtt_serial = "SN1"
    p.driver._mqtt_client_id = "cli1"
    await p.driver._handle_mqtt_message(_Msg(
        "elegoo/SN1/cli1/api_response",
        {"method": 1042, "result": {"url": "http://127.0.0.1:9/cam"}}))
    assert p.to_dict()["camera_url"] is None


@pytest.mark.asyncio
async def test_cc2_semantic_commands_flow_through_the_driver(cc2_plugin, monkeypatch):
    cc2_mod = plugin_module(cc2_plugin)
    p = make_printer("cc2", "p1", "192.0.2.10", "Bench")
    sent = []

    async def fake_send(cmd, data=None):
        sent.append((cmd, data))
        return True

    async def no_sleep(_t):
        return None

    monkeypatch.setattr(p, "send_cmd", fake_send)
    monkeypatch.setattr(cc2_mod.asyncio, "sleep", no_sleep)
    assert await p.pause() is True
    assert await p.resume() is True
    assert await p.stop_print() is True
    assert await p.set_light(True) is True
    assert await p.set_speed(130) is True
    with pytest.raises(DriverError, match="50, 100, 130 or 160"):
        await p.set_speed(120)
    assert await p.delete_file("a.gcode") is True
    assert await p.after_light_change() is None
    assert (cc2_mod.CMD_LIGHT, {"LightStatus": {"SecondLight": True}}) in sent
    assert (1031, {"mode": 2}) in sent
    assert (1047, {"storage_media": "local", "file_path": ["a.gcode"],
                   "filename": "a.gcode"}) in sent
    assert sum(1 for cmd, _ in sent if cmd == 1002) == 2
