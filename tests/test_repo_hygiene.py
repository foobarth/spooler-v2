"""Nothing that a tool generates belongs in the repository."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent

# Backend modules still at the repository root. New backend modules go into a
# package (printers/, power/, ...); #231 moves the remaining groups out one at a
# time and shrinks this list. server.py stays as the entry point.
ROOT_MODULES = {
    "api_models.py",
    "api_tokens.py",
    "auth.py",
    "backup.py",
    "buttons.py",
    "camera_hub.py",
    "canvas_autolink.py",
    "capabilities.py",
    "config.py",
    "control.py",
    "dataset.py",
    "diagnostics.py",
    "eta.py",
    "export.py",
    "features.py",
    "firmware.py",
    "forensics.py",
    "gcode.py",
    "idle_guard.py",
    "job_queue.py",
    "ledger.py",
    "ledger_store.py",
    "logs.py",
    "me.py",
    "moonraker_host.py",
    "mqtt_bridge.py",
    "persistence.py",
    "planned.py",
    "print_requests.py",
    "printaccount.py",
    "printer_actions.py",
    "prints.py",
    "project.py",
    "quiet_hours.py",
    "records.py",
    "server.py",
    "service.py",
    "slicer_upload.py",
    "snapshot.py",
    "spaghetti.py",
    "spool_watch.py",
    "spoolman.py",
    "state.py",
    "stats.py",
    "storage_inventory.py",
    "store.py",
    "tray_links.py",
    "update_check.py",
    "uploads.py",
    "users.py",
    "visibility.py",
    "warmup.py",
}


def test_no_node_modules_are_tracked():
    if not shutil.which("git") or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.splitlines()
    assert [f for f in tracked if "node_modules/" in f] == []


def test_the_web_sources_do_not_point_at_the_removed_interface():
    """public/ and its app-*.js files were removed in #223; a comment that names them sends the reader to nothing."""
    import re
    stale = re.compile(r"public/|\bapp-[a-z]+\.js\b")
    found = []
    generated = ROOT / "web" / "src" / "lib" / "spooler" / "types.ts"
    for path in sorted((ROOT / "web" / "src").rglob("*")):
        if path == generated:
            continue        # generated from openapi.json; contains /api/public/requests/
        if path.suffix in (".ts", ".svelte", ".js", ".css") and stale.search(path.read_text()):
            found.append(str(path.relative_to(ROOT)))
    assert found == []


def test_the_web_sources_have_no_links_or_labels_for_the_removed_interface():
    """The previous interface is gone: a link to its '/#settings' page lands on Printers, and a
    'current page' label or an 'old' flag on a menu item describes something that no longer exists."""
    import re
    stale = re.compile(r"/#settings|current Spooler|current page|\bold: (?:true|false)|n\.old\b|oldPage")
    found = []
    for path in sorted((ROOT / "web" / "src").rglob("*")):
        if path.suffix in (".ts", ".svelte", ".js", ".css") and stale.search(path.read_text()):
            found.append(str(path.relative_to(ROOT)))
    assert found == []


def test_no_script_or_guide_promises_the_previous_pages():
    """With no build, Spooler's page at / says how to build the web pages; there is no previous interface to fall back on."""
    for name in ("CONTRIBUTING.md", "README.md", "scripts/install-web.sh", "scripts/mock_spooler.py", "setup.sh"):
        assert "previous pages" not in (ROOT / name).read_text(), name


def test_backend_modules_live_in_packages_not_the_root():
    """A new top-level module joins a package instead of widening the root (#231)."""
    actual = {path.name for path in ROOT.glob("*.py")}
    added = sorted(actual - ROOT_MODULES)
    stale = sorted(ROOT_MODULES - actual)
    assert added == [] and stale == [], (
        f"new root modules belong in a package: {added}; "
        f"update the list for moved or removed modules: {stale}")


def test_dockerfile_copies_every_backend_package():
    dockerfile = (ROOT / "Dockerfile").read_text()
    for package in ("printers", "plugins", "power", "notify", "onboarding", "spooler_plugin", "httpd"):
        assert f"COPY {package}/ {package}/" in dockerfile, package


def test_the_public_plugin_sdk_imports_only_stdlib_and_itself():
    """spooler_plugin is an SDK for plugins outside Spooler's core modules."""
    import ast
    import sys

    allowed = set(sys.stdlib_module_names) | {"spooler_plugin"}
    for path in sorted((ROOT / "spooler_plugin").glob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = [alias.name.split(".", 1)[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                roots = [node.module.split(".", 1)[0]]
            else:
                continue
            for root in roots:
                assert root in allowed, f"{path.name} imports {root!r}"


def test_python_requirements_are_pinned():
    import re
    for name in ("requirements.txt", "requirements-dev.txt"):
        for line in (ROOT / name).read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("-r "):
                continue
            assert re.fullmatch(r"[A-Za-z0-9_.-]+==[^=\s]+", line), (name, line)


def test_workflow_actions_are_pinned_to_commits():
    import re
    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        for line in path.read_text().splitlines():
            m = re.search(r"uses:\s*([^\s#]+)", line)
            if m:
                assert re.fullmatch(r"[^@]+@[0-9a-f]{40}", m.group(1)), (path.name, line.strip())


def test_dockerignore_keeps_local_secrets_and_runtime_data_out():
    entries = {line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines()
               if line.strip() and not line.lstrip().startswith("#")}
    for needed in (".env", ".env.*", "!.env.example", "printers.json", "auth.json",
                   "api_tokens.json", "users.json", "instance.key", "vapid_keys.json",
                   "integrations.json", "buttons.json", "notification-destinations.json",
                   "spooler.db", "spooler.db-*", "cert.pem", "key.pem",
                   "backups/", "uploads/", "raw/", "plugin-data/", "queue/",
                   "requests/", "snapshots/"):
        assert needed in entries, needed


def test_setup_sh_sets_a_private_umask():
    lines = [line.strip() for line in (ROOT / "setup.sh").read_text().splitlines()]
    assert "umask 077" in lines
