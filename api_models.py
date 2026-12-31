"""Pydantic models for Spooler's typed FastAPI surfaces (#184).

The models are the contract source for the OpenAPI document (openapi.json) and
the generated frontend types. Existing module functions still produce plain
dicts; the route layer documents the shape with these models while returning
the dicts unchanged so existing clients see exactly the same payloads.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import Response


def json_response(data: Any, status: int = 200, *, headers: dict[str, str] | None = None,
                  cors: bool = False) -> Response:
    """A JSON response in Spooler's API error/success shape."""
    body = json.dumps(data).encode()
    hdrs = {"Content-Type": "application/json", "Content-Length": str(len(body))}
    if cors:
        hdrs["Access-Control-Allow-Origin"] = "*"
    if headers:
        hdrs.update(headers)
    return Response(content=body, status_code=status, headers=hdrs)


class ErrorResponse(BaseModel):
    error: str
    need: str | None = None
    feature: str | None = None
    fields: dict[str, str] | None = None
    reason: str | None = None


# ── UI REST: printers, control, camera and proxy (#184 slice 4 group 1) ─────


class PrinterLightStatus(BaseModel):
    SecondLight: bool | int | None = None


class PrinterPrintInfo(BaseModel):
    PrintSpeedPct: float | None = None


class PrinterCanvasInfoTray(BaseModel):
    tray_id: int
    status: int | None = None
    filament_type: str | None = None
    filament_color: str | None = None
    brand: str | None = None
    filament_name: str | None = None


class PrinterCanvasInfoList(BaseModel):
    canvas_id: int | None = None
    connected: int | None = None
    tray_list: list[PrinterCanvasInfoTray] | None = None


class PrinterCanvasInfo(BaseModel):
    canvas_list: list[PrinterCanvasInfoList] | None = None


class PrinterStatus(BaseModel):
    LightStatus: PrinterLightStatus | None = None
    SpeedFactor: float | None = None
    PrintSpeed: float | None = None
    PrintInfo: PrinterPrintInfo | None = None
    FanSpeed: dict[str, float] | None = None
    canvas_info: PrinterCanvasInfo | None = None


class PrinterAttrs(BaseModel):
    MachineName: str | None = None
    Model: str | None = None
    Name: str | None = None
    BrandName: str | None = None


class Reason(BaseModel):
    kind: str | None = None
    initiated_by: str | None = None
    category: str | None = None
    message: str | None = None
    action: str | None = None
    code: str | int | float | None = None


class TraySpool(BaseModel):
    tray_id: int
    spool_id: int | None = None
    name: str | None = None
    vendor: str | None = None
    material: str | None = None
    color_hex: str | None = None
    remaining_g: float | None = None
    total_g: float | None = None
    remaining_pct: float | None = None
    archived: bool | None = None
    link_status: str = "unlinked"
    stale: bool | None = None


class CanvasTray(BaseModel):
    id: int
    canvas_id: int | None = None
    status: int | None = None
    material: str | None = None
    name: str | None = None
    brand: str | None = None
    color: str | None = None


class PrinterCanvas(BaseModel):
    active_tray: int
    trays: list[CanvasTray]


class GcodePause(BaseModel):
    layer: int
    z: str | int | float | None = None
    pct: float | None = None


class GcodeEvent(BaseModel):
    kind: Literal["pause", "filament_change"]
    layer: int
    z: str | int | float | None = None
    pct: float | None = None
    tool: int | None = None
    color: str | None = None
    material: str | None = None


class EtaInfo(BaseModel):
    remaining_s: float
    pace: float
    pause_in_s: dict[str, float]


class WarmupInfo(BaseModel):
    levelled: float | None
    plain: float | None
    any: float | None
    overrun_pct: float | None = None
    left_s: float | None
    finish_in_s: float | None


class PlannedPrint(BaseModel):
    start_at: float
    finish_at: float | None = None
    filename: str


class SpaghettiStatus(BaseModel):
    state: str
    at: float
    bad: int | None = None
    frames: int | None = None


class DatasetStatus(BaseModel):
    pictures: int


class PrinterLimit(BaseModel):
    max: float | None = None
    assumed: bool | None = None
    idle_only: bool | None = None


class PrinterSlotMap(BaseModel):
    t: int
    canvas_id: int = 0
    tray_id: int


class Printer(BaseModel):
    """Canonical printer state as the UI reads it (0/"" legacy defaults on
    the versionless /api/printers route)."""

    id: str
    name: str
    printer_type: str
    connected: bool
    state: str
    firmware_version: str | None
    attrs: PrinterAttrs
    camera_url: str | None
    camera_connected: bool | None
    filename: str
    progress: float | None
    layer: int | None
    total_layer: int | None
    time_remaining: float | None
    time_elapsed: float
    server_time: float
    filament_g: float | None
    filament_planned_g: float | None
    gcode_pauses: list[GcodePause] | None
    nozzle_temp: float | None
    nozzle_target: float | None
    bed_temp: float | None
    bed_target: float | None
    chamber_temp: float | None
    chamber_target: float | None
    tray_slots: int
    canvas: PrinterCanvas | None
    tray_spools: list[TraySpool]
    status: PrinterStatus

    ip: str | None = None
    offline_reason: str | None = None
    offline_since: float | None = None
    state_reason: Reason | None = None
    standalone_fault: Reason | None = None
    phase: str | None = None
    last_seen: float | None = None
    firmware_tested: bool | None = None
    firmware_note: str | None = None
    has_access_code: bool | None = None
    mainboard_id: str | None = None
    supports_upload: bool | None = None
    supports_light: bool | None = None
    auto_light: bool | None = None
    capabilities: list[str] | None = None
    control_available: bool | None = None
    limits: dict[str, PrinterLimit] | None = None
    controls_verified: bool | None = None
    upload_unsupported_reason: str | None = None
    spaghetti: SpaghettiStatus | None = None
    dataset: DatasetStatus | None = None
    filament_mm: float | None = None
    filament_estimated: bool | None = None
    filament_notice: str | None = None
    spool_estimates: dict[str, float] | None = None
    gcode_layers: int | None = None
    gcode_events: list[GcodeEvent] | None = None
    slot_map: list[PrinterSlotMap] | None = None
    eta: EtaInfo | None = None
    warmup: WarmupInfo | None = None
    planned: PlannedPrint | None = None
    fan_part: float | None = None
    fan_aux: float | None = None
    fan_chamber: float | None = None
    time_total: float | None = None
    planned_time_s: float | None = None
    levelling: bool | None = None
    speed_factor: float | None = None
    tray_choices: dict[str, list[int]] | None = None


class PrinterTypeInfo(BaseModel):
    type: str
    name: str
    capabilities: list[str]
    access_code_label: str | None = None
    access_code_required: bool
    access_code_hint: str | None = None
    builtin: bool
    plugin: str | None = None
    model_hints: list[str] = Field(default_factory=list)
    manufacturer: str | None = None
    model: str | None = None
    enabled: bool = True
    source: str | None = None
    experimental: bool = False


class ControlLogEntry(BaseModel):
    time: float
    user: str | None = None
    printer: str | None = None
    printer_id: str | None = None
    action: str
    params: dict[str, Any] | None = None
    result: str | None = None


class IdleGuardStatus(BaseModel):
    minutes: int
    can_edit: bool
    printers: dict[str, int | None]


class UploadResponse(BaseModel):
    ok: bool
    filename: str
    started: bool


# ── UI REST: queue, planned starts and print requests (#184 slice 4 group 2) ─


class OkResponse(BaseModel):
    ok: bool


class QuietHoursSummary(BaseModel):
    enabled: bool
    queue: bool
    start: str
    end: str
    timezone: str
    open: bool


class QueueColorTool(BaseModel):
    t: int | None = None
    color: str | None = None
    name: str | None = None
    g: float | None = None


class QueuePrintInfo(BaseModel):
    version: int | None = None
    print_time: float | None = None
    filament_g: float | None = None
    filament_m: float | None = None
    layers: int | None = None
    layer_height: float | None = None
    height_mm: float | None = None
    color_map: list[QueueColorTool] | None = None


class QueueJob(BaseModel):
    id: str
    status: str
    inbox: bool | None = None
    ready_on: str | None = None
    quiet_hours_wait: str | None = None
    quiet_hours_override_on: str | None = None
    quiet_hours_override: bool | None = None
    source: str | None = None
    filename: str | None = None
    added_at: str | None = None
    owner: str | None = None
    via: str | None = None
    printer_type: str | None = None
    printer_id: str | None = None
    assigned_printer_id: str | None = None
    material: str | None = None
    colour: str | None = None
    quantity: int | None = None
    priority: int | None = None
    due: float | None = None
    not_before: float | None = None
    finish_by: float | None = None
    project: str | None = None
    reference: str | None = None
    note: str | None = None
    result: Literal["ok", "failed"] | None = None
    error: str | None = None
    filament_warning: str | None = None
    thumbnail: bool | str | None = None
    history_id: str | None = None
    print_id: str | None = None
    run_of: str | None = None
    gcode_printer_model: str | None = None
    gcode_filament_type: str | None = None
    print_info: QueuePrintInfo | None = None
    finished_at: str | None = None
    archived_at: str | None = None


class QueueList(BaseModel):
    jobs: list[QueueJob]
    quiet_hours: QuietHoursSummary


class QueueJobResponse(BaseModel):
    ok: bool
    job: QueueJob


class QueueArchiveRequest(BaseModel):
    ids: list[str]
    archived: bool = True


class QueueArchiveResponse(BaseModel):
    ok: bool
    changed: int


class PlannedResponse(BaseModel):
    ok: bool
    planned: PlannedPrint | None = None


class PrintRequestFile(BaseModel):
    name: str
    size: int | None = None


class PrintRequestJob(BaseModel):
    id: str
    status: str
    filename: str | None = None
    printer_id: str | None = None


class PrintRequestEstimate(BaseModel):
    start: float | None = None
    end: float | None = None


class PrintRequestHistoryEntry(BaseModel):
    at: str
    stage: str
    by: str | None = None
    note: str | None = None


class PrintRequest(BaseModel):
    id: str
    title: str
    stage: str
    created_at: str
    status: str | None = None
    owner: str | None = None
    source: str | None = None
    name: str | None = None
    email: str | None = None
    link: str | None = None
    note: str | None = None
    colour: str | None = None
    material: str | None = None
    quantity: int | None = None
    needed_by: float | None = None
    notify: bool | None = None
    files: list[PrintRequestFile] | None = None
    reply: str | None = None
    problem: str | None = None
    job_id: str | None = None
    job: PrintRequestJob | None = None
    estimate: PrintRequestEstimate | None = None
    history: list[PrintRequestHistoryEntry] | None = None
    token: str | None = None


class PrintRequestList(BaseModel):
    requests: list[PrintRequest]
    manage: bool


class PrintRequestResponse(BaseModel):
    ok: bool
    request: PrintRequest


# ── UI REST: history, stats, ledger and Spoolman (#184 slice 4 group 3) ─────


class HistoryPause(BaseModel):
    since: str | None = None
    duration_s: float | None = None
    category: str | None = None
    initiated_by: str | None = None


class HistorySpool(BaseModel):
    id: int
    g: float | None = None


class HistoryEntry(BaseModel):
    id: str
    timestamp: str
    started_at: str | None = None
    printer_id: str | None = None
    printer_name: str | None = None
    filename: str | None = None
    reference: str | None = None
    project: str | None = None
    note: str | None = None
    owner: str | None = None
    via: str | None = None
    started_by: str | None = None
    queue_job_id: str | None = None
    verdict: str | None = None
    end_state: str | None = None
    completed: bool | None = None
    print_time_s: float | None = None
    estimated_time_s: float | None = None
    filament_mm: float | None = None
    filament_g: float | None = None
    filament_estimated: bool | None = None
    current_layer: int | None = None
    total_layers: int | None = None
    material: str | None = None
    vendor: str | None = None
    spools: list[HistorySpool] | None = None
    snapshot: bool | None = None
    recovered: bool | None = None
    error_message: str | None = None
    error_code: str | None = None
    stop_reason: str | None = None
    initiated_by: str | None = None
    pauses: list[HistoryPause] | None = None
    revision: int | None = None


class HistoryStatsResults(BaseModel):
    complete: int
    cancelled: int
    error: int


class HistoryStatsPrinter(BaseModel):
    prints: int
    hours: float
    grams: float
    layers: int


class HistoryStatsSeriesPoint(BaseModel):
    key: str
    prints: int
    grams: float
    hours: float


class HistoryEstimateFile(BaseModel):
    filename: str
    prints: int
    estimated_s: int
    actual_s: int
    pct: float


class HistoryEstimates(BaseModel):
    prints: int
    median_pct: float | None = None
    files: list[HistoryEstimateFile]


class HistoryStats(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    estimates: HistoryEstimates
    prints: int
    results: HistoryStatsResults
    success_rate: float | None = None
    hours: float
    grams: float
    layers: int
    avg_print_s: int | None = None
    by_material: dict[str, float]
    by_printer: dict[str, HistoryStatsPrinter]
    failure_reasons: dict[str, int]
    bucket: Literal["day", "week", "month"]
    series: list[HistoryStatsSeriesPoint]
    from_: str | None = Field(default=None, alias="from")
    to: str | None = None


class LedgerSummary(BaseModel):
    unsent: int
    attention: int


class LedgerItem(BaseModel):
    id: str
    status: str
    history_id: str | None = None
    job_id: str | None = None
    printer_id: str | None = None
    spool_id: int | None = None
    grams: float | None = None
    mm: float | None = None
    created_at: int | None = None
    attempts: int | None = None
    last_error: str | None = None
    sent_at: int | None = None
    next_try_at: int | None = None
    location: str | None = None
    note: str | None = None
    part: int | None = None
    check: str | None = None
    moved_to: int | None = None
    printer_name: str | None = None
    filename: str | None = None


class LedgerList(BaseModel):
    summary: LedgerSummary
    items: list[LedgerItem]


class SpoolmanDbFilament(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str | int | None = None
    manufacturer: str | None = None
    name: str | None = None
    material: str | None = None
    density: float | None = None
    diameter: float | None = None
    weight: float | None = None
    spool_weight: float | None = None
    color_hex: str | None = None
    color_name: str | None = None
    extruder_temp: int | None = None
    bed_temp: int | None = None
    ean: list[str] | None = None


class FilamentMaterial(BaseModel):
    name: str
    density: float


class FilamentMeta(BaseModel):
    brands: list[str]
    materials: list[FilamentMaterial]


class ImportFilamentsRequest(BaseModel):
    brand: str


class ImportFilamentsResponse(BaseModel):
    brand: str
    created: int
    skipped: int
    total: int


# ── UI REST: account, settings, plugins, diagnostics, forensics and admin ────
# (#184 slice 4 group 4)


class FeatureInfo(BaseModel):
    key: str
    name: str
    description: str
    enabled: bool
    locked: bool
    lock_reason: str | None = None
    missing: bool
    risky: bool
    requires: list[str]


class FeatureUpdateRequest(BaseModel):
    key: str
    enabled: bool


class FeatureUpdateResponse(BaseModel):
    ok: bool
    features: list[FeatureInfo]
    cascaded: list[str]


class OnboardingSteps(BaseModel):
    printer: bool
    spoolman: bool
    notifications: bool
    users: bool


class OnboardingStatus(BaseModel):
    show: bool
    steps: OnboardingSteps


class OnboardingUpdateRequest(BaseModel):
    done: bool


class MeRole(BaseModel):
    name: str
    label: str


class MePermission(BaseModel):
    key: str
    label: str


class MePrinter(BaseModel):
    id: str
    name: str


class MeMilestone(BaseModel):
    key: str
    title: str
    reached: bool
    progress: float


class MeStats(BaseModel):
    model_config = ConfigDict(extra="allow")

    prints: int
    complete: int
    success_rate: int | None = None
    grams: float
    hours: float
    favourite_material: str | None = None
    favourite_printer: str | None = None
    favourite_printer_prints: int = 0
    longest_s: int = 0
    longest_file: str = ""
    biggest_g: float = 0
    biggest_file: str = ""
    first_at: str | int | float | None = None
    milestones: list[MeMilestone]


class MeJob(BaseModel):
    id: str | None = None
    filename: str | None = None
    status: str | None = None
    via: str | None = None
    printer: str | None = None
    added_at: str | None = None


class MeDevice(BaseModel):
    id: str
    name: str
    added: int | float | str | None = None


class MeNotificationSummary(BaseModel):
    own_events: bool
    events_on: int
    channels_on: int


class MeProfile(BaseModel):
    user: str
    role: MeRole
    permissions: list[MePermission]
    printers: list[MePrinter]
    all_printers: bool
    jobs: list[MeJob]
    commands: list[ControlLogEntry]
    devices: list[MeDevice]
    notifications: MeNotificationSummary
    sessions: int
    stats: MeStats
    generated: int


class SignedOutOthersResponse(BaseModel):
    ok: bool
    signed_out: int


class PluginNotifyTemplate(BaseModel):
    id: str
    event: str
    label: str
    description: str
    priority: str
    enabled: bool


class PluginNotifyTemplateInfo(BaseModel):
    id: str
    label: str
    description: str
    priority: str


class PluginNotify(BaseModel):
    id: str
    name: str
    version: str
    state: str
    consent: bool
    burst: int
    per_hour: int
    ceiling: int
    over_ceiling: bool
    images: bool = True
    templates: list[PluginNotifyTemplate]


class PluginNotifyView(BaseModel):
    enabled: bool
    burst: int
    per_hour: int
    templates: list[PluginNotifyTemplateInfo]


ChannelSettingValue = str | int | float | bool | None


class NotificationChannelField(BaseModel):
    model_config = ConfigDict(extra="allow")

    key: str
    type: str
    label: str
    help: str = ""
    placeholder: str = ""
    required: bool = False
    secret: bool = False
    shareable: bool = False
    fallback_shared: bool = False
    borrowed: bool = False
    visible_if: list[dict[str, Any]] = Field(default_factory=list)
    choices: list[str] | None = None
    min: int | float | None = None
    max: int | float | None = None
    default: ChannelSettingValue = None
    value: ChannelSettingValue = None
    set: bool | None = None
    error: str | None = None
    min_length: int | None = None
    max_length: int | None = None
    fallback_set: bool | None = None
    shared_value: ChannelSettingValue = None


class NotificationChannelInfo(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = ""
    key: str
    plugin: str = ""
    plugin_id: str = ""
    plugin_name: str = ""
    label: str
    help: str = ""
    user_help: str = ""
    supports_image: bool = True
    user_configuration: bool = True
    source: str = ""
    enabled: bool = True
    state: str = ""
    error: str | None = None
    configured: bool = False
    active: bool = False
    core: bool = False
    shared_fields: list[NotificationChannelField] = Field(default_factory=list)
    user_fields: list[NotificationChannelField] = Field(default_factory=list)
    fields: list[NotificationChannelField] = Field(default_factory=list)


class NotificationCoreField(BaseModel):
    model_config = ConfigDict(extra="allow")

    key: str
    label: str
    type: str
    source: str = "default"
    locked: bool = False


class NotificationChannelUpdateRequest(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    clear: list[str] = Field(default_factory=list)


class NotificationChannelUpdateResponse(BaseModel):
    ok: bool
    changed: list[str]
    channel: NotificationChannelInfo | None = None


class NotificationSettings(BaseModel):
    model_config = ConfigDict(extra="allow")

    plugin_notifications: list[PluginNotify]
    channels: list[NotificationChannelInfo] = Field(default_factory=list)
    fields: list[NotificationCoreField] = Field(default_factory=list)


class MyNotifications(BaseModel):
    user: str
    custom: bool
    events: dict[str, bool]
    plugin_notifications: list[PluginNotify]


class SharedNotifications(BaseModel):
    events: dict[str, Any]
    plugin_notifications: list[PluginNotify]


class SharedNotificationsUpdate(BaseModel):
    events: dict[str, Any]


class MyNotificationsUpdate(BaseModel):
    events: dict[str, bool] | None = None


class UserChannelField(NotificationChannelField):
    set: bool = False
    value: ChannelSettingValue = ""


class UserChannelView(BaseModel):
    enabled: bool
    configured: bool
    fields: list[UserChannelField]
    label: str = ""
    help: str = ""
    user_help: str = ""
    supports_image: bool = True


class MyChannelsResponse(BaseModel):
    channels: dict[str, UserChannelView]


class MyChannelUpdateRequest(BaseModel):
    channel: str
    enabled: bool | None = None
    values: dict[str, Any] = Field(default_factory=dict)
    clear: list[str] = Field(default_factory=list)


class MyChannelUpdateResponse(BaseModel):
    ok: bool
    channels: dict[str, UserChannelView]


class NotificationTransport(BaseModel):
    model_config = ConfigDict(extra="allow")

    key: str
    label: str
    help: str = ""
    user_help: str = ""
    source: str = ""
    plugin_id: str = ""
    plugin_name: str = ""
    version: str = ""
    enabled: bool = True
    state: str = ""
    error: str | None = None
    active: bool = False
    supports_image: bool = True
    user_configuration: bool = True
    scopes: list[str] = Field(default_factory=list)
    shareable_fields: list[str] = Field(default_factory=list)
    shared_fields: list[NotificationChannelField] = Field(default_factory=list)
    user_fields: list[NotificationChannelField] = Field(default_factory=list)
    commands_destination_id: str | None = None
    destination_count: int = 0


class NotificationTransportsResponse(BaseModel):
    transports: list[NotificationTransport]


class NotificationTransportUpdateRequest(BaseModel):
    commands_destination_id: str | None = None


class NotificationDestination(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    transport: str
    name: str
    owner: str = ""
    enabled: bool = True
    share_credentials: bool = False
    use_shared_credentials: bool = False
    fields: list[NotificationChannelField] = Field(default_factory=list)
    configured: bool = False
    active: bool = False
    state: str = ""
    reason: str | None = None
    transport_label: str = ""
    supports_image: bool = True
    available: bool = True
    borrowers: int = 0
    share_credentials_supported: bool = False
    shared_credentials_available: bool = False
    commands_used_by: list[str] = Field(default_factory=list)


class NotificationDestinationsResponse(BaseModel):
    destinations: list[NotificationDestination]


class NotificationDestinationCreateRequest(BaseModel):
    transport: str
    name: str
    enabled: bool = True
    share_credentials: bool = False
    use_shared_credentials: bool = False
    values: dict[str, Any] = Field(default_factory=dict)


class NotificationDestinationUpdateRequest(BaseModel):
    name: str | None = None
    enabled: bool | None = None
    share_credentials: bool | None = None
    use_shared_credentials: bool | None = None
    values: dict[str, Any] = Field(default_factory=dict)
    clear: list[str] = Field(default_factory=list)
    confirm_borrowers: bool = False


class NotificationDestinationResponse(BaseModel):
    ok: bool = True
    destination: NotificationDestination


class NotificationDestinationDeleteResponse(BaseModel):
    ok: bool
    commands_cleared: list[str] = Field(default_factory=list)


class NotificationDestinationTestResponse(BaseModel):
    ok: bool
    message: str


class MyChannelTestResponse(BaseModel):
    ok: bool
    message: str


class PushSubscribeRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    endpoint: str = ""
    keys: dict[str, str] | None = None


class PushUnsubscribeRequest(BaseModel):
    endpoint: str = ""


class PushResponse(BaseModel):
    ok: bool


class UserInfo(BaseModel):
    username: str
    role: str
    printers: list[str] | Literal["*"] | None = None
    created: str | None = None


class UsersListResponse(BaseModel):
    users: list[UserInfo]
    current: str


class UserCreateRequest(BaseModel):
    username: str
    password: str
    role: str
    printers: list[str] | Literal["*"] | None = None


class UserUpdateRequest(BaseModel):
    password: str | None = None
    role: str | None = None
    printers: list[str] | Literal["*"] | None = None


class UserResponse(BaseModel):
    ok: bool
    user: UserInfo | None = None


class RolePermission(BaseModel):
    key: str
    label: str


class RoleInfo(BaseModel):
    name: str
    label: str
    permissions: list[str]
    all: bool
    printers: list[str] | Literal["*"]
    all_printers: bool
    builtin: bool
    protected: bool
    in_use: int


class RolesListResponse(BaseModel):
    roles: list[RoleInfo]
    permissions: list[RolePermission]


class RoleCreateRequest(BaseModel):
    name: str
    permissions: list[str] = Field(default_factory=list)
    label: str = ""
    printers: list[str] | Literal["*"] | None = None


class RoleUpdateRequest(BaseModel):
    permissions: list[str] | None = None
    label: str | None = None
    printers: list[str] | Literal["*"] | None = None


class RoleRef(BaseModel):
    name: str


class RoleCreateResponse(BaseModel):
    ok: bool
    role: RoleRef


class SecurityStatusResponse(BaseModel):
    auth_enabled: bool


class ApiKeyInfo(BaseModel):
    id: str
    name: str
    owner: str | None = None
    printers: list[str] | Literal["*"] | None = None
    scope: str
    scopes: list[str] | None = None
    hint: str
    created: str
    last_used: str | None = None
    expires_at: str | None = None


class ApiTokensListResponse(BaseModel):
    tokens: list[ApiKeyInfo]
    max: int


class ApiTokenCreateRequest(BaseModel):
    name: str
    scope: str = "read"
    printer: str | None = None


class ApiTokenCreateResponse(BaseModel):
    key: str
    token: ApiKeyInfo


class ApiTokenRotateResponse(BaseModel):
    key: str
    token: ApiKeyInfo
    previous: ApiKeyInfo


class PluginVisibilityCondition(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    field: str
    equals: Any = None
    in_: list[Any] | None = Field(default=None, alias="in")


PluginSettingValue = str | int | float | bool | None


class PluginSettingsField(BaseModel):
    key: str
    label: str
    type: str
    help: str
    placeholder: str
    required: bool
    group: str | None
    visible_if: list[PluginVisibilityCondition]
    choices: list[str] | None = None
    min: int | float | None = None
    max: int | float | None = None
    default: PluginSettingValue = None
    value: PluginSettingValue = None
    set: bool | None = None
    error: str | None = None
    min_length: int | None = None
    max_length: int | None = None


class PluginSettingsGroup(BaseModel):
    key: str
    label: str
    description: str


class PluginSettingsAction(BaseModel):
    key: str
    label: str
    fields: list[str]


class PluginDriverInfo(BaseModel):
    type: str
    capabilities: list[str]
    label: str
    access_code_label: str | None = None
    access_code_required: bool = False
    access_code_hint: str | None = None
    model_hints: list[str] = Field(default_factory=list)
    manufacturer: str | None = None
    model: str | None = None


class PluginView(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    plugin_id: str | None = None
    name: str
    version: str
    state: str
    error: str | None = None
    schema_: int | None = Field(default=None, alias="schema")
    groups: list[PluginSettingsGroup]
    fields: list[PluginSettingsField]
    actions: list[PluginSettingsAction]
    notify: PluginNotifyView | None = None
    source: str | None = None
    enabled: bool | None = None
    driver: PluginDriverInfo | None = None
    channel: NotificationChannelInfo | None = None


class RefusedPlugin(BaseModel):
    directory: str
    state: str
    error: str


class PluginListResponse(BaseModel):
    plugins: list[PluginView]
    refused: list[RefusedPlugin]
    upload_enabled: bool


class PluginSettingsPatchRequest(BaseModel):
    values: dict[str, PluginSettingValue] = Field(default_factory=dict)
    clear: list[str] = Field(default_factory=list)


class PluginSettingsPatchResponse(BaseModel):
    ok: bool
    changed: list[str]
    settings: PluginView


class PluginNotifyPatchRequest(BaseModel):
    enabled: bool


class PluginEnablePatchRequest(BaseModel):
    enabled: bool


class PluginNotifyPatchResponse(BaseModel):
    ok: bool
    plugin_id: str
    enabled: bool


class PluginActionRequest(BaseModel):
    values: dict[str, PluginSettingValue] = Field(default_factory=dict)
    printer_id: str | None = None
    print_id: str | None = None


class PluginActionResult(BaseModel):
    model_config = ConfigDict(extra="allow")

    ok: bool
    message: str = ""


class PluginUIComponent(BaseModel):
    component: str
    data: dict[str, Any]


class PluginUIItem(BaseModel):
    slot: str
    plugin_id: str
    key: str
    permission: str
    label: str | None = None
    icon: str | None = None
    components: list[PluginUIComponent]


class PluginUISnapshot(BaseModel):
    contract: int
    slots: list[PluginUIItem]


class PluginInstallManifest(BaseModel):
    id: str
    name: str
    version: str
    api_version: int
    requires: list[str]
    entry: str
    has_settings: bool
    checks: list[str]


class PluginInstallUIEntry(BaseModel):
    slot: str
    label: str
    permission: str
    action: str | None = None
    when: str | None = None
    icon: str | None = None
    confirm: str | None = None


class PluginInstallUnsupported(BaseModel):
    printer_id: str
    missing: list[str]


class PluginInstallActivation(BaseModel):
    supported: list[str]
    unsupported: list[PluginInstallUnsupported]
    none: bool


class PluginInstallAsks(BaseModel):
    capabilities: list[str]
    plugin_requires: list[str]
    activation: PluginInstallActivation
    ui: list[PluginInstallUIEntry]
    permissions: list[str]


class PluginInstallPreview(BaseModel):
    token: str
    manifest: PluginInstallManifest
    asks: PluginInstallAsks
    upgrade_from: str | None = None
    downgrade: bool
    reinstall: bool
    expires_in_s: int


class PluginInstallResult(BaseModel):
    ok: bool
    state: str
    id: str
    version: str


class IntegrationField(BaseModel):
    key: str
    label: str
    type: str
    source: str
    locked: bool
    value: PluginSettingValue = None
    set: bool | None = None


class IntegrationTestResult(BaseModel):
    ok: bool
    message: str
    at: str | None = None


class IntegrationsResponse(BaseModel):
    fields: list[IntegrationField]
    tests: dict[str, IntegrationTestResult | None]
    server_settings: dict[str, str]


class IntegrationsPatchRequest(BaseModel):
    values: dict[str, PluginSettingValue] = Field(default_factory=dict)
    clear: list[str] = Field(default_factory=list)


class IntegrationsPatchResponse(BaseModel):
    ok: bool
    fields: list[IntegrationField]


class IntegrationTestResponse(BaseModel):
    ok: bool
    message: str


class UpdateNotice(BaseModel):
    version: str
    url: str
    notes: str


class MovedNotice(BaseModel):
    image: str


class UpdateStatusResponse(BaseModel):
    version: str
    channel: str | None = None
    update: UpdateNotice | None = None
    moved: MovedNotice | None = None


class UpdateSkipRequest(BaseModel):
    version: str = ""


class DatasetLabelRequest(BaseModel):
    printer_id: str
    label: str | None = None


class ServicePrinter(BaseModel):
    id: str
    name: str
    type: str | None = None
    hours: float


class ServiceTask(BaseModel):
    id: str
    printer_id: str
    name: str
    kind: str | None = None
    interval_hours: float | None = None
    interval_days: float | None = None
    last_done: str | None = None
    unit: str
    interval: float
    since: float
    hours_since: float
    remaining: float
    due: bool


class ServiceLogEntry(BaseModel):
    id: str
    printer_id: str
    kind: str
    note: str = ""
    date: str
    hours: float
    task_id: str | None = None
    created_at: float | None = None


class ServiceErrorEntry(BaseModel):
    timestamp: str | None = None
    printer_id: str
    printer_name: str | None = None
    filename: str | None = None
    error_code: str | int | None = None
    error_message: str | None = None


class ServiceErrorCode(BaseModel):
    model_config = ConfigDict(extra="allow")

    code: str | int
    category: str | None = None
    message: str | None = None
    action: str | None = None


class ServiceBook(BaseModel):
    kinds: list[str]
    printers: list[ServicePrinter]
    tasks: list[ServiceTask]
    log: list[ServiceLogEntry]
    errors: list[ServiceErrorEntry]
    error_code_reference: dict[str, list[ServiceErrorCode]]


class ServiceHoursItem(BaseModel):
    hours: float


class ServiceHoursResponse(BaseModel):
    ok: bool
    item: ServiceHoursItem


class ServiceTaskCreated(BaseModel):
    id: str
    printer_id: str
    name: str
    kind: str | None = None
    interval_hours: float | None = None
    interval_days: float | None = None
    done_at_hours: float | None = None
    since_ts: float | None = None
    created_at: float | None = None
    last_done: str | None = None
    notified: bool | None = None


class ServiceTaskResponse(BaseModel):
    ok: bool
    item: ServiceTaskCreated


class ServiceLogResponse(BaseModel):
    ok: bool
    item: ServiceLogEntry


class BackupFile(BaseModel):
    name: str
    size: int
    modified: float


class BackupManifestEntry(BaseModel):
    name: str
    sha256: str


class BackupSkippedEntry(BaseModel):
    name: str
    reason: str


class BackupManifest(BaseModel):
    model_config = ConfigDict(extra="allow")

    spooler_version: str
    created_at: str | None = None
    includes_secrets: bool = False
    includes_plugin_secrets: bool = True
    includes_files: bool = False
    files: list[BackupManifestEntry] = Field(default_factory=list)
    skipped: list[BackupSkippedEntry] = Field(default_factory=list)


class RestoreResponse(BaseModel):
    ok: bool
    manifest: BackupManifest
    message: str


class StorageClass(BaseModel):
    id: str
    label: str
    count: int
    bytes: int
    oldest_mtime: float | None = None
    newest_mtime: float | None = None
    unreadable: int = 0


class PrinterStorage(BaseModel):
    supported: bool
    total_bytes: int | None = None
    used_bytes: int | None = None
    free_bytes: int | None = None
    file_count: int | None = None


class StoragePrinter(BaseModel):
    id: str
    name: str
    type: str
    storage: PrinterStorage


class StorageDisk(BaseModel):
    total_bytes: int | None = None
    used_bytes: int | None = None
    free_bytes: int | None = None


class StorageReport(BaseModel):
    generated_at: float
    disk: StorageDisk
    classes: list[StorageClass]
    printers: list[StoragePrinter]
    low_free: bool


class ForensicsSession(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    status: str
    started_at: str
    started_at_ts: float | None = None
    ended_at: str | None = None
    ended_at_ts: float | None = None
    note: str | None = None
    printer_id: str | None = None
    raw: bool | None = None
    pre_roll: bool | None = None
    record_count: int | None = None
    dropped: int | None = None


class ForensicsProbe(BaseModel):
    id: str
    issue: int
    issue_url: str
    description: str
    trigger: str
    fields: list[str]
    max_bytes: int


class ForensicsCapture(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    probe: str
    issue: int
    issue_url: str
    captured_at: str
    captured_at_ts: float | None = None
    printer_id: str | None = None
    printer_type: str | None = None
    firmware_version: str | None = None
    spooler_version: str | None = None
    size: int | None = None
    fields: dict[str, Any] | None = None


class ForensicsTimelineRecord(BaseModel):
    model_config = ConfigDict(extra="allow")

    v: int | None = None
    seq: int
    ts: float | None = None
    time: str
    subsystem: str
    kind: str
    name: str
    printer_id: str | None = None
    print_id: str | None = None
    correlation_id: str | None = None
    payload: Any = None
    raw: str | None = None


class ForensicsCaptureLimits(BaseModel):
    per_capture_bytes: int
    total_bytes: int
    keep_days: int
    max_probes: int


class ForensicsStatus(BaseModel):
    recent_count: int
    recent_limit: int
    session_limit: int
    sessions: list[ForensicsSession]
    active: list[ForensicsSession]
    captures_enabled: bool
    probes: list[ForensicsProbe]
    captures: list[ForensicsCapture]
    capture_limits: ForensicsCaptureLimits


class ForensicsRecent(BaseModel):
    records: list[ForensicsTimelineRecord]
    limit: int


class ForensicsStartRequest(BaseModel):
    note: str = ""
    printer_id: str | None = None
    raw: bool = False
    pre_roll: bool = True


class ForensicsStartResponse(BaseModel):
    ok: bool
    session: ForensicsSession


class ForensicsStopRequest(BaseModel):
    id: str


class ForensicsStopResponse(BaseModel):
    ok: bool
    session: ForensicsSession


class ForensicsCapturesEnabledRequest(BaseModel):
    enabled: bool


class ForensicsCapturesEnabledResponse(BaseModel):
    ok: bool
    enabled: bool


class ForensicsCaptureResponse(BaseModel):
    capture: ForensicsCapture


# ── external API (/api/external/v1) ─────────────────────────────────────────

ExternalResult = Literal["complete", "cancelled", "error"]


class ExternalCause(BaseModel):
    text: str
    message: str | None = None
    category: str | None = None
    category_label: str | None = None
    code: str | None = None
    initiated_by: str | None = None
    initiated_by_label: str | None = None


class ExternalSpool(BaseModel):
    id: int | None = None
    g: float | None = None
    name: str | None = None
    material: str | None = None
    vendor: str | None = None
    color_hex: str | None = None


class ExternalPause(BaseModel):
    since: str | None = None
    until: str | None = None
    duration_s: float | None = None
    category: str | None = None
    category_label: str | None = None
    initiated_by: str | None = None
    initiated_by_label: str | None = None


class ExternalHistoryItem(BaseModel):
    id: str
    ended_at: str
    started_at: str | None = None
    printer_id: str | None = None
    printer_name: str | None = None
    file: str | None = None
    result: ExternalResult
    result_label: str
    cause: ExternalCause | None = None
    print_time_s: int
    filament_mm: float
    filament_m: float
    filament_g: float
    material: str | None = None
    vendor: str | None = None
    spools: list[ExternalSpool]
    pauses: list[ExternalPause]
    reference: str
    has_picture: bool
    picture_url: str | None = None
    raw: dict[str, Any] | None = None


class ExternalHistoryList(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[ExternalHistoryItem]


class ExternalIndex(BaseModel):
    name: str
    version: int
    scope: str
    scopes: list[str]
    endpoints: list[str]


class ExternalGcodePause(BaseModel):
    layer: int
    z: str | int | float | None = None
    pct: float | None = None


class ExternalGcodeEvent(BaseModel):
    kind: str
    layer: int
    z: str | int | float | None = None
    pct: float | None = None
    tool: int | None = None
    color: str | None = None
    material: str | None = None


class ExternalTray(BaseModel):
    tray_id: int
    spool_id: int | None = None
    name: str | None = None
    material: str | None = None
    vendor: str | None = None
    color_hex: str | None = None
    remaining_g: float | None = None
    total_g: float | None = None
    remaining_pct: int | None = None
    archived: bool | None = None
    stale: bool
    status: str


class ExternalSlotMap(BaseModel):
    t: int
    canvas_id: int = 0
    tray_id: int


class ExternalPrinter(BaseModel):
    id: str
    name: str
    type: str
    connected: bool
    state: str | None = None
    offline_reason: str | None = None
    offline_since: float | None = None
    gcode_pauses: list[ExternalGcodePause]
    gcode_layers: int | None = None
    gcode_events: list[ExternalGcodeEvent]
    slot_map: list[ExternalSlotMap]
    trays: list[ExternalTray]


class ExternalPrinters(BaseModel):
    items: list[ExternalPrinter]


class ExternalStatsResults(BaseModel):
    complete: int
    cancelled: int
    error: int


class ExternalStatsPrinter(BaseModel):
    prints: int
    hours: float
    grams: float
    layers: int


class ExternalStatsSeriesPoint(BaseModel):
    key: str
    prints: int
    grams: float
    hours: float


class ExternalEstimateFile(BaseModel):
    filename: str
    prints: int
    estimated_s: int
    actual_s: int
    pct: float


class ExternalEstimates(BaseModel):
    prints: int
    median_pct: float | None = None
    files: list[ExternalEstimateFile]


class ExternalStats(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    estimates: ExternalEstimates
    prints: int
    results: ExternalStatsResults
    success_rate: float | None = None
    hours: float
    grams: float
    layers: int
    avg_print_s: int | None = None
    by_material: dict[str, float]
    by_printer: dict[str, ExternalStatsPrinter]
    failure_reasons: dict[str, int]
    bucket: Literal["day", "week", "month"]
    series: list[ExternalStatsSeriesPoint]
    from_: str | None = Field(default=None, alias="from")
    to: str | None = None


class ReferenceUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reference: str | int | float | None = None


class ReferenceUpdateResponse(BaseModel):
    ok: bool
    reference: str


class ExternalRequestEstimate(BaseModel):
    start: int | float | None = None
    end: int | float | None = None


class ExternalRequestHistoryEntry(BaseModel):
    at: str | None = None
    stage: str


class ExternalRequestView(BaseModel):
    title: str
    created_at: str
    link: str
    note: str
    colour: str
    material: str
    quantity: int
    needed_by: float | int | None = None
    name: str
    reply: str
    stage: str
    problem: str | None = None
    estimate: ExternalRequestEstimate | None = None
    files: list[str]
    history: list[ExternalRequestHistoryEntry]


class ExternalRequestCreate(BaseModel):
    title: str
    name: str
    email: str | None = None
    link: str | None = None
    note: str | None = None
    colour: str | None = None
    material: str | None = None
    quantity: int | str | None = None
    needed_by: str | int | float | None = None
    notify: bool | None = None


class ExternalRequestCreated(BaseModel):
    ok: bool
    token: str
    follow: str
    request: ExternalRequestView


class ExternalRequestFileResponse(BaseModel):
    ok: bool
    request: ExternalRequestView


# ── OctoPrint slicer upload ─────────────────────────────────────────────────


class OctoPrintVersion(BaseModel):
    api: str
    server: str
    text: str


class OctoPrintFileRefs(BaseModel):
    resource: str


class OctoPrintLocalFile(BaseModel):
    name: str
    origin: str
    refs: OctoPrintFileRefs


class OctoPrintFiles(BaseModel):
    local: OctoPrintLocalFile


class OctoPrintUploadResponse(BaseModel):
    done: bool
    files: OctoPrintFiles


# ── Moonraker host for slicers ──────────────────────────────────────────────


class MoonrakerServerInfoResult(BaseModel):
    klippy_connected: bool
    klippy_state: str
    machine_name: str
    moonraker_version: str
    components: list[str]


class MoonrakerServerInfoResponse(BaseModel):
    result: MoonrakerServerInfoResult


class MoonrakerLane(BaseModel):
    lane: str
    material: str
    color: str
    nozzle_temp: int | None = None
    spool_id: int | None = None


class MoonrakerLaneDataResult(BaseModel):
    namespace: str
    value: dict[str, MoonrakerLane]


class MoonrakerLaneDataResponse(BaseModel):
    result: MoonrakerLaneDataResult


class MoonrakerUploadItem(BaseModel):
    path: str
    root: str


class MoonrakerUploadResponse(BaseModel):
    item: MoonrakerUploadItem
    print_started: bool
    print_queued: bool
    action: str


class MoonrakerStartResponse(BaseModel):
    result: str
