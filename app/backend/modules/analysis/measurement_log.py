"""Operator messages from committed measurements, in SpecDirect display units."""

import json
from decimal import Decimal, ROUND_HALF_UP, localcontext

_QUALITY_LABELS = {
    'baseline_low': '基线强度过低',
    'baseline_high': '基线强度过高',
    'baseline_shift': '基线位置漂移',
    'peak_shift': '定位峰位偏移',
}


def spectral_notice(line, observation, ccd_index, angle_deg):
    """Format a line for preview or measurement. Displayed CCDs and points start at one."""
    turn = f'转角 {angle_deg:g}° · ' if angle_deg is not None else ''
    label = f"{turn}CCD{ccd_index + 1} {line['element']} {line['wavelength_nm']:.4f} nm"
    details = {'angle_deg': angle_deg, 'ccd': ccd_index + 1}
    if not observation:
        return label, details
    baseline = line['line_type'] == 'baseline'
    kind = 'baseline' if baseline else 'peak'
    expected = observation[f'expected_{kind}_position'] + 1
    measured = observation[f'{kind}_position']
    point = measured + 1 if measured >= 0 else None
    intensity = observation.get('baseline_intensity' if baseline else 'raw_peak_value')
    detected = observation['detected']
    issues = '、'.join(_QUALITY_LABELS[issue] for issue in detected)
    actual = f'实测 {point}' if point is not None else '未找到峰'
    if point is not None and f'{kind}_shift' in detected:
        # This is the observed peak relative to the method, independent of
        # the corrected point the measurement ultimately used.
        shift = round(point - expected, 9)
        actual += f'，偏移 {round(shift, 1):+g} 点'
        details['observed_shift_points'] = shift
    if intensity is not None:
        actual += f'，平均强度 {intensity:.1f}'
    message = f'{label} {issues}（预期点位 {expected:.1f}，{actual}）'
    details.update(expected_point=expected, point=point, intensity=intensity, detected=detected)
    return message, details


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
    observation = candidate.get('spectral_quality')
    offset = candidate['peak_position'] - candidate['corrected_expected_position']
    legacy = run['calculation_profile'] == 'legacy_2_0_2'
    warning = candidate['line_type'] == 'baseline' and legacy and abs(offset) > 3
    log_sample = log_detail and candidate['line_position'] == 0
    if log_sample or observation or warning:
        sample = db.execute('SELECT acquisition_sample_id, sample_name FROM analysis_run_samples '
                            'WHERE run_id=? AND position=?', (run_id, sample_position)).fetchone()
        frozen = json.loads(run['input_snapshot_json'])['samples'][sample_position]
        repeat = frozen.get('numbered_repeat_index') if isinstance(frozen, dict) else None
        if repeat is None:
            repeat = AcquisitionService.analysis_sample_inputs(db, [sample['acquisition_sample_id']])[sample['acquisition_sample_id']]['repeat_index']
    if log_sample:
        repository._message(db, run_id, 'info', 'analysis.measurement.sample',
                            f"测量: {sample['sample_name']} 第{repeat + 1}次摄谱",
                            {'sample_position': sample_position, 'repeat': repeat + 1})
    if observation or warning:
        code = 'analysis.spectral_quality_warning'
        evidence = candidate['intermediates']
        message, details = spectral_notice(candidate, observation, candidate['ccd_index'], evidence.get('angle_deg'))
        message = f"{sample['sample_name']} 第{repeat + 1}次摄谱 · {message}"
        selected = candidate['peak_position'] + 1
        details.update({key: candidate[key] for key in (
            'sample_position', 'line_position', 'line_id', 'line_type', 'element', 'wavelength_nm')})
        details.update(sample_name=sample['sample_name'], repeat=repeat + 1, turn_index=evidence.get('turn_index'),
                       interval=evidence.get('measurement_interval'), selected_point=selected)
        if warning:
            # Preserve SpecDirect's reference review, combining overlapping findings.
            code = 'analysis.reference_shift_warning'
            corrected = candidate['corrected_expected_position'] + 1
            details.update(offset_points=offset, corrected_point=corrected)
            message += ('。' if observation else ' ') + f'校正后预期点位 {corrected}，测量采用点位 {selected}。'
            message += f'基线偏移过大（{offset:+d} 点），可能飞样。请检查当前谱带。'
        elif details['point'] != selected:
            message += f'。测量采用点位 {selected}。'
        repository._message(db, run_id, 'warning', code, message, details)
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
