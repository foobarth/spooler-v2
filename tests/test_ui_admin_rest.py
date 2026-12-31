"""ASGI tests for the UI account, settings, plugins, service, backups,
diagnostics and admin REST group (#184 slice 4).

These routes are native FastAPI handlers: the compatibility dispatcher must
not see them. They preserve the session/permission/own-user/visibility rules,
feature and plugin gates, Spooler error shapes, body limits, downloads and the
JSON models.
"""

import asyncio
import io
import json
import textwrap
import zipfile

import httpx
import pytest

import api_models
import api_tokens
import auth
import backup
import config
import dataset
import features
import forensics
from httpd import ui_admin as http_ui_admin
import persistence
import state
from httpd import transport
import update_check
import users
from notify import notifiers, push
from plugins import host as plugin_host

MAX = http_ui_admin.MAX_BODY


from push_keys import PUSH_ENDPOINT, PUSH_KEYS


class _Printer:
    def __init__(self, pid="p1", name=None):
        self.id = pid
        self.name = name or f"Printer {pid}"
        self.printer_type = "cc2"
        self.connected = True
        self.ip = "192.0.2.10" if pid == "p1" else "192.0.2.11"
        self.access_code = ""
        self.mainboard_id = ""
        self.attrs = {}
        self.status = {}
        self.camera_url = ""
        self.capabilities = frozenset()
        self.supports_upload = True
        self.upload_unsupported_reason = ""

    def to_dict(self):
        return {"id": self.id, "name": self.name, "printer_type": self.printer_type,
                "connected": self.connected, "state": "idle", "attrs": self.attrs}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    api_tokens.reset_failures()
    auth._sessions.clear()
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    for key in ("notifications", "notify_webpush", "service_log", "backup",
                "report_problem", "statistics", "camera"):
        features.set_enabled(key, True)
    yield
    auth._sessions.clear()
    api_tokens.reset_failures()


@pytest.fixture
def app():
    return transport.create_app()


@pytest.fixture
async def client(app):
    async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("10.0.0.9", 1234)),
            base_url="http://test") as c:
        yield c


def _cookie(username: str) -> str:
    return f"{auth.SESSION_COOKIE}={auth._create_session(username)}"


def _admin(username: str = "boss") -> str:
    users.create_user(username, "secret1", "admin")
    return _cookie(username)


def _role_user(username: str, permissions: list[str], printers="*") -> str:
    users.create_role(f"role-{username}", permissions, printers=printers)
    users.create_user(username, "secret1", f"role-{username}")
    return _cookie(username)


def _headers(cookie: str | None = None, **extra: str) -> dict[str, str]:
    headers = dict(extra)
    if cookie:
        headers["Cookie"] = cookie
    return headers


@pytest.fixture
def printers(monkeypatch):
    p1, p2 = _Printer("p1"), _Printer("p2")
    monkeypatch.setattr(state, "printers", {"p1": p1, "p2": p2})
    return p1, p2


# ── account, setup and features ─────────────────────────────────────────────

async def test_me_profile_is_native_own_data_visibility_and_model(client, printers):
    assert (await client.get("/api/me")).status_code == 401
    admin = _admin()
    worker = _role_user("worker", ["view"], printers=["p1"])
    push.add_subscription({"endpoint": PUSH_ENDPOINT + "a", "keys": PUSH_KEYS},
                          owner="worker", device="Worker phone")
    push.add_subscription({"endpoint": PUSH_ENDPOINT + "b", "keys": PUSH_KEYS},
                          owner="boss", device="Boss phone")
    persistence.append_history({
        "id": "a" * 32, "timestamp": "2026-12-09T10:00:00", "printer_id": "p1",
        "filename": "mine.gcode", "owner": "worker", "end_state": "complete",
        "filament_g": 20.0, "print_time_s": 3600,
    })
    persistence.append_history({
        "id": "b" * 32, "timestamp": "2026-12-09T11:00:00", "printer_id": "p2",
        "filename": "hidden.gcode", "owner": "worker", "end_state": "complete",
        "filament_g": 30.0, "print_time_s": 3600,
    })

    r = await client.get("/api/me", headers=_headers(worker))
    assert r.status_code == 200
    body = r.json()
    api_models.MeProfile.model_validate(body)
    assert body["user"] == "worker"
    assert [p["id"] for p in body["printers"]] == ["p1"]
    assert body["all_printers"] is False
    assert body["stats"]["prints"] == 1
    assert [d["name"] for d in body["devices"]] == ["Worker phone"]
    assert body["notifications"]["own_events"] is False

    r = await client.get("/api/me", headers=_headers(admin))
    body = r.json()
    api_models.MeProfile.model_validate(body)
    assert {p["id"] for p in body["printers"]} == {"p1", "p2"}
    assert body["all_printers"] is True
    assert [d["name"] for d in body["devices"]] == ["Boss phone"]


async def test_me_devices_own_user_only_and_sign_out_others(client, monkeypatch):
    boss = _admin()
    worker = _role_user("worker", ["view"], printers=["p1"])
    push.add_subscription({"endpoint": PUSH_ENDPOINT + "w", "keys": PUSH_KEYS},
                          owner="worker", device="Worker phone")
    push.add_subscription({"endpoint": PUSH_ENDPOINT + "b", "keys": PUSH_KEYS},
                          owner="boss", device="Boss phone")
    import me as me_mod
    dev_worker = me_mod.device_id(PUSH_ENDPOINT + "w")

    # Another user cannot remove the worker's device.
    r = await client.delete(f"/api/me/devices/{dev_worker}", headers=_headers(boss))
    assert r.status_code == 404 and r.json() == {"error": "No such device"}
    assert len(push._push_subs) == 2

    r = await client.delete(f"/api/me/devices/{dev_worker}", headers=_headers(worker))
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert [s["owner"] for s in push._push_subs] == ["boss"]
    api_models.OkResponse.model_validate(r.json())
    assert (await client.delete(f"/api/me/devices/{dev_worker}",
                                headers=_headers(worker))).status_code == 404

    # Signing out keeps the caller's session and ends the other sessions.
    current = auth._create_session("worker")
    other = auth._create_session("worker")
    assert auth._session_user(other) == "worker"
    cookie = f"{auth.SESSION_COOKIE}={current}"
    r = await client.post("/api/me/sign-out-others", headers={"Cookie": cookie})
    assert r.status_code == 200
    result = r.json()
    api_models.SignedOutOthersResponse.model_validate(result)
    assert result["ok"] is True and result["signed_out"] >= 1
    assert auth._session_user(current) == "worker"
    assert auth._session_user(other) == ""
    # Login off has no signed-in identity.
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    r = await client.post("/api/me/sign-out-others")
    assert r.status_code == 400 and r.json() == {"error": "Not signed in"}


async def test_features_get_patch_native_permission_validation_and_model(client):
    assert (await client.get("/api/features")).status_code == 401
    viewer = _role_user("viewer1", ["view"])
    r = await client.get("/api/features", headers=_headers(viewer))
    assert r.status_code == 200
    for item in r.json():
        api_models.FeatureInfo.model_validate(item)
    assert any(item["key"] == "camera" for item in r.json())

    body = {"key": "dataset_collection", "enabled": True}
    r = await client.patch("/api/features", headers=_headers(viewer), json=body)
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "settings.manage"}
    admin = _admin()
    assert features.is_enabled("dataset_collection") is False
    r = await client.patch("/api/features", headers=_headers(admin), json=body)
    assert r.status_code == 200
    data = r.json()
    api_models.FeatureUpdateResponse.model_validate(data)
    assert data["ok"] is True and features.is_enabled("dataset_collection") is True

    r = await client.patch("/api/features", headers=_headers(admin),
                           json={"key": "nope", "enabled": True})
    assert r.status_code == 400 and "Unknown feature" in r.json()["error"]
    api_models.ErrorResponse.model_validate(r.json())
    r = await client.patch("/api/features", headers=_headers(admin),
                           json={"key": "camera", "enabled": "yes"})
    assert r.status_code == 400 and r.json() == {
        "error": 'Expected {"key": str, "enabled": bool}'}


async def test_onboarding_security_status_models_and_validation(client):
    admin = _admin()
    users.create_user("other", "secret1", "viewer")
    assert (await client.get("/api/onboarding")).status_code == 401
    r = await client.get("/api/onboarding", headers=_headers(admin))
    assert r.status_code == 200
    status = r.json()
    api_models.OnboardingStatus.model_validate(status)
    assert status["steps"]["users"] is True

    r = await client.post("/api/onboarding", headers=_headers(admin),
                          json={"done": True})
    assert r.status_code == 200 and r.json()["show"] is False
    api_models.OnboardingStatus.model_validate(r.json())
    r = await client.post("/api/onboarding", headers=_headers(admin),
                          json={"done": "yes"})
    assert r.status_code == 400 and r.json() == {
        "error": '"done" must be true or false'}

    r = await client.get("/api/security-status", headers=_headers(admin))
    assert r.status_code == 200 and r.json() == {"auth_enabled": True}
    api_models.SecurityStatusResponse.model_validate(r.json())
    assert (await client.get("/api/security-status")).status_code == 401


# ── notifications, channels and push ────────────────────────────────────────

async def test_notification_settings_and_my_notifications_native(client, monkeypatch):
    admin = _admin()
    kid = _role_user("kid", ["view"])
    r = await client.get("/api/notification-settings", headers=_headers(kid))
    assert r.status_code == 200
    api_models.NotificationSettings.model_validate(r.json())

    r = await client.post("/api/notification-settings", headers=_headers(kid),
                          json={"finished": {"enabled": True}})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "settings.manage"}
    r = await client.post("/api/notification-settings", headers=_headers(admin),
                          json={"finished": {"enabled": True}})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert push.load_notif_settings()["finished"]["enabled"] is True
    r = await client.post("/api/notification-settings", headers=_headers(admin),
                          json=[])
    assert r.status_code == 400 and r.json() == {"error": "Expected a JSON object"}

    r = await client.get("/api/my-notifications", headers=_headers(kid))
    assert r.status_code == 200
    mine = r.json()
    api_models.MyNotifications.model_validate(mine)
    assert mine["custom"] is False and mine["events"]["finished"] is True
    r = await client.post("/api/my-notifications", headers=_headers(kid),
                          json={"events": {"finished": False, "bogus": True}})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert push.user_event_choices("kid") == {"finished": False}
    r = await client.post("/api/my-notifications", headers=_headers(kid),
                          json={"events": "no"})
    assert r.status_code == 400 and r.json() == {"error": "events must be an object"}

    features.set_enabled("notifications", False)
    r = await client.get("/api/notification-settings", headers=_headers(kid))
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "notifications"}


async def test_my_channels_routes_own_user_secrets_and_test(client, monkeypatch,
                                                          bundled_channel_host):
    admin = _admin()
    kid = _role_user("kid", ["view"])
    r = await client.get("/api/my-channels", headers=_headers(kid))
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "notify.channels"}

    users.update_role("role-kid", permissions=["view", "notify.channels"])
    r = await client.patch("/api/my-channels", headers=_headers(kid), json={
        "channel": "discord", "enabled": True,
        "values": {"webhook": "https://discord.com/api/webhooks/1/hush-xyz"},
    })
    assert r.status_code == 200
    data = r.json()
    api_models.MyChannelUpdateResponse.model_validate(data)
    assert data["channels"]["discord"]["configured"] is True
    assert "hush-xyz" not in json.dumps(data)
    r = await client.get("/api/my-channels", headers=_headers(kid))
    assert r.status_code == 200
    describe = r.json()
    api_models.MyChannelsResponse.model_validate(describe)
    assert describe["channels"]["discord"]["fields"][0]["set"] is True
    assert "hush-xyz" not in json.dumps(describe)

    r = await client.post("/api/my-channels/ntfy/test", headers=_headers(kid))
    assert r.status_code == 400
    api_models.MyChannelTestResponse.model_validate(r.json())
    assert r.json()["ok"] is False and "settings" in r.json()["message"]
    assert (await client.post("/api/my-channels/nope/test",
                              headers=_headers(kid))).status_code == 404

    r = await client.patch("/api/my-channels", headers=_headers(kid), json={
        "channel": "ntfy", "enabled": True, "values": {"topic": "kid-topic"}})
    assert r.status_code == 200
    sent = []
    monkeypatch.setattr(http_ui_admin.notify, "send_test",
                        lambda channel, user=None: sent.append((channel, user)))
    r = await client.post("/api/my-channels/ntfy/test", headers=_headers(kid))
    assert r.status_code == 200 and r.json()["ok"] is True
    assert sent == [("ntfy", "kid")]
    from notify import channel_settings
    active = dict(channel_settings.user_channels_active("kid"))
    assert active["ntfy"]["topic"] == "kid-topic"
    api_models.MyChannelTestResponse.model_validate(r.json())
    monkeypatch.setattr(http_ui_admin.notify, "send_test",
                        lambda *a, **k: (_ for _ in ()).throw(
                            notifiers.NotifierError("down")))
    r = await client.post("/api/my-channels/ntfy/test", headers=_headers(kid))
    assert r.status_code == 502 and r.json() == {"ok": False, "message": "down"}


async def test_push_subscribe_unsubscribe_test_and_limits(client, monkeypatch):
    monkeypatch.setattr(push.socket, "getaddrinfo",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("no DNS")))
    admin = _admin()
    kid = _role_user("kid", ["view"])
    assert (await client.post("/api/push-subscribe", json={"endpoint": "x"})).status_code == 401
    r = await client.post("/api/push-subscribe", headers=_headers(kid), json={})
    assert r.status_code == 400 and r.json() == {"error": "Missing endpoint"}
    for bad in (
        {"endpoint": "http://fcm.googleapis.com/fcm/send/kid", "keys": PUSH_KEYS},
        {"endpoint": "https://127.0.0.1/push", "keys": PUSH_KEYS},
        {"endpoint": "https://192.0.2.10/push", "keys": PUSH_KEYS},
        {"endpoint": "https://push.invalid/kid", "keys": PUSH_KEYS},
        {"endpoint": "https://fcm.googleapis.com/fcm/send/kid", "keys": {"p256dh": "a"}},
        {"endpoint": "https://fcm.googleapis.com/fcm/send/kid"},
        {"endpoint": "https://user@fcm.googleapis.com/fcm/send/kid", "keys": PUSH_KEYS},
    ):
        r = await client.post("/api/push-subscribe", headers=_headers(kid), json=bad)
        assert r.status_code == 400, bad
    assert push._push_subs == []
    r = await client.post("/api/push-subscribe",
                          headers={"Cookie": kid, "User-Agent": "Mozilla/5.0 Chrome/120"},
                          json={"endpoint": PUSH_ENDPOINT + "kid", "keys": PUSH_KEYS})
    assert r.status_code == 200 and r.json() == {"ok": True}
    api_models.PushResponse.model_validate(r.json())
    assert push._push_subs[-1]["owner"] == "kid"
    assert push._push_subs[-1]["device"] == "Chrome"

    r = await client.post("/api/push-test", headers=_headers(admin))
    assert r.status_code == 400 and r.json() == {"error": "No push subscriptions registered"}
    sent = []
    monkeypatch.setattr(http_ui_admin, "WEBPUSH_AVAILABLE", True)
    monkeypatch.setattr(http_ui_admin, "send_push_all",
                        lambda title, body, owner=None: sent.append(owner))
    r = await client.post("/api/push-test", headers=_headers(kid))
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert sent == ["kid"]
    monkeypatch.setattr(http_ui_admin, "WEBPUSH_AVAILABLE", False)
    r = await client.post("/api/push-test", headers=_headers(kid))
    assert r.status_code == 503

    r = await client.post("/api/push-unsubscribe", headers=_headers(kid),
                          json={"endpoint": PUSH_ENDPOINT + "kid"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert push._push_subs == []
    features.set_enabled("notify_webpush", False)
    r = await client.post("/api/push-subscribe", headers=_headers(kid),
                          json={"endpoint": PUSH_ENDPOINT + "x", "keys": PUSH_KEYS})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "notify_webpush"}


async def test_push_unsubscribe_only_removes_the_callers_own_subscription(client):
    admin = _admin()
    kid = _role_user("kid", ["view"])
    push.add_subscription({"endpoint": PUSH_ENDPOINT + "boss", "keys": PUSH_KEYS},
                          owner="boss")
    push.add_subscription({"endpoint": PUSH_ENDPOINT + "kid", "keys": PUSH_KEYS},
                          owner="kid")
    r = await client.post("/api/push-unsubscribe", headers=_headers(kid),
                          json={"endpoint": PUSH_ENDPOINT + "boss"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert [s["endpoint"].rsplit("/", 1)[1] for s in push._push_subs] == ["boss", "kid"]
    r = await client.post("/api/push-unsubscribe", headers=_headers(kid),
                          json={"endpoint": PUSH_ENDPOINT + "kid"})
    assert r.status_code == 200
    assert [s["endpoint"].rsplit("/", 1)[1] for s in push._push_subs] == ["boss"]
    r = await client.post("/api/push-unsubscribe", headers=_headers(admin),
                          json={"endpoint": PUSH_ENDPOINT + "boss"})
    assert r.status_code == 200
    assert push._push_subs == []


async def test_push_subscriptions_are_capped_per_owner(client):
    kid = _role_user("kid", ["view"])
    for i in range(push.MAX_SUBSCRIPTIONS_PER_OWNER):
        push.add_subscription({"endpoint": PUSH_ENDPOINT + f"kid{i}", "keys": PUSH_KEYS},
                              owner="kid")
    r = await client.post("/api/push-subscribe", headers=_headers(kid),
                          json={"endpoint": PUSH_ENDPOINT + "extra", "keys": PUSH_KEYS})
    assert r.status_code == 400
    assert "At most" in r.json()["error"]
    assert len(push._push_subs) == push.MAX_SUBSCRIPTIONS_PER_OWNER
    # Updating an existing device still works at the cap.
    r = await client.post("/api/push-subscribe", headers=_headers(kid),
                          json={"endpoint": PUSH_ENDPOINT + "kid0", "keys": PUSH_KEYS})
    assert r.status_code == 200
    # Another owner has their own allowance.
    push.add_subscription({"endpoint": PUSH_ENDPOINT + "boss", "keys": PUSH_KEYS},
                          owner="boss")
    assert len(push._push_subs) == push.MAX_SUBSCRIPTIONS_PER_OWNER + 1


# ── users, roles and API keys ───────────────────────────────────────────────

async def test_users_and_roles_routes_native_models_and_errors(client):
    admin = _admin()
    kid = _role_user("kid", ["view"])
    assert (await client.get("/api/users")).status_code == 401
    r = await client.get("/api/users", headers=_headers(kid))
    assert r.status_code == 403 and r.json() == {"error": "forbidden", "need": "users.manage"}
    r = await client.get("/api/users", headers=_headers(admin))
    assert r.status_code == 200
    listing = r.json()
    api_models.UsersListResponse.model_validate(listing)
    assert listing["current"] == "boss"

    r = await client.post("/api/users", headers=_headers(admin), json={
        "username": "newkid", "password": "secret1", "role": "viewer",
        "printers": ["p1"]})
    assert r.status_code == 200
    api_models.UserResponse.model_validate(r.json())
    assert r.json()["user"]["role"] == "viewer"
    r = await client.post("/api/users", headers=_headers(admin), json={
        "username": "newkid", "password": "secret1", "role": "viewer"})
    assert r.status_code == 400 and "already exists" in r.json()["error"]

    r = await client.patch("/api/users/newkid", headers=_headers(admin),
                           json={"role": "operator", "printers": None})
    assert r.status_code == 200 and r.json()["user"]["role"] == "operator"
    api_models.UserResponse.model_validate(r.json())
    assert users.get_user("newkid")["printers"] is None
    other_session = auth._create_session("newkid")
    r = await client.patch("/api/users/newkid", headers=_headers(admin),
                           json={"password": "newsecret1"})
    assert r.status_code == 200
    assert auth._session_user(other_session) == ""
    r = await client.patch("/api/users/newkid", headers=_headers(admin),
                           json={"role": "missing"})
    assert r.status_code == 400 and "Unknown role" in r.json()["error"]

    r = await client.delete("/api/users/newkid", headers=_headers(admin))
    assert r.status_code == 200 and r.json() == {"ok": True}
    api_models.OkResponse.model_validate(r.json())
    assert users.get_user("newkid") is None

    r = await client.get("/api/roles", headers=_headers(kid))
    assert r.status_code == 403
    r = await client.get("/api/roles", headers=_headers(admin))
    assert r.status_code == 200
    roles = r.json()
    api_models.RolesListResponse.model_validate(roles)
    assert any(p["key"] == "users.manage" for p in roles["permissions"])

    r = await client.post("/api/roles", headers=_headers(admin), json={
        "name": "printonly", "label": "Print only",
        "permissions": ["view", "print.queue"], "printers": ["p1"]})
    assert r.status_code == 200
    api_models.RoleCreateResponse.model_validate(r.json())
    assert r.json()["role"] == {"name": "printonly"}
    r = await client.post("/api/roles", headers=_headers(admin), json={
        "name": "printonly", "permissions": ["view"]})
    assert r.status_code == 400 and "already exists" in r.json()["error"]
    r = await client.patch("/api/roles/printonly", headers=_headers(admin),
                           json={"permissions": ["view"], "label": "View only"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    role = next(x for x in users.list_roles() if x["name"] == "printonly")
    assert role["permissions"] == ["view"] and role["label"] == "View only"
    r = await client.patch("/api/roles/missing", headers=_headers(admin), json={})
    assert r.status_code == 400 and r.json() == {"error": "No such role."}
    r = await client.delete("/api/roles/printonly", headers=_headers(admin))
    assert r.status_code == 200 and r.json() == {"ok": True}
    r = await client.delete("/api/roles/printonly", headers=_headers(admin))
    assert r.status_code == 400 and r.json() == {"error": "No such role."}


async def test_api_tokens_routes_native_models_rotation_and_revoke(client, printers):
    admin = _admin()
    viewer = _role_user("viewer1", ["view"])
    assert (await client.get("/api/api-tokens")).status_code == 401
    r = await client.get("/api/api-tokens", headers=_headers(viewer))
    assert r.status_code == 200 and r.json() == {
        "tokens": [], "max": api_tokens.MAX_TOKENS}
    r = await client.get("/api/api-tokens", headers=_headers(admin))
    assert r.status_code == 200
    listing = r.json()
    api_models.ApiTokensListResponse.model_validate(listing)
    assert listing == {"tokens": [], "max": api_tokens.MAX_TOKENS}

    r = await client.post("/api/api-tokens", headers=_headers(admin), json={
        "name": "program", "scope": "read"})
    assert r.status_code == 200
    created = r.json()
    api_models.ApiTokenCreateResponse.model_validate(created)
    assert created["key"].startswith("spl_")
    rec = created["token"]
    assert rec["owner"] == "boss" and rec["printers"] == "*"

    r = await client.post(f"/api/api-tokens/{rec['id']}/rotate",
                          headers=_headers(admin))
    assert r.status_code == 200
    rotated = r.json()
    api_models.ApiTokenRotateResponse.model_validate(rotated)
    assert rotated["previous"]["id"] == rec["id"]
    assert rotated["previous"]["expires_at"] and rotated["token"]["expires_at"] is None
    r = await client.post(f"/api/api-tokens/{rec['id']}/rotate",
                          headers=_headers(admin))
    assert r.status_code == 400 and r.json() == {
        "error": "This key is already being replaced."}
    r = await client.post("/api/api-tokens/deadbeef/rotate", headers=_headers(admin))
    assert r.status_code == 404 and r.json() == {"error": "No such key"}

    r = await client.delete(f"/api/api-tokens/{rotated['token']['id']}",
                            headers=_headers(admin))
    assert r.status_code == 200 and r.json() == {"ok": True}
    r = await client.delete(f"/api/api-tokens/{rotated['token']['id']}",
                            headers=_headers(admin))
    assert r.status_code == 404 and r.json() == {"error": "No such key"}

    # Validation and body limits keep the Spooler error shape.
    r = await client.post("/api/api-tokens", headers=_headers(admin),
                          json={"name": "", "scope": "read"})
    assert r.status_code == 400 and "name" in r.json()["error"]
    r = await client.post(
        "/api/api-tokens",
        headers={"Cookie": admin, "Content-Length": str(MAX + 1)}, content=b"{}")
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}


async def test_api_keys_people_see_and_rotate_their_own_admins_see_all(client, printers):
    admin = _admin()
    viewer = _role_user("viewer1", ["view"])
    other = _role_user("other1", ["view", "history.edit", "print.request"])
    manager = _role_user("manager1", ["view", "apitokens.manage"])

    # Creating keys stays behind apitokens.manage; people still see, rotate
    # and revoke keys they own.
    r = await client.post("/api/api-tokens", headers=_headers(viewer),
                          json={"name": "mine", "scope": "read"})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "apitokens.manage"}
    _, mine = api_tokens.create("mine", "read", printers="*", owner="viewer1")
    r = await client.post("/api/api-tokens", headers=_headers(admin),
                          json={"name": "boss-key", "scope": "read"})
    assert r.status_code == 200
    boss_key = r.json()["token"]

    # Someone else sees none of them and cannot rotate or revoke them.
    r = await client.get("/api/api-tokens", headers=_headers(other))
    assert r.status_code == 200 and r.json()["tokens"] == []
    for method, path in (("post", f"/api/api-tokens/{mine['id']}/rotate"),
                         ("delete", f"/api/api-tokens/{mine['id']}"),
                         ("post", f"/api/api-tokens/{boss_key['id']}/rotate"),
                         ("delete", f"/api/api-tokens/{boss_key['id']}")):
        r = await client.request(method, path, headers=_headers(other))
        assert r.status_code == 404 and r.json() == {"error": "No such key"}

    r = await client.get("/api/api-tokens", headers=_headers(viewer))
    assert [t["id"] for t in r.json()["tokens"]] == [mine["id"]]
    r = await client.get("/api/api-tokens", headers=_headers(admin))
    assert {t["id"] for t in r.json()["tokens"]} == {mine["id"], boss_key["id"]}
    r = await client.get("/api/api-tokens", headers=_headers(manager))
    assert {t["id"] for t in r.json()["tokens"]} == {mine["id"], boss_key["id"]}

    # People rotate and revoke their own keys.
    r = await client.post(f"/api/api-tokens/{mine['id']}/rotate", headers=_headers(viewer))
    assert r.status_code == 200
    rotated = r.json()["token"]
    assert rotated["owner"] == "viewer1"
    r = await client.delete(f"/api/api-tokens/{rotated['id']}", headers=_headers(viewer))
    assert r.status_code == 200 and r.json() == {"ok": True}

    # A key with no recorded owner (made before v3) is only for managers.
    _, legacy = api_tokens.create("legacy", "read")
    r = await client.get("/api/api-tokens", headers=_headers(viewer))
    assert all(t["id"] != legacy["id"] for t in r.json()["tokens"])
    r = await client.get("/api/api-tokens", headers=_headers(manager))
    assert legacy["id"] in [t["id"] for t in r.json()["tokens"]]
    r = await client.post(f"/api/api-tokens/{legacy['id']}/rotate",
                          headers=_headers(viewer))
    assert r.status_code == 404


# ── plugins and plugin UI ───────────────────────────────────────────────────

PLUGIN_MANIFEST = """
[settings]
schema = 1
[[settings.fields]]
key = "url"
type = "url"
label = "URL"
default = "https://example.com"
[[settings.fields]]
key = "token"
type = "password"
label = "Token"
[settings.actions.ping]
label = "Ping"
fields = ["url"]

[notify]
burst = 3
per_hour = 10
[[notify.templates]]
id = "notice"
label = "Notice"
title = "Hello {value}"
body = "{value}"

[[ui]]
slot = "nav.page"
label = "Dryer"
icon = "thermometer"
permission = "view"
"""

PLUGIN_ENTRY = """
async def on_ping(payload):
    return {"ok": True, "message": payload["values"].get("url", "")}

def on_page(payload):
    return {"ok": True, "message": "page"}

def setup(core):
    core.on("action:ping", on_ping)
    core.on("action:page", on_page)
"""


@pytest.fixture
async def plugin_env(monkeypatch):
    root = persistence.DATA_DIR / "plugins"
    d = root / "example"
    d.mkdir(parents=True)
    (d / "plugin.toml").write_text(
        'id = "example"\nname = "Example"\nversion = "1.0.0"\napi_version = 1\n'
        'entry = "plugin.py"\n' + textwrap.dedent(PLUGIN_MANIFEST))
    (d / "plugin.py").write_text(textwrap.dedent(PLUGIN_ENTRY))
    h = plugin_host.PluginHost(root, bundled_directory=root / "bundled",
                                   long_timeout=1, short_timeout=1)
    await h.load_all()
    monkeypatch.setattr(plugin_host, "host", h)
    return h


def _plugin_zip(plugin_id="fresh"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("plugin.toml",
                    f'id = "{plugin_id}"\nname = "Fresh"\nversion = "1.0.0"\n'
                    'api_version = 1\nentry = "plugin.py"\n')
        zf.writestr("plugin.py", "def setup(core):\n    pass\n")
    return buf.getvalue()


def _multipart(data: bytes):
    boundary = b"----spooler-test-boundary"
    body = (
        b"--" + boundary + b"\r\n"
        b'Content-Disposition: form-data; name="file"; filename="fresh.zip"\r\n'
        b"Content-Type: application/zip\r\n\r\n" + data +
        b"\r\n--" + boundary + b"--\r\n")
    return body, f"multipart/form-data; boundary={boundary.decode()}"


async def test_plugins_list_ui_settings_actions_and_models(client, plugin_env, printers):
    viewer = _role_user("viewer1", ["view"])
    admin = _admin()
    installer = _role_user("installer1", ["view", "plugins.install"])
    setter = _role_user("setter1", ["view", "settings.manage"])
    assert (await client.get("/api/plugins")).status_code == 401
    r = await client.get("/api/plugins", headers=_headers(viewer))
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "plugins.install"}

    # The Plugins page entry follows plugins.install. An installer without
    # settings.manage gets the plugin list without the settings form's data;
    # settings.manage alone reads and edits a plugin's settings directly.
    r = await client.get("/api/plugins", headers=_headers(setter))
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "plugins.install"}
    r = await client.get("/api/plugins", headers=_headers(installer))
    assert r.status_code == 200
    listed = r.json()["plugins"][0]
    assert listed["id"] == "example" and listed["schema"] == 1
    assert listed["fields"] == [] and listed["actions"] == [] and listed["groups"] == []
    r = await client.patch("/api/plugins/example/settings", headers=_headers(installer),
                           json={"values": {"url": "https://nope.example"}})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "settings.manage"}
    r = await client.get("/api/plugins/example/settings", headers=_headers(setter))
    assert r.status_code == 200 and [f["key"] for f in r.json()["fields"]] == ["url", "token"]
    r = await client.patch("/api/plugins/example/settings", headers=_headers(setter),
                           json={"values": {"url": "https://setter.example"}})
    assert r.status_code == 200
    r = await client.patch("/api/plugins/example/settings", headers=_headers(admin),
                           json={"values": {"url": "https://example.com"}})

    r = await client.get("/api/plugins", headers=_headers(admin))
    assert r.status_code == 200
    listing = r.json()
    api_models.PluginListResponse.model_validate(listing)
    assert [p["id"] for p in listing["plugins"]] == ["example"]
    assert listing["upload_enabled"] is True

    r = await client.get("/api/plugins/example/settings", headers=_headers(admin))
    assert r.status_code == 200
    view = r.json()
    api_models.PluginView.model_validate(view)
    assert [f["key"] for f in view["fields"]] == ["url", "token"]
    assert next(f for f in view["fields"] if f["key"] == "token")["set"] is False

    r = await client.patch("/api/plugins/example/settings", headers=_headers(admin),
                           json={"values": {"url": "https://other.example",
                                            "token": "s3cret-value"}})
    assert r.status_code == 200
    patched = r.json()
    api_models.PluginSettingsPatchResponse.model_validate(patched)
    assert set(patched["changed"]) == {"url", "token"}
    assert "s3cret-value" not in json.dumps(patched)
    r = await client.patch("/api/plugins/example/settings", headers=_headers(admin),
                           json={"values": []})
    assert r.status_code == 400
    r = await client.patch("/api/plugins/missing/settings", headers=_headers(admin),
                           json={})
    assert r.status_code == 404 and r.json() == {"error": "Plugin not found"}

    r = await client.patch("/api/plugins/example/notify", headers=_headers(admin),
                           json={"enabled": True})
    assert r.status_code == 200
    consent = r.json()
    api_models.PluginNotifyPatchResponse.model_validate(consent)
    assert consent == {"ok": True, "plugin_id": "example", "enabled": True}
    r = await client.patch("/api/plugins/example/notify", headers=_headers(admin),
                           json={"enabled": "yes"})
    assert r.status_code == 400 and r.json() == {
        "error": 'Expected {"enabled": true or false}'}
    r = await client.patch("/api/plugins/missing/notify", headers=_headers(admin),
                           json={"enabled": True})
    assert r.status_code == 404 and r.json() == {"error": "Plugin not found"}

    r = await client.post("/api/plugins/example/actions/ping", headers=_headers(admin),
                          json={"values": {"url": "https://typed.example"}})
    assert r.status_code == 200
    api_models.PluginActionResult.model_validate(r.json())
    assert r.json() == {"ok": True, "message": "https://typed.example"}

    # A UI card action uses the resolved item permission and printer context.
    r = await client.get("/api/ui", headers=_headers(viewer))
    assert r.status_code == 200
    snapshot = r.json()
    api_models.PluginUISnapshot.model_validate(snapshot)
    assert any(slot["slot"] == "nav.page" and slot["label"] == "Dryer"
               for slot in snapshot["slots"])
    r = await client.get("/api/ui", headers=_headers(admin))
    assert r.status_code == 200 and any(slot["plugin_id"] == "example" for slot in r.json()["slots"])

    r = await client.post("/api/plugins/example/actions/page", headers=_headers(admin),
                          json={"printer_id": "p1"})
    assert r.status_code == 400  # not a card action; no such settings/UI action
    r = await client.post("/api/plugins/missing/actions/ping", headers=_headers(admin),
                          json={})
    assert r.status_code == 404 and r.json() == {"error": "Plugin not found"}
    r = await client.post("/api/plugins/missing/actions/ping", headers=_headers(viewer),
                          json={})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "settings.manage"}


async def test_plugin_install_confirm_discard_uninstall_native(client, plugin_env,
                                                                monkeypatch):
    admin = _admin()
    viewer = _role_user("viewer1", ["view"])
    raw, ctype = _multipart(_plugin_zip())
    assert (await client.post("/api/plugins/install", content=raw,
                              headers={"Content-Type": ctype})).status_code == 401
    r = await client.post("/api/plugins/install", headers=_headers(viewer,
                          **{"Content-Type": ctype}), content=raw)
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "plugins.install"}

    r = await client.post("/api/plugins/install",
                          headers=_headers(admin, **{"Content-Type": ctype}),
                          content=raw)
    assert r.status_code == 200
    preview = r.json()
    api_models.PluginInstallPreview.model_validate(preview)
    assert preview["manifest"]["id"] == "fresh"
    token = preview["token"]

    # Upload switch and login are required for discard/confirm as well.
    monkeypatch.setenv("SPOOLER_PLUGIN_UPLOAD", "0")
    r = await client.delete(f"/api/plugins/install/{token}", headers=_headers(admin))
    assert r.status_code == 403 and "disabled" in r.json()["error"].lower()
    monkeypatch.setenv("SPOOLER_PLUGIN_UPLOAD", "1")

    r = await client.delete(f"/api/plugins/install/{token}", headers=_headers(admin))
    assert r.status_code == 200 and r.json() == {"ok": True}
    r = await client.delete(f"/api/plugins/install/{token}", headers=_headers(admin))
    assert r.status_code == 404 and r.json() == {"error": "No such upload"}

    raw, ctype = _multipart(_plugin_zip())
    r = await client.post("/api/plugins/install",
                          headers=_headers(admin, **{"Content-Type": ctype}),
                          content=raw)
    token = r.json()["token"]
    r = await client.post(f"/api/plugins/install/{token}", headers=_headers(admin))
    assert r.status_code == 200
    installed = r.json()
    api_models.PluginInstallResult.model_validate(installed)
    assert installed["ok"] is True and installed["id"] == "fresh"
    assert "fresh" in plugin_env.plugins

    r = await client.delete("/api/plugins/fresh", headers=_headers(admin))
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert "fresh" not in plugin_env.plugins
    r = await client.delete("/api/plugins/missing", headers=_headers(admin))
    assert r.status_code == 404 and r.json() == {"error": "Plugin not found"}

    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    r = await client.delete("/api/plugins/example")
    assert r.status_code == 403 and "login" in r.json()["error"].lower()
    assert "example" in plugin_env.plugins


async def test_plugin_install_and_uninstall_have_timeouts(client, plugin_env,
                                                            monkeypatch):
    admin = _admin()
    monkeypatch.setattr(http_ui_admin, "PLUGIN_OP_TIMEOUT_S", 0.01)

    async def hang(*args, **kwargs):
        await asyncio.sleep(10)

    monkeypatch.setattr(http_ui_admin.plugin_install, "confirm", hang)
    r = await client.post("/api/plugins/install/token", headers=_headers(admin))
    assert r.status_code == 500 and "Install failed" in r.json()["error"]

    monkeypatch.setattr(http_ui_admin.plugin_install, "uninstall", hang)
    r = await client.delete("/api/plugins/example", headers=_headers(admin))
    assert r.status_code == 500 and "Could not remove the plugin" in r.json()["error"]


# ── integrations, updates and dataset labels ────────────────────────────────

async def test_integrations_routes_native_models_and_validation(client, monkeypatch):
    admin = _admin()
    kid = _role_user("kid", ["view"])
    assert (await client.get("/api/integrations")).status_code == 401
    r = await client.get("/api/integrations", headers=_headers(kid))
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "settings.manage"}
    r = await client.get("/api/integrations", headers=_headers(admin))
    assert r.status_code == 200
    data = r.json()
    api_models.IntegrationsResponse.model_validate(data)
    assert "spoolman" in data["tests"] and "webpush" in data["tests"]
    assert data["server_settings"]["DATA_DIR"] == str(persistence.DATA_DIR)

    r = await client.patch("/api/integrations", headers=_headers(admin), json={
        "values": {"quiet_hours.start": "07:00", "quiet_hours.end": "22:00"}})
    assert r.status_code == 200
    api_models.IntegrationsPatchResponse.model_validate(r.json())
    assert config.get("quiet_hours.start") == "07:00"
    r = await client.patch("/api/integrations", headers=_headers(admin), json={
        "values": {"quiet_hours.start": "08:00", "quiet_hours.end": "08:00"}})
    assert r.status_code == 400 and "different" in r.json()["error"]
    r = await client.patch("/api/integrations", headers=_headers(admin), json={
        "values": {"nope": 1}})
    assert r.status_code == 400 and r.json() == {
        "error": "Some fields could not be updated", "fields": {"nope": "Unknown field"}}
    api_models.ErrorResponse.model_validate(r.json())
    r = await client.patch("/api/integrations", headers=_headers(admin), json={
        "values": []})
    assert r.status_code == 400 and r.json() == {
        "error": 'Expected {"values": {...}, "clear": [...]}'}

    monkeypatch.setattr(http_ui_admin, "test_spoolman_connection",
                        lambda: {"ok": True, "message": "Connected"})
    r = await client.post("/api/integrations/spoolman/test", headers=_headers(admin))
    assert r.status_code == 200
    api_models.IntegrationTestResponse.model_validate(r.json())
    assert r.json() == {"ok": True, "message": "Connected"}
    assert config.last_test_result("spoolman")["message"] == "Connected"

    features.set_enabled("spaghetti_detection", False)
    r = await client.post("/api/integrations/spaghetti/test", headers=_headers(admin))
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "spaghetti_detection"}
    features.set_enabled("spaghetti_detection", True)
    monkeypatch.setattr(http_ui_admin, "grab_jpeg", lambda url: None)
    monkeypatch.setattr(http_ui_admin.spaghetti, "test_connection",
                        lambda jpeg=None: {"ok": False, "message": "no detector"})
    # The detector has nothing to do with Spoolman, so it can be tested without it.
    features.set_enabled("spoolman", False)
    r = await client.post("/api/integrations/spaghetti/test", headers=_headers(admin))
    assert r.status_code == 200 and r.json() == {"ok": False, "message": "no detector"}
    features.set_enabled("spoolman", True)
    api_models.IntegrationTestResponse.model_validate(r.json())

    monkeypatch.setattr(http_ui_admin.notify, "send_test",
                        lambda channel, get=None: None)
    r = await client.post("/api/integrations/webpush/test", headers=_headers(admin))
    assert r.status_code == 200 and r.json() == {"ok": True, "message": "Test message sent."}
    features.set_enabled("notify_webpush", False)
    r = await client.post("/api/integrations/webpush/test", headers=_headers(admin))
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "notify_webpush"}
    r = await client.post("/api/integrations/nope/test", headers=_headers(admin))
    assert r.status_code == 404 and r.json() == {"error": "Not found"}
    r = await client.post("/api/integrations/webpush/test", headers=_headers(kid))
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "settings.manage"}


async def test_update_status_and_skip_native_feature_and_validation(client, monkeypatch):
    admin = _admin()
    assert (await client.get("/api/update-status")).status_code == 401
    monkeypatch.setattr(update_check, "footer_notices", lambda: {
        "version": "3.0.0", "channel": None,
        "update": {"version": "3.1.0", "url": "https://example.invalid/r",
                   "notes": "Changes"},
        "moved": {"image": "ghcr.io/example/new:latest"},
    })
    r = await client.get("/api/update-status", headers=_headers(admin))
    assert r.status_code == 200
    api_models.UpdateStatusResponse.model_validate(r.json())
    assert r.json()["update"]["version"] == "3.1.0"

    features.set_enabled("update_check", False)
    r = await client.post("/api/update-skip", headers=_headers(admin),
                          json={"version": "3.1.0"})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "update_check"}
    features.set_enabled("update_check", True)
    viewer = _role_user("viewer1", ["view"])
    r = await client.post("/api/update-skip", headers=_headers(viewer),
                          json={"version": "3.1.0"})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "settings.manage"}
    skipped = []
    monkeypatch.setattr(http_ui_admin.update_check, "skip", skipped.append)
    r = await client.post("/api/update-skip", headers=_headers(admin),
                          json={"version": "3.1.0"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert skipped == ["3.1.0"]
    api_models.OkResponse.model_validate(r.json())
    r = await client.post("/api/update-skip", headers=_headers(admin), content=b"[]")
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}


async def test_dataset_label_route_native_gate_validation_and_conflict(
        client, printers, monkeypatch):
    admin = _admin()
    r = await client.post("/api/dataset/label", headers=_headers(admin),
                          json={"printer_id": "p1", "label": "ok"})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "dataset_collection"}
    features.set_enabled("dataset_collection", True)
    viewer = _role_user("viewer1", ["view"])
    r = await client.post("/api/dataset/label", headers=_headers(viewer),
                          json={"printer_id": "p1", "label": "ok"})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "maintenance"}
    maint = _role_user("maint1", ["view", "maintenance"], printers=["p1"])
    r = await client.post("/api/dataset/label", headers=_headers(maint),
                          json={"printer_id": "p2", "label": "ok"})
    assert r.status_code == 404 and r.json() == {"error": "Unknown printer"}
    r = await client.post("/api/dataset/label", headers=_headers(admin), json=[])
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}
    r = await client.post("/api/dataset/label", headers=_headers(admin),
                          json={"printer_id": "missing", "label": "ok"})
    assert r.status_code == 404 and r.json() == {"error": "Unknown printer"}
    labelled = []
    monkeypatch.setattr(http_ui_admin.dataset, "label_now",
                        lambda printer, label: labelled.append((printer.id, label)))
    r = await client.post("/api/dataset/label", headers=_headers(admin),
                          json={"printer_id": "p1", "label": "ok"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert labelled == [("p1", "ok")]
    r = await client.post("/api/dataset/label", headers=_headers(maint),
                          json={"printer_id": "p1", "label": "ok"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert labelled[-1] == ("p1", "ok")
    monkeypatch.setattr(http_ui_admin.dataset, "label_now",
                        lambda printer, label: (_ for _ in ()).throw(
                            dataset.DatasetError("Not printing")))
    r = await client.post("/api/dataset/label", headers=_headers(admin),
                          json={"printer_id": "p1", "label": "ok"})
    assert r.status_code == 409 and r.json() == {"error": "Not printing"}


# ── service logbook ─────────────────────────────────────────────────────────

async def test_service_overview_hides_hidden_printers_and_needs_view(client, printers):
    import service as service_log
    admin = _admin()
    worker = _role_user("worker", ["view"], printers=["p1"])
    empty = _role_user("noview", [])
    service_log.add_task("p1", "Lube p1", 10)
    service_log.add_task("p2", "Lube p2", 10)
    service_log.add_log("p2", "nozzle", "hidden note")
    persistence.append_history({
        "id": "e" * 32, "timestamp": "2026-01-01T10:00:00", "printer_id": "p2",
        "printer_name": "Printer p2", "filename": "hidden.gcode", "end_state": "error",
        "error_code": 704, "error_message": "Hidden error",
    })
    persistence.append_history({
        "id": "f" * 32, "timestamp": "2026-01-02T10:00:00", "printer_id": "removed-printer",
        "printer_name": "Removed", "filename": "old.gcode", "end_state": "error",
        "error_code": 101, "error_message": "Error from removed printer",
    })

    r = await client.get("/api/service", headers=_headers(worker))
    assert r.status_code == 200
    book = r.json()
    assert [p["id"] for p in book["printers"]] == ["p1"]
    assert [t["name"] for t in book["tasks"]] == ["Lube p1"]
    assert book["log"] == [] and book["errors"] == []
    assert "p2" not in str(book)

    r = await client.get("/api/service", headers=_headers(admin))
    book = r.json()
    assert {p["id"] for p in book["printers"]} == {"p1", "p2"}
    assert {t["name"] for t in book["tasks"]} == {"Lube p1", "Lube p2"}
    assert {e["error_message"] for e in book["errors"]} == {
        "Hidden error", "Error from removed printer"}

    r = await client.get("/api/service", headers=_headers(empty))
    assert r.status_code == 403 and r.json() == {"error": "forbidden", "need": "view"}


async def test_service_writes_respect_printer_visibility(client, printers):
    import service as service_log
    admin = _admin()
    worker = _role_user("worker", ["view", "maintenance"], printers=["p1"])
    p2_task = service_log.add_task("p2", "Hidden", 10)
    p2_log = service_log.add_log("p2", "other", "hidden note")

    for path, body in (
        ("/api/service/tasks", {"printer_id": "p2", "name": "x", "interval": 10}),
        ("/api/service/log", {"printer_id": "p2", "kind": "other", "note": "x"}),
        ("/api/service/hours", {"printer_id": "p2", "hours": 99}),
    ):
        r = await client.post(path, headers=_headers(worker), json=body)
        assert r.status_code == 404 and r.json() == {"error": "Printer not found"}, path
    assert service_log.print_hours("p2") == 0
    assert [t["name"] for t in service_log.overview({"p2": "CC1"})["tasks"]] == ["Hidden"]

    for what, item_id in (("tasks", p2_task["id"]), ("log", p2_log["id"])):
        r = await client.delete(f"/api/service/{what}/{item_id}", headers=_headers(worker))
        assert r.status_code == 404 and r.json() == {"error": "Not found"}
    assert service_log.item_printer_id("tasks", p2_task["id"]) == "p2"
    assert service_log.item_printer_id("log", p2_log["id"]) == "p2"

    r = await client.post("/api/service/tasks", headers=_headers(worker),
                          json={"printer_id": "p1", "name": "Mine", "interval": 10})
    assert r.status_code == 200
    r = await client.delete(f"/api/service/tasks/{p2_task['id']}", headers=_headers(admin))
    assert r.status_code == 200


async def test_service_routes_native_permission_models_and_errors(client, printers):
    admin = _admin()
    kid = _role_user("kid", ["view"])
    assert (await client.get("/api/service")).status_code == 401
    r = await client.get("/api/service", headers=_headers(kid))
    assert r.status_code == 200
    api_models.ServiceBook.model_validate(r.json())
    assert r.json()["printers"][0]["id"] == "p1"

    r = await client.post("/api/service/tasks", headers=_headers(kid), json={
        "printer_id": "p1", "name": "Lube", "interval": 10})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "maintenance"}
    r = await client.post("/api/service/tasks", headers=_headers(admin), json={
        "printer_id": "p1", "name": "Lube", "interval": 10})
    assert r.status_code == 200
    added = r.json()
    api_models.ServiceTaskResponse.model_validate(added)
    task_id = added["item"]["id"]
    r = await client.get("/api/service", headers=_headers(admin))
    assert r.status_code == 200
    book = r.json()
    api_models.ServiceBook.model_validate(book)
    assert book["tasks"][0]["name"] == "Lube"
    assert book["printers"][0]["hours"] == 0
    r = await client.post("/api/service/tasks", headers=_headers(admin), json={
        "printer_id": "p1", "name": "Bad", "interval": "abc"})
    assert r.status_code == 400 and "whole number" in r.json()["error"]
    r = await client.post("/api/service/tasks", headers=_headers(admin), json=[])
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}

    r = await client.post("/api/service/log", headers=_headers(admin), json={
        "printer_id": "p1", "kind": "other", "note": "done", "task_id": task_id})
    assert r.status_code == 200
    entry = r.json()
    api_models.ServiceLogResponse.model_validate(entry)
    log_id = entry["item"]["id"]
    r = await client.post("/api/service/hours", headers=_headers(admin), json={
        "printer_id": "p1", "hours": 12.5})
    assert r.status_code == 200
    hours = r.json()
    api_models.ServiceHoursResponse.model_validate(hours)
    assert hours["item"]["hours"] == 12.5
    r = await client.post("/api/service/hours", headers=_headers(admin), json={
        "printer_id": "p1", "hours": "abc"})
    assert r.status_code == 400

    r = await client.delete(f"/api/service/tasks/{task_id}", headers=_headers(admin))
    assert r.status_code == 200 and r.json() == {"ok": True}
    r = await client.delete(f"/api/service/tasks/{task_id}", headers=_headers(admin))
    assert r.status_code == 404 and r.json() == {"error": "Not found"}
    r = await client.delete(f"/api/service/log/{log_id}", headers=_headers(admin))
    assert r.status_code == 200
    r = await client.delete(f"/api/service/nope/{log_id}", headers=_headers(admin))
    assert r.status_code == 404

    r = await client.get("/api/service", headers=_headers(admin))
    api_models.ServiceBook.model_validate(r.json())
    features.set_enabled("service_log", False)
    assert (await client.get("/api/service", headers=_headers(admin))).status_code == 403
    assert (await client.post("/api/service/tasks", headers=_headers(admin),
                              json={})).status_code == 403


# ── backups and restore ─────────────────────────────────────────────────────

async def test_backup_routes_native_zip_download_list_and_restore(
        client, printers, monkeypatch):
    (persistence.DATA_DIR / "printers.json").write_text(json.dumps([{"id": "p1"}]))
    admin = _admin()
    viewer = _role_user("viewer1", ["view"])
    r = await client.get("/api/backup", headers=_headers(viewer))
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "backup.manage"}

    r = await client.get("/api/backup?include_secrets=1", headers=_headers(admin))
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    assert 'attachment; filename="spooler-backup-' in r.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        manifest = json.loads(zf.read("manifest.json"))
    api_models.BackupManifest.model_validate(manifest)
    assert manifest["includes_secrets"] is True

    features.set_enabled("backup", False)
    r = await client.get("/api/backup", headers=_headers(admin))
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "backup"}
    features.set_enabled("backup", True)

    path = backup.make_automatic_backup("daily")
    assert path is not None
    r = await client.get("/api/backups", headers=_headers(admin))
    assert r.status_code == 200
    listing = r.json()
    for item in listing:
        api_models.BackupFile.model_validate(item)
    assert [b["name"] for b in listing] == [path.name]

    r = await client.get(f"/api/backups/{path.name}", headers=_headers(admin))
    assert r.status_code == 200 and r.content == path.read_bytes()
    assert r.headers["content-type"] == "application/zip"
    assert (await client.get("/api/backups/missing.zip",
                             headers=_headers(admin))).status_code == 404

    r = await client.post("/api/restore", headers=_headers(admin))
    assert r.status_code == 400 and r.json() == {"error": "No file uploaded"}
    r = await client.post("/api/restore", headers={
        "Cookie": admin, "Content-Length": "-1"}, content=b"x")
    assert r.status_code == 400 and r.json() == {"error": "No file uploaded"}
    r = await client.post("/api/restore", headers=_headers(admin), content=b"not zip")
    assert r.status_code == 400 and "zip" in r.json()["error"].lower()
    api_models.ErrorResponse.model_validate(r.json())

    # A valid backup restores files and schedules the controlled restart.
    stages = []
    monkeypatch.setattr(http_ui_admin, "_schedule_restart",
                        lambda: stages.append("restart"))
    r = await client.post("/api/restore", headers=_headers(admin),
                          content=path.read_bytes())
    assert r.status_code == 200, r.text
    restored = r.json()
    api_models.RestoreResponse.model_validate(restored)
    assert restored["ok"] is True and stages == ["restart"]
    assert json.loads((persistence.DATA_DIR / "printers.json").read_text()) == [{"id": "p1"}]

    # Restore body limit keeps the 413 error shape.
    monkeypatch.setattr(http_ui_admin, "MAX_BODY", 10)
    r = await client.post("/api/restore", headers=_headers(admin),
                          content=b"x" * 11)
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}


async def test_generic_ui_json_limit_is_one_mib_and_covers_chunked_bodies(client):
    admin = _admin()

    async def big():
        yield b'{"x":"' + b"a" * (1024 * 1024) + b'"}'

    r = await client.patch("/api/features", headers=_headers(admin), content=big())
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}


async def test_personal_notification_json_limit_is_64_kib(client):
    admin = _admin()

    async def big():
        yield b'{"events":{"x":' + b"a" * (64 * 1024) + b'}}'

    r = await client.post("/api/my-notifications", headers=_headers(admin), content=big())
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}


async def test_backup_temp_zip_is_cleaned_up_after_stream(client, monkeypatch):
    admin = _admin()
    data = b"PK\x05\x06" + b"\x00" * 18
    tmp = persistence.DATA_DIR / "streamed-backup.zip"
    tmp.write_bytes(data)
    monkeypatch.setattr(
        http_ui_admin, "_create_backup_temp",
        lambda *args: (tmp, {"spooler_version": "3.0.0", "includes_secrets": False}, None))
    r = await client.get("/api/backup", headers=_headers(admin))
    assert r.status_code == 200 and r.content == data
    assert not tmp.exists()


# ── diagnostics and storage ─────────────────────────────────────────────────

async def test_diagnostics_and_storage_native_models_and_visibility(client, printers):
    admin = _admin()
    tech = _role_user("tech", ["view", "maintenance"], printers=["p1"])
    assert (await client.get("/api/diagnostics")).status_code == 401
    r = await client.get("/api/diagnostics", headers=_headers(tech))
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    assert r.headers["content-disposition"] == 'attachment; filename="spooler-diagnostics.txt"'
    assert r.headers["cache-control"] == "no-store"
    text = r.text
    assert "== Storage ==" in text and "printer_1" in text and "p2" not in text

    features.set_enabled("report_problem", False)
    r = await client.get("/api/diagnostics", headers=_headers(admin))
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "report_problem"}
    features.set_enabled("report_problem", True)

    r = await client.get("/api/storage", headers=_headers(tech))
    assert r.status_code == 200
    report = r.json()
    api_models.StorageReport.model_validate(report)
    assert [p["id"] for p in report["printers"]] == ["p1"]
    r = await client.get("/api/storage", headers=_headers(_role_user("plain", ["view"])))
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "maintenance"}
    r = await client.get("/api/storage", headers=_headers(admin))
    assert r.status_code == 200
    assert {p["id"] for p in r.json()["printers"]} == {"p1", "p2"}


# ── forensics ───────────────────────────────────────────────────────────────

async def test_forensics_routes_native_visibility_models_and_bundles(client, printers):
    admin = _admin()
    tech = _role_user("tech", ["view", "maintenance"], printers=["p1"])
    viewer = _role_user("viewer1", ["view"])
    assert (await client.get("/api/forensics")).status_code == 401
    r = await client.get("/api/forensics", headers=_headers(viewer))
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "maintenance"}
    r = await client.get("/api/forensics", headers=_headers(tech))
    assert r.status_code == 200
    api_models.ForensicsStatus.model_validate(r.json())

    r = await client.post("/api/forensics/start", headers=_headers(tech),
                          json={"printer_id": "p1", "note": "probe", "raw": True})
    assert r.status_code == 200
    started = r.json()
    api_models.ForensicsStartResponse.model_validate(started)
    sid = started["session"]["id"]
    forensics.record("printer.cc2", "event", "note", {"x": 1}, printer_id="p1")
    forensics.record_wire("p1", "cc2_mqtt", "tx", '{"method": 1020}',
                          decoded={"method": 1020}, method=1020)
    r = await client.post("/api/forensics/start", headers=_headers(tech),
                          json={"printer_id": "p2"})
    assert r.status_code == 404 and r.json() == {"error": "Printer not found"}
    r = await client.post("/api/forensics/start", headers=_headers(tech), json=[])
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}

    r = await client.get("/api/forensics/recent?limit=5", headers=_headers(tech))
    assert r.status_code == 200
    api_models.ForensicsRecent.model_validate(r.json())
    r = await client.get("/api/forensics/recent?limit=x", headers=_headers(tech))
    assert r.status_code == 400 and r.json() == {"error": "limit must be a number"}
    r = await client.get("/api/forensics/recent?printer=p2", headers=_headers(tech))
    assert r.status_code == 404 and r.json() == {"error": "Printer not found"}

    r = await client.post("/api/forensics/stop", headers=_headers(tech),
                          json={"id": sid})
    assert r.status_code == 200
    api_models.ForensicsStopResponse.model_validate(r.json())
    r = await client.post("/api/forensics/stop", headers=_headers(tech),
                          json={"id": sid})
    assert r.status_code == 404

    r = await client.get(f"/api/forensics/export?id={sid}", headers=_headers(tech))
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert r.headers["cache-control"] == "no-store"
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        assert "manifest.json" in zf.namelist()
    r = await client.get(f"/api/forensics/export?id={sid}&raw=1",
                         headers=_headers(tech))
    assert r.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        assert "raw.ndjson" in zf.namelist()
    r = await client.get("/api/forensics/export?id=missing", headers=_headers(tech))
    assert r.status_code == 404

    r = await client.post("/api/forensics/captures/enabled", headers=_headers(tech),
                          json={"enabled": True})
    assert r.status_code == 200
    api_models.ForensicsCapturesEnabledResponse.model_validate(r.json())
    r = await client.post("/api/forensics/captures/enabled", headers=_headers(tech),
                          json={"enabled": "yes"})
    assert r.status_code == 400 and r.json() == {
        "error": "enabled must be true or false"}
    rec = forensics.capture("eta_jump", {"layer": 2}, printer_id="p1")
    hidden = forensics.capture("eta_jump", {"layer": 3}, printer_id="p2")
    await forensics.flush_captures()
    r = await client.get(f"/api/forensics/captures/{rec['id']}", headers=_headers(tech))
    assert r.status_code == 200
    api_models.ForensicsCaptureResponse.model_validate(r.json())
    r = await client.get(f"/api/forensics/captures/{hidden['id']}", headers=_headers(tech))
    assert r.status_code == 404
    r = await client.get(f"/api/forensics/captures/{rec['id']}/download",
                         headers=_headers(tech))
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert r.headers["cache-control"] == "no-store"
    r = await client.delete(f"/api/forensics/captures/{rec['id']}",
                            headers=_headers(tech))
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert {c["id"] for c in forensics.list_captures()} == {hidden["id"]}

    r = await client.delete(f"/api/forensics/sessions/{sid}", headers=_headers(tech))
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert (await client.delete(f"/api/forensics/sessions/{sid}",
                                headers=_headers(tech))).status_code == 404

    # Hidden sessions are not visible to the restricted technician.
    r = await client.post("/api/forensics/start", headers=_headers(admin),
                          json={"printer_id": "p2", "note": "boss"})
    sid2 = r.json()["session"]["id"]
    r = await client.get("/api/forensics", headers=_headers(tech))
    assert all(s["id"] != sid2 for s in r.json()["active"])
    r = await client.delete(f"/api/forensics/sessions/{sid2}", headers=_headers(tech))
    assert r.status_code == 404


# ── transport-level behaviour ───────────────────────────────────────────────

async def test_cors_options_unknown_api_and_body_limit(client, monkeypatch):
    r = await client.options("/api/users")
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "*"
    assert "DELETE" in r.headers["access-control-allow-methods"]
    assert "Authorization" in r.headers["access-control-allow-headers"]

    admin = _admin()
    r = await client.get("/api/does-not-exist")
    assert r.status_code == 401 and r.json() == {"error": "Unauthorized"}
    r = await client.get("/api/does-not-exist", headers=_headers(admin))
    assert r.status_code == 404 and r.json() == {"error": "Not found"}

    r = await client.post("/api/users", headers={
        "Cookie": admin, "Content-Length": str(MAX + 1)}, content=b"{}")
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}
    r = await client.patch("/api/integrations", headers={
        "Cookie": admin, "Content-Length": str(MAX + 1)}, content=b"{}")
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}
