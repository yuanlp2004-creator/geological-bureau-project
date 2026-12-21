"""Golden peak locations and per-frame output through both spectrum sources."""
import csv
import hashlib
from io import BytesIO, StringIO
import json
import struct

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from backend.config import AppConfig
from backend.db import utc_now
from backend.main import create_app
from backend.modules.acquisition_import import AcquisitionRecordImporter, ImportedAcquisition, ImportedBand
from backend.modules.spectrum_calibration import correct_workbench_positions
from backend.modules.spectrum_viewer import SpectrumViewerService
from tests.test_s10_spectrum_viewer import seed_database
from tests.test_s16_analysis import _seed


def test_reference_moves_other_ccds_without_leaving_their_bounds():
    lines = [
        {'id': 'reference', 'reference_baseline': True, 'scan_width_points': 3},
        {'id': 'movable'},
        {'id': 'edge'},
    ]
    points = {'reference': (0, 2), 'movable': (1, 1), 'edge': (1, 3)}
    values = ([0, 0, 0, 10], [0, 0, 0, 0])
    locate = lambda line: points[line['id']]
    load = lambda slot, interval: values[slot]
    reference = correct_workbench_positions(lines, locate, load, reference_only=True)
    assert [(point, found) for _, _, point, found in reference] == [(3, True), (2, None), (3, None)]
    prior = {line['id']: point for line, _, point, _ in reference}
    corrected = correct_workbench_positions(lines, locate, load, prior_positions=prior)
    assert [(point, found) for _, _, point, found in corrected] == [(3, True), (2, False), (3, False)]


def test_calibration_and_full_time_export_keep_fixed_points_and_validate_source(tmp_path):
    config = AppConfig(data_dir=tmp_path)
    database = seed_database(config.database_path)
    version_id, _ = _seed(database, complete_conditions=True)
    source = 'a' * 64
    count = 2048
    darks, first, second = [20] * count, [40] * count, [45] * count
    # The frame-2 maximum is at an adjacent point. The full interval selects the same point in both frames.
    for point in (502, 602, 702, 902, 1102):
        first[point], second[point], second[point + 1] = 1200, 440, 880
    first[912] = second[912] = 500
    # Ni remains flat, so it must retain its configured viewer position and export blank intensity cells.
    pack = lambda frame: struct.pack(f'<{count}H', *frame)
    burn, dark = pack(first) + pack(second), pack(darks)
    sha = lambda value: hashlib.sha256(value).hexdigest()
    with database.write() as db:
        version = db.execute('SELECT * FROM method_versions WHERE id=?', (version_id,)).fetchone()
        conditions = json.loads(version['payload_json'])['conditions']
        layout = {'ccd_indices': [0], 'gap_points': json.loads(db.execute(
            'SELECT gap_points_json FROM ccd_layouts WHERE id=?', (conditions['ccd_layout_id'],)
        ).fetchone()[0]), 'ws_cof': json.loads(db.execute(
            'SELECT coefficients_json FROM dispersion_calibrations WHERE id=?', (conditions['dispersion_calibration_id'],)
        ).fetchone()[0])}
        db.execute("UPDATE spectrum_bands SET source_sha256=?, format='cmt', sample_name='=sample', "
                   "ccd_count=1, ccd_indices_json='[0]', points_per_ccd=?, layout_json=?, ignition_json=?, "
                   "mean_blob=NULL, burn_adcs_blob=?, dark_adcs_blob=?, burn_sha256=?, dark_sha256=? WHERE id=1",
                   (source, count, json.dumps(layout), json.dumps({'burn_count': 2, 'dark_count': 1, 'burn_cyc': 2, 'dark_cyc': 4}),
                    burn, dark, sha(burn), sha(dark)))
        row = dict(db.execute('SELECT * FROM spectrum_bands WHERE id=1').fetchone())
        row.pop('id')
        row.update(record_index=1, band_id=8, sample_name='第二条')
        db.execute(f"INSERT INTO spectrum_bands({','.join(row)}) VALUES ({','.join('?' for _ in row)})", tuple(row.values()))
        task_id, sample_id = AcquisitionRecordImporter().bind(db).import_record(ImportedAcquisition(
            name='全时样品', layout_id=conditions['ccd_layout_id'], method_version_id=version_id,
            method_id=version['method_id'], method_version=1, sample_name='新版样品', original_sample_name='新版样品',
            source_record_id='raw:1', source_sha256=source, measure_time=None,
            interval_start=1, frame_count=2, bands=[ImportedBand(0, count, [first, second], [darks])],
            actor_user_id=None, created_at=utc_now(), burn_cycle_seconds=2, dark_cycle_seconds=4,
        ))
        db.execute("""INSERT INTO postprocessing_prepared_targets(
            id, name, storage_mode, layout_json, ignition_json, records_json, created_at, updated_at
            ) VALUES ('batch', '预备摄谱', 'full_interval', '{}', '{}', ?, ?, ?)""",
                   (json.dumps([{'id': sample_id}]), utc_now(), utc_now()))
    with TestClient(create_app(config)) as client:
        root = '/api/v1/postprocessing/full-time'
        assert client.get(root).status_code == 401
        assert client.post(root + '/export', json={'source_id': f'raw:{source}', 'start_frame': 1, 'end_frame': 2}).status_code == 401
        client.post('/api/v1/auth/bootstrap', json={'username': 'operator', 'password': 'batch-test-password'})
        token = client.post('/api/v1/auth/login', json={'username': 'operator', 'password': 'batch-test-password'}).json()['access_token']
        client.headers['Authorization'] = f'Bearer {token}'
        assert client.post('/api/v1/methods/current', json={'method_id': version['method_id']}).is_success
        assert client.get('/api/v1/legacy-migration/open-options').json()['full-time']['extensions'] == ['cmt']
        records = {item['id']: item for item in client.get(root).json()['sources']}
        assert records[f'raw:{source}']['record_count'] == 2
        assert records[f'task:{task_id}']['record_count'] == 1
        for group in ('prepared:batch', f'task:{task_id}'):
            catalog = client.get('/api/v1/spectra/records', params={'group': group, 'limit': 1}).json()
            assert [item['id'] for item in catalog] == [f'sample:{sample_id}']
            assert catalog[0]['file_group_key'] == 'prepared:batch'
        files = client.get('/api/v1/spectra/files', params={'kind': 'sample'}).json()
        assert {item['key']: item['task_name'] for item in files}['prepared:batch'] == '预备摄谱'
        assert not any(item['key'] == f'task:{task_id}' for item in files)

        for identifier in ('raw:1', f'sample:{sample_id}'):
            response = client.get(f'/api/v1/spectra/{identifier}/calibration?scope=reference&exposure_start=1&exposure_end=2')
            assert response.is_success, response.text
            assert [item['point'] for item in response.json()['positions']] == [502]
            response = client.get(f'/api/v1/spectra/{identifier}/calibration?scope=all&exposure_start=1&exposure_end=2')
            assert response.is_success, response.text
            positions = {item['element']: item['point'] for item in response.json()['positions']}
            assert positions['Cu'] == 902
            assert positions['Ni'] is None
            endpoint = f'/api/v1/spectra/{identifier}/calibration'
            window = {'exposure_start': 1, 'exposure_end': 2}
            reference = client.post(endpoint, json=window | {'scope': 'reference'})
            assert reference.is_success, reference.text
            positions = reference.json()['positions']
            ref = next(item for item in positions if item['reference'])
            cu = next(item for item in positions if item['element'] == 'Cu')
            assert (ref['expected_point'], ref['point'], ref['found']) == (500, 502, True)
            assert (cu['expected_point'], cu['point'], cu['found']) == (900, 902, None)
            prior = {item['id']: item['point'] for item in positions if item['point'] is not None}
            corrected = client.post(endpoint, json=window | {'scope': 'all', 'prior_positions': prior})
            assert corrected.is_success, corrected.text
            assert next(item for item in corrected.json()['positions'] if item['element'] == 'Cu')['point'] == 902
            # A center outside the original scan window must remain a useful search anchor.
            moved = client.post(endpoint, json=window | {'scope': 'all', 'prior_positions': prior | {cu['id']: 909}})
            assert moved.is_success, moved.text
            assert next(item for item in moved.json()['positions'] if item['element'] == 'Cu')['point'] == 912
            assert client.post(endpoint, json={'scope': 'all', 'exposure_start': 2, 'exposure_end': 1}).status_code == 422

        sample_url = f'/api/v1/spectra/sample:{sample_id}'
        interval = {'exposure_start': 1, 'exposure_end': 2}
        for mode, expected in (('stored', 820), ('legacy_2_0_2', 405)):
            view = client.get(sample_url, params=interval | {'intensity_mode': mode}).raise_for_status().json()
            assert view['intensity_mode'] == mode
            assert view['ccd']['points'][902]['value'] == expected
            content, _, _ = SpectrumViewerService(database).export_csv(
                f'sample:{sample_id}', intensity_mode=mode, **interval,
            )
            points = csv.DictReader(StringIO(content.decode('utf-8-sig')))
            assert float(next(row for row in points if row['point_index'] == '902')['value']) == expected
        frame = client.get(sample_url, params={'detail': 'frame', 'intensity_mode': 'legacy_2_0_2'}).json()
        assert frame['intensity_mode'] == 'stored' and frame['frame_detail']['ccd']['points'][902]['value'] == 1200

        for identifier, expected_count in ((f'raw:{source}', 2), (f'task:{task_id}', 1)):
            payload = {'source_id': identifier, 'method_version_id': version_id, 'start_frame': 1, 'end_frame': 2}
            response = client.post(root + '/export', json=payload)
            assert response.is_success, response.text
            assert client.get(root).json()['sources'][0]['id'] == identifier
            workbook = load_workbook(BytesIO(response.content), read_only=True)
            try:
                frame_rows = list(workbook['逐帧强度'].values)
                assert len(frame_rows) == expected_count * 2 + 1
                assert [row[6] for row in frame_rows[1:3]] == [595, 215]
                assert [row[2:4] for row in frame_rows[1:3]] == [(1, 2), (2, 4)]
                assert all(len(row) < 9 or row[8] is None for row in frame_rows[1:])
                if expected_count == 2:
                    assert next(workbook['逐帧强度'].iter_rows(min_row=2, max_row=2))[1].data_type == 's'
                assert any(row[-1] == '未检出有效峰' and row[2] == 'Ni' for row in list(workbook['谱线峰位'].values)[1:])
            finally:
                workbook.close()
            assert client.post(root + '/export', json=payload | {'end_frame': 3}).status_code == 422
        assert client.post(root + '/export', json={'source_id': f'raw:{source}', 'method_version_id': version_id + 1,
                                                  'start_frame': 1, 'end_frame': 2}).status_code == 409
        # One incompatible curve later in a batch must not reuse the first
        # record's line calibration or produce an apparently successful file.
        wrong = layout['ws_cof'].copy()
        wrong[2] += 5000
        with database.write() as db:
            db.execute("UPDATE spectrum_bands SET layout_json=? WHERE source_sha256=? AND record_index=1",
                       (json.dumps(layout | {'ws_cof': wrong}), source))
        catalog = client.get('/api/v1/spectra/records', params={'group': f'raw:{source}'}).json()
        second = next(record['id'] for record in catalog if record['record_index'] == 1)
        display = client.get(f'/api/v1/spectra/{second}', params={'method_version_id': version_id}).json()
        assert display['method_compatible'] is False and display['observation_lines'] == []
        assert display['reference_offset_points'] == 0 and '偏移超限' in display['method_notice']
        for blocked in (client.get(f'/api/v1/spectra/{second}/calibration?scope=reference'),
                        client.post(f'/api/v1/spectra/{second}/calibration',
                                    json={'scope': 'all', 'method_version_id': version_id})):
            assert blocked.status_code == 422
            assert blocked.json()['detail']['code'] == 'spectrum_calibration_layout_incompatible'
        incompatible = client.post(root + '/export', json={'source_id': f'raw:{source}', 'method_version_id': version_id,
                                                          'start_frame': 1, 'end_frame': 2})
        assert incompatible.status_code == 422
        assert incompatible.json()['detail']['code'] == 'full_time_layout_incompatible'
        assert incompatible.json()['detail']['details'] == {'record_number': 2, 'reason': 'dispersion_offset'}
        point_url = f'/api/v1/spectra/sample:{sample_id}/point-details'
        audited = client.get(point_url, params={'point': 502})
        assert audited.is_success, audited.text
        evidence = audited.json()
        digest = evidence.pop('sha256')
        assert digest == sha(json.dumps(evidence, sort_keys=True, ensure_ascii=False).encode('utf-8'))
        numbering = '/api/v1/spectra/sample-numbers'
        task_group = {'group': f'task:{task_id}'}
        initial_numbers = client.get(numbering, params=task_group).json()
        saved = client.put(numbering, params=task_group, json={
            'revision': initial_numbers['revision'], 'entries': [{'name': '采集样号', 'repeats': 1}],
        })
        assert saved.is_success, saved.text
        assert client.get(numbering, params={'group': 'prepared:batch'}).json() == saved.json()
        assert client.get(f'/api/v1/spectra/sample:{sample_id}').json()['sample_name'] == '采集样号'
        assert client.get(point_url, params={'point': 502}).json()['sample_name'] == '采集样号'
        exported = client.post(root + '/export', json=payload | {'source_id': 'prepared:batch:1'}).raise_for_status()
        workbook = load_workbook(BytesIO(exported.content), read_only=True)
        try:
            for sheet in ('逐帧强度', '谱线峰位'):
                assert {row[1] for row in list(workbook[sheet].values)[1:]} == {'采集样号'}
        finally:
            workbook.close()
        with database.write() as db:
            repeat = dict(db.execute('SELECT * FROM acquisition_samples WHERE id=?', (sample_id,)).fetchone())
            repeat.pop('id')
            repeat['repeat_index'] += 1
            db.execute(f"INSERT INTO acquisition_samples({','.join(repeat)}) VALUES ({','.join('?' for _ in repeat)})",
                       tuple(repeat.values()))
        assert client.put(numbering, params=task_group, json={'revision': saved.json()['revision'], 'entries': []}).status_code == 409
        assert [item['sample_name'] for item in client.get(numbering, params=task_group).json()['records']] == ['采集样号', '新版样品']
        raw_group = {'group': f'raw:{source}'}
        original = client.get(numbering, params=raw_group).json()
        payload = {'revision': original['revision'], 'entries': [{'name': '查看样号', 'repeats': 2}]}
        saved = client.put(numbering, params=raw_group, json=payload)
        assert saved.is_success, saved.text
        assert [(record['sample_name'], record['sample_no']) for record in saved.json()['records']] == [('查看样号', 1)] * 2
        assert client.get('/api/v1/spectra/records', params=raw_group | {'query': '查看样号', 'limit': 1, 'offset': 1}).json()[0]['sample_name'] == '查看样号'
        assert client.put(numbering, params=raw_group, json=payload).status_code == 409
        saved = client.put(numbering, params=raw_group, json={
            'revision': saved.json()['revision'], 'entries': [{'name': '查看样号', 'repeats': 1}],
            'preserve_remaining': True,
        }).raise_for_status()
        assert [record['sample_no'] for record in saved.json()['records']] == [2, 1]
        cleared = client.put(numbering, params=raw_group, json={'revision': saved.json()['revision'], 'entries': []})
        assert [(record['sample_name'], record['sample_no']) for record in cleared.json()['records']] == [(None, 0)] * 2
        assert client.get('/api/v1/spectra/raw:1').json()['sample_name'] is None
        with database.write() as db:
            assert db.execute('SELECT sample_name FROM spectrum_bands WHERE id=1').fetchone()[0] == '=sample'
            assert db.execute('SELECT sample_name FROM acquisition_samples WHERE id=?', (sample_id,)).fetchone()[0] == '新版样品'
            assert db.execute("SELECT COUNT(*) FROM audit_events WHERE action='spectrum.sample_numbers.save'").fetchone()[0] == 4
            db.execute('DROP TRIGGER acquisition_frames_raw_immutable_update')
            db.execute("UPDATE acquisition_frames SET points_blob=zeroblob(length(points_blob)) "
                       "WHERE task_id=? AND phase='burn' AND frame_index=0", (task_id,))
        corrupt = client.get(point_url, params={'point': 502})
        assert corrupt.status_code == 409
        assert corrupt.json()['detail']['code'] == 'spectrum_frame_integrity_failed'
        assert client.post(root + '/export', json={
            'source_id': f'task:{task_id}', 'method_version_id': version_id, 'start_frame': 1, 'end_frame': 2,
        }).is_client_error

    with database.read() as db:
        assert tuple(db.execute('SELECT burn_adcs_blob, dark_adcs_blob FROM spectrum_bands WHERE id=1').fetchone()) == (burn, dark)
        assert db.execute("SELECT COUNT(*) FROM audit_events WHERE action='postprocessing.full_time.export'").fetchone()[0] == 3
