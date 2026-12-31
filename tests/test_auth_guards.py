"""I6: nothing that can act on the printers works while login is off, and the
external API can never act on a printer, whatever its key allows."""

import asyncio
import functools
import json

import httpx
import pytest

import api_tokens
import auth
import features
from httpd import external_api as http_external_api
from httpd import ui_printers as http_ui_printers
import state
from httpd import transport
import users
from features import Feature, FeatureError


@pytest.fixture
def control_feature(monkeypatch):
    """A stand-in for the future advanced_control: needs login."""
    monkeypatch.setitem(features.FEATURES, "advanced_control", Feature(
        key="advanced_control", name="Advanced control", default=True,
        description="Heat, fans, axes.", requires_auth=True, risky=True))


# ── the login rule ───────────────────────────────────────────────────────────

def test_feature_needing_login_is_forced_off_while_login_is_off(control_feature, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    features.set_enabled("advanced_control", True)
    assert features.is_enabled("advanced_control")
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    assert not features.is_enabled("advanced_control")          # even though it's stored as on
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    assert features.is_enabled("advanced_control")              # and returns when login does


def test_it_cannot_be_switched_on_while_login_is_off(control_feature, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    with pytest.raises(FeatureError, match="Requires login"):
        features.set_enabled("advanced_control", True)
    features.set_enabled("advanced_control", False)             # switching OFF is always allowed


def test_the_features_list_shows_it_locked_with_the_reason(control_feature, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    f = {x["key"]: x for x in features.describe_all()}["advanced_control"]
    assert f["enabled"] is False and f["locked"] is True
    assert f["lock_reason"].startswith("Requires login") and "AUTH_ENABLED=false" in f["lock_reason"]
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    f = {x["key"]: x for x in features.describe_all()}["advanced_control"]
    assert f["locked"] is False and f["lock_reason"] is None


def test_other_features_are_untouched_by_the_login_rule(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    for key, feat in features.FEATURES.items():
        if not feat.requires_auth and key not in ("external_api", "spaghetti_detection", "dataset_collection", "update_check",
                                                    "telegram_commands", "canvas_autolink"):
            assert features.is_enabled(key) is True, key
    features.set_enabled("external_api", True)       # needs a key, adds nothing to an open UI
    assert features.is_enabled("external_api")


def test_no_registered_feature_that_acts_on_printers_forgets_the_rule():
    # When T12/T19 add advanced_control / share_links they must declare requires_auth.
    for key in ("advanced_control", "share_links"):
        if key in features.FEATURES:
            assert features.FEATURES[key].requires_auth, key


def test_security_status_reports_the_login_state(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    status, body = _call("GET", "/api/security-status")
    assert status == 200 and json.loads(body) == {"auth_enabled": False}


def test_diagnostics_say_when_login_is_off(monkeypatch):
    import diagnostics
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    assert "Login: OFF" in diagnostics.build_report()
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    assert "Login: on" in diagnostics.build_report()


# ── the external API can never drive a printer ───────────────────────────────

class _ForbiddenPrinter:
    """Any attempt to command it fails the test."""
    id, name, printer_type, ip, connected = "pid1", "Bench", "cc1", "10.0.0.5", True

    def __init__(self):
        self.touched = []

    def to_dict(self):
        return {"state": "idle"}

    def __getattr__(self, name):
        if name.startswith("_") or name in ("status",):
            raise AttributeError(name)

        def spy(*a, **k):
            self.touched.append(name)
            raise AssertionError(f"external API called printer.{name}")
        return spy


@functools.cache
def _app():
    """One app for the module: building it takes most of a second, and it holds no state of its own."""
    return transport.create_app()


def _call(method, path, key=None, body=None):
    raw = json.dumps(body).encode() if body is not None else b""
    headers = {"Authorization": f"Bearer {key}" if key else "",
               "Content-Length": str(len(raw))}

    async def go():
        app = _app()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("10.0.0.9", 1234)),
                base_url="http://test") as c:
            return await c.request(method, path, headers=headers, content=raw)

    r = asyncio.run(go())
    return r.status_code, r.content


PRINTER_ID = "0" * 32
CONTROL_PATHS = [
    "/api/external/v1/printers/{p}/pause", "/api/external/v1/printers/{p}/resume", "/api/external/v1/printers/{p}/stop",
    "/api/external/v1/printers/{p}/start", "/api/external/v1/printers/{p}/light", "/api/external/v1/printers/{p}/temperature",
    "/api/external/v1/printers/{p}/fan", "/api/external/v1/printers/{p}/move", "/api/external/v1/printers/{p}/home",
    "/api/external/v1/printers/{p}/upload", "/api/external/v1/printers/{p}/files", "/api/external/v1/printers/{p}",
    "/api/external/v1/printer/pause", "/api/external/v1/control", "/api/external/v1/command", "/api/external/v1/start",
    "/api/external/v1/stop", "/api/external/v1/pause", "/api/external/v1/printers", "/api/external/v1/upload",
    "/api/external/v1/history/{p}/start", "/api/external/v1/history/{p}/reprint",
]


@pytest.mark.parametrize("method", ["GET", "PATCH", "POST", "PUT", "DELETE"])
def test_no_external_request_ever_reaches_a_printer_even_with_a_write_key(method, monkeypatch):
    printer = _ForbiddenPrinter()
    monkeypatch.setattr(state, "printers", {"pid1": printer})
    features.set_enabled("external_api", True)
    key, _ = api_tokens.create("everything", "write")
    bodies = [None, {}, {"reference": "x"}, {"command": "pause"}, {"temperature": 250}, {"printer": "pid1", "action": "stop"}]
    for path in CONTROL_PATHS:
        for body in bodies:
            _call(method, path.format(p=PRINTER_ID), key, body)
    assert printer.touched == []


def test_the_external_api_only_has_the_routes_it_documents():
    """If someone adds a route, this fails and forces a conscious decision."""
    import inspect
    src = inspect.getsource(http_external_api._serve_external)
    assert src.count('method == "PATCH"') == 1
    assert 'method == "POST"' not in src and 'method == "DELETE"' not in src
    patched = src[src.index('if method == "PATCH"'):src.index("if path == BASE:")]
    for forbidden in ("send_cmd", "state.printers", "upload_file", "start_print_file", "set_light"):
        assert forbidden not in patched
    # the read side may list printers (no control), nothing else touches them
    reads = src[src.index("if path == BASE:"):]
    assert "send_cmd" not in reads and "upload_file" not in reads and "start_print_file" not in reads
    # asking for prints (POST) goes only to the print requests, which never touch a printer either
    assert src.count("_external_requests(") == 1
    asking = inspect.getsource(http_external_api._external_requests)
    for forbidden in ("send_cmd", "state.printers", "upload_file", "start_print_file", "set_light", "job_queue"):
        assert forbidden not in asking


def test_external_printer_list_exposes_state_only(monkeypatch, cc1_plugin):
    from printers import make_printer
    p = make_printer("cc1", "pid1", "10.9.9.9", "Bench", access_code="s3cret")
    monkeypatch.setattr(state, "printers", {"pid1": p})
    features.set_enabled("external_api", True)
    key, _ = api_tokens.create("r", "read")
    status, body = _call("GET", "/api/external/v1/printers", key)
    item = json.loads(body)["items"][0]
    assert status == 200 and set(item) == {"id", "name", "type", "connected", "state",
                                          "offline_reason", "offline_since",
                                          "gcode_pauses", "gcode_layers", "gcode_events", "slot_map", "trays"}
    assert b"s3cret" not in body and b"10.9.9.9" not in body


# ── Spoolman through the proxy is only as private as Spooler ─────────────────

async def _fake_proxy(method, sm_path, body=None):
    from api_models import json_response
    return json_response({"proxied": sm_path, "method": method})


@pytest.mark.parametrize("path, status", [
    ("/api/v1/spool", 401), ("/api/v1/filament?limit=5", 401),
    ("/spoolman/", 302), ("/spoolman/spool", 302), ("/spoolman", 302),
])
def test_the_spoolman_proxy_needs_login(path, status, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: True)
    proxied = []

    async def fake(*a, **k):
        proxied.append(a)
        return await _fake_proxy(*a, **k)
    monkeypatch.setattr(http_ui_printers, "_proxy_spoolman_ui", fake)
    got, _ = _call("GET", path)
    assert got == status and proxied == []


def test_the_spoolman_proxy_still_works_when_signed_in(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: True)
    users.ensure_initialised()
    try:
        users.create_user("boss", "secret12", "admin")
    except ValueError:
        pass
    token = auth._create_session("boss")
    proxied = []

    async def fake(method, path, body=None):
        proxied.append((method, path))
        return await _fake_proxy(method, path, body)
    monkeypatch.setattr(http_ui_printers, "_proxy_spoolman_ui", fake)
    try:
        _call_as("GET", "/api/v1/spool", token)
        got, _ = _call_as("GET", "/spoolman/", token)
        assert got == 302
        assert proxied == [("GET", "/api/v1/spool"), ("GET", "/")]
    finally:
        auth._sessions.clear()


def test_posting_to_spoolman_needs_the_proxy_switched_on(monkeypatch):
    monkeypatch.setattr(auth, "_auth_ok", lambda h: True)
    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: False)
    proxied = []

    async def fake(*a, **k):
        proxied.append(a)
        return await _fake_proxy(*a, **k)
    monkeypatch.setattr(http_ui_printers, "_proxy_spoolman_ui", fake)
    status, _ = _call("POST", "/api/v1/spool", body={"filament_id": 1})
    assert status == 404 and proxied == []


# ── backups need backup.manage; old sessions end with the account or password ──

def _call_as(method, path, token, body=None):
    raw = json.dumps(body).encode() if body is not None else b""
    headers = {"Cookie": f"{auth.SESSION_COOKIE}={token}" if token else "",
               "Content-Length": str(len(raw))}

    async def go():
        app = _app()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("10.0.0.9", 1234)),
                base_url="http://test") as c:
            return await c.request(method, path, headers=headers, content=raw)

    r = asyncio.run(go())
    return r.status_code, r.content


@pytest.fixture
def accounts(monkeypatch):
    import users
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    users.create_user("grandma", "secret12", "viewer")
    features.set_enabled("backup", True)
    return users


@pytest.mark.parametrize("path", ["/api/backup", "/api/backup?include_secrets=1", "/api/backups",
                                  "/api/backups/daily-20260101T000000Z.zip"])
def test_a_viewer_cannot_download_backups(accounts, path):
    status, body = _call_as("GET", path, auth._create_session("grandma"))
    assert status == 403 and json.loads(body)["need"] == "backup.manage"


def test_an_admin_can_still_download_a_backup(accounts):
    status, _ = _call_as("GET", "/api/backups", auth._create_session("boss"))
    assert status == 200


def test_deleting_a_user_ends_their_sessions(accounts):
    gone = auth._create_session("grandma")
    assert _call_as("GET", "/api/printers", gone)[0] == 200
    assert _call_as("DELETE", "/api/users/grandma", auth._create_session("boss"))[0] == 200
    assert _call_as("GET", "/api/printers", gone)[0] == 401


def _external_get_as_key(path, key):
    async def go():
        app = _app()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("10.0.0.9", 1234)),
                base_url="http://test") as c:
            return await c.get(path, headers={"Authorization": f"Bearer {key}"})
    return asyncio.run(go())


def test_deleting_a_user_revokes_their_api_keys(accounts):
    features.set_enabled("external_api", True)
    key, record = api_tokens.create("grandma-key", "read", owner="grandma")
    assert api_tokens.verify(key) is not None
    assert _external_get_as_key("/api/external/v1/printers", key).status_code == 200
    assert _call_as("DELETE", "/api/users/grandma", auth._create_session("boss"))[0] == 200
    assert api_tokens.verify(key) is None and api_tokens.get_token(record["id"]) is None
    assert _external_get_as_key("/api/external/v1/printers", key).status_code == 401
    # Recreating the name must not revive the old key.
    accounts.create_user("grandma", "secret12", "viewer")
    assert api_tokens.verify(key) is None


def test_an_orphaned_api_key_fails_closed(accounts):
    features.set_enabled("external_api", True)
    key, record = api_tokens.create("orphan", "read", owner="ghost")
    assert api_tokens.verify(key) is None
    assert all(t["id"] != record["id"] for t in api_tokens.list_tokens())
    assert _external_get_as_key("/api/external/v1/printers", key).status_code == 401


def test_an_orphaned_key_does_not_revive_when_the_name_is_recreated(accounts):
    key, record = api_tokens.create("orphan", "read", owner="ghost")
    assert api_tokens.verify(key) is None
    accounts.create_user("ghost", "secret12", "viewer")
    assert api_tokens.verify(key) is None
    assert api_tokens.get_token(record["id"]) is None
    assert all(t["id"] != record["id"] for t in api_tokens.list_tokens())


def test_revoke_orphans_removes_only_keys_without_an_owner(accounts):
    orphan_key, orphan = api_tokens.create("orphan", "read", owner="ghost")
    live_key, live = api_tokens.create("live", "read", owner="boss")
    unowned_key, unowned = api_tokens.create("legacy", "read")
    assert api_tokens.revoke_orphans() == 1
    assert api_tokens.verify(orphan_key) is None
    assert api_tokens.get_token(orphan["id"]) is None
    assert api_tokens.verify(live_key) is not None
    assert api_tokens.verify(unowned_key) is not None
    assert api_tokens.get_token(live["id"]) is not None
    assert api_tokens.get_token(unowned["id"]) is not None


def test_an_admin_password_reset_ends_the_users_sessions(accounts):
    boss = auth._create_session("boss")
    old = auth._create_session("grandma")
    assert _call_as("PATCH", "/api/users/grandma", boss, {"password": "newsecret1"})[0] == 200
    assert _call_as("GET", "/api/printers", old)[0] == 401
    assert _call_as("GET", "/api/printers", boss)[0] == 200


def test_changing_your_own_password_keeps_this_session_and_ends_the_others(accounts):
    import asyncio
    import httpx
    here, elsewhere = auth._create_session("grandma"), auth._create_session("grandma")
    async def go():
        app = _app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as c:
            r = await c.post("/api/change-password", json={"current_password": "secret12", "password": "newsecret1"},
                             headers={"Cookie": f"{auth.SESSION_COOKIE}={here}"})
            same = await c.get("/api/printers", headers={"Cookie": f"{auth.SESSION_COOKIE}={here}"})
            other = await c.get("/api/printers", headers={"Cookie": f"{auth.SESSION_COOKIE}={elsewhere}"})
            return r, same, other
    r, same, other = asyncio.run(go())
    assert r.status_code == 200 and same.status_code == 200 and other.status_code == 401
