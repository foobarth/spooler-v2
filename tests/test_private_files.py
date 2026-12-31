"""Credential-bearing files are private to the Spooler user and written atomically."""

import io
import stat

import auth
import dataset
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


def test_dataset_files_and_folders_are_private(tmp_path, monkeypatch):
    monkeypatch.setattr(dataset, "dataset_dir", lambda: tmp_path / "dataset")
    monkeypatch.setattr(dataset, "_jobs", {})

    class Printer:
        id = "p1"
        name = "Printer"
        printer_type = "cc2"

    job = dataset._start_job(Printer(), {"Filename": "a.gcode"})
    dataset.save_picture(job, b"jpeg", {"Progress": 1, "CurrentLayer": 1,
                                        "TotalLayer": 2}, "ok")
    folder = job["dir"]
    assert _mode(folder) == 0o700
    assert _mode(folder / "job.json") == 0o600
    assert _mode(folder / "pictures.jsonl") == 0o600
    assert _mode(next(folder.glob("*.jpg"))) == 0o600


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


def test_existing_uploads_are_tightened():
    uploads.UPLOAD_DIR.mkdir(parents=True)
    legacy = uploads.UPLOAD_DIR / "old.gcode"
    legacy.write_bytes(b"data")
    uploads.UPLOAD_DIR.chmod(0o755)
    legacy.chmod(0o644)
    assert uploads.remove_stale_uploads() == 0
    assert _mode(uploads.UPLOAD_DIR) == 0o700
    assert _mode(legacy) == 0o600


def test_legacy_auth_save_is_private(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "_AUTH_FILE", tmp_path / "auth.json")
    auth._save_auth("boss", "hash")
    assert _mode(auth._AUTH_FILE) == 0o600
