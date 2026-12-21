"""Operator messages from committed measurements, in SpecDirect display units."""

import json
from decimal import Decimal, ROUND_HALF_UP, localcontext


def _display_intensity(value: float, legacy: bool) -> str:
    if legacy:
        with localcontext(rounding=ROUND_HALF_UP):
            return f'{Decimal(str(value)):8.1f}'
    return f'{value:8.1f}'


def record_measurement(repository, db, run, candidate, *, log_detail: bool) -> bool:
    """Return whether the operator must inspect a reference shift before advancing."""
    from ..acquisition import AcquisitionService

    run_id = run['id']
    sample_position = candidate['sample_position']
    if log_detail and candidate['line_position'] == 0:
        sample = db.execute('SELECT acquisition_sample_id, sample_name FROM analysis_run_samples '
                            'WHERE run_id=? AND position=?', (run_id, sample_position)).fetchone()
        frozen = json.loads(run['input_snapshot_json'])['samples'][sample_position]
        repeat = frozen.get('numbered_repeat_index') if isinstance(frozen, dict) else None
        if repeat is None:
            repeat = AcquisitionService.analysis_sample_inputs(db, [sample['acquisition_sample_id']])[sample['acquisition_sample_id']]['repeat_index']
        repository._message(db, run_id, 'info', 'analysis.measurement.sample',
                            f"测量: {sample['sample_name']} 第{repeat + 1}次摄谱",
                            {'sample_position': sample_position, 'repeat': repeat + 1})
    offset = candidate['peak_position'] - candidate['corrected_expected_position']
    legacy = run['calculation_profile'] == 'legacy_2_0_2'
    warning = candidate['line_type'] == 'baseline' and legacy and abs(offset) > 3
    if warning:
        repository._message(db, run_id, 'warning', 'analysis.reference_shift_warning',
                            f'基线偏移过大（{offset:+d} 点），可能飞样。请检查当前谱带。',
                            {'sample_position': sample_position, 'offset_points': offset})
    if not log_detail:
        return warning

    ccd = candidate['ccd_index'] + 1
    point = candidate['peak_position'] + 1
    peak = candidate['peak_height']
    background = candidate['background']
    message = f"{candidate['element']} {candidate['wavelength_nm']:.4f} 坐标:({ccd},{point:4d})"
    interval = candidate['intermediates'].get('measurement_interval')
    angle = candidate['intermediates'].get('angle_deg')
    if angle is not None:
        message += f' 转角:{angle:g}°'
    if interval is not None:
        message += f' 区间:[{interval[0]:2d}-{interval[1]:2d}]'
    message += f' 峰值:{_display_intensity(peak, legacy)}'
    if background > 0:
        message += f' 背景:{_display_intensity(background, legacy)}'
    repository._message(db, run_id, 'info', 'analysis.measurement.line', message, {
        'sample_position': sample_position, 'line_position': candidate['line_position'], 'line_id': candidate['line_id'],
        'ccd': ccd, 'point': point, 'interval': interval, 'peak': peak, 'background': background, 'angle_deg': angle,
    })
    return warning
