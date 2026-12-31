"""Core-owned notification destinations and transports (#502).

One versioned file holds every destination: shared destinations (owner "") and
people's own destinations (owner = username).  A destination names a transport
and keeps its own public values and encrypted secrets.  Plugins only declare
their transport fields and provide delivery; core stores, validates, resolves
and migrates.  The 2.5 channel API is kept as a compatibility shim over the
single migrated destination per transport/owner.
"""

from __future__ import annotations

import json
import logging
import threading
import urllib.parse
import uuid
from dataclasses import dataclass, field
from typing import Any

import config
import diagnostics
import features
import persistence
from plugins import data as data_mod
from plugins import manifest as manifest_mod

from . import url_policy

log = logging.getLogger(__name__)

FILENAME = "notification-destinations.json"
VERSION = 1
SECRET_AAD_VERSION = 2
SECRET_OWNER = "spooler.destinations"
DEFAULT_MQTT_ID = "dst_mqtt"
TELEGRAM = "telegram"

_lock = threading.RLock()


class DestinationError(ValueError):
    """A destination request that cannot be applied, with a user message."""


class DestinationNotFound(DestinationError):
    pass


class DestinationConflict(DestinationError):
    """A conflicting destination operation (HTTP 409)."""

    def __init__(self, message: str, *, borrowers: int = 0,
                 commands: list[str] | None = None):
        super().__init__(message)
        self.borrowers = borrowers
        self.commands = list(commands or [])


@dataclass
class Destination:
    id: str
    transport: str
    name: str
    owner: str = ""
    enabled: bool = True
    share_credentials: bool = False
    use_shared_credentials: bool = False
    values: dict[str, Any] = field(default_factory=dict)
    secrets: dict[str, dict] = field(default_factory=dict)

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "transport": self.transport,
            "name": self.name,
            "owner": self.owner,
            "enabled": self.enabled,
            "share_credentials": self.share_credentials,
            "use_shared_credentials": self.use_shared_credentials,
            "values": dict(self.values),
            "secrets": dict(self.secrets),
        }


def destinations_path():
    return persistence.DATA_DIR / FILENAME


def _default_mqtt() -> Destination:
    return Destination(id=DEFAULT_MQTT_ID, transport="mqtt", name="MQTT", owner="")


def _blank() -> dict:
    return {
        "version": VERSION,
        "secret_aad_version": SECRET_AAD_VERSION,
        "destinations": [_default_mqtt()],
        "invalid_destinations": [],
        "commands_destination": {},
        "migrated_channels": {},
    }


def _parse_destination(raw: object) -> Destination | None:
    if not isinstance(raw, dict):
        return None
    did = raw.get("id")
    transport = raw.get("transport")
    name = raw.get("name")
    owner = raw.get("owner", "")
    if not isinstance(did, str) or not did or not isinstance(transport, str) or not transport:
        return None
    if not isinstance(name, str) or not name.strip() or not isinstance(owner, str):
        return None
    values = raw.get("values")
    secrets = raw.get("secrets")
    return Destination(
        id=did, transport=transport, name=name.strip(), owner=owner,
        enabled=bool(raw.get("enabled", True)),
        share_credentials=bool(raw.get("share_credentials", False)),
        use_shared_credentials=bool(raw.get("use_shared_credentials", False)),
        values=dict(values) if isinstance(values, dict) else {},
        secrets=dict(secrets) if isinstance(secrets, dict) else {},
    )


def _load() -> dict:
    with _lock:
        path = destinations_path()
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return _blank()
        except OSError as e:
            raise DestinationError(f"Cannot read {FILENAME}: {e}") from e
        try:
            data = json.loads(raw)
        except ValueError as e:
            raise DestinationError(f"{FILENAME} is not valid JSON: {e}") from e
        if not isinstance(data, dict):
            raise DestinationError(f"{FILENAME} must be a JSON object")
        if data.get("version") != VERSION:
            raise DestinationError(
                f"{FILENAME} has unsupported version {data.get('version')!r}")
        destinations = []
        invalid: list = []
        raw_destinations = data.get("destinations", [])
        if not isinstance(raw_destinations, list):
            raw_destinations = []
        seen_ids: set[str] = set()
        for index, item in enumerate(raw_destinations):
            parsed = _parse_destination(item)
            if parsed is not None and parsed.id in seen_ids:
                log.warning("[Notify] ignoring duplicate destination id %r; "
                            "keeping the first one", parsed.id)
                invalid.append(item)
            elif parsed is not None:
                seen_ids.add(parsed.id)
                destinations.append(parsed)
            else:
                ident = item.get("id") if isinstance(item, dict) else None
                transport = item.get("transport") if isinstance(item, dict) else None
                log.warning("[Notify] ignoring damaged destination record #%d (id=%r, transport=%r); "
                            "it is kept for repair", index, ident, transport)
                invalid.append(item)
        commands = data.get("commands_destination")
        if not isinstance(commands, dict):
            commands = {}
        migrated_raw = data.get("migrated_channels")
        migrated: dict[str, object] = {}
        if isinstance(migrated_raw, dict):
            for plugin_id, value in migrated_raw.items():
                if not isinstance(plugin_id, str):
                    continue
                if value is True:
                    migrated[plugin_id] = True
                    continue
                if isinstance(value, dict):
                    users_raw = value.get("users")
                    users_map = {str(u): True for u, done in (users_raw.items()
                                                             if isinstance(users_raw, dict) else ())
                                 if isinstance(u, str) and done}
                    migrated[plugin_id] = {"shared": bool(value.get("shared")),
                                           "users": users_map}
        result = {
            "version": VERSION,
            "secret_aad_version": data.get("secret_aad_version"),
            "destinations": destinations,
            "invalid_destinations": invalid,
            "commands_destination": {str(k): str(v) for k, v in commands.items()
                                     if isinstance(k, str) and isinstance(v, str) and v},
            "migrated_channels": migrated,
        }
        if result["secret_aad_version"] != SECRET_AAD_VERSION:
            changed = False
            for dest in destinations:
                for key, envelope in list(dest.secrets.items()):
                    if _migrate_dest_secret(dest, key, envelope):
                        changed = True
            result["secret_aad_version"] = SECRET_AAD_VERSION
            if changed:
                try:
                    _save(result)
                except DestinationError as e:
                    log.warning("[Notify] could not save migrated destination secrets: %s", e)
        return result


def _save(data: dict) -> None:
    valid_ids = {d.id for d in data["destinations"]}
    invalid = [item for item in data.get("invalid_destinations", [])
               if not (isinstance(item, dict) and item.get("id") in valid_ids)]
    payload = {
        "version": VERSION,
        "secret_aad_version": SECRET_AAD_VERSION,
        "destinations": [d.to_json() for d in data["destinations"]] + invalid,
        "commands_destination": dict(data["commands_destination"]),
        "migrated_channels": dict(data["migrated_channels"]),
    }
    try:
        persistence._atomic_write(destinations_path(), json.dumps(payload, indent=2),
                                  mode=0o600)
    except OSError as e:
        raise DestinationError(f"Cannot write {FILENAME}: {e}") from e


def _host(host_obj=None):
    if host_obj is not None:
        return host_obj
    from plugins import host as plugin_host
    return plugin_host.host


# ── transport catalog ───────────────────────────────────────────────────────

def _field_info(field: manifest_mod.SettingField) -> dict:
    out: dict[str, Any] = {
        "key": field.key, "type": field.type, "label": field.label,
        "help": field.help, "placeholder": field.placeholder,
        "required": field.required, "secret": field.is_secret,
        "shareable": field.shareable,
        "visible_if": [c.to_dict() for c in field.visible_if],
    }
    if field.choices:
        out["choices"] = list(field.choices)
    if field.min is not None:
        out["min"] = field.min
    if field.max is not None:
        out["max"] = field.max
    if field.has_default:
        out["default"] = field.default
    return out


def _core_transport(key: str) -> dict:
    if key == "webpush":
        enabled = features.is_enabled("notify_webpush")
        return {
            "key": "webpush", "label": "Browser push",
            "help": "Notifications on this device, even when the app is closed.",
            "user_help": "Notifications on this device, even when the app is closed.",
            "plugin_id": "", "plugin_name": "Spooler", "version": "",
            "source": "core", "enabled": enabled,
            "state": "started" if enabled else "disabled", "error": None,
            "active": enabled, "supports_image": True, "user_configuration": False,
            "scopes": ["personal"], "shareable_fields": [],
            "shared_fields": [], "user_fields": [],
        }
    if key == "mqtt":
        enabled = features.is_enabled("notify_mqtt")
        configured = bool(config.get("mqtt.url"))
        active = enabled and configured
        return {
            "key": "mqtt", "label": "MQTT",
            "help": "Publishes each notification as JSON on spooler/notification and "
                    "the picture on spooler/notification/image; uses the broker under Settings → MQTT.",
            "user_help": "",
            "plugin_id": "", "plugin_name": "Spooler", "version": "",
            "source": "core", "enabled": enabled,
            "state": "started" if enabled else "disabled", "error": None,
            "active": active, "supports_image": True, "user_configuration": False,
            "scopes": ["shared"], "shareable_fields": [],
            "shared_fields": [], "user_fields": [],
        }
    raise DestinationError(f"Unknown core transport {key!r}")


def _plugin_transport(entry: dict, host_obj=None) -> dict:
    h = _host(host_obj)
    spec = None
    manifest = h.channel_manifest(entry["plugin_id"])
    if manifest is not None:
        spec = manifest.channel
    shared_fields = tuple(spec.shared_fields) if spec is not None else ()
    user_fields = tuple(spec.user_fields) if spec is not None else ()
    shareable = sorted(f.key for f in user_fields if f.shareable)
    scopes = ["shared"]
    if bool(entry.get("user_configuration", True)):
        scopes.append("personal")
    return {
        "key": entry["key"],
        "label": entry.get("label", entry["key"]),
        "help": entry.get("help", ""),
        "user_help": entry.get("user_help", ""),
        "plugin_id": entry.get("plugin_id", ""),
        "plugin_name": entry.get("plugin_name", ""),
        "version": entry.get("version", ""),
        "source": "plugin",
        "enabled": bool(entry.get("enabled")),
        "state": str(entry.get("state") or ""),
        "error": entry.get("error"),
        "active": bool(entry.get("active")),
        "supports_image": bool(entry.get("supports_image", True)),
        "user_configuration": bool(entry.get("user_configuration", True)),
        "scopes": scopes,
        "shareable_fields": shareable,
        "shared_fields": [_field_info(f) for f in shared_fields],
        "user_fields": [_field_info(f) for f in user_fields],
    }


def transport_catalog(host_obj=None, *, include_admin: bool = True) -> list[dict]:
    h = _host(host_obj)
    data = _load()
    counts: dict[str, int] = {}
    if include_admin:
        for dest in data["destinations"]:
            counts[dest.transport] = counts.get(dest.transport, 0) + 1
    out: list[dict] = []
    for key in ("webpush", "mqtt"):
        meta = _core_transport(key)
        if include_admin:
            meta["destination_count"] = counts.get(key, 0)
        if key == "mqtt" and include_admin:
            meta["commands_destination_id"] = None
        out.append(meta)
    for entry in h.channel_catalog():
        meta = _plugin_transport(entry, h)
        if include_admin:
            meta["destination_count"] = counts.get(meta["key"], 0)
            if meta["key"] == TELEGRAM:
                meta["commands_destination_id"] = data["commands_destination"].get(TELEGRAM)
        out.append(meta)
    return out


def transport_meta(key: str, host_obj=None) -> dict | None:
    for meta in transport_catalog(host_obj):
        if meta["key"] == key:
            return meta
    return None


def _spec_for(key: str, host_obj=None) -> manifest_mod.ChannelSpec | None:
    if key in ("webpush", "mqtt"):
        return None
    h = _host(host_obj)
    for entry in h.channel_catalog():
        if entry.get("key") == key:
            manifest = h.channel_manifest(entry["plugin_id"])
            return manifest.channel if manifest is not None else None
    return None


def _plugin_id_for(key: str, host_obj=None) -> str:
    if key in ("webpush", "mqtt"):
        return ""
    h = _host(host_obj)
    for entry in h.channel_catalog():
        if entry.get("key") == key:
            return str(entry.get("plugin_id") or "")
    return ""


def _transport_available(meta: dict, host_obj=None) -> tuple[bool, str]:
    if meta["source"] == "core":
        if meta["key"] == "webpush":
            return bool(features.is_enabled("notify_webpush")), "Browser push is turned off."
        if meta["key"] == "mqtt":
            if not features.is_enabled("notify_mqtt"):
                return False, "MQTT notifications are turned off."
            if not config.get("mqtt.url"):
                return False, "Set the MQTT broker under Settings → MQTT."
            return True, ""
    if not meta.get("enabled"):
        return False, "Transport is disabled."
    if not meta.get("active"):
        return False, "Transport is not running."
    return True, ""


def _transport_missing_reason(key: str) -> str:
    return f"Transport {key!r} is not installed."


# ── field validation and encryption ────────────────────────────────────────

def _is_present(field: manifest_mod.SettingField, value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def _scope_part(value: str) -> str:
    return urllib.parse.quote(str(value), safe="")


def _secret_scope(dest: Destination, key: str) -> str:
    """Versioned AAD scope binding a secret to its id, owner and transport."""
    return (f"destination:v2:{_scope_part(dest.id)}:{_scope_part(dest.owner)}:"
            f"{_scope_part(dest.transport)}:{_scope_part(key)}")


def _legacy_secret_scope(dest_id: str, key: str) -> str:
    """Scope used before owner/transport were bound; read only for migration."""
    return f"destination:{dest_id}:{key}"


def _migrate_dest_secret(dest: Destination, key: str, envelope: object) -> bool:
    """Re-encrypt one legacy-scope envelope under the bound scope (holds `_lock`)."""
    try:
        data_mod.decrypt_secret(SECRET_OWNER, _secret_scope(dest, key), envelope)
        return False
    except data_mod.PluginDataError:
        pass
    try:
        value = data_mod.decrypt_secret(
            SECRET_OWNER, _legacy_secret_scope(dest.id, key), envelope)
    except data_mod.PluginDataError:
        return False
    try:
        dest.secrets[key] = data_mod.encrypt_secret(
            SECRET_OWNER, _secret_scope(dest, key), value)
        diagnostics.register_plugin_secret(value)
        return True
    except (data_mod.PluginDataError, OSError) as e:
        log.warning("[Notify] could not migrate legacy secret %r for destination %s: %s",
                    key, dest.id, diagnostics.redact(str(e)))
        return False


def _decrypt_value(dest: Destination, key: str, envelope: object) -> str:
    """Decrypt a secret with the bound scope. Legacy envelopes are migrated on
    load; the old scope stays readable here for destinations built in memory."""
    try:
        return data_mod.decrypt_secret(SECRET_OWNER, _secret_scope(dest, key), envelope)
    except data_mod.PluginDataError:
        return data_mod.decrypt_secret(
            SECRET_OWNER, _legacy_secret_scope(dest.id, key), envelope)


def _decrypt(dest: Destination, field: manifest_mod.SettingField) -> str | None:
    envelope = dest.secrets.get(field.key)
    if envelope is None:
        return None
    try:
        value = _decrypt_value(dest, field.key, envelope)
    except data_mod.PluginDataError as e:
        log.warning("[Notify] destination %s secret %r: %s", dest.id, field.key, e)
        return None
    diagnostics.register_plugin_secret(value)
    return value


def _validate_value(field_def: manifest_mod.SettingField, raw: Any) -> Any:
    try:
        return manifest_mod.validate_value(field_def, raw)
    except manifest_mod.PluginError as e:
        raise DestinationError(str(e)) from None


def _check_url_value(value: Any, owner: str) -> None:
    try:
        url_policy.check_value(value, owner)
    except url_policy.UrlPolicyError as e:
        raise DestinationError(str(e)) from None


def _patch_fields(dest: Destination, fields: tuple[manifest_mod.SettingField, ...],
                  values: dict | None, clear: list | tuple = (),
                  host_obj=None) -> list[str]:
    if values is None:
        values = {}
    if not isinstance(values, dict):
        raise DestinationError("values must be an object")
    if not isinstance(clear, (list, tuple)) or any(not isinstance(k, str) for k in clear):
        raise DestinationError("clear must be a list of field names")
    by_key = {f.key: f for f in fields}
    changed: list[str] = []
    for key, raw in values.items():
        field_def = by_key.get(key)
        if field_def is None:
            raise DestinationError(
                f"destination {dest.transport!r} has no field {key!r}")
        if field_def.is_secret:
            if raw is None or raw == "":
                continue
            validated = _validate_value(field_def, raw)
            _check_url_value(validated, dest.owner)
            dest.secrets[key] = data_mod.encrypt_secret(
                SECRET_OWNER, _secret_scope(dest, key), str(validated))
            diagnostics.register_plugin_secret(str(validated))
            changed.append(key)
            continue
        if raw is None or raw == "":
            if field_def.required:
                _validate_value(field_def, raw)  # raises required
            if key in dest.values:
                del dest.values[key]
                changed.append(key)
            continue
        validated = _validate_value(field_def, raw)
        _check_url_value(validated, dest.owner)
        if dest.values.get(key) != validated:
            dest.values[key] = validated
            changed.append(key)
    for key in clear:
        field_def = by_key.get(key)
        if field_def is None:
            raise DestinationError(
                f"destination {dest.transport!r} has no field {key!r}")
        if field_def.is_secret:
            if key in dest.secrets:
                del dest.secrets[key]
                changed.append(key)
        elif key in dest.values:
            del dest.values[key]
            changed.append(key)
    return list(dict.fromkeys(changed))


def check_resolved_urls(dest: Destination, settings: dict, host_obj=None) -> None:
    """Re-check the URLs a destination will actually use at send time.

    Shared credentials borrowed from an admin-entered shared destination are
    skipped: the admin configured them, not the ordinary user."""
    spec = _spec_for(dest.transport, host_obj)
    if spec is None:
        return
    fields = spec.shared_fields if dest.owner == "" else spec.user_fields
    for field_def in fields:
        if dest.owner and dest.use_shared_credentials and field_def.shareable:
            continue
        _check_url_value(settings.get(field_def.key), dest.owner)


def _resolve_fields(dest: Destination, fields: tuple[manifest_mod.SettingField, ...],
                    *, shared_dest: Destination | None = None,
                    host_obj=None) -> tuple[dict, list]:
    settings: dict[str, Any] = {}
    missing: list[str] = []
    shared_settings: dict[str, Any] = {}
    if shared_dest is not None:
        shared_spec = _spec_for(shared_dest.transport, host_obj)
        # Callers pass shared_dest only for the same plugin transport.
        if shared_spec is not None:
            shared_settings = _resolve_fields(
                shared_dest, shared_spec.shared_fields, host_obj=host_obj)[0]
    for field_def in fields:
        value: Any
        if shared_dest is not None and field_def.shareable:
            value = shared_settings.get(field_def.key)
        elif field_def.is_secret:
            value = _decrypt(dest, field_def)
        else:
            if field_def.key in dest.values:
                value = dest.values[field_def.key]
            elif field_def.has_default:
                value = field_def.default
            else:
                value = None
        settings[field_def.key] = value
        if field_def.required and not _is_present(field_def, value):
            missing.append(field_def.key)
    return settings, missing


def _shareable_configured(dest: Destination, spec: manifest_mod.ChannelSpec | None,
                          host_obj=None) -> bool:
    if spec is None:
        return False
    shareable = [f for f in spec.shared_fields if f.shareable]
    if not shareable:
        return False
    settings, _missing = _resolve_fields(dest, tuple(shareable), host_obj=host_obj)
    return any(_is_present(f, settings.get(f.key)) for f in shareable)


def _shared_source(data: dict, transport: str) -> Destination | None:
    for dest in data["destinations"]:
        if dest.owner == "" and dest.transport == transport and dest.share_credentials:
            return dest
    return None


def _source_available(source: Destination | None, spec: manifest_mod.ChannelSpec | None,
                      host_obj=None) -> bool:
    if source is None or not source.enabled or not source.share_credentials:
        return False
    return _shareable_configured(source, spec, host_obj)


def resolve(dest: Destination, host_obj=None, data: dict | None = None) -> tuple[dict, bool, str]:
    """Effective settings for a destination, whether required fields are set, and why not."""
    store = data if data is not None else _load()
    meta = transport_meta(dest.transport, host_obj)
    if dest.transport in ("webpush", "mqtt"):
        if dest.transport == "mqtt":
            configured = bool(config.get("mqtt.url"))
            return {}, configured, "" if configured else "Set the MQTT broker under Settings → MQTT."
        return {}, False, "Browser push is configured by browser devices, not a destination."
    if meta is None:
        return {}, False, _transport_missing_reason(dest.transport)
    spec = _spec_for(dest.transport, host_obj)
    if spec is None:
        return {}, False, _transport_missing_reason(dest.transport)
    if dest.owner == "":
        fields = spec.shared_fields
        settings, missing = _resolve_fields(dest, fields, host_obj=host_obj)
        if missing:
            return settings, False, "Fill in this destination's settings first."
        return settings, True, ""
    source = _shared_source(store, dest.transport) if dest.use_shared_credentials else None
    if dest.use_shared_credentials and not _source_available(source, spec, host_obj):
        fields = spec.user_fields
        settings = {}
        # Still expose the destination's own values; only borrowing failed.
        own_settings, _ = _resolve_fields(dest, fields, host_obj=host_obj)
        settings.update(own_settings)
        return settings, False, "Shared credentials are unavailable."
    settings, missing = _resolve_fields(
        dest, spec.user_fields, host_obj=host_obj,
        shared_dest=source if dest.use_shared_credentials else None)
    if missing:
        return settings, False, "Fill in this destination's settings first."
    return settings, True, ""


def _field_view(field_def: manifest_mod.SettingField, dest: Destination | None,
                spec: manifest_mod.ChannelSpec | None = None,
                shared_dest: Destination | None = None) -> dict:
    entry = _field_info(field_def)
    entry.update({"value": "", "set": False, "error": None, "borrowed": False,
                  "fallback_set": False, "shared_value": None})
    if dest is None:
        if field_def.is_secret:
            entry["value"] = ""
        elif field_def.has_default:
            entry["value"] = field_def.default
        return entry
    if field_def.is_secret:
        envelope = dest.secrets.get(field_def.key)
        if envelope is None:
            entry["set"] = False
            entry["error"] = None
        else:
            try:
                value = _decrypt_value(dest, field_def.key, envelope)
                diagnostics.register_plugin_secret(value)
                entry["set"] = True
                entry["error"] = None
            except data_mod.PluginDataError as e:
                entry["set"] = False
                entry["error"] = str(e)
        entry["value"] = ""
        if field_def.shareable and shared_dest is not None:
            shared_envelope = shared_dest.secrets.get(field_def.key)
            if shared_envelope is not None:
                try:
                    _decrypt_value(shared_dest, field_def.key, shared_envelope)
                    entry["fallback_set"] = bool(dest.use_shared_credentials)
                    entry["borrowed"] = bool(dest.use_shared_credentials)
                except data_mod.PluginDataError:
                    entry["fallback_set"] = False
    else:
        own_value = dest.values.get(
            field_def.key, field_def.default if field_def.has_default else "")
        borrowed_value = None
        if field_def.shareable and shared_dest is not None:
            borrowed_value = shared_dest.values.get(
                field_def.key, field_def.default if field_def.has_default else None)
            entry["shared_value"] = borrowed_value
            entry["fallback_set"] = bool(dest.use_shared_credentials
                                         and _is_present(field_def, borrowed_value))
            entry["borrowed"] = bool(dest.use_shared_credentials
                                     and _is_present(field_def, borrowed_value))
        entry["value"] = (borrowed_value if entry["borrowed"] else own_value)
        entry["set"] = _is_present(field_def, entry["value"])
    if field_def.shareable:
        entry["fallback_shared"] = True
    return entry


def _fields_view(dest: Destination | None, transport: str, scope: str,
                 host_obj=None, data: dict | None = None) -> list[dict]:
    spec = _spec_for(transport, host_obj)
    if spec is None:
        return []
    fields = spec.shared_fields if scope == "shared" else spec.user_fields
    store = data if data is not None else _load()
    source = _shared_source(store, transport) if scope == "personal" else None
    return [_field_view(f, dest, spec, source) for f in fields]


def _borrowers(data: dict, transport: str, shared_id: str) -> int:
    source = _shared_source(data, transport)
    if source is None or source.id != shared_id:
        return 0
    return sum(1 for d in data["destinations"]
               if d.transport == transport and d.owner != ""
               and d.use_shared_credentials)


def _commands_used_by(data: dict, dest_id: str) -> list[str]:
    return sorted(k for k, v in data["commands_destination"].items() if v == dest_id)


def describe(dest: Destination, host_obj=None, data: dict | None = None) -> dict:
    store = data if data is not None else _load()
    meta = transport_meta(dest.transport, host_obj)
    if meta is None:
        return {
            "id": dest.id, "transport": dest.transport, "name": dest.name,
            "owner": dest.owner, "enabled": dest.enabled,
            "share_credentials": dest.share_credentials,
            "use_shared_credentials": dest.use_shared_credentials,
            "fields": [], "configured": False, "active": False,
            "state": "unavailable", "reason": _transport_missing_reason(dest.transport),
            "transport_label": dest.transport, "supports_image": False,
            "available": False, "borrowers": 0,
            "share_credentials_supported": False,
            "shared_credentials_available": False,
            "commands_used_by": _commands_used_by(store, dest.id),
        }
    available, unavailable_reason = _transport_available(meta, host_obj)
    _settings, configured, reason = resolve(dest, host_obj, store)
    if not available:
        reason = unavailable_reason or reason
    if not configured and not reason:
        reason = "Fill in this destination's settings first."
    if not available:
        state = "unavailable"
    elif not configured:
        state = "unconfigured"
    elif not dest.enabled:
        state = "off"
    else:
        state = "on"
    source = _shared_source(store, dest.transport) if dest.owner else None
    spec = _spec_for(dest.transport, host_obj)
    return {
        "id": dest.id, "transport": dest.transport, "name": dest.name,
        "owner": dest.owner, "enabled": dest.enabled,
        "share_credentials": dest.share_credentials,
        "use_shared_credentials": dest.use_shared_credentials,
        "fields": _fields_view(dest, dest.transport,
                               "shared" if dest.owner == "" else "personal",
                               host_obj, store),
        "configured": configured, "active": available and configured and dest.enabled,
        "state": state, "reason": reason or None,
        "transport_label": meta.get("label", dest.transport),
        "supports_image": bool(meta.get("supports_image", True)),
        "available": available,
        "borrowers": (_borrowers(store, dest.transport, dest.id)
                      if dest.owner == "" else 0),
        "share_credentials_supported": bool(meta.get("shareable_fields")),
        "shared_credentials_available": bool(
            dest.owner and _source_available(source, spec, host_obj)),
        "commands_used_by": _commands_used_by(store, dest.id),
    }


# ── destination CRUD ────────────────────────────────────────────────────────

def list_destinations(owner: str = "", host_obj=None) -> list[dict]:
    data = _load()
    return [describe(d, host_obj, data) for d in data["destinations"] if d.owner == owner]


def get_destination(dest_id: str, owner: str | None = None) -> Destination | None:
    dest = next((d for d in _load()["destinations"] if d.id == dest_id), None)
    if dest is None or (owner is not None and dest.owner != owner):
        return None
    return dest


def any_shared_destination(transport: str) -> bool:
    return any(d.owner == "" and d.transport == transport and d.enabled
               for d in _load()["destinations"])


def any_shared_configured(transport: str, host_obj=None) -> bool:
    data = _load()
    for dest in data["destinations"]:
        if dest.owner == "" and dest.transport == transport:
            _settings, configured, _reason = resolve(dest, host_obj, data)
            if configured:
                return True
    return False


def active_shared_transport_keys(host_obj=None) -> list[str]:
    data = _load()
    keys: set[str] = set()
    for dest in data["destinations"]:
        if dest.owner != "" or not dest.enabled:
            continue
        meta = transport_meta(dest.transport, host_obj)
        if meta is None:
            continue
        available, _reason = _transport_available(meta, host_obj)
        if not available:
            continue
        _settings, configured, _reason = resolve(dest, host_obj, data)
        if configured:
            keys.add(dest.transport)
    return sorted(keys)


def _obj(owner: str = "", host_obj=None) -> list[Destination]:
    return [d for d in _load()["destinations"] if d.owner == owner]


def shared_destinations(host_obj=None) -> list[Destination]:
    return _obj("", host_obj)


def personal_destinations(owner: str) -> list[Destination]:
    return _obj(owner)


def _new_id(existing: set[str]) -> str:
    while True:
        candidate = "dst_" + uuid.uuid4().hex[:12]
        if candidate not in existing:
            return candidate


def _check_scope(meta: dict, owner: str, transport: str) -> None:
    if transport == "webpush":
        raise DestinationError(
            "Browser push devices are registered in the browser, not added as destinations.")
    scope = "shared" if owner == "" else "personal"
    if scope not in meta.get("scopes", []):
        if transport == "mqtt":
            raise DestinationError("MQTT destinations are shared only.")
        raise DestinationError(
            f"{meta.get('label', transport)} does not support {scope} destinations.")


def create_destination(transport: str, name: str, *, owner: str = "",
                       enabled: bool = True, share_credentials: bool = False,
                       use_shared_credentials: bool = False,
                       values: dict | None = None, clear: list | tuple = (),
                       host_obj=None, legacy: bool = False) -> tuple[Destination, list[str]]:
    owner = owner.strip() if isinstance(owner, str) else ""
    meta = transport_meta(transport, host_obj)
    if meta is None:
        raise DestinationError(f"Unknown transport {transport!r}.")
    _check_scope(meta, owner, transport)
    if not isinstance(name, str) or not name.strip():
        raise DestinationError("Give the destination a name.")
    name = name.strip()
    if len(name) > 80:
        raise DestinationError("Destination name is longer than 80 characters.")
    shareable = bool(meta.get("shareable_fields"))
    if owner != "":
        if share_credentials:
            raise DestinationError("Only a shared destination can share credentials.")
    else:
        if use_shared_credentials:
            raise DestinationError("Only a personal destination can use shared credentials.")
    if share_credentials and not shareable:
        raise DestinationError(f"{meta['label']} has no shareable credentials.")
    if use_shared_credentials and not shareable:
        raise DestinationError(f"{meta['label']} has no shareable credentials.")
    if owner != "" and use_shared_credentials:
        spec_now = _spec_for(transport, host_obj)
        shareable_keys = {f.key for f in (spec_now.user_fields if spec_now else ())
                          if f.shareable}
        if values:
            supplied = [key for key in shareable_keys
                        if key in values and values.get(key) not in ("", None)]
            if supplied:
                raise DestinationError(
                    f"{supplied[0]!r} is shareable; while using shared credentials it "
                    "comes from the shared destination.")

    with _lock:
        data = _load()
        if owner == "" and share_credentials:
            other = next((d for d in data["destinations"]
                          if d.owner == "" and d.transport == transport
                          and d.share_credentials), None)
            if other is not None:
                raise DestinationConflict(
                    f"“{other.name}” already shares {meta['label']} credentials. "
                    "Turn sharing off there first.")
        spec = _spec_for(transport, host_obj)
        if owner != "" and use_shared_credentials and not legacy:
            source = _shared_source(data, transport)
            if not _source_available(source, spec, host_obj):
                raise DestinationError(
                    f"A shared {meta['label']} destination must share configured "
                    "credentials before a personal destination can use them.")
        dest = Destination(
            id=_new_id({d.id for d in data["destinations"]}),
            transport=transport, name=name, owner=owner,
            enabled=bool(enabled), share_credentials=bool(share_credentials),
            use_shared_credentials=bool(use_shared_credentials))
        fields = tuple(spec.shared_fields if owner == "" else spec.user_fields) if spec else ()
        changed = _patch_fields(dest, fields, values, clear, host_obj)
        data["destinations"].append(dest)
        _save(data)
        return dest, changed


def update_destination(dest_id: str, *, owner: str | None = None,
                       name: str | None = None, enabled: bool | None = None,
                       share_credentials: bool | None = None,
                       use_shared_credentials: bool | None = None,
                       values: dict | None = None, clear: list | tuple = (),
                       confirm_borrowers: bool = False, host_obj=None,
                       legacy: bool = False) -> tuple[Destination, list[str]]:
    with _lock:
        data = _load()
        dest = next((d for d in data["destinations"] if d.id == dest_id), None)
        if dest is None or (owner is not None and dest.owner != owner):
            raise DestinationNotFound("Destination not found.")
        meta = transport_meta(dest.transport, host_obj)
        if meta is None:
            if (share_credentials or use_shared_credentials
                    or (values is not None and values) or clear):
                raise DestinationError(_transport_missing_reason(dest.transport))
            spec = None
            label = dest.transport
            meta = {"label": label, "shareable_fields": []}
        else:
            label = meta.get("label", dest.transport)
            spec = _spec_for(dest.transport, host_obj)
        shareable = bool(meta.get("shareable_fields"))
        borrowers = (_borrowers(data, dest.transport, dest.id)
                     if dest.owner == "" and dest.share_credentials else 0)
        if borrowers and not confirm_borrowers:
            shareable_shared = {f.key for f in (spec.shared_fields if spec else ())
                                if f.shareable}
            disabled_now = enabled is False and dest.enabled
            clearing = bool(shareable_shared.intersection(clear))
            if values:
                for key in shareable_shared:
                    if key not in values:
                        continue
                    f_def = spec.shared_field(key) if spec else None
                    if f_def is not None and f_def.is_secret:
                        continue
                    if values[key] in ("", None):
                        clearing = True
                        break
            if disabled_now or clearing:
                commands = _commands_used_by(data, dest.id)
                raise DestinationConflict(
                    f"{borrowers} personal destination(s) use these credentials "
                    "and will become not configured.", borrowers=borrowers,
                    commands=commands)
        if (dest.owner != "" and (use_shared_credentials is True or dest.use_shared_credentials)
                and not legacy and values and spec is not None):
            shareable_keys = {f.key for f in spec.user_fields if f.shareable}
            supplied = [key for key in shareable_keys
                        if key in values and values.get(key) not in ("", None)]
            if supplied:
                raise DestinationError(
                    f"{supplied[0]!r} is shareable; while using shared credentials it "
                    "comes from the shared destination.")
        if name is not None:
            if not isinstance(name, str) or not name.strip():
                raise DestinationError("Give the destination a name.")
            if len(name.strip()) > 80:
                raise DestinationError("Destination name is longer than 80 characters.")
            dest.name = name.strip()
        if enabled is not None:
            if not isinstance(enabled, bool):
                raise DestinationError("enabled must be true or false")
            dest.enabled = enabled
        if share_credentials is not None:
            if dest.owner != "":
                if share_credentials:
                    raise DestinationError("Only a shared destination can share credentials.")
            elif share_credentials and not shareable:
                raise DestinationError(f"{meta['label']} has no shareable credentials.")
            elif share_credentials and not dest.share_credentials:
                other = next((d for d in data["destinations"]
                              if d.id != dest.id and d.owner == "" and d.transport == dest.transport
                              and d.share_credentials), None)
                if other is not None:
                    raise DestinationConflict(
                        f"“{other.name}” already shares {meta['label']} credentials. "
                        "Turn sharing off there first.")
            elif (not share_credentials and dest.share_credentials):
                borrowers = _borrowers(data, dest.transport, dest.id)
                if borrowers and not confirm_borrowers and not legacy:
                    commands = _commands_used_by(data, dest.id)
                    raise DestinationConflict(
                        f"{borrowers} personal destination(s) use these credentials "
                        "and will become not configured.", borrowers=borrowers,
                        commands=commands)
            dest.share_credentials = share_credentials
        if use_shared_credentials is not None:
            if dest.owner == "":
                if use_shared_credentials:
                    raise DestinationError("Only a personal destination can use shared credentials.")
            elif use_shared_credentials and not shareable:
                raise DestinationError(f"{meta['label']} has no shareable credentials.")
            elif use_shared_credentials and not dest.use_shared_credentials and not legacy:
                source = _shared_source(data, dest.transport)
                if not _source_available(source, spec, host_obj):
                    raise DestinationError(
                        f"A shared {meta['label']} destination must share configured "
                        "credentials before this destination can use them.")
            dest.use_shared_credentials = use_shared_credentials
        fields = tuple(spec.shared_fields if dest.owner == "" else spec.user_fields) if spec else ()
        changed = _patch_fields(dest, fields, values, clear, host_obj)
        _save(data)
        return dest, changed


def delete_destination(dest_id: str, *, owner: str | None = None,
                       confirm_borrowers: bool = False, host_obj=None) -> dict:
    with _lock:
        data = _load()
        dest = next((d for d in data["destinations"] if d.id == dest_id), None)
        if dest is None or (owner is not None and dest.owner != owner):
            raise DestinationNotFound("Destination not found.")
        if dest.owner == "" and dest.share_credentials:
            borrowers = _borrowers(data, dest.transport, dest.id)
            if borrowers and not confirm_borrowers:
                commands = _commands_used_by(data, dest.id)
                raise DestinationConflict(
                    f"{borrowers} personal destination(s) use these credentials "
                    "and will become not configured.", borrowers=borrowers,
                    commands=commands)
        data["destinations"] = [d for d in data["destinations"] if d.id != dest_id]
        cleared = [k for k, v in list(data["commands_destination"].items()) if v == dest_id]
        for key in cleared:
            del data["commands_destination"][key]
        _save(data)
        return {"ok": True, "commands_cleared": sorted(cleared)}


def remove_owner(owner: str) -> int:
    if not owner:
        return 0
    with _lock:
        data = _load()
        keep = [d for d in data["destinations"] if d.owner != owner]
        count = len(data["destinations"]) - len(keep)
        if not count:
            return 0
        data["destinations"] = keep
        _save(data)
        return count


def remove_transport(transport: str) -> int:
    with _lock:
        data = _load()
        ids = {d.id for d in data["destinations"] if d.transport == transport}
        keep = [d for d in data["destinations"] if d.transport != transport]
        count = len(data["destinations"]) - len(keep)
        for key in [k for k, v in list(data["commands_destination"].items()) if v in ids]:
            del data["commands_destination"][key]
        if count or ids:
            data["destinations"] = keep
            _save(data)
        return count


def destination_count_for_transport(transport: str) -> int:
    return sum(1 for d in _load()["destinations"] if d.transport == transport)


# ── Telegram commands destination choice ───────────────────────────────────

def commands_destination_id(transport: str = TELEGRAM) -> str | None:
    return _load()["commands_destination"].get(transport)


def set_commands_destination(transport: str, destination_id: str | None,
                             host_obj=None) -> str | None:
    if transport != TELEGRAM:
        raise DestinationError(f"{transport!r} has no commands destination.")
    with _lock:
        data = _load()
        if not destination_id:
            data["commands_destination"].pop(transport, None)
            _save(data)
            return None
        dest = next((d for d in data["destinations"] if d.id == destination_id), None)
        if dest is None or dest.owner != "" or dest.transport != transport:
            raise DestinationError("Choose a shared Telegram destination.")
        data["commands_destination"][transport] = destination_id
        _save(data)
        return destination_id


def commands_settings(transport: str = TELEGRAM, host_obj=None) -> dict:
    data = _load()
    dest_id = data["commands_destination"].get(transport)
    if not dest_id:
        return {}
    dest = next((d for d in data["destinations"] if d.id == dest_id), None)
    if dest is None or dest.owner != "" or dest.transport != transport or not dest.enabled:
        return {}
    meta = transport_meta(transport, host_obj)
    if meta is None:
        return {}
    available, _reason = _transport_available(meta, host_obj)
    if not available:
        return {}
    settings, configured, _reason = resolve(dest, host_obj, data)
    return settings if configured else {}


def channel_shared_settings(channel_key: str, host_obj=None) -> dict:
    if channel_key == TELEGRAM:
        return commands_settings(TELEGRAM, host_obj)
    data = _load()
    dests = [d for d in data["destinations"]
             if d.owner == "" and d.transport == channel_key]
    if len(dests) != 1 or not dests[0].enabled:
        return {}
    meta = transport_meta(channel_key, host_obj)
    if meta is None:
        return {}
    available, _ = _transport_available(meta, host_obj)
    if not available:
        return {}
    settings, configured, _ = resolve(dests[0], host_obj, data)
    return settings if configured else {}


# ── delivery targets ────────────────────────────────────────────────────────

def active_shared_targets(host_obj=None) -> list[tuple[Destination, dict]]:
    data = _load()
    out: list[tuple[Destination, dict]] = []
    for dest in data["destinations"]:
        if dest.owner != "" or not dest.enabled:
            continue
        meta = transport_meta(dest.transport, host_obj)
        if meta is None:
            continue
        available, _reason = _transport_available(meta, host_obj)
        if not available:
            continue
        settings, configured, _ = resolve(dest, host_obj, data)
        if configured:
            out.append((dest, settings))
    return out


def active_personal_targets(owner: str, host_obj=None) -> list[tuple[Destination, dict]]:
    data = _load()
    out: list[tuple[Destination, dict]] = []
    for dest in data["destinations"]:
        if dest.owner != owner or not dest.enabled:
            continue
        meta = transport_meta(dest.transport, host_obj)
        if meta is None:
            continue
        available, _reason = _transport_available(meta, host_obj)
        if not available:
            continue
        settings, configured, _ = resolve(dest, host_obj, data)
        if configured:
            out.append((dest, settings))
    return out


def users_with_destinations(host_obj=None) -> list[str]:
    data = _load()
    owners: set[str] = set()
    for dest in data["destinations"]:
        if dest.owner == "" or not dest.enabled:
            continue
        meta = transport_meta(dest.transport, host_obj)
        if meta is None:
            continue
        available, _ = _transport_available(meta, host_obj)
        if not available:
            continue
        _settings, configured, _ = resolve(dest, host_obj, data)
        if configured:
            owners.add(dest.owner)
    return sorted(owners)


def active_destinations(transport: str, owner: str = "", host_obj=None) -> list[tuple[Destination, dict]]:
    targets = active_shared_targets(host_obj) if owner == "" else active_personal_targets(owner, host_obj)
    return [(dest, settings) for dest, settings in targets if dest.transport == transport]


def single_shared(transport: str, host_obj=None) -> Destination | None:
    dests = [d for d in _load()["destinations"]
             if d.owner == "" and d.transport == transport]
    if len(dests) > 1:
        raise DestinationConflict(
            f"More than one shared {transport} destination exists; use Shared destinations.")
    return dests[0] if dests else None


def single_personal(owner: str, transport: str, host_obj=None) -> Destination | None:
    dests = [d for d in _load()["destinations"]
             if d.owner == owner and d.transport == transport]
    if len(dests) > 1:
        raise DestinationConflict(
            f"More than one {transport} destination exists; use Notifications → destinations.")
    return dests[0] if dests else None


# ── legacy channel API compatibility ────────────────────────────────────────

def _old_fallback_keys(spec: manifest_mod.ChannelSpec) -> set[str]:
    # Old implicit fallback was on optional-in-TOML/required-in-practice fields such
    # as the Telegram bot token; a legacy manifest also marks it with fallback_shared.
    return {f.key for f in spec.user_fields
            if f.shareable and (f.legacy_fallback or f.required)}


def legacy_shared_update(transport: str, values: dict, clear: list | tuple = (),
                         host_obj=None) -> list[str]:
    if transport in ("webpush", "mqtt"):
        raise DestinationError(
            f"Channel {transport!r} is configured on its own settings page.")
    meta = transport_meta(transport, host_obj)
    if meta is None:
        raise DestinationError(f"Unknown channel {transport!r}.")
    dest = single_shared(transport, host_obj)
    spec = _spec_for(transport, host_obj)
    fallback = _old_fallback_keys(spec) if spec else set()
    chosen_id = dest.id if dest is not None else None
    if dest is None:
        share = bool(fallback and any(
            key in values and values.get(key) not in ("", None) for key in fallback))
        created, changed = create_destination(
            transport, meta["label"], owner="", enabled=True,
            share_credentials=share, values=values, clear=clear,
            host_obj=host_obj, legacy=True)
        chosen_id = created.id
    else:
        _dest, changed = update_destination(
            dest.id, owner="", values=values, clear=clear,
            host_obj=host_obj, legacy=True)
    if spec is not None and spec.key == TELEGRAM and chosen_id and not commands_destination_id(TELEGRAM):
        set_commands_destination(TELEGRAM, chosen_id, host_obj)
    return changed


def legacy_my_update(user: str, transport: str, enabled: bool | None = None,
                     values: dict | None = None, clear: list | tuple = (),
                     host_obj=None) -> list[str]:
    meta = transport_meta(transport, host_obj)
    if (meta is None or transport in ("webpush", "mqtt")
            or "personal" not in meta.get("scopes", [])):
        raise DestinationError("Unknown channel.")
    if meta.get("state") != "started" or not meta.get("enabled"):
        raise DestinationError("Unknown channel.")
    dest = single_personal(user, transport, host_obj)
    spec = _spec_for(transport, host_obj)
    if dest is None:
        fallback = _old_fallback_keys(spec) if spec else set()
        supplied_own = any(
            key in (values or {}) and (values or {}).get(key) not in ("", None)
            for key in fallback)
        use = bool(fallback and not supplied_own)
        _dest, changed = create_destination(
            transport, meta["label"], owner=user,
            enabled=bool(enabled) if enabled is not None else False,
            use_shared_credentials=use, values=values, clear=clear,
            host_obj=host_obj, legacy=True)
        return changed
    shareable_keys = {f.key for f in (spec.user_fields if spec else ()) if f.shareable}
    own_shareable = bool(values and any(
        key in values and values.get(key) not in ("", None) for key in shareable_keys))
    _dest, changed = update_destination(
        dest.id, owner=user,
        enabled=enabled if enabled is not None else None,
        use_shared_credentials=False if own_shareable else None,
        values=values, clear=clear, host_obj=host_obj, legacy=True)
    return changed


# ── migration from the 2.5 plugin-data/channels.json files ──────────────────

def _raw_record_values(record: dict | None) -> dict:
    if not isinstance(record, dict):
        return {}
    raw = record.get("values")
    return raw if isinstance(raw, dict) else {}


def _raw_secret_keys(record: dict | None) -> set[str]:
    if not isinstance(record, dict):
        return set()
    raw = record.get("secrets")
    return set(raw.keys()) if isinstance(raw, dict) else set()


def _migration_marker(value: object) -> dict | bool | None:
    if value is True:
        return True
    if isinstance(value, dict):
        users = value.get("users")
        return {"shared": bool(value.get("shared")),
                "users": {str(u): True for u, done in (users.items()
                                                       if isinstance(users, dict) else ())
                          if isinstance(u, str) and done}}
    return None


def migrate_from_channels(found, host_obj=None) -> int:
    """Turn old plugin-data/<id>/channels.json records into destinations once per record.

    Markers in ``notification-destinations.json`` are per plugin, shared record
    and user record. A marker is set only after that record was read and
    imported successfully, so a missing plugin or a failed record is retried
    on the next start without duplicating the records that already succeeded.
    """
    with _lock:
        data = _load()
        existing_ids = {d.id for d in data["destinations"]}
        markers = data["migrated_channels"]
        added = 0
        changed = False
        for m in found:
            spec = m.channel
            if spec is None:
                continue
            previous = markers.get(m.id)
            if previous is True:
                continue
            marker = _migration_marker(previous) or {"shared": False, "users": {}}
            assert isinstance(marker, dict)
            markers[m.id] = marker
            path = data_mod.plugin_data_dir(m.id) / data_mod.CHANNELS_FILE
            if not path.exists():
                if not marker["shared"]:
                    marker["shared"] = True
                    changed = True
                continue
            try:
                channel_data = data_mod.ChannelData(m.id, spec)
                raw = channel_data._load()
                shared_eff = channel_data.shared_effective()
                fallback = _old_fallback_keys(spec)
            except Exception as e:
                log.warning("[Notify] could not migrate %s channel data: %s: %s",
                            m.id, type(e).__name__, diagnostics.redact(str(e)))
                continue

            shared_value = raw.get("shared")
            shared_raw: dict = shared_value if isinstance(shared_value, dict) else {}
            shared_values_value = shared_raw.get("values")
            shared_raw_values: dict = (shared_values_value
                                       if isinstance(shared_values_value, dict) else {})
            shared_secrets_raw = shared_raw.get("secrets")
            shared_secret_keys = (set(shared_secrets_raw.keys())
                                  if isinstance(shared_secrets_raw, dict) else set())
            unreadable = [f.key for f in spec.shared_fields
                          if f.is_secret and f.key in shared_secret_keys
                          and shared_eff.get(f.key) is None]
            if unreadable:
                log.warning("[Notify] %s channel secret %r could not be decrypted; "
                            "migrating the record without it", m.id, unreadable[0])

            users_value = raw.get("users")
            raw_users: dict = users_value if isinstance(users_value, dict) else {}
            shared_values = {}
            shared_secrets = {}
            for f in spec.shared_fields:
                if f.key in shared_raw_values:
                    shared_values[f.key] = shared_raw_values[f.key]
                if f.is_secret and shared_eff.get(f.key) is not None:
                    shared_secrets[f.key] = shared_eff[f.key]
            shared_values = {k: v for k, v in shared_values.items() if v not in ("", None)}

            def shared_has_value(key: str, eff=shared_eff, keys=shared_secret_keys,
                                 raw=shared_raw_values) -> bool:
                return (eff.get(key) not in (None, "")
                        or key in keys
                        or (key in raw and raw[key] not in ("", None)))

            relied_users: set[str] = set()
            for user, record in raw_users.items():
                if not isinstance(record, dict):
                    continue
                raw_vals = _raw_record_values(record)
                raw_secs = _raw_secret_keys(record)
                for key in fallback:
                    shared_field = next((f for f in spec.shared_fields if f.key == key), None)
                    if (key not in raw_vals and key not in raw_secs
                            and shared_field is not None and shared_has_value(key)):
                        relied_users.add(user)

            fallback_configured = any(shared_has_value(key) for key in fallback)
            share_credentials = bool(fallback and fallback_configured)
            if relied_users:
                share_credentials = True

            if not marker["shared"]:
                migrated_shared_id = None
                if shared_values or shared_secrets or shared_raw_values or shared_secret_keys:
                    dest = Destination(
                        id=_new_id(existing_ids),
                        transport=spec.key, name=spec.label, owner="",
                        enabled=True, share_credentials=share_credentials)
                    existing_ids.add(dest.id)
                    try:
                        _patch_fields(dest, tuple(spec.shared_fields), shared_values, [], host_obj)
                        for key, value in shared_secrets.items():
                            dest.secrets[key] = data_mod.encrypt_secret(
                                SECRET_OWNER, _secret_scope(dest, key), str(value))
                            diagnostics.register_plugin_secret(str(value))
                        data["destinations"].append(dest)
                        migrated_shared_id = dest.id
                        marker["shared"] = True
                        added += 1
                        changed = True
                    except Exception as e:
                        log.warning("[Notify] could not migrate shared %s destination: %s: %s",
                                    spec.key, type(e).__name__, diagnostics.redact(str(e)))
                else:
                    marker["shared"] = True
                    changed = True
                # Telegram commands follow the destination migrated from today's channel,
                # only in the start where that shared record was migrated.
                if (spec.key == TELEGRAM and migrated_shared_id is not None
                        and not data["commands_destination"].get(TELEGRAM)):
                    data["commands_destination"][TELEGRAM] = migrated_shared_id
                    changed = True

            for user, record in raw_users.items():
                if not isinstance(record, dict) or marker["users"].get(user):
                    continue
                raw_vals = _raw_record_values(record)
                raw_secs = _raw_secret_keys(record)
                secrets_value = record.get("secrets")
                user_secrets_raw: dict = (secrets_value
                                          if isinstance(secrets_value, dict) else {})
                use_shared = user in relied_users
                values = {}
                secrets = {}
                for f in spec.user_fields:
                    if use_shared and f.shareable:
                        continue
                    if f.key in raw_vals:
                        if raw_vals[f.key] not in ("", None):
                            values[f.key] = raw_vals[f.key]
                    elif f.key in raw_secs:
                        try:
                            own_value = channel_data._secret_effective(
                                channel_data._user_scope(user, f.key), f,
                                user_secrets_raw)
                        except Exception as e:
                            log.warning("[Notify] could not read %s secret %r for %s: %s: %s",
                                        m.id, f.key, user, type(e).__name__,
                                        diagnostics.redact(str(e)))
                            own_value = None
                        if own_value is not None:
                            secrets[f.key] = own_value
                        else:
                            log.warning("[Notify] %s channel secret %r for %s could not be "
                                        "decrypted; migrating the record without it",
                                        m.id, f.key, user)
                dest = Destination(
                    id=_new_id(existing_ids),
                    transport=spec.key, name=spec.label, owner=user,
                    enabled=bool(record.get("enabled")),
                    use_shared_credentials=use_shared)
                existing_ids.add(dest.id)
                try:
                    _patch_fields(dest, tuple(spec.user_fields), values, [], host_obj)
                    for key, value in secrets.items():
                        dest.secrets[key] = data_mod.encrypt_secret(
                            SECRET_OWNER, _secret_scope(dest, key), str(value))
                        diagnostics.register_plugin_secret(str(value))
                    data["destinations"].append(dest)
                    marker["users"][user] = True
                    added += 1
                    changed = True
                except Exception as e:
                    log.warning("[Notify] could not migrate %s channel for %s: %s: %s",
                                m.id, user, type(e).__name__, diagnostics.redact(str(e)))

        if changed:
            _save(data)
        if added:
            log.info("[Notify] migrated %d notification destination(s) from channel storage", added)
        return added
