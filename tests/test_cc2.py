"""printers/cc2.py — error_code capture and reason surfacing."""

import asyncio
import json
import math
import time

import pytest

import features
from notify import push
from printers import make_printer


class _FakePayload:
    def __init__(self, data: dict):
        self._raw = json.dumps(data).encode()

    def decode(self):
        return self._raw.decode()


class _FakeMessage:
    def __init__(self, topic: str, data: dict):
        self.topic = topic
        self.payload = _FakePayload(data)


CC2_PLUGIN_ID = "spooler.printer.elegoo.cc2"


def plugin_module(host):
    return host.plugins[CC2_PLUGIN_ID].module


def _apply(printer):
    d = printer.driver
    d._apply_cc2_status()
    printer.status = d.status
    printer.attrs = d.attrs
    printer.phase = d.phase
    printer.camera_url = d.camera_url
    printer.camera_connected = d.camera_connected
    printer._snapshot = None
    pi = d.decoded_printinfo(printer.status)
    if pi.get("RemainTime") is not None:
        printer._note_remaining_estimate(pi.get("RemainTime"), pi.get("CurrentLayer"))


@pytest.fixture
def printer(cc2_plugin):
    p = make_printer("cc2", "pid1", "10.0.0.5", "Test CC2")
    p.connected = True
    d = p.driver
    d._mqtt_serial = "SN123"
    d._mqtt_client_id = "cli1"
    d._mqtt_registered = True
    return p


@pytest.fixture
def cc2_mod(cc2_plugin):
    return plugin_module(cc2_plugin)


async def _wait_until(condition, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not condition():
        if loop.time() >= deadline:
            raise AssertionError("condition was not reached in time")
        await asyncio.sleep(0.005)


async def _await_read_back(printer) -> None:
    """Await the tracked read-back task instead of sleeping a fixed time."""
    tasks = list(printer.driver._read_tasks)
    if tasks:
        await asyncio.gather(*tasks)
    assert printer.driver._read_tasks == set()


def test_protocol_reason_hint_none_without_error_code(printer):
    assert printer._protocol_reason_hint() is None


def test_protocol_reason_hint_none_when_error_code_is_zero(printer):
    printer.driver._cc2_state["error_code"] = 0
    assert printer._protocol_reason_hint() is None


def test_protocol_reason_hint_surfaces_raw_code_only(printer):
    printer.driver._cc2_state["error_code"] = 42
    printer.driver._cc2_state["machine_status"] = {"sub_status": 2501}
    hint = printer._protocol_reason_hint()
    assert hint["code"] == 42
    assert hint["category"] == "unknown"  # never guessed -- not in error_codes.py
    assert hint["message"] == ""
    assert hint["raw"] == {"error_code": 42, "sub_status": 2501}


def test_protocol_reason_hint_resolves_known_error_code(printer):
    printer.driver._cc2_state["error_code"] = 704
    hint = printer._protocol_reason_hint()
    assert hint["code"] == 704
    assert hint["category"] == "leveling"
    assert hint["message"] == "Leveling failed. Please try again."


def test_apply_cc2_status_maps_bed_preheating_sub_status_1906(printer):
    # Verified against Elegoo's own elegoo-link SDK -- 1906 was missing from
    # our sub_status table even though 1405/1096 (also preheating) were there.
    printer.driver._cc2_state["machine_status"] = {"sub_status": 1906}
    _apply(printer)
    assert printer.status["PrintInfo"]["Status"] == 15


@pytest.mark.parametrize("sub_status,expected_code", [
    (2801, 1),   # homing
    (2802, 1),   # homing
    (2901, 20),  # auto-leveling
    (2902, 20),  # auto-leveling
])
def test_apply_cc2_status_maps_homing_and_leveling_sub_statuses(printer, sub_status, expected_code):
    printer.driver._cc2_state["machine_status"] = {"sub_status": sub_status}
    _apply(printer)
    assert printer.status["PrintInfo"]["Status"] == expected_code


@pytest.mark.parametrize("mode,pct", [(0, 50), (1, 100), (2, 130), (3, 160)])
def test_apply_cc2_status_reads_speed_from_speed_mode(printer, mode, pct):
    printer.driver._cc2_state["gcode_move"] = {"speed_mode": mode}
    _apply(printer)
    assert printer.status["SpeedFactor"] == pct


def test_apply_cc2_status_reads_the_move_speed_in_mm_s(printer):
    # The firmware reports mm/min: 4800 is 80 mm/s, what the printer's display shows.
    printer.driver._cc2_state["gcode_move"] = {"speed_mode": 1, "speed": 4800}
    _apply(printer)
    assert printer.status["PrintSpeed"] == 80


def test_apply_cc2_status_has_no_move_speed_when_the_frame_omits_it(printer):
    printer.driver._cc2_state["gcode_move"] = {"speed_mode": 1}
    _apply(printer)
    assert printer.status["PrintSpeed"] is None


@pytest.mark.parametrize("sub_status", [2801, 2802, 2901, 2902])
def test_leftover_homing_or_leveling_sub_status_is_idle_when_printer_says_idle(printer, sub_status):
    # Seen live 2026-11-12 after a failed leveling (704): status 1 (idle) with
    # sub_status 2902 left behind kept the card stuck on "Leveling".
    printer.driver._cc2_state["machine_status"] = {"status": 1, "sub_status": sub_status}
    _apply(printer)
    assert printer.status["PrintInfo"]["Status"] == 0


def test_leveling_on_its_own_still_shows_while_running(printer):
    printer.driver._cc2_state["machine_status"] = {"status": 5, "sub_status": 2901}
    _apply(printer)
    assert printer.status["PrintInfo"]["Status"] == 20


@pytest.mark.parametrize("sub_status", [2901, 2902])
def test_the_canonical_state_says_the_cc2_levels_during_auto_levelling(printer, sub_status):
    # #315/#325: warm-up timing reads "levelling" from the canonical state; the CC2's
    # own auto-levelling sub_status is what makes it true.
    printer.connected = True
    printer.driver._cc2_state["machine_status"] = {"status": 5, "sub_status": sub_status}
    _apply(printer)
    assert printer.to_dict()["levelling"] is True
    printer.driver._cc2_state["machine_status"] = {"sub_status": 1045}      # preheating
    _apply(printer)
    assert printer.to_dict()["levelling"] is False


@pytest.mark.asyncio
async def test_error_code_captured_from_api_response_poll_path(printer):
    # Simulates the 5s status poller's method 1003 response, which goes
    # through _CC2_STATE_KEYS filtering that would otherwise drop a scalar
    # like error_code entirely.
    msg = _FakeMessage(
        "elegoo/SN123/cli1/api_response",
        {"method": 1003, "result": {"machine_status": {"sub_status": 0}, "error_code": 7}},
    )
    await printer.driver._handle_mqtt_message(msg)
    assert printer.driver._cc2_state.get("error_code") == 7


@pytest.mark.asyncio
async def test_error_code_captured_from_api_status_push_path(printer):
    msg = _FakeMessage(
        "elegoo/SN123/api_status",
        {"result": {"print_status": {"state": "printing"}, "error_code": 13}},
    )
    await printer.driver._handle_mqtt_message(msg)
    assert printer.driver._cc2_state.get("error_code") == 13


# ── external_device.camera ───────────────────────────────────────────────────

def test_camera_connected_defaults_to_unknown(printer):
    assert printer.camera_connected is None


def test_camera_connected_true_when_reported(printer):
    printer.driver._cc2_state["external_device"] = {"camera": True}
    _apply(printer)
    assert printer.camera_connected is True


def test_camera_connected_false_when_reported(printer):
    printer.driver._cc2_state["external_device"] = {"camera": False}
    _apply(printer)
    assert printer.camera_connected is False


def test_camera_connected_stays_unknown_without_external_device(printer):
    _apply(printer)
    assert printer.camera_connected is None


# ── Device attributes (method 1001) ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_device_attributes_captured_from_api_response(printer):
    msg = _FakeMessage(
        "elegoo/SN123/cli1/api_response",
        {"method": 1001, "result": {
            "machine_model": "Centauri Carbon 2",
            "software_version": {"mcu_version": "00.00.00.00", "ota_version": "02.01.00.00", "soc_version": ""},
            "sn": "F013B3B8WZZ9K11",
            "hostname": "CC_2",
        }},
    )
    await printer.driver._handle_mqtt_message(msg)
    assert printer.attrs == {
        "Model":           "Centauri Carbon 2",
        "FirmwareVersion": "02.01.00.00",
        "MainboardID":     "F013B3B8WZZ9K11",
        "Hostname":        "CC_2",
    }


def test_attrs_untouched_without_device_attribute_fields(printer):
    printer.driver._cc2_state["machine_status"] = {"sub_status": 0}
    _apply(printer)
    assert printer.attrs == {}


# ── T2: exception_status, command-result codes, machine_status.status ────────
# Fixtures follow the shapes Elegoo's elegoo-link SDK reads (see
# spooler-cc2-research.md); they are NOT captured from the user's printer.

def test_reason_hint_reads_exception_status_list(printer):
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 2502, "exception_status": [1260]}
    printer.driver._cc2_state["exception"] = {"exception_code": {"1260": {"time": 1760000000}}}
    hint = printer._protocol_reason_hint()
    assert hint["code"] == 1260
    assert hint["category"] == "filament_runout"
    assert hint["raw"]["exception_status"] == [1260]
    assert hint["raw"]["exception_times"] == {"1260": 1760000000}


def test_reason_hint_prefers_known_code_and_keeps_action(printer):
    printer.driver._cc2_state["machine_status"] = {"exception_status": [9999999, 1241]}
    hint = printer._protocol_reason_hint()
    assert hint["code"] == 1241
    assert "PTFE" in hint["action"]


def test_reason_hint_unknown_exception_code_stays_raw(printer):
    printer.driver._cc2_state["machine_status"] = {"exception_status": [4242]}
    hint = printer._protocol_reason_hint()
    assert hint["code"] == 4242 and hint["category"] == "unknown" and hint["message"] == ""


def test_stale_exception_dict_without_active_code_gives_no_hint(printer):
    # exception_code dict deep-merges and keeps old keys; only exception_status is current
    printer.driver._cc2_state["machine_status"] = {"exception_status": []}
    printer.driver._cc2_state["exception"] = {"exception_code": {"1260": {"time": 1}}}
    assert printer._protocol_reason_hint() is None


def test_command_result_error_code_is_not_a_printer_fault(printer):
    printer.driver._cc2_state["error_code"] = 1009  # "printer busy", a reply to a command
    assert printer._protocol_reason_hint() is None


@pytest.mark.asyncio
async def test_exception_block_is_stored_from_status_push(printer):
    msg = _FakeMessage(
        "elegoo/SN123/api_status",
        {"result": {"exception": {"exception_code": {"803": {"time": 5}}}}},
    )
    await printer.driver._handle_mqtt_message(msg)
    assert printer.driver._cc2_state["exception"]["exception_code"]["803"]["time"] == 5


@pytest.mark.parametrize("ms_status,expected", [
    (14, 14),  # emergency stop -> error
    (15, 12),  # power-loss recovery -> recovering
    (3, 10), (4, 10),  # filament load/unload -> preparing
    (5, 20),   # auto-leveling outside a print
    (10, 10),  # homing
    (1, 0),    # idle stays idle
])
def test_machine_status_maps_to_display_codes(printer, ms_status, expected):
    printer.driver._cc2_state["machine_status"] = {"status": ms_status, "sub_status": 0}
    _apply(printer)
    assert printer.status["PrintInfo"]["Status"] == expected


def test_machine_status_does_not_override_active_print(printer):
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    printer.driver._cc2_state["print_status"] = {"state": "printing", "print_duration": 10, "remaining_time_sec": 100}
    _apply(printer)
    assert printer.status["PrintInfo"]["Status"] == 3


def test_total_layer_falls_back_to_the_sliced_layer_count(printer):
    # The periodic 6000 partial pushes carry current_layer but not total_layer
    # (only the full 1002 frame does — CC2_INTEGRATION.md §4b), so HA showed a
    # flat 0. The sliced layer count from the file metadata (method 1046)
    # fills the gap; verified live: 357 layers at 56 % ≈ the 666-layer file.
    printer.driver._expected_total_layer = 666
    printer.driver._prev_state_str = "printing"     # the print already started; 1046 filled this in
    printer.driver._cc2_state["print_status"] = {"state": "printing", "print_duration": 10,
                                          "remaining_time_sec": 100, "current_layer": 357}
    _apply(printer)
    assert printer.status["PrintInfo"]["CurrentLayer"] == 357
    assert printer.status["PrintInfo"]["TotalLayer"] == 666
    assert printer.to_dict()["total_layer"] == 666


@pytest.mark.parametrize("ms,sub,expected_phase", [
    (2, 1405, "Heating bed"),
    (2, 1045, "Heating nozzle"),
    (2, 2801, "Homing"),
    (2, 2901, "Leveling"),
    (5, 2901, "Leveling"),
    (3, 1133, "Loading filament"),
    (4, 1144, "Unloading filament"),
    (10, 2801, "Homing"),
    (8, 0, "Self-check"),
    (14, 0, "Emergency stop"),
    (15, 0, "Recovering after power loss"),
    (1, 0, ""),
])
def test_phase_label_for_busy_states(printer, ms, sub, expected_phase):
    printer.driver._cc2_state["machine_status"] = {"status": ms, "sub_status": sub}
    _apply(printer)
    assert printer.phase == expected_phase


def test_phase_empty_while_printing_and_in_to_dict(printer):
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    printer.driver._cc2_state["print_status"] = {"state": "printing", "print_duration": 10, "remaining_time_sec": 100}
    _apply(printer)
    assert printer.phase == ""
    assert printer.to_dict()["phase"] is None


# ── heating before a print: state says "printing" but nothing is extruding yet ─

@pytest.mark.parametrize("sub,expected_code,expected_phase", [
    (1045, 15, "Heating nozzle"),   # the real capture: state=printing, duration 0, sub 1045
    (1405, 15, "Heating bed"),
    (2801, 1, "Homing"),
    (2901, 20, "Leveling"),
])
def test_pre_print_phases_win_over_printing_state_while_duration_is_zero(printer, sub, expected_code, expected_phase):
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": sub}
    printer.driver._cc2_state["print_status"] = {"state": "printing", "print_duration": 0, "remaining_time_sec": 2989}
    _apply(printer)
    assert printer.status["PrintInfo"]["Status"] == expected_code
    assert printer.phase == expected_phase
    assert printer.to_dict()["state"] == "preparing"


def test_actual_printing_stays_printing_once_extruding(printer):
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    printer.driver._cc2_state["print_status"] = {"state": "printing", "print_duration": 120, "remaining_time_sec": 2800}
    _apply(printer)
    assert printer.status["PrintInfo"]["Status"] == 3 and printer.to_dict()["state"] == "printing"


def test_midprint_reheat_keeps_printing_state_but_shows_phase(printer):
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 1045}
    printer.driver._cc2_state["print_status"] = {"state": "printing", "print_duration": 900, "remaining_time_sec": 2000}
    _apply(printer)
    assert printer.to_dict()["state"] == "printing" and printer.phase == "Heating nozzle"


@pytest.mark.parametrize("state,ms,sub", [
    ("printing", 3, 0),
    ("printing", 3, 1045),
    ("printing", 4, 1133),
    ("printing", 2, 1133),
    ("paused", 3, 0),
    ("paused", 2, 1144),
])
def test_midprint_filament_change_is_reported_as_its_own_phase(printer, state, ms, sub):
    printer.driver._cc2_state["machine_status"] = {"status": ms, "sub_status": sub}
    printer.driver._cc2_state["print_status"] = {"state": state, "print_duration": 900,
                                                 "remaining_time_sec": 2000, "current_layer": 100,
                                                 "total_layer": 200}
    _apply(printer)
    assert printer.phase == "Filament change"
    assert printer.to_dict()["phase"] == "Filament change"


def test_unknown_sub_status_before_extrusion_is_preparing_not_printing(printer, capsys):
    # sub_status 1066 was observed with print_duration 0 during bed leveling.
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 1066}
    printer.driver._cc2_state["print_status"] = {"state": "printing", "print_duration": 0, "remaining_time_sec": 2989}
    _apply(printer)
    assert printer.to_dict()["state"] == "preparing"
    _apply(printer)   # logged only once
    assert capsys.readouterr().out.count("1066") == 1


def test_known_extruding_sub_status_with_zero_duration_still_printing(printer):
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    printer.driver._cc2_state["print_status"] = {"state": "printing", "print_duration": 0, "remaining_time_sec": 100}
    _apply(printer)
    assert printer.to_dict()["state"] == "printing"


# ── registration: only our own counts, and a silent printer gets re-registered ──

def _reg(client_id, error="ok"):
    return _FakeMessage("elegoo/SN123/req1/register_response", {"client_id": client_id, "error": error})


def _run(coro):
    import asyncio
    return asyncio.new_event_loop().run_until_complete(coro)


def test_another_clients_registration_does_not_count_as_ours(printer):
    printer.driver._mqtt_registered = False
    _run(printer.driver._handle_mqtt_message(_reg("1_PC_4242")))
    assert printer.driver._mqtt_registered is False


def test_our_own_registration_counts(printer, monkeypatch):
    printer.driver._mqtt_registered = False
    sent = []

    async def fake_send(cmd, data=None):
        sent.append(cmd)
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    _run(printer.driver._handle_mqtt_message(_reg("cli1")))
    assert printer.driver._mqtt_registered is True and 1002 in sent


def test_answer_resets_the_unanswered_counter(printer):
    printer.driver._unanswered = 5
    _run(printer.driver._handle_mqtt_message(_FakeMessage("elegoo/SN123/cli1/api_response", {"method": 1029, "result": {"error_code": 0}})))
    assert printer.driver._unanswered == 0


# ── liveness: a powered-off printer leaves the TCP socket open (#20) ──────────

async def test_the_mqtt_client_uses_a_keepalive_short_enough_for_a_power_cut(cc2_mod, monkeypatch):
    """paho closes a dead socket only after two full keepalives, so the default
    60 s means ~2 min of a stale "connected" (#20)."""
    captured = {}

    class _Client:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def subscribe(self, *a, **kw):
            pass

        async def publish(self, *a, **kw):
            pass

        @property
        def messages(self):
            async def empty():
                if False:
                    yield None
            return empty()

    monkeypatch.setattr(cc2_mod.aiomqtt, "Client", _Client)
    p = make_printer("cc2", "p1", "127.0.0.1", "Bench")

    async def no_broadcast():
        pass

    monkeypatch.setattr(p, "_broadcast_state", no_broadcast)
    await p.connect()

    assert captured["keepalive"] == cc2_mod.MQTT_KEEPALIVE
    assert cc2_mod.MQTT_KEEPALIVE <= 15


def test_reregister_publishes_a_new_request(printer):
    published = []

    class _Client:
        async def publish(self, topic, payload):
            published.append((topic, json.loads(payload)))
    printer.driver._mqtt_client = _Client()
    old = printer.driver._mqtt_request_id
    _run(printer.driver._reregister())
    topic, body = published[0]
    assert topic == "elegoo/SN123/api_register"
    assert body["client_id"] == "cli1" and body["request_id"] != old
    assert printer.driver._mqtt_registered is False and printer.driver._unanswered == 0


@pytest.mark.asyncio
async def test_a_status_push_during_reregistration_still_publishes(printer, monkeypatch):
    """Re-registering a still-connected printer must not freeze live status."""
    class _Client:
        async def publish(self, topic, payload):
            pass
    printer.driver._mqtt_client = _Client()

    async def fake_send(cmd, data=None):
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    await printer.driver._handle_mqtt_message(_FakeMessage(
        "elegoo/SN123/api_status", {"result": {
            "machine_status": {"status": 2, "sub_status": 2075},
            "print_status": {"state": "printing", "print_duration": 10,
                             "remaining_time_sec": 100},
            "extruder": {"temperature": 210, "target": 210},
            "heater_bed": {"temperature": 70, "target": 70},
        }}))
    assert printer.snapshot()["temps"]["nozzle"] == 210
    await printer.driver._reregister()
    assert printer.driver._mqtt_registered is False
    await printer.driver._handle_mqtt_message(_FakeMessage(
        "elegoo/SN123/api_status",
        {"result": {"extruder": {"temperature": 81.5, "target": 81.5}}}))
    assert printer.snapshot()["temps"]["nozzle"] == 81.5


@pytest.mark.asyncio
async def test_a_print_ending_while_registration_is_refused_still_counts_as_complete(printer):
    """A connection loss followed by a refused registration must not swallow
    the completion push; later seeing the printer idle would otherwise save the
    finished print as cancelled."""
    import persistence
    printer.driver._current_filename = "part.gcode"

    async def push(print_state, machine_status, nozzle, bed):
        await printer.driver._handle_mqtt_message(_FakeMessage(
            "elegoo/SN123/api_status", {"result": {
                "machine_status": machine_status,
                "print_status": print_state,
                "extruder": {"temperature": nozzle, "target": nozzle},
                "heater_bed": {"temperature": bed, "target": bed},
            }}))

    await push({"state": "", "print_duration": 0, "remaining_time_sec": 0},
               {"status": 1, "sub_status": 0}, 24, 24)
    await push({"state": "printing", "print_duration": 10, "remaining_time_sec": 100},
               {"status": 2, "sub_status": 2075}, 210, 70)
    assert printer._acct is not None

    # The connection drops and the printer refuses our registration.
    printer.connected = False
    printer._mark_offline("timeout")
    printer.driver._mqtt_registered = False
    await printer.driver._handle_mqtt_message(_reg("cli1", "too many clients"))
    assert printer.driver._mqtt_registered is False

    await push({"state": "complete", "print_duration": 20, "remaining_time_sec": 0},
               {"status": 1, "sub_status": 0}, 24, 23)
    history = persistence.load_history()
    assert [e["end_state"] for e in history] == ["complete"]


def test_cc1_status_20_is_leveling_not_heating(cc1_plugin):
    """Seen on a real CC1: PrintInfo.Status 20 while leveling, temperatures already at target."""
    from printers import make_printer
    p = make_printer("cc1", "pid1", "10.0.0.6", "Test CC1", mainboard_id="MB")
    p.status = {"CurrentStatus": [1], "PrintInfo": {"Status": 20}}
    p.driver._update_phase(p.status)
    assert p.driver.phase == "Leveling"


def test_zero_duration_at_the_end_of_a_print_does_not_hide_the_end(printer):
    """Regression: the TPU print on a real CC2 never reached history because, as it wrapped up,
    state stayed 'printing' with duration 0, which showed as 'preparing' and so the end wasn't seen."""
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    printer.driver._cc2_state["print_status"] = {"state": "printing", "print_duration": 800, "remaining_time_sec": 10}
    _apply(printer)
    assert printer.status["PrintInfo"]["Status"] == 3
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 2999}
    printer.driver._cc2_state["print_status"] = {"state": "printing", "print_duration": 0, "remaining_time_sec": 0}
    _apply(printer)
    assert printer.status["PrintInfo"]["Status"] == 3          # still the same print, not "preparing"
    printer.driver._cc2_state["print_status"] = {"state": "", "print_duration": 0, "remaining_time_sec": 0}
    printer.driver._cc2_state["machine_status"] = {"status": 1, "sub_status": 0}
    _apply(printer)
    assert printer.status["PrintInfo"]["Status"] == 0
    # and the next print's heating is "preparing" again
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 1045}
    printer.driver._cc2_state["print_status"] = {"state": "printing", "print_duration": 0, "remaining_time_sec": 900}
    _apply(printer)
    assert printer.status["PrintInfo"]["Status"] == 15

def test_phase_is_blank_when_the_printer_is_offline(printer):
    printer.driver._cc2_state["machine_status"] = {"status": 5, "sub_status": 2901}
    _apply(printer)
    assert printer.to_dict()["phase"] == "Leveling"
    printer.connected = False
    assert printer.to_dict()["phase"] is None and printer.to_dict()["state"] == "offline"


def _progress_state(printer, ms_progress, state="printing", sub_status=0):
    printer.driver._cc2_state["print_status"] = {
        "state": state, "print_duration": 126, "remaining_time_sec": 300,
    }
    ms = {"sub_status": sub_status}
    if ms_progress is not None:
        ms["progress"] = ms_progress
    printer.driver._cc2_state["machine_status"] = ms
    _apply(printer)
    return printer.status["PrintInfo"]["CurrentTicks"]


def test_progress_uses_printer_reported_percentage(printer):
    # Live capture 2026-10-19: printer said 42 %, time-based estimate gave 30 %.
    assert _progress_state(printer, 42) == 42


def test_progress_falls_back_to_time_estimate_without_reported_value(printer):
    assert _progress_state(printer, None) == 30


@pytest.mark.parametrize("bad", [-1, 101, "42", True])
def test_progress_ignores_invalid_reported_value(printer, bad):
    assert _progress_state(printer, bad) == 30


def test_progress_ignores_reported_value_when_not_printing(printer):
    # Outside printing/paused the reported value is not used (stale after a finished print).
    assert _progress_state(printer, 42, state="") != 42


# ── Standalone fault (a failed bed levelling/calibration run, not a print) ──

@pytest.fixture
def quiet_emit(monkeypatch):
    """Record the Notifications the notify channel builds from the bus
    events (the migration's new path — formerly a patched _emit)."""
    import notify
    push.save_notif_settings({"error": {"enabled": True}})
    features.set_enabled("notifications", True)
    emitted = []
    monkeypatch.setattr(notify, "notify", lambda n: emitted.append(n) or True)
    return emitted


def test_standalone_fault_noticed_while_idle(printer, quiet_emit):
    printer.driver._cc2_state["machine_status"] = {"exception_status": [704]}
    printer._check_standalone_fault("idle")
    assert printer.standalone_fault["code"] == "704"
    assert printer.standalone_fault["message"] == "Leveling failed. Please try again."
    action = next(c["action"] for c in printer._driver_metadata.error_codes if c["code"] == 704)
    [(n)] = quiet_emit
    assert n.event == "printer_fault" and n.title == "Test CC2 — Printer fault"
    assert n.body == ("Leveling failed. Please try again. (code 704) " + action)
    assert n.extra["reason"]["category"] == "leveling" and n.extra["reason"]["code"] == "704"


def test_standalone_fault_does_not_renotify_the_same_code(printer, quiet_emit):
    printer.driver._cc2_state["machine_status"] = {"exception_status": [704]}
    printer._check_standalone_fault("idle")
    printer._check_standalone_fault("idle")
    assert len(quiet_emit) == 1


def test_standalone_fault_clears_once_resolved(printer, quiet_emit):
    printer.driver._cc2_state["machine_status"] = {"exception_status": [704]}
    printer._check_standalone_fault("idle")
    printer.driver._cc2_state["machine_status"] = {"exception_status": []}
    printer._check_standalone_fault("idle")
    assert printer.standalone_fault is None


def test_standalone_fault_ignored_during_print_flow_states(printer, quiet_emit):
    # Already covered by the normal print-flow reason (_update_state_reason);
    # this channel must stay out of the way.
    printer.driver._cc2_state["machine_status"] = {"exception_status": [704]}
    for display_state in ("printing", "pausing", "paused", "stopping", "cancelled", "error"):
        printer._check_standalone_fault(display_state)
    assert printer.standalone_fault is None
    assert quiet_emit == []


def test_delete_sends_the_names_as_a_file_path_list(printer, monkeypatch):
    sent = []

    async def fake_send(cmd, data=None):
        sent.append((cmd, data))
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    assert _run(printer.delete_files(["a.gcode", "b c.gcode"])) is True
    assert sent == [(1047, {"storage_media": "local", "file_path": ["a.gcode", "b c.gcode"]})]


def test_delete_of_one_file_also_sends_the_old_filename_field(printer, monkeypatch):
    sent = []

    async def fake_send(cmd, data=None):
        sent.append((cmd, data))
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    assert _run(printer.delete_files(["a.gcode"])) is True
    assert sent == [(1047, {"storage_media": "local", "file_path": ["a.gcode"], "filename": "a.gcode"})]


def test_delete_with_no_usable_name_sends_nothing(printer, monkeypatch):
    sent = []

    async def fake_send(cmd, data=None):
        sent.append(cmd)
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    assert _run(printer.delete_files(["", None, 5])) is False
    assert sent == []


def _start_with(printer, monkeypatch, slot_map):
    sent = []

    async def fake_send(cmd, data=None):
        sent.append((cmd, data))
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    printer.driver._cc2_state["canvas_info"] = {"canvas_list": [
        {"canvas_id": 0, "connected": 1, "tray_list": [{"tray_id": 0}, {"tray_id": 1}, {"tray_id": 2}, {"tray_id": 3}]}]}
    _run(printer.start_print_file("a.gcode", print_opts={"slot_map": slot_map}))
    return sent[0][1]["config"]


def test_start_print_sends_a_valid_slot_map(printer, monkeypatch):
    cfg = _start_with(printer, monkeypatch, [{"t": 0, "canvas_id": 0, "tray_id": 2}, {"t": 1, "canvas_id": 0, "tray_id": 0}])
    assert cfg["slot_map"] == [{"t": 0, "canvas_id": 0, "tray_id": 2}, {"t": 1, "canvas_id": 0, "tray_id": 0}]


def test_start_print_keeps_the_slot_map_for_the_running_print(printer, monkeypatch):
    slot_map = [{"t": 0, "canvas_id": 0, "tray_id": 2}, {"t": 1, "canvas_id": 0, "tray_id": 0}]
    _start_with(printer, monkeypatch, slot_map)
    assert printer.driver.accepted_slot_map() == slot_map
    assert printer._pending_slot_map == slot_map


def test_start_print_keeps_the_auto_slot_map_it_sent(printer, monkeypatch):
    meta = {"filament_colour": "#d3efff", "filament_type": "PETG", "filament_used_g_tools": [52.88]}
    ok, sent = _auto_start(printer, monkeypatch, meta, [
        (0, 0, "PLA", "#F6F6F6"), (1, 0, "PLA", "#000000"), (2, 1, "PETG", "#D3EFFF")])
    assert ok is True
    auto = sent[0][1]["config"]["slot_map"]
    assert auto == [{"t": 0, "canvas_id": 0, "tray_id": 2}]
    assert printer.driver.accepted_slot_map() == auto and printer._pending_slot_map == auto


def test_an_invalid_requested_slot_map_is_replaced_by_the_auto_map_for_the_card(printer, monkeypatch):
    meta = {"filament_colour": "#d3efff", "filament_type": "PETG"}
    requested = [{"t": 0, "canvas_id": 0, "tray_id": 9}]
    ok, sent = _auto_start(printer, monkeypatch, meta, [(2, 1, "PETG", "#D3EFFF")], opts={"slot_map": requested})
    assert ok is True
    auto = sent[0][1]["config"]["slot_map"]
    assert auto == [{"t": 0, "canvas_id": 0, "tray_id": 2}]
    assert printer.driver.accepted_slot_map() == auto and printer._pending_slot_map == auto


def test_a_failed_start_leaves_no_slot_map_pending(printer, monkeypatch):
    async def fake_send(cmd, data=None):
        return False
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    slot_map = [{"t": 0, "canvas_id": 0, "tray_id": 2}]
    assert _run(printer.start_print_file("a.gcode", print_opts={"slot_map": slot_map})) is False
    assert printer._pending_slot_map is None and printer.driver.accepted_slot_map() is None


@pytest.mark.parametrize("bad", [
    [{"t": 0, "canvas_id": 0, "tray_id": 9}],                      # tray does not exist
    [{"t": 0, "canvas_id": 0, "tray_id": "1"}],                    # wrong type
    [{"t": 0, "canvas_id": 0, "tray_id": 1}, {"t": 0, "canvas_id": 0, "tray_id": 2}],  # duplicate tool
    [{"t": -1, "canvas_id": 0, "tray_id": 1}],
    "nonsense", [], [1, 2], [{"t": True, "canvas_id": 0, "tray_id": 1}],
])
def test_start_print_drops_a_doubtful_slot_map(printer, monkeypatch, bad):
    assert "slot_map" not in _start_with(printer, monkeypatch, bad)


def _canvas(*trays):
    return {"canvas_list": [{"canvas_id": 0, "connected": 1, "tray_list": [
        {"tray_id": tid, "status": status, "filament_type": material, "filament_color": color}
        for tid, status, material, color in trays]}]}


def _auto_start(printer, monkeypatch, meta, trays, filename="plate.gcode", opts=None):
    import gcode
    sent = []

    async def fake_send(cmd, data=None):
        sent.append((cmd, data))
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    monkeypatch.setattr(gcode, "cached_meta", lambda name: meta if name == filename else {})
    printer.driver._cc2_state["canvas_info"] = _canvas(*trays)
    ok = _run(printer.start_print_file(filename, print_opts=opts))
    return ok, sent


def test_start_print_maps_a_single_loaded_canvas_slot_when_no_map_is_sent(printer, monkeypatch):
    meta = {"filament_colour": "#d3efff", "filament_type": "PETG", "filament_used_g_tools": [52.88]}
    ok, sent = _auto_start(printer, monkeypatch, meta, [
        (0, 0, "PLA", "#F6F6F6"), (1, 0, "PLA", "#000000"),
        (2, 1, "PETG", "#D3EFFF"), (3, 0, "PLA", "#FFFFFF")])
    assert ok is True
    assert sent[0][1]["config"]["slot_map"] == [{"t": 0, "canvas_id": 0, "tray_id": 2}]
    assert printer.driver.start_error == ""


def test_start_print_maps_each_tool_to_its_unique_loaded_slot(printer, monkeypatch):
    meta = {"filament_colour": "#f6f6f6;#000000", "filament_type": "PLA;PLA"}
    ok, sent = _auto_start(printer, monkeypatch, meta, [
        (1, 1, "PLA", "#000000"), (2, 1, "PETG", "#D3EFFF"), (0, 1, "PLA", "#F6F6F6")])
    assert ok is True
    assert sent[0][1]["config"]["slot_map"] == [
        {"t": 0, "canvas_id": 0, "tray_id": 0},
        {"t": 1, "canvas_id": 0, "tray_id": 1}]


def test_start_print_refuses_an_ambiguous_canvas_mapping_instead_of_using_no_map(printer, monkeypatch):
    meta = {"filament_colour": "#000000", "filament_type": "PLA"}
    ok, sent = _auto_start(printer, monkeypatch, meta, [
        (0, 1, "PLA", "#000000"), (1, 1, "PLA", "#101010")])
    assert ok is False and sent == []
    assert "Canvas slot" in printer.driver.start_error and "Print dialog" in printer.driver.start_error


def test_start_print_refuses_when_no_loaded_slot_matches_the_file(printer, monkeypatch):
    meta = {"filament_colour": "#d3efff", "filament_type": "PETG"}
    ok, sent = _auto_start(printer, monkeypatch, meta, [
        (0, 1, "PLA", "#F6F6F6"), (1, 1, "PLA", "#000000")])
    assert ok is False and sent == []
    assert "Canvas slot" in printer.driver.start_error


def test_start_print_maps_a_file_without_metadata_to_the_only_loaded_slot(printer, monkeypatch):
    ok, sent = _auto_start(printer, monkeypatch, {}, [(2, 1, "PETG", "#D3EFFF")])
    assert ok is True
    assert sent[0][1]["config"]["slot_map"] == [{"t": 0, "canvas_id": 0, "tray_id": 2}]


def test_start_print_without_a_loaded_canvas_keeps_no_slot_map(printer, monkeypatch):
    ok, sent = _auto_start(printer, monkeypatch, {"filament_colour": "#ffffff", "filament_type": "PLA"}, [
        (0, 0, "PLA", "#F6F6F6"), (1, 0, "PLA", "#000000")])
    assert ok is True
    assert "slot_map" not in sent[0][1]["config"]


def test_an_explicit_slot_map_still_wins_over_the_default(printer, monkeypatch):
    meta = {"filament_colour": "#d3efff", "filament_type": "PETG"}
    explicit = [{"t": 0, "canvas_id": 0, "tray_id": 0}]
    ok, sent = _auto_start(printer, monkeypatch, meta, [
        (0, 1, "PLA", "#F6F6F6"), (2, 1, "PETG", "#D3EFFF")],
        opts={"slot_map": explicit})
    assert ok is True
    assert sent[0][1]["config"]["slot_map"] == explicit


@pytest.mark.parametrize("leveling", [True, False])
def test_start_print_leveling_sets_both_firmware_flags(printer, monkeypatch, leveling):
    # Sliced files carry their own BED_MESH_CALIBRATE, which the firmware only
    # runs when printer_check is set; bedlevel_force alone is ignored for them.
    sent = []

    async def fake_send(cmd, data=None):
        sent.append((cmd, data))
        return True
    monkeypatch.setattr(printer, "send_cmd", fake_send)
    _run(printer.start_print_file("a.gcode", print_opts={"leveling": leveling}))
    cfg = sent[0][1]["config"]
    assert cfg["bedlevel_force"] is leveling
    assert cfg["printer_check"] is leveling


def test_fan_speeds_are_reported_as_percent(cc2_mod):
    _fan_percents = cc2_mod._fan_percents
    assert _fan_percents({"fan": {"speed": 255}, "aux_fan": {"speed": 0.5}, "box_fan": {"speed": 0}}) == \
        {"part": 100, "aux": 50, "chamber": 0}
    assert _fan_percents({"fan": {"speed": 128}, "box_fan": {}}) == {"part": 50}


def test_filament_estimate_never_goes_back_when_time_left_is_raised(printer):
    # #62: CC2 sends no filament figure; Spooler estimates it from the share of
    # time done. When the printer raised its time-left estimate the figure fell
    # (71503 -> 59153 mm) and was read as a counter reset, nearly doubling the
    # deduction.
    printer.driver._expected_filament_g = 100.0
    printer.driver._prev_state_str = "printing"
    printer.driver._cc2_state["machine_status"] = {"sub_status": 0}

    def at(duration, remaining):
        printer.driver._cc2_state["print_status"] = {"state": "printing", "print_duration": duration,
                                              "remaining_time_sec": remaining}
        _apply(printer)
        return printer.status["PrintInfo"]["TotalExtrusion"]

    before = at(6000, 4000)                         # 60 % of the time
    assert at(6060, 6000) == before                 # time left raised: 50 %, the figure holds
    assert at(9000, 3000) > before                  # 75 %: it climbs again


def _meta_reply(method: int, filename: str | None = None, **fields) -> _FakeMessage:
    result = {"id": 1, "method": method, "error_code": 0}
    if filename is not None:
        result["filename"] = filename
    result.update(fields)
    return _FakeMessage("elegoo/SN123/cli1/api_response", {"id": 1, "method": method, "result": result})


def _meta_frame(printer, state, duration=0, remaining=0, filename="a.gcode"):
    printer.driver._cc2_state["print_status"] = {
        "state": state, "print_duration": duration, "remaining_time_sec": remaining,
        "filename": filename,
    }
    printer.driver._cc2_state["machine_status"] = {
        "status": 2 if state == "printing" else 1, "sub_status": 0,
    }
    _apply(printer)


@pytest.mark.asyncio
async def test_reprinting_the_same_file_requests_and_uses_its_metadata_again(printer, monkeypatch):
    import asyncio
    sent = []

    async def send(cmd, data=None):
        sent.append((cmd, data))
        return True
    monkeypatch.setattr(printer, "send_cmd", send)
    d = printer.driver

    _meta_frame(printer, "printing", 600, 400)
    d.reset_per_print_extrusion()       # base print-start hook
    await asyncio.sleep(0)
    assert [c for c, _ in sent] == [1046]
    await d._handle_mqtt_message(_meta_reply(1046, "a.gcode", total_filament_used=100.0,
                                             print_time=1000, layer=100))
    assert (d._expected_filament_g, d._expected_print_time_s, d._expected_total_layer) == (100.0, 1000, 100)

    _meta_frame(printer, "complete", 600, 0)
    _meta_frame(printer, "", 0, 0)
    sent.clear()

    _meta_frame(printer, "printing", 600, 400)   # reprint the same file
    assert d._expected_total_layer == 0
    d.reset_per_print_extrusion()
    await asyncio.sleep(0)
    assert [c for c, _ in sent] == [1046], "the reprint must request its metadata again"
    await d._handle_mqtt_message(_meta_reply(1046, "a.gcode", total_filament_used=100.0,
                                             print_time=1000, layer=100))
    assert (d._expected_filament_g, d._expected_print_time_s, d._expected_total_layer) == (100.0, 1000, 100)


@pytest.mark.asyncio
async def test_a_1046_for_another_file_does_not_change_a_running_prints_expectations(printer):
    d = printer.driver
    d._current_filename = "a.gcode"
    d._meta_fetch_filename = "a.gcode"
    d._expected_filament_g, d._expected_print_time_s, d._expected_total_layer = 100.0, 1000, 100

    await d._handle_mqtt_message(_meta_reply(1046, "b.gcode", total_filament_used=9.0,
                                             print_time=90, layer=9))
    assert (d._expected_filament_g, d._expected_print_time_s, d._expected_total_layer) == (100.0, 1000, 100)

    _meta_frame(printer, "complete", 600, 0)
    _meta_frame(printer, "printing", 600, 400, filename="b.gcode")   # next print started
    await d._handle_mqtt_message(_meta_reply(1046, "a.gcode", total_filament_used=50.0,
                                             print_time=500, layer=50))
    assert (d._expected_filament_g, d._expected_print_time_s) == (0.0, 0)


@pytest.mark.asyncio
async def test_file_info_only_uses_its_own_1046_response(printer, monkeypatch):
    import asyncio
    sent = []

    async def send(cmd, data=None):
        sent.append((cmd, data))
        return True
    monkeypatch.setattr(printer, "send_cmd", send)
    shown = []

    async def file_info(data):
        shown.append(data)
    monkeypatch.setattr(printer.driver.host, "file_info", file_info)
    d = printer.driver
    task = asyncio.create_task(d.fetch_file_info("wanted.gcode"))
    await asyncio.sleep(0)
    assert [c for c, _ in sent] == [1045, 1046]

    await d._handle_mqtt_message(_meta_reply(1046, "other.gcode", total_filament_used=9.0,
                                             print_time=90, layer=9))
    await d._handle_mqtt_message(_meta_reply(1045, thumbnail="thumb"))
    await asyncio.sleep(0)
    assert not task.done(), "the foreign 1046 must not resolve wanted.gcode's request"

    await d._handle_mqtt_message(_meta_reply(1046, "wanted.gcode", total_filament_used=12.0,
                                             print_time=120, layer=12))
    await task
    assert shown == [{
        "filename": "wanted.gcode", "thumbnail_b64": "thumb",
        "print_time": 120, "layers": 12, "filament_g": 12.0, "color_map": None,
    }]


def _merge_frame(printer, ps=None, ms=None):
    """Emulate one MQTT frame the way _handle_message does: deep-merge the
    frame's dicts into the accumulated state, then apply. Tests must not
    replace the dicts — a partial frame leaves the other keys in place."""
    if ps is not None:
        printer.driver._cc2_state.setdefault("print_status", {}).update(ps)
    if ms is not None:
        printer.driver._cc2_state.setdefault("machine_status", {}).update(ms)
    _apply(printer)
    return printer.status["PrintInfo"]["Status"]


def test_terminal_state_wins_over_a_transient_sub_status(printer):
    # If a transient sub_status (2501 pausing / 2503 stopping) lingers in the
    # accumulated state when the completion frame arrives, it must not mask
    # the terminal state: a completed print would otherwise show as pausing.
    assert _merge_frame(printer, ps={"state": "printing", "print_duration": 1700,
                                     "remaining_time_sec": 180},
                        ms={"status": 2, "sub_status": 2075}) == 3
    printer.driver._cc2_state["machine_status"]["sub_status"] = 2501   # a pausing transient lingers
    assert _merge_frame(printer, ps={"state": "complete", "print_duration": 1784,
                                     "remaining_time_sec": 0,
                                     "total_duration": 1859},
                        ms={"status": 1}) == 9
    assert printer.status["PrintInfo"]["PrintTime"] == 1784     # duration kept


def test_end_burst_completes_then_the_idle_reset_is_plain_idle(printer):
    # The captured burst (one second, four partial frames): sub_status 2077
    # (task saved as completed, per the firmware's update_base_status) →
    # a reset frame (durations zeroed, state key absent) → top-level idle →
    # state "complete" → then "" idle frames (the printer's own idle value;
    # a stopped print reaches it the same way).
    assert _merge_frame(printer, ps={"state": "printing", "print_duration": 1700,
                                     "remaining_time_sec": 180},
                        ms={"status": 2, "sub_status": 2075}) == 3
    assert _merge_frame(printer, ms={"sub_status": 2077}) == 3          # state still "printing"
    assert _merge_frame(printer, ps={"print_duration": 0, "remaining_time_sec": 0,
                                     "current_layer": 0}) == 3         # the printer's own reset
    assert _merge_frame(printer, ms={"status": 1, "sub_status": 0}) == 3
    assert _merge_frame(printer, ps={"state": "complete", "print_duration": 1784,
                                     "remaining_time_sec": 0,
                                     "current_layer": 10}) == 9        # the completion frame
    assert _merge_frame(printer, ps={"state": "", "print_duration": 1784,
                                     "remaining_time_sec": 0},
                        ms={"status": 1, "sub_status": 0}) == 0        # idle; 9→0 is a no-op


def test_empty_state_before_any_extrusion_is_plain_idle(printer):
    # A fresh connect (Spooler restarted, printer idle) also reports state "":
    # without a print having run, that must stay idle — not complete.
    assert _merge_frame(printer, ps={"state": "", "print_duration": 0,
                                     "remaining_time_sec": 0},
                        ms={"status": 1, "sub_status": 0}) == 0
# ── Pre-heat-aborted start must not debit the previous print's filament ──────

@pytest.mark.asyncio
async def test_preheat_aborted_start_does_not_debit_the_previous_print(printer, monkeypatch):
    """Regression: a start whose pre-heat phase is cancelled before extrusion
    classifies as a print start (machine_status 2 with a preheating sub_status
    while print_status.state stays "" gives status code 15, which is active).
    The fresh accounting then picks up the CC2 adapter's _last_active_filament_mm
    — the PREVIOUS print's leftover figure, whose reset only fires on a
    state:"printing" transition the pre-heat window never reaches — and the
    cancelled end debits that stale figure to the print's spool."""
    import persistence
    import printers.base as base_mod
    monkeypatch.setattr(base_mod, "get_spool_density", lambda printer_id: 1.24)

    def frame(ps, ms):
        printer.driver._cc2_state["print_status"] = ps
        printer.driver._cc2_state["machine_status"] = ms
        _apply(printer)

    # Print A: a real print, method-1046 metadata arrives so the time-share
    # estimate is live, and it accumulates a figure.
    printer.driver._current_filename = "a.gcode"
    frame({"state": "printing", "print_duration": 600, "remaining_time_sec": 400},
          {"status": 2, "sub_status": 0})
    await printer._check_print_transition()          # start: fresh accounting
    printer.driver._expected_filament_g = 100.0             # metadata arrives mid-print
    frame({"state": "printing", "print_duration": 900, "remaining_time_sec": 100},
          {"status": 2, "sub_status": 0})
    await printer._check_print_transition()          # 90 %: the snapshot fills
    assert printer.driver._last_active_filament_mm > 0

    # Print A is cancelled before finishing.
    frame({"state": "", "print_duration": 0, "remaining_time_sec": 0},
          {"status": 1, "sub_status": 0})
    await printer._check_print_transition()
    history = persistence.load_history()
    assert len(history) == 1                         # only print A so far

    # Print B: pre-heat only. print_status.state stays "" the whole time —
    # no state:"printing" transition, so no counter reset happens — and the
    # pre-heat is cancelled before anything is extruded.
    printer.driver._current_filename = "b.gcode"
    frame({"state": "", "print_duration": 0, "remaining_time_sec": 900},
          {"status": 2, "sub_status": 1045})         # heating nozzle
    await printer._check_print_transition()          # classified as a print start
    frame({"state": "", "print_duration": 0, "remaining_time_sec": 890},
          {"status": 2, "sub_status": 1045})
    await printer._check_print_transition()          # accounting sees the stale figure
    frame({"state": "", "print_duration": 0, "remaining_time_sec": 0},
          {"status": 1, "sub_status": 0})            # pre-heat cancelled
    await printer._check_print_transition()

    phantom = [e for e in persistence.load_history() if e["filename"] == "b.gcode"]
    assert len(phantom) == 1, "the cancelled pre-heat must not write a second history entry twice or not at all"
    assert phantom[0]["filament_mm"] == 0.0, \
        f"nothing was extruded, but the entry debits {phantom[0]['filament_mm']} mm — the previous print's figure"
    assert phantom[0]["end_state"] == "cancelled"


async def test_cc2_outage_lines_log_once_while_the_printer_is_off(cc2_mod, monkeypatch, capsys):
    """Two failed connect() calls must log the outage lines once, not per
    attempt — the socket layer is stubbed (a refused loopback is not
    guaranteed on this host), the connect path's logging is real."""

    class _Refusing:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            raise ConnectionRefusedError("Connection refused (stub broker)")

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(cc2_mod.aiomqtt, "Client", _Refusing)
    p = make_printer("cc2", "p1", "127.0.0.1", "Bench")
    p.connected = False
    await p.connect()
    await p.connect()
    out = capsys.readouterr().out
    assert out.count("Connecting via MQTT") == 1, out
    assert out.count("MQTT failed") == 1, out
    assert p.to_dict()["offline_reason"] == "refused" and p.to_dict()["offline_since"] is not None


def test_a_large_time_left_revision_is_logged_with_its_layer(printer, caplog):
    """A printer revising its estimate by minutes looks like a UI bug; log it
    where it happens instead of guessing later."""
    import logging

    caplog.set_level(logging.INFO)
    printer.driver._cc2_state["print_status"] = {"state": "printing", "remaining_time_sec": 60,
                                          "current_layer": 301, "print_duration": 9000}
    _apply(printer)
    assert "jumped" not in caplog.text

    printer.driver._cc2_state["print_status"] = {"state": "printing", "remaining_time_sec": 1320,
                                          "current_layer": 306, "print_duration": 9500}
    _apply(printer)
    assert "time-left estimate jumped 60 s -> 1320 s" in caplog.text
    assert "at layer 306" in caplog.text


def test_small_time_left_changes_stay_quiet(printer, caplog):
    import logging

    caplog.set_level(logging.INFO)
    for remaining in (900, 870, 800, 760):
        printer._note_remaining_estimate(remaining)
    assert "jumped" not in caplog.text


# ── reading a file back to learn its pauses and layer times (#156) ───────────

GCODE = (b"; HEADER_BLOCK_START\n; estimated printing time (normal mode) = 10m 0s\n; HEADER_BLOCK_END\n"
         b";LAYER_CHANGE\n;LAYER:0\nG1 X1\n;LAYER:1\nM600\nG1 X2\n;LAYER:2\nG1 X3\n")


@pytest.fixture
def fetches(cc2_mod, monkeypatch):
    calls = []

    def fake(host, port, filename, token, dest, **kw):
        calls.append((host, port, filename, token))
        dest.write_bytes(GCODE)
        return len(GCODE)
    monkeypatch.setattr(cc2_mod, "get_file_from_cc2", fake)
    return calls


def idle(p):
    p.driver._cc2_state["machine_status"] = {"status": 1, "sub_status": 0}


@pytest.mark.asyncio
async def test_a_file_spooler_never_saw_is_read_back_and_its_pauses_learned(printer, fetches):
    import gcode
    idle(printer)
    printer.access_code = "9999"
    printer.sync_driver_config()
    assert gcode.cached_meta("plate.gcode") == {}
    assert await printer.learn_file("plate.gcode")
    assert fetches == [("10.0.0.5", 80, "plate.gcode", "9999")]
    assert len(gcode.cached_meta("plate.gcode")["pauses"]) == 1


@pytest.mark.asyncio
async def test_a_busy_printer_or_a_known_file_is_left_alone(printer, fetches):
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 0}
    assert not await printer.learn_file("plate.gcode")
    idle(printer)
    assert await printer.learn_file("plate.gcode")
    assert not await printer.learn_file("plate.gcode")             # known now
    assert len(fetches) == 1


@pytest.mark.asyncio
async def test_a_failed_read_is_not_retried_at_once(printer, cc2_mod, monkeypatch):
    import uploads
    calls = []

    def silent(*a, **kw):
        calls.append(1)
        raise uploads.UploadError("The printer did not answer")
    monkeypatch.setattr(cc2_mod, "get_file_from_cc2", silent)
    idle(printer)
    assert not await printer.learn_file("plate.gcode")
    assert not await printer.learn_file("plate.gcode")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_a_start_waits_for_a_read_in_progress(printer, cc2_mod, monkeypatch):
    import threading
    release, entered, order = threading.Event(), threading.Event(), []

    def slow(host, port, filename, token, dest, **kw):
        entered.set()
        release.wait(5)
        order.append("read done")
        dest.write_bytes(GCODE)
        return len(GCODE)
    monkeypatch.setattr(cc2_mod, "get_file_from_cc2", slow)

    async def send(cmd, data=None):
        order.append(f"cmd {cmd}")
        return True
    printer.send_cmd = send
    idle(printer)
    learning = asyncio.create_task(printer.learn_file("plate.gcode"))
    await _wait_until(entered.is_set)
    starting = asyncio.create_task(printer.start_print_file("plate.gcode"))
    await asyncio.sleep(0)
    assert order == []                                   # the start is held back
    release.set()
    await learning
    await starting
    assert order == ["read done", "cmd 1020"]


@pytest.mark.asyncio
async def test_a_file_printed_straight_from_the_slicer_is_read_back_once_the_printer_is_idle(printer, fetches):
    import gcode
    printer.driver._cc2_state["print_status"] = {"state": "printing", "filename": "plate.gcode"}
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 0}
    _apply(printer)
    await _await_read_back(printer)
    assert fetches == []                                   # busy: not now

    printer.driver._cc2_state["print_status"] = {"state": "complete", "filename": "plate.gcode"}
    _apply(printer)
    await _await_read_back(printer)
    assert fetches == []                                   # still not idle

    idle(printer)
    _apply(printer)
    await _await_read_back(printer)
    assert [f[2] for f in fetches] == ["plate.gcode"]
    assert gcode.cached_meta("plate.gcode")["pauses"]
    _apply(printer)
    await _await_read_back(printer)
    assert len(fetches) == 1                               # once


def test_asking_for_a_file_s_details_also_reads_it_back(printer, monkeypatch):
    import asyncio

    import printer_actions
    called = []

    async def info(name):
        called.append(("info", name))

    async def learn(name):
        called.append(("learn", name))
        return True
    printer.fetch_file_info, printer.learn_file = info, learn

    async def go():
        printer_actions.get_file_info(printer, "plate.gcode")
        await asyncio.sleep(0.01)
    asyncio.run(go())
    assert sorted(called) == [("info", "plate.gcode"), ("learn", "plate.gcode")]


@pytest.mark.asyncio
async def test_a_read_that_waited_behind_a_start_does_not_ask_a_busy_printer(printer, fetches):
    import asyncio
    idle(printer)

    async def send(cmd, data=None):
        printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 0}   # printing now
        return True
    printer.send_cmd = send
    async with printer.driver._read_lock:                       # a start holds the printer
        learning = asyncio.create_task(printer.learn_file("other.gcode"))
        await asyncio.sleep(0)
        await printer.driver._start_print_file("plate.gcode")
    assert not await learning
    assert fetches == []
    assert "other.gcode" not in printer.driver._read_failed      # not a failure: tried again later


@pytest.mark.asyncio
async def test_a_file_that_cannot_be_parsed_is_logged_and_not_retried_at_once(printer, fetches, monkeypatch, caplog):
    import gcode

    def broken(*a, **kw):
        raise ValueError("odd file")
    monkeypatch.setattr(gcode, "meta_for_file", broken)
    idle(printer)
    assert not await printer.learn_file("plate.gcode")
    assert not await printer.learn_file("plate.gcode")
    assert len(fetches) == 1
    assert "odd file" in caplog.text


@pytest.mark.asyncio
async def test_what_was_read_back_is_used_at_once_not_after_a_minute(printer, fetches):
    import gcode
    idle(printer)
    assert printer._file_meta("plate.gcode") == {}          # remembered as unknown
    assert await printer.learn_file("plate.gcode")
    assert printer._file_meta("plate.gcode") == gcode.cached_meta("plate.gcode") != {}


@pytest.mark.asyncio
async def test_the_print_that_just_ended_gets_the_slicer_estimate_once_read_back(printer, fetches):
    import persistence
    persistence.append_history({"id": "h-old", "printer_id": printer.id, "filename": "plate.gcode",
                                "estimated_time_s": None})
    persistence.append_history({"id": "h-other", "printer_id": "elsewhere", "filename": "plate.gcode",
                                "estimated_time_s": None})
    persistence.append_history({"id": "h1", "printer_id": printer.id, "filename": "plate.gcode",
                                "estimated_time_s": None})
    idle(printer)
    assert await printer.learn_file("plate.gcode")
    assert persistence.get_history_entry("h1")["estimated_time_s"] == 600
    assert persistence.get_history_entry("h-other")["estimated_time_s"] is None
    assert persistence.get_history_entry("h-old")["estimated_time_s"] is None   # only the latest


@pytest.mark.asyncio
async def test_a_start_of_a_file_spooler_never_saw_reads_it_first(printer, fetches):
    import gcode
    sent = []

    async def send(cmd, data=None):
        sent.append(cmd)
        return True
    printer.send_cmd = send
    idle(printer)
    assert await printer.start_print_file("queued.gcode")
    assert [f[2] for f in fetches] == ["queued.gcode"]
    assert gcode.cached_meta("queued.gcode")["pauses"]
    assert sent == [1020]


@pytest.mark.asyncio
async def test_an_upload_waits_for_a_read_in_progress(printer, cc2_mod, monkeypatch, tmp_path):
    import asyncio
    order = []
    monkeypatch.setattr(cc2_mod, "put_file_chunked", lambda *a, **kw: order.append("upload") or {})
    src = tmp_path / "a.gcode"
    src.write_bytes(GCODE)
    async with printer.driver._read_lock:
        up = asyncio.create_task(printer.upload_file(src, "a.gcode"))
        await asyncio.sleep(0)
        order.append("read done")
    await up
    assert order == ["read done", "upload"]


TIMED = (b"; HEADER_BLOCK_START\n; estimated printing time (normal mode) = 3m 0s\n; HEADER_BLOCK_END\n"
         b";LAYER_CHANGE\n;Z:0.2\nM73 P0 R3\nG1 X1\n;LAYER_CHANGE\n;Z:0.4\nM73 P33 R2\nM600\nG1 X2\n"
         b";LAYER_CHANGE\n;Z:0.6\nM73 P66 R1\nG1 X3\nM73 P100 R0\n")


@pytest.mark.asyncio
async def test_a_file_read_back_is_known_exactly_as_its_uploaded_copy(printer, cc2_mod, monkeypatch, tmp_path):
    import gcode
    import uploads

    def fake(host, port, filename, token, dest, **kw):
        dest.write_bytes(TIMED)
        return len(TIMED)
    monkeypatch.setattr(cc2_mod, "get_file_from_cc2", fake)
    idle(printer)
    assert await printer.learn_file("fetched.gcode")
    copy = tmp_path / "uploaded.gcode"
    copy.write_bytes(TIMED)
    uploads.on_file_uploaded(printer.id, copy, "uploaded.gcode")
    fetched, uploaded = gcode.cached_meta("fetched.gcode"), gcode.cached_meta("uploaded.gcode")
    assert fetched["pauses"] and fetched["time_map"]
    assert {k: fetched.get(k) for k in ("pauses", "time_map", "estimated_time")} == \
           {k: uploaded.get(k) for k in ("pauses", "time_map", "estimated_time")}


# ── reading new files before they are printed (#379) ─────────────────────────
# The CC2 does not announce a file the slicer sends straight to it, but its file
# list (method 1044) shows it, newest first, with a create_time. Recorded on a
# real CC2, firmware 02.02.00.03 (community build), 2026-12-28.

class FakeFiles:
    """The printer's own storage: answers a file list request as the CC2 does."""

    def __init__(self, printer):
        self.printer = printer
        self.files: list[dict] = []
        self.asked = 0
        printer.send_cmd = self._send

    def add(self, name, created, size=11600):
        self.files.append({"filename": name, "size": size, "create_time": created, "type": "file",
                           "color_map": [], "last_print_time": 0, "layer": 0, "print_time": 0,
                           "total_filament_used": 0.0, "total_print_times": 0})

    def remove(self, name):
        self.files = [f for f in self.files if f["filename"] != name]

    async def _send(self, method, params=None):
        if method == 1044:
            self.asked += 1
            page = sorted(self.files, key=lambda f: -f["create_time"])[:params["limit"]]
            await self.printer.driver._handle_mqtt_message(_FakeMessage(
                "elegoo/SN123/cli1/api_response",
                {"id": 1, "method": 1044, "result": {
                    "error_code": 0, "offset": 0, "total": len(self.files), "file_list": page}}))
        return True


@pytest.fixture
def storage(printer):
    idle(printer)
    return FakeFiles(printer)


@pytest.fixture
def turn_on(cc2_plugin):
    def go(**values):
        cc2_plugin.patch_settings(CC2_PLUGIN_ID, {"read_new_files": True, **values})
    return go


async def check(printer):
    await printer.driver.check_new_files()
    await _await_read_back(printer)


async def test_a_new_file_on_an_idle_printer_is_known_before_it_is_printed(
        printer, storage, fetches, turn_on):
    import gcode
    turn_on()
    storage.add("old.gcode", 100)
    await check(printer)
    assert fetches == []                       # there before the feature was on
    storage.add("plate.gcode", 200)
    await check(printer)
    assert [f[2] for f in fetches] == ["plate.gcode"]
    assert gcode.cached_meta("plate.gcode")["pauses"]
    await check(printer)
    assert len(fetches) == 1


async def test_nothing_is_asked_or_read_unless_the_setting_is_on(printer, storage, fetches):
    storage.add("old.gcode", 100)
    await check(printer)
    storage.add("plate.gcode", 200)
    await check(printer)
    assert storage.asked == 0 and fetches == []


async def test_turning_the_setting_on_again_leaves_the_files_already_there(
        printer, storage, fetches, turn_on):
    turn_on()
    await check(printer)
    turn_on(read_new_files=False)
    await check(printer)
    storage.add("while-off.gcode", 200)
    turn_on()
    await check(printer)
    assert fetches == []


async def test_a_busy_printer_is_not_asked_and_the_file_is_read_once_it_is_idle(
        printer, storage, fetches, turn_on):
    turn_on()
    await check(printer)
    storage.add("plate.gcode", 200)
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 0}
    await check(printer)
    assert storage.asked == 1 and fetches == []
    idle(printer)
    await check(printer)
    assert [f[2] for f in fetches] == ["plate.gcode"]


async def test_new_files_are_read_one_by_one_and_the_rest_wait_for_an_idle_printer(
        printer, storage, cc2_mod, monkeypatch, turn_on):
    """The printer reports a file transfer (status 11) after a read until its next status.
    Seen on a real CC2, firmware 02.02.00.03 (community build)."""
    read = []

    def send_file(host, port, filename, token, dest, **kw):
        read.append(filename)
        printer.driver._cc2_state["machine_status"] = {"status": 11, "sub_status": 3000}
        dest.write_bytes(b";LAYER:0\nM600\nG1 X1\n")
        return 1
    monkeypatch.setattr(cc2_mod, "get_file_from_cc2", send_file)
    turn_on()
    await check(printer)
    storage.add("a.gcode", 200)
    storage.add("b.gcode", 201)
    await check(printer)
    assert len(read) == 1
    idle(printer)
    await check(printer)
    assert sorted(read) == ["a.gcode", "b.gcode"]


async def test_a_file_over_the_size_limit_is_left_alone(printer, storage, fetches, turn_on):
    turn_on(read_new_files_max_mb=1)
    await check(printer)
    storage.add("huge.gcode", 200, size=1024 * 1024 + 1)
    storage.add("small.gcode", 201, size=1024 * 1024)
    await check(printer)
    assert [f[2] for f in fetches] == ["small.gcode"]


async def test_an_old_file_that_moves_up_into_the_first_page_is_not_new(
        printer, storage, fetches, turn_on):
    turn_on()
    for i in range(60):
        storage.add(f"old{i}.gcode", 100 + i)
    await check(printer)
    storage.remove("old59.gcode")
    await check(printer)
    assert fetches == []
    storage.add("plate.gcode", 500)
    await check(printer)
    assert [f[2] for f in fetches] == ["plate.gcode"]


async def test_a_new_file_shown_first_in_the_browser_s_file_list_is_also_read(
        printer, storage, fetches, turn_on, monkeypatch):
    turn_on()
    await check(printer)
    storage.add("plate.gcode", 200)
    shown = []

    async def file_list(files, error=None):
        shown.append([f["name"] for f in files])
    monkeypatch.setattr(printer.driver.host, "file_list", file_list)
    assert await printer.request_file_list()
    await _await_read_back(printer)
    assert shown == [["plate.gcode"]]
    assert [f[2] for f in fetches] == ["plate.gcode"]


async def test_a_background_check_does_not_send_a_file_list_to_the_browsers(
        printer, storage, turn_on, monkeypatch):
    shown = []

    async def file_list(files, error=None):
        shown.append(files)
    monkeypatch.setattr(printer.driver.host, "file_list", file_list)
    turn_on()
    storage.add("plate.gcode", 200)
    await check(printer)
    assert storage.asked == 1 and shown == []


async def test_odd_entries_in_the_file_list_are_skipped(printer, storage, fetches, turn_on):
    turn_on()
    await check(printer)
    for entry in ({"filename": None, "size": 1, "create_time": 1}, {"filename": ["x"], "create_time": 2},
                  {"filename": "folder", "type": "dir", "size": 0, "create_time": 3}):
        storage.files.append(entry)
    storage.add("plate.gcode", 4)
    await check(printer)
    assert [f[2] for f in fetches] == ["plate.gcode"]


@pytest.mark.parametrize("size", [None, "?", "11600", -1, float("nan"), True])
async def test_a_new_file_without_a_usable_size_is_left_alone(printer, storage, fetches, turn_on, size):
    """The size limit can't be checked for it."""
    turn_on()
    await check(printer)
    storage.add("unknown.gcode", 200, size=size)
    storage.add("plate.gcode", 201)
    await check(printer)
    assert [f[2] for f in fetches] == ["plate.gcode"]


def _file_list_reply(file_list) -> _FakeMessage:
    return _FakeMessage("elegoo/SN123/cli1/api_response", {
        "id": 1, "method": 1044, "result": {"error_code": 0, "file_list": file_list}})


@pytest.mark.parametrize("odd", [{"filename": "x.gcode"}, "x.gcode", 7, {}, "", 0, False])
async def test_an_answer_that_is_not_a_list_does_not_make_the_old_files_new(
        printer, storage, fetches, turn_on, odd):
    turn_on()
    storage.add("old.gcode", 100)
    await check(printer)
    await printer.driver._handle_mqtt_message(_file_list_reply(odd))
    await check(printer)
    assert fetches == []


@pytest.mark.parametrize("odd, shown", [
    *((odd, [([], "The printer sent a file list Spooler could not read.")])
      for odd in ({"filename": "x.gcode"}, "x.gcode", 7, {}, "", 0, False)),
    (None, [([], None)]),
    (["x.gcode", {"filename": "plate.gcode"}], [(["plate.gcode"], None)]),
])
async def test_a_browser_gets_an_answer_to_an_odd_file_list(printer, monkeypatch, odd, shown):
    got = []

    async def file_list(files, error=None):
        got.append(([f["name"] for f in files], error))

    async def send(method, params=None):
        await printer.driver._handle_mqtt_message(_file_list_reply(odd))
        return True
    monkeypatch.setattr(printer.driver.host, "file_list", file_list)
    printer.send_cmd = send
    await printer.request_file_list()
    assert got == shown


async def test_a_broken_settings_file_does_not_stop_the_status_poller(
        printer, storage, caplog, monkeypatch):
    class Broken:
        def get(self, key):
            raise OSError("disk full")
    monkeypatch.setattr(printer.driver, "settings", Broken())
    await check(printer)
    assert storage.asked == 0 and "disk full" in caplog.text


@pytest.fixture
def flaky(cc2_mod, monkeypatch):
    """Reads that fail for the names in `broken`; returns (names asked for, broken)."""
    read, broken = [], set()

    def fake(host, port, filename, token, dest, **kw):
        read.append(filename)
        if filename in broken:
            raise OSError("connection reset")
        dest.write_bytes(GCODE)
        return len(GCODE)
    monkeypatch.setattr(cc2_mod, "get_file_from_cc2", fake)
    return read, broken


def later(monkeypatch, cc2_mod, seconds):
    now = time.time() + seconds
    monkeypatch.setattr(cc2_mod.time, "time", lambda: now)


async def test_a_new_file_that_could_not_be_read_is_tried_again_after_the_cooldown(
        printer, storage, flaky, turn_on, cc2_mod, monkeypatch):
    read, broken = flaky
    turn_on()
    await check(printer)
    broken.add("plate.gcode")
    storage.add("plate.gcode", 200)
    storage.add("other.gcode", 201)
    await check(printer)
    assert sorted(read) == ["other.gcode", "plate.gcode"]      # one failure does not hold up the rest
    await check(printer)
    assert read.count("plate.gcode") == 1                      # not at once
    broken.clear()
    later(monkeypatch, cc2_mod, printer.driver.READ_RETRY_S + 1)
    await check(printer)
    await check(printer)
    assert read.count("plate.gcode") == 2 and len(read) == 3


async def test_a_restart_does_not_shorten_the_cooldown_or_forget_the_file(
        printer, storage, flaky, turn_on, cc2_plugin, cc2_mod, monkeypatch):
    read, broken = flaky
    turn_on()
    await check(printer)
    broken.add("plate.gcode")
    storage.add("plate.gcode", 200)
    await check(printer)
    again = restarted(cc2_plugin)
    FakeFiles(again).files = storage.files
    await check(again)
    assert read == ["plate.gcode"]
    later(monkeypatch, cc2_mod, printer.driver.READ_RETRY_S + 1)
    await check(again)
    assert read == ["plate.gcode"] * 2


async def test_a_file_that_failed_and_was_then_deleted_is_not_asked_for_again(
        printer, storage, flaky, turn_on, cc2_mod, monkeypatch):
    read, broken = flaky
    turn_on()
    await check(printer)
    broken.add("plate.gcode")
    storage.add("plate.gcode", 200)
    await check(printer)
    storage.remove("plate.gcode")
    later(monkeypatch, cc2_mod, printer.driver.READ_RETRY_S + 1)
    await check(printer)
    assert read == ["plate.gcode"]


async def test_turning_the_setting_off_stops_after_the_file_being_read(
        printer, storage, cc2_mod, monkeypatch, turn_on):
    read = []

    def turned_off_meanwhile(host, port, filename, token, dest, **kw):
        read.append(filename)
        turn_on(read_new_files=False)
        dest.write_bytes(GCODE)
        return len(GCODE)
    monkeypatch.setattr(cc2_mod, "get_file_from_cc2", turned_off_meanwhile)
    turn_on()
    await check(printer)
    for i in range(3):
        storage.add(f"new{i}.gcode", 200 + i)
    await check(printer)
    assert len(read) == 1
    await check(printer)
    assert len(read) == 1


async def test_turning_the_setting_off_while_a_read_waits_its_turn_stops_it(
        printer, storage, fetches, turn_on):
    turn_on()
    await check(printer)
    storage.add("plate.gcode", 200)
    async with printer.driver._read_lock:               # held up: an upload goes first
        await printer.driver.check_new_files()
        await asyncio.sleep(0.05)                       # the read is waiting for the lock now
        turn_on(read_new_files=False)
    await _await_read_back(printer)
    assert fetches == []


async def test_a_file_that_failed_before_the_print_is_read_after_it_without_waiting(
        printer, storage, flaky, turn_on):
    """Once per print, so the cooldown that keeps the background check from asking
    again and again is not needed."""
    import gcode
    read, broken = flaky
    turn_on()
    await check(printer)
    broken.add("plate.gcode")
    storage.add("plate.gcode", 200)
    await check(printer)
    assert read == ["plate.gcode"]
    broken.clear()
    printer.driver._cc2_state["print_status"] = {"state": "printing", "filename": "plate.gcode"}
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 0}
    _apply(printer)
    printer.driver._cc2_state["print_status"] = {"state": "complete", "filename": "plate.gcode"}
    idle(printer)
    _apply(printer)
    await _await_read_back(printer)
    assert read == ["plate.gcode"] * 2 and gcode.cached_meta("plate.gcode")["pauses"]
    await check(printer)
    assert len(read) == 2


async def test_a_file_read_just_before_a_restart_is_not_new_after_it(
        printer, storage, fetches, turn_on, cc2_plugin):
    import gcode
    turn_on()
    await check(printer)
    storage.add("plate.gcode", 200)
    await check(printer)
    assert len(fetches) == 1
    gcode.GCODE_META_FILE.unlink()                      # so only the stored list can tell
    again = restarted(cc2_plugin)
    FakeFiles(again).files = storage.files
    await check(again)
    assert len(fetches) == 1


async def test_a_read_that_ends_after_the_setting_went_off_does_not_store_the_list_again(
        printer, storage, cc2_mod, monkeypatch, turn_on):
    import threading
    started, finish = threading.Event(), threading.Event()

    def slow(host, port, filename, token, dest, **kw):
        started.set()
        assert finish.wait(5)
        dest.write_bytes(GCODE)
        return len(GCODE)
    monkeypatch.setattr(cc2_mod, "get_file_from_cc2", slow)
    turn_on()
    await check(printer)
    storage.add("plate.gcode", 200)
    await printer.driver.check_new_files()
    await asyncio.to_thread(started.wait, 5)
    turn_on(read_new_files=False)
    await printer.driver.check_new_files()
    finish.set()
    await _await_read_back(printer)
    assert printer.driver.host.storage.get("seen_files") is None


async def test_closing_the_driver_stops_reading_and_the_rest_is_read_after_reconnecting(
        printer, storage, fetches, turn_on):
    turn_on()
    await check(printer)
    storage.add("a.gcode", 200)
    storage.add("b.gcode", 201)
    async with printer.driver._read_lock:               # held up: the first read has not begun
        await printer.driver.check_new_files()
        await asyncio.sleep(0)
        await printer.driver.close()
    await asyncio.sleep(0)
    assert printer.driver._read_tasks == set() and fetches == []
    await check(printer)
    assert sorted(f[2] for f in fetches) == ["a.gcode", "b.gcode"]


async def test_a_whole_page_of_new_files_after_a_long_stop_is_read(
        printer, storage, fetches, turn_on, cc2_plugin):
    """None of the files seen before is on the first page any more."""
    turn_on()
    storage.add("old.gcode", 100)
    await check(printer)
    again = restarted(cc2_plugin)
    after = FakeFiles(again)
    after.files = storage.files
    for i in range(55):
        after.add(f"new{i}.gcode", 200 + i)
    await check(again)
    assert {f[2] for f in fetches} == {f"new{i}.gcode" for i in range(5, 55)}


async def test_a_whole_page_of_older_files_is_not_new(printer, storage, fetches, turn_on):
    """Every file on the page was deleted, and older ones moved up."""
    turn_on()
    for i in range(110):
        storage.add(f"f{i}.gcode", 100 + i)
    await check(printer)
    for i in range(60, 110):
        storage.remove(f"f{i}.gcode")
    await check(printer)
    assert fetches == []


@pytest.mark.parametrize("first", ["background", "browser"])
async def test_a_browser_and_a_background_check_share_one_file_list_request(
        printer, storage, turn_on, monkeypatch, first):
    """The answers don't say who asked, so only one request is on its way at a time."""
    shown, held = [], []

    async def file_list(files, error=None):
        shown.append(([f["name"] for f in files], error))
    monkeypatch.setattr(printer.driver.host, "file_list", file_list)
    answer = storage._send

    async def hold(method, params=None):
        held.append((method, params))
        return True
    printer.send_cmd = hold
    turn_on()
    storage.add("plate.gcode", 200)
    ask = {"background": printer.driver.check_new_files, "browser": printer.request_file_list}
    await ask[first]()
    await ask["browser" if first == "background" else "background"]()
    assert len(held) == 1
    await answer(*held[0])
    assert shown == [(["plate.gcode"], None)]
    assert printer.driver._seen_files
    await printer.request_file_list()                    # answered: the next one is sent again
    assert len(held) == 2


def restarted(cc2_plugin):
    """The same printer after a restart of Spooler: a new driver, the stored data kept."""
    p = make_printer("cc2", "pid1", "10.0.0.5", "Test CC2")
    p.connected = True
    p.driver._mqtt_serial, p.driver._mqtt_client_id = "SN123", "cli1"
    p.driver._mqtt_registered = True
    idle(p)
    return p


async def test_a_file_that_arrived_while_spooler_was_down_is_read_after_the_restart(
        printer, storage, fetches, turn_on, cc2_plugin):
    turn_on()
    storage.add("old.gcode", 100)
    await check(printer)
    again = restarted(cc2_plugin)
    after = FakeFiles(again)
    after.files = storage.files
    after.add("plate.gcode", 200)
    await check(again)
    assert [f[2] for f in fetches] == ["plate.gcode"]


async def test_a_new_file_not_read_before_a_restart_is_still_new_after_it(
        printer, storage, fetches, turn_on, cc2_plugin):
    turn_on()
    await check(printer)
    storage.add("plate.gcode", 200)
    async with printer.driver._read_lock:               # held up: a start or an upload goes first
        await printer.driver.check_new_files()
        for task in list(printer.driver._read_tasks):
            task.cancel()
    again = restarted(cc2_plugin)
    FakeFiles(again).files = storage.files
    await check(again)
    assert [f[2] for f in fetches] == ["plate.gcode"]


async def test_files_that_came_while_the_setting_was_off_are_not_new_after_a_restart(
        printer, storage, fetches, turn_on, cc2_plugin):
    turn_on()
    await check(printer)
    turn_on(read_new_files=False)
    storage.add("while-off.gcode", 200)
    again = restarted(cc2_plugin)
    after = FakeFiles(again)
    after.files = storage.files
    await check(again)
    turn_on()
    await check(again)
    assert fetches == []


# ── missing vs zero readings at the driver layer (#190) ─────────────────────

def test_apply_cc2_status_absent_source_values_are_null(printer):
    printer.driver._cc2_state["print_status"] = {"state": "printing"}
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    _apply(printer)
    pi = printer.status["PrintInfo"]
    assert pi["CurrentLayer"] is None and pi["TotalLayer"] is None
    assert pi["RemainTime"] is None
    assert printer.status["SpeedFactor"] is None
    assert printer.status["TempOfNozzle"] is None
    assert printer.status["TempTargetNozzle"] is None
    assert printer.status["TempOfHotbed"] is None
    assert printer.status["TempTargetHotbed"] is None
    assert printer.status["TempOfBox"] is None
    assert printer.status["FanSpeed"] == {}
    assert printer.status["PrintInfo"]["TotalExtrusion"] is None

    d = printer.to_dict()
    assert d["nozzle_temp"] is None and d["nozzle_target"] is None
    assert d["bed_temp"] is None and d["bed_target"] is None
    assert d["chamber_temp"] is None and d["chamber_target"] is None
    assert d["fan_part"] is None and d["fan_aux"] is None and d["fan_chamber"] is None
    assert d["layer"] is None and d["total_layer"] is None
    assert d["time_remaining"] is None and d["speed_factor"] is None
    assert d["filament_mm"] is None and d["filament_g"] is None
    assert d["control_available"] is True


def test_apply_cc2_status_explicit_zero_stays_zero(printer):
    printer.driver._cc2_state = {
        "print_status": {"state": "complete", "print_duration": 0, "remaining_time_sec": 0,
                         "current_layer": 0, "total_layer": 0},
        "machine_status": {"status": 2, "sub_status": 0},
        "extruder": {"temperature": 0, "target": 0},
        "heater_bed": {"temperature": 0, "target": 0},
        "ztemperature_sensor": {"temperature": 0},
        "fans": {"fan": {"speed": 0}, "aux_fan": {"speed": 0}, "box_fan": {"speed": 0}},
        "gcode_move": {"speed_factor": 0},
    }
    _apply(printer)
    pi = printer.status["PrintInfo"]
    assert pi["CurrentLayer"] == 0 and pi["TotalLayer"] == 0
    assert pi["PrintTime"] == 0 and pi["RemainTime"] == 0
    assert printer.status["TempOfNozzle"] == 0 and printer.status["TempTargetNozzle"] == 0
    assert printer.status["TempOfHotbed"] == 0 and printer.status["TempTargetHotbed"] == 0
    assert printer.status["TempOfBox"] == 0
    assert printer.status["SpeedFactor"] == 0
    assert printer.status["FanSpeed"] == {"part": 0, "aux": 0, "chamber": 0}

    d = printer.to_dict()
    assert (d["nozzle_temp"], d["nozzle_target"], d["bed_temp"], d["bed_target"],
            d["chamber_temp"]) == (0, 0, 0, 0, 0)
    assert (d["layer"], d["total_layer"], d["time_remaining"], d["time_elapsed"],
            d["speed_factor"]) == (0, 0, 0, 0, 0)
    assert (d["fan_part"], d["fan_aux"], d["fan_chamber"]) == (0, 0, 0)


def test_missing_remaining_time_falls_back_to_the_slicers_duration(printer):
    printer.driver._prev_state_str = "printing"
    printer.driver._expected_print_time_s = 100
    printer.driver._expected_filament_g = 100.0
    printer.driver._cc2_state["print_status"] = {
        "state": "printing", "print_duration": 50, "current_layer": 5,
    }
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    _apply(printer)
    pi = printer.status["PrintInfo"]
    assert pi["RemainTime"] == 50
    assert pi["TotalExtrusion"] == pytest.approx(
        100.0 * 10.0 / (math.pi * 0.0875 ** 2 * printer.filament_density) / 2)


def test_zero_remaining_time_while_printing_uses_the_slicer_estimate(printer):
    printer.driver._prev_state_str = "printing"
    printer.driver._expected_print_time_s = 100
    printer.driver._cc2_state["print_status"] = {
        "state": "printing", "print_duration": 50, "remaining_time_sec": 0,
    }
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    _apply(printer)
    assert printer.status["PrintInfo"]["RemainTime"] == 50


def test_zero_remaining_time_while_printing_is_null_without_an_estimate(printer):
    printer.driver._prev_state_str = "printing"
    printer.driver._cc2_state["print_status"] = {
        "state": "printing", "print_duration": 50, "remaining_time_sec": 0,
    }
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    _apply(printer)
    assert printer.status["PrintInfo"]["RemainTime"] is None


def test_idle_frame_clears_the_last_print_time(printer):
    printer.driver._cc2_state["print_status"] = {
        "state": "complete", "print_duration": 1784, "remaining_time_sec": 0,
    }
    printer.driver._cc2_state["machine_status"] = {"status": 1, "sub_status": 0}
    _apply(printer)
    assert printer.status["PrintInfo"]["Status"] == 9
    printer.driver._cc2_state["print_status"]["state"] = ""
    _apply(printer)
    assert printer.status["PrintInfo"]["Status"] == 0
    assert printer.status["PrintInfo"]["PrintTime"] == 0


def test_total_layer_explicit_zero_is_not_replaced_by_the_expected_count(printer):
    printer.driver._expected_total_layer = 666
    printer.driver._cc2_state["print_status"] = {"state": "printing", "current_layer": 0, "total_layer": 0}
    _apply(printer)
    assert printer.status["PrintInfo"]["TotalLayer"] == 0
# ── Startup frames must not finish a print that is still running ─────────────

@pytest.mark.asyncio
async def test_partial_startup_response_does_not_orphan_the_saved_running_print(printer):
    import ledger
    import persistence
    import printaccount
    from printaccount import PrintAccounting

    printer._last_print_status = None
    saved = PrintAccounting(current_spool=4, filename="g.gcode", started_at=100.0)
    saved.observe(3000.0)
    printaccount.save_active("pid1", saved)

    # Method 1001 (device attributes) arrives first and carries no print_status.
    await printer.driver._handle_mqtt_message(_FakeMessage(
        "elegoo/SN123/cli1/api_response",
        {"method": 1001, "result": {
            "machine_model": "Centauri Carbon 2",
            "software_version": {"ota_version": "02.01.00.00"},
        }}))
    assert persistence.load_history() == []
    assert ledger.all_entries() == []
    assert printaccount.load_active("pid1") is not None
    assert printer._acct is None

    # The full state arrives: the same print is still printing and must resume.
    await printer.driver._handle_mqtt_message(_FakeMessage(
        "elegoo/SN123/cli1/api_response",
        {"method": 1002, "result": {
            "print_status": {"state": "printing", "print_duration": 100,
                             "remaining_time_sec": 200, "filename": "g.gcode"},
            "machine_status": {"status": 2, "sub_status": 2075},
        }}))
    assert printer._acct is not None and printer._acct.print_id == saved.print_id
    assert persistence.load_history() == []
    assert ledger.all_entries() == []


@pytest.mark.asyncio
async def test_file_estimate_uses_the_slicer_density_when_spoolman_is_down(tmp_path, monkeypatch, cc2_plugin):
    """The expected grams from method 1046 must convert to mm at the same
    density the print once pinned, not the printer's stale 1.24 default."""
    import gcode
    f = tmp_path / "g.gcode"
    f.write_text("; filament_density = 1.3\n")
    gcode.meta_for_file(f, "g.gcode")
    p = make_printer("cc2", "pid1", "10.0.0.5", "Test CC2")
    p.connected = True
    p.filament_density = 1.24
    p.driver._current_filename = "g.gcode"
    p.driver._prev_state_str = "printing"
    p.driver._expected_filament_g = 77.46
    p.driver._cc2_state["print_status"] = {
        "state": "printing", "print_duration": 50, "remaining_time_sec": 50,
        "filename": "g.gcode",
    }
    p.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    _apply(p)
    import math
    expected_mm = 77.46 * 10.0 / (math.pi * 0.0875 ** 2 * 1.3)
    assert p.status["PrintInfo"]["TotalExtrusion"] == pytest.approx(expected_mm / 2)


# #372: the CC2's end burst (state still "printing", remaining_time_sec 0,
# sometimes duration 0 too) must not bring the slicer's estimate back once the
# printer has reported a real time left during this print: the time left is
# unknown then (#190), not the slicer's leftover.

def _frame(printer, duration, remaining):
    printer.driver._cc2_state["machine_status"] = {"status": 2, "sub_status": 2075}
    printer.driver._cc2_state["print_status"] = {"state": "printing", "print_duration": duration,
                                          "remaining_time_sec": remaining}
    _apply(printer)
    return printer.to_dict()["time_remaining"]


@pytest.mark.parametrize("duration", [3100, 0])
def test_the_end_burst_does_not_make_the_time_left_jump_back_up(printer, duration):
    assert _frame(printer, 10, 3500) == 3500          # print start: the printer's own figure
    printer.driver._expected_print_time_s = 3600             # the slicer planned an hour
    assert _frame(printer, 3000, 90) == 90            # it ran faster: 90 s left
    assert _frame(printer, duration, 0) is None       # the burst: unknown, not 500 s or the whole hour again


def test_the_slicer_estimate_still_fills_in_before_the_printer_reports_a_time(printer):
    printer.driver._expected_print_time_s = 3600
    assert _frame(printer, 60, 0) == 3540
