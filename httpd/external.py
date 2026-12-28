"""Shared history helpers for the native browser and external API routers.

The API-token HTTP routes moved to httpd/ui_admin.py (#184 slice 4 group 4);
apply_reference and external_entry stay here so both typed routers and tests
keep one seam.
"""

from httpd import common as http_common
import prints
import stats
from features import is_enabled
from persistence import get_history_entry
from spoolman import get_spool_index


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
