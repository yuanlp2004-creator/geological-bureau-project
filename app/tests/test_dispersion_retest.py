"""An interrupted dispersion run can be retried without reusing measurements or opening a port."""
import json
import sqlite3

import pytest

from backend.modules.devices import serial_acq
from backend.modules.dispersion import DispersionError, DispersionService
from tests.test_gap_workflows import _source_and_layout
from tests.test_legacy_serial_acquisition import Wire, serial_profile, serial_wires, transfer, wait_for, wire_factory
from tests.test_methods import method_client
from tests.test_s10_spectrum_viewer import seed_database
from tests.test_sample_current_context import client_state, select_context


def test_retest_uses_original_method_and_device_without_changing_current_selection(client_state):
    _, runtime, _, call, method = client_state
    profile, _ = select_context(call)
    original = call('/dispersion/capture-sessions', {
        'name': '原色散', 'frame_count': 4, 'dark_frame_count': 1,
        'pre_excitation_seconds': 2, 'sampling_period_seconds': 1.5,
    })
    path = f"/dispersion/tasks/{original['id']}"
    call(path + '/start?band_name=Cu', {})
    call(path + '/step', {})
    call(path + '/stop', {})
    stopped = call(path)
    other = next(item for item in call('/methods') if item['id'] != method['id'])
    call('/methods/current', {'method_id': other['id']})
    selected = call('/devices/profiles', {'name': '另一台设备'})
    call('/devices/current', {'profile_id': selected['id']}, 'PUT')
    draft = call(path + '/retest', {})
    assert draft['id'] != stopped['id'] and draft['name'] != stopped['name'] and draft['status'] == 'draft'
    assert draft['device_profile_id'] == profile['id'] and draft['method_id'] == method['id']
    for key in ('method_version', 'ccd_layout_id', 'ccd_indices', 'frame_count', 'dark_frame_count',
                'pre_excitation_seconds', 'sampling_period_seconds', 'residual_limit_points'):
        assert draft[key] == stopped[key]
    assert draft['condition']['band_name'] == 'Cu'
    assert draft['capture_turn']['method_content_sha256'] == original['capture_turn']['method_content_sha256']
    assert call(path) == stopped and runtime.device_ownership.snapshot() is None
    assert runtime.devices_service().current_profile()['id'] == selected['id']
    assert runtime.methods_service().current()['method_id'] == other['id']


@pytest.mark.parametrize('names,override', [
    (('短波', '长波'), None), (('', '长波'), None), ((None, '长波'), None), (('短波', '长波'), ''),
])
def test_retest_entire_group_preserves_each_band_and_original_data(method_client, names, override):
    client, runtime, headers = method_client
    service = runtime.dispersion_service()
    ids = []
    for index, angle in enumerate((17, 4)):
        turn = dict(group='original', turn_index=index, angle_deg=angle, multiple=True,
                    reference_coefficients=[0, 1, index])
        task = service.create_task(dict(name='双角', ccd_indices=[index], frame_count=2, dark_frame_count=0,
                                        pre_excitation_seconds=0, seed=143, sample='280-288.acq',
                                        lines=[dict(element='A', wavelength_nm=250, ccd_index=index, actual_position=50)]),
                                   capture_turn=turn)
        i = task['id']
        ids.append(i)
        service.start_task(i, band_name=names[index])
        service.step_task(i)
        if index:
            service.stop_task(i)
        else:
            service.step_task(i)
    before = [(service.get_task(i), service.frames(i)) for i in ids]
    assert [item['status'] for item, _ in before] == ['completed', 'stopped']
    assert all(frames for _, frames in before)
    response = client.post(f'/api/v1/dispersion/tasks/{ids[0]}/retest', headers=headers)
    assert response.status_code == 201, response.text
    first = response.json()
    group = first['capture_turn']['group']
    assert group != 'original' and [(t['angle_deg'], t['status']) for t in first['capture_turns']] == [(17, 'draft'), (4, 'draft')]
    for (original, _), turn in zip(before, first['capture_turns']):
        draft = service.get_task(turn['id'])
        assert draft['id'] not in ids and draft['adapter_session_id'] is None and not service.frames(draft['id'])
        assert not draft['calibrations'] and not draft['last_event'] and not draft['started_at']
        assert draft['lines'][0]['wavelength_nm'] == 250 and draft['lines'][0]['position_state'] == 'pending'
        assert draft['lines'][0]['saved_position'] is None and draft['lines'][0]['located_position'] is None
        assert draft['ccd_indices'] == original['ccd_indices']
        assert draft['condition'] == {**original['condition'], 'capture_turn': {**original['capture_turn'], 'group': group},
                                      'band_name': original['condition'].get('band_name', '')}
        with runtime.database.read() as db:
            audit = db.execute("SELECT actor_user_id, details_json FROM audit_events WHERE target_id=? "
                               "AND action='dispersion.task.create'", (draft['id'],)).fetchone()
            assert audit[0] and json.loads(audit[1])['retest_source_task_id'] == original['id']
    params = {'continuous': True}
    if override is not None:
        params['band_name'] = override
    result = client.post(f"/api/v1/dispersion/tasks/{first['id']}/start", headers=headers, params=params)
    assert result.status_code == 200, result.text
    wait_for(lambda: not service.get_task(first['id']).get('active_capture_id'))
    for name, turn in zip(names, first['capture_turns']):
        task = service.get_task(turn['id'])
        expected = (name or '') if override is None else override
        assert task['status'] == 'completed' and task['condition']['band_name'] == expected
    assert before == [(service.get_task(i), service.frames(i)) for i in ids]


def test_retest_waits_for_confirmed_shutdown_and_never_opens_serial(method_client, wire_factory):
    client, runtime, headers = method_client
    profile = serial_profile(runtime.database)
    service = runtime.dispersion_service()
    original = service.create_task(dict(name='中断', device_profile_id=profile['id'], ccd_indices=[0], frame_count=3))
    i = original['id']
    path = f'/api/v1/dispersion/tasks/{i}'
    scripts, opened = wire_factory
    wire = Wire([transfer(120), transfer(240)[:123]], stop_replies=[b''])
    scripts.append(wire)
    service.start_task(i, band_name='中断谱带')
    wait_for(lambda: service.get_task(i)['status'] == 'failed')
    before = service.get_task(i), service.frames(i)
    assert len(before[1]) == 1 and runtime.device_ownership.snapshot()['state'] == 'stop_unconfirmed'
    blocked = client.post(path + '/retest', headers=headers)
    assert blocked.status_code == 409 and blocked.json()['detail']['code'] == 'dispersion_task_busy'
    assert opened == [wire] and len(service.list_tasks()) == 1
    retry = Wire([], stop_replies=[transfer(0)])
    scripts.append(retry)
    assert client.post(path + '/stop', headers=headers).json()['stop_confirmed']
    result = client.post(path + '/retest', headers=headers)
    assert result.status_code == 201, result.text
    draft = result.json()
    assert draft['status'] == 'draft' and draft['device_profile_id'] == profile['id'] and not draft['frame_summary']
    assert draft['condition']['band_name'] == '中断谱带' and opened == [wire, retry]
    assert runtime.device_ownership.snapshot() is None and (service.get_task(i), service.frames(i)) == before


def test_retest_keeps_name_on_open_failure_and_rejects_ineligible_sources(method_client, monkeypatch):
    client, runtime, headers = method_client
    service = runtime.dispersion_service()
    profile = serial_profile(runtime.database)
    task = service.create_task(dict(name='端口异常', device_profile_id=profile['id'], ccd_indices=[0]))
    attempts = []

    def unavailable(**settings):
        attempts.append(settings)
        raise serial_acq.serial.SerialException('port unavailable')

    monkeypatch.setattr(serial_acq.serial, 'Serial', unavailable)
    path = f"/api/v1/dispersion/tasks/{task['id']}"
    assert client.post(path + '/retest', headers=headers).status_code == 409
    assert client.post(path + '/start', headers=headers, params={'band_name': 'Cu'}).is_error
    assert service.get_task(task['id'])['status'] == 'failed'
    assert client.post(path + '/retest').status_code == 401
    role = next(r for r in client.get('/api/v1/roles', headers=headers).json() if r['name'] == 'read_only_auditor')
    credentials = dict(username='auditor', password='auditor-pass')
    assert client.post('/api/v1/users', headers=headers, json={**credentials, 'role_ids': [role['id']]}).is_success
    token = client.post('/api/v1/auth/login', json=credentials).json()['access_token']
    assert client.post(path + '/retest', headers={'Authorization': f'Bearer {token}'}).status_code == 403
    draft = client.post(path + '/retest', headers=headers).json()
    assert draft['status'] == 'draft' and draft['condition']['band_name'] == 'Cu' and len(attempts) == 1
    service.discard_task(task['id'], 1)
    assert client.post(path + '/retest', headers=headers).status_code == 409
    formal = service.create_task(dict(name='模拟', frame_count=1, ccd_indices=[0]))
    warmup = service.preheat_task(formal['id'])
    service.stop_task(warmup['id'])
    assert client.post(f"/api/v1/dispersion/tasks/{warmup['id']}/retest", headers=headers).status_code == 409
    service.start_task(formal['id'])
    formal_path = f"/api/v1/dispersion/tasks/{formal['id']}/retest"
    assert client.post(formal_path, headers=headers).status_code == 409
    assert service.step_task(formal['id'])['status'] == 'completed'
    assert client.post(formal_path, headers=headers).status_code == 409


def test_retest_excludes_imported_wdt(tmp_path):
    database = seed_database(tmp_path / 'isolated-wdt.sqlite3')
    source, _, layout_id = _source_and_layout(database)
    source.pop('id')
    source.update(format='wdt', record_index=2)
    with database.write() as db:
        record_id = db.execute(
            f"INSERT INTO spectrum_bands ({','.join(source)}) VALUES ({','.join('?' for _ in source)})",
            list(source.values()),
        ).lastrowid
    service = DispersionService(database)
    task = service.create_task({'source_record_id': record_id, 'ccd_layout_id': layout_id})
    before = service.frames(task['id'])
    with pytest.raises(DispersionError) as rejected:
        service.retest(task['id'])
    assert rejected.value.code == 'dispersion_retest_invalid'
    assert before and service.frames(task['id']) == before and len(service.list_tasks()) == 1


def test_retest_rolls_back_first_angle_and_audit_on_second_failure(method_client, monkeypatch):
    _, runtime, _ = method_client
    service = runtime.dispersion_service()
    for index in range(2):
        task = service.create_task(dict(name='双角', ccd_indices=[0]),
            capture_turn=dict(group='rollback', turn_index=index, angle_deg=index, multiple=True,
                              reference_coefficients=[0, 1, 0]))
    service.stop_task(task['id'])
    audit = service.repository._audit

    def fail_second(db, actor, action, target_id, details):
        if details.get('retest_source_task_id') == task['id']:
            raise sqlite3.IntegrityError('second audit failed')
        audit(db, actor, action, target_id, details)

    monkeypatch.setattr(service.repository, '_audit', fail_second)
    with pytest.raises(sqlite3.IntegrityError, match='second audit failed'):
        service.retest(task['id'])
    assert len(service.list_tasks()) == 2
    with runtime.database.read() as db:
        assert db.execute("SELECT count(*) FROM audit_events WHERE action='dispersion.task.create'").fetchone()[0] == 2
