"""Capture workbench coordinates, live evidence and temporary exposure reads."""
from base64 import b64decode
import struct

from fastapi.testclient import TestClient

from backend.config import AppConfig
from backend.db import Database
from backend.main import create_app
from backend.runtime import Runtime
from tests.test_sample_turn_integration import finish_repeat, seed


def test_saved_capture_positions_are_for_one_repeat_and_turn_and_frozen_in_new_analysis(tmp_path):
    database, method_id = seed(tmp_path)
    with database.write() as db:
        db.execute('DROP TABLE acquisition_saved_line_positions')
        db.execute('DELETE FROM schema_migrations WHERE version>=37')
    database = Database(database.path)
    database.initialize()
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    acquisition = runtime.acquisition_service()
    task = acquisition.create_task({'method_id': method_id, 'method_version': 2, 'repeat_count': 2})
    task = finish_repeat(acquisition, task['id'])
    assert task['status'] == 'between_repeats'
    stopped = acquisition.stop(task['id'])
    assert stopped['status'] == 'between_repeats' and stopped['stop_confirmed']
    sample = task['samples'][0]
    bands = acquisition.band(sample['id'], include_points=True)
    analysis = runtime.analysis_service()
    payload = {'acquisition_sample_ids': [sample['id']], 'sample_names': ['QA1']}
    old_run = analysis.create_run(payload)
    root = f"/api/v1/acquisitions/tasks/{task['id']}"

    with TestClient(create_app(runtime=runtime)) as client:
        credentials = {'username': 'operator', 'password': 'correct-horse'}
        client.post('/api/v1/auth/bootstrap', json=credentials).raise_for_status()
        token = client.post('/api/v1/auth/login', json=credentials).raise_for_status().json()['access_token']
        client.headers['Authorization'] = f'Bearer {token}'
        observed = client.get(f'{root}/observation-lines?turn_index=1&repeat_index=0').raise_for_status().json()
        line = next(row for row in observed['lines'] if row['line_type'] == 'analysis')
        line_id = line['id']
        point = line['point_index'] + 1
        patch = {'turn_index': 1, 'repeat_index': 0, 'positions': {line_id: point}, 'previous_positions': {}}
        url = f"/api/v1/analyses/completed-samples/{sample['id']}/concentrations"
        turn = {'turn_index': 1, 'positions': {line_id: point}}
        assert client.post(url, json={'turns': [{**turn, 'turn_index': 0}]}).status_code == 422
        trial = client.post(url, json={'turns': [turn]}).raise_for_status().json()
        assert client.get(f'{root}/observation-lines?turn_index=1&repeat_index=0').json()['saved_positions'] == {}
        assert client.put(f'{root}/saved-positions', json={**patch, 'turn_index': 0}).status_code == 422
        assert client.put(f'{root}/saved-positions', json={**patch, 'repeat_index': 1}).status_code == 409
        assert client.put(f'{root}/saved-positions', json={**patch, 'positions': {line_id: 999999}}).status_code == 422
        assert client.put(f'{root}/saved-positions', json=patch).raise_for_status().json() == {'positions': {line_id: point}}
        assert client.put(f'{root}/saved-positions', json={**patch, 'positions': {line_id: point + 1}}).status_code == 409
        assert client.get(f'{root}/observation-lines?turn_index=0&repeat_index=0').json()['saved_positions'] == {}
        assert client.get(f'{root}/observation-lines?turn_index=1&repeat_index=0').json()['saved_positions'] == {line_id: point}
        assert client.get(url).raise_for_status().json() == trial
        preview = next(item for item in trial['rows'] if item['line_id'] == line_id)
        assert preview['peak_found'] and preview['point_index'] == 905
        run = analysis.create_run(payload)
        assert next(row for row in analysis.spectrum(run['id'], 0, acquisition)['lines'] if row['id'] == line_id)['point'] == point
        original = next(row for row in analysis.spectrum(old_run['id'], 0, acquisition)['lines'] if row['id'] == line_id)
        assert round(original['point']) == line['point_index']
        response = client.put(f'{root}/saved-positions', json={**patch, 'positions': {}, 'previous_positions': {line_id: point}})
        response.raise_for_status()

    result = analysis.start(run['id'])
    for _ in range(30):
        if result['status'] == 'completed':
            break
        result = analysis.step(run['id'])
    assert result['status'] == 'completed'
    row = next(row for row in result['line_results'] if row['line_id'] == str(line_id))
    assert row['intermediates']['saved_capture_position'] == point == 901
    assert row['peak_position'] == row['intermediates']['search']['position'] == preview['point_index']
    assert row['intermediates']['search']['found']
    assert row['intermediates']['turn_index'] == 1
    task = finish_repeat(acquisition, task['id'])
    assert task['completed_repeats'] == 2
    assert task['samples'][0]['id'] == sample['id']
    assert acquisition.band(sample['id'], include_points=True) == bands


def test_capture_observation_uses_current_band_and_preserves_saved_records(tmp_path):
    database, method_id = seed(tmp_path)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    service = runtime.acquisition_service()
    evaporation = service.create_task({'task_kind': 'evaporation', 'method_id': method_id, 'method_version': 2,
        'burn_frame_count': 2, 'dark_frame_count': 1, 'pre_excitation_seconds': 0, 'sampling_period_seconds': .01})
    sample = service.create_task({'method_id': method_id, 'method_version': 2, 'repeat_count': 1})

    with TestClient(create_app(runtime=runtime)) as client:
        credentials = {'username': 'operator', 'password': 'correct-horse'}
        client.post('/api/v1/auth/bootstrap', json=credentials).raise_for_status()
        token = client.post('/api/v1/auth/login', json=credentials).raise_for_status().json()['access_token']
        client.headers['Authorization'] = f'Bearer {token}'

        def get(task_id, action, **params):
            return client.get(f'/api/v1/acquisitions/tasks/{task_id}/observation-{action}', params={
                'turn_index': 0, **params})

        def correct(task_id, scope, **params):
            return client.post(f'/api/v1/acquisitions/tasks/{task_id}/observation-calibration', json={
                'scope': scope, 'turn_index': 0, 'repeat_index': 0, 'ccd_index': 0, **params})

        def check_shifted_search(task_id, line, points, *, turn_index=0):
            center = line['point_index']
            width = line['scan_width_points']
            moved_center = center + width
            assert center - width // 2 >= 0 and moved_center - width // 2 + width <= len(points)
            found = []
            for current, prior in ((center, {}), (moved_center, {line['id']: moved_center})):
                rows = correct(task_id, 'all', turn_index=turn_index, interval=[1, 1],
                               prior_positions=prior).raise_for_status().json()['positions']
                result = next(row for row in rows if row['id'] == line['id'])
                left = current - width // 2
                assert result['found'] and result['point'] == max(range(left, left + width), key=points.__getitem__)
                found.append(result['point'])
            assert found[0] != found[1]

        assert correct(evaporation['id'], 'reference').status_code == 409
        evaporation = finish_repeat(service, evaporation['id'])
        assert evaporation['status'] == 'completed'
        task_id = evaporation['id']
        saved = evaporation['samples'][0]
        # Moving the evaporation reference one point left changes the displayed
        # wavelength, never the detector point or its integration values.
        details = f"/api/v1/spectra/sample:{saved['id']}/point-details"
        query = {'ccd': 0, 'point': 768, 'reference_offset_points': 1}
        original = client.get(details, params={'ccd': 0, 'point': 768}).raise_for_status().json()
        adjacent = client.get(details, params={'ccd': 0, 'point': 769}).raise_for_status().json()
        shifted = client.get(details, params=query).raise_for_status().json()
        assert shifted['wavelength_nm'] == adjacent['wavelength_nm'] != original['wavelength_nm']
        assert shifted['rows'] == original['rows'] and shifted['point_index'] == 768
        copy = client.post(details + '/copy', params={**query, 'orientation': 'vertical'}).raise_for_status().json()
        assert copy['sha256'] == shifted['sha256'] and str(shifted['wavelength_nm']) in copy['text'].splitlines()[0]
        pdf = client.post(details + '/print', params=query).raise_for_status()
        assert pdf.content.startswith(b'%PDF')
        with database.read() as db:
            last = db.execute("SELECT json_extract(details_json, '$.detail_sha256') FROM audit_events "
                              "WHERE action='spectrum.print' ORDER BY id DESC LIMIT 1").fetchone()
            assert last[0] == shifted['sha256']
        assert client.get(details, params={'ccd': 0, 'point': 768}).json() == original
        snapshot = service.spectrum_snapshot(saved['id'], include_frames=True)
        ccd_frames = [row for row in snapshot['frames'] if row['ccd_index'] == 0]
        burns = [row for row in ccd_frames if row['phase'] == 'burn']
        dark = next(row['points'] for row in ccd_frames if row['phase'] == 'dark')
        packed = get(task_id, 'point-frames', repeat_index=0, ccd_index=0).raise_for_status().json()
        expected = [point for row in burns for point in row['points']] + dark
        assert (packed['burn_count'], packed['dark_count'], packed['point_count']) == (2, 1, len(dark))
        assert struct.unpack(f'<{len(expected)}H', b64decode(packed['frames_base64'])) == tuple(expected)
        observed = [get(task_id, 'band', repeat_index=0, ccd_index=0, start=number, end=number)
                    .raise_for_status().json()['points'] for number in (1, 2)]
        for points, burn in zip(observed, burns):
            expected = [max(.1, value - background) for value, background in zip(burn['points'], dark)]
            assert points == list(struct.unpack(f'<{len(expected)}f', struct.pack(f'<{len(expected)}f', *expected)))
        assert observed[0] != observed[1]
        assert get(task_id, 'band', repeat_index=0, ccd_index=0, start=2, end=1).status_code == 422

        lines = get(task_id, 'lines').raise_for_status().json()['lines']
        reference = next(line for line in lines if line['reference_baseline'])
        center = reference['point_index']
        width = reference['scan_width_points']
        left = max(0, min(center - width // 2, len(dark) - width))
        expected_position = max(range(left, left + width), key=observed[0].__getitem__)
        reference_positions = correct(task_id, 'reference', interval=[1, 1]).raise_for_status().json()['positions']
        assert next(item for item in reference_positions if item['found'])['point'] == expected_position
        all_positions = correct(task_id, 'all', interval=[1, 1], prior_positions={
            item['id']: item['point'] for item in reference_positions}).raise_for_status().json()['positions']
        assert len(all_positions) == len(lines) and all(item['found'] for item in all_positions)
        check_shifted_search(task_id, reference, observed[0])
        assert service.spectrum_snapshot(saved['id'])['bands'] == snapshot['bands']

        warmup = service.preheat(task_id)
        for _ in range(12):
            if warmup['status'] == 'completed':
                break
            warmup = service.step(warmup['id'], single_repeat=True)
        assert warmup['status'] == 'completed' and not warmup['samples'][0]['bands']
        assert get(warmup['id'], 'band', repeat_index=0, ccd_index=0, start=1, end=2).raise_for_status().json()['points']
        assert get(warmup['id'], 'point-frames', repeat_index=0, ccd_index=0).raise_for_status().json()['dark_count'] == 1

        assert get(sample['id'], 'point-frames', repeat_index=0, ccd_index=0).status_code == 409
        sample = service.start(sample['id'])
        for _ in range(12):
            if sample['burn_frames_captured']:
                break
            sample = service.step(sample['id'], single_repeat=True)
        assert sample['burn_frames_captured'] > 0
        task_id = sample['id']
        query = {'turn_index': 0, 'repeat_index': 0, 'ccd': 0, 'frame_index': 0}
        frame = client.get(f'/api/v1/acquisitions/tasks/{task_id}/measurement-frame', params=query).raise_for_status().json()
        live = get(task_id, 'point-frames', repeat_index=0, ccd_index=0).raise_for_status().json()
        frame_size = live['point_count'] * 2
        assert (live['burn_count'], live['dark_count']) == (1, 0)
        assert struct.unpack(f'<{live["point_count"]}H', b64decode(live['frames_base64'])[:frame_size]) == tuple(frame['points'])
        assert get(task_id, 'point-frames', repeat_index=0, ccd_index=255).status_code == 422
        paused = service.pause(task_id)
        assert paused['status'] == 'paused'
        assert get(task_id, 'point-frames', repeat_index=0, ccd_index=0).raise_for_status().json() == live
        sample = service.resume(task_id)
        assert get(task_id, 'band', repeat_index=0, ccd_index=0, start=1, end=1).status_code == 409
        assert correct(task_id, 'all', frame_index=0, frame_sha256='0' * 64).status_code == 409
        positions = correct(task_id, 'all', frame_index=0,
            frame_sha256=frame['frame_sha256']).raise_for_status().json()['positions']
        assert positions and all(item['found'] for item in positions)
        for _ in range(12):
            if sample['status'] == 'completed':
                break
            sample = service.step(sample['id'], single_repeat=True)
        assert sample['status'] == 'completed'
        completed = service.spectrum_snapshot(sample['samples'][0]['id'], include_frames=True)
        sample_lines = get(task_id, 'lines', turn_index=1, repeat_index=0).raise_for_status().json()
        sample_reference = next(line for line in sample_lines['lines'] if line['reference_baseline'])
        measured = get(task_id, 'band', turn_index=1, repeat_index=0, ccd_index=0, start=1, end=1)
        check_shifted_search(task_id, sample_reference, measured.raise_for_status().json()['points'], turn_index=1)
        assert sample_lines['saved_positions'] == {}
        assert get(task_id, 'lines', turn_index=1, repeat_index=0).json() == sample_lines
        # The same CCD contributes to both angles. The newly editable mean must use its own frames.
        for turn_index in (0, 1):
            rows = [r for r in completed['frames'] if r['turn_index'] == turn_index and r['ccd_index'] == 0]
            burns = [row['points'] for row in rows if row['phase'] == 'burn' and row['frame_index'] == 0]
            darks = [row['points'] for row in rows if row['phase'] == 'dark']
            assert len(burns) == len(darks) == 1
            first_frame = get(task_id, 'band', turn_index=turn_index, repeat_index=0, ccd_index=0, start=1, end=1)
            assert first_frame.raise_for_status().json()['points'] == service.measurement_interval(completed['sample'], burns, darks)
        assert get(task_id, 'band', turn_index=2, repeat_index=0, ccd_index=0, start=1, end=1).status_code == 422
