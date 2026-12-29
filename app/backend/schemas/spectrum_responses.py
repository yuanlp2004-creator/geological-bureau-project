"""Spectrum catalog, full-resolution records, and shared point inspection responses."""

from typing import Any, Literal

from .analysis_responses import AnalysisCurveRange
from .responses import JsonNumber, OpenResponse

SpectrumKind = Literal["raw", "result", "sample"]
TaskKind = Literal["sample", "evaporation"]


class SpectrumDisplayProfile(OpenResponse):
    id: int
    name: str
    screen_width_mm: JsonNumber
    screen_resolution_px: int


class SpectrumFileSummary(OpenResponse):
    key: str
    id: str
    kind: SpectrumKind
    format: str
    source_sha256: str
    source_filename: str | None
    task_id: int | None
    task_name: str | None
    task_kind: TaskKind | None
    record_count: int


class SpectrumSampleNumberResponse(OpenResponse):
    number_group: str | None = None
    record_id: str
    sample_name: str | None
    sample_no: int


class SpectrumSampleNumbersResponse(OpenResponse):
    revision: str
    records: list[SpectrumSampleNumberResponse]


class SpectrumTurnBand(OpenResponse):
    angle_deg: JsonNumber
    turn_index: int
    ccd_index: int
    storage_mode: str


class SpectrumRecordIdentity(OpenResponse):
    sample_name_original: str | None = None
    id: str
    kind: SpectrumKind
    format: str
    source_sha256: str
    record_index: int
    measure_time: str | None
    band_id: int | None = None
    coordinate_system: str = None
    sample_names: list[str] = None
    sample_no: int | None = None
    angle_deg: JsonNumber | None = None
    turn_index: int | None = None
    line_count: int = None
    band_count: int = None
    matrix_kind: str | None = None
    task_id: int = None
    task_name: str = None
    task_kind: TaskKind = None
    repeat_index: int = None
    storage_mode: str = None
    method_id: int | None = None
    method_version: int | None = None


class SpectrumRecordSummary(SpectrumRecordIdentity):
    compensation_notice: str = None
    sample_name: str | None
    band_name: str | None
    turn_bands: list[SpectrumTurnBand] = None
    file_group_key: str = None
    file_group_name: str = None
    frame_count: int | None = None
    burn_count: int | None = None
    ccd_count: int = None
    points_per_ccd: int = None
    sample_count: int = None
    available: dict[str, bool] = None


class SpectrumPoint(OpenResponse):
    point_index: int
    step: JsonNumber = None
    wavelength_nm: JsonNumber | None = None
    x: JsonNumber = None
    value: JsonNumber = None
    adc: int = None
    peak: JsonNumber = None
    back: JsonNumber = None
    sample_index: int | None = None
    repeat_index: int | None = None
    sample_name: str | None = None


class SpectrumCcd(OpenResponse):
    position: int
    index: int
    points: list[SpectrumPoint]


class SpectrumFrameDetail(OpenResponse):
    phase: str
    index: int
    frame_count: int
    ccd: SpectrumCcd


class SpectrumObservationLine(OpenResponse):
    id: str
    element: str
    line_type: str | None = None
    wavelength_nm: JsonNumber
    theoretical_wavelength_nm: JsonNumber = None
    ccd_index: int | None
    point_index: JsonNumber | None
    exposure_start_frame: int | None = None
    exposure_end_frame: int | None = None


class SpectrumExposure(OpenResponse):
    start: int
    end: int
    count: int


class SpectrumResultLine(OpenResponse):
    index: int
    points: list[SpectrumPoint]


class SpectrumCcdColumns(OpenResponse):
    position: int
    index: int
    steps: list[JsonNumber]
    wavelengths_nm: list[JsonNumber | None]
    values: list[JsonNumber]


class SpectrumRecordResponse(SpectrumRecordIdentity):
    ccd_columns: SpectrumCcdColumns = None
    intensity_mode: Literal["stored", "legacy_2_0_2"] = None
    observation_lines: list[SpectrumObservationLine] = None
    sample_name: str | None = None
    sample_reps: list[int] = None
    band_name: str | None = None
    reference_offset_points: JsonNumber = None
    method_compatible: bool = None
    method_notice: str = None
    compensation_notice: str = None
    reference_step: JsonNumber | None = None
    exposure_segment: SpectrumExposure | None = None
    layout: dict[str, Any] = None
    ignition: dict[str, Any] = None
    bad_frame_indices: list[dict[str, Any]] = None
    ccd: SpectrumCcd = None
    frame_detail: SpectrumFrameDetail | None = None
    matrix_order: str | None = None
    exposure_segments: list[dict[str, JsonNumber]] = None
    sample_rows: list[dict[str, Any]] = None
    line: SpectrumResultLine = None


class SpectrumIntegration(OpenResponse):
    phase: Literal["burn", "dark"]
    integration: int
    value: JsonNumber


class SpectrumPointSource(OpenResponse):
    record_id: str
    sample_name: str
    ccd_index: int
    pre_excitation_seconds: JsonNumber | None
    burn_cycle_seconds: JsonNumber | None
    dark_cycle_seconds: JsonNumber | None
    burn_count: int
    dark_count: int
    source_sha256: str


class SpectrumPointDetails(SpectrumPointSource):
    point_index: int
    wavelength_nm: JsonNumber | None
    sha256: str
    rows: list[SpectrumIntegration]


class SpectrumPointFrames(SpectrumPointSource):
    point_count: int
    frames_base64: str
    wavelengths_nm: list[JsonNumber | None] = None


SpectrumPointResponse = SpectrumPointDetails | SpectrumPointFrames


class SpectrumPointCopy(OpenResponse):
    text: str
    sha256: str


class SpectrumCalibrationPosition(OpenResponse):
    id: str
    element: str
    reference: bool
    ccd: int | None
    point: JsonNumber | None
    wavelength_nm: JsonNumber | None
    offset_points: JsonNumber | None
    reference_shift: JsonNumber | None


class SpectrumWorkbenchPosition(SpectrumCalibrationPosition):
    found: bool | None
    expected_point: JsonNumber | None


class SpectrumCalibrationResponse(OpenResponse):
    positions: list[SpectrumCalibrationPosition]


class SpectrumWorkbenchCalibrationResponse(OpenResponse):
    positions: list[SpectrumWorkbenchPosition]


class SpectrumConcentrationRow(AnalysisCurveRange):
    line_id: str
    element: str
    wavelength_nm: JsonNumber
    concentration: JsonNumber | None
    unit: str
    decimal_places: int
    ccd_index: int | None
    point_index: JsonNumber | None
    expected_point_index: JsonNumber | None
    raw_intensity: JsonNumber | None
    quantitative_signal: JsonNumber | None = None
    peak_found: bool | None
    peak_fallback: str = None
    code: str | None
    curve_source: Literal["published", "method_standards"] | None
    message: str | None


class SpectrumConcentrationPreview(OpenResponse):
    method_name: str
    method_version: int
    method_notice: str = None
    rows: list[SpectrumConcentrationRow]


class CompletedSampleConcentrations(SpectrumConcentrationPreview):
    record_id: str
    sample_id: int
    task_id: int
    repeat_index: int
    sample_name: str
    method_version_id: int
    calculation_profile: Literal["legacy_2_0_2", "modern_v1"]
    status: Literal["available", "partial", "unavailable"]


class SpectrumVisibleRange(OpenResponse):
    x_min: JsonNumber
    x_max: JsonNumber
    y_min: JsonNumber
    y_max: JsonNumber


class SpectrumPrintResponse(OpenResponse):
    status: Literal["ready"]
    visible_range: SpectrumVisibleRange
