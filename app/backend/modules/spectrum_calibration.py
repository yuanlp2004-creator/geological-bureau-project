"""Read-only peak positions shared by the spectrum viewer and full-time output."""
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
import math
from typing import NamedTuple

from .spectrum_observation import single


def legacy_location(layout, wavelength):
    coefficients = layout.get('ws_cof') or []
    if len(coefficients) < 3:
        return None
    a, b, c = coefficients[:3]
    step = (a * wavelength + b) * wavelength + c
    count = layout['points_per_ccd']
    gaps = layout.get('gap_points') or []
    for slot, index in enumerate(layout.get('ccd_indices') or range(layout['ccd_count'])):
        point = round(step - (index * count + sum(gaps[:index]))) if math.isfinite(step) else -1
        if 0 <= point < count:
            return slot, point
    return None


def legacy_detector_location(layout, wave, reference_shift=0):
    """Delphi Wave2Point rounds stored wavelengths and CCD geometry to Single."""
    coefficients = layout.get('ws_cof') or []
    if len(coefficients) < 3:
        return None
    a, b, c = coefficients[:3]
    wave = single(wave)
    step = single(single((a * wave + b) * wave + c) + reference_shift)
    if not math.isfinite(step) or step < 0:
        return None
    count = layout['points_per_ccd']
    gaps = layout.get('gap_points') or []
    for slot, index in enumerate(layout.get('ccd_indices') or range(layout['ccd_count'])):
        gap_left = 0.0
        for gap in gaps[:index]:
            gap_left = single(gap_left + gap)
        left = single(index * count + gap_left)
        if step <= single(left + count - 1):
            point = round(step - left)
            if point >= 0:
                return slot, point
    return None


def legacy_reference_offset(layout, theoretical_wave, actual_wave) -> int:
    """Point2Wave uses the difference of two rounded points on the reference CCD."""
    if not theoretical_wave or not actual_wave:
        return 0
    theoretical = legacy_detector_location(layout, theoretical_wave)
    actual = legacy_detector_location(layout, actual_wave)
    if theoretical is None or actual is None or theoretical[0] != actual[0]:
        return 0
    return theoretical[1] - actual[1]


class _DetectorPoint(NamedTuple):
    ccd_index: int
    point: int


class LegacyLineLocator:
    """Saved method positions on one legacy spectrum, before measured drift."""

    def __init__(self, layout, conditions):
        self.layout = layout
        self.indices = layout.get('ccd_indices') or range(layout['ccd_count'])
        self.offset = legacy_reference_offset(
            layout, conditions.get('reference_wavelength_nm'), conditions.get('actual_reference_wavelength_nm'))

    def slot(self, line):
        wave = line.get('actual_wavelength_nm') or line['wavelength_nm']
        # The reference itself already uses the saved actual wavelength.
        return legacy_detector_location(self.layout, wave, 0 if line.get('reference_baseline') else -self.offset)

    def detector(self, line):
        target = self.slot(line)
        return _DetectorPoint(self.indices[target[0]], target[1]) if target else None

    @classmethod
    def for_sample(cls, source, conditions, geometry):
        from .analysis import calculation_profile

        # Converted EDT records retain raw:<id> without source_format. Native
        # evaporation output can also have a layout, but has a sample:<id>.
        imported = source.get('source_format') in {'cdt', 'cmt', 'edt'} or str(source.get('source_record_id')).startswith('raw:')
        if imported and calculation_profile(conditions) == 'legacy_2_0_2':
            # Older EDT conversions predate the frozen source layout. Only
            # those records fall back to the bound method's geometry.
            return cls(source.get('source_layout') or geometry.prepared_layout(), conditions)
        return None


def find_peak(values, center, line):
    width = min(len(values), int(line.get('scan_width_points', 9)))
    if width < 3 or not 0 <= center < len(values):
        return None
    left = max(0, min(center - width // 2, len(values) - width))
    right = left + width - 1
    candidates = [i for i in range(max(left, 1), min(right + 1, len(values) - 1))
                  if values[i] > values[i - 1] and values[i] > values[i + 1]]
    if not candidates:
        return None
    peak = max(candidates, key=values.__getitem__)
    if line['line_type'] not in {'baseline', 'positioning'} and not (
        values[peak] > float(line.get('lower_peak', 300))
        and values[peak] > min(values[left:right + 1]) * float(line.get('minimum_peak_ratio', 1.5))
    ):
        return None
    return peak


def locate_peaks(lines, locate, values_for, interval_for=lambda line: None, group_for_slot=lambda slot: None):
    """Resolve reference and alignment offsets in detector points."""
    values_for = cache(values_for)
    offsets = {}
    reference_offsets = {}
    for line in lines:
        identifier = str(line['id'])
        target = locate(line)
        peak = None
        if target is not None:
            slot, original = target
            group = group_for_slot(slot)
            correction = reference_offsets.get(group, 0) + offsets.get((group, str(line.get('alignment_line_id'))), 0)
            expected = original + correction
            peak = find_peak(values_for(slot, interval_for(line)), expected, line)
            if peak is not None:
                offsets[(group, identifier)] = peak - expected
                if line.get('reference_baseline'):
                    reference_offsets[group] = peak - expected
        yield line, target, peak


@dataclass
class _WorkbenchPosition:
    line: dict
    target: tuple[int, int] | None
    point: int | None
    values: Sequence[float] = ()
    found: bool | None = None

    def search(self) -> int:
        center = self.point
        if center is None or not 0 <= center < len(self.values):
            self.found = False
            return 0
        width = max(1, min(len(self.values), int(self.line.get('scan_width_points', 9))))
        left = max(0, min(center - width // 2, len(self.values) - width))
        peak = max(range(left, left + width), key=self.values.__getitem__)
        self.found = self.values[peak] > 0
        if self.found:
            self.point = peak
            return peak - center
        return 0


def correct_workbench_positions(
    lines, locate, values_for, *, reference_only=False, prior_positions=None, interval_for=lambda line: None
):
    """Apply the legacy calibration buttons to the current detector coordinates.

    The reference displacement is in detector points. It moves all other line
    markers before they are searched, including markers on a different CCD.
    A line that would leave its CCD retains its point.
    """
    values_for = cache(values_for)
    prior_positions = prior_positions or {}
    positions = []
    for line in lines:
        target = locate(line)
        if target is None:
            positions.append(_WorkbenchPosition(line, None, None))
            continue
        slot, original = target
        values = values_for(slot, interval_for(line))
        center = prior_positions.get(str(line['id']), original)
        if not 0 <= center < len(values):
            center = original if 0 <= original < len(values) else None
        positions.append(_WorkbenchPosition(line, target, center, values))

    reference = next((position for position in positions if position.line.get('reference_baseline')), None)
    if reference is not None:
        delta = reference.search()
        if delta:
            for position in positions:
                if position is reference or position.point is None:
                    continue
                shifted = position.point + delta
                if 0 <= shifted < len(position.values):
                    position.point = shifted

    if not reference_only:
        for position in positions:
            if position is not reference:
                position.search()
    return [(position.line, position.target, position.point, position.found) for position in positions]


def acquired_locations(snapshot, locator):
    bands = snapshot['bands']
    slots = {(band.get('turn_index'), band['ccd_index']): slot for slot, band in enumerate(bands)}
    plan = (snapshot.get('turns') or {}).get('plan')
    if plan:
        positions = {line['id']: (slots.get((turn['turn_index'], line['ccd_index'])), round(line['point_index']))
                     for turn in plan for line in turn['lines']}
        return {identifier: position for identifier, position in positions.items() if position[0] is not None}
    return {line_id: (slots[(None, position.ccd_index)], round(position.point))
            for line_id, position in locator.items() if position is not None and (None, position.ccd_index) in slots}
