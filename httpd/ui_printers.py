"""Typed FastAPI router for the UI printers/control/camera/proxy group (#184 slice 4).

The routes keep the API contract: session auth and permissions, printer
visibility, feature gates, the Spooler error shape, streaming camera/upload
bodies, the legacy /api/printers payload and the Spoolman proxies.
"""

from __future__ import annotations

import asyncio
import logging
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request
from starlette.responses import Response, StreamingResponse

from spooler_plugin.uploads import valid_thumbnail_name
from api_models import (
    ControlLogEntry, ErrorResponse, IdleGuardStatus, Printer, PrinterTypeInfo,
    UploadResponse, json_response,
)
import auth
import api_tokens
import camera_hub
import config
from httpd import outbound
import control
import diagnostics
import features
from httpd import common as http_common
import idle_guard
import persistence
import state
import uploads
import users
from httpd.ui_reports import FILAMENT_MANAGE
from spoolman import get_spoolman_url, spoolman_auth_header

log = logging.getLogger(__name__)

MAX_BODY = 100 * 1024 * 1024  # 100 MB
_CAMERA_CHUNK = 64 * 1024
# Long-lived camera streams must not occupy Spooler's default executor
# (accounting saves, login's bcrypt, static pages).
_CAMERA_POOL = ThreadPoolExecutor(max_workers=64, thread_name_prefix="ui-camera")

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorResponse, "description": "Bad request"},
    401: {"model": ErrorResponse, "description": "Unauthorized"},
    403: {"model": ErrorResponse, "description": "Forbidden or feature disabled"},
    404: {"model": ErrorResponse, "description": "Not found"},
    409: {"model": ErrorResponse, "description": "Conflict"},
    413: {"model": ErrorResponse, "description": "Request body too large"},
    429: {"model": ErrorResponse, "description": "Too many failed attempts"},
    502: {"model": ErrorResponse, "description": "Upstream failed"},
    503: {"model": ErrorResponse, "description": "Unavailable"},
    "default": {"model": ErrorResponse, "description": "Error"},
}


def _json(data: Any, status: int = 200, *,
          headers: dict[str, str] | None = None) -> Response:
    return json_response(data, status, headers=headers)


def _redirect(location: str, status: int = 302) -> Response:
    return Response(status_code=status, headers={"Location": location})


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


def proxy_spoolman_enabled() -> bool:
    # Read live (not a module constant) so a change in the integration settings
    # takes effect immediately -- every call site calls this function rather
    # than checking a cached value.
    return config.get("spoolman.proxy")


def _check_auth(request: Request) -> Response | None:
    view = _AuthRequest(request)
    if auth._auth_ok(view):
        return None
    if _raw_path(request).startswith("/api/"):
        return _json(auth.unauthorized_body(view), 401)
    return _redirect(auth.login_location(view, _raw_path(request)))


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


async def _visible_printer_ids(request: Request) -> set[str]:
    if not auth.AUTH_ENABLED:
        return set(state.printers)
    user = auth.current_user(_AuthRequest(request))
    if not user:
        return set(state.printers)
    return await asyncio.to_thread(users.visible_printer_ids, user, list(state.printers))


async def _can_see_printer(request: Request, printer_id: str,
                           camera_key: dict | None = None) -> bool:
    if camera_key is not None:
        return api_tokens.covers(camera_key, printer_id)
    if not auth.AUTH_ENABLED:
        return True
    user = auth.current_user(_AuthRequest(request))
    if not user:
        return True
    return await asyncio.to_thread(users.can_see_printer, user, printer_id)


async def _camera_gate(request: Request) -> tuple[dict | None, Response | None]:
    keys_on = features.is_enabled("external_api")
    reader = await asyncio.to_thread(
        auth.camera_reader, _AuthRequest(request), keys_on=keys_on)
    if reader.kind == "refused":
        if reader.status == 429:
            return None, _json({"error": "Too many failed attempts, try again later"}, 429)
        headers = {"WWW-Authenticate": 'Basic realm="Spooler"'} if reader.challenge else None
        return None, _json(auth.unauthorized_body(_AuthRequest(request)), 401, headers=headers)
    if reader.kind == "key":
        if not await asyncio.to_thread(api_tokens.has_scope, reader.key or {}, "view"):
            return None, _json(
                {"error": "This key can't read cameras: make one with the scope 'read'"}, 403)
        return reader.key, None
    if not await asyncio.to_thread(auth.has_permission, _AuthRequest(request), "view"):
        return None, _json({"error": "forbidden", "need": "view"}, 403)
    return None, None


# ── printers and control ────────────────────────────────────────────────────

async def _handle_printers(request: Request) -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err
    visible = await _visible_printer_ids(request)

    def build() -> list[dict]:
        return [http_common.legacy_printer_payload(p.to_dict())
                for p in state.printers.values() if p.id in visible]

    return _json(await asyncio.to_thread(build))


async def _handle_printer_types(request: Request) -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err

    def build() -> list[dict]:
        from printers import registry as driver_registry
        from plugins import host as plugin_host
        descriptors = driver_registry.REGISTRY.descriptors()
        active_types = {d.type for d in descriptors}
        try:
            catalog = plugin_host.host.catalog()
        except (OSError, ValueError, RuntimeError) as e:
            log.warning("[Plugins] could not read the printer catalog: %s",
                        diagnostics.redact(str(e)))
            diagnostics.record(
                "plugin", "catalog_failed",
                f"printer-type catalog unavailable: {type(e).__name__}: {e}")
            catalog = []
        catalog_by_id = {e["id"]: e for e in catalog}
        out: list[dict] = []
        for d in descriptors:
            entry = catalog_by_id.get(d.plugin) if d.plugin else None
            source = entry["source"] if entry else getattr(d, "source", None)
            out.append({
                "type": d.type,
                "name": d.metadata.label or d.type,
                "capabilities": sorted(d.capabilities),
                "access_code_label": d.metadata.access_code_label,
                "access_code_required": bool(d.metadata.access_code_required),
                "access_code_hint": d.metadata.access_code_hint,
                "builtin": bool(d.builtin),
                "plugin": d.plugin,
                "model_hints": list(d.metadata.model_hints),
                "manufacturer": d.metadata.manufacturer,
                "model": d.metadata.model,
                "experimental": bool(d.metadata.experimental),
                "enabled": True,
                "source": source,
            })
        # Disabled (or otherwise not active) driver manifests from the catalog
        # are listed from metadata alone, without loading their code.
        for entry in catalog:
            driver = entry.get("driver")
            if not driver or driver["type"] in active_types:
                continue
            if entry["enabled"] and entry["state"] not in ("disabled", "available"):
                continue
            active_types.add(driver["type"])
            out.append({
                "type": driver["type"],
                "name": driver["label"],
                "capabilities": sorted(driver["capabilities"]),
                "access_code_label": driver.get("access_code_label"),
                "access_code_required": bool(driver.get("access_code_required")),
                "access_code_hint": driver.get("access_code_hint"),
                "builtin": False,
                "plugin": entry["id"],
                "model_hints": list(driver.get("model_hints") or ()),
                "manufacturer": driver.get("manufacturer"),
                "model": driver.get("model"),
                "experimental": bool(driver.get("experimental")),
                "enabled": bool(entry["enabled"]),
                "source": entry["source"],
            })
        return out

    return _json(await asyncio.to_thread(build))


async def _handle_control_log(request: Request) -> Response:
    err = await _require(request, "printer.advanced")
    if err is not None:
        return err
    q = _query(request)
    ids = await _visible_printer_ids(request)
    want_list = q.get("printer") or []
    want = want_list[0] if want_list else None
    if want:
        ids = ids & {want}
    names = {pid: p.name for pid, p in state.printers.items()}
    data = await asyncio.to_thread(control.read_log, ids, names)
    return _json(data)


async def _handle_control_idle_guard(request: Request) -> Response:
    err = await _require(request, "printer.advanced")
    if err is not None:
        return err
    visible = await _visible_printer_ids(request)
    can_edit = await asyncio.to_thread(
        auth.has_permission, _AuthRequest(request), "settings.manage")

    def build() -> dict:
        return {
            "minutes": idle_guard.minutes(),
            "can_edit": can_edit,
            "printers": {pid: idle_guard.seconds_left(pid) for pid in visible},
        }

    return _json(await asyncio.to_thread(build))


async def _handle_upload(request: Request, printer_id: str) -> Response:
    err = await _require(request, "print.start")
    if err is not None:
        return err
    err = _feature_gate("file_upload")
    if err is not None:
        return err
    params = _query(request)
    printer = state.printers.get(printer_id)
    if not printer or not await _can_see_printer(request, printer_id):
        return _json({"error": "Printer not found"}, 404)
    start_after = _first(params, "start", "0") in ("1", "true")
    refused = uploads.refusal(printer, start_after)
    if refused:
        return _json({"error": refused[1]}, refused[0])
    with uploads.reserved(printer_id) as got:
        if not got:
            return _json({"error": "An upload to this printer is already in progress"}, 409)
        return await _upload_to_printer(request, printer, printer_id, params, start_after)


async def _upload_to_printer(request: Request, printer, printer_id: str,
                             params: dict[str, list[str]], start_after: bool) -> Response:
    import plugins.checks as plugin_checks

    local_path: Path | None = None
    try:
        name = uploads.sanitize_filename(_first(params, "name"))
        length = int(request.headers.get("Content-Length", 0))
        try:
            local_path = await uploads.save_stream_async(request.stream(), length, name)
        except uploads.UploadError as e:
            return _json({"error": str(e)}, 413 if "too large" in str(e) else 400)
        await asyncio.to_thread(uploads.on_file_uploaded, printer_id, local_path, name)
        loop = http_common.ws_loop()
        if loop is None:
            return _json({"error": "Server not ready"}, 503)
        view = _AuthRequest(request)
        owner = auth.current_user(view)
        permissions = auth.caller_permissions(view)
        sent = await asyncio.to_thread(
            uploads.send, printer, local_path, name, start_after, owner, loop,
            source="upload", permissions=permissions)
        if sent:
            return _json({"ok": True, "filename": name, "started": start_after})
        return _json({"error": "Upload succeeded but starting the print failed",
                      "filename": name}, 502)
    except plugin_checks.PrintStartBlocked as e:
        return _json({"error": str(e)}, 409)
    except uploads.UploadError as e:
        return _json({"error": str(e)},
                     400 if str(e).startswith(("Invalid", "Unsupported")) else 502)
    except Exception as e:
        log.warning(f"[Upload] {printer_id} failed: {e}")
        return _json({"error": f"Upload failed: {e}"}, 500)
    finally:
        if local_path is not None:
            await asyncio.to_thread(local_path.unlink, missing_ok=True)


# ── camera, snapshot and thumbnails ─────────────────────────────────────────

async def _camera_next(sub, timeout: float) -> bytes | None:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_CAMERA_POOL, sub.next, timeout)


async def _stream_camera(printer) -> Response:
    """The MJPEG stream of one printer, through its shared camera hub."""
    sub = camera_hub.hubs.subscribe(printer.camera_url)
    try:
        try:
            first = await _camera_next(sub, 10)
        except Exception as e:
            log.warning(f"[Camera] {printer.name}: could not start the camera stream "
                        f"({type(e).__name__}: {e})")
            sub.close()
            return _json({"error": "camera unavailable"}, 503)
        if first is None:
            log.info(f"[Camera] {printer.name}: the printer's camera gave no picture")
            sub.close()
            return _json({"error": "camera returned no picture"}, 503)
    except BaseException:
        sub.close()
        raise

    async def frames():
        frame: bytes | None = first
        try:
            while frame is not None:
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
                frame = await _camera_next(sub, 60)
        except (ConnectionResetError, BrokenPipeError):
            pass
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning(f"[Camera] {printer.name}: could not serve the camera "
                        f"({type(e).__name__}: {e})")
        finally:
            sub.close()

    return StreamingResponse(
        frames(), status_code=200,
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-cache"})


async def _handle_camera(request: Request, printer_id: str) -> Response:
    camera_key, err = await _camera_gate(request)
    if err is not None:
        return err
    if not await _can_see_printer(request, printer_id, camera_key=camera_key):
        return _json({"error": "Printer not found"}, 404)
    err = _feature_gate("camera")
    if err is not None:
        return err
    p = state.printers.get(printer_id)
    if not p or not p.camera_url:
        log.info(f"[Camera] {p.name if p else printer_id}: no camera address known (yet)")
        return _json({"error": "Camera not available"}, 404)
    return await _stream_camera(p)


async def _handle_snapshot(request: Request, entry_id: str) -> Response:
    camera_key, err = await _camera_gate(request)
    if err is not None:
        return err
    err = _feature_gate("print_snapshot")
    if err is not None:
        return err
    entry = await asyncio.to_thread(persistence.get_history_entry, entry_id)
    visible = entry is not None and not (
        entry.get("printer_id")
        and not await _can_see_printer(request, entry["printer_id"], camera_key=camera_key))
    path = persistence.snapshot_path(entry_id) if visible else None

    def read() -> bytes | None:
        try:
            return path.read_bytes() if path else None
        except OSError:
            return None

    data = await asyncio.to_thread(read)
    if data is None:
        return _json({"error": "No picture for that print"}, 404)
    return Response(status_code=200, content=data, headers={
        "Content-Type": "image/jpeg",
        "Content-Length": str(len(data)),
        "Cache-Control": "private, max-age=86400",
    })


_THUMBNAIL_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}


def _thumbnail_content_type(ct: str | None, data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"GIF8"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    value = (ct or "").split(";", 1)[0].strip().lower()
    if value == "image/jpg":
        value = "image/jpeg"
    if value in _THUMBNAIL_TYPES:
        return value
    return "application/octet-stream"


async def _handle_thumbnail(request: Request, rest: str = "") -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err
    err = _feature_gate("camera")
    if err is not None:
        return err
    raw = _raw_target(request)
    raw_rest = raw[len("/api/thumbnail/"):] if raw.startswith("/api/thumbnail/") else rest
    parts = raw_rest.split("/", 1)
    if len(parts) != 2:
        return _json({"error": "Bad request"}, 400)
    printer_id = urllib.parse.unquote(parts[0])
    bare_name = urllib.parse.unquote(parts[1])
    if not valid_thumbnail_name(bare_name):
        return _json({"error": "Invalid thumbnail name"}, 400)
    if not await _can_see_printer(request, printer_id):
        return _json({"error": "Printer not found"}, 404)
    p = state.printers.get(printer_id)
    if not p:
        return _json({"error": "Printer not found"}, 404)
    try:
        result = await p.fetch_thumbnail_data(bare_name)
    except Exception as e:
        log.warning(f"[thumb] exception for {bare_name!r}: {e}")
        result = None
    if result is None:
        return _json({"error": "Thumbnail unavailable"}, 404)
    data, ct = result
    return Response(status_code=200, content=data, headers={
        "Content-Type": _thumbnail_content_type(ct, data),
        "Content-Length": str(len(data)),
        "Cache-Control": "private, max-age=300",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline",
    })


# ── Spoolman proxies ────────────────────────────────────────────────────────

_SPOOLMAN_UI_PATCH = (
    "<script>(function(){"
    "if(window.location.pathname.startsWith('/spoolman')){"
    "history.replaceState(null,'',"
    "window.location.pathname.slice('/spoolman'.length)||'/');"
    "}"
    "document.addEventListener('click',function(e){"
    "var el=e.target&&e.target.closest('a');"
    "if(el&&(el.getAttribute('href')==='/'||el.pathname==='/')&&"
    "el.origin===location.origin){"
    "e.preventDefault();e.stopPropagation();"
    "window.location.replace('/spoolman/');}},true);"
    "function _rw(u){return(typeof u==='string'&&u.startsWith('/')&&"
    "!u.startsWith('/spoolman')&&!u.startsWith('/api/')&&!u.startsWith('/ws'))"
    "?'/spoolman'+u:u;}"
    "var _f=window.fetch;"
    "window.fetch=function(u,o){return _f.call(this,_rw(u),o);};"
    "var _o=XMLHttpRequest.prototype.open;"
    "XMLHttpRequest.prototype.open=function(m,u){"
    "arguments[1]=_rw(u);return _o.apply(this,arguments);};"
    "var _mo=new MutationObserver(function(ms){"
    "ms.forEach(function(m){m.addedNodes.forEach(function(n){"
    "if(n.nodeType!==1)return;"
    "var els=[n].concat(Array.from(n.querySelectorAll('img,link')));"
    "els.forEach(function(el){"
    "var s=el.getAttribute('src');if(s&&el.tagName==='IMG')el.src=_rw(s);"
    "var h=el.getAttribute('href');if(h&&el.tagName==='LINK')el.href=_rw(h);"
    "});});});});"
    "_mo.observe(document,{childList:true,subtree:true});"
    "if('serviceWorker'in navigator){"
    "navigator.serviceWorker.getRegistrations&&"
    "navigator.serviceWorker.getRegistrations().then(function(rs){"
    "rs.forEach(function(r){r.unregister();});});"
    "'caches'in window&&caches.keys().then(function(ns){"
    "ns.forEach(function(n){caches.delete(n);});});"
    "navigator.serviceWorker.register=function(){"
    "return Promise.resolve({scope:'/'});};"
    "}"
    "})();</script>"
)


def _proxy_spoolman_sync(method: str, path: str, body: bytes | None) -> Response:
    if not path.startswith("/api/v1/"):
        return _json({"error": "Invalid Spoolman path"}, 400)
    try:
        headers = spoolman_auth_header()
        if body:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"{get_spoolman_url()}{path}",
            data=body,
            headers=headers,
            method=method,
        )
        with outbound.urlopen(req, timeout=5) as resp:
            data = resp.read()
            status = resp.status
        if not data:
            return Response(status_code=status, headers={
                "Access-Control-Allow-Origin": "*"})
        return Response(content=data, status_code=status, headers={
            "Content-Type": "application/json",
            "Content-Length": str(len(data)),
            "Access-Control-Allow-Origin": "*",
        })
    except urllib.error.HTTPError as e:
        return _json({"error": str(e)}, e.code)
    except Exception as e:
        return _json({"error": f"Spoolman unreachable: {e}"}, 502)


def _proxy_spoolman_ui_sync(method: str, sm_path: str,
                            body: bytes | None = None) -> Response:
    try:
        headers = spoolman_auth_header()
        if body:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"{get_spoolman_url()}{sm_path}",
            data=body,
            headers=headers,
            method=method,
        )
        with outbound.urlopen(req, timeout=10) as resp:
            data = resp.read()
            status = resp.status
            ct = resp.headers.get("Content-Type", "application/octet-stream")
        if "text/html" in ct:
            html = data.decode("utf-8", errors="replace")
            html = html.replace('src="/', 'src="/spoolman/')
            html = html.replace("src='/", "src='/spoolman/")
            html = html.replace('href="/', 'href="/spoolman/')
            html = html.replace("href='/", "href='/spoolman/")
            html = html.replace("</head>", _SPOOLMAN_UI_PATCH + "</head>", 1)
            data = html.encode("utf-8")
            ct = "text/html; charset=utf-8"
        return Response(content=data, status_code=status, headers={
            "Content-Type": ct,
            "Content-Length": str(len(data)),
        })
    except urllib.error.HTTPError as e:
        body_err = e.read()
        return Response(content=body_err, status_code=e.code, headers={
            "Content-Type": "application/json",
            "Content-Length": str(len(body_err)),
        })
    except Exception as e:
        return _json({"error": f"Spoolman unreachable: {e}"}, 502)


async def _proxy_spoolman(method: str, path: str, body: bytes | None = None) -> Response:
    err = _feature_gate("spoolman")
    if err is not None:
        return err
    return await asyncio.to_thread(_proxy_spoolman_sync, method, path, body)


async def _proxy_spoolman_ui(method: str, sm_path: str,
                             body: bytes | None = None) -> Response:
    err = _feature_gate("spoolman")
    if err is not None:
        return err
    return await asyncio.to_thread(_proxy_spoolman_ui_sync, method, sm_path, body)


async def _read_proxy_body(request: Request) -> tuple[bytes | None, Response | None]:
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


async def _handle_spoolman_redirect(request: Request) -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err
    if proxy_spoolman_enabled():
        return _redirect("/spoolman/")
    return _redirect(get_spoolman_url() + "/")


async def _handle_spoolman_ui(request: Request) -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err
    if not proxy_spoolman_enabled():
        return _redirect(get_spoolman_url() + "/")
    sm_path = _raw_target(request)[len("/spoolman"):]
    return await _proxy_spoolman_ui("GET", sm_path or "/")


async def _spoolman_write_gate(request: Request, method: str) -> Response | None:
    """Reading Spoolman needs view; changing it is filament management."""
    if method == "GET":
        return await _require(request, "view")
    return await _require(request, FILAMENT_MANAGE)


async def _handle_api_v1_proxy(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    if not proxy_spoolman_enabled():
        return _json({"error": "Not found"}, 404)
    method = request.method.upper()
    err = await _spoolman_write_gate(request, method)
    if err is not None:
        return err
    body = None
    if method in ("POST", "PATCH"):
        body, err = await _read_proxy_body(request)
        if err is not None:
            return err
    return await _proxy_spoolman_ui(method, _raw_target(request), body)


async def _handle_spoolman_proxy(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    method = request.method.upper()
    err = await _spoolman_write_gate(request, method)
    if err is not None:
        return err
    body = None
    if method in ("POST", "PATCH"):
        body, err = await _read_proxy_body(request)
        if err is not None:
            return err
    path = _raw_target(request)[len("/api/spoolman"):]
    return await _proxy_spoolman(method, path, body)


async def proxy_ui_fallback(request: Request, raw_path: str) -> Response | None:
    """Spoolman's UI/static assets when the proxy is on and our page did not win."""
    if request.method.upper() != "GET":
        return None
    bare = raw_path.split("?", 1)[0]
    if bare.startswith("/api/") or not proxy_spoolman_enabled():
        return None
    # transport already checked login before calling this fallback.
    if not await asyncio.to_thread(auth.has_permission, _AuthRequest(request), "view"):
        return _json({"error": "forbidden", "need": "view"}, 403)
    accept = request.headers.get("Accept", "")
    if ("text/html" in accept and raw_path not in ("/", "")
            and not Path(bare).suffix):
        return await _proxy_spoolman_ui("GET", "/")
    if Path(bare.lstrip("/") or "index.html").suffix:
        return await _proxy_spoolman_ui("GET", bare)
    return None


# ── OpenAPI router ──────────────────────────────────────────────────────────

router = APIRouter()


@router.get("/api/printers", response_model=list[Printer], tags=["printers"],
            summary="List visible printers (versionless 2.5 payload)",
            responses=ERROR_RESPONSES)
async def printers_list(request: Request) -> Response:
    return await _handle_printers(request)


@router.get("/api/printer-types", response_model=list[PrinterTypeInfo], tags=["printers"],
            summary="List printer driver types", responses=ERROR_RESPONSES)
async def printer_types(request: Request) -> Response:
    return await _handle_printer_types(request)


@router.get("/api/control/log", response_model=list[ControlLogEntry], tags=["control"],
            summary="Advanced-control command log", responses=ERROR_RESPONSES)
async def control_log(
    request: Request,
    printer: str | None = Query(None, description="Only this printer id"),
) -> Response:
    return await _handle_control_log(request)


@router.get("/api/control/idle-guard", response_model=IdleGuardStatus, tags=["control"],
            summary="Idle guard setting and seconds left per visible printer",
            responses=ERROR_RESPONSES)
async def control_idle_guard(request: Request) -> Response:
    return await _handle_control_idle_guard(request)


@router.post("/api/upload/{printer_id:path}", response_model=UploadResponse, tags=["printers"],
             summary="Upload a G-code file to a printer",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"application/octet-stream": {
                     "schema": {"type": "string", "format": "binary"}}},
             }},
             responses=ERROR_RESPONSES)
async def upload(
    request: Request,
    printer_id: str,
    name: str | None = Query(None, description="File name"),
    start: str | None = Query(None, description="1/true to start after upload"),
) -> Response:
    return await _handle_upload(request, printer_id)


@router.get("/api/camera/{printer_id:path}", response_class=Response, tags=["camera"],
            summary="MJPEG camera stream", responses=ERROR_RESPONSES)
async def camera(request: Request, printer_id: str) -> Response:
    return await _handle_camera(request, printer_id)


@router.get("/api/snapshot/{entry_id:path}", response_class=Response, tags=["camera"],
            summary="The picture saved with a finished print",
            responses=ERROR_RESPONSES)
async def snapshot(request: Request, entry_id: str) -> Response:
    return await _handle_snapshot(request, entry_id)


@router.get("/api/thumbnail/{rest:path}", response_class=Response, tags=["camera"],
            summary="Thumbnail of a file on a printer",
            responses=ERROR_RESPONSES)
async def thumbnail(request: Request, rest: str = "") -> Response:
    return await _handle_thumbnail(request, rest)


@router.get("/spoolman", response_class=Response, tags=["proxy"],
            summary="Open the Spoolman UI", responses=ERROR_RESPONSES)
async def spoolman_redirect(request: Request) -> Response:
    return await _handle_spoolman_redirect(request)


@router.get("/spoolman/{rest:path}", response_class=Response, tags=["proxy"],
            summary="Spoolman UI through the proxy", responses=ERROR_RESPONSES)
async def spoolman_ui(request: Request, rest: str = "") -> Response:
    return await _handle_spoolman_ui(request)


# One route per HTTP verb keeps the generated operationIds unique.
for _method in ("GET", "POST", "PATCH", "DELETE"):
    router.add_api_route(
        "/api/v1/{rest:path}", _handle_api_v1_proxy, methods=[_method],
        response_class=Response, tags=["proxy"],
        summary="Spoolman UI API through the proxy", responses=ERROR_RESPONSES,
        name=f"api_v1_proxy_{_method.lower()}")
    router.add_api_route(
        "/api/spoolman", _handle_spoolman_proxy, methods=[_method],
        response_class=Response, tags=["proxy"],
        summary="Spoolman API through the proxy", responses=ERROR_RESPONSES,
        name=f"spoolman_proxy_root_{_method.lower()}")
    router.add_api_route(
        "/api/spoolman/{rest:path}", _handle_spoolman_proxy, methods=[_method],
        response_class=Response, tags=["proxy"],
        summary="Spoolman API through the proxy", responses=ERROR_RESPONSES,
        name=f"spoolman_proxy_{_method.lower()}")
