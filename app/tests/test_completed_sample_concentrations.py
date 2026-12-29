"""Finalized capture estimates and per-line internal-standard failures."""

import base64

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
        turn = {"turn_index": 0, "positions": {"reference-baseline": 502, "AL": 602, "A-none": 899}}
        assert client.get(url).status_code == 401
        assert client.post(url, json={"turns": [turn]}).status_code == 401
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
        trial = client.post(url, json={"turns": [turn]}).raise_for_status().json()["rows"][0]
        assert (trial["expected_point_index"], trial["point_index"], trial["raw_intensity"]) == (899, 902, 800)
        assert trial["peak_found"] and trial["concentration"] == pytest.approx(79)
        shifted = {**turn, "positions": {"A-none": 850}}
        missing = client.post(url, json={"turns": [shifted]}).raise_for_status().json()["rows"][0]
        assert not missing["peak_found"] and missing["peak_fallback"] == "分析线峰值未达标"
        # The baseline correction (+2) still applies to the trial center.
        assert missing["expected_point_index"] == missing["point_index"] == 852
        assert missing["concentration"] is not None
        for bad in ([turn, turn], [{**turn, "turn_index": 4}], [{**turn, "positions": {"bad": 899}}],
                    [{**turn, "positions": {"A-none": 99999}}], [{**turn, "positions": {"A-none": True}}]):
            assert client.post(url, json={"turns": bad}).status_code == 422
        assert client.get(url).json() == value
        assert not runtime.analysis_service().list_runs()
        with runtime.database.write() as db:
            db.execute("UPDATE acquisition_samples SET finalized=0 WHERE id=?", (samples[0],))
        assert client.get(url).status_code == 409
        assert client.post(url, json={"turns": [turn]}).status_code == 409
        role = client.post("/api/v1/roles", json={"name": "只读摄谱", "permission_keys": ["acquisition.read"]})
        user = {"username": "captureonly", "password": "correct-horse"}
        assert client.post("/api/v1/users", json={**user, "role_ids": [role.json()["id"]]}).is_success
        login(client, user)
        assert client.get(url).status_code == 403
        assert client.post(url, json={"turns": [turn]}).status_code == 403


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


@pytest.mark.parametrize("profile", ["modern_v1", "legacy_2_0_2"])
def test_saturation_blocks_only_the_affected_line_through_qc_and_recalculation(tmp_path, profile):
    database = Database(tmp_path / "limits.sqlite3")
    version, ids = _seed(database, copper_peak=(65534, 65535), copper_standards=_standards(400),
                         sample_names=("High", "Saturated"), calculation_profile=profile, complete_conditions=True)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    analysis, post = runtime.analysis_service(), runtime.postprocessing_service()
    valid = _finish(analysis, analysis.create_run({"acquisition_sample_ids": ids[:1]}))
    assert analysis.build_quality(valid["id"])["quality"]["latest_snapshot"]["publishable"]
    fit = analysis.fit_standard_curve(valid["id"], "A-none", {})["curves"]["lines"][0]["snapshots"][-1]
    analysis.publish_standard_curve(valid["id"], "A-none", fit["id"], "核对量程")
    request = dict(method_version_id=version, calculation_profile=profile, curve_snapshot_ids=[fit["id"]])
    preview = analysis.completed_sample_concentrations(ids[0])["rows"][0]
    assert preview["concentration"] is not None and preview["range_status"] == "above"
    assert post.recalculate(dict(request, source_record_ids=[f"sample:{ids[0]}"]))["status"] == "completed"

    run = _finish(analysis, analysis.create_run({"acquisition_sample_ids": ids[1:]}))
    copper = next(item for item in run["line_results"] if item["line_id"] == "A-none")
    assert copper["peak_height"] == 65535 and copper["intermediates"]["saturated"]
    assert analysis.completed_sample_concentrations(ids[1])["rows"][0]["code"] == "analysis_capture_saturated"
    qc = analysis.build_quality(run["id"])["quality"]["latest_snapshot"]
    cu, zinc, nickel = qc["groups"]
    assert not qc["publishable"] and cu["statistics"]["effective_count"] == 0
    assert cu["statistics"]["mean"] is None and cu["members"][0]["saturated"]
    assert zinc["statistics"]["effective_count"] == nickel["statistics"]["effective_count"] == 1
    with pytest.raises(AnalysisError, match="饱和"):
        analysis.decide_quality(run["id"], dict(line_id="A-none", acquisition_task_id=cu["acquisition_task_id"],
                                                 action="accept", reason="不得绕过"))
    with pytest.raises(AnalysisError, match="饱和"):
        analysis.fit_standard_curve(run["id"], "A-none", {})
    with pytest.raises(ReportError):
        runtime.reports_service().create({"analysis_run_ids": [run["id"]]})
    blocked = post.recalculate(dict(request, source_record_ids=[f"sample:{ids[1]}"]))
    assert blocked["status"] == "blocked" and not blocked["result"]["sources"]
    assert blocked["result"]["blocked"][0]["code"] == "analysis_capture_saturated"


@pytest.mark.parametrize("profile", ["modern_v1", "legacy_2_0_2"])
def test_saturation_includes_search_edges_but_not_adjacent_pixels(tmp_path, profile):
    from backend.modules.analysis import quantitation_error
    from backend.modules.analysis.candidate import calculate_candidate

    line = dict(id="Cu", line_type="analysis", wavelength_nm=300, scan_width_points=9)
    for index in (5, 6, 14, 15):
        points = [10.] * 21
        points[10], points[index] = 900., 65535.
        candidate = calculate_candidate(line, [line], 0, 0, 0, 10, points, {}, {}, profile, None)
        assert candidate["peak_position"] == 10
        assert bool(quantitation_error(candidate["intermediates"])) == (6 <= index <= 14)
    database = Database(tmp_path / "internal.sqlite3")
    _, ids = _seed(database, internal_peak=65535, calculation_profile=profile)
    analysis = Runtime(AppConfig(data_dir=tmp_path), database=database).analysis_service()
    run = _finish(analysis, analysis.create_run({"acquisition_sample_ids": ids[:1]}))
    cu, zn, ni = analysis.build_quality(run["id"])["quality"]["latest_snapshot"]["groups"]
    assert not cu["warnings"] and not zn["warnings"]
    assert ni["statistics"]["mean"] is None and "饱和" in ni["warnings"][0]["message"]


@pytest.mark.parametrize("profile", ["modern_v1", "legacy_2_0_2"])
def test_early_internal_standard_and_edge_clipping_are_rechecked_without_rewriting_history(tmp_path, monkeypatch, profile):
    from backend.modules.analysis import quantitation_error
    from backend.modules.analysis.work_files import open_analysis, write_analysis
    from tests.test_s16_analysis import _simulate_pre_marker_measurements

    database = Database(tmp_path / "old.sqlite3")
    version, samples = _seed(
        database, complete_conditions=True, calculation_profile=profile, copper_peak=900,
        detector_overrides={0: {702: 65535, 898: 65535}, 1: {897: 65535}},
    )
    analysis = Runtime(AppConfig(data_dir=tmp_path), database=database).analysis_service()
    path = tmp_path / "prior.pdt"

    with monkeypatch.context() as old:
        _simulate_pre_marker_measurements(old)
        run = _finish(analysis, analysis.create_run({"acquisition_sample_ids": samples, "calculation_profile": profile}))
        run_id = run["id"]
        write_analysis(database, run_id, "intensity", path)
        unchecked = _finish(analysis, analysis.create_run({"acquisition_sample_ids": samples, "calculation_profile": profile}))
        old_qc = analysis.build_quality(run_id)["quality"]["latest_snapshot"]
        assert old_qc["publishable"]

    assert open_analysis(database, path, "intensity", None)["run_id"] == run_id
    restored = analysis.run(run_id)
    lines = {(row["sample_position"], row["line_id"]): row["intermediates"] for row in restored["line_results"]}
    assert lines[0, "IS"]["saturated"] and "饱和" in lines[0, "A-gaussian"]["invalid_internal_standard"]
    assert lines[0, "A-none"]["search"]["window_start"] == 898
    assert lines[0, "A-none"]["search"]["peak"] == 900 and lines[0, "A-none"]["saturated"]
    assert not quantitation_error(lines[1, "A-none"]) and not quantitation_error(lines[1, "A-gaussian"])
    with database.read() as db:
        report = analysis.bind_report_inputs(db).latest_results(run_id)
        assert not report.quality["publishable"] and not report.is_current(run_id)
        with pytest.raises(AnalysisError, match="待复核质控"):
            analysis.frozen_intensity(db, run_id, version, profile, [f"sample:{samples[0]}"])
        first = f"sample:{samples[0]}"
        native = analysis.frozen_intensity(db, unchecked["id"], version, profile, [first])
        issues = {row["line_id"]: quantitation_error(row["intermediates"]) for row in native["rows"][first]["line_results"]}
        assert issues["A-gaussian"]["code"] == "analysis_qc_internal_standard_invalid"
        assert issues["A-none"]["code"] == "analysis_capture_saturated" and not issues["A-background"]
        assert db.execute("SELECT publishable FROM analysis_qc_snapshots WHERE id=?", (old_qc["id"],)).fetchone()[0]
        assert not db.execute("SELECT 1 FROM analysis_line_results WHERE run_id=? AND "
                              "(json_type(intermediates_json,'$.saturated') IS NOT NULL OR "
                              "json_type(intermediates_json,'$.invalid_internal_standard') IS NOT NULL)", (run_id,)).fetchone()
    for current in (restored, analysis.build_quality(run_id)):
        qc = current["quality"]["latest_snapshot"]
        assert not qc["publishable"]
        groups = {(g["members"][0]["sample_position"], g["line_id"]): g for g in qc["groups"]}
        for key, group in groups.items():
            expected = 0 if key in {(0, "A-none"), (0, "A-gaussian")} else 1
            assert group["statistics"]["effective_count"] == expected
            if not expected:
                assert "饱和" in group["warnings"][0]["message"]
    with pytest.raises(AnalysisError, match="饱和"):
        analysis.fit_standard_curve(run_id, "A-gaussian", {})


def test_existing_confirmed_report_is_preserved_but_old_clipped_curve_is_not_reissued(tmp_path, monkeypatch):
    from tests.test_s16_analysis import _simulate_pre_marker_measurements

    database = Database(tmp_path / "frozen.sqlite3")
    version, samples = _seed(database, complete_conditions=True, copper_only=True, copper_standards=_standards(),
                             detector_overrides={0: {898: 65535}})
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    analysis, reports = runtime.analysis_service(), runtime.reports_service()
    with monkeypatch.context() as old:
        _simulate_pre_marker_measurements(old)
        run = _finish(analysis, analysis.create_run({"acquisition_sample_ids": samples[:1]}))
        run_id = run["id"]
        analysis.build_quality(run_id)
        fit = analysis.fit_standard_curve(run_id, "A-none", {})["curves"]["lines"][0]["snapshots"][-1]
        analysis.publish_standard_curve(run_id, "A-none", fit["id"], "升级前")
        analysis.merge_results(run_id, "升级前")
        report = reports.create({"analysis_run_ids": [run_id]})
        reports.confirm(report["id"])
        output = reports.export(report["id"], {"format": "csv", "download": True})
    with pytest.raises(ReportError) as stale:
        reports.create({"analysis_run_ids": [run_id]})
    assert stale.value.code == "report_results_stale"
    with pytest.raises(AnalysisError) as invalid:
        analysis.curve_evaluators([fit["id"]], version, run["calculation_profile"])
    assert invalid.value.code == "analysis_curve_not_publishable"
    assert reports.export(report["id"], {"format": "csv", "download": True})["content_base64"] == output["content_base64"]


@pytest.mark.parametrize("numbered", [False, True])
def test_reordered_batch_keeps_first_group_position_and_repeats_through_csv(tmp_path, numbered):
    database = Database(tmp_path / "order.sqlite3")
    _, ids = _seed(database, sample_names=("Earlier", "Later", "Later"), copper_only=True,
                   copper_peak=(410, 810, 810), copper_standards=_standards(), complete_conditions=True)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    analysis, capture = runtime.analysis_service(), runtime.acquisition_service()
    with database.write() as db:
        task = db.execute("SELECT task_id FROM acquisition_samples WHERE id=?", (ids[1],)).fetchone()[0]
        db.execute("UPDATE acquisition_tasks SET repeat_count=2 WHERE id=?", (task,))
        db.execute("UPDATE acquisition_samples SET task_id=?, repeat_index=1 WHERE id=?", (task, ids[2]))
    payload = {"acquisition_sample_ids": ids}
    if numbered:
        payload["sample_numbering"] = [{"name": "Earlier", "repeats": 1}, {"name": "Later", "repeats": 2}]
    initial = analysis.create_run(payload)
    moved = [ids[2], ids[0], ids[1]]
    with database.write() as db:
        capture.manage_samples(db, moved, None, ids, None, analysis_run_id=initial["id"])
        run_id = analysis.rebuild_sample_list(db, initial["id"], moved, None, None)
    assert [row["acquisition_sample_id"] for row in analysis.run(initial["id"])["samples"]] == ids
    run = _finish(analysis, analysis.run(run_id))
    assert [row["acquisition_sample_id"] for row in run["samples"]] == moved
    groups = analysis.build_quality(run_id)["quality"]["latest_snapshot"]["groups"]
    assert [group["sample_name"] for group in groups] == ["Later", "Earlier"]
    assert [member["sample_position"] for member in groups[0]["members"]] == [0, 2]
    assert [member["repeat_index"] for member in groups[0]["members"]] == ([0, 1] if numbered else [1, 0])
    fit = analysis.fit_standard_curve(run_id, "A-none", {})["curves"]["lines"][0]["snapshots"][-1]
    analysis.publish_standard_curve(run_id, "A-none", fit["id"], "复核顺序")
    merged = analysis.merge_results(run_id, "复核顺序")["curves"]["merges"][-1]["results"]
    assert [sample["sample_name"] for sample in merged] == ["Later", "Earlier"]
    assert [sample["values"][0]["value"] for sample in merged] == pytest.approx([80, 40])
    reports = runtime.reports_service()
    report = reports.create({"analysis_run_ids": [run_id]})
    reports.confirm(report["id"])
    output = reports.export(report["id"], {"format": "csv", "download": True})
    csv = base64.b64decode(output["content_base64"]).decode("utf-8-sig")
    assert csv.index("Later") < csv.index("Earlier")
