"""ASGI tests for the typed external, OctoPrint and Moonraker routers
(#184 slice 3). They exercise the native FastAPI routes in-process."""

import asyncio
import json

import httpx
import pytest

import api_models
import api_tokens
import features
import persistence
import state
import transport


class _Printer:
    id = "p1"
    name = "Bench"
    printer_type = "cc1"
    connected = True

    def to_dict(self):
        return {"id": self.id, "name": self.name, "state": "idle", "capabilities": ["upload"],
                "tray_spools": []}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    api_tokens.reset_failures()
    monkeypatch.setattr(state, "printers", {"p1": _Printer()})
    features.set_enabled("external_api", True)
    for key in ("file_upload", "job_queue", "slicer_upload"):
        features.set_enabled(key, True)
    yield
    api_tokens.reset_failures()


def _request(method, path, *, key=None, headers=None, content=b"", client="10.0.0.9"):
    hdrs = dict(headers or {})
    if key:
        hdrs.setdefault("Authorization", f"Bearer {key}")
    async def go():
        app = transport.create_app()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=(client, 1234)),
                base_url="http://test") as c:
            return await c.request(method, path, headers=hdrs, content=content)
    return asyncio.run(go())


def _key(scope="read", printers="*"):
    return api_tokens.create("test", scope, printers=printers)[0]


def test_external_and_slicer_routes_do_not_use_the_compatibility_dispatcher(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("route was delegated to the old handler")
    monkeypatch.setattr(transport, "_delegate", forbidden)

    key = _key()
    r = _request("GET", "/api/external/v1", key=key)
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "*"

    r = _request("GET", "/octoprint/api/version", headers={"X-Api-Key": _key("upload")})
    assert r.status_code == 200 and r.json()["text"].startswith("OctoPrint")

    r = _request("GET", "/server/info", headers={"X-Api-Key": _key("upload", ["p1"])})
    assert r.status_code == 200 and r.json()["result"]["klippy_state"] == "ready"


def test_external_errors_keep_spooler_shape_headers_and_cors():
    r = _request("GET", "/api/external/v1/history")
    assert r.status_code == 401
    assert r.json() == {"error": "Missing or invalid API key (send 'Authorization: Bearer <key>')"}
    assert r.headers["www-authenticate"].lower().startswith("bearer")
    assert r.headers["access-control-allow-origin"] == "*"

    key = _key()
    r = _request("GET", "/api/external/v1/history?limit=x", key=key)
    assert r.status_code == 400
    assert r.json() == {"error": "limit and offset must be numbers"}
    assert r.headers["access-control-allow-origin"] == "*"

    r = _request("PATCH", "/api/external/v1/history/" + "a" * 32, key=_key("write"),
                 headers={"Content-Length": str(17 * 1024)}, content=b"x")
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}
    assert r.headers["access-control-allow-origin"] == "*"


def test_external_models_match_the_live_payloads():
    entry_id = "a" * 32
    persistence.append_history({
        "id": entry_id, "timestamp": "2026-10-06T21:00:00", "printer_id": "p1",
        "printer_name": "Bench", "filename": "box.gcode", "filament_mm": 1000,
        "filament_g": 3.0, "print_time_s": 600, "end_state": "complete", "reference": "1"})
    key = _key()
    r = _request("GET", "/api/external/v1/history", key=key)
    assert r.status_code == 200
    api_models.ExternalHistoryList.model_validate(r.json())
    r = _request("GET", f"/api/external/v1/history/{entry_id}", key=key)
    assert r.status_code == 200
    api_models.ExternalHistoryItem.model_validate(r.json())
    r = _request("GET", "/api/external/v1/stats", key=key)
    assert r.status_code == 200
    api_models.ExternalStats.model_validate(r.json())
    r = _request("GET", "/api/external/v1/printers", key=key)
    assert r.status_code == 200
    api_models.ExternalPrinters.model_validate(r.json())
    r = _request("GET", "/api/external/v1", key=key)
    assert r.status_code == 200
    api_models.ExternalIndex.model_validate(r.json())


def test_external_request_file_limit_is_a_413_without_reading_the_whole_body():
    features.set_enabled("print_requests", True)
    key = _key("requests")
    created = _request("POST", "/api/external/v1/requests", key=key, headers={
        "Content-Type": "application/json"},
        content=json.dumps({"title": "Hook", "name": "Kari"}).encode())
    assert created.status_code == 200
    token = created.json()["token"]
    r = _request("POST", f"/api/external/v1/requests/{token}/files?name=hook.png", key=key,
                 headers={"Content-Length": str(101 * 1024 * 1024)}, content=b"tiny")
    assert r.status_code == 413 and "too large" in r.json()["error"].lower()


def test_octoprint_and_moonraker_keep_feature_and_key_errors_without_cors():
    features.set_enabled("slicer_upload", False)
    r = _request("GET", "/octoprint/api/version")
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "slicer_upload"}
    assert "access-control-allow-origin" not in r.headers

    features.set_enabled("slicer_upload", True)
    r = _request("GET", "/server/info", headers={"X-Api-Key": "spl_wrong"})
    assert r.status_code == 401 and "error" in r.json()
    r = _request("GET", "/server/info", headers={"X-Api-Key": _key("upload")})
    assert r.status_code == 400 and "one printer" in r.json()["error"]
    r = _request("POST", "/printer/print/start", headers={
        "X-Api-Key": _key("upload", ["p1"]), "Content-Type": "application/json"},
        content=b'{"filename": "a.gcode"}')
    assert r.status_code == 403
    r = _request("POST", "/printer/print/start", headers={
        "X-Api-Key": _key("print.start", ["p1"]), "Content-Length": str(70_000)},
        content=b"x")
    assert r.status_code == 413 and r.json() == {"error": "Request body too large"}
