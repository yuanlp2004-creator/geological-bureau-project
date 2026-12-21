"""Verify the HTTP projection against native, migrated and calibration service data."""

import json

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.config import AppConfig
from backend.main import create_app
from backend.runtime import Runtime
from backend.schemas.dispersion_responses import DispersionEvent, DispersionObservationResponse, DispersionSourceHeader
from backend.schemas.spectrum_responses import SpectrumPoint
from tests.test_gap_workflows import _source_and_layout
from tests.test_s10_spectrum_viewer import seed_database
from tests.test_spec_gap_closure import _sample_chain
from tools.generate_api_contract import read_contract


def test_spectrum_http_preserves_wdt_provenance_frames_and_result_matrices(tmp_path):
    database = seed_database(tmp_path / "contracts.sqlite3")
    source, _, layout_id = _source_and_layout(database)
    source.pop("id")
    source.update(format="wdt", record_index=2)
    with database.write() as db:
        source_id = db.execute(
            f"INSERT INTO spectrum_bands ({','.join(source)}) VALUES ({','.join('?' for _ in source)})",
            list(source.values()),
        ).lastrowid
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    service = runtime.dispersion_service()
    task = service.create_task({"source_record_id": source_id, "ccd_layout_id": layout_id})
    task_id = task["id"]
    for wavelength, point in [(260, 1), (270, 3), (280, 5), (290, 7)]:
        line = service.add_line(task_id, {"element": "Fe", "wavelength_nm": wavelength, "ccd_index": 0})
        service.set_line_position(task_id, line["id"], point)
    calibration = service.fit_calibration(task_id, {"degree": 2, "name": "WDT"})
    assert "event_type" not in task["last_event"]
    assert service.frames(task_id)[0]["headers"]["source_record_id"] == source_id
    viewer = runtime.spectrum_viewer_service()

    with TestClient(create_app(runtime=runtime)) as client:
        credentials = {"username": "operator", "password": "correct-horse"}
        client.post("/api/v1/auth/bootstrap", json=credentials).raise_for_status()
        token = client.post("/api/v1/auth/login", json=credentials).json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"

        def compare(path, expected):
            actual = client.get("/api/v1/" + path).raise_for_status().json()
            # Object equality alone treats 1, 1.0 and true as identical.
            assert json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)

        path = f"dispersion/tasks/{task_id}"
        compare("dispersion/tasks", service.list_tasks())
        compare(path, service.get_task(task_id))
        compare(f"dispersion/calibrations/{calibration['id']}", service.calibration(calibration["id"]))
        compare(path + "/frames", service.frames(task_id))
        compare("spectra/files", viewer.files())
        compare("spectra/records", viewer.list())
        compare("spectra/raw:1?detail=frame", viewer.get("raw:1", detail="frame"))
        compare("spectra/result:1", viewer.get("result:1"))
        overlay_url = "/api/v1/spectra/overlay"
        keys = [f"raw:{source_id}", "raw:1"]
        items = client.get(overlay_url, params={"record_ids": keys}).raise_for_status().json()
        assert [record["id"] for record in items] == keys
        for key, item in zip(keys, items):
            columns = item.pop("ccd_columns")
            points = [{"point_index": i, "step": step, "wavelength_nm": wavelength, "value": value}
                      for i, (step, wavelength, value) in enumerate(zip(
                          columns.pop("steps"), columns.pop("wavelengths_nm"), columns.pop("values"), strict=True))]
            restored = {**item, "ccd": {**columns, "points": points}}
            assert restored == viewer.get(key, intensity_mode="legacy_2_0_2")
        assert client.get(overlay_url, params={"record_ids": keys * 5}).status_code == 422
        assert client.get(overlay_url, params={"record_ids": ["sample:1", "raw:1"]}).status_code == 422
        for point, query in [(0, ""), (None, "&all_points=true")]:
            suffix = "/point-details?ccd=0&point=0" + query
            compare(path + suffix, service.point_details(task_id, 0, point))
            compare("spectra/raw:1" + suffix, viewer.point_details("raw:1", ccd=0, point=point))


def test_spectrum_contract_rejects_numeric_strings_without_filling_historical_fields():
    assert DispersionSourceHeader.model_validate({}).model_dump(exclude_unset=True) == {}
    compact = {"ccds": [{"ccd_index": 0, "points": [5], "integral": 5}], "source": {"origin": "wdt"}}
    assert DispersionEvent.model_validate(compact).model_dump(exclude_unset=True) == compact
    with pytest.raises(ValidationError):
        DispersionEvent.model_validate({"ccds": [{"ccd_index": 0, "points": ["5"]}]})
    with pytest.raises(ValidationError):
        SpectrumPoint.model_validate({"point_index": 1, "peak": "5"})
    with pytest.raises(ValidationError):
        DispersionObservationResponse.model_validate({
            "task_id": 1, "ccd": 0, "exposure": ["1", 2], "label": "sample",
            "point_width_um": 12, "points": [1.25], "frame_sha256": [],
        })


def test_daily_calibration_http_distinguishes_first_save_and_replay(tmp_path):
    _, runtime, method, _, _, _, run = _sample_chain(tmp_path)
    with TestClient(create_app(runtime=runtime)) as client:
        credentials = {"username": "spec-gap-operator", "password": "correct-horse"}
        token = client.post("/api/v1/auth/login", json=credentials).json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        path = f"/api/v1/analyses/runs/{run['id']}/spectra/0/calibration"
        preview = client.get(path).raise_for_status().json()
        assert preview == runtime.analysis_service().calibration_preview(run["id"], 0)
        first = client.post(path, json={}).raise_for_status().json()
        replay = client.post(path, json={}).raise_for_status().json()
        assert first.pop("changed_line_id") is None
        assert replay == first
        assert replay["version"]["state"] == "draft"
        assert replay["version"] == runtime.methods_service().get(method["id"])["version"]
        assert replay["published_version"] == method["published_version"]


def test_named_response_discovery_keeps_both_point_views_and_json_schema_defaults():
    ref = {"$ref": "#/components/schemas/Point"}
    point = {"type": "object", "x-geospectrum-contract": True, "properties": {
        "kind": {"type": "string", "const": "raw"}, "metadata": {"type": "object"},
    }}
    schema = {"anyOf": [ref, {"type": "array", "items": ref}]}
    spec = {"components": {"schemas": {"Point": point}}, "paths": {"/point": {"get": {
        "responses": {"200": {"content": {"application/json": {"schema": schema}}}},
    }}}}
    contract = read_contract(spec)
    assert contract["responses"]["GET /point"]["schema"] == schema
    point["properties"]["kind"]["enum"] = ["raw"]
    point["properties"]["metadata"]["additionalProperties"] = True
    assert read_contract(spec) == contract
    point["properties"]["metadata"]["additionalProperties"] = False
    assert read_contract(spec) != contract
