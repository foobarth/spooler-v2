"""persistence.py — corrupt-file recovery and concurrent-write safety."""

import concurrent.futures
import json

import persistence


def test_load_history_returns_empty_list_when_file_missing():
    assert persistence.load_history() == []


def test_load_history_returns_empty_list_on_corrupt_json():
    persistence.HISTORY_FILE.write_text("{not valid json")
    assert persistence.load_history() == []


def test_load_printers_returns_empty_list_on_corrupt_json():
    persistence.PRINTERS_FILE.write_text("not json at all")
    assert persistence.load_printers() == []


def test_a_legacy_printer_without_a_type_loads_as_cc1():
    persistence.PRINTERS_FILE.write_text(json.dumps([
        {"id": "p1", "ip": "192.0.2.5", "name": "Old printer",
         "access_code": "", "auto_light": False},
        {"id": "p2", "ip": "192.0.2.6", "name": "New printer",
         "printer_type": "moonraker", "access_code": "", "auto_light": False},
    ]))
    entries = persistence.load_printers()
    assert entries[0]["printer_type"] == "cc1"
    assert entries[1]["printer_type"] == "moonraker"


def test_load_tray_map_returns_empty_dict_on_corrupt_json():
    persistence.TRAY_MAP_FILE.write_text("{broken")
    assert persistence.load_tray_map() == {}


def test_manual_links_round_trip():
    persistence.save_manual_links({"p": {"0": True}, "q": {"2": True}})
    assert persistence.load_manual_links() == {"p": {"0": True}, "q": {"2": True}}


def test_load_manual_links_returns_empty_dict_when_file_missing():
    assert persistence.load_manual_links() == {}


def test_load_manual_links_returns_empty_dict_on_corrupt_or_non_dict_json():
    persistence.MANUAL_LINKS_FILE.write_text("{broken")
    assert persistence.load_manual_links() == {}
    persistence.MANUAL_LINKS_FILE.write_text("[1, 2, 3]")   # valid JSON, wrong shape
    assert persistence.load_manual_links() == {}


def test_a_saved_manual_pin_is_read_back_after_a_reload():
    """What server startup does: load the file into state.manual_links, so
    is_manual_link sees a hand-set link again after a restart."""
    import state
    import tray_links
    persistence.save_manual_links({"p": {"0": True}})
    state.manual_links = persistence.load_manual_links()   # server.py startup wiring
    assert tray_links.is_manual_link("p", "0") is True
    assert tray_links.is_manual_link("p", "1") is False


def test_append_history_roundtrips_a_single_entry():
    persistence.append_history({"filename": "a.gcode"})
    history = persistence.load_history()
    assert len(history) == 1
    assert history[0]["filename"] == "a.gcode"


def test_get_history_entry_returns_one_entry_or_none():
    persistence.append_history({"id": "a" * 32, "filename": "a.gcode"})
    persistence.append_history({"id": "b" * 32, "filename": "b.gcode"})

    assert persistence.get_history_entry("b" * 32)["filename"] == "b.gcode"
    assert persistence.get_history_entry("c" * 32) is None


def test_append_history_trims_to_max_entries(monkeypatch):
    monkeypatch.setattr(persistence, "HISTORY_MAX_ENTRIES", 5)
    for i in range(8):
        persistence.append_history({"i": i})
    history = persistence.load_history()
    assert len(history) == 5
    # Oldest entries are dropped, newest kept, in order.
    assert [e["i"] for e in history] == [3, 4, 5, 6, 7]


def test_append_history_loses_no_entries_under_concurrent_writers():
    n = 200
    with concurrent.futures.ThreadPoolExecutor(max_workers=32) as ex:
        list(ex.map(lambda i: persistence.append_history({"i": i}), range(n)))
    history = persistence.load_history()
    assert sorted(e["i"] for e in history) == list(range(n))


def test_migrate_history_ids_backfills_missing_ids():
    import json
    persistence.HISTORY_FILE.write_text(json.dumps([
        {"filename": "old1.gcode"},
        {"filename": "old2.gcode", "id": "already-has-one"},
    ]))
    persistence.migrate_history_ids()
    history = persistence.load_history()
    assert history[0]["id"]  # backfilled, non-empty
    assert history[1]["id"] == "already-has-one"  # untouched


def test_migrate_history_ids_is_a_noop_when_nothing_missing():
    persistence.append_history({"filename": "a.gcode", "id": "existing-id"})
    before = persistence.load_history()
    persistence.migrate_history_ids()
    after = persistence.load_history()
    assert before == after


def test_migrate_history_ids_does_not_deadlock_with_append_history():
    # migrate_history_ids() must not be called from inside append_history's
    # lock — this just exercises the real call sequence a server startup
    # would use, with a timeout-free assertion that it simply returns.
    persistence.append_history({"filename": "a.gcode"})
    persistence.migrate_history_ids()
    assert len(persistence.load_history()) == 1
