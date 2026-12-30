"""Mattermost incoming webhook notification channel provider (bundled).

Incoming webhooks take JSON only, no file uploads, so this channel sends text
(https://developers.mattermost.com/integrate/webhooks/incoming/).
"""

import json
import http.client
import urllib.error
import urllib.parse
import urllib.request

from spooler_plugin import ChannelError, ChannelNotification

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
