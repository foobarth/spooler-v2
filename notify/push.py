"""
Web Push (VAPID) support — key management, subscriptions, and send helpers.
"""

import base64
import binascii
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
import urllib.parse

from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives.asymmetric.ec import (
    EllipticCurvePublicKey, SECP256R1, generate_private_key,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding, PrivateFormat, PublicFormat, NoEncryption,
)

try:
    from pywebpush import webpush, WebPushException
    from py_vapid import Vapid02
    WEBPUSH_AVAILABLE = True
except ImportError:
    WEBPUSH_AVAILABLE = False

import me
from features import is_enabled
from persistence import DATA_DIR, _atomic_write, tighten_private_files

log = logging.getLogger(__name__)

# Contact address sent to push services (RFC 8292 "sub" claim). Set VAPID_CONTACT
# to e.g. mailto:you@example.org if you want push providers to be able to reach you.
VAPID_CONTACT = os.getenv("VAPID_CONTACT", "mailto:admin@example.com")

# Well-known browser push services (no DNS lookup needed) and public HTTPS
# addresses for UnifiedPush and other browser push services. Private, loopback,
# link-local and metadata addresses are refused unless an admin lists the host
# in PUSH_ALLOWED_HOSTS (comma-separated; a leading dot allows subdomains).
PUSH_ENDPOINT_HOSTS = frozenset({
    "fcm.googleapis.com",
    "android.googleapis.com",
    "updates.push.services.mozilla.com",
    "push.services.mozilla.com",
    "web.push.apple.com",
})
PUSH_ENDPOINT_SUFFIXES = (".notify.windows.com", ".push.apple.com",
                          ".push.services.mozilla.com")
PUSH_TIMEOUT_S = 10
MAX_SUBSCRIPTIONS_PER_OWNER = 20
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+={0,2}$")


class PushHostError(ValueError):
    """The endpoint host is not a public push host (or is blocked by policy)."""

    def __init__(self, host: str, message: str):
        super().__init__(message)
        self.host = host

VAPID_FILE          = DATA_DIR / "vapid_keys.json"
PUSH_SUBS_FILE      = DATA_DIR / "push_subscriptions.json"
NOTIF_SETTINGS_FILE = DATA_DIR / "notification_settings.json"
# Per-user event choices: {username: {setting key: bool}}. A user with no entry
# follows the shared notification_settings.json.
NOTIF_PREFS_FILE    = DATA_DIR / "notification_prefs.json"

_vapid: "Vapid02 | None" = None
_vapid_public_key: str = ""
_push_subs: list = []
_lock = threading.Lock()


def init_vapid() -> None:
    global _vapid, _vapid_public_key, _push_subs
    tighten_private_files((VAPID_FILE, PUSH_SUBS_FILE, NOTIF_SETTINGS_FILE,
                           NOTIF_PREFS_FILE))
    if not WEBPUSH_AVAILABLE:
        log.warning("[Push] pywebpush not installed — push notifications disabled")
        return
    try:
        if VAPID_FILE.exists():
            d = json.loads(VAPID_FILE.read_text())
            private_pem    = d["private_pem"]
            _vapid_public_key = d["public_key"]
        else:
            pk = generate_private_key(SECP256R1(), default_backend())
            private_pem = pk.private_bytes(
                Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()
            ).decode()
            pub = pk.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
            _vapid_public_key = base64.urlsafe_b64encode(pub).rstrip(b"=").decode()
            _atomic_write(VAPID_FILE, json.dumps({
                "private_pem": private_pem,
                "public_key":  _vapid_public_key,
            }), mode=0o600)  # contains the VAPID private key
            log.info("[Push] Generated new VAPID key pair")

        # pywebpush 2.x requires a Vapid02 object, not a raw PEM string
        _vapid = Vapid02.from_pem(private_pem.encode())

        if PUSH_SUBS_FILE.exists():
            _push_subs = json.loads(PUSH_SUBS_FILE.read_text())
            _adopt_unowned_by_first_admin()
        log.info(f"[Push] VAPID ready — public key: {_vapid_public_key[:20]}…")
    except Exception as e:
        log.warning(f"[Push] VAPID init failed: {e}")


def get_public_key() -> str:
    return _vapid_public_key


def _save_subs() -> None:
    _atomic_write(PUSH_SUBS_FILE, json.dumps(_push_subs), mode=0o600)


def _allowed_push_host(host: str) -> bool:
    host = host.lower().rstrip(".")
    return (host in PUSH_ENDPOINT_HOSTS
            or any(host.endswith(suffix) for suffix in PUSH_ENDPOINT_SUFFIXES))


def _admin_allowed_push_host(host: str) -> bool:
    for entry in os.getenv("PUSH_ALLOWED_HOSTS", "").split(","):
        entry = entry.strip().lower().rstrip(".")
        if not entry:
            continue
        if entry.startswith(".") and host.endswith(entry):
            return True
        if host == entry:
            return True
    return False


def _check_public_host(host: str) -> None:
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as e:
        raise PushHostError(host, f"Could not resolve push endpoint host {host}") from e
    addresses = [info[4][0] for info in infos if info and info[4]]
    if not addresses:
        raise PushHostError(host, f"Could not resolve push endpoint host {host}")
    for address in addresses:
        try:
            ip = ipaddress.ip_address(str(address).split("%", 1)[0])
        except ValueError as e:
            raise PushHostError(host, f"Push endpoint host {host} has an invalid address") from e
        if not ip.is_global or ip.is_multicast:
            raise PushHostError(
                host, f"Push endpoint host {host} is not a public address")


def _validate_endpoint(endpoint) -> str:
    if not isinstance(endpoint, str) or not endpoint:
        raise ValueError("Missing endpoint")
    if len(endpoint) > 2048:
        raise ValueError("Endpoint is too long")
    try:
        parts = urllib.parse.urlsplit(endpoint)
        port = parts.port
    except ValueError as e:
        raise ValueError("Invalid endpoint URL") from e
    if (parts.scheme != "https" or not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.fragment):
        raise ValueError("Endpoint must be an https Web Push service URL")
    if port not in (None, 443):
        raise ValueError("Endpoint must use the standard HTTPS port")
    host = parts.hostname.lower().rstrip(".")
    if not (_allowed_push_host(host) or _admin_allowed_push_host(host)):
        _check_public_host(host)
    return endpoint


def _decode_b64url(value, what: str) -> bytes:
    if not isinstance(value, str) or not value or not _B64URL_RE.fullmatch(value):
        raise ValueError(f"Invalid {what} key")
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (binascii.Error, ValueError) as e:
        raise ValueError(f"Invalid {what} key") from e


def validate_subscription(sub: dict) -> tuple[str, dict]:
    """A checked (endpoint, keys) pair for a browser push subscription, or
    ValueError. The endpoint must be HTTPS on a public host (or an allowlisted
    host) and the keys valid P-256/auth keys. PushHostError marks a host-only
    refusal (kept, not deleted, when it happens at send time)."""
    if not isinstance(sub, dict):
        raise ValueError("Invalid subscription")
    endpoint = _validate_endpoint(sub.get("endpoint"))
    keys = sub.get("keys")
    if not isinstance(keys, dict):
        raise ValueError("Missing subscription keys")
    p256dh = keys.get("p256dh")
    auth = keys.get("auth")
    point = _decode_b64url(p256dh, "p256dh")
    if len(point) != 65 or point[0] != 4:
        raise ValueError("Invalid p256dh key")
    try:
        EllipticCurvePublicKey.from_encoded_point(SECP256R1(), point)
    except ValueError as e:
        raise ValueError("Invalid p256dh key") from e
    secret = _decode_b64url(auth, "auth")
    if len(secret) != 16:
        raise ValueError("Invalid auth key")
    return endpoint, {"p256dh": p256dh, "auth": auth}


def add_subscription(sub: dict, owner: str = "", device: str = "") -> None:
    """Store a browser's subscription as belonging to `owner` (the signed-in
    user; "" when login is off). Re-subscribing moves it to the new owner.
    `device` ("Chrome on Android" ...) and the time it was first added are kept
    for the user's own device list. Each owner has a cap on stored devices. A
    shared browser may move its device to another account when it sends the
    same subscription keys; different keys for another account are refused."""
    endpoint, keys = validate_subscription(sub)
    owner = owner or ""
    with _lock:
        old: dict = next((s for s in _push_subs if s.get("endpoint") == endpoint), {})
        old_owner = old.get("owner", "")
        if old and old_owner and old_owner != owner and old.get("keys") != keys:
            raise ValueError("This push device is registered to another account.")
        others = [s for s in _push_subs
                  if s.get("endpoint") != endpoint and s.get("owner", "") == owner]
        if len(others) >= MAX_SUBSCRIPTIONS_PER_OWNER:
            raise ValueError(
                f"At most {MAX_SUBSCRIPTIONS_PER_OWNER} push devices; remove one you no longer use.")
        _push_subs[:] = [s for s in _push_subs if s.get("endpoint") != endpoint]
        _push_subs.append({"endpoint": endpoint, "keys": keys, "owner": owner,
                           "device": device or old.get("device", ""),
                           "added": old.get("added") or int(time.time())})
        _save_subs()


def _drop_where(predicate) -> int:
    """Remove matching subscriptions and save; returns how many were removed."""
    with _lock:
        before = len(_push_subs)
        _push_subs[:] = [s for s in _push_subs if not predicate(s)]
        removed = before - len(_push_subs)
        if removed:
            _save_subs()
        return removed


def remove_subscription(endpoint: str, owner: str | None = None) -> None:
    """Forget an endpoint. With `owner`, only that owner's subscription is removed."""
    _drop_where(lambda s: s.get("endpoint") == endpoint
                and (owner is None or s.get("owner", "") == owner))


def remove_device(owner: str, device_id: str) -> bool:
    """Forget one of `owner`'s devices by its stable id; True when one was removed."""
    return _drop_where(
        lambda s: s.get("owner", "") == owner
        and me.device_id(s.get("endpoint", "")) == device_id) > 0


def remove_owner(owner: str) -> None:
    """Forget a deleted user's devices and event choices."""
    _drop_where(lambda s: s.get("owner") == owner)
    prefs = load_notif_prefs()
    if prefs.pop(owner, None) is not None:
        _atomic_write(NOTIF_PREFS_FILE, json.dumps(prefs), mode=0o600)


def adopt_unowned(owner: str) -> None:
    """Subscriptions from before per-user notifications have no owner: give
    them to `owner` (the first admin) so they keep getting what they got."""
    with _lock:
        if owner and any(not s.get("owner") for s in _push_subs):
            for s in _push_subs:
                if not s.get("owner"):
                    s["owner"] = owner
            _save_subs()


def _adopt_unowned_by_first_admin() -> None:
    from auth import AUTH_ENABLED
    if not AUTH_ENABLED:
        return
    import users
    admins = [u for u in users.list_users() if u.get("role") == users.ADMIN_ROLE]
    if admins:
        adopt_unowned(min(admins, key=lambda u: u.get("created") or "")["username"])


def has_subscriptions(owner: str | None = None) -> bool:
    with _lock:
        return any(owner is None or s.get("owner", "") == owner for s in _push_subs)


def load_notif_settings() -> dict:
    try:
        return json.loads(NOTIF_SETTINGS_FILE.read_text()) if NOTIF_SETTINGS_FILE.exists() else {}
    except Exception:
        return {}


def save_notif_settings(s: dict) -> None:
    _atomic_write(NOTIF_SETTINGS_FILE, json.dumps(s), mode=0o600)


def load_notif_prefs() -> dict:
    try:
        d = json.loads(NOTIF_PREFS_FILE.read_text()) if NOTIF_PREFS_FILE.exists() else {}
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def user_event_choices(owner: str) -> dict | None:
    """This user's own {setting key: bool}, or None when they follow the shared settings."""
    own = load_notif_prefs().get(owner)
    return own if isinstance(own, dict) else None


def save_user_event_choices(owner: str, choices: dict | None) -> None:
    """None goes back to following the shared settings."""
    prefs = load_notif_prefs()
    if choices is None:
        prefs.pop(owner, None)
    else:
        prefs[owner] = {str(k): bool(v) for k, v in choices.items()}
    _atomic_write(NOTIF_PREFS_FILE, json.dumps(prefs), mode=0o600)


def user_wants(owner: str, key: str | None, shared: dict | None = None) -> bool:
    """Whether `owner` wants events of setting `key` on their devices. No key
    (a test) is always wanted."""
    if not key:
        return True
    own = user_event_choices(owner) if owner else None
    if own is not None:
        return bool(own.get(key))
    shared = load_notif_settings() if shared is None else shared
    return bool((shared.get(key) or {}).get("enabled"))


def any_user_wants(key: str) -> bool:
    """Someone's own choices switch `key` on (the shared settings are checked separately)."""
    return any(isinstance(c, dict) and c.get(key) for c in load_notif_prefs().values())


def has_matching_push(key: str | None, printer_id: str, shared: dict | None = None) -> bool:
    """Whether a subscribed device's owner wants `key` and may see `printer_id`."""
    with _lock:
        subs = list(_push_subs)
    if not subs:
        return False
    if shared is None:
        shared = load_notif_settings()
    return any(_may_receive(sub.get("owner", ""), key, printer_id, shared)
               for sub in subs)


def send_push_all(title: str, body: str, key: str | None = None, printer_id: str = "",
                  owner: str | None = None, audience: str = "") -> None:
    """Push to every subscribed device whose owner wants setting `key` and may
    see `printer_id`. `owner` limits it to one user's devices (a test, or a
    message for that user); `audience` to users with that permission."""
    if not is_enabled("notify_webpush") or not WEBPUSH_AVAILABLE or _vapid is None or not _push_subs:
        return
    shared = load_notif_settings()
    allowed: dict = {}

    def _allowed(who: str) -> bool:
        if who not in allowed:
            allowed[who] = _may_receive(who, key, printer_id, shared, audience)
        return allowed[who]

    with _lock:
        subs = list(_push_subs)
    dead = []
    for sub in subs:
        who = sub.get("owner", "")
        if owner is not None and who != owner:
            continue
        if not _allowed(who):
            continue
        try:
            endpoint, keys = validate_subscription(sub)
        except PushHostError as e:
            log.warning("[Push] Skipping subscription for host %s (%s); set "
                        "PUSH_ALLOWED_HOSTS to allow it", e.host, e)
            continue
        except ValueError:
            log.warning("[Push] Dropping a stored subscription with an invalid endpoint or keys")
            dead.append(sub)
            continue
        try:
            webpush(
                subscription_info={"endpoint": endpoint, "keys": keys},
                data=json.dumps({"title": title, "body": body}),
                vapid_private_key=_vapid,
                vapid_claims={"sub": VAPID_CONTACT},
                timeout=PUSH_TIMEOUT_S,
            )
        except WebPushException as e:
            # `is not None`: a requests.Response is falsy for 4xx/5xx, so `if e.response` never matched.
            status = getattr(e.response, "status_code", None) if e.response is not None else None
            if status in (404, 410):
                dead.append(sub)
            else:
                log.warning(f"[Push] WebPush error: {e}")
        except Exception as e:
            log.warning(f"[Push] Send error: {e}")
    if dead:
        with _lock:
            for d in dead:
                try:
                    _push_subs.remove(d)
                except ValueError:
                    pass
            _save_subs()


def _may_receive(who: str, key: str | None, printer_id: str, shared: dict, audience: str = "") -> bool:
    if not who:
        # Login is off (or the device predates accounts): the shared settings decide.
        return not key or bool((shared.get(key) or {}).get("enabled"))
    import users
    if users.get_user(who) is None:
        return False                      # deleted account
    if printer_id and not users.can_see_printer(who, printer_id):
        return False
    if audience and not users.has_permission(who, audience):
        return False
    return user_wants(who, key, shared)
