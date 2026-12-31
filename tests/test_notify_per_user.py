"""Per-user notifications (step A): push subscriptions belong to a user, each
user picks their own events, and nobody is told about a printer they can't see."""

import json

import pytest

import auth
from notify import notifiers
import notify
from notify import push
import users
from notify import Notification
from test_rbac_http import _call, _session


@pytest.fixture(autouse=True)
def setup(monkeypatch, bundled_channel_host):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    notify.reset_spam_guard()
    users.create_user("boss", "secret1", "admin")
    users.create_user("kid", "secret1", "operator")
    sent = []
    monkeypatch.setattr(push, "WEBPUSH_AVAILABLE", True)
    monkeypatch.setattr(push, "_vapid", "k")
    monkeypatch.setattr(push, "is_enabled", lambda name: True)
    monkeypatch.setattr(push, "webpush", lambda subscription_info, **kw: sent.append(subscription_info["endpoint"]),
                        raising=False)
    yield sent
    auth._sessions.clear()


from push_keys import PUSH_ENDPOINT, PUSH_KEYS


def _sub(name, owner):
    push.add_subscription({"endpoint": PUSH_ENDPOINT + name, "keys": PUSH_KEYS}, owner=owner)


def _ends(sent):
    return sorted(e.rsplit("/", 1)[1] for e in sent)


def test_users_without_own_choices_follow_shared_settings(setup):
    push.save_notif_settings({"finished": {"enabled": True}})
    _sub("boss-phone", "boss")
    _sub("kid-phone", "kid")
    push.send_push_all("t", "b", key="finished", printer_id="p1")
    assert _ends(setup) == ["boss-phone", "kid-phone"]


def test_own_choices_override_shared(setup):
    push.save_notif_settings({"finished": {"enabled": True}})
    push.save_user_event_choices("kid", {"finished": False, "started": True})
    _sub("boss-phone", "boss")
    _sub("kid-phone", "kid")
    push.send_push_all("t", "b", key="finished")
    assert _ends(setup) == ["boss-phone"]
    setup.clear()
    push.send_push_all("t", "b", key="started")
    assert _ends(setup) == ["kid-phone"]


def test_hidden_printer_is_not_announced(setup):
    push.save_notif_settings({"finished": {"enabled": True}})
    users.set_user_printers("kid", ["p2"])
    _sub("boss-phone", "boss")
    _sub("kid-phone", "kid")
    push.send_push_all("t", "b", key="finished", printer_id="p1")
    assert _ends(setup) == ["boss-phone"]


def test_deleted_users_devices_get_nothing(setup):
    push.save_notif_settings({"finished": {"enabled": True}})
    _sub("kid-phone", "kid")
    users.delete_user("kid")
    push.send_push_all("t", "b", key="finished")
    assert setup == []


def test_test_push_goes_only_to_own_devices(setup):
    _sub("boss-phone", "boss")
    _sub("kid-phone", "kid")
    push.send_push_all("t", "b", owner="kid")
    assert _ends(setup) == ["kid-phone"]


def test_resubscribing_the_same_browser_moves_device_to_new_owner(setup):
    _sub("tablet", "boss")
    _sub("tablet", "kid")
    assert [(s["endpoint"].rsplit("/", 1)[1], s["owner"]) for s in push._push_subs] == [
        ("tablet", "kid")]


def test_resubscribing_with_different_keys_cannot_claim_another_users_device(setup):
    import base64
    _sub("tablet", "boss")
    other_keys = {"p256dh": PUSH_KEYS["p256dh"],
                  "auth": base64.urlsafe_b64encode(b"\x03" * 16).rstrip(b"=").decode()}
    with pytest.raises(ValueError, match="another account"):
        push.add_subscription({"endpoint": PUSH_ENDPOINT + "tablet", "keys": other_keys},
                              owner="kid")
    assert [(s["endpoint"].rsplit("/", 1)[1], s["owner"]) for s in push._push_subs] == [
        ("tablet", "boss")]


def test_claiming_an_unowned_device_is_allowed(setup):
    push._push_subs[:] = [{"endpoint": PUSH_ENDPOINT + "old", "keys": PUSH_KEYS}]
    _sub("old", "kid")
    assert [(s["endpoint"].rsplit("/", 1)[1], s["owner"]) for s in push._push_subs] == [
        ("old", "kid")]


def test_unowned_subscriptions_go_to_first_admin():
    push._push_subs[:] = [{"endpoint": PUSH_ENDPOINT + "old", "keys": PUSH_KEYS}]
    push._adopt_unowned_by_first_admin()
    assert push._push_subs[0]["owner"] == "boss"


def test_only_a_users_own_choice_reaches_only_push(monkeypatch):
    """Shared setting off, one user wants it: detection runs, but only web push gets it."""
    push.save_user_event_choices("kid", {"started": True})
    assert notify.is_event_on("print_started")
    monkeypatch.setattr(notifiers, "active_channels", lambda: ["webpush", "telegram"])
    got = []
    monkeypatch.setattr(notify._executor, "submit", lambda fn, n, chans: got.append(chans))
    assert notify.notify(Notification("print_started", "p1", "T"))
    assert got == [["webpush"]]


def test_nobody_wants_it_means_off():
    assert not notify.is_event_on("print_started")
    assert not notify.key_wanted("started")


# ── HTTP ─────────────────────────────────────────────────────────────────────

def test_my_notifications_roundtrip():
    push.save_notif_settings({"finished": {"enabled": True}})
    kid = _session("kid")
    st, d = _call("GET", "/api/my-notifications", kid)
    assert st == 200 and d["custom"] is False and d["events"]["finished"] is True
    st, _ = _call("POST", "/api/my-notifications", kid, {"events": {"finished": False, "layer": True, "bogus": True}})
    assert st == 200
    assert push.user_event_choices("kid") == {"finished": False, "layer": True}
    st, d = _call("GET", "/api/my-notifications", kid)
    assert d["custom"] is True and d["events"]["finished"] is False and d["events"]["layer"] is True
    _call("POST", "/api/my-notifications", kid, {"events": None})
    assert push.user_event_choices("kid") is None


def test_shared_settings_need_settings_manage():
    st, _ = _call("POST", "/api/notification-settings", _session("kid"), {"finished": {"enabled": True}})
    assert st == 403
    st, _ = _call("POST", "/api/notification-settings", _session("boss"), {"finished": {"enabled": True}})
    assert st == 200


def test_subscribe_records_owner():
    st, _ = _call("POST", "/api/push-subscribe", _session("kid"),
                  {"endpoint": PUSH_ENDPOINT + "x", "keys": PUSH_KEYS})
    assert st == 200
    assert push._push_subs[-1]["owner"] == "kid"


def test_deleting_user_forgets_devices_and_choices():
    _sub("kid-phone", "kid")
    push.save_user_event_choices("kid", {"started": True})
    st, _ = _call("DELETE", "/api/users/kid", _session("boss"))
    assert st == 200
    assert push._push_subs == [] and push.user_event_choices("kid") is None


# ── step B: users' own channels ──────────────────────────────────────────────

from notify import user_channels


def _capture(monkeypatch):
    got = []
    monkeypatch.setattr(notify._executor, "submit", lambda fn, n, chans: got.append(chans))
    monkeypatch.setattr(notifiers, "active_channels", lambda: [])
    return got


def test_users_own_channel_gets_their_events(monkeypatch):
    from notify import channel_settings
    users.update_role("operator", permissions=["view", "notify.channels"])
    user_channels.update("kid", "ntfy", True, {"topic": "kid-topic"})
    push.save_user_event_choices("kid", {"started": True})
    got = _capture(monkeypatch)
    assert notify.notify(Notification("print_started", "p1", "T"))
    (chans,) = got
    assert [(label, name) for label, name, _ in chans] == [("kid/ntfy", "ntfy")]
    assert chans[0][2] == "kid"
    active = dict(channel_settings.user_channels_active("kid"))
    assert active["ntfy"]["topic"] == "kid-topic"


def test_own_channel_respects_visibility_choice_and_permission(monkeypatch):
    users.update_role("operator", permissions=["view", "notify.channels"])
    user_channels.update("kid", "ntfy", True, {"topic": "kid-topic"})
    push.save_notif_settings({"started": {"enabled": True}, "finished": {"enabled": True}})
    push.save_user_event_choices("kid", {"started": True})
    users.set_user_printers("kid", ["p2"])
    got = _capture(monkeypatch)
    notify.notify(Notification("print_started", "p1", "T"))        # can't see p1
    notify.notify(Notification("print_complete", "p2", "T"))       # doesn't want it
    users.update_role("operator", permissions=["view"])
    notify.notify(Notification("print_started", "p2", "T"))        # permission taken away
    assert got == []


def test_switched_off_or_unconfigured_channel_is_skipped():
    user_channels.update("kid", "ntfy", False, {"topic": "t"})
    user_channels.update("kid", "discord", True, {})
    assert user_channels.active("kid") == []


def test_telegram_uses_shared_bot_unless_own_token(monkeypatch):
    from notify import channel_settings
    channel_settings.update_shared_channel("telegram", {
        "token": "111:shared", "chat_id": "shared-chat"})
    user_channels.update("kid", "telegram", True, {"chat_id": "42"})
    (_, settings), = user_channels.active("kid")
    assert settings["token"] == "111:shared" and settings["chat_id"] == "42"
    user_channels.update("kid", "telegram", values={"token": "222:own"})
    (_, settings), = user_channels.active("kid")
    assert settings["token"] == "222:own"


def test_blank_secret_keeps_old_value_and_clear_removes_it():
    from notify import channel_settings
    user_channels.update("kid", "webhook", True, {"url": "https://example.com/h"})
    user_channels.update("kid", "webhook", values={"url": ""})
    entry = channel_settings.find_channel("webhook")
    data = channel_settings.user_channel(entry, "kid")
    assert data.user_effective("kid")["url"] == "https://example.com/h"
    assert "url" in data.user_record("kid")["secrets"]
    user_channels.update("kid", "webhook", clear=["url"])
    assert data.user_effective("kid")["url"] is None
    assert "url" not in data.user_record("kid")["secrets"]


def test_unknown_channel_or_field_is_rejected():
    with pytest.raises(ValueError):
        user_channels.update("kid", "webpush", True)
    with pytest.raises(ValueError):
        user_channels.update("kid", "ntfy", values={"telegram_chat_id": "1"})


def test_my_channels_api_hides_secrets_and_needs_permission():
    kid = _session("kid")
    st, _ = _call("GET", "/api/my-channels", kid)
    assert st == 403
    users.update_role("operator", permissions=["view", "notify.channels"])
    st, d = _call("PATCH", "/api/my-channels", kid,
                  {"channel": "discord", "enabled": True, "values": {"webhook": "https://discord.com/api/webhooks/1/hush-xyz"}})
    assert st == 200 and d["channels"]["discord"]["configured"] is True
    st, d = _call("GET", "/api/my-channels", kid)
    assert st == 200 and "hush-xyz" not in json.dumps(d)
    assert d["channels"]["discord"]["fields"][0]["set"] is True


def test_deleting_user_forgets_their_channels():
    import persistence
    user_channels.update("kid", "ntfy", True, {"topic": "t"})
    _call("DELETE", "/api/users/kid", _session("boss"))
    assert user_channels.active("kid") == []
    path = persistence.DATA_DIR / "plugin-data" / "spooler.notify.ntfy" / "channels.json"
    if path.exists():
        assert "kid" not in json.loads(path.read_text()).get("users", {})
