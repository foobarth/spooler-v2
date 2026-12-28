"""Bundled CC1 driver plugin -- status phases, command rejections, reason hint."""

import asyncio
import json

import pytest

from printers import make_printer

CC1_PLUGIN_ID = "spooler.printer.elegoo.cc1"


def plugin_module(host):
    return host.plugins[CC1_PLUGIN_ID].module


def driver_module(printer):
    return printer._test_cc1_module


@pytest.fixture
def printer(cc1_plugin):
    p = make_printer("cc1", "pid1", "10.0.0.5", "Test CC1")
    p.connected = True
    p._test_cc1_module = plugin_module(cc1_plugin)
    return p


def _status(p, current, print_status=0, **extra):
    p.status = {"CurrentStatus": current, "PrintInfo": {"Status": print_status, **extra}}
    p.driver._update_phase(p.status)


@pytest.mark.parametrize("current,print_status,expected_state,expected_phase", [
    ([0], 0, "idle", None),
    ([4], 0, "preparing", "Self-check"),
    ([5], 0, "preparing", "Leveling"),
    ([6], 0, "preparing", "Resonance test"),
    ([9], 0, "preparing", "Homing"),
    ([10], 0, "preparing", "Unloading filament"),
    ([11], 0, "preparing", "PID calibration"),
    ([2, 5], 0, "preparing", "Leveling"),   # file transfer + leveling: second entry decides
    ([2], 0, "idle", None),                 # plain file transfer is not "busy"
    ([1], 11, "preparing", "Checking printer"),
    ([1], 17, "preparing", "Resonance test"),
    ([1], 13, "printing", None),
])
def test_cc1_state_and_phase(printer, current, print_status, expected_state, expected_phase):
    _status(printer, current, print_status)
    d = printer.to_dict()
    assert d["state"] == expected_state
    assert d["phase"] == expected_phase


def test_reason_hint_none_when_not_in_error(printer):
    _status(printer, [0], 8)
    assert printer.driver.reason_hint(printer.status) is None


def test_reason_hint_for_status_14_points_to_the_screen(printer):
    _status(printer, [0], 14)
    hint = printer.driver.reason_hint(printer.status)
    assert hint["category"] == "unknown" and "screen" in hint["message"]
    assert hint["raw"]["Status"] == 14


def test_reason_hint_keeps_nonzero_error_number_raw(printer):
    _status(printer, [0], 8, ErrorNumber=3)
    hint = printer.driver.reason_hint(printer.status)
    assert hint["code"] == 3 and hint["category"] == "unknown" and hint["message"] == ""


class _Broadcasts:
    def __init__(self):
        self.sent = []

    async def __call__(self, msg):
        self.sent.append(msg)


@pytest.mark.asyncio
async def test_rejected_start_command_is_reported_to_browsers(printer, monkeypatch):
    import state
    b = _Broadcasts()
    monkeypatch.setattr(state, "broadcast_to_browsers", b)
    raw = json.dumps({"Data": {"Cmd": 128, "Data": {"Ack": 2}}})
    await printer.driver.handle_message(raw)
    errors = [m for m in b.sent if m.get("type") == "error"]
    assert errors and "Start print" in errors[0]["message"] and "wasn't found" in errors[0]["message"]


@pytest.mark.asyncio
async def test_accepted_command_stays_silent(printer, monkeypatch):
    import state
    b = _Broadcasts()
    monkeypatch.setattr(state, "broadcast_to_browsers", b)
    await printer.driver.handle_message(json.dumps({"Data": {"Cmd": 129, "Data": {"Ack": 0}}}))
    assert not [m for m in b.sent if m.get("type") == "error"]


def test_cc1_error_catalog_matches_screen_codes(cc1_plugin, cc2_plugin):
    cc1 = plugin_module(cc1_plugin)._CC1_ERROR_CODES
    cc2 = cc2_plugin.plugins["spooler.printer.elegoo.cc2"].module._CC2_ERROR_CODES
    # Confirmed 2026-10-21 by reading every ErrorCode:N string in the
    # official CC1 firmware source -- this is the complete set.
    assert set(cc1) == {101, 102, 103, 104, 302, 303, 304, 401, 402, 502, 701, 702, 703}
    assert cc1[502]["category"] == "leveling"
    # 402 is CC1-only (CC1 splits the accelerometer per axis; CC2 has one 401).
    # 502 used to be the example of a "not-a-CC2 code", but the .13 screen shows
    # CC2 carries 502 too, so it's a CC2 code now -- 402 is the clean CC1-only one.
    assert 402 not in cc2
    assert 704 not in cc1


def _start_acks(printer, monkeypatch, acks):
    """Make send_cmd answer each start command with the next Ack in `acks`
    (None: no answer), the way the printer's reply would arrive."""
    cc1 = driver_module(printer)
    monkeypatch.setattr(cc1, "START_RETRY_DELAY", 0)
    monkeypatch.setattr(cc1, "START_ACK_TIMEOUT", 0.05)
    sent = []
    queue = list(acks)

    async def fake_send(cmd, data):
        sent.append((cmd, data))
        ack = queue.pop(0) if queue else 0
        if cmd == 128 and ack is not None:
            asyncio.get_running_loop().call_soon(
                lambda: asyncio.ensure_future(printer.driver.handle_message(
                    json.dumps({"Data": {"Cmd": 128, "Data": {"Ack": ack}}}))))
        return True
    monkeypatch.setattr(printer.driver, "send_cmd", fake_send)
    return sent


@pytest.mark.asyncio
async def test_start_right_after_upload_retries_until_the_file_is_there(printer, monkeypatch):
    # Seen on a real CC1: start sent the moment the upload finished got Ack 2
    # ("file not found"), though the file was listed on the printer a moment later.
    import state
    b = _Broadcasts()
    monkeypatch.setattr(state, "broadcast_to_browsers", b)
    sent = _start_acks(printer, monkeypatch, [2, 2, 0])
    assert await printer.start_print_file("a.gcode", print_opts={"leveling": True}) is True
    assert [c for c, _ in sent] == [128, 128, 128]
    assert not [m for m in b.sent if m.get("type") == "error"]


@pytest.mark.asyncio
async def test_start_that_stays_rejected_returns_false_and_reports_once(printer, monkeypatch):
    import state
    cc1 = driver_module(printer)
    b = _Broadcasts()
    monkeypatch.setattr(state, "broadcast_to_browsers", b)
    sent = _start_acks(printer, monkeypatch, [2] * 20)
    assert await printer.start_print_file("a.gcode") is False
    assert len(sent) == cc1.START_RETRIES + 1
    errors = [m for m in b.sent if m.get("type") == "error"]
    assert len(errors) == 1 and "wasn't found" in errors[0]["message"]


@pytest.mark.asyncio
async def test_other_rejections_are_not_retried(printer, monkeypatch):
    import state
    monkeypatch.setattr(state, "broadcast_to_browsers", _Broadcasts())
    sent = _start_acks(printer, monkeypatch, [1])
    assert await printer.start_print_file("a.gcode") is False
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_start_without_an_answer_counts_as_sent(printer, monkeypatch):
    import state
    monkeypatch.setattr(state, "broadcast_to_browsers", _Broadcasts())
    sent = _start_acks(printer, monkeypatch, [None])
    assert await printer.start_print_file("a.gcode") is True
    assert len(sent) == 1


# ── liveness: a powered-off CC1 leaves the WebSocket open ───────────────────
# A power cut sends no FIN, WebSocket pings are off (the CC1 firmware ignores
# them), so only the kernel's TCP retransmission gave up: measured at about
# 16 minutes of a stale "connected" on a real CC1.

class _FakeWs:
    def __init__(self):
        self.sent = []
        self.closed = False

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    async def close(self):
        self.closed = True


def _fast_liveness(monkeypatch, printer):
    import printers.base as base_mod
    cc1_mod = driver_module(printer)
    monkeypatch.setattr(cc1_mod, "POLL_INTERVAL_S", 0.01)
    monkeypatch.setattr(cc1_mod, "STATUS_EVERY_S", 0.03)
    printer.silence_timeout_s = 0.05
    printer.driver.silence_timeout_s = 0.05
    printer.driver.ws = _FakeWs()
    broadcasts = []

    async def fake_broadcast():
        broadcasts.append(printer.connected)

    monkeypatch.setattr(printer, "_broadcast_state", fake_broadcast)
    # Freeze wall-clock time so a slow CI runner cannot make a kept-alive
    # watchdog look silent just because the test loop was preempted.
    clock = [1000.0]
    monkeypatch.setattr(base_mod.time, "time", lambda: clock[0])
    return broadcasts, clock


async def _run_watchdog(printer, seconds, keep_talking=False, clock=None):
    import time
    session = asyncio.create_task(asyncio.sleep(3600))
    watchdog = asyncio.create_task(printer._silence_watchdog(session))
    end = time.monotonic() + seconds
    while time.monotonic() < end and not watchdog.done():
        if keep_talking:
            if clock is not None:
                clock[0] += 0.01
                printer.last_seen = clock[0]
            else:
                printer.last_seen = time.time()
        await asyncio.sleep(0.01)
    watchdog.cancel()
    if not session.done():
        session.cancel()
    await asyncio.gather(watchdog, session, return_exceptions=True)


async def _run_status_poller(printer, seconds):
    import time
    task = asyncio.create_task(printer.driver._status_poller())
    end = time.monotonic() + seconds
    while time.monotonic() < end and not task.done():
        await asyncio.sleep(0.01)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def test_a_failed_connect_records_why_offline_and_a_good_one_clears_it(printer, monkeypatch):
    cc1_mod = driver_module(printer)

    async def no_broadcast():
        pass

    async def refuse(url, **kw):
        raise ConnectionRefusedError("refused")

    printer.connected = False
    monkeypatch.setattr(cc1_mod, "ws_connect", refuse)
    monkeypatch.setattr(printer, "_broadcast_state", no_broadcast)
    await printer.connect()

    d = printer.to_dict()
    assert d["offline_reason"] == "refused" and d["offline_since"] is not None

    class _Ws(_FakeWs):
        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.sleep(3600)      # stay connected until the task is cancelled

    async def ok(url, **kw):
        return _Ws()

    monkeypatch.setattr(cc1_mod, "ws_connect", ok)
    monkeypatch.setattr(printer, "_sync_spoolman_locations", lambda: None)
    connecting = asyncio.create_task(printer.connect())
    for _ in range(50):
        if printer.connected:
            break
        await asyncio.sleep(0.01)

    assert printer.connected
    assert printer.to_dict()["offline_reason"] is None
    assert printer.to_dict()["offline_since"] is None
    connecting.cancel()
    try:
        await connecting
    except asyncio.CancelledError:
        pass


async def test_a_cc1_that_drops_mid_stream_records_the_outage(printer, monkeypatch):
    cc1_mod = driver_module(printer)

    class _Ws(_FakeWs):
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise ConnectionResetError("reset by peer")

    async def ok(url, **kw):
        return _Ws()

    async def no_broadcast():
        pass

    monkeypatch.setattr(cc1_mod, "ws_connect", ok)
    monkeypatch.setattr(printer, "_broadcast_state", no_broadcast)
    monkeypatch.setattr(printer, "_sync_spoolman_locations", lambda: None)
    printer.connected = False
    await printer.connect()

    d = printer.to_dict()
    assert d["offline_reason"] == "error" and d["offline_since"] is not None


async def test_a_silent_cc1_keeps_its_reason_when_the_socket_finally_closes(printer, monkeypatch):
    """The liveness watchdog marks "silent" and closes the socket; the connect
    loop's own close must not overwrite that with a generic error."""
    cc1_mod = driver_module(printer)

    class _Ws(_FakeWs):
        def __aiter__(self):
            return self

        async def __anext__(self):
            printer._mark_offline("silent")
            raise StopAsyncIteration

    async def ok(url, **kw):
        return _Ws()

    async def no_broadcast():
        pass

    monkeypatch.setattr(cc1_mod, "ws_connect", ok)
    monkeypatch.setattr(printer, "_broadcast_state", no_broadcast)
    monkeypatch.setattr(printer, "_sync_spoolman_locations", lambda: None)
    printer.connected = False
    await printer.connect()

    assert printer.to_dict()["offline_reason"] == "silent"


async def test_a_silent_cc1_is_marked_disconnected_and_its_socket_closed(printer, monkeypatch):
    broadcasts, clock = _fast_liveness(monkeypatch, printer)
    ws = printer.driver.ws
    printer.last_seen = clock[0] - 1

    await _run_watchdog(printer, 0.2)

    assert printer.connected is False
    assert broadcasts == [False]
    assert printer.to_dict()["offline_reason"] == "silent"
    assert ws.closed, "the dead socket must be closed so the reconnect loop takes over"


async def test_a_cc1_that_keeps_answering_stays_connected(printer, monkeypatch):
    broadcasts, clock = _fast_liveness(monkeypatch, printer)
    printer.last_seen = clock[0]
    printer.connected = True

    await _run_watchdog(printer, 0.2, keep_talking=True, clock=clock)

    assert printer.connected is True
    assert broadcasts == []
    assert not printer.driver.ws.closed

    # The driver's status poll still asks at STATUS_EVERY_S, not every tick.
    await _run_status_poller(printer, 0.15)
    asked = [m for m in printer.driver.ws.sent if m["Data"]["Cmd"] == 0]
    assert 2 <= len(asked) < 15


async def test_connecting_counts_as_hearing_from_the_cc1(printer, monkeypatch):
    """last_seen from before a power cut must not make a fresh connection look
    silent and drop it at once."""
    cc1_mod = driver_module(printer)
    old = 1000.0
    printer.last_seen = old
    printer.connected = False

    class _Ws(_FakeWs):
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    async def fake_connect(url, **kw):
        return _Ws()

    async def no_broadcast():
        pass

    monkeypatch.setattr(cc1_mod, "ws_connect", fake_connect)
    monkeypatch.setattr(printer, "_broadcast_state", no_broadcast)
    monkeypatch.setattr(printer, "_sync_spoolman_locations", lambda: None)
    await printer.connect()

    assert printer.last_seen is not None and printer.last_seen > old


# ── missing vs zero readings at the driver layer (#190) ─────────────────────

def test_cc1_empty_status_is_null_canonically(printer):
    printer.status = {}
    d = printer.to_dict()
    assert d["nozzle_temp"] is None and d["nozzle_target"] is None
    assert d["bed_temp"] is None and d["bed_target"] is None
    assert d["chamber_temp"] is None and d["fan_part"] is None
    assert d["layer"] is None and d["total_layer"] is None
    assert d["time_remaining"] is None and d["speed_factor"] is None
    assert d["progress"] == 0


def test_cc1_reported_zero_stays_zero(printer):
    printer.status = {
        "TempOfNozzle": 0, "TempTargetNozzle": 0,
        "TempOfHotbed": 0, "TempTargetHotbed": 0, "TempOfBox": 0, "TempTargetBox": 0,
        "FanSpeed": {"part": 0, "aux": 0, "chamber": 0},
        "PrintInfo": {"Status": 0, "CurrentLayer": 0, "TotalLayer": 0,
                      "RemainTime": 0, "PrintTime": 0, "TotalExtrusion": 0,
                      "PrintSpeedPct": 0},
    }
    d = printer.to_dict()
    assert (d["nozzle_temp"], d["nozzle_target"], d["bed_temp"], d["bed_target"],
            d["chamber_temp"], d["chamber_target"]) == (0, 0, 0, 0, 0, 0)
    assert (d["fan_part"], d["fan_aux"], d["fan_chamber"]) == (0, 0, 0)
    assert (d["layer"], d["total_layer"], d["time_remaining"], d["speed_factor"]) == (0, 0, 0, 0)
    assert (d["filament_mm"], d["filament_g"]) == (0, 0)
