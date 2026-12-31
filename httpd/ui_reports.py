"""Typed FastAPI router for the UI history, stats, ledger and Spoolman group (#184 slice 4).

The routes keep the API contract: session auth and permissions, printer
visibility, feature gates, the Spooler error shape, CSV/export responses and
the Spoolman catalogue and ledger actions.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.parse
import urllib.request
from typing import Any

from fastapi import APIRouter, Request
from starlette.responses import Response

from api_models import (
    ErrorResponse, FilamentMeta, HistoryEntry, HistoryStats, ImportFilamentsRequest,
    ImportFilamentsResponse, LedgerList, OkResponse, ReferenceUpdateRequest,
    ReferenceUpdateResponse,
    SpoolmanDbFilament, json_response,
)
import auth
from httpd import outbound
import export
import features
from httpd import common as http_common
from httpd import external as http_external
import ledger
import persistence
import spoolman
import state
import stats
import users

log = logging.getLogger(__name__)

MAX_BODY = 100 * 1024 * 1024  # 100 MB
FILAMENT_MANAGE = "filament.manage"

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorResponse, "description": "Bad request"},
    401: {"model": ErrorResponse, "description": "Unauthorized"},
    403: {"model": ErrorResponse, "description": "Forbidden or feature disabled"},
    404: {"model": ErrorResponse, "description": "Not found"},
    413: {"model": ErrorResponse, "description": "Request body too large"},
    500: {"model": ErrorResponse, "description": "Upstream or server failed"},
    "default": {"model": ErrorResponse, "description": "Error"},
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


def _can_see_printer_sync(view: _AuthRequest, printer_id: str) -> bool:
    if not auth.AUTH_ENABLED:
        return True
    user = auth.current_user(view)
    if not user:
        return True
    return users.can_see_printer(user, printer_id)


def _visible_history_printer_ids_sync(view: _AuthRequest) -> set[str] | None:
    """The history printer ids this caller may see, or None when login is
    off/unbound (no filtering). Derived from the history itself so removed
    or offline printers keep their prints."""
    if not auth.AUTH_ENABLED:
        return None
    user = auth.current_user(view)
    if not user:
        return None
    # Include configured printers too: a print finishing between this query
    # and the history load on a newly seen printer must not be omitted.
    candidates = persistence.history_printer_ids() | set(state.printers)
    return users.visible_printer_ids(user, candidates)


def _stats_params(request: Request) -> tuple[str | None, str | None, str | None]:
    q = _query(request)
    one = lambda k: (q.get(k) or [""])[0].strip() or None
    return one("from"), one("to"), one("printer")


def _visible_stats_rows_sync(view: _AuthRequest, lo: str | None, hi: str | None,
                             printer: str | None) -> list:
    """The rows behind the browser's stats/CSV routes, filtered in SQL by
    period and this session's printer visibility."""
    filters: dict = {"from_ts": lo, "to_ts": hi}
    visible = _visible_history_printer_ids_sync(view)
    if printer:
        if visible is not None and printer not in visible:
            return []
        filters["printer_id"] = printer
    elif visible is not None:
        filters["printer_ids"] = visible
    return persistence.query_history(**filters)


def _history_export_sync(view: _AuthRequest) -> bytes:
    history = persistence.load_history(printer_ids=_visible_history_printer_ids_sync(view))
    return export.history_json(history).encode()


def _ledger_list_sync(view: _AuthRequest) -> dict:
    """Deductions not (yet) taken by Spoolman, plus recent ones that were
    discarded, so it is visible when filament use wasn't counted. With
    them, what Spoolman has of a print still listed (its parts, #142, so
    the total is whole) and a sent part a corrected link asks to check.
    Only the caller's visible printers are listed."""
    user = auth.current_user(view) if auth.AUTH_ENABLED else ""
    entries = ledger.all_entries()
    visible = None
    if user:
        candidates = set(state.printers) | persistence.history_printer_ids()
        for e in entries:
            if e.get("printer_id"):
                candidates.add(str(e["printer_id"]))
        visible = users.visible_printer_ids(user, candidates)
        entries = [e for e in entries
                   if not e.get("printer_id") or str(e["printer_id"]) in visible]
    names = {p.id: p.name for p in state.printers.values()
             if visible is None or p.id in visible}
    files = {e.get("id"): e.get("filename")
             for e in persistence.load_history(printer_ids=visible)}
    cutoff = time.time() - 30 * 86400
    open_prints = {e.get("history_id") for e in entries if e["status"] in ledger.UNSENT}
    items = []
    for e in entries:
        keep = (e["status"] in ledger.UNSENT
                or (e["status"] == "discarded" and e.get("created_at", 0) >= cutoff)
                or (e["status"] == "sent"
                    and (e.get("check") or e.get("history_id") in open_prints)))
        if not keep:
            continue
        items.append({**e, "printer_name": names.get(e.get("printer_id")) or e.get("location"),
                      "filename": files.get(e.get("history_id"))})
    items.sort(key=lambda x: x.get("created_at", 0), reverse=True)
    return {"summary": ledger.summary(entries), "items": items}


def _ledger_action_sync(view: _AuthRequest, action: str, eid: str) -> bool:
    entry = ledger.get(eid)
    if (entry is not None and entry.get("printer_id")
            and not _can_see_printer_sync(view, entry["printer_id"])):
        return False
    if action == "retry":
        return ledger.retry_now(eid)
    return bool(ledger.discard(eid, "Discarded by the user") or ledger.dismiss(eid))


def _ledger_changed_sync() -> None:
    ledger.kick()
    loop = http_common.ws_loop()
    if loop is not None:
        asyncio.run_coroutine_threadsafe(
            state.broadcast_to_browsers({"type": "ledger_update", **ledger.summary()}), loop)


def _lookup_ean_sync(ean: str) -> dict | None:
    for item in spoolman.get_spoolman_db():
        if ean in (item.get("ean") or []):
            return item
    return None


def _filament_meta_sync() -> dict:
    db = spoolman.get_spoolman_db()
    brands = sorted({item.get("manufacturer", "") for item in db if item.get("manufacturer")})
    mat_map: dict = {}
    for item in db:
        mat = item.get("material") or ""
        den = item.get("density")
        if mat and mat not in mat_map and den:
            mat_map[mat] = den
    materials = [{"name": m, "density": mat_map[m]} for m in sorted(mat_map)]
    return {"brands": brands, "materials": materials}


def _import_filaments_sync(brand: str) -> tuple[int, Any]:
    db = spoolman.get_spoolman_db()
    entries = [f for f in db if f.get("manufacturer", "").lower() == brand.lower()]
    if not entries:
        return 404, {"error": f"No filaments found for '{brand}'"}
    try:
        vurl = (f"{spoolman.get_spoolman_url()}/api/v1/vendor?name="
                f"{urllib.parse.quote(brand)}")
        with outbound.urlopen(vurl, timeout=5) as r:
            vendors = json.loads(outbound.read_bounded(
                r, spoolman.SPOOLMAN_MAX_RESPONSE_BYTES, timeout=5))
        if vendors:
            vendor_id = vendors[0]["id"]
        else:
            vreq = urllib.request.Request(
                f"{spoolman.get_spoolman_url()}/api/v1/vendor",
                data=json.dumps({"name": brand}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with outbound.urlopen(vreq, timeout=5) as r:
                vendor_id = json.loads(outbound.read_bounded(
                    r, spoolman.SPOOLMAN_MAX_RESPONSE_BYTES, timeout=5))["id"]
    except Exception as e:
        return 500, {"error": f"Vendor error: {e}"}
    try:
        with outbound.urlopen(
            f"{spoolman.get_spoolman_url()}/api/v1/filament?limit=10000", timeout=5
        ) as r:
            existing = {f["article_number"] for f in json.loads(outbound.read_bounded(
                r, spoolman.SPOOLMAN_MAX_RESPONSE_BYTES, timeout=5))
                if f.get("article_number")}
    except Exception:
        existing = set()
    created = skipped = 0
    for f in entries:
        article = f.get("id", "")
        if article and article in existing:
            skipped += 1
            continue
        body: dict = {
            "vendor_id": vendor_id,
            "material":  f.get("material", ""),
            "density":   f.get("density")  or 1.24,
            "diameter":  f.get("diameter") or 1.75,
            "weight":    f.get("weight")   or 1000,
        }
        if f.get("name"):          body["name"]                  = f["name"]
        if f.get("spool_weight"):  body["spool_weight"]           = f["spool_weight"]
        if f.get("color_hex"):     body["color_hex"]              = f["color_hex"].lstrip("#")
        if f.get("extruder_temp"): body["settings_extruder_temp"] = f["extruder_temp"]
        if f.get("bed_temp"):      body["settings_bed_temp"]      = f["bed_temp"]
        if article:                body["article_number"]         = article
        try:
            freq = urllib.request.Request(
                f"{spoolman.get_spoolman_url()}/api/v1/filament",
                data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with outbound.urlopen(freq, timeout=5) as r:
                outbound.read_bounded(r, 1024 * 1024, timeout=5)
            created += 1
        except Exception:
            skipped += 1
    log.info(f"[Import] {brand}: {created} created, {skipped} skipped")
    return 200, {"brand": brand, "created": created, "skipped": skipped, "total": len(entries)}


# ── OpenAPI router ───────────────────────────────────────────────────────────

router = APIRouter()


@router.get("/api/history", response_model=list[HistoryEntry], tags=["history"],
            summary="List finished prints", responses=ERROR_RESPONSES)
async def history_list(request: Request) -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err
    data = await asyncio.to_thread(
        persistence.load_history,
        printer_ids=await asyncio.to_thread(
            _visible_history_printer_ids_sync, _AuthRequest(request)))
    return _json(data)


@router.get("/api/history.csv", response_class=Response, tags=["history"],
            summary="Download the print history as CSV",
            responses={200: {"description": "CSV export",
                             "content": {"text/csv": {"schema": {"type": "string"}}}},
                       **ERROR_RESPONSES})
async def history_csv(request: Request) -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err
    err = _feature_gate("statistics")
    if err is not None:
        return err
    lo, hi, printer = _stats_params(request)
    view = _AuthRequest(request)
    try:
        rows = await asyncio.to_thread(_visible_stats_rows_sync, view, lo, hi, printer)
        data = await asyncio.to_thread(stats.history_csv, rows, lo, hi, printer)
    except ValueError as e:
        return _json({"error": str(e)}, 400)
    return Response(content=data, status_code=200, headers={
        "Content-Type": "text/csv; charset=utf-8",
        "Content-Disposition": 'attachment; filename="spooler-history.csv"',
        "Content-Length": str(len(data)),
        "Cache-Control": "no-store",
    })


@router.get("/api/history/export", response_class=Response, tags=["history"],
            summary="Download the print history as history.json",
            responses={200: {"description": "2.x history.json export",
                             "content": {"application/json": {
                                 "schema": {"type": "string"}}}},
                       **ERROR_RESPONSES})
async def history_export(request: Request) -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err
    data = await asyncio.to_thread(_history_export_sync, _AuthRequest(request))
    return Response(content=data, status_code=200, headers={
        "Content-Type": "application/json; charset=utf-8",
        "Content-Disposition": 'attachment; filename="history.json"',
        "Content-Length": str(len(data)),
        "Cache-Control": "no-store",
    })


@router.patch("/api/history/{entry_id:path}", response_model=ReferenceUpdateResponse,
              tags=["history"], summary="Set a print's reference number",
              openapi_extra={"requestBody": {
                  "required": False,
                  "content": {"application/json": {
                      "schema": ReferenceUpdateRequest.model_json_schema()}},
              }},
              responses=ERROR_RESPONSES)
async def history_update(request: Request, entry_id: str) -> Response:
    err = await _require(request, "history.edit")
    if err is not None:
        return err
    view = _AuthRequest(request)
    entry = await asyncio.to_thread(persistence.get_history_entry, entry_id)
    if entry is None or (entry.get("printer_id")
                         and not await asyncio.to_thread(
                             _can_see_printer_sync, view, entry["printer_id"])):
        return _json({"error": "No such print"}, 404)
    raw, err = await _read_limited_body(request)
    if err is not None:
        return err
    try:
        body = json.loads(raw or b"{}")
    except Exception:
        return _json({"error": "Bad request"}, 400)
    code, payload = await asyncio.to_thread(
        http_external.apply_reference, entry_id, body)
    return _json(payload, code)


@router.get("/api/stats", response_model=HistoryStats, tags=["stats"],
            summary="Print statistics", responses=ERROR_RESPONSES)
async def stats_get(request: Request) -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err
    err = _feature_gate("statistics")
    if err is not None:
        return err
    lo, hi, printer = _stats_params(request)
    view = _AuthRequest(request)
    try:
        rows = await asyncio.to_thread(_visible_stats_rows_sync, view, lo, hi, printer)
        data = await asyncio.to_thread(stats.compute_stats, rows, lo, hi, printer)
    except ValueError as e:
        return _json({"error": str(e)}, 400)
    return _json(data)


@router.get("/api/spoolman-ledger", response_model=LedgerList, tags=["ledger"],
            summary="List filament deductions not yet in Spoolman",
            responses=ERROR_RESPONSES)
async def ledger_list(request: Request) -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err
    err = _feature_gate("spoolman")
    if err is not None:
        return err
    return _json(await asyncio.to_thread(_ledger_list_sync, _AuthRequest(request)))


@router.post("/api/spoolman-ledger/{entry_id:path}/retry", response_model=OkResponse,
             tags=["ledger"], summary="Retry a filament deduction now",
             responses=ERROR_RESPONSES)
async def ledger_retry(request: Request, entry_id: str) -> Response:
    return await _ledger_action(request, "retry", entry_id)


@router.delete("/api/spoolman-ledger/{entry_id:path}", response_model=OkResponse,
               tags=["ledger"], summary="Discard a deduction or clear a check",
               responses=ERROR_RESPONSES)
async def ledger_discard(request: Request, entry_id: str) -> Response:
    return await _ledger_action(request, "discard", entry_id)


async def _ledger_action(request: Request, action: str, entry_id: str) -> Response:
    err = await _require(request, FILAMENT_MANAGE)
    if err is not None:
        return err
    err = _feature_gate("spoolman")
    if err is not None:
        return err
    _, err = await _read_limited_body(request)
    if err is not None:
        return err
    ok = await asyncio.to_thread(_ledger_action_sync, _AuthRequest(request), action, entry_id)
    if not ok:
        return _json({"error": "No such deduction waiting to be sent"}, 404)
    await asyncio.to_thread(_ledger_changed_sync)
    return _json({"ok": True})


@router.get("/api/lookup-ean", response_model=SpoolmanDbFilament, tags=["spoolman"],
            summary="Look up a filament in SpoolmanDB by barcode",
            responses=ERROR_RESPONSES)
async def lookup_ean(request: Request) -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err
    err = _feature_gate("spoolman")
    if err is not None:
        return err
    ean = _first(_query(request), "ean", "").strip()
    if not ean:
        return _json({"error": "ean required"}, 400)
    item = await asyncio.to_thread(_lookup_ean_sync, ean)
    if item is None:
        return _json({"error": "Not found"}, 404)
    return _json(item)


@router.get("/api/filament-meta", response_model=FilamentMeta, tags=["spoolman"],
            summary="Brands and materials from SpoolmanDB", responses=ERROR_RESPONSES)
async def filament_meta(request: Request) -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err
    err = _feature_gate("spoolman")
    if err is not None:
        return err
    return _json(await asyncio.to_thread(_filament_meta_sync))


@router.post("/api/import-filaments", response_model=ImportFilamentsResponse,
             tags=["spoolman"], summary="Import a brand's filaments into Spoolman",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"application/json": {
                     "schema": ImportFilamentsRequest.model_json_schema()}},
             }},
             responses=ERROR_RESPONSES)
async def import_filaments(request: Request) -> Response:
    err = await _require(request, FILAMENT_MANAGE)
    if err is not None:
        return err
    err = _feature_gate("spoolman")
    if err is not None:
        return err
    raw, err = await _read_limited_body(request)
    if err is not None:
        return err
    try:
        req_body = json.loads(raw or b"{}")
    except Exception:
        return _json({"error": "Bad request"}, 400)
    if not isinstance(req_body, dict):
        return _json({"error": "Bad request"}, 400)
    brand_value = req_body.get("brand", "")
    if not isinstance(brand_value, str):
        return _json({"error": "Bad request"}, 400)
    brand = brand_value.strip()
    if not brand:
        return _json({"error": "brand required"}, 400)
    return _reply(await asyncio.to_thread(_import_filaments_sync, brand))
