"""SpecDirect CMT export calibration, sequential peak tracking and output values."""
from dataclasses import dataclass
import re

from ..analysis import detector_window, find_detector_peak
from ..spectrum_calibration import legacy_detector_location, legacy_reference_offset
from ..spectrum_observation import single
from .errors import PostProcessingError


def _shift(point, offset, count):
    return point + offset if 0 <= point + offset < count else point


@dataclass
class _Position:
    slot: int
    point: int


class LegacyCmtMeasurement:
    """Apply the old F5/F6 sequence to the first band, then follow the batch in order."""

    def __init__(self, lines, layout, interval):
        self.lines = sorted(lines, key=lambda line: (not line.get('reference_baseline'), line['wavelength_nm']))
        self.measurement_order = sorted(self.lines, key=lambda line: line['line_type'] == 'analysis')
        self.interval = interval
        self.count = layout['points_per_ccd']
        self.reference = next((line for line in self.lines if line.get('reference_baseline')), None)
        reference_shift = 0
        if self.reference is not None:
            reference_shift = -legacy_reference_offset(layout, self.reference['wavelength_nm'],
                                                       self.reference.get('actual_wavelength_nm'))
        self.positions = {}
        for line in self.lines:
            wave = line.get('actual_wavelength_nm') or line['wavelength_nm']
            target = legacy_detector_location(layout, wave, 0 if line is self.reference else reference_shift)
            if target is not None:
                self.positions[line['id']] = _Position(*target)

    def _find(self, line, position, mean, *, maximum):
        return find_detector_peak(
            mean(position.slot, self.interval), position.point,
            min(self.count, int(line.get('scan_width_points', 9))),
            checked=line['line_type'] not in {'baseline', 'positioning'},
            lower_peak=float(line.get('lower_peak', 300)),
            minimum_ratio=float(line.get('minimum_peak_ratio', 1.5)),
            maximum=maximum,
        )

    def _move_other_lines(self, delta):
        if delta:
            for line in self.lines:
                position = self.positions.get(line['id'])
                if position is not None and line is not self.reference:
                    position.point = _shift(position.point, delta, self.count)

    def calibrate(self, mean):
        if self.reference is not None and (position := self.positions.get(self.reference['id'])) is not None:
            peak = self._find(self.reference, position, mean, maximum=True)['position']
            self._move_other_lines(peak - position.point)
            position.point = peak
        # A maximum search may move to a window edge. Repeating the scan follows
        # that peak until the same full scan produces no further movement.
        for _ in range(self.count * 2):
            moved = False
            for line in self.lines:
                position = self.positions.get(line['id'])
                if position is None:
                    continue
                peak = self._find(line, position, mean, maximum=True)['position']
                delta = peak - position.point
                position.point = peak
                if line is self.reference:
                    self._move_other_lines(delta)
                moved |= delta != 0
            if not moved:
                return
        raise PostProcessingError('full_time_calibration_unstable', '首条谱带校线未稳定，请检查当前方法和 CMT')

    def measure(self, mean):
        offsets = {}
        results = {}
        for line in self.measurement_order:
            identifier = line['id']
            position = self.positions.get(identifier)
            if position is None:
                results[identifier] = (None, None, None, '谱线超出记录布局')
                continue
            if line['line_type'] == 'analysis':
                position.point = _shift(position.point, offsets.get(line.get('alignment_line_id'), 0), self.count)
            search = self._find(line, position, mean, maximum=line is self.reference)
            offset = search['position'] - position.point
            position.point = search['position']
            offsets[identifier] = offset
            if line is self.reference:
                self._move_other_lines(offset)
            background = None
            if back := legacy_background_offset(line):
                values = mean(position.slot, self.interval)
                left, right, _ = detector_window(position.point + back, min(7, len(values)), len(values))
                background = min(values[left:right + 1])
            results[identifier] = (
                position.slot, position.point, background, '已定位' if search['found'] else '沿用校正点',
            )
        return results


def legacy_decimal(value):
    return float(f'{value:.1f}')


def legacy_average(values):
    total = 0.0
    for value in values:
        total = single(total + value)
    return legacy_decimal(single(total / len(values)))


def legacy_background_offset(line):
    return 0 if line['line_type'] in {'baseline', 'positioning'} else int(line.get('background_offset_points') or 0)


def legacy_sample_label(name):
    if not name:
        return None
    label = name.strip()
    if re.fullmatch(r'[+-]?[0-9]+', label):
        number = int(label)
        if -(2 ** 31) <= number < 2 ** 31 and str(number) == label:
            return number
    return name
