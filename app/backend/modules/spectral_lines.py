from __future__ import annotations

import json
import math
import sqlite3
import uuid
from copy import deepcopy
from typing import Any

from ..db import Database
from ..schemas.methods import SpectralLineInput
from .methods import MethodDomainError, MethodService
from .methods.values import valid_unit
from .methods.line_editing import MethodLineDraft
from .methods.units import UNIT_POWERS, decimal_limit, unit_scale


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


def _issue(field: str, code: str, message: str) -> dict[str, str]:
    return {"field": field, "code": code, "message": message}


def detect_wavelength(
    method_service: MethodService,
    db: sqlite3.Connection,
    conditions: dict[str, Any],
    wavelength_nm: Any,
    actual_wavelength_nm: Any = None,
    scan_width_points: Any = 9,
    line_id: str | None = None,
    new_line_angle_deg: float | None = None,
) -> dict[str, Any]:
    exposures = conditions.get('angle_exposures', [])
    if isinstance(exposures, list) and len(exposures) > 1:
        candidates = []
        for index, exposure in enumerate(exposures):
            if (not isinstance(exposure, dict) or not isinstance(exposure.get('ccd_indices'), list)
                    or not exposure['ccd_indices'] or any(type(ccd) is not int for ccd in exposure['ccd_indices'])
                    or type(exposure.get('dispersion_calibration_id')) not in (int, str)
                    or type(exposure.get('angle_deg')) not in (int, float)
                    or ('line_ids' in exposure and not isinstance(exposure['line_ids'], list))):
                return {'detectable': False, 'reason_code': 'sample_turn_mapping_missing',
                        'message': '多转角方法缺少转角、CCD及色散标定的明确关联'}
            if line_id is None and new_line_angle_deg is not None and exposure['angle_deg'] != new_line_angle_deg:
                continue
            if line_id is not None and exposure.get('line_ids') is not None and str(line_id) not in map(str, exposure['line_ids']):
                continue
            candidate = detect_wavelength(method_service, db, {**conditions, 'angle_exposures': [exposure],
                'selected_ccds': exposure['ccd_indices'], 'dispersion_calibration_id': exposure['dispersion_calibration_id']},
                wavelength_nm, actual_wavelength_nm, scan_width_points, line_id)
            if candidate['detectable']:
                candidates.append({**candidate, 'angle_slot': index + 1, 'angle_deg': exposure['angle_deg']})
        if len(candidates) != 1:
            return {'detectable': False, 'reason_code': 'sample_line_turn_ambiguous' if candidates else 'sample_line_turn_missing',
                    'message': '谱线对应多个转角，关联不明确' if candidates else '谱线没有有效的转角与标定关联'}
        return candidates[0]
    if (
        isinstance(wavelength_nm, bool)
        or not isinstance(wavelength_nm, (int, float))
        or not math.isfinite(float(wavelength_nm))
    ):
        return {"detectable": False, "reason_code": "wavelength_required", "message": "波长必须是有限数字"}
    theoretical = float(wavelength_nm)
    actual = theoretical if actual_wavelength_nm is None else actual_wavelength_nm
    if isinstance(actual, bool) or not isinstance(actual, (int, float)) or not math.isfinite(float(actual)):
        return {"detectable": False, "reason_code": "actual_wavelength_required", "message": "实际波长必须是有限数字"}
    measured = float(actual)
    if theoretical < MIN_WAVELENGTH_NM or theoretical > MAX_WAVELENGTH_NM:
        return {
            "detectable": False,
            "reason_code": "wavelength_out_of_global_range",
            "message": "理论波长必须在 160–800 nm 范围内",
        }
    if abs(measured - theoretical) > MAX_ACTUAL_WAVELENGTH_OFFSET_NM:
        return {
            "detectable": False,
            "reason_code": "actual_wavelength_offset_too_large",
            "message": "实际波长与理论值偏差不能大于 0.3 nm",
        }
    layout = method_service._layout(db, conditions.get("ccd_layout_id", "default"))
    if layout is None:
        return {"detectable": False, "reason_code": "ccd_layout_not_found", "message": "未找到 CCD 布局"}
    dispersion = method_service._dispersion(db, conditions.get("dispersion_calibration_id", "default"))
    if dispersion is None:
        return {"detectable": False, "reason_code": "dispersion_not_found", "message": "未找到色散引用"}
    if int(dispersion["ccd_layout_id"]) != int(layout["id"]):
        return {
            "detectable": False,
            "reason_code": "dispersion_layout_mismatch",
            "message": "色散引用与 CCD 布局不匹配",
        }
    position = method_service._reference_position(measured, layout, dispersion)
    if position is None:
        return {
            "detectable": False,
            "reason_code": "wavelength_not_on_ccd",
            "message": "波长不在当前 CCD/色散覆盖范围内",
        }
    ccd_index, point_index, safe = position
    selected = conditions.get("selected_ccds", [])
    if ccd_index not in selected:
        return {
            "detectable": False,
            "reason_code": "ccd_not_selected",
            "message": f"波长位于 CCD{ccd_index + 1}，但该 CCD 未启用",
            "ccd_index": ccd_index,
            "point_index": round(point_index, 3),
        }
    if not safe:
        return {
            "detectable": False,
            "reason_code": "wavelength_outside_safe_boundary",
            "message": "波长超出 CCD 安全边界",
            "ccd_index": ccd_index,
            "point_index": round(point_index, 3),
        }
    if isinstance(scan_width_points, bool) or not isinstance(scan_width_points, int):
        return {"detectable": False, "reason_code": "scan_width_invalid", "message": "扫描宽度必须是整数"}
    frame_index = ccd_index // int(layout["ccds_per_frame"])
    angle = (
        exposures[0].get("angle_deg")
        if isinstance(exposures, list) and len(exposures) == 1 and isinstance(exposures[0], dict)
        else None
    )
    return {
        "detectable": True,
        "reason_code": "detectable",
        "message": "谱线位于可检测范围",
        "ccd_index": ccd_index,
        "ccd_label": f"CCD {ccd_index + 1}",
        "point_index": round(point_index, 3),
        "frame_index": frame_index,
        "angle_slot": 1 if angle is not None else None,
        "angle_deg": angle,
    }


def validate_spectral_lines(
    method_service: MethodService,
    db: sqlite3.Connection,
    conditions: dict[str, Any],
    lines: Any,
) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    if not isinstance(lines, list):
        return [_issue("lines", "line_collection_invalid", "谱线集合必须是数组")]
    if len(lines) > MAX_LINE_COUNT:
        errors.append(_issue("lines", "line_limit_exceeded", "每个方法最多保存 300 条谱线"))
    baselines = [item for item in lines if isinstance(item, dict) and item.get("line_type") == "baseline"]
    if len(baselines) != 1:
        errors.append(_issue("lines", "reference_baseline_count", "方法必须且只能有一条参考基线"))

    ids: list[str] = []
    by_id: dict[str, dict[str, Any]] = {}
    nonbaseline_waves: list[tuple[int, float]] = []
    valid_types = {"baseline", "analysis", "internal_standard", "positioning"}
    valid_peak_modes = {"max_single_point", "gaussian"}
    valid_fit_modes = {"linear", "quadratic", "cubic", "spline"}
    valid_coords = {"normal", "logarithmic"}

    def number(
        prefix: str,
        line: dict[str, Any],
        field: str,
        minimum: float | None = None,
        maximum: float | None = None,
        *,
        integer: bool = False,
    ) -> float | None:
        value = line.get(field)
        path = f"{prefix}.{field}"
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            errors.append(_issue(path, "number_required", "必须是有限数字"))
            return None
        result = float(value)
        if integer and not result.is_integer():
            errors.append(_issue(path, "integer_required", "必须是整数"))
        if minimum is not None and result < minimum:
            errors.append(_issue(path, "below_minimum", f"不能小于 {minimum:g}"))
        if maximum is not None and result > maximum:
            errors.append(_issue(path, "above_maximum", f"不能大于 {maximum:g}"))
        return result

    for index, line in enumerate(lines):
        prefix = f"lines.{index}"
        if not isinstance(line, dict):
            errors.append(_issue(prefix, "line_invalid", "谱线必须是对象"))
            continue
        line_id = line.get("id")
        if not isinstance(line_id, str) or not line_id:
            errors.append(_issue(f"{prefix}.id", "line_id_required", "谱线 ID 不能为空"))
        elif line_id in ids:
            errors.append(_issue(f"{prefix}.id", "line_id_duplicate", "谱线 ID 不能重复"))
        else:
            ids.append(line_id)
            by_id[line_id] = line
        line_type = line.get("line_type")
        if line_type not in valid_types:
            errors.append(_issue(f"{prefix}.line_type", "line_type_invalid", "谱线类型无效"))
        element = line.get("element")
        if not isinstance(element, str) or not element.strip():
            errors.append(_issue(f"{prefix}.element", "element_required", "元素符号不能为空"))
        else:
            try:
                element_bytes = len(element.strip().encode("gb18030"))
            except UnicodeEncodeError:
                element_bytes = ELEMENT_MAX_GB18030_BYTES + 1
            if element_bytes > ELEMENT_MAX_GB18030_BYTES:
                errors.append(_issue(f"{prefix}.element", "element_too_long", "元素符号不能超过 4 个 GB18030 字节"))
        wave = number(prefix, line, "wavelength_nm", MIN_WAVELENGTH_NM, MAX_WAVELENGTH_NM)
        actual = number(prefix, line, "actual_wavelength_nm", MIN_WAVELENGTH_NM, MAX_WAVELENGTH_NM)
        if wave is not None and actual is not None and abs(actual - wave) > MAX_ACTUAL_WAVELENGTH_OFFSET_NM:
            errors.append(
                _issue(
                    f"{prefix}.actual_wavelength_nm",
                    "actual_wavelength_offset_too_large",
                    "实际波长与理论值偏差不能大于 0.3 nm",
                )
            )
        if wave is not None and line_type != "baseline":
            nonbaseline_waves.append((index, wave))
        detection = (
            detect_wavelength(method_service, db, conditions, wave, actual, line.get("scan_width_points"), line.get('id'))
            if wave is not None and actual is not None
            else None
        )
        if detection is not None and not detection["detectable"]:
            code = detection['reason_code']
            if code in ('sample_line_turn_ambiguous', 'sample_line_turn_missing'):
                hint = '请选择唯一转角' if code == 'sample_line_turn_ambiguous' else '请核对归属转角的 CCD 和色散标定'
                errors.append(_issue(f"angle_exposures.lines.{line.get('id')}", code,
                                     f"{line.get('element', '')} {wave:g} nm 没有唯一可用的转角，{hint}"))
            elif code != 'sample_turn_mapping_missing' or not any(issue['code'] == code for issue in errors):
                errors.append(_issue(f"{prefix}.wavelength_nm", code, detection["message"]))

        if not isinstance(line.get("enabled"), bool):
            errors.append(_issue(f"{prefix}.enabled", "boolean_required", "启用状态必须是布尔值"))
        if not isinstance(line.get("critical_band"), bool):
            errors.append(_issue(f"{prefix}.critical_band", "boolean_required", "关键波段标记必须是布尔值"))
        number(prefix, line, "priority", 0, 100, integer=True)
        width_limits = (11, 50) if line_type == "baseline" else (5, 31)
        scan_width = number(prefix, line, "scan_width_points", *width_limits, integer=True)
        number(prefix, line, "background_offset_points", -100, 100, integer=True)
        peak_mode = line.get("peak_mode")
        peak_width = number(prefix, line, "peak_width_points", 1, 9, integer=True)
        if peak_mode not in valid_peak_modes:
            errors.append(_issue(f"{prefix}.peak_mode", "peak_mode_invalid", "峰值方式无效"))
        elif peak_mode == "max_single_point" and peak_width is not None and int(peak_width) != 1:
            errors.append(_issue(f"{prefix}.peak_width_points", "maximum_peak_width", "最大值模式只能使用 1 个计算点"))
        elif peak_mode == "gaussian" and peak_width is not None:
            if int(peak_width) < 3 or int(peak_width) > 9 or int(peak_width) % 2 == 0:
                errors.append(
                    _issue(f"{prefix}.peak_width_points", "gaussian_points_invalid", "高斯计算点数必须是 3–9 的奇数")
                )
            if scan_width is not None and peak_width > scan_width:
                errors.append(
                    _issue(f"{prefix}.peak_width_points", "peak_width_exceeds_scan", "计算点数不能大于扫描宽度")
                )
        if line.get("fit_mode") not in valid_fit_modes:
            errors.append(_issue(f"{prefix}.fit_mode", "fit_mode_invalid", "拟合方式无效"))
        if line.get("coordinate_type") not in valid_coords:
            errors.append(_issue(f"{prefix}.coordinate_type", "coordinate_type_invalid", "拟合坐标无效"))
        if not valid_unit(line.get("unit")):
            errors.append(
                _issue(f"{prefix}.unit", "unit_invalid", "单位须为 1–32 个可见字符，不能含控制字符或首尾空白")
            )
        if line.get("value_kind") not in {"content", "concentration"}:
            errors.append(_issue(f"{prefix}.value_kind", "value_kind_invalid", "数值类型只能是含量或浓度"))
        number(prefix, line, "decimal_places", 0, decimal_limit(line.get("unit", "")), integer=True)
        number(prefix, line, "lower_peak", 100, 600, integer=True)
        number(prefix, line, "minimum_peak_ratio", 1.1, 2.5)
        minimum = number(prefix, line, "valid_range_min", 0, 9_999_999)
        maximum = number(prefix, line, "valid_range_max", 0, 9_999_999)
        if minimum is not None and maximum is not None and maximum <= minimum:
            errors.append(_issue(f"{prefix}.valid_range_max", "valid_range_order", "有效范围上限必须大于下限"))
        number(prefix, line, "over_limit_tolerance_percent", 0, 100)
        start, end = line.get('exposure_start_frame'), line.get('exposure_end_frame')
        if start is not None or end is not None:
            maximum_frame = 255 if conditions.get('exposure_mode') == 'simple_mean' else int(conditions.get('frame_count', 20))
            minimum_span = 0 if conditions.get('storage_profile') == 'legacy_specdirect_202' else 1
            if (isinstance(start, bool) or isinstance(end, bool) or not isinstance(start, int)
                or not isinstance(end, int) or not 1 <= start <= end <= maximum_frame or end - start < minimum_span):
                errors.append(_issue(f'{prefix}.exposure_end_frame', 'line_exposure_invalid',
                                     '谱线曝光段须在方法帧数内' if minimum_span == 0 else '谱线曝光段须在方法帧数内且至少包含两帧'))

        points = line.get("standard_points")
        if line_type == "analysis":
            if not isinstance(points, list) or not MIN_STANDARD_POINTS <= len(points) <= MAX_STANDARD_POINTS:
                errors.append(
                    _issue(f"{prefix}.standard_points", "standard_point_count", "分析线必须配置 4–50 个标准点")
                )
            else:
                point_values: list[tuple[int, float]] = []
                for point_index, point in enumerate(points):
                    point_path = f"{prefix}.standard_points.{point_index}.value"
                    value = point.get("value") if isinstance(point, dict) else None
                    if (
                        isinstance(value, bool)
                        or not isinstance(value, (int, float))
                        or not math.isfinite(float(value))
                        or not 9.9e-7 / unit_scale(line.get("unit", "")) <= float(value) <= 9_999_999
                    ):
                        errors.append(
                            _issue(point_path, "standard_value_invalid", f"标准点必须在 {9.9e-7 / unit_scale(line.get('unit', '')):g}–9999999 范围内")
                        )
                        continue
                    numeric = float(value)
                    duplicate = next((index for index, existing in point_values
                                      if abs(numeric - existing) * unit_scale(line.get("unit", "")) <= STANDARD_VALUE_TOLERANCE), None)
                    if duplicate is not None:
                        errors.append({
                            **_issue(point_path, "standard_value_duplicate", "标准点数值不能重复"),
                            "related_field": f"{prefix}.standard_points.{duplicate}.value",
                        })
                    point_values.append((point_index, numeric))
        elif isinstance(points, list) and points:
            errors.append(
                _issue(f"{prefix}.standard_points", "standard_points_not_allowed", "只有分析线可以配置标准点")
            )

    for left_index, left_wave in nonbaseline_waves:
        for right_index, right_wave in nonbaseline_waves:
            if right_index <= left_index:
                continue
            if abs(left_wave - right_wave) <= DUPLICATE_WAVELENGTH_TOLERANCE_NM:
                errors.append({
                    **_issue(f"lines.{right_index}.wavelength_nm", "line_wavelength_duplicate", "±0.01 nm 内已存在近似谱线"),
                    "related_field": f"lines.{left_index}.wavelength_nm",
                })

    graph: dict[str, list[str]] = {}
    for index, line in enumerate(lines):
        if not isinstance(line, dict) or not isinstance(line.get("id"), str):
            continue
        prefix = f"lines.{index}"
        line_id = line["id"]
        refs = {
            "background_line_id": "baseline",
            "alignment_line_id": ("positioning", "internal_standard"),
            "internal_standard_line_id": "internal_standard",
        }
        graph[line_id] = []
        for field, expected in refs.items():
            reference = line.get(field)
            if reference is None:
                continue
            graph[line_id].append(reference)
            target = by_id.get(reference)
            if reference == line_id:
                errors.append(_issue(f"{prefix}.{field}", "line_self_reference", "谱线不能引用自身"))
            elif target is None:
                errors.append(_issue(f"{prefix}.{field}", "line_reference_not_found", "引用的谱线不存在"))
            else:
                expected_types = {expected} if isinstance(expected, str) else set(expected)
                if target.get("line_type") not in expected_types:
                    errors.append(_issue(f"{prefix}.{field}", "line_reference_type", "引用的谱线类型不匹配"))
                if not target.get("enabled", False):
                    errors.append(_issue(f"{prefix}.{field}", "line_reference_disabled", "不能引用已停用谱线"))
        mode = line.get("internal_standard_mode")
        if line.get("line_type") == "analysis":
            if mode not in {"none", "background", "line"}:
                errors.append(
                    _issue(f"{prefix}.internal_standard_mode", "internal_standard_mode_invalid", "内标方式无效")
                )
            elif mode == "background" and line.get("background_line_id") is None:
                errors.append(
                    _issue(f"{prefix}.background_line_id", "background_reference_required", "背景内标必须引用参考基线")
                )
            elif mode == "line" and line.get("internal_standard_line_id") is None:
                errors.append(
                    _issue(
                        f"{prefix}.internal_standard_line_id", "internal_standard_required", "普通内标必须引用内标线"
                    )
                )
        elif mode != "none" or line.get("internal_standard_line_id") is not None:
            errors.append(
                _issue(f"{prefix}.internal_standard_mode", "internal_standard_not_allowed", "只有分析线可以配置内标")
            )

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        for target in graph.get(node, []):
            if target in graph and visit(target):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    if any(visit(node) for node in graph):
        errors.append(_issue("lines", "line_reference_cycle", "谱线引用不能形成循环"))
    return errors


def bind_new_line(conditions: dict, line_id: str, angle: float | None) -> None:
    if angle is None:
        return
    turns = conditions.get('angle_exposures', [])
    targets = [turn for turn in turns if turn.get('angle_deg') == angle]
    if len(turns) < 2 or len(targets) != 1 or not all(isinstance(turn.get('line_ids'), list) for turn in turns):
        raise MethodDomainError('sample_turn_lines_invalid', '请先在方法条件中为各转角分配谱线并保存', fields=['angle_exposures'])
    targets[0]['line_ids'].append(line_id)


def apply_line_input(
    lines: list[dict[str, Any]], line_id: str | None, value: SpectralLineInput,
) -> tuple[str, str, dict[str, Any]]:
    """Apply one editor input in memory. The caller validates the final method and owns the transaction."""
    if line_id is None:
        if value.line_type == "baseline":
            raise MethodDomainError(
                "reference_baseline_exists", "参考基线由方法条件维护，不能重复新增", fields=["line_type"]
            )
        if len(lines) >= MAX_LINE_COUNT:
            raise MethodDomainError("line_limit_exceeded", "每个方法最多保存 300 条谱线", fields=["lines"])
        line = value.model_dump(mode="json")
        line.update(id=uuid.uuid4().hex, order=len(lines), reference_baseline=False)
        if line["actual_wavelength_nm"] is None:
            line["actual_wavelength_nm"] = line["wavelength_nm"]
        lines.append(line)
        return "spectral_line.create", line["id"], {"line_type": line["line_type"], "wavelength_nm": line["wavelength_nm"]}

    index = next((index for index, line in enumerate(lines) if line.get("id") == line_id), None)
    if line_id == REFERENCE_BASELINE_ID or value.line_type == "baseline" or (
        index is not None and lines[index].get("line_type") == "baseline"
    ):
        raise MethodDomainError(
            "reference_baseline_readonly", "参考基线请在方法条件中维护", fields=["line_type"], status_code=409
        )
    if index is None:
        raise MethodDomainError("spectral_line_not_found", "谱线不存在", status_code=404)
    previous = lines[index]
    replacement = value.model_dump(mode="json")
    previous_points = {point["name"]: point for point in previous.get("standard_points", [])}
    kept_names = {point["name"] for point in replacement["standard_points"]}
    removed = [old for name, old in previous_points.items() if name not in kept_names]
    old_unit, new_unit = previous.get("unit", ""), replacement.get("unit", "")
    compatible = old_unit == new_unit or old_unit in UNIT_POWERS and new_unit in UNIT_POWERS
    for point in replacement["standard_points"]:
        old = previous_points.get(point["name"])
        # 改名时编辑器会原样带回旧强度。只追溯已消失的旧点，保留新录入的强度。
        sources = [old] if old else [
            candidate for candidate in removed
            if candidate.get("original_intensity") == point["original_intensity"]
            and candidate.get("adjusted_intensity") == point["adjusted_intensity"]
        ]
        if sources and not any(compatible and abs(
            float(source["value"]) * unit_scale(old_unit) - float(point["value"]) * unit_scale(new_unit)
        ) <= STANDARD_VALUE_TOLERANCE for source in sources):
            point.update(original_intensity=None, adjusted_intensity=None, intensity_valid=False)
    replacement.update(id=line_id, order=previous["order"], reference_baseline=False)
    if replacement["actual_wavelength_nm"] is None:
        replacement["actual_wavelength_nm"] = replacement["wavelength_nm"]
    lines[index] = replacement
    action = "spectral_line.toggle" if previous.get("enabled") != replacement.get("enabled") else "spectral_line.update"
    return action, line_id, {"enabled": replacement["enabled"], "wavelength_nm": replacement["wavelength_nm"]}


class SpectralLineService:
    def __init__(self, database: Database):
        self.database = database
        self.methods = MethodService(database)

    def options(self) -> dict[str, Any]:
        return {
            "element_symbols": list(ELEMENT_SYMBOLS),
            "line_types": [
                {"value": "baseline", "label": "参考基线"},
                {"value": "analysis", "label": "分析线"},
                {"value": "internal_standard", "label": "内标线"},
                {"value": "positioning", "label": "定位线"},
            ],
            "internal_standard_modes": [
                {"value": "none", "label": "无内标"},
                {"value": "background", "label": "背景内标"},
                {"value": "line", "label": "普通内标线"},
            ],
            "peak_modes": [
                {"value": "max_single_point", "label": "最大值"},
                {"value": "gaussian", "label": "高斯曲线"},
            ],
            "fit_modes": [
                {"value": "linear", "label": "直线函数"},
                {"value": "quadratic", "label": "二次曲线"},
                {"value": "cubic", "label": "三次曲线"},
                {"value": "spline", "label": "样条函数"},
            ],
            "coordinate_types": [
                {"value": "normal", "label": "普通坐标"},
                {"value": "logarithmic", "label": "对数坐标"},
            ],
            "limits": {
                "wavelength_nm": [160, 800],
                "duplicate_tolerance_nm": 0.01,
                "actual_offset_nm": 0.3,
                "line_count": 300,
                "scan_width_points": [5, 31],
                "gaussian_points": [3, 9],
                "standard_points": [4, 50],
                "decimal_places": [0, 6],
            },
        }

    def _payload(self, db: sqlite3.Connection, method_id: int) -> tuple[MethodLineDraft, dict[str, Any]]:
        draft = self.methods.bind_line_editor(db).load(method_id)
        return draft, draft.payload

    def _commit(
        self,
        db: sqlite3.Connection,
        row: MethodLineDraft,
        payload: dict[str, Any],
        actor_user_id: int,
        action: str,
        line_id: str | None,
        details: dict[str, Any],
    ) -> dict[str, Any]:
        conditions = payload.get("conditions", {})
        payload["lines"] = canonical_lines(payload.get("lines"), conditions)
        line_errors = validate_spectral_lines(self.methods, db, conditions, payload["lines"])
        if line_errors:
            raise MethodDomainError(
                "invalid_spectral_line",
                "谱线未通过校验",
                fields=sorted({item["field"] for item in line_errors}),
                details={"validation_errors": line_errors},
            )
        row.payload = payload
        return self.methods.bind_line_editor(db).save(row, actor_user_id, action, line_id, details)

    def list(self, method_id: int, *, version: int | None = None) -> dict[str, Any]:
        with self.database.read() as db:
            if version is None:
                draft, payload = self._payload(db, method_id)
            else:
                draft = self.methods.bind_snapshots(db).for_print(method_id, version)
                payload = deepcopy(draft.payload)
                payload['lines'] = canonical_lines(payload.get('lines'), payload.get('conditions', {}))
            conditions = payload.get("conditions", {})
            lines = []
            for line in payload["lines"]:
                item = deepcopy(line)
                item["detectability"] = detect_wavelength(
                    self.methods,
                    db,
                    conditions,
                    item.get("wavelength_nm"),
                    item.get("actual_wavelength_nm"),
                    item.get("scan_width_points"),
                    item.get('id'),
                )
                lines.append(item)
            return {"method_id": method_id, "version": draft.version, "state": draft.state, "lines": lines,
                    "exposure_mode": method_exposure_mode(conditions, lines),
                    "frame_count": conditions.get('frame_count', 20)}

    def detect(
        self, method_id: int, wavelength_nm: float, actual_wavelength_nm: float | None, scan_width_points: int,
        line_id: str | None = None, new_line_angle_deg: float | None = None,
    ) -> dict[str, Any]:
        with self.database.read() as db:
            _, payload = self._payload(db, method_id)
            if line_id is not None and not any(str(line['id']) == line_id for line in payload['lines']):
                raise MethodDomainError('line_not_found', '当前方法中不存在该谱线', fields=['line_id'], status_code=404)
            return detect_wavelength(
                self.methods, db, payload.get("conditions", {}), wavelength_nm, actual_wavelength_nm, scan_width_points,
                line_id, new_line_angle_deg
            )

    def create(self, method_id: int, value: SpectralLineInput, actor_user_id: int) -> dict[str, Any]:
        with self.database.write() as db:
            row, payload = self._payload(db, method_id)
            edit = apply_line_input(payload["lines"], None, value)
            bind_new_line(payload['conditions'], edit[1], value.new_line_angle_deg)
            return self._commit(db, row, payload, actor_user_id, *edit)

    def update(self, method_id: int, line_id: str, value: SpectralLineInput, actor_user_id: int) -> dict[str, Any]:
        with self.database.write() as db:
            row, payload = self._payload(db, method_id)
            edit = apply_line_input(payload["lines"], line_id, value)
            return self._commit(db, row, payload, actor_user_id, *edit)

    def delete(self, method_id: int, line_id: str, actor_user_id: int) -> dict[str, Any]:
        if line_id == REFERENCE_BASELINE_ID:
            raise MethodDomainError("reference_baseline_readonly", "参考基线不能删除", status_code=409)
        with self.database.write() as db:
            row, payload = self._payload(db, method_id)
            target = next((line for line in payload["lines"] if line.get("id") == line_id), None)
            if target is None:
                raise MethodDomainError("spectral_line_not_found", "谱线不存在", status_code=404)
            dependent_ids = [
                line.get("id")
                for line in payload["lines"]
                if line.get("background_line_id") == line_id
                or line.get("alignment_line_id") == line_id
                or line.get("internal_standard_line_id") == line_id
            ]
            if dependent_ids:
                raise MethodDomainError(
                    "spectral_line_in_use",
                    "谱线仍被其他谱线引用，不能删除",
                    fields=["line_id"],
                    details={"dependent_line_ids": dependent_ids},
                    status_code=409,
                )
            payload["lines"] = [line for line in payload["lines"] if line.get("id") != line_id]
            for turn in payload['conditions'].get('angle_exposures', []):
                if isinstance(turn.get('line_ids'), list) and line_id in turn['line_ids']:
                    turn['line_ids'].remove(line_id)
            return self._commit(
                db,
                row,
                payload,
                actor_user_id,
                "spectral_line.delete",
                line_id,
                {"wavelength_nm": target.get("wavelength_nm")},
            )

    def reorder(self, method_id: int, line_ids: list[str], actor_user_id: int) -> dict[str, Any]:
        with self.database.write() as db:
            row, payload = self._payload(db, method_id)
            movable = [line for line in payload["lines"] if line.get("line_type") != "baseline"]
            expected = [line["id"] for line in movable]
            if len(line_ids) != len(set(line_ids)) or set(line_ids) != set(expected):
                raise MethodDomainError(
                    "line_reorder_mismatch", "排序列表必须包含全部非基线谱线且不能重复", fields=["line_ids"]
                )
            by_id = {line["id"]: line for line in movable}
            baseline = next(line for line in payload["lines"] if line.get("line_type") == "baseline")
            ordered = [by_id[line_id] for line_id in line_ids]
            for order, line in enumerate(ordered, start=1):
                line["order"] = order
            payload["lines"] = [baseline, *ordered]
            return self._commit(db, row, payload, actor_user_id, "spectral_line.reorder", None, {"line_ids": line_ids})
