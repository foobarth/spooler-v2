"""Authentication hardening: empty identities fail closed, sessions are capped,
and unknown usernames still pay for a bcrypt check."""

import time

import bcrypt

import api_tokens
import auth
import users
from httpd import ws_handler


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
    auth._sessions.clear()


def test_sessions_are_capped_and_expired_ones_go_first(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(auth, "MAX_SESSIONS", 3)
    auth._sessions.clear()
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
    auth._sessions.clear()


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


def test_the_dummy_hash_is_a_real_bcrypt_hash():
    assert users.DUMMY_PW_HASH.startswith("$2")
    assert bcrypt.checkpw(b"anything", users.DUMMY_PW_HASH.encode()) is False


def test_stale_last_used_throttle_entries_are_cleaned_up():
    api_tokens.reset_failures()
    api_tokens._last_used_flush["old"] = time.monotonic() - api_tokens.FLUSH_EVERY_S - 1
    api_tokens._last_used_flush["fresh"] = time.monotonic()
    api_tokens.cleanup_failures()
    assert "old" not in api_tokens._last_used_flush
    assert "fresh" in api_tokens._last_used_flush
    api_tokens.reset_failures()
