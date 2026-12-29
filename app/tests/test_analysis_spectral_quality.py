"""Sample spectral diagnostics belong to analysis, independently of the chosen peak."""

import json
from dataclasses import replace

import pytest

from backend.db import Database, utc_now
from backend.modules.acquisition import AcquisitionService
from backend.modules.acquisition import service as acquisition
from backend.modules.analysis import AnalysisService
from backend.modules.methods import MethodService
from tests.test_methods import method_client
from tests.test_s16_analysis import _finish, _seed, operator_calibration
from tests.test_sample_turn_integration import finish_repeat, seed


def _warnings(run):
    return [message for message in run['messages'] if message['level'] == 'warning']


@pytest.mark.parametrize('point, label', [(999, '-44'), (1102, '+59')])
def test_notice_uses_the_display_precision_of_the_method_position(point, label):
    from backend.modules.analysis.measurement_log import spectral_notice

    line = {'element': 'Fe', 'wavelength_nm': 326.5599, 'line_type': 'positioning'}
    observation = {'expected_peak_position': 1043.0039, 'peak_position': point, 'detected': ['peak_shift']}
    message, details = spectral_notice(line, observation, 5, 0)
    assert f'预期点位 1044.0，实测 {point + 1}，偏移 {label} 点' in message
    assert details['observed_shift_points'] == pytest.approx(point - 1043.0039)


@pytest.mark.parametrize('monitor', [False, True])
def test_analysis_reports_drift_against_method_after_calibration_without_changing_result(method_client, monkeypatch, monitor):
    client, runtime, headers = method_client
    # A weak local ripple lets F6 converge two points away. The main peak
    # is 44 points away, outside the nine-point positioning scan.
    version, samples = _seed(runtime.database, copper_only=True, sample_names=('A7',),
                             detector_overrides={0: {601: 10, 602: 12, 603: 10, 556: 900}})
    assert client.patch('/api/v1/settings', headers=headers, json={'analysis': {'log_analysis': False}}).is_success

    def measure():
        draft = client.post('/api/v1/analyses/runs', headers=headers, json={
            'name': '偏移复核', 'method_version_id': version, 'acquisition_sample_ids': samples,
        }).json()
        url = f"/api/v1/analyses/runs/{draft['id']}"
        calibration = operator_calibration(client, url, headers)
        started = client.post(url + '/start', headers=headers, json={'calibration': calibration}).json()
        assert started['status'] == 'running' and not _warnings(started)
        result = started
        for _ in range(4 if monitor else 3):
            options = {'monitor': monitor}
            if result.get('checkpoint'):
                assert monitor and result['status'] == 'paused'
                options['observed_checkpoint_id'] = result['checkpoint']['id']
            result = client.post(url + '/step', headers=headers, json=options).json()
        assert result['status'] == 'completed'
        assert _warnings(client.get(url, headers=headers).json()) == _warnings(result)
        return result

    run = measure()
    notice, = _warnings(run)
    assert notice['code'] == 'analysis.spectral_quality_warning'
    assert '定位峰位偏移' in notice['message'] and 'CCD1' in notice['message']
    details = notice['details']
    assert (details['sample_name'], details['repeat'], details['line_id']) == ('A7', 1, 'AL')
    assert details['expected_point'] == pytest.approx(601) and details['point'] == 557
    assert details['observed_shift_points'] == -44 and '偏移 -44 点' in notice['message']
    assert details['selected_point'] == 603 and '测量采用点位 603' in notice['message']
    assert details['detected'] == ['peak_shift']
    alignment = run['line_results'][1]
    assert alignment['peak_position'] == 602 and alignment['intermediates']['position_source'] == 'calibration'
    assert not any(m['code'].startswith('analysis.measurement.') for m in run['messages'])
    monkeypatch.setattr(AcquisitionService, 'spectral_quality', staticmethod(lambda *args, **kwargs: None))
    control = measure()
    assert not _warnings(control)
    assert control['result_sha256'] == run['result_sha256']
    assert [line['result_sha256'] for line in control['line_results']] == [
        line['result_sha256'] for line in run['line_results']]


def test_legacy_reference_warning_combines_spectral_notice_only_on_committed_checkpoint(tmp_path):
    database = Database(tmp_path / 'legacy-shift.sqlite3')
    version, samples = _seed(database, copper_only=True, calculation_profile='legacy_2_0_2',
                             detector_overrides={0: {501: 10, 502: 10, 503: 10, 456: 1700}})
    service = AnalysisService(database, methods=MethodService(database))
    draft = service.create_run({'method_version_id': version, 'acquisition_sample_ids': samples[:1], 'slow_mode': True})
    service.start(draft['id'])
    pending = service.step(draft['id'])
    assert pending['status'] == 'paused' and not _warnings(pending)
    saved = service.intervene(draft['id'], 'accept', 504, '复核基线')
    notice, = _warnings(saved)
    assert notice['code'] == 'analysis.reference_shift_warning'
    assert notice['details']['offset_points'] == 4
    assert notice['details']['detected'] == ['baseline_shift'] and notice['details']['point'] == 457
    assert '实测 457' in notice['message'] and '测量采用点位 505' in notice['message']
    assert saved['line_results'][0]['peak_position'] == 504


def test_failed_calibration_has_read_only_diagnostics_without_changing_f9_receipt(method_client, monkeypatch):
    client, runtime, headers = method_client
    version, samples = _seed(runtime.database, copper_only=True, detector_overrides={
        0: {**dict.fromkeys(range(490, 511), 0), 456: 1200},
        1: {**dict.fromkeys(range(890, 911), 0), 884: 800, 601: 10, 602: 12, 603: 10, 556: 900},
    })
    run = runtime.analysis_service().create_run({'method_version_id': version, 'acquisition_sample_ids': samples})
    url = f"/api/v1/analyses/runs/{run['id']}"

    def preview(sample, scope, centers):
        response = client.post(f'{url}/spectra/{sample}/calibration/preview', headers=headers,
                               params={'scope': scope, 'measurement_passes': 1}, json={'search_points': centers})
        assert response.is_success, response.text
        return response.json()

    blocked = preview(0, 'reference', {'reference-baseline': 500})
    assert not blocked['measurement_ready'] and '基线位置漂移' in blocked['spectral_notices'][0]
    fixed = preview(0, 'reference', {'reference-baseline': 456})
    assert fixed['measurement_ready'] and not fixed.get('spectral_notices')
    reference = {'reference-baseline': 502}
    anchor = preview(1, 'reference', reference)
    assert anchor['measurement_ready'] and not anchor.get('spectral_notices')

    centers = {**reference, 'AL': 602, 'A-none': 902}
    failed = preview(1, 'all', centers)
    assert not failed['measurement_ready']
    assert [row['line_id'] for row in failed['positions'] if row.get('issue')] == ['A-none']
    assert '定位峰位偏移' in failed['spectral_notices'][0] and '实测 557' in failed['spectral_notices'][0]
    with monkeypatch.context() as patch:
        patch.setattr(AcquisitionService, 'spectral_quality', staticmethod(lambda *args, **kwargs: None))
        control = preview(1, 'all', centers)
        assert failed['source_key'] == control['source_key'] and failed['positions'] == control['positions']
    receipt = {'sample_position': 1, 'passes': 1, 'reference_search_points': reference,
               'reference_source_key': anchor['source_key'], 'lines_search_points': centers,
               'lines_source_key': failed['source_key']}
    rejected = client.post(url + '/start', headers=headers, json={'calibration': receipt})
    assert rejected.json()['detail']['code'] == 'analysis_measurement_peak_missing'
    centers['A-none'] = 884
    corrected = preview(1, 'all', centers)
    assert corrected['measurement_ready'] and not corrected.get('spectral_notices')
    receipt['lines_source_key'] = corrected['source_key']
    started = client.post(url + '/start', headers=headers, json={'calibration': receipt}).json()
    assert started['status'] == 'running' and not _warnings(started)
    for _ in range(6):
        result = client.post(url + '/step', headers=headers).json()
    assert result['status'] == 'completed'
    assert [m['details']['detected'] for m in _warnings(result)] == [['peak_shift'], ['baseline_shift']]


@pytest.mark.parametrize('intensity,issue', [(3, 'baseline_low'), (1200, None), (61000, 'baseline_high')])
def test_quality_uses_confirmed_turn_and_raw_counts_not_normalized_rate(tmp_path, monkeypatch, intensity, issue):
    database, method_id = seed(tmp_path)
    # The same CCD measures the positioning line at 17° and the baseline at 4°.
    # Count values must survive the 0.01 s exposure used for this sample.
    def signal(event, *, phase, **_):
        points = [1] * 2048
        if phase == 'burn':
            peaks = {500: 1200, 556: 900} if event.details['seed'] == 0 else {500: intensity, 600: 800}
            for point, value in peaks.items():
                points[point] = value
        return replace(event, ccds=[{'ccd_index': 0, 'points': points}])

    monkeypatch.setattr(acquisition, '_seeded_acquisition_event', signal)
    capture = AcquisitionService(database)
    task = capture.create_task({'method_id': method_id, 'method_version': 2, 'repeat_count': 1,
                                'anomaly_policy': 'stop', 'retry_limit': 1})
    done = finish_repeat(capture, task['id'])
    assert done['status'] == 'completed'
    service = AnalysisService(database, methods=MethodService(database))
    run = _finish(service, service.create_run({
        'acquisition_sample_ids': [done['samples'][0]['id']], 'sample_names': ['T3']}))
    assert run['status'] == 'completed'
    findings = [message['details'] for message in _warnings(run)]
    assert [(row['angle_deg'], row['detected']) for row in findings] == (
        [(4, [issue]), (17, ['peak_shift'])] if issue else [(17, ['peak_shift'])])
    assert findings[-1]['point'] == 557 and findings[-1]['interval'] == [1, 2]
    if issue:
        assert findings[0]['intensity'] == intensity


def test_analysis_uses_each_lines_exposure_and_the_original_task_limits(tmp_path, monkeypatch):
    database, method_id = seed(tmp_path, multiple=False)
    with database.write() as db:
        payload = json.loads(db.execute('SELECT payload_json FROM method_versions WHERE method_id=? AND version=2',
                                        (method_id,)).fetchone()[0])
        conditions = payload['conditions']
        conditions.update(frame_count=4, exposure_mode='line_interval', legacy_exposure_interval=[1, 2])
        conditions['angle_exposures'][0].update(storage_mode='full_interval', end_frame=4)
        positioning = next(line for line in payload['lines'] if line['line_type'] == 'positioning')
        positioning.update(exposure_start_frame=3, exposure_end_frame=4)
        db.execute("INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at)"
                   " VALUES (?,3,'published',?,'[]',?)", (method_id, json.dumps(payload), utc_now()))

    def signal(event, *, phase, frame_index, **_):
        points = [1] * 2048
        if phase == 'burn':
            if frame_index < 2:
                points[500], points[600] = 600, 950
            else:
                points[500], points[580] = 100, 800
        return replace(event, ccds=[{'ccd_index': 0, 'points': points}])

    monkeypatch.setattr(acquisition, '_seeded_acquisition_event', signal)
    capture = AcquisitionService(database)
    task = capture.create_task({'method_id': method_id, 'method_version': 3, 'repeat_count': 1,
                                'anomaly_policy': 'manual', 'retry_limit': 1,
                                'thresholds': {'baseline_max': 500, 'peak_position_tolerance': 15}})
    done = finish_repeat(capture, task['id'])
    assert done['status'] == 'completed'
    analysis = AnalysisService(database, methods=MethodService(database))
    run = _finish(analysis, analysis.create_run({
        'acquisition_sample_ids': [done['samples'][0]['id']], 'sample_names': ['X4']}))
    assert run['status'] == 'completed'
    # A four-frame average would miss both anomalies, as would the default limits.
    assert [(m['details']['detected'], m['details']['interval'], m['details']['point'], m['details']['intensity'])
            for m in _warnings(run)] == [(['baseline_high'], [1, 2], 501, 600), (['peak_shift'], [3, 4], 581, 800)]


if __name__ == '__main__':
    # Browser fixture. The first sample cannot calibrate its reference. The
    # second can calibrate and still has a shifted positioning line to review.
    import sys
    from pathlib import Path
    from backend.config import AppConfig

    path = AppConfig(data_dir=Path(sys.argv[1])).database_path
    assert not path.exists()
    _seed(Database(path), complete_conditions=True, copper_only=True, sample_names=('QA01', 'QA02'),
          detector_overrides={0: {**dict.fromkeys(range(490, 511), 0), 456: 1200},
                              1: {601: 10, 602: 12, 603: 10, 556: 900}})
