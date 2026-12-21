"""Method line detectability and validation, independent of the editing service."""

from __future__ import annotations

import math
import sqlite3
from typing import TYPE_CHECKING, Any

from .lines import (
    MAX_LINE_COUNT, MIN_WAVELENGTH_NM, MAX_WAVELENGTH_NM,
    DUPLICATE_WAVELENGTH_TOLERANCE_NM, MAX_ACTUAL_WAVELENGTH_OFFSET_NM, ELEMENT_MAX_GB18030_BYTES,
    MIN_STANDARD_POINTS, MAX_STANDARD_POINTS, STANDARD_VALUE_TOLERANCE, standard_point_name,
)
from .units import decimal_limit, unit_scale
from .values import valid_unit

if TYPE_CHECKING:
    from .service import MethodService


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
    if not dispersion["wavelength_min"] <= measured <= dispersion["wavelength_max"]:
        return {
            "detectable": False,
            "reason_code": "wavelength_outside_calibration",
            "message": f"实际波长超出色散标定有效范围 {dispersion['wavelength_min']:g}–{dispersion['wavelength_max']:g} nm",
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
                point_names: dict[str, int] = {}
                for point_index, point in enumerate(points):
                    point_path = f"{prefix}.standard_points.{point_index}.value"
                    if isinstance(point, dict):
                        name = standard_point_name(point, point_index).casefold()
                        name_path = f"{prefix}.standard_points.{point_index}.name"
                        if not name:
                            errors.append(_issue(name_path, "standard_name_invalid", "标准点名称不能只含空白"))
                        elif name in point_names:
                            errors.append({
                                **_issue(name_path, "standard_name_duplicate", "同一谱线的标准点名称不能重复"),
                                "related_field": f"{prefix}.standard_points.{point_names[name]}.name",
                            })
                        else:
                            point_names[name] = point_index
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
