"""ASGI tests for the UI printers/control/camera/proxy REST group (#184 slice 4).

These routes are native FastAPI handlers: the compatibility dispatcher must
not see them. They keep the session/permission/visibility/feature gates, the
Spooler error shape, streaming camera and upload bodies, and the JSON models.
"""

import asyncio
import base64
import io
import json
import threading
import urllib.error

import httpx
import pytest

import api_models
import api_tokens
import auth
import camera_hub
import control
import features
from httpd import common as http_common
from httpd import ui_printers as http_ui_printers
import idle_guard
import persistence
import state
from httpd import transport
import uploads
import users

JPEG = b"\xff\xd8" + b"x" * 40 + b"\xff\xd9"


class _Printer:
    def __init__(self, pid="p1", name="Bench", ptype="cc1", connected=True,
                 camera_url="http://192.0.2.10/mjpeg"):
        self.id = pid
        self.name = name
        self.printer_type = ptype
        self.connected = connected
        self.camera_url = camera_url
        self.ip = "192.0.2.10" if pid == "p1" else "192.0.2.11"
        self.access_code = ""
        self.mainboard_id = ""
        self.status = {}
        self.attrs = {}
        self.capabilities = frozenset({"upload", "temp_nozzle"})
        self.supports_upload = True
        self.upload_unsupported_reason = ""
        self.sent = []
        self.thumbnail_result = (b"png-bytes", "image/png")
        self.thumbnail_error = None

    async def fetch_thumbnail_data(self, filename):
        if self.thumbnail_error:
            raise self.thumbnail_error
        return self.thumbnail_result

    def to_dict(self):
        return {
            "id": self.id, "name": self.name, "printer_type": self.printer_type,
            "connected": self.connected, "state": "idle" if self.connected else "offline",
            "attrs": self.attrs, "camera_url": self.camera_url,
            "camera_connected": True, "nozzle_temp": None,
            "speed_factor": None, "phase": None, "gcode_pauses": None,
        }

    def set_pending_print(self, owner=None, job_id=None, labels=None, started_by=None,
                          leveling=None, via=None):
        self.pending_owner = owner

    def clear_pending_print(self):
        self.pending_owner = None

    async def upload_file(self, local_path, remote_name, start_after=False):
        self.sent.append((remote_name, start_after, local_path.read_bytes()))
        return True


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    api_tokens.reset_failures()
    auth._sessions.clear()
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    for key in ("camera", "print_snapshot", "external_api", "file_upload", "spoolman"):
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


@pytest.fixture
def two_printers(monkeypatch):
    p1, p2 = _Printer("p1"), _Printer("p2")
    monkeypatch.setattr(state, "printers", {"p1": p1, "p2": p2})
    return p1, p2


def _session(username: str) -> str:
    return auth._create_session(username)


def _cookie(token: str) -> str:
    return f"{auth.SESSION_COOKIE}={token}"


def _admin(username="boss"):
    users.create_user(username, "secret1", "admin")
    return _cookie(_session(username))


def _role_user(username, permissions, printers="*"):
    users.create_role(f"role-{username}", permissions, printers=printers)
    users.create_user(username, "secret1", f"role-{username}")
    return _cookie(_session(username))


@pytest.fixture
def running_loop():
    lp = asyncio.new_event_loop()
    t = threading.Thread(target=lp.run_forever, daemon=True)
    t.start()
    yield lp
    lp.call_soon_threadsafe(lp.stop)
    t.join(2)


# ── printers ────────────────────────────────────────────────────────────────

async def test_printers_list_is_native_filters_visibility_and_uses_legacy_defaults(
        client, two_printers, monkeypatch):
    worker = _role_user("worker", ["view"], printers=["p1"])
    r = await client.get("/api/printers", headers={"Cookie": worker})
    assert r.status_code == 200
    items = r.json()
    assert [p["id"] for p in items] == ["p1"]
    assert items[0]["nozzle_temp"] == 0 and items[0]["speed_factor"] == 100
    assert items[0]["phase"] == "" and items[0]["gcode_pauses"] == []
    # The canonical state is not mutated by the versionless translation.
    assert state.printers["p1"].to_dict()["nozzle_temp"] is None

    admin = _admin()
    all_items = (await client.get("/api/printers", headers={"Cookie": admin})).json()
    assert {p["id"] for p in all_items} == {"p1", "p2"}


async def test_printers_requires_a_session_unless_login_is_off(client, two_printers, monkeypatch):
    assert (await client.get("/api/printers")).status_code == 401
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    r = await client.get("/api/printers")
    assert r.status_code == 200 and {p["id"] for p in r.json()} == {"p1", "p2"}


async def test_printers_payload_matches_the_model(client, monkeypatch):
    from printers.base import PrinterConnection
    p = PrinterConnection("p1", "192.0.2.5", "Bench")
    p.connected = True
    monkeypatch.setattr(state, "printers", {"p1": p})
    admin = _admin()
    r = await client.get("/api/printers", headers={"Cookie": admin})
    assert r.status_code == 200
    api_models.Printer.model_validate(r.json()[0])


# ── printer types ───────────────────────────────────────────────────────────

async def test_spoolman_proxy_paths_require_view_and_login(client, two_printers, monkeypatch):
    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: True)
    called = []

    async def proxy(method, path, body=None):
        called.append(path)
        return api_models.json_response({"path": path})
    monkeypatch.setattr(http_ui_printers, "_proxy_spoolman_ui", proxy)
    empty = _role_user("noview", [])
    for path in ("/spoolman", "/spoolman/", "/spoolman/show/3", "/spool/anything"):
        r = await client.get(path, headers={"Cookie": empty, "Accept": "text/html"},
                             follow_redirects=False)
        assert r.status_code == 403 and r.json() == {
            "error": "forbidden", "need": "view"}, path
    assert called == []

    # /octoprint/... bypasses the static auth check in _native_static; an
    # unauthenticated request must not reach the Spoolman proxy fallback.
    r = await client.get("/octoprint/not-a-route", headers={"Accept": "text/html"},
                         follow_redirects=False)
    assert r.status_code in (302, 401, 403) and called == []


async def test_read_routes_require_view(client, two_printers, monkeypatch):
    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: True)
    empty = _role_user("noview", [])
    for path in ("/api/printers", "/api/camera/p1", f"/api/snapshot/{'a' * 32}",
                 "/api/thumbnail/p1/x.png", "/api/spoolman/api/v1/spool", "/api/v1/spool"):
        r = await client.get(path, headers={"Cookie": empty})
        assert r.status_code == 403, path
        assert r.json() == {"error": "forbidden", "need": "view"}, path


async def test_printer_types_requires_view_and_matches_the_model(client, cc2_plugin):
    r = await client.get("/api/printer-types")
    assert r.status_code == 401 and r.json() == {"error": "Unauthorized"}
    empty = _role_user("empty", [])
    r = await client.get("/api/printer-types", headers={"Cookie": empty})
    assert r.status_code == 403 and r.json() == {"error": "forbidden", "need": "view"}

    admin = _admin()
    r = await client.get("/api/printer-types", headers={"Cookie": admin})
    assert r.status_code == 200
    items = r.json()
    by_type = {item["type"]: item for item in items}
    assert "cc2" in by_type
    for item in items:
        api_models.PrinterTypeInfo.model_validate(item)
    assert by_type["cc2"]["access_code_label"] == "MQTT password"
    assert by_type["cc2"]["manufacturer"] == "Elegoo"
    assert by_type["cc2"]["model"] == "Centauri Carbon 2 (CC2)"


# ── advanced control ────────────────────────────────────────────────────────

async def test_control_log_needs_advanced_and_filters_hidden_printers(
        client, two_printers, monkeypatch):
    monkeypatch.setattr(control, "CONTROL_LOG", persistence.DATA_DIR / "control_log.json")
    control.CONTROL_LOG.write_text(json.dumps([
        {"time": 1, "user": "a", "printer": "Bench", "printer_id": "p1",
         "action": "home", "params": {}, "result": "ok"},
        {"time": 2, "user": "b", "printer": "Other", "printer_id": "p2",
         "action": "home", "params": {}, "result": "ok"},
    ]))
    tech = _role_user("tech", ["view", "printer.advanced"], printers=["p1"])
    r = await client.get("/api/control/log", headers={"Cookie": tech})
    assert r.status_code == 200
    entries = r.json()
    assert [e["printer_id"] for e in entries] == ["p1"]
    api_models.ControlLogEntry.model_validate(entries[0])

    r = await client.get("/api/control/log?printer=p2", headers={"Cookie": tech})
    assert r.status_code == 200 and r.json() == []

    op = _role_user("op", ["view", "printer.control"])
    r = await client.get("/api/control/log", headers={"Cookie": op})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "printer.advanced"}


async def test_idle_guard_reports_visible_printers_and_edit_permission(
        client, two_printers, monkeypatch):
    monkeypatch.setattr(idle_guard, "minutes", lambda: 15)
    monkeypatch.setattr(idle_guard, "seconds_left",
                        lambda pid: {"p1": 42, "p2": 7}[pid])
    tech = _role_user("tech", ["view", "printer.advanced"], printers=["p1"])
    r = await client.get("/api/control/idle-guard", headers={"Cookie": tech})
    assert r.status_code == 200
    body = r.json()
    assert body == {"minutes": 15, "can_edit": False, "printers": {"p1": 42}}
    api_models.IdleGuardStatus.model_validate(body)

    admin = _admin()
    body = (await client.get("/api/control/idle-guard", headers={"Cookie": admin})).json()
    assert body["can_edit"] is True and set(body["printers"]) == {"p1", "p2"}

    op = _role_user("op", ["view", "printer.control"])
    r = await client.get("/api/control/idle-guard", headers={"Cookie": op})
    assert r.status_code == 403 and r.json()["need"] == "printer.advanced"


# ── upload ──────────────────────────────────────────────────────────────────

@pytest.fixture
def upload_world(two_printers, running_loop, monkeypatch):
    p1, _p2 = two_printers
    monkeypatch.setattr(http_common, "ws_loop", lambda: running_loop)
    monkeypatch.setattr(uploads, "on_file_uploaded", lambda *a, **k: None)
    return p1


async def test_upload_streams_the_body_and_answers_the_model(client, upload_world, monkeypatch):
    sent = []

    def fake_send(printer, local_path, name, start, owner, loop, **kwargs):
        sent.append((printer.id, local_path.read_bytes(), name, start, owner, kwargs))
        return True
    monkeypatch.setattr(uploads, "send", fake_send)
    admin = _admin()
    r = await client.post("/api/upload/p1?name=box.gcode&start=1",
                          headers={"Cookie": admin}, content=b"G28\nG1 X1\n")
    assert r.status_code == 200
    body = r.json()
    assert body == {"ok": True, "filename": "box.gcode", "started": True}
    api_models.UploadResponse.model_validate(body)
    assert sent == [("p1", b"G28\nG1 X1\n", "box.gcode", True, "boss",
                     {"source": "upload", "permissions": set(users.PERMISSION_KEYS)})]
    assert not uploads.UPLOAD_DIR.exists() or not list(uploads.UPLOAD_DIR.iterdir())


async def test_upload_failure_cleanup_and_statuses(client, upload_world, monkeypatch):
    admin = _admin()
    monkeypatch.setattr(uploads, "send", lambda *a, **k: False)
    r = await client.post("/api/upload/p1?name=box.gcode",
                          headers={"Cookie": admin}, content=b"G28\n")
    assert r.status_code == 502 and r.json() == {
        "error": "Upload succeeded but starting the print failed", "filename": "box.gcode"}
    assert not uploads.UPLOAD_DIR.exists() or not list(uploads.UPLOAD_DIR.iterdir())

    monkeypatch.setattr(http_common, "ws_loop", lambda: None)
    r = await client.post("/api/upload/p1?name=box.gcode",
                          headers={"Cookie": admin}, content=b"G28\n")
    assert r.status_code == 503 and r.json() == {"error": "Server not ready"}
    assert not uploads.UPLOAD_DIR.exists() or not list(uploads.UPLOAD_DIR.iterdir())


async def test_upload_gates_auth_permission_feature_and_visibility(client, upload_world, monkeypatch):
    p1 = upload_world
    r = await client.post("/api/upload/p1?name=a.gcode", content=b"G28\n")
    assert r.status_code == 401 and r.json() == {"error": "Unauthorized"}

    viewer = _role_user("viewer1", ["view"])
    r = await client.post("/api/upload/p1?name=a.gcode", headers={"Cookie": viewer},
                          content=b"G28\n")
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "print.start"}

    admin = _admin()
    features.set_enabled("file_upload", False)
    r = await client.post("/api/upload/p1?name=a.gcode", headers={"Cookie": admin},
                          content=b"G28\n")
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "file_upload"}
    features.set_enabled("file_upload", True)

    restricted = _role_user("restricted", ["view", "print.start"], printers=["p2"])
    r = await client.post("/api/upload/p1?name=a.gcode", headers={"Cookie": restricted},
                          content=b"G28\n")
    assert r.status_code == 404 and r.json() == {"error": "Printer not found"}

    r = await client.post("/api/upload/p1?name=a.exe", headers={"Cookie": admin},
                          content=b"G28\n")
    assert r.status_code == 400 and "Unsupported" in r.json()["error"]

    r = await client.post("/api/upload/p1?name=a.gcode", headers={"Cookie": admin}, content=b"")
    assert r.status_code == 400 and r.json() == {"error": "Empty upload."}

    monkeypatch.setattr(uploads, "max_upload_bytes", lambda: 5)
    r = await client.post("/api/upload/p1?name=a.gcode", headers={"Cookie": admin},
                          content=b"G28\nG28\n")
    assert r.status_code == 413 and "too large" in r.json()["error"]

    monkeypatch.setattr(uploads, "max_upload_bytes", lambda: 500)
    monkeypatch.setattr(uploads, "refusal", lambda printer, start: (409, "Printer is offline"))
    r = await client.post("/api/upload/p1?name=a.gcode", headers={"Cookie": admin},
                          content=b"G28\n")
    assert r.status_code == 409 and r.json() == {"error": "Printer is offline"}

    monkeypatch.setattr(uploads, "refusal", lambda printer, start: None)
    with uploads.reserved("p1"):
        r = await client.post("/api/upload/p1?name=a.gcode", headers={"Cookie": admin},
                              content=b"G28\n")
    assert r.status_code == 409 and r.json() == {
        "error": "An upload to this printer is already in progress"}
    assert p1.sent == []


# ── camera and snapshots ────────────────────────────────────────────────────

class _Sub:
    def __init__(self, frames):
        self.frames = list(frames)
        self.closed = False

    def next(self, timeout):
        return self.frames.pop(0) if self.frames else None

    def close(self):
        self.closed = True


async def test_camera_streams_mjpeg_frames_through_the_shared_hub(
        client, two_printers, monkeypatch):
    p1, _ = two_printers
    p1.camera_url = "http://192.0.2.10/mjpeg"
    sub = _Sub([JPEG])
    seen = []
    monkeypatch.setattr(camera_hub.hubs, "subscribe",
                        lambda url: (seen.append(url), sub)[1])
    admin = _admin()
    r = await client.get("/api/camera/p1", headers={"Cookie": admin})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith(
        "multipart/x-mixed-replace; boundary=frame")
    assert r.headers["cache-control"] == "no-cache"
    assert b"--frame\r\nContent-Type: image/jpeg\r\n" in r.content
    assert JPEG in r.content
    assert seen == ["http://192.0.2.10/mjpeg"] and sub.closed


async def test_camera_gate_visibility_feature_and_errors(client, two_printers, monkeypatch):
    p1, _ = two_printers
    p1.camera_url = None
    admin = _admin()
    r = await client.get("/api/camera/p1", headers={"Cookie": admin})
    assert r.status_code == 404 and r.json() == {"error": "Camera not available"}
    p1.camera_url = "http://192.0.2.10/mjpeg"

    hidden = _role_user("hidden", ["view"], printers=["p2"])
    r = await client.get("/api/camera/p1", headers={"Cookie": hidden})
    assert r.status_code == 404 and r.json() == {"error": "Printer not found"}

    features.set_enabled("camera", False)
    r = await client.get("/api/camera/p1", headers={"Cookie": admin})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "camera"}
    features.set_enabled("camera", True)

    def broken(url):
        sub = _Sub([])

        def fail(timeout):
            raise OSError("no route")
        sub.next = fail
        return sub
    monkeypatch.setattr(camera_hub.hubs, "subscribe", broken)
    r = await client.get("/api/camera/p1", headers={"Cookie": admin})
    assert r.status_code == 503 and r.json() == {"error": "camera unavailable"}

    monkeypatch.setattr(camera_hub.hubs, "subscribe", lambda url: _Sub([]))
    r = await client.get("/api/camera/p1", headers={"Cookie": admin})
    assert r.status_code == 503 and r.json() == {"error": "camera returned no picture"}


def _basic(password: str) -> str:
    return "Basic " + base64.b64encode(f"spooler:{password}".encode()).decode()


async def test_snapshot_read_with_an_api_key(client, two_printers):
    persistence.append_history({"id": "a" * 32, "timestamp": "2026-10-06T21:00:00",
                                "printer_id": "p1", "filename": "a.gcode",
                                "end_state": "complete", "snapshot": True})
    persistence.append_history({"id": "b" * 32, "timestamp": "2026-10-06T22:00:00",
                                "printer_id": "p2", "filename": "b.gcode",
                                "end_state": "complete", "snapshot": True})
    persistence.save_snapshot("a" * 32, JPEG)
    persistence.save_snapshot("b" * 32, JPEG)
    key = api_tokens.create("HA", "read", printers=["p1"])[0]
    r = await client.get("/api/snapshot/" + "a" * 32, headers={
        "Authorization": _basic(key)})
    assert r.status_code == 200 and r.content == JPEG
    r = await client.get("/api/snapshot/" + "b" * 32, headers={
        "Authorization": _basic(key)})
    assert r.status_code == 404 and r.json() == {"error": "No picture for that print"}
    bad = api_tokens.create("upload", "upload", printers=["p1"])[0]
    r = await client.get("/api/snapshot/" + "a" * 32, headers={
        "Authorization": _basic(bad)})
    assert r.status_code == 403 and "can't read cameras" in r.json()["error"]


async def test_snapshot_visibility_feature_and_picture(client, two_printers):
    p1, p2 = two_printers
    persistence.append_history({"id": "a" * 32, "timestamp": "2026-10-06T21:00:00",
                                "printer_id": "p1", "filename": "a.gcode",
                                "end_state": "complete", "snapshot": True})
    persistence.append_history({"id": "b" * 32, "timestamp": "2026-10-06T22:00:00",
                                "printer_id": "p2", "filename": "b.gcode",
                                "end_state": "complete", "snapshot": True})
    persistence.save_snapshot("a" * 32, JPEG)
    persistence.save_snapshot("b" * 32, JPEG)
    worker = _role_user("worker", ["view"], printers=["p1"])
    r = await client.get("/api/snapshot/" + "a" * 32, headers={"Cookie": worker})
    assert r.status_code == 200 and r.content == JPEG
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["cache-control"] == "private, max-age=86400"
    r = await client.get("/api/snapshot/" + "b" * 32, headers={"Cookie": worker})
    assert r.status_code == 404 and r.json() == {"error": "No picture for that print"}
    r = await client.get("/api/snapshot/" + "c" * 32, headers={"Cookie": worker})
    assert r.status_code == 404 and r.json() == {"error": "No picture for that print"}

    features.set_enabled("print_snapshot", False)
    r = await client.get("/api/snapshot/" + "a" * 32, headers={"Cookie": worker})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "print_snapshot"}


# ── thumbnails ──────────────────────────────────────────────────────────────

class _ThumbResp:
    status = 200

    def __init__(self, body=b"png", ctype="image/png"):
        self.body, self.ctype = body, ctype

    def read(self, n=-1):
        return self.body if n is None or n < 0 else self.body[:n]

    def getheader(self, name, default=None):
        return self.ctype if name == "Content-Type" else default


async def test_thumbnail_fetches_through_the_driver_and_sets_headers(client, two_printers):
    p1, _ = two_printers
    seen = []

    async def fetch(name):
        seen.append(name)
        return b"png-bytes", "image/png"
    p1.fetch_thumbnail_data = fetch
    admin = _admin()
    r = await client.get("/api/thumbnail/p1/x%20y.png", headers={"Cookie": admin})
    assert r.status_code == 200 and r.content == b"png-bytes"
    assert r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "private, max-age=300"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert seen == ["x y.png"]


async def test_thumbnail_gates_auth_feature_visibility_and_path(client, two_printers, monkeypatch):
    p1, p2 = two_printers
    assert (await client.get("/api/thumbnail/p1/x.png")).status_code == 401

    admin = _admin()
    r = await client.get("/api/thumbnail/p1", headers={"Cookie": admin})
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}

    hidden = _role_user("hidden", ["view"], printers=["p1"])
    assert (await client.get("/api/thumbnail/p2/x.png",
                             headers={"Cookie": hidden})).status_code == 404

    p2.thumbnail_result = None
    r = await client.get("/api/thumbnail/p2/x.png", headers={"Cookie": admin})
    assert r.status_code == 404 and r.json() == {"error": "Thumbnail unavailable"}

    features.set_enabled("camera", False)
    r = await client.get("/api/thumbnail/p1/x.png", headers={"Cookie": admin})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "camera"}
    features.set_enabled("camera", True)

    p1.thumbnail_error = OSError("connection refused")
    r = await client.get("/api/thumbnail/p1/x.png", headers={"Cookie": admin})
    assert r.status_code == 404 and r.json() == {"error": "Thumbnail unavailable"}


async def test_thumbnail_refuses_traversal_names_and_sanitizes_content_type(
        client, two_printers):
    p1, _ = two_printers
    admin = _admin()
    for bad in ("..%2Fsecret.png", "x%5Cy.png", "a%00b.png", "a" * 256 + ".png"):
        r = await client.get(f"/api/thumbnail/p1/{bad}", headers={"Cookie": admin})
        assert r.status_code == 400, bad
        assert r.json() == {"error": "Invalid thumbnail name"}

    for ctype, body, expected in (
            ("text/html", b"<html>", "application/octet-stream"),
            ("image/svg+xml", b"<svg/>", "application/octet-stream"),
            ("text/plain", b"\xff\xd8\xff\xe0jpeg", "image/jpeg"),
            ("image/png", b"\xff\xd8\xff\xe0jpeg", "image/jpeg"),
            ("application/octet-stream", b"\x89PNG\r\n\x1a\nrest", "image/png"),
            ("text/plain", b"GIF89a...", "image/gif"),
            ("text/plain", b"RIFF\x00\x00\x00\x00WEBP...", "image/webp"),
            ("image/jpg", b"jpg-bytes", "image/jpeg"),
            ("image/png; charset=binary", b"png-bytes", "image/png")):
        p1.thumbnail_result = (body, ctype)
        r = await client.get("/api/thumbnail/p1/x.png", headers={"Cookie": admin})
        assert r.status_code == 200
        assert r.headers["content-type"] == expected, ctype
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["content-disposition"] == "inline"
        assert r.headers["cache-control"] == "private, max-age=300"


# ── proxies ─────────────────────────────────────────────────────────────────

async def test_spoolman_proxy_needs_login_and_auth_status(client, monkeypatch):
    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: True)
    for path, status, location in (
        ("/spoolman/", 302, "/login?next=/spoolman/"),
        ("/spoolman/spool", 302, "/login?next=/spoolman/spool"),
        ("/spoolman", 302, "/login?next=/spoolman"),
    ):
        r = await client.get(path, follow_redirects=False)
        assert r.status_code == status and r.headers["location"] == location
    r = await client.get("/api/v1/spool")
    assert r.status_code == 401 and r.json() == {"error": "Unauthorized"}
    r = await client.get("/api/spoolman/api/v1/spool")
    assert r.status_code == 401 and r.json() == {"error": "Unauthorized"}


async def test_spoolman_redirects_and_ui_proxy_route_arguments(client, monkeypatch):
    calls = []

    def fake_ui(method, sm_path, body=None):
        calls.append((method, sm_path, body))
        return api_models.json_response({"path": sm_path, "method": method})

    monkeypatch.setattr(http_ui_printers, "_proxy_spoolman_ui_sync", fake_ui)
    monkeypatch.setattr(http_ui_printers, "get_spoolman_url",
                        lambda: "http://spoolman.example:7912")
    admin = _admin()

    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: True)
    r = await client.get("/spoolman", headers={"Cookie": admin}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/spoolman/"
    # The fake root page has no /_app/ (an older interface), so it goes to /spool.
    r = await client.get("/spoolman/", headers={"Cookie": admin}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/spool"
    r = await client.get("/spoolman/show/3?x=1", headers={"Cookie": admin})
    assert r.status_code == 200 and r.json() == {"path": "/show/3?x=1", "method": "GET"}
    assert calls == [("GET", "/", None), ("GET", "/show/3?x=1", None)]

    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: False)
    for path in ("/spoolman", "/spoolman/", "/spoolman/show/3"):
        r = await client.get(path, headers={"Cookie": admin}, follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["location"] == "http://spoolman.example:7912/"

    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: True)
    features.set_enabled("spoolman", False)
    before = len(calls)
    r = await client.get("/spoolman/", headers={"Cookie": admin})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "spoolman"}
    assert len(calls) == before


async def test_api_v1_proxy_and_its_body_and_feature_gates(client, monkeypatch):
    calls = []

    def fake_ui(method, sm_path, body=None):
        calls.append((method, sm_path, body))
        return api_models.json_response({"path": sm_path})
    monkeypatch.setattr(http_ui_printers, "_proxy_spoolman_ui_sync", fake_ui)
    admin = _admin()

    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: False)
    r = await client.get("/api/v1/spool", headers={"Cookie": admin})
    assert r.status_code == 404 and r.json() == {"error": "Not found"}
    assert calls == []

    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: True)
    r = await client.get("/api/v1/spool", headers={"Cookie": admin})
    assert r.status_code == 200 and r.json() == {"path": "/api/v1/spool"}
    r = await client.post("/api/v1/spool", headers={"Cookie": admin},
                          json={"filament_id": 1})
    assert r.status_code == 200
    r = await client.patch("/api/v1/spool/1", headers={"Cookie": admin},
                           content=b'{"x": 1}')
    assert r.status_code == 200
    r = await client.delete("/api/v1/spool/1", headers={"Cookie": admin})
    assert r.status_code == 200
    assert calls == [
        ("GET", "/api/v1/spool", None),
        ("POST", "/api/v1/spool", b'{"filament_id":1}'),
        ("PATCH", "/api/v1/spool/1", b'{"x": 1}'),
        ("DELETE", "/api/v1/spool/1", None),
    ]

    before = len(calls)
    features.set_enabled("spoolman", False)
    r = await client.get("/api/v1/spool", headers={"Cookie": admin})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "spoolman"}
    assert len(calls) == before
    features.set_enabled("spoolman", True)

    r = await client.post("/api/v1/spool", headers={
        "Cookie": admin, "Content-Length": str(http_ui_printers.MAX_BODY + 1)},
        content=b"x")
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}
    assert len(calls) == before


@pytest.mark.parametrize("prefix", ["/api/spoolman/api/v1", "/api/v1"])
@pytest.mark.parametrize("method, path", [("POST", "/spool"), ("PATCH", "/spool/1"), ("DELETE", "/spool/1")])
async def test_changing_spoolman_needs_filament_manage(client, monkeypatch, prefix, method, path):
    reached = []

    def fake(verb, sm_path, body=None):
        reached.append((verb, sm_path))
        return api_models.json_response({})
    monkeypatch.setattr(http_ui_printers, "_proxy_spoolman_sync", fake)
    monkeypatch.setattr(http_ui_printers, "_proxy_spoolman_ui_sync", fake)
    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: True)
    for role in ("family", "viewer", "operator"):
        users.create_user(f"a-{role}", "secret1", role)
        r = await client.request(method, prefix + path, json={"remaining_weight": 1},
                                 headers={"Cookie": _cookie(_session(f"a-{role}"))})
        assert r.status_code == 403, role
        assert r.json() == {"error": "forbidden", "need": "filament.manage"}
    assert reached == []
    keeper = _role_user("keeper", ["view", "filament.manage"])
    r = await client.request(method, prefix + path, json={"remaining_weight": 1},
                             headers={"Cookie": keeper})
    assert r.status_code == 200 and reached == [(method, "/api/v1" + path)]
    viewer = _cookie(_session("a-viewer"))
    r = await client.get(prefix + "/spool", headers={"Cookie": viewer})
    assert r.status_code == 200 and reached[-1] == ("GET", "/api/v1/spool")


async def test_api_spoolman_proxy_routes_and_invalid_path(client, monkeypatch, two_printers):
    calls = []
    real_api = http_ui_printers._proxy_spoolman_sync

    def fake_api(method, path, body=None):
        calls.append((method, path, body))
        return api_models.json_response({"path": path, "method": method})
    monkeypatch.setattr(http_ui_printers, "_proxy_spoolman_sync", fake_api)
    admin = _admin()

    # The /api/spoolman API proxy is not switched by spoolman.proxy.
    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: False)
    r = await client.get("/api/spoolman/api/v1/spool?x=1", headers={"Cookie": admin})
    assert r.status_code == 200 and r.json() == {"path": "/api/v1/spool?x=1",
                                                 "method": "GET"}
    r = await client.post("/api/spoolman/api/v1/spool", headers={"Cookie": admin},
                          json={"filament_id": 1})
    assert r.status_code == 200
    r = await client.patch("/api/spoolman/api/v1/spool/1", headers={"Cookie": admin},
                           content=b"{}")
    assert r.status_code == 200
    r = await client.delete("/api/spoolman/api/v1/spool/1", headers={"Cookie": admin})
    assert r.status_code == 200
    assert calls == [
        ("GET", "/api/v1/spool?x=1", None),
        ("POST", "/api/v1/spool", b'{"filament_id":1}'),
        ("PATCH", "/api/v1/spool/1", b"{}"),
        ("DELETE", "/api/v1/spool/1", None),
    ]

    r = await client.post("/api/spoolman/api/v1/spool", headers={
        "Cookie": admin, "Content-Length": str(http_ui_printers.MAX_BODY + 1)},
        content=b"x")
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}

    features.set_enabled("spoolman", False)
    r = await client.get("/api/spoolman/api/v1/spool", headers={"Cookie": admin})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "spoolman"}
    features.set_enabled("spoolman", True)
    monkeypatch.setattr(http_ui_printers, "_proxy_spoolman_sync", real_api)
    r = await client.get("/api/spoolman", headers={"Cookie": admin})
    assert r.status_code == 400 and r.json() == {"error": "Invalid Spoolman path"}


class _Upstream:
    def __init__(self, body=b"{}", status=200, ctype="application/json"):
        self.body, self.status = body, status
        self.headers = type("Headers", (), {"get": lambda s, k, d=None: ctype})()
        self.url = "http://spoolman"

    def read(self, n=-1):
        data = self.body
        self.body = b""
        return data if n is None or n < 0 else data[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


async def test_spoolman_proxy_upstream_headers_and_errors_without_cors(client, monkeypatch):
    monkeypatch.setattr(http_ui_printers, "get_spoolman_url",
                        lambda: "http://spoolman.example:7912")
    admin = _admin()
    requests = []
    responses = [
        _Upstream(b'{"id": 1}'),
        _Upstream(b"", status=204),
    ]

    def fake_urlopen(req, timeout=0):
        requests.append((req.get_method(), req.full_url, req.data, timeout))
        return responses.pop(0)

    monkeypatch.setattr(http_ui_printers.outbound, "urlopen", fake_urlopen)
    r = await client.get("/api/spoolman/api/v1/spool/1?x=1", headers={"Cookie": admin})
    assert r.status_code == 200 and r.content == b'{"id": 1}'
    assert r.headers["content-type"] == "application/json"
    assert "access-control-allow-origin" not in r.headers
    assert r.headers["content-length"] == "9"
    assert requests[0][:2] == ("GET",
                               "http://spoolman.example:7912/api/v1/spool/1?x=1")

    r = await client.get("/api/spoolman/api/v1/spool", headers={"Cookie": admin})
    assert r.status_code == 204 and r.content == b""
    assert "access-control-allow-origin" not in r.headers

    def http_error(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 418, "Teapot", {}, None)
    monkeypatch.setattr(http_ui_printers.outbound, "urlopen", http_error)
    r = await client.get("/api/spoolman/api/v1/spool", headers={"Cookie": admin})
    assert r.status_code == 418 and "error" in r.json()
    assert "access-control-allow-origin" not in r.headers

    def unreachable(req, timeout=0):
        raise OSError("down")
    monkeypatch.setattr(http_ui_printers.outbound, "urlopen", unreachable)
    r = await client.get("/api/spoolman/api/v1/spool", headers={"Cookie": admin})
    assert r.status_code == 502 and r.json()["error"].startswith("Spoolman unreachable:")


async def test_spoolman_ui_proxy_rewrites_html_and_forwards_errors(client, monkeypatch):
    monkeypatch.setattr(http_ui_printers, "get_spoolman_url",
                        lambda: "http://spoolman.example:7912")
    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: True)
    admin = _admin()
    monkeypatch.setattr(
        http_ui_printers.outbound, "urlopen",
        lambda req, timeout=0: _Upstream(
            b'<html><head><link href="/_app/app.css"></head><body><img src="/a.png"></body></html>',
            ctype="text/html"))
    r = await client.get("/api/v1/page", headers={"Cookie": admin})
    assert r.status_code == 200
    assert r.headers["content-type"] == "text/html; charset=utf-8"
    assert "access-control-allow-origin" not in r.headers
    assert '/spoolman/a.png' in r.text and 'src="/spoolman/' in r.text
    assert "history.replaceState" not in r.text and "<script" not in r.text
    r = await client.get("/spoolman/", headers={"Cookie": admin}, follow_redirects=False)
    assert r.status_code == 200 and '/spoolman/_app/app.css' in r.text

    def http_error(req, timeout=0):
        raise urllib.error.HTTPError(
            req.full_url, 404, "Not found", {}, io.BytesIO(b'{"detail": "gone"}'))
    monkeypatch.setattr(http_ui_printers.outbound, "urlopen", http_error)
    r = await client.get("/api/v1/page", headers={"Cookie": admin})
    assert r.status_code == 404 and r.content == b'{"detail": "gone"}'
    assert r.headers["content-type"] == "application/json"


async def test_spool_path_serves_the_spoolman_index_for_older_versions(client, monkeypatch):
    monkeypatch.setattr(http_ui_printers, "get_spoolman_url",
                        lambda: "http://spoolman.example:7912")
    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: True)
    admin = _admin()
    seen = []

    def fake_urlopen(req, timeout=0):
        seen.append(req.full_url if hasattr(req, "full_url") else req)
        return _Upstream(b'<html><head></head><body><a href="/filament"></a></body></html>',
                         ctype="text/html")

    monkeypatch.setattr(http_ui_printers.outbound, "urlopen", fake_urlopen)
    r = await client.get("/spool", headers={"Cookie": admin, "Accept": "text/html"})
    assert r.status_code == 200
    assert seen == ["http://spoolman.example:7912/"]
    assert "history.replaceState" not in r.text and "<script" not in r.text
    assert 'href="/spoolman/filament"' in r.text


async def test_spoolman_root_serves_new_interface_and_redirects_old_one(client, monkeypatch):
    monkeypatch.setattr(http_ui_printers, "get_spoolman_url",
                        lambda: "http://spoolman.example:7912")
    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: True)
    admin = _admin()

    def upstream(html):
        monkeypatch.setattr(
            http_ui_printers.outbound, "urlopen",
            lambda req, timeout=0: _Upstream(html.encode(), ctype="text/html"))

    upstream('<html><head><link href="/_app/app.css"></head></html>')
    r = await client.get("/spoolman/", headers={"Cookie": admin}, follow_redirects=False)
    assert r.status_code == 200 and '/spoolman/_app/app.css' in r.text

    upstream('<html><head><link href="/style.css"></head></html>')
    r = await client.get("/spoolman/", headers={"Cookie": admin}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/spool"


async def test_options_keeps_cors_behavior(client):
    r = await client.options("/api/printers")
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "*"
    assert "GET" in r.headers["access-control-allow-methods"]
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(http_ui_printers, "proxy_spoolman_enabled", lambda: True)
    try:
        for path in ("/api/spoolman/api/v1/spool", "/api/v1/spool", "/spoolman/",
                     "/some-asset.js"):
            r = await client.options(path)
            assert r.status_code == 200 and "access-control-allow-origin" not in r.headers, path
    finally:
        monkeypatch.undo()
