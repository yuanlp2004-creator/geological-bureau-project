"""Daily peak-location preview and fixed-position, normalized time observations."""
from __future__ import annotations

import hashlib
import json
import struct
from .candidate import calculate_candidate
from .algorithms import _search_peak
from .errors import AnalysisError
from .serialization import _sha
from ..acquisition import AcquisitionService, AcquisitionError
from ..spectral_lines import MAX_ACTUAL_WAVELENGTH_OFFSET_NM, exposure_interval


def preview_positions(service, run_id: int, sample_position: int, *, scope: str = 'all',
                      measurement_passes: int | None = None, manual_points: dict[str, int] | None = None) -> dict:
    with service.database.read() as db:
        db.execute('BEGIN')
        run, payload, lines = service.repository._context(db, run_id)
        return _preview(service, db, run, payload, lines, sample_position, scope, measurement_passes, manual_points)


def _source_key(run, sample_position, scope, positions, passes):
    evidence = {'run_id': run['id'], 'input_sha256': run['input_sha256'], 'sample_position': sample_position,
                'scope': scope, 'positions': positions, 'measurement_passes': passes}
    return hashlib.sha256(json.dumps(evidence, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _preview(service, db, run, payload, lines, sample_position, scope, measurement_passes=None, manual_points=None):
    sample = db.execute('SELECT * FROM analysis_run_samples WHERE run_id=? AND position=?', (run['id'], sample_position)).fetchone()
    if sample is None:
        raise AnalysisError('analysis_sample_not_found', '请选择运行中的样品')
    conditions = payload['conditions']
    locators = {None: service.methods.bind_geometry(db, conditions)}
    turns = None
    prior, offsets, positions, measurement_inputs = {}, {}, [], []
    bands = {}
    manual_bands = {}
    if measurement_passes is not None and lines and 'legacy_map_order' in lines[0]:
        lines = sorted(lines, key=lambda line: line['legacy_map_order'])
    for index, line in enumerate(lines):
        if scope == 'reference' and line['line_type'] != 'baseline':
            continue
        location = AcquisitionService.line_location(db, sample['acquisition_sample_id'], line.get('source_line_id', line['id']))
        turn_index = location['turn_index'] if location else None
        if turn_index not in locators:
            if turns is None:
                turns = {turn['turn_index']: turn for turn in service.methods.sample_plan(db, run['method_version_id'])['plan']}
            locators[turn_index] = service.methods.bind_geometry(db, {
                **conditions, 'dispersion_calibration_id': turns[turn_index]['dispersion_calibration_id']})
        locator = locators[turn_index]
        wave = float(line.get('actual_wavelength_nm') or line['wavelength_nm'])
        theory, stored = locator.locate(line['wavelength_nm']), locator.locate(wave)
        if theory is None or stored is None:
            raise AnalysisError('analysis_line_outside_ccd', '校正谱线超出 CCD 范围')
        interval = exposure_interval(line, conditions)
        band_key = (stored.ccd_index, interval, turn_index)
        if band_key not in bands:
            try:
                bands[band_key] = AcquisitionService.interval_band(db, sample['acquisition_sample_id'], stored.ccd_index, interval, turn_index=turn_index)['points']
            except AcquisitionError as exc:
                raise AnalysisError(exc.code, exc.message) from exc
        values = bands[band_key]
        row = {'line_id': line['id'], 'line_type': line['line_type'], 'element': line['element'],
               'theoretical_wavelength_nm': line['wavelength_nm'], 'stored_wavelength_nm': wave,
               'theoretical_point': theory.point, 'stored_point': stored.point, 'ccd_index': stored.ccd_index,
               **({'turn_index': turn_index, 'angle_deg': location['angle_deg']} if location else {})}
        if manual_points and str(line['id']) in manual_points:
            manual_bands[str(line['id'])] = (locator, len(values))
        if measurement_passes is not None:
            measurement_inputs.append((row, locator, values, int(line.get('scan_width_points', 9))))
            continue
        locating = {**line, 'internal_standard_mode': 'none', 'peak_mode': 'max_single_point'}
        candidate = calculate_candidate(locating, lines, sample_position, index, stored.ccd_index,
                                        stored.point, values, offsets, prior, run['calculation_profile'], None)
        prior[str(line['id'])] = candidate
        offsets[str(line['id'])] = candidate['peak_position'] - candidate['corrected_expected_position']
        positions.append({**row, 'measured_wavelength_nm': locator.wavelength_at(stored.ccd_index, candidate['peak_position']),
                          'measured_point': candidate['peak_position'], 'found': candidate['intermediates']['search']['found']})
    if measurement_passes is not None:
        positions = _measurement_positions(measurement_inputs, scope, measurement_passes,
                                           run['calculation_profile'] == 'legacy_2_0_2')
    saved = bool(positions) and all(row['found'] for row in positions)
    ready = (saved and all(row.get('offset_points', 0) == 0 for row in positions)) if scope == 'all' else (saved or not positions)
    source_key = _source_key(run, sample_position, scope, positions, measurement_passes)
    if manual_points:
        _apply_manual_points(positions, manual_points, manual_bands, run['calculation_profile'] == 'legacy_2_0_2')
    return {'run_id': run['id'], 'sample_position': sample_position, 'method_version_id': run['method_version_id'],
            'source_key': source_key, 'positions': positions,
            'save_allowed': saved, 'measurement_ready': ready}


def _apply_manual_points(positions, manual_points, manual_bands, legacy):
    if manual_points.keys() - manual_bands.keys():
        raise AnalysisError('analysis_manual_positions_invalid', '微调谱线与当前样品及方法不符')
    reference = next((row for row in positions if row['line_type'] == 'baseline'), None)
    reference_shift = 0
    if legacy and reference:
        reference_point = manual_points.get(str(reference['line_id']), reference['measured_point'])
        reference_shift = reference_point - round(reference['theoretical_point'])
    for row in positions:
        line_id = str(row['line_id'])
        if line_id not in manual_points:
            continue
        point = manual_points[line_id]
        locator, count = manual_bands[line_id]
        if not 0 <= point < count:
            raise AnalysisError('analysis_manual_position_outside_ccd', '微调位置超出当前 CCD 边界',
                                details={'line_id': line_id, 'point': point})
        wavelength_point = point
        if reference and row is not reference and row.get('turn_index') == reference.get('turn_index'):
            wavelength_point -= reference_shift
        wave = locator.wavelength_at(row['ccd_index'], wavelength_point)
        if (not locator.calibrated(wave)
                or abs(wave - row['theoretical_wavelength_nm']) > MAX_ACTUAL_WAVELENGTH_OFFSET_NM):
            raise AnalysisError('analysis_manual_wavelength_outside_tolerance', '微调波长必须在标定范围内，且与理论波长相差不超过 0.3 nm',
                                details={'line_id': line_id, 'point': point, 'wavelength_nm': wave})
        row.update(measured_point=point, measured_wavelength_nm=wave, found=True)


def _measurement_positions(inputs, scope, passes, legacy):
    centers = [round(row['stored_point']) for row, _, _, _ in inputs]
    reference = next((i for i, (row, _, _, _) in enumerate(inputs) if row['line_type'] == 'baseline'), None)

    def move_others(delta):
        turn = inputs[reference][0].get('turn_index')
        for i, (row, _, values, _) in enumerate(inputs):
            if i != reference and row.get('turn_index') == turn and 0 <= centers[i] + delta < len(values):
                centers[i] += delta

    def locate(i):
        _, _, values, width = inputs[i]
        result = _search_peak(values, centers[i], width, checked=False, lower_peak=0, minimum_ratio=0, maximum=True)
        found = result['peak'] > 0
        point = result['position'] if found else centers[i]
        moved = point - centers[i]
        centers[i] = point
        return moved, found

    if reference is not None and legacy:
        move_others(centers[reference] - round(inputs[reference][0]['theoretical_point']))
    offsets = [(0, False)] * len(inputs)
    if reference is not None:
        offsets[reference] = locate(reference)
        move_others(offsets[reference][0])
    if scope == 'all':
        for _ in range(passes):
            if reference is not None:
                offsets[reference] = locate(reference)
                move_others(offsets[reference][0])
            for i in range(len(inputs)):
                if i != reference:
                    offsets[i] = locate(i)
            if all(found and delta == 0 for delta, found in offsets):
                break
    reference_row = inputs[reference][0] if reference is not None else None
    reference_delta = centers[reference] - round(reference_row['theoretical_point']) if legacy and reference_row else 0
    positions = []
    for i, (row, locator, _, _) in enumerate(inputs):
        point = centers[i]
        wavelength_point = point
        if reference_row and i != reference and row.get('turn_index') == reference_row.get('turn_index'):
            wavelength_point -= reference_delta
        positions.append({**row, 'measured_point': point,
                          'measured_wavelength_nm': locator.wavelength_at(row['ccd_index'], wavelength_point),
                          'offset_points': offsets[i][0], 'found': offsets[i][1]})
    return positions


def measurement_calibration(service, db, run, payload, lines, receipt, drift):
    sample_position = receipt['sample_position']
    evidence = _preview(service, db, run, payload, lines, sample_position, 'all', receipt['passes'], receipt.get('manual_points'))
    positions = evidence['positions']
    reference = _preview(service, db, run, payload, lines, sample_position, 'reference', 1)
    if (receipt['lines_source_key'] != evidence['source_key']
        or receipt['reference_source_key'] != reference['source_key']):
        raise AnalysisError('analysis_measurement_calibration_stale', '校线结果与当前样品或方法不符，请重新校线')
    if not evidence['save_allowed'] or not reference['measurement_ready']:
        raise AnalysisError('analysis_measurement_peak_missing', '存在未找到有效峰的谱线，请校正后再开始测量',
                            details={'line_ids': [row['line_id'] for row in positions if not row['found']]})
    if not evidence['measurement_ready']:
        raise AnalysisError('analysis_measurement_calibration_unstable', '谱线仍有偏移，请再次校正谱线（F6）')
    if run['calculation_profile'] == 'legacy_2_0_2':
        method_line_ids = {line['id'] for line in lines if line.get('source_line_id', line['id']) == line['id']}
        for row in positions:
            delta = abs(row['measured_wavelength_nm'] - row['theoretical_wavelength_nm'])
            if row['line_id'] in method_line_ids and delta > MAX_ACTUAL_WAVELENGTH_OFFSET_NM:
                raise AnalysisError('analysis_measurement_wavelength_outside_tolerance',
                    f"{row['element']} {row['theoretical_wavelength_nm']:.4f} 的实测波长偏差超过 0.3 nm",
                    details={'line_id': row['line_id'], 'offset_nm': delta})
    sample_ids = [row[0] for row in db.execute('SELECT acquisition_sample_id FROM analysis_run_samples WHERE run_id=?', (run['id'],))]
    legacy_layouts = AcquisitionService.analysis_legacy_layouts(db, sample_ids)
    if legacy_layouts:
        locator = service.methods.bind_geometry(db, payload['conditions'])
        for layout in legacy_layouts:
            compatibility = locator.check_legacy_layout(layout, allow_drift_um=drift)
            if compatibility.reason:
                raise AnalysisError('analysis_legacy_geometry_mismatch', '旧样品与方法的 CCD 布局或色散曲线差异过大',
                    details={'reason': compatibility.reason, 'offset_um': compatibility.coefficient_offset_um,
                             'allow_ccd_drift_um': drift})
        manual = receipt.get('manual_points') or {}
        manual_waves = {str(row['line_id']): row['measured_wavelength_nm']
                        for row in positions if str(row['line_id']) in manual}
        service.inputs.check_legacy_line_drift(locator, [
            {**line, 'actual_wavelength_nm': manual_waves[str(line['id'])]} if str(line['id']) in manual_waves else line
            for line in lines
        ], drift)
    return {**receipt, 'allow_ccd_drift_um': drift, 'positions': {
        str(row['line_id']): {key: row[key] for key in ('ccd_index', 'measured_point', 'turn_index') if key in row}
        for row in positions}}


def completed_calibration(service, db, run, payload, lines, sample_position):
    """Convert the checked starting positions captured by F9 into a method draft."""
    receipt = json.loads(run['measurement_calibration_json'] or '{}')
    anchors = receipt.get('positions')
    if not anchors:
        preview = _preview(service, db, run, payload, lines, sample_position, 'all')
        source = {'source_key': preview['source_key'], 'mode': 'measured', 'scope': 'all'}
        return preview | {'source_key': _sha(source), 'mode': 'measured', 'scope': 'all'}

    conditions = payload['conditions']
    locators = {None: service.methods.bind_geometry(db, conditions)}
    turn_ids = {row['turn_index'] for row in anchors.values() if row.get('turn_index') is not None}
    if turn_ids:
        locators.update({turn['turn_index']: service.methods.bind_geometry(db, {
            **conditions, 'dispersion_calibration_id': turn['dispersion_calibration_id'],
        }) for turn in service.methods.sample_plan(db, run['method_version_id'])['plan'] if turn['turn_index'] in turn_ids})
    method_lines = [line for line in lines if line.get('source_line_id', line['id']) == line['id']]
    reference = next((line for line in method_lines if line['line_type'] == 'baseline'), None)
    reference_anchor = anchors.get(str(reference['id'])) if reference else None
    legacy = run['calculation_profile'] == 'legacy_2_0_2'
    shift = 0
    if legacy and reference_anchor:
        locator = locators[reference_anchor.get('turn_index')]
        theory = locator.locate(reference['wavelength_nm'])
        if theory is None or theory.ccd_index != reference_anchor['ccd_index']:
            raise AnalysisError('analysis_calibration_reference_invalid', '本轮参考线与方法 CCD 不符')
        shift = reference_anchor['measured_point'] - round(theory.point)

    positions = []
    for line in method_lines:
        anchor = anchors.get(str(line['id']))
        if anchor is None:
            raise AnalysisError('analysis_calibration_peak_missing', '本轮未保存全部方法谱线的有效校正位置')
        turn = anchor.get('turn_index')
        point = anchor['measured_point']
        if reference_anchor and line is not reference and turn == reference_anchor.get('turn_index'):
            point -= shift
        wavelength = locators[turn].wavelength_at(anchor['ccd_index'], point)
        positions.append({'line_id': line['id'], 'measured_wavelength_nm': wavelength, 'found': True})
    source = {'input_sha256': run['input_sha256'], 'run_id': run['id'], 'receipt': receipt,
              'mode': 'measured', 'scope': 'all', 'source': 'measurement_start'}
    return {'run_id': run['id'], 'sample_position': receipt['sample_position'],
            'method_version_id': run['method_version_id'], 'source_key': _sha(source),
            'positions': positions, 'save_allowed': bool(positions), 'mode': 'measured', 'scope': 'all'}


def time_series(service, run_id: int, sample_position: int, acquisition, include_mean: bool) -> dict:
    with service.database.read() as db:
        run, _, lines = service.repository._context(db, run_id)
        sample = db.execute('SELECT * FROM analysis_run_samples WHERE run_id=? AND position=?', (run_id, sample_position)).fetchone()
        if sample is None or run['status'] != 'completed':
            raise AnalysisError('analysis_time_series_incomplete', '请选择已完成分析中的样品')
        results = {row['line_id']: dict(row) for row in db.execute('SELECT * FROM analysis_line_results WHERE run_id=? AND sample_position=?', (run_id, sample_position))}
        fixed = json.loads(run['input_snapshot_json'])['samples'][sample_position]
    snapshot = acquisition.spectrum_snapshot(sample['acquisition_sample_id'], include_frames=True)
    if snapshot['sample']['storage_mode'] != 'full_interval':
        raise AnalysisError('analysis_time_series_frames_required', '平均值样品不含全时帧，不能生成谱线时间表')
    key = lambda band: (band.get('turn_index', 0), band['ccd_index'])
    if {key(band): band['mean_sha256'] for band in snapshot['bands']} != {key(band): band['mean_sha256'] for band in fixed['bands']}:
        raise AnalysisError('analysis_band_integrity_failed', '谱带与分析输入不一致')
    burn_period = float(snapshot['sample']['burn_cycle_seconds'])
    dark_period = float(snapshot['sample']['dark_cycle_seconds'])
    rows = []
    for line in (line for line in lines if line['line_type'] == 'analysis'):
        result = results.get(str(line['id']))
        if not result:
            raise AnalysisError('analysis_time_series_peak_missing', '谱线尚无固定实测峰位')
        turn_index = json.loads(result['intermediates_json']).get('turn_index')
        frames = [frame for frame in snapshot['frames'] if frame['ccd_index'] == result['ccd_index'] and frame.get('turn_index') == turn_index and not frame['damaged']]
        for frame in frames:
            points = frame.get('points') or []
            blob = struct.pack(f'<{len(points)}H', *points)
            if not points or hashlib.sha256(blob).hexdigest() != frame['points_sha256']:
                raise AnalysisError('analysis_time_series_integrity_failed', '全时帧 SHA-256 校验失败')
        burns = sorted((frame for frame in frames if frame['phase'] == 'burn'), key=lambda frame: frame['frame_index'])
        darks = [frame for frame in frames if frame['phase'] == 'dark']
        if [frame['frame_index'] for frame in burns] != list(range(snapshot['sample']['burn_frame_count'])) or len(darks) != snapshot['sample']['dark_frame_count']:
            raise AnalysisError('analysis_time_series_frames_missing', '全时观察需要完整的燃烧与暗帧')
        peak = int(result['peak_position'])
        dark = sum(frame['points'][peak] for frame in darks) / (len(darks) * dark_period) if darks else 0
        values = [max(0.1, frame['points'][peak] / burn_period - dark) for frame in burns]
        for index, value in enumerate(values):
            rows.append({'sample_name': sample['sample_name'], 'line_id': line['id'], 'element': line['element'],
                         'wavelength_nm': line['wavelength_nm'], 'point': peak + 1, 'cycle': index + 1,
                         'seconds': (index + 1) * burn_period, 'intensity': value,
                         'background': result['background'] if index == 0 else None})
        if include_mean:
            rows.append({**rows[-1], 'cycle': 'mean', 'seconds': None, 'intensity': sum(values) / len(values), 'background': None})
    if not rows:
        raise AnalysisError('analysis_time_series_empty', '没有可导出的谱线')
    return {'rows': rows, 'input_sha256': run['input_sha256'], 'include_mean': include_mean,
            'burn_cycle_seconds': burn_period, 'dark_cycle_seconds': dark_period}
