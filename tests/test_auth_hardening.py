"""Authentication hardening: empty identities fail closed, sessions are capped,
and unknown usernames still pay for a bcrypt check."""

import time
from types import SimpleNamespace

import httpx

import api_tokens
import auth
import state
import users
from httpd import transport, ws_handler


class _Handler:
    def __init__(self, token: str):
        self.headers = {"Cookie": f"{auth.SESSION_COOKIE}={token}"}


class _WS:
    def __init__(self, user: str):
        self._spooler_user = user


def test_an_empty_session_identity_has_no_permissions(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", True)
    auth._sessions.clear()
    auth._session_ends.clear()
    try:
        users.ensure_initialised()
        token = auth._create_session("")
        handler = _Handler(token)
        assert auth.current_user(handler) == ""
        assert auth.has_permission(handler, "view") is False
        assert auth.permissions_for_user("") == set()
        ws = _WS("")
        assert ws_handler._ws_has(ws, "view") is False
        assert ws_handler._ws_can_see(ws, "p1") is False
        assert ws_handler._ws_permissions(ws) == set()
        assert auth._validate_session(token) is False
        assert auth._auth_ok(handler) is False
        assert auth.user_can_see("", "p1") is False
        assert auth.user_visible_printer_ids("", {"p1"}) == set()
        reader = auth.camera_reader(SimpleNamespace(
            headers=handler.headers, client_address=("10.0.0.9", 1234)), keys_on=True)
        assert reader.kind == "refused" and reader.challenge is False
    finally:
        auth._sessions.clear()
        auth._session_ends.clear()


def test_sessions_are_capped_and_expired_ones_go_first(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "MAX_SESSIONS", 3)
    auth._sessions.clear()
    auth._session_ends.clear()
    try:
        old = auth._create_session("boss")
        auth._sessions[old]["exp"] = time.time() - 10
        tokens = [auth._create_session("boss") for _ in range(3)]
        assert len(auth._sessions) == 3
        assert old not in auth._sessions
        assert all(auth._validate_session(t) for t in tokens)

        newest = auth._create_session("boss")
        assert len(auth._sessions) == 3
        assert tokens[0] not in auth._sessions
        assert auth._validate_session(newest)
    finally:
        auth._sessions.clear()
        auth._session_ends.clear()


def test_unknown_username_still_runs_a_bcrypt_check(monkeypatch):
    calls = []

    class _FakeBcrypt:
        def checkpw(self, password, hashed):
            calls.append((password, hashed))
            return False

    monkeypatch.setattr(users, "BCRYPT_AVAILABLE", True)
    monkeypatch.setattr(users, "_bcrypt", _FakeBcrypt())
    users.ensure_initialised()
    assert users.authenticate("ghost", "password") is False
    assert len(calls) == 1
    assert calls[0][1] == users.DUMMY_PW_HASH.encode()


def test_the_dummy_hash_is_a_well_formed_bcrypt_hash():
    assert users.DUMMY_PW_HASH.startswith("$2b$12$")
    assert len(users.DUMMY_PW_HASH) == 60


def test_stale_last_used_throttle_entries_are_cleaned_up():
    api_tokens.reset_failures()
    try:
        api_tokens._last_used_flush["old"] = time.monotonic() - api_tokens.FLUSH_EVERY_S - 1
        api_tokens._last_used_flush["fresh"] = time.monotonic()
        api_tokens.cleanup_failures()
        assert "old" not in api_tokens._last_used_flush
        assert "fresh" in api_tokens._last_used_flush
    finally:
        api_tokens.reset_failures()


def test_a_user_cannot_evict_another_users_sessions(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "MAX_SESSIONS_PER_USER", 2)
    auth._sessions.clear()
    auth._session_ends.clear()
    try:
        admin = auth._create_session("boss")
        first = auth._create_session("kid")
        auth._create_session("kid")
        newest = auth._create_session("kid")
        assert admin in auth._sessions and auth._validate_session(admin)
        assert first not in auth._sessions
        assert auth._validate_session(newest)
    finally:
        auth._sessions.clear()
        auth._session_ends.clear()


async def test_a_websocket_with_an_empty_user_session_is_rejected(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", True)
    auth._sessions.clear()
    auth._session_ends.clear()
    before = set(state.browser_clients)
    try:
        token = auth._create_session("")

        class _Socket:
            def __init__(self):
                self.request = SimpleNamespace(headers={
                    "cookie": f"{auth.SESSION_COOKIE}={token}"})
                self.closed = []

            async def close(self, code, reason):
                self.closed.append((code, reason))

        ws = _Socket()
        await ws_handler.browser_handler(ws)
        assert ws.closed == [(1008, "Unauthorized: session_invalid")]
        assert set(state.browser_clients) == before
    finally:
        auth._sessions.clear()
        auth._session_ends.clear()


async def test_a_successful_login_resets_the_rate_bucket(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._login_attempts.clear()
    auth._sessions.clear()
    users.ensure_initialised()
    try:
        users.create_user("boss", "secret12", "admin")
    except ValueError:
        pass
    app = transport.create_app()
    try:
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("10.0.0.9", 1234)),
                base_url="http://test") as c:
            for _ in range(auth.LOGIN_MAX_ATTEMPTS - 1):
                r = await c.post("/api/login",
                                 json={"username": "boss", "password": "wrongpass"})
                assert r.status_code == 401
            r = await c.post("/api/login",
                             json={"username": "boss", "password": "secret12"})
            assert r.status_code == 200
            for _ in range(auth.LOGIN_MAX_ATTEMPTS):
                r = await c.post("/api/login",
                                 json={"username": "boss", "password": "secret12"})
                assert r.status_code == 200
    finally:
        auth._login_attempts.clear()
        auth._sessions.clear()
