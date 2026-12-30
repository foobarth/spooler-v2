"""Per-plugin settings, secrets and storage (#144 §7).

Code lives in ``DATA_DIR/plugins/<id>/``; everything this module owns lives in
``DATA_DIR/plugin-data/<id>/``: ``settings.json`` (public values),
``secrets.json`` (AES-256-GCM envelopes), ``storage.json`` (the bounded KV
store) and ``files/`` (larger plugin-owned files). The namespace survives an
upgrade and an uninstall; removing it is a separate, explicit action.

Secrets use one random 32-byte instance key at ``DATA_DIR/instance.key``,
HKDF-derived per plugin, with the plugin id, key name and version as AAD. The
key is created lazily with ``O_CREAT | O_EXCL`` on the first secret write.
This protects against casual file reading, secrets in logs/reports and secrets
reaching the browser. A plugin is trusted code in the same process and could
read ``instance.key`` itself: per-plugin keys stop accidents, not a hostile
plugin, and a backup that includes the key decrypts the secrets.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path

from binascii import Error as Base64Error

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

import diagnostics
import persistence

from . import manifest as manifest_mod

log = logging.getLogger(__name__)

PLUGIN_DATA_DIRNAME = "plugin-data"
SETTINGS_FILE = "settings.json"
SECRETS_FILE = "secrets.json"
STORAGE_FILE = "storage.json"
CHANNELS_FILE = "channels.json"
FILES_DIR = "files"
INSTANCE_KEY_NAME = "instance.key"
SECRETS_VERSION = 1
HKDF_INFO = b"spooler/plugin-secrets/v1"

MAX_STORAGE_BYTES = 1024 * 1024          # storage.json, per plugin
MAX_STORAGE_VALUE_BYTES = 64 * 1024      # one value
MAX_SECRET_LEN = manifest_mod.MAX_SECRET_LEN
MIN_SECRET_LEN = manifest_mod.MIN_SECRET_LEN

_locks: dict[Path, threading.RLock] = {}
_locks_lock = threading.Lock()
_instance_key_lock = threading.RLock()


class PluginDataError(ValueError):
    """A plugin's settings, secrets or storage call that cannot be done, with
    a message a person can act on."""


def plugin_data_root() -> Path:
    """``DATA_DIR/plugin-data``, resolved per call so tests can redirect it."""
    return persistence.DATA_DIR / PLUGIN_DATA_DIRNAME


def plugin_data_dir(plugin_id: str) -> Path:
    return plugin_data_root() / plugin_id


def instance_key_path() -> Path:
    return persistence.DATA_DIR / INSTANCE_KEY_NAME


def remove_plugin_data(plugin_id: str) -> None:
    """Delete one plugin's data namespace (explicit uninstall opt-in)."""
    path = plugin_data_dir(plugin_id)
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        raise PluginDataError(f"cannot remove plugin data for {plugin_id!r}: {e}") from e


def _lock_for(plugin_id: str) -> threading.RLock:
    path = plugin_data_dir(plugin_id)
    with _locks_lock:
        lock = _locks.get(path)
        if lock is None:
            lock = _locks[path] = threading.RLock()
        return lock


def _read_json(path: Path, what: str) -> dict:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise PluginDataError(f"cannot read {what} {path.name}: {e}") from e
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise PluginDataError(f"{what} {path.name} is not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise PluginDataError(f"{what} {path.name} must be a JSON object")
    return data


def _write_json(path: Path, data: dict, *, mode: int = 0o600) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        persistence._atomic_write(
            path, json.dumps(data, indent=2, ensure_ascii=False), mode=mode)
    except OSError as e:
        raise PluginDataError(f"cannot write {path.name}: {e}") from e


# ── instance key and secret envelopes ───────────────────────────────────────

def _read_instance_key(path: Path) -> bytes:
    raw = b""
    for attempt in range(10):
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            raise
        except OSError as e:
            raise PluginDataError(f"cannot read {INSTANCE_KEY_NAME}: {e}") from e
        if len(raw) == 32:
            return raw
        # Another process may have just created the file and still be writing
        # it; retry briefly before calling it damaged.
        if attempt < 9:
            time.sleep(0.01)
    raise PluginDataError(
        f"{INSTANCE_KEY_NAME} is not 32 bytes; restore it from a backup or "
        "delete it to enter every plugin secret again")


def instance_key_for_write() -> bytes:
    """Read the instance key, creating it atomically on the first secret write."""
    path = instance_key_path()
    with _instance_key_lock:
        try:
            return _read_instance_key(path)
        except FileNotFoundError:
            pass
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            # Another writer (or process) won the race: read its key.
            return _read_instance_key(path)
        except OSError as e:
            raise PluginDataError(f"cannot create {INSTANCE_KEY_NAME}: {e}") from e
        key = os.urandom(32)
        try:
            view = memoryview(key)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("short write")
                view = view[written:]
            os.fsync(fd)
        except OSError as e:
            # Do not leave an empty/partial key file behind: the next attempt
            # must be able to create one cleanly.
            os.close(fd)
            fd = -1
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as cleanup:
                log.warning("[Plugins] could not remove a partial %s: %s",
                            INSTANCE_KEY_NAME, cleanup)
            raise PluginDataError(f"cannot write {INSTANCE_KEY_NAME}: {e}") from e
        finally:
            if fd >= 0:
                os.close(fd)
        return key


def _instance_key_for_read() -> bytes | None:
    path = instance_key_path()
    with _instance_key_lock:
        try:
            return _read_instance_key(path)
        except FileNotFoundError:
            return None


def _plugin_key(instance_key: bytes, plugin_id: str) -> bytes:
    salt = hashlib.sha256(plugin_id.encode("utf-8")).digest()
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=salt, info=HKDF_INFO,
    ).derive(instance_key)


def _aad(plugin_id: str, key: str) -> bytes:
    return f"{plugin_id}:{key}:v{SECRETS_VERSION}".encode()

def encrypt_secret(owner: str, scope: str, value: str) -> dict:
    """Encrypt a core-owned secret for `owner` and `scope` (per-destination AAD)."""
    return _encrypt_secret(instance_key_for_write(), owner, scope, value)


def decrypt_secret(owner: str, scope: str, envelope: object) -> str:
    """Decrypt a core-owned secret; raises PluginDataError with a safe message."""
    instance_key = _instance_key_for_read()
    if instance_key is None:
        raise PluginDataError(
            f"secret {scope!r}: the instance key changed or the value is damaged; set it again")
    return _decrypt_secret(instance_key, owner, scope, envelope)


def _encrypt_secret(instance_key: bytes, plugin_id: str, key: str, value: str) -> dict:
    nonce = os.urandom(12)
    ciphertext = AESGCM(_plugin_key(instance_key, plugin_id)).encrypt(
        nonce, value.encode("utf-8"), _aad(plugin_id, key))
    return {
        "v": SECRETS_VERSION,
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ct": base64.b64encode(ciphertext).decode("ascii"),
    }


def _decrypt_secret(instance_key: bytes, plugin_id: str, key: str, entry: object) -> str:
    """Decrypt one envelope; never include the ciphertext in an error."""
    if not isinstance(entry, dict) or entry.get("v") != SECRETS_VERSION:
        raise PluginDataError(
            f"secret {key!r}: the value is damaged or from an unknown version; set it again")
    try:
        nonce = base64.b64decode(entry["nonce"], validate=True)
        ciphertext = base64.b64decode(entry["ct"], validate=True)
        if len(nonce) != 12 or not ciphertext:
            raise ValueError("bad nonce or ciphertext length")
        value = AESGCM(_plugin_key(instance_key, plugin_id)).decrypt(
            nonce, ciphertext, _aad(plugin_id, key)).decode("utf-8")
        if len(value.encode("utf-8")) > MAX_SECRET_LEN:
            raise ValueError("decrypted value exceeds the secret size limit")
        return value
    except (Base64Error, InvalidTag, KeyError, TypeError, ValueError, UnicodeDecodeError) as e:
        raise PluginDataError(
            f"secret {key!r}: the instance key changed or the value is damaged; set it again"
        ) from e


# ── one plugin's namespace ──────────────────────────────────────────────────

class PluginData:
    """Settings, secrets and storage for one loaded plugin."""

    def __init__(self, plugin_id: str, spec: manifest_mod.SettingsSpec | None):
        self.plugin_id = plugin_id
        self.spec = spec
        self._lock = _lock_for(plugin_id)

    @property
    def root(self) -> Path:
        return plugin_data_dir(self.plugin_id)

    @property
    def files_dir(self) -> Path:
        return self.root / FILES_DIR

    # ── settings ────────────────────────────────────────────────────────────

    def _require_spec(self) -> manifest_mod.SettingsSpec:
        if self.spec is None:
            raise PluginDataError(f"plugin {self.plugin_id!r} declares no settings")
        return self.spec

    def _field(self, key: str) -> manifest_mod.SettingField:
        spec = self._require_spec()
        field = spec.field(key)
        if field is None:
            raise PluginDataError(f"plugin {self.plugin_id!r} has no setting {key!r}")
        return field

    def _load_settings(self) -> dict:
        return _read_json(self.root / SETTINGS_FILE, f"plugin {self.plugin_id!r} settings")

    def _save_settings(self, data: dict) -> None:
        _write_json(self.root / SETTINGS_FILE, data)

    def _effective_public(self, field: manifest_mod.SettingField, stored: dict):
        if field.key in stored:
            try:
                return manifest_mod.validate_value(field, stored[field.key])
            except manifest_mod.PluginError as e:
                log.warning("[Plugins] %s: stored setting %r no longer valid (%s); using default",
                            self.plugin_id, field.key, e)
        if field.has_default:
            return field.default
        return None

    def get(self, key: str):
        self._require_spec()
        field = self._field(key)
        if field.is_secret:
            return None
        with self._lock:
            return self._effective_public(field, self._load_settings())

    def all(self) -> dict:
        spec = self._require_spec()
        with self._lock:
            stored = self._load_settings()
            return {f.key: self._effective_public(f, stored)
                    for f in spec.fields if not f.is_secret}

    def set_public(self, key: str, value):
        field = self._field(key)
        if field.is_secret:
            raise PluginDataError(
                f"setting {key!r} is a secret; use core.settings.set_secret()")
        validated = manifest_mod.validate_value(field, value)
        with self._lock:
            stored = self._load_settings()
            stored[key] = validated
            self._save_settings(stored)
        return validated

    def clear_public(self, key: str) -> bool:
        field = self._field(key)
        if field.is_secret:
            raise PluginDataError(
                f"setting {key!r} is a secret; clear it with set_secret()")
        with self._lock:
            stored = self._load_settings()
            if key not in stored:
                return False
            del stored[key]
            self._save_settings(stored)
            return True

    def patch(self, values: dict, clear: list | tuple = ()) -> list[str]:
        """Validate and apply a browser PATCH; return the keys that changed.

        Secret values in ``values`` are new values (a blank one means "leave
        unchanged"); keys in ``clear`` remove stored public values (falling
        back to defaults) or delete a stored secret."""
        spec = self._require_spec()
        if not isinstance(values, dict):
            raise PluginDataError("values must be an object")
        if not isinstance(clear, (list, tuple)) or any(not isinstance(k, str) for k in clear):
            raise PluginDataError("clear must be a list of field names")
        public: dict[str, object] = {}
        secrets_to_set: dict[str, str] = {}
        public_clear: list[str] = []
        secret_clear: list[str] = []
        for key, raw in values.items():
            field = self._field(key)
            if field.is_secret:
                if raw is None or raw == "":
                    continue                     # blank password field = leave unchanged
                secrets_to_set[key] = manifest_mod.validate_value(field, raw)
            else:
                public[key] = manifest_mod.validate_value(field, raw)
        for key in clear:
            field = self._field(key)
            if field.is_secret:
                secret_clear.append(key)
            else:
                public_clear.append(key)

        changed: list[str] = []
        with self._lock:
            stored = self._load_settings()
            before = {f.key: self._effective_public(f, stored)
                      for f in spec.fields if not f.is_secret}
            new_stored = dict(stored)
            for key, value in public.items():
                new_stored[key] = value
            for key in public_clear:
                new_stored.pop(key, None)
            # Secrets are prepared (and the key created) before the public file
            # is written, so a missing/corrupt key leaves settings untouched.
            secrets = self._load_secrets()
            new_secrets = dict(secrets)
            secret_changed: list[str] = []
            for key, value in secrets_to_set.items():
                new_secrets[key] = self._seal(key, value)
                diagnostics.register_plugin_secret(value)
                secret_changed.append(key)
            for key in secret_clear:
                if key in new_secrets:
                    del new_secrets[key]
                    secret_changed.append(key)
            if new_secrets != secrets:
                self._save_secrets(new_secrets)
            if new_stored != stored:
                self._save_settings(new_stored)
            for key, value in public.items():
                if before.get(key) != value:
                    changed.append(key)
            for key in public_clear:
                if key in stored:
                    changed.append(key)
            changed.extend(k for k in secret_changed if k not in changed)
        return changed

    # ── secrets ─────────────────────────────────────────────────────────────

    def _load_secrets(self) -> dict:
        return _read_json(self.root / SECRETS_FILE, f"plugin {self.plugin_id!r} secrets")

    def _save_secrets(self, data: dict) -> None:
        _write_json(self.root / SECRETS_FILE, data, mode=0o600)

    def _seal(self, key: str, value: str) -> dict:
        return _encrypt_secret(instance_key_for_write(), self.plugin_id, key, value)

    def secret(self, key: str, *, strict: bool = False) -> str | None:
        field = self._field(key)
        if not field.is_secret:
            raise PluginDataError(f"setting {key!r} is not a secret field")
        with self._lock:
            env = self._load_secrets().get(key)
        if env is None:
            return None
        instance_key = _instance_key_for_read()
        if instance_key is None:
            message = (f"secret {key!r}: the instance key changed or the value is damaged; "
                       "set it again")
            if strict:
                raise PluginDataError(message)
            log.warning("[Plugins] %s: %s", self.plugin_id, message)
            return None
        try:
            value = _decrypt_secret(instance_key, self.plugin_id, key, env)
        except PluginDataError as e:
            if strict:
                raise
            log.warning("[Plugins] %s: %s", self.plugin_id, e)
            return None
        diagnostics.register_plugin_secret(value)
        return value

    def set_secret(self, key: str, value: str | None) -> None:
        field = self._field(key)
        if not field.is_secret:
            raise PluginDataError(f"setting {key!r} is not a secret field")
        if value is None or value == "":
            with self._lock:
                secrets = self._load_secrets()
                if key in secrets:
                    del secrets[key]
                    self._save_secrets(secrets)
            return
        validated = manifest_mod.validate_value(field, value)
        envelope = self._seal(key, validated)
        with self._lock:
            secrets = self._load_secrets()
            secrets[key] = envelope
            self._save_secrets(secrets)
        diagnostics.register_plugin_secret(validated)

    def settings_view(self) -> dict:
        """The browser's view of the settings form; secrets are never returned."""
        spec = self.spec
        if spec is None:
            return {
                "plugin_id": self.plugin_id, "schema": None, "groups": [],
                "fields": [], "actions": [],
            }
        with self._lock:
            stored = self._load_settings()
            fields_out = []
            for field in spec.fields:
                entry: dict = {
                    "key": field.key,
                    "label": field.label,
                    "type": field.type,
                    "help": field.help,
                    "placeholder": field.placeholder,
                    "required": field.required,
                    "group": field.group,
                    "visible_if": [c.to_dict() for c in field.visible_if],
                }
                if field.is_secret:
                    entry["min_length"] = MIN_SECRET_LEN
                    entry["max_length"] = MAX_SECRET_LEN
                    try:
                        entry["set"] = self.secret(field.key, strict=True) is not None
                        entry["error"] = None
                    except PluginDataError as e:
                        entry["set"] = False
                        entry["error"] = str(e)
                else:
                    if field.choices:
                        entry["choices"] = list(field.choices)
                    if field.min is not None:
                        entry["min"] = field.min
                    if field.max is not None:
                        entry["max"] = field.max
                    if field.has_default:
                        entry["default"] = field.default
                    entry["value"] = self._effective_public(field, stored)
                fields_out.append(entry)
        return {
            "plugin_id": self.plugin_id,
            "schema": spec.schema,
            "groups": [
                {"key": g.key, "label": g.label, "description": g.description}
                for g in spec.groups
            ],
            "fields": fields_out,
            "actions": [
                {"key": a.key, "label": a.label, "fields": list(a.fields)}
                for a in spec.actions
            ],
        }

    # ── storage ─────────────────────────────────────────────────────────────

    def _load_storage(self) -> dict:
        return _read_json(self.root / STORAGE_FILE, f"plugin {self.plugin_id!r} storage")

    def _save_storage(self, data: dict) -> None:
        encoded = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_STORAGE_BYTES:
            raise PluginDataError(
                f"plugin {self.plugin_id!r}: storage.json would exceed "
                f"{MAX_STORAGE_BYTES // 1024} KiB; remove some keys first")
        _write_json(self.root / STORAGE_FILE, data)

    @staticmethod
    def _storage_key(key: str) -> str:
        if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", key):
            raise PluginDataError(
                f"invalid storage key {key!r}: lowercase letters, digits, '_', '.', '-' "
                "(1-64 characters, starting with a letter or digit)")
        return key

    def storage_get(self, key: str, default=None):
        self._storage_key(key)
        with self._lock:
            stored = self._load_storage()
            if key not in stored:
                return copy.deepcopy(default)
            return copy.deepcopy(stored[key])

    def storage_set(self, key: str, value) -> None:
        self._storage_key(key)
        encoded = self._check_storage_value(value)
        with self._lock:
            stored = self._load_storage()
            stored[key] = json.loads(encoded)
            self._save_storage(stored)

    @staticmethod
    def _check_storage_value(value) -> bytes:
        try:
            encoded = json.dumps(value, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError) as e:
            raise PluginDataError(f"storage value is not JSON-serialisable: {e}") from e
        if len(encoded) > MAX_STORAGE_VALUE_BYTES:
            raise PluginDataError(
                f"storage value is larger than {MAX_STORAGE_VALUE_BYTES // 1024} KiB")
        return encoded

    def storage_delete(self, key: str) -> None:
        self._storage_key(key)
        with self._lock:
            stored = self._load_storage()
            if key not in stored:
                return
            del stored[key]
            self._save_storage(stored)

    def storage_keys(self, prefix: str = "") -> list[str]:
        if not isinstance(prefix, str):
            raise PluginDataError("prefix must be a string")
        with self._lock:
            return sorted(k for k in self._load_storage() if k.startswith(prefix))

    def storage_path(self, name: str) -> Path:
        if not isinstance(name, str) or not name:
            raise PluginDataError("storage path name must be a non-empty string")
        if "\x00" in name:
            raise PluginDataError("storage path name contains a NUL byte")
        relative = Path(name)
        if relative.is_absolute() or any(part in ("", ".", "..") for part in relative.parts):
            raise PluginDataError(f"storage path {name!r} must stay inside the plugin's files/ folder")
        root = self.files_dir
        root.mkdir(parents=True, exist_ok=True)
        resolved_root = root.resolve()
        candidate = root / relative
        try:
            resolved = candidate.resolve(strict=False)
        except (OSError, RuntimeError) as e:
            raise PluginDataError(f"storage path {name!r} cannot be resolved: {e}") from e
        if resolved != resolved_root and resolved_root not in resolved.parents:
            raise PluginDataError(
                f"storage path {name!r} leaves the plugin's files/ folder (symlink)")
        return candidate


# ── notification channel settings, secrets and per-user records ─────────────

def _is_present(field: manifest_mod.SettingField, value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


class ChannelData:
    """Core-managed shared and per-user settings for one channel plugin.

    Stored under ``plugin-data/<plugin_id>/channels.json`` (mode 0600) with
    the same per-plugin encrypted secret envelopes as ``secrets.json``.  The
    channel provider never reads storage; core resolves effective values and
    hands them to the provider at send time.
    """

    def __init__(self, plugin_id: str, spec: manifest_mod.ChannelSpec):
        self.plugin_id = plugin_id
        self.spec = spec
        self._lock = _lock_for(plugin_id)

    @property
    def root(self) -> Path:
        return plugin_data_dir(self.plugin_id)

    @property
    def path(self) -> Path:
        return self.root / CHANNELS_FILE

    # ── storage ─────────────────────────────────────────────────────────────

    @staticmethod
    def _blank() -> dict:
        return {"shared": {"values": {}, "secrets": {}},
                "users": {}}

    def _load(self) -> dict:
        data = _read_json(self.path, f"plugin {self.plugin_id!r} channel settings")
        out = self._blank()
        if not isinstance(data, dict):
            return out
        shared = data.get("shared")
        if isinstance(shared, dict):
            shared_values = shared.get("values")
            if isinstance(shared_values, dict):
                out["shared"]["values"] = dict(shared_values)
            shared_secrets = shared.get("secrets")
            if isinstance(shared_secrets, dict):
                out["shared"]["secrets"] = dict(shared_secrets)
        users = data.get("users")
        if isinstance(users, dict):
            for user, record in users.items():
                if not isinstance(user, str) or not isinstance(record, dict):
                    continue
                values = record.get("values")
                secrets = record.get("secrets")
                out["users"][user] = {
                    "enabled": bool(record.get("enabled")),
                    "values": dict(values) if isinstance(values, dict) else {},
                    "secrets": dict(secrets) if isinstance(secrets, dict) else {},
                }
        return out

    def _save(self, data: dict) -> None:
        _write_json(self.path, data)

    def _user_record(self, data: dict, user: str) -> dict:
        record = data["users"].get(user)
        if record is None:
            record = {"enabled": False, "values": {}, "secrets": {}}
        return record

    # ── effective values and validation ─────────────────────────────────────

    def _public_effective(self, field: manifest_mod.SettingField, stored: dict):
        if field.key in stored:
            try:
                return manifest_mod.validate_value(field, stored[field.key])
            except manifest_mod.PluginError as e:
                log.warning("[Plugins] %s: stored channel setting %r is no longer valid (%s); "
                            "using default", self.plugin_id, field.key, e)
        if field.has_default:
            return field.default
        return None

    def _secret_effective(self, scope_key: str, field: manifest_mod.SettingField,
                          secrets: dict, *, strict: bool = False) -> str | None:
        env = secrets.get(field.key)
        if env is None:
            return None
        instance_key = _instance_key_for_read()
        if instance_key is None:
            message = (f"secret {field.key!r}: the instance key changed or the value is "
                       "damaged; set it again")
            if strict:
                raise PluginDataError(message)
            log.warning("[Plugins] %s: %s", self.plugin_id, message)
            return None
        try:
            value = _decrypt_secret(instance_key, self.plugin_id, scope_key, env)
        except PluginDataError as e:
            if strict:
                raise
            log.warning("[Plugins] %s: %s", self.plugin_id, e)
            return None
        diagnostics.register_plugin_secret(value)
        return value

    def _seal(self, scope_key: str, value: str) -> dict:
        return _encrypt_secret(instance_key_for_write(), self.plugin_id, scope_key, value)

    @staticmethod
    def _shared_scope(key: str) -> str:
        return f"channel:shared:{key}"

    @staticmethod
    def _user_scope(user: str, key: str) -> str:
        return f"channel:user:{user}:{key}"

    def _field_view(self, field: manifest_mod.SettingField, stored: dict, secrets: dict,
                    scope: str, *, shared_for_fallback: dict | None = None) -> dict:
        entry: dict = {
            "key": field.key,
            "label": field.label,
            "type": field.type,
            "help": field.help,
            "placeholder": field.placeholder,
            "required": field.required,
            "visible_if": [c.to_dict() for c in field.visible_if],
            "fallback_shared": field.fallback_shared,
        }
        if field.is_secret:
            entry["secret"] = True
            entry["min_length"] = MIN_SECRET_LEN
            entry["max_length"] = MAX_SECRET_LEN
            try:
                value = self._secret_effective(scope, field, secrets, strict=True)
                entry["set"] = value is not None
                entry["error"] = None
            except PluginDataError as e:
                entry["set"] = False
                entry["error"] = str(e)
            entry["value"] = ""
        else:
            entry["secret"] = False
            if field.choices:
                entry["choices"] = list(field.choices)
            if field.min is not None:
                entry["min"] = field.min
            if field.max is not None:
                entry["max"] = field.max
            if field.has_default:
                entry["default"] = field.default
            value = self._public_effective(field, stored)
            entry["value"] = "" if value is None else value
            entry["set"] = _is_present(field, value)
        if field.fallback_shared and shared_for_fallback is not None:
            shared_field = shared_for_fallback.get(field.key)
            if shared_field is not None:
                value = shared_field.get("effective")
                entry["fallback_set"] = _is_present(field, value)
                if not field.is_secret and value is not None:
                    entry["shared_value"] = value
        return entry

    def shared_effective(self) -> dict:
        with self._lock:
            data = self._load()
            stored = data["shared"]["values"]
            secrets = data["shared"]["secrets"]
            out: dict = {}
            for field in self.spec.shared_fields:
                if field.is_secret:
                    out[field.key] = self._secret_effective(
                        self._shared_scope(field.key), field, secrets)
                else:
                    out[field.key] = self._public_effective(field, stored)
            return out

    def _shared_field_values(self, data: dict) -> dict:
        stored = data["shared"]["values"]
        secrets = data["shared"]["secrets"]
        out = {}
        for field in self.spec.shared_fields:
            if field.is_secret:
                value = self._secret_effective(self._shared_scope(field.key), field, secrets,
                                               strict=False)
            else:
                value = self._public_effective(field, stored)
            out[field.key] = {"field": field, "effective": value}
        return out

    def shared_configured(self) -> bool:
        shared = self.shared_effective()
        for field in self.spec.shared_fields:
            if field.required and not _is_present(field, shared.get(field.key)):
                return False
        return True

    def shared_view(self) -> list[dict]:
        with self._lock:
            data = self._load()
            stored = data["shared"]["values"]
            secrets = data["shared"]["secrets"]
            return [self._field_view(field, stored, secrets,
                                     self._shared_scope(field.key))
                    for field in self.spec.shared_fields]

    def _patch_values(self, fields: tuple[manifest_mod.SettingField, ...], stored: dict,
                      secrets: dict, values: dict, clear, *, scope_for) -> list[str]:
        if not isinstance(values, dict):
            raise PluginDataError("values must be an object")
        if not isinstance(clear, (list, tuple)) or any(not isinstance(k, str) for k in clear):
            raise PluginDataError("clear must be a list of field names")
        by_key = {f.key: f for f in fields}
        public: dict = {}
        public_clear: list[str] = []
        secrets_to_set: dict[str, str] = {}
        secret_clear: list[str] = []
        for key, raw in values.items():
            field = by_key.get(key)
            if field is None:
                raise PluginDataError(f"channel {self.spec.key!r} has no field {key!r}")
            if field.is_secret:
                if raw is None or raw == "":
                    continue
                secrets_to_set[key] = manifest_mod.validate_value(field, raw)
            else:
                if raw is None or raw == "":
                    if field.required:
                        public[key] = manifest_mod.validate_value(field, raw)
                    else:
                        public_clear.append(key)
                    continue
                public[key] = manifest_mod.validate_value(field, raw)
        for key in clear:
            field = by_key.get(key)
            if field is None:
                raise PluginDataError(f"channel {self.spec.key!r} has no field {key!r}")
            if field.is_secret:
                secret_clear.append(key)
            else:
                public_clear.append(key)

        before = dict(stored)
        new_secrets = dict(secrets)
        changed: list[str] = []
        for key, value in public.items():
            stored[key] = value
            if before.get(key) != value:
                changed.append(key)
        for key in public_clear:
            if key in stored:
                del stored[key]
                if key not in changed:
                    changed.append(key)
        for key, value in secrets_to_set.items():
            new_secrets[key] = self._seal(scope_for(key), value)
            diagnostics.register_plugin_secret(value)
            if key not in changed:
                changed.append(key)
        for key in secret_clear:
            if key in new_secrets:
                del new_secrets[key]
                if key not in changed:
                    changed.append(key)
        secrets.clear()
        secrets.update(new_secrets)
        return changed

    def shared_patch(self, values: dict, clear=()) -> list[str]:
        with self._lock:
            data = self._load()
            changed = self._patch_values(
                self.spec.shared_fields, data["shared"]["values"],
                data["shared"]["secrets"], values, clear, scope_for=self._shared_scope)
            if changed:
                self._save(data)
            return changed

    def user_effective(self, user: str) -> dict:
        shared = self.shared_effective()
        with self._lock:
            data = self._load()
            record = self._user_record(data, user)
            stored = record["values"]
            secrets = record["secrets"]
            out = dict(shared)
            for field in self.spec.user_fields:
                if field.is_secret:
                    value = self._secret_effective(
                        self._user_scope(user, field.key), field, secrets)
                else:
                    value = self._public_effective(field, stored)
                if not _is_present(field, value) and field.fallback_shared:
                    shared_field = self.spec.shared_field(field.key)
                    if shared_field is not None:
                        value = shared.get(field.key)
                out[field.key] = value
            return out

    def user_configured(self, user: str) -> bool:
        values = self.user_effective(user)
        for field in self.spec.user_fields:
            if field.required and not _is_present(field, values.get(field.key)):
                return False
        return True

    def user_view(self, user: str) -> list[dict]:
        with self._lock:
            data = self._load()
            record = self._user_record(data, user)
            shared_info = self._shared_field_values(data)
            out = []
            for field in self.spec.user_fields:
                shared_for_fallback = shared_info if field.fallback_shared else None
                out.append(self._field_view(
                    field, record["values"], record["secrets"],
                    self._user_scope(user, field.key),
                    shared_for_fallback=shared_for_fallback))
            return out

    def user_enabled(self, user: str) -> bool:
        with self._lock:
            return bool(self._user_record(self._load(), user)["enabled"])

    def user_record(self, user: str) -> dict:
        with self._lock:
            record = self._user_record(self._load(), user)
            return {"enabled": bool(record["enabled"]),
                    "values": dict(record["values"]),
                    "secrets": dict(record["secrets"])}

    def user_patch(self, user: str, *, enabled: bool | None = None,
                   values: dict | None = None, clear=()) -> None:
        if not isinstance(user, str) or not user:
            raise PluginDataError("a user name is required")
        if enabled is not None and not isinstance(enabled, bool):
            raise PluginDataError("enabled must be true or false")
        values = {} if values is None else values
        with self._lock:
            data = self._load()
            record = data["users"].setdefault(
                user, {"enabled": False, "values": {}, "secrets": {}})
            changed = self._patch_values(
                self.spec.user_fields, record["values"], record["secrets"], values, clear,
                scope_for=lambda key: self._user_scope(user, key))
            if enabled is not None:
                if record["enabled"] != enabled:
                    changed.append("enabled")
                record["enabled"] = enabled
            if changed or user in data["users"]:
                self._save(data)

    def users_with_enabled(self) -> list[str]:
        with self._lock:
            data = self._load()
            return sorted(user for user, record in data["users"].items()
                          if isinstance(record, dict) and record.get("enabled"))

    def remove_user(self, user: str) -> bool:
        with self._lock:
            data = self._load()
            if data["users"].pop(user, None) is None:
                return False
            self._save(data)
            return True

    # ── one-time legacy import ──────────────────────────────────────────────

    def _validated_import(self, fields: tuple[manifest_mod.SettingField, ...],
                          values: dict, secrets: dict) -> tuple[dict, dict]:
        if not isinstance(values, dict) or not isinstance(secrets, dict):
            raise PluginDataError("import values and secrets must be objects")
        by_key = {f.key: f for f in fields}
        public: dict = {}
        secret_values: dict = {}
        for key, raw in values.items():
            if not isinstance(key, str):
                raise PluginDataError("channel field names must be strings")
            field = by_key.get(key)
            if field is None:
                raise PluginDataError(f"channel {self.spec.key!r} has no field {key!r}")
            if field.is_secret:
                raise PluginDataError(f"field {key!r} is a secret; pass it in secrets")
            if raw is None or raw == "":
                continue
            public[key] = manifest_mod.validate_value(field, raw)
        for key, raw in secrets.items():
            if not isinstance(key, str):
                raise PluginDataError("channel field names must be strings")
            field = by_key.get(key)
            if field is None:
                raise PluginDataError(f"channel {self.spec.key!r} has no field {key!r}")
            if not field.is_secret:
                raise PluginDataError(f"field {key!r} is not a secret")
            if raw is None or raw == "":
                continue
            secret_values[key] = manifest_mod.validate_value(field, raw)
        return public, secret_values

    def import_shared(self, values: dict, secrets: dict) -> bool:
        with self._lock:
            data = self._load()
            shared = data["shared"]
            if shared["values"] or shared["secrets"]:
                return False
            public, secret_values = self._validated_import(
                self.spec.shared_fields, values, secrets)
            sealed = {key: self._seal(self._shared_scope(key), value)
                      for key, value in secret_values.items()}
            for key, value in public.items():
                shared["values"][key] = value
            for key, envelope in sealed.items():
                shared["secrets"][key] = envelope
                diagnostics.register_plugin_secret(secret_values[key])
            if shared["values"] or shared["secrets"]:
                self._save(data)
                return True
            return False

    def import_user(self, user: str, *, enabled: bool, values: dict,
                    secrets: dict) -> bool:
        if not isinstance(user, str) or not user:
            raise PluginDataError("a user name is required")
        if not isinstance(enabled, bool):
            raise PluginDataError("enabled must be true or false")
        with self._lock:
            data = self._load()
            if user in data["users"]:
                return False
            public, secret_values = self._validated_import(
                self.spec.user_fields, values, secrets)
            sealed = {key: self._seal(self._user_scope(user, key), value)
                      for key, value in secret_values.items()}
            record: dict = {"enabled": enabled, "values": dict(public), "secrets": {}}
            for key, envelope in sealed.items():
                record["secrets"][key] = envelope
                diagnostics.register_plugin_secret(secret_values[key])
            if record["values"] or record["secrets"] or record["enabled"]:
                data["users"][user] = record
                self._save(data)
                return True
            return False
