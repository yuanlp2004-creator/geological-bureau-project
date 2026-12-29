"""Daily peak-location preview and fixed-position, normalized time observations."""
from __future__ import annotations

import hashlib
import json
import struct
from .candidate import calculate_candidate
from .algorithms import _search_peak
from .errors import AnalysisError
from .measurement_log import spectral_notice
from .serialization import _sha
from ..acquisition import AcquisitionService, AcquisitionError
from ..spectral_lines import MAX_ACTUAL_WAVELENGTH_OFFSET_NM, exposure_interval


def preview_positions(service, run_id: int, sample_position: int, *, scope: str = 'all',
                      measurement_passes: int | None = None, manual_points: dict[str, int] | None = None,
                      search_points: dict[str, int] | None = None) -> dict:
    with service.database.read() as db:
        db.execute('BEGIN')
        run, payload, lines = service.repository._context(db, run_id)
        return _preview(service, db, run, payload, lines, sample_position, scope, measurement_passes, manual_points,
                        search_points=search_points, review_spectra=run['status'] == 'draft')


def _source_key(run, sample_position, scope, positions, passes, search_points):
    evidence = {'run_id': run['id'], 'input_sha256': run['input_sha256'], 'sample_position': sample_position,
                'scope': scope, 'positions': positions, 'measurement_passes': passes}
    if search_points:
        evidence['search_points'] = search_points
    return hashlib.sha256(json.dumps(evidence, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _preview(service, db, run, payload, lines, sample_position, scope, measurement_passes=None, manual_points=None,
             *, search_points=None, confirm_crossings=False, review_spectra=False):
    sample = db.execute('SELECT * FROM analysis_run_samples WHERE run_id=? AND position=?', (run['id'], sample_position)).fetchone()
    if sample is None:
        raise AnalysisError('analysis_sample_not_found', '请选择运行中的样品')
    conditions = payload['conditions']
    locators = {None: service.inputs.sample_geometry(db, sample['acquisition_sample_id'],
                                                     service.methods.bind_geometry(db, conditions))}
    prior, turn_offsets, positions, measurement_inputs = {}, {}, [], []
    fixed = json.loads(run['input_snapshot_json'])['samples'][sample_position]
    saved_positions = fixed.get('saved_line_positions', {})
    bands = {}
    manual_bands = {}
    search_points = search_points or None
    align_measurement = measurement_passes is not None or search_points is not None
    if align_measurement and lines and 'legacy_map_order' in lines[0]:
        lines = sorted(lines, key=lambda line: line['legacy_map_order'])
    for index, line in enumerate(lines):
        if scope == 'reference' and line['line_type'] != 'baseline':
            continue
        location = service.inputs.line_location(db, sample['acquisition_sample_id'], line)
        turn_index = location['turn_index'] if location else None
        if turn_index not in locators:
            locators[turn_index] = service.methods.bind_geometry(db, {
                **conditions, 'dispersion_calibration_id': location['dispersion_calibration_id']})
        locator = locators[turn_index]
        wave = float(line.get('actual_wavelength_nm') or line['wavelength_nm'])
        theory, stored = locator.locate(line['wavelength_nm']), locator.locate(wave)
        if theory is None or stored is None or (location and stored.ccd_index != location['ccd_index']):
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
               **({'source_line_id': line['source_line_id']} if 'source_line_id' in line else {}),
               'theoretical_wavelength_nm': line['wavelength_nm'], 'stored_wavelength_nm': wave,
               'theoretical_point': theory.point, 'stored_point': stored.point, 'ccd_index': stored.ccd_index,
               **({'turn_index': turn_index, 'angle_deg': location['angle_deg']} if location else {})}
        saved_point = service.inputs._saved_point(saved_positions, line.get('source_line_id', line['id']),
                                                  stored.ccd_index, location)
        if saved_point is not None:
            row['saved_capture_point'] = saved_point
        if manual_points and str(line['id']) in manual_points:
            manual_bands[str(line['id'])] = (locator, len(values))
        if align_measurement:
            measurement_inputs.append((row, locator, values, int(line.get('scan_width_points', 9))))
            continue
        locating = {**line, 'internal_standard_mode': 'none', 'peak_mode': 'max_single_point'}
        offsets = turn_offsets.setdefault(turn_index, {})
        expected = stored.point
        if run['calculation_profile'] == 'legacy_2_0_2' and line['line_type'] != 'baseline':
            expected += service.inputs.reference_shift(db, sample['acquisition_sample_id'], lines, locator, location)
        candidate = calculate_candidate(locating, lines, sample_position, index, stored.ccd_index,
                                        expected, values, offsets, prior, run['calculation_profile'], None,
                                        fixed_position=saved_point)
        prior[str(line['id'])] = candidate
        offsets[str(line['id'])] = candidate['peak_position'] - candidate['corrected_expected_position']
        positions.append({**row, 'measured_wavelength_nm': locator.wavelength_at(stored.ccd_index, candidate['peak_position']),
                          'measured_point': candidate['peak_position'], 'found': candidate['intermediates']['search']['found']})
    if align_measurement:
        positions = _measurement_positions(measurement_inputs, scope, measurement_passes or 1,
                                           run['calculation_profile'] == 'legacy_2_0_2', search_points)
        _check_positions(positions, lines, bands, conditions)
    source_key = _source_key(run, sample_position, scope, positions, measurement_passes, search_points)
    if confirm_crossings and manual_points:
        # Confirm only the exact stable point from this verified preview.
        for row in positions:
            if (row.get('confirmation_required') and row['offset_points'] == 0
                    and manual_points.get(str(row['line_id'])) == row['measured_point']):
                row.pop('issue')
    saved = bool(positions) and all(row['found'] and not row.get('issue') for row in positions)
    ready = (saved and all(row.get('offset_points', 0) == 0 for row in positions)) if scope == 'all' else (saved or not positions)
    if manual_points:
        _apply_manual_points(positions, manual_points, manual_bands, run['calculation_profile'] == 'legacy_2_0_2')
    result = {'run_id': run['id'], 'sample_position': sample_position, 'method_version_id': run['method_version_id'],
              'source_key': source_key, 'positions': positions, 'save_allowed': saved, 'measurement_ready': ready}
    if review_spectra and align_measurement and not ready:
        # A failed F5/F6 may keep the operator from starting measurement. Show
        # the line evidence now, outside both the F9 receipt and the run log.
        catalog = {line['id']: line for line in lines}
        for row, _, values, width in measurement_inputs:
            if row['line_type'] not in {'baseline', 'positioning'}:
                continue
            line = catalog[row['line_id']]
            observation = AcquisitionService.spectral_quality(
                db, sample['acquisition_sample_id'], values=values, ccd_index=row['ccd_index'],
                line_type=row['line_type'], expected_position=row['stored_point'], scan_width_points=width,
                interval=exposure_interval(line, conditions), turn_index=row.get('turn_index'),
            )
            if observation:
                message, _ = spectral_notice(line, observation, row['ccd_index'], row.get('angle_deg'))
                result.setdefault('spectral_notices', []).append(message)
    return result


def _crossed_line(row, end, positions):
    start = round(row['stored_point'])
    for other in positions:
        if other['ccd_index'] != row['ccd_index'] or other.get('turn_index') != row.get('turn_index'):
            continue
        point = round(other['stored_point'])
        if point != start and min(start, end) <= point <= max(start, end):
            return other
    return None


def _check_positions(positions, lines, bands, conditions):
    """A zero last delta never overrides excessive total movement or an intervening line."""
    catalog = {line['id']: line for line in lines}
    for row in positions:
        if not row['found']:
            row['issue'] = '扫描范围内未找到有效峰'
            continue
        if abs(row['measured_wavelength_nm'] - row['theoretical_wavelength_nm']) > MAX_ACTUAL_WAVELENGTH_OFFSET_NM:
            row['issue'] = '实测波长偏差超过 0.3 nm，请核对峰位'
            continue
        other = _crossed_line(row, row['wavelength_point'], positions)
        if other:
            line = catalog[row['line_id']]
            values = bands[row['ccd_index'], exposure_interval(line, conditions), row.get('turn_index')]
            search = _search_peak(values, row['measured_point'], int(line.get('scan_width_points', 9)),
                                  checked=row['line_type'] not in {'baseline', 'positioning'},
                                  lower_peak=float(line.get('lower_peak', 300)),
                                  minimum_ratio=float(line.get('minimum_peak_ratio', 1.5)))
            if not search['found'] or search['position'] != row['measured_point']:
                row['issue'] = '未找到满足方法阈值的有效峰'
                continue
            row['confirmation_required'] = True
            row['issue'] = f"跨过 {other['element']} {other['theoretical_wavelength_nm']:.4f} nm"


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
        if point != row['measured_point'] and _crossed_line(row, wavelength_point, positions):
            raise AnalysisError('analysis_measurement_line_conflict', '手动位置跨过已知谱线，请重新校线并确认峰位')
        row.update(measured_point=point, measured_wavelength_nm=wave, found=True)


def _measurement_positions(inputs, scope, passes, legacy, search_points=None):
    supplied = search_points or {}
    line_ids = [str(row['line_id']) for row, _, _, _ in inputs]
    if supplied.keys() - set(line_ids):
        raise AnalysisError('analysis_search_points_invalid', '寻峰谱线与当前样品及方法不符')
    centers = [supplied.get(line_id, row.get('saved_capture_point', round(row['stored_point'])))
               for line_id, (row, _, _, _) in zip(line_ids, inputs, strict=True)]
    for line_id, point, (_, _, values, _) in zip(line_ids, centers, inputs, strict=True):
        if line_id in supplied and not 0 <= point < len(values):
            raise AnalysisError('analysis_search_point_outside_ccd', '寻峰中心超出当前 CCD 边界',
                                details={'line_id': line_id, 'point': point})
    reference = next((i for i, (row, _, _, _) in enumerate(inputs) if row['line_type'] == 'baseline'), None)

    def move_others(delta, *, unseeded_only=False):
        turn = inputs[reference][0].get('turn_index')
        for i, (row, _, values, _) in enumerate(inputs):
            if (i != reference and row.get('turn_index') == turn and 0 <= centers[i] + delta < len(values)
                    and (not unseeded_only or (line_ids[i] not in supplied and 'saved_capture_point' not in row))):
                centers[i] += delta

    def locate(i):
        _, _, values, width = inputs[i]
        # SpecDirect F5 and F6 share LocateLine -> SeekMaxMin. The first
        # positive maximum wins, including either endpoint of the window.
        result = _search_peak(values, centers[i], width, checked=False, lower_peak=0, minimum_ratio=0,
                              maximum=True)
        found = result['peak'] > 0
        point = result['position'] if found else centers[i]
        moved = point - centers[i]
        centers[i] = point
        return moved, found

    if reference is not None and legacy:
        move_others(centers[reference] - round(inputs[reference][0]['theoretical_point']), unseeded_only=True)
    offsets = [(0, False)] * len(inputs)
    if reference is not None and (scope == 'reference' or not supplied):
        offsets[reference] = locate(reference)
        move_others(offsets[reference][0])
    if scope == 'all':
        # One explicit F6 press searches once around the displayed centers.
        # Calls without temporary centers retain the cumulative pass behavior.
        for _ in range(1 if supplied else passes):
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
        point = centers[i] if offsets[i][1] else supplied.get(line_ids[i], centers[i])
        wavelength_point = point
        if reference_row and i != reference and row.get('turn_index') == reference_row.get('turn_index'):
            wavelength_point -= reference_delta
        positions.append({**row, 'measured_point': point, 'wavelength_point': wavelength_point,
                          'measured_wavelength_nm': locator.wavelength_at(row['ccd_index'], wavelength_point),
                          'offset_points': offsets[i][0], 'found': offsets[i][1]})
    return positions


def measurement_calibration(service, db, run, payload, lines, receipt, drift):
    sample_position = receipt['sample_position']
    evidence = _preview(service, db, run, payload, lines, sample_position, 'all', receipt['passes'], receipt.get('manual_points'),
                        search_points=receipt.get('lines_search_points'), confirm_crossings=True)
    positions = evidence['positions']
    reference = _preview(service, db, run, payload, lines, sample_position, 'reference', 1,
                         search_points=receipt.get('reference_search_points'))
    if (receipt['lines_source_key'] != evidence['source_key']
        or receipt['reference_source_key'] != reference['source_key']):
        raise AnalysisError('analysis_measurement_calibration_stale', '校线结果与当前样品或方法不符，请重新校线')
    for row in [*reference['positions'], *positions]:
        if row['found'] and row.get('issue'):
            delta = abs(row['measured_wavelength_nm'] - row['theoretical_wavelength_nm'])
            code = ('analysis_measurement_wavelength_outside_tolerance' if delta > MAX_ACTUAL_WAVELENGTH_OFFSET_NM
                    else 'analysis_measurement_line_conflict' if row.get('confirmation_required')
                    else 'analysis_measurement_peak_missing')
            raise AnalysisError(code, f"{row['element']} {row['theoretical_wavelength_nm']:.4f} 的{row['issue']}",
                                details={'line_id': row['line_id'], 'offset_nm': delta})
    if not evidence['save_allowed'] or not reference['measurement_ready']:
        raise AnalysisError('analysis_measurement_peak_missing', '存在未找到有效峰的谱线，请校正后再开始测量',
                            details={'line_ids': [row['line_id'] for row in positions if not row['found']]})
    if not evidence['measurement_ready']:
        raise AnalysisError('analysis_measurement_calibration_unstable', '谱线仍有偏移，请再次校正谱线（F6）')
    sample_ids = [row[0] for row in db.execute('SELECT acquisition_sample_id FROM analysis_run_samples WHERE run_id=?', (run['id'],))]
    legacy_layouts = AcquisitionService.analysis_legacy_layouts(db, sample_ids)
    if legacy_layouts:
        locator = service.methods.bind_geometry(db, payload['conditions'])
        for layout in legacy_layouts:
            service.inputs.check_legacy_layout(locator, layout, lines, drift)
        manual = receipt.get('manual_points') or {}
        manual_waves = {str(row['line_id']): row['measured_wavelength_nm']
                        for row in positions if str(row['line_id']) in manual}
        service.inputs.check_legacy_line_drift(locator, [
            {**line, 'actual_wavelength_nm': manual_waves[str(line['id'])]} if str(line['id']) in manual_waves else line
            for line in lines
        ], drift)
    anchors = {}
    samples = json.loads(run['input_snapshot_json'])['samples']
    original = {str(line['id']): str(line.get('source_line_id', line['id'])) for line in lines}
    for row in positions:
        identifier = str(row['line_id'])
        anchor = {key: row[key] for key in ('ccd_index', 'measured_point', 'turn_index') if key in row}
        overrides = {str(index): point for index, item in enumerate(samples) if index != sample_position
                     and (point := service.inputs._saved_point(item.get('saved_line_positions', {}), original[identifier],
                         row['ccd_index'], row if 'turn_index' in row else None)) is not None}
        if overrides:
            anchor['saved_capture_points'] = overrides
        anchors[identifier] = anchor
    return {**receipt, 'allow_ccd_drift_um': drift, 'positions': anchors}


def completed_calibration(service, db, run, payload, lines, sample_position):
    """Convert the checked starting positions captured by F9 into a method draft."""
    receipt = json.loads(run['measurement_calibration_json'] or '{}')
    anchors = receipt.get('positions')
    if not anchors:
        preview = _preview(service, db, run, payload, lines, sample_position, 'all')
        source = {'source_key': preview['source_key'], 'mode': 'measured', 'scope': 'all'}
        return preview | {'source_key': _sha(source), 'mode': 'measured', 'scope': 'all'}

    conditions = payload['conditions']
    source = db.execute('SELECT acquisition_sample_id FROM analysis_run_samples WHERE run_id=? AND position=?',
                        (run['id'], receipt['sample_position'])).fetchone()
    locators = {None: service.inputs.sample_geometry(db, source['acquisition_sample_id'],
                                                     service.methods.bind_geometry(db, conditions))}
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
