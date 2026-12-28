"""Bundled driver plugins — verified error-code catalogs and descriptor metadata."""

CC1_PLUGIN_ID = "spooler.printer.elegoo.cc1"
CC2_PLUGIN_ID = "spooler.printer.elegoo.cc2"


def _mod(host, plugin_id):
    return host.plugins[plugin_id].module


def test_lookup_known_code(cc2_plugin):
    entry = _mod(cc2_plugin, CC2_PLUGIN_ID)._lookup_error_code(704)
    assert entry["category"] == "leveling"
    assert entry["message"] == "Leveling failed. Please try again."


def test_lookup_unknown_code_returns_none(cc2_plugin):
    assert _mod(cc2_plugin, CC2_PLUGIN_ID)._lookup_error_code(999999) is None


def test_every_entry_has_category_and_message(cc2_plugin):
    table = _mod(cc2_plugin, CC2_PLUGIN_ID)._CC2_ERROR_CODES
    assert len(table) > 30
    for code, entry in table.items():
        assert isinstance(code, int)
        assert entry["category"] and entry["message"], code


def test_lookup_accepts_string_codes(cc2_plugin):
    mod = _mod(cc2_plugin, CC2_PLUGIN_ID)
    assert mod._lookup_error_code("704")["category"] == "leveling"
    assert mod._lookup_error_code("not a number") is None


def test_api_result_codes_are_not_printer_faults(cc2_plugin):
    mod = _mod(cc2_plugin, CC2_PLUGIN_ID)
    assert mod._is_api_result_code(1009) and mod._is_api_result_code(9004) and mod._is_api_result_code(1026)
    assert not mod._is_api_result_code(704) and not mod._is_api_result_code(1243) and not mod._is_api_result_code(109)
    # a code can't be both a catalogued fault and a command result
    assert not any(mod._is_api_result_code(c) for c in mod._CC2_ERROR_CODES)


def test_cc1_lookup_uses_the_cc1_table_not_cc2(cc1_plugin, cc2_plugin):
    # 402 (Y-axis accelerometer) exists for CC1 but not CC2 -- CC2 has a single
    # combined 401. Picking the wrong table would silently return None instead
    # of the real entry. (302/303 used to be the example here, but the .13
    # firmware shows CC2 carries X/Y homing codes too, so they're in both now.)
    cc1 = _mod(cc1_plugin, CC1_PLUGIN_ID)._CC1_ERROR_CODES
    cc2 = _mod(cc2_plugin, CC2_PLUGIN_ID)._CC2_ERROR_CODES
    assert cc1[402]["category"] == "sensor"
    assert 402 not in cc2
    # 302 X-axis homing is now known for CC2 as well (from the .13 screen).
    assert cc2[302]["category"] == "motion"


def test_cc1_accelerometer_codes_split_by_axis(cc1_plugin):
    table = _mod(cc1_plugin, CC1_PLUGIN_ID)._CC1_ERROR_CODES
    x, y = table[401], table[402]
    assert x["category"] == y["category"] == "sensor"
    assert x["message"] != y["message"]  # same fault, but each names its axis


def test_gui_sourced_codes_are_present(cc2_plugin):
    # Codes added 2026-11-10 from the .13 touchscreen binary (every code its
    # error table carries). A representative spread across the new groups.
    table = _mod(cc2_plugin, CC2_PLUGIN_ID)._CC2_ERROR_CODES
    for code in (105, 106, 107, 110, 205, 206, 302, 303, 502, 605, 708, 709,
                 901, 903, 904, 905, 906, 907, 1102, 1202, 1205, 1209, 1266,
                 1267, 1301, 1302, 2002, 2004):
        assert code in table, code
        assert table[code]["category"], code
        assert table[code]["message"], code
    # The catalogue grew well past the old ~30.
    assert len(table) >= 70


def test_every_cc1_entry_has_category_and_message(cc1_plugin):
    table = _mod(cc1_plugin, CC1_PLUGIN_ID)._CC1_ERROR_CODES
    assert len(table) >= 13
    for code, entry in table.items():
        assert isinstance(code, int)
        assert entry["category"] and entry["message"], code
