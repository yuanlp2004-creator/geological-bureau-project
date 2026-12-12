"""Protect the core response shapes and the generated consumer contract."""

from copy import deepcopy
import json
from pathlib import Path
import runpy

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from backend.config import AppConfig
from backend.main import create_app
from backend.runtime import Runtime
from backend.schemas.acquisition_responses import AcquisitionDeviceEvent
from backend.schemas.analysis_responses import AnalysisCurveDiagnostics, AnalysisInputSnapshot
from tools.generate_api_contract import SCHEMA_FILE, TYPES_FILE, breaking_changes, read_contract, render_schema, render_types
from tests.test_s16_analysis import operator_calibration


def test_core_response_generation_and_compatibility():
    current = read_contract(create_app().openapi())
    assert SCHEMA_FILE.read_text(encoding="utf-8") == render_schema(current)
    assert TYPES_FILE.read_text(encoding="utf-8") == render_types(current)

    changed = deepcopy(current)
    props = changed["schemas"]["AnalysisCurveResult"]["properties"]
    props["optional_label"] = {"type": "string"}
    assert breaking_changes(current, changed) == []
    changed["schemas"]["AnalysisCurveResult"]["required"].append("optional_label")
    del props["sample_group_position"]
    props["sample_kind"]["enum"].remove("preheat")
    props["standard_value"] = {"type": "number"}
    changed["responses"]["POST /api/v1/analyses/runs"]["status"] = "200"
    issues = breaking_changes(current, changed)
    for missing_or_changed in ("optional_label", "sample_group_position", "sample_kind", "standard_value", "success status"):
        assert any(missing_or_changed in issue for issue in issues), issues


def test_core_responses_keep_serialized_turns_and_saved_analysis(tmp_path):
    fixture = runpy.run_path(str(Path(__file__).with_name("test_sample_turn_integration.py")))
    database, method_id = fixture["seed"](tmp_path)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    acquisition = runtime.acquisition_service()
    task = acquisition.create_task({
        "method_id": method_id, "method_version": 2, "repeat_count": 1, "sample_name": "A001",
    })
    task = fixture["finish_repeat"](acquisition, task["id"])
    task_id = task["id"]
    assert task["status"] == "completed" and task["turns"]["multiple"]
    assert any(float(line["point_index"]) % 1 for turn in task["turns"]["plan"] for line in turn["lines"])
    sample_id = task["samples"][0]["id"]

    with TestClient(create_app(runtime=runtime)) as client:
        credentials = {"username": "contract-operator", "password": "contract-operator-password"}
        client.post("/api/v1/auth/bootstrap", json=credentials).raise_for_status()
        token = client.post("/api/v1/auth/login", json=credentials).json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        acq_path = f"/api/v1/acquisitions/tasks/{task_id}"
        assert client.get(acq_path).raise_for_status().json() == acquisition.get_task(task_id)
        assert client.get(f"{acq_path}?include_points=true").raise_for_status().json() == acquisition.get_task(
            task_id, include_points=True
        )
        analysis = runtime.analysis_service()
        options = analysis.options()
        options_response = client.get("/api/v1/analyses/options").raise_for_status().json()
        assert options_response["samples"] == options["samples"]
        assert options_response["legacy_sources"] == options["legacy_sources"]
        assert any(sample["id"] == sample_id for sample in options_response["samples"])
        root = "/api/v1/analyses/runs"
        run = client.post(root, json={"acquisition_sample_ids": [sample_id]}).raise_for_status().json()
        run_path = f"{root}/{run['id']}"
        calibration = operator_calibration(client, run_path)
        started = client.post(f"{run_path}/start", json={"calibration": calibration})
        assert started.status_code == 200, started.json()
        run = started.json()
        for _ in range(40):
            if run["status"] != "running":
                break
            run = client.post(f"{run_path}/step").raise_for_status().json()
        assert run["status"] == "completed"
        assert run["checkpoint"] is None
        assert run["samples"][0]["result_matrix"]
        assert run == analysis.run(run["id"])
        listing = client.get(root).raise_for_status().json()
        assert listing == analysis.list_runs()
        assert "sample_sources" not in listing[0] and listing[0]["failure_code"] is None

        # A real response also preserves the stored compact event without filling omitted fields.
        compact_event = {"event_type": "frame", "state": "debugging", "ccds": [{"ccd_index": 0, "points": [3, 5]}]}
        with database.write() as connection:
            connection.execute("UPDATE acquisition_tasks SET last_event_json=? WHERE id=?",
                               (json.dumps(compact_event), task_id))
        assert client.get(f"{acq_path}?include_points=true").raise_for_status().json()["last_event"] == compact_event
        assert client.get(acq_path).raise_for_status().json()["last_event"] == {
            **compact_event, "ccds": [{"ccd_index": 0}]
        }


@pytest.mark.parametrize(("model", "payload"), [
    (AcquisitionDeviceEvent, {"event_type": "frame", "state": "debugging", "ccds": [{"ccd_index": 0, "peak": 5}]}),
    (AnalysisCurveDiagnostics, {}),
    (AnalysisCurveDiagnostics, {"correlation": None, "rmse": 0.25}),
    (AnalysisInputSnapshot, {"samples": [7, {"id": 8, "sample_group_position": 2,
                                           "numbered_repeat_index": 1, "numbered_kind": "normal"}]}),
])
def test_historical_core_projections_preserve_present_fields_and_json_values(model, payload):
    actual = model.model_validate(payload).model_dump(mode="json", exclude_unset=True)
    assert json.dumps(actual, sort_keys=True) == json.dumps(payload, sort_keys=True)


def test_historical_core_projections_keep_known_fields_typed():
    with pytest.raises(ValidationError):
        AcquisitionDeviceEvent.model_validate({"event_type": "frame", "state": "debugging",
                                               "ccds": [{"ccd_index": 0, "peak": "5"}]})
    with pytest.raises(ValidationError):
        AnalysisCurveDiagnostics.model_validate({"points": "untyped points"})
    with pytest.raises(ValidationError):
        AnalysisInputSnapshot.model_validate({"samples": [{"id": 8, "bands": "untyped bands"}]})
