"""Physical sample plans, per-repeat completion and immutable angle-specific data."""
import copy
import csv
import hashlib
import json
from pathlib import Path
import runpy
import sqlite3
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.db import Database, utc_now
from backend.config import AppConfig
from backend.modules.acquisition import AcquisitionService, AcquisitionError
from backend.modules.analysis import AnalysisService
from backend.modules.methods import MethodService
from backend.modules.devices import AcqSimulatorAdapter, DeviceError, confirm_simulated_turn
from backend.runtime import Runtime


def seed(tmp_path, *, multiple=True, mapping=True):
    database = Database(tmp_path / 'sample-turns.sqlite3')
    method_id, _ = runpy.run_path(str(Path(__file__).with_name('test_s16_analysis.py')))['_seed'](database, complete_conditions=True)
    with database.write() as db:
        version = db.execute('SELECT * FROM method_versions WHERE method_id=?', (method_id,)).fetchone()
        payload = json.loads(version['payload_json'])
        conditions = payload['conditions']
        conditions.update(pre_excitation_seconds=0, frame_count=2, dark_frame_count=1, exposure_mode='simple_mean',
                          sampling_period_seconds=.01, sample_repeats=2)
        # All lines share CCD0 at two different physical grating positions.
        lines = payload['lines']
        ids = [str(line['id']) for line in lines if line.get('line_type') != 'baseline']
        assert len(ids) >= 2
        turns = [dict(angle_deg=17, storage_mode='full_interval', start_frame=1, end_frame=2),
                 dict(angle_deg=4, storage_mode='averaged', start_frame=1, end_frame=2)] if multiple else [
                 dict(angle_deg=17, storage_mode='averaged', start_frame=1, end_frame=2)]
        if multiple and mapping:
            for turn, names in zip(turns, [ids[:1], ['reference-baseline', *ids[1:]]]):
                turn.update(ccd_indices=[0], dispersion_calibration_id=conditions['dispersion_calibration_id'], line_ids=names)
        conditions['angle_exposures'] = turns
        for line in lines:
            line['peak_mode'] = 'max_single_point'
            line['peak_width_points'] = 1
            line['critical_band'] = str(line['id']) == ids[0]
            line['priority'] = 7 if line['critical_band'] else 100
        db.execute("INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at) VALUES (?,2,'published',?,'[]',?)",
                   (method_id, json.dumps(payload), utc_now()))
        db.execute('UPDATE methods SET current_version=2 WHERE id=?', (method_id,))
    return database, method_id


def finish_repeat(service, task_id):
    current = service.start(task_id)
    for _ in range(40):
        if current['status'] in {'between_repeats', 'completed', 'failed', 'stopped'}:
            return current
        current = service.step(task_id, single_repeat=True)
    raise AssertionError('repeat did not finish')


@pytest.mark.parametrize('policy,retries', [('stop', 1), ('manual', 0), ('warn', 3)])
def test_resume_preserves_old_spectral_evidence_but_never_repeats_the_exposure(tmp_path, monkeypatch, policy, retries):
    from backend.modules.acquisition import monitoring
    from backend.modules.acquisition.monitoring_repository import get_monitoring_state, save_monitoring_state

    database, method = seed(tmp_path, multiple=False)
    service = AcquisitionService(database)
    task = service.create_task(dict(method_id=method, method_version=2, repeat_count=1,
                                    anomaly_policy=policy, retry_limit=retries))
    task_id = task['id']
    monkeypatch.setattr(monitoring, '_window_peak', lambda *_: pytest.fail('摄谱不应执行光谱质量寻峰'))
    service.start(task_id)
    first = service.step(task_id)
    assert first['burn_frames_captured'] == 1
    service.pause(task_id)
    # Simulate a task paused after an earlier version had observed a valid frame.
    kinds = ['peak_shift', 'baseline_shift', 'baseline_high', 'baseline_low']
    with database.write() as db:
        state = get_monitoring_state(db, task_id)
        state.update(status='alert', attempt_anomalies=kinds, last_anomalies=kinds, last_summary='历史峰位异常',
                     observation={'detected': kinds, 'correction_offset': 44})
        save_monitoring_state(db, task_id, state)
        db.execute("INSERT INTO acquisition_messages(task_id,level,code,message,details_json,created_at) "
                   "VALUES (?, 'warning','monitoring.anomaly','历史峰位异常','{}',?)", (task_id, utc_now()))
    assert service.get_task(task_id)['monitoring']['state']['last_anomalies'] == kinds
    service.resume(task_id)
    assert service.step(task_id)['status'] == 'dark'
    result = service.step(task_id)
    assert result['status'] == 'completed' and result['completed_repeats'] == 1
    assert [m['message'] for m in result['messages'] if m['level'] == 'warning'] == ['采集已暂停', '历史峰位异常']
    decision, = result['monitoring']['decisions']
    assert decision['decision'] == 'accept' and decision['attempt'] == 0
    assert not decision['anomaly_kinds'] and decision['correction_offset'] is None
    assert result['monitoring']['state']['last_summary'] is None
    assert len(service.frames(task_id, evidence=True)) == 3


def test_intensity_csv_exports_complete_samples_and_distinguishes_turns(tmp_path):
    from backend.main import create_app

    database, method = seed(tmp_path)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    acquisition = runtime.acquisition_service()
    tasks = [acquisition.create_task({'ccd_indices': [0], 'burn_frame_count': 2, 'dark_frame_count': 0,
                                      'pre_excitation_seconds': 0, 'sampling_period_seconds': .01,
                                      'sample_kind': kind}) for kind in ('test', 'preheat')]
    ordinary, empty, turned = [finish_repeat(acquisition, task['id'])['samples'][0] for task in (
        *tasks, acquisition.create_task({'method_id': method, 'method_version': 2, 'repeat_count': 1}),
    )]
    sample_id = lambda sample: f"sample:{sample['id']}"
    ordinary_id, empty_id, turned_id = map(sample_id, (ordinary, empty, turned))
    output = tmp_path / 'intensity'
    standard_columns = ['source_id', 'source_sha256', 'measure_time', 'ccd', 'frame_index', 'point_index', 'value']
    receipts = []
    with TestClient(create_app(runtime=runtime)) as client:
        credentials = {'username': 'operator', 'password': 'correct-horse'}
        assert client.post('/api/v1/auth/bootstrap', json=credentials).status_code == 201
        token = client.post('/api/v1/auth/login', json=credentials).json()['access_token']
        client.headers['Authorization'] = f'Bearer {token}'

        def export(records, *, kind='processed_intensity', filename='intensity', strategy='suffix'):
            return client.post('/api/v1/postprocessing/exports', json={
                'record_ids': records, 'kind': kind, 'format': 'csv', 'output_directory': str(output),
                'filename': filename, 'same_name_strategy': strategy,
            })

        def saved_csv(response):
            assert response.status_code == 200, response.text
            receipt = response.json()
            receipts.append(receipt)
            path = Path(receipt['path'])
            assert hashlib.sha256(path.read_bytes()).hexdigest() == receipt['content_sha256']
            with path.open(encoding='utf-8-sig', newline='') as stream:
                header, *rows = csv.reader(stream)
            assert receipt['report']['row_count'] == len(rows)
            assert receipt['report']['column_count'] == len(header)
            return header, rows

        ordinary_expected = [[ordinary_id, ordinary['result_sha256'], '', '0', 'mean', str(i), str(point)]
                             for i, point in enumerate(acquisition.band(ordinary['id'], include_points=True)[0]['mean_points'])]
        turned_expected = [[turned_id, turned['result_sha256'], '', '0', 'mean', str(i), str(point), str(band['angle_deg'])]
                           for band in acquisition.band(turned['id'], include_points=True)
                           for i, point in enumerate(band['mean_points'])]
        assert len(ordinary_expected) == 2048
        assert len(turned_expected) == 4096
        assert [row[-1] for row in turned_expected[::2048]] == ['17.0', '4.0']
        assert [row[6] for row in turned_expected[:2048]] != [row[6] for row in turned_expected[2048:]]
        angled_columns = standard_columns + ['angle_deg']
        assert saved_csv(export([ordinary_id])) == (standard_columns, ordinary_expected)
        assert saved_csv(export([turned_id])) == (angled_columns, turned_expected)
        assert saved_csv(export([ordinary_id, turned_id])) == (
            angled_columns, [row + [''] for row in ordinary_expected] + turned_expected,
        )

        header, rows = saved_csv(export([ordinary_id, turned_id], kind='raw_intensity'))
        assert header == angled_columns
        assert len(rows) == 12288
        assert {tuple(row[i] for i in (0, 3, 4, 7)) for row in rows} == {
            (ordinary_id, '0', frame, '') for frame in ('0', '1')
        } | {(turned_id, '0', frame, angle) for frame in ('0', '1') for angle in ('17.0', '4.0')}
        by_position = {(row[7], row[4], row[5]): int(row[6]) for row in rows if row[0] == turned_id}
        for frame in acquisition.spectrum_snapshot(turned['id'], include_frames=True)['frames']:
            if frame['phase'] == 'burn':
                assert [by_position[str(float(frame['angle_deg'])), str(frame['frame_index']), str(i)]
                        for i in range(2048)] == frame['points']

        original = output / 'intensity.csv'
        before = {path.name: path.read_bytes() for path in output.iterdir()}
        missing = export([ordinary_id, empty_id], strategy='overwrite')
        assert missing.status_code == 422, missing.text
        assert missing.json()['detail']['code'] == 'postprocessing_export_empty'
        assert missing.json()['detail']['details']['source_id'] == empty_id
        with database.write() as db:
            db.execute('DROP TRIGGER acquisition_turn_bands_no_delete')
            db.execute('DELETE FROM acquisition_turn_bands WHERE sample_id=? AND turn_index=1', (turned['id'],))
        corrupt = export([ordinary_id, turned_id], strategy='overwrite')
        assert corrupt.status_code == 409, corrupt.text
        assert corrupt.json()['detail']['code'] == 'postprocessing_mean_integrity_failed'
        assert corrupt.json()['detail']['details']['source_id'] == turned_id
        assert original.is_file()
        assert {path.name: path.read_bytes() for path in output.iterdir()} == before

    with database.read() as db:
        assert db.execute('SELECT count(*) FROM postprocessing_exports').fetchone()[0] == len(receipts)
        audit = [json.loads(row['details_json']) for row in db.execute(
            "SELECT details_json FROM audit_events WHERE action='postprocessing.export' ORDER BY id"
        )]
    assert [(item['export_id'], item['sha256'], item['row_count']) for item in audit] == [
        (receipt['id'], receipt['content_sha256'], receipt['report']['row_count']) for receipt in receipts
    ]


def test_sample_angle_controls_keep_a_partial_repeat_unpublished(tmp_path):
    database, method = seed(tmp_path)
    service = AcquisitionService(database)
    queue = service.sample_queues.create('manual-turns', [{'pre_name': 'A002', 'repeats': 1}], None)
    task = service.create_task(dict(method_id=method, method_version=2, queue_id=queue['id'], queue_item_id=queue['items'][0]['id']))
    task_id = task['id']
    with pytest.raises(AcquisitionError, match='当前待采'):
        service.start(task_id, turn_index=1, single_turn=True)
    warmup = service.preheat(task_id, turn_index=1)
    assert warmup['capture_turn']['angle_deg'] == 4
    service.stop(warmup['id'])
    assert service.get_task(task_id)['status'] == 'draft'
    assert service.get_task(task_id)['samples'] == []

    current = service.start(task_id, turn_index=0, single_turn=True)
    for _ in range(8):
        if current['status'] == 'paused':
            break
        current = service.step(task_id, single_repeat=True)
    assert current['turns']['awaiting_turn'] and current['turns']['turn_index'] == 1
    assert current['progress'] == 50 and current['samples'][0]['bands'] == []
    assert not service.sample_queues.get(queue['id'])['items'][0]['spectrum_hash']
    assert task_id not in service._adapters
    assert len(service.frames(task_id, turn_index=0, phase='burn')) == 2
    assert service.frames(task_id, turn_index=1) == []
    with pytest.raises(AcquisitionError, match='下一转角'):
        service.resume(task_id)
    service = AcquisitionService(database)
    current = service.start(task_id, turn_index=1, single_turn=True)
    for _ in range(8):
        if current['status'] == 'completed':
            break
        current = service.step(task_id, single_repeat=True)
    assert current['status'] == 'completed' and current['completed_repeats'] == 1
    assert [band['angle_deg'] for band in current['samples'][0]['bands']] == [17, 4]
    assert service.sample_queues.get(queue['id'])['items'][0]['spectrum_hash'] == current['result_sha256']


def test_sample_turns_complete_whole_plan_then_wait_for_next_repeat(tmp_path, monkeypatch):
    database, method = seed(tmp_path)
    service = AcquisitionService(database)
    queue = service.sample_queues.create('turns', [{'pre_name': 'A001', 'repeats': 2}], None)
    task = service.create_task(dict(method_id=method, method_version=2, queue_id=queue['id'], queue_item_id=queue['items'][0]['id']))
    plan = task['turns']['plan']
    assert plan[0]['angle_deg'] == 17 and plan[0]['key_band'] and plan[0]['priority'] == 7
    assert plan[1]['angle_deg'] == 4 and not plan[1]['key_band']
    positions = []
    original = AcqSimulatorAdapter.position_angle
    def turn(self, angle, correlation_id):
        positions.append(angle)
        return original(self, angle, correlation_id)
    monkeypatch.setattr(AcqSimulatorAdapter, 'position_angle', turn)
    warmup = service.preheat(task['id'])
    service.stop(warmup['id'])
    assert not positions and not warmup.get('turns')
    first = finish_repeat(service, task['id'])
    assert first['status'] == 'between_repeats' and first['completed_repeats'] == 1 and first['progress'] == 50
    assert positions == [17, 4] and len(first['samples']) == 1
    assert not service.sample_queues.get(queue['id'])['items'][0]['spectrum_hash']
    assert service.step(task['id'], single_repeat=True)['status'] == 'between_repeats'
    second = finish_repeat(service, task['id'])
    assert second['status'] == 'completed' and second['completed_repeats'] == 2 and second['progress'] == 100
    assert positions == [17, 4, 17, 4] and len(second['samples']) == 2
    assert service.sample_queues.get(queue['id'])['items'][0]['spectrum_hash'] == second['result_sha256']
    sample = second['samples'][0]
    bands = service.band(sample['id'], include_points=True)
    assert [(b['angle_deg'], b['ccd_index']) for b in bands] == [(17, 0), (4, 0)]
    assert len({b['mean_sha256'] for b in bands}) == 2
    with database.read() as db:
        assert len(db.execute('SELECT * FROM acquisition_turn_frames WHERE accepted=1').fetchall()) == 12
        assert not db.execute('SELECT * FROM acquisition_sample_bands WHERE sample_id=?', (sample['id'],)).fetchall()
        with pytest.raises(AcquisitionError, match='明确'):
            service.interval_band(db, sample['id'], 0)
        for turn in plan:
            location = service.line_location(db, sample['id'], turn['lines'][0]['id'])
            assert location['angle_deg'] == turn['angle_deg']
            assert service.interval_band(db, sample['id'], 0, turn_index=location['turn_index'])['points'] == bands[turn['turn_index']]['mean_points']
    analysis = AnalysisService(database, methods=MethodService(database))
    run = analysis.create_run({'acquisition_sample_ids': [s['id'] for s in second['samples']]})
    result = analysis.start(run['id'])
    for _ in range(40):
        if result['status'] == 'completed': break
        result = analysis.step(run['id'])
    assert result['status'] == 'completed'
    assert {r['intermediates']['angle_deg'] for r in result['line_results']} == {4, 17}
    spectrum = analysis.spectrum(run['id'], 0, service)
    assert [(band['turn_index'], band['ccd_index']) for band in spectrum['bands']] == [(0, 0), (1, 0)]
    from backend.modules.spectrum_viewer import SpectrumViewerService
    viewer = SpectrumViewerService(database)
    views = [viewer.get(f"sample:{sample['id']}", ccd=index, detail='frame', phase='burn', frame=0) for index in (0, 1)]
    assert [view['angle_deg'] for view in views] == [17, 4]
    assert len({view['frame_detail']['ccd']['points'][0]['value'] for view in views}) > 1
    assert all(len(viewer.point_details(f"sample:{sample['id']}", ccd=index, point=500)['rows']) == 3 for index in (0, 1))
    assert {position['angle_deg'] for position in analysis.calibration_preview(run['id'], 0)['positions']} == {4, 17}


def test_missing_mapping_blocks_without_creating_task_and_fixed_angle_has_no_motor(tmp_path, monkeypatch):
    database, method = seed(tmp_path, mapping=False)
    service = AcquisitionService(database)
    before = service.list_tasks()
    with pytest.raises(AcquisitionError) as error:
        service.create_task(dict(method_id=method))
    assert error.value.code == 'sample_turn_mapping_missing'
    assert service.list_tasks() == before


def test_fixed_angle_and_failed_turn_never_fabricate_or_confirm_data(tmp_path, monkeypatch):
    database, method = seed(tmp_path, multiple=False)
    service = AcquisitionService(database)
    monkeypatch.setattr(AcqSimulatorAdapter, 'position_angle', lambda *a, **k: pytest.fail('fixed angle must not move'))
    task = service.create_task(dict(method_id=method, repeat_count=1))
    done = finish_repeat(service, task['id'])
    assert done['status'] == 'completed'
    assert {b['angle_deg'] for b in service.band(done['samples'][0]['id'])} == {17}


def test_stop_and_restart_during_partial_plan_keeps_evidence(tmp_path, monkeypatch):
    database, method = seed(tmp_path)
    service = AcquisitionService(database)
    task = service.create_task(dict(method_id=method, repeat_count=1))
    service.start(task['id'])
    service.step(task['id'], single_repeat=True)
    service.pause(task['id'])
    before = service.frames(task['id'], include_points=True, evidence=True)
    assert before
    service.resume(task['id'])
    stopped = service.stop(task['id'])
    assert stopped['status'] == 'stopped' and stopped['completed_repeats'] == 0
    assert not stopped['samples'][0]['finalized'] and not stopped['samples'][0]['bands']
    assert service.frames(task['id'], include_points=True, evidence=True) == before
    assert not service._adapters


def test_failed_position_closes_adapter_and_keeps_unconfirmed_repeat(tmp_path, monkeypatch):
    database, method = seed(tmp_path)
    service = AcquisitionService(database)
    task = service.create_task(dict(method_id=method, repeat_count=1))
    service.start(task['id'])
    monkeypatch.setattr(AcqSimulatorAdapter, 'position_angle', lambda *a, **k: {'event_type': 'timeout'})
    with pytest.raises(AcquisitionError): service.step(task['id'], single_repeat=True)
    failed = service.get_task(task['id'])
    assert failed['status'] == 'failed' and not failed['samples'][0]['finalized'] and not service._adapters


def test_multiple_critical_priorities_tie_by_shortest_required_line_then_remaining_wavelength(tmp_path):
    database, method = seed(tmp_path)
    with database.write() as db:
        payload = json.loads(db.execute('SELECT payload_json FROM method_versions WHERE method_id=? AND version=2', (method,)).fetchone()[0])
        groups = [['reference-baseline', 'AL'], ['IS'], ['A-none'], ['A-background'], ['A-gaussian']]
        priorities = {'IS': 5, 'A-none': 9, 'A-background': 5}
        for line in payload['lines']:
            line['critical_band'] = line['id'] in priorities
            line['priority'] = priorities.get(line['id'], 100)
        payload['conditions']['angle_exposures'] = [dict(angle_deg=angle, storage_mode='averaged', start_frame=1, end_frame=2,
            ccd_indices=[0], dispersion_calibration_id=payload['conditions']['dispersion_calibration_id'], line_ids=names)
            for angle, names in zip([55, 10, 40, 20, 5], groups)]
        db.execute("INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at) VALUES (?,3,'published',?,'[]',?)",
                   (method, json.dumps(payload), utc_now()))
    service = AcquisitionService(database)
    task = service.create_task(dict(method_id=method, method_version=3, repeat_count=1))
    assert [turn['angle_deg'] for turn in task['turns']['plan']] == [40, 10, 20, 55, 5]
    assert len(task['turns']['plan'][3]['lines']) == 2
    assert task['turns']['plan'][3]['wavelength_nm'] == min(line['wavelength_nm'] for line in payload['lines'] if line['id'] in groups[0])
    before = copy.deepcopy(task['turns']['plan'])
    with database.write() as db:
        payload['conditions']['angle_exposures'].reverse()
        db.execute("INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at) VALUES (?,4,'published',?,'[]',?)",
                   (method, json.dumps(payload), utc_now()))
    assert service.get_task(task['id'])['turns']['plan'] == before


@pytest.mark.parametrize('failure', ['ambiguous', 'calibration', 'serial'])
def test_invalid_association_and_serial_turn_gate_create_no_task(tmp_path, failure):
    database, method = seed(tmp_path)
    service = AcquisitionService(database)
    with database.write() as db:
        payload = json.loads(db.execute('SELECT payload_json FROM method_versions WHERE method_id=? AND version=2', (method,)).fetchone()[0])
        if failure == 'ambiguous':
            for angle in payload['conditions']['angle_exposures']: angle.pop('line_ids')
        elif failure == 'calibration':
            payload['conditions']['angle_exposures'][0]['dispersion_calibration_id'] = 'missing'
        else:
            db.execute("UPDATE device_profiles SET transport='serial',port=8 WHERE id=1")
        db.execute("INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at) VALUES (?,3,'published',?,'[]',?)",
                   (method, json.dumps(payload), utc_now()))
    before = len(service.list_tasks())
    with pytest.raises(AcquisitionError) as error: service.create_task(dict(method_id=method, method_version=3))
    assert error.value.code == {'ambiguous': 'sample_line_turn_ambiguous', 'calibration': 'method_geometry_missing', 'serial': 'hardware_protocol_unavailable'}[failure]
    assert len(service.list_tasks()) == before and not service._adapters


def test_viewer_indexes_turn_bands_in_saved_order_and_excludes_preheat(tmp_path):
    from backend.modules.spectrum_viewer import SpectrumViewerService
    database, method = seed(tmp_path)
    service = AcquisitionService(database)
    task = service.create_task(dict(method_id=method, method_version=2, repeat_count=1))
    sample = finish_repeat(service, task['id'])['samples'][0]
    warmup = service.create_task(dict(ccd_indices=[0], burn_frame_count=2, dark_frame_count=0,
                                      pre_excitation_seconds=0, sampling_period_seconds=.01, sample_kind='preheat'))
    assert finish_repeat(service, warmup['id'])['status'] == 'completed'
    viewer = SpectrumViewerService(database)
    records = viewer.list(kind='sample')
    assert warmup['id'] not in {item['task_id'] for item in records}
    record, = [item for item in records if item['task_id'] == task['id']]
    assert record['id'] == f"sample:{sample['id']}" and record['ccd_count'] == 2
    assert viewer.list(kind='sample', angle_deg=33) == []
    saved = service.band(sample['id'], include_points=True)
    for slot, (angle, mode) in enumerate([(17, 'full_interval'), (4, 'averaged')]):
        assert viewer.list(kind='sample', angle_deg=angle) == [record]
        assert record['turn_bands'][slot] == dict(angle_deg=angle, turn_index=slot, ccd_index=0, storage_mode=mode)
        detail = viewer.get(record['id'], ccd=slot)
        assert detail['ccd']['position'] == slot and detail['angle_deg'] == angle and detail['storage_mode'] == mode
        assert [point['value'] for point in detail['ccd']['points']] == saved[slot]['mean_points']
        assert {line['id'] for line in detail['observation_lines']} == {item['id'] for item in task['turns']['plan'][slot]['lines']}


def test_single_physical_angle_spans_transport_groups_and_viewer_retains_angles(tmp_path):
    database, method = seed(tmp_path, multiple=False)
    with database.write() as db:
        payload = json.loads(db.execute('SELECT payload_json FROM method_versions WHERE method_id=? AND version=2', (method,)).fetchone()[0])
        payload['conditions']['selected_ccds'] = [0, 4]
        db.execute("INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at) VALUES (?,3,'published',?,'[]',?)",
                   (method, json.dumps(payload), utc_now()))
    service = AcquisitionService(database)
    task = service.create_task(dict(method_id=method, method_version=3, repeat_count=1))
    done = finish_repeat(service, task['id'])
    assert done['status'] == 'completed' and len(done['samples'][0]['bands']) == 2
    assert {band['angle_deg'] for band in service.band(done['samples'][0]['id'])} == {17}
    from backend.modules.spectrum_viewer import SpectrumViewerService
    viewer = SpectrumViewerService(database)
    record = viewer.get(f"sample:{done['samples'][0]['id']}", ccd=1)
    assert record['angle_deg'] == 17 and record['ccd']['index'] == 4
    assert record['layout']['band_labels'] == ['17° · CCD 1', '17° · CCD 5']


def test_restart_loses_active_session_without_confirming_partial_turn(tmp_path):
    database, method = seed(tmp_path)
    service = AcquisitionService(database)
    task = service.create_task(dict(method_id=method, repeat_count=1))
    service.start(task['id']); service.step(task['id'], single_repeat=True)
    before = service.frames(task['id'], include_points=True, evidence=True)
    restarted = AcquisitionService(database)
    with pytest.raises(AcquisitionError): restarted.step(task['id'], single_repeat=True)
    assert restarted.get_task(task['id'])['status'] == 'failed'
    assert restarted.frames(task['id'], include_points=True, evidence=True) == before
    service._close_adapter(task['id'])


def test_schema30_addition_preserves_legacy_data_and_rolls_back_on_failure(tmp_path, monkeypatch):
    from backend import db as db_module
    from backend.migrations import MIGRATIONS
    database = Database(tmp_path / 'v29.sqlite3')
    with monkeypatch.context() as patch:
        patch.setattr(db_module, 'MIGRATIONS', tuple(step for step in MIGRATIONS if step[0] < 30))
        patch.setattr(db_module, 'SCHEMA_VERSION', 29)
        runpy.run_path(str(Path(__file__).with_name('test_s16_analysis.py')))['_seed'](database, complete_conditions=True)
    with database.read() as db:
        before = list(db.iterdump())
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                  if row[0].startswith(('acquisition_', 'hardware_', 'method', 'sample_', 'dispersion_'))]
        legacy_queries = {}
        for table in tables:
            columns = ', '.join(
                f'"{table}"."{column["name"]}"' for column in db.execute(f'PRAGMA table_info("{table}")')
            )
            legacy_queries[table] = f'SELECT {columns} FROM "{table}" ORDER BY rowid'
        data = {table: [tuple(row) for row in db.execute(query)] for table, query in legacy_queries.items()}
    migrate_v30 = next(migration for version, _, migration in MIGRATIONS if version == 30)

    def fail(connection):
        migrate_v30(connection)
        raise sqlite3.OperationalError('injected migration failure')

    with monkeypatch.context() as patch:
        patch.setattr(db_module, 'MIGRATIONS', tuple(
            (version, module, fail if version == 30 else migration)
            for version, module, migration in MIGRATIONS
        ))
        with pytest.raises(sqlite3.OperationalError, match='injected migration failure'):
            database.initialize()
    with database.read() as db:
        assert list(db.iterdump()) == before
    database.initialize()
    with database.read() as db:
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        for table, query in legacy_queries.items():
            assert [tuple(row) for row in db.execute(query)] == data[table], table
        assert not db.execute('SELECT 1 FROM acquisition_turn_bands').fetchall()
        assert not db.execute('SELECT 1 FROM acquisition_tasks WHERE discarded_at IS NOT NULL').fetchall()
        bands = db.execute('SELECT points_count, mean_blob, mean_sha256 FROM acquisition_sample_bands').fetchall()
        assert len(bands) == 2
        for band in bands:
            assert len(band['mean_blob']) == band['points_count'] * 4
            assert hashlib.sha256(band['mean_blob']).hexdigest() == band['mean_sha256']


def test_each_angle_uses_its_own_calibration_and_line_positions(tmp_path):
    database, method = seed(tmp_path)
    with database.write() as db:
        original = db.execute("SELECT * FROM dispersion_calibrations WHERE name='default'").fetchone()
        coefficients = json.loads(original['coefficients_json'])
        coefficients[2] -= 100  # The same known wavelength falls 100 pixels earlier at this angle.
        calibration = db.execute('INSERT INTO dispersion_calibrations(name,ccd_layout_id,wavelength_min,wavelength_max,coefficients_json,created_at) VALUES (?,?,?,?,?,?)',
            ('shifted-angle', original['ccd_layout_id'], original['wavelength_min'], original['wavelength_max'], json.dumps(coefficients), utc_now())).lastrowid
        payload = json.loads(db.execute('SELECT payload_json FROM method_versions WHERE method_id=? AND version=2', (method,)).fetchone()[0])
        payload['conditions']['angle_exposures'][0]['dispersion_calibration_id'] = calibration
        db.execute("INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at) VALUES (?,3,'published',?,'[]',?)",
                   (method, json.dumps(payload), utc_now()))
    acquisition = AcquisitionService(database)
    task = acquisition.create_task(dict(method_id=method, method_version=3, repeat_count=1))
    first = task['turns']['plan'][0]
    assert first['angle_deg'] == 17 and first['lines'][0]['id'] == 'AL'
    assert first['lines'][0]['point_index'] == pytest.approx(500)
    done = finish_repeat(acquisition, task['id'])
    analysis = AnalysisService(database, methods=MethodService(database))
    run = analysis.create_run({'acquisition_sample_ids': [done['samples'][0]['id']]})
    spectrum = analysis.spectrum(run['id'], 0, acquisition)
    al = next(line for line in spectrum['lines'] if line['id'] == 'AL')
    assert al['point'] == pytest.approx(500)
    assert spectrum['bands'][0]['wavelengths_nm'][500] == pytest.approx(al['wavelength_nm'])
    assert spectrum['bands'][0]['wavelengths_nm'] != spectrum['bands'][1]['wavelengths_nm']


def test_confirm_simulated_turn_requires_debugging_and_exact_receipt(monkeypatch):
    adapter = AcqSimulatorAdapter()
    adapter.connect({'name': 'sim', 'transport': 'simulator'}, correlation_id='turn-guard-connect')
    called = False

    def spy_position(self, angle, correlation_id):
        nonlocal called
        called = True
        return {'event_type': 'turn_complete', 'angle_deg': angle, 'correlation_id': correlation_id}

    monkeypatch.setattr(AcqSimulatorAdapter, 'position_angle', spy_position)
    with pytest.raises(DeviceError) as not_debugging:
        confirm_simulated_turn(adapter, 17.0, 'turn-guard-connected')
    assert not_debugging.value.code == 'hardware_session_not_running' and not_debugging.value.status_code == 409
    assert not called

    adapter.start_debug(sample='280-288.acq', seed=1, fault_frame=None, correlation_id='turn-guard-debug')
    monkeypatch.setattr(AcqSimulatorAdapter, 'position_angle', lambda self, angle, correlation_id: {'event_type': 'turn_complete', 'angle_deg': angle + 1})
    with pytest.raises(DeviceError) as wrong_angle:
        confirm_simulated_turn(adapter, 17.0, 'turn-guard-wrong-angle')
    assert wrong_angle.value.code == 'sample_turn_unconfirmed' and wrong_angle.value.status_code == 409

    monkeypatch.setattr(AcqSimulatorAdapter, 'position_angle', lambda self, angle, correlation_id: {'event_type': 'timeout', 'angle_deg': angle})
    with pytest.raises(DeviceError) as wrong_event:
        confirm_simulated_turn(adapter, 17.0, 'turn-guard-wrong-event')
    assert wrong_event.value.code == 'sample_turn_unconfirmed' and wrong_event.value.status_code == 409

    monkeypatch.undo()
    receipt = confirm_simulated_turn(adapter, 17.0, 'turn-guard-ok')
    assert receipt['event_type'] == 'turn_complete' and receipt['angle_deg'] == 17.0
