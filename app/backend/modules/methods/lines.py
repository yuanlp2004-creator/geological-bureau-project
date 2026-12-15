"""Canonical spectral lines, exposure intervals and standard names shared by all method consumers."""

from __future__ import annotations

from copy import deepcopy
from typing import Any


REFERENCE_BASELINE_ID = "reference-baseline"


def standard_point_name(point: dict[str, Any], index: int) -> str:
    return str(point.get("name") or f"S{index + 1}").strip()


def method_standard_names(lines: list[dict[str, Any]]) -> set[str]:
    # A disabled point still identifies a standard sample. Its active flag controls fitting.
    return {
        standard_point_name(point, index).casefold()
        for line in lines if line.get("enabled") and line.get("line_type") == "analysis"
        for index, point in enumerate(line.get("standard_points") or [])
    }


def method_exposure_mode(conditions: dict[str, Any], lines: list[dict[str, Any]]) -> str:
    mode = conditions.get('exposure_mode')
    if mode in ('simple_mean', 'line_interval'):
        return mode
    # 仅为未声明新模式的旧版本推导界面状态，不回写或改变其计算语义。
    if conditions.get('legacy_exposure_mode') or any(
        line.get('exposure_start_frame') is not None and line.get('exposure_end_frame') is not None for line in lines
    ):
        return 'line_interval'
    return 'simple_mean'


def exposure_interval(line: dict[str, Any], conditions: dict[str, Any]) -> tuple[int, int] | None:
    if conditions.get('exposure_mode') == 'simple_mean':
        return None
    start, end = line.get('exposure_start_frame'), line.get('exposure_end_frame')
    if start is not None and end is not None:
        return int(start), int(end)
    if conditions.get('exposure_mode') == 'line_interval' or conditions.get('legacy_exposure_mode'):
        interval = conditions.get('legacy_exposure_interval', [1, conditions.get('frame_count', 20)]) if line.get('line_type') == 'baseline' else [1, conditions.get('frame_count', 20)]
        return int(interval[0]), int(interval[1])
    return None
MAX_LINE_COUNT = 300
MIN_WAVELENGTH_NM = 160.0
MAX_WAVELENGTH_NM = 800.0
DUPLICATE_WAVELENGTH_TOLERANCE_NM = 0.01
MAX_ACTUAL_WAVELENGTH_OFFSET_NM = 0.3
ELEMENT_MAX_GB18030_BYTES = 4
MIN_STANDARD_POINTS = 4
MAX_STANDARD_POINTS = 50
STANDARD_VALUE_TOLERANCE = 9.5e-7
ELEMENT_SYMBOLS = (
    "Ag",
    "Al",
    "Ar",
    "As",
    "Au",
    "B",
    "Ba",
    "Be",
    "Bi",
    "Br",
    "C",
    "Ca",
    "Cd",
    "Ce",
    "Cl",
    "Co",
    "Cr",
    "Cs",
    "Cu",
    "Dy",
    "Er",
    "Eu",
    "Fe",
    "Ga",
    "Gd",
    "Ge",
    "H",
    "He",
    "Hf",
    "Hg",
    "Ho",
    "I",
    "In",
    "Ir",
    "K",
    "Kr",
    "La",
    "Li",
    "Lu",
    "Mg",
    "Mn",
    "Mo",
    "N",
    "Na",
    "Nb",
    "Nd",
    "Ne",
    "Ni",
    "O",
    "Os",
    "P",
    "Pb",
    "Pd",
    "Po",
    "Pr",
    "Pt",
    "Pu",
    "Ra",
    "Rb",
    "Re",
    "Rh",
    "Rn",
    "Ru",
    "S",
    "Sb",
    "Sc",
    "Se",
    "Si",
    "Sm",
    "Sn",
    "Sr",
    "Ta",
    "Tb",
    "Tc",
    "Te",
    "Th",
    "Ti",
    "Tl",
    "Tm",
    "U",
    "V",
    "W",
    "Xe",
    "Y",
    "Yb",
    "Zn",
    "Zr",
)


def reference_baseline(conditions: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": REFERENCE_BASELINE_ID,
        "order": 0,
        "line_type": "baseline",
        "element": "基线",
        "wavelength_nm": conditions.get("reference_wavelength_nm", 253.65),
        "actual_wavelength_nm": conditions.get("actual_reference_wavelength_nm", 253.65),
        "enabled": True,
        "critical_band": False,
        "priority": 0,
        "background_line_id": None,
        "alignment_line_id": None,
        "internal_standard_mode": "none",
        "internal_standard_line_id": None,
        "scan_width_points": conditions.get("reference_width_points", 21),
        "background_offset_points": 0,
        "peak_mode": "max_single_point",
        "peak_width_points": 1,
        "fit_mode": "linear",
        "coordinate_type": "normal",
        "unit": conditions.get("analysis_unit", "ug/g"),
        "value_kind": "content",
        "decimal_places": 2,
        "lower_peak": 300,
        "minimum_peak_ratio": 1.5,
        "valid_range_min": 0.0,
        "valid_range_max": 9_999_999.0,
        "over_limit_tolerance_percent": 0.0,
        "standard_points": [],
        "reference_baseline": True,
    }


def canonical_lines(lines: Any, conditions: dict[str, Any]) -> list[dict[str, Any]]:
    result = [deepcopy(item) for item in lines] if isinstance(lines, list) else []
    # Read-only compatibility for method versions created by the unaccepted
    # pre-gate API vocabulary. New writes use the PLAN-locked public enums.
    for item in result:
        if not isinstance(item, dict):
            continue
        if item.get("line_type") == "alignment":
            item["line_type"] = "positioning"
        if item.get("peak_mode") == "maximum":
            item["peak_mode"] = "max_single_point"
        if item.get("coordinate_type") == "linear":
            item["coordinate_type"] = "normal"
    baselines = [item for item in result if isinstance(item, dict) and item.get("line_type") == "baseline"]
    if not baselines:
        result.insert(0, reference_baseline(conditions))
        baselines = [result[0]]
    primary = baselines[0]
    primary.update(
        {
            "id": primary.get("id") or REFERENCE_BASELINE_ID,
            "order": 0,
            "element": "基线",
            "wavelength_nm": conditions.get("reference_wavelength_nm", 253.65),
            "actual_wavelength_nm": conditions.get("actual_reference_wavelength_nm", 253.65),
            "scan_width_points": conditions.get("reference_width_points", 21),
            "unit": conditions.get("analysis_unit", "ug/g"),
            "enabled": True,
            "reference_baseline": True,
        }
    )
    others = [item for item in result if item is not primary]
    others.sort(key=lambda item: (item.get("order", 10_000) if isinstance(item, dict) else 10_000))
    for order, item in enumerate(others, start=1):
        if isinstance(item, dict):
            item["order"] = order
            item["reference_baseline"] = False
    return [primary, *others]
