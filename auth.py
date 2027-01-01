"""
Authentication: sessions, password verification, rate limiting.
"""

import base64
import ipaddress
import json
import logging
import os
import secrets
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from persistence import _atomic_write

try:
    import bcrypt as _bcrypt  # noqa: F401 — availability probe; the import itself is the test
    BCRYPT_AVAILABLE = True
except ImportError:
    BCRYPT_AVAILABLE = False

AUTH_ENABLED    = os.getenv("AUTH_ENABLED", "true").lower() != "false"
SPOOLER_USER    = os.getenv("SPOOLER_USERNAME", "")
SPOOLER_PW_HASH = os.getenv("SPOOLER_PW_HASH", "")
# Set SECURE_COOKIES=true when Spooler is behind a TLS-terminating reverse proxy
# (e.g. Traefik/nginx/Caddy) so the session cookie carries the Secure flag.
SECURE_COOKIES  = os.getenv("SECURE_COOKIES", "false").lower() == "true"

log = logging.getLogger(__name__)

SESSION_COOKIE = "spooler_sid"
SESSION_TTL    = 30 * 24 * 3600  # 30 days
MAX_SESSIONS   = 1000            # oldest sessions are dropped beyond this
MAX_SESSIONS_PER_USER = 50       # per account, so one user cannot evict others

_sessions: dict = {}  # token → {"exp": Unix epoch, "user": username}
# Tokens that ended recently and why, so a late request or WebSocket can say
# "expired", "signed out elsewhere", "password changed" or "account removed".
# In memory only; cleared on restart (an unknown cookie then reads as invalid).
_session_ends: dict[str, tuple[str, float]] = {}
_SESSION_END_LIMIT = 512

# Rate limiting: (client_ip, username) → (attempt_count, window_start_timestamp).
# The client IP is the TCP peer unless TRUSTED_PROXIES names the reverse proxy,
# in which case the X-Forwarded-For client address is used.
_login_attempts: dict = {}
LOGIN_MAX_ATTEMPTS = 10
LOGIN_ADDRESS_MAX_ATTEMPTS = 50   # across all usernames from one address
LOGIN_WINDOW_S     = 300  # 5 minutes


def _trusted_proxy_networks() -> list:
    raw = os.getenv("TRUSTED_PROXIES", "").strip()
    if not raw:
        return []
    networks = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            networks.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            log.warning("[Auth] Ignoring invalid TRUSTED_PROXIES entry %r", part)
    return networks


def is_trusted_proxy(peer: str) -> bool:
    """Whether a direct TCP peer address is one of the admin-configured proxies."""
    networks = _trusted_proxy_networks()
    if not networks:
        return False
    try:
        peer_addr = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return any(peer_addr in network for network in networks)


def client_ip(peer: str, headers) -> str:
    """The caller's IP for rate limiting. X-Forwarded-For is trusted only when
    the direct peer is in the admin-configured TRUSTED_PROXIES list; the
    rightmost address that is not a trusted proxy is the client."""
    if not is_trusted_proxy(peer):
        return peer
    networks = _trusted_proxy_networks()
    getlist = getattr(headers, "getlist", None)
    lines = getlist("x-forwarded-for") if callable(getlist) else [headers.get("x-forwarded-for") or ""]
    forwarded = ",".join(line for line in lines if line)
    for value in reversed([v.strip() for v in forwarded.split(",") if v.strip()]):
        try:
            addr = ipaddress.ip_address(value)
        except ValueError:
            continue
        if any(addr in network for network in networks):
            continue
        return str(addr)
    return peer


def set_auth_file(path: Path) -> None:
    global _AUTH_FILE
    _AUTH_FILE = path

_AUTH_FILE: Path = Path("auth.json")  # overridden by server.py at startup


def _load_auth() -> dict:
    try:
        return json.loads(_AUTH_FILE.read_text())
    except Exception:
        return {}


def _has_password() -> bool:
    if SPOOLER_PW_HASH:
        return True
    return bool(_load_auth().get("pw_hash"))


def _get_pw_hash() -> str:
    return SPOOLER_PW_HASH or _load_auth().get("pw_hash", "")


def _get_username() -> str:
    return SPOOLER_USER or _load_auth().get("username", "admin")


def _save_auth(username: str, pw_hash: str) -> None:
    _atomic_write(_AUTH_FILE, json.dumps({"username": username, "pw_hash": pw_hash}),
                  mode=0o600)  # contains the password hash


# ── Session helpers ────────────────────────────────────────────────────────────

def session_cookie(token: str, *, clear: bool = False, secure: bool = False) -> str:
    """The session cookie header value, with the PWA-friendly attributes."""
    if clear:
        value = f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
    else:
        # SameSite=Lax (not Strict) so an installed PWA keeps its session:
        # Strict withholds the cookie on the PWA's cold-start navigation
        # (icon tap), so "/" 302s to /login even though the session is still
        # valid. Lax still blocks CSRF on cross-site POST/fetch. Max-Age
        # matches the server-side SESSION_TTL so the cookie also survives the
        # OS killing the app in the background.
        value = (f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; "
                 f"Max-Age={SESSION_TTL}")
    if secure:
        value += "; Secure"
    return value


def _parse_sid(cookie_header: str) -> str:
    for part in cookie_header.split(";"):
        name, _, val = part.strip().partition("=")
        if name.strip() == SESSION_COOKIE:
            return val.strip()
    return ""


def _remember_session_end(token: str, reason: str) -> None:
    now = time.time()
    _session_ends[token] = (reason, now)
    if len(_session_ends) > _SESSION_END_LIMIT:
        oldest = sorted(_session_ends.items(), key=lambda item: item[1][1])[: len(_session_ends) - _SESSION_END_LIMIT]
        for old_token, _ in oldest:
            _session_ends.pop(old_token, None)


def session_end_reason(token: str) -> str:
    """Why a session cookie is not valid now, or "" when it is valid or absent.

    A cookie that was never seen on this process reads as "session_invalid":
    after a restart in-memory sessions are gone, so expired and restarted look
    the same and the sign-in note says so.
    """
    if not token:
        return ""
    sess = _sessions.get(token)
    if sess is not None:
        if time.time() <= sess["exp"]:
            if not sess.get("user"):
                return "session_invalid"
            return ""
        _sessions.pop(token, None)
        _remember_session_end(token, "session_expired")
        return "session_expired"
    ended = _session_ends.get(token)
    if ended is not None:
        return ended[0]
    return "session_invalid"


def session_failure(handler) -> str:
    """The reason for an unauthenticated browser request, or "" when none is known."""
    if not AUTH_ENABLED:
        return ""
    return session_end_reason(_parse_sid(handler.headers.get("Cookie", "")))


def unauthorized_body(handler) -> dict:
    """Spooler's 401 body, with a reason code only when a cookie was sent."""
    body: dict = {"error": "Unauthorized"}
    reason = session_failure(handler)
    if reason:
        body["reason"] = reason
    return body


def unauthorized_close_reason(token: str) -> str:
    """The WebSocket close reason (code 1008) saying why a session was refused."""
    reason = session_end_reason(token) if token else ""
    return f"Unauthorized: {reason}" if reason else "Unauthorized"


def login_location(handler, next_path: str = "") -> str:
    """The sign-in address for a redirect, with the way back and a known reason."""
    params: list[str] = []
    if next_path:
        params.append("next=" + urllib.parse.quote(next_path, safe="/"))
    reason = session_failure(handler)
    if reason:
        params.append("reason=" + urllib.parse.quote(reason, safe=""))
    return "/login" + ("?" + "&".join(params) if params else "")


def _validate_session(token: str) -> bool:
    return bool(token) and session_end_reason(token) == ""


def _session_user(token: str) -> str:
    """The username bound to a still-valid session token, or ''."""
    if not _validate_session(token):
        return ""
    return _sessions.get(token, {}).get("user", "")


def _create_session(user: str = "") -> str:
    now = time.time()
    for old in [t for t, s in _sessions.items() if now > s["exp"]]:
        _sessions.pop(old, None)
        _remember_session_end(old, "session_expired")
    owned = [t for t, s in _sessions.items() if s.get("user") == user]
    while len(owned) >= MAX_SESSIONS_PER_USER:
        _sessions.pop(owned.pop(0), None)
    while len(_sessions) >= MAX_SESSIONS:
        _sessions.pop(next(iter(_sessions)), None)
    token = secrets.token_urlsafe(32)
    _sessions[token] = {"exp": now + SESSION_TTL, "user": user}
    return token


def _invalidate_session(token: str, *, reason: str = "signed_out") -> None:
    if _sessions.pop(token, None) is not None:
        _remember_session_end(token, reason)


def user_session_count(user: str) -> int:
    now = time.time()
    return sum(1 for s in list(_sessions.values()) if s.get("user") == user and now <= s["exp"])


def sign_out_other_sessions(user: str, keep_token: str, *, reason: str = "signed_out_elsewhere") -> int:
    """End every session of `user` except `keep_token`. Returns how many ended."""
    gone = [t for t, s in list(_sessions.items()) if s.get("user") == user and t != keep_token]
    for t in gone:
        _sessions.pop(t, None)
        _remember_session_end(t, reason)
    return len(gone)


def _auth_ok(handler) -> bool:
    if not AUTH_ENABLED:
        return True
    token = _parse_sid(handler.headers.get("Cookie", ""))
    return _validate_session(token)


@dataclass(frozen=True)
class CameraReader:
    """Who reads a camera or a print's snapshot (#149): login off ("open"), a
    browser session, an API key sent as the HTTP Basic password ("key"), or
    nobody ("refused", with the status to answer and whether to ask for
    Basic credentials)."""
    kind: str
    key: dict | None = None
    status: int = 0
    challenge: bool = False


def _basic_password(header: str) -> str | None:
    """The password of an `Authorization: Basic …` header, or None when it is
    malformed. The user name is not used."""
    try:
        raw = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    _user, sep, password = raw.partition(":")
    return password if sep and password else None


def camera_reader(handler, *, keys_on: bool) -> CameraReader:
    """Resolve a camera or snapshot read to a reader. Only those two routes
    call this: anywhere else a Basic key is no credential at all.

    A browser session counts as before. Without one, an API key may come as the
    Basic password (Home Assistant's camera can send a user name and password,
    not a bearer header), checked with the key store and its failed-attempt
    guard while API access is on. `keys_on` says whether it is: the caller reads
    the external_api feature, because features imports this module and this
    module must not import it back. A request that brought no credential, or a
    bad one, is asked for Basic credentials; the browser app's own expired
    session is not, so it never pops a password dialog."""
    import api_tokens
    if not AUTH_ENABLED:
        return CameraReader("open")
    cookie = _parse_sid(handler.headers.get("Cookie", ""))
    if _validate_session(cookie):
        return CameraReader("session")
    header = handler.headers.get("Authorization", "") or ""
    if not header:
        return CameraReader("refused", status=401, challenge=not cookie)
    client = client_ip(handler.client_address[0], handler.headers)
    if header[:6].lower() != "basic ":
        return CameraReader("refused", status=401, challenge=True)
    password = _basic_password(header)
    key_id = password or ""
    if api_tokens.is_blocked(client, key_id):
        return CameraReader("refused", status=429)
    if not keys_on:
        return CameraReader("refused", status=401, challenge=True)
    record = api_tokens.verify(password) if password else None
    if record is None:
        if api_tokens.is_address_blocked(client):
            return CameraReader("refused", status=429)
        api_tokens.record_failure(client, key_id)
        return CameraReader("refused", status=401, challenge=True)
    return CameraReader("key", key=record)


def current_user(handler) -> str:
    """The logged-in username for this request, or '' if none is bound (login
    disabled, or a test that bypasses _auth_ok without a real session)."""
    token = _parse_sid(handler.headers.get("Cookie", ""))
    return _session_user(token)


def user_has_permission(user: str, perm: str) -> bool:
    """Authorisation for a resolved user. Login off → everything allowed.
    Under login, an empty identity has no permissions, and otherwise the
    user's role must grant `perm`."""
    if not AUTH_ENABLED:
        return True
    if not user:
        return False
    import users
    return users.has_permission(user, perm)


def user_can_see(user: str, printer_id: str) -> bool:
    """Whether a resolved user may see a printer; login off allows all, and
    under login an empty identity sees none."""
    if not AUTH_ENABLED:
        return True
    if not user:
        return False
    import users
    return users.can_see_printer(user, printer_id)


def user_visible_printer_ids(user: str, all_ids) -> set[str]:
    """The printer ids a resolved user may see; login off allows all, and
    under login an empty identity sees none."""
    if not AUTH_ENABLED:
        return set(all_ids)
    if not user:
        return set()
    import users
    return set(users.visible_printer_ids(user, all_ids))


def has_permission(handler, perm: str) -> bool:
    """Authorisation check for an HTTP request (see user_has_permission)."""
    return user_has_permission(current_user(handler), perm)


def permissions_for_user(user: str) -> set[str]:
    """The permission keys a user holds; login off means all, and under login
    an empty identity has none."""
    import users
    if not AUTH_ENABLED:
        return set(users.PERMISSION_KEYS)
    if not user:
        return set()
    return users.permissions_for(user)


def caller_permissions(handler) -> set[str]:
    """The permission keys the HTTP caller holds."""
    return permissions_for_user(current_user(handler))


# ── Rate limiting ──────────────────────────────────────────────────────────────

def _check_rate_limit(ip: str, username: str) -> bool:
    key = (ip, username)
    now = time.time()
    count, start = _login_attempts.get(key, (0, now))
    if now - start > LOGIN_WINDOW_S:
        _login_attempts[key] = (1, now)
        return True
    if count >= LOGIN_MAX_ATTEMPTS:
        return False
    _login_attempts[key] = (count + 1, start)
    return True


def _reset_rate_limit(ip: str, username: str) -> None:
    _login_attempts.pop((ip, username), None)


def _reserve_address_attempt(ip: str) -> bool:
    """Count an address attempt before the password check; False when blocked.
    A successful login releases its attempt so concurrent attempts cannot
    all slip past the address limit while one password check is running."""
    key = (ip, None)
    now = time.time()
    count, start = _login_attempts.get(key, (0, now))
    if now - start > LOGIN_WINDOW_S:
        count, start = 0, now
    if count >= LOGIN_ADDRESS_MAX_ATTEMPTS:
        _login_attempts[key] = (count, start)
        return False
    _login_attempts[key] = (count + 1, start)
    return True


def _release_address_attempt(ip: str) -> None:
    key = (ip, None)
    now = time.time()
    count, start = _login_attempts.get(key, (0, 0))
    if count <= 0:
        return
    if now - start > LOGIN_WINDOW_S or count <= 1:
        _login_attempts.pop(key, None)
    else:
        _login_attempts[key] = (count - 1, start)


# ── Background cleanup ─────────────────────────────────────────────────────────

async def session_cleanup_loop() -> None:
    import asyncio
    import api_tokens
    while True:
        await asyncio.sleep(3600)
        now = time.time()
        expired = [t for t, s in list(_sessions.items()) if now > s["exp"]]
        for t in expired:
            _sessions.pop(t, None)
            _remember_session_end(t, "session_expired")
        for t, (_, ended_at) in list(_session_ends.items()):
            if now - ended_at > SESSION_TTL:
                _session_ends.pop(t, None)
        old_keys = [key for key, (_, start) in list(_login_attempts.items())
                    if now - start > LOGIN_WINDOW_S * 2]
        for key in old_keys:
            _login_attempts.pop(key, None)
        api_tokens.cleanup_failures()
