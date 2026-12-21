"""Read-only storage inventory for Spooler's data folder and visible printers.

Nothing in this module creates, changes or deletes files. It scans the
Spooler-managed folders under ``DATA_DIR`` (plus the configured dataset folder),
reads the filesystem usage of the filesystem holding ``DATA_DIR``, and reports
whatever storage statistics a visible printer declares support for.

The report never contains absolute filesystem paths, file names, IP addresses,
access codes or serials: only stable class labels, counts, sizes and times.

Low free space is defined as free bytes below ``max(LOW_FREE_MIN_BYTES,
LOW_FREE_RATIO * total_bytes)`` -- currently 1 GiB or 5 % of the filesystem,
whichever is larger.
"""

from __future__ import annotations

import logging
import math
import os
import shutil
import time
from pathlib import Path
from typing import Any

import dataset
import persistence
import state

log = logging.getLogger(__name__)

#: Free space warning threshold: at least this many bytes, or this share of
#: the filesystem, whichever is larger.
LOW_FREE_MIN_BYTES = 1024 ** 3
LOW_FREE_RATIO = 0.05

#: Capability a driver declares when it can report printer storage statistics.
STORAGE_CAPABILITY = "storage_stats"

# (class id, label, folder name under DATA_DIR). The dataset class is added
# separately because its folder is configured outside DATA_DIR.
_DATA_CLASSES: tuple[tuple[str, str, str], ...] = (
    ("queue", "Queue files and previews", "queue"),
    ("uploads", "Temporary uploads", "uploads"),
    ("snapshots", "Print pictures", "snapshots"),
    ("requests", "Print request files", "requests"),
    ("forensics", "Forensics captures", "forensics"),
    ("raw_dumps", "Raw debug dumps", "raw"),
    ("plugin_data", "Plugin data", "plugin-data"),
    ("plugins", "Installed plugins", "plugins"),
    ("backups", "Backups", "backups"),
)


def _empty_stats() -> dict[str, Any]:
    return {
        "count": 0,
        "bytes": 0,
        "oldest_mtime": None,
        "newest_mtime": None,
        "unreadable": 0,
    }


def scan_tree(root: Path | None, *, source: str = "storage") -> dict[str, Any]:
    """Measure the regular files under ``root`` without following symlinks.

    Missing folders are zero; symlinks and special files are skipped; entries
    that vanish mid-scan are ignored; unreadable folders or entries are counted
    and logged without the path. Returns count, total bytes, oldest/newest
    mtime (epoch seconds, None when empty) and an ``unreadable`` count.
    """
    stats = _empty_stats()
    if root is None:
        return stats
    try:
        if root.is_symlink() or not root.is_dir():
            return stats
    except OSError as e:
        stats["unreadable"] += 1
        log.warning("[Storage] Could not inspect %s: %s", source, type(e).__name__)
        return stats

    pending = [root]
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as it:
                entries = list(it)
        except FileNotFoundError:
            continue
        except OSError as e:
            stats["unreadable"] += 1
            log.warning("[Storage] Could not read %s: %s", source, type(e).__name__)
            continue
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                st = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError as e:
                stats["unreadable"] += 1
                log.warning("[Storage] Skipped an entry in %s: %s", source, type(e).__name__)
                continue
            size = max(0, int(st.st_size))
            mtime = float(st.st_mtime)
            stats["count"] += 1
            stats["bytes"] += size
            if stats["oldest_mtime"] is None or mtime < stats["oldest_mtime"]:
                stats["oldest_mtime"] = mtime
            if stats["newest_mtime"] is None or mtime > stats["newest_mtime"]:
                stats["newest_mtime"] = mtime
    return stats


def low_free_threshold(total_bytes: int) -> float:
    """The free-space warning threshold for a filesystem of ``total_bytes``."""
    return max(float(LOW_FREE_MIN_BYTES), total_bytes * LOW_FREE_RATIO)


def is_low_free(total_bytes: int, free_bytes: int) -> bool:
    """Whether ``free_bytes`` is below the documented low-free threshold."""
    return free_bytes < low_free_threshold(total_bytes)


def _disk_stats(path: Path) -> dict[str, int | None]:
    target = path
    try:
        while not target.exists() and target.parent != target:
            target = target.parent
        usage = shutil.disk_usage(target)
    except OSError as e:
        log.warning("[Storage] Could not read disk usage: %s", type(e).__name__)
        return {"total_bytes": None, "used_bytes": None, "free_bytes": None}
    return {
        "total_bytes": int(usage.total),
        "used_bytes": int(usage.used),
        "free_bytes": int(usage.free),
    }


def _whole_number(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0 or not number.is_integer():
        return None
    return int(number)


def _printer_data(printer: Any) -> dict[str, Any]:
    try:
        raw = printer.to_dict()
        return raw if isinstance(raw, dict) else {}
    except Exception as e:                 # a broken driver must not break the inventory
        log.warning("[Storage] Could not read printer state: %s", type(e).__name__)
        return {}


def _printer_storage(printer: Any, data: dict[str, Any]) -> dict[str, Any]:
    """Storage values a driver reports, or nulls when it declares no support.

    A value is only read when the printer's capabilities include
    ``storage_stats``. Values are taken from the canonical printer dict's
    top-level ``storage_*`` keys or a nested ``storage`` object; absent or
    invalid values stay null (never guessed, never 0).
    """
    caps = getattr(printer, "capabilities", None)
    if caps is None:
        caps = data.get("capabilities") or ()
    supported = STORAGE_CAPABILITY in caps
    raw_nested = data.get("storage")
    nested: dict[str, Any] = raw_nested if isinstance(raw_nested, dict) else {}

    def pick(field: str, canonical: str) -> int | None:
        if field in nested:
            return _whole_number(nested.get(field))
        return _whole_number(data.get(canonical))

    return {
        "supported": supported,
        "total_bytes": pick("total_bytes", "storage_total_bytes") if supported else None,
        "used_bytes": pick("used_bytes", "storage_used_bytes") if supported else None,
        "free_bytes": pick("free_bytes", "storage_free_bytes") if supported else None,
        "file_count": pick("file_count", "storage_file_count") if supported else None,
    }


def _printers(visible_printer_ids: set[str] | None) -> list[dict[str, Any]]:
    out = []
    for printer in list(state.printers.values()):
        if visible_printer_ids is not None and printer.id not in visible_printer_ids:
            continue
        data = _printer_data(printer)
        printer_type = getattr(printer, "printer_type", None) or data.get("printer_type") or data.get("type") or ""
        out.append({
            "id": printer.id,
            "name": printer.name,
            "type": str(printer_type),
            "storage": _printer_storage(printer, data),
        })
    out.sort(key=lambda p: (str(p["name"]).lower(), str(p["id"])))
    return out


def format_bytes(value: int | None) -> str:
    """Human-readable size for diagnostics text (bytes, KiB, MiB, ...)."""
    if value is None:
        return "unknown"
    amount = float(max(0, value))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if amount < 1024 or unit == "TiB":
            if unit == "B":
                return f"{int(amount)} B"
            return f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{int(amount)} B"


def build_report(visible_printer_ids: set[str] | None = None, *,
                 now: float | None = None) -> dict[str, Any]:
    """The read-only storage report (see the module docstring).

    ``visible_printer_ids`` limits the printer list to the printers the caller
    may see; None includes every configured printer (direct callers/tests).
    """
    data_dir = persistence.DATA_DIR
    classes: list[dict[str, Any]] = []
    for class_id, label, dirname in _DATA_CLASSES:
        stats = scan_tree(data_dir / dirname, source=class_id)
        classes.append({"id": class_id, "label": label, **stats})
        if class_id == "requests":
            stats = scan_tree(dataset.dataset_dir(), source="dataset")
            classes.append({"id": "dataset", "label": "Dataset pictures", **stats})
        elif class_id == "raw_dumps":
            # Logging goes to stdout (logs.py); there is no log file to scan.
            classes.append({
                "id": "logs", "label": "Logs (stdout only)", **_empty_stats(),
            })

    disk = _disk_stats(data_dir)
    total = disk["total_bytes"]
    free = disk["free_bytes"]
    low_free = False if total is None or free is None else is_low_free(total, free)
    return {
        "generated_at": time.time() if now is None else now,
        "disk": disk,
        "classes": classes,
        "printers": _printers(visible_printer_ids),
        "low_free": low_free,
    }
