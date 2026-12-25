"""Native preliminary spectra, using only isolated simulator databases."""
import json
from pathlib import Path
import zlib
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from backend.config import AppConfig
from backend.db import Database
from backend.errors import DomainError
from backend.main import create_app
from backend.modules.acquisition import AcquisitionService, open_evaporation, write_evaporation
from backend.modules.dispersion import DispersionService, open_dispersion, write_dispersion
from backend.runtime import Runtime
from tests.test_data_location import ADMIN, login
from tests.test_preliminary_legacy import endpoint
from tests.test_s16_analysis import _seed
from tests.test_sample_current_context import client_state, select_context


def _complete(step, task):
    for _ in range(16):
        if task['status'] == 'completed':
            return task
        task = step(task['id'])
    raise AssertionError(task['status'])


def seed(directory):
    config = AppConfig(data_dir=directory)
    assert not config.database_path.exists(), 'Use a new isolated directory'
    database = Database(config.database_path)
    _seed(database, complete_conditions=True, sample_names=())
    runtime = Runtime(config, database=database)
    runtime.methods_service().open(1, None)
    for kind in ('evaporation', 'dispersion'):
        service = runtime.acquisition_service() if kind == 'evaporation' else runtime.dispersion_service()
        payload = dict(name=kind, method_id=1, ccd_indices=[0], pre_excitation_seconds=0, dark_frame_count=1)
        if kind == 'evaporation':
            payload.update(task_kind=kind, sample_name='EDT-A', burn_frame_count=3)
            start, step = service.start, service.step
        else:
            payload.update(frame_count=3)
            start, step = service.start_task, service.step_task
        _complete(step, start(service.create_task(payload)['id']))
    status = runtime.work_files.status()
    assert not status['last_error'], status
    return runtime


def test_native_files_route_to_committed_records_and_reject_mismatched_content(tmp_path):
    runtime = seed(tmp_path / 'original')
    other = seed(tmp_path / 'unrelated')
    url = '/api/v1/settings/open-work-file'
    with TestClient(create_app(runtime=runtime)) as client:
        assert client.post('/api/v1/auth/bootstrap', json=ADMIN).is_success
        login(client)
        for kind, ext, reader in [('evaporation', 'edt', open_evaporation), ('dispersion', 'wdt', open_dispersion)]:
            [path] = runtime.work_files.default.glob('*.' + ext)
            with ZipFile(path) as archive:
                manifest = json.loads(archive.read('manifest.json'))
                assert manifest['format'] == 'GeoSpectrum.' + ext and manifest['version'] == 1
                burn = archive.read('bands/0/burn.bin')
                assert len(burn) == 3 * 2048 * 2 and len(archive.read('bands/0/dark.bin')) == 2048 * 2
                with runtime.database.read() as db:
                    if kind == 'evaporation':
                        band = db.execute('SELECT * FROM acquisition_sample_bands WHERE sample_id=1').fetchone()
                        assert burn == band['burn_frames_blob'] and archive.read('bands/0/mean.bin') == band['mean_blob']
                    else:
                        frames = db.execute("SELECT points_blob FROM dispersion_task_frames WHERE task_id=1 "
                                            "AND phase='burn' ORDER BY frame_index")
                        assert burn == b''.join(zlib.decompress(row[0]) for row in frames)
            original = path.read_bytes()
            opened = reader(runtime.database, path, None)
            assert opened['kind'] == kind and opened['task_id'] == 1
            [record] = runtime.spectrum_viewer_service().list(group=opened['file_group'])
            assert record['id'] == opened['record_id']
            purposes = [kind, 'spectra']
            if kind == 'evaporation':
                purposes.append('edt-conversion')
                [source] = runtime.postprocessing_service().prepared.options(source_task_id=opened['task_id'])['records']
                assert source['id'] == opened['record_id'] and source['viewer_group'] == opened['file_group']
            for purpose in purposes:
                response = client.post(url, json={'path': str(path), 'purpose': purpose})
                assert response.is_success and response.json() == opened, response.text
            with pytest.raises(DomainError) as mismatch:
                reader(other.database, path, None)
            assert mismatch.value.status_code == 409
            bad = tmp_path / ('damaged.' + ext)
            damaged = bytearray(original)
            damaged[damaged.index(burn)] ^= 1
            bad.write_bytes(damaged)
            assert client.post(url, json={'path': str(bad), 'purpose': kind}).status_code == 422
            wrong = tmp_path / ('wrong.wdt' if ext == 'edt' else 'wrong.edt')
            wrong.write_bytes(original)
            assert client.post(url, json={'path': str(wrong), 'purpose': 'spectra'}).status_code == 422
            assert path.read_bytes() == original


@pytest.mark.parametrize('kind', ['evaporation', 'dispersion'])
def test_each_formal_angle_is_available_before_the_next_and_never_duplicated(client_state, kind):
    _, runtime, _, call, method = client_state
    select_context(call)
    url = f"/methods/{method['id']}"
    ids = [line['id'] for line in call(url)['version']['lines']]
    turns = [dict(angle_deg=angle, storage_mode='averaged', start_frame=1, end_frame=2, ccd_indices=[0],
                  dispersion_calibration_id='default', line_ids=[line_id]) for angle, line_id in zip([17, 4], ids)]
    call(url + '/save', {'conditions': {'angle_exposures': turns}})
    group = call(endpoint(kind), dict(name='分角留样', frame_count=2, dark_frame_count=0))
    assert len(group['capture_turns']) == 2
    if kind == 'evaporation':
        service = runtime.acquisition_service()
        start, step, warmup = service.start, service.step, service.preheat
        reader, writer, ext = open_evaporation, write_evaporation, '.edt'
    else:
        service = runtime.dispersion_service()
        start, step, warmup = service.start_task, service.step_task, service.preheat_task
        reader, writer, ext = open_dispersion, write_dispersion, '.wdt'
    folder = runtime.work_files.default
    warm = _complete(step, warmup(group['id']))
    assert not list(folder.glob('*' + ext))
    with pytest.raises(DomainError, match='完整'):
        writer(runtime.database, warm['id'], folder / ('invalid' + ext))
    opened = []
    for index, member in enumerate(group['capture_turns']):
        task = start(member['id'])
        assert len(list(folder.glob('*' + ext))) == index
        _complete(step, task)
        [path] = folder.glob(f"*-{task['id']:06d}-*{ext}")
        result = reader(runtime.database, path, None)
        assert result['task_id'] == member['id']
        assert result['file_group'] == kind + ':' + group['capture_turn']['group']
        opened.append(result['record_id'])
        records = runtime.spectrum_viewer_service().list(group=result['file_group'])
        assert {row['id'] for row in records} == set(opened)
        if kind == 'dispersion':
            service.update_gap(task['id'], 0, 9800)
            assert reader(runtime.database, path, None) == result
    assert len(list(folder.glob('*' + ext))) == 2
    following = service.next_band(group['id'], '下一带')
    assert following['capture_turn']['group'] != group['capture_turn']['group']
    _complete(step, start(following['id']))
    [new_path] = folder.glob(f"*-{following['id']:06d}-*{ext}")
    assert reader(runtime.database, new_path, None)['file_group'] == kind + ':' + following['capture_turn']['group']
    assert reader(runtime.database, path, None) == result
    if kind == 'evaporation':
        service.discard_session(group['id'], 1)
    else:
        service.discard_task(group['id'], 1)
    with pytest.raises(DomainError) as removed:
        reader(runtime.database, path, None)
    assert removed.value.status_code == 409 and path.exists()


@pytest.mark.parametrize('kind', ['evaporation', 'dispersion'])
def test_failed_publication_does_not_repeat_or_rollback_a_single_frame(tmp_path, kind):
    database = Database(tmp_path / 'capture.sqlite3')
    database.initialize()
    attempts = []

    def fail(*args):
        attempts.append(args)
        raise OSError('模拟写盘失败')

    common = dict(name='一次', ccd_indices=[0], pre_excitation_seconds=0, dark_frame_count=0)
    if kind == 'evaporation':
        service = AcquisitionService(database, on_work_file=fail)
        task = service.create_task(dict(common, task_kind=kind, burn_frame_count=1))
        start, step = service.start, service.step
    else:
        service = DispersionService(database, on_work_file=fail)
        task = service.create_task(dict(common, frame_count=1))
        start, step = service.start_task, service.step_task
    _complete(step, start(task['id']))
    assert attempts == [(kind, task['id'], None, task['name'])]
    assert service.get_task(task['id'])['status'] == 'completed'
    assert len(service.frames(task['id'])) == 1


if __name__ == '__main__':
    import sys

    print(seed(Path(sys.argv[1])).work_files.default)
