"""Read-only storage inventory: data classes, disk free space, printer storage."""

import io
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

import capabilities
import dataset
import persistence
import state


def _touch(path: Path, size: int, mtime: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, (mtime, mtime))
    return path


def _class_by_id(report: dict, class_id: str) -> dict:
    return next(c for c in report["classes"] if c["id"] == class_id)


# ── inventory classes ────────────────────────────────────────────────────────

def test_classes_report_counts_bytes_and_timestamps_without_paths(tmp_path, monkeypatch):
    import storage_inventory

    _touch(tmp_path / "queue" / "a.gcode", 100, 1_000)
    _touch(tmp_path / "queue" / "b.thumb.png", 20, 3_000)
    _touch(tmp_path / "uploads" / "up.gcode", 50, 2_000)
    _touch(tmp_path / "snapshots" / "print.jpg", 30, 2_500)
    _touch(tmp_path / "requests" / "r1" / "model.stl", 70, 4_000)
    _touch(tmp_path / "forensics" / "s1.meta.json", 7, 5_000)
    _touch(tmp_path / "forensics" / "captures" / "c1.json", 13, 5_100)
    _touch(tmp_path / "raw" / "p1.ndjson", 15, 5_200)
    _touch(tmp_path / "plugin-data" / "demo" / "files" / "blob.bin", 40, 6_000)
    _touch(tmp_path / "plugin-data" / "demo" / "settings.json", 5, 6_100)
    _touch(tmp_path / "plugins" / "demo" / "plugin.toml", 9, 6_200)
    _touch(tmp_path / "backups" / "daily.zip", 60, 7_000)

    dataset_dir = tmp_path / "dataset-outside"
    _touch(dataset_dir / "printer" / "job" / "pic.jpg", 80, 8_000)
    monkeypatch.setattr(dataset, "dataset_dir", lambda: dataset_dir)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(
        total=100 * 1024 ** 3, used=60 * 1024 ** 3, free=40 * 1024 ** 3))

    report = storage_inventory.build_report(now=1234.5)

    assert report["generated_at"] == 1234.5
    assert report["disk"] == {
        "total_bytes": 100 * 1024 ** 3,
        "used_bytes": 60 * 1024 ** 3,
        "free_bytes": 40 * 1024 ** 3,
    }
    assert report["low_free"] is False

    queue = _class_by_id(report, "queue")
    assert queue["label"] == "Queue files and previews"
    assert queue["count"] == 2 and queue["bytes"] == 120
    assert queue["oldest_mtime"] == 1_000 and queue["newest_mtime"] == 3_000
    assert queue["unreadable"] == 0

    assert _class_by_id(report, "uploads")["bytes"] == 50
    assert _class_by_id(report, "snapshots")["count"] == 1
    assert _class_by_id(report, "dataset")["bytes"] == 80
    forensics = _class_by_id(report, "forensics")
    assert forensics["count"] == 2 and forensics["bytes"] == 20
    assert _class_by_id(report, "raw_dumps")["bytes"] == 15
    assert _class_by_id(report, "plugin_data")["count"] == 2
    assert _class_by_id(report, "plugin_data")["bytes"] == 45
    assert _class_by_id(report, "plugins")["bytes"] == 9
    assert _class_by_id(report, "backups")["bytes"] == 60
    assert _class_by_id(report, "requests")["bytes"] == 70
    logs = _class_by_id(report, "logs")
    assert logs["count"] == 0 and logs["bytes"] == 0

    # Paths and filenames never appear in the report.
    encoded = json.dumps(report)
    assert str(tmp_path) not in encoded
    assert str(dataset_dir) not in encoded
    assert "a.gcode" not in encoded and "blob.bin" not in encoded and "model.stl" not in encoded


def test_missing_directories_are_zero_with_null_timestamps(tmp_path, monkeypatch):
    import storage_inventory

    monkeypatch.setattr(dataset, "dataset_dir", lambda: None)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(
        total=10 * 1024 ** 3, used=9 * 1024 ** 3, free=1 * 1024 ** 3))

    report = storage_inventory.build_report()

    assert {c["id"] for c in report["classes"]} >= {
        "queue", "uploads", "snapshots", "requests", "dataset", "forensics",
        "raw_dumps", "logs", "plugin_data", "plugins", "backups",
    }
    for cls in report["classes"]:
        assert cls["count"] == 0 and cls["bytes"] == 0
        assert cls["oldest_mtime"] is None and cls["newest_mtime"] is None


def test_low_free_uses_one_gib_or_five_percent_whichever_is_larger(monkeypatch):
    import storage_inventory

    assert storage_inventory.LOW_FREE_MIN_BYTES == 1024 ** 3
    assert storage_inventory.LOW_FREE_RATIO == 0.05
    assert storage_inventory.is_low_free(10 * 1024 ** 3, 1024 ** 3) is False
    assert storage_inventory.is_low_free(10 * 1024 ** 3, 1024 ** 3 - 1) is True
    assert storage_inventory.is_low_free(100 * 1024 ** 3, 5 * 1024 ** 3) is False
    assert storage_inventory.is_low_free(100 * 1024 ** 3, 5 * 1024 ** 3 - 1) is True

    monkeypatch.setattr(dataset, "dataset_dir", lambda: None)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(
        total=100 * 1024 ** 3, used=96 * 1024 ** 3, free=4 * 1024 ** 3))
    report = storage_inventory.build_report()
    assert report["low_free"] is True


def test_symlinks_are_not_followed_out_of_the_data_directory(tmp_path, monkeypatch):
    import storage_inventory

    outside = tmp_path / "outside"
    _touch(outside / "secret.bin", 4096, 1_000)
    data_dir = tmp_path / "data"
    _touch(data_dir / "queue" / "real.gcode", 10, 2_000)
    (data_dir / "queue" / "link-file").symlink_to(outside / "secret.bin")
    (data_dir / "queue" / "link-dir").symlink_to(outside)
    (data_dir / "queue" / "loop").symlink_to(data_dir / "queue")
    monkeypatch.setattr(persistence, "DATA_DIR", data_dir)
    monkeypatch.setattr(dataset, "dataset_dir", lambda: None)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(
        total=10 * 1024 ** 3, used=5 * 1024 ** 3, free=5 * 1024 ** 3))

    queue = storage_inventory.build_report()["classes"]
    queue = next(c for c in queue if c["id"] == "queue")
    assert queue["count"] == 1 and queue["bytes"] == 10


def test_unreadable_entries_and_disappearing_files_are_skipped(tmp_path, monkeypatch, caplog):
    import storage_inventory

    _touch(tmp_path / "queue" / "ok.gcode", 10, 1_000)
    (tmp_path / "uploads").mkdir()
    real_scandir = os.scandir

    class GoneEntry:
        name = "gone.gcode"
        path = str(tmp_path / "queue" / "gone.gcode")

        def is_symlink(self):
            return False

        def is_dir(self, *, follow_symlinks=True):
            return False

        def is_file(self, *, follow_symlinks=True):
            return True

        def stat(self, *, follow_symlinks=True):
            raise FileNotFoundError(self.path)

    class DeniedEntry(GoneEntry):
        name = "denied.gcode"
        path = str(tmp_path / "queue" / "denied.gcode")

        def stat(self, *, follow_symlinks=True):
            raise PermissionError("nope")

    class Scanned:
        def __init__(self, items=None, error=None):
            self.items, self.error = items, error

        def __enter__(self):
            if self.error is not None:
                raise self.error
            return iter(self.items)

        def __exit__(self, *args):
            return False

    def fake_scandir(path):
        if Path(path) == tmp_path / "queue":
            return Scanned([*real_scandir(path), GoneEntry(), DeniedEntry()])
        if Path(path) == tmp_path / "uploads":
            return Scanned(error=PermissionError(str(path)))
        return real_scandir(path)

    monkeypatch.setattr(storage_inventory.os, "scandir", fake_scandir)
    monkeypatch.setattr(dataset, "dataset_dir", lambda: None)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(
        total=10 * 1024 ** 3, used=5 * 1024 ** 3, free=5 * 1024 ** 3))

    with caplog.at_level("WARNING"):
        report = storage_inventory.build_report()

    queue = _class_by_id(report, "queue")
    assert queue["count"] == 1 and queue["bytes"] == 10
    assert queue["unreadable"] == 1
    uploads = _class_by_id(report, "uploads")
    assert uploads["count"] == 0 and uploads["unreadable"] == 1
    assert str(tmp_path) not in caplog.text


# ── printer storage and the capability registry ──────────────────────────────

class _FakePrinter:
    def __init__(self, pid, name, caps=(), data=None):
        self.id = pid
        self.name = name
        self.printer_type = "cc2"
        self.ip = "192.0.2.50"
        self.access_code = "secret-code"
        self.mainboard_id = "SN-SECRET-123"
        self.capabilities = frozenset(caps)
        self._data = data or {}

    def to_dict(self):
        return {
            "id": self.id, "name": self.name, "printer_type": self.printer_type,
            "ip": self.ip, "access_code": self.access_code,
            "mainboard_id": self.mainboard_id, **self._data,
        }


def test_printers_have_null_storage_unless_the_capability_is_declared(monkeypatch):
    import storage_inventory

    monkeypatch.setattr(dataset, "dataset_dir", lambda: None)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(
        total=10 * 1024 ** 3, used=5 * 1024 ** 3, free=5 * 1024 ** 3))
    # Values without the capability are not trusted.
    unsupported = _FakePrinter("p1", "Plain", data={
        "storage_total_bytes": 999, "storage_used_bytes": 1, "storage_free_bytes": 998,
    })
    supported = _FakePrinter("p2", "Reporter", caps=("storage_stats", "upload"), data={
        "storage_total_bytes": 1000, "storage_used_bytes": 400,
        "storage_free_bytes": 600, "storage_file_count": 7,
    })
    nested = _FakePrinter("p3", "Nested", caps=("storage_stats",), data={
        "storage": {"total_bytes": 2000, "used_bytes": 500, "free_bytes": None},
    })
    monkeypatch.setattr(state, "printers", {"p1": unsupported, "p2": supported, "p3": nested})

    report = storage_inventory.build_report(visible_printer_ids={"p2", "p3"})

    assert [p["id"] for p in report["printers"]] == ["p3", "p2"]
    by_id = {p["id"]: p for p in report["printers"]}
    assert by_id["p2"] == {
        "id": "p2", "name": "Reporter", "type": "cc2",
        "storage": {
            "supported": True, "total_bytes": 1000, "used_bytes": 400,
            "free_bytes": 600, "file_count": 7,
        },
    }
    assert by_id["p3"]["storage"] == {
        "supported": True, "total_bytes": 2000, "used_bytes": 500,
        "free_bytes": None, "file_count": None,
    }
    assert "p1" not in json.dumps(report)
    assert "192.0.2.50" not in json.dumps(report)
    assert "secret-code" not in json.dumps(report)
    assert "SN-SECRET-123" not in json.dumps(report)

    all_printers = storage_inventory.build_report()["printers"]
    plain = next(p for p in all_printers if p["id"] == "p1")
    assert plain["storage"] == {
        "supported": False, "total_bytes": None, "used_bytes": None,
        "free_bytes": None, "file_count": None,
    }


def test_storage_stats_capability_is_registered_and_not_yet_declared_by_a_driver():
    from printers import PRINTER_TYPES

    cap = capabilities.get("printer.storage_stats")
    assert cap is not None and "storage" in cap.description.lower()
    assert not cap.control
    for cls in PRINTER_TYPES.values():
        assert "storage_stats" not in cls.capabilities


# ── HTTP API and permissions ─────────────────────────────────────────────────

@pytest.fixture
def login_on(monkeypatch):
    import auth
    import http_handler
    import users

    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", True, raising=False)
    auth._sessions.clear()
    users.ensure_initialised()
    yield
    auth._sessions.clear()


def _session(username: str) -> str:
    import auth
    return auth._create_session(username)


def _request(method: str, path: str, cookie: str | None = None) -> tuple[int, bytes]:
    import http_handler

    h = object.__new__(http_handler.SPHandler)
    h.command, h.path, h.request_version, h.requestline = (
        method, path, "HTTP/1.1", f"{method} {path} HTTP/1.1")
    hdrs = {"Content-Length": "0"}
    if cookie:
        hdrs["Cookie"] = f"{__import__('auth').SESSION_COOKIE}={cookie}"
    h.headers = type("H", (dict,), {"get": lambda self, k, d=None: dict.get(self, k, d)})(hdrs)
    h.client_address = ("10.0.0.9", 1234)
    h.rfile, h.wfile = io.BytesIO(b""), io.BytesIO()
    h.server = type("S", (), {})()
    getattr(h, f"do_{method}")()
    out = h.wfile.getvalue()
    head, _, body = out.partition(b"\r\n\r\n")
    return (int(head.split(b" ")[1]) if head else 0), body


def _json_request(method: str, path: str, cookie: str | None = None) -> tuple[int, dict]:
    status, body = _request(method, path, cookie)
    try:
        return status, json.loads(body)
    except Exception:
        return status, {}


def test_storage_api_needs_login_maintenance_and_visible_printers(login_on, monkeypatch):
    import users

    monkeypatch.setattr(dataset, "dataset_dir", lambda: None)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(
        total=100 * 1024 ** 3, used=96 * 1024 ** 3, free=4 * 1024 ** 3))
    p1 = _FakePrinter("p1", "Visible")
    p2 = _FakePrinter("p2", "Hidden")
    monkeypatch.setattr(state, "printers", {"p1": p1, "p2": p2})
    users.create_user("boss", "secret1", "admin")
    users.create_user("kid", "secret1", "operator")
    users.create_user("gran", "secret1", "viewer")
    users.create_role("tech", ["view", "maintenance"], printers=["p1"])
    users.create_user("fixer", "secret1", "tech")

    status, data = _json_request("GET", "/api/storage")
    assert status == 401 and data.get("error") == "Unauthorized"

    status, data = _json_request("GET", "/api/storage", _session("gran"))
    assert status == 403 and data["need"] == "maintenance"
    status, data = _json_request("GET", "/api/storage", _session("kid"))
    assert status == 403 and data["need"] == "maintenance"

    status, data = _json_request("GET", "/api/storage", _session("fixer"))
    assert status == 200
    assert data["low_free"] is True
    assert [p["id"] for p in data["printers"]] == ["p1"]
    assert data["printers"][0]["storage"] == {
        "supported": False, "total_bytes": None, "used_bytes": None,
        "free_bytes": None, "file_count": None,
    }
    assert {c["id"] for c in data["classes"]} >= {"queue", "backups", "logs"}

    status, data = _json_request("GET", "/api/storage", _session("boss"))
    assert status == 200 and {p["id"] for p in data["printers"]} == {"p1", "p2"}


def test_storage_api_is_read_only_and_never_in_health(login_on, monkeypatch):
    import users
    import transport

    _touch(tmp_path := persistence.DATA_DIR / "queue" / "job.gcode", 12, 1_000)
    _touch(persistence.DATA_DIR / "backups" / "b.zip", 34, 2_000)
    (persistence.DATA_DIR / "plugin-data" / "x").mkdir(parents=True)
    monkeypatch.setattr(dataset, "dataset_dir", lambda: None)
    users.create_user("boss", "secret1", "admin")
    cookie = _session("boss")
    before = {
        p: (p.stat().st_size, p.stat().st_mtime_ns) for p in persistence.DATA_DIR.rglob("*") if p.is_file()
    }

    status, data = _json_request("GET", "/api/storage", cookie)

    assert status == 200
    after = {
        p: (p.stat().st_size, p.stat().st_mtime_ns) for p in persistence.DATA_DIR.rglob("*") if p.is_file()
    }
    assert after == before
    queue = next(c for c in data["classes"] if c["id"] == "queue")
    assert queue["count"] == 1 and queue["bytes"] == 12
    assert str(tmp_path.parent) not in json.dumps(data)
    assert "job.gcode" not in json.dumps(data)

    health = transport._health().body.decode()
    assert "/api/storage" not in health and "storage" not in health.lower()


# ── diagnostics section ──────────────────────────────────────────────────────

def test_diagnostics_report_includes_a_redacted_storage_section(login_on, monkeypatch):
    import users

    _touch(persistence.DATA_DIR / "queue" / "secret-name.gcode", 2048, 1_000)
    monkeypatch.setattr(dataset, "dataset_dir", lambda: None)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(
        total=100 * 1024 ** 3, used=99 * 1024 ** 3, free=1024 ** 3))
    users.create_user("boss", "secret1", "admin")
    users.create_user("gran", "secret1", "viewer")

    status, body = _request("GET", "/api/diagnostics", _session("boss"))
    report = body.decode()
    assert status == 200
    assert "== Storage ==" in report
    assert "Queue files and previews: 1 files, 2.0 KiB" in report
    assert "1.0 GiB free of 100.0 GiB" in report
    assert "(LOW FREE)" in report
    assert str(persistence.DATA_DIR) not in report
    assert "secret-name.gcode" not in report

    status, body = _request("GET", "/api/diagnostics", _session("gran"))
    assert status == 200
    assert "== Storage ==" not in body.decode()
