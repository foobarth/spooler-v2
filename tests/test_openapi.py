"""OpenAPI contract (#184 slice 3): committed openapi.json is deterministic and
covers the external, OctoPrint and Moonraker surfaces."""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "export_openapi.py"
COMMITTED = ROOT / "openapi.json"


def _export() -> str:
    env = dict(os.environ)
    env.pop("SPOOLER_VERSION", None)
    done = subprocess.run([sys.executable, str(SCRIPT), "--stdout"], cwd=ROOT,
                          capture_output=True, text=True, check=True, env=env)
    return done.stdout


def test_committed_openapi_matches_the_generator():
    text = _export()
    assert text == COMMITTED.read_text()
    assert text.endswith("\n")


def test_openapi_export_is_deterministic():
    assert _export() == _export()


def test_openapi_documents_the_ported_surfaces_with_tags():
    spec = json.loads(COMMITTED.read_text())
    for path in (
        "/api/external/v1", "/api/external/v1/history", "/api/external/v1/history/{entry_id}",
        "/api/external/v1/history/{entry_id}/picture", "/api/external/v1/stats",
        "/api/external/v1/printers", "/api/external/v1/requests",
        "/api/external/v1/requests/{token}", "/api/external/v1/requests/{token}/files",
        "/octoprint/api/version", "/octoprint/api/server", "/octoprint/api/files/local",
        "/server/info", "/server/database/item", "/server/files/upload",
        "/printer/print/start", "/printer/gcode/script",
    ):
        assert path in spec["paths"], path
    tags = {tag["name"] for tag in spec.get("tags", [])}
    assert {"external", "octoprint", "moonraker"} <= tags
    for path, methods in spec["paths"].items():
        for method, operation in methods.items():
            assert "422" not in operation.get("responses", {}), (method, path)
    assert "HTTPValidationError" not in spec["components"]["schemas"]


def test_openapi_schema_names_the_external_contract():
    spec = json.loads(COMMITTED.read_text())
    schemas = spec["components"]["schemas"]
    assert {"ExternalHistoryItem", "ExternalHistoryList", "ExternalStats",
            "ExternalPrinter", "ExternalRequestView", "ErrorResponse"} <= set(schemas)
    item = schemas["ExternalHistoryItem"]["properties"]
    assert {"id", "ended_at", "result", "cause", "picture_url", "reference"} <= set(item)
    stats = schemas["ExternalStats"]["properties"]
    assert "from" in stats and "series" in stats and "results" in stats
    # The generated frontend types are checked in and regenerated from this file.
    types = (ROOT / "web" / "src" / "lib" / "spooler" / "types.ts").read_text()
    assert "ExternalHistoryItem" in types and "openapi-typescript" in types
