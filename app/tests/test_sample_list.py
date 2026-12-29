"""Capture positions and list edits shared across workbenches on disposable databases."""
from contextlib import closing
import json
import sqlite3
from zipfile import ZipFile

import pytest

from backend.modules.acquisition import AcquisitionService, AcquisitionError
from backend.modules.acquisition.observations import CaptureObservation
from backend.modules.acquisition.work_files import _snapshot, open_sample
from backend.db import Database
from backend.spectrum_archive import write_sample_archive
from backend.upgrade import prepare_database_upgrade
from tests.test_s16_analysis import _seed
from tests.test_sample_current_context import _one_repeat, client_state, select_context
from tests.test_sample_turn_integration import finish_repeat, seed


def _batch(call, name):
    return _one_repeat(call, call('/acquisitions/sample-sessions', {'name': name, 'naming_mode': 'post'}))


def _next(call, task):
    return _one_repeat(call, call(f"/acquisitions/tasks/{task['id']}/next-unnamed", {}))


def _positions(call, task, points=None, previous=None):
    path = f"/acquisitions/tasks/{task['id']}"
    if points is not None:
        call(path + '/saved-positions', dict(repeat_index=0, turn_index=0, positions=points,
                                             previous_positions=previous or {}), 'PUT')
    return call(path + '/observation-lines?turn_index=0&repeat_index=0')


def test_time_slots_survive_reopen_and_leave_other_rows_alone(tmp_path):
    path = tmp_path / 'order.sqlite3'
    db = Database(path)
    version, ids = _seed(db, sample_names=('A3', 'A1', 'A2'))
    c, a, b = ids
    with db.write() as con:
        con.executemany("""UPDATE acquisition_tasks SET simulator_json=json_object('measure_time',?)
                           WHERE id=(SELECT task_id FROM acquisition_samples WHERE id=?)""",
                        [(f'2026-12-20T08:00:0{i}Z', sample_id) for i, sample_id in enumerate([a, b, c])])
        assert AcquisitionService.ordered_sample_ids(con, version, ids) == [a, b, c]
        con.execute("UPDATE acquisition_tasks SET excitation_condition_json=json_object('sample_session_id',?)", ('a' * 32,))
        AcquisitionService(db).manage_samples(con, [c, a], None, [a, c], None)
    with Database(path).read() as con:
        assert AcquisitionService.ordered_sample_ids(con, version, ids) == [c, b, a]
        assert [s['id'] for s in AcquisitionService.analysis_sample_options(con)] == [c, b, a]


def test_line_positions_are_frozen_at_start_and_scoped_to_batch(client_state):
    client, _, headers, call, _ = client_state
    select_context(call)
    first = _batch(call, '批次1')
    lines = _positions(call, first)['lines']
    points = {line['id']: line['point_index'] + index + 1 for index, line in enumerate(lines)}
    assert len(points) >= 2
    _positions(call, first, points)
    second = _next(call, first)
    inherited = _positions(call, second)
    assert inherited['inherited_from_sample_id'] == first['samples'][0]['id']
    assert inherited['saved_positions'] == points
    run = call('/analyses/runs', {'acquisition_sample_ids': [second['samples'][0]['id']]})
    frozen = run['input_snapshot']['samples'][0]['saved_line_positions']
    assert {key: item['point_index'] for key, item in frozen.items()} == points
    updated = {key: value - 1 for key, value in points.items()}
    assert 'inherited_from_sample_id' not in _positions(call, second, updated, points)
    third = _next(call, second)
    assert _positions(call, third)['saved_positions'] == updated
    _positions(call, second, {}, updated)
    assert _positions(call, _next(call, third))['saved_positions'] == {}
    assert _positions(call, third)['saved_positions'] == updated
    other = _batch(call, '批次2')
    assert _positions(call, other)['saved_positions'] == {}
    ids = [other['samples'][0]['id'], first['samples'][0]['id']]
    url = '/api/v1/acquisitions/samples/manage'
    refused = client.post(url, headers=headers, json={'sample_ids': ids})
    assert refused.json()['detail']['code'] == 'sample_list_batch'
    forged = client.post(url, headers=headers, json={'sample_ids': ids, 'analysis_run_id': run['id']})
    assert forged.json()['detail']['code'] == 'analysis_list_changed'
    assert [s['id'] for s in call('/analyses/options')['samples'] if s['id'] in ids] == ids[::-1]
    assert call(f"/analyses/runs/{run['id']}")['input_snapshot']['samples'][0]['saved_line_positions'] == frozen


def test_repeat_inherits_only_the_saved_physical_turn(tmp_path):
    database, method = seed(tmp_path)
    service = AcquisitionService(database)
    task = service.create_task(dict(method_id=method, repeat_count=2))
    first = finish_repeat(service, task['id'])
    with pytest.raises(AcquisitionError, match='全部重复'), database.write() as db:
        service.manage_samples(db, [], first['samples'][0]['id'], None, None)
    with database.write() as db:
        observation = CaptureObservation(service, db, task['id'], 0)
        line = observation.method_lines()['lines'][0]
        point = {line['id']: line['point_index'] + 1}
        observation.save_positions(0, point, {}, None)
    second = finish_repeat(service, task['id'])
    with database.read() as db:
        assert CaptureObservation(service, db, task['id'], 0).saved_positions(1) == point
        assert CaptureObservation(service, db, task['id'], 1).saved_positions(1) == {}
    assert first['samples'][0]['result_sha256'] == second['samples'][0]['result_sha256']


def test_upgrade_v38_keeps_explicit_positions_and_creates_no_list_override(client_state):
    _, runtime, _, call, _ = client_state
    select_context(call)
    first = _batch(call, '升级')
    line = _positions(call, first)['lines'][0]
    points = {line['id']: line['point_index'] + 1}
    _positions(call, first, points)
    with runtime.database.write() as db:
        db.execute('DROP TABLE acquisition_sample_list')
        db.execute('ALTER TABLE acquisition_saved_line_positions DROP COLUMN inherited_from_sample_id')
        db.execute('DELETE FROM schema_migrations WHERE version>=39')
    upgrade = prepare_database_upgrade(runtime.database.path)
    assert upgrade['from_schema_version'] == 38 and upgrade['status'] == 'upgraded'
    with closing(sqlite3.connect(upgrade['backup_path'])) as db:
        assert db.execute('SELECT max(version) FROM schema_migrations').fetchone()[0] == 38
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    with runtime.database.read() as db:
        assert db.execute('SELECT count(*) FROM acquisition_sample_list').fetchone()[0] == 0
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
    assert _positions(call, _next(call, first))['saved_positions'] == points


def test_reopen_rejects_valid_records_from_different_capture_sessions(client_state, tmp_path):
    client, runtime, headers, call, _ = client_state
    select_context(call)
    tasks = [_batch(call, name) for name in ('批次一', '批次二')]
    snapshots = [_snapshot(runtime.database, task['samples'][0]['id']) for task in tasks]
    first = tasks[0]
    group = f"session:{first['excitation_condition']['sample_session_id']}:{first['method_version_id']}:averaged"
    mixed = tmp_path / 'mixed.cdt'
    write_sample_archive(mixed, group, snapshots, error=AcquisitionError)
    response = client.post('/api/v1/settings/open-work-file', headers=headers,
                           json={'path': str(mixed), 'purpose': 'analysis'})
    assert response.status_code == 409 and response.json()['detail']['code'] == 'sample_work_file_mismatch'
    with runtime.database.read() as db:
        assert not db.execute("SELECT 1 FROM audit_events WHERE action='work_file.open'").fetchone()


def test_move_remove_and_rebuild_preserve_history_and_numbering(client_state, tmp_path):
    client, runtime, headers, call, _ = client_state
    select_context(call)
    first = _batch(call, '补样')
    [path] = runtime.work_files.default.glob('*.cdt')
    early = tmp_path / 'first.cdt'
    early.write_bytes(path.read_bytes())
    second = _next(call, first)
    third = _next(call, second)
    a, b, c = [task['samples'][0]['id'] for task in (first, second, third)]
    assert list(runtime.work_files.default.glob('*.cdt')) == [path]
    previous = open_sample(runtime.database, early, None)
    assert previous['sample_ids'] == [a] and '多 2 条同批记录' in previous['warning']
    opened = call('/settings/open-work-file', {'path': str(path), 'purpose': 'analysis'})
    assert opened['sample_ids'] == [a, b, c]
    assert 'warning' not in opened
    assert opened['task_ids'] == [first['id'], second['id'], third['id']]
    with runtime.database.read() as db:
        audit = db.execute("SELECT details_json FROM audit_events WHERE action='work_file.open' ORDER BY id DESC").fetchone()
        assert json.loads(audit[0])['sample_ids'] == [a, b, c]
    number_url = '/spectra/sample-numbers?group=session:' + first['excitation_condition']['sample_session_id']
    entries = [{'name': 'A1', 'repeats': 2}, {'name': 'A3', 'repeats': 1}]
    call(number_url, {'revision': call(number_url)['revision'], 'entries': entries}, 'PUT')
    options = lambda: [s['id'] for s in call('/analyses/options')['samples']]
    assert options() == [a, b, c]
    history = call('/analyses/runs', {'acquisition_sample_ids': options()})
    url = '/acquisitions/samples/manage'
    result = call(url, dict(sample_ids=[a, c, b], analysis_run_id=history['id']))
    draft = call(f"/analyses/runs/{result['run_id']}")
    assert [s['sample_name'] for s in draft['samples']] == ['A1', 'A3', 'A1']
    assert options() == [a, c, b]
    assert open_sample(runtime.database, path, None)['sample_ids'] == [a, c, b]
    assert [r['record_id'] for r in call(number_url)['records']] == [f'sample:{i}' for i in [a, c, b]]
    assert [call(f"/acquisitions/tasks/{t['id']}")['samples'][0]['sample_order'] for t in (first, third, second)] == [1, 2, 3]
    for invalid in [dict(original_sample_ids=[a, b, c]), dict(analysis_run_id=999)]:
        failed = client.post('/api/v1' + url, headers=headers, json=dict(sample_ids=[a, b], remove_id=c, **invalid))
        assert failed.status_code in (404, 409)
        assert options() == [a, c, b]
    result = call(url, dict(sample_ids=[a, b], remove_id=c, analysis_run_id=draft['id']))
    assert options() == [a, b]
    assert call(f"/analyses/runs/{result['run_id']}")['input_snapshot']['sample_numbering']['entries'] == entries[:1]
    assert call(f"/analyses/runs/{history['id']}")['input_snapshot'] == history['input_snapshot']
    assert call(f"/acquisitions/tasks/{third['id']}")['samples'][0]['sample_hidden']
    with pytest.raises(AcquisitionError, match='已从列表移除'):
        runtime.acquisition_service().rename(third['id'], c, '拒绝')
    with pytest.raises(AcquisitionError, match='已从列表移除'), runtime.database.write() as db:
        CaptureObservation(runtime.acquisition_service(), db, third['id'], 0).save_positions(0, {}, {}, None)
    with pytest.raises(AcquisitionError, match='已从列表移除'), runtime.database.write() as db:
        AcquisitionService.save_capture_numbers(db, 'test', [(c, '拒绝', 1)])
    opened = open_sample(runtime.database, path, None)
    assert opened['sample_ids'] == [a, b] and '跳过 1 条' in opened['warning']
    assert path.exists() and len(call(number_url)['records']) == 2
    # Even an excluded record must pass the same integrity checks as visible ones.
    damaged = tmp_path / 'damaged.cdt'
    with ZipFile(path) as archive:
        info = archive.getinfo(f'{c}/bands/0/mean.bin')
        data = bytearray(path.read_bytes())
        data[info.header_offset + 30 + len(info.filename) + len(info.extra)] ^= 1
        damaged.write_bytes(data)
    with pytest.raises(AcquisitionError, match='损坏'):
        open_sample(runtime.database, damaged, None)
    for remove, keep in [(b, [a]), (a, [])]:
        result = call(url, dict(sample_ids=keep, remove_id=remove, analysis_run_id=result['run_id']))
    assert result == {'run_id': None} and options() == []
    with pytest.raises(AcquisitionError, match='完整可分析'):
        open_sample(runtime.database, path, None)
    resumed = _next(call, third)
    assert resumed['status'] == 'completed'
    assert list(runtime.work_files.default.glob('*.cdt')) == [path]
    assert open_sample(runtime.database, path, None)['sample_ids'] == [resumed['samples'][0]['id']]
    with runtime.database.read() as db:
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
