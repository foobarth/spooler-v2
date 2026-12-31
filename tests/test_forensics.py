"""Forensics evidence capture: the recent ring, redaction, sessions and bundles."""

import io
import json
import re
import time
import zipfile
from datetime import UTC, datetime

import pytest

import diagnostics
import forensics
import state

FIXED_NOW = datetime(2026, 12, 18, 20, 30, 0, tzinfo=UTC).timestamp()


def _bundle(bundle_bytes):
    with zipfile.ZipFile(io.BytesIO(bundle_bytes)) as z:
        return {name: z.read(name) for name in z.namelist()}


def test_the_always_on_ring_is_bounded_and_keeps_the_newest_records():
    forensics.reset()
    for i in range(forensics.RECENT_LIMIT + 5):
        forensics.record("test", "event", f"e{i}", {"i": i}, printer_id="p1")

    kept = forensics.recent()

    assert len(kept) == forensics.RECENT_LIMIT
    assert kept[0]["payload"]["i"] == 5
    assert kept[-1]["payload"]["i"] == forensics.RECENT_LIMIT + 4
    assert kept[-1]["v"] == forensics.SCHEMA_VERSION
    assert kept[-1]["seq"] > kept[0]["seq"]


def test_known_secrets_and_sensitive_keys_are_redacted_before_storage(monkeypatch, cc2_plugin):
    from printers import make_printer

    p = make_printer("cc2", "p1", "192.0.2.10", "Secret Printer",
                     mainboard_id="F013B3B8WZZ9K11", access_code="hunter2code")
    monkeypatch.setattr(state, "printers", {"p1": p})
    forensics.reset()

    rec = forensics.record("printer.cc2", "decision", "start", {
        "ip": "192.0.2.10", "access_code": "hunter2code", "slot_map": [{"t": 0, "tray_id": 1}],
        "nested": ["token=abcdefghijklmnopqrstuvwxyz0123"],
    }, printer_id="p1")

    text = json.dumps(rec)
    for secret in ("192.0.2.10", "hunter2code", "abcdefghijklmnopqrstuvwxyz0123"):
        assert secret not in text
    assert rec["payload"]["slot_map"] == [{"t": 0, "tray_id": 1}]
    assert rec["payload"]["ip"] == "<redacted>"


def test_wire_frames_need_an_active_raw_session_and_stay_out_of_the_recent_ring():
    forensics.reset()
    forensics.record_wire("p1", "cc2_mqtt", "tx", '{"method": 1020}',
                          decoded={"method": 1020}, method=1020)
    assert forensics.recent() == []

    forensics.start_session(printer_id="p1", raw=False)
    forensics.record_wire("p1", "cc2_mqtt", "tx", '{"method": 1020}',
                          decoded={"method": 1020}, method=1020)
    # A session without raw capture gets no wire records.
    assert all(r["kind"] != "tx" for r in forensics.recent())

    forensics.reset()
    s = forensics.start_session(printer_id="p1", raw=True)
    forensics.record_wire("p1", "cc2_mqtt", "tx", '{"method": 1020, "params": {"config": {"slot_map": []}}}',
                          decoded={"method": 1020, "params": {"config": {"slot_map": []}}}, method=1020)
    forensics.record_wire("p2", "cc2_mqtt", "rx", '{"method": 2005}', decoded={"method": 2005})
    stopped = forensics.stop_session(s["id"])
    assert stopped["record_count"] >= 1
    bundle = _bundle(forensics.export_bundle(s["id"], include_raw=False))
    timeline = [json.loads(line) for line in bundle["timeline.ndjson"].decode().splitlines()]
    wire = [r for r in timeline if r["kind"] == "tx" and r["payload"]["transport"] == "cc2_mqtt"]
    assert wire and "raw" not in wire[0]
    assert wire[0]["payload"]["decoded"]["method"] == 1020
    assert not any(r.get("printer_id") == "p2" for r in timeline)


def test_session_pre_roll_printer_filter_stop_persist_and_bundle():
    forensics.reset()
    forensics.record("printer.cc2", "decision", "before", {"n": 1}, printer_id="p1")
    forensics.record("printer.cc2", "decision", "other", {"n": 2}, printer_id="p2")
    s = forensics.start_session(note="slot probe", printer_id="p1", raw=False, pre_roll=True)
    forensics.record("printer.cc2", "state", "active_tray_changed", {"active_tray": 1}, printer_id="p1")
    forensics.record("printer.cc2", "state", "hidden", {"x": 1}, printer_id="p2")
    stopped = forensics.stop_session(s["id"])

    assert stopped["status"] == "stopped" and stopped["ended_at"]
    assert forensics.active_sessions() == []
    listed = forensics.list_sessions()
    assert [x["id"] for x in listed] == [s["id"]]

    bundle = _bundle(forensics.export_bundle(s["id"]))
    manifest = json.loads(bundle["manifest.json"])
    assert manifest["session"]["note"] == "slot probe"
    assert manifest["spooler_version"]
    assert b"slot probe" in bundle["notes.md"]
    timeline = [json.loads(line) for line in bundle["timeline.ndjson"].decode().splitlines()]
    names = [r["name"] for r in timeline]
    assert "before" in names and "active_tray_changed" in names
    assert "other" not in names and "hidden" not in names
    assert "raw.ndjson" not in bundle

    # A session is still readable after it left memory (stored on stop).
    again = _bundle(forensics.export_bundle(s["id"]))
    assert again["timeline.ndjson"] == bundle["timeline.ndjson"]
    assert forensics.delete_session(s["id"]) is True
    assert forensics.list_sessions() == []


def test_exporting_the_recent_timeline_without_a_session():
    forensics.reset()
    forensics.record("printer.cc2", "state", "active_tray_changed", {"active_tray": 2}, printer_id="p1")
    bundle = _bundle(forensics.export_bundle(None))
    manifest = json.loads(bundle["manifest.json"])
    assert manifest["session"]["id"] == "recent"
    timeline = [json.loads(line) for line in bundle["timeline.ndjson"].decode().splitlines()]
    assert timeline[-1]["payload"]["active_tray"] == 2


def test_bundle_download_names_carry_mode_timestamp_and_capture_name():
    forensics.reset()
    session = forensics.start_session(note="Slot map probe #1!", printer_id="p1")
    forensics.stop_session(session["id"])
    sid = session["id"]

    share_name, share_data = forensics.export_bundle_with_name(
        sid, include_raw=False, now=FIXED_NOW)
    assert share_name == f"spooler-forensics-share-20261218-203000-slot-map-probe-1-{sid}.zip"
    assert _bundle(share_data)["manifest.json"]

    full_name, full_data = forensics.export_bundle_with_name(
        sid, include_raw=True, now=FIXED_NOW)
    assert full_name == f"spooler-forensics-full-20261218-203000-slot-map-probe-1-{sid}.zip"
    assert _bundle(full_data)["manifest.json"]

    recent_name, _ = forensics.export_bundle_with_name(None, now=FIXED_NOW)
    assert recent_name == "spooler-forensics-timeline-20261218-203000.zip"


def test_bundle_download_name_omits_a_blank_note_and_keeps_the_id():
    forensics.reset()
    session = forensics.start_session(note="   ", printer_id="p1")
    forensics.stop_session(session["id"])
    name, _ = forensics.export_bundle_with_name(session["id"], now=FIXED_NOW)
    assert name == f"spooler-forensics-share-20261218-203000-{session['id']}.zip"


def test_bundle_download_name_sanitizes_and_truncates_the_note():
    forensics.reset()
    note = '../Evil\r\nX-Test: "quoted" — Höhe ' + "very-long-note-" * 8
    session = forensics.start_session(note=note, printer_id="p1")
    forensics.stop_session(session["id"])
    name, _ = forensics.export_bundle_with_name(session["id"], now=FIXED_NOW)
    assert re.fullmatch(
        rf"spooler-forensics-share-20261218-203000-[a-z0-9-]{{1,48}}-{session['id']}\.zip",
        name)
    assert "../" not in name and "Evil" not in name and "Höhe" not in name


async def test_forensics_receives_bus_lifecycle_events():
    from notify import channels

    forensics.reset()
    channels.wire()                 # startup wiring, not the handler directly
    state.publish("print_started", printer_id="p1",
                  data={"filename": "benchy.gcode", "print_id": "h1"})
    deadline = time.time() + 2
    while time.time() < deadline and not any(r["name"] == "print_started" for r in forensics.recent()):
        await __import__("asyncio").sleep(0.01)

    rec = next(r for r in forensics.recent() if r["name"] == "print_started")
    assert rec["printer_id"] == "p1" and rec["print_id"] == "h1"
    assert rec["payload"]["data"]["filename"] == "benchy.gcode"


def test_unknown_session_raises_forensics_error():
    forensics.reset()
    with pytest.raises(forensics.ForensicsError):
        forensics.stop_session("nope")
    with pytest.raises(forensics.ForensicsError):
        forensics.export_bundle("nope")


def _asgi(monkeypatch, method, path, body=None, *, allowed=True, visible=None):
    import asyncio

    import httpx
    from httpd import ui_forensics as http_ui_forensics
    from httpd import transport

    async def fake_require(request, perm):
        if allowed and perm == "maintenance":
            return None
        return http_ui_forensics._json({"error": "forbidden", "need": perm}, 403)

    monkeypatch.setattr(http_ui_forensics, "_require", fake_require)
    monkeypatch.setattr(http_ui_forensics, "_visible_printer_ids_sync",
                        lambda view: set(visible or set()))
    raw = json.dumps(body).encode() if body is not None else b""
    headers = {"Content-Length": str(len(raw))}

    async def go():
        app = transport.create_app()
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("10.0.0.9", 1234)),
                base_url="http://test") as c:
            return await c.request(method, path, headers=headers, content=raw)

    return asyncio.run(go())


def _call(monkeypatch, method, path, body=None, *, allowed=True, visible=None):
    r = _asgi(monkeypatch, method, path, body, allowed=allowed, visible=visible)
    return r.status_code, r.content


def test_forensics_http_requires_maintenance_and_a_visible_printer(monkeypatch):
    forensics.reset()
    status, body = _call(monkeypatch, "GET", "/api/forensics", allowed=False)
    assert status == 403 and json.loads(body)["need"] == "maintenance"
    status, _ = _call(monkeypatch, "POST", "/api/forensics/start",
                      {"printer_id": "hidden", "note": "x"}, visible={"p1"})
    assert status == 404


def test_forensics_http_session_cycle_and_bundle(monkeypatch):
    forensics.reset()
    forensics.record("printer.cc2", "decision", "before", {"slot_map": []}, printer_id="p1")
    status, body = _call(monkeypatch, "POST", "/api/forensics/start",
                         {"printer_id": "p1", "note": "probe", "raw": True}, visible={"p1"})
    assert status == 200
    sid = json.loads(body)["session"]["id"]
    forensics.record_wire("p1", "cc2_mqtt", "tx", '{"method": 1020}',
                          decoded={"method": 1020}, method=1020)
    status, body = _call(monkeypatch, "GET", "/api/forensics", visible={"p1"})
    data = json.loads(body)
    assert status == 200 and data["active"][0]["id"] == sid and data["recent_count"] >= 1

    status, body = _call(monkeypatch, "POST", "/api/forensics/stop", {"id": sid}, visible={"p1"})
    assert status == 200 and json.loads(body)["session"]["record_count"] >= 2

    status, body = _call(monkeypatch, "GET", f"/api/forensics/export?id={sid}", visible={"p1"})
    assert status == 200
    bundle = _bundle(body)
    assert json.loads(bundle["manifest.json"])["include_raw"] is False
    timeline = [json.loads(line) for line in bundle["timeline.ndjson"].decode().splitlines()]
    assert not any("raw" in r for r in timeline)

    status, body = _call(monkeypatch, "GET", f"/api/forensics/export?id={sid}&raw=1", visible={"p1"})
    bundle = _bundle(body)
    assert status == 200 and "raw.ndjson" in bundle
    assert b"1020" in bundle["raw.ndjson"]

    status, body = _call(monkeypatch, "GET", "/api/forensics/recent?limit=5", visible={"p1"})
    assert status == 200 and len(json.loads(body)["records"]) <= 5
    status, body = _call(monkeypatch, "DELETE", f"/api/forensics/sessions/{sid}", visible={"p1"})
    assert status == 200 and forensics.list_sessions() == []


async def test_cc2_start_records_the_config_and_wire_frames(monkeypatch, cc2_plugin):
    from printers import make_printer

    forensics.reset()
    p = make_printer("cc2", "p1", "192.0.2.10", "Printer", access_code="hunter2code")
    p.driver._cc2_state = {"canvas_info": {
        "active_tray_id": 0,
        "canvas_list": [{"canvas_id": 0, "connected": 1, "tray_list": [
            {"tray_id": 0, "filament_type": "PLA", "filament_color": "#F6F6F6", "status": 1},
            {"tray_id": 1, "filament_type": "PLA", "filament_color": "#000000", "status": 1}]}],
    }}
    monkeypatch.setattr("gcode.cached_meta", lambda name: {"filament_colour": "#F6F6F6;#000000",
                                                          "filament_type": "PLA;PLA"})
    sent = []

    async def fake_send(cmd, data=None):
        sent.append((cmd, data))
        return True

    monkeypatch.setattr(p, "send_cmd", fake_send)
    ok = await p.driver._start_print_file("two_colour.gcode", {
        "slot_map": [{"t": 0, "canvas_id": 0, "tray_id": 1}, {"t": 1, "canvas_id": 0, "tray_id": 0}],
        "leveling": True,
    })
    assert ok and sent and sent[0][0] == 1020
    rec = next(r for r in forensics.recent() if r["name"] == "print_start_config")
    assert rec["payload"]["requested_slot_map"][0]["tray_id"] == 1
    assert rec["payload"]["cleaned_slot_map"] == rec["payload"]["requested_slot_map"]
    assert rec["payload"]["sent_config"]["slot_map"][1]["tray_id"] == 0
    assert rec["payload"]["canvas_slots"][0]["filament_color"] == "#F6F6F6"
    assert rec["payload"]["file_meta"]["filament_colour"] == "#F6F6F6;#000000"
    result = next(r for r in forensics.recent() if r["name"] == "print_start_result")
    assert result["payload"]["sent"] is True and "filename" in result["payload"]


async def test_cc2_send_and_receive_hooks_feed_a_raw_session(monkeypatch, cc2_plugin):
    from printers import make_printer

    forensics.reset()
    session = forensics.start_session(printer_id="p1", raw=True)
    p = make_printer("cc2", "p1", "192.0.2.10", "Printer", access_code="hunter2code")
    published = []

    class Client:
        async def publish(self, topic, text):
            published.append((topic, text))

    p.driver._mqtt_client = Client()
    p.driver._mqtt_serial = "SN123"
    p.driver._mqtt_client_id = "cid"
    p.driver._mqtt_registered = True

    assert await p.send_cmd(1020, {"filename": "x.gcode", "config": {"slot_map": [
        {"t": 0, "canvas_id": 0, "tray_id": 1}]}}) is True
    assert published and "slot_map" in published[0][1]

    class Msg:
        topic = "elegoo/SN123/cid/api_response"
        payload = json.dumps({"method": 1020, "id": 7, "result": {"error_code": 0}}).encode()

    await p.driver._handle_mqtt_message(Msg())
    bundle = _bundle(forensics.export_bundle(session["id"], include_raw=True))
    timeline = [json.loads(line) for line in bundle["timeline.ndjson"].decode().splitlines()]
    wires = [r for r in timeline if r["kind"] in ("tx", "rx")]
    assert [w["kind"] for w in wires] == ["tx", "rx"]
    assert wires[0]["payload"]["method"] == 1020
    assert wires[0]["payload"]["decoded"]["params"]["config"]["slot_map"][0]["tray_id"] == 1
    assert '"slot_map"' in bundle["raw.ndjson"].decode()
    # Raw capture now includes outgoing frames, not only incoming ones.
    raw_file = forensics.FORENSICS_DIR / f"{session['id']}.ndjson"
    assert not raw_file.exists()   # active sessions are not written until stopped
    stopped = forensics.stop_session(session["id"])
    assert stopped["record_count"] >= 2


async def test_active_tray_change_is_recorded_with_context(cc1_plugin):
    from printers import make_printer

    forensics.reset()
    p = make_printer("cc1", "p1", "192.0.2.10", "Printer")
    p._observe_canvas_info({"active_tray_id": 1})
    rec = next(r for r in forensics.recent() if r["name"] == "active_tray_changed")
    assert rec["payload"] == {"previous": -2, "active_tray": 1, "spool_id": None, "from_idle": True}
    assert rec["printer_id"] == "p1"


async def test_printer_actions_record_start_intent_and_result():
    import printer_actions

    forensics.reset()

    class Dummy:
        id = "p1"
        printer_type = "cc2"

        def set_pending_print(self, **kwargs):
            pass

        def clear_pending_print(self):
            pass

        async def start_print_file(self, filename, print_opts=None):
            return False

    err = await printer_actions.start_print(Dummy(), "job.gcode",
                                            {"slot_map": [{"t": 0, "tray_id": 1}]},
                                            permissions=frozenset({"print.start"}))
    assert err == "Could not start print"
    names = [r["name"] for r in forensics.recent()]
    assert names == ["start_print", "start_print_result"]
    intent = forensics.recent()[-2]
    assert intent["payload"]["print_opts"]["slot_map"][0]["tray_id"] == 1
    assert forensics.recent()[-1]["payload"]["ok"] is False


def test_session_ids_cannot_escape_the_forensics_folder(tmp_path):
    forensics.reset()
    (tmp_path / "leak.meta.json").write_text('{"id":"leak","printer_id":null}')
    (tmp_path / "leak.ndjson").write_text('{"secret":"from outside the folder"}\n')
    for bad in ("../leak", "leak", "../leak.meta", "0123456789ab/../leak"):
        with pytest.raises(forensics.ForensicsError):
            forensics.export_bundle(bad)
    assert forensics.delete_session("../leak") is False


def test_forensics_has_session_count_and_byte_budgets(monkeypatch):
    forensics.reset()
    raw_s = forensics.start_session(printer_id="p1", raw=True)
    with pytest.raises(forensics.ForensicsError):
        forensics.start_session(printer_id="p1", raw=True)
    other = forensics.start_session(printer_id="p1", raw=False)
    with pytest.raises(forensics.ForensicsError):
        forensics.start_session(printer_id="p1", raw=False)
    forensics.stop_session(other["id"])
    forensics.stop_session(raw_s["id"])

    forensics.reset()
    monkeypatch.setattr(forensics, "SESSION_BYTE_LIMIT", 300)
    s = forensics.start_session(printer_id="p1", raw=True)
    forensics.record_wire("p1", "cc2_mqtt", "tx", "x" * 500, decoded={"method": 1020})
    forensics.record("printer.cc2", "event", "small", {"ok": True}, printer_id="p1")
    meta = forensics.stop_session(s["id"])
    assert meta["record_count"] >= 1 and meta["dropped"] >= 1 and meta["truncated"] is True


def test_printer_names_stay_readable_locally_and_are_redacted_in_the_share_bundle(
        monkeypatch, cc1_plugin):
    from printers import make_printer

    forensics.reset()
    monkeypatch.setattr(state, "printers", {"p1": make_printer("cc1", "p1", "192.0.2.10", "CC2")})
    forensics.record("printer.cc1", "event", "note", {"text": "CC2 heater warm"}, printer_id="p1")
    assert "CC2 heater warm" in forensics.recent()[-1]["payload"]["text"]

    share = _bundle(forensics.export_bundle(None, include_raw=False))
    timeline = [json.loads(line) for line in share["timeline.ndjson"].decode().splitlines()]
    rec = next(r for r in timeline if r["name"] == "note")
    assert "CC2" not in rec["payload"]["text"] and "<redacted>" in rec["payload"]["text"]
    full = _bundle(forensics.export_bundle(None, include_raw=True))
    timeline = [json.loads(line) for line in full["timeline.ndjson"].decode().splitlines()]
    rec = next(r for r in timeline if r["name"] == "note")
    assert rec["payload"]["text"] == "CC2 heater warm"


def test_share_bundle_remaps_printer_ids_in_devices_manifest_timeline_and_notes(
        monkeypatch, cc1_plugin):
    from printers import make_printer

    forensics.reset()
    pid = "legacy-printer-id"
    monkeypatch.setattr(state, "printers", {
        pid: make_printer("cc1", pid, "192.0.2.10", "CC1")})
    forensics.record("printer.cc1", "event", "note",
                     {"text": f"from {pid}", "printer_id": pid}, printer_id=pid)
    session = forensics.start_session(note=f"Check {pid}", printer_id=pid)
    forensics.stop_session(session["id"])

    share = _bundle(forensics.export_bundle(session["id"], include_raw=False))
    manifest = json.loads(share["manifest.json"])
    assert manifest["session"]["printer_id"] == "printer_1"
    assert manifest["devices"][0]["printer_id"] == "printer_1"
    timeline = [json.loads(line) for line in share["timeline.ndjson"].decode().splitlines()]
    assert any(r.get("printer_id") == "printer_1" for r in timeline)
    assert all(r.get("printer_id") != pid for r in timeline)
    combined = share["manifest.json"] + share["timeline.ndjson"] + share["notes.md"]
    assert pid.encode() not in combined
    assert b"printer_1" in share["notes.md"]

    name, _ = forensics.export_bundle_with_name(session["id"], include_raw=False, now=FIXED_NOW)
    assert pid not in name


def test_share_bundle_remaps_a_32_hex_printer_id(monkeypatch, cc1_plugin):
    from printers import make_printer

    forensics.reset()
    pid = "a" * 32
    monkeypatch.setattr(state, "printers", {
        pid: make_printer("cc1", pid, "192.0.2.10", "CC1")})
    forensics.record("printer.cc1", "event", "note", {"text": "hello"}, printer_id=pid)
    session = forensics.start_session(note="probe", printer_id=pid)
    forensics.stop_session(session["id"])

    share = _bundle(forensics.export_bundle(session["id"], include_raw=False))
    manifest = json.loads(share["manifest.json"])
    assert manifest["session"]["printer_id"] == "printer_1"
    assert manifest["devices"][0]["printer_id"] == "printer_1"
    timeline = [json.loads(line) for line in share["timeline.ndjson"].decode().splitlines()]
    assert any(r.get("printer_id") == "printer_1" for r in timeline)
    combined = share["manifest.json"] + share["timeline.ndjson"] + share["notes.md"]
    assert pid.encode() not in combined and b"<token>" not in combined


def test_share_bundle_remaps_an_ip_like_id_and_redacts_device_fields(monkeypatch, cc1_plugin):
    from printers import make_printer

    diagnostics.clear_plugin_secrets()
    forensics.reset()
    pid = "192.0.2.10"
    p = make_printer("cc1", pid, pid, "CC1")
    p.attrs = {"Model": "SecretModelValue"}
    monkeypatch.setattr(state, "printers", {pid: p})
    diagnostics.register_plugin_secret("SecretModelValue")
    try:
        forensics.record("printer.cc1", "event", "note", {"text": "hello"}, printer_id=pid)
        session = forensics.start_session(note=f"Check {pid}", printer_id=pid)
        forensics.stop_session(session["id"])
        share = _bundle(forensics.export_bundle(session["id"], include_raw=False))
        manifest = json.loads(share["manifest.json"])
        assert manifest["session"]["printer_id"] == "printer_1"
        assert manifest["devices"][0]["printer_id"] == "printer_1"
        timeline = [json.loads(line) for line in share["timeline.ndjson"].decode().splitlines()]
        assert any(r.get("printer_id") == "printer_1" for r in timeline)
        combined = share["manifest.json"] + share["timeline.ndjson"] + share["notes.md"]
        assert b"192.0.2.10" not in combined
        assert b"SecretModelValue" not in combined
    finally:
        diagnostics.clear_plugin_secrets()


def test_printer_id_at_the_truncation_boundary_is_removed_whole(monkeypatch, cc1_plugin):
    from printers import make_printer

    forensics.reset()
    pid = "legacy-printer-id"
    monkeypatch.setattr(state, "printers", {
        pid: make_printer("cc1", pid, "192.0.2.10", "CC1")})
    text = "a" * (forensics.MAX_PAYLOAD_STR - 5) + pid
    forensics.record("printer.cc1", "event", "note", {"text": text}, printer_id=pid)
    stored = forensics.recent()[-1]["payload"]["text"]
    assert pid[:8] not in stored
    share = _bundle(forensics.export_bundle(None, include_raw=False))
    assert pid[:8].encode() not in share["timeline.ndjson"]


def test_plugin_secrets_and_truncation_boundaries_are_redacted():
    diagnostics.clear_plugin_secrets()
    try:
        secret = "plugin-boundary-secret"
        diagnostics.register_plugin_secret(secret)
        forensics.reset()
        text = "a" * (forensics.MAX_PAYLOAD_STR - 5) + secret
        forensics.record("plugin.example", "event", "note", {"text": text}, printer_id="p1")
        stored = forensics.recent()[-1]["payload"]["text"]
        assert secret not in stored and "plugin-b" not in stored
        assert secret in forensics._known_secrets()

        forensics.start_session(printer_id="p1", raw=True)
        wire = forensics.record_wire("p1", "test", "tx", "frame", decoded={"text": text})
        assert wire is not None
        assert secret not in json.dumps(wire) and "plugin-b" not in json.dumps(wire)
    finally:
        diagnostics.clear_plugin_secrets()


def test_share_bundle_redacts_a_plugin_secret_registered_after_recording():
    diagnostics.clear_plugin_secrets()
    forensics.reset()
    secret = "legacysecret"
    forensics.record("plugin.example", "event", "note", {"text": secret}, printer_id="p1")
    try:
        diagnostics.register_plugin_secret(secret)
        share = _bundle(forensics.export_bundle(None, include_raw=False))
        assert secret.encode() not in share["timeline.ndjson"]
        assert b"<redacted>" in share["timeline.ndjson"]
    finally:
        diagnostics.clear_plugin_secrets()


def test_share_bundle_redacts_printer_names_in_manifest_session_note(
        monkeypatch, cc1_plugin):
    from printers import make_printer

    forensics.reset()
    monkeypatch.setattr(state, "printers", {"p1": make_printer("cc1", "p1", "192.0.2.10", "CC2")})
    session = forensics.start_session(note="Check CC2 slot map", printer_id="p1")
    forensics.stop_session(session["id"])

    share = _bundle(forensics.export_bundle(session["id"], include_raw=False))
    manifest = json.loads(share["manifest.json"])
    assert "CC2" not in manifest["session"]["note"]
    assert "<redacted>" in manifest["session"]["note"]
    assert "CC2" not in share["notes.md"].decode()

    full = _bundle(forensics.export_bundle(session["id"], include_raw=True))
    manifest = json.loads(full["manifest.json"])
    assert manifest["session"]["note"] == "Check CC2 slot map"

    share_name, _ = forensics.export_bundle_with_name(session["id"], include_raw=False, now=FIXED_NOW)
    assert "cc2" not in share_name and "check-redacted-slot-map" in share_name
    full_name, _ = forensics.export_bundle_with_name(session["id"], include_raw=True, now=FIXED_NOW)
    assert "check-cc2-slot-map" in full_name


def _call_headers(monkeypatch, method, path, body=None, *, allowed=True, visible=None):
    r = _asgi(monkeypatch, method, path, body, allowed=allowed, visible=visible)
    return r.status_code, {k.lower(): v for k, v in r.headers.items()}, r.content


def test_http_forensics_download_names_carry_the_label(monkeypatch):
    forensics.reset()
    status, body = _call(monkeypatch, "POST", "/api/forensics/start",
                         {"printer_id": "p1", "note": "Slot map probe", "raw": True}, visible={"p1"})
    assert status == 200
    sid = json.loads(body)["session"]["id"]

    status, headers, data = _call_headers(
        monkeypatch, "GET", f"/api/forensics/export?id={sid}", visible={"p1"})
    assert status == 200 and _bundle(data)["manifest.json"]
    assert re.fullmatch(
        rf'attachment; filename="spooler-forensics-share-\d{{8}}-\d{{6}}-slot-map-probe-{sid}\.zip"',
        headers["content-disposition"])

    status, headers, _ = _call_headers(
        monkeypatch, "GET", f"/api/forensics/export?id={sid}&raw=1", visible={"p1"})
    assert status == 200
    assert re.fullmatch(
        rf'attachment; filename="spooler-forensics-full-\d{{8}}-\d{{6}}-slot-map-probe-{sid}\.zip"',
        headers["content-disposition"])

    status, headers, _ = _call_headers(monkeypatch, "GET", "/api/forensics/export", visible={"p1"})
    assert status == 200
    assert re.fullmatch(
        r'attachment; filename="spooler-forensics-timeline-\d{8}-\d{6}\.zip"',
        headers["content-disposition"])


def test_http_start_defaults_to_no_raw_frames(monkeypatch):
    forensics.reset()
    status, body = _call(monkeypatch, "POST", "/api/forensics/start",
                         {"printer_id": "p1", "note": "no raw"}, visible={"p1"})
    assert status == 200 and json.loads(body)["session"]["raw"] is False


def test_forensics_http_mutations_announce_the_capture_state(monkeypatch):
    from httpd import ui_forensics as http_ui_forensics

    forensics.reset()
    calls = []
    monkeypatch.setattr(http_ui_forensics, "_broadcast_forensics_changed",
                        lambda: calls.append("changed"))
    status, body = _call(monkeypatch, "POST", "/api/forensics/start",
                         {"printer_id": "p1", "note": "pill"}, visible={"p1"})
    sid = json.loads(body)["session"]["id"]
    _call(monkeypatch, "POST", "/api/forensics/stop", {"id": sid}, visible={"p1"})
    _call(monkeypatch, "DELETE", f"/api/forensics/sessions/{sid}", visible={"p1"})
    assert status == 200 and len(calls) == 3
