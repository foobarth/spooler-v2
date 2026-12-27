"""One-time lossless import of pre-plugin notification channels.

Before 3.0's channel plugins, shared channel settings/secrets lived in
``integrations.json`` (config.py), per-user channels in
``notification_channels.json`` and enablement in ``features.json``.  This
module imports them into the bundled channel plugins' ``plugin-data`` storage
and enables exactly the plugins whose channel was actually in use and not
explicitly disabled.  The old files are preserved for downgrade/old backups;
the import is idempotent and runs again after restoring an old backup when the
new plugin storage is still empty.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from collections.abc import Callable
from typing import Any

import config
import diagnostics
import features
import persistence
from . import catalog as catalog_mod
from . import data as data_mod
from . import manifest as manifest_mod

log = logging.getLogger(__name__)

MIGRATION_FILE_NAME = "channel-migration.json"
VERSION = 1

#: Legacy channel key -> bundled plugin id and old feature flag.
LEGACY_CHANNELS: dict[str, tuple[str, str]] = {
    "ntfy": ("spooler.notify.ntfy", "notify_ntfy"),
    "telegram": ("spooler.notify.telegram", "notify_telegram"),
    "discord": ("spooler.notify.discord", "notify_discord"),
    "webhook": ("spooler.notify.webhook", "notify_webhook"),
}


def migration_file() -> Path:
    return persistence.DATA_DIR / MIGRATION_FILE_NAME


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    try:
        persistence._atomic_write(path, json.dumps(data, indent=2), mode=0o600)
    except OSError as e:
        log.warning("[Plugins] could not save %s: %s", path.name, e)


def _legacy_config() -> dict[str, Any]:
    return _read_json(config.INTEGRATIONS_FILE)


def _legacy_features() -> dict[str, Any]:
    return _read_json(features.FEATURES_FILE)


def _legacy_users() -> dict[str, Any]:
    data = _read_json(persistence.DATA_DIR / "notification_channels.json")
    return data if isinstance(data, dict) else {}


def _channel_values(manifest: manifest_mod.Manifest, channel_key: str,
                    config_raw: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    spec = manifest.channel
    assert spec is not None
    values: dict[str, str] = {}
    secrets: dict[str, str] = {}
    for field in spec.shared_fields:
        legacy_key = f"{channel_key}.{field.key}"
        raw = config_raw.get(legacy_key)
        if raw is None or raw == "":
            continue
        text = str(raw)
        if field.is_secret:
            secrets[field.key] = text
        else:
            values[field.key] = text
    return values, secrets


def _user_values(manifest: manifest_mod.Manifest, channel_key: str,
                 legacy_values: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    spec = manifest.channel
    assert spec is not None
    by_key = {f.key: f for f in spec.user_fields}
    values: dict[str, str] = {}
    secrets: dict[str, str] = {}
    prefix = f"{channel_key}."
    for raw_key, raw in legacy_values.items():
        if not isinstance(raw_key, str) or not raw_key.startswith(prefix):
            continue
        field_key = raw_key[len(prefix):]
        field = by_key.get(field_key)
        if field is None or raw is None or raw == "":
            continue
        text = str(raw)
        if field.is_secret:
            secrets[field.key] = text
        else:
            values[field.key] = text
    return values, secrets


def migrate(found: list[manifest_mod.Manifest],
            source_of: Callable[[Path], str],
            overrides: dict[str, bool]) -> dict[str, bool]:
    """Import legacy channel data and enable bundled channel plugins in use."""
    marker = _read_json(migration_file())
    if not isinstance(marker.get("channels"), dict):
        marker = {"version": VERSION, "channels": {}}
    marker_channels: dict[str, Any] = marker["channels"]
    marker_changed = False

    config_raw = _legacy_config()
    legacy_features = _legacy_features()
    legacy_users = _legacy_users()

    bundled = {m.channel.key: m for m in found
               if m.channel is not None and source_of(m.directory) == "bundled"}

    for channel_key, (_plugin_id, flag_key) in LEGACY_CHANNELS.items():
        m = bundled.get(channel_key)
        if m is None or m.channel is None:
            continue
        data = data_mod.ChannelData(m.id, m.channel)
        marks = marker_channels.get(channel_key)
        if not isinstance(marks, dict):
            marks = {}
        changed_marker = False

        shared_values, shared_secrets = _channel_values(m, channel_key, config_raw)
        shared_done = bool(marks.get("shared")) and data.path.exists()
        if not shared_done and (shared_values or shared_secrets):
            try:
                if data.import_shared(shared_values, shared_secrets):
                    log.info("[Plugins] migrated legacy %s shared channel settings",
                             channel_key)
                marks["shared"] = True
                changed_marker = True
            except Exception as e:
                log.warning("[Plugins] could not migrate %s shared settings: %s: %s",
                            channel_key, type(e).__name__, diagnostics.redact(str(e)))

        user_records = {
            user: chans[channel_key]
            for user, chans in legacy_users.items()
            if isinstance(user, str) and isinstance(chans, dict)
            and isinstance(chans.get(channel_key), dict)
        }
        users_done = bool(marks.get("users")) and data.path.exists()
        if not users_done and user_records:
            imported = 0
            for user, record in user_records.items():
                raw_vals = record.get("values")
                if not isinstance(raw_vals, dict):
                    raw_vals = {}
                values, secrets = _user_values(m, channel_key, raw_vals)
                try:
                    if data.import_user(user, enabled=bool(record.get("enabled")),
                                        values=values, secrets=secrets):
                        imported += 1
                except Exception as e:
                    log.warning("[Plugins] could not migrate %s channel for %s: %s: %s",
                                channel_key, user, type(e).__name__,
                                diagnostics.redact(str(e)))
            if imported:
                log.info("[Plugins] migrated legacy %s channels for %d user(s)",
                         channel_key, imported)
            marks["users"] = True
            changed_marker = True

        if changed_marker:
            marker_channels[channel_key] = marks
            marker_changed = True

        # Enable the bundled plugin only when the legacy channel was actually
        # in use and its old feature flag was not explicitly false.
        shared_in_use = data.shared_configured()
        user_in_use = any(data.user_configured(user) for user in data.users_with_enabled())
        flag_false = flag_key in legacy_features and legacy_features[flag_key] is False
        if ((shared_in_use or user_in_use) and not flag_false
                and m.id not in overrides):
            try:
                catalog_mod.set_override(m.id, True)
            except OSError as e:
                log.warning("[Plugins] could not persist enablement for %s: %s", m.id, e)
            overrides[m.id] = True
            log.info("[Plugins] enabled bundled channel plugin %s for legacy %s settings",
                     m.id, channel_key)

    # Telegram commands: old feature flag/config move into the Telegram
    # plugin's settings form (commands_enabled); its bot token/chat are the
    # migrated shared channel fields above.
    telegram = bundled.get("telegram")
    if telegram is not None and telegram.settings is not None:
        old_commands = legacy_features.get("telegram_commands")
        if old_commands is True:
            settings_data = data_mod.PluginData(telegram.id, telegram.settings)
            if "commands_enabled" not in _read_json(settings_data.root / data_mod.SETTINGS_FILE):
                try:
                    settings_data.set_public("commands_enabled", True)
                    log.info("[Plugins] migrated Telegram commands enablement into %s",
                             telegram.id)
                except Exception as e:
                    log.warning("[Plugins] could not migrate Telegram commands setting: %s: %s",
                                type(e).__name__, diagnostics.redact(str(e)))

    if marker_changed or not migration_file().exists():
        marker["version"] = VERSION
        marker["channels"] = marker_channels
        _write_json(migration_file(), marker)
    return overrides
