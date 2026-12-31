"""The login session cookie must be persistent (Max-Age), not a browser-session
cookie, so an installed PWA or a mobile browser keeps the session across app
restarts instead of bouncing the user back to the login page."""

import asyncio

import httpx
import pytest

import auth
from httpd import transport
import users


@pytest.fixture(autouse=True)
def login_on(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    yield
    auth._sessions.clear()


def _request(method, path, *, base_url="http://test", headers=None, json_body=None):
    async def go():
        app = transport.create_app()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=base_url) as c:
            return await c.request(method, path, headers=headers, json=json_body)
    return asyncio.run(go())


def _login(base_url="http://test"):
    return _request("POST", "/api/login", base_url=base_url,
                    json_body={"username": "boss", "password": "secret12"})


def test_login_cookie_is_persistent_and_lax():
    r = _login()
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert f"Max-Age={auth.SESSION_TTL}" in cookie
    assert "SameSite=Lax" in cookie and "HttpOnly" in cookie


def test_logout_cookie_still_clears_immediately():
    cookie = _login().headers["set-cookie"].split(";", 1)[0]
    r = _request("POST", "/api/logout", headers={"Cookie": cookie})
    assert r.status_code == 200 and "Max-Age=0" in r.headers["set-cookie"]


def test_secure_flag_added_over_https():
    r = _login("https://test")
    assert r.status_code == 200 and "; Secure" in r.headers["set-cookie"]


def test_forwarded_https_from_a_trusted_proxy_makes_the_cookie_secure(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXIES", "127.0.0.1")
    monkeypatch.setattr(auth, "SECURE_COOKIES", False)

    async def go(peer, proto):
        app = transport.create_app()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=(peer, 1234)),
                base_url="http://test") as c:
            return await c.post("/api/login", headers={"X-Forwarded-Proto": proto},
                                json={"username": "boss", "password": "secret12"})

    assert "; Secure" in asyncio.run(go("127.0.0.1", "https")).headers["set-cookie"]
    assert "; Secure" in asyncio.run(go("127.0.0.1", "http, https")).headers["set-cookie"]
    assert "; Secure" not in asyncio.run(go("127.0.0.1", "https, http")).headers["set-cookie"]
    assert "; Secure" not in asyncio.run(go("10.0.0.9", "https")).headers["set-cookie"]
