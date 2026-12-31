"""Notification delivery: core built-ins (web push, MQTT) and plugin channels.

Browser web push and the MQTT integration stay core-owned built-in channels in
3.0.  ntfy, Telegram, Discord, webhook and third-party channels are provider
plugins; core resolves their settings and calls the registered send function.
"""

from __future__ import annotations

from spooler_plugin import ChannelError, notification_payload

import config
import diagnostics

from . import channel_settings, destinations

TIMEOUT = 10.0

#: Public webhook/MQTT payload schema version (fields additive within a version).
WEBHOOK_SCHEMA_VERSION = 1


class NotifierError(Exception):
    pass


# ── Generic webhook contract (shared by webhook plugin and core MQTT) ───────

def webhook_payload(n) -> dict:
    """The schema_version-1 field set shared by webhook and MQTT channels."""
    record = channel_settings.record_from_notification(n, keep_image=True)
    return notification_payload(record)


# ── MQTT (publishes through the MQTT integration's connection) ──────────────

def _mqtt_send(n, get=None) -> None:
    del get
    import mqtt_bridge
    try:
        mqtt_bridge.publish_notification(n)
    except mqtt_bridge.NotificationPublishError as e:
        raise NotifierError(str(e)) from None


# ── Web Push (the pre-existing core channel) ────────────────────────────────

def _webpush_send(n, get=None) -> None:
    del get
    from . import push
    import notify
    key = None if n.event == "test" else notify.setting_key(n.event)
    push.send_push_all(n.title, n.body, key=key, printer_id=n.printer_id,
                       owner=(n.only_user or "") or None, audience=n.audience)


# key -> (feature key, config keys that must be set, sender)
CHANNELS = {
    "webpush": ("notify_webpush", (), _webpush_send),
    "mqtt":    ("notify_mqtt",    ("mqtt.url",), _mqtt_send),
}


def is_configured(channel: str) -> bool:
    if channel in CHANNELS:
        _, keys, _ = CHANNELS[channel]
        return all(bool(config.get(k)) for k in keys)
    return channel_settings.channel_configured(channel)


def active_channels() -> list:
    """Active built-in and plugin channels that can deliver."""
    return channel_settings.active_channel_keys()


def send_destination(dest, n, settings: dict | None = None, host_obj=None,
                     get=None) -> None:
    """Send one notification to one resolved destination."""
    if dest.transport == "mqtt":
        _mqtt_send(n, get)
        return
    if dest.transport == "webpush":
        _webpush_send(n, get)
        return
    data = destinations._load()
    resolved = settings
    if resolved is None:
        resolved, configured, _reason = destinations.resolve(dest, host_obj, data)
        if not configured:
            raise NotifierError("Fill in the channel's settings first.")
    try:
        destinations.check_resolved_urls(dest, resolved, host_obj)
    except destinations.DestinationError as e:
        raise NotifierError(str(e)) from None
    try:
        channel_settings.send_destination(dest, n, resolved, host_obj)
    except ChannelError as e:
        raise NotifierError(diagnostics.redact(str(e))) from None


def send(channel: str, n, user: str | None = None, get=None) -> None:
    """Send through every active destination of one transport (or devices for web push)."""
    if channel == "webpush":
        _webpush_send(n, get)
        return
    if channel == "mqtt":
        targets = destinations.active_destinations("mqtt", "", host_obj=None)
        if not targets:
            raise NotifierError("No shared MQTT destination is enabled.")
        _mqtt_send(n, get)
        return
    owner = user or ""
    targets = destinations.active_destinations(channel, owner, host_obj=None)
    if not targets:
        raise NotifierError("Fill in the channel's settings first.")
    errors: list[str] = []
    for dest, settings in targets:
        try:
            send_destination(dest, n, settings, get=get)
        except NotifierError as e:
            errors.append(f"{dest.name}: {e}")
    if errors:
        raise NotifierError("; ".join(errors))
