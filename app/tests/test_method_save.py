"""Single-action method save: immutable history, rollback and stale-edit protection."""
import sqlite3

import pytest

from backend.schemas.methods import MethodSave
from backend.modules.methods.units import convert_line_unit
from tests.test_methods import method_client, _create, _publish
from tests.test_spectral_lines import _line, _create_line


def test_save_explicit_angles_rejects_partial_mapping_and_binds_new_line(method_client):
    client, runtime, headers = method_client
    mid = _create(client, headers)['id']
    url = f'/api/v1/methods/{mid}'
    line = _create_line(client, headers, mid, _line(254, element='Cu'))['changed_line_id']
    before = _publish(client, headers, mid)
    turns = [dict(angle_deg=angle, storage_mode='averaged', start_frame=1, end_frame=20)
             for angle in (4, 17)]
    def save(**extra):
        return client.post(url + '/save', headers=headers, json={'conditions': {'angle_exposures': turns}, **extra})
    initial = dump(runtime)
    assert save().status_code == 422
    for turn in turns:
        turn.update(ccd_indices=[0], dispersion_calibration_id='default')
    assert save().status_code == 422
    turns[0]['line_ids'], turns[1]['line_ids'] = ['reference-baseline'], [line]
    turns[1]['ccd_indices'] = [0, 3]
    assert save().status_code == 422
    turns[1]['ccd_indices'] = [0]
    turns[1]['dispersion_calibration_id'] = 'missing'
    assert save().status_code == 422
    assert dump(runtime) == initial
    turns[1]['dispersion_calibration_id'] = 'default'
    response = save()
    assert response.status_code == 200, response.text
    assert response.json()['version']['conditions']['angle_exposures'] == turns
    assert before['version']['version'] < response.json()['version']['version']
    detect = client.post(url + '/lines/detect', headers=headers, json={'new_line_angle_deg': 17, 'wavelength_nm': 255})
    assert detect.json()['angle_deg'] == 17
    created = save(line_edit={'input': {**_line(255, element='Fe'), 'new_line_angle_deg': 17}})
    assert created.status_code == 200, created.text
    result = created.json()
    assert result['version']['conditions']['angle_exposures'][1]['line_ids'] == [line, result['changed_line_id']]
    assert all('new_line_angle_deg' not in item for item in result['version']['lines'])


def dump(runtime):
    with runtime.database.read() as db:
        return list(db.iterdump())


def test_method_save_combines_line_conditions_and_reuses_an_unchanged_version(method_client):
    client, runtime, headers = method_client
    mid = _create(client, headers)["id"]
    url = f"/api/v1/methods/{mid}"
    line = _line(254, element="Cu")
    for point in line["standard_points"]:
        point.update(original_intensity=12, adjusted_intensity=13, intensity_valid=True)
    line_id = _create_line(client, headers, mid, line)["changed_line_id"]
    published = _publish(client, headers, mid)
    assert client.post(f"{url}/open", headers=headers).status_code == 200
    initial = dump(runtime)
    for conditions in (published["version"]["conditions"], {}, {"frame_count": 20}):
        response = client.post(f"{url}/save", headers=headers, json={
            "expected_latest_version": published["latest_version"], "conditions": conditions,
        })
        assert response.status_code == 200, response.text
        assert response.json()["version"] == published["version"]
        assert response.json()["is_current"]
    assert dump(runtime) == initial

    line["lower_peak"] = 371
    line["standard_points"][0]["value"] = 1.25
    response = client.post(f"{url}/save", headers=headers, json={
        "expected_latest_version": published["latest_version"], "conditions": {"pre_excitation_seconds": 5},
        "line_edit": {"line_id": line_id, "input": line},
    })
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["changed_line_id"] == line_id
    current = client.get("/api/v1/methods/current", headers=headers).json()["referenced_version"]
    assert current == saved["version"] == saved["published_version"]
    assert current["conditions"]["pre_excitation_seconds"] == 5
    updated = current["lines"][1]
    assert updated["id"] == line_id and updated["lower_peak"] == 371
    assert updated["standard_points"][0]["value"] == 1.25
    assert not updated["standard_points"][0]["intensity_valid"]
    assert updated["standard_points"][1]["original_intensity"] == 12
    versions = client.get(f"{url}/versions", headers=headers).json()
    edits = [version for version in versions if version["version"] > published["latest_version"]]
    assert len(edits) == 2 and all(version["content_sha256"] == current["content_sha256"] for version in edits)
    with runtime.database.read() as db:
        actions = {row[0] for row in db.execute("SELECT action FROM audit_events WHERE target_id=?", (mid,))}
        assert {"spectral_line.update", "method.update", "method.publish"} <= actions
    before = dump(runtime)
    stale = client.post(f"{url}/save", headers=headers, json={
        "expected_latest_version": published["latest_version"], "conditions": current["conditions"],
    })
    assert stale.status_code == 409 and dump(runtime) == before


def test_renamed_standard_keeps_only_equivalent_or_newly_entered_intensities(method_client):
    client, _, headers = method_client
    mid = _create(client, headers)["id"]
    url = f"/api/v1/methods/{mid}"
    line = _line(254)
    for index, point in enumerate(line["standard_points"], 1):
        point.update(original_intensity=index * 10, adjusted_intensity=index * 10 + 1, intensity_valid=True)
    line_id = _create_line(client, headers, mid, line)["changed_line_id"]
    original = _publish(client, headers, mid)["version"]
    edited = convert_line_unit(line, "mg/g")
    points = edited["standard_points"]
    points[0].update(name="Cu1", value=0.00125)
    points[1].update(name="Cu2")
    points[2].update(name="Cu3", value=0.00325, original_intensity=32, adjusted_intensity=33)
    points.append(dict(points[3], name="Cu5", value=0.005))
    response = client.post(f"{url}/save", headers=headers, json={
        "expected_latest_version": original["version"], "line_edit": {"line_id": line_id, "input": edited},
    })
    assert response.status_code == 200, response.text
    saved = response.json()["version"]["lines"][1]["standard_points"]
    assert saved[0] == dict(points[0], original_intensity=None, adjusted_intensity=None, intensity_valid=False)
    assert saved[1:] == points[1:]
    assert original in client.get(f"{url}/versions", headers=headers).json()


def test_invalid_combined_line_save_and_copy_roll_back_without_partial_drafts(method_client):
    client, runtime, headers = method_client
    mid = _create(client, headers)["id"]
    line = _line(254)
    line_id = _create_line(client, headers, mid, line)["changed_line_id"]
    version = _publish(client, headers, mid)["latest_version"]
    url = f"/api/v1/methods/{mid}"
    assert client.post(f"{url}/open", headers=headers).status_code == 200
    before = dump(runtime)
    line["standard_points"][0]["value"] = 2
    payload = {
        "name": "不可部分写入", "expected_latest_version": version, "conditions": {"pre_excitation_seconds": 7},
        "line_edit": {"line_id": line_id, "input": line},
    }
    for action in ("save", "copy"):
        response = client.post(f"{url}/{action}", headers=headers, json=payload)
        assert response.status_code == 422, response.text
        issue = response.json()["detail"]["details"]["validation_errors"][0]
        assert issue["code"] == "standard_value_duplicate" and issue["field"].startswith("lines.1.standard_points.")
        assert dump(runtime) == before
    payload["line_edit"]["line_id"] = "reference-baseline"
    refused = client.post(f"{url}/save", headers=headers, json=payload)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "reference_baseline_readonly"
    assert dump(runtime) == before


def test_save_as_uses_latest_draft_and_local_edits_without_publishing_source(method_client):
    client, runtime, headers = method_client
    mid = _create(client, headers)["id"]
    url = f"/api/v1/methods/{mid}"
    published = _publish(client, headers, mid)
    assert client.post(f"{url}/open", headers=headers).status_code == 200
    draft = _create_line(client, headers, mid, _line(254, element="Cu"))
    before = dump(runtime)
    payload = {
        "name": "新方法副本", "expected_latest_version": published["latest_version"],
        "conditions": {"pre_excitation_seconds": 6, "analysis_unit": "mg/g"},
        "line_edit": {"line_id": None, "input": _line(255, lower_peak=371)},
    }
    assert client.post(f"{url}/copy", headers=headers, json=payload).status_code == 409
    assert dump(runtime) == before
    payload["expected_latest_version"] = draft["latest_version"]
    copy = client.post(f"{url}/copy", headers=headers, json=payload)
    assert copy.status_code == 201, copy.text
    result = copy.json()
    assert result["id"] != mid and result["version"]["state"] == "draft" and not result["published_version"]
    assert result["version"]["conditions"]["pre_excitation_seconds"] == 6
    _, existing, added = result["version"]["lines"]
    assert existing["id"] == draft["changed_line_id"] and added["id"] == result["changed_line_id"]
    assert added["lower_peak"] == 371
    assert existing["standard_points"][0]["value"] == added["standard_points"][0]["value"] == 0.001
    assert client.get(url, headers=headers).json()["version"] == draft["version"]
    assert client.get("/api/v1/methods/current", headers=headers).json()["referenced_version"] == published["version"]
    saved = client.post(f"/api/v1/methods/{result['id']}/save", headers=headers, json={
        "expected_latest_version": result["latest_version"],
    })
    assert saved.status_code == 200 and saved.json()["published_version"]["lines"] == result["version"]["lines"]


def test_save_updates_current_but_preserves_history_and_task_reference(method_client):
    client, runtime, headers = method_client
    created = client.post("/api/v1/methods", headers=headers, json={
        "name": "测试方法", "conditions": {"selected_ccds": [0]},
    })
    assert created.status_code == 201, created.text
    method = _publish(client, headers, created.json()["id"])
    mid = method["id"]
    assert client.post(f"/api/v1/methods/{mid}/open", headers=headers).status_code == 200
    versions = client.get(f"/api/v1/methods/{mid}/versions", headers=headers).json()
    task = runtime.acquisition_service().create_task({"method_id": mid, "method_version": method["current_version"]})
    response = client.post(f"/api/v1/methods/{mid}/save", headers=headers, json={
        "expected_latest_version": method["latest_version"], "name": "保存新版本",
        "conditions": {"pre_excitation_seconds": 4},
    })
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["version"]["state"] == "published"
    assert saved["version"]["validation_errors"] == []
    assert saved["published_version"] == saved["version"]
    assert saved["version"]["conditions"]["pre_excitation_seconds"] == 4
    current = client.get("/api/v1/methods/current", headers=headers).json()
    assert current["version"] == saved["current_version"] > method["current_version"]
    assert saved["is_current"]
    after = client.get(f"/api/v1/methods/{mid}/versions", headers=headers).json()
    assert [version for version in after if version["version"] <= method["latest_version"]] == versions
    task_after = runtime.acquisition_service().get_task(task["id"])
    assert task_after["method_version_id"] == task["method_version_id"] == method["published_version"]["id"]
    with runtime.database.read() as db:
        actions = {row[0] for row in db.execute("SELECT action FROM audit_events WHERE target_type='method' AND target_id=?", (mid,))}
        assert {"method.update", "method.publish"} <= actions


def test_invalid_save_rolls_back_metadata_versions_and_current(method_client):
    client, runtime, headers = method_client
    method = _publish(client, headers, _create(client, headers)["id"])
    mid = method["id"]
    client.post(f"/api/v1/methods/{mid}/open", headers=headers)
    before = dump(runtime)
    response = client.post(f"/api/v1/methods/{mid}/save", headers=headers, json={
        "expected_latest_version": method["latest_version"], "name": "不能部分保存",
        "description": "必须随失败一起回滚", "conditions": {"sample_repeats": 0},
    })
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "invalid_method_save"
    assert response.json()["detail"]["details"]["validation_errors"]
    assert dump(runtime) == before


def test_save_rejects_stale_editor_without_overwriting_newer_draft(method_client):
    client, runtime, headers = method_client
    method = _create(client, headers)
    mid = method["id"]
    newer = client.patch(f"/api/v1/methods/{mid}", headers=headers, json={"conditions": {"frame_count": 21}})
    assert newer.status_code == 200
    before = dump(runtime)
    response = client.post(f"/api/v1/methods/{mid}/save", headers=headers, json={
        "expected_latest_version": method["latest_version"], "conditions": {"frame_count": 20},
    })
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "method_version_changed"
    assert dump(runtime) == before


def test_save_publish_audit_failure_rolls_back_entire_edit(method_client, monkeypatch):
    client, runtime, headers = method_client
    mid = _publish(client, headers, _create(client, headers)["id"])["id"]
    service = runtime.methods_service()
    original = service.repository._audit
    def audit(db, actor, action, *args):
        if action == "method.publish":
            raise sqlite3.IntegrityError("save publish audit failure")
        return original(db, actor, action, *args)
    with runtime.database.read() as db:
        actor = db.execute("SELECT id FROM users WHERE username='operator'").fetchone()[0]
    before = dump(runtime)
    monkeypatch.setattr(service.repository, "_audit", audit)
    with pytest.raises(sqlite3.IntegrityError, match="save publish audit failure"):
        service.save(mid, MethodSave(name="应回滚", conditions={"pre_excitation_seconds": 5}), actor)
    assert dump(runtime) == before


def test_explicit_open_reenables_legacy_paused_method_and_keeps_versions(method_client):
    client, runtime, headers = method_client
    method = _publish(client, headers, _create(client, headers)["id"])
    mid = method["id"]
    versions = client.get(f"/api/v1/methods/{mid}/versions", headers=headers).json()
    client.post(f"/api/v1/methods/{mid}/pause", headers=headers)
    assert client.post(f"/api/v1/methods/{mid}/open", headers=headers).status_code == 409
    opened = client.post(f"/api/v1/methods/{mid}/open?resume_paused=true", headers=headers)
    assert opened.status_code == 200
    assert opened.json()["status"] == "active" and opened.json()["is_current"]
    assert client.get(f"/api/v1/methods/{mid}/versions", headers=headers).json() == versions
    unsaved = _create(client, headers, "未保存方法")["id"]
    client.post(f"/api/v1/methods/{unsaved}/pause", headers=headers)
    before = dump(runtime)
    assert client.post(f"/api/v1/methods/{unsaved}/open?resume_paused=true", headers=headers).status_code == 409
    assert dump(runtime) == before


def test_save_requires_write_permission_and_does_not_select_another_method(method_client):
    client, runtime, headers = method_client
    current = _publish(client, headers, _create(client, headers)["id"])
    client.post(f"/api/v1/methods/{current['id']}/open", headers=headers)
    other = _create(client, headers, "另一个方法")
    url = f"/api/v1/methods/{other['id']}/save"
    assert client.post(url, json={}).status_code == 401
    role = next(row for row in client.get("/api/v1/roles", headers=headers).json() if row["name"] == "read_only_auditor")
    assert client.post("/api/v1/users", headers=headers, json={"username": "readonly", "password": "correct-horse", "role_ids": [role["id"]]}).status_code == 201
    token = client.post("/api/v1/auth/login", json={"username": "readonly", "password": "correct-horse"}).json()["access_token"]
    before = dump(runtime)
    assert client.post(url, headers={"Authorization": f"Bearer {token}"}, json={}).status_code == 403
    assert dump(runtime) == before
    saved = client.post(url, headers=headers, json={"expected_latest_version": other["latest_version"]})
    assert saved.status_code == 200, saved.text
    assert not saved.json()["is_current"]
    assert client.get("/api/v1/methods/current", headers=headers).json()["method_id"] == current["id"]
