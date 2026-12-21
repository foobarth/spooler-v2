"""Temporary compatibility adapter for the drivers not yet on the contract.

Slice 1 moves CC1 to the driver contract.  CC2, PrusaLink and Moonraker keep
their existing legacy ``PrinterConnection`` subclasses until slices 3/4, but
they are described and translated through this adapter so the registry, the
canonical snapshot and the semantic operations have one seam.  Slice 5 deletes
this module once every built-in driver pushes snapshots and implements the
operations itself.
"""

from __future__ import annotations

import asyncio

from printers.contract import (
    DriverError, canonical_canvas, first_num, progress_percent, speed_factor,
    state_from_status_code,
)
from printers.protocol import (
    CMD_DELETE_FILES, CMD_LIGHT, CMD_STATUS, decode_printinfo,
)


def legacy_decoded_printinfo(printer) -> dict:
    """Decode SDCP hex keys and normalise the CC1 tick fields for the legacy
    raw-status path (the old base helper, moved here for the compatibility
    adapter)."""
    status = getattr(printer, "status", {}) or {}
    raw_pi = status.get("PrintInfo", {}) if isinstance(status, dict) else {}
    pi = decode_printinfo(raw_pi) if isinstance(raw_pi, dict) else {}
    if getattr(printer, "printer_type", "") == "cc1" and not pi.get("PrintTime"):
        ct = first_num(pi, "CurrentTicks")
        tt = first_num(pi, "TotalTicks")
        if ct is not None and tt is not None:
            pi["PrintTime"] = ct
            pi["RemainTime"] = max(0, tt - ct)
    return pi


def snapshot_from_legacy(printer) -> dict:
    """Translate a legacy driver's ``status``/``attrs`` into a canonical
    snapshot.  Mirrors the old ``to_dict()`` rules exactly so the existing
    CC2/Prusa/Moonraker behaviour and tests stay unchanged."""
    status = getattr(printer, "status", None)
    if not isinstance(status, dict):
        status = {}
    attrs = getattr(printer, "attrs", None)
    if not isinstance(attrs, dict):
        attrs = {}
    pi = legacy_decoded_printinfo(printer)
    raw_status = {**status, "PrintInfo": pi} if "PrintInfo" in status else status
    connected = bool(getattr(printer, "connected", False))
    busy = False
    if hasattr(printer, "_is_busy_between_prints"):
        try:
            busy = bool(printer._is_busy_between_prints())
        except Exception:
            busy = False
    code = pi.get("Status")
    state = state_from_status_code(code, busy)
    fans_raw = status.get("FanSpeed")
    if not isinstance(fans_raw, dict):
        fans_raw = {}

    def fan(name):
        value = first_num(fans_raw, name)
        return value

    hint = None
    if hasattr(printer, "_protocol_reason_hint"):
        try:
            hint = printer._protocol_reason_hint()
        except Exception:
            hint = None

    levelling_statuses = frozenset(getattr(printer, "LEVELLING_STATUSES", frozenset()) or ())
    firmware_version = attrs.get("FirmwareVersion")
    return {
        "state": state,
        "phase": getattr(printer, "phase", "") or None,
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
            "nozzle": first_num(status, "TempOfNozzle", "NozzleTemp"),
            "nozzle_target": first_num(status, "TempTargetNozzle", "NozzleTempTarget"),
            "bed": first_num(status, "TempOfHotbed", "BedTemp"),
            "bed_target": first_num(status, "TempTargetHotbed", "BedTempTarget"),
            "chamber": first_num(status, "TempOfBox", "ChamberTemp"),
            "chamber_target": first_num(status, "TempTargetBox"),
        },
        "fans": {
            "part": fan("part"),
            "aux": fan("aux"),
            "chamber": fan("chamber"),
        },
        "speed_factor": speed_factor(status, pi),
        "canvas": canonical_canvas(status.get("canvas_info")),
        "reason": hint,
        "firmware_version": str(firmware_version) if firmware_version else None,
        "camera_url": getattr(printer, "camera_url", None),
        "camera_connected": getattr(printer, "camera_connected", None),
        "attrs": attrs,
        "raw_status": raw_status,
        "levelling": bool(connected and code in levelling_statuses),
    }


# ── Semantic operation adapters for the legacy protocols ─────────────────────

class CompatibilityAdapter:
    """The clearly named temporary adapter for a legacy protocol."""

    type: str = ""
    CC2_SPEED_MODES = {50: 0, 100: 1, 130: 2, 160: 3}

    def snapshot(self, printer) -> dict:
        return snapshot_from_legacy(printer)

    async def request_status(self, printer) -> bool:
        return await printer.send_cmd(CMD_STATUS, {})

    async def camera_on(self, printer) -> bool:
        from printers.protocol import CMD_CAMERA
        return await printer.send_cmd(CMD_CAMERA, {"Enable": True})

    async def set_speed(self, printer, percent: int) -> bool:
        return await printer.send_cmd(CMD_LIGHT, {"PrintSpeedPct": int(percent)})

    async def delete_files(self, printer, names: list[str]) -> bool:
        return await printer.send_cmd(CMD_DELETE_FILES, {"FileList": names})

    async def delete_file(self, printer, filename: str) -> bool:
        return await self.delete_files(printer, [filename])

    async def after_light_change(self, printer) -> None:
        await asyncio.sleep(0.4)
        await printer.send_cmd(CMD_STATUS, {})


class CC2CompatibilityAdapter(CompatibilityAdapter):
    type = "cc2"

    async def set_speed(self, printer, percent: int) -> bool:
        mode = self.CC2_SPEED_MODES.get(int(percent))
        if mode is None:
            raise DriverError("Speed must be 50, 100, 130 or 160 % on this printer")
        return await printer.send_cmd(1031, {"mode": mode})

    async def delete_files(self, printer, names: list[str]) -> bool:
        return await printer.delete_files(names)

    async def delete_file(self, printer, filename: str) -> bool:
        return await printer.delete_files([filename])

    async def after_light_change(self, printer) -> None:
        await asyncio.sleep(0.5)
        await printer.send_cmd(1002)
        await asyncio.sleep(1.5)
        await printer.send_cmd(1002)


class PrusaCompatibilityAdapter(CompatibilityAdapter):
    type = "prusa"

    async def delete_file(self, printer, filename: str) -> bool:
        return await printer.delete_file_prusa(filename)

    async def delete_files(self, printer, names: list[str]) -> bool:
        results = [await printer.delete_file_prusa(name) for name in names]
        return bool(results) and all(results)


class MoonrakerCompatibilityAdapter(CompatibilityAdapter):
    type = "moonraker"

    async def delete_file(self, printer, filename: str) -> bool:
        return await printer.delete_file_moonraker(filename)

    async def delete_files(self, printer, names: list[str]) -> bool:
        results = [await printer.delete_file_moonraker(name) for name in names]
        return bool(results) and all(results)


_ADAPTERS: dict[str, CompatibilityAdapter] = {
    "cc2": CC2CompatibilityAdapter(),
    "prusa": PrusaCompatibilityAdapter(),
    "moonraker": MoonrakerCompatibilityAdapter(),
}


def adapter_for(printer_type: str) -> CompatibilityAdapter | None:
    """The compatibility adapter for a legacy printer type, or None."""
    return _ADAPTERS.get(printer_type)


def adapters() -> dict[str, CompatibilityAdapter]:
    return dict(_ADAPTERS)
