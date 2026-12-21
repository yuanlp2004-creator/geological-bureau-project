"""信号准入、标样来源、管理样回算与同名给定值的隔离回归。"""
import json

import pytest

from backend.config import AppConfig
from backend.db import Database, utc_now
from backend.modules.analysis import AnalysisError, quantitation_error, repeat_statistics
from backend.runtime import Runtime
from tests.test_reference_correction import _next_run, _with_saved_points
from tests.test_s16_analysis import _finish, _seed
from tests.test_s17_quality_curves import _seed_completed_run
from tests.test_spec_gap_closure import _sample_chain


def _analysis(tmp_path, database):
    return Runtime(AppConfig(data_dir=tmp_path), database=database).analysis_service()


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
