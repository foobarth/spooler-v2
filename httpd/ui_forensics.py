"""Typed FastAPI router for UI forensics evidence capture (#184 slice 4).

GET    /api/forensics                         status, active and saved sessions
GET    /api/forensics/recent?limit=&printer=  the always-on recent timeline (redacted)
GET    /api/forensics/export?id=&raw=0|1      zip bundle (no id = recent timeline)
POST   /api/forensics/start                   {note, printer_id?, raw, pre_roll}
POST   /api/forensics/stop                    {id}
POST   /api/forensics/captures/enabled        {enabled}
GET    /api/forensics/captures/<id>[/download] one capture or its evidence zip
DELETE /api/forensics/captures/<id>           delete a diagnostic capture
DELETE /api/forensics/sessions/<id>           delete a saved/active session

All routes need the maintenance permission. Raw frames are local-only and only
included in an explicit raw=1 download; a session's printer must be visible.
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.parse
from typing import Any

from fastapi import APIRouter, Request
from starlette.responses import Response

from api_models import (
    ErrorResponse, ForensicsCaptureResponse, ForensicsCapturesEnabledRequest,
    ForensicsCapturesEnabledResponse, ForensicsRecent, ForensicsStartRequest,
    ForensicsStartResponse, ForensicsStatus, ForensicsStopRequest,
    ForensicsStopResponse, OkResponse, json_response,
)
import auth
import forensics
from httpd import common as http_common
import state
import users

log = logging.getLogger(__name__)

MAX_BODY = 100 * 1024 * 1024  # 100 MB

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorResponse, "description": "Bad request"},
    401: {"model": ErrorResponse, "description": "Unauthorized"},
    403: {"model": ErrorResponse, "description": "Forbidden"},
    404: {"model": ErrorResponse, "description": "Not found"},
    413: {"model": ErrorResponse, "description": "Request body too large"},
    "default": {"model": ErrorResponse, "description": "Error"},
}


def _json(data: Any, status: int = 200, *,
          headers: dict[str, str] | None = None) -> Response:
    return json_response(data, status, headers=headers)


def _request_body(model: Any, *, required: bool = False) -> dict[str, Any]:
    return {"requestBody": {
        "required": required,
        "content": {"application/json": {"schema": model.model_json_schema()}},
    }}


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


async def _json_body(request: Request) -> tuple[dict | None, Response | None]:
    raw, err = await _read_limited_body(request)
    if err is not None:
        return None, err
    try:
        body = json.loads(raw or b"{}")
    except Exception:
        return None, _json({"error": "Bad request"}, 400)
    if not isinstance(body, dict):
        return None, _json({"error": "Bad request"}, 400)
    return body, None


def _visible_printer_ids_sync(view: _AuthRequest) -> set[str]:
    if not auth.AUTH_ENABLED:
        return set(state.printers)
    user = auth.current_user(view)
    if not user:
        return set(state.printers)
    return users.visible_printer_ids(user, list(state.printers))


def _broadcast_forensics_changed() -> None:
    """Tell browsers to refetch capture status (a pill appears on the printer card)."""
    loop = http_common.ws_loop()
    if loop is None or loop.is_closed():
        return
    try:
        asyncio.run_coroutine_threadsafe(
            state.broadcast_to_browsers({"type": "forensics_update"}), loop)
    except Exception:
        pass


def _sessions_for(visible: set[str]) -> tuple[list[dict], list[dict]]:
    def shown(session: dict) -> bool:
        target = session.get("printer_id")
        return target is None or target in visible
    return ([s for s in forensics.list_sessions() if shown(s)],
            [s for s in forensics.active_sessions() if shown(s)])


def _status_sync(visible: set[str]) -> dict:
    sessions, active = _sessions_for(visible)
    return {
        "recent_count": len(forensics.recent()),
        "recent_limit": forensics.RECENT_LIMIT,
        "session_limit": forensics.SESSION_LIMIT,
        "sessions": sessions,
        "active": active,
        "captures_enabled": forensics.captures_enabled(),
        "probes": forensics.capture_probes(),
        "captures": forensics.list_captures(visible),
        "capture_limits": {
            "per_capture_bytes": forensics.CAPTURE_MAX_BYTES,
            "total_bytes": forensics.CAPTURE_TOTAL_BYTES,
            "keep_days": forensics.CAPTURE_KEEP_DAYS,
            "max_probes": forensics.CAPTURE_MAX_ACTIVE_PROBES,
        },
    }


def _recent_sync(visible: set[str], limit_param: str, printer_param: str) -> tuple[int, Any]:
    try:
        limit = int(limit_param)
    except ValueError:
        return 400, {"error": "limit must be a number"}
    limit = max(1, min(500, limit))
    printer = printer_param.strip() or None
    if printer and printer not in visible:
        return 404, {"error": "Printer not found"}
    items = forensics.recent(limit=limit, printer_id=printer)
    items = [r for r in items if r.get("printer_id") in (None, *visible)]
    return 200, {"records": items, "limit": limit}


def _start_sync(visible: set[str], body: dict) -> tuple[int, Any]:
    printer_id = body.get("printer_id")
    if printer_id not in (None, ""):
        printer_id = str(printer_id)
        if printer_id not in visible:
            return 404, {"error": "Printer not found"}
    else:
        printer_id = None
    try:
        session = forensics.start_session(
            note=str(body.get("note") or ""),
            printer_id=printer_id,
            raw=bool(body.get("raw", False)),
            pre_roll=bool(body.get("pre_roll", True)),
        )
    except Exception as e:
        return 400, {"error": str(e)}
    _broadcast_forensics_changed()
    return 200, {"ok": True, "session": session}


def _stop_sync(visible: set[str], body: dict) -> tuple[int, Any]:
    sid = str(body.get("id") or "")
    if not sid:
        return 400, {"error": "id is required"}
    sessions, active = _sessions_for(visible)
    if not any(s["id"] == sid for s in sessions + active):
        return 404, {"error": f"no active session {sid!r}"}
    try:
        meta = forensics.stop_session(sid)
    except forensics.ForensicsError as e:
        return 404, {"error": str(e)}
    _broadcast_forensics_changed()
    return 200, {"ok": True, "session": meta}


def _export_sync(visible: set[str], sid: str, include_raw: bool) -> tuple[int, Any]:
    try:
        name, data = forensics.export_bundle_with_name(
            sid or None, include_raw=include_raw, printer_ids=visible)
    except forensics.ForensicsError as e:
        return 404, {"error": str(e)}
    return 200, (name, data)


def _captures_enabled_sync(body: dict) -> tuple[int, Any]:
    if not isinstance(body.get("enabled"), bool):
        return 400, {"error": "enabled must be true or false"}
    try:
        enabled = forensics.set_captures_enabled(body["enabled"])
    except forensics.ForensicsError as e:
        return 400, {"error": str(e)}
    _broadcast_forensics_changed()
    return 200, {"ok": True, "enabled": enabled}


def _capture_get_sync(visible: set[str], capture_id: str) -> tuple[int, Any]:
    if not capture_id or "/" in capture_id:
        return 404, {"error": "No such capture"}
    try:
        rec = forensics.read_capture(capture_id, printer_ids=visible)
    except forensics.ForensicsError:
        return 404, {"error": "No such capture"}
    return 200, {"capture": rec}


def _capture_download_sync(visible: set[str], capture_id: str) -> tuple[int, Any]:
    if not capture_id or "/" in capture_id:
        return 404, {"error": "No such capture"}
    try:
        name, data = forensics.export_capture_bundle_with_name(
            capture_id, printer_ids=visible)
    except forensics.ForensicsError:
        return 404, {"error": "No such capture"}
    return 200, (name, data)


def _capture_delete_sync(visible: set[str], capture_id: str) -> tuple[int, Any]:
    if not capture_id or "/" in capture_id:
        return 404, {"error": "Not found"}
    if not forensics.delete_capture(capture_id, printer_ids=visible):
        return 404, {"error": "No such capture"}
    _broadcast_forensics_changed()
    return 200, {"ok": True}


def _session_delete_sync(visible: set[str], sid: str) -> tuple[int, Any]:
    if not sid or "/" in sid:
        return 404, {"error": "Not found"}
    sessions, active = _sessions_for(visible)
    if not any(s["id"] == sid for s in sessions + active):
        return 404, {"error": "No such session"}
    if not forensics.delete_session(sid):
        return 404, {"error": "No such session"}
    _broadcast_forensics_changed()
    return 200, {"ok": True}


# ── OpenAPI router ──────────────────────────────────────────────────────────

router = APIRouter()


@router.get("/api/forensics", response_model=ForensicsStatus, tags=["forensics"],
            summary="Forensics status, sessions and diagnostic captures",
            responses=ERROR_RESPONSES)
async def forensics_status(request: Request) -> Response:
    err = await _require(request, "maintenance")
    if err is not None:
        return err
    visible = await asyncio.to_thread(_visible_printer_ids_sync, _AuthRequest(request))
    return _json(await asyncio.to_thread(_status_sync, visible))


@router.get("/api/forensics/recent", response_model=ForensicsRecent,
            tags=["forensics"], summary="The recent redacted timeline",
            responses=ERROR_RESPONSES)
async def forensics_recent(request: Request) -> Response:
    err = await _require(request, "maintenance")
    if err is not None:
        return err
    visible = await asyncio.to_thread(_visible_printer_ids_sync, _AuthRequest(request))
    q = _query(request)
    status, data = await asyncio.to_thread(
        _recent_sync, visible, _first(q, "limit", "100"), _first(q, "printer", ""))
    return _json(data, status)


@router.get("/api/forensics/export", response_class=Response, tags=["forensics"],
            summary="Download a forensics evidence zip",
            responses={200: {"description": "Evidence zip",
                             "content": {"application/zip": {
                                 "schema": {"type": "string", "format": "binary"}}}},
                       **ERROR_RESPONSES})
async def forensics_export(request: Request) -> Response:
    err = await _require(request, "maintenance")
    if err is not None:
        return err
    visible = await asyncio.to_thread(_visible_printer_ids_sync, _AuthRequest(request))
    q = _query(request)
    sid = _first(q, "id", "").strip()
    include_raw = _first(q, "raw", "0") in ("1", "true", "yes")
    status, payload = await asyncio.to_thread(
        _export_sync, visible, sid, include_raw)
    if status != 200:
        return _json(payload, status)
    name, data = payload
    return Response(content=data, status_code=200, headers={
        "Content-Type": "application/zip",
        "Content-Disposition": f'attachment; filename="{name}"',
        "Content-Length": str(len(data)),
        "Cache-Control": "no-store",
    })


@router.post("/api/forensics/start", response_model=ForensicsStartResponse,
             tags=["forensics"], summary="Start an evidence capture session",
             openapi_extra=_request_body(ForensicsStartRequest),
             responses=ERROR_RESPONSES)
async def forensics_start(request: Request) -> Response:
    err = await _require(request, "maintenance")
    if err is not None:
        return err
    body, err = await _json_body(request)
    if err is not None:
        return err
    assert body is not None
    visible = await asyncio.to_thread(_visible_printer_ids_sync, _AuthRequest(request))
    status, data = await asyncio.to_thread(_start_sync, visible, body)
    return _json(data, status)


@router.post("/api/forensics/stop", response_model=ForensicsStopResponse,
             tags=["forensics"], summary="Stop and save an active capture session",
             openapi_extra=_request_body(ForensicsStopRequest),
             responses=ERROR_RESPONSES)
async def forensics_stop(request: Request) -> Response:
    err = await _require(request, "maintenance")
    if err is not None:
        return err
    body, err = await _json_body(request)
    if err is not None:
        return err
    assert body is not None
    visible = await asyncio.to_thread(_visible_printer_ids_sync, _AuthRequest(request))
    status, data = await asyncio.to_thread(_stop_sync, visible, body)
    return _json(data, status)


@router.post("/api/forensics/captures/enabled",
             response_model=ForensicsCapturesEnabledResponse, tags=["forensics"],
             summary="Turn opt-in diagnostic captures on or off",
             openapi_extra=_request_body(ForensicsCapturesEnabledRequest),
             responses=ERROR_RESPONSES)
async def forensics_captures_enabled(request: Request) -> Response:
    err = await _require(request, "maintenance")
    if err is not None:
        return err
    body, err = await _json_body(request)
    if err is not None:
        return err
    assert body is not None
    status, data = await asyncio.to_thread(_captures_enabled_sync, body)
    return _json(data, status)


@router.get("/api/forensics/captures/{capture_id}/download", response_class=Response,
            tags=["forensics"], summary="Download a diagnostic capture's evidence zip",
            responses={200: {"description": "Evidence zip",
                             "content": {"application/zip": {
                                 "schema": {"type": "string", "format": "binary"}}}},
                       **ERROR_RESPONSES})
async def forensics_capture_download(request: Request, capture_id: str) -> Response:
    err = await _require(request, "maintenance")
    if err is not None:
        return err
    visible = await asyncio.to_thread(_visible_printer_ids_sync, _AuthRequest(request))
    status, payload = await asyncio.to_thread(
        _capture_download_sync, visible, capture_id)
    if status != 200:
        return _json(payload, status)
    name, data = payload
    return Response(content=data, status_code=200, headers={
        "Content-Type": "application/zip",
        "Content-Disposition": f'attachment; filename="{name}"',
        "Content-Length": str(len(data)),
        "Cache-Control": "no-store",
    })


@router.get("/api/forensics/captures/{capture_id}",
            response_model=ForensicsCaptureResponse, tags=["forensics"],
            summary="Read one diagnostic capture", responses=ERROR_RESPONSES)
async def forensics_capture_get(request: Request, capture_id: str) -> Response:
    err = await _require(request, "maintenance")
    if err is not None:
        return err
    visible = await asyncio.to_thread(_visible_printer_ids_sync, _AuthRequest(request))
    status, data = await asyncio.to_thread(
        _capture_get_sync, visible, capture_id)
    return _json(data, status)


@router.delete("/api/forensics/captures/{capture_id}", response_model=OkResponse,
               tags=["forensics"], summary="Delete a diagnostic capture",
               responses=ERROR_RESPONSES)
async def forensics_capture_delete(request: Request, capture_id: str) -> Response:
    err = await _require(request, "maintenance")
    if err is not None:
        return err
    visible = await asyncio.to_thread(_visible_printer_ids_sync, _AuthRequest(request))
    status, data = await asyncio.to_thread(
        _capture_delete_sync, visible, capture_id)
    return _json(data, status)


@router.delete("/api/forensics/sessions/{session_id}", response_model=OkResponse,
               tags=["forensics"], summary="Delete a saved or active session",
               responses=ERROR_RESPONSES)
async def forensics_session_delete(request: Request, session_id: str) -> Response:
    err = await _require(request, "maintenance")
    if err is not None:
        return err
    visible = await asyncio.to_thread(_visible_printer_ids_sync, _AuthRequest(request))
    status, data = await asyncio.to_thread(
        _session_delete_sync, visible, session_id)
    return _json(data, status)
