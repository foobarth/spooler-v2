"""State shared by the HTTP and transport modules."""

import asyncio
import os
import urllib.parse
from pathlib import Path

import state

# The new frontend's build (see web/README.md), served at /. Absent in a
# checkout that hasn't built it (scripts/install-web.sh); / is then the current
# frontend, as before.
WEB_BUILD_DIR = Path(os.getenv("SPOOLER_WEB_DIR", str(Path(__file__).resolve().parent.parent / "web" / "build")))
# The installed app's files (manifest, service worker, icons), part of the new
# frontend; served from here when it isn't built, for the current one at /.
WEB_STATIC_DIR = Path(__file__).resolve().parent.parent / "web" / "static"

# The asyncio loop; set by printers.runtime.startup() at startup.
_ws_loop: asyncio.AbstractEventLoop | None = None


async def read_limited_body(request, limit: int) -> tuple[bytes | None, str | None]:
    """Read a request body up to `limit` bytes, streaming (chunked bodies too).
    Returns (data, None) or (None, "too_large" | "bad_request")."""
    header = request.headers.get("Content-Length")
    if header is not None:
        try:
            length = int(header)
        except ValueError:
            return None, "bad_request"
        if length < 0:
            return None, "bad_request"
        if length > limit:
            return None, "too_large"
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > limit:
            return None, "too_large"
        chunks.append(bytes(chunk))
    return b"".join(chunks), None


def _hostname(value: str) -> str:
    """The host of a URL or a Host header, without scheme, port or case."""
    return (urllib.parse.urlsplit(value if "//" in value else f"//{value}").hostname or "").lower()


def origin_allowed(headers) -> bool:
    """Whether a browser request may come from the page that made it.

    Browsers send Origin on cross-site requests (and on WebSocket handshakes),
    and a page can't change it. Spooler's own page may sit on another port
    (the frontend dev server, or 8080 -> the old 8765 WebSocket port), so only
    the host is compared: with the Host header, with X-Forwarded-Host from a
    proxy that rewrites Host, and with any origin in WS_ALLOWED_ORIGINS. A
    client that sends no Origin is not a browser and is let through."""
    origin = (headers.get("origin") or "").strip()
    if not origin:
        return True
    allowed = {o.strip().rstrip("/").lower()
               for o in os.getenv("WS_ALLOWED_ORIGINS", "").split(",") if o.strip()}
    if origin.rstrip("/").lower() in allowed:
        return True
    host = _hostname(origin)
    hosts = {_hostname(headers.get("host") or "")}
    hosts |= {_hostname(h) for h in (headers.get("x-forwarded-host") or "").split(",")}
    return bool(host) and host in hosts


def ws_loop() -> asyncio.AbstractEventLoop | None:
    return _ws_loop


def set_ws_loop(loop) -> None:
    global _ws_loop
    _ws_loop = loop


#: The 2.5 payload defaults for values the canonical state now reports as null (#190).
#: The versionless `/api/printers` route keeps these through the #186 compatibility
#: window; canonical state (WebSocket, plugins, new clients) carries null.
_LEGACY_PRINTER_DEFAULTS = {
    "nozzle_temp": 0, "nozzle_target": 0,
    "bed_temp": 0, "bed_target": 0,
    "chamber_temp": 0, "chamber_target": 0,
    "fan_part": 0, "fan_aux": 0, "fan_chamber": 0,
    "layer": 0, "total_layer": 0, "time_remaining": 0,
    "time_total": 0, "speed_factor": 100,
    "filament_mm": 0, "filament_g": 0,
}


_LEGACY_STATUS_DEFAULTS = {
    "TempOfNozzle": 0, "TempTargetNozzle": 0,
    "TempOfHotbed": 0, "TempTargetHotbed": 0, "TempOfBox": 0,
    "SpeedFactor": 100,
}
_LEGACY_PRINTINFO_DEFAULTS = {
    "CurrentLayer": 0, "TotalLayer": 0, "CurrentTicks": 0, "TotalTicks": 0,
    "PrintTime": 0, "RemainTime": 0, "TotalExtrusion": 0, "Progress": 0,
    "PrintSpeedPct": 100,
}


def legacy_printer_payload(payload: dict) -> dict:
    """Translate canonical printer state back to the 2.5 versionless shape."""
    out = dict(payload)
    for key, default in _LEGACY_PRINTER_DEFAULTS.items():
        if out.get(key) is None:
            out[key] = default
    if out.get("phase") is None:
        out["phase"] = ""
    if out.get("gcode_pauses") is None:
        out["gcode_pauses"] = []
    status = out.get("status")
    if isinstance(status, dict):
        status = dict(status)
        for key, default in _LEGACY_STATUS_DEFAULTS.items():
            if key in status and status[key] is None:
                status[key] = default
        pi = status.get("PrintInfo")
        if isinstance(pi, dict):
            pi = dict(pi)
            for key, default in _LEGACY_PRINTINFO_DEFAULTS.items():
                if key in pi and pi[key] is None:
                    pi[key] = default
            status["PrintInfo"] = pi
        out["status"] = status
    return out


def broadcast_history_update(entry_id: str, printer_id: str | None, fields: dict) -> None:
    """Tell browsers that one finished print changed (reference, labels, verdict).

    Called from an HTTP request thread; a no-op before the WebSocket loop is set
    (startup, tests without one)."""
    loop = ws_loop()
    if loop is None:
        return
    asyncio.run_coroutine_threadsafe(
        state.broadcast_to_browsers({
            "type": "history_update", "id": entry_id,
            "printer_id": printer_id, "fields": fields,
        }), loop)
