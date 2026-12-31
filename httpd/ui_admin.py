"""Typed FastAPI router for the UI account, settings, plugins, service, backups,
diagnostics and admin group (#184 slice 4).

The routes keep the API contract: session auth and permissions, own-user vs
admin rules, printer visibility, feature and plugin gates, the Spooler error
shape, streaming uploads/downloads, and blocking store, plugin, service, backup
and diagnostics work off the event loop. Other UI REST groups live in their own
typed routers.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time
import threading
import urllib.parse
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from starlette.background import BackgroundTask
from starlette.responses import Response, StreamingResponse

from api_models import (
    ApiTokenCreateRequest, ApiTokenCreateResponse, ApiTokenRotateResponse,
    ApiTokensListResponse, BackupFile, DatasetLabelRequest, ErrorResponse,
    FeatureInfo, FeatureUpdateRequest, FeatureUpdateResponse, IntegrationsPatchRequest,
    IntegrationsPatchResponse, IntegrationsResponse, IntegrationTestResponse, MeProfile,
    MyChannelTestResponse, MyChannelUpdateRequest, MyChannelUpdateResponse,
    MyChannelsResponse, MyNotifications, MyNotificationsUpdate,
    NotificationChannelUpdateRequest, NotificationChannelUpdateResponse,
    NotificationDestinationCreateRequest, NotificationDestinationDeleteResponse,
    NotificationDestinationResponse, NotificationDestinationTestResponse,
    NotificationDestinationUpdateRequest, NotificationDestinationsResponse,
    NotificationSettings, NotificationTransport, NotificationTransportUpdateRequest,
    NotificationTransportsResponse, SharedNotifications, SharedNotificationsUpdate,
    OkResponse, OnboardingStatus, OnboardingUpdateRequest, PluginActionRequest,
    PluginActionResult, PluginEnablePatchRequest, PluginInstallPreview,
    PluginInstallResult, PluginListResponse,
    PluginNotifyPatchRequest, PluginNotifyPatchResponse, PluginSettingsPatchRequest,
    PluginSettingsPatchResponse, PluginUISnapshot, PluginView, PushResponse,
    PushSubscribeRequest, PushUnsubscribeRequest, RestoreResponse, RoleCreateRequest,
    RoleCreateResponse, RolesListResponse, RoleUpdateRequest, SecurityStatusResponse,
    ServiceBook, ServiceHoursResponse, ServiceLogResponse, ServiceTaskResponse,
    SignedOutOthersResponse, StorageReport, UpdateSkipRequest, UpdateStatusResponse,
    UserCreateRequest, UserResponse, UserUpdateRequest, UsersListResponse,
    json_response,
)
import api_tokens
import auth
import backup
import config
import control
import dataset
import diagnostics
import features
from httpd import common as http_common
import job_queue
import me
import notify
from notify import channel_settings, destinations
import onboarding
import persistence
import plugins.host as plugin_host
import plugins.install as plugin_install
import prints
import quiet_hours
import service as service_log
import slicer_upload
import spaghetti
import state
import storage_inventory
import update_check
import uploads
import users
from notify import notifiers, push, user_channels
from notify.push import (
    WEBPUSH_AVAILABLE, add_subscription, has_subscriptions, remove_subscription,
    save_notif_settings, send_push_all,
)
from plugins import data as plugin_data
from plugins import manifest as plugin_manifest
from plugins import notifications as plugin_notifications
from snapshot import grab_jpeg
from spoolman import test_spoolman_connection

log = logging.getLogger(__name__)

MAX_BODY = 100 * 1024 * 1024  # backup restore upload
JSON_MAX_BODY = 1024 * 1024   # every other JSON body
SMALL_JSON_MAX_BODY = 64 * 1024  # personal notifications/destinations
PLUGIN_OP_TIMEOUT_S = 120.0  # bounded plugin install/upgrade/remove as before

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorResponse, "description": "Bad request"},
    401: {"model": ErrorResponse, "description": "Unauthorized"},
    403: {"model": ErrorResponse, "description": "Forbidden or feature disabled"},
    404: {"model": ErrorResponse, "description": "Not found"},
    409: {"model": ErrorResponse, "description": "Conflict"},
    413: {"model": ErrorResponse, "description": "Request body too large"},
    500: {"model": ErrorResponse, "description": "Server failed"},
    502: {"model": ErrorResponse, "description": "Upstream failed"},
    503: {"model": ErrorResponse, "description": "Unavailable"},
    "default": {"model": ErrorResponse, "description": "Error"},
}


def _json(data: Any, status: int = 200, *,
          headers: dict[str, str] | None = None) -> Response:
    return json_response(data, status, headers=headers)


def _request_body(model: Any, *, required: bool = False) -> dict[str, Any]:
    return {"requestBody": {
        "required": required,
        "content": {"application/json": {"schema": model.model_json_schema()}},
    }}


class _AuthRequest:
    """The request surface auth helpers read (headers and peer address)."""

    def __init__(self, request: Request) -> None:
        self.headers = request.headers
        client = request.scope.get("client")
        if isinstance(client, (tuple, list)) and client:
            self.client_address = (client[0], client[1] if len(client) > 1 else 0)
        else:
            self.client_address = ("", 0)


def _raw_path(request: Request) -> str:
    raw = request.scope.get("raw_path")
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).decode("latin-1").split("?", 1)[0]
    return str(request.scope.get("path") or "/").split("?", 1)[0]


def _query(request: Request) -> dict[str, list[str]]:
    qs = bytes(request.scope.get("query_string") or b"").decode("latin-1")
    return urllib.parse.parse_qs(qs)


def _first(params: dict[str, list[str]], key: str, default: str = "") -> str:
    values = params.get(key)
    return values[0] if values else default


def _cookie(request: Request) -> str:
    return request.headers.get("Cookie", "")


def _check_auth(request: Request) -> Response | None:
    view = _AuthRequest(request)
    if auth._auth_ok(view):
        return None
    if _raw_path(request).startswith("/api/"):
        return _json(auth.unauthorized_body(view), 401)
    return Response(status_code=302, headers={"Location": auth.login_location(view, _raw_path(request))})


async def _require(request: Request, perm: str) -> Response | None:
    err = _check_auth(request)
    if err is not None:
        return err
    if await asyncio.to_thread(auth.has_permission, _AuthRequest(request), perm):
        return None
    return _json({"error": "forbidden", "need": perm}, 403)



def _feature_gate(key: str) -> Response | None:
    if features.is_enabled(key):
        return None
    return _json({"error": "feature_disabled", "feature": key}, 403)


async def _read_limited_body(request: Request, limit: int | None = None
                              ) -> tuple[bytes | None, Response | None]:
    raw, error = await http_common.read_limited_body(
        request, JSON_MAX_BODY if limit is None else limit)
    if error == "too_large":
        return None, _json({"error": "Request body too large"}, 413)
    if error is not None:
        return None, _json({"error": "Invalid Content-Length"}, 400)
    return raw, None


async def _json_body(request: Request, limit: int | None = None
                     ) -> tuple[Any, Response | None]:
    raw, err = await _read_limited_body(request, limit=limit)
    if err is not None:
        return None, err
    try:
        return json.loads(raw or b"{}"), None
    except Exception:
        return None, _json({"error": "Bad request"}, 400)


async def _object_body(request: Request, limit: int | None = None
                       ) -> tuple[dict | None, Response | None]:
    body, err = await _json_body(request, limit=limit)
    if err is not None:
        return None, err
    if not isinstance(body, dict):
        return None, _json({"error": "Bad request"}, 400)
    return body, None


def _visible_printer_ids_sync(view: _AuthRequest) -> set[str]:
    if not auth.AUTH_ENABLED:
        return set(state.printers)
    user = auth.current_user(view)
    if not user:
        return set(state.printers)
    return users.visible_printer_ids(user, list(state.printers))


def _can_see_printer_sync(view: _AuthRequest, printer_id: str) -> bool:
    if not auth.AUTH_ENABLED:
        return True
    user = auth.current_user(view)
    if not user:
        return True
    return users.can_see_printer(user, printer_id)


def _visible_history_printer_ids_sync(view: _AuthRequest) -> set[str] | None:
    if not auth.AUTH_ENABLED:
        return None
    user = auth.current_user(view)
    if not user:
        return None
    candidates = persistence.history_printer_ids() | set(state.printers)
    return users.visible_printer_ids(user, candidates)


def _visible_history_sync(view: _AuthRequest, history: list) -> list:
    visible = _visible_history_printer_ids_sync(view)
    if visible is None:
        return history
    return [e for e in history
            if not e.get("printer_id") or e.get("printer_id") in visible]


def _token_printer_scope_sync(view: _AuthRequest):
    if not auth.AUTH_ENABLED:
        return users.ALL_PRINTERS
    user = auth.current_user(view)
    if not user:
        return users.ALL_PRINTERS
    return users.printer_scope_for(user, state.printers)


def _server_settings_readonly() -> dict:
    """Server network/auth settings, shown read-only in the settings UI."""
    return {
        "HTTP_PORT":     os.getenv("HTTP_PORT", "8080"),
        "HTTPS_PORT":    os.getenv("HTTPS_PORT", "8443"),
        "WS_PORT":       os.getenv("WS_PORT", "8765"),
        "WSS_PORT":      os.getenv("WSS_PORT", "8766"),
        "HTTPS_ENABLED": os.getenv("HTTPS_ENABLED", "true"),
        "AUTH_ENABLED":  os.getenv("AUTH_ENABLED", "true"),
        "DATA_DIR":      str(persistence.DATA_DIR),
    }


# ── account, setup and features ─────────────────────────────────────────────

def _me_profile_sync(view: _AuthRequest) -> dict:
    user = auth.current_user(view)
    ids = _visible_printer_ids_sync(view)
    if auth.AUTH_ENABLED and user:
        u = users.get_user(user)
        roles = {r["name"]: r for r in users.list_roles()}
        role = roles.get((u or {}).get("role", ""))
        perms = users.permissions_for(user)
    else:
        role = None
        perms = set(users.PERMISSION_KEYS)
    own = push.user_event_choices(user) if user else None
    if own is not None:
        events_on = sum(1 for v in own.values() if v)
    else:
        events_on = sum(
            1 for v in push.load_notif_settings().values()
            if isinstance(v, dict) and v.get("enabled"))
    visible = [{"id": pid, "name": p.name} for pid, p in state.printers.items()
               if pid in ids]
    history = _visible_history_sync(view, persistence.load_history())
    return me.profile(
        user, role=role, permission_labels=dict(users.PERMISSIONS), permissions=perms,
        printers=sorted(visible, key=lambda x: x["name"].lower()),
        all_printers=len(visible) == len(state.printers),
        jobs=job_queue.list_jobs(),
        commands=control.read_log(ids, {pid: p.name for pid, p in state.printers.items()},
                                  limit=200),
        subs=list(push._push_subs),
        history=history,
        events_own=own is not None, events_on=events_on,
        channels_on=len(user_channels.active(user)) if user else 0,
        sessions=auth.user_session_count(user) if user else 0)


def _features_sync() -> list[dict]:
    return features.describe_all()


def _patch_features_sync(body: dict) -> tuple[int, Any]:
    key = body.get("key")
    enabled = body.get("enabled")
    if not isinstance(key, str) or not isinstance(enabled, bool):
        return 400, {"error": 'Expected {"key": str, "enabled": bool}'}
    try:
        cascaded = features.set_enabled(key, enabled)
    except features.FeatureError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True, "features": features.describe_all(), "cascaded": cascaded}


def _broadcast_features(features_list: list[dict]) -> None:
    loop = http_common.ws_loop()
    if loop is not None:
        asyncio.run_coroutine_threadsafe(
            state.broadcast_to_browsers(
                {"type": "features_changed", "features": features_list}),
            loop,
        )


def _onboarding_update_sync(body: Any) -> tuple[int, Any]:
    done = body.get("done") if isinstance(body, dict) else None
    if not isinstance(done, bool):
        return 400, {"error": '"done" must be true or false'}
    onboarding.set_done(done)
    return 200, onboarding.status()


# ── notifications, push subscriptions and own channels ──────────────────────

def _notification_settings_get_sync(can_manage: bool) -> dict:
    data = dict(push.load_notif_settings())
    data["plugin_notifications"] = plugin_host.host.notify_metadata(shared=True)
    data["channels"] = channel_settings.describe_shared_channels(summary=not can_manage)
    data["fields"] = [f for f in config.describe_all()
                      if str(f.get("key", "")).startswith("notify.")]
    return data


def _save_notification_settings_sync(body: dict) -> None:
    s = dict(body)
    s.pop("plugin_notifications", None)
    s.pop("channels", None)
    s.pop("fields", None)
    existing = push.load_notif_settings()
    for key, value in existing.items():
        if key.startswith(notify.PLUGIN_EVENT_PREFIX) and key not in s:
            s[key] = value
    save_notif_settings(s)


def _plugin_notification_events_sync(user: str | None = None) -> set[str]:
    return {t["event"] for p in plugin_host.host.notify_metadata(user=user)
            for t in p["templates"]}


def _shared_notifications_sync() -> dict:
    return {
        "events": dict(push.load_notif_settings()),
        "plugin_notifications": plugin_host.host.notify_metadata(shared=True),
    }


def _shared_notifications_set_sync(body: Any) -> tuple[int, Any]:
    if not isinstance(body, dict) or not isinstance(body.get("events"), dict):
        return 400, {"error": 'Expected {"events": {...}}'}
    valid = set(notify.EVENT_SETTING.values()) | _plugin_notification_events_sync()
    current = push.load_notif_settings()
    events = dict(current)
    for key, value in body["events"].items():
        if key not in valid:
            return 400, {"error": f"unknown event {key!r}"}
        if not isinstance(value, dict):
            return 400, {"error": f"event {key!r} must be an object"}
        unknown = set(value) - {"enabled", "image", "threshold", "minutes", "layer"}
        if unknown:
            return 400, {"error": f"unknown field {sorted(unknown)[0]!r} for event {key!r}"}
        entry = dict(current.get(key) or {})
        for flag in ("enabled", "image"):
            if flag in value:
                if not isinstance(value[flag], bool):
                    return 400, {"error": f"{flag} must be true or false"}
                entry[flag] = value[flag]
        for param in ("threshold", "minutes", "layer"):
            if param in value:
                raw = value[param]
                if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                    return 400, {"error": f"{param} must be a number"}
                entry[param] = raw
        events[key] = entry
    push.save_notif_settings(events)
    return 200, {"ok": True}


def _my_notifications_sync(user: str) -> dict:
    own = push.user_event_choices(user) if user else None
    shared = push.load_notif_settings()
    keys = sorted(set(notify.EVENT_SETTING.values())
                  | _plugin_notification_events_sync())
    return {
        "user": user,
        "custom": own is not None,
        "events": ({k: push.user_wants(user, k, shared) for k in keys} if user else
                   {k: bool((shared.get(k) or {}).get("enabled")) for k in keys}),
        "plugin_notifications": plugin_host.host.notify_metadata(user=user),
    }


def _my_notifications_set_sync(user: str, raw: bytes | None) -> tuple[int, Any]:
    if not user:
        return 400, {"error": "Sign in with an account to choose your own notifications."}
    try:
        body = json.loads(raw or b"{}")
    except Exception:
        return 400, {"error": "Bad request"}
    if not isinstance(body, dict):
        return 400, {"error": "Expected a JSON object"}
    events = body.get("events")
    if events is not None and not isinstance(events, dict):
        return 400, {"error": "events must be an object"}
    valid = set(notify.EVENT_SETTING.values()) | _plugin_notification_events_sync()
    push.save_user_event_choices(
        user, None if events is None else
        {k: bool(v) for k, v in events.items() if k in valid})
    return 200, {"ok": True}


def _my_channels_user_sync(view: _AuthRequest) -> tuple[str | None, int, Any]:
    user = auth.current_user(view)
    if not user:
        return None, 400, {
            "error": "Sign in with an account to set up your own channels."}
    if not users.has_permission(user, user_channels.PERMISSION):
        return None, 403, {"error": "forbidden", "need": user_channels.PERMISSION}
    return user, 200, None


def _my_channels_get_sync(view: _AuthRequest) -> tuple[int, Any]:
    user, status, error = _my_channels_user_sync(view)
    if user is None:
        return status, error
    try:
        return 200, {"channels": user_channels.describe(user)}
    except destinations.DestinationConflict as e:
        return 409, _destination_error_payload(e)


def _my_channels_update_sync(view: _AuthRequest, raw: bytes | None) -> tuple[int, Any]:
    user, status, error = _my_channels_user_sync(view)
    if user is None:
        return status, error
    try:
        body = json.loads(raw or b"{}")
        values, clear = body.get("values") or {}, body.get("clear") or []
        if not isinstance(values, dict) or not isinstance(clear, list):
            raise ValueError("Bad request.")
        enabled = body.get("enabled")
        user_channels.update(user, str(body.get("channel", "")),
                             None if enabled is None else bool(enabled), values, clear)
    except destinations.DestinationConflict as e:
        return 409, _destination_error_payload(e)
    except ValueError as e:
        return 400, {"error": str(e)}
    except Exception:
        return 400, {"error": "Bad request"}
    try:
        channels = user_channels.describe(user)
    except destinations.DestinationConflict as e:
        return 409, _destination_error_payload(e)
    return 200, {"ok": True, "channels": channels}


def _my_channel_test_sync(channel: str, view: _AuthRequest) -> tuple[int, Any]:
    user, status, error = _my_channels_user_sync(view)
    if user is None:
        return status, error
    entry = channel_settings.find_channel(channel)
    if entry is None or not entry.get("active") or not entry.get("user_configuration"):
        return 404, {"error": "Not found"}
    try:
        data = channel_settings.user_channel(entry, user)
        configured = data.user_configured(user)
    except destinations.DestinationConflict as e:
        return 409, _destination_error_payload(e)
    if not configured:
        spec = channel_settings.channel_spec(entry)
        message = "Fill in the channel's settings first."
        if spec.user_help:
            message = f"{message} {spec.user_help}"
        return 400, {"ok": False, "message": message}
    try:
        notify.send_test(channel, user=user)
    except destinations.DestinationConflict as e:
        return 409, {"error": str(e)}
    except notifiers.NotifierError as e:
        return 502, {"ok": False, "message": str(e)}
    except Exception as e:
        return 502, {"ok": False,
                     "message": diagnostics.redact(f"{type(e).__name__}: {e}")}
    return 200, {"ok": True, "message": "Sent. Check your " + channel + "."}


def _shared_channel_update_sync(channel: str, values: dict, clear: list) -> tuple[int, Any]:
    try:
        changed = channel_settings.update_shared_channel(channel, values, clear)
    except destinations.DestinationConflict as e:
        return 409, _destination_error_payload(e)
    except channel_settings.ChannelSettingsError as e:
        return 400, {"error": str(e)}
    except plugin_data.PluginDataError as e:
        return 400, {"error": str(e)}
    except plugin_manifest.PluginError as e:
        return 400, {"error": str(e)}
    try:
        view = channel_settings.describe_shared_channel(channel)
    except destinations.DestinationConflict as e:
        return 409, _destination_error_payload(e)
    return 200, {"ok": True, "changed": changed, "channel": view}


def _destination_error_payload(e: Exception) -> dict:
    out: dict[str, Any] = {"error": str(e)}
    if isinstance(e, destinations.DestinationConflict):
        if e.borrowers:
            out["borrowers"] = e.borrowers
        if e.commands:
            out["commands"] = e.commands
    return out


def _destinations_error(e: Exception) -> tuple[int, dict]:
    if isinstance(e, destinations.DestinationConflict):
        return 409, _destination_error_payload(e)
    if isinstance(e, destinations.DestinationNotFound):
        return 404, {"error": str(e)}
    return 400, {"error": str(e)}


def _transports_get_sync(include_admin: bool = False) -> dict:
    return {"transports": destinations.transport_catalog(include_admin=include_admin)}


def _transport_update_sync(transport: str, body: Any) -> tuple[int, Any]:
    if not isinstance(body, dict) or "commands_destination_id" not in body:
        return 400, {"error": 'Expected {"commands_destination_id": id or null}'}
    if set(body) != {"commands_destination_id"}:
        return 400, {"error": "Only commands_destination_id can be changed here."}
    value = body.get("commands_destination_id")
    if value is not None and not isinstance(value, str):
        return 400, {"error": "commands_destination_id must be a string or null"}
    try:
        destinations.set_commands_destination(transport, value or None)
    except destinations.DestinationError as e:
        return _destinations_error(e)
    meta = destinations.transport_meta(transport)
    if meta is None:
        return 404, {"error": "Transport not found"}
    return 200, meta


def _destinations_get_sync(owner: str = "") -> dict:
    return {"destinations": destinations.list_destinations(owner)}


def _body_bool(body: dict, key: str, default: bool | None = None) -> bool | None:
    if key not in body:
        return default
    if not isinstance(body[key], bool):
        raise ValueError(f"{key} must be true or false")
    return body[key]


def _body_values(body: dict, *, required: bool = False) -> dict:
    if "values" not in body:
        if required:
            return {}
        return {}
    if not isinstance(body["values"], dict):
        raise ValueError("values must be an object")
    return body["values"]


def _body_clear(body: dict) -> list[str]:
    if "clear" not in body:
        return []
    raw = body["clear"]
    if not isinstance(raw, list) or any(not isinstance(k, str) for k in raw):
        raise ValueError("clear must be a list of field names")
    return raw


def _destination_create_sync(owner: str, body: Any) -> tuple[int, Any]:
    if not isinstance(body, dict):
        return 400, {"error": "Expected a JSON object"}
    try:
        transport_key = body.get("transport", "")
        name = body.get("name", "")
        if not isinstance(transport_key, str) or not isinstance(name, str):
            raise ValueError("transport and name must be strings")
        dest, _changed = destinations.create_destination(
            transport_key, name, owner=owner,
            enabled=_body_bool(body, "enabled", True) is True,
            share_credentials=_body_bool(body, "share_credentials", False) is True,
            use_shared_credentials=_body_bool(
                body, "use_shared_credentials", False) is True,
            values=_body_values(body, required=True))
    except destinations.DestinationError as e:
        return _destinations_error(e)
    except ValueError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True, "destination": destinations.describe(dest)}


def _destination_update_sync(owner: str, dest_id: str, body: Any) -> tuple[int, Any]:
    if not isinstance(body, dict):
        return 400, {"error": "Expected a JSON object"}
    try:
        name = body.get("name") if "name" in body else None
        if name is not None and not isinstance(name, str):
            raise ValueError("name must be a string")
        dest, _changed = destinations.update_destination(
            dest_id, owner=owner,
            name=name,
            enabled=_body_bool(body, "enabled"),
            share_credentials=_body_bool(body, "share_credentials"),
            use_shared_credentials=_body_bool(body, "use_shared_credentials"),
            values=_body_values(body),
            clear=_body_clear(body),
            confirm_borrowers=_body_bool(body, "confirm_borrowers", False) is True)
    except destinations.DestinationError as e:
        return _destinations_error(e)
    except ValueError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True, "destination": destinations.describe(dest)}


def _destination_delete_sync(owner: str, dest_id: str, confirm: bool) -> tuple[int, Any]:
    try:
        result = destinations.delete_destination(
            dest_id, owner=owner, confirm_borrowers=confirm)
    except destinations.DestinationError as e:
        return _destinations_error(e)
    return 200, result


def _destination_test_sync(owner: str, dest_id: str) -> tuple[int, Any]:
    dest = destinations.get_destination(dest_id, owner)
    if dest is None:
        return 404, {"error": "Destination not found"}
    view = destinations.describe(dest)
    if not view["available"]:
        return 403, {"error": "channel_disabled", "channel": dest.transport}
    if not view["configured"]:
        return 400, {"ok": False,
                     "message": view.get("reason") or "Fill in this destination's settings first."}
    n = notify.test_notification()
    try:
        notifiers.send_destination(dest, n)
    except notifiers.NotifierError as e:
        return 502, {"ok": False, "message": str(e)}
    except Exception as e:
        return 502, {"ok": False,
                     "message": diagnostics.redact(f"{type(e).__name__}: {e}")}
    return 200, {"ok": True, "message": "Sent. Check your " + dest.transport + "."}


def _push_test_sync(owner: str) -> tuple[int, Any]:
    if not WEBPUSH_AVAILABLE:
        return 503, {"error": "Web Push not available on server"}
    if not has_subscriptions(owner):
        return 400, {"error": "No push subscriptions registered"}
    send_push_all("Spooler — Test notification", "Push notifications are working!",
                  owner=owner)
    return 200, {"ok": True}


def _push_subscribe_sync(body: dict, owner: str, device: str) -> tuple[int, Any]:
    try:
        add_subscription(body, owner=owner, device=device)
    except ValueError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True}


def _push_unsubscribe_sync(body: dict) -> None:
    remove_subscription(body.get("endpoint", ""))


# ── users, roles and API keys ───────────────────────────────────────────────

def _users_list_sync(view: _AuthRequest) -> dict:
    return {"users": users.list_users(), "current": auth.current_user(view)}


def _users_create_sync(body: dict) -> tuple[int, Any]:
    try:
        u = users.create_user(body.get("username", ""), body.get("password", ""),
                              body.get("role", ""), printers=body.get("printers"))
    except ValueError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True, "user": u}


def _users_update_sync(username: str, body: dict, cookie: str) -> tuple[int, Any]:
    try:
        if body.get("password"):
            users.set_password(username, body["password"])
            auth.sign_out_other_sessions(username, auth._parse_sid(cookie), reason="password_changed")
        if body.get("role"):
            users.set_role(username, body["role"])
        if "printers" in body:
            users.set_user_printers(username, body["printers"])
    except ValueError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True, "user": users.get_user(username)}


def _users_delete_sync(username: str) -> tuple[int, Any]:
    try:
        users.delete_user(username)
        auth.sign_out_other_sessions(username, "", reason="account_removed")
        push.remove_owner(username)
        user_channels.remove_user(username)
        api_tokens.revoke_for_owner(username)
    except ValueError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True}


def _roles_list_sync() -> dict:
    return {"roles": users.list_roles(),
            "permissions": [{"key": k, "label": lbl} for k, lbl in users.PERMISSIONS]}


def _roles_create_sync(body: dict) -> tuple[int, Any]:
    try:
        r = users.create_role(body.get("name", ""), body.get("permissions", []),
                              body.get("label", ""),
                              printers=body.get("printers", users.ALL_PRINTERS))
    except ValueError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True, "role": r}


def _roles_update_sync(name: str, body: dict) -> tuple[int, Any]:
    try:
        users.update_role(name, permissions=body.get("permissions"),
                          label=body.get("label"), printers=body.get("printers"))
    except ValueError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True}


def _roles_delete_sync(name: str) -> tuple[int, Any]:
    try:
        users.delete_role(name)
    except ValueError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True}


def _tokens_list_sync(view: _AuthRequest) -> dict:
    manager = auth.has_permission(view, "apitokens.manage")
    user = auth.current_user(view) or None
    tokens = [t for t in api_tokens.list_tokens()
              if api_tokens.owned_by(t, user, manager)]
    return {"tokens": tokens, "max": api_tokens.MAX_TOKENS}


def _token_create_sync(view: _AuthRequest, raw: bytes | None) -> tuple[int, Any]:
    try:
        body = json.loads(raw or b"{}")
        scope = str(body.get("scope", "read"))
        if not all(auth.has_permission(view, p)
                   for p in api_tokens.ALIASES.get(scope, ())):
            return 403, {"error": "You can't make a key that does more than you may do"}
        printers = _token_printer_scope_sync(view)
        printer = body.get("printer")
        if printer is not None:
            printer = str(printer)
            if printer not in state.printers or (
                    printers != users.ALL_PRINTERS and printer not in printers):
                raise ValueError("No such printer.")
            printers = [printer]
        if scope == "print.start":
            if printer is None:
                raise ValueError("A key that sends to a printer needs a printer.")
            if "upload" not in (state.printers[printer].to_dict().get("capabilities") or []):
                raise ValueError("This printer can't receive files from Spooler.")
        key, record = api_tokens.create(str(body.get("name", "")), scope,
                                        printers=printers,
                                        owner=auth.current_user(view) or None)
    except ValueError as e:
        return 400, {"error": str(e)}
    except Exception:
        return 400, {"error": "Bad request"}
    return 200, {"key": key, "token": record}


def _token_rotate_sync(token_id: str, view: _AuthRequest) -> tuple[int, Any]:
    manager = auth.has_permission(view, "apitokens.manage")
    user = auth.current_user(view) or None
    record = api_tokens.get_token(token_id)
    if record is None or not api_tokens.owned_by(record, user, manager):
        return 404, {"error": "No such key"}
    if not all(auth.has_permission(view, p) for p in api_tokens.scopes_of(record)):
        return 403, {"error": "You can't make a key that does more than you may do"}
    allowed = _token_printer_scope_sync(view)
    old_printers = record.get("printers")
    if allowed != users.ALL_PRINTERS and (
            old_printers in (None, users.ALL_PRINTERS)
            or not isinstance(old_printers, (list, tuple))
            or any(str(p) not in allowed for p in old_printers)):
        return 403, {"error": "You can't make a key that does more than you may do"}
    try:
        result = api_tokens.rotate(token_id, owner=user, by=user,
                                   manage_all=manager)
    except ValueError as e:
        return 400, {"error": str(e)}
    if result is None:
        return 404, {"error": "No such key"}
    key, new, old = result
    return 200, {"key": key, "token": new, "previous": old}


def _token_revoke_sync(token_id: str, view: _AuthRequest) -> tuple[int, Any]:
    ok = api_tokens.revoke(
        token_id, by=auth.current_user(view) or None,
        manage_all=auth.has_permission(view, "apitokens.manage"))
    return (200, {"ok": True}) if ok else (404, {"error": "No such key"})


# ── plugins ─────────────────────────────────────────────────────────────────

def _plugin_error(exc: Exception) -> Response:
    if isinstance(exc, (plugin_data.PluginDataError, plugin_manifest.PluginError,
                        plugin_notifications.NotifyError)):
        return _json({"error": str(exc)}, 400)
    if isinstance(exc, (plugin_host.PluginInUse, plugin_host.PluginRequired,
                        plugin_host.PluginBundled)):
        return _json({"error": str(exc)}, 409)
    log.error("[Plugins] request failed: %s", diagnostics.redact(str(exc)),
              exc_info=(type(exc), exc, exc.__traceback__))
    return _json(
        {"error": f"Plugin settings failed: {diagnostics.redact(str(exc))}"}, 500)


def _plugin_list_sync(include_settings: bool) -> dict:
    views = plugin_host.host.list_settings_views()
    if not include_settings:
        # Installers without settings.manage get the catalog and state needed
        # to install, enable and remove plugins, not the settings form's data.
        views = [{**view, "groups": [], "fields": [], "actions": []} for view in views]
    return {
        "plugins": views,
        "refused": plugin_host.host.refused_plugins(),
        "upload_enabled": plugin_install.upload_enabled() and auth.AUTH_ENABLED,
    }


def _plugin_settings_get_sync(plugin_id: str) -> dict:
    return plugin_host.host.settings_view(plugin_id)


def _plugin_settings_patch_sync(plugin_id: str, values: Any, clear: Any) -> dict:
    changed = plugin_host.host.patch_settings(plugin_id, values, clear)
    view = plugin_host.host.settings_view(plugin_id)
    return {"ok": True, "changed": changed, "settings": view}


def _plugin_notify_patch_sync(plugin_id: str, body: dict) -> tuple[int, Any]:
    if set(body) != {"enabled"} or not isinstance(body.get("enabled"), bool):
        return 400, {"error": 'Expected {"enabled": true or false}'}
    try:
        enabled = plugin_host.host.set_notify_consent(plugin_id, body["enabled"])
    except plugin_host.PluginNotFound:
        return 404, {"error": "Plugin not found"}
    return 200, {"ok": True, "plugin_id": plugin_id, "enabled": enabled}


def _plugin_resolve_sync(plugin_id: str, action_key: str,
                         printer_id: str | None, print_id: str | None):
    return plugin_host.host.resolve_action(
        plugin_id, action_key, printer_id=printer_id, print_id=print_id)


def _plugin_stage_upload_sync(body_path: Path, boundary: bytes) -> dict:
    with tempfile.TemporaryDirectory(prefix="spooler-plugin-zip-") as td:
        _fields, found = slicer_upload.split_multipart(
            body_path, boundary, Path(td), max_field=plugin_install.MAX_FIELD_BYTES)
        if found is None:
            raise plugin_install.PluginInstallError("Choose a .zip file.")
        filename, zip_path = found
        return plugin_install.stage(plugin_host.host, zip_path, filename)


def _plugin_discard_sync(token: str) -> bool:
    return plugin_install.discard(token)


# ── integrations, updates and dataset labels ────────────────────────────────

def _integrations_get_sync() -> dict:
    channel_keys = list(notifiers.CHANNELS)
    channel_keys += [entry["key"] for entry in channel_settings.channel_catalog()]
    keys = tuple(dict.fromkeys(("spoolman", "spaghetti", *channel_keys)))
    return {
        "fields": config.describe_all(),
        "tests": {k: config.last_test_result(k) for k in keys},
        "server_settings": _server_settings_readonly(),
    }


def _patch_integrations_sync(body: dict) -> tuple[int, Any]:
    values = body.get("values", {})
    clear_keys = body.get("clear", [])
    if not isinstance(values, dict) or not isinstance(clear_keys, list):
        return 400, {"error": 'Expected {"values": {...}, "clear": [...]}'}
    errors: dict[str, str] = {}
    # Quiet-hours start and end must differ, but swapping them in one save
    # must work, so check the final pair together and skip the per-key check.
    batch_pair = "quiet_hours.start" in values and "quiet_hours.end" in values
    if batch_pair:
        final_tz = values.get("quiet_hours.timezone", config.get("quiet_hours.timezone"))
        try:
            quiet_hours.parse_window(
                str(values["quiet_hours.start"]).strip(),
                str(values["quiet_hours.end"]).strip(),
                str(final_tz or ""))
        except ValueError as e:
            return 400, {"error": str(e)}
    for key, value in values.items():
        field = config.FIELDS.get(key)
        if field is None:
            errors[key] = "Unknown field"
            continue
        if field.type == "secret" and value == "":
            continue  # blank secret field on save means "leave unchanged"
        try:
            config.set(
                key, value,
                check_pair=not (batch_pair and key in (
                    "quiet_hours.start", "quiet_hours.end")))
        except config.ConfigError as e:
            errors[key] = str(e)
    for key in clear_keys:
        try:
            config.clear(key)
        except config.ConfigError as e:
            errors[key] = str(e)
    if errors:
        return 400, {"error": "Some fields could not be updated", "fields": errors}
    return 200, {"ok": True, "fields": config.describe_all()}


def _test_spoolman_sync() -> tuple[int, Any]:
    result = test_spoolman_connection()
    config.record_test_result("spoolman", result["ok"], result["message"])
    return 200, result


def _test_spaghetti_sync() -> tuple[int, Any]:
    jpeg = None
    for p in list(state.printers.values()):
        if p.camera_url and p.connected:
            jpeg = grab_jpeg(p.camera_url)
            if jpeg:
                break
    result = spaghetti.test_connection(jpeg)
    config.record_test_result("spaghetti", result["ok"], result["message"])
    return 200, result


def _test_notifier_sync(channel: str) -> tuple[int, Any]:
    meta = channel_settings.channel_meta(channel)
    if meta is None:
        return 404, {"error": "Not found"}
    if meta.get("core"):
        feature = notifiers.CHANNELS[channel][0]
        if not features.is_enabled(feature):
            return 403, {"error": "feature_disabled", "feature": feature}
    else:
        if not meta.get("active") and not meta.get("enabled"):
            return 403, {"error": "channel_disabled", "channel": channel}
        if not meta.get("enabled") or meta.get("state") != "started":
            return 403, {"error": "channel_disabled", "channel": channel}
    ok, message = True, "Test message sent."
    if not meta.get("core") and not meta.get("configured"):
        ok, message = False, "Fill in the channel's settings first."
    else:
        try:
            notify.send_test(channel)
        except notifiers.NotifierError as e:
            ok, message = False, str(e)
        except Exception as e:
            ok, message = False, diagnostics.redact(f"{type(e).__name__}: {e}")
    config.record_test_result(channel, ok, message)
    return 200, {"ok": ok, "message": message}


def _update_skip_sync(raw: bytes | None) -> tuple[int, Any]:
    try:
        body = json.loads(raw or b"{}")
        update_check.skip(str(body.get("version") or ""))
    except Exception:
        return 400, {"error": "Bad request"}
    return 200, {"ok": True}


def _dataset_label_sync(view: _AuthRequest, raw: bytes | None) -> tuple[int, Any]:
    try:
        body = json.loads(raw or b"{}")
        printer = state.printers.get(body.get("printer_id"))
    except Exception:
        return 400, {"error": "Bad request"}
    if printer is None or not _can_see_printer_sync(view, printer.id):
        return 404, {"error": "Unknown printer"}
    try:
        dataset.label_now(printer, body.get("label"))
    except dataset.DatasetError as e:
        return 409, {"error": str(e)}
    return 200, {"ok": True}


# ── service logbook ─────────────────────────────────────────────────────────

def _service_overview_sync(view: _AuthRequest) -> dict:
    user = auth.current_user(view) if auth.AUTH_ENABLED else ""
    visible = None
    if user:
        candidates = (set(state.printers) | service_log.printer_ids()
                      | persistence.history_printer_ids())
        visible = users.visible_printer_ids(user, candidates)
    return service_log.overview({
        p.id: {"name": p.name, "type": p.printer_type}
        for p in state.printers.values()
    }, visible=visible)


def _service_post_sync(view: _AuthRequest, what: str, body: dict) -> tuple[int, Any]:
    try:
        # The service layer validates and raises ServiceError for missing
        # fields; an absent JSON value is the same as an empty one.
        printer_id = str(body.get("printer_id") or "")
        if printer_id and not _can_see_printer_sync(view, printer_id):
            return 404, {"error": "Printer not found"}
        if what == "hours":
            item: dict[str, Any] = {
                "hours": service_log.set_print_hours(printer_id, body.get("hours"))}
        elif what == "tasks":
            item = service_log.add_task(
                printer_id, str(body.get("name") or ""), body.get("interval"),
                str(body.get("kind") or "other"), str(body.get("unit") or "hours"))
        else:
            item = service_log.add_log(
                printer_id, str(body.get("kind") or ""),
                str(body.get("note") or ""), body.get("date"), body.get("task_id"))
    except service_log.ServiceError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True, "item": item}


def _service_delete_sync(view: _AuthRequest, what: str, item_id: str) -> tuple[int, Any]:
    printer_id = service_log.item_printer_id(what, item_id)
    if printer_id is None:
        return 404, {"error": "Not found"}
    if printer_id and not _can_see_printer_sync(view, printer_id):
        return 404, {"error": "Not found"}
    ok = (service_log.delete_task(item_id) if what == "tasks"
          else service_log.delete_log(item_id) if what == "log" else False)
    return (200, {"ok": True}) if ok else (404, {"error": "Not found"})


# ── backups and restore ─────────────────────────────────────────────────────

def _iter_file(path: Path):
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            yield chunk


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _create_backup_temp(include_secrets: bool, include_plugin_secrets: bool,
                        include_files: bool) -> tuple[Path | None, dict | None, str | None]:
    tmp_fd, tmp_name = tempfile.mkstemp(suffix=".zip")
    os.close(tmp_fd)
    try:
        manifest = backup.create_backup_zip(
            Path(tmp_name), include_secrets=include_secrets,
            include_files=include_files,
            include_plugin_secrets=include_plugin_secrets)
    except Exception as e:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        return None, None, f"Backup failed: {e}"
    return Path(tmp_name), manifest, None


def _backup_file_sync(name: str) -> bytes | None:
    if name not in {b["name"] for b in backup.list_auto_backups()}:
        return None
    return (backup.BACKUP_DIR / name).read_bytes()


def _restore_sync(body: bytes) -> tuple[int, Any, bool]:
    tmp_fd, tmp_name = tempfile.mkstemp(suffix=".zip")
    try:
        with os.fdopen(tmp_fd, "wb") as f:
            f.write(body)
        manifest = backup.restore_from_zip(Path(tmp_name))
    except backup.RestoreError as e:
        return 400, {"error": str(e)}, False
    except Exception as e:
        return 500, {"error": f"Restore failed: {e}"}, False
    finally:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
    return 200, {
        "ok": True,
        "manifest": manifest,
        "message": "Restored. Spooler is restarting — reload this page in a few seconds.",
    }, True


def _schedule_restart() -> None:
    # In-memory state (loaded printer connections and their live asyncio
    # tasks, the cached VAPID key, auth sessions) cannot be swept out from
    # under a running process; a controlled restart picks up restored files.
    threading.Timer(1.0, lambda: os._exit(0)).start()


# ── diagnostics and storage ─────────────────────────────────────────────────

def _diagnostics_sync(view: _AuthRequest, printer: str) -> bytes:
    maintenance = auth.has_permission(view, "maintenance")
    visible = _visible_printer_ids_sync(view)
    storage = (storage_inventory.build_report(visible_printer_ids=visible)
               if maintenance else None)
    return diagnostics.build_report(
        printer, visible,
        include_logs=maintenance,
        plugins=plugin_host.host.status() if maintenance else None,
        include_plugin_records=maintenance,
        storage=storage,
    ).encode("utf-8")


def _storage_sync(view: _AuthRequest) -> dict:
    return storage_inventory.build_report(
        visible_printer_ids=_visible_printer_ids_sync(view))


# ── OpenAPI router ──────────────────────────────────────────────────────────

router = APIRouter()


@router.get("/api/me", response_model=MeProfile, tags=["account"],
            summary="The signed-in user's own profile and print statistics",
            responses=ERROR_RESPONSES)
async def me_get(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    return _json(await asyncio.to_thread(_me_profile_sync, _AuthRequest(request)))


@router.delete("/api/me/devices/{device_id}", response_model=OkResponse, tags=["account"],
               summary="Remove one of the signed-in user's own push devices",
               responses=ERROR_RESPONSES)
async def me_device_delete(request: Request, device_id: str) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    view = _AuthRequest(request)

    def work() -> tuple[int, Any]:
        user = auth.current_user(view)
        before = len(push._push_subs)
        push._push_subs[:] = [
            x for x in push._push_subs
            if not (x.get("owner", "") == user
                    and me.device_id(x.get("endpoint", "")) == device_id)]
        if len(push._push_subs) == before:
            return 404, {"error": "No such device"}
        push._save_subs()
        return 200, {"ok": True}

    status, data = await asyncio.to_thread(work)
    return _json(data, status)


@router.post("/api/me/sign-out-others", response_model=SignedOutOthersResponse,
             tags=["account"], summary="Sign out the user's other sessions",
             responses=ERROR_RESPONSES)
async def me_sign_out_others(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    view = _AuthRequest(request)
    user = auth.current_user(view)
    if not user:
        return _json({"error": "Not signed in"}, 400)
    n = await asyncio.to_thread(
        auth.sign_out_other_sessions, user, auth._parse_sid(_cookie(request)))
    return _json({"ok": True, "signed_out": n})


@router.get("/api/features", response_model=list[FeatureInfo], tags=["account"],
            summary="List Spooler's feature flags", responses=ERROR_RESPONSES)
async def features_get(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    return _json(await asyncio.to_thread(_features_sync))


@router.patch("/api/features", response_model=FeatureUpdateResponse, tags=["account"],
              summary="Turn a feature flag on or off",
              openapi_extra=_request_body(FeatureUpdateRequest, required=True),
              responses=ERROR_RESPONSES)
async def features_patch(request: Request) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    body, err = await _object_body(request)
    if err is not None:
        return err
    assert body is not None
    status, data = await asyncio.to_thread(_patch_features_sync, body)
    if status == 200:
        _broadcast_features(data["features"])
    return _json(data, status)


@router.get("/api/onboarding", response_model=OnboardingStatus, tags=["account"],
            summary="First-run setup checklist", responses=ERROR_RESPONSES)
async def onboarding_get(request: Request) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    return _json(await asyncio.to_thread(onboarding.status))


@router.post("/api/onboarding", response_model=OnboardingStatus, tags=["account"],
             summary="Finish, dismiss or reopen the setup checklist",
             openapi_extra=_request_body(OnboardingUpdateRequest, required=True),
             responses=ERROR_RESPONSES)
async def onboarding_post(request: Request) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    raw, err = await _read_limited_body(request)
    if err is not None:
        return err
    try:
        body: Any = json.loads(raw or b"{}")
    except ValueError:
        body = None
    status, data = await asyncio.to_thread(_onboarding_update_sync, body)
    return _json(data, status)


@router.get("/api/notification-settings", response_model=NotificationSettings,
            tags=["notifications"], summary="Shared notification settings",
            responses=ERROR_RESPONSES)
async def notification_settings_get(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    can_manage = await asyncio.to_thread(
        auth.has_permission, _AuthRequest(request), "settings.manage")
    try:
        return _json(await asyncio.to_thread(_notification_settings_get_sync, can_manage))
    except destinations.DestinationConflict as e:
        return _json(_destination_error_payload(e), 409)


@router.post("/api/notification-settings", response_model=OkResponse,
             tags=["notifications"], summary="Save shared notification settings",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"application/json": {"schema": {"type": "object"}}},
             }},
             responses=ERROR_RESPONSES)
async def notification_settings_post(request: Request) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    body, err = await _json_body(request)
    if err is not None:
        return err
    if not isinstance(body, dict):
        return _json({"error": "Expected a JSON object"}, 400)
    await asyncio.to_thread(_save_notification_settings_sync, body)
    return _json({"ok": True})


@router.get("/api/shared-notifications", response_model=SharedNotifications,
            tags=["notifications"], summary="Shared notification event settings",
            responses=ERROR_RESPONSES)
async def shared_notifications_get(request: Request) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    return _json(await asyncio.to_thread(_shared_notifications_sync))


@router.post("/api/shared-notifications", response_model=OkResponse,
             tags=["notifications"], summary="Save shared notification event settings",
             openapi_extra=_request_body(SharedNotificationsUpdate, required=True),
             responses=ERROR_RESPONSES)
async def shared_notifications_post(request: Request) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    body, err = await _json_body(request)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(_shared_notifications_set_sync, body)
    return _json(data, status)


@router.get("/api/my-notifications", response_model=MyNotifications,
            tags=["notifications"], summary="The signed-in user's notification choices",
            responses=ERROR_RESPONSES)
async def my_notifications_get(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    user = auth.current_user(_AuthRequest(request))
    return _json(await asyncio.to_thread(_my_notifications_sync, user))


@router.post("/api/my-notifications", response_model=OkResponse, tags=["notifications"],
             summary="Save the signed-in user's own notification choices",
             openapi_extra=_request_body(MyNotificationsUpdate),
             responses=ERROR_RESPONSES)
async def my_notifications_post(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    raw, err = await _read_limited_body(request, limit=SMALL_JSON_MAX_BODY)
    if err is not None:
        return err
    user = auth.current_user(_AuthRequest(request))
    status, data = await asyncio.to_thread(_my_notifications_set_sync, user, raw)
    return _json(data, status)


@router.get("/api/my-channels", response_model=MyChannelsResponse,
            tags=["notifications"], summary="The signed-in user's own channels",
            responses=ERROR_RESPONSES)
async def my_channels_get(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    status, data = await asyncio.to_thread(
        _my_channels_get_sync, _AuthRequest(request))
    return _json(data, status)


@router.patch("/api/my-channels", response_model=MyChannelUpdateResponse,
              tags=["notifications"], summary="Change the signed-in user's own channels",
              openapi_extra=_request_body(MyChannelUpdateRequest),
              responses=ERROR_RESPONSES)
async def my_channels_patch(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    raw, err = await _read_limited_body(request, limit=SMALL_JSON_MAX_BODY)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(
        _my_channels_update_sync, _AuthRequest(request), raw)
    return _json(data, status)


@router.patch("/api/notification-settings/channels/{channel}",
              response_model=NotificationChannelUpdateResponse,
              tags=["notifications"], summary="Change a shared channel's settings",
              openapi_extra=_request_body(NotificationChannelUpdateRequest),
              responses=ERROR_RESPONSES)
async def notification_channel_patch(request: Request, channel: str) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    if channel_settings.find_channel(channel) is None:
        return _json({"error": "Not found"}, 404)
    body, err = await _json_body(request)
    if err is not None:
        return err
    if not isinstance(body, dict):
        return _json({"error": "Expected a JSON object"}, 400)
    values = body.get("values", {})
    clear = body.get("clear", [])
    if not isinstance(values, dict) or not isinstance(clear, list):
        return _json({"error": 'Expected {"values": {...}, "clear": [...]}'}, 400)
    status, data = await asyncio.to_thread(
        _shared_channel_update_sync, channel, values, clear)
    return _json(data, status)


@router.post("/api/my-channels/{channel}/test", response_model=MyChannelTestResponse,
             tags=["notifications"], summary="Send a test through a user's own channel",
             responses=ERROR_RESPONSES)
async def my_channel_test(request: Request, channel: str) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    entry = channel_settings.find_channel(channel)
    if entry is None or not entry.get("active") or not entry.get("user_configuration"):
        return _json({"error": "Not found"}, 404)
    err = _feature_gate("notifications")
    if err is not None:
        return err
    _, err = await _read_limited_body(request, limit=SMALL_JSON_MAX_BODY)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(
        _my_channel_test_sync, channel, _AuthRequest(request))
    return _json(data, status)


@router.get("/api/transports", response_model=NotificationTransportsResponse,
            tags=["notifications"], summary="Notification transport catalog",
            responses=ERROR_RESPONSES)
async def notification_transports(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    can_manage = await asyncio.to_thread(
        auth.has_permission, _AuthRequest(request), "settings.manage")
    return _json(await asyncio.to_thread(_transports_get_sync, can_manage))


@router.patch("/api/transports/{transport}", response_model=NotificationTransport,
              tags=["notifications"], summary="Configure a notification transport",
              openapi_extra=_request_body(NotificationTransportUpdateRequest, required=True),
              responses=ERROR_RESPONSES)
async def notification_transport_patch(request: Request, transport: str) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    body, err = await _json_body(request)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(_transport_update_sync, transport, body)
    return _json(data, status)


@router.get("/api/destinations", response_model=NotificationDestinationsResponse,
            tags=["notifications"], summary="Shared notification destinations",
            responses=ERROR_RESPONSES)
async def destinations_get(request: Request) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    return _json(await asyncio.to_thread(_destinations_get_sync))


@router.post("/api/destinations", response_model=NotificationDestinationResponse,
             tags=["notifications"], summary="Create a shared notification destination",
             openapi_extra=_request_body(NotificationDestinationCreateRequest, required=True),
             responses=ERROR_RESPONSES)
async def destination_create(request: Request) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    body, err = await _json_body(request)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(_destination_create_sync, "", body)
    return _json(data, status)


@router.patch("/api/destinations/{destination_id}",
              response_model=NotificationDestinationResponse,
              tags=["notifications"], summary="Change a shared notification destination",
              openapi_extra=_request_body(NotificationDestinationUpdateRequest),
              responses=ERROR_RESPONSES)
async def destination_update(request: Request, destination_id: str) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    body, err = await _json_body(request)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(
        _destination_update_sync, "", destination_id, body)
    return _json(data, status)


@router.delete("/api/destinations/{destination_id}",
               response_model=NotificationDestinationDeleteResponse,
               tags=["notifications"], summary="Delete a shared notification destination",
               responses=ERROR_RESPONSES)
async def destination_delete(request: Request, destination_id: str) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    query = _query(request)
    confirm = _first(query, "confirm_borrowers", "0").lower() in ("1", "true", "yes")
    raw, err = await _read_limited_body(request, limit=SMALL_JSON_MAX_BODY)
    if err is not None:
        return err
    if raw:
        try:
            body = json.loads(raw)
        except ValueError:
            return _json({"error": "Bad request"}, 400)
        if not isinstance(body, dict):
            return _json({"error": "Expected a JSON object"}, 400)
        try:
            confirm = _body_bool(body, "confirm_borrowers", confirm) is True
        except ValueError as e:
            return _json({"error": str(e)}, 400)
    status, data = await asyncio.to_thread(
        _destination_delete_sync, "", destination_id, confirm)
    return _json(data, status)


@router.post("/api/destinations/{destination_id}/test",
             response_model=NotificationDestinationTestResponse,
             tags=["notifications"], summary="Send a test through a shared destination",
             responses=ERROR_RESPONSES)
async def destination_test(request: Request, destination_id: str) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    err = _feature_gate("notifications")
    if err is not None:
        return err
    status, data = await asyncio.to_thread(
        _destination_test_sync, "", destination_id)
    return _json(data, status)


@router.get("/api/my-destinations", response_model=NotificationDestinationsResponse,
            tags=["notifications"], summary="The signed-in user's destinations",
            responses=ERROR_RESPONSES)
async def my_destinations_get(request: Request) -> Response:
    user, status, error = await asyncio.to_thread(
        _my_channels_user_sync, _AuthRequest(request))
    if user is None:
        return _json(error, status)
    err = _feature_gate("notifications")
    if err is not None:
        return err
    return _json(await asyncio.to_thread(_destinations_get_sync, user))


@router.post("/api/my-destinations", response_model=NotificationDestinationResponse,
             tags=["notifications"], summary="Create one of your notification destinations",
             openapi_extra=_request_body(NotificationDestinationCreateRequest, required=True),
             responses=ERROR_RESPONSES)
async def my_destination_create(request: Request) -> Response:
    user, status, error = await asyncio.to_thread(
        _my_channels_user_sync, _AuthRequest(request))
    if user is None:
        return _json(error, status)
    err = _feature_gate("notifications")
    if err is not None:
        return err
    body, err = await _json_body(request, limit=SMALL_JSON_MAX_BODY)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(_destination_create_sync, user, body)
    return _json(data, status)


@router.patch("/api/my-destinations/{destination_id}",
              response_model=NotificationDestinationResponse,
              tags=["notifications"], summary="Change one of your notification destinations",
              openapi_extra=_request_body(NotificationDestinationUpdateRequest),
              responses=ERROR_RESPONSES)
async def my_destination_update(request: Request, destination_id: str) -> Response:
    user, status, error = await asyncio.to_thread(
        _my_channels_user_sync, _AuthRequest(request))
    if user is None:
        return _json(error, status)
    err = _feature_gate("notifications")
    if err is not None:
        return err
    body, err = await _json_body(request, limit=SMALL_JSON_MAX_BODY)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(
        _destination_update_sync, user, destination_id, body)
    return _json(data, status)


@router.delete("/api/my-destinations/{destination_id}",
               response_model=NotificationDestinationDeleteResponse,
               tags=["notifications"], summary="Delete one of your notification destinations",
               responses=ERROR_RESPONSES)
async def my_destination_delete(request: Request, destination_id: str) -> Response:
    user, status, error = await asyncio.to_thread(
        _my_channels_user_sync, _AuthRequest(request))
    if user is None:
        return _json(error, status)
    err = _feature_gate("notifications")
    if err is not None:
        return err
    status, data = await asyncio.to_thread(
        _destination_delete_sync, user, destination_id, False)
    return _json(data, status)


@router.post("/api/my-destinations/{destination_id}/test",
             response_model=NotificationDestinationTestResponse,
             tags=["notifications"], summary="Send a test through one of your destinations",
             responses=ERROR_RESPONSES)
async def my_destination_test(request: Request, destination_id: str) -> Response:
    user, status, error = await asyncio.to_thread(
        _my_channels_user_sync, _AuthRequest(request))
    if user is None:
        return _json(error, status)
    err = _feature_gate("notifications")
    if err is not None:
        return err
    status, data = await asyncio.to_thread(
        _destination_test_sync, user, destination_id)
    return _json(data, status)


@router.post("/api/push-subscribe", response_model=PushResponse, tags=["notifications"],
             summary="Register a browser push subscription",
             openapi_extra=_request_body(PushSubscribeRequest),
             responses=ERROR_RESPONSES)
async def push_subscribe(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("notify_webpush")
    if err is not None:
        return err
    body, err = await _object_body(request)
    if err is not None:
        return err
    assert body is not None
    view = _AuthRequest(request)
    device = me.device_name(request.headers.get("User-Agent", ""))
    owner = auth.current_user(view)
    status, data = await asyncio.to_thread(
        _push_subscribe_sync, body, owner, device)
    return _json(data, status)


@router.post("/api/push-unsubscribe", response_model=PushResponse,
             tags=["notifications"], summary="Unregister a browser push subscription",
             openapi_extra=_request_body(PushUnsubscribeRequest),
             responses=ERROR_RESPONSES)
async def push_unsubscribe(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("notify_webpush")
    if err is not None:
        return err
    body, err = await _object_body(request)
    if err is not None:
        return err
    assert body is not None
    await asyncio.to_thread(_push_unsubscribe_sync, body)
    return _json({"ok": True})


@router.post("/api/push-test", response_model=PushResponse, tags=["notifications"],
             summary="Send a test push notification to the caller's devices",
             responses=ERROR_RESPONSES)
async def push_test(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("notify_webpush")
    if err is not None:
        return err
    _, err = await _read_limited_body(request)
    if err is not None:
        return err
    owner = auth.current_user(_AuthRequest(request))
    status, data = await asyncio.to_thread(_push_test_sync, owner)
    return _json(data, status)


@router.get("/api/users", response_model=UsersListResponse, tags=["users"],
            summary="List users and the signed-in user", responses=ERROR_RESPONSES)
async def users_list(request: Request) -> Response:
    err = await _require(request, "users.manage")
    if err is not None:
        return err
    return _json(await asyncio.to_thread(_users_list_sync, _AuthRequest(request)))


@router.post("/api/users", response_model=UserResponse, tags=["users"],
             summary="Create a user",
             openapi_extra=_request_body(UserCreateRequest, required=True),
             responses=ERROR_RESPONSES)
async def users_create(request: Request) -> Response:
    err = await _require(request, "users.manage")
    if err is not None:
        return err
    body, err = await _object_body(request)
    if err is not None:
        return err
    assert body is not None
    status, data = await asyncio.to_thread(_users_create_sync, body)
    return _json(data, status)


@router.patch("/api/users/{username:path}", response_model=UserResponse, tags=["users"],
              summary="Update a user's role, printers or password",
              openapi_extra=_request_body(UserUpdateRequest),
              responses=ERROR_RESPONSES)
async def users_update(request: Request, username: str) -> Response:
    err = await _require(request, "users.manage")
    if err is not None:
        return err
    body, err = await _object_body(request)
    if err is not None:
        return err
    assert body is not None
    status, data = await asyncio.to_thread(
        _users_update_sync, username, body, _cookie(request))
    return _json(data, status)


@router.delete("/api/users/{username:path}", response_model=OkResponse, tags=["users"],
               summary="Delete a user and sign them out",
               responses=ERROR_RESPONSES)
async def users_delete(request: Request, username: str) -> Response:
    err = await _require(request, "users.manage")
    if err is not None:
        return err
    status, data = await asyncio.to_thread(_users_delete_sync, username)
    return _json(data, status)


@router.get("/api/roles", response_model=RolesListResponse, tags=["users"],
            summary="List roles and permissions", responses=ERROR_RESPONSES)
async def roles_list(request: Request) -> Response:
    err = await _require(request, "users.manage")
    if err is not None:
        return err
    return _json(await asyncio.to_thread(_roles_list_sync))


@router.post("/api/roles", response_model=RoleCreateResponse, tags=["users"],
             summary="Create a role",
             openapi_extra=_request_body(RoleCreateRequest, required=True),
             responses=ERROR_RESPONSES)
async def roles_create(request: Request) -> Response:
    err = await _require(request, "users.manage")
    if err is not None:
        return err
    body, err = await _object_body(request)
    if err is not None:
        return err
    assert body is not None
    status, data = await asyncio.to_thread(_roles_create_sync, body)
    return _json(data, status)


@router.patch("/api/roles/{name:path}", response_model=OkResponse, tags=["users"],
              summary="Update a role's permissions and printers",
              openapi_extra=_request_body(RoleUpdateRequest),
              responses=ERROR_RESPONSES)
async def roles_update(request: Request, name: str) -> Response:
    err = await _require(request, "users.manage")
    if err is not None:
        return err
    body, err = await _object_body(request)
    if err is not None:
        return err
    assert body is not None
    status, data = await asyncio.to_thread(_roles_update_sync, name, body)
    return _json(data, status)


@router.delete("/api/roles/{name:path}", response_model=OkResponse, tags=["users"],
               summary="Delete a role", responses=ERROR_RESPONSES)
async def roles_delete(request: Request, name: str) -> Response:
    err = await _require(request, "users.manage")
    if err is not None:
        return err
    status, data = await asyncio.to_thread(_roles_delete_sync, name)
    return _json(data, status)


@router.get("/api/security-status", response_model=SecurityStatusResponse, tags=["account"],
            summary="Whether login is switched on", responses=ERROR_RESPONSES)
async def security_status(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    return _json({"auth_enabled": bool(auth.AUTH_ENABLED)})


@router.get("/api/api-tokens", response_model=ApiTokensListResponse, tags=["tokens"],
            summary="List API keys", responses=ERROR_RESPONSES)
async def api_tokens_list(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    return _json(await asyncio.to_thread(_tokens_list_sync, _AuthRequest(request)))


@router.post("/api/api-tokens", response_model=ApiTokenCreateResponse, tags=["tokens"],
             summary="Create an API key (shown once)",
             openapi_extra=_request_body(ApiTokenCreateRequest, required=True),
             responses=ERROR_RESPONSES)
async def api_tokens_create(request: Request) -> Response:
    err = await _require(request, "apitokens.manage")
    if err is not None:
        return err
    raw, err = await _read_limited_body(request)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(
        _token_create_sync, _AuthRequest(request), raw)
    return _json(data, status)


@router.delete("/api/api-tokens/{token_id:path}", response_model=OkResponse,
               tags=["tokens"], summary="Revoke an API key",
               responses=ERROR_RESPONSES)
async def api_tokens_revoke(request: Request, token_id: str) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(
        _token_revoke_sync, token_id, _AuthRequest(request))
    return _json(data, status)


@router.post("/api/api-tokens/{token_id:path}/rotate", response_model=ApiTokenRotateResponse,
             tags=["tokens"], summary="Rotate an API key with a 24-hour overlap",
             responses=ERROR_RESPONSES)
async def api_tokens_rotate(request: Request, token_id: str) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    if not token_id or "/" in token_id:
        return _json({"error": "No such key"}, 404)
    _, err = await _read_limited_body(request)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(
        _token_rotate_sync, token_id, _AuthRequest(request))
    return _json(data, status)


@router.get("/api/ui", response_model=PluginUISnapshot, tags=["plugins"],
            summary="Plugin UI slots for the signed-in user", responses=ERROR_RESPONSES)
async def ui_get(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    user = auth.current_user(_AuthRequest(request))
    try:
        data = await asyncio.to_thread(
            plugin_host.host.ui_snapshot_for_user, user)
    except Exception as e:
        return _plugin_error(e)
    return _json(data)


@router.get("/api/plugins", response_model=PluginListResponse, tags=["plugins"],
            summary="List installed plugins and refused folders", responses=ERROR_RESPONSES)
async def plugins_list(request: Request) -> Response:
    err = await _require(request, "plugins.install")
    if err is not None:
        return err
    include_settings = await asyncio.to_thread(
        auth.has_permission, _AuthRequest(request), "settings.manage")
    try:
        data = await asyncio.to_thread(_plugin_list_sync, include_settings)
    except Exception as e:
        return _plugin_error(e)
    return _json(data)


@router.get("/api/plugins/{plugin_id:path}/settings", response_model=PluginView,
            tags=["plugins"], summary="One plugin's settings view",
            responses=ERROR_RESPONSES)
async def plugin_settings_get(request: Request, plugin_id: str) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    if not plugin_id or "/" in plugin_id:
        return _json({"error": "Not found"}, 404)
    try:
        data = await asyncio.to_thread(_plugin_settings_get_sync, plugin_id)
    except plugin_host.PluginNotFound:
        return _json({"error": "Plugin not found"}, 404)
    except Exception as e:
        return _plugin_error(e)
    return _json(data)


@router.patch("/api/plugins/{plugin_id:path}/settings",
              response_model=PluginSettingsPatchResponse, tags=["plugins"],
              summary="Change a plugin's settings",
              openapi_extra=_request_body(PluginSettingsPatchRequest),
              responses=ERROR_RESPONSES)
async def plugin_settings_patch(request: Request, plugin_id: str) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    if not plugin_id or "/" in plugin_id:
        return _json({"error": "Not found"}, 404)
    body, err = await _json_body(request)
    if err is not None:
        return err
    if not isinstance(body, dict):
        return _json({"error": "Expected a JSON object"}, 400)
    values = body.get("values", {})
    clear = body.get("clear", [])
    if not isinstance(values, dict) or not isinstance(clear, list):
        return _json({"error": 'Expected {"values": {...}, "clear": [...]}'}, 400)
    try:
        data = await asyncio.to_thread(
            _plugin_settings_patch_sync, plugin_id, values, clear)
    except plugin_host.PluginNotFound:
        return _json({"error": "Plugin not found"}, 404)
    except Exception as e:
        return _plugin_error(e)
    return _json(data)


@router.patch("/api/plugins/{plugin_id:path}/notify",
              response_model=PluginNotifyPatchResponse, tags=["plugins"],
              summary="Give or withdraw consent for a plugin's notifications",
              openapi_extra=_request_body(PluginNotifyPatchRequest),
              responses=ERROR_RESPONSES)
async def plugin_notify_patch(request: Request, plugin_id: str) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    if not plugin_id or "/" in plugin_id:
        return _json({"error": "Not found"}, 404)
    body, err = await _json_body(request)
    if err is not None:
        return err
    if not isinstance(body, dict):
        return _json({"error": "Expected a JSON object"}, 400)
    try:
        status, data = await asyncio.to_thread(
            _plugin_notify_patch_sync, plugin_id, body)
    except Exception as e:
        return _plugin_error(e)
    return _json(data, status)


@router.post("/api/plugins/install", response_model=PluginInstallPreview,
             tags=["plugins"], summary="Stage a plugin zip and return its preview",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"multipart/form-data": {
                     "schema": {"type": "object", "properties": {
                         "file": {"type": "string", "format": "binary"}}}}},
             }},
             responses=ERROR_RESPONSES)
async def plugin_install_upload(request: Request) -> Response:
    err = await _require(request, "plugins.install")
    if err is not None:
        return err
    denied = _require_plugin_upload_response()
    if denied is not None:
        return denied
    body_path: Path | None = None
    try:
        try:
            boundary = slicer_upload.boundary_of(
                request.headers.get("Content-Type", ""))
            length = int(request.headers.get("Content-Length", 0) or 0)
            if length <= 0:
                raise plugin_install.PluginInstallError("Choose a .zip file.")
            limit = plugin_install.MAX_ZIP_BYTES + plugin_install.MAX_FIELD_BYTES
            try:
                body_path = await uploads.save_stream_async(
                    request.stream(), length, "plugin-upload", max_bytes=limit)
            except uploads.UploadError as e:
                if "too large" in str(e):
                    return _json({"error": "The zip is too large."}, 413)
                return _json({"error": str(e)}, 400)
            preview = await asyncio.to_thread(
                _plugin_stage_upload_sync, body_path, boundary)
        except plugin_install.PluginInstallError as e:
            return _json({"error": str(e)},
                         413 if isinstance(e, plugin_install.PluginTooLarge) else 400)
        except slicer_upload.MultipartError as e:
            return _json({"error": str(e)}, 400)
        except Exception as e:
            log.error("[Plugins] install upload failed: %s", diagnostics.redact(str(e)),
                      exc_info=(type(e), e, e.__traceback__))
            return _json(
                {"error": f"Upload failed: {diagnostics.redact(str(e))}"}, 500)
        return _json(preview)
    finally:
        if body_path is not None:
            await asyncio.to_thread(body_path.unlink, missing_ok=True)


def _require_plugin_upload_response() -> Response | None:
    if not auth.AUTH_ENABLED:
        return _json({"error": "Turn login on to install or remove plugins."}, 403)
    if not plugin_install.upload_enabled():
        return _json(
            {"error": "Plugin upload is disabled (SPOOLER_PLUGIN_UPLOAD=0)."}, 403)
    return None


@router.post("/api/plugins/install/{token}", response_model=PluginInstallResult,
             tags=["plugins"], summary="Confirm a staged plugin install",
             responses=ERROR_RESPONSES)
async def plugin_install_confirm(request: Request, token: str) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    if not token or "/" in token:
        return _json({"error": "Not found"}, 404)
    if not await asyncio.to_thread(
            auth.has_permission, _AuthRequest(request), "plugins.install"):
        return _json({"error": "forbidden", "need": "plugins.install"}, 403)
    denied = _require_plugin_upload_response()
    if denied is not None:
        return denied
    try:
        result = await asyncio.wait_for(
            plugin_install.confirm(
                plugin_host.host, token,
                user=auth.current_user(_AuthRequest(request)) or ""),
            timeout=PLUGIN_OP_TIMEOUT_S)
    except plugin_install.NoSuchUpload:
        return _json({"error": "That upload has expired or is no longer staged."}, 404)
    except plugin_install.PluginInstallError as e:
        return _json({"ok": False, "error": str(e)}, 400)
    except Exception as e:
        log.error("[Plugins] install failed: %s", diagnostics.redact(str(e)),
                  exc_info=(type(e), e, e.__traceback__))
        return _json(
            {"error": f"Install failed: {diagnostics.redact(str(e))}"}, 500)
    return _json(result)


@router.delete("/api/plugins/install/{token}", response_model=OkResponse,
               tags=["plugins"], summary="Discard a staged plugin upload",
               responses=ERROR_RESPONSES)
async def plugin_install_discard(request: Request, token: str) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    if not token or "/" in token:
        return _json({"error": "Not found"}, 404)
    if not await asyncio.to_thread(
            auth.has_permission, _AuthRequest(request), "plugins.install"):
        return _json({"error": "forbidden", "need": "plugins.install"}, 403)
    denied = _require_plugin_upload_response()
    if denied is not None:
        return denied
    if await asyncio.to_thread(_plugin_discard_sync, token):
        return _json({"ok": True})
    return _json({"error": "No such upload"}, 404)


@router.patch("/api/plugins/{plugin_id:path}", response_model=PluginView,
              tags=["plugins"], summary="Enable or disable a plugin",
              openapi_extra=_request_body(PluginEnablePatchRequest),
              responses=ERROR_RESPONSES)
async def plugin_enabled_patch(request: Request, plugin_id: str) -> Response:
    err = await _require(request, "plugins.install")
    if err is not None:
        return err
    if not plugin_id or "/" in plugin_id:
        return _json({"error": "Not found"}, 404)
    if not auth.AUTH_ENABLED:
        return _json({"error": "Turn login on to install or remove plugins."}, 403)
    body, err = await _json_body(request)
    if err is not None:
        return err
    if (not isinstance(body, dict) or set(body) != {"enabled"}
            or not isinstance(body.get("enabled"), bool)):
        return _json({"error": 'Expected {"enabled": true or false}'}, 400)
    enabled = body["enabled"]
    try:
        await asyncio.wait_for(
            plugin_host.host.set_enabled(
                plugin_id, enabled,
                reason="disabled in Settings" if not enabled else None),
            timeout=PLUGIN_OP_TIMEOUT_S)
        view = await asyncio.to_thread(plugin_host.host.settings_view, plugin_id)
    except plugin_host.PluginNotFound:
        return _json({"error": "Plugin not found"}, 404)
    except (plugin_host.PluginInUse, plugin_host.PluginRequired) as e:
        return _json({"error": str(e)}, 409)
    except plugin_host.PluginLoadError as e:
        return _json({"error": str(e)}, 400)
    except TimeoutError:
        return _json({"error": "The plugin did not finish starting in time"}, 504)
    except Exception as e:
        log.error("[Plugins] enable/disable failed: %s", diagnostics.redact(str(e)),
                  exc_info=(type(e), e, e.__traceback__))
        return _json(
            {"error": f"Could not update the plugin: {diagnostics.redact(str(e))}"}, 500)
    return _json(view)


@router.delete("/api/plugins/{plugin_id:path}", response_model=OkResponse,
               tags=["plugins"], summary="Remove a plugin",
               responses=ERROR_RESPONSES)
async def plugin_uninstall(request: Request, plugin_id: str) -> Response:
    err = await _require(request, "plugins.install")
    if err is not None:
        return err
    if not plugin_id or "/" in plugin_id:
        return _json({"error": "Not found"}, 404)
    if not auth.AUTH_ENABLED:
        return _json({"error": "Turn login on to install or remove plugins."}, 403)
    query = _query(request)
    remove_data = _first(query, "data", "0").lower() in ("1", "true", "yes")
    user = auth.current_user(_AuthRequest(request)) or ""
    try:
        result = await asyncio.wait_for(
            plugin_install.uninstall(
                plugin_host.host, plugin_id, remove_data=remove_data, user=user),
            timeout=PLUGIN_OP_TIMEOUT_S)
    except plugin_host.PluginNotFound:
        return _json({"error": "Plugin not found"}, 404)
    except (plugin_host.PluginRequired, plugin_host.PluginBundled,
            plugin_install.PluginInstallError) as e:
        return _json({"error": str(e)}, 400)
    except Exception as e:
        log.error("[Plugins] uninstall failed: %s", diagnostics.redact(str(e)),
                  exc_info=(type(e), e, e.__traceback__))
        return _json(
            {"error": f"Could not remove the plugin: {diagnostics.redact(str(e))}"}, 500)
    return _json(result)


@router.post("/api/plugins/{plugin_id:path}/actions/{action_key}",
             response_model=PluginActionResult, tags=["plugins"],
             summary="Run a plugin settings or UI action",
             openapi_extra=_request_body(PluginActionRequest),
             responses=ERROR_RESPONSES)
async def plugin_action(request: Request, plugin_id: str, action_key: str) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    if not plugin_id or not action_key or "/" in plugin_id or "/" in action_key:
        return _json({"error": "Not found"}, 404)
    body, err = await _json_body(request)
    if err is not None:
        return err
    if not isinstance(body, dict):
        return _json({"error": "Expected a JSON object"}, 400)
    values = body.get("values", {})
    if not isinstance(values, dict):
        return _json({"error": 'Expected {"values": {...}}'}, 400)
    printer_id = body.get("printer_id")
    print_id = body.get("print_id")
    for name, value in (("printer_id", printer_id), ("print_id", print_id)):
        if value is not None and (not isinstance(value, str) or not value):
            return _json({"error": f"{name} must be a non-empty string"}, 400)
    view = _AuthRequest(request)
    try:
        resolved = await asyncio.to_thread(
            _plugin_resolve_sync, plugin_id, action_key, printer_id, print_id)
    except plugin_host.PluginNotFound:
        if await asyncio.to_thread(auth.has_permission, view, "settings.manage"):
            return _json({"error": "Plugin not found"}, 404)
        return _json({"error": "forbidden", "need": "settings.manage"}, 403)
    except plugin_host.ActionNotFound as e:
        if await asyncio.to_thread(auth.has_permission, view, "settings.manage"):
            return _plugin_error(e)
        return _json({"error": "forbidden", "need": "settings.manage"}, 403)
    except Exception as e:
        return _plugin_error(e)
    err = await _require(request, resolved.permission)
    if err is not None:
        return err
    context = resolved.context
    if "printer_id" in context:
        pid = context["printer_id"]
        if pid not in state.printers or not await asyncio.to_thread(
                _can_see_printer_sync, view, pid):
            return _json({"error": "Printer not found"}, 404)
    if "print_id" in context:
        print_record = await asyncio.to_thread(prints.get, context["print_id"])
        if print_record is None or (
                print_record.get("printer_id")
                and not await asyncio.to_thread(
                    _can_see_printer_sync, view, print_record["printer_id"])):
            return _json({"error": "Print not found"}, 404)
    try:
        result = await asyncio.wait_for(
            plugin_host.host.run_resolved_action(resolved, values),
            timeout=plugin_host.host.action_timeout + 5.0)
    except plugin_host.PluginNotFound:
        return _json({"error": "Plugin not found"}, 404)
    except TimeoutError:
        return _json({"error": "The plugin action timed out"}, 504)
    except Exception as e:
        return _plugin_error(e)
    return _json(result)


@router.get("/api/integrations", response_model=IntegrationsResponse,
            tags=["settings"], summary="Integration settings and last test results",
            responses=ERROR_RESPONSES)
async def integrations_get(request: Request) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    return _json(await asyncio.to_thread(_integrations_get_sync))


@router.patch("/api/integrations", response_model=IntegrationsPatchResponse,
              tags=["settings"], summary="Change integration settings",
              openapi_extra=_request_body(IntegrationsPatchRequest),
              responses=ERROR_RESPONSES)
async def integrations_patch(request: Request) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    body, err = await _json_body(request)
    if err is not None:
        return err
    if not isinstance(body, dict):
        return _json({"error": "Bad request"}, 400)
    status, data = await asyncio.to_thread(_patch_integrations_sync, body)
    return _json(data, status)


@router.post("/api/integrations/spoolman/test", response_model=IntegrationTestResponse,
             tags=["settings"], summary="Test the Spoolman connection",
             responses=ERROR_RESPONSES)
async def integration_spoolman_test(request: Request) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    _, err = await _read_limited_body(request)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(_test_spoolman_sync)
    return _json(data, status)


@router.post("/api/integrations/spaghetti/test", response_model=IntegrationTestResponse,
             tags=["settings"], summary="Test the spaghetti detector connection",
             responses=ERROR_RESPONSES)
async def integration_spaghetti_test(request: Request) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    err = _feature_gate("spaghetti_detection")
    if err is not None:
        return err
    _, err = await _read_limited_body(request)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(_test_spaghetti_sync)
    return _json(data, status)


@router.post("/api/integrations/{channel}/test", response_model=IntegrationTestResponse,
             tags=["settings"], summary="Send a test through a notification channel",
             responses=ERROR_RESPONSES)
async def integration_channel_test(request: Request, channel: str) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    try:
        meta = channel_settings.channel_meta(channel)
    except destinations.DestinationConflict as e:
        return _json(_destination_error_payload(e), 409)
    if meta is None:
        return _json({"error": "Not found"}, 404)
    if not await asyncio.to_thread(
            auth.has_permission, _AuthRequest(request), "settings.manage"):
        return _json({"error": "forbidden", "need": "settings.manage"}, 403)
    _, err = await _read_limited_body(request)
    if err is not None:
        return err
    try:
        status, data = await asyncio.to_thread(_test_notifier_sync, channel)
    except destinations.DestinationConflict as e:
        return _json(_destination_error_payload(e), 409)
    return _json(data, status)


@router.get("/api/update-status", response_model=UpdateStatusResponse,
            tags=["settings"], summary="Version and update notice for the footer",
            responses=ERROR_RESPONSES)
async def update_status(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    return _json(await asyncio.to_thread(update_check.footer_notices))


@router.post("/api/update-skip", response_model=OkResponse, tags=["settings"],
             summary="Skip a new-version notice",
             openapi_extra=_request_body(UpdateSkipRequest),
             responses=ERROR_RESPONSES)
async def update_skip(request: Request) -> Response:
    err = await _require(request, "settings.manage")
    if err is not None:
        return err
    err = _feature_gate("update_check")
    if err is not None:
        return err
    raw, err = await _read_limited_body(request)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(_update_skip_sync, raw)
    return _json(data, status)


@router.post("/api/dataset/label", response_model=OkResponse, tags=["settings"],
             summary="Label a picture in the picture collection",
             openapi_extra=_request_body(DatasetLabelRequest, required=True),
             responses=ERROR_RESPONSES)
async def dataset_label(request: Request) -> Response:
    err = await _require(request, "maintenance")
    if err is not None:
        return err
    err = _feature_gate("dataset_collection")
    if err is not None:
        return err
    raw, err = await _read_limited_body(request)
    if err is not None:
        return err
    status, data = await asyncio.to_thread(
        _dataset_label_sync, _AuthRequest(request), raw)
    return _json(data, status)


@router.get("/api/service", response_model=ServiceBook, tags=["service"],
            summary="Service logbook, reminders and error history",
            responses=ERROR_RESPONSES)
async def service_get(request: Request) -> Response:
    err = await _require(request, "view")
    if err is not None:
        return err
    err = _feature_gate("service_log")
    if err is not None:
        return err
    return _json(await asyncio.to_thread(_service_overview_sync, _AuthRequest(request)))


async def _service_post_common(request: Request, what: str) -> Response:
    err = await _require(request, "maintenance")
    if err is not None:
        return err
    err = _feature_gate("service_log")
    if err is not None:
        return err
    body, err = await _object_body(request)
    if err is not None:
        return err
    assert body is not None
    status, data = await asyncio.to_thread(
        _service_post_sync, _AuthRequest(request), what, body)
    return _json(data, status)


@router.post("/api/service/tasks", response_model=ServiceTaskResponse, tags=["service"],
             summary="Add a service reminder",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"application/json": {"schema": {"type": "object"}}},
             }},
             responses=ERROR_RESPONSES)
async def service_add_task(request: Request) -> Response:
    return await _service_post_common(request, "tasks")


@router.post("/api/service/log", response_model=ServiceLogResponse, tags=["service"],
             summary="Add a logbook entry",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"application/json": {"schema": {"type": "object"}}},
             }},
             responses=ERROR_RESPONSES)
async def service_add_log(request: Request) -> Response:
    return await _service_post_common(request, "log")


@router.post("/api/service/hours", response_model=ServiceHoursResponse, tags=["service"],
             summary="Set a printer's total print hours",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"application/json": {"schema": {"type": "object"}}},
             }},
             responses=ERROR_RESPONSES)
async def service_set_hours(request: Request) -> Response:
    return await _service_post_common(request, "hours")


async def _service_delete_common(request: Request, what: str, item_id: str) -> Response:
    err = await _require(request, "maintenance")
    if err is not None:
        return err
    err = _feature_gate("service_log")
    if err is not None:
        return err
    status, data = await asyncio.to_thread(
        _service_delete_sync, _AuthRequest(request), what, item_id)
    return _json(data, status)


@router.delete("/api/service/{what}/{item_id}", response_model=OkResponse,
               tags=["service"], summary="Delete a service reminder or logbook entry",
               responses=ERROR_RESPONSES)
async def service_delete(request: Request, what: str, item_id: str) -> Response:
    return await _service_delete_common(request, what, item_id)


@router.delete("/api/service/{rest:path}", response_model=OkResponse,
               include_in_schema=False, responses=ERROR_RESPONSES)
async def service_delete_extra(request: Request, rest: str = "") -> Response:
    parts = _raw_path(request).split("/")
    what, item_id = (parts[3], parts[4]) if len(parts) == 5 else ("", "")
    return await _service_delete_common(request, what, item_id)


@router.get("/api/backup", response_class=Response, tags=["backup"],
            summary="Download a backup zip",
            responses={200: {"description": "Backup zip",
                             "content": {"application/zip": {
                                 "schema": {"type": "string", "format": "binary"}}}},
                       **ERROR_RESPONSES})
async def backup_download(request: Request) -> Response:
    err = await _require(request, "backup.manage")
    if err is not None:
        return err
    err = _feature_gate("backup")
    if err is not None:
        return err
    params = _query(request)
    include_secrets = _first(
        params, "include_secrets", "0").lower() in ("1", "true", "yes")
    include_plugin_secrets = _first(
        params, "include_plugin_secrets", "1").lower() in ("1", "true", "yes")
    include_files = _first(params, "include_files", "0").lower() in ("1", "true", "yes")
    path, manifest, error = await asyncio.to_thread(
        _create_backup_temp, include_secrets, include_plugin_secrets, include_files)
    if path is None or manifest is None:
        return _json({"error": error or "Backup failed"}, 500)
    try:
        date = time.strftime("%Y-%m-%d")
        filename = f"spooler-backup-{manifest['spooler_version']}-{date}.zip"
        size = (await asyncio.to_thread(path.stat)).st_size
        headers = {
            "Content-Type": "application/zip",
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(size),
        }
        if manifest.get("skipped"):
            skipped = "; ".join(
                f"{item['name']} ({item['reason']})" for item in manifest["skipped"])
            headers["X-Spooler-Backup-Skipped"] = skipped
        return StreamingResponse(
            _iter_file(path), status_code=200, headers=headers,
            background=BackgroundTask(_unlink_quietly, path))
    except BaseException:
        await asyncio.to_thread(_unlink_quietly, path)
        raise


@router.get("/api/backups", response_model=list[BackupFile], tags=["backup"],
            summary="List automatic backups", responses=ERROR_RESPONSES)
async def backups_list(request: Request) -> Response:
    err = await _require(request, "backup.manage")
    if err is not None:
        return err
    err = _feature_gate("backup")
    if err is not None:
        return err
    return _json(await asyncio.to_thread(backup.list_auto_backups))


@router.get("/api/backups/{name:path}", response_class=Response, tags=["backup"],
            summary="Download one automatic backup",
            responses={200: {"description": "Backup zip",
                             "content": {"application/zip": {
                                 "schema": {"type": "string", "format": "binary"}}}},
                       **ERROR_RESPONSES})
async def backup_file_download(request: Request, name: str) -> Response:
    err = await _require(request, "backup.manage")
    if err is not None:
        return err
    err = _feature_gate("backup")
    if err is not None:
        return err
    data = await asyncio.to_thread(_backup_file_sync, name)
    if data is None:
        return _json({"error": "Not found"}, 404)
    return Response(content=data, status_code=200, headers={
        "Content-Type": "application/zip",
        "Content-Disposition": f'attachment; filename="{name}"',
        "Content-Length": str(len(data)),
    })


@router.post("/api/restore", response_model=RestoreResponse, tags=["backup"],
             summary="Restore Spooler from a backup zip",
             openapi_extra={"requestBody": {
                 "required": True,
                 "content": {"application/octet-stream": {
                     "schema": {"type": "string", "format": "binary"}}},
             }},
             responses=ERROR_RESPONSES)
async def restore_upload(request: Request) -> Response:
    err = await _require(request, "backup.manage")
    if err is not None:
        return err
    err = _feature_gate("backup")
    if err is not None:
        return err
    try:
        content_length = int(request.headers.get("Content-Length", 0) or 0)
    except ValueError:
        content_length = 0
    if content_length <= 0:
        return _json({"error": "No file uploaded"}, 400)
    body, err = await _read_limited_body(request, limit=MAX_BODY)
    if err is not None:
        return err
    status, data, restored = await asyncio.to_thread(
        _restore_sync, body if body is not None else b"")
    if restored:
        _schedule_restart()
    return _json(data, status)


@router.get("/api/diagnostics", response_class=Response, tags=["diagnostics"],
            summary="Download a redacted diagnostics report",
            responses={200: {"description": "Plain-text diagnostics report",
                             "content": {"text/plain": {
                                 "schema": {"type": "string"}}}},
                       **ERROR_RESPONSES})
async def diagnostics_get(request: Request) -> Response:
    err = _check_auth(request)
    if err is not None:
        return err
    err = _feature_gate("report_problem")
    if err is not None:
        return err
    printer = _first(_query(request), "printer", "")
    data = await asyncio.to_thread(_diagnostics_sync, _AuthRequest(request), printer)
    return Response(content=data, status_code=200, headers={
        "Content-Type": "text/plain; charset=utf-8",
        "Content-Disposition": 'attachment; filename="spooler-diagnostics.txt"',
        "Content-Length": str(len(data)),
        "Cache-Control": "no-store",
    })


@router.get("/api/storage", response_model=StorageReport, tags=["diagnostics"],
            summary="Read-only storage inventory", responses=ERROR_RESPONSES)
async def storage_get(request: Request) -> Response:
    err = await _require(request, "maintenance")
    if err is not None:
        return err
    return _json(await asyncio.to_thread(_storage_sync, _AuthRequest(request)))
