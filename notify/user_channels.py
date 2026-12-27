"""Per-user notification channels, backed by core-managed plugin channel storage.

This is a thin compatibility facade kept for core callers such as Me and
onboarding; new code should use ``notify.channel_settings`` directly.  Channel
field declarations come from each plugin's ``[channel]`` manifest and storage
lives under ``plugin-data/<plugin_id>/channels.json``.
"""

from __future__ import annotations

import json
import logging
import threading

import diagnostics
import persistence

from . import channel_settings

log = logging.getLogger(__name__)

PERMISSION = "notify.channels"
_legacy_lock = threading.RLock()


def describe(user: str) -> dict:
    """What the browser may see for one user's own channels."""
    return channel_settings.describe_my_channels(user)


def update(user: str, channel: str, enabled: bool | None = None,
           values: dict | None = None, clear=()) -> None:
    """Change one of `user`'s channels using manifest field keys."""
    channel_settings.update_my_channel(user, channel, enabled=enabled,
                                       values=values, clear=clear)


def active(user: str) -> list[tuple[str, dict]]:
    """[(channel, effective settings)] for the user's switched-on, set-up channels."""
    return channel_settings.user_channels_active(user)


def users_with_channels() -> list[str]:
    return channel_settings.users_with_channels()


def remove_user(user: str) -> None:
    channel_settings.remove_user(user)
    # Keep the legacy pre-3.0 file clean during the compatibility window too.
    _remove_legacy(user)


def _remove_legacy(user: str) -> None:
    path = persistence.DATA_DIR / "notification_channels.json"
    with _legacy_lock:
        try:
            raw = path.read_text(encoding="utf-8") if path.exists() else None
        except OSError as e:
            log.warning("[Notify] could not read %s while removing %s: %s: %s",
                        path.name, user, type(e).__name__, diagnostics.redact(str(e)))
            return
        if raw is None:
            return
        try:
            data = json.loads(raw)
        except ValueError as e:
            log.warning("[Notify] %s is not valid JSON while removing %s: %s",
                        path.name, user, diagnostics.redact(str(e)))
            return
        if not isinstance(data, dict):
            log.warning("[Notify] %s must be a JSON object while removing %s",
                        path.name, user)
            return
        if data.pop(user, None) is None:
            return
        try:
            persistence._atomic_write(path, json.dumps(data), mode=0o600)
        except OSError as e:
            log.warning("[Notify] could not update %s while removing %s: %s: %s",
                        path.name, user, type(e).__name__, diagnostics.redact(str(e)))
