"""Spectrum Viewer models, moved without validation changes."""
from __future__ import annotations
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field


class SpectrumCalibrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal['reference', 'all']
    method_version_id: int | None = Field(default=None, ge=1, strict=True)
    ccd: int = Field(default=0, ge=0, le=255)
    exposure_start: int | None = Field(default=None, ge=1, le=255)
    exposure_end: int | None = Field(default=None, ge=1, le=255)
    prior_positions: dict[Annotated[str, Field(min_length=1, max_length=64)],
                          Annotated[int, Field(strict=True, ge=0, le=100000)]] = Field(default_factory=dict, max_length=300)


class SpectrumSampleNumber(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=20)
    repeats: int = Field(strict=True, ge=0, le=10)


class SpectrumSampleNumbersRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern=r'^[0-9a-f]{64}$')
    preserve_remaining: bool = False
    entries: list[SpectrumSampleNumber] = Field(max_length=1000)


class SpectrumPrintOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    print_scope: Literal['visible', 'ccd'] = 'visible'
    print_layers: list[Literal['curve', 'grayscale']] = Field(default_factory=lambda: ['curve'], min_length=1, max_length=2)
    print_scale: Literal['fit_long', 'fit_short', 'ccd_10x'] = 'fit_long'
    paper: Literal['A4', 'A3', 'Letter'] = 'A4'
    printer_name: str | None = Field(default=None, min_length=1, max_length=255)


class SpectrumPrintRequest(SpectrumPrintOptions):
    capture_turn_index: int | None = Field(default=None, ge=0, le=255)
    visible_x_axis: Literal['native', 'point_index'] = 'native'

    visible_x_min: float
    visible_x_max: float
    visible_y_min: float
    visible_y_max: float
    ccd: int = Field(default=0, ge=0, le=255)
    line: int = Field(default=0, ge=0, le=4095)
    mode: Literal["mean", "peak", "back", "value", "frame"] = "mean"
    reference_shift: float = 0.0
    reference_offset_points: int = Field(default=0, ge=-100000, le=100000)
    intensity_mode: Literal["stored", "legacy_2_0_2"] = "stored"
    selected_record_ids: list[str] = Field(default_factory=list, max_length=8)
    priority_record_id: str | None = Field(default=None, min_length=1, max_length=64)
    frame_phase: Literal["burn", "dark"] = "burn"
    frame_index: int = Field(default=0, ge=0)
    exposure_start: int | None = Field(default=None, ge=1)
    exposure_end: int | None = Field(default=None, ge=1)
