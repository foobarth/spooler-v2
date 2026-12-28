"""quiet_hours.py: the shared window, time zones/DST, config validation and reasons."""

import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import config
import quiet_hours
from quiet_hours import Window

UTC = ZoneInfo("UTC")
BERLIN = ZoneInfo("Europe/Berlin")


def _epoch(year, month, day, hour, minute, zone=UTC):
    return datetime(year, month, day, hour, minute, tzinfo=zone).timestamp()


def test_parse_time_accepts_valid_hhmm_and_rejects_the_rest():
    assert quiet_hours.parse_time("00:00") == 0
    assert quiet_hours.parse_time("22:00") == 1320
    assert quiet_hours.parse_time("07:05") == 425
    assert quiet_hours.format_time(1320) == "22:00"
    for bad in ("7:00", "22:60", "24:00", "2200", "22:0", "", "ab:cd", None, 2200):
        with pytest.raises(ValueError):
            quiet_hours.parse_time(bad)


def test_parse_window_rejects_equal_times_and_bad_zones():
    w = quiet_hours.parse_window("22:00", "07:00", " Europe/Berlin ")
    assert (w.start, w.end, w.timezone) == ("22:00", "07:00", "Europe/Berlin")
    with pytest.raises(ValueError, match="different"):
        quiet_hours.parse_window("07:00", "07:00")
    with pytest.raises(ValueError, match="time zone"):
        quiet_hours.parse_window("22:00", "07:00", "Mars/Olympus")
    with pytest.raises(ValueError, match="time zone"):
        quiet_hours.parse_window("22:00", "07:00", "../etc/passwd")


def test_config_has_quiet_hours_fields_and_defaults():
    assert config.FIELDS["quiet_hours.enabled"].type == "bool"
    assert config.FIELDS["quiet_hours.enabled"].default is False
    assert config.FIELDS["quiet_hours.queue"].type == "bool"
    assert config.FIELDS["quiet_hours.queue"].default is False
    assert config.FIELDS["quiet_hours.start"].type == "text"
    assert config.FIELDS["quiet_hours.start"].default == "22:00"
    assert config.FIELDS["quiet_hours.end"].default == "07:00"
    assert config.FIELDS["quiet_hours.timezone"].default == ""
    assert config.get("quiet_hours.enabled") is False
    assert config.get("quiet_hours.queue") is False
    assert quiet_hours.load_window() is None
    assert quiet_hours.load_queue_window() is None
    listed = {f["key"]: f for f in config.describe_all()}
    assert {"quiet_hours.enabled", "quiet_hours.queue", "quiet_hours.start", "quiet_hours.end",
            "quiet_hours.timezone"} <= set(listed)


def test_config_validates_quiet_hours_values():
    config.set("quiet_hours.start", "21:30")
    config.set("quiet_hours.end", "06:30")
    config.set("quiet_hours.timezone", " Europe/Berlin ")
    assert config.get("quiet_hours.start") == "21:30"
    assert config.get("quiet_hours.timezone") == "Europe/Berlin"
    with pytest.raises(config.ConfigError, match="HH:MM"):
        config.set("quiet_hours.start", "9pm")
    with pytest.raises(config.ConfigError, match="HH:MM"):
        config.set("quiet_hours.end", "24:00")
    with pytest.raises(config.ConfigError, match="different"):
        config.set("quiet_hours.start", "06:30")
    with pytest.raises(config.ConfigError, match="time zone"):
        config.set("quiet_hours.timezone", "Not/A_Zone")
    # clearing the time zone means server local time
    config.set("quiet_hours.timezone", "")
    assert config.get("quiet_hours.timezone") == ""


def test_config_set_enabled_and_summary():
    config.set("quiet_hours.enabled", True)
    config.set("quiet_hours.timezone", "UTC")
    window = quiet_hours.load_window()
    assert window == Window(22 * 60, 7 * 60, "UTC")
    assert quiet_hours.load_queue_window() is None          # queue opt-in is off by default
    inside = _epoch(2026, 1, 15, 23, 0)
    summary = quiet_hours.summary(now=inside)
    assert summary == {"enabled": True, "queue": False, "start": "22:00", "end": "07:00",
                       "timezone": "UTC", "open": True}
    config.set("quiet_hours.queue", True)
    assert quiet_hours.load_queue_window() == window
    assert quiet_hours.summary(now=inside)["queue"] is True
    outside = _epoch(2026, 1, 15, 12, 0)
    assert quiet_hours.summary(now=outside)["open"] is False
    config.set("quiet_hours.enabled", False)
    assert quiet_hours.load_queue_window() is None
    assert quiet_hours.summary(now=inside)["open"] is False


def test_malformed_stored_config_is_treated_as_disabled_and_warns(caplog):
    config.INTEGRATIONS_FILE.write_text(json.dumps({
        "quiet_hours.enabled": True, "quiet_hours.start": "nope",
        "quiet_hours.end": "07:00", "quiet_hours.timezone": "UTC",
    }))
    quiet_hours._warned.clear()
    assert quiet_hours.load_window() is None
    assert "ignoring invalid settings" in caplog.text
    config.INTEGRATIONS_FILE.write_text(json.dumps({
        "quiet_hours.enabled": True, "quiet_hours.start": "07:00",
        "quiet_hours.end": "07:00", "quiet_hours.timezone": "UTC",
    }))
    assert quiet_hours.load_window() is None
    config.INTEGRATIONS_FILE.write_text(json.dumps({
        "quiet_hours.enabled": True, "quiet_hours.start": "22:00",
        "quiet_hours.end": "07:00", "quiet_hours.timezone": "Bad Zone",
    }))
    assert quiet_hours.load_window() is None
    # the public summary still reports the stored values safely, closed
    s = quiet_hours.summary(now=_epoch(2026, 1, 15, 23, 0))
    assert s["enabled"] is True and s["open"] is False and s["start"] == "22:00"


# ── window math ──────────────────────────────────────────────────────────────

def test_same_day_window_boundaries_and_bounds():
    w = Window(9 * 60, 17 * 60, "UTC")
    start = _epoch(2026, 1, 15, 9, 0)
    end = _epoch(2026, 1, 15, 17, 0)
    assert quiet_hours.contains(w, start) is True           # start inclusive
    assert quiet_hours.contains(w, start + 1) is True
    assert quiet_hours.contains(w, end - 1) is True
    assert quiet_hours.contains(w, end) is False            # end exclusive
    assert quiet_hours.contains(w, start - 1) is False
    assert quiet_hours.current_bounds(w, start + 60) == (start, end)
    assert quiet_hours.current_bounds(w, end) is None
    assert quiet_hours.next_start(w, start - 60) == start
    assert quiet_hours.next_start(w, end) == _epoch(2026, 1, 16, 9, 0)
    assert quiet_hours.next_start(w, start + 60) == _epoch(2026, 1, 16, 9, 0)
    assert quiet_hours.fits(w, start, 8 * 3600) is True     # exactly to the end
    assert quiet_hours.fits(w, start, 8 * 3600 + 1) is False
    assert quiet_hours.fits(w, end, 1) is False


def test_cross_midnight_window_boundaries_and_next_start():
    w = Window(22 * 60, 7 * 60, "UTC")
    night_start = _epoch(2026, 1, 14, 22, 0)
    night_end = _epoch(2026, 1, 15, 7, 0)
    assert quiet_hours.current_bounds(w, _epoch(2026, 1, 15, 2, 0)) == (night_start, night_end)
    assert quiet_hours.contains(w, night_start) is True
    assert quiet_hours.contains(w, night_end - 1) is True
    assert quiet_hours.contains(w, night_end) is False
    assert quiet_hours.contains(w, _epoch(2026, 1, 15, 12, 0)) is False
    assert quiet_hours.contains(w, night_start - 1) is False
    assert quiet_hours.next_start(w, _epoch(2026, 1, 15, 12, 0)) == _epoch(2026, 1, 15, 22, 0)
    assert quiet_hours.next_start(w, _epoch(2026, 1, 15, 23, 0)) == _epoch(2026, 1, 16, 22, 0)
    assert quiet_hours.next_start(w, night_end) == _epoch(2026, 1, 15, 22, 0)


def test_europe_berlin_spring_forward_night_is_an_hour_shorter():
    w = Window(22 * 60, 7 * 60, "Europe/Berlin")
    start = _epoch(2026, 3, 28, 22, 0, BERLIN)
    end = _epoch(2026, 3, 29, 7, 0, BERLIN)
    assert end - start == 8 * 3600
    assert quiet_hours.current_bounds(w, start) == (start, end)
    assert quiet_hours.current_bounds(w, end - 1) == (start, end)
    assert quiet_hours.contains(w, end) is False
    # 02:30 local does not exist that night; any epoch in the span is inside
    assert quiet_hours.contains(w, start + 4 * 3600) is True
    assert quiet_hours.fits(w, start, 8 * 3600) is True
    assert quiet_hours.fits(w, start, 8 * 3600 + 1) is False
    assert quiet_hours.next_start(w, end) == _epoch(2026, 3, 29, 22, 0, BERLIN)


def test_europe_berlin_fall_back_night_is_an_hour_longer():
    w = Window(22 * 60, 7 * 60, "Europe/Berlin")
    start = _epoch(2026, 10, 24, 22, 0, BERLIN)
    end = _epoch(2026, 10, 25, 7, 0, BERLIN)
    assert end - start == 10 * 3600
    assert quiet_hours.current_bounds(w, _epoch(2026, 10, 25, 2, 30, BERLIN)) == (start, end)
    assert quiet_hours.contains(w, end - 1) is True
    assert quiet_hours.contains(w, end) is False
    assert quiet_hours.fits(w, start, 9 * 3600) is True
    assert quiet_hours.fits(w, start, 10 * 3600) is True
    assert quiet_hours.fits(w, start, 10 * 3600 + 1) is False


def test_explicit_timezone_is_wall_clock_not_server_time():
    # Same instant: 10:00 UTC is inside a 09:00–17:00 UTC window, but 12:00
    # in Europe/Berlin at that moment is outside a 22:00–07:00 Berlin window.
    instant = _epoch(2026, 6, 15, 10, 0)
    assert quiet_hours.contains(Window(9 * 60, 17 * 60, "UTC"), instant)
    assert not quiet_hours.contains(Window(22 * 60, 7 * 60, "Europe/Berlin"), instant)
    # 23:00 UTC is 01:00 next day in Berlin: inside the cross-midnight window.
    late = _epoch(2026, 6, 15, 23, 0)
    assert quiet_hours.contains(Window(22 * 60, 7 * 60, "Europe/Berlin"), late)


def test_server_local_zone_window_uses_local_wall_clock():
    w = Window(9 * 60, 17 * 60, "")
    ten = time.mktime((2026, 6, 15, 10, 0, 0, 0, 0, -1))
    five = time.mktime((2026, 6, 15, 17, 0, 0, 0, 0, -1))
    assert quiet_hours.contains(w, ten) is True
    assert quiet_hours.contains(w, five) is False
    start = time.mktime((2026, 6, 15, 9, 0, 0, 0, 0, -1))
    assert quiet_hours.current_bounds(w, ten) == (start, five)


# ── reasons and auto-off helpers ─────────────────────────────────────────────

def test_queue_block_explains_outside_overrun_and_missing_estimate():
    w = Window(22 * 60, 7 * 60, "UTC")
    assert quiet_hours.queue_block(None, _epoch(2026, 1, 15, 12, 0), 60) is None
    noon = _epoch(2026, 1, 15, 12, 0)
    msg = quiet_hours.queue_block(w, noon, 60)
    assert msg and "Outside quiet hours" in msg and "22:00–07:00" in msg
    night = _epoch(2026, 1, 15, 23, 0)
    assert quiet_hours.queue_block(w, night, 3600) is None
    over = quiet_hours.queue_block(w, night, 9 * 3600)
    assert over and "run past" in over and "07:00" in over
    missing = quiet_hours.queue_block(w, night, None)
    assert missing and "No print-time estimate" in missing
    assert quiet_hours.queue_block(w, night, 0) == missing
    # the window ends at 07:00: a print that takes exactly 8 h fits
    assert quiet_hours.queue_block(w, night, 8 * 3600) is None


def test_auto_off_helpers_arm_and_due_time_inside_window():
    w = Window(22 * 60, 7 * 60, "UTC")
    assert quiet_hours.auto_off_arm_allowed(None, _epoch(2026, 1, 15, 23, 0)) is False
    noon = _epoch(2026, 1, 15, 12, 0)
    assert quiet_hours.auto_off_arm_allowed(w, noon) is False
    assert quiet_hours.auto_off_problem(w, noon, noon) == "outside quiet hours"
    assert quiet_hours.auto_off_problem(None, noon, noon) == "quiet hours are disabled"
    start = _epoch(2026, 1, 15, 22, 0)
    end = _epoch(2026, 1, 16, 7, 0)
    assert quiet_hours.auto_off_arm_allowed(w, start) is True
    assert quiet_hours.auto_off_problem(w, start, start + 300) is None
    assert quiet_hours.auto_off_problem(w, start, end - 1) is None
    # due exactly at the end is no longer inside the window
    assert quiet_hours.auto_off_problem(w, start, end) is not None
    assert "ends before" in (quiet_hours.auto_off_problem(w, start, end + 60) or "")


def test_http_integrations_patch_can_swap_the_window(monkeypatch):
    import asyncio

    import httpx

    import auth
    from httpd import transport
    import users

    config.set("quiet_hours.start", "22:00")
    config.set("quiet_hours.end", "07:00")
    users.ensure_initialised()
    users.create_user("boss", "secret1", "admin")
    cookie = auth._create_session("boss")

    def _patch(values):
        raw = json.dumps({"values": values}).encode()

        async def go():
            app = transport.create_app()
            async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app, client=("10.0.0.9", 1234)),
                    base_url="http://test") as c:
                return await c.patch(
                    "/api/integrations", content=raw,
                    headers={"Content-Type": "application/json",
                             "Cookie": f"{auth.SESSION_COOKIE}={cookie}"})

        r = asyncio.run(go())
        return r.status_code, r.json()

    try:
        code, body = _patch({"quiet_hours.start": "07:00", "quiet_hours.end": "22:00"})
        assert code == 200, body
        assert config.get("quiet_hours.start") == "07:00"
        assert config.get("quiet_hours.end") == "22:00"
        code, body = _patch({"quiet_hours.start": "08:00", "quiet_hours.end": "08:00"})
        assert code == 400 and "different" in body["error"]
        assert config.get("quiet_hours.start") == "07:00" and config.get("quiet_hours.end") == "22:00"
    finally:
        auth._sessions.clear()
