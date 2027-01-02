"""
Feature flag registry — toggle non-core functionality on/off, enforced on
the server (not just hidden in the UI).

Only features that actually exist in the codebase today are registered here:
camera, spoolman, notifications, notify_webpush. The project's roadmap
sketches a much larger eventual list (print snapshots, maintenance
reminders, failure detection, Home Assistant, a job queue, ...), but none of
that code exists yet — those belong to later tasks, which should register
their own Feature entries here when they're actually built, rather than this
module pre-declaring switches for functionality that isn't there to switch.

Core functionality is never gated here: login, printer connection/discovery,
status display (including pause/error reason), print control (start/pause/
resume/stop), the file browser, and the settings page itself always work
regardless of feature state.
"""

import json
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass

from persistence import DATA_DIR, _atomic_write

log = logging.getLogger(__name__)

FEATURES_FILE = DATA_DIR / "features.json"
_lock = threading.Lock()


@dataclass(frozen=True)
class Feature:
    key: str
    name: str
    description: str
    default: bool
    requires: tuple = ()          # other feature keys that must be on first
    requires_config: tuple = ()   # config keys that must be set (see config.py)
    risky: bool = False           # UI should confirm before turning this on
    # Can act on the printers (heat, move, ...) or hand out access to them: only
    # allowed while login is on, since without it anyone on the network could.
    requires_auth: bool = False


FEATURES: dict = {
    "camera": Feature(
        key="camera", name="Camera", default=True,
        description="Live camera feed on each printer card.",
    ),
    "backup": Feature(
        key="backup", name="Backup & restore", default=True,
        description="Manual and automatic backups, with restore.",
    ),
    "spoolman": Feature(
        key="spoolman", name="Spoolman integration", default=True,
        description="Filament spool inventory and automatic deduction.",
    ),
    "canvas_autolink": Feature(
        key="canvas_autolink", name="Canvas auto-link", default=False,
        description="Link Canvas slots to matching Spoolman spools (CC2).",
        requires=("spoolman",),
    ),
    "file_upload": Feature(
        key="file_upload", name="File upload", default=True,
        description="Upload G-code from the browser to a printer.",
    ),
    "job_queue": Feature(
        key="job_queue", name="Print queue", default=False, requires=("file_upload",),
        requires_auth=True,
        description="Queue files for a free printer; you confirm the plate is clear.",
    ),
    "print_requests": Feature(
        key="print_requests", name="Print requests", default=False, requires_auth=True,
        description="Let people ask for prints with a link or a model file.",
    ),
    "report_problem": Feature(
        key="report_problem", name="Report problem", default=True,
        description="Build a redacted diagnostics report and prefill a GitHub issue.",
    ),
    "statistics": Feature(
        key="statistics", name="Statistics", default=True,
        description="Print statistics, history, pictures and CSV export.",
    ),
    "advanced_control": Feature(
        key="advanced_control", name="Advanced control", default=False,
        risky=True, requires_auth=True,
        description="Control temperatures, fans and axes from each printer card; changes happen immediately.",
    ),
    "webhook_buttons": Feature(
        key="webhook_buttons", name="Webhook buttons", default=True,
        requires_auth=True,
        description="Send an HTTP request from a button on the printer card or menu.",
    ),
    "print_snapshot": Feature(
        key="print_snapshot", name="Print pictures", default=True,
        description="Save a camera picture with each finished print.",
        requires=("camera",),
    ),
    "service_log": Feature(
        key="service_log", name="Service logbook", default=True,
        description="Keep a service logbook per printer with print-hour reminders.",
    ),
    "spaghetti_detection": Feature(
        key="spaghetti_detection", name="Spaghetti detection", default=False,
        description="Watch prints with your own Obico detector and alert on failures.",
        requires=("camera",),
    ),
    "dataset_collection": Feature(
        key="dataset_collection", name="Picture collection", default=False,
        description="Save print pictures to a folder for a failure-detection dataset; nothing is shared automatically.",
        requires=("camera",),
    ),
    "update_check": Feature(
        key="update_check", name="New version notice", default=False,
        description="Show a footer notice when a newer Spooler release exists.",
    ),
    "slicer_upload": Feature(
        key="slicer_upload", name="Upload from slicer", default=False, requires=("job_queue",),
        requires_auth=True, risky=True,
        description="Send files from a slicer straight into the print queue.",
    ),
    "external_api": Feature(
        key="external_api", name="External API", default=False,
        description="Let other programs read history, change references and read pictures with an API key.",
        risky=True,
    ),
    "notifications": Feature(
        key="notifications", name="Notifications", default=True,
        description="Master switch for all print notifications.",
    ),
    "notify_webpush": Feature(
        key="notify_webpush", name="Web push notifications", default=True,
        description="Browser push notifications.",
        requires=("notifications",),
    ),
    "notify_mqtt": Feature(
        key="notify_mqtt", name="MQTT notifications", default=True,
        description="Publish notifications as JSON to your MQTT broker.",
        requires=("notifications", "mqtt_integration"), requires_config=("mqtt.url",),
    ),
    "mqtt_integration": Feature(
        key="mqtt_integration", name="MQTT integration", default=True,
        description="Publish printer status, camera and notifications to your MQTT broker.",
        requires_config=("mqtt.url",),
    ),
}

# A force-disabled feature can never be turned on, by anyone, until the
# environment variable itself changes (which needs a restart) -- this is an
# operator-level override, not a user setting.
_FORCE_DISABLED = {
    k.strip() for k in os.getenv("SPOOLER_FORCE_DISABLE", "").split(",") if k.strip()
}

_on_change_callbacks: dict = {}  # key -> list[callable(bool)]


class FeatureError(Exception):
    pass


def _load_overrides() -> dict:
    try:
        return json.loads(FEATURES_FILE.read_text())
    except Exception:
        return {}


def is_force_disabled(key: str) -> bool:
    return key in _FORCE_DISABLED


AUTH_LOCK_REASON = ("Requires login. This can't be used while login is switched off "
                    "(AUTH_ENABLED=false), because anyone on the network could use it.")


def _auth_on() -> bool:
    import auth     # read at call time: AUTH_ENABLED is the live setting, not a snapshot
    return bool(auth.AUTH_ENABLED)


def auth_locked(key: str) -> bool:
    """True when `key` needs login but login is off."""
    return key in FEATURES and FEATURES[key].requires_auth and not _auth_on()


def _requires_satisfied(key: str, overrides: dict) -> bool:
    feat = FEATURES[key]
    return all(_effective_enabled(r, overrides) for r in feat.requires)


def _effective_enabled(key: str, overrides: dict) -> bool:
    if key not in FEATURES:
        return False
    if is_force_disabled(key) or auth_locked(key):
        return False
    stored = overrides.get(key)
    enabled = stored if stored is not None else FEATURES[key].default
    if enabled and not _requires_satisfied(key, overrides):
        return False
    return enabled


def is_enabled(key: str) -> bool:
    if key not in FEATURES:
        raise FeatureError(f"Unknown feature: {key!r}")
    return _effective_enabled(key, _load_overrides())


def _dependents_of(key: str) -> list:
    return [k for k, f in FEATURES.items() if key in f.requires]


def set_enabled(key: str, value: bool) -> list:
    """Turn a feature on or off. Returns the list of other feature keys that
    were cascaded off as a side effect (empty if none). Raises FeatureError
    if the key is unknown, force-disabled, or being turned on while a
    required feature is off.
    """
    if key not in FEATURES:
        raise FeatureError(f"Unknown feature: {key!r}")
    if is_force_disabled(key):
        raise FeatureError(f"{key!r} is locked off by SPOOLER_FORCE_DISABLE.")
    if value and auth_locked(key):
        raise FeatureError(f"{FEATURES[key].name}: {AUTH_LOCK_REASON}")

    with _lock:
        overrides = _load_overrides()

        if value and not _requires_satisfied(key, overrides):
            missing = [r for r in FEATURES[key].requires if not _effective_enabled(r, overrides)]
            raise FeatureError(f"Cannot enable {key!r}: requires {missing} to be enabled first.")

        cascaded = []
        overrides[key] = value
        if not value:
            # Turning a feature off must also turn off anything that depends
            # on it, recursively, so the UI never shows an "enabled" switch
            # for a feature whose prerequisite just vanished.
            queue = [key]
            while queue:
                current = queue.pop()
                for dependent in _dependents_of(current):
                    if overrides.get(dependent, FEATURES[dependent].default):
                        overrides[dependent] = False
                        cascaded.append(dependent)
                        queue.append(dependent)

        _atomic_write(FEATURES_FILE, json.dumps(overrides, indent=2))

    for changed_key in [key, *cascaded]:
        for cb in _on_change_callbacks.get(changed_key, []):
            try:
                cb(is_enabled(changed_key))
            except Exception as e:
                log.warning(f"[Features] on_change callback for {changed_key!r} failed: {e}")

    return cascaded


def on_change(key: str, callback) -> Callable[[], None]:
    """Register a callback(enabled: bool) invoked whenever `key`'s effective
    state changes via set_enabled() (including cascaded changes). Lets a
    background job start/stop immediately instead of needing a restart --
    nothing currently registered here has such a job, but the registry pattern
    is ready for the first feature that does (e.g. a future MQTT connection).
    Returns a remover, so the registrant (e.g. channels.wire) can take its
    listener back when re-wired."""
    _on_change_callbacks.setdefault(key, []).append(callback)

    def remove() -> None:
        callbacks = _on_change_callbacks.get(key, [])
        if callback in callbacks:
            callbacks.remove(callback)

    return remove


def describe_all() -> list:
    """Everything the /api/features endpoint and the settings UI need."""
    import config  # local: config.py must stay importable without this module
    overrides = _load_overrides()
    out = []
    for key, feat in FEATURES.items():
        out.append({
            "key": key,
            "name": feat.name,
            "description": feat.description,
            "enabled": _effective_enabled(key, overrides),
            "locked": is_force_disabled(key) or auth_locked(key),
            "lock_reason": (AUTH_LOCK_REASON if auth_locked(key)
                            else "Locked off by server configuration" if is_force_disabled(key) else None),
            "missing": any(not config.get(k) for k in feat.requires_config),
            "risky": feat.risky,
            "requires": list(feat.requires),
        })
    return out
