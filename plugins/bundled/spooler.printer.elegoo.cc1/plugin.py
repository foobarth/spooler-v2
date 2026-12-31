"""
Elegoo Centauri Carbon 1 (CC1) driver via WebSocket (SDCP protocol).

The driver owns the CC1 protocol: WebSocket transport, status translation,
phase/reason hints, commands, file list/upload/delete and the status poll.
The core (printers/base.py) owns reconnect/backoff, the silence watchdog, the
state machine and the canonical browser payload.

This is a bundled driver plugin: it imports only the standard library, the
``websockets`` runtime and the public ``spooler_plugin`` SDK.
"""

import asyncio
import http.client
import json
import logging
import re
import socket
import time
import urllib.parse
from typing import Any

from spooler_plugin import (
    CC1_UPLOAD_CHUNK, CMD_ATTRS, CMD_CAMERA, CMD_CANVAS, CMD_DELETE_FILES,
    CMD_HOME_AXIS, CMD_LIGHT, CMD_LIST_FILES, CMD_MOVE_AXIS, CMD_PAUSE,
    CMD_RESUME, CMD_SET_STATUS, CMD_START, CMD_STATUS, CMD_STOP, PrinterDriver,
    UploadError, canonical_canvas, decode_printinfo, first_num, forward_timeout,
    make_msg, post_multipart_chunked, print_state_from_status_code,
    progress_percent, speed_factor, state_from_status_code,
)

log = logging.getLogger(__name__)

try:
    from websockets.asyncio.client import connect as ws_connect
except ImportError:     # websockets < 13 legacy layout
    from websockets.client import connect as ws_connect  # type: ignore[attr-defined, no-redef]

PRINTER_PORT = 3030
DISCOVERY_PORT = 3000


def _discover_udp(timeout: float = 3.0) -> list[dict]:
    """Send the CC1 UDP discovery broadcast and collect the printer replies."""
    found: list[dict] = []
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(timeout)
        sock.bind(("", 0))
        sock.sendto(b"M99999", ("<broadcast>", DISCOVERY_PORT))
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
                try:
                    info = json.loads(data.decode("utf-8"))
                except Exception:
                    continue
                if isinstance(info, dict):
                    info["_ip"] = addr[0]
                    found.append(info)
            except TimeoutError:
                break
    except Exception as e:
        log.warning(f"[CC1 Discovery] Error: {e}")
    finally:
        if sock:
            try:
                sock.close()
            except Exception:
                pass
    return found

# What a busy CC1 is doing, from Elegoo's SDK enums. 20 = leveling was seen on a
# real CC1 (2026-10-07: PrintInfo.Status 20 with nozzle 140 and bed 60 already at
# target while the printer was leveling); the SDK-derived labels for 15, 16 and 19
# are not verified and disagree with printers/base.py's comments. PrintInfo.Status first
# (a print's own steps), then the machine-level CurrentStatus mode.
_PHASE_BY_PRINT_STATUS = {
    1: "Homing", 10: "Checking file", 11: "Checking printer", 15: "Leveling",
    16: "Heating", 17: "Resonance test", 18: "Starting print", 19: "Leveling",
    20: "Leveling", 21: "Homing", 22: "Resonance test",
    23: "Loading filament", 24: "Unloading filament",
    25: "Filament unload problem", 26: "Filament unload paused",
}
_PHASE_BY_MACHINE_MODE = {
    4: "Self-check", 5: "Leveling", 6: "Resonance test", 7: "Busy",
    8: "Checking file", 9: "Homing", 10: "Unloading filament", 11: "PID calibration",
}
# Rejected-command reasons (Data.Ack), from Elegoo's SDK; 0 means accepted.
_ACK_MESSAGES = {
    1: "the printer is busy or refused the command",
    2: "the file wasn't found on the printer",
    3: "the file failed the printer's MD5 check",
    4: "the printer couldn't read the file",
    5: "the file's format or resolution doesn't match the printer",
    6: "the file is for a different printer model",
}
# Starting a just-uploaded file: retries while the printer still says "file not found".
START_RETRIES     = 5
START_RETRY_DELAY = 2.0
START_ACK_TIMEOUT = 5.0
# Liveness. A power cut sends no FIN and WebSocket pings are off (the firmware
# ignores them), so the socket alone kept a powered-off CC1 "connected" for
# about 16 minutes, until the kernel gave up retransmitting. The printer answers
# the status request, so silence is the honest test: two missed answers and a
# bit of margin means it is gone. The core's watchdog enforces this.
POLL_INTERVAL_S  = 5
STATUS_EVERY_S   = 20
STATUS_SILENCE_S = 45
_CMD_NAMES = {128: "Start print", 129: "Pause", 130: "Stop", 131: "Resume"}

_TIME_RE = re.compile(r'_(?:(\d+)h)?(\d+)m(?:(\d+)s)?\.[^.]+$')

# Codes the original Centauri Carbon (CC1) shows on its own screen, from
# Elegoo's open-source CC1 firmware (github.com/elegooofficial/CentauriCarbon,
# firmware/app/e100/app_top.cpp for the code and
# firmware/resources/e100/translation.csv for the English text — quoted or
# condensed, not invented; GPL-3.0, compatible with this project's AGPL-3.0).
# Bundled here so the plugin owns its descriptor metadata without importing
# Spooler core modules. Only 402 is CC1-only: CC1 splits the accelerometer
# fault per axis (401 X / 402 Y) where CC2 has a single 401.
_CC1_ERROR_CODES = {
    101: {"category": "thermal", "message": "The heated bed didn't heat up as expected."},
    102: {"category": "thermal", "message": "Anomaly in reading the heated bed NTC.",
          "action": "Check the heated bed NTC and its wiring."},
    103: {"category": "thermal", "message": "The printhead didn't heat up as expected."},
    104: {"category": "thermal", "message": "Anomaly in reading the printhead NTC.",
          "action": "Check the printhead NTC and its wiring."},
    302: {"category": "motion",  "message": "X-axis returning to home failed (abnormal motor or limit switch).",
          "action": "Check the X-axis motor, limit switch and wiring."},
    303: {"category": "motion",  "message": "Y-axis returning to home failed (abnormal motor or limit switch).",
          "action": "Check the Y-axis motor, limit switch and wiring."},
    304: {"category": "motion",  "message": "Z-axis returning to home failed (abnormal motor).",
          "action": "Check the Z-axis motor and its wiring."},
    401: {"category": "sensor",  "message": "Accelerometer chip error (X axis)."},
    402: {"category": "sensor",  "message": "Accelerometer chip error (Y axis)."},
    502: {"category": "leveling", "message": "Abnormal leveling sensor.",
          "action": "Check the leveling sensor and its wiring."},
    701: {"category": "fan",     "message": "Abnormal mainboard fan.",
          "action": "Check the mainboard fan and its wiring."},
    702: {"category": "fan",     "message": "Abnormal heat break cooling fan.",
          "action": "Check the heat break cooling fan and its wiring."},
    703: {"category": "fan",     "message": "Abnormal model fan.",
          "action": "Check the model fan and its wiring."},
}


def _parse_print_time(filename: str) -> int | None:
    """Extract estimated print time in seconds from Elegoo slicer filename."""
    m = _TIME_RE.search(filename)
    if m:
        h    = int(m.group(1) or 0)
        mins = int(m.group(2))
        secs = int(m.group(3) or 0)
        total = h * 3600 + mins * 60 + secs
        return total if total > 0 else None
    return None


# Spooler fan name -> SDCP CurrentFanSpeed / TargetFanSpeed key (both in %).
_FAN_KEYS = {"part": "ModelFan", "aux": "AuxiliaryFan", "chamber": "BoxFan"}


def _fan_percents(fans) -> dict:
    if not isinstance(fans, dict):
        return {}
    out = {}
    for name, key in _FAN_KEYS.items():
        v = fans.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out[name] = round(max(0, min(100, v)))
    return out


def _num_or_none(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _decoded_pi(raw_pi) -> dict:
    pi = decode_printinfo(raw_pi) if isinstance(raw_pi, dict) else {}
    if not pi.get("PrintTime"):
        ct = first_num(pi, "CurrentTicks")
        tt = first_num(pi, "TotalTicks")
        if ct is not None and tt is not None:
            pi["PrintTime"] = ct
            pi["RemainTime"] = max(0, tt - ct)
    return pi


def _busy_between_prints(status: dict) -> bool:
    arr = status.get("CurrentStatus") if isinstance(status, dict) else None
    if not isinstance(arr, list) or not arr:
        return False
    mode = arr[1] if arr[0] == 2 and len(arr) > 1 else arr[0]
    return mode in (4, 5, 6, 7, 8, 9, 10, 11)


def _phase_for(status: dict, pi: dict) -> str:
    label = _PHASE_BY_PRINT_STATUS.get(pi.get("Status"), "")  # type: ignore[arg-type]
    if not label and pi.get("Status") in (0, None):
        arr = status.get("CurrentStatus") if isinstance(status, dict) else None
        if isinstance(arr, list) and arr:
            mode = arr[1] if arr[0] == 2 and len(arr) > 1 else arr[0]
            label = _PHASE_BY_MACHINE_MODE.get(mode, "")
    return label


class CC1Driver(PrinterDriver):
    type = "cc1"
    label = "CC1 – Centauri Carbon 1 (WebSocket/SDCP)"
    manufacturer = "Elegoo"
    model = "Centauri Carbon (CC1)"
    # PrintInfo.Status 20 was seen on a real CC1 while it levelled (2026-10-07, with
    # nozzle 140 and bed 60 already at target; see _PHASE_BY_PRINT_STATUS). Elegoo's
    # SDK also names 15 and 19 levelling; unverified on a printer, so not counted (#325).
    levelling_statuses = frozenset({20})
    LEVELLING_STATUSES = levelling_statuses
    estimated_filament = False
    # Advanced control over SDCP: the commands the printer's own web page
    # (port 80) sends -- 403 for temperatures and fans, 401 to jog, 402 to home.
    # Leveling, PID and the resonance test exist in the firmware but have no
    # SDCP command. Limits are assumed (printer.cfg allows more).
    capabilities = frozenset({"temp_nozzle", "temp_bed", "temp_chamber",
                              "fan_part", "fan_aux", "fan_chamber",
                              "set_temp_nozzle", "set_temp_bed",
                              "set_fan_part", "set_fan_aux", "set_fan_chamber",
                              "move", "home", "home_axes", "upload", "light", "layer",
                              "print_options", "thumbnail"})
    tray_slots = 4
    limits = {"nozzle": {"max": 300, "assumed": True}, "bed": {"max": 100, "assumed": True}}
    silence_timeout_s = STATUS_SILENCE_S
    model_hints = ("centauri carbon",)
    access_code_label = None
    access_code_required = False
    access_code_hint = None
    # Slice 1 keeps the old 5 s retry cadence for the CC1.
    retry_backoff = False
    # Hardware claims bundled with the plugin (same data as the core driver's
    # former registration): tested firmware and the CC1 screen error table.
    firmware_tested = ("V0.4.0-o", "V1.4.49")
    firmware_notes = {
        "V0.4.0-o": "OpenCentauri patched firmware",
        "V1.4.49": "OpenCentauri firmware; status, files, camera and advanced control (temperatures) tested 2026-11",
    }
    error_codes = tuple({"code": code, **info}
                        for code, info in sorted(_CC1_ERROR_CODES.items()))

    def __init__(self, config: dict, host=None) -> None:
        super().__init__(config, host)
        self.ws: Any = None
        self.status: dict = {}
        self.attrs: dict = {}
        self.phase: str = ""
        self.camera_url: str | None = None
        self.camera_connected: bool | None = None
        self._cached_filename = ""
        self._warned_slots = False
        self._start_ack: asyncio.Future | None = None
        self._poll_task: asyncio.Task | None = None

    # ── Translation ───────────────────────────────────────────────────────────

    def decoded_printinfo(self, status: dict | None = None) -> dict:
        st = self.status if status is None else status
        raw = st.get("PrintInfo") if isinstance(st, dict) else {}
        return _decoded_pi(raw)

    def _update_phase(self, status: dict | None = None) -> None:
        st = self.status if status is None else status
        if not isinstance(st, dict):
            st = {}
        pi = _decoded_pi(st.get("PrintInfo"))
        self.phase = _phase_for(st, pi)

    def reason_hint(self, status: dict | None = None) -> dict | None:
        # Nothing in Elegoo's SDK or the SDCP spec tells us where (or whether)
        # CC1 reports the codes its screen shows (101, 304, ...; see the
        # bundled CC1 error table), so only what the status itself says is
        # used: PrintInfo.Status 14 means "stopped because of an error", and a
        # non-zero ErrorNumber (SDCP spec field) is kept raw.
        st = self.status if status is None else status
        if not isinstance(st, dict):
            st = {}
        pi = _decoded_pi(st.get("PrintInfo"))
        err = pi.get("ErrorNumber")
        if pi.get("Status") != 14 and not err:
            return None
        return {
            "code":     err if err else "",
            "category": "unknown",
            "message":  ("The printer stopped the print because of an error. "
                         "The details are shown on the printer's screen.") if pi.get("Status") == 14 else "",
            "action":   "",
            "raw":      {"Status": pi.get("Status"), "ErrorNumber": err,
                         "CurrentStatus": st.get("CurrentStatus")},
        }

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
        pi = _decoded_pi(st.get("PrintInfo"))
        raw_status = {**st, "PrintInfo": pi} if "PrintInfo" in st else dict(st)
        code = pi.get("Status")
        busy = _busy_between_prints(st)
        fans_raw = st.get("FanSpeed")
        if not isinstance(fans_raw, dict):
            fans_raw = _fan_percents(st.get("CurrentFanSpeed"))
        firmware = at.get("FirmwareVersion")
        return {
            "state": state_from_status_code(code, busy),
            "print_state": print_state_from_status_code(code, busy),
            "phase": _phase_for(st, pi) or None,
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
                "nozzle": _num_or_none(st.get("TempOfNozzle")),
                "nozzle_target": _num_or_none(st.get("TempTargetNozzle")),
                "bed": _num_or_none(st.get("TempOfHotbed")),
                "bed_target": _num_or_none(st.get("TempTargetHotbed")),
                "chamber": _num_or_none(st.get("TempOfBox")),
                "chamber_target": _num_or_none(st.get("TempTargetBox")),
            },
            "fans": {
                "part": _num_or_none(fans_raw.get("part")),
                "aux": _num_or_none(fans_raw.get("aux")),
                "chamber": _num_or_none(fans_raw.get("chamber")),
            },
            "speed_factor": speed_factor(st, pi),
            "canvas": canonical_canvas(st.get("canvas_info")),
            "reason": self.reason_hint(st),
            "firmware_version": str(firmware) if firmware else None,
            "camera_url": self.camera_url,
            "camera_connected": self.camera_connected,
            "attrs": dict(at),
            "raw_status": raw_status,
            "levelling": bool(connected and code in self.levelling_statuses),
        }

    # ── Session ───────────────────────────────────────────────────────────────

    async def connect(self, host=None) -> None:
        if host is not None:
            self.host = host
        url = f"ws://{self.ip}:{PRINTER_PORT}/websocket"
        log.info(f"[Printer {self.name}] Connecting to {url} …")
        try:
            # Disable WS-level pings — CC1 firmware doesn't respond to them,
            # which causes spurious disconnects. App-level keepalive handles this.
            ws = await ws_connect(url, ping_interval=None)
        except Exception as e:
            log.info(f"[Printer {self.name}] Connection failed: {e}")
            if " 500" in str(e):
                # The CC1 accepts at most 5 WebSocket clients and answers the
                # 6th with HTTP 500 "too many client" (reported by pycentauri).
                log.warning(f"[Printer {self.name}] HTTP 500 usually means the printer's 5 connection "
                            f"slots are taken (slicer, Elegoo app, web UI, Home Assistant ...). "
                            f"Close one of them and Spooler will connect on the next retry.")
                if not self._warned_slots:
                    self._warned_slots = True
                    await self.host.message(
                        f"{self.name}: the printer refused the connection — all 5 of its "
                        f"connection slots may be in use (slicer, Elegoo app, web UI, Home Assistant).",
                        error=True)
            raise

        self.ws = ws
        self._warned_slots = False
        self.host.mark_seen()       # the handshake is the printer talking
        self.host.connected()
        log.info(f"[Printer {self.name}] Connected!")
        self._update_phase()
        # Broadcast connected without running a state transition: until the
        # first status frame arrives the empty status must not look like idle
        # (a Spooler restart mid-print resumes its saved accounting on that
        # first real status).
        await self._publish()
        await self._send(CMD_ATTRS, {})
        await self._send(CMD_STATUS, {})
        await self._send(CMD_CAMERA, {"Enable": True})
        await self._send(CMD_CANVAS, {})
        self._poll_task = asyncio.create_task(self._status_poller())
        try:
            async for raw in ws:
                await self.handle_message(raw)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.info(f"[Printer {self.name}] Disconnected: {e}")
            raise
        finally:
            await self._stop_poll()
            if self.ws is ws:
                self.ws = None
            try:
                await ws.close()
            except Exception as e:
                log.debug("[Printer %s] closing socket: %s", self.name, e)

    async def close(self) -> None:
        await self._stop_poll()
        ws = self.ws
        self.ws = None
        if ws is not None:
            try:
                await ws.close()
            except Exception as e:
                log.debug("[Printer %s] closing socket: %s", self.name, e)

    async def _publish(self) -> None:
        """Send the current snapshot to the core, or just broadcast before any
        status frame has arrived (attributes/camera/canvas can answer first)."""
        if self.status:
            await self.host.update(self.translate_status())
        else:
            self.host.update_metadata(attrs=dict(self.attrs),
                                      camera_url=self.camera_url,
                                      camera_connected=self.camera_connected)
            await self.host.broadcast()

    async def _stop_poll(self) -> None:
        task = self._poll_task
        self._poll_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _status_poller(self) -> None:
        """Ask for status every STATUS_EVERY_S (and Canvas when present).

        The watchdog that marks a silent connection offline lives in the core
        (base.py): it is driven by the driver's silence_timeout_s and last_seen.
        """
        last_ask = time.monotonic()
        while True:
            await asyncio.sleep(POLL_INTERVAL_S)
            if self.ws is None:
                break
            if time.monotonic() - last_ask >= STATUS_EVERY_S:
                last_ask = time.monotonic()
                await self._send(CMD_STATUS, {})
                if self.status.get("AmsConnectStatus"):
                    await self._send(CMD_CANVAS, {})

    # ── Commands ──────────────────────────────────────────────────────────────

    async def _send(self, cmd: int, data: dict | None = None) -> bool:
        return await self.send_cmd(cmd, data)

    async def send_cmd(self, cmd: int, data: dict | None = None) -> bool:
        ws = self.ws
        if not ws:
            return False
        msg = make_msg(cmd, data or {}, self.mainboard_id)
        text = json.dumps(msg)
        try:
            await ws.send(text)
            self.host.capture_raw("cc1_ws", text, direction="tx",
                                  decoded=msg, method=cmd, correlation_id=msg.get("Id"))
            return True
        except Exception as e:
            log.warning(f"[Printer {self.name}] Send error: {e}")
            return False

    async def pause(self) -> bool:
        return await self._send(CMD_PAUSE, {})

    async def resume(self) -> bool:
        return await self._send(CMD_RESUME, {})

    async def stop(self) -> bool:
        return await self._send(CMD_STOP, {})

    async def request_status(self) -> bool:
        return await self._send(CMD_STATUS, {})

    async def camera_on(self) -> bool:
        return await self._send(CMD_CAMERA, {"Enable": True})

    async def set_light(self, on: bool) -> bool:
        return await self._send(CMD_LIGHT, {"LightStatus": {"SecondLight": bool(on), "RgbLight": [0, 0, 0]}})

    async def after_light_change(self) -> None:
        await asyncio.sleep(0.4)
        await self._send(CMD_STATUS, {})

    async def set_speed(self, percent: int) -> bool:
        return await self._send(CMD_LIGHT, {"PrintSpeedPct": int(percent)})

    async def set_temperature(self, heater: str, target: float) -> bool:
        key = {"nozzle": "TempTargetNozzle", "bed": "TempTargetHotbed"}.get(heater)
        if key is None:
            return False
        return await self._send(CMD_SET_STATUS, {key: round(target)})

    async def heaters_off(self, heaters: list) -> bool:
        return await self._send(CMD_SET_STATUS, {"TempTargetNozzle": 0, "TempTargetHotbed": 0})

    async def set_fan(self, fan: str, percent: int) -> bool:
        key = _FAN_KEYS.get(fan)
        if key is None:
            return False
        return await self._send(CMD_SET_STATUS, {"TargetFanSpeed": {key: int(max(0, min(100, percent)))}})

    async def move_axis(self, axis: str, distance_mm: float) -> bool:
        return await self._send(CMD_MOVE_AXIS, {"Axis": axis.upper(), "Step": distance_mm})

    async def home(self, axes: str = "XYZ") -> bool:
        # The web page homes "X", "Y", "Z" or "XYZ"; anything else goes one axis at a time.
        axes = axes.upper()
        if axes in ("X", "Y", "Z", "XYZ"):
            return await self._send(CMD_HOME_AXIS, {"Axis": axes})
        results = [await self._send(CMD_HOME_AXIS, {"Axis": a}) for a in axes]
        return bool(results) and all(results)

    async def request_file_list(self) -> bool:
        return await self._send(CMD_LIST_FILES, {"Url": "/", "IsDir": True})

    @classmethod
    async def discover(cls, known_ips: set[str] | None = None) -> list[dict]:
        """CC1 printers answer the SDCP UDP broadcast on port 3000 with
        {"Id": ..., "Data": {"Name": ..., "MainboardID": ..., ...}}
        (recorded on a real CC1, firmware V1.4.49, 2026-12-28)."""
        known = {str(ip) for ip in (known_ips or ()) if ip}
        found = await asyncio.to_thread(_discover_udp)
        out: list[dict] = []
        for dev in found:
            data = dev.get("Data")
            info = data if isinstance(data, dict) else {}
            ip = str(dev.get("_ip") or info.get("MainboardIP") or "").strip()
            if not ip or ip in known:
                continue
            name = info.get("Name") or info.get("MachineName") or f"CC1 ({ip})"
            item: dict[str, Any] = {"ip": ip, "name": str(name)}
            did = info.get("MainboardID")
            if did:
                item["id"] = str(did)
            out.append(item)
        return out

    async def fetch_thumbnail_data(self, filename: str) -> tuple[bytes, str] | None:
        """The CC1 web UI serves /thumbnail/<name> on port 80."""
        if (not isinstance(filename, str) or not filename or len(filename) > 255
                or "/" in filename or "\\" in filename or ".." in filename
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in filename)):
            log.warning("[thumb] ignoring an invalid thumbnail name")
            return None
        loop = asyncio.get_running_loop()

        def _fetch():
            conn = None
            try:
                path = f"/thumbnail/{urllib.parse.quote(filename, safe='')}"
                conn = http.client.HTTPConnection(self.ip, 80, timeout=5)
                conn.request("GET", path, headers={})
                resp = conn.getresponse()
                log.debug(f"[thumb] {filename!r} → {resp.status}")
                if resp.status == 200:
                    return resp.read(2 * 1024 * 1024), resp.getheader("Content-Type", "image/png")
            except Exception as e:
                log.warning(f"[thumb] exception for {filename!r}: {e}")
            finally:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
            return None
        return await loop.run_in_executor(None, _fetch)

    async def delete_files(self, names: list[str]) -> bool:
        return await self._send(CMD_DELETE_FILES, {"FileList": names})

    async def delete_file(self, filename: str) -> bool:
        return await self.delete_files([filename])

    async def upload_file(self, local_path, remote_name: str, start_after: bool = False) -> bool:
        # SDCP v3 upload form (S-File-MD5/Check/Offset/Uuid/TotalSize/File), in 1 MB
        # pieces: checked against a real CC1 with an 8.5 MB file, which it refuses
        # (connection reset) when sent as one piece.
        size = local_path.stat().st_size
        loop = asyncio.get_running_loop()

        def _send():
            post_multipart_chunked(self.ip, 80, "/uploadFile/upload", local_path, remote_name,
                                   timeout=forward_timeout(min(size, CC1_UPLOAD_CHUNK)))
        try:
            await loop.run_in_executor(None, _send)
        except OSError as e:
            raise UploadError(f"Could not reach the printer: {e}") from e
        log.info(f"[Printer {self.name}] CC1 upload of {remote_name} ({size} bytes) done")
        if start_after:
            return await self.start_file(remote_name)
        return True

    async def start_file(self, filename: str, opts: dict | None = None) -> bool:
        if filename.startswith("/usb/"):
            prefix, bare = "/usb", filename[5:]
        elif filename.startswith("/local/"):
            prefix, bare = "/local", filename[7:]
        else:
            prefix, bare = "/local", filename
        self._cached_filename = bare
        opts = opts or {}
        log.info(f"[Printer {self.name}] CC1 start print: prefix={prefix!r} file={bare!r} opts={opts}")
        data = {
            "Filename":           bare,
            "StartLayer":         0,
            "Calibration_switch": 1 if opts.get("leveling")     else 0,
            "PrintPlatformType":  1 if opts.get("smooth_plate") else 0,
            "Tlp_Switch":         1 if opts.get("timelapse")    else 0,
            "slot_map":           [],
            "path_prefix":        prefix,
        }
        # Right after an upload the printer answers "file not found" (Ack 2) for a
        # moment while it registers the new file, so wait for the Ack and retry that one.
        ack = False
        for attempt in range(START_RETRIES + 1):
            ack = await self._send_start(data)
            if ack != 2 or attempt == START_RETRIES:
                break
            await asyncio.sleep(START_RETRY_DELAY)
        if ack is False:
            return False
        if ack in (0, None):     # accepted, or no answer in time (older behaviour: assume sent)
            return True
        why = _ACK_MESSAGES.get(ack, f"error code {ack}")
        log.warning(f"[Printer {self.name}] CC1 command {CMD_START} rejected, Ack={ack}")
        await self.host.message(
            f"{self.name}: {_CMD_NAMES[CMD_START]} was rejected — {why}.", error=True)
        return False

    async def _send_start(self, data: dict):
        """Send a start command and return its Ack: a number, None if none came in
        time, or False if the command could not be sent at all."""
        self._start_ack = asyncio.get_running_loop().create_future()
        try:
            if not await self._send(CMD_START, data):
                return False
            try:
                return await asyncio.wait_for(asyncio.shield(self._start_ack), START_ACK_TIMEOUT)
            except TimeoutError:
                return None
        finally:
            self._start_ack = None

    # ── Incoming frames ───────────────────────────────────────────────────────

    async def handle_message(self, raw: str | bytes) -> None:
        self.host.mark_seen()
        try:
            msg = json.loads(raw)
        except Exception:
            self.host.capture_raw("cc1_ws", raw, direction="rx", decoded=None)
            return
        if not isinstance(msg, dict):
            self.host.capture_raw("cc1_ws", raw, direction="rx", decoded=None)
            return
        self.host.capture_raw("cc1_ws", raw, direction="rx", decoded=msg,
                              correlation_id=msg.get("Id"))
        log.debug("[Printer %s] cc1 message: %s (%d B)", self.name,
                  ",".join(sorted(msg)[:4]) or "?", len(raw))

        if "Status" in msg and isinstance(msg["Status"], dict):
            prev_canvas = self.status.get("canvas_info")
            self.status = dict(msg["Status"])
            self.status["FanSpeed"] = _fan_percents(self.status.get("CurrentFanSpeed"))
            # Preserve canvas_info — it comes from CMD_CANVAS, not status pushes
            if prev_canvas and "canvas_info" not in self.status:
                self.status["canvas_info"] = prev_canvas
            if self._cached_filename and isinstance(self.status.get("PrintInfo"), dict):
                pi_decoded = _decoded_pi(self.status["PrintInfo"])
                if not pi_decoded.get("Filename"):
                    self.status["PrintInfo"]["Filename"] = self._cached_filename
            self._update_phase()
            await self.host.update(self.translate_status())
            return

        if "Attributes" in msg and isinstance(msg["Attributes"], dict):
            self.attrs = msg["Attributes"]
            mbid = self.attrs.get("MainboardID")
            if mbid and not self.mainboard_id:
                self.mainboard_id = mbid
            await self._publish()
            return

        data    = msg.get("Data", {})
        if not isinstance(data, dict):
            data = {}
        cmd     = data.get("Cmd")
        payload = data.get("Data", {})
        if not isinstance(payload, dict):
            payload = {}

        if cmd == CMD_ATTRS:
            if payload and payload != {"Ack": 0}:
                self.attrs = payload
                mbid = payload.get("MainboardID")
                if mbid and not self.mainboard_id:
                    self.mainboard_id = mbid
        elif cmd == CMD_STATUS:
            if payload and payload != {"Ack": 0}:
                self.status = dict(payload)
                self.status["FanSpeed"] = _fan_percents(self.status.get("CurrentFanSpeed"))
                self._update_phase()
        elif cmd in (CMD_START, CMD_PAUSE, CMD_STOP, CMD_RESUME):
            ack = payload.get("Ack") if isinstance(payload, dict) else None
            if cmd == CMD_START and self._start_ack is not None and not self._start_ack.done():
                self._start_ack.set_result(ack)     # start_file reports (and retries) it
            elif ack not in (0, None):
                why = _ACK_MESSAGES.get(ack, f"error code {ack}")
                log.warning(f"[Printer {self.name}] CC1 command {cmd} rejected, Ack={ack}")
                await self.host.message(
                    f"{self.name}: {_CMD_NAMES.get(cmd, 'Command')} was rejected — {why}.",
                    error=True)
        elif cmd == CMD_CAMERA:
            url = payload.get("VideoUrl") or payload.get("Url")
            if url:
                self.camera_url = url if url.startswith("http") else f"http://{url}"
        elif cmd in (CMD_LIGHT, CMD_MOVE_AXIS, CMD_HOME_AXIS):
            ack = payload.get("Ack") if isinstance(payload, dict) else None
            if ack not in (0, None):
                log.info(f"[Printer {self.name}] CC1 command {cmd} rejected, Ack={ack}")
                what = {CMD_MOVE_AXIS: "Move", CMD_HOME_AXIS: "Homing"}.get(cmd, "Setting")
                await self.host.message(
                    f"{self.name}: {what} was rejected by the printer (code {ack}).", error=True)
            await self._send(CMD_STATUS, {})
        elif cmd == CMD_CANVAS:
            ack = payload.get("Ack", 0)
            if ack != 0:
                log.warning(f"[Printer {self.name}] Canvas cmd error Ack={ack}")
            else:
                # Response may wrap data under a key or be flat
                ci = (payload.get("canvas_info")
                      or payload.get("CanvasInfo")
                      or payload.get("AmsInfo"))
                if ci is None and "canvas_list" in payload:
                    ci = payload  # flat — the payload IS the canvas_info
                if isinstance(ci, dict) and ci.get("canvas_list"):
                    self.status["canvas_info"] = ci
                    log.debug(f"[Printer {self.name}] Canvas: {len(ci.get('canvas_list', []))} canvas(es), "
                              f"active_tray={ci.get('active_tray_id', -1)}")
                else:
                    log.debug(f"[Printer {self.name}] Canvas cmd 324 raw payload: {json.dumps(payload)[:400]}")
        elif cmd == CMD_LIST_FILES:
            file_list = payload.get("FileList") or []
            if file_list and all(f.get("type") == 0 for f in file_list):
                await self._send(CMD_LIST_FILES, {"Url": "/local", "IsDir": True})
                return
            if file_list:
                log.debug(f"[CC1 file_list] first item keys: {list(file_list[0].keys())}")
                log.debug(f"[CC1 file_list] first item: {json.dumps(file_list[0])[:400]}")
            files = []
            for f in file_list:
                if not isinstance(f, dict) or not f.get("name"):
                    continue
                raw_name  = f["name"]
                full_path = raw_name if raw_name.startswith("/") else f"/local/{raw_name}"
                filament_mm = f.get("EstFilamentLength") or 0
                bare_name   = full_path.rsplit("/", 1)[-1]
                files.append({
                    "name":        bare_name,
                    "path":        full_path,
                    "size":        f.get("FileSize", 0),
                    "is_dir":      f.get("type") == 0,
                    "print_time":  _parse_print_time(bare_name),
                    "layers":      f.get("TotalLayers"),
                    "filament_mm": filament_mm if filament_mm else None,
                    "filament_g":  None,
                })
            await self.host.file_list(files)
            return

        await self._publish()


def setup(core):
    core.drivers.register(CC1Driver)
