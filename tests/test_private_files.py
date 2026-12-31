"""Credential-bearing files are private to the Spooler user and written atomically."""

import io
import stat

import auth
import persistence
from notify import push
from push_keys import PUSH_ENDPOINT, PUSH_KEYS
import slicer_upload
import uploads


def _mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_push_files_are_private():
    push.add_subscription({"endpoint": PUSH_ENDPOINT, "keys": PUSH_KEYS},
                          owner="boss", device="Phone")
    assert _mode(push.PUSH_SUBS_FILE) == 0o600
    push.save_notif_settings({"finished": {"enabled": True}})
    assert _mode(push.NOTIF_SETTINGS_FILE) == 0o600
    push.save_user_event_choices("boss", {"finished": True})
    assert _mode(push.NOTIF_PREFS_FILE) == 0o600


def test_raw_debug_dumps_are_private_and_stay_in_the_raw_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(persistence, "DEBUG_RAW", True)
    monkeypatch.setattr(persistence, "RAW_DIR", tmp_path / "raw")
    persistence.dump_raw_message("p1", "sdcp", b"{}")
    assert _mode(persistence.RAW_DIR) == 0o700
    files = list(persistence.RAW_DIR.iterdir())
    assert len(files) == 1 and files[0].parent == persistence.RAW_DIR
    assert _mode(files[0]) == 0o600
    assert files[0].name == "p1.ndjson"


def test_upload_files_and_dir_are_private():
    p = uploads.save_stream(io.BytesIO(b"data"), 4, "a.gcode", max_bytes=10)
    assert _mode(p) == 0o600
    assert _mode(uploads.UPLOAD_DIR) == 0o700


async def test_async_upload_file_is_private():
    async def stream():
        yield b"data"

    p = await uploads.save_stream_async(stream(), 4, "a.gcode", max_bytes=10)
    assert _mode(p) == 0o600


def test_slicer_part_file_is_private(tmp_path):
    body = (b"--b\r\nContent-Disposition: form-data; name=\"file\"; "
            b"filename=\"a.gcode\"\r\n\r\nG1 X1\r\n--b--\r\n")
    src = tmp_path / "body"
    src.write_bytes(body)
    _fields, found = slicer_upload.split_multipart(src, b"b", tmp_path / "out")
    assert found is not None and _mode(found[1]) == 0o600


def test_store_database_files_are_private(tmp_path):
    import store
    persistence.append_history({"id": "a" * 32, "filename": "a.gcode"})
    assert _mode(persistence.STORE_FILE) == 0o600
    for suffix in ("-wal", "-shm"):
        path = persistence.STORE_FILE.with_name(persistence.STORE_FILE.name + suffix)
        if path.exists():
            assert _mode(path) == 0o600, path
    # An older database that was world-readable is tightened when opened.
    persistence.STORE_FILE.chmod(0o644)
    store._lock_down(str(persistence.STORE_FILE))
    assert _mode(persistence.STORE_FILE) == 0o600


def test_private_helpers_tighten_existing_files_and_nested_dirs(tmp_path):
    target = tmp_path / "a" / "b" / "c"
    persistence.ensure_private_dir(target)
    assert _mode(target) == 0o700
    assert _mode(target.parent) == 0o700
    assert _mode(target.parent.parent) == 0o700
    legacy = tmp_path / "legacy.json"
    legacy.write_text("{}")
    legacy.chmod(0o644)
    persistence.tighten_private_files((legacy, tmp_path / "missing.json"))
    assert _mode(legacy) == 0o600


def test_existing_upload_files_are_tightened_but_the_folder_keeps_its_mode():
    uploads.UPLOAD_DIR.mkdir(parents=True)
    legacy = uploads.UPLOAD_DIR / "old.gcode"
    legacy.write_bytes(b"data")
    uploads.UPLOAD_DIR.chmod(0o755)
    legacy.chmod(0o644)
    assert uploads.remove_stale_uploads() == 0
    assert _mode(uploads.UPLOAD_DIR) == 0o755
    assert _mode(legacy) == 0o600


def test_existing_data_dir_mode_is_not_changed(tmp_path):
    existing = tmp_path / "existing-data"
    existing.mkdir()
    existing.chmod(0o755)
    persistence.ensure_private_dir(existing)
    assert _mode(existing) == 0o755


def test_legacy_auth_save_is_private(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "_AUTH_FILE", tmp_path / "auth.json")
    auth._save_auth("boss", "hash")
    assert _mode(auth._AUTH_FILE) == 0o600


def test_raw_debug_dumps_rotate_and_sanitize_printer_ids(tmp_path, monkeypatch):
    monkeypatch.setattr(persistence, "DEBUG_RAW", True)
    monkeypatch.setattr(persistence, "RAW_DIR", tmp_path / "raw")
    monkeypatch.setattr(persistence, "RAW_MAX_FILE_BYTES", 200)
    persistence.dump_raw_message("../../etc/passwd", "sdcp", b"x" * 100)
    files = sorted(f.name for f in persistence.RAW_DIR.iterdir())
    assert len(files) == 1
    assert files[0].startswith("______etc_passwd-") and files[0].endswith(".ndjson")
    base = files[0]
    for _ in range(4):
        persistence.dump_raw_message("../../etc/passwd", "sdcp", b"x" * 100)
    files = sorted(f.name for f in persistence.RAW_DIR.iterdir())
    assert files == [base, base + ".1"]
    assert all(f.stat().st_size <= persistence.RAW_MAX_FILE_BYTES
               for f in persistence.RAW_DIR.iterdir())
    assert all(_mode(f) == 0o600 for f in persistence.RAW_DIR.iterdir())


def test_raw_debug_dumps_tighten_existing_raw_dir_and_file_modes(tmp_path, monkeypatch):
    monkeypatch.setattr(persistence, "DEBUG_RAW", True)
    raw = tmp_path / "raw"
    raw.mkdir(mode=0o755)
    old = raw / "p1.ndjson"
    old.write_text("")
    old.chmod(0o644)
    monkeypatch.setattr(persistence, "RAW_DIR", raw)
    persistence.dump_raw_message("p1", "sdcp", b"{}", direction="tx")
    assert _mode(raw) == 0o700
    assert _mode(old) == 0o600
    import json
    assert json.loads(old.read_text())["direction"] == "tx"


def test_raw_debug_dumps_cap_a_single_huge_message(tmp_path, monkeypatch):
    monkeypatch.setattr(persistence, "DEBUG_RAW", True)
    monkeypatch.setattr(persistence, "RAW_DIR", tmp_path / "raw")
    monkeypatch.setattr(persistence, "RAW_MAX_LINE_CHARS", 50)
    persistence.dump_raw_message("p1", "sdcp", b"y" * 500)
    line = (persistence.RAW_DIR / "p1.ndjson").read_text().strip()
    assert len(line) < 300 and "y" * 60 not in line and "truncated 500 chars" in line
