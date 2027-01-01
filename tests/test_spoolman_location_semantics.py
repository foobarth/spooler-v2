"""Spoolman location semantics: a location says where a spool physically is.

A tray printer can have several linked spools at once, so the single-value
lookups (density, history material/vendor) resolve through the active tray's
link instead of picking whichever spool Spoolman returns first for the
location. Linking sets a location, unlinking/relinking releases it (guarded),
and an active-tray change writes nothing.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import spoolman
import state
import tray_links
from httpd import ws_handler
from printers.base import PrinterConnection


def _response(payload):
    ctx = MagicMock()
    data = json.dumps(payload).encode()
    ctx.__enter__.return_value.read1 = None
    ctx.__enter__.return_value.read.side_effect = [data, b""]
    return ctx


def _printer(name="Elli", status=None):
    return SimpleNamespace(name=name, status=status or {})


# ── density: the active tray's spool, not the location's first spool ─────────

def test_density_uses_the_active_trays_linked_spool(monkeypatch):
    p = _printer(status={"canvas_info": {"active_tray_id": 1, "canvas_list": [{"canvas_id": 0}]}})
    monkeypatch.setattr(state, "printers", {"p": p})
    monkeypatch.setattr(state, "tray_map", {"p": {"1": 6}})
    with patch("spoolman.outbound.urlopen") as urlopen:
        urlopen.return_value = _response(
            {"id": 6, "filament": {"density": 1.27, "material": "PETG", "vendor": {"name": "Elegoo"}}})
        assert spoolman.get_spool_density("p") == 1.27
    assert "/api/v1/spool/6" in urlopen.call_args.args[0].full_url
    info = spoolman.last_spool_info("p")
    assert info["spool_id"] == 6 and info["material"] == "PETG"


def test_density_is_unknown_when_the_active_tray_has_no_link(monkeypatch):
    p = _printer(status={"canvas_info": {"active_tray_id": 1, "canvas_list": [{"canvas_id": 0}]}})
    monkeypatch.setattr(state, "printers", {"p": p})
    monkeypatch.setattr(state, "tray_map", {"p": {"0": 2}})
    with patch("spoolman.outbound.urlopen") as urlopen:
        assert spoolman.get_spool_density("p") is None
        urlopen.assert_not_called()      # never guess from the shared location
    assert spoolman.last_spool_info("p")["status"] == "none"


def test_density_still_uses_the_location_on_a_single_spool_printer(monkeypatch):
    p = _printer()
    monkeypatch.setattr(state, "printers", {"p": p})
    monkeypatch.setattr(state, "tray_map", {})
    with patch("spoolman.outbound.urlopen") as urlopen:
        urlopen.return_value = _response([{"id": 2, "filament": {"density": 1.24}}])
        assert spoolman.get_spool_density("p") == 1.24
    assert "/api/v1/spool?location=Elli" in urlopen.call_args.args[0].full_url


def test_spool_filament_info_reads_the_cached_inventory(monkeypatch):
    monkeypatch.setattr(spoolman, "_spool_snapshot",
                        {6: {"material": "PETG", "vendor": "Elegoo"}})
    assert spoolman.spool_filament_info(6) == {
        "material": "PETG", "vendor": "Elegoo", "density": None}
    assert spoolman.spool_filament_info(99) == {}


def test_spool_filament_info_falls_back_to_the_cached_index(monkeypatch):
    monkeypatch.setattr(spoolman, "_spool_snapshot", {})
    monkeypatch.setattr(spoolman, "_spool_index_cache",
                        (1.0, {6: {"material": "PLA", "vendor": "CaiLab"}}))
    assert spoolman.spool_filament_info(6) == {
        "material": "PLA", "vendor": "CaiLab", "density": None}


def test_spool_filament_info_carries_the_cached_density(monkeypatch):
    monkeypatch.setattr(spoolman, "_spool_snapshot",
                        {6: {"material": "PETG", "vendor": "Elegoo", "density": 1.27}})
    assert spoolman.spool_filament_info(6) == {
        "material": "PETG", "vendor": "Elegoo", "density": 1.27}


def test_lookup_spool_filament_info_fetches_only_when_the_cache_misses(monkeypatch):
    monkeypatch.setattr(spoolman, "_spool_snapshot", {})
    monkeypatch.setattr(spoolman, "_spool_index_cache", (0.0, {}))
    with patch("spoolman.outbound.urlopen") as urlopen:
        urlopen.return_value = _response(
            {"id": 6, "filament": {"material": "PETG", "vendor": {"name": "Elegoo"},
                                   "density": 1.27}})
        assert spoolman.lookup_spool_filament_info(6) == {
            "material": "PETG", "vendor": "Elegoo", "density": 1.27}
    assert "/api/v1/spool/6" in urlopen.call_args.args[0].full_url

    monkeypatch.setattr(spoolman, "_spool_snapshot",
                        {6: {"material": "PLA", "vendor": "ELEGOO", "density": 1.24}})
    with patch("spoolman.outbound.urlopen") as urlopen:
        assert spoolman.lookup_spool_filament_info(6) == {
            "material": "PLA", "vendor": "ELEGOO", "density": 1.24}
        urlopen.assert_not_called()


def test_spool_probes_are_serialized_and_return_matching_info(monkeypatch):
    import threading
    import time

    from printers import base
    state = {"spool_id": None, "density": None}
    lock = threading.Lock()
    calls = []

    def density(printer_id):
        with lock:
            n = len(calls) + 1
            calls.append(printer_id)
            state["spool_id"], state["density"] = n, 1.2 + n * 0.1
        time.sleep(0.05)
        return state["density"]

    def info(printer_id):
        with lock:
            return {"status": "found", "spool_id": state["spool_id"]}

    monkeypatch.setattr(base, "get_spool_density", density)
    monkeypatch.setattr(base, "last_spool_info", info)
    out = []

    def probe():
        out.append(base._probe_spool("p"))

    threads = [threading.Thread(target=probe) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(out) == [(1.3, {"status": "found", "spool_id": 1}),
                           (1.4, {"status": "found", "spool_id": 2})]


# ── release: only when the spool is still at this printer ────────────────────

def test_release_clears_a_spool_that_is_still_at_the_printer(monkeypatch):
    monkeypatch.setattr(state, "printers", {"p": _printer()})
    with patch("spoolman.outbound.urlopen") as urlopen:
        urlopen.side_effect = [_response({"id": 6, "location": "Elli"}), MagicMock()]
        spoolman.spoolman_release(6, "p")
    assert urlopen.call_count == 2
    patch_req = urlopen.call_args_list[1].args[0]
    assert patch_req.get_method() == "PATCH"
    assert json.loads(patch_req.data) == {"location": ""}


def test_release_leaves_a_spool_that_moved_elsewhere(monkeypatch):
    monkeypatch.setattr(state, "printers", {"p": _printer()})
    with patch("spoolman.outbound.urlopen") as urlopen:
        urlopen.return_value = _response({"id": 6, "location": "Shelf"})
        spoolman.spoolman_release(6, "p")
    assert urlopen.call_count == 1      # read only, no PATCH


def test_release_swallows_network_errors(monkeypatch):
    monkeypatch.setattr(state, "printers", {"p": _printer()})
    with patch("spoolman.outbound.urlopen", side_effect=TimeoutError("nope")):
        spoolman.spoolman_release(6, "p")      # must not raise


# ── link_tray: set on link, release on unlink/relink ─────────────────────────

class _WS:
    def __init__(self):
        self.sent = []

    async def send(self, data):
        self.sent.append(json.loads(data))


@pytest.fixture
def tray_setup(monkeypatch):
    p = PrinterConnection("p", "10.0.0.1", "Elli")
    p.connected = True
    p._update_filament_density = lambda: None
    monkeypatch.setattr(ws_handler, "AUTH_ENABLED", False)
    monkeypatch.setattr(state, "printers", {"p": p})
    monkeypatch.setattr(state, "tray_map", {})
    monkeypatch.setattr(tray_links, "save_tray_map", lambda m: None)

    async def nobody(_msg):
        pass
    monkeypatch.setattr(state, "broadcast_to_browsers", nobody)

    calls = {"set": [], "release": []}
    monkeypatch.setattr(tray_links, "spoolman_set_location", lambda sid, pid: calls["set"].append((sid, pid)))
    monkeypatch.setattr(tray_links, "spoolman_release", lambda sid, pid: calls["release"].append((sid, pid)))
    return calls


async def _link(tray_id, spool_id):
    ws = _WS()
    await ws_handler.handle_browser_message(
        ws, json.dumps({"printer_id": "p", "action": "link_tray", "tray_id": tray_id, "spool_id": spool_id}))
    return ws


async def _settle():
    # The Spoolman writes are fire-and-forget on the default executor.
    for _ in range(50):
        await __import__("asyncio").sleep(0.01)


async def test_linking_a_tray_sets_the_spools_location(tray_setup):
    await _link(0, 6)
    await _settle()
    assert tray_setup["set"] == [(6, "p")]
    assert tray_setup["release"] == []
    assert state.tray_map == {"p": {"0": 6}}


async def test_unlinking_releases_the_spool(tray_setup, monkeypatch):
    monkeypatch.setitem(state.tray_map, "p", {"0": 6})
    await _link(0, None)
    await _settle()
    assert tray_setup["release"] == [(6, "p")]
    assert tray_setup["set"] == []
    assert state.tray_map == {"p": {}}


async def test_unlinking_keeps_a_spool_another_tray_still_links(tray_setup, monkeypatch):
    monkeypatch.setitem(state.tray_map, "p", {"0": 6, "1": 6})
    await _link(0, None)
    await _settle()
    assert tray_setup["release"] == []
    assert state.tray_map == {"p": {"1": 6}}


async def test_relinking_a_tray_releases_the_previous_spool(tray_setup, monkeypatch):
    monkeypatch.setitem(state.tray_map, "p", {"0": 2})
    await _link(0, 6)
    await _settle()
    assert tray_setup["set"] == [(6, "p")]
    assert tray_setup["release"] == [(2, "p")]
    assert state.tray_map == {"p": {"0": 6}}


async def test_unlinking_an_empty_tray_writes_nothing(tray_setup):
    await _link(0, None)
    await _settle()
    assert tray_setup["set"] == [] and tray_setup["release"] == []
