"""EDT preparation: numerical evidence, target decisions, identity and rollback."""
import hashlib
import json
import sqlite3
import struct
import uuid

import pytest

from tests.test_s18_postprocessing import _fixture, _seed_method_curve
from backend.modules.methods import MethodService
from backend.modules.postprocessing import PostProcessingError
from backend.modules.spectrum_viewer import SpectrumViewerService
from tests.test_sample_current_context import client_state
from backend.schemas.methods import MethodCondition


def seed_prepared(database):
    method, version, _ = _seed_method_curve(database)
    with database.write() as db:
        db.execute("UPDATE ccd_layouts SET ccds_per_frame=2,gap_points_json='[0]' WHERE id=2")
        calibration = db.execute(
            "INSERT INTO dispersion_calibrations(name,ccd_layout_id,wavelength_min,wavelength_max,coefficients_json,created_at) "
            "VALUES ('prepared tiny',2,1,10,'[0,1,-1]','2026-11-05T00:00:00+00:00')"
        ).lastrowid
        payload = json.loads(db.execute('SELECT payload_json FROM method_versions WHERE id=?', (version,)).fetchone()[0])
        payload['conditions'] = MethodCondition(ccd_layout_id=2, dispersion_calibration_id=calibration, frame_count=2,
            reference_wavelength_nm=200, selected_ccds=[0, 1],
            angle_exposures=[{'angle_deg': 0, 'storage_mode': 'averaged', 'start_frame': 1, 'end_frame': 2}]).model_dump()
        payload['legacy_migration'] = {'legacy_method_id': 88}
        version = db.execute("INSERT INTO method_versions(method_id,version,state,payload_json,created_at) VALUES (?,2,'published',?,'2026-11-05T00:00:00+00:00')",
                             (method, json.dumps(payload))).lastrowid
        db.execute('UPDATE methods SET current_version=2 WHERE id=?', (method,))
        layout = MethodService(database).bind_geometry(db, payload['conditions']).prepared_layout()
        layout['legacy_method_id'] = 77
        layout['ws_cof'] = [0.001, 1.0, 3.0]
        db.execute('UPDATE spectrum_bands SET layout_json=?,ignition_json=?,dark_adcs_blob=?',
                   (json.dumps(layout), json.dumps({'burn_count': 3, 'dark_count': 1, 'burn_cyc': 2, 'dark_cyc': 1}), struct.pack('<6H', *([1]*6))))
    MethodService(database).open(method, None)
    return version


@pytest.fixture
def prepared(tmp_path):
    database, service = _fixture(tmp_path)
    version = seed_prepared(database)
    return database, service.prepared, version


def input_for(version, **changes):
    return dict(request_id=uuid.uuid4().hex, source_sha256='source-sha', record_ids=['raw:1'], target_name='输出样品',
                storage_mode='averaged', start_frame=2, end_frame=3, use_method_id=True,
                same_name_strategy='error', expected_method_version_id=version) | changes


def test_mean_frames_and_viewer_share_target_identity(prepared):
    database, service, version = prepared
    result = service.import_records(input_for(version), None)
    target = result['target']
    assert target['method_version_id'] == version and target['legacy_method_id'] == 88
    sample = target['records'][0]['id']
    assert target['records'][0]['name'] == 'band'
    with database.read() as db:
        band = db.execute('SELECT * FROM acquisition_sample_bands WHERE sample_id=? AND ccd_index=0', (sample,)).fetchone()
        # Mean of frames 2,3 / 2 seconds, minus one-second dark=1.
        assert struct.unpack('<3f', band['mean_blob']) == (0.25, 0.75, 1.25)
        assert band['burn_frames_blob'] is None and band['dark_frames_blob'] is None
    viewer = SpectrumViewerService(database)
    group = 'prepared:' + target['id']
    assert viewer.files(kind='sample')[0]['key'] == group
    assert len(viewer.list(kind='sample', group=group)) == 1
    detail = viewer.get(f'sample:{sample}')
    assert detail['sample_name'] == 'band'
    assert detail['measure_time'] == '2026-08-14T08:00:00+08:00'
    assert detail['ccd']['points'][0]['wavelength_nm'] is not None


def test_full_time_preserves_selected_burn_and_all_dark(prepared):
    database, service, version = prepared
    result = service.import_records(input_for(version, storage_mode='full_interval'), None)
    with database.read() as db:
        band = db.execute('SELECT * FROM acquisition_sample_bands WHERE sample_id=? AND ccd_index=1', (result['target']['records'][0]['id'],)).fetchone()
        assert bytes(band['burn_frames_blob']) == struct.pack('<6H', 5, 6, 7, 6, 7, 8)
        assert bytes(band['dark_frames_blob']) == struct.pack('<3H', 1, 1, 1)
    with pytest.raises(PostProcessingError, match='小于当前方法'):
        service.import_records(input_for(version, storage_mode='full_interval', start_frame=3), None)


def test_full_time_active_membership_history_number_groups_and_stale_exports(tmp_path):
    from backend.modules.spectrum_viewer import SpectrumViewerError
    database, service = _fixture(tmp_path)
    version = seed_prepared(database)
    viewer = SpectrumViewerService(database)

    def save(strategy='error', revision=None):
        return service.prepared.import_records(input_for(version, storage_mode='full_interval',
            same_name_strategy=strategy, expected_target_revision=revision), None)['target']

    first = save()
    second = save('append', first['revision'])
    group = 'prepared:' + second['id']
    active = f"{group}:{second['revision']}"
    options = {item['id']: item for item in service.full_time.options()['sources']}
    assert options[active]['record_count'] == 2
    assert [options[f"task:{item['task_id']}"]['collection_position'] for item in second['records']] == [1, 2]
    original = viewer.sample_numbers(group)
    assert len({r['number_group'] for r in original['records']}) == 2
    merged = viewer.save_sample_numbers(group, original['revision'], [{'name': 'Y', 'repeats': 2}], None)
    split = viewer.save_sample_numbers(group, merged['revision'], [{'name': 'Y', 'repeats': 1}], None,
                                       preserve_remaining=True)
    assert merged['revision'] != split['revision']
    assert len({r['number_group'] for r in split['records']}) == 2
    assert split == viewer.sample_numbers(group)
    with pytest.raises(SpectrumViewerError, match='已变更'):
        viewer.save_sample_numbers(group, merged['revision'], [], None)
    page = service.recalculation_options(1)
    assert page['sources'][0]['id'] == f"sample:{second['records'][1]['id']}"
    history = service.recalculation_options(1, page='samples', before_sample=page['next_sample'])
    assert history['sources'][0]['id'] == f"sample:{first['records'][0]['id']}"
    third = save('replace', second['revision'])
    current = {item['id']: item for item in service.full_time.options()['sources']}
    assert active not in current
    assert current[f"{group}:{third['revision']}"]['record_count'] == 1
    assert all(current[f"task:{item['task_id']}"]['replaced'] for item in second['records'])
    with pytest.raises(PostProcessingError, match='更换或追加'):
        service.full_time.export({'source_id': active, 'start_frame': 1, 'end_frame': 2}, None)


def test_corrupt_same_size_edt_rejected_before_preparation(prepared):
    database, service, version = prepared
    with database.write() as db:
        blob = bytes(db.execute("SELECT burn_adcs_blob FROM spectrum_bands WHERE id=1").fetchone()[0])
        db.execute("UPDATE spectrum_bands SET burn_sha256=?,burn_adcs_blob=? WHERE id=1",
                   (hashlib.sha256(blob).hexdigest(), b'\xff\xff' + blob[2:]))
    with pytest.raises(PostProcessingError, match='哈希'):
        service.import_records(input_for(version), None)
    with database.read() as db:
        assert db.execute('SELECT count(*) FROM postprocessing_prepared_targets').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM acquisition_samples').fetchone()[0] == 0


def test_append_keeps_target_method_and_replace_preserves_history(prepared):
    database, service, version = prepared
    first = service.import_records(input_for(version, use_method_id=False), None)['target']
    assert first['method_version_id'] is None and first['legacy_method_id'] == 77
    with pytest.raises(PostProcessingError, match='已存在'):
        service.import_records(input_for(version), None)
    second = service.import_records(input_for(version, same_name_strategy='append', expected_target_revision=first['revision']), None)['target']
    assert len(second['records']) == 2 and second['method_version_id'] is None
    third = service.import_records(input_for(version, same_name_strategy='replace', expected_target_revision=second['revision']), None)['target']
    assert len(third['records']) == 1 and third['method_version_id'] == version
    with database.read() as db:
        assert db.execute('SELECT COUNT(*) FROM acquisition_samples').fetchone()[0] == 3
        assert not db.execute('PRAGMA foreign_key_check').fetchall()


def test_retries_are_idempotent_and_stale_target_is_rejected(prepared):
    database, service, version = prepared
    payload = input_for(version)
    first = service.import_records(payload, None)
    assert service.import_records(payload, None)['reused']
    with pytest.raises(PostProcessingError, match='不能更改参数'):
        service.import_records(payload | {'end_frame': 2}, None)
    with pytest.raises(PostProcessingError, match='已更新'):
        service.import_records(input_for(version, same_name_strategy='append', expected_target_revision=9), None)
    with database.read() as db:
        assert db.execute('SELECT COUNT(*) FROM acquisition_samples').fetchone()[0] == 1


@pytest.mark.parametrize('change,match', [({'end_frame': 4}, '区间'), ({'source_sha256': 'other'}, '当前蒸发文件'),
                                        ({'expected_method_version_id': 999}, '当前方法已改变')])
def test_invalid_imports_do_not_write(prepared, change, match):
    database, service, version = prepared
    with database.read() as db: before = list(db.iterdump())
    with pytest.raises(PostProcessingError, match=match): service.import_records(input_for(version, **change), None)
    with database.read() as db: assert list(db.iterdump()) == before


def test_failed_final_audit_rolls_back_conversion_and_target(prepared):
    database, service, version = prepared
    with database.write() as db:
        db.execute("CREATE TRIGGER reject_prepared BEFORE INSERT ON audit_events WHEN NEW.action='postprocessing.prepared.import' "
                   "BEGIN SELECT RAISE(ABORT,'injected final failure'); END")
    with database.read() as db: before = list(db.iterdump())
    with pytest.raises(sqlite3.IntegrityError, match='injected final failure'):
        service.import_records(input_for(version), None)
    with database.read() as db: assert list(db.iterdump()) == before


def test_dispersion_uses_current_method_without_rewriting_source(prepared):
    database, service, version = prepared
    with database.read() as db: before = tuple(db.execute('SELECT * FROM spectrum_bands').fetchone())
    original = SpectrumViewerService(database).get('raw:1', detail='frame')['frame_detail']['ccd']['points'][0]['wavelength_nm']
    service.save_dispersion('source-sha', version, None)
    changed = SpectrumViewerService(database).get('raw:1', detail='frame')['frame_detail']['ccd']['points'][0]['wavelength_nm']
    assert changed != original
    with database.read() as db:
        assert tuple(db.execute('SELECT * FROM spectrum_bands').fetchone()) == before
        assert db.execute('SELECT method_version_id FROM postprocessing_prepared_dispersion').fetchone()[0] == version


def test_layout_and_append_ignition_mismatch_reject(prepared):
    database, service, version = prepared
    first = service.import_records(input_for(version, storage_mode='full_interval'), None)['target']
    with database.write() as db:
        ignition = json.loads(db.execute('SELECT ignition_json FROM spectrum_bands').fetchone()[0])
        ignition['burn_cyc'] = 1
        db.execute('UPDATE spectrum_bands SET ignition_json=?', (json.dumps(ignition),))
    with pytest.raises(PostProcessingError, match='激发条件不一致'):
        service.import_records(input_for(version, storage_mode='full_interval', same_name_strategy='append', expected_target_revision=first['revision']), None)
    with database.write() as db:
        layout = json.loads(db.execute('SELECT layout_json FROM spectrum_bands').fetchone()[0]); layout['ccd_indices'] = [1, 0]
        db.execute('UPDATE spectrum_bands SET layout_json=?', (json.dumps(layout),))
    with pytest.raises(PostProcessingError, match='谱板参数'):
        service.import_records(input_for(version, target_name='不兼容'), None)


def test_v28_upgrade_preserves_existing_records(tmp_path, monkeypatch):
    from backend import db as migration_runner

    with monkeypatch.context() as historical:
        historical.setattr(migration_runner, 'SCHEMA_VERSION', 27)
        historical.setattr(migration_runner, 'MIGRATIONS', tuple(
            step for step in migration_runner.MIGRATIONS if step[0] <= 27))
        database, _ = _fixture(tmp_path)
    with database.read() as db: before = tuple(db.execute('SELECT * FROM spectrum_bands').fetchone())
    database.initialize()
    with database.read() as db:
        assert tuple(db.execute('SELECT * FROM spectrum_bands').fetchone()) == before
        assert db.execute('SELECT COUNT(*) FROM postprocessing_prepared_targets').fetchone()[0] == 0
        assert db.execute('SELECT 1 FROM schema_migrations WHERE version=28').fetchone()
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'


def test_prepared_http_permissions_and_current_method(client_state):
    client, runtime, headers, call, _ = client_state
    options = call('/postprocessing/prepared-import')
    assert options['method']['title'] == 'current-method'
    body = input_for(options['method']['version_id'], record_ids=['raw:999'])
    assert client.post('/api/v1/postprocessing/prepared-import', json=body).status_code == 401
    assert client.post('/api/v1/postprocessing/prepared-import', headers=headers, json=body).status_code == 404
    roles = call('/roles')
    role = next(role for role in roles if role['name'] == 'read_only_auditor')
    call('/users', {'username': 'prepared-auditor', 'password': 'prepared-auditor-2026', 'role_ids': [role['id']]})
    token = client.post('/api/v1/auth/login', json={'username': 'prepared-auditor', 'password': 'prepared-auditor-2026'}).json()['access_token']
    readonly = {'Authorization': 'Bearer ' + token}
    assert client.get('/api/v1/postprocessing/prepared-import', headers=readonly).status_code == 200
    assert client.post('/api/v1/postprocessing/prepared-import', headers=readonly, json=body).status_code == 403
    assert client.post('/api/v1/postprocessing/prepared-dispersion', headers=readonly,
                       json={'source_sha256': 'source-sha', 'expected_method_version_id': options['method']['version_id']}).status_code == 403


def test_completed_native_evaporation_converts_and_traces_exact_frames(client_state):
    from backend.modules.acquisition import AcquisitionService, average_points

    client, runtime, headers, call, method = client_state
    database = runtime.database
    acquisition = AcquisitionService(database)
    task = acquisition.create_task({
        'task_kind': 'evaporation', 'name': '蒸发-原始记录', 'sample_name': 'E-001', 'method_id': method['id'],
        'pre_excitation_seconds': 0, 'burn_cycle_seconds': 2, 'dark_cycle_seconds': 1,
        'burn_frame_count': 3, 'dark_frame_count': 1, 'seed': 17,
    })
    path = '/postprocessing/prepared-import'
    assert call(path)['acquisition_sources'] == []
    acquisition.start(task['id'])
    for _ in range(8):
        complete = acquisition.step(task['id'])
        if complete['status'] == 'completed':
            break
    assert complete['status'] == 'completed'
    options = call(f"{path}?source_task_id={task['id']}")
    assert options['acquisition_sources'][0]['task_id'] == task['id']
    record, = options['records']
    original = complete['samples'][0]
    analysis = runtime.analysis_service()
    assert original['id'] not in {item['id'] for item in analysis.options()['samples']}
    rejected = client.post('/api/v1/analyses/runs', headers=headers,
                           json={'acquisition_sample_ids': [original['id']]})
    assert rejected.status_code == 409 and rejected.json()['detail']['code'] == 'analysis_sample_conversion_required'
    assert analysis.list_runs() == []
    assert (record['id'], record['measure_time'], record['source_sha256']) == (
        f"sample:{original['id']}", original['completed_at'], original['result_sha256'])
    assert record['ccd_indices'] == [0]
    bare = input_for(options['method']['version_id'], source_task_id=task['id'],
                     record_ids=[record['id']], storage_mode='full_interval')
    bare.pop('source_sha256')
    assert client.post('/api/v1' + path, headers=headers,
                       json=bare | {'source_sha256': 'unrelated-file'}).status_code == 422
    wrong = client.post('/api/v1' + path, headers=headers, json=bare | {'record_ids': ['raw:1']})
    assert wrong.status_code == 422 and wrong.json()['detail']['code'] == 'prepared_source_mismatch'
    with database.read() as db:
        original_band = dict(db.execute('SELECT * FROM acquisition_sample_bands WHERE sample_id=?',
                                        (original['id'],)).fetchone())
    reply = call(path, bare)
    assert call(path, bare)['reused']
    target = reply['target']
    output, = target['records']
    assert (output['name'], output['source_task_id'], output['source_record_id'], output['source_sha256'],
            output['start_frame'], output['end_frame']) == ('E-001', task['id'], record['id'], original['result_sha256'], 2, 3)
    size = original_band['points_count'] * 2
    burn = original_band['burn_frames_blob']
    dark = original_band['dark_frames_blob']
    viewer = SpectrumViewerService(database)
    assert viewer.list(kind='sample', group='prepared:' + target['id'])[0]['id'] == f"sample:{output['id']}"
    assert viewer.list(kind='sample', group=output['source_viewer_group'])[0]['id'] == record['id']
    assert viewer.get(f"sample:{output['id']}")['measure_time'] == original['completed_at']
    assert output['id'] in {item['id'] for item in analysis.options()['samples']}
    from tests.test_s16_analysis import _finish
    run = _finish(analysis, call('/analyses/runs', {'acquisition_sample_ids': [output['id']]}))
    assert run['status'] == 'completed' and analysis.build_quality(run['id'])['quality']['latest_snapshot']['groups']
    with database.read() as db:
        converted = db.execute('SELECT * FROM acquisition_sample_bands WHERE sample_id=?', (output['id'],)).fetchone()
        assert converted['burn_frames_blob'] == burn[size:]
        assert converted['dark_frames_blob'] == dark
        assert converted['burn_sha256'] == hashlib.sha256(burn[size:]).hexdigest()
        assert converted['mean_blob'] == average_points(
            [burn[size:2*size], burn[2*size:]], [dark], original_band['points_count'],
            burn_cycle_seconds=2, dark_cycle_seconds=1)
        report = json.loads(db.execute('SELECT report_json FROM postprocessing_conversion_runs WHERE id=?',
                                       (reply['run_id'],)).fetchone()[0])
        assert report['source_task_id'] == task['id'] and report['source_record_ids'] == [record['id']]
        assert dict(db.execute('SELECT * FROM acquisition_sample_bands WHERE sample_id=?',
                               (original['id'],)).fetchone()) == original_band

    with database.write() as db:
        # Deliberate corruption of this isolated fixture, after verifying that normal writes are blocked.
        with pytest.raises(sqlite3.IntegrityError, match='immutable'):
            db.execute('UPDATE acquisition_sample_bands SET burn_sha256=? WHERE sample_id=?', ('invalid', original['id']))
        db.execute('DROP TRIGGER acquisition_sample_bands_immutable_update')
        db.execute('UPDATE acquisition_sample_bands SET burn_sha256=? WHERE sample_id=?', ('invalid', original['id']))
    bad = client.post('/api/v1' + path, headers=headers,
                      json=bare | {'request_id': uuid.uuid4().hex, 'target_name': '受损源', 'storage_mode': 'averaged'})
    assert bad.status_code == 409 and bad.json()['detail']['code'] == 'prepared_acquisition_frames_invalid'
    assert all(item['name'] != '受损源' for item in call(path)['targets'])
    assert len(call(path)['targets']) == 1

