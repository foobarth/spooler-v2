"""Quiet hours: one shared wall-clock window for the queue and auto power-off.

The window is stored in config.py (quiet_hours.*): enabled, start, end and an
optional IANA time zone. Empty time zone means the server's own local zone.
Times are wall-clock in that zone, so a window across a DST change is naturally
an hour shorter (spring forward) or longer (fall back). Start is inclusive and
end is exclusive, and a window may cross midnight (22:00–07:00).

The print queue may start a job only while the window is open and only when
its estimated duration (job_queue.job_seconds, plus copies) fits before the
window end; a running print is never paused or stopped when the window closes.
Auto power-off in quiet-hours mode arms only when a print ends inside the
window and cancels if its switch-off would fall after the window end.

Pure helpers only: no printer, network or event-loop access. The module reads
config (the one integration point); tests can configure it via config.set() or
monkeypatch load_window().
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import config

log = logging.getLogger(__name__)

DEFAULT_START = "22:00"
DEFAULT_END = "07:00"


def parse_time(value) -> int:
    """Minutes since midnight for a strict HH:MM wall-clock time."""
    if not isinstance(value, str):
        raise ValueError("must be a time in HH:MM format (for example 22:00).")
    text = value.strip()
    if (
        len(text) != 5
        or text[2] != ":"
        or not (text[:2].isdigit() and text[3:].isdigit())
    ):
        raise ValueError("must be a time in HH:MM format (for example 22:00).")
    hour, minute = int(text[:2]), int(text[3:])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("must be a valid time from 00:00 to 23:59.")
    return hour * 60 + minute


def format_time(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def validate_timezone(name: str | None) -> str:
    """Return the stripped IANA name, or "" for the server's local zone."""
    text = str(name or "").strip()
    if not text:
        return ""
    if (
        any(ch.isspace() or ord(ch) < 0x20 for ch in text)
        or ".." in text
        or text.startswith("/")
    ):
        raise ValueError(
            "must be an IANA time zone name (for example Europe/Berlin), "
            "or empty for the server's local time."
        )
    try:
        ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise ValueError(
            f"unknown time zone {text!r}; use an IANA name such as Europe/Berlin, "
            "or empty for the server's local time."
        ) from None
    return text


@dataclass(frozen=True)
class Window:
    start_min: int
    end_min: int
    timezone: str = ""       # "" = server local zone

    @property
    def start(self) -> str:
        return format_time(self.start_min)

    @property
    def end(self) -> str:
        return format_time(self.end_min)


def parse_window(start, end, timezone="") -> Window:
    """Validate the three stored values into a Window; raises ValueError."""
    if not isinstance(start, str) or not isinstance(end, str):
        raise ValueError("start and end must be times in HH:MM format.")
    start_min = parse_time(start)
    end_min = parse_time(end)
    if start_min == end_min:
        raise ValueError("start and end must be different times.")
    return Window(start_min, end_min, validate_timezone(timezone))


_warned: set[tuple] = set()


def load_window() -> Window | None:
    """The configured window, or None when quiet hours are disabled.

    A malformed stored config (hand-edited integrations.json) is treated as
    disabled with a warning instead of crashing the queue or the power channel.
    """
    if not config.get("quiet_hours.enabled"):
        return None
    start = config.get("quiet_hours.start")
    end = config.get("quiet_hours.end")
    tz = config.get("quiet_hours.timezone")
    try:
        return parse_window(start, end, tz)
    except (ValueError, TypeError) as e:
        key = (str(start), str(end), str(tz), str(e))
        if key not in _warned:
            _warned.add(key)
            log.warning("[Quiet hours] ignoring invalid settings: %s", e)
        return None


def load_queue_window() -> Window | None:
    """The window when the queue opt-in is on too, else None."""
    if not config.get("quiet_hours.queue"):
        return None
    return load_window()


def summary(now: float | None = None) -> dict:
    """Public /api/queue summary: enabled, window and whether it is open now."""
    now = time.time() if now is None else now
    enabled = bool(config.get("quiet_hours.enabled"))
    start = str(config.get("quiet_hours.start") or "")
    end = str(config.get("quiet_hours.end") or "")
    tz = str(config.get("quiet_hours.timezone") or "")
    window = load_window()
    return {
        "enabled": enabled,
        "queue": bool(config.get("quiet_hours.queue")),
        "start": start,
        "end": end,
        "timezone": tz,
        "open": bool(window is not None and contains(window, now)),
    }


# ── wall-clock conversions (DST-aware) ───────────────────────────────────────

def _zone(timezone: str) -> ZoneInfo:
    return ZoneInfo(timezone)


def _local_date(epoch: float, timezone: str) -> date:
    if timezone:
        return datetime.fromtimestamp(epoch, _zone(timezone)).date()
    return date(*time.localtime(epoch)[:3])


def _wall_epoch(day: date, minutes: int, timezone: str) -> float:
    hour, minute = divmod(minutes, 60)
    if timezone:
        # An aware datetime; ZoneInfo applies the DST offset for that wall time.
        return datetime(
            day.year, day.month, day.day, hour, minute, tzinfo=_zone(timezone)
        ).timestamp()
    # Server local zone: naive local wall time through mktime honours the
    # local DST rules on that date.
    return time.mktime((day.year, day.month, day.day, hour, minute, 0, 0, 0, -1))


def _span(day: date, window: Window) -> tuple[float, float]:
    """Start/end epochs of the window starting on local date `day`."""
    start = _wall_epoch(day, window.start_min, window.timezone)
    end_day = day if window.start_min < window.end_min else day + timedelta(days=1)
    end = _wall_epoch(end_day, window.end_min, window.timezone)
    return start, end


def current_bounds(window: Window, now: float) -> tuple[float, float] | None:
    """(start, end) epochs of the window containing `now`, or None."""
    today = _local_date(now, window.timezone)
    for offset in (-1, 0, 1):
        start, end = _span(today + timedelta(days=offset), window)
        if end <= start:
            continue     # a DST gap can collapse a pathological window
        if start <= now < end:
            return start, end
    return None


def contains(window: Window, now: float) -> bool:
    """Whether `now` is inside the window; start inclusive, end exclusive."""
    return current_bounds(window, now) is not None


def current_window_end(window: Window, now: float) -> float | None:
    bounds = current_bounds(window, now)
    return bounds[1] if bounds else None


def next_start(window: Window, now: float) -> float:
    """The next epoch the window opens (greater than `now`)."""
    today = _local_date(now, window.timezone)
    candidates = []
    for offset in range(-1, 4):
        start, end = _span(today + timedelta(days=offset), window)
        if end > start and start > now:
            candidates.append(start)
    if candidates:
        return min(candidates)
    day = today + timedelta(days=4)
    for _ in range(8):
        start, end = _span(day, window)
        if end > start and start > now:
            return start
        day += timedelta(days=1)
    raise ValueError("quiet-hours window never opens")      # unreachable


def fits(window: Window, now: float, duration: float) -> bool:
    """Whether a print starting now at `duration` seconds still ends within
    the current window (end exclusive does not matter for finishing exactly)."""
    bounds = current_bounds(window, now)
    if bounds is None:
        return False
    return now + max(0.0, duration) <= bounds[1]


# ── readable reasons ─────────────────────────────────────────────────────────

def window_text(window: Window) -> str:
    label = f"{window.start}–{window.end}"
    return f"{label} {window.timezone}" if window.timezone else label


def outside_reason(window: Window) -> str:
    return f"Outside quiet hours ({window_text(window)})."


def overrun_reason(window: Window) -> str:
    return f"Would run past the end of quiet hours ({window.end})."


def no_estimate_reason() -> str:
    return "No print-time estimate; quiet hours can't be checked."


def queue_block(
    window: Window | None,
    now: float,
    duration: float | None,
) -> str | None:
    """Why the queue may not start a job now under quiet hours, or None.

    `duration` is job_queue.job_seconds (print estimate + overrun + learned
    warm-up, times copies); None means the job has no print-time estimate.
    """
    if window is None:
        return None
    if not contains(window, now):
        return outside_reason(window)
    if duration is None or duration <= 0:
        return no_estimate_reason()
    if not fits(window, now, duration):
        return overrun_reason(window)
    return None


# ── auto power-off helpers ───────────────────────────────────────────────────

def auto_off_arm_allowed(window: Window | None, now: float) -> bool:
    """Quiet-hours mode arms only when the window is enabled and open now."""
    return window is not None and contains(window, now)


def auto_off_problem(
    window: Window | None,
    now: float,
    due: float,
) -> str | None:
    """Why an armed/cooling auto-off may not continue, or None when it may.

    `due` is the wall-clock epoch the switch-off is due (now + remaining delay,
    including a retry). If quiet hours are off/disabled, the window is closed,
    or the window ends before the switch-off is due, the pending switch-off is
    cancelled and the printer left on; it is never deferred to the next night.
    """
    if window is None:
        return "quiet hours are disabled"
    if not contains(window, now):
        return "outside quiet hours"
    end = current_window_end(window, now)
    if end is None or due >= end:
        return "the quiet-hours window ends before the switch-off is due"
    return None
