"""ASGI tests for the UI history, stats, ledger and Spoolman group (#184 slice 4).

These routes are native FastAPI handlers: the compatibility dispatcher must
not see them. They keep the session/permission/visibility/feature gates, the
Spooler error shape, CSV/export responses, body limits and the JSON models.
"""

import asyncio
import json
import threading
import time
import urllib.parse
import urllib.request

import httpx
import pytest

import api_models
import auth
import features
from httpd import common as http_common
from httpd import ui_reports as http_ui_reports
import ledger
import persistence
import spoolman
import state
from httpd import transport
import users


class _Printer:
    def __init__(self, pid="p1"):
        self.id = pid
        self.name = f"Printer {pid}"
        self.printer_type = "cc1"
        self.connected = True

    def to_dict(self):
        return {"id": self.id, "name": self.name, "printer_type": self.printer_type,
                "connected": self.connected, "state": "idle"}

    def print_context(self):
        return {"print_id": None, "job_id": None}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    auth._sessions.clear()
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    features.set_enabled("statistics", True)
    features.set_enabled("spoolman", True)
    yield
    auth._sessions.clear()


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
def printers(monkeypatch):
    p1, p2 = _Printer("p1"), _Printer("p2")
    monkeypatch.setattr(state, "printers", {"p1": p1, "p2": p2})
    return p1, p2


@pytest.fixture
def running_loop():
    lp = asyncio.new_event_loop()
    t = threading.Thread(target=lp.run_forever, daemon=True)
    t.start()
    yield lp
    lp.call_soon_threadsafe(lp.stop)
    t.join(2)


def _cookie(username: str) -> str:
    return f"{auth.SESSION_COOKIE}={auth._create_session(username)}"


def _admin(username="boss") -> str:
    users.create_user(username, "secret1", "admin")
    return _cookie(username)


def _role_user(username: str, permissions: list[str], printers="*") -> str:
    users.create_role(f"role-{username}", permissions, printers=printers)
    users.create_user(username, "secret1", f"role-{username}")
    return _cookie(username)


def _history(entry_id, filename, printer_id=None, **extra):
    entry = {
        "id": entry_id, "timestamp": "2026-12-09T10:00:00", "filename": filename,
        "end_time": "2026-12-09T10:00:00", "end_state": "complete", "filament_g": 1.0,
        "filament_mm": 300, "print_time_s": 60,
    }
    if printer_id is not None:
        entry["printer_id"] = printer_id
        entry.setdefault("printer_name", f"Printer {printer_id}")
    entry.update(extra)
    persistence.append_history(entry)
    return entry


# ── history list, CSV, export and update ─────────────────────────────────────

async def test_history_list_native_auth_visibility_and_model(client, printers):
    assert (await client.get("/api/history")).status_code == 401
    _history("a" * 32, "mine.gcode", "p1")
    _history("b" * 32, "theirs.gcode", "p2")
    _history("c" * 32, "legacy.gcode")

    worker = _role_user("worker", ["view"], printers=["p1"])
    r = await client.get("/api/history", headers={"Cookie": worker})
    assert r.status_code == 200
    items = r.json()
    assert [e["filename"] for e in items] == ["mine.gcode", "legacy.gcode"]
    for item in items:
        api_models.HistoryEntry.model_validate(item)

    admin = _admin()
    r = await client.get("/api/history", headers={"Cookie": admin})
    assert r.status_code == 200 and len(r.json()) == 3
    api_models.HistoryEntry.model_validate(r.json()[0])

    # The list is not gated on the statistics feature.
    features.set_enabled("statistics", False)
    r = await client.get("/api/history", headers={"Cookie": admin})
    assert r.status_code == 200


async def test_history_update_native_permissions_visibility_and_validation(
        client, printers, monkeypatch):
    assert (await client.patch("/api/history/x", json={"reference": "1"})).status_code == 401
    _history("a" * 32, "mine.gcode", "p1")
    _history("b" * 32, "theirs.gcode", "p2")

    viewer = _role_user("viewer1", ["view"])
    r = await client.patch(f"/api/history/{'a' * 32}", headers={"Cookie": viewer},
                           json={"reference": "1"})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "history.edit"}

    editor = _role_user("editor1", ["view", "history.edit"], printers=["p1"])
    r = await client.patch(f"/api/history/{'b' * 32}", headers={"Cookie": editor},
                           json={"reference": "1"})
    assert r.status_code == 404 and r.json() == {"error": "No such print"}
    r = await client.patch(f"/api/history/{'c' * 32}", headers={"Cookie": editor},
                           json={"reference": "1"})
    assert r.status_code == 404 and r.json() == {"error": "No such print"}

    r = await client.patch(f"/api/history/{'a' * 32}", headers={"Cookie": editor},
                           content=b"not json")
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}
    r = await client.patch(f"/api/history/{'a' * 32}", headers={"Cookie": editor},
                           json={"filename": "hacked"})
    assert r.status_code == 400 and r.json() == {"error": "Only 'reference' can be changed"}
    r = await client.patch(f"/api/history/{'a' * 32}", headers={"Cookie": editor},
                           content=b"[1]")
    assert r.status_code == 400 and r.json() == {"error": "Only 'reference' can be changed"}

    r = await client.patch(f"/api/history/{'a' * 32}", headers={"Cookie": editor},
                           json={"reference": " 042 "})
    assert r.status_code == 200 and r.json() == {"ok": True, "reference": "042"}
    api_models.ReferenceUpdateResponse.model_validate(r.json())
    assert persistence.get_history_entry("a" * 32)["reference"] == "042"

    r = await client.patch(f"/api/history/{'a' * 32}", headers={"Cookie": editor},
                           json={"reference": ""})
    assert r.status_code == 200 and r.json() == {"ok": True, "reference": ""}
    assert persistence.get_history_entry("a" * 32)["reference"] == ""

    monkeypatch.setattr(http_ui_reports, "MAX_BODY", 10)
    r = await client.patch(f"/api/history/{'a' * 32}", headers={"Cookie": editor},
                           content=b'{"reference": "123"}')
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}
    assert persistence.get_history_entry("a" * 32)["reference"] == ""


async def test_stats_and_csv_native_visibility_validation_and_headers(
        client, printers):
    assert (await client.get("/api/stats")).status_code == 401
    assert (await client.get("/api/history.csv")).status_code == 401
    _history("a" * 32, "mine.gcode", "p1", timestamp="2026-12-01T10:00:00")
    _history("b" * 32, "theirs.gcode", "p2", timestamp="2026-12-02T10:00:00")

    worker = _role_user("worker2", ["view"], printers=["p1"])
    r = await client.get("/api/stats?from=2026-01-01&to=2026-12-31",
                         headers={"Cookie": worker})
    assert r.status_code == 200
    body = r.json()
    assert body["prints"] == 1 and set(body["by_printer"]) == {"Printer p1"}
    api_models.HistoryStats.model_validate(body)

    r = await client.get("/api/stats?printer=p2", headers={"Cookie": worker})
    assert r.status_code == 200 and r.json()["prints"] == 0
    assert r.json()["by_printer"] == {}

    r = await client.get("/api/stats?from=banana", headers={"Cookie": worker})
    assert r.status_code == 400 and r.json() == {
        "error": "from must be a date or a date and time"}

    r = await client.get("/api/history.csv?from=2026-01-01&to=2026-12-31",
                         headers={"Cookie": worker})
    assert r.status_code == 200
    assert r.headers["content-type"] == "text/csv; charset=utf-8"
    assert r.headers["content-disposition"] == 'attachment; filename="spooler-history.csv"'
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["content-length"] == str(len(r.content))
    assert r.content.startswith(b"\xef\xbb\xbf")
    assert b"mine.gcode" in r.content and b"theirs.gcode" not in r.content

    r = await client.get("/api/history.csv?printer=p2", headers={"Cookie": worker})
    assert r.status_code == 200 and b"mine.gcode" not in r.content
    assert b"theirs.gcode" not in r.content

    r = await client.get("/api/history.csv?to=banana", headers={"Cookie": worker})
    assert r.status_code == 400 and r.json() == {
        "error": "to must be a date or a date and time"}

    features.set_enabled("statistics", False)
    for path in ("/api/stats", "/api/history.csv"):
        r = await client.get(path, headers={"Cookie": worker})
        assert r.status_code == 403 and r.json() == {
            "error": "feature_disabled", "feature": "statistics"}


async def test_history_export_native_visibility_headers_and_model(client, printers):
    assert (await client.get("/api/history/export")).status_code == 401
    _history("a" * 32, "mine.gcode", "p1")
    _history("b" * 32, "theirs.gcode", "p2")

    worker = _role_user("worker3", ["view"], printers=["p1"])
    features.set_enabled("statistics", False)       # export is not gated on statistics
    r = await client.get("/api/history/export", headers={"Cookie": worker})
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/json; charset=utf-8"
    assert r.headers["content-disposition"] == 'attachment; filename="history.json"'
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["content-length"] == str(len(r.content))
    exported = r.json()
    assert [e["filename"] for e in exported] == ["mine.gcode"]
    api_models.HistoryEntry.model_validate(exported[0])


# ── Spoolman lookup, metadata and import ─────────────────────────────────────

def _spoolman_db():
    return [
        {"id": "a1", "manufacturer": "Elegoo", "name": "PLA Black", "material": "PLA",
         "density": 1.24, "diameter": 1.75, "weight": 1000, "spool_weight": 180,
         "color_hex": "#111111", "extruder_temp": 210, "bed_temp": 60,
         "ean": ["1234567890123"]},
        {"id": "a2", "manufacturer": "eSun", "material": "PETG", "density": 1.27,
         "ean": ["9876543210987"]},
        {"id": "a3", "manufacturer": "Elegoo", "material": "PLA", "density": 1.20},
        {"manufacturer": "", "material": "", "density": None},
    ]


async def test_lookup_ean_and_filament_meta_native_gate_and_models(
        client, monkeypatch):
    assert (await client.get("/api/lookup-ean?ean=1")).status_code == 401
    assert (await client.get("/api/filament-meta")).status_code == 401
    monkeypatch.setattr(spoolman, "get_spoolman_db", lambda: _spoolman_db())
    worker = _role_user("viewer2", ["view"])

    r = await client.get("/api/lookup-ean?ean=1234567890123",
                         headers={"Cookie": worker})
    assert r.status_code == 200
    item = r.json()
    assert item["name"] == "PLA Black"
    api_models.SpoolmanDbFilament.model_validate(item)

    r = await client.get("/api/lookup-ean?ean=000", headers={"Cookie": worker})
    assert r.status_code == 404 and r.json() == {"error": "Not found"}
    r = await client.get("/api/lookup-ean", headers={"Cookie": worker})
    assert r.status_code == 400 and r.json() == {"error": "ean required"}
    r = await client.get("/api/lookup-ean?ean=%20%20", headers={"Cookie": worker})
    assert r.status_code == 400 and r.json() == {"error": "ean required"}

    r = await client.get("/api/filament-meta", headers={"Cookie": worker})
    assert r.status_code == 200
    meta = r.json()
    assert meta == {
        "brands": ["Elegoo", "eSun"],
        "materials": [{"name": "PETG", "density": 1.27},
                      {"name": "PLA", "density": 1.24}],
    }
    api_models.FilamentMeta.model_validate(meta)

    features.set_enabled("spoolman", False)
    for path in ("/api/lookup-ean?ean=1234567890123", "/api/filament-meta"):
        r = await client.get(path, headers={"Cookie": worker})
        assert r.status_code == 403 and r.json() == {
            "error": "feature_disabled", "feature": "spoolman"}


# ── ledger list and actions ──────────────────────────────────────────────────

async def test_ledger_list_native_gate_filter_and_model(client, printers):
    assert (await client.get("/api/spoolman-ledger")).status_code == 401
    features.set_enabled("spoolman", False)
    _admin()
    r = await client.get("/api/spoolman-ledger", headers={"Cookie": _cookie("boss")})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "spoolman"}
    features.set_enabled("spoolman", True)

    _history("h1", "h1.gcode", "p1")
    now = time.time()
    ledger.add("h1", "p1", 12, 41.3, 13629, now=now)
    ledger.add("h2", "p1", 13, 10.0, 3300, now=now)
    ledger.mark_sent("h2:13", now=now)
    ledger.add("h3", "p2", 14, 5.0, 1650, now=now, status="discarded", reason="discarded")
    ledger.add("h4", "p2", 15, 1.0, 330, now=now - 40 * 86400,
               status="discarded", reason="old")

    worker = _role_user("viewer3", ["view"])
    r = await client.get("/api/spoolman-ledger", headers={"Cookie": worker})
    assert r.status_code == 200
    body = r.json()
    api_models.LedgerList.model_validate(body)
    ids = [e["id"] for e in body["items"]]
    assert ids == ["h1:12", "h3:14"]
    first = body["items"][0]
    assert first["printer_name"] == "Printer p1" and first["filename"] == "h1.gcode"
    assert body["summary"]["unsent"] == 1


async def test_history_stats_and_catalogue_reads_need_view(client, printers):
    empty = _role_user("noview", [])
    for path in ("/api/history", "/api/history.csv", "/api/history/export", "/api/stats",
                 "/api/spoolman-ledger", "/api/lookup-ean?ean=1234567890123",
                 "/api/filament-meta"):
        r = await client.get(path, headers={"Cookie": empty})
        assert r.status_code == 403, path
        assert r.json() == {"error": "forbidden", "need": "view"}, path


async def test_ledger_list_hides_hidden_printers_and_needs_view(client, printers):
    now = time.time()
    _history("h1", "mine.gcode", "p1")
    _history("h2", "hidden.gcode", "p2")
    ledger.add("h1", "p1", 12, 41.3, 13629, now=now)
    ledger.add("h2", "p2", 7, 10.0, 3300, now=now)
    ledger.mark_failed("h2:7", "down", retry=False, now=now)
    worker = _role_user("worker", ["view"], printers=["p1"])
    empty = _role_user("noview", [])

    r = await client.get("/api/spoolman-ledger", headers={"Cookie": worker})
    assert r.status_code == 200
    body = r.json()
    assert [e["id"] for e in body["items"]] == ["h1:12"]
    assert body["items"][0]["filename"] == "mine.gcode"
    assert body["summary"] == {"unsent": 1, "attention": 0}

    r = await client.get("/api/spoolman-ledger", headers={"Cookie": empty})
    assert r.status_code == 403 and r.json() == {"error": "forbidden", "need": "view"}

    manager = _role_user("manager", ["view", "filament.manage"], printers=["p1"])
    r = await client.delete("/api/spoolman-ledger/h2:7", headers={"Cookie": manager})
    assert r.status_code == 404
    assert ledger.get("h2:7")["status"] == "failed"


async def test_ledger_actions_native_permissions_features_and_broadcast(
        client, printers, monkeypatch, running_loop):
    assert (await client.post("/api/spoolman-ledger/x/retry")).status_code == 401
    now = time.time()
    ledger.add("h1", "p1", 12, 41.3, 13629, now=now)
    ledger.mark_failed("h1:12", "down", retry=False, now=now)

    viewer = _role_user("viewer4", ["view"])
    r = await client.post("/api/spoolman-ledger/h1:12/retry", headers={"Cookie": viewer})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "filament.manage"}

    manager = _role_user("manager1", ["view", "filament.manage"])
    features.set_enabled("spoolman", False)
    r = await client.post("/api/spoolman-ledger/h1:12/retry", headers={"Cookie": manager})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "spoolman"}
    features.set_enabled("spoolman", True)

    sent = []

    async def fake_broadcast(msg):
        sent.append(msg)

    monkeypatch.setattr(state, "broadcast_to_browsers", fake_broadcast)
    http_common.set_ws_loop(running_loop)
    try:
        r = await client.post("/api/spoolman-ledger/h1:12/retry",
                              headers={"Cookie": manager})
        assert r.status_code == 200 and r.json() == {"ok": True}
        api_models.OkResponse.model_validate(r.json())
        assert ledger.get("h1:12")["status"] == "pending"
        assert ledger.get("h1:12")["next_try_at"] == 0
        for _ in range(50):
            if sent:
                break
            await asyncio.sleep(0.01)
        assert sent and sent[0]["type"] == "ledger_update"
        assert set(sent[0]) >= {"type", "unsent", "attention"}
    finally:
        http_common.set_ws_loop(None)

    r = await client.delete("/api/spoolman-ledger/h1:12", headers={"Cookie": manager})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert ledger.get("h1:12")["status"] == "discarded"
    r = await client.delete("/api/spoolman-ledger/nope", headers={"Cookie": manager})
    assert r.status_code == 404 and r.json() == {
        "error": "No such deduction waiting to be sent"}


# ── import-filaments ─────────────────────────────────────────────────────────

class _FakeResponse:
    def __init__(self, payload):
        self._data = json.dumps(payload).encode()

    def read(self, n=-1):
        data, self._data = self._data, b""
        return data if n is None or n < 0 else data[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


async def test_import_filaments_native_permissions_gates_and_flow(
        client, monkeypatch):
    assert (await client.post("/api/import-filaments", json={"brand": "Elegoo"})).status_code == 401
    viewer = _role_user("viewer5", ["view"])
    r = await client.post("/api/import-filaments", headers={"Cookie": viewer},
                          json={"brand": "Elegoo"})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "filament.manage"}

    manager = _role_user("manager2", ["view", "filament.manage"])
    features.set_enabled("spoolman", False)
    r = await client.post("/api/import-filaments", headers={"Cookie": manager},
                          json={"brand": "Elegoo"})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "spoolman"}
    features.set_enabled("spoolman", True)

    monkeypatch.setattr(spoolman, "get_spoolman_db", lambda: _spoolman_db())
    r = await client.post("/api/import-filaments", headers={"Cookie": manager},
                          content=b"not json")
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}
    r = await client.post("/api/import-filaments", headers={"Cookie": manager},
                          content=b"[1]")
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}
    r = await client.post("/api/import-filaments", headers={"Cookie": manager},
                          json={"brand": "  "})
    assert r.status_code == 400 and r.json() == {"error": "brand required"}
    r = await client.post("/api/import-filaments", headers={"Cookie": manager},
                          json={"brand": "Acme"})
    assert r.status_code == 404 and r.json() == {
        "error": "No filaments found for 'Acme'"}

    posted = []

    def fake_urlopen(req, timeout=5):
        url = req if isinstance(req, str) else req.full_url
        parsed = urllib.parse.urlparse(url)
        if parsed.path == "/api/v1/vendor" and (isinstance(req, str)):
            return _FakeResponse([{"id": 7, "name": "Elegoo"}])
        if parsed.path == "/api/v1/vendor":
            posted.append((req.get_method(), json.loads(req.data)))
            return _FakeResponse({"id": 9, "name": "NewBrand"})
        if parsed.path == "/api/v1/filament" and isinstance(req, str):
            return _FakeResponse([{"article_number": "a2"}, {"article_number": "a3"}])
        if parsed.path == "/api/v1/filament":
            posted.append((req.get_method(), json.loads(req.data)))
            return _FakeResponse({"id": 1})
        raise AssertionError(url)

    monkeypatch.setattr(http_ui_reports.outbound, "urlopen", fake_urlopen)
    r = await client.post("/api/import-filaments", headers={"Cookie": manager},
                          json={"brand": "Elegoo"})
    assert r.status_code == 200
    body = r.json()
    assert body == {"brand": "Elegoo", "created": 1, "skipped": 1, "total": 2}
    api_models.ImportFilamentsResponse.model_validate(body)
    assert posted == [("POST", {
        "vendor_id": 7, "material": "PLA", "density": 1.24, "diameter": 1.75,
        "weight": 1000, "name": "PLA Black", "spool_weight": 180,
        "color_hex": "111111", "settings_extruder_temp": 210,
        "settings_bed_temp": 60, "article_number": "a1"})]

    posted.clear()

    def fake_db_new():
        return [{"id": "n1", "manufacturer": "NewBrand", "material": "PETG",
                 "density": 1.27}]

    def fake_urlopen_new(req, timeout=5):
        url = req if isinstance(req, str) else req.full_url
        parsed = urllib.parse.urlparse(url)
        if parsed.path == "/api/v1/vendor" and isinstance(req, str):
            return _FakeResponse([])
        if parsed.path == "/api/v1/vendor":
            posted.append((req.get_method(), json.loads(req.data)))
            return _FakeResponse({"id": 9, "name": "NewBrand"})
        if parsed.path == "/api/v1/filament" and isinstance(req, str):
            return _FakeResponse([])
        if parsed.path == "/api/v1/filament":
            posted.append((req.get_method(), json.loads(req.data)))
            return _FakeResponse({"id": 2})
        raise AssertionError(url)

    monkeypatch.setattr(spoolman, "get_spoolman_db", fake_db_new)
    monkeypatch.setattr(http_ui_reports.outbound, "urlopen", fake_urlopen_new)
    r = await client.post("/api/import-filaments", headers={"Cookie": manager},
                          json={"brand": "NewBrand"})
    assert r.status_code == 200 and r.json() == {
        "brand": "NewBrand", "created": 1, "skipped": 0, "total": 1}
    assert posted == [
        ("POST", {"name": "NewBrand"}),
        ("POST", {"vendor_id": 9, "material": "PETG", "density": 1.27,
                  "diameter": 1.75, "weight": 1000, "article_number": "n1"}),
    ]

    def vendor_down(req, timeout=5):
        raise RuntimeError("boom")

    monkeypatch.setattr(http_ui_reports.outbound, "urlopen", vendor_down)
    r = await client.post("/api/import-filaments", headers={"Cookie": manager},
                          json={"brand": "NewBrand"})
    assert r.status_code == 500 and r.json() == {"error": "Vendor error: boom"}


# ── body limits and CORS ─────────────────────────────────────────────────────

async def test_group3_body_limits_return_413(client, printers, monkeypatch):
    manager = _role_user("manager3", ["view", "history.edit", "filament.manage"])
    _history("a" * 32, "mine.gcode", "p1")
    ledger.add("h1", "p1", 12, 41.3, 13629, now=time.time())
    monkeypatch.setattr(http_ui_reports, "MAX_BODY", 10)
    checks = [
        ("PATCH", f"/api/history/{'a' * 32}"),
        ("POST", "/api/spoolman-ledger/h1:12/retry"),
        ("DELETE", "/api/spoolman-ledger/h1:12"),
        ("POST", "/api/import-filaments"),
    ]
    for method, path in checks:
        r = await client.request(method, path, headers={"Cookie": manager},
                                 content=b'{"reference": "too big"}')
        assert r.status_code == 413, (method, path, r.text)
        assert r.json() == {"error": "Request body too large"}
    assert ledger.get("h1:12")["status"] == "pending"


async def test_options_keeps_cors_on_group3_routes(client):
    for path in ("/api/history", "/api/stats", "/api/spoolman-ledger",
                 "/api/import-filaments"):
        r = await client.options(path)
        assert r.status_code == 200, path
        assert r.headers["access-control-allow-origin"] == "*"
        assert "PATCH" in r.headers["access-control-allow-methods"]
