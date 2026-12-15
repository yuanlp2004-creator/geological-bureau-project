"""Shared numeric primitives. Profile selection happens before raw evaluation."""

from __future__ import annotations

import math
import struct
from typing import Any

from .errors import AnalysisError


def _float32(value: float) -> float:
    return struct.unpack("<f", struct.pack("<f", float(value)))[0]


def evaluate_fit(fit: dict[str, Any], x_value: float, coordinate_type: str = "normal") -> float:
    x = float(x_value)
    if coordinate_type == "logarithmic":
        if x <= 0:
            raise AnalysisError("analysis_curve_log_nonpositive", "对数坐标不能计算非正强度")
        x = math.log(x)
    if fit["kind"] == "polynomial":
        c0, c1, c2, c3 = (float(value) for value in fit["coefficients"])
        result = x * (x * (x * c3 + c2) + c1) + c0
    else:
        xs = [float(value) for value in fit["x"]]
        ys = [float(value) for value in fit["y"]]
        second = [float(value) for value in fit["second_derivatives"]]
        index = 0
        while index < len(xs) - 2 and x > xs[index + 1]:
            index += 1
        h = x - xs[index]
        span = xs[index + 1] - xs[index]
        dy = (ys[index + 1] - ys[index]) / span
        slope = (second[index + 1] - second[index]) / span
        result = ys[index] + h * (
            dy + (x - xs[index + 1]) * (second[index + 1] + 2.0 * second[index] + h * slope) / 6.0
        )
    if coordinate_type == "logarithmic":
        result = math.exp(result)
    if not math.isfinite(result):
        raise AnalysisError("analysis_curve_result_invalid", "拟合结果不是有限数字")
    return result
