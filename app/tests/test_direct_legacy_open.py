"""Direct workspace opening preserves originals and reuses validated snapshots."""
import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from backend.config import AppConfig
from backend.main import create_app
from backend.modules.spectrum_migration.reader import SpectrumAccessReader
from tests.test_s08_spectrum_migration import payload
from tests.test_s09_result_migration import source_file
from tests.test_legacy_migration import _facts, SOURCE_ROOT


@pytest.fixture
def workspace(tmp_path):
    application = create_app(AppConfig(data_dir=tmp_path / 'app'))
    with TestClient(application) as client:
        client.post('/api/v1/auth/bootstrap', json={'username': 'operator', 'password': 'correct-horse'})
        auth = client.post('/api/v1/auth/login', json={'username': 'operator', 'password': 'correct-horse'}).json()
        client.headers['Authorization'] = 'Bearer ' + auth['access_token']
        yield client, application.state.runtime


@pytest.mark.parametrize(('fmt', 'purpose'), [('cdt', 'spectra'), ('cmt', 'analysis'),
                                              ('wdt', 'dispersion'), ('edt', 'evaporation')])
def test_direct_spectra_open_reuses_source_and_enters_consumer(workspace, tmp_path, monkeypatch, fmt, purpose):
    client, runtime = workspace
    path = tmp_path / ('source.' + fmt)
    path.write_bytes(('old-' + fmt).encode())
    before = _facts(path)
    monkeypatch.setattr(SpectrumAccessReader, 'read', lambda *args: (payload(fmt), {}))
    first = client.post('/api/v1/legacy-migration/open-file', json={'path': str(path), 'purpose': purpose})
    assert first.status_code == 200, first.text
    opened = first.json()
    again = client.post('/api/v1/legacy-migration/open-file', json={'path': str(path), 'purpose': purpose}).json()
    assert again['record_ids'] == opened['record_ids'] and again['reused']
    assert _facts(path) == before and not list(tmp_path.glob('*.ldb'))
    identifier = opened['record_ids'][0]
    if fmt == 'wdt':
        assert again['task_ids'] == opened['task_ids']
        task = runtime.dispersion_service().get_task(opened['task_ids'][0])
        assert task['status'] == 'completed' and task['ccd_indices'] == [1, 3]
        assert task['last_event']['ccds'][0]['points'] == [106, 107, 108]
    if fmt == 'edt':
        response = client.get(f'/api/v1/spectrum-migration/evaporation-records/{identifier}/curve')
        assert response.status_code == 200, response.text
        rows = response.json()['frames']
        assert [(row['peak_value'], row['integral_value'], row['virtual_time_ms']) for row in rows] == [
            (102, 303, 1000), (105, 312, 1000), (108, 321, 2000), (111, 330, 2000)]
    with runtime.database.read() as db:
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert db.execute('SELECT count(*) FROM spectrum_bands').fetchone()[0] == 1


def test_real_method_and_result_files_open_without_manual_stage(workspace, tmp_path):
    client, runtime = workspace
    original = tmp_path / 'originals'
    original.mkdir()
    for source in SOURCE_ROOT.iterdir():
        if source.suffix.lower() in {'.mtd', '.cfg', '.opt'}:
            shutil.copy2(source, original / source.name)
    method = original / 'DIRECT.MTD'
    before = {p.name: _facts(p) for p in original.iterdir()}
    result = client.post('/api/v1/legacy-migration/open-file', json={'path': str(method), 'purpose': 'methods'})
    assert result.status_code == 200, result.text
    assert len(result.json()['method_ids']) == 3
    repeated = client.post('/api/v1/legacy-migration/open-file', json={'path': str(method), 'purpose': 'methods'})
    assert repeated.status_code == 200 and repeated.json()['reused']
    for fmt, purpose in [('pdt', 'recalculate'), ('dat', 'reports')]:
        path = Path(shutil.copy2(source_file(fmt), original / ('old.' + fmt)))
        before[path.name] = _facts(path)
        probe = client.post('/api/v1/settings/open-work-file', json={'path': str(path), 'purpose': purpose})
        assert probe.is_success and probe.json() == {'legacy': True}
        opened = client.post('/api/v1/legacy-migration/open-file', json={'path': str(path), 'purpose': purpose})
        assert opened.status_code == 200, opened.text
        if fmt == 'pdt':
            ids = opened.json()['record_ids']
            preview = client.post('/api/v1/postprocessing/legacy-intensity-output', json={'record_ids': ids})
            assert preview.status_code == 200 and len(preview.json()['table']) > 1
            exported = client.post('/api/v1/postprocessing/legacy-intensity-output', json={'record_ids': ids, 'format': 'excel'})
            assert exported.status_code == 200 and exported.json()['table'] == preview.json()['table']
            assert exported.json()['print_job'] is None
        else:
            assert client.get('/api/v1/reports/legacy-sources').json()[0]['id'] == opened.json()['record_ids'][0]
    assert {p.name: _facts(p) for p in original.iterdir()} == before
    assert not list(original.glob('*.ldb'))


def test_jet_sample_detection_is_read_only_and_defers_import_to_legacy_open(workspace, tmp_path):
    client, runtime = workspace
    originals = source_file('pdt').parent
    for fmt in ('cdt', 'cmt'):
        source = min(originals.glob('*.' + fmt), key=lambda p: p.stat().st_size)
        path = shutil.copy2(source, tmp_path / ('sample.' + fmt.upper()))
        before = _facts(path)
        for purpose in (['analysis', 'spectra', 'full-time'] if fmt == 'cmt' else ['analysis', 'spectra']):
            probe = client.post('/api/v1/settings/open-work-file', json={'path': str(path), 'purpose': purpose})
            assert probe.is_success and probe.json() == {'legacy': True}, probe.text
        assert _facts(path) == before
    with runtime.database.read() as db:
        assert not db.execute('SELECT 1 FROM spectrum_migration_runs').fetchone()
        assert not db.execute("SELECT 1 FROM audit_events WHERE action IN ('legacy_migration.open','work_file.open')").fetchone()


def test_invalid_file_or_missing_permissions_never_creates_formal_data(workspace, tmp_path):
    client, runtime = workspace
    path = tmp_path / 'bad.pdt'
    path.write_bytes(b'not a legacy matrix')
    for purpose, status in [('recalculate', 400), ('reports', 422)]:
        response = client.post('/api/v1/legacy-migration/open-file', json={'path': str(path), 'purpose': purpose})
        assert response.status_code == status
    with runtime.database.read() as db:
        assert db.execute('SELECT count(*) FROM result_matrices').fetchone()[0] == 0
    role = client.post('/api/v1/roles', json={'name': 'view-only-open-test', 'description': 'read only',
                                           'permission_keys': ['spectra.read']}).json()
    client.post('/api/v1/users', json={'username': 'reader', 'password': 'correct-horse', 'role_ids': [role['id']]})
    auth = client.post('/api/v1/auth/login', json={'username': 'reader', 'password': 'correct-horse'}).json()
    client.headers['Authorization'] = 'Bearer ' + auth['access_token']
    assert client.get('/api/v1/legacy-migration/open-options').json() == {}
    assert client.post('/api/v1/legacy-migration/open-file', json={'path': str(path), 'purpose': 'recalculate'}).status_code == 403
    assert client.post('/api/v1/legacy-migration/open-file', headers={'Accept': 'application/x-ndjson'},
                       json={'path': str(tmp_path / 'private.cmt'), 'purpose': 'spectra'}).status_code == 403


@pytest.mark.parametrize('corrupt', [False, True])
def test_first_cmt_preview_is_not_a_save_receipt(workspace, tmp_path, monkeypatch, corrupt):
    client, runtime = workspace
    source = tmp_path / 'first.cmt'
    source.write_bytes(b'test preview')
    url = '/api/v1/legacy-migration/open-file'
    request = {'path': str(source), 'purpose': 'spectra'}
    headers = {'Accept': 'application/x-ndjson'}

    def read(_self, _path, _before, *, preview):
        preview(payload('cmt'))
        final = payload('cmt')
        if corrupt:
            bad = payload('cmt')['tables']['CCD_BAND'][0]
            bad['BurnAdcs']['sha256'] = '0' * 64
            final['tables']['CCD_BAND'].append(bad)
        return final, {}

    monkeypatch.setattr(SpectrumAccessReader, 'read', read)
    response = client.post(url, json=request, headers=headers)
    assert response.headers['cache-control'] == 'no-store'
    first, final = [json.loads(line) for line in response.iter_lines()]
    assert first['type'] == 'preview'
    assert not {'record_ids', 'run_id', 'id'}.intersection(first['data'])
    if corrupt:
        assert final['type'] == 'error'
        assert final['data']['code'] == 'spectrum_blob_hash_mismatch'
        with runtime.database.read() as db:
            assert not db.execute('SELECT 1 FROM spectrum_bands').fetchone()
            assert not db.execute('SELECT 1 FROM spectrum_migration_runs').fetchone()
            assert not db.execute("SELECT 1 FROM audit_events WHERE action='legacy_migration.open'").fetchone()
        return
    assert final['type'] == 'opened'
    assert final['data']['source_sha256'] == first['data']['source_sha256']
    identifier = final['data']['record_ids'][0]
    detail = client.get(f'/api/v1/spectra/raw:{identifier}?ccd=0&intensity_mode=legacy_2_0_2').json()
    assert first['data']['values'] == [point['value'] for point in detail['ccd']['points']]
    repeated = [json.loads(line) for line in client.post(url, json=request, headers=headers).iter_lines()]
    assert len(repeated) == 1 and repeated[0]['type'] == 'opened' and repeated[0]['data']['reused']
    normal = client.post(url, json={**request, 'purpose': 'analysis'}, headers=headers)
    assert normal.headers['content-type'].startswith('application/json')
    assert normal.json()['records'][0]['layout_json'] and normal.json()['record_ids'] == [identifier]


@pytest.mark.parametrize(('fmt', 'tab'), [('dat', 'reports'), ('pdt', 'intensity'), ('cmt', 'full-time')])
def test_recent_output_sources_survive_reopen_and_ignore_invalid_choices(workspace, tmp_path, monkeypatch, fmt, tab):
    client, runtime = workspace
    catalog = '/api/v1/postprocessing/output-sources/' + tab
    url = '/api/v1/postprocessing/full-time' if tab == 'full-time' else catalog

    def listed():
        response = client.get(url)
        assert response.is_success, response.text
        return response.json()['sources']

    def opened(file):
        response = client.post('/api/v1/legacy-migration/open-file', json={'purpose': tab, 'path': str(file)})
        assert response.is_success, response.text
        return response.json()

    monkeypatch.setattr(SpectrumAccessReader, 'read', lambda *args: (payload('cmt'), {}))
    first = tmp_path / ('same.' + fmt)
    second = tmp_path / 'other' / first.name
    second.parent.mkdir()
    for file, date in [(first, '20190421_1842'), (second, '20260529_0805')]:
        file.write_bytes(date.encode() if fmt == 'cmt' else
                         next(source_file(fmt).parent.glob(f'*{date}.{fmt}')).read_bytes())
    assert listed() == []
    initial = opened(first)
    original_id = listed()[0]['id']
    other = opened(second)
    second_id = listed()[0]['id']
    assert original_id != second_id
    renamed = first.rename(tmp_path / ('renamed.' + fmt))
    assert opened(renamed)['reused']
    renamed.unlink()
    assert [(s['name'], s['id']) for s in listed()] == [('renamed.' + fmt, original_id), (second.name, second_id)]
    assert client.post(catalog + '/select', json={'source_id': second_id}).is_success
    assert client.post(catalog + '/select', json={'source_id': 'missing'}).status_code == 404
    assert [s['id'] for s in listed()] == [second_id, original_id]
    if fmt == 'pdt':
        for args in ({}, {'format': 'excel'}):
            assert client.post('/api/v1/postprocessing/legacy-intensity-output',
                               json={'record_ids': initial['record_ids'], **args}).is_success
            assert listed()[0]['id'] == (original_id if args else second_id)
    if fmt == 'dat':
        reports = runtime.reports_service()
        report = reports.create({'legacy_result_ids': initial['record_ids'], 'analysis_run_ids': []}, 1)
        assert listed()[0]['id'] == original_id
        reports.confirm(report['id'], 1)
        reports.create({'legacy_result_ids': other['record_ids'], 'analysis_run_ids': []}, 1)
        assert listed()[0]['id'] == second_id
        reports.export(report['id'], {'format': 'excel', 'download': True}, 1)
        assert listed()[0]['id'] == original_id
    role = client.post('/api/v1/roles', json={'name': 'limited', 'description': 'read',
                                                'permission_keys': ['analysis.read']}).json()
    client.post('/api/v1/users', json={'username': 'limited', 'password': 'correct-horse', 'role_ids': [role['id']]})
    auth = client.post('/api/v1/auth/login', json={'username': 'limited', 'password': 'correct-horse'}).json()
    client.headers['Authorization'] = 'Bearer ' + auth['access_token']
    if fmt == 'pdt':
        assert listed() == []
        assert client.post(catalog + '/select', json={'source_id': original_id}).status_code == 404
    else:
        assert client.get(url).status_code == 403
        assert client.post(catalog + '/select', json={'source_id': original_id}).status_code == 403


@pytest.mark.parametrize('purpose', ['analysis', 'full-time'])
def test_cmt_header_does_not_expose_points_or_uncommitted_ids(workspace, tmp_path, monkeypatch, purpose):
    client, _ = workspace
    path = tmp_path / 'header.cmt'
    path.write_bytes(b'first header')

    def read(_self, _source, _before, *, preview):
        preview(payload('cmt'))
        return payload('cmt'), {}

    monkeypatch.setattr(SpectrumAccessReader, 'read', read)
    response = client.post('/api/v1/legacy-migration/open-file',
                           json={'path': str(path), 'purpose': purpose},
                           headers={'Accept': 'application/x-ndjson; profile=header'})
    first, final = [json.loads(line) for line in response.iter_lines()]
    assert first['type'] == 'header' and set(first['data']) == {'sample_name', 'band_id'}
    assert final['type'] == 'opened' and len(final['data']['record_ids']) == 1
    if purpose == 'analysis':
        assert set(final['data']['records'][0]) == {'sample_name', 'sample_no', 'id'}
    else:
        assert 'records' not in final['data']


def test_wdt_multiple_task_creation_rolls_back_on_bad_later_band(workspace, tmp_path, monkeypatch):
    from backend.modules.dispersion import DispersionError

    _, runtime = workspace
    migration = runtime.spectrum_migration_service()
    service = runtime.dispersion_service()
    monkeypatch.setattr(SpectrumAccessReader, 'read', lambda _self, path, before: (payload(path.suffix[1:]), {}))
    ids = []
    for fmt in ['wdt', 'cdt']:
        path = tmp_path / ('test.' + fmt)
        path.write_bytes(fmt.encode())
        run = migration.open_file(str(path), None)
        ids.append(migration.opened_records(run['source_file']['sha256'])[0]['id'])
    with pytest.raises(DispersionError, match='WDT'):
        service.open_legacy_records(ids)
    assert service.list_tasks() == []
    first, second = service.open_legacy_records([ids[0], ids[0]])
    assert first == second and len(service.list_tasks()) == 1
