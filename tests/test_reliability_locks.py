"""Cross-process safety for the instance lock and ledger on the SQLite store (#397)."""

import errno
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import ledger
import persistence

ROOT = Path(__file__).resolve().parent.parent


def _spawn(code: str, tmp_path: Path, *args: str) -> subprocess.Popen:
    env = {**os.environ, "DATA_DIR": str(tmp_path), "PYTHONPATH": str(ROOT)}
    return subprocess.Popen([sys.executable, "-c", code, *args], cwd=ROOT, env=env)


def _wait_for(path: Path, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {path.name}")


def test_persistence_imports_and_locks_without_fcntl(tmp_path):
    code = (
        "import sys; sys.modules['fcntl'] = None\n"
        "import persistence\n"
        "with persistence.file_lock(persistence.DATA_DIR / 'probe.json'):\n"
        "    pass\n"
        "assert persistence.try_acquire_instance_lock()\n"
        "persistence.release_instance_lock()\n"
    )
    res = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                         env={**os.environ, "DATA_DIR": str(tmp_path), "PYTHONPATH": str(ROOT)},
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_locks_warn_and_keep_working_when_flock_is_unavailable(tmp_path, monkeypatch, caplog):
    if persistence.fcntl is None:
        import pytest
        pytest.skip("Unix flock test")

    def unavailable(fd, operation):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(persistence.fcntl, "flock", unavailable)
    try:
        with caplog.at_level(logging.WARNING):
            with persistence.file_lock(tmp_path / "probe.json"):
                entered = True
            assert persistence.try_acquire_instance_lock() is True
    finally:
        persistence.release_instance_lock()
    assert entered
    assert "No locks available" in caplog.text


def test_msvcrt_fallback_locks_and_waits_while_busy(tmp_path, monkeypatch):
    class FakeMsvcrt:
        LK_NBLCK = 2
        LK_UNLCK = 0

        def __init__(self):
            self.busy = 2
            self.locked: set[int] = set()
            self.calls: list[tuple[int, int]] = []

        def locking(self, fd, mode, n):
            self.calls.append((fd, mode))
            if mode == self.LK_NBLCK:
                if self.busy:
                    self.busy -= 1
                    raise OSError(errno.EACCES, "Permission denied")
                if fd in self.locked:
                    raise OSError(errno.EACCES, "Permission denied")
                self.locked.add(fd)
                return
            if mode == self.LK_UNLCK:
                self.locked.discard(fd)

    fake = FakeMsvcrt()
    monkeypatch.setattr(persistence, "fcntl", None)
    monkeypatch.setattr(persistence, "msvcrt", fake)
    with persistence.file_lock(tmp_path / "probe.json"):
        assert len(fake.locked) == 1
    assert fake.locked == set()
    assert len(fake.calls) >= 4            # two busy retries, lock, unlock
    fake.busy = 1
    assert persistence.try_acquire_instance_lock() is False
    monkeypatch.setattr(fake, "busy", 0)
    try:
        assert persistence.try_acquire_instance_lock() is True
        assert len(fake.locked) == 1
    finally:
        persistence.release_instance_lock()
    assert fake.locked == set()


def test_new_instance_lock_matches_data_dir_owner_when_run_as_root(tmp_path, monkeypatch):
    st = tmp_path.stat()
    lock = persistence.instance_lock_path()
    real_stat = Path.stat

    def mismatched(self, *args, **kwargs):
        if self == lock:
            return SimpleNamespace(st_uid=-1, st_gid=-1)
        return real_stat(self, *args, **kwargs)

    chowned = []
    monkeypatch.setattr(Path, "stat", mismatched)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "chown", lambda p, uid, gid: chowned.append((Path(p), uid, gid)))
    try:
        assert persistence.try_acquire_instance_lock() is True
        assert (lock, st.st_uid, st.st_gid) in chowned
    finally:
        persistence.release_instance_lock()


def test_new_instance_lock_continues_when_chown_is_not_permitted(tmp_path, monkeypatch, caplog):
    lock = persistence.instance_lock_path()
    real_stat = Path.stat

    def mismatched(self, *args, **kwargs):
        if self == lock:
            return SimpleNamespace(st_uid=-1, st_gid=-1)
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", mismatched)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "chown", lambda *a, **k: (_ for _ in ()).throw(PermissionError(1, "Operation not permitted")))
    try:
        with caplog.at_level(logging.WARNING, logger="persistence"):
            assert persistence.try_acquire_instance_lock() is True
        assert ".spooler.lock" in caplog.text and "Operation not permitted" in caplog.text
    finally:
        persistence.release_instance_lock()


def test_existing_instance_lock_owner_is_left_alone_when_run_as_root(tmp_path, monkeypatch):
    persistence.instance_lock_path().write_text("")
    chowned = []
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "chown", lambda p, uid, gid: chowned.append((Path(p), uid, gid)))
    try:
        assert persistence.try_acquire_instance_lock() is True
        assert chowned == []
    finally:
        persistence.release_instance_lock()


def test_only_one_process_can_hold_the_instance_lock(tmp_path):
    locked, release = tmp_path / "locked", tmp_path / "release"
    child = _spawn(
        "import pathlib, sys, time, persistence\n"
        "persistence.acquire_instance_lock()\n"
        "pathlib.Path(sys.argv[1]).write_text('1')\n"
        "while not pathlib.Path(sys.argv[2]).exists():\n"
        "    time.sleep(0.02)\n",
        tmp_path, str(locked), str(release))
    try:
        _wait_for(locked)
        assert persistence.try_acquire_instance_lock() is False
        release.write_text("1")
        assert child.wait(timeout=5) == 0
        assert persistence.try_acquire_instance_lock() is True
    finally:
        persistence.release_instance_lock()
        if child.poll() is None:
            child.kill()
            child.wait()


def test_acquire_instance_lock_waits_for_the_existing_owner(tmp_path):
    locked, release = tmp_path / "locked", tmp_path / "release"
    child = _spawn(
        "import pathlib, sys, time, persistence\n"
        "persistence.acquire_instance_lock()\n"
        "pathlib.Path(sys.argv[1]).write_text('1')\n"
        "while not pathlib.Path(sys.argv[2]).exists():\n"
        "    time.sleep(0.02)\n",
        tmp_path, str(locked), str(release))
    try:
        _wait_for(locked)
        waited = []

        def owner_steps_down():
            waited.append(True)
            release.write_text("1")

        persistence.acquire_instance_lock(on_wait=owner_steps_down)
        assert waited == [True]
        assert child.wait(timeout=5) == 0
    finally:
        persistence.release_instance_lock()
        if child.poll() is None:
            child.kill()
            child.wait()


def test_ledger_claim_waits_for_another_process_lock(tmp_path):
    ledger.add("h1", "p1", 12, 41.3, 13629.0, now=1_760_000_000)
    started, result = tmp_path / "started", tmp_path / "result"
    with persistence.file_lock(tmp_path / "spoolman_ledger.lock"):
        child = _spawn(
            "import pathlib, sys, ledger\n"
            "pathlib.Path(sys.argv[1]).write_text('1')\n"
            "claimed = ledger.mark_sending('h1:12')\n"
            "pathlib.Path(sys.argv[2]).write_text('yes' if claimed else 'no')\n",
            tmp_path, str(started), str(result))
        try:
            _wait_for(started)
            time.sleep(0.25)
            assert not result.exists()          # blocked by the file lock
        finally:
            pass
    try:
        assert child.wait(timeout=5) == 0
        assert result.read_text() == "yes"
        assert ledger.get("h1:12")["status"] == "sending"
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
