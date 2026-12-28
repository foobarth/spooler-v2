"""Printer sessions owned by the core, started from saved config or a driver.

Plugin drivers become available after plugin loading; this module starts the
configured printers whose driver is registered and stops the sessions of a
driver whose plugin is stopped, suspended, disabled or removed.  The printer
configs stay in ``printers.json`` and the printers stay visible (offline) so a
resume or reinstall reconnects them without the user adding them again.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import persistence
import state
from printers import make_printer
from printers import registry

log = logging.getLogger(__name__)


def _valid_entry(entry: Any) -> bool:
    return (isinstance(entry, dict) and bool(entry.get("id"))
            and isinstance(entry.get("ip"), str) and bool(entry.get("ip"))
            and bool(entry.get("name")))


def make_configured_printer(entry: dict):
    """Build one configured connection from a saved/printer config entry."""
    printer_type = entry.get("printer_type")
    if not isinstance(printer_type, str) or not printer_type:
        raise ValueError("printer entry has no printer_type")
    pc = make_printer(printer_type, entry["id"], entry["ip"], entry["name"],
                      access_code=entry.get("access_code", ""))
    pc.auto_light = bool(entry.get("auto_light", False))
    return pc


async def load_saved_printers(entries: list[dict] | None = None) -> list[str]:
    """Create and start saved printers whose driver is registered.

    Unknown configured types are skipped with a warning; they are picked up
    when a matching plugin driver registers.  Already-present printer ids are
    left alone (a plugin driver activated during plugin loading may have
    started them already)."""
    loaded_entries = (await asyncio.to_thread(persistence.load_printers)
                      if entries is None else entries) or []
    started: list[str] = []
    for entry in loaded_entries:
        if not isinstance(entry, dict):
            log.warning("[Config] Skipping invalid saved printer entry")
            continue
        ptype = entry.get("printer_type") or ""
        pid = entry.get("id")
        if not _valid_entry(entry):
            name = entry.get("name") or pid or "?"
            log.warning("[Config] Skipping invalid saved printer entry %r", name)
            continue
        if not registry.has(ptype):
            log.warning(f"[Config] Skipping unknown printer type '{ptype}' for {entry.get('name')}")
            continue
        if pid in state.printers:
            continue
        try:
            pc = make_configured_printer(entry)
        except Exception as e:
            log.warning("[Config] Could not create printer %r (%s): %s: %s",
                        entry.get("name") or pid, ptype, type(e).__name__, e)
            continue
        state.printers[pc.id] = pc
        pc._task = asyncio.create_task(pc.start())
        started.append(pc.id)
    return started


def _config_from_live(printer) -> dict:
    return {
        "id": printer.id,
        "ip": getattr(printer, "ip", ""),
        "name": getattr(printer, "name", printer.id),
        "printer_type": getattr(printer, "printer_type", ""),
        "access_code": getattr(printer, "access_code", ""),
        "auto_light": bool(getattr(printer, "auto_light", False)),
    }


async def start_driver_printers(driver_type: str) -> list[str]:
    """Start every configured printer of `driver_type` (plugin activation)."""
    if not registry.has(driver_type):
        return []
    entries: dict[str, dict] = {}
    for entry in await asyncio.to_thread(persistence.load_printers):
        if isinstance(entry, dict) and entry.get("printer_type") == driver_type \
                and entry.get("id"):
            entries[entry["id"]] = dict(entry)
    for printer in list(state.printers.values()):
        if getattr(printer, "printer_type", None) == driver_type:
            entries[printer.id] = _config_from_live(printer)
    started: list[str] = []
    for pid, entry in entries.items():
        if not _valid_entry(entry):
            continue
        existing = state.printers.get(pid)
        task = getattr(existing, "_task", None) if existing is not None else None
        if task is not None and not task.done():
            continue
        try:
            pc = make_configured_printer(entry)
        except Exception as e:
            log.warning("[Config] Could not create printer %r (%s): %s: %s",
                        entry.get("name") or pid, driver_type, type(e).__name__, e)
            continue
        state.printers[pid] = pc
        pc._task = asyncio.create_task(pc.start())
        try:
            await pc._broadcast_state()
        except Exception as e:
            log.warning("[Config] Could not broadcast printer %s after activation: %s", pid, e)
        started.append(pid)
    return started


async def stop_driver_printers(driver_type: str) -> list[str]:
    """Stop sessions for `driver_type` while keeping their configs and cards."""
    stopped: list[str] = []
    for printer in list(state.printers.values()):
        if getattr(printer, "printer_type", None) != driver_type:
            continue
        try:
            if hasattr(printer, "aclose"):
                await printer.aclose()
            else:
                printer.stop()
        except Exception:
            log.exception("[Config] Could not stop printer %s", printer.id)
        printer._task = None
        printer.connected = False
        if hasattr(printer, "_mark_offline") and getattr(printer, "offline_reason", None) is None:
            printer._mark_offline("error")
        if hasattr(printer, "_broadcast_state"):
            try:
                await printer._broadcast_state()
            except Exception as e:
                log.warning("[Config] Could not broadcast stopped printer %s: %s", printer.id, e)
        stopped.append(printer.id)
    return stopped


async def startup() -> list[str]:
    """The server's ordered printer startup: wire the event bus, load plugins
    (which register driver types), then construct and start saved printers."""
    from httpd import common as http_common
    from notify import channels
    from plugins import host as plugin_host
    state.remember_loop()
    http_common.set_ws_loop(asyncio.get_running_loop())
    channels.wire()
    try:
        await plugin_host.host.load_all()
    except Exception:
        log.exception("[Plugins] loading failed; continuing without plugins")
    return await load_saved_printers()
