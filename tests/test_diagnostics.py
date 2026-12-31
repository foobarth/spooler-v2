import sys
from pathlib import Path

import diagnostics
import features
import state
from printers import make_printer

CC2_PLUGIN_ID = "spooler.printer.elegoo.cc2"


def _printer(cc2_plugin):
    p = make_printer("cc2", "pid", "192.0.2.10", "My Secret Printer",
                     mainboard_id="F013B3B8WZZ9K11", access_code="hunter2code")
    p.attrs = {"Model": "Centauri Carbon 2", "FirmwareVersion": "1.2.3",
               "Hostname": "elegoo-abcd", "MainboardID": "F013B3B8WZZ9K11"}
    p.status = {"note": "talks to 192.0.2.10 as hunter2code", "mac": "aa:bb:cc:dd:ee:ff"}
    return p


def test_redact_patterns():
    out = diagnostics.redact("ip 10.0.0.5 mac aa:bb:cc:dd:ee:ff tok abcdefghijklmnopqrstuvwxyz0123 "
                             'password="s3cret" cookie: abc', [])
    assert "10.0.0.5" not in out and "aa:bb" not in out and "abcdefghijklmnopqrstuvwxyz0123" not in out
    assert "s3cret" not in out and "cookie: <redacted>" in out


def test_record_redacts_before_truncating():
    diagnostics.clear_plugin_secrets()
    diagnostics.clear_records()
    secret = "diagnostics-boundary-secret"
    diagnostics.register_plugin_secret(secret)
    try:
        message = "a" * (diagnostics.RECORD_MESSAGE_LIMIT - 5) + secret
        diagnostics.record("http", "500", message)
        stored = diagnostics.recent_records()[-1]["message"]
        assert secret not in stored and "diagnostics-b" not in stored
    finally:
        diagnostics.clear_plugin_secrets()
        diagnostics.clear_records()


def test_plugin_secret_is_redacted_in_raw_status_near_truncation(monkeypatch, cc2_plugin):
    diagnostics.clear_plugin_secrets()
    secret = "plugin-status-secret"
    diagnostics.register_plugin_secret(secret)
    try:
        p = _printer(cc2_plugin)
        p.status = {"note": "x" * 2985 + secret}
        monkeypatch.setattr(state, "printers", {"pid": p})
        report = diagnostics.build_report()
        assert secret not in report and "plugin-st" not in report
    finally:
        diagnostics.clear_plugin_secrets()


def test_report_has_no_known_secrets(monkeypatch, cc2_plugin):
    monkeypatch.setattr(state, "printers", {"pid": _printer(cc2_plugin)})
    diagnostics._buffer.clear()
    diagnostics._buffer.append("12:00:00 [Printer My Secret Printer] connected to 192.0.2.10 code hunter2code SN F013B3B8WZZ9K11")
    report = diagnostics.build_report()
    for secret in ("192.0.2.10", "hunter2code", "My Secret Printer", "F013B3B8WZZ9K11",
                   "elegoo-abcd", "aa:bb:cc:dd:ee:ff"):
        assert secret not in report
    assert "Centauri Carbon 2" in report and "1.2.3" in report and "Spooler version" in report


def test_log_capture_keeps_lines_and_passes_through(capsys):
    diagnostics._buffer.clear()
    real = sys.stdout
    try:
        sys.stdout = diagnostics._Tee(real)
        print("hello")
        print("part", end="")
        print("ial")
    finally:
        sys.stdout = real
    lines = diagnostics.recent_log_lines()
    assert lines[0].endswith("hello") and lines[1].endswith("partial")


def test_feature_registered_and_endpoint_gated(monkeypatch):
    import json

    from httpd import ui_admin as http_ui_admin
    assert features.FEATURES["report_problem"].default is True
    monkeypatch.setattr(features, "is_enabled", lambda key: False)
    response = http_ui_admin._feature_gate("report_problem")
    assert response.status_code == 403
    assert json.loads(response.body) == {
        "error": "feature_disabled", "feature": "report_problem"}


def test_report_names_a_network_data_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(diagnostics.persistence, "DATA_DIR", tmp_path)
    monkeypatch.setattr(diagnostics.store, "filesystem_type", lambda path, *a: "nfs4")
    assert "Data store filesystem: nfs4 (NETWORK" in diagnostics.build_report()

    monkeypatch.setattr(diagnostics.store, "filesystem_type", lambda path, *a: "ext4")
    assert "Data store filesystem: ext4" in diagnostics.build_report()


def test_report_says_when_filesystem_detection_is_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr(diagnostics.persistence, "DATA_DIR", tmp_path)
    monkeypatch.setattr(diagnostics.store, "filesystem_type", lambda path, *a: None)

    report = diagnostics.build_report()

    assert ("Data store filesystem: unknown "
            "(filesystem detection is not available on this platform)") in report


def test_the_log_tee_is_omitted_on_request(monkeypatch):
    monkeypatch.setattr(state, "printers", {})
    diagnostics._buffer.clear()
    diagnostics._buffer.append("12:00:00 printing secret-part.gcode now")

    without = diagnostics.build_report(include_logs=False)

    assert "secret-part.gcode" not in without
    assert "log lines omitted" in without
    assert "secret-part.gcode" in diagnostics.build_report()      # default keeps the tee


def test_the_report_lists_plugin_status(monkeypatch):
    monkeypatch.setattr(state, "printers", {})
    status = {
        "plugins": [
            {"id": "print-log", "directory": "print-log", "name": "Print log",
             "version": "1.0.0", "api_version": 1, "state": "started", "error": None,
             "suspended_reason": None},
            {"id": "broken", "directory": "broken", "name": "Broken", "version": "0.1",
             "api_version": 1, "state": "disabled", "error": "RuntimeError: nope",
             "suspended_reason": None},
        ],
        "refused": [{"id": None, "directory": "half", "state": "refused",
                     "error": "half/plugin.toml has no 'name'"}],
    }

    report = diagnostics.build_report(plugins=status)

    assert "== Plugins ==" in report
    assert '"state": "disabled"' in report and "RuntimeError: nope" in report
    assert "half/plugin.toml" in report


def test_plugin_status_is_redacted(monkeypatch):
    monkeypatch.setattr(state, "printers", {})
    status = {"plugins": [{"id": "x", "state": "failed",
                           "error": "connect to 10.0.0.5 failed"}],
              "refused": []}

    report = diagnostics.build_report(plugins=status)

    assert "10.0.0.5" not in report and "<ip>" in report


def test_a_home_or_data_path_is_redacted(monkeypatch, tmp_path):
    monkeypatch.setattr(diagnostics.persistence, "DATA_DIR", tmp_path)

    out = diagnostics.redact(f"{Path.home()}/notes.gcode {tmp_path}/secret.db", [])

    assert str(Path.home()) not in out and str(tmp_path) not in out
    assert "<home>" in out and "<data>" in out


def test_config_secrets_are_registered_for_redaction():
    import config
    for key, secret in (("spoolman.auth_pass", "config-spoolman-secret"),
                        ("mqtt.password", "config-mqtt-secret"),
                        ("spaghetti.token", "config-spaghetti-secret")):
        config.set(key, secret)
        assert secret not in diagnostics.redact(f"failed with {secret}")


def test_plugin_error_surfaces_redact_registered_secrets(tmp_path):
    import asyncio
    from plugins import host as host_mod
    root = tmp_path / "plugins"
    bad = root / "bad"
    bad.mkdir(parents=True)
    (bad / "plugin.toml").write_text(
        'id = "bad"\nname = "Bad"\nversion = "1.0.0"\napi_version = 1\nentry = "plugin.py"\n')
    (bad / "plugin.py").write_text('raise RuntimeError("plugin-secret-value")\n')
    diagnostics.register_plugin_secret("plugin-secret-value")
    h = host_mod.PluginHost(root, bundled_directory=root / "bundled",
                            long_timeout=1, short_timeout=1)
    asyncio.run(h.load_all())
    import json
    assert "plugin-secret-value" not in json.dumps(h.refused_plugins())
    view = h.settings_view("bad")
    assert "plugin-secret-value" not in json.dumps(view)
    assert "plugin-secret-value" not in json.dumps(h.status())
    entry = h.catalog_entry("bad")
    assert entry is not None
    assert "plugin-secret-value" not in json.dumps(entry)
