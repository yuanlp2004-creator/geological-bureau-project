"""The next WDT/EDT band reuses the original session, not the current global defaults."""
import json

import pytest

from tests.test_sample_current_context import client_state, select_context


@pytest.mark.parametrize('prefix,session,condition', [
    ('dispersion', 'capture-sessions', 'condition'),
    ('acquisitions', 'evaporation-sessions', 'excitation_condition'),
])
def test_next_preliminary_band_is_frozen_and_not_started(client_state, prefix, session, condition):
    client, runtime, headers, call, method = client_state
    profile, _ = select_context(call)
    task = call(f'/{prefix}/{session}', dict(name='一组', frame_count=2, dark_frame_count=0))
    url = f"/{prefix}/tasks/{task['id']}"
    prepare = f'/api/v1{url}/next-band'
    assert client.post(prepare).status_code == 401
    assert client.post(prepare, headers=headers).status_code == 409
    call(url + '/start?band_name=TestA', {})
    for _ in range(10):
        if call(url + '/step', {})['status'] == 'completed':
            break
    original = call(url)
    assert original['status'] == 'completed'
    other = next(m for m in call('/methods') if m['id'] != method['id'])
    call('/methods/current', {'method_id': other['id']})
    new_device = call('/devices/profiles', {'name': '切换设备'})
    call('/devices/current', {'profile_id': new_device['id']}, 'PUT')
    assert client.post(prepare, headers=headers, params={'band_name': '坏\n名'}).status_code == 422
    draft = call(url + '/next-band?band_name=', {})
    assert draft['id'] != original['id'] and draft['name'] == original['name']
    assert draft['status'] == 'draft' and draft[condition]['band_name'] == ''
    assert draft['method_id'] == method['id'] and draft['device_profile_id'] == profile['id']
    assert draft['capture_turn']['group'] != original['capture_turn']['group']
    assert draft['capture_turn']['band_series'] == original['capture_turn']['group']
    for key in ('method_version', 'pre_excitation_seconds', 'sampling_period_seconds', 'dark_frame_count',
                'frame_count' if prefix == 'dispersion' else 'burn_frame_count', 'ccd_layout_id', 'ccd_indices'):
        assert draft[key] == original[key]
    assert call(url) == original
    assert runtime.device_ownership.snapshot() is None and draft['adapter_session_id'] is None
    with runtime.database.read() as db:
        audit = db.execute('SELECT details_json FROM audit_events WHERE action=? AND target_id=?',
                           (f"{prefix.rstrip('s')}.task.create", draft['id'])).fetchone()
        assert json.loads(audit[0])['previous_band_task_id'] == original['id']
    new_url = f"/{prefix}/tasks/{draft['id']}"
    call(new_url + '/start', {})
    for _ in range(10):
        if call(new_url + '/step', {})['status'] == 'completed':
            break
    assert call(new_url)[condition]['band_name'] == ''
    third = call(new_url + '/next-band?band_name=TestC', {})
    assert third[condition]['band_name'] == 'TestC'
    assert third['capture_turn']['band_series'] == original['capture_turn']['group']
    assert call(url) == original
