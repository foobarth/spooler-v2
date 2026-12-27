"""Telegram commands: parsing, who is answered, printer matching, the status
text, and what gets sent back — exercised on the bundled Telegram channel
plugin without touching Telegram."""

import asyncio
import importlib.util
import time
from pathlib import Path

import pytest

from plugins import manifest as manifest_mod
from plugins import testing as fake_testing

PLUGIN_DIR = (Path(__file__).resolve().parent.parent / "plugins" / "bundled"
              / "spooler.notify.telegram")


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "bundled_telegram_plugin_test", PLUGIN_DIR / "plugin.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tc = _load_module()


def _host(printers=None, *, token="123:abc", chat="42", thread="", enabled=True):
    host = fake_testing.FakeHost(printers=printers or [])
    host.channels.shared = {"token": token, "chat_id": chat, "thread_id": thread}
    host.settings.set("commands_enabled", enabled)
    return host


# ── parsing ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,expected", [
    ("/status", ("status", "")),
    ("/status CC1", ("status", "CC1")),
    ("/status@SpoolerBot  CC 2 ", ("status", "CC 2")),
    ("/PICTURE cc1", ("picture", "cc1")),
    ("status", None),
    ("", None),
    ("/", None),
    ("/@bot", None),
])
def test_parse_command(text, expected):
    assert tc.parse_command(text) == expected


# ── who is answered ──────────────────────────────────────────────────────────

def _msg(chat=42, text="/status", age=0, thread=None):
    m = {"chat": {"id": chat}, "text": text, "date": int(time.time() - age)}
    if thread is not None:
        m["message_thread_id"] = thread
    return m


def test_only_the_configured_chat_is_answered():
    now = time.time()
    assert tc.accepts(_msg(42), "42", "", now)
    assert tc.accepts(_msg(-1001), " -1001 ", "", now)
    assert not tc.accepts(_msg(43), "42", "", now)
    assert not tc.accepts(_msg(42), "", "", now)                     # no chat set: nobody


def test_a_topic_limits_it_to_that_topic():
    now = time.time()
    assert tc.accepts(_msg(42, thread=7), "42", "7", now)
    assert not tc.accepts(_msg(42, thread=8), "42", "7", now)
    assert not tc.accepts(_msg(42), "42", "7", now)
    assert tc.accepts(_msg(42, thread=8), "42", "", now)             # no topic set: any topic


def test_old_commands_are_not_answered():
    now = time.time()
    assert tc.accepts(_msg(age=60), "42", "", now)
    assert not tc.accepts(_msg(age=tc.MAX_AGE_S + 5), "42", "", now)


# ── printer matching ─────────────────────────────────────────────────────────

_PRINTERS = [{"id": "a", "name": "CC1"}, {"id": "b", "name": "CC2"}, {"id": "c", "name": "Prusa"}]


@pytest.mark.parametrize("arg,ids", [
    ("", ["a", "b", "c"]),
    ("cc1", ["a"]),
    ("CC", ["a", "b"]),
    ("pru", ["c"]),
    ("x", []),
])
def test_match_printers(arg, ids):
    assert [p["id"] for p in tc.match_printers(arg, _PRINTERS)] == ids


def test_an_exact_name_wins_over_a_prefix():
    printers = [{"id": "a", "name": "CC"}, {"id": "b", "name": "CC2"}]
    assert [p["id"] for p in tc.match_printers("cc", printers)] == ["a"]


# ── status text ──────────────────────────────────────────────────────────────

def _printing(**over):
    d = {"id": "a", "name": "CC1", "state": "printing", "phase": "printing",
         "status": {"PrintInfo": {"Filename": "benchy.gcode"}},
         "progress": 42, "layer": 84, "total_layer": 200, "time_remaining": 5400,
         "nozzle_temp": 219.6, "nozzle_target": 220, "bed_temp": 60.2, "bed_target": 60,
         "chamber_temp": 0, "chamber_target": 0}
    return {**d, **over}


def test_status_while_printing():
    now = time.mktime((2026, 12, 2, 10, 0, 0, 0, 0, -1))
    text = tc.format_status(_printing(), now=now)
    assert text.splitlines()[0] == "CC1: Printing"
    assert "File: benchy.gcode" in text
    assert "Progress: 42 %" in text
    assert "Layer: 84 of 200" in text
    assert "Time left: 1 h 30 min (done about 11:30)" in text
    assert "Nozzle 220/220 °C, Bed 60/60 °C" in text
    assert "Chamber" not in text                                        # no chamber reading


def test_status_idle_and_offline():
    idle = tc.format_status(_printing(state="idle", nozzle_target=0, bed_target=0, chamber_temp=25.4))
    assert idle.splitlines()[0] == "CC1: Idle"
    assert "File" not in idle and "Progress" not in idle
    assert "Nozzle 220 °C, Bed 60 °C, Chamber 25 °C" in idle
    assert tc.format_status(_printing(state="offline")) == "CC1: Offline"


def test_status_after_a_finished_print_names_the_file():
    text = tc.format_status(_printing(state="complete"))
    assert "CC1: Finished" in text and "File: benchy.gcode" in text and "Progress" not in text


def test_status_does_not_show_a_null_temperature_as_zero():
    text = tc.format_status(_printing(nozzle_temp=None, nozzle_target=None, layer=None, total_layer=200))
    assert "Nozzle —" in text and "Nozzle 0" not in text and "0 °C" not in text.split("Bed")[0]
    assert "Layer: — of 200" in text


def test_status_reads_the_canonical_filename_key():
    text = tc.format_status({"id": "a", "name": "CC1", "state": "complete",
                             "filename": "canonical.gcode"})
    assert "CC1: Finished" in text and "File: canonical.gcode" in text


# ── answering ────────────────────────────────────────────────────────────────

@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(tc, "_send_text",
                        lambda token, chat, thread, text: out.append(
                            ("text", token, chat, thread, text)))
    monkeypatch.setattr(tc, "_send_photo",
                        lambda token, chat, thread, jpeg, cap: out.append(
                            ("photo", token, chat, thread, cap)))
    return out


@pytest.fixture
def printers():
    data = [_printing(),
            _printing(id="b", name="CC2", state="offline")]
    host = _host(data)
    host.cameras.pictures = {"a": b"JPEG", "b": None}
    return host


def _run(host, msg):
    asyncio.run(tc.handle(host, msg, "123:abc"))


def test_status_sends_every_printer_with_a_picture_where_there_is_one(sent, printers):
    _run(printers, _msg(text="/status", thread=7))
    assert [s[0] for s in sent] == ["photo", "text"]
    assert sent[0][1] == "123:abc" and sent[0][2] == "42" and sent[0][3] == 7
    assert sent[0][4].startswith("CC1: Printing")
    assert sent[1][4] == "CC2: Offline"
    assert printers.cameras.calls == ["a"]                               # offline isn't asked


def test_status_for_one_printer(sent, printers):
    _run(printers, _msg(text="/status cc2"))
    assert sent == [("text", "123:abc", "42", None, "CC2: Offline")]


def test_no_picture_means_text_answer(sent, printers):
    printers.cameras.pictures = {"a": None}
    _run(printers, _msg(text="/status cc1"))
    assert sent[0][0] == "text"


def test_picture_needs_a_name_when_there_are_several(sent, printers):
    _run(printers, _msg(text="/picture"))
    assert "Which printer?" in sent[0][4]
    assert printers.cameras.calls == []
    sent.clear()
    _run(printers, _msg(text="/picture cc1"))
    assert sent == [("photo", "123:abc", "42", None, "CC1")]
    sent.clear()
    _run(printers, _msg(text="/picture cc2"))
    assert sent[0][0] == "text" and "offline" in sent[0][4]


def test_unknown_printer_and_command_and_help(sent, printers):
    _run(printers, _msg(text="/status nope"))
    assert 'No printer called "nope"' in sent[-1][4] and "CC1, CC2" in sent[-1][4]
    _run(printers, _msg(text="/pause cc1"))
    assert sent[-1][4].startswith("Unknown command /pause.")
    _run(printers, _msg(text="/help"))
    assert sent[-1][4] == tc.HELP_TEXT
    _run(printers, _msg(text="hello"))                                    # not a command: no answer
    assert len(sent) == 3


def test_nothing_in_the_commands_can_reach_printer_control():
    source = (PLUGIN_DIR / "plugin.py").read_text()
    for name in ("import control", "printer_actions", "send_command", "ws_handler",
                 "run_in_executor"):
        assert name not in source
    # Blocking Telegram HTTP goes through the plugin executor helper, not the
    # host/default executor.
    assert "core.tasks.to_thread" in source


# ── the poll loop ────────────────────────────────────────────────────────────

def test_off_by_default_and_needs_the_bot_settings():
    m = manifest_mod.load(PLUGIN_DIR)
    assert m.settings is not None
    commands = next(f for f in m.settings.fields if f.key == "commands_enabled")
    assert commands.default is False
    host = _host(enabled=False)
    assert not tc._ready(host)
    host.settings.set("commands_enabled", True)
    host.channels.shared = {"token": "", "chat_id": ""}
    assert not tc._ready(host)
    host.channels.shared = {"token": "123:abc", "chat_id": "42"}
    assert tc._ready(host)


class _Stop(Exception):
    pass


def test_loop_answers_only_the_configured_chat_and_moves_the_offset(monkeypatch, sent, printers):
    offsets, batches = [], [[
        {"update_id": 10, "message": _msg(chat=99, text="/status")},      # a stranger
        {"update_id": 11, "message": _msg(text="/status cc2")},
        {"update_id": 12, "edited_message": {}},
    ]]

    def fake_updates(token, offset):
        offsets.append(offset)
        if batches:
            return batches.pop(0)
        raise _Stop                                                       # end the test loop
    monkeypatch.setattr(tc, "_get_updates", fake_updates)
    monkeypatch.setattr(tc, "_set_commands", lambda token: None)
    with pytest.raises(_Stop):
        asyncio.run(tc.poll_loop(printers))
    assert offsets == [None, 13]
    assert sent == [("text", "123:abc", "42", None, "CC2: Offline")]


def test_api_errors_never_contain_the_token(monkeypatch):
    def boom(req, timeout=0):
        raise OSError(f"cannot open {req.full_url}")
    monkeypatch.setattr(tc.urllib.request, "urlopen", boom)
    with pytest.raises(tc.TelegramError) as e:
        tc._api("123:secret", "getMe")
    assert "secret" not in str(e.value)


def test_plugin_setup_registers_the_channel_and_lifecycle_handlers():
    host = fake_testing.FakeHost()
    host.load(PLUGIN_DIR / "plugin.py")
    assert callable(host.channels.send)
