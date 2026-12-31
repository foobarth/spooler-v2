"""Notification channel plugins: manifest contract, encrypted storage, delivery,
bundled providers, generic API/UI metadata and the legacy migration."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import stat
import textwrap
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import pytest

import auth
import backup
import config
import diagnostics
import features
import notify
import persistence
import state
from httpd import transport
import users
from notify import channel_settings, destinations, notifiers, user_channels
from plugins import catalog as catalog_mod
from plugins import data as data_mod
from plugins import host as host_mod
from plugins import manifest as manifest_mod
from spooler_plugin import ChannelError, ChannelNotification, notification_payload


# ── SDK contract ─────────────────────────────────────────────────────────────

def test_channel_sdk_types_and_payload_contract():
    n = ChannelNotification(
        id="id-1", timestamp="2026-12-27T10:00:00Z", time="2026-12-27T10:00:00+0000",
        event="print_complete", printer_id="p1", printer_name="Bench", title="T",
        body="B", priority="high", image=b"\xff\xd8x\xff\xd9", plugin_id="example",
        template="done", details={"code": 7})
    assert n.is_test is False and n.image == b"\xff\xd8x\xff\xd9"
    payload = notification_payload(n)
    assert payload["schema_version"] == 1
    assert (payload["event"], payload["printer"], payload["has_image"]) == (
        "print_complete", "Bench", True)
    assert payload["details"] == {"code": 7, "plugin_id": "example", "template": "done"}
    test_n = ChannelNotification(event="test", title="test")
    assert test_n.is_test is True
    assert "details" not in notification_payload(ChannelNotification(event="x", title="x"))
    with pytest.raises(AttributeError):
        n.title = "changed"  # frozen record


def test_retired_feature_flags_and_config_fields_are_gone_but_core_ones_stay():
    for key in ("notify_ntfy", "notify_telegram", "notify_discord",
                "notify_webhook", "telegram_commands"):
        assert key not in features.FEATURES
    for key in ("notifications", "notify_webpush", "notify_mqtt", "mqtt_integration"):
        assert key in features.FEATURES
    for key in ("ntfy.url", "ntfy.topic", "ntfy.token", "telegram.token",
                "telegram.chat_id", "telegram.thread_id", "discord.webhook", "webhook.url"):
        assert key not in config.FIELDS
    for key in ("mqtt.url", "mqtt.username", "spoolman.url", "notify.plugin_per_hour"):
        assert key in config.FIELDS


# ── manifest [channel] ───────────────────────────────────────────────────────

def _plugin_dir(tmp_path, toml, entry="def setup(core):\n    pass\n", name="example"):
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "plugin.toml").write_text(toml)
    (d / "plugin.py").write_text(textwrap.dedent(entry))
    return d


BASE_TOML = """id = "org.example.chat"
name = "Example chat"
version = "1.0.0"
api_version = 1
entry = "plugin.py"
"""


def test_a_channel_block_is_parsed_with_fields_and_fallback(tmp_path):
    d = _plugin_dir(tmp_path, BASE_TOML + """
[channel]
key = "org.example.chat"
label = "Example chat"
help = "Shared help."
user_help = "User help."
supports_image = false
user_configuration = true

[[channel.shared_fields]]
key = "url"
type = "url"
label = "Server"
default = "https://example.org"

[[channel.shared_fields]]
key = "token"
type = "password"
label = "Token"

[[channel.shared_fields]]
key = "topic"
type = "string"
label = "Topic"
required = true

[[channel.user_fields]]
key = "topic"
type = "string"
label = "Your topic"

[[channel.user_fields]]
key = "token"
type = "password"
label = "Own token"
fallback_shared = true
""")
    m = manifest_mod.load(d)
    spec = m.channel
    assert spec is not None
    assert spec.key == "org.example.chat" and spec.label == "Example chat"
    assert spec.help == "Shared help." and spec.user_help == "User help."
    assert spec.supports_image is False and spec.user_configuration is True
    assert [f.key for f in spec.shared_fields] == ["url", "token", "topic"]
    assert spec.shared_field("url").default == "https://example.org"
    assert spec.user_field("token").fallback_shared is True
    assert spec.user_field("topic").fallback_shared is False


@pytest.mark.parametrize("block,message", [
    ('[[channel.shared_fields]]\nkey = "x"\ntype = "string"\nlabel = "X"', "needs key"),
    ('key = "x"\nlabel = "X"\n[[channel.shared_fields]]\nkey = "a"\ntype = "string"\nlabel = "A"\n'
     '[[channel.shared_fields]]\nkey = "a"\ntype = "string"\nlabel = "A2"', "duplicate field"),
    ('key = "x"\nlabel = "X"\n[[channel.shared_fields]]\nkey = "a"\ntype = "colour"\nlabel = "A"', "type must be one of"),
    ('key = "x"\nlabel = "X"\n[[channel.shared_fields]]\nkey = "a"\ntype = "password"\nlabel = "A"\ndefault = "longenough"', "cannot declare a default"),
    ('key = "x"\nlabel = "X"\n[[channel.shared_fields]]\nkey = "a"\ntype = "url"\nlabel = "A"\ndefault = "ftp://x"', "http:// or https"),
    ('key = "x"\nlabel = "X"\n[[channel.user_fields]]\nkey = "a"\ntype = "string"\nlabel = "A"\nfallback_shared = true', "needs a shared field"),
    ('key = "x"\nlabel = "X"\nsupports_image = "yes"', "true or false"),
    ('key = "Bad Key"\nlabel = "X"', "invalid channel key"),
    ('key = "x"\nlabel = "X"\nextra = 1', "unknown key"),
])
def test_bad_channel_manifests_are_refused(tmp_path, block, message):
    with pytest.raises(manifest_mod.PluginError, match=message):
        manifest_mod.load(_plugin_dir(tmp_path, BASE_TOML + "[channel]\n" + block + "\n"))


def test_channel_field_limits_are_enforced(tmp_path):
    fields = "".join(
        f'[[channel.shared_fields]]\nkey = "f{i}"\ntype = "string"\nlabel = "F{i}"\n'
        for i in range(17))
    with pytest.raises(manifest_mod.PluginError, match="at most 16 fields"):
        manifest_mod.load(_plugin_dir(tmp_path, BASE_TOML + '[channel]\nkey = "x"\nlabel = "X"\n' + fields))


def test_fallback_shared_is_only_allowed_on_user_fields(tmp_path):
    body = BASE_TOML + """
[channel]
key = "x"
label = "X"
[[channel.shared_fields]]
key = "a"
type = "string"
label = "A"
fallback_shared = true
"""
    with pytest.raises(manifest_mod.PluginError, match="unknown key"):
        manifest_mod.load(_plugin_dir(tmp_path, body))


# ── plugin host registration, catalog metadata and lifecycle ─────────────────

def _host_roots(tmp_path):
    user = tmp_path / "user-plugins"
    user.mkdir(exist_ok=True)
    bundled = tmp_path / "bundled-plugins"
    bundled.mkdir(exist_ok=True)
    return user, bundled


def _write_channel_plugin(root, plugin_id, key, channel_extra="", entry=None):
    body = f'''id = "{plugin_id}"
name = "{plugin_id}"
version = "1.0.0"
api_version = 1
entry = "plugin.py"

[channel]
key = "{key}"
label = "Channel {key}"
help = "Help for {key}."
user_help = "User help for {key}."
{textwrap.dedent(channel_extra)}
'''
    return _plugin_dir(root, body, entry or """
        def send(n, settings):
            return None
        def setup(core):
            core.channels.register(send)
    """, name=plugin_id)


CHANNEL_FIELDS = """
[[channel.shared_fields]]
key = "url"
type = "url"
label = "Server"
default = "https://example.org"

[[channel.shared_fields]]
key = "secret"
type = "password"
label = "Secret"
required = true

[[channel.user_fields]]
key = "target"
type = "string"
label = "Target"
required = true

[[channel.user_fields]]
key = "secret"
type = "password"
label = "Own secret"
required = true
fallback_shared = true
"""


async def test_channel_plugin_must_register_and_is_active_only_while_started(tmp_path):
    user, bundled = _host_roots(tmp_path)
    _write_channel_plugin(user, "org.example.no-register", "org.example.no-register",
                          entry="def setup(core):\n    pass\n")
    _write_channel_plugin(user, "org.example.chat", "org.example.chat", CHANNEL_FIELDS)
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    started = await h.load_all()
    assert "org.example.chat" in started
    assert h.plugins["org.example.no-register"].state == host_mod.DISABLED
    assert any("did not call core.channels.register" in e for _, e in h.errors)

    loaded = h.active_channel("org.example.chat")
    assert loaded is not None and loaded.running
    meta = next(e for e in h.channel_catalog() if e["key"] == "org.example.chat")
    assert meta["active"] is True and meta["plugin_id"] == "org.example.chat"
    assert meta["shared_fields"][0]["key"] == "url"
    assert meta["user_fields"][1]["fallback_shared"] is True

    await h.suspend("org.example.chat", "test")
    assert h.active_channel("org.example.chat") is None
    await h.resume("org.example.chat")
    assert h.active_channel("org.example.chat") is not None
    await h.disable_plugin("org.example.chat")
    assert h.active_channel("org.example.chat") is None
    meta = next(e for e in h.channel_catalog() if e["key"] == "org.example.chat")
    assert meta["enabled"] is False and meta["state"] == "disabled"
    # Manifest metadata is still available for a disabled channel plugin.
    assert meta["label"] == "Channel org.example.chat"


async def test_channel_registration_refuses_bad_calls(tmp_path):
    user, bundled = _host_roots(tmp_path)
    _write_channel_plugin(user, "org.example.nochan", "org.example.nochan",
                          entry="def setup(core):\n    pass\n", channel_extra="")
    # A plugin with no channel block calling register is refused.
    d = _plugin_dir(user, 'id = "org.example.plain"\nname = "Plain"\nversion = "1.0.0"\n'
                         'api_version = 1\nentry = "plugin.py"\n',
                    entry="def setup(core):\n    core.channels.register(lambda n, s: None)\n",
                    name="org.example.plain")
    assert d.exists()
    _write_channel_plugin(user, "org.example.twice", "org.example.twice", entry="""
        def send(n, settings):
            pass
        def setup(core):
            core.channels.register(send)
            core.channels.register(send)
    """)
    _write_channel_plugin(user, "org.example.bad", "org.example.bad", entry="""
        def setup(core):
            core.channels.register(42)
    """)
    _write_channel_plugin(user, "org.example.late", "org.example.late", entry="""
        def send(n, settings):
            pass
        def setup(core):
            global c
            c = core
        def start(payload):
            c.channels.register(send)
        def h(core):
            core.on("lifecycle:start", start)
    """)
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    await h.load_all()
    for pid in ("org.example.plain", "org.example.twice", "org.example.bad"):
        assert pid not in h.plugins or h.plugins[pid].state != host_mod.STARTED
    assert any("needs a [channel] block" in e for _, e in h.errors)
    assert any("already registered" in e for _, e in h.errors)
    assert any("must be callable" in e for _, e in h.errors)


async def test_channel_keys_are_reserved_and_namespaced_for_user_plugins(tmp_path):
    user, bundled = _host_roots(tmp_path)
    _write_channel_plugin(bundled, "spooler.notify.ntfy", "ntfy", CHANNEL_FIELDS)
    _write_channel_plugin(user, "org.example.reserved", "ntfy", CHANNEL_FIELDS)
    _write_channel_plugin(user, "org.example.short", "mychat", CHANNEL_FIELDS)
    _write_channel_plugin(user, "org.example.chat", "org.example.chat", CHANNEL_FIELDS)
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    assert await h.load_all() == ["org.example.chat"]
    errors = " | ".join(e for _, e in h.errors)
    assert "reserved for bundled" in errors
    assert "must be namespaced" in errors
    # A bundled short key is accepted and its metadata is visible while disabled.
    assert h.catalog_entry("spooler.notify.ntfy")["channel"]["key"] == "ntfy"


async def test_a_user_plugin_cannot_take_the_mattermost_key_from_the_bundled_one(tmp_path):
    user, bundled = _host_roots(tmp_path)
    _write_channel_plugin(bundled, "spooler.notify.mattermost", "mattermost", CHANNEL_FIELDS)
    _write_channel_plugin(user, "org.example.taken", "mattermost", CHANNEL_FIELDS)
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    assert await h.load_all() == []
    errors = [e for _, e in h.errors]
    assert any("reserved for bundled" in e for e in errors), errors
    assert not any("duplicate channel key" in e for e in errors), errors
    assert h.catalog_entry("spooler.notify.mattermost")["channel"]["key"] == "mattermost"


async def test_duplicate_channel_keys_across_sources_refuse_both(tmp_path):
    user, bundled = _host_roots(tmp_path)
    _write_channel_plugin(bundled, "spooler.notify.chat", "org.example.chat", CHANNEL_FIELDS)
    _write_channel_plugin(user, "org.example.chat", "org.example.chat", CHANNEL_FIELDS)
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    assert await h.load_all() == []
    assert sum("duplicate channel key" in e for _, e in h.errors) == 2


async def test_duplicate_channel_keys_within_one_source_refuse_every_copy(tmp_path):
    user, bundled = _host_roots(tmp_path)
    _write_channel_plugin(user, "org.example.one", "org.example.chat", CHANNEL_FIELDS)
    _write_channel_plugin(user, "org.example.two", "org.example.chat", CHANNEL_FIELDS)
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    assert await h.load_all() == []
    assert h.plugins == {}
    errors = [e for _, e in h.errors if "duplicate channel key" in e]
    assert len(errors) == 2
    assert any("org.example.one" in e for e in errors)
    assert any("org.example.two" in e for e in errors)


async def test_bundled_channel_plugins_are_discovered_disabled_without_code_running():
    h = host_mod.PluginHost()
    assert await h.load_all() == []
    entries = {e["key"]: e for e in h.channel_catalog()}
    assert set(entries) == {"ntfy", "telegram", "discord", "mattermost", "webhook"}
    for entry in entries.values():
        assert entry["source"] == "bundled"
        assert entry["enabled"] is False and entry["state"] == "disabled"
        assert entry["active"] is False
        assert entry["label"] and entry["shared_fields"]
    assert entries["telegram"]["user_fields"][-1]["fallback_shared"] is True
    assert entries["ntfy"]["shared_fields"][0]["default"] == "https://ntfy.sh"


# ── core-managed encrypted channel storage ───────────────────────────────────

def _channel_data(plugin="spooler.notify.telegram"):
    m = manifest_mod.load(host_mod.bundled_plugins_dir() / plugin)
    assert m.channel is not None
    return data_mod.ChannelData(m.id, m.channel), m.channel


def test_channel_storage_validates_encrypts_and_resolves_fallback():
    data, spec = _channel_data()
    assert data.shared_configured() is False
    with pytest.raises(manifest_mod.PluginError, match="required"):
        data.shared_patch({"chat_id": ""})
    with pytest.raises(data_mod.PluginDataError, match="no field"):
        data.shared_patch({"nope": "x"})
    with pytest.raises(manifest_mod.PluginError):
        data.shared_patch({"token": "short"})
    changed = data.shared_patch({"token": "111:shared-token", "chat_id": "-100"})
    assert set(changed) == {"token", "chat_id"} and data.shared_configured() is True
    path = data.path
    raw = path.read_text()
    assert "111:shared-token" not in raw
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert len(data_mod.instance_key_path().read_bytes()) == 32
    assert data.shared_effective() == {
        "token": "111:shared-token", "chat_id": "-100", "thread_id": None}
    view = {f["key"]: f for f in data.shared_view()}
    assert view["token"]["set"] is True and view["token"]["value"] == ""
    assert view["token"]["error"] is None

    # Write-only secret: blank leaves it unchanged; clear removes it.
    assert data.shared_patch({"token": ""}) == []
    assert data.shared_effective()["token"] == "111:shared-token"
    assert data.shared_patch({}, ["token"]) == ["token"]
    assert data.shared_effective()["token"] is None
    assert {f["key"]: f for f in data.shared_view()}["token"]["set"] is False

    # User fields fall back to the shared secret when empty, and override it.
    data.shared_patch({"token": "111:shared-token", "chat_id": "-100"})
    assert data.user_configured("alice") is False
    data.user_patch("alice", enabled=True, values={"chat_id": "42"})
    assert data.user_configured("alice") is True
    eff = data.user_effective("alice")
    assert eff["token"] == "111:shared-token" and eff["chat_id"] == "42"
    data.user_patch("alice", values={"token": "222:own-token"})
    eff = data.user_effective("alice")
    assert eff["token"] == "222:own-token"
    assert "222:own-token" not in data.path.read_text()
    user_view = {f["key"]: f for f in data.user_view("alice")}
    assert user_view["token"]["set"] is True and user_view["token"]["value"] == ""
    assert data.remove_user("alice") is True
    assert data.user_record("alice")["values"] == {}


def test_channel_storage_clears_records_and_handles_damaged_key(caplog):
    data, _ = _channel_data()
    data.shared_patch({"token": "111:shared-token", "chat_id": "42"})
    data_mod.instance_key_path().unlink()
    assert data.shared_effective()["token"] is None
    view = {f["key"]: f for f in data.shared_view()}
    assert view["token"]["set"] is False and "set it again" in view["token"]["error"]


def test_channel_import_validates_public_and_secret_values_before_storing():
    data, _ = _channel_data("spooler.notify.ntfy")
    with pytest.raises(manifest_mod.PluginError, match="http:// or https://"):
        data.import_shared({"topic": "good", "url": "ftp://bad.example"}, {})
    with pytest.raises(manifest_mod.PluginError, match="at least 6 characters"):
        data.import_shared({"topic": "good"}, {"token": "short"})
    with pytest.raises(data_mod.PluginDataError, match="secret"):
        data.import_shared({"token": "tk_not_a_public_value"}, {})
    with pytest.raises(data_mod.PluginDataError, match="not a secret"):
        data.import_shared({}, {"topic": "good"})
    with pytest.raises(data_mod.PluginDataError, match="no field"):
        data.import_shared({"nope": "x"}, {})
    assert not data.path.exists()
    assert data.import_shared({"topic": "good"}, {"token": "tk_valid_token"}) is True
    assert data.shared_effective()["topic"] == "good"
    assert data.shared_effective()["token"] == "tk_valid_token"
    assert data.import_shared({"topic": "other"}, {}) is False  # one-time only

    with pytest.raises(data_mod.PluginDataError, match="no field"):
        data.import_user("bob", enabled=True, values={"nope": "x"}, secrets={})
    with pytest.raises(manifest_mod.PluginError, match="http:// or https://"):
        data.import_user("bob", enabled=True,
                         values={"topic": "t", "url": "ftp://bad.example"}, secrets={})
    with pytest.raises(manifest_mod.PluginError, match="at least 6 characters"):
        data.import_user("bob", enabled=True, values={"topic": "t"},
                         secrets={"token": "short"})
    assert "bob" not in data._load()["users"]
    assert data.import_user("bob", enabled=True, values={"topic": "t"},
                            secrets={"token": "222:own-token"}) is True
    assert data.user_effective("bob")["token"] == "222:own-token"
    assert data.import_user("bob", enabled=False, values={"topic": "u"},
                            secrets={}) is False


def test_legacy_user_channel_cleanup_logs_corrupt_files_and_serializes(caplog):
    legacy = persistence.DATA_DIR / "notification_channels.json"
    legacy.write_text("{not json")
    with caplog.at_level("WARNING"):
        user_channels.remove_user("kid")
    assert "notification_channels.json is not valid JSON" in caplog.text
    assert legacy.read_text() == "{not json"

    legacy.write_text(json.dumps({
        "kid": {"ntfy": {"enabled": True, "values": {"ntfy.topic": "t"}}},
        "boss": {"ntfy": {"enabled": True, "values": {"ntfy.topic": "b"}}},
    }))
    user_channels.remove_user("kid")
    remaining = json.loads(legacy.read_text())
    assert "kid" not in remaining and "boss" in remaining


def test_channel_data_is_backed_up_with_plugin_secrets_behaviour():
    data, _ = _channel_data()
    data.shared_patch({"token": "111:shared-token", "chat_id": "42"})
    data.user_patch("alice", enabled=True, values={"chat_id": "7", "token": "222:own-token"})
    zip_path = persistence.DATA_DIR / "b.zip"
    manifest = backup.create_backup_zip(zip_path, include_secrets=True)
    names = {f["name"] for f in manifest["files"]}
    assert manifest["includes_plugin_secrets"] is True
    assert "instance.key" in names
    assert "plugin-data/spooler.notify.telegram/channels.json" in names
    with zipfile.ZipFile(zip_path) as zf:
        raw = zf.read("plugin-data/spooler.notify.telegram/channels.json").decode()
        assert "111:shared-token" not in raw and "222:own-token" not in raw

    # Without the instance key the encrypted channel secrets cannot be read.
    zip_no_key = persistence.DATA_DIR / "b2.zip"
    manifest2 = backup.create_backup_zip(zip_no_key, include_secrets=True,
                                         include_plugin_secrets=False)
    assert manifest2["includes_plugin_secrets"] is False
    with zipfile.ZipFile(zip_no_key) as zf:
        assert "instance.key" not in zf.namelist()
        assert "plugin-data/spooler.notify.telegram/channels.json" in zf.namelist()
        raw_no_key = zf.read("plugin-data/spooler.notify.telegram/channels.json").decode()
        assert "111:shared-token" not in raw_no_key and "222:own-token" not in raw_no_key
    backup.restore_from_zip(zip_no_key)
    assert not data_mod.instance_key_path().exists()
    restored, _ = _channel_data()
    assert restored.shared_effective()["token"] is None
    view = {f["key"]: f for f in restored.shared_view()}
    assert view["token"]["set"] is False and "set it again" in view["token"]["error"]

    # With the key included the channel secrets restore and decrypt again.
    backup.restore_from_zip(zip_path)
    restored, _ = _channel_data()
    assert restored.shared_effective()["token"] == "111:shared-token"
    assert restored.user_effective("alice")["token"] == "222:own-token"


# ── bundled channel providers ────────────────────────────────────────────────

def _provider(name):
    directory = host_mod.bundled_plugins_dir() / f"spooler.notify.{name}"
    spec = importlib.util.spec_from_file_location(f"bundled_provider_{name}",
                                                   directory / "plugin.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Capture(BaseHTTPRequestHandler):
    seen: list[dict] = []
    status = 200

    def _record(self):
        length = int(self.headers.get("Content-Length", 0))
        _Capture.seen.append({
            "method": self.command, "path": self.path,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": self.rfile.read(length) if length else b"",
        })
        self.send_response(_Capture.status)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    do_POST = _record
    do_PUT = _record

    def log_message(self, *a):
        pass


@pytest.fixture
def http_capture():
    _Capture.seen, _Capture.status = [], 200
    srv = HTTPServer(("127.0.0.1", 0), _Capture)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02},
                     daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", _Capture
    srv.shutdown()


def _cn(**kw):
    base = dict(id="n1", timestamp="2026-12-27T10:00:00Z",
                time="2026-12-27T10:00:00+0000", event="print_error", printer_id="p1",
                printer_name="Bench", title="Bench — Print error", body="Hotend fault",
                priority="urgent", image=None, plugin_id="", template="", details={})
    base.update(kw)
    return ChannelNotification(**base)


def test_ntfy_provider_text_and_picture(http_capture):
    base, cap = http_capture
    ntfy = _provider("ntfy")
    ntfy.send(_cn(), {"url": base, "topic": "my printers", "token": "tk_secret"})
    c = cap.seen[0]
    assert c["method"] == "POST" and c["path"] == "/my%20printers"
    assert c["body"] == b"Hotend fault"
    assert c["headers"]["priority"] == "5"
    assert c["headers"]["authorization"] == "Bearer tk_secret"
    assert c["headers"]["user-agent"] == "Spooler"
    from email.header import decode_header, make_header
    assert str(make_header(decode_header(c["headers"]["title"]))) == "Bench — Print error"

    ntfy.send(_cn(event="print_complete", title="Done", body="x.gcode",
                  image=b"\xff\xd8JPEG\xff\xd9"),
              {"url": base, "topic": "t", "token": ""})
    c = cap.seen[1]
    assert c["method"] == "PUT" and c["path"] == "/t" and c["body"].startswith(b"\xff\xd8")
    assert c["headers"]["filename"] == "snapshot.jpg"
    assert c["headers"]["message"] == "x.gcode"


def test_ntfy_provider_errors_are_readable_and_secret_free(http_capture, monkeypatch):
    base, cap = http_capture
    ntfy = _provider("ntfy")
    with pytest.raises(ChannelError, match="topic"):
        ntfy.send(_cn(), {"url": base, "topic": ""})
    with pytest.raises(ChannelError, match="http"):
        ntfy.send(_cn(), {"url": "file:///etc/passwd", "topic": "t"})
    cap.status = 503
    with pytest.raises(ChannelError, match="HTTP 503"):
        ntfy.send(_cn(), {"url": base, "topic": "t"})

    import urllib.error
    def boom(*a, **k):
        raise urllib.error.URLError("connection refused")
    monkeypatch.setattr(ntfy, "_open", boom)
    with pytest.raises(ChannelError, match="refused") as e:
        ntfy.send(_cn(), {"url": base, "topic": "t", "token": "SECRETTOKEN"})
    assert "SECRETTOKEN" not in str(e.value)


def test_discord_provider_json_multipart_and_errors(http_capture):
    base, cap = http_capture
    discord = _provider("discord")
    hook = f"{base}/api/webhooks/1/abc"
    discord.send(_cn(title="T", body="B"), {"webhook": hook})
    c = cap.seen[0]
    assert c["headers"]["content-type"] == "application/json"
    assert json.loads(c["body"]) == {"content": "**T**\nB"}
    discord.send(_cn(title="T", body="B", image=b"\xff\xd8x\xff\xd9"), {"webhook": hook})
    body = cap.seen[1]["body"]
    assert b'name="payload_json"' in body and b'name="files[0]"' in body
    with pytest.raises(ChannelError, match="http"):
        discord.send(_cn(), {"webhook": "ftp://x"})
    with pytest.raises(ChannelError, match="webhook"):
        discord.send(_cn(), {"webhook": ""})


def test_mattermost_provider_posts_text_and_errors(http_capture):
    base, cap = http_capture
    mattermost = _provider("mattermost")
    hook = f"{base}/hooks/abc"
    mattermost.send(_cn(title="T", body="B"), {"webhook": hook})
    c = cap.seen[0]
    assert c["method"] == "POST" and c["path"] == "/hooks/abc"
    assert c["headers"]["content-type"] == "application/json"
    assert json.loads(c["body"]) == {"text": "**T**\nB"}
    # Incoming webhooks take no files: a picture is left out, the text still goes.
    mattermost.send(_cn(title="T", body="", image=b"\xff\xd8x\xff\xd9"), {"webhook": hook})
    assert json.loads(cap.seen[1]["body"]) == {"text": "**T**"}
    # A Mattermost under a subpath keeps its prefix.
    mattermost.send(_cn(), {"webhook": f"{base}/chat/hooks/abc"})
    assert cap.seen[2]["path"] == "/chat/hooks/abc"
    cap.status = 404
    with pytest.raises(ChannelError, match="HTTP 404") as e:
        mattermost.send(_cn(), {"webhook": hook})
    assert "abc" not in str(e.value)
    sent = len(cap.seen)
    with pytest.raises(ChannelError, match="http"):
        mattermost.send(_cn(), {"webhook": "ftp://x/hooks/abc"})
    with pytest.raises(ChannelError, match="/hooks/"):
        mattermost.send(_cn(), {"webhook": f"{base}/team/channels/prints"})
    with pytest.raises(ChannelError, match="/hooks/"):
        mattermost.send(_cn(), {"webhook": f"{base}/hooks/"})
    with pytest.raises(ChannelError, match="No Mattermost webhook"):
        mattermost.send(_cn(), {"webhook": ""})
    assert len(cap.seen) == sent
    spec = manifest_mod.load(host_mod.bundled_plugins_dir() / "spooler.notify.mattermost").channel
    assert spec is not None and spec.supports_image is False


def test_webhook_provider_posts_the_shared_contract_and_errors(http_capture):
    base, cap = http_capture
    webhook = _provider("webhook")
    n = _cn(title="T", body="B", details={"code": 704}, priority="high",
            image=b"\xff\xd8x\xff\xd9")
    webhook.send(n, {"url": f"{base}/hook"})
    c = cap.seen[0]
    assert c["method"] == "POST" and c["path"] == "/hook"
    assert c["headers"]["content-type"] == "application/json"
    body = json.loads(c["body"])
    assert body == {
        "schema_version": 1, "id": "n1", "timestamp": "2026-12-27T10:00:00Z",
        "event": "print_error", "printer_id": "p1", "printer": "Bench",
        "title": "T", "body": "B", "priority": "high",
        "time": "2026-12-27T10:00:00+0000", "has_image": True,
        "plugin_id": "", "details": {"code": 704},
    }
    assert body == notification_payload(n)
    cap.status = 500
    with pytest.raises(ChannelError, match="HTTP 500"):
        webhook.send(n, {"url": f"{base}/hook"})
    with pytest.raises(ChannelError, match="http"):
        webhook.send(n, {"url": "file:///etc/passwd"})


@pytest.mark.parametrize("name,key,url", [
    ("webhook", "url", "https://example.org/hook path"),
    ("discord", "webhook", "https://discord.com/api/webhooks/1/a b"),
    ("mattermost", "webhook", "https://chat.example/hooks/a b"),
    ("ntfy", "url", "https://ntfy.example/a b"),
])
def test_providers_refuse_addresses_with_spaces(name, key, url, monkeypatch):
    module = _provider(name)
    called = []
    monkeypatch.setattr(module, "_open",
                        lambda req, timeout=None: called.append(req))
    settings = {"topic": "t", key: url} if name == "ntfy" else {key: url}
    with pytest.raises(ChannelError, match=r"space|valid"):
        module.send(_cn(), settings)
    assert called == []


def test_one_users_bad_address_does_not_disable_the_channel(bundled_channel_host):
    channel_settings.update_my_channel("alice", "webhook", True,
                                       {"url": "https://example.org/bad path"})
    for _ in range(6):
        with pytest.raises(notifiers.NotifierError, match=r"space|valid"):
            notify.send_test("webhook", user="alice")
    loaded = bundled_channel_host.plugins["spooler.notify.webhook"]
    assert loaded.state == host_mod.STARTED
    assert loaded.failures == {}


@pytest.mark.parametrize("name,key,url,exc", [
    ("webhook", "url", "https://example.org/\u00e5",
     UnicodeEncodeError("ascii", "https://example.org/\u00e5", 20, 21, "bad")),
    ("discord", "webhook", "https://discord.com/api/webhooks/1/a\u00e5",
     UnicodeEncodeError("ascii", "a\u00e5", 1, 2, "bad")),
    ("mattermost", "webhook", "https://chat.example/hooks/a\u00e5",
     UnicodeEncodeError("ascii", "a\u00e5", 1, 2, "bad")),
    ("ntfy", "url", "https://ntfy.example/a\u00e5",
     UnicodeEncodeError("ascii", "a\u00e5", 1, 2, "bad")),
    ("webhook", "url", "https://a..b/x",
     UnicodeError("label empty or too long")),
])
def test_providers_turn_unencodable_and_malformed_addresses_into_expected_errors(
        name, key, url, exc, monkeypatch):
    module = _provider(name)
    def boom(*a, **k):
        raise exc
    monkeypatch.setattr(module, "_open", boom)
    settings = {"topic": "t", key: url} if name == "ntfy" else {key: url}
    with pytest.raises(ChannelError, match=r"address|token"):
        module.send(_cn(), settings)


def test_ntfy_refuses_a_token_with_characters_that_cannot_be_sent(monkeypatch):
    ntfy = _provider("ntfy")
    def boom(*a, **k):
        raise UnicodeEncodeError("latin-1", "tk_\u2019bad", 3, 4, "bad")
    monkeypatch.setattr(ntfy, "_open", boom)
    with pytest.raises(ChannelError, match=r"address|token"):
        ntfy.send(_cn(), {"url": "https://ntfy.example", "topic": "t",
                          "token": "tk_\u2019bad"})


def test_telegram_refuses_a_token_with_characters_that_cannot_be_sent(monkeypatch):
    telegram = _provider("telegram")
    def boom(*a, **k):
        raise UnicodeEncodeError("ascii", "bot123:\u00e5BC", 6, 7, "bad")
    monkeypatch.setattr(telegram, "_open", boom)
    with pytest.raises(ChannelError, match=r"address|token") as e:
        telegram.send(_cn(), {"token": "123:\u00e5BC", "chat_id": "42"})
    assert "\u00e5BC" not in str(e.value)


@pytest.mark.parametrize("channel,settings", [
    ("webhook", {"url": "https://example.org/\u00e5"}),
    ("telegram", {"token": "123:\u00e5BC", "chat_id": "42"}),
])
def test_one_users_unencodable_setting_does_not_disable_the_channel(
        bundled_channel_host, channel, settings, monkeypatch):
    class _Opener:
        def open(self, req, timeout=None):
            raise UnicodeEncodeError("ascii", "x", 0, 1, "bad")
    monkeypatch.setattr("urllib.request.build_opener", lambda *a, **k: _Opener())
    channel_settings.update_my_channel("alice", channel, True, settings)
    for _ in range(6):
        with pytest.raises(notifiers.NotifierError, match=r"address|token"):
            notify.send_test(channel, user="alice")
    loaded = bundled_channel_host.plugins[f"spooler.notify.{channel}"]
    assert loaded.state == host_mod.STARTED
    assert loaded.failures == {}
@pytest.fixture
def redirect_capture():
    class Handler(BaseHTTPRequestHandler):
        seen: list[tuple[str, str, dict]] = []
        code = 302
        location = "/moved"

        def _redirect(self):
            length = int(self.headers.get("Content-Length", 0) or 0)
            self.rfile.read(length)
            Handler.seen.append((self.command, self.path,
                                 {k.lower(): v for k, v in self.headers.items()}))
            self.send_response(Handler.code)
            self.send_header("Location", Handler.location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_POST = _redirect
        do_PUT = _redirect

        def do_GET(self):
            Handler.seen.append(("GET", self.path, {}))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    Handler.location = "/moved"
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02},
                     daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", Handler
    finally:
        srv.shutdown()


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("name", ["webhook", "discord", "mattermost", "ntfy"])
def test_providers_refuse_redirects_without_leaking_the_target(name, code, redirect_capture):
    base, seen = redirect_capture
    seen.code = code
    module = _provider(name)
    settings = {
        "webhook": {"url": f"{base}/hook"},
        "discord": {"webhook": f"{base}/api/webhooks/1/abc"},
        "mattermost": {"webhook": f"{base}/hooks/abc"},
        "ntfy": {"url": base, "topic": "t", "token": "tk_secret"},
    }[name]
    with pytest.raises(ChannelError, match=r"redirects to") as e:
        module.send(_cn(), settings)
    assert "/moved" not in str(e.value)
    assert "tk_secret" not in str(e.value)
    # Only the original POST happened; the redirect target was never fetched.
    assert [(m, p) for m, p, _h in seen.seen] == [("POST", {
        "webhook": "/hook", "discord": "/api/webhooks/1/abc",
        "mattermost": "/hooks/abc", "ntfy": "/t",
    }[name])]


def test_redirect_error_names_only_the_scheme_or_host_without_secrets(redirect_capture):
    base, seen = redirect_capture
    module = _provider("webhook")
    seen.location = base.replace("http://", "https://", 1) + "/hook?key=SECRETKEY"
    with pytest.raises(ChannelError, match=r"redirects to https\. Use the https address") as e:
        module.send(_cn(), {"url": f"{base}/hook"})
    assert "SECRETKEY" not in str(e.value)
    assert "127.0.0.1" not in str(e.value)
    seen.location = "https://new.example/api/webhooks/1/SECRETHOOK?key=SECRETKEY"
    with pytest.raises(ChannelError, match=r"different host \(https://new\.example\)") as e:
        module.send(_cn(), {"url": f"{base}/hook"})
    assert "SECRETHOOK" not in str(e.value)
    assert "SECRETKEY" not in str(e.value)


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_telegram_request_refuses_redirects_without_leaking_the_token(
        code, redirect_capture):
    base, seen = redirect_capture
    seen.code = code
    telegram = _provider("telegram")
    with pytest.raises(ChannelError, match=r"redirects to") as e:
        telegram._request(f"{base}/bot111:SECRETTOKEN/sendMessage",
                          data=b"{}", method="POST")
    assert "SECRETTOKEN" not in str(e.value)
    assert seen.seen and seen.seen[0][0] == "POST"


def test_telegram_api_uses_the_no_redirect_opener(monkeypatch):
    telegram = _provider("telegram")
    seen = []

    class _Resp:
        def __init__(self):
            self._data = b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            data, self._data = self._data, b""
            return data if n is None or n < 0 else data[:n]

    def fake_open(req, timeout=None):
        seen.append((req.full_url, timeout))
        return _Resp()

    monkeypatch.setattr(telegram, "_open", fake_open)
    monkeypatch.setattr(telegram.urllib.request, "urlopen",
                        lambda *a, **k: pytest.fail("urlopen was used"))
    assert telegram._api("111:SECRET", "getUpdates", b"{}", timeout=2) == {"ok": True}
    assert seen == [("https://api.telegram.org/bot111:SECRET/getUpdates", 2)]


def test_telegram_api_reports_a_redirect_without_leaking_the_token(monkeypatch):
    telegram = _provider("telegram")

    def redirect(req, timeout=None):
        raise ChannelError("The server redirects to https. Use the https address instead.")

    monkeypatch.setattr(telegram, "_open", redirect)
    with pytest.raises(telegram.TelegramError, match=r"redirects to https") as e:
        telegram._api("111:SECRETTOKEN", "sendMessage", b"{}", timeout=1)
    assert "SECRETTOKEN" not in str(e.value)


@pytest.mark.parametrize("name", ["webhook", "discord", "mattermost", "ntfy", "telegram"])
@pytest.mark.parametrize("old_url,new_url,expected", [
    ("http://h/x", "https://h:443/x",
     "The server redirects to https. Use the https address instead."),
    ("http://h/x", "https://h/x",
     "The server redirects to https. Use the https address instead."),
    ("http://h:8080/x", "https://h:8443/x",
     "The server redirects to https on port 8443. Use that address instead."),
    ("http://h:8080/x", "http://h:9090/x",
     "The server redirects to port 9090. Use that address instead."),
    ("http://h:8080/x", "https://h:443/x",
     "The server redirects to https on its default port. Use that address instead."),
    ("http://h/x", "https://new.example/api/webhooks/1/SECRETHOOK?key=SECRETKEY",
     "The server redirects to a different host (https://new.example). Use that address instead."),
])
def test_redirect_error_messages_are_port_aware_and_secret_free(
        name, old_url, new_url, expected):
    import urllib.request
    module = _provider(name)
    message = module._redirect_error(urllib.request.Request(old_url), new_url)
    assert message == expected
    assert "SECRET" not in message


def test_telegram_provider_message_photo_topic_and_errors(monkeypatch):
    telegram = _provider("telegram")
    calls = []
    def fake_request(url, data=None, headers=None, method=None):
        calls.append({"url": url, "data": data, "headers": headers or {}, "method": method})
        return b"{}"
    monkeypatch.setattr(telegram, "_request", fake_request)
    telegram.send(_cn(title="Title", body="Body"),
                  {"token": "123:ABC", "chat_id": "42"})
    assert calls[0]["url"] == "https://api.telegram.org/bot123:ABC/sendMessage"
    assert json.loads(calls[0]["data"]) == {"chat_id": "42", "text": "Title\nBody"}
    telegram.send(_cn(title="Title", body="Body", image=b"\xff\xd8x\xff\xd9"),
                  {"token": "123:ABC", "chat_id": "-100123", "thread_id": "7"})
    assert calls[1]["url"].endswith("/sendPhoto")
    assert b'name="photo"' in calls[1]["data"]
    assert b'name="message_thread_id"' in calls[1]["data"]
    with pytest.raises(ChannelError, match="number"):
        telegram.send(_cn(), {"token": "123:ABC", "chat_id": "-100123",
                              "thread_id": "abc"})
    with pytest.raises(ChannelError, match="token"):
        telegram.send(_cn(), {"token": "", "chat_id": "42"})


def test_telegram_provider_never_leaks_the_token_in_errors(monkeypatch):
    telegram = _provider("telegram")
    import urllib.error
    def boom(*a, **k):
        raise urllib.error.URLError("connection refused")
    monkeypatch.setattr(telegram, "_open", boom)
    with pytest.raises(ChannelError, match="refused") as e:
        telegram.send(_cn(), {"token": "123:SECRETTOKEN", "chat_id": "42"})
    assert "SECRETTOKEN" not in str(e.value)


@pytest.mark.parametrize("name", ["ntfy", "telegram", "discord", "mattermost", "webhook"])
def test_provider_requests_identify_as_spooler_and_keep_explicit_user_agent(
        name, monkeypatch):
    module = _provider(name)
    seen = []

    class _Resp:
        def __init__(self):
            self._data = b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            data, self._data = self._data, b""
            return data if n is None or n < 0 else data[:n]

    def fake_urlopen(req, timeout=None):
        seen.append(req)
        return _Resp()

    monkeypatch.setattr(module, "_open", fake_urlopen)
    url = ("https://api.telegram.org/bot123:SECRET/sendMessage"
           if name == "telegram" else "https://example.org/hook")
    module._request(url, data=b"{}")
    module._request(url, data=b"{}", headers={"user-agent": "Mine"})
    assert seen[0].get_header("User-agent") == "Spooler"
    assert seen[1].get_header("User-agent") == "Mine"


# ── core delivery through plugin providers ───────────────────────────────────

def _write_test_channel(root, plugin_id="org.example.chat", key="org.example.chat",
                        *, supports_image=True, async_send=False, body=None):
    extra = CHANNEL_FIELDS
    if not supports_image:
        extra = "supports_image = false\n" + extra
    entry = body or f"""
        import asyncio
        seen = []
        def send(n, settings):
            seen.append((n, dict(settings)))
        async def send_async(n, settings):
            seen.append((n, dict(settings)))
        def setup(core):
            core.channels.register(send_async if {async_send!r} else send)
    """
    return _write_channel_plugin(root, plugin_id, key, channel_extra=extra, entry=entry)


def _local_host(tmp_path, *, failure_limit=2, channel_timeout=10.0):
    user, bundled = _host_roots(tmp_path)
    h = host_mod.PluginHost(user, bundled_directory=bundled, long_timeout=1.0,
                            short_timeout=1.0, failure_limit=failure_limit,
                            channel_timeout=channel_timeout)
    return h, user


@pytest.fixture
def use_host(monkeypatch):
    def install(h):
        monkeypatch.setattr(host_mod, "host", h)
        return h
    return install


async def test_delivery_calls_sync_and_async_providers_with_effective_settings(
        tmp_path, use_host, monkeypatch):
    _write_test_channel(tmp_path / "user-plugins", "org.example.chat",
                        "org.example.chat", async_send=True)
    h, _ = _local_host(tmp_path)
    use_host(h)
    await h.load_all()
    channel_settings.update_shared_channel("org.example.chat", {
        "url": "https://example.org", "secret": "s3cret-value"})
    assert "org.example.chat" in channel_settings.active_channel_keys()
    n = notify.Notification("print_error", "p1", "Title", "Body", priority="high",
                            printer_name="Bench")
    notify.send_test("org.example.chat")
    await asyncio.sleep(0)
    module = h.plugins["org.example.chat"].module
    assert len(module.seen) == 1
    sent, settings = module.seen[0]
    assert sent.is_test is True and sent.event == "test"
    assert settings["secret"] == "s3cret-value"
    assert settings["url"] == "https://example.org"

    # Shared delivery keeps the event and image, and a user target resolves fallback.
    image = b"\xff\xd8x\xff\xd9"
    n.image = image
    notifiers.send("org.example.chat", n)
    assert module.seen[-1][0].event == "print_error"
    assert module.seen[-1][0].image == image

    channel_settings.update_my_channel("alice", "org.example.chat", True,
                                       {"target": "desk", "secret": ""})
    assert dict(channel_settings.user_channels_active("alice"))["org.example.chat"]["secret"] == "s3cret-value"
    assert channel_settings.describe_my_channels("alice")["org.example.chat"]["configured"] is True


async def test_supports_image_false_strips_the_image(tmp_path, use_host):
    _write_test_channel(tmp_path / "user-plugins", "org.example.text",
                        "org.example.text", supports_image=False)
    h, _ = _local_host(tmp_path)
    use_host(h)
    await h.load_all()
    channel_settings.update_shared_channel("org.example.text", {
        "url": "https://example.org", "secret": "s3cret-value"})
    n = notify.Notification("print_complete", "p1", "T", "B",
                            image=b"\xff\xd8x\xff\xd9")
    notifiers.send("org.example.text", n)
    sent, _ = h.plugins["org.example.text"].module.seen[0]
    assert sent.image is None


async def test_expected_channel_error_is_recorded_without_the_breaker(
        tmp_path, use_host):
    user, bundled = _host_roots(tmp_path)
    _write_test_channel(user, "org.example.expected", "org.example.expected", body="""
        from spooler_plugin import ChannelError
        def send(n, settings):
            raise ChannelError("The service said no.")
        def setup(core):
            core.channels.register(send)
    """)
    h = host_mod.PluginHost(user, bundled_directory=bundled, failure_limit=1,
                            long_timeout=1.0, short_timeout=1.0)
    use_host(h)
    await h.load_all()
    channel_settings.update_shared_channel("org.example.expected", {
        "url": "https://example.org", "secret": "s3cret-value"})
    diagnostics.clear_records()
    for _ in range(2):
        with pytest.raises(notifiers.NotifierError, match="service said no"):
            notify.send_test("org.example.expected")
    loaded = h.plugins["org.example.expected"]
    assert loaded.state == host_mod.STARTED and loaded.failures == {}
    records = [r for r in diagnostics.recent_records() if r["code"] == "channel_error"]
    assert records and records[-1]["count"] == 2


async def test_unexpected_provider_failure_uses_the_breaker_and_other_channels_run(
        tmp_path, use_host, monkeypatch):
    user, bundled = _host_roots(tmp_path)
    _write_test_channel(user, "org.example.bad", "org.example.bad", body="""
        def send(n, settings):
            raise RuntimeError("secret bug")
        def setup(core):
            core.channels.register(send)
    """)
    _write_test_channel(user, "org.example.good", "org.example.good")
    h = host_mod.PluginHost(user, bundled_directory=bundled, failure_limit=1,
                            long_timeout=1.0, short_timeout=1.0)
    use_host(h)
    await h.load_all()
    for key in ("org.example.bad", "org.example.good"):
        channel_settings.update_shared_channel(key, {
            "url": "https://example.org", "secret": "s3cret-value"})
    good = h.plugins["org.example.good"].module
    diagnostics.clear_records()
    notify._deliver(notify.Notification("print_complete", "p1", "T"), [
        "org.example.bad", "org.example.good"])
    assert h.plugins["org.example.bad"].state == host_mod.DISABLED
    assert len(good.seen) == 1
    assert any(r["code"] == "channel_failed" for r in diagnostics.recent_records())


async def test_provider_timeout_disables_after_breaker(tmp_path, use_host):
    user, bundled = _host_roots(tmp_path)
    _write_test_channel(user, "org.example.slow", "org.example.slow", body="""
        import time
        def send(n, settings):
            time.sleep(0.2)
        def setup(core):
            core.channels.register(send)
    """)
    h = host_mod.PluginHost(user, bundled_directory=bundled, failure_limit=1,
                            long_timeout=1.0, short_timeout=1.0, channel_timeout=0.05)
    use_host(h)
    await h.load_all()
    channel_settings.update_shared_channel("org.example.slow", {
        "url": "https://example.org", "secret": "s3cret-value"})
    diagnostics.clear_records()
    with pytest.raises(TimeoutError):
        notify.send_test("org.example.slow")
    assert h.plugins["org.example.slow"].state == host_mod.DISABLED
    assert any("timed out" in r["message"] for r in diagnostics.recent_records())


async def test_async_channel_provider_runs_off_the_main_loop_and_keeps_semantics(
        tmp_path, use_host):
    user, bundled = _host_roots(tmp_path)
    main_ident = threading.get_ident()
    main_loop = asyncio.get_running_loop()
    _write_channel_plugin(user, "org.example.async", "org.example.async", CHANNEL_FIELDS, entry="""
        import asyncio, threading
        from spooler_plugin import ChannelError
        seen = {}
        async def send(n, settings):
            seen["ident"] = threading.get_ident()
            seen["thread"] = threading.current_thread().name
            seen["loop"] = asyncio.get_running_loop()
            if settings.get("url") == "https://error.invalid":
                raise ChannelError("expected async failure")
            if settings.get("url") == "https://slow.invalid":
                await asyncio.sleep(1)
        def setup(core):
            core.channels.register(send)
    """)
    h = host_mod.PluginHost(user, bundled_directory=bundled, failure_limit=1,
                            long_timeout=1.0, short_timeout=1.0, channel_timeout=0.15)
    use_host(h)
    await h.load_all()
    module = h.plugins["org.example.async"].module
    record = ChannelNotification(event="test", title="test")

    await h.send_channel("org.example.async", "org.example.async", record,
                         {"url": "https://ok.invalid", "secret": "s3cret-value"})
    assert module.seen["ident"] != main_ident
    assert str(module.seen["thread"]).startswith("spooler-plugin")
    assert module.seen["loop"] is not main_loop

    with pytest.raises(ChannelError, match="expected async failure"):
        await h.send_channel("org.example.async", "org.example.async", record,
                             {"url": "https://error.invalid", "secret": "s3cret-value"})
    assert h.plugins["org.example.async"].state == host_mod.STARTED
    assert h.plugins["org.example.async"].failures == {}

    ticks = 0

    async def ticker():
        nonlocal ticks
        for _ in range(5):
            ticks += 1
            await asyncio.sleep(0.005)

    tick_task = asyncio.create_task(ticker())
    with pytest.raises(TimeoutError):
        await h.send_channel("org.example.async", "org.example.async", record,
                             {"url": "https://slow.invalid", "secret": "s3cret-value"})
    await tick_task
    assert ticks == 5
    assert h.plugins["org.example.async"].state == host_mod.DISABLED


async def test_core_tasks_to_thread_uses_plugin_executor_deadline_and_keeps_loop_free(
        tmp_path, use_host):
    import time
    user, bundled = _host_roots(tmp_path)
    _write_channel_plugin(user, "org.example.tasks", "org.example.tasks", entry="""
        def setup(core):
            global c
            c = core
            core.channels.register(lambda n, settings: None)
    """)
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    use_host(h)
    await h.load_all()
    c = h.plugins["org.example.tasks"].module.c

    name = await c.tasks.to_thread(lambda: threading.current_thread().name)
    assert str(name).startswith("spooler-plugin")
    assert await c.tasks.to_thread(lambda a, b: a + b, 2, 3, timeout=1.0) == 5
    with pytest.raises(ValueError, match="timeout"):
        await c.tasks.to_thread(lambda: None, timeout=0)

    ticks = 0

    async def ticker():
        nonlocal ticks
        for _ in range(4):
            ticks += 1
            await asyncio.sleep(0.01)

    tick_task = asyncio.create_task(ticker())
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        await c.tasks.to_thread(time.sleep, 0.4, timeout=0.05)
    assert time.monotonic() - started < 0.3
    await tick_task
    assert ticks == 4


async def test_fake_host_tasks_to_thread_matches_result_and_timeout(tmp_path):
    import time
    from plugins import testing as fake_testing
    entry = tmp_path / "plugin.py"
    entry.write_text("def setup(core):\n    global c\n    c = core\n")
    host = fake_testing.FakeHost()
    module = host.load(entry)
    assert await module.c.tasks.to_thread(lambda x: x * 2, 21) == 42
    with pytest.raises(TimeoutError):
        await module.c.tasks.to_thread(time.sleep, 0.2, timeout=0.02)
    await host.close()


async def test_camera_snapshot_error_is_redacted(tmp_path, use_host, caplog):
    user, bundled = _host_roots(tmp_path)
    _write_channel_plugin(user, "org.example.cam", "org.example.cam", entry="""
        def setup(core):
            global c
            c = core
            core.channels.register(lambda n, settings: None)
    """)
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    use_host(h)
    await h.load_all()
    c = h.plugins["org.example.cam"].module.c

    class _Printer:
        id = "p1"
        name = "Bench"
        ip = "192.0.2.5"
        access_code = ""
        mainboard_id = ""
        attrs: dict = {}

        async def picture_with_light(self):
            raise RuntimeError("camera failed with camera-secret-token")

    diagnostics.register_plugin_secret("camera-secret-token")
    state.printers["p1"] = _Printer()
    with caplog.at_level("INFO"):
        assert await c.cameras.picture("p1") is None
    assert "camera-secret-token" not in caplog.text
    assert "<redacted>" in caplog.text


# ── generic HTTP API ─────────────────────────────────────────────────────────

def _call(method, path, cookie=None, body=None):
    raw = json.dumps(body).encode() if body is not None else b""
    headers = {"Content-Length": str(len(raw))}
    if cookie:
        headers["Cookie"] = f"{auth.SESSION_COOKIE}={cookie}"

    async def go():
        app = transport.create_app()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
                base_url="http://test") as c:
            return await c.request(method, path, headers=headers, content=raw)

    r = asyncio.run(go())
    try:
        data = r.json() if r.content else None
    except Exception:
        data = None
    return r.status_code, data


@pytest.fixture
def login(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    auth._sessions.clear()
    users.ensure_initialised()
    users.create_user("boss", "secret1", "admin")
    users.create_user("kid", "secret1", "operator")
    yield {"boss": auth._create_session("boss"), "kid": auth._create_session("kid")}
    auth._sessions.clear()


def test_shared_channel_api_permissions_validation_and_secrets(
        bundled_channel_host, login):
    assert _call("GET", "/api/notification-settings")[0] == 401
    assert _call("PATCH", "/api/notification-settings/channels/ntfy",
                 body={"values": {"topic": "t"}})[0] == 401
    status, data = _call("GET", "/api/notification-settings", login["kid"])
    assert status == 200
    channels = {c["key"]: c for c in data["channels"]}
    assert {"webpush", "mqtt", "ntfy", "telegram", "discord", "webhook"} <= set(channels)
    # A user without settings.manage only sees each shared channel's name and type.
    assert all(set(c) == {"key", "label"} for c in data["channels"])
    assert channels["webpush"]["label"] == "Browser push"
    assert channels["ntfy"]["label"] == "ntfy"

    status, data = _call("GET", "/api/notification-settings", login["boss"])
    assert status == 200
    channels = {c["key"]: c for c in data["channels"]}
    assert channels["webpush"]["core"] is True
    assert channels["ntfy"]["plugin_id"] == "spooler.notify.ntfy"
    ntfy_fields = {f["key"]: f for f in channels["ntfy"]["fields"]}
    assert ntfy_fields["url"]["default"] == "https://ntfy.sh"
    assert ntfy_fields["token"]["secret"] is True
    assert ntfy_fields["token"]["value"] == ""

    status, data = _call("PATCH", "/api/notification-settings/channels/ntfy", login["kid"],
                         {"values": {"topic": "t"}})
    assert status == 403
    status, data = _call("PATCH", "/api/notification-settings/channels/ntfy", login["boss"],
                         {"values": {"nope": "x"}})
    assert status == 400 and "no field" in data["error"]
    status, data = _call("PATCH", "/api/notification-settings/channels/ntfy", login["boss"],
                         {"values": {"topic": "t", "token": "short"}})
    assert status == 400 and "at least 6" in data["error"]
    status, data = _call("PATCH", "/api/notification-settings/channels/ntfy", login["boss"],
                         {"values": {"url": "ftp://bad.example"}})
    assert status == 400 and "http:// or https://" in data["error"]
    status, data = _call("PATCH", "/api/notification-settings/channels/ntfy", login["boss"],
                         {"values": {"topic": "secret-topic-xyz", "token": "s3cret-value"}})
    assert status == 200 and data["ok"] is True
    assert "s3cret-value" not in json.dumps(data)
    assert data["channel"]["configured"] is True and data["channel"]["active"] is True
    assert any("s3cret-value" in s for s in diagnostics._plugin_secrets)
    status, data = _call("GET", "/api/notification-settings", login["boss"])
    dumped = json.dumps(data)
    assert "s3cret-value" not in dumped
    ntfy = next(c for c in data["channels"] if c["key"] == "ntfy")
    fields = {f["key"]: f for f in ntfy["fields"]}
    assert fields["token"]["set"] is True and fields["token"]["value"] == ""
    assert fields["topic"]["value"] == "secret-topic-xyz"

    status, data = _call("GET", "/api/notification-settings", login["kid"])
    assert status == 200
    kid_dump = json.dumps(data)
    assert "s3cret-value" not in kid_dump
    assert "secret-topic-xyz" not in kid_dump
    assert '"topic"' not in kid_dump and '"url"' not in kid_dump
    assert all(set(c) == {"key", "label"} for c in data["channels"])

    status, _ = _call("PATCH", "/api/notification-settings/channels/ntfy", login["boss"],
                      {"values": {"topic": "t", "token": ""}})
    assert status == 200
    status, data = _call("GET", "/api/notification-settings", login["boss"])
    ntfy = next(c for c in data["channels"] if c["key"] == "ntfy")
    assert {f["key"]: f for f in ntfy["fields"]}["token"]["set"] is True
    status, data = _call("PATCH", "/api/notification-settings/channels/ntfy", login["boss"],
                         {"clear": ["token"]})
    assert status == 200
    assert {f["key"]: f for f in data["channel"]["fields"]}["token"]["set"] is False
    status, _ = _call("PATCH", "/api/notification-settings/channels/nope", login["boss"],
                      {"values": {}})
    assert status == 404


def test_shared_channel_metadata_is_full_when_login_is_off(
        bundled_channel_host, login, monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", False)
    status, data = _call("GET", "/api/notification-settings")
    assert status == 200
    channels = {c["key"]: c for c in data["channels"]}
    assert channels["ntfy"]["plugin_id"] == "spooler.notify.ntfy"
    assert "fields" in channels["ntfy"]


def test_shared_test_route_maps_channels_and_states(bundled_channel_host, login,
                                                     http_capture, monkeypatch):
    base, cap = http_capture
    status, data = _call("POST", "/api/integrations/ntfy/test", login["boss"])
    assert status == 200 and data["ok"] is False and "settings" in data["message"]
    channel_settings.update_shared_channel("ntfy", {"url": base, "topic": "t"})
    status, data = _call("POST", "/api/integrations/ntfy/test", login["boss"])
    assert status == 200 and data["ok"] is True
    assert cap.seen and cap.seen[-1]["method"] == "POST"
    assert cap.seen[-1]["path"] == "/t"
    assert cap.seen[-1]["body"] == b"If you can read this, this channel works."
    status, data = _call("POST", "/api/integrations/ntfy/test", login["kid"])
    assert status == 403

    monkeypatch.setattr(channel_settings, "find_channel", lambda key, host_obj=None: None)
    status, data = _call("POST", "/api/integrations/nope/test", login["boss"])
    assert status == 404


def test_disabled_channel_plugin_is_rejected_by_delivery_and_config(bundled_channel_host,
                                                                    login):
    asyncio.run(bundled_channel_host.disable_plugin("spooler.notify.ntfy"))
    status, data = _call("POST", "/api/integrations/ntfy/test", login["boss"])
    assert status == 403 and data["error"] == "channel_disabled"
    status, data = _call("GET", "/api/notification-settings", login["boss"])
    ntfy = next(c for c in data["channels"] if c["key"] == "ntfy")
    assert ntfy["enabled"] is False and ntfy["active"] is False
    assert ntfy["label"] == "ntfy"  # metadata still available while disabled
    status, data = _call("GET", "/api/my-channels", login["boss"])
    assert status == 200 and "ntfy" not in data["channels"]


def test_my_channels_api_generic_fields_fallback_secrets_and_removal(
        bundled_channel_host, login, http_capture):
    base, cap = http_capture
    users.update_role("operator", permissions=["view", "notify.channels"])
    status, data = _call("PATCH", "/api/my-channels", login["kid"], {
        "channel": "telegram", "enabled": True,
        "values": {"chat_id": "42", "token": ""}})
    assert status == 200
    tg = data["channels"]["telegram"]
    assert tg["label"] == "Telegram" and tg["user_help"]
    assert tg["configured"] is False  # needs the shared bot or own token
    fields = {f["key"]: f for f in tg["fields"]}
    assert fields["token"]["fallback_shared"] is True

    channel_settings.update_shared_channel("telegram", {
        "token": "111:shared", "chat_id": "shared-chat"})
    status, data = _call("GET", "/api/my-channels", login["kid"])
    tg = data["channels"]["telegram"]
    assert tg["configured"] is True
    fields = {f["key"]: f for f in tg["fields"]}
    assert fields["token"]["fallback_set"] is True

    status, data = _call("PATCH", "/api/my-channels", login["kid"], {
        "channel": "webhook", "enabled": True,
        "values": {"url": f"{base}/user-hook"}})
    assert status == 200 and data["channels"]["webhook"]["configured"] is True
    assert f"{base}" not in json.dumps(data)
    status, data = _call("PATCH", "/api/my-channels", login["kid"], {
        "channel": "ntfy", "values": {"nope": "x"}})
    assert status == 400

    status, d = _call("POST", "/api/my-channels/webhook/test", login["kid"])
    assert status == 200 and d["ok"] is True
    assert cap.seen and json.loads(cap.seen[-1]["body"])["event"] == "test"
    status, data = _call("POST", "/api/my-channels/webhook/test", login["boss"])
    assert status == 400 and data["ok"] is False

    # Deleting the user clears their destination records.
    status, _ = _call("DELETE", "/api/users/kid", login["boss"])
    assert status == 200
    assert destinations.personal_destinations("kid") == []
    assert "kid" not in (persistence.DATA_DIR / "notification-destinations.json").read_text()


def test_deleting_a_user_directly_clears_records_even_for_an_unknown_plugin(
        bundled_channel_host, login):
    channel_settings.update_my_channel("boss", "ntfy", True, {"topic": "mine"})
    users.create_user("tempuser", "secret1", "viewer")
    # A record under a plugin id no longer in the catalog is cleaned too.
    extra = persistence.DATA_DIR / "plugin-data" / "org.example.removed" / "channels.json"
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_text(json.dumps({"shared": {}, "users": {
        "tempuser": {"enabled": True, "values": {}, "secrets": {}},
        "boss": {"enabled": True, "values": {}, "secrets": {}}}}))
    users.delete_user("tempuser")
    left = json.loads(extra.read_text())["users"]
    assert "tempuser" not in left and "boss" in left
    # The boss's declared-plugin channel record is untouched.
    assert channel_settings.user_channels_active("boss")


def test_my_channels_requires_permission_and_login(bundled_channel_host, login):
    status, data = _call("GET", "/api/my-channels", login["kid"])
    assert status == 403 and data["need"] == "notify.channels"
    status, data = _call("PATCH", "/api/my-channels", login["kid"],
                         {"channel": "ntfy", "enabled": True, "values": {"topic": "t"}})
    assert status == 403 and data["need"] == "notify.channels"
    status, data = _call("POST", "/api/my-channels/ntfy/test", login["kid"])
    assert status == 403 and data["need"] == "notify.channels"
    status, data = _call("GET", "/api/my-channels")
    assert status in (400, 401)

    users.update_role("operator", permissions=["view", "notify.channels"])
    status, data = _call("PATCH", "/api/my-channels", login["kid"], {
        "channel": "ntfy", "enabled": True,
        "values": {"topic": "t", "url": "ftp://bad.example"}})
    assert status == 400 and "http:// or https://" in data["error"]
    status, data = _call("PATCH", "/api/my-channels", login["kid"], {
        "channel": "webhook", "enabled": True, "values": {"url": "short"}})
    assert status == 400 and "at least 6" in data["error"]
    # Taking the permission away refuses the own-channel route again.
    users.update_role("operator", permissions=["view"])
    assert _call("GET", "/api/my-channels", login["kid"])[0] == 403
    assert _call("POST", "/api/my-channels/webhook/test", login["kid"])[0] == 403


def test_user_channel_delivery_respects_printer_visibility_and_event_choice(
        bundled_channel_host, login, monkeypatch):
    from notify import push
    from notify import Notification
    users.update_role("operator", permissions=["view", "notify.channels"])
    users.set_user_printers("kid", ["p2"])
    channel_settings.update_my_channel("kid", "ntfy", True, {"topic": "kid-topic"})
    push.save_notif_settings({"started": {"enabled": True}, "finished": {"enabled": True}})
    push.save_user_event_choices("kid", {"started": True})
    captured = []
    monkeypatch.setattr(notify._executor, "submit",
                        lambda fn, n, channels: captured.append((fn, n, channels)))
    monkeypatch.setattr(notifiers, "active_channels", lambda: [])
    assert notify.notify(Notification("print_started", "p1", "T")) is False  # hidden printer
    assert notify.notify(Notification("print_complete", "p2", "T")) is False  # event off
    assert notify.notify(Notification("print_started", "p2", "T")) is True
    _fn, _n, channels = captured[-1]
    assert [(label, name) for label, name, _user in channels] == [("kid/ntfy", "ntfy")]


# ── migration from legacy files, flags and old backups ───────────────────────

def _copy_bundled(tmp_path):
    import shutil
    bundled = tmp_path / "bundled-plugins"
    shutil.copytree(host_mod.bundled_plugins_dir(), bundled)
    user = tmp_path / "user-plugins"
    user.mkdir()
    return user, bundled


def _write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def test_migration_imports_settings_users_and_enables_only_channels_in_use(tmp_path):
    user, bundled = _copy_bundled(tmp_path)
    _write_json(config.INTEGRATIONS_FILE, {
        "ntfy.topic": "my printers", "ntfy.token": "tk_secret_token",
        "telegram.token": "123:telegram-token", "telegram.chat_id": "42",
        "discord.webhook": "https://discord.com/api/webhooks/1/abc",
    })
    _write_json(features.FEATURES_FILE, {
        "notify_ntfy": True, "notify_telegram": False, "telegram_commands": True,
    })
    _write_json(persistence.DATA_DIR / "notification_channels.json", {
        "alice": {
            "discord": {"enabled": True,
                        "values": {"discord.webhook": "https://discord.com/api/webhooks/2/user"}},
            "webhook": {"enabled": True, "values": {"webhook.url": "https://example.org/u"}},
        },
        "bob": {"ntfy": {"enabled": False, "values": {"ntfy.topic": "off"}}},
    })
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    started = asyncio.run(h.load_all())
    # ntfy shared configured + flag not false; discord per-user enabled configured
    # + flag absent (default was true).  Telegram has explicit false; webhook was
    # only enabled for a user but its flag is absent too, so it is enabled as well.
    assert "spooler.notify.ntfy" in started
    assert "spooler.notify.discord" in started
    assert "spooler.notify.webhook" in started
    assert "spooler.notify.telegram" not in h.plugins
    assert h.catalog_entry("spooler.notify.telegram")["enabled"] is False

    ntfy_data = data_mod.ChannelData(
        "spooler.notify.ntfy",
        h.channel_manifest("spooler.notify.ntfy").channel)
    assert ntfy_data.shared_effective()["topic"] == "my printers"
    assert ntfy_data.shared_effective()["token"] == "tk_secret_token"
    assert "tk_secret_token" not in ntfy_data.path.read_text()

    tg_data = data_mod.ChannelData(
        "spooler.notify.telegram",
        h.channel_manifest("spooler.notify.telegram").channel)
    assert tg_data.shared_effective()["token"] == "123:telegram-token"
    # Old commands feature moved into the Telegram plugin's settings form.
    tg_settings = json.loads((persistence.DATA_DIR / "plugin-data" /
                              "spooler.notify.telegram" / "settings.json").read_text())
    assert tg_settings == {"commands_enabled": True}

    discord_data = data_mod.ChannelData(
        "spooler.notify.discord",
        h.channel_manifest("spooler.notify.discord").channel)
    record = discord_data.user_record("alice")
    assert record["enabled"] is True
    assert discord_data.user_effective("alice")["webhook"] == (
        "https://discord.com/api/webhooks/2/user")
    # Disabled user record is preserved too.
    assert ntfy_data.user_record("bob")["enabled"] is False
    # Old files are preserved for downgrade.
    assert config.INTEGRATIONS_FILE.exists()
    assert (persistence.DATA_DIR / "notification_channels.json").exists()
    assert features.FEATURES_FILE.exists()


def test_clean_install_enables_no_channel_plugin_and_keeps_old_flags_out(tmp_path):
    user, bundled = _copy_bundled(tmp_path)
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    assert asyncio.run(h.load_all()) == []
    for plugin_id in ("spooler.notify.ntfy", "spooler.notify.telegram",
                      "spooler.notify.discord", "spooler.notify.webhook"):
        assert h.catalog_entry(plugin_id)["enabled"] is False
    assert not (persistence.DATA_DIR / "plugin-data").exists()


def test_migration_respects_explicit_false_and_configured_requirement(tmp_path):
    user, bundled = _copy_bundled(tmp_path)
    _write_json(config.INTEGRATIONS_FILE, {
        "ntfy.topic": "t", "telegram.token": "123:only-token", "discord.webhook": "",
    })
    _write_json(features.FEATURES_FILE, {"notify_ntfy": False})
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    assert asyncio.run(h.load_all()) == []
    assert h.catalog_entry("spooler.notify.ntfy")["enabled"] is False
    assert h.catalog_entry("spooler.notify.telegram")["enabled"] is False
    assert h.catalog_entry("spooler.notify.discord")["enabled"] is False


def test_migration_is_idempotent_and_does_not_overwrite_later_edits(tmp_path):
    user, bundled = _copy_bundled(tmp_path)
    _write_json(config.INTEGRATIONS_FILE, {"ntfy.topic": "legacy-topic"})
    _write_json(features.FEATURES_FILE, {"telegram_commands": True})
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    assert asyncio.run(h.load_all()) == ["spooler.notify.ntfy"]
    channel_settings.update_shared_channel("ntfy", {}, ["topic"], host_obj=h)
    # Turn the migrated commands setting off explicitly; a restart must keep it off.
    tg_settings = data_mod.PluginData(
        "spooler.notify.telegram",
        h.channel_manifest("spooler.notify.telegram").settings)
    tg_settings.set_public("commands_enabled", False)
    h2 = host_mod.PluginHost(user, bundled_directory=bundled,
                             long_timeout=1.0, short_timeout=1.0)
    assert "spooler.notify.ntfy" in asyncio.run(h2.load_all())
    ntfy_dest = next(d for d in destinations.shared_destinations(host_obj=h2)
                     if d.transport == "ntfy")
    assert destinations.resolve(ntfy_dest, h2)[0].get("topic") is None
    assert json.loads((persistence.DATA_DIR / "plugin-data" /
                       "spooler.notify.telegram" / "settings.json").read_text())[
        "commands_enabled"] is False


def test_restoring_an_old_backup_repopulates_channel_storage_on_restart(tmp_path):
    import shutil
    user, bundled = _copy_bundled(tmp_path)
    _write_json(config.INTEGRATIONS_FILE, {"ntfy.topic": "backup-topic"})
    _write_json(features.FEATURES_FILE, {"notify_ntfy": True})
    _write_json(persistence.DATA_DIR / "notification_channels.json", {
        "alice": {"webhook": {"enabled": True,
                              "values": {"webhook.url": "https://example.org/u"}}},
    })
    old_backup = persistence.DATA_DIR / "old.zip"
    manifest = backup.create_backup_zip(old_backup, include_secrets=True)
    names = {f["name"] for f in manifest["files"]}
    assert {"integrations.json", "features.json", "notification_channels.json"} <= names
    assert not any(n.startswith("plugin-data/") for n in names)

    # Simulate restoring that old backup on a clean data folder.
    keep = {old_backup.name, "bundled-plugins", "user-plugins"}
    for child in list(persistence.DATA_DIR.iterdir()):
        if child.name in keep:
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    backup.restore_from_zip(old_backup)
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    started = asyncio.run(h.load_all())
    assert "spooler.notify.ntfy" in started and "spooler.notify.webhook" in started
    ntfy_data = data_mod.ChannelData(
        "spooler.notify.ntfy", h.channel_manifest("spooler.notify.ntfy").channel)
    assert ntfy_data.shared_effective()["topic"] == "backup-topic"
    webhook_data = data_mod.ChannelData(
        "spooler.notify.webhook", h.channel_manifest("spooler.notify.webhook").channel)
    assert webhook_data.user_effective("alice")["url"] == "https://example.org/u"


def test_new_backup_carries_channel_data_and_legacy_files(tmp_path):
    user, bundled = _copy_bundled(tmp_path)
    _write_json(config.INTEGRATIONS_FILE, {"ntfy.topic": "t", "ntfy.token": "tk_secret_token"})
    _write_json(persistence.DATA_DIR / "notification_channels.json", {})
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    asyncio.run(h.load_all())
    zip_path = persistence.DATA_DIR / "new.zip"
    manifest = backup.create_backup_zip(zip_path, include_secrets=True)
    names = {f["name"] for f in manifest["files"]}
    assert {"integrations.json", "notification_channels.json",
            "plugin-data/spooler.notify.ntfy/channels.json",
            "channel-migration.json", "instance.key"} <= names


def test_migration_logs_corrupt_and_unreadable_legacy_files(tmp_path, caplog):
    user, bundled = _copy_bundled(tmp_path)
    config.INTEGRATIONS_FILE.write_text("{not json", encoding="utf-8")
    features.FEATURES_FILE.mkdir()
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    diagnostics.clear_records()
    with caplog.at_level("WARNING"):
        assert asyncio.run(h.load_all()) == []
    records = {r["code"]: r["message"] for r in diagnostics.recent_records()}
    assert "integrations.json" in records.get("migration_invalid_json", "")
    assert "features.json" in records.get("migration_read_failed", "")
    assert "legacy migration" in caplog.text


def test_migration_refuses_invalid_legacy_values_and_logs_them(tmp_path, caplog):
    user, bundled = _copy_bundled(tmp_path)
    _write_json(config.INTEGRATIONS_FILE, {
        "ntfy.topic": "good-topic",
        "ntfy.url": "ftp://bad.example",
        "ntfy.token": "short",
    })
    _write_json(persistence.DATA_DIR / "notification_channels.json", {
        "alice": {"ntfy": {"enabled": True, "values": {
            "ntfy.topic": "alice-topic", "ntfy.url": "not-a-url",
        }}},
    })
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    diagnostics.clear_records()
    with caplog.at_level("WARNING"):
        started = asyncio.run(h.load_all())
    assert "spooler.notify.ntfy" in started
    ntfy_data = data_mod.ChannelData(
        "spooler.notify.ntfy", h.channel_manifest("spooler.notify.ntfy").channel)
    assert ntfy_data.shared_effective()["topic"] == "good-topic"
    assert ntfy_data.shared_effective()["token"] is None
    raw = ntfy_data.path.read_text()
    assert "ftp://bad.example" not in raw and "short" not in raw
    assert ntfy_data.user_effective("alice")["topic"] == "alice-topic"
    assert ntfy_data.user_record("alice")["values"] == {"topic": "alice-topic"}
    records = [r for r in diagnostics.recent_records()
               if r["code"] == "migration_invalid_value"]
    assert len(records) == 3
    assert "ntfy.url" in caplog.text and "ntfy.token" in caplog.text


def test_migration_respects_existing_catalog_overrides_while_preserving_settings(tmp_path):
    user, bundled = _copy_bundled(tmp_path)
    _write_json(config.INTEGRATIONS_FILE, {
        "ntfy.topic": "legacy-topic", "ntfy.token": "legacy-secret-token",
        "webhook.url": "https://example.org/hook",
    })
    catalog_mod.set_override("spooler.notify.ntfy", False)
    catalog_mod.set_override("spooler.notify.webhook", True)
    h = host_mod.PluginHost(user, bundled_directory=bundled,
                            long_timeout=1.0, short_timeout=1.0)
    started = asyncio.run(h.load_all())
    assert "spooler.notify.ntfy" not in started
    assert h.catalog_entry("spooler.notify.ntfy")["enabled"] is False
    assert "spooler.notify.webhook" in started
    assert set(started) == {"spooler.notify.webhook"}
    assert catalog_mod.load_overrides()["spooler.notify.ntfy"] is False
    assert catalog_mod.load_overrides()["spooler.notify.webhook"] is True
    ntfy_data = data_mod.ChannelData(
        "spooler.notify.ntfy", h.channel_manifest("spooler.notify.ntfy").channel)
    assert ntfy_data.shared_effective()["topic"] == "legacy-topic"
    assert ntfy_data.shared_effective()["token"] == "legacy-secret-token"
    webhook_data = data_mod.ChannelData(
        "spooler.notify.webhook", h.channel_manifest("spooler.notify.webhook").channel)
    assert webhook_data.shared_effective()["url"] == "https://example.org/hook"


def test_legacy_notification_channels_file_is_tightened_to_owner_only():
    from plugins import channel_migration
    legacy = persistence.DATA_DIR / "notification_channels.json"
    legacy.write_text(json.dumps({"alice": {"ntfy": {"enabled": True, "values": {"ntfy.topic": "t"}}}}))
    legacy.chmod(0o644)
    channel_migration._legacy_users()
    assert legacy.stat().st_mode & 0o777 == 0o600
