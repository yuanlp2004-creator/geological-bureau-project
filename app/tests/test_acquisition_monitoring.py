from dataclasses import replace
import json
import sqlite3
import struct

import pytest

from backend.db import Database, utc_now
from backend.modules.acquisition import AcquisitionError, AcquisitionService
from backend.modules.acquisition import service as acquisition_service
from backend.modules.acquisition.frame_store import store_event
from backend.modules.acquisition.monitoring_repository import get_monitoring_state, save_monitoring_state
from backend.modules.acquisition.observations import CaptureObservation
from backend.modules.acquisition.monitoring import evaluate_event_monitoring, format_anomaly_summary, normalize_thresholds
from backend.modules.devices import AcqSimulatorAdapter
from backend.modules.methods import MethodService
from backend.schemas.acquisition import SampleSessionCreate
from tests.test_legacy_serial_acquisition import Wire, serial_profile, serial_wires, transfer, wait_for, wire_factory
from tests.test_continuous_capture_motor import CheckedWire, bind, motor_server
from tests.test_methods import method_client
from tests.test_sample_turn_integration import seed


SPEC = {
    'monitored': True,
    'baseline': {'ccd_index': 0, 'point_index': 100, 'search_radius_points': 40},
    'positioning': {'ccd_index': 1, 'point_index': 300, 'search_radius_points': 40},
}


def spectrum(ccd, *peaks, background=1):
    points = [background] * 2048
    for pixel, intensity in peaks:
        points[pixel] = intensity
    return {'ccd_index': ccd, 'points': points}


def test_windows_ignore_large_peaks_on_other_pixels_and_ccds():
    result = evaluate_event_monitoring([
        spectrum(0, (100, 1200), (900, 65000)),
        spectrum(1, (300, 800), (100, 65000)),
        spectrum(2, (100, 65000), (300, 65000)),
    ], SPEC, normalize_thresholds(None))
    assert result['monitored'] and not result['abnormal']
    baseline, positioning, unrelated = result['observations']
    assert (baseline['baseline_position'], baseline['baseline_intensity']) == (100, 1200)
    assert (positioning['peak_position'], positioning['raw_peak_value']) == (300, 800)
    assert not unrelated['baseline_monitored'] and not unrelated['peak_monitored']


@pytest.mark.parametrize('stored_widths', [False, True], ids=['existing-task', 'new-task'])
def test_nearby_hg_and_reference_peaks_win_over_stronger_unrelated_lines(stored_widths):
    # Reconstruct the reported maxima of task 73, burn frame 20, not a full raw frame.
    spec = {
        'monitored': True,
        'positioning': {'ccd_index': 0, 'point_index': 1074.9999999999964, 'search_radius_points': 64},
        'baseline': {'ccd_index': 1, 'point_index': 1452.0000000000036, 'search_radius_points': 64},
    }
    if stored_widths:
        spec['positioning']['scan_width_points'] = 9
        spec['baseline']['scan_width_points'] = 11
    curves = [
        spectrum(0, (1046, 17104), (1073, 7358), (1075, 6756), (1085, 2153), (1093, 2505), (1095, 2512)),
        spectrum(1, (1397, 12834), (1434, 4270), (1447, 2382), (1452, 2132), (1454, 2532), (1470, 3036)),
    ]
    result = evaluate_event_monitoring(curves, spec, normalize_thresholds(None))
    hg, reference = result['observations']
    assert (hg['peak_position'], hg['raw_peak_value']) == (1073, 7358)
    assert (reference['baseline_position'], reference['baseline_intensity']) == (1454, 2532)
    assert not result['detected'] and result['correction_offset'] is None


def test_drift_search_rejects_noise_and_rising_flanks_and_honors_radius():
    baseline = spectrum(0, (100, 182), (137, 1400), background=180)
    positioning = spectrum(1, (269, 4000), background=180)
    positioning['points'][276:300] = range(420, 180, -10)
    result = evaluate_event_monitoring([baseline, positioning], SPEC, normalize_thresholds(None))
    assert result['detected'] == ['baseline_shift', 'peak_shift']
    assert result['observations'][0]['baseline_position'] == 137
    assert result['correction_offset'] == 31
    limited = evaluate_event_monitoring([spectrum(0, (101, 1300), (104, 3200))], SPEC,
                                        normalize_thresholds(None), radius_override=2)
    assert limited['observations'][0]['baseline_position'] == 101


def test_monitoring_follows_a_peak_straddling_scan_edge_without_crossing_a_valley():
    # Local archive D7A, burn frame 4, CCD1. The crest is one point beyond
    # the left edge of the nine-point scan around 791.
    curve = spectrum(0, (855, 15586), background=1900)
    curve['points'][783:800] = [4471, 4629, 4764, 4799, 4770, 4610, 4370, 3974, 3479,
                                3049, 2713, 2502, 2323, 2171, 2139, 2007, 1991]
    curve['points'][781] = 9100
    line = {'ccd_index': 0, 'point_index': 791.066932873433, 'scan_width_points': 9}
    result = evaluate_event_monitoring([curve], {'monitored': True, 'positioning': line}, normalize_thresholds(None))
    assert result['observations'][0]['peak_position'] == 786
    assert not result['abnormal']


def test_local_peak_still_checked_against_configured_limits():
    result = evaluate_event_monitoring([
        spectrum(0, (102, 61000), (135, 65000)),
        spectrum(1, (297, 700), (330, 6500)),
    ], SPEC, normalize_thresholds({'peak_position_tolerance': 2, 'baseline_position_tolerance': 2}))
    assert result['detected'] == ['baseline_high', 'peak_shift']
    assert result['correction_offset'] == 3
    assert result['observations'][0]['baseline_intensity'] == 61000


def test_drift_exactly_at_limit_is_allowed_but_fractional_excess_is_not():
    curves = [spectrum(0, (1100, 1200)), spectrum(1, (1427, 1900))]
    for error, expected in [(4e-12, []), (0.01, ['peak_shift', 'baseline_shift'])]:
        spec = {'monitored': True, 'positioning': {'ccd_index': 0, 'point_index': 1075 - error},
                'baseline': {'ccd_index': 1, 'point_index': 1452 + error}}
        assert evaluate_event_monitoring(curves, spec, normalize_thresholds(None))['detected'] == expected


@pytest.mark.parametrize('case, expected, label', [
    ('low', ['baseline_low'], '基线强度过低'),
    ('high', ['baseline_high'], '基线强度过高'),
    ('both', ['baseline_high', 'baseline_shift', 'peak_shift'], '基线位置漂移'),
    ('fault', ['frame_fault'], 'CCD 帧损坏'),
    ('timeout', ['turn_timeout'], '转角定位超时'),
])
def test_anomalies_report_values_and_chinese_message(case, expected, label):
    baseline_pixel = 131 if case == 'both' else 100
    baseline = {'low': 4, 'high': 61000, 'both': 62000}.get(case, 1200)
    positioning_pixel = 269 if case == 'both' else 300
    result = evaluate_event_monitoring([
        spectrum(0, (baseline_pixel, baseline)), spectrum(1, (positioning_pixel, 1200)),
    ], SPEC, normalize_thresholds(None), damaged=case in {'fault', 'timeout'},
        fault_kind='turn_timeout' if case == 'timeout' else None)
    assert result['detected'] == expected
    message = format_anomaly_summary(result['detected'], result['observations'])
    assert label in message
    if case == 'both':
        assert '定位峰位偏移' in message and '62000' in message and '269' in message
        assert result['correction_offset'] == 31


def test_unmonitored_snapshot_ignores_old_placeholder_pixels(tmp_path):
    result = evaluate_event_monitoring([spectrum(0, (256, 65000), (1024, 65000))],
        {**SPEC, 'monitored': False}, normalize_thresholds(None))
    assert not result['monitored'] and not result['detected']
    database = Database(tmp_path / 'historical.sqlite3')
    database.initialize()
    service = AcquisitionService(database)
    task = service.create_task({'ccd_indices': [0], 'burn_frame_count': 1, 'dark_frame_count': 0,
                                'pre_excitation_seconds': 0})
    # Emulate a task created before v33 with no stored monitoring binding.
    with database.write() as db:
        db.execute("UPDATE acquisition_tasks SET excitation_condition_json='{}' WHERE id=?", (task['id'],))
    finished = advance(service, service.start(task['id']))
    assert finished['status'] == 'completed'
    assert finished['monitoring']['monitored'] is False
    assert finished['monitoring']['state']['status'] == 'unmonitored'
    assert finished['monitoring']['decisions'] == []


def advance(service, result):
    for _ in range(30):
        if result['status'] in {'paused', 'stopped', 'failed', 'completed', 'between_repeats'}:
            return result
        result = service.step(result['id'], single_repeat=True)
    pytest.fail('采集未完成')


def deterministic_capture(monkeypatch, *, missing_dark=(), incomplete=False):
    """Keep the first attempt dim. Only an actual missing CCD should trigger retry."""
    dark_number = 0

    def signals(event, *, phase, **_):
        nonlocal dark_number
        if event.event_type == 'fault':
            return event
        seed_no = event.details.get('seed', 0)
        burn = 3 if seed_no < 65537 else 180
        curves = [spectrum(ccd['ccd_index'], background=burn if phase == 'burn' else 20)
                  for ccd in event.ccds]
        if phase == 'dark':
            dark_number += 1
        if incomplete or (phase == 'dark' and dark_number in missing_dark):
            curves = [ccd for ccd in curves if ccd['ccd_index'] != 0]
        return replace(event, ccds=curves)
    monkeypatch.setattr(acquisition_service, '_seeded_acquisition_event', signals)


def task_for(service, method, **options):
    return service.create_task({'method_id': method, 'method_version': 2, 'repeat_count': 1, **options})


def legacy_manual_attempt(service, task_id, *, short_dark=False):
    """Recreate a saved pre-upgrade attempt marked as ready for operator confirmation."""
    task = service.start(task_id)
    for _ in range(5):
        if task['status'] == 'dark':
            break
        task = service.step(task_id)
    assert task['status'] == 'dark' and task['dark_frame_count'] == 1
    # Stage the original final frame without invoking today's automatic completion.
    dark = service._adapters[task_id].step_debug(correlation_id=f'acquisition-{task_id}')
    if short_dark:
        dark = replace(dark, ccds=[{**ccd, 'points': ccd['points'][:-1]} for ccd in dark.ccds])
    service._close_adapter(task_id, strict=True, retain=True)
    with service.database.write() as db:
        row = db.execute('SELECT * FROM acquisition_tasks WHERE id=?', (task_id,)).fetchone()
        sample = db.execute('SELECT * FROM acquisition_samples WHERE task_id=?', (task_id,)).fetchone()
        store_event(db, row, sample, 'dark', 0, dark, 30, isolate_attempts=True)
        state = get_monitoring_state(db, task_id)
        state.update(status='manual', awaiting_intervention=True, can_accept=True,
                     last_summary='基线强度过低。等待人工接管', last_anomalies=['baseline_low'],
                     attempt_anomalies=['baseline_low'], observation={'detected': ['baseline_low']})
        save_monitoring_state(db, task_id, state)
        service._progress.monitor_decision(db, row, 0, state, 'manual', state['last_summary'], None)
        db.execute("UPDATE acquisition_tasks SET status='paused', adapter_session_id=NULL, dark_frames_captured=1 "
                   "WHERE id=?", (task_id,))
    return service.get_task(task_id)


def test_capture_preserves_method_widths_and_raw_frames_for_later_review(tmp_path, monkeypatch):
    database, method = seed(tmp_path, multiple=False)
    with database.write() as db:
        payload = json.loads(db.execute('SELECT payload_json FROM method_versions WHERE method_id=? AND version=2',
                                        (method,)).fetchone()[0])
        payload['conditions']['reference_width_points'] = 11
        next(line for line in payload['lines'] if line['line_type'] == 'positioning')['scan_width_points'] = 13
        db.execute("INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at)"
                   " VALUES (?,3,'published',?,'[]',?)", (method, json.dumps(payload), utc_now()))

    def signals(event, *, phase, **_):
        if phase != 'burn':
            return event
        return replace(event, ccds=[spectrum(0, (502, 1200), (508, 3400), (540, 9000),
                                             (606, 1700), (635, 8000))])

    monkeypatch.setattr(acquisition_service, '_seeded_acquisition_event', signals)
    service = AcquisitionService(database)
    task = task_for(service, method, method_version=3, anomaly_policy='stop', retry_limit=1)
    result = advance(service, service.start(task['id']))
    assert result['status'] == 'completed' and result['monitoring']['state']['status'] == 'normal'
    decision, = result['monitoring']['decisions']
    assert (decision['decision'], decision['attempt'], decision['anomaly_kinds']) == ('accept', 0, [])
    binding = result['turns']['plan'][0]['monitoring']
    assert (binding['baseline']['scan_width_points'], binding['positioning']['scan_width_points']) == (11, 13)
    assert not result['monitoring']['state']['observation'] and not decision['observed']
    frames = service.frames(task['id'], ccd_index=0, phase='burn', evidence=True, include_points=True)
    assert len(frames) == 2 and all(f['accepted'] and f['attempt'] == 0 and f['points'][540] == 9000 for f in frames)
    for frame in frames:
        assert not frame['monitoring']
        review = evaluate_event_monitoring([frame], binding, normalize_thresholds(None))
        observed = review['observations'][0]
        assert (observed['baseline_position'], observed['peak_position']) == (502, 606)


@pytest.mark.parametrize('multiple', [False, True], ids=['fixed', 'multiple'])
def test_completed_mean_exposure_uses_only_the_accepted_attempt(tmp_path, monkeypatch, multiple):
    database, method = seed(tmp_path, multiple=multiple)
    deterministic_capture(monkeypatch, missing_dark=(2 if multiple else 1,))
    service = AcquisitionService(database)
    task = task_for(service, method, anomaly_policy='stop', retry_limit=1)
    done = advance(service, service.start(task['id']))
    assert done['status'] == 'completed'
    sample = done['samples'][0]
    turn = next(t for t in done['turns']['plan'] if t['monitoring']['baseline'])
    index = turn['turn_index']
    band = service.band(sample['id'], include_points=True)[index]
    assert band['storage_mode'] == 'averaged' and band['can_adjust_exposure']
    evidence = service.frames(task['id'], turn_index=index, ccd_index=0, evidence=True, phase='burn', include_points=True)
    assert {(f['attempt'], f['accepted'], f['points'][0]) for f in evidence} == {(0, 0, 3), (1, 1, 180)}
    with database.read() as db:
        result = CaptureObservation(service, db, task['id'], index).exposed_band(0, 0, (1, 1))
        assert (result['sample_id'], result['turn_index'], result['ccd_index']) == (sample['id'], index, 0)
        assert result['points'] == [16000] * 2048


@pytest.mark.parametrize('multiple', [False, True], ids=['fixed', 'multiple'])
def test_retry_keeps_rejected_evidence_out_of_results(tmp_path, monkeypatch, multiple):
    database, method = seed(tmp_path, multiple=multiple)
    with database.write() as db:
        row = db.execute('SELECT * FROM method_versions WHERE method_id=? AND version=2', (method,)).fetchone()
        payload = json.loads(row['payload_json'])
        for turn in payload['conditions']['angle_exposures']:
            turn['storage_mode'] = 'full_interval'
        db.execute("INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at)"
                   " VALUES (?,3,'published',?,'[]',?)", (method, json.dumps(payload), utc_now()))
    deterministic_capture(monkeypatch, missing_dark=(2 if multiple else 1,))
    service = AcquisitionService(database)
    task = task_for(service, method, method_version=3, anomaly_policy='stop', retry_limit=1)
    state = service.start(task['id'])
    captures = {0: 3, 1: 180}
    for _ in range(30):
        state = service.step(task['id'], single_repeat=True)
        monitoring = state['monitoring']['state']
        attempt = monitoring['attempt']
        if state['burn_frames_captured'] != 1 or attempt not in captures:
            continue
        turn = state['turns']['turn_index']
        if not state['turns']['plan'][turn]['monitoring']['baseline']:
            continue
        with database.read() as db:
            observed, provisional = service.measurement_frames(db, task['id'], 0, turn, phase='burn', include_points=True)
        assert provisional and observed
        assert {frame['attempt'] for frame in observed} == {attempt}
        assert {frame['points'][0] for frame in observed} == {captures.pop(attempt)}
        assert service.frames(task['id'], turn_index=turn) == []
        if not captures:
            break
    assert not captures
    result = advance(service, state)
    assert result['status'] == 'completed', result['monitoring']
    plan = result['turns']['plan']
    turn = next(item for item in plan if item['monitoring']['baseline'])
    binding = turn['monitoring']['baseline']
    line = next(line for line in turn['lines'] if line['id'] == binding['line_id'])
    assert binding['line_type'] == 'baseline'
    assert binding['pixel_index'] == line['point_index'] and binding['search_window_source']
    turn_index, ccd = turn['turn_index'], binding['ccd_index']
    frames = service.frames(task['id'], turn_index=turn_index, ccd_index=ccd, evidence=True, include_points=True)
    assert {(frame['attempt'], frame['accepted']) for frame in frames} == {(0, 0), (1, 1)}
    assert {frame['points'][0] for frame in frames if not frame['accepted'] and frame['phase'] == 'burn'} == {3}
    winners = service.frames(task['id'], turn_index=turn_index, ccd_index=ccd, phase='burn', include_points=True)
    assert len(winners) == 2 and all(frame['points'][0] == 180 for frame in winners)
    sample_id = result['samples'][0]['id']
    snapshot = service.measurement_snapshot(task['id'])
    band = next(item for item in snapshot['samples'][0]['bands'] if item.get('turn_index', 0) == turn_index)
    assert band['points'] == [16000] * 2048
    with database.read() as db:
        analysis_band = service.interval_band(db, sample_id, ccd, (1, 2), turn_index=turn_index)
        assert analysis_band['points'] == [16000] * 2048
        table = 'acquisition_turn_bands' if multiple else 'acquisition_sample_bands'
        scope = ' AND turn_index=?' if multiple else ''
        row = db.execute(f'SELECT * FROM {table} WHERE sample_id=? AND ccd_index=?{scope}',
                         (sample_id, ccd, turn_index) if multiple else (sample_id, ccd)).fetchone()
        assert struct.unpack('<4096H', row['burn_frames_blob']) == (180,) * 4096
        assert struct.unpack('<2048H', row['dark_frames_blob']) == (20,) * 2048
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
    assert any(item['decision'] == 'retry' and item['anomaly_kinds'] == ['frame_fault']
               for item in result['monitoring']['decisions'])
    damaged, = [frame for frame in frames if frame['damaged']]
    assert (damaged['attempt'], damaged['accepted'], damaged['phase']) == (0, 0, 'dark')


def test_exhausted_retries_publish_zero_even_after_another_turn(tmp_path, monkeypatch):
    database, method = seed(tmp_path)
    deterministic_capture(monkeypatch, missing_dark=(2, 3))
    service = AcquisitionService(database)
    task = task_for(service, method, anomaly_policy='stop', retry_limit=1)
    result = advance(service, service.start(task['id']))
    assert result['status'] == 'stopped' and result['monitoring']['state']['status'] == 'safety_stopped'
    assert '重采次数已耗尽' in result['last_message']
    assert result['burn_frames_captured'] == result['dark_frames_captured'] == result['completed_repeats'] == 0
    assert result['samples'][0]['bands'] == service.measurement_snapshot(task['id'])['samples'][0]['bands'] == []
    frames = service.frames(task['id'], evidence=True)
    assert {frame['attempt'] for frame in frames} == {0, 1}
    assert not any(frame['accepted'] for frame in frames)
    assert [row['decision'] for row in result['monitoring']['decisions']] == ['accept', 'retry', 'stop']
    assert all(row['anomaly_kinds'] == ['frame_fault'] for row in result['monitoring']['decisions'][1:])
    assert task['id'] not in service._adapters


@pytest.mark.parametrize('action', ['accept', 'retry', 'stop'])
def test_manual_takeover_for_previously_paused_complete_capture(tmp_path, monkeypatch, action):
    database, method = seed(tmp_path, multiple=False)
    deterministic_capture(monkeypatch)
    service = AcquisitionService(database)
    task = task_for(service, method, anomaly_policy='manual')
    task_id = task['id']
    with pytest.raises(AcquisitionError, match='未等待人工接管'):
        service.intervene(task_id, action, '复核')
    waiting = legacy_manual_attempt(service, task_id)
    assert waiting['status'] == 'paused'
    assert waiting['monitoring']['state']['can_accept']
    assert service.frames(task_id) == []
    with database.read() as db:
        assert service.measurement_frames(db, task_id, 0, 0, phase='burn', include_points=True) == ([], False)
    assert task_id not in service._adapters
    with pytest.raises(AcquisitionError, match='人工接管'):
        service.resume(task_id)
    resolved = advance(service, service.intervene(task_id, action, '操作员复核'))
    assert resolved['status'] == ('stopped' if action == 'stop' else 'completed')
    assert resolved['monitoring']['decisions'][0] == waiting['monitoring']['decisions'][0]
    assert any(item['decision'] == action and '操作员复核' in item['reason']
               for item in resolved['monitoring']['decisions'])
    accepted = [frame for frame in service.frames(task_id, evidence=True) if frame['accepted']]
    assert len(accepted) == (0 if action == 'stop' else 3)
    assert {frame['attempt'] for frame in accepted} == {'stop': set(), 'retry': {1}, 'accept': {0}}[action]


def test_previously_paused_attempt_rechecks_actual_points_before_manual_acceptance(tmp_path, monkeypatch):
    database, method = seed(tmp_path, multiple=False)
    deterministic_capture(monkeypatch)
    service = AcquisitionService(database)
    task_id = task_for(service, method, anomaly_policy='manual')['id']
    waiting = legacy_manual_attempt(service, task_id, short_dark=True)
    assert waiting['monitoring']['state']['can_accept']
    dark, = service.frames(task_id, phase='dark', evidence=True)
    assert dark['points_count'] == 2047 and not dark['accepted']
    with pytest.raises(AcquisitionError) as error:
        service.intervene(task_id, 'accept', '核对旧任务')
    assert error.value.code == 'acquisition_intervention_frame_incomplete'
    assert service.get_task(task_id)['monitoring'] == waiting['monitoring']
    assert not service.frames(task_id)
    assert service.intervene(task_id, 'stop', '空白不完整')['status'] == 'stopped'


def test_old_peak_warning_cannot_mask_a_missing_ccd_on_resume(tmp_path, monkeypatch):
    database, method = seed(tmp_path, multiple=False)
    deterministic_capture(monkeypatch, missing_dark=(1,))
    service = AcquisitionService(database)
    task_id = task_for(service, method, anomaly_policy='manual')['id']
    try:
        service.start(task_id)
        assert service.step(task_id)['burn_frames_captured'] == 1
        service.pause(task_id)
        with database.write() as db:
            state = get_monitoring_state(db, task_id)
            state.update(status='alert', attempt_anomalies=['peak_shift'], last_anomalies=['peak_shift'],
                         last_summary='历史定位峰偏移', observation={'detected': ['peak_shift'], 'correction_offset': 44})
            save_monitoring_state(db, task_id, state)
        result = advance(service, service.resume(task_id))
        state = result['monitoring']['state']
        assert result['status'] == 'paused' and state['awaiting_intervention'] and not state['can_accept']
        assert state['last_anomalies'] == ['frame_fault']
        decision = result['monitoring']['decisions'][-1]
        assert decision['decision'] == 'manual' and decision['anomaly_kinds'] == ['frame_fault']
        assert decision['correction_offset'] is None
        assert service.intervene(task_id, 'stop', '缺失空白帧，停止检查')['status'] == 'stopped'
    finally:
        service.shutdown()


@pytest.mark.parametrize('failure', ['frame_fault', 'turn_timeout', 'missing_ccd'])
def test_damaged_or_incomplete_attempt_cannot_be_accepted(tmp_path, monkeypatch, failure):
    database, method = seed(tmp_path, multiple=failure == 'turn_timeout')
    deterministic_capture(monkeypatch, incomplete=failure == 'missing_ccd')
    if failure == 'turn_timeout':
        monkeypatch.setattr(AcqSimulatorAdapter, 'position_angle', lambda *args: {'event_type': 'timeout'})
    service = AcquisitionService(database)
    task = task_for(service, method, anomaly_policy='manual', **({'fault_frame': 0} if failure == 'frame_fault' else {}))
    waiting = advance(service, service.start(task['id']))
    state = waiting['monitoring']['state']
    assert waiting['status'] == 'paused' and state['awaiting_intervention'] and not state['can_accept']
    assert ('turn_timeout' if failure == 'turn_timeout' else 'frame_fault') in state['last_anomalies']
    with pytest.raises(AcquisitionError, match='不能接受') as error:
        service.intervene(task['id'], 'accept', '人工接受')
    assert error.value.status_code == 409
    with pytest.raises(AcquisitionError, match='人工接管'):
        service.resume(task['id'])
    assert service.intervene(task['id'], 'stop', '停止检查')['status'] == 'stopped'


def test_intervene_route_rejects_a_damaged_frame(method_client):
    client, runtime, headers = method_client
    service = runtime.acquisition_service()
    task = service.create_task({'ccd_indices': [0], 'anomaly_policy': 'manual', 'fault_frame': 0,
                                'burn_frame_count': 2, 'pre_excitation_seconds': 0})
    advance(service, service.start(task['id']))
    url = f"/api/v1/acquisitions/tasks/{task['id']}/intervene"
    payload = {'action': 'accept', 'reason': '复核'}
    assert client.post(url, json=payload).status_code in {401, 403}
    response = client.post(url, json=payload, headers=headers)
    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'acquisition_intervention_frame_incomplete'
    stopped = client.post(url, json={'action': 'stop', 'reason': '检查仪器'}, headers=headers)
    assert stopped.status_code == 200 and stopped.json()['status'] == 'stopped'


@pytest.mark.parametrize('policy,limit', [('warn', 0), ('stop', 1), ('manual', 0), ('manual', 2)])
def test_field_shifts_are_saved_once_and_reviewed_after_capture(tmp_path, wire_factory, policy, limit):
    database, method = seed(tmp_path, multiple=False)
    with database.write() as db:
        payload = json.loads(db.execute('SELECT payload_json FROM method_versions WHERE method_id=? AND version=2',
                                        (method,)).fetchone()[0])
        conditions = payload['conditions']
        coefficients = json.loads(db.execute('SELECT coefficients_json FROM dispersion_calibrations WHERE id=?',
                                             (conditions['dispersion_calibration_id'],)).fetchone()[0])
        wavelength = MethodService(database)._step_to_wave(1152.9, coefficients)
        conditions.update(sampling_period_seconds=1, reference_wavelength_nm=wavelength,
                          actual_reference_wavelength_nm=wavelength)
        baseline = next(line for line in payload['lines'] if line['line_type'] == 'baseline')
        baseline.update(wavelength_nm=wavelength, actual_wavelength_nm=wavelength)
        peak_wave = MethodService(database)._step_to_wave(1043, coefficients)
        positioning = next(line for line in payload['lines'] if line['line_type'] == 'positioning')
        positioning.update(wavelength_nm=peak_wave, actual_wavelength_nm=peak_wave)
        db.execute("INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at)"
                   " VALUES (?,3,'published',?,'[]',?)", (method, json.dumps(payload), utc_now()))

    # CCD 0 in a non-mirrored transfer is the second interleaved channel in group 3.
    burn = bytearray(transfer(180))
    struct.pack_into('<H', burn, 2 * 8193 + 1 + 4 * 1192 + 2, 1368)
    struct.pack_into('<H', burn, 2 * 8193 + 1 + 4 * 999 + 2, 1900)
    wire = Wire([burn, burn, transfer(65000), transfer(20)])
    wire_factory[0].append(wire)
    profile = serial_profile(database)
    service = AcquisitionService(database)
    try:
        options = {} if policy == 'warn' else {'anomaly_policy': policy, 'retry_limit': limit}
        session = SampleSessionCreate(name='现场基线偏移', naming_mode='post', **options)
        task = task_for(service, method, method_version=3, device_profile_id=profile['id'], **session.model_dump())
        assert (task['monitoring']['anomaly_policy'], task['monitoring']['retry_limit']) == (policy, limit)
        service.start(task['id'])
        wait_for(lambda: service.get_task(task['id'])['status'] in {'completed', 'failed', 'stopped', 'paused'})
        result = service.get_task(task['id'])
        assert result['status'] == 'completed' and result['completed_repeats'] == 1
        assert wire.closed and wire_factory[1] == [wire] and service._hardware.current() is None
        assert wire.writes == [bytes.fromhex('f0000404f0'), b'\x04', b'\x00']
        assert result['monitoring']['state']['retry_count'] == 0
        decision, = result['monitoring']['decisions']
        assert decision['decision'] == 'accept' and not decision['anomaly_kinds'] and not decision['observed']
        assert not result['monitoring']['state']['awaiting_intervention']
        frames = service.frames(task['id'], evidence=True, ccd_index=0)
        assert len(frames) == 3 and all(frame['accepted'] and frame['attempt'] == 0 for frame in frames)
        assert result['result_sha256'] and result['samples'][0]['bands']
        sample_id = result['samples'][0]['id']
        band = service.band(sample_id, include_points=True)[0]
        assert band['mean_points'][1192] == 1368 - 20
        assert band['mean_points'][999] == 1900 - 20
        binding = result['turns']['plan'][0]['monitoring']
        with database.read() as db:
            assert not db.execute("SELECT 1 FROM acquisition_messages WHERE task_id=? AND code='monitoring.anomaly'",
                                  (task['id'],)).fetchone()

            def review(kind):
                return service.spectral_quality(db, sample_id, values=band['mean_points'], ccd_index=0,
                    line_type=kind, expected_position=binding[kind]['point_index'],
                    scan_width_points=binding[kind]['scan_width_points'])

            observed = review('baseline')
            peak = review('positioning')
        assert observed['detected'] == ['baseline_shift']
        assert observed['expected_baseline_position'] == pytest.approx(1152.9, abs=.01)
        assert observed['baseline_position'] == 1192 and observed['baseline_intensity'] == 1368
        assert observed['baseline_position'] - observed['expected_baseline_position'] == pytest.approx(39.1, abs=.01)
        assert peak['detected'] == ['peak_shift'] and peak['expected_peak_position'] == pytest.approx(1043)
        assert peak['peak_position'] == 999 and peak['correction_offset'] == pytest.approx(44)
        assert service.get_task(task['id'])['monitoring'] == result['monitoring']
    finally:
        service.shutdown()


@pytest.mark.parametrize('multiple', [False, True], ids=['fixed', 'multiple'])
@pytest.mark.parametrize('corrupt', [False, True], ids=['dim', 'bad-transition-header'])
def test_serial_retries_only_on_transfer_fault(tmp_path, wire_factory, motor_server, multiple, corrupt):
    database, method = seed(tmp_path, multiple=multiple)
    with database.write() as db:
        row = db.execute('SELECT payload_json FROM method_versions WHERE method_id=? AND version=2', (method,)).fetchone()
        payload = json.loads(row[0])
        payload['conditions']['sampling_period_seconds'] = 1
        db.execute("INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at)"
                   " VALUES (?,3,'published',?,'[]',?)", (method, json.dumps(payload), utc_now()))
    profile = serial_profile(database)
    motor = bind(database, profile, motor_server) if multiple else None
    if motor:
        motor.allow_arrival.set()
    service = AcquisitionService(database)
    task = task_for(service, method, method_version=3, device_profile_id=profile['id'], anomaly_policy='stop', retry_limit=1)
    plan = task['turns']['plan']
    target = next(turn['turn_index'] for turn in plan if turn['monitoring']['baseline'])
    transition = bytearray(transfer(65000))
    if corrupt:
        transition[8193] = 5  # Invalid second group header. The next transfer confirms STOP.
    dim = [transfer(3), transfer(3), bytes(transition), transfer(0 if corrupt else 20)]
    good = [transfer(180), transfer(180), transfer(65000), transfer(20)]
    wire = (lambda payload: CheckedWire(motor, payload)) if motor else Wire
    first = wire(good * target + dim + ([] if corrupt else good * (len(plan) - target - 1)))
    second = wire(good * (len(plan) - target))
    wire_factory[0].extend((first, second))
    try:
        service.start(task['id'])
        def settled():
            task_state = service.get_task(task['id'])
            return task_state if task_state['status'] in {'stopped', 'completed', 'failed'} else None
        result = wait_for(settled)
        assert result['status'] == 'completed', result['monitoring']
        wait_for(lambda: first.closed and (not corrupt or second.closed))
        assert wire_factory[1] == ([first, second] if corrupt else [first])
        assert not first.payload and first.writes[-1] == b'\x00'
        decisions = result['monitoring']['decisions']
        repeated = [row for row in decisions if row['decision'] != 'accept']
        frames = service.frames(task['id'], phase='burn', ccd_index=0, turn_index=target, include_points=True, evidence=True)
        if corrupt:
            assert second.writes[-1] == b'\x00' and not second.payload
            assert [(row['decision'], row['anomaly_kinds']) for row in repeated] == [('retry', ['frame_fault'])]
            assert {(f['attempt'], f['accepted'], f['points'][0]) for f in frames} == {(0, 0, 3), (1, 1, 180)}
        else:
            assert not second.writes and not repeated
            assert first.writes == [bytes.fromhex('f0000404f0'), b'\x04', b'\x00'] * len(plan)
            assert len(frames) == 2 and all(f['attempt'] == 0 and f['accepted'] and f['points'][0] == 3 for f in frames)
        assert sum(row['decision'] == 'accept' for row in decisions) == len(plan)
        if motor:
            expected = [{17: 21, 4: -11}[turn['angle_deg']] for turn in plan]
            if corrupt:
                expected.insert(target, expected[target])
            assert motor.moves == expected
    finally:
        service.shutdown()


def test_v33_replay_preserves_evidence_and_constraints(tmp_path, monkeypatch):
    database, method = seed(tmp_path, multiple=False)
    deterministic_capture(monkeypatch, missing_dark=(1,))
    service = AcquisitionService(database)
    task = task_for(service, method, anomaly_policy='stop')
    result = advance(service, service.start(task['id']))
    assert result['status'] == 'stopped'
    evidence = service.frames(task['id'], evidence=True, include_points=True)
    assert len(evidence) == 3 and sum(frame['damaged'] for frame in evidence) == 1
    assert not any(frame['accepted'] for frame in evidence)
    with database.write() as db:
        db.execute('DELETE FROM schema_migrations WHERE version>=33')
    Database(database.path).initialize()
    assert evidence == service.frames(task['id'], evidence=True, include_points=True)
    with database.write() as db:
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        assert db.execute('SELECT count(*) FROM schema_migrations WHERE version=33').fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError, match='immutable'):
            db.execute('UPDATE acquisition_monitoring_decisions SET reason=? WHERE task_id=?', ('rewrite', task['id']))
        with pytest.raises(sqlite3.IntegrityError, match='immutable'):
            db.execute('DELETE FROM acquisition_attempt_frames WHERE task_id=?', (task['id'],))
