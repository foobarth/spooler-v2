"""
API-token routes and the shared history helpers.

Mixin for http_handler.SPHandler. The external API itself moved to the typed
router in http_external_api.py (#184 slice 3), and the browser history, stats,
ledger and Spoolman routes moved to http_ui_reports.py (#184 slice 4). The
shared reference-edit and entry-shaping helpers stay here so both typed
routers and tests keep one seam.
"""

import http_common
import logging
from http_common import HandlerBase
import api_tokens
import prints
import json
import state
import stats
import users
import urllib.parse
from auth import current_user, has_permission
from features import is_enabled
from persistence import get_history_entry
from spoolman import get_spool_index

log = logging.getLogger(__name__)


EXTERNAL_MAX_BODY = 16 * 1024  # the external API only ever takes a few bytes of JSON


def apply_reference(entry_id: str, body) -> tuple:
    """Shared by the browser and the external API: set one print's reference
    number. Returns (status, payload)."""
    entry = get_history_entry(entry_id) if entry_id else None
    if entry is None:
        return 404, {"error": "No such print"}
    if not isinstance(body, dict) or set(body) - {"reference"}:
        return 400, {"error": "Only 'reference' can be changed"}
    try:
        record = prints.edit(entry_id, {"reference": body.get("reference")})
    except prints.PrintEditError as e:
        return (404 if e.not_found else 400), {"error": str(e)}
    fields = {"reference": record.get("reference") or ""}
    http_common.broadcast_history_update(entry_id, entry.get("printer_id"), fields)
    return 200, {"ok": True, **fields}


def external_entry(entry: dict, query: dict) -> dict:
    """One print for the external API, with spool names looked up in Spoolman
    (when it's reachable) and the stored entry attached on request."""
    index = get_spool_index() if entry.get("spools") and is_enabled("spoolman") else None
    include = (query.get("include") or [""])[0].split(",")
    return stats.public_entry(entry, spool_index=index, include_raw="raw" in include)


class ExternalRoutesMixin(HandlerBase):
    def _handle_rotate_api_token(self):
        self._read_body()
        path = self.path.split("?")[0]
        token_id = urllib.parse.unquote(
            path[len("/api/api-tokens/"):-len("/rotate")])
        if not token_id or "/" in token_id:
            self._json({"error": "No such key"}, 404)
            return
        record = api_tokens.get_token(token_id)
        if record is None:
            self._json({"error": "No such key"}, 404)
            return
        if not all(has_permission(self, p) for p in api_tokens.scopes_of(record)):
            self._json({"error": "You can't make a key that does more than you may do"}, 403)
            return
        allowed = self._token_printer_scope()
        old_printers = record.get("printers")
        if allowed != users.ALL_PRINTERS and (
                old_printers in (None, users.ALL_PRINTERS)
                or not isinstance(old_printers, (list, tuple))
                or any(str(p) not in allowed for p in old_printers)):
            self._json({"error": "You can't make a key that does more than you may do"}, 403)
            return
        try:
            result = api_tokens.rotate(token_id, owner=current_user(self) or None)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
            return
        if result is None:
            self._json({"error": "No such key"}, 404)
            return
        key, new, old = result
        self._json({"key": key, "token": new, "previous": old})

    def _handle_create_api_token(self):
        try:
            body = json.loads(self._read_body() or b"{}")
            scope = str(body.get("scope", "read"))
            # a key never does more than its creator may (a slicer key queues or starts prints)
            if not all(has_permission(self, p) for p in api_tokens.ALIASES.get(scope, ())):
                self._json({"error": "You can't make a key that does more than you may do"}, 403)
                return
            printers = self._token_printer_scope()
            printer = body.get("printer")
            if printer is not None:
                # a key for one printer (a slicer's Moonraker key, #145): only one the creator sees
                printer = str(printer)
                if printer not in state.printers or (printers != users.ALL_PRINTERS and printer not in printers):
                    raise ValueError("No such printer.")
                printers = [printer]
            if scope == "print.start":
                # sends straight to the printer: one printer, and one that can take files
                if printer is None:
                    raise ValueError("A key that sends to a printer needs a printer.")
                if "upload" not in (state.printers[printer].to_dict().get("capabilities") or []):
                    raise ValueError("This printer can't receive files from Spooler.")
            key, record = api_tokens.create(str(body.get("name", "")), scope, printers=printers,
                                            owner=current_user(self) or None)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
            return
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        self._json({"key": key, "token": record})      # the only time the key is ever shown
