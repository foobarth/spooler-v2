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
    """A JSON response in the exact shape the stdlib handler used to send."""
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
    model_config = ConfigDict(extra="allow")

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
