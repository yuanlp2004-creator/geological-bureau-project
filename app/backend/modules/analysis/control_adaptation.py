"""以管理样实测信号和给定含量适配标准强度，保留原始点值。"""

import math
from typing import Any
from .algorithms import evaluate_curve, fit_curve
from .curve_math import polynomial_basis
from .errors import AnalysisError
from .legacy_curves import evaluate_legacy_standard


# 求导数的实根，用于完整检查三次曲线每段是否单调。
def _roots(a: float, b: float, c: float) -> list[float]:
    if abs(a) < 1e-14:
        return [] if abs(b) < 1e-14 else [-c / b]
    delta = b * b - 4 * a * c
    if delta < 0:
        return []
    return [(-b - math.sqrt(delta)) / (2 * a), (-b + math.sqrt(delta)) / (2 * a)]


def _turning_points(fit: dict[str, Any]) -> list[float]:
    # 旧版按含量排序，原始强度有散差时多项式依然可以单调。样条必须保持原分段次序。
    xs = sorted(set(fit['x'])) if fit['kind'] == 'polynomial' else fit['x']
    if len(xs) < 2 or any(right <= left for left, right in zip(xs, xs[1:])):
        raise AnalysisError('analysis_control_curve_ambiguous', '标准强度顺序异常，不能自动适配')
    boundaries = list(xs)
    if fit['kind'] == 'polynomial':
        (_, b, c, d), center, scale = polynomial_basis(fit)
        # 水平拐点两侧方向一致。避免求解舍入误差将一个二重导数根拆成两个极值。
        stationary = fit.get("normalized") and math.isclose(4 * c * c, 12 * d * b, rel_tol=1e-13)
        extrema = () if stationary else (center + scale * z for z in _roots(3 * d, 2 * c, b))
        boundaries.extend(x for x in extrema if xs[0] < x < xs[-1])
    else:
        seconds, ys = fit['second_derivatives'], fit['y']
        for index in range(len(xs) - 1):
            width = xs[index + 1] - xs[index]
            a = (seconds[index + 1] - seconds[index]) / (6 * width)
            b = seconds[index] / 2
            c = (ys[index + 1] - ys[index]) / width - width * (2 * seconds[index] + seconds[index + 1]) / 6
            boundaries.extend(xs[index] + x for x in _roots(3 * a, 2 * b, c) if 0 < x < width)
    return sorted(set(boundaries))


# 在标定区间内求唯一信号，非单调、平坦或越界曲线拒绝自动适配。
def signal_for_value(fit: dict[str, Any], target: float, coordinate: str) -> float:
    boundaries = _turning_points(fit)
    signals = [math.exp(x) if coordinate == 'logarithmic' else x for x in boundaries]
    # 反算标定区间内的标准强度，不能用旧档案对试样的封顶分支充当标定点。
    def standard_value(x: float) -> float:
        if fit.get("calculation_profile") == "legacy_2_0_2":
            return evaluate_legacy_standard(fit, x)
        return evaluate_curve(fit, x, coordinate)

    values = [standard_value(x) for x in signals]
    direction = 1 if values[-1] > values[0] else -1
    if any(direction * (right - left) <= 1e-12 for left, right in zip(values, values[1:])):
        raise AnalysisError('analysis_control_curve_ambiguous', '曲线在标定区间内不单调，不能自动适配')
    if fit.get("normalized"):
        # 对数端点还原或最小二乘求解的舍入误差不应把同值管理样判为越界。
        for index in (0, -1):
            if math.isclose(target, values[index], rel_tol=1e-14):
                return signals[index]
    if not min(values[0], values[-1]) <= target <= max(values[0], values[-1]):
        raise AnalysisError('analysis_control_outside_calibration', '管理样给定值超出标定区间，不能外推适配')
    low, high = signals[0], signals[-1]
    for _ in range(80):
        middle = (low + high) / 2
        if direction * (standard_value(middle) - target) < 0:
            low = middle
        else:
            high = middle
    return (low + high) / 2


# 用同质控版本的管理样均值计算倍率，返回独立证据及整组新标准强度。
def adapt_control(workspace: dict[str, Any], group: dict[str, Any], target: float, *,
                  fit: dict | None = None) -> dict[str, Any]:
    measured = group['statistics']['mean']
    if (not math.isfinite(target) or target <= 0 or measured is None or not math.isfinite(measured)
            or measured <= 0 or group['statistics']['effective_count'] < 1):
        raise AnalysisError('analysis_control_value_invalid', '管理样给定值及有效实测强度必须为正有限数')
    if group.get('warnings') and not group.get('warning_accepted'):
        raise AnalysisError('analysis_control_qc_unresolved', '请先处理管理样的重复性质控预警')
    active = [point for point in workspace['points'] if point['active']]
    if any(point['adjusted_intensity'] is None for point in active):
        raise AnalysisError('analysis_control_standard_missing', '有效标准点缺少实测强度，不能适配')
    if fit is None:
        fit = fit_curve([point['adjusted_intensity'] for point in active],
                        [point['standard_value'] for point in active], workspace['fit_mode'], workspace['coordinate_type'],
                        calculation_profile=workspace.get("calculation_profile", "modern_v1"))
    expected = signal_for_value(fit, target, workspace['coordinate_type'])
    if expected <= 0:
        raise AnalysisError('analysis_control_signal_invalid', '曲线对应信号非正，不能使用倍率适配')
    factor = measured / expected
    for point in workspace['points']:
        if point['adjusted_intensity'] is not None:
            adjusted = point['adjusted_intensity'] * factor
            if not math.isfinite(adjusted):
                raise AnalysisError('analysis_control_value_invalid', '适配强度超出有限数范围')
            point['adjusted_intensity'] = adjusted
    return {'algorithm': 'control_signal_scale_v2', 'acquisition_task_id': group['acquisition_task_id'],
            'sample_group_position': group.get('sample_group_position'),
            'sample_name': group['sample_name'], 'target_value': target, 'measured_signal': measured,
            'expected_signal': expected, 'factor': factor, 'fit_before': fit,
            'qc_members': group['members'], 'coordinate_type': workspace['coordinate_type']}


def verify_control(fit: dict, evidence: dict) -> float:
    """校验单点倍率的数值回算精度，同时检查旧档案实际输出与未封顶值。"""
    measured, target = evidence["measured_signal"], evidence["target_value"]
    result = evaluate_curve(fit, measured, evidence["coordinate_type"])
    raw = evaluate_legacy_standard(fit, measured) if "legacy_coordinate" in fit else result
    # 旧档案及新版系数含单精度量化。此处仅允许拟合数值舍入，不使用业务质控容差。
    if not all(math.isclose(value, target, rel_tol=1e-5, abs_tol=1e-10) for value in (result, raw)):
        raise AnalysisError("analysis_control_verification_failed",
                            "管理样回算与给定含量不符，请复核曲线和给定值，已保留原曲线",
                            details={"calculated": result, "unlimited": raw, "target": target})
    return result
