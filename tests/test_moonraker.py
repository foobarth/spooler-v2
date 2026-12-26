"""Bundled Moonraker driver plugin — message categorization and reason surfacing."""

import pytest

from printers import make_printer

MOONRAKER_PLUGIN_ID = "spooler.printer.klipper.moonraker"


def plugin_module(host):
    return host.plugins[MOONRAKER_PLUGIN_ID].module


@pytest.mark.parametrize("message,expected", [
    ("", "unknown"),
    (None, "unknown"),
    ("Filament sensor triggered: runout detected", "filament_runout"),
    ("Extruder filament sensor", "filament_runout"),
    ("Heater bed not heating at expected rate", "thermal"),
    ("MCU 'mcu' shutdown: Timer too close", "unknown"),
    ("Some completely unrelated message", "unknown"),
])
def test_categorize_moonraker_message(message, expected, moonraker_plugin):
    categorize = plugin_module(moonraker_plugin).categorize_moonraker_message
    assert categorize(message) == expected


@pytest.fixture
def printer(moonraker_plugin):
    return make_printer("moonraker", "pid1", "10.0.0.5", "Test Moonraker")


def test_protocol_reason_hint_none_when_no_message(printer):
    assert printer.driver._protocol_reason_hint() is None
    assert printer.driver.reason_hint() is None


def test_apply_status_reads_layer_count_from_print_stats_info(printer):
    printer.driver._apply_status({
        "print_stats": {"state": "printing", "info": {"current_layer": 12, "total_layer": 80}},
        "display_status": {"progress": 0.15},
        "extruder": {}, "heater_bed": {}, "webhooks": {},
    })
    pi = printer.driver.status["PrintInfo"]
    assert pi["CurrentLayer"] == 12 and pi["TotalLayer"] == 80


def test_apply_status_layer_count_null_when_slicer_never_set_it(printer):
    printer.driver._apply_status({
        "print_stats": {"state": "printing"},
        "display_status": {"progress": 0.15},
        "extruder": {}, "heater_bed": {}, "webhooks": {},
    })
    pi = printer.driver.status["PrintInfo"]
    assert pi["CurrentLayer"] is None and pi["TotalLayer"] is None


def test_apply_status_keeps_reported_zero_layer_and_temperatures(printer):
    printer.driver._apply_status({
        "print_stats": {"state": "printing", "info": {"current_layer": 0, "total_layer": 0}},
        "extruder": {"temperature": 0, "target": 0},
        "heater_bed": {"temperature": 0, "target": 0},
    })
    pi = printer.driver.status["PrintInfo"]
    assert pi["CurrentLayer"] == 0 and pi["TotalLayer"] == 0
    assert printer.driver.status["TempOfNozzle"] == 0
    assert printer.driver.status["TempTargetNozzle"] == 0
    assert printer.driver.status["TempOfHotbed"] == 0
    assert printer.driver.status["TempTargetHotbed"] == 0


def test_apply_status_missing_readings_are_null(printer):
    printer.driver._apply_status({"print_stats": {"state": "printing"}})
    assert printer.driver.status["TempOfNozzle"] is None
    assert printer.driver.status["TempTargetNozzle"] is None
    assert printer.driver.status["TempOfHotbed"] is None
    assert printer.driver.status["TempTargetHotbed"] is None
    assert printer.driver.status["SpeedFactor"] is None
    assert printer.driver.status["PrintInfo"]["RemainTime"] is None
    assert printer.driver.status["PrintInfo"]["TotalExtrusion"] is None


@pytest.mark.asyncio
async def test_moonraker_reports_temperatures_and_layers_without_setting_them(printer):
    printer.connected = True
    printer.driver._apply_status({
        "print_stats": {"state": "printing", "info": {"current_layer": 2, "total_layer": 10}},
        "extruder": {"temperature": 210, "target": 215},
        "heater_bed": {"temperature": 60, "target": 65},
    })
    await printer.host.update(printer.driver.translate_status(), check_transition=False)
    d = printer.to_dict()
    assert (d["nozzle_temp"], d["nozzle_target"]) == (210, 215)
    assert (d["bed_temp"], d["bed_target"]) == (60, 65)
    assert (d["layer"], d["total_layer"]) == (2, 10)
    assert (d["chamber_temp"], d["fan_part"], d["speed_factor"]) == (None, None, None)
    assert d["control_available"] is False


def test_protocol_reason_hint_surfaces_print_stats_message(printer):
    printer.driver._apply_status({
        "print_stats": {"state": "paused", "message": "Filament runout detected"},
    })
    hint = printer.driver._protocol_reason_hint()
    assert hint["message"] == "Filament runout detected"
    assert hint["category"] == "filament_runout"
    assert hint["raw"]["print_stats_message"] == "Filament runout detected"


def test_protocol_reason_hint_falls_back_to_webhooks_state_message(printer):
    printer.driver._apply_status({
        "print_stats": {"state": "error"},
        "webhooks": {"state_message": "Shutdown due to heater fault"},
    })
    hint = printer.driver._protocol_reason_hint()
    assert hint["message"] == "Shutdown due to heater fault"
    assert hint["category"] == "thermal"


@pytest.mark.asyncio
async def test_pause_with_moonraker_message_attributed_to_printer(printer):
    printer.connected = True
    printer.driver._apply_status({"print_stats": {"state": "printing"}})
    await printer.host.update(printer.driver.translate_status())

    printer.driver._apply_status({
        "print_stats": {"state": "paused", "message": "Filament runout detected"},
    })
    await printer.host.update(printer.driver.translate_status())

    assert printer.state_reason["kind"] == "pause"
    assert printer.state_reason["initiated_by"] == "printer"
    assert printer.state_reason["category"] == "filament_runout"
    assert printer.state_reason["message"] == "Filament runout detected"
