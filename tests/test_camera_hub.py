"""Many viewers share one connection to the printer's camera."""
import http.server
import threading
import time

import camera_hub

FRAME = b"\xff\xd8" + b"x" * 100 + b"\xff\xd9"


class _Cam(http.server.BaseHTTPRequestHandler):
    connections = 0
    open_now = 0

    def log_message(self, *a):
        pass

    def do_GET(self):
        type(self).connections += 1
        type(self).open_now += 1
        try:
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=f")
            self.end_headers()
            while True:
                self.wfile.write(b"--f\r\n\r\n" + FRAME + b"\r\n")
                self.wfile.flush()
                time.sleep(0.05)
        except Exception:
            pass
        finally:
            type(self).open_now -= 1


def _serve():
    _Cam.connections = 0
    _Cam.open_now = 0
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Cam)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/mjpeg"


def test_three_viewers_use_one_printer_connection_and_it_closes_after():
    srv, url = _serve()
    try:
        subs = [camera_hub.hubs.subscribe(url) for _ in range(3)]
        for s in subs:
            assert s.next(timeout=5) == FRAME
        assert _Cam.connections == 1
        for s in subs:
            s.close()
        deadline = time.monotonic() + 5
        while _Cam.open_now and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _Cam.open_now == 0
    finally:
        srv.shutdown()


def test_pictures_reuse_one_connection_and_it_closes_after_the_linger(monkeypatch):
    monkeypatch.setattr(camera_hub, "LINGER", 1.0)
    srv, url = _serve()
    try:
        assert camera_hub.hubs.picture(url, 5) == FRAME
        time.sleep(0.3)
        assert camera_hub.hubs.picture(url, 5) == FRAME
        assert _Cam.connections == 1             # the second picture reused the stream
        deadline = time.monotonic() + 6
        while _Cam.open_now and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _Cam.open_now == 0                # closed once nobody asked for a while
    finally:
        srv.shutdown()


def test_a_refused_camera_gives_no_picture_and_no_retry_loop():
    t0 = time.monotonic()
    assert camera_hub.hubs.picture("http://127.0.0.1:1/mjpeg", 3) is None
    assert time.monotonic() - t0 < 3


def test_camera_url_must_point_at_the_printer_or_an_allowed_host(monkeypatch):
    validate = camera_hub.validate_camera_url
    assert validate("http://192.0.2.10:8080/mjpeg", "192.0.2.10") == "http://192.0.2.10:8080/mjpeg"
    assert validate("192.0.2.10:3031/video", "192.0.2.10") == "http://192.0.2.10:3031/video"
    assert validate("https://192.0.2.10:8443/cam", "192.0.2.10") == "https://192.0.2.10:8443/cam"
    for bad in ("http://192.0.2.11/mjpeg", "http://127.0.0.1:9/cam",
                "http://169.254.169.254/latest/meta-data", "http://user:pass@192.0.2.10/cam",
                "//192.0.2.10/cam", "file:///etc/passwd", "http://192.0.2.10/cam#frag"):
        assert validate(bad, "192.0.2.10") is None, bad

    monkeypatch.setenv("CAMERA_ALLOWED_HOSTS", "cam.example.com,.cam.lan,10.0.0.0/24")
    for good in ("http://cam.example.com/live", "http://porch.cam.lan/live",
                 "http://10.0.0.42:8080/live"):
        assert validate(good, "192.0.2.10") == good
    assert validate("http://other.example.com/live", "192.0.2.10") is None


def test_camera_url_accepts_an_address_the_printer_name_resolves_to(monkeypatch):
    import ipaddress
    validate = camera_hub.validate_camera_url
    monkeypatch.setattr(camera_hub, "_host_addresses", lambda host: {
        "192.0.2.10"} if host == "cc1.lan" else {str(ipaddress.ip_address(host))})
    assert validate("http://192.0.2.10:8080/mjpeg", "cc1.lan") == "http://192.0.2.10:8080/mjpeg"
    assert validate("http://192.0.2.11:8080/mjpeg", "cc1.lan") is None
    assert validate("http://cc1.lan:8080/mjpeg", "cc1.lan") == "http://cc1.lan:8080/mjpeg"


def test_core_resolves_the_printer_name_off_the_event_loop(monkeypatch):
    import threading
    from printers.base import PrinterConnection
    seen = []

    def fake_validate(url, ip):
        seen.append((url, ip, threading.current_thread() is not threading.main_thread()))
        return url

    monkeypatch.setattr(camera_hub, "validate_camera_url", fake_validate)
    p = PrinterConnection("p1", "cc1.lan", "Bench")

    async def run():
        await p._set_camera_url_async("http://192.0.2.10:8080/mjpeg")
        assert p.camera_url == "http://192.0.2.10:8080/mjpeg"

    import asyncio
    asyncio.run(run())
    assert seen == [("http://192.0.2.10:8080/mjpeg", "cc1.lan", True)]


def test_core_ignores_a_camera_url_for_another_host(monkeypatch):
    from printers.base import PrinterConnection
    p = PrinterConnection("p1", "192.0.2.10", "Bench")
    p._set_camera_url("http://192.0.2.10:8080/mjpeg")
    assert p.camera_url == "http://192.0.2.10:8080/mjpeg"
    p._set_camera_url("http://192.0.2.99:8080/mjpeg")
    assert p.camera_url is None
    p._set_camera_url("https://192.0.2.10:8443/mjpeg")
    assert p.camera_url == "https://192.0.2.10:8443/mjpeg"


def test_camera_hub_uses_https_and_never_downgrades(monkeypatch):
    calls = []

    class Boom:
        def __init__(self, host, port, timeout):
            calls.append((host, port))

        def request(self, *a, **k):
            raise ConnectionRefusedError

        def close(self):
            pass

    monkeypatch.setattr(camera_hub.http.client, "HTTPSConnection", Boom)
    monkeypatch.setattr(camera_hub.http.client, "HTTPConnection",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("HTTP used for https")))
    hub = camera_hub._Hub("https://192.0.2.10:8443/mjpeg", camera_hub.CameraHubs())
    assert hub._pull_once() is False
    assert calls == [("192.0.2.10", 8443)]
    calls.clear()
    hub = camera_hub._Hub("https://192.0.2.10/mjpeg", camera_hub.CameraHubs())
    assert hub._pull_once() is False
    assert calls == [("192.0.2.10", 443)]
