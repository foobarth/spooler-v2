"""Typed FastAPI router for the UI queue, planned starts and print requests (#184 slice 4).

The routes keep the API contract: session auth and permissions, printer
visibility, feature gates, the Spooler error shape, streaming file
uploads/downloads, the legacy queue/request payloads and the job-ownership
rules.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import mimetypes
import re
import time
import urllib.parse
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request
from starlette.responses import Response, StreamingResponse

from api_models import (
    ErrorResponse, OkResponse, PlannedResponse, PrintRequestList, PrintRequestResponse,
    QueueArchiveRequest, QueueArchiveResponse, QueueJobResponse, QueueList, json_response,
)
import auth
import features
from httpd import common as http_common
import job_queue
import planned
import print_requests
import printer_actions
import prints
import quiet_hours
import state
import uploads
import users

log = logging.getLogger(__name__)

MAX_BODY = 100 * 1024 * 1024  # 100 MB
MANAGE = "requests.manage"
REQUEST = "print.request"
_INLINE_TYPES = {"image/png", "image/jpeg", "image/webp"}

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorResponse, "description": "Bad request"},
    401: {"model": ErrorResponse, "description": "Unauthorized"},
    403: {"model": ErrorResponse, "description": "Forbidden or feature disabled"},
    404: {"model": ErrorResponse, "description": "Not found"},
    409: {"model": ErrorResponse, "description": "Conflict"},
    413: {"model": ErrorResponse, "description": "Request body too large"},
    502: {"model": ErrorResponse, "description": "Upstream failed"},
    503: {"model": ErrorResponse, "description": "Unavailable"},
    "default": {"model": ErrorResponse, "description": "Error"},
}

# Why a printer can't get a planned start now (#313), by its state.
_NOT_FREE = {
    "offline": "The printer is offline. Plan a start once it is back.",
    "error":   "The printer reports an error. Plan a start once it is cleared.",
    "busy":    "The printer is busy. Plan a start once it is free and the plate is clear.",
}


def _json(data: Any, status: int = 200, *,
          headers: dict[str, str] | None = None) -> Response:
    return json_response(data, status, headers=headers)


def _reply(result: tuple[int, Any]) -> Response:
    status, data = result
    return _json(data, status)


class _AuthRequest:
    """The request surface auth helpers read (headers and peer address)."""

    def __init__(self, request: Request) -> None:
        self.headers = request.headers
        client = request.scope.get("client")
        if isinstance(client, (tuple, list)) and client:
            self.client_address = (client[0], client[1] if len(client) > 1 else 0)
        else:
            self.client_address = ("", 0)


def _raw_path(request: Request) -> str:
    raw = request.scope.get("raw_path")
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).decode("latin-1").split("?", 1)[0]
    return str(request.scope.get("path") or "/").split("?", 1)[0]


def _raw_target(request: Request) -> str:
    path = _raw_path(request)
    query = request.scope.get("query_string") or b""
    if query:
        path += "?" + bytes(query).decode("latin-1")
    return path


def _query(request: Request) -> dict[str, list[str]]:
    qs = bytes(request.scope.get("query_string") or b"").decode("latin-1")
    return urllib.parse.parse_qs(qs)


def _first(params: dict[str, list[str]], key: str, default: str = "") -> str:
    values = params.get(key)
    return values[0] if values else default


def _check_auth(request: Request) -> Response | None:
    view = _AuthRequest(request)
    if auth._auth_ok(view):
        return None
    if _raw_path(request).startswith("/api/"):
        return _json(auth.unauthorized_body(view), 401)
    return Response(status_code=302, headers={"Location": auth.login_location(view, _raw_path(request))})


async def _require(request: Request, perm: str) -> Response | None:
    err = _check_auth(request)
    if err is not None:
        return err
    if await asyncio.to_thread(auth.has_permission, _AuthRequest(request), perm):
        return None
    return _json({"error": "forbidden", "need": perm}, 403)


def _feature_gate(key: str) -> Response | None:
    if features.is_enabled(key):
        return None
    return _json({"error": "feature_disabled", "feature": key}, 403)


def _can_see_printer_sync(view: _AuthRequest, printer_id: str) -> bool:
    if not auth.AUTH_ENABLED:
        return True
    user = auth.current_user(view)
    if not user:
        return True
    return users.can_see_printer(user, printer_id)


async def _can_see_printer(request: Request, printer_id: str) -> bool:
    return await asyncio.to_thread(_can_see_printer_sync, _AuthRequest(request), printer_id)


async def _read_limited_body(request: Request) -> tuple[bytes | None, Response | None]:
    try:
        length = int(request.headers.get("Content-Length", 0) or 0)
    except ValueError:
        return None, _json({"error": "Bad request"}, 400)
    if length > MAX_BODY:
        return None, _json({"error": "Request body too large"}, 413)
    if length <= 0:
        return None, None
    chunks: list[bytes] = []
    remaining = length
    async for chunk in request.stream():
        if not chunk:
            continue
        piece = bytes(chunk[:remaining])
        chunks.append(piece)
        remaining -= len(piece)
        if remaining <= 0:
            break
    return b"".join(chunks), None


def _time_field(v: Any) -> float:
    """A time from a request body: a finite number of seconds, or ValueError.
    JSON lets NaN and Infinity through, and float() takes them."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("not a number")
    f = float(v)
    if not math.isfinite(f):
        raise ValueError("not finite")
    return f


# ── queue ────────────────────────────────────────────────────────────────────

def _job_visible_sync(view: _AuthRequest, job: dict) -> bool:
    return all(not pid or _can_see_printer_sync(view, pid)
               for pid in (job.get("printer_id"), job.get("assigned_printer_id")))


def _queue_list_sync(view: _AuthRequest) -> dict:
    user = auth.current_user(view) if auth.AUTH_ENABLED else ""
    visible = None
    if user:
        all_ids = set(state.printers)
        for job in job_queue.jobs_by_id().values():
            for pid in (job.get("printer_id"), job.get("assigned_printer_id")):
                if pid:
                    all_ids.add(str(pid))
        visible = users.visible_printer_ids(user, all_ids)
    jobs = job_queue.list_jobs(visible_printers=visible)
    try:
        warnings = job_queue.filament_warnings(jobs)
    except Exception as e:      # a check that can't be made is no reason to hide the queue
        log.warning(f"[Queue] filament check failed: {e}")
        warnings = {}
    for job in jobs:
        if job["id"] in warnings:
            job["filament_warning"] = warnings[job["id"]]
    return {"jobs": jobs, "quiet_hours": quiet_hours.summary()}


def _queue_thumbnail_sync(view: _AuthRequest, job_id: str) -> tuple[bytes, str] | None:
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        return None
    job = job_queue.get_job(job_id)
    if job is None or not _job_visible_sync(view, job):
        return None
    found = job_queue.thumbnail(job_id)
    if found is None:
        return None
    path, mime = found
    return path.read_bytes(), mime


def _queue_from_printer_sync(view: _AuthRequest, raw: bytes | None) -> tuple[int, Any]:
    try:
        body = json.loads(raw or b"{}")
        printer_id = (body.get("printer_id") or "").strip()
        filename = (body.get("filename") or "").strip()
        if not printer_id or not filename:
            return 400, {"error": "printer_id and filename are required"}
        if not _can_see_printer_sync(view, printer_id):
            return 404, {"error": "Printer not found"}
        body["owner"] = auth.current_user(view)
        job = job_queue.add_existing_job(printer_id, filename, body)
        return 200, {"ok": True, "job": job}
    except job_queue.QueueError as e:
        return 400, {"error": str(e)}
    except Exception as e:
        return 500, {"error": f"Could not add to the queue: {e}"}


def _print_id_of(job: dict) -> str | None:
    """The print this job started, or None before it started."""
    if job.get("history_id"):
        return job["history_id"]
    if job.get("print_id"):
        return job["print_id"]
    record = prints.current(job.get("assigned_printer_id") or "")
    if record is not None and record.get("job_id") == job["id"]:
        return record["print_id"]
    return None


def _may_edit_print(view: _AuthRequest, print_id: str) -> tuple[int, Any] | None:
    record = prints.get(print_id)
    if record is None:
        return 404, {"error": "No such print"}
    printer_id = record.get("printer_id")
    if printer_id and not _can_see_printer_sync(view, printer_id):
        return 404, {"error": "No such print"}
    if not auth.has_permission(view, "history.edit"):
        return 403, {"error": "forbidden", "need": "history.edit"}
    return None


def _edit_print_of(view: _AuthRequest, print_id: str, job: dict,
                   changes: dict) -> tuple[int, Any]:
    fields = {("verdict" if key == "result" else key): value
              for key, value in changes.items()}
    try:
        record = prints.edit(print_id, fields)
    except prints.PrintEditError as e:
        return (404 if e.not_found else 400), {"error": str(e)}
    if job.get("history_id"):
        http_common.broadcast_history_update(
            print_id, record.get("printer_id"),
            {key: record.get(key) for key in prints.EDITABLE_FIELDS if key in fields})
    return 200, {"ok": True, "job": job_queue.get_job(job["id"])}


def _may_touch_job(view: _AuthRequest, job_id: str, cancelling: bool,
                   note: bool = False) -> tuple[int, Any] | None:
    """Authorise cancelling/removing a queued job by its owner. Reordering or
    re-prioritising (not cancelling) needs the general queue.manage permission;
    cancelling needs job.cancel_own (for your own) or job.cancel_any. Writing
    the job's note, project, reference, result or time bounds (note=True) is
    allowed to whoever may cancel it or manage the queue."""
    user = auth.current_user(view)
    if not auth.AUTH_ENABLED or not user:
        return None
    job = job_queue.get_job(job_id)
    if job is None:
        return 404, {"error": "Job not found"}
    if (cancelling or note) and users.can_cancel_job(user, job.get("owner")):
        return None
    if not cancelling and users.has_permission(user, "queue.manage"):
        return None
    return 403, {"error": "forbidden",
                 "need": "job.cancel_any" if cancelling else "queue.manage"}


def _queue_update_sync(view: _AuthRequest, job_id: str,
                      raw: bytes | None) -> tuple[int, Any]:
    try:
        changes = json.loads(raw or b"{}")
        if not isinstance(changes, dict):
            return 400, {"error": "Bad request"}
        job = job_queue.get_job(job_id)
        if job is None:
            return 404, {"error": "Job not found"}
        if set(changes) & job_queue.PRINT_LABEL_FIELDS:
            print_id = _print_id_of(job)
            if print_id is not None:
                if set(changes) - job_queue.PRINT_LABEL_FIELDS:
                    return 400, {"error": "This job's print owns its labels now; "
                                          "edit the print."}
                err = _may_edit_print(view, print_id)
                if err is not None:
                    return err
                return _edit_print_of(view, print_id, job, changes)
        label_change = bool(changes) and set(changes) <= set(job_queue.LABEL_FIELDS)
        err = _may_touch_job(view, job_id, cancelling=changes.get("status") == "cancelled",
                             note=label_change)
        if err is not None:
            return err
        job = job_queue.update_job(job_id, changes)
        return 200, {"ok": True, "job": job}
    except job_queue.QueueError as e:
        return (404 if "not found" in str(e).lower() else 400), {"error": str(e)}
    except Exception as e:
        return 500, {"error": f"Could not update the job: {e}"}


def _queue_delete_sync(view: _AuthRequest, job_id: str) -> tuple[int, Any]:
    err = _may_touch_job(view, job_id, cancelling=True)
    if err is not None:
        return err
    try:
        job_queue.delete_job(job_id)
        return 200, {"ok": True}
    except job_queue.QueueError as e:
        return 404, {"error": str(e)}


def _queue_archive_sync(view: _AuthRequest, raw: bytes | None) -> tuple[int, Any]:
    try:
        body = json.loads(raw or b"{}")
    except Exception:
        return 400, {"error": "Bad request"}
    if not isinstance(body, dict):
        return 400, {"error": "Bad request"}
    ids = body.get("ids")
    archived = body.get("archived", True)
    if (not isinstance(ids, list) or not ids or len(ids) > 10_000
            or not all(isinstance(job_id, str) and job_id for job_id in ids)):
        return 400, {"error": "ids must be a non-empty list of job ids"}
    if not isinstance(archived, bool):
        return 400, {"error": "archived must be true or false"}
    ids = list(dict.fromkeys(ids))
    by_id = {job["id"]: job for job in job_queue.list_jobs()}
    user = auth.current_user(view)
    for job_id in ids:
        job = by_id.get(job_id)
        if job is None:
            return 404, {"error": "Job not found"}
        if (auth.AUTH_ENABLED and user
                and not users.can_cancel_job(user, job.get("owner"))):
            return 403, {"error": "forbidden", "need": "job.cancel_any"}
    try:
        changed = job_queue.set_archived(ids, archived)
    except job_queue.QueueError as e:
        return (404 if "not found" in str(e).lower() else 400), {"error": str(e)}
    except Exception as e:
        return 500, {"error": f"Could not archive the jobs: {e}"}
    return 200, {"ok": True, "changed": changed}


def _queue_again_sync(view: _AuthRequest, job_id: str) -> tuple[int, Any]:
    try:
        old = job_queue.get_job(job_id)
        if old is None:
            return 404, {"error": "Job not found"}
        if old.get("printer_id") and not _can_see_printer_sync(view, old["printer_id"]):
            return 404, {"error": "Printer not found"}
        job = job_queue.print_again(job_id, owner=auth.current_user(view))
        return 200, {"ok": True, "job": job}
    except job_queue.QueueError as e:
        return 400, {"error": str(e)}
    except Exception as e:
        return 500, {"error": f"Could not queue it again: {e}"}


# ── planned starts ───────────────────────────────────────────────────────────

def _planned_delete_sync(view: _AuthRequest, printer_id: str) -> tuple[int, Any]:
    printer = state.printers.get(printer_id)
    if printer is None or not _can_see_printer_sync(view, printer_id):
        return 404, {"error": "Printer not found"}
    plan = planned.remove(printer_id)
    if plan is not None:
        log.info(f"[Planned] {plan.filename} on {printer.name} cancelled by "
                 f"{auth.current_user(view) or '?'}")
    return 200, {"ok": True}


def _planned_post_sync(view: _AuthRequest, printer_id: str,
                       raw: bytes | None) -> tuple[int, Any]:
    printer = state.printers.get(printer_id)
    if printer is None or not _can_see_printer_sync(view, printer_id):
        return 404, {"error": "Printer not found"}
    try:
        body = json.loads(raw or b"{}")
        if not isinstance(body, dict):
            raise ValueError
        filename = str(body.get("filename") or "").strip()
        job_id = body.get("job_id") if isinstance(body.get("job_id"), str) else None
        start_at = _time_field(body["start_at"])
        finish_at = _time_field(body["finish_at"]) if body.get("finish_at") is not None else None
    except (ValueError, TypeError, KeyError):
        return 400, {"error": "Bad request"}
    if filename and printer_actions.bad_filename(filename):
        return 400, {"error": "Bad filename"}
    st = printer.to_dict().get("state")
    if st not in planned.FREE:
        return 400, {"error": _NOT_FREE.get(st, _NOT_FREE["busy"])}
    plan = planned.Plan(
        printer_id=printer_id, filename=filename, job_id=job_id,
        print_opts=job_queue.clean_print_opts(body.get("print_opts")),
        start_at=start_at, finish_at=finish_at, by=auth.current_user(view) or "")
    try:
        planned.validate(plan, time.time())
        planned.add(plan)
    except planned.PlanError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True, "planned": planned.view(printer_id)}


# ── print requests ───────────────────────────────────────────────────────────

def _request_for_sync(view: _AuthRequest, req_id: str, *,
                      owner_ok: bool = True) -> dict | None:
    req = print_requests.get_request(req_id)
    manage = auth.has_permission(view, MANAGE)
    owner = (owner_ok and req is not None and req.get("owner") == auth.current_user(view)
             and auth.has_permission(view, REQUEST))
    if req is not None and (manage or owner):
        return req
    return None


def _requests_list_sync(view: _AuthRequest) -> tuple[int, Any]:
    if auth.has_permission(view, MANAGE):
        return 200, {"requests": print_requests.list_requests(), "manage": True}
    if auth.has_permission(view, REQUEST):
        return 200, {"requests": print_requests.list_requests(auth.current_user(view)),
                     "manage": False}
    return 403, {"error": "forbidden", "need": REQUEST}


def _requests_create_sync(view: _AuthRequest, raw: bytes | None) -> tuple[int, Any]:
    try:
        body = json.loads(raw or b"{}")
        if not isinstance(body, dict):
            raise ValueError
    except Exception:
        return 400, {"error": "Bad request"}
    try:
        return 200, {"ok": True,
                     "request": print_requests.create(auth.current_user(view), body)}
    except print_requests.RequestError as e:
        return 400, {"error": str(e)}


def _requests_update_sync(view: _AuthRequest, req_id: str,
                          raw: bytes | None) -> tuple[int, Any]:
    try:
        body = json.loads(raw or b"{}")
        if not isinstance(body, dict):
            raise ValueError
    except Exception:
        return 400, {"error": "Bad request"}
    manage = auth.has_permission(view, MANAGE)
    try:
        if "action" in body:
            if not manage:
                return 403, {"error": "forbidden", "need": MANAGE}
            out = print_requests.act(
                req_id, str(body["action"]), auth.current_user(view),
                reply=body.get("reply") or "", job_id=body.get("job_id"))
        else:
            out = print_requests.edit(req_id, body, as_owner=not manage)
        return 200, {"ok": True, "request": out}
    except print_requests.RequestError as e:
        return (404 if "not found" in str(e).lower() else 400), {"error": str(e)}


def _requests_delete_sync(view: _AuthRequest, req_id: str) -> tuple[int, Any]:
    req = _request_for_sync(view, req_id, owner_ok=True)
    if req is None:
        return 404, {"error": "Request not found"}
    if not auth.has_permission(view, MANAGE) and req.get("stage") not in ("new", "declined"):
        return 400, {"error": "This request is already being handled, so it can't be withdrawn."}
    try:
        print_requests.delete(req_id)
        return 200, {"ok": True}
    except print_requests.RequestError as e:
        return 404, {"error": str(e)}


def _requests_file_get_sync(view: _AuthRequest, req_id: str,
                            name: str) -> tuple[int, Any]:
    if _request_for_sync(view, req_id, owner_ok=True) is None:
        return 404, {"error": "Request not found"}
    path = print_requests.file_path(req_id, name)
    if path is None:
        return 404, {"error": "File not found"}
    return 200, path


def _iter_file(path: Path):
    with open(path, "rb") as f:
        while chunk := f.read(64 * 1024):
            yield chunk


def ask_page_file() -> Path | None:
    """The request page is one file of the new frontend (web/static/ask.html): from the
    build when there is one, from the source folder otherwise."""
    for folder in (http_common.WEB_BUILD_DIR, http_common.WEB_STATIC_DIR):
        if (folder / "ask.html").is_file():
            return folder / "ask.html"
    return None


# ── OpenAPI router ───────────────────────────────────────────────────────────

router = APIRouter()


@router.get("/api/queue", response_model=QueueList, tags=["queue"],
            summary="List queued jobs and the quiet-hours summary",
            responses=ERROR_RESPONSES)
async def queue_list(request: Request) -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err
    err = _feature_gate("job_queue")
    if err is not None:
        return err
    return _json(await asyncio.to_thread(_queue_list_sync, _AuthRequest(request)))


@router.get("/api/queue/{job_id:path}/thumbnail", response_class=Response, tags=["queue"],
            summary="The slicer's preview picture of a queued file",
            responses=ERROR_RESPONSES)
async def queue_thumbnail(request: Request, job_id: str) -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err
    err = _feature_gate("job_queue")
    if err is not None:
        return err
    found = await asyncio.to_thread(_queue_thumbnail_sync, _AuthRequest(request), job_id)
    if found is None:
        return _json({"error": "No picture"}, 404)
    data, mime = found
    return Response(content=data, status_code=200, headers={
        "Content-Type": mime,
        "X-Content-Type-Options": "nosniff",
        "Content-Length": str(len(data)),
        "Cache-Control": "private, max-age=3600",
    })


@router.post("/api/queue/upload", response_model=QueueJobResponse, tags=["queue"],
             summary="Add an uploaded G-code file to the print queue",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"application/octet-stream": {
                     "schema": {"type": "string", "format": "binary"}}},
             }},
             responses=ERROR_RESPONSES)
async def queue_upload(
    request: Request,
    name: str | None = Query(None, description="File name"),
    printer_type: str | None = Query(None),
    printer_id: str | None = Query(None),
    material: str | None = Query(None),
    colour: str | None = Query(None),
    quantity: str | None = Query(None),
    priority: str | None = Query(None),
    note: str | None = Query(None),
    project: str | None = Query(None),
    reference: str | None = Query(None),
    due: str | None = Query(None),
    not_before: str | None = Query(None),
    finish_by: str | None = Query(None),
) -> Response:
    err = await _require(request, "print.queue")
    if err is not None:
        return err
    err = _feature_gate("job_queue")
    if err is not None:
        return err
    view = _AuthRequest(request)
    params = _query(request)
    local_path: Path | None = None
    try:
        name = uploads.sanitize_filename(_first(params, "name"))
        length = int(request.headers.get("Content-Length", 0) or 0)
        try:
            local_path = await uploads.save_stream_async(request.stream(), length, name)
        except uploads.UploadError as e:
            return _json({"error": str(e)}, 413 if "too large" in str(e) else 400)
        requirements = {k: _first(params, k) for k in
                        ("printer_type", "printer_id", "material", "colour", "quantity",
                         "priority", "note", "project", "reference", "due",
                         "not_before", "finish_by")}
        pid = (requirements.get("printer_id") or "").strip()
        if pid and not await asyncio.to_thread(_can_see_printer_sync, view, pid):
            return _json({"error": "Printer not found"}, 404)
        requirements["owner"] = auth.current_user(view)
        job = await asyncio.to_thread(job_queue.add_job, local_path, name, requirements)
        local_path = None  # add_job() moved it into the queue folder
        return _json({"ok": True, "job": job})
    except (uploads.UploadError, job_queue.QueueError) as e:
        return _json({"error": str(e)}, 400)
    except Exception as e:
        log.warning(f"[Queue] upload failed: {e}")
        return _json({"error": f"Could not add to the queue: {e}"}, 500)
    finally:
        if local_path is not None:
            await asyncio.to_thread(local_path.unlink, missing_ok=True)


@router.post("/api/queue/from-printer", response_model=QueueJobResponse, tags=["queue"],
             summary="Queue a file already on a printer",
             responses=ERROR_RESPONSES)
async def queue_from_printer(request: Request) -> Response:
    err = await _require(request, "print.queue")
    if err is not None:
        return err
    err = _feature_gate("job_queue")
    if err is not None:
        return err
    raw, err = await _read_limited_body(request)
    if err is not None:
        return err
    return _reply(await asyncio.to_thread(
        _queue_from_printer_sync, _AuthRequest(request), raw))


@router.patch("/api/queue/{job_id:path}", response_model=QueueJobResponse, tags=["queue"],
              summary="Edit, move or cancel a queued job", responses=ERROR_RESPONSES)
async def queue_update(request: Request, job_id: str) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("job_queue")
    if err is not None:
        return err
    raw, err = await _read_limited_body(request)
    if err is not None:
        return err
    return _reply(await asyncio.to_thread(
        _queue_update_sync, _AuthRequest(request), job_id, raw))


@router.delete("/api/queue/{job_id:path}", response_model=OkResponse, tags=["queue"],
               summary="Remove a queued job", responses=ERROR_RESPONSES)
async def queue_delete(request: Request, job_id: str) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("job_queue")
    if err is not None:
        return err
    return _reply(await asyncio.to_thread(
        _queue_delete_sync, _AuthRequest(request), job_id))


@router.post("/api/queue/archive", response_model=QueueArchiveResponse,
             tags=["queue"], summary="Archive or restore finished queue jobs",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"application/json": {"schema": QueueArchiveRequest.model_json_schema()}},
             }},
             responses=ERROR_RESPONSES)
async def queue_archive(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("job_queue")
    if err is not None:
        return err
    raw, err = await _read_limited_body(request)
    if err is not None:
        return err
    return _reply(await asyncio.to_thread(
        _queue_archive_sync, _AuthRequest(request), raw))


@router.post("/api/queue/{job_id:path}/again", response_model=QueueJobResponse,
             tags=["queue"], summary="Queue a finished job's file again",
             responses=ERROR_RESPONSES)
async def queue_again(request: Request, job_id: str) -> Response:
    err = await _require(request, "print.queue")
    if err is not None:
        return err
    err = _feature_gate("job_queue")
    if err is not None:
        return err
    return _reply(await asyncio.to_thread(
        _queue_again_sync, _AuthRequest(request), job_id))


@router.post("/api/queue/{printer_id:path}/confirm", response_model=QueueJobResponse,
             tags=["queue"], summary="Confirm the plate is clear and start the job",
             responses=ERROR_RESPONSES)
async def queue_confirm(request: Request, printer_id: str) -> Response:
    err = await _require(request, "print.start")
    if err is not None:
        return err
    err = _feature_gate("job_queue")
    if err is not None:
        return err
    view = _AuthRequest(request)
    if not await asyncio.to_thread(_can_see_printer_sync, view, printer_id):
        return _json({"error": "Printer not found"}, 404)
    raw, err = await _read_limited_body(request)
    if err is not None:
        return err
    try:
        body = json.loads(raw or b"{}")
    except Exception:
        return _json({"error": "Bad request"}, 400)
    print_opts = job_queue.clean_print_opts(
        body.get("print_opts") if isinstance(body, dict) else None)
    job_id = (body.get("job_id")
              if isinstance(body, dict) and isinstance(body.get("job_id"), str) else None)
    override_quiet_hours = (body.get("override_quiet_hours", False)
                            if isinstance(body, dict) else False)
    if not isinstance(override_quiet_hours, bool):
        return _json({"error": "override_quiet_hours must be true or false"}, 400)
    loop = http_common.ws_loop()
    if loop is None:
        return _json({"error": "Server not ready"}, 503)
    try:
        coro = job_queue.confirm_plate_cleared(
            printer_id, print_opts, job_id, started_by=auth.current_user(view),
            permissions=auth.caller_permissions(view),
            override_quiet_hours=override_quiet_hours)
        try:
            fut = asyncio.run_coroutine_threadsafe(coro, loop)
        except BaseException:
            coro.close()
            raise
        job = await asyncio.wait_for(asyncio.wrap_future(fut), timeout=120)
        return _json({"ok": True, "job": job})
    except job_queue.QueueError as e:
        return _json({"error": str(e)}, 400)
    except Exception as e:
        log.warning(f"[Queue] confirm failed for {printer_id}: {e}")
        return _json({"error": f"Could not start the print: {e}"}, 500)


@router.post("/api/planned/{printer_id:path}", response_model=PlannedResponse,
             tags=["queue"], summary="Plan a print start", responses=ERROR_RESPONSES)
async def planned_add(request: Request, printer_id: str) -> Response:
    err = await _require(request, "print.start")
    if err is not None:
        return err
    view = _AuthRequest(request)
    printer = state.printers.get(printer_id)
    if printer is None or not await asyncio.to_thread(
            _can_see_printer_sync, view, printer_id):
        return _json({"error": "Printer not found"}, 404)
    raw, err = await _read_limited_body(request)
    if err is not None:
        return err
    return _reply(await asyncio.to_thread(
        _planned_post_sync, view, printer_id, raw))


@router.delete("/api/planned/{printer_id:path}", response_model=OkResponse,
               tags=["queue"], summary="Cancel a planned print start",
               responses=ERROR_RESPONSES)
async def planned_delete(request: Request, printer_id: str) -> Response:
    err = await _require(request, "print.start")
    if err is not None:
        return err
    return _reply(await asyncio.to_thread(
        _planned_delete_sync, _AuthRequest(request), printer_id))


@router.get("/api/requests", response_model=PrintRequestList, tags=["requests"],
            summary="List print requests the caller may see",
            responses=ERROR_RESPONSES)
async def requests_list(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("print_requests")
    if err is not None:
        return err
    return _reply(await asyncio.to_thread(_requests_list_sync, _AuthRequest(request)))


@router.post("/api/requests", response_model=PrintRequestResponse, tags=["requests"],
             summary="Ask for a print", responses=ERROR_RESPONSES)
async def requests_create(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("print_requests")
    if err is not None:
        return err
    view = _AuthRequest(request)
    allowed = (await asyncio.to_thread(auth.has_permission, view, REQUEST)
               or await asyncio.to_thread(auth.has_permission, view, MANAGE))
    if not allowed:
        return _json({"error": "forbidden", "need": REQUEST}, 403)
    raw, err = await _read_limited_body(request)
    if err is not None:
        return err
    return _reply(await asyncio.to_thread(_requests_create_sync, view, raw))


@router.patch("/api/requests/{req_id}", response_model=PrintRequestResponse,
              tags=["requests"], summary="Edit or move a print request along",
              responses=ERROR_RESPONSES)
async def requests_update(request: Request, req_id: str) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("print_requests")
    if err is not None:
        return err
    view = _AuthRequest(request)
    req = await asyncio.to_thread(_request_for_sync, view, req_id, owner_ok=True)
    if req is None:
        return _json({"error": "Request not found"}, 404)
    raw, err = await _read_limited_body(request)
    if err is not None:
        return err
    return _reply(await asyncio.to_thread(_requests_update_sync, view, req_id, raw))


@router.delete("/api/requests/{req_id}", response_model=OkResponse, tags=["requests"],
               summary="Withdraw or delete a print request", responses=ERROR_RESPONSES)
async def requests_delete(request: Request, req_id: str) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("print_requests")
    if err is not None:
        return err
    return _reply(await asyncio.to_thread(
        _requests_delete_sync, _AuthRequest(request), req_id))


@router.post("/api/requests/{req_id}/files", response_model=PrintRequestResponse,
             tags=["requests"], summary="Add a model file or picture to a request",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"application/octet-stream": {
                     "schema": {"type": "string", "format": "binary"}}},
             }},
             responses=ERROR_RESPONSES)
async def requests_file_upload(request: Request, req_id: str,
                               name: str | None = Query(None, description="File name")) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("print_requests")
    if err is not None:
        return err
    view = _AuthRequest(request)
    req = await asyncio.to_thread(_request_for_sync, view, req_id, owner_ok=True)
    if req is None:
        return _json({"error": "Request not found"}, 404)
    if not await asyncio.to_thread(auth.has_permission, view, MANAGE) and req.get("stage") != "new":
        return _json({"error": "This request has already been looked at, so files can't be added."},
                     400)
    params = _query(request)
    local_path: Path | None = None
    try:
        name = print_requests.clean_filename(_first(params, "name"))
        length = int(request.headers.get("Content-Length", 0) or 0)
        try:
            local_path = await uploads.save_stream_async(
                request.stream(), length, name, max_bytes=print_requests.MAX_FILE_BYTES)
        except uploads.UploadError as e:
            return _json({"error": str(e)}, 413 if "too large" in str(e) else 400)
        out = await asyncio.to_thread(print_requests.add_file, req_id, local_path, name)
        local_path = None
        return _json({"ok": True, "request": out})
    except print_requests.RequestError as e:
        return _json({"error": str(e)}, 400)
    finally:
        if local_path is not None:
            await asyncio.to_thread(local_path.unlink, missing_ok=True)


@router.get("/api/requests/{req_id}/files/{name:path}", response_class=Response,
            tags=["requests"], summary="Download a file sent with a request",
            responses=ERROR_RESPONSES)
async def requests_file_get(request: Request, req_id: str, name: str) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("print_requests")
    if err is not None:
        return err
    status, result = await asyncio.to_thread(
        _requests_file_get_sync, _AuthRequest(request), req_id, name)
    if status != 200:
        return _json(result, status)
    path: Path = result
    ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
    inline = ctype in _INLINE_TYPES
    size = await asyncio.to_thread(path.stat)
    headers = {
        "Content-Type": ctype if inline else "application/octet-stream",
        "Content-Disposition": (
            f"{'inline' if inline else 'attachment'}; "
            f"filename*=UTF-8''{urllib.parse.quote(name)}"),
        "X-Content-Type-Options": "nosniff",
        "Content-Length": str(size.st_size),
        "Cache-Control": "private, max-age=300",
    }
    return StreamingResponse(_iter_file(path), status_code=200, headers=headers)
