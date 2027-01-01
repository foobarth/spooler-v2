"""power/ — switch the plug off after a print, once the nozzle has cooled.

A channel (wired in notify/channels.py): it subscribes to the bus and keeps one small
state machine per auto-off power button. The printer core knows nothing about
it; the only coupling is the events it reads and the vendor adapter it calls.

Why the nozzle and not the bed: switching off stops the hotend fan, and a hot
nozzle risks heat creep and a clog. The bed cools safely on its own.

Timing is read through `_now()` (monotonic seconds) so tests can move the
clock without sleeping.
"""

import asyncio
import json
import logging
import time

import buttons
import features
import quiet_hours
import state
from notify.push import load_notif_settings
from persistence import DATA_DIR, _atomic_write

from . import vendors

log = logging.getLogger(__name__)

SETTLE_S = 30.0          # idle + cool must hold this long before the delay starts
RETRY_S = 60.0           # between attempts
MAX_ATTEMPTS = 3
DEFAULT_DELAY_MIN = 5
DEFAULT_THRESHOLD = 50.0

# One machine per (printer_id, button_id).
# {"state", "cool_since", "fire_at", "attempts", "last_error", "delay_min"}
_machines: dict[tuple[str, str], dict] = {}

SKIPS_FILE = DATA_DIR / "power_skips.json"
# (printer_id, button_id) pairs whose next print-end auto-off is skipped. Kept
# on disk so a Spooler restart during the print does not forget the choice.
_skips: set[tuple[str, str]] | None = None

ARMED = "armed"                  # a print ended; waiting for the nozzle
COOLING = "cooling"              # cool and idle; waiting out the delay
SWITCHING = "switching_off"      # the turn_off request is in flight


def _now() -> float:
    """Monotonic clock, replaceable in tests."""
    return time.monotonic()


def _wall_now() -> float:
    """Wall-clock epoch seconds, replaceable in tests (quiet hours)."""
    return time.time()


def threshold() -> float:
    try:
        value = load_notif_settings().get("nozzle_cooled", {}).get("threshold", DEFAULT_THRESHOLD)
        return float(value)
    except (TypeError, ValueError):
        return DEFAULT_THRESHOLD




def _eligible(button: dict) -> bool:
    """Auto-off needs a power button on a built-in vendor: only those have a
    deterministic turn_off and a readable target."""
    return (button.get("kind") == "power"
            and bool(button.get("auto_off"))
            and (button.get("vendor") or "custom") != "custom")


def state_for(button_id: str) -> str | None:
    """The pending state a client shows on the power button, or None."""
    for (_pid, bid), machine in _machines.items():
        if bid == button_id:
            return machine["state"]
    return None


def pending() -> dict:
    """A snapshot for tests and diagnostics: {(printer_id, button_id): machine}."""
    return {key: dict(machine) for key, machine in _machines.items()}


def reset() -> None:
    """Forget every machine and reload skip state from disk (tests, re-wire)."""
    global _skips
    _machines.clear()
    _skips = None


def _skips_loaded() -> set[tuple[str, str]]:
    global _skips
    if _skips is None:
        try:
            raw = json.loads(SKIPS_FILE.read_text())
            if not isinstance(raw, list):
                raise ValueError("expected a list")
            _skips = {(str(x["printer_id"]), str(x["button_id"])) for x in raw
                      if isinstance(x, dict) and x.get("printer_id") and x.get("button_id")}
        except FileNotFoundError:
            _skips = set()
        except (OSError, ValueError, TypeError, KeyError) as e:
            log.warning("[Power] Could not read saved auto-off skips from %s (%s); starting fresh",
                        SKIPS_FILE.name, type(e).__name__)
            _skips = set()
    return _skips


def _save_skips() -> None:
    skips = _skips_loaded()
    if not skips:
        SKIPS_FILE.unlink(missing_ok=True)
        return
    SKIPS_FILE.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(SKIPS_FILE, json.dumps([
        {"printer_id": pid, "button_id": bid} for pid, bid in sorted(skips)
    ], indent=2))


def skip_for_print(printer_id: str, button_id: str) -> bool:
    """Skip the next print-end auto-off for this button on this printer."""
    _skips_loaded().add((printer_id, button_id))
    _save_skips()
    return True


def undo_skip(printer_id: str, button_id: str) -> None:
    """Take back skip_for_print: auto-off runs after this print as usual."""
    _skips_loaded().discard((printer_id, button_id))
    _save_skips()


def has_skip(printer_id: str, button_id: str) -> bool:
    return (printer_id, button_id) in _skips_loaded()


def saved_skips() -> frozenset[tuple[str, str]]:
    """Every (printer id, button id) whose auto-off is skipped. The first call after a
    start reads the file, so the event loop asks for this in a thread."""
    return frozenset(_skips_loaded())


def _take_skips(printer_id: str) -> set[str]:
    """Consume and return the skipped button ids for one printer at print end."""
    skips = _skips_loaded()
    taken = {bid for pid, bid in skips if pid == printer_id}
    if taken:
        skips.difference_update({(pid, bid) for pid, bid in skips if pid == printer_id})
        _save_skips()
    return taken


def _clear_skips_for_button(button_id: str) -> bool:
    """Forget the button's skips; True when there were any."""
    skips = _skips_loaded()
    remove = {(pid, bid) for pid, bid in skips if bid == button_id}
    if remove:
        skips.difference_update(remove)
        _save_skips()
    return bool(remove)


def wire() -> None:
    """Subscribe to the bus. Called from channels.wire(), never at import."""
    state.subscribe("print_complete", _on_print_end)
    state.subscribe("print_cancelled", _on_print_end)
    state.subscribe("print_error", _on_print_end)
    state.subscribe("status_update", _on_status)
    state.subscribe("button_pressed", _on_button_pressed)
    state.subscribe("buttons_changed", _on_buttons_changed)
    state.subscribe("startup_complete", _on_startup)


async def _on_startup(_payload: dict) -> None:
    """The server is up: read the switches once (see refresh_states)."""
    await refresh_states()


async def refresh_states() -> None:
    """Read every built-in vendor button's switch once.

    The switch is the source of truth, so nothing is persisted: a restart (or a
    plug flipped while Spooler was down) would otherwise leave the card saying
    "state unknown" until the button is pressed. Runs on the startup_complete
    event (and can be called after a reconnect); a Custom button has no
    readable state and is skipped.
    """
    loop = asyncio.get_running_loop()
    for button in buttons.list_buttons():
        vendor = str(button.get("vendor") or "custom")
        if button.get("kind") != "power" or vendor == "custom":
            continue
        creds = buttons.credentials_for(button)
        try:
            current = await loop.run_in_executor(
                None, vendors.read_state, vendor, button.get("base_url"),
                str(button.get("target") or ""), creds)
        except vendors.VendorError as e:
            log.debug("[Power] %s: could not read the switch state (%s)",
                      button.get("label"), e)
            continue
        except Exception as e:
            log.debug("[Power] %s: could not read the switch state (%s: %s)",
                      button.get("label"), type(e).__name__, e)
            continue
        if not current:
            continue
        buttons.set_state(button["id"], current)
        log.info("[Power] %s: switch is %s", button.get("label"), current)
        await state.broadcast_to_browsers({
            "type": "button_state", "button_id": button["id"], "state": current,
        })


async def _on_print_end(payload: dict) -> None:
    """Arm on a print that the printer ended by itself. A cancel Spooler sent
    is a deliberate user action, not a finished print to power down after."""
    printer_id = payload.get("printer_id") or ""
    # A print that ended any way consumes its skip, including a cancel Spooler
    # sent, so the next print does not inherit it.
    skipped = _take_skips(printer_id)
    for button_id in skipped:
        await broadcast_skipped(button_id, False)
    if payload.get("event") == "print_cancelled" and payload.get("data", {}).get("initiated_by") == "spooler":
        return
    if not features.is_enabled("webhook_buttons"):
        return
    for button in buttons.list_buttons():
        if button.get("placement") != printer_id or not _eligible(button):
            continue
        if button["id"] in skipped:
            log.info("[Power] %s: auto-off skipped for this print", button.get("label"))
            continue
        key = (printer_id, button["id"])
        machine = _machines.get(key)
        if machine is not None and machine["state"] is not None:
            continue                      # already waiting; a second event changes nothing
        if (button.get("auto_off_mode") or "always") == "quiet_hours":
            window = quiet_hours.load_window()
            if not quiet_hours.auto_off_arm_allowed(window, _wall_now()):
                log.info("[Power] %s: quiet-hours mode, not arming (quiet hours disabled or closed)",
                         button.get("label"))
                continue
        _machines[key] = {
            "state": ARMED,
            "cool_since": None,
            "fire_at": None,
            "attempts": 0,
            "last_error": None,
            "delay_min": button.get("auto_off_delay_min") or DEFAULT_DELAY_MIN,
        }
        log.info("[Power] %s: auto-off armed after %s", button.get("label"), payload.get("event"))
        await _broadcast(button["id"], ARMED)


async def _on_status(payload: dict) -> None:
    """Advance every machine that belongs to this printer."""
    printer_id = payload.get("printer_id") or ""
    facts = payload.get("printer") or {}
    for key in [k for k in _machines if k[0] == printer_id]:
        machine = _machines.get(key)
        if machine is None:
            continue
        button = buttons.get_button(key[1])
        if button is None or not _eligible(button):
            await _disarm(key, "the button changed")
            continue
        if not facts.get("connected"):
            await _disarm(key, "the printer disconnected")
            continue
        display_state = facts.get("state")
        if display_state in ("printing", "paused"):
            # A new print started: the user wants the printer on.
            await _disarm(key, "a new print started")
            continue
        if display_state != "idle":
            # "busy"/"preparing" right after a print ends is the printer
            # retracting and cooling, not a new job. Wait it out instead of
            # disarming on a transient — the safety is that nothing fires
            # until the printer is genuinely idle.
            continue
        if (machine["state"] in (ARMED, COOLING)
                and (button.get("auto_off_mode") or "always") == "quiet_hours"):
            window = quiet_hours.load_window()
            wall = _wall_now()
            remaining = 0.0
            if machine.get("fire_at") is not None:
                remaining = max(0.0, machine["fire_at"] - _now())
            problem = quiet_hours.auto_off_problem(window, wall, wall + remaining)
            if problem:
                await _disarm(key, problem)
                continue
        raw_nozzle = facts.get("nozzle_temp")
        if isinstance(raw_nozzle, bool) or not isinstance(raw_nozzle, (int, float)):
            # No reading yet: it is not a cool nozzle. Stay armed, do not
            # start the settle timer and never fire on an unknown temperature.
            machine["cool_since"] = None
            if machine["state"] == COOLING:
                machine["state"] = ARMED
                machine["fire_at"] = None
                log.info("[Power] %s: nozzle temperature unknown, auto-off re-armed", button.get("label"))
                await _broadcast(button["id"], ARMED)
            continue
        nozzle = float(raw_nozzle)
        limit = threshold()
        if machine["state"] == ARMED:
            if nozzle > limit:
                machine["cool_since"] = None
                continue
            if machine["cool_since"] is None:
                machine["cool_since"] = _now()
                continue
            if _now() - machine["cool_since"] < SETTLE_S:
                continue
            delay_s = machine["delay_min"] * 60
            if (button.get("auto_off_mode") or "always") == "quiet_hours":
                problem = quiet_hours.auto_off_problem(
                    quiet_hours.load_window(), _wall_now(), _wall_now() + delay_s)
                if problem:
                    await _disarm(key, problem)
                    continue
            machine["state"] = COOLING
            machine["fire_at"] = _now() + delay_s
            log.info("[Power] %s: nozzle at %.0f °C, switching off in %d min",
                     button.get("label"), nozzle, machine["delay_min"])
            await _broadcast(button["id"], COOLING)
        elif machine["state"] == COOLING:
            if nozzle > limit:
                machine["state"] = ARMED
                machine["cool_since"] = None
                machine["fire_at"] = None
                log.info("[Power] %s: nozzle heated again, auto-off re-armed", button.get("label"))
                await _broadcast(button["id"], ARMED)
                continue
            if _now() >= machine["fire_at"]:
                await _fire(key, button, nozzle)


async def _fire(key: tuple[str, str], button: dict, nozzle: float) -> None:
    """One turn_off attempt. Success clears the machine; a failure retries."""
    machine = _machines[key]
    machine["state"] = SWITCHING
    await _broadcast(button["id"], SWITCHING)
    error = None
    vendor = str(button.get("vendor") or "")
    base_url = button.get("base_url")
    target = str(button.get("target") or "")
    creds = buttons.credentials_for(button)
    try:
        await asyncio.get_running_loop().run_in_executor(
            None, lambda: vendors.turn_off(vendor, base_url, target, creds))
    except vendors.VendorError as e:
        error = str(e)
    except Exception as e:                    # never let one button take the channel down
        error = f"{type(e).__name__}: {e}"
    if error is None:
        log.info("[Power] %s: switched off after cooldown", button.get("label"))
        buttons.set_state(button["id"], "off")
        _expect_offline(key[0])
        _machines.pop(key, None)
        await state.broadcast_to_browsers({
            "type": "button_state", "button_id": button["id"],
            "state": "off", "auto_off_state": None,
        })
        state.publish("auto_power_off", printer_id=key[0], data={"temp": nozzle})
        return
    machine["attempts"] += 1
    machine["last_error"] = error
    if machine["attempts"] >= MAX_ATTEMPTS:
        log.warning("[Power] %s: could not switch off after %d attempts (%s)",
                    button.get("label"), machine["attempts"], error)
        _machines.pop(key, None)
        await state.broadcast_to_browsers({
            "type": "button_state", "button_id": button["id"], "auto_off_state": None,
        })
        return
    if (button.get("auto_off_mode") or "always") == "quiet_hours":
        problem = quiet_hours.auto_off_problem(
            quiet_hours.load_window(), _wall_now(), _wall_now() + RETRY_S)
        if problem:
            await _disarm(key, problem)
            return
    machine["state"] = COOLING
    machine["fire_at"] = _now() + RETRY_S
    log.warning("[Power] %s: switch-off failed (%s), retrying in %d s",
                button.get("label"), error, RETRY_S)
    await _broadcast(button["id"], COOLING)


def _expect_offline(printer_id: str) -> None:
    """The printer is about to go offline because we switched it off: the
    delayed 'printer offline' notice is noise, not news."""
    printer = state.printers.get(printer_id)
    if printer is not None:
        printer._expected_offline_until = _now() + 15 * 60


async def cancel(button_id: str, reason: str = "cancelled by the user") -> bool:
    """Drop a pending switch-off for this button. Returns whether one was pending.

    The button press goes through here instead of firing the switch while a
    switch-off is pending: a pulsating power button means "cancel that", not
    "toggle the plug now"."""
    keys = [key for key in _machines if key[1] == button_id]
    for key in keys:
        await _disarm(key, reason)
    return bool(keys)


async def _on_button_pressed(payload: dict) -> None:
    """A manual press is a deliberate action: stop any pending switch-off."""
    button_id = payload.get("data", {}).get("button_id") or ""
    for key in [k for k in _machines if k[1] == button_id]:
        await _disarm(key, "the button was pressed")


async def _on_buttons_changed(payload: dict) -> None:
    """A save or delete can retarget or remove a button: nothing pending for
    that button survives, while other printers' switch-offs stay armed."""
    button_id = payload.get("data", {}).get("button_id") or ""
    if button_id and _clear_skips_for_button(button_id):
        await broadcast_skipped(button_id, False)
    for key in [k for k in _machines if not button_id or k[1] == button_id]:
        await _disarm(key, "the button was changed")


async def _disarm(key: tuple[str, str], reason: str) -> None:
    machine = _machines.pop(key, None)
    if machine is None:
        return
    log.info("[Power] auto-off cancelled for %s (%s)", key[1], reason)
    await state.broadcast_to_browsers({
        "type": "button_state", "button_id": key[1], "auto_off_state": None,
    })


async def broadcast_skipped(button_id: str, skipped: bool) -> None:
    """Tell every browser whether the running print's auto-off is skipped."""
    await state.broadcast_to_browsers({
        "type": "button_state", "button_id": button_id, "auto_off_skipped": skipped,
    })


async def _broadcast(button_id: str, auto_off_state: str | None) -> None:
    await state.broadcast_to_browsers({
        "type": "button_state", "button_id": button_id,
        "auto_off_state": auto_off_state,
    })
