"""Saved detector shifts and signal validity in read-only spectrum previews."""
import json
from types import SimpleNamespace

import pytest

from .test_s16_analysis import seed_legacy_reference_review
from backend.db import Database, utc_now
from backend.modules.analysis import AnalysisError
from backend.modules.analysis.candidate import validate_internal_standard
from backend.modules.analysis.concentration_preview import calculate_preview
from backend.modules.methods import MethodService
from backend.modules.spectrum_calibration import LegacyLineLocator
from backend.modules.spectrum_viewer import SpectrumViewerError, SpectrumViewerService


def test_method_difference_is_advisory_but_incompatible_dispersion_never_moves_a_line(tmp_path):
    database = Database(tmp_path / "layout.sqlite3")
    fixture = seed_legacy_reference_review(database)
    methods = MethodService(database)
    viewer = SpectrumViewerService(database)
    methods.open(fixture["compatible_method"], 0)
    version_id = methods.current()["referenced_version"]["id"]
    for record_id in fixture["raw_records"].values():
        record = f"raw:{record_id}"
        display = viewer.get(record, method_version_id=version_id)
        assert display["method_compatible"] and "旧方法编号为 42" in display["method_notice"]
        assert any(item["element"] == "Zn" for item in display["observation_lines"])
        assert viewer.calibrate(record, 0, "all", None, prior_positions={}, method_version_id=version_id)["positions"]

    methods.open(fixture["incompatible_method"], 0)
    wrong_id = methods.current()["referenced_version"]["id"]
    record_id = fixture["raw_records"]["cdt"]
    record = f"raw:{record_id}"
    with pytest.raises(SpectrumViewerError) as changed:
        viewer.calibrate(record, 0, "all", None, prior_positions={}, method_version_id=version_id)
    assert (changed.value.status_code, changed.value.code) == (409, "spectrum_calibration_method_changed")
    display = viewer.get(record, method_version_id=wrong_id)
    assert not display["method_compatible"] and "CCD 参数不同" in display["method_notice"]
    assert not display["observation_lines"]
    methods.open(fixture["compatible_method"], 0)
    with database.read() as db:
        layout = json.loads(db.execute("SELECT layout_json FROM spectrum_bands WHERE id=?", (record_id,)).fetchone()[0])
    coefficients = layout["ws_cof"]
    for curve, reason in [
        ([*coefficients[:2], coefficients[2] + 5000, *coefficients[3:]], "dispersion_offset"),
        ([*coefficients[:3], 90], "dispersion_slope"),
        ([], "dispersion_missing"),
    ]:
        with database.write() as db:
            db.execute("UPDATE spectrum_bands SET layout_json=? WHERE id=?",
                       (json.dumps({**layout, "ws_cof": curve}), record_id))
        original = viewer.get(record)
        display = viewer.get(record, method_version_id=version_id, reference_offset_points=5)
        assert display["method_compatible"] is False and "仅显示文件谱图" in display["method_notice"]
        assert display["observation_lines"] == [] and display["reference_offset_points"] == 0
        assert display["ccd"] == original["ccd"]
        assert display["ccd"]["points"][902]["value"] == 800
        for scope, positions in [("reference", None), ("all", {"reference-baseline": 500})]:
            with pytest.raises(SpectrumViewerError) as blocked:
                viewer.calibrate(record, 0, scope, None, prior_positions=positions)
            assert blocked.value.code == "spectrum_calibration_layout_incompatible"
            assert blocked.value.status_code == 422 and blocked.value.details["reason"] == reason
        with pytest.raises(SpectrumViewerError) as preview:
            viewer.concentrations(record)
        assert preview.value.code == "spectrum_concentration_layout_incompatible"
        assert preview.value.details["reason"] == reason


@pytest.mark.parametrize("delta", [-7, 6])
def test_raw_and_converted_spectra_share_saved_shift_then_follow_reference(tmp_path, delta):
    database = Database(tmp_path / "shift.sqlite3")
    fixture = seed_legacy_reference_review(database)
    methods = MethodService(database)
    with database.write() as db:
        payload = json.loads(db.execute(
            "SELECT payload_json FROM method_versions WHERE method_id=? AND version=2", (fixture["source_method"],)
        ).fetchone()[0])
        conditions = payload["conditions"]
        geometry = methods.bind_geometry(db, conditions)
        # Saved reference is at 500. The fixture's measured peaks are all +2.
        conditions.update(calculation_profile="legacy_2_0_2", reference_wavelength_nm=geometry.wavelength_at(0, 500 - delta))
        for line in payload["lines"]:
            if line["line_type"] != "baseline":
                center = geometry.locate(line["wavelength_nm"]).point
                line["actual_wavelength_nm"] = geometry.wavelength_at(0, center - delta)
        version_id = db.execute(
            """INSERT INTO method_versions(method_id,version,state,payload_json,validation_errors_json,created_at)
               VALUES (?,3,'published',?,'[]',?)""", (fixture["source_method"], json.dumps(payload), utc_now())
        ).lastrowid
        db.execute("UPDATE methods SET current_version=3 WHERE id=?", (fixture["source_method"],))
        source = {"source_record_id": "raw:20", "source_layout": geometry.prepared_layout()}
        db.execute("""UPDATE acquisition_tasks SET method_version_id=?,method_version=3,simulator_json=?
                      WHERE id=(SELECT task_id FROM acquisition_samples WHERE id=?)""",
                   (version_id, json.dumps(source), fixture["sample"]))
    methods.open(fixture["source_method"], 0)
    viewer = SpectrumViewerService(database)
    for record in [f"sample:{fixture['sample']}", *(f"raw:{i}" for i in fixture["raw_records"].values())]:
        display = viewer.get(record, method_version_id=version_id)
        centers = {line["id"]: line["point_index"] for line in display["observation_lines"]}
        assert centers["reference-baseline"] == 500 and centers["A-none"] == 900
        calibrated = viewer.calibrate(record, 0, "all", None, prior_positions={})
        copper = next(p for p in calibrated["positions"] if p["id"] == "A-none")
        assert (copper["expected_point"], copper["point"]) == (900, 902)
        row = viewer.concentrations(record)["rows"][0]
        assert row["expected_point_index"] == row["point_index"] == 902
        assert row["quantitative_signal"] == pytest.approx(790)
        assert row["concentration"] == pytest.approx(79)
        assert row["range_status"] == "within"

    assert LegacyLineLocator.for_sample({**source, "source_record_id": "sample:20"}, conditions, geometry) is None
    assert LegacyLineLocator.for_sample(source, {**conditions, "calculation_profile": "modern_v1"}, geometry) is None
    assert LegacyLineLocator.for_sample({"source_record_id": "raw:20"}, conditions, geometry).offset == -delta
    cmt = {"source_format": "cmt", "source_layout": source["source_layout"]}
    assert LegacyLineLocator.for_sample(cmt, conditions, geometry).offset == -delta


@pytest.fixture
def preview(monkeypatch):
    monkeypatch.setattr("backend.modules.analysis.concentration_preview.published_line_curves", lambda *_: {})
    conditions = {"calculation_profile": "legacy_2_0_2", "reference_width_points": 9}
    standard = {"id": "IS", "element": "Ge", "enabled": True, "wavelength_nm": 260,
                "line_type": "internal_standard", "background_offset_points": 10}
    line = {"id": "A", "element": "Sn", "enabled": True, "wavelength_nm": 280,
            "line_type": "analysis", "internal_standard_mode": "line", "internal_standard_line_id": "IS",
            "background_offset_points": 10, "standard_points": [
                {"name": f"S{i}", "value": i * 10, "adjusted_intensity": i, "intensity_valid": True}
                for i in range(1, 5)]}
    version = SimpleNamespace(payload={"conditions": conditions, "lines": [standard, line]},
                              version=1, version_id=1, method=SimpleNamespace(name="preview"))
    points = [10.0] * 96
    points[13], points[36], points[64] = 1500, 510, 1010
    positions = {"reference-baseline": (0, 0, 10), "IS": (1, 1, 36), "A": (1, 1, 64)}

    def run(*, observe_frame=False, values_for=lambda *_: points, centers=None):
        return calculate_preview(None, version, lambda item: positions[item["id"]], values_for,
                                 centers, observe_frame=observe_frame)["rows"][0]

    return run, points, conditions, line


@pytest.mark.parametrize("profile", ["legacy_2_0_2", "modern_v1"])
def test_saved_tin_and_internal_centers_search_each_exposure_without_pinning_a_valley(preview, profile):
    run, points, conditions, line = preview
    conditions["calculation_profile"] = profile
    line.update(lower_peak=418.03, scan_width_points=9, exposure_start_frame=3, exposure_end_frame=4)
    centers = {key: {"ccd_index": 1, "turn_index": 1, "point_index": index}
               for key, index in (("IS", 34), ("A", 1147))}
    values = [10.0] * 1200
    values[36], values[1147], values[1150] = 510, 380.03, 1035.41

    def measure():
        return run(centers=centers, values_for=lambda _turn, _ccd, span: values if span == (3, 4) else points)

    row = measure()
    assert row["expected_point_index"] == 1147 and row["point_index"] == 1150
    assert row["peak_found"] and row["raw_intensity"] == pytest.approx(1035.41)
    assert row["concentration"] == pytest.approx(10 * (1035.41 - 10) / (510 - 10))
    # An out-of-window peak and a low center do not constitute a detection.
    values[1150], values[1154] = 10, 1035.41
    missing = measure()
    assert missing["point_index"] == 1147 and not missing["peak_found"]
    assert missing["code"] == "analysis_peak_fallback" and missing["peak_fallback"] == "分析线峰值未达标"
    assert missing["concentration"] == pytest.approx(10 * (380.03 - 10) / (510 - 10))
    assert missing["range_status"] == "below" and "人工确认" in missing["message"]


def test_turn_drift_does_not_cross_turns_and_legacy_extrapolation_is_visible(preview):
    run, points, _, _ = preview
    row = run()
    assert row["expected_point_index"] == 64 and row["concentration"] == pytest.approx(20)
    points[64] = 3010
    high = run()
    assert high["concentration"] == pytest.approx(60)
    assert high["code"] == "analysis_curve_out_of_range" and high["range_status"] == "above"
    assert not high["range_limited"] and "外推" in high["message"] and high["content_status"] == "above"
    points[64] = 410
    low = run()
    assert low["range_status"] == "below" and "低于" in low["message"]
    assert low["concentration"] == pytest.approx(8)
    assert not low["range_limited"] and low["content_status"] == "below"


@pytest.mark.parametrize("profile", ["legacy_2_0_2", "modern_v1"])
def test_invalid_internal_and_missing_analysis_peak_are_distinct(preview, profile):
    run, points, conditions, line = preview
    conditions["calculation_profile"] = profile
    points[36] = 210  # Positive net signal, but below the peak threshold.
    missing = run()
    assert missing["code"] == "analysis_peak_fallback" and missing["peak_found"]
    assert missing["raw_intensity"] == 1010 and missing["concentration"] == pytest.approx(50)
    assert missing["peak_fallback"].startswith("内标") and missing["range_status"] == "above"
    assert run(observe_frame=True)["code"] == "analysis_frame_internal_peak_missing"
    points[64] = 210
    both = run()
    assert not both["peak_found"] and both["concentration"] == pytest.approx(10)
    assert "分析线" in both["peak_fallback"] and "内标" in both["peak_fallback"]
    points[64] = 1010
    points[36] = 510
    points[43:50] = [600] * 7
    weak = run()
    assert weak["code"] == "analysis_internal_standard_missing" and weak["concentration"] is None
    assert run(observe_frame=True)["code"] is None
    points[64] = 210
    own = run()
    assert own["code"] == "analysis_internal_standard_missing" and not own["peak_found"]
    assert own["raw_intensity"] == 210 and own["concentration"] is None
    points[64] = 1010
    line["internal_standard_mode"] = "background"
    points[71:78] = [0] * 7
    assert run()["code"] == "analysis_internal_standard_missing"


def test_internal_standard_is_checked_in_the_analysis_exposure(preview):
    run, points, _, line = preview
    line.update(exposure_start_frame=3, exposure_end_frame=4)
    interval = points.copy()
    interval[36] = 10
    row = run(values_for=lambda _turn, _ccd, span: interval if span == (3, 4) else points)
    assert row["code"] == "analysis_frame_internal_peak_missing" and row["concentration"] is None


def test_frame_observation_keeps_peak_diagnostics_when_quantitation_fails(preview):
    run, points, conditions, line = preview
    conditions["calculation_profile"] = "modern_v1"
    line.update(peak_mode="gaussian", peak_width_points=5)
    points[36] = 10
    points[62:67] = [0, 0, 1010, 0, 0]
    row = run()
    assert row["code"] == "analysis_frame_internal_peak_missing" and row["concentration"] is None
    assert row["point_index"] == 64 and row["raw_intensity"] == 1010
    points[64] = 65535
    assert run(observe_frame=True)["code"] == "analysis_frame_saturated"


def test_manual_peak_still_requires_usable_net_signal():
    line = {"internal_standard_mode": "line", "background_offset_points": 5}
    internal = {"intervention_id": 3, "intervention_action": "accept",
                "intermediates_json": '{"search":{"found":false},"position_source":"manual_review"}',
                "peak_height": 300, "background": 10, "net_signal": 290}
    with pytest.raises(AnalysisError, match="内标线未找到"):
        validate_internal_standard(line, {**internal, "intervention_action": "discard"}, "legacy_2_0_2")
    with pytest.raises(AnalysisError, match="内标线未找到"):
        validate_internal_standard(line, {**internal, "intermediates_json": '{"search":{"found":false}}'}, "legacy_2_0_2")
    validate_internal_standard(line, internal, "legacy_2_0_2")
    with pytest.raises(AnalysisError, match="内标净强度不足"):
        validate_internal_standard(line, {**internal, "background": 300}, "legacy_2_0_2")
