"""Generic JSON webhook notification channel provider (bundled)."""

import json
import http.client
import urllib.error
import urllib.parse
import urllib.request

from spooler_plugin import ChannelError, ChannelNotification, notification_payload

TIMEOUT = 10.0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ChannelError(f"The address has moved to {newurl}. Use that address instead.")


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
            return r.read()
    except (http.client.InvalidURL, ValueError):
        raise ChannelError("The service address or token is not valid (check for unsupported characters).") from None
    except urllib.error.HTTPError as e:
        raise ChannelError(f"The service answered HTTP {e.code}.") from None
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise ChannelError(f"Could not reach the service: {reason}") from None


def _check_http_url(value: str, what: str) -> str:
    if any(ch.isspace() or ord(ch) < 32 for ch in value or ""):
        raise ChannelError(f"{what} must not contain spaces or control characters.")
    try:
        parsed = urllib.parse.urlparse(value or "")
    except ValueError:
        raise ChannelError(f"{what} must be a full http(s):// address.") from None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ChannelError(f"{what} must be a full http(s):// address.")
    return value


def send(n: ChannelNotification, settings: dict) -> None:
    url = str(settings.get("url") or "")
    if not url:
        raise ChannelError("No webhook address is set.")
    _check_http_url(url, "The webhook address")
    _request(url, json.dumps(notification_payload(n)).encode(),
             {"Content-Type": "application/json"}, "POST")


def setup(core):
    core.channels.register(send)
