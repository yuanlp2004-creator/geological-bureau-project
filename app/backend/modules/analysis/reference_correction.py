"""用实测参考样估算仪器响应漂移。只移动原标准点的强度轴。"""
from __future__ import annotations

import math
from typing import Any

from .algorithms import evaluate_curve
from .control_adaptation import _turning_points
from .curve_math import evaluate_fit, polynomial_basis
from .errors import AnalysisError
from .legacy_curves import evaluate_legacy_standard
from .rules import _qc_group_publishable


def sample_key(item: dict) -> tuple[int, int | None]:
    return item["acquisition_task_id"], item.get("sample_group_position")


def reference_memory(previous: dict, same_run: bool, correction: dict | None) -> dict:
    """本批按任务和组位保存给定值。冲突名称跨批次只保留禁用预填的标记。"""
    remembered = dict(previous.get("reference_values", {}))
    ambiguous = set(previous.get("ambiguous_reference_names", []))
    saved = previous.get("group_reference_values", previous.get("correction", {}).get("references", []))
    groups = {sample_key(ref): ref for ref in saved} if same_run else {}
    for ref in (correction or {}).get("references", []):
        groups[sample_key(ref)] = {key: ref.get(key) for key in (
            "acquisition_task_id", "sample_group_position", "sample_name", "standard_value")}
    targets: dict[str, set[float]] = {}
    for ref in groups.values():
        targets.setdefault(ref["sample_name"].strip().casefold(), set()).add(ref["standard_value"])
    for name, values in targets.items():
        if name and len(values) == 1 and name not in ambiguous:
            remembered[name] = next(iter(values))
        else:
            ambiguous.add(name)
    for name in ambiguous:
        remembered.pop(name, None)
    return {
        **({"reference_values": remembered} if remembered else {}),
        "group_reference_values": list(groups.values()),
        **({"ambiguous_reference_names": sorted(ambiguous)} if ambiguous else {}),
    }


def eligible_reference(group: dict) -> bool:
    signal = group["statistics"]["mean"]
    return _qc_group_publishable(group) and signal is not None and math.isfinite(signal) and signal > 0


def _checked_axis(fit: dict) -> tuple[float, float]:
    # 在拟合坐标上检查各分段端点及导数零点。不能对封顶后的试样结果求逆。
    xs = _turning_points(fit)
    values = [evaluate_fit(fit, x) for x in xs]
    direction = 1 if values[-1] > values[0] else -1
    if any(direction * (b - a) <= 0 for a, b in zip(values, values[1:])):
        raise AnalysisError("analysis_reference_ambiguous", "标准曲线不单调，无法唯一反算标样强度，请手动调整")
    return values[0], values[-1]


def _inverse(fit: dict, limits: tuple[float, float], value: float) -> float:
    low, high = min(fit["x"]), max(fit["x"])
    left, right = limits
    # 线性曲线可直接反解，避免端点拟合残差把范围内的标样误判为越界。
    if fit["kind"] == "polynomial":
        coefficients, center, scale = polynomial_basis(fit)
        if not any(coefficients[2:]):
            intercept, slope = coefficients[:2]
            return center + scale * ((value - intercept) / slope)
    for edge, x in ((left, low), (right, high)):
        if math.isclose(value, edge, rel_tol=2e-6, abs_tol=1e-12):
            return x
    if not min(limits) < value < max(limits):
        raise AnalysisError("analysis_reference_range", "标样在当前曲线上没有区间内的解，请检查标准值或手动调整")
    for _ in range(60):
        mid = (low + high) / 2
        if (evaluate_fit(fit, mid) < value) == (right > left):
            low = mid
        else:
            high = mid
    return (low + high) / 2


def _drift(expected: list[float], measured: list[float], log: bool) -> tuple[float, float]:
    x_mean = math.fsum(expected) / len(expected)
    y_mean = math.fsum(measured) / len(measured)
    if max(expected) == min(expected):
        # 同一浓度的多个重复只提供一个约束，沿用单管理样的倍率适配。
        if log:
            return 1.0, y_mean - x_mean
        if x_mean <= 0:
            raise AnalysisError("analysis_reference_zero", "单点校正需要正的理论强度，请另选一个浓度的标样")
        return y_mean / x_mean, 0.0
    dx = [x - x_mean for x in expected]
    if max(map(abs, dx)) <= 1e-7 * max(map(abs, expected)):
        raise AnalysisError("analysis_reference_span", "标样的理论强度过于接近，请选择不同浓度的标样")
    gain = math.fsum(x * (y - y_mean) for x, y in zip(dx, measured)) / math.fsum(x*x for x in dx)
    return gain, y_mean - gain * x_mean


def corrected_points(workspace: dict, fit: dict, groups: list[dict], references: list[dict]) -> tuple[list[dict], dict]:
    if not references:
        raise AnalysisError("analysis_reference_missing", "请在数据预览中选择标样并填写标准值")
    log = workspace["coordinate_type"] == "logarithmic"
    transform = math.log if log else float
    points = workspace["points"]
    values = [p["standard_value"] for p in points if p["active"] and p["adjusted_intensity"] is not None]
    limits = _checked_axis(fit)
    by_key = {sample_key(group): group for group in groups}
    evidence: list[dict[str, Any]] = []
    expected, measured = [], []
    for reference in references:
        group = by_key.pop(sample_key(reference), None)
        if group is None or not eligible_reference(group):
            raise AnalysisError("analysis_reference_invalid", "参考样重复、已失效或质控未通过，请重新选择")
        target = float(reference["standard_value"])
        if (not math.isfinite(target) or target < 0 or (log and target <= 0)
                or not min(values) <= target <= max(values)):
            raise AnalysisError("analysis_reference_range", f"{group['sample_name']} 的标准值应在有效标准点含量范围内")
        signal = float(group["statistics"]["mean"])
        x = _inverse(fit, limits, transform(target))
        expected.append(x)
        measured.append(transform(signal))
        evidence.append({**reference, "sample_name": group["sample_name"], "measured_signal": signal,
                         "expected_signal": math.exp(x) if log else x})
    gain, offset = _drift(expected, measured, log)
    if not math.isfinite(gain) or gain <= 0 or not math.isfinite(offset):
        raise AnalysisError("analysis_reference_direction", "标样响应方向异常，无法校正，请核对样号与标准值")
    result = []
    for point in points:
        signal = point["adjusted_intensity"]
        if signal is None or (log and signal <= 0 and not point["active"]):
            result.append(dict(point))
            continue
        adjusted = gain * transform(signal) + offset
        if log:
            adjusted = math.exp(adjusted)
        if not math.isfinite(adjusted) or (signal > 0 and adjusted <= 0):
            raise AnalysisError("analysis_reference_signal", "校正会使标准强度无效，请核对标样或手动调整")
        result.append({**point, "adjusted_intensity": adjusted})
    return result, {"algorithm": "reference_signal_affine_v1", "gain": gain, "offset": offset,
                    "coordinate_type": workspace["coordinate_type"], "references": evidence}


def verify_correction(before: dict, after: dict, evidence: dict) -> None:
    """用实际重拟合结果复核，禁止借助旧版范围封顶产生虚假的误差下降。"""
    start, end = _checked_axis(before)
    new_start, new_end = _checked_axis(after)
    if (start < end) != (new_start < new_end):
        raise AnalysisError("analysis_reference_direction", "校正后曲线方向异常，请手动调整")
    coordinate = evidence["coordinate_type"]
    transform = math.log if coordinate == "logarithmic" else float
    scores = []
    for label, fit in (("before", before), ("after", after)):
        errors, displayed = [], []
        for ref in evidence["references"]:
            signal, target = ref["measured_signal"], transform(ref["standard_value"])
            value = evaluate_curve(fit, signal, coordinate)
            raw = evaluate_legacy_standard(fit, signal) if "legacy_coordinate" in fit else value
            ref[label] = value
            errors.append(transform(raw) - target)
            displayed.append(transform(value) - target)
        rmse = math.hypot(*errors) / math.sqrt(len(errors))
        evidence[f"rmse_{label}"] = rmse
        scores.append((rmse, math.hypot(*displayed)))
    if not all(math.isfinite(new) and new < old for old, new in zip(*scores)):
        raise AnalysisError("analysis_reference_no_improvement", "标样已吻合或校正未降低偏差，已保留原曲线")
