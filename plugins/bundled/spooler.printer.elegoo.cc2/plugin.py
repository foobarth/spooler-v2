"""
Elegoo Centauri Carbon 2 (CC2) driver via MQTT (Klipper-based firmware).

The driver owns the CC2 protocol: MQTT session/registration and request ids,
serial cache, status/phase/error translation, Canvas slot mapping, file list
and upload/delete/read-back, thumbnails/metadata and commands.  The core
(printers/base.py) owns reconnect/backoff, the silence watchdog, the state
machine, accounting and the canonical browser payload.

This is a bundled driver plugin: it imports only the standard library, the
``aiomqtt`` runtime and the public ``spooler_plugin`` SDK.
"""

import asyncio
import concurrent.futures
import json
import logging
import math
import re
import secrets
import socket
import time
import uuid
from typing import Any

from spooler_plugin import (
    CMD_LIGHT, CMD_PAUSE, CMD_RESUME, CMD_STOP, DriverError, PrinterDriver,
    UploadError, canonical_canvas, decode_printinfo, deep_merge, first_num,
    forward_timeout, get_file_from_cc2, print_state_from_status_code,
    progress_percent, put_file_chunked, speed_factor, state_from_status_code,
)

log = logging.getLogger(__name__)

try:
    import aiomqtt
    AIOMQTT_AVAILABLE = True
except ImportError:
    AIOMQTT_AVAILABLE = False

MQTT_PORT = 1883


def _get_local_ip() -> str | None:
    """The LAN IP of this machine, from a dummy UDP route lookup."""
    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        return str(s.getsockname()[0])
    except Exception:
        return None
    finally:
        if s is not None:
            try:
                s.close()
            except Exception:
                pass


def _probe_mqtt(ip: str, timeout: float) -> bool:
    try:
        with socket.create_connection((ip, MQTT_PORT), timeout=timeout):
            return True
    except Exception:
        return False


def _scan_mqtt(known_ips: set[str], timeout: float = 3.0) -> list[str]:
    """Scan the local /24 subnet for hosts with the CC2 MQTT port open."""
    local_ip = _get_local_ip()
    if not local_ip or local_ip.startswith("127."):
        return []
    prefix = ".".join(local_ip.split(".")[:3])
    candidates = [
        f"{prefix}.{i}" for i in range(1, 255)
        if f"{prefix}.{i}" not in known_ips and f"{prefix}.{i}" != local_ip
    ]
    probe_timeout = max(0.2, min(0.4, timeout / 4))
    found: list[str] = []
    deadline = time.time() + timeout
    with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
        futures = {ex.submit(_probe_mqtt, ip, probe_timeout): ip for ip in candidates}
        for fut in concurrent.futures.as_completed(futures):
            ip = futures[fut]
            try:
                if fut.result():
                    found.append(ip)
            except Exception:
                pass
            if time.time() > deadline:
                break
    return found

# Verified CC2 error code catalog, carried by the plugin itself. Sources:
#  [screen] verified against a real CC2's touchscreen.
#  [fw]     Elegoo's open-source CentauriCarbon2 firmware ErrorCode namespace.
#  [sdk]    Elegoo's elegoo-link SDK (the library ElegooSlicer uses).
#  [bin]    the CC2's own elegoo_printer binary (firmware 02.01.01.07) + logs.
#  [gui]    Elegoo's own CC2 firmware 02.01.01.13 touchscreen UI binary.
_CC2_ERROR_CODES = {
    # ── Heaters and temperature sensors ──────────────────────────────────────
    101: {"category": "thermal", "message": "Heated bed isn't heating as expected (heater or thermistor fault)."},      # [fw]
    102: {"category": "thermal", "message": "Heated bed temperature sensor fault."},                                   # [fw]
    103: {"category": "thermal", "message": "Hotend isn't heating as expected (heater fault)."},                       # [fw]
    104: {"category": "thermal", "message": "Hotend temperature sensor fault."},                                       # [fw]
    108: {"category": "thermal", "message": "Heated bed over-temperature."},                                           # [fw]
    902: {"category": "thermal", "message": "Chamber over-temperature."},                                              # [fw]
    # ── Motion and sensors ───────────────────────────────────────────────────
    304: {"category": "motion",  "message": "Z-axis homing failed."},                                                  # [fw]
    401: {"category": "sensor",  "message": "Accelerometer (input-shaper sensor) fault."},                             # [fw]
    # ── Fans ─────────────────────────────────────────────────────────────────
    701: {"category": "fan",     "message": "Mainboard fan fault."},                                                   # [fw]
    702: {"category": "fan",     "message": "Heatbreak (throat) fan fault."},                                          # [fw]
    703: {"category": "fan",     "message": "Model cooling fan fault."},                                               # [fw]
    705: {"category": "fan",     "message": "Auxiliary fan fault."},                                                   # [fw]
    706: {"category": "fan",     "message": "Chamber fan fault."},                                                     # [fw]
    # ── Leveling ─────────────────────────────────────────────────────────────
    # Verified 2026-10-02 against a real CC2's touchscreen (Tharje); the
    # constant is BED_MESH_FAIL in [fw].
    #
    # 704 is a catch-all [bin]: BedMeshCalibrate::cmd_BED_MESH_CALIBRATE wraps
    # the probing in try/catch and on any exception calls
    # ProbeManager::notify_failed() and respond_ecode("", 704, level 1). The real
    # cause is the error logged just before it in /opt/usr/logs/elegoo.log.
    # Seen on a real CC2 (2026-11-09): the load cell under the bed drifted
    # (tare std up to 17,500 counts against static_std 1000, baseline jump of
    # about 1.2 M counts = ~48 kg at counts_per_gram 25). The firmware tares
    # before every tap (LoadCellEndstop::pause_and_tare) and arms a window of
    # tare ± safety_limit (1200 g = 30,000 counts, _set_endstop_range); the
    # drift left that window before the nozzle touched (803
    # LOAD_CELL_ERROR_SAFETY_LIMIT), tap analysis failed, and after 20 retries
    # "Probe samples exceed samples_tolerance" ended in 704. The same file
    # leveled fine 20 minutes later. Likely causes, not yet confirmed: something
    # touching the bed or its frame (e.g. a PETG string from the nozzle wipe),
    # a poor contact in the load-cell cable that flexes as the bed moves in Z,
    # or thermal drift right after heating the bed from cold.
    704: {"category": "leveling", "message": "Leveling failed. Please try again.",
          "action": "The bed's force sensor gave unstable readings. Check that nothing touches the bed "
                    "or its frame (e.g. filament strings from the nozzle wipe at the back), check the "
                    "sensor cable under the bed, and let the bed warm up a few minutes before retrying."},  # [screen] [fw] [bin]
    # ── Hardware connections / covers ────────────────────────────────────────
    707: {"category": "hardware", "message": "Toolhead front cover (fan cover) has come off."},                        # [fw]
    801: {"category": "connection", "message": "Lost communication with the extruder/toolhead board."},               # [fw]
    802: {"category": "connection", "message": "Lost communication with the bed/leveling sensor board."},             # [fw]
    803: {"category": "system",  "message": "System error."},                                                         # [fw]
    # ── Filament runout ──────────────────────────────────────────────────────
    109:  {"category": "filament_runout", "message": "Filament ran out."},                                             # [sdk]
    1211: {"category": "filament_runout", "message": "Canvas: filament used up."},                                    # [fw]
    1260: {"category": "filament_runout", "message": "Filament break / runout detected during print."},               # [fw]
    # ── Canvas and filament feed ─────────────────────────────────────────────
    1101: {"category": "hardware", "message": "Canvas: exhaust vent grille failed to open."},                         # [fw]
    1103: {"category": "hardware", "message": "Canvas: exhaust vent grille failed to close."},                        # [fw]
    1210: {"category": "connection", "message": "Canvas: communication lost."},                                       # [fw]
    1220: {"category": "filament_feed", "message": "Abnormal filament detected in the extruder.",
           "action": "Remove the filament from the extruder by hand."},                                              # [fw]
    1231: {"category": "hardware", "message": "Canvas: cutter wasn't pressed in when cutting the filament."},         # [fw]
    1232: {"category": "hardware", "message": "Canvas: cutter didn't release normally after cutting."},               # [fw]
    1241: {"category": "filament_feed", "message": "Feed self-check: filament sensor not triggered.",
           "action": "Check that the PTFE tube of the Canvas channel is plugged in."},                               # [fw]
    1242: {"category": "filament_feed", "message": "Feed self-check timed out.",
           "action": "Filament may be slipping in the channel, or the extruder is blocked."},                        # [fw]
    1243: {"category": "filament_feed", "message": "Feed self-check failed.",
           "action": "The extruder mechanism is probably blocked."},                                                 # [fw]
    1251: {"category": "filament_feed", "message": "Unload self-check failed.",
           "action": "Filament may have broken off inside the extruder."},                                           # [fw]
    1252: {"category": "filament_feed", "message": "Unload self-check timed out.",
           "action": "Filament may be slipping in the channel."},                                                   # [fw]
    1262: {"category": "hardware", "message": "Canvas: cutter fault."},                                               # [fw]
    1263: {"category": "filament_tangle", "message": "Filament tangled (wrap) detected."},                            # [fw]
    1264: {"category": "filament_feed", "message": "External filament holder fault (plug/blockage)."},                # [fw]

    # ── Added 2026-11-10 from the .13 touchscreen binary (see [gui] above). ───
    # These are every remaining code the screen's own error table carries that
    # wasn't already listed; the message is the exact on-screen English text,
    # condensed only where that text bundles a cause and an instruction.
    # ── Heaters / temperature sensors (more) ─────────────────────────────────
    105: {"category": "thermal", "message": "Nozzle temperature sensor shorted.",
          "action": "Check the hotend thermistor and its wiring (power off first)."},                                # [gui]
    106: {"category": "thermal", "message": "Heated bed temperature sensor shorted.",
          "action": "Check the heated-bed thermistor and its wiring (power off first)."},                            # [gui]
    107: {"category": "thermal", "message": "Toolhead over-temperature protection tripped.",
          "action": "Restart the printer."},                                                                         # [gui]
    205: {"category": "thermal", "message": "Chamber temperature sensor disconnected.",
          "action": "Check the chamber thermistor and its wiring."},                                                 # [gui]
    206: {"category": "thermal", "message": "Chamber temperature sensor shorted.",
          "action": "Check the chamber thermistor and its wiring."},                                                 # [gui]
    901: {"category": "thermal", "message": "Chamber temperature too high; filament may soften inside the toolhead."}, # [gui]
    903: {"category": "thermal", "message": "Mainboard stepper-driver over-temperature protection."},                # [gui]
    907: {"category": "thermal", "message": "Chamber temperature too high -- printing paused.",
          "action": "Ambient may be too warm; check whether the top cover and front door are open."},                # [gui]
    # ── Motion / sensors (more) ──────────────────────────────────────────────
    # The .13 screen DOES carry X/Y homing codes for CC2 (302/303), unlike CC1's
    # per-axis-only assumption the CC1 note below used to describe.
    302: {"category": "motion", "message": "X-axis homing failed. Please try again.",
          "action": "Check the X-axis motor, limit switch and wiring."},                                             # [gui]
    303: {"category": "motion", "message": "Y-axis homing failed. Please try again.",
          "action": "Check the Y-axis motor, limit switch and wiring."},                                             # [gui]
    502: {"category": "leveling", "message": "Leveling sensor problem "
          "(excessive platform tilt, sensor failure, or environmental interference)."},                             # [gui]
    605: {"category": "sensor", "message": "Pressure/strain sensor data error.",
          "action": "Check the sensor wiring."},                                                                     # [gui]
    # ── Cutter ───────────────────────────────────────────────────────────────
    708: {"category": "hardware", "message": "Cutter handle didn't release (handle or blade may be jammed)."},       # [gui]
    709: {"category": "hardware", "message": "Filament cut failed.",
          "action": "Check whether the cutter block has been removed."},                                             # [gui]
    # ── Air filtration / storage / update ────────────────────────────────────
    110: {"category": "maintenance", "message": "Air filtration system is nearly expired.",
          "action": "Replace the active-carbon filter to keep filtration effective."},                              # [gui]
    904: {"category": "storage", "message": "USB storage full.",
          "action": "Free up space on the USB drive."},                                                              # [gui]
    905: {"category": "storage", "message": "USB read error. Please try again.",
          "action": "Re-seat the USB drive."},                                                                       # [gui]
    906: {"category": "system", "message": "Update failed. Please try again."},                                      # [gui]
    1303: {"category": "system", "message": "Settings failed. Please try again later."},                             # [gui]
    1304: {"category": "system", "message": "Reset failed. Please try again later."},                                # [gui]
    # ── Canvas vent (close) ──────────────────────────────────────────────────
    1102: {"category": "hardware", "message": "Canvas: exhaust vent failed to close (may be jammed)."},              # [gui]
    # ── Canvas feed / extrusion / unload (the 12xx two-button prompts) ───────
    1202: {"category": "filament_runout", "message": "Canvas: filament ran out.",
           "action": "Insert filament into the same Canvas slot and tap Continue."},                                # [gui]
    1203: {"category": "filament_feed", "message": "Canvas: feeding filament to the extruder failed "
           "(filament tangled or spool jammed)."},                                                                  # [gui]
    1204: {"category": "filament_feed", "message": "Canvas: feeding filament to the extruder failed "
           "(PTFE tube may not be connected)."},                                                                    # [gui]
    1205: {"category": "filament_feed", "message": "Extrusion at the toolhead failed (toolhead may be clogged)."},   # [gui]
    1206: {"category": "filament_feed", "message": "Extrusion at the toolhead failed "
           "(filament tangled or spool jammed)."},                                                                  # [gui]
    1207: {"category": "filament_feed", "message": "Extrusion at the toolhead failed "
           "(filament tangled, spool jammed, or nozzle clogged)."},                                                 # [gui]
    1208: {"category": "filament_feed", "message": "Filament unload at the toolhead failed "
           "(nozzle clogged or filament stuck in the extruder)."},                                                  # [gui]
    1209: {"category": "filament_feed", "message": "Filament unload at the toolhead failed "
           "(filament slipped or jammed inside Canvas)."},                                                          # [gui]
    1244: {"category": "filament_feed", "message": "Extrusion at the toolhead failed "
           "(filament tangled or spool jammed)."},                                                                  # [gui]
    1261: {"category": "hardware", "message": "Toolhead front cover detached (check if loose or abnormal)."},        # [gui]
    1265: {"category": "filament_feed", "message": "Filament detection at the toolhead failed (may be jammed).",
           "action": "Try removing the filament by hand."},                                                         # [gui]
    1266: {"category": "filament_feed", "message": "Filament detection error at the toolhead.",
           "action": "Clear any filament in the toolhead and PTFE tube before resuming; contact support if it persists."}, # [gui]
    1267: {"category": "filament_runout", "message": "No filament detected at the toolhead "
           "(may be broken inside the PTFE tube).",
           "action": "Check before resuming the print."},                                                           # [gui]
    # ── AI detection / cloud ─────────────────────────────────────────────────
    1301: {"category": "detection", "message": "AI: print-failure (spaghetti) detected.",
           "action": "Check the print and handle accordingly."},                                                    # [gui]
    1302: {"category": "detection", "message": "AI: foreign object detected on the build plate."},                  # [gui]
    2001: {"category": "detection", "message": "AI: print-failure (spaghetti) detected.",
           "action": "Check the print and handle accordingly."},                                                    # [gui]
    2002: {"category": "cloud", "message": "Cloud access failed (service may be updating or temporarily unavailable)."}, # [gui]
    2003: {"category": "cloud", "message": "Failed to retrieve initialization data from the cloud."},               # [gui]
    2004: {"category": "cloud", "message": "Failed to retrieve account information from the cloud."},                # [gui]
}

_API_RESULT_RANGES = ((1000, 1013), (1021, 1021), (1026, 1026), (9000, 9999))


def _is_api_result_code(code) -> bool:
    try:
        code = int(code)
    except (TypeError, ValueError):
        return False
    return any(lo <= code <= hi for lo, hi in _API_RESULT_RANGES)


def _lookup_error_code(error_code) -> dict | None:
    try:
        return _CC2_ERROR_CODES.get(int(error_code))
    except (TypeError, ValueError):
        return None


# Official CC2 method codes (elegooofficial/CentauriCarbon2 method.h)
_CC2_METHODS = {
    CMD_PAUSE:  1021,
    CMD_STOP:   1022,
    CMD_RESUME: 1023,
    CMD_LIGHT:  1029,
}

_CC2_STATE_KEYS = {
    "machine_status", "print_status", "extruder",
    "heater_bed", "ztemperature_sensor", "gcode_move", "led",
    "external_device", "tool_head", "fans",
    # {"exception_code": {"<code>": {"time": ...}}} -- when each fault was raised
    "exception",
    # Canvas / filament
    "canvas", "canvas_info", "channel_info", "channels",
    "filament", "filament_info", "extruder_filament",
    "mmu", "ams",
    # Device attributes (method 1001 response)
    "software_version",
}


# machine_status.status values that mean "busy, but not printing" -> the
# Spooler status codes the "preparing" display state is built from.
# 3/4 filament load/unload, 5 auto-leveling, 6 PID, 7 resonance test,
# 8 self-check, 10 homing, 13 extruder maintenance.
_MS_PREPARING = {3: 10, 4: 10, 5: 20, 6: 10, 7: 10, 8: 10, 10: 10, 13: 10}
# 0 starting, 1 idle, 2 printing (handled by print_status), 9 updating,
# 11 file transfer, 12 timelapse export: shown as before, no log noise.
_MS_KNOWN_IDLE_OR_HANDLED = {0, 1, 2, 9, 11, 12}
# Homing/levelling sub_status codes that linger after the job is over.
_SUB_LEFTOVER_WHEN_IDLE = {2801, 2802, 2901, 2902}
_logged_ms_status: set = set()
_logged_sub_status: set = set()
# gcode_move.speed_mode -> speed factor (firmware table behind method 1031)
_SPEED_MODE_FACTOR = {0: 0.5, 1: 1.0, 2: 1.3, 3: 1.6}
# Nozzle target G28 sets before homing (safe_home_temp in the firmware log)
_SAFE_HOME_TEMP = 140
_TIME_RE = re.compile(r'_(?:(\d+)h)?(\d+)m(?:(\d+)s)?\.[^.]+$')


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


_HOMING_SUBS = {2801, 1045, 1066}
# Spooler fan name → key under the status "fans" object
_FAN_KEYS = {"part": "fan", "aux": "aux_fan", "chamber": "box_fan"}

# Color/material matching for Canvas slot auto-selection; the same pure
# helpers canvas_autolink uses, carried here so the plugin needs no core import.
_HEX = re.compile(r"^[0-9A-F]{6}([0-9A-F]{2})?$")


def _norm_color(value) -> str | None:
    if not value:
        return None
    h = str(value).strip().lstrip("#").upper()
    return f"#{h[:6]}" if _HEX.match(h) else None


def _lab(color: str) -> tuple:
    rgb = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    xyz = ((r * 0.4124 + g * 0.3576 + b * 0.1805) / 0.95047,
           r * 0.2126 + g * 0.7152 + b * 0.0722,
           (r * 0.0193 + g * 0.1192 + b * 0.9505) / 1.08883)
    fx, fy, fz = [t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116 for t in xyz]
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def _color_distance(a: str, b: str) -> float:
    return sum((x - y) ** 2 for x, y in zip(_lab(a), _lab(b))) ** 0.5


def _material_matches(slot_material, spool_material) -> bool:
    def words(value):
        return re.findall(r"[A-Z0-9]+", str(value or "").upper())
    slot, spool = words(slot_material), words(spool_material)
    n = len(slot)
    return n > 0 and any(spool[i:i + n] == slot for i in range(len(spool) - n + 1))


def _fan_percents(fans: dict) -> dict:
    # fans.<name>.speed: PWM 0–255 is what method 1030 takes; values up to 1
    # are read as a 0–1 fraction (Klipper style) until the scale is confirmed.
    out = {}
    for name, key in _FAN_KEYS.items():
        speed = (fans.get(key) or {}).get("speed")
        if isinstance(speed, (int, float)) and not isinstance(speed, bool):
            pct = speed * 100 if speed <= 1 else speed * 100 / 255
            out[name] = round(max(0, min(100, pct)))
    return out


def _num(value):
    """A reported number, or None when the source did not report one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value
# sub_status values that mean material is (or is about to be) laid down.
_EXTRUDING_SUBS = {2075, 2401, 2402, 2077, 2501, 2502, 2503, 2504, 2505}

# What a busy-but-not-printing printer is doing, from sub_status (Elegoo
# elegoo-link SDK codes) or, failing that, machine_status.status.
_PHASE_BY_SUB = {
    1045: "Heating nozzle", 1096: "Heating nozzle",
    1405: "Heating bed",    1906: "Heating bed",
    2801: "Homing", 2802: "Homing", 2803: "Homing failed",
    2901: "Leveling", 2902: "Leveling",
    1133: "Loading filament", 1134: "Loading filament", 1135: "Loading filament",
    1136: "Filament loaded",
    1143: "Unloading filament", 1144: "Unloading filament", 1145: "Filament unloaded",
    1061: "Loading filament", 1063: "Filament loaded",
    1062: "Unloading filament", 1064: "Filament unloaded",
    1503: "PID calibration", 1504: "PID calibration",
    5934: "Resonance test",
}
_PHASE_BY_MS = {
    3: "Filament change", 4: "Filament change", 5: "Leveling", 6: "PID calibration",
    7: "Resonance test", 8: "Self-check", 10: "Homing", 13: "Extruder maintenance",
    14: "Emergency stop", 15: "Recovering after power loss",
}


def _cc2_phase(ms_status, sub_status, status_code) -> str:
    # While a print is running or paused, the machine's filament-change mode
    # or a loading/unloading sub-phase means the print is changing filament,
    # even when the nozzle is heating for the swap.
    if status_code in (3, 5, 6):
        if ms_status in (3, 4):
            return "Filament change"
        if _PHASE_BY_SUB.get(sub_status) in ("Loading filament", "Unloading filament"):
            return "Filament change"
    # Only meaningful for pre-print/maintenance work and the odd modes that
    # have no print_status of their own; during plain printing it stays empty.
    # While printing/paused, only the sub_status phases are shown (e.g. a
    # nozzle re-heat during a filament swap), never the machine mode.
    if status_code in (3, 5, 6, 9, 0) and ms_status not in _PHASE_BY_MS:
        return _PHASE_BY_SUB.get(sub_status, "") if status_code == 3 else ""
    return _PHASE_BY_SUB.get(sub_status) or _PHASE_BY_MS.get(ms_status, "")


# Requests (polled every 5 s) without any answer before we register again.
UNANSWERED_LIMIT = 6
# The status poll cadence, and how long a silent printer may stay "connected".
# A power cut sends no FIN, so the MQTT socket alone cannot tell us (#20); the
# CC2 pushes status about once a second and answers a 1002 every 5 s.
POLL_INTERVAL_S = 5
FILE_LIST_PAGE = {"storage_media": "local", "offset": 0, "limit": 50}   # newest first
FILE_CHECK_S = 30                  # between two looks for new files (#379)
FILE_LIST_TIMEOUT_S = 10           # an answer to a file list request is given up on
STATUS_SILENCE_S = 15
# paho closes a dead socket only after two full keepalives. The 60 s default
# therefore left a powered-off printer "connected" for ~2 min; 15 s brings the
# socket-level detection down to ~30 s and costs at most one ping a minute.
MQTT_KEEPALIVE = 15


class CC2Driver(PrinterDriver):
    type = "cc2"
    # This driver turns the CC2's auto-levelling (sub_status 2901/2902, machine status
    # 5, see _MS_PREPARING and the sub_status map) into print status 20, so 20 is its
    # own word for levelling (#325).
    levelling_statuses = frozenset({20})
    LEVELLING_STATUSES = levelling_statuses
    estimated_filament = True
    # Advanced control: every command below was tested on a real CC2 in Nov 2026
    # (1028 temperatures, 1030 fans, 1026 home, 1027 move, 1032 leveling,
    # 1034 PID, 1033 resonance test). Limits are assumed, not taken from Elegoo.
    controls_verified = True
    # canvas_records: tested on a CC2 with a Canvas, firmware 02.01.01.07 and
    # 02.01.01.13 (a scan, a slot set on the screen, unload and load, a spool
    # pulled out).
    capabilities = frozenset({"temp_nozzle", "temp_bed", "temp_chamber",
                              "fan_part", "fan_aux", "fan_chamber",
                              "set_temp_nozzle", "set_temp_bed",
                              "set_fan_part", "set_fan_aux", "set_fan_chamber",
                              "move", "home", "level", "pid", "shaper",
                              "upload", "light", "layer", "canvas_records", "file_info",
                              "print_options", "read_back"})
    settings: Any = None               # the plugin's settings, set in setup()
    tray_slots = 4
    limits = {"nozzle": {"max": 300, "assumed": True}, "bed": {"max": 100, "assumed": True},
              # Firmware refuses box_fan (error 1009) while printing
              "fan_chamber": {"idle_only": True}}
    silence_timeout_s = STATUS_SILENCE_S
    # CC2 keeps its fixed 5 s reconnect cadence.
    retry_backoff = False
    label = "CC2 – Centauri Carbon 2 (MQTT)"
    manufacturer = "Elegoo"
    model = "Centauri Carbon 2 (CC2)"
    access_code_label = "MQTT password"
    access_code_required = True
    access_code_hint = "12345"
    model_hints = ("centauri carbon 2",)
    # Hardware claims bundled with the plugin (same evidence as the core
    # descriptor's former registration): tested firmware and the error table.
    firmware_tested = ("02.01.00.00", "02.01.01.07", "02.01.01.13", "02.02.00.03")
    firmware_notes = {
        "02.02.00.03": "Status, a full print and NFC tag reads/Canvas auto-linking tested 2026-12",
    }
    error_codes = tuple({"code": code, **info}
                        for code, info in sorted(_CC2_ERROR_CODES.items()))

    def __init__(self, config: dict, host=None) -> None:
        super().__init__(config, host)
        self.status: dict = {}
        self.attrs: dict = {}
        self.phase = ""
        self.camera_url: str | None = None
        self.camera_connected: bool | None = None
        self._poll_task: asyncio.Task | None = None
        self._plog_seen: dict[str, float] = {}
        self._mqtt_client: Any = None
        self._mqtt_serial: str | None = None
        self._mqtt_client_id: str | None = None
        self._mqtt_request_id: str | None = None
        self._mqtt_registered  = False
        self._cc2_state: dict  = {}
        self._filament_mm_max  = 0.0
        self._prev_state_str   = ""
        self._extruder_offset  = 0.0
        self._last_extruder    = 0.0
        self._awaiting_file_list  = False   # a browser is waiting for the file list
        # When a request still without an answer was sent. Only one is on its way
        # at a time, and its answer serves both the browser and our own check.
        self._file_list_asked: float | None = None
        self._current_filename    = ""
        self._accepted_slot_map: list[dict] | None = None
        self._extruded_this_print = False  # this print has had a non-zero duration
        self._unanswered          = 0  # requests sent since the printer last answered this client
        self._pending_thumb_fut: asyncio.Future | None = None
        self._pending_meta_fut:  asyncio.Future | None = None
        self._pending_meta_filename: str | None = None
        self._file_info_lock = asyncio.Lock()   # one file-details request at a time
        self._expected_filament_g    = 0.0  # from method 1046 at print start
        self._expected_print_time_s  = 0    # from method 1046 at print start
        # The printer has given a real time left during this print (#372).
        self._printer_reported_remaining = False
        self._expected_total_layer   = 0    # from method 1046 at print start: the
                                            # 6000 partials carry current_layer only
        self._last_active_filament_mm = 0.0 # snapshot for cancelled prints
        self._meta_fetch_filename    = ""   # avoid duplicate 1046 fetches
        self._print_status_seen      = False # full print_status seen since connect (initial frame gate)
        # Reading a file back (#156): the printer is busy while it sends one,
        # so a start waits for a read in progress; a failed read waits too.
        self._read_lock = asyncio.Lock()
        self._read_failed: dict[str, float] = {}   # name -> time.time()
        self._read_after_print = ""        # the file name to read back once idle
        self._read_tasks: set[asyncio.Task] = set()   # strong refs to fire-and-forget read-backs
        # Files seen in the printer's list, so a new one can be read before it is
        # printed (#379). None: no list yet since the setting was turned on.
        self._seen_files: set[tuple] | None = None
        self._listed_files: list[tuple] = []    # the same files, in the printer's order
        self._stored_files: list | None = None  # what storage holds of them,
        self._files_stored_once = False         # once this driver has looked or written
        self._next_file_check = 0.0
        self._transferring = False              # the last status was a file transfer
        self._new_files: dict[str, None] = {}   # new, not read yet, in order
        self._new_files_task: asyncio.Task | None = None
        self._read_new_files = False
        self._read_new_files_max = 0            # bytes
        self.start_error = ""              # why the last start was refused/failed, for the UI

    def _plog(self, msg: str) -> None:
        seen = self._plog_seen.get(msg)
        now = time.monotonic()
        if seen is None or now - seen >= 600.0:
            log.info(f"[Printer {self.name}] {msg}")
            self._plog_seen[msg] = now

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
            connected = self.host.is_connected() if self.host is not None else False
        raw_pi = st.get("PrintInfo")
        pi = decode_printinfo(raw_pi) if isinstance(raw_pi, dict) else {}
        raw_status = {**st, "PrintInfo": pi} if "PrintInfo" in st else dict(st)
        code = pi.get("Status")
        fans_raw = st.get("FanSpeed")
        if not isinstance(fans_raw, dict):
            fans_raw = {}

        def fan(name):
            return first_num(fans_raw, name)

        firmware = at.get("FirmwareVersion")
        return {
            "state": state_from_status_code(code),
            "print_state": print_state_from_status_code(code),
            "phase": self.phase or None,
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
                "part": fan("part"),
                "aux": fan("aux"),
                "chamber": fan("chamber"),
            },
            "speed_factor": speed_factor(st, pi),
            "canvas": canonical_canvas(st.get("canvas_info")),
            "reason": self.reason_hint(),
            "firmware_version": str(firmware) if firmware else None,
            "camera_url": self.camera_url,
            "camera_connected": self.camera_connected,
            "attrs": dict(at),
            "raw_status": raw_status,
            "levelling": bool(connected and code in self.levelling_statuses),
        }

    async def _publish(self) -> None:
        # Publish status pushes even before register_response: a print may end
        # while registration is refused, and swallowing that push would make the
        # print look cancelled once the printer is seen idle. Notification checks
        # drop pre-outage hot flags while an outage is long enough instead.
        if self._print_status_seen:
            await self.host.update(self.translate_status())
        else:
            self.host.update_metadata(attrs=dict(self.attrs), camera_url=self.camera_url,
                                      camera_connected=self.camera_connected)
            await self.host.update(self.translate_status(), check_transition=False)

    async def connect(self, host=None) -> None:
        if host is not None:
            self.host = host
        self._print_status_seen = False
        if not AIOMQTT_AVAILABLE:
            log.warning(f"[Printer {self.name}] aiomqtt not installed — CC2 unavailable")
            return
        try:
            self._plog(f"Connecting via MQTT to {self.ip}:1883 …")
            ts_hex  = format(int(time.time() * 1000), "x")[-5:]
            rnd_hex = format(secrets.randbelow(4096), "x")
            self._mqtt_client_id  = f"0cli{ts_hex}{rnd_hex}"[:10]
            self._mqtt_request_id = uuid.uuid4().hex[:16]
            self._mqtt_registered = False
            if self._mqtt_serial is None:
                cached = await asyncio.to_thread(self.host.storage.get, "serial")
                if isinstance(cached, str) and cached:
                    self._mqtt_serial = cached

            async with aiomqtt.Client(
                hostname=self.ip,
                port=1883,
                username="elegoo",
                password=self.access_code,
                keepalive=MQTT_KEEPALIVE,
            ) as client:
                self._mqtt_client = client
                await client.subscribe("elegoo/+/+/register_response")
                self.camera_url = f"http://{self.ip}:8080/mjpeg"

                if self._mqtt_serial:
                    sn = self._mqtt_serial
                    await client.subscribe(f"elegoo/{sn}/api_status")
                    await client.subscribe(f"elegoo/{sn}/{self._mqtt_client_id}/api_response")
                    await client.publish(
                        f"elegoo/{sn}/api_register",
                        json.dumps({
                            "client_id":  self._mqtt_client_id,
                            "request_id": self._mqtt_request_id,
                        }),
                    )
                    log.info(f"[Printer {self.name}] MQTT open — registration sent (cached SN {sn})")
                else:
                    await client.subscribe("elegoo/#")
                    log.info(f"[Printer {self.name}] MQTT open — listening for serial (cold start)…")
                poll_task = asyncio.create_task(self._mqtt_status_poller())
                self._poll_task = poll_task
                try:
                    async for message in client.messages:
                        await self._handle_mqtt_message(message)
                finally:
                    poll_task.cancel()
                    try:
                        await poll_task
                    except asyncio.CancelledError:
                        pass
                    if self._poll_task is poll_task:
                        self._poll_task = None
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._plog(f"MQTT failed: {e}")
            raise
        finally:
            self._mqtt_client     = None
            self._mqtt_registered = False
            self.camera_url       = f"http://{self.ip}:8080/mjpeg"

    async def close(self) -> None:
        task = self._poll_task
        self._poll_task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._file_list_asked = None
        # What it had not read yet is still in _new_files, for the next session.
        if self._new_files_task is not None:
            self._new_files_task.cancel()
            await asyncio.gather(self._new_files_task, return_exceptions=True)

    async def _send(self, cmd: int, data: dict | None = None) -> bool:
        host_send = getattr(self.host, "send_cmd", None)
        if callable(host_send):
            return await host_send(cmd, data if data is not None else {})
        return await self.send_cmd(cmd, data)

    async def send_cmd(self, cmd: int, data: dict | None = None) -> bool:
        if not self._mqtt_client or not self._mqtt_serial:
            return False
        if isinstance(cmd, int) and cmd > 1000:
            method = cmd  # already a CC2 method code
        else:
            method = _CC2_METHODS.get(cmd, 0)
            if not method:
                return False
        if not self._mqtt_registered and method != 1003:
            log.debug(f"[Printer {self.name}] CC2 not registered yet, dropping method {method}")
            return False
        topic   = f"elegoo/{self._mqtt_serial}/{self._mqtt_client_id}/api_request"
        payload: dict[str, object] = {"id": uuid.uuid4().int & 0xFFFF, "method": method}
        if cmd == CMD_LIGHT and data:
            light_on = data.get("LightStatus", {}).get("SecondLight", False)
            payload["params"] = {"brightness": 255 if light_on else 0, "power": 1 if light_on else 0}
        elif method in (1020, 1026, 1027, 1028, 1030, 1031, 1032, 1034, 1044, 1045, 1046, 1047) and data:
            payload["params"] = data
        text = json.dumps(payload)
        try:
            await self._mqtt_client.publish(topic, text)
            self.host.capture_raw("cc2_mqtt", text, direction="tx", decoded=payload,
                                  method=method, correlation_id=str(payload["id"]),
                                  dump_surface=f"cc2_mqtt_out:{topic}")
            self._unanswered += 1
            return True
        except Exception as e:
            log.warning(f"[Printer {self.name}] MQTT send error: {e}")
            return False

    async def _reregister(self) -> None:
        self._mqtt_registered = False
        self._unanswered = 0
        self._mqtt_request_id = uuid.uuid4().hex[:16]
        try:
            if self._mqtt_client is None:
                return
            await self._mqtt_client.publish(
                f"elegoo/{self._mqtt_serial}/api_register",
                json.dumps({"client_id": self._mqtt_client_id, "request_id": self._mqtt_request_id}),
            )
        except Exception as e:
            log.warning(f"[Printer {self.name}] MQTT re-register error: {e}")

    async def _mqtt_status_poller(self) -> None:
        # Full state (1002), not just machine_status (1003) -- the printer's
        # unsolicited api_status pushes (method 6000) are a delta stream, and
        # Elegoo's own client resyncs via 1002 whenever it detects a gap in
        # that stream. We don't track delta continuity, so poll 1002 on a
        # timer instead: without it, a single dropped delta (e.g. the one
        # that would clear print_status.state from "complete" back to "" /
        # idle after the user confirms on the printer) leaves Spooler showing
        # a stale status forever, since nothing else ever re-requests it.
        # Verified live (2026-10-06): 1002's response is a strict superset of
        # 1003's (same machine_status block, plus print_status/extruder/etc).
        tick = 0
        unreg = 0
        while True:
            await asyncio.sleep(POLL_INTERVAL_S)
            if self._mqtt_registered and self._unanswered >= UNANSWERED_LIMIT:
                # The printer has stopped answering us although its status
                # broadcasts still arrive: our registration is gone (the printer
                # only keeps a few clients). Commands such as the light would be
                # ignored silently, so register again.
                log.info(f"[Printer {self.name}] No answer to {self._unanswered} requests — registering again")
                await self._reregister()
            elif not self._mqtt_registered and self._mqtt_serial and self._mqtt_client:
                unreg += 1
                if unreg >= UNANSWERED_LIMIT:   # registration never completed: ask again
                    unreg = 0
                    await self._reregister()
            elif self._mqtt_registered:
                unreg = 0
                await self._send(1002)   # full state (includes machine_status)
                if tick % 2 == 0:
                    await self._send(2005)  # canvas channel info
                tick += 1
                if time.monotonic() >= self._next_file_check:
                    self._next_file_check = time.monotonic() + FILE_CHECK_S
                    await self.check_new_files()

    async def _handle_mqtt_message(self, message) -> None:
        topic = str(message.topic)
        log.debug("[Printer %s] mqtt %s", self.name, topic.rsplit("/", 1)[-1])
        # Only what the printer sent counts. With the cold-start wildcard
        # subscription the broker also echoes our own requests back.
        if topic.endswith(("/api_status", "/api_response", "/register_response")):
            self.host.mark_seen()

        if "register_response" in topic:
            try:
                p = json.loads(message.payload.decode())
                self.host.capture_raw("cc2_mqtt", message.payload, direction="rx", decoded=p,
                                      method=p.get("method"), correlation_id=p.get("id"),
                                      dump_surface=f"cc2_mqtt:{topic}")
                # We subscribe with a wildcard, so this may be ANOTHER client's
                # (the Elegoo app, a slicer) registration. Only our own counts.
                if p.get("client_id") not in (None, self._mqtt_client_id):
                    return
                if p.get("error") == "ok":
                    self._mqtt_registered = True
                    self.host.connected()
                    log.info(f"[Printer {self.name}] CC2 registered OK — ready")
                    await self.host.broadcast()
                    await self._send(1001)  # device attributes (model/firmware/sn)
                    await self._send(1002)  # full state
                    await self._send(1003)  # machine_status
                    await self._send(1042)  # camera URL
                    await self._send(2005)  # canvas channel info
                    await self._send(1056)  # extruder filament info
                else:
                    log.warning(f"[Printer {self.name}] CC2 registration failed: {p}")
            except Exception:
                pass
            return

        try:
            payload = json.loads(message.payload.decode())
        except Exception:
            if topic.endswith(("/api_status", "/api_response")):
                self.host.capture_raw("cc2_mqtt", message.payload, direction="rx", decoded=None,
                                      dump_surface=f"cc2_mqtt:{topic}")
            return
        self.host.capture_raw("cc2_mqtt", message.payload, direction="rx", decoded=payload,
                              method=payload.get("method"),
                              correlation_id=payload.get("id"),
                              dump_surface=f"cc2_mqtt:{topic}")

        if "api_response" in topic:
            self._unanswered = 0
            inner  = payload.get("result")

            if isinstance(inner, dict) and "file_list" in inner:
                self._file_list_asked = None
                raw_list = [] if inner["file_list"] is None else inner["file_list"]
                readable = isinstance(raw_list, list)
                if readable:
                    await self._note_files(raw_list)
                else:   # not noted: with nothing seen, every old file would be new next time
                    self._plog(f"The file list is a {type(raw_list).__name__}, not a list")
                if not self._awaiting_file_list:   # our own check, nobody to show it to
                    return
                self._awaiting_file_list = False
                if not readable:
                    await self.host.file_list(
                        [], error="The printer sent a file list Spooler could not read.")
                    return
                if raw_list and isinstance(raw_list[0], dict):
                    log.debug(f"[CC2 file_list] first item keys: {list(raw_list[0].keys())}")
                    log.debug(f"[CC2 file_list] first item: {json.dumps(raw_list[0])[:400]}")
                files = [
                    {
                        "name":       f.get("filename", ""),
                        "path":       f.get("filename", ""),
                        "size":       f.get("size", 0),
                        "is_dir":     f.get("type") == "dir",
                        "print_time": f.get("print_time") or _parse_print_time(f.get("filename", "")),
                        "layers":     f.get("layer"),
                        "filament_g": f.get("total_filament_used"),
                        "color_map":  f.get("color_map"),
                        "printed":    f.get("total_print_times", 0),
                    }
                    for f in raw_list
                    if isinstance(f, dict)
                ]
                await self.host.file_list(files)
                return

            # Camera URL response (method 1042 GET_MONITOR_VIDENO_URL)
            _method = payload.get("method")
            if _method == 1042 and isinstance(inner, dict):
                url = inner.get("url") or inner.get("video_url") or inner.get("mjpeg_url")
                if url:
                    self.camera_url = url
                    self.host.update_metadata(camera_url=url, camera_connected=self.camera_connected)
                    await self._publish()
                return

            # Delete-file answer (method 1047): the printer says no with a non-zero code when it
            # does not accept the request, and the file then simply stays in the list. Say so.
            if _method == 1047 and isinstance(inner, dict):
                code = inner.get("error_code")
                log.warning(f"[Printer {self.name}] delete file (1047) answer: error_code={code}")
                if code:
                    await self.host.message(
                        f"The printer refused to delete the file (error {code}). "
                        "You can delete it on the printer's touchscreen.", error=True)
                return

            # Thumbnail response (method 1045)
            if _method == 1045 and isinstance(inner, dict):
                if self._pending_thumb_fut and not self._pending_thumb_fut.done():
                    b64 = inner.get("thumbnail") or inner.get("data") or inner.get("image")
                    self._pending_thumb_fut.set_result(b64 if isinstance(b64, str) else None)
                return

            # File metadata response (method 1046). Only a reply for the file
            # asked for may settle a browser request or update the running
            # print: another file's details can arrive while a print runs.
            if _method == 1046 and isinstance(inner, dict):
                filename = inner.get("filename")
                if (self._pending_meta_fut and not self._pending_meta_fut.done()
                        and isinstance(filename, str)
                        and filename == self._pending_meta_filename):
                    self._pending_meta_fut.set_result(inner)
                if (isinstance(filename, str) and filename
                        and filename == self._meta_fetch_filename):
                    fila_g = inner.get("total_filament_used")
                    if fila_g is not None and float(fila_g or 0) > 0:
                        self._expected_filament_g = float(fila_g)
                    pt = inner.get("print_time")
                    if pt is not None and int(pt or 0) > 0:
                        self._expected_print_time_s = int(pt)
                    ly = inner.get("layer")
                    if ly is not None and int(ly or 0) > 0:
                        self._expected_total_layer = int(ly)
                    if self._expected_filament_g or self._expected_print_time_s:
                        log.info(f"[Printer {self.name}] File metadata: "
                              f"{self._expected_filament_g}g / {self._expected_print_time_s}s")
                        log.debug(f"[Printer {self.name}] 1046 full response: {json.dumps(inner)[:600]}")
                return

            source = inner if isinstance(inner, dict) else payload
            _method = payload.get("method")
            if _method in (2005, 1056, 1044):
                log.debug(f"[CC2 probe] method={_method} full response: "
                          f"{json.dumps(payload)[:800]}")
            else:
                unknown = {k for k in source if k not in _CC2_STATE_KEYS
                           and k not in ("error_code",) and isinstance(source[k], (dict, list))}
                if unknown:
                    log.info(f"[CC2] method={_method} unknown keys: {unknown} — "
                             f"raw: {json.dumps({k: source[k] for k in unknown})[:600]}")
            updates = {k: v for k, v in source.items()
                       if k in _CC2_STATE_KEYS and isinstance(v, dict)}
            # Strip stale filament_used from the 1002 full-state snapshot
            if inner is not None and isinstance(updates.get("print_status"), dict):
                updates["print_status"].pop("filament_used", None)
            # error_code is a scalar, not one of _CC2_STATE_KEYS's dict values,
            # so the comprehension above skips it — capture it separately so
            # it isn't silently dropped (previously it was excluded from the
            # "unknown keys" debug warning above but never actually stored
            # anywhere).
            if "error_code" in source:
                self._cc2_state["error_code"] = source["error_code"]
            # machine_model/sn/hostname are scalars from method 1001's response,
            # same "not a dict so the comprehension above skips it" situation
            # as error_code.
            for key in ("machine_model", "sn", "hostname"):
                if key in source:
                    self._cc2_state[key] = source[key]
            if updates:
                deep_merge(self._cc2_state, updates)
                self._apply_cc2_status()
                if isinstance(updates.get("print_status"), dict):
                    self._print_status_seen = True
                # Wait for the first full print_status before deciding whether a
                # saved print is still running: early responses such as 1001
                # (device attributes) have no print state and would look idle.
                await self._publish()
            return

        # Cold-start serial discovery: extract SN from any elegoo/{sn}/... topic
        if not self._mqtt_serial and not self._mqtt_registered:
            parts = topic.split("/")
            if len(parts) >= 3 and parts[0] == "elegoo" and parts[1]:
                sn = parts[1]
                self._mqtt_serial = sn
                await asyncio.to_thread(self.host.storage.set, "serial", sn)
                log.info(f"[Printer {self.name}] SN discovered: {sn} (saved to cache)")
                if self._mqtt_client:
                    # Switch from wildcard to specific subscriptions
                    await self._mqtt_client.unsubscribe("elegoo/#")
                    await self._mqtt_client.subscribe(f"elegoo/{sn}/api_status")
                    await self._mqtt_client.subscribe(
                        f"elegoo/{sn}/{self._mqtt_client_id}/api_response"
                    )
                    await self._mqtt_client.publish(
                        f"elegoo/{sn}/api_register",
                        json.dumps({
                            "client_id":  self._mqtt_client_id,
                            "request_id": self._mqtt_request_id,
                        }),
                    )
                    log.info(f"[Printer {self.name}] CC2 registration sent")

        result = payload.get("result", {})
        if not isinstance(result, dict) or not result:
            return

        deep_merge(self._cc2_state, result)
        self._apply_cc2_status()
        if isinstance(result.get("print_status"), dict):
            self._print_status_seen = True
        await self._publish()

    async def request_file_list(self) -> bool:
        if not self._mqtt_registered:
            msg = ("Printer MQTT not ready yet — wait a moment and try again."
                   if self.host.is_connected() else "Printer not connected.")
            await self.host.file_list([], error=msg)
            return False
        self._awaiting_file_list = True
        ok = await self._ask_file_list()
        if not ok:
            self._awaiting_file_list = False
            await self.host.file_list([], error="Failed to send file list request.")
        else:
            asyncio.create_task(self._file_list_timeout())
        return ok

    async def _ask_file_list(self) -> bool:
        """Send for the first page, unless a request for it is already on its way."""
        now = time.monotonic()
        if self._file_list_asked is not None and now - self._file_list_asked < FILE_LIST_TIMEOUT_S:
            return True
        self._file_list_asked = now
        ok = await self._send(1044, FILE_LIST_PAGE)
        if not ok:
            self._file_list_asked = None
        return ok

    async def fetch_file_info(self, filename: str) -> None:
        """Fetch thumbnail (1045) + metadata (1046) via MQTT and broadcast file_info."""
        if not self._mqtt_registered:
            return
        async with self._file_info_lock:
            loop = asyncio.get_running_loop()
            self._pending_thumb_fut = loop.create_future()
            self._pending_meta_fut  = loop.create_future()
            self._pending_meta_filename = filename
            # The printer firmware reads the name from "file_name" for the thumbnail request and
            # answers "file name is empty" otherwise; "filename" is what the detail request (1046) uses.
            await self._send(1045, {"storage_media": "local", "file_name": filename, "filename": filename})
            await self._send(1046, {"storage_media": "local", "filename": filename})
            try:
                results: tuple[object, ...] | list[object] = await asyncio.wait_for(
                    asyncio.gather(self._pending_thumb_fut, self._pending_meta_fut,
                                   return_exceptions=True),
                    timeout=10,
                )
            except TimeoutError:
                results = [None, {}]
            finally:
                self._pending_thumb_fut = None
                self._pending_meta_fut  = None
                self._pending_meta_filename = None

            thumb_b64 = results[0] if isinstance(results[0], str) else None
            meta      = results[1] if isinstance(results[1], dict) else {}
            await self.host.file_info({
                "filename":     filename,
                "thumbnail_b64": thumb_b64,
                "print_time":   meta.get("print_time"),
                "layers":       meta.get("layer"),
                "filament_g":   meta.get("total_filament_used"),
                "color_map":    meta.get("color_map"),
            })

    def _active_error_codes(self) -> list:
        """Printer fault codes currently reported, in report order.

        Sources: the scalar error_code (seen on real hardware, 704) and
        machine_status.exception_status, the list Elegoo's own SDK reads.
        exception_status is replaced wholesale by each update (it's a list),
        so it drops codes once cleared; exception.exception_code is a dict
        that deep-merges and so keeps stale keys -- it's used only for the
        timestamp of a code that's still active. Command result codes
        (api_response result.error_code, e.g. 1009 busy) are not faults.
        """
        codes = []
        scalar = self._cc2_state.get("error_code")
        ms = self._cc2_state.get("machine_status") or {}
        listed = ms.get("exception_status")
        for c in [scalar] + (listed if isinstance(listed, list) else []):
            if not c or isinstance(c, bool) or _is_api_result_code(c) or c in codes:
                continue
            codes.append(c)
        return codes

    def diagnostic_capture_fields(self, probe_id: str) -> dict:
        if probe_id != "pause_unknown":
            return {}
        ms = self._cc2_state.get("machine_status") or {}
        ps = self._cc2_state.get("print_status") or {}
        return {
            "print_status_state": ps.get("state"),
            "machine_status_status": ms.get("status"),
            "machine_status_sub_status": ms.get("sub_status"),
            "exception_status": ms.get("exception_status"),
            "error_code": self._cc2_state.get("error_code"),
        }

    def reason_hint(self) -> dict | None:
        # Only codes present in this plugin's catalog have a confirmed
        # category/message; everything else surfaces raw with "unknown"
        # rather than guessing.
        codes = self._active_error_codes()
        if not codes:
            return None
        ms = self._cc2_state.get("machine_status") or {}
        # Prefer the first code we can explain; otherwise show the first raw one.
        error_code = next((c for c in codes if _lookup_error_code(c)), codes[0])
        known = _lookup_error_code(error_code)
        raw = {"error_code": self._cc2_state.get("error_code"), "sub_status": ms.get("sub_status")}
        if ms.get("exception_status"):
            raw["exception_status"] = ms["exception_status"]
            # exception.exception_code (the timestamped dict form) has not been
            # observed on real hardware in LAN mode -- the firmware's own strings
            # suggest it's for reporting to Elegoo's cloud (Matrix), not the local
            # MQTT status a LAN client reads. Kept here in case that ever changes;
            # when absent this is just an empty dict and costs nothing.
            times = (self._cc2_state.get("exception") or {}).get("exception_code") or {}
            raw["exception_times"] = {str(c): (times.get(str(c)) or {}).get("time") for c in codes if str(c) in times}
        return {
            "code":     error_code,
            "category": known["category"] if known else "unknown",
            "message":  known["message"] if known else "",
            "action":   known.get("action", "") if known else "",
            "raw":      raw,
        }

    def _protocol_reason_hint(self) -> dict | None:
        return self.reason_hint()

    async def _file_list_timeout(self) -> None:
        await asyncio.sleep(FILE_LIST_TIMEOUT_S)
        if self._awaiting_file_list:
            self._awaiting_file_list = False
            await self.host.file_list([], error="File list request timed out.")

    CC2_SPEED_MODES = {50: 0, 100: 1, 130: 2, 160: 3}

    async def pause(self) -> bool:
        return await self._send(CMD_PAUSE, {})

    async def resume(self) -> bool:
        return await self._send(CMD_RESUME, {})

    async def stop(self) -> bool:
        return await self._send(CMD_STOP, {})

    async def request_status(self) -> bool:
        return await self._send(1002)

    async def camera_on(self) -> bool:
        return await self._send(1042)

    async def set_speed(self, percent: int) -> bool:
        mode = self.CC2_SPEED_MODES.get(int(percent))
        if mode is None:
            raise DriverError("Speed must be 50, 100, 130 or 160 % on this printer")
        return await self._send(1031, {"mode": mode})

    async def after_light_change(self) -> None:
        await asyncio.sleep(0.5)
        await self._send(1002)
        await asyncio.sleep(1.5)
        await self._send(1002)

    async def delete_file(self, filename: str) -> bool:
        return await self.delete_files([filename])

    async def set_light(self, on: bool) -> bool:
        return await self._send(CMD_LIGHT, {"LightStatus": {"SecondLight": bool(on)}})

    async def upload_file(self, local_path, remote_name: str, start_after: bool = False) -> bool:
        size = local_path.stat().st_size
        loop = asyncio.get_running_loop()
        token = self._token()

        def _send():
            # One whole-file PUT, not 1 MB chunks. The upload still uses the same
            # endpoint Elegoo's elegoo-link SDK uses (PUT /upload on port 80, see
            # spooler_plugin.put_file_chunked and spooler-cc2-research.md), but with
            # chunk_size == the file size so it is sent in a single request.
            # Verified on firmware 02.02.00.03 (upload-only live test, 2026-12):
            # the resumable-chunk upload there intermittently rejects a
            # continuation chunk ("Start byte is not 0 for new upload" in the
            # printer log) and then answers HTTP 408, while a single PUT at
            # offset 0 is accepted. On other firmware the single-PUT contract is
            # the expectation from inspecting the upload handler, not a live test.
            # Trade-off: the file is read into memory; acceptable for G-code, and
            # chunking buys nothing here since the firmware will not resume anyway.
            return put_file_chunked(self.ip, 80, "/upload", local_path, remote_name, token,
                                    chunk_size=size, timeout=forward_timeout(size))
        try:
            async with self._read_lock:    # one transfer with the printer at a time
                reply = await loop.run_in_executor(None, _send)
        except OSError as e:
            raise UploadError(f"Could not reach the printer: {e}") from e
        log.info(f"[Printer {self.name}] CC2 upload -> {reply}")
        if start_after and not await self.start_file(remote_name):
            raise UploadError(self.start_error
                              or "File uploaded, but the printer didn't accept the start command.")
        return True

    def _loaded_canvas_trays(self) -> list[dict]:
        """Loaded Canvas trays (status 1 or 2), with their material and colour."""
        out = []
        for c in (self._cc2_state.get("canvas_info") or {}).get("canvas_list") or []:
            if not isinstance(c, dict) or not c.get("connected", 1):
                continue
            for t in c.get("tray_list") or []:
                if not isinstance(t, dict) or not t.get("status"):
                    continue
                tid = t.get("tray_id")
                if not isinstance(tid, int):
                    continue
                out.append({
                    "canvas_id": c.get("canvas_id", 0),
                    "tray_id": tid,
                    "material": str(t.get("filament_type") or ""),
                    "color": _norm_color(t.get("filament_color")) or "",
                })
        return out

    def default_slot_map(self, filename: str) -> list[dict] | None:
        """A complete Canvas mapping for a start that did not choose one (#380).

        [] when no Canvas tray is loaded (nothing to map); None when the loaded
        slots do not map uniquely to the file's tools (the caller must ask the
        user). The stock firmware keeps the previous Canvas colour table across
        reboots and applies it when a 1020 start has no slot_map, so starting
        unmapped on a loaded Canvas routes tools to an old, possibly empty slot."""
        trays = self._loaded_canvas_trays()
        if not trays:
            return []
        meta = self.host.cached_file_meta(filename) or {}
        tools = self.host.filament_tools(meta)
        if not tools:
            if len(trays) == 1:
                tools = [{"t": 0, "color": "", "name": ""}]
            else:
                return None

        def matches(tool: dict, tray: dict) -> bool:
            name, material = str(tool.get("name") or ""), tray["material"]
            if name and material and not _material_matches(material, name):
                return False
            want, have = _norm_color(tool.get("color")), tray["color"]
            return not (want and have and _color_distance(want, have) > 20.0)

        if len(trays) == 1 and len(tools) == 1:
            chosen = [trays[0]]
        else:
            pools = [[tray for tray in trays if matches(tool, tray)] for tool in tools]
            if any(len(pool) != 1 for pool in pools):
                return None
            chosen = [pool[0] for pool in pools]
            keys = [(tray["canvas_id"], tray["tray_id"]) for tray in chosen]
            if len(set(keys)) != len(keys):
                return None
        return [{"t": tool["t"], "canvas_id": tray["canvas_id"], "tray_id": tray["tray_id"]}
                for tool, tray in zip(tools, chosen)]

    def _clean_slot_map(self, raw) -> list[dict]:
        """Keep only tool -> Canvas tray pairs that point at a tray that exists.
        The printer silently prints from tray 0 on a partial or out-of-range map
        (docs: elegoo-homeassistant CC2_PROTOCOL.md), so anything doubtful is
        dropped and the printer chooses as before."""
        if not isinstance(raw, list) or not raw or len(raw) > 16:
            return []
        known = set()
        for c in (self._cc2_state.get("canvas_info") or {}).get("canvas_list") or []:
            if isinstance(c, dict) and c.get("connected", 1):
                for t in c.get("tray_list") or []:
                    if isinstance(t, dict) and isinstance(t.get("tray_id"), int):
                        known.add((c.get("canvas_id", 0), t["tray_id"]))
        out, seen = [], set()
        for e in raw:
            if not isinstance(e, dict):
                return []
            t, cid, tid = e.get("t"), e.get("canvas_id", 0), e.get("tray_id")
            if not (isinstance(t, int) and not isinstance(t, bool)
                    and isinstance(cid, int) and not isinstance(cid, bool)
                    and isinstance(tid, int) and not isinstance(tid, bool)):
                return []
            if t < 0 or t in seen or (cid, tid) not in known:
                return []
            seen.add(t)
            out.append({"t": t, "canvas_id": cid, "tray_id": tid})
        return out

    async def delete_files(self, names: list[str]) -> bool:
        """Delete files from the printer's local storage (method 1047).

        The firmware (elegoo_printer, APIPrinter::handle_del_file) reads the names from a
        list called "file_path" and answers error 1003 when that list is missing or empty --
        a single "filename" string, as the Elegoo docs show, is not read at all.
        Found by reading the program on firmware 02.01.01.07 (ota_version) and confirmed there
        on a real printer; other firmware versions have not been checked.
        """
        names = [n for n in names if isinstance(n, str) and n]
        if not names:
            return False
        data = {"storage_media": "local", "file_path": names}
        if len(names) == 1:
            # Older firmware is documented to take a single "filename"; a firmware that reads
            # "file_path" ignores it, and one that reads "filename" ignores the list.
            data["filename"] = names[0]
        return await self._send(1047, data)

    async def move_axis(self, axis: str, distance_mm: float) -> bool:
        # Method 1027 → MANUAL_MOVE (relative); the firmware refuses moves on
        # axes that are not homed and moves outside the axis range.
        return await self._send(1027, {"axes": axis.lower(), "distance": distance_mm})

    async def auto_level(self) -> bool:
        # Method 1032 runs "BED_MESH_CALIBRATE PROFILE=default BED_TEMP=60"
        # (idle only: error 1009 otherwise). "layout" picks the mesh profile:
        # "A" = default, "B" = default1. Tested on a real CC2 on 2026-11-12.
        # The bed temperature is fixed by the firmware; the printer's own screen
        # can choose it only because it talks to Klipper locally, which isn't
        # reachable over the network on stock firmware.
        return await self._send(1032, {"layout": "A"})

    async def home(self, axes: str = "XYZ") -> bool:
        # Method 1026 always runs a plain G28 (all axes) and only when the
        # printer is idle; control.validate_command refuses partial homing.
        nozzle_was_off = not (self._cc2_state.get("extruder", {}).get("target") or 0)
        ok = await self._send(1026, {"homed_axes": "xyz"})
        if ok and nozzle_was_off:
            asyncio.create_task(self._nozzle_off_after_homing())
        return ok

    async def _nozzle_off_after_homing(self, poll_s: float = 2.0, timeout_s: float = 300.0) -> None:
        # G28 heats the nozzle to its safe homing temperature and leaves it
        # there. Switch it off again once homing is done -- but only if the
        # target is still the one homing set, so a preheat or print started
        # meanwhile is left alone.
        # Homing shows as 2801 (homing), 1045 (heating nozzle), 1066 (heated);
        # the closing 2802 is too brief to be polled reliably, so homing is
        # done once those have been seen and the printer has moved on.
        deadline = time.monotonic() + timeout_s
        started = False
        while time.monotonic() < deadline:
            await asyncio.sleep(poll_s)
            sub = self._cc2_state.get("machine_status", {}).get("sub_status")
            if sub in _HOMING_SUBS:
                started = True
            elif started:
                break
        if self._cc2_state.get("extruder", {}).get("target") == _SAFE_HOME_TEMP:
            await self._send(1028, {"extruder": 0})

    async def set_temperature(self, heater: str, target: float) -> bool:
        # Method 1028: "extruder" -> M104, "heater_bed" -> M140, whole degrees.
        # The firmware does not range-check; control.validate_command does.
        key = {"nozzle": "extruder", "bed": "heater_bed"}.get(heater)
        if key is None:
            return False
        return await self._send(1028, {key: round(target)})

    async def set_fan(self, fan: str, percent: int) -> bool:
        # Method 1030 takes PWM 0-255 per fan: "fan" (part cooling), "aux_fan",
        # "box_fan" (chamber; idle only, see limits).
        key = _FAN_KEYS.get(fan)
        if key is None:
            return False
        return await self._send(1030, {key: round(max(0, min(100, percent)) * 255 / 100)})

    async def pid_calibrate(self, target: int) -> bool:
        # Method 1034 (handle_pid_check) runs "PID_CALIBRATE HEATER=extruder
        # TARGET=<target_temp>" (200 when missing). Read from the firmware
        # binary; not yet tested on a real printer.
        return await self._send(1034, {"target_temp": int(target)})

    async def shaper_calibrate(self) -> bool:
        # Method 1033 (handle_ringing_optimize) runs SHAPER_CALIBRATE, the
        # resonance test for input shaping. No parameters. Read from the
        # firmware binary; not yet tested on a real printer.
        return await self._send(1033, {})

    async def heaters_off(self, heaters: list) -> bool:
        # Method 1028 reads "extruder" (M104) and "heater_bed" (M140) independently,
        # so one request switches both off.
        return await self._send(1028, {"extruder": 0, "heater_bed": 0})

    READ_RETRY_S = 600

    async def learn_file(self, filename: str) -> bool:
        """Read a file Spooler never received back from the printer and keep
        what the slicer wrote in it (pauses, layer times), as for an upload.
        Only while the printer is idle: it refuses while busy. True when a
        file was read; False when it was known, the printer busy, or the read
        failed (then it is not tried again for READ_RETRY_S)."""
        async with self._read_lock:
            return await self._learn_file(filename)

    async def _learn_printed_file(self, filename: str) -> None:
        """Read a file back after its print. Once per print, so one that failed
        shortly before is asked for again without waiting for READ_RETRY_S."""
        async with self._read_lock:
            await self._learn_file(filename, after_failure=True)

    async def _learn_file(self, filename: str, after_failure: bool = False) -> bool:
        # Checked under the lock: a start that went first may have made the
        # printer busy, and a busy printer just stays silent until the timeout.
        if not filename or not filename.lower().endswith((".gcode", ".gco")):
            return False
        if self.host.cached_file_meta(filename) or not self._idle():
            return False
        if self._cooling_down(filename) and not after_failure:
            return False
        loop = asyncio.get_running_loop()
        dest = self.host.make_upload_temp_path(".read-back-", ".gcode")
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            await loop.run_in_executor(None, lambda: get_file_from_cc2(
                self.ip, 80, filename, self._token(), dest))
            meta = await loop.run_in_executor(None, self.host.parse_file_meta, dest, filename)
        except Exception as e:  # a read back is optional: any failure keeps today's behaviour, logged
            self._read_failed[filename] = time.time()
            log.info(f"[Printer {self.name}] Could not read {filename} back from the printer: {e!r}")
            return False
        finally:
            dest.unlink(missing_ok=True)
        self._read_failed.pop(filename, None)
        await loop.run_in_executor(None, self.host.file_learned, filename, meta)
        log.info(f"[Printer {self.name}] Read {filename} back from the printer; its pauses and layer times are known now")
        return True

    def _cooling_down(self, filename: str) -> bool:
        """A read of it failed less than READ_RETRY_S ago, perhaps before a restart."""
        failed = self._read_failed.get(filename)
        return failed is not None and 0 <= time.time() - failed < self.READ_RETRY_S

    async def _load_settings(self) -> bool:
        try:
            on, max_mb = await asyncio.to_thread(lambda: (
                self.settings.get("read_new_files"), self.settings.get("read_new_files_max_mb")))
        except Exception as e:   # must not stop the status poller that calls this
            self._plog(f"Could not read the CC2 plugin's settings: {e!r}")
            return False
        self._read_new_files = bool(on)
        self._read_new_files_max = int(max_mb) * 1024 * 1024
        return True

    async def check_new_files(self) -> None:
        """Ask an idle printer for its file list; the answer goes to _note_files.
        The CC2 does not announce a file the slicer sent it (#379)."""
        if not await self._load_settings():
            return
        if not self._read_new_files:
            # Turned on again later, the files there by then are not new.
            self._seen_files = None
            self._new_files.clear()
            await self._store_files(None)
        elif self._idle():
            if self._seen_files is None:
                self._seen_files = await self._load_files()
            await self._ask_file_list()

    async def _load_files(self) -> set[tuple] | None:
        """The files seen before Spooler restarted, or None."""
        stored, failed = await asyncio.to_thread(lambda: (
            self.host.storage.get("seen_files"), self.host.storage.get("read_failed")))
        if isinstance(failed, dict):
            self._read_failed = {name: t for name, t in failed.items()
                                 if isinstance(t, (int, float))} | self._read_failed
        if not isinstance(stored, list):
            return None
        self._stored_files, self._files_stored_once = stored, True
        return {tuple(f) for f in stored if isinstance(f, list) and len(f) == 3
                and all(isinstance(v, (str, int, float, type(None))) for v in f)}

    async def _store_files(self, files: list | None) -> None:
        if files == self._stored_files and self._files_stored_once:
            return
        try:
            if files is None:
                await asyncio.to_thread(self.host.storage.delete, "seen_files")
                await asyncio.to_thread(self.host.storage.delete, "read_failed")
            else:
                await asyncio.to_thread(self.host.storage.set, "seen_files", files)
            self._stored_files, self._files_stored_once = files, True
        except (OSError, ValueError) as e:   # only a restart needs it
            self._plog(f"Could not store the printer's file list: {e!r}")

    async def _store_failed(self) -> None:
        failed = {name: t for name, t in self._read_failed.items() if self._cooling_down(name)}
        try:
            await asyncio.to_thread(self.host.storage.set, "read_failed", failed)
        except (OSError, ValueError) as e:   # only a restart needs it
            self._plog(f"Could not store which files failed: {e!r}")

    async def _note_files(self, entries: list) -> None:
        """Compare the printer's file list with the last one and read what is new."""
        if not self._read_new_files:
            return
        files = [(f["filename"], f.get("size"), f.get("create_time")) for f in entries
                 if isinstance(f, dict) and isinstance(f.get("filename"), str) and f.get("type") != "dir"
                 and all(isinstance(f.get(k), (str, int, float, type(None))) for k in ("size", "create_time"))]
        self._listed_files = listed = files
        seen, self._seen_files = self._seen_files, set(files)
        if seen is None:
            await self._store_listed()
            return
        if len(entries) >= FILE_LIST_PAGE["limit"]:
            # Only the first page is asked for. When a file is deleted an older
            # one moves up into it, below the files already seen: not new.
            on_page = [i for i, f in enumerate(files) if f in seen]
            if on_page:
                files = files[:max(on_page)]
            else:   # a whole page arrived, or a whole page was deleted: the time tells
                newest = max((c for _, _, c in seen if isinstance(c, (int, float))), default=0)
                files = [f for f in files if isinstance(f[2], (int, float)) and f[2] > newest]
        for file in files:
            name, size, _created = file
            if file in seen:
                continue
            if (not isinstance(size, (int, float)) or isinstance(size, bool)
                    or not 0 <= size <= self._read_new_files_max):
                log.info(f"[Printer {self.name}] {name} is not read before its print: its size "
                         f"({size!r}) is over the limit or unknown")
                continue
            self._new_files[name] = None
        # One that is gone, or that 50 newer files pushed off the page, is not waited for.
        names = {f[0] for f in listed}
        for name in [n for n in self._new_files if n not in names]:
            del self._new_files[name]
        await self._store_listed()
        if self._new_files and self._new_files_task is None:
            self._new_files_task = task = asyncio.get_running_loop().create_task(self._read_new())
            self._read_tasks.add(task)
            task.add_done_callback(self._new_files_done)

    async def _store_listed(self) -> None:
        # A file still to be read is left out, so it is new again after a restart.
        await self._store_files([list(f) for f in self._listed_files if f[0] not in self._new_files])

    def _new_files_done(self, task: asyncio.Task) -> None:
        self._read_tasks.discard(task)
        self._new_files_task = None

    async def _read_new(self) -> None:
        # One at a time, and only while the printer is idle: it refuses a start
        # while it sends a file. What is left waits for the next check, and so does
        # a file that failed, until its cooldown is over.
        for name in list(self._new_files):
            if self._cooling_down(name):
                continue
            async with self._read_lock:
                # Under the lock: the wait for it (an upload) can be long, and
                # the setting may be off by now.
                if not self._idle() or not await self._load_settings() or not self._read_new_files:
                    return
                read = await self._learn_file(name)
            if self._cooling_down(name):
                await self._store_failed()
                continue
            if not read and not self._idle():
                return   # it became busy before the read began
            self._new_files.pop(name, None)
            if self._seen_files is not None:   # None: turned off during the read, nothing is kept
                await self._store_listed()

    def _token(self) -> str:
        return self.access_code or "123456"   # the SDK's default when no code is set

    def _read_back_when_idle(self, state_str: str) -> None:
        """A file printed here (from the slicer or the screen, so perhaps never
        seen by Spooler) is read back once the printer is idle again, so the
        next print of it knows its pauses and layer times."""
        if state_str in ("printing", "paused") and self._current_filename:
            self._read_after_print = self._current_filename
            return
        name = self._read_after_print
        if not name or not self._idle():
            return
        self._read_after_print = ""
        try:
            task = asyncio.get_running_loop().create_task(self._learn_printed_file(name))
        except RuntimeError:
            # No running loop: a status applied outside the event loop (a test,
            # or a replay). Nothing to read back then; _learn_file logs its own
            # failures, so nothing is lost by skipping it here.
            return
        self._read_tasks.add(task)
        task.add_done_callback(self._read_tasks.discard)

    def _idle(self) -> bool:
        return (self._cc2_state.get("machine_status") or {}).get("status") == 1

    @classmethod
    async def discover(cls, known_ips: set[str] | None = None) -> list[dict]:
        """CC2 printers are found by an MQTT port scan of the local subnet."""
        known = {str(ip) for ip in (known_ips or ()) if ip}
        ips = await asyncio.to_thread(_scan_mqtt, known)
        return [
            {"ip": ip, "name": f"CC2 ({ip})"}
            for ip in ips if ip and ip not in known
        ]

    async def start_file(self, filename: str, print_opts: dict | None = None) -> bool:
        # The printer is busy while it sends a file, so a start waits for a
        # read in progress. A file Spooler never saw (sent straight from the
        # slicer, or queued from the printer's list) is read first, so its
        # pauses and layer times are known for this print (#156).
        async with self._read_lock:
            await self._learn_file(filename)
            return await self._start_print_file(filename, print_opts)

    async def _start_print_file(self, filename: str, print_opts: dict | None = None) -> bool:
        self._current_filename = filename
        self._accepted_slot_map = None
        self.start_error = ""
        opts = print_opts or {}
        leveling = bool(opts.get("leveling"))
        config: dict[str, object] = {
            "delay_video":   bool(opts.get("timelapse")),
            # The firmware only reads bedlevel_force for files without their
            # own BED_MESH_CALIBRATE; for sliced files with one, printer_check
            # decides whether that command runs (EXECUTE_CALIBRATE_FROM_SLICER).
            "bedlevel_force": leveling,
            "printer_check":  leveling,
            "print_layout":  "B" if opts.get("smooth_plate") else "A",
        }
        requested_slot_map = opts.get("slot_map")
        slot_map = self._clean_slot_map(requested_slot_map)
        if not slot_map:
            auto = self.default_slot_map(filename)
            if auto is None:
                self.start_error = ("Choose a Canvas slot for each filament in the Print dialog before "
                                    "starting; the printer would otherwise use its old Canvas mapping.")
                log.warning(f"[Printer {self.name}] Start of {filename} refused: {self.start_error}")
                self.host.forensic_record("decision", "print_start_result",
                                          {"filename": filename, "sent": False,
                                           "error": self.start_error})
                return False
            slot_map = auto
        if slot_map:
            config["slot_map"] = slot_map
        self._accepted_slot_map = [dict(x) for x in slot_map] if slot_map else None
        self._forensic_print_decision(filename, opts, requested_slot_map, slot_map, config)
        ok = await self._send(1020, {
            "filename":      filename,
            "storage_media": "local",
            "config":        config,
        })
        if not ok:
            self._accepted_slot_map = None
            self.start_error = "The printer did not accept the start command."
        self.host.forensic_record("decision", "print_start_result",
                                  {"filename": filename, "sent": bool(ok)})
        return ok

    def accepted_slot_map(self) -> list[dict] | None:
        return [dict(x) for x in self._accepted_slot_map] if self._accepted_slot_map else None

    def _forensic_print_decision(self, filename: str, opts: dict, requested, cleaned,
                                 config: dict) -> None:
        """Record what the dialog asked for and what Spooler actually decided/sent (#160)."""
        try:
            meta = self.host.cached_file_meta(filename) or {}
            file_meta = {k: meta.get(k) for k in (
                "filament_colour", "filament_type", "filament_used_g_tools",
                "filament_used_g", "layers", "time_s") if meta.get(k) is not None}
        except Exception:
            file_meta = {}
        canvas = self._cc2_state.get("canvas_info") or {}
        slots = []
        for c in canvas.get("canvas_list") or []:
            if not isinstance(c, dict):
                continue
            for t in c.get("tray_list") or []:
                if isinstance(t, dict):
                    slots.append({"canvas_id": c.get("canvas_id", 0), **{
                        k: t.get(k) for k in ("tray_id", "status", "filament_type",
                                              "filament_color", "filament_name", "brand",
                                              "min_nozzle_temp", "max_nozzle_temp")
                        if k in t}})
        self.host.forensic_record("decision", "print_start_config", {
            "filename": filename,
            "print_opts": opts,
            "requested_slot_map": requested,
            "cleaned_slot_map": cleaned,
            "sent_config": config,
            "file_meta": file_meta,
            "canvas_slots": slots,
            "canvas_active_tray": canvas.get("active_tray_id"),
        })

    def reset_per_print_extrusion(self) -> None:
        """A new print starts at the base level (the accounting is created).
        Mirror the reset _apply_cc2_status does on a state:"printing"
        transition — a print whose pre-heat is cancelled never gets there,
        and the previous print's figure would otherwise be debited to it."""
        self._filament_mm_max         = 0.0
        self._extruder_offset         = 0.0
        self._last_extruder           = 0.0
        self._expected_filament_g     = 0.0
        self._expected_print_time_s   = 0
        self._expected_total_layer    = 0
        self._last_active_filament_mm = 0.0

    def _request_live_meta(self, filename: str) -> None:
        """Ask the printer for the file details the live print estimate uses.

        One request per filename while a print runs; the guard is cleared when
        the printer leaves printing/paused so a reprint asks again."""
        if not filename or filename == self._meta_fetch_filename:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._meta_fetch_filename = filename
        loop.create_task(self._send(1046, {"storage_media": "local", "filename": filename}))

    def forget_stale_temperatures(self) -> None:
        """After a long outage, drop the raw readings inside the deep-merged
        state so the next small update cannot rebuild stale hot values."""
        self._cc2_state.pop("extruder", None)
        self._cc2_state.pop("heater_bed", None)

    def _apply_cc2_status(self) -> None:
        s     = self._cc2_state
        ps    = s.get("print_status", {})
        gm    = s.get("gcode_move", {})
        ext   = s.get("extruder", {})
        bed   = s.get("heater_bed", {})
        ztemp = s.get("ztemperature_sensor", {})
        ms    = s.get("machine_status", {})

        # Device attributes (method 1001) -- same self.attrs shape CC1 already
        # populates, so the existing "fw {version}" subtitle in the frontend
        # just works for CC2 too. Verified live against real hardware
        # (2026-10-05): software_version.ota_version is the user-facing
        # firmware version shown on Elegoo's own app; mcu_version/soc_version
        # exist but aren't what "firmware version" means to a user here.
        sw_version = s.get("software_version")
        if s.get("machine_model") or sw_version or s.get("sn") or s.get("hostname"):
            self.attrs = {
                "Model":           s.get("machine_model", self.attrs.get("Model", "")),
                "FirmwareVersion": (sw_version or {}).get("ota_version", self.attrs.get("FirmwareVersion", "")),
                "MainboardID":     s.get("sn", self.attrs.get("MainboardID", "")),
                "Hostname":        s.get("hostname", self.attrs.get("Hostname", "")),
            }

        raw_duration   = _num(ps.get("print_duration"))
        print_duration = raw_duration if raw_duration is not None else 0
        remaining      = _num(ps.get("remaining_time_sec"))
        state_str      = ps.get("state", "")
        # On the CC2, remaining_time_sec 0 while printing means "not computed
        # yet" (the end burst sends 0/0 with state still "printing"), not done:
        # let the slicer's estimate fill it, or leave it unknown.
        if remaining == 0 and state_str == "printing":
            remaining = None
        filename_from_ps = (ps.get("filename") or ps.get("task_name") or
                            ps.get("file_name") or ps.get("file", {}).get("filename", ""))
        if filename_from_ps:
            self._current_filename = filename_from_ps
        sub_status     = ms.get("sub_status", 0)
        self._read_back_when_idle(state_str)
        # A finished transfer may be a new file: look at the next poll. A read shows
        # status 11 on a real CC2 (02.02.00.03, community build). That an upload does
        # too is read from the stock 02.01.01.13 and 02.02.00.03 program code, not
        # seen on a printer; without it the regular check finds the file.
        if self._transferring and self._idle():
            self._next_file_check = 0.0
        self._transferring = ms.get("status") == 11

        # external_device.camera -- verified against Elegoo's elegoo-link SDK
        # (externalDeviceStatus.cameraConnected) as the printer's own signal
        # for whether a camera module is physically connected right now.
        # Only set when the printer has actually reported this key at least
        # once; stays None (unknown) otherwise rather than defaulting to
        # "disconnected" on a guess.
        ext_device = s.get("external_device")
        if isinstance(ext_device, dict) and "camera" in ext_device:
            self.camera_connected = bool(ext_device["camera"])

        # sub_status numbers verified against Elegoo's own open-source network SDK
        # (github.com/elegooofficial/elegoo-link,
        # src/lan/adapters/elegoo_fdm_cc2/elegoo_fdm_cc2_message_adapter.cpp's
        # machine_status.sub_status switch) -- not guessed. That SDK observes
        # 2801/2802 (homing) and 2901/2902 (auto-leveling) alongside its own
        # top-level status==PRINTING, i.e. during a print's pre-print phase --
        # we don't read that top-level status field ourselves, but placing
        # them in _SUB_STABLE follows the exact same pattern already verified
        # correct for the sibling preheating codes below (which only take
        # effect when our own print_status.state string doesn't already say
        # "printing", i.e. before the print has actually started extruding).
        _SUB_TRANSIENT = {2501: 5, 2503: 7}
        _SUB_STABLE    = {
            1045: 15, 1096: 15, 1405: 15, 1906: 15,  # extruder/bed preheating
            2801: 1,  2802: 1,                       # homing
            2901: 20, 2902: 20,                      # auto-leveling
            2075: 3,  2401: 3,  2402: 3,
            2077: 9,
            2502: 6,  2505: 6,
            2504: 8,
        }
        _STATE_STR = {
            "printing":  3,
            "paused":    6,
            "complete":  9,
            "cancelled": 8,
            "error":     14,
            "standby":   0,
        }

        if state_str not in ("printing", "paused"):
            self._extruded_this_print = False

        # Terminal states win over transient sub_status: the firmware sets
        # sub_status 2077 (task completed) / 2504 (error) in the same step as
        # the state string (elegoo_printer DeviceStatus::update_base_status),
        # so a transient from a neighbouring frame must not mask a terminal
        # state that arrived with it.
        if state_str in ("complete", "cancelled", "error"):
            status_code = _STATE_STR[state_str]
        elif sub_status in _SUB_TRANSIENT:
            status_code = _SUB_TRANSIENT[sub_status]
        elif state_str in _STATE_STR:
            status_code = _STATE_STR[state_str]
            # Verified live (2026-10-06): while the printer heats up before a
            # print, print_status.state already says "printing" (duration 0,
            # layer 0) with sub_status 1045 (nozzle) / 1405 (bed) -- showing
            # "printing" then is wrong. Before extruding has begun, let the
            # more specific sub_status decide (heating, homing, leveling).
            if state_str == "printing" and print_duration:
                self._extruded_this_print = True
            # Once a print has been under way, a zero duration (seen as the print
            # wraps up) must not turn it back into "preparing": the end of the
            # print would then never be recognised (history, light, notification).
            if (state_str == "printing" and not print_duration and not self._extruded_this_print
                    and sub_status not in _EXTRUDING_SUBS):
                if sub_status in _SUB_STABLE:
                    status_code = _SUB_STABLE[sub_status]
                else:
                    # Nothing has been extruded yet, so whatever the printer is
                    # doing it isn't "printing": show preparing, and log the
                    # sub_status once so it can be given a proper label
                    # (1066 was seen during bed leveling on 2026-10-06).
                    status_code = 15
                    if sub_status not in _logged_sub_status:
                        _logged_sub_status.add(sub_status)
                        log.info(f"[Printer {self.name}] CC2 sub_status {sub_status} before extrusion "
                              f"isn't mapped -- shown as Preparing.")
        elif sub_status in _SUB_STABLE:
            status_code = _SUB_STABLE[sub_status]
        elif remaining is not None and remaining > 0:
            status_code = 3
        else:
            status_code = 0

        # machine_status.status is the printer's top-level mode (codes from
        # Elegoo's elegoo-link SDK, documented in spooler-cc2-research.md).
        # The print_status/sub_status logic above only knows about print
        # phases, so anything outside a print used to show as idle.
        ms_status = ms.get("status")
        # After homing or levelling the printer goes back to status 1 (idle)
        # but leaves sub_status at 2802/2902 ("done") until something else
        # happens. Seen live 2026-11-12: idle + 2902 kept the card on
        # "Leveling". The top-level idle wins over such a leftover.
        if ms_status == 1 and sub_status in _SUB_LEFTOVER_WHEN_IDLE and state_str not in ("printing", "paused"):
            status_code = 0
        if ms_status == 14:                      # emergency stop
            status_code = 14
        elif ms_status == 15:                    # recovering after power loss
            status_code = 12
        elif status_code == 0 and ms_status in _MS_PREPARING:
            status_code = _MS_PREPARING[ms_status]
        elif status_code == 0 and ms_status is not None and ms_status not in _MS_KNOWN_IDLE_OR_HANDLED \
                and ms_status not in _logged_ms_status:
            _logged_ms_status.add(ms_status)
            log.info(f"[Printer {self.name}] CC2 machine_status.status {ms_status!r} not mapped -- "
                  f"showing idle. Please report this on GitHub.")

        self.phase = _cc2_phase(ms_status, sub_status, status_code)

        # Whether the printer has given a real time left during this print (#372).
        if state_str not in ("printing", "paused"):
            self._printer_reported_remaining = False
        elif remaining is not None and remaining > 0:
            self._printer_reported_remaining = True

        if status_code == 0:
            print_duration = 0
            raw_duration = 0
            remaining = 0
        # CC2 doesn't report remaining_time_sec — estimate from file's expected
        # duration when it is missing (including the printing 0 placeholder),
        # until the printer has reported a time of its own in this print: a 0
        # after that is its end burst (#372), and the slicer's leftover would
        # make the time left jump back up. It stays unknown then (#190).
        elif (remaining is None and state_str == "printing" and self._expected_print_time_s > 0
                and not self._printer_reported_remaining):
            remaining = max(0, self._expected_print_time_s - print_duration)
        remaining_num = remaining if remaining is not None else 0

        calc_duration  = 0 if status_code == 0 else print_duration
        calc_remaining = 0 if status_code == 0 else (remaining if remaining is not None else 0)
        total    = calc_duration + calc_remaining
        progress = min(100, round(calc_duration / total * 100)) if total > 0 else 0
        # machine_status.progress is the printer's own percentage (verified live
        # 2026-10-19: steps up 1% at a time and differs from the time-based
        # estimate by 8-12 points because remaining_time_sec only moves in
        # 60 s steps). Prefer it while a print is active; keep the estimate as
        # fallback for firmware that doesn't send it.
        reported = ms.get("progress")
        if (state_str in ("printing", "paused") and status_code != 0
                and isinstance(reported, (int, float)) and not isinstance(reported, bool)
                and 0 <= reported <= 100):
            progress = round(reported)

        new_print = state_str == "printing" and self._prev_state_str not in ("printing", "paused")
        if new_print:
            self._filament_mm_max        = 0.0
            self._extruder_offset        = 0.0
            self._last_extruder          = 0.0
            self._expected_filament_g    = 0.0
            self._expected_print_time_s  = 0
            self._expected_total_layer   = 0
            self._last_active_filament_mm = 0.0

        if state_str:
            self._prev_state_str = state_str

        if state_str in ("printing", "paused"):
            self._request_live_meta(self._current_filename)
        else:
            # The print is over; the next one (even of the same file) asks again.
            self._meta_fetch_filename = ""

        # CC2 MQTT never sends filament_used or reliable gcode_move.extruder.
        # Use time-progress × expected grams (from method 1046) instead.
        if self._expected_filament_g > 0:
            density = self.host.estimate_density(self._current_filename)
            expected_mm = self._expected_filament_g * 10.0 / (math.pi * 0.0875 ** 2 * density)
            just_finished = state_str in ("complete", "standby") and self._prev_state_str in ("printing", "paused")
            if state_str == "printing" and (print_duration + remaining_num) > 0:
                # The share of time drops when the printer raises its time-left
                # estimate mid-print (#62: 71503 -> 59153 mm). Filament already
                # extruded can't come back, so the figure only ever goes up.
                filament_mm = max(self._last_active_filament_mm,
                                  print_duration / (print_duration + remaining_num) * expected_mm)
                self._last_active_filament_mm = filament_mm
            elif just_finished:
                filament_mm = expected_mm
            else:
                filament_mm = self._last_active_filament_mm
        else:
            # Fallback: legacy live tracking (usually 0 for CC2 but kept for safety)
            pushed = _num(ps.get("filament_used"))
            filament_from_push = pushed if pushed is not None else 0
            if filament_from_push > self._filament_mm_max:
                self._filament_mm_max = filament_from_push
            raw_ext_value = _num(gm.get("extruder"))
            raw_ext = raw_ext_value if raw_ext_value is not None else 0
            if raw_ext < self._last_extruder * 0.5 and self._last_extruder > 1.0:
                self._extruder_offset += self._last_extruder
            self._last_extruder = raw_ext
            if (pushed is None and raw_ext_value is None
                    and self._filament_mm_max == 0 and self._extruder_offset == 0):
                filament_mm = None
            else:
                filament_mm = max(self._filament_mm_max, self._extruder_offset + raw_ext)

        led    = s.get("led", {})
        led_on = 1 if (led.get("status", 0) or 0) > 0 else 0

        # CC2 reports the speed as gcode_move.speed_mode (0-3), not speed_factor
        sf = _num(gm.get("speed_factor"))
        mode = gm.get("speed_mode")
        if isinstance(mode, int) and not isinstance(mode, bool) and mode in _SPEED_MODE_FACTOR:
            speed_factor = _SPEED_MODE_FACTOR[mode]
        else:
            speed_factor = sf
        total_layer = _num(ps.get("total_layer"))
        if total_layer is None and self._expected_total_layer:
            total_layer = self._expected_total_layer
        move_speed = _num(gm.get("speed"))

        self.status = {
            "PrintInfo": {
                "Status":         status_code,
                # Verified 2026-10-22 against a real CC2 (Tharje): the printer
                # does push current_layer/total_layer in print_status.
                "CurrentLayer":   _num(ps.get("current_layer")),
                # The 6000 partials don't carry total_layer (only the full
                # 1002 frame does) — the 1046 file metadata's sliced layer
                # count fills the gap (§4b).
                "TotalLayer":     total_layer,
                "CurrentTicks":   progress,
                "TotalTicks":     100,
                "PrintTime":      raw_duration,
                "RemainTime":     remaining,
                "TotalExtrusion": filament_mm,
                "Filename":       self._current_filename,
            },
            "TempOfNozzle":     _num(ext.get("temperature")),
            "TempTargetNozzle": _num(ext.get("target")),
            "TempOfHotbed":     _num(bed.get("temperature")),
            "TempTargetHotbed": _num(bed.get("target")),
            "TempOfBox":        _num(ztemp.get("temperature")),
            "LightStatus":      {"SecondLight": led_on},
            "SpeedFactor":      round(speed_factor * 100) if speed_factor is not None else None,
            # gcode_move.speed is in mm/min, as the firmware reports it (4800 seen live,
            # which is 80 mm/s, the figure on the printer's own display).
            "PrintSpeed":       round(move_speed / 60) if move_speed is not None else None,
            "FanSpeed":         _fan_percents(s.get("fans", {})),
        }

        # Expose canvas tray info so the browser can render filament slots
        ci = s.get("canvas_info", {})
        if ci:
            self.status["canvas_info"] = ci



def setup(core):
    CC2Driver.settings = core.settings
    core.drivers.register(CC2Driver)
