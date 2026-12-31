"""The driver contract, driven through the real core lifecycle.

A small fake driver exercises connect/update/reconnect/watchdog/state machine/
accounting/broadcasts/storage/callbacks.  No protocol is involved: this is the
boundary future plugin drivers will use.
"""

import asyncio
import copy
import time

import pytest

import persistence
import printers.base as base_mod
import state
from printers.base import PrinterConnection
from printers.contract import PrinterDriver, empty_snapshot


class FakeDriver(PrinterDriver):
    type = "fake"
    capabilities = frozenset({"temp_nozzle", "temp_bed", "fan_part", "layer", "light",
                              "upload", "set_temp_nozzle"})
    limits = {"nozzle": {"max": 300, "assumed": True}}
    controls_verified = True
    tray_slots = 2
    silence_timeout_s = None
    access_code_label = "Code"
    access_code_required = True
    model_hints = ("fake",)

    def __init__(self, config, host):
        super().__init__(config, host)
        self.connect_calls = 0
        self.close_calls = 0
        self.connect_errors: list[BaseException | None] = []
        self.drop_after_connect = False
        self.disconnect_reason: str | None = None
        self.snapshot = empty_snapshot()
        self.snapshot["state"] = "idle"
        self.commands: list[tuple[str, object]] = []
        self._stop: asyncio.Event | None = None
        self.ready = asyncio.Event()
        self.on_connect = None

    async def connect(self, host=None):
        if host is not None:
            self.host = host
        index = self.connect_calls
        self.connect_calls += 1
        err = self.connect_errors.pop(0) if self.connect_errors else None
        if err is not None:
            raise err
        self.ready.clear()
        self.host.connected()
        if self.disconnect_reason:
            self.host.disconnect_reason(self.disconnect_reason)
        await self.host.update(copy.deepcopy(self.snapshot))
        self.ready.set()
        if self.on_connect is not None:
            await self.on_connect()
        if self.drop_after_connect:
            return
        self._stop = asyncio.Event()
        await self._stop.wait()

    async def close(self):
        self.close_calls += 1
        if self._stop is not None:
            self._stop.set()

    async def pause(self):
        self.commands.append(("pause", None))
        return True

    async def resume(self):
        self.commands.append(("resume", None))
        return True

    async def stop(self):
        self.commands.append(("stop", None))
        return True

    async def set_light(self, on):
        self.commands.append(("light", on))
        return True

    async def start_file(self, filename, opts=None):
        self.commands.append(("start_file", (filename, opts)))
        return True

    async def delete_files(self, names):
        self.commands.append(("delete_files", list(names)))
        return True


class FakeConnection(PrinterConnection):
    driver_cls = FakeDriver
    RETRY_DELAY_S = 0.01
    RETRY_MAX_S = 0.05


def make_printer(pid="fake1", **driver_attrs) -> FakeConnection:
    p = FakeConnection(pid, "192.0.2.10", "Fake", printer_type="fake")
    for key, value in driver_attrs.items():
        setattr(p.driver, key, value)
    return p


async def settle():
    loop = asyncio.get_running_loop()
    for _ in range(5):
        tasks = [t for t in state._dispatched
                 if not t.done() and t.get_loop() is loop]
        if not tasks:
            return
        await asyncio.gather(*tasks, return_exceptions=True)


async def until(check, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not check():
        if loop.time() > end:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


@pytest.fixture
def broadcasts(monkeypatch):
    sent = []

    async def capture(msg):
        sent.append(msg)

    monkeypatch.setattr(state, "broadcast_to_browsers", capture)
    return sent


@pytest.mark.asyncio
async def test_metadata_and_operations_flow_through_the_driver_contract(broadcasts):
    p = make_printer()
    assert p.capabilities == FakeDriver.capabilities
    assert p.limits == FakeDriver.limits
    assert p.controls_verified is True
    assert p.tray_slots == 2
    assert p.supports_upload is True and p.supports_light is True
    # Base semantic operations call the driver.
    await p.pause()
    await p.resume()
    await p.stop_print()
    await p.set_light(True)
    assert await p.start_print_file("box.gcode", {"leveling": True}) is True
    await p.delete_files(["a.gcode", "b.gcode"])
    assert ("pause", None) in p.driver.commands
    assert ("resume", None) in p.driver.commands
    assert ("stop", None) in p.driver.commands
    assert ("light", True) in p.driver.commands
    assert ("start_file", ("box.gcode", {"leveling": True})) in p.driver.commands
    assert ("delete_files", ["a.gcode", "b.gcode"]) in p.driver.commands
    d = p.to_dict()
    assert d["capabilities"] == sorted(FakeDriver.capabilities)
    assert d["limits"] == FakeDriver.limits
    assert d["tray_slots"] == 2
    assert d["control_available"] is True


@pytest.mark.asyncio
async def test_connect_update_canonical_snapshot_and_broadcast(broadcasts):
    p = make_printer()
    task = asyncio.create_task(p.start())
    try:
        await until(lambda: p.connected and p.driver.ready.is_set())
        snap = empty_snapshot()
        snap.update({
            "state": "printing",
            "phase": "Layer 10",
            "speed_factor": 130,
            "attrs": {"FirmwareVersion": "1.2.3"},
            "firmware_version": "1.2.3",
            "camera_url": "http://192.0.2.10/cam",
            "camera_connected": True,
            "levelling": False,
            "raw_status": None,
        })
        snap["print"].update({
            "filename": "box.gcode", "progress": 42, "layer": 10, "total_layer": 40,
            "time_elapsed_s": 120, "time_remaining_s": 300, "time_total_s": 420,
            "filament_mm": 0,
        })
        snap["temps"].update({
            "nozzle": 210, "nozzle_target": 215, "bed": 60, "bed_target": 65,
            "chamber": 30, "chamber_target": 35,
        })
        snap["fans"].update({"part": 80, "aux": 0, "chamber": 50})
        before = time.time()
        await p.host.update(snap)
        assert p.last_seen is not None and p.last_seen >= before
        d = p.to_dict()
        assert d["state"] == "printing"
        assert d["phase"] == "Layer 10"
        assert d["filename"] == "box.gcode" and d["progress"] == 42
        assert (d["layer"], d["total_layer"]) == (10, 40)
        assert (d["time_elapsed"], d["time_remaining"], d["time_total"]) == (120, 300, 420)
        assert (d["filament_mm"], d["filament_g"]) == (0, 0)
        assert (d["nozzle_temp"], d["nozzle_target"]) == (210, 215)
        assert (d["bed_temp"], d["bed_target"]) == (60, 65)
        # The fake driver does not declare temp_chamber: canonical null.
        assert (d["chamber_temp"], d["chamber_target"]) == (None, None)
        assert (d["fan_part"], d["fan_aux"], d["fan_chamber"]) == (80, None, None)
        assert d["speed_factor"] == 130
        assert d["firmware_version"] == "1.2.3"
        assert d["camera_url"] == "http://192.0.2.10/cam" and d["camera_connected"] is True
        updates = [m for m in broadcasts if m.get("type") == "printer_update"]
        assert updates and updates[-1]["printer"]["state"] == "printing"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_connect_reconnect_with_backoff(broadcasts):
    p = make_printer()
    p.driver.connect_errors = [ConnectionRefusedError("no"), TimeoutError("slow"), None]
    attempts = []

    def retry(attempt):
        attempts.append(attempt)
        return 0.005

    p._retry_delay = retry
    task = asyncio.create_task(p.start())
    try:
        await until(lambda: p.connected and p.driver.ready.is_set())
        assert p.driver.connect_calls == 3
        assert attempts[:2] == [0, 1]
        assert p.offline_reason is None and p.offline_since is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_clean_drop_and_exception_offline_reasons(broadcasts):
    clean = make_printer("clean")
    clean.driver.drop_after_connect = True
    await clean.connect()
    assert clean.connected is False
    assert clean.offline_reason == "error" and clean.offline_since is not None

    refused = make_printer("refused")
    refused.driver.connect_errors = [ConnectionRefusedError("no")]
    await refused.connect()
    assert refused.connected is False
    assert refused.offline_reason == "refused" and refused.offline_since is not None

    timed = make_printer("timed")
    timed.driver.connect_errors = [TimeoutError("slow")]
    await timed.connect()
    assert timed.offline_reason == "timeout"

    auth = make_printer("auth")
    auth.driver.disconnect_reason = "auth"
    auth.driver.drop_after_connect = True
    await auth.connect()
    assert auth.offline_reason == "auth"


@pytest.mark.asyncio
async def test_a_new_driver_session_rechecks_the_active_tray(broadcasts):
    p = make_printer()
    p.driver.drop_after_connect = True
    p._prev_active_tray_id = 0
    changes = []
    p._on_tray_change = lambda spool, from_idle=False: changes.append((spool, from_idle))
    await p._connect_driver_once()
    assert p._prev_active_tray_id == -2
    snap = empty_snapshot()
    snap["state"] = "idle"
    snap["canvas"] = {"active_tray": 0, "trays": [{"id": 0, "status": 1, "material": "PLA"}]}
    await p.host.update(snap)
    assert changes == [(None, True)]


@pytest.mark.asyncio
async def test_silence_watchdog_marks_silent_then_reconnects(broadcasts, monkeypatch):
    # Freeze wall-clock time: the first snapshot awaits a thread read that can
    # outlast the 50 ms watchdog timeout on a loaded CI runner, and preempting
    # the test for 50 ms must not look like printer silence. Only an explicitly
    # stale last_seen should trip the watchdog.
    now = [time.time()]
    monkeypatch.setattr(base_mod.time, "time", lambda: now[0])
    real_load_active = base_mod.load_active

    def slow_load_active(printer_id):
        time.sleep(0.1)  # longer than the watchdog timeout; not printer silence
        return real_load_active(printer_id)

    monkeypatch.setattr(base_mod, "load_active", slow_load_active)
    p = make_printer()
    p.driver.silence_timeout_s = 0.05
    task = asyncio.create_task(p.start())
    try:
        await until(lambda: p.connected and p.driver.ready.is_set() and p.driver.connect_calls == 1)
        p.last_seen = now[0] - 10
        await until(lambda: not p.connected and p.offline_reason == "silent")
        assert p.driver.close_calls >= 1
        await until(lambda: p.connected and p.driver.ready.is_set() and p.driver.connect_calls >= 2)
        assert p.offline_reason is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_clean_drop_retries_after_backoff(broadcasts):
    p = make_printer()
    p.driver.drop_after_connect = True
    p._retry_delay = lambda attempt: 0.005
    task = asyncio.create_task(p.start())
    try:
        await until(lambda: p.driver.connect_calls >= 2)
        assert not p.connected
        assert p.offline_reason == "error"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_start_pause_resume_end_accounting_and_history(broadcasts):
    events = []
    state.subscribe("print_started", lambda p: events.append(("started", p)))
    state.subscribe("print_ended", lambda p: events.append(("ended", p)))
    p = make_printer()

    def snap(state_name, **fields):
        s = copy.deepcopy(p.driver.snapshot)
        s["state"] = state_name
        s["phase"] = None
        s["reason"] = None
        s["print"].update({
            "filename": "box.gcode", "progress": 0, "layer": 0, "total_layer": 10,
            "time_elapsed_s": 0, "time_remaining_s": 600, "time_total_s": 600,
            "filament_mm": 0,
        })
        s["print"].update(fields.pop("print", {}))
        for block in ("temps", "fans"):
            if block in fields:
                s[block].update(fields.pop(block))
        s.update(fields)
        return s

    task = asyncio.create_task(p.start())
    try:
        await until(lambda: p.connected and p.driver.ready.is_set())
        await p.host.update(snap("printing", print={"layer": 1, "filament_mm": 0}))
        await settle()
        assert p._acct is not None
        assert any(e[0] == "started" for e in events)

        await p.host.update(snap("paused", reason={
            "code": "runout", "category": "filament_runout",
            "message": "Filament runout", "action": "", "raw": {"sensor": 1},
        }, print={"layer": 2, "filament_mm": 100}))
        await settle()
        assert p.state_reason is not None
        assert p.state_reason["kind"] == "pause"
        assert p.state_reason["initiated_by"] == "printer"
        assert p.state_reason["category"] == "filament_runout"
        assert p._current_print_pauses and p._current_print_pauses[-1]["until"] is None

        await p.host.update(snap("printing", print={"layer": 3, "filament_mm": 200}))
        assert p.state_reason is None
        assert p._current_print_pauses[-1]["until"] is not None

        await p.host.update(snap("complete", print={
            "layer": 10, "filament_mm": 1000, "time_elapsed_s": 600, "progress": 100,
        }))
        await settle()
        assert p._acct is None
        ended = [e for e in events if e[0] == "ended"]
        assert ended and ended[-1][1]["data"]["end_state"] == "complete"
        history = persistence.load_history()
        assert len(history) == 1
        entry = history[0]
        assert entry["filename"] == "box.gcode"
        assert entry["end_state"] == "complete" and entry["completed"] is True
        assert entry["filament_mm"] == 1000
        assert len(entry["pauses"]) == 1 and entry["pauses"][0]["until"] is not None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_failure_and_cancel_states_close_the_print(broadcasts):
    events = []
    state.subscribe("print_ended", lambda p: events.append(p))
    p = make_printer()
    task = asyncio.create_task(p.start())
    try:
        await until(lambda: p.connected and p.driver.ready.is_set())
        printing = copy.deepcopy(p.driver.snapshot)
        printing["state"] = "printing"
        printing["print"].update({"filename": "a.gcode", "filament_mm": 0})
        await p.host.update(printing)
        failed = copy.deepcopy(printing)
        failed["state"] = "error"
        failed["reason"] = {"code": "704", "category": "leveling",
                            "message": "Leveling failed", "action": "", "raw": {}}
        await p.host.update(failed)
        await settle()
        assert p._acct is None
        assert events and events[-1]["data"]["end_state"] == "error"
        assert events[-1]["data"]["error"] == "Leveling failed"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_aclose_cancels_session_and_closes_driver_but_keeps_config(broadcasts):
    p = make_printer()
    p._task = asyncio.create_task(p.start())
    await until(lambda: p.connected and p.driver.ready.is_set())
    await p.aclose()
    assert p.connected is False
    assert p.driver.close_calls >= 1
    assert p._task is None
    assert (p.id, p.ip, p.name, p.printer_type) == ("fake1", "192.0.2.10", "Fake", "fake")


@pytest.mark.asyncio
async def test_host_callbacks_and_storage(tmp_path, monkeypatch, broadcasts):
    records = []
    dumps = []
    monkeypatch.setattr(base_mod.forensics, "record_wire",
                        lambda *a, **k: records.append((a, k)))
    monkeypatch.setattr(base_mod, "dump_raw_message",
                        lambda *a, **k: dumps.append(a + tuple(k.values())))
    p = make_printer()
    p.host.mark_seen()
    assert p.last_seen is not None
    await p.host.file_list([{"name": "a.gcode"}])
    await p.host.file_list([], error="nope")
    await p.host.file_info({"filename": "a.gcode", "layers": 12})
    await p.host.message("oops", error=True)
    await p.host.message("hi")
    assert broadcasts[-5] == {"type": "file_list", "printer_id": "fake1",
                              "files": [{"name": "a.gcode"}]}
    assert broadcasts[-4]["error"] == "nope"
    assert broadcasts[-3]["printer_id"] == "fake1"
    assert broadcasts[-3]["layers"] == 12
    assert broadcasts[-2] == {"type": "error", "printer_id": "fake1", "message": "oops"}
    assert broadcasts[-1]["type"] == "info"

    p.host.capture_raw("fake_ws", "frame", direction="rx", decoded={"a": 1})
    p.host.capture_raw("fake_ws", "out", direction="tx", decoded={"b": 2})
    assert dumps == [("fake1", "fake_ws", "frame", "rx"),
                     ("fake1", "fake_ws", "out", "tx")]
    assert len(records) == 2

    p.host.storage.set("serial", {"sn": "ABC"})
    assert p.host.storage.get("serial") == {"sn": "ABC"}
    q = make_printer()
    assert q.host.storage.get("serial") == {"sn": "ABC"}
    assert q.host.storage.delete("serial") is True
    assert q.host.storage.get("serial") is None
    assert q.host.storage.delete("serial") is False
    with pytest.raises(ValueError):
        q.host.storage.set("", 1)


def test_http_polling_drivers_keep_the_fixed_five_second_retry_delay(
        prusa_plugin, moonraker_plugin):
    from printers import registry
    for kind, name in (("prusa", "Prusa"), ("moonraker", "Moonraker")):
        p = registry.make_printer(kind, "p1", "192.0.2.10", name)
        assert [p._retry_delay(i) for i in range(5)] == [5.0] * 5
