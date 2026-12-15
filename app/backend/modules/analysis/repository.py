"""分析模块共享查询、结果装配与事务内写入辅助；不创建独立写事务。"""

from __future__ import annotations
from .rules import _operational_lines, _analysis_lines, _base_curve_points, _qc_group_publishable

import json
import sqlite3
from typing import Any
from ...db import Database, utc_now
from ..methods import MethodService
from .errors import AnalysisError
from .serialization import _json
from .curve_range import annotate_merged_results, curve_range_status


def _complete_early_band_summaries(db: sqlite3.Connection, snapshot: dict[str, Any]) -> None:
    """Expand the original three-field band references for display only."""
    from ..acquisition import AcquisitionError, AcquisitionService

    for sample in snapshot.get("samples") or []:
        if not isinstance(sample, dict):
            continue
        bands = sample.get("bands")
        if not bands or not all(band.keys() == {"ccd_index", "points_count", "mean_sha256"} for band in bands):
            continue
        try:
            source = AcquisitionService.band_metadata(db, sample["id"])
        except AcquisitionError as exc:
            raise AnalysisError(exc.code, exc.message, details=exc.details) from exc
        # Frozen references predate turn sequences. Never infer a turn from a CCD number alone.
        expanded = []
        for band in bands:
            matches = [item for item in source if band.items() <= item.items()]
            if len(matches) != 1:
                raise AnalysisError("analysis_snapshot_band_mismatch", "历史分析谱带与原始采集记录不一致",
                                    details={"sample_id": sample["id"], "ccd_index": band["ccd_index"]})
            expanded.append(matches[0])
        sample["bands"] = expanded


class AnalysisRepository:
    def __init__(self, database: Database, *, methods: MethodService):
        self.database = database
        self.methods = methods

    @staticmethod
    def _actor(db: sqlite3.Connection, actor_user_id: int | None) -> int | None:
        if actor_user_id is None:
            return None
        return actor_user_id if db.execute("SELECT 1 FROM users WHERE id=?", (actor_user_id,)).fetchone() else None

    @staticmethod
    def _audit(db: sqlite3.Connection, actor: int | None, action: str, run_id: int, details: dict[str, Any]) -> None:
        db.execute(
            (
                "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, "
                "details_json, created_at) VALUES (?, ?, 'analysis', ?, ?, ?)"
            ),
            (actor, action, run_id, _json(details), utc_now()),
        )

    @staticmethod
    def _message(
        db: sqlite3.Connection, run_id: int, level: str, code: str, message: str, details: dict[str, Any] | None = None
    ) -> None:
        db.execute(
            "INSERT INTO analysis_messages(run_id, level, code, message, details_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (run_id, level, code, message, _json(details or {}), utc_now()),
        )


    def _context(self, db: sqlite3.Connection, run_id: int) -> tuple[sqlite3.Row, dict[str, Any], list[dict[str, Any]]]:
        run = db.execute("SELECT * FROM analysis_runs WHERE id=?", (run_id,)).fetchone()
        if run is None:
            raise AnalysisError("analysis_run_not_found", "分析运行不存在", status_code=404)
        version = self.methods.bind_snapshots(db).by_id(run["method_version_id"])
        if version is None:
            raise AnalysisError("analysis_method_version_not_found", "分析运行引用的方法版本不存在")
        payload = version.payload
        legacy_line_map = json.loads(run["input_snapshot_json"]).get("legacy_line_map")
        return run, payload, _operational_lines(payload, legacy_line_map=legacy_line_map)


    @staticmethod
    def _latest_qc(db: sqlite3.Connection, run_id: int, *, required: bool = True) -> dict | None:
        row = db.execute(
            "SELECT * FROM analysis_qc_snapshots WHERE run_id=? ORDER BY sequence DESC LIMIT 1", (run_id,)
        ).fetchone()
        if row is None and required:
            raise AnalysisError("analysis_qc_missing", "请先计算重复测量质控")
        return AnalysisRepository._current_qc(db, row) if row else None

    @staticmethod
    def _current_qc(db, row) -> dict:
        groups = json.loads(row['groups_json'])
        # 旧快照可能沿用了剔除或恢复前的确认。当前视图依据不可变决定重新识别该状态。
        if any(group['warning_accepted'] for group in groups):
            last_accept = {(item['acquisition_task_id'], item['sample_group_position'], item['line_id']): item['id']
                           for item in db.execute(
                "SELECT id, acquisition_task_id, sample_group_position, line_id FROM analysis_qc_decisions "
                "WHERE run_id=? AND action='accept' AND line_result_id IS NULL ORDER BY id", (row['run_id'],),
            )}
            for group in groups:
                if group['warning_accepted']:
                    key = group['acquisition_task_id'], group.get('sample_group_position'), group['line_id']
                    group['warning_accepted'] = last_accept.get(key, 0) > max(
                        (member['last_decision_id'] or 0 for member in group['members']), default=0,
                    )
        return dict(row) | {'groups_json': _json(groups), 'publishable': all(_qc_group_publishable(group) for group in groups)
                            if groups else bool(row['publishable'])}


    @staticmethod
    def _line_qc_groups(qc, line_id: str) -> list[dict]:
        return [group for group in json.loads(qc['groups_json']) if group['line_id'] == line_id]

    @classmethod
    def _current_line_qc_ids(cls, db, run_id: int, line_id: str, latest_qc) -> list[int]:
        # 其他谱线的质控决定不使本线已确认的拟合过期。
        groups = cls._line_qc_groups(latest_qc, line_id)
        return [row['id'] for row in db.execute(
            'SELECT id, groups_json FROM analysis_qc_snapshots WHERE run_id=? ORDER BY sequence DESC', (run_id,)
        ) if row['id'] == latest_qc['id'] or cls._line_qc_groups(row, line_id) == groups]

    def _curve_workspace(
        self, db: sqlite3.Connection, run_id: int, line: dict[str, Any], qc: sqlite3.Row,
        current_qc_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        line_id = str(line['id'])
        if current_qc_ids is None:
            current_qc_ids = self._current_line_qc_ids(db, run_id, line_id, qc)
        latest = next((item for item in db.execute(
            'SELECT * FROM analysis_curve_adjustment_sets WHERE run_id=? AND line_id=? ORDER BY sequence DESC',
            (run_id, line_id),
        ) if item['qc_snapshot_id'] in current_qc_ids), None)
        if latest is None:
            run = db.execute('SELECT method_version_id,calculation_profile FROM analysis_runs WHERE id=?', (run_id,)).fetchone()
            stored = None
            if run['calculation_profile'] == 'legacy_2_0_2':
                previous = db.execute(
                    'SELECT cs.points_json FROM analysis_active_curves ac JOIN analysis_curve_snapshots cs '
                    'ON cs.id=ac.curve_snapshot_id JOIN analysis_runs ar ON ar.id=ac.run_id '
                    'WHERE ar.method_version_id=? AND ar.calculation_profile=? AND cs.line_id=? AND ar.id<>? AND cs.publishable=1 '
                    'AND cs.qc_snapshot_id=(SELECT id FROM analysis_qc_snapshots WHERE run_id=ar.id ORDER BY sequence DESC LIMIT 1) '
                    'ORDER BY cs.id DESC LIMIT 1',
                    (run['method_version_id'], run['calculation_profile'], str(line['id']), run_id),
                ).fetchone()
                stored = json.loads(previous[0]) if previous else [point for point in line.get('standard_points', []) if point.get('intensity_valid')]
            return {
                "fit_mode": line.get("fit_mode", "linear"),
                "coordinate_type": line.get("coordinate_type", "normal"),
                "points": _base_curve_points(line, json.loads(qc["groups_json"]), stored),
                "adjustment_set_id": None,
                "sequence": 0,
            }
        return {
            "fit_mode": latest["fit_mode"],
            "coordinate_type": latest["coordinate_type"],
            "points": json.loads(latest["points_json"]),
            "adjustment_set_id": int(latest["id"]),
            "sequence": int(latest["sequence"]),
        }

    @staticmethod
    def _curve_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        for field in ("points_json", "fit_json", "diagnostics_json", "chart_json"):
            item[field.removesuffix("_json")] = json.loads(item.pop(field))
        item["publishable"] = bool(item["publishable"])
        return item

    def _run_dict(
        self, db: sqlite3.Connection, run_id: int, *, include_sample_sources: bool = True,
    ) -> dict[str, Any]:
        row = db.execute("SELECT * FROM analysis_runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise AnalysisError("analysis_run_not_found", "分析运行不存在", status_code=404)
        method = self.methods.bind_snapshots(db).identity(row["method_id"])
        if method is None:
            raise AnalysisError("analysis_run_not_found", "分析运行不存在", status_code=404)
        result = dict(row)
        measurement_calibration = result.pop('measurement_calibration_json')
        if measurement_calibration is not None:
            result['measurement_calibration'] = json.loads(measurement_calibration)
        result["method_name"] = method.name
        result["slow_mode"] = bool(result["slow_mode"])
        for field in ("input_snapshot_json", "failure_details_json"):
            result[field.removesuffix("_json")] = json.loads(
                result.pop(field) or ("{}" if field == "failure_details_json" else "{}")
            )
        _complete_early_band_summaries(db, result["input_snapshot"])
        samples: list[dict[str, Any]] = []
        # 样品输入及结果矩阵按已保存位置还原，保持本次分析的样品顺序。
        for sample in db.execute(
            "SELECT * FROM analysis_run_samples WHERE run_id=? ORDER BY position", (run_id,)
        ).fetchall():
            item = dict(sample)
            item["result_matrix"] = json.loads(item.pop("result_matrix_json") or "[]")
            samples.append(item)
        result["samples"] = samples
        if include_sample_sources:
            from ..acquisition import AcquisitionService

            numbering = result["input_snapshot"].get("sample_numbering") or {}
            source_ids = [sample["acquisition_sample_id"] for sample in samples]
            source_ids.extend(numbering.get("source_sample_ids") or [])
            result["sample_sources"] = AcquisitionService.analysis_sample_sources(db, list(dict.fromkeys(source_ids)))
        result["line_results"] = []
        for line in db.execute(
            "SELECT * FROM analysis_line_results WHERE run_id=? ORDER BY sample_position, line_position", (run_id,)
        ).fetchall():
            item = dict(line)
            item["intermediates"] = json.loads(item.pop("intermediates_json"))
            result["line_results"].append(item)
        # 只有仍待处理的检查点进入当前干预区，历史人工决定另列，不能互相替代。
        checkpoint = db.execute(
            "SELECT * FROM analysis_checkpoints WHERE run_id=? ORDER BY sequence DESC LIMIT 1", (run_id,)
        ).fetchone()
        result["checkpoint"] = None
        if checkpoint is not None:
            item = dict(checkpoint)
            item["spectrum_window"] = json.loads(item.pop("spectrum_window_json"))
            item["candidate"] = json.loads(item.pop("candidate_json"))
            result["checkpoint"] = item
        result["interventions"] = [
            dict(item)
            for item in db.execute(
                "SELECT * FROM analysis_interventions WHERE run_id=? ORDER BY id", (run_id,)
            ).fetchall()
        ]
        result["messages"] = [
            {**dict(item), "details": json.loads(item["details_json"]), **{"details_json": None}}
            for item in db.execute("SELECT * FROM analysis_messages WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
        ]
        for message in result["messages"]:
            message.pop("details_json", None)
        decisions = [
            dict(item)
            for item in db.execute(
                "SELECT * FROM analysis_qc_decisions WHERE run_id=? ORDER BY id", (run_id,)
            ).fetchall()
        ]
        # 质控快照按序还原，最新一条决定当前统计，但旧版仍保留供追溯。
        qc_rows = db.execute(
            "SELECT * FROM analysis_qc_snapshots WHERE run_id=? ORDER BY sequence", (run_id,)
        ).fetchall()
        qc_snapshots = []
        for snapshot in qc_rows:
            item = dict(snapshot)
            item["groups"] = json.loads(item.pop("groups_json"))
            item["publishable"] = bool(item["publishable"])
            qc_snapshots.append(item)
        latest_qc_row = self._current_qc(db, qc_rows[-1]) if qc_rows else None
        latest_qc = None
        if latest_qc_row:
            latest_qc = qc_snapshots[-1] | {'groups': json.loads(latest_qc_row['groups_json']),
                                            'publishable': latest_qc_row['publishable']}
        result["quality"] = {
            "latest_snapshot": latest_qc,
            "snapshot_history": [
                {key: item[key] for key in ("id", "sequence", "publishable", "result_sha256", "created_at")}
                for item in qc_snapshots
            ],
            "decisions": decisions,
        }
        version = self.methods.bind_snapshots(db).by_id(row["method_version_id"])
        payload = version.payload if version else {}
        active = {
            str(item["line_id"]): int(item["curve_snapshot_id"])
            for item in db.execute("SELECT * FROM analysis_active_curves WHERE run_id=?", (run_id,)).fetchall()
        }
        curve_lines: list[dict[str, Any]] = []
        curve_fits = {}
        # 曲线页面同时读取固定方法谱线、当前质控工作区、拟合快照和发布指针。
        for line in _analysis_lines(payload):
            line_id = str(line["id"])
            current_qc_ids = self._current_line_qc_ids(db, run_id, line_id, latest_qc_row) if latest_qc_row else []
            snapshots = [
                self._curve_row(item) | {'qc_current': item['qc_snapshot_id'] in current_qc_ids}
                for item in db.execute(
                    "SELECT * FROM analysis_curve_snapshots WHERE run_id=? AND line_id=? ORDER BY sequence",
                    (run_id, line_id),
                ).fetchall()
            ]
            for snapshot in snapshots:
                fit, coordinate = snapshot["fit"], snapshot["coordinate_type"]
                curve_fits[snapshot["id"]] = (fit, coordinate)
                for preview in snapshot["diagnostics"].get("sample_preview", []):
                    if "range_status" not in preview:
                        preview.update(curve_range_status(fit, preview.get("intensity"), coordinate,
                                                          preview.get("calculated_value")))
            workspace = (
                self._curve_workspace(db, run_id, line, latest_qc_row, current_qc_ids)
                if latest_qc_row is not None
                else {
                    "fit_mode": line.get("fit_mode", "linear"),
                    "coordinate_type": line.get("coordinate_type", "normal"),
                    "points": [],
                    "adjustment_set_id": None,
                    "sequence": 0,
                }
            )
            curve_lines.append(
                {
                    "line_id": line_id,
                    "element": line.get("element", ""),
                    "wavelength_nm": float(line.get("wavelength_nm", 0)),
                    "unit": line.get("unit", ""),
                    "decimal_places": line.get("decimal_places", 2),
                    "workspace": workspace,
                    "snapshots": snapshots,
                    "active_curve_snapshot_id": active.get(line_id),
                    "control_adaptations": [dict(row) | {'snapshot': json.loads(row['snapshot_json'])}
                        for row in db.execute('SELECT * FROM analysis_control_adaptations WHERE run_id=? AND line_id=? ORDER BY id',
                                              (run_id, line_id)).fetchall()],
                }
            )
        actions: list[dict[str, Any]] = []
        for action in db.execute(
            "SELECT * FROM analysis_curve_actions WHERE run_id=? ORDER BY id", (run_id,)
        ).fetchall():
            item = dict(action)
            item["before"] = json.loads(item.pop("before_json"))
            item["after"] = json.loads(item.pop("after_json"))
            actions.append(item)
        curve_results = [
            dict(item) | {"is_standard": bool(item["is_standard"])}
            for item in db.execute(
                "SELECT * FROM analysis_curve_results WHERE run_id=? ORDER BY id", (run_id,)
            ).fetchall()
        ]
        for entry in curve_results:
            curve = curve_fits.get(entry["curve_snapshot_id"])
            if curve:
                entry.update(curve_range_status(curve[0], entry["intensity"], curve[1], entry["calculated_value"]))
        merges: list[dict[str, Any]] = []
        # 最终合并和打印任务各自保留快照及来源哈希，界面展示历史而不重算覆盖。
        for merge in db.execute(
            "SELECT * FROM analysis_result_merges WHERE run_id=? ORDER BY sequence", (run_id,)
        ).fetchall():
            item = dict(merge)
            item["curve_snapshot_ids"] = json.loads(item.pop("curve_snapshot_ids_json"))
            item["results"] = json.loads(item.pop("results_json"))
            annotate_merged_results(item["results"], curve_fits)
            merges.append(item)
        print_jobs = [
            dict(item)
            for item in db.execute(
                (
                    "SELECT id, run_id, curve_snapshot_id, mode, request_json, content_sha256, byte_length,"
                    " actor_user_id, created_at FROM analysis_curve_print_jobs WHERE run_id=? ORDER BY id"
                ),
                (run_id,),
            ).fetchall()
        ]
        for item in print_jobs:
            item["request"] = json.loads(item.pop("request_json"))
        result["curves"] = {
            "lines": curve_lines,
            "actions": actions,
            "results": curve_results,
            "merges": merges,
            "print_jobs": print_jobs,
        }
        return result

    def run(self, run_id: int, *, include_sample_sources: bool = True) -> dict[str, Any]:
        with self.database.read() as db:
            return self._run_dict(db, run_id, include_sample_sources=include_sample_sources)
