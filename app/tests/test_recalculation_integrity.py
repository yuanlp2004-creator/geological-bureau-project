"""Regression checks for exact-version recalculation and source identities."""

import base64
import csv
import json
from pathlib import Path

import pytest

from backend.config import AppConfig
from backend.db import Database
from backend.modules.acquisition import CaptureObservation
from backend.modules.analysis import fit_curve
from backend.modules.postprocessing import PostProcessingError
from backend.modules.postprocessing import recalculation
from backend.runtime import Runtime
from tests.test_s16_analysis import _finish, _seed
from tests.test_s17_quality_curves import _seed_completed_run


def _calculation(tmp_path, monkeypatch, line, **options):
    database = Database(tmp_path / "batch.sqlite3")
    version, samples = _seed(database, complete_conditions=True, **options)
    runtime = Runtime(AppConfig(data_dir=tmp_path), database=database)
    service = runtime.postprocessing_service()
    profile = "legacy_2_0_2"
    fit = fit_curve([100, 200, 300, 400], [10, 20, 30, 40], "linear", calculation_profile=profile)
    evaluator = {"fit": fit, "coordinate_type": "normal", "curve_snapshot_id": 7}
    monkeypatch.setattr(service.recalculation.analysis, "curve_evaluators", lambda *_: {line: evaluator})

    def recalculate(*sources):
        return service.recalculate({"method_version_id": version, "calculation_profile": profile,
                                    "curve_snapshot_ids": [7], "source_record_ids": list(sources)})

    return runtime, service, recalculate, [f"sample:{sample}" for sample in samples]


def _csv(service, batch, directory):
    receipt = service.export({"record_ids": ["recalc:" + batch["id"]], "kind": "result_matrix", "format": "csv",
                              "output_directory": str(directory), "filename": "matrix"})
    with Path(receipt["path"]).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


@pytest.mark.parametrize("line,options,code", [
    ("A-gaussian", {"internal_peak": 70}, "analysis_qc_internal_standard_invalid"),
    ("A-none", {"copper_peak": 100}, "analysis_qc_peak_missing"),
])
def test_invalid_signal_has_a_diagnosis_and_no_export(tmp_path, monkeypatch, line, options, code):
    _, service, recalculate, sources = _calculation(tmp_path, monkeypatch, line, **options)
    blocked = recalculate(sources[0])
    assert blocked["status"] == "blocked" and not blocked["result"]["sources"]
    issue = blocked["result"]["blocked"][0]
    assert issue["code"] == code and "无法定量" in issue["message"]
    with pytest.raises(PostProcessingError) as error:
        _csv(service, blocked, tmp_path / "out")
    assert error.value.code == "postprocessing_recalc_incomplete"
    assert not list(tmp_path.rglob("*.csv"))


def test_new_calculation_does_not_reuse_a_capped_batch(tmp_path, monkeypatch):
    _, service, recalculate, (a, _) = _calculation(tmp_path, monkeypatch, "A-none")
    original_sha = recalculation._sha

    def old_sha(data):
        if isinstance(data, dict) and "recalculation_revision" in data:
            data = {key: value for key, value in data.items() if key != "curve_evaluation"}
        return original_sha(data)

    with monkeypatch.context() as prior:
        prior.setattr(recalculation, "_sha", old_sha)
        prior.setattr(recalculation, "evaluate_curve", lambda *_: 40)
        prior.setattr(recalculation, "curve_range_status", lambda *_: {"range_label": "超上限·封顶", "range_limited": True})
        old = recalculate(a)
    fresh = recalculate(a)
    assert fresh["id"] != old["id"]
    assert float(_csv(service, fresh, tmp_path)[0]["calculated_value"]) == pytest.approx(79)
    saved = _csv(service, old, tmp_path)[0]
    assert float(saved["calculated_value"]) == 40 and saved["range_label"] == "超上限·封顶"


def test_pre_upgrade_saturated_measurement_is_readable_but_cannot_be_reused(tmp_path, monkeypatch):
    from backend.modules.analysis import candidate, rules
    from backend.modules.analysis.work_files import open_analysis, write_analysis

    runtime, service, recalculate, (a, _) = _calculation(tmp_path, monkeypatch, "A-none", copper_peak=65535)
    file = tmp_path / "prior.pdt"
    save_batch = service.recalculation._save_batch

    def prior_writer(db, inputs, result, *args):
        result.pop("signal_validation")
        return save_batch(db, inputs, result, *args)

    with monkeypatch.context() as old:
        old.setattr(candidate, "ADC_LIMIT", 65536)
        old.setattr(rules, "ADC_LIMIT", 65536)
        old.setattr(service.recalculation, "_save_batch", prior_writer)
        prior = recalculate(a)
        assert prior["status"] == "completed"
        run_id = prior["result"]["sources"][0]["analysis_run_id"]
        write_analysis(runtime.database, run_id, "intensity", file)
    assert open_analysis(runtime.database, file, "intensity", None)["run_id"] == run_id
    with pytest.raises(PostProcessingError, match="饱和"):
        recalculate("recalc:" + prior["id"])
    assert service.recalculations()[0]["result"] == prior["result"]


@pytest.mark.parametrize("old_writer", [False, True])
def test_automatic_analysis_qc_blocks_history_and_raw_samples_can_be_reanalyzed(tmp_path, monkeypatch, old_writer):
    runtime, post, recalculate, (a, b) = _calculation(tmp_path, monkeypatch, "A-none", copper_only=True)
    analysis = runtime.analysis_service()
    save = post.recalculation._save_batch

    def prior_writer(db, inputs, result, *args):
        result.pop("intensity_references")
        result["signal_validation"] = "detector_window_v1"
        return save(db, inputs, result, *args)

    with monkeypatch.context() as writer:
        if old_writer:
            writer.setattr(post.recalculation, "_save_batch", prior_writer)
        original = recalculate(a)
        previous = "recalc:" + original["id"]
        derived = recalculate(previous)
    mixed = recalculate("recalc:" + derived["id"], b)
    assert derived["status"] == mixed["status"] == "completed"
    assert {ref["source_record_ids"][0] for ref in mixed["result"]["intensity_references"]} == {a, b}
    assert recalculate(previous)["id"] == derived["id"]
    run_id = original["result"]["sources"][0]["analysis_run_id"]
    group = analysis.build_quality(run_id)["quality"]["latest_snapshot"]["groups"][0]
    excluded = analysis.decide_quality(run_id, {
        "acquisition_task_id": group["acquisition_task_id"], "line_id": "A-none",
        "line_result_id": group["members"][0]["line_result_id"], "action": "exclude", "reason": "复核剔除",
    })
    assert not excluded["quality"]["latest_snapshot"]["publishable"]
    for source in (previous, "recalc:" + derived["id"], "recalc:" + mixed["id"]):
        with pytest.raises(PostProcessingError, match="待复核质控"):
            recalculate(source)
    fresh = recalculate(a)
    assert fresh["status"] == "completed" and fresh["id"] != original["id"]
    assert fresh["result"]["sources"][0]["analysis_run_id"] != run_id
    assert recalculate(a)["id"] == fresh["id"]
    assert next(item for item in post.recalculations() if item["id"] == original["id"])["result"] == original["result"]


def test_saved_position_changes_the_recalculation_key_and_preserves_the_prior_export(tmp_path, monkeypatch):
    runtime, service, recalculate, (a, b) = _calculation(tmp_path, monkeypatch, "A-none")
    first = recalculate(b)
    assert recalculate(b)["id"] == first["id"]
    before = _csv(service, first, tmp_path)[0]
    assert before["range_label"] == "高于上限" and float(before["calculated_value"]) == pytest.approx(79)
    assert before["range_status"] == before["content_status"] == "above"
    assert before["range_limited"] == "False" and before["source_record_id"] == b
    assert recalculate("recalc:" + first["id"])["status"] == "completed"
    with runtime.database.write() as db:
        observer = CaptureObservation(runtime.acquisition_service(), db, int(before["acquisition_task_id"]), 0)
        observer.save_positions(0, {"A-none": 903}, {}, None)
    # A pre-fix batch may have the exact same stored coordinates but took the
    # intensity at that point. Its cache key must not serve a new peak search.
    current_sha = recalculation._sha
    with monkeypatch.context() as previous:
        def prior_sha(data):
            if isinstance(data, dict) and "recalculation_revision" in data:
                data = {key: value for key, value in data.items() if key != "saved_position_mode"}
            return current_sha(data)

        previous.setattr(recalculation, "_sha", prior_sha)
        fixed_batch = recalculate(b)
    second = recalculate(b)
    assert second["id"] not in {first["id"], fixed_batch["id"]}
    assert recalculate(b)["id"] == second["id"]
    assert recalculate("recalc:" + first["id"])["status"] == "blocked"
    alone = _csv(service, second, tmp_path)[0]
    combined = _csv(service, recalculate(a, b), tmp_path)
    assert alone == next(row for row in combined if row["source_record_id"] == b) | {"source_id": alone["source_id"]}
    assert alone["ccd_point"] == "903" and alone["position_source"] == "saved_capture"
    assert float(alone["calculated_value"]) == pytest.approx(79)
    assert _csv(service, first, tmp_path)[0] == before


def test_changes_during_recalculation_do_not_poison_the_old_cache_key(tmp_path, monkeypatch):
    runtime, service, recalculate, (a, _) = _calculation(tmp_path, monkeypatch, "A-none")
    original = service.recalculation.analysis.start

    def edit_during_analysis(run_id, actor):
        with runtime.database.write() as db:
            task = db.execute("SELECT task_id FROM acquisition_samples WHERE id=?", (int(a.split(":")[1]),)).fetchone()
            CaptureObservation(runtime.acquisition_service(), db, task[0], 0).save_positions(0, {"A-none": 903}, {}, None)
        return original(run_id, actor)

    monkeypatch.setattr(service.recalculation.analysis, "start", edit_during_analysis)
    with pytest.raises(PostProcessingError) as changed:
        recalculate(a)
    assert changed.value.code == "postprocessing_sample_changed"
    assert changed.value.details["retained_analysis_run_ids"] and service.recalculations() == []


def test_result_matrix_keeps_second_capture_repeat_when_selected_alone(tmp_path, monkeypatch):
    runtime, post, recalculate, (a, b) = _calculation(tmp_path, monkeypatch, "A-none")
    first, second = (int(key.split(":")[1]) for key in (a, b))
    with runtime.database.write() as db:
        task, name = db.execute(
            "SELECT task_id,sample_name FROM acquisition_samples WHERE id=?", (first,)
        ).fetchone()
        db.execute("UPDATE acquisition_tasks SET repeat_count=2 WHERE id=?", (task,))
        db.execute(
            "UPDATE acquisition_samples SET task_id=?,sample_name=?,sample_name_original=?,repeat_index=1 WHERE id=?",
            (task, name, name, second),
        )
    for selection in ((b,), (a, b), (b, a)):
        rows = _csv(post, recalculate(*selection), tmp_path)
        assert {row["source_record_id"] for row in rows} == set(selection)
        row = next(row for row in rows if row["source_record_id"] == b)
        assert (row["acquisition_task_id"], row["acquisition_sample_id"]) == (str(task), str(second))
        assert row["sample_name"] == name and row["repeat_index"] == "2"


def test_intensity_table_uses_analysis_repeats_and_preserves_capture_identity(tmp_path):
    database = Database(tmp_path / "identity.sqlite3")
    version, samples = _seed(database, complete_conditions=True)
    analysis = Runtime(AppConfig(data_dir=tmp_path), database=database).analysis_service()
    joined = _finish(analysis, analysis.create_run({
        "acquisition_sample_ids": samples, "method_version_id": version, "sample_numbering": [{"name": "Y", "repeats": 2}],
    }))
    result = analysis.intensity_output(joined["id"], {
        "save_intensity": True, "print_to_text": True, "export_format": "excel",
    }, None)
    header, *rows = result["table"]
    assert [row[0] for row in rows] == ["Y [1]", "Y [2]"]
    assert [row[header.index("原采集序号")] for row in rows] == [1, 1]
    assert [row[header.index("采集记录 ID")] for row in rows] == samples
    assert sum(file["filename"].endswith(".pdt") for file in result["files"]) == 1
    for file in result["files"]:
        text = base64.b64decode(file["content_base64"]).decode("utf-8-sig")
        assert "Y [1]" in text and "Y [2]" in text and "第 903 点" in text
        if file["filename"].endswith(".pdt"):
            assert [item["analysis_repeat_number"] for item in json.loads(text)["sample_sources"]] == [1, 2]

    split_db = Database(tmp_path / "split.sqlite3")
    split, _ = _seed_completed_run(split_db, split_normal_repeats=True)
    service = Runtime(AppConfig(data_dir=tmp_path), database=split_db).analysis_service()
    header, *rows = service.intensity_output(split, {}, None)["table"]
    assert [row[0] for row in rows[-2:]] == ["N1 [1]", "N1 [1]"]
    assert [row[header.index("原采集序号")] for row in rows[-2:]] == [1, 2]
