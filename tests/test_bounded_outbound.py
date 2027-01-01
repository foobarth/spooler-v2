"""Outbound HTTP responses are size-capped and read against a wall-clock
deadline, so a huge or trickling server cannot exhaust memory or hold a worker."""

import http.client
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import spooler_plugin
from httpd import outbound
from httpd import ui_printers as http_ui_printers
import spoolman


class _Response:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def read1(self, n):
        if not self.chunks:
            return b""
        chunk = self.chunks[0][:n]
        if len(chunk) == len(self.chunks[0]):
            self.chunks.pop(0)
        else:
            self.chunks[0] = self.chunks[0][n:]
        return chunk


class _ReadOnly:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def read(self, n=-1):
        if not self.chunks:
            return b""
        return self.chunks.pop(0)[:n] if n and n > 0 else self.chunks.pop(0)


def test_read_bounded_returns_up_to_the_limit():
    assert spooler_plugin.read_bounded(_Response([b"ab", b"cd"]), 4) == b"abcd"
    assert spooler_plugin.read_bounded(_ReadOnly([b"ab", b"cd"]), 4) == b"abcd"


def test_read_bounded_refuses_a_response_over_the_limit():
    with pytest.raises(spooler_plugin.ResponseTooLarge):
        spooler_plugin.read_bounded(_Response([b"abc", b"de"]), 4)
    with pytest.raises(outbound.ResponseTooLarge):
        spooler_plugin.read_bounded(_Response([b"x" * 100]), 10)


def test_read_bounded_enforces_a_wall_clock_deadline_on_a_trickle(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(spooler_plugin.http.time, "monotonic", lambda: clock[0])

    class _Trickle:
        def read1(self, n):
            clock[0] += 1.0
            return b"x"

    with pytest.raises(TimeoutError):
        spooler_plugin.read_bounded(_Trickle(), 1000, timeout=3)
    assert clock[0] == 4.0


def test_read_bounded_validates_its_limits():
    with pytest.raises(ValueError):
        spooler_plugin.read_bounded(_Response([b"x"]), 10, chunk_size=0)
    with pytest.raises(ValueError):
        spooler_plugin.read_bounded(_Response([b"x"]), -1)


def test_a_notification_plugin_refuses_an_oversized_response(bundled_channel_host, monkeypatch):
    module = bundled_channel_host.plugins["spooler.notify.webhook"].module

    class _Big:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read1(self, n):
            return b"x" * n

        def read(self, n=-1):
            return b"x" * 1024 * 1024

    monkeypatch.setattr(module, "_open", lambda req, timeout: _Big())
    with pytest.raises(module.ChannelError, match="too large"):
        module._request("https://example.org/hook")


def test_spoolman_refuses_an_oversized_response(monkeypatch):
    class _Big:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read1(self, n):
            return b"x" * n

        def read(self, n=-1):
            return b"x" * 1024 * 1024

    monkeypatch.setattr(spoolman, "get_spoolman_url", lambda: "http://spoolman.example")
    monkeypatch.setattr(spoolman.outbound, "urlopen", lambda req, timeout=None: _Big())
    with pytest.raises(spooler_plugin.ResponseTooLarge):
        spoolman.fetch_spool_index()


def test_the_spoolman_proxy_refuses_an_oversized_response(monkeypatch):
    class _Big:
        status = 200
        headers = {"Content-Type": "application/json"}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read1(self, n):
            return b"x" * n

        def read(self, n=-1):
            return b"x" * 1024 * 1024

    monkeypatch.setattr(http_ui_printers, "get_spoolman_url", lambda: "http://spoolman.example")
    monkeypatch.setattr(http_ui_printers.outbound, "urlopen", lambda req, timeout=None: _Big())
    response = http_ui_printers._proxy_spoolman_sync("GET", "/api/v1/spool", None)
    assert response.status_code == 502


def test_read_bounded_raises_on_a_cut_off_content_length_response():
    class _CutOff:
        length = 100

        def read1(self, n):
            if self.length == 100:
                self.length -= 10
                return b"x" * 10
            return b""

    with pytest.raises(http.client.IncompleteRead):
        spooler_plugin.read_bounded(_CutOff(), 1000, timeout=2)


def test_a_server_that_closes_early_is_an_incomplete_read():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"x" * 10)
            self.wfile.flush()
            self.close_connection = True

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02},
                     daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/")
        with outbound.urlopen(req, timeout=2) as resp, \
                pytest.raises(http.client.IncompleteRead):
            spooler_plugin.read_bounded(resp, 1000, timeout=2)
    finally:
        server.shutdown()
        server.server_close()


def test_spoolman_db_has_room_for_a_growing_filament_list():
    assert spoolman.SPOOLMAN_DB_MAX_RESPONSE_BYTES >= 32 * 1024 * 1024
