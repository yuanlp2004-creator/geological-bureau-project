from __future__ import annotations
from typing import Any
from ..methods import unit_scale
from ..spectral_lines import canonical_lines, exposure_interval
from .errors import AnalysisError


LEGACY_MAX_EXTRA_INTERVALS = 20
ADC_LIMIT = 65535
SATURATION_ERROR = ("analysis_capture_saturated", "扫描窗口内信号饱和，无法计算含量")
INTERNAL_SATURATION = "内标线扫描窗口内信号饱和，无法计算浓度"


_INVALID_MEASUREMENTS = {
    "saturated": SATURATION_ERROR,
    "invalid_internal_standard": ("analysis_qc_internal_standard_invalid", "内标无效"),
    "invalid_peak": ("analysis_qc_peak_missing", "分析线未找到满足方法阈值的峰"),
}
_BLOCKING_QC_CODES = frozenset(code for code, _ in _INVALID_MEASUREMENTS.values())


def measurement_saturated(intermediates: dict[str, Any]) -> bool:
    # Older records may only have detector readings. Gaussian height and
    # background-corrected intensity cannot establish clipping.
    search = intermediates.get("search") or {}
    return bool(intermediates.get("saturated")) or any(
        isinstance(value, (int, float)) and value >= ADC_LIMIT
        for value in (search.get("peak"), search.get("selected_peak"))
    )


def internal_standard_diagnostic(line: dict, lines: list[dict], reason: str) -> str:
    if line.get("internal_standard_mode") == "background":
        return reason
    identifier = str(line.get("internal_standard_line_id") or "")
    if not identifier:
        return "方法未指定普通内标线，请核对内标关联"
    internal = next((item for item in lines if str(item["id"]) == identifier
                     and item.get("line_type") == "internal_standard"), None)
    if internal is None:
        return f"未找到内标线 {identifier}，请核对方法中的内标关联"
    return f"内标 {internal['element']} {internal['wavelength_nm']:.4f} nm，{reason}"


def _measurement_flags(intermediates: dict[str, Any]) -> dict[str, bool]:
    """原始异常保持不变。仅在质控层核对单条参考值的人工确认。"""
    flags = {}
    if measurement_saturated(intermediates):
        flags["saturated"] = True
    if intermediates.get("invalid_internal_standard"):
        flags["invalid_internal_standard"] = True
    if (intermediates.get("search") or {}).get("found") is False:
        flags["invalid_peak"] = True
    return flags


def quantitation_error(intermediates: dict[str, Any], *, recorded_only: bool = False) -> dict[str, str] | None:
    for flag in _measurement_flags(intermediates):
        if recorded_only and flag == "saturated" and not intermediates.get("saturated"):
            # The original native file digest includes its human-readable labels.
            continue
        code, message = _INVALID_MEASUREMENTS[flag]
        if flag == "invalid_internal_standard" and isinstance(intermediates[flag], str):
            message = intermediates[flag]
        return {"code": code, "message": message}
    return None


def _measurement_warnings(members: list[dict]) -> list[dict]:
    warnings = []
    pending = [m for m in members if m["included"] and m.get("peak_fallback")
               and not m.get("peak_confirmed") and not m.get("saturated")]
    if pending:
        repeats = "、".join(str(m["repeat_index"] + 1) for m in pending)
        reasons = "；".join(dict.fromkeys(m["peak_fallback"] for m in pending))
        warnings.append({"code": "analysis_qc_peak_review",
                         "message": f"第 {repeats} 次{reasons}，确认后可用于正式报告。"})
    for flag, (code, message) in _INVALID_MEASUREMENTS.items():
        invalid = [str(m["repeat_index"] + 1) for m in members if m["included"] and m.get(flag)
                   and (flag == "saturated" or not m.get("peak_fallback"))]
        if invalid:
            if flag == "invalid_internal_standard":
                reasons = dict.fromkeys(m["internal_error"] for m in members
                                        if m["included"] and m.get("internal_error") and not m.get("peak_fallback"))
                message = "；".join(reasons) or message
            action = "请剔除无效重复或重新测量" if any(
                m["included"] and (m.get("peak_confirmed") or not any(m.get(key) for key in _INVALID_MEASUREMENTS))
                for m in members
            ) else "本组无有效重复，请重新测量"
            warnings.append({"code": code, "message": f"第 {'、'.join(invalid)} 次重复未计入均值。{message}。{action}"})
    return warnings


def reviewed_peak_notes(group: dict) -> dict[str, str]:
    """Carry only the included, individually confirmed readings into displayed results."""
    reasons = dict.fromkeys(m["peak_fallback"] for m in group.get("members", ())
                            if m["included"] and m.get("peak_confirmed"))
    return {"peak_fallback": "；".join(reasons)} if reasons else {}


def blocking_measurement_warning(group: dict[str, Any]) -> dict[str, Any] | None:
    return next((w for w in group["warnings"] if w["code"] in _BLOCKING_QC_CODES
                 or w["code"] == "analysis_qc_peak_review"), None)


def _qc_group_publishable(group: dict[str, Any]) -> bool:
    if blocking_measurement_warning(group):
        return False
    return group['statistics']['effective_count'] > 0 and (
        not group['warnings'] or group['warning_accepted']
    )


def _operational_lines(payload: dict[str, Any], *, legacy_line_map: str | None = None) -> list[dict[str, Any]]:
    conditions = payload.get("conditions", {})
    lines = [
        line for line in canonical_lines(payload.get("lines"), conditions) if line.get("enabled")
    ]
    if legacy_line_map:
        lines.sort(key=lambda line: (line["line_type"] != "baseline", line["wavelength_nm"]))
        if legacy_line_map == "exposure_intervals":
            lines = _legacy_interval_lines(lines, conditions)
        else:
            lines = [{**line, "legacy_map_order": index} for index, line in enumerate(lines)]
    return (
        [line for line in lines if line.get("line_type") == "baseline"]
        + [line for line in lines if line.get("line_type") in {"positioning", "internal_standard"}]
        + [line for line in lines if line.get("line_type") == "analysis"]
    )


def _legacy_interval_lines(lines: list[dict[str, Any]], conditions: dict[str, Any]) -> list[dict[str, Any]]:
    requested = {}
    for line in lines:
        if line.get("internal_standard_mode") == "line":
            interval = exposure_interval(line, conditions)
            requested.setdefault(str(line.get("internal_standard_line_id")), {})[interval] = None
    mapped = []
    internal_ids = {}
    for line in lines:
        line_id = str(line["id"])
        if line["line_type"] != "internal_standard":
            mapped.append({**line, "legacy_map_order": len(mapped)})
            continue
        own_interval = exposure_interval(line, conditions)
        for interval in dict.fromkeys([own_interval, *requested.get(line_id, {})]):
            start, end = interval
            mapped_id = line_id if interval == own_interval else f"{line_id}@{start}-{end}"
            internal_ids[line_id, interval] = mapped_id
            mapped.append({**line, "id": mapped_id, "source_line_id": line_id,
                           "exposure_start_frame": start, "exposure_end_frame": end,
                           "legacy_map_order": len(mapped)})
    for line in mapped:
        if line.get("internal_standard_mode") == "line":
            target = str(line.get("internal_standard_line_id")), exposure_interval(line, conditions)
            if target in internal_ids:
                line["internal_standard_line_id"] = internal_ids[target]
                line["legacy_mapped_internal"] = True
    extra = len(mapped) - len(lines)
    if extra > LEGACY_MAX_EXTRA_INTERVALS:
        raise AnalysisError("analysis_legacy_interval_count", "内标谱线的额外曝光区间超过 20 个",
                            details={"extra_intervals": extra, "maximum": LEGACY_MAX_EXTRA_INTERVALS})
    return mapped


def _analysis_lines(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        line
        for line in canonical_lines(payload.get("lines"), payload.get("conditions", {}))
        if line.get("enabled") and line.get("line_type") == "analysis"
    ]


def _base_curve_points(line: dict[str, Any], groups: list[dict[str, Any]],
                       stored_points: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    by_name: dict[str, list[dict]] = {}
    for group in groups:
        if group["line_id"] == str(line.get("id")) and group.get("sample_kind") == "standard":
            by_name.setdefault(str(group.get("sample_name") or "").strip().casefold(), []).append(group)
    points: list[dict[str, Any]] = []
    known = {str(point.get('name') or f'S{index + 1}').strip().casefold() for index, point in enumerate(line.get('standard_points') or [])}
    selected_count = sum(name in known and any(
        g["statistics"].get("mean") is not None and g["statistics"].get("effective_count", 0) > 0
        for g in matches) for name, matches in by_name.items())
    # 有一套可用的建法/已保存强度时，本批同名标样仅供复核。没有完整曲线才用实测建线。
    usable = sum(point.get("active", True) and point.get("adjusted_intensity") is not None
                 and point.get("intensity_valid", True) for point in stored_points or [])
    reuse = stored_points is not None and (usable >= 4 or selected_count < 4)
    stored = {point['name'].strip().casefold(): point for point in stored_points or []}
    for index, standard in enumerate(line.get("standard_points") or []):
        name = str(standard.get("name") or f"S{index + 1}").strip()
        matches = by_name.get(name.casefold(), [])
        candidates = [{"acquisition_task_id": group["acquisition_task_id"],
                       "effective_count": group["statistics"]["effective_count"],
                       "sample_group_position": group.get("sample_group_position")} for group in matches]
        selected = len(matches) == 1 and not reuse
        mean = matches[0]["statistics"]["mean"] if selected else None
        old = stored.get(name.casefold()) if reuse else None
        if old and (not old.get('intensity_valid', True) or abs(float(old.get('standard_value', old.get('value', 0))) - float(standard['value'])) * unit_scale(line.get('unit', '')) >= 1e-7):
            old = None
        if old:
            mean = old.get('adjusted_intensity')
        points.append(
            {
                "point_index": index,
                "name": name,
                "standard_value": float(standard["value"]),
                "original_intensity": old.get('original_intensity', mean) if old else mean,
                "adjusted_intensity": mean,
                "original_active": bool(standard.get("active", True)),
                "active": bool(old.get('active', True)) if old else bool(standard.get("active", True)),
                "source": "stored_standard" if reuse else "current_measurement",
                "qc_group": candidates[0] if selected else None,
                **({"unused_qc_groups": candidates,
                    "unused_reason": "stored_standard" if reuse else "duplicate_standard"}
                   if candidates and not selected else {}),
            }
        )
    return points


def check_standard_sources(points: list[dict]) -> None:
    conflicts = [point for point in points if point.get("unused_reason") == "duplicate_standard"]
    if conflicts:
        names = "、".join(point["name"] for point in conflicts)
        raise AnalysisError("analysis_standard_number_duplicate",
                            f"标样 {names} 有多组记录，请重新选择一组谱图，或在样号表中明确合为一组重复测量",
                            details={"standards": [{"name": p["name"], "groups": p["unused_qc_groups"]}
                                                   for p in conflicts]})


def method_baseline(line: dict, workspace: dict, *, method_compatible: bool = True) -> dict:
    """旧版 RawAll 的原始强度；无建法实测值的方法使用首次建线时的完整点组。"""
    stored = [p for p in line.get("standard_points") or [] if method_compatible and p.get("intensity_valid")]
    original = _base_curve_points(line, [], stored)
    if sum(p["original_active"] and p["original_intensity"] is not None for p in original) < 4:
        original = workspace["points"]
    return {
        "fit_mode": line.get("fit_mode", "linear"),
        "coordinate_type": line.get("coordinate_type", "normal"),
        "points": [{**p, "active": p["original_active"], "adjusted_intensity": p["original_intensity"]}
                   for p in original],
    }
