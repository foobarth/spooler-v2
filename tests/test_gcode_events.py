"""The file's planned events as one ordered list (#396), checked against real
slicer output: tests/fixtures/gcode holds two small files sliced with
OrcaSlicer 2.5.0 and its stock Elegoo Centauri Carbon 2 profiles.

- orca-cc2-two-colours: two 8 mm cubes on two filaments, so a tool change
  (``T0``/``T1`` inside the profile's CC2 change-filament block) on every layer.
- orca-cc2-change-then-pause: one tower, a tool change at 1.0 mm and a pause
  (``;PAUSE_PRINT`` + ``M600``) at 1.6 mm, 0.2 mm layers.
"""

import gzip
import json
from pathlib import Path

import gcode

FIXTURES = Path(__file__).parent / "fixtures" / "gcode"


def _fixture(tmp_path, name: str) -> Path:
    path = tmp_path / name
    path.write_bytes(gzip.decompress((FIXTURES / f"{name}.gz").read_bytes()))
    return path


def test_a_real_orca_pause_is_a_pause_event_on_the_layer_the_printer_stops_at(tmp_path):
    path = _fixture(tmp_path, "orca-cc2-change-then-pause.gcode")
    events = gcode.scan_file(path)["events"]
    assert [(e["kind"], e["layer"], e["z"]) for e in events] == [("pause", 7, "1.6")]
    assert 0 < events[0]["pct"] < 100


def test_tool_changes_in_a_real_two_colour_file_are_not_pauses(tmp_path):
    path = _fixture(tmp_path, "orca-cc2-two-colours.gcode")
    scanned = gcode.scan_file(path)
    assert scanned["events"] == [] and scanned["pauses"] == []


def test_the_pauses_are_the_pause_events(tmp_path):
    path = _fixture(tmp_path, "orca-cc2-change-then-pause.gcode")
    scanned = gcode.scan_file(path)
    assert scanned["pauses"] == [{k: v for k, v in e.items() if k != "kind"}
                                 for e in scanned["events"] if e["kind"] == "pause"]


def test_the_cache_keeps_the_events_and_readers_still_get_the_pauses(tmp_path):
    path = _fixture(tmp_path, "orca-cc2-change-then-pause.gcode")
    gcode.meta_for_file(path, "tower.gcode")
    stored = next(iter(json.loads(gcode.GCODE_META_FILE.read_text()).values()))
    assert [e["kind"] for e in stored["events"]] == ["pause"] and "pauses" not in stored
    meta = gcode.cached_meta("tower.gcode")
    assert [p["layer"] for p in meta["pauses"]] == [7]
    assert [e["layer"] for e in meta["events"]] == [7]


def test_an_entry_from_before_the_events_reads_as_pause_events():
    # A file that is gone keeps its old parse for cached_meta (META_VERSION 8).
    gcode._save_cache({"old.gcode:abc": {"pauses": [{"line": 9, "layer": 4, "z": "1"}],
                                         "time_map": None, "_v": 8}})
    meta = gcode.cached_meta("old.gcode")
    assert meta["pauses"] == [{"line": 9, "layer": 4, "z": "1"}]
    assert meta["events"] == [{"kind": "pause", "line": 9, "layer": 4, "z": "1"}]
