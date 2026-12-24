"""
Compatibility stdlib request handler for routes not yet moved to typed FastAPI
handlers.

All UI ``/api/`` REST groups, the external API, OctoPrint/Moonraker hosts,
auth/public routes, WebSockets and static frontend pages now live in native
ASGI/FastAPI handlers. This handler remains only as the streaming fallback
dispatcher for unknown paths (and the legacy old-port compatibility window);
it answers unknown ``/api/`` paths with Spooler's authenticated JSON 404.
"""

import json
import logging
import socket
import subprocess
from http.server import SimpleHTTPRequestHandler

import auth
import diagnostics
import http_common
from auth import SECURE_COOKIES, _auth_ok
from persistence import DATA_DIR

log = logging.getLogger(__name__)

CERT_FILE = DATA_DIR / "cert.pem"
KEY_FILE  = DATA_DIR / "key.pem"

MAX_BODY = 100 * 1024 * 1024  # 100 MB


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


class SPHandler(SimpleHTTPRequestHandler):
    """The compatibility fallback (unknown paths only)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(http_common.WEB_BUILD_DIR), **kwargs)

    def log_message(self, fmt, *args):
        pass  # silence access log

    def _record_server_error(self, status: int) -> None:
        """A 5xx is a boundary worth keeping in the diagnostics records; the
        query string is dropped because it can carry a token."""
        if status < 500:
            return
        method = getattr(self, "command", "") or "-"
        path = getattr(self, "path", "").split("?", 1)[0]
        diagnostics.record("http", str(status), f"{method} {path}")

    def _check_auth(self) -> bool:
        if _auth_ok(self):
            return True
        if self.path.startswith("/api/"):
            self._json({"error": "Unauthorized"}, 401)
        else:
            self.send_response(302)
            self.send_header("Location", "/login")
            self.end_headers()
        return False

    def _session_cookie(self, token: str, clear: bool = False) -> str:
        is_secure = SECURE_COOKIES or getattr(self.server, "_is_https", False)
        return auth.session_cookie(token, clear=clear, secure=is_secure)

    def _not_found(self):
        if not self._check_auth():
            return
        self._json({"error": "Not found"}, 404)

    def do_GET(self):
        self._not_found()

    def do_POST(self):
        self._not_found()

    def do_PATCH(self):
        self._not_found()

    def do_DELETE(self):
        self._not_found()

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    def _json(self, data, code: int = 200):
        log.debug("[HTTP] %s %s -> %s", self.command, self.path.split("?")[0], code)
        self._record_server_error(code)
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if getattr(self, "_cors", False):
            self.send_header("Access-Control-Allow-Origin", "*")  # token-only API: no cookies involved
        self.end_headers()
        self.wfile.write(body)
