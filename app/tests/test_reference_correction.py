"""Golden drift, persistence, identity and transaction boundaries of one-click correction."""
import math

import pytest

from backend.config import AppConfig
from backend.db import Database, utc_now
from backend.modules.analysis import AnalysisError, evaluate_curve, fit_curve
from backend.modules.analysis.curves import fit_standard_points
from backend.modules.analysis.report_inputs import AnalysisReportReader
from backend.modules.analysis.reference_correction import corrected_points, verify_correction
from backend.runtime import Runtime
from tests.test_s17_quality_curves import _seed_completed_run, review_pending


def _fixture(profile, coord, mode):
    log = coord == "logarithmic"
    points = [{"name": f"S{i}", "adjusted_intensity": float(i), "original_intensity": float(i),
               "active": True, "standard_value": i**1.5 if log else 2.0 + 3*i} for i in range(1, 7)]
    workspace = {"coordinate_type": coord, "fit_mode": mode, "points": points}
    fit = fit_standard_points(points, mode, coord, profile)
    groups = []
    references = []
    for i, expected in enumerate((1.5, 2.25, 3.0, 4.5)):
        signal = 1.2 * expected**1.1 if log else 1.2 * expected + .25
        groups.append({"acquisition_task_id": 1, "sample_group_position": i, "sample_name": f"D{i}",
                       "statistics": {"mean": signal, "effective_count": 1}, "warnings": []})
        references.append({"acquisition_task_id": 1, "sample_group_position": i,
                           "standard_value": expected**1.5 if log else 2.0 + 3*expected})
    return workspace, fit, groups, references


@pytest.mark.parametrize("profile", ["legacy_2_0_2", "modern_v1"])
@pytest.mark.parametrize("coord", ["normal", "logarithmic"])
@pytest.mark.parametrize("mode", ["linear", "quadratic", "cubic", "spline"])
def test_known_drift_preserves_the_standard_series(profile, coord, mode):
    workspace, fit, groups, refs = _fixture(profile, coord, mode)
    corrected, proof = corrected_points(workspace, fit, groups, refs)
    new_fit = fit_standard_points(corrected, mode, coord, profile)
    verify_correction(fit, new_fit, proof)
    log = coord == "logarithmic"
    assert proof["gain"] == pytest.approx(1.1 if log else 1.2, abs=2e-5)
    assert proof["offset"] == pytest.approx(math.log(1.2) if log else .25, abs=2e-5)
    assert proof["rmse_after"] < 1e-4 < proof["rmse_before"]
    assert len(corrected) == 6
    for i, p in enumerate(corrected, 1):
        assert p["original_intensity"] == workspace["points"][i-1]["adjusted_intensity"] == i
        assert p["adjusted_intensity"] == pytest.approx(1.2*i**1.1 if log else 1.2*i+.25, rel=3e-5)
    # A sample not used to estimate drift must recover its own known content.
    unknown = 1.2*3.75**1.1 if log else 1.2*3.75+.25
    assert evaluate_curve(new_fit, unknown, coord) == pytest.approx(3.75**1.5 if log else 13.25, rel=3e-5)


def test_reference_identity_qc_and_non_monotone_rejection():
    workspace, fit, groups, refs = _fixture("modern_v1", "normal", "linear")
    for bad in ([], [refs[0], refs[0]], [{**refs[0], "sample_group_position": None}],
                [{**refs[0], "standard_value": 25}], [{**refs[0], "standard_value": math.inf}]):
        with pytest.raises(AnalysisError):
            corrected_points(workspace, fit, groups, bad)
    groups[0]["warnings"] = [{"code": "analysis_qc_rsd_exceeded"}]
    groups[0]["warning_accepted"] = False
    with pytest.raises(AnalysisError, match="质控"):
        corrected_points(workspace, fit, groups, refs)
    groups[0]["warning_accepted"] = True
    old_fold = {**fit, "coefficients": [20., -7., 1., 0.]}
    old_fold.pop("normalized", None)
    new_fold = fit_curve(fit["x"], [20 - 7 * x + x * x for x in fit["x"]], "quadratic")
    for folded in (old_fold, new_fold):
        with pytest.raises(AnalysisError, match="不单调"):
            corrected_points(workspace, folded, groups, refs)
    with pytest.raises(AnalysisError, match="方向"):
        corrected_points(workspace, fit, groups, [dict(a, standard_value=b["standard_value"])
                                                  for a,b in zip(refs, reversed(refs))])


def test_legacy_scattered_signal_axis_and_single_level_drift():
    workspace, _, groups, refs = _fixture("legacy_2_0_2", "logarithmic", "linear")
    points = workspace["points"]
    points[2]["adjusted_intensity"] = 4.1
    fit = fit_standard_points(points, "linear", "logarithmic", "legacy_2_0_2")
    assert fit["x"][2] > fit["x"][3]
    refs[0]["standard_value"] = evaluate_curve(fit, 2.5, "logarithmic")
    groups[0]["statistics"]["mean"] = 2.65
    corrected, proof = corrected_points(workspace, fit, groups, refs[:1])
    after = fit_standard_points(corrected, "linear", "logarithmic", "legacy_2_0_2")
    verify_correction(fit, after, proof)
    assert proof["gain"] == 1.
    assert math.exp(proof["offset"]) == pytest.approx(1.06, abs=1e-6)
    assert corrected[2]["adjusted_intensity"] == pytest.approx(4.1 * 1.06)


def test_noisy_references_improve_an_independent_sample():
    workspace, fit, groups, refs = _fixture("modern_v1", "normal", "linear")
    for group, noise in zip(groups, [.03, -.04, .01, -.02]):
        group["statistics"]["mean"] += noise
    result, proof = corrected_points(workspace, fit, groups, refs)
    new_fit = fit_standard_points(result, "linear", "normal", "modern_v1")
    verify_correction(fit, new_fit, proof)
    assert 0 < proof["rmse_after"] < .1
    held_out = 1.2 * 3.75 + .25
    assert abs(evaluate_curve(new_fit, held_out) - 13.25) < .05


def _with_saved_points(payload):
    for i, point in enumerate(payload["lines"][0]["standard_points"], 1):
        point.update(original_intensity=float(i), adjusted_intensity=float(i), intensity_valid=True)
    return payload


def _seed(tmp_path, method_profile=None):
    def configure(payload):
        if method_profile is not None:
            payload["conditions"]["calculation_profile"] = method_profile
        return _with_saved_points(payload)

    database = Database(tmp_path / "reference.sqlite3")
    run_id, _ = _seed_completed_run(database, payload_transform=configure,
        sample_specs={"S1": [2.0], "S2": [4.0], "S3": [6.0], "S4": [8.0], "N1": [5.0], "QA": [4.0]})
    svc = Runtime(AppConfig(data_dir=tmp_path), database=database).analysis_service()
    review_pending(svc, svc.build_quality(run_id))
    run = svc.fit_standard_curve(run_id, "L1", {"initial_only": True})
    line = run["curves"]["lines"][0]
    assert [p["adjusted_intensity"] for p in line["workspace"]["points"]] == [1.,2.,3.,4.]
    assert len(line["reference_samples"]) == 6
    refs = [{"acquisition_task_id": row["acquisition_task_id"], "standard_value": value}
            for row, value in zip(line["reference_samples"], [5., 8., 11., 14., None, 8.]) if value is not None]
    action = {"action": "auto_correct", "base_snapshot_id": line["snapshots"][0]["id"],
              "references": refs, "reason": "回放倍率漂移"}
    return database, svc, run_id, action


def _next_run(db, first, profile="modern_v1"):
    # Copy only the fixture run and QC snapshot, no old adjustments or analysis results.
    with db.write() as con:
        run = dict(con.execute("SELECT * FROM analysis_runs WHERE id=?", (first,)).fetchone())
        run.pop("id")
        run.update(created_at=utc_now(), calculation_profile=profile)
        new = con.execute(f"INSERT INTO analysis_runs({','.join(run)}) VALUES ({','.join('?' for _ in run)})",
                          tuple(run.values())).lastrowid
        con.execute("INSERT INTO analysis_qc_snapshots(run_id,sequence,groups_json,publishable,result_sha256,created_at) "
                    "SELECT ?,sequence,groups_json,publishable,result_sha256,created_at "
                    "FROM analysis_qc_snapshots WHERE run_id=?", (new, first))
    return new


@pytest.mark.parametrize("method_profile", [None, "modern_v1"])
def test_changed_profile_uses_measured_points_and_only_traced_history(tmp_path, monkeypatch, method_profile):
    db, svc, first, _ = _seed(tmp_path, method_profile)
    profile = "legacy_2_0_2"
    other = _next_run(db, first, profile)
    # 复原旧程序曾按运行标签接收异档预存强度的快照，保留只读旧记录。
    with monkeypatch.context() as old:
        old.setattr("backend.modules.analysis.curve_sources.calculation_profile", lambda _: profile)
        prior = svc.fit_standard_curve(other, "L1", {"initial_only": True})
        version = prior["method_version_id"]
        bad = prior["curves"]["lines"][0]["snapshots"][0]
        assert [p["adjusted_intensity"] for p in bad["points"]] == [1, 2, 3, 4]
        svc.publish_standard_curve(other, "L1", bad["id"], "旧记录")
        svc.merge_results(other, "旧记录")
    current = svc.run(other)["curves"]["lines"][0]
    assert not current["can_restore_method"] and not current["snapshots"][0]["qc_current"]
    assert current["snapshots"][0]["result_sha256"] == bad["result_sha256"]
    assert [p["adjusted_intensity"] for p in current["workspace"]["points"]] == [2, 4, 6, 8]
    assert not svc.recalculation_curves(1, method_version_id=version, calculation_profile=profile)
    for attempt in (
        lambda: svc.recalculation_curve(bad["id"]),
        lambda: svc.curve_evaluators([bad["id"]], version, profile),
        lambda: svc.publish_standard_curve(other, "L1", bad["id"], "重发"),
        lambda: svc.merge_results(other, "重合并"),
        lambda: svc.curve_action(other, "L1", {"action": "auto_correct", "base_snapshot_id": bad["id"]}),
        lambda: svc.recalculation_curve(-version * 1024),
    ):
        with pytest.raises(AnalysisError) as error:
            attempt()
        assert error.value.code in {"analysis_curve_profile_mismatch", "analysis_merge_qc_stale",
                                    "analysis_reference_stale"}
    with db.read() as con:
        assert not AnalysisReportReader(con, svc.repository.methods).latest_results(other).curves[0]["qc_current"]
    good = svc.fit_standard_curve(other, "L1", {"initial_only": True})["curves"]["lines"][0]["snapshots"][-1]
    svc.publish_standard_curve(other, "L1", good["id"], "本档实测")
    following = _next_run(db, other, profile)
    reused = svc.run(following)["curves"]["lines"][0]["workspace"]["points"]
    assert all(p["source_snapshot_id"] == good["id"] for p in reused)
    svc.curve_action(following, "L1", {"action": "adjust", "point_index": 0, "adjusted_intensity": 2.2})
    restored = svc.curve_action(following, "L1", {"action": "restore_method"})
    assert [p["adjusted_intensity"] for p in restored["curves"]["lines"][0]["workspace"]["points"]] == [2, 4, 6, 8]
    options = svc.recalculation_curves(1, method_version_id=version, calculation_profile=profile)
    page = svc.recalculation_curves(1, method_version_id=version, calculation_profile=profile, before_id=options[0]["id"])
    assert [row["id"] for row in page] == [good["id"]]
    assert svc.curve_evaluators([good["id"]], version, profile)["L1"]["curve_snapshot_id"] == good["id"]


def test_unscaled_modern_snapshot_reopens_and_evaluates_without_rewriting(tmp_path, monkeypatch):
    def old_fit(*args, **kwargs):
        fit = fit_curve(*args, **kwargs)
        fit.pop("normalized")
        return fit

    with monkeypatch.context() as old:
        old.setattr("backend.modules.analysis.curves.fit_curve", old_fit)
        db, svc, first, action = _seed(tmp_path, "modern_v1")
        before = svc.run(first)["curves"]["lines"][0]["snapshots"][0]
        assert "normalized" not in before["fit"]
    reopened = Runtime(AppConfig(data_dir=tmp_path), database=Database(db.path)).analysis_service()
    old_curve = reopened.recalculation_curve(before["id"])["snapshot"]
    assert old_curve["result_sha256"] == before["result_sha256"] and old_curve["fit"] == before["fit"]
    assert evaluate_curve(old_curve["fit"], 2.5, "normal") == pytest.approx(9.5)
    after = reopened.curve_action(first, "L1", action)["curves"]["lines"][0]["snapshots"]
    assert after[0]["fit"] == before["fit"] and "normalized" in after[1]["fit"]
    assert evaluate_curve(after[1]["fit"], 5, "normal") == pytest.approx(9.5)


def test_correction_saved_reopened_restored_and_published(tmp_path):
    db, svc, first, action = _seed(tmp_path)
    assert len(svc.fit_standard_curve(first, "L1", {"initial_only": True})["curves"]["lines"][0]["snapshots"]) == 1
    run = svc.curve_action(first, "L1", action)
    line = run["curves"]["lines"][0]
    before, after = line["snapshots"]
    assert line["can_restore_method"] and line["active_curve_snapshot_id"] is None
    assert [p["adjusted_intensity"] for p in before["points"]] == [1,2,3,4]
    assert [p["adjusted_intensity"] for p in after["points"]] == [2,4,6,8]
    assert [r["calculated_value"] for r in line["reference_samples"]] == pytest.approx([5,8,11,14,9.5,8])
    assert after["diagnostics"]["correction"]["rmse_after"] < 1e-6
    with pytest.raises(AnalysisError, match="已变化"):
        svc.curve_action(first, "L1", action)
    second = _next_run(db, first)
    svc = Runtime(AppConfig(data_dir=tmp_path), database=Database(db.path)).analysis_service()
    line = svc.fit_standard_curve(second, "L1", {"initial_only": True})["curves"]["lines"][0]
    assert line["snapshots"][0]["fit"] == after["fit"]
    assert line["reference_samples"][-1]["reference_value"] == 8.
    other = _next_run(db, first, profile="legacy_2_0_2")
    other_line = svc.fit_standard_curve(other, "L1", {"initial_only": True})["curves"]["lines"][0]
    assert other_line["reference_samples"][-1]["reference_value"] is None
    assert not other_line["can_restore_method"]
    reset = svc.curve_action(second, "L1", {"action": "restore_method", "reason": "恢复原曲线"})
    assert reset["curves"]["lines"][0]["snapshots"][-1]["fit"] == before["fit"]
    assert not reset["curves"]["lines"][0]["can_restore_method"]
    third = _next_run(db, first)
    assert svc.fit_standard_curve(third, "L1", {"initial_only": True})["curves"]["lines"][0]["snapshots"][0]["fit"] == before["fit"]
    released = svc.publish_standard_curve(first, "L1", after["id"], "复核")
    assert released["curves"]["lines"][0]["snapshots"][-1]["result_sha256"] == after["result_sha256"]
    assert next(r for r in released["curves"]["results"] if r["sample_name"] == "N1")["calculated_value"] == 9.5
    with db.read() as con:
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not con.execute("PRAGMA foreign_key_check").fetchall()


def test_correction_failure_rolls_back_every_write(tmp_path, monkeypatch):
    db, svc, first, action = _seed(tmp_path)
    def state():
        with db.read() as con:
            return [con.execute("SELECT COUNT(*) FROM " + table).fetchone()[0] for table in
                    ("analysis_curve_actions", "analysis_curve_snapshots", "analysis_curve_adjustment_sets", "audit_events")]
    original = state()
    perfect = [{**action["references"][0], "standard_value": 8.}]
    with pytest.raises(AnalysisError, match="已保留原曲线"):
        svc.curve_action(first, "L1", {**action, "references": perfect})
    assert state() == original
    record = svc.repository._audit
    def reject(db, actor, event, run_id, details):
        if event == "analysis.curve.auto_correct":
            raise RuntimeError("audit failure")
        record(db, actor, event, run_id, details)
    monkeypatch.setattr(svc.repository, "_audit", reject)
    with pytest.raises(RuntimeError, match="audit failure"):
        svc.curve_action(first, "L1", action)
    assert state() == original
