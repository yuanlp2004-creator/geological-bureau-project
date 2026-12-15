"""Compare S18 HTTP results with the unprojected service and persisted receipts."""

import json

from fastapi.testclient import TestClient

from backend.config import AppConfig
from backend.main import create_app
from backend.runtime import Runtime
from tests.test_s18_postprocessing import _fixture, seed_recalculation_curve_review


def test_interval_curve_variant_replay_and_blocked_receipts(tmp_path):
    database, service = _fixture(tmp_path)
    seed = seed_recalculation_curve_review(database, tmp_path)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    with TestClient(create_app(runtime=runtime)) as client:
        credentials = {"username": "operator", "password": "correct-horse"}
        client.post("/api/v1/auth/bootstrap", json=credentials).raise_for_status()
        token = client.post("/api/v1/auth/login", json=credentials).json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        base = "/api/v1/postprocessing/"

        def compare(path, expected, payload=None):
            response = client.get(base + path) if payload is None else client.post(base + path, json=payload)
            actual = response.raise_for_status().json()
            assert json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)

        compare("edt-records", {"records": service.edt_records()})
        compare("raw/raw:1/interval", service.interval("raw:1"))
        conversion = {"record_ids": ["raw:1"], "start_frame": 1, "end_frame": 2,
                      "target_ccd_layout_id": 2, "target_ccd_indices": [0, 1]}
        converted = client.post(base + "conversions", json=conversion).raise_for_status().json()
        assert service.conversions() == [converted]
        compare("conversions", {"runs": [converted]})
        export = {"record_ids": ["raw:1"], "kind": "processed_intensity", "format": "csv",
                  "output_directory": str(tmp_path), "filename": "matrix"}
        receipt = client.post(base + "exports", json=export).raise_for_status().json()
        assert service.exports() == [receipt]
        compare("exports", {"exports": [receipt]})

        compare("recalculation-options", service.recalculation_options())
        curve = seed["curve_id"]
        path = f"recalculation-curves/{curve}"
        compare(path, service.recalculation_curve(curve))
        draft = {"fit_mode": "linear", "coordinate_type": "logarithmic",
                 "points": [{"point_index": 0, "active": True, "adjusted_intensity": .7}]}
        compare(path + "/fit", service.recalculation_curve(curve, draft), draft)
        request = {"source_record_ids": [seed["source_id"]], "method_version_id": seed["version_id"],
                   "curve_snapshot_ids": [curve], "curve_drafts": {str(curve): draft}}
        initial = client.post(base + "recalculations", json=request).raise_for_status().json()
        assert initial["status"] == "completed" and "result_sha256" not in initial
        replay = service.recalculations()[0]
        assert replay == {**initial, "result_sha256": replay["result_sha256"]}
        compare("recalculations", replay, request)
        # A result computed with a variant cannot be re-used with the original curve.
        blocked_request = {**request, "source_record_ids": [seed["source_id"], f"recalc:{initial['id']}"],
                           "curve_drafts": {}}
        blocked = client.post(base + "recalculations", json=blocked_request).raise_for_status().json()
        assert blocked["status"] == "blocked"
        assert blocked["result"]["blocked"][0]["code"] == "recalculation_version_mismatch"
        assert blocked["result"]["discarded_sources"] == [seed["source_id"]]
        compare("recalculations", {"runs": service.recalculations()})
