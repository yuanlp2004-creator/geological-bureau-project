"""信号准入、标样来源、管理样回算与同名给定值的隔离回归。"""
import json

import pytest

from backend.config import AppConfig
from backend.db import Database, utc_now
from backend.modules.analysis import AnalysisError, quantitation_error, repeat_statistics
from backend.modules.reports import ReportError
from backend.runtime import Runtime
from tests.test_reference_correction import _next_run, _with_saved_points
from tests.test_s16_analysis import _finish, _seed
from tests.test_s17_quality_curves import _seed_completed_run
from tests.test_spec_gap_closure import _sample_chain


def _analysis(tmp_path, database):
    return Runtime(AppConfig(data_dir=tmp_path), database=database).analysis_service()


def test_subthreshold_reading_needs_a_current_individual_review_before_report(tmp_path):
    database, runtime, _, line_id, task_id, sample_id, run = _sample_chain(tmp_path, lower_peak=600)
    service, reports = runtime.analysis_service(), runtime.reports_service()
    run_id = run["id"]
    row = service.completed_sample_concentrations(sample_id)["rows"][0]
    assert row["peak_found"] is False and row["peak_fallback"] == "分析线峰值未达标"
    assert row["concentration"] == pytest.approx(4.8)
    qc = service.build_quality(run_id)["quality"]["latest_snapshot"]
    member = qc["groups"][0]["members"][0]
    assert not qc["publishable"] and not member["peak_confirmed"] and member["value"] == 480
    report = {"analysis_run_ids": [run_id], "table_layout": "detail"}
    with pytest.raises(ReportError) as blocked:
        reports.create(report)
    assert blocked.value.code == "report_peak_review_required"
    with pytest.raises(AnalysisError):
        service.fit_standard_curve(run_id, line_id, {"initial_only": True})
    action = dict(acquisition_task_id=task_id, line_id=line_id, line_result_id=member["line_result_id"],
                  reason="复核原谱，确认采用", action="accept", confirm_peak_fallback=True, qc_snapshot_id=qc["id"])
    for bad, actor in [({}, None), ({"reason": "  "}, 1), ({"confirm_peak_fallback": False}, 1),
                       ({"line_result_id": None}, 1), ({"qc_snapshot_id": None}, 1)]:
        with pytest.raises(AnalysisError):
            service.decide_quality(run_id, {**action, **bad}, actor)
    fresh = service.build_quality(run_id)["quality"]["latest_snapshot"]
    with pytest.raises(AnalysisError, match="测量已变化"):
        service.decide_quality(run_id, action, 1)
    action["qc_snapshot_id"] = fresh["id"]
    accepted = service.decide_quality(run_id, action, 1)["quality"]["latest_snapshot"]
    group = accepted["groups"][0]
    assert accepted["publishable"] and group["members"][0]["peak_confirmed"]
    assert group["members"][0]["invalid_peak"] and group["statistics"]["mean"] == 480
    fitted = service.fit_standard_curve(run_id, line_id, {"initial_only": True})
    fit = fitted["curves"]["lines"][0]["snapshots"][-1]
    assert fit["diagnostics"]["sample_preview"][0]["peak_fallback"] == row["peak_fallback"]
    assert fitted["curves"]["lines"][0]["reference_samples"][0]["peak_fallback"] == row["peak_fallback"]
    service.publish_standard_curve(run_id, line_id, fit["id"], "核对曲线", 1)
    measured = service.measurement_results(runtime.acquisition_service().measurement_snapshot(task_id))["rows"][0]
    assert measured["peak_fallback"] == row["peak_fallback"]
    assert measured["concentration"] == pytest.approx(row["concentration"])
    service.merge_results(run_id, "合并参考值", 1)
    draft = reports.create(report)
    result = draft["model"]["rows"][0]
    assert result["calculated_value"] == pytest.approx(row["concentration"])
    assert result["qc_status"] == "峰值未达标（已人工确认）"
    assert result["qc_status"] in reports.preview(draft["id"])
    assert reports.confirm(draft["id"])["status"] == "confirmed"
    draft = reports.create(report)
    for change in ("exclude", "restore"):
        updated = service.decide_quality(run_id, {**action, "action": change, "confirm_peak_fallback": False}, 1)
    restored = updated["quality"]["latest_snapshot"]
    assert not restored["publishable"] and not restored["groups"][0]["members"][0]["peak_confirmed"]
    with pytest.raises(ReportError):
        reports.confirm(draft["id"])
    with pytest.raises(ReportError) as blocked:
        reports.create(report)
    assert blocked.value.code == "report_peak_review_required"


def test_review_is_per_repeat_and_does_not_waive_repeatability(tmp_path):
    from backend.auth import AuthService

    db = Database(tmp_path / "repeat-review.sqlite3")
    _, ids = _seed(db, copper_only=True, complete_conditions=True, sample_names=("R1", "R2", "R3"),
                   copper_peak=(70, 90, 800))
    AuthService(db).bootstrap("reviewer", "correct-horse")
    service = _analysis(tmp_path, db)
    run = _finish(service, service.create_run({"acquisition_sample_ids": ids,
                  "sample_numbering": [{"name": "N1", "repeats": 3}]}))
    qc = service.build_quality(run["id"])["quality"]["latest_snapshot"]
    group, = qc["groups"]
    assert group["statistics"]["mean"] == 790
    scope = {key: group[key] for key in ("acquisition_task_id", "sample_group_position", "line_id")}
    accept = dict(scope, action="accept", reason="逐次核对")
    for index in (0, 1):
        result = service.decide_quality(run["id"], dict(accept, line_result_id=group["members"][index]["line_result_id"],
                                        confirm_peak_fallback=True, qc_snapshot_id=qc["id"]), 1)
        qc = result["quality"]["latest_snapshot"]
        group, = qc["groups"]
        assert group["statistics"]["effective_count"] == index + 2
        assert not qc["publishable"] and not group["warning_accepted"]
        if index == 0:
            assert not group["members"][1]["peak_confirmed"]
            with pytest.raises(AnalysisError, match="峰值未达标"):
                service.decide_quality(run["id"], accept, 1)
    assert group["statistics"]["mean"] == pytest.approx((60 + 80 + 790) / 3)
    assert any(w["code"] == "analysis_qc_id_exceeded" for w in group["warnings"])
    accepted = service.decide_quality(run["id"], dict(accept, qc_snapshot_id=qc["id"]), 1)
    assert accepted["quality"]["latest_snapshot"]["publishable"]


def test_f6_position_save_invalidates_only_changed_signals_and_restore_recovers_original(tmp_path):
    _, runtime, method, line_id, _, sample_id, _ = _sample_chain(tmp_path)
    service = runtime.analysis_service()
    run_id = service.create_run({"acquisition_sample_ids": [sample_id]})["id"]
    preview = service.calibration_preview(run_id, 0, measurement_passes=1, search_points={line_id: 901})
    measured = next(row for row in preview["positions"] if row["line_id"] == line_id)
    assert measured["found"] and measured["measured_point"] == 902
    original = method["published_version"]
    unchanged = service.save_calibration(run_id, 0, 1, measured_line_ids=[line_id], manual_points={line_id: 902})
    # 与基线同步偏了两点，折回波长后该线仍在原位。
    assert unchanged["version"]["lines"][-1]["standard_points"] == original["lines"][-1]["standard_points"]
    changed = service.save_calibration(run_id, 0, 1, measured_line_ids=[line_id], manual_points={line_id: 903})
    assert changed["version"]["lines"][-1]["actual_wavelength_nm"] != original["lines"][-1]["actual_wavelength_nm"]
    assert not any(p["intensity_valid"] for p in changed["version"]["lines"][-1]["standard_points"])
    restored = service.save_calibration(run_id, 0, 1, mode="stored")
    assert restored["published_version"] == original
    assert restored["version"]["lines"][-1]["standard_points"] == original["lines"][-1]["standard_points"]


@pytest.mark.parametrize("profile", ["modern_v1", "legacy_2_0_2"])
@pytest.mark.parametrize("height", [99, 100, 101])
def test_missing_peak_keeps_observation_but_cannot_be_accepted(tmp_path, profile, height):
    database = Database(tmp_path / "peak.sqlite3")
    version, ids = _seed(database, copper_peak=height)
    service = _analysis(tmp_path, database)
    run = _finish(service, service.create_run({"acquisition_sample_ids": ids[:1],
                  "method_version_id": version, "calculation_profile": profile}))
    copper = next(row for row in run["line_results"] if row["line_id"] == "A-none")
    assert copper["peak_height"] == height
    qc = service.build_quality(run["id"])["quality"]["latest_snapshot"]
    group = next(g for g in qc["groups"] if g["line_id"] == "A-none")
    assert group["members"][0]["value"] == height - 10
    if height > 100:
        assert not quantitation_error(copper["intermediates"])
        assert group["statistics"]["mean"] == height - 10 and qc["publishable"]
        return
    assert quantitation_error(copper["intermediates"])["code"] == "analysis_qc_peak_missing"
    assert not qc["publishable"] and group["statistics"]["mean"] is None
    assert group["members"][0]["invalid_peak"]
    with pytest.raises(AnalysisError) as blocked:
        service.decide_quality(run["id"], {"acquisition_task_id": group["acquisition_task_id"],
                               "action": "accept", "line_id": "A-none", "reason": "不得以确认绕过缺峰"})
    assert blocked.value.code == "analysis_qc_peak_missing"

    # 模拟升级前已经保存的快照。读取时修正当前准入，旧快照及其原始标记不得回写。
    group["members"][0].pop("invalid_peak")
    group["members"][0]["peak_confirmed"] = True  # 快照字段不能代替对应人员的逐条决定。
    group.update(warnings=[], statistics=repeat_statistics([height - 10]))
    old = json.dumps(qc["groups"])
    with database.write() as db:
        db.execute("INSERT INTO analysis_qc_snapshots(run_id,sequence,groups_json,publishable,result_sha256,created_at) "
                   "VALUES (?,2,?,1,'before-upgrade',?)", (run["id"], old, utc_now()))
    current = service.run(run["id"])["quality"]
    assert not current["latest_snapshot"]["publishable"]
    assert current["snapshot_history"][-1]["publishable"]
    with database.read() as db:
        assert db.execute("SELECT groups_json FROM analysis_qc_snapshots WHERE sequence=2").fetchone()[0] == old


@pytest.mark.parametrize("stored", [False, True])
def test_same_named_standard_groups_are_never_silently_overwritten(tmp_path, stored):
    database = Database(tmp_path / "duplicates.sqlite3")
    run_id, _ = _seed_completed_run(database, payload_transform=_with_saved_points if stored else None,
        sample_specs={"S1": [1.], "S1 ": [1.9], "S2": [2.], "S3": [3.], "S4": [4.], "N1": [2.5]})
    service = _analysis(tmp_path, database)
    run = service.build_quality(run_id)
    point = run["curves"]["lines"][0]["workspace"]["points"][0]
    assert point["qc_group"] is None and len(point["unused_qc_groups"]) == 2
    if stored:
        assert point["unused_reason"] == "stored_standard"
        curve = service.fit_standard_curve(run_id, "L1", {})["curves"]["lines"][0]["snapshots"][-1]
        assert curve["points"][0]["adjusted_intensity"] == 1
    else:
        assert point["adjusted_intensity"] is None
        # 模拟旧版保留了最后一组的修正集，升级后不能直接将该组重新拟合或用于精确重算。
        snapshot = run["quality"]["latest_snapshot"]["id"]
        old_points = json.dumps([{"name": "S1", "source": "current_measurement", "qc_group": point["unused_qc_groups"][-1]}])
        with database.write() as db:
            db.execute("INSERT INTO analysis_curve_adjustment_sets(run_id,line_id,qc_snapshot_id,sequence,"
                       "fit_mode,coordinate_type,points_json,workspace_sha256,created_at) "
                       "VALUES (?,'L1',?,1,'linear','normal',?,'old',?)", (run_id, snapshot, old_points, utc_now()))
        with database.read() as db, pytest.raises(AnalysisError) as unsafe:
            service.repository.check_recalculation_source(db, {"qc_snapshot_id": snapshot, "line_id": "L1",
                                                              "points_json": old_points})
        assert unsafe.value.code == "analysis_standard_number_duplicate"
        with pytest.raises(AnalysisError) as blocked:
            service.fit_standard_curve(run_id, "L1", {})
        assert blocked.value.code == "analysis_standard_number_duplicate"
        assert len(blocked.value.details["standards"][0]["groups"]) == 2


@pytest.mark.parametrize("profile", ["modern_v1", "legacy_2_0_2"])
@pytest.mark.parametrize("fit_mode", ["linear", "spline"])
@pytest.mark.parametrize("coordinate", ["normal", "logarithmic"])
def test_control_inverts_the_reviewed_fit_and_checks_refit(tmp_path, profile, fit_mode, coordinate, monkeypatch):
    database = Database(tmp_path / "control.sqlite3")
    def configure(payload):
        # 这组管理样使用建法强度，没有另采标样。方法和运行须明确采用同一档案。
        payload["conditions"]["calculation_profile"] = profile
        line = payload["lines"][0]
        line.update(fit_mode=fit_mode, coordinate_type=coordinate)
        for p, x, y in zip(line["standard_points"], [1., 2., 3., 6.], [1., 2., 3., 18.], strict=True):
            p.update(value=y, original_intensity=x, adjusted_intensity=x, intensity_valid=True)
        return payload
    run_id, _ = _seed_completed_run(database, payload_transform=configure, calculation_profile=profile,
                                    sample_specs={"D1": [4.8], "QA": [4.8]})
    with database.write() as db:
        task = db.execute("SELECT id FROM acquisition_tasks WHERE sample_name='D1'").fetchone()[0]
        db.execute("INSERT INTO acquisition_management_tasks VALUES (?,?)", (task, "test"))
    service = _analysis(tmp_path, database)
    service.build_quality(run_id)
    curve = service.fit_standard_curve(run_id, "L1", {})["curves"]["lines"][0]["snapshots"][-1]
    request = {"action": "adapt_control", "control_task_id": task, "control_value": 6.,
               "base_snapshot_id": curve["id"], "reason": "按当前档案回算"}
    if profile == "legacy_2_0_2" and fit_mode == "spline" and coordinate == "logarithmic":
        with monkeypatch.context() as context:
            context.setattr("backend.modules.analysis.control_adaptation.signal_for_value", lambda *_: 2.)
            with pytest.raises(AnalysisError) as drift:
                service.curve_action(run_id, "L1", request)
        assert drift.value.code == "analysis_control_verification_failed"
        prior = service.run(run_id)["curves"]["lines"][0]
        assert not prior["control_adaptations"] and prior["workspace"]["points"] == curve["points"]
    run = service.curve_action(run_id, "L1", request)
    evidence = run["curves"]["lines"][0]["control_adaptations"][-1]["snapshot"]
    assert evidence["fit_before"] == curve["fit"]
    assert evidence["verified_value"] == pytest.approx(6., abs=1e-5)
    with pytest.raises(AnalysisError) as stale:
        service.curve_action(run_id, "L1", request)
    assert stale.value.code == "analysis_control_stale"
    refit = service.fit_standard_curve(run_id, "L1", {})["curves"]["lines"][0]
    assert [r["calculated_value"] for r in refit["reference_samples"]] == pytest.approx([6., 6.], abs=1e-5)


def test_group_values_survive_refit_and_conflicts_never_prefill_the_next_run(tmp_path):
    database = Database(tmp_path / "group-values.sqlite3")
    run_id, _ = _seed_completed_run(database, payload_transform=_with_saved_points,
                                   sample_specs={"N1": [4., 6.]}, split_normal_repeats=True)
    service = _analysis(tmp_path, database)
    service.build_quality(run_id)
    def fit(identifier):
        return service.fit_standard_curve(identifier, "L1", {})["curves"]["lines"][0]
    def values(line):
        return [item["reference_value"] for item in line["reference_samples"]]
    def correct(line, refs):
        return service.curve_action(run_id, "L1", {"action": "auto_correct", "reason": "按组校正",
            "base_snapshot_id": line["snapshots"][-1]["id"], "references": refs})["curves"]["lines"][0]
    base = fit(run_id)
    refs = [{"acquisition_task_id": row["acquisition_task_id"], "sample_group_position": row["sample_group_position"],
             "standard_value": value} for row, value in zip(base["reference_samples"], [8., 11.], strict=True)]
    assert values(correct(base, refs)) == [8., 11.]
    assert values(fit(run_id)) == [8., 11.]
    service.curve_action(run_id, "L1", {"action": "adjust", "point_index": 2, "adjusted_intensity": 6.1, "reason": "复核"})
    assert values(correct(fit(run_id), refs[1:])) == [8., 11.]
    assert values(fit(_next_run(database, run_id))) == [None, None]
