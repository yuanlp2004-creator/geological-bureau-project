"""标准曲线调整、拟合、发布及结果合并事务。"""

from __future__ import annotations
from .rules import _analysis_lines, _qc_group_publishable

import json
import math
import sqlite3
from typing import Any
from ...db import Database, utc_now
from .errors import AnalysisError
from .serialization import _json, _sha
from .algorithms import fit_curve, evaluate_curve, FIT_MODES, COORDINATE_TYPES
from .repository import AnalysisRepository
from .control_adaptation import adapt_control
from .legacy_curves import evaluate_legacy_standard, legacy_curve_chart
from .curve_range import curve_range_status


def published_line_curves(db, version_id: int, profile: str) -> dict[str, dict]:
    curves: dict[str, dict] = {}
    for curve in db.execute(
        "SELECT c.line_id, s.id, s.fit_json, s.coordinate_type, s.qc_snapshot_id, s.run_id FROM analysis_active_curves c "
        "JOIN analysis_curve_snapshots s ON s.id=c.curve_snapshot_id JOIN analysis_runs r ON r.id=c.run_id "
        "WHERE r.method_version_id=? AND r.calculation_profile=? AND s.publishable=1 "
        "ORDER BY c.updated_at DESC, s.id DESC", (version_id, profile),
    ):
        line_id = curve['line_id']
        if line_id in curves:
            continue
        qc = AnalysisRepository._latest_qc(db, curve['run_id'])
        groups = AnalysisRepository._line_qc_groups(qc, line_id)
        if (groups and all(_qc_group_publishable(group) for group in groups) and curve['qc_snapshot_id']
                in AnalysisRepository._current_line_qc_ids(db, curve['run_id'], line_id, qc)):
            curves[line_id] = dict(curve)
    return curves


def fit_standard_points(points, fit_mode, coordinate, profile):
    active = [item for item in points if item["adjusted_intensity"] is not None and item["active"]]
    fit = fit_curve([item["adjusted_intensity"] for item in active],
                    [item["standard_value"] for item in active], fit_mode, coordinate,
                    calculation_profile=profile)
    if profile == "legacy_2_0_2":
        # CalResult caps against the standard series, including its disabled points.
        fit["legacy_maximum_content"] = max(item["standard_value"] for item in points)
    return fit


class CurveService:
    def __init__(self, database: Database, repository: AnalysisRepository):
        self.database = database
        self.repository = repository

    def _save_workspace(
        self,
        db: sqlite3.Connection,
        run_id: int,
        line_id: str,
        qc_id: int,
        workspace: dict[str, Any],
        actor_user_id: int | None,
    ) -> int:
        sequence = int(
            db.execute(
                "SELECT COALESCE(MAX(sequence),0)+1 FROM analysis_curve_adjustment_sets WHERE run_id=? AND line_id=?",
                (run_id, line_id),
            ).fetchone()[0]
        )
        stored = {
            "fit_mode": workspace["fit_mode"],
            "coordinate_type": workspace["coordinate_type"],
            "points": workspace["points"],
        }
        cursor = db.execute(
            (
                "INSERT INTO analysis_curve_adjustment_sets(run_id, line_id, qc_snapshot_id, "
                "sequence, fit_mode, coordinate_type, points_json, workspace_sha256, created_by, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            (
                run_id,
                line_id,
                qc_id,
                sequence,
                workspace["fit_mode"],
                workspace["coordinate_type"],
                _json(workspace["points"]),
                _sha(stored),
                self.repository._actor(db, actor_user_id),
                utc_now(),
            ),
        )
        return int(cursor.lastrowid)

    def curve_action(
        self, run_id: int, line_id: str, request: dict[str, Any], actor_user_id: int | None = None
    ) -> dict[str, Any]:
        action, reason = str(request["action"]), str(request.get("reason") or "").strip()
        with self.database.write() as db:
            run, payload, _ = self.repository._context(db, run_id)
            if run["status"] != "completed":
                raise AnalysisError("analysis_curve_run_incomplete", "只有已完成的分析可以调整标准曲线")
            line = next((item for item in _analysis_lines(payload) if str(item["id"]) == line_id), None)
            if line is None:
                raise AnalysisError("analysis_curve_line_not_found", "分析线不存在", status_code=404)
            qc = self.repository._latest_qc(db, run_id)
            workspace = self.repository._curve_workspace(db, run_id, line, qc)
            # 拷贝操作前的点集用于审计，后续调整只作用于工作区，不覆盖既有曲线快照。
            before = {
                "fit_mode": workspace["fit_mode"],
                "coordinate_type": workspace["coordinate_type"],
                "points": json.loads(_json(workspace["points"])),
            }
            index = request.get("point_index")
            adaptation = None
            point = (
                None
                if index is None
                else next((item for item in workspace["points"] if item["point_index"] == int(index)), None)
            )
            # The old Raw/RawAll controls restore intensity while retaining point activation.
            # Keep the existing API default for clients that explicitly use the full reset.
            if action == "adapt_control":
                control_id = request.get("control_task_id")
                group = next((item for item in json.loads(qc['groups_json'])
                              if item['line_id'] == line_id and item.get('management_sample')
                              and item['acquisition_task_id'] == control_id
                              and item.get('sample_group_position') == request.get('control_sample_group_position')), None)
                if group is None:
                    raise AnalysisError('analysis_control_not_found', '当前谱线没有所选管理样的有效质控组')
                target = request.get('control_value')
                if target is None:
                    raise AnalysisError('analysis_control_value_invalid', '必须输入管理样给定含量')
                adaptation = adapt_control(workspace, group, float(target))
            elif action == "set_fit":
                if request.get("fit_mode") not in FIT_MODES:
                    raise AnalysisError("analysis_curve_fit_mode_invalid", "拟合方式无效", status_code=422)
                workspace["fit_mode"] = request["fit_mode"]
            elif action == "set_coordinate":
                if request.get("coordinate_type") not in COORDINATE_TYPES:
                    raise AnalysisError("analysis_curve_coordinate_invalid", "坐标方式无效", status_code=422)
                workspace["coordinate_type"] = request["coordinate_type"]
            elif action in {"set_active", "adjust", "restore"}:
                if point is None:
                    raise AnalysisError("analysis_curve_point_not_found", "标准点不存在", status_code=404)
                if action == "set_active":
                    if request.get("active") is None:
                        raise AnalysisError("analysis_curve_active_required", "必须提供标准点启用状态", status_code=422)
                    point["active"] = bool(request["active"])
                elif action == "adjust":
                    value = request.get("adjusted_intensity")
                    if value is None or not math.isfinite(float(value)):
                        raise AnalysisError(
                            "analysis_curve_adjustment_invalid", "修正强度必须是有限数字", status_code=422
                        )
                    point["adjusted_intensity"] = float(value)
                else:
                    point["adjusted_intensity"] = point["original_intensity"]
            elif action == "restore_all":
                for item in workspace["points"]:
                    item["adjusted_intensity"] = item["original_intensity"]
                    if request.get('restore_activation', True):
                        item["active"] = item["original_active"]
            else:
                raise AnalysisError("analysis_curve_action_invalid", "曲线调整动作无效", status_code=422)
            after = {
                "fit_mode": workspace["fit_mode"],
                "coordinate_type": workspace["coordinate_type"],
                "points": workspace["points"],
            }
            # 工作区快照、操作前后值和审计在同一事务中保存，便于追踪人工调整。
            adjustment_id = self._save_workspace(db, run_id, line_id, int(qc["id"]), workspace, actor_user_id)
            if adaptation is not None:
                adaptation |= {'run_id': run_id, 'line_id': line_id, 'qc_snapshot_id': int(qc['id']),
                               'adjustment_set_id': adjustment_id, 'before': before, 'after': after, 'reason': reason}
                db.execute('INSERT INTO analysis_control_adaptations(run_id,line_id,qc_snapshot_id,adjustment_set_id,'
                           'snapshot_json,snapshot_sha256,created_at) VALUES (?,?,?,?,?,?,?)',
                           (run_id, line_id, qc['id'], adjustment_id, _json(adaptation), _sha(adaptation), utc_now()))
            cursor = db.execute(
                (
                    "INSERT INTO analysis_curve_actions(run_id, line_id, qc_snapshot_id, action, point_index,"
                    " before_json, after_json, reason, actor_user_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                ),
                (
                    run_id,
                    line_id,
                    qc["id"],
                    'adjust' if adaptation is not None else action,
                    index,
                    _json(before),
                    _json(after),
                    reason,
                    self.repository._actor(db, actor_user_id),
                    utc_now(),
                ),
            )
            self.repository._audit(
                db,
                self.repository._actor(db, actor_user_id),
                f"analysis.curve.{action}",
                run_id,
                {
                    "line_id": line_id,
                    "action_id": int(cursor.lastrowid),
                    "adjustment_set_id": adjustment_id,
                    "qc_snapshot_id": int(qc["id"]),
                    "reason": reason,
                },
            )
        return self.repository.run(run_id)

    @staticmethod
    def _fit_diagnostics(fit: dict[str, Any], points: list[dict[str, Any]], coordinate_type: str) -> dict[str, Any]:
        legacy = fit.get("calculation_profile") == "legacy_2_0_2"
        rows: list[dict[str, Any]] = []
        for point in points:
            intensity = float(point["adjusted_intensity"])
            try:
                calculated = (evaluate_legacy_standard(fit, intensity) if legacy
                              else evaluate_curve(fit, intensity, coordinate_type))
            except (AnalysisError, ArithmeticError):
                if point["active"]:
                    raise
                continue
            expected = float(point["standard_value"])
            residual = calculated - expected
            rows.append(
                {
                    **point,
                    "calculated_value": calculated,
                    "residual": residual,
                    "relative_error_percent": None if expected == 0 else 100.0 * (-residual if legacy else residual) / expected,
                }
            )
        active = [item for item in rows if item["active"]]
        expected_values = [float(item["standard_value"]) for item in active]
        calculated_values = [float(item["calculated_value"]) for item in active]
        mean_x, mean_y = sum(expected_values) / len(active), sum(calculated_values) / len(active)
        numerator = sum((x - mean_x) * (y - mean_y) for x, y in zip(expected_values, calculated_values, strict=True))
        denominator = math.sqrt(
            sum((x - mean_x) ** 2 for x in expected_values) * sum((y - mean_y) ** 2 for y in calculated_values)
        )
        return {
            "points": rows,
            "correlation": None if denominator == 0 else numerator / denominator,
            "rmse": math.sqrt(sum(item["residual"] ** 2 for item in active) / len(active)),
            "maximum_absolute_error": max(abs(item["residual"]) for item in active),
        }

    @staticmethod
    def _sample_preview(fit: dict[str, Any], groups: list[dict[str, Any]], line_id: str, coordinate: str) -> list[dict[str, Any]]:
        rows = []
        for group in groups:
            if group["line_id"] != line_id or group["sample_kind"] == "standard":
                continue
            intensity = group["statistics"]["mean"]
            calculated = None
            if intensity is not None:
                try:
                    calculated = evaluate_curve(fit, float(intensity), coordinate)
                except (AnalysisError, ArithmeticError):
                    pass
            rows.append({"sample_name": group["sample_name"], "intensity": intensity,
                         "calculated_value": calculated, "management_sample": group.get("management_sample", False),
                         **curve_range_status(fit, intensity, coordinate, calculated)})
        return rows

    @classmethod
    def _fit_points(cls, points, fit_mode, coordinate, profile):
        measured = [item for item in points if item["adjusted_intensity"] is not None]
        active = [item for item in measured if item["active"]]
        fit = fit_standard_points(points, fit_mode, coordinate, profile)
        if profile == "legacy_2_0_2":
            diagnostics = cls._fit_diagnostics(fit, measured, coordinate)
            chart = legacy_curve_chart(fit, [item["adjusted_intensity"] for item in measured])
        else:
            diagnostics = cls._fit_diagnostics(fit, active, coordinate)
            low = min(float(item["adjusted_intensity"]) for item in active)
            high = max(float(item["adjusted_intensity"]) for item in active)
            intensities = [low + (high - low) * index / 120 for index in range(121)]
            chart = [{"intensity": intensity, "value": evaluate_curve(fit, intensity, coordinate)}
                     for intensity in intensities]
        return fit, diagnostics, chart

    def fit_standard_curve(
        self, run_id: int, line_id: str, request: dict[str, Any], actor_user_id: int | None = None
    ) -> dict[str, Any]:
        with self.database.write() as db:
            run, payload, _ = self.repository._context(db, run_id)
            if run["status"] != "completed":
                raise AnalysisError("analysis_curve_run_incomplete", "只有已完成的分析可以拟合标准曲线")
            line = next((item for item in _analysis_lines(payload) if str(item["id"]) == line_id), None)
            if line is None:
                raise AnalysisError("analysis_curve_line_not_found", "分析线不存在", status_code=404)
            qc = self.repository._latest_qc(db, run_id)
            workspace = self.repository._curve_workspace(db, run_id, line, qc)
            fit_mode = request.get("fit_mode") or workspace["fit_mode"]
            coordinate_type = request.get("coordinate_type") or workspace["coordinate_type"]
            if fit_mode != workspace["fit_mode"] or coordinate_type != workspace["coordinate_type"]:
                workspace["adjustment_set_id"] = None
            workspace["fit_mode"] = fit_mode
            workspace["coordinate_type"] = coordinate_type
            coordinate = workspace["coordinate_type"]
            fit, diagnostics, chart = self._fit_points(workspace["points"], fit_mode, coordinate, run["calculation_profile"])
            groups = self.repository._line_qc_groups(qc, line_id)
            diagnostics["sample_preview"] = self._sample_preview(fit, groups, line_id, coordinate)
            publishable = bool(groups) and all(_qc_group_publishable(group) for group in groups)
            adjustment_id = workspace["adjustment_set_id"] or self._save_workspace(
                db, run_id, line_id, int(qc["id"]), workspace, actor_user_id
            )
            sequence = int(
                db.execute(
                    "SELECT COALESCE(MAX(sequence),0)+1 FROM analysis_curve_snapshots WHERE run_id=? AND line_id=?",
                    (run_id, line_id),
                ).fetchone()[0]
            )
            snapshot = {
                "run_id": run_id,
                "line_id": line_id,
                "qc_snapshot_id": int(qc["id"]),
                "adjustment_set_id": adjustment_id,
                "sequence": sequence,
                "fit_mode": workspace["fit_mode"],
                "coordinate_type": workspace["coordinate_type"],
                "points": workspace["points"],
                "fit": fit,
                "diagnostics": diagnostics,
                "chart": chart,
                "publishable": publishable,
            }
            cursor = db.execute(
                (
                    "INSERT INTO analysis_curve_snapshots(run_id, line_id, qc_snapshot_id, "
                    "adjustment_set_id, sequence, fit_mode, coordinate_type, points_json, fit_json, "
                    "diagnostics_json, chart_json, publishable, result_sha256, created_by, "
                    "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                ),
                (
                    run_id,
                    line_id,
                    qc["id"],
                    adjustment_id,
                    sequence,
                    workspace["fit_mode"],
                    workspace["coordinate_type"],
                    _json(workspace["points"]),
                    _json(fit),
                    _json(diagnostics),
                    _json(chart),
                    int(publishable),
                    _sha(snapshot),
                    self.repository._actor(db, actor_user_id),
                    utc_now(),
                ),
            )
            snapshot_id = int(cursor.lastrowid)
            self.repository._audit(
                db,
                self.repository._actor(db, actor_user_id),
                "analysis.curve.fit",
                run_id,
                {
                    "line_id": line_id,
                    "curve_snapshot_id": snapshot_id,
                    "fit_mode": workspace["fit_mode"],
                    "coordinate_type": workspace["coordinate_type"],
                    "qc_snapshot_id": int(qc["id"]),
                    "reason": request.get("reason"),
                },
            )
        return self.repository.run(run_id)

    def recalculation_curves(self, limit: int) -> list[dict[str, Any]]:
        with self.database.read() as db:
            return [dict(row) for row in db.execute(
                "SELECT cs.id, cs.line_id, cs.fit_mode, cs.coordinate_type, cs.result_sha256, "
                "ar.method_version_id, ar.calculation_profile FROM analysis_curve_snapshots cs "
                "JOIN analysis_runs ar ON ar.id=cs.run_id WHERE cs.publishable=1 ORDER BY cs.id DESC LIMIT ?",
                (limit,),
            )]

    def recalculation_curve(self, snapshot_id: int, draft: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.database.read() as db:
            row = db.execute(
                "SELECT cs.*, ar.method_version_id, ar.calculation_profile FROM analysis_curve_snapshots cs "
                "JOIN analysis_runs ar ON ar.id=cs.run_id WHERE cs.id=? AND cs.publishable=1",
                (snapshot_id,),
            ).fetchone()
            if row is None:
                raise AnalysisError("analysis_curve_snapshot_not_found", "可用于重算的曲线快照不存在", status_code=404)
            method = self.repository.methods.bind_snapshots(db).by_id(row["method_version_id"], published_only=True)
            line = next((item for item in _analysis_lines(method.payload) if str(item["id"]) == row["line_id"]), None) if method else None
            if line is None:
                raise AnalysisError("analysis_curve_line_not_found", "曲线快照对应的谱线不存在", status_code=404)
            snapshot = self.repository._curve_row(row)
        snapshot["diagnostics"].pop("sample_preview", None)
        if draft is not None:
            by_index = {point["point_index"]: point for point in snapshot["points"]}
            seen = set()
            for change in draft["points"]:
                index = change["point_index"]
                if index not in by_index or index in seen:
                    raise AnalysisError("analysis_curve_point_not_found", "重算草稿包含未知或重复的标准点", status_code=422)
                seen.add(index)
                by_index[index].update(active=change["active"], adjusted_intensity=change["adjusted_intensity"])
            mode, coordinate = draft["fit_mode"], draft["coordinate_type"]
            fit, diagnostics, chart = self._fit_points(snapshot["points"], mode, coordinate, row["calculation_profile"])
            snapshot.update(fit_mode=mode, coordinate_type=coordinate, fit=fit, diagnostics=diagnostics, chart=chart)
            snapshot["result_sha256"] = _sha({
                "base_sha256": row["result_sha256"], "fit_mode": mode, "coordinate_type": coordinate,
                "points": snapshot["points"], "fit": fit,
            })
        return {"line_id": row["line_id"], "element": line["element"],
                "wavelength_nm": line["wavelength_nm"], "unit": line.get("unit", ""),
                "decimal_places": line.get("decimal_places", 3), "snapshot": snapshot}

    def curve_evaluators(
        self, snapshot_ids: list[int], method_version_id: int, calculation_profile: str
    ) -> dict[str, dict[str, Any]]:
        """Return immutable, version-checked curve evaluators for another application service."""

        requested = list(dict.fromkeys(int(value) for value in snapshot_ids))
        if not requested:
            raise AnalysisError("analysis_curve_selection_empty", "精确重算至少需要选择一个曲线快照")
        evaluators: dict[str, dict[str, Any]] = {}
        with self.database.read() as db:
            for snapshot_id in requested:
                row = db.execute(
                    "SELECT cs.*, ar.method_version_id, ar.calculation_profile "
                    "FROM analysis_curve_snapshots cs JOIN analysis_runs ar ON ar.id=cs.run_id WHERE cs.id=?",
                    (snapshot_id,),
                ).fetchone()
                if row is None:
                    raise AnalysisError(
                        "analysis_curve_snapshot_not_found",
                        "曲线快照不存在",
                        status_code=404,
                        details={"curve_snapshot_id": snapshot_id},
                    )
                if int(row["method_version_id"]) != int(method_version_id):
                    raise AnalysisError(
                        "analysis_curve_method_mismatch",
                        "曲线快照与目标方法版本不一致",
                        details={
                            "curve_snapshot_id": snapshot_id,
                            "curve_method_version_id": int(row["method_version_id"]),
                            "method_version_id": int(method_version_id),
                        },
                    )
                if str(row["calculation_profile"]) != str(calculation_profile):
                    raise AnalysisError(
                        "analysis_curve_profile_mismatch",
                        "曲线快照与目标计算档案不一致",
                        details={
                            "curve_snapshot_id": snapshot_id,
                            "curve_profile": row["calculation_profile"],
                            "calculation_profile": calculation_profile,
                        },
                    )
                if not bool(row["publishable"]):
                    raise AnalysisError(
                        "analysis_curve_not_publishable",
                        "所选曲线快照不可发布",
                        details={"curve_snapshot_id": snapshot_id},
                    )
                line_id = str(row["line_id"])
                if line_id in evaluators:
                    raise AnalysisError(
                        "analysis_curve_duplicate_line", "同一谱线只能选择一个曲线快照", details={"line_id": line_id}
                    )
                evaluators[line_id] = {
                    "curve_snapshot_id": snapshot_id,
                    "line_id": line_id,
                    "fit": json.loads(row["fit_json"]),
                    "coordinate_type": str(row["coordinate_type"]),
                    "result_sha256": str(row["result_sha256"]),
                }
        return evaluators

    def publish_standard_curve(
        self, run_id: int, line_id: str, curve_snapshot_id: int, reason: str, actor_user_id: int | None = None
    ) -> dict[str, Any]:
        with self.database.write() as db:
            run, payload, _ = self.repository._context(db, run_id)
            if run["status"] != "completed":
                raise AnalysisError("analysis_curve_run_incomplete", "只有已完成的分析可以发布标准曲线")
            curve = db.execute(
                "SELECT * FROM analysis_curve_snapshots WHERE id=? AND run_id=? AND line_id=?",
                (curve_snapshot_id, run_id, line_id),
            ).fetchone()
            if curve is None:
                raise AnalysisError("analysis_curve_snapshot_not_found", "曲线快照不存在", status_code=404)
            latest_qc = self.repository._latest_qc(db, run_id)
            if curve['qc_snapshot_id'] not in self.repository._current_line_qc_ids(db, run_id, line_id, latest_qc):
                raise AnalysisError("analysis_curve_qc_stale", "质控决定已变化，请基于最新质控重新拟合")
            groups = self.repository._line_qc_groups(latest_qc, line_id)
            blocked = [item['sample_name'] for item in groups if not _qc_group_publishable(item)]
            if blocked:
                raise AnalysisError(
                    'analysis_curve_qc_unresolved', '请逐组复核当前谱线的重复性提示后再发布曲线',
                    details={'line_id': line_id, 'sample_names': blocked},
                )
            if not groups or not curve['publishable']:
                raise AnalysisError('analysis_curve_not_publishable', '当前质控或拟合结果不可发布')
            fit, coordinate_type = json.loads(curve["fit_json"]), str(curve["coordinate_type"])
            line = next((item for item in _analysis_lines(payload) if str(item["id"]) == line_id), None)
            if line is None:
                raise AnalysisError("analysis_curve_line_not_found", "分析线不存在", status_code=404)
            standards = line.get("standard_points") or []
            standard_values = {
                str(item.get("name") or f"S{index + 1}").strip().casefold(): float(item["value"])
                for index, item in enumerate(standards)
            }
            for group in groups:
                intensity = float(group["statistics"]["mean"])
                calculated = evaluate_curve(fit, intensity, coordinate_type)
                standard_value = (
                    standard_values.get(str(group["sample_name"]).strip().casefold())
                    if group["sample_kind"] == "standard"
                    else None
                )
                # A standard without a value for this element is still a standard,
                # not an unknown sample to include in the final report.
                is_standard = group["sample_kind"] == "standard"
                result = {
                    "curve_snapshot_id": curve_snapshot_id,
                    "acquisition_task_id": group["acquisition_task_id"],
                    "sample_name": group["sample_name"],
                    "sample_kind": group["sample_kind"],
                    "is_standard": is_standard,
                    "standard_value": standard_value,
                    **({"sample_group_position": group["sample_group_position"]}
                       if "sample_group_position" in group else {}),
                    "effective_count": group["statistics"]["effective_count"],
                    "intensity": intensity,
                    "calculated_value": calculated,
                }
                db.execute(
                    (
                        "INSERT OR IGNORE INTO analysis_curve_results(run_id, curve_snapshot_id, "
                        "acquisition_task_id, sample_name, sample_kind, is_standard, standard_value, "
                        "effective_count, intensity, calculated_value, result_sha256, created_at, sample_group_position) VALUES "
                        "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    ),
                    (
                        run_id,
                        curve_snapshot_id,
                        group["acquisition_task_id"],
                        group["sample_name"],
                        group["sample_kind"],
                        int(is_standard),
                        standard_value,
                        group["statistics"]["effective_count"],
                        intensity,
                        calculated,
                        _sha(result),
                        utc_now(),
                        group.get("sample_group_position"),
                    ),
                )
            db.execute(
                (
                    "INSERT INTO analysis_active_curves(run_id, line_id, curve_snapshot_id, "
                    "updated_by, updated_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT(run_id,line_id) DO "
                    "UPDATE SET curve_snapshot_id=excluded.curve_snapshot_id, "
                    "updated_by=excluded.updated_by, updated_at=excluded.updated_at"
                ),
                (run_id, line_id, curve_snapshot_id, self.repository._actor(db, actor_user_id), utc_now()),
            )
            self.repository._audit(
                db,
                self.repository._actor(db, actor_user_id),
                "analysis.curve.publish",
                run_id,
                {
                    "line_id": line_id,
                    "curve_snapshot_id": curve_snapshot_id,
                    "result_sha256": curve["result_sha256"],
                    "reason": reason,
                },
            )
        return self.repository.run(run_id)

    def merge_results(self, run_id: int, reason: str, actor_user_id: int | None = None) -> dict[str, Any]:
        with self.database.write() as db:
            run, payload, _ = self.repository._context(db, run_id)
            if run["status"] != "completed":
                raise AnalysisError("analysis_merge_run_incomplete", "只有已完成的分析可以合并结果")
            lines = _analysis_lines(payload)
            active_rows = db.execute(
                "SELECT ac.line_id, ac.curve_snapshot_id FROM analysis_active_curves ac WHERE ac.run_id=?", (run_id,)
            ).fetchall()
            active = {str(row["line_id"]): int(row["curve_snapshot_id"]) for row in active_rows}
            missing = [str(line["id"]) for line in lines if str(line["id"]) not in active]
            if missing:
                raise AnalysisError(
                    "analysis_merge_curves_missing", "所有分析线必须先发布曲线", details={"line_ids": missing}
                )
            qc = self.repository._latest_qc(db, run_id)
            stale = [
                line_id
                for line_id, snapshot_id in active.items()
                if db.execute(
                    "SELECT qc_snapshot_id FROM analysis_curve_snapshots WHERE id=?", (snapshot_id,)
                ).fetchone()[0] not in self.repository._current_line_qc_ids(db, run_id, line_id, qc)
            ]
            if stale or not all(_qc_group_publishable(group) for group in json.loads(qc['groups_json'])):
                raise AnalysisError(
                    "analysis_merge_qc_stale",
                    "质控已变化，请重新拟合并发布各分析线曲线后再合并",
                    details={"line_ids": stale},
                )
            candidates: dict[tuple[int, str], list[dict[str, Any]]] = {}
            sample_meta: dict[int, dict[str, Any]] = {}
            line_by_id = {str(line["id"]): line for line in lines}
            for line_id, snapshot_id in active.items():
                snapshot = db.execute(
                    'SELECT points_json, fit_json, coordinate_type FROM analysis_curve_snapshots WHERE id=?',
                    (snapshot_id,),
                ).fetchone()
                curve_points = json.loads(snapshot['points_json'])
                fit = json.loads(snapshot['fit_json'])
                valid_contents = sorted(float(point['standard_value']) for point in curve_points if point.get('adjusted_intensity') is not None)
                switch_content = sum(valid_contents[-2:]) / 2 if valid_contents else 0
                for row in db.execute(
                    "SELECT * FROM analysis_curve_results WHERE curve_snapshot_id=? AND is_standard=0 ORDER BY acquisition_task_id",
                    (snapshot_id,),
                ).fetchall():
                    task_id = int(row["acquisition_task_id"])
                    group_position = row["sample_group_position"]
                    group_key = task_id if group_position is None else group_position
                    line = line_by_id[line_id]
                    sample_meta[group_key] = {
                        "acquisition_task_id": task_id,
                        **({"sample_group_position": group_position} if group_position is not None else {}),
                        "sample_name": row["sample_name"],
                        "sample_kind": row["sample_kind"],
                    }
                    candidates.setdefault((group_key, str(line["element"])), []).append(
                        {
                            "line_id": line_id,
                            "wavelength_nm": float(line["wavelength_nm"]),
                            "curve_snapshot_id": snapshot_id,
                            "value": float(row["calculated_value"]),
                            "unit": line.get("unit", ""),
                            "decimal_places": line.get("decimal_places", 2),
                            "intensity": float(row["intensity"]),
                            **curve_range_status(fit, row["intensity"], snapshot["coordinate_type"], row["calculated_value"]),
                            "valid_range_min": float(line.get("valid_range_min", 0)),
                            "valid_range_max": float(line.get("valid_range_max", 9_999_999)),
                            "line_order": int(line.get("order", 0)),
                            "legacy_switch_content": switch_content,
                        }
                    )
            merged_samples: list[dict[str, Any]] = []
            for task_id in sorted(sample_meta):
                values: list[dict[str, Any]] = []
                for (candidate_task, element), items in sorted(
                    candidates.items(), key=lambda entry: (entry[0][0], min(item["line_order"] for item in entry[1]))
                ):
                    if candidate_task != task_id:
                        continue
                    items.sort(key=lambda item: item["line_order"])
                    if run['calculation_profile'] == 'legacy_2_0_2':
                        from .legacy_curves import merge_legacy_lines
                        selected = merge_legacy_lines(items)
                    else:
                        selected = next(
                            (item for item in items if item["valid_range_min"] <= item["value"] <= item["valid_range_max"]),
                            items[-1],
                        )
                    values.append(
                        {
                            "element": element,
                            **{key: value for key, value in selected.items() if key != "line_order"},
                            "candidate_count": len(items),
                        }
                    )
                merged_samples.append({**sample_meta[task_id], "values": values})
            curve_ids = [active[str(line["id"])] for line in lines]
            sequence = int(
                db.execute(
                    "SELECT COALESCE(MAX(sequence),0)+1 FROM analysis_result_merges WHERE run_id=?", (run_id,)
                ).fetchone()[0]
            )
            snapshot = {"sequence": sequence, "curve_snapshot_ids": curve_ids, "results": merged_samples}
            cursor = db.execute(
                (
                    "INSERT INTO analysis_result_merges(run_id, sequence, curve_snapshot_ids_json, "
                    "results_json, result_sha256, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, "
                    "?)"
                ),
                (
                    run_id,
                    sequence,
                    _json(curve_ids),
                    _json(merged_samples),
                    _sha(snapshot),
                    self.repository._actor(db, actor_user_id),
                    utc_now(),
                ),
            )
            merge_id = int(cursor.lastrowid)
            self.repository._audit(
                db,
                self.repository._actor(db, actor_user_id),
                "analysis.results.merge",
                run_id,
                {
                    "merge_id": merge_id,
                    "curve_snapshot_ids": curve_ids,
                    "sample_count": len(merged_samples),
                    "reason": reason,
                },
            )
        return self.repository.run(run_id)
