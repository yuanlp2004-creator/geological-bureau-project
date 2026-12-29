"""Public sample admission, analysis progress, and result snapshots."""

from typing import Any, Literal
from pydantic import ConfigDict, Field

from .acquisition_responses import AcquisitionBandSummary, SampleKind
from .analysis import AnalysisMeasurementCalibration, AnalysisSampleNumber
from .methods import MethodResponse, MethodVersion
from .responses import JsonNumber, OpenResponse
from .system import SettingsAnalysis, SettingsIntensityOutput

CalculationProfile = Literal["legacy_2_0_2", "modern_v1"]
AnalysisStatus = Literal["draft", "running", "paused", "completed", "cancelled", "failed"]
FitMode = Literal["linear", "quadratic", "cubic", "spline"]
CoordinateType = Literal["normal", "logarithmic"]


class AnalysisFileEntry(AnalysisSampleNumber, OpenResponse):
    model_config = ConfigDict(extra="allow", strict=True)


class AnalysisNumberFileResponse(OpenResponse):
    entries: list[AnalysisFileEntry]


# Daily calibration returns the service snapshot with original timestamp strings.
# Repeating the same save can omit changed_line_id entirely.
class AnalysisCalibrationVersion(MethodVersion):
    model_config = ConfigDict(extra="allow", strict=True, json_schema_serialization_defaults_required=False)
    created_at: str


class AnalysisSavedCalibration(MethodResponse):
    model_config = ConfigDict(extra="allow", strict=True, json_schema_serialization_defaults_required=False)
    latest_version: int
    version: AnalysisCalibrationVersion
    published_version: AnalysisCalibrationVersion | None
    created_at: str
    updated_at: str


class AnalysisCalibrationPosition(OpenResponse):
    line_id: str
    source_line_id: str = None
    line_type: str
    element: str
    theoretical_wavelength_nm: JsonNumber
    stored_wavelength_nm: JsonNumber
    measured_wavelength_nm: JsonNumber
    theoretical_point: JsonNumber
    stored_point: JsonNumber
    measured_point: JsonNumber
    ccd_index: int
    found: bool
    offset_points: JsonNumber = None
    saved_capture_point: int = None
    issue: str = None
    confirmation_required: bool = None
    turn_index: int = None
    angle_deg: JsonNumber = None


class AnalysisCalibrationPreview(OpenResponse):
    run_id: int
    sample_position: int
    method_version_id: int
    source_key: str
    positions: list[AnalysisCalibrationPosition]
    save_allowed: bool
    measurement_ready: bool
    spectral_notices: list[str] = None


class AnalysisLegacyReference(OpenResponse):
    line_id: str
    theoretical_point: JsonNumber
    offset_points: JsonNumber
    coefficients: tuple[JsonNumber, JsonNumber, JsonNumber] = Field(strict=False)
    gap_points: list[JsonNumber]
    points_per_ccd: int


class AnalysisSpectrumBand(OpenResponse):
    ccd_index: int
    turn_index: int = None
    angle_deg: JsonNumber = None
    mean_sha256: str
    source_mean_sha256: str = None
    mean_points: list[JsonNumber]
    observation_frame_count: int
    wavelengths_nm: list[JsonNumber | None] = None


class AnalysisSpectrumLine(OpenResponse):
    id: str
    source_line_id: str | None = None
    element: str
    line_type: str | None = None
    wavelength_nm: JsonNumber
    ccd_index: int
    turn_index: int = None
    angle_deg: JsonNumber = None
    point: JsonNumber
    exposure_interval: tuple[int, int] | None = Field(strict=False)


class AnalysisSpectrumResponse(OpenResponse):
    compensation_notice: str = None
    run_id: int
    sample_position: int
    sample_name: str
    acquisition_sample_id: int
    selected_line_id: str | None
    exposure_interval: tuple[int, int] | None = Field(strict=False)
    legacy_reference: AnalysisLegacyReference = None
    bands: list[AnalysisSpectrumBand]
    lines: list[AnalysisSpectrumLine]


class AnalysisSampleOption(OpenResponse):
    sample_session_id: str | None = None
    sample_order: int | None = None
    completed_at: str | None = None
    sample_hidden: bool = False
    sample_name_original: str | None = None
    number_group: str | None = None
    number_position: int | None = None
    compensation_notice: str = None
    id: int
    sample_name: str
    sample_kind: SampleKind
    repeat_index: int
    input_sha256: str | None
    acquisition_task_id: int
    acquisition_task_name: str
    method_version_id: int
    method_id: int | None
    method_version: int | None


class AnalysisRepeatDefaults(OpenResponse):
    sample_repeats: int
    standard_repeats: int
    control_repeats: int


class AnalysisMethodOption(OpenResponse):
    method_version_id: int
    method_id: int
    version: int
    name: str
    calculation_profile: CalculationProfile
    repeat_defaults: AnalysisRepeatDefaults


class AnalysisLegacySource(OpenResponse):
    id: int
    format: Literal["cdt", "cmt"]
    sample_name: str
    band_name: str
    band_id: int | None
    source_sha256: str
    record_index: int
    sample_no: int | None
    measure_time: str | None
    source_filename: str | None


class AnalysisPreferencesResponse(SettingsAnalysis, OpenResponse):
    model_config = ConfigDict(extra="allow", json_schema_serialization_defaults_required=True)


class AnalysisIntensityDefaultsResponse(SettingsIntensityOutput, OpenResponse):
    model_config = ConfigDict(extra="allow", json_schema_serialization_defaults_required=True)


class AnalysisOptionsResponse(OpenResponse):
    samples: list[AnalysisSampleOption]
    profiles: list[CalculationProfile]
    method_versions: list[AnalysisMethodOption]
    legacy_sources: list[AnalysisLegacySource]
    preferences: AnalysisPreferencesResponse
    intensity_output_defaults: AnalysisIntensityDefaultsResponse


class AnalysisLegacyImportResponse(OpenResponse):
    sample_ids: list[int]


class AnalysisMatrixResult(OpenResponse):
    line_id: str
    element: str
    wavelength_nm: float
    quantitative_signal: float
    calculation_profile: CalculationProfile


class AnalysisLineMeasurement(AnalysisMatrixResult):
    sample_position: int
    line_position: int
    line_type: str
    ccd_index: int
    expected_position: float
    peak_position: int
    peak_height: float
    background: float
    net_signal: float
    gaussian_center: float | None
    gaussian_peak_height: float | None
    gaussian_sigma: float | None
    gaussian_area: float | None
    intermediates: dict[str, Any]


class AnalysisLineResult(AnalysisLineMeasurement):
    id: int
    run_id: int
    intervention_id: int | None
    result_sha256: str
    created_at: str


class AnalysisWindowPoint(OpenResponse):
    point_index: int
    value: float


class AnalysisCandidate(AnalysisLineMeasurement):
    corrected_expected_position: int
    spectrum_window: list[AnalysisWindowPoint]
    window_start: int
    window_end: int


class AnalysisCheckpoint(OpenResponse):
    id: int
    run_id: int
    sequence: int
    sample_position: int
    line_position: int
    line_id: str
    status: Literal["pending", "accepted", "discarded", "cancelled"]
    automatic_position: int
    accepted_position: int | None
    window_start: int
    window_end: int
    spectrum_window: list[AnalysisWindowPoint]
    candidate: AnalysisCandidate
    deadline_at: str
    resolved_at: str | None


class AnalysisInterventionResult(OpenResponse):
    id: int
    run_id: int
    checkpoint_id: int
    action: Literal["accept", "discard"]
    before_position: int
    after_position: int
    reason: str
    actor_user_id: int | None
    created_at: str


class AnalysisMessage(OpenResponse):
    id: int
    run_id: int
    level: Literal["info", "warning", "error", "success"]
    code: str
    message: str
    details: dict[str, Any]
    created_at: str


class AnalysisQcMember(OpenResponse):
    peak_fallback: str = None
    peak_confirmed: bool = None
    invalid_internal_standard: bool = None
    invalid_peak: bool = None
    saturated: bool = None
    line_result_id: int
    sample_position: int
    repeat_index: int
    value: float
    included: bool
    source_sha256: str
    last_decision_id: int | None


class AnalysisQcStatistics(OpenResponse):
    effective_count: int
    mean: float | None
    minimum: float | None
    maximum: float | None
    range: float | None
    stddev: float | None
    rsd: float | None
    id: float | None


class AnalysisQcWarning(OpenResponse):
    code: str
    message: str
    actual: float = None
    threshold: float = None


class AnalysisQcGroup(OpenResponse):
    acquisition_task_id: int
    sample_name: str
    sample_kind: SampleKind
    sample_group_position: int = None
    management_sample: bool = None
    standard_index: int | None
    line_id: str
    element: str
    wavelength_nm: float
    repeat_count: int
    members: list[AnalysisQcMember]
    statistics: AnalysisQcStatistics
    warnings: list[AnalysisQcWarning]
    warning_accepted: bool


class AnalysisQcHistory(OpenResponse):
    id: int
    sequence: int
    publishable: bool
    result_sha256: str
    created_at: str


class AnalysisQcSnapshot(AnalysisQcHistory):
    run_id: int
    groups: list[AnalysisQcGroup]
    created_by: int | None


class AnalysisQcDecisionResult(OpenResponse):
    id: int
    run_id: int
    acquisition_task_id: int
    sample_group_position: int | None
    line_id: str
    line_result_id: int | None
    action: Literal["accept", "exclude", "restore"]
    before_included: Literal[0, 1] | None
    after_included: Literal[0, 1] | None
    reason: str
    actor_user_id: int | None
    created_at: str


class AnalysisQuality(OpenResponse):
    latest_snapshot: AnalysisQcSnapshot | None
    snapshot_history: list[AnalysisQcHistory]
    decisions: list[AnalysisQcDecisionResult]


class AnalysisCurveQcGroup(OpenResponse):
    acquisition_task_id: int
    effective_count: int


class AnalysisCurvePoint(OpenResponse):
    point_index: int
    name: str
    standard_value: float
    original_intensity: float | None
    adjusted_intensity: float | None
    original_active: bool
    active: bool
    qc_group: AnalysisCurveQcGroup | None


class AnalysisCurveDiagnosticPoint(AnalysisCurvePoint):
    calculated_value: float
    residual: float
    relative_error_percent: float | None


class AnalysisCurveRange(OpenResponse):
    range_status: Literal["below", "within", "above"] = None
    range_min: float = None
    range_max: float = None
    range_limited: bool = None
    content_status: Literal["below", "within", "above"] | None = None
    range_label: str = None


class AnalysisCurveSamplePreview(AnalysisCurveRange):
    peak_fallback: str = None
    sample_name: str
    intensity: float | None
    calculated_value: float | None
    management_sample: bool


class AnalysisCurveDiagnostics(OpenResponse):
    # Saved curves can have an empty or partial diagnostics object.
    points: list[AnalysisCurveDiagnosticPoint] = None
    correlation: float | None = None
    rmse: float = None
    maximum_absolute_error: float = None
    sample_preview: list[AnalysisCurveSamplePreview] = None


class AnalysisCurveChartPoint(OpenResponse):
    intensity: float
    value: float


class AnalysisCurveWorkspace(OpenResponse):
    fit_mode: FitMode
    coordinate_type: CoordinateType
    points: list[AnalysisCurvePoint]
    adjustment_set_id: int | None
    sequence: int


class AnalysisCurveSnapshot(AnalysisCurveWorkspace):
    id: int
    run_id: int
    line_id: str
    qc_snapshot_id: int
    qc_current: bool | None = None
    adjustment_set_id: int
    publishable: bool
    result_sha256: str
    created_by: int | None
    created_at: str
    fit: dict[str, Any]
    chart: list[AnalysisCurveChartPoint]
    diagnostics: AnalysisCurveDiagnostics


class AnalysisControlValues(OpenResponse):
    verified_value: float = None
    factor: float
    sample_name: str
    target_value: float


class AnalysisControlAdaptation(OpenResponse):
    id: int
    run_id: int
    line_id: str
    qc_snapshot_id: int
    adjustment_set_id: int
    snapshot_json: str
    snapshot_sha256: str
    created_at: str
    snapshot: AnalysisControlValues


class AnalysisReferenceSample(AnalysisCurveSamplePreview):
    acquisition_task_id: int
    sample_group_position: int | None
    sample_kind: SampleKind
    reference_value: float | None
    eligible: bool


class AnalysisCurveLine(OpenResponse):
    reference_samples: list[AnalysisReferenceSample] = None
    can_restore_method: bool = None
    control_adaptations: list[AnalysisControlAdaptation]
    line_id: str
    element: str
    wavelength_nm: float
    unit: str
    decimal_places: int
    active_curve_snapshot_id: int | None
    workspace: AnalysisCurveWorkspace
    snapshots: list[AnalysisCurveSnapshot]


class AnalysisCurveActionResult(OpenResponse):
    id: int
    run_id: int
    line_id: str
    qc_snapshot_id: int
    action: Literal["set_fit", "set_coordinate", "set_active", "adjust", "restore", "restore_all"]
    point_index: int | None
    before: dict[str, Any]
    after: dict[str, Any]
    reason: str
    actor_user_id: int | None
    created_at: str


class AnalysisCurveResult(AnalysisCurveRange):
    id: int
    run_id: int
    curve_snapshot_id: int
    acquisition_task_id: int
    sample_group_position: int | None
    sample_name: str
    sample_kind: SampleKind
    is_standard: bool
    standard_value: float | None
    effective_count: int
    intensity: float
    calculated_value: float
    result_sha256: str
    created_at: str


class AnalysisMergedValue(AnalysisCurveRange):
    peak_fallback: str = None
    element: str
    line_id: str
    curve_snapshot_id: int
    value: float
    intensity: float
    candidate_count: int


class AnalysisMergedSample(OpenResponse):
    acquisition_task_id: int
    sample_group_position: int = None
    sample_name: str
    sample_kind: SampleKind
    values: list[AnalysisMergedValue]


class AnalysisResultMerge(OpenResponse):
    id: int
    run_id: int
    sequence: int
    curve_snapshot_ids: list[int]
    results: list[AnalysisMergedSample]
    result_sha256: str
    created_by: int | None
    created_at: str


class AnalysisCurvePrintJob(OpenResponse):
    id: int
    run_id: int
    curve_snapshot_id: int
    mode: Literal["image", "text"]
    content_sha256: str
    byte_length: int
    actor_user_id: int | None
    created_at: str
    request: dict[str, Any]


class AnalysisCurves(OpenResponse):
    lines: list[AnalysisCurveLine]
    actions: list[AnalysisCurveActionResult]
    results: list[AnalysisCurveResult]
    merges: list[AnalysisResultMerge]
    print_jobs: list[AnalysisCurvePrintJob]


class AnalysisCapturePosition(OpenResponse):
    turn_index: int
    ccd_index: int
    point_index: int


class AnalysisSnapshotSample(OpenResponse):
    acquisition_task_id: int = None
    sample_name_original: str | None = None
    capture_name: str = None
    number_group: str = None
    number_position: int = None
    # Numbered snapshots can contain identity and numbering without frozen band details.
    id: int
    name: str = None
    result_sha256: str | None = None
    bands: list[AcquisitionBandSummary] = None
    sample_group_position: int = None
    numbered_repeat_index: int = None
    numbered_kind: SampleKind = None
    saved_line_positions: dict[str, AnalysisCapturePosition] = None


class AnalysisNumbering(OpenResponse):
    source_sample_ids: list[int]
    entries: list[AnalysisSampleNumber]


class AnalysisInputSnapshot(OpenResponse):
    method_version_id: int = None
    method_content_sha256: str = None
    profile: CalculationProfile = None
    samples: list[AnalysisSnapshotSample | int] = None
    sample_numbering: AnalysisNumbering = None


class AnalysisSampleSource(OpenResponse):
    id: int
    task_id: int
    sample_name: str
    sample_kind: SampleKind
    management_sample: bool


class AnalysisRunSample(OpenResponse):
    compensation_notice: str = None
    id: int
    run_id: int
    position: int
    acquisition_sample_id: int
    sample_name: str
    input_sha256: str
    result_matrix: list[AnalysisMatrixResult]
    result_sha256: str | None
    completed_at: str | None


class MeasurementAnchor(OpenResponse):
    ccd_index: int
    measured_point: int
    saved_capture_points: dict[str, int] = None
    turn_index: int = None


class MeasurementCalibrationResponse(AnalysisMeasurementCalibration):
    passes: int = 1
    allow_ccd_drift_um: int
    positions: dict[str, MeasurementAnchor]


class AnalysisRunSummary(OpenResponse):
    id: int
    name: str
    status: AnalysisStatus


class AnalysisRunResponse(OpenResponse):
    id: int
    name: str
    status: AnalysisStatus
    method_id: int
    method_name: str
    method_version_id: int
    method_version: int
    calculation_profile: CalculationProfile
    slow_mode: bool
    intervention_timeout_seconds: float
    current_sample_position: int
    current_line_position: int
    input_sha256: str
    input_snapshot: AnalysisInputSnapshot
    measurement_calibration: MeasurementCalibrationResponse = None
    sample_sources: list[AnalysisSampleSource] = None
    result_sha256: str | None
    failure_code: str | None
    failure_message: str | None
    failure_details: dict[str, Any]
    samples: list[AnalysisRunSample]
    line_results: list[AnalysisLineResult]
    checkpoint: AnalysisCheckpoint | None
    interventions: list[AnalysisInterventionResult]
    messages: list[AnalysisMessage]
    quality: AnalysisQuality
    curves: AnalysisCurves
    created_by: int | None
    created_at: str
    updated_at: str
    started_at: str | None
    completed_at: str | None
