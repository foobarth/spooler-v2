"""power/ — auto power-off after a print, once the nozzle has cooled.

The clock is a plain counter: every wait in the channel reads power._now(),
so these tests move time instead of sleeping.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import buttons
import config
import features
import power
import state


PID = "p1"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    power.reset()
    monkeypatch.setattr(features, "is_enabled", lambda key: True)
    monkeypatch.setattr(power, "_now", lambda: _clock[0])
    monkeypatch.setattr(power, "_wall_now", lambda: _wall[0])
    _clock[0] = 1000.0
    _wall[0] = _utc(2026, 1, 15, 12, 0)
    _broadcasts.clear()
    _events.clear()

    async def broadcast(msg):
        _broadcasts.append(msg)

    monkeypatch.setattr(state, "broadcast_to_browsers", broadcast)
    # The bus is not wired in most tests: record what the channel publishes.
    for event in ("auto_power_off",):
        state.subscribe(event, lambda payload, event=event: _events.append((event, payload)))
    yield
    power.reset()


_clock = [1000.0]
_wall = [0.0]
_broadcasts: list = []
_events: list = []


def _button(**kw):
    fields = dict(label="Plug", url=None, kind="power", placement=PID,
                  vendor="home_assistant", base_url="http://ha.example.com:8123",
                  target="switch.plug", token="tok", auto_off=True,
                  auto_off_delay_min=5)
    fields.update(kw)
    return buttons.add_button(**fields)


def _printer(**kw):
    facts = {"connected": True, "state": "idle", "nozzle_temp": 22}
    facts.update(kw)
    return {"printer_id": PID, "event": "status_update", "printer": facts, "data": {}}


async def _end(event="print_complete", data=None):
    await power._on_print_end({"printer_id": PID, "event": event,
                               "printer": _printer()["printer"], "data": data or {}})


async def _status(**kw):
    await power._on_status(_printer(**kw))


def _advance(seconds):
    _clock[0] += seconds


# ── Arming ───────────────────────────────────────────────────────────────────

async def test_a_finished_print_arms_auto_off():
    b = _button()
    await _end()
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED
    assert _broadcasts[-1] == {"type": "button_state", "button_id": b["id"],
                               "auto_off_state": "armed"}


async def test_a_cancel_spooler_sent_does_not_arm():
    _button()
    await _end("print_cancelled", {"initiated_by": "spooler"})
    assert power.pending() == {}


async def test_a_cancel_from_the_printer_arms():
    b = _button()
    await _end("print_cancelled", {"initiated_by": "printer"})
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED


async def test_a_print_error_arms():
    b = _button()
    await _end("print_error", {"reason": {"message": "clog"}})
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED


async def test_nothing_arms_when_the_feature_is_off(monkeypatch):
    monkeypatch.setattr(features, "is_enabled", lambda key: False)
    _button()
    await _end()
    assert power.pending() == {}


async def test_a_custom_vendor_cannot_switch_auto_off_on():
    """Only a built-in vendor has a deterministic turn_off to call."""
    with pytest.raises(ValueError, match="built-in vendor"):
        buttons.add_button("Hook", "http://example.com/x", kind="power", placement=PID,
                           auto_off=True)
    await _end()
    assert power.pending() == {}


async def test_a_button_without_auto_off_never_arms():
    _button(auto_off=False)
    await _end()
    assert power.pending() == {}


async def test_a_second_end_event_does_not_reset_the_machine():
    b = _button()
    await _end()
    _advance(100)
    await _end("print_error")
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED


async def test_skip_after_this_print_prevents_arming_once():
    b = _button()
    power.skip_for_print(PID, b["id"])
    await _end()
    assert power.pending() == {}
    await _end()
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED


async def test_a_spooler_cancelled_print_consumes_its_skip():
    b = _button()
    power.skip_for_print(PID, b["id"])
    await power._on_print_end({"printer_id": PID, "event": "print_cancelled",
                                "data": {"initiated_by": "spooler"}})
    assert not power.has_skip(PID, b["id"])
    await _end()
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED


@pytest.mark.parametrize("clear", ["print_end", "button_changed"])
async def test_browsers_hear_when_a_skip_is_used_up(monkeypatch, clear):
    sent = []

    async def broadcast(msg):
        sent.append(msg)
    monkeypatch.setattr(state, "broadcast_to_browsers", broadcast)
    b = _button()
    power.skip_for_print(PID, b["id"])
    if clear == "print_end":
        await _end()
    else:
        await power._on_buttons_changed({"data": {"button_id": b["id"]}})
    assert {"type": "button_state", "button_id": b["id"], "auto_off_skipped": False} in sent


async def test_changing_another_button_leaves_this_printers_auto_off_pending():
    b = _button()
    other = buttons.add_button("Other", "http://127.0.0.1:1/hook", kind="power",
                               vendor="home_assistant", base_url="http://127.0.0.1:1",
                               target="switch.other", placement="p2", auto_off=True,
                               auto_off_delay_min=5)
    await _end()
    assert (PID, b["id"]) in power.pending()
    await power._on_buttons_changed({"data": {"button_id": other["id"]}})
    assert (PID, b["id"]) in power.pending()


async def test_a_corrupt_skip_file_is_logged_and_ignored(caplog):
    power.SKIPS_FILE.parent.mkdir(parents=True, exist_ok=True)
    power.SKIPS_FILE.write_text("{not json")
    with caplog.at_level("WARNING"):
        b = _button()
        await _end()
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED
    assert any("auto-off skips" in r.getMessage() for r in caplog.records)


async def test_skip_after_this_print_survives_a_power_reset():
    b = _button()
    power.skip_for_print(PID, b["id"])
    power.reset()                     # a Spooler restart: reload from disk
    await _end()
    assert power.pending() == {}


# ── Cooling, the delay, and the switch-off ───────────────────────────────────

async def test_a_cool_nozzle_starts_the_delay_after_the_settle(monkeypatch):
    b = _button()
    await _end()
    await _status(nozzle_temp=40)
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED    # settling
    _advance(power.SETTLE_S - 1)
    await _status(nozzle_temp=40)
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED
    _advance(1)
    await _status(nozzle_temp=40)
    machine = power.pending()[(PID, b["id"])]
    assert machine["state"] == power.COOLING
    assert machine["fire_at"] == _clock[0] + 5 * 60


async def test_a_hot_nozzle_never_starts_the_delay():
    b = _button()
    await _end()
    _advance(power.SETTLE_S * 3)
    await _status(nozzle_temp=120)
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED


async def test_an_unknown_nozzle_temperature_does_not_count_as_cool(monkeypatch):
    calls = []
    monkeypatch.setattr(power.vendors, "turn_off",
                        lambda *a: calls.append(1) or {"state": "off", "status": 200})
    b = _button()
    await _end()
    await _status(nozzle_temp=None)
    machine = power.pending()[(PID, b["id"])]
    assert machine["state"] == power.ARMED and machine["cool_since"] is None
    _advance(power.SETTLE_S * 4)
    await _status(nozzle_temp=None)
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED
    assert calls == []


async def test_an_unknown_nozzle_while_cooling_rearms_and_never_fires(monkeypatch):
    calls = []
    monkeypatch.setattr(power.vendors, "turn_off",
                        lambda *a: calls.append(1) or {"state": "off", "status": 200})
    b = _button()
    await _end()
    await _status(nozzle_temp=40)
    _advance(power.SETTLE_S)
    await _status(nozzle_temp=40)
    assert power.pending()[(PID, b["id"])]["state"] == power.COOLING
    await _status(nozzle_temp=None)
    machine = power.pending()[(PID, b["id"])]
    assert machine["state"] == power.ARMED
    assert machine["fire_at"] is None and machine["cool_since"] is None
    _advance(10 * 60)
    await _status(nozzle_temp=None)
    assert calls == [] and power.pending()[(PID, b["id"])]["state"] == power.ARMED


async def test_an_offline_printer_still_disarms_even_when_nozzle_temp_is_known():
    b = _button()
    await _end()
    await _status(connected=False, nozzle_temp=40)
    assert power.pending() == {}


async def test_a_reported_zero_nozzle_temperature_is_cool(monkeypatch):
    calls = []
    monkeypatch.setattr(power.vendors, "turn_off",
                        lambda *a: calls.append(1) or {"state": "off", "status": 200})
    b = _button()
    await _end()
    await _status(nozzle_temp=0)
    _advance(power.SETTLE_S)
    await _status(nozzle_temp=0)
    assert power.pending()[(PID, b["id"])]["state"] == power.COOLING
    _advance(5 * 60)
    await _status(nozzle_temp=0)
    assert calls == [1] and power.pending() == {}


async def test_the_switch_goes_off_after_the_delay(monkeypatch):
    calls = []
    monkeypatch.setattr(power.vendors, "turn_off",
                        lambda vendor, base, target, creds: calls.append((vendor, target)) or {"state": "off", "status": 200})
    b = _button()
    await _end()
    await _status(nozzle_temp=40)
    _advance(power.SETTLE_S)
    await _status(nozzle_temp=40)          # -> cooling
    _advance(5 * 60)
    await _status(nozzle_temp=40)          # -> fire
    assert calls == [("home_assistant", "switch.plug")]
    assert power.pending() == {}
    assert buttons.get_state(b["id"]) == "off"
    assert _broadcasts[-1]["state"] == "off" and _broadcasts[-1]["auto_off_state"] is None
    await _drain()
    assert [e for e, _ in _events] == ["auto_power_off"]
    assert _events[0][1]["data"]["temp"] == 40


async def test_the_switch_goes_off_exactly_once(monkeypatch):
    calls = []
    monkeypatch.setattr(power.vendors, "turn_off",
                        lambda *a: calls.append(1) or {"state": "off", "status": 200})
    _button()
    await _end()
    await _status(nozzle_temp=40)
    _advance(power.SETTLE_S)
    await _status(nozzle_temp=40)
    _advance(5 * 60)
    await _status(nozzle_temp=40)
    await _status(nozzle_temp=40)
    await _status(nozzle_temp=40)
    assert len(calls) == 1


async def test_a_reheated_nozzle_goes_back_to_armed():
    b = _button()
    await _end()
    await _status(nozzle_temp=40)
    _advance(power.SETTLE_S)
    await _status(nozzle_temp=40)
    assert power.pending()[(PID, b["id"])]["state"] == power.COOLING
    await _status(nozzle_temp=90)
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED
    assert _broadcasts[-1]["auto_off_state"] == "armed"


async def test_the_threshold_comes_from_the_nozzle_cooled_setting(monkeypatch):
    from notify.push import save_notif_settings
    save_notif_settings({"nozzle_cooled": {"enabled": True, "threshold": 35}})
    b = _button()
    await _end()
    _advance(power.SETTLE_S * 3)
    await _status(nozzle_temp=40)          # above 35: stays armed
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED


# ── Disarming ────────────────────────────────────────────────────────────────

async def test_a_new_print_disarms():
    b = _button()
    await _end()
    await _status(state="printing")
    assert power.pending() == {}
    assert _broadcasts[-1]["auto_off_state"] is None


async def test_the_post_print_busy_does_not_disarm():
    """A CC2 shows "busy" for a moment at the end of a print (retract/cool).
    That is not a new job, and disarming on it would make auto-off never fire."""
    b = _button()
    await _end()
    await _status(state="busy")
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED
    await _status(state="preparing")
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED
    await _status(state="idle", nozzle_temp=40)
    _advance(power.SETTLE_S)
    await _status(state="idle", nozzle_temp=40)
    assert power.pending()[(PID, b["id"])]["state"] == power.COOLING


async def test_a_disconnect_disarms():
    b = _button()
    await _end()
    await _status(connected=False)
    assert power.pending() == {}


async def test_a_manual_press_disarms():
    b = _button()
    await _end()
    await power._on_button_pressed({"printer_id": PID, "data": {"button_id": b["id"]}})
    assert power.pending() == {}


async def test_a_button_change_disarms():
    b = _button()
    await _end()
    await power._on_buttons_changed({"data": {"button_id": b["id"]}})
    assert power.pending() == {}


async def test_a_deleted_button_disarms():
    b = _button()
    await _end()
    buttons.remove_button(b["id"])
    await _status(nozzle_temp=40)
    assert power.pending() == {}


# ── Retries ──────────────────────────────────────────────────────────────────

async def test_a_failed_switch_off_retries_a_minute_later(monkeypatch):
    calls = []

    def flaky(*a):
        calls.append(1)
        if len(calls) == 1:
            raise power.vendors.VendorError("The switch needs credentials")
        return {"state": "off", "status": 200}

    monkeypatch.setattr(power.vendors, "turn_off", flaky)
    b = _button()
    await _end()
    await _status(nozzle_temp=40)
    _advance(power.SETTLE_S)
    await _status(nozzle_temp=40)
    _advance(5 * 60)
    await _status(nozzle_temp=40)          # first attempt fails
    machine = power.pending()[(PID, b["id"])]
    assert machine["state"] == power.COOLING and machine["attempts"] == 1
    assert machine["fire_at"] == _clock[0] + power.RETRY_S
    _advance(power.RETRY_S)
    await _status(nozzle_temp=40)          # second attempt succeeds
    assert len(calls) == 2
    assert power.pending() == {}


async def test_three_failures_give_up_and_leave_the_state_alone(monkeypatch):
    monkeypatch.setattr(power.vendors, "turn_off",
                        lambda *a: (_ for _ in ()).throw(power.vendors.VendorError("nope")))
    b = _button()
    buttons.set_state(b["id"], "on")
    await _end()
    await _status(nozzle_temp=40)
    _advance(power.SETTLE_S)
    await _status(nozzle_temp=40)          # -> cooling
    _advance(5 * 60)
    for _ in range(power.MAX_ATTEMPTS):
        await _status(nozzle_temp=40)      # attempt fails
        _advance(power.RETRY_S + 1)
    assert power.pending() == {}
    assert buttons.get_state(b["id"]) == "on"       # never claimed it worked
    assert _broadcasts[-1]["auto_off_state"] is None


# ── Wiring ───────────────────────────────────────────────────────────────────

async def test_startup_complete_reads_the_switches(monkeypatch):
    """Startup work is a subscription, not a call-out from server.py."""
    reads = []
    monkeypatch.setattr(power.vendors, "read_state",
                        lambda *a: reads.append(a) or "off")
    from notify import channels
    channels.wire()
    b = _button()
    state.publish("startup_complete")
    await _drain()
    assert reads and reads[0][0] == "home_assistant"
    assert buttons.get_state(b["id"]) == "off"


async def test_the_channel_is_wired_through_the_bus():
    from notify import channels
    channels.wire()
    b = _button()
    state.publish("print_complete", printer_id=PID, printer=_printer()["printer"], data={})
    await _drain()
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED


async def _drain():
    import asyncio
    for _ in range(5):
        await asyncio.sleep(0)


# ── The state is read from the switch, not remembered ────────────────────────

async def test_startup_reads_every_vendor_switch(monkeypatch):
    """A restart must not leave the card saying "state unknown" when the switch
    itself can be asked."""
    reads = []

    def fake_read(vendor, base_url, target, creds):
        reads.append((vendor, target))
        return "on"

    monkeypatch.setattr(power.vendors, "read_state", fake_read)
    b = _button()
    buttons.add_button("Hook", "http://example.com/x", placement=PID)   # custom: skipped
    await power.refresh_states()
    assert reads == [("home_assistant", "switch.plug")]
    assert buttons.get_state(b["id"]) == "on"
    assert {"type": "button_state", "button_id": b["id"], "state": "on"} in _broadcasts


async def test_startup_leaves_the_state_unknown_when_the_switch_is_silent(monkeypatch):
    monkeypatch.setattr(power.vendors, "read_state", lambda *a: None)
    b = _button()
    await power.refresh_states()
    assert buttons.get_state(b["id"]) is None


async def test_startup_survives_an_unreachable_switch(monkeypatch):
    def boom(*a):
        raise power.vendors.VendorError("Could not reach the switch")
    monkeypatch.setattr(power.vendors, "read_state", boom)
    b = _button()
    await power.refresh_states()          # must not raise
    assert buttons.get_state(b["id"]) is None


# ── Cancelling a pending switch-off ─────────────────────────────────────────

async def test_the_user_can_cancel_a_pending_switch_off():
    b = _button()
    await _end()
    assert power.pending() != {}
    assert await power.cancel(b["id"]) is True
    assert power.pending() == {}
    assert _broadcasts[-1] == {"type": "button_state", "button_id": b["id"],
                               "auto_off_state": None}


async def test_cancelling_when_nothing_is_pending_says_so():
    b = _button()
    assert await power.cancel(b["id"]) is False


async def test_cancelling_does_not_touch_another_buttons_pending_state():
    first = _button(label="One")
    second = _button(label="Two", placement="p2")
    await power._on_print_end({"printer_id": PID, "event": "print_complete",
                               "printer": _printer()["printer"], "data": {}})
    await power._on_print_end({"printer_id": "p2", "event": "print_complete",
                               "printer": _printer()["printer"], "data": {}})
    assert await power.cancel(first["id"]) is True
    assert (PID, first["id"]) not in power.pending()
    assert ("p2", second["id"]) in power.pending()


# ── quiet-hours mode (#400) ──────────────────────────────────────────────────

def _utc(y, m, d, h, minute=0, second=0, tz="UTC"):
    return datetime(y, m, d, h, minute, second, tzinfo=ZoneInfo(tz)).timestamp()


def _quiet(enabled=True, start="22:00", end="07:00", timezone="UTC"):
    config.set("quiet_hours.enabled", enabled)
    config.set("quiet_hours.start", start)
    config.set("quiet_hours.end", end)
    config.set("quiet_hours.timezone", timezone)


async def test_quiet_mode_does_not_arm_when_quiet_hours_are_disabled():
    _quiet(enabled=False)
    b = _button(auto_off_mode="quiet_hours")
    _wall[0] = _utc(2026, 1, 15, 23, 0)
    await _end()
    assert power.pending() == {}
    assert b["auto_off_mode"] == "quiet_hours"


async def test_quiet_mode_does_not_arm_outside_the_window():
    _quiet()
    _button(auto_off_mode="quiet_hours")
    _wall[0] = _utc(2026, 1, 15, 12, 0)
    await _end()
    assert power.pending() == {}
    assert _broadcasts == []


async def test_quiet_mode_arms_inside_the_window_and_switches_off_inside_it(monkeypatch):
    calls = []
    monkeypatch.setattr(power.vendors, "turn_off",
                        lambda *a: calls.append(1) or {"state": "off", "status": 200})
    _quiet()
    _wall[0] = _utc(2026, 1, 15, 23, 0)
    b = _button(auto_off_mode="quiet_hours", auto_off_delay_min=5)
    await _end()
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED
    await _status(nozzle_temp=40)
    _advance(power.SETTLE_S)
    _wall[0] += power.SETTLE_S
    await _status(nozzle_temp=40)
    assert power.pending()[(PID, b["id"])]["state"] == power.COOLING
    _advance(5 * 60)
    _wall[0] += 5 * 60
    await _status(nozzle_temp=40)
    assert calls == [1]
    assert power.pending() == {}
    assert buttons.get_state(b["id"]) == "off"


async def test_quiet_mode_cancels_when_the_window_ends_before_switch_off_is_due(monkeypatch):
    calls = []
    monkeypatch.setattr(power.vendors, "turn_off",
                        lambda *a: calls.append(1) or {"state": "off", "status": 200})
    _quiet()
    _wall[0] = _utc(2026, 1, 15, 6, 55)       # five minutes before 07:00
    b = _button(auto_off_mode="quiet_hours", auto_off_delay_min=5)
    await _end()
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED
    await _status(nozzle_temp=40)
    _advance(power.SETTLE_S)
    _wall[0] += power.SETTLE_S
    await _status(nozzle_temp=40)
    # The 5 min wait would run past 07:00, so it is cancelled at once and the
    # printer stays on rather than deferring to the next night.
    assert power.pending() == {}
    assert calls == []
    assert buttons.get_state(b["id"]) is None      # never claimed it switched off
    assert _broadcasts[-1] == {"type": "button_state", "button_id": b["id"],
                               "auto_off_state": None}


async def test_quiet_mode_cancels_when_quiet_hours_are_switched_off_while_cooling():
    _quiet()
    _wall[0] = _utc(2026, 1, 15, 23, 0)
    b = _button(auto_off_mode="quiet_hours")
    await _end()
    await _status(nozzle_temp=40)
    _advance(power.SETTLE_S)
    await _status(nozzle_temp=40)
    assert power.pending()[(PID, b["id"])]["state"] == power.COOLING
    config.set("quiet_hours.enabled", False)
    await _status(nozzle_temp=40)
    assert power.pending() == {}


async def test_quiet_mode_cancels_a_retry_that_would_cross_the_window_end(monkeypatch):
    calls = []

    def flaky(*a):
        calls.append(1)
        if len(calls) == 1:
            raise power.vendors.VendorError("nope")
        return {"state": "off", "status": 200}

    monkeypatch.setattr(power.vendors, "turn_off", flaky)
    _quiet()
    _wall[0] = _utc(2026, 1, 15, 6, 58)
    b = _button(auto_off_mode="quiet_hours", auto_off_delay_min=1)
    await _end()
    await _status(nozzle_temp=40)
    _advance(power.SETTLE_S)
    _wall[0] += power.SETTLE_S          # 06:58:30, cooling until 06:59:30
    await _status(nozzle_temp=40)
    assert power.pending()[(PID, b["id"])]["state"] == power.COOLING
    _advance(60)
    _wall[0] += 60                      # 06:59:30, first attempt due and fails
    await _status(nozzle_temp=40)
    assert calls == [1]
    # Retry is one minute away, due at 07:00:30, after the window ends. Even
    # while still inside the window now, it must cancel rather than retry.
    assert power.pending() == {}
    assert _broadcasts[-1] == {"type": "button_state", "button_id": b["id"],
                               "auto_off_state": None}


async def test_always_mode_ignores_quiet_hours(monkeypatch):
    calls = []
    monkeypatch.setattr(power.vendors, "turn_off",
                        lambda *a: calls.append(1) or {"state": "off", "status": 200})
    _quiet(enabled=True)
    _wall[0] = _utc(2026, 1, 15, 12, 0)    # closed now; always mode does not care
    b = _button(auto_off_mode="always")
    await _end()
    assert power.pending()[(PID, b["id"])]["state"] == power.ARMED
    await _status(nozzle_temp=40)
    _advance(power.SETTLE_S)
    await _status(nozzle_temp=40)
    _advance(5 * 60)
    await _status(nozzle_temp=40)
    assert calls == [1]
    assert power.pending() == {}
