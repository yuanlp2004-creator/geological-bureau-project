import base64
import json

import pytest

from backend.config import AppConfig
from backend.db import Database
from backend.modules.analysis import AnalysisError, AnalysisService
from backend.modules.analysis.work_files import open_analysis, write_analysis
from backend.modules.methods import MethodService
from backend.modules.postprocessing import PostProcessingError
from backend.runtime import Runtime
from tests.seed_analysis_units import seed
from tests.test_recalculation_integrity import _calculation
from tests.test_s16_analysis import _finish, _seed
from tests.test_s17_quality_curves import review_pending


def test_intensity_matches_manual_json_and_rejects_wrong_source(tmp_path):
    db = Database(tmp_path / "first.sqlite3")
    version, samples = _seed(db)
    path = tmp_path / "sample.gint"
    calls = []

    def save(kind, run_id, actor, name):
        write_analysis(db, run_id, kind, path)
        calls.append((kind, run_id, actor, name))

    service = AnalysisService(db, methods=MethodService(db), on_work_file=save)
    payload = dict(name="强度", method_version_id=version, acquisition_sample_ids=samples)
    run = _finish(service, service.create_run(payload))
    assert calls == [("intensity", run["id"], None, "强度")]
    output = service.intensity_output(run["id"], {"save_intensity": True}, None)
    manual = tmp_path / "saved.json"
    manual.write_bytes(base64.b64decode(output["files"][0]["content_base64"]))
    assert manual.read_bytes() == path.read_bytes()
    opened = open_analysis(db, manual, "intensity", None)
    assert opened == open_analysis(db, path, "intensity", None)
    assert opened["source_record_ids"] == [f"sample:{i}" for i in samples]
    other = Database(tmp_path / "other.sqlite3")
    _seed(other, copper_peak=720)
    second = AnalysisService(other, methods=MethodService(other))
    assert _finish(second, second.create_run(payload))["id"] == run["id"]
    with pytest.raises(AnalysisError, match="不一致"):
        open_analysis(other, path, "intensity", None)
    data = json.loads(path.read_bytes())
    data["line_results"][0]["peak_height"] += 1
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(AnalysisError, match="不一致"):
        open_analysis(db, path, "intensity", None)
    path.write_bytes(b"{")
    with pytest.raises(AnalysisError, match="损坏"):
        open_analysis(db, path, "intensity", None)


@pytest.mark.parametrize("invalid", [b"NaN", b"1e999", b"-Infinity", b"[" * 2000 + b"]" * 2000])
def test_invalid_numbers_and_nesting_are_domain_errors(tmp_path, invalid):
    path = tmp_path / "damaged.json"
    path.write_bytes(b'{"format":"geospectrum-intensity-v1","run_id":1,"table":' + invalid + b'}')
    with pytest.raises(AnalysisError) as error:
        open_analysis(Database(tmp_path / "unopened.sqlite3"), path, "intensity", None)
    assert error.value.code == "analysis_file_invalid"


def test_file_size_checked_in_both_directions(tmp_path, monkeypatch):
    from backend.modules.analysis import intensity_output
    monkeypatch.setattr(intensity_output, "MAX_ANALYSIS_BYTES", 12)
    path = tmp_path / "oversize.gres"
    path.write_bytes(b" " * 13)
    with pytest.raises(AnalysisError, match="64 MiB"):
        open_analysis(Database(tmp_path / "unopened.sqlite3"), path, "result", None)
    with pytest.raises(AnalysisError, match="64 MiB"):
        intensity_output.snapshot_bytes({"name": "分析"})


def test_frozen_subset_keeps_manual_ccd_point_and_measurement_name(tmp_path, monkeypatch):
    runtime, post, _, sources = _calculation(tmp_path, monkeypatch, "A-none")
    analysis = runtime.analysis_service()
    run = analysis.create_run({"name": "复核", "acquisition_sample_ids": [int(k.split(":")[1]) for k in sources],
                               "calculation_profile": "legacy_2_0_2", "slow_mode": True})
    analysis.start(run["id"])
    for _ in range(20):
        paused = analysis.step(run["id"])
        checkpoint = paused["checkpoint"]
        if checkpoint["line_id"] == "A-none":
            run = analysis.intervene(run["id"], "accept", 903, "人工复核")
        else:
            run = analysis.intervene(run["id"], "discard", None, "采用自动位置")
        if run["status"] == "completed":
            break
    assert run["status"] == "completed"
    file = tmp_path / "reviewed.gint"
    write_analysis(runtime.database, run["id"], "intensity", file)
    request = open_analysis(runtime.database, file, "intensity", None)
    request.update(source_record_ids=sources[1:], intensity_run_id=run["id"], curve_snapshot_ids=[7])
    value = post.recalculate(request)["result"]["sources"][0]["lines"][0]
    assert (value["sample_index"], value["sample_name"], value["ccd_point"]) == (1, "S16-B", 904)
    assert value["position_source"] == "manual_review"
    with pytest.raises(PostProcessingError, match="批次中的样品"):
        post.recalculate(dict(request, source_record_ids=["sample:999999"]))
    with pytest.raises(PostProcessingError, match="计算档案"):
        post.recalculate(dict(request, calculation_profile="modern_v1"))


def test_result_reuses_current_merge_and_selects_all_samples_across_pages(tmp_path, monkeypatch):
    seed(tmp_path)
    config = AppConfig(data_dir=tmp_path)
    database = Database(config.database_path)
    runtime = Runtime(config, database=database)
    analysis = runtime.analysis_service()
    path = tmp_path / "batch.gres"
    analysis.on_work_file = lambda kind, i, actor, name: write_analysis(database, i, kind, path)
    run = analysis.merge_results(1, "保存分析结果")
    opened = open_analysis(database, path, "result", None)
    assert opened["curve_snapshot_ids"] == [1]
    assert opened["source_record_ids"] == [f"sample:{s['acquisition_sample_id']}" for s in run["samples"]]
    assert json.loads(path.read_bytes())["results"][0]["sample_name"] == "N1"
    report = runtime.reports_service().create({"analysis_run_ids": [opened["run_id"]]})
    assert report["model"]["rows"][0]["sample_name"] == "N1"
    post = runtime.postprocessing_service()
    page = post.recalculation_options(limit=1, before_curve=1, focus_run=opened["run_id"])
    assert [row["id"] for row in page["sources"]] == opened["source_record_ids"]
    assert [row["id"] for row in page["curve_snapshots"]] == opened["curve_snapshot_ids"]
    request = dict(opened, intensity_run_id=opened["run_id"], source_record_ids=opened["source_record_ids"][::-1])
    result = post.recalculate(request)
    assert result["status"] == "completed", result
    assert [item["id"] for item in result["result"]["sources"]] == opened["source_record_ids"]
    assert [item["lines"][0]["quantitative_signal"] for item in result["result"]["sources"]] == [
        line["quantitative_signal"] for line in run["line_results"]
    ]
    assert result["report"]["intensity_run_id"] == 1
    assert post.recalculate(request)["id"] == result["id"]
    previous = dict(opened, source_record_ids=["recalc:" + result["id"]])
    # Earlier versions flattened a parent into lines and sample digests only.
    # Simulate that writer without changing an immutable row after the fact.
    save_batch = post.recalculation._save_batch

    def prior_writer(db, inputs, result, *args):
        result.pop("intensity_references")
        result.pop("signal_validation")
        return save_batch(db, inputs, result, *args)

    with monkeypatch.context() as older:
        older.setattr(post.recalculation, "_save_batch", prior_writer)
        second = post.recalculate(previous)
    assert second["status"] == "completed"
    # Keep both original source subsets when multiple histories share the same frozen run.
    subset = post.recalculate(dict(request, source_record_ids=opened["source_record_ids"][-1:]))
    mixed = dict(opened, source_record_ids=["recalc:" + second["id"], "recalc:" + subset["id"]])
    third = post.recalculate(mixed)
    assert third["status"] == "completed"
    refs = third["result"]["intensity_references"]
    assert {tuple(r["source_record_ids"]) for r in refs} == {
        tuple(opened["source_record_ids"]), tuple(opened["source_record_ids"][-1:])}
    assert all(r["intensity_run_id"] == 1 and r["intensity_qc_id"] == result["result"]["intensity_qc_id"]
               and r["intensity_sha256"] == result["result"]["intensity_sha256"] for r in refs)
    deep = dict(opened, source_record_ids=["recalc:" + third["id"]])
    assert post.recalculate(deep)["status"] == "completed"
    assert len(analysis.list_runs()) == 1
    analysis.on_work_file = None
    analysis.merge_results(1, "下一版本")
    with pytest.raises(AnalysisError, match="不一致"):
        open_analysis(database, path, "result", None)
    group = next(g for g in run["quality"]["latest_snapshot"]["groups"] if g["sample_name"] == "N1")
    analysis.decide_quality(1, {"acquisition_task_id": group["acquisition_task_id"], "line_id": "L1",
                                "action": "exclude", "line_result_id": group["members"][1]["line_result_id"],
                                "reason": "复核剔除"})
    with pytest.raises(AnalysisError, match="质控"):
        open_analysis(database, path, "result", None)
    with pytest.raises(PostProcessingError, match="待复核质控"):
        post.recalculate(request)
    review_pending(analysis, analysis.run(1))
    for source in (previous, dict(opened, source_record_ids=["recalc:" + second["id"]]), mixed, deep):
        with pytest.raises(PostProcessingError, match="质控已变化"):
            post.recalculate(source)
    blocked = post.recalculate(request)
    assert blocked["status"] == "blocked"
    assert blocked["result"]["blocked"][0]["code"] == "analysis_file_excluded"
