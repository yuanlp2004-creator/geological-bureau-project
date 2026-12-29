"""Postprocessing models, moved without validation changes."""
from __future__ import annotations
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class FullTimeExportRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    source_id: str = Field(pattern=(
        r'^(?:raw:[0-9a-f]{64}|task:[1-9][0-9]*|session:[0-9a-f]{32}:[1-9][0-9]*:full_interval'
        r'|prepared:[A-Za-z0-9_-]{1,80}:[1-9][0-9]*)$'))
    start_frame: int = Field(ge=1)
    end_frame: int = Field(ge=1)
    method_version_id: int | None = Field(default=None, ge=1)


class PostProcessingIntervalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ccd: int = Field(default=0, ge=0, le=255)
    start_frame: int = Field(default=1, ge=1, le=255)
    end_frame: int | None = Field(default=None, ge=1, le=255)
    phase: Literal["burn", "dark"] = "burn"


class PostProcessingConversionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    record_ids: list[str] = Field(min_length=1, max_length=200)
    storage_mode: Literal['averaged', 'full_interval'] = 'full_interval'
    start_frame: int = Field(default=1, ge=1, le=255)
    end_frame: int | None = Field(default=None, ge=1, le=255)
    target_ccd_layout_id: int = Field(ge=1)
    target_ccd_indices: list[int] | None = Field(default=None, min_length=1, max_length=256)
    method_version_id: int | None = Field(default=None, ge=1)
    name: str | None = Field(default=None, max_length=120)


class PreparedImportRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    request_id: str = Field(min_length=16, max_length=80)
    source_sha256: str | None = Field(default=None, min_length=1, max_length=128)
    source_task_id: int | None = Field(default=None, ge=1, le=2**63-1)
    record_ids: list[str] = Field(min_length=1, max_length=5000)
    target_name: str = Field(min_length=1, max_length=120)
    storage_mode: Literal['averaged', 'full_interval'] = 'averaged'
    start_frame: int = Field(ge=1, le=255)
    end_frame: int = Field(ge=1, le=255)
    use_method_id: bool = True
    same_name_strategy: Literal['error', 'replace', 'append'] = 'error'
    expected_target_revision: int | None = Field(default=None, ge=1)
    expected_method_version_id: int = Field(ge=1)

    @model_validator(mode='after')
    def validate_source(self):
        if (self.source_sha256 is None) == (self.source_task_id is None):
            raise ValueError('请选择一份 EDT 文件或一项系统蒸发任务')
        return self


class PreparedDispersionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    source_sha256: str = Field(min_length=1, max_length=128)
    expected_method_version_id: int = Field(ge=1)


class CurveDraftPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    point_index: int = Field(ge=0)
    active: bool
    adjusted_intensity: float | None = Field(allow_inf_nan=False)


class RecalculationCurveDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fit_mode: Literal["linear", "quadratic", "cubic", "spline"]
    coordinate_type: Literal["normal", "logarithmic"]
    points: list[CurveDraftPoint] = Field(max_length=200)


class PostProcessingRecalculateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_record_ids: list[str] = Field(min_length=1, max_length=200)
    intensity_run_id: int | None = Field(default=None, ge=1)
    allow_older_method: bool = False
    method_version_id: int = Field(ge=1)
    calculation_profile: Literal["legacy_2_0_2", "modern_v1"] = "legacy_2_0_2"
    curve_snapshot_ids: list[int] = Field(default_factory=list, max_length=200)
    curve_drafts: dict[int, RecalculationCurveDraft] = Field(default_factory=dict, max_length=200)
    expected_measure_time: str | None = Field(default=None, max_length=80)


class PostProcessingExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    record_ids: list[str] = Field(min_length=1, max_length=200)
    kind: Literal["raw_intensity", "processed_intensity", "result_matrix"]
    format: Literal["txt", "csv", "excel"]
    output_directory: str = Field(min_length=1, max_length=2048)
    filename: str = Field(default="s18-export", min_length=1, max_length=255)
    same_name_strategy: Literal["suffix", "error", "overwrite"] = "suffix"
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
