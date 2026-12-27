"""Core-managed notification channel settings and delivery facade.

Built-in channels (browser web push and MQTT) stay in core.  Bundled and
third-party channel plugins declare their fields in ``plugin.toml`` under
``[channel]``; core validates, stores, encrypts and resolves those settings
under ``plugin-data/<plugin_id>/channels.json`` and hands effective values to
the provider at send time.  Providers never read or own storage.
"""

from __future__ import annotations

import logging
from spooler_plugin import ChannelError, ChannelNotification

import config
import diagnostics
import features
from plugins import data as data_mod
import plugins.host as plugin_host
from plugins import manifest as manifest_mod

log = logging.getLogger(__name__)


class ChannelSettingsError(ValueError):
    """A channel settings request that cannot be applied, with a user message."""


def host():
    """The current process plugin host (resolved per call for tests)."""
    return plugin_host.host


def channel_catalog(host_obj=None) -> list[dict]:
    h = host() if host_obj is None else host_obj
    return h.channel_catalog()


def find_channel(key: str, host_obj=None) -> dict | None:
    for entry in channel_catalog(host_obj):
        if entry.get("key") == key:
            return entry
    return None


def find_channel_by_plugin(plugin_id: str, host_obj=None) -> dict | None:
    for entry in channel_catalog(host_obj):
        if entry.get("plugin_id") == plugin_id:
            return entry
    return None


def _channel_data(entry: dict, host_obj=None) -> data_mod.ChannelData:
    h = host() if host_obj is None else host_obj
    m = h.channel_manifest(entry["plugin_id"])
    if m is None or m.channel is None:
        raise ChannelSettingsError(f"unknown channel {entry.get('key')!r}")
    return data_mod.ChannelData(entry["plugin_id"], m.channel)


def channel_spec(entry: dict, host_obj=None) -> manifest_mod.ChannelSpec:
    h = host() if host_obj is None else host_obj
    m = h.channel_manifest(entry["plugin_id"])
    if m is None or m.channel is None:
        raise ChannelSettingsError(f"unknown channel {entry.get('key')!r}")
    return m.channel


# ── built-in channels ───────────────────────────────────────────────────────

CORE_CHANNELS = ("webpush", "mqtt")


def is_core_channel(key: str) -> bool:
    return key in CORE_CHANNELS


def _core_meta(key: str) -> dict:
    if key == "webpush":
        enabled = features.is_enabled("notify_webpush")
        return {
            "id": "webpush", "key": "webpush", "plugin": "",
            "plugin_id": "", "plugin_name": "Spooler",
            "label": "Browser push",
            "help": "Notifications on this device, even when the app is closed. "
                    "Allow notifications in your browser when asked.",
            "user_help": "Notifications on this device, even when the app is closed.",
            "supports_image": True, "user_configuration": False,
            "shared_fields": [], "user_fields": [],
            "source": "core", "enabled": enabled,
            "state": "core" if enabled else "disabled",
            "configured": True, "active": enabled,
            "core": True,
        }
    if key == "mqtt":
        enabled = features.is_enabled("notify_mqtt")
        configured = bool(config.get("mqtt.url"))
        return {
            "id": "mqtt", "key": "mqtt", "plugin": "",
            "plugin_id": "", "plugin_name": "Spooler",
            "label": "MQTT",
            "help": "Publishes each notification as JSON to a topic on your MQTT broker "
                    "(spooler/notification), with the picture on spooler/notification/image. "
                    "Uses the broker set under Services and data → MQTT; automations on "
                    "your broker (Home Assistant among them) can act on it.",
            "user_help": "",
            "supports_image": True, "user_configuration": False,
            "shared_fields": [], "user_fields": [],
            "source": "core", "enabled": enabled,
            "state": "core" if enabled else "disabled",
            "configured": configured, "active": enabled and configured,
            "core": True,
        }
    raise ChannelSettingsError(f"unknown core channel {key!r}")


def _plugin_entry(key: str, host_obj=None) -> dict | None:
    entry = find_channel(key, host_obj)
    if entry is None:
        return None
    h = host() if host_obj is None else host_obj
    spec = channel_spec(entry, h)
    data = data_mod.ChannelData(entry["plugin_id"], spec)
    configured = data.shared_configured()
    return {
        "id": spec.key, "plugin": entry["plugin_id"],
        "plugin_id": entry["plugin_id"],
        "plugin_name": entry.get("plugin_name", ""),
        "key": spec.key,
        "label": spec.label,
        "help": spec.help,
        "user_help": spec.user_help,
        "supports_image": spec.supports_image,
        "user_configuration": spec.user_configuration,
        "shared_fields": entry.get("shared_fields", []),
        "user_fields": entry.get("user_fields", []),
        "source": entry.get("source", "user"),
        "enabled": bool(entry.get("enabled")),
        "state": entry.get("state", "disabled"),
        "error": entry.get("error"),
        "configured": configured,
        "active": bool(entry.get("active")) and configured,
        "core": False,
    }


def channel_meta(key: str, host_obj=None) -> dict | None:
    if key in CORE_CHANNELS:
        return _core_meta(key)
    return _plugin_entry(key, host_obj)


# ── shared channel configuration (admin) ────────────────────────────────────

def describe_shared_channels(host_obj=None) -> list[dict]:
    out: list[dict] = []
    for key in CORE_CHANNELS:
        out.append(_core_meta(key))
    h = host() if host_obj is None else host_obj
    for entry in channel_catalog(h):
        meta = _plugin_entry(entry["key"], h)
        if meta is None:
            continue
        data = _channel_data(entry, h)
        meta["fields"] = data.shared_view()
        out.append(meta)
    return out


def shared_channel_meta(key: str, host_obj=None) -> dict:
    if key in CORE_CHANNELS:
        return _core_meta(key)
    entry = find_channel(key, host_obj)
    if entry is None:
        raise ChannelSettingsError(f"Unknown channel {key!r}.")
    return _plugin_entry(key, host_obj) or {}


def describe_shared_channel(key: str, host_obj=None) -> dict | None:
    meta = shared_channel_meta(key, host_obj)
    if meta["core"]:
        return meta
    entry = find_channel(key, host_obj)
    if entry is None:
        return None
    h = host() if host_obj is None else host_obj
    data = _channel_data(entry, h)
    meta["fields"] = data.shared_view()
    return meta


def update_shared_channel(key: str, values: dict, clear=(), host_obj=None) -> list[str]:
    if key in CORE_CHANNELS:
        raise ChannelSettingsError(f"Channel {key!r} is configured in Services and data.")
    entry = find_channel(key, host_obj)
    if entry is None:
        raise ChannelSettingsError(f"Unknown channel {key!r}.")
    data = _channel_data(entry, host_obj)
    return data.shared_patch(values, clear)


def channel_configured(key: str, host_obj=None) -> bool:
    if key == "webpush":
        return True
    if key == "mqtt":
        return bool(config.get("mqtt.url"))
    meta = _plugin_entry(key, host_obj)
    return bool(meta and meta["configured"])


def active_channel_keys(host_obj=None) -> list[str]:
    """Core active channel set: built-ins and running, configured plugins."""
    h = host() if host_obj is None else host_obj
    out: list[str] = []
    if features.is_enabled("notify_webpush"):
        out.append("webpush")
    plugin_keys: list[str] = []
    for entry in channel_catalog(h):
        meta = _plugin_entry(entry["key"], h)
        if meta is not None and meta["active"]:
            plugin_keys.append(meta["key"])
    out.extend(sorted(plugin_keys))
    if features.is_enabled("notify_mqtt") and config.get("mqtt.url"):
        out.append("mqtt")
    return out


def channel_supports_image(key: str, host_obj=None) -> bool:
    meta = channel_meta(key, host_obj)
    return bool(meta and meta.get("supports_image", True))


# ── per-user channel configuration ──────────────────────────────────────────

def describe_my_channels(user: str, host_obj=None) -> dict[str, dict]:
    h = host() if host_obj is None else host_obj
    out: dict[str, dict] = {}
    for entry in channel_catalog(h):
        if not entry.get("active") or not entry.get("user_configuration"):
            continue
        spec = channel_spec(entry, h)
        if not spec.user_fields:
            continue
        data = data_mod.ChannelData(entry["plugin_id"], spec)
        out[spec.key] = {
            "enabled": data.user_enabled(user),
            "configured": data.user_configured(user),
            "label": spec.label,
            "help": spec.help,
            "user_help": spec.user_help or spec.help,
            "supports_image": spec.supports_image,
            "fields": data.user_view(user),
        }
    return out


def user_channel(entry: dict, user: str, host_obj=None) -> data_mod.ChannelData:
    h = host() if host_obj is None else host_obj
    spec = channel_spec(entry, h)
    return data_mod.ChannelData(entry["plugin_id"], spec)


def update_my_channel(user: str, channel: str, enabled: bool | None = None,
                      values: dict | None = None, clear=(), host_obj=None) -> None:
    h = host() if host_obj is None else host_obj
    entry = find_channel(channel, h)
    if entry is None or not entry.get("active") or not entry.get("user_configuration"):
        raise ChannelSettingsError("Unknown channel.")
    data = user_channel(entry, user, h)
    data.user_patch(user, enabled=enabled, values=values, clear=clear)


def user_channels_active(user: str, host_obj=None) -> list[tuple[str, dict]]:
    """[(channel key, effective settings)] for one user's enabled configured channels."""
    h = host() if host_obj is None else host_obj
    out: list[tuple[str, dict]] = []
    for entry in channel_catalog(h):
        if not entry.get("active") or not entry.get("user_configuration"):
            continue
        spec = channel_spec(entry, h)
        data = data_mod.ChannelData(entry["plugin_id"], spec)
        if data.user_enabled(user) and data.user_configured(user):
            out.append((spec.key, data.user_effective(user)))
    return out


def users_with_channels(host_obj=None) -> list[str]:
    h = host() if host_obj is None else host_obj
    users: set[str] = set()
    for entry in channel_catalog(h):
        if not entry.get("active") or not entry.get("user_configuration"):
            continue
        spec = channel_spec(entry, h)
        data = data_mod.ChannelData(entry["plugin_id"], spec)
        for user in data.users_with_enabled():
            if data.user_configured(user):
                users.add(user)
    return sorted(users)


def remove_user(user: str, host_obj=None) -> None:
    """Clear a deleted user's new channel records (all declared channel plugins)."""
    h = host() if host_obj is None else host_obj
    handled: set[str] = set()
    for entry in channel_catalog(h):
        plugin_id = entry.get("plugin_id")
        if not plugin_id:
            continue
        handled.add(plugin_id)
        try:
            spec = channel_spec(entry, h)
            data_mod.ChannelData(plugin_id, spec).remove_user(user)
        except Exception as e:  # a disabled/broken plugin must not block user removal
            log.warning("[Notify] could not clear %s channels for %s: %s",
                        plugin_id, user, type(e).__name__)
    # Also clean any channel file whose plugin is no longer declared/loaded.
    root = data_mod.plugin_data_root()
    if not root.is_dir():
        return
    for path in root.iterdir():
        if path.name in handled:
            continue
        channel_file = path / data_mod.CHANNELS_FILE
        if not channel_file.is_file():
            continue
        try:
            import json
            with data_mod._lock_for(path.name):
                data = json.loads(channel_file.read_text(encoding="utf-8"))
                users = data.get("users") if isinstance(data, dict) else None
                if isinstance(users, dict) and users.pop(user, None) is not None:
                    data_mod._write_json(channel_file, data)
        except Exception as e:
            log.warning("[Notify] could not clear %s channels for %s: %s",
                        path.name, user, type(e).__name__)


# ── delivery to plugin channel providers ────────────────────────────────────

def record_from_notification(n, *, keep_image: bool = True) -> ChannelNotification:
    return ChannelNotification(
        id=n.id, timestamp=n.timestamp, time=n.time, event=n.event,
        printer_id=n.printer_id, printer_name=n.printer_name,
        title=n.title, body=n.body, priority=n.priority,
        image=n.image if keep_image else None,
        audience=n.audience, only_user=n.only_user,
        plugin_id=n.plugin_id, template=n.template,
        details=dict(n.extra) if isinstance(n.extra, dict) else {},
    )


def send_plugin_channel(channel: str, n, *, user: str | None = None,
                        host_obj=None) -> None:
    """Resolve effective settings and call one plugin channel provider.

    Raises ``spooler_plugin.ChannelError`` for an expected user-readable
    failure; unexpected provider errors propagate after the host records them.
    """
    h = host() if host_obj is None else host_obj
    entry = find_channel(channel, h)
    if entry is None:
        raise ChannelError(f"Unknown channel {channel!r}.")
    loaded = h.active_channel(channel)
    if loaded is None or loaded.channel_send is None:
        raise ChannelError("The channel plugin is not running.")
    spec = channel_spec(entry, h)
    data = data_mod.ChannelData(entry["plugin_id"], spec)
    settings = (data.user_effective(user) if user is not None
                else data.shared_effective())
    record = record_from_notification(n, keep_image=spec.supports_image)
    h.send_channel_sync(entry["plugin_id"], channel, record, settings)


def redacted_error(exc: BaseException) -> str:
    return diagnostics.redact(str(exc))

