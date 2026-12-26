"""PrusaLink as a bundled first-party driver plugin on the driver contract."""

import asyncio
import urllib.error

import pytest

import state
from printers import make_printer, registry
from printers.base import PluginDriverConnection
from printers.contract import PrinterDriver, STATES
from uploads import UploadError

PRUSA_PLUGIN_ID = "spooler.printer.prusa.prusalink"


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


def http_error(status: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://prusa", status, "error", {}, None)


def plugin_module(host):
    return host.plugins[PRUSA_PLUGIN_ID].module


def test_prusa_is_a_bundled_plugin_driver_with_unchanged_metadata(prusa_plugin):
    PrusaDriver = plugin_module(prusa_plugin).PrusaDriver
    p = make_printer("prusa", "pid1", "192.0.2.10", "Bench")
    assert isinstance(p, PluginDriverConnection)
    assert isinstance(p.driver, PrusaDriver)
    assert isinstance(p.driver, PrinterDriver)
    assert p.driver.type == "prusa"
    assert p.capabilities == PrusaDriver.capabilities == frozenset({
        "upload", "temp_nozzle", "temp_bed",
    })
    assert p.limits == {} and p.tray_slots == 0
    assert p.controls_verified is False and p.estimated_filament is False
    assert p.host is p.driver.host

    d = registry.descriptor("prusa")
    assert d.builtin is False
    assert d.plugin == PRUSA_PLUGIN_ID and d.source == "bundled"
    assert d.connection_cls is None
    assert d.capabilities == PrusaDriver.capabilities
    assert d.label == "Prusa – PrusaLink HTTP API"
    assert d.model_hints == ("prusa",)
    assert d.access_code_label == "API key"
    assert d.access_code_required is True
    assert d.access_code_hint == "API key from PrusaLink settings"
    # Hardware claims stay unchanged: no tested firmware or error codes are claimed.
    assert d.firmware_tested == () and d.firmware_notes == {} and d.error_codes == ()
    # HTTP polling keeps the fixed 5 s retry cadence.
    assert d.retry_backoff is False
    assert [p._retry_delay(i) for i in range(5)] == [5.0] * 5

    made = make_printer("prusa", "pid1", "192.0.2.10", "Bench")
    assert isinstance(made, PluginDriverConnection)
    assert isinstance(made.driver, PrusaDriver)
    assert made.retry_backoff is False


def test_prusa_translation_produces_a_complete_canonical_snapshot(prusa_plugin):
    p = make_printer("prusa", "pid1", "192.0.2.10", "Bench")
    p.connected = True
    p.driver.attrs = {"FirmwareVersion": "6.1.0"}
    p.driver._apply_status({
        "printer": {
            "state": "PRINTING", "temp_nozzle": 210, "target_nozzle": 215,
            "temp_bed": 60, "target_bed": 65, "speed": 100,
        },
    }, {
        "state": "PRINTING", "file": {"name": "box.gcode"},
        "time_printing": 120, "time_remaining": 300, "progress": 40,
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
        "filename": "box.gcode", "progress": 40, "layer": None, "total_layer": None,
        "time_elapsed_s": 120, "time_remaining_s": 300, "time_total_s": 100,
        "filament_mm": None,
    }
    assert snap["temps"] == {
        "nozzle": 210, "nozzle_target": 215, "bed": 60, "bed_target": 65,
        "chamber": None, "chamber_target": None,
    }
    assert snap["fans"] == {"part": None, "aux": None, "chamber": None}
    assert snap["speed_factor"] == 100
    assert snap["canvas"] is None and snap["reason"] is None
    assert snap["firmware_version"] == "6.1.0"
    assert snap["raw_status"]["PrintInfo"]["Filename"] == "box.gcode"
    assert snap["attrs"] == {"FirmwareVersion": "6.1.0"}
    assert snap["levelling"] is False


def test_prusa_translation_keeps_unknown_as_null_and_reported_zero_as_zero(prusa_plugin):
    p = make_printer("prusa", "pid1", "192.0.2.10", "Bench")
    p.connected = True
    p.driver._apply_status({
        "printer": {
            "state": "PRINTING", "temp_nozzle": 0, "target_nozzle": 0,
            "temp_bed": 0, "target_bed": 0, "speed": 0,
        },
    }, {})
    snap = p.driver.translate_status()
    assert snap["print"]["layer"] is None and snap["print"]["total_layer"] is None
    assert snap["print"]["time_elapsed_s"] is None
    assert snap["print"]["time_remaining_s"] is None
    assert snap["print"]["filament_mm"] is None
    assert snap["temps"]["nozzle"] == 0 and snap["temps"]["nozzle_target"] == 0
    assert snap["temps"]["bed"] == 0 and snap["temps"]["bed_target"] == 0
    assert snap["temps"]["chamber"] is None
    assert snap["fans"] == {"part": None, "aux": None, "chamber": None}
    assert snap["speed_factor"] == 0

    p.driver._apply_status({"printer": {"state": "IDLE"}}, {})
    snap = p.driver.translate_status()
    assert snap["state"] == "idle" and snap["print_state"] == "idle"
    assert snap["print"]["time_elapsed_s"] == 0
    assert snap["print"]["time_remaining_s"] == 0
    assert snap["print"]["filament_mm"] == 0.0


@pytest.mark.asyncio
async def test_prusa_semantic_commands_go_through_the_driver(
        prusa_plugin, monkeypatch):
    p = make_printer("prusa", "pid1", "192.0.2.10", "Bench")
    calls = []

    async def req(method, path, body=None):
        calls.append((method, path, body))
        return {}

    monkeypatch.setattr(p.driver, "_req", req)
    assert await p.pause() is True
    assert await p.resume() is True
    assert await p.stop_print() is True
    assert await p.start_print_file("usb/a b.gcode") is True
    assert calls == [
        ("PUT", "/api/v1/job", {"action": "pause"}),
        ("PUT", "/api/v1/job", {"action": "resume"}),
        ("DELETE", "/api/v1/job", None),
        ("POST", "/api/v1/files/usb/a b.gcode", {"command": "print"}),
    ]

    calls.clear()

    def not_found(*a, **kw):
        raise http_error(404)

    monkeypatch.setattr(p.driver, "_req", not_found)
    assert await p.start_print_file("local/a.gcode") is False

    async def boom(*a, **kw):
        raise OSError("down")

    monkeypatch.setattr(p.driver, "_req", boom)
    assert await p.pause() is False
    assert await p.resume() is False
    assert await p.stop_print() is False


@pytest.mark.asyncio
async def test_prusa_start_and_delete_try_usb_then_local(prusa_plugin, monkeypatch):
    p = make_printer("prusa", "pid1", "192.0.2.10", "Bench")
    calls = []

    async def req(method, path, body=None):
        calls.append((method, path, body))
        if path.startswith("/api/v1/files/usb/"):
            raise http_error(404)
        return {}

    monkeypatch.setattr(p.driver, "_req", req)
    assert await p.start_print_file("/usb/a.gcode") is True
    assert calls == [
        ("POST", "/api/v1/files/usb/a.gcode", {"command": "print"}),
        ("POST", "/api/v1/files/local/a.gcode", {"command": "print"}),
    ]
    calls.clear()
    assert await p.delete_file("a.gcode") is True
    assert calls == [
        ("DELETE", "/api/v1/files/usb/a.gcode", None),
        ("DELETE", "/api/v1/files/local/a.gcode", None),
    ]
    calls.clear()
    assert await p.delete_files(["a.gcode", "b.gcode"]) is True
    assert ("DELETE", "/api/v1/files/usb/a.gcode", None) in calls
    assert ("DELETE", "/api/v1/files/local/b.gcode", None) in calls

    async def not_found(*a, **kw):
        raise http_error(404)

    monkeypatch.setattr(p.driver, "_req", not_found)
    assert await p.start_print_file("missing.gcode") is False
    assert await p.delete_file("missing.gcode") is False
    assert await p.delete_files(["missing.gcode"]) is False
    assert await p.delete_files([]) is False


@pytest.mark.asyncio
async def test_prusa_file_list_and_upload_operations(
        prusa_plugin, monkeypatch, tmp_path, broadcasts):
    p = make_printer("prusa", "pid1", "192.0.2.10", "Bench", access_code="secret")
    raw = {"files": [
        {"name": "a.gcode", "path": "/usb/a.gcode", "size": 12},
        {"name": "folder", "type": "FOLDER", "children": [
            {"name": "nested.gcode", "path": "/usb/folder/nested.gcode", "size": 4},
        ]},
    ]}

    async def req(method, path, body=None):
        if path == "/api/v1/files/usb":
            return raw
        return {}

    monkeypatch.setattr(p.driver, "_req", req)
    assert await p.request_file_list() is True
    msg = next(m for m in broadcasts if m["type"] == "file_list")
    assert msg["printer_id"] == "pid1"
    assert msg["files"] == [
        {"name": "a.gcode", "path": "/usb/a.gcode", "size": 12, "is_dir": False,
         "print_time": None, "layers": None, "filament_g": None},
        {"name": "folder", "path": "/usb/folder", "size": 0, "is_dir": True,
         "print_time": None, "layers": None, "filament_g": None},
        {"name": "nested.gcode", "path": "/usb/folder/nested.gcode", "size": 4,
         "is_dir": False, "print_time": None, "layers": None, "filament_g": None},
    ]

    async def boom(*a, **kw):
        raise OSError("down")

    monkeypatch.setattr(p.driver, "_req", boom)
    assert await p.request_file_list() is False
    err = [m for m in broadcasts if m["type"] == "file_list"][-1]
    assert err["files"] == [] and err["error"].startswith("Could not load files:")

    f = tmp_path / "a.gcode"
    f.write_bytes(b"G28\n")
    captured = {}

    def fake_put(host, port, path, local_path, headers=None, timeout=None):
        captured.update(host=host, port=port, path=path, local_path=local_path,
                        headers=headers, timeout=timeout)
        return 201, b"{}"

    prusa_mod = plugin_module(prusa_plugin)
    monkeypatch.setattr(prusa_mod, "put_file", fake_put)
    assert await p.upload_file(f, "a b.gcode", start_after=True) is True
    assert captured["host"] == "192.0.2.10" and captured["port"] == 80
    assert captured["path"] == "/api/v1/files/usb/a%20b.gcode"
    assert captured["local_path"] == f
    assert captured["headers"] == {
        "Overwrite": "?1", "Print-After-Upload": "?1", "X-Api-Key": "secret",
    }

    monkeypatch.setattr(prusa_mod, "put_file", lambda *a, **kw: (500, b"nope"))
    with pytest.raises(UploadError, match="PrusaLink rejected the upload"):
        await p.upload_file(f, "a.gcode")

    def refuse(*a, **kw):
        raise OSError("down")

    monkeypatch.setattr(prusa_mod, "put_file", refuse)
    with pytest.raises(UploadError, match="Could not reach the printer"):
        await p.upload_file(f, "a.gcode")


@pytest.mark.asyncio
async def test_prusa_polling_and_reconnect_run_through_core_lifecycle(
        prusa_plugin, monkeypatch, broadcasts):
    p = make_printer("prusa", "pid1", "192.0.2.10", "Bench")
    p._retry_delay = lambda attempt: 0.005
    mode = {"ok": True}
    requests = []

    async def req(method, path, body=None):
        requests.append((method, path))
        if not mode["ok"]:
            raise ConnectionRefusedError("no")
        if path == "/api/v1/info":
            return {"firmware": "6.1.0"}
        if path == "/api/v1/status":
            return {"printer": {
                "state": "PRINTING", "temp_nozzle": 210, "target_nozzle": 215,
                "temp_bed": 60, "target_bed": 65, "speed": 100,
            }}
        if path == "/api/v1/job":
            return {
                "state": "PRINTING", "file": {"name": "box.gcode"},
                "time_printing": 120, "time_remaining": 300, "progress": 40,
            }
        return {}

    prusa_mod = plugin_module(prusa_plugin)
    monkeypatch.setattr(prusa_mod, "POLL_INTERVAL", 0.01)
    monkeypatch.setattr(p.driver, "_req", req)
    task = asyncio.create_task(p.start())
    try:
        await until(lambda: p.connected and p.to_dict()["state"] == "printing")
        assert p.last_seen is not None
        assert p.to_dict()["firmware_version"] == "6.1.0"
        assert p.to_dict()["progress"] == 40
        assert p.to_dict()["nozzle_temp"] == 210
        assert any(m.get("type") == "printer_update" and m["printer"]["connected"]
                   for m in broadcasts)
        assert ("GET", "/api/v1/status") in requests
        assert ("GET", "/api/v1/job") in requests
        assert ("GET", "/api/v1/info") in requests

        mode["ok"] = False
        await until(lambda: not p.connected and p.offline_reason == "refused")
        assert p.to_dict()["state"] == "offline"

        mode["ok"] = True
        await until(lambda: p.connected and p.to_dict()["state"] == "printing")
        assert p.offline_reason is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    await p.driver.close()
    await p.driver.close()
