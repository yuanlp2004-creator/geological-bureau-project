"""Finalized capture estimates and per-line internal-standard failures."""

import pytest
from fastapi.testclient import TestClient

from backend.config import AppConfig
from backend.db import Database
from backend.main import create_app
from backend.modules.analysis import AnalysisError
from backend.modules.reports import ReportError
from backend.runtime import Runtime
from tests.test_data_location import ADMIN, login
from tests.test_s16_analysis import _finish, _seed


def _standards(shift=0):
    return [dict(name=f"S{i}", value=x / 10, adjusted_intensity=x + shift, original_intensity=x + shift,
                 intensity_valid=True, active=True) for i, x in enumerate((100, 300, 600, 900), 1)]


@pytest.mark.parametrize("missing", [False, True])
def test_only_the_line_requiring_an_invalid_internal_standard_is_blocked(tmp_path, missing):
    database = Database(tmp_path / "isolated.sqlite3")
    _, samples = _seed(database, internal_peak=70, copper_standards=_standards(), missing_internal_line=missing)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    service = runtime.analysis_service()
    run = _finish(service, service.create_run({"acquisition_sample_ids": samples[:1]}))
    assert run["status"] == "completed"
    qc = service.build_quality(run["id"])["quality"]["latest_snapshot"]
    groups = {group["line_id"]: group for group in qc["groups"]}
    assert not qc["publishable"] and not groups["A-none"]["warnings"]
    assert groups["A-background"]["statistics"]["effective_count"] == 1
    ni = groups["A-gaussian"]
    assert ni["statistics"]["mean"] is None
    reason = "未找到内标线 IS" if missing else "内标 Fe"
    assert reason in ni["warnings"][0]["message"]
    for initial in [True, False]:
        with pytest.raises(AnalysisError, match=reason) as failure:
            service.fit_standard_curve(run["id"], "A-gaussian", {"initial_only": initial})
        assert "Ni" in failure.value.message
    fitted = service.fit_standard_curve(run["id"], "A-none", {"initial_only": True})
    fit = fitted["curves"]["lines"][0]["snapshots"][-1]
    assert fit["publishable"]
    service.publish_standard_curve(run["id"], "A-none", fit["id"], "独立线")
    preview = service.completed_sample_concentrations(samples[0])
    cu, _, nickel = preview["rows"]
    assert preview["status"] == "partial" and cu["concentration"] == pytest.approx(79)
    assert cu["curve_source"] == "published" and cu["curve_snapshot_id"] == fit["id"]
    assert reason in nickel["message"] and nickel["concentration"] is None
    with pytest.raises(AnalysisError, match="所有分析线"):
        service.merge_results(run["id"], "不能漏掉失效线")
    with pytest.raises(ReportError):
        runtime.reports_service().create({"analysis_run_ids": [run["id"]]})


def test_completed_sample_api_uses_only_verified_final_data(tmp_path):
    with TestClient(create_app(AppConfig(data_dir=tmp_path))) as client:
        runtime = client.app.state.runtime
        version, samples = _seed(runtime.database, complete_conditions=True, internal_peak=70,
                                 copper_standards=_standards())
        url = f"/api/v1/analyses/completed-samples/{samples[0]}/concentrations"
        assert client.get(url).status_code == 401
        assert client.post("/api/v1/auth/bootstrap", json=ADMIN).is_success
        login(client)
        response = client.get(url)
        assert response.is_success, response.text
        value = response.json()
        assert value["status"] == "partial" and value["sample_id"] == samples[0]
        assert value["method_version_id"] == version and value["sample_name"] == "S16-A"
        assert value["rows"][0]["curve_source"] == "method_standards"
        assert value["rows"][0]["concentration"] == pytest.approx(79)
        assert value["rows"][1]["concentration"] is None and "标准点不足" in value["rows"][1]["message"]
        assert "内标 Fe" in value["rows"][2]["message"]
        assert not runtime.analysis_service().list_runs()
        with runtime.database.write() as db:
            db.execute("UPDATE acquisition_samples SET finalized=0 WHERE id=?", (samples[0],))
        assert client.get(url).status_code == 409
        role = client.post("/api/v1/roles", json={"name": "只读摄谱", "permission_keys": ["acquisition.read"]})
        user = {"username": "captureonly", "password": "correct-horse"}
        assert client.post("/api/v1/users", json={**user, "role_ids": [role.json()["id"]]}).is_success
        login(client, user)
        assert client.get(url).status_code == 403


def test_no_usable_curve_never_yields_a_zero_placeholder(tmp_path):
    database = Database(tmp_path / "missing.sqlite3")
    _, samples = _seed(database)
    service = Runtime(AppConfig(data_dir=tmp_path), database=database).analysis_service()
    result = service.completed_sample_concentrations(samples[0])
    assert result["status"] == "unavailable"
    assert all(row["concentration"] is None and row["message"] for row in result["rows"])


if __name__ == "__main__":
    import sys
    from pathlib import Path

    config = AppConfig(data_dir=Path(sys.argv[1]))
    assert not config.database_path.exists(), "Only use an empty review directory"
    database = Database(config.database_path)
    _, ids = _seed(database, complete_conditions=True, internal_peak=70, copper_standards=_standards(),
                   sample_names=("A1", "A2"))
    runtime = Runtime(config, database=database)
    runtime.methods_service().open(1, None)
    runtime.analysis_service().create_run(
        {"name": "含量与校线验证", "acquisition_sample_ids": ids})


@pytest.mark.parametrize("profile", ["modern_v1", "legacy_2_0_2"])
def test_capture_preserves_range_warning_and_refuses_saturation(tmp_path, profile):
    database = Database(tmp_path / "samples.sqlite3")
    _, samples = _seed(database, copper_peak=(1650, 310, 65535), sample_names=("High", "Low", "Saturated"),
                       copper_standards=_standards(shift=400), calculation_profile=profile)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    for sample_id, status, expected in zip(samples, ("above", "below", None), (124, -10, None), strict=True):
        copper = runtime.analysis_service().completed_sample_concentrations(sample_id)["rows"][0]
        spectrum = runtime.spectrum_viewer_service().concentrations(f"sample:{sample_id}")["rows"][0]
        assert copper == spectrum
        if expected is None:
            assert copper["concentration"] is None and copper["code"] == "analysis_capture_saturated"
        else:
            assert copper["range_status"] == status and copper["range_label"]
            assert copper["concentration"] == pytest.approx(expected) and not copper["range_limited"]
