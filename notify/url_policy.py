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

_LOCAL_NETWORKS = tuple(ipaddress.ip_network(net) for net in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
    "100.64.0.0/10", "127.0.0.0/8", "fc00::/7", "::1/128",
))
_METADATA_ADDRESSES = frozenset({
    ipaddress.ip_address("100.100.100.200"),
    ipaddress.ip_address("fd00:ec2::254"),
})


class UrlPolicyError(ValueError):
    """A notification address that the outbound URL policy refuses."""


def _resolve(host: str, port: int) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    # Blocking DNS lookup: callers run in a worker thread (request to_thread
    # or the notification worker), never on the event loop.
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


def _unmap(address: ipaddress.IPv4Address | ipaddress.IPv6Address):
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _is_always_blocked(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    address = _unmap(address)
    return (address.is_link_local or address.is_multicast
            or address.is_unspecified or address in _METADATA_ADDRESSES)


def _is_local(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    address = _unmap(address)
    return any(address in network for network in _LOCAL_NETWORKS
               if network.version == address.version)


def check_url(url: str, owner: str) -> None:
    """Raise UrlPolicyError when `url` is not allowed for a destination owned by `owner`."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError as e:
        raise UrlPolicyError(f"Notification address is not valid: {e}") from None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return
    host = parsed.hostname
    if not host:
        raise UrlPolicyError("Notification address must include a host name.")
    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        raise UrlPolicyError("Notification address has an invalid port.") from None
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
                "or metadata address.")
        if not allow_local and _is_local(address):
            raise UrlPolicyError(
                "An admin has turned off private and local network addresses for "
                "personal notification destinations.")


def check_value(value: object, owner: str) -> None:
    """Check a destination field value when it looks like an http(s) URL."""
    if not isinstance(value, str):
        return
    text = value.strip()
    if text.lower().startswith(("http://", "https://")):
        check_url(text, owner)
