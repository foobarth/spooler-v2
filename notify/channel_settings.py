"""Compatibility facade over core-owned notification destinations (#502).

The 2.5 channel API (one shared channel and one per-user channel per
transport) is kept as a shim over the single destination of that transport/
owner; if several destinations exist the old endpoint answers 409.  New code
uses ``notify.destinations`` directly.
"""

from __future__ import annotations

import logging

from spooler_plugin import ChannelError, ChannelNotification

import config
import features
from plugins import host as plugin_host

from . import destinations

log = logging.getLogger(__name__)

ChannelSettingsError = destinations.DestinationError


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


def channel_spec(entry: dict, host_obj=None):
    h = host() if host_obj is None else host_obj
    m = h.channel_manifest(entry["plugin_id"])
    if m is None or m.channel is None:
        raise ChannelSettingsError(f"unknown channel {entry.get('key')!r}")
    return m.channel


# ── core channels (legacy metadata) ─────────────────────────────────────────

CORE_CHANNELS = ("webpush", "mqtt")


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
                    "Uses the broker set under Settings → MQTT; automations on "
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


def _legacy_field_dict(field: dict) -> dict:
    out = dict(field)
    if out.get("shareable"):
        out["fallback_shared"] = True
    return out


def _legacy_fields(transport: str, dest, scope: str, host_obj=None) -> list[dict]:
    return [_legacy_field_dict(f) for f in destinations._fields_view(dest, transport, scope, host_obj)]


def _plugin_legacy_meta(meta: dict, host_obj=None) -> dict:
    key = meta["key"]
    shared = destinations.single_shared(key, host_obj)
    if shared is not None:
        view = destinations.describe(shared, host_obj)
        fields = view["fields"]
        configured = view["configured"]
    else:
        fields = _legacy_fields(key, None, "shared", host_obj)
        configured = False
    return {
        "id": key, "plugin": meta.get("plugin_id", ""),
        "plugin_id": meta.get("plugin_id", ""),
        "plugin_name": meta.get("plugin_name", ""),
        "key": key,
        "label": meta.get("label", key),
        "help": meta.get("help", ""),
        "user_help": meta.get("user_help", ""),
        "supports_image": bool(meta.get("supports_image", True)),
        "user_configuration": bool(meta.get("user_configuration", True)),
        "shared_fields": [_legacy_field_dict(f) for f in meta.get("shared_fields", [])],
        "user_fields": [_legacy_field_dict(f) for f in meta.get("user_fields", [])],
        "source": meta.get("source", "user"),
        "enabled": bool(meta.get("enabled")),
        "state": meta.get("state", "disabled"),
        "error": meta.get("error"),
        "configured": configured,
        "active": bool(meta.get("active")) and configured,
        "core": False,
        "fields": fields,
    }


def channel_meta(key: str, host_obj=None) -> dict | None:
    if key in CORE_CHANNELS:
        return _core_meta(key)
    meta = destinations.transport_meta(key, host_obj)
    if meta is None:
        return None
    return _plugin_legacy_meta(meta, host_obj)


def describe_shared_channels(host_obj=None, *, summary: bool = False) -> list[dict]:
    out: list[dict] = []
    for key in CORE_CHANNELS:
        out.append(_core_meta(key))
    h = host() if host_obj is None else host_obj
    for entry in h.channel_catalog():
        out.append(_plugin_legacy_meta(destinations._plugin_transport(entry, h), h))
    if summary:
        return [{"key": c["key"], "label": c["label"]} for c in out]
    return out


def shared_channel_meta(key: str, host_obj=None) -> dict:
    if key in CORE_CHANNELS:
        return _core_meta(key)
    meta = destinations.transport_meta(key, host_obj)
    if meta is None:
        raise ChannelSettingsError(f"Unknown channel {key!r}.")
    return _plugin_legacy_meta(meta, host_obj)


def describe_shared_channel(key: str, host_obj=None) -> dict | None:
    if key in CORE_CHANNELS:
        return _core_meta(key)
    meta = destinations.transport_meta(key, host_obj)
    if meta is None:
        return None
    return _plugin_legacy_meta(meta, host_obj)


def update_shared_channel(key: str, values: dict, clear=(), host_obj=None) -> list[str]:
    return destinations.legacy_shared_update(key, values, clear, host_obj)


def channel_configured(key: str, host_obj=None) -> bool:
    if key == "webpush":
        return True
    if key == "mqtt":
        return bool(config.get("mqtt.url"))
    return destinations.any_shared_configured(key, host_obj)


def active_channel_keys(host_obj=None) -> list[str]:
    """Core active channel set (legacy transport-level view)."""
    h = host() if host_obj is None else host_obj
    out: list[str] = []
    if features.is_enabled("notify_webpush"):
        out.append("webpush")
    active = [key for key in destinations.active_shared_transport_keys(h)
              if key not in CORE_CHANNELS and key in {e.get("key") for e in h.channel_catalog()}]
    out.extend(sorted(set(active)))
    if (features.is_enabled("notify_mqtt") and config.get("mqtt.url")
            and destinations.any_shared_destination("mqtt")):
        out.append("mqtt")
    return out


# ── per-user legacy view/update ─────────────────────────────────────────────

def describe_my_channels(user: str, host_obj=None) -> dict[str, dict]:
    h = host() if host_obj is None else host_obj
    out: dict[str, dict] = {}
    for entry in h.channel_catalog():
        key = entry.get("key")
        if not key or not entry.get("active") or not entry.get("user_configuration"):
            continue
        meta = destinations._plugin_transport(entry, h)
        if "personal" not in meta.get("scopes", []):
            continue
        spec = channel_spec(entry, h)
        if not spec.user_fields:
            continue
        dest = destinations.single_personal(user, key, h)
        if dest is not None:
            view = destinations.describe(dest, h)
            out[key] = {
                "enabled": dest.enabled,
                "configured": view["configured"],
                "label": spec.label,
                "help": spec.help,
                "user_help": spec.user_help or spec.help,
                "supports_image": spec.supports_image,
                "fields": [_legacy_field_dict(f) for f in view["fields"]],
            }
        else:
            out[key] = {
                "enabled": False,
                "configured": False,
                "label": spec.label,
                "help": spec.help,
                "user_help": spec.user_help or spec.help,
                "supports_image": spec.supports_image,
                "fields": _legacy_fields(key, None, "personal", h),
            }
    return out


class LegacyUserChannel:
    """Single personal destination presented with the old ChannelData methods."""

    def __init__(self, entry: dict, user: str, host_obj=None):
        self.entry = entry
        self.user = user
        self.key = entry["key"]
        self.host = host_obj

    def _destination(self):
        return destinations.single_personal(self.user, self.key, self.host)

    def user_effective(self, user: str) -> dict:
        dest = self._destination()
        if dest is None or dest.owner != user:
            return {}
        settings, _configured, _reason = destinations.resolve(dest, self.host)
        return settings

    def user_record(self, user: str) -> dict:
        dest = self._destination()
        if dest is None or dest.owner != user:
            return {"enabled": False, "values": {}, "secrets": {}}
        return {"enabled": dest.enabled, "values": dict(dest.values),
                "secrets": dict(dest.secrets)}

    def user_view(self, user: str) -> list[dict]:
        dest = self._destination()
        return _legacy_fields(self.key, dest, "personal", self.host)

    def user_configured(self, user: str) -> bool:
        dest = self._destination()
        if dest is None or dest.owner != user:
            return False
        _settings, configured, _reason = destinations.resolve(dest, self.host)
        return configured

    def user_enabled(self, user: str) -> bool:
        dest = self._destination()
        return bool(dest and dest.owner == user and dest.enabled)


def user_channel(entry: dict, user: str, host_obj=None) -> LegacyUserChannel:
    return LegacyUserChannel(entry, user, host_obj)


def update_my_channel(user: str, channel: str, enabled: bool | None = None,
                      values: dict | None = None, clear=(), host_obj=None) -> None:
    destinations.legacy_my_update(user, channel, enabled, values, clear, host_obj)


def user_channels_active(user: str, host_obj=None) -> list[tuple[str, dict]]:
    return [(dest.transport, settings)
            for dest, settings in destinations.active_personal_targets(user, host_obj)]


def users_with_channels(host_obj=None) -> list[str]:
    return destinations.users_with_destinations(host_obj)


def remove_user(user: str, host_obj=None) -> None:
    destinations.remove_owner(user)
    # Keep legacy plugin-data channel files clear during the compatibility window.
    h = host() if host_obj is None else host_obj
    handled: set[str] = set()
    try:
        entries = h.channel_catalog()
    except Exception as e:
        log.warning("[Notify] could not list channels while removing %s: %s: %s",
                    user, type(e).__name__, e)
        entries = []
    for entry in entries:
        plugin_id = entry.get("plugin_id")
        if not plugin_id:
            continue
        handled.add(plugin_id)
        try:
            spec = channel_spec(entry, h)
            from plugins import data as data_mod
            data_mod.ChannelData(plugin_id, spec).remove_user(user)
        except Exception as e:
            log.warning("[Notify] could not clear %s channels for %s: %s: %s",
                        plugin_id, user, type(e).__name__, e)
    try:
        from plugins import data as data_mod
        import json
        root = data_mod.plugin_data_root()
        if root.is_dir():
            for path in root.iterdir():
                if path.name in handled:
                    continue
                channel_file = path / data_mod.CHANNELS_FILE
                if not channel_file.is_file():
                    continue
                with data_mod._lock_for(path.name):
                    data = json.loads(channel_file.read_text(encoding="utf-8"))
                    users_map = data.get("users") if isinstance(data, dict) else None
                    if isinstance(users_map, dict) and users_map.pop(user, None) is not None:
                        data_mod._write_json(channel_file, data)
    except Exception as e:
        log.warning("[Notify] could not clear legacy channel files for %s: %s: %s",
                    user, type(e).__name__, e)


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


def send_destination(dest, n, settings: dict, host_obj=None) -> None:
    """Send one notification through one plugin destination with resolved settings."""
    h = host() if host_obj is None else host_obj
    entry = find_channel(dest.transport, h)
    if entry is None:
        raise ChannelError(f"Unknown channel {dest.transport!r}.")
    loaded = h.active_channel(dest.transport)
    if loaded is None or loaded.channel_send is None:
        raise ChannelError("The channel plugin is not running.")
    spec = channel_spec(entry, h)
    record = record_from_notification(n, keep_image=spec.supports_image)
    h.send_channel_sync(entry["plugin_id"], dest.transport, record, settings)


def send_plugin_channel(channel: str, n, *, user: str | None = None,
                        host_obj=None) -> None:
    """Compatibility send to the single destination for transport/user."""
    h = host() if host_obj is None else host_obj
    if user is None:
        dest = destinations.single_shared(channel, h)
    else:
        dest = destinations.single_personal(user, channel, h)
    if dest is None:
        raise ChannelError("Fill in the channel's settings first.")
    data = destinations._load()
    settings, configured, _reason = destinations.resolve(dest, h, data)
    if not configured:
        raise ChannelError("Fill in the channel's settings first.")
    send_destination(dest, n, settings, h)
