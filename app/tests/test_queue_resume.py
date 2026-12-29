"""Queue resumption uses persisted item ownership, independent of acquisition batches."""
from fastapi.testclient import TestClient

from backend.config import AppConfig
from backend.main import create_app
from tests.test_sample_current_context import client_state, _one_repeat


TASKS = '/acquisitions/tasks'
GROUPED = TASKS + '?task_kind=sample&group_by_queue=true&include_discarded=false'
SESSIONS = '/acquisitions/sample-sessions'


def _queue(call, repeats):
    call('/devices/current', {'profile_id': call('/devices/profiles')[0]['id']}, 'PUT')
    queue = call('/sample-queues', {'name': 'Five Rocks', 'items': [
        {'pre_name': f'A{i:03}', 'repeats': count} for i, count in enumerate(repeats, 1)]})
    call('/sample-queues/current', {'queue_id': queue['id']}, 'PUT')
    return queue


def _prepare(call, source, queue, item):
    return call(f"{TASKS}/{source['id']}/queue-sample", {
        'queue_id': queue['id'], 'queue_item_id': item['id'], 'sample_name': item['pre_name'],
        'repeat_count': item['repeats'],
    })


def test_queue_reopens_across_sessions_pages_and_search_without_merging_batches(client_state, tmp_path):
    client, _, headers, call, _ = client_state
    queue = _queue(call, [1, 1, 1, 1, 1, 0])
    first = _one_repeat(call, call(SESSIONS, {'name': 'First batch'}))
    second = _one_repeat(call, call(SESSIONS, {'name': 'Second batch'}))
    old_session = first['excitation_condition']['sample_session_id']
    assert old_session != second['excitation_condition']['sample_session_id']
    call('/sample-queues/current', {'queue_id': None}, 'PUT')
    expected = {'queue_name': queue['name'], 'completed': 2, 'total': 5, 'task_count': 2,
                'next_item_id': queue['items'][2]['id'], 'next_sample_name': 'A003',
                'resume_task_id': second['id']}
    # A fresh runtime must be able to read the result without a selected queue or an in-memory cursor.
    with TestClient(create_app(AppConfig(data_dir=tmp_path))) as fresh:
        token = fresh.post('/api/v1/auth/login', json={
            'username': 'context-admin', 'password': 'context-password-2026'}).json()['access_token']
        [reopened] = fresh.get('/api/v1' + GROUPED, headers={'Authorization': f'Bearer {token}'}).json()
        assert reopened['id'] == second['id'] and reopened['queue_progress'] == expected
    for search in ('First batch', 'A001', 'A005', 'Five Rocks'):
        [row] = call(GROUPED + '&search=' + search)
        assert row['id'] == second['id'] and row['queue_progress'] == expected
    assert call(f"{TASKS}/{first['id']}")['queue_progress'] == expected
    raw = call(GROUPED + f"&queue_id={queue['id']}")
    assert [t['id'] for t in raw] == [second['id'], first['id']]
    assert call(GROUPED + f"&queue_id={queue['id']}&limit=1&offset=1") == raw[1:]
    assert call(GROUPED + '&sample_session_id=' + old_session) == raw[1:]
    third = _prepare(call, reopened, queue, queue['items'][2])
    assert third['status'] == 'draft' and third['sample_name'] == 'A003'
    assert third['excitation_condition']['sample_session_id'] == second['excitation_condition']['sample_session_id']
    assert call(GROUPED)[0]['queue_progress']['resume_task_id'] == third['id']
    temporary = call(SESSIONS, {'name': 'Free row', 'naming_mode': 'post'})
    warmup = call(TASKS, {'name': 'Warmup', 'sample_kind': 'preheat'})
    assert 'queue_progress' not in call(f"{TASKS}/{warmup['id']}")
    assert call(TASKS + '?task_kind=sample&limit=1')[0]['id'] == warmup['id']
    assert [row['id'] for row in call(GROUPED + '&limit=2')] == [temporary['id'], third['id']]
    assert not call(GROUPED + '&limit=1&offset=2')
    assert 'queue_progress' not in call(f"{TASKS}/{temporary['id']}")
    assert client.delete(f"/api/v1{TASKS}/{second['id']}", headers=headers).status_code == 204
    [remaining] = call(GROUPED + '&search=A001')
    assert remaining['queue_progress'] == {**expected, 'completed': 1, 'next_item_id': queue['items'][1]['id'],
                                           'next_sample_name': 'A002', 'resume_task_id': first['id']}
    assert 'queue_progress' not in call(f"{TASKS}/{second['id']}")
    assert [row['id'] for row in call(GROUPED + '&search=Second batch&queue_id=' + str(queue['id']))] == [third['id']]


def test_queue_prefers_partial_owner_stops_retests_and_skips_completed_numbers(client_state):
    _, _, _, call, _ = client_state
    queue = _queue(call, [1, 2, 0])
    first = call(SESSIONS, {'name': 'Original'})
    second = _prepare(call, first, queue, queue['items'][1])
    stale = call(SESSIONS, {'name': 'Another draft'})
    partial = _one_repeat(call, second)
    assert partial['status'] == 'between_repeats'
    [row] = call(GROUPED)
    assert row['id'] == second['id']
    assert row['queue_progress']['completed'] == 0 and row['queue_progress']['next_sample_name'] == 'A002'
    assert row['queue_progress']['resume_task_id'] == second['id']
    _one_repeat(call, partial)
    [row] = call(GROUPED)
    assert row['id'] == stale['id'] and row['queue_progress']['completed'] == 1
    path = f"{TASKS}/{stale['id']}"
    call(path + '/start', {})
    assert call(GROUPED)[0]['queue_progress']['resume_task_id'] is None
    call(path + '/stop', {})
    [stopped] = call(GROUPED)
    assert stopped['status'] == 'stopped' and stopped['queue_progress']['resume_task_id'] is None
    retry = call(path + '/retest', {})
    [row] = call(GROUPED)
    assert row['id'] == retry['id'] == row['queue_progress']['resume_task_id']
    finished = _one_repeat(call, retry)
    [row] = call(GROUPED)
    assert row['id'] == finished['id']
    assert row['queue_progress'] == {'queue_name': queue['name'], 'completed': 2, 'total': 2, 'task_count': 4,
                                     'next_item_id': None, 'next_sample_name': None, 'resume_task_id': None}
    call(f"{TASKS}/{finished['id']}/discard", {'reason': '异常结果'})
    assert 'queue_progress' not in call(f"{TASKS}/{finished['id']}")
    [remaining] = call(GROUPED)
    assert remaining['queue_progress']['completed'] == 1 and remaining['queue_progress']['task_count'] == 3
