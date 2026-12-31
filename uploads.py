"""
File upload helpers: filename/extension validation, streaming request bodies
to disk (never the whole file in memory), housekeeping of the temp directory,
and a streaming multipart/form-data sender for protocols that need one.

The standard-library-only helpers live in ``spooler_plugin.uploads`` so driver
plugins can use the same wire code without importing core modules.
"""

import asyncio
import logging
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from persistence import DATA_DIR, ensure_private_dir, open_private
import plugins.checks as plugin_checks
import state
from starlette.requests import ClientDisconnect
from spooler_plugin.uploads import (
    ALLOWED_EXTENSIONS,
    CC1_UPLOAD_CHUNK,
    CC2_UPLOAD_CHUNK,
    CHUNK,
    MAX_NAME_LEN,
    READ_BACK_DEADLINE_S,
    UploadError,
    file_md5,
    forward_timeout,
    max_upload_bytes,
    post_multipart_chunked,
    post_multipart_file,
    put_file,
    put_file_chunked,
    sanitize_filename,
)

log = logging.getLogger(__name__)

UPLOAD_DIR = DATA_DIR / "uploads"
STALE_AFTER_S = 24 * 3600


def save_stream(rfile, length: int, filename: str, max_bytes: int | None = None) -> Path:
    """Copy exactly `length` bytes from rfile into UPLOAD_DIR in chunks.
    Returns the saved path. The partial file is removed on any failure."""
    limit = max_bytes if max_bytes is not None else max_upload_bytes()
    if length <= 0:
        raise UploadError("Empty upload.")
    if length > limit:
        raise UploadError(f"File too large (limit {limit // (1024 * 1024)} MB).")
    ensure_private_dir(UPLOAD_DIR)
    dest = UPLOAD_DIR / f"{uuid.uuid4().hex}-{filename}"
    remaining = length
    try:
        with open_private(dest) as f:
            while remaining > 0:
                chunk = rfile.read(min(CHUNK, remaining))
                if not chunk:
                    raise UploadError("Upload interrupted.")
                f.write(chunk)
                remaining -= len(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return dest


async def save_stream_async(stream, length: int, filename: str,
                            max_bytes: int | None = None) -> Path:
    """Copy exactly `length` bytes from an async request body stream to disk.

    The ASGI counterpart of save_stream: uploads stay raw-body streams to disk
    (#184), never buffered in memory. The same length checks and partial-file
    cleanup apply.
    """
    limit = max_bytes if max_bytes is not None else max_upload_bytes()
    if length <= 0:
        raise UploadError("Empty upload.")
    if length > limit:
        raise UploadError(f"File too large (limit {limit // (1024 * 1024)} MB).")
    await asyncio.to_thread(ensure_private_dir, UPLOAD_DIR)
    dest = UPLOAD_DIR / f"{uuid.uuid4().hex}-{filename}"
    f = await asyncio.to_thread(open_private, dest)
    remaining = length
    try:
        try:
            async for chunk in stream:
                if not chunk or remaining <= 0:
                    continue
                piece = bytes(chunk[:remaining])
                await asyncio.to_thread(f.write, piece)
                remaining -= len(piece)
                if remaining <= 0:
                    break
        except ClientDisconnect as e:
            raise UploadError("Upload interrupted.") from e
        if remaining > 0:
            raise UploadError("Upload interrupted.")
    except BaseException:
        await asyncio.to_thread(f.close)
        await asyncio.to_thread(dest.unlink, missing_ok=True)
        raise
    await asyncio.to_thread(f.close)
    return dest


def remove_stale_uploads(max_age_s: int = STALE_AFTER_S) -> int:
    if not UPLOAD_DIR.is_dir():
        return 0
    ensure_private_dir(UPLOAD_DIR)
    cutoff = time.time() - max_age_s
    removed = 0
    for p in UPLOAD_DIR.iterdir():
        try:
            if p.is_file():
                from persistence import restrict_private_file
                restrict_private_file(p)
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    removed += 1
        except OSError:
            pass
    return removed


async def cleanup_loop() -> None:
    """Periodically remove upload leftovers older than STALE_AFTER_S (startup
    also cleans once, so a malformed request can't fill the disk over time)."""
    while True:
        await asyncio.sleep(3600)
        try:
            removed = await asyncio.to_thread(remove_stale_uploads)
        except Exception as e:
            log.warning("[Uploads] Stale upload cleanup failed: %s", e)
            continue
        if removed:
            log.info(f"[Uploads] Removed {removed} stale upload file(s)")


def get_file_from_cc2(host: str, port: int, filename: str, token: str, dest: Path,
                      timeout: float = 10.0, max_bytes: int | None = None,
                      deadline: float = READ_BACK_DEADLINE_S) -> int:
    """Core entry point for the public CC2 read-back helper.

    Kept as a thin wrapper so monkeypatching ``uploads.max_upload_bytes`` (as
    tests and callers did before the helper moved into ``spooler_plugin``)
    still applies the same limit."""
    from spooler_plugin.uploads import get_file_from_cc2 as _get_file_from_cc2
    limit = max_bytes if max_bytes is not None else max_upload_bytes()
    return _get_file_from_cc2(host, port, filename, token, dest,
                              timeout=timeout, max_bytes=limit, deadline=deadline)


def refusal(printer, start_after: bool) -> tuple[int, str] | None:
    """Why a file can't be sent to this printer right now, as (status, message),
    or None when it can. One check for every way a file reaches a printer
    directly: the printer card and a slicer's Moonraker key (#145)."""
    if not printer.supports_upload:
        return 400, printer.upload_unsupported_reason
    if not printer.connected:
        return 409, "Printer is offline"
    if start_after and printer.to_dict().get("state") not in ("idle", "complete", "cancelled"):
        return 409, "Printer is busy; upload without starting the print."
    return None


_active_lock = threading.Lock()
_active: set[str] = set()          # printer ids with an upload in flight


@contextmanager
def reserved(printer_id: str) -> Iterator[bool]:
    """One upload to a printer at a time, whichever way it comes (the printer
    card, a slicer's Moonraker key). Yields False when another is in flight;
    the reservation ends with the block."""
    with _active_lock:
        got = printer_id not in _active
        if got:
            _active.add(printer_id)
    try:
        yield got
    finally:
        if got:
            with _active_lock:
                _active.discard(printer_id)


def send(printer, local_path: Path, name: str, start: bool, owner: str | None, loop, *,
         via: str | None = None, source: str = "upload", job_id: str | None = None,
         print_id: str | None = None, permissions: set[str] | frozenset[str]) -> bool:
    """Upload a file to the printer on the event loop, and start it when
    `start`. A started print is attributed to `owner` (and `via`, the API key's
    name, when one sent it) in the history; a send that does not start
    (refused, failed, timed out or raised) clears that again, so the next print
    on the printer is never taken for this one's."""
    if start:
        reason = plugin_checks.check_print_start_sync(
            loop, printer_id=printer.id, source=source, job_id=job_id,
            print_id=print_id, permissions=permissions)
        if reason is not None:
            raise plugin_checks.PrintStartBlocked(reason)
        # sent directly, not a queue job
        if via is not None:
            printer.set_pending_print(owner=owner, via=via)
        else:
            printer.set_pending_print(owner=owner)
    ok = False
    fut = asyncio.run_coroutine_threadsafe(printer.upload_file(local_path, name, start), loop)
    try:
        ok = bool(fut.result(timeout=forward_timeout(local_path.stat().st_size) + 30))
        if ok and not start:
            # The printer has a new file on it: a print planned there (#313) can no
            # longer count on the plate it was planned for.
            state.publish("file_sent", printer_id=printer.id, data={"filename": name})
        return ok
    except TimeoutError:
        fut.cancel()
        raise
    finally:
        if start and not ok:
            printer.clear_pending_print()


def on_file_uploaded(printer_id: str, local_path: Path, filename: str) -> None:
    """Hook called after the file is safely on disk and before it is sent to
    the printer. Parses the g-code metadata while Spooler can still see the
    file: the planned-filament figure is read back by filename once the print
    starts, and a file forwarded straight to the printer is never looked at
    again. A parse failure must not fail the upload."""
    try:
        import gcode
        gcode.meta_for_file(local_path, filename)
    except Exception as e:
        log.warning(f"[Upload] g-code metadata skipped ({e})")


__all__ = [
    "ALLOWED_EXTENSIONS", "CC1_UPLOAD_CHUNK", "CC2_UPLOAD_CHUNK", "CHUNK",
    "MAX_NAME_LEN", "READ_BACK_DEADLINE_S", "STALE_AFTER_S", "UPLOAD_DIR",
    "UploadError", "cleanup_loop", "file_md5", "forward_timeout", "get_file_from_cc2",
    "max_upload_bytes", "on_file_uploaded", "post_multipart_chunked",
    "post_multipart_file", "put_file", "put_file_chunked", "refusal",
    "remove_stale_uploads", "reserved", "sanitize_filename", "save_stream",
    "save_stream_async", "send",
]
