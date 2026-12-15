"""Full-time spectra, calculation choices and immutable postprocessing receipts."""

from typing import Any, Literal

from .analysis_responses import AnalysisCurvePoint, AnalysisCurveSnapshot, CalculationProfile, CoordinateType, FitMode
from .responses import JsonNumber, OpenResponse


class FullTimeIgnition(OpenResponse):
    # Early records only have frame counts. Migration adds the source table and timings.
    burn_count: int = None
    dark_count: int = None
    present: bool = None
    source_table: str | None = None
    pre_burn: JsonNumber | None = None
    burn_cyc: JsonNumber | None = None
    dark_cyc: JsonNumber | None = None


class FullTimeRecord(OpenResponse):
    id: str
    source_sha256: str
    format: Literal["edt", "cmt"]
    measure_time: str | None
    frame_count: int
    points_per_ccd: int


class PostProcessingRecord(FullTimeRecord):
    kind: Literal["raw"]
    record_index: int
    sample_no: int | None
    sample_name: str | None
    band_name: str | None
    ccd_count: int
    ccd_indices: list[int]
    ignition: FullTimeIgnition
    layout: dict[str, Any]
    details: dict[str, Any]


class PostProcessingRecords(OpenResponse):
    records: list[PostProcessingRecord]


class IntervalFrame(OpenResponse):
    frame_index: int
    adc: list[int]
    sha256: str


class IntervalMean(OpenResponse):
    values: list[JsonNumber]
    sha256: str


class PostProcessingInterval(FullTimeRecord):
    ccd: int
    phase: str
    start_frame: int
    end_frame: int
    frames: list[IntervalFrame]
    mean: IntervalMean


class LegacyMethodTimestamp(OpenResponse):
    value: str = None


class RecalculationMethod(OpenResponse):
    method_version_id: int
    method_id: int
    version: int
    name: str
    legacy_modified_at: LegacyMethodTimestamp | str | None


class RecalculationSource(OpenResponse):
    id: str
    kind: Literal["result", "sample"]
    label: str
    source_sha256: str | None
    measure_time: str | None
    format: str = None
    method_id: int | None = None
    method_match_status: str | None = None
    task_id: int = None
    repeat_index: int = None
    method_version_id: int | None = None


class RecalculationCurve(OpenResponse):
    line_id: str
    fit_mode: FitMode
    coordinate_type: CoordinateType
    result_sha256: str


class RecalculationCurveOption(RecalculationCurve):
    id: int
    method_version_id: int
    calculation_profile: CalculationProfile
    method_name: str
    method_version: int
    element: str = None
    wavelength_nm: JsonNumber = None


class PostProcessingRecalculationOptions(OpenResponse):
    methods: list[RecalculationMethod]
    sources: list[RecalculationSource]
    curve_snapshots: list[RecalculationCurveOption]


class RecalculationCurveDetail(OpenResponse):
    line_id: str
    element: str
    wavelength_nm: JsonNumber
    unit: str
    decimal_places: int
    snapshot: AnalysisCurveSnapshot


class RecalculationCurveVariant(RecalculationCurve):
    points: list[AnalysisCurvePoint]
    fit: dict[str, Any]


class RecalculatedLine(OpenResponse):
    line_id: str
    sample_name: str
    quantitative_signal: JsonNumber
    calculated_value: JsonNumber
    curve_snapshot_id: int
    curve_variant_sha256: str = None


class RecalculatedSource(OpenResponse):
    id: str
    status: Literal["partial", "recalculated"]
    source_sha256: str | None
    lines: list[RecalculatedLine]
    analysis_run_id: int | None = None


class RecalculationIssue(OpenResponse):
    id: str
    code: str
    message: str = None


class RecalculationResult(OpenResponse):
    # Historical result_json and failed batches may only contain diagnostics.
    sources: list[RecalculatedSource] = None
    blocked: list[RecalculationIssue] = None
    discarded_sources: list[str] = None
    retained_analysis_run_ids: list[int] = None
    method_version_id: int = None
    calculation_profile: CalculationProfile = None
    curve_snapshot_ids: list[int] = None
    curve_variants: dict[str, RecalculationCurveVariant] = None


class PostProcessingReceipt(OpenResponse):
    id: str
    input_sha256: str
    report: dict[str, Any]


class PostProcessingConversion(PostProcessingReceipt):
    status: Literal["converted", "failed"]
    source_record_ids: list[str]
    source_hashes: list[str]
    sample_ids: list[int]
    task_ids: list[int]


class PostProcessingConversions(OpenResponse):
    runs: list[PostProcessingConversion]


class PostProcessingRecalculation(PostProcessingReceipt):
    status: Literal["completed", "blocked", "failed"]
    result: RecalculationResult
    # The initial POST omits the hash. Replays and persisted receipts include it.
    result_sha256: str | None = None


class PostProcessingRecalculations(OpenResponse):
    runs: list[PostProcessingRecalculation]


class PostProcessingExportHistory(PostProcessingReceipt):
    status: Literal["completed", "failed"]
    path: str | None
    content_sha256: str | None
    byte_length: int


class PostProcessingExport(PostProcessingExportHistory):
    status: Literal["completed"]
    path: str
    content_sha256: str


class PostProcessingExports(OpenResponse):
    exports: list[PostProcessingExportHistory]
