"""Mattermost incoming webhook notification channel provider (bundled).

Incoming webhooks take JSON only, no file uploads, so this channel sends text
(https://developers.mattermost.com/integrate/webhooks/incoming/).
"""

import json
import http.client
import urllib.error
import urllib.parse
import urllib.request

from spooler_plugin import ChannelError, ChannelNotification, ResponseTooLarge, read_bounded

TIMEOUT = 10.0
MAX_RESPONSE_BYTES = 256 * 1024


def _redirect_error(req, newurl: str) -> str:
    def port_of(parts):
        port = parts.port
        default = 80 if parts.scheme == "http" else 443 if parts.scheme == "https" else None
        return None if port is None or port == default else port

    try:
        old = urllib.parse.urlsplit(req.full_url)
        new = urllib.parse.urlsplit(newurl)
        old_port, new_port = port_of(old), port_of(new)
    except ValueError:
        return "The server redirects to another address. Use that address instead."
    old_host, new_host = old.hostname or "", new.hostname or ""

    def host_only(host, port):
        if ":" in host:
            host = f"[{host}]"
        return f"{host}:{port}" if port is not None else host

    if old_host == new_host:
        if old_port == new_port:
            if new.scheme and new.scheme != old.scheme:
                return f"The server redirects to {new.scheme}. Use the {new.scheme} address instead."
            return "The server redirects to another path. Use the address it redirects to instead."
        scheme = new.scheme or old.scheme or "https"
        if new.scheme and new.scheme != old.scheme:
            if new_port is not None:
                return f"The server redirects to {scheme} on port {new_port}. Use that address instead."
            return f"The server redirects to {scheme} on its default port. Use that address instead."
        if new_port is not None:
            return f"The server redirects to port {new_port}. Use that address instead."
        return f"The server redirects to the default {scheme} port. Use that address instead."
    host = host_only(new_host, new_port)
    if not host:
        return "The server redirects to another address. Use that address instead."
    scheme = new.scheme or old.scheme or "https"
    return f"The server redirects to a different host ({scheme}://{host}). Use that address instead."


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ChannelError(_redirect_error(req, newurl))


def _open(req, timeout):
    return urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout)


def _request(url: str, data: bytes | None = None, headers: dict | None = None,
             method: str | None = None) -> bytes:
    headers = dict(headers or {})
    if not any(k.lower() == "user-agent" for k in headers):
        headers["User-Agent"] = "Spooler"
    try:
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with _open(req, TIMEOUT) as r:
            return read_bounded(r, MAX_RESPONSE_BYTES, timeout=TIMEOUT)
    except ResponseTooLarge:
        raise ChannelError("The service sent a response that is too large.") from None
    except TimeoutError:
        raise ChannelError("The service took too long to answer.") from None
    except (http.client.InvalidURL, ValueError):
        raise ChannelError("The service address or token is not valid (check for unsupported characters).") from None
    except urllib.error.HTTPError as e:
        raise ChannelError(f"The service answered HTTP {e.code}.") from None
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise ChannelError(f"Could not reach the service: {reason}") from None


def _check_hook(value: str) -> str:
    if any(ch.isspace() or ord(ch) < 32 for ch in value or ""):
        raise ChannelError("The Mattermost webhook address must not contain spaces or control characters.")
    try:
        parsed = urllib.parse.urlparse(value)
    except ValueError:
        raise ChannelError("The Mattermost webhook address must be a full http(s):// address.") from None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ChannelError("The Mattermost webhook address must be a full http(s):// address.")
    # The address of the channel's own page is easy to copy by mistake.
    if not parsed.path.partition("/hooks/")[2].strip("/"):
        raise ChannelError("That is not a Mattermost incoming webhook: its address ends in /hooks/ and a key.")
    return value


def send(n: ChannelNotification, settings: dict) -> None:
    hook = str(settings.get("webhook") or "")
    if not hook:
        raise ChannelError("No Mattermost webhook address is set.")
    _check_hook(hook)
    text = f"**{n.title}**\n{n.body}" if n.body else f"**{n.title}**"
    _request(hook, json.dumps({"text": text[:4000]}).encode(),
             {"Content-Type": "application/json"}, "POST")


def setup(core):
    core.channels.register(send)
