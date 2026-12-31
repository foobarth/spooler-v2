"""A push subscription the push service says is gone (404/410) must be dropped, not retried forever."""

import base64

import pytest

from notify import push
from push_keys import AUTH, P256DH, PUSH_KEYS


class _Resp:
    def __init__(self, code):
        self.status_code = code

    def __bool__(self):          # like requests.Response: falsy for 4xx/5xx
        return self.status_code < 400


@pytest.mark.parametrize("endpoint", [
    "https://fcm.googleapis.com/fcm/send/abc",
    "https://updates.push.services.mozilla.com/wpush/v2/abc",
    "https://web.push.apple.com/abc",
    "https://wns2-abc.notify.windows.com/w/?token=abc",
    "https://fcm.googleapis.com:443/fcm/send/abc",
])
def test_known_push_service_endpoints_are_accepted(endpoint):
    got_endpoint, keys = push.validate_subscription(
        {"endpoint": endpoint, "keys": PUSH_KEYS})
    assert got_endpoint == endpoint and keys == PUSH_KEYS


@pytest.mark.parametrize("endpoint", [
    "http://fcm.googleapis.com/fcm/send/abc",
    "https://127.0.0.1/push",
    "https://[::1]/push",
    "https://192.168.1.5/push",
    "https://169.254.169.254/latest/meta-data",
    "http://169.254.169.254/latest/meta-data",
    "https://fcm.googleapis.com:8443/fcm/send/abc",
    "https://user:pass@fcm.googleapis.com/fcm/send/abc",
    "https://fcm.googleapis.com/fcm/send/abc#frag",
])
def test_untrusted_push_endpoints_are_refused(endpoint):
    with pytest.raises(ValueError):
        push.validate_subscription(
            {"endpoint": endpoint, "keys": PUSH_KEYS})


def _fake_dns(address):
    def lookup(host, port, type=0):
        return [(2, 1, 6, "", (address, port))]
    return lookup


def test_public_https_host_is_accepted(monkeypatch):
    monkeypatch.setattr(push.socket, "getaddrinfo", _fake_dns("93.184.216.34"))
    got, keys = push.validate_subscription(
        {"endpoint": "https://ntfy.sh/up/abc", "keys": PUSH_KEYS})
    assert got == "https://ntfy.sh/up/abc" and keys == PUSH_KEYS


def test_private_resolved_host_is_refused(monkeypatch):
    monkeypatch.setattr(push.socket, "getaddrinfo", _fake_dns("10.0.0.5"))
    with pytest.raises(push.PushHostError) as caught:
        push.validate_subscription(
            {"endpoint": "https://ntfy.sh/up/abc", "keys": PUSH_KEYS})
    assert caught.value.host == "ntfy.sh"


def test_admin_allowed_hosts_allow_a_private_host(monkeypatch):
    monkeypatch.setenv("PUSH_ALLOWED_HOSTS", "push.internal.example, .lan.example")
    monkeypatch.setattr(push.socket, "getaddrinfo",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("DNS called")))
    for host in ("push.internal.example", "push.lan.example"):
        got, _keys = push.validate_subscription(
            {"endpoint": f"https://{host}/up/abc", "keys": PUSH_KEYS})
        assert got == f"https://{host}/up/abc"


def test_stored_subscription_with_blocked_host_is_kept_and_skipped(monkeypatch, caplog):
    calls = []
    sub = {"endpoint": "https://ntfy.sh/up/secret-path", "keys": PUSH_KEYS}
    monkeypatch.setattr(push.socket, "getaddrinfo", _fake_dns("10.0.0.5"))
    monkeypatch.setattr(push, "WEBPUSH_AVAILABLE", True)
    monkeypatch.setattr(push, "_vapid", "k")
    monkeypatch.setattr(push, "_push_subs", [sub])
    monkeypatch.setattr(push, "_save_subs", lambda: None)
    monkeypatch.setattr(push, "is_enabled", lambda name: True)
    monkeypatch.setattr(push, "webpush", lambda **kw: calls.append(kw), raising=False)
    with caplog.at_level("WARNING"):
        push.send_push_all("t", "b")
    assert calls == [] and push._push_subs == [sub]
    assert "ntfy.sh" in caplog.text and "secret-path" not in caplog.text


@pytest.mark.parametrize("keys", [
    {"p256dh": base64.urlsafe_b64encode(b"\x04" + b"\x01" * 63).rstrip(b"=").decode(),
     "auth": AUTH},
    {"p256dh": base64.urlsafe_b64encode(b"\x05" + b"\x01" * 64).rstrip(b"=").decode(),
     "auth": AUTH},
    {"p256dh": base64.urlsafe_b64encode(b"\x04" + b"\x01" * 64).rstrip(b"=").decode(),
     "auth": AUTH},
    {"p256dh": P256DH,
     "auth": base64.urlsafe_b64encode(b"\x02" * 15).rstrip(b"=").decode()},
    {"p256dh": P256DH,
     "auth": base64.urlsafe_b64encode(b"\x02" * 17).rstrip(b"=").decode()},
    {"p256dh": P256DH, "auth": "not base64!"},
])
def test_bad_push_keys_are_refused(keys):
    with pytest.raises(ValueError):
        push.validate_subscription(
            {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": keys})


@pytest.mark.parametrize("code", [404, 410])
def test_gone_subscription_is_removed(monkeypatch, code):
    sub = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": PUSH_KEYS}
    monkeypatch.setattr(push, "WEBPUSH_AVAILABLE", True)
    monkeypatch.setattr(push, "_vapid", "k")
    monkeypatch.setattr(push, "_push_subs", [sub])
    monkeypatch.setattr(push, "_save_subs", lambda: None)
    monkeypatch.setattr(push, "is_enabled", lambda name: True)

    class _Gone(Exception):
        def __init__(self, response):
            self.response = response

    def boom(**kw):
        raise _Gone(_Resp(code))
    # pywebpush may not be installed where the tests run; stand in for it.
    monkeypatch.setattr(push, "WebPushException", _Gone, raising=False)
    monkeypatch.setattr(push, "webpush", boom, raising=False)
    push.send_push_all("t", "b")
    assert push._push_subs == []


def test_invalid_stored_endpoint_is_never_contacted(monkeypatch):
    calls = []
    sub = {"endpoint": "http://127.0.0.1:9/push", "keys": {}}
    monkeypatch.setattr(push, "WEBPUSH_AVAILABLE", True)
    monkeypatch.setattr(push, "_vapid", "k")
    monkeypatch.setattr(push, "_push_subs", [sub])
    monkeypatch.setattr(push, "_save_subs", lambda: None)
    monkeypatch.setattr(push, "is_enabled", lambda name: True)
    monkeypatch.setattr(push, "webpush", lambda **kw: calls.append(kw), raising=False)
    push.send_push_all("t", "b")
    assert calls == [] and push._push_subs == []


def test_valid_push_passes_a_bounded_timeout(monkeypatch):
    calls = []
    sub = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": PUSH_KEYS}
    monkeypatch.setattr(push, "WEBPUSH_AVAILABLE", True)
    monkeypatch.setattr(push, "_vapid", "k")
    monkeypatch.setattr(push, "_push_subs", [sub])
    monkeypatch.setattr(push, "_save_subs", lambda: None)
    monkeypatch.setattr(push, "is_enabled", lambda name: True)
    monkeypatch.setattr(push, "webpush", lambda **kw: calls.append(kw), raising=False)
    push.send_push_all("t", "b")
    assert len(calls) == 1 and calls[0]["timeout"] == push.PUSH_TIMEOUT_S
    assert calls[0]["subscription_info"]["endpoint"] == sub["endpoint"]
