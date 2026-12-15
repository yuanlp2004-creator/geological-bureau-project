"""Range diagnostics for the exact fitted curve used to calculate a result."""
from __future__ import annotations

import math
from typing import Any

from .algorithms import _float32
from .legacy_curves import _transform_intensity, legacy_result


def curve_range_status(fit: dict, signal: float, coordinate: str, value: float) -> dict[str, Any]:
    """Keep signal extrapolation separate from a fitted value outside the standard contents."""
    xs, ys = fit.get("x"), fit.get("y")
    if not xs or signal is None or value is None:
        return {}
    legacy = fit.get("calculation_profile") == "legacy_2_0_2"
    logarithmic = fit.get("legacy_coordinate", coordinate) == "logarithmic"
    if logarithmic and signal <= 0:
        return {}
    if legacy:
        # CalResult tests rounded detector inputs against the first and last
        # fitted points. A second tolerance here can hide a real clamp.
        x = _transform_intensity(fit, signal)
        low, high = xs[0], xs[-1]
    else:
        x = math.log(signal) if logarithmic else signal
        low, high = min(xs), max(xs)

    def physical(point):
        number = math.exp(point) if logarithmic else point
        return _float32(number) if legacy else number

    status = "above" if x > high else "below" if x < low else "within"
    limited = False
    if legacy and status != "within":
        _, limited = legacy_result(fit, signal)
    content = None
    if ys:
        bottom, top = physical(min(ys)), physical(max(ys))
        if value > top and not math.isclose(value, top, rel_tol=1e-12):
            content = "above"
        elif value < bottom and not math.isclose(value, bottom, rel_tol=1e-12):
            content = "below"
        else:
            content = "within"
    if status == "above":
        label = "超上限·封顶" if limited else "高于上限"
    elif status == "below":
        label = "低于下限·限低" if limited else "低于下限"
    else:
        label = {"above": "含量超上限", "below": "含量低于下限"}.get(content, "")
    return {"range_status": status, "range_min": physical(low), "range_max": physical(high),
            "range_limited": limited, "content_status": content, "range_label": label}


def annotate_merged_results(samples: list[dict], curves: dict[int, tuple[dict, str]]) -> None:
    """Add diagnostics to decoded historical rows without changing their stored snapshot."""
    for sample in samples:
        for value in sample.get("values", []):
            curve = curves.get(value.get("curve_snapshot_id"))
            if curve and "range_status" not in value and "intensity" in value:
                fit, coordinate = curve
                value.update(curve_range_status(fit, value["intensity"], coordinate, value["value"]))
