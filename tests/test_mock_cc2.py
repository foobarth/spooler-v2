"""scripts/mock/cc2.py -- the made-up CC2 answers the bundled CC2 driver.

The driver talks MQTT to the printer's own broker; here that is the mock's
broker on a free port on 127.0.0.1, and the driver is the bundled
spooler.printer.elegoo.cc2 plugin as is.
"""

import asyncio
import socket

import aiomqtt
import pytest

import state
from printers import make_printer
from scripts.mock.cc1 import MockFile
from scripts.mock.cc2 import MockCC2
from scripts.mock.mqtt import matches

CC2_PLUGIN_ID = "spooler.printer.elegoo.cc2"
FILES = [
    MockFile("dragon_0.2mm_PLA_6h12m.gcode", size=14_100_000, layers=412, filament_mm=49_000),
    MockFile("bike-hook_x6.gcode", size=3_200_000, layers=120, filament_mm=9_000),
]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _until(check, timeout=8.0):
    end = asyncio.get_running_loop().time() + timeout
    while not check():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.02)


@pytest.mark.parametrize("pattern,topic,expected", [
    ("elegoo/#", "elegoo/SN1/api_status", True),
    ("elegoo/+/+/register_response", "elegoo/SN1/cli1/register_response", True),
    ("elegoo/+/api_status", "elegoo/SN1/cli1/api_response", False),
    ("elegoo/SN1/api_status", "elegoo/SN1/api_status", True),
])
def test_topic_filters(pattern, topic, expected):
    assert matches(pattern, topic) is expected


async def _rig(monkeypatch, cc2_plugin, access_code=None, password=""):
    cc2_mod = cc2_plugin.plugins[CC2_PLUGIN_ID].module
    sent = []

    async def browsers(msg):
        sent.append(msg)

    monkeypatch.setattr(state, "broadcast_to_browsers", browsers)
    port = _free_port()

    class _Client(aiomqtt.Client):          # the driver's port 1883, moved to the free one
        def __init__(self, *a, **k):
            super().__init__(*a, **{**k, "port": port})

    monkeypatch.setattr(cc2_mod.aiomqtt, "Client", _Client)
    mock = MockCC2(files=list(FILES), access_code=access_code, print_seconds=0.6, tick=0.05,
                   push_interval=0.05)
    server = await mock.serve("127.0.0.1", port)
    p = make_printer("cc2", "mock-cc2", "127.0.0.1", "Mock CC2", access_code=password)
    return mock, server, p, sent


async def _teardown(mock, server):
    mock.stop()
    server.close()
    others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    for t in others:
        t.cancel()
    await asyncio.gather(*others, return_exceptions=True)


@pytest.fixture
async def rig(monkeypatch, cc2_plugin):
    mock, server, p, sent = await _rig(monkeypatch, cc2_plugin)
    task = asyncio.create_task(p.connect())
    await _until(lambda: p.driver._mqtt_registered and p.attrs.get("FirmwareVersion"))
    yield mock, p, sent
    task.cancel()
    await _teardown(mock, server)


async def test_the_driver_finds_the_serial_registers_and_reads_the_printer(rig):
    mock, p, _ = rig
    await _until(lambda: p.status.get("canvas_info"))
    d = p.to_dict()
    assert d["connected"] and d["state"] == "idle"
    assert p.attrs["MainboardID"] == "MOCKCC2000001" and p.attrs["FirmwareVersion"] == "02.01.01.13"
    trays = p.status["canvas_info"]["canvas_list"][0]["tray_list"]
    assert [t["filament_type"] for t in trays] == ["PLA", "PETG", "PLA", ""]


async def test_the_file_list_and_a_file_s_details_reach_the_browsers(rig):
    mock, p, sent = rig
    await p.request_file_list()
    await _until(lambda: any(m.get("type") == "file_list" for m in sent))
    files = next(m for m in sent if m.get("type") == "file_list")["files"]
    assert [f["name"] for f in files] == ["dragon_0.2mm_PLA_6h12m.gcode", "bike-hook_x6.gcode"]
    await p.fetch_file_info("dragon_0.2mm_PLA_6h12m.gcode")
    info = next(m for m in sent if m.get("type") == "file_info")
    assert info["layers"] == 412 and info["thumbnail_b64"] and len(info["color_map"]) == 2


async def test_a_file_sent_straight_to_the_printer_is_read_before_it_is_printed(
        cc2_plugin, monkeypatch):
    """The whole way: the setting, the status poller, the printer's list and the read (#379)."""
    cc2_mod = cc2_plugin.plugins[CC2_PLUGIN_ID].module
    read = []

    def fake(host, port, filename, token, dest, **kw):
        read.append(filename)
        dest.write_bytes(b";LAYER:0\nM600\nG1 X1\n")
        return 1
    monkeypatch.setattr(cc2_mod, "get_file_from_cc2", fake)
    monkeypatch.setattr(cc2_mod, "POLL_INTERVAL_S", 0.05)
    monkeypatch.setattr(cc2_mod, "FILE_CHECK_S", 0)
    cc2_plugin.patch_settings(CC2_PLUGIN_ID, {"read_new_files": True})
    mock, server, p, sent = await _rig(monkeypatch, cc2_plugin)
    task = asyncio.create_task(p.connect())
    try:
        await _until(lambda: p.driver._seen_files is not None)
        mock.files.append(MockFile("fresh.gcode", size=11_600, layers=3, filament_mm=100,
                                   created=1_766_000_100))
        await _until(lambda: read)
    finally:
        task.cancel()
        await _teardown(mock, server)
    assert read == ["fresh.gcode"]
    assert not any(m.get("type") == "file_list" for m in sent)


async def test_the_list_is_checked_at_once_after_a_file_transfer(cc2_plugin, monkeypatch):
    """Do not wait 30 s when a transfer (status 11) ends (#379). That an upload shows it is
    read from the stock 02.01.01.13 and 02.02.00.03 program code, not seen on a printer."""
    cc2_mod = cc2_plugin.plugins[CC2_PLUGIN_ID].module
    read = []

    def fake(host, port, filename, token, dest, **kw):
        read.append(filename)
        dest.write_bytes(b";LAYER:0\nM600\nG1 X1\n")
        return 1
    monkeypatch.setattr(cc2_mod, "get_file_from_cc2", fake)
    monkeypatch.setattr(cc2_mod, "POLL_INTERVAL_S", 0.05)
    monkeypatch.setattr(cc2_mod, "FILE_CHECK_S", 3600)
    cc2_plugin.patch_settings(CC2_PLUGIN_ID, {"read_new_files": True})
    mock, server, p, _ = await _rig(monkeypatch, cc2_plugin)
    task = asyncio.create_task(p.connect())
    try:
        await _until(lambda: p.driver._seen_files is not None)
        mock.files.append(MockFile("fresh.gcode", size=11_600, layers=3, filament_mm=100,
                                   created=1_766_000_100))
        await asyncio.sleep(0.3)
        assert read == []
        mock.state["machine_status"].update(status=11, sub_status=3000)
        await _until(lambda: p.driver._cc2_state["machine_status"]["status"] == 11)
        mock.state["machine_status"].update(status=1, sub_status=0)
        await _until(lambda: read)
    finally:
        task.cancel()
        await _teardown(mock, server)
    assert read == ["fresh.gcode"]


async def test_a_started_print_heats_prints_and_completes(rig):
    mock, p, _ = rig
    seen = set()
    assert await p.start_print_file("bike-hook_x6.gcode", {"slot_map": [{"t": 0, "canvas_id": 0, "tray_id": 0}]})

    def note():
        seen.add(p.to_dict()["state"])
        return "complete" in seen
    await _until(note)
    assert {"preparing", "printing", "complete"} <= seen


async def test_pause_resume_and_stop(rig, cc2_plugin):
    mock, p, _ = rig
    cc2_mod = cc2_plugin.plugins[CC2_PLUGIN_ID].module
    mock.print_seconds = 3
    await p.start_print_file("dragon_0.2mm_PLA_6h12m.gcode",
                             {"slot_map": [{"t": 0, "canvas_id": 0, "tray_id": 0}]})
    await _until(lambda: p.to_dict()["state"] == "printing")
    await p.send_cmd(cc2_mod.CMD_PAUSE, {})
    await _until(lambda: p.to_dict()["state"] == "paused")
    await p.send_cmd(cc2_mod.CMD_RESUME, {})
    await _until(lambda: p.to_dict()["state"] == "printing")
    await p.send_cmd(cc2_mod.CMD_STOP, {})
    await _until(lambda: p.to_dict()["state"] == "cancelled")


async def test_the_light_and_deleting_a_file(rig):
    mock, p, _ = rig
    assert await p.set_light(True)
    await _until(lambda: mock.state["led"]["status"] == 1)
    await p.delete_files(["bike-hook_x6.gcode"])
    await _until(lambda: [f.name for f in mock.files] == ["dragon_0.2mm_PLA_6h12m.gcode"])


async def test_a_wrong_access_code_is_refused_as_a_real_cc2_does(monkeypatch, cc2_plugin):
    """CONNACK 5 (not authorised), as the printer's own broker answers a wrong code."""
    mock, server, p, _ = await _rig(
        monkeypatch, cc2_plugin, access_code="right", password="wrong")
    try:
        with pytest.raises(aiomqtt.MqttCodeError) as caught:
            async with aiomqtt.Client("127.0.0.1", username="elegoo", password="wrong"):
                pass
        assert str(caught.value.rc) == "Not authorized"
    finally:
        await _teardown(mock, server)
