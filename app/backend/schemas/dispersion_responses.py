"""Wire shapes shared by dispersion capture, calibration and historical WDT data."""

from typing import Any, Literal

from pydantic import Field

from .acquisition_responses import AcquisitionDeviceEvent, AcquisitionEventDetails, CaptureTurnResponse
from .responses import JsonNumber, OpenResponse

DispersionStatus = Literal[
    "draft", "pre_excitation", "burn", "dark", "paused", "stopping", "completed", "failed", "stopped",
]
CalibrationState = Literal["draft", "published", "superseded"]
Phase = Literal["burn", "dark"]


class DispersionCoordinateResponse(OpenResponse):
    ccd_index: int
    point_index: int


class DispersionLineResponse(OpenResponse):
    id: int
    task_id: int
    element: str
    wavelength_nm: JsonNumber
    ccd_index: int
    expected_position: JsonNumber | None
    located_position: JsonNumber | None
    saved_position: JsonNumber | None
    position_state: Literal["pending", "located", "saved"]
    position_source: str | None
    position_frame_id: int | None
    adjustment_points: JsonNumber
    created_at: str
    updated_at: str


class DispersionLineDeletion(OpenResponse):
    id: int
    deleted: bool


class DispersionLocationError(OpenResponse):
    line_id: int
    code: str
    message: str
    details: dict[str, Any]


class DispersionLocationsResponse(OpenResponse):
    task_id: int
    located: list[DispersionLineResponse]
    errors: list[DispersionLocationError]
    all_succeeded: bool


class DispersionResidual(OpenResponse):
    line_id: int
    element: str
    wavelength_nm: JsonNumber
    ccd_index: int
    measured_position: JsonNumber
    predicted_position: JsonNumber
    residual_points: JsonNumber


class DispersionStepError(DispersionResidual):
    step_error: JsonNumber


class DispersionLegacyResults(OpenResponse):
    quadratic_coefficient: JsonNumber
    linear_coefficient: JsonNumber
    intercept: JsonNumber
    wave_per_step: JsonNumber | None
    wavelength_range: tuple[JsonNumber, JsonNumber] = Field(strict=False)
    step_range: tuple[JsonNumber, JsonNumber] = Field(strict=False)
    maximum_error: JsonNumber
    rows: list[DispersionStepError]


class DispersionCalibrationResponse(OpenResponse):
    id: int
    name: str
    version: int
    state: CalibrationState
    calibration_id: int | None
    ccd_layout_id: int
    source_task_id: int | None
    coefficients: list[JsonNumber]
    residuals: list[DispersionResidual]
    wavelength_min: JsonNumber
    wavelength_max: JsonNumber
    residual_rms: JsonNumber
    residual_max: JsonNumber
    point_count: int
    residual_limit_points: JsonNumber
    publishable: bool
    created_at: str
    legacy_results: DispersionLegacyResults | None = None
    display_name: str = None
    archived: bool = None
    inputs_current: bool = None


class DispersionManagementResponse(OpenResponse):
    id: int
    action: Literal["delete", "rename", "archive", "restore"]


class DispersionBindingResponse(OpenResponse):
    id: int
    method_version_id: int
    method_id: int
    method_version: int
    calibration_version_id: int
    created_by: int | None
    created_at: str


class DispersionBindingSummary(DispersionBindingResponse):
    calibration_name: str
    calibration_version: int
    calibration_state: CalibrationState


class DispersionLayout(OpenResponse):
    id: int
    name: str
    frame_count: int
    ccds_per_frame: int
    points_per_ccd: int
    ccd_indices: list[int]
    point_width_um: JsonNumber


class DispersionTaskLayout(DispersionLayout):
    gap_points: list[JsonNumber]


class DispersionLayoutOption(DispersionLayout):
    wavelength_min: JsonNumber
    wavelength_max: JsonNumber


class DispersionProfile(OpenResponse):
    id: int
    name: str
    transport: str
    screen_width_mm: JsonNumber = None
    screen_resolution_px: int = None


class DispersionProfileOption(DispersionProfile):
    frame_count: int
    ccds_per_frame: int
    points_per_ccd: int
    ccd_indices: list[int]


class DispersionDefaultsResponse(OpenResponse):
    pre_excitation_seconds: JsonNumber
    sampling_period_seconds: JsonNumber
    frame_count: int
    dark_frame_count: int


class DispersionLegacySource(OpenResponse):
    id: int
    format: Literal["wdt"]
    sample_name: str
    band_name: str
    band_id: int | None
    source_sha256: str
    record_index: int
    sample_no: int | None
    measure_time: str | None
    source_filename: str | None


class DispersionOptionsResponse(OpenResponse):
    gap_limits_um: tuple[JsonNumber, JsonNumber] = Field(strict=False)
    preliminary_defaults: DispersionDefaultsResponse
    legacy_sources: list[DispersionLegacySource]
    ccd_layouts: list[DispersionLayoutOption]
    calibration_versions: list[DispersionCalibrationResponse]
    device_profiles: list[DispersionProfileOption]
    states: list[DispersionStatus]


class DispersionLegacyLine(OpenResponse):
    line_id: int
    ccd_index: int
    point_index: JsonNumber | None
    measured_step: JsonNumber | None


class DispersionFrameSummary(OpenResponse):
    phase: Phase
    frame_count: int
    last_frame_index: int


class DispersionEventDetails(AcquisitionEventDetails):
    simulated_points_sha256: str = None
    frame_size: int = None
    byte_length: int = None
    headers: list[int] = None
    mirror: bool = None
    ccd_indices: list[int] = None
    seed: int = None


class DispersionEvent(AcquisitionDeviceEvent):
    # Imported WDT snapshots store the CCDs and provenance without device state.
    event_type: str = None
    state: str = None
    details: DispersionEventDetails = None


class DispersionTurnPage(OpenResponse):
    id: int
    turn_index: int
    angle_deg: JsonNumber
    status: DispersionStatus


class DispersionTaskResponse(OpenResponse):
    id: int
    name: str
    status: DispersionStatus
    paused_from: str | None
    device_profile_id: int
    ccd_layout_id: int
    method_id: int | None
    method_version: int | None
    frame_count: int
    dark_frame_count: int
    pre_excitation_seconds: JsonNumber
    sampling_period_seconds: JsonNumber
    residual_limit_points: JsonNumber
    ccd_indices: list[int]
    condition: dict[str, Any]
    adapter_session_id: str | None
    burn_frames_captured: int
    dark_frames_captured: int
    last_frame_index: int | None
    last_event: DispersionEvent | None
    failure_code: str | None
    failure_message: str | None
    lines: list[DispersionLineResponse]
    legacy_lines: list[DispersionLegacyLine] = None
    frame_summary: list[DispersionFrameSummary]
    calibrations: list[DispersionCalibrationResponse]
    layout: DispersionTaskLayout
    profile: DispersionProfile
    created_at: str
    updated_at: str
    active_capture_id: int = None
    positioning: bool = None
    position_controlled: bool = None
    capture_turn: CaptureTurnResponse = None
    capture_turns: list[DispersionTurnPage] = None
    stop_confirmed: bool = None


class DispersionSourceHeader(OpenResponse):
    # Historical frames can have an empty header object instead of the WDT pair.
    source_record_id: int = None
    source_frame_index: int = None


class DispersionFrameResponse(OpenResponse):
    id: int
    task_id: int
    phase: Phase
    frame_index: int
    ccd_index: int
    points: list[int]
    points_count: int
    points_sha256: str
    sha256: str
    headers: list[int] | DispersionSourceHeader
    byte_length: int
    virtual_time_ms: JsonNumber
    captured_at: str


class DispersionObservationResponse(OpenResponse):
    task_id: int
    label: str
    point_width_um: JsonNumber
    ccd: int
    exposure: tuple[int, int] = Field(strict=False)
    points: list[JsonNumber]
    frame_sha256: list[str]
