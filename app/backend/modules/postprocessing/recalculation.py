"""历史结果和已采集样品的重算流程。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from typing import Any
from ..analysis import AnalysisError, RecalculationAnalysis, curve_range_status, evaluate_curve, quantitation_error
from ..acquisition import AcquisitionService, SampleQueries
from ..methods import MethodService
from ...db import Database, utc_now
from ..spectral_lines import canonical_lines
from ..legacy_migration import LegacyMigrationService
from .pdt import pdt_layout, pdt_targets
from ..result_migration import ResultMigrationError, ResultSources
from ..result_matrix import ResultMatrixError, matrix_metadata, validate_matrix_layout
from .errors import PostProcessingError
from .serialization import _json, _sha
from .repository import PostProcessingRepository
from .legacy_calculation import LegacyIntensity, recalculate_legacy


@dataclass(frozen=True)
class _RecalculationInputs:
    """本次重算固定使用的输入、方法快照和曲线，供各内部步骤共享。"""

    source_ids: list[str]
    method_version_id: int
    profile: str
    curve_ids: list[int]
    expected_measure_time: str | None
    fingerprint: str
    method_payload: dict[str, Any]
    evaluators: dict[str, dict[str, Any]]
    sample_inputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    curve_variants: dict[str, dict[str, Any]] = field(default_factory=dict)
    allow_older_method: bool = False
    method_modified_at: str | None = None
    intensity: dict[str, Any] | None = None
    intensity_references: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class _SampleAnalysis:
    """样品分析阶段的结果、阻断原因以及本次创建的任务标识。"""

    results: dict[str, dict[str, Any]] = field(default_factory=dict)
    blocked: list[dict[str, Any]] = field(default_factory=list)
    created_runs: list[int] = field(default_factory=list)


# 每个来源返回成功结果或阻断原因；两者均为空表示阻断已由分析阶段记录。
_SourceOutcome = tuple[dict[str, Any] | None, dict[str, Any] | None]
_SIGNAL_VALIDATION = "detector_window_v2"


class RecalculationService:
    def __init__(
        self,
        database: Database,
        repository: PostProcessingRepository,
        *,
        analysis: RecalculationAnalysis,
        methods: MethodService,
    ):
        self.database = database
        self.methods = methods
        self.repository = repository
        self.analysis = analysis

    @staticmethod
    def _method_lines(method_payload: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            line
            for line in canonical_lines(method_payload.get("lines"), method_payload.get("conditions", {}))
            if line.get("enabled")
        ]

    def _recalculate_legacy_result(
        self,
        row: sqlite3.Row,
        method_payload: dict[str, Any],
        evaluators: dict[str, dict[str, Any]],
        calculation_profile: str,
    ) -> dict[str, Any]:
        if row["format"] != "pdt":
            raise PostProcessingError(
                "postprocessing_result_not_recalculable", "只有保存 Peak/Back 的 PDT 强度结果可以精确重算"
            )
        if calculation_profile != "legacy_2_0_2":
            raise PostProcessingError(
                "postprocessing_result_profile_invalid", "旧 PDT 不含 modern_v1 所需峰面积，只能使用 legacy_2_0_2 重算"
            )
        try:
            payload = matrix_metadata(row)
            validate_matrix_layout(row, payload, fmt="pdt")
        except ResultMatrixError as exc:
            raise PostProcessingError(
                "postprocessing_result_matrix_invalid", "PDT 强度矩阵与元数据不一致",
                status_code=409, details=exc.details,
            ) from exc
        line_count, band_count = payload["line_count"], payload["band_count"]
        method_lines, source_lines, mapping = pdt_layout(payload, method_payload)
        try:
            values = ResultSources.verified_pairs(row, payload)
        except ResultMigrationError as exc:
            raise PostProcessingError(exc.code, exc.message, status_code=409) from exc
        matrix = [values[index * band_count : (index + 1) * band_count] for index in range(line_count)]
        source = LegacyIntensity(
            row["source_sha256"], source_lines, list(payload.get("sample_rows") or []), matrix, band_count
        )
        result = recalculate_legacy(source, method_lines, evaluators, calculation_profile)
        return {**result, "pdt_mapping": mapping}

    def _history_inputs(self, db: sqlite3.Connection, sources: list[str]) -> tuple[dict[str, int], list[dict]]:
        """Recover original intensity selections even from older, flattened recalculations."""
        pending = [key for key in sources if key.startswith("recalc:")]
        visited, samples, references = set(), {}, {}
        for source in pending:
            if source in visited:
                continue
            visited.add(source)
            row = db.execute(
                "SELECT source_record_ids_json, result_json FROM postprocessing_recalculation_runs WHERE id=?",
                (self.repository._split(source)[1],),
            ).fetchone()
            if row is None:
                raise PostProcessingError("postprocessing_recalc_not_found", "重算批次不存在", status_code=404)
            previous = json.loads(row["result_json"])
            for key in previous.get("sample_input_sha256", {}):
                samples[key] = int(self.repository._split(key)[1])
            for reference in previous.get("intensity_references", []):
                references[reference["origin"]] = reference
            if previous.get("signal_validation") == _SIGNAL_VALIDATION and previous.get("intensity_references"):
                continue
            originals = json.loads(row["source_record_ids_json"])
            if previous.get("intensity_run_id"):
                references[source] = {
                    "origin": source, "source_record_ids": originals,
                    "line_ids": sorted({line["line_id"] for item in previous.get("sources", []) for line in item["lines"]}),
                    **{key: previous[key] for key in ("method_version_id", "calculation_profile", "intensity_run_id",
                                                      "intensity_sha256", "intensity_qc_id")},
                }
            else:
                # Legacy rows carry immediate parent IDs even when their output lines were flattened.
                pending.extend(key for key in originals if key.startswith("recalc:"))
                for item in previous.get("sources", []):
                    if item.get("analysis_run_id"):
                        ref = self._analysis_reference(db, item, previous["method_version_id"], previous["calculation_profile"])
                        references.setdefault(ref["origin"], ref)
        for ref in references.values():
            current = self._intensity(db, ref["intensity_run_id"], ref["method_version_id"],
                                      ref["calculation_profile"], ref["source_record_ids"])
            if not current["reference"].items() <= ref.items():
                raise PostProcessingError("postprocessing_intensity_changed", "强度或质控已变化，请重新打开强度文件")
            self._check_previous_signals(current, set(ref["line_ids"]))
        return samples, list(references.values())

    def _analysis_reference(self, db, item, method_version_id, profile):
        """An automatically created sample analysis can acquire QC decisions later."""
        run_id = item["analysis_run_id"]
        current = self._intensity(db, run_id, method_version_id, profile, [item["id"]])
        selected = {line["line_id"] for line in item["lines"]}
        self._check_previous_signals(current, selected)
        return {
            "origin": f"analysis:{run_id}", "source_record_ids": [item["id"]],
            "line_ids": sorted(selected), "method_version_id": method_version_id,
            "calculation_profile": profile, **current["reference"],
        }

    def _automatic_analyses_current(self, db, previous):
        if previous.get("intensity_run_id"):
            return True  # Explicit file references were checked before computing the fingerprint.
        expected = {ref["origin"]: ref for ref in previous.get("intensity_references", [])}
        for item in previous.get("sources", []):
            if not item.get("analysis_run_id"):
                continue
            try:
                current = self._analysis_reference(db, item, previous["method_version_id"],
                                                   previous["calculation_profile"])
            except PostProcessingError as exc:
                if exc.code in {"analysis_file_qc", "analysis_file_excluded"}:
                    return False
                raise
            if current != expected.get(current["origin"]):
                return False
        return True

    def _existing_batch(self, db, fingerprint):
        # Recalculating raw samples can create a fresh analysis after a QC change.
        # Reusing a history entry must instead honor its original frozen references.
        while existing := db.execute(
            "SELECT * FROM postprocessing_recalculation_runs WHERE input_sha256=?", (fingerprint,)
        ).fetchone():
            if self._automatic_analyses_current(db, json.loads(existing["result_json"])):
                break
            fingerprint = _sha({"input": fingerprint, "superseded_batch": existing["id"]})
        return existing, fingerprint

    @staticmethod
    def _check_previous_signals(current, selected):
        # A pre-upgrade native batch could contain a number for a clipped detector.
        # Check only lines actually selected then. A historical PDT has no scan window.
        for sample in current["rows"].values():
            for line in sample["line_results"]:
                if line["line_id"] not in selected:
                    continue
                if line["excluded"]:
                    raise PostProcessingError("analysis_file_excluded", "此重复已被质控剔除")
                if issue := quantitation_error(line["intermediates"]):
                    raise PostProcessingError(issue["code"], issue["message"])

    def _sample_inputs(self, db: sqlite3.Connection, sources: list[str]) -> tuple[dict[str, dict], list[dict]]:
        """Read mutable capture settings separately from the immutable spectrum digest."""
        selected, references = self._history_inputs(db, sources)
        for source in sources:
            kind, value = self.repository._split(source)
            if kind == "sample":
                if not value.isdigit():
                    raise PostProcessingError("postprocessing_record_invalid", "样品记录 ID 无效")
                selected[source] = int(value)
        if not selected:
            return {}, references
        rows = AcquisitionService.analysis_sample_inputs(db, list(selected.values()))
        samples = SampleQueries(db)
        result = {}
        for source, sample_id in selected.items():
            row = rows.get(sample_id)
            if row is None or samples.recalculable_sample(sample_id) is None:
                raise PostProcessingError("postprocessing_sample_not_found", "重算样品不可用，请核对保存状态和方法版本", status_code=404)
            result[source] = {key: row[key] for key in (
                "id", "task_id", "repeat_index", "result_sha256", "sample_name", "sample_kind", "number_group",
                "number_position", "completed_and_finalized", "discarded", "method_version_id",
            )}
            result[source]["saved_line_positions"] = AcquisitionService.saved_line_positions(db, sample_id)
        return result, references

    def _intensity(self, db, run_id, method_version_id, profile, source_ids):
        try:
            return self.analysis.frozen_intensity(db, run_id, method_version_id, profile, source_ids)
        except AnalysisError as exc:
            raise PostProcessingError(exc.code, exc.message, status_code=exc.status_code, details=exc.details) from exc

    def recalculate(self, payload: dict[str, Any], actor_user_id: int | None = None) -> dict[str, Any]:
        source_ids = list(dict.fromkeys(str(value) for value in payload.get("source_record_ids") or []))
        if not source_ids:
            raise PostProcessingError("postprocessing_selection_empty", "至少选择一个重算源")
        method_version_id = int(payload.get("method_version_id"))
        profile = str(payload.get("calculation_profile") or "legacy_2_0_2")
        curve_ids = [int(value) for value in payload.get("curve_snapshot_ids") or []]
        drafts = {int(key): value for key, value in (payload.get("curve_drafts") or {}).items()}
        if not drafts.keys() <= set(curve_ids):
            raise PostProcessingError("postprocessing_curve_draft_unselected", "重算草稿必须对应所选曲线快照", status_code=422)
        expected_measure_time = payload.get("expected_measure_time")
        method_curve_ids = list(dict.fromkeys(key for key in curve_ids if key < 0))
        if method_curve_ids and (profile != "legacy_2_0_2" or any(
                self.repository._split(key)[0] not in {"result", "recalc"} for key in source_ids)):
            raise PostProcessingError("postprocessing_method_curve_source", "方法标准点拟合仅用于旧版 PDT 重算")
        with self.database.read() as db:
            db.execute("BEGIN")
            intensity = None
            if (run_id := payload.get("intensity_run_id")) is not None:
                intensity = self._intensity(db, run_id, method_version_id, profile, source_ids)
                source_ids = list(intensity["rows"])
            sample_inputs, references = self._sample_inputs(db, source_ids)
            fingerprint = _sha({
                **(intensity["reference"] if intensity else {}),
                **({"intensity_references": references} if references else {}),
                **({"signal_validation": _SIGNAL_VALIDATION} if sample_inputs else {}),
                # Raw samples with saved centers must be searched again. Keep historical intensity files intact.
                **({"saved_position_mode": "search_center"} if not intensity and any(
                    facts["saved_line_positions"] for facts in sample_inputs.values()) else {}),
                "recalculation_revision": 4 if any(key.startswith("result:") for key in source_ids) else 2,
                # A saved curve may predate extrapolation. Do not reuse a capped batch for a new calculation.
                **({"curve_evaluation": "unbounded_v1"} if profile == "legacy_2_0_2" else {}),
                "sample_inputs": sample_inputs,
                "source_record_ids": source_ids,
                "method_version_id": method_version_id,
                "calculation_profile": profile,
                "curve_snapshot_ids": curve_ids,
                "expected_measure_time": expected_measure_time,
                'allow_older_method': bool(payload.get('allow_older_method')),
                **({"curve_drafts": drafts} if drafts else {}),
            })
            existing, fingerprint = self._existing_batch(db, fingerprint)
            method = self.methods.bind_snapshots(db).by_id(method_version_id, published_only=True)
        if existing is not None and not intensity:
            return self.repository._recalc_dict(existing)
        if method is None:
            raise PostProcessingError("postprocessing_method_not_found", "目标方法版本不存在或未发布", status_code=404)
        variants = {}
        try:
            saved = [key for key in curve_ids if key >= 0]
            evaluators = self.analysis.curve_evaluators(saved, method_version_id, profile) if saved or not method_curve_ids else {}
            for key in method_curve_ids:
                snapshot = self.analysis.recalculation_curve(key, drafts.get(key))["snapshot"]
                line_id = snapshot["line_id"]
                if snapshot["method_version_id"] != method_version_id:
                    raise PostProcessingError("analysis_curve_method_mismatch", "方法标准点与所选方法版本不一致")
                if line_id in evaluators:
                    raise PostProcessingError("analysis_curve_duplicate_line", "同一谱线只能选择一条曲线")
                variants[str(key)] = {field: snapshot[field] for field in (
                    "line_id", "method_version_id", "curve_source", "fit_mode", "coordinate_type",
                    "points", "fit", "result_sha256")}
                evaluators[line_id] = {"curve_snapshot_id": key, "fit": snapshot["fit"],
                                       "coordinate_type": snapshot["coordinate_type"],
                                       "curve_variant_sha256": snapshot["result_sha256"]}

            for evaluator in evaluators.values():
                snapshot_id = evaluator["curve_snapshot_id"]
                if snapshot_id < 0 or snapshot_id not in drafts:
                    continue
                snapshot = self.analysis.recalculation_curve(snapshot_id, drafts[snapshot_id])["snapshot"]
                variants[str(snapshot_id)] = {key: snapshot[key] for key in
                    ("line_id", "fit_mode", "coordinate_type", "points", "fit", "result_sha256")}
                evaluator.update(fit=snapshot["fit"], coordinate_type=snapshot["coordinate_type"],
                                 curve_variant_sha256=snapshot["result_sha256"])
        except AnalysisError as exc:
            raise PostProcessingError(exc.code, exc.message, details=exc.details, status_code=exc.status_code) from exc
        inputs = _RecalculationInputs(
            source_ids=source_ids,
            method_version_id=method_version_id,
            profile=profile,
            curve_ids=curve_ids,
            expected_measure_time=expected_measure_time,
            fingerprint=fingerprint,
            method_payload=method.payload,
            evaluators=evaluators,
            intensity=intensity,
            intensity_references=references,
            sample_inputs=sample_inputs,
            curve_variants=variants,
            allow_older_method=bool(payload.get('allow_older_method')),
            method_modified_at=method.payload.get('legacy_migration', {}).get('modified_at'),
        )
        analysis = self._analyse_samples(inputs, actor_user_id)
        # 分析任务已独立提交并不可变；本事务只装配批次，保留并审计已提交运行。
        with self.database.write() as db:
            db.execute("BEGIN IMMEDIATE")
            if intensity and intensity != self._intensity(db, run_id, method_version_id, profile, source_ids):
                raise PostProcessingError("postprocessing_intensity_changed", "原强度或质控已变化，请重新打开强度文件")
            if self._sample_inputs(db, source_ids) != (sample_inputs, references):
                raise PostProcessingError(
                    "postprocessing_sample_changed", "重算期间样号或谱线位置发生变化，请核对后重新计算",
                    status_code=409, details={"retained_analysis_run_ids": analysis.created_runs},
                )
            existing = db.execute(
                "SELECT * FROM postprocessing_recalculation_runs WHERE input_sha256=?", (fingerprint,)
            ).fetchone()
            if existing is not None:
                if analysis.created_runs:
                    db.execute(
                        (
                            "INSERT INTO audit_events(actor_user_id,action,target_type,details_json,created_a"
                            "t) VALUES (?,'postprocessing.recalculate.retained','postprocessing',?,?)"
                        ),
                        (
                            actor_user_id,
                            _json(
                                {
                                    "retained_analysis_run_ids": analysis.created_runs,
                                    "existing_batch_id": existing["id"],
                                    "reason": "concurrent_duplicate",
                                }
                            ),
                            utc_now(),
                        ),
                    )
                return self.repository._recalc_dict(existing)
            method = self.methods.bind_snapshots(db).by_id(method_version_id, published_only=True)
            if method is None:
                raise PostProcessingError(
                    "postprocessing_method_not_found", "目标方法版本不存在或未发布", status_code=404
                )
            result, blocked = self._collect_source_results(db, inputs, method.method.id, analysis)
            if blocked:
                result["discarded_sources"] = [item["id"] for item in result["sources"]]
                result["sources"] = []
                result["retained_analysis_run_ids"] = analysis.created_runs
            elif not intensity and analysis.created_runs:
                result["intensity_references"] = references + [
                    self._analysis_reference(db, item, method_version_id, profile)
                    for item in result["sources"] if item.get("analysis_run_id")
                ]
            return self._save_batch(db, inputs, result, blocked, actor_user_id)

    def _analyse_samples(self, inputs: _RecalculationInputs, actor_user_id: int | None) -> _SampleAnalysis:
        """顺序执行样品分析，记录已创建任务和阻断原因，沿用分析服务的提交行为。"""
        outcome = _SampleAnalysis()
        sample_sources = [
            identifier for identifier in inputs.source_ids if self.repository._split(identifier)[0] == "sample"
        ]
        for sample_source in sample_sources:
            try:
                if inputs.intensity:
                    analysis_run = inputs.intensity["rows"][sample_source]
                else:
                    analysis_run = self.analysis.create_run(
                        {
                            "name": "S18 精确版本重算",
                            "acquisition_sample_ids": [int(self.repository._split(sample_source)[1])],
                            "method_version_id": inputs.method_version_id,
                            "calculation_profile": inputs.profile,
                        },
                        actor_user_id,
                    )
                    outcome.created_runs.append(int(analysis_run["id"]))
                    # A captured point can be changed between the initial read and
                    # the analysis transaction, even if restored before batch commit.
                    frozen = analysis_run.get("input_snapshot", {}).get("samples", [])
                    facts = inputs.sample_inputs[sample_source]
                    if frozen and (frozen[0].get("saved_line_positions", {}) != facts["saved_line_positions"]
                                   or frozen[0]["name"] != facts["sample_name"]
                                   or frozen[0].get("number_group") != facts["number_group"]
                                   or frozen[0].get("number_position") != facts["number_position"]):
                        raise PostProcessingError(
                            "postprocessing_sample_changed", "样品分析输入已变化，请刷新重算来源",
                            status_code=409, details={"retained_analysis_run_ids": outcome.created_runs},
                        )
                    analysis_run = self.analysis.start(int(analysis_run["id"]), actor_user_id)
                    while analysis_run.get("status") == "running":
                        analysis_run = self.analysis.step(int(analysis_run["id"]), actor_user_id)
                if analysis_run.get("status") != "completed":
                    outcome.blocked.append(
                        {
                            "id": sample_source,
                            "code": "analysis_run_not_completed",
                            "analysis_run_id": analysis_run.get("id"),
                            "status": analysis_run.get("status"),
                        }
                    )
                else:
                    lines, diagnostics = self._calculate_sample_lines(analysis_run, sample_source, inputs)
                    invalid = next((item for item in diagnostics if item.get("blocking")), None)
                    if invalid or not lines:
                        outcome.blocked.append(
                            {
                                "id": sample_source,
                                "code": invalid["code"] if invalid else "postprocessing_recalculation_no_lines",
                                "message": (f"{sample_source} · {invalid['line_id']} {invalid['message']}，无法定量"
                                            if invalid else "没有可用的重算谱线"),
                                "analysis_run_id": analysis_run.get("id"),
                                "diagnostics": diagnostics,
                            }
                        )
                    else:
                        outcome.results[sample_source] = {
                            "analysis_run_id": analysis_run.get("id"),
                            "status": "partial" if diagnostics else "recalculated",
                            "lines": lines,
                            "diagnostics": diagnostics,
                        }
            except AnalysisError as exc:
                outcome.blocked.append(
                    {"id": sample_source, "code": exc.code, "message": exc.message, "details": exc.details}
                )
        return outcome

    @staticmethod
    def _calculate_sample_lines(
        analysis_run: dict[str, Any],
        sample_source: str,
        inputs: _RecalculationInputs,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """未选曲线仅作提示，选中谱线不能定量则阻断整批。"""
        diagnostics: list[dict[str, Any]] = []
        lines: list[dict[str, Any]] = []
        sample_names = {int(item["position"]): str(item["sample_name"]) for item in analysis_run.get("samples", [])}
        capture = inputs.sample_inputs[sample_source]
        for item in analysis_run.get("line_results", []):
            if item.get("line_type") != "analysis":
                continue
            evaluator = inputs.evaluators.get(str(item.get("line_id")))
            if evaluator is None:
                diagnostics.append({"line_id": item.get("line_id"), "code": "curve_snapshot_missing"})
                continue
            if item.get("excluded"):
                diagnostics.append({"line_id": item["line_id"], "blocking": True, "code": "analysis_file_excluded",
                                    "message": "此重复已被质控剔除"})
                continue
            intermediates = item.get("intermediates") or {}
            invalid = quantitation_error(intermediates)
            if invalid:
                diagnostics.append({"line_id": item["line_id"], "blocking": True, **invalid})
                continue
            signal = float(item["quantitative_signal"])
            value = evaluate_curve(evaluator["fit"], signal, evaluator["coordinate_type"])
            lines.append(
                {
                    "sample_index": int(item["sample_position"]),
                    "sample_name": sample_names.get(int(item["sample_position"]), sample_source),
                    "source_record_id": sample_source,
                    "acquisition_sample_id": capture["id"],
                    "acquisition_task_id": capture["task_id"],
                    "repeat_index": analysis_run.get("analysis_repeat_number", int(capture["repeat_index"]) + 1),
                    "position_source": intermediates.get("position_source"),
                    "ccd_point": item["peak_position"] + 1 if "peak_position" in item else None,
                    "line_id": item["line_id"],
                    "element": item["element"],
                    "wavelength_nm": item["wavelength_nm"],
                    "quantitative_signal": item["quantitative_signal"],
                    "calculated_value": value,
                    **curve_range_status(evaluator["fit"], signal, evaluator["coordinate_type"], value),
                    "unit": next((line.get("unit", "") for line in inputs.method_payload.get("lines", [])
                                  if str(line.get("id")) == str(item["line_id"])), ""),
                    "curve_snapshot_id": evaluator["curve_snapshot_id"],
                    **({"curve_variant_sha256": evaluator["curve_variant_sha256"]}
                       if "curve_variant_sha256" in evaluator else {}),
                    "calculation_profile": inputs.profile,
                }
            )
        return lines, diagnostics

    def _collect_source_results(
        self,
        db: sqlite3.Connection,
        inputs: _RecalculationInputs,
        method_id: int,
        analysis: _SampleAnalysis,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """按输入顺序装配三类来源；不同来源分别保留自己的检查和错误规则。"""
        result: dict[str, Any] = {
            **(inputs.intensity["reference"] if inputs.intensity else {}),
            **({"intensity_references": inputs.intensity_references} if inputs.intensity_references else {}),
            **({"signal_validation": _SIGNAL_VALIDATION} if inputs.sample_inputs else {}),
            "sources": [],
            "sample_input_sha256": {source: _sha(facts) for source, facts in inputs.sample_inputs.items()},
            "method_version_id": inputs.method_version_id,
            "calculation_profile": inputs.profile,
            "curve_snapshot_ids": inputs.curve_ids,
        }
        blocked: list[dict[str, Any]] = []
        for source_id in inputs.source_ids:
            kind, value = self.repository._split(source_id)
            if not value.isdigit() and kind != "recalc":
                raise PostProcessingError("postprocessing_record_invalid", "源记录 ID 无效")
            if kind == "result":
                source, issue = self._legacy_source(db, source_id, value, inputs, method_id)
            elif kind == "sample":
                source, issue = self._sample_source(db, source_id, value, inputs, analysis)
            elif kind == "recalc":
                source, issue = self._previous_source(db, source_id, value, inputs)
            else:
                raise PostProcessingError("postprocessing_source_kind_invalid", "重算源必须是 result、sample 或 recalc")
            if source is not None:
                result["sources"].append(source)
            if issue is not None:
                blocked.append(issue)
        blocked.extend(item for item in analysis.blocked if item not in blocked)
        return result, blocked

    def _legacy_source(
        self,
        db: sqlite3.Connection,
        source_id: str,
        value: str,
        inputs: _RecalculationInputs,
        method_id: int,
    ) -> _SourceOutcome:
        """读取并检查旧结果，复用已有 PDT 解码与旧算法计算。"""
        row = ResultSources(db).get(int(value))
        if row is None:
            raise PostProcessingError("postprocessing_result_not_found", "结果矩阵不存在", status_code=404)
        payload_json = json.loads(row["payload_json"] or "{}")
        legacy_target = payload_json.get("method_target_id")
        legacy_id = payload_json.get('method_legacy_id')
        if legacy_id is None and legacy_target is None:
            return None, {'id': source_id, 'code': 'postprocessing_method_identity_missing', 'message': 'PDT 没有可核对的方法标识'}
        target_legacy_id = inputs.method_payload.get('legacy_migration', {}).get('legacy_method_id')
        if legacy_id is not None and (target_legacy_id is None or str(legacy_id) != str(target_legacy_id)):
            return None, {'id': source_id, 'code': 'method_legacy_id_mismatch', 'source_method_legacy_id': legacy_id,
                          'message': 'PDT 旧方法编号与所选方法不一致'}
        imported = LegacyMigrationService.method_candidates(db, legacy_id) if legacy_id is not None else ()
        targets = pdt_targets(payload_json, imported)
        if targets and method_id not in targets:
            return None, {"id": source_id, "code": "method_version_mismatch", "source_method_target_id": legacy_target,
                          "message": "PDT 关联的方法与所选方法不一致，请核对同名方法"}
        modified = inputs.method_modified_at
        if isinstance(modified, dict):
            modified = modified.get('value')
        if modified and payload_json.get('measure_time') and not inputs.allow_older_method:
            from datetime import datetime, timezone
            try:
                source_time, modified_time = datetime.fromisoformat(payload_json['measure_time']), datetime.fromisoformat(str(modified))
                source_time = source_time.astimezone(timezone.utc) if source_time.tzinfo else source_time.replace(tzinfo=timezone.utc)
                modified_time = modified_time.astimezone(timezone.utc) if modified_time.tzinfo else modified_time.replace(tzinfo=timezone.utc)
                if source_time < modified_time:
                    return None, {'id': source_id, 'code': 'postprocessing_older_pdt_confirmation_required', 'message': 'PDT 早于方法修改时间，请明确确认后重算', 'method_modified_at': modified}
            except ValueError:
                return None, {'id': source_id, 'code': 'postprocessing_method_time_invalid', 'message': '方法修改时间无法核对'}
        if (
            inputs.expected_measure_time
            and payload_json.get("measure_time")
            and str(payload_json["measure_time"]) != str(inputs.expected_measure_time)
        ):
            return None, {
                "id": source_id,
                "code": "measure_time_mismatch",
                "source_measure_time": payload_json["measure_time"],
                "expected_measure_time": inputs.expected_measure_time,
            }
        try:
            recalculated = self._recalculate_legacy_result(
                row, inputs.method_payload, inputs.evaluators, inputs.profile
            )
        except PostProcessingError as exc:
            return None, {"id": source_id, "code": exc.code, "message": exc.message, "details": exc.details}
        for line in recalculated["lines"]:
            line["source_record_id"] = source_id
        return {"id": source_id, **recalculated}, None

    def _sample_source(
        self,
        db: sqlite3.Connection,
        source_id: str,
        value: str,
        inputs: _RecalculationInputs,
        analysis: _SampleAnalysis,
    ) -> _SourceOutcome:
        """检查已固化样品的版本和时间，再接入前面完成的分析结果。"""
        sample = SampleQueries(db).recalculable_sample(int(value))
        if sample is None:
            raise PostProcessingError("postprocessing_sample_not_found", "转换样品不存在或尚未固化", status_code=404)
        if int(sample["method_version_id"] or 0) != inputs.method_version_id:
            return None, {
                "id": source_id,
                "code": "method_version_mismatch",
                "sample_method_version_id": sample["method_version_id"],
            }
        if (
            inputs.expected_measure_time
            and sample["measure_time"]
            and str(sample["measure_time"]) != str(inputs.expected_measure_time)
        ):
            return None, {
                "id": source_id,
                "code": "measure_time_mismatch",
                "source_measure_time": sample["measure_time"],
                "expected_measure_time": inputs.expected_measure_time,
            }
        if source_id in analysis.results:
            return {"id": source_id, "source_sha256": sample["result_sha256"], **analysis.results[source_id]}, None
        else:
            matching_block = next((item for item in analysis.blocked if item.get("id") == source_id), None)
            if matching_block is None:
                return None, {"id": source_id, "code": "analysis_run_not_completed"}
        return None, None

    @staticmethod
    def _previous_source(
        db: sqlite3.Connection,
        source_id: str,
        value: str,
        inputs: _RecalculationInputs,
    ) -> _SourceOutcome:
        """已有重算批次仅在方法、算法和曲线版本全部相同时复用。"""
        row = db.execute(
            (
                "SELECT status, result_json, result_sha256, method_version_id, calculation_profile, "
                "curve_snapshot_ids_json FROM postprocessing_recalculation_runs WHERE id=?"
            ),
            (value,),
        ).fetchone()
        if row is None:
            raise PostProcessingError("postprocessing_recalc_not_found", "重算批次不存在", status_code=404)
        previous = json.loads(row["result_json"])
        if (
            row["status"] != "completed"
            or int(row["method_version_id"]) != inputs.method_version_id
            or str(row["calculation_profile"]) != inputs.profile
            or json.loads(row["curve_snapshot_ids_json"]) != inputs.curve_ids
            or previous.get("curve_variants", {}) != inputs.curve_variants
        ):
            return None, {"id": source_id, "code": "recalculation_version_mismatch"}
        if "sample_input_sha256" not in previous or any(
            _sha(inputs.sample_inputs.get(key)) != digest for key, digest in previous["sample_input_sha256"].items()
        ):
            return None, {"id": source_id, "code": "postprocessing_sample_changed",
                          "message": "历史批次未核对当前样号或谱线位置，请选择原始记录重新计算"}
        return {
            "id": source_id,
            "source_sha256": row["result_sha256"],
            "status": "recalculated",
            "lines": [line for source in previous.get("sources", []) for line in source.get("lines", [])],
        }, None

    @staticmethod
    def _save_batch(
        db: sqlite3.Connection,
        inputs: _RecalculationInputs,
        result: dict[str, Any],
        blocked: list[dict[str, Any]],
        actor_user_id: int | None,
    ) -> dict[str, Any]:
        """在调用方事务中写入批次结果及审计，不自行提交。"""
        status = "blocked" if blocked else "completed"
        result["blocked"] = blocked
        if inputs.curve_variants:
            result["curve_variants"] = inputs.curve_variants
        digest = _sha(result)
        run_id = f"s18-recalc-{uuid.uuid4().hex}"
        report = {
            "source_count": len(inputs.source_ids),
            "completed_count": len(result["sources"]),
            "blocked_count": len(blocked),
            "atomic_rollback": bool(blocked),
            "analysis_committed_separately": inputs.intensity is None,
            **(inputs.intensity["reference"] if inputs.intensity else {}),
            "retained_analysis_run_ids": result.get("retained_analysis_run_ids", []),
            "idempotent_input_sha256": inputs.fingerprint,
            'allow_older_method': inputs.allow_older_method,
            'method_modified_at': inputs.method_modified_at,
        }
        if inputs.curve_variants:
            report["curve_variant_sha256"] = {key: curve["result_sha256"] for key, curve in inputs.curve_variants.items()}
        first_block = blocked[0] if blocked else None
        db.execute(
            (
                "INSERT INTO postprocessing_recalculation_runs(id,input_sha256,status,source_reco"
                "rd_ids_json,source_hashes_json,method_version_id,calculation_profile,curve_snaps"
                "hot_ids_json,result_json,report_json,result_sha256,created_by,created_at,complet"
                "ed_at,error_code,error_message) VALUES (?,?,?, ?,?,?,?,?,?,?,?,?,?,?,?,?)"
            ),
            (
                run_id,
                inputs.fingerprint,
                status,
                _json(inputs.source_ids),
                _json([item.get("source_sha256") for item in result["sources"]]),
                inputs.method_version_id,
                inputs.profile,
                _json(inputs.curve_ids),
                _json(result),
                _json(report),
                digest,
                actor_user_id,
                utc_now(),
                utc_now(),
                first_block.get("code") if first_block else None,
                first_block.get("message", "重算批次因输入或版本校验失败而回滚") if first_block else None,
            ),
        )
        db.execute(
            (
                "INSERT INTO audit_events(actor_user_id,action,target_type,target_id,details_json"
                ",created_at) VALUES (?, 'postprocessing.recalculate', 'postprocessing', NULL, "
                "?, ?)"
            ),
            (actor_user_id, _json(report | {"run_id": run_id}), utc_now()),
        )
        return {"id": run_id, "status": status, "input_sha256": inputs.fingerprint, "result": result, "report": report}
