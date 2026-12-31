"""
File-backed persistence: printers list, print history, filament utilities.
"""

import contextlib
import errno
import hashlib
import json
import logging
import re
import math
import os
import tempfile
import threading
import time
from pathlib import Path

try:
    import fcntl
except ImportError:          # Windows: use msvcrt for cross-process locks
    fcntl = None             # type: ignore[assignment]
try:
    import msvcrt            # type: ignore[import-not-found]
except ImportError:
    msvcrt = None            # type: ignore[assignment]

import store

log = logging.getLogger(__name__)


def ensure_private_dir(path: Path) -> None:
    """Create `path` and any missing parents owner-only (0700)."""
    missing = []
    current = path
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    for directory in reversed(missing):
        try:
            directory.mkdir(mode=0o700, exist_ok=True)
        except OSError as e:
            log.warning("[Persistence] Could not create private directory %s: %s", directory, e)
            raise
        _restrict_dir(directory)


def _restrict_dir(path: Path) -> None:
    try:
        os.chmod(path, 0o700)
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("[Persistence] Could not restrict directory %s: %s", path, e)


def restrict_private_file(path: Path) -> None:
    """Best-effort owner-only mode on an existing file, with a log on failure."""
    try:
        os.chmod(path, 0o600)
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning("[Persistence] Could not restrict file %s: %s", path, e)


def tighten_private_files(paths) -> None:
    """Tighten existing sensitive files on startup (missing files are ignored)."""
    for path in paths:
        restrict_private_file(Path(path))


def open_private(path: Path, *, append: bool = False):
    """Open a binary file for writing with owner-only permissions."""
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except (AttributeError, OSError) as e:
        log.warning("[Persistence] Could not restrict file %s: %s", path, e)
    return os.fdopen(fd, "ab" if append else "wb")


_DEFAULT_DATA_DIR = Path(__file__).parent
DATA_DIR = Path(os.getenv("DATA_DIR", _DEFAULT_DATA_DIR))
if DATA_DIR == _DEFAULT_DATA_DIR:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
else:
    ensure_private_dir(DATA_DIR)
PRINTERS_FILE = DATA_DIR / "printers.json"
HISTORY_FILE  = DATA_DIR / "history.json"
LEDGER_FILE   = DATA_DIR / "spoolman_ledger.json"
ACTIVE_FILE   = DATA_DIR / "active_prints.json"
STORE_FILE    = DATA_DIR / "spooler.db"
TRAY_MAP_FILE = DATA_DIR / "tray_map.json"
MANUAL_LINKS_FILE = DATA_DIR / "manual_links.json"
RAW_DIR       = DATA_DIR / "raw"

# The version, and what the footer's "what's new" shows. At the repo root so release
# tooling and either frontend read the same file.
CHANGELOG_FILE = Path(__file__).parent / "changelog.json"


def current_version() -> str:
    """The running version: changelog.json's first entry, or SPOOLER_VERSION when set.

    beta.yml builds a test image with SPOOLER_VERSION (2.5.0+beta.<sha>) so it does not
    pass for the release (#293). A release image leaves it empty.
    """
    marker = os.getenv("SPOOLER_VERSION", "").strip()
    if marker:
        return marker
    try:
        entries = json.loads(CHANGELOG_FILE.read_text())
        return entries[0]["version"]
    except Exception:
        return "unknown"


def version_channel() -> str | None:
    """The channel of a beta/dev test image ("beta" or "dev"), else None.

    beta.yml sets SPOOLER_VERSION=<changelog version>+<channel>.<short sha>.
    A release image leaves SPOOLER_VERSION unset, so this is None there.
    """
    marker = os.getenv("SPOOLER_VERSION", "").strip()
    if not marker:
        return None
    _, sep, meta = marker.partition("+")
    if not sep:
        return None
    channel, dot, _ = meta.partition(".")
    if not dot or channel not in ("beta", "dev"):
        return None
    return channel

# Set SPOOLER_DEBUG_RAW=1 to dump every raw printer message to RAW_DIR, one
# newline-delimited JSON file per printer. Used to collect real fixtures from
# a printer owner's hardware for tests/fixtures/ — never enabled by default,
# since messages may contain serial numbers or access codes.
DEBUG_RAW = os.getenv("SPOOLER_DEBUG_RAW", "").lower() in ("1", "true", "yes")
RAW_MAX_FILE_BYTES = 8 * 1024 * 1024
RAW_MAX_LINE_CHARS = 1_000_000
_RAW_LOCK = threading.Lock()


def _raw_filename(printer_id: str) -> str:
    """A safe flat file name for a printer id (no path separators or dots).
    An id that needed changing gets a short hash so distinct ids cannot
    collide after sanitizing."""
    raw_id = str(printer_id)
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", raw_id)[:64]
    if safe and safe == raw_id:
        name = safe
    else:
        digest = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:8]
        name = f"{safe or 'printer'}-{digest}"
    return f"{name}.ndjson"


def dump_raw_message(printer_id: str, source: str, raw,
                     direction: str = "") -> None:
    """Append one raw printer message to RAW_DIR/<safe printer id>.ndjson.

    No-op unless SPOOLER_DEBUG_RAW is set. Best-effort: never raises, so a
    debug-dump failure can't take down the printer connection it's attached to.
    Each file is capped and rotated to `.1` when full; an oversized single
    message is truncated with a visible marker."""
    if not DEBUG_RAW:
        return
    try:
        ensure_private_dir(RAW_DIR)
        _restrict_dir(RAW_DIR)
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        if len(text) > RAW_MAX_LINE_CHARS:
            text = f"{text[:RAW_MAX_LINE_CHARS]}…<truncated {len(text)} chars>"
        entry = {"ts": time.time(), "source": source, "raw": text}
        if direction:
            entry["direction"] = direction
        data = (json.dumps(entry) + "\n").encode("utf-8")
        path = RAW_DIR / _raw_filename(printer_id)
        with _RAW_LOCK:
            try:
                restrict_private_file(path)
                full = path.stat().st_size + len(data) > RAW_MAX_FILE_BYTES
            except FileNotFoundError:
                full = False
            if full:
                backup = path.with_name(path.name + ".1")
                restrict_private_file(backup)
                os.replace(path, backup)
            with open_private(path, append=True) as f:
                f.write(data)
    except Exception as e:
        log.warning("[Persistence] Could not write raw debug dump: %s", e)

FILAMENT_DENSITY    = 1.24   # g/cm³ for 1.75 mm PLA (default)
FILAMENT_RADIUS_CM  = 0.175 / 2  # 1.75 mm → cm

HISTORY_MAX_ENTRIES = 1000

# One lock per data file, so concurrent writers (printer tasks finishing around
# the same time, browser commands triggering saves) serialize instead of
# racing on the same temp file or interleaving a read-modify-write cycle.
# Locks are fixed module-level objects (not a dynamically-keyed dict) since
# the set of files is fixed and known up front — avoids any question of two
# threads momentarily creating two different Lock instances for the same key.
_PRINTERS_LOCK = threading.Lock()
_HISTORY_LOCK  = threading.Lock()
_TRAY_MAP_LOCK = threading.Lock()
_MANUAL_LINKS_LOCK = threading.Lock()
_instance_lock_fd: int | None = None
_instance_lock_held: bool | None = None


def _restrict_lock_file(fd: int) -> None:
    """Best-effort 0600 on a lock file; fchmod is Unix-only."""
    try:
        os.fchmod(fd, 0o600)
    except (AttributeError, OSError):
        pass


def _acquire_os_lock(fd: int, *, blocking: bool) -> bool | None:
    """Take an exclusive lock on an open descriptor.

    True: held by us. False: held by someone else. None: no cross-process
    locking available (for example an OS refusing locks on a network share);
    the caller still holds its in-process lock.
    """
    if fcntl is not None:
        flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
        try:
            fcntl.flock(fd, flags)
            return True
        except BlockingIOError:
            return False
        except OSError as e:
            log.warning("[Persistence] Could not take a cross-process file lock (%s); "
                        "continuing with in-process locking only", e)
            return None
    if msvcrt is not None:
        while True:
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return True
            except OSError as e:
                busy = (e.errno in (errno.EACCES, errno.EDEADLK)
                        or getattr(e, "winerror", None) in (33, 36))
                if busy and blocking:
                    time.sleep(0.05)
                    continue
                if busy:
                    return False
                log.warning("[Persistence] Could not take a cross-process file lock (%s); "
                            "continuing with in-process locking only", e)
                return None
    return None


def _release_os_lock(fd: int, held: bool | None) -> None:
    if held is not True:
        return
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError as e:
            log.debug("[Persistence] Could not release a file lock: %s", e)
    elif msvcrt is not None:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError as e:
            log.debug("[Persistence] Could not release a file lock: %s", e)


@contextlib.contextmanager
def file_lock(path: Path):
    """Exclusive cross-process lock for one data file (threads too).

    The lock is taken on a sibling `.lock` file, released automatically if the
    process dies. Where the OS refuses a file lock, a warning is logged and
    the in-process locks still apply.
    """
    lock_path = path.with_name(path.name + ".lock") if path.suffix != ".lock" else path
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    held: bool | None = None
    try:
        _restrict_lock_file(fd)
        held = _acquire_os_lock(fd, blocking=True)
        yield
    finally:
        try:
            _release_os_lock(fd, held)
        finally:
            os.close(fd)


def instance_lock_path() -> Path:
    return DATA_DIR / ".spooler.lock"


def _chown_best_effort(path: Path, owner: tuple[int, int], *, watch: Path | None = None) -> bool:
    """Give a file an owner when running as root; skip if it matches, warn on failure."""
    if not hasattr(os, "chown"):
        return True
    try:
        st = path.stat()
    except OSError:
        st = None
    if st is not None and (st.st_uid, st.st_gid) == owner:
        return True
    try:
        os.chown(path, owner[0], owner[1])
        return True
    except OSError as e:
        log.warning("[Persistence] Could not set the owner of %s to %s:%s (%s); "
                    "continuing anyway. Check the data folder owner or run Spooler as that user.",
                    watch or path, owner[0], owner[1], e)
        return False


def _match_data_dir_owner(path: Path) -> None:
    """When root creates a lock in the data folder, give it the folder's owner/group."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0 or not hasattr(os, "chown"):
        return
    st = path.parent.stat()
    _chown_best_effort(path, (st.st_uid, st.st_gid))


def try_acquire_instance_lock() -> bool:
    """Take the one-instance lock for this DATA_DIR, without waiting. The
    descriptor stays open for the process lifetime, so the kernel releases it
    if the process crashes."""
    global _instance_lock_fd, _instance_lock_held
    if _instance_lock_fd is not None:
        return True
    path = instance_lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    created = False
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        created = True
    except FileExistsError:
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        _restrict_lock_file(fd)
        if created:
            _match_data_dir_owner(path)
        held = _acquire_os_lock(fd, blocking=False)
        if held is False:
            os.close(fd)
            return False
    except BaseException:
        os.close(fd)
        if created:
            try:
                path.unlink()
            except OSError:
                pass
        raise
    _instance_lock_fd = fd
    _instance_lock_held = held
    return True


def acquire_instance_lock(on_wait=None) -> None:
    """Wait until this process owns DATA_DIR's instance lock. A rolling
    deployment's new process waits here while the old one shuts down, then
    takes over before touching printers or files."""
    waited = False
    while True:
        if try_acquire_instance_lock():
            return
        if not waited and on_wait is not None:
            on_wait()
        waited = True
        time.sleep(0.2)


def release_instance_lock() -> None:
    global _instance_lock_fd, _instance_lock_held
    fd, held = _instance_lock_fd, _instance_lock_held
    _instance_lock_fd = _instance_lock_held = None
    if fd is None:
        return
    try:
        _release_os_lock(fd, held)
    finally:
        os.close(fd)


def filament_mm_to_grams(mm: float, density: float = FILAMENT_DENSITY) -> float:
    vol_cm3 = math.pi * FILAMENT_RADIUS_CM ** 2 * (mm / 10)
    return round(vol_cm3 * density, 1)


log = logging.getLogger(__name__)


def _atomic_write(path: Path, text: "str | bytes", mode: int | None = None,
                  owner: tuple[int, int] | None = None) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb" if isinstance(text, (bytes, bytearray)) else "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if owner is not None:
            _chown_best_effort(Path(tmp_name), owner, watch=path)
        os.replace(tmp_name, path)
        if mode is not None:
            os.chmod(path, mode)
        log.debug("[Persistence] %s (%d bytes)", path.name,
                  len(text.encode() if isinstance(text, str) else text))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def save_printers(printers: dict, removed=()) -> None:
    data = [
        {
            "id":           p.id,
            "ip":           p.ip,
            "name":         p.name,
            "printer_type": p.printer_type,
            "access_code":  p.access_code,
            "auto_light":   bool(getattr(p, "auto_light", False)),
        }
        for p in printers.values()
    ]
    removed_ids = set(removed)
    with _PRINTERS_LOCK:
        # A saved printer that never entered state.printers (its plugin/driver
        # is not installed, failed to load or its factory failed) keeps its
        # config unless the user explicitly removed it.
        current_ids = {entry["id"] for entry in data}
        for entry in load_printers():
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            if entry["id"] in current_ids or entry["id"] in removed_ids:
                continue
            data.append(entry)
        _atomic_write(PRINTERS_FILE, json.dumps(data, indent=2), mode=0o600)  # contains access_code


def load_printers() -> list:
    if not PRINTERS_FILE.exists():
        return []
    try:
        entries = json.loads(PRINTERS_FILE.read_text())
    except Exception:
        return []
    # Saved before printer_type was written (2026-06-13): the old format was CC1-only.
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict) and not entry.get("printer_type"):
                entry["printer_type"] = "cc1"
    return entries


_cached_store: store.Store | None = None
_cached_store_key: tuple | None = None


def get_store() -> store.Store:
    """The Store for the current data paths.

    Cached per (paths, cap) so one process/test keeps one open step; the tests
    patch these module constants, which builds a fresh object for the next test.
    """
    global _cached_store, _cached_store_key
    key = (STORE_FILE, HISTORY_FILE, LEDGER_FILE, ACTIVE_FILE, HISTORY_MAX_ENTRIES)
    if _cached_store is None or _cached_store_key != key:
        _cached_store = store.Store(*key)
        _cached_store_key = key
    return _cached_store


def open_store() -> None:
    """Startup step: create/migrate the schema and run the one-time imports."""
    get_store().open()


def load_history(printer_ids: set[str] | None = None) -> list:
    """The finished prints, oldest first, from the SQLite store."""
    return get_store().load_history(printer_ids)


def history_printer_ids() -> set:
    """The printer ids that appear in finished history (for visibility)."""
    return get_store().history_printer_ids()


def recent_history(limit: int) -> list:
    """The newest `limit` finished prints, newest first."""
    return get_store().recent_history(limit)


def get_history_entry(entry_id: str) -> dict | None:
    """One finished print by id, or None."""
    return get_store().get_history_entry(entry_id)


def query_history(**filters) -> list:
    """Finished prints matching the store's query filters (see Store.query)."""
    return get_store().query(**filters)


def query_history_page(**filters) -> tuple[list, int]:
    """One page of query_history and the total matches (see Store.query_page)."""
    return get_store().query_page(**filters)


def load_tray_map() -> dict:
    try:
        return json.loads(TRAY_MAP_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_tray_map(tray_map: dict) -> None:
    with _TRAY_MAP_LOCK:
        _atomic_write(TRAY_MAP_FILE, json.dumps(tray_map, indent=2))


def load_manual_links() -> dict:
    try:
        data = json.loads(MANUAL_LINKS_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_manual_links(manual_links: dict) -> None:
    with _MANUAL_LINKS_LOCK:
        _atomic_write(MANUAL_LINKS_FILE, json.dumps(manual_links, indent=2))


def append_history(entry: dict, ledger_entries: list | None = None) -> None:
    # The store trims to HISTORY_MAX_ENTRIES in the same transaction and hands
    # back what fell off, so their pictures can go with them. Ledger entries
    # ride in that transaction too: a print never lands without its deduction.
    with _HISTORY_LOCK:
        dropped = get_store().append_history(entry, ledger_entries)
    delete_snapshots([e.get("id") for e in dropped if e.get("snapshot")])


def attach_deductions(print_id: str, spools: list, ledger_entries: list) -> bool:
    """Attach a print's spools and write its deductions in one transaction.
    False if the history entry is gone; the deductions are still written."""
    with _HISTORY_LOCK:
        return get_store().attach_deductions(print_id, spools, ledger_entries)


def update_history_entry(entry_id: str, fields: dict) -> bool:
    """Merge `fields` into the history entry with this id. False if it's gone
    (e.g. trimmed in the meantime)."""
    with _HISTORY_LOCK:
        return get_store().update_history_entry(entry_id, fields)


def labels_repaired() -> bool:
    """Whether the one-time print label repair (#240 step 3) completed a pass."""
    return get_store().labels_repaired()


def mark_labels_repaired() -> None:
    """Record that the label repair reached the end, so it does not run again."""
    get_store().mark_labels_repaired()


def backup_store(dest_path: Path) -> None:
    """A consistent copy of the store, for a step that rewrites history in place.

    VACUUM INTO, like a backup: one clean file with no WAL beside it, taken
    under the store lock so no write slips in between. Refuses an existing
    target (SQLite's rule); raises if the copy cannot be made."""
    store.backup_to(get_store().db_path, dest_path)


# ── the running print ───────────────────────────────────────────────────────

def save_running(printer_id: str, data: dict) -> None:
    get_store().save_running(printer_id, data)


def load_running(printer_id: str) -> dict | None:
    return get_store().load_running(printer_id)


def load_running_by_id(print_id: str) -> tuple[str, dict] | None:
    return get_store().load_running_by_id(print_id)


def clear_running(printer_id: str, print_id: str) -> None:
    get_store().clear_running(printer_id, print_id)


def import_active() -> int:
    """One-time 2.x upgrade step: copy active_prints.json into running rows."""
    return get_store().import_active()


# ── the filament ledger ─────────────────────────────────────────────────────

def add_ledger_entry(entry: dict) -> bool:
    return get_store().add_ledger_entry(entry)


def save_ledger_entry(entry: dict) -> None:
    get_store().save_ledger_entry(entry)


def replace_ledger_entry(old: dict, new: dict) -> None:
    get_store().replace_ledger_entry(old, new)


def get_ledger_entry(entry_id: str) -> dict | None:
    return get_store().get_ledger(entry_id)


def all_ledger_entries() -> list:
    return get_store().all_ledger()


def ledger_for_job(job_id: str) -> list:
    return get_store().ledger_for_job(job_id)


def due_ledger_entries(now: float) -> list:
    return get_store().due_ledger(now)


def delete_ledger_entries(entry_ids: list) -> int:
    return get_store().delete_ledger_entries(entry_ids)


# ── Print snapshots (one picture per finished print, T13) ────────────────────

_SNAPSHOT_ID = re.compile(r"^[0-9a-f]{32}$")


def snapshot_dir() -> Path:
    return DATA_DIR / "snapshots"


def snapshot_path(entry_id: str) -> Path | None:
    """Where this entry's picture lives, or None if the id isn't a plain
    32-hex history id (never lets a request name an arbitrary path)."""
    if not isinstance(entry_id, str) or not _SNAPSHOT_ID.match(entry_id):
        return None
    return snapshot_dir() / f"{entry_id}.jpg"


def save_snapshot(entry_id: str, jpeg: bytes) -> bool:
    path = snapshot_path(entry_id)
    if path is None or not jpeg:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, jpeg)
    return True


def delete_snapshots(entry_ids) -> None:
    for entry_id in entry_ids:
        path = snapshot_path(entry_id) if entry_id else None
        if path is not None:
            path.unlink(missing_ok=True)


def cleanup_orphan_snapshots() -> int:
    """Remove pictures whose history entry no longer exists (startup)."""
    folder = snapshot_dir()
    if not folder.is_dir():
        return 0
    keep = {e.get("id") for e in load_history()}
    removed = 0
    for f in folder.iterdir():
        if f.suffix == ".jpg" and f.stem not in keep:
            f.unlink(missing_ok=True)
            removed += 1
        elif f.suffix != ".jpg":
            f.unlink(missing_ok=True)   # leftover temp files
            removed += 1
    return removed


def migrate_history_ids() -> None:
    """One-time startup migration: backfill a uuid4 "id" on any history entry
    that predates it. The JSON import already does this for history.json, so on
    a normal start this only catches a hand-edited store and is a no-op.

    The old mechanism rewrote history.json under _HISTORY_LOCK; now the store
    owns the rows and serializes them itself. Kept as a named startup step so
    the call order in server.py stays readable.
    """
    with _HISTORY_LOCK:
        get_store().backfill_ids()
