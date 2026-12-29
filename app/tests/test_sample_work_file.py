import json
from hashlib import sha256
from zipfile import ZipFile

import pytest

from backend.modules.acquisition import AcquisitionError, AcquisitionService
from backend.modules.acquisition.observations import CaptureObservation
from backend.modules.acquisition.work_files import open_sample, write_sample
from backend.modules.analysis import AnalysisService
from backend.modules.methods import MethodService
from tests.test_sample_turn_integration import finish_repeat, seed


def test_manual_accept_exports_only_once_and_failed_save_does_not_restart(tmp_path, monkeypatch):
    from tests.test_acquisition_monitoring import deterministic_capture, legacy_manual_attempt, task_for

    database, method = seed(tmp_path, multiple=False)
    deterministic_capture(monkeypatch)
    attempts = []

    def fail(kind, sample_id, actor, name):
        attempts.append(sample_id)
        raise OSError('模拟写盘失败')

    service = AcquisitionService(database, on_work_file=fail)
    task = task_for(service, method, anomaly_policy='manual')
    paused = legacy_manual_attempt(service, task['id'])
    assert paused['status'] == 'paused' and not attempts
    done = service.intervene(task['id'], 'accept', '复核')
    assert done['status'] == 'completed'
    assert attempts == [done['samples'][0]['id']]
    assert service.get_task(task['id'])['status'] == 'completed'


def test_committed_repeats_reopen_with_verified_spectra(tmp_path):
    database, method = seed(tmp_path)
    saved = []

    def save(kind, sample_id, actor, name):
        path = tmp_path / f'{sample_id}.gsamp'
        assert write_sample(database, sample_id, path) == '.cmt'
        saved.append((kind, sample_id, name))

    service = AcquisitionService(database, on_work_file=save)
    task = service.create_task(dict(method_id=method, sample_name='A1', repeat_count=2))
    assert finish_repeat(service, task['id'])['status'] == 'between_repeats'
    assert not saved
    complete = finish_repeat(service, task['id'])
    assert saved == [('sample', row['id'], row['sample_name']) for row in complete['samples']]
    sample_id = saved[0][1]
    path = tmp_path / f'{sample_id}.gsamp'
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        full, mean = manifest['bands']
        assert [full['angle_deg'], mean['angle_deg']] == [17, 4]
        assert set(mean['files']) == {'mean'}
        assert set(full['files']) == {'mean', 'burn', 'dark'}
        for phase, name in full['files'].items():
            assert sha256(archive.read(name)).hexdigest() == full[phase + '_sha256']
    result = open_sample(database, path, None, full_time_only=True)
    assert result == {'sample_ids': [sample_id], 'task_id': task['id'],
                      'method_version_id': task['method_version_id'], 'reused': True}
    path = path.rename(path.with_suffix('.CMT'))
    assert open_sample(database, path, None, full_time_only=True) == result
    analysis = AnalysisService(database, methods=MethodService(database))
    run = analysis.create_run({'acquisition_sample_ids': result['sample_ids'], 'method_version_id': result['method_version_id']})
    assert run['method_version_id'] == task['method_version_id']
    line = task['turns']['plan'][0]['lines'][0]
    point = round(line['point_index'])
    with database.write() as db:
        service.save_capture_numbers(db, 'test', [(sample_id, '新样号', 1)])
        CaptureObservation(service, db, task['id'], 0).save_positions(0, {line['id']: point}, {}, None)
    assert '当前库' in open_sample(database, path, None)['warning']
    write_sample(database, sample_id, path)
    with ZipFile(path) as archive:
        labels = json.loads(archive.read('manifest.json'))['labels']
        assert labels['number']['number_name'] == '新样号'
        assert labels['saved_line_positions'][line['id']] == {'ccd_index': 0, 'point_index': point, 'turn_index': 0}


def test_wrong_database_and_corruption_fail_closed(tmp_path):
    path = tmp_path / 'sample.gsamp'
    first, method = seed(tmp_path, multiple=False)
    service = AcquisitionService(first)
    task = service.create_task(dict(method_id=method, repeat_count=1, sample_name='A1'))
    sample_id = finish_repeat(service, task['id'])['samples'][0]['id']
    assert write_sample(first, sample_id, path) == '.cdt'
    with pytest.raises(AcquisitionError, match='仅支持全时样品'):
        open_sample(first, path, None, full_time_only=True)
    path = path.rename(path.with_suffix('.cmt'))
    with pytest.raises(AcquisitionError, match='保存模式不一致'):
        open_sample(first, path, None)
    path = path.rename(path.with_suffix('.cdt'))
    assert open_sample(first, path, None)['sample_ids'] == [sample_id]
    other_dir = tmp_path / 'other'
    other_dir.mkdir()
    second, method = seed(other_dir, multiple=False)
    other = AcquisitionService(second)
    task = other.create_task(dict(method_id=method, repeat_count=1, sample_name='B2'))
    assert finish_repeat(other, task['id'])['samples'][0]['id'] == sample_id
    with pytest.raises(AcquisitionError, match='不一致'):
        open_sample(second, path, None)
    with ZipFile(path) as archive:
        blob = archive.read('bands/0/mean.bin')
    data = bytearray(path.read_bytes())
    data[data.index(blob)] ^= 1
    path.write_bytes(data)
    with pytest.raises(AcquisitionError, match='损坏'):
        open_sample(first, path, None)
    path.write_bytes(b'PK')
    with pytest.raises(AcquisitionError, match='损坏'):
        open_sample(first, path, None)
