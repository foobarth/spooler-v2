"""Outbound HTTP helpers that refuse cross-origin redirects.

urllib's default redirect handler copies request headers (Authorization,
X-Api-Key, ...) to any redirected host. These helpers follow same-origin
redirects only and refuse a different origin before anything is sent there.
"""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request


_DEFAULT_PORTS = {"http": 80, "https": 443}


class RedirectRefused(urllib.error.URLError):
    """The server redirected to another origin; Spooler refuses to follow it."""


def _origin(url: str) -> tuple[str, str, int | None] | None:
    try:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if not scheme or not host:
        return None
    if port is None:
        port = _DEFAULT_PORTS.get(scheme)
    return scheme, host, port


def _redirect_message(newurl: str) -> str:
    origin = _origin(newurl)
    if origin is None:
        return "The server redirects to another address. Use that address instead."
    scheme, host, port = origin
    default = _DEFAULT_PORTS.get(scheme)
    shown = f"{scheme}://{host}"
    if port is not None and port != default:
        shown += f":{port}"
    return f"The server redirects to another address ({shown}). Use that address instead."


class SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = _origin(req.full_url)
        new = _origin(newurl)
        if old is None or new is None or old != new:
            raise RedirectRefused(_redirect_message(newurl))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def build_opener(*handlers):
    """urllib opener that allows only same-origin redirects."""
    return urllib.request.build_opener(SameOriginRedirectHandler, *handlers)


_opener = build_opener()


def install_default_opener() -> None:
    """Make urllib.request.urlopen use the same-origin redirect policy."""
    urllib.request.install_opener(build_opener())


def urlopen(req, timeout: float | None = None):
    """Open a request with the same-origin redirect policy."""
    if timeout is None:
        return _opener.open(req)
    return _opener.open(req, timeout=timeout)
