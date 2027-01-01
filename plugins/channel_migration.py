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
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as e:
        detail = getattr(e, "strerror", None) or type(e).__name__
        log.warning("[Plugins] legacy migration: %s could not be read: %s",
                    path.name, diagnostics.redact(str(detail)))
        diagnostics.record("plugin", "migration_read_failed",
                           f"{path.name} could not be read: {type(e).__name__}: {detail}")
        return {}
    try:
        data = json.loads(raw)
    except ValueError as e:
        message = f"{path.name} is not valid JSON: {e}"
        log.warning("[Plugins] legacy migration: %s", diagnostics.redact(message))
        diagnostics.record("plugin", "migration_invalid_json", message)
        return {}
    if not isinstance(data, dict):
        message = f"{path.name} must be a JSON object"
        log.warning("[Plugins] legacy migration: %s", message)
        diagnostics.record("plugin", "migration_invalid_json", message)
        return {}
    return data


def _write_json(path: Path, data: dict[str, Any]) -> None:
    try:
        persistence._atomic_write(path, json.dumps(data, indent=2), mode=0o600)
    except OSError as e:
        detail = getattr(e, "strerror", None) or type(e).__name__
        log.warning("[Plugins] %s could not be saved: %s",
                    path.name, diagnostics.redact(str(detail)))
        diagnostics.record("plugin", "migration_write_failed",
                           f"{path.name} could not be saved: {type(e).__name__}: {detail}")


def _legacy_config() -> dict[str, Any]:
    return _read_json(config.INTEGRATIONS_FILE)


def _legacy_features() -> dict[str, Any]:
    return _read_json(features.FEATURES_FILE)


def _legacy_users() -> dict[str, Any]:
    path = persistence.DATA_DIR / "notification_channels.json"
    persistence.restrict_private_file(path)
    data = _read_json(path)
    return data if isinstance(data, dict) else {}


def _legacy_value(manifest: manifest_mod.Manifest, field: manifest_mod.SettingField,
                  raw: Any, source: str) -> str | None:
    text = str(raw)
    try:
        return str(manifest_mod.validate_value(field, text))
    except manifest_mod.PluginError as e:
        message = f"{manifest.id}: legacy {source} field {field.key!r}: {e}"
        log.warning("[Plugins] refusing invalid migrated value: %s",
                    diagnostics.redact(message))
        diagnostics.record("plugin", "migration_invalid_value", message)
        return None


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
        valid = _legacy_value(manifest, field, raw, legacy_key)
        if valid is None:
            continue
        if field.is_secret:
            secrets[field.key] = valid
        else:
            values[field.key] = valid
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
        if field is None:
            message = (f"{manifest.id}: legacy notification_channels.json field "
                       f"{raw_key!r} is not declared")
            log.warning("[Plugins] refusing invalid migrated value: %s", message)
            diagnostics.record("plugin", "migration_invalid_value", message)
            continue
        if raw is None or raw == "":
            continue
        valid = _legacy_value(manifest, field, raw,
                              f"notification_channels.json {channel_key}.{field_key}")
        if valid is None:
            continue
        if field.is_secret:
            secrets[field.key] = valid
        else:
            values[field.key] = valid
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
                message = (f"{m.id}: could not migrate legacy {channel_key} shared settings: "
                           f"{type(e).__name__}: {e}")
                log.warning("[Plugins] %s", diagnostics.redact(message))
                diagnostics.record("plugin", "migration_failed", message)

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
                    message = (f"{m.id}: could not migrate legacy {channel_key} channel "
                               f"for {user}: {type(e).__name__}: {e}")
                    log.warning("[Plugins] %s", diagnostics.redact(message))
                    diagnostics.record("plugin", "migration_failed", message)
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
                    message = (f"{telegram.id}: could not migrate Telegram commands setting: "
                               f"{type(e).__name__}: {e}")
                    log.warning("[Plugins] %s", diagnostics.redact(message))
                    diagnostics.record("plugin", "migration_failed", message)

    if marker_changed or not migration_file().exists():
        marker["version"] = VERSION
        marker["channels"] = marker_channels
        _write_json(migration_file(), marker)
    try:
        from notify import destinations as destinations_mod
        destinations_mod.migrate_from_channels(found)
    except Exception as e:
        message = f"could not migrate notification destinations: {type(e).__name__}: {e}"
        log.warning("[Plugins] %s", diagnostics.redact(message))
        diagnostics.record("plugin", "migration_failed", message)
    return overrides
