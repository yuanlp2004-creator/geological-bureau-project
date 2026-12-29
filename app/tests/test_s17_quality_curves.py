from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

APP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_ROOT))

from backend.runtime import Runtime
from backend.config import AppConfig
from backend.db import Database, utc_now
from backend.modules.acquisition import AcquisitionService
from backend.modules.analysis import AnalysisError, AnalysisService, evaluate_curve, fit_curve, repeat_statistics
from backend.modules.analysis.curve_range import curve_range_status
from backend.modules.analysis.curve_math import _float32
from backend.modules.analysis.control_adaptation import signal_for_value
from backend.modules.methods import MethodService


def review_pending(analysis, run):
    for group in run['quality']['latest_snapshot']['groups']:
        if group['warnings'] and not group['warning_accepted']:
            run = analysis.decide_quality(run['id'], {
                'acquisition_task_id': group['acquisition_task_id'], 'line_id': group['line_id'],
                'sample_group_position': group.get('sample_group_position'), 'action': 'accept', 'reason': '复核测试样品',
            })
    return run


def test_s17_seeded_acquisition_produces_distinct_standard_and_repeat_intensities(tmp_path: Path) -> None:
    database = Database(tmp_path / "s17-seeded-acquisition.sqlite3")
    database.initialize()
    acquisition = AcquisitionService(database)
    methods = MethodService(database)
    with database.write() as db:
        layout = db.execute("SELECT * FROM ccd_layouts WHERE name='default'").fetchone()
        calibration = db.execute("SELECT * FROM dispersion_calibrations WHERE name='default'").fetchone()
        coefficients = json.loads(calibration["coefficients_json"])
        # 此种子回放模板的参考峰和分析峰位于下标 758、874。第 900 点附近只有背景。
        reference = methods._step_to_wave(758.0, coefficients)
        wavelength = methods._step_to_wave(874.0, coefficients)
        line = {
            "id": "seeded-L1",
            "order": 0,
            "line_type": "analysis",
            "element": "Cu",
            "wavelength_nm": wavelength,
            "actual_wavelength_nm": wavelength,
            "enabled": True,
            "scan_width_points": 9,
            "background_offset_points": 0,
            "peak_mode": "max_single_point",
            "peak_width_points": 1,
            "internal_standard_mode": "none",
            "standard_points": [
                {"name": "S1", "value": 1.0, "active": True},
                {"name": "S2", "value": 2.0, "active": True},
                {"name": "S3", "value": 3.0, "active": True},
                {"name": "S4", "value": 4.0, "active": True},
            ],
        }
        conditions = {
            "ccd_layout_id": layout["id"],
            "dispersion_calibration_id": calibration["id"],
            "selected_ccds": [0],
            "calculation_profile": "modern_v1",
            "reference_wavelength_nm": reference,
            "actual_reference_wavelength_nm": reference,
        }
        payload = {"payload_schema": "method-v2-lines", "conditions": conditions, "lines": [line]}
        now = utc_now()
        method_id = int(
            db.execute(
                (
                    "INSERT INTO methods(name, description, work_type, status, current_version, "
                    "created_at, updated_at) VALUES ('S17 种子回归', '', 'spectral', 'active', 1, ?, ?)"
                ),
                (now, now),
            ).lastrowid
        )
        version_id = int(
            db.execute(
                (
                    "INSERT INTO method_versions(method_id, version, state, payload_json, "
                    "validation_errors_json, created_at) VALUES (?, 1, 'published', ?, '[]', ?)"
                ),
                (method_id, json.dumps(payload, ensure_ascii=False, separators=(",", ":")), now),
            ).lastrowid
        )

    sample_ids: list[int] = []
    for offset, name in enumerate(("S1", "S2", "S3", "S4", "QA-1")):
        task = acquisition.create_task(
            {
                "task_kind": "sample",
                "name": f"seeded-{name}",
                "method_id": method_id,
                "method_version": 1,
                "sample_name": name,
                "sample_kind": "standard" if name.startswith("S") else "test",
                "ccd_indices": [0],
                "repeat_count": 3 if name == "QA-1" else 1,
                "burn_frame_count": 3,
                "dark_frame_count": 1,
                "pre_excitation_seconds": 0,
                "seed": 101 + offset,
            }
        )
        current = acquisition.start(task["id"])
        for _ in range(24):
            if current["status"] == "completed":
                break
            current = acquisition.step(task["id"])
        assert current["status"] == "completed"
        sample_ids.extend(int(sample["id"]) for sample in current["samples"])

    analysis = Runtime(AppConfig(data_dir=database.path.parent), database=database).analysis_service()
    run = analysis.start(
        analysis.create_run(
            {
                "name": "S17 种子端到端回归",
                "acquisition_sample_ids": sample_ids,
                "method_version_id": version_id,
                "calculation_profile": "modern_v1",
            }
        )["id"]
    )
    for _ in range(32):
        if run["status"] == "completed":
            break
        run = analysis.step(run["id"])
    assert run["status"] == "completed"

    analysis_results = [item for item in run["line_results"] if item["line_id"] == "seeded-L1"]
    assert all(item["intermediates"]["search"]["found"] for item in analysis_results)
    standards = [item["quantitative_signal"] for item in analysis_results if item["sample_position"] < 4]
    qa_repeats = [item["quantitative_signal"] for item in analysis_results if item["sample_position"] >= 4]
    assert len(set(standards)) == 4
    assert len(set(qa_repeats)) == 3

    quality = analysis.build_quality(run["id"])
    points = quality["curves"]["lines"][0]["workspace"]["points"]
    assert [point["name"] for point in points] == ["S1", "S2", "S3", "S4"]
    assert all(point["original_intensity"] is not None for point in points)
    assert len({point["original_intensity"] for point in points}) == 4
    # FIX-08: continue the real simulated acquisition chain through generic viewing and reporting.
    from backend.modules.spectrum_viewer import SpectrumViewerService

    viewer = SpectrumViewerService(database)
    assert len(viewer.get(f"sample:{sample_ids[-1]}")["ccd"]["points"]) == 2048
    review_pending(analysis, quality)
    fitted = analysis.fit_standard_curve(run["id"], "seeded-L1", {})
    snapshot = fitted["curves"]["lines"][0]["snapshots"][-1]
    analysis.publish_standard_curve(run["id"], "seeded-L1", snapshot["id"], "integrated verification")
    analysis.merge_results(run["id"], "integrated verification")
    reports = Runtime(AppConfig(data_dir=database.path.parent), database=database).reports_service()
    report = reports.create({"analysis_run_ids": [run["id"]]})
    assert report["model"]["rows"][0]["sample_name"] == "QA-1"
    assert "QA-1" in reports.preview(report["id"])
    reports.confirm(report["id"])
    exported = reports.export(
        report["id"], {"format": "pdf", "output_directory": str(tmp_path / "reports"), "filename": "chain"}
    )
    assert Path(exported["path"]).read_bytes().startswith(b"%PDF-")


def _seed_completed_run(database: Database, *, payload_transform=None, calculation_profile="modern_v1",
                        sample_specs=None, split_normal_repeats=False) -> tuple[int, int]:
    database.initialize()
    with database.write() as db:
        layout_id = int(db.execute("SELECT id FROM ccd_layouts WHERE name='default'").fetchone()[0])
        profile_id = int(db.execute("SELECT id FROM device_profiles ORDER BY id LIMIT 1").fetchone()[0])
        now = utc_now()
        line = {
            "id": "L1",
            "order": 1,
            "line_type": "analysis",
            "element": "Cu",
            "wavelength_nm": 324.754,
            "actual_wavelength_nm": 324.754,
            "enabled": True,
            "fit_mode": "linear",
            "coordinate_type": "normal",
            "unit": "ug/g",
            "valid_range_min": 0.0,
            "valid_range_max": 100.0,
            "standard_points": [
                {"name": "S1", "value": 5.0, "active": True},
                {"name": "S2", "value": 8.0, "active": True},
                {"name": "S3", "value": 11.0, "active": True},
                {"name": "S4", "value": 14.0, "active": True},
            ],
        }
        conditions = {"maximum_id_deviation": 1.0, "rsd_enabled": True, "rsd_threshold": 1.0}
        payload = {"payload_schema": "method-v2-lines", "conditions": conditions, "lines": [line]}
        if payload_transform:
            payload = payload_transform(payload)
        method_id = int(
            db.execute(
                (
                    "INSERT INTO methods(name, description, work_type, status, current_version, "
                    "created_at, updated_at) VALUES ('S17 测试方法', '', 'spectral', 'active', 1, ?, ?)"
                ),
                (now, now),
            ).lastrowid
        )
        version_id = int(
            db.execute(
                (
                    "INSERT INTO method_versions(method_id, version, state, payload_json, "
                    "validation_errors_json, created_at) VALUES (?, 1, 'published', ?, '[]', ?)"
                ),
                (method_id, json.dumps(payload, ensure_ascii=False, separators=(",", ":")), now),
            ).lastrowid
        )
        sample_specs = sample_specs if sample_specs is not None else {
            "S1": [0.98, 1.00, 1.02],
            "S2": [1.98, 2.00, 2.02],
            "S3": [2.98, 3.00, 3.02],
            "S4": [3.98, 4.00, 4.02],
            "N1": [2.49, 2.51],
        }
        run_samples: list[tuple[int, str, float]] = []
        for task_index, (sample_name, values) in enumerate(sample_specs.items()):
            task_id = int(
                db.execute(
                    (
                        "INSERT INTO acquisition_tasks(task_kind, name, status, device_profile_id, "
                        "ccd_layout_id, method_version_id, method_id, method_version, sample_name, "
                        "sample_kind, naming_mode, storage_mode, repeat_count, burn_frame_count, "
                        "dark_frame_count, countdown_seconds, countdown_remaining, "
                        "pre_excitation_seconds, sampling_period_seconds, burn_cycle_seconds, "
                        "dark_cycle_seconds, ccd_indices_json, created_at, updated_at) VALUES ('sample', "
                        "?, 'completed', ?, ?, ?, ?, 1, ?, ?, 'pre_recorded', 'averaged', ?, 1, 0, 0, 0, "
                        "0, 1, 1, 1, '[0]', ?, ?)"
                    ),
                    (
                        f"task-{task_index}",
                        profile_id,
                        layout_id,
                        version_id,
                        method_id,
                        sample_name,
                        "standard" if sample_name.startswith("S") else "normal",
                        len(values),
                        now,
                        now,
                    ),
                ).lastrowid
            )
            for repeat_index, value in enumerate(values):
                sample_id = int(
                    db.execute(
                        (
                            "INSERT INTO acquisition_samples(task_id, repeat_index, sample_name_original, "
                            "sample_name, sample_kind, storage_mode, status, finalized, result_sha256, "
                            "created_at, completed_at, updated_at) VALUES (?, ?, ?, ?, ?, 'averaged', "
                            "'completed', 1, ?, ?, ?, ?)"
                        ),
                        (
                            task_id,
                            repeat_index,
                            sample_name,
                            sample_name,
                            "standard" if sample_name.startswith("S") else "normal",
                            hashlib.sha256(f"{sample_name}-{repeat_index}".encode()).hexdigest(),
                            now,
                            now,
                            now,
                        ),
                    ).lastrowid
                )
                run_samples.append((sample_id, sample_name, value))
        snapshot = {"method_version_id": version_id, "samples": [item[0] for item in run_samples]}
        if split_normal_repeats:
            entries = [{"name": name, "repeats": len(values)} for name, values in sample_specs.items() if name != "N1"]
            entries.extend({"name": "N1", "repeats": 1} for _ in sample_specs["N1"])
            positions = [(group, repeat, entry["name"]) for group, entry in enumerate(entries)
                         for repeat in range(entry["repeats"])]
            snapshot["samples"] = [
                {"id": sample_id, "sample_group_position": group, "numbered_repeat_index": repeat,
                 "numbered_kind": "standard" if name.startswith("S") else "normal"}
                for (sample_id, _, _), (group, repeat, name) in zip(run_samples, positions)
            ]
            snapshot["sample_numbering"] = {"source_sample_ids": [item[0] for item in run_samples], "entries": entries}
        run_id = int(
            db.execute(
                (
                    "INSERT INTO analysis_runs(name, status, method_id, method_version_id, "
                    "method_version, calculation_profile, slow_mode, intervention_timeout_seconds, "
                    "current_sample_position, current_line_position, input_snapshot_json, "
                    "input_sha256, result_sha256, created_at, updated_at, started_at, completed_at) "
                    "VALUES ('S17 完成批次', 'completed', ?, ?, 1, ?, 0, 300, ?, 0, ?, ?, ?, "
                    "?, ?, ?, ?)"
                ),
                (
                    method_id,
                    version_id,
                    calculation_profile,
                    len(run_samples),
                    json.dumps(snapshot),
                    hashlib.sha256(json.dumps(snapshot).encode()).hexdigest(),
                    "s16-result",
                    now,
                    now,
                    now,
                    now,
                ),
            ).lastrowid
        )
        for position, (sample_id, sample_name, signal) in enumerate(run_samples):
            db.execute(
                (
                    "INSERT INTO analysis_run_samples(run_id, position, acquisition_sample_id, "
                    "sample_name, input_sha256, result_matrix_json, result_sha256, completed_at) "
                    "VALUES (?, ?, ?, ?, ?, '[]', ?, ?)"
                ),
                (run_id, position, sample_id, sample_name, f"input-{position}", f"sample-result-{position}", now),
            )
            source = {"position": position, "signal": signal}
            db.execute(
                (
                    "INSERT INTO analysis_line_results(run_id, sample_position, line_position, "
                    "line_id, line_type, element, wavelength_nm, ccd_index, expected_position, "
                    "peak_position, peak_height, background, net_signal, quantitative_signal, "
                    "calculation_profile, intermediates_json, result_sha256, created_at) VALUES (?, "
                    "?, 0, 'L1', 'analysis', 'Cu', 324.754, 0, 100, 100, ?, 0, ?, ?, ?, "
                    "'{}', ?, ?)"
                ),
                (
                    run_id,
                    position,
                    signal,
                    signal,
                    signal,
                    calculation_profile,
                    hashlib.sha256(json.dumps(source).encode()).hexdigest(),
                    now,
                ),
            )
    return run_id, version_id


def test_numbering_keeps_groups_from_the_same_task_distinct_in_results_and_reports(tmp_path):
    database = Database(tmp_path / "numbered.sqlite3")
    run_id, _ = _seed_completed_run(database, split_normal_repeats=True)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    service = runtime.analysis_service()
    run = service.build_quality(run_id)
    normal = [group for group in run["quality"]["latest_snapshot"]["groups"] if group["sample_name"] == "N1"]
    assert [group["sample_group_position"] for group in normal] == [4, 5]
    assert normal[0]["acquisition_task_id"] == normal[1]["acquisition_task_id"]
    run = service.decide_quality(run_id, {"acquisition_task_id": normal[0]["acquisition_task_id"],
        "sample_group_position": 4, "line_id": "L1", "action": "accept", "reason": "接受该组"})
    assert [group['warning_accepted'] for group in run['quality']['latest_snapshot']['groups']
            if group['sample_name'] == 'N1'] == [True, False]
    review_pending(service, run)
    run = service.fit_standard_curve(run_id, "L1", {"reason": "拟合编号批次"})
    curve_id = run["curves"]["lines"][0]["snapshots"][-1]["id"]
    service.publish_standard_curve(run_id, "L1", curve_id, "发布编号批次")
    run = service.merge_results(run_id, "合并编号批次")
    rows = run["curves"]["merges"][-1]["results"]
    assert [(row["sample_name"], row["sample_group_position"]) for row in rows] == [("N1", 4), ("N1", 5)]
    with database.read() as db:
        model = runtime.reports_service()._build_model(db, [run_id], "standard", {})
    assert {row["sample_id"] for row in model["rows"]} == {f"{run_id}:4", f"{run_id}:5"}


def seed_legacy_standard_curve(database: Database) -> tuple[int, int]:
    intensities = [.428, .611, .900, 1.584, 3.140, 5.241, 8.005, 10.847, 11.295]
    concentrations = [2.1, 5.1, 10.5, 20.5, 50, 100, 200, 500, 1000]
    def legacy_boron(payload):
        payload["lines"][0].update(
            element="B", wavelength_nm=249.7733, actual_wavelength_nm=249.7733,
            coordinate_type="logarithmic",
            standard_points=[{"name": f"S{i}", "value": value, "active": True}
                             for i, value in enumerate(concentrations, 1)],
        )
        return payload

    return _seed_completed_run(
        database, payload_transform=legacy_boron, calculation_profile="legacy_2_0_2",
        sample_specs={**{f"S{i}": [value] for i, value in enumerate(intensities, 1)}, "N1": [2.5]},
    )


def test_legacy_standard_list_matches_screenshot_and_uses_raw_fit(tmp_path: Path) -> None:
    database = Database(tmp_path / "legacy-standard-curve.sqlite3")
    run_id, _ = seed_legacy_standard_curve(database)
    service = Runtime(AppConfig(data_dir=tmp_path), database=database).analysis_service()
    service.build_quality(run_id)
    run = service.fit_standard_curve(run_id, "L1", {})
    snapshot = run["curves"]["lines"][0]["snapshots"][-1]
    rows = snapshot["diagnostics"]["points"]
    # The screenshot only exposes intensities rounded to three decimals.
    assert [item["calculated_value"] for item in rows] == pytest.approx(
        [2.397, 4.296, 8.109, 20.510, 63.077, 146.259, 293.060, 482.581, 515.690], abs=.06
    )
    assert [item["relative_error_percent"] for item in rows] == pytest.approx(
        [-14.16, 15.76, 22.77, -.05, -26.15, -46.26, -46.53, 3.48, 48.43], abs=.10
    )
    assert snapshot["diagnostics"]["correlation"] == pytest.approx(.910176, abs=.00001)
    assert [row["sample_name"] for row in snapshot["diagnostics"]["sample_preview"]] == ["N1"]

    # Keep the historical snapshot and test inactive standards above the fitted range.
    run = service.curve_action(run_id, "L1", {"action": "adjust", "point_index": 8, "adjusted_intensity": 200,
                                             "reason": "test raw standard evaluation"})
    run = service.curve_action(run_id, "L1", {"action": "set_active", "point_index": 8, "active": False,
                                             "reason": "test active-only correlation"})
    run = service.fit_standard_curve(run_id, "L1", {})
    before, after = run["curves"]["lines"][0]["snapshots"]
    assert before["result_sha256"] == snapshot["result_sha256"]
    assert after["fit"]["legacy_maximum_content"] == 1000
    assert not after["diagnostics"]["points"][-1]["active"]
    assert after["diagnostics"]["points"][-1]["calculated_value"] > 1000
    assert after["chart"][-1]["value"] > 1000
    assert evaluate_curve(after["fit"], 200, "logarithmic") == pytest.approx(
        after["diagnostics"]["points"][-1]["calculated_value"], rel=1e-6)

    import pymupdf
    for mode in ("text", "image"):
        html = service.curve_preview(run_id, after["id"], mode)
        assert "参与拟合 8" in html and "停用 1" in html
        pdf, _ = service.print_curve(run_id, after["id"], mode)
        with pymupdf.open(stream=pdf, filetype="pdf") as document:
            page = document[0]
            text = page.get_text()
            assert "参与拟合 8" in text and "停用 1" in text
            if mode == "text":
                assert "未参与" in text and "未参与" in html
            else:
                assert html.count("class='inactive'") == 1
                markers = [path for path in page.get_drawings() if len(path["items"]) == 4
                           and all(item[0] == "c" for item in path["items"])]
                assert len(markers) == 9 and sum(marker["fill"] is None for marker in markers) == 1


def test_range_diagnostics_follow_legacy_single_precision_and_preserve_values():
    # An unconstrained least-squares line need not pass through its last standard.
    fit = fit_curve([1, 2, 3, 4], [1, 3, 5, 5.1], "linear", "logarithmic",
                    calculation_profile="legacy_2_0_2")
    def check(x):
        y = evaluate_curve(fit, x, "logarithmic")
        return y, curve_range_status(fit, x, "logarithmic", y)

    at_end, end = check(4)
    assert at_end > 5.1
    assert end["range_status"] == "within" and end["content_status"] == "above"
    assert not end["range_limited"]
    # More than one Single ULP but less than the former blanket tolerance.
    above, upper = check(4.000002)
    assert above > at_end
    assert upper["range_status"] == "above" and not upper["range_limited"]
    assert upper["content_status"] == "above" and upper["range_label"] == "高于上限"
    assert upper["range_min"] == pytest.approx(1) and upper["range_max"] == pytest.approx(4)
    _, lower = check(0.2)
    assert lower["range_status"] == "below" and not lower["range_limited"]
    modern = fit_curve([1, 2, 3, 4], [1, 2, 3, 4], "linear")
    extrapolated = evaluate_curve(modern, 8)
    flags = curve_range_status(modern, 8, "normal", extrapolated)
    assert extrapolated == pytest.approx(8)
    assert flags["range_status"] == "above" and not flags["range_limited"]


@pytest.mark.parametrize("signal, historical, expected", [(100, 16, 100), (1, _float32(1 / 3), -1.7)])
def test_old_curve_keeps_historical_limits_only_on_stored_replacements(signal, historical, expected):
    fit = fit_curve([10, 20, 30, 40], [1, 4, 9, 16], "quadratic", calculation_profile="legacy_2_0_2")
    old = curve_range_status(fit, signal, "normal", historical, stored=True)
    assert old["range_limited"] and ("封顶" if signal == 100 else "限低") in old["range_label"]
    actual = evaluate_curve(fit, signal)
    assert actual == pytest.approx(expected)
    assert not curve_range_status(fit, signal, "normal", actual, stored=True)["range_limited"]


@pytest.mark.parametrize("profile", ["legacy_2_0_2", "modern_v1"])
def test_extreme_log_extrapolation_reports_numeric_overflow(profile):
    fit = fit_curve([1, 2, 3, 4], [1, 2, 3, 4], "linear", "logarithmic", calculation_profile=profile)
    fit.pop("normalized", None)
    fit["coefficients"] = [0, 1000, 0, 0]
    with pytest.raises(AnalysisError) as exc:
        evaluate_curve(fit, 8, "logarithmic")
    assert exc.value.code == "analysis_curve_result_invalid"


def test_unbounded_results_follow_curve_preview_to_report_reader(tmp_path):
    from backend.modules.analysis.report_inputs import AnalysisReportReader
    database = Database(tmp_path / "range.sqlite3")
    run_id, _ = _seed_completed_run(database, calculation_profile="legacy_2_0_2", sample_specs={
        "S1": [1.], "S2": [2.], "S3": [3.], "S4": [4.], "N1": [8.],
    })
    service = Runtime(AppConfig(data_dir=tmp_path), database=database).analysis_service()
    service.build_quality(run_id)
    fitted = service.fit_standard_curve(run_id, "L1", {"reason": "复核外推"})
    curve = fitted["curves"]["lines"][0]["snapshots"][-1]
    assert curve["fit"]["extrapolation"] == "unbounded_v1"
    preview = curve["diagnostics"]["sample_preview"][0]
    assert not preview["range_limited"] and preview["calculated_value"] == pytest.approx(26)
    service.publish_standard_curve(run_id, "L1", curve["id"], "发布范围测试")
    curves = service.merge_results(run_id, "合并范围测试")["curves"]
    result = next(row for row in curves["results"] if not row["is_standard"])
    merged = curves["merges"][-1]["results"][0]["values"][0]
    with database.read() as db:
        report = AnalysisReportReader(db, MethodService(database)).latest_results(run_id).rows()
    for row in [preview, result, merged, report[0]["values"][0]]:
        assert row["range_status"] == "above" and row["range_label"] == "高于上限"
        assert row["content_status"] == "above" and not row["range_limited"]
        assert row.get("calculated_value", row.get("value")) == pytest.approx(26)


def test_s17_repeat_statistics_boundaries() -> None:
    assert repeat_statistics([]) == {
        "effective_count": 0,
        "mean": None,
        "minimum": None,
        "maximum": None,
        "range": None,
        "stddev": None,
        "rsd": None,
        "id": None,
    }
    assert repeat_statistics([4.0]) == {
        "effective_count": 1,
        "mean": 4.0,
        "minimum": 4.0,
        "maximum": 4.0,
        "range": 0.0,
        "stddev": 0.0,
        "rsd": 0.0,
        "id": 0.0,
    }
    stats = repeat_statistics([1.0, 2.0, 3.0])
    assert stats["mean"] == 2.0 and stats["stddev"] == 1.0 and stats["range"] == 2.0
    assert stats["rsd"] == 50.0 and stats["id"] == pytest.approx(21.7147 * 1.0986122886681098)
    assert repeat_statistics([-1.0, 1.0])["id"] == 999.0


def test_s17_four_fits_coordinates_and_failure_boundaries() -> None:
    golden = json.loads(
        (APP_ROOT.parent / "docs" / "acceptance-reports" / "S00" / "baseline" / "golden" / "legacy-curve-fit.json").read_text(encoding="utf-8")
    )
    for case in golden["least_squares_cases"]:
        fit = fit_curve(case["x"], case["y"], case["mode"])
        assert fit["coefficients"] == pytest.approx(case["expected_coefficients_c0_to_c3_float32"], abs=1e-5)
        assert evaluate_curve(fit, 2.5) == pytest.approx(case["expected_at_2_5"], abs=1e-5)
    spline_case = golden["natural_spline_case"]
    spline = fit_curve(spline_case["x"], spline_case["y"], "spline")
    assert spline["second_derivatives"] == pytest.approx(spline_case["second_derivatives"], abs=1e-5)
    for item in spline_case["evaluations"]:
        assert evaluate_curve(spline, item["x"]) == pytest.approx(item["expected_y_float32"], abs=1e-5)
    log_fit = fit_curve([1, 10, 100, 1000], [10, 100, 1000, 10000], "linear", "logarithmic")
    assert evaluate_curve(log_fit, 50, "logarithmic") == pytest.approx(500, rel=1e-6)
    with pytest.raises(AnalysisError, match="至少需要 4"):
        fit_curve([1, 2, 3], [1, 2, 3], "linear")
    with pytest.raises(AnalysisError) as duplicate:
        fit_curve([1, 1, 2, 3], [1, 2, 3, 4], "spline")
    assert duplicate.value.code == "analysis_curve_duplicate_x"
    with pytest.raises(AnalysisError) as nonpositive:
        fit_curve([0, 1, 2, 3], [1, 2, 3, 4], "linear", "logarithmic")
    assert nonpositive.value.code == "analysis_curve_log_nonpositive"
    with pytest.raises(AnalysisError) as ill_conditioned:
        fit_curve([1e12, 1e12 + 1, 1e12 + 2, 1e12 + 3], [1, 2, 3, 4], "cubic")
    assert ill_conditioned.value.code == "analysis_curve_ill_conditioned"


@pytest.mark.parametrize("mode", ["quadratic", "cubic"])
def test_curve_units_and_legacy_duplicate_lower_interval(tmp_path, mode):
    for scale in (.001, 500., 12000.):
        xs = [i * scale for i in range(1, 5)]
        fit = fit_curve(xs, [5, 8, 11, 14], mode)
        assert fit["x"] == xs
        assert evaluate_curve(fit, scale * 2.5) == pytest.approx(9.5)
    database = Database(tmp_path / "duplicate.sqlite3")
    run_id, _ = _seed_completed_run(database, calculation_profile="legacy_2_0_2", sample_specs={
        "S1": [100.], "S2": [100.], "S3": [300.], "S4": [400.], "N1": [90.],
    })
    service = Runtime(AppConfig(data_dir=tmp_path), database=database).analysis_service()
    service.build_quality(run_id)
    with pytest.raises(AnalysisError) as duplicate:
        service.fit_standard_curve(run_id, "L1", {"fit_mode": mode})
    assert duplicate.value.code == "analysis_curve_duplicate_x"
    assert not service.run(run_id)["curves"]["lines"][0]["snapshots"]


def test_shifted_cubic_uses_stable_coordinates_for_reports_and_inversion(tmp_path):
    xs = [45000., 46000., 47000., 48000.]
    ys = [.01, 1., 10., 100.]
    def configure(payload):
        line = payload["lines"][0]
        line["fit_mode"] = "cubic"
        for point, y in zip(line["standard_points"], ys, strict=True):
            point["value"] = y
        return payload

    database = Database(tmp_path / "offset.sqlite3")
    run_id, version = _seed_completed_run(database, payload_transform=configure,
        sample_specs={**{f"S{i}": [x] for i, x in enumerate(xs, 1)}, "N1": [45000.], "N2": [45500.]})
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    service = runtime.analysis_service()
    service.build_quality(run_id)
    snapshot = service.fit_standard_curve(run_id, "L1", {"initial_only": True})["curves"]["lines"][0]["snapshots"][0]
    fit = service.curve_evaluators([snapshot["id"]], version, "modern_v1")["L1"]["fit"]
    assert [evaluate_curve(fit, x) for x in xs] == ys
    assert evaluate_curve(fit, 45500.) == pytest.approx(4.065625, abs=1e-11)
    assert evaluate_curve(fit, 47001.) == pytest.approx(10.037375512165, abs=1e-11)
    with pytest.raises(AnalysisError, match="不单调"):
        signal_for_value(fit, 2., "normal")
    service.publish_standard_curve(run_id, "L1", snapshot["id"], "核对高强度")
    service.merge_results(run_id, "核对高强度")
    reports = runtime.reports_service()
    report = reports.create({"analysis_run_ids": [run_id]})
    rows = {row["sample_name"]: row for row in report["model"]["rows"]}
    assert rows["N1"]["display_value"] == "0.01" and rows["N1"]["content_status"] == "within"
    assert rows["N2"]["display_value"] == "4.07"
    assert reports.confirm(report["id"])["status"] == "confirmed"
    monotonic = fit_curve(xs, [.01, 1.01, 8.01, 27.01], "cubic")
    assert signal_for_value(monotonic, .135, "normal") == pytest.approx(45500.)
    log_curve = fit_curve(xs, [.01, .02, .04, .08], "cubic", "logarithmic")
    assert signal_for_value(log_curve, .01, "logarithmic") == pytest.approx(xs[0])
    assert signal_for_value(log_curve, .08, "logarithmic") == pytest.approx(xs[-1])
    with pytest.raises(AnalysisError, match="超出标定区间"):
        signal_for_value(log_curve, .08000001, "logarithmic")
    # 超定回归保留真实残差。已保存的旧曲线缺少中心化字段，继续用原系数。
    regression = fit_curve(xs, ys, "linear")
    assert evaluate_curve(regression, xs[0]) != pytest.approx(ys[0])
    assert evaluate_curve({"kind": "polynomial", "coefficients": [2., .001, 0., 0.]}, 45000.) == 47.


def test_s17_quality_adjust_fit_publish_merge_and_print_replay(tmp_path: Path) -> None:
    database = Database(tmp_path / "s17.sqlite3")
    run_id, _ = _seed_completed_run(database)
    service = Runtime(AppConfig(data_dir=database.path.parent), database=database).analysis_service()
    run = service.build_quality(run_id)
    assert run["quality"]["latest_snapshot"]["publishable"] is False
    s1 = next(item for item in run["quality"]["latest_snapshot"]["groups"] if item["sample_name"] == "S1")
    assert s1["statistics"]["effective_count"] == 3 and s1["warnings"]
    reviewed_snapshot_id = run['quality']['latest_snapshot']['id']
    run = service.fit_standard_curve(run_id, 'L1', {})
    fit = run['curves']['lines'][0]['snapshots'][-1]
    assert not fit['publishable']
    with pytest.raises(AnalysisError) as unresolved:
        service.publish_standard_curve(run_id, 'L1', fit['id'], '尝试发布未确认的曲线')
    assert unresolved.value.code == 'analysis_curve_qc_unresolved'
    run = service.decide_quality(
        run_id,
        {
            "acquisition_task_id": s1["acquisition_task_id"],
            "line_id": "L1",
            "action": "accept",
            "line_result_id": None,
            "reason": "复核重复波动后接受",
        },
    )
    assert (
        next(item for item in run["quality"]["latest_snapshot"]["groups"] if item["sample_name"] == "S1")[
            "warning_accepted"
        ]
        is True
    )
    member_ids = [item["line_result_id"] for item in s1["members"]]
    for member_id in member_ids:
        run = service.decide_quality(
            run_id,
            {
                "acquisition_task_id": s1["acquisition_task_id"],
                "line_id": "L1",
                "action": "exclude",
                "line_result_id": member_id,
                "reason": "边界测试剔除",
            },
        )
    s1_empty = next(item for item in run["quality"]["latest_snapshot"]["groups"] if item["sample_name"] == "S1")
    assert s1_empty["statistics"]["effective_count"] == 0 and run["quality"]["latest_snapshot"]["publishable"] is False
    with pytest.raises(AnalysisError) as no_fit:
        service.fit_standard_curve(run_id, "L1", {"reason": "无有效重复时拟合"})
    assert no_fit.value.code == "analysis_curve_points_insufficient"
    for member_id in member_ids:
        run = service.decide_quality(
            run_id,
            {
                "acquisition_task_id": s1["acquisition_task_id"],
                "line_id": "L1",
                "action": "restore",
                "line_result_id": member_id,
                "reason": "恢复原始重复",
            },
        )
    restored = next(item for item in run['quality']['latest_snapshot']['groups'] if item['sample_name'] == 'S1')
    assert restored['warnings'] and not restored['warning_accepted']
    assert run["quality"]["latest_snapshot"]["publishable"] is False
    with pytest.raises(AnalysisError) as changed:
        service.decide_quality(run_id, {'acquisition_task_id': s1['acquisition_task_id'], 'line_id': 'L1',
                                       'qc_snapshot_id': reviewed_snapshot_id, 'action': 'accept', 'reason': '旧组快照'})
    assert changed.value.code == 'analysis_qc_review_changed'
    run = review_pending(service, run)
    assert run["quality"]["latest_snapshot"]["publishable"] is True
    points = run["curves"]["lines"][0]["workspace"]["points"]
    assert [(point["name"], point["original_intensity"]) for point in points] == [
        ("S1", 1.0),
        ("S2", 2.0),
        ("S3", 3.0),
        ("S4", 4.0),
    ]

    run = service.curve_action(
        run_id, "L1", {"action": "adjust", "point_index": 1, "adjusted_intensity": 2.05, "reason": "标准点图形复核"}
    )
    assert run["curves"]["lines"][0]["workspace"]["points"][1]["original_intensity"] == 2.0
    assert run["curves"]["lines"][0]["workspace"]["points"][1]["adjusted_intensity"] == 2.05
    run = service.fit_standard_curve(
        run_id, "L1", {"fit_mode": "quadratic", "coordinate_type": "normal", "reason": "二次拟合"}
    )
    first_snapshot = run["curves"]["lines"][0]["snapshots"][-1]
    with database.read() as db:
        adjustment = db.execute(
            "SELECT fit_mode, coordinate_type, points_json FROM analysis_curve_adjustment_sets WHERE id=?",
            (first_snapshot["adjustment_set_id"],),
        ).fetchone()
        assert adjustment["fit_mode"] == "quadratic" and adjustment["coordinate_type"] == "normal"
        assert json.loads(adjustment["points_json"]) == first_snapshot["points"]
    run = service.publish_standard_curve(run_id, "L1", first_snapshot["id"], "发布首个有效快照")
    assert run["curves"]["lines"][0]["active_curve_snapshot_id"] == first_snapshot["id"]
    n1 = next(
        item
        for item in run["curves"]["results"]
        if item["curve_snapshot_id"] == first_snapshot["id"] and item["sample_name"] == "N1"
    )
    assert n1["effective_count"] == 2 and n1["calculated_value"] == pytest.approx(
        evaluate_curve(first_snapshot["fit"], 2.5), rel=1e-9
    )
    run = service.merge_results(run_id, "保存当前谱线合并结果")
    merge = run["curves"]["merges"][-1]
    assert merge["curve_snapshot_ids"] == [first_snapshot["id"]]
    assert merge["results"][0]["values"][0]["curve_snapshot_id"] == first_snapshot["id"]
    with database.read() as db:
        decisions = {item['id'] for item in run['quality']['decisions']}
        audited = {json.loads(row['details_json'])['decision_id'] for row in db.execute(
            "SELECT details_json FROM audit_events WHERE target_type='analysis' AND target_id=? "
            "AND action IN ('analysis.qc.accept', 'analysis.qc.exclude', 'analysis.qc.restore')", (run_id,)
        )}
        assert audited == decisions

    for mode in ("text", "image"):
        html = service.curve_preview(run_id, first_snapshot["id"], mode)
        assert f"曲线快照 #{first_snapshot['id']}" in html
        assert first_snapshot["result_sha256"] not in html and "SHA-256" not in html
        assert "<details" not in html and "曲线详情" not in html
    pdf, metadata = service.print_curve(run_id, first_snapshot["id"], "image")
    assert pdf.startswith(b"%PDF") and hashlib.sha256(pdf).hexdigest() == metadata["sha256"]
    replay_pdf, replay_metadata = service.print_curve(run_id, first_snapshot["id"], "image")
    assert replay_pdf == pdf and replay_metadata["sha256"] == metadata["sha256"]
    with database.read() as db:
        saved = db.execute(
            "SELECT content_blob, content_sha256 FROM analysis_curve_print_jobs WHERE id=?", (metadata["job_id"],)
        ).fetchone()
        assert bytes(saved["content_blob"]) == pdf and saved["content_sha256"] == metadata["sha256"]
    with pytest.raises(sqlite3.IntegrityError):
        with database.write() as db:
            db.execute(
                "UPDATE analysis_curve_snapshots SET result_sha256='changed' WHERE id=?", (first_snapshot["id"],)
            )

    run = service.curve_action(
        run_id, "L1", {"action": "set_active", "point_index": 3, "active": False, "reason": "停用边界"}
    )
    with pytest.raises(AnalysisError) as insufficient:
        service.fit_standard_curve(run_id, "L1", {"reason": "有效点不足"})
    assert insufficient.value.code == "analysis_curve_points_insufficient"
    assert service.run(run_id)["curves"]["lines"][0]["active_curve_snapshot_id"] == first_snapshot["id"]
    run = service.curve_action(run_id, "L1", {"action": "restore_all", "reason": "全部恢复"})
    assert all(
        item["adjusted_intensity"] == item["original_intensity"] and item["active"] == item["original_active"]
        for item in run["curves"]["lines"][0]["workspace"]["points"]
    )


@pytest.mark.parametrize("operation", ["quality", "fit", "print"])
def test_analysis_composed_services_roll_back_with_audit_failure(tmp_path, monkeypatch, operation):
    database = Database(tmp_path / "analysis-rollback.sqlite3")
    run_id, _ = _seed_completed_run(database)
    service = Runtime(AppConfig(data_dir=database.path.parent), database=database).analysis_service()
    service.build_quality(run_id)
    fitted = service.fit_standard_curve(run_id, "L1", {"reason": "prepare rollback test"})
    snapshot_id = fitted["curves"]["lines"][0]["snapshots"][-1]["id"]
    calls = {
        "quality": lambda: service.build_quality(run_id),
        "fit": lambda: service.fit_standard_curve(run_id, "L1", {"reason": "rollback test"}),
        "print": lambda: service.print_curve(run_id, snapshot_id, "image"),
    }
    with database.read() as db:
        before = list(db.iterdump())

    def reject_audit(*args, **kwargs):
        raise sqlite3.IntegrityError("injected analysis audit failure")

    with monkeypatch.context() as patch:
        patch.setattr(service.repository, "_audit", reject_audit)
        with pytest.raises(sqlite3.IntegrityError, match="injected analysis audit failure"):
            calls[operation]()
    with database.read() as db:
        assert list(db.iterdump()) == before
    calls[operation]()
    with database.read() as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_s17_api_permissions_manifest_and_print(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPECTRUM_DATA_DIR", str(tmp_path))
    import backend.config as config_module
    import backend.main as main_module

    test_config = config_module.AppConfig(data_dir=tmp_path)
    application = main_module.create_app(test_config)
    runtime = application.state.runtime
    with TestClient(application) as client:
        assert client.post("/api/v1/analyses/runs/1/quality/recalculate").status_code == 401
        assert (
            client.post(
                "/api/v1/auth/bootstrap", json={"username": "operator", "password": "correct-horse"}
            ).status_code
            == 201
        )
        token = client.post("/api/v1/auth/login", json={"username": "operator", "password": "correct-horse"}).json()[
            "access_token"
        ]
        headers = {"Authorization": f"Bearer {token}"}
        run_id, _ = _seed_completed_run(runtime.database)
        quality = client.post(f"/api/v1/analyses/runs/{run_id}/quality/recalculate", headers=headers)
        assert quality.status_code == 200, quality.text
        fitted = client.post(
            f"/api/v1/analyses/runs/{run_id}/curves/L1/fit", headers=headers, json={"reason": "API 拟合"}
        )
        assert fitted.status_code == 201, fitted.text
        snapshot_id = fitted.json()["curves"]["lines"][0]["snapshots"][-1]["id"]
        assert (
            client.get(
                f"/api/v1/analyses/runs/{run_id}/curves/{snapshot_id}/preview?mode=image", headers=headers
            ).status_code
            == 200
        )
        printed = client.post(f"/api/v1/analyses/runs/{run_id}/curves/{snapshot_id}/print?mode=text", headers=headers)
        assert printed.status_code == 200 and printed.content.startswith(b"%PDF") and printed.headers["x-print-job-id"]
        capability = next(
            item for item in client.get("/api/v1/capabilities").json()["capabilities"] if item["key"] == "analysis"
        )
        assert {"analysis.quality", "analysis.curve", "analysis.print"}.issubset(capability["permissions"])
