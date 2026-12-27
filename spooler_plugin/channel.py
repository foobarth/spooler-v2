"""Notification channel provider contract (plugin API version 1).

A channel plugin owns how to deliver a notification to one external service;
the core owns selection, recipients, preferences, consent, rate limits,
templates, image capture and delivery scheduling. The types here are plain
standard-library records so a channel plugin imports only ``spooler_plugin``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: The schema version of the generic webhook/MQTT notification payload.
WEBHOOK_SCHEMA_VERSION = 1


class ChannelError(Exception):
    """An expected, user-readable delivery failure (network down, rejected
    credentials, invalid destination).  Never include a secret in the message."""


@dataclass(frozen=True)
class ChannelNotification:
    """One immutable notification target handed to a channel provider."""

    id: str = ""
    timestamp: str = ""
    time: str = ""
    event: str = ""
    printer_id: str = ""
    printer_name: str = ""
    title: str = ""
    body: str = ""
    priority: str = "default"
    image: bytes | None = None
    audience: str = ""
    only_user: str = ""
    plugin_id: str = ""
    template: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    #: Derived from the event: a test action calls the same provider with
    #: event == "test".
    is_test: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "is_test", self.event == "test")


def notification_payload(n: ChannelNotification) -> dict[str, Any]:
    """The schema_version-1 JSON payload shared by webhook and MQTT channels.

    Fields may be added within a schema version; they are never removed,
    renamed or retyped.
    """
    payload: dict[str, Any] = {
        "schema_version": WEBHOOK_SCHEMA_VERSION,
        "id": n.id,
        "timestamp": n.timestamp,
        "event": n.event,
        "printer_id": n.printer_id,
        "printer": n.printer_name,
        "title": n.title,
        "body": n.body,
        "priority": n.priority,
        "time": n.time,
        "has_image": bool(n.image),
        "plugin_id": n.plugin_id,
    }
    details = dict(n.details) if isinstance(n.details, dict) else {}
    if n.plugin_id:
        details["plugin_id"] = n.plugin_id
        details["template"] = n.template
        payload["details"] = details
    elif details:
        payload["details"] = details
    return payload
