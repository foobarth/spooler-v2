"""First-run setup checklist (#376): when the admin sees it, and which steps
count as done from what is actually configured."""

import httpx
import pytest

import auth
import config
import features
import onboarding
import state
from httpd import transport
import users
from notify import push, user_channels


class _Printer:
    id, name, printer_type, connected = "p1", "Bench", "cc2", True


def _add_printer():
    state.printers["p1"] = _Printer()


# ── when the checklist shows ────────────────────────────────────────────────

def test_a_fresh_install_shows_the_checklist_with_nothing_done():
    s = onboarding.status()
    assert s["show"] is True
    assert s["steps"] == {"printer": False, "spoolman": False, "notifications": False, "users": False}


def test_an_install_that_already_has_printers_does_not_show_it():
    # An upgrade to 3.0: the admin set Spooler up long ago.
    _add_printer()
    assert onboarding.status()["show"] is False


def test_once_shown_it_stays_after_the_first_printer_is_added():
    assert onboarding.status()["show"] is True
    _add_printer()
    s = onboarding.status()
    assert s["show"] is True and s["steps"]["printer"] is True


def test_dismissing_hides_it_and_running_it_again_brings_it_back():
    onboarding.set_done(True)
    assert onboarding.status()["show"] is False
    _add_printer()
    onboarding.set_done(False)
    assert onboarding.status()["show"] is True


# ── which steps are done ───────────────────────────────────────────────────

def test_spoolman_counts_once_its_address_is_set_and_the_feature_is_on():
    config.set("spoolman.url", "http://spoolman.example:7912")
    assert onboarding.status()["steps"]["spoolman"] is True
    features.set_enabled("spoolman", False)
    assert onboarding.status()["steps"]["spoolman"] is False


def test_spoolmans_built_in_default_address_does_not_count(monkeypatch):
    assert config.get("spoolman.url")          # localhost:7912 out of the box
    assert onboarding.status()["steps"]["spoolman"] is False
    monkeypatch.setenv("SPOOLMAN_URL", "http://spoolman.example:7912")
    assert onboarding.status()["steps"]["spoolman"] is True


def test_a_configured_shared_channel_counts_as_notifications(bundled_channel_host):
    from notify import channel_settings
    channel_settings.update_shared_channel("telegram", {
        "token": "123:abc", "chat_id": "42"})
    assert onboarding.status()["steps"]["notifications"] is True


def test_web_push_switched_on_without_a_subscription_does_not_count():
    # notify_webpush is on by default and needs no configuration.
    assert features.is_enabled("notify_webpush")
    assert onboarding.status()["steps"]["notifications"] is False


def test_a_browser_subscribed_to_push_counts(monkeypatch):
    monkeypatch.setattr(push, "_push_subs", [{"endpoint": "https://push.example/1"}])
    assert onboarding.status()["steps"]["notifications"] is True


def test_a_personal_channel_counts(monkeypatch):
    monkeypatch.setattr(user_channels, "users_with_channels", lambda: ["boss"])
    assert onboarding.status()["steps"]["notifications"] is True


def test_notifications_switched_off_do_not_count(bundled_channel_host):
    from notify import channel_settings
    channel_settings.update_shared_channel("telegram", {
        "token": "123:abc", "chat_id": "42"})
    features.set_enabled("notifications", False)
    assert onboarding.status()["steps"]["notifications"] is False


def test_a_second_user_counts_as_inviting_people():
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    assert onboarding.status()["steps"]["users"] is False
    users.create_user("emma", "secret12", "viewer")
    assert onboarding.status()["steps"]["users"] is True


# ── over HTTP ──────────────────────────────────────────────────────────────

@pytest.fixture
async def signed_in(monkeypatch):
    """A client and a session cookie for each of an admin and a viewer."""
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("boss", "secret12", "admin")
    users.create_user("kid", "secret12", "viewer")
    app = transport.create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c, {"boss": auth._create_session("boss"), "kid": auth._create_session("kid")}
    auth._sessions.clear()


def _as(tokens, who):
    return {"Cookie": f"spooler_sid={tokens[who]}"}


async def test_the_admin_reads_the_checklist(signed_in):
    c, tokens = signed_in
    r = await c.get("/api/onboarding", headers=_as(tokens, "boss"))
    assert r.status_code == 200
    assert r.json() == {"show": True, "steps": {"printer": False, "spoolman": False,
                                                 "notifications": False, "users": True}}


async def test_someone_who_cannot_manage_settings_never_gets_it(signed_in):
    c, tokens = signed_in
    assert (await c.get("/api/onboarding", headers=_as(tokens, "kid"))).status_code == 403
    r = await c.post("/api/onboarding", json={"done": True}, headers=_as(tokens, "kid"))
    assert r.status_code == 403
    assert onboarding.status()["show"] is True


async def test_signed_out_is_refused(signed_in):
    c, _ = signed_in
    assert (await c.get("/api/onboarding")).status_code == 401


async def test_the_admin_dismisses_it_and_runs_it_again(signed_in):
    c, tokens = signed_in
    r = await c.post("/api/onboarding", json={"done": True}, headers=_as(tokens, "boss"))
    assert r.status_code == 200 and r.json()["show"] is False
    r = await c.post("/api/onboarding", json={"done": False}, headers=_as(tokens, "boss"))
    assert r.status_code == 200 and r.json()["show"] is True


@pytest.mark.parametrize("body", [{}, {"done": "yes"}, {"done": 1}, []])
async def test_a_bad_body_is_refused(signed_in, body):
    c, tokens = signed_in
    r = await c.post("/api/onboarding", json=body, headers=_as(tokens, "boss"))
    assert r.status_code == 400 and "done" in r.json()["error"]
