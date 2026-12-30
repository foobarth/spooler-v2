"""Without Docker, DATA_DIR defaults to the source folder, so data and code share it."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

import backup
import persistence
from plugins import host as host_mod
from plugins import install as install_mod

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def python_install(tmp_path, monkeypatch):
    """A host whose user plugin folder is also the `plugins` source package."""
    package = tmp_path / "plugins"
    (package / "bundled").mkdir(parents=True)
    (package / "bundled" / "keep.txt").write_text("the shipped drivers")
    (package / "__pycache__").mkdir()
    (package / "half-copied").mkdir()
    monkeypatch.setattr(persistence, "DATA_DIR", tmp_path)
    return host_mod.PluginHost(bundled_directory=package / "bundled")


def test_spoolers_own_folders_are_not_refused_plugins(python_install):
    asyncio.run(python_install.load_all())
    refused = [r["directory"] for r in python_install.refused_plugins()]
    assert refused == ["half-copied"]


def test_the_bundled_plugins_cannot_be_removed_as_a_refused_folder(python_install):
    asyncio.run(python_install.load_all())
    assert asyncio.run(python_install.remove_refused("bundled")) is False
    assert (python_install.bundled_directory / "keep.txt").exists()
    assert asyncio.run(python_install.remove_refused("half-copied")) is True


def test_an_uploaded_plugin_cannot_take_the_place_of_the_bundled_ones(python_install, tmp_path):
    """The id `bundled` is a valid one, and an upload replaces a leftover folder with its id."""
    upload = tmp_path / "x.zip"
    with zipfile.ZipFile(upload, "w") as z:
        z.writestr("plugin.toml", 'id = "bundled"\nname = "X"\nversion = "1.0.0"\napi_version = 1\n')
        z.writestr("plugin.py", "def setup(core):\n    pass\n")
    with pytest.raises(install_mod.PluginInstallError, match="Spooler's own"):
        install_mod.stage(python_install, upload, "x.zip")
    assert (python_install.bundled_directory / "keep.txt").exists()


@pytest.mark.skipif(shutil.which("git") is None or not (ROOT / ".git").exists(),
                    reason="needs a git checkout")
def test_git_ignores_everything_spooler_writes_in_the_data_folder():
    """A Python install keeps passwords, keys and tokens beside the code: `git add .` must not take them."""
    source = {"plugins/"}      # code here; the installed ones are checked below
    names = [n for n in [*backup.BACKUP_FILES, *backup.BACKUP_EXCLUDED] if n not in source]
    names += ["plugin-data/org.example.chat/secrets.json", "plugins/org.example.chat/plugin.toml",
              "plugins/print-log/plugin.toml", "plugin-state.json", "auth.tmp", ".printers.json.ab12.tmp",
              "snapshots/a.jpg", f"plugins/bundled/spooler.printer.x/{host_mod.MARKER_NAME}"]
    paths = [n.replace("*", "x") + ("x" if n.endswith("/") else "") for n in names]
    out = subprocess.run(["git", "check-ignore", "--no-index", *paths], cwd=ROOT,
                         capture_output=True, text=True).stdout.split()
    assert sorted(set(paths) - set(out)) == []


@pytest.mark.skipif(shutil.which("git") is None or not (ROOT / ".git").exists(),
                    reason="needs a git checkout")
def test_git_ignores_no_file_that_belongs_to_the_code():
    out = subprocess.run(["git", "ls-files", "-ci", "--exclude-standard"], cwd=ROOT,
                         capture_output=True, text=True).stdout.split()
    assert out == []
