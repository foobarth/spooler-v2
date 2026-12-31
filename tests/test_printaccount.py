"""The accounting carries the queue job's id and owner across a save/restart."""

import pytest

from printaccount import PrintAccounting, clean_slot_map


def test_the_job_id_survives_the_accounting_round_trip():
    a = PrintAccounting(job_id="job-1")
    b = PrintAccounting.from_dict(a.to_dict())
    assert b.job_id == "job-1"


def test_an_accounting_without_a_job_id_round_trips_as_none():
    assert PrintAccounting.from_dict(PrintAccounting().to_dict()).job_id is None


def test_the_owner_survives_the_accounting_round_trip():
    a = PrintAccounting(job_id="job-1", owner="alice")
    assert PrintAccounting.from_dict(a.to_dict()).owner == "alice"
    assert PrintAccounting.from_dict(PrintAccounting().to_dict()).owner is None


def test_the_slot_map_survives_the_accounting_round_trip():
    slot_map = [{"t": 0, "canvas_id": 0, "tray_id": 2}, {"t": 1, "canvas_id": 0, "tray_id": 0}]
    a = PrintAccounting(slot_map=slot_map)
    assert PrintAccounting.from_dict(a.to_dict()).slot_map == slot_map
    assert PrintAccounting().slot_map is None
    assert PrintAccounting(slot_map="nonsense").slot_map is None


@pytest.mark.parametrize("bad", [
    None, [], "nonsense", [1], [{"t": 0}], [{"t": 0, "tray_id": True}],
    [{"t": -1, "tray_id": 0}], [{"t": 0, "tray_id": -1}], [{"t": 0, "canvas_id": -1, "tray_id": 0}],
    [{"t": 0, "tray_id": 0}, {"t": 0, "tray_id": 1}],
    [{"t": i, "tray_id": i} for i in range(17)],
])
def test_bad_slot_maps_are_dropped(bad):
    assert clean_slot_map(bad) is None


def test_clean_slot_map_defaults_canvas_id_and_keeps_valid_entries():
    assert clean_slot_map([{"t": 0, "tray_id": 2}]) == [{"t": 0, "canvas_id": 0, "tray_id": 2}]
