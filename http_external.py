"""
Stats, history, Spoolman-ledger and API-token routes.

Mixin for http_handler.SPHandler. The external API itself moved to the typed
router in http_external_api.py (#184 slice 3); the shared reference-edit and
entry-shaping helpers stay here so the browser routes and tests keep one seam.
"""

import http_common
import logging
from http_common import HandlerBase
import api_tokens
import asyncio
import export
import prints
import json
import ledger
import state
import stats
import users
import time
import urllib.parse
from auth import current_user, has_permission
from features import is_enabled, requires_feature
from persistence import (
    get_history_entry, load_history, query_history, snapshot_path,
)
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
    def _stats_params(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        one = lambda k: (q.get(k) or [""])[0].strip() or None
        return one("from"), one("to"), one("printer")

    def _ledger_changed(self) -> None:
        ledger.kick()
        loop = http_common.ws_loop()
        if loop is not None:
            asyncio.run_coroutine_threadsafe(
                state.broadcast_to_browsers({"type": "ledger_update", **ledger.summary()}), loop)

    @requires_feature("spoolman")
    def _handle_ledger_list(self):
        """Deductions not (yet) taken by Spoolman, plus recent ones that were
        discarded, so it is visible when filament use wasn't counted. With
        them, what Spoolman has of a print still listed (its parts, #142, so
        the total is whole) and a sent part a corrected link asks to check."""
        names = {p.id: p.name for p in state.printers.values()}
        files = {e.get("id"): e.get("filename") for e in load_history()}
        cutoff = time.time() - 30 * 86400
        entries = ledger.all_entries()
        open_prints = {e.get("history_id") for e in entries if e["status"] in ledger.UNSENT}
        items = []
        for e in entries:
            keep = (e["status"] in ledger.UNSENT
                    or (e["status"] == "discarded" and e.get("created_at", 0) >= cutoff)
                    or (e["status"] == "sent" and (e.get("check") or e.get("history_id") in open_prints)))
            if not keep:
                continue
            items.append({**e, "printer_name": names.get(e.get("printer_id")) or e.get("location"),
                          "filename": files.get(e.get("history_id"))})
        items.sort(key=lambda x: x.get("created_at", 0), reverse=True)
        self._json({"summary": ledger.summary(), "items": items})

    @requires_feature("spoolman")
    def _handle_ledger_action(self, action: str):
        self._read_body()
        rest = urllib.parse.unquote(self.path[len("/api/spoolman-ledger/"):].split("?")[0])
        eid = rest[:-len("/retry")] if action == "retry" else rest
        ok = ledger.retry_now(eid) if action == "retry" else (ledger.discard(eid, "Discarded by the user") or ledger.dismiss(eid))
        if not ok:
            self._json({"error": "No such deduction waiting to be sent"}, 404)
            return
        self._ledger_changed()
        self._json({"ok": True})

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

    def _apply_reference(self, entry_id: str, body) -> tuple:
        return apply_reference(entry_id, body)

    def _handle_history_update(self):
        """Edit the user-owned fields of one print. Only `reference` for now.

        The caller's permission is checked at the route (`history.edit`, #185);
        the statistics feature is not needed to label a print."""
        entry_id = urllib.parse.unquote(self.path[len("/api/history/"):].split("?")[0])
        entry = get_history_entry(entry_id)
        if entry is None or (entry.get("printer_id") and not self._can_see_printer(entry["printer_id"])):
            self._json({"error": "No such print"}, 404)
            return
        try:
            body = json.loads(self._read_body() or b"{}")
        except Exception:
            self._json({"error": "Bad request"}, 400)
            return
        code, payload = self._apply_reference(entry_id, body)
        self._json(payload, code)

    def _visible_stats_rows(self, lo, hi, printer) -> list:
        """The rows behind the browser's stats/CSV routes, filtered in SQL by
        period and this session's printer visibility."""
        filters: dict = {"from_ts": lo, "to_ts": hi}
        visible = self._visible_history_printer_ids()
        if printer:
            if visible is not None and printer not in visible:
                return []
            filters["printer_id"] = printer
        elif visible is not None:
            filters["printer_ids"] = visible
        return query_history(**filters)

    @requires_feature("statistics")
    def _handle_stats(self):
        lo, hi, printer = self._stats_params()
        try:
            data = stats.compute_stats(
                self._visible_stats_rows(lo, hi, printer), lo, hi, printer)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
            return
        self._json(data)

    @requires_feature("statistics")
    def _handle_history_csv(self):
        lo, hi, printer = self._stats_params()
        try:
            data = stats.history_csv(
                self._visible_stats_rows(lo, hi, printer), lo, hi, printer)
        except ValueError as e:
            self._json({"error": str(e)}, 400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="spooler-history.csv"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _handle_history_export(self):
        """The history as the 2.x history.json (the documented downgrade path),
        limited to the printers this session may see."""
        history = load_history(printer_ids=self._visible_history_printer_ids())
        data = export.history_json(history).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="history.json"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    @requires_feature("print_snapshot")
    def _handle_snapshot(self):
        entry_id = urllib.parse.unquote(self.path[len("/api/snapshot/"):].split("?")[0])
        entry = get_history_entry(entry_id)
        visible = entry is not None and not (
            entry.get("printer_id") and not self._can_see_printer(entry["printer_id"]))
        path = snapshot_path(entry_id) if visible else None
        try:
            data = path.read_bytes() if path else None
        except OSError:
            data = None
        if data is None:
            self._json({"error": "No picture for that print"}, 404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.end_headers()
        self.wfile.write(data)
