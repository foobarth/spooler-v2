"""Browser HTTP requests from another site are refused with the same host rule
as the WebSocket; token API routes and clients without Origin keep working."""

import httpx
import pytest

import api_tokens
import auth
import features
import users
from httpd import transport


@pytest.fixture
def app():
    return transport.create_app()


@pytest.fixture
async def client(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as c:
        yield c


@pytest.fixture(autouse=True)
def no_allowed_origins(monkeypatch):
    monkeypatch.delenv("WS_ALLOWED_ORIGINS", raising=False)
    auth._sessions.clear()
    users.ensure_initialised()
    yield
    auth._sessions.clear()


def _cookie(username):
    return f"{auth.SESSION_COOKIE}={auth._create_session(username)}"


async def test_cross_origin_login_is_refused_without_a_cookie(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.create_user("boss", "secret12", "admin")
    r = await client.post("/api/login", headers={"Origin": "https://evil.example"},
                          json={"username": "boss", "password": "secret12"})
    assert r.status_code == 403 and r.json() == {"error": "Origin not allowed"}
    assert "set-cookie" not in r.headers

    r = await client.post("/api/login", headers={"Origin": "http://test"},
                          json={"username": "boss", "password": "secret12"})
    assert r.status_code == 200 and "set-cookie" in r.headers


async def test_cross_origin_cookie_mutation_is_refused(client, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.create_user("boss", "secret12", "admin")
    cookie = _cookie("boss")
    r = await client.post("/api/users", headers={"Origin": "https://evil.example",
                                                 "Cookie": cookie},
                          json={"username": "newbie", "password": "secret12",
                                "role": "viewer"})
    assert r.status_code == 403 and users.get_user("newbie") is None

    r = await client.post("/api/users", headers={"Origin": "http://test", "Cookie": cookie},
                          json={"username": "newbie", "password": "secret12",
                                "role": "viewer"})
    assert r.status_code == 200 and users.get_user("newbie") is not None


async def test_same_host_other_port_proxy_and_allowlist_are_allowed(client, monkeypatch):
    assert (await client.get("/api/auth-status", headers={
        "Origin": "http://test"})).status_code == 200
    assert (await client.get("/api/auth-status", headers={
        "Origin": "http://test:5173"})).status_code == 200
    assert (await client.get("/api/auth-status", headers={
        "Origin": "https://spooler.example.com", "Host": "backend:8080",
        "X-Forwarded-Host": "spooler.example.com"})).status_code == 200
    monkeypatch.setenv("WS_ALLOWED_ORIGINS", "https://dash.example.com")
    assert (await client.get("/api/auth-status", headers={
        "Origin": "https://dash.example.com"})).status_code == 200


async def test_cross_origin_and_null_origin_are_refused(client):
    for origin in ("https://evil.example", "http://test.evil.example", "null"):
        r = await client.get("/api/auth-status", headers={"Origin": origin})
        assert r.status_code == 403 and r.json() == {"error": "Origin not allowed"}, origin


async def test_requests_without_origin_keep_working(client):
    assert (await client.get("/api/auth-status")).status_code == 200
    r = await client.options("/api/users")
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "*"


async def test_cross_origin_ui_preflight_is_refused(client):
    r = await client.options("/api/users", headers={"Origin": "https://evil.example",
                                                    "Access-Control-Request-Method": "POST"})
    assert r.status_code == 403 and r.json() == {"error": "Origin not allowed"}


async def test_cross_origin_non_api_and_similar_prefixes_are_refused(client):
    for path in ("/config.js", "/api/publicity", "/api/externalfoo"):
        r = await client.get(path, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403 and r.json() == {"error": "Origin not allowed"}, path


async def test_slicer_and_image_token_routes_are_exempt(client):
    features.set_enabled("job_queue", True)
    features.set_enabled("slicer_upload", True)
    key, _record = api_tokens.create("slicer", "upload")
    r = await client.get("/octoprint/api/version", headers={
        "Origin": "https://slicer.example", "X-Api-Key": key})
    assert r.status_code == 200 and r.json()["text"].startswith("OctoPrint")

    r = await client.get("/server/info", headers={"Origin": "https://slicer.example"})
    assert r.status_code == 401 and r.json()["error"].startswith("Missing or invalid API key")
    r = await client.get("/printer/gcode/script", headers={"Origin": "https://slicer.example"})
    assert r.status_code == 401 and r.json()["error"].startswith("Missing or invalid API key")
    r = await client.get("/api/spaghetti-image/nope", headers={"Origin": "https://ha.example"})
    assert r.status_code != 403


async def test_token_api_and_public_routes_are_exempt(client):
    features.set_enabled("external_api", True)
    key, _record = api_tokens.create("dashboard", "read")
    headers = {"Origin": "https://dashboard.example",
               "Authorization": f"Bearer {key}"}
    r = await client.get("/api/external/v1/history", headers=headers)
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "*"
    r = await client.options("/api/external/v1/history", headers={
        "Origin": "https://dashboard.example", "Access-Control-Request-Method": "GET"})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "*"

    r = await client.get("/api/public/requests/nope",
                         headers={"Origin": "https://shop.example"})
    assert r.status_code == 404 and r.headers["access-control-allow-origin"] == "*"
