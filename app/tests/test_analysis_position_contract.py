"""Calibration, saved search centers and angle boundaries on disposable spectra."""

import hashlib
import json
import struct

import pytest

from backend.config import AppConfig
from backend.db import Database
from backend.modules.acquisition.observations import CaptureObservation
from backend.modules.analysis import AnalysisError
from backend.runtime import Runtime
from tests.test_methods import method_client
from tests.test_s16_analysis import _seed, operator_calibration
from tests.test_sample_current_context import client_state
from tests.test_sample_turn_integration import finish_repeat, seed


CU = 'A-none'
REF = 'reference-baseline'


def test_partial_evaporation_is_observable_but_cannot_substitute_for_another_angle(client_state):
    client, runtime, headers, call, method = client_state
    profile = call('/devices/profiles')[0]
    assert profile['transport'] == 'simulator'
    call('/devices/current', {'profile_id': profile['id']}, 'PUT')
    url = f"/methods/{method['id']}"
    lines = call(url)['version']['lines']
    turns = [dict(angle_deg=angle, storage_mode='averaged', start_frame=1, end_frame=2, ccd_indices=[0],
                  dispersion_calibration_id='default', line_ids=[line['id']])
             for angle, line in zip([17, 4], lines, strict=True)]
    call(url + '/save', {'conditions': {'angle_exposures': turns}})
    session = call('/acquisitions/evaporation-sessions', {'name': '分角观察', 'frame_count': 2, 'dark_frame_count': 0})
    acq, analysis = runtime.acquisition_service(), runtime.analysis_service()
    task = session['capture_turns'][0]
    path = f"/acquisitions/tasks/{task['id']}"
    call(path + '/start?band_name=Q1', {})
    for _ in range(12):
        finished = call(path + '/step?single_repeat=true', {})
        if finished['status'] == 'completed':
            break
    assert [turn['status'] for turn in finished['capture_turns']] == ['completed', 'draft']
    sample = finished['samples'][0]['id']
    snapshot = acq.spectrum_snapshot(sample)
    assert snapshot['capture_turn']['angle_deg'] == 17
    assert [row['id'] for row in snapshot['capture_turn']['lines']] == [lines[0]['id']]
    assert sample not in {row['id'] for row in analysis.options()['samples']}
    with pytest.raises(AnalysisError) as missing:
        analysis.create_run({'acquisition_sample_ids': [sample]})
    assert missing.value.code == 'analysis_sample_turn_incomplete'


def test_selected_sample_calibration_wins_and_other_samples_search_from_their_saved_centers(method_client):
    client, runtime, headers = method_client
    database = runtime.database
    version, ids = _seed(database, complete_conditions=True)
    acq, analysis = runtime.acquisition_service(), runtime.analysis_service()

    def save(new, old):
        with database.write() as db:
            for sample in ids:
                task = db.execute('SELECT task_id FROM acquisition_samples WHERE id=?', (sample,)).fetchone()[0]
                CaptureObservation(acq, db, task, 0).save_positions(0, new, old, None)

    centers = {REF: 502, 'AL': 602, CU: 901}
    save(centers, {})
    preview = analysis.concentration_preview(version, sample_id=ids[1])['rows'][0]
    assert (preview['expected_point_index'], preview['point_index'], preview['peak_found']) == (901, 902, True)
    run = client.post('/api/v1/analyses/runs', headers=headers, json={
        'acquisition_sample_ids': ids, 'method_version_id': version}).raise_for_status().json()
    assert run['input_snapshot']['samples'][1]['saved_line_positions'][CU]['point_index'] == 901
    save({}, centers)
    assert analysis.concentration_preview(version, sample_id=ids[1])['rows'][0]['point_index'] == 902
    url = f"/api/v1/analyses/runs/{run['id']}"
    receipt = operator_calibration(client, url, headers)
    # A fine adjustment before F9 is still a center, unlike a slow-mode accept.
    receipt['manual_points'] = {CU: 899}
    rejected = client.post(url + '/spectra/0/calibration', headers=headers, json={'mode': 'measured', 'scope': 'all'})
    assert rejected.status_code == 409 and rejected.json()['detail']['code'] == 'analysis_calibration_positions_required'
    assert runtime.methods_service().get(run['method_id'])['latest_version'] == run['method_version']
    started = client.post(url + '/start', headers=headers, json={'calibration': receipt}).raise_for_status().json()
    anchor = started['measurement_calibration']['positions'][CU]
    assert anchor['measured_point'] == 899 and anchor['saved_capture_points'] == {'1': 901}
    while started['status'] == 'running':
        started = analysis.step(run['id'])
    assert started['status'] == 'completed'
    rows = [row for row in started['line_results'] if row['line_id'] == CU]
    assert [(row['expected_position'], row['peak_position'], row['intermediates']['position_source']) for row in rows] == [
        (899, 902, 'calibration'), (901, 902, 'saved_capture')]
    assert rows[1]['intermediates']['saved_capture_position'] == 901
    assert [row['quantitative_signal'] for row in rows] == pytest.approx([790, 790])


@pytest.mark.parametrize('profile', ['modern_v1', 'legacy_2_0_2'])
def test_inherited_centers_follow_only_the_current_reference_and_positioning_residuals(tmp_path, profile):
    from tests.test_s16_analysis import _finish

    database = Database(tmp_path / 'inherited.sqlite3')
    version, (sample,) = _seed(database, complete_conditions=True, sample_names=('A1',), calculation_profile=profile)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    acq, analysis = runtime.acquisition_service(), runtime.analysis_service()
    with database.write() as db:
        task = db.execute('SELECT task_id FROM acquisition_samples WHERE id=?', (sample,)).fetchone()[0]
        CaptureObservation(acq, db, task, 0).save_positions(0, {REF: 501, 'AL': 600, 'IS': 698, CU: 897}, {}, None)
    # Reference 501→502 moves the positioning center to 601. Its peak at 602
    # contributes just one more point to copper's center. 902 is then in range.
    preview = analysis.concentration_preview(version, sample_id=sample)['rows'][0]
    assert (preview['expected_point_index'], preview['point_index'], preview['peak_found']) == (899, 902, True)
    run = _finish(analysis, analysis.create_run({'acquisition_sample_ids': [sample], 'calculation_profile': profile}))
    results = {row['line_id']: row for row in run['line_results']}
    for line_id, center, peak in [(REF, 501, 502), ('AL', 601, 602), ('IS', 699, 702), (CU, 899, 902)]:
        line = results[line_id]
        assert (line['intermediates']['corrected_expected_position'], line['peak_position']) == (center, peak)
        assert line['intermediates']['search']['found']


@pytest.mark.parametrize('profile', ['modern_v1', 'legacy_2_0_2'])
def test_reference_and_alignment_corrections_are_local_to_the_physical_turn(tmp_path, profile):
    database, method = seed(tmp_path)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    acquisition, analysis = runtime.acquisition_service(), runtime.analysis_service()
    task = acquisition.create_task({'method_id': method, 'method_version': 2, 'repeat_count': 1})
    sample = finish_repeat(acquisition, task['id'])['samples'][0]
    run = analysis.create_run({'acquisition_sample_ids': [sample['id']], 'slow_mode': True,
                               'sample_names': ['Q1'], 'calculation_profile': profile})
    rid = run['id']
    analysis.start(rid)
    for line_id, angle, correction in [(REF, 4, 0), ('AL', 17, 0), ('IS', 4, 4), (CU, 4, 4)]:
        candidate = analysis.step(rid)['checkpoint']['candidate']
        details = candidate['intermediates']
        assert (candidate['line_id'], details['angle_deg']) == (line_id, angle)
        assert details['reference_correction_points'] == correction
        if line_id in {REF, 'AL'}:
            analysis.intervene(rid, 'accept', details['corrected_expected_position'] + 4, '本角移动 4 点')
        else:
            analysis.intervene(rid, 'discard', None, '')


def _copy_row(db, table, **changes):
    """Seed a new record without updating immutable source rows."""
    row = dict(db.execute(f'SELECT * FROM {table} ORDER BY id LIMIT 1').fetchone())
    del row['id']
    row.update(changes)
    return db.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
                      tuple(row.values())).lastrowid


def _spectrum(tmp_path, setup):
    database = Database(tmp_path / 'positions.sqlite3')
    _seed(database, complete_conditions=True, sample_names=('Q1',))
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    with database.write() as db:
        version = db.execute('SELECT * FROM method_versions ORDER BY id LIMIT 1').fetchone()
        payload = json.loads(version['payload_json'])
        geometry = runtime.methods_service().bind_geometry(db, payload['conditions'])
        values = [round(value) for value in struct.unpack('<2048f', db.execute(
            'SELECT mean_blob FROM acquisition_sample_bands LIMIT 1').fetchone()[0])]
        payload['conditions'].update(frame_count=2, angle_exposures=[
            dict(angle_deg=0, start_frame=1, end_frame=2, storage_mode='full_interval')])
        frames = setup(payload, geometry, values) or [values, values]
        method_version = _copy_row(db, 'method_versions', version=2, payload_json=json.dumps(payload))
        task = _copy_row(db, 'acquisition_tasks', method_version=2, method_version_id=method_version,
                         storage_mode='full_interval', burn_frame_count=len(frames))
        mean = struct.pack('<2048f', *(sum(points) / len(frames) for points in zip(*frames)))
        raw = b''.join(struct.pack('<2048H', *frame) for frame in frames)
        digest = hashlib.sha256(mean).hexdigest()
        sample = _copy_row(db, 'acquisition_samples', task_id=task, storage_mode='full_interval', result_sha256=digest)
        _copy_row(db, 'acquisition_sample_bands', sample_id=sample, storage_mode='full_interval', burn_frame_count=len(frames),
                  burn_frames_blob=raw, burn_sha256=hashlib.sha256(raw).hexdigest(), mean_blob=mean, mean_sha256=digest)
    return runtime, sample


@pytest.mark.parametrize('profile', ['modern_v1', 'legacy_2_0_2'])
@pytest.mark.parametrize('first_clipped', [True, False])
def test_historical_internal_saturation_uses_only_the_referenced_exposure(tmp_path, monkeypatch, profile, first_clipped):
    from tests.test_s16_analysis import _finish, _simulate_pre_marker_measurements

    def setup(payload, geometry, values):
        conditions = payload['conditions']
        conditions.update(frame_count=4, exposure_mode='line_interval', calculation_profile=profile)
        conditions['angle_exposures'][0]['end_frame'] = 4
        if profile == 'legacy_2_0_2':
            conditions.update(storage_profile='legacy_specdirect_202', legacy_exposure_mode=True)
        for line in payload['lines']:
            line.update(exposure_start_frame=1, exposure_end_frame=2)
            if line['id'] == CU:
                line.update(internal_standard_mode='line', internal_standard_line_id='IS',
                            exposure_start_frame=3, exposure_end_frame=4)
        clipped = values.copy()
        clipped[698] = 65535
        return [clipped, clipped, values, values] if first_clipped else [values, values, clipped, clipped]

    runtime, sample = _spectrum(tmp_path, setup)
    analysis = runtime.analysis_service()
    with monkeypatch.context() as old:
        _simulate_pre_marker_measurements(old)
        run = _finish(analysis, analysis.create_run({'acquisition_sample_ids': [sample], 'calculation_profile': profile}))
        assert analysis.build_quality(run['id'])['quality']['latest_snapshot']['publishable']
    current = analysis.run(run['id'])
    if profile == 'legacy_2_0_2':
        assert 'IS@3-4' in [row['line_id'] for row in current['line_results']]
    else:
        copper = next(row for row in current['line_results'] if row['line_id'] == CU)
        assert copper['intermediates']['interval_internal_standard']['interval_source'] == 'different_exposure'
    for checked in (current, analysis.build_quality(run['id'])):
        groups = {g['line_id']: g for g in checked['quality']['latest_snapshot']['groups']}
        assert groups[CU]['statistics']['effective_count'] == int(first_clipped)
        assert groups['A-gaussian']['statistics']['effective_count'] == int(not first_clipped)
        assert groups['A-background']['statistics']['effective_count'] == 1


@pytest.mark.parametrize('profile', ['modern_v1', 'legacy_2_0_2'])
def test_same_two_frames_keep_the_reviewed_internal_standard(tmp_path, profile):
    def setup(payload, geometry, values):
        payload['conditions'].update(exposure_mode='line_interval', calculation_profile=profile)
        for line in payload['lines']:
            line.update(exposure_start_frame=1, exposure_end_frame=2)
            if line['id'] == CU:
                line.update(internal_standard_mode='line', internal_standard_line_id='IS')

    runtime, sample = _spectrum(tmp_path, setup)
    service = runtime.analysis_service()
    run = service.create_run({'acquisition_sample_ids': [sample], 'slow_mode': True})
    service.start(run['id'])
    for _ in range(6):
        checkpoint = service.step(run['id'])['checkpoint']
        if checkpoint['line_id'] == CU:
            break
        if checkpoint['line_id'] == 'IS':
            assert checkpoint['automatic_position'] == 702
            service.intervene(run['id'], 'accept', 703, '人工核对本区间内标')
        else:
            service.intervene(run['id'], 'discard', None, '')
    candidate = checkpoint['candidate']
    assert candidate['line_id'] == CU
    internal = candidate['intermediates']['interval_internal_standard']
    assert internal['peak_position'] == 703 and internal['intervention_action'] == 'accept'
    assert candidate['intermediates']['internal_standard_denominator'] == 190
    assert candidate['quantitative_signal'] == pytest.approx(790 / 190)
    assert 'invalid_internal_standard' not in candidate['intermediates']


@pytest.mark.parametrize('profile', ['modern_v1', 'legacy_2_0_2'])
def test_manual_point_and_internal_standard_must_pass_their_own_thresholds(tmp_path, profile):
    def setup(payload, geometry, values):
        payload['conditions'].update(calculation_profile=profile)
        copper = next(line for line in payload['lines'] if line['id'] == CU)
        copper.update(internal_standard_mode='line', internal_standard_line_id='IS')
        values[705] = 50
        values[905] = 100

    runtime, sample = _spectrum(tmp_path, setup)
    service = runtime.analysis_service()
    rid = service.create_run({'acquisition_sample_ids': [sample], 'slow_mode': True})['id']
    run = service.start(rid)
    while run['status'] == 'running':
        checkpoint = service.step(rid)['checkpoint']
        adjusted = {'IS': 705, CU: 905}.get(checkpoint['line_id'])
        run = service.intervene(rid, 'accept' if adjusted else 'discard', adjusted, '复核肩点')
    copper = next(row for row in run['line_results'] if row['line_id'] == CU)
    search = copper['intermediates']['search']
    assert search['automatic_found'] and not search['found'] and search['selected_peak'] == 100
    assert copper['intermediates']['invalid_internal_standard']
    qc = service.build_quality(rid)['quality']['latest_snapshot']
    group = next(group for group in qc['groups'] if group['line_id'] == CU)
    assert not qc['publishable'] and group['statistics']['effective_count'] == 0
    assert group['members'][0]['invalid_peak'] and group['members'][0]['invalid_internal_standard']


@pytest.mark.parametrize('slope, expected', [(False, 898), (True, 906)])
def test_f6_takes_first_window_maximum_even_on_a_plateau_or_slope(tmp_path, slope, expected):
    def setup(payload, geometry, values):
        values[880:1021] = list(range(100, 241)) if slope else [10] * 141
        values[894] = 580  # outside this click's window

    runtime, sample = _spectrum(tmp_path, setup)
    service = runtime.analysis_service()
    run = service.create_run({'acquisition_sample_ids': [sample]})
    preview = service.calibration_preview(run['id'], 0, measurement_passes=64, search_points={REF: 502, CU: 902})
    copper = next(row for row in preview['positions'] if row['line_id'] == CU)
    assert copper['found'] and copper['measured_point'] == expected
    assert copper['offset_points'] == expected - 902 and not preview['measurement_ready']


def test_repeated_f6_cannot_walk_across_a_zero_window_to_another_peak(tmp_path):
    def setup(payload, geometry, values):
        values[880:1021] = [0] * 141
        values[893:896] = [150, 580, 150]

    runtime, sample = _spectrum(tmp_path, setup)
    service = runtime.analysis_service()
    run = service.create_run({'acquisition_sample_ids': [sample]})
    starts = {CU: 902}
    for passes in (1, 2, 3, 64):
        preview = service.calibration_preview(run['id'], 0, measurement_passes=passes, search_points=starts)
        copper = next(row for row in preview['positions'] if row['line_id'] == CU)
        assert not preview['measurement_ready'] and not copper['found'] and copper['measured_point'] == 902
        starts = {row['line_id']: row['measured_point'] for row in preview['positions']}
    reference = service.calibration_preview(run['id'], 0, scope='reference', measurement_passes=1)
    with pytest.raises(AnalysisError) as missing:
        service.start(run['id'], calibration=dict(sample_position=0, passes=64, lines_search_points=starts,
            lines_source_key=preview['source_key'], reference_source_key=reference['source_key']))
    assert missing.value.code == 'analysis_measurement_peak_missing'
    manual = service.calibration_preview(run['id'], 0, measurement_passes=1, search_points={CU: 895, REF: 502})
    assert next(row for row in manual['positions'] if row['line_id'] == CU)['measured_point'] == 894


@pytest.mark.parametrize('peaks, expected', [([510], 510), ([490, 510], 490), ([], None)])
def test_f5_and_f6_include_both_edges_and_keep_first_positive_maximum(tmp_path, peaks, expected):
    def setup(payload, geometry, values):
        payload['conditions']['calculation_profile'] = 'legacy_2_0_2'
        values[490:511] = [0] * 21
        for index in peaks:
            values[index] = 25

    runtime, sample = _spectrum(tmp_path, setup)
    service = runtime.analysis_service()
    rid = service.create_run({'acquisition_sample_ids': [sample]})['id']
    f5 = service.calibration_preview(rid, 0, scope='reference', measurement_passes=1, search_points={REF: 500})
    row, = f5['positions']
    assert row['measured_point'] == (expected if expected is not None else 500)
    assert row['found'] == f5['measurement_ready'] == (expected is not None)
    f6 = service.calibration_preview(rid, 0, measurement_passes=1, search_points={REF: 500})
    ref = next(line for line in f6['positions'] if line['line_id'] == REF)
    assert (ref['found'], ref['measured_point']) == (row['found'], row['measured_point'])
    service.start(rid)
    measured = service.step(rid)['line_results'][0]
    assert (measured['intermediates']['search']['found'], measured['peak_position']) == (row['found'], row['measured_point'])


def test_saved_reference_offset_is_applied_once_before_f5_and_f6(tmp_path):
    def setup(payload, geometry, values):
        payload['conditions'].update(calculation_profile='legacy_2_0_2', storage_profile='legacy_specdirect_202',
                                      actual_reference_wavelength_nm=geometry.wavelength_at(0, 508))
        next(line for line in payload['lines'] if line['id'] == REF)['actual_wavelength_nm'] = geometry.wavelength_at(0, 508)
        values[:] = [10] * 6 + values[:-6]
        values[899:902] = [80, 350, 80]

    runtime, sample = _spectrum(tmp_path, setup)
    service, acquisition = runtime.analysis_service(), runtime.acquisition_service()
    run = service.create_run({'acquisition_sample_ids': [sample]})
    spectrum = service.spectrum(run['id'], 0, acquisition)
    centers = {line['id']: round(line['point']) for line in spectrum['lines']}
    assert centers[REF] == 508 and centers[CU] == 908
    reference = service.calibration_preview(run['id'], 0, scope='reference', search_points={REF: 508})
    assert reference['positions'][0]['offset_points'] == 0
    corrected = service.calibration_preview(run['id'], 0, measurement_passes=1, search_points=centers)
    assert corrected['measurement_ready']
    assert next(row for row in corrected['positions'] if row['line_id'] == CU)['measured_point'] == 908


@pytest.mark.parametrize('profile', ['modern_v1', 'legacy_2_0_2'])
def test_stable_position_beyond_method_tolerance_is_never_ready(tmp_path, profile):
    def setup(payload, geometry, values):
        payload['conditions']['calculation_profile'] = profile
        values[979:982] = [230, 800, 230]

    runtime, sample = _spectrum(tmp_path, setup)
    service = runtime.analysis_service()
    rid = service.create_run({'acquisition_sample_ids': [sample]})['id']
    reference = service.calibration_preview(rid, 0, scope='reference', measurement_passes=1)
    centers = {CU: 980, REF: 502}
    for _ in range(2):
        preview = service.calibration_preview(rid, 0, measurement_passes=1, search_points=centers)
        assert not preview['measurement_ready']
        centers = {row['line_id']: row['measured_point'] for row in preview['positions']}
    copper = next(row for row in preview['positions'] if row['line_id'] == CU)
    assert copper['offset_points'] == 0 and '0.3 nm' in copper['issue']
    with pytest.raises(AnalysisError) as rejected:
        service.start(rid, calibration=dict(sample_position=0, passes=1, lines_search_points=centers,
            lines_source_key=preview['source_key'], reference_source_key=reference['source_key']))
    assert rejected.value.code == 'analysis_measurement_wavelength_outside_tolerance'


@pytest.mark.parametrize('height', [80, 800])
def test_crossing_another_known_line_requires_exact_confirmation_of_an_eligible_peak(tmp_path, height):
    def setup(payload, geometry, values):
        marker = next(line for line in payload['lines'] if line['id'] == 'AL')
        marker.update(wavelength_nm=geometry.wavelength_at(0, 910), actual_wavelength_nm=geometry.wavelength_at(0, 910))
        values[909:912] = [100, 700, 100]
        values[919:922] = [20, height, 20]

    runtime, sample = _spectrum(tmp_path, setup)
    service = runtime.analysis_service()
    rid = service.create_run({'acquisition_sample_ids': [sample]})['id']
    f5 = service.calibration_preview(rid, 0, scope='reference', measurement_passes=1)
    centers = {REF: 502, 'AL': 910, 'IS': 702, CU: 920, 'A-background': 1102, 'A-gaussian': 1302}
    f6 = service.calibration_preview(rid, 0, measurement_passes=1, search_points=centers)
    candidate = next(row for row in f6['positions'] if row['line_id'] == CU)
    assert candidate['measured_point'] == 920 and not f6['measurement_ready']
    receipt = dict(sample_position=0, passes=1, lines_search_points=centers,
                   lines_source_key=f6['source_key'], reference_source_key=f5['source_key'])
    if height == 80:
        assert '阈值' in candidate['issue'] and not candidate.get('confirmation_required')
        with pytest.raises(AnalysisError) as rejected:
            service.start(rid, calibration={**receipt, 'manual_points': {CU: 920}})
        assert rejected.value.code == 'analysis_measurement_peak_missing'
        return
    assert candidate['confirmation_required'] and 'Mn' in candidate['issue']
    for incorrect in ({}, {CU: 919}):
        with pytest.raises(AnalysisError) as rejected:
            service.start(rid, calibration={**receipt, 'manual_points': incorrect})
        assert rejected.value.code == 'analysis_measurement_line_conflict'
    with pytest.raises(AnalysisError) as stale:
        service.start(rid, calibration={**receipt, 'manual_points': {CU: 920}, 'lines_source_key': '0' * 64})
    assert stale.value.code == 'analysis_measurement_calibration_stale'
    started = service.start(rid, calibration={**receipt, 'manual_points': {CU: 920}})
    assert started['measurement_calibration']['positions'][CU]['measured_point'] == 920
