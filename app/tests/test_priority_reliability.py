"""Regression cases from the 2026-09-20 reliability review."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
import sys
import tempfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.db import Database
from backend.modules.acquisition import AcquisitionError, AcquisitionService
from backend.modules.sample_queues import SampleQueueError
from backend.modules.reports import ReportError, ReportService
from backend.modules.postprocessing.exporting import ExportService
from backend.modules.postprocessing.errors import PostProcessingError
from tests.test_methods import method_client


@pytest.mark.parametrize(('operation', 'path', 'payload'), [
    pytest.param('create_task', '/api/v1/acquisitions/tasks', {'task_kind': 'sample', 'name': 'test'}, id='create'),
    pytest.param('rename', '/api/v1/acquisitions/tasks/1/samples/1/rename', {'post_name': 'test'}, id='rename'),
    pytest.param('step', '/api/v1/acquisitions/tasks/1/step?single_repeat=true', None, id='step'),
])
def test_queue_errors_keep_api_status_and_details(method_client, monkeypatch, operation, path, payload):
    client, runtime, headers = method_client

    def fail(*args, **kwargs):
        raise SampleQueueError('queue_item_not_found', 'missing', status_code=404, details={'id': 7})

    monkeypatch.setattr(runtime.acquisition_service(), operation, fail)
    response = client.post(path, headers=headers, json=payload)
    assert response.status_code == 404, response.text
    assert response.json()['detail'] == {'code': 'queue_item_not_found', 'message': 'missing', 'details': {'id': 7}}


@pytest.mark.parametrize('operation', ['start', 'step', 'pause', 'resume', 'stop'])
def test_acquisition_control_is_exclusive_and_releases_after_error(tmp_path, monkeypatch, operation):
    database = Database(tmp_path / 'control.sqlite3')
    database.initialize()
    service = AcquisitionService(database)
    capture = {'task_kind': 'sample', 'name': 'control', 'burn_frame_count': 3,
               'dark_frame_count': 0, 'pre_excitation_seconds': 0}
    task = service.create_task(capture)
    service.start(task['id'])
    entered, release = Event(), Event()
    original = service.repository._context
    def blocked(task_id, db=None):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
            raise AcquisitionError('injected_failure', 'test failure')
        return original(task_id, db)
    monkeypatch.setattr(service.repository, '_context', blocked)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.step, task['id'])
        assert entered.wait(5)
        try:
            with pytest.raises(AcquisitionError) as caught:
                getattr(service, operation)(task['id'])
            assert caught.value.code == 'acquisition_task_busy'
            assert caught.value.status_code == 409
            # A different task must not share the command lock.
            with pytest.raises(AcquisitionError) as missing:
                service.step(999999)
            assert missing.value.code == 'acquisition_task_not_found'
            assert missing.value.status_code == 404
        finally:
            release.set()
        with pytest.raises(AcquisitionError, match='test failure'):
            future.result()
    failed = service.get_task(task['id'])
    assert failed['status'] == 'failed' and failed['failure_code'] == 'injected_failure'
    assert failed['result_sha256'] is None
    assert failed['samples'][0]['status'] == 'failed' and failed['samples'][0]['bands'] == []

    with pytest.raises(AcquisitionError) as rejected:
        service.step(task['id'])
    assert rejected.value.code == 'acquisition_task_not_running'
    assert rejected.value.status_code == 409
    assert rejected.value.details == {'status': 'failed'}

    new_task = service.create_task(capture)
    service.start(new_task['id'])
    assert service.step(new_task['id'])['status'] == 'burn'
    assert service.stop(new_task['id'])['status'] == 'stopped'


@pytest.mark.parametrize('writer', [ReportService._atomic, ExportService._atomic_write])
@pytest.mark.parametrize('strategy', ['suffix', 'error'])
def test_concurrent_exports_do_not_overwrite(tmp_path, monkeypatch, writer, strategy):
    barrier = Barrier(2)
    original = tempfile.mkstemp
    def synchronized(*args, **kwargs):
        result = original(*args, **kwargs)
        barrier.wait(timeout=5)
        return result
    monkeypatch.setattr(tempfile, 'mkstemp', synchronized)
    def save(content):
        try:
            return writer(tmp_path, 'same', content, '.csv', strategy)
        except (ReportError, PostProcessingError) as error:
            assert error.status_code == 409
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, [b'first', b'second']))
    saved = [path for path in results if path is not None]
    assert len(set(saved)) == (2 if strategy == 'suffix' else 1)
    assert len(list(tmp_path.iterdir())) == len(saved)
    if strategy == 'suffix':
        assert {path.read_bytes() for path in saved} == {b'first', b'second'}


@pytest.mark.parametrize('directory', [None, '', '   '])
def test_report_directory_is_validated_before_rendering(directory, monkeypatch):
    service = ReportService(None, printers=None, analysis=None)
    monkeypatch.setattr(service, 'get', lambda _: {'status': 'confirmed'})
    with pytest.raises(ReportError) as caught:
        service.export(1, {'format': 'csv', 'output_directory': directory})
    assert caught.value.code == 'report_output_directory_required'
