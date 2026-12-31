"""Discord webhook notification channel provider (bundled)."""

import json
import http.client
import urllib.error
import urllib.parse
import urllib.request
import uuid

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


def _multipart(fields: dict, file_field: str, filename: str, content: bytes,
               content_type: str = "image/jpeg") -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n').encode()
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
             f'filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n').encode()
    body += content + f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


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
    hook = str(settings.get("webhook") or "")
    if not hook:
        raise ChannelError("No Discord webhook address is set.")
    _check_http_url(hook, "The Discord webhook address")
    payload = {"content": (f"**{n.title}**\n{n.body}" if n.body else f"**{n.title}**")[:1900]}
    if n.image:
        body, ctype = _multipart({"payload_json": json.dumps(payload)}, "files[0]",
                                 "snapshot.jpg", n.image)
        _request(hook, body, {"Content-Type": ctype}, "POST")
    else:
        _request(hook, json.dumps(payload).encode(), {"Content-Type": "application/json"}, "POST")


def setup(core):
    core.channels.register(send)
