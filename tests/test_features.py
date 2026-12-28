"""features.py — registry and dependency enforcement."""

import json

import pytest

import features
from config import set as config_set
from features import FeatureError, is_enabled, on_change, set_enabled


# Features that must be switched on deliberately (they open Spooler to other programs).
DEFAULT_OFF = {"external_api", "slicer_upload", "spaghetti_detection", "dataset_collection", "update_check", "job_queue", "advanced_control",
               "print_requests", "telegram_commands", "canvas_autolink"}


def test_all_registered_features_default_on_except_the_opt_in_ones():
    for key in features.FEATURES:
        assert is_enabled(key) is (key not in DEFAULT_OFF), key


def test_is_enabled_rejects_unknown_key():
    with pytest.raises(FeatureError):
        is_enabled("not_a_real_feature")


def test_set_enabled_persists_across_reads():
    set_enabled("camera", False)
    assert is_enabled("camera") is False
    # Re-reading from scratch (not just a cached value) -- confirms it's
    # actually written to features.json, not just held in memory.
    assert json.loads(features.FEATURES_FILE.read_text())["camera"] is False


def test_set_enabled_missing_key_falls_back_to_default():
    features.FEATURES_FILE.write_text(json.dumps({"camera": False}))
    assert is_enabled("camera") is False
    assert is_enabled("spoolman") is True  # never mentioned in the file -> default


def test_cannot_enable_dependent_while_requirement_is_off():
    set_enabled("notifications", False)
    with pytest.raises(FeatureError, match="requires"):
        set_enabled("notify_webpush", True)


def test_disabling_requirement_cascades_to_dependents():
    assert is_enabled("notify_webpush") is True
    cascaded = set_enabled("notifications", False)
    assert "notify_webpush" in cascaded
    assert is_enabled("notify_webpush") is False


def test_re_enabling_requirement_does_not_auto_reenable_dependents():
    set_enabled("notifications", False)  # cascades notify_webpush off
    set_enabled("notifications", True)
    # Cascading off is not remembered as "temporarily off" -- once a
    # dependent is turned off, it stays off until explicitly re-enabled.
    assert is_enabled("notify_webpush") is False
    set_enabled("notify_webpush", True)  # now allowed again
    assert is_enabled("notify_webpush") is True


def test_force_disable_env_var_overrides_stored_value(monkeypatch):
    monkeypatch.setattr(features, "_FORCE_DISABLED", {"camera"})
    assert is_enabled("camera") is False
    assert any(f["key"] == "camera" and f["locked"] for f in features.describe_all())


def test_force_disabled_feature_cannot_be_enabled(monkeypatch):
    monkeypatch.setattr(features, "_FORCE_DISABLED", {"camera"})
    with pytest.raises(FeatureError, match="locked"):
        set_enabled("camera", True)


def test_on_change_fires_with_new_state():
    seen = []
    on_change("camera", lambda enabled: seen.append(enabled))
    set_enabled("camera", False)
    assert seen == [False]
    set_enabled("camera", True)
    assert seen == [False, True]


def test_on_change_fires_for_cascaded_dependents_too():
    seen = []
    on_change("notify_webpush", lambda enabled: seen.append(enabled))
    set_enabled("notifications", False)  # cascades notify_webpush off
    assert seen == [False]


def test_describe_all_shape():
    entries = features.describe_all()
    keys = {e["key"] for e in entries}
    assert keys == set(features.FEATURES)
    for e in entries:
        assert set(e) == {"key", "name", "description", "enabled", "locked", "lock_reason", "missing", "risky", "requires"}


def test_native_router_feature_gates_reference_real_features():
    """Walks every literal _feature_gate("...") call in the typed UI routers
    and confirms it points at a registered feature -- catches a typo'd key
    that would otherwise always-403 or raise on an unknown feature."""
    import ast
    import inspect

    from httpd import ui_admin as http_ui_admin
    from httpd import ui_forensics as http_ui_forensics
    from httpd import ui_printers as http_ui_printers
    from httpd import ui_queue as http_ui_queue
    from httpd import ui_reports as http_ui_reports
    from notify import notifiers

    keys = set()
    for module in (http_ui_printers, http_ui_queue, http_ui_reports,
                   http_ui_admin, http_ui_forensics):
        tree = ast.parse(inspect.getsource(module))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "_feature_gate"
                    and node.args and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                keys.add(node.args[0].value)
    assert keys, "expected at least one literal feature gate in the UI routers"
    for key in keys:
        assert key in features.FEATURES, f"a UI route is gated on unknown feature {key!r}"
    for channel, (feature, *_rest) in notifiers.CHANNELS.items():
        assert feature in features.FEATURES, f"{channel} is gated on unknown feature {feature!r}"


# ── mqtt_integration flag (renamed from mqtt_bridge, 2026-11-27) ─────────────

def test_mqtt_integration_enabled_by_default_but_missing_without_broker_url():
    byk = {f["key"]: f for f in features.describe_all()}
    assert byk["mqtt_integration"]["enabled"] is True
    assert byk["mqtt_integration"]["missing"] is True  # no mqtt.url configured yet


def test_mqtt_integration_missing_clears_once_mqtt_url_is_set():
    config_set("mqtt.url", "mqtt://192.168.1.60:1883")
    byk = {f["key"]: f for f in features.describe_all()}
    assert byk["mqtt_integration"]["missing"] is False
