"""The first-run setup checklist (#376).

The admin of a new install sees a "Set up Spooler" card on the dashboard until
they finish or dismiss it; Settings can bring it back. Whether each step is
done comes from what is configured, never from clicks in the card, so a printer
added in another tab or a channel set up on its own page ticks off by itself.

An install that already has printers the first time this is asked is an upgrade,
not a new install: it does not show the card.
"""

import json
import logging
import threading
from pathlib import Path

import config
import persistence
import state
import users
from features import is_enabled
from notify import notifiers, push, user_channels

log = logging.getLogger(__name__)

_lock = threading.Lock()


def _file() -> Path:
    return persistence.DATA_DIR / "onboarding.json"


def _load() -> dict | None:
    try:
        data = json.loads(_file().read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        log.warning("[Setup] %s is unreadable (%s); treating setup as done", _file().name, e)
        return {"done": True}
    return data if isinstance(data, dict) else {"done": True}


def _save(done: bool) -> None:
    persistence._atomic_write(_file(), json.dumps({"done": done}))


def _notifications_done() -> bool:
    if not is_enabled("notifications"):
        return False
    shared = [c for c in notifiers.active_channels() if c != "webpush"]
    # Web push is on by default and needs no setup: it only counts once a browser subscribed.
    subscribed = is_enabled("notify_webpush") and push.has_subscriptions()
    return bool(shared or subscribed or user_channels.users_with_channels())


def steps() -> dict[str, bool]:
    """Each checklist step, done or not, from the current configuration."""
    return {
        "printer": bool(state.printers),
        # The URL has a default (localhost:7912); only one the admin set counts.
        "spoolman": is_enabled("spoolman") and config.source_of("spoolman.url") != "default",
        "notifications": _notifications_done(),
        "users": len(users.list_users()) > 1,
    }


def status() -> dict:
    """Whether the admin sees the checklist, and its steps."""
    with _lock:
        saved = _load()
        if saved is None:
            # First time asked: a new install shows it from now on, an upgrade never does.
            saved = {"done": bool(state.printers)}
            _save(saved["done"])
    return {"show": saved.get("done") is not True, "steps": steps()}


def set_done(done: bool) -> None:
    """Finish or dismiss the checklist (True), or bring it back (False)."""
    with _lock:
        _save(done)
