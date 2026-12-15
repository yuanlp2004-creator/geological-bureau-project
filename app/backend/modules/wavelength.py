"""SpecDirect dispersion in nm and unified detector steps (including CCD gaps)."""

from collections.abc import Sequence
import math


def ccd_left_step(ccd_index: int, points_per_ccd: int, gap_points: Sequence[float]) -> float:
    """Use the physical CCD index even when a layout omits intermediate CCDs."""
    return ccd_index * points_per_ccd + sum(gap_points[:ccd_index])


def wavelength_to_step(wave: float, coefficients: Sequence[float]) -> float:
    if len(coefficients) < 3:
        raise ValueError("dispersion coefficients are incomplete")
    a, b, c = coefficients[:3]
    return wave * (a * wave + b) + c


def step_to_wavelength(step: float, coefficients: Sequence[float]) -> float:
    """Invert step = A·λ² + B·λ + C. Later entries are legacy metadata."""
    if len(coefficients) < 3:
        raise ValueError("dispersion coefficients are incomplete")
    a, b, c = map(float, coefficients[:3])
    if not (math.isfinite(a) and math.isfinite(b) and math.isfinite(c)):
        raise ValueError("dispersion coefficients are invalid")
    delta = step - c
    # Keep acquisition's linear limit for fit noise, including decreasing
    # calibrations. For B < 0 the other root would diverge as A tends to zero.
    # A small A alone is insufficient if B is also tiny. The quadratic term
    # at the linear estimate must contribute at most 1e-12 of the step delta.
    if b and abs(a) < 1e-15 and abs(a * delta) <= 1e-12 * b * b:
        wave = delta / b
    elif a == 0:
        raise ValueError("dispersion coefficients are invalid")
    else:
        discriminant = b * b - 4.0 * a * (c - step)
        if discriminant < 0 or not math.isfinite(discriminant):
            raise ValueError("dispersion step is outside the calibrated domain")
        root = math.sqrt(discriminant)
        # Preserve TWsCof.Step2Wave's operation order, including CSV and
        # source hashes. In a nearly linear fit, a rounding error of B*eps
        # in sqrt(D) is amplified by 1/(2*A). Switch before it costs 1e-11 nm.
        if b > 0 and b * math.ulp(1.0) > 2.0 * abs(a) * 1e-11:
            wave = 2.0 * delta / (b + root)
        else:
            wave = (root - b) / (2.0 * a)
    if not math.isfinite(wave):
        raise ValueError("dispersion step is outside the calibrated domain")
    return wave


def wavelength_or_none(step: float, coefficients: Sequence[float]) -> float | None:
    """Keep the detector point visible when it has no valid wavelength."""
    try:
        return step_to_wavelength(step, coefficients)
    except (TypeError, ValueError, OverflowError):
        return None
