"""Replay a real SpecDirect method and CMT through the public operator workflow."""

import hashlib
import json
from pathlib import Path
from shutil import copy2

from tests.test_direct_legacy_open import workspace
from tests.test_s16_analysis import operator_calibration


def file_hash(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def test_manual_line_position_reaches_draft_and_measurement_start(workspace, tmp_path):
    client, runtime = workspace
    original = Path(__file__).resolve().parents[2] / 'Spec Source' / 'Bin'
    source_files = [original / name for name in ('DIRECT.MTD', 'DIRECT.CFG', 'DIRECT.OPT')]
    source_files.append(original / 'DATA' / '测试15-5_20170509_[2-16].cmt')
    copied = [Path(copy2(path, tmp_path / path.name)) for path in source_files]
    hashes = {path: file_hash(path) for path in [*source_files, *copied]}
    for path, purpose in ((copied[0], 'methods'), (copied[-1], 'analysis')):
        opened = client.post('/api/v1/legacy-migration/open-file', json={'path': str(path), 'purpose': purpose})
        assert opened.is_success, opened.text
    record = next(row['id'] for row in opened.json()['records'] if row['sample_no'] == 1)
    with runtime.database.read() as db:
        method = next(item for item in runtime.methods_service().bind_snapshots(db).published()
                      if item.payload.get('legacy_migration', {}).get('legacy_method_id') == 24)
        locator = runtime.methods_service().bind_geometry(db, method.payload['conditions'])
    imported = client.post('/api/v1/analyses/legacy-sources', params={'method_version_id': method.version_id}, json=[record])
    assert imported.is_success, imported.text
    created = client.post('/api/v1/analyses/runs', json={
        'acquisition_sample_ids': imported.json()['sample_ids'], 'method_version_id': method.version_id,
    })
    assert created.is_success, created.text
    run = created.json()
    url = f"/api/v1/analyses/runs/{run['id']}"
    calibration_url = f'{url}/spectra/0/calibration'
    receipt = operator_calibration(client, url)
    aligned = client.get(calibration_url, params={'measurement_passes': receipt['passes']}).json()['positions']
    reference = next(row for row in aligned if row['line_type'] == 'baseline')
    line = next(row for row in aligned if row['element'] == 'B')
    line_id, peak = line['line_id'], line['measured_point']
    saved_centers = {row['line_id']: row['measured_point'] for row in aligned}
    saved_centers[line_id] += 1
    seeded = client.post(calibration_url + '/preview', json={'search_points': saved_centers})
    assert seeded.is_success, seeded.text
    actual = next(row for row in seeded.json()['positions'] if row['line_id'] == line_id)
    assert actual['measured_point'] == peak and actual['offset_points'] == -1
    method_url = f"/api/v1/methods/{method.method.id}/lines"
    stored = client.get(method_url, params={'version': method.version}).raise_for_status().json()
    get_wave = lambda collection: next(item['actual_wavelength_nm'] for item in collection['lines'] if item['id'] == line_id)
    saved_peak = client.post(calibration_url, json={
        'measured_line_ids': [line_id], 'measurement_passes': receipt['passes'],
        'manual_points': {line_id: actual['measured_point']},
    })
    assert saved_peak.is_success, saved_peak.text
    assert saved_peak.json()['latest_version'] > method.version
    assert saved_peak.json()['published_version']['id'] == method.version_id
    assert get_wave(client.get(method_url).raise_for_status().json()) == actual['measured_wavelength_nm']
    assert client.get(method_url, params={'version': method.version}).raise_for_status().json() == stored
    manual = {line_id: peak + 1}
    for point, code in ((2048, 'analysis_manual_position_outside_ccd'),
                        (peak + 100, 'analysis_manual_wavelength_outside_tolerance')):
        rejected = client.post(f'{url}/start', json={'calibration': {**receipt, 'manual_points': {line_id: point}}})
        assert rejected.json()['detail']['code'] == code, rejected.text
        assert client.get(url).json()['status'] == 'draft'
    stale = client.post(f'{url}/start', json={
        'calibration': {**receipt, 'lines_source_key': '0' * 64, 'manual_points': manual},
    })
    assert stale.json()['detail']['code'] == 'analysis_measurement_calibration_stale', stale.text
    saved = client.post(calibration_url, json={
        'measured_line_ids': [line_id], 'measurement_passes': receipt['passes'],
        'manual_points': manual,
    })
    assert saved.is_success, saved.text
    draft = client.get(method_url).json()
    reference_shift = reference['measured_point'] - round(reference['theoretical_point'])
    expected_wavelength = locator.wavelength_at(line['ccd_index'], peak + 1 - reference_shift)
    assert get_wave(draft) == expected_wavelength
    assert get_wave(stored) != get_wave(draft)
    started = client.post(f'{url}/start', json={'calibration': {**receipt, 'manual_points': manual}})
    assert started.is_success, started.text
    assert started.json()['measurement_calibration']['positions'][line_id]['measured_point'] == peak + 1
    assert started.json()['input_sha256'] == run['input_sha256']
    measured = started.json()
    while measured['status'] == 'running':
        measured = client.post(f'{url}/step').raise_for_status().json()
    assert measured['status'] == 'completed'
    output = {'save_intensity': True, 'print_to_text': True, 'save_positions': True, 'print_intensity': False}
    combined = client.post(f'{url}/intensity-output', json=output).raise_for_status().json()
    assert {file['media_type'] for file in combined['files']} == {'application/json', 'text/plain'}
    assert get_wave(client.get(method_url).raise_for_status().json()) == expected_wavelength
    retry = client.post(f'{url}/intensity-output', json=output).raise_for_status().json()
    assert retry['method_draft']['latest_version'] == combined['method_draft']['latest_version']

    method_path = f'/api/v1/methods/{method.method.id}'
    edited = client.patch(method_path, json={'conditions': {'rsd_threshold': 23}}).raise_for_status().json()
    conflict = client.post(f'{url}/intensity-output', json=output)
    assert conflict.status_code == 409 and conflict.json()['detail']['code'] == 'method_calibration_version_changed'
    assert client.get(method_path).raise_for_status().json()['latest_version'] == edited['latest_version']
    assert client.get(url).raise_for_status().json()['result_sha256'] == measured['result_sha256']
    assert {path: file_hash(path) for path in hashes} == hashes


def test_real_cmt_drift_calibration_and_measurement_log(workspace):
    client, runtime = workspace
    original = Path(__file__).resolve().parents[2] / 'Spec Source' / 'Bin'
    cmt = original / 'DATA' / '测试15-5_20170509_[2-16].cmt'
    mtd = original / 'DIRECT.MTD'
    hashes = {path: file_hash(path) for path in (cmt, mtd)}

    for path, purpose in ((mtd, 'methods'), (cmt, 'analysis')):
        opened = client.post('/api/v1/legacy-migration/open-file', json={'path': str(path), 'purpose': purpose})
        assert opened.is_success, opened.text
    records = opened.json()['records']
    selected = [row['id'] for row in records if row['sample_no'] in (1, 2, 3)]
    assert len(selected) == 3
    with runtime.database.read() as db:
        method = next(item for item in runtime.methods_service().bind_snapshots(db).published()
                      if item.payload.get('legacy_migration', {}).get('legacy_method_id') == 24)
    with runtime.database.write() as db:
        # A second published calibration differs only by 25 points (350 μm).
        # The original CMT and the real method used to measure remain byte-for-byte intact.
        version = dict(db.execute('SELECT * FROM method_versions WHERE id=?', (method.version_id,)).fetchone())
        calibration = dict(db.execute('SELECT * FROM dispersion_calibrations WHERE id=?',
            (method.payload['conditions']['dispersion_calibration_id'],)).fetchone())
        calibration.pop('id')
        coefficients = json.loads(calibration['coefficients_json'])
        coefficients[2] += 25
        calibration.update(name='Drift boundary at 350 um', coefficients_json=json.dumps(coefficients))
        calibration_id = db.execute(f"INSERT INTO dispersion_calibrations ({','.join(calibration)}) "
            f"VALUES ({','.join('?' for _ in calibration)})", tuple(calibration.values())).lastrowid
        version.pop('id')
        version['version'] += 1
        payload = json.loads(version['payload_json'])
        payload['conditions']['dispersion_calibration_id'] = calibration_id
        version['payload_json'] = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        shifted = db.execute(f"INSERT INTO method_versions ({','.join(version)}) "
            f"VALUES ({','.join('?' for _ in version)})", tuple(version.values())).lastrowid

    profiles = client.get('/api/v1/devices/profiles').json()
    profile_id = next(row['id'] for row in profiles if row['transport'] == 'simulator')
    assert client.put('/api/v1/devices/current', json={'profile_id': profile_id}).is_success

    def set_drift(value):
        response = client.patch(f'/api/v1/devices/profiles/{profile_id}', json={'allow_ccd_drift_um': value})
        assert response.is_success, response.text

    def import_sample(version_id):
        return client.post('/api/v1/analyses/legacy-sources', params={'method_version_id': version_id}, json=selected)

    set_drift(349)
    refused = import_sample(shifted)
    assert refused.json()['detail']['code'] == 'analysis_legacy_geometry_mismatch', refused.text
    assert refused.json()['detail']['details']['offset_um'] == 350
    set_drift(350)
    accepted = import_sample(shifted)
    assert accepted.is_success, accepted.text
    imported = import_sample(method.version_id)
    assert imported.is_success, imported.text
    samples = imported.json()['sample_ids']

    def run_setup(*, slow=False):
        created = client.post('/api/v1/analyses/runs', json={
            'acquisition_sample_ids': samples, 'method_version_id': method.version_id, 'slow_mode': slow})
        assert created.is_success, created.text
        run = created.json()
        return run, f"/api/v1/analyses/runs/{run['id']}"

    def align(url, sample):
        missing = client.post(url + '/start')
        assert missing.json()['detail']['code'] == 'analysis_measurement_calibration_required', missing.text
        spectrum = f'{url}/spectra/{sample}/calibration'
        reference = client.get(spectrum, params={'scope': 'reference', 'measurement_passes': 1}).json()
        assert reference['measurement_ready'] and len(reference['positions']) == 1
        for passes in range(1, 10):
            lines = client.get(spectrum, params={'scope': 'all', 'measurement_passes': passes}).json()
            receipt = {'sample_position': sample, 'passes': passes, 'reference_source_key': reference['source_key'],
                       'lines_source_key': lines['source_key']}
            if lines['measurement_ready']:
                assert all(position['offset_points'] == 0 for position in lines['positions'])
                return receipt
            rejected = client.post(url + '/start', json={'calibration': receipt})
            assert rejected.json()['detail']['code'] == 'analysis_measurement_calibration_unstable', rejected.text
        raise AssertionError('Expected the real spectrum to converge')

    original_run, url = run_setup()
    first_spectrum = url + '/spectra/0/calibration'
    first_pass = client.get(first_spectrum, params={'scope': 'all', 'measurement_passes': 1}).json()
    final_pass = client.get(first_spectrum, params={'scope': 'all', 'measurement_passes': 2}).json()
    assert not first_pass['measurement_ready'] and final_pass['measurement_ready']
    assert [(p['element'], p['ccd_index'] + 1, p['measured_point'] + 1) for p in final_pass['positions']] == [
        ('基线', 5, 1183), ('B', 1, 44), ('Ge', 2, 1259), ('Ge', 2, 1259), ('Ge', 2, 1259),
        ('Sn', 3, 975), ('Fe', 6, 1036), ('Ge', 6, 1114), ('Ge', 6, 1114), ('Ag', 6, 1337),
    ]
    spectrum = client.get(url + '/spectra/0').json()
    intervals = [line['exposure_interval'] for line in spectrum['lines']
                 if line['element'] == 'Ge' and round(line['wavelength_nm'], 4) == 270.9626]
    assert intervals == [[1, 15], [1, 10], [5, 15]]
    receipt = align(url, 1)
    assert receipt['passes'] > 1
    mismatched = client.post(url + '/start', json={'calibration': {**receipt, 'sample_position': 0}})
    assert mismatched.json()['detail']['code'] == 'analysis_measurement_calibration_stale', mismatched.text
    started = client.post(url + '/start', json={'calibration': receipt})
    assert started.is_success, started.text
    run = started.json()
    assert run['input_sha256'] == original_run['input_sha256']
    anchors = run['measurement_calibration']['positions']
    assert run['current_sample_position'] == 1
    while run['status'] == 'running':
        response = client.post(url + '/step')
        assert response.is_success, response.text
        run = response.json()
    assert run['status'] == 'completed', run.get('failure_message')
    assert len(run['line_results']) == 3 * len(anchors) == 30
    ag = next(item for item in run['line_results'] if item['element'] == 'Ag' and item['sample_position'] == 0)
    spectrum = client.get(url + '/spectra/0', params={'line_id': ag['line_id']}).raise_for_status().json()
    slot, band = next((index, band) for index, band in enumerate(spectrum['bands']) if band['ccd_index'] == 5)
    point = ag['peak_position']
    assert point == 1336 and round(band['wavelengths_nm'][point], 4) == 328.0710
    details = client.get(url + '/spectra/0/point-details', params={'ccd': 5, 'band_position': slot, 'point': point})
    assert details.raise_for_status().json()['wavelength_nm'] == band['wavelengths_nm'][point]
    unshifted = client.get(url + '/spectra/0/point-details', params={'ccd': 5, 'band_position': slot, 'point': point,
                          'reference_offset_points': 0}).raise_for_status().json()
    assert round(unshifted['wavelength_nm'], 4) == 328.0309
    prior = {line['line_id']: line['peak_position'] for line in run['line_results'] if line['sample_position'] == 1}
    for line in run['line_results']:
        expected = prior[line['line_id']] if line['sample_position'] == 2 else anchors[line['line_id']]['measured_point']
        assert line['expected_position'] == expected
    events = list(reversed(client.get('/api/v1/logs?limit=100').json()))
    events = [row for row in events if (row['details'] or {}).get('task_id') == run['id'] and row['details'].get('source') == 'analysis']
    assert [event['details']['measurement']['sample_position'] for event in events
            if event['details']['code'] == 'analysis.measurement.sample'] == [1, 2, 0]
    line_logs = [event for event in events if event['details']['code'] == 'analysis.measurement.line']
    stored = sorted(run['line_results'], key=lambda line: line['id'])
    assert len(line_logs) == len(stored)
    for event, line in zip(line_logs, stored):
        fields = event['details']['measurement']
        assert fields['ccd'] == line['ccd_index'] + 1 and fields['point'] == line['peak_position'] + 1
        assert fields['interval'] == line['intermediates']['measurement_interval']
        assert (fields['peak'], fields['background']) == (line['peak_height'], line['background'])
        assert ('背景:' in event['message']) == (fields['background'] > 0)
    # SpecDirect 2.0.2's native measurement dock, original file records 1–3.
    old_values = [
        [(419.1, 0), (1083.0, 92.5), (1172.9, 88.9), (942.0, 89.9), (562.3, 0),
         (464.9, 161.3), (418.4, 149.6), (549.3, 116.7), (126.6, 86.4), (204.8, 181.4)],
        [(512.2, 0), (1277.7, 121.9), (1484.3, 136.5), (1198.5, 126.6), (679.3, 0),
         (580.7, 235.8), (714.3, 318.4), (622.2, 173.6), (181.5, 131.4), (428.6, 388.5)],
        [(456.2, 0), (1097.0, 106.0), (1386.9, 126.0), (1076.1, 104.7), (654.9, 0),
         (482.7, 180.5), (664.2, 234.8), (690.4, 191.9), (150.0, 101.8), (329.6, 281.4)],
    ]
    old_locations = [
        (5, 1183, [1, 15]), (2, 1259, [1, 15]), (2, 1259, [1, 10]), (2, 1259, [5, 15]),
        (6, 1036, [1, 15]), (6, 1114, [1, 15]), (6, 1114, [5, 10]), (1, 44, [1, 10]),
        (3, 975, [5, 15]), (6, 1337, [5, 10]),
    ]
    for sample_position, expected in enumerate(old_values):
        numeric = [event['details']['measurement'] for event in line_logs
                   if event['details']['measurement']['sample_position'] == sample_position]
        assert [(item['ccd'], item['point'], item['interval']) for item in numeric] == old_locations
        assert [(round(item['peak'], 1), round(item['background'], 1)) for item in numeric] == expected

    assert client.patch('/api/v1/settings', json={'analysis': {'log_analysis': False}}).is_success
    quiet, url = run_setup(slow=True)
    assert client.post(url + '/start', json={'calibration': align(url, 0)}).is_success
    pending = client.post(url + '/step').json()
    assert pending['status'] == 'paused'
    shifted_point = pending['checkpoint']['automatic_position'] + 4
    saved = client.post(url + '/intervene', json={'action': 'accept', 'adjusted_position': shifted_point,
                                                  'reason': '验证基线移位告警'}).json()
    assert len(saved['line_results']) == 1
    assert not any(item['code'].startswith('analysis.measurement.') for item in saved['messages'])
    warnings = [item for item in saved['messages'] if item['code'] == 'analysis.reference_shift_warning']
    assert len(warnings) == 1 and warnings[0]['details']['offset_points'] == 4
    assert saved['id'] == quiet['id']

    # Reopening a previously imported MTD repairs a draft, preserving historical published inputs.
    damaged = json.loads(version['payload_json'])
    damaged['conditions']['legacy_exposure_mode'] = False
    damaged['conditions'].pop('exposure_mode', None)
    for line in damaged['lines']:
        line.update(exposure_start_frame=None, exposure_end_frame=None)
    evidence = damaged['legacy_migration']['evidence']['lines'][0]
    evidence.update(exposure_start_frame=5, exposure_end_frame=5)
    damaged_content = json.dumps(damaged, ensure_ascii=False, sort_keys=True)
    with runtime.database.write() as db:
        version['version'] += 1
        version['payload_json'] = damaged_content
        old_import = db.execute(f"INSERT INTO method_versions ({','.join(version)}) "
            f"VALUES ({','.join('?' for _ in version)})", tuple(version.values())).lastrowid
    reopened = client.post('/api/v1/legacy-migration/open-file', json={'path': str(mtd), 'purpose': 'methods'})
    assert reopened.is_success, reopened.text
    assert any(issue['code'] == 'legacy_exposure_draft_repaired' for issue in reopened.json()['issues'])
    with runtime.database.read() as db:
        rows = db.execute('SELECT id,state,payload_json FROM method_versions WHERE method_id=? ORDER BY version DESC',
                          (method.method.id,)).fetchall()
    assert rows[0]['state'] == 'draft' and rows[1]['id'] == old_import
    assert rows[1]['payload_json'] == damaged_content
    repaired = json.loads(rows[0]['payload_json'])
    assert repaired['conditions']['legacy_exposure_mode']
    single = next(line for line in repaired['lines'] if line['id'] == evidence['normalized_id'])
    assert (single['exposure_start_frame'], single['exposure_end_frame']) == (5, 5)
    assert {path: file_hash(path) for path in hashes} == hashes
