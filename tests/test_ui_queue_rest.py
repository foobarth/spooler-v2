"""ASGI tests for the UI queue, planned starts and print requests group (#184 slice 4).

These routes are native FastAPI handlers: the compatibility dispatcher must
not see them. They keep the session/permission/feature/visibility gates, the
Spooler error shape, streaming uploads/downloads, body limits and the JSON
models.
"""

import asyncio
import threading
import time

import httpx
import pytest

import api_models
import auth
import features
from httpd import common as http_common
from httpd import ui_queue as http_ui_queue
import job_queue
import planned
import print_requests
import state
from httpd import transport
import uploads
import users


class _Printer:
    def __init__(self, pid="p1", ptype="cc1", state_="idle", connected=True):
        self.id = pid
        self.name = f"Printer {pid}"
        self.printer_type = ptype
        self.connected = connected
        self._state = state_
        self.ip = "192.0.2.10" if pid == "p1" else "192.0.2.11"
        self.access_code = ""
        self.mainboard_id = f"SN-{pid}"
        self.camera_url = ""
        self.attrs = {}
        self.status = {}
        self.capabilities = frozenset()
        self.supports_upload = True
        self.upload_unsupported_reason = ""

    def to_dict(self):
        return {
            "id": self.id, "name": self.name, "printer_type": self.printer_type,
            "connected": self.connected, "state": self._state,
        }

    def _tray_spool(self):
        return None

    def print_context(self):
        return {"print_id": None, "job_id": None}

    def set_pending_print(self, owner=None, job_id=None, labels=None, started_by=None,
                          leveling=None, via=None):
        self.pending_owner = owner

    def clear_pending_print(self):
        self.pending_owner = None

    def set_print_labels(self, job_id, labels):
        return True


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    auth._sessions.clear()
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    users.ensure_initialised()
    features.set_enabled("file_upload", True)
    features.set_enabled("job_queue", True)
    features.set_enabled("print_requests", True)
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
def running_loop():
    lp = asyncio.new_event_loop()
    t = threading.Thread(target=lp.run_forever, daemon=True)
    t.start()
    yield lp
    lp.call_soon_threadsafe(lp.stop)
    t.join(2)


@pytest.fixture
def printers(monkeypatch):
    p1, p2 = _Printer("p1"), _Printer("p2")
    monkeypatch.setattr(state, "printers", {"p1": p1, "p2": p2})
    return p1, p2


def _session(username: str) -> str:
    return auth._create_session(username)


def _cookie(username: str) -> str:
    return f"{auth.SESSION_COOKIE}={_session(username)}"


def _admin(username="boss") -> str:
    users.create_user(username, "secret1", "admin")
    return _cookie(username)


def _role_user(username: str, permissions: list[str], printers="*") -> str:
    users.create_role(f"role-{username}", permissions, printers=printers)
    users.create_user(username, "secret1", f"role-{username}")
    return _cookie(username)


def _gcode(tmp_path, name="a.gcode") -> bytes:
    path = tmp_path / name
    path.write_bytes(b"; generated\nG28\n" + b"x" * 100)
    return path.read_bytes()


def _job(tmp_path, *, name="a.gcode", owner=None, printer_id=None):
    path = tmp_path / name
    path.write_bytes(b"; generated\nG28\n" + b"x" * 100)
    return job_queue.add_job(path, name, {"owner": owner, "printer_id": printer_id})


def _no_upload_leftovers():
    assert not uploads.UPLOAD_DIR.exists() or not list(uploads.UPLOAD_DIR.iterdir())


# ── queue list and thumbnails ────────────────────────────────────────────────

async def test_queue_list_native_auth_feature_warnings_and_model(
        client, tmp_path, monkeypatch, printers):
    assert (await client.get("/api/queue")).status_code == 401
    viewer = _role_user("viewer1", ["view"])
    r = await client.get("/api/queue", headers={"Cookie": viewer})
    assert r.status_code == 200
    body = r.json()
    assert body["jobs"] == []
    assert set(body["quiet_hours"]) == {"enabled", "queue", "start", "end", "timezone", "open"}
    api_models.QueueList.model_validate(body)

    job = _job(tmp_path, name="listed.gcode")
    monkeypatch.setattr(job_queue, "filament_warnings",
                        lambda jobs: {job["id"]: "Printer p1 has PLA loaded, the job needs PETG."})
    r = await client.get("/api/queue", headers={"Cookie": viewer})
    assert r.status_code == 200
    body = r.json()
    assert body["jobs"][0]["id"] == job["id"]
    assert body["jobs"][0]["filament_warning"].startswith("Printer p1")
    api_models.QueueList.model_validate(body)
    api_models.QueueJob.model_validate(body["jobs"][0])

    monkeypatch.setattr(job_queue, "filament_warnings",
                        lambda jobs: (_ for _ in ()).throw(RuntimeError("spoolman down")))
    r = await client.get("/api/queue", headers={"Cookie": viewer})
    assert r.status_code == 200 and "filament_warning" not in r.json()["jobs"][0]

    features.set_enabled("job_queue", False)
    r = await client.get("/api/queue", headers={"Cookie": viewer})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "job_queue"}


async def test_queue_list_and_thumbnail_hide_hidden_printers(
        client, tmp_path, printers):
    p1, p2 = printers
    p1.connected, p1._state = False, "offline"
    p2.connected, p2._state = False, "offline"
    admin = _admin()
    restricted = _role_user("queue-p1", ["view"], printers=["p1"])
    visible_job = _job(tmp_path, name="visible.gcode", printer_id="p1")
    hidden_job = _job(tmp_path, name="hidden.gcode", printer_id="p2")
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
    job_queue.QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    (job_queue.QUEUE_DIR / f"{visible_job['id']}.thumb.png").write_bytes(png)
    (job_queue.QUEUE_DIR / f"{hidden_job['id']}.thumb.png").write_bytes(png)

    empty = _role_user("noview", [])
    for path in ("/api/queue", f"/api/queue/{visible_job['id']}/thumbnail"):
        r = await client.get(path, headers={"Cookie": empty})
        assert r.status_code == 403 and r.json() == {"error": "forbidden", "need": "view"}
    r = await client.get("/api/queue", headers={"Cookie": restricted})
    assert r.status_code == 200
    assert [j["id"] for j in r.json()["jobs"]] == [visible_job["id"]]
    r = await client.get("/api/queue", headers={"Cookie": admin})
    assert {j["id"] for j in r.json()["jobs"]} == {visible_job["id"], hidden_job["id"]}

    r = await client.get(f"/api/queue/{visible_job['id']}/thumbnail",
                         headers={"Cookie": restricted})
    assert r.status_code == 200 and r.content == png
    r = await client.get(f"/api/queue/{hidden_job['id']}/thumbnail",
                         headers={"Cookie": restricted})
    assert r.status_code == 404

    # A job that fits either printer must not be told a hidden printer is ready.
    waiting = _job(tmp_path, name="waiting.gcode")
    p2.connected, p2._state = True, "idle"
    assert job_queue.assign_ready_jobs() is True     # hidden_job becomes ready on p2
    r = await client.get("/api/queue", headers={"Cookie": restricted})
    job = next(j for j in r.json()["jobs"] if j["id"] == waiting["id"])
    assert job["ready_on"] is None
    r = await client.get("/api/queue", headers={"Cookie": admin})
    job = next(j for j in r.json()["jobs"] if j["id"] == waiting["id"])
    assert job["ready_on"] == "p2"


async def test_restricted_owner_job_is_not_assigned_to_a_hidden_printer(
        client, tmp_path, printers):
    p1, p2 = printers
    p1.connected, p1._state = False, "offline"
    p2.connected, p2._state = True, "idle"
    restricted = _role_user("queue-p1", ["view", "print.queue"], printers=["p1"])
    content = _gcode(tmp_path)
    r = await client.post("/api/queue/upload?name=own.gcode",
                          headers={"Cookie": restricted}, content=content)
    assert r.status_code == 200
    job = r.json()["job"]
    assert job["assigned_printer_id"] is None and job["status"] == "queued"

    r = await client.get("/api/queue", headers={"Cookie": restricted})
    assert [j["id"] for j in r.json()["jobs"]] == [job["id"]]
    admin = _admin()
    r = await client.get("/api/queue", headers={"Cookie": admin})
    seen = next(j for j in r.json()["jobs"] if j["id"] == job["id"])
    assert seen["status"] == "queued" and seen["assigned_printer_id"] is None
    assert seen["ready_on"] is None


async def test_queue_thumbnail_native_headers_and_paths(
        client, tmp_path, printers):
    job = _job(tmp_path, name="thumb.gcode")
    job_id = job["id"]
    job_queue.QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
    (job_queue.QUEUE_DIR / f"{job_id}.thumb.png").write_bytes(png)
    admin = _admin()

    assert (await client.get(f"/api/queue/{job_id}/thumbnail")).status_code == 401
    r = await client.get(f"/api/queue/{job_id}/thumbnail", headers={"Cookie": admin})
    assert r.status_code == 200 and r.content == png
    assert r.headers["content-type"] == "image/png"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "private, max-age=3600"
    assert r.headers["content-length"] == str(len(png))

    r = await client.get(f"/api/queue/{'b' * 32}/thumbnail", headers={"Cookie": admin})
    assert r.status_code == 404 and r.json() == {"error": "No picture"}
    r = await client.get("/api/queue/..%2F..%2Fetc/thumbnail", headers={"Cookie": admin})
    assert r.status_code == 404 and r.json() == {"error": "No picture"}

    features.set_enabled("job_queue", False)
    r = await client.get(f"/api/queue/{job_id}/thumbnail", headers={"Cookie": admin})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "job_queue"}


# ── queue upload ─────────────────────────────────────────────────────────────

async def test_queue_upload_streams_to_the_queue_and_validates(
        client, tmp_path, monkeypatch, printers):
    admin = _admin()
    content = _gcode(tmp_path)
    r = await client.post(
        "/api/queue/upload?name=part.gcode&printer_id=p1&quantity=2&note=hi",
        headers={"Cookie": admin}, content=content)
    assert r.status_code == 200
    body = r.json()
    job = body["job"]
    assert body["ok"] is True and job["filename"] == "part.gcode"
    assert job["quantity"] == 2 and job["owner"] == "boss" and job["note"] == "hi"
    api_models.QueueJobResponse.model_validate(body)
    assert (job_queue.QUEUE_DIR / f"{job['id']}.gcode").read_bytes() == content
    _no_upload_leftovers()

    viewer = _role_user("viewer2", ["view"])
    before = len(job_queue.list_jobs())
    r = await client.post("/api/queue/upload?name=x.gcode", headers={"Cookie": viewer},
                          content=content)
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "print.queue"}
    assert len(job_queue.list_jobs()) == before

    restricted = _role_user("queue-p1", ["view", "print.queue"], printers=["p1"])
    r = await client.post("/api/queue/upload?name=x.gcode&printer_id=p2",
                          headers={"Cookie": restricted}, content=content)
    assert r.status_code == 404 and r.json() == {"error": "Printer not found"}
    _no_upload_leftovers()
    assert len(job_queue.list_jobs()) == before

    r = await client.post("/api/queue/upload?name=x.exe", headers={"Cookie": admin},
                          content=content)
    assert r.status_code == 400 and "Unsupported file type" in r.json()["error"]
    r = await client.post("/api/queue/upload?name=empty.gcode", headers={"Cookie": admin},
                          content=b"")
    assert r.status_code == 400 and r.json() == {"error": "Empty upload."}

    with monkeypatch.context() as m:
        m.setattr(uploads, "max_upload_bytes", lambda: 5)
        r = await client.post("/api/queue/upload?name=big.gcode", headers={"Cookie": admin},
                              content=b"G28\nG28\n")
    assert r.status_code == 413 and "too large" in r.json()["error"]

    monkeypatch.setattr(job_queue, "add_job",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    r = await client.post("/api/queue/upload?name=x.gcode", headers={"Cookie": admin},
                          content=content)
    assert r.status_code == 500 and r.json() == {
        "error": "Could not add to the queue: boom"}
    _no_upload_leftovers()

    features.set_enabled("job_queue", False)
    r = await client.post("/api/queue/upload?name=x.gcode", headers={"Cookie": admin},
                          content=content)
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "job_queue"}


async def test_queue_from_printer_and_again_and_delete(
        client, tmp_path, monkeypatch, printers):
    admin = _admin()
    r = await client.post("/api/queue/from-printer", headers={"Cookie": admin},
                          json={"printer_id": "p1", "filename": "onprinter.gcode"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["job"]["source"] == "printer_file"
    assert body["job"]["printer_id"] == "p1"
    api_models.QueueJobResponse.model_validate(body)

    r = await client.post("/api/queue/from-printer", headers={"Cookie": admin},
                          json={"printer_id": "p1"})
    assert r.status_code == 400 and r.json() == {
        "error": "printer_id and filename are required"}
    r = await client.post("/api/queue/from-printer", headers={"Cookie": admin},
                          content=b"{bad")
    assert r.status_code == 500 and r.json()["error"].startswith("Could not add to the queue:")

    restricted = _role_user("queue-p1", ["view", "print.queue"], printers=["p1"])
    r = await client.post("/api/queue/from-printer", headers={"Cookie": restricted},
                          json={"printer_id": "p2", "filename": "x.gcode"})
    assert r.status_code == 404 and r.json() == {"error": "Printer not found"}
    viewer = _role_user("viewer3", ["view"])
    r = await client.post("/api/queue/from-printer", headers={"Cookie": viewer},
                          json={"printer_id": "p1", "filename": "x.gcode"})
    assert r.status_code == 403 and r.json() == {"error": "forbidden", "need": "print.queue"}

    job = _job(tmp_path, name="again.gcode", printer_id="p1")
    job_queue.update_job(job["id"], {"status": "cancelled"})
    r = await client.post(f"/api/queue/{job['id']}/again", headers={"Cookie": admin})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["job"]["id"] != job["id"]
    assert body["job"]["filename"] == "again.gcode"
    api_models.QueueJobResponse.model_validate(body)

    r = await client.post("/api/queue/nope/again", headers={"Cookie": admin})
    assert r.status_code == 404 and r.json() == {"error": "Job not found"}
    hidden = _job(tmp_path, name="hidden.gcode", printer_id="p2")
    job_queue.update_job(hidden["id"], {"status": "cancelled"})
    r = await client.post(f"/api/queue/{hidden['id']}/again", headers={"Cookie": restricted})
    assert r.status_code == 404 and r.json() == {"error": "Printer not found"}
    r = await client.post(f"/api/queue/{job['id']}/again", headers={"Cookie": viewer})
    assert r.status_code == 403 and r.json() == {"error": "forbidden", "need": "print.queue"}

    r = await client.delete(f"/api/queue/{job['id']}", headers={"Cookie": admin})
    assert r.status_code == 200 and r.json() == {"ok": True}
    api_models.OkResponse.model_validate(r.json())
    assert job_queue.get_job(job["id"]) is None
    r = await client.delete("/api/queue/nope", headers={"Cookie": admin})
    assert r.status_code == 404 and r.json() == {"error": "Job not found"}


async def test_queue_update_permissions_and_delete_ownership(
        client, tmp_path, printers):
    admin = _admin()
    job = _job(tmp_path, name="update.gcode", owner="op")
    users.create_user("op", "secret1", "operator")
    op = _cookie("op")
    users.create_user("other", "secret1", "operator")
    other = _cookie("other")
    viewer = _role_user("viewer4", ["view"])

    r = await client.patch(f"/api/queue/{job['id']}", headers={"Cookie": op},
                           json={"note": "mine", "project": "Proj"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["job"]["note"] == "mine"
    assert body["job"]["project"] == "Proj"
    api_models.QueueJobResponse.model_validate(body)

    r = await client.patch(f"/api/queue/{job['id']}", headers={"Cookie": op},
                           json={"move": "up"})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "queue.manage"}
    r = await client.patch(f"/api/queue/{job['id']}", headers={"Cookie": viewer},
                           json={"note": "x"})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "queue.manage"}
    r = await client.patch("/api/queue/nope", headers={"Cookie": admin}, json={"note": "x"})
    assert r.status_code == 404 and r.json() == {"error": "Job not found"}
    r = await client.patch(f"/api/queue/{job['id']}", headers={"Cookie": admin},
                           content=b"[1]")
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}

    r = await client.delete(f"/api/queue/{job['id']}", headers={"Cookie": other})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "job.cancel_any"}
    r = await client.delete(f"/api/queue/{job['id']}", headers={"Cookie": op})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert job_queue.get_job(job["id"]) is None

    features.set_enabled("job_queue", False)
    r = await client.patch(f"/api/queue/{job['id']}", headers={"Cookie": admin},
                           json={"note": "x"})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "job_queue"}


# ── queue confirm ────────────────────────────────────────────────────────────

async def test_queue_confirm_native_gates_and_ws_loop(
        client, tmp_path, monkeypatch, printers, running_loop):
    assert (await client.post("/api/queue/p1/confirm", json={})).status_code == 401
    viewer = _role_user("viewer5", ["view"])
    r = await client.post("/api/queue/p1/confirm", headers={"Cookie": viewer}, json={})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "print.start"}

    admin = _admin()
    features.set_enabled("job_queue", False)
    r = await client.post("/api/queue/p1/confirm", headers={"Cookie": admin}, json={})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "job_queue"}
    features.set_enabled("job_queue", True)

    restricted = _role_user("print-p1", ["view", "print.start"], printers=["p1"])
    r = await client.post("/api/queue/p2/confirm", headers={"Cookie": restricted}, json={})
    assert r.status_code == 404 and r.json() == {"error": "Printer not found"}

    monkeypatch.setattr(http_common, "ws_loop", lambda: None)
    r = await client.post("/api/queue/p1/confirm", headers={"Cookie": admin}, json={})
    assert r.status_code == 503 and r.json() == {"error": "Server not ready"}

    seen = {}

    async def confirm(printer_id, print_opts=None, job_id=None, **kwargs):
        seen.update(printer_id=printer_id, print_opts=print_opts, job_id=job_id, **kwargs)
        return {"id": "j1", "status": "printing"}

    monkeypatch.setattr(job_queue, "confirm_plate_cleared", confirm)
    monkeypatch.setattr(http_common, "ws_loop", lambda: running_loop)
    r = await client.post("/api/queue/p1/confirm", headers={"Cookie": admin},
                          json={"print_opts": {"leveling": True}, "job_id": "j1",
                                "override_quiet_hours": True})
    assert r.status_code == 200
    body = r.json()
    assert body == {"ok": True, "job": {"id": "j1", "status": "printing"}}
    api_models.QueueJobResponse.model_validate(body)
    assert seen["printer_id"] == "p1" and seen["job_id"] == "j1"
    assert seen["print_opts"] == {"leveling": True, "timelapse": False,
                                  "smooth_plate": False}
    assert seen["started_by"] == "boss" and seen["override_quiet_hours"] is True
    assert "print.start" in seen["permissions"]

    r = await client.post("/api/queue/p1/confirm", headers={"Cookie": admin},
                          json={"override_quiet_hours": "yes"})
    assert r.status_code == 400 and r.json() == {
        "error": "override_quiet_hours must be true or false"}

    async def blocked(*args, **kwargs):
        raise job_queue.QueueError("Plate not clear")

    monkeypatch.setattr(job_queue, "confirm_plate_cleared", blocked)
    r = await client.post("/api/queue/p1/confirm", headers={"Cookie": admin}, json={})
    assert r.status_code == 400 and r.json() == {"error": "Plate not clear"}


# ── planned starts ───────────────────────────────────────────────────────────

async def test_planned_starts_native_gates_model_and_cancel(client, printers):
    assert (await client.post("/api/planned/p1", json={})).status_code == 401
    admin = _admin()
    viewer = _role_user("viewer6", ["view"])
    r = await client.post("/api/planned/p1", headers={"Cookie": viewer},
                          json={"filename": "a.gcode", "start_at": time.time() + 3600})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "print.start"}

    start_at = time.time() + 3600
    r = await client.post("/api/planned/p1", headers={"Cookie": admin},
                          json={"filename": "a.gcode", "print_opts": {"leveling": True},
                                "start_at": start_at, "finish_at": start_at + 3000})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["planned"]["filename"] == "a.gcode"
    api_models.PlannedResponse.model_validate(body)
    plan = planned.get("p1")
    assert plan is not None and plan.by == "boss" and plan.print_opts["leveling"] is True

    r = await client.delete("/api/planned/p1", headers={"Cookie": viewer})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "print.start"}
    r = await client.delete("/api/planned/p1", headers={"Cookie": admin})
    assert r.status_code == 200 and r.json() == {"ok": True}
    api_models.OkResponse.model_validate(r.json())
    assert planned.get("p1") is None

    restricted = _role_user("print-p1", ["view", "print.start"], printers=["p1"])
    r = await client.post("/api/planned/p2", headers={"Cookie": restricted},
                          json={"filename": "a.gcode", "start_at": time.time() + 3600})
    assert r.status_code == 404 and r.json() == {"error": "Printer not found"}

    r = await client.post("/api/planned/p1", headers={"Cookie": admin},
                          json={"filename": "../a.gcode", "start_at": time.time() + 3600})
    assert r.status_code == 400 and r.json() == {"error": "Bad filename"}
    r = await client.post("/api/planned/p1", headers={"Cookie": admin},
                          json={"filename": "a.gcode", "start_at": time.time() - 60})
    assert r.status_code == 400 and "passed" in r.json()["error"]
    r = await client.post("/api/planned/p1", headers={"Cookie": admin}, content=b"not json")
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}
    r = await client.post("/api/planned/p1", headers={"Cookie": admin},
                          content=b'{"filename": "a.gcode", "start_at": NaN}')
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}

    # Planned starts are not gated on the job_queue feature.
    features.set_enabled("job_queue", False)
    r = await client.post("/api/planned/p1", headers={"Cookie": admin},
                          json={"filename": "a.gcode", "start_at": time.time() + 3600})
    assert r.status_code == 200 and planned.get("p1") is not None


# ── print requests ───────────────────────────────────────────────────────────

async def test_requests_board_native_auth_feature_and_models(client):
    assert (await client.get("/api/requests")).status_code == 401
    admin = _admin()
    users.create_user("kid", "secret1", "family")
    kid = _cookie("kid")
    viewer = _role_user("viewer7", ["view"])

    r = await client.post("/api/requests", headers={"Cookie": kid},
                          json={"title": "Box", "link": "https://example.com/a", "quantity": 2})
    assert r.status_code == 200
    created = r.json()
    assert created["ok"] is True and created["request"]["title"] == "Box"
    assert created["request"]["owner"] == "kid"
    api_models.PrintRequestResponse.model_validate(created)
    api_models.PrintRequest.model_validate(created["request"])

    r = await client.get("/api/requests", headers={"Cookie": kid})
    assert r.status_code == 200
    body = r.json()
    assert body["manage"] is False and [x["title"] for x in body["requests"]] == ["Box"]
    api_models.PrintRequestList.model_validate(body)

    r = await client.get("/api/requests", headers={"Cookie": admin})
    assert r.status_code == 200 and r.json()["manage"] is True
    api_models.PrintRequestList.model_validate(r.json())

    r = await client.get("/api/requests", headers={"Cookie": viewer})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "print.request"}

    features.set_enabled("print_requests", False)
    r = await client.get("/api/requests", headers={"Cookie": admin})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "print_requests"}
    r = await client.post("/api/requests", headers={"Cookie": viewer}, json={"title": "x"})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "print_requests"}
    features.set_enabled("print_requests", True)

    r = await client.post("/api/requests", headers={"Cookie": viewer}, json={"title": "x"})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "print.request"}
    r = await client.post("/api/requests", headers={"Cookie": kid}, content=b"not json")
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}
    r = await client.post("/api/requests", headers={"Cookie": kid}, content=b"[1]")
    assert r.status_code == 400 and r.json() == {"error": "Bad request"}
    r = await client.post("/api/requests", headers={"Cookie": kid}, json={"title": ""})
    assert r.status_code == 400 and "title" in r.json()["error"].lower()


async def test_requests_update_delete_and_permissions(client, tmp_path):
    admin = _admin()
    users.create_user("kid", "secret1", "family")
    kid = _cookie("kid")
    users.create_user("cousin", "secret1", "family")
    cousin = _cookie("cousin")

    rid = (await client.post("/api/requests", headers={"Cookie": kid},
                             json={"title": "Box"})).json()["request"]["id"]
    r = await client.patch(f"/api/requests/{rid}", headers={"Cookie": kid},
                           json={"note": "blue after all"})
    assert r.status_code == 200 and r.json()["request"]["note"] == "blue after all"
    api_models.PrintRequestResponse.model_validate(r.json())

    r = await client.patch(f"/api/requests/{rid}", headers={"Cookie": kid},
                           json={"action": "approve"})
    assert r.status_code == 403 and r.json() == {
        "error": "forbidden", "need": "requests.manage"}
    r = await client.patch(f"/api/requests/{rid}", headers={"Cookie": cousin},
                           json={"note": "mine now"})
    assert r.status_code == 404 and r.json() == {"error": "Request not found"}

    r = await client.patch(f"/api/requests/{rid}", headers={"Cookie": admin},
                           json={"action": "approve", "reply": "Tomorrow"})
    assert r.status_code == 200
    body = r.json()
    assert body["request"]["stage"] == "approved" and body["request"]["reply"] == "Tomorrow"
    api_models.PrintRequestResponse.model_validate(body)

    r = await client.delete(f"/api/requests/{rid}", headers={"Cookie": kid})
    assert r.status_code == 400 and r.json() == {
        "error": "This request is already being handled, so it can't be withdrawn."}
    r = await client.delete(f"/api/requests/{rid}", headers={"Cookie": cousin})
    assert r.status_code == 404 and r.json() == {"error": "Request not found"}
    r = await client.delete(f"/api/requests/{rid}", headers={"Cookie": admin})
    assert r.status_code == 200 and r.json() == {"ok": True}
    api_models.OkResponse.model_validate(r.json())
    assert print_requests.get_request(rid) is None


async def test_request_files_stream_upload_download_and_gates(
        client, tmp_path, monkeypatch):
    admin = _admin()
    users.create_user("kid", "secret1", "family")
    kid = _cookie("kid")
    users.create_user("cousin", "secret1", "family")
    cousin = _cookie("cousin")
    rid = (await client.post("/api/requests", headers={"Cookie": kid},
                             json={"title": "Box"})).json()["request"]["id"]

    r = await client.post(f"/api/requests/{rid}/files?name=box.stl", headers={"Cookie": kid},
                          content=b"solid box")
    assert r.status_code == 200
    body = r.json()
    assert body["request"]["files"] == [{"name": "box.stl", "size": 9}]
    api_models.PrintRequestResponse.model_validate(body)
    saved = tmp_path / "requests" / rid / "box.stl"
    assert saved.read_bytes() == b"solid box"
    _no_upload_leftovers()

    r = await client.post(f"/api/requests/{rid}/files?name=box.stl", headers={"Cookie": kid},
                          content=b"solid two")
    assert r.json()["request"]["files"][1]["name"] == "box (2).stl"
    r = await client.post(f"/api/requests/{rid}/files?name=idea.png", headers={"Cookie": kid},
                          content=b"\x89PNG fake")
    assert r.status_code == 200

    r = await client.get(f"/api/requests/{rid}/files/box.stl", headers={"Cookie": admin})
    assert r.status_code == 200 and r.content == b"solid box"
    assert r.headers["content-type"] == "application/octet-stream"
    assert r.headers["content-disposition"].startswith("attachment; filename*=UTF-8''box.stl")
    assert r.headers["content-length"] == "9"
    assert r.headers["cache-control"] == "private, max-age=300"
    r = await client.get(f"/api/requests/{rid}/files/idea.png", headers={"Cookie": kid})
    assert r.status_code == 200 and r.content == b"\x89PNG fake"
    assert r.headers["content-type"] == "image/png"
    assert r.headers["content-disposition"].startswith("inline; filename*=UTF-8''idea.png")
    assert r.headers["x-content-type-options"] == "nosniff"

    r = await client.get(f"/api/requests/{rid}/files/box.stl", headers={"Cookie": cousin})
    assert r.status_code == 404 and r.json() == {"error": "Request not found"}
    r = await client.get(f"/api/requests/{rid}/files/missing.stl", headers={"Cookie": kid})
    assert r.status_code == 404 and r.json() == {"error": "File not found"}
    r = await client.get(f"/api/requests/{rid}/files/..%2Frequests.json",
                         headers={"Cookie": kid})
    assert r.status_code == 404 and r.json() == {"error": "File not found"}

    r = await client.post(f"/api/requests/{rid}/files?name=evil.html", headers={"Cookie": kid},
                          content=b"<script>")
    assert r.status_code == 400 and "Unsupported file type" in r.json()["error"]
    with monkeypatch.context() as m:
        m.setattr(print_requests, "MAX_FILE_BYTES", 5)
        r = await client.post(f"/api/requests/{rid}/files?name=big.stl",
                              headers={"Cookie": kid}, content=b"123456")
    assert r.status_code == 413 and "too large" in r.json()["error"]
    _no_upload_leftovers()

    r2 = (await client.post("/api/requests", headers={"Cookie": kid},
                            json={"title": "Other"})).json()["request"]["id"]
    with monkeypatch.context() as m:
        m.setattr(print_requests, "MAX_FILES", 1)
        await client.post(f"/api/requests/{r2}/files?name=a.stl", headers={"Cookie": kid},
                          content=b"x")
        r = await client.post(f"/api/requests/{r2}/files?name=b.stl", headers={"Cookie": kid},
                              content=b"x")
    assert r.status_code == 400 and "at most 1 files" in r.json()["error"]
    await client.patch(f"/api/requests/{r2}", headers={"Cookie": admin},
                       json={"action": "approve"})
    r = await client.post(f"/api/requests/{r2}/files?name=c.stl", headers={"Cookie": kid},
                          content=b"x")
    assert r.status_code == 400 and "already been looked at" in r.json()["error"]

    features.set_enabled("print_requests", False)
    r = await client.get(f"/api/requests/{rid}/files/box.stl", headers={"Cookie": kid})
    assert r.status_code == 403 and r.json() == {
        "error": "feature_disabled", "feature": "print_requests"}


# ── body limits and CORS ─────────────────────────────────────────────────────

async def test_json_body_limit_returns_one_413(client, tmp_path, monkeypatch, printers):
    admin = _admin()
    job = _job(tmp_path, name="limit.gcode")
    users.create_user("kid", "secret1", "family")
    kid = _cookie("kid")
    rid = (await client.post("/api/requests", headers={"Cookie": kid},
                             json={"title": "Big"})).json()["request"]["id"]
    monkeypatch.setattr(http_ui_queue, "MAX_BODY", 10)
    body = b'{"note": "too big"}'
    checks = [
        ("POST", "/api/queue/from-printer", {"Cookie": admin}),
        ("PATCH", f"/api/queue/{job['id']}", {"Cookie": admin}),
        ("POST", "/api/queue/p1/confirm", {"Cookie": admin}),
        ("POST", "/api/planned/p1", {"Cookie": admin}),
        ("POST", "/api/requests", {"Cookie": kid}),
        ("PATCH", f"/api/requests/{rid}", {"Cookie": kid}),
    ]
    for method, path, headers in checks:
        r = await client.request(method, path, headers=headers, content=body)
        assert r.status_code == 413, (method, path, r.text)
        assert r.json() == {"error": "Request body too large"}
    assert planned.get("p1") is None
    assert job_queue.get_job(job["id"])["note"] is None
    assert print_requests.get_request(rid)["title"] == "Big"


async def test_options_keeps_cors_on_group2_routes(client):
    r = await client.options("/api/queue/upload")
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "*"
    assert "POST" in r.headers["access-control-allow-methods"]
