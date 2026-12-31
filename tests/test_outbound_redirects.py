"""Outbound HTTP clients refuse cross-origin redirects and never forward credentials."""

import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import buttons
import config
import outbound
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
                    "body": body,
                })
                status, headers, payload = responder(self.path)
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
    target = _Server(lambda path: (200, {"Content-Type": "application/json"},
                                   b'{"ok": true}'))
    redirector = _Server(lambda path: (302, {"Location": target.base + path}, b""))
    yield redirector, target
    redirector.close()
    target.close()


def test_sdk_opener_refuses_cross_origin_redirect_without_contacting_target(redirect_pair):
    redirector, target = redirect_pair
    req = urllib.request.Request(redirector.base + "/start",
                                 headers={"Authorization": "Bearer s3cret"})
    with pytest.raises(spooler_plugin.RedirectRefused) as exc:
        spooler_plugin.urlopen(req, timeout=2)
    assert "redirect" in str(exc.value).lower()
    assert "s3cret" not in str(exc.value)
    assert target.hits == []
    assert redirector.hits[0]["authorization"] == "Bearer s3cret"


def test_same_origin_redirect_is_followed_with_headers():
    def respond(path):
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


def test_installed_default_opener_protects_plain_urlopen(redirect_pair):
    redirector, target = redirect_pair
    outbound.install_default_opener()
    req = urllib.request.Request(redirector.base + "/x",
                                 headers={"Authorization": "Bearer s3cret"})
    with pytest.raises(outbound.RedirectRefused):
        urllib.request.urlopen(req, timeout=2)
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
