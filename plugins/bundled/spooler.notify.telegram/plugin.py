"""Telegram notification channel provider and read-only command bot (bundled).

Imports only the standard library and the public ``spooler_plugin`` SDK.
The command bot uses only generic core capabilities: canonical printer state,
camera snapshots (``core.cameras.picture``) and the channel's own effective
shared settings (``core.channels.shared_settings``).  It only reads: nothing
here can control a printer.
"""

import asyncio
import http.client
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from spooler_plugin import ChannelError, ChannelNotification, ResponseTooLarge, read_bounded

log = logging.getLogger(__name__)

TIMEOUT = 10.0
MAX_RESPONSE_BYTES = 256 * 1024


def _redirect_error(req, newurl: str) -> str:
    def port_of(parts):
        port = parts.port
        default = 80 if parts.scheme == "http" else 443 if parts.scheme == "https" else None
        return None if port is None or port == default else port

    try:
        old = urllib.parse.urlsplit(req.full_url)
        new = urllib.parse.urlsplit(newurl)
        old_port, new_port = port_of(old), port_of(new)
    except ValueError:
        return "The server redirects to another address. Use that address instead."
    old_host, new_host = old.hostname or "", new.hostname or ""

    def host_only(host, port):
        if ":" in host:
            host = f"[{host}]"
        return f"{host}:{port}" if port is not None else host

    if old_host == new_host:
        if old_port == new_port:
            if new.scheme and new.scheme != old.scheme:
                return f"The server redirects to {new.scheme}. Use the {new.scheme} address instead."
            return "The server redirects to another path. Use the address it redirects to instead."
        scheme = new.scheme or old.scheme or "https"
        if new.scheme and new.scheme != old.scheme:
            if new_port is not None:
                return f"The server redirects to {scheme} on port {new_port}. Use that address instead."
            return f"The server redirects to {scheme} on its default port. Use that address instead."
        if new_port is not None:
            return f"The server redirects to port {new_port}. Use that address instead."
        return f"The server redirects to the default {scheme} port. Use that address instead."
    host = host_only(new_host, new_port)
    if not host:
        return "The server redirects to another address. Use that address instead."
    scheme = new.scheme or old.scheme or "https"
    return f"The server redirects to a different host ({scheme}://{host}). Use that address instead."


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ChannelError(_redirect_error(req, newurl))


def _open(req, timeout):
    return urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout)

POLL_TIMEOUT_S = 25
REQUEST_TIMEOUT_S = 10.0
#: Outer deadline for the plugin executor around blocking HTTP calls.
HTTP_TASK_TIMEOUT_S = REQUEST_TIMEOUT_S + 5.0
POLL_TASK_TIMEOUT_S = POLL_TIMEOUT_S + 15.0
OFF_SLEEP_S = 5.0
ERROR_SLEEP_S = 30.0
MAX_AGE_S = 120

COMMANDS = (
    ("status", "Status of all printers, or /status <name> for one"),
    ("picture", "Camera picture: /picture <name>"),
    ("help", "What the bot can do"),
)

HELP_TEXT = (
    "Spooler commands (read only, nothing here controls a printer):\n"
    "/status: status of every printer, with a camera picture\n"
    "/status <name>: one printer\n"
    "/picture <name>: a fresh camera picture\n"
    "/help: this list"
)

_STATE_LABELS = {
    "offline": "Offline", "idle": "Idle", "preparing": "Preparing", "printing": "Printing",
    "pausing": "Pausing", "paused": "Paused", "stopping": "Stopping", "complete": "Finished",
    "cancelled": "Cancelled", "error": "Error", "unknown": "Unknown",
}
_ACTIVE = ("preparing", "printing", "pausing", "paused", "stopping")

_commands_task = None
_core = None


class TelegramError(Exception):
    pass


# ── notification channel ────────────────────────────────────────────────────

def _request(url: str, data: bytes | None = None, headers: dict | None = None,
             method: str | None = None) -> bytes:
    headers = dict(headers or {})
    if not any(k.lower() == "user-agent" for k in headers):
        headers["User-Agent"] = "Spooler"
    try:
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with _open(req, TIMEOUT) as r:
            return read_bounded(r, MAX_RESPONSE_BYTES, timeout=TIMEOUT)
    except ResponseTooLarge:
        raise ChannelError("The service sent a response that is too large.") from None
    except TimeoutError:
        raise ChannelError("The service took too long to answer.") from None
    except (http.client.InvalidURL, ValueError):
        raise ChannelError("The service address or token is not valid (check for unsupported characters).") from None
    except urllib.error.HTTPError as e:
        raise ChannelError(f"The service answered HTTP {e.code}.") from None
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise ChannelError(f"Could not reach the service: {reason}") from None


def _multipart(fields: dict, file_field: str, filename: str, content: bytes,
               content_type: str = "image/jpeg") -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n').encode()
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
             f'filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n').encode()
    body += content + f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def send(n: ChannelNotification, settings: dict) -> None:
    token = str(settings.get("token") or "")
    chat = str(settings.get("chat_id") or "").strip()
    if not token or not chat:
        raise ChannelError("The Telegram bot token and chat ID must both be set.")
    thread = str(settings.get("thread_id") or "").strip()
    if thread and not thread.isdigit():
        raise ChannelError("The Telegram topic number must be a number (or empty).")
    api = f"https://api.telegram.org/bot{token}"
    text = f"{n.title}\n{n.body}" if n.body else n.title
    if n.image:
        fields = {"chat_id": chat, "caption": text[:1000]}
        if thread:
            fields["message_thread_id"] = thread
        body, ctype = _multipart(fields, "photo", "snapshot.jpg", n.image)
        _request(f"{api}/sendPhoto", body, {"Content-Type": ctype}, "POST")
    else:
        payload = {"chat_id": chat, "text": text[:4000]}
        if thread:
            payload["message_thread_id"] = int(thread)
        _request(f"{api}/sendMessage", json.dumps(payload).encode(),
                 {"Content-Type": "application/json"}, "POST")


# ── pure command helpers (tested without I/O) ───────────────────────────────

def parse_command(text: str) -> tuple[str, str] | None:
    """'/status@SpoolerBot CC1' -> ('status', 'CC1'). None if not a command."""
    text = (text or "").strip()
    if not text.startswith("/"):
        return None
    head, _, arg = text.partition(" ")
    cmd = head[1:].split("@", 1)[0].lower()
    if not cmd:
        return None
    return cmd, arg.strip()


def accepts(message: dict, chat_id: str, thread_id: str, now: float) -> bool:
    """Only the configured chat (and topic, when one is set), and only fresh messages."""
    chat = str(((message.get("chat") or {}).get("id")) or "")
    if not chat_id or chat != chat_id.strip():
        return False
    thread_id = (thread_id or "").strip()
    if thread_id and str(message.get("message_thread_id") or "") != thread_id:
        return False
    return now - float(message.get("date") or 0) <= MAX_AGE_S


def match_printers(arg: str, printers: list[dict]) -> list[dict]:
    """All printers for an empty argument; otherwise the exact name (any case),
    or failing that every printer whose name starts with it."""
    if not arg:
        return list(printers)
    want = arg.strip().lower()
    exact = [p for p in printers if (p.get("name") or "").lower() == want]
    if exact:
        return exact
    return [p for p in printers if (p.get("name") or "").lower().startswith(want)]


def _duration(seconds) -> str:
    try:
        s = int(float(seconds))
    except (TypeError, ValueError):
        return ""
    if s <= 0:
        return ""
    h, m = divmod(s // 60, 60)
    return f"{h} h {m} min" if h else f"{m} min"


def _temp(now, target) -> str:
    if now is None:
        return "—"
    try:
        now = float(now)
    except (TypeError, ValueError):
        return "—"
    try:
        target = float(target) if target is not None else None
    except (TypeError, ValueError):
        target = None
    return f"{now:.0f}/{target:.0f} °C" if target is not None and target > 0 else f"{now:.0f} °C"


def format_status(p: dict, now: float | None = None) -> str:
    """One printer's status as plain text, from canonical (or legacy) state."""
    st = p.get("state") or "unknown"
    lines = [f"{p.get('name') or p.get('id')}: {_STATE_LABELS.get(st, st)}"]
    if st == "offline":
        return lines[0]
    pi = (p.get("status") or {}).get("PrintInfo") if isinstance(p.get("status"), dict) else {}
    pi = pi if isinstance(pi, dict) else {}
    filename = p.get("filename") or pi.get("Filename") or ""
    if filename and (st in _ACTIVE or st in ("complete", "cancelled", "error")):
        lines.append(f"File: {filename}")
    if st in _ACTIVE:
        if p.get("phase"):
            lines.append(f"Phase: {p['phase']}")
        if p.get("progress") is not None:
            lines.append(f"Progress: {p['progress']} %")
        if p.get("total_layer") is not None:
            layer = p.get("layer")
            lines.append(f"Layer: {layer if layer is not None else '—'} of {p['total_layer']}")
        left = _duration(p.get("time_remaining"))
        if left:
            done_at = time.localtime((now or time.time()) + float(p["time_remaining"]))
            lines.append(f"Time left: {left} (done about {time.strftime('%H:%M', done_at)})")
    temps = [f"Nozzle {_temp(p.get('nozzle_temp'), p.get('nozzle_target'))}",
             f"Bed {_temp(p.get('bed_temp'), p.get('bed_target'))}"]
    if p.get("chamber_temp"):
        temps.append(f"Chamber {_temp(p.get('chamber_temp'), p.get('chamber_target'))}")
    lines.append(", ".join(temps))
    return "\n".join(lines)


# ── Telegram API (command bot) ──────────────────────────────────────────────

def _api(token: str, method: str, data: bytes | None = None,
         ctype: str = "application/json", timeout: float = REQUEST_TIMEOUT_S) -> dict:
    if not token:
        raise TelegramError("No Telegram bot token is set.")
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=data,
                                 headers={"Content-Type": ctype, "User-Agent": "Spooler"})
    try:
        with _open(req, timeout) as r:
            return json.loads(read_bounded(r, MAX_RESPONSE_BYTES, timeout=timeout) or b"{}")
    except ChannelError as e:
        raise TelegramError(str(e)) from None
    except ResponseTooLarge:
        raise TelegramError("Telegram sent a response that is too large.") from None
    except TimeoutError:
        raise TelegramError("Telegram took too long to answer.") from None
    except urllib.error.HTTPError as e:
        raise TelegramError(f"Telegram answered HTTP {e.code} on {method}.") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise TelegramError(f"Could not reach Telegram ({type(e).__name__}).") from None


def _json(payload: dict) -> bytes:
    return json.dumps(payload).encode()


def _get_updates(token: str, offset: int | None) -> list:
    payload: dict = {"timeout": POLL_TIMEOUT_S, "allowed_updates": ["message"]}
    if offset is not None:
        payload["offset"] = offset
    res = _api(token, "getUpdates", _json(payload), timeout=POLL_TIMEOUT_S + 10)
    return res.get("result") or []


def _send_text(token: str, chat: str, thread, text: str) -> None:
    payload: dict = {"chat_id": chat, "text": text[:4000]}
    if thread:
        payload["message_thread_id"] = int(thread)
    _api(token, "sendMessage", _json(payload))


def _send_photo(token: str, chat: str, thread, jpeg: bytes, caption: str) -> None:
    fields = {"chat_id": chat, "caption": caption[:1000]}
    if thread:
        fields["message_thread_id"] = str(thread)
    body, ctype = _multipart(fields, "photo", "snapshot.jpg", jpeg)
    _api(token, "sendPhoto", body, ctype)


def _set_commands(token: str) -> None:
    _api(token, "setMyCommands",
         _json({"commands": [{"command": c, "description": d} for c, d in COMMANDS]}))


# ── command handling ────────────────────────────────────────────────────────

async def _picture(core, printer_id: str) -> bytes | None:
    try:
        return await core.cameras.picture(printer_id)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("[Telegram commands] camera snapshot for %s failed: %s: %s",
                    printer_id, type(e).__name__, e)
        return None


async def _reply(core, token: str, chat: str, thread, text: str,
                 jpeg: bytes | None = None) -> None:
    if jpeg:
        await core.tasks.to_thread(_send_photo, token, chat, thread, jpeg, text,
                                   timeout=HTTP_TASK_TIMEOUT_S)
    else:
        await core.tasks.to_thread(_send_text, token, chat, thread, text,
                                   timeout=HTTP_TASK_TIMEOUT_S)


async def handle(core, message: dict, token: str) -> None:
    """Answer one accepted message."""
    parsed = parse_command(message.get("text") or "")
    if parsed is None:
        return
    cmd, arg = parsed
    chat = str(message["chat"]["id"])
    thread = message.get("message_thread_id")
    if cmd in ("help", "start"):
        await _reply(core, token, chat, thread, HELP_TEXT)
        return
    if cmd not in ("status", "picture"):
        await _reply(core, token, chat, thread, f"Unknown command /{cmd}.\n\n{HELP_TEXT}")
        return
    printers = core.printers.list()
    if not printers:
        await _reply(core, token, chat, thread, "Spooler has no printers yet.")
        return
    found = match_printers(arg, printers)
    if not found:
        names = ", ".join(p.get("name") or p.get("id") or "?" for p in printers)
        await _reply(core, token, chat, thread, f"No printer called \"{arg}\". Printers: {names}")
        return
    if cmd == "picture" and not arg and len(found) > 1:
        names = ", ".join(p.get("name") or p.get("id") or "?" for p in found)
        await _reply(core, token, chat, thread, f"Which printer? /picture <name>. Printers: {names}")
        return
    for d in found:
        jpeg = await _picture(core, d["id"]) if d.get("state") != "offline" else None
        if cmd == "status":
            await _reply(core, token, chat, thread, format_status(d), jpeg)
        elif jpeg:
            await _reply(core, token, chat, thread, d.get("name") or d.get("id") or "?", jpeg)
        else:
            await _reply(core, token, chat, thread,
                         f"{d.get('name') or d.get('id')}: no camera picture right now "
                         f"({'offline' if d.get('state') == 'offline' else 'no camera or no answer'}).")


def _shared_values(core) -> tuple[bool, str, str, str]:
    try:
        enabled = bool(core.settings.get("commands_enabled"))
        shared = core.channels.shared_settings()
    except Exception as e:
        log.warning("[Telegram commands] could not read settings: %s: %s",
                    type(e).__name__, e)
        return False, "", "", ""
    token = str(shared.get("token") or "")
    chat = str(shared.get("chat_id") or "").strip()
    thread = str(shared.get("thread_id") or "").strip()
    return enabled, token, chat, thread


def _ready(core) -> bool:
    enabled, token, chat, _thread = _shared_values(core)
    return enabled and bool(token) and bool(chat)


async def poll_loop(core) -> None:
    """Runs while the plugin is started; does nothing while commands are off."""
    offset: int | None = None
    commands_set_for = None
    last_error = ""
    while True:
        enabled, token, chat, _thread = _shared_values(core)
        if not (enabled and token and chat):
            offset, commands_set_for = None, None
            await asyncio.sleep(OFF_SLEEP_S)
            continue
        try:
            if commands_set_for != token:
                await core.tasks.to_thread(_set_commands, token,
                                           timeout=HTTP_TASK_TIMEOUT_S)
                commands_set_for = token
            updates = await core.tasks.to_thread(_get_updates, token, offset,
                                                 timeout=POLL_TASK_TIMEOUT_S)
            last_error = ""
        except TelegramError as e:
            if str(e) != last_error:
                log.warning(f"[Telegram commands] {e}")
                last_error = str(e)
            await asyncio.sleep(ERROR_SLEEP_S)
            continue
        for u in updates:
            offset = int(u.get("update_id", 0)) + 1
            msg = u.get("message")
            if not isinstance(msg, dict):
                continue
            enabled, token_now, chat_now, thread_now = _shared_values(core)
            if not (enabled and token_now and chat_now):
                continue
            if not accepts(msg, chat_now, thread_now, time.time()):
                continue
            try:
                await handle(core, msg, token_now)
            except TelegramError as e:
                log.warning(f"[Telegram commands] reply failed: {e}")
            except Exception as e:
                log.warning(f"[Telegram commands] {type(e).__name__} while answering")


def _cancel_task() -> None:
    global _commands_task
    task = _commands_task
    _commands_task = None
    if task is not None:
        try:
            task.cancel()
        except Exception as e:
            log.warning("[Telegram commands] could not cancel the poll task: %s: %s",
                        type(e).__name__, e)


def _ensure_task(core) -> None:
    global _commands_task
    try:
        enabled = bool(core.settings.get("commands_enabled"))
    except Exception as e:
        log.warning("[Telegram commands] could not read the commands setting: %s: %s",
                    type(e).__name__, e)
        enabled = False
    if not enabled:
        _cancel_task()
        return
    if _commands_task is None or getattr(_commands_task, "done", lambda: False)():
        _commands_task = core.tasks.spawn(poll_loop(core), name="telegram-commands")


def setup(core):
    global _core
    _core = core
    core.channels.register(send)

    def on_start(_payload):
        _ensure_task(core)

    def on_settings_changed(_payload):
        _ensure_task(core)

    def on_stop(_payload):
        _cancel_task()

    core.on("lifecycle:start", on_start)
    core.on("lifecycle:resume", on_start)
    core.on("lifecycle:settings_changed", on_settings_changed)
    core.on("lifecycle:stop", on_stop)
    core.on("lifecycle:suspend", on_stop)
