"""CCD 几何、波长换算与参考点定位。"""

from __future__ import annotations

import json
import sqlite3
from typing import NamedTuple

from ..spectrum_calibration import legacy_detector_location
from ..wavelength import ccd_left_step, step_to_wavelength, wavelength_to_step


class LinePosition(NamedTuple):
    ccd_index: int
    point: float
    within_margin: bool


class LegacyLayoutCheck(NamedTuple):
    reason: str | None
    coefficient_offset_um: float | None = None


def prepared_layout_geometry(layout: sqlite3.Row) -> dict:
    return {key: layout[key] for key in ('frame_count', 'ccds_per_frame', 'points_per_ccd', 'point_width')} | {
        'ccd_indices': json.loads(layout['ccd_indices_json']),
        'gap_points': json.loads(layout['gap_points_json']),
    }


class MethodLineLocator:
    """方法模块公开的定位快照；调用方不接触布局表或数据库行。"""

    def __init__(self, layout: sqlite3.Row, dispersion: sqlite3.Row, geometry: MethodGeometry):
        self._layout = layout
        self._dispersion = dispersion
        self._geometry = geometry
        self._wave_geometry = None
        self._source_layout = None

    @property
    def layout_id(self) -> int:
        return int(self._layout['id'])

    def prepared_layout(self) -> dict:
        """Detached layout for EDT preparation; geometry comparisons exclude dispersion."""
        return prepared_layout_geometry(self._layout) | {
            'ws_cof': json.loads(self._dispersion['coefficients_json']),
            'allow_gap_error_um': float(self._layout['allow_drift_um']),
        }

    def with_legacy_layout(self, source: dict) -> MethodLineLocator:
        """Use the admitted record's CCD pitch, gap and dispersion for both directions."""
        layout = dict(self._layout, points_per_ccd=source["points_per_ccd"],
                      ccd_indices_json=json.dumps(source["ccd_indices"]),
                      gap_points_json=json.dumps(source.get("gap_points", [])))
        dispersion = dict(self._dispersion, coefficients_json=json.dumps(source["ws_cof"]))
        result = MethodLineLocator(layout, dispersion, self._geometry)
        result._source_layout = source
        return result

    def check_legacy_layout(self, source: dict, *, allow_drift_um: float, allow_gap_error_um: float = 150,
                            allow_subset: bool = False, lines: list[dict] | None = None) -> LegacyLayoutCheck:
        gaps = json.loads(self._layout['gap_points_json'])
        coefficients = json.loads(self._dispersion['coefficients_json'])
        indices = json.loads(self._layout['ccd_indices_json'])
        point_width = float(self._layout['point_width'])
        source_gaps, source_indices = source.get('gap_points', []), source.get('ccd_indices', [])
        complete = all(key in source for key in ('frame_count', 'ccds_per_frame', 'point_width'))
        if (source.get('points_per_ccd') != self._layout['points_per_ccd']
            or not source_indices or not set(source_indices) <= set(indices)
            or (complete and ((not allow_subset and source_indices != indices) or any(source[key] != self._layout[key]
                for key in ('frame_count', 'ccds_per_frame', 'point_width'))))
            or len(gaps) != len(source_gaps)
            or any(round(abs(a - b) * point_width) > allow_gap_error_um for a, b in zip(gaps, source_gaps))):
            return LegacyLayoutCheck('ccd_layout')
        source_coefficients = source.get('ws_cof', [])
        if len(source_coefficients) < 3 or len(coefficients) < 3:
            return LegacyLayoutCheck('dispersion_missing')
        offset_um = abs(source_coefficients[2] - coefficients[2]) * point_width
        # Some native calibrations store only A/B/C. Use the local wavelength-per-step
        # at the centre of the published range when a legacy WavePerStep is absent.
        midpoint = (self._dispersion['wavelength_min'] + self._dispersion['wavelength_max']) / 2

        def wave_per_step(values):
            if len(values) >= 4 and values[3] != 0:
                return values[3]
            slope = 2 * values[0] * midpoint + values[1]
            return 1 / slope if slope else None

        if source_coefficients[:3] != coefficients[:3] or (len(source_coefficients) >= 4 and len(coefficients) >= 4):
            left, right = wave_per_step(source_coefficients), wave_per_step(coefficients)
            if left is None or right is None or abs(left - right) > 0.0005:
                return LegacyLayoutCheck('dispersion_slope', offset_um)
        if offset_um > allow_drift_um:
            return LegacyLayoutCheck('dispersion_offset', offset_um)
        # Compare actual detector coordinates as well as the intercept. Changes
        # in A, B and the accumulated gaps can move a line far from its target.
        if lines and (source_coefficients[:3] != coefficients[:3] or source_gaps != gaps):
            record = self.with_legacy_layout(source)
            for line in lines:
                if not line.get('enabled', True):
                    continue
                for wave in {line['wavelength_nm'], line.get('actual_wavelength_nm') or line['wavelength_nm']}:
                    target = self.locate(wave)
                    measured = record.locate(wave)
                    if allow_subset and measured is None and (not target or target.ccd_index not in source_indices):
                        continue
                    if target is None or measured is None or target.ccd_index != measured.ccd_index:
                        return LegacyLayoutCheck('ccd_layout')
                    delta = abs(round(target.point) - measured.point) * point_width
                    offset_um = max(offset_um, delta)
            if offset_um > allow_drift_um:
                return LegacyLayoutCheck('dispersion_offset', offset_um)
        return LegacyLayoutCheck(None, offset_um)

    def within_legacy_drift(self, wavelength_nm: float, allow_drift_um: float, *, offset_points: int = 0) -> bool:
        coefficients = json.loads(self._dispersion['coefficients_json'])
        step = self._geometry._wave_to_step(wavelength_nm, coefficients) + offset_points
        margin = allow_drift_um / self._layout['point_width']
        for band in self._geometry._layout_geometry(self._layout):
            if step <= band['right_step']:
                point = round(step - band['left_step'])
                return margin <= point <= self._layout['points_per_ccd'] - 1 - margin
        return False

    def locate(self, wavelength_nm: float) -> LinePosition | None:
        """沿用方法的波长换算和 CCD 边界规则，越界返回 None。"""
        if self._source_layout is not None:
            location = legacy_detector_location(self._source_layout, wavelength_nm)
            if location is None:
                return None
            slot, point = location
            margin = 2 * self._layout['allow_drift_um'] / self._layout['point_width']
            return LinePosition(self._source_layout['ccd_indices'][slot], point,
                                margin <= point <= self._layout['points_per_ccd'] - 1 - margin)
        position = self._geometry._reference_position(wavelength_nm, self._layout, self._dispersion)
        return LinePosition(*position) if position is not None else None

    def calibrated(self, wavelength_nm: float) -> bool:
        return self._dispersion['wavelength_min'] <= wavelength_nm <= self._dispersion['wavelength_max']

    def wavelength_at(self, ccd_index: int, point: float) -> float:
        # Layout and dispersion belong to this bound, immutable method snapshot.
        # Decode once for the sweep, retaining first-match and arithmetic order.
        if self._wave_geometry is None:
            left = {}
            for item in self._geometry._layout_geometry(self._layout):
                left.setdefault(item['ccd_index'], float(item['left_step']))
            self._wave_geometry = (left, json.loads(self._dispersion['coefficients_json']))
        left, coefficients = self._wave_geometry
        return self._geometry._step_to_wave(left[ccd_index] + point, coefficients)


class MethodGeometry:

    @staticmethod
    def _layout_geometry(layout: sqlite3.Row) -> list[dict[str, float | int]]:
        indices = [int(value) for value in json.loads(layout["ccd_indices_json"] or "[]")]
        gaps = [float(value) for value in json.loads(layout["gap_points_json"] or "[]")]
        points = int(layout["points_per_ccd"])
        result: list[dict[str, float | int]] = []
        for ccd_index in indices:
            left = ccd_left_step(ccd_index, points, gaps)
            result.append(
                {
                    "ccd_index": ccd_index,
                    "left_step": left,
                    "right_step": left + points - 1,
                }
            )
        return result

    _wave_to_step = staticmethod(wavelength_to_step)
    _step_to_wave = staticmethod(step_to_wavelength)

    def _reference_position(
        self, wave: float, layout: sqlite3.Row, dispersion: sqlite3.Row
    ) -> tuple[int, float, bool] | None:
        coefficients = [float(value) for value in json.loads(dispersion["coefficients_json"] or "[]")]
        try:
            step = self._wave_to_step(wave, coefficients)
        except ValueError:
            return None
        margin = 2.0 * float(layout["allow_drift_um"]) / float(layout["point_width"])
        for item in self._layout_geometry(layout):
            left = float(item["left_step"])
            right = float(item["right_step"])
            if left <= step <= right:
                return int(item["ccd_index"]), step - left, left + margin <= step <= right - margin
        return None

