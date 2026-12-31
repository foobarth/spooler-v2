"""ASGI transport (#184): native auth/public/health/static/config.js routes,
unknown-path fallback, proxies, same-origin WebSockets and the old-port
warnings."""

import asyncio
import importlib.util
import inspect
import json
import time
from pathlib import Path

import httpx
import pytest

import auth
import diagnostics
from httpd import ui_printers as http_ui_printers
import persistence
import state
from httpd import transport
import users


@pytest.fixture
def app():
    return transport.create_app()


@pytest.fixture
async def client(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as c:
        yield c


def _cookie(response) -> str:
    raw = response.headers["set-cookie"]
    return raw.split("spooler_sid=", 1)[1].split(";", 1)[0]


# ── native health, public and auth routes ──────────────────────────────────

async def test_health_reports_liveness_and_version_only_without_auth(client, monkeypatch):
    class Fake:
        id, name, printer_type, connected = "p1", "Bench", "cc1", True

    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(state, "printers", {"p1": Fake()})
    r = await client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": persistence.current_version()}


async def test_native_route_500_is_recorded_without_the_query_string(app, monkeypatch):
    def boom():
        raise RuntimeError("nope")
    monkeypatch.setattr(transport, "_health", boom)
    diagnostics.clear_records()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                                 base_url="http://test") as c:
        r = await c.get("/api/health?token=secret-value-not-logged")
    assert r.status_code == 500 and r.json() == {"error": "Internal server error"}
    got = [x for x in diagnostics.recent_records() if x["subsystem"] == "http"]
    assert got and got[-1]["message"] == "GET /api/health"


async def test_setup_creates_the_first_admin_and_signs_in(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    try:
        r = await client.post("/api/setup", json={"username": "boss", "password": "secret12"})
        assert r.status_code == 200 and r.json() == {"ok": True}
        cookie = r.headers["set-cookie"]
        assert "spooler_sid=" in cookie and "HttpOnly" in cookie and "Max-Age=" in cookie
        assert (await client.post("/api/setup", json={"username": "x", "password": "secret12"})).status_code == 403
        # setup is the first user; now login works and logout clears the cookie.
        r2 = await client.post("/api/login", json={"username": "boss", "password": "secret12"})
        assert r2.status_code == 200 and r2.json() == {"ok": True}
        tok = _cookie(r2)
        assert auth._session_user(tok) == "boss"
        r3 = await client.post("/api/logout", headers={"Cookie": f"spooler_sid={tok}"})
        assert r3.status_code == 200 and r3.json() == {}
        assert "Max-Age=0" in r3.headers["set-cookie"]
        assert auth._session_user(tok) == ""
    finally:
        auth._sessions.clear()


async def test_a_racing_setup_cannot_create_a_second_admin(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    # Simulate the stale pre-check a concurrent/slow setup request sees.
    monkeypatch.setattr(users, "any_users", lambda: False)
    r = await client.post("/api/setup", json={"username": "evil", "password": "secret12"})
    assert r.status_code == 403
    assert users.get_user("evil") is None
    assert [u["username"] for u in users.list_users()] == ["boss"]


@pytest.mark.parametrize("raw", [
    "{not json",
    "[]",
    json.dumps({"users": [], "roles": {}}),
])
async def test_a_broken_users_file_blocks_setup_and_login_without_overwriting(client, monkeypatch, raw):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    auth._login_attempts.clear()
    path = persistence.DATA_DIR / "users.json"
    path.write_text(raw)
    r = await client.get("/api/auth-status")
    assert r.status_code == 200
    body = r.json()
    assert body["setup_required"] is False
    assert "users file" in body["users_error"].lower()
    r2 = await client.post("/api/setup", json={"username": "boss", "password": "secret12"})
    assert r2.status_code == 503
    assert "users file" in r2.json()["error"].lower()
    r3 = await client.post("/api/login", json={"username": "boss", "password": "secret12"})
    assert r3.status_code == 503
    assert "users file" in r3.json()["error"].lower()
    assert path.read_text() == raw


async def test_an_unreadable_users_file_blocks_setup_and_login(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    auth._login_attempts.clear()
    path = persistence.DATA_DIR / "users.json"
    path.write_text(json.dumps({"users": {}, "roles": {}}))
    real_read = Path.read_text

    def deny(self, *args, **kwargs):
        if self == path:
            raise PermissionError(13, "Permission denied", str(path))
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny)
    r = await client.get("/api/auth-status")
    assert r.status_code == 200 and r.json()["setup_required"] is False
    assert "users_error" in r.json()
    assert (await client.post("/api/setup", json={"username": "boss", "password": "secret12"})).status_code == 503
    assert (await client.post("/api/login", json={"username": "boss", "password": "secret12"})).status_code == 503
    assert real_read(path) == json.dumps({"users": {}, "roles": {}})


async def test_login_off_ignores_a_broken_users_file(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    auth._sessions.clear()
    path = persistence.DATA_DIR / "users.json"
    path.write_text("{broken")
    r = await client.get("/api/me")
    assert r.status_code == 200
    assert r.json()["permissions"]
    r2 = await client.get("/api/auth-status")
    assert r2.status_code == 200
    status = r2.json()
    assert status["spoolman_url"] and status["permissions"] and status["role"] == users.ADMIN_ROLE
    assert path.read_text() == "{broken"


async def test_setup_still_works_when_the_users_file_is_missing(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    auth._login_attempts.clear()
    path = persistence.DATA_DIR / "users.json"
    path.unlink(missing_ok=True)
    r = await client.post("/api/setup", json={"username": "boss", "password": "secret12"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert path.exists()


async def test_security_headers_on_api_and_https_only(app, client, monkeypatch):
    r = await client.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"
    assert "strict-transport-security" not in r.headers

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="https://test") as https:
        r = await https.get("/api/health")
        assert "strict-transport-security" not in r.headers
        monkeypatch.setattr(transport, "FORCE_HTTPS", True)
        r = await https.get("/api/health")
        assert r.headers["strict-transport-security"] == "max-age=31536000"

    monkeypatch.setenv("FRAME_ANCESTORS", "http://homeassistant.local:8123, https://homepage.example/")
    r = await client.get("/api/health")
    assert r.headers["content-security-policy"] == (
        "frame-ancestors http://homeassistant.local:8123 https://homepage.example")
    assert "x-frame-options" not in r.headers
    monkeypatch.setenv("FRAME_ANCESTORS", "javascript:alert(1), http://ok.example")
    r = await client.get("/api/health")
    assert r.headers["content-security-policy"] == "frame-ancestors http://ok.example"
    monkeypatch.delenv("FRAME_ANCESTORS", raising=False)

    monkeypatch.setattr(transport, "FORCE_HTTPS", False)
    monkeypatch.setattr(transport.users, "any_users",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test") as raw:
        r = await raw.get("/api/auth-status")
    assert r.status_code == 500 and r.headers["x-content-type-options"] == "nosniff"


async def test_force_https_redirects_http_requests(client, monkeypatch):
    monkeypatch.setattr(transport, "FORCE_HTTPS", True)
    r = await client.get("/api/health?x=1", headers={"Host": "spooler.example:8080"})
    assert r.status_code == 308
    assert r.headers["location"] == "https://spooler.example:8443/api/health?x=1"
    assert r.headers["x-content-type-options"] == "nosniff"

    monkeypatch.setenv("TRUSTED_PROXIES", "127.0.0.1")
    r = await client.get("/api/health", headers={
        "Host": "spooler.example", "X-Forwarded-Proto": "https"})
    assert r.status_code == 200
    r = await client.get("/api/health", headers={"Host": "evil.example/path"})
    assert r.status_code == 400
    r = await client.get("/api/health", headers={
        "Host": "spooler.example", "Origin": "https://evil.example"})
    assert r.status_code == 403


async def test_native_auth_body_limit_answers_413(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    r = await client.post("/api/login", content=b"x",
                          headers={"Content-Length": str(transport.MAX_BODY + 1)})
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}


async def test_native_auth_body_limit_is_small_and_applies_to_chunked_bodies(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    too_big = 16 * 1024 + 1
    r = await client.post("/api/login", content=b"x" * too_big)
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}

    async def big():
        yield b"x" * too_big

    r = await client.post("/api/login", content=big())
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}
    r = await client.post("/api/setup", content=big())
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}


async def test_native_auth_rejects_non_string_fields(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    r = await client.post("/api/login", json={"username": None, "password": "secret12"})
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}


async def test_login_rejects_bad_credentials_and_is_rate_limited(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    auth._login_attempts.clear()
    try:
        r = await client.post("/api/login", json={"username": "boss", "password": "wrong"})
        assert r.status_code == 401 and r.json() == {"error": "Invalid credentials"}
        auth._login_attempts[("127.0.0.1", "boss")] = (auth.LOGIN_MAX_ATTEMPTS, time.time())
        r2 = await client.post("/api/login", json={"username": "boss", "password": "secret12"})
        assert r2.status_code == 429
    finally:
        auth._login_attempts.clear()


async def test_login_rate_limit_is_per_username_and_does_not_reset_others(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    users.create_user("kid", "secret12", "viewer")
    auth._login_attempts.clear()
    try:
        for _ in range(auth.LOGIN_MAX_ATTEMPTS):
            r = await client.post("/api/login", json={"username": "boss", "password": "wrong"})
            assert r.status_code == 401
        r = await client.post("/api/login", json={"username": "kid", "password": "secret12"})
        assert r.status_code == 200
        r = await client.post("/api/login", json={"username": "boss", "password": "secret12"})
        assert r.status_code == 429
    finally:
        auth._login_attempts.clear()


async def test_login_address_limit_stops_many_usernames(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    auth._login_attempts.clear()
    try:
        for i in range(auth.LOGIN_ADDRESS_MAX_ATTEMPTS):
            r = await client.post("/api/login",
                                  json={"username": f"ghost{i}", "password": "wrongpass"})
            assert r.status_code == 401
        assert len(auth._login_attempts) <= auth.LOGIN_ADDRESS_MAX_ATTEMPTS + 1
        r = await client.post("/api/login",
                              json={"username": "boss", "password": "secret12"})
        assert r.status_code == 429
    finally:
        auth._login_attempts.clear()


async def test_trusted_proxy_uses_forwarded_client_ip_for_rate_limits(client, app, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    auth._login_attempts.clear()
    try:
        monkeypatch.setenv("TRUSTED_PROXIES", "127.0.0.1")
        for _ in range(auth.LOGIN_MAX_ATTEMPTS):
            r = await client.post("/api/login", headers={"X-Forwarded-For": "10.0.0.1"},
                                  json={"username": "boss", "password": "wrong"})
            assert r.status_code == 401
        r = await client.post("/api/login", headers={"X-Forwarded-For": "10.0.0.1"},
                              json={"username": "boss", "password": "secret12"})
        assert r.status_code == 429
        r = await client.post("/api/login", headers={"X-Forwarded-For": "10.0.0.2"},
                              json={"username": "boss", "password": "secret12"})
        assert r.status_code == 200

        # A peer that is not a trusted proxy cannot choose its client IP.
        auth._login_attempts.clear()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("10.0.0.9", 1234)),
                base_url="http://test") as other:
            for _ in range(auth.LOGIN_MAX_ATTEMPTS):
                r = await other.post("/api/login", headers={"X-Forwarded-For": "10.0.0.1"},
                                     json={"username": "boss", "password": "wrong"})
                assert r.status_code == 401
            r = await other.post("/api/login", headers={"X-Forwarded-For": "10.0.0.2"},
                                 json={"username": "boss", "password": "secret12"})
            assert r.status_code == 429
    finally:
        auth._login_attempts.clear()


async def test_auth_status_reports_the_session_and_permissions(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    users.create_user("kid", "secret12", "viewer")
    auth._sessions.clear()
    try:
        r = await client.get("/api/auth-status")
        assert r.status_code == 200 and r.json()["setup_required"] is False
        assert "user" not in r.json()
        token = auth._create_session("kid")
        r2 = await client.get("/api/auth-status", headers={"Cookie": f"spooler_sid={token}"})
        body = r2.json()
        assert body["user"] == "kid" and body["role"] == "viewer"
        assert "view" in body["permissions"] and "users.manage" not in body["permissions"]
    finally:
        auth._sessions.clear()


async def test_change_password_unauthorized_before_body_validation(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    r = await client.post("/api/change-password", content=b"not json")
    assert r.status_code == 401 and r.json() == {"error": "Unauthorized"}


async def test_an_api_key_slicer_route_is_not_redirected_to_login(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    r = await client.get("/octoprint/api/version", follow_redirects=False)
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "slicer_upload"}


async def test_change_password_requires_login_and_signs_out_other_sessions(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    auth._sessions.clear()
    auth._login_attempts.clear()
    try:
        assert (await client.post("/api/change-password", json={"password": "newsecret1"})).status_code == 401
        token = auth._create_session("boss")
        other = auth._create_session("boss")
        headers = {"Cookie": f"spooler_sid={token}"}
        missing = await client.post("/api/change-password", json={"password": "newsecret1"}, headers=headers)
        assert missing.status_code == 400 and missing.json() == {"error": "Current password is required"}
        wrong = await client.post("/api/change-password", json={"current_password": "wrong-pass", "password": "newsecret1"},
                                  headers=headers)
        assert wrong.status_code == 400 and wrong.json() == {"error": "Current password is incorrect"}
        assert auth._session_user(token) == "boss" and auth._session_user(other) == "boss"
        assert users.authenticate("boss", "secret12") and not users.authenticate("boss", "newsecret1")
        r = await client.post("/api/change-password", json={"current_password": "secret12", "password": "newsecret1"},
                              headers=headers)
        assert r.status_code == 200 and r.json() == {"ok": True}
        assert auth._session_user(token) == "boss" and auth._session_user(other) == ""
        assert users.authenticate("boss", "newsecret1")
    finally:
        auth._sessions.clear()
        auth._login_attempts.clear()


async def test_change_password_is_rate_limited_and_keeps_the_session_and_password(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    auth._sessions.clear()
    auth._login_attempts.clear()
    token = auth._create_session("boss")
    try:
        auth._login_attempts[("127.0.0.1", "boss")] = (auth.LOGIN_MAX_ATTEMPTS, time.time())
        r = await client.post("/api/change-password",
                              json={"current_password": "secret12", "password": "newsecret1"},
                              headers={"Cookie": f"spooler_sid={token}"})
        assert r.status_code == 429 and r.json() == {"error": "Too many attempts, try again later"}
        assert auth._session_user(token) == "boss"
        assert users.authenticate("boss", "secret12") and not users.authenticate("boss", "newsecret1")
    finally:
        auth._sessions.clear()
        auth._login_attempts.clear()


async def test_config_js_keeps_the_contract_and_cert_pem_is_public(client):
    r = await client.get("/config.js")
    assert r.status_code == 200 and "application/javascript" in r.headers["content-type"]
    assert "SPOOLER_WS_PORT" in r.text and "Cache-Control" in r.headers
    cert = await client.get("/cert.pem")
    assert cert.status_code == 200
    assert cert.headers["content-type"] == "application/x-pem-file"
    assert 'filename="spooler-cert.pem"' in cert.headers["content-disposition"]


async def test_public_request_view_and_cors(client, monkeypatch):
    import features
    import print_requests
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    features.set_enabled("print_requests", True)
    req = print_requests.create(None, {"title": "Hook", "name": "Kari"}, external=True)
    r = await client.get(f"/api/public/requests/{req['token']}")
    assert r.status_code == 200 and r.json()["title"] == "Hook"
    assert r.headers.get("access-control-allow-origin") == "*"
    r2 = await client.options("/api/public/requests/whatever")
    assert r2.status_code == 200 and r2.headers.get("access-control-allow-origin") == "*"


# ── native fallback, proxies and compatibility paths ───────────────────────

@pytest.mark.parametrize("method", ["GET", "POST", "PATCH", "DELETE"])
async def test_unknown_api_paths_keep_auth_and_spoolers_error_shape(client, monkeypatch, method):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    try:
        r = await client.request(method, "/api/does-not-exist?token=secret")
        assert r.status_code == 401 and r.json() == {"error": "Unauthorized"}

        token = auth._create_session("boss")
        r2 = await client.request(method, "/api/does-not-exist?token=secret",
                                  headers={"Cookie": f"spooler_sid={token}"})
        assert r2.status_code == 404 and r2.json() == {"error": "Not found"}
    finally:
        auth._sessions.clear()


def test_the_compatibility_handler_and_dispatcher_are_gone():
    assert importlib.util.find_spec("http_handler") is None
    for name in ("_delegate", "_DELEGATE_POOL", "_AsgiInputStream", "_ResponseChannel",
                 "_FallbackApp"):
        assert not hasattr(transport, name), name
    assert "_spooler_delegated" not in inspect.getsource(transport)


async def test_versionless_printers_route_keeps_the_legacy_zero_payload(
        client, monkeypatch, cc1_plugin):
    """During the #186 compatibility window the old `/api/printers` route keeps
    the 2.5 0/"" defaults, while the canonical state carries null (#190)."""
    from printers import make_printer
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    p = make_printer("cc1", "p1", "192.0.2.5", "Bench")
    p.connected = True
    p.capabilities = frozenset({"temp_nozzle", "temp_bed", "temp_chamber",
                                "fan_part", "fan_aux", "fan_chamber", "layer"})
    p.status = {"PrintInfo": {"CurrentLayer": None, "TotalLayer": None, "RemainTime": None,
                              "PrintTime": None, "TotalExtrusion": None},
                "TempOfNozzle": None, "SpeedFactor": None}
    monkeypatch.setattr(state, "printers", {"p1": p})

    d = p.to_dict()
    assert d["nozzle_temp"] is None and d["layer"] is None
    assert d["time_remaining"] is None and d["speed_factor"] is None

    r = await client.get("/api/printers")
    assert r.status_code == 200
    item = r.json()[0]
    assert item["nozzle_temp"] == 0 and item["nozzle_target"] == 0
    assert item["bed_temp"] == 0 and item["chamber_temp"] == 0
    assert (item["fan_part"], item["fan_aux"], item["fan_chamber"]) == (0, 0, 0)
    assert (item["layer"], item["total_layer"], item["time_remaining"]) == (0, 0, 0)
    assert item["speed_factor"] == 100
    assert item["phase"] == "" and item["gcode_pauses"] == []
    assert (item["filament_mm"], item["filament_g"]) == (0, 0)
    assert item["status"]["TempOfNozzle"] == 0 and item["status"]["SpeedFactor"] == 100
    pi = item["status"]["PrintInfo"]
    assert (pi["CurrentLayer"], pi["TotalLayer"], pi["RemainTime"],
            pi["PrintTime"], pi["TotalExtrusion"]) == (0, 0, 0, 0, 0)


async def test_proxied_spoolman_assets_still_reach_the_spoolman_proxy(client, monkeypatch):
    from starlette.responses import Response
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: True)
    called = []

    async def proxy(method, path, body=None):
        called.append((method, path))
        return Response(content=b"png", status_code=200, headers={
            "Content-Type": "image/png", "Content-Length": "3"})

    monkeypatch.setattr(http_ui_printers, "_proxy_spoolman_ui", proxy)
    r = await client.get("/kofi.png")
    assert r.status_code == 200 and r.content == b"png"
    assert called == [("GET", "/kofi.png")]


# ── same-origin WebSocket and old-port warnings ────────────────────────────

async def _ws_session(app, path, *, headers=(), close_after_first=True):
    incoming: asyncio.Queue = asyncio.Queue()
    incoming.put_nowait({"type": "websocket.connect"})
    sent = []
    got_first = asyncio.Event()

    async def receive():
        return await incoming.get()

    async def send(msg):
        sent.append(msg)
        if msg["type"] == "websocket.send":
            got_first.set()

    scope = {
        "type": "websocket", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
        "headers": list(headers), "client": ("127.0.0.1", 1234), "server": ("test", 80),
        "subprotocols": [],
    }
    task = asyncio.create_task(app(scope, receive, send))
    if close_after_first:
        await asyncio.wait_for(got_first.wait(), 2)
    incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
    try:
        await asyncio.wait_for(task, 2)
    except TimeoutError:
        task.cancel()
    return sent


@pytest.mark.parametrize("path", ["/ws", "/"])
async def test_same_origin_websocket_accepts_and_sends_initial_state(app, monkeypatch, path):
    from httpd import ws_handler
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
    sent = await _ws_session(app, path)
    assert any(m["type"] == "websocket.accept" for m in sent)
    frames = [json.loads(m["text"]) for m in sent if m["type"] == "websocket.send"]
    assert any(f.get("type") == "tray_map" for f in frames)


async def test_same_origin_websocket_rejects_no_session(app, monkeypatch):
    from httpd import ws_handler
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", True)
    sent = await _ws_session(app, "/ws", close_after_first=False)
    assert any(m["type"] == "websocket.accept" for m in sent)
    assert any(m["type"] == "websocket.close" and m.get("code") == 1008 for m in sent)


async def test_a_websocket_from_another_site_is_refused_over_asgi(app, monkeypatch):
    # #391's Origin check, through v3's ASGI route rather than the fake socket.
    from httpd import ws_handler
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
    monkeypatch.delenv("WS_ALLOWED_ORIGINS", raising=False)
    sent = await _ws_session(app, "/ws", close_after_first=False,
                             headers=[(b"host", b"spooler.local:8080"),
                                      (b"origin", b"http://evil.example")])
    assert any(m["type"] == "websocket.close" and m.get("code") == 1008 for m in sent)
    assert not any(m["type"] == "websocket.send" for m in sent)


async def test_a_websocket_from_spoolers_own_page_is_let_in_over_asgi(app, monkeypatch):
    from httpd import ws_handler
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
    monkeypatch.delenv("WS_ALLOWED_ORIGINS", raising=False)
    sent = await _ws_session(app, "/ws", headers=[(b"host", b"spooler.local:8080"),
                                                  (b"origin", b"http://spooler.local:8080")])
    assert any(m["type"] == "websocket.send" for m in sent)
    assert not any(m["type"] == "websocket.close" and m.get("code") == 1008 for m in sent)


async def test_the_legacy_slash_websocket_warns_and_is_recorded(app, monkeypatch):
    from httpd import ws_handler
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
    transport.reset_legacy_ws_warnings()
    diagnostics.clear_records()
    try:
        await _ws_session(app, "/")
        await _ws_session(app, "/")
        recs = [r for r in diagnostics.recent_records() if r["code"] == "legacy_ws_path"]
        assert len(recs) == 1 and "removed in 3.1" in recs[0]["message"]
    finally:
        transport.reset_legacy_ws_warnings()


async def test_same_origin_websocket_accepts_a_valid_session(app, monkeypatch):
    from httpd import ws_handler
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    token = auth._create_session("viewer")
    try:
        sent = await _ws_session(app, "/ws", headers=[(b"cookie", f"spooler_sid={token}".encode())])
        assert any(m["type"] == "websocket.send" for m in sent)
        assert not any(m["type"] == "websocket.close" and m.get("code") == 1008 for m in sent)
    finally:
        auth._sessions.clear()


def test_the_old_port_warns_once_per_client_and_records_the_removal_release(caplog):
    transport.reset_legacy_ws_warnings()
    diagnostics.clear_records()
    try:
        with caplog.at_level("WARNING"):
            transport.warn_legacy_ws_client("192.0.2.7")
            transport.warn_legacy_ws_client("192.0.2.7")
        lines = [r.getMessage() for r in caplog.records if "removed in 3.1" in r.getMessage()]
        assert len(lines) == 1
        recs = [r for r in diagnostics.recent_records() if r["code"] == "legacy_ws_port"]
        assert len(recs) == 1 and "removed in 3.1" in recs[0]["message"]
    finally:
        transport.reset_legacy_ws_warnings()


async def test_legacy_handler_uses_the_same_protocol_with_the_warning(monkeypatch):
    from httpd import ws_handler
    seen = []

    async def fake_handler(websocket):
        seen.append(websocket)

    class FakeWS:
        remote_address = ("192.0.2.7", 4321)

    monkeypatch.setattr(ws_handler, "browser_handler", fake_handler)
    transport.reset_legacy_ws_warnings()
    diagnostics.clear_records()
    try:
        ws = FakeWS()
        await transport.legacy_browser_handler(ws)
        assert seen == [ws]
        assert any(r["code"] == "legacy_ws_port" for r in diagnostics.recent_records())
    finally:
        transport.reset_legacy_ws_warnings()


async def test_unhandled_http_errors_redact_registered_secrets(app, monkeypatch, caplog):
    import diagnostics
    secret = "transport-secret-value"
    diagnostics.register_plugin_secret(secret)
    try:
        monkeypatch.setattr(transport.users, "any_users",
                            lambda: (_ for _ in ()).throw(RuntimeError(f"boom {secret}")))
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://test") as c:
            r = await c.get("/api/auth-status")
        assert r.status_code == 500 and r.json() == {"error": "Internal server error"}
        assert secret not in caplog.text
    finally:
        diagnostics.clear_plugin_secrets()


async def test_concurrent_logins_cannot_bypass_the_address_limit(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    auth._login_attempts.clear()
    try:
        responses = await asyncio.gather(*[
            client.post("/api/login", json={"username": f"ghost{i}", "password": "wrongpass"})
            for i in range(120)])
        statuses = [r.status_code for r in responses]
        assert statuses.count(401) == auth.LOGIN_ADDRESS_MAX_ATTEMPTS
        assert statuses.count(429) == 120 - auth.LOGIN_ADDRESS_MAX_ATTEMPTS
    finally:
        auth._login_attempts.clear()


def test_forwarded_for_uses_all_header_lines(monkeypatch):
    from starlette.datastructures import Headers
    monkeypatch.setenv("TRUSTED_PROXIES", "127.0.0.1")
    headers = Headers(raw=[
        (b"x-forwarded-for", b"6.6.6.6"),
        (b"x-forwarded-for", b"10.0.0.1"),
    ])
    assert auth.client_ip("127.0.0.1", headers) == "10.0.0.1"
