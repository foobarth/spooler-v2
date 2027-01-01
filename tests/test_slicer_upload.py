"""Upload from a slicer: the OctoPrint calls, the multipart reader, the inbox."""

import asyncio

import httpx
import pytest

import api_tokens
import features
import job_queue
import slicer_upload
import state
from httpd import transport
import uploads

GCODE = b"; printer_model = Elegoo Centauri Carbon\n; filament_type = PETG\nG28\n" + b"G1 X1\n" * 5000


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    api_tokens.reset_failures()
    monkeypatch.setattr(state, "printers", {})
    for key in ("file_upload", "job_queue", "slicer_upload"):
        features.set_enabled(key, True)
    yield
    api_tokens.reset_failures()


def _multipart(fields: dict, filename: str, data: bytes, boundary="----OrcaBoundary7MA4YWxk"):
    out = b""
    for k, v in fields.items():
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    out += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f'Content-Type: application/octet-stream\r\n\r\n').encode() + data + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return out, f"multipart/form-data; boundary={boundary}"


def call(method, path, key=None, body=b"", content_type="", client="10.0.0.7",
         headers=None):
    hdrs = {"X-Api-Key": key or "", "Content-Length": str(len(body)),
            "Content-Type": content_type}
    if headers:
        hdrs.update(headers)
    async def go():
        app = transport.create_app()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=(client, 1234)),
                base_url="http://test") as c:
            return await c.request(method, path, headers=hdrs, content=body)
    r = asyncio.run(go())
    return r.status_code, r.json() if r.content else None


def _key(scope="upload"):
    return api_tokens.create("OrcaSlicer", scope)[0]


# ── the multipart reader ─────────────────────────────────────────────────────

def test_split_multipart_reads_fields_and_the_file_across_pieces(tmp_path, monkeypatch):
    monkeypatch.setattr(slicer_upload, "CHUNK", 7)          # boundaries straddle every piece
    body, ctype = _multipart({"path": "Garmin", "print": "false"}, "stand.gcode", GCODE[:300])
    src = tmp_path / "body"
    src.write_bytes(body)
    fields, found = slicer_upload.split_multipart(src, slicer_upload.boundary_of(ctype), tmp_path / "out")
    assert fields == {"path": "Garmin", "print": "false"}
    assert found[0] == "stand.gcode" and found[1].read_bytes() == GCODE[:300]


@pytest.mark.parametrize("body", [b"garbage", b"------OrcaBoundary7MA4YWxk\r\nContent-Disposition: form-data; name=\"x\"\r\n\r\nno end"])
def test_split_multipart_refuses_a_broken_body(tmp_path, body):
    src = tmp_path / "body"
    src.write_bytes(body)
    with pytest.raises(slicer_upload.MultipartError):
        slicer_upload.split_multipart(src, b"----OrcaBoundary7MA4YWxk", tmp_path / "out")


@pytest.mark.parametrize("body_kind", ["ends_inside_part", "field_too_long", "too_many_fields"])
def test_malformed_multipart_after_the_file_leaves_no_part_files(tmp_path, body_kind):
    boundary = "----OrcaBoundary7MA4YWxk"
    part = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="x.gcode"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
    if body_kind == "ends_inside_part":
        body = part + GCODE + b"\r\n"
    elif body_kind == "field_too_long":
        body = (part + GCODE + b"\r\n" +
                f'--{boundary}\r\nContent-Disposition: form-data; name="note"\r\n\r\n'.encode() +
                b"x" * 5000 + f"\r\n--{boundary}--\r\n".encode())
    else:
        body = part + GCODE + b"\r\n"
        for n in range(slicer_upload.MAX_FIELDS + 1):
            body += (f'--{boundary}\r\nContent-Disposition: form-data; name="f{n}"\r\n\r\n'
                     f"v\r\n").encode()
        body += f"--{boundary}--\r\n".encode()
    src = tmp_path / "body"
    src.write_bytes(body)
    out = tmp_path / "out"
    with pytest.raises(slicer_upload.MultipartError):
        slicer_upload.split_multipart(src, boundary.encode(), out)
    assert not out.exists() or not list(out.iterdir())


def test_malformed_http_upload_leaves_no_part_file():
    boundary = "----OrcaBoundary7MA4YWxk"
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="x.gcode"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
    body += GCODE + b"\r\n"            # no closing boundary: ends inside the file part
    ctype = f"multipart/form-data; boundary={boundary}"
    status, data = call("POST", "/octoprint/api/files/local", _key(), body, ctype)
    assert status == 400 and "error" in data
    assert not uploads.UPLOAD_DIR.exists() or not list(uploads.UPLOAD_DIR.iterdir())


def test_cleanup_loop_removes_stale_uploads(tmp_path, monkeypatch):
    import os
    import time
    uploads.UPLOAD_DIR.mkdir(parents=True)
    old = uploads.UPLOAD_DIR / "old.part"
    old.write_bytes(b"x")
    stamp = time.time() - 48 * 3600
    os.utime(old, (stamp, stamp))
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 1:
            raise asyncio.CancelledError
    monkeypatch.setattr(uploads.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(uploads.cleanup_loop())
    assert not old.exists()


def test_project_and_name():
    assert slicer_upload.project_and_name("Garmin/stand.gcode") == ("Garmin", "stand.gcode")
    assert slicer_upload.project_and_name("stand.gcode", "Garmin") == ("Garmin", "stand.gcode")
    assert slicer_upload.project_and_name("stand.gcode") == (None, "stand.gcode")
    assert slicer_upload.project_and_name("../../etc/stand.gcode") == ("etc", "stand.gcode")


# ── the OctoPrint calls ──────────────────────────────────────────────────────

def test_the_slicers_test_button_sees_octoprint():
    status, data = call("GET", "/octoprint/api/version", _key())
    assert status == 200 and data["text"].startswith("OctoPrint")


def test_upload_goes_to_the_inbox_with_project_and_printer_type(cc1_plugin):
    body, ctype = _multipart({"path": "", "print": "false"}, "Garmin/stand.gcode", GCODE)
    status, data = call("POST", "/octoprint/api/files/local", _key(), body, ctype)
    assert status == 201 and data["done"] is True and data["files"]["local"]["name"] == "stand.gcode"
    job = job_queue.list_jobs()[0]
    assert job["inbox"] is True and job["project"] == "Garmin" and job["printer_type"] == "cc1"
    assert job["owner"] == "OrcaSlicer (slicer)" and job["gcode_filament_type"] == "PETG"
    assert (job_queue.QUEUE_DIR / f"{job['id']}.gcode").read_bytes() == GCODE


def test_upload_and_print_goes_straight_into_the_queue():
    body, ctype = _multipart({"print": "true"}, "cube.gcode", GCODE)
    status, _ = call("POST", "/octoprint/api/files/local", _key(), body, ctype)
    assert status == 201 and job_queue.list_jobs()[0]["inbox"] is False


def test_an_owned_key_queues_as_its_user_and_records_via():
    import users
    users.ensure_initialised()
    if users.get_user("sam") is None:
        users.create_user("sam", "secret12", "operator")
    key, _token = api_tokens.create("Home dashboard", "upload", owner="sam")
    body, ctype = _multipart({"print": "false"}, "Garmin/stand.gcode", GCODE)

    status, _ = call("POST", "/octoprint/api/files/local", key, body, ctype)

    assert status == 201
    job = job_queue.list_jobs()[0]
    assert job["owner"] == "sam" and job["via"] == "Home dashboard"


@pytest.mark.parametrize("scope", ["read", "write"])
def test_only_an_upload_key_may_upload(scope):
    body, ctype = _multipart({}, "cube.gcode", GCODE)
    assert call("POST", "/octoprint/api/files/local", _key(scope), body, ctype)[0] == 403
    assert call("POST", "/octoprint/api/files/local", "spl_wrong", body, ctype)[0] == 401
    assert job_queue.list_jobs() == []


def test_an_upload_key_cannot_read_the_external_api():
    features.set_enabled("external_api", True)
    key = _key()
    status, _ = call("GET", "/api/external/v1/history", headers={
        "Authorization": f"Bearer {key}", "X-Api-Key": ""})
    assert status == 403


def test_nothing_answers_when_the_feature_is_off():
    features.set_enabled("slicer_upload", False)
    assert call("GET", "/octoprint/api/version", _key())[0] == 403


# ── the inbox ────────────────────────────────────────────────────────────────

class _Printer:
    def __init__(self, id, printer_type="cc1"):
        self.id, self.name, self.printer_type, self.connected = id, id, printer_type, True

    def to_dict(self):
        return {"state": "idle"}

    def _tray_spool(self):
        return None


def test_an_inbox_job_gets_no_printer_until_it_is_sorted(tmp_path):
    state.printers["p1"] = _Printer("p1")
    path = tmp_path / "a.gcode"
    path.write_bytes(GCODE)
    job = job_queue.add_job(path, "a.gcode", {"printer_type": "auto", "inbox": True})
    job_queue.assign_ready_jobs()
    assert job_queue.get_job(job["id"])["status"] == "queued"
    with pytest.raises(job_queue.QueueError):
        job_queue.update_job(job["id"], {"inbox": True})
    job_queue.update_job(job["id"], {"inbox": False})
    job_queue.assign_ready_jobs()
    assert job_queue.get_job(job["id"])["assigned_printer_id"] == "p1"


def test_moving_jobs_leaves_the_inbox_alone(tmp_path):
    ids = []
    for n, inbox in (("a", False), ("b", True), ("c", False)):
        p = tmp_path / f"{n}.gcode"
        p.write_bytes(b"G28\n")
        ids.append(job_queue.add_job(p, f"{n}.gcode", {"inbox": inbox})["id"])
    job_queue.update_job(ids[2], {"move": "up"})
    with pytest.raises(job_queue.QueueError, match="inbox"):
        job_queue.update_job(ids[1], {"move_to": 0})
    jobs = {j["id"]: j for j in job_queue.list_jobs()}
    assert set(jobs) == set(ids) and jobs[ids[1]]["inbox"] is True
    assert [j["id"] for j in job_queue.list_jobs() if not j["inbox"]] == [ids[2], ids[0]]
