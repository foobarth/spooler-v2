"""
Prusa printer connection via PrusaLink HTTP API (v1).

The driver owns the PrusaLink protocol: HTTP polling session, status
translation, commands and file list/upload/delete. The core
(printers/base.py) owns reconnect/backoff, the silence watchdog, the state
machine and the canonical browser payload.

Authenticates with X-Api-Key header (the API key set in PrusaLink settings).
Polls /api/v1/status and /api/v1/job every 2 seconds — PrusaLink has no push.
"""

import asyncio
import json
import logging
import math
import urllib.error
import urllib.parse
import urllib.request

from printers.base import PrinterConnection
from printers.contract import (
    PrinterDriver, canonical_canvas, first_num, print_state_from_status_code,
    progress_percent, speed_factor, state_from_status_code,
)
from printers.protocol import decode_printinfo
from uploads import UploadError, forward_timeout, put_file

log = logging.getLogger(__name__)

POLL_INTERVAL = 2.0

_STATE_MAP = {
    "IDLE":      0,
    "PRINTING":  3,
    "PAUSED":    6,
    "FINISHED":  9,
    "STOPPED":   8,
    "ERROR":     14,
    "ATTENTION": 7,
    "BUSY":      1,
}


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _float(value):
    n = _number(value)
    return float(n) if n is not None else None


def _int(value):
    n = _number(value)
    return int(n) if n is not None else None


class PrusaDriver(PrinterDriver):
    type = "prusa"
    capabilities = frozenset({"upload", "temp_nozzle", "temp_bed"})
    model_hints = ("prusa",)
    access_code_label = "API key"
    access_code_required = True
    access_code_hint = "API key from PrusaLink settings"

    def __init__(self, config: dict, host=None) -> None:
        super().__init__(config, host)
        self.status: dict = {}
        self.attrs: dict = {}
        self._expected_filament_g = 0.0
        self._last_filename = ""
        self._tasks: set[asyncio.Task] = set()

    @property
    def _base(self) -> str:
        return f"http://{self.ip}"

    # ── HTTP helpers ──────────────────────────────────────────────────────────

    def _request(self, method: str, path: str, body: dict | None = None):
        url  = f"http://{self.ip}{path}"
        data = json.dumps(body).encode() if body is not None else None
        req  = urllib.request.Request(url, data=data, method=method)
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
        log.info(f"[Printer {self.name}] Connecting to PrusaLink at {self._base} …")
        status_data, job_data = await asyncio.gather(
            self._req("GET", "/api/v1/status"),
            self._safe_job(),
        )
        self.host.connected()
        log.info(f"[Printer {self.name}] Connected!")
        await self._fetch_version()
        await self.host.broadcast()
        self._apply_status(status_data, job_data)
        await self.host.update(self.translate_status())
        while True:
            await asyncio.sleep(POLL_INTERVAL)
            status_data, job_data = await asyncio.gather(
                self._req("GET", "/api/v1/status"),
                self._safe_job(),
            )
            self.host.mark_seen()
            self._apply_status(status_data, job_data)
            await self.host.update(self.translate_status())

    async def close(self) -> None:
        tasks = list(self._tasks)
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _fetch_version(self) -> None:
        """Firmware from PrusaLink's /api/v1/info ("firmware"). Not yet confirmed
        against a real printer; any failure just leaves the version unknown."""
        try:
            info = await self._req("GET", "/api/v1/info")
            version = (info or {}).get("firmware")
            if version:
                self.attrs = {**(self.attrs or {}), "FirmwareVersion": str(version)}
                if self.host is not None:
                    self.host.update_metadata(attrs=dict(self.attrs))
        except Exception as e:
            log.warning(f"[Printer {self.name}] Could not read the firmware version: {type(e).__name__}")

    async def _safe_job(self) -> dict:
        try:
            return await self._req("GET", "/api/v1/job")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return {}  # no job in progress
            raise

    # ── Status mapping ────────────────────────────────────────────────────────

    def _apply_status(self, status_data: dict, job_data: dict) -> None:
        printer = status_data.get("printer") or {}
        raw_state = (printer.get("state") or job_data.get("state") or "IDLE").upper()
        status_code = _STATE_MAP.get(raw_state, 0)

        job_file    = job_data.get("file") or {}
        filename    = job_file.get("name") or job_file.get("display_name") or ""
        time_print  = _number(job_data.get("time_printing"))
        time_remain = _number(job_data.get("time_remaining"))
        progress    = _number(job_data.get("progress"))

        # Fetch filament estimate from file when a new print starts
        if filename and filename != self._last_filename and status_code in (1, 3, 7):
            self._last_filename       = filename
            self._expected_filament_g = 0.0
            try:
                loop = asyncio.get_running_loop()
                task = loop.create_task(self._fetch_file_filament(filename))
            except RuntimeError:
                pass
            else:
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

        filament_mm = None
        if self._expected_filament_g > 0 and progress is not None:
            density     = self._estimate_density()
            expected_mm = self._expected_filament_g * 10.0 / (math.pi * 0.0875 ** 2 * density)
            filament_mm = (progress / 100.0) * expected_mm

        if status_code == 0:
            time_print  = 0
            time_remain = 0
            filament_mm = 0.0

        self.status = {
            "PrintInfo": {
                "Status":         status_code,
                "CurrentLayer":   None,
                "TotalLayer":     None,
                "CurrentTicks":   round(progress) if progress is not None else None,
                "TotalTicks":     100,
                "PrintTime":      round(time_print) if time_print is not None else None,
                "RemainTime":     round(time_remain) if time_remain is not None else None,
                "TotalExtrusion": filament_mm,
                "Filename":       filename,
            },
            "TempOfNozzle":     _float(printer.get("temp_nozzle")),
            "TempTargetNozzle": _float(printer.get("target_nozzle")),
            "TempOfHotbed":     _float(printer.get("temp_bed")),
            "TempTargetHotbed": _float(printer.get("target_bed")),
            "SpeedFactor":      _int(printer.get("speed")),
        }

    def _estimate_density(self) -> float:
        printer = getattr(self.host, "printer", None)
        return getattr(printer, "filament_density", None) or 1.24

    async def _fetch_file_filament(self, filename: str) -> None:
        try:
            for storage in ("usb", "local"):
                try:
                    meta = await self._req("GET", f"/api/v1/files/{storage}/{filename}")
                    fg = meta.get("filament") or meta.get("gcodeAnalysis", {}).get("filament")
                    if fg:
                        # PrusaLink may return filament in cm³; approximate to grams (PLA ~1.24)
                        vol = fg.get("volume") or fg.get("total", {}).get("volume")
                        wt  = fg.get("weight") or fg.get("total", {}).get("weight")
                        if wt:
                            self._expected_filament_g = float(wt)
                            log.info(f"[Printer {self.name}] Expected filament: {wt}g")
                            return
                        if vol:
                            self._expected_filament_g = float(vol) * self._estimate_density()
                            return
                except urllib.error.HTTPError:
                    continue
        except Exception:
            pass

    def decoded_printinfo(self, status: dict | None = None) -> dict:
        st = self.status if status is None else status
        raw = st.get("PrintInfo") if isinstance(st, dict) else {}
        return decode_printinfo(raw) if isinstance(raw, dict) else {}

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
            "reason": None,
            "firmware_version": str(firmware) if firmware else None,
            "camera_url": None,
            "camera_connected": None,
            "attrs": dict(at),
            "raw_status": raw_status,
            "levelling": bool(connected and code in self.levelling_statuses),
        }

    # ── Commands ───────────────────────────────────────────────────────────────

    async def pause(self) -> bool:
        return await self._job_action("pause")

    async def resume(self) -> bool:
        return await self._job_action("resume")

    async def stop(self) -> bool:
        return await self._job_delete()

    async def _job_action(self, action: str) -> bool:
        try:
            await self._req("PUT", "/api/v1/job", {"action": action})
            return True
        except Exception as e:
            log.warning(f"[Printer {self.name}] Job '{action}' failed: {e}")
            return False

    async def _job_delete(self) -> bool:
        try:
            await self._req("DELETE", "/api/v1/job")
            return True
        except Exception as e:
            log.warning(f"[Printer {self.name}] Stop failed: {e}")
            return False

    # ── File operations ────────────────────────────────────────────────────────

    async def request_file_list(self) -> bool:
        try:
            raw   = await self._req("GET", "/api/v1/files/usb")
            files = self._parse_files(raw)
            await self.host.file_list(files)
            return True
        except Exception as e:
            await self.host.file_list([], error=f"Could not load files: {e}")
            return False

    def _parse_files(self, raw) -> list:
        if isinstance(raw, dict):
            items = raw.get("files") or raw.get("children") or []
        elif isinstance(raw, list):
            items = raw
        else:
            return []
        result = []
        for f in items:
            if not isinstance(f, dict):
                continue
            name = f.get("name") or f.get("display_name") or ""
            if not name:
                continue
            path    = f.get("path") or f"/usb/{name}"
            is_dir  = f.get("type") in ("FOLDER", "folder") or isinstance(f.get("children"), list)
            result.append({
                "name":        name,
                "path":        path,
                "size":        f.get("size") or 0,
                "is_dir":      is_dir,
                "print_time":  None,
                "layers":      None,
                "filament_g":  None,
            })
            if is_dir and isinstance(f.get("children"), list):
                result.extend(self._parse_files(f["children"]))
        return result

    async def upload_file(self, local_path, remote_name: str, start_after: bool = False) -> bool:
        # PrusaLink v1: PUT /api/v1/files/{storage}/{path}. Not yet verified
        # against a real printer.
        size = local_path.stat().st_size
        loop = asyncio.get_running_loop()
        headers = {"Overwrite": "?1", "Print-After-Upload": "?1" if start_after else "?0"}
        if self.access_code:
            headers["X-Api-Key"] = self.access_code

        def _send():
            return put_file(self.ip, 80, f"/api/v1/files/usb/{urllib.parse.quote(remote_name)}",
                            local_path, headers=headers, timeout=forward_timeout(size))
        try:
            status, body = await loop.run_in_executor(None, _send)
        except OSError as e:
            raise UploadError(f"Could not reach the printer: {e}") from e
        if status not in (200, 201):
            raise UploadError(f"PrusaLink rejected the upload (HTTP {status}): "
                              f"{body.decode('utf-8', errors='replace')[:300]}")
        return True

    async def start_file(self, filename: str, print_opts: dict | None = None) -> bool:
        name = filename.lstrip("/").removeprefix("usb/").removeprefix("local/")
        for storage in ("usb", "local"):
            try:
                await self._req("POST", f"/api/v1/files/{storage}/{name}", {"command": "print"})
                return True
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    continue
                log.warning(f"[Printer {self.name}] Start print error {e.code}: {e}")
                return False
            except Exception as e:
                log.warning(f"[Printer {self.name}] Start print failed: {e}")
                return False
        log.info(f"[Printer {self.name}] File not found for print: {filename}")
        return False

    async def delete_file(self, filename: str) -> bool:
        name = filename.lstrip("/").removeprefix("usb/").removeprefix("local/")
        for storage in ("usb", "local"):
            try:
                await self._req("DELETE", f"/api/v1/files/{storage}/{name}")
                return True
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    continue
                log.warning(f"[Printer {self.name}] Delete error {e.code}: {e}")
                return False
        log.info(f"[Printer {self.name}] File not found for delete: {filename}")
        return False

    async def delete_files(self, names: list[str]) -> bool:
        if not names:
            return False
        results = [await self.delete_file(name) for name in names]
        return all(results)


class PrusaConnection(PrinterConnection):
    """Core printer configured with the first-party Prusa driver.

    Kept as the public class for existing callers and tests; the protocol lives
    in PrusaDriver."""

    driver_cls = PrusaDriver
    capabilities = PrusaDriver.capabilities
    limits = PrusaDriver.limits
    controls_verified = PrusaDriver.controls_verified
    estimated_filament = PrusaDriver.estimated_filament
    tray_slots = PrusaDriver.tray_slots
    silence_timeout_s = PrusaDriver.silence_timeout_s
    # HTTP polling keeps the old fixed retry cadence.
    retry_backoff = False

    def __init__(self, printer_id: str, ip: str, name: str,
                 mainboard_id: str = "", access_code: str = "") -> None:
        super().__init__(printer_id, ip, name, mainboard_id,
                         printer_type="prusa", access_code=access_code)

    def __getattr__(self, name: str):
        driver = self.__dict__.get("driver")
        if driver is not None and not name.startswith("__"):
            return getattr(driver, name)
        raise AttributeError(name)

    def __setattr__(self, name: str, value) -> None:
        driver = self.__dict__.get("driver")
        if driver is not None and name in _PRUSA_DRIVER_ATTRS:
            setattr(driver, name, value)
            return
        object.__setattr__(self, name, value)

    def _apply_status(self, status_data: dict, job_data: dict) -> None:
        self.driver._apply_status(status_data, job_data)
        self.status = self.driver.status
        self.attrs = self.driver.attrs
        self._snapshot = None

    async def _fetch_version(self) -> None:
        await self.driver._fetch_version()
        self.attrs = self.driver.attrs
        self._snapshot = None
        self._note_firmware()


_PRUSA_DRIVER_ATTRS = frozenset({
    "_req", "_expected_filament_g", "_last_filename",
})
