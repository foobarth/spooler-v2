"""Bundled PrusaLink driver plugin — status mapping presence checks (#190)."""

from printers import make_printer


async def _printer(prusa_plugin):
    p = make_printer("prusa", "pid1", "192.0.2.5", "Test Prusa")
    p.host.connected()
    return p


async def test_apply_status_absent_source_values_are_null(prusa_plugin):
    p = await _printer(prusa_plugin)
    p.driver._apply_status({"printer": {"state": "PRINTING"}}, {})
    await p.host.update(p.driver.translate_status())
    pi = p.status["PrintInfo"]
    assert pi["CurrentLayer"] is None and pi["TotalLayer"] is None
    assert pi["PrintTime"] is None and pi["RemainTime"] is None
    assert pi["TotalExtrusion"] is None
    assert p.status["TempOfNozzle"] is None and p.status["TempTargetNozzle"] is None
    assert p.status["TempOfHotbed"] is None and p.status["TempTargetHotbed"] is None
    assert p.status["SpeedFactor"] is None

    d = p.to_dict()
    assert d["nozzle_temp"] is None and d["nozzle_target"] is None
    assert d["bed_temp"] is None and d["bed_target"] is None
    assert d["layer"] is None and d["total_layer"] is None
    assert d["time_remaining"] is None and d["speed_factor"] is None
    assert d["chamber_temp"] is None and d["fan_part"] is None
    assert d["control_available"] is False


async def test_apply_status_explicit_zero_stays_zero(prusa_plugin):
    p = await _printer(prusa_plugin)
    p.driver._apply_status({
        "printer": {
            "state": "IDLE", "temp_nozzle": 0, "target_nozzle": 0,
            "temp_bed": 0, "target_bed": 0, "speed": 0,
        },
    }, {"time_printing": 0, "time_remaining": 0, "progress": 0})
    await p.host.update(p.driver.translate_status())
    pi = p.status["PrintInfo"]
    assert pi["PrintTime"] == 0 and pi["RemainTime"] == 0
    assert p.status["TempOfNozzle"] == 0 and p.status["TempTargetNozzle"] == 0
    assert p.status["TempOfHotbed"] == 0 and p.status["TempTargetHotbed"] == 0
    assert p.status["SpeedFactor"] == 0

    d = p.to_dict()
    assert (d["nozzle_temp"], d["nozzle_target"], d["bed_temp"], d["bed_target"]) == (0, 0, 0, 0)
    assert (d["time_remaining"], d["time_elapsed"], d["speed_factor"]) == (0, 0, 0)
    assert (d["layer"], d["total_layer"]) == (None, None)


def test_prusa_reports_temperatures_without_layer_or_control(prusa_plugin):
    p = make_printer("prusa", "pid1", "192.0.2.5", "Test Prusa")
    caps = p.capabilities
    assert {"temp_nozzle", "temp_bed"} <= caps
    assert "layer" not in caps
    assert not any(name.startswith("set_") for name in caps)
