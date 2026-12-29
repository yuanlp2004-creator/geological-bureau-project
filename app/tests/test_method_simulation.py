"""S11 explicit method scene, through physical frames, review and quantitation."""
import pytest

from backend.modules.analysis import AnalysisError
from backend.schemas.methods import SpectralLineInput
from tests.test_methods import method_client, _publish
from tests.test_spectral_lines import _create_line, _line


ANALYTES = [
    ("Fe", 255, "linear", [10, 20, 40, 80]),
    ("Mn", 257, "quadratic", [5, 15, 30, 60]),
    ("Si", 259, "cubic", [12, 25, 50, 100]),
]


@pytest.fixture
def scene(method_client):
    client, runtime, headers = method_client
    conditions = dict(simulation_model="method-peaks-v1", selected_ccds=[0], reference_wavelength_nm=252.2,
                      sample_repeats=2, standard_repeats=2, dark_frame_count=1, pre_excitation_seconds=1)
    response = client.post("/api/v1/methods", headers=headers, json={"name": "标定峰模拟", "conditions": conditions})
    assert response.is_success, response.text
    method = response.json()["id"]
    _create_line(client, headers, method, _line(253, element="Mn", line_type="positioning"))
    _create_line(client, headers, method, _line(254, line_type="internal_standard", background_offset_points=20))
    for element, wave, mode, values in ANALYTES:
        # An edited intensity is not a simulated observation.
        standards = [dict(name=f"STD-{i:02}", value=value, adjusted_intensity=42, intensity_valid=True)
                     for i, value in enumerate(values, 1)]
        _create_line(client, headers, method, _line(wave, element=element, fit_mode=mode, lower_peak=100,
                     minimum_peak_ratio=1.1, background_offset_points=20, standard_points=standards))
    version = _publish(client, headers, method)["version"]
    return runtime, method, version


def capture(scene, name, **settings):
    runtime, method, version = scene
    service = runtime.acquisition_service()
    task = service.create_task(dict(method_id=method, method_version=version["version"], sample_name=name,
                                    anomaly_policy="stop", retry_limit=1, **settings))
    current = service.start(task["id"])
    details = current["last_event"]["details"]
    assert details["simulation_model"] == "method-peaks-v1" and not details["raw_replay"]
    assert details["method_sha256"] == version["content_sha256"]
    for _ in range(60):
        if current["status"] in {"completed", "stopped", "failed"}:
            return current
        current = service.step(task["id"])
    pytest.fail("模拟摄谱未结束")


def _measure(scene):
    runtime, _, version = scene
    samples = []
    for name in ("STD-01", "STD-02", "STD-03", "STD-04", "ES-A"):
        task = capture(scene, name)
        assert task["status"] == "completed" and task["completed_repeats"] == 2
        decisions = task["monitoring"]["decisions"]
        assert len(decisions) == 2 and all(d["decision"] == "accept" and not d["anomaly_kinds"] for d in decisions)
        assert not task["monitoring"]["state"]["observation"]
        # Check the simulated physical signal itself. Capture never diagnoses these lines.
        frames = runtime.acquisition_service().frames(task["id"], phase="burn", ccd_index=0, include_points=True)
        assert len(frames) == 2 * task["burn_frame_count"]
        for frame in frames:
            points = frame["points"]
            assert max(range(490, 511), key=points.__getitem__) == 500
            assert max(range(645, 654), key=points.__getitem__) == 649
        assert len({s["bands"][0]["mean_sha256"] for s in task["samples"]}) == 2
        samples.extend(s["id"] for s in task["samples"])

    analysis = runtime.analysis_service()
    run_id = analysis.create_run(dict(name="双重复校线", acquisition_sample_ids=samples,
                                      method_version_id=version["id"], calculation_profile="modern_v1"))["id"]

    def calibrate(scope):
        preview = analysis.calibration_preview(run_id, 0, scope=scope, measurement_passes=1)
        assert preview["measurement_ready"]
        return preview["source_key"]

    receipt = dict(sample_position=0, reference_source_key=calibrate("reference"),
                   lines_source_key=calibrate("all"), passes=1)
    run = analysis.start(run_id, calibration=receipt, require_calibration=True)
    for _ in range(60):
        if run["status"] != "running":
            break
        run = analysis.step(run_id)
    assert run["status"] == "completed" and len(run["line_results"]) == 60
    quality = analysis.build_quality(run_id)
    groups = quality["quality"]["latest_snapshot"]["groups"]
    assert len(groups) == 15 and all(not group["warnings"] for group in groups)
    return quality


def test_method_signal_captures_calibrates_and_fits_measured_points(scene):
    runtime, method, original = scene
    analysis = runtime.analysis_service()
    first = _measure(scene)
    # 模拟发射不读手工强度，拟合却必须尊重操作员保存的整套值。重复强度不能被静默替换。
    for line in first["curves"]["lines"]:
        standards = [group["statistics"]["mean"] for group in first["quality"]["latest_snapshot"]["groups"]
                     if group["line_id"] == line["line_id"] and group["sample_kind"] == "standard"]
        assert len(set(standards)) == 4 and 42 not in standards
        assert [point["adjusted_intensity"] for point in line["workspace"]["points"]] == [42] * 4
        with pytest.raises(AnalysisError) as invalid:
            analysis.fit_standard_curve(first["id"], line["line_id"], {})
        assert invalid.value.code == "analysis_curve_duplicate_x"

    # 通过正式谱线编辑显式停用旧强度。新版本重新摄谱，不更换原分析的绑定版本。
    for line in original["lines"]:
        if line["line_type"] != "analysis":
            continue
        edited = SpectralLineInput(**{k: v for k, v in line.items() if k in SpectralLineInput.model_fields})
        for point in edited.standard_points:
            point.intensity_valid = False
        runtime.spectral_lines_service().update(method, line["id"], edited, 1)
    version = runtime.methods_service().publish(method, 1)["version"]
    assert version["id"] != original["id"]
    quality = _measure((runtime, method, version))
    run_id = quality["id"]
    assert analysis.run(first["id"])["method_version_id"] == original["id"]
    for i, line in enumerate(quality["curves"]["lines"]):
        fitted = analysis.fit_standard_curve(run_id, line["line_id"], {})
        snapshot = fitted["curves"]["lines"][i]["snapshots"][-1]
        assert snapshot["fit_mode"] == ANALYTES[i][2]
        points = snapshot["points"]
        assert len(points) == 4 and len({p["original_intensity"] for p in points}) == 4
        assert all(p["original_intensity"] == p["adjusted_intensity"] != 42 for p in points)
        values = [point["calculated_value"] for point in snapshot["diagnostics"]["points"]]
        assert values == pytest.approx(ANALYTES[i][3], rel=0.05)
        analysis.publish_standard_curve(run_id, line["line_id"], snapshot["id"], "模拟实采")
    merged = analysis.merge_results(run_id, "模拟实采")["curves"]["merges"][-1]["results"]
    assert [row["sample_name"] for row in merged] == ["ES-A"]
    measured = {item["element"]: item["value"] for item in merged[0]["values"]}
    for element, _, _, standards in ANALYTES:
        assert min(standards) < measured[element] < max(standards)


def test_method_signal_with_high_baseline_completes_both_repeats_once(scene):
    task = capture(scene, "STD-01", thresholds={"baseline_max": 1000})
    assert task["status"] == "completed" and task["completed_repeats"] == 2
    decisions = task["monitoring"]["decisions"]
    assert [(item["decision"], item["attempt"], item["anomaly_kinds"]) for item in decisions] == [
        ("accept", 0, []), ("accept", 0, [])]
    service = scene[0].acquisition_service()
    for sample in task["samples"]:
        band = service.band(sample["id"], include_points=True)[0]
        with service.database.read() as db:
            review = service.spectral_quality(db, sample["id"], values=band["mean_points"], ccd_index=0,
                line_type="baseline", expected_position=500, scan_width_points=21)
        assert review["detected"] == ["baseline_high"] and review["baseline_intensity"] > 1000


def test_method_signal_still_honours_capture_protection(scene):
    task = capture(scene, "STD-01", fault_frame=0)
    assert task["status"] == "stopped" and not task["samples"][0]["bands"]
    decisions = task["monitoring"]["decisions"]
    assert [(item["decision"], item["attempt"]) for item in decisions] == [("retry", 0), ("stop", 1)]
    assert all(item["anomaly_kinds"] == ["frame_fault"] for item in decisions)
