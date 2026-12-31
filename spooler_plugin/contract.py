"""The driver contract: canonical snapshots, driver metadata and host callbacks.

A driver owns one printer protocol.  It translates protocol frames into the
canonical snapshot below and implements the printer's semantic operations.  The
core (``printers/base.py``) owns the connection lifecycle, the state machine,
accounting, history, notifications and the browser payload; it hands a driver a
small host object for every side effect.

The snapshot follows the #190 rule: every key is present, an unknown value is
``None`` and a reported ``0`` stays ``0``.  First-party drivers may also carry
the legacy ``raw_status`` / ``attrs`` blocks so the current browser keeps
reading today's wire shape until #190/#184 migrate the frontend.
"""

from __future__ import annotations

import errno
import socket
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

# ── Canonical state vocabulary ───────────────────────────────────────────────

STATES = frozenset({
    "idle", "preparing", "printing", "pausing", "paused", "stopping",
    "complete", "cancelled", "error", "unknown",
})

# The shared numeric status space protocol drivers translate their own enum
# onto; the public classify_display_state() helper and the drivers use it.
STATE_BY_LEGACY_CODE = {
    0:  "idle",
    1:  "preparing",   # homing
    2:  "printing",
    3:  "printing",
    4:  "printing",
    5:  "pausing",
    6:  "paused",
    7:  "stopping",
    8:  "cancelled",
    9:  "complete",
    10: "preparing",   # file checking
    11: "preparing",   # printer checking
    12: "printing",    # recovering (resuming after e.g. power loss)
    13: "printing",    # printing (recovery)
    14: "error",
    15: "preparing",   # warming up
    16: "preparing",   # preheating
    17: "preparing",   # resonance test
    18: "preparing",   # warming up
    19: "preparing",   # warming up
    20: "preparing",   # leveling
    21: "preparing",   # warming up
    22: "preparing",   # resonance test completed
    23: "preparing",   # filament auto-feeding
    24: "preparing",   # filament unloading
    25: "preparing",   # filament unloading abnormal
    26: "preparing",   # filament unloading paused
}

# Lifecycle states used by the transition machine.  ``recovering`` is the
# CC2's recovering code (12): it may start a print but is not a printing code
# for ending one; ``service`` is the non-print busy state for CC1 screen
# filament feed/unload (23-26), which shows as "preparing" but must not start
# or end a print.
ACTIVE_STATES = frozenset({"preparing", "printing", "stopping", "recovering"})
PAUSED_STATES = frozenset({"pausing", "paused"})
PRINTING_STATES = frozenset({"printing"})
END_STATES = frozenset({"idle", "complete", "cancelled", "error"})
SERVICE_STATE = "service"
RECOVERING_STATE = "recovering"

KIND_BY_STATE = {
    "pausing":   "pause",
    "paused":    "pause",
    "stopping":  "stop",
    "cancelled": "stop",
    "error":     "error",
}

# Reverse map used to build the legacy-shaped PrintInfo from a canonical
# snapshot when a driver supplies only the canonical snapshot.
LEGACY_CODE_BY_STATE = {
    "idle": 0, "preparing": 1, "printing": 2, "pausing": 5, "paused": 6,
    "stopping": 7, "complete": 9, "cancelled": 8, "error": 14, "unknown": None,
}


def state_from_status_code(status_code: Any, busy_between_prints: bool = False) -> str:
    """Canonical display state for a legacy numeric status code."""
    if status_code is None:
        return "idle"
    if busy_between_prints and status_code == 0:
        return "preparing"
    return STATE_BY_LEGACY_CODE.get(status_code, "unknown")  # type: ignore[arg-type]


def print_state_from_status_code(status_code: Any, busy_between_prints: bool = False) -> str:
    """The lifecycle/transition state for a legacy numeric status code.

    Display state and transition state mostly agree; the exceptions preserve
    the old SDCP behaviour: filament feed/unload (23-26) shows as preparing but
    is not a print; an idle status with a busy machine mode is still idle for
    transitions; recovering (12) can start a print but does not end one.
    """
    if status_code is None:
        return "idle"
    if busy_between_prints and status_code == 0:
        return "idle"
    if status_code in (23, 24, 25, 26):
        return SERVICE_STATE
    if status_code == 12:
        return RECOVERING_STATE
    return STATE_BY_LEGACY_CODE.get(status_code, "unknown")  # type: ignore[arg-type]


def classify_state_transition(prev_state: str | None, cur_state: str | None) -> str | None:
    """Pure canonical state-machine step: ``start``, ``end`` or ``None``.

    ``start`` excludes a resume from a pause; ``end`` fires when a printing or
    paused printer reaches an end/idle state.  The caller adds the accounting
    safety net for a print that ends from a busy non-printing state.
    """
    if cur_state in ACTIVE_STATES and prev_state not in ACTIVE_STATES | PAUSED_STATES:
        return "start"
    if cur_state in END_STATES and prev_state in PRINTING_STATES | PAUSED_STATES:
        return "end"
    return None


# ── Offline reasons ──────────────────────────────────────────────────────────

# Why a printer is unreachable, as a small code the state can carry. Deliberately
# never the exception's message: that can contain the IP, access code or a serial.
OFFLINE_REASONS = frozenset({"refused", "timeout", "unreachable", "auth", "silent", "error"})


def classify_offline_reason(exc: BaseException) -> str:
    """The reason code for a failed connect or poll."""
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, ConnectionRefusedError):
        return "refused"
    if isinstance(exc, socket.gaierror):
        return "unreachable"
    # aiomqtt's MqttCodeError carries the MQTT reason code: 4/5 on paho 1.x,
    # but paho 2.x maps CONNACK 4/5 to ReasonCode values 134/135.
    rc = getattr(exc, "rc", None)
    if getattr(rc, "value", rc) in (4, 5, 134, 135):
        return "auth"
    if isinstance(exc, OSError) and exc.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH,
                                                  errno.EHOSTDOWN, errno.ENETDOWN):
        return "unreachable"
    return "error"


# ── Canonical snapshot shape ─────────────────────────────────────────────────

def empty_snapshot() -> dict:
    """A complete canonical snapshot with every value unknown (None)."""
    return {
        "state": "unknown",
        "print_state": None,
        "phase": None,
        "print": {
            "filename": None,
            "progress": None,
            "layer": None,
            "total_layer": None,
            "time_elapsed_s": None,
            "time_remaining_s": None,
            "time_total_s": None,
            "filament_mm": None,
        },
        "temps": {
            "nozzle": None, "nozzle_target": None,
            "bed": None, "bed_target": None,
            "chamber": None, "chamber_target": None,
        },
        "fans": {"part": None, "aux": None, "chamber": None},
        "speed_factor": None,
        "canvas": None,
        "reason": None,
        "firmware_version": None,
        "camera_url": None,
        "camera_connected": None,
        "attrs": {},
        "raw_status": None,
        "levelling": False,
    }


def normalize_snapshot(snapshot: dict | None) -> dict:
    """Return a complete snapshot dict, keeping every reported value as-is.

    Missing keys are filled with None/False; a reported 0 is never replaced.
    Nested blocks are merged key by key so a partial block cannot hide a
    previous value from the caller's view (the driver still sends one whole
    snapshot per update).
    """
    out = empty_snapshot()
    if not isinstance(snapshot, dict):
        return out
    for key in ("state", "print_state", "phase", "speed_factor", "canvas", "reason",
                "firmware_version", "camera_url", "camera_connected",
                "raw_status", "levelling"):
        if key in snapshot:
            out[key] = snapshot[key]
    if out["state"] not in STATES:
        out["state"] = "unknown"
    for block in ("print", "temps", "fans"):
        incoming = snapshot.get(block)
        if isinstance(incoming, dict):
            out[block].update(incoming)
    if isinstance(snapshot.get("attrs"), dict):
        out["attrs"] = dict(snapshot["attrs"])
    out["levelling"] = bool(out.get("levelling"))
    return out


# ── Small canonical helpers shared by drivers ───────────────────────────────

def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def first_num(d: dict, *keys, default=None):
    """First key in ``keys`` that holds a number — the protocol field name
    variants (CC1 SDCP names vs CC2/Prusa/Moonraker names) and the canonical
    progress rule."""
    if not isinstance(d, dict):
        return default
    for k in keys:
        v = d.get(k)
        if is_number(v):
            return v
    return default


def progress_percent(pi: dict) -> int:
    """The percentage on the printer card: the printer's own figure first,
    then layers, then time.  TotalTicks == 100 means CurrentTicks IS the
    percentage; a CC1 offers its own Progress; layers then decide."""
    if pi.get("TotalTicks") == 100:
        return max(0, min(100, round(float(pi.get("CurrentTicks") or 0))))
    own = pi.get("Progress")
    if isinstance(own, (int, float)) and not isinstance(own, bool) and own > 0:
        return max(0, min(100, round(float(own))))
    total_layer = pi.get("TotalLayer") or 0
    if isinstance(total_layer, (int, float)) and not isinstance(total_layer, bool) and total_layer > 0:
        return min(100, round(float(pi.get("CurrentLayer") or 0) / float(total_layer) * 100))
    total_ticks = pi.get("TotalTicks") or 0
    current_ticks = pi.get("CurrentTicks")
    if (isinstance(total_ticks, (int, float)) and not isinstance(total_ticks, bool)
            and total_ticks > 0 and isinstance(current_ticks, (int, float))
            and not isinstance(current_ticks, bool)):
        return min(100, round(current_ticks / total_ticks * 100))
    return 0


def speed_factor(status: dict, pi: dict):
    """SpeedFactor belongs to CC2/Moonraker/PrusaLink; CC1 only has
    PrintSpeedPct inside PrintInfo."""
    sf = first_num(status, "SpeedFactor")
    if sf is None:
        sf = first_num(pi, "PrintSpeedPct")
    return sf


def canonical_canvas(ci) -> dict | None:
    """The raw canvas blob mapped once to canonical keys."""
    if not isinstance(ci, dict):
        return None
    trays = []
    for c in ci.get("canvas_list") or []:
        if not isinstance(c, dict) or c.get("connected") == 0:
            continue
        for t in c.get("tray_list") or []:
            if not isinstance(t, dict) or "tray_id" not in t:
                continue
            trays.append({
                "id":        t.get("tray_id"),
                "canvas_id": c.get("canvas_id"),
                "status":    t.get("status"),
                "material": t.get("filament_type"),
                "name":     t.get("filament_name"),
                "brand":    t.get("brand"),
                "color":    t.get("filament_color"),
                "min_temp": t.get("min_nozzle_temp"),
                "max_temp": t.get("max_nozzle_temp"),
            })
    if not trays:
        return None
    return {
        "active_tray": ci.get("active_tray_id", -1),
        "trays":       trays,
    }


# ── Driver metadata ──────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DriverMetadata:
    """Protocol metadata a registry descriptor carries to the core and UI."""

    capabilities: frozenset[str] = frozenset()
    limits: dict = field(default_factory=dict)
    controls_verified: bool = False
    experimental: bool = False
    estimated_filament: bool = False
    tray_slots: int = 0
    silence_timeout_s: float | None = None
    retry_backoff: bool = True
    access_code_label: str | None = None
    access_code_required: bool = False
    access_code_hint: str | None = None
    model_hints: tuple[str, ...] = ()
    levelling_statuses: frozenset[int] = frozenset()
    upload_unsupported_reason: str = "File upload is not supported for this printer type."
    label: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    firmware_tested: tuple[str, ...] = ()
    firmware_notes: dict[str, str] = field(default_factory=dict)
    error_codes: tuple[dict, ...] = ()


class DriverError(Exception):
    """A user-readable refusal or failure from a driver operation."""


# ── Host callbacks (driver -> core) ──────────────────────────────────────────

@runtime_checkable
class DriverHost(Protocol):
    """The side-effect boundary between a driver and Spooler's core."""

    async def update(self, snapshot: dict, *, check_transition: bool = True) -> None: ...
    def mark_seen(self) -> None: ...
    def connected(self) -> None: ...
    def is_connected(self) -> bool: ...
    def disconnect_reason(self, reason: str) -> None: ...
    def update_metadata(self, **fields: Any) -> None: ...
    async def file_list(self, files: list, error: str | None = None) -> None: ...
    async def file_info(self, data: dict) -> None: ...
    async def message(self, text: str, error: bool = False) -> None: ...
    def capture_raw(self, surface: str, payload: Any, **meta: Any) -> None: ...
    async def broadcast(self) -> None: ...
    def estimate_density(self, filename: str) -> float: ...
    def file_learned(self, filename: str, meta: dict) -> None: ...
    def forensic_record(self, kind: str, name: str, payload: Any) -> None: ...

    # Slicer/file services owned by the core: a driver asks by host callback
    # rather than importing core gcode/uploads modules.
    def cached_file_meta(self, filename: str) -> dict: ...
    def parse_file_meta(self, path: Any, filename: str) -> dict: ...
    def filament_tools(self, meta: dict) -> list[dict]: ...
    def make_upload_temp_path(self, prefix: str = "", suffix: str = "") -> Any: ...

    # storage: get/set/delete (implemented by the core's Storage object)
    storage: Any


# ── Driver protocol ──────────────────────────────────────────────────────────

class PrinterDriver:
    """Base class for a printer driver.  Operations default to unsupported."""

    type: str = ""
    capabilities: frozenset[str] = frozenset()
    limits: dict = {}
    controls_verified: bool = False
    experimental: bool = False
    estimated_filament: bool = False
    tray_slots: int = 0
    silence_timeout_s: float | None = None
    retry_backoff: bool = True
    access_code_label: str | None = None
    access_code_required: bool = False
    access_code_hint: str | None = None
    model_hints: tuple[str, ...] = ()
    levelling_statuses: frozenset[int] = frozenset()
    upload_unsupported_reason: str = "File upload is not supported for this printer type."
    label: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    start_error: str = ""
    firmware_tested: tuple[str, ...] = ()
    firmware_notes: dict[str, str] = {}
    error_codes: tuple[dict, ...] = ()

    @classmethod
    def metadata(cls) -> DriverMetadata:
        return DriverMetadata(
            capabilities=frozenset(cls.capabilities),
            limits=dict(cls.limits),
            controls_verified=bool(cls.controls_verified),
            experimental=bool(cls.experimental),
            estimated_filament=bool(cls.estimated_filament),
            tray_slots=int(cls.tray_slots),
            silence_timeout_s=cls.silence_timeout_s,
            retry_backoff=bool(cls.retry_backoff),
            access_code_label=cls.access_code_label,
            access_code_required=bool(cls.access_code_required),
            access_code_hint=cls.access_code_hint,
            model_hints=tuple(cls.model_hints),
            levelling_statuses=frozenset(cls.levelling_statuses),
            upload_unsupported_reason=cls.upload_unsupported_reason,
            label=cls.label,
            manufacturer=cls.manufacturer,
            model=cls.model,
            firmware_tested=tuple(cls.firmware_tested),
            firmware_notes=dict(cls.firmware_notes),
            error_codes=tuple(dict(item) for item in cls.error_codes),
        )

    def __init__(self, config: dict, host: DriverHost | None = None):
        self.config = dict(config)
        self.host: Any = host
        self.id = str(self.config.get("id", ""))
        self.name = str(self.config.get("name", ""))
        self.ip = str(self.config.get("ip", ""))
        self.mainboard_id = str(self.config.get("mainboard_id", "") or "")
        self.access_code = str(self.config.get("access_code", "") or "")

    # lifecycle
    async def connect(self, host: DriverHost | None = None) -> None:
        raise NotImplementedError

    async def close(self) -> None:
        """Release the transport/background tasks.  Must be idempotent."""

    # semantic operations (core -> driver)
    async def pause(self) -> bool:
        return False

    async def resume(self) -> bool:
        return False

    async def stop(self) -> bool:
        return False

    async def start_file(self, filename: str, opts: dict | None = None) -> bool:
        return False

    def accepted_slot_map(self) -> list[dict] | None:
        """The tool -> Canvas tray mapping the last accepted start actually sent,
        when the protocol uses one; None for protocols without slot maps."""
        return None

    async def request_status(self) -> bool:
        return False

    async def camera_on(self) -> bool:
        return False

    async def request_file_list(self) -> bool:
        return False

    async def fetch_file_info(self, filename: str) -> None:
        return None

    async def fetch_thumbnail(self, filename: str) -> None:
        return None

    async def fetch_thumbnail_data(self, filename: str) -> tuple[bytes, str] | None:
        """Return (image bytes, content type) for a file's thumbnail, or None."""
        return None

    async def learn_file(self, filename: str) -> bool:
        return False

    async def delete_files(self, names: list[str]) -> bool:
        return False

    async def delete_file(self, filename: str) -> bool:
        return False

    async def upload_file(self, local_path, remote_name: str,
                          start_after: bool = False) -> bool:
        raise DriverError(self.upload_unsupported_reason)

    async def set_light(self, on: bool) -> bool:
        return False

    async def after_light_change(self) -> None:
        return None

    async def set_speed(self, percent: int) -> bool:
        return False

    async def set_temperature(self, heater: str, target: float) -> bool:
        return False

    async def set_fan(self, fan: str, percent: int) -> bool:
        return False

    async def move_axis(self, axis: str, distance_mm: float) -> bool:
        return False

    async def home(self, axes: str = "XYZ") -> bool:
        return False

    async def auto_level(self) -> bool:
        return False

    async def pid_calibrate(self, target: int) -> bool:
        return False

    async def shaper_calibrate(self) -> bool:
        return False

    async def heaters_off(self, heaters: list) -> bool:
        results = [await self.set_temperature(h, 0.0) for h in heaters]
        return bool(results) and all(results)

    # Optional core lifecycle hooks for drivers with per-print or raw-state
    # bookkeeping.  The default implementation does nothing.
    def reset_per_print_extrusion(self) -> None:
        """Called when the core starts a fresh print's accounting."""

    def forget_stale_temperatures(self) -> None:
        """Called after a long outage before reconnecting/broadcasting."""


# Short alias for callers that say "driver" rather than "printer driver".
Driver = PrinterDriver
