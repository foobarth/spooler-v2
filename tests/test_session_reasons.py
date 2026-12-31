"""When a browser session ends, API 401s and WebSocket closes say why.

The reason is a small code the sign-in page turns into a note. It never carries
a session token, and a request that sent no cookie gets no reason at all.
"""

import asyncio
import json
import time

import httpx
import pytest

import auth
import state
import users
from httpd import transport


@pytest.fixture
async def client(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    auth._session_ends.clear()
    users.ensure_initialised()
    try:
        users.create_user("boss", "secret12", "admin")
    except ValueError:
        pass
    app = transport.create_app()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as c:
            yield c
    finally:
        auth._sessions.clear()
        auth._session_ends.clear()


async def test_an_expired_or_unknown_cookie_gets_a_reason_but_no_cookie_does_not(client):
    token = auth._create_session("boss")
    auth._sessions[token]["exp"] = time.time() - 1
    r = await client.get("/api/me", headers={"Cookie": f"spooler_sid={token}"})
    assert r.status_code == 401
    assert r.json() == {"error": "Unauthorized", "reason": "session_expired"}
    assert token not in r.text

    unknown = "not-a-real-session-token"
    r2 = await client.get("/api/me", headers={"Cookie": f"spooler_sid={unknown}"})
    assert r2.status_code == 401
    assert r2.json() == {"error": "Unauthorized", "reason": "session_invalid"}
    assert unknown not in r2.text

    r3 = await client.get("/api/me")
    assert r3.status_code == 401
    assert r3.json() == {"error": "Unauthorized"}


async def test_other_session_ends_say_why_they_ended(client):
    # Signed out elsewhere.
    a = auth._create_session("boss")
    b = auth._create_session("boss")
    r = await client.post("/api/me/sign-out-others", headers={"Cookie": f"spooler_sid={a}"})
    assert r.status_code == 200
    r2 = await client.get("/api/me", headers={"Cookie": f"spooler_sid={b}"})
    assert r2.status_code == 401 and r2.json() == {"error": "Unauthorized", "reason": "signed_out_elsewhere"}

    # Password changed by the other session.
    keep = auth._create_session("boss")
    other = auth._create_session("boss")
    r3 = await client.post("/api/change-password",
                           json={"current_password": "secret12", "password": "newsecret1"},
                           headers={"Cookie": f"spooler_sid={keep}"})
    assert r3.status_code == 200
    r4 = await client.get("/api/me", headers={"Cookie": f"spooler_sid={other}"})
    assert r4.status_code == 401 and r4.json() == {"error": "Unauthorized", "reason": "password_changed"}

    # Account removed by an admin.
    admin = auth._create_session("boss")
    users.create_user("kid", "secret12", "viewer")
    kid = auth._create_session("kid")
    r5 = await client.delete("/api/users/kid", headers={"Cookie": f"spooler_sid={admin}"})
    assert r5.status_code == 200
    r6 = await client.get("/api/me", headers={"Cookie": f"spooler_sid={kid}"})
    assert r6.status_code == 401 and r6.json() == {"error": "Unauthorized", "reason": "account_removed"}


async def test_a_wrong_login_has_no_session_reason(client):
    r = await client.post("/api/login", json={"username": "boss", "password": "wrong"})
    assert r.status_code == 401 and r.json() == {"error": "Invalid credentials"}


async def test_a_page_redirect_with_a_stale_cookie_keeps_the_reason(client, monkeypatch):
    monkeypatch.setattr(transport, "_web_built", lambda: True)
    token = auth._create_session("boss")
    auth._sessions[token]["exp"] = time.time() - 1
    r = await client.get("/queue", follow_redirects=False, headers={"Cookie": f"spooler_sid={token}"})
    assert r.status_code == 302
    from urllib.parse import parse_qs, urlsplit
    parts = urlsplit(r.headers["location"])
    assert parts.path == "/login"
    query = parse_qs(parts.query)
    assert query["next"] == ["/queue"]
    assert query["reason"] == ["session_expired"]
    assert token not in r.headers["location"]

    r2 = await client.get("/queue", follow_redirects=False)
    assert r2.headers["location"] == "/login?next=/queue"


async def _ws_session(app, *, cookie: str | None = None):
    incoming: asyncio.Queue = asyncio.Queue()
    incoming.put_nowait({"type": "websocket.connect"})
    sent = []

    async def receive():
        return await incoming.get()

    async def send(msg):
        sent.append(msg)

    headers = [(b"cookie", f"spooler_sid={cookie}".encode())] if cookie else []
    scope = {
        "type": "websocket", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "scheme": "http", "path": "/ws", "raw_path": b"/ws", "query_string": b"",
        "headers": headers, "client": ("127.0.0.1", 1234), "server": ("test", 80),
        "subprotocols": [],
    }
    task = asyncio.create_task(app(scope, receive, send))
    await asyncio.sleep(0)
    incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
    try:
        await asyncio.wait_for(task, 2)
    except TimeoutError:
        task.cancel()
    return sent


async def test_websocket_close_reason_names_the_session_problem(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    auth._session_ends.clear()
    app = transport.create_app()
    try:
        token = auth._create_session("boss")
        auth._sessions[token]["exp"] = time.time() - 1
        sent = await _ws_session(app, cookie=token)
        close = next(m for m in sent if m["type"] == "websocket.close")
        assert close["code"] == 1008 and close["reason"] == "Unauthorized: session_expired"

        sent2 = await _ws_session(app, cookie="not-a-real-token")
        close2 = next(m for m in sent2 if m["type"] == "websocket.close")
        assert close2["code"] == 1008 and close2["reason"] == "Unauthorized: session_invalid"

        sent3 = await _ws_session(app)
        close3 = next(m for m in sent3 if m["type"] == "websocket.close")
        assert close3["code"] == 1008 and close3["reason"] == "Unauthorized"

        valid = auth._create_session("boss")
        sent4 = await _ws_session(app, cookie=valid)
        assert not any(m["type"] == "websocket.close" and m.get("code") == 1008 for m in sent4)
    finally:
        auth._sessions.clear()
        auth._session_ends.clear()


async def test_another_ui_route_also_reports_the_reason(client):
    token = auth._create_session("boss")
    auth._sessions[token]["exp"] = time.time() - 1
    r = await client.get("/api/queue", headers={"Cookie": f"spooler_sid={token}"})
    assert r.status_code == 401 and r.json() == {"error": "Unauthorized", "reason": "session_expired"}


async def test_a_connected_websocket_closes_when_its_session_expires(monkeypatch):
    from httpd import ws_handler
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", True)
    auth._sessions.clear()
    auth._session_ends.clear()
    monkeypatch.setattr(state, "printers", {})
    token = auth._create_session("boss")

    class ExpiringSocket:
        def __init__(self):
            self.request_headers = {"cookie": f"spooler_sid={token}"}
            self.sent = []
            self.closed = None
            self.done = False

        async def send(self, data):
            self.sent.append(data)

        async def close(self, code=1000, reason=""):
            self.closed = (code, reason)

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self.done:
                raise StopAsyncIteration
            self.done = True
            auth._sessions[token]["exp"] = time.time() - 1
            return json.dumps({"action": "list_printers"})

    try:
        ws = ExpiringSocket()
        await ws_handler.browser_handler(ws)
        assert ws.closed == (1008, "Unauthorized: session_expired")
    finally:
        auth._sessions.clear()
        auth._session_ends.clear()


async def test_an_async_generator_websocket_survives_idle_session_checks(monkeypatch):
    """The legacy old-port websocket is an async generator; cancelling its
    __anext__ on each session check would close it. Keep one read pending."""
    from httpd import ws_handler
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", True)
    monkeypatch.setattr(ws_handler, "SESSION_CHECK_S", 0.01)
    monkeypatch.setattr(state, "printers", {})
    auth._sessions.clear()
    auth._session_ends.clear()
    token = auth._create_session("boss")

    class GeneratorSocket:
        def __init__(self):
            self.request_headers = {"cookie": f"spooler_sid={token}"}
            self.sent = []
            self.closed = None

        async def send(self, data):
            self.sent.append(data)

        async def close(self, code=1000, reason=""):
            self.closed = (code, reason)

        def __aiter__(self):
            async def gen():
                await asyncio.sleep(0.05)
                yield json.dumps({"action": "list_printers"})
                await asyncio.sleep(10)
            return gen()

    try:
        ws = GeneratorSocket()
        task = asyncio.create_task(ws_handler.browser_handler(ws))
        await asyncio.sleep(0.08)
        assert not task.done() and ws.closed is None
        auth._sessions[token]["exp"] = time.time() - 1
        await asyncio.wait_for(task, 1)
        assert ws.closed == (1008, "Unauthorized: session_expired")
    finally:
        auth._sessions.clear()
        auth._session_ends.clear()


async def test_an_idle_websocket_closes_when_its_session_ends(monkeypatch):
    from httpd import ws_handler
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", True)
    monkeypatch.setattr(ws_handler, "SESSION_CHECK_S", 0.01)
    monkeypatch.setattr(state, "printers", {})
    auth._sessions.clear()
    auth._session_ends.clear()
    token = auth._create_session("boss")

    class IdleSocket:
        def __init__(self):
            self.request_headers = {"cookie": f"spooler_sid={token}"}
            self.sent = []
            self.closed = None

        async def send(self, data):
            self.sent.append(data)

        async def close(self, code=1000, reason=""):
            self.closed = (code, reason)

        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.sleep(10)
            raise StopAsyncIteration

    try:
        ws = IdleSocket()
        task = asyncio.create_task(ws_handler.browser_handler(ws))
        await asyncio.sleep(0.02)
        auth._sessions[token]["exp"] = time.time() - 1
        await asyncio.wait_for(task, 1)
        assert ws.closed == (1008, "Unauthorized: session_expired")
    finally:
        auth._sessions.clear()
        auth._session_ends.clear()
