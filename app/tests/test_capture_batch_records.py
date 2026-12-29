"""Cross-task numbering is scoped to the exact captured batch and visible revision."""
from tests.test_sample_current_context import client_state


def test_batch_numbering_isolated_and_revision_bound(client_state):
    client, _, headers, call, _ = client_state
    profile = call('/devices/profiles')[0]
    call('/devices/current', {'profile_id': profile['id']}, 'PUT')
    queue = call('/sample-queues', {'name': 'Batch records', 'items': [
        {'pre_name': 'Q001', 'repeats': 2}, {'pre_name': '', 'repeats': 0}, {'pre_name': 'Q002', 'repeats': 1},
    ]})
    call('/sample-queues/current', {'queue_id': queue['id']}, 'PUT')
    first = call('/acquisitions/sample-sessions', {'name': 'Run'})
    base = '/acquisitions/tasks/'

    def finish(task):
        path = base + str(task['id'])
        call(path + '/start', {})
        for _ in range(12):
            result = call(path + '/step', {})
            if result['status'] == 'completed':
                return result
        raise AssertionError(result['status'])

    first = finish(first)
    session = first['excitation_condition']['sample_session_id']
    path = '/spectra/sample-numbers?group=session:' + session
    snapshot = call(path)
    assert [(r['sample_name'], r['sample_no']) for r in snapshot['records']] == [('Q001', 1)] * 2
    second = call(base + str(first['id']) + '/queue-sample', {
        'queue_id': queue['id'], 'queue_item_id': queue['items'][2]['id'], 'sample_name': 'Q002', 'repeat_count': 1,
    })
    call(base + str(second['id']) + '/start', {})
    call(base + str(second['id']) + '/stop', {})
    assert call(path) == snapshot
    retry = finish(call(base + str(second['id']) + '/retest', {}))
    assert retry['name'] != first['name']
    assert retry['excitation_condition']['sample_session_id'] == session
    assert client.put('/api/v1' + path, headers=headers, json={
        'revision': snapshot['revision'], 'entries': [],
    }).status_code == 409
    snapshot = call(path)
    assert [(r['sample_name'], r['sample_no']) for r in snapshot['records']] == [('Q001', 1), ('Q001', 1), ('Q002', 2)]
    duplicate = finish(call('/acquisitions/sample-sessions', {
        'name': 'Run', 'naming_mode': 'post', 'confirmed_existing_task_id': second['id'],
    }))
    other = '/spectra/sample-numbers?group=session:' + duplicate['excitation_condition']['sample_session_id']
    assert other != path
    assert call(other)['records'][0]['sample_no'] == -1
    assert call(path) == snapshot
    group = f"session:{session}:{first['method_version_id']}:{first['storage_mode']}"
    files = call('/spectra/files?kind=sample')
    assert [(row['key'], row['record_count']) for row in files if row['key'] == group] == [(group, 3)]
    assert len([row for row in files if row['key'].startswith('session:')]) == 2
    records = '/spectra/records?group=' + group
    page = call(records + '&limit=2') + call(records + '&limit=2&offset=2')
    assert [row['id'] for row in page] == [row['record_id'] for row in snapshot['records']]
    assert [row['sample_no'] for row in page] == [1, 1, 2]
    assert all(row['file_group_key'] == group for row in page)
    assert call(f"/spectra/records?group=task:{retry['id']}") == page[2:]
    group_numbers = '/spectra/sample-numbers?group=' + group
    assert call(group_numbers) == snapshot
    named = call(group_numbers, {'revision': snapshot['revision'],
                        'entries': [{'name': 'R01', 'repeats': 2}, {'name': 'R02', 'repeats': 1}]}, 'PUT')
    assert call(path) == named
    assert call('/spectra/sample-numbers?group=task:' + str(retry['id']))['records'][0]['sample_name'] == 'R02'
    cleared = call(path, {'revision': named['revision'], 'entries': []}, 'PUT')
    assert call(path) == cleared
    assert all(r['sample_name'] is None and r['sample_no'] == 0 for r in cleared['records'])
    assert call(other)['records'][0]['sample_no'] == -1
    assert call(base + str(first['id']))['samples'] == first['samples']
    assert call(base + str(retry['id']))['samples'] == retry['samples']
