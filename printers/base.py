"""
Base printer connection: core lifecycle, canonical snapshot, state machine,
history, accounting and broadcast.

A contract driver (``PrinterConnection.driver_cls``) owns the protocol and talks
to core through the host callbacks in printers/contract.py.  Built-in protocols
are configured through the driver registry in printers/registry.py.
"""

import asyncio
import contextlib
import json
import logging
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import camera_hub
import config
import eta
import forensics
import gcode
import state
from capabilities import CONTROL_CAPABILITIES
from features import is_enabled
from persistence import (
    FILAMENT_DENSITY, _atomic_write, append_history, attach_deductions,
    dump_raw_message, filament_mm_to_grams, get_history_entry, save_snapshot,
    update_history_entry,
)
from printers.contract import (
    ACTIVE_STATES, END_STATES, KIND_BY_STATE as _KIND_BY_DISPLAY_STATE,
    LEGACY_CODE_BY_STATE, OFFLINE_REASONS, PAUSED_STATES, DriverError,
    STATE_BY_LEGACY_CODE as _DISPLAY_STATE_BY_CODE,
    classify_offline_reason, classify_state_transition, first_num as _first_num,
    is_number, normalize_snapshot, print_state_from_status_code, progress_percent,
)
_progress_percent = progress_percent
import notify as notifylib
from notify.push import load_notif_settings
from snapshot import grab_jpeg
import firmware
import ledger
import service
import dataset
import spaghetti
from printaccount import (
    PrintAccounting, PrintFinishingError, begin_finish, begin_finish_from_store,
    clean_slot_map, clear_active, load_active, save_active_data,
)
from spoolman import (get_spool_density, last_spool_info, lookup_spool_filament_info,
                      spool_filament_info, spoolman_set_location)

log = logging.getLogger(__name__)

# Per-printer lock so get_spool_density() and the info read after it belong to
# the same probe, even when start/end/tray-change lookups overlap in threads.
_spool_probe_locks: dict[str, threading.Lock] = {}
_spool_probe_locks_guard = threading.Lock()


def _probe_spool(printer_id: str) -> tuple[float | None, dict]:
    """Return (density, info) from one Spoolman probe for a printer."""
    with _spool_probe_locks_guard:
        lock = _spool_probe_locks.setdefault(printer_id, threading.Lock())
    with lock:
        density = get_spool_density(printer_id)
        info = last_spool_info(printer_id)
    return density, info


# Raw SDCP-style status codes. Shared by the pure transition classifier below
# and (for PRINTING) by _check_notifications's "was it actively printing"
# checks elsewhere in this file.
#
# 9 (complete) must stay out of ACTIVE: it's a terminal state, and keeping it
# active would make a direct 9 -> printing transition (reprinting without an
# intervening idle poll) look like "already active", so the per-print
# extrusion snapshot reset in _check_print_transition would never fire.
# 11 printer check, 17 resonance test and 22 its completion are steps between
# 10 (file check) and 18 (print start) on CC1 and belong to the print start-up.
ACTIVE_STATUSES   = {1, 2, 3, 4, 7, 10, 11, 12, 13, 15, 16, 17, 18, 19, 20, 21, 22}
PRINTING_STATUSES = {2, 3, 4, 13}
PAUSED_STATUSES   = {5, 6}   # pausing, paused
_END_STATUSES     = {9, 8, 14, 0}

# How long to wait after a print is reported done before taking its history
# picture, so the toolhead's own end-of-print park/home move is out of the
# shot. A guess, not measured against real hardware -- raise it if the
# picture still shows the toolhead blocking the model.
PRINT_PICTURE_DELAY_S = 6.0
LIGHT_SETTLE_S = 2.0          # after switching the light on for a picture, before taking it
# Printer-lifecycle log rate limit: a printer that is deliberately powered
# down for hours must not log its attempt lines every 5 s. Identical messages
# re-log at most once per heartbeat (see PrinterConnection._plog).
_PLOG_HEARTBEAT_S = 600.0
# The hot-nozzle warning stays silent this long after a print ends: the
# nozzle is SUPPOSED to be hot right then, and the cooled event tells the
# rest of the story. Still hot after the grace: warn as usual.
HOT_IDLE_AFTER_PRINT_END_S = 15 * 60
# A hot nozzle must have been idle this long before the warning: a CC1 starting
# a print reports "no print" for a moment between auto-leveling and homing.
HOT_IDLE_SETTLE_S = 60
# After an outage this long, a pre-outage hot reading is old news: the printer
# may have cooled while Spooler was disconnected, so coming back cold must not
# announce a cool-down. Short drops keep the hot state so a cooling across the
# gap is still reported, and the hover latches are never cleared by an outage.
COOLED_STALE_OFFLINE_S = 10 * 60


def classify_print_transition(prev_status, cur_status) -> str | None:
    """Pure legacy wrapper over the canonical state transition classifier."""
    if cur_status is None:
        return None
    prev_state = None if prev_status is None else print_state_from_status_code(prev_status)
    cur_state = print_state_from_status_code(cur_status)
    return classify_state_transition(prev_state, cur_state)


# ── Normalized display state ─────────────────────────────────────────────────
#
# The shared numeric code space lives in printers/contract.py; this logging
# wrapper preserves the one-time unknown-code notice for legacy callers.

_logged_unknown_display_codes: set = set()


def _num_or_zero(value) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return 0.0


def classify_display_state(connected: bool, status_code, busy_between_prints: bool = False) -> str:
    """Map (connected, legacy status code) to the canonical state vocabulary
    (or offline when disconnected)."""
    if not connected:
        return "offline"
    if status_code is None:
        return "idle"
    if busy_between_prints and status_code == 0:
        return "preparing"
    state_str = _DISPLAY_STATE_BY_CODE.get(status_code)
    if state_str is not None:
        return state_str
    if status_code not in _logged_unknown_display_codes:
        _logged_unknown_display_codes.add(status_code)
        log.info(f"[State] Unrecognised raw status code {status_code!r} — showing as 'unknown'. "
              f"Please report this on GitHub (include the printer type) so it can be mapped.")
    return "unknown"


_DRIVER_STORAGE_LOCK = threading.Lock()
_DRIVER_STORAGE_MAX_KEYS = 128
_DRIVER_STORAGE_MAX_VALUE_BYTES = 64 * 1024


class _DriverStorage:
    """Bounded per-printer JSON namespace for a driver's persistent state."""

    def __init__(self, printer_id: str, driver_type: str, plugin_id: str | None = None):
        safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in printer_id) or "_"
        self._safe_type = "".join(c if c.isalnum() or c in "._-" else "_" for c in driver_type) or "driver"
        self._safe_id = safe
        self._plugin_id = ("".join(c if c.isalnum() or c in "._-" else "_" for c in plugin_id)
                           if plugin_id else None)

    def _path(self) -> Path:
        import persistence
        if self._plugin_id:
            from plugins import data as plugin_data
            return (plugin_data.plugin_data_dir(self._plugin_id) / "drivers"
                    / self._safe_type / f"{self._safe_id}.json")
        return persistence.DATA_DIR / "drivers" / self._safe_type / f"{self._safe_id}.json"

    def _load(self) -> dict:
        path = self._path()
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            return {}
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, key: str, default=None):
        if not isinstance(key, str) or not key:
            raise ValueError("storage key must be a non-empty string")
        with _DRIVER_STORAGE_LOCK:
            return self._load().get(key, default)

    def set(self, key: str, value) -> None:
        if not isinstance(key, str) or not key or len(key) > 128:
            raise ValueError("storage key must be a non-empty string up to 128 characters")
        try:
            encoded = json.dumps(value)
        except (TypeError, ValueError) as e:
            raise ValueError(f"storage value is not JSON serializable: {e}") from e
        if len(encoded.encode()) > _DRIVER_STORAGE_MAX_VALUE_BYTES:
            raise ValueError("storage value is too large")
        with _DRIVER_STORAGE_LOCK:
            data = self._load()
            if key not in data and len(data) >= _DRIVER_STORAGE_MAX_KEYS:
                raise ValueError("driver storage is full")
            data[key] = value
            path = self._path()
            path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(path, json.dumps(data, sort_keys=True))

    def delete(self, key: str) -> bool:
        if not isinstance(key, str) or not key:
            raise ValueError("storage key must be a non-empty string")
        with _DRIVER_STORAGE_LOCK:
            data = self._load()
            if key not in data:
                return False
            del data[key]
            path = self._path()
            if data:
                path.parent.mkdir(parents=True, exist_ok=True)
                _atomic_write(path, json.dumps(data, sort_keys=True))
            else:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
            return True


class _DriverHost:
    """Host callbacks handed to a contract driver; every side effect stays in core."""

    def __init__(self, printer: "PrinterConnection"):
        self.printer = printer
        self.storage = printer._driver_storage

    async def update(self, snapshot: dict, *, check_transition: bool = True) -> None:
        await self.printer._apply_snapshot(snapshot, check_transition=check_transition)

    def mark_seen(self) -> None:
        self.printer._mark_seen()

    async def broadcast(self) -> None:
        await self.printer._broadcast_state()

    async def send_cmd(self, cmd: int, data: dict | None = None) -> bool:
        # Connection-level send_cmd entry point (tests patch it); driver ->
        # host -> connection -> driver send.
        return await self.printer.send_cmd(cmd, data if data is not None else {})

    def connected(self) -> None:
        p = self.printer
        p.connected = True
        p._session_connected = True
        p._mark_online()
        p._mark_seen()
        try:
            loop = asyncio.get_running_loop()
            loop.run_in_executor(None, p._sync_spoolman_locations)
        except RuntimeError:
            pass

    def is_connected(self) -> bool:
        return bool(self.printer.connected)

    def disconnect_reason(self, reason: str) -> None:
        if reason not in OFFLINE_REASONS:
            reason = "error"
        self.printer._driver_reason = reason
        self.printer._mark_offline(reason)

    def update_metadata(self, **fields) -> None:
        """Apply non-status metadata (attrs, camera) before any status frame."""
        p = self.printer
        attrs = fields.get("attrs")
        if isinstance(attrs, dict):
            p.attrs = attrs
            mbid = attrs.get("MainboardID")
            if mbid and not p.mainboard_id:
                p.mainboard_id = mbid
        if "camera_url" in fields:
            p._schedule_camera_url(fields.get("camera_url"))
        if "camera_connected" in fields:
            p.camera_connected = fields["camera_connected"]

    async def file_list(self, files: list, error: str | None = None) -> None:
        msg = {"type": "file_list", "printer_id": self.printer.id, "files": list(files)}
        if error is not None:
            msg["error"] = error
        await state.broadcast_to_browsers(msg)

    async def file_info(self, data: dict) -> None:
        msg = {"type": "file_info", "printer_id": self.printer.id}
        if isinstance(data, dict):
            msg.update(data)
        await state.broadcast_to_browsers(msg)

    async def message(self, text: str, error: bool = False) -> None:
        await state.broadcast_to_browsers({
            "type": "error" if error else "info",
            "printer_id": self.printer.id,
            "message": text,
        })

    def capture_raw(self, surface: str, payload, **meta) -> None:
        """Route a frame through forensics and the optional raw dump.
        `dump_surface` can name a more specific source for the debug dump
        (CC2 includes the MQTT topic there) without changing the forensics
        transport."""
        p = self.printer
        direction = str(meta.get("direction", "rx"))
        try:
            dump_raw_message(p.id, meta.get("dump_surface", surface), payload,
                             direction=direction)
            forensics.record_wire(
                p.id, surface, direction, payload,
                decoded=meta.get("decoded"),
                method=meta.get("method"),
                correlation_id=meta.get("correlation_id"),
                print_id=meta.get("print_id", p.forensic_print_id()),
            )
        except Exception:
            pass

    def estimate_density(self, filename: str) -> float:
        return self.printer._estimate_density(filename)

    def file_learned(self, filename: str, meta: dict) -> None:
        self.printer._meta_memo = None
        self.printer._fill_last_estimate(filename, meta)

    def cached_file_meta(self, filename: str) -> dict:
        return gcode.cached_meta(filename)

    def parse_file_meta(self, path, filename: str) -> dict:
        return gcode.meta_for_file(path, filename)

    def filament_tools(self, meta: dict) -> list[dict]:
        return gcode.filament_tools(meta)

    def make_upload_temp_path(self, prefix: str = "", suffix: str = ""):
        import uploads
        return uploads.UPLOAD_DIR / f"{prefix}{uuid.uuid4().hex}{suffix}"

    def forensic_record(self, kind: str, name: str, payload) -> None:
        p = self.printer
        forensics.record(f"printer.{p.printer_type}", kind, name, payload,
                         printer_id=p.id, print_id=p.forensic_print_id())


class PrinterConnection:
    driver_cls: Any = None
    retry_backoff: bool = True
    # The print statuses that mean "levelling the bed", in this driver's own
    # numbering (see each driver). None known: never reported as levelling.
    LEVELLING_STATUSES: frozenset[int] = frozenset()
    # True where the printer's filament figure is an estimate for the whole file
    # rather than a counter: a stopped print then keeps only what was seen while
    # it ran, not the closing figure.
    estimated_filament: bool = False
    @property
    def start_error(self) -> str:
        """Why the driver refused the last start, exposed for actions/queue."""
        return str(getattr(self.driver, "start_error", "") or "")

    @start_error.setter
    def start_error(self, value) -> None:
        if self.driver is not None:
            self.driver.start_error = value

    # Read-only aliases for the "upload" and "light" capabilities, kept for
    # 2.x consumers until 3.0. The capability set is the only declaration.
    @property
    def supports_upload(self) -> bool:
        return "upload" in self.capabilities

    @property
    def supports_light(self) -> bool:
        return "light" in self.capabilities
    # Filament slots in the printer's tray unit (Canvas/AMS); 0 when it has
    # none. Drivers that do override it — consumers read the canonical key
    # instead of checking the printer brand.
    tray_slots: int = 0
    # Advanced control (T12). Empty until the protocol commands are verified on
    # a real printer; see control.py for how they are checked.
    capabilities: frozenset = frozenset()   # names in capabilities.py; see that registry for the meaning of each
    limits: dict = {}                       # {"nozzle": {"max": 300, "assumed": True}, ...}
    controls_verified: bool = False
    silence_timeout_s: float | None = None
    upload_unsupported_reason: str = "File upload is not supported for this printer type."

    def _driver_or_none(self):
        return getattr(self, "driver", None)

    async def _driver_op(self, name: str, *args, default=False, **kwargs):
        driver = self._driver_or_none()
        fn = getattr(driver, name, None) if driver is not None else None
        if not callable(fn):
            if driver is None or getattr(self, "_plugin_driver", False):
                return default
            raise AttributeError(name)
        try:
            return await fn(*args, **kwargs)
        except DriverError:
            raise
        except Exception as e:
            if getattr(self, "_plugin_driver", False):
                message = str(e).strip() or f"{name} failed"
                raise DriverError(message) from e
            raise

    async def set_temperature(self, heater: str, target: float) -> bool:
        return await self._driver_op("set_temperature", heater, target)

    async def set_fan(self, fan: str, percent: int) -> bool:
        return await self._driver_op("set_fan", fan, percent)

    async def move_axis(self, axis: str, distance_mm: float) -> bool:
        return await self._driver_op("move_axis", axis, distance_mm)

    async def home(self, axes: str = "XYZ") -> bool:
        return await self._driver_op("home", axes)

    async def auto_level(self) -> bool:
        return await self._driver_op("auto_level")

    async def pid_calibrate(self, target: int) -> bool:
        return await self._driver_op("pid_calibrate", target)

    async def shaper_calibrate(self) -> bool:
        return await self._driver_op("shaper_calibrate")

    async def heaters_off(self, heaters: list) -> bool:
        return await self._driver_op("heaters_off", heaters)

    def __init__(
        self,
        printer_id: str,
        ip: str,
        name: str,
        mainboard_id: str = "",
        printer_type: str = "",
        access_code: str = "",
    ):
        self.id           = printer_id
        self.ip           = ip
        self.name         = name
        self.mainboard_id = mainboard_id
        self.printer_type = printer_type
        self.access_code  = access_code
        self._snapshot: dict | None = None
        self._last_print_state: str | None = None
        self._last_legacy_code: int | None = None
        self._driver_reason: str | None = None
        self._session_connected = False
        self._silence_drop = False
        self._prev_active_tray_id = -2
        self._driver_storage = _DriverStorage(
            printer_id, printer_type, plugin_id=getattr(self, "_plugin_id", None))
        self.driver: Any = None
        self._driver_metadata: Any = None
        driver_cls = getattr(type(self), "driver_cls", None)
        driver_factory = getattr(self, "driver_factory", None)
        metadata = getattr(self, "driver_metadata", None)
        if metadata is None and driver_cls is not None:
            metadata = driver_cls.metadata()
        if metadata is not None and (driver_cls is not None or driver_factory is not None):
            self._driver_metadata = metadata
            meta = metadata
            self.capabilities = frozenset(meta.capabilities or self.capabilities)
            self.limits = dict(meta.limits)
            self.controls_verified = meta.controls_verified
            self.estimated_filament = meta.estimated_filament
            self.tray_slots = meta.tray_slots
            self.LEVELLING_STATUSES = meta.levelling_statuses or self.LEVELLING_STATUSES
            self.silence_timeout_s = meta.silence_timeout_s
            self.retry_backoff = bool(getattr(meta, "retry_backoff", self.retry_backoff))
            if meta.upload_unsupported_reason:
                self.upload_unsupported_reason = meta.upload_unsupported_reason
            config_dict = {
                "id": printer_id, "ip": ip, "name": name,
                "mainboard_id": mainboard_id, "access_code": access_code,
            }
            if driver_cls is not None:
                self.driver = driver_cls(config_dict, None)
            else:
                if driver_factory is None:
                    raise TypeError("plugin driver is missing its factory")
                self.driver = driver_factory(config_dict)
                if self.driver is None:
                    raise TypeError("driver factory returned no driver")
                for attr in ("silence_timeout_s", "upload_unsupported_reason"):
                    if getattr(self.driver, attr, None) is None:
                        setattr(self.driver, attr, getattr(meta, attr))
        # The class set is the default; a connection may narrow or extend it
        # after it knows the firmware, so capabilities are per connection.
        if not isinstance(getattr(self, "capabilities", None), frozenset):
            self.capabilities = frozenset(self.capabilities)
        self.host: Any = _DriverHost(self) if self.driver is not None else None
        if self.driver is not None:
            self.driver.host = self.host
        self._host = self.host
        self.connected    = False
        # Why the last connection attempt failed, as a code (see
        # classify_offline_reason); cleared by a successful connect. Exposed
        # only while disconnected, and never the exception's message.
        self.offline_reason: str | None = None
        self.offline_since: float | None = None   # epoch seconds, start of this outage
        self.status: dict = {}
        self.attrs: dict  = {}
        self.camera_url: str | None = None
        self._bad_camera_url: str | None = None
        self._camera_checked_ip: str | None = None
        self._camera_tasks: set[asyncio.Task] = set()
        # True/False when the protocol actually reports whether a camera
        # module is physically connected (currently CC2 only, via
        # external_device.camera); None when the protocol doesn't report
        # this at all, so the frontend can tell "known disconnected" apart
        # from "unknown" instead of assuming disconnected by default.
        self.camera_connected: bool | None = None
        self.filament_density: float = FILAMENT_DENSITY
        # Densities learned from Spoolman this session, keyed by spool id. A
        # density pinned on a print accounting is separate and survives restarts.
        self._spool_densities: dict = {}
        self._task: asyncio.Task | None = None
        # Light on when a print starts, off when it ends (per-printer option).
        self.auto_light: bool = False
        self._offline_task: asyncio.Task | None = None   # delayed "printer offline" notice
        self._offline_notified = False
        # Set by the power channel when it switches the plug off on purpose: the
        # delayed offline notice is suppressed until this moment.
        self._expected_offline_until: float = 0.0
        self._last_print_status = None
        self._print_start_time: float | None = None
        # Filament bookkeeping for the print in progress (None between prints);
        # saved to disk so a Spooler restart mid-print neither loses nor repeats it.
        self._acct: PrintAccounting | None = None
        # A finished print whose history write failed; retried on the next poll
        # without repeating the end-of-print side effects.
        self._pending_finish: dict | None = None
        # (filename, monotonic_at, metadata) — one small cache read per new
        # filename / minute, never one per browser broadcast; the planned
        # grams and the slicer pauses both come out of it.
        self._meta_memo: tuple | None = None
        # Previous time-left figure, for the large-revision log below.
        self._last_remaining: int | None = None
        self._eta_shadow: eta.Shadow | None = None    # #158 step 1: the file's time left, logged only
        self._eta_file: str | None = None
        self._acct_saved_at = 0.0
        self._acct_saved_mm = 0.0
        self._acct_seq_lock = threading.Lock()
        self._acct_write_lock = threading.Lock()
        self._acct_save_seq = 0
        self._acct_written_seq = 0
        self._acct_pending_snapshot: tuple[int, dict] | None = None
        self._acct_save_task: asyncio.Task | None = None
        self._book_tasks: set[asyncio.Task] = set()     # parts waiting for their write (#142)
        # Per-message outage-log rate limiting (see _plog).
        self._plog_seen: dict[str, float] = {}
        # Highest layer count seen during the print in progress -- some
        # protocols reset TotalLayer/CurrentLayer to 0 on the very status
        # update that reports the print as finished, so the "end" event's own
        # pi would otherwise lose the layer count right when it's needed for
        # history.
        self._max_total_layer: float = 0.0
        self._max_current_layer: float = 0.0
        self._notif_state: dict = {
            "last_status":      None,
            "nozzle_idle_fired": False,
            "nozzle_hot_seen":  False,
            "nozzle_cool_latched": False,
            "bed_hot_seen":     False,
            "bed_cool_latched": False,
            "layer_fired":      False,
            "layer_seen":       None,
            "nozzle_hot_fired": False,
        }
        self.state_reason: dict | None = None
        # A fault reported while the printer is neither printing nor in any
        # print-related pause/stop/error state -- e.g. a standalone bed
        # levelling/calibration run that fails. state_reason only exists for
        # print-flow states (see _update_state_reason), so without this a
        # fault like that would never be noticed. Same shape as state_reason
        # minus "kind"/"initiated_by" (always the printer, there's no print
        # command to attribute it to).
        self.standalone_fault: dict | None = None
        # Short label for what a "preparing" printer is doing right now
        # ("Leveling", "Homing", ...); "" when the protocol can't say.
        self.phase: str = ""
        self._last_spooler_cmd_at: float | None = None
        self._current_print_pauses: list = []
        # Who started the current print (Spooler username), for the history entry.
        # Set by the start action just before the printer reports the print, then
        # captured when the "print started" event fires.
        self._pending_owner: str | None = None
        self._pending_job_id: str | None = None   # the queue job starting this print, if any
        self._pending_labels: dict | None = None  # that job's reference/project/note, carried at start
        self._pending_started_by: str | None = None  # who pressed start on that queue job
        self._pending_leveling: bool | None = None   # the levelling a Spooler start asked for (#315)
        self._pending_slot_map: list[dict] | None = None  # the tool -> Canvas tray map a Spooler start sent
        self._pending_via: str | None = None          # the API key name it came through, when one sent it
        self._current_print_owner: str | None = None
        self._current_print_via: str | None = None
        # Epoch seconds (not an ISO string) deliberately — the frontend does
        # "how long ago was this" math against it, which an ISO string without
        # a timezone suffix (as time.strftime("%Y-%m-%dT%H:%M:%S") produces
        # elsewhere in this file) would make ambiguous across server/browser
        # timezones. Updated in _broadcast_state(), not here, so it reflects
        # the last time we actually heard from the printer, not construction.
        self.last_seen: float | None = None

    # ── Canonical snapshot and print-state transitions ─────────────────────────

    @property
    def _last_print_status(self):
        return self._last_legacy_code

    @_last_print_status.setter
    def _last_print_status(self, value):
        if value is None:
            self._last_legacy_code = None
            self._last_print_state = None
        elif isinstance(value, str):
            self._last_print_state = value
            self._last_legacy_code = LEGACY_CODE_BY_STATE.get(value)
        else:
            self._last_legacy_code = value
            self._last_print_state = print_state_from_status_code(value)

    def _set_last_print_state(self, state: str, raw_code=None) -> None:
        self._last_print_state = state
        if is_number(raw_code):
            self._last_legacy_code = raw_code
        else:
            self._last_legacy_code = LEGACY_CODE_BY_STATE.get(state)

    def snapshot(self) -> dict:
        """The current canonical snapshot from the driver."""
        if self._snapshot is not None:
            return self._snapshot
        if self.driver is not None:
            translate = getattr(self.driver, "translate_status", None)
            if translate is not None:
                return normalize_snapshot(translate(self.status, self.attrs, self.connected))
        return normalize_snapshot(None)

    def _raw_status_code(self, snapshot: dict):
        raw = snapshot.get("raw_status") if isinstance(snapshot, dict) else None
        if isinstance(raw, dict):
            pi = raw.get("PrintInfo")
            if isinstance(pi, dict):
                code = pi.get("Status")
                if is_number(code):
                    return code
        return None

    def _apply_camera_url(self, raw, url) -> None:
        if url is None:
            if raw and raw != self._bad_camera_url:
                log.warning("[Printer %s] Ignoring a camera URL that is not this printer's "
                            "address or an allowed camera host", self.id)
            self._bad_camera_url = raw or None
            self.camera_url = None
            self._camera_checked_ip = self.ip if raw else None
            return
        self._bad_camera_url = None
        self.camera_url = url
        self._camera_checked_ip = self.ip

    def _set_camera_url(self, raw) -> None:
        if not raw:
            self._apply_camera_url(None, None)
            return
        if raw == self.camera_url and self._camera_checked_ip == self.ip:
            return
        if raw == self._bad_camera_url and self._camera_checked_ip == self.ip:
            return
        url = camera_hub.validate_camera_url(raw, self.ip)
        self._apply_camera_url(raw, url)

    async def _set_camera_url_async(self, raw) -> None:
        if not raw:
            self._apply_camera_url(None, None)
            return
        if raw == self.camera_url and self._camera_checked_ip == self.ip:
            return
        if raw == self._bad_camera_url and self._camera_checked_ip == self.ip:
            return
        url = await asyncio.to_thread(camera_hub.validate_camera_url, raw, self.ip)
        self._apply_camera_url(raw, url)

    def _schedule_camera_url(self, raw) -> None:
        if not raw:
            self._apply_camera_url(None, None)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._set_camera_url(raw)
            return
        task = loop.create_task(self._set_camera_url_async(raw))
        self._camera_tasks.add(task)
        task.add_done_callback(self._camera_tasks.discard)

    async def _apply_snapshot(self, snapshot: dict, *, check_transition: bool = True) -> None:
        """Core reaction to one driver snapshot: store it, update the legacy
        browser shape, run the state machine and broadcast."""
        incoming = snapshot if isinstance(snapshot, dict) else {}
        snap = normalize_snapshot(incoming)
        self._snapshot = snap
        if "raw_status" in incoming and isinstance(incoming.get("raw_status"), dict):
            self.status = incoming["raw_status"]
        if isinstance(incoming.get("attrs"), dict):
            self.attrs = incoming["attrs"]
            mbid = self.attrs.get("MainboardID")
            if mbid and not self.mainboard_id:
                self.mainboard_id = mbid
        if "camera_url" in incoming:
            await self._set_camera_url_async(snap.get("camera_url"))
        if "camera_connected" in incoming:
            self.camera_connected = snap.get("camera_connected")
        self.phase = snap.get("phase") or ""
        self._mark_seen()
        self._note_firmware()
        raw_status = snap.get("raw_status") if isinstance(snap.get("raw_status"), dict) else None
        canvas_info = raw_status.get("canvas_info") if raw_status else None
        self._observe_canvas_info(canvas_info, snap.get("canvas"))
        snap_print = snap.get("print") or {}
        if snap_print.get("time_remaining_s") is not None:
            self._note_remaining_estimate(snap_print["time_remaining_s"], snap_print.get("layer"))
        if check_transition:
            await self._check_print_transition()
        await self._broadcast_state()

    def _observe_canvas_info(self, raw_ci=None, snapshot_canvas: dict | None = None) -> None:
        """Core reaction to a Canvas change: record it and move the accounting
        to the newly active tray.  Works from either the legacy raw canvas_info
        or the canonical snapshot canvas."""
        if not (isinstance(raw_ci, dict) and raw_ci) and not isinstance(snapshot_canvas, dict):
            return
        if isinstance(raw_ci, dict) and "active_tray_id" in raw_ci:
            active = raw_ci.get("active_tray_id", -1)
        elif isinstance(snapshot_canvas, dict):
            active = snapshot_canvas.get("active_tray", -1)
        else:
            active = -1
        try:
            active = int(active)
        except (TypeError, ValueError):
            active = -1
        if active == self._prev_active_tray_id:
            return
        prev_active = self._prev_active_tray_id
        self._prev_active_tray_id = active
        from_idle = prev_active < 0
        spool_id = (state.tray_map.get(self.id) or {}).get(str(active)) if active >= 0 else None
        forensics.record(f"printer.{self.printer_type}", "state", "active_tray_changed",
                         {"previous": prev_active, "active_tray": active,
                          "spool_id": spool_id, "from_idle": from_idle},
                         printer_id=self.id, print_id=self.forensic_print_id())
        self._on_tray_change(spool_id, from_idle=from_idle)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            log.debug("[Printer %s] no running loop; density refresh skipped", self.name)
        else:
            loop.run_in_executor(None, self._update_filament_density)
        log.info(f"[Printer {self.name}] Active tray changed → {active}, spool {spool_id}")

    def _sync_spoolman_locations(self) -> None:
        """On connect, push all tray-linked spool locations to Spoolman."""
        for spool_id in (state.tray_map.get(self.id) or {}).values():
            if spool_id is not None:
                spoolman_set_location(spool_id, self.id)

    # ── Public interface ───────────────────────────────────────────────────────

    def mark_spooler_command(self) -> None:
        """Call whenever Spooler itself sends a pause/stop command, so a
        pause/stop state observed shortly after can be attributed to
        "spooler" rather than "printer" or "unknown"."""
        self._last_spooler_cmd_at = time.time()

    def _protocol_reason_hint(self) -> dict | None:
        """Protocol-specific reason info when available (e.g. Moonraker's
        print_stats.message, CC2's error_code). A driver's own reason_hint()
        is consulted when present; a connection subclass may override this.
        Return a dict with any of "code", "category", "message", "raw" — or
        None if this protocol doesn't currently surface anything for the
        printer's present state. Must never guess: only return fields actually
        present in the payload, exactly as reported.
        """
        if self.driver is not None:
            fn = getattr(self.driver, "reason_hint", None)
            if callable(fn):
                return fn()
        return None

    def diagnostic_capture_fields(self, probe_id: str) -> dict:
        """Allowlisted sanitized fields for a diagnostic capture probe (#371).
        Protocol-specific fields live on the driver; never raw frames."""
        driver = self.driver
        fn = getattr(driver, "diagnostic_capture_fields", None) if driver is not None else None
        if callable(fn):
            return fn(probe_id)
        return {}

    def _is_busy_between_prints(self) -> bool:
        """CC1 reports a machine-level mode in CurrentStatus alongside the
        print status. When PrintInfo.Status says idle but the machine is doing
        something else (self-check 4, auto-leveling 5, resonance test 6, busy
        7, file check 8, homing 9, filament unload 10, PID 11), the printer is
        busy, not plain idle. Per Elegoo's SDK the first entry is used, or the
        second when the first is 2 (file transfer). Other protocols never
        populate CurrentStatus, so this is a harmless no-op for them."""
        arr = self.status.get("CurrentStatus")
        if not isinstance(arr, list) or not arr:
            return False
        mode = arr[1] if arr[0] == 2 and len(arr) > 1 else arr[0]
        return mode in (4, 5, 6, 7, 8, 9, 10, 11)

    def _machine_idle(self) -> bool:
        """The machine-level mode (CC1's CurrentStatus) says idle, or the
        protocol doesn't report one. 1 (printing) counts as not idle here, so
        a print that is starting isn't taken for an idle printer."""
        arr = self.status.get("CurrentStatus")
        if not isinstance(arr, list) or not arr:
            return True
        mode = arr[1] if arr[0] == 2 and len(arr) > 1 else arr[0]
        return mode == 0

    def _legacy_pi_from_snapshot(self, snapshot: dict) -> dict:
        pi: dict = {}
        raw = snapshot.get("raw_status")
        if isinstance(raw, dict) and isinstance(raw.get("PrintInfo"), dict):
            pi.update(raw["PrintInfo"])
        p = snapshot.get("print") or {}
        if "Status" not in pi:
            state_name = snapshot.get("state")
            pi["Status"] = LEGACY_CODE_BY_STATE.get(state_name) if isinstance(state_name, str) else None
        if p.get("filename") is not None:
            pi["Filename"] = p["filename"]
        if p.get("layer") is not None:
            pi["CurrentLayer"] = p["layer"]
        if p.get("total_layer") is not None:
            pi["TotalLayer"] = p["total_layer"]
        if p.get("time_elapsed_s") is not None:
            pi["PrintTime"] = p["time_elapsed_s"]
        if p.get("time_remaining_s") is not None:
            pi["RemainTime"] = p["time_remaining_s"]
        if p.get("time_total_s") is not None:
            pi["TotalTicks"] = p["time_total_s"]
        if p.get("filament_mm") is not None:
            pi["TotalExtrusion"] = p["filament_mm"]
        return pi

    def _decoded_printinfo(self) -> dict:
        """Legacy-shaped PrintInfo for existing accounting/UI helpers.

        A driver may decode its own protocol payload; drivers that only
        publish a canonical snapshot still get the fields derived from it."""
        if self.driver is not None:
            decoder = getattr(self.driver, "decoded_printinfo", None)
            if decoder is not None:
                return decoder(self.status)
        if self._snapshot is not None:
            return self._legacy_pi_from_snapshot(self._snapshot)
        return {}

    def _series_reason_hint(self) -> dict | None:
        if self.driver is not None and self._snapshot is not None:
            return self._snapshot.get("reason")
        return self._protocol_reason_hint()

    def _live_estimate_mm_for_snapshot(self, snapshot: dict, filename: str, state: str) -> float | None:
        p = snapshot.get("print") or {}
        if p.get("filament_mm") is not None or not filename or state not in ("printing", "pausing", "paused"):
            return None
        total = max(p.get("total_layer") or 0, self._max_total_layer)
        if total <= 0:
            return None
        file_mm = self._file_mm(filename)
        if file_mm <= 0:
            return None
        layer = max(p.get("layer") or 0, self._max_current_layer)
        return file_mm * min(1.0, layer / total)

    def to_dict(self) -> dict:
        snapshot = self.snapshot()
        p = snapshot.get("print") or {}
        filename = p.get("filename") or (self._acct.filename if self._acct is not None else "") or ""
        display_state = "offline" if not self.connected else (snapshot.get("state") or "idle")
        estimated_mm = self._live_estimate_mm_for_snapshot(snapshot, filename, display_state)
        has_estimate = estimated_mm is not None
        counter_mm = p.get("filament_mm")
        filament_mm = estimated_mm if has_estimate else counter_mm
        filament_g = (filament_mm_to_grams(filament_mm, self._display_density())
                      if filament_mm is not None else None)
        pauses, pause_layers = self._pauses(filename)
        raw = snapshot.get("raw_status")
        status = raw if isinstance(raw, dict) else (
            {**self.status, "PrintInfo": self._decoded_printinfo()} if "PrintInfo" in self.status else self.status
        )
        caps = self.capabilities
        temps_block = snapshot.get("temps") or {}
        fans_block = snapshot.get("fans") or {}

        def temp(cap: str, key: str):
            if not self.connected or cap not in caps:
                return None
            return temps_block.get(key)

        def fan(cap: str):
            if not self.connected or cap not in caps:
                return None
            return fans_block.get(cap.removeprefix("fan_"))

        layer = p.get("layer") if "layer" in caps else None
        total_layer = p.get("total_layer") if "layer" in caps else None
        progress = p.get("progress")
        if not is_number(progress):
            progress = 0
        elapsed = p.get("time_elapsed_s")
        time_elapsed = elapsed if is_number(elapsed) else 0
        canvas = snapshot.get("canvas")
        fw_tested = self._firmware_tested(self.firmware_version)
        fw_note = self._firmware_note(self.firmware_version)
        return {
            "id":              self.id,
            "ip":              self.ip,
            "name":            self.name,
            "printer_type":    self.printer_type,
            "has_access_code": bool(self.access_code),
            "mainboard_id":    self.mainboard_id,
            "connected":       self.connected,
            "offline_reason":  None if self.connected else self.offline_reason,
            "offline_since":   None if self.connected else self.offline_since,
            "status":          status,
            "state":           display_state,
            "state_reason":    self.state_reason,
            "standalone_fault": self.standalone_fault,
            "phase":           ((snapshot.get("phase") or None) if self.connected else None),   # stale once the printer is gone
            "last_seen":       self.last_seen,
            "firmware_version": self.firmware_version,
            "firmware_tested":  fw_tested,
            "firmware_note":    fw_note,
            # The server's clock when this was sent, so a browser whose clock
            # differs can compare last_seen against the server's "now".
            "server_time":     time.time(),
            "attrs":           self.attrs,
            "camera_url":      self.camera_url,
            "camera_connected": self.camera_connected,
            "supports_upload": self.supports_upload,
            "supports_light":  self.supports_light,
            "auto_light":      self.auto_light and self.supports_light,
            "capabilities":    sorted(self.capabilities),
            "control_available": bool(self.capabilities & CONTROL_CAPABILITIES),
            "limits":          self.limits,
            "controls_verified": self.controls_verified,
            "upload_unsupported_reason": None if self.supports_upload else self.upload_unsupported_reason,
            "spaghetti":       spaghetti.status_for(self.id),
            "dataset":         dataset.status_for(self.id),
            "filament_mm":     round(filament_mm, 1) if filament_mm is not None else None,
            "filament_g":      filament_g,
            "filament_estimated": has_estimate,
            "filename":           filename,
            "filament_planned_g": self._planned_grams(filename),
            "filament_notice":    state.filament_notices.get(self.id),
            "spool_estimates":    state.spool_estimates.get(self.id),
            "gcode_pauses":       pauses,
            "gcode_layers":       pause_layers,
            "gcode_events":       self._events(filename),
            "slot_map":           [dict(x) for x in self._acct.slot_map] if self._acct is not None and self._acct.slot_map else None,
            "eta":                self._eta_view(pauses),
            "warmup":             state.warmups.get(self.id),
            "planned":            state.planned.get(self.id),
            "nozzle_temp":     temp("temp_nozzle", "nozzle"),
            "nozzle_target":   temp("temp_nozzle", "nozzle_target"),
            "bed_temp":        temp("temp_bed", "bed"),
            "bed_target":      temp("temp_bed", "bed_target"),
            "chamber_temp":    temp("temp_chamber", "chamber"),
            "chamber_target":  temp("temp_chamber", "chamber_target"),
            "fan_part":        fan("fan_part"),
            "fan_aux":         fan("fan_aux"),
            "fan_chamber":     fan("fan_chamber"),
            "progress":        progress,
            "layer":           layer,
            "total_layer":     total_layer,
            "time_remaining":  p.get("time_remaining_s") if is_number(p.get("time_remaining_s")) else None,
            "time_total":      p.get("time_total_s") if is_number(p.get("time_total_s")) else None,
            "planned_time_s":  gcode.planned_time_s(self._file_meta(p.get("filename") or "")),
            "levelling":       bool(self.connected and snapshot.get("levelling")),
            "time_elapsed":    time_elapsed,
            "speed_factor":    snapshot.get("speed_factor"),
            "tray_slots":      self.tray_slots,
            "canvas":          canvas,
            "tray_spools":     list(state.tray_spools.get(self.id) or []),
            "tray_choices":    {k: list(v) for k, v in (state.tray_choices.get(self.id) or {}).items()},
        }

    def print_context(self) -> dict:
        """The running print's session facts, for the print registry.

        Public on purpose: the registry reads this instead of the printer's
        private fields. The layer counts are None when the printer has not
        reported them and 0 when it reported 0 (#190)."""
        acct = self._acct
        snap_print = self.snapshot().get("print") or {}
        current = snap_print.get("layer")
        total = snap_print.get("total_layer")
        started = acct.started_at if acct is not None else None
        if started is None:
            started = self._print_start_time
        return {
            "print_id": acct.print_id if acct is not None else None,
            "job_id": acct.job_id if acct is not None else None,
            "owner": self._current_print_owner,
            "via": self._current_print_via,
            "started_at": started,
            "current_layer": current if isinstance(current, (int, float)) and not isinstance(current, bool) else None,
            "total_layers": total if isinstance(total, (int, float)) and not isinstance(total, bool) else None,
            "pauses": [dict(p) for p in self._current_print_pauses],
            "labels": dict(acct.labels) if acct is not None else {},
        }

    def forensic_print_id(self) -> str | None:
        """The running print's id for a forensics record, if a print is active."""
        acct = getattr(self, "_acct", None)
        return getattr(acct, "print_id", None) if acct is not None else None

    async def save_accounting_now(self) -> None:
        """Called when Spooler shuts down: write the running print's filament
        figures to disk now, so a restart carries on from here."""
        if self._acct is not None:
            self._observe_extrusion()
            await self._flush_accounting(force=True)

    RETRY_DELAY_S = 5.0
    RETRY_MAX_S = 60.0

    def stop(self) -> None:
        if self._offline_task is not None:
            self._offline_task.cancel()
            self._offline_task = None
        if self._task:
            self._task.cancel()

    async def aclose(self) -> None:
        """Cancel the session, await its driver cleanup and keep the config."""
        if self._offline_task is not None:
            self._offline_task.cancel()
            self._offline_task = None
        task = self._task
        self._task = None
        current = asyncio.current_task()
        if task is not None and task is not current:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if self.driver is not None:
            with contextlib.suppress(Exception):
                await self.driver.close()
        if self.connected:
            self.connected = False
            with contextlib.suppress(Exception):
                await self._broadcast_state()

    async def close(self) -> None:
        await self.aclose()

    def _silence_timeout(self) -> float | None:
        driver = self.driver
        timeout = getattr(driver, "silence_timeout_s", None) if driver is not None else None
        if timeout is None:
            timeout = getattr(self, "silence_timeout_s", None)
        return timeout

    def _watchdog_enabled(self) -> bool:
        timeout = self._silence_timeout()
        return self.driver is not None and timeout is not None and timeout > 0

    def _retry_delay(self, attempt: int) -> float:
        if self.driver is None or not self.retry_backoff:
            return self.RETRY_DELAY_S
        return min(self.RETRY_DELAY_S * (2 ** min(attempt, 10)), self.RETRY_MAX_S)

    async def _silence_watchdog(self, session_task: asyncio.Task) -> None:
        timeout = self._silence_timeout()
        if not timeout or timeout <= 0:
            return
        tick = min(1.0, max(0.01, float(timeout) / 5.0))
        while True:
            await asyncio.sleep(tick)
            if session_task.done():
                return
            if not self.connected or self.last_seen is None:
                continue
            if time.time() - self.last_seen > timeout:
                log.info(f"[Printer {self.name}] No answer for {timeout:g} s — marking disconnected")
                self._silence_drop = True
                self.connected = False
                self._mark_offline("silent")
                await self._broadcast_state()
                if self.driver is not None:
                    with contextlib.suppress(Exception):
                        await self.driver.close()
                session_task.cancel()
                return

    async def start(self) -> None:
        attempt = 0
        try:
            while True:
                self._silence_drop = False
                self._session_connected = False
                session = asyncio.create_task(self.connect())
                watchdog = None
                if self._watchdog_enabled():
                    watchdog = asyncio.create_task(self._silence_watchdog(session))
                try:
                    await session
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if current is not None and current.cancelling():
                        raise
                    if not self._silence_drop:
                        raise
                except Exception as e:
                    log.warning(f"[Printer {self.name}] Session error: {type(e).__name__}")
                    if self._driver_reason is None:
                        self._mark_offline(classify_offline_reason(e))
                finally:
                    if watchdog is not None:
                        watchdog.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await watchdog
                # The status-frame path arms the offline timer too, but a
                # printer that is already down sends no frames: without this,
                # printer_offline/printer_online stay silent around a
                # Spooler restart (observed live 2026-11-28).
                self._track_connection_for_notifications()
                if self._session_connected or self.connected:
                    attempt = 0
                delay = self._retry_delay(attempt)
                if not self.connected:
                    self._plog(f"Retrying in {delay:g} s …")
                    attempt += 1
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            pass
        finally:
            if self.driver is not None:
                with contextlib.suppress(Exception):
                    await self.driver.close()

    def _plog(self, msg: str) -> None:
        """Log a printer-lifecycle line, but at most once per heartbeat while
        the same message repeats: a deliberately powered-down printer used to
        write three lines every 5 s for as long as it stayed off. A changed
        message (reconnect, a new error) logs immediately."""
        seen = self._plog_seen.get(msg)
        now = time.monotonic()
        if seen is None or now - seen >= _PLOG_HEARTBEAT_S:
            log.info(f"[Printer {self.name}] {msg}")
            self._plog_seen[msg] = now

    def _mark_offline(self, reason: str) -> None:
        """Record why the connection is down. Only the code goes into the state;
        the exception's message stays out of it (it can name the address). The
        outage start is kept for the whole outage, so retries do not move it."""
        reason = reason if reason in OFFLINE_REASONS else "error"
        if self.offline_since is None:
            self.offline_since = time.time()
        self.offline_reason = reason

    def _mark_online(self) -> None:
        """A connection succeeded: the previous outage's reason no longer applies.
        After a long outage a pre-outage hot reading is stale -- the printer may
        have cooled while disconnected -- so clear only the hot flags, leaving
        the hover latches alone. A short drop changes neither."""
        if self.offline_since is not None and time.time() - self.offline_since >= COOLED_STALE_OFFLINE_S:
            self._notif_state["nozzle_hot_seen"] = False
            self._notif_state["bed_hot_seen"] = False
            self._drop_stale_temperatures()
        self.offline_reason = None
        self.offline_since = None

    def _drop_stale_temperatures(self) -> None:
        """Forget pre-outage temperature readings after a long outage: the
        next broadcast must not re-arm the hot flags from them, and the card
        shows no temperature until the first real reading arrives. A contract
        driver has its own status and publishes it with the next message,
        which can be attributes only, so the readings go there too."""
        for status in (self.status, getattr(self.driver, "status", None)):
            if isinstance(status, dict):
                for key in ("TempOfNozzle", "TempOfHotbed", "BedTemp"):
                    status.pop(key, None)
        # Notifications read the last snapshot, which the reconnect broadcasts
        # again before the printer has said anything.
        if self._snapshot is not None:
            temps = self._snapshot.get("temps") or {}
            self._snapshot = {**self._snapshot, "temps": {**temps, "nozzle": None, "bed": None}}
        driver = self.driver
        forget = getattr(driver, "forget_stale_temperatures", None) if driver is not None else None
        if callable(forget):
            forget()

    # ── Subclass contract ──────────────────────────────────────────────────────

    async def connect(self) -> None:
        """One contract-driver session."""
        if self.driver is None:
            raise NotImplementedError
        await self._connect_driver_once()

    def sync_driver_config(self) -> None:
        """Push the connection's current identity/address into its driver, so a
        changed IP or access code takes effect on the next connect."""
        driver = self.driver
        if driver is None:
            return
        values = {
            "id": self.id, "ip": self.ip, "name": self.name,
            "mainboard_id": self.mainboard_id, "access_code": self.access_code,
        }
        driver.config = {**getattr(driver, "config", {}), **values}
        for key, value in values.items():
            setattr(driver, key, value)

    async def _connect_driver_once(self) -> None:
        driver = self.driver
        if driver is None:
            return
        # A new session re-reads the active tray: the first snapshot after a
        # reconnect must call _on_tray_change even when the slot is unchanged.
        self._prev_active_tray_id = -2
        self._driver_reason = None
        self.sync_driver_config()
        error: BaseException | None = None
        try:
            await driver.connect(self.host)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            error = e
            self._plog(f"Connection failed: {type(e).__name__}")
        finally:
            if (error is not None and self._driver_reason is None
                    and self.offline_reason != "silent"):
                self._mark_offline(classify_offline_reason(error))
            if self.connected:
                self.connected = False
                if self._driver_reason is None and self.offline_reason is None:
                    self._mark_offline("error")
            elif self._driver_reason is None and self.offline_reason is None:
                self._mark_offline("error")
            try:
                await driver.close()
            except Exception:
                pass
            with contextlib.suppress(Exception):
                await self._broadcast_state()

    async def send_cmd(self, cmd: int, data: dict | None = None) -> bool:
        driver = self.driver
        fn = getattr(driver, "send_cmd", None) if driver is not None else None
        if not callable(fn):
            raise NotImplementedError
        return await fn(cmd, data if data is not None else {})

    def _remember_density(self, spool_id, density) -> None:
        """Remember a density learned from Spoolman, but never replace a known
        one with the hardcoded fallback: an outage is not a material change."""
        if density is None:
            return
        try:
            value = float(density)
        except (TypeError, ValueError):
            return
        if value < 0:
            return
        self.filament_density = value
        if spool_id is not None and value > 0:
            self._spool_densities[spool_id] = value

    def _update_filament_density(self) -> None:
        density, info = _probe_spool(self.id)
        if density is None:
            return
        spool_id = info.get("spool_id") if info.get("status") == "found" else None
        self._remember_density(spool_id, density)

    async def _history_filament_info(self, used: list[dict], info: dict | None = None,
                                      fetched: dict[int, dict] | None = None) -> tuple[str | None, str | None]:
        """Material and vendor for a finished print: from the spool that fed
        most of it. Reads the cached inventory, else fetches that one spool
        directly (cold start / a spool newer than the snapshot). The live
        active tray is not reliable at print end: the CC2 clears it before it
        reports the print complete."""
        loop = asyncio.get_running_loop()
        for spool in sorted(used, key=lambda s: float(s.get("g") or 0), reverse=True):
            spool_id = spool.get("id")
            meta = spool_filament_info(spool_id)
            if not (meta.get("material") or meta.get("vendor")):
                if (info and info.get("status") == "found"
                        and info.get("spool_id") == spool_id
                        and (info.get("material") or info.get("vendor"))):
                    return info.get("material"), info.get("vendor")
                if fetched and spool_id in fetched:
                    meta = fetched[spool_id]
                elif is_enabled("spoolman") and isinstance(spool_id, int) and not isinstance(spool_id, bool):
                    meta = await loop.run_in_executor(None, lookup_spool_filament_info, spool_id)
            if meta.get("material") or meta.get("vendor"):
                return meta.get("material"), meta.get("vendor")
        info = info if info is not None else last_spool_info(self.id)
        return info.get("material"), info.get("vendor")

    async def _resolve_print_densities(self, acct: PrintAccounting, per: dict,
                                       info: dict | None = None) -> dict[int, dict]:
        """Pin densities for the spools a print used even when the live
        active-tray probe couldn't name one (CC2 clears its active tray before
        complete; a cold-start orphan flush). Returns the direct Spoolman
        results by spool id for reuse by the history material lookup."""
        fetched: dict[int, dict] = {}
        if not is_enabled("spoolman"):
            return fetched
        loop = asyncio.get_running_loop()
        for key in per:
            if acct.density_for(key) is not None:
                continue
            spool = self._spool_for_key(acct, key, info)
            if spool is None:
                continue
            density = self._spool_densities.get(spool)
            if density is None:
                meta = await loop.run_in_executor(None, lookup_spool_filament_info, spool)
                if meta:
                    fetched[spool] = meta
                value = meta.get("density")
                if value is not None:
                    density = float(value)
                    self._remember_density(spool, density)
            if density is not None:
                acct.pin_density(key, density)
        return fetched

    def _fill_last_estimate(self, filename: str, meta: dict) -> None:
        """The print of `filename` that just ended here was saved without the
        slicer's estimate, which Stats measures it against (#157): add it."""
        from persistence import load_history, update_history_entry
        planned = gcode.planned_time_s(meta)
        if not planned:
            return
        for entry in reversed(load_history()):
            if entry.get("printer_id") == self.id and entry.get("filename") == filename:
                if entry.get("estimated_time_s") is None:
                    update_history_entry(entry["id"], {"estimated_time_s": planned})
                return

    def _meta_density(self, filename: str) -> float | None:
        if not filename:
            return None
        try:
            value = self._file_meta(filename).get("filament_density")
            if value is None:
                return None
            density = float(value)
        except (TypeError, ValueError):
            return None
        return density if density > 0 else None

    def _density_fallback(self, acct: PrintAccounting | None, spool_id=None,
                          override: float | None = None) -> float:
        if spool_id is not None:
            known = self._spool_densities.get(spool_id)
            if known is not None:
                return known
        if override is not None:
            return override
        filename = acct.filename if acct is not None else ""
        meta = self._meta_density(filename)
        if meta is not None:
            return meta
        if self.filament_density is not None:
            return self.filament_density
        return FILAMENT_DENSITY

    def _spool_for_key(self, acct: PrintAccounting, key, info: dict | None = None):
        if key is not None:
            return key
        info = info if info is not None else last_spool_info(self.id)
        if self._has_trays():
            return None
        return info.get("spool_id") if info.get("status") == "found" else acct.start_spool

    def _density_for_key(self, acct: PrintAccounting, key, spool=None,
                         info: dict | None = None, fallback: float | None = None) -> float:
        pinned = acct.density_for(key)
        if pinned is not None:
            return pinned
        if spool is None and key is not None:
            spool = key
        density = self._density_fallback(acct, spool, override=fallback)
        acct.pin_density(key, density)
        return density

    def _pin_accounting_densities(self, acct: PrintAccounting, per: dict,
                                  fallback: float | None = None, info: dict | None = None) -> None:
        info = info if info is not None else last_spool_info(self.id)
        for key in per:
            if acct.density_for(key) is not None:
                continue
            spool = self._spool_for_key(acct, key, info)
            self._density_for_key(acct, key, spool=spool, info=info, fallback=fallback)

    def _grams_for_per(self, acct: PrintAccounting, per: dict,
                       fallback: float | None = None, info: dict | None = None) -> float:
        if not per:
            return 0.0
        self._pin_accounting_densities(acct, per, fallback, info=info)
        densities: list[float] = []
        for key in per:
            density = acct.density_for(key)
            densities.append(self._density_fallback(acct, None, override=fallback)
                             if density is None else density)
        if len(set(densities)) <= 1:
            return filament_mm_to_grams(sum(per.values()), densities[0])
        return round(sum(filament_mm_to_grams(mm, dens)
                         for (mm, dens) in zip(per.values(), densities)), 1)

    def _display_density(self) -> float:
        density = self.filament_density
        if self._acct is not None:
            pinned = self._acct.density_for(self._acct.current_spool)
            if pinned is not None:
                density = pinned
        return FILAMENT_DENSITY if density is None else density

    def _estimate_density(self, filename: str) -> float:
        """Density for a driver's file-estimate conversion: the print's pinned
        density, else the slicer metadata, else the last known printer density.
        Never silently the hardcoded default while a known one exists."""
        if self._acct is not None:
            pinned = self._acct.density_for(self._acct.current_spool)
            if pinned is not None:
                return pinned
        meta = self._meta_density(filename)
        if meta is not None:
            return meta
        if self.filament_density is not None:
            return self.filament_density
        return FILAMENT_DENSITY

    def _on_tray_change(self, new_spool_id: int | None, from_idle: bool = False) -> None:
        """The spool feeding the extruder changed. Everything extruded so far
        belongs to the outgoing spool; the rest goes to the new one. Between
        prints this does nothing (the next print reads the active tray when it
        starts)."""
        if self._acct is None:
            return
        if new_spool_id is None and self._acct.current_spool is not None:
            # The printer stopped reporting an active slot (a CC2 reports -1
            # when the print finishes). The filament feeding the extruder has
            # not changed, so the rest stays with the same spool; switching to
            # None filed the tail as "no spool is linked" and discarded it.
            self._observe_extrusion()
            return
        self._observe_extrusion()
        self._acct.switch_spool(new_spool_id, from_idle=from_idle)
        self._save_accounting(force=True)
        self._book_parts()

    def _tray_link_changed(self, tray_id, spool_id, previous=None,
                           mode: str | None = None) -> None:
        """A tray's linked spool changed (by hand or auto-link).

        If that tray feeds a running print, the accounting changes now.
        `mode="correct"` means the old link was wrong: everything this print
        charged to it moves to the new spool. `mode="swap"` means the physical
        spool changed: what was extruded before stays on the old one and the
        rest goes to the new one. A link with nothing known adopts the spool
        for the whole print either way. Without a mode (an API or MQTT caller
        that was not asked) the link is saved and the accounting is left alone."""
        if self._acct is None or spool_id is None or mode not in ("correct", "swap"):
            return
        active = self._canvas_active_tray()
        try:
            active = int(active)
        except (TypeError, ValueError):
            return
        if active < 0 or str(active) != str(tray_id):
            return
        self._observe_extrusion()
        if mode == "swap":
            self._acct.switch_spool(spool_id, from_idle=True)
        else:
            # Parts keep the spool they were booked to; a part counts as
            # previous's if the corrections so far lead it there (1 → 2 → 3).
            had_parts = any(self._acct.right_spool(p.spool) == previous for p in self._acct.parts)
            self._acct.reassign_spool(previous, spool_id)
            if had_parts:
                # Parts already booked to the wrong spool are the ledger's:
                # it moves what Spoolman doesn't have and flags what it has,
                # once the running record holds the correction.
                self._save_then_publish_correction(self._acct, previous, spool_id)
                self._book_parts()
                return
        self._save_accounting(force=True)
        self._book_parts()

    def _save_then_publish_correction(self, a: PrintAccounting, wrong, right) -> None:
        def publish(saved: bool) -> None:
            if saved:
                state.publish("spool_link_corrected", printer_id=self.id,
                              data={"print_id": a.print_id, "wrong": wrong, "right": right})
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None:
            publish(self._save_accounting_sync(force=True, acct=a))
            return

        async def saved_then_publish() -> None:
            publish(await self._save_accounting_confirmed(a))
        task = loop.create_task(saved_then_publish(), name=f"book-parts:{self.id}")
        self._book_tasks.add(task)
        task.add_done_callback(self._book_tasks.discard)

    # ── Per-print filament accounting (T22) ────────────────────────────────────

    def _canvas_active_tray(self):
        snap = self.snapshot()
        canvas = snap.get("canvas")
        if isinstance(canvas, dict) and "active_tray" in canvas:
            return canvas.get("active_tray")
        raw = snap.get("raw_status")
        if isinstance(raw, dict):
            ci = raw.get("canvas_info")
            if isinstance(ci, dict):
                return ci.get("active_tray_id", -1)
        return -1

    def _tray_spool(self):
        """The Spoolman spool linked to the active Canvas/AMS slot, or None."""
        active = self._canvas_active_tray()
        try:
            active = int(active)
        except (TypeError, ValueError):
            return None
        return (state.tray_map.get(self.id) or {}).get(str(active)) if active >= 0 else None

    def _has_trays(self) -> bool:
        snap = self.snapshot()
        if isinstance(snap.get("canvas"), dict) and (snap["canvas"].get("trays") or []):
            return True
        raw = snap.get("raw_status")
        if isinstance(raw, dict):
            ci = raw.get("canvas_info")
            if isinstance(ci, dict):
                return bool(ci.get("canvas_list"))
        return False

    def _observe_extrusion(self) -> None:
        if self._acct is None:
            return
        snap_print = self.snapshot().get("print") or {}
        total = _num_or_zero(snap_print.get("filament_mm"))
        reset = (self._acct.observe(total, estimated=True) if self.estimated_filament
                 else self._acct.observe(total))
        if reset:
            log.info(f"[Printer {self.name}] Extrusion counter went back (to {float(total):.0f} mm); "
                  f"adding the earlier {self._acct.carry_mm:.0f} mm to this print's total")
        self._save_accounting()
        self._book_parts()

    def _book_parts(self) -> None:
        """Deduct during the print (#142): a spool that stopped feeding gives
        up what it used so far, and the feeding spool every
        spoolman.deduct_every_g grams. A part is saved with the accounting
        before the ledger hears of it, so a restart re-sends a part the
        ledger missed instead of booking it twice (the ledger refuses a
        repeated id); one that can't be saved is booked again later."""
        a = self._acct
        if a is None or not is_enabled("spoolman"):
            return
        step_g = config.get("spoolman.deduct_every_g") or 0
        booked = []
        for key in {*a.per_spool, a.current_spool}:
            spool = key if key is not None else self._single_spool(a)
            if spool is None:
                continue          # the end decides where it goes, or discards it
            density = a.density_for(key)
            if density is None:
                density = self._density_fallback(a, spool)
            mm = a.unbooked_mm(key)
            grams = filament_mm_to_grams(mm, density) if mm > 0 else 0
            if grams <= 0 or (key == a.current_spool and (not step_g or grams < step_g)):
                continue
            # Pin only when a part is actually booked: pinning on every status
            # frame before Spoolman has answered froze a fallback density for
            # the whole print.
            a.pin_density(key, density)
            booked.append(a.book_part(key, spool, mm, grams))
        if not booked:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None:                       # off the loop: write here
            self._settle_parts(a, booked, self._save_accounting_sync(force=True, acct=a))
            return
        # On the loop the write goes to a worker thread (#266); the ledger
        # hears of the parts only once the running record holds them.
        task = loop.create_task(self._book_parts_saved(a, booked), name=f"book-parts:{self.id}")
        self._book_tasks.add(task)             # a strong reference until it is done
        task.add_done_callback(self._book_tasks.discard)

    async def _book_parts_saved(self, a: PrintAccounting, booked: list) -> None:
        self._settle_parts(a, booked, await self._save_accounting_confirmed(a))

    def _settle_parts(self, a: PrintAccounting, booked: list, saved: bool) -> None:
        """Send saved parts to the ledger; a part that could not be saved is
        dropped and booked again later."""
        if not saved:
            for part in booked:
                a.drop_part(part)
            return
        self._publish_parts(a)

    async def _save_accounting_confirmed(self, a: PrintAccounting) -> bool:
        """Write the running record off the loop, now, and report whether this
        snapshot (or a newer one) reached the store."""
        self._accounting_due(True, a)
        seq = self._next_accounting_seq()
        self._acct_pending_snapshot = (seq, a.to_dict())
        await self._wait_accounting_saves()
        if self._acct_written_seq >= seq:
            return True
        self._acct_saved_at = 0.0              # the next frame tries again
        return False

    def _single_spool(self, a: PrintAccounting):
        """Where a printer without slots deducts: the spool Spoolman has at
        it, else the one seen when the print started. None on a slot printer,
        where filament with no linked spool is discarded at the end."""
        if self._has_trays():
            return None
        info = last_spool_info(self.id)
        return info.get("spool_id") if info.get("status") == "found" else a.start_spool

    def _publish_parts(self, a: PrintAccounting) -> None:
        """Every part the accounting holds, for the ledger: the ones it has
        are refused by their id, so this is safe to repeat after a restart."""
        if a.parts:
            state.publish("filament_parts_booked", printer_id=self.id,
                          data={"print_id": a.print_id, "job_id": a.job_id, "location": self.name,
                                "parts": [list(p) for p in a.parts]})

    def _reset_per_print_extrusion(self) -> None:
        """Called when a genuinely new print starts (the moment the accounting
        is created). A driver that keeps per-print filament bookkeeping resets
        it through its reset_per_print_extrusion hook; protocols whose figure
        comes straight from the printer's status have no state to leak."""
        driver = self.driver
        reset = getattr(driver, "reset_per_print_extrusion", None) if driver is not None else None
        if callable(reset):
            reset()

    PLANNED_MEMO_TTL_S = 60.0

    def _file_meta(self, filename: str) -> dict:
        """The cached slicer metadata for `filename`, read once a minute."""
        if not filename:
            return {}
        now = time.monotonic()
        memo = self._meta_memo
        if memo and memo[0] == filename and now - memo[1] < self.PLANNED_MEMO_TTL_S:
            return memo[2]
        meta = gcode.cached_meta(filename)
        self._meta_memo = (filename, now, meta)
        return meta

    def _pauses(self, filename: str) -> tuple[list | None, int | None]:
        """The slicer's pauses for `filename` and the file's layer count: an
        empty list and null layers when Spooler saw the file but it has no
        pauses/layers, or (None, None) when Spooler never saw the file."""
        meta = self._file_meta(filename)
        if not meta:
            return None, None
        pauses = [
            {"layer": p["layer"], "z": p.get("z"), "pct": p.get("pct")}
            for p in (meta.get("pauses") or [])
            if isinstance(p, dict) and isinstance(p.get("layer"), int)
        ]
        layers = meta.get("layers")
        layers = int(layers) if isinstance(layers, (int, float)) and not isinstance(layers, bool) else None
        return pauses, layers

    _EVENT_KEYS = {"pause": ("layer", "z", "pct"),
                   "filament_change": ("layer", "z", "pct", "tool", "color", "material")}

    def _events(self, filename: str) -> list | None:
        """The file's planned events for the card, in print order; kinds the
        card doesn't know are left out. None when Spooler never saw the file,
        matching _pauses()."""
        meta = self._file_meta(filename)
        if not meta:
            return None
        return [
            {"kind": e["kind"], **{k: e.get(k) for k in self._EVENT_KEYS[e["kind"]]}}
            for e in (meta.get("events") or [])
            if isinstance(e, dict) and e.get("kind") in self._EVENT_KEYS and isinstance(e.get("layer"), int)
        ]

    def _filename_for(self, pi: dict) -> str:
        """The file on the bed: what the printer reports, else the accounting's
        filename (a slicer-direct print the printer doesn't name)."""
        return pi.get("Filename") or (self._acct.filename if self._acct is not None else "") or ""

    def _pause_matches_the_file(self) -> bool:
        """True when the file planned a pause at the printer's current layer.

        A slicer's M600 (after ``;PAUSE_PRINT``) has no Spooler command and no
        printer hint behind it, so without this it reads as "unknown". The
        file's pauses are the same `gcode_pauses` the card draws."""
        snap_print = self.snapshot().get("print") or {}
        layer = snap_print.get("layer")
        filename = snap_print.get("filename") or (self._acct.filename if self._acct is not None else "") or ""
        if not isinstance(layer, int) or not filename:
            return False
        pauses, _ = self._pauses(filename)
        # The file counts layers from 0, the printer from 1 (#303).
        return any(p.get("layer") == layer - 1 for p in (pauses or []))

    # A printer revising its time-left estimate by five minutes or more in one
    # update looks like a UI bug ("1 min left" then "22 min left"), so it is
    # logged where the jump happened instead of being guessed about later.
    REMAINING_JUMP_S = 300

    def _note_remaining_estimate(self, remaining, layer=None) -> None:
        """Log a large jump in the printer's own time-left figure (INFO: rare,
        and the card shows that figure verbatim)."""
        try:
            remaining = int(remaining)
        except (TypeError, ValueError):
            return
        prev = self._last_remaining
        self._last_remaining = remaining
        if prev is None or remaining <= 0 or prev <= 0:
            return
        if abs(remaining - prev) < self.REMAINING_JUMP_S:
            return
        where = f" at layer {layer}" if layer is not None else ""
        shadow_state = self._eta_shadow.estimate if self._eta_shadow else None
        shadow = shadow_state.last if shadow_state is not None else None
        theirs = f"; the file's figure {shadow:.0f} s" if shadow is not None else ""
        log.info(f"[Printer {self.name}] time-left estimate jumped "
                 f"{prev} s -> {remaining} s ({remaining - prev:+d} s){where}{theirs}")
        if forensics.captures_enabled():
            try:
                pi = self._decoded_printinfo()
                forensics.capture("eta_jump", {
                    "layer": layer,
                    "elapsed_s": pi.get("PrintTime"),
                    "remaining_s": remaining,
                    "previous_remaining_s": prev,
                    "delta_s": remaining - prev,
                    "eta_remaining_s": round(shadow_state.last) if shadow_state is not None and shadow_state.last is not None else None,
                    "eta_pace": round(shadow_state.pace(), 2) if shadow_state is not None and shadow_state.last is not None else None,
                    "time_map": "none" if shadow_state is None else ("ready" if shadow_state.ready else "warming"),
                }, printer_id=self.id, printer_type=self.printer_type,
                    firmware_version=self.firmware_version,
                    print_id=self.forensic_print_id())
            except Exception:
                pass

    def _note_eta_shadow(self, pi: dict, active: bool, paused: bool) -> None:
        """#158: work out the time left from the file's own time map (shown on
        the card through to_dict's "eta") and log it next to the printer's
        figure at each quarter of the print, so the logs show which one is
        closer. Only for files Spooler parsed with a dense map; looked up once
        per file."""
        filename = pi.get("Filename") or ""
        if not active or not filename:
            return
        if filename != self._eta_file:
            self._eta_file = filename
            tmap = gcode.cached_meta(filename).get("time_map")
            self._eta_shadow = eta.Shadow(tmap) if tmap else None
        if self._eta_shadow is None:
            return
        # The printer counts layers from 1, the file's ;LAYER: numbering from 0.
        layer = max((pi.get("CurrentLayer") or 0) - 1, 0)
        line = self._eta_shadow.observe(layer, pi.get("PrintTime") or 0,
                                        pi.get("RemainTime") or 0, paused=paused)
        if line:
            log.info(f"[Printer {self.name}] time left for {filename}: {line}")

    def _eta_view(self, pauses: list | None) -> dict | None:
        shadow = self._eta_shadow
        e = shadow.estimate if shadow else None
        if e is None or not e.ready or e.last is None:
            return None
        pause_in = {}
        for pause in pauses or []:
            layer = pause.get("layer")
            if isinstance(layer, int) and 0 <= layer < len(e.starts):
                t = e.time_until(e.starts[layer])
                if t is not None:
                    pause_in[str(layer)] = round(t)
        return {"remaining_s": round(e.last), "pace": round(e.pace(), 2), "pause_in_s": pause_in}

    def _end_eta_shadow(self, filename: str, completed: bool, print_time: float) -> None:
        """Score both figures against the real finish of a completed print."""
        shadow, self._eta_shadow, self._eta_file = self._eta_shadow, None, None
        summary = shadow.summary(print_time) if shadow and completed and print_time else None
        if summary:
            log.info(f"[Printer {self.name}] time left for {filename}: {summary}")

    def _planned_grams(self, filename: str) -> float | None:
        """The slicer's total filament for `filename` in grams, or None when
        Spooler never saw the file (a slicer-direct print) or the metadata
        carries no filament figure. g first; millimetres/metres are converted
        with this printer's density (kept fresh from Spoolman), so Cura-style
        files work too. Memoized per filename for a minute: to_dict() runs on
        every browser broadcast, the metadata read is a small JSON file."""
        if not filename:
            return None
        meta = self._file_meta(filename)
        grams = meta.get("filament_used_g")
        if not grams:
            mm = meta.get("filament_used_mm")
            if not mm and meta.get("filament_used_m"):
                mm = float(meta["filament_used_m"]) * 1000
            if mm:
                grams = filament_mm_to_grams(float(mm), self.filament_density)
        return round(float(grams), 1) if grams and float(grams) > 0 else None

    @staticmethod
    def _file_mm(filename: str) -> float:
        """The slicer's filament estimate for the whole of `filename` in mm, or 0
        when Spooler never saw the file."""
        meta = gcode.cached_meta(filename)
        mm = meta.get("filament_used_mm") or 0
        if not mm and meta.get("filament_used_g"):
            density = meta.get("filament_density") or FILAMENT_DENSITY
            mm = meta["filament_used_g"] / filament_mm_to_grams(1000, density) * 1000
        return float(mm or 0)

    def _estimated_file_mm(self, filename: str, completed: bool) -> float:
        """The slicer's filament estimate for `filename` in mm (0 if Spooler never
        saw the file), scaled to the layers printed when the print didn't finish."""
        mm = self._file_mm(filename)
        if not mm:
            return 0.0
        if completed:
            return mm
        if self._max_total_layer > 0:
            return mm * min(1.0, self._max_current_layer / self._max_total_layer)
        return 0.0

    def _live_estimate_mm(self, pi: dict, filename: str, state: str) -> float | None:
        """Filament used so far, for a printer that reports no extrusion counter
        (the CC1 on its 1.4.x firmware): the same estimate the history books
        when the print ends, the file's total scaled to the layers printed.
        None when the printer has a counter, nothing is printing, or there is no
        estimate to make; a known file at layer 0 is an estimate of 0."""
        if _first_num(pi, "TotalExtrusion") is not None or not filename or state not in ("printing", "pausing", "paused"):
            return None
        total = max(pi.get("TotalLayer", 0) or 0, self._max_total_layer)
        if total <= 0:
            return None
        file_mm = self._file_mm(filename)
        if file_mm <= 0:
            return None
        layer = max(pi.get("CurrentLayer", 0) or 0, self._max_current_layer)
        return file_mm * min(1.0, layer / total)

    def _write_accounting(self, seq: int, snapshot: dict) -> bool:
        """One running-row write, serialized and ignoring stale snapshots."""
        with self._acct_write_lock:
            if seq < self._acct_written_seq:
                return True
            try:
                save_active_data(self.id, snapshot)
            except OSError as e:
                log.warning(f"[Printer {self.name}] Could not save print accounting: {e}")
                return False
            self._acct_written_seq = seq
            return True

    async def _drain_accounting_saves(self) -> None:
        """Write the newest pending running-row snapshot, one at a time."""
        while self._acct_pending_snapshot is not None:
            seq, snapshot = self._acct_pending_snapshot
            self._acct_pending_snapshot = None
            ok = await asyncio.to_thread(self._write_accounting, seq, snapshot)
            if not ok and self._acct_pending_snapshot is None:
                # A failed write must not wait out the 20 s throttle before the
                # next status frame tries again.
                self._acct_saved_at = 0.0

    def _next_accounting_seq(self) -> int:
        with self._acct_seq_lock:
            self._acct_save_seq += 1
            return self._acct_save_seq

    def _schedule_accounting_save(self, snapshot: dict) -> bool:
        seq = self._next_accounting_seq()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            ok = self._write_accounting(seq, snapshot)
            if not ok:
                self._acct_saved_at = 0.0
            return ok
        self._acct_pending_snapshot = (seq, snapshot)
        if self._acct_save_task is None or self._acct_save_task.done():
            self._acct_save_task = loop.create_task(self._drain_accounting_saves())
        return True

    async def _wait_accounting_saves(self) -> None:
        while True:
            if self._acct_pending_snapshot is not None and (
                    self._acct_save_task is None or self._acct_save_task.done()):
                self._acct_save_task = asyncio.get_running_loop().create_task(
                    self._drain_accounting_saves())
            task = self._acct_save_task
            if task is None or task.done():
                return
            await task

    async def _flush_accounting(self, force: bool = False,
                                acct: PrintAccounting | None = None) -> bool:
        ok = self._save_accounting(force=force, acct=acct)
        await self._wait_accounting_saves()
        return ok

    def _accounting_due(self, force: bool, acct: PrintAccounting) -> bool:
        now = time.monotonic()
        if not force and now - self._acct_saved_at < 20 and abs(acct.total_mm() - self._acct_saved_mm) < 50:
            return False
        self._acct_saved_at, self._acct_saved_mm = now, acct.total_mm()
        return True

    def _save_accounting(self, force: bool = False,
                         acct: PrintAccounting | None = None) -> bool:
        """Queue the running print's accounting snapshot for the store, when
        due or forced. On the event loop the write runs in a worker thread and
        rapid frames coalesce to the newest snapshot; off the loop it is written
        synchronously (label edits need the result)."""
        a = self._acct if acct is None else acct
        if a is None or not self._accounting_due(force, a):
            return True
        return self._schedule_accounting_save(a.to_dict())

    def _save_accounting_sync(self, force: bool = False,
                              acct: PrintAccounting | None = None) -> bool:
        """Write the running print's accounting on the calling thread and report
        whether the store accepted it (label edits need the result)."""
        a = self._acct if acct is None else acct
        if a is None or not self._accounting_due(force, a):
            return True
        ok = self._write_accounting(self._next_accounting_seq(), a.to_dict())
        if not ok:
            self._acct_saved_at = 0.0
        return ok

    def set_pending_print(self, owner: str | None = None, job_id: str | None = None,
                          labels: dict | None = None, started_by: str | None = None,
                          leveling: bool | None = None, via: str | None = None) -> None:
        """The start handoff: who starts the next print here and, for a queue
        job, its id, planned labels and who pressed start on its card (#311),
        and whether the start asked for levelling (#315; None: not chosen).
        The printer captures them when it reports the start; setting them as
        one unit keeps them in step."""
        self._pending_owner = owner
        self._pending_job_id = job_id
        self._pending_labels = dict(labels) if labels else None
        self._pending_started_by = started_by
        self._pending_leveling = leveling
        self._pending_via = via

    def clear_pending_print(self) -> None:
        """The handoff did not become a print: nothing of it may reach the next one."""
        self._pending_owner = None
        self._pending_job_id = None
        self._pending_labels = None
        self._pending_started_by = None
        self._pending_leveling = None
        self._pending_slot_map = None
        self._pending_via = None

    # How long an edit waits for the printer's loop to take the labels before
    # giving up: bounded so a stalled loop cannot hold the print-fields actor.
    LABEL_EDIT_TIMEOUT_S = 5.0

    def set_print_labels(self, job_id: str, labels: dict) -> bool:
        """The queue edited the planned labels (reference/project/note) of the job
        that started a print here. Before the printer reports the start they wait
        on the pending handoff; while the print runs they replace the record's own,
        so the entry written at the end carries the edit. A print from another
        job is not touched (#240). Returns whether this printer's record owns
        that job; raises when the print is finishing or the edit could not be
        applied, so an edit is never silently dropped."""
        loop = state.main_loop()
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is not None and running is loop:
            # Waiting for this loop while holding its actor would deadlock.
            raise RuntimeError("set_print_labels must not run on the printer's event loop")
        with state.print_fields_lock:
            if (self._acct is not None and self._acct.job_id == job_id
                    and state.is_print_finishing(self._acct.print_id)):
                raise PrintFinishingError("This print is finishing; try again in a moment.")
            pending = self._pending_finish
            if (pending is not None and pending["entry"].get("queue_job_id") == job_id
                    and state.is_print_finishing(pending["entry"]["id"])):
                raise PrintFinishingError("This print is finishing; try again in a moment.")
            if loop is not None and loop.is_running():
                # The printer's loop is the only writer of its running record;
                # the lock is held across the wait so the end-of-print snapshot
                # cannot slip in before the labels land. Bounded: a stalled loop
                # cannot hold the actor (and every later edit) forever. The gate
                # makes the timeout atomic with the in-memory change: either it
                # happened (and is saved here, off the loop) or it never will.
                gate = threading.Lock()
                applied: list[tuple[bool, PrintAccounting | None, dict | None]] = []
                abandoned = False

                async def apply_on_loop() -> None:
                    nonlocal abandoned
                    with gate:
                        if abandoned:
                            return
                        applied.append(self._set_labels_in_memory(job_id, labels))

                future = asyncio.run_coroutine_threadsafe(apply_on_loop(), loop)
                try:
                    future.result(timeout=self.LABEL_EDIT_TIMEOUT_S)
                except TimeoutError:
                    with gate:
                        abandoned = True
                    future.cancel()
                if not applied:
                    raise PrintFinishingError(
                        "The printer did not take the edit in time; try again in a moment.")
                updated, changed, previous = applied[0]
                self._save_label_record(changed, previous)
                return updated
            return self._apply_print_labels_now(job_id, labels)

    def _set_labels_in_memory(
            self, job_id: str, labels: dict
    ) -> tuple[bool, PrintAccounting | None, dict | None]:
        """Set the labels on the pending handoff and/or the running record.
        Returns (updated, changed_record, previous_labels)."""
        updated = False
        changed = None
        previous = None
        if self._pending_job_id == job_id:
            self._pending_labels = dict(labels)
            updated = True
        if self._acct is not None and self._acct.job_id == job_id:
            changed = self._acct
            previous = dict(changed.labels)
            changed.labels = dict(labels)
            updated = True
        return updated, changed, previous

    def _save_label_record(self, changed: PrintAccounting | None,
                           previous: dict | None) -> None:
        if changed is None:
            return
        if not self._save_accounting_sync(force=True, acct=changed):
            changed.labels = previous or {}
            raise PrintFinishingError("Could not save the print's labels; try again in a moment.")

    def _apply_print_labels_now(self, job_id: str, labels: dict) -> bool:
        updated, changed, previous = self._set_labels_in_memory(job_id, labels)
        self._save_label_record(changed, previous)
        return updated

    def _resume_saved_accounting(
            self, filename: str) -> tuple[bool, PrintAccounting | None]:
        """Load and install the stored running print. Returns (resumed, saved):
        `saved` is the stored print (None when there is none); `resumed` is
        False when it is a different file and ended while Spooler was stopped.

        Reading and installing happen under the print-fields actor, so an edit
        that lands after a restart but before the first status poll is never
        replaced by the stale copy the poll read (#292)."""
        with state.print_fields_lock:
            saved = load_active(self.id)
            if saved is None:
                return False, None
            if get_history_entry(saved.print_id) is not None:
                # The print already finished (the append landed, the clear did
                # not): never resume a new print onto its id.
                clear_active(self.id, saved.print_id)
                return False, None
            if not saved.filename or not filename or saved.filename == filename:
                self._acct = saved
                self._current_print_owner = saved.owner
                self._current_print_via = saved.via
                self._print_start_time = saved.started_at
                return True, saved
            return False, saved

    async def _capture_start_spool(self, acct: PrintAccounting) -> None:
        """Remember which spool Spoolman has at this printer when the print starts,
        so the deduction still has a target if Spoolman is down at the end, and
        pin the density parts of this print are weighed with (#397)."""
        loop = asyncio.get_running_loop()
        density, info = await loop.run_in_executor(None, _probe_spool, self.id)
        if self._acct is not acct:
            return
        if density is not None:
            spool_id = info.get("spool_id") if info.get("status") == "found" else None
            self._remember_density(spool_id, density)
            # An asynchronous lookup may arrive before the first gram is seen:
            # pin it now, but never replace a density already used for a part.
            if not acct.parts and acct.total_mm() == 0 and not acct.per_spool:
                acct.densities[acct.current_spool] = float(density)
        if info.get("status") == "found" and info.get("spool_id") is not None:
            acct.start_spool = info.get("spool_id")
        await self._flush_accounting(force=True)

    @staticmethod
    def _end_state_for(value) -> str:
        if value in ("complete", "error", "cancelled"):
            return value
        return "complete" if value == 9 else ("error" if value == 14 else "cancelled")

    async def _queue_print_ended(self, cur_status,
                                 acct: PrintAccounting | None = None) -> None:
        """Tell the print queue the print here is over, via the bus. Awaited
        (publish_now): the queue must be updated before the history entry
        goes out — the browsers reload the queue when it arrives, and must
        see the already-closed job (the awaited dispatch mode).

        `acct` lets the orphan path (the print ended while Spooler was down)
        carry the saved accounting's ids; it has no live one."""
        end_state = self._end_state_for(cur_status)
        reason = self.state_reason
        message = reason["message"] if reason and reason["kind"] == "error" and reason.get("message") else None
        await state.publish_now("print_ended", printer_id=self.id,
                                data={"end_state": end_state, "error": message,
                                      **self._print_ids(acct)})

    async def _write_finished_entry(self, entry: dict, deductions: list) -> bool:
        """Persist a finished print and its ledger rows as one write, then
        announce it. The ``print_record_changed`` event names the job that
        started it, so the queue can link its job to the row that now exists.
        False when the write failed (the caller retries on the next poll)."""
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(None, append_history, entry, deductions)
            stored = await loop.run_in_executor(None, get_history_entry, entry["id"])
        except (OSError, sqlite3.Error) as e:
            log.error(f"[Printer {self.name}] Could not record the finished print: "
                      f"{type(e).__name__}: {e}")
            return False
        if any(e.get("status") == "pending" for e in deductions):
            ledger.kick()
        if stored is None:
            log.warning(f"[Printer {self.name}] History entry for this print was not kept "
                        "(the history is full with newer prints); its deductions were still recorded")
            return True
        try:
            await state.publish_now("print_record_changed", printer_id=self.id,
                                    data={"print_id": entry["id"],
                                          "job_id": entry.get("queue_job_id")})
            await state.broadcast_to_browsers({"type": "history_entry", "entry": stored})
        except Exception as e:
            log.error(f"[Printer {self.name}] Could not announce the finished print: "
                      f"{type(e).__name__}: {e}")
        return True

    async def _complete_finished_write(self, pending: dict) -> None:
        entry = pending["entry"]
        service.add_print_time(self.id, pending["print_time"])
        self._announce_service_due()
        label = {"complete": "Completed", "error": "Error"}.get(pending["end_state"], "Cancelled")
        log.info(f"[History] {label}: {entry['filename']} – {pending['filament_mm']:.0f}mm / "
                 f"{pending['filament_g']}g (density {pending['density']} g/cm³)")
        asyncio.create_task(self._finish_print_extras(entry["id"]))
        await self._wait_accounting_saves()
        await asyncio.to_thread(clear_active, self.id, entry["id"])
        self._pending_finish = None
        self._acct = None
        self._current_print_owner = None
        self._current_print_via = None
        self._pending_slot_map = None
        self._max_total_layer = 0.0
        self._max_current_layer = 0.0
        await asyncio.to_thread(state.clear_print_finishing, entry["id"])

    async def _retry_pending_finish(self) -> bool:
        pending = self._pending_finish
        if pending is None:
            return True
        if not await self._write_finished_entry(pending["entry"], pending["deductions"]):
            return False
        await self._complete_finished_write(pending)
        return True

    async def _flush_orphaned_accounting(self, saved: PrintAccounting, end_state: str,
                                         print_time: float = 0) -> None:
        """Spooler was down when a print ended. Write the history entry it never
        got (from what was saved, marked as last-seen) and deduct what it used.

        `end_state` is what the printer shows now for that print ("complete",
        "error" or "cancelled"); `print_time` is only passed when the printer
        still reports that print's own figure."""
        final_labels = await asyncio.to_thread(begin_finish_from_store, saved)
        try:
            per = saved.finish()
            filament_mm = saved.total_mm()
            loop = asyncio.get_running_loop()
            density, info = await loop.run_in_executor(None, _probe_spool, self.id)
            if density is not None:
                sid0 = info.get("spool_id") if info.get("status") == "found" else None
                self._remember_density(sid0, density)
            fetched = await self._resolve_print_densities(saved, per, info)
            used, deductions = await self._deductions(
                saved, per, density,
                note="The print ended while Spooler was not running; this is the amount seen before it stopped.",
                info=info)
            entry: dict | None = None
            if saved.filename or filament_mm > 0:
                filament_g = self._grams_for_per(saved, per, density, info=info)
                reason = self.state_reason
                # The printer's own duration plus the saved start is the closest we
                # get to when it ended; without it, the moment Spooler noticed.
                ended_at = (saved.started_at + print_time
                            if saved.started_at and print_time > 0 else time.time())
                entry = {
                    "id":           saved.print_id,
                    "timestamp":    time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ended_at)),
                    "printer_id":   self.id,
                    "printer_name": self.name,
                    "filename":     saved.filename,
                    "filament_mm":  round(filament_mm, 1),
                    "filament_g":   filament_g,
                    "print_time_s": int(print_time),
                    "completed":    end_state == "complete",
                    "end_state":    end_state,
                    "stop_reason":  reason["category"] if reason else None,
                    "error_code":   reason["code"] if reason and reason["kind"] == "error" and reason.get("code") else None,
                    "error_message": reason["message"] if reason and reason["kind"] == "error" and reason.get("message") else None,
                    "initiated_by": reason["initiated_by"] if reason else None,
                    "owner":        saved.owner,
                    "via":          saved.via,
                    "started_by":   saved.started_by,
                    "queue_job_id": saved.job_id,
                    "pauses":       [],
                    # These figures are the last ones Spooler saw, not a final
                    # measurement; the pages mark the entry so it reads as such.
                    "recovered":    True,
                    "estimated_time_s": gcode.planned_time_s(self._file_meta(saved.filename)),
                    "started_at":   (time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(saved.started_at))
                                     if saved.started_at else None),
                }
                material, vendor = await self._history_filament_info(used, info, fetched)
                if material:
                    entry["material"] = material
                if vendor:
                    entry["vendor"] = vendor
                # A crash between the append and clear_active() leaves this entry in
                # place; the retry must not append the same print twice. Its
                # deductions may still be missing, so they are attached to it.
                existing = await asyncio.to_thread(get_history_entry, saved.print_id)
                if existing is None:
                    # The queue's planned labels were on the saved record at its start.
                    entry.update(final_labels)
                    if used:
                        entry["spools"] = used
                    if not await self._write_finished_entry(entry, deductions):
                        return
                elif used or deductions:
                    attached = await loop.run_in_executor(
                        None, attach_deductions, entry["id"], used, deductions)
                    if not attached:
                        log.warning(f"[Printer {self.name}] History entry for this print is gone; "
                                    "its filament deduction was still recorded")
                    await state.publish_now("print_record_changed", printer_id=self.id,
                                            data={"print_id": entry["id"],
                                                  "job_id": entry.get("queue_job_id")})
                if print_time > 0:
                    # It was still a print: count it toward the maintenance intervals.
                    service.add_print_time(self.id, print_time)
                    self._announce_service_due()
            await asyncio.to_thread(clear_active, self.id, saved.print_id)
            log.info(f"[Printer {self.name}] A print ended while Spooler was stopped; recorded its last known filament use")
        finally:
            await asyncio.to_thread(state.clear_print_finishing, saved.print_id)

    async def _deductions(self, acct: PrintAccounting, per: dict, density: float | None = None,
                          note: str | None = None, info: dict | None = None) -> tuple[list, list]:
        """Work out what a print used, without writing anything: returns the
        spools list for its history entry and the ledger rows that belong to it.
        The caller writes both in one transaction (persistence.attach_deductions
        or append_history), so a print cannot land without its deduction."""
        if not is_enabled("spoolman"):
            return [], []
        info = info if info is not None else last_spool_info(self.id)
        status = info.get("status")
        tray_printer = self._has_trays()
        used = []
        rows = []
        self._publish_parts(acct)
        part_g = acct.part_grams_by_spool()
        self._pin_accounting_densities(acct, per, density, info=info)
        for key, total_mm in per.items():
            # What partial deductions booked during the print is already in
            # the ledger; the final entry books only the rest.
            mm = total_mm - acct.booked_mm(key)
            spool_id, st, reason = key, "pending", None
            if key is None:
                if tray_printer:
                    st, reason = "discarded", "No spool is linked to the slot that was feeding"
                else:
                    spool_id = info.get("spool_id") if status == "found" else acct.start_spool
                    if spool_id is None and status == "none":
                        st, reason = "discarded", "No spool is assigned to this printer in Spoolman"
            key_density = acct.density_for(key)
            if key_density is None:
                key_density = self._density_fallback(acct, spool_id, override=density)
            grams = filament_mm_to_grams(mm, key_density) if mm > 0 else 0
            if grams <= 0:
                continue
            rows.append((spool_id, grams, mm, st, reason))
            if spool_id is not None and st == "pending":
                used.append({"id": spool_id, "g": round(grams + part_g.pop(spool_id, 0), 1)})
        used += [{"id": spool, "g": round(g, 1)} for spool, g in part_g.items()]
        entries = [
            ledger.new_entry(acct.print_id, self.id, spool_id, grams, mm, job_id=acct.job_id,
                             status=st, reason=reason, location=self.name, note=note)
            for spool_id, grams, mm, st, reason in rows
        ]
        for spool_id, grams, mm, st, _reason in rows:
            log.info(f"[Ledger] {self.name}: {mm:.0f} mm / {grams} g -> "
                  f"{('spool ' + str(spool_id)) if spool_id is not None else 'unknown spool'} ({st})")
        return used, entries

    async def pause(self) -> bool:
        return await self._driver_op("pause")

    async def resume(self) -> bool:
        return await self._driver_op("resume")

    async def stop_print(self) -> bool:
        return await self._driver_op("stop")

    async def request_status(self) -> bool:
        return await self._driver_op("request_status")

    async def camera_on(self) -> bool:
        return await self._driver_op("camera_on")

    async def request_file_list(self) -> bool:
        return await self._driver_op("request_file_list")

    async def fetch_file_info(self, filename: str) -> None:
        await self._driver_op("fetch_file_info", filename, default=None)

    async def fetch_thumbnail_data(self, filename: str) -> tuple[bytes, str] | None:
        return await self._driver_op("fetch_thumbnail_data", filename, default=None)

    async def learn_file(self, filename: str) -> bool:
        return await self._driver_op("learn_file", filename)

    async def start_print_file(self, filename: str, print_opts: dict | None = None) -> bool:
        self._pending_slot_map = None
        ok = await self._driver_op("start_file", filename, print_opts)
        if not ok:
            return False
        accepted = clean_slot_map(self.driver.accepted_slot_map() if self.driver is not None else None)
        # The printer may report the start before start_file() returns; in that
        # case the accounting already exists and gets the mapping directly.
        if self._acct is not None and self._acct.filename == filename:
            self._acct.slot_map = accepted
        else:
            self._pending_slot_map = accepted
        return True

    async def delete_files(self, names: list[str]) -> bool:
        return await self._driver_op("delete_files", names)

    async def delete_file(self, filename: str) -> bool:
        return await self._driver_op("delete_file", filename)

    async def set_speed(self, percent: int) -> bool:
        return await self._driver_op("set_speed", percent)

    async def after_light_change(self) -> None:
        await self._driver_op("after_light_change", default=None)

    async def set_light(self, on: bool) -> bool:
        """Switch the printer's light. Only meaningful where supports_light."""
        return await self._driver_op("set_light", on)

    def _light_state(self) -> bool | None:
        ls = self.status.get("LightStatus")
        if isinstance(ls, dict) and "SecondLight" in ls:
            return bool(ls["SecondLight"])
        return None

    async def _auto_light(self, on: bool) -> None:
        """Apply the auto-light option. Never raises: the light is a
        convenience and must not disturb print tracking."""
        if not (self.auto_light and self.supports_light and self.connected):
            return
        if self._light_state() is on:
            return
        try:
            await self.set_light(on)
        except Exception as e:
            log.warning(f"[Printer {self.name}] Auto light {'on' if on else 'off'} failed: {type(e).__name__}")

    async def _finish_print_extras(self, entry_id: str | None) -> None:
        """After a print ends: the end picture first (the light must still be
        on for it), then the light."""
        try:
            if entry_id:
                await self._save_print_picture(entry_id)
        finally:
            await self._auto_light(False)   # inline on purpose: sequenced after the end picture, not a channel call

    async def upload_file(self, local_path, remote_name: str, start_after: bool = False) -> bool:
        """Send a file already on disk to the printer's storage, optionally
        starting the print. Returns True on success; raises
        uploads.UploadError with a readable message on failure."""
        from uploads import UploadError
        if self.driver is None:
            raise UploadError(self.upload_unsupported_reason)
        try:
            ok = await self._driver_op("upload_file", local_path, remote_name, start_after=start_after)
        except UploadError:
            raise
        except DriverError as e:
            raise UploadError(str(e)) from e
        if ok and start_after:
            accepted = clean_slot_map(self.driver.accepted_slot_map() if self.driver is not None else None)
            if self._acct is not None and self._acct.filename == remote_name:
                self._acct.slot_map = accepted
            else:
                self._pending_slot_map = accepted
        return ok

    # ── Internal helpers ───────────────────────────────────────────────────────

    async def _camera_picture(self, max_age_s: float = 20.0, force: bool = False) -> bytes | None:
        """One JPEG from the camera, or None (no camera, offline, timeout).
        A picture taken in the last few seconds is reused, so the end-of-print
        picture and a notification about the same moment cost one grab --
        unless force skips that reuse, for a caller that specifically wants a
        fresh frame instead of whatever (possibly stale) one is cached."""
        if not self.camera_url or not self.connected:
            return None
        if not force:
            cached = getattr(self, "_picture_cache", None)
            if cached and time.monotonic() - cached[0] < max_age_s:
                return cached[1]
        jpeg = await asyncio.get_running_loop().run_in_executor(None, grab_jpeg, self.camera_url)
        if jpeg:
            self._picture_cache = (time.monotonic(), jpeg)
        return jpeg

    async def picture_with_light(self, settle_s: float = LIGHT_SETTLE_S) -> bytes | None:
        """A fresh camera picture for someone who asked for one: if the light
        is off, it is switched on for the picture and off again afterwards.
        A light that was already on is left alone."""
        if not self.camera_url or not self.connected:
            return None
        we_turned_it_on = False
        try:
            if self.supports_light and self._light_state() is False:
                we_turned_it_on = True
                try:
                    await self.set_light(True)
                    await asyncio.sleep(settle_s)     # let the camera adjust to the light
                except Exception as e:
                    log.warning(f"[Printer {self.name}] Could not turn the light on for the picture: {type(e).__name__}")
            return await self._camera_picture(force=we_turned_it_on, max_age_s=5)
        finally:
            if we_turned_it_on:
                try:
                    await self.set_light(False)
                except Exception as e:
                    log.warning(f"[Printer {self.name}] Could not turn the light back off after the picture: {type(e).__name__}")

    async def _save_print_picture(self, entry_id: str) -> None:
        """Keep a picture of the finished print with its history entry. Runs
        beside, never inside, history writing and filament deduction.

        Waits a few seconds first: the instant a print is reported done, the
        printer is usually still mid-way through its own end-of-print routine
        (parking/homing the toolhead, lowering the bed), so a picture taken
        right away often shows the toolhead blocking the model rather than the
        finished print. force=True on the grab skips reusing whatever picture
        a "print complete" notification may have already cached a moment ago
        for that exact same too-early instant.

        Turns the light on first if it's off -- regardless of the auto-light
        option, since a dark picture is useless either way -- and turns it
        back off itself afterward if auto-light wouldn't otherwise do that
        (auto-light is off, or this printer doesn't normally manage the light
        at print end at all)."""
        we_tried_the_light = False
        try:
            if not is_enabled("print_snapshot") or not is_enabled("camera"):
                return
            await asyncio.sleep(PRINT_PICTURE_DELAY_S)
            if self.supports_light and self.connected and self._light_state() is False:
                we_tried_the_light = True
                try:
                    await self.set_light(True)
                except Exception as e:
                    # the command may still have reached the printer (a timeout
                    # raises after the wire) — the finally's light-off must run
                    log.warning(f"[Printer {self.name}] Could not turn the light on for the picture: {type(e).__name__}")
            jpeg = await self._camera_picture(force=True)
            if not jpeg:
                return
            loop = asyncio.get_running_loop()
            if await loop.run_in_executor(None, save_snapshot, entry_id, jpeg) and \
               await loop.run_in_executor(None, update_history_entry, entry_id, {"snapshot": True}):
                await state.broadcast_to_browsers(
                    {"type": "history_snapshot", "id": entry_id, "printer_id": self.id})
            else:
                from persistence import delete_snapshots
                delete_snapshots([entry_id])   # entry vanished meanwhile
        except Exception as e:
            log.warning(f"[Printer {self.name}] Print picture skipped: {type(e).__name__}")
        finally:
            if we_tried_the_light:
                try:
                    await self.set_light(False)
                except Exception as e:
                    log.warning(f"[Printer {self.name}] Could not turn the light back off after the picture: {type(e).__name__}")

    def _announce_service_due(self) -> None:
        """After a print has been added to the history: tell about service reminders that came due."""
        try:
            if not is_enabled("service_log"):
                return
            for t in service.take_due(self.id):
                state.publish("service_due", printer_id=self.id, printer=self.to_dict(),
                              data={"task": t["name"], "since": t["since"],
                                    "unit": t["unit"], "interval": t["interval"]})
        except Exception as e:
            log.warning(f"[Printer {self.name}] Service reminder skipped: {type(e).__name__}")

    def _print_ids(self, acct: PrintAccounting | None = None) -> dict:
        """The running print's identity, for the lifecycle payloads."""
        if acct is None:
            acct = self._acct
        return {"print_id": acct.print_id if acct is not None else None,
                "job_id": acct.job_id if acct is not None else None}

    def _notify_reason(self, reason: dict) -> None:
        """A new pause/error reason was just recorded: publish it, with the
        cause as facts. Pauses started from Spooler itself aren't news."""
        kind, cat = reason["kind"], reason.get("category")
        if kind == "pause" and reason.get("initiated_by") == "spooler":
            return
        if cat == "filament_runout" and kind in ("pause", "error"):
            state.publish("filament_runout", printer_id=self.id, printer=self.to_dict(),
                          data={"reason": reason, "priority": "high", **self._print_ids()})
        elif kind == "error":
            state.publish("print_error", printer_id=self.id, printer=self.to_dict(),
                          data={"reason": reason, "priority": "urgent", **self._print_ids()})
        elif kind == "pause":
            state.publish("print_paused", printer_id=self.id, printer=self.to_dict(),
                          data={"reason": reason, "priority": "high", **self._print_ids()})

    def _track_connection_for_notifications(self) -> None:
        """Delayed 'printer offline' and 'printer back online' notices."""
        if self.connected:
            task = getattr(self, "_offline_task", None)
            if task is not None:
                task.cancel()
                self._offline_task = None
            if getattr(self, "_offline_notified", False):
                self._offline_notified = False
                state.publish("printer_online", printer_id=self.id, printer=self.to_dict())
        elif getattr(self, "_offline_task", None) is None and not getattr(self, "_offline_notified", False):
            try:
                self._offline_task = asyncio.get_running_loop().create_task(self._offline_after_delay())
            except RuntimeError:
                pass

    async def _offline_after_delay(self) -> None:
        minutes = notifylib.event_settings("printer_offline").get("minutes", 5)
        try:
            minutes = max(1.0, float(minutes))
        except (TypeError, ValueError):
            minutes = 5.0
        try:
            await asyncio.sleep(minutes * 60)
        except asyncio.CancelledError:
            return
        self._offline_task = None
        if self.connected:
            return
        if time.monotonic() < getattr(self, "_expected_offline_until", 0.0):
            # Spooler switched the plug off on purpose (auto power-off): the
            # delayed "printer offline" notice would be noise, not news.
            return
        self._offline_notified = True
        state.publish("printer_offline", printer_id=self.id, printer=self.to_dict(), data={"minutes": minutes, "priority": "high"})

    def _check_notifications(self) -> None:
        if not is_enabled("notifications"):
            return
        s = load_notif_settings()
        wanted = notifylib.key_wanted
        ns = self._notif_state
        snapshot = self.snapshot()
        snap_print = snapshot.get("print") or {}
        temps = snapshot.get("temps") or {}
        state_name  = snapshot.get("state") or "unknown"
        nozzle      = temps.get("nozzle")
        layer       = snap_print.get("layer")
        is_idle     = state_name == "idle"
        is_printing = state_name in ("printing", "paused")
        is_done     = state_name in ("complete", "cancelled")

        # CC2 typically goes printing→idle on completion (no complete report).
        # Fire "finished" on any transition away from an active print state.
        # A print that was running stays "in a print" through busy statuses at its
        # end (a CC2 shows 'busy' for a moment while it retracts/cools), so the
        # status just before the end isn't what decides.
        if state_name in ("printing", "pausing", "paused", "stopping"):
            ns["in_print"] = True
        _print_ended = (is_done or is_idle) and ns.get("in_print", False)
        if is_done or is_idle:
            ns["in_print"] = False
        if _print_ended and wanted("finished"):
            fname = snap_print.get("filename") or ""
            if state_name == "cancelled":
                # Who stopped it decides whether auto power-off arms: a cancel
                # Spooler sent is a deliberate action, not a finished print.
                recent_cmd = (self._last_spooler_cmd_at is not None
                              and time.time() - self._last_spooler_cmd_at <= 15)
                state.publish("print_cancelled", printer_id=self.id, printer=self.to_dict(),
                              data={"filename": fname,
                                    "initiated_by": "spooler" if recent_cmd else "printer",
                                    **self._print_ids()})
            else:
                state.publish("print_complete", printer_id=self.id, printer=self.to_dict(),
                              data={"filename": fname, **self._print_ids()})

        # Idle for the hot-nozzle warning: the canonical state is idle and a
        # legacy machine-level mode (CC1 CurrentStatus) is not saying busy.
        idle_now = is_idle and self._machine_idle()
        if not idle_now:
            ns["idle_since"] = None
        elif ns.get("idle_since") is None:
            ns["idle_since"] = time.time()
        settled = idle_now and time.time() - ns["idle_since"] >= HOT_IDLE_SETTLE_S
        if is_idle and wanted("nozzle_idle") and nozzle is not None:
            thr = s.get("nozzle_idle", {}).get("threshold", 50)
            ended_at = ns.get("print_ended_at") or 0
            just_ended = time.time() - ended_at < HOT_IDLE_AFTER_PRINT_END_S
            if nozzle > thr and not ns["nozzle_idle_fired"] and not just_ended and settled:
                state.publish("nozzle_hot_idle", printer_id=self.id, printer=self.to_dict(), data={"temp": nozzle})
                ns["nozzle_idle_fired"] = True
            elif nozzle <= thr - 5:          # a few degrees of margin so a reading hovering at the limit can't repeat it
                ns["nozzle_idle_fired"] = False
        elif is_printing or (nozzle is not None and nozzle <= s.get("nozzle_idle", {}).get("threshold", 50) - 5):
            # Re-arm only when a print starts or the nozzle has cooled: a status that
            # flickers away from idle for a moment (preparing, busy) must not repeat the warning.
            ns["nozzle_idle_fired"] = False

        # A status push can arrive before host.connected() after a long outage
        # (for example while a CC2 registration is still refused). A pre-outage
        # hot reading is stale after that long offline; clear it here too so the
        # first cold reading cannot announce a cool-down before _mark_online()
        # runs. A still-hot reading below arms it again normally.
        if ((self.offline_since is not None)
                and time.time() - self.offline_since >= COOLED_STALE_OFFLINE_S):
            ns["nozzle_hot_seen"] = False
            ns["bed_hot_seen"] = False

        # Nozzle cooled: its own block and threshold. Armed hot while idle,
        # fires exactly once on the crossing below. The flag survives a print
        # that starts while hot — the whole hot stretch ends with one cooled
        # event. The physical dependency is deliberate: without it, every cold
        # printer would announce "cooled down" at boot.
        if wanted("nozzle_cooled") and nozzle is not None:
            cthr = s.get("nozzle_cooled", {}).get("threshold", 50)
            if nozzle > cthr + 5:
                # Meaningfully hot: a fresh crossing may fire. Inside the band
                # (threshold < temp <= threshold + 5) a crossing stays spent —
                # the bed hovered at 30.0/30.5 and double-fired live.
                ns["nozzle_hot_seen"] = True
                ns["nozzle_cool_latched"] = False
            elif nozzle > cthr:
                ns["nozzle_hot_seen"] = True
            elif is_idle and nozzle <= cthr and ns.get("nozzle_hot_seen") and not ns.get("nozzle_cool_latched"):
                # Fires AT the threshold the user set — a crossing event, not
                # a sustained-state warning. The latch + band handle the
                # hover; the hot-idle warning above keeps its own margins
                # (repeating a warning while hovering is its failure mode,
                # missing a crossing is not).
                state.publish("nozzle_cooled", printer_id=self.id, printer=self.to_dict(), data={"temp": nozzle})
                ns["nozzle_hot_seen"] = False
                ns["nozzle_cool_latched"] = True
            elif not is_printing and nozzle <= cthr:
                # A cold crossing off-idle (preparing, busy) isn't news either.
                ns["nozzle_hot_seen"] = False

        # Bed cooled: the bed cools far slower than the nozzle and holds the
        # part — its own threshold block, armed hot in any state, fired once
        # below threshold - 5 once the printer is no longer printing.
        bed = temps.get("bed")
        if wanted("bed_cooled") and bed is not None:
            bthr = s.get("bed_cooled", {}).get("threshold", 40)
            if bed > bthr + 5:
                ns["bed_hot_seen"] = True
                ns["bed_cool_latched"] = False
            elif bed > bthr:
                ns["bed_hot_seen"] = True
            elif bed <= bthr and ns.get("bed_hot_seen") and not ns.get("bed_cool_latched") \
                    and not is_printing and state_name not in PAUSED_STATES:
                state.publish("bed_cooled", printer_id=self.id, printer=self.to_dict(), data={"temp": bed})
                ns["bed_hot_seen"] = False
                ns["bed_cool_latched"] = True

        # Once per print: a busy or paused status in between, or a layer reading that
        # dips, must not announce the same layer again. The flag resets when the print ends.
        if not ns.get("in_print"):
            ns["layer_fired"] = False
            ns["layer_seen"] = None
        elif is_printing and wanted("layer") and layer is not None:
            target = s.get("layer", {}).get("layer", 1)
            if layer >= target and not ns["layer_fired"]:
                # Spooler started in the middle of a print that is already past the layer: too late to announce it.
                if ns["layer_seen"] is not None or layer <= target:
                    state.publish("layer_reached", printer_id=self.id, printer=self.to_dict(), data={"layer": layer, "target": target})
                ns["layer_fired"] = True
            ns["layer_seen"] = layer

        if is_printing and wanted("nozzle_printing") and nozzle is not None:
            thr = s.get("nozzle_printing", {}).get("threshold", 260)
            if nozzle > thr and not ns["nozzle_hot_fired"]:
                state.publish("nozzle_overheat", printer_id=self.id, printer=self.to_dict(), data={"temp": nozzle, "priority": "high"})
                ns["nozzle_hot_fired"] = True
            elif nozzle <= thr:
                ns["nozzle_hot_fired"] = False
        elif not is_printing:
            ns["nozzle_hot_fired"] = False

        ns["last_status"] = state_name

    @property
    def firmware_version(self) -> str | None:
        """The printer's firmware/software version as it reports it, if it does."""
        if self._snapshot is not None and self._snapshot.get("firmware_version"):
            return str(self._snapshot["firmware_version"])
        v = (self.attrs or {}).get("FirmwareVersion")
        return str(v) if v else None

    def _firmware_tested(self, version: str | None) -> bool | None:
        meta = self._driver_metadata
        if meta is not None and (meta.firmware_tested or meta.firmware_notes):
            return firmware.is_tested_in(meta.firmware_tested, version)
        return firmware.is_tested(self.printer_type, version)

    def _firmware_note(self, version: str | None) -> str | None:
        meta = self._driver_metadata
        if meta is not None and (meta.firmware_tested or meta.firmware_notes):
            return firmware.note_for_in(meta.firmware_notes, version)
        return firmware.note_for(self.printer_type, version)

    def _note_firmware(self) -> None:
        """Log (and optionally notify about) the first time a firmware version
        is seen on this printer, and whenever it changes -- the moment things
        typically break. Safe to call on every update."""
        version = self.firmware_version
        if not version or version == getattr(self, "_fw_noted", None):
            return
        self._fw_noted = version
        previous = firmware.last_seen(self.id)
        if previous == version:
            return
        try:
            firmware.remember(self.id, version)
        except OSError:
            pass
        tested = self._firmware_tested(version)
        verdict = "" if tested else " It has not been tested with this version of Spooler." if tested is False else ""
        if previous is None:
            log.info(f"[Printer {self.name}] Firmware {version}.{verdict}")
            return
        log.info(f"[Printer {self.name}] Firmware changed: {previous} -> {version}.{verdict}")
        state.publish("firmware_changed", printer_id=self.id, printer=self.to_dict(),
                      data={"from": previous, "to": version, "tested": tested})

    def _mark_seen(self) -> None:
        """Record that the printer itself just said something (a message
        received, a poll that succeeded)."""
        self.last_seen = time.time()

    async def _broadcast_state(self) -> None:
        # last_seen is NOT touched here: this runs for browser-side reasons too
        # (a renamed printer, a disconnect notice) that say nothing about the
        # printer. Protocols call _mark_seen() where they actually hear from it.
        self._check_notifications()
        self._track_connection_for_notifications()
        d = self.to_dict()
        forensics.note_status(self.id, d)
        state.publish("status_update", printer_id=self.id, printer=d)
        await state.broadcast_to_browsers({
            "type":    "printer_update",
            "printer": d,
        })

    def _finish_current_pause(self) -> None:
        """Close out the most recent still-open pause segment (resume, or the
        print ending while still paused)."""
        for p in reversed(self._current_print_pauses):
            if p["until"] is None:
                now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
                p["until"] = now_iso
                try:
                    started = time.mktime(time.strptime(p["since"], "%Y-%m-%dT%H:%M:%S"))
                    ended   = time.mktime(time.strptime(now_iso, "%Y-%m-%dT%H:%M:%S"))
                    p["duration_s"] = int(ended - started)
                except Exception:
                    p["duration_s"] = None
                break

    def _update_state_reason(self, display_state: str) -> None:
        """Set/clear self.state_reason as the printer enters or leaves a
        pause/stop/error state. Set once on first entry into a given kind
        (pausing->paused keeps the same reason, doesn't reset "since"),
        cleared only on resuming to "printing" — NOT on returning to "idle",
        since the whole point is that the last reason stays visible until the
        next print actually starts (see _check_print_transition's "start"
        branch for that reset)."""
        kind = _KIND_BY_DISPLAY_STATE.get(display_state)
        was_pause = self.state_reason is not None and self.state_reason["kind"] == "pause"

        if kind is None:
            # "preparing" after a pause is the printer reheating or levelling to carry on.
            if display_state in ("printing", "preparing") and was_pause:
                self._finish_current_pause()
                self.state_reason = None
            return

        if self.state_reason is None or self.state_reason["kind"] != kind:
            hint = self._series_reason_hint() or {}
            if self._last_spooler_cmd_at is not None and time.time() - self._last_spooler_cmd_at <= 15:
                initiated_by = "spooler"
            elif hint.get("message") or hint.get("code"):
                initiated_by = "printer"
            elif kind == "pause" and self._pause_matches_the_file():
                initiated_by = "gcode"
            else:
                initiated_by = "unknown"
            message = hint.get("message") or ""
            action = hint.get("action") or ""
            if (kind == "pause" and not message and not action
                    and initiated_by not in ("spooler", "gcode")):
                action = "Check the printer's display for the reason."
            self.state_reason = {
                "kind":         kind,
                "initiated_by": initiated_by,
                "code":         str(hint["code"]) if hint.get("code") not in (None, "") else "",
                "category":     hint.get("category") or "unknown",
                "message":      message,
                "action":       action,
                "raw":          hint.get("raw") or {},
                "since":        time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            self._notify_reason(self.state_reason)
            if kind == "pause":
                if initiated_by == "unknown" and forensics.captures_enabled():
                    try:
                        cfields = dict(self.diagnostic_capture_fields("pause_unknown"))
                        cfields["recent_status"] = forensics.recent_status(self.id)
                        forensics.capture("pause_unknown", cfields, printer_id=self.id,
                                          printer_type=self.printer_type,
                                          firmware_version=self.firmware_version,
                                          print_id=self.forensic_print_id())
                    except Exception:
                        pass
                self._current_print_pauses.append({
                    "since":        self.state_reason["since"],
                    "until":        None,
                    "duration_s":   None,
                    "initiated_by": initiated_by,
                    "category":     self.state_reason["category"],
                })
        elif (kind == "pause" and self.state_reason.get("initiated_by") == "unknown"
              and self._pause_matches_the_file()):
            # The frame that first says "pausing" still reports the layer it is
            # leaving; once the planned layer arrives, the exact match lands.
            # Upgrade only — a Spooler/printer attribution is never replaced.
            self.state_reason["initiated_by"] = "gcode"
            for p in reversed(self._current_print_pauses):
                if p["until"] is None:
                    p["initiated_by"] = "gcode"
                    break

    def _check_standalone_fault(self, display_state: str) -> None:
        """A fault code can appear while the printer is doing something that
        isn't part of any print at all -- a manual bed levelling or
        calibration run, say -- so classify_display_state's kind mapping
        (which only covers print-related states) never notices it and
        _update_state_reason never fires. This fills that gap: it only looks
        when display_state isn't already a print-flow state, notifies once
        per new code (not on every poll while it's still the same one), and
        clears itself once the printer is idle again with nothing reported."""
        if display_state in ("printing", "pausing", "paused", "stopping", "cancelled", "error"):
            return
        hint = self._series_reason_hint() or {}
        code = str(hint["code"]) if hint.get("code") not in (None, "") else ""
        if not code:
            self.standalone_fault = None
            return
        if self.standalone_fault is not None and self.standalone_fault.get("code") == code:
            return
        self.standalone_fault = {
            "code":     code,
            "category": hint.get("category") or "unknown",
            "message":  hint.get("message") or "",
            "action":   hint.get("action") or "",
            "since":    time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        state.publish("printer_fault", printer_id=self.id, printer=self.to_dict(),
                      data={"reason": self.standalone_fault, "priority": "high"})

    async def _check_print_transition(self) -> None:
        if self._pending_finish is not None and not await self._retry_pending_finish():
            return
        snapshot = self.snapshot()
        snap_print = snapshot.get("print") or {}
        cur_state = snapshot.get("state") or "unknown"
        cur_print_state = snapshot.get("print_state") or cur_state
        raw_code = self._raw_status_code(snapshot)
        # A CC1 starting a print with auto-leveling reports "no print" (0) for
        # a moment while its machine mode is still busy (not idle). That is
        # not the end of the print; skip the sample and keep the previous
        # state so the next one isn't taken for a new start either.
        cur_status = raw_code if is_number(raw_code) else None
        if (cur_status == 0 and self._last_legacy_code in ACTIVE_STATUSES - PRINTING_STATUSES
                and not self._machine_idle()):
            return
        pi = self._decoded_printinfo()
        filename = snap_print.get("filename") or ""
        layer = snap_print.get("layer")
        total_layer = snap_print.get("total_layer")
        print_time = _num_or_zero(snap_print.get("time_elapsed_s"))
        total_mm = _num_or_zero(snap_print.get("filament_mm"))

        event = classify_state_transition(self._last_print_state, cur_print_state)

        # Safety net: a print that had been extruding but whose last state was
        # some other busy one (preparing, stopping, ...) still ended when the
        # printer goes idle/complete. Also covers a start whose pre-heat was
        # cancelled before anything printed: the start fired (accounting,
        # queue, notifications), so the end must fire too.
        if (event is None and cur_print_state in END_STATES and self._acct is not None
                and self._last_print_state in ACTIVE_STATES
                and (self._acct.total_mm() > 0 or self._print_start_time is not None)):
            event = "end"

        display_state = "offline" if not self.connected else cur_state
        self._update_state_reason(display_state)
        self._check_standalone_fault(display_state)

        extras_started = False
        first_status = self._last_print_state is None
        now_active = cur_print_state in ACTIVE_STATES | PAUSED_STATES
        saved = (await asyncio.to_thread(load_active, self.id)
                 if first_status and not now_active else None)

        layer_value = _num_or_zero(layer)
        total_value = _num_or_zero(total_layer)
        if now_active:
            self._max_total_layer   = max(self._max_total_layer, total_value or 0)
            self._max_current_layer = max(self._max_current_layer, layer_value or 0)

        if first_status and not now_active and saved is not None:
            # Spooler was off while a print ended: don't lose what it used. If the
            # printer still shows that print's final figure, use it rather than
            # the last one we had time to save.
            if cur_print_state == "complete" and filename == saved.filename:
                if self.estimated_filament:
                    saved.observe(total_mm, estimated=True)
                else:
                    saved.observe(total_mm)
            end_state = self._end_state_for(cur_print_state)
            saved_time: float = print_time if filename == saved.filename else 0.0
            await self._flush_orphaned_accounting(saved, end_state, saved_time)
            await self._queue_print_ended(cur_print_state, saved)
            asyncio.create_task(self._auto_light(False))      # light-off is machine sequencing (end choreography), not a channel call
        elif first_status and now_active and self._pending_job_id is None and self._pending_owner is None:
            # First thing seen after (re)start is a print in progress: carry on
            # where we left off instead of treating it as a new print. A pending
            # job/owner cannot come from before a restart (it is in memory only),
            # so it is a print the queue just started and that poll saw first.
            resumed, saved = await asyncio.to_thread(
                self._resume_saved_accounting, filename)
            if resumed and saved is not None:
                log.info(f"[Printer {self.name}] Resumed filament accounting for the running print "
                      f"({saved.total_mm():.0f} mm so far)")
            else:
                if saved is not None:
                    # The saved print is a different one: it ended while Spooler was stopped.
                    # Its end was not observed (a new print is already running), so it is
                    # recorded as cancelled — the bucket history uses for "did not complete".
                    await self._flush_orphaned_accounting(saved, "cancelled")
                self._acct = PrintAccounting(current_spool=self._tray_spool(), filename=filename,
                                             started_at=None)
                self._print_start_time = None
                await self._flush_accounting(force=True)
            event = None      # not a new print: no "started" notice, light or history reset

        if event == "start":
            self.state_reason = None
            self._current_print_pauses = []
            self._current_print_owner = self._pending_owner
            self._pending_owner = None
            self._current_print_via = self._pending_via
            self._pending_via = None
            job_id = self._pending_job_id
            self._pending_job_id = None
            # Labels belong to the job: a direct print (no job) must never pick
            # up a queued handoff left behind by a start that did not happen.
            labels = dict(self._pending_labels) if job_id is not None and self._pending_labels else {}
            self._pending_labels = None
            started_by, self._pending_started_by = self._pending_started_by, None
            leveling, self._pending_leveling = self._pending_leveling, None
            slot_map, self._pending_slot_map = self._pending_slot_map, None
            self._print_start_time = time.time()
            self._max_total_layer   = total_value
            self._max_current_layer = layer_value
            # A genuinely new print: per-print bookkeeping that survived in the
            # driver must not leak into the fresh accounting.
            self._reset_per_print_extrusion()
            self._eta_shadow, self._eta_file = None, None     # a new print measures its own pace
            # The accounting (and its print id) exists before the event, so both
            # carry the same identity the history entry will use.
            acct = PrintAccounting(current_spool=self._tray_spool(), filename=filename,
                                   started_at=self._print_start_time, job_id=job_id,
                                   owner=self._current_print_owner, labels=labels,
                                   started_by=started_by, via=self._current_print_via,
                                   slot_map=slot_map)
            self._acct = acct
            state.publish("print_started", printer_id=self.id, printer=self.to_dict(),
                          data={"filename": filename,
                                "print_id": acct.print_id, "job_id": job_id,
                                # What the start asked for: True/False, or None for a
                                # print started on the printer or from a slicer.
                                "leveling": leveling})
            await self._flush_accounting(force=True)
            asyncio.create_task(self._capture_start_spool(acct))
        elif self._acct is not None and now_active:
            self._observe_extrusion()
        if event != "end":
            self._note_eta_shadow(pi, now_active, cur_print_state in PAUSED_STATES)

        if event == "end":
            # The hot-idle warning stays silent right after a print: the
            # nozzle is SUPPOSED to be hot then, and the cooled event tells
            # the rest of the story (observed live 2026-11-28: "Nozzle is
            # 224°C while idle" 5 s after print_complete).
            self._notif_state["print_ended_at"] = time.time()
            filament_mm: float = total_mm
            completed = cur_print_state == "complete"
            # The accounting (and its id) exists before the first await of the
            # end path, so edits know the print is finishing from here on, and
            # its labels are snapshotted under the same lock `prints.edit` uses.
            self._end_eta_shadow(filename, completed, print_time)
            acct = self._acct or PrintAccounting(current_spool=self._tray_spool())
            final_labels = await asyncio.to_thread(begin_finish, acct)
            # The snapshot is taken and edits are refused from here on; detach
            # before any other finish await so no save can recreate this print's
            # running row after it has finished.
            self._acct = None
            try:
                await self._queue_print_ended(cur_print_state)
                # The print may have ended while still paused (rare — most
                # protocols resume before stopping — but cheap to guard against
                # leaving a pause segment with no "until"). The reason by now may
                # be the stop reason (cancel-while-paused replaces it), so the
                # condition is an OPEN SEGMENT, not the reason's kind.
                if any(p["until"] is None for p in self._current_print_pauses):
                    self._finish_current_pause()
                reason = self.state_reason  # kept as-is on the live printer; only copied into history
                # The accounting knows the true total even if the printer's counter
                # was reset during the print; the history should agree with it.
                if completed or not self.estimated_filament:
                    if self.estimated_filament:
                        acct.observe(filament_mm, estimated=True)
                    else:
                        acct.observe(filament_mm)
                filament_mm = acct.total_mm()
                # A printer that reports no extrusion counter at all (the CC1 since
                # its autumn-2026 firmware: PrintInfo has no TotalExtrusion) would
                # book every print as 0 g and never debit a spool. Use the slicer's
                # estimate for the file instead, when Spooler has seen the file.
                estimated = False
                if filament_mm <= 0 and filename and "TotalExtrusion" not in pi:
                    est_mm = self._estimated_file_mm(filename, completed)
                    if est_mm > 0:
                        acct.observe(est_mm)
                        filament_mm = acct.total_mm()
                        estimated = True
                # Heating and feeding by hand (loading filament, clearing a clog) looks like a
                # short "print" with some filament, but no file and no print time: not a print.
                if filament_mm > 0 and not filename and not print_time:
                    log.info(f"[Printer {self.name}] Ignored {filament_mm:.0f} mm of filament fed with no print running")
                elif filament_mm > 0 or filename:
                    loop = asyncio.get_running_loop()
                    density, info = await loop.run_in_executor(None, _probe_spool, self.id)
                    if density is not None:
                        sid0 = info.get("spool_id") if info.get("status") == "found" else None
                        self._remember_density(sid0, density)
                    per = acct.finish()
                    fetched = await self._resolve_print_densities(acct, per, info)
                    filament_g = self._grams_for_per(acct, per, density, info=info)
                    end_state = self._end_state_for(cur_print_state)
                    # The accounting's id doubles as the history id, so a ledger entry
                    # ("<history id>:<spool>") points straight at its print.
                    entry = {
                        "id":            acct.print_id,
                        "timestamp":    time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "printer_id":   self.id,
                        "printer_name": self.name,
                        "filename":     filename,
                        "filament_mm":  round(filament_mm, 1),
                        "filament_g":   filament_g,
                        "print_time_s": int(print_time),
                        "completed":    completed,
                        "end_state":     end_state,
                        "stop_reason":   reason["category"] if reason else None,
                        "error_code":    reason["code"] if reason and reason["kind"] == "error" and reason["code"] else None,
                        "error_message": reason["message"] if reason and reason["kind"] == "error" and reason["message"] else None,
                        "initiated_by":  reason["initiated_by"] if reason else None,
                        "owner":         self._current_print_owner,
                        "via":           self._current_print_via,
                        "started_by":    acct.started_by,
                        "queue_job_id":  acct.job_id,
                        "pauses":        list(self._current_print_pauses),
                        # The slicer's estimate, against which Stats measures the print (#157).
                        "estimated_time_s": gcode.planned_time_s(self._file_meta(filename)),
                        "started_at":    (time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(self._print_start_time))
                                          if self._print_start_time else None),
                    }
                    # The queue's planned labels have been on the record since the
                    # start; a job edit during the print replaced them. Nothing is
                    # copied from the job after this write (#240).
                    entry.update(final_labels)
                    if estimated:
                        entry["filament_estimated"] = True
                    if self._max_total_layer > 0:
                        entry["total_layers"]  = self._max_total_layer
                        entry["current_layer"] = max(self._max_current_layer, self._max_total_layer if completed else 0)
                    # The filament figures are settled now, so the history row and its
                    # ledger entries are written in one transaction below.
                    used, deductions = await self._deductions(acct, per, density, info=info)
                    if used:
                        entry["spools"] = used
                    material, vendor = await self._history_filament_info(used, info, fetched)
                    if material:
                        entry["material"] = material
                    if vendor:
                        entry["vendor"] = vendor
                    pending_finish = {
                        "entry": entry, "deductions": deductions, "print_time": print_time,
                        "filament_mm": filament_mm, "filament_g": filament_g,
                        "density": density if density is not None else self._display_density(),
                        "end_state": end_state,
                    }
                    if not await self._write_finished_entry(entry, deductions):
                        self._pending_finish = pending_finish
                        self._set_last_print_state(cur_print_state, raw_code)
                        return
                    extras_started = True
                    await self._complete_finished_write(pending_finish)
                self._acct = None
                self._current_print_owner = None
                self._current_print_via = None
                self._pending_slot_map = None
                self._max_total_layer = 0.0
                self._max_current_layer = 0.0
                if not extras_started:
                    await self._wait_accounting_saves()
                    await asyncio.to_thread(clear_active, self.id, acct.print_id)
            finally:
                if self._pending_finish is None:
                    await asyncio.to_thread(state.clear_print_finishing, acct.print_id)

        if event == "end" and not extras_started:
            asyncio.create_task(self._finish_print_extras(None))   # no history entry, still switch the light off

        self._set_last_print_state(cur_print_state, raw_code)


class PluginDriverConnection(PrinterConnection):
    """Core lifecycle around a driver created by a plugin's registered factory.

    The factory receives the connection config dict; the core keeps ownership
    of connect/reconnect, the watchdog, the state machine and broadcast."""

    def __init__(self, printer_id: str, ip: str, name: str, *,
                 printer_type: str, driver_factory, metadata,
                 plugin_id: str | None = None,
                 mainboard_id: str = "", access_code: str = "") -> None:
        self.driver_factory = driver_factory
        self.driver_metadata = metadata
        self._plugin_driver = True
        self._plugin_id = plugin_id
        super().__init__(printer_id, ip, name, mainboard_id,
                         printer_type=printer_type, access_code=access_code)
