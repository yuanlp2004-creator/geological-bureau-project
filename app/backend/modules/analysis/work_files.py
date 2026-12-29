"""Read-only links from native data files to the verified analysis batch."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ...db import Database
from ..acquisition import AcquisitionError, AcquisitionService, SampleQueries
from ..methods import MethodService
from .errors import AnalysisError
from .intensity_output import MAX_ANALYSIS_BYTES, check_analysis_size, intensity_snapshot, snapshot_bytes
from .report_inputs import AnalysisReportReader
from .measurement_evidence import measurement_details
from .repository import AnalysisRepository
from .serialization import _sha


_FORMATS = {"intensity": "geospectrum-intensity-v1", "result": "geospectrum-result-v1"}


def _snapshot(db, repository, run_id, kind):
    run, payload, lines = repository._context(db, run_id)
    frozen = json.loads(run["input_snapshot_json"])
    version = repository.methods.bind_snapshots(db).by_id(run["method_version_id"])
    if (version.method.id != run["method_id"] or version.version != run["method_version"]
            or frozen.get("method_content_sha256", version.content_sha256) != version.content_sha256
            or frozen.get("profile", run["calculation_profile"]) != run["calculation_profile"]):
        raise AnalysisError("analysis_file_version", "原方法版本或计算档案与批次快照不一致")
    data = intensity_snapshot(db, run_id, run, payload, lines)
    if kind == "intensity":
        return run, data
    if kind != "result":
        raise AnalysisError("analysis_file_kind", "请选择强度文件或分析结果文件")
    report = AnalysisReportReader(db, repository.methods).latest_results(run_id)
    if not report.is_current(run_id):
        raise AnalysisError("analysis_file_stale", "当前批次缺少有效合并结果，请复核质控和曲线后重新合并")
    merge = db.execute("SELECT * FROM analysis_result_merges WHERE id=?", (report.merge_id,)).fetchone()
    merged = {"sequence": merge["sequence"], "curve_snapshot_ids": report.curve_ids,
              "results": json.loads(merge["results_json"])}
    if _sha(merged) != merge["result_sha256"]:
        raise AnalysisError("analysis_file_merge_invalid", "数据库合并结果校验失败")
    curves = [dict(db.execute("SELECT * FROM analysis_curve_snapshots WHERE id=?", (i,)).fetchone())
              for i in report.curve_ids]
    data.update(merged, format=_FORMATS[kind], merge_id=report.merge_id,
                result_sha256=merge["result_sha256"], quality=repository._latest_qc(db, run_id),
                curves=curves, method_version=run["method_version"], name=run["name"])
    return run, data


def write_analysis(database: Database, run_id: int, kind: str, path: Path) -> None:
    repository = AnalysisRepository(database, methods=MethodService(database))
    with database.read() as db:
        db.execute("BEGIN")
        _, data = _snapshot(db, repository, run_id, kind)
    path.write_bytes(snapshot_bytes(data))


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON fields")
    return fields


def _check_samples(db, run, sources):
    frozen = json.loads(run["input_snapshot_json"])
    samples = frozen.get("samples", [])
    if (len(samples) != len(sources) or frozen.get("method_version_id") != run["method_version_id"]
            or _sha(frozen) != run["input_sha256"]):
        raise AnalysisError("analysis_file_inputs", "分析输入快照与原批次不一致")
    queries = SampleQueries(db)
    for sample, source in zip(samples, sources):
        sample_id = source["acquisition_sample_id"]
        row = queries.finalized(sample_id)
        if (not isinstance(sample, dict) or sample.get("id") != sample_id or not row
                or row["result_sha256"] != sample.get("result_sha256")):
            raise AnalysisError("analysis_file_sample", "原始采集样品缺失或校验失败")
        try:
            bands = AcquisitionService.band_metadata(db, sample_id)
        except AcquisitionError as exc:
            raise AnalysisError(exc.code, exc.message, details=exc.details) from exc
        saved = sample.get("bands") or []
        if not saved or len(saved) != len(bands) or any(
            not original.items() <= dict(actual).items() for original, actual in zip(saved, bands)
        ):
            raise AnalysisError("analysis_file_bands", "原始谱带已变化，无法使用此文件")


def frozen_intensity(db, repository, run_id, method_version_id, profile, sources):
    """Use the accepted CCD positions and signals, including manual interventions."""
    run, data = _snapshot(db, repository, run_id, "intensity")
    if (run["method_version_id"], run["calculation_profile"]) != (method_version_id, profile):
        raise AnalysisError("analysis_file_version", "强度文件只能按原方法版本和计算档案重算")
    _check_samples(db, run, data["sample_sources"])
    measurements = measurement_details(db, run_id, data["line_results"])
    qc = repository._latest_qc(db, run_id, required=False, measurements=measurements)
    if qc and not qc["publishable"]:
        raise AnalysisError("analysis_file_qc", "强度批次存在待复核质控，请先完成复核")
    included = {member["line_result_id"] for group in json.loads(qc["groups_json"]) for member in group["members"]
                if member["included"]} if qc else set()
    selected = set(sources)
    rows = {}
    by_position = {}
    for row in db.execute("SELECT position, acquisition_sample_id, sample_name FROM analysis_run_samples "
                          "WHERE run_id=? ORDER BY position", (run_id,)):
        key = f"sample:{row['acquisition_sample_id']}"
        if key in selected:
            pos = row["position"]
            by_position[pos] = rows[key] = {
                "id": run_id, "status": run["status"], "samples": [dict(row)], "line_results": [],
                "analysis_repeat_number": data["sample_sources"][pos]["analysis_repeat_number"],
            }
    if rows.keys() != selected:
        raise AnalysisError("analysis_file_selection", "只能选择已打开强度批次中的样品")
    for item in data["line_results"]:
        target = by_position.get(item["sample_position"])
        if target is not None and item["line_type"] == "analysis":
            target["line_results"].append({
                **item, "intermediates": measurements[item["id"]],
                "excluded": qc is not None and item["id"] not in included,
            })
    digest = hashlib.sha256(snapshot_bytes(data)).hexdigest()
    return {"rows": rows, "reference": {"intensity_run_id": run_id, "intensity_sha256": digest,
                                        "intensity_qc_id": qc["id"] if qc else None}}


def open_analysis(database: Database, path: Path, kind: str, actor: int | None) -> dict:
    """The caller audits the open. Never import untrusted rows or silently switch to a newer merge."""
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_ANALYSIS_BYTES + 1)
        check_analysis_size(len(raw))
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_fields)
        del raw
        if not isinstance(data, dict) or kind not in _FORMATS or data.get("format") != _FORMATS[kind]:
            raise ValueError("invalid format")
        run_id = data.get("run_id")
        if type(run_id) is not int or not 0 < run_id < 2**63:
            raise ValueError("invalid run")
        content = snapshot_bytes(data)
        del data
    except AnalysisError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise AnalysisError("analysis_file_invalid", "分析文件无法读取、内容损坏或类型不匹配", status_code=422) from exc
    repository = AnalysisRepository(database, methods=MethodService(database))
    with database.read() as db:
        db.execute("BEGIN")
        run, expected = _snapshot(db, repository, run_id, kind)
        if content != snapshot_bytes(expected):
            raise AnalysisError("analysis_file_mismatch", "文件与当前库的原批次、方法版本或结果不一致，请核对数据目录和文件版本")
        sources = expected["sample_sources"]
        _check_samples(db, run, sources)
        curves = expected.get("curve_snapshot_ids")
        if curves is None:
            curves = [row[0] for row in db.execute(
                "SELECT curve_snapshot_id FROM analysis_active_curves WHERE run_id=? ORDER BY line_id", (run_id,)
            )]
    return {"kind": kind, "run_id": run_id, "source_id": str(run_id), "name": run["name"], "reused": True,
            "method_version_id": run["method_version_id"], "calculation_profile": run["calculation_profile"],
            "source_record_ids": [f"sample:{row['acquisition_sample_id']}" for row in sources],
            "curve_snapshot_ids": curves}
