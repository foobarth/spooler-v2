"""Tests for the users/roles/permissions (RBAC) model."""

import io
import json
import logging
import os
import threading
from pathlib import Path

import pytest

import persistence
import users


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    # conftest already points persistence.DATA_DIR at a tmp dir; make sure no
    # legacy env credentials leak in.
    monkeypatch.delenv("SPOOLER_USERNAME", raising=False)
    monkeypatch.delenv("SPOOLER_PW_HASH", raising=False)
    yield


def test_initialises_empty_with_builtin_roles():
    users.ensure_initialised()
    assert users.any_users() is False
    names = {r["name"] for r in users.list_roles()}
    assert {"admin", "operator", "viewer"} <= names


def test_migrates_legacy_auth_json_as_admin():
    (persistence.DATA_DIR / "auth.json").write_text(
        json.dumps({"username": "polly", "pw_hash": users.hash_password("secret1")})
    )
    users.ensure_initialised()
    assert users.any_users() is True
    u = users.get_user("polly")
    assert u and u["role"] == "admin"
    assert users.authenticate("polly", "secret1") is True
    assert users.authenticate("polly", "wrong") is False


def test_migrates_env_credentials(monkeypatch):
    monkeypatch.setenv("SPOOLER_USERNAME", "boss")
    monkeypatch.setenv("SPOOLER_PW_HASH", users.hash_password("hunter2x"))
    users.ensure_initialised()
    assert users.get_user("boss")["role"] == "admin"


def test_admin_role_has_every_permission():
    users.ensure_initialised()
    users.create_user("root", "secret1", "admin")
    perms = users.permissions_for("root")
    assert perms == set(users.PERMISSION_KEYS)
    assert users.has_permission("root", "users.manage")


def test_operator_and_viewer_permissions():
    users.ensure_initialised()
    users.create_user("kid", "secret1", "operator")
    users.create_user("grandma", "secret1", "viewer")
    kid = users.permissions_for("kid")
    assert "print.start" in kid and "job.cancel_own" in kid
    assert "users.manage" not in kid and "settings.manage" not in kid
    assert users.permissions_for("grandma") == {"view"}


@pytest.mark.parametrize("raw", [
    "{not json",
    "[]",
    json.dumps({"users": [], "roles": {}}),
    json.dumps({"users": {}}),
])
def test_a_present_but_broken_users_file_is_never_treated_as_blank(raw, caplog):
    path = persistence.DATA_DIR / "users.json"
    path.write_text(raw)
    with caplog.at_level(logging.ERROR, logger="users"), pytest.raises(users.UsersFileError):
        users.any_users()
    assert path.read_text() == raw
    assert str(path) in caplog.text and "users.json" in caplog.text
    with pytest.raises(users.UsersFileError):
        users.create_user("boss", "secret12", "admin")
    assert path.read_text() == raw
    users.ensure_initialised()
    assert path.read_text() == raw


def test_an_invalid_utf8_users_file_is_refused(caplog):
    path = persistence.DATA_DIR / "users.json"
    raw = b"\xff\xfe{not utf-8"
    path.write_bytes(raw)
    with caplog.at_level(logging.ERROR, logger="users"), pytest.raises(users.UsersFileError):
        users.any_users()
    assert path.read_bytes() == raw
    users.ensure_initialised()
    assert path.read_bytes() == raw
    assert str(path) in caplog.text


def test_reset_admin_cli_refuses_an_invalid_utf8_file_without_a_traceback():
    path = persistence.DATA_DIR / "users.json"
    raw = b"\xff\xfe{not utf-8"
    path.write_bytes(raw)
    rc, out, err, calls = _run_cli(["--reset-admin", "boss"], ["newsecret1", "newsecret1"])
    assert rc == 1 and out == "" and err.startswith("Error:") and "Traceback" not in err
    assert path.read_bytes() == raw


def test_an_unreadable_users_file_refuses_and_logs(monkeypatch, caplog):
    path = persistence.DATA_DIR / "users.json"
    path.write_text(json.dumps({"users": {}, "roles": {}}))
    real_read = Path.read_text

    def deny(self, *args, **kwargs):
        if self == path:
            raise PermissionError(13, "Permission denied", str(path))
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny)
    with caplog.at_level(logging.ERROR, logger="users"), pytest.raises(users.UsersFileError):
        users.any_users()
    assert str(path) in caplog.text and "Permission denied" in caplog.text
    assert real_read(path) == json.dumps({"users": {}, "roles": {}})


def test_create_first_admin_is_atomic_and_refuses_a_second_setup():
    users.ensure_initialised()
    users.create_first_admin("boss", "secret12")
    with pytest.raises(users.AlreadyConfigured):
        users.create_first_admin("evil", "secret12")
    assert [u["username"] for u in users.list_users()] == ["boss"]
    assert users.authenticate("boss", "secret12") is True


def test_only_one_of_two_concurrent_first_admins_wins():
    users.ensure_initialised()
    results = []
    barrier = threading.Barrier(2)

    def make(name):
        barrier.wait()
        try:
            results.append(users.create_first_admin(name, "secret12")["username"])
        except users.AlreadyConfigured:
            results.append(None)

    threads = [threading.Thread(target=make, args=(name,)) for name in ("alice", "bob")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len([r for r in results if r is not None]) == 1
    assert len(users.list_users()) == 1


def test_create_user_validation():
    users.ensure_initialised()
    with pytest.raises(ValueError):
        users.create_user("bad name!", "secret1", "viewer")
    with pytest.raises(ValueError):
        users.create_user("ok", "short", "viewer")       # password too short
    with pytest.raises(ValueError):
        users.create_user("ok", "secret1", "nope")        # unknown role
    users.create_user("ok", "secret1", "viewer")
    with pytest.raises(ValueError):
        users.create_user("ok", "secret1", "viewer")      # duplicate


def test_reset_admin_password_resets_existing_admin_and_keeps_its_details():
    users.ensure_initialised()
    users.create_user("boss", "oldsecret1", "admin", printers=["p1"])
    assert users.reset_admin_password("boss", "newsecret1") is False
    assert users.authenticate("boss", "newsecret1") is True
    assert users.authenticate("boss", "oldsecret1") is False
    u = users.get_user("boss")
    assert u and u["role"] == "admin" and u["printers"] == ["p1"]


def test_reset_admin_password_creates_an_admin_when_the_username_is_new():
    users.ensure_initialised()
    users.create_user("kid", "secret12", "viewer")
    assert users.reset_admin_password("rescuer", "newsecret1") is True
    u = users.get_user("rescuer")
    assert u and u["role"] == "admin"
    assert users.authenticate("rescuer", "newsecret1") is True


def test_reset_admin_password_refuses_an_existing_non_admin():
    users.ensure_initialised()
    users.create_user("kid", "secret12", "viewer")
    with pytest.raises(ValueError, match="not an admin"):
        users.reset_admin_password("kid", "newsecret1")
    assert users.authenticate("kid", "secret12") is True
    assert users.authenticate("kid", "newsecret1") is False


def test_reset_admin_password_validates_username_and_password():
    users.ensure_initialised()
    with pytest.raises(ValueError, match="at least 8"):
        users.reset_admin_password("boss", "short")
    with pytest.raises(ValueError, match="Username"):
        users.reset_admin_password("bad name", "newsecret1")
    assert users.get_user("boss") is None


def test_reset_admin_password_migrates_legacy_admin_before_adding_the_new_one(monkeypatch):
    monkeypatch.setenv("SPOOLER_USERNAME", "legacy")
    monkeypatch.setenv("SPOOLER_PW_HASH", users.hash_password("legacy12"))
    assert users.reset_admin_password("rescuer", "newsecret1") is True
    assert users.get_user("legacy")["role"] == "admin"
    assert users.authenticate("legacy", "legacy12") is True
    assert users.get_user("rescuer")["role"] == "admin"


def test_reset_admin_password_refuses_a_corrupt_users_file_without_overwriting_it():
    path = persistence.DATA_DIR / "users.json"
    path.write_text("{not json")
    with pytest.raises(ValueError, match="not valid JSON"):
        users.reset_admin_password("admin", "newsecret1")
    assert path.read_text() == "{not json"


def _run_cli(argv, passwords=(), *, lock_ok=True):
    out, err = io.StringIO(), io.StringIO()
    calls = {"acquired": 0, "released": 0}
    words = iter(passwords)

    def read_password(_prompt):
        return next(words)

    def acquire_lock():
        calls["acquired"] += 1
        return lock_ok

    def release_lock():
        calls["released"] += 1

    rc = users.reset_admin_cli(
        argv, read_password=read_password, acquire_lock=acquire_lock,
        release_lock=release_lock, out=out, err=err)
    return rc, out.getvalue(), err.getvalue(), calls


def test_reset_admin_cli_resets_an_admin_and_logs_it(caplog):
    users.ensure_initialised()
    users.create_user("boss", "oldsecret1", "admin")
    with caplog.at_level(logging.INFO, logger="users"):
        rc, out, err, calls = _run_cli(["--reset-admin", "boss"], ["newsecret1", "newsecret1"])
    assert rc == 0 and out == "Password reset for admin account 'boss'.\n" and err == ""
    assert calls == {"acquired": 1, "released": 1}
    assert users.authenticate("boss", "newsecret1") is True
    assert any("reset via CLI" in record.message for record in caplog.records)


def test_reset_admin_cli_creates_a_new_admin():
    users.ensure_initialised()
    rc, out, err, calls = _run_cli(["--reset-admin", "rescuer"], ["newsecret1", "newsecret1"])
    assert rc == 0 and out == "Created admin account 'rescuer'.\n" and err == ""
    assert calls == {"acquired": 1, "released": 1}
    assert users.get_user("rescuer")["role"] == "admin"
    assert users.authenticate("rescuer", "newsecret1") is True


def test_reset_admin_cli_refuses_while_spooler_is_running():
    users.ensure_initialised()
    rc, out, err, calls = _run_cli(["--reset-admin", "boss"], [], lock_ok=False)
    assert rc == 1 and out == ""
    assert err == "Error: Spooler is running for this data folder. Stop it first.\n"
    assert calls == {"acquired": 1, "released": 0}
    assert users.get_user("boss") is None


def test_reset_admin_cli_rejects_a_password_mismatch_and_releases_the_lock():
    users.ensure_initialised()
    rc, out, err, calls = _run_cli(["--reset-admin", "boss"], ["newsecret1", "different1"])
    assert rc == 1 and out == "" and err == "Passwords do not match.\n"
    assert calls == {"acquired": 1, "released": 1}
    assert users.get_user("boss") is None


@pytest.mark.parametrize("failure", [KeyboardInterrupt, EOFError])
def test_reset_admin_cli_cancels_cleanly_when_the_prompt_aborts(failure):
    users.ensure_initialised()
    users.create_user("boss", "oldsecret1", "admin")
    out, err = io.StringIO(), io.StringIO()
    calls = {"acquired": 0, "released": 0}

    def read_password(_prompt):
        raise failure()

    def acquire_lock():
        calls["acquired"] += 1
        return True

    def release_lock():
        calls["released"] += 1

    try:
        rc = users.reset_admin_cli(
            ["--reset-admin", "boss"], read_password=read_password,
            acquire_lock=acquire_lock, release_lock=release_lock, out=out, err=err)
    except BaseException as e:
        pytest.fail(f"CLI raised {type(e).__name__} instead of cancelling cleanly")
    assert rc != 0
    assert out.getvalue() == ""
    assert err.getvalue() == "Cancelled, nothing was changed.\n"
    assert calls == {"acquired": 1, "released": 1}
    assert users.authenticate("boss", "oldsecret1") is True


def test_reset_admin_save_continues_when_chown_is_not_permitted(monkeypatch, caplog):
    path = persistence.DATA_DIR / "users.json"
    monkeypatch.setattr(users, "_write_owner", lambda _p: (4242, 4242))
    monkeypatch.setattr(os, "chown", lambda *a, **k: (_ for _ in ()).throw(PermissionError(1, "Operation not permitted")))
    with caplog.at_level(logging.WARNING, logger="persistence"):
        users.ensure_initialised()
    assert path.exists()
    assert str(path) in caplog.text and "Operation not permitted" in caplog.text


def test_reset_admin_cli_warns_but_succeeds_when_chown_is_not_permitted(monkeypatch, caplog):
    users.ensure_initialised()
    users.create_user("boss", "oldsecret1", "admin")
    monkeypatch.setattr(users, "_write_owner", lambda _p: (4242, 4242))
    monkeypatch.setattr(os, "chown", lambda *a, **k: (_ for _ in ()).throw(PermissionError(1, "Operation not permitted")))
    with caplog.at_level(logging.WARNING, logger="persistence"):
        rc, out, err, calls = _run_cli(["--reset-admin", "boss"], ["newsecret1", "newsecret1"])
    assert rc == 0 and out == "Password reset for admin account 'boss'.\n"
    assert "Warning:" in err and "users.json" in err
    assert users.authenticate("boss", "newsecret1") is True
    assert str(users._file()) in caplog.text


def test_write_owner_uses_existing_file_or_data_folder_when_run_as_root(monkeypatch):
    users.ensure_initialised()
    st = users._file().stat()
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert users._write_owner(users._file()) == (st.st_uid, st.st_gid)
    users._file().unlink()
    dst = persistence.DATA_DIR.stat()
    assert users._write_owner(users._file()) == (dst.st_uid, dst.st_gid)


@pytest.mark.parametrize("argv", [
    ["--reset-admin"],
    ["--reset-admin", "boss", "extra"],
    ["--reset-admin", "--help"],
])
def test_reset_admin_cli_rejects_bad_arguments(argv):
    rc, out, err, calls = _run_cli(argv, [])
    assert rc == 2 and out == "" and "Usage:" in err
    assert calls == {"acquired": 0, "released": 0}


def test_cannot_delete_or_demote_last_admin():
    users.ensure_initialised()
    users.create_user("admin1", "secret1", "admin")
    with pytest.raises(ValueError):
        users.delete_user("admin1")
    with pytest.raises(ValueError):
        users.set_role("admin1", "viewer")
    # With a second admin it becomes allowed.
    users.create_user("admin2", "secret1", "admin")
    users.set_role("admin1", "viewer")
    assert users.get_user("admin1")["role"] == "viewer"


def test_set_password_changes_login():
    users.ensure_initialised()
    users.create_user("kid", "secret1", "operator")
    users.set_password("kid", "newpass1")
    assert users.authenticate("kid", "secret1") is False
    assert users.authenticate("kid", "newpass1") is True


def test_custom_role_crud():
    users.ensure_initialised()
    users.create_role("printonly", ["view", "print.queue", "print.start"], label="Print only")
    r = next(r for r in users.list_roles() if r["name"] == "printonly")
    assert set(r["permissions"]) == {"view", "print.queue", "print.start"}
    users.update_role("printonly", permissions=["view"])
    r = next(r for r in users.list_roles() if r["name"] == "printonly")
    assert r["permissions"] == ["view"]
    users.delete_role("printonly")
    assert all(r["name"] != "printonly" for r in users.list_roles())


def test_unknown_permissions_are_dropped():
    users.ensure_initialised()
    users.create_role("weird", ["view", "not.a.perm", "print.start"])
    r = next(r for r in users.list_roles() if r["name"] == "weird")
    assert set(r["permissions"]) == {"view", "print.start"}


def test_admin_role_is_protected():
    users.ensure_initialised()
    with pytest.raises(ValueError):
        users.delete_role("admin")
    # Editing admin's permissions is a no-op; it keeps everything.
    users.update_role("admin", permissions=["view"])
    users.create_user("root", "secret1", "admin")
    assert users.permissions_for("root") == set(users.PERMISSION_KEYS)


def test_cannot_delete_role_in_use():
    users.ensure_initialised()
    users.create_role("printonly", ["view"])
    users.create_user("kid", "secret1", "printonly")
    with pytest.raises(ValueError):
        users.delete_role("printonly")
    users.delete_user("kid")
    users.delete_role("printonly")


def test_printer_visibility_defaults_to_all():
    users.ensure_initialised()
    users.create_user("kid", "secret1", "operator")
    assert users.visible_printer_ids("kid", ["p1", "p2"]) == {"p1", "p2"}
    assert users.can_see_printer("kid", "p1") is True


def test_role_printer_restriction():
    users.ensure_initialised()
    users.create_role("shopa", ["view", "print.start"], printers=["p1"])
    users.create_user("kid", "secret1", "shopa")
    assert users.visible_printer_ids("kid", ["p1", "p2", "p3"]) == {"p1"}
    assert users.can_see_printer("kid", "p1") is True
    assert users.can_see_printer("kid", "p2") is False


def test_user_override_beats_role():
    users.ensure_initialised()
    users.create_role("shopa", ["view"], printers=["p1"])
    users.create_user("kid", "secret1", "shopa", printers=["p2", "p3"])
    assert users.visible_printer_ids("kid", ["p1", "p2", "p3"]) == {"p2", "p3"}
    # Clearing the override falls back to the role.
    users.set_user_printers("kid", None)
    assert users.visible_printer_ids("kid", ["p1", "p2", "p3"]) == {"p1"}


def test_user_override_can_be_all():
    users.ensure_initialised()
    users.create_role("shopa", ["view"], printers=["p1"])
    users.create_user("kid", "secret1", "shopa")
    users.set_user_printers("kid", users.ALL_PRINTERS)
    assert users.visible_printer_ids("kid", ["p1", "p2"]) == {"p1", "p2"}


def test_admin_sees_all_printers():
    users.ensure_initialised()
    users.create_user("boss", "secret1", "admin")
    assert users.visible_printer_ids("boss", ["p1", "p2"]) == {"p1", "p2"}


def test_printer_scope_for_an_api_key_freezes_the_visible_printers():
    users.ensure_initialised()
    users.create_role("shopa", ["view"], printers=["p1", "p2"])
    users.create_user("kid", "secret1", "shopa")
    assert users.printer_scope_for("kid", ["p1", "p2"]) == ["p1", "p2"]
    assert users.printer_scope_for("kid", ["p1", "p2", "p3"]) == ["p1", "p2"]
    assert users.printer_scope_for("kid", ["p1"]) == ["p1"]   # p2 does not exist yet
    users.set_user_printers("kid", ["p2"])
    assert users.printer_scope_for("kid", ["p1", "p2"]) == ["p2"]
    users.create_user("boss", "secret1", "admin")
    assert users.printer_scope_for("boss", []) == users.ALL_PRINTERS


def test_can_cancel_job_rules():
    users.ensure_initialised()
    users.create_user("kid", "secret1", "operator")      # has job.cancel_own
    users.create_user("boss", "secret1", "admin")        # has job.cancel_any
    users.create_user("gran", "secret1", "viewer")       # has neither
    assert users.can_cancel_job("kid", "kid") is True
    assert users.can_cancel_job("kid", "someone_else") is False
    assert users.can_cancel_job("kid", None) is False
    assert users.can_cancel_job("boss", "kid") is True
    assert users.can_cancel_job("gran", "gran") is False


def test_the_operator_labels_prints_a_viewer_does_not():
    users.ensure_initialised()
    users.create_user("kid", "secret1", "operator")
    users.create_user("grandma", "secret1", "viewer")
    assert "history.edit" in users.PERMISSION_KEYS
    assert users.has_permission("kid", "history.edit")
    assert not users.has_permission("grandma", "history.edit")


def test_an_older_install_keeps_its_operators_labelling_prints(tmp_path):
    # An operator role saved before history.edit existed gets it once.
    (tmp_path / "users.json").write_text(json.dumps({
        "users": {}, "printers_manage_split": True, "family_role_added": True,
        "roles": {"operator": {"permissions": ["view", "print.queue", "print.start",
                                               "job.cancel_own", "printer.control"],
                               "printers": "*", "builtin": True, "protected": False}}}))
    users.ensure_initialised()
    operator = next(r for r in users.list_roles() if r["name"] == "operator")
    assert "history.edit" in operator["permissions"]

    # Once migrated it is the admin's to edit: a removed permission stays removed.
    users.update_role("operator", permissions=[p for p in operator["permissions"]
                                               if p != "history.edit"])
    users.ensure_initialised()
    operator = next(r for r in users.list_roles() if r["name"] == "operator")
    assert "history.edit" not in operator["permissions"]


def test_plugins_install_is_its_own_admin_permission():
    users.ensure_initialised()
    assert "plugins.install" in users.PERMISSION_KEYS
    users.create_user("root", "secret1", "admin")
    users.create_user("ops", "secret1", "operator")
    assert users.has_permission("root", "plugins.install")
    assert not users.has_permission("ops", "plugins.install")
    # settings.manage does not imply installing code.
    users.create_role("settings", ["view", "settings.manage"])
    users.create_user("cfg", "secret1", "settings")
    assert not users.has_permission("cfg", "plugins.install")


def test_an_older_install_gives_admin_plugin_install_once(tmp_path):
    # An admin role saved with an explicit permission list gets the new
    # permission once; afterwards it is the admin's to edit (admin is protected
    # in practice, but the migration follows the other role migrations).
    (tmp_path / "users.json").write_text(json.dumps({
        "users": {}, "printers_manage_split": True, "family_role_added": True,
        "operator_history_edit_added": True,
        "roles": {"admin": {"permissions": ["view", "users.manage"], "printers": "*",
                            "builtin": True, "protected": True}}}))
    users.ensure_initialised()
    data = json.loads((tmp_path / "users.json").read_text())
    assert "plugins.install" in data["roles"]["admin"]["permissions"]
    assert "view" in data["roles"]["admin"]["permissions"]

    # The one-time flag: if an admin role is later rewritten without it, it
    # is not added again.
    data["roles"]["admin"]["permissions"] = ["view"]
    (tmp_path / "users.json").write_text(json.dumps(data))
    users.ensure_initialised()
    data = json.loads((tmp_path / "users.json").read_text())
    assert "plugins.install" not in data["roles"]["admin"]["permissions"]
