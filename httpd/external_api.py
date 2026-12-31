"""Typed FastAPI router for the external API (/api/external/v1) and OctoPrint.

Slice 3 of #184 moved these surfaces to native FastAPI routes. The routes
keep the exact v1 contract in guide/docs/api.md: API-key auth, scopes, printer
visibility, CORS, body limits, status codes and the {"error": ...} error shape.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import urllib.parse
from typing import Any

from fastapi import APIRouter, Query, Request
from starlette.responses import Response

from api_models import (
    ErrorResponse, ExternalHistoryItem, ExternalHistoryList, ExternalIndex,
    ExternalPrinters, ExternalRequestCreate, ExternalRequestCreated,
    ExternalRequestFileResponse, ExternalRequestView, ExternalStats,
    OctoPrintUploadResponse, OctoPrintVersion, ReferenceUpdateRequest,
    ReferenceUpdateResponse, json_response,
)
import api_tokens
import auth
import features
from httpd import external as http_external
import job_queue
import persistence
import print_requests
import slicer_upload
import state
import stats
import uploads
import visibility

log = logging.getLogger(__name__)

BASE = "/api/external/v1"
MAX_EXTERNAL_BODY = http_external.EXTERNAL_MAX_BODY  # 16 KB; the API takes tiny JSON bodies

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorResponse, "description": "Bad request"},
    401: {"model": ErrorResponse, "description": "Missing or invalid API key"},
    403: {"model": ErrorResponse, "description": "Forbidden or feature disabled"},
    404: {"model": ErrorResponse, "description": "Not found"},
    413: {"model": ErrorResponse, "description": "Request body too large"},
    429: {"model": ErrorResponse, "description": "Too many failed attempts"},
    "default": {"model": ErrorResponse, "description": "Error"},
}


def _json(data: Any, status: int = 200, *, headers: dict[str, str] | None = None) -> Response:
    # Every external API response, errors included, is readable cross-origin
    # (token-only API: no cookies are involved).
    return json_response(data, status, headers=headers, cors=True)


def _decoded_path(request: Request) -> str:
    raw = request.scope.get("raw_path")
    if isinstance(raw, (bytes, bytearray)):
        path = bytes(raw).decode("latin-1").split("?", 1)[0]
    else:
        path = request.url.path
    return urllib.parse.unquote(path)


def _query(request: Request) -> dict[str, list[str]]:
    qs = bytes(request.scope.get("query_string") or b"").decode("latin-1")
    return urllib.parse.parse_qs(qs)


def _client(request: Request) -> str:
    client = request.scope.get("client")
    peer = client[0] if client else ""
    return auth.client_ip(peer, request.headers)


async def _read_bytes(request: Request, length: int) -> bytes:
    if length <= 0:
        return b""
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
    return b"".join(chunks)


async def _external_body(request: Request) -> tuple[dict | None, Response | None]:
    """The JSON object sent to the external API, or an error response."""
    try:
        length = int(request.headers.get("Content-Length", 0) or 0)
    except ValueError:
        return None, _json({"error": "Bad Content-Length"}, 400)
    if length > MAX_EXTERNAL_BODY:
        return None, _json({"error": "Request body too large"}, 413)
    raw = await _read_bytes(request, length)
    try:
        body = json.loads(raw if length else b"{}")
    except Exception:
        body = None
    if not isinstance(body, dict):
        return None, _json({"error": "Bad request"}, 400)
    return body, None


def _external_scope(owner: dict) -> visibility.PrinterScope:
    stored = owner.get("printers")
    if stored is not None and stored != visibility.ALL_PRINTERS and not isinstance(stored, (list, tuple)):
        log.warning("API key %s has a malformed printer set; it sees no printer",
                    owner.get("id", "?"))
    return visibility.PrinterScope.from_stored(stored)


def _external_filters(owner: dict, **filters: Any) -> dict | None:
    stats.parse_bound(filters.get("from_ts"), "from")
    stats.parse_bound(filters.get("to_ts"), "to", end_of_day=True)
    if filters.get("ended_after") not in (None, ""):
        stats.parse_bound(filters["ended_after"], "ended_after")
    scope = _external_scope(owner)
    if not scope.unrestricted:
        printer = filters.get("printer_id")
        if printer and not scope.allows_printer(printer):
            return None
        filters["printer_ids"] = scope.id_set()
    return filters


def _external_printers(owner: dict) -> list[dict]:
    items = []
    scope = _external_scope(owner)
    for p in state.printers.values():
        if not scope.allows_printer(p.id):
            continue
        d = p.to_dict()
        items.append({
            "id": p.id, "name": p.name, "type": p.printer_type,
            "connected": p.connected, "state": d.get("state"),
            "offline_reason": d.get("offline_reason"),
            "offline_since": d.get("offline_since"),
            "gcode_pauses": d.get("gcode_pauses") or [],
            "gcode_layers": d.get("gcode_layers"),
            # #396: pauses and filament changes in print order; [] like
            # gcode_pauses when Spooler never saw the file (v1 shape).
            "gcode_events": d.get("gcode_events") or [],
            "slot_map": d.get("slot_map") or [],
            "trays": [{
                "tray_id": t.get("tray_id"),
                "spool_id": t.get("spool_id"),
                "name": t.get("name"),
                "material": t.get("material"),
                "vendor": t.get("vendor"),
                "color_hex": t.get("color_hex"),
                "remaining_g": t.get("remaining_g"),
                "total_g": t.get("total_g"),
                "remaining_pct": t.get("remaining_pct"),
                "archived": t.get("archived"),
                "stale": t.get("stale"),
                "status": t.get("link_status", "unlinked"),
            } for t in (d.get("tray_spools") or [])],
        })
    return items


def _serialize_entries(entries: list[dict], query: dict) -> list[dict]:
    return [http_external.external_entry(e, query) for e in entries]


async def _authorize_external(request: Request, path: str) -> tuple[dict | None, Response | None]:
    wanted = path.rstrip("/")
    # Print requests go with the print_requests feature, not API access: a
    # "requests" key is all they need.
    asking = wanted == f"{BASE}/requests" or wanted.startswith(f"{BASE}/requests/")
    if not asking and not features.is_enabled("external_api"):
        return None, _json({"error": "feature_disabled", "feature": "external_api"}, 403)
    client = _client(request)
    header = request.headers.get("Authorization", "")
    key = header[7:].strip() if header[:7].lower() == "bearer " else ""
    if api_tokens.is_blocked(client, key):
        return None, _json({"error": "Too many failed attempts, try again later"}, 429)
    owner = await asyncio.to_thread(api_tokens.verify, key)
    if owner is None:
        if api_tokens.is_address_blocked(client):
            return None, _json({"error": "Too many failed attempts, try again later"}, 429)
        api_tokens.record_failure(client, key)
        return None, _json(
            {"error": "Missing or invalid API key (send 'Authorization: Bearer <key>')"}, 401,
            headers={"WWW-Authenticate": 'Bearer realm="spooler"'})
    return owner, None


async def _external_requests(request: Request, method: str, owner: dict, rest: str,
                             q: dict[str, list[str]]) -> Response:
    """/api/external/v1/requests[/<token>[/files]] for a key. Any key may
    follow a request by its token; asking needs `print.request` (the
    `requests` scope, and `write`, which keeps it for 2.x keys)."""
    if not features.is_enabled("print_requests"):
        return _json({"error": "feature_disabled", "feature": "print_requests"}, 403)
    token, _, sub = rest.strip("/").partition("/")
    if method == "GET" and token and not sub:
        view = await asyncio.to_thread(print_requests.public_view, token)
        return _json(view if view is not None else {"error": "No such request"},
                     200 if view else 404)
    if method != "POST":
        return _json({"error": "Not found"}, 404)
    if not api_tokens.has_scope(owner, "print.request"):
        return _json({"error": "This key can't ask for prints: make one with the scope 'requests'"}, 403)
    if not token:
        body, err = await _external_body(request)
        if err is not None:
            return err
        assert body is not None
        try:
            req = await asyncio.to_thread(print_requests.create, None, body, True)
        except print_requests.RequestError as e:
            return _json({"error": str(e)}, 400)
        view = await asyncio.to_thread(print_requests.public_view, req["token"])
        return _json({"ok": True, "token": req["token"], "follow": f"/ask?r={req['token']}",
                      "request": view})
    if sub != "files":
        return _json({"error": "Not found"}, 404)
    req_id = await asyncio.to_thread(print_requests.id_for_token, token)
    found = await asyncio.to_thread(print_requests.get_request, req_id) if req_id else None
    if found is None:
        return _json({"error": "No such request"}, 404)
    if found.get("stage") != "new":
        return _json({"error": "This request has already been looked at, so files can't be added."}, 400)
    local_path = None
    try:
        name = print_requests.clean_filename((q.get("name") or [""])[0])
        length = int(request.headers.get("Content-Length", 0) or 0)
        try:
            local_path = await uploads.save_stream_async(
                request.stream(), length, name, max_bytes=print_requests.MAX_FILE_BYTES)
        except uploads.UploadError as e:
            return _json({"error": str(e)}, 413 if "too large" in str(e) else 400)
        await asyncio.to_thread(print_requests.add_file, found["id"], local_path, name)
        local_path = None
        view = await asyncio.to_thread(print_requests.public_view, token)
        return _json({"ok": True, "request": view})
    except (print_requests.RequestError, ValueError) as e:
        return _json({"error": str(e)}, 400)
    finally:
        if local_path is not None:
            await asyncio.to_thread(local_path.unlink, missing_ok=True)


async def _serve_external(request: Request, method: str) -> Response:
    path = _decoded_path(request).rstrip("/")
    owner, err = await _authorize_external(request, path)
    if err is not None:
        return err
    assert owner is not None
    if path == f"{BASE}/requests" or path.startswith(f"{BASE}/requests/"):
        return await _external_requests(
            request, method, owner, path[len(f"{BASE}/requests"):], _query(request))

    q = _query(request)
    one = lambda k: (q.get(k) or [""])[0].strip() or None
    m = re.fullmatch(re.escape(BASE) + r"/history/([0-9a-f]{32})(/picture)?", path)

    # A key made for one job stays in it, whatever method or path: asking
    # for prints and uploading are the two scopes that reach the API
    # without `view` or `history.edit`.
    if not (api_tokens.has_scope(owner, "view") or api_tokens.has_scope(owner, "history.edit")):
        if api_tokens.has_scope(owner, "print.request"):
            return _json({"error": "This key can only ask for prints"}, 403)
        if api_tokens.has_scope(owner, "print.queue"):
            return _json({"error": "This key can only send files to the queue"}, 403)
        return _json({"error": "This key can't read: make one with the scope 'read'"}, 403)
    if method not in ("GET", "PATCH"):              # POST is only for asking for prints, above
        return _json({"error": "Not found"}, 404)
    if method == "PATCH":                           # a change needs `history.edit`, not `view`
        if not m or m.group(2):
            return _json({"error": "Not found"}, 404)
        if not api_tokens.has_scope(owner, "history.edit"):
            return _json({"error": "This key is read-only"}, 403)
        changes, err = await _external_body(request)
        if err is not None:
            return err
        assert changes is not None
        entry = await asyncio.to_thread(persistence.get_history_entry, m.group(1))
        if entry is None or not _external_scope(owner).allows(entry.get("printer_id")):
            return _json({"error": "No such print"}, 404)
        code, payload = await asyncio.to_thread(http_external.apply_reference, m.group(1), changes)
        return _json(payload, code)
    if not api_tokens.has_scope(owner, "view"):
        return _json({"error": "This key can't read: make one with the scope 'read'"}, 403)

    if path == BASE:
        return _json({"name": "Spooler external API", "version": 1, "scope": owner["scope"],
                      "scopes": owner["scopes"],
                      "endpoints": ["GET /history", "GET /history/{id}", "GET /history/{id}/picture",
                                    "PATCH /history/{id}", "GET /stats", "GET /printers",
                                    "POST /requests", "POST /requests/{token}/files", "GET /requests/{token}"]})
    if path == f"{BASE}/history":
        try:
            limit = min(500, max(1, int(one("limit") or 50)))
            offset = max(0, int(one("offset") or 0))
        except ValueError:
            return _json({"error": "limit and offset must be numbers"}, 400)
        result = one("result")
        if result not in (None, "complete", "cancelled", "error"):
            return _json({"error": "result must be complete, cancelled or error"}, 400)
        order = one("order")
        if order not in (None, "asc", "desc"):
            return _json({"error": "order must be asc or desc"}, 400)
        try:
            filters = _external_filters(
                owner, from_ts=one("from"), to_ts=one("to"), printer_id=one("printer"),
                text=one("q"), reference=one("reference"), result=result,
                ended_after=one("ended_after"), newest_first=(order != "asc"))
            if filters is None:
                page: list = []
                total = 0
            else:
                page, total = await asyncio.to_thread(
                    persistence.query_history_page, limit=limit, offset=offset, **filters)
        except ValueError as e:
            return _json({"error": str(e)}, 400)
        items = await asyncio.to_thread(_serialize_entries, page, q)
        return _json({"total": total, "limit": limit, "offset": offset, "items": items})
    if path == f"{BASE}/printers":
        items = await asyncio.to_thread(_external_printers, owner)
        return _json({"items": items})
    if path == f"{BASE}/stats":
        try:
            filters = _external_filters(
                owner, from_ts=one("from"), to_ts=one("to"), printer_id=one("printer"))
        except ValueError as e:
            return _json({"error": str(e)}, 400)
        rows = [] if filters is None else await asyncio.to_thread(
            persistence.query_history, **filters)
        data = await asyncio.to_thread(
            stats.compute_stats, rows, one("from"), one("to"), one("printer"))
        return _json(data)
    if m:
        entry = await asyncio.to_thread(persistence.get_history_entry, m.group(1))
        if entry is None or not _external_scope(owner).allows(entry.get("printer_id")):
            return _json({"error": "No such print"}, 404)
        if not m.group(2):
            item = await asyncio.to_thread(http_external.external_entry, entry, q)
            return _json(item)
        picture = persistence.snapshot_path(m.group(1)) if entry.get("snapshot") else None
        try:
            picture_data: bytes | None = (
                await asyncio.to_thread(picture.read_bytes) if picture else None)
        except OSError:
            picture_data = None
        if picture_data is None:
            return _json({"error": "No picture for that print"}, 404)
        return Response(content=picture_data, status_code=200, headers={
            "Content-Type": "image/jpeg",
            "Content-Length": str(len(picture_data)),
            "Cache-Control": "private, max-age=86400",
            "Access-Control-Allow-Origin": "*",
        })
    return _json({"error": "Not found"}, 404)


# ── OctoPrint slicer routes ──────────────────────────────────────────────────

def _octo_json(data: Any, status: int = 200) -> Response:
    # Unlike the external API, the slicer routes do not set CORS headers.
    return json_response(data, status)


async def _octoprint_auth(request: Request) -> tuple[dict | None, Response | None]:
    client = _client(request)
    header = request.headers.get("Authorization", "")
    key = ((request.headers.get("X-Api-Key") or "").strip()
           or (header[7:].strip() if header[:7].lower() == "bearer " else ""))
    if api_tokens.is_blocked(client, key):
        return None, _octo_json({"error": "Too many failed attempts, try again later"}, 429)
    owner = await asyncio.to_thread(api_tokens.verify, key)
    if owner is None:
        if api_tokens.is_address_blocked(client):
            return None, _octo_json({"error": "Too many failed attempts, try again later"}, 429)
        api_tokens.record_failure(client, key)
        return None, _octo_json(
            {"error": "Missing or invalid API key: make one with the scope 'upload' "
                      "under Settings -> API access"}, 401)
    if not api_tokens.has_scope(owner, "print.queue"):
        return None, _octo_json(
            {"error": "This key can't upload: make one with the scope 'upload'"}, 403)
    return owner, None


async def _octoprint_upload(request: Request, owner: dict) -> Response:
    part = None
    try:
        fields, filename, part = await slicer_upload.read_upload_async(request)
        project, name = slicer_upload.project_and_name(filename, fields.get("path", ""))
        name = uploads.sanitize_filename(name)
        to_queue = slicer_upload.is_true(fields.get("print"))
        print_owner, via = api_tokens.attribution(owner)
        job = await asyncio.to_thread(job_queue.add_job, part, name, {
            "printer_type": "auto", "project": project, "inbox": not to_queue,
            "owner": print_owner, "via": via,
        })
        part = None                     # add_job moved it into the queue folder
        log.info(f"[Queue] {name} sent from a slicer ({owner['name']})"
                 f"{' into the queue' if to_queue else ' into the inbox'}")
        return _octo_json({"done": True, "files": {"local": {"name": name, "origin": "local",
                                                             "refs": {"resource": f"/api/queue/{job['id']}"}}}}, 201)
    except (slicer_upload.MultipartError, uploads.UploadError, job_queue.QueueError, ValueError) as e:
        return _octo_json({"error": str(e)}, slicer_upload.refused_status(e))
    except Exception as e:
        log.warning(f"[Queue] upload from a slicer failed: {type(e).__name__}: {e}")
        return _octo_json({"error": f"Could not add to the queue: {e}"}, 500)
    finally:
        if part is not None:
            await asyncio.to_thread(part.unlink, missing_ok=True)


async def _serve_octoprint(request: Request, method: str) -> Response:
    if not features.is_enabled("slicer_upload") or not features.is_enabled("job_queue"):
        return _octo_json({"error": "feature_disabled", "feature": "slicer_upload"}, 403)
    owner, err = await _octoprint_auth(request)
    if err is not None:
        return err
    assert owner is not None
    path = _decoded_path(request).rstrip("/")[len(slicer_upload.PREFIX):]
    if method == "GET" and path in ("/api/version", "/api/server"):
        return _octo_json(slicer_upload.VERSION)
    if method == "POST" and path == "/api/files/local":
        return await _octoprint_upload(request, owner)
    return _octo_json({"error": "Not found"}, 404)


# ── OpenAPI router ───────────────────────────────────────────────────────────

router = APIRouter(tags=["external"])


@router.get("/api/external/v1", response_model=ExternalIndex,
            summary="External API index", responses=ERROR_RESPONSES)
async def external_index(request: Request) -> Response:
    return await _serve_external(request, "GET")


@router.get("/api/external/v1/history", response_model=ExternalHistoryList,
            summary="List finished prints", responses=ERROR_RESPONSES)
async def external_history(
    request: Request,
    limit: str | None = Query(None, description="Page size, 1-500 (default 50)"),
    offset: str | None = Query(None, description="Number of prints to skip"),
    result: str | None = Query(None, description="complete, cancelled or error"),
    order: str | None = Query(None, description="desc (newest first, default) or asc"),
    printer: str | None = Query(None, description="Printer id"),
    q: str | None = Query(None, description="Text in the file name or reference"),
    reference: str | None = Query(None, description="Exact reference number"),
    ended_after: str | None = Query(None, description="Prints ending at or after this time"),
    include: str | None = Query(None, description="raw adds the stored record"),
    from_: str | None = Query(None, alias="from", description="Start date or time"),
    to: str | None = Query(None, description="End date or time"),
) -> Response:
    return await _serve_external(request, "GET")


@router.get("/api/external/v1/history/{entry_id}", response_model=ExternalHistoryItem,
            summary="One finished print", responses=ERROR_RESPONSES)
async def external_history_item(
    request: Request,
    entry_id: str,
    include: str | None = Query(None, description="raw adds the stored record"),
) -> Response:
    return await _serve_external(request, "GET")


@router.get("/api/external/v1/history/{entry_id}/picture", response_class=Response,
            summary="The picture saved with a print",
            responses={200: {"description": "JPEG picture",
                             "content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}},
                       **ERROR_RESPONSES})
async def external_history_picture(request: Request, entry_id: str) -> Response:
    return await _serve_external(request, "GET")


@router.patch("/api/external/v1/history/{entry_id}", response_model=ReferenceUpdateResponse,
              summary="Set a print's reference number",
              openapi_extra={"requestBody": {
                  "required": False,
                  "content": {"application/json": {
                      "schema": ReferenceUpdateRequest.model_json_schema()}},
              }},
              responses=ERROR_RESPONSES)
async def external_history_update(request: Request, entry_id: str) -> Response:
    return await _serve_external(request, "PATCH")


@router.get("/api/external/v1/stats", response_model=ExternalStats,
            summary="Print statistics", responses=ERROR_RESPONSES)
async def external_stats(
    request: Request,
    printer: str | None = Query(None, description="Printer id"),
    from_: str | None = Query(None, alias="from", description="Start date or time"),
    to: str | None = Query(None, description="End date or time"),
) -> Response:
    return await _serve_external(request, "GET")


@router.get("/api/external/v1/printers", response_model=ExternalPrinters,
            summary="List visible printers", responses=ERROR_RESPONSES)
async def external_printers(request: Request) -> Response:
    return await _serve_external(request, "GET")


@router.post("/api/external/v1/requests", response_model=ExternalRequestCreated,
             status_code=200, summary="Ask for a print",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"application/json": {
                     "schema": ExternalRequestCreate.model_json_schema()}},
             }},
             responses=ERROR_RESPONSES)
async def external_request_create(request: Request) -> Response:
    return await _serve_external(request, "POST")


@router.get("/api/external/v1/requests/{token}", response_model=ExternalRequestView,
            summary="Follow a print request", responses=ERROR_RESPONSES)
async def external_request_get(request: Request, token: str) -> Response:
    return await _serve_external(request, "GET")


@router.post("/api/external/v1/requests/{token}/files", response_model=ExternalRequestFileResponse,
             status_code=200, summary="Add a file or picture to a new request",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"application/octet-stream": {
                     "schema": {"type": "string", "format": "binary"}}},
             }},
             responses=ERROR_RESPONSES)
async def external_request_file(request: Request, token: str,
                                name: str | None = Query(None, description="File name")) -> Response:
    return await _serve_external(request, "POST")


@router.api_route("/api/external/{rest:path}", methods=["GET", "POST", "PATCH"],
                  include_in_schema=False)
async def external_catchall(request: Request, rest: str = "") -> Response:
    return await _serve_external(request, request.method.upper())


octoprint_router = APIRouter(tags=["octoprint"])


@octoprint_router.get("/octoprint/api/version", response_model=OctoPrintVersion,
                      summary="OctoPrint version for slicers", responses=ERROR_RESPONSES)
async def octoprint_version(request: Request) -> Response:
    return await _serve_octoprint(request, "GET")


@octoprint_router.get("/octoprint/api/server", response_model=OctoPrintVersion,
                      summary="OctoPrint server info for slicers", responses=ERROR_RESPONSES)
async def octoprint_server(request: Request) -> Response:
    return await _serve_octoprint(request, "GET")


@octoprint_router.post("/octoprint/api/files/local", response_model=OctoPrintUploadResponse,
                       status_code=201, summary="Upload a sliced file",
                       openapi_extra={"requestBody": {
                           "required": True,
                           "content": {"multipart/form-data": {
                               "schema": {"type": "object"}}},
                       }},
                       responses=ERROR_RESPONSES)
async def octoprint_upload(request: Request) -> Response:
    return await _serve_octoprint(request, "POST")


@octoprint_router.api_route("/octoprint/{rest:path}", methods=["GET", "POST"],
                            include_in_schema=False)
async def octoprint_catchall(request: Request, rest: str = "") -> Response:
    return await _serve_octoprint(request, request.method.upper())
