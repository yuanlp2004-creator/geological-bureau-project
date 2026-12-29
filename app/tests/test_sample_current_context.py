"""Number-only acquisition must use the explicit current selections, never list order."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.config import AppConfig
from backend.main import create_app
from backend.modules.acquisition import open_sample
from backend.upgrade import prepare_database_upgrade
from backend.modules.devices import DeviceError
from backend.modules.devices.service import DeviceService
from backend.modules.sample_queues import SampleQueueService


@pytest.fixture
def client_state(tmp_path):
    app = create_app(AppConfig(data_dir=tmp_path))
    with TestClient(app) as client:
        client.post('/api/v1/auth/bootstrap', json={'username': 'context-admin', 'password': 'context-password-2026'})
        token = client.post('/api/v1/auth/login', json={'username': 'context-admin', 'password': 'context-password-2026'}).json()['access_token']
        headers = {'Authorization': f'Bearer {token}'}
        def call(url, body=None, verb=None):
            response = client.request(verb or ('GET' if body is None else 'POST'), '/api/v1' + url, headers=headers, json=body)
            assert response.status_code < 300, response.text
            return response.json()
        for name in ('other-method', 'current-method'):
            method = call('/methods', {'name': name, 'conditions': {'frame_count': 2, 'dark_frame_count': 0,
                'pre_excitation_seconds': 1, 'sampling_period_seconds': 1, 'selected_ccds': [0],
                'exposure_mode': 'simple_mean', 'angle_exposures': [{'angle_deg': 0, 'storage_mode': 'averaged', 'start_frame': 1, 'end_frame': 2}]}})
            call(f"/methods/{method['id']}/lines", json.loads(Path(__file__).with_name('fixtures').joinpath('station17-line.json').read_text('utf-8')))
            call(f"/methods/{method['id']}/publish", {})
        call('/methods/current', {'method_id': method['id']})
        yield client, app.state.runtime, headers, call, method


def select_context(call):
    profile = call('/devices/profiles', {'name': 'chosen-second-device'})
    call('/devices/current', {'profile_id': profile['id']}, 'PUT')
    call('/sample-queues', {'name': 'other-list', 'items': [{'pre_name': 'OTHER', 'repeats': 1}]})
    queue = call('/sample-queues', {'name': 'chosen-list', 'name_length': 20,
        'items': [{'pre_name': 'A1234567890123456789', 'repeats': 3}, {'pre_name': 'S1', 'repeats': 2}]})
    call('/sample-queues/current', {'queue_id': queue['id']}, 'PUT')
    return profile, queue


def _one_repeat(call, task):
    url = f"/acquisitions/tasks/{task['id']}"
    call(url + '/start', {})
    for _ in range(12):
        result = call(url + '/step?single_repeat=true', {})
        if result['status'] in {'between_repeats', 'completed'}:
            return result
    pytest.fail(result['status'])


def test_skipped_rows_never_start_and_queue_completion_tracks_edits(client_state):
    client, runtime, headers, call, method = client_state
    select_context(call)
    service = runtime.sample_queue_service()
    queue = service.create("跳过零次", [{"pre_name": name, "repeats": count}
                                      for name, count in [("", 0), ("NamedZero", 0), ("Ready", 1)]], None)
    qid = queue["id"]
    call("/sample-queues/current", {"queue_id": qid}, "PUT")
    assert call("/acquisitions/sample-context")["item"]["name"] == "Ready"
    for row in queue["items"][:2]:
        result = client.post("/api/v1/acquisitions/tasks", headers=headers, json={
            "method_id": method["id"], "queue_id": qid, "queue_item_id": row["id"]})
        assert result.status_code == 409 and result.json()["detail"]["code"] == "queue_item_skipped"
    completed = _one_repeat(call, call("/acquisitions/sample-sessions", {"name": "零次占位"}))
    assert completed["status"] == "completed"
    assert service.get(qid)["status"] == "completed"
    exhausted = client.get("/api/v1/acquisitions/sample-context", headers=headers)
    assert exhausted.status_code == 422 and "0 次" in exhausted.json()["detail"]["message"]
    changed = service.update(qid, [*queue["items"], {"pre_name": "N", "repeats": 1}], None)
    assert changed["status"] == "ready"
    assert call("/acquisitions/sample-context")["item"]["name"] == "N"
    assert service.delete_item(qid, changed["items"][-1]["id"], None)["status"] == "completed"
    with runtime.database.read() as db:
        assert db.execute("SELECT status FROM sample_queues WHERE id=?", (qid,)).fetchone()[0] == "completed"


def test_temporary_identity_uses_method_standards_without_treating_s_prefix_as_a_standard(client_state):
    _, _, _, call, method = client_state
    select_context(call)
    url = f"/methods/{method['id']}"
    lid = call(url)["version"]["lines"][1]["id"]
    line = json.loads(Path(__file__).with_name("fixtures").joinpath("station17-line.json").read_text("utf-8"))
    line["standard_points"][2].update(name="RM1", active=False)
    call(url + "/save", {"conditions": {"sample_repeats": 2, "standard_repeats": 3, "control_repeats": 4},
                         "line_edit": {"line_id": lid, "input": line}})
    for name, kind, repeat in [("SAMPLE", "test", 3), ("S-03", "test", 3), ("D13-4", "test", 4),
                               ("rm1", "standard", 2), ("S9", "standard", 3), ("S99", "test", 3)]:
        task = call("/acquisitions/tasks", {"name": name, "method_id": method["id"], "sample_name": name})
        assert (task["sample_kind"], task["repeat_count"]) == (kind, repeat)


def _measured_groups(call, draft):
    base = f"/analyses/runs/{draft['id']}"
    search = base + '/spectra/0/calibration'
    # This two-frame simulator fixture has its true local maxima at 758 and 906.
    # Explicitly centre both lines rather than relying on an edge of the scan.
    lines = call(search + '?scope=all&measurement_passes=1')['positions']
    reference = {row['line_id']: 758 for row in lines if row['line_type'] == 'baseline'}
    all_points = {**reference, **{row['line_id']: 906 for row in lines if row['line_type'] == 'analysis'}}
    def key(scope, points):
        preview = call(search + '/preview?scope=' + scope + '&measurement_passes=1', {'search_points': points})
        assert preview['measurement_ready'], preview['positions']
        return preview['source_key']
    run = call(base + '/start', {'calibration': {
        'sample_position': 0, 'reference_search_points': reference, 'lines_search_points': all_points, 'passes': 1,
        'reference_source_key': key('reference', reference), 'lines_source_key': key('all', all_points),
    }})
    for _ in range(12):
        if run['status'] != 'running':
            break
        run = call(base + '/step', {})
    assert run['status'] == 'completed'
    return call(base + '/quality/recalculate', {})['quality']['latest_snapshot']['groups']


def test_queue_repeat_owner_blocks_another_session_and_old_draft_until_explicit_retest(client_state):
    client, runtime, headers, call, _ = client_state
    _, queue = select_context(call)
    sessions = '/acquisitions/sample-sessions'
    original = call(sessions, {'name': '保留原始重复'})
    other = call(sessions, {'name': '较早准备的草稿'})
    batch = runtime.work_files.default / '保留原始重复.cdt'
    blank = runtime.work_files.default / '较早准备的草稿.cdt'
    assert batch.is_file() and blank.is_file()
    empty = blank.read_bytes()
    pending = _one_repeat(call, original)
    assert pending['status'] == 'between_repeats'
    captured = [pending['samples'][0]['id']]
    def check_batch():
        assert set(runtime.work_files.default.iterdir()) == {batch, blank}
        assert blank.read_bytes() == empty
        assert open_sample(runtime.database, batch, None)['sample_ids'] == captured
    check_batch()
    path = f"/acquisitions/tasks/{original['id']}"
    for url, body in [(sessions, {'name': '另测'}), (f"/acquisitions/tasks/{other['id']}/start", {})]:
        blocked = client.post('/api/v1' + url, headers=headers, json=body)
        assert blocked.status_code == 409
        detail = blocked.json()['detail']
        assert detail['code'] == 'queue_item_in_progress' and detail['details']['task_id'] == original['id']
    assert call(path + '/stop', {})['status'] == 'between_repeats'
    continued = _one_repeat(call, pending)
    assert continued['completed_repeats'] == 2
    captured.append(continued['samples'][-1]['id'])
    check_batch()
    retry = call(path + '/retest', {})
    assert retry['status'] == 'draft' and retry['samples'] == [] and retry['queue_item_id'] == queue['items'][0]['id']
    assert call(path)['status'] == 'stopped' and call(path)['samples'] == continued['samples']
    check_batch()
    assert not call('/sample-queues/current')['items'][0]['spectrum_hash']
    assert client.post('/api/v1' + path + '/start', headers=headers).status_code == 409
    for _ in range(3):
        retry = _one_repeat(call, retry)
        captured.append(retry['samples'][-1]['id'])
        check_batch()
    assert retry['status'] == 'completed' and retry['completed_repeats'] == 3
    assert call('/sample-queues/current')['items'][0]['spectrum_hash'] == retry['result_sha256']
    row = queue['items'][1]
    following = call(f"/acquisitions/tasks/{retry['id']}/queue-sample", {
        'queue_id': queue['id'], 'queue_item_id': row['id'], 'sample_name': row['pre_name'], 'repeat_count': row['repeats'],
    })
    for _ in range(row['repeats']):
        following = _one_repeat(call, following)
        captured.append(following['samples'][-1]['id'])
        check_batch()
    assert call('/sample-queues/current')['status'] == 'completed'


def test_legacy_partial_queue_conflict_can_stop_without_overwriting_winner(client_state):
    client, runtime, headers, call, _ = client_state
    _, queue = select_context(call)
    pending = _one_repeat(call, call('/acquisitions/sample-sessions', {'name': '历史续测'}))
    path = f"/acquisitions/tasks/{pending['id']}"
    with runtime.database.write() as db:
        SampleQueueService(runtime.database).attach_acquisition(queue['id'], queue['items'][0]['id'], 'b' * 64,
                                                               None, connection=db)
    for action in ('/start', '/step', '/retest'):
        blocked = client.post('/api/v1' + path + action, headers=headers)
        assert blocked.status_code == 409 and blocked.json()['detail']['code'] == 'queue_item_already_acquired'
    stopped = call(path + '/stop', {})
    assert stopped['status'] == 'stopped' and '已结束未完成的重复' in stopped['last_message']
    assert stopped['samples'] == pending['samples']
    assert call('/sample-queues/current')['items'][0]['spectrum_hash'] == 'b' * 64


def test_deleted_unnamed_successor_does_not_block_new_draft_or_duplicate_on_retry(client_state):
    client, _, headers, call, _ = client_state
    select_context(call)
    first = _one_repeat(call, call('/acquisitions/sample-sessions', {'name': '临时', 'naming_mode': 'post'}))
    advance = f"/acquisitions/tasks/{first['id']}/next-unnamed"
    second = _one_repeat(call, call(advance, {}))
    blocked = client.post('/api/v1' + advance, headers=headers)
    assert blocked.status_code == 409 and blocked.json()['detail']['code'] == 'unnamed_sample_advanced'
    assert client.delete(f"/api/v1/acquisitions/tasks/{second['id']}", headers=headers).status_code == 204
    next_draft = call(advance, {})
    assert next_draft['id'] > second['id'] and next_draft['status'] == 'draft'
    assert call(advance, {})['id'] == next_draft['id']
    assert [r['id'] for r in call('/acquisitions/tasks?include_discarded=false')] == [next_draft['id'], first['id']]


def test_confirmed_capture_numbers_freeze_identity_and_repeats_only_for_new_runs(client_state):
    client, runtime, headers, call, _ = client_state
    select_context(call)
    sessions = '/acquisitions/sample-sessions'
    first = _one_repeat(call, call(sessions, {'name': '后编号', 'naming_mode': 'post'}))
    second = _one_repeat(call, call(f"/acquisitions/tasks/{first['id']}/next-unnamed", {}))
    ids = [task['samples'][0]['id'] for task in (first, second)]
    payload = {'acquisition_sample_ids': ids}
    run = '/analyses/runs'
    before = call(run, payload)
    assert [item['sample_name'] for item in before['samples']] == ['', '']
    numbers = '/spectra/sample-numbers?group=session:' + first['excitation_condition']['sample_session_id']
    def save(entries):
        call(numbers, {'revision': call(numbers)['revision'], 'entries': entries}, 'PUT')
    save([{'name': 'U1', 'repeats': 2}])
    assert len(call('/acquisitions/tasks?include_discarded=false&search=U1')) == 2
    assert all(s['sample_name'] == 'U1' for s in runtime.acquisition_service().spectrum_records())
    assert {r['id'] for r in call('/spectra/records') if r['sample_name'] == 'U1' and r['sample_name_original'] == ''} == {
        f'sample:{i}' for i in ids}
    detail = call(f'/spectra/sample:{ids[0]}?detail=summary')
    assert detail['sample_name'] == 'U1' and detail['sample_name_original'] == ''
    samples = {s['id']: s for s in call('/analyses/options')['samples']}
    confirmation = [{key: samples[i][key] for key in ('sample_name', 'number_position', 'number_group')} for i in ids]
    assert all(samples[i]['sample_name'] == 'U1' and samples[i]['sample_name_original'] == '' for i in ids)
    grouped = call(run, {**payload, 'confirmed_capture_numbers': confirmation})
    frozen = grouped['input_snapshot']
    assert frozen['sample_numbering']['entries'] == [{'name': 'U1', 'repeats': 2}]
    assert [(s['name'], s['sample_group_position'], s['numbered_repeat_index']) for s in frozen['samples']] == [
        ('U1', 0, 0), ('U1', 0, 1)]
    group, = _measured_groups(call, grouped)
    assert group['sample_name'] == 'U1' and group['statistics']['effective_count'] == 2
    assert [m['repeat_index'] for m in group['members']] == [0, 1]
    save([{'name': 'S1', 'repeats': 1}, {'name': 'X', 'repeats': 1}])
    samples = {s['id']: s for s in call('/analyses/options')['samples']}
    assert samples[ids[0]]['sample_kind'] == 'standard' and samples[ids[1]]['sample_kind'] == 'normal'
    stale = client.post('/api/v1' + run, headers=headers, json={**payload, 'confirmed_capture_numbers': confirmation})
    assert stale.status_code == 409 and stale.json()['detail']['code'] == 'analysis_capture_number_changed'
    current_run = call(run, payload)
    current = current_run['input_snapshot']['samples']
    assert [(s['name'], s['numbered_kind'], s['sample_group_position']) for s in current] == [
        ('S1', 'standard', 0), ('X', 'normal', 1)]
    assert [(g['sample_name'], g['sample_kind']) for g in _measured_groups(call, current_run)] == [
        ('S1', 'standard'), ('X', 'normal')]
    explicit = call(run, {**payload, 'sample_numbering': [{'name': 'R', 'repeats': 2}]})
    assert [s['name'] for s in explicit['input_snapshot']['samples']] == ['R', 'R']
    assert [s['capture_name'] for s in explicit['input_snapshot']['samples']] == ['S1', 'X']
    assert all(s['sample_name_original'] == '' for s in explicit['input_snapshot']['samples'])
    assert call(f"{run}/{grouped['id']}")['input_snapshot'] == frozen
    assert call(f"{run}/{before['id']}")['input_snapshot'] == before['input_snapshot']
    assert call(f"/acquisitions/tasks/{first['id']}")['samples'] == first['samples']
    assert call(f"/spectra/sample-numbers?group=task:{first['id']}")['records'][0]['sample_name'] == 'S1'
    save([{'name': '', 'repeats': 0}, {'name': 'X', 'repeats': 1}])
    cleared = call(run, payload)
    assert [(s['sample_name'], s['acquisition_sample_id']) for s in cleared['samples']] == [('X', ids[1])]
    assert cleared['input_snapshot']['sample_numbering'] == {
        'entries': [{'name': '', 'repeats': 0}, {'name': 'X', 'repeats': 1}], 'source_sample_ids': ids}
    group, = _measured_groups(call, cleared)
    assert group['sample_name'] == 'X' and group['sample_group_position'] == 1
    rejected = client.post('/api/v1' + run, json={'acquisition_sample_ids': ids[:1]}, headers=headers)
    assert rejected.status_code == 422 and rejected.json()['detail']['code'] == 'analysis_sample_names_required'


def test_upgrade_v37_keeps_original_labels_and_later_corrections(client_state):
    _, runtime, _, call, _ = client_state
    select_context(call)
    task = _one_repeat(call, call('/acquisitions/sample-sessions', {'name': '升级保留样号'}))
    sample = task['samples'][0]
    key = f"sample:{sample['id']}"
    db = runtime.database
    with db.write() as con:
        con.execute('DROP TABLE acquisition_sample_numbers')
        con.execute('DELETE FROM schema_migrations WHERE version>=38')
        con.execute("INSERT INTO spectrum_viewer_sample_numbers VALUES (?, 'S1', 1)", (key,))
        con.execute("INSERT INTO spectrum_viewer_sample_numbers VALUES ('raw:1', 'RAW', 1)")
    upgrade = prepare_database_upgrade(db.path)
    assert upgrade['status'] == 'upgraded' and upgrade['from_schema_version'] == 37
    with closing(sqlite3.connect(upgrade['backup_path'])) as backup:
        assert backup.execute("PRAGMA integrity_check").fetchone()[0] == 'ok'
        assert backup.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 37
        assert backup.execute('SELECT number_name FROM spectrum_viewer_sample_numbers WHERE record_key=?', (key,)).fetchone()[0] == 'S1'
        assert not backup.execute("SELECT name FROM sqlite_schema WHERE name='acquisition_sample_numbers'").fetchone()
    url = f"/spectra/sample-numbers?group=task:{task['id']}"
    assert call(url)['records'][0]['sample_name'] == 'S1'
    payload = {'acquisition_sample_ids': [sample['id']]}
    result = call('/analyses/runs', payload)['input_snapshot']['samples'][0]
    assert result['name'] == 'S1' and result['numbered_kind'] == 'standard'
    assert result['sample_name_original'] == sample['sample_name']
    call(url, {'revision': call(url)['revision'], 'entries': [{'name': 'U7', 'repeats': 1}]}, 'PUT')
    assert prepare_database_upgrade(db.path)['status'] == 'not_required'
    db.initialize()
    assert call(url)['records'][0]['sample_name'] == 'U7'
    assert call('/analyses/runs', payload)['input_snapshot']['samples'][0]['name'] == 'U7'
    with db.read() as con:
        assert con.execute('SELECT number_name FROM spectrum_viewer_sample_numbers WHERE record_key=?', (key,)).fetchone()[0] == 'S1'
        assert con.execute('SELECT COUNT(*) FROM acquisition_sample_numbers').fetchone()[0] == 1
        assert con.execute("SELECT number_name FROM spectrum_viewer_sample_numbers WHERE record_key='raw:1'").fetchone()[0] == 'RAW'
        assert con.execute('PRAGMA foreign_key_check').fetchall() == []
        assert con.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'


def test_number_only_uses_current_sources_and_keeps_task_snapshot(client_state):
    client, runtime, headers, call, method = client_state
    profile, queue = select_context(call)
    name = '本次摄谱数据编号_20261105_1630'
    task = call('/acquisitions/sample-sessions', {'name': name})
    assert task['name'] == name and task['sample_name'] == queue['items'][0]['pre_name']
    assert task['method_id'] == method['id'] and task['device_profile_id'] == profile['id']
    assert task['queue_id'] == queue['id'] and task['repeat_count'] == 3 and task['name_length'] == 20
    assert task['burn_frame_count'] == 2 and task['dark_frame_count'] == 0
    other = next(item for item in call('/methods') if item['id'] != method['id'])
    call('/methods/current', {'method_id': other['id']})
    assert call(f"/acquisitions/tasks/{task['id']}")['method_id'] == method['id']
    assert DeviceService(runtime.database).current_profile()['id'] == profile['id']
    assert SampleQueueService(runtime.database).current_queue()['id'] == queue['id']
    assert client.post('/api/v1/acquisitions/sample-sessions', headers=headers,
                       json={'name': 'override', 'method_id': other['id']}).status_code == 422


def test_prepare_queued_sample_preserves_legacy_sam_and_never_starts(client_state, tmp_path):
    client, runtime, headers, call, method = client_state
    profile, _ = select_context(call)
    sam = tmp_path / 'queue.sam'
    sam.write_bytes(b'A000000001\t1\r\nS1\t2\r\nD2\t3\r\n')
    queue = SampleQueueService(runtime.database).import_sam(sam, None, "legacy")
    assert queue['name_length'] == 10
    call('/sample-queues/current', {'queue_id': queue['id']}, 'PUT')
    first = call('/acquisitions/sample-sessions', {'name': 'batch-1', 'anomaly_policy': 'manual', 'retry_limit': 1})
    endpoint = f"/acquisitions/tasks/{first['id']}/queue-sample"
    next_row = {'queue_id': queue['id'], 'queue_item_id': queue['items'][1]['id'],
                'sample_name': 'S1', 'repeat_count': 2}
    before = len(call('/acquisitions/tasks'))
    for change in ({'sample_name': 'S2'}, {'repeat_count': 1}):
        mismatch = client.post('/api/v1' + endpoint, headers=headers, json={**next_row, **change})
        assert mismatch.status_code == 409 and mismatch.json()['detail']['code'] == 'queue_selection_changed'
    assert len(call('/acquisitions/tasks')) == before
    second = call(endpoint, next_row)
    assert second['status'] == 'draft' and not second['samples'] and second['completed_repeats'] == 0
    assert second['sample_name'] == 'S1' and second['repeat_count'] == 2 and second['sample_kind'] == 'standard'
    assert second['device_profile_id'] == profile['id'] and second['method_id'] == method['id']
    assert second['excitation_condition'] == first['excitation_condition'] and second['name_length'] == 10
    assert call(endpoint, next_row)['id'] == second['id']
    assert len(call('/acquisitions/tasks')) == before + 1
    assert all(not row['spectrum_hash'] for row in call('/sample-queues/current')['items'])


def test_missing_context_does_not_select_first_or_create_task(client_state):
    client, _, headers, call, _ = client_state
    before = len(call('/acquisitions/tasks'))
    response = client.post('/api/v1/acquisitions/sample-sessions', headers=headers, json={'name': 'number'})
    assert response.status_code == 422 and response.json()['detail']['code'] == 'current_device_required'
    profile = call('/devices/profiles')[0]
    call('/devices/current', {'profile_id': profile['id']}, 'PUT')
    response = client.post('/api/v1/acquisitions/sample-sessions', headers=headers, json={'name': 'number'})
    assert response.status_code == 422 and response.json()['detail']['code'] == 'current_sample_queue_required'
    assert len(call('/acquisitions/tasks')) == before
    assert client.post('/api/v1/acquisitions/sample-sessions', headers=headers, json={'name': '   '}).status_code == 422
    assert client.post('/api/v1/acquisitions/sample-sessions', headers=headers, json={'name': 'bad/name'}).status_code == 422


def test_post_named_session_continues_only_after_completion_and_never_claims_a_queue(client_state):
    client, runtime, headers, call, method = client_state
    endpoint = '/acquisitions/sample-sessions'
    payload = {'name': '临时摄谱', 'naming_mode': 'post', 'anomaly_policy': 'stop', 'retry_limit': 1}
    assert client.post('/api/v1' + endpoint, headers=headers, json=payload).json()['detail']['code'] == 'current_device_required'
    profile = call('/devices/profiles')[0]
    call('/devices/current', {'profile_id': profile['id']}, 'PUT')
    first = call(endpoint, payload)
    session_id = first['excitation_condition']['sample_session_id']
    assert len(session_id) == 32
    assert first['queue_id'] is None and first['queue_item_id'] is None
    assert first['naming_mode'] == 'post' and first['sample_name'] == '' and first['repeat_count'] == 1
    assert first['method_id'] == method['id'] and first['device_profile_id'] == profile['id']
    path = f"/acquisitions/tasks/{first['id']}"
    advance = path + '/next-unnamed'
    assert client.post('/api/v1' + advance, headers=headers).status_code == 409
    call(path + '/start', {})
    for _ in range(3):
        saved = call(path + '/step', {})
    assert saved['status'] == 'completed' and len(saved['samples']) == 1
    sample = saved['samples'][0]
    assert sample['sample_name'] == '' and sample['finalized'] and sample['bands']
    named = call(f"{path}/samples/{sample['id']}/rename", {'post_name': 'R001'})
    assert named['sample_name'] == 'R001' and named['samples'][0]['bands'] == sample['bands']
    original = call(path)

    # Changing the current method, device or queue cannot redirect a pending advance.
    _, queue = select_context(call)
    other = next(item for item in call('/methods') if item['id'] != method['id'])
    call('/methods/current', {'method_id': other['id']})
    pending, _ = runtime.device_ownership.reserve('alignment', profile, 'stop_unconfirmed')
    try:
        blocked = client.post('/api/v1' + advance, headers=headers)
        assert blocked.status_code == 409 and blocked.json()['detail']['code'] == 'acquisition_task_busy'
        assert len(call('/acquisitions/tasks')) == 1
    finally:
        runtime.device_ownership.release(pending)
    second = call(advance, {})
    assert second['status'] == 'draft' and not second['samples'] and second['id'] != first['id']
    assert second['sample_name'] == '' and second['queue_id'] is None
    for key in ('name', 'method_version_id', 'device_profile_id', 'naming_mode', 'turns', 'excitation_condition'):
        assert second[key] == first[key], key
    assert call(advance, {})['id'] == second['id']
    assert call(path) == original
    second_path = f"/acquisitions/tasks/{second['id']}"
    call(second_path + '/start', {})
    assert client.post('/api/v1' + advance, headers=headers).status_code == 409
    call(second_path + '/stop', {})
    assert client.post('/api/v1' + second_path + '/next-unnamed', headers=headers).status_code == 409
    retry = call(second_path + '/retest', {})
    assert retry['status'] == 'draft' and retry['excitation_condition'] == first['excitation_condition']
    assert retry['naming_mode'] == 'post' and retry['queue_id'] is None
    assert client.post('/api/v1' + second_path + '/retest', headers=headers).json()['detail']['code'] == 'sample_retest_exists'
    assert client.post('/api/v1' + advance, headers=headers).status_code == 409
    assert len(call('/acquisitions/tasks')) == 3
    retry_path = f"/acquisitions/tasks/{retry['id']}"
    call(retry_path + '/start', {})
    for _ in range(3):
        completed = call(retry_path + '/step', {})
    assert completed['status'] == 'completed' and completed['samples'][0]['sample_name'] == ''
    assert call(path) == original
    call(retry_path + '/discard', {'reason': '验证已处置样品不能作为续拍来源'})
    assert client.post('/api/v1' + retry_path + '/next-unnamed', headers=headers).status_code == 409
    independent = call(endpoint, {**payload, 'name': '有队列也可临时摄谱'})
    assert independent['queue_id'] is None and independent['excitation_condition']['sample_session_id'] != session_id
    current = call('/sample-queues/current')
    assert current['id'] == queue['id'] and all(not row['spectrum_hash'] for row in current['items'])
    with runtime.database.read() as db:
        audits = [json.loads(row[0]) for row in db.execute(
            "SELECT details_json FROM audit_events WHERE action='acquisition.task.create' ORDER BY id")]
    assert [entry['sample_session_id'] for entry in audits[:3]] == [session_id] * 3
    assert all(entry['naming_mode'] == 'post' for entry in audits)


def test_clear_queue_prepares_one_unbound_draft_and_keeps_named_repeats(client_state):
    client, runtime, headers, call, _ = client_state
    profile, queue = select_context(call)
    base = '/acquisitions/tasks/'
    first = call('/acquisitions/sample-sessions', {'name': '先清除再摄谱', 'anomaly_policy': 'manual'})
    first_path = base + str(first['id'])
    next_unnamed = first_path + '/next-unnamed'
    cleared = f"{next_unnamed}?cleared_after_task_id={first['id']}"
    assert client.post('/api/v1' + next_unnamed, headers=headers).status_code == 409
    pending, _ = runtime.device_ownership.reserve('alignment', profile, 'stop_unconfirmed')
    try:
        blocked = client.post('/api/v1' + cleared, headers=headers)
        assert blocked.status_code == 409 and blocked.json()['detail']['code'] == 'acquisition_task_busy'
    finally:
        runtime.device_ownership.release(pending)
    other = call(first_path + '/queue-sample', {
        'queue_id': queue['id'], 'queue_item_id': queue['items'][1]['id'], 'sample_name': 'S1', 'repeat_count': 2,
    })
    # A lost request cannot hijack a newer queue draft or advance an unrelated batch.
    assert client.post('/api/v1' + cleared, headers=headers).status_code == 409
    foreign = call('/acquisitions/sample-sessions', {'name': '独立批次'})
    assert client.post(f"/api/v1{next_unnamed}?cleared_after_task_id={foreign['id']}", headers=headers).status_code == 409
    assert len(call('/acquisitions/tasks')) == 3
    original = {path: call(path) for path in (first_path, base + str(other['id']))}
    cleared = f"{next_unnamed}?cleared_after_task_id={other['id']}"
    temporary = call(cleared, {})
    assert temporary['status'] == 'draft' and not temporary['samples']
    assert temporary['queue_id'] is None and temporary['queue_item_id'] is None
    assert temporary['sample_name'] == '' and temporary['naming_mode'] == 'post' and temporary['repeat_count'] == 1
    for key in ('method_version_id', 'device_profile_id', 'turns', 'excitation_condition', 'name', 'name_length'):
        assert temporary[key] == first[key], key
    assert call(cleared, {})['id'] == temporary['id']
    for path, task in original.items():
        assert call(path) == task
    temp_path = base + str(temporary['id'])
    call(temp_path + '/start', {})
    for _ in range(3):
        result = call(temp_path + '/step', {})
    assert result['status'] == 'completed' and result['samples'][0]['sample_name'] == ''
    assert client.post('/api/v1' + cleared, headers=headers).status_code == 409
    assert call('/sample-queues/current')['items'] == queue['items']
    assert call(first_path + '/start', {})['repeat_count'] == 3
    for _ in range(12):
        result = call(first_path + '/step', {})
        if result['status'] == 'completed':
            break
    assert result['status'] == 'completed' and len(result['samples']) == 3
    assert call('/sample-queues/current')['items'][0]['spectrum_hash'] == result['result_sha256']
    assert call('/sample-queues/current')['items'][1]['spectrum_hash'] is None


def test_duplicate_sample_number_requires_confirmation_of_latest_match(client_state):
    client, _, headers, call, _ = client_state
    select_context(call)
    endpoint = '/acquisitions/sample-sessions'
    original = call(endpoint, {'name': 'Run-1'})
    response = client.post('/api/v1' + endpoint, headers=headers, json={'name': ' run-1 '})
    assert response.status_code == 409
    detail = response.json()['detail']
    assert detail['code'] == 'sample_session_number_exists'
    assert detail['details']['task_id'] == original['id']
    assert len(call('/acquisitions/tasks')) == 1

    accepted = call(endpoint, {'name': 'Run-1', 'confirmed_existing_task_id': original['id']})
    assert accepted['id'] != original['id']
    assert accepted['excitation_condition']['sample_session_id'] != original['excitation_condition']['sample_session_id']
    stale = client.post('/api/v1' + endpoint, headers=headers, json={
        'name': 'Run-1', 'confirmed_existing_task_id': original['id'],
    })
    assert stale.status_code == 409
    assert stale.json()['detail']['details']['task_id'] == accepted['id']
    assert call(f"/acquisitions/tasks/{original['id']}")['status'] == 'draft'
    assert len(call('/acquisitions/tasks')) == 2


def test_numbered_file_replacement_requires_confirmation_of_current_contents(client_state):
    client, runtime, headers, call, _ = client_state
    select_context(call)
    url = '/acquisitions/sample-sessions'
    params = {'name': '批号', 'naming_mode': 'post'}
    original = call(url, params)
    [path] = runtime.work_files.default.iterdir()
    assert path.name == '批号.cdt'
    def conflict(body):
        result = client.post('/api/v1' + url, headers=headers, json=body)
        assert result.status_code == 409
        return result.json()['detail']

    def confirmed():
        details = conflict(params)['details']
        assert details['replace_filename'] == path.name and details['task_id'] == original['id']
        return dict(params, confirmed_existing_task_id=original['id'],
                    replace_manifest_sha256=details['replace_manifest_sha256'])

    initial = path.read_bytes()
    stale = confirmed()
    assert path.read_bytes() == initial
    done = _one_repeat(call, original)
    recorded = path.read_bytes()
    assert recorded != initial
    assert conflict(stale)['code'] == 'sample_work_file_changed'
    assert path.read_bytes() == recorded and len(call('/acquisitions/tasks')) == 1
    new = call(url, confirmed())
    assert path.read_bytes() != recorded and list(path.parent.iterdir()) == [path]
    empty = client.post('/api/v1/settings/open-work-file', headers=headers,
                        json={'purpose': 'analysis', 'path': str(path)})
    assert empty.status_code == 422 and empty.json()['detail']['code'] == 'sample_work_file_empty'
    new = _one_repeat(call, new)
    assert open_sample(runtime.database, path, None)['sample_ids'] == [new['samples'][0]['id']]
    assert call(f"/acquisitions/tasks/{original['id']}")['samples'] == done['samples']
    assert list(path.parent.iterdir()) == [path]


def test_sample_sessions_own_their_drafts_even_with_matching_names_and_queue(client_state):
    client, _, headers, call, _ = client_state
    _, queue = select_context(call)
    endpoint = '/acquisitions/sample-sessions'
    first = call(endpoint, {'name': '重复编号'})
    second = call(endpoint, {'name': first['name'], 'confirmed_existing_task_id': first['id']})
    row = {'queue_id': queue['id'], 'queue_item_id': queue['items'][1]['id'], 'sample_name': 'S1', 'repeat_count': 2}
    drafts = [call(f"/acquisitions/tasks/{task['id']}/queue-sample", row) for task in (first, second)]
    assert drafts[0]['id'] != drafts[1]['id']
    assert all(draft['excitation_condition'] == task['excitation_condition'] for task, draft in zip((first, second), drafts))
    assert client.post(f"/api/v1/acquisitions/tasks/{first['id']}/next-unnamed", headers=headers).status_code == 409
    raw = call('/acquisitions/tasks', {'name': '直接建单', 'excitation_conditions': first['excitation_condition']})
    assert 'sample_session_id' not in raw['excitation_condition']


def test_profile_and_queue_changes_are_rejected_during_final_repeat(client_state):
    client, _, headers, call, _ = client_state
    profile, queue = select_context(call)
    task = call("/acquisitions/sample-sessions", {"name": "末次重复"})
    task_path = f"/acquisitions/tasks/{task['id']}"
    settings = f"/devices/profiles/{profile['id']}"
    rename = f"/sample-queues/{queue['id']}/items/{queue['items'][0]['id']}/rename"
    assert _one_repeat(call, task)["completed_repeats"] == 1
    assert _one_repeat(call, task)["completed_repeats"] == 2
    pending = client.patch("/api/v1" + settings, headers=headers, json={"enabled": False})
    assert pending.status_code == 409 and pending.json()["detail"]["code"] == "device_busy"
    call(task_path + "/start", {})
    active = client.patch("/api/v1" + settings, headers=headers, json={"transport": "serial"})
    assert active.status_code == 409 and active.json()["detail"]["code"] == "device_busy"
    call(settings, {"screen_width_mm": 512}, "PATCH")
    stale = client.post("/api/v1" + rename, headers=headers, json={"post_name": "S2"})
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "queue_item_in_use"
    for _ in range(12):
        result = call(task_path + "/step?single_repeat=true", {})
        if result["status"] == "completed":
            break
    assert result["status"] == "completed" and result["completed_repeats"] == 3
    saved = call("/sample-queues/current")["items"][0]
    assert saved["spectrum_hash"] == result["result_sha256"] and not saved["post_name"]
    assert saved["pre_name"] == result["sample_name"]
    assert all(s["sample_name"] == result["sample_name"] for s in result["samples"])
    call(settings, {"transport": "serial"}, "PATCH")
    history = call(task_path)["profile"]
    assert history["transport"] == "simulator" and history["screen_width_mm"] == 512


def test_standard_sample_changed_after_prepare_blocks_start_and_retest(client_state):
    client, runtime, headers, call, _ = client_state
    _, queue = select_context(call)
    first = call('/acquisitions/sample-sessions', {'name': '标准样复核'})
    item_id = queue['items'][1]['id']
    row = {'queue_id': queue['id'], 'queue_item_id': item_id, 'sample_name': 'S1', 'repeat_count': 2}
    prepare = f"/acquisitions/tasks/{first['id']}/queue-sample"
    standard = call(prepare, row)
    assert standard['sample_kind'] == 'standard'
    task = f"/acquisitions/tasks/{standard['id']}"
    rename = f"/sample-queues/{queue['id']}/items/{item_id}/rename"
    call(rename, {'post_name': 'S2'})
    for endpoint, data in [(prepare, row), (task + '/start', {})]:
        stale = client.post('/api/v1' + endpoint, headers=headers, json=data)
        assert stale.status_code == 409 and stale.json()['detail']['code'] == 'queue_selection_changed'
    assert call(task)['status'] == 'draft' and not call(task)['samples']
    call(rename, {'post_name': 'S1'})
    call(task + '/start', {})
    call(task + '/stop', {})
    call(rename, {'post_name': 'S2'})
    blocked = client.post('/api/v1' + task + '/retest', headers=headers)
    assert blocked.status_code == 409 and blocked.json()['detail']['code'] == 'queue_selection_changed'
    assert len(call('/acquisitions/tasks')) == 2 and runtime.device_ownership.snapshot() is None


def test_duplicate_number_checked_before_serial_test_and_rechecked_after_it(client_state, monkeypatch):
    client, runtime, headers, call, _ = client_state
    select_context(call)
    profile = call('/devices/profiles', {'name': 'probe-count', 'transport': 'serial', 'port': 4})
    call('/devices/current', {'profile_id': profile['id']}, 'PUT')
    probes = []
    endpoint = '/acquisitions/sample-sessions'

    def probe(profile_id, **kwargs):
        probes.append(profile_id)
        if len(probes) == 3:
            runtime.acquisition_service().create_task({'name': 'run-probe'})

    monkeypatch.setattr(runtime.devices_service(), 'test_connection', probe)
    first = call(endpoint, {'name': 'Run-Probe'})
    conflict = client.post('/api/v1' + endpoint, headers=headers, json={'name': ' run-probe '})
    assert conflict.status_code == 409 and conflict.json()['detail']['details']['task_id'] == first['id']
    assert probes == [profile['id']]
    second = call(endpoint, {'name': 'run-probe', 'confirmed_existing_task_id': first['id']})
    assert second['id'] != first['id'] and probes == [profile['id']] * 2
    stale = client.post('/api/v1' + endpoint, headers=headers, json={
        'name': 'run-probe', 'confirmed_existing_task_id': second['id']})
    assert stale.status_code == 409 and stale.json()['detail']['details']['task_id'] > second['id']
    assert probes == [profile['id']] * 3 and len(call('/acquisitions/tasks')) == 3
    assert runtime.device_ownership.snapshot() is None


def test_retest_preserves_exact_queue_method_and_monitoring_without_starting(client_state):
    client, runtime, headers, call, method = client_state
    _, queue = select_context(call)
    original = call('/acquisitions/sample-sessions', {'name': 'Run-Test', 'anomaly_policy': 'manual', 'retry_limit': 2})
    endpoint = f"/acquisitions/tasks/{original['id']}"
    assert client.post('/api/v1' + endpoint + '/retest', headers=headers).status_code == 409
    call(endpoint + '/start', {})
    call(endpoint + '/step', {})
    call(endpoint + '/step', {})
    call(endpoint + '/stop', {})
    stopped = call(endpoint)
    service = runtime.acquisition_service()
    frames = service.frames(original['id'], evidence=True, include_points=True)
    assert frames and stopped['status'] == 'stopped'
    other = next(item for item in call('/methods') if item['id'] != method['id'])
    call('/methods/current', {'method_id': other['id']})
    draft = call(endpoint + '/retest', {})
    assert draft['status'] == 'draft' and not draft['samples'] and draft['id'] != original['id']
    duplicate = client.post('/api/v1' + endpoint + '/retest', headers=headers)
    assert duplicate.status_code == 409 and duplicate.json()['detail']['code'] == 'sample_retest_exists'
    assert duplicate.json()['detail']['details']['task_id'] == draft['id']
    assert draft['name'] != original['name'] and draft['queue_item_id'] == queue['items'][0]['id']
    for key in ('method_id', 'method_version', 'method_version_id', 'queue_id', 'queue_item_id', 'sample_name',
                'repeat_count', 'ccd_indices', 'turns', 'monitoring', 'device_profile_id', 'name_length'):
        assert draft[key] == original[key], key
    # Only the live queue summary advances when a new retry is prepared.
    assert stopped['queue_progress']['task_count'] == 1 and stopped['queue_progress']['resume_task_id'] is None
    assert call(endpoint) == {**stopped, 'queue_progress': {
        **stopped['queue_progress'], 'task_count': 2, 'resume_task_id': draft['id']}}
    assert service.frames(original['id'], evidence=True, include_points=True) == frames
    assert not service.frames(draft['id'], evidence=True)
    with runtime.database.write() as db:
        SampleQueueService(runtime.database).attach_acquisition(queue['id'], queue['items'][0]['id'], 'a' * 64,
                                                               None, connection=db)
    for path in [endpoint + '/retest', f"/acquisitions/tasks/{draft['id']}/start"]:
        blocked = client.post('/api/v1' + path, headers=headers)
        assert blocked.status_code == 409 and blocked.json()['detail']['code'] == 'queue_item_already_acquired'
    assert len(call('/acquisitions/tasks')) == 2 and not service.frames(draft['id'], evidence=True)


@pytest.mark.parametrize('naming_mode', ['pre_recorded', 'post'])
def test_failed_selected_serial_connection_creates_no_draft(client_state, monkeypatch, naming_mode):
    client, runtime, headers, call, _ = client_state
    _, queue = select_context(call)
    profile = call('/devices/profiles', {'name': 'selected-real', 'transport': 'serial', 'port': 4})
    call('/devices/current', {'profile_id': profile['id']}, 'PUT')
    attempted = []
    def unavailable(profile_id, **kwargs):
        attempted.append(profile_id)
        raise DeviceError('test_unavailable', '模拟真实设备连接失败')
    monkeypatch.setattr(runtime.devices_service(), 'test_connection', unavailable)
    before = len(call('/acquisitions/tasks'))
    response = client.post('/api/v1/acquisitions/sample-sessions', headers=headers,
                           json={'name': 'serial-check', 'naming_mode': naming_mode})
    assert response.status_code >= 400 and attempted == [profile['id']]
    assert len(call('/acquisitions/tasks')) == before
    assert call('/sample-queues/current')['id'] == queue['id']


def test_current_selection_and_creation_require_write_permission(client_state):
    client, _, _, call, _ = client_state
    profile, queue = select_context(call)
    roles = call('/roles')
    call('/users', {'username': 'context-viewer', 'password': 'context-viewer-password',
        'role_ids': [next(role['id'] for role in roles if role['name'] == 'read_only_auditor')]})
    token = client.post('/api/v1/auth/login', json={'username': 'context-viewer', 'password': 'context-viewer-password'}).json()['access_token']
    headers = {'Authorization': f'Bearer {token}'}
    for url, body, verb in [('/devices/current', {'profile_id': profile['id']}, 'PUT'),
                            ('/sample-queues/current', {'queue_id': queue['id']}, 'PUT'),
                            ('/acquisitions/sample-sessions', {'name': 'viewer'}, 'POST'),
                            ('/acquisitions/sample-sessions', {'name': 'viewer', 'naming_mode': 'post'}, 'POST'),
                            ('/acquisitions/tasks/1/next-unnamed', {}, 'POST'),
                            ('/acquisitions/tasks/1/queue-sample', {'queue_id': queue['id'],
                                'queue_item_id': queue['items'][0]['id'], 'sample_name': 'S1', 'repeat_count': 1}, 'POST'),
                            ('/acquisitions/tasks/1/retest', {}, 'POST')]:
        assert client.request(verb, '/api/v1' + url, headers=headers, json=body).status_code == 403


def test_saved_default_device_parameters_survive_restart(client_state):
    _, runtime, _, call, _ = client_state
    profile = next(item for item in call('/devices/profiles') if item['name'] == 'S11 模拟器')
    call('/devices/current', {'profile_id': profile['id']}, 'PUT')
    saved = call(f"/devices/profiles/{profile['id']}", {'port': 8, 'baud_rate': 921600, 'mirror': True}, 'PATCH')
    runtime.database.initialize()
    current = call('/devices/current')
    assert current == saved
