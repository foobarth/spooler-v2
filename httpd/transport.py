"""ASGI transport for Spooler (#184).

One FastAPI app serves the HTTP/HTTPS ports natively: auth/public/health,
static/SPA pages, config.js, the external API, OctoPrint/Moonraker hosts, the
UI REST routers, proxies and the same-origin WebSocket. The old standalone
WebSocket ports remain for the #186 compatibility window (removed in 3.1).
Creating the app has no side effects.
"""

from __future__ import annotations

import asyncio
import collections
import json
import logging
import mimetypes
import os
import posixpath
import socket
import ssl
import subprocess
import threading
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.routing import Route

import auth
import diagnostics
from httpd import common as http_common
from httpd import external_api as http_external_api
from httpd import moonraker as http_moonraker
from httpd import ui_admin as http_ui_admin
from httpd import ui_forensics as http_ui_forensics
from httpd import ui_printers as http_ui_printers
from httpd import ui_queue as http_ui_queue
from httpd import ui_reports as http_ui_reports
import moonraker_host
import persistence
import spaghetti
import users
from api_models import ErrorResponse
from notify.push import WEBPUSH_AVAILABLE, get_public_key
from spoolman import spoolman_ui_url

log = logging.getLogger(__name__)

MAX_BODY = 16 * 1024  # auth/setup JSON only takes a few fields
FORCE_HTTPS = os.getenv("FORCE_HTTPS", "false").lower() == "true"
HTTPS_PORT = int(os.getenv("HTTPS_PORT", "8443"))
HTTP_PORT = int(os.getenv("HTTP_PORT", "8080"))

CERT_FILE = persistence.DATA_DIR / "cert.pem"
KEY_FILE = persistence.DATA_DIR / "key.pem"

# Tests and production both use the same auth predicate.
_auth_ok = auth._auth_ok

_WEB_OPEN = ("/login", "/login.html", "/icon.svg", "/favicon.ico", "/sw.js", "/manifest.json",
             "/icon-192.png", "/icon-512.png")

_NOT_BUILT_HTML = (
    "<!doctype html><meta charset=utf-8><title>Spooler: the interface is not built</title>"
    "<body style='font:16px/1.5 system-ui;max-width:40rem;margin:3rem auto;padding:0 1rem'>"
    "<h1>The interface is not built yet</h1>"
    "<p>Spooler's pages are built from <code>web/</code>. The Docker image has them built. "
    "From a checkout, run <code>scripts/install-web.sh</code> to download the build of the latest release, "
    "or <code>cd web &amp;&amp; npm ci &amp;&amp; npm run build</code>, then reload this page.</p>")


def _web_built() -> bool:
    return (http_common.WEB_BUILD_DIR / "index.html").is_file()


def _web_is_open(raw_path: str) -> bool:
    """Decided on the normalised path, so ../ can't walk from an open path to a closed one."""
    path = posixpath.normpath(urllib.parse.unquote(raw_path.split("?")[0]))
    return path in _WEB_OPEN or path.startswith("/_app/")


def _web_target(raw_path: str) -> Path | None:
    """The build's file for a path: the file itself, or a prerendered page
    (/me is me.html). None when it is neither, or would leave the build."""
    root = http_common.WEB_BUILD_DIR.resolve()
    rel = urllib.parse.unquote(raw_path.split("?")[0]).strip("/")
    if not rel:
        return root / "index.html"
    for candidate in (root / rel, root / f"{rel}.html", root / rel / "index.html"):
        c = candidate.resolve()
        if c.is_relative_to(root) and c.is_file():
            return c
    return None


def _response_json(data: Any, status: int = 200, *, headers: dict[str, str] | None = None,
                   cors: bool = False) -> Response:
    body = json.dumps(data).encode()
    hdrs = {"Content-Type": "application/json", "Content-Length": str(len(body))}
    if cors:
        hdrs["Access-Control-Allow-Origin"] = "*"
    if headers:
        hdrs.update(headers)
    return Response(content=body, status_code=status, headers=hdrs)


def _record_error(status: int, method: str, path: str) -> None:
    if status >= 500:
        diagnostics.record("http", str(status), f"{method} {path.split('?', 1)[0]}")


def _content_type(filename: str) -> str:
    ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    if ctype.startswith("text/") or ctype in ("application/javascript", "application/json",
                                              "image/svg+xml"):
        ctype += "; charset=utf-8"
    return ctype


def _stream_file(path: Path):
    with open(path, "rb") as f:
        while chunk := f.read(64 * 1024):
            yield chunk


def _file_response(path: Path, *, immutable: bool = False, cache_control: str | None = None,
                   status: int = 200, content_type: str | None = None) -> Response:
    if not path.exists():
        return Response(status_code=404, content=b"Not Found", media_type="text/plain")
    headers = {
        "Content-Type": content_type or _content_type(path.name),
        "Content-Length": str(path.stat().st_size),
        "Cache-Control": cache_control or (
            "public, max-age=31536000, immutable" if immutable else "no-cache"),
    }
    return StreamingResponse(_stream_file(path), status_code=status, headers=headers)


def _redirect(location: str, status: int = 302) -> Response:
    return Response(status_code=status, headers={"Location": location})


def _serve_web(raw_path: str) -> Response:
    root = http_common.WEB_BUILD_DIR.resolve()
    target = _web_target(raw_path) or root / "index.html"
    immutable = target.relative_to(root).parts[:2] == ("_app", "immutable")
    return _file_response(target, immutable=immutable)


def _serve_not_built() -> Response:
    body = _NOT_BUILT_HTML.encode()
    return Response(content=body, status_code=503, headers={
        "Content-Type": "text/html; charset=utf-8",
        "Content-Length": str(len(body)),
        "Cache-Control": "no-cache",
    })


def _secure_connection(scheme: str, headers, peer: str) -> bool:
    if scheme in ("https", "wss"):
        return True
    proto = (headers.get("x-forwarded-proto") or "").split(",")[-1].strip().lower()
    return proto == "https" and auth.is_trusted_proxy(peer)


def _is_https(request: Request) -> bool:
    if bool(getattr(request, "_is_https", False)):
        return True
    client = request.scope.get("client")
    peer = client[0] if client else ""
    return _secure_connection(request.url.scheme, request.headers, peer)


def _safe_host_header(host_header: str) -> tuple[str, int | None] | None:
    if not host_header or any(c in host_header for c in "/\\?#@ \t\r\n"):
        return None
    try:
        parsed = urllib.parse.urlsplit(f"//{host_header}")
        hostname = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        return None
    if not hostname or (port is not None and not 1 <= port <= 65535):
        return None
    if ":" in hostname:
        import ipaddress
        try:
            ipaddress.IPv6Address(hostname)
        except ValueError:
            return None
    elif not all(c.isalnum() or c in ".-" for c in hostname):
        return None
    return hostname, port


def _https_redirect_location(request: Request) -> str | None:
    host_header = request.headers.get("host") or ""
    parsed = _safe_host_header(host_header)
    if parsed is None:
        return None
    hostname, port = parsed
    if port == HTTP_PORT:
        shown = f"[{hostname}]" if ":" in hostname else hostname
        host = f"{shown}:{HTTPS_PORT}" if HTTPS_PORT != 443 else shown
    else:
        host = host_header
    query = request.url.query
    return f"https://{host}{request.url.path}" + (f"?{query}" if query else "")


def _frame_ancestors() -> list[str]:
    """Origins allowed to frame Spooler, from FRAME_ANCESTORS (comma-separated)."""
    allowed: list[str] = []
    for raw in os.getenv("FRAME_ANCESTORS", "").split(","):
        origin = raw.strip().rstrip("/")
        if not origin:
            continue
        try:
            parsed = urllib.parse.urlsplit(origin)
            _ = parsed.port
        except ValueError:
            parsed = None
        if (parsed is None or parsed.scheme not in ("http", "https")
                or not parsed.netloc or parsed.username is not None
                or parsed.password is not None or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment or any(c.isspace() for c in origin)):
            log.warning("[HTTP] Ignoring invalid FRAME_ANCESTORS entry %r", origin[:100])
            continue
        allowed.append(origin)
    return allowed


def _apply_security_headers(request: Request, response: Response) -> Response:
    headers = response.headers
    headers.setdefault("X-Content-Type-Options", "nosniff")
    ancestors = _frame_ancestors()
    if ancestors:
        headers.setdefault("Content-Security-Policy",
                           "frame-ancestors " + " ".join(ancestors))
    else:
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'")
    headers.setdefault("Referrer-Policy", "no-referrer")
    path = request.url.path
    if path in ("/login", "/login/"):
        headers["Cache-Control"] = "no-store"
    elif path.startswith("/api/"):
        headers.setdefault("Cache-Control", "no-store")
    if FORCE_HTTPS and _is_https(request):
        headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response


def _client_ip(request: Request) -> str:
    client = request.scope.get("client")
    peer = client[0] if client else ""
    return auth.client_ip(peer, request.headers)


def _json_body(raw: bytes) -> dict:
    body = json.loads(raw or b"{}")
    if not isinstance(body, dict):
        raise ValueError
    return body


async def _json_request(request: Request) -> tuple[dict | None, Response | None]:
    raw, error = await http_common.read_limited_body(request, MAX_BODY)
    if error == "too_large":
        return None, _response_json({"error": "Request body too large"}, 413)
    if error is not None:
        return None, _response_json({"error": "Invalid Content-Length"}, 400)
    try:
        return _json_body(raw or b""), None
    except Exception:
        return None, _response_json({"error": "Bad request"}, 400)


def _text_field(body: dict, key: str) -> str | None:
    value = body.get(key, "")
    return value if isinstance(value, str) else None


# ── auth and public native routes ──────────────────────────────────────────

def _auth_status(request: Request) -> Response:
    users_error: str | None = None
    try:
        has_users = users.any_users()
    except users.UsersFileError as e:
        has_users = None
        users_error = str(e)
    resp: dict[str, object] = {"setup_required": False if users_error else not has_users}
    if users_error and auth.AUTH_ENABLED:
        resp["users_error"] = users_error
        return _response_json(resp)
    if _auth_ok(request):
        resp["spoolman_url"] = spoolman_ui_url()
        user = auth.current_user(request)
        resp["user"] = user
        if auth.AUTH_ENABLED and user:
            resp["permissions"] = sorted(users.permissions_for(user))
            u = users.get_user(user)
            resp["role"] = u["role"] if u else ""
        else:
            resp["permissions"] = list(users.PERMISSION_KEYS)
            resp["role"] = users.ADMIN_ROLE
    if users_error:
        resp["users_error"] = users_error
    return _response_json(resp)


async def _login(request: Request) -> Response:
    body, error = await _json_request(request)
    if error is not None:
        return error
    assert body is not None
    username = _text_field(body, "username")
    password = _text_field(body, "password")
    if username is None or password is None:
        return _response_json({"error": "Bad request"}, 400)
    ip = _client_ip(request)
    if not auth._reserve_address_attempt(ip):
        return _response_json({"error": "Too many login attempts, try again later"}, 429)
    if not auth._check_rate_limit(ip, username):
        auth._release_address_attempt(ip)
        return _response_json({"error": "Too many login attempts, try again later"}, 429)
    try:
        ok = auth.AUTH_ENABLED and await asyncio.to_thread(users.authenticate, username, password)
    except users.UsersFileError as e:
        auth._release_address_attempt(ip)
        return _response_json({"error": str(e)}, 503)
    if not ok:
        return _response_json({"error": "Invalid credentials"}, 401)
    auth._reset_rate_limit(ip, username)
    auth._release_address_attempt(ip)
    token = auth._create_session(username)
    return _response_json({"ok": True}, headers={
        "Set-Cookie": auth.session_cookie(token, secure=_is_https(request) or auth.SECURE_COOKIES)})


async def _logout(request: Request) -> Response:
    token = auth._parse_sid(request.headers.get("Cookie", ""))
    auth._invalidate_session(token)
    body = b"{}"
    return Response(content=body, status_code=200, headers={
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
        "Set-Cookie": auth.session_cookie("", clear=True,
                                          secure=_is_https(request) or auth.SECURE_COOKIES),
    })


async def _setup(request: Request) -> Response:
    try:
        has_users = await asyncio.to_thread(users.any_users)
    except users.UsersFileError as e:
        return _response_json({"error": str(e)}, 503)
    if has_users:
        return _response_json({"error": "Already configured"}, 403)
    if not auth.BCRYPT_AVAILABLE:
        return _response_json({"error": "bcrypt not installed on server"}, 500)
    body, error = await _json_request(request)
    if error is not None:
        return error
    assert body is not None
    raw_username = _text_field(body, "username")
    password = _text_field(body, "password")
    if raw_username is None or password is None:
        return _response_json({"error": "Bad request"}, 400)
    username = raw_username.strip()
    if not username or not password:
        return _response_json({"error": "Username and password are required"}, 400)
    if len(password) < 8:
        return _response_json({"error": "Password must be at least 8 characters"}, 400)
    try:
        await asyncio.to_thread(users.create_first_admin, username, password)
    except users.AlreadyConfigured:
        return _response_json({"error": "Already configured"}, 403)
    except users.UsersFileError as e:
        return _response_json({"error": str(e)}, 503)
    except ValueError as e:
        return _response_json({"error": str(e)}, 400)
    except Exception as e:
        return _response_json({"error": str(e)}, 500)
    token = auth._create_session(username)
    log.info(f"[Auth] Initial password set for user '{username}'")
    return _response_json({"ok": True}, headers={
        "Set-Cookie": auth.session_cookie(token, secure=_is_https(request) or auth.SECURE_COOKIES)})


async def _change_password(request: Request) -> Response:
    if not _auth_ok(request):
        return _response_json(auth.unauthorized_body(request), 401)
    if not auth.BCRYPT_AVAILABLE:
        return _response_json({"error": "bcrypt not installed on server"}, 500)
    ip = _client_ip(request)
    username = auth.current_user(request)
    if not username:
        return _response_json({"error": "Not signed in"}, 401)
    if not auth._reserve_address_attempt(ip):
        return _response_json({"error": "Too many attempts, try again later"}, 429)
    if not auth._check_rate_limit(ip, username):
        auth._release_address_attempt(ip)
        return _response_json({"error": "Too many attempts, try again later"}, 429)
    body, error = await _json_request(request)
    if error is not None:
        return error
    assert body is not None
    password = _text_field(body, "password")
    if password is None:
        return _response_json({"error": "Bad request"}, 400)
    if len(password) < 8:
        return _response_json({"error": "Password must be at least 8 characters"}, 400)
    current = _text_field(body, "current_password")
    if not current:
        return _response_json({"error": "Current password is required"}, 400)
    if not await asyncio.to_thread(users.authenticate, username, current):
        return _response_json({"error": "Current password is incorrect"}, 400)
    auth._reset_rate_limit(ip, username)
    auth._release_address_attempt(ip)
    try:
        await asyncio.to_thread(users.set_password, username, password)
    except users.UsersFileError as e:
        return _response_json({"error": str(e)}, 503)
    except ValueError as e:
        return _response_json({"error": str(e)}, 400)
    except Exception as e:
        return _response_json({"error": str(e)}, 500)
    auth.sign_out_other_sessions(username, auth._parse_sid(request.headers.get("Cookie", "")),
                                 reason="password_changed")
    log.info(f"[Auth] Password changed for user '{username}'")
    return _response_json({"ok": True})


def _health() -> Response:
    return _response_json({
        "status": "ok",
        "version": persistence.current_version(),
    })


def ensure_ssl_cert() -> bool:
    if CERT_FILE.exists() and KEY_FILE.exists():
        return True
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
    except Exception:
        local_ip = "127.0.0.1"
    try:
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048",
                "-keyout", str(KEY_FILE), "-out", str(CERT_FILE),
                "-days", "3650", "-nodes",
                "-subj", "/CN=spooler.local",
                "-addext", f"subjectAltName=IP:{local_ip},IP:127.0.0.1,DNS:localhost",
            ],
            check=True,
            capture_output=True,
        )
        log.info(f"[SSL] Certificate generated (IP: {local_ip})")
        return True
    except Exception as e:
        log.warning(f"[SSL] Could not generate certificate: {e}")
        return False


def _cert_pem() -> Response:
    path = CERT_FILE
    data = path.read_bytes() if path.exists() else b""
    return Response(content=data, status_code=200, headers={
        "Content-Type": "application/x-pem-file",
        "Content-Disposition": 'attachment; filename="spooler-cert.pem"',
        "Content-Length": str(len(data)),
    })


def _config_js() -> Response:
    ws_port = int(os.getenv("WS_PORT", "8765"))
    wss_port = int(os.getenv("WSS_PORT", "8766"))
    ws_host = os.getenv("WS_HOST", "")
    body = (
        f"window.SPOOLER_WS_PORT  = {ws_port};\n"
        f"window.SPOOLER_WSS_PORT = {wss_port};\n"
        f"window.SPOOLER_WS_HOST  = {json.dumps(ws_host)};\n"
    ).encode()
    return Response(content=body, status_code=200, headers={
        "Content-Type": "application/javascript",
        "Content-Length": str(len(body)),
        "Cache-Control": "no-cache",
    })


def _push_public_key() -> Response:
    if WEBPUSH_AVAILABLE and get_public_key():
        return _response_json({"publicKey": get_public_key()})
    return _response_json({"error": "Web Push not available"}, 503)


def _spaghetti_image(token: str) -> Response:
    jpeg = spaghetti.take_image(token)
    if jpeg is None:
        return _response_json({"error": "Not found"}, 404)
    return Response(content=jpeg, status_code=200, headers={
        "Content-Type": "image/jpeg",
        "Content-Length": str(len(jpeg)),
        "Cache-Control": "no-store",
    })


def _ask_page():
    from features import is_enabled

    if not is_enabled("print_requests"):
        return _response_json({"error": "Not found"}, 404)
    page = http_ui_queue.ask_page_file()
    if page is None:
        return _response_json({"error": "Not found"}, 404)
    data = page.read_bytes()
    return Response(content=data, status_code=200, headers={
        "Content-Type": "text/html; charset=utf-8",
        "Content-Length": str(len(data)),
        "Cache-Control": "no-cache",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    })


def _public_request(token: str) -> Response:
    from features import is_enabled
    import print_requests

    if not is_enabled("print_requests"):
        return _response_json({"error": "Not found"}, 404, cors=True)
    view = print_requests.public_view(token)
    if view is None:
        return _response_json({"error": "No such request"}, 404, cors=True)
    return _response_json(view, cors=True)


# ── static/SPA native routing ──────────────────────────────────────────────

def _raw_path(scope: Mapping[str, Any]) -> str:
    raw = scope.get("raw_path")
    if isinstance(raw, (bytes, bytearray)):
        path = bytes(raw).decode("latin-1")
    else:
        path = str(scope.get("path") or "/")
    query = scope.get("query_string") or b""
    if query:
        path += "?" + bytes(query).decode("latin-1")
    return path


def _native_static(request: Request, raw_path: str) -> Response | None:
    """The native static/SPA surface.

    Returns None when the path belongs to an API, Spoolman proxy or slicer host
    route; matching routers handle it before this fallback runs."""
    bare, _, query = raw_path.partition("?")
    path = bare

    if bare == "/new" or bare.startswith("/new/"):
        # One leading slash, and no backslash that URL parsing treats as one, so
        # /new//example.com and /new/\example.com stay here.
        target = "/" + bare[len("/new"):].lstrip("/\\") + (f"?{query}" if query else "")
        return _redirect(target, 301)

    if path in ("/login", "/login.html"):
        return _serve_web(raw_path) if _web_built() else _serve_not_built()

    if path in ("/manifest.json", "/icon.svg", "/sw.js", "/favicon.ico",
                "/icon-192.png", "/icon-512.png"):
        if _web_built() and _web_target(path):
            return _serve_web(raw_path)
        static = http_common.WEB_STATIC_DIR / path.lstrip("/")
        if static.is_file():
            return _file_response(static)
        return Response(status_code=404, content=b"Not Found", media_type="text/plain")

    if path.startswith("/api/"):
        return None
    if path.startswith("/octoprint/") or path.startswith(moonraker_host.PATHS):
        return None

    if _web_built() and not _auth_ok(request):
        if _web_is_open(raw_path):
            return _serve_web(raw_path)
        return _redirect(auth.login_location(request, raw_path))
    if not _auth_ok(request):
        return _redirect(auth.login_location(request))

    if bare == "/old" or bare.startswith("/old/"):
        rel = bare[len("/old"):].lstrip("/\\")  # never //host or /\host, see /new above
        rel = "" if rel in ("index.html", "style.css") or rel.startswith("app-") else rel
        return _redirect("/" + rel + (f"?{query}" if query else ""), 301)

    if _web_built() and bare != "/" and _web_target(bare):
        return _serve_web(raw_path)

    if path in ("/spoolman", "/spoolman/") or path.startswith("/spoolman/"):
        return None

    if (http_ui_printers.proxy_spoolman_enabled()
            and "text/html" in request.headers.get("Accept", "")
            and raw_path not in ("/", "")
            and not Path(bare).suffix):
        return None

    if bare in ("/", "/index.html"):
        return _serve_web(raw_path) if _web_built() else _serve_not_built()
    if _web_built() and not Path(bare).suffix:
        return _serve_web(raw_path)
    if not _web_built() and not Path(bare).suffix:
        return _serve_not_built()

    path_part = raw_path.lstrip("/").split("?")[0] or "index.html"
    if path_part == "changelog.json":
        return _file_response(persistence.CHANGELOG_FILE)
    if http_ui_printers.proxy_spoolman_enabled() and Path(path_part).suffix:
        return None
    return Response(status_code=404, content=b"Not Found", media_type="text/plain")


# ── native fallback and unknown paths ──────────────────────────────────────

def _unknown_response(request: Request, raw_path: str) -> Response:
    if not _auth_ok(request):
        if raw_path.split("?", 1)[0].startswith("/api/"):
            return _response_json(auth.unauthorized_body(request), 401)
        return _redirect(auth.login_location(request))
    return _response_json({"error": "Not found"}, 404)


async def _fallback(request: Request) -> Response:
    """Native static/SPA pages and proxies, then the unknown-path answer."""
    method = request.method.upper()
    raw_path = _raw_path(request.scope)
    if method in ("GET", "HEAD"):
        response = await asyncio.to_thread(_native_static, request, raw_path)
        if response is None and method == "GET":
            if not _auth_ok(request):
                if not raw_path.split("?", 1)[0].startswith("/api/"):
                    response = _redirect(auth.login_location(request, raw_path))
            else:
                response = await http_ui_printers.proxy_ui_fallback(request, raw_path)
        if response is not None:
            if method == "HEAD":
                headers = dict(response.headers)
                headers["Content-Length"] = headers.get("Content-Length", "0")
                return Response(status_code=response.status_code, headers=headers)
            return response
    return _unknown_response(request, raw_path)


# ── WebSocket native routes ────────────────────────────────────────────────

class _StarletteWebSocket:
    """Keeps ws_handler's existing connection protocol over ASGI."""

    def __init__(self, websocket: WebSocket):
        self._ws = websocket
        self._spooler_user = ""

    @property
    def request_headers(self) -> Headers:
        return self._ws.headers

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        message = await self._ws.receive()
        if message["type"] == "websocket.disconnect":
            raise StopAsyncIteration
        if message.get("text") is not None:
            return message["text"]
        return (message.get("bytes") or b"").decode("utf-8", "replace")

    async def send(self, data: str) -> None:
        if isinstance(data, bytes):
            await self._ws.send_bytes(data)
        else:
            await self._ws.send_text(data)

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        await self._ws.close(code, reason)


async def _ws_endpoint(websocket: WebSocket) -> None:
    from httpd.ws_handler import browser_handler
    if websocket.url.path == "/":
        client = websocket.client.host if websocket.client else ""
        warn_legacy_ws_client(client, surface="path /", code="legacy_ws_path")
    await websocket.accept()
    await browser_handler(_StarletteWebSocket(websocket))


# ── legacy old WebSocket ports (#186) ──────────────────────────────────────

_legacy_ws_warned: collections.OrderedDict[tuple[str, str], None] = collections.OrderedDict()
_legacy_ws_lock = threading.Lock()
_LEGACY_WS_WARNED_LIMIT = 1024


def reset_legacy_ws_warnings() -> None:
    """Test helper: forget which old-port clients have already warned."""
    with _legacy_ws_lock:
        _legacy_ws_warned.clear()


def warn_legacy_ws_client(client: str, *, surface: str = "port",
                          code: str = "legacy_ws_port") -> None:
    """Log and record a deprecated WebSocket surface once per client, with the release."""
    key = (surface, client)
    with _legacy_ws_lock:
        if key in _legacy_ws_warned:
            return
        _legacy_ws_warned[key] = None
        while len(_legacy_ws_warned) > _LEGACY_WS_WARNED_LIMIT:
            _legacy_ws_warned.popitem(last=False)
    log.warning("[WS] Old WebSocket %s used by %s; removed in 3.1. Use /ws instead.",
                surface, client)
    diagnostics.record("http", code,
                       f"old WebSocket {surface} used by {client}, removed in 3.1")


async def legacy_browser_handler(websocket: Any) -> None:
    """The 8765/8766 listener's handler: same protocol, with the #186 warning."""
    from httpd.ws_handler import browser_handler
    address = getattr(websocket, "remote_address", None)
    client = str(address[0]) if isinstance(address, (tuple, list)) and address else str(address)
    warn_legacy_ws_client(client)
    await browser_handler(websocket)


# ── app factory ────────────────────────────────────────────────────────────

# Token-authenticated programs (and public token URLs) may call from another
# origin; the browser UI and login routes share Spooler's own origin rule.
_ORIGIN_EXEMPT_PREFIXES = ("/api/external", "/api/public", "/api/spaghetti-image",
                           "/octoprint", "/server", "/printer")


def _origin_exempt(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix + "/")
               for prefix in _ORIGIN_EXEMPT_PREFIXES)


def create_app() -> FastAPI:
    app = FastAPI(
        title="Spooler API",
        version="3.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        openapi_tags=[
            {"name": "external", "description": "External API v1 (/api/external/v1)"},
            {"name": "octoprint", "description": "OctoPrint upload routes for slicers"},
            {"name": "moonraker", "description": "Moonraker host routes for OrcaSlicer"},
            {"name": "printers", "description": "UI API: visible printers and driver types"},
            {"name": "control", "description": "UI API: advanced-control log and idle guard"},
            {"name": "camera", "description": "UI API: camera streams, snapshots and thumbnails"},
            {"name": "proxy", "description": "UI proxy: Spoolman API and UI"},
            {"name": "queue", "description": "UI API: print queue, planned starts and uploads"},
            {"name": "requests", "description": "UI API: print requests, board and files"},
            {"name": "history", "description": "UI API: print history, CSV and export"},
            {"name": "stats", "description": "UI API: print statistics"},
            {"name": "ledger", "description": "UI API: Spoolman filament ledger"},
            {"name": "spoolman", "description": "UI API: Spoolman catalogue lookup and import"},
            {"name": "account", "description": "UI API: Me, onboarding, features and login status"},
            {"name": "notifications", "description": "UI API: notifications, push and own channels"},
            {"name": "users", "description": "UI API: users and roles"},
            {"name": "tokens", "description": "UI API: external API keys"},
            {"name": "plugins", "description": "UI API: plugins, settings and plugin UI"},
            {"name": "settings", "description": "UI API: integrations, update notice and dataset labels"},
            {"name": "service", "description": "UI API: service logbook and reminders"},
            {"name": "backup", "description": "UI API: backups and restore"},
            {"name": "diagnostics", "description": "UI API: diagnostics and storage inventory"},
            {"name": "forensics", "description": "UI API: forensics sessions and diagnostic captures"},
        ],
    )

    @app.middleware("http")
    async def _origin_and_cors(request: Request, call_next):
        path = request.url.path
        if not _origin_exempt(path) and not http_common.origin_allowed(request.headers):
            origin = str(request.headers.get("origin") or "")[:200]
            log.warning("[HTTP] Refused a cross-origin %s %s from %s: it is not this "
                        "Spooler's address. Behind a proxy, pass the Host header on, or "
                        "add the address to WS_ALLOWED_ORIGINS.", request.method, path, origin)
            return _apply_security_headers(
                request, _response_json({"error": "Origin not allowed"}, 403))
        if FORCE_HTTPS and not _is_https(request):
            location = _https_redirect_location(request)
            if location is None:
                return _apply_security_headers(
                    request, _response_json({"error": "Invalid Host header"}, 400))
            return _apply_security_headers(
                request, Response(status_code=308, headers={"Location": location}))
        if request.method == "OPTIONS":
            headers = {
                "Access-Control-Allow-Methods": "GET, POST, PATCH, DELETE, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, Authorization",
            }
            if not http_ui_printers.is_spoolman_proxy_path(request.url.path):
                headers["Access-Control-Allow-Origin"] = "*"
            return _apply_security_headers(
                request, Response(status_code=200, headers=headers))
        response = await call_next(request)
        if (request.url.path.startswith("/api/external/")
                and "access-control-allow-origin" not in response.headers):
            response.headers["Access-Control-Allow-Origin"] = "*"
        _apply_security_headers(request, response)
        if response.status_code >= 500:
            _record_error(response.status_code, request.method, request.url.path)
        return response

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception(request: Request, exc: StarletteHTTPException):
        detail = exc.detail if isinstance(exc.detail, str) else "Bad request"
        return _response_json({"error": detail}, exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _validation_exception(request: Request, exc: RequestValidationError):
        return _response_json({"error": "Bad request"}, 400)

    @app.exception_handler(users.UsersFileError)
    async def _users_file_error(request: Request, exc: users.UsersFileError):
        return _response_json({"error": str(exc)}, 503)

    @app.exception_handler(Exception)
    async def _unhandled_exception(request: Request, exc: Exception):
        log.error("[HTTP] %s %s failed: %s: %s", request.method,
                  request.url.path, type(exc).__name__, diagnostics.redact(str(exc)))
        _record_error(500, request.method, request.url.path)
        return _apply_security_headers(
            request, _response_json({"error": "Internal server error"}, 500))

    app.add_api_route("/api/health", lambda: _health(), methods=["GET"])
    app.add_api_route("/api/auth-status", _auth_status, methods=["GET"])
    app.add_api_route("/api/login", _login, methods=["POST"])
    app.add_api_route("/api/logout", _logout, methods=["POST"])
    app.add_api_route("/api/setup", _setup, methods=["POST"])
    app.add_api_route("/api/change-password", _change_password, methods=["POST"])
    app.add_api_route("/api/push-public-key", lambda: _push_public_key(), methods=["GET"])
    app.add_api_route("/api/spaghetti-image/{token}", lambda token: _spaghetti_image(token),
                      methods=["GET"], responses={"default": {"model": ErrorResponse}})
    app.add_api_route("/api/public/requests/{token}", lambda token: _public_request(token),
                      methods=["GET"], responses={"default": {"model": ErrorResponse}})
    app.add_api_route("/ask", lambda: _ask_page(), methods=["GET"])
    app.add_api_route("/ask.html", lambda: _ask_page(), methods=["GET"])
    app.add_api_route("/config.js", lambda: _config_js(), methods=["GET"])
    app.add_api_route("/cert.pem", lambda: _cert_pem(), methods=["GET"])

    app.add_api_websocket_route("/ws", _ws_endpoint)
    app.add_api_websocket_route("/", _ws_endpoint)

    app.include_router(http_external_api.router)
    app.include_router(http_external_api.octoprint_router)
    app.include_router(http_moonraker.router)
    app.include_router(http_ui_printers.router)
    app.include_router(http_ui_queue.router)
    app.include_router(http_ui_reports.router)
    app.include_router(http_ui_admin.router)
    app.include_router(http_ui_forensics.router)

    app.router.routes.append(Route(
        "/{full_path:path}", _fallback, include_in_schema=False,
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]))
    return app


def ssl_context(cert_file: Path, key_file: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert_file), str(key_file))
    return ctx
