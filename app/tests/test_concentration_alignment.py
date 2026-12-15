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
from backend.modules.spectrum_viewer import SpectrumViewerService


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

    def run(*, observe_frame=False, values_for=lambda *_: points):
        return calculate_preview(None, version, lambda item: positions[item["id"]], values_for,
                                 observe_frame=observe_frame)["rows"][0]

    return run, points, conditions, line


def test_turn_drift_does_not_cross_turns_and_legacy_clamp_stays_visible(preview):
    run, points, _, _ = preview
    row = run()
    assert row["expected_point_index"] == 64 and row["concentration"] == pytest.approx(20)
    points[64] = 3010
    high = run()
    assert high["concentration"] == pytest.approx(40)
    assert high["code"] == "analysis_curve_out_of_range" and high["range_status"] == "above"
    assert high["range_limited"] and "封顶" in high["message"]
    points[64] = 410
    low = run()
    assert low["range_status"] == "below" and "低于" in low["message"]
    assert low["concentration"] == pytest.approx(8)


@pytest.mark.parametrize("profile", ["legacy_2_0_2", "modern_v1"])
def test_invalid_internal_and_missing_analysis_peak_are_distinct(preview, profile):
    run, points, conditions, line = preview
    conditions["calculation_profile"] = profile
    points[36] = 210  # Positive net signal, but below the peak threshold.
    missing = run()
    assert missing["code"] == "analysis_frame_internal_peak_missing" and missing["peak_found"]
    assert missing["raw_intensity"] == 1010 and missing["concentration"] is None
    points[36] = 510
    points[43:50] = [600] * 7
    weak = run()
    assert weak["code"] == "analysis_internal_standard_missing" and weak["concentration"] is None
    assert run(observe_frame=True)["code"] is None
    points[64] = 210
    own = run()
    assert own["code"] == "analysis_frame_peak_missing" and not own["peak_found"]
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
    internal = {"intervention_id": 3, "intermediates_json": '{"search":{"found":false}}',
                "peak_height": 300, "background": 10, "net_signal": 290}
    validate_internal_standard(line, internal, "legacy_2_0_2")
    with pytest.raises(AnalysisError, match="内标净强度不足"):
        validate_internal_standard(line, {**internal, "background": 300}, "legacy_2_0_2")
