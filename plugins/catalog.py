"""Plugin catalog state: which plugins are bundled or user-installed and which
were explicitly enabled or disabled.

Only manifest metadata lives here. Nothing in this module imports or executes
plugin code. Explicit enablement overrides are stored atomically under
``DATA_DIR/plugin-state.json`` (resolved per call so a restored backup or a
test fixture can retarget the data folder). Defaults are not written: bundled
plugins are disabled until explicitly enabled, while user-installed plugins
keep the explicit-install behavior (enabled unless the user disabled them).
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

import persistence

from . import manifest as manifest_mod

log = logging.getLogger(__name__)

STATE_FILE_NAME = "plugin-state.json"
STATE_VERSION = 1
#: Optional path override (tests point this into their isolated data folder).
STATE_PATH: Path | None = None
_lock = threading.Lock()


def state_file() -> Path:
    """Where explicit overrides live, resolved per call."""
    if STATE_PATH is not None:
        return STATE_PATH
    return persistence.DATA_DIR / STATE_FILE_NAME


def _read_locked() -> dict[str, bool]:
    path = state_file()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as e:
        log.warning("[Plugins] cannot read %s: %s", path.name, e)
        return {}
    try:
        data = json.loads(raw)
    except ValueError as e:
        log.warning("[Plugins] ignoring malformed %s: %s", path.name, e)
        return {}
    if not isinstance(data, dict):
        log.warning("[Plugins] ignoring malformed %s: expected an object", path.name)
        return {}
    raw_overrides = data.get("overrides")
    if raw_overrides is None and all(isinstance(v, bool) for v in data.values()):
        # A flat id -> bool map (older/hand-written state) is accepted too.
        raw_overrides = data
    if not isinstance(raw_overrides, dict):
        log.warning("[Plugins] ignoring malformed %s: overrides must be an object",
                    path.name)
        return {}
    out: dict[str, bool] = {}
    for plugin_id, enabled in raw_overrides.items():
        # Keep only validated entries. Unknown plugin ids are valid (the plugin
        # may return in a later version or image) and are preserved on write.
        if (isinstance(plugin_id, str) and manifest_mod.ID_RE.fullmatch(plugin_id)
                and isinstance(enabled, bool)):
            out[plugin_id] = enabled
    return out


def _write_locked(overrides: dict[str, bool]) -> None:
    path = state_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"version": STATE_VERSION, "overrides": dict(sorted(overrides.items()))},
            indent=2, sort_keys=True)
        persistence._atomic_write(path, payload + "\n", mode=0o600)
    except OSError as e:
        raise OSError(f"could not save plugin state to {path}: {e}") from e


def load_overrides() -> dict[str, bool]:
    """Validated explicit overrides; malformed values are ignored, not fatal."""
    with _lock:
        return _read_locked()


def set_override(plugin_id: str, enabled: bool) -> dict[str, bool]:
    """Persist one explicit override atomically, preserving all other entries.

    Unknown plugin ids stay in the file so removing a plugin from the image or
    renaming a version never drops another plugin's enablement choice.
    """
    if not isinstance(plugin_id, str) or not manifest_mod.ID_RE.fullmatch(plugin_id):
        raise ValueError(f"invalid plugin id {plugin_id!r}")
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be true or false")
    with _lock:
        overrides = _read_locked()
        overrides[plugin_id] = enabled
        _write_locked(overrides)
        return overrides
