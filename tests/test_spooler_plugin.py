"""The public driver SDK (`spooler_plugin`): exports and core re-exports."""

import spooler_plugin
from spooler_plugin import contract, protocol, uploads as sdk_uploads


def test_public_sdk_exports_contract_protocol_and_upload_helpers():
    for name in (
            "PrinterDriver", "Driver", "DriverMetadata", "DriverError", "DriverHost",
            "empty_snapshot", "normalize_snapshot", "first_num", "progress_percent",
            "speed_factor", "canonical_canvas", "state_from_status_code",
            "print_state_from_status_code", "CMD_STATUS", "CMD_PAUSE", "make_msg",
            "decode_printinfo", "deep_merge", "UploadError", "max_upload_bytes",
            "sanitize_filename", "file_md5", "forward_timeout", "CHUNK",
            "CC1_UPLOAD_CHUNK", "CC2_UPLOAD_CHUNK", "post_multipart_file",
            "post_multipart_chunked", "put_file", "put_file_chunked",
            "get_file_from_cc2"):
        assert hasattr(spooler_plugin, name), name


def test_core_modules_re_export_the_same_public_definitions():
    import uploads
    from printers import contract as core_contract
    from printers import protocol as core_protocol

    for name in (
            "PrinterDriver", "DriverMetadata", "DriverError", "DriverHost",
            "empty_snapshot", "normalize_snapshot", "first_num", "progress_percent",
            "speed_factor", "canonical_canvas", "state_from_status_code",
            "print_state_from_status_code", "classify_state_transition"):
        assert getattr(core_contract, name) is getattr(contract, name), name
    for name in ("CMD_LIGHT", "CMD_PAUSE", "make_msg", "decode_printinfo", "deep_merge"):
        assert getattr(core_protocol, name) is getattr(protocol, name), name
    assert uploads.UploadError is spooler_plugin.UploadError
    assert uploads.put_file is sdk_uploads.put_file
    assert uploads.put_file_chunked is sdk_uploads.put_file_chunked
    assert uploads.post_multipart_file is sdk_uploads.post_multipart_file
    assert uploads.post_multipart_chunked is sdk_uploads.post_multipart_chunked
    assert uploads.max_upload_bytes is sdk_uploads.max_upload_bytes


def test_max_upload_env_and_core_cc2_read_back_wrapper(monkeypatch, tmp_path):
    import uploads

    monkeypatch.setenv("SPOOLER_MAX_UPLOAD_MB", "2")
    assert spooler_plugin.max_upload_bytes() == 2 * 1024 * 1024
    assert uploads.max_upload_bytes() == 2 * 1024 * 1024

    captured = {}

    def fake(host, port, filename, token, dest, timeout=10.0, max_bytes=None,
             deadline=60.0):
        captured.update(host=host, port=port, filename=filename, token=token,
                        dest=dest, max_bytes=max_bytes, deadline=deadline)
        return 0

    monkeypatch.setattr(uploads, "max_upload_bytes", lambda: 123)
    monkeypatch.setattr(sdk_uploads, "get_file_from_cc2", fake)
    dest = tmp_path / "a.gcode"
    assert uploads.get_file_from_cc2("192.0.2.5", 80, "a.gcode", "tok", dest) == 0
    assert captured["max_bytes"] == 123
    assert captured["dest"] == dest
