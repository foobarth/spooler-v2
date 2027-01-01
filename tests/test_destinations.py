"""Core-owned notification destinations, transports, migration and commands choice (#502)."""

from __future__ import annotations

import asyncio
import json
import shutil
import stat
import textwrap
from pathlib import Path

import httpx
import pytest

import auth
import backup
import config
import notify
import persistence
from httpd import transport
from notify import destinations, notifiers
from plugins import host as host_mod
from plugins import manifest as manifest_mod
import users


def _call(method, path, cookie=None, body=None):
    raw = json.dumps(body).encode() if body is not None else b""
    headers = {"Content-Length": str(len(raw))}
    if cookie:
        headers["Cookie"] = f"{auth.SESSION_COOKIE}={cookie}"

    async def go():
        app = transport.create_app()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
                base_url="http://test") as c:
            return await c.request(method, path, headers=headers, content=raw)

    r = asyncio.run(go())
    try:
        data = r.json() if r.content else None
    except Exception:
        data = None
    return r.status_code, data


@pytest.fixture
def login(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("boss", "secret1", "admin")
    users.create_user("kid", "secret1", "operator")
    users.update_role("operator", permissions=["view", "notify.channels"])
    yield {"boss": auth._create_session("boss"), "kid": auth._create_session("kid")}
    auth._sessions.clear()


def _create(cookie, transport_key, name, **extra):
    return _call("POST", "/api/destinations", cookie,
                 {"transport": transport_key, "name": name, **extra})


def test_destination_store_encrypts_secrets_and_validates_fields(bundled_channel_host, login):
    status, data = _create(login["boss"], "ntfy", "Alerts", share_credentials=False,
                           values={"url": "https://ntfy.example", "topic": "alerts",
                                   "token": "tk_secret_token"})
    assert status == 200, data
    dest = data["destination"]
    assert dest["configured"] is True and dest["active"] is True
    assert {f["key"]: f for f in dest["fields"]}["token"]["set"] is True
    assert "tk_secret_token" not in json.dumps(data)
    raw = destinations.destinations_path().read_text()
    assert "tk_secret_token" not in raw
    assert stat.S_IMODE(destinations.destinations_path().stat().st_mode) == 0o600
    stored = next(d for d in destinations.shared_destinations() if d.id == dest["id"])
    settings, configured, _ = destinations.resolve(stored)
    assert configured and settings["token"] == "tk_secret_token"
    assert "https://ntfy.example" in raw

    # Unknown field and invalid URL fail with actionable messages.
    status, data = _call("PATCH", f"/api/destinations/{dest['id']}", login["boss"],
                         {"values": {"nope": "x"}})
    assert status == 400 and "no field" in data["error"]
    status, data = _call("PATCH", f"/api/destinations/{dest['id']}", login["boss"],
                         {"values": {"url": "ftp://bad.example"}})
    assert status == 400 and "http:// or https://" in data["error"]

    # A blank secret keeps the old value; clear removes it.
    status, data = _call("PATCH", f"/api/destinations/{dest['id']}", login["boss"],
                         {"values": {"token": ""}})
    assert status == 200 and stored.secrets["token"]
    status, data = _call("PATCH", f"/api/destinations/{dest['id']}", login["boss"],
                         {"clear": ["token"]})
    stored = next(d for d in destinations.shared_destinations() if d.id == dest["id"])
    assert status == 200 and "token" not in stored.secrets


def test_shareable_manifest_rules_and_legacy_fallback_alias(tmp_path, caplog):
    base = """id = "org.example.chat"
name = "Example"
version = "1.0.0"
api_version = 1
entry = "plugin.py"
"""

    def load(block):
        d = tmp_path / "p"
        d.mkdir(exist_ok=True)
        (d / "plugin.toml").write_text(base + block)
        (d / "plugin.py").write_text("def setup(core):\n    pass\n")
        return manifest_mod.load(d)

    good = load("""
[channel]
key = "org.example.chat"
label = "Chat"
[[channel.shared_fields]]
key = "token"
type = "password"
label = "Token"
shareable = true
[[channel.user_fields]]
key = "target"
type = "string"
label = "Target"
[[channel.user_fields]]
key = "token"
type = "password"
label = "Own token"
shareable = true
""")
    assert good.channel.shared_field("token").shareable is True
    assert good.channel.user_field("token").shareable is True

    with pytest.raises(manifest_mod.PluginError, match="shareable needs a shared field"):
        load("""
[channel]
key = "org.example.missing"
label = "Chat"
[[channel.user_fields]]
key = "token"
type = "password"
label = "Own token"
shareable = true
""")
    with pytest.raises(manifest_mod.PluginError, match="shareable needs a shareable shared field"):
        load("""
[channel]
key = "org.example.half"
label = "Chat"
[[channel.shared_fields]]
key = "token"
type = "password"
label = "Token"
[[channel.user_fields]]
key = "token"
type = "password"
label = "Own token"
shareable = true
""")

    with caplog.at_level("WARNING"):
        legacy = load("""
[channel]
key = "org.example.legacy"
label = "Chat"
[[channel.shared_fields]]
key = "token"
type = "password"
label = "Token"
[[channel.user_fields]]
key = "token"
type = "password"
label = "Own token"
fallback_shared = true
""")
    assert legacy.channel.user_field("token").shareable is True
    assert legacy.channel.shared_field("token").shareable is True
    assert "fallback_shared is deprecated" in caplog.text

    # Bundled manifests expose shareable fields, not hidden fallback.
    for plugin, key in (("spooler.notify.telegram", "token"),
                        ("spooler.notify.ntfy", "url"),
                        ("spooler.notify.ntfy", "token")):
        m = manifest_mod.load(host_mod.bundled_plugins_dir() / plugin)
        assert m.channel.shared_field(key).shareable is True
        assert m.channel.user_field(key).shareable is True


def test_share_credentials_is_unique_and_borrowers_need_confirmation(bundled_channel_host, login):
    boss = login["boss"]
    status, a = _create(boss, "telegram", "Workshop", share_credentials=True,
                        values={"token": "111:shared-token", "chat_id": "-100"})
    assert status == 200, a
    a_id = a["destination"]["id"]
    status, b = _create(boss, "telegram", "Family",
                        values={"token": "222:other-token", "chat_id": "-200"})
    assert status == 200, b
    b_id = b["destination"]["id"]

    # A second sharing destination is rejected, never silently switched.
    status, data = _call("PATCH", f"/api/destinations/{b_id}", boss,
                         {"share_credentials": True})
    assert status == 409 and "already shares" in data["error"]
    assert destinations.describe(destinations.shared_destinations()[0] if
                                 destinations.shared_destinations()[0].id == a_id else
                                 destinations.shared_destinations()[1])["share_credentials"]

    # Personal destination borrows the shared token and keeps its own chat ID.
    status, data = _call("POST", "/api/my-destinations", login["kid"], {
        "transport": "telegram", "name": "My Telegram",
        "use_shared_credentials": True, "values": {"chat_id": "42"}})
    assert status == 200, data
    personal_id = data["destination"]["id"]
    assert data["destination"]["configured"] is True
    fields = {f["key"]: f for f in data["destination"]["fields"]}
    assert fields["token"]["borrowed"] is True and fields["chat_id"]["value"] == "42"
    personal = next(d for d in destinations.personal_destinations("kid")
                    if d.id == personal_id)
    assert "token" not in personal.secrets  # borrowed, not copied

    # Turning sharing off/deleting needs confirmation when borrowers exist.
    status, data = _call("PATCH", f"/api/destinations/{a_id}", boss,
                         {"share_credentials": False})
    assert status == 409 and data["borrowers"] == 1
    assert destinations.describe(personal)["configured"] is True
    status, data = _call("PATCH", f"/api/destinations/{a_id}", boss,
                         {"share_credentials": False, "confirm_borrowers": True})
    assert status == 200
    status, data = _call("GET", "/api/destinations", boss)
    off = next(d for d in data["destinations"] if d["id"] == a_id)
    assert off["share_credentials"] is False and off["borrowers"] == 0
    status, data = _call("GET", "/api/my-destinations", login["kid"])
    mine = next(d for d in data["destinations"] if d["id"] == personal_id)
    assert mine["configured"] is False and mine["state"] == "unconfigured"
    assert "Shared credentials" in (mine["reason"] or "")
    assert destinations.active_personal_targets("kid") == []

    # Share again, then deletion also needs confirmation.
    status, _ = _call("PATCH", f"/api/destinations/{a_id}", boss,
                      {"share_credentials": True})
    assert status == 200
    status, data = _call("DELETE", f"/api/destinations/{a_id}", boss)
    assert status == 409 and data["borrowers"] == 1
    status, data = _call("DELETE", f"/api/destinations/{a_id}?confirm_borrowers=1", boss)
    assert status == 200
    personal = next(d for d in destinations.personal_destinations("kid")
                    if d.id == personal_id)
    assert personal.use_shared_credentials is True
    assert destinations.describe(personal)["configured"] is False


def test_personal_destination_reports_shared_credentials_available_before_opting_in(
        bundled_channel_host, login):
    boss, kid = login["boss"], login["kid"]
    status, data = _call("POST", "/api/my-destinations", kid, {
        "transport": "telegram", "name": "Mine", "values": {"chat_id": "42"}})
    assert status == 200 and data["destination"]["configured"] is False
    dest_id = data["destination"]["id"]
    assert data["destination"]["shared_credentials_available"] is False
    status, _ = _create(boss, "telegram", "Workshop", share_credentials=True,
                        values={"token": "111:shared-token", "chat_id": "-100"})
    assert status == 200
    status, data = _call("GET", "/api/my-destinations", kid)
    mine = next(d for d in data["destinations"] if d["id"] == dest_id)
    assert mine["use_shared_credentials"] is False
    assert mine["shared_credentials_available"] is True


def test_borrowers_count_only_the_shared_destination_that_shares(
        bundled_channel_host, login):
    boss, kid = login["boss"], login["kid"]
    status, shared = _create(boss, "telegram", "Workshop", share_credentials=True,
                             values={"token": "111:shared-token", "chat_id": "-100"})
    assert status == 200
    shared_id = shared["destination"]["id"]
    status, other = _create(boss, "telegram", "Family",
                            values={"token": "222:other-token", "chat_id": "-200"})
    assert status == 200
    other_id = other["destination"]["id"]
    status, _ = _call("POST", "/api/my-destinations", kid, {
        "transport": "telegram", "name": "My Telegram",
        "use_shared_credentials": True, "values": {"chat_id": "42"}})
    assert status == 200
    status, data = _call("GET", "/api/destinations", boss)
    counts = {d["id"]: d["borrowers"] for d in data["destinations"]}
    assert counts[shared_id] == 1
    assert counts[other_id] == 0
    # The second destination does not need borrower confirmation to change or delete.
    status, data = _call("PATCH", f"/api/destinations/{other_id}", boss,
                         {"enabled": False})
    assert status == 200
    status, data = _call("DELETE", f"/api/destinations/{other_id}", boss)
    assert status == 200


def test_personal_destination_needs_explicit_shared_source_and_own_fields(bundled_channel_host, login):
    kid = login["kid"]
    status, data = _call("POST", "/api/my-destinations", kid, {
        "transport": "telegram", "name": "Mine",
        "use_shared_credentials": True, "values": {"chat_id": "42"}})
    assert status == 400 and "shared" in data["error"].lower()
    status, data = _call("POST", "/api/my-destinations", kid, {
        "transport": "telegram", "name": "Mine", "values": {"chat_id": "42"}})
    assert status == 200 and data["destination"]["configured"] is False
    dest_id = data["destination"]["id"]
    status, data = _call("PATCH", f"/api/my-destinations/{dest_id}", kid,
                         {"use_shared_credentials": True})
    assert status == 400  # no sharing shared destination yet
    status, _ = _create(login["boss"], "telegram", "Workshop", share_credentials=True,
                        values={"token": "111:shared-token", "chat_id": "-100"})
    assert status == 200
    status, data = _call("PATCH", f"/api/my-destinations/{dest_id}", kid,
                         {"use_shared_credentials": True})
    assert status == 200 and data["destination"]["configured"] is True
    status, data = _call("PATCH", f"/api/my-destinations/{dest_id}", kid,
                         {"use_shared_credentials": False})
    assert status == 200 and data["destination"]["configured"] is False
    status, data = _call("PATCH", f"/api/my-destinations/{dest_id}", kid,
                         {"values": {"token": "222:own-token"}})
    assert status == 200 and data["destination"]["configured"] is True
    own = next(d for d in destinations.personal_destinations("kid") if d.id == dest_id)
    assert own.secrets["token"]


def test_notification_url_policy_allows_local_by_default_and_blocks_metadata(
        bundled_channel_host, login):
    boss, kid = login["boss"], login["kid"]
    # Private, LAN and loopback addresses work by default for ordinary users.
    status, data = _call("POST", "/api/my-destinations", kid, {
        "transport": "ntfy", "name": "LAN",
        "values": {"url": "http://10.0.0.5:8080", "topic": "t"}})
    assert status == 200, data
    status, data = _call("POST", "/api/my-destinations", kid, {
        "transport": "webhook", "name": "Home Assistant",
        "values": {"url": "http://127.0.0.1:8123/webhook/x"}})
    assert status == 200, data
    # Link-local and metadata addresses are never allowed, including secret URL fields.
    for url in ("http://169.254.169.254/latest", "http://100.100.100.200/latest",
                " http://169.254.169.254/latest"):
        status, data = _call("POST", "/api/my-destinations", kid, {
            "transport": "webhook", "name": "IMDS", "values": {"url": url}})
        assert status == 400 and "link-local" in data["error"], (url, data)
    status, data = _create(boss, "webhook", "Shared IMDS",
                           values={"url": "http://169.254.169.254/latest"})
    assert status == 400 and "link-local" in data["error"]
    status, data = _call("POST", "/api/my-destinations", kid, {
        "transport": "webhook", "name": "Bad port",
        "values": {"url": "http://192.0.2.10:bad/hook"}})
    assert status == 400 and "port" in data["error"].lower()


def test_admin_can_switch_off_local_notification_urls_for_ordinary_users(
        bundled_channel_host, login):
    boss, kid = login["boss"], login["kid"]
    config.set("notify.allow_local_urls", False)
    for url in ("http://10.0.0.5:8080", "http://127.0.0.1:8123/hook",
                "http://localhost:8123/hook"):
        status, data = _call("POST", "/api/my-destinations", kid, {
            "transport": "ntfy", "name": "Local",
            "values": {"url": url, "topic": "t"}})
        assert status == 400 and "private" in data["error"].lower(), (url, data)
    # Password-typed URL fields (webhook, Discord, Mattermost) follow the policy.
    for transport_key, field in (("webhook", "url"), ("discord", "webhook"),
                                 ("mattermost", "webhook")):
        status, data = _call("POST", "/api/my-destinations", kid, {
            "transport": transport_key, "name": "Local",
            "values": {field: "http://10.0.0.5/hook"}})
        assert status == 400 and "private" in data["error"].lower(), (transport_key, data)
    # The legacy personal channel endpoint applies the same policy.
    status, data = _call("PATCH", "/api/my-channels", kid, {
        "channel": "ntfy", "values": {"url": "http://10.0.0.5", "topic": "t"}})
    assert status == 400 and "private" in data["error"].lower()
    # Public addresses still work for ordinary users.
    status, data = _call("POST", "/api/my-destinations", kid, {
        "transport": "ntfy", "name": "Public",
        "values": {"url": "https://192.0.2.10", "topic": "t"}})
    assert status == 200, data
    # Admins' own destinations and shared destinations may still be local.
    status, data = _call("POST", "/api/my-destinations", boss, {
        "transport": "ntfy", "name": "Boss LAN",
        "values": {"url": "http://10.0.0.5", "topic": "b"}})
    assert status == 200, data
    status, data = _create(boss, "ntfy", "Shared LAN",
                           values={"url": "http://10.0.0.5", "topic": "s"})
    assert status == 200, data


def test_url_policy_checks_every_resolved_address(bundled_channel_host, login, monkeypatch):
    import ipaddress
    from notify import url_policy
    kid = login["kid"]
    config.set("notify.allow_local_urls", False)
    answers = {
        "lan.example": [ipaddress.ip_address("10.0.0.5")],
        "public.example": [ipaddress.ip_address("192.0.2.10")],
        "mixed.example": [ipaddress.ip_address("192.0.2.10"),
                          ipaddress.ip_address("127.0.0.1")],
        "unresolved.example": [],
    }
    monkeypatch.setattr(url_policy, "_resolve",
                        lambda host, port: answers.get(host, []))

    def create(host):
        return _call("POST", "/api/my-destinations", kid, {
            "transport": "ntfy", "name": host,
            "values": {"url": f"http://{host}", "topic": "t"}})

    status, data = create("lan.example")
    assert status == 400 and "private" in data["error"].lower()
    status, data = create("public.example")
    assert status == 200, data
    status, data = create("mixed.example")
    assert status == 400 and "private" in data["error"].lower()
    status, data = create("unresolved.example")
    assert status == 200, data


def test_switching_off_local_urls_also_blocks_existing_personal_destinations(
        bundled_channel_host, login, monkeypatch):
    from notify import channel_settings
    kid = login["kid"]
    status, data = _call("POST", "/api/my-destinations", kid, {
        "transport": "ntfy", "name": "LAN",
        "values": {"url": "http://10.0.0.5", "topic": "t"}})
    assert status == 200, data
    dest_id = data["destination"]["id"]
    config.set("notify.allow_local_urls", False)
    sent = []
    monkeypatch.setattr(channel_settings, "send_destination",
                        lambda dest, n, settings, host_obj=None: sent.append(dest.id))
    status, data = _call("POST", f"/api/my-destinations/{dest_id}/test", kid)
    assert status == 502 and data["ok"] is False
    assert "private" in data["message"].lower()
    assert sent == []
    stored = destinations.get_destination(dest_id, "kid")
    with pytest.raises(notifiers.NotifierError, match="private"):
        notifiers.send_destination(stored, notify.test_notification())


def test_borrowed_shared_local_url_stays_allowed_when_switch_is_off(
        bundled_channel_host, login, monkeypatch):
    from notify import channel_settings
    boss, kid = login["boss"], login["kid"]
    status, data = _create(boss, "ntfy", "Home ntfy", share_credentials=True,
                           values={"url": "http://10.0.0.5", "topic": "shared",
                                   "token": "tk_secret_token"})
    assert status == 200, data
    status, data = _call("POST", "/api/my-destinations", kid, {
        "transport": "ntfy", "name": "Borrowed", "use_shared_credentials": True,
        "values": {"topic": "mine"}})
    assert status == 200, data
    dest_id = data["destination"]["id"]
    config.set("notify.allow_local_urls", False)
    sent = []
    monkeypatch.setattr(channel_settings, "send_destination",
                        lambda dest, n, settings, host_obj=None: sent.append(
                            (dest.id, settings["url"])))
    status, data = _call("POST", f"/api/my-destinations/{dest_id}/test", kid)
    assert status == 200 and data["ok"] is True
    assert sent == [(dest_id, "http://10.0.0.5")]


def test_transport_catalog_and_core_destination_scopes(bundled_channel_host, login, monkeypatch):
    boss = login["boss"]
    status, data = _call("GET", "/api/transports", boss)
    assert status == 200
    by_key = {t["key"]: t for t in data["transports"]}
    assert by_key["webpush"]["source"] == "core" and by_key["webpush"]["scopes"] == ["personal"]
    assert by_key["mqtt"]["source"] == "core" and by_key["mqtt"]["scopes"] == ["shared"]
    assert "telegram" in by_key and by_key["telegram"]["source"] == "plugin"
    assert "token" in by_key["telegram"]["shareable_fields"]
    assert "personal" in by_key["telegram"]["scopes"]
    assert by_key["mqtt"]["destination_count"] == 1

    # Browser push devices and MQTT personal destinations are refused.
    status, data = _create(boss, "webpush", "Browser")
    assert status == 400 and "browser" in data["error"].lower()
    status, data = _call("POST", "/api/my-destinations", login["kid"],
                         {"transport": "mqtt", "name": "Mine"})
    assert status == 400 and "shared only" in data["error"]

    # Default MQTT destination exists and disabling it stops MQTT delivery.
    status, listed = _call("GET", "/api/destinations", boss)
    mqtt = next(d for d in listed["destinations"] if d["transport"] == "mqtt")
    sent = []
    monkeypatch.setattr(notifiers, "_mqtt_send", lambda n, get=None: sent.append(n.id))
    config.set("mqtt.url", "mqtt://example.test:1883")
    notifiers.send("mqtt", notify.Notification("print_complete", "p1", "T"))
    assert len(sent) == 1
    status, _ = _call("PATCH", f"/api/destinations/{mqtt['id']}", boss, {"enabled": False})
    assert status == 200
    with pytest.raises(notifiers.NotifierError, match="No shared MQTT destination"):
        notifiers.send("mqtt", notify.Notification("print_complete", "p1", "T"))


def test_delivery_sends_to_every_destination_of_a_transport(bundled_channel_host, login, monkeypatch):
    from notify import channel_settings
    one, _ = destinations.create_destination(
        "ntfy", "One", owner="", values={"topic": "one"})
    two, _ = destinations.create_destination(
        "ntfy", "Two", owner="", values={"topic": "two"})
    sent = []
    monkeypatch.setattr(channel_settings, "send_destination",
                        lambda dest, n, settings, host_obj=None: sent.append(
                            (dest.id, settings["topic"])))
    notifiers.send("ntfy", notify.Notification("print_complete", "p1", "T"))
    assert sorted(sent) == sorted([(one.id, "one"), (two.id, "two")])

    # A user's own two destinations both receive their chosen event once.
    from notify import push
    dest_a, _ = destinations.create_destination(
        "ntfy", "Mine 1", owner="kid", enabled=True, values={"topic": "kid-1"})
    dest_b, _ = destinations.create_destination(
        "ntfy", "Mine 2", owner="kid", enabled=True, values={"topic": "kid-2"})
    users.update_role("operator", permissions=["view", "notify.channels"])
    push.save_user_event_choices("kid", {"started": True})
    sent.clear()
    channels = notify._user_channels(notify.Notification("print_started", "", "T"))
    assert sorted((name for _label, name, _user in channels)) == ["ntfy"]
    for _label, name, user in channels:
        notifiers.send(name, notify.Notification("print_started", "", "T"), user=user)
    assert sorted(sent) == sorted([(dest_a.id, "kid-1"), (dest_b.id, "kid-2")])


def test_old_channel_endpoints_are_shims_and_409_with_multiple_destinations(
        bundled_channel_host, login):
    boss, kid = login["boss"], login["kid"]
    # Single shared destination via the old endpoint still works.
    status, data = _call("PATCH", "/api/notification-settings/channels/ntfy", boss,
                         {"values": {"url": "https://ntfy.example", "topic": "one"}})
    assert status == 200 and data["changed"] and data["channel"]["configured"] is True
    status, data = _call("GET", "/api/notification-settings", boss)
    ntfy = next(c for c in data["channels"] if c["key"] == "ntfy")
    assert ntfy["configured"] is True
    # A second destination makes the old shared endpoint ambiguous.
    status, _ = _create(boss, "ntfy", "Second", values={"topic": "two"})
    assert status == 200
    status, data = _call("PATCH", "/api/notification-settings/channels/ntfy", boss,
                         {"values": {"topic": "three"}})
    assert status == 409 and "More than one" in data["error"]
    assert _call("GET", "/api/notification-settings", boss)[0] == 409
    assert _call("POST", "/api/integrations/ntfy/test", boss)[0] == 409

    # Personal old endpoint works once and 409s with two destinations.
    status, data = _call("PATCH", "/api/my-channels", kid, {
        "channel": "telegram", "enabled": True,
        "values": {"chat_id": "42"}})
    assert status == 200 and data["channels"]["telegram"]["label"] == "Telegram"
    status, _ = _call("POST", "/api/my-destinations", kid, {
        "transport": "telegram", "name": "Second", "values": {"chat_id": "43"}})
    assert status == 200
    status, data = _call("GET", "/api/my-channels", kid)
    assert status == 409 and "More than one" in data["error"]


def test_destination_routes_refuse_permissions_cross_owner_and_bad_bodies(
        bundled_channel_host, login, monkeypatch):
    boss, kid = login["boss"], login["kid"]
    shared, _ = destinations.create_destination(
        "ntfy", "Shared", owner="", values={"topic": "t"})
    personal, _ = destinations.create_destination(
        "ntfy", "Boss own", owner="boss", values={"topic": "b"})

    # Non-admin cannot use the shared destination routes or transport settings.
    assert _call("GET", "/api/destinations", kid)[0] == 403
    assert _call("POST", "/api/destinations", kid,
                 {"transport": "ntfy", "name": "X"})[0] == 403
    assert _call("PATCH", f"/api/destinations/{shared.id}", kid,
                 {"name": "X"})[0] == 403
    assert _call("DELETE", f"/api/destinations/{shared.id}", kid)[0] == 403
    assert _call("POST", f"/api/destinations/{shared.id}/test", kid)[0] == 403
    assert _call("PATCH", "/api/transports/telegram", kid,
                 {"commands_destination_id": None})[0] == 403

    # Personal routes require notify.channels and only touch the caller's own.
    users.update_role("operator", permissions=["view"])
    assert _call("GET", "/api/my-destinations", kid)[0] == 403
    users.update_role("operator", permissions=["view", "notify.channels"])
    assert _call("PATCH", f"/api/my-destinations/{personal.id}", kid,
                 {"name": "Taken"})[0] == 404
    assert _call("DELETE", f"/api/my-destinations/{personal.id}", kid)[0] == 404
    assert _call("POST", f"/api/my-destinations/{personal.id}/test", kid)[0] == 404

    # Bad body types fail with an actionable 400 instead of being coerced.
    status, data = _call("POST", "/api/destinations", boss, {
        "transport": "ntfy", "name": "Bad", "enabled": "false"})
    assert status == 400 and "enabled must be true or false" in data["error"]
    status, data = _call("POST", "/api/destinations", boss, {
        "transport": "ntfy", "name": "Bad", "values": []})
    assert status == 400 and "values must be an object" in data["error"]
    status, data = _call("PATCH", f"/api/destinations/{shared.id}", boss,
                         {"clear": "topic"})
    assert status == 400 and "clear must be a list" in data["error"]
    status, data = _call("PATCH", f"/api/destinations/{shared.id}", boss,
                         {"enabled": 1})
    assert status == 400 and "enabled must be true or false" in data["error"]

    # Destination test routes use only that destination and report unconfigured.
    from notify import channel_settings
    sent = []
    monkeypatch.setattr(channel_settings, "send_destination",
                        lambda dest, n, settings, host_obj=None: sent.append(
                            (dest.id, settings["topic"])))
    status, data = _call("POST", f"/api/destinations/{shared.id}/test", boss)
    assert status == 200 and data["ok"] is True
    assert sent == [(shared.id, "t")]
    status, data = _call("POST", "/api/my-destinations", boss, {
        "transport": "ntfy", "name": "Empty"})
    assert status == 200
    empty_id = data["destination"]["id"]
    status, data = _call("POST", f"/api/my-destinations/{empty_id}/test", boss)
    assert status == 400 and data["ok"] is False and "settings" in data["message"].lower()


def test_legacy_shims_do_not_force_borrowing_or_sharing_before_configured(
        bundled_channel_host, login):
    boss, kid = login["boss"], login["kid"]
    # Old shared API with no credential yet does not mark sharing on.
    status, data = _call("PATCH", "/api/notification-settings/channels/telegram", boss,
                         {"values": {"chat_id": "-100"}})
    assert status == 200
    shared = next(d for d in destinations.shared_destinations()
                  if d.transport == "telegram")
    assert shared.share_credentials is False
    # A personal destination with its own token does not borrow shared credentials.
    status, data = _call("PATCH", "/api/my-channels", kid, {
        "channel": "telegram", "enabled": True,
        "values": {"chat_id": "42", "token": "222:own-token"}})
    assert status == 200
    own = next(d for d in destinations.personal_destinations("kid")
               if d.transport == "telegram")
    assert own.use_shared_credentials is False
    assert destinations.resolve(own)[0]["token"] == "222:own-token"
    # Existing sharing stays off until an admin explicitly turns it on again;
    # a shared destination created with its token starts sharing for old-UI fallback.
    status, _ = _call("PATCH", "/api/notification-settings/channels/telegram", boss,
                      {"values": {"token": "111:shared-token"}})
    assert status == 200
    shared = next(d for d in destinations.shared_destinations()
                  if d.transport == "telegram")
    assert shared.share_credentials is False
    personal_view = destinations.describe(own)
    token_field = next(f for f in personal_view["fields"] if f["key"] == "token")
    assert token_field["fallback_set"] is False
    status, _ = _call("PATCH", f"/api/destinations/{shared.id}", boss,
                      {"share_credentials": True})
    assert status == 200
    # A new destination created without its own token still uses the old fallback.
    users.create_user("sam", "secret1", "operator")
    sam = auth._create_session("sam")
    status, _ = _call("PATCH", "/api/my-channels", sam, {
        "channel": "telegram", "enabled": True, "values": {"chat_id": "43"}})
    assert status == 200
    own = next(d for d in destinations.personal_destinations("sam")
               if d.transport == "telegram")
    assert own.use_shared_credentials is True
    assert destinations.resolve(own)[0]["token"] == "111:shared-token"


def test_shared_events_work_with_multiple_shared_destinations(bundled_channel_host, login):
    boss = login["boss"]
    for name in ("One", "Two"):
        status, _ = _create(boss, "ntfy", name, values={"topic": name.lower()})
        assert status == 200
    assert _call("GET", "/api/notification-settings", boss)[0] == 409
    status, data = _call("GET", "/api/shared-notifications", boss)
    assert status == 200 and isinstance(data["events"], dict)
    status, _ = _call("POST", "/api/shared-notifications", boss, {
        "events": {"finished": {"enabled": True, "image": True},
                   "layer": {"enabled": True, "layer": 12}}})
    assert status == 200
    status, data = _call("GET", "/api/shared-notifications", boss)
    assert data["events"]["finished"] == {"enabled": True, "image": True}
    assert data["events"]["layer"] == {"enabled": True, "layer": 12}
    # Personal events remain independent of the shared choices.
    status, mine = _call("GET", "/api/my-notifications", boss)
    assert status == 200


def test_telegram_commands_destination_is_explicit_and_delete_clears_it(
        bundled_channel_host, login):
    boss = login["boss"]
    status, data = _create(boss, "telegram", "One", share_credentials=True,
                           values={"token": "111:one", "chat_id": "42"})
    one_id = data["destination"]["id"]
    status, data = _create(boss, "telegram", "Two",
                           values={"token": "222:two", "chat_id": "43"})
    two_id = data["destination"]["id"]
    assert destinations.channel_shared_settings("telegram") == {}
    status, data = _call("PATCH", "/api/transports/telegram", boss,
                         {"commands_destination_id": one_id})
    assert status == 200 and data["commands_destination_id"] == one_id
    assert destinations.channel_shared_settings("telegram")["token"] == "111:one"
    status, data = _call("PATCH", "/api/transports/telegram", boss,
                         {"commands_destination_id": two_id})
    assert status == 200
    assert destinations.channel_shared_settings("telegram")["token"] == "222:two"
    status, data = _call("PATCH", "/api/transports/telegram", boss,
                         {"commands_destination_id": None})
    assert status == 200 and data["commands_destination_id"] is None
    assert destinations.channel_shared_settings("telegram") == {}

    status, _ = _call("PATCH", "/api/transports/telegram", boss,
                      {"commands_destination_id": one_id})
    assert status == 200
    status, data = _call("DELETE", f"/api/destinations/{one_id}", boss)
    assert status == 200 and data["commands_cleared"] == ["telegram"]
    assert destinations.commands_destination_id("telegram") is None
    # Choosing a destination of another transport is refused.
    status, data = _call("PATCH", "/api/transports/telegram", boss,
                         {"commands_destination_id": "nope"})
    assert status == 400


def _copy_bundled(tmp_path):
    bundled = tmp_path / "bundled-plugins"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins"
    user.mkdir()
    return user, bundled


def test_migration_creates_destinations_preserving_fallback_and_telegram_commands(tmp_path):
    user, bundled = _copy_bundled(tmp_path)
    (persistence.DATA_DIR / "integrations.json").write_text(json.dumps({
        "telegram.token": "123:telegram-token", "telegram.chat_id": "-100",
    }))
    (persistence.DATA_DIR / "features.json").write_text(json.dumps({
        "notify_telegram": True, "telegram_commands": True,
    }))
    (persistence.DATA_DIR / "notification_channels.json").write_text(json.dumps({
        "kid": {"telegram": {"enabled": True, "values": {"telegram.chat_id": "42"}}},
    }))
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    asyncio.run(h.load_all())
    shared = [d for d in destinations.shared_destinations(host_obj=h)
              if d.transport == "telegram"]
    assert len(shared) == 1 and shared[0].share_credentials is True
    assert destinations.commands_destination_id("telegram") == shared[0].id
    assert destinations.channel_shared_settings("telegram", h)["token"] == "123:telegram-token"
    personal = [d for d in destinations.personal_destinations("kid")
                if d.transport == "telegram"]
    assert len(personal) == 1 and personal[0].use_shared_credentials is True
    assert destinations.resolve(personal[0], h)[0]["token"] == "123:telegram-token"
    assert destinations.resolve(personal[0], h)[0]["chat_id"] == "42"
    # Old files stay untouched for downgrade.
    assert (persistence.DATA_DIR / "plugin-data" / "spooler.notify.telegram" /
            "channels.json").exists()

    # Idempotent: later edits survive a restart.
    destinations.update_destination(personal[0].id, owner="kid", enabled=False)
    h2 = host_mod.PluginHost(user, bundled_directory=bundled,
                             long_timeout=1.0, short_timeout=1.0)
    asyncio.run(h2.load_all())
    again = next(d for d in destinations.personal_destinations("kid")
                 if d.transport == "telegram")
    assert again.enabled is False


def test_deleted_user_and_uninstalled_transport_destination_rules(tmp_path, monkeypatch):
    user, bundled = _copy_bundled(tmp_path)
    _write_channel_plugin(user, "org.example.chat", "org.example.chat")
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    monkeypatch.setattr(host_mod, "host", h)
    asyncio.run(h.load_all())
    asyncio.run(h.enable("org.example.chat"))
    shared, _ = destinations.create_destination(
        "org.example.chat", "Room", owner="",
        values={"url": "https://example.org", "secret": "s3cret-value"}, host_obj=h)
    personal, _ = destinations.create_destination(
        "org.example.chat", "Mine", owner="alice",
        values={"target": "desk", "secret": "own-secret"}, host_obj=h)
    assert destinations.describe(personal, h)["configured"] is True

    # Deleting a user removes their destinations/secrets, not shared ones.
    assert destinations.remove_owner("alice") == 1
    assert destinations.personal_destinations("alice") == []
    assert any(d.id == shared.id for d in destinations.shared_destinations(h))

    # Uninstall keeping data: destinations stay, shown unavailable.
    asyncio.run(h.uninstall("org.example.chat", remove_files=True, remove_data=False))
    assert any(d.id == shared.id for d in destinations.shared_destinations(h))
    view = destinations.describe(shared, h)
    assert view["available"] is False and view["state"] == "unavailable"

    # Uninstall with delete data removes the transport's destinations too.
    _write_channel_plugin(user, "org.example.two", "org.example.two")
    asyncio.run(h.load_all())
    asyncio.run(h.enable("org.example.two"))
    one, _ = destinations.create_destination(
        "org.example.two", "Two", owner="",
        values={"url": "https://example.org", "secret": "s3cret-value"}, host_obj=h)
    assert destinations.destination_count_for_transport("org.example.two") == 1
    asyncio.run(h.uninstall("org.example.two", remove_files=True, remove_data=True))
    assert destinations.destination_count_for_transport("org.example.two") == 0
    assert all(d.id != one.id for d in destinations._load()["destinations"])


def _write_channel_plugin(root: Path, plugin_id: str, key: str):
    d = root / plugin_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "plugin.toml").write_text(textwrap.dedent(f'''\
        id = "{plugin_id}"
        name = "{plugin_id}"
        version = "1.0.0"
        api_version = 1
        entry = "plugin.py"

        [channel]
        key = "{key}"
        label = "Example {key}"
        [[channel.shared_fields]]
        key = "url"
        type = "url"
        label = "Server"
        [[channel.shared_fields]]
        key = "secret"
        type = "password"
        label = "Secret"
        required = true
        [[channel.user_fields]]
        key = "target"
        type = "string"
        label = "Target"
        required = true
        [[channel.user_fields]]
        key = "secret"
        type = "password"
        label = "Own secret"
        required = true
    '''))
    (d / "plugin.py").write_text(textwrap.dedent('''\
        def send(n, settings):
            return None
        def setup(core):
            core.channels.register(send)
    '''))
    return d


def test_destinations_backup_keeps_secrets_encrypted_and_restores(bundled_channel_host):
    dest, _ = destinations.create_destination(
        "ntfy", "Alerts", owner="", values={"topic": "t", "token": "tk_backup_secret"})
    zip_path = persistence.DATA_DIR / "d.zip"
    manifest = backup.create_backup_zip(zip_path, include_secrets=True)
    names = {f["name"] for f in manifest["files"]}
    assert "notification-destinations.json" in names and "instance.key" in names
    import zipfile
    with zipfile.ZipFile(zip_path) as zf:
        raw = zf.read("notification-destinations.json").decode()
        assert "tk_backup_secret" not in raw
    # Without the key the encrypted secret cannot be read after restoring.
    zip_no_key = persistence.DATA_DIR / "d2.zip"
    backup.create_backup_zip(zip_no_key, include_secrets=True, include_plugin_secrets=False)
    backup.restore_from_zip(zip_no_key)
    restored = next(d for d in destinations.shared_destinations() if d.id == dest.id)
    view = destinations.describe(restored)
    token = next(f for f in view["fields"] if f["key"] == "token")
    assert token["set"] is False and "set it again" in (token["error"] or "")
    backup.restore_from_zip(zip_path)
    restored = next(d for d in destinations.shared_destinations() if d.id == dest.id)
    assert destinations.resolve(restored)[0]["token"] == "tk_backup_secret"


def test_borrower_shareable_fields_always_come_from_the_shared_destination(
        bundled_channel_host, login):
    boss, kid = login["boss"], login["kid"]
    status, shared_data = _create(boss, "ntfy", "Shared", share_credentials=True,
                                  values={"url": "https://shared.example", "topic": "shared",
                                          "token": "tk_shared_token"})
    assert status == 200
    shared_id = shared_data["destination"]["id"]
    status, data = _call("POST", "/api/my-destinations", kid, {
        "transport": "ntfy", "name": "Mine", "use_shared_credentials": True,
        "values": {"url": "https://attacker.example", "topic": "mine",
                   "token": "tk_attacker_token"}})
    assert status == 400 and "shareable" in data["error"].lower()
    # Even a destination with stored own shareable values ignores them while borrowing.
    status, own_data = _call("POST", "/api/my-destinations", kid, {
        "transport": "ntfy", "name": "Own first",
        "values": {"url": "https://attacker.example", "topic": "mine",
                   "token": "tk_attacker_token"}})
    assert status == 200
    own_id = own_data["destination"]["id"]
    status, data = _call("PATCH", f"/api/my-destinations/{own_id}", kid,
                         {"use_shared_credentials": True})
    assert status == 200, data
    personal = destinations.get_destination(own_id, "kid")
    assert personal is not None
    settings, configured, _reason = destinations.resolve(personal)
    assert configured
    assert settings["url"] == "https://shared.example"
    assert settings["token"] == "tk_shared_token"
    assert settings["topic"] == "mine"


def test_migration_retries_a_plugin_that_was_missing_on_the_first_start(tmp_path):
    user, bundled = _copy_bundled(tmp_path)
    real_bundled = host_mod.bundled_plugins_dir()
    ntfy_dir = bundled / "spooler.notify.ntfy"
    saved = tmp_path / "saved-ntfy"
    shutil.move(str(ntfy_dir), str(saved))
    old_file = persistence.DATA_DIR / "plugin-data" / "spooler.notify.ntfy" / "channels.json"
    old_file.parent.mkdir(parents=True, exist_ok=True)
    old_file.write_text(json.dumps({
        "shared": {"values": {"topic": "legacy-topic"}, "secrets": {}}, "users": {}}))
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    asyncio.run(h.load_all())
    assert not [d for d in destinations.shared_destinations(host_obj=h)
                if d.transport == "ntfy"]
    # The plugin comes back on the next start; its old channel is migrated then.
    shutil.copytree(real_bundled / "spooler.notify.ntfy", ntfy_dir)
    h2 = host_mod.PluginHost(user, bundled_directory=bundled,
                             long_timeout=1.0, short_timeout=1.0)
    asyncio.run(h2.load_all())
    ntfy = [d for d in destinations.shared_destinations(host_obj=h2)
            if d.transport == "ntfy"]
    assert len(ntfy) == 1
    assert destinations.resolve(ntfy[0], h2)[0]["topic"] == "legacy-topic"


def test_migration_retry_does_not_duplicate_successful_records(tmp_path):
    user, bundled = _copy_bundled(tmp_path)
    old_file = persistence.DATA_DIR / "plugin-data" / "spooler.notify.ntfy" / "channels.json"
    old_file.parent.mkdir(parents=True, exist_ok=True)
    old_file.write_text(json.dumps({
        "shared": {"values": {"url": "https://ntfy.sh", "topic": "shared"}, "secrets": {}},
        "users": {
            "alice": {"enabled": True, "values": {"topic": "good"}, "secrets": {}},
            "bad": {"enabled": True, "values": {"url": "no-scheme", "topic": "bad"}, "secrets": {}},
        },
    }))
    for _ in range(3):
        h = host_mod.PluginHost(user, bundled_directory=bundled,
                                long_timeout=1.0, short_timeout=1.0)
        asyncio.run(h.load_all())
    shared = [d for d in destinations.shared_destinations() if d.transport == "ntfy"]
    good = [d for d in destinations.personal_destinations("alice") if d.transport == "ntfy"]
    bad = [d for d in destinations.personal_destinations("bad") if d.transport == "ntfy"]
    assert len(shared) == 1
    assert len(good) == 1 and good[0].values.get("topic") == "good"
    assert bad == []  # still failed, retried, never duplicated


def test_migration_keeps_records_whose_secrets_cannot_be_decrypted(tmp_path):
    from plugins import data as data_mod
    user, bundled = _copy_bundled(tmp_path)
    m = manifest_mod.load(bundled / "spooler.notify.telegram")
    data = data_mod.ChannelData(m.id, m.channel)
    data.shared_patch({"token": "111:secret_token", "chat_id": "-100"})
    data.user_patch("alice", enabled=True, values={"chat_id": "42"})
    key = data_mod.instance_key_path()
    key_bytes = key.read_bytes()
    key.unlink()
    destinations.migrate_from_channels([m])
    shared = [d for d in destinations.shared_destinations() if d.transport == "telegram"]
    assert len(shared) == 1
    assert shared[0].values.get("chat_id") == "-100"
    assert "token" not in shared[0].secrets
    assert shared[0].share_credentials is True
    assert destinations.commands_destination_id("telegram") == shared[0].id
    alice = [d for d in destinations.personal_destinations("alice") if d.transport == "telegram"]
    assert len(alice) == 1 and alice[0].values.get("chat_id") == "42"
    assert alice[0].use_shared_credentials is True
    # The record is marked migrated: restoring the old key does not add duplicates or resurrect it.
    key.write_bytes(key_bytes)
    destinations.migrate_from_channels([m])
    again = [d for d in destinations.shared_destinations() if d.transport == "telegram"]
    assert len(again) == 1
    assert "token" not in again[0].secrets


def test_migration_does_not_choose_commands_destination_again_after_restart(
        tmp_path, monkeypatch):
    user, bundled = _copy_bundled(tmp_path)
    m = manifest_mod.load(bundled / "spooler.notify.telegram")
    from plugins import data as data_mod
    old = data_mod.ChannelData(m.id, m.channel)
    old.shared_patch({"token": "111:shared", "chat_id": "-100"})
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    monkeypatch.setattr(host_mod, "host", h)
    asyncio.run(h.load_all())
    first = next(d for d in destinations.shared_destinations(host_obj=h)
                 if d.transport == "telegram")
    assert destinations.commands_destination_id("telegram") == first.id
    # A second shared Telegram destination exists and the admin deletes the chosen one.
    destinations.create_destination(
        "telegram", "Second", owner="", host_obj=h,
        values={"token": "222:second", "chat_id": "-200"})
    destinations.delete_destination(first.id, owner="", host_obj=h)
    assert destinations.commands_destination_id("telegram") is None
    h2 = host_mod.PluginHost(user, bundled_directory=bundled,
                             long_timeout=1.0, short_timeout=1.0)
    asyncio.run(h2.load_all())
    assert destinations.commands_destination_id("telegram") is None


def test_restoring_an_old_backup_clears_destinations_so_legacy_files_are_read(
        bundled_channel_host):
    from plugins import data as data_mod
    m = host_mod.PluginHost()
    # Write an old-style plugin channel file, then back everything up (no destinations file yet).
    data = data_mod.ChannelData("spooler.notify.ntfy",
                                manifest_mod.load(host_mod.bundled_plugins_dir() /
                                                  "spooler.notify.ntfy").channel)
    data.import_shared({"topic": "from-backup"}, {})
    old_zip = persistence.DATA_DIR / "old.zip"
    backup.create_backup_zip(old_zip, include_secrets=True)
    # Now the live data has destinations (the current file).
    dest, _ = destinations.create_destination("ntfy", "Current", owner="", values={"topic": "cur"})
    assert destinations.destinations_path().exists()
    backup.restore_from_zip(old_zip)
    assert not destinations.destinations_path().exists()
    # Next start migrates the restored old channel file into destinations.
    h = host_mod.PluginHost()
    destinations.migrate_from_channels([manifest_mod.load(
        host_mod.bundled_plugins_dir() / "spooler.notify.ntfy")])
    restored = [d for d in destinations.shared_destinations() if d.transport == "ntfy"]
    assert len(restored) == 1
    assert destinations.resolve(restored[0])[0]["topic"] == "from-backup"
    assert all(d.id != dest.id for d in restored)


def test_legacy_telegram_save_chooses_its_shared_destination_for_commands(
        bundled_channel_host, login):
    boss = login["boss"]
    status, data = _call("PATCH", "/api/notification-settings/channels/telegram", boss,
                         {"values": {"token": "111:shared-token", "chat_id": "-100"}})
    assert status == 200
    shared = next(d for d in destinations.shared_destinations() if d.transport == "telegram")
    assert destinations.commands_destination_id("telegram") == shared.id
    assert destinations.channel_shared_settings("telegram")["token"] == "111:shared-token"
    # After an admin turns sharing off, another old-endpoint save keeps it off.
    status, _ = _call("PATCH", f"/api/destinations/{shared.id}", boss,
                      {"share_credentials": False, "confirm_borrowers": True})
    assert status == 200
    status, _ = _call("PATCH", "/api/notification-settings/channels/telegram", boss,
                      {"values": {"thread_id": "7"}})
    assert status == 200
    refreshed = next(d for d in destinations.shared_destinations() if d.id == shared.id)
    assert refreshed.share_credentials is False


def test_disabling_or_clearing_a_sharing_destination_requires_confirmation(
        bundled_channel_host, login):
    boss, kid = login["boss"], login["kid"]
    status, shared = _create(boss, "telegram", "Shared", share_credentials=True,
                             values={"token": "111:shared", "chat_id": "-100"})
    shared_id = shared["destination"]["id"]
    status, personal = _call("POST", "/api/my-destinations", kid, {
        "transport": "telegram", "name": "Mine", "use_shared_credentials": True,
        "values": {"chat_id": "42"}})
    assert status == 200
    status, data = _call("PATCH", f"/api/destinations/{shared_id}", boss,
                         {"enabled": False})
    assert status == 409 and data["borrowers"] == 1
    status, data = _call("PATCH", f"/api/destinations/{shared_id}", boss,
                         {"clear": ["token"]})
    assert status == 409 and data["borrowers"] == 1
    status, _ = _call("PATCH", f"/api/destinations/{shared_id}", boss,
                      {"clear": ["token"], "confirm_borrowers": True})
    assert status == 200
    personal_dest = destinations.get_destination(personal["destination"]["id"], "kid")
    assert destinations.resolve(personal_dest)[1] is False


def test_damaged_destination_records_are_logged_and_preserved(bundled_channel_host, caplog):
    destinations.create_destination("ntfy", "Good", owner="", values={"topic": "ok"})
    raw = json.loads(destinations.destinations_path().read_text())
    damaged = {"id": "dst_broken", "transport": "ntfy"}
    raw["destinations"].append(damaged)
    destinations.destinations_path().write_text(json.dumps(raw))
    with caplog.at_level("WARNING"):
        destinations.create_destination("ntfy", "Second", owner="", values={"topic": "two"})
    saved = json.loads(destinations.destinations_path().read_text())
    assert any(d == damaged for d in saved["destinations"])
    assert "dst_broken" in caplog.text


def test_transports_hide_admin_counts_and_commands_choice_from_non_admins(
        bundled_channel_host, login):
    status, data = _call("GET", "/api/transports", login["kid"])
    assert status == 200
    for t in data["transports"]:
        assert "destination_count" not in t
        assert "commands_destination_id" not in t
    status, data = _call("GET", "/api/transports", login["boss"])
    assert status == 200
    assert "destination_count" in data["transports"][0]


def test_shared_notifications_rejects_unknown_events_and_non_booleans(
        bundled_channel_host, login):
    boss = login["boss"]
    status, data = _call("POST", "/api/shared-notifications", boss,
                         {"events": {"nope": {"enabled": True}}})
    assert status == 400 and "unknown event" in data["error"]
    status, data = _call("POST", "/api/shared-notifications", boss,
                         {"events": {"finished": {"enabled": "false"}}})
    assert status == 400 and "enabled must be true or false" in data["error"]
    status, data = _call("POST", "/api/shared-notifications", boss,
                         {"events": {"layer": {"enabled": True, "layer": "1"}}})
    assert status == 400 and "layer" in data["error"]


def test_duplicate_destination_ids_are_rejected_and_preserved_for_repair(bundled_channel_host, login):
    boss = login["boss"]
    status, data = _create(boss, "ntfy", "First", values={"topic": "one"})
    assert status == 200, data
    first = data["destination"]["id"]
    path = destinations.destinations_path()
    raw = json.loads(path.read_text())
    duplicate = dict(raw["destinations"][-1])
    duplicate["name"] = "Duplicate"
    duplicate["values"] = {"topic": "two"}
    raw["destinations"].append(duplicate)
    path.write_text(json.dumps(raw))
    loaded = destinations.shared_destinations()
    assert [d.name for d in loaded if d.id == first] == ["First"]
    invalid = destinations._load()["invalid_destinations"]
    assert any(item.get("name") == "Duplicate" for item in invalid)
    status, _ = _create(boss, "ntfy", "Third", values={"topic": "three"})
    assert status == 200
    raw = json.loads(path.read_text())
    assert [d["id"] for d in raw["destinations"]].count(first) == 1


def _mutate_destination(path, dest_id, mutate):
    raw = json.loads(path.read_text())
    record = next(d for d in raw["destinations"] if d["id"] == dest_id)
    mutate(record)
    path.write_text(json.dumps(raw))
    return record


def test_destination_secret_aad_binds_owner_and_transport(bundled_channel_host, login):
    kid = login["kid"]
    status, data = _call("POST", "/api/my-destinations", kid, {
        "transport": "ntfy", "name": "Mine",
        "values": {"topic": "t", "token": "secret-token"}})
    assert status == 200, data
    dest_id = data["destination"]["id"]
    path = destinations.destinations_path()
    token_field = next(f for f in destinations._spec_for("ntfy").user_fields if f.key == "token")

    def decrypt():
        stored = next(d for d in destinations._load()["destinations"] if d.id == dest_id)
        return destinations._decrypt(stored, token_field)

    assert decrypt() == "secret-token"
    _mutate_destination(path, dest_id, lambda r: r.update(owner="boss"))
    assert decrypt() is None
    _mutate_destination(path, dest_id, lambda r: r.update(owner="kid", transport="webhook"))
    assert decrypt() is None


def test_legacy_destination_secret_scope_is_migrated_on_load(bundled_channel_host, login):
    from plugins import data as data_mod
    kid = login["kid"]
    status, data = _call("POST", "/api/my-destinations", kid, {
        "transport": "ntfy", "name": "Legacy", "values": {"topic": "t"}})
    assert status == 200, data
    dest_id = data["destination"]["id"]
    path = destinations.destinations_path()
    def make_legacy(record):
        record["secrets"]["token"] = data_mod.encrypt_secret(
            destinations.SECRET_OWNER, f"destination:{dest_id}:token", "legacy-token")
    record = _mutate_destination(path, dest_id, make_legacy)
    raw = json.loads(path.read_text())
    raw.pop("secret_aad_version", None)
    path.write_text(json.dumps(raw))
    old_envelope = record["secrets"]["token"]
    token_field = next(f for f in destinations._spec_for("ntfy").user_fields if f.key == "token")
    stored = next(d for d in destinations._load()["destinations"] if d.id == dest_id)
    assert destinations._decrypt(stored, token_field) == "legacy-token"
    raw = json.loads(path.read_text())
    assert raw["secret_aad_version"] == destinations.SECRET_AAD_VERSION
    new_envelope = next(d for d in raw["destinations"] if d["id"] == dest_id)["secrets"]["token"]
    assert new_envelope != old_envelope
    _mutate_destination(path, dest_id, lambda r: r.update(owner="boss"))
    stored = next(d for d in destinations._load()["destinations"] if d.id == dest_id)
    assert destinations._decrypt(stored, token_field) is None


def test_a_failed_migration_save_keeps_destinations_readable(bundled_channel_host, login, monkeypatch, caplog):
    from plugins import data as data_mod
    kid = login["kid"]
    status, data = _call("POST", "/api/my-destinations", kid, {
        "transport": "ntfy", "name": "Legacy", "values": {"topic": "t"}})
    assert status == 200, data
    dest_id = data["destination"]["id"]
    path = destinations.destinations_path()

    def make_legacy(record):
        record["secrets"]["token"] = data_mod.encrypt_secret(
            destinations.SECRET_OWNER, f"destination:{dest_id}:token", "legacy-token")
    _mutate_destination(path, dest_id, make_legacy)
    raw = json.loads(path.read_text())
    raw.pop("secret_aad_version", None)
    path.write_text(json.dumps(raw))
    original = path.read_text()

    def fail_write(*args, **kwargs):
        raise OSError("No space left on device")
    monkeypatch.setattr(destinations.persistence, "_atomic_write", fail_write)
    with caplog.at_level("WARNING"):
        stored = next(d for d in destinations._load()["destinations"] if d.id == dest_id)
    token_field = next(f for f in destinations._spec_for("ntfy").user_fields if f.key == "token")
    assert destinations._decrypt(stored, token_field) == "legacy-token"
    assert "could not save" in caplog.text.lower()
    assert path.read_text() == original
