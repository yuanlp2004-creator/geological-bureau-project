from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

APP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_ROOT))

from backend.db import Database, utc_now
from backend.modules.dispersion import DispersionError, DispersionService, _evaluate, _fit_polynomial


def test_s12_polynomial_fit_reproduces_golden_probe() -> None:
    wavelengths = [250.0, 260.0, 270.0, 280.0, 300.0]
    positions = [0.08 * wave * wave + 5.5 * wave - 4200.0 for wave in wavelengths]
    coefficients = _fit_polynomial(wavelengths, positions, 2)
    assert coefficients == pytest.approx([0.08, 5.5, -4200.0], abs=1e-8)
    assert _evaluate(coefficients, 265.0) == pytest.approx(0.08 * 265.0**2 + 5.5 * 265.0 - 4200.0, abs=1e-7)


def test_cubic_residuals_are_available_but_only_method_compatible_fits_can_publish(tmp_path):
    database = Database(tmp_path / "degree.sqlite3")
    database.initialize()
    service = DispersionService(database)
    task = service.create_task(dict(name="拟合阶数", ccd_indices=[0], lines=[
        dict(element=f"Fe{i}", wavelength_nm=250+i, ccd_index=0, actual_position=100+i*100)
        for i in range(6)]))
    fit = service.fit_calibration(task["id"], {"degree": 3})
    assert not fit["publishable"] and len(fit["coefficients"]) == 4
    assert _evaluate(fit["coefficients"], 254) == pytest.approx(500)
    with pytest.raises(DispersionError) as error:
        service.publish_calibration(fit["id"])
    assert error.value.code == "calibration_degree_not_publishable"
    for degree in (1, 2):
        draft = service.fit_calibration(task["id"], {"degree": degree})
        assert draft["publishable"]
        saved = service.publish_calibration(draft["id"])
        assert len(saved["coefficients"]) == 3
        assert _evaluate(saved["coefficients"], 254) == pytest.approx(500)


def test_publish_with_manually_occupied_version_names_preserves_all_publications(tmp_path):
    database = Database(tmp_path / "names.sqlite3")
    database.initialize()
    service = DispersionService(database)
    task = service.create_task(dict(name="标定", ccd_indices=[0], lines=[
        dict(element=f"Fe{i}", wavelength_nm=250+i, ccd_index=0, actual_position=100+i*100)
        for i in range(6)]))
    published = []
    for name in ("A", "A · v2", "A · v2 (2)", "A"):
        draft = service.fit_calibration(task["id"], {"degree": 2})
        published.append(service.publish_calibration(draft["id"], name=name))
    with database.read() as db:
        names = [db.execute("SELECT name FROM dispersion_calibrations WHERE id=?",
                            (item["calibration_id"],)).fetchone()[0] for item in published]
    assert names[:3] == ["A", "A · v2", "A · v2 (2)"]
    assert len(set(names)) == 4 and published[-1]["version"] == 2
    assert all(service.publish_calibration(item["id"]) == item for item in published)


def test_next_dispersion_band_keeps_turn_reference_and_adjusted_gap(tmp_path):
    database = Database(tmp_path / "next.sqlite3")
    database.initialize()
    service = DispersionService(database)
    turn = dict(group="a"*32, angle_deg=17, turn_index=0, multiple=False,
                reference_coefficients=[0, 100, -24900, .01, 250, 260])
    source = service.create_task(dict(name="下一带", ccd_indices=[0], frame_count=2, pre_excitation_seconds=0),
                                 capture_turn=turn)
    tid = source["id"]
    service.start_task(tid)
    service.pause_task(tid)
    service.resume_task(tid)
    for _ in range(10):
        if service.step_task(tid)["status"] == "completed":
            break
    service.add_line(tid, dict(element="Fe", wavelength_nm=254, ccd_index=0, actual_position=501))
    adjusted = service.update_gap(tid, 0, 9800)
    following = service.next_band(tid, "下一带2")
    assert following["ccd_layout_id"] == adjusted["ccd_layout_id"]
    assert following["condition"]["original_layout_id"] == source["ccd_layout_id"]
    line, = following["lines"]
    assert line["expected_position"] == service.coordinate(following["id"], 254)["point_index"] == 500
    assert line["saved_position"] is None and line["located_position"] is None


def test_native_dispersion_pdf_uses_selected_ccd_frames_and_visible_range(dispersion_client):
    from backend.modules.dispersion import DispersionService

    client, runtime, headers = dispersion_client
    service = DispersionService(runtime.database)
    task = service.create_task({'name': '新版色散PDF', 'frame_count': 2, 'dark_frame_count': 0,
                                'ccd_indices': [0, 1], 'pre_excitation_seconds': 0})
    task_id = task['id']
    service.start_task(task_id)
    for _ in range(6):
        task = service.step_task(task_id)
        if task['status'] == 'completed':
            break
    assert task['status'] == 'completed'
    url = f'/api/v1/dispersion/tasks/{task_id}/observation-spectrum'
    frame = service.frames(task_id, ccd_index=1, phase='burn')[1]
    interval = {'ccd': 1, 'exposure_start': 2, 'exposure_end': 2}
    view = client.get(url, headers=headers, params=interval)
    assert view.is_success, view.text
    assert view.json()['points'] == frame['points']
    assert view.json()['frame_sha256'] == [frame['points_sha256']]
    bounds = {'x_min': 10, 'x_max': 30, 'y_min': 0, 'y_max': 65535}
    pdf = client.post(url + '/print-pdf', headers=headers, json=interval | bounds)
    assert pdf.is_success, pdf.text
    assert pdf.content.startswith(b'%PDF-')
    assert pdf.headers['X-Visible-Point-Count'] == '21'
    whole = client.post(url + '/print-pdf', headers=headers, json=interval | bounds | {
        'print_scope': 'ccd', 'print_layers': ['curve'], 'print_scale': 'fit_short'})
    assert whole.is_success and int(whole.headers['X-Visible-Point-Count']) == len(frame['points'])
    physical = client.post(url + '/print-pdf', headers=headers, json=interval | bounds | {
        'print_scale': 'ccd_10x', 'print_layers': ['grayscale']})
    assert physical.is_success and physical.content.startswith(b'%PDF-')
    assert client.post(url + '/print-pdf', headers=headers, json=interval | bounds | {'ccd': 3}).is_client_error
    assert client.get(url, headers=headers, params=interval | {'exposure_end': 3}).is_client_error
    assert client.post(url + '/print-pdf', json=interval | bounds).status_code == 401


def test_s12_duplicate_insufficient_and_residual_failures_keep_draft(tmp_path: Path) -> None:
    database = Database(tmp_path / "dispersion.sqlite3")
    database.initialize()
    service = DispersionService(database)
    task = service.create_task(
        {
            "name": "residual-boundary",
            "device_profile_id": 1,
            "ccd_layout_id": "default",
            "frame_count": 1,
            "dark_frame_count": 0,
            "pre_excitation_seconds": 0,
            "sampling_period_seconds": 1,
            "residual_limit_points": 1,
            "sample": "280-288.acq",
            "seed": 12,
            "lines": [
                {"element": "A", "wavelength_nm": 250.0, "ccd_index": 0, "actual_position": 100.0},
                {"element": "B", "wavelength_nm": 260.0, "ccd_index": 0, "actual_position": 200.0},
                {"element": "C", "wavelength_nm": 270.0, "ccd_index": 0, "actual_position": 300.0},
                {"element": "D", "wavelength_nm": 280.0, "ccd_index": 0, "actual_position": 1800.0},
            ],
        }
    )
    with pytest.raises(DispersionError) as duplicate:
        service.add_line(task["id"], {"element": "A2", "wavelength_nm": 250.005, "ccd_index": 0})
    assert duplicate.value.code == "dispersion_line_duplicate"
    draft = service.fit_calibration(task["id"], {"name": "bad-residual", "degree": 2})
    assert draft["state"] == "draft"
    assert draft["residual_max"] > draft["residual_limit_points"]
    with pytest.raises(DispersionError) as rejected:
        service.publish_calibration(draft["id"])
    assert rejected.value.code == "calibration_residual_exceeded"
    assert service.calibration(draft["id"])["state"] == "draft"

    two_point_task = service.create_task(
        {
            "name": "insufficient",
            "device_profile_id": 1,
            "ccd_layout_id": "default",
            "frame_count": 1,
            "dark_frame_count": 0,
            "lines": [
                {"element": "A", "wavelength_nm": 250.0, "ccd_index": 0, "actual_position": 100.0},
                {"element": "B", "wavelength_nm": 260.0, "ccd_index": 0, "actual_position": 200.0},
            ],
        }
    )
    with pytest.raises(DispersionError) as insufficient:
        service.fit_calibration(two_point_task["id"], {"degree": 2})
    assert insufficient.value.code == "calibration_points_insufficient"


def test_new_calibrations_use_four_to_eight_points_and_old_publications_read(tmp_path: Path) -> None:
    database = Database(tmp_path / 'calibration-limits.sqlite3')
    database.initialize()
    service = DispersionService(database)
    points = [{'element': f'Fe{index}', 'wavelength_nm': 250 + index, 'ccd_index': 0,
               'actual_position': 100 + index * 100} for index in range(9)]
    task = service.create_task({'name': 'calibration-limits', 'ccd_indices': [0], 'lines': points[:6]})
    task_id = task['id']
    six = service.fit_calibration(task_id, {'degree': 2, 'use_legacy_limit': True})
    assert six['point_count'] == 6 and six['publishable']
    historical = []
    with database.write() as db:
        for state in ('draft', 'published'):
            historical.append(db.execute('''INSERT INTO dispersion_calibration_versions
                (name, version, state, ccd_layout_id, source_task_id, coefficients_json, residuals_json,
                 wavelength_min, wavelength_max, residual_rms, residual_max, point_count, residual_limit_points, created_at)
                VALUES (?, 1, ?, ?, ?, ?, ?, 250, 252, 0, 0, 3, 1, ?)''',
                (f'historical-{state}', state, six['ccd_layout_id'], task_id, json.dumps(six['coefficients']),
                 json.dumps(six['residuals'][:3]), utc_now())).lastrowid)
    old_draft, old_published = historical
    assert not service.calibration(old_draft)['publishable']
    with pytest.raises(DispersionError) as insufficient:
        service.publish_calibration(old_draft)
    assert insufficient.value.code == 'calibration_points_insufficient'
    assert service.calibration(old_published)['point_count'] == 3
    assert service.publish_calibration(old_published)['state'] == 'published'

    for point in points[6:8]:
        service.add_line(task_id, point)
    eight = service.fit_calibration(task_id, {'degree': 2})
    assert service.publish_calibration(eight['id'])['point_count'] == 8
    service.add_line(task_id, points[8])
    with pytest.raises(DispersionError) as exceeded:
        service.fit_calibration(task_id, {'degree': 2})
    assert exceeded.value.code == 'calibration_points_exceeded'
    with pytest.raises(DispersionError) as stale:
        service.publish_calibration(six['id'])
    assert stale.value.code == 'calibration_inputs_changed'


@pytest.fixture()
def dispersion_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SPECTRUM_DATA_DIR", str(tmp_path))
    import backend.config as config_module
    import backend.main as main_module

    test_config = config_module.AppConfig(data_dir=tmp_path)
    application = main_module.create_app(test_config)
    runtime = application.state.runtime
    with TestClient(application) as client:
        assert (
            client.post(
                "/api/v1/auth/bootstrap", json={"username": "operator", "password": "correct-horse"}
            ).status_code
            == 201
        )
        token = client.post("/api/v1/auth/login", json={"username": "operator", "password": "correct-horse"}).json()[
            "access_token"
        ]
        yield client, runtime, {"Authorization": f"Bearer {token}"}


def test_s12_api_state_frames_calibration_binding_and_audit(dispersion_client) -> None:
    client, runtime, headers = dispersion_client
    assert client.get("/api/v1/dispersion/tasks").status_code == 401
    options = client.get("/api/v1/dispersion/options", headers=headers)
    assert options.status_code == 200
    assert options.json()["states"] == [
        "draft",
        "pre_excitation",
        "burn",
        "dark",
        "paused",
        "stopping",
        "completed",
        "failed",
        "stopped",
    ]

    method = client.post("/api/v1/methods", headers=headers, json={"name": "S12方法"})
    assert method.status_code == 201, method.text
    method_id = method.json()["id"]
    published_method = client.post(f"/api/v1/methods/{method_id}/publish", headers=headers)
    assert published_method.status_code == 200, published_method.text
    method_version = published_method.json()["current_version"]

    task_response = client.post(
        "/api/v1/dispersion/tasks",
        headers=headers,
        json={
            "name": "S12 API task",
            "device_profile_id": options.json()["device_profiles"][0]["id"],
            "ccd_layout_id": options.json()["ccd_layouts"][0]["id"],
            "method_id": method_id,
            "method_version": method_version,
            "frame_count": 2,
            "dark_frame_count": 1,
            "pre_excitation_seconds": 2,
            "sampling_period_seconds": 1,
            "residual_limit_points": 2,
            "sample": "280-288.acq",
            "seed": 12,
            "lines": [
                {"element": "A", "wavelength_nm": 250.0, "ccd_index": 0, "actual_position": 100.0},
                {"element": "B", "wavelength_nm": 270.0, "ccd_index": 1, "actual_position": 500.0},
                {"element": "C", "wavelength_nm": 300.0, "ccd_index": 2, "actual_position": 1500.0},
            ],
        },
    )
    assert task_response.status_code == 201, task_response.text
    task_id = task_response.json()["id"]
    assert task_response.json()["status"] == "draft"

    started = client.post(f"/api/v1/dispersion/tasks/{task_id}/start", headers=headers)
    assert started.status_code == 200, started.text
    assert started.json()["status"] == "pre_excitation"
    repeated_start = client.post(f"/api/v1/dispersion/tasks/{task_id}/start", headers=headers)
    assert repeated_start.status_code == 200
    assert repeated_start.json()["burn_frames_captured"] == 0

    first = client.post(f"/api/v1/dispersion/tasks/{task_id}/step", headers=headers)
    assert first.json()["status"] == "burn"
    assert first.json()["burn_frames_captured"] == 1
    paused = client.post(f"/api/v1/dispersion/tasks/{task_id}/pause", headers=headers)
    assert paused.json()["status"] == "paused"
    assert client.post(f"/api/v1/dispersion/tasks/{task_id}/pause", headers=headers).json()["status"] == "paused"
    blocked_step = client.post(f"/api/v1/dispersion/tasks/{task_id}/step", headers=headers)
    assert blocked_step.status_code == 409
    assert blocked_step.json()["detail"]["code"] == "dispersion_task_not_running"
    resumed = client.post(f"/api/v1/dispersion/tasks/{task_id}/resume", headers=headers)
    assert resumed.json()["status"] == "burn"
    assert client.post(f"/api/v1/dispersion/tasks/{task_id}/resume", headers=headers).json()["status"] == "burn"
    second = client.post(f"/api/v1/dispersion/tasks/{task_id}/step", headers=headers)
    assert second.json()["status"] == "dark"
    completed = client.post(f"/api/v1/dispersion/tasks/{task_id}/step", headers=headers)
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "completed"
    assert completed.json()["burn_frames_captured"] == 2
    assert completed.json()["dark_frames_captured"] == 1
    assert client.post(f"/api/v1/dispersion/tasks/{task_id}/stop", headers=headers).json()["status"] == "completed"

    frames = client.get(f"/api/v1/dispersion/tasks/{task_id}/frames", headers=headers)
    assert frames.status_code == 200
    assert len(frames.json()) == 15
    assert all(len(frame["points"]) == 2048 and frame["byte_length"] == 24579 for frame in frames.json())
    assert all(
        frame["dtype"] == "uint16" and frame["endianness"] == "little" and frame["compression"] == "zlib"
        for frame in frames.json()
    )
    assert all(
        frame["points_sha256"]
        == hashlib.sha256(bytes().join(int(point).to_bytes(2, "little") for point in frame["points"])).hexdigest()
        for frame in frames.json()
    )
    timings = {(frame["phase"], frame["frame_index"], frame["virtual_time_ms"]) for frame in frames.json()}
    assert timings == {("burn", 0, 2000.0), ("burn", 1, 3000.0), ("dark", 0, 4000.0)}
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with runtime.database.write() as db:
            db.execute("UPDATE dispersion_task_frames SET points_count=1 WHERE task_id=?", (task_id,))
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with runtime.database.write() as db:
            db.execute("DELETE FROM dispersion_task_frames WHERE task_id=?", (task_id,))

    # Two field-derived WDT frames contain a strong CCD 1 peak at pixel 1052.
    # The wavelengths here are test anchors on the default geometry, not identification.
    ccd = [row for row in frames.json() if row["ccd_index"] == 0]
    burns = [row["points"] for row in ccd if row["phase"] == "burn"]
    dark = next(row["points"] for row in ccd if row["phase"] == "dark")
    assert burns[0] != burns[1] and max(dark) < 1000
    net = [(a + b) / 2 - d for a, b, d in zip(*burns, dark)]
    assert max(net) > 12000 and net.index(max(net)) == 1052
    lines_url = f"/api/v1/dispersion/tasks/{task_id}/lines"
    centered = client.post(lines_url, headers=headers, json={"element": "X", "wavelength_nm": 255.17, "ccd_index": 0})
    assert centered.status_code == 201
    centered_url = f"{lines_url}/{centered.json()['id']}"
    assert client.post(centered_url + "/locate", headers=headers).json()["located_position"] == 1052
    assert client.delete(centered_url, headers=headers).status_code == 200

    added_line = client.post(
        f"/api/v1/dispersion/tasks/{task_id}/lines",
        headers=headers,
        json={"element": "X", "wavelength_nm": 255.03, "ccd_index": 0},
    )
    assert added_line.status_code == 201, added_line.text
    line_id = added_line.json()["id"]
    located = client.post(f"/api/v1/dispersion/tasks/{task_id}/lines/{line_id}/locate", headers=headers)
    # This window stops on the rising edge, before the actual maximum.
    assert round(added_line.json()["expected_position"]) == 1025
    assert max(net[1001:1050]) == net[1049] < net[1052]
    assert located.status_code == 409, located.text
    assert located.json()['detail']['code'] == 'dispersion_peak_not_found'
    unchanged = next(line for line in runtime.dispersion_service().get_task(task_id)['lines'] if line['id'] == line_id)
    assert unchanged['located_position'] is None
    moved = client.post(
        f"/api/v1/dispersion/tasks/{task_id}/lines/{line_id}/move",
        headers=headers,
        json={"direction": "short", "steps": 1},
    )
    assert moved.json()["located_position"] == pytest.approx(added_line.json()["expected_position"] - 1)
    saved = client.post(f"/api/v1/dispersion/tasks/{task_id}/lines/{line_id}/position/save", headers=headers)
    assert saved.json()["position_state"] == "saved"
    client.post(
        f"/api/v1/dispersion/tasks/{task_id}/lines/{line_id}/move",
        headers=headers,
        json={"direction": "long", "steps": 3},
    )
    restored = client.post(f"/api/v1/dispersion/tasks/{task_id}/lines/{line_id}/position/restore", headers=headers)
    assert restored.json()["located_position"] == pytest.approx(saved.json()["saved_position"])
    located_all = client.post(f"/api/v1/dispersion/tasks/{task_id}/lines/locate-all", headers=headers)
    assert located_all.status_code == 200
    assert not located_all.json()['all_succeeded']
    assert any(error['line_id'] == line_id and error['code'] == 'dispersion_peak_not_found' for error in located_all.json()['errors'])
    assert client.delete(f"/api/v1/dispersion/tasks/{task_id}/lines/{line_id}", headers=headers).status_code == 200

    base = f"/api/v1/dispersion/tasks/{task_id}"
    pending_response = client.post(f'{base}/lines', headers=headers,
                                   json={'element': 'D', 'wavelength_nm': 255.0, 'ccd_index': 0})
    assert pending_response.status_code == 201, pending_response.text
    pending = pending_response.json()
    task = client.get(base, headers=headers).json()
    lines = {line['id']: line for line in task['lines']}
    assert len(lines) == 4 and pending['located_position'] is None
    for legacy_limit in (False, True):
        blocked = client.post(f'{base}/calibrations/fit', headers=headers, json={'use_legacy_limit': legacy_limit})
        assert blocked.status_code == 422, blocked.text
        assert blocked.json()['detail']['code'] == 'calibration_points_insufficient'
        assert blocked.json()['detail']['details']['actual'] == 3
    measured = [row for row in task['legacy_lines'] if row['measured_step'] is not None]
    coefficients = _fit_polynomial([lines[row['line_id']]['wavelength_nm'] for row in measured],
                                   [row['measured_step'] for row in measured], 2)
    point = _evaluate(coefficients, pending['wavelength_nm'])
    positioned = client.post(f"{base}/lines/{pending['id']}/position", headers=headers, params={'position': point})
    assert positioned.status_code == 200, positioned.text

    fitted = client.post(
        f"/api/v1/dispersion/tasks/{task_id}/calibrations/fit",
        headers=headers,
        json={"name": "S12 API calibration", "degree": 2},
    )
    assert fitted.status_code == 201, fitted.text
    assert fitted.json()["publishable"] is True
    assert fitted.json()['point_count'] == 4
    calibration_version_id = fitted.json()["id"]
    published = client.post(f"/api/v1/dispersion/calibrations/{calibration_version_id}/publish", headers=headers)
    assert published.status_code == 200, published.text
    assert published.json()["state"] == "published"
    binding = client.post(
        f"/api/v1/dispersion/calibrations/{calibration_version_id}/bind",
        headers=headers,
        json={"method_id": method_id, "method_version": method_version},
    )
    assert binding.status_code == 200, binding.text
    repeated_binding = client.post(
        f"/api/v1/dispersion/calibrations/{calibration_version_id}/bind",
        headers=headers,
        json={"method_id": method_id, "method_version": method_version},
    )
    assert repeated_binding.status_code == 200
    assert repeated_binding.json()["id"] == binding.json()["id"]

    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with runtime.database.write() as db:
            db.execute(
                "UPDATE dispersion_calibration_versions SET name='mutated' WHERE id=?", (calibration_version_id,)
            )
    with runtime.database.read() as db:
        assert db.execute("SELECT COUNT(*) FROM sample_queues").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM spectrum_bands").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM method_calibration_bindings").fetchone()[0] == 1
        actions = {row[0] for row in db.execute("SELECT action FROM audit_events WHERE target_type='dispersion'")}
    assert {
        "dispersion.task.create",
        "dispersion.task.start",
        "dispersion.task.pause",
        "dispersion.task.resume",
        "dispersion.frame.capture",
        "dispersion.calibration.fit",
        "dispersion.calibration.publish",
        "dispersion.calibration.bind",
    }.issubset(actions)
