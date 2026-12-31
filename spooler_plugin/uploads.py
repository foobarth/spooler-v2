"""Standard-library upload helpers for driver plugins.

These helpers stream files from disk over HTTP: multipart uploads for the
Centauri Carbon printers, raw ``PUT`` uploads for Moonraker/PrusaLink, and
read-back from a Centauri Carbon 2. They have no Spooler imports, so a plugin
can use the same proven wire code as the bundled drivers.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import time
import urllib.parse
import uuid
from pathlib import Path

from .http import ResponseTooLarge, read_bounded

CHUNK = 256 * 1024
# The Centauri Carbon resets the connection on a single multipart POST of a few MB
# (8.5 MB, 29.11.2026); 1 MB pieces go through.
CC1_UPLOAD_CHUNK = 1024 * 1024
CC2_UPLOAD_CHUNK = 1024 * 1024  # Elegoo's SDK sends at most 1 MB per request
MAX_NAME_LEN = 100
ALLOWED_EXTENSIONS = {".gcode", ".gco", ".bgcode"}
# A read back is a convenience; a print start waits behind it (#156).
READ_BACK_DEADLINE_S = 60.0
MAX_RESPONSE_BYTES = 1024 * 1024


class UploadError(Exception):
    """Raised with a human-readable message that is safe to show in the UI."""


def max_upload_bytes() -> int:
    try:
        mb = float(os.getenv("SPOOLER_MAX_UPLOAD_MB", "500"))
    except ValueError:
        mb = 500.0
    return int(max(mb, 1) * 1024 * 1024)


def valid_thumbnail_name(name: object) -> bool:
    """A thumbnail name that cannot traverse paths or carry control chars."""
    return (isinstance(name, str) and bool(name) and len(name) <= 255
            and "/" not in name and "\\" not in name and ".." not in name
            and not any(ord(ch) < 32 or ord(ch) == 127 for ch in name))


def sanitize_filename(name: str) -> str:
    """Strip any path, control characters and shell-ish punctuation; keep
    letters (incl. æøå), digits, space and ._-()+ . Raises UploadError if
    nothing usable is left or the extension isn't allowed."""
    name = (name or "").replace("\\", "/").split("/")[-1]
    name = "".join(c for c in name if c.isprintable())
    name = re.sub(r"[^\w .\-()+]", "_", name, flags=re.UNICODE).strip(" .")
    if not name:
        raise UploadError("Invalid file name.")
    stem, dot, ext = name.rpartition(".")
    if not dot or f".{ext.lower()}" not in ALLOWED_EXTENSIONS:
        raise UploadError(
            "Unsupported file type. Allowed: " + ", ".join(sorted(ALLOWED_EXTENSIONS)) + "."
        )
    if len(name) > MAX_NAME_LEN:
        keep = MAX_NAME_LEN - len(ext) - 1
        name = f"{stem[:keep]}.{ext}"
    return name


def file_md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def forward_timeout(size: int) -> float:
    """Seconds allowed for the printer-side transfer: 60 s base plus 1 s per
    MB (assumes >= 1 MB/s, conservative for Wi-Fi printers)."""
    return 60.0 + size / (1024 * 1024)


def post_multipart_file(host: str, port: int, path: str, fields: dict, file_field: str,
                        filename: str, local_path: Path, headers: dict | None = None,
                        timeout: float = 60.0, offset: int = 0,
                        length: int | None = None) -> tuple[int, bytes]:
    """POST multipart/form-data, streaming the file (or `length` bytes of it
    from `offset`) from disk. `fields` are sent before the file part.
    Returns (status, response body)."""
    boundary = uuid.uuid4().hex
    head = b""
    for k, v in fields.items():
        head += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n").encode()
    safe_name = filename.replace('"', "_")
    head += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; "
             f"filename=\"{safe_name}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    size = local_path.stat().st_size - offset if length is None else length
    hdrs = {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(head) + size + len(tail)),
        **(headers or {}),
    }
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.putrequest("POST", path)
        for k, v in hdrs.items():
            conn.putheader(k, v)
        conn.endheaders()
        conn.send(head)
        with open(local_path, "rb") as f:
            f.seek(offset)
            left = size
            while left > 0:
                chunk = f.read(min(CHUNK, left))
                if not chunk:
                    break
                conn.send(chunk)
                left -= len(chunk)
        conn.send(tail)
        resp = conn.getresponse()
        try:
            body = read_bounded(resp, MAX_RESPONSE_BYTES, timeout=timeout)
        except (ResponseTooLarge, TimeoutError, OSError) as e:
            raise UploadError(f"Could not read the printer's reply: {e}") from e
        return resp.status, body
    finally:
        conn.close()


def post_multipart_chunked(host: str, port: int, path: str, local_path: Path, remote_name: str,
                           chunk_size: int = CC1_UPLOAD_CHUNK, timeout: float = 60.0) -> None:
    """Upload to a Centauri Carbon (SDCP v3) the way it takes big files: one
    multipart POST per <= 1 MB piece, each with the whole file's S-File-MD5,
    TotalSize and a shared Uuid, and the piece's Offset. A file of a few MB
    sent as one piece makes the printer reset the connection. Each reply is
    JSON like {"code": "000000", "success": true}; raises UploadError if a
    piece is refused."""
    size = local_path.stat().st_size
    if size <= 0:
        raise UploadError("Empty upload.")
    md5 = file_md5(local_path)
    upload_id = uuid.uuid4().hex
    for offset in range(0, size, chunk_size):
        length = min(chunk_size, size - offset)
        fields = {"S-File-MD5": md5, "Check": 1, "Offset": offset, "Uuid": upload_id, "TotalSize": size}
        status, body = post_multipart_file(host, port, path, fields, "File", remote_name, local_path,
                                           timeout=timeout, offset=offset, length=length)
        text = body.decode("utf-8", errors="replace")[:300]
        if status != 200:
            raise UploadError(f"Printer rejected the upload (HTTP {status}): {text}")
        try:
            reply = json.loads(body)
        except ValueError:
            reply = None
        if isinstance(reply, dict) and reply.get("success") is False:
            raise UploadError(f"Printer rejected the upload at {offset} of {size} bytes: {text}")


def put_file(host: str, port: int, path: str, local_path: Path, headers: dict | None = None,
             timeout: float = 60.0) -> tuple[int, bytes]:
    """PUT the raw file body, streamed from disk."""
    size = local_path.stat().st_size
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.putrequest("PUT", path)
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Content-Length", str(size))
        for k, v in (headers or {}).items():
            conn.putheader(k, v)
        conn.endheaders()
        with open(local_path, "rb") as f:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                conn.send(chunk)
        resp = conn.getresponse()
        try:
            body = read_bounded(resp, MAX_RESPONSE_BYTES, timeout=timeout)
        except (ResponseTooLarge, TimeoutError, OSError) as e:
            raise UploadError(f"Could not read the printer's reply: {e}") from e
        return resp.status, body
    finally:
        conn.close()


def put_file_chunked(host: str, port: int, path: str, local_path: Path, remote_name: str,
                     token: str, chunk_size: int = CC2_UPLOAD_CHUNK,
                     timeout: float = 60.0) -> dict:
    """Upload to the Centauri Carbon 2 the way Elegoo's elegoo-link SDK does:
    PUT(s) to /upload with a Content-Range, X-File-Name, X-File-MD5 and X-Token
    header over one kept-alive connection, each reply JSON like
    {"error_code": 0, "offset": N}. With the default chunk_size it sends the file
    in <= 1 MB chunks; pass a chunk_size >= the file size to send the whole file
    in one PUT (what the CC2 driver does, because firmware 02.02.00.03 rejects a
    continuation chunk). Returns the last reply; raises UploadError if the printer
    reports a non-zero error_code or a non-200 status."""
    size = local_path.stat().st_size
    if size <= 0:
        raise UploadError("Empty upload.")
    md5 = file_md5(local_path)
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    last: dict = {}
    try:
        with open(local_path, "rb") as f:
            offset = 0
            while offset < size:
                data = f.read(min(chunk_size, size - offset))
                if not data:
                    raise UploadError("Upload interrupted (file changed while sending).")
                end = offset + len(data) - 1
                conn.request("PUT", path, body=data, headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(len(data)),
                    "Content-Range": f"bytes {offset}-{end}/{size}",
                    "X-File-Name": remote_name,
                    "X-File-MD5": md5,
                    "X-Token": token,
                    "User-Agent": "ElegooLink/1.3.6",
                })
                resp = conn.getresponse()
                try:
                    body = read_bounded(resp, MAX_RESPONSE_BYTES, timeout=timeout)
                except (ResponseTooLarge, TimeoutError, OSError) as e:
                    raise UploadError(f"Could not read the printer's reply: {e}") from e
                text = body.decode("utf-8", errors="replace")[:300]
                if resp.status != 200:
                    raise UploadError(f"Printer rejected the upload (HTTP {resp.status}): {text}")
                try:
                    last = json.loads(body)
                except ValueError:
                    raise UploadError(f"Unexpected reply from the printer: {text}")
                code = last.get("error_code", 0)
                if code not in (0, None):
                    raise UploadError(f"Printer rejected the upload (error {code}).")
                offset += len(data)
        return last
    finally:
        conn.close()


def get_file_from_cc2(host: str, port: int, filename: str, token: str, dest: Path,
                      timeout: float = 10.0, max_bytes: int | None = None,
                      deadline: float = READ_BACK_DEADLINE_S) -> int:
    """Read a file back from a Centauri Carbon 2 (#156) into `dest`; returns its size.

    Verified on a real CC2 (stock 02.01.01.13), from the firmware's
    HTTPServer::handle_file_download: GET /download with `file_name` and
    `X-Token` as query parameters, answered with a chunked body and a
    Content-Length. A wrong token, a missing file or a printer that is busy
    get no answer at all, so `timeout` is short and silence is the error.
    `timeout` covers each read; `deadline` the whole file, so a start that
    waits behind a read back never waits for long. Nothing is left at `dest`
    unless the whole file arrived."""
    limit = max_bytes if max_bytes is not None else max_upload_bytes()
    query = urllib.parse.urlencode({"file_name": filename, "X-Token": token})
    part = dest.with_name(dest.name + ".part")
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    give_up = time.monotonic() + deadline
    try:
        try:
            conn.request("GET", f"/download?{query}")
            resp = conn.getresponse()
        except TimeoutError as e:
            raise UploadError("The printer did not answer (busy, a wrong access code or no such file).") from e
        if resp.status != 200:
            raise UploadError(f"The printer refused to send the file (HTTP {resp.status}).")
        expected = resp.getheader("Content-Length")
        if expected and expected.isdigit() and int(expected) > limit:
            raise UploadError("The file is too large to read back.")
        n = 0
        with open(part, "wb") as f:
            while chunk := resp.read(CHUNK):
                n += len(chunk)
                if n > limit:
                    raise UploadError("The file is too large to read back.")
                if time.monotonic() > give_up:
                    raise UploadError(f"Reading the file back took too long (over {deadline:g} s).")
                f.write(chunk)
        if expected and expected.isdigit() and n != int(expected):
            raise UploadError(f"The file arrived incomplete ({n} of {expected} bytes).")
        part.replace(dest)
        return n
    except (OSError, http.client.HTTPException) as e:
        # HTTPException covers a line that drops mid-file (IncompleteRead).
        raise UploadError(f"Could not read the file from the printer: {e!r}") from e
    finally:
        conn.close()
        part.unlink(missing_ok=True)
