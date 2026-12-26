"""
Klipper/Moonraker printer connection via Moonraker HTTP API.

The driver owns the Moonraker protocol: HTTP polling session, status
translation, reason hints, commands, file list/upload/delete and metadata
fetches. The core (printers/base.py) owns reconnect/backoff, the silence
watchdog, the state machine and the canonical browser payload.

Polls /printer/objects/query every 2 seconds — Moonraker supports WebSocket push
but HTTP polling is simpler and consistent with the Prusa implementation.
API key is optional (sent as X-Api-Key header if provided).
Default Moonraker port: 7125.
"""

import asyncio
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from printers.base import PrinterConnection
from printers.contract import (
    PrinterDriver, canonical_canvas, first_num, print_state_from_status_code,
    progress_percent, speed_factor, state_from_status_code,
)
from printers.protocol import decode_printinfo
from uploads import UploadError, forward_timeout, post_multipart_file

log = logging.getLogger(__name__)

POLL_INTERVAL = 2.0

# Moonraker /printer/objects/query fields we need
_QUERY_PATH = (
    "/printer/objects/query"
    "?print_stats&display_status&extruder&heater_bed&webhooks"
)

_STATE_MAP = {
    "standby":   0,
    "printing":  3,
    "paused":    6,
    "complete":  9,
    "error":     14,
    "cancelled": 8,
}


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _int(value):
    n = _number(value)
    return int(n) if n is not None else None


def categorize_moonraker_message(message: str) -> str:
    """Best-effort category guess from Klipper's own free-text print_stats
    message / webhooks state_message — NOT a fixed code table. Klipper's
    message text varies by firmware version and by the user's own macros
    (filament-runout alerts in particular are usually raised from a
    user-configured gcode_macro, so there's no single universal string).
    Only matches a couple of patterns Klipper's own built-in protections are
    known to use; anything else stays "unknown" rather than guessing. The
    original message text is always preserved regardless of this category.
    """
    text = (message or "").lower()
    if not text:
        return "unknown"
    if "filament" in text and ("runout" in text or "sensor" in text):
        return "filament_runout"
    if "heater" in text or "thermal" in text or "temperature" in text:
        return "thermal"
    return "unknown"


class MoonrakerDriver(PrinterDriver):
    type = "moonraker"
    capabilities = frozenset({"upload", "temp_nozzle", "temp_bed", "layer"})
    model_hints = ("klipper", "voron", "ratrig")
    access_code_label = "API key"
    access_code_required = False
    access_code_hint = "API key (optional)"
    # HTTP polling keeps the old fixed retry cadence.
    retry_backoff = False

    def __init__(self, config: dict, host=None) -> None:
        super().__init__(config, host)
        self.status: dict = {}
        self.attrs: dict = {}
        self._expected_filament_mm = 0.0
        self._expected_print_time_s = 0
        self._last_filename = ""
        self._print_stats_message = ""
        self._webhooks_state_message = ""
        self._tasks: set[asyncio.Task] = set()

    @property
    def _base(self) -> str:
        return f"http://{self.ip}:7125"

    # ── HTTP helpers ──────────────────────────────────────────────────────────

    def _request(self, method: str, path: str, body: dict | None = None):
        url = f"http://{self.ip}:7125{path}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        if self.access_code:
            req.add_header("X-Api-Key", self.access_code)
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                raw = r.read()
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as e:
            if e.code in (204, 205):
                return {}
            raise

    async def _req(self, method: str, path: str, body: dict | None = None):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._request, method, path, body)

    # ── Session ───────────────────────────────────────────────────────────────

    async def connect(self, host=None) -> None:
        if host is not None:
            self.host = host
        log.info(f"[Printer {self.name}] Connecting to Moonraker at {self._base} …")
        raw = await self._req("GET", _QUERY_PATH)
        self.host.connected()
        log.info(f"[Printer {self.name}] Connected!")
        await self._fetch_version()
        await self.host.broadcast()
        self._apply_status(raw.get("result", {}).get("status", {}))
        await self.host.update(self.translate_status())
        while True:
            await asyncio.sleep(POLL_INTERVAL)
            raw = await self._req("GET", _QUERY_PATH)
            self.host.mark_seen()
            self._apply_status(raw.get("result", {}).get("status", {}))
            await self.host.update(self.translate_status())

    async def close(self) -> None:
        tasks = list(self._tasks)
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _fetch_version(self) -> None:
        """Klipper's own version from /printer/info (software_version). Not yet
        confirmed against a real Moonraker host; any failure just leaves the
        version unknown."""
        try:
            info = await self._req("GET", "/printer/info")
            version = ((info or {}).get("result") or {}).get("software_version")
            if version:
                self.attrs = {**(self.attrs or {}), "FirmwareVersion": str(version)}
                if self.host is not None:
                    self.host.update_metadata(attrs=dict(self.attrs))
        except Exception as e:
            log.warning(f"[Printer {self.name}] Could not read the Klipper version: {type(e).__name__}")

    # ── Status mapping ────────────────────────────────────────────────────────

    def _apply_status(self, status: dict) -> None:
        ps  = status.get("print_stats") or {}
        # print_stats.info.{current_layer,total_layer} only exist once the gcode
        # itself calls SET_PRINT_STATS_INFO (most slicers' Klipper flavor does
        # this automatically); absent that, both stay 0 and the frontend shows
        # no layer count at all rather than a misleading "Layer 0".
        pi  = ps.get("info") or {}
        ds  = status.get("display_status") or {}
        ext = status.get("extruder") or {}
        bed = status.get("heater_bed") or {}
        wh  = status.get("webhooks") or {}

        raw_state   = ps.get("state") or "standby"
        status_code = _STATE_MAP.get(raw_state, 0)

        self._print_stats_message    = ps.get("message") or ""
        self._webhooks_state_message = wh.get("state_message") or ""

        filename       = ps.get("filename") or ""
        print_duration = _number(ps.get("print_duration"))
        filament_mm    = _number(ps.get("filament_used"))
        progress_raw   = _number(ds.get("progress"))
        progress       = (progress_raw if progress_raw is not None else 0.0) * 100.0

        # Fetch file metadata when a new print starts
        if filename and filename != self._last_filename and status_code in (3, 6):
            self._last_filename = filename
            self._expected_filament_mm = 0.0
            self._expected_print_time_s = 0
            try:
                loop = asyncio.get_running_loop()
                task = loop.create_task(self._fetch_file_metadata(filename))
            except RuntimeError:
                pass
            else:
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

        # Estimate remaining time from metadata + progress
        remaining = None
        if self._expected_print_time_s > 0 and progress > 0:
            remaining = max(0, round(self._expected_print_time_s * (1.0 - progress / 100.0)))

        if status_code == 0:
            filament_mm    = 0.0
            remaining      = 0
            print_duration = 0.0

        self.status = {
            "PrintInfo": {
                "Status":         status_code,
                "CurrentLayer":   _int(pi.get("current_layer")),
                "TotalLayer":     _int(pi.get("total_layer")),
                "CurrentTicks":   round(progress),
                "TotalTicks":     100,
                "PrintTime":      round(print_duration) if print_duration is not None else None,
                "RemainTime":     remaining,
                "TotalExtrusion": filament_mm,
                "Filename":       filename,
            },
            "TempOfNozzle":     _number(ext.get("temperature")),
            "TempTargetNozzle": _number(ext.get("target")),
            "TempOfHotbed":     _number(bed.get("temperature")),
            "TempTargetHotbed": _number(bed.get("target")),
            "SpeedFactor":      None,
        }

    def decoded_printinfo(self, status: dict | None = None) -> dict:
        st = self.status if status is None else status
        raw = st.get("PrintInfo") if isinstance(st, dict) else {}
        return decode_printinfo(raw) if isinstance(raw, dict) else {}

    def reason_hint(self) -> dict | None:
        msg = self._print_stats_message or self._webhooks_state_message
        if not msg:
            return None
        return {
            "message":  msg,
            "category": categorize_moonraker_message(msg),
            "raw": {
                "print_stats_message":    self._print_stats_message,
                "webhooks_state_message": self._webhooks_state_message,
            },
        }

    def _protocol_reason_hint(self) -> dict | None:
        return self.reason_hint()

    def translate_status(self, status: dict | None = None, attrs: dict | None = None,
                         connected: bool | None = None) -> dict:
        st = self.status if status is None else status
        if not isinstance(st, dict):
            st = {}
        at = self.attrs if attrs is None else attrs
        if not isinstance(at, dict):
            at = {}
        if connected is None:
            printer = getattr(self.host, "printer", None)
            connected = bool(getattr(printer, "connected", True))
        raw_pi = st.get("PrintInfo")
        pi = decode_printinfo(raw_pi) if isinstance(raw_pi, dict) else {}
        raw_status = {**st, "PrintInfo": pi} if "PrintInfo" in st else dict(st)
        code = pi.get("Status")
        fans_raw = st.get("FanSpeed")
        if not isinstance(fans_raw, dict):
            fans_raw = {}
        firmware = at.get("FirmwareVersion")
        return {
            "state": state_from_status_code(code),
            "print_state": print_state_from_status_code(code),
            "phase": None,
            "print": {
                "filename": pi.get("Filename") or None,
                "progress": progress_percent(pi),
                "layer": first_num(pi, "CurrentLayer"),
                "total_layer": first_num(pi, "TotalLayer"),
                "time_elapsed_s": first_num(pi, "PrintTime"),
                "time_remaining_s": first_num(pi, "RemainTime"),
                "time_total_s": first_num(pi, "TotalTicks"),
                "filament_mm": first_num(pi, "TotalExtrusion"),
            },
            "temps": {
                "nozzle": first_num(st, "TempOfNozzle", "NozzleTemp"),
                "nozzle_target": first_num(st, "TempTargetNozzle", "NozzleTempTarget"),
                "bed": first_num(st, "TempOfHotbed", "BedTemp"),
                "bed_target": first_num(st, "TempTargetHotbed", "BedTempTarget"),
                "chamber": first_num(st, "TempOfBox", "ChamberTemp"),
                "chamber_target": first_num(st, "TempTargetBox"),
            },
            "fans": {
                "part": first_num(fans_raw, "part"),
                "aux": first_num(fans_raw, "aux"),
                "chamber": first_num(fans_raw, "chamber"),
            },
            "speed_factor": speed_factor(st, pi),
            "canvas": canonical_canvas(st.get("canvas_info")),
            "reason": self.reason_hint(),
            "firmware_version": str(firmware) if firmware else None,
            "camera_url": None,
            "camera_connected": None,
            "attrs": dict(at),
            "raw_status": raw_status,
            "levelling": bool(connected and code in self.levelling_statuses),
        }

    async def _fetch_file_metadata(self, filename: str) -> None:
        try:
            path = f"/server/files/metadata?filename={urllib.parse.quote(filename)}"
            raw  = await self._req("GET", path)
            result = raw.get("result") or {}
            ft = result.get("filament_total")
            if ft:
                self._expected_filament_mm = float(ft)
            pt = result.get("estimated_time")
            if pt:
                self._expected_print_time_s = int(pt)
            if self._expected_filament_mm or self._expected_print_time_s:
                log.info(f"[Printer {self.name}] File metadata: "
                      f"{self._expected_filament_mm:.0f}mm / {self._expected_print_time_s}s")
        except Exception:
            pass

    # ── Commands ───────────────────────────────────────────────────────────────

    async def pause(self) -> bool:
        try:
            await self._req("POST", "/printer/print/pause")
            return True
        except Exception as e:
            log.warning(f"[Printer {self.name}] Command failed: {e}")
            return False

    async def resume(self) -> bool:
        try:
            await self._req("POST", "/printer/print/resume")
            return True
        except Exception as e:
            log.warning(f"[Printer {self.name}] Command failed: {e}")
            return False

    async def stop(self) -> bool:
        try:
            await self._req("POST", "/printer/print/cancel")
            return True
        except Exception as e:
            log.warning(f"[Printer {self.name}] Command failed: {e}")
            return False

    # ── File operations ────────────────────────────────────────────────────────

    async def request_file_list(self) -> bool:
        try:
            raw   = await self._req("GET", "/server/files/list")
            files = self._parse_files(raw.get("result") or [])
            await self.host.file_list(files)
            return True
        except Exception as e:
            await self.host.file_list([], error=f"Could not load files: {e}")
            return False

    def _parse_files(self, items) -> list:
        if not isinstance(items, list):
            return []
        result = []
        for f in items:
            if not isinstance(f, dict):
                continue
            name = f.get("path") or f.get("filename") or f.get("name") or ""
            if not name or not name.lower().endswith((".gcode", ".gco", ".g")):
                continue
            result.append({
                "name":       name,
                "path":       name,
                "size":       f.get("size") or 0,
                "is_dir":     False,
                "print_time": None,
                "layers":     None,
                "filament_g": None,
            })
        return result

    async def upload_file(self, local_path, remote_name: str, start_after: bool = False) -> bool:
        size = local_path.stat().st_size
        loop = asyncio.get_running_loop()
        fields = {"root": "gcodes"}
        if start_after:
            fields["print"] = "true"
        headers = {"X-Api-Key": self.access_code} if self.access_code else {}

        def _send():
            return post_multipart_file(self.ip, 7125, "/server/files/upload", fields, "file",
                                       remote_name, local_path, headers=headers,
                                       timeout=forward_timeout(size))
        try:
            status, body = await loop.run_in_executor(None, _send)
        except OSError as e:
            raise UploadError(f"Could not reach the printer: {e}") from e
        if status not in (200, 201):
            raise UploadError(f"Moonraker rejected the upload (HTTP {status}): "
                              f"{body.decode('utf-8', errors='replace')[:300]}")
        return True

    async def start_file(self, filename: str, print_opts: dict | None = None) -> bool:
        name = filename.lstrip("/")
        try:
            path = f"/printer/print/start?filename={urllib.parse.quote(name)}"
            await self._req("POST", path)
            return True
        except Exception as e:
            log.warning(f"[Printer {self.name}] Start print failed: {e}")
            return False

    async def delete_file(self, filename: str) -> bool:
        name = filename.lstrip("/")
        try:
            await self._req("DELETE", f"/server/files/gcodes/{urllib.parse.quote(name)}")
            return True
        except Exception as e:
            log.warning(f"[Printer {self.name}] Delete failed: {e}")
            return False

    async def delete_files(self, names: list[str]) -> bool:
        if not names:
            return False
        results = [await self.delete_file(name) for name in names]
        return all(results)


class MoonrakerConnection(PrinterConnection):
    """Core printer configured with the first-party Moonraker driver.

    Kept as the public class for existing callers and tests; the protocol lives
    in MoonrakerDriver."""

    driver_cls = MoonrakerDriver
    capabilities = MoonrakerDriver.capabilities
    limits = MoonrakerDriver.limits
    controls_verified = MoonrakerDriver.controls_verified
    estimated_filament = MoonrakerDriver.estimated_filament
    tray_slots = MoonrakerDriver.tray_slots
    silence_timeout_s = MoonrakerDriver.silence_timeout_s
    # HTTP polling keeps the old fixed retry cadence.
    retry_backoff = False

    def __init__(self, printer_id: str, ip: str, name: str,
                 mainboard_id: str = "", access_code: str = "") -> None:
        super().__init__(printer_id, ip, name, mainboard_id,
                         printer_type="moonraker", access_code=access_code)

    def __getattr__(self, name: str):
        driver = self.__dict__.get("driver")
        if driver is not None and not name.startswith("__"):
            return getattr(driver, name)
        raise AttributeError(name)

    def __setattr__(self, name: str, value) -> None:
        driver = self.__dict__.get("driver")
        if driver is not None and name in _MOONRAKER_DRIVER_ATTRS:
            setattr(driver, name, value)
            return
        object.__setattr__(self, name, value)

    def _apply_status(self, status: dict) -> None:
        self.driver._apply_status(status)
        self.status = self.driver.status
        self.attrs = self.driver.attrs
        self._snapshot = None

    async def _fetch_version(self) -> None:
        await self.driver._fetch_version()
        self.attrs = self.driver.attrs
        self._snapshot = None
        self._note_firmware()

    def _protocol_reason_hint(self) -> dict | None:
        return self.driver.reason_hint()


_MOONRAKER_DRIVER_ATTRS = frozenset({
    "_req", "_expected_filament_mm", "_expected_print_time_s",
    "_last_filename", "_print_stats_message", "_webhooks_state_message",
})
