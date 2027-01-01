"""Archiving finished queue jobs keeps their record, outcome and files.

Archive is queue housekeeping: it hides finished work from the active queue and
board without deleting anything. File deletion belongs to the file manager.
"""

import asyncio
import json

import httpx
import pytest

import auth
import features
import job_queue
import users


def _gcode(tmp_path, name="a.gcode"):
    path = tmp_path / name
    path.write_bytes(b"; test\nG1 X0 Y0\n")
    return path


def _finish(job_id, status="cancelled"):
    jobs = job_queue._load()
    for job in jobs:
        if job["id"] == job_id:
            job["status"] = status
            job["finished_at"] = "2026-01-01T10:00:00"
    job_queue._save(jobs)


def _asgi(method, path, *, body=None, cookie=None):
    data = json.dumps(body).encode() if body is not None else b""
    headers = {"Content-Length": str(len(data))}
    if cookie:
        headers["Cookie"] = f"{auth.SESSION_COOKIE}={cookie}"

    async def go():
        from httpd import transport
        app = transport.create_app()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("10.0.0.9", 1234)),
                base_url="http://test") as c:
            return await c.request(method, path, headers=headers, content=data)

    r = asyncio.run(go())
    return r.status_code, r.json()


@pytest.fixture(autouse=True)
def queue_on(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    features.set_enabled("job_queue", True)
    users.ensure_initialised()
    yield
    auth._sessions.clear()


def _session(username, role):
    try:
        users.create_user(username, "secret1", role)
    except ValueError:
        pass
    return auth._create_session(username)


def test_archive_finished_keeps_job_file_and_outcome(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    path = job_queue.QUEUE_DIR / f"{job['id']}.gcode"
    _finish(job["id"], "cancelled")

    assert job_queue.set_archived([job["id"]], True) == 1
    listed = job_queue.list_jobs()[0]
    assert listed["status"] == "cancelled" and listed["archived_at"]
    assert path.exists()
    assert job_queue.set_archived([job["id"]], True) == 0    # already archived

    assert job_queue.set_archived([job["id"]], False) == 1
    listed = job_queue.list_jobs()[0]
    assert listed["status"] == "cancelled" and listed["archived_at"] is None
    assert path.exists()


def test_archive_refuses_active_jobs_and_changes_nothing(tmp_path):
    finished = job_queue.add_job(_gcode(tmp_path, "done.gcode"), "done.gcode", {})
    _finish(finished["id"], "done")
    active = job_queue.add_job(_gcode(tmp_path, "waiting.gcode"), "waiting.gcode", {})
    with pytest.raises(job_queue.QueueError):
        job_queue.set_archived([finished["id"], active["id"]], True)
    by_id = {j["id"]: j for j in job_queue.list_jobs()}
    assert by_id[finished["id"]]["archived_at"] is None
    assert by_id[active["id"]]["archived_at"] is None


def test_print_again_works_from_an_archived_job(tmp_path):
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    _finish(job["id"], "done")
    job_queue.set_archived([job["id"]], True)
    again = job_queue.print_again(job["id"])
    assert again["filename"] == "a.gcode" and again["status"] == "queued"
    assert again["archived_at"] is None
    assert next(j for j in job_queue.list_jobs() if j["id"] == job["id"])["archived_at"]


def test_archive_route_checks_permissions_and_finished_status(tmp_path):
    anna = _session("anna", "operator")
    bob = _session("bob", "operator")
    admin = _session("polly", "admin")
    mine = job_queue.add_job(_gcode(tmp_path, "mine.gcode"), "mine.gcode", {"owner": "anna"})
    theirs = job_queue.add_job(_gcode(tmp_path, "theirs.gcode"), "theirs.gcode", {"owner": "bob"})
    active = job_queue.add_job(_gcode(tmp_path, "waiting.gcode"), "waiting.gcode", {"owner": "anna"})
    _finish(mine["id"], "done")
    _finish(theirs["id"], "cancelled")

    status, body = _asgi("POST", "/api/queue/archive", body={"ids": [mine["id"]]}, cookie=anna)
    assert status == 200 and body == {"ok": True, "changed": 1}

    status, body = _asgi("POST", "/api/queue/archive", body={"ids": [theirs["id"]]}, cookie=anna)
    assert status == 403 and body["need"] == "job.cancel_any"

    status, body = _asgi("POST", "/api/queue/archive", body={"ids": [mine["id"], active["id"]]}, cookie=anna)
    assert status == 400 and "finished" in body["error"].lower()

    status, body = _asgi("POST", "/api/queue/archive", body={"ids": [theirs["id"]]}, cookie=admin)
    assert status == 200 and body == {"ok": True, "changed": 1}

    status, body = _asgi("GET", "/api/queue", cookie=anna)
    assert status == 200
    archived = {j["id"]: j for j in body["jobs"] if j.get("archived_at")}
    assert set(archived) == {mine["id"], theirs["id"]}
    assert archived[mine["id"]]["status"] == "done"
    assert archived[theirs["id"]]["status"] == "cancelled"

    status, body = _asgi("POST", "/api/queue/archive",
                         body={"ids": [mine["id"]], "archived": False}, cookie=anna)
    assert status == 200 and body == {"ok": True, "changed": 1}
    status, body = _asgi("GET", "/api/queue", cookie=anna)
    assert not any(j.get("archived_at") for j in body["jobs"] if j["id"] == mine["id"])


def test_archive_route_requires_login_and_validation(tmp_path):
    token = _session("polly", "admin")
    job = job_queue.add_job(_gcode(tmp_path), "a.gcode", {})
    _finish(job["id"], "done")
    status, _ = _asgi("POST", "/api/queue/archive", body={"ids": [job["id"]]})
    assert status == 401
    status, body = _asgi("POST", "/api/queue/archive", body={"ids": "not-a-list"}, cookie=token)
    assert status == 400
    status, body = _asgi("POST", "/api/queue/archive", body={"ids": ["missing"]}, cookie=token)
    assert status == 404
    features.set_enabled("job_queue", False)
    status, _ = _asgi("POST", "/api/queue/archive", body={"ids": [job["id"]]}, cookie=token)
    assert status == 403
