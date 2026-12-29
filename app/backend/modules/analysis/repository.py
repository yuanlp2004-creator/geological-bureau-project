"""分析模块共享查询、结果装配与事务内写入辅助；不创建独立写事务。"""

from __future__ import annotations
from .rules import _operational_lines, _analysis_lines, _base_curve_points, _qc_group_publishable, method_baseline
from .rules import (_measurement_flags, _measurement_warnings, blocking_measurement_warning,
                    internal_standard_diagnostic, reviewed_peak_notes)
from .measurement_evidence import measurement_details

import json
import sqlite3
from collections import Counter
from typing import Any
from ...audit import existing_actor_id, record_event
from ...db import Database, utc_now
from ..methods import MethodService
from .errors import AnalysisError
from .serialization import _json
from .curve_range import annotate_merged_results, curve_range_status
from .curve_sources import CurveSources
from .algorithms import evaluate_curve, repeat_statistics
from .reference_correction import eligible_reference, reference_memory, sample_key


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

    _actor = staticmethod(existing_actor_id)

    @staticmethod
    def _audit(db: sqlite3.Connection, actor: int | None, action: str, run_id: int, details: dict[str, Any]) -> None:
        record_event(db, actor, action, "analysis", run_id, details)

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
    def _latest_qc(db: sqlite3.Connection, run_id: int, *, required: bool = True, measurements=None) -> dict | None:
        row = db.execute(
            "SELECT * FROM analysis_qc_snapshots WHERE run_id=? ORDER BY sequence DESC LIMIT 1", (run_id,)
        ).fetchone()
        if row is None and required:
            raise AnalysisError("analysis_qc_missing", "请先计算重复测量质控")
        return AnalysisRepository._current_qc(db, row, measurements) if row else None

    @staticmethod
    def _current_qc(db, row, measurements=None) -> dict:
        groups = json.loads(row['groups_json'])
        # 旧版可能将缺峰或饱和的观察值计入均值。仅重建当前视图，保留原快照与报告。
        if measurements is None:
            measurements = measurement_details(db, row["run_id"])
        invalid = {key: flags for key, item in measurements.items() if (flags := _measurement_flags(item))}
        # A snapshot alone cannot authorize a reading. Check the recorded
        # individual decision even for historical curve snapshots.
        reviews = {d["id"]: d["line_result_id"] for d in db.execute(
            "SELECT id,line_result_id FROM analysis_qc_decisions WHERE run_id=? AND action='accept' "
            "AND line_result_id IS NOT NULL AND actor_user_id IS NOT NULL AND length(trim(reason))>0", (row["run_id"],)
        )} if invalid else {}
        for group in groups if invalid else ():
            changed = False
            for member in group["members"]:
                result_id = member["line_result_id"]
                flags = invalid.get(result_id)
                if flags:
                    fallback = measurements[result_id].get("peak_fallback") if not flags.get("saturated") else None
                    confirmed = bool(fallback and member["included"] and member.get("peak_confirmed")
                                     and member.get("peak_fallback") == fallback
                                     and reviews.get(member.get("last_decision_id")) == result_id)
                    if fallback != member.get("peak_fallback") or confirmed != bool(member.get("peak_confirmed")):
                        member.pop("peak_fallback", None)
                        member.pop("peak_confirmed", None)
                        if fallback:
                            member.update(peak_fallback=fallback, peak_confirmed=confirmed)
                        changed |= member["included"]
                if flags and not flags.items() <= member.items():
                    member.update(flags)
                    reason = measurements[member["line_result_id"]].get("invalid_internal_standard")
                    if isinstance(reason, str):
                        member["internal_error"] = reason
                    changed |= member["included"]
            if changed or (_measurement_warnings(group["members"]) and not blocking_measurement_warning(group)):
                group["statistics"] = repeat_statistics([m["value"] for m in group["members"]
                                                        if m["included"] and (not invalid.get(m["line_result_id"])
                                                                              or m.get("peak_confirmed"))])
                group["warnings"] = _measurement_warnings(group["members"])
                group["warning_accepted"] = False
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

    @staticmethod
    def _ambiguous_standards(groups: list[dict]) -> set[str]:
        counts = Counter(group["sample_name"].strip().casefold() for group in groups if group["sample_kind"] == "standard")
        return {name for name, count in counts.items() if count > 1}

    @staticmethod
    def _uses_ambiguous_standard(points: list[dict], ambiguous: set[str]) -> bool:
        return any(point.get("source") != "stored_standard" and point.get("qc_group")
                   and point["name"].strip().casefold() in ambiguous for point in points)

    @classmethod
    def _current_line_qc_ids(cls, db, run_id: int, line_id: str, latest_qc) -> list[int]:
        # 其他谱线的质控决定不使本线已确认的拟合过期。
        groups = cls._line_qc_groups(latest_qc, line_id)
        # 旧修正集可能取了同名组中的最后一组。保留历史，不能将其当作已明确来源的当前拟合。
        rejected = set()
        if ambiguous := cls._ambiguous_standards(groups):
            rejected = {row["qc_snapshot_id"] for row in db.execute(
                "SELECT qc_snapshot_id,points_json FROM analysis_curve_adjustment_sets WHERE run_id=? AND line_id=?",
                (run_id, line_id),
            ) if cls._uses_ambiguous_standard(json.loads(row["points_json"]), ambiguous)}
        return [row['id'] for row in db.execute(
            'SELECT id, groups_json FROM analysis_qc_snapshots WHERE run_id=? ORDER BY sequence DESC', (run_id,)
        ) if row["id"] not in rejected and (row['id'] == latest_qc['id'] or cls._line_qc_groups(row, line_id) == groups)]

    def check_recalculation_source(self, db, curve, cache=None) -> None:
        """按曲线绑定的质控版本检查旧测量，不用最新批次覆盖历史重算选择。"""
        key = curve["qc_snapshot_id"]
        if cache is None:
            cache = {}
        if key not in cache:
            qc = db.execute("SELECT * FROM analysis_qc_snapshots WHERE id=?", (key,)).fetchone()
            cache[key] = self._current_qc(db, qc)
        groups = self._line_qc_groups(cache[key], curve["line_id"])
        if any(_measurement_warnings(group["members"]) for group in groups):
            raise AnalysisError("analysis_curve_not_publishable", "所选曲线使用了饱和、缺峰或内标无效的重复，请重新拟合")
        if self._uses_ambiguous_standard(json.loads(curve["points_json"]), self._ambiguous_standards(groups)):
            raise AnalysisError("analysis_standard_number_duplicate", "所选曲线的同名标样来源不明确，请重新选择并拟合")
        method_key = (curve["method_version_id"], curve["calculation_profile"])
        if method_key not in cache:
            method = self.methods.bind_snapshots(db).by_id(curve["method_version_id"])
            cache[method_key] = CurveSources(db, curve, method.payload) if method else None
        if not cache[method_key] or not cache[method_key].accepts(curve):
            raise AnalysisError("analysis_curve_profile_mismatch", "无法核实标准强度与计算档案一致，请按当前档案重新拟合")

    @classmethod
    def _previous_curve(cls, db, run_id: int, line_id: str, sources: CurveSources):
        # 只在建批次前已保存的同版本、同计算档案内查找。新批次不能反向改变旧批次。
        candidates = db.execute(
            "SELECT cs.id,cs.run_id,cs.line_id,cs.qc_snapshot_id,cs.fit_mode,cs.coordinate_type,cs.points_json,"
            "cs.diagnostics_json FROM analysis_runs current JOIN analysis_runs ar "
            "ON ar.method_version_id=current.method_version_id AND ar.calculation_profile=current.calculation_profile "
            "JOIN analysis_curve_snapshots cs ON cs.run_id=ar.id "
            "LEFT JOIN analysis_active_curves ac ON ac.curve_snapshot_id=cs.id "
            "WHERE current.id=? AND ar.id<current.id AND cs.created_at<=current.created_at "
            "AND cs.line_id=? AND cs.publishable=1 "
            "AND (ac.curve_snapshot_id IS NOT NULL OR json_extract(cs.diagnostics_json,'$.saved_for_reuse')=1) "
            "ORDER BY cs.id DESC", (run_id, line_id),
        )
        for row in candidates:
            if row["run_id"] not in sources.previous_quality:
                sources.previous_quality[row["run_id"]] = cls._latest_qc(db, row["run_id"])
            qc = sources.previous_quality[row["run_id"]]
            groups = cls._line_qc_groups(qc, line_id)
            if (groups and all(_qc_group_publishable(group) for group in groups) and sources.accepts(row)
                    and row["qc_snapshot_id"] in cls._current_line_qc_ids(db, row["run_id"], line_id, qc)):
                return row
        return None

    def _curve_workspace(
        self, db: sqlite3.Connection, run_id: int, line: dict[str, Any], qc: sqlite3.Row,
        sources: CurveSources, current_qc_ids: list[int] | None = None,
    ) -> dict[str, Any]:
        line_id = str(line['id'])
        if current_qc_ids is None:
            current_qc_ids = self._current_line_qc_ids(db, run_id, line_id, qc)
        latest = next((item for item in db.execute(
            'SELECT * FROM analysis_curve_adjustment_sets WHERE run_id=? AND line_id=? ORDER BY sequence DESC',
            (run_id, line_id),
        ) if item['qc_snapshot_id'] in current_qc_ids and sources.accepts(item, adjustment=True)), None)
        if latest is None:
            previous = self._previous_curve(db, run_id, line_id, sources)
            stored = (json.loads(previous["points_json"]) if previous else
                      [point for point in line.get("standard_points") or []
                       if sources.method_compatible and point.get("intensity_valid")])
            points = _base_curve_points(line, json.loads(qc["groups_json"]), stored or None)
            return {
                "fit_mode": previous["fit_mode"] if previous else line.get("fit_mode", "linear"),
                "coordinate_type": previous["coordinate_type"] if previous else line.get("coordinate_type", "normal"),
                "points": sources.tag_points(points, previous["id"] if previous else None),
                "source_snapshot_id": previous["id"] if previous else None,
                "adjustment_set_id": None,
                "sequence": 0,
            }
        return {
            "fit_mode": latest["fit_mode"],
            "coordinate_type": latest["coordinate_type"],
            "points": sources.tag_points(json.loads(latest["points_json"])),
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

    @staticmethod
    def reference_context(db, run_id: int, line_id: str, sequence: int, diagnostics: dict) -> dict:
        if "group_reference_values" in diagnostics or sequence == 1:
            return diagnostics
        # 早期重拟合只保存了样号提示。用原校正证据还原组位，不能改写已签出的快照。
        values = {"reference_values": diagnostics.get("reference_values", {})}
        for row in db.execute(
            "SELECT json_extract(diagnostics_json,'$.correction') FROM analysis_curve_snapshots "
            "WHERE run_id=? AND line_id=? AND sequence<=? ORDER BY sequence", (run_id, line_id, sequence)
        ):
            if row[0]:
                values = reference_memory(values, True, json.loads(row[0]))
        return values

    @staticmethod
    def _reference_samples(groups: list[dict], snapshot: dict, workspace: dict, diagnostics: dict) -> list[dict]:
        # 本批按任务和组位识别。跨批同名只作为录入建议，不代替本次勾选。
        fit, coordinate = snapshot["fit"], snapshot["coordinate_type"]
        remembered = diagnostics.get("reference_values", {})
        current = {sample_key(r): r["standard_value"] for r in diagnostics.get(
            "group_reference_values", diagnostics.get("correction", {}).get("references", []))}
        ambiguous = set(diagnostics.get("ambiguous_reference_names", []))
        standards = {p["name"].strip().casefold(): p["standard_value"] for p in workspace["points"]}
        rows = []
        for group in groups:
            signal = group["statistics"]["mean"]
            name = group["sample_name"].strip().casefold()
            target = standards.get(name) if group["sample_kind"] == "standard" else None
            calculated = None
            if signal is not None:
                try:
                    calculated = evaluate_curve(fit, signal, coordinate)
                except (AnalysisError, ArithmeticError):
                    pass
            rows.append({
                "acquisition_task_id": group["acquisition_task_id"],
                "sample_group_position": group.get("sample_group_position"),
                "sample_name": group["sample_name"], "sample_kind": group["sample_kind"],
                "management_sample": group.get("management_sample", False),
                "eligible": eligible_reference(group) and calculated is not None,
                "reference_value": current.get(sample_key(group), None if name in ambiguous else remembered.get(name, target)),
                "intensity": signal, "calculated_value": calculated,
                **reviewed_peak_notes(group),
                **curve_range_status(fit, signal, coordinate, calculated),
            })
        return rows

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
            notices = AcquisitionService.sample_compensations(db, source_ids)
            for sample in samples:
                if sample["acquisition_sample_id"] in notices:
                    sample["compensation_notice"] = notices[sample["acquisition_sample_id"]]
            source_ids.extend(numbering.get("source_sample_ids") or [])
            result["sample_sources"] = AcquisitionService.analysis_sample_sources(db, list(dict.fromkeys(source_ids)))
        result["line_results"] = []
        line_rows = db.execute(
            "SELECT * FROM analysis_line_results WHERE run_id=? ORDER BY sample_position, line_position", (run_id,)
        ).fetchall()
        measurements = measurement_details(db, run_id, line_rows)
        for line in line_rows:
            item = dict(line)
            item.pop("intermediates_json")
            item["intermediates"] = measurements[item["id"]]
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
        latest_qc_row = self._current_qc(db, qc_rows[-1], measurements) if qc_rows else None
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
        # Older snapshots carry the failure reason on the measurement only. Enrich the
        # response, without changing stored QC, comparison of snapshots or prior reports.
        if latest_qc:
            invalid = {item["id"]: item["intermediates"]["invalid_internal_standard"]
                       for item in result["line_results"] if item["intermediates"].get("invalid_internal_standard")}
            lines = payload.get("lines") or []
            by_id = {str(line["id"]): line for line in lines}
            for group in latest_qc["groups"] if invalid else ():
                member = next((m for m in group["members"] if m["included"] and m["line_result_id"] in invalid
                               and not m.get("internal_error")), None)
                if member and group["line_id"] in by_id:
                    reason = invalid[member["line_result_id"]]
                    for warning in group["warnings"]:
                        if warning["code"] == "analysis_qc_internal_standard_invalid":
                            hint = internal_standard_diagnostic(by_id[group["line_id"]], lines, str(reason))
                            warning["message"] = f"{hint}。{warning['message']}"
        sources = CurveSources(db, row, payload)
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
                self._curve_row(item) | {'qc_current': item['qc_snapshot_id'] in current_qc_ids and sources.accepts(item)}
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
                                                          preview.get("calculated_value"), stored=True))
            workspace = (
                self._curve_workspace(db, run_id, line, latest_qc_row, sources, current_qc_ids)
                if latest_qc_row is not None
                else {
                    "fit_mode": line.get("fit_mode", "linear"),
                    "coordinate_type": line.get("coordinate_type", "normal"),
                    "points": [],
                    "adjustment_set_id": None,
                    "sequence": 0,
                }
            )
            current = snapshots[-1] if snapshots else None
            refs = []
            if (current and current["qc_current"] and current["adjustment_set_id"] == workspace["adjustment_set_id"]):
                context = self.reference_context(db, run_id, line_id, current["sequence"], current["diagnostics"])
                refs = self._reference_samples(self._line_qc_groups(latest_qc_row, line_id), current, workspace, context)
            baseline = method_baseline(line, workspace, method_compatible=sources.method_compatible)
            can_restore = (sum(p["active"] and p["adjusted_intensity"] is not None for p in baseline["points"]) >= 4
                           and (workspace["fit_mode"] != baseline["fit_mode"]
                                or workspace["coordinate_type"] != baseline["coordinate_type"]
                                or any(p["active"] != orig["active"] or p["adjusted_intensity"] != orig["adjusted_intensity"]
                                       for p, orig in zip(workspace["points"], baseline["points"]))))
            curve_lines.append(
                {
                    "line_id": line_id,
                    "reference_samples": refs,
                    "can_restore_method": can_restore,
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
                entry.update(curve_range_status(curve[0], entry["intensity"], curve[1], entry["calculated_value"], stored=True))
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
