import json

import pytest

from tests.test_contract_additions import complete
from tests.test_legacy_serial_acquisition import wait_for
from tests.test_methods import method_client


def test_averaged_sample_exposure_uses_complete_repeat_without_changing_saved_mean(method_client):
    client, runtime, headers = method_client
    service = runtime.acquisition_service()
    task = complete(service, service.create_task({
        'task_kind': 'sample', 'sample_name': 'K001', 'storage_mode': 'averaged', 'ccd_indices': [0, 1],
        'burn_frame_count': 3, 'dark_frame_count': 2, 'repeat_count': 2, 'pre_excitation_seconds': 0,
        'burn_cycle_seconds': .25, 'dark_cycle_seconds': .5,
    }))
    sample = task['samples'][0]
    bands_url = f"/api/v1/acquisitions/samples/{sample['id']}/bands?include_points=true"
    observation = f"/api/v1/acquisitions/tasks/{task['id']}/observation-band"
    params = dict(turn_index=0, repeat_index=0, ccd_index=1)
    saved = client.get(bands_url, headers=headers).json()
    assert saved[1]['can_adjust_exposure'] and saved[1]['storage_mode'] == 'averaged'
    assert saved[1]['burn_sha256'] is None and saved[1]['dark_sha256'] is None
    frames = service.frames(task['id'], ccd_index=1, repeat_index=0, include_points=True)
    burns, darks = ([row['points'] for row in frames if row['phase'] == phase] for phase in ('burn', 'dark'))
    for start, end in [(1, 1), (2, 3), (1, 3)]:
        response = client.get(observation, params=dict(params, start=start, end=end), headers=headers)
        assert response.status_code == 200, response.text
        expected = service.measurement_interval(task, burns[start - 1:end], darks)
        assert response.json()['points'] == expected
        assert (expected == saved[1]['mean_points']) is ((start, end) == (1, 3))
    assert client.get(observation, params=dict(params, start=1, end=4), headers=headers).status_code == 422
    assert client.get(bands_url, headers=headers).json() == saved
    assert service.frames(task['id'], ccd_index=1, repeat_index=0, include_points=True) == frames
    assert service.get_task(task['id'])['result_sha256'] == task['result_sha256']
    # An incomplete historical record must not borrow a dark frame from the next repeat or CCD.
    with runtime.database.write() as db:
        db.execute("DELETE FROM acquisition_frames WHERE sample_id=? AND ccd_index=1 AND phase='dark' AND frame_index=0",
                   (sample['id'],))
    incomplete = client.get(bands_url, headers=headers).json()
    assert incomplete[0]['can_adjust_exposure'] and not incomplete[1]['can_adjust_exposure']
    assert incomplete[1]['mean_points'] == saved[1]['mean_points']
    refusal = client.get(observation, params=dict(params, start=1, end=1), headers=headers)
    assert refusal.status_code == 422 and refusal.json()['detail']['code'] == 'acquisition_observation_interval_unavailable'


@pytest.mark.parametrize("kind", ["dispersion", "evaporation", "sample"])
def test_discard_staged_and_stopped_capture_tasks(method_client, kind):
    client, runtime, headers = method_client
    is_dispersion = kind == "dispersion"
    service = runtime.dispersion_service() if is_dispersion else runtime.acquisition_service()
    prefix = "dispersion" if is_dispersion else "acquisitions"
    base = f"/api/v1/{prefix}/tasks"
    payload = {"name": f"{kind}-删除验收", "ccd_indices": [0], "pre_excitation_seconds": 0,
               "dark_frame_count": 0}
    payload.update({"frame_count": 2} if is_dispersion else {"task_kind": kind, "burn_frame_count": 2})
    draft = service.create_task(payload)
    active = service.create_task(payload)
    active_path = f"{base}/{active['id']}"
    draft_path = f"{base}/{draft['id']}"
    assert client.delete(draft_path).status_code == 401
    assert client.post(active_path + "/start", headers=headers).status_code == 200
    assert client.delete(active_path, headers=headers).status_code == 409
    assert client.delete(draft_path, headers=headers).status_code == 204
    assert client.post(draft_path + "/start", headers=headers).status_code == 409
    assert client.post(active_path + "/stop", headers=headers).status_code == 200
    assert client.delete(active_path, headers=headers).status_code == 204
    assert client.delete(active_path, headers=headers).status_code == 204
    assert client.get(base, headers=headers, params={"include_discarded": "false"}).json() == []
    with runtime.database.read() as db:
        assert db.execute("SELECT COUNT(*) FROM audit_events WHERE action=?",
                          ("dispersion.task.discard" if is_dispersion else "acquisition.task.discard",)).fetchone()[0] == 2


@pytest.mark.parametrize("first_band,second_band,override", [
    ("蒸发一号", "蒸发二号", None),
    ("", "", None),
    (None, "蒸发二号", None),
    ("蒸发一号", "蒸发二号", "手工改名"),
    ("蒸发一号", "蒸发二号", ""),
])
def test_retest_evaporation_group_preserves_original_frames_and_band_names(method_client, first_band, second_band, override):
    client, runtime, headers = method_client
    service = runtime.acquisition_service()
    ids = []
    for index, angle in enumerate((17, 4)):
        task = service.create_task(dict(name='group', task_kind='evaporation', ccd_indices=[0], burn_frame_count=2,
                                        dark_frame_count=0, pre_excitation_seconds=0, sample_name='蒸发保留谱带名'),
            capture_turn=dict(group='original-group', turn_index=index, angle_deg=angle, multiple=True))
        ids.append(task['id'])
    service.start(ids[0], band_name=first_band)
    service.step(ids[0])
    assert service.step(ids[0])['status'] == 'completed'
    service.start(ids[1], band_name=second_band)
    service.step(ids[1])
    service.stop(ids[1])
    before = [(service.get_task(i), service.frames(i, evidence=True, include_points=True)) for i in ids]
    assert all(frames for _, frames in before)
    result = client.post(f'/api/v1/acquisitions/tasks/{ids[0]}/retest', headers=headers)
    assert result.status_code == 201, result.text
    draft = result.json()
    assert draft['capture_turn']['group'] != 'original-group'
    assert [(t['status'], t['angle_deg']) for t in draft['capture_turns']] == [('draft', 17), ('draft', 4)]
    for old, turn in zip(ids, draft['capture_turns']):
        new = service.get_task(turn['id'])
        assert new['id'] not in ids and new['samples'] == [] and not service.frames(new['id'], evidence=True)
        original = service.get_task(old)
        assert new['sample_name'] == original['sample_name'] == new['excitation_condition']['band_name']
        assert new['naming_mode'] == original['naming_mode']
        assert new['capture_turn']['group'] == draft['capture_turn']['group']
        with runtime.database.read() as db:
            details = db.execute("SELECT details_json FROM audit_events WHERE target_id=? AND action='acquisition.task.create'",
                                 (new['id'],)).fetchone()[0]
            assert json.loads(details)['retest_source_task_id'] == old
    params = {'continuous': True}
    if override is not None:
        params['band_name'] = override
    started = client.post(f"/api/v1/acquisitions/tasks/{draft['id']}/start", headers=headers, params=params)
    assert started.status_code == 200, started.text
    wait_for(lambda: service.get_task(draft['id']).get('active_capture_id') is None)
    for (source, _), turn in zip(before, draft['capture_turns']):
        captured = service.get_task(turn['id'])
        expected = source['sample_name'] if override is None else override
        assert captured['status'] == 'completed'
        assert captured['sample_name'] == captured['excitation_condition']['band_name'] == expected
        assert [sample['sample_name'] for sample in captured['samples']] == [expected]
    assert before == [(service.get_task(i), service.frames(i, evidence=True, include_points=True)) for i in ids]
    service.discard_session(ids[1], 1)
    assert client.post(f'/api/v1/acquisitions/tasks/{ids[1]}/retest', headers=headers).status_code == 409


def test_native_dispersion_group_uses_real_frames_and_archives_atomically(method_client):
    client, runtime, headers = method_client
    service = runtime.dispersion_service()
    ids = []
    for index, angle in enumerate((17, 4)):
        task = service.create_task({"name": "双角度色散", "ccd_indices": [0, 1], "frame_count": 2,
                                    "dark_frame_count": 1, "pre_excitation_seconds": 0},
                                   capture_turn={"group": "test-turns", "angle_deg": angle, "turn_index": index,
                                                 "multiple": True, "reference_coefficients": [0, 1, 0]})
        task = service.start_task(task["id"])
        for _ in range(12):
            if task["status"] == "completed":
                break
            task = service.step_task(task["id"])
        assert task["status"] == "completed"
        ids.append(task["id"])
    group = "dispersion:test-turns"
    group_records = client.get("/api/v1/spectra/records", params={"group": group}, headers=headers).json()
    assert {(row["angle_deg"], row["turn_index"], row["format"]) for row in group_records} == {
        (17, 0, "dispersion"), (4, 1, "dispersion")}
    assert {row["key"]: row["record_count"] for row in client.get("/api/v1/spectra/files", headers=headers).json()}[group] == 2
    before = [service.frames(identifier) for identifier in ids]
    for identifier in ids:
        detail = client.get(f"/api/v1/spectra/dispersion:{identifier}", headers=headers,
                            params={"ccd": 1, "exposure_start": 1, "exposure_end": 2}).json()
        expected = service.observation_spectrum(identifier, 1, 1, 2)["points"]
        assert [point["value"] for point in detail["ccd"]["points"]] == expected
    assert client.delete(f"/api/v1/dispersion/tasks/{ids[0]}", headers=headers).status_code == 204
    assert service.list_tasks() == []
    assert client.get("/api/v1/spectra/records", params={"group": group}, headers=headers).json() == []
    assert client.get(f"/api/v1/spectra/dispersion:{ids[1]}", headers=headers).status_code == 404
    assert [service.frames(identifier) for identifier in ids] == before


def test_sample_task_shortcut_and_prepared_collection_protection(method_client):
    client, runtime, headers = method_client
    service = runtime.acquisition_service()
    task = complete(service, service.create_task({"task_kind": "sample", "sample_name": "待保护样品",
        "ccd_indices": [0], "burn_frame_count": 1, "dark_frame_count": 0, "pre_excitation_seconds": 0}))
    task_id, sample_id = task["id"], task["samples"][0]["id"]
    with runtime.database.write() as db:
        db.execute("""INSERT INTO postprocessing_prepared_targets
            (id,name,storage_mode,layout_json,ignition_json,records_json,created_at,updated_at)
            VALUES ('fixture','已保存输出集','averaged','{}','{}',?,'fixture','fixture')""",
                   (json.dumps([{"id": sample_id, "task_id": task_id}]),))
    rows = client.get("/api/v1/spectra/records", params={"group": f"task:{task_id}"}, headers=headers).json()
    assert [(row["id"], row["file_group_key"]) for row in rows] == [(f"sample:{sample_id}", "prepared:fixture")]
    result = client.delete(f"/api/v1/acquisitions/tasks/{task_id}", headers=headers)
    assert result.status_code == 409
    assert result.json()["detail"]["code"] == "sample_used_in_prepared_collection"
    assert service.get_task(task_id)["discarded_at"] is None
