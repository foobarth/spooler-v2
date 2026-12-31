"""
Shared test fixtures.

Tests must never touch the real DATA_DIR, Spoolman, or the network. Every test
gets its persistence files redirected into a fresh tmp_path automatically.
"""

import functools
import logging

import pytest

import backup
import buttons
from notify import channels
import config
import features
import forensics
import gcode
import uploads
import job_queue
import power
import control
import diagnostics
import persistence
import prints
from notify import push
import records
import service
import spoolman
import state
import store
from httpd import transport
from plugins import catalog as plugin_catalog

# One app per test process. Its first request takes most of a second, and it only
# wires routes: what a test changes lives in the modules that are reset below.
transport.create_app = functools.cache(transport.create_app)


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path, monkeypatch):
    """Point persistence's (and backup's, and features') file constants at a
    throwaway directory per test.

    persistence.py resolves DATA_DIR once at import time, so later os.environ
    changes don't retarget it — patch the already-bound Path objects directly
    instead of relying on the env var. backup.py and features.py each import
    their own DATA_DIR-derived reference from persistence at import time too,
    so they need the same treatment or they'd keep pointing at the real one.
    """
    monkeypatch.setattr(persistence, "DATA_DIR", tmp_path)
    monkeypatch.setattr(persistence, "PRINTERS_FILE", tmp_path / "printers.json")
    monkeypatch.setattr(persistence, "HISTORY_FILE", tmp_path / "history.json")
    monkeypatch.setattr(persistence, "LEDGER_FILE", tmp_path / "spoolman_ledger.json")
    monkeypatch.setattr(persistence, "ACTIVE_FILE", tmp_path / "active_prints.json")
    monkeypatch.setattr(persistence, "STORE_FILE", tmp_path / "spooler.db")
    monkeypatch.setattr(persistence, "TRAY_MAP_FILE", tmp_path / "tray_map.json")
    monkeypatch.setattr(persistence, "MANUAL_LINKS_FILE", tmp_path / "manual_links.json")
    monkeypatch.setattr(backup, "DATA_DIR", tmp_path)
    monkeypatch.setattr(backup, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(backup, "_VERSION_MARKER", tmp_path / ".last_version")
    monkeypatch.setattr(backup, "_DAILY_MARKER", tmp_path / ".last_daily_backup")
    monkeypatch.setattr(push, "NOTIF_SETTINGS_FILE", tmp_path / "notification_settings.json")
    monkeypatch.setattr(control, "CONTROL_LOG", tmp_path / "control_log.json")
    monkeypatch.setattr(push, "NOTIF_PREFS_FILE", tmp_path / "notification_prefs.json")
    monkeypatch.setattr(push, "PUSH_SUBS_FILE", tmp_path / "push_subscriptions.json")
    monkeypatch.setattr(push, "_push_subs", [])
    monkeypatch.setattr(buttons, "BUTTONS_FILE", tmp_path / "buttons.json")
    monkeypatch.setattr(features, "FEATURES_FILE", tmp_path / "features.json")
    # _FORCE_DISABLED and _on_change_callbacks are plain module-level globals,
    # not file-backed -- without resetting them, a callback registered (or a
    # force-disable set via monkeypatch) in one test would leak into the next.
    monkeypatch.setattr(features, "_FORCE_DISABLED", set())
    monkeypatch.setattr(features, "_on_change_callbacks", {})
    # Plugin enablement state resolves under the patched DATA_DIR per call;
    # keep the optional override clear so DATA_DIR monkeypatches are honoured.
    monkeypatch.setattr(plugin_catalog, "STATE_PATH", None)
    monkeypatch.setattr(service, "SERVICE_FILE", tmp_path / "service_log.json")
    monkeypatch.setattr(transport, "CERT_FILE", tmp_path / "cert.pem")
    monkeypatch.setattr(transport, "KEY_FILE", tmp_path / "key.pem")
    monkeypatch.setattr(config, "INTEGRATIONS_FILE", tmp_path / "integrations.json")
    monkeypatch.setattr(config, "LOCK_CONFIG", False)
    monkeypatch.setattr(config, "_on_change", [])
    monkeypatch.setattr(config, "_last_test_results", {})
    monkeypatch.setattr(gcode, "GCODE_META_FILE", tmp_path / "gcode_meta.json")
    monkeypatch.setattr(uploads, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(job_queue, "QUEUE_DIR", tmp_path / "queue")
    monkeypatch.setattr(job_queue, "QUEUE_FILE", tmp_path / "queue" / "queue.json")
    monkeypatch.setattr(power, "SKIPS_FILE", tmp_path / "power_skips.json")
    # Shared in-memory runtime state: tray links/spools and the Spoolman
    # snapshot would otherwise leak between tests (and the index cache too).
    # Printers are reset in place: a fake printer left in state.printers by an
    # earlier test made later tests (diagnostics) see an object that is not a
    # real PrinterConnection.
    state.printers.clear()
    state.browser_clients.clear()
    state.reset_print_finishing()
    monkeypatch.setattr(state, "tray_map", {})
    monkeypatch.setattr(state, "manual_links", {})
    monkeypatch.setattr(state, "tray_spools", {})
    monkeypatch.setattr(state, "tray_choices", {})
    monkeypatch.setattr(state, "filament_notices", {})
    monkeypatch.setattr(state, "spool_estimates", {})
    monkeypatch.setattr(prints, "_subscribers", [])
    records.reset()
    diagnostics.clear_plugin_secrets()
    forensics.reset()
    monkeypatch.setattr(forensics, "FORENSICS_DIR", tmp_path / "forensics")
    monkeypatch.setattr(spoolman, "_spool_index_cache", (0.0, {}))
    monkeypatch.setattr(spoolman, "_spool_snapshot", {})
    monkeypatch.setattr(spoolman, "_spool_snapshot_at", 0.0)
    monkeypatch.setattr(spoolman, "_spool_snapshot_stale", False)
    # Event bus: reset subscriptions, then wire the real channels the way
    # server startup does, so every test exercises the wired system.
    monkeypatch.setattr(state, "_subscriptions", {})
    channels.wire()
    yield tmp_path
    state.reset_print_finishing()
    store.close()


@pytest.fixture(autouse=True)
def reset_plugin_drivers():
    """A test's plugin driver registration must not leak into the next one."""
    yield
    from printers import registry
    for descriptor in list(registry.descriptors()):
        if descriptor.plugin is not None:
            try:
                registry.unregister(descriptor.type)
            except Exception:
                pass


@pytest.fixture(autouse=True)
def fast_password_hashing(monkeypatch):
    """Keep bcrypt fast in tests: cost 4, not production's 12."""
    import bcrypt
    import users

    if not users.BCRYPT_AVAILABLE:
        yield
        return
    real_gensalt = bcrypt.gensalt

    def fast_gensalt(rounds=4, **kwargs):
        return real_gensalt(rounds=rounds, **kwargs)

    monkeypatch.setattr(bcrypt, "gensalt", fast_gensalt)
    yield


PRUSA_PLUGIN_ID = "spooler.printer.prusa.prusalink"
MOONRAKER_PLUGIN_ID = "spooler.printer.klipper.moonraker"
CC1_PLUGIN_ID = "spooler.printer.elegoo.cc1"
CC2_PLUGIN_ID = "spooler.printer.elegoo.cc2"


@pytest.fixture
def prusa_plugin(tmp_path):
    """Load the bundled PrusaLink driver plugin through the real plugin host."""
    import asyncio
    import shutil

    from plugins import host as host_mod

    bundled = tmp_path / "bundled-plugins"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins"
    user.mkdir()
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    asyncio.run(h.enable(PRUSA_PLUGIN_ID))
    yield h
    try:
        asyncio.run(h.discard(PRUSA_PLUGIN_ID))
    except Exception:
        pass


@pytest.fixture
def cc1_plugin(tmp_path):
    """Load the bundled CC1 driver plugin through the real plugin host."""
    import asyncio
    import shutil

    from plugins import host as host_mod

    bundled = tmp_path / "bundled-plugins-cc1"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins-cc1"
    user.mkdir()
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(h.enable(CC1_PLUGIN_ID))
    finally:
        loop.close()
    yield h
    try:
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(h.discard(CC1_PLUGIN_ID))
        finally:
            loop.close()
    except Exception:
        pass


@pytest.fixture
def cc2_plugin(tmp_path):
    """Load the bundled CC2 driver plugin through the real plugin host."""
    import asyncio
    import shutil

    from plugins import host as host_mod

    bundled = tmp_path / "bundled-plugins-cc2"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins-cc2"
    user.mkdir()
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(h.enable(CC2_PLUGIN_ID))
    finally:
        loop.close()
    yield h
    try:
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(h.discard(CC2_PLUGIN_ID))
        finally:
            loop.close()
    except Exception:
        pass


@pytest.fixture
def moonraker_plugin(tmp_path):
    """Load the bundled Moonraker driver plugin through the real plugin host."""
    import asyncio
    import shutil

    from plugins import host as host_mod

    bundled = tmp_path / "bundled-plugins-moonraker"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins-moonraker"
    user.mkdir()
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    asyncio.run(h.enable(MOONRAKER_PLUGIN_ID))
    yield h
    try:
        asyncio.run(h.discard(MOONRAKER_PLUGIN_ID))
    except Exception:
        pass


@pytest.fixture(autouse=True)
def logs_to_stdout():
    """Give every test the console logging a real run has: the suite captures
    stdout, so the existing assertions on log lines keep working. The handler
    resolves sys.stdout per record, so capsys sees the lines."""
    import logs

    logs.setup()
    yield
    logs.reset()


CHANNEL_PLUGIN_IDS = (
    "spooler.notify.ntfy", "spooler.notify.telegram",
    "spooler.notify.discord", "spooler.notify.webhook",
    "spooler.notify.mattermost",
)


@pytest.fixture
def bundled_channel_host(tmp_path, monkeypatch):
    """A real plugin host with temporary copies of the bundled channel plugins
    enabled and installed as the process host (never touches the repo copy)."""
    import asyncio
    import shutil

    from plugins import host as host_mod

    bundled = tmp_path / "bundled-plugins"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins"
    user.mkdir()
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    monkeypatch.setattr(host_mod, "host", h)
    loop = asyncio.new_event_loop()
    try:
        for plugin_id in CHANNEL_PLUGIN_IDS:
            loop.run_until_complete(h.enable(plugin_id))
    finally:
        loop.close()
    yield h
    log = logging.getLogger(__name__)
    loop = asyncio.new_event_loop()
    try:
        for plugin_id in list(h.plugins):
            try:
                loop.run_until_complete(h.stop(plugin_id))
            except Exception as e:
                log.warning("could not stop test plugin %s: %s: %s",
                            plugin_id, type(e).__name__, e)
    finally:
        loop.close()
