"""Typed FastAPI router for Spooler as a Moonraker host (moonraker_host.py, #145).

Slice 3 of #184 moved the Moonraker surface to native FastAPI routes. The
shapes follow what Orca parses (see moonraker_host.py) and keep the existing
feature/auth/bound-printer checks, upload streaming and error statuses.
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.parse
from typing import Any

from fastapi import APIRouter, Query, Request
from starlette.responses import Response

from api_models import (
    ErrorResponse, MoonrakerLaneDataResponse, MoonrakerServerInfoResponse,
    MoonrakerStartResponse, MoonrakerUploadResponse, json_response,
)
import api_tokens
import auth
import features
from httpd import common as http_common
import job_queue
import moonraker_host
import printer_actions
import plugins.checks as plugin_checks
import slicer_upload
import state
import uploads

log = logging.getLogger(__name__)

START_MAX_BODY = 65536          # {"filename": ...}; far more than a file name needs

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorResponse, "description": "Bad request"},
    401: {"model": ErrorResponse, "description": "Missing or invalid API key"},
    403: {"model": ErrorResponse, "description": "Forbidden or feature disabled"},
    404: {"model": ErrorResponse, "description": "Not found"},
    409: {"model": ErrorResponse, "description": "Printer busy or print-start blocked"},
    413: {"model": ErrorResponse, "description": "Request body too large"},
    429: {"model": ErrorResponse, "description": "Too many failed attempts"},
    502: {"model": ErrorResponse, "description": "Printer refused or failed"},
    504: {"model": ErrorResponse, "description": "Printer timed out"},
    "default": {"model": ErrorResponse, "description": "Error"},
}


def _json(data: Any, status: int = 200) -> Response:
    return json_response(data, status)


def _client(request: Request) -> str:
    client = request.scope.get("client")
    peer = client[0] if client else ""
    return auth.client_ip(peer, request.headers)


def _query(request: Request) -> dict[str, list[str]]:
    qs = bytes(request.scope.get("query_string") or b"").decode("latin-1")
    return urllib.parse.parse_qs(qs)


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


async def _moonraker_owner(request: Request) -> tuple[dict | None, Response | None]:
    client = _client(request)
    key = (request.headers.get("X-Api-Key") or "").strip()
    if api_tokens.is_blocked(client, key):
        return None, _json({"error": "Too many failed attempts, try again later"}, 429)
    owner = await asyncio.to_thread(api_tokens.verify, key)
    if owner is None:
        if api_tokens.is_address_blocked(client):
            return None, _json({"error": "Too many failed attempts, try again later"}, 429)
        api_tokens.record_failure(client, key)
        return None, _json({"error": "Missing or invalid API key: make one for this printer "
                                     "under Settings -> API access"}, 401)
    if not api_tokens.has_scope(owner, "print.queue"):
        return None, _json(
            {"error": "This key can't send prints: make one with the scope 'upload'"}, 403)
    return owner, None


def _moonraker_send(owner: dict, printer, local_path, name: str, start: bool,
                    root) -> tuple[int, dict]:
    """A print.start key: the file goes straight to the printer through the
    same checks, reservation and send as the printer card's upload, and
    starts when Orca asked for "Upload and print". The caller deletes
    local_path."""
    refused = uploads.refusal(printer, start)
    if refused:
        return refused[0], {"error": refused[1]}
    with uploads.reserved(printer.id) as got:
        if not got:
            return 409, {"error": "An upload to this printer is already in progress"}
        loop = http_common.ws_loop()
        if loop is None:
            return 503, {"error": "Server not ready"}
        uploads.on_file_uploaded(printer.id, local_path, name)
        print_owner, via = api_tokens.attribution(owner)
        try:
            sent = uploads.send(
                printer, local_path, name, start, print_owner, loop, via=via,
                source="upload", permissions=set(api_tokens.scopes_of(owner)))
        except plugin_checks.PrintStartBlocked as e:
            return 409, {"error": str(e)}
        except TimeoutError:
            return 504, {"error": "The printer did not take the file in time"}
        if not sent:
            return 502, {"error": "Upload succeeded but starting the print failed"}
        log.info(f"[Upload] {name} sent from a slicer as Moonraker ({owner['name']}) to {printer.id}"
                 f"{' and started' if start else ''}")
        return 201, {"item": {"path": name, "root": root or "gcodes"},
                     "print_started": start, "print_queued": False, "action": "create_file"}


async def _moonraker_upload(request: Request, owner: dict, printer) -> Response:
    """POST /server/files/upload, the multipart Moonraker::upload sends
    (root, print, file). "Upload" goes to the Inbox for the key's printer,
    "Upload and print" straight into its queue: Spooler starts it once the
    plate is confirmed clear, and print_queued tells Orca not to start it."""
    part = None
    try:
        fields, filename, part = await slicer_upload.read_upload_async(request)
        project, name = slicer_upload.project_and_name(filename)
        name = uploads.sanitize_filename(name)
        to_queue = slicer_upload.is_true(fields.get("print"))
        if api_tokens.has_scope(owner, "print.start"):
            status, payload = await asyncio.to_thread(
                _moonraker_send, owner, printer, part, name, to_queue, fields.get("root"))
            return _json(payload, status)
        print_owner, via = api_tokens.attribution(owner)
        await asyncio.to_thread(job_queue.add_job, part, name, {
            "printer_type": "auto", "printer_id": printer.id, "project": project,
            "inbox": not to_queue, "owner": print_owner, "via": via,
        })
        part = None                     # add_job moved it into the queue folder
        log.info(f"[Queue] {name} sent from a slicer as Moonraker ({owner['name']}, {printer.id})"
                 f"{' into the queue' if to_queue else ' into the inbox'}")
        return _json({"item": {"path": name, "root": fields.get("root") or "gcodes"},
                      "print_started": False, "print_queued": to_queue, "action": "create_file"}, 201)
    except (slicer_upload.MultipartError, uploads.UploadError, job_queue.QueueError, ValueError) as e:
        return _json({"error": str(e)}, slicer_upload.refused_status(e))
    except Exception as e:
        log.warning(f"[Upload] Moonraker upload from a slicer failed: {type(e).__name__}: {e}")
        return _json({"error": f"Could not take the upload: {e}"}, 500)
    finally:
        if part is not None:
            await asyncio.to_thread(part.unlink, missing_ok=True)


async def _read_start_body(request: Request) -> tuple[dict | None, Response | None]:
    bad = _json({"error": 'Send JSON: {"filename": "<file on the printer>"}'}, 400)
    try:
        length = int(request.headers.get("Content-Length", 0) or 0)
    except ValueError:
        return None, bad
    if length > START_MAX_BODY:
        return None, _json({"error": "Request body too large"}, 413)
    try:
        raw = await _read_bytes(request, length)
        body = json.loads(raw or b"{}")
    except (ValueError, json.JSONDecodeError):
        return None, bad
    if not isinstance(body, dict):
        return None, bad
    return body, None


def _start_on_loop(owner: dict, printer, filename: str, loop) -> str | None:
    async def start():
        # the same start as the printer page, attributed to the key in the history
        printer_actions.ACTOR.set(f"{owner['name']} (slicer)")
        print_owner, via = api_tokens.attribution(owner)
        return await printer_actions.start_print(
            printer, filename, source="direct",
            permissions=set(api_tokens.scopes_of(owner)), owner=print_owner, via=via)
    return asyncio.run_coroutine_threadsafe(start(), loop).result(timeout=30)


async def _moonraker_start(request: Request, owner: dict, printer) -> Response:
    """POST /printer/print/start {"filename"}: start a file already on the
    printer. Only a print.start key; a queued file starts from Spooler once
    the plate is clear, so Orca is told print_queued and does not ask."""
    if not api_tokens.has_scope(owner, "print.start"):
        return _json({"error": "This key queues prints and can't start them"}, 403)
    body, err = await _read_start_body(request)
    if err is not None:
        return err
    assert body is not None
    refused = await asyncio.to_thread(uploads.refusal, printer, True)
    if refused:
        return _json({"error": refused[1]}, refused[0])
    loop = http_common.ws_loop()
    if loop is None:
        return _json({"error": "Server not ready"}, 503)
    filename = str(body.get("filename") or "")
    try:
        error = await asyncio.to_thread(_start_on_loop, owner, printer, filename, loop)
    except plugin_checks.PrintStartBlocked as e:
        return _json({"error": str(e)}, 409)
    except TimeoutError:
        return _json({"error": "The printer did not answer in time"}, 504)
    except Exception as e:
        log.warning(f"[Upload] start from a slicer on {printer.id} failed: {type(e).__name__}: {e}")
        return _json({"error": f"Could not start the print: {e}"}, 502)
    if error is None:
        return _json({"result": "ok"})
    if error in (printer_actions.ERR_NO_FILENAME, printer_actions.ERR_BAD_FILENAME):
        return _json({"error": error}, 400)
    return _json({"error": error}, 502)


async def _serve_moonraker(request: Request, method: str) -> Response:
    # "Upload from slicer" requires the queue (features.py), so turning the
    # queue off turns this off too, filament sync included.
    if not features.is_enabled("slicer_upload"):
        return _json({"error": "feature_disabled", "feature": "slicer_upload"}, 403)
    owner, err = await _moonraker_owner(request)
    if err is not None:
        return err
    assert owner is not None
    try:
        printer_id = moonraker_host.bound_printer(owner)
    except moonraker_host.KeyRefused as e:
        return _json({"error": str(e)}, e.status)
    printer = state.printers.get(printer_id)
    if printer is None:
        return _json({"error": "The printer this key is for no longer exists"}, 404)
    path = request.url.path.rstrip("/")
    if method == "GET" and path == "/server/info":
        data = await asyncio.to_thread(
            lambda: moonraker_host.server_info(printer.to_dict()))
        return _json(data)
    if method == "GET" and path == "/server/database/item":
        if _query(request).get("namespace") == ["lane_data"]:
            data = await asyncio.to_thread(
                lambda: moonraker_host.lane_data(printer.to_dict()))
            return _json(data)
        return _json({"error": "Namespace not found"}, 404)
    if method == "POST" and path == "/server/files/upload":
        return await _moonraker_upload(request, owner, printer)
    if method == "POST" and path == "/printer/print/start":
        return await _moonraker_start(request, owner, printer)
    if path == "/printer/gcode/script":
        # raw G-code from a slicer is never needed for upload or filament sync
        return _json({"error": "Spooler does not run G-code sent from a slicer"}, 403)
    return _json({"error": "Not found"}, 404)


router = APIRouter(tags=["moonraker"])


@router.get("/server/info", response_model=MoonrakerServerInfoResponse,
            summary="Moonraker server info for OrcaSlicer", responses=ERROR_RESPONSES)
async def moonraker_server_info(request: Request) -> Response:
    return await _serve_moonraker(request, "GET")


@router.get("/server/database/item", response_model=MoonrakerLaneDataResponse,
            summary="Moonraker database item (lane_data filament sync)",
            responses=ERROR_RESPONSES)
async def moonraker_database_item(
    request: Request,
    namespace: str | None = Query(None, description="Only lane_data is supported"),
) -> Response:
    return await _serve_moonraker(request, "GET")


@router.post("/server/files/upload", response_model=MoonrakerUploadResponse,
             status_code=201, summary="Upload a sliced file via Moonraker",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"multipart/form-data": {
                     "schema": {"type": "object"}}},
             }},
             responses=ERROR_RESPONSES)
async def moonraker_upload(request: Request) -> Response:
    return await _serve_moonraker(request, "POST")


@router.post("/printer/print/start", response_model=MoonrakerStartResponse,
             status_code=200, summary="Start a file already on the printer",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"application/json": {
                     "schema": {
                         "type": "object",
                         "required": ["filename"],
                         "properties": {"filename": {"type": "string"}},
                     }}},
             }},
             responses=ERROR_RESPONSES)
async def moonraker_print_start(request: Request) -> Response:
    return await _serve_moonraker(request, "POST")


@router.post("/printer/gcode/script", response_class=Response,
             summary="Refused: Spooler does not run G-code sent from a slicer",
             responses=ERROR_RESPONSES)
async def moonraker_gcode_script(request: Request) -> Response:
    return await _serve_moonraker(request, "POST")


@router.api_route("/server/{rest:path}", methods=["GET", "POST"], include_in_schema=False)
async def moonraker_server_catchall(request: Request, rest: str = "") -> Response:
    return await _serve_moonraker(request, request.method.upper())


@router.api_route("/printer/{rest:path}", methods=["GET", "POST"], include_in_schema=False)
async def moonraker_printer_catchall(request: Request, rest: str = "") -> Response:
    return await _serve_moonraker(request, request.method.upper())
