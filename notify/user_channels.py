"""Per-user notification channels, backed by core-managed plugin channel storage.

The provider declarations come from each channel plugin's ``[channel]``
manifest; this module keeps the old public helper shape (permission,
describe/update/active/remove) for core code such as Me/onboarding while the
real storage lives under ``plugin-data/<plugin_id>/channels.json``.
"""

from __future__ import annotations

from . import channel_settings

PERMISSION = "notify.channels"


def describe(user: str) -> dict:
    """What the browser may see for one user's own channels."""
    return channel_settings.describe_my_channels(user)


def is_configured(channel: str, values: dict | None = None, *, user: str | None = None) -> bool:
    """Whether a user's own channel is configured (manifest required fields)."""
    del values
    if user is None:
        return False
    entry = channel_settings.find_channel(channel)
    if entry is None or not entry.get("active"):
        return False
    data = channel_settings.user_channel(entry, user)
    return data.user_configured(user)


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
    import json
    import persistence
    path = persistence.DATA_DIR / "notification_channels.json"
    try:
        data = json.loads(path.read_text()) if path.exists() else {}
    except Exception:
        return
    if isinstance(data, dict) and data.pop(user, None) is not None:
        try:
            from persistence import _atomic_write
            _atomic_write(path, json.dumps(data), mode=0o600)
        except Exception:
            pass
