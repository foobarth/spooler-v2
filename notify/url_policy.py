"""Outbound URL policy for notification destinations.

Private and LAN addresses stay allowed by default so ntfy and Home Assistant
on the local network keep working. An admin can switch them off for ordinary
users with `notify.allow_local_urls`; shared destinations and admins' own
destinations stay allowed. Link-local/metadata, multicast and unspecified
addresses are never allowed.
"""

from __future__ import annotations

import ipaddress
import socket
import urllib.parse

import config
import users

SETTING = "notify.allow_local_urls"


class UrlPolicyError(ValueError):
    """A notification address that the outbound URL policy refuses."""


def _resolve(host: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = []
    for info in infos:
        try:
            addresses.append(ipaddress.ip_address(info[4][0]))
        except (IndexError, ValueError):
            continue
    return addresses


def _is_admin_owner(owner: str) -> bool:
    return not owner or users.has_permission(owner, "settings.manage")


def _is_always_blocked(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return address.is_link_local or address.is_multicast or address.is_unspecified


def check_url(url: str, owner: str) -> None:
    """Raise UrlPolicyError when `url` is not allowed for a destination owned by `owner`."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return
    if parsed.scheme.lower() not in ("http", "https"):
        return
    host = parsed.hostname
    if not host:
        return
    try:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    except ValueError:
        return
    try:
        addresses = _resolve(host, port)
    except (socket.gaierror, UnicodeError, OSError):
        # A name that does not resolve now cannot connect; it is checked again
        # when the notification is actually sent.
        return
    allow_local = _is_admin_owner(owner) or bool(config.get(SETTING))
    for address in addresses:
        if _is_always_blocked(address):
            raise UrlPolicyError(
                "Notification addresses cannot point at a link-local, multicast "
                "or unspecified address.")
        if not allow_local and not address.is_global:
            raise UrlPolicyError(
                "An admin has turned off private and local network addresses for "
                "personal notification destinations.")


def check_value(value: object, owner: str) -> None:
    """Check a destination field value when it looks like an http(s) URL."""
    if isinstance(value, str) and value.lower().startswith(("http://", "https://")):
        check_url(value, owner)
