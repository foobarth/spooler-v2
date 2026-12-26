"""Moonraker as a bundled first-party driver plugin on the driver contract."""

import asyncio

import pytest

import state
from printers import make_printer, registry
from printers.base import PluginDriverConnection
from printers.contract import PrinterDriver, STATES
from uploads import UploadError

MOONRAKER_PLUGIN_ID = "spooler.printer.klipper.moonraker"


@pytest.fixture
def broadcasts(monkeypatch):
    sent = []

    async def capture(msg):
        sent.append(msg)

    monkeypatch.setattr(state, "broadcast_to_browsers", capture)
    return sent


async def until(check, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not check():
        if loop.time() > end:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


def plugin_module(host):
    return host.plugins[MOONRAKER_PLUGIN_ID].module


def test_moonraker_is_a_bundled_plugin_driver_with_unchanged_metadata(moonraker_plugin):
    MoonrakerDriver = plugin_module(moonraker_plugin).MoonrakerDriver
    p = make_printer("moonraker", "pid1", "192.0.2.10", "Bench")
    assert isinstance(p, PluginDriverConnection)
    assert isinstance(p.driver, MoonrakerDriver)
    assert isinstance(p.driver, PrinterDriver)
    assert p.driver.type == "moonraker"
    assert p.capabilities == MoonrakerDriver.capabilities == frozenset({
        "upload", "temp_nozzle", "temp_bed", "layer",
    })
    assert p.limits == {} and p.tray_slots == 0
    assert p.controls_verified is False and p.estimated_filament is False
    assert p.host is p.driver.host

    d = registry.descriptor("moonraker")
    assert d.builtin is False
    assert d.plugin == MOONRAKER_PLUGIN_ID and d.source == "bundled"
    assert d.connection_cls is None
    assert d.capabilities == MoonrakerDriver.capabilities
    assert d.label == "Klipper – Moonraker HTTP API"
    assert d.model_hints == ("klipper", "voron", "ratrig")
    assert d.access_code_label == "API key"
    assert d.access_code_required is False
    assert d.access_code_hint == "API key (optional)"
    # Hardware claims stay unchanged: no tested firmware or error codes are claimed.
    assert d.firmware_tested == () and d.firmware_notes == {} and d.error_codes == ()
    # HTTP polling keeps the fixed 5 s retry cadence.
    assert d.retry_backoff is False
    assert [p._retry_delay(i) for i in range(5)] == [5.0] * 5

    made = make_printer("moonraker", "pid1", "192.0.2.10", "Bench")
    assert isinstance(made, PluginDriverConnection)
    assert isinstance(made.driver, MoonrakerDriver)
    assert made.retry_backoff is False


def test_moonraker_translation_produces_a_complete_canonical_snapshot(moonraker_plugin):
    p = make_printer("moonraker", "pid1", "192.0.2.10", "Bench")
    p.connected = True
    p.driver.attrs = {"FirmwareVersion": "v0.12.0"}
    p.driver._apply_status({
        "print_stats": {
            "state": "printing",
            "filename": "box.gcode",
            "print_duration": 120,
            "filament_used": 500,
            "info": {"current_layer": 12, "total_layer": 80},
        },
        "display_status": {"progress": 0.15},
        "extruder": {"temperature": 210, "target": 215},
        "heater_bed": {"temperature": 60, "target": 65},
        "webhooks": {},
    })
    snap = p.driver.translate_status()
    assert set(snap) >= {
        "state", "print_state", "phase", "print", "temps", "fans", "speed_factor",
        "canvas", "reason", "firmware_version", "camera_url", "camera_connected",
        "attrs", "raw_status", "levelling",
    }
    assert snap["state"] == "printing" and snap["state"] in STATES
    assert snap["print_state"] == "printing"
    assert snap["phase"] is None
    assert snap["print"] == {
        "filename": "box.gcode", "progress": 15, "layer": 12, "total_layer": 80,
        "time_elapsed_s": 120, "time_remaining_s": None, "time_total_s": 100,
        "filament_mm": 500.0,
    }
    assert snap["temps"] == {
        "nozzle": 210, "nozzle_target": 215, "bed": 60, "bed_target": 65,
        "chamber": None, "chamber_target": None,
    }
    assert snap["fans"] == {"part": None, "aux": None, "chamber": None}
    assert snap["speed_factor"] is None
    assert snap["canvas"] is None and snap["reason"] is None
    assert snap["firmware_version"] == "v0.12.0"
    assert snap["raw_status"]["PrintInfo"]["Filename"] == "box.gcode"
    assert snap["attrs"] == {"FirmwareVersion": "v0.12.0"}
    assert snap["levelling"] is False


def test_moonraker_translation_keeps_unknown_as_null_and_reported_zero_as_zero(
        moonraker_plugin):
    p = make_printer("moonraker", "pid1", "192.0.2.10", "Bench")
    p.connected = True
    p.driver._apply_status({
        "print_stats": {
            "state": "printing",
            "info": {"current_layer": 0, "total_layer": 0},
            "message": "Filament runout detected",
        },
        "extruder": {"temperature": 0, "target": 0},
        "heater_bed": {"temperature": 0, "target": 0},
    })
    snap = p.driver.translate_status()
    assert snap["print"]["layer"] == 0 and snap["print"]["total_layer"] == 0
    assert snap["print"]["time_elapsed_s"] is None
    assert snap["print"]["time_remaining_s"] is None
    assert snap["print"]["filament_mm"] is None
    assert snap["temps"]["nozzle"] == 0 and snap["temps"]["nozzle_target"] == 0
    assert snap["temps"]["bed"] == 0 and snap["temps"]["bed_target"] == 0
    assert snap["temps"]["chamber"] is None
    assert snap["fans"] == {"part": None, "aux": None, "chamber": None}
    assert snap["speed_factor"] is None
    assert snap["reason"]["category"] == "filament_runout"

    p.driver._apply_status({"print_stats": {"state": "standby"}})
    snap = p.driver.translate_status()
    assert snap["state"] == "idle" and snap["print_state"] == "idle"
    assert snap["print"]["time_elapsed_s"] == 0
    assert snap["print"]["time_remaining_s"] == 0
    assert snap["print"]["filament_mm"] == 0.0


@pytest.mark.asyncio
async def test_moonraker_semantic_commands_go_through_the_driver(
        moonraker_plugin, monkeypatch):
    p = make_printer("moonraker", "pid1", "192.0.2.10", "Bench")
    calls = []

    async def req(method, path, body=None):
        calls.append((method, path, body))
        return {}

    monkeypatch.setattr(p.driver, "_req", req)
    assert await p.pause() is True
    assert await p.resume() is True
    assert await p.stop_print() is True
    assert await p.start_print_file("/a b.gcode") is True
    assert calls == [
        ("POST", "/printer/print/pause", None),
        ("POST", "/printer/print/resume", None),
        ("POST", "/printer/print/cancel", None),
        ("POST", "/printer/print/start?filename=a%20b.gcode", None),
    ]

    async def boom(*a, **kw):
        raise OSError("down")

    monkeypatch.setattr(p.driver, "_req", boom)
    assert await p.pause() is False
    assert await p.resume() is False
    assert await p.stop_print() is False
    assert await p.start_print_file("a.gcode") is False


@pytest.mark.asyncio
async def test_moonraker_file_list_delete_and_upload_operations(
        moonraker_plugin, monkeypatch, tmp_path, broadcasts):
    p = make_printer("moonraker", "pid1", "192.0.2.10", "Bench", access_code="secret")
    calls = []

    async def req(method, path, body=None):
        calls.append((method, path, body))
        if path == "/server/files/list":
            return {"result": [
                {"path": "a.gcode", "size": 12},
                {"path": "note.txt", "size": 3},
                {"filename": "b.GCO"},
                {"name": "c.g"},
            ]}
        return {}

    monkeypatch.setattr(p.driver, "_req", req)
    assert await p.request_file_list() is True
    msg = next(m for m in broadcasts if m["type"] == "file_list")
    assert msg["printer_id"] == "pid1"
    assert msg["files"] == [
        {"name": "a.gcode", "path": "a.gcode", "size": 12, "is_dir": False,
         "print_time": None, "layers": None, "filament_g": None},
        {"name": "b.GCO", "path": "b.GCO", "size": 0, "is_dir": False,
         "print_time": None, "layers": None, "filament_g": None},
        {"name": "c.g", "path": "c.g", "size": 0, "is_dir": False,
         "print_time": None, "layers": None, "filament_g": None},
    ]

    assert await p.delete_file("/dir/a b.gcode") is True
    assert calls[-1] == ("DELETE", "/server/files/gcodes/dir/a%20b.gcode", None)
    calls.clear()
    assert await p.delete_files(["a.gcode", "b c.gcode"]) is True
    assert calls == [
        ("DELETE", "/server/files/gcodes/a.gcode", None),
        ("DELETE", "/server/files/gcodes/b%20c.gcode", None),
    ]
    assert await p.delete_files([]) is False

    async def boom(*a, **kw):
        raise OSError("down")

    monkeypatch.setattr(p.driver, "_req", boom)
    assert await p.delete_file("a.gcode") is False
    assert await p.delete_files(["a.gcode"]) is False
    assert await p.request_file_list() is False
    err = [m for m in broadcasts if m["type"] == "file_list"][-1]
    assert err["files"] == [] and err["error"].startswith("Could not load files:")

    f = tmp_path / "a.gcode"
    f.write_bytes(b"G28\n")
    captured = {}

    def fake_post(host, port, endpoint, fields, field, remote_name, local_path,
                  headers=None, timeout=None):
        captured.update(host=host, port=port, endpoint=endpoint, fields=fields,
                        field=field, remote_name=remote_name, local_path=local_path,
                        headers=headers, timeout=timeout)
        return 201, b"{}"

    moonraker_mod = plugin_module(moonraker_plugin)
    monkeypatch.setattr(moonraker_mod, "post_multipart_file", fake_post)
    assert await p.upload_file(f, "a.gcode", start_after=True) is True
    assert captured["host"] == "192.0.2.10" and captured["port"] == 7125
    assert captured["endpoint"] == "/server/files/upload"
    assert captured["fields"] == {"root": "gcodes", "print": "true"}
    assert captured["field"] == "file" and captured["remote_name"] == "a.gcode"
    assert captured["local_path"] == f
    assert captured["headers"] == {"X-Api-Key": "secret"}

    monkeypatch.setattr(moonraker_mod, "post_multipart_file",
                        lambda *a, **kw: (500, b"nope"))
    with pytest.raises(UploadError, match="Moonraker rejected the upload"):
        await p.upload_file(f, "a.gcode")

    def refuse(*a, **kw):
        raise OSError("down")

    monkeypatch.setattr(moonraker_mod, "post_multipart_file", refuse)
    with pytest.raises(UploadError, match="Could not reach the printer"):
        await p.upload_file(f, "a.gcode")


@pytest.mark.asyncio
async def test_moonraker_polling_and_reconnect_run_through_core_lifecycle(
        moonraker_plugin, monkeypatch, broadcasts):
    p = make_printer("moonraker", "pid1", "192.0.2.10", "Bench")
    p._retry_delay = lambda attempt: 0.005
    mode = {"ok": True}
    requests = []

    async def req(method, path, body=None):
        requests.append((method, path))
        if not mode["ok"]:
            raise ConnectionRefusedError("no")
        if path == "/printer/info":
            return {"result": {"software_version": "v0.12.0"}}
        if path and path.startswith("/printer/objects/query"):
            return {"result": {"status": {
                "print_stats": {
                    "state": "printing", "filename": "box.gcode",
                    "print_duration": 30, "filament_used": 100,
                    "info": {"current_layer": 1, "total_layer": 10},
                },
                "display_status": {"progress": 0.25},
                "extruder": {"temperature": 210, "target": 215},
                "heater_bed": {"temperature": 60, "target": 65},
            }}}
        return {}

    moonraker_mod = plugin_module(moonraker_plugin)
    monkeypatch.setattr(moonraker_mod, "POLL_INTERVAL", 0.01)
    monkeypatch.setattr(p.driver, "_req", req)
    task = asyncio.create_task(p.start())
    try:
        await until(lambda: p.connected and p.to_dict()["state"] == "printing")
        assert p.last_seen is not None
        assert p.to_dict()["firmware_version"] == "v0.12.0"
        assert p.to_dict()["progress"] == 25
        assert any(m.get("type") == "printer_update" and m["printer"]["connected"]
                   for m in broadcasts)
        assert requests[0] == ("GET", moonraker_mod._QUERY_PATH)

        mode["ok"] = False
        await until(lambda: not p.connected and p.offline_reason == "refused")
        assert p.to_dict()["state"] == "offline"

        mode["ok"] = True
        await until(lambda: p.connected and p.to_dict()["state"] == "printing")
        assert p.offline_reason is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    # close() is idempotent for the HTTP session.
    await p.driver.close()
    await p.driver.close()
