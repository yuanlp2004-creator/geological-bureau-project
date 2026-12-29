"""Read models for the method editor and spectral-line detection."""

from typing import Any, Literal

from .methods import (
    CoordinateType, FitMode, InternalStandardMode, LineType, MethodStoredLine, MethodVersionState, PeakMode,
)
from .responses import JsonNumber, OpenResponse

EditorLimits = dict[str, list[JsonNumber] | JsonNumber]


class MethodLayoutOption(OpenResponse):
    id: int
    name: str
    frame_count: int
    ccds_per_frame: int
    points_per_ccd: int
    point_width_um: JsonNumber
    allow_drift_um: JsonNumber
    ccd_indices: list[int]
    ccd_labels: list[str]


class MethodCcdRange(OpenResponse):
    ccd_index: int
    wavelength_start_nm: JsonNumber
    wavelength_end_nm: JsonNumber
    safe_start_nm: JsonNumber
    safe_end_nm: JsonNumber


class MethodDispersionOption(OpenResponse):
    id: int
    name: str
    ccd_layout_id: int
    wavelength_min: JsonNumber
    wavelength_max: JsonNumber
    enabled: bool
    ccd_ranges: list[MethodCcdRange]


class MethodStorageMode(OpenResponse):
    value: Literal["averaged", "full_interval"]
    label: str


class MethodOptionsResponse(OpenResponse):
    dark_round_time_seconds: JsonNumber
    ccd_layouts: list[MethodLayoutOption]
    dispersion_calibrations: list[MethodDispersionOption]
    storage_modes: list[MethodStorageMode]
    limits: EditorLimits


class MethodOffsetResponse(OpenResponse):
    wavelength_delta_nm: JsonNumber
    point_delta: int
    ccd_index: int
    reference_point_index: int | None = None


class MethodDeletionResponse(OpenResponse):
    id: int
    deleted: bool


class SpectralLineTypeOption(OpenResponse):
    value: LineType
    label: str


class InternalStandardModeOption(OpenResponse):
    value: InternalStandardMode
    label: str


class PeakModeOption(OpenResponse):
    value: PeakMode
    label: str


class FitModeOption(OpenResponse):
    value: FitMode
    label: str


class CoordinateTypeOption(OpenResponse):
    value: CoordinateType
    label: str


class SpectralLineOptionsResponse(OpenResponse):
    element_symbols: list[str]
    line_types: list[SpectralLineTypeOption]
    internal_standard_modes: list[InternalStandardModeOption]
    peak_modes: list[PeakModeOption]
    fit_modes: list[FitModeOption]
    coordinate_types: list[CoordinateTypeOption]
    limits: EditorLimits


class LineDetectabilityResponse(OpenResponse):
    detectable: bool
    reason_code: str
    message: str
    ccd_index: int = None
    ccd_label: str = None
    point_index: JsonNumber = None
    frame_index: int = None
    angle_slot: int | None = None
    # Single-turn detection echoes the draft value, even for an invalid angle.
    angle_deg: Any = None


class MethodDetectedLine(MethodStoredLine):
    detectability: LineDetectabilityResponse
    id: str = None
    element: str = None
    line_type: LineType = None
    enabled: bool = None
    critical_band: bool = None
    priority: int = None
    internal_standard_mode: InternalStandardMode = None
    peak_mode: PeakMode = None
    fit_mode: FitMode = None
    coordinate_type: CoordinateType = None
    exposure_start_frame: int | None = None
    exposure_end_frame: int | None = None


class MethodLineCollectionResponse(OpenResponse):
    method_id: int
    version: int
    state: MethodVersionState
    lines: list[MethodDetectedLine]
    exposure_mode: Literal["simple_mean", "line_interval"]
    # frame_count is a raw draft value and can be invalid until publication.
    frame_count: Any
