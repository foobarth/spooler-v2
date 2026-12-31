"""
Browser WebSocket handler: connection management and action dispatch.
"""

import asyncio
import contextlib
import ipaddress
import json
import logging
import os
import urllib.parse
import uuid

import control
import plugins.checks as plugin_checks
import power
import printer_actions
from power import vendors
import quiet_hours
import state
import buttons
import features
from auth import AUTH_ENABLED, _parse_sid, _session_user, _validate_session, permissions_for_user, unauthorized_close_reason
import users


def _ws_user(ws) -> str:
    return getattr(ws, "_spooler_user", "")


def _ws_can_see(ws, printer_id: str) -> bool:
    user = _ws_user(ws)
    if not AUTH_ENABLED or not user:
        return True
    return users.can_see_printer(user, printer_id)


def _ws_has(ws, perm: str) -> bool:
    """Same rule as auth.has_permission: login off or no bound identity → allowed."""
    user = _ws_user(ws)
    if not AUTH_ENABLED or not user:
        return True
    return users.has_permission(user, perm)


def _ws_permissions(ws) -> set[str]:
    """The permission keys this browser client holds (all when unbound/login off)."""
    return permissions_for_user(_ws_user(ws))


async def _printers_changed() -> None:
    """Tell the plugin host that printers were added or removed (draft §5)."""
    from plugins import host as plugin_host
    await plugin_host.host.printers_changed()


# Permission each browser action needs. Anything not listed (including
# actions added later) needs printer.control, so a new action is never open
# to a viewer by accident.
ACTION_PERMISSIONS = {
    "list_printers": "view", "status": "view", "camera_on": "view",
    "list_files": "view", "get_file_info": "view",
    "discover": "printers.manage", "add_printer": "printers.manage",
    "remove_printer": "printers.manage", "update_printer": "printers.manage",
    "link_tray": "filament.manage",
    "start_print": "print.start",
    "delete_file": "print.queue", "delete_files": "print.queue",
    # T12 advanced control
    "set_temperature": "printer.advanced", "set_fan": "printer.advanced",
    "move_axis": "printer.advanced", "home": "printer.advanced",
    "auto_level": "printer.advanced", "heaters_off": "printer.advanced",
    "pid_calibrate": "printer.advanced", "shaper_calibrate": "printer.advanced",
    # Webhook buttons
    "list_buttons": "view", "run_button": "buttons.trigger",
    "save_button": "settings.manage", "delete_button": "settings.manage",
    "detect_power_vendor": "settings.manage",
    "list_power_targets": "settings.manage",
    "test_power_button": "settings.manage",
    "convert_button": "settings.manage",
    "cancel_auto_off": "buttons.trigger",
    "set_power": "buttons.trigger",
    "skip_auto_off": "buttons.trigger",
    "set_auto_off": "settings.manage",
}
DEFAULT_ACTION_PERMISSION = "printer.control"
from persistence import save_printers
from printers import PRINTER_TYPES, make_printer
from tray_links import set_tray_link

log = logging.getLogger(__name__)

MAX_WS_MSG = 1 * 1024 * 1024  # 1 MB
SESSION_CHECK_S = 30.0  # how often an idle authenticated socket rechecks its session


def _valid_ip_or_host(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        pass
    # Allow simple hostnames: letters, digits, hyphens, dots
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-.")
    return bool(value) and all(c in allowed for c in value) and not value.startswith(".")


def _hostname(value: str) -> str:
    """The host of a URL or a Host header, without scheme, port or case."""
    return (urllib.parse.urlsplit(value if "//" in value else f"//{value}").hostname or "").lower()


_origin_warned: set[str] = set()


def origin_allowed(headers) -> bool:
    """Whether a WebSocket handshake may come from the page that opened it.

    Browsers always send Origin on a WebSocket and a page can't change it, so a
    page on another site is refused (with login off, nothing else would stop
    it from driving the printers). Spooler's own page may sit on another port
    (8080 → the old 8765), so only the host is compared: with the Host header,
    with X-Forwarded-Host from a proxy that rewrites Host, and with any origin
    in WS_ALLOWED_ORIGINS. A client that sends no Origin is not a browser."""
    origin = (headers.get("origin") or "").strip()
    if not origin:
        return True
    allowed = {o.strip().rstrip("/").lower()
               for o in os.getenv("WS_ALLOWED_ORIGINS", "").split(",") if o.strip()}
    if origin.rstrip("/").lower() in allowed:
        return True
    host = _hostname(origin)
    hosts = {_hostname(headers.get("host") or "")}
    hosts |= {_hostname(h) for h in (headers.get("x-forwarded-host") or "").split(",")}
    return bool(host) and host in hosts


async def browser_handler(websocket) -> None:
    try:
        headers = websocket.request.headers
    except AttributeError:
        headers = websocket.request_headers
    if not origin_allowed(headers):
        origin = str(headers.get("origin") or "")[:200]
        if origin not in _origin_warned and len(_origin_warned) < 100:
            _origin_warned.add(origin)
            log.warning(f"[Browser] Refused a WebSocket from the page at {origin}: it is not "
                        "this Spooler's address. Behind a proxy, pass the Host header on, or "
                        "add the address to WS_ALLOWED_ORIGINS.")
        await websocket.close(1008, "Origin not allowed")
        return
    token = ""
    if AUTH_ENABLED:
        cookie_header = headers.get("cookie", "")
        token = _parse_sid(cookie_header)
        valid = _validate_session(token)
        if not valid:
            # No token material here: even an 8-character prefix is a secret
            # fragment, and a stale cookie after a restart is routine.
            log.info("[Browser][Auth] Rejected WS connection — no valid session")
            await websocket.close(1008, unauthorized_close_reason(token))
            return

    websocket._spooler_user = _session_user(token) if AUTH_ENABLED else ""
    state.browser_clients.add(websocket)
    log.info(f"[Browser] Client connected ({len(state.browser_clients)} total)")

    if _ws_has(websocket, "view"):
        for p in state.printers.values():
            if _ws_can_see(websocket, p.id):
                await websocket.send(json.dumps({"type": "printer_update", "printer": p.to_dict()}))
    await websocket.send(json.dumps({
        "type": "tray_map",
        "tray_map": state.tray_map_for_user(_ws_user(websocket)),
    }))

    try:
        iterator = websocket.__aiter__()
        read_task: asyncio.Task | None = None
        while True:
            if read_task is None:
                read_task = asyncio.ensure_future(iterator.__anext__())
            if AUTH_ENABLED and token:
                done, _ = await asyncio.wait({read_task}, timeout=SESSION_CHECK_S)
                if not done:
                    if not _validate_session(token):
                        log.info("[Browser][Auth] Closing WS — session is no longer valid")
                        await websocket.close(1008, unauthorized_close_reason(token))
                        read_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                            await read_task
                        return
                    continue
            try:
                raw = await read_task
            except StopAsyncIteration:
                break
            finally:
                read_task = None
            if AUTH_ENABLED and token and not _validate_session(token):
                log.info("[Browser][Auth] Closing WS — session is no longer valid")
                await websocket.close(1008, unauthorized_close_reason(token))
                return
            if len(raw) > MAX_WS_MSG:
                await websocket.send(json.dumps({"type": "error", "message": "Message too large"}))
                continue
            await handle_browser_message(websocket, raw)
    except Exception:
        pass
    finally:
        state.browser_clients.discard(websocket)
        log.info(f"[Browser] Client disconnected ({len(state.browser_clients)} total)")


async def _dispatch_printer_action(action, printer, msg,
                                   permissions: set[str] | frozenset[str] = frozenset()) -> str | None:
    """Route a per-printer action to printer_actions; returns an error message or None."""
    if action == "pause":
        return await printer_actions.pause(printer)
    if action == "resume":
        return await printer_actions.resume(printer)
    if action == "stop":
        return await printer_actions.stop(printer)
    if action == "status":
        return await printer_actions.request_status(printer)
    if action == "light_on":
        return await printer_actions.set_light(printer, True)
    if action == "light_off":
        return await printer_actions.set_light(printer, False)
    if action == "camera_on":
        return await printer_actions.camera_on(printer)
    if action == "list_files":
        return await printer_actions.list_files(printer)
    if action == "start_print":
        try:
            return await printer_actions.start_print(
                printer, msg.get("filename", ""), msg.get("print_opts"),
                source="direct", permissions=permissions)
        except plugin_checks.PrintStartBlocked as e:
            return str(e)
    if action == "delete_files":
        return await printer_actions.delete_files(printer, msg.get("files", []))
    if action == "delete_file":
        return await printer_actions.delete_file(printer, msg.get("filename", ""))
    if action == "get_file_info":
        printer_actions.get_file_info(printer, msg.get("filename", ""))
        return None
    if action == "set_speed":
        return await printer_actions.set_speed(printer, msg.get("speed"))
    if action == "set_temperature":
        return await printer_actions.set_temperature(printer, msg.get("heater"), msg.get("target"))
    if action == "set_fan":
        return await printer_actions.set_fan(printer, msg.get("fan"), msg.get("percent"))
    if action == "move_axis":
        return await printer_actions.move_axis(printer, msg.get("axis"), msg.get("distance"))
    if action == "home":
        return await printer_actions.home(printer, msg.get("axes", "XYZ"))
    if action == "auto_level":
        return await printer_actions.auto_level(printer)
    if action == "heaters_off":
        return await printer_actions.heaters_off(printer)
    if action == "pid_calibrate":
        return await printer_actions.pid_calibrate(printer, msg.get("target"))
    if action == "shaper_calibrate":
        return await printer_actions.shaper_calibrate(printer)
    return None


def _power_credentials(msg: dict) -> vendors.Credentials:
    """The credentials a detect/list/test request carries (never stored)."""
    return vendors.Credentials(
        token=msg.get("token") or None,
        username=msg.get("username") or None,
        password=msg.get("password") or None,
    )


async def _handle_button_action(ws, action, msg, printer_id, loop) -> None:
    """Webhook buttons: list, configure, and fire. Feature-gated; run_button
    and the CRUD responses broadcast the list so every client stays current."""
    if not features.is_enabled("webhook_buttons"):
        await ws.send(json.dumps({"type": "error", "message": "Webhook buttons are turned off"}))
        return

    if action == "list_buttons":
        full = _ws_has(ws, "settings.manage")
        skips = await loop.run_in_executor(None, power.saved_skips)
        listing = []
        for b in buttons.list_buttons():
            placement = b.get("placement")
            # A button on a printer this client cannot see must not leak that
            # printer (or the button) through the list.
            if placement is not None and not _ws_can_see(ws, placement):
                continue
            entry = b if full else buttons.public_view(b)
            if (b.get("kind") or "webhook") == "power":
                # The switch state is not sensitive; every client that may
                # see the button gets it, so all browsers show the same state.
                entry = {**entry, "state": buttons.get_state(b["id"]),
                         "auto_off_state": power.state_for(b["id"]),
                         "auto_off_skipped": (placement, b["id"]) in skips,
                         "auto_off_mode": b.get("auto_off_mode") or "always"}
            listing.append(entry)
        threshold = await loop.run_in_executor(None, power.threshold)
        await ws.send(json.dumps({"type": "buttons", "buttons": listing,
                                  "nozzle_cooled_threshold": threshold,
                                  "quiet_hours": quiet_hours.summary()}))
        return

    if action == "save_button":
        try:
            fields = {
                "label": msg.get("label"), "url": msg.get("url"),
                "method": msg.get("method") or "POST",
                "body": msg.get("body"),
                "when": msg.get("when") or "any",
                "kind": msg.get("kind") or "webhook",
                "confirm": bool(msg.get("confirm")),
                "placement": msg.get("placement") or None,
                "token": msg.get("token") or None,
                "vendor": msg.get("vendor") or "custom",
                "base_url": msg.get("base_url") or None,
                "target": msg.get("target") or None,
                "username": msg.get("username") or None,
                "password": msg.get("password") or None,
                "auto_off": bool(msg.get("auto_off")),
                "auto_off_delay_min": msg.get("auto_off_delay_min"),
                "auto_off_mode": msg.get("auto_off_mode") or "always",
            }
            placement = fields["placement"]
            if placement is not None and placement not in state.printers:
                await ws.send(json.dumps({"type": "error", "message": "Unknown printer"}))
                return
            if msg.get("id"):
                b = buttons.update_button(msg["id"], **fields)
                if b is None:
                    await ws.send(json.dumps({"type": "error", "message": "Unknown button"}))
                    return
            else:
                b = buttons.add_button(**fields)
        except ValueError as e:
            await ws.send(json.dumps({"type": "error", "message": str(e)}))
            return
        # A power button on a built-in vendor can be read right away; without
        # this the card says "state unknown" until the button is pressed.
        if b.get("kind") == "power" and b.get("vendor", "custom") != "custom":
            try:
                learned = await loop.run_in_executor(
                    None, vendors.read_state, b.get("vendor"),
                    b.get("base_url"), b.get("target") or "",
                    buttons.credentials_for(b))
            except vendors.VendorError:
                learned = None
            if learned:
                buttons.set_state(b["id"], learned)
                b = {**b, "state": learned}
                await state.broadcast_to_browsers({"type": "button_state",
                                                   "button_id": b["id"],
                                                   "state": learned})
        await ws.send(json.dumps({"type": "buttons_saved", "button": b}))
        # No button data in the broadcast: it reaches every browser, including
        # clients without settings.manage, and webhook URLs can carry tokens.
        await state.broadcast_to_browsers({"type": "buttons_changed"})
        # A changed definition may retarget the switch: nothing pending survives.
        state.publish("buttons_changed", data={"button_id": b["id"]})
        return

    if action == "detect_power_vendor":
        creds = _power_credentials(msg)
        try:
            vendor = await loop.run_in_executor(None, vendors.detect,
                                                msg.get("base_url"), creds)
        except vendors.VendorError as e:
            await ws.send(json.dumps({"type": "power_vendor", "vendor": None,
                                      "base_url": msg.get("base_url"),
                                      "error": str(e)}))
            return
        await ws.send(json.dumps({"type": "power_vendor", "vendor": vendor,
                                  "base_url": msg.get("base_url")}))
        return

    if action == "list_power_targets":
        try:
            targets = await loop.run_in_executor(
                None, vendors.list_targets, msg.get("vendor") or "",
                msg.get("base_url"), _power_credentials(msg))
        except vendors.VendorError as e:
            await ws.send(json.dumps({"type": "power_targets", "targets": [],
                                      "vendor": msg.get("vendor"),
                                      "base_url": msg.get("base_url"),
                                      "error": str(e)}))
            return
        await ws.send(json.dumps({"type": "power_targets", "targets": targets,
                                  "vendor": msg.get("vendor"),
                                  "base_url": msg.get("base_url")}))
        return

    if action == "test_power_button":
        try:
            state_ = await loop.run_in_executor(
                None, vendors.read_state, msg.get("vendor") or "",
                msg.get("base_url"), msg.get("target") or "", _power_credentials(msg))
        except vendors.VendorError as e:
            await ws.send(json.dumps({"type": "power_test", "state": None,
                                      "vendor": msg.get("vendor"),
                                      "target": msg.get("target"), "error": str(e)}))
            return
        await ws.send(json.dumps({"type": "power_test", "state": state_,
                                  "vendor": msg.get("vendor"),
                                  "target": msg.get("target")}))
        return

    if action == "cancel_auto_off":
        cancelled = await power.cancel(msg.get("button_id") or "")
        await ws.send(json.dumps({
            "type": "info" if cancelled else "error",
            "message": ("Automatic switch-off cancelled" if cancelled
                        else "No automatic switch-off is pending"),
        }))
        return

    if action == "convert_button":
        b = buttons.get_button(msg.get("button_id") or "")
        if not b:
            await ws.send(json.dumps({"type": "error", "message": "Unknown button"}))
            return
        try:
            converted = buttons.convert_to_home_assistant(b)
        except ValueError as e:
            await ws.send(json.dumps({"type": "error", "message": str(e)}))
            return
        await ws.send(json.dumps({"type": "buttons_saved", "button": converted}))
        await state.broadcast_to_browsers({"type": "buttons_changed"})
        return

    if action == "delete_button":
        removed = msg.get("button_id") or ""
        buttons.remove_button(removed)
        await ws.send(json.dumps({"type": "info", "message": "Button removed"}))
        # No button data in the broadcast: it reaches every browser, including
        # clients without settings.manage, and webhook URLs can carry tokens.
        await state.broadcast_to_browsers({"type": "buttons_changed"})
        state.publish("buttons_changed", data={"button_id": removed})
        return

    if action == "set_power":
        b = buttons.get_button(msg.get("button_id") or "")
        if not b:
            await ws.send(json.dumps({"type": "error", "message": "Unknown button"}))
            return
        if b.get("kind") != "power":
            await ws.send(json.dumps({"type": "error", "message": "Not a power button"}))
            return
        on = msg.get("on")
        if not isinstance(on, bool):
            await ws.send(json.dumps({"type": "error", "message": "Bad request"}))
            return
        pid = printer_id or b.get("placement")
        printer = state.printers.get(pid)
        if not printer or not _ws_can_see(ws, printer.id):
            await ws.send(json.dumps({"type": "error", "message": "Printer not found"}))
            return
        if b.get("placement") != printer.id:
            await ws.send(json.dumps({"type": "error", "message": "This button is not for this printer"}))
            return
        state.publish("button_pressed", printer_id=printer.id, data={"button_id": b["id"]})
        res = await loop.run_in_executor(None, buttons.set_power, b, printer, on, _ws_user(ws))
        await ws.send(json.dumps({"type": "button_result", "button_id": b["id"],
                                  "label": b.get("label"), **res}))
        if res.get("state") is not None:
            await state.broadcast_to_browsers({"type": "button_state",
                                               "button_id": b["id"],
                                               "state": res["state"]})
        return

    if action == "skip_auto_off":
        b = buttons.get_button(msg.get("button_id") or "")
        if not b:
            await ws.send(json.dumps({"type": "error", "message": "Unknown button"}))
            return
        if b.get("kind") != "power" or not b.get("auto_off"):
            await ws.send(json.dumps({"type": "error", "message": "Auto-off is not enabled for this button"}))
            return
        skip = msg.get("skip", True)              # False undoes an earlier skip
        if not isinstance(skip, bool):
            await ws.send(json.dumps({"type": "error", "message": "Bad request"}))
            return
        pid = printer_id or b.get("placement")
        printer = state.printers.get(pid)
        if not printer or not _ws_can_see(ws, printer.id):
            await ws.send(json.dumps({"type": "error", "message": "Printer not found"}))
            return
        if b.get("placement") != printer.id:
            await ws.send(json.dumps({"type": "error", "message": "This button is not for this printer"}))
            return
        if control.display_state(printer) not in control.BUSY_STATES:
            await ws.send(json.dumps({"type": "error", "message": "No print is running on this printer"}))
            return
        await loop.run_in_executor(
            None, power.skip_for_print if skip else power.undo_skip, printer.id, b["id"])
        await power.broadcast_skipped(b["id"], skip)
        await ws.send(json.dumps({"type": "info",
                                  "message": "Auto-off will be skipped after this print" if skip
                                             else "Auto-off will run after this print"}))
        return

    if action == "set_auto_off":
        b = buttons.get_button(msg.get("button_id") or "")
        placement = b.get("placement") if b else None
        if not b or (placement is not None and not _ws_can_see(ws, placement)):
            await ws.send(json.dumps({"type": "error", "message": "Unknown button"}))
            return
        enabled = msg.get("auto_off")
        if not isinstance(enabled, bool):
            await ws.send(json.dumps({"type": "error", "message": "Bad request"}))
            return
        try:
            updated = await loop.run_in_executor(None, buttons.set_auto_off, b["id"], enabled)
        except ValueError as e:
            await ws.send(json.dumps({"type": "error", "message": str(e)}))
            return
        if updated is None:
            await ws.send(json.dumps({"type": "error", "message": "Unknown button"}))
            return
        state.publish("buttons_changed", data={"button_id": b["id"]})
        await state.broadcast_to_browsers({"type": "buttons_changed"})
        await ws.send(json.dumps({
            "type": "info",
            "message": "Auto-off turned on for later prints" if enabled
                       else "Auto-off turned off for later prints",
        }))
        return

    # run_button — a button has exactly one placement: the menu (fired without
    # a printer) or one printer's card (fired with that printer).
    b = buttons.get_button(msg.get("button_id") or "")
    if not b:
        await ws.send(json.dumps({"type": "error", "message": "Unknown button"}))
        return
    if printer_id:
        printer = state.printers.get(printer_id)
        if not printer or not _ws_can_see(ws, printer.id):
            await ws.send(json.dumps({"type": "error", "message": "Printer not found"}))
            return
        if b.get("placement") is None:
            await ws.send(json.dumps({"type": "error", "message": "This button is for the menu, not a printer"}))
            return
        if b["placement"] != printer_id:
            await ws.send(json.dumps({"type": "error", "message": "This button is not for this printer"}))
            return
    elif b.get("placement") is not None:
        await ws.send(json.dumps({"type": "error",
                                  "message": "This button is for a printer, not the menu"}))
        return
    elif b.get("when") == "idle":
        await ws.send(json.dumps({"type": "error",
                                  "message": "This button needs a printer context to check the idle guard"}))
        return
    else:
        printer = None
    # A manual press is a deliberate action: the power channel drops any pending auto-off.
    state.publish("button_pressed", printer_id=printer_id or "", data={"button_id": b["id"]})
    res = await loop.run_in_executor(None, buttons.fire_button, b, printer, _ws_user(ws))
    await ws.send(json.dumps({"type": "button_result", "button_id": b["id"],
                              "label": b.get("label"), **res}))
    if res.get("state") is not None:
        await state.broadcast_to_browsers({"type": "button_state",
                                           "button_id": b["id"],
                                           "state": res["state"]})


async def handle_browser_message(ws, raw: str) -> None:
    try:
        msg = json.loads(raw)
    except Exception:
        return

    action     = msg.get("action")
    printer_id = msg.get("printer_id")
    printer    = state.printers.get(printer_id)
    loop       = asyncio.get_running_loop()

    need = ACTION_PERMISSIONS.get(action, DEFAULT_ACTION_PERMISSION)
    if not _ws_has(ws, need):
        await ws.send(json.dumps({"type": "error", "message": "You don't have permission to do that."}))
        return

    if action == "list_printers":
        for p in state.printers.values():
            if _ws_can_see(ws, p.id):
                await ws.send(json.dumps({"type": "printer_update", "printer": p.to_dict()}))
        return

    if action == "discover":
        await ws.send(json.dumps({"type": "info", "message": "Scanning network…"}))
        known_ips = {p.ip for p in state.printers.values() if getattr(p, "ip", "")}
        existing_ids = {
            str(value) for p in state.printers.values()
            for value in (getattr(p, "id", ""), getattr(p, "mainboard_id", "")) if value
        }
        from plugins import host as plugin_host
        try:
            found = await plugin_host.host.discover_devices(known_ips)
        except Exception as e:
            log.warning("[Discovery] scan failed: %s: %s", type(e).__name__, e)
            await ws.send(json.dumps({
                "type": "error",
                "message": f"Could not scan the network: {e}"}))
            return
        printers: list[dict] = []
        seen: set[str] = set()
        for dev in found if isinstance(found, list) else []:
            if not isinstance(dev, dict):
                continue
            ip = str(dev.get("ip") or "").strip()
            if (not ip or not _valid_ip_or_host(ip) or len(ip) > 253
                    or ip in known_ips or ip in seen):
                continue
            did = dev.get("id")
            if did is not None and str(did) in existing_ids:
                continue
            item: dict[str, str] = {
                "type": str(dev.get("type") or ""),
                "ip": ip,
                "name": str(dev.get("name") or f"{ip}"),
            }
            if did is not None and str(did):
                item["id"] = str(did)
            printers.append(item)
            seen.add(ip)
        await ws.send(json.dumps({"type": "discovery_result", "printers": printers}))
        await ws.send(json.dumps({
            "type": "info",
            "message": f"Found {len(printers)} device(s)"}))
        return

    if action == "add_printer":
        ip           = msg.get("ip", "").strip()
        name         = msg.get("name", f"Printer {len(state.printers)+1}").strip()
        printer_type = (msg.get("printer_type") or "").strip()
        if not printer_type:
            printer_type = next(iter(PRINTER_TYPES), "")
        access_code  = msg.get("access_code", "").strip()
        if not ip:
            await ws.send(json.dumps({"type": "error", "message": "IP address required"}))
            return
        if not _valid_ip_or_host(ip):
            await ws.send(json.dumps({"type": "error", "message": "Invalid IP address or hostname"}))
            return
        if any(p.ip == ip for p in state.printers.values()):
            await ws.send(json.dumps({"type": "info", "message": "A printer with that IP is already added"}))
            return
        if printer_type not in PRINTER_TYPES:
            # A disabled bundled/user driver plugin is listed by the Add printer
            # dialog from its manifest; choosing it enables only that plugin.
            from plugins import host as plugin_host
            try:
                await plugin_host.host.enable_driver_type(printer_type)
            except Exception as e:
                log.warning("[Plugins] could not enable driver type %r: %s",
                            printer_type, e)
                await ws.send(json.dumps({
                    "type": "error",
                    "message": f"Could not enable the driver plugin for "
                               f"{printer_type}: {e}"}))
                return
            if printer_type not in PRINTER_TYPES:
                await ws.send(json.dumps({"type": "error", "message": f"Unknown printer type: {printer_type}"}))
                return
        pid = uuid.uuid4().hex
        pc = make_printer(printer_type, pid, ip, name, access_code=access_code)
        pc.auto_light = bool(msg.get("auto_light")) and pc.supports_light
        state.printers[pid] = pc
        pc._task = asyncio.create_task(pc.start())
        await loop.run_in_executor(None, save_printers, state.printers)
        await _printers_changed()
        await ws.send(json.dumps({"type": "info", "message": f"Adding {name} ({ip})…"}))
        return

    if action == "remove_printer":
        p = state.printers.pop(printer_id, None)
        if p:
            if hasattr(p, "aclose"):
                await p.aclose()
            else:
                p.stop()
        # Its buttons go with it: a button placed on a removed printer would be
        # invisible, un-fireable and still count against the caps.
        orphans = [b["id"] for b in buttons.list_buttons() if b.get("placement") == printer_id]
        for button_id in orphans:
            buttons.remove_button(button_id)
        await loop.run_in_executor(
            None, lambda: save_printers(state.printers, removed={printer_id}))
        await _printers_changed()
        await state.broadcast_to_browsers({"type": "printer_removed", "printer_id": printer_id})
        if orphans:
            await state.broadcast_to_browsers({"type": "buttons_changed"})
        return

    if action == "update_printer":
        p = state.printers.get(printer_id)
        if not p:
            return
        new_name = msg.get("name", "").strip()
        if new_name:
            p.name = new_name
        needs_reconnect = False
        new_ip = msg.get("ip", "").strip()
        if new_ip and new_ip != p.ip:
            if any(q.ip == new_ip for q in state.printers.values() if q is not p):
                await ws.send(json.dumps({"type": "error", "message": "A printer with that IP is already added"}))
                return
            p.ip = new_ip
            needs_reconnect = True
        new_code = msg.get("access_code", "").strip()
        if new_code and new_code != p.access_code:
            p.access_code = new_code
            needs_reconnect = True
        if "auto_light" in msg:
            p.auto_light = bool(msg["auto_light"]) and p.supports_light
        if needs_reconnect:
            if hasattr(p, "sync_driver_config"):
                p.sync_driver_config()
            if p.printer_type in PRINTER_TYPES:
                if hasattr(p, "aclose"):
                    await p.aclose()
                else:
                    p.stop()
                p._task = asyncio.create_task(p.start())
            elif p._task is not None:
                # The driver is stopped or uninstalled: keep the updated config
                # offline and let resume/reinstall start it again.
                if hasattr(p, "aclose"):
                    await p.aclose()
                else:
                    p.stop()
        await loop.run_in_executor(None, save_printers, state.printers)
        await p._broadcast_state()
        return

    if action == "link_tray":
        pid      = printer_id
        tray_id  = msg.get("tray_id")
        spool_id = msg.get("spool_id")  # int or null
        mode     = msg.get("mode")
        if mode not in (None, "correct", "swap"):
            return
        if pid is None or tray_id is None or not _ws_can_see(ws, pid):
            return
        await set_tray_link(pid, tray_id, spool_id, mode=mode, manual=True)
        return

    if action in ("list_buttons", "save_button", "delete_button", "run_button",
                  "detect_power_vendor", "list_power_targets", "test_power_button",
                  "convert_button", "cancel_auto_off",
                  "set_power", "skip_auto_off", "set_auto_off"):
        await _handle_button_action(ws, action, msg, printer_id, loop)
        return

    if not printer or not _ws_can_see(ws, printer.id):
        await ws.send(json.dumps({"type": "error", "message": "Printer not found"}))
        return

    printer_actions.ACTOR.set(_ws_user(ws))
    permissions: set[str] | frozenset[str] = (
        _ws_permissions(ws) if action == "start_print" else frozenset())
    err = await _dispatch_printer_action(action, printer, msg, permissions)
    if err:
        await ws.send(json.dumps({"type": "error", "message": err}))
