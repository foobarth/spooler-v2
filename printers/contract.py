"""The driver contract: canonical snapshots, driver metadata and host callbacks.

The public, standard-library-only definitions live in ``spooler_plugin.contract``
so driver plugins can import them without importing Spooler core modules. This
module re-exports them unchanged for core callers.
"""

from spooler_plugin.contract import (
    ACTIVE_STATES,
    END_STATES,
    KIND_BY_STATE,
    LEGACY_CODE_BY_STATE,
    OFFLINE_REASONS,
    PAUSED_STATES,
    PRINTING_STATES,
    RECOVERING_STATE,
    SERVICE_STATE,
    STATES,
    STATE_BY_LEGACY_CODE,
    Driver,
    DriverError,
    DriverHost,
    DriverMetadata,
    PrinterDriver,
    canonical_canvas,
    classify_offline_reason,
    classify_state_transition,
    empty_snapshot,
    first_num,
    is_number,
    normalize_snapshot,
    print_state_from_status_code,
    progress_percent,
    speed_factor,
    state_from_status_code,
)

__all__ = [
    "ACTIVE_STATES", "END_STATES", "KIND_BY_STATE", "LEGACY_CODE_BY_STATE",
    "OFFLINE_REASONS", "PAUSED_STATES", "PRINTING_STATES", "RECOVERING_STATE",
    "SERVICE_STATE", "STATES", "STATE_BY_LEGACY_CODE", "Driver", "DriverError",
    "DriverHost", "DriverMetadata", "PrinterDriver", "canonical_canvas",
    "classify_offline_reason", "classify_state_transition", "empty_snapshot",
    "first_num", "is_number", "normalize_snapshot", "print_state_from_status_code",
    "progress_percent", "speed_factor", "state_from_status_code",
]
