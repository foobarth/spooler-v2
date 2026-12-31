"""I2: last_seen means "the printer itself said something", and the browser
compares it against the server's clock, not its own."""

import asyncio
import json
import time

import pytest

import persistence
import state
from httpd import ws_handler
from printers.base import PrinterConnection
from printers import make_printer


@pytest.fixture(autouse=True)
def quiet_browsers(monkeypatch):
    async def nobody(msg):
        pass
    monkeypatch.setattr(state, "broadcast_to_browsers", nobody)


def test_to_dict_carries_the_servers_clock():
    p = PrinterConnection("a", "10.0.0.1", "A")
    before = time.time()
    d = p.to_dict()
    assert before <= d["server_time"] <= time.time()


@pytest.mark.asyncio
async def test_broadcasting_state_does_not_count_as_hearing_from_the_printer():
    p = PrinterConnection("a", "10.0.0.1", "A")
    p.connected = True
    await p._broadcast_state()
    assert p.last_seen is None
    p._mark_seen()
    assert p.last_seen is not None


@pytest.mark.asyncio
async def test_renaming_or_readdressing_a_printer_leaves_last_seen_alone(monkeypatch):
    p = PrinterConnection("a", "10.0.0.1", "A")
    p.connected = True
    p.last_seen = 1000.0
    monkeypatch.setattr(state, "printers", {"a": p})
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
    monkeypatch.setattr(p, "start", lambda: asyncio.sleep(0))      # no real reconnect
    sent = []

    class WS:
        async def send(self, data):
            sent.append(data)
    await ws_handler.handle_browser_message(
        WS(), json.dumps({"action": "update_printer", "printer_id": "a", "name": "Renamed", "ip": "10.0.0.2"}))
    assert p.name == "Renamed" and p.ip == "10.0.0.2"
    assert p.last_seen == 1000.0


@pytest.mark.asyncio
async def test_cc1_message_marks_seen():
    p = make_printer("cc1", "a", "10.0.0.1", "A")
    await p.driver.handle_message(json.dumps({"Status": {"PrintInfo": {"Status": 0}}}))
    assert p.last_seen is not None


class _Msg:
    def __init__(self, topic, data=None):
        self.topic = topic
        self.payload = json.dumps(data or {}).encode()


@pytest.mark.asyncio
async def test_cc2_counts_printer_topics_but_not_our_own_echoes(cc2_plugin):
    from printers import make_printer
    p = make_printer("cc2", "a", "10.0.0.1", "A")
    p.driver._mqtt_serial = "SN1"
    await p.driver._handle_mqtt_message(_Msg("elegoo/SN1/c1/api_request", {"method": 1002}))
    await p.driver._handle_mqtt_message(_Msg("elegoo/SN1/api_register", {"client_id": "c1"}))
    assert p.last_seen is None
    await p.driver._handle_mqtt_message(_Msg("elegoo/SN1/api_status", {"result": {"machine_status": {"status": 1}}}))
    assert p.last_seen is not None


@pytest.mark.asyncio
async def test_moonraker_marks_seen_on_a_successful_poll(monkeypatch, moonraker_plugin):
    from printers import make_printer

    async def stop(*a):
        raise asyncio.CancelledError

    p = make_printer("moonraker", "a", "10.0.0.1", "A")

    async def req(*a, **k):
        return {"result": {"status": {}}}
    monkeypatch.setattr(p.driver, "_req", req)
    moonraker_mod = moonraker_plugin.plugins[
        "spooler.printer.klipper.moonraker"].module
    monkeypatch.setattr(moonraker_mod.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        await p.connect()
    assert p.last_seen is not None


@pytest.mark.asyncio
async def test_prusa_marks_seen_on_a_successful_poll(monkeypatch, prusa_plugin):
    from printers import make_printer

    async def stop(*a):
        raise asyncio.CancelledError

    p = make_printer("prusa", "a", "10.0.0.1", "A")

    async def req(*a, **k):
        return {"result": {"status": {}}}
    monkeypatch.setattr(p.driver, "_req", req)
    prusa_mod = prusa_plugin.plugins["spooler.printer.prusa.prusalink"].module
    monkeypatch.setattr(prusa_mod.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        await p.connect()
    assert p.last_seen is not None


# ── history migration ───────────────────────────────────────────────────────

def test_legacy_history_is_imported_and_the_file_is_left_alone():
    persistence.HISTORY_FILE.write_text(json.dumps([{"filename": "a"}, {"id": "x" * 32}]))
    before = persistence.HISTORY_FILE.read_text()

    persistence.migrate_history_ids()

    h = persistence.load_history()
    assert len(h[0]["id"]) == 32 and h[1]["id"] == "x" * 32
    assert persistence.HISTORY_FILE.read_text() == before


def test_migration_is_a_noop_when_every_entry_has_an_id():
    persistence.append_history({"id": "a" * 32})
    before = persistence.load_history()
    persistence.migrate_history_ids()
    assert persistence.load_history() == before


@pytest.fixture(autouse=True)
def _load_plugins(cc1_plugin, cc2_plugin):
    return cc1_plugin, cc2_plugin
