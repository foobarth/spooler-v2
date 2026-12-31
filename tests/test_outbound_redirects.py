"""Outbound HTTP clients refuse cross-origin redirects and never forward credentials."""

import json
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import buttons
import config
from httpd import outbound
import spaghetti
import spooler_plugin
import spoolman
import update_check
from httpd import ui_printers as http_ui_printers
from httpd import ui_reports as http_ui_reports
from power import vendors


class _Server:
    def __init__(self, responder):
        self.hits: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                outer.hits.append({
                    "method": self.command,
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                    "api_key": self.headers.get("X-Api-Key"),
                    "body": body,
                })
                status, headers, payload = responder(self.command, self.path)
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                if payload:
                    self.wfile.write(payload)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever,
                         kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def redirect_pair():
    target = _Server(lambda method, path: (200, {"Content-Type": "application/json"},
                                           b'{"ok": true}'))
    redirector = _Server(lambda method, path: (302, {"Location": target.base + path}, b""))
    yield redirector, target
    redirector.close()
    target.close()


def test_sdk_opener_refuses_cross_origin_redirect_without_contacting_target(redirect_pair):
    redirector, target = redirect_pair
    req = urllib.request.Request(redirector.base + "/start",
                                 headers={"Authorization": "Bearer s3cret",
                                          "X-Api-Key": "key-s3cret"})
    with pytest.raises(spooler_plugin.RedirectRefused) as exc:
        spooler_plugin.urlopen(req, timeout=2)
    assert "redirect" in str(exc.value).lower()
    assert "s3cret" not in str(exc.value)
    assert target.hits == []
    assert redirector.hits[0]["authorization"] == "Bearer s3cret"
    assert redirector.hits[0]["api_key"] == "key-s3cret"


def test_same_origin_redirect_is_followed_with_headers():
    def respond(method, path):
        if path == "/a":
            return 302, {"Location": "/b"}, b""
        return 200, {"Content-Type": "application/json"}, b'{"ok": true}'

    server = _Server(respond)
    try:
        req = urllib.request.Request(server.base + "/a",
                                     headers={"Authorization": "Bearer s3cret"})
        with spooler_plugin.urlopen(req, timeout=2) as response:
            assert response.status == 200
            assert json.loads(response.read()) == {"ok": True}
        assert [hit["path"] for hit in server.hits] == ["/a", "/b"]
        assert all(hit["authorization"] == "Bearer s3cret" for hit in server.hits)
    finally:
        server.close()


def test_core_outbound_opener_refuses_cross_origin_redirect(redirect_pair):
    redirector, target = redirect_pair
    req = urllib.request.Request(redirector.base + "/x",
                                 headers={"Authorization": "Bearer s3cret"})
    with pytest.raises(outbound.RedirectRefused):
        outbound.urlopen(req, timeout=2)
    assert target.hits == []


def test_redirect_message_without_a_usable_target():
    message = spooler_plugin.http._redirect_message("http://")
    assert "another address" in message.lower()


def test_spoolman_refuses_cross_origin_redirect(redirect_pair):
    redirector, target = redirect_pair
    config.set("spoolman.url", redirector.base)
    result = spoolman.test_spoolman_connection()
    assert result["ok"] is False
    assert "redirect" in result["message"].lower()
    assert target.hits == []
    with pytest.raises(outbound.RedirectRefused):
        spoolman.fetch_spool_index()
    assert target.hits == []


def test_buttons_refuse_cross_origin_redirect(redirect_pair):
    redirector, target = redirect_pair
    button = {"id": "b1", "label": "X", "confirm": False, "method": "POST",
              "body": None, "when": "any", "placement": None,
              "url": redirector.base + "/hook", "token": "s3cret"}
    result = buttons.fire_button(button, None)
    assert result["ok"] is False
    assert "redirect" in result["error"].lower()
    assert "s3cret" not in json.dumps(result)
    assert target.hits == []


def test_power_vendors_refuse_cross_origin_redirect(redirect_pair):
    redirector, target = redirect_pair
    creds = vendors.Credentials(token="s3cret")
    status, data = vendors._request(redirector.base, "/api/states", creds,
                                    token="s3cret")
    assert (status, data) == (None, None)
    assert target.hits == []
    assert redirector.hits[0]["authorization"] == "Bearer s3cret"


def test_spaghetti_refuses_cross_origin_redirect(redirect_pair, monkeypatch):
    redirector, target = redirect_pair
    monkeypatch.setattr(spaghetti, "settings", lambda: {
        "url": redirector.base, "spooler_url": "http://example.com", "token": "s3cret"})
    monkeypatch.setattr(spaghetti, "offer_image", lambda jpeg: "token")
    monkeypatch.setattr(spaghetti, "take_image", lambda token: None)
    with pytest.raises(spaghetti.DetectError) as exc:
        spaghetti.ask_detector(b"jpeg")
    assert "redirect" in str(exc.value).lower()
    assert "s3cret" not in str(exc.value)
    assert target.hits == []


def test_ui_spoolman_proxy_refuses_cross_origin_redirect(redirect_pair, monkeypatch):
    redirector, target = redirect_pair
    monkeypatch.setattr(http_ui_printers, "get_spoolman_url", lambda: redirector.base)
    response = http_ui_printers._proxy_spoolman_sync("GET", "/api/v1/spool", None)
    assert response.status_code == 502
    assert target.hits == []


def test_spoolman_use_refuses_redirect_as_definite_error(redirect_pair):
    redirector, target = redirect_pair
    config.set("spoolman.url", redirector.base)
    result = spoolman.spoolman_use(1, 2.0)
    assert result["outcome"] == "error"
    assert "redirect" in result["message"].lower()
    assert target.hits == []


def test_moonraker_and_prusa_requests_use_sdk_opener_with_api_key(
        moonraker_plugin, prusa_plugin, monkeypatch):
    from printers import make_printer

    class Reply:
        def __init__(self):
            self._data = b"{}"

        def read(self, n=-1):
            data, self._data = self._data, b""
            return data if n is None or n < 0 else data[:n]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    for fixture, kind, path, expected_url in (
            (moonraker_plugin, "moonraker", "/printer/info",
             "http://192.0.2.5:7125/printer/info"),
            (prusa_plugin, "prusa", "/api/v1/status",
             "http://192.0.2.5/api/v1/status")):
        plugin_id = ("spooler.printer.klipper.moonraker" if kind == "moonraker"
                     else "spooler.printer.prusa.prusalink")
        module = fixture.plugins[plugin_id].module
        seen = []

        def fake_urlopen(req, timeout=0, _seen=seen):
            _seen.append((req.full_url, req.get_header("X-api-key"), timeout))
            return Reply()

        monkeypatch.setattr(module, "urlopen", fake_urlopen)
        p = make_printer(kind, "pid1", "192.0.2.5", "Test")
        p.driver.access_code = "s3cret"
        assert p.driver._request("GET", path) == {}
        assert seen == [(expected_url, "s3cret", 5)]


def test_ui_reports_import_uses_outbound_opener_for_all_four_requests(monkeypatch):
    def respond(method, path):
        path_only = urllib.parse.urlsplit(path).path
        if path_only == "/api/v1/vendor":
            body = b"[]" if method == "GET" else b'{"id": 9}'
            return 200, {"Content-Type": "application/json"}, body
        if path_only == "/api/v1/filament":
            body = b"[]" if method == "GET" else b'{"id": 1}'
            return 200, {"Content-Type": "application/json"}, body
        return 404, {}, b""

    server = _Server(respond)
    real_urlopen = outbound.urlopen
    calls = []

    def wrapped(req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        method = "GET" if isinstance(req, str) else req.get_method()
        calls.append((method, url))
        return real_urlopen(req, timeout=timeout)

    monkeypatch.setattr(outbound, "urlopen", wrapped)
    monkeypatch.setattr(spoolman, "get_spoolman_url", lambda: server.base)
    monkeypatch.setattr(spoolman, "get_spoolman_db", lambda: [
        {"id": "f1", "manufacturer": "Example", "material": "PLA"}])
    try:
        status, data = http_ui_reports._import_filaments_sync("Example")
    finally:
        server.close()
    assert status == 200 and data["created"] == 1
    assert [(method, path) for method, url in calls
            for path in (urllib.parse.urlsplit(url).path,)] == [
        ("GET", "/api/v1/vendor"), ("POST", "/api/v1/vendor"),
        ("GET", "/api/v1/filament"), ("POST", "/api/v1/filament")]
    assert all(url.startswith(server.base) for _method, url in calls)


def test_update_check_refuses_cross_origin_redirect(redirect_pair, monkeypatch):
    redirector, target = redirect_pair
    monkeypatch.setattr(update_check, "RELEASE_URL", redirector.base + "/release")
    with pytest.raises(outbound.RedirectRefused):
        update_check.fetch_latest(timeout=2)
    assert target.hits == []


def test_ui_reports_filament_import_refuses_cross_origin_redirect(redirect_pair, monkeypatch):
    redirector, target = redirect_pair
    monkeypatch.setattr(spoolman, "get_spoolman_url", lambda: redirector.base)
    monkeypatch.setattr(spoolman, "get_spoolman_db", lambda: [
        {"id": "f1", "manufacturer": "Example", "material": "PLA"}])
    status, data = http_ui_reports._import_filaments_sync("Example")
    assert status == 500 and "Vendor error" in data["error"]
    assert target.hits == []
