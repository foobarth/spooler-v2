"""#149: Home Assistant reads a camera with an API key as the HTTP Basic
password. Only the camera and snapshot reads take it; a key with `view` (the
read and write scopes) for that printer may, nothing else changes."""

import asyncio
import base64

import httpx
import pytest

import api_tokens
import auth
import features
from httpd import ui_printers as http_ui_printers
import persistence
import state
from httpd import transport
import users

A, B = "a" * 32, "b" * 32
JPEG = b"\xff\xd8" + b"x" * 40 + b"\xff\xd9"


class _FakePrinter:
    def __init__(self, pid):
        self.id = pid
        self.name = pid
        self.printer_type = "cc2"
        self.connected = True
        self.camera_url = "http://192.0.2.10/cam"
        self.status = {}

    def to_dict(self):
        return {"id": self.id, "name": self.name, "printer_type": "cc2",
                "connected": True, "state": "idle", "attrs": {}}


@pytest.fixture(autouse=True)
def world(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    features.set_enabled("external_api", True)
    features.set_enabled("print_snapshot", True)
    api_tokens.reset_failures()
    monkeypatch.setattr(state, "printers", {"p1": _FakePrinter("p1"), "p2": _FakePrinter("p2")})
    # The stream itself is the camera proxy's: here it only says who got through.
    streamed = []

    async def fake_stream(printer):
        path = f"/api/camera/{printer.id}"
        streamed.append(path)
        from api_models import json_response
        return json_response({"streamed": path}, 200)
    monkeypatch.setattr(http_ui_printers, "_stream_camera", fake_stream)
    persistence.append_history({"id": A, "timestamp": "2026-10-06T21:00:00", "printer_id": "p1",
                                "printer_name": "p1", "filename": "a.gcode", "end_state": "complete",
                                "snapshot": True})
    persistence.append_history({"id": B, "timestamp": "2026-10-06T22:00:00", "printer_id": "p2",
                                "printer_name": "p2", "filename": "b.gcode", "end_state": "complete",
                                "snapshot": True})
    persistence.save_snapshot(A, JPEG)
    persistence.save_snapshot(B, JPEG)
    yield streamed
    auth._sessions.clear()
    api_tokens.reset_failures()


def _basic(password, user="spooler"):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def _call(method, path, authorization=None, cookie=None):
    hdrs = {"Content-Length": "0"}
    if authorization is not None:
        hdrs["Authorization"] = authorization
    if cookie:
        hdrs["Cookie"] = f"{auth.SESSION_COOKIE}={cookie}"

    async def go():
        app = transport.create_app()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("10.0.0.9", 1234)),
                base_url="http://test") as c:
            return await c.request(method, path, headers=hdrs)

    r = asyncio.run(go())
    headers = {k.lower(): v for k, v in r.headers.items()}
    return r.status_code, headers, r.content


def _key(scope="read", printers=("p1",)):
    return api_tokens.create("Home Assistant", scope, printers=list(printers) if printers != "*" else "*")[0]


# ── allowed ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("scope", ["read", "write"])
def test_a_view_key_reads_its_printers_camera(world, scope):
    key = _key(scope)
    status, _, _ = _call("GET", "/api/camera/p1", _basic(key))
    assert status == 200 and world == ["/api/camera/p1"]


def test_the_user_name_is_not_what_counts(world):
    assert _call("GET", "/api/camera/p1", _basic(_key(), user="anything"))[0] == 200


def test_a_view_key_reads_a_snapshot_of_its_printer(world):
    status, _, payload = _call("GET", f"/api/snapshot/{A}", _basic(_key()))
    assert status == 200 and payload == JPEG


def test_the_key_is_marked_as_used(world):
    key = _key()
    _call("GET", "/api/camera/p1", _basic(key))
    assert api_tokens.list_tokens()[0]["last_used"] is not None


# ── refused ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("scope", ["upload", "print.start", "requests"])
def test_a_key_without_view_is_refused(world, scope):
    printers = ("p1",)
    key = api_tokens.create("slicer", scope, printers=list(printers))[0]
    assert _call("GET", "/api/camera/p1", _basic(key))[0] == 403
    assert _call("GET", f"/api/snapshot/{A}", _basic(key))[0] == 403
    assert world == []


def test_another_printers_camera_is_not_found(world):
    key = _key(printers=("p1",))
    assert _call("GET", "/api/camera/p2", _basic(key))[0] == 404
    assert _call("GET", f"/api/snapshot/{B}", _basic(key))[0] == 404
    assert world == []


def test_a_revoked_key_is_refused_at_once(world):
    key, record = api_tokens.create("Home Assistant", "read", printers=["p1"])
    assert _call("GET", "/api/camera/p1", _basic(key))[0] == 200
    api_tokens.revoke(record["id"], manage_all=True)
    status, headers, _ = _call("GET", "/api/camera/p1", _basic(key))
    assert status == 401 and headers["www-authenticate"] == 'Basic realm="Spooler"'


def test_a_key_whose_owner_no_longer_exists_is_refused(world):
    key, _record = api_tokens.create("Home Assistant", "read", printers=["p1"], owner="ghost")
    status, headers, _ = _call("GET", "/api/camera/p1", _basic(key))
    assert status == 401 and headers["www-authenticate"] == 'Basic realm="Spooler"'
    assert world == []


@pytest.mark.parametrize("authorization", [
    "Basic not-base64!!",
    "Basic " + base64.b64encode(b"no colon here").decode(),
    "Basic " + base64.b64encode(b"spooler:spl_wrong").decode(),
    "Basic ",
    "Bearer spl_whatever",
])
def test_a_bad_or_malformed_credential_is_refused_with_a_basic_challenge(world, authorization):
    status, headers, _ = _call("GET", "/api/camera/p1", authorization)
    assert status == 401 and headers["www-authenticate"] == 'Basic realm="Spooler"'
    assert world == []


def test_no_credential_at_all_gets_the_basic_challenge(world):
    status, headers, _ = _call("GET", "/api/camera/p1")
    assert status == 401 and headers["www-authenticate"] == 'Basic realm="Spooler"'


def test_wrong_keys_count_toward_their_own_lock_out(world):
    for _ in range(api_tokens.MAX_FAILURES):
        _call("GET", "/api/camera/p1", _basic("spl_wrong"))
    assert _call("GET", "/api/camera/p1", _basic("spl_wrong"))[0] == 429
    assert _call("GET", "/api/camera/p1", _basic(_key()))[0] == 200


def test_the_key_does_not_read_the_camera_when_api_access_is_off(world):
    key = _key()
    features.set_enabled("external_api", False)
    assert _call("GET", "/api/camera/p1", _basic(key))[0] == 401


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/printers"),
    ("GET", "/api/history"),
    ("GET", "/api/external/v1/history"),
    ("GET", "/"),
    ("POST", "/api/printers/p1/pause"),
])
def test_a_basic_key_reaches_nothing_but_the_camera(world, method, path):
    status, _, _ = _call(method, path, _basic(_key(printers="*")))
    assert status in (302, 401)


# ── unchanged ────────────────────────────────────────────────────────────────

def test_a_browser_session_still_reads_the_camera(world):
    sid = auth._create_session("admin") if users.get_user("admin") else None
    if sid is None:
        users.create_user("pat", "secret1", "admin")
        sid = auth._create_session("pat")
    status, headers, _ = _call("GET", "/api/camera/p1", cookie=sid)
    assert status == 200 and "WWW-Authenticate" not in headers


def test_an_expired_session_gets_no_basic_challenge(world):
    # the browser app sends its cookie: a dialog asking for a password would be wrong there
    status, headers, _ = _call("GET", "/api/camera/p1", cookie="expired")
    assert status == 401 and "WWW-Authenticate" not in headers


def test_with_login_off_the_camera_stays_open(world, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    assert _call("GET", "/api/camera/p1")[0] == 200


def test_auth_does_not_import_features():
    """features imports auth (for AUTH_ENABLED); auth must not import features
    back. The HTTP layer says whether API access is on (#149)."""
    import ast
    import pathlib
    tree = ast.parse(pathlib.Path(auth.__file__).read_text())
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    assert "features" not in imported
