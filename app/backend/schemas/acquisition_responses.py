"""Public sample and evaporation acquisition task responses."""

from typing import Any, Literal

from pydantic import Field

from .acquisition import AcquisitionMonitoringSummary
from .responses import JsonNumber, OpenResponse

SampleKind = Literal["evaporation", "blank", "normal", "standard", "test", "preheat"]
StorageMode = Literal["averaged", "full_interval"]
AcquisitionState = Literal[
    "draft", "countdown", "pre_excitation", "burn", "dark", "between_repeats",
    "paused", "stopping", "completed", "failed", "stopped",
]


class AcquisitionBandSummary(OpenResponse):
    id: int
    ccd_index: int
    storage_mode: StorageMode
    points_count: int
    burn_frame_count: int
    dark_frame_count: int
    mean_sha256: str
    burn_sha256: str | None
    dark_sha256: str | None
    turn_index: int = None
    angle_deg: float = None


class AcquisitionDisposal(OpenResponse):
    sample_id: int
    reason: str
    created_by: int | None
    created_at: str


class AcquisitionSampleResponse(OpenResponse):
    sample_session_id: str | None = None
    sample_order: int | None = None
    sample_hidden: bool = False
    compensation_notice: str = None
    id: int
    task_id: int
    queue_item_id: int | None
    repeat_index: int
    sample_name_original: str
    sample_name: str
    sample_kind: SampleKind
    storage_mode: StorageMode
    status: Literal["collecting", "completed", "failed", "stopped"]
    finalized: bool
    discarded: bool
    disposal: AcquisitionDisposal | None
    result_sha256: str | None
    failure_code: str | None
    failure_message: str | None
    bands: list[AcquisitionBandSummary]
    created_at: str
    completed_at: str | None
    updated_at: str


class AcquisitionMessageResponse(OpenResponse):
    id: int
    task_id: int
    level: Literal["info", "warning", "error", "success"]
    code: str
    message: str
    details: dict[str, Any]
    details_json: str
    created_at: str


class AcquisitionIntervalResponse(OpenResponse):
    id: int
    task_id: int
    repeat_index: int
    label: str
    start_frame_index: int
    end_frame_index: int
    created_by: int | None
    created_at: str


class CaptureTurnResponse(OpenResponse):
    group: str = None
    turn_index: int
    angle_deg: JsonNumber
    multiple: bool


class CaptureTurnPageResponse(OpenResponse):
    id: int
    turn_index: int
    angle_deg: JsonNumber
    status: AcquisitionState


class AcquisitionTurnLine(OpenResponse):
    id: str
    element: str
    wavelength_nm: float
    actual_wavelength_nm: float
    ccd_index: int
    point_index: float
    exposure_interval: tuple[int, int] | None = Field(strict=False)


class AcquisitionTurnPlan(OpenResponse):
    turn_index: int
    angle_deg: float
    wavelength_nm: float | None
    priority: int
    key_band: bool
    ccd_indices: list[int]
    start_frame: int
    end_frame: int
    lines: list[AcquisitionTurnLine]
    geometry: dict[str, Any]
    monitoring: dict[str, Any]


class AcquisitionTurns(OpenResponse):
    multiple: bool
    turn_index: int
    completed_turns: int
    positioned: bool
    awaiting_turn: bool = None
    plan: list[AcquisitionTurnPlan]


class AcquisitionLayoutResponse(OpenResponse):
    id: int
    name: str
    points_per_ccd: int
    point_width_um: float
    ccd_indices: list[int]


class AcquisitionProfileResponse(OpenResponse):
    id: int
    name: str
    transport: str
    mirror: bool
    screen_width_mm: float
    screen_resolution_px: int


class AcquisitionEventCcd(OpenResponse):
    # Stored CCD events can contain just an index and points, even before trimming.
    ccd_index: int
    points: list[int] = None
    points_count: int = None
    dtype: Literal["uint16"] = None
    endianness: Literal["little"] = None
    compression: Literal["zlib"] = None
    points_sha256: str = None
    raw_transfer_sha256: str = None
    raw_byte_length: int = None
    peak: JsonNumber = None
    peak_position: int = None


class AcquisitionEventDetails(OpenResponse):
    sha256: str = None


class AcquisitionDeviceEvent(OpenResponse):
    # Earlier task records can contain only the event kind, state, and CCD list.
    event_type: str
    state: str
    occurred_at: str = None
    correlation_id: str = None
    frame_index: int | None = None
    frame_count: int | None = None
    ccds: list[AcquisitionEventCcd]
    message: str = None
    details: AcquisitionEventDetails = None


class AcquisitionQueueProgress(OpenResponse):
    queue_name: str
    completed: int
    total: int
    task_count: int
    next_item_id: int | None
    next_sample_name: str | None
    resume_task_id: int | None


class AcquisitionTaskResponse(OpenResponse):
    id: int
    task_kind: Literal["evaporation", "sample"]
    name: str
    status: AcquisitionState
    paused_from: str | None
    device_profile_id: int
    ccd_layout_id: int
    method_version_id: int | None
    method_id: int | None
    method_version: int | None
    queue_id: int | None
    queue_item_id: int | None
    queue_progress: AcquisitionQueueProgress = None
    sample_name: str
    sample_kind: SampleKind
    name_length: Literal[10, 12, 20]
    naming_mode: Literal["pre_recorded", "temporary", "post"]
    storage_mode: StorageMode
    repeat_count: int
    current_repeat_index: int
    completed_repeats: int
    burn_frame_count: int
    dark_frame_count: int
    countdown_seconds: float
    countdown_remaining: float
    pre_excitation_seconds: float
    sampling_period_seconds: float
    burn_cycle_seconds: float
    dark_cycle_seconds: float
    ccd_indices: list[int]
    excitation_condition: dict[str, Any]
    evaporation_condition: dict[str, Any]
    simulator: dict[str, Any]
    adapter_session_id: str | None
    burn_frames_captured: int
    dark_frames_captured: int
    last_event: AcquisitionDeviceEvent | None
    last_message: str
    progress: JsonNumber
    result_sha256: str | None
    failure_code: str | None
    failure_message: str | None
    layout: AcquisitionLayoutResponse
    profile: AcquisitionProfileResponse
    samples: list[AcquisitionSampleResponse]
    messages: list[AcquisitionMessageResponse]
    intervals: list[AcquisitionIntervalResponse]
    created_by: int | None
    created_at: str
    updated_at: str
    started_at: str | None
    completed_at: str | None
    discarded_at: str | None
    active_capture_id: int = None
    position_controlled: bool = None
    monitoring: AcquisitionMonitoringSummary = None
    capture_turn: CaptureTurnResponse = None
    capture_turns: list[CaptureTurnPageResponse] = None
    turns: AcquisitionTurns = None


class AcquisitionInterventionResponse(AcquisitionTaskResponse):
    monitoring: AcquisitionMonitoringSummary
