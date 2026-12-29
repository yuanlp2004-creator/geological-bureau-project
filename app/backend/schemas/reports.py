"""Requests and frozen report response contracts."""
from __future__ import annotations
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field
from .responses import JsonNumber, OpenResponse


class ReportSourceResponse(OpenResponse):
    id: int
    source_sha256: str
    measure_time: str | None
    sample_names: list[str]


class ReportSampleHistory(OpenResponse):
    id: int
    sample_name_original: str | None
    capture_name: str | None = None


class ReportValue(OpenResponse):
    report_number: str
    sample_name: str
    sample_display_name: str = None
    element: str
    calculated_value: JsonNumber
    display_value: str = None
    unit: str
    calculation_profile: str
    qc_status: str


class LegacyDatReportRow(ReportValue):
    legacy_result_id: int
    sample_index: int
    source_sha256: str
    wavelength_nm: None
    curve_snapshot_id: None


class AnalysisReportRow(ReportValue):
    analysis_run_id: int
    line_id: str
    merge_snapshot_id: int
    qc_snapshot_id: int = None
    wavelength_nm: JsonNumber
    curve_snapshot_id: int
    sample_number_history: list[ReportSampleHistory] = None


class FrozenDatSource(OpenResponse):
    id: int
    source_sha256: str
    matrix_sha256: str


class ReportModelResponse(OpenResponse):
    columns: list[str]
    rows: list[LegacyDatReportRow | AnalysisReportRow]
    runs: list[dict[str, Any]]
    arrangement: Literal["standard", "exchange"]
    filters: dict[str, Any]
    source_kind: Literal["legacy_dat"] = None
    provenance_note: str = None
    legacy_sources: list[FrozenDatSource] = None
    table_layout: Literal["legacy_matrix", "detail"] = None


class ReportSummaryResponse(OpenResponse):
    id: int
    report_number: str
    version: int
    template_id: int
    source_run_ids: list[int]
    first_legacy_result_id: int | None = None
    filter: dict[str, Any]
    arrangement: Literal["standard", "exchange"]
    model_sha256: str
    status: str
    created_at: str
    updated_at: str


class ReportResponse(ReportSummaryResponse):
    template_key: str
    template_name: str
    template_version: int
    model: ReportModelResponse


class ReportExportResponse(OpenResponse):
    id: str
    report_id: int
    format: str
    status: Literal["completed", "prepared"]
    dispatch_status: Literal["queued"] = None
    path: str | None
    content_sha256: str
    byte_length: int
    page_count: int
    media_type: str
    filename: str = None
    content_base64: str = None


class ReportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    analysis_run_ids: list[int] = Field(default_factory=list, max_length=200)
    legacy_result_ids: list[int] = Field(default_factory=list, max_length=200)
    legacy_unit: str | None = Field(default=None, max_length=32)
    template_key: str = Field(default="analysis-standard", min_length=1, max_length=100)
    report_number: str | None = Field(default=None, max_length=100)
    arrangement: Literal["standard", "exchange"] = "standard"
    table_layout: Literal['legacy_matrix','detail'] = 'legacy_matrix'
    filters: dict[str, Any] = Field(default_factory=dict)


class ReportExport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["txt", "csv", "excel", "pdf", "print"] = "pdf"
    download: bool = False
    output_directory: str | None = None
    filename: str | None = None
    printer_name: str | None = Field(default=None, max_length=255)
    same_name_strategy: Literal["suffix", "error", "overwrite"] = "suffix"
