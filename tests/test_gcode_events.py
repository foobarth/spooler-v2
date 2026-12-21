"""The file's planned events as one ordered list (#396), checked against real
slicer output: tests/fixtures/gcode holds the same two small files sliced with
OrcaSlicer 2.5.0 (orca-*) and ElegooSlicer 1.5.3.5 (elegoo-*), each with its
stock Elegoo Centauri Carbon 2 profiles (0.4 nozzle, 0.20mm Standard, Elegoo
PLA @ECC2; the second filament is the same PLA in red, #C12E1F).

- *-cc2-two-colours: two 8 mm cubes on two filaments, so a tool change
  (``T0``/``T1`` inside the profile's CC2 change-filament block) on every layer.
- *-cc2-change-then-pause: one tower, a tool change at 1.0 mm and a pause
  (``;PAUSE_PRINT`` + ``M600``) at 1.6 mm, 0.2 mm layers.
"""

import gzip
import json
from pathlib import Path

import pytest

import gcode

SLICERS = ["orca", "elegoo"]

FIXTURES = Path(__file__).parent / "fixtures" / "gcode"


def _fixture(tmp_path, name: str) -> Path:
    path = tmp_path / name
    path.write_bytes(gzip.decompress((FIXTURES / f"{name}.gz").read_bytes()))
    return path


def test_a_real_orca_pause_is_a_pause_event_on_the_layer_the_printer_stops_at(tmp_path):
    path = _fixture(tmp_path, "orca-cc2-change-then-pause.gcode")
    events = [e for e in gcode.scan_file(path)["events"] if e["kind"] == "pause"]
    assert [(e["kind"], e["layer"], e["z"]) for e in events] == [("pause", 7, "1.6")]
    assert 0 < events[0]["pct"] < 100


def test_tool_changes_in_a_real_two_colour_file_are_not_pauses(tmp_path):
    path = _fixture(tmp_path, "orca-cc2-two-colours.gcode")
    scanned = gcode.scan_file(path)
    assert scanned["pauses"] == []
    assert {e["kind"] for e in scanned["events"]} == {"filament_change"}


def test_the_pauses_are_the_pause_events(tmp_path):
    path = _fixture(tmp_path, "orca-cc2-change-then-pause.gcode")
    scanned = gcode.scan_file(path)
    assert scanned["pauses"] == [{k: v for k, v in e.items() if k != "kind"}
                                 for e in scanned["events"] if e["kind"] == "pause"]


def test_the_cache_keeps_the_events_and_readers_still_get_the_pauses(tmp_path):
    path = _fixture(tmp_path, "orca-cc2-change-then-pause.gcode")
    gcode.meta_for_file(path, "tower.gcode")
    stored = next(iter(json.loads(gcode.GCODE_META_FILE.read_text()).values()))
    assert [e["kind"] for e in stored["events"]] == ["filament_change", "pause"] and "pauses" not in stored
    meta = gcode.cached_meta("tower.gcode")
    assert [p["layer"] for p in meta["pauses"]] == [7]
    assert [e["layer"] for e in meta["events"]] == [4, 7]


def test_an_entry_from_before_the_events_reads_as_pause_events():
    # A file that is gone keeps its old parse for cached_meta (META_VERSION 8).
    gcode._save_cache({"old.gcode:abc": {"pauses": [{"line": 9, "layer": 4, "z": "1"}],
                                         "time_map": None, "_v": 8}})
    meta = gcode.cached_meta("old.gcode")
    assert meta["pauses"] == [{"line": 9, "layer": 4, "z": "1"}]
    assert meta["events"] == [{"kind": "pause", "line": 9, "layer": 4, "z": "1"}]


# Both slicers write a colour change as a bare ``T<n>`` inside the CC2
# profile's change-filament block (ElegooSlicer adds an ``M6211 ... T<n>`` line
# before it), and both select T0 twice in the start g-code before the first
# layer: the first T picks the starting filament, every later T to another
# tool is a change.

@pytest.mark.parametrize("slicer", SLICERS)
def test_a_tool_change_then_a_pause_are_two_events_in_print_order(tmp_path, slicer):
    path = _fixture(tmp_path, f"{slicer}-cc2-change-then-pause.gcode")
    events = gcode.scan_file(path)["events"]
    assert [(e["kind"], e["layer"], e.get("tool")) for e in events] == [
        ("filament_change", 4, 1), ("pause", 7, None)]
    assert events[0]["z"] == "1" and 0 < events[0]["pct"] < events[1]["pct"] < 100


@pytest.mark.parametrize("slicer", SLICERS)
def test_a_two_colour_file_changes_filament_on_every_layer(tmp_path, slicer):
    path = _fixture(tmp_path, f"{slicer}-cc2-two-colours.gcode")
    scanned = gcode.scan_file(path)
    changes = [e for e in scanned["events"] if e["kind"] == "filament_change"]
    assert [e["tool"] for e in changes] == [1, 0, 1, 0, 1, 0, 1, 0]
    assert [e["layer"] for e in changes] == list(range(8))
    assert scanned["pauses"] == []


@pytest.mark.parametrize("slicer", SLICERS)
def test_a_filament_change_reads_with_the_colour_and_material_of_its_tool(tmp_path, slicer):
    path = _fixture(tmp_path, f"{slicer}-cc2-change-then-pause.gcode")
    gcode.meta_for_file(path, "tower.gcode")
    change = gcode.cached_meta("tower.gcode")["events"][0]
    assert (change["tool"], change["color"], change["material"]) == (1, "#C12E1F", "PLA")
    assert [p["layer"] for p in gcode.cached_meta("tower.gcode")["pauses"]] == [7]


def test_a_file_on_one_tool_has_no_filament_change(tmp_path):
    path = tmp_path / "one.gcode"
    path.write_bytes(b"T0\n;LAYER_CHANGE\n;Z:0.2\nG1 X1\nT0\n;LAYER_CHANGE\n;Z:0.4\nG1 X2\n")
    assert gcode.scan_file(path)["events"] == []
