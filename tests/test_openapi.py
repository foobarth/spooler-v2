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
        "/api/printers", "/api/printer-types", "/api/control/log",
        "/api/control/idle-guard", "/api/upload/{printer_id}",
        "/api/camera/{printer_id}", "/api/snapshot/{entry_id}",
        "/api/thumbnail/{rest}", "/spoolman", "/spoolman/{rest}",
        "/api/v1/{rest}", "/api/spoolman", "/api/spoolman/{rest}",
        "/api/queue", "/api/queue/upload", "/api/queue/from-printer",
        "/api/queue/{job_id}", "/api/queue/{job_id}/thumbnail",
        "/api/queue/{job_id}/again", "/api/queue/{printer_id}/confirm",
        "/api/planned/{printer_id}", "/api/requests",
        "/api/requests/{req_id}", "/api/requests/{req_id}/files",
        "/api/requests/{req_id}/files/{name}",
        "/api/history", "/api/history.csv", "/api/history/export",
        "/api/history/{entry_id}", "/api/stats", "/api/spoolman-ledger",
        "/api/spoolman-ledger/{entry_id}", "/api/spoolman-ledger/{entry_id}/retry",
        "/api/lookup-ean", "/api/filament-meta", "/api/import-filaments",
        "/api/me", "/api/me/devices/{device_id}", "/api/me/sign-out-others",
        "/api/features", "/api/onboarding", "/api/security-status",
        "/api/notification-settings", "/api/notification-settings/channels/{channel}",
        "/api/my-notifications", "/api/my-channels",
        "/api/my-channels/{channel}/test", "/api/transports",
        "/api/transports/{transport}", "/api/destinations",
        "/api/destinations/{destination_id}", "/api/destinations/{destination_id}/test",
        "/api/my-destinations", "/api/my-destinations/{destination_id}",
        "/api/my-destinations/{destination_id}/test", "/api/shared-notifications",
        "/api/push-subscribe",
        "/api/push-unsubscribe", "/api/push-test",
        "/api/users", "/api/users/{username}", "/api/roles", "/api/roles/{name}",
        "/api/api-tokens", "/api/api-tokens/{token_id}",
        "/api/api-tokens/{token_id}/rotate",
        "/api/ui", "/api/plugins", "/api/plugins/{plugin_id}/settings",
        "/api/plugins/{plugin_id}/notify", "/api/plugins/install",
        "/api/plugins/install/{token}", "/api/plugins/{plugin_id}",
        "/api/plugins/{plugin_id}/actions/{action_key}",
        "/api/integrations", "/api/integrations/spoolman/test",
        "/api/integrations/spaghetti/test", "/api/integrations/{channel}/test",
        "/api/update-status", "/api/update-skip", "/api/dataset/label",
        "/api/service", "/api/service/tasks", "/api/service/log",
        "/api/service/hours", "/api/service/{what}/{item_id}",
        "/api/backup", "/api/backups", "/api/backups/{name}", "/api/restore",
        "/api/diagnostics", "/api/storage",
        "/api/forensics", "/api/forensics/recent", "/api/forensics/export",
        "/api/forensics/start", "/api/forensics/stop",
        "/api/forensics/captures/enabled", "/api/forensics/captures/{capture_id}",
        "/api/forensics/captures/{capture_id}/download",
        "/api/forensics/sessions/{session_id}",
    ):
        assert path in spec["paths"], path
    tags = {tag["name"] for tag in spec.get("tags", [])}
    assert {"external", "octoprint", "moonraker",
            "printers", "control", "camera", "proxy", "queue", "requests",
            "history", "stats", "ledger", "spoolman",
            "account", "notifications", "users", "tokens", "plugins", "settings",
            "service", "backup", "diagnostics", "forensics"} <= tags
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


def test_openapi_schema_names_the_ui_printer_contract():
    spec = json.loads(COMMITTED.read_text())
    schemas = spec["components"]["schemas"]
    assert {"Printer", "PrinterTypeInfo", "ControlLogEntry", "IdleGuardStatus",
            "UploadResponse", "Reason", "GcodeEvent", "TraySpool",
            "CanvasTray"} <= set(schemas)
    printer = schemas["Printer"]
    assert {"id", "name", "printer_type", "connected", "state", "status",
            "camera_url", "tray_spools"} <= set(printer["properties"])
    assert {"id", "name", "state", "status"} <= set(printer["required"])
    assert "WarmupInfo" in schemas
    assert {"type", "name", "capabilities", "experimental"} <= set(
        schemas["PrinterTypeInfo"]["properties"])
    assert {"tray_id", "spool_id", "link_status"} <= set(
        schemas["TraySpool"]["properties"])
    # UI routes are tagged per surface and carry the Spooler error model.
    for path, method, tag in (
        ("/api/printers", "get", "printers"),
        ("/api/printer-types", "get", "printers"),
        ("/api/control/log", "get", "control"),
        ("/api/control/idle-guard", "get", "control"),
        ("/api/camera/{printer_id}", "get", "camera"),
        ("/api/snapshot/{entry_id}", "get", "camera"),
        ("/api/thumbnail/{rest}", "get", "camera"),
        ("/api/spoolman/{rest}", "post", "proxy"),
        ("/api/v1/{rest}", "delete", "proxy"),
    ):
        operation = spec["paths"][path][method]
        assert operation["tags"] == [tag]
        assert operation["responses"]["default"]["content"]["application/json"][
            "schema"]["$ref"] == "#/components/schemas/ErrorResponse"


def test_openapi_schema_names_the_ui_queue_and_requests_contract():
    spec = json.loads(COMMITTED.read_text())
    schemas = spec["components"]["schemas"]
    assert {"QueueJob", "QueueList", "QueueJobResponse", "QueuePrintInfo",
            "QueueColorTool", "QuietHoursSummary", "PlannedPrint",
            "PlannedResponse", "OkResponse", "PrintRequest", "PrintRequestList",
            "PrintRequestResponse", "PrintRequestFile", "PrintRequestJob",
            "PrintRequestEstimate", "PrintRequestHistoryEntry"} <= set(schemas)
    assert {"id", "status", "filename", "print_info", "quiet_hours_wait"} <= set(
        schemas["QueueJob"]["properties"])
    assert {"id", "status"} <= set(schemas["QueueJob"]["required"])
    assert {"id", "title", "stage", "created_at"} <= set(
        schemas["PrintRequest"]["required"])
    assert {"jobs", "quiet_hours"} <= set(schemas["QueueList"]["required"])
    for path, method, tag in (
        ("/api/queue", "get", "queue"),
        ("/api/queue/upload", "post", "queue"),
        ("/api/queue/from-printer", "post", "queue"),
        ("/api/queue/{job_id}", "patch", "queue"),
        ("/api/queue/{job_id}", "delete", "queue"),
        ("/api/queue/{job_id}/thumbnail", "get", "queue"),
        ("/api/queue/{job_id}/again", "post", "queue"),
        ("/api/queue/{printer_id}/confirm", "post", "queue"),
        ("/api/planned/{printer_id}", "post", "queue"),
        ("/api/planned/{printer_id}", "delete", "queue"),
        ("/api/requests", "get", "requests"),
        ("/api/requests", "post", "requests"),
        ("/api/requests/{req_id}", "patch", "requests"),
        ("/api/requests/{req_id}", "delete", "requests"),
        ("/api/requests/{req_id}/files", "post", "requests"),
        ("/api/requests/{req_id}/files/{name}", "get", "requests"),
    ):
        operation = spec["paths"][path][method]
        assert operation["tags"] == [tag]
        assert "422" not in operation["responses"]
        assert operation["responses"]["default"]["content"]["application/json"][
            "schema"]["$ref"] == "#/components/schemas/ErrorResponse"


def test_openapi_schema_names_the_ui_history_stats_ledger_and_spoolman_contract():
    spec = json.loads(COMMITTED.read_text())
    schemas = spec["components"]["schemas"]
    assert {"HistoryEntry", "HistoryPause", "HistorySpool", "HistoryStats",
            "HistoryStatsResults", "HistoryStatsPrinter", "HistoryStatsSeriesPoint",
            "HistoryEstimates", "HistoryEstimateFile", "LedgerItem", "LedgerSummary",
            "LedgerList", "FilamentMeta", "FilamentMaterial", "SpoolmanDbFilament",
            "ImportFilamentsResponse", "ReferenceUpdateResponse"} <= set(schemas)
    assert {"id", "timestamp", "filename", "printer_id", "reference"} <= set(
        schemas["HistoryEntry"]["properties"])
    assert {"id", "timestamp"} <= set(schemas["HistoryEntry"]["required"])
    assert {"prints", "results", "series", "estimates", "bucket"} <= set(
        schemas["HistoryStats"]["required"])
    assert {"id", "status"} <= set(schemas["LedgerItem"]["required"])
    assert {"summary", "items"} <= set(schemas["LedgerList"]["required"])
    assert {"brands", "materials"} <= set(schemas["FilamentMeta"]["required"])
    for path, method, tag in (
        ("/api/history", "get", "history"),
        ("/api/history.csv", "get", "history"),
        ("/api/history/export", "get", "history"),
        ("/api/history/{entry_id}", "patch", "history"),
        ("/api/stats", "get", "stats"),
        ("/api/spoolman-ledger", "get", "ledger"),
        ("/api/spoolman-ledger/{entry_id}/retry", "post", "ledger"),
        ("/api/spoolman-ledger/{entry_id}", "delete", "ledger"),
        ("/api/lookup-ean", "get", "spoolman"),
        ("/api/filament-meta", "get", "spoolman"),
        ("/api/import-filaments", "post", "spoolman"),
    ):
        operation = spec["paths"][path][method]
        assert operation["tags"] == [tag]
        assert "422" not in operation["responses"]
        assert operation["responses"]["default"]["content"]["application/json"][
            "schema"]["$ref"] == "#/components/schemas/ErrorResponse"


def test_openapi_schema_names_the_ui_admin_settings_and_forensics_contract():
    spec = json.loads(COMMITTED.read_text())
    schemas = spec["components"]["schemas"]
    assert {"MeProfile", "MeStats", "FeatureInfo", "FeatureUpdateResponse",
            "OnboardingStatus", "SecurityStatusResponse", "NotificationSettings",
            "NotificationChannelInfo", "NotificationChannelField",
            "NotificationChannelUpdateResponse",
            "PluginNotify", "PluginNotifyTemplate", "MyNotifications",
            "MyChannelsResponse", "UserChannelView", "UsersListResponse",
            "RolesListResponse", "ApiTokensListResponse", "ApiTokenRotateResponse",
            "PluginListResponse", "PluginView", "PluginSettingsField",
            "PluginUISnapshot", "PluginInstallPreview", "PluginInstallResult",
            "IntegrationsResponse", "IntegrationField", "UpdateStatusResponse",
            "ServiceBook", "ServiceTask", "ServiceLogEntry", "BackupManifest",
            "RestoreResponse", "StorageReport", "ForensicsStatus",
            "ForensicsRecent", "ForensicsSession", "ForensicsCapture",
            "ForensicsCaptureLimits", "ErrorResponse"} <= set(schemas)
    assert {"user", "role", "permissions", "printers", "stats", "devices"} <= set(
        schemas["MeProfile"]["required"])
    assert {"plugins", "refused", "upload_enabled"} <= set(
        schemas["PluginListResponse"]["required"])
    assert {"fields", "tests", "server_settings"} <= set(
        schemas["IntegrationsResponse"]["required"])
    assert {"kinds", "printers", "tasks", "log", "errors"} <= set(
        schemas["ServiceBook"]["required"])
    assert {"generated_at", "disk", "classes", "printers", "low_free"} <= set(
        schemas["StorageReport"]["required"])
    for path, method, tag in (
        ("/api/me", "get", "account"),
        ("/api/features", "patch", "account"),
        ("/api/onboarding", "get", "account"),
        ("/api/security-status", "get", "account"),
        ("/api/notification-settings", "post", "notifications"),
        ("/api/my-notifications", "get", "notifications"),
        ("/api/my-channels", "patch", "notifications"),
        ("/api/my-channels/{channel}/test", "post", "notifications"),
        ("/api/push-subscribe", "post", "notifications"),
        ("/api/push-test", "post", "notifications"),
        ("/api/users", "get", "users"),
        ("/api/users/{username}", "patch", "users"),
        ("/api/roles", "post", "users"),
        ("/api/roles/{name}", "delete", "users"),
        ("/api/api-tokens", "post", "tokens"),
        ("/api/api-tokens/{token_id}", "delete", "tokens"),
        ("/api/api-tokens/{token_id}/rotate", "post", "tokens"),
        ("/api/ui", "get", "plugins"),
        ("/api/plugins", "get", "plugins"),
        ("/api/plugins/{plugin_id}/settings", "patch", "plugins"),
        ("/api/plugins/{plugin_id}/notify", "patch", "plugins"),
        ("/api/plugins/install", "post", "plugins"),
        ("/api/plugins/install/{token}", "post", "plugins"),
        ("/api/plugins/{plugin_id}", "patch", "plugins"),
        ("/api/plugins/{plugin_id}", "delete", "plugins"),
        ("/api/plugins/{plugin_id}/actions/{action_key}", "post", "plugins"),
        ("/api/integrations", "get", "settings"),
        ("/api/integrations/spoolman/test", "post", "settings"),
        ("/api/integrations/spaghetti/test", "post", "settings"),
        ("/api/integrations/{channel}/test", "post", "settings"),
        ("/api/update-status", "get", "settings"),
        ("/api/update-skip", "post", "settings"),
        ("/api/dataset/label", "post", "settings"),
        ("/api/service", "get", "service"),
        ("/api/service/tasks", "post", "service"),
        ("/api/service/log", "post", "service"),
        ("/api/service/hours", "post", "service"),
        ("/api/service/{what}/{item_id}", "delete", "service"),
        ("/api/backup", "get", "backup"),
        ("/api/backups", "get", "backup"),
        ("/api/backups/{name}", "get", "backup"),
        ("/api/restore", "post", "backup"),
        ("/api/diagnostics", "get", "diagnostics"),
        ("/api/storage", "get", "diagnostics"),
        ("/api/forensics", "get", "forensics"),
        ("/api/forensics/recent", "get", "forensics"),
        ("/api/forensics/export", "get", "forensics"),
        ("/api/forensics/start", "post", "forensics"),
        ("/api/forensics/stop", "post", "forensics"),
        ("/api/forensics/captures/enabled", "post", "forensics"),
        ("/api/forensics/captures/{capture_id}", "get", "forensics"),
        ("/api/forensics/captures/{capture_id}/download", "get", "forensics"),
        ("/api/forensics/sessions/{session_id}", "delete", "forensics"),
    ):
        operation = spec["paths"][path][method]
        assert operation["tags"] == [tag]
        assert "422" not in operation["responses"]
        assert operation["responses"]["default"]["content"]["application/json"][
            "schema"]["$ref"] == "#/components/schemas/ErrorResponse"
