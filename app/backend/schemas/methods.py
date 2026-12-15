"""Methods request and response models, moved without rule changes."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .responses import ContractResponse, OpenResponse

MethodStatus = Literal["active", "paused", "deleted"]
MethodVersionState = Literal["draft", "published"]
LineType = Literal["baseline", "analysis", "internal_standard", "positioning"]
InternalStandardMode = Literal["none", "background", "line"]
PeakMode = Literal["max_single_point", "gaussian"]
FitMode = Literal["linear", "quadratic", "cubic", "spline"]
CoordinateType = Literal["normal", "logarithmic"]


class MethodCondition(BaseModel):
    """Editable method conditions.

    Numeric bounds are deliberately checked by the method domain service rather
    than Pydantic.  A draft must be able to retain invalid values and return
    field-level errors until the operator fixes it before publishing.
    """

    model_config = ConfigDict(extra="allow")

    ccd_layout_id: str | int = "default"
    selected_ccds: list[int] = Field(default_factory=lambda: [0, 1, 2, 4, 5])
    dispersion_calibration_id: str | int = "default"
    reference_wavelength_nm: float = 253.65
    actual_reference_wavelength_nm: float = 253.65
    reference_width_points: int = 21
    analysis_unit: str = "ug/g"
    calculation_profile: Literal["legacy_2_0_2", "modern_v1"] = "modern_v1"
    exposure_mode: Literal["simple_mean", "line_interval"] | None = None
    pre_excitation_seconds: float = 3.0
    sampling_period_seconds: float = 1.0
    frame_count: int = 20
    dark_frame_count: int = 8
    sample_repeats: int = 1
    standard_repeats: int = 3
    control_repeats: int = 1
    standard_sample_name: str = Field(default="", max_length=100)
    maximum_id_deviation: float = 5.0
    rsd_enabled: bool = True
    rsd_threshold: float = 5.0
    calibration_threshold: float = 5.0
    qc_threshold: float = 0.0
    abnormal_threshold: float = 0.0
    angle_exposures: list[dict[str, Any]] = Field(
        default_factory=lambda: [
            {
                "angle_deg": 0.0,
                "storage_mode": "averaged",
                "start_frame": 1,
                "end_frame": 20,
            }
        ]
    )


class MethodCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    work_type: str = Field(default="spectral", min_length=1, max_length=50)
    conditions: MethodCondition | dict[str, Any] = Field(default_factory=MethodCondition)


class MethodUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    work_type: str | None = Field(default=None, min_length=1, max_length=50)
    conditions: MethodCondition | dict[str, Any] | None = None


class MethodActionRequest(BaseModel):
    method_id: int | None = None


class MethodOutput(ContractResponse):
    # These existing endpoints serialize defaults, including null and empty arrays.
    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


class MethodValidationIssue(OpenResponse):
    field: str
    code: str
    message: str


class MethodStoredLine(OpenResponse):
    # canonical_lines always provides these, even for old and invalid drafts.
    # Editable baseline values mirror the original conditions, including errors.
    order: int
    reference_baseline: bool


class MethodVersion(MethodOutput):
    legacy_imported: bool = False
    id: int
    version: int
    state: MethodVersionState
    conditions: dict[str, Any]
    lines: list[MethodStoredLine] = Field(default_factory=list)
    validation_errors: list[MethodValidationIssue]
    content_sha256: str
    created_at: datetime


class StandardPointInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="", max_length=50)
    value: float
    active: bool = True
    original_intensity: float | None = None
    adjusted_intensity: float | None = None
    intensity_valid: bool = False


class SpectralLineInput(BaseModel):
    """Complete editable spectral-line payload.

    Domain bounds stay in the service so invalid references and numeric rules
    return stable S04 error codes instead of generic request parsing errors.
    """

    new_line_angle_deg: float | None = Field(default=None, ge=0, le=360, exclude=True)
    model_config = ConfigDict(extra="forbid")

    line_type: LineType = "analysis"
    element: str = Field(min_length=1, max_length=20)
    wavelength_nm: float
    actual_wavelength_nm: float | None = None
    enabled: bool = True
    critical_band: bool = False
    priority: int = 0
    background_line_id: str | None = None
    alignment_line_id: str | None = None
    internal_standard_mode: InternalStandardMode = "none"
    internal_standard_line_id: str | None = None
    scan_width_points: int = 9
    background_offset_points: int = 0
    peak_mode: PeakMode = "max_single_point"
    peak_width_points: int = 1
    fit_mode: FitMode = "linear"
    coordinate_type: CoordinateType = "normal"
    unit: str = Field(default="ug/g", min_length=1, max_length=32)
    value_kind: Literal["content", "concentration"] = "content"
    decimal_places: int = 2
    lower_peak: int = 300
    minimum_peak_ratio: float = 1.5
    valid_range_min: float = 0.0
    valid_range_max: float = 9_999_999.0
    over_limit_tolerance_percent: float = 0.0
    standard_points: list[StandardPointInput] = Field(default_factory=list)
    exposure_start_frame: int | None = None
    exposure_end_frame: int | None = None


class MethodLineEdit(BaseModel):
    """The active editor supplies either a new line or a replacement by stable ID."""

    model_config = ConfigDict(extra="forbid")
    line_id: str | None = Field(default=None, min_length=1)
    input: SpectralLineInput


class MethodSave(MethodUpdate):
    expected_latest_version: int | None = Field(default=None, ge=1)
    line_edit: MethodLineEdit | None = None


class MethodCopy(MethodCreate):
    expected_latest_version: int | None = Field(default=None, ge=1)
    line_edit: MethodLineEdit | None = None


class SpectralLineReorder(BaseModel):
    line_ids: list[str]


class SpectralLineDetectRequest(BaseModel):
    new_line_angle_deg: float | None = Field(default=None, ge=0, le=360)
    line_id: str | None = Field(default=None, min_length=1, max_length=100)
    wavelength_nm: float
    actual_wavelength_nm: float | None = None
    scan_width_points: int = 9


class MethodPrintSettings(BaseModel):
    elements_per_line: int = Field(default=15,ge=1,le=50)
    samples_per_page: int = Field(default=50,ge=1,le=1000)
    time_mode: Literal['analysis','system'] = 'analysis'
    model_config = ConfigDict(extra="forbid")

    default_printer: str = Field(default="system", min_length=1, max_length=255)
    paper: str = Field(default="A4", pattern=r"^(?:A4|A3|Letter|win:[1-9][0-9]{0,4}:[1-9][0-9]{1,4}:[1-9][0-9]{1,4})$")
    orientation: Literal["portrait", "landscape"] = "portrait"
    margin_top_mm: float = Field(default=12, ge=5, le=40)
    margin_right_mm: float = Field(default=12, ge=5, le=40)
    margin_bottom_mm: float = Field(default=12, ge=5, le=40)
    margin_left_mm: float = Field(default=12, ge=5, le=40)
    layout: Literal["standard", "compact"] = "standard"
    font_size_pt: int = Field(default=9, ge=8, le=13)
    copies: int = Field(default=1, ge=1, le=99)
    duplex: Literal["none", "long_edge", "short_edge"] = "none"
    color: bool = False
    preview_before_print: bool = True


class MethodRenderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int | None = Field(default=None, ge=1)
    settings: MethodPrintSettings | None = None


class MethodPrintRequest(MethodRenderRequest):
    printer_name: str | None = Field(default=None, min_length=1, max_length=255)


class MethodResponse(MethodOutput):
    changed_line_id: str | None = None
    id: int
    name: str
    description: str
    work_type: str
    status: MethodStatus
    current_version: int | None
    latest_version: int | None
    version: MethodVersion | None = None
    published_version: MethodVersion | None = None
    is_current: bool = False
    created_at: datetime
    updated_at: datetime


class MethodCurrentResponse(MethodOutput):
    method_id: int | None
    version: int | None
    work_type: str | None
    title: str | None
    status: MethodStatus | None
    action_state: str
    actions: dict[str, bool]
    method: MethodResponse | None = None
    referenced_version: MethodVersion | None = None
