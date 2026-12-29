"""分析运行流程与对外应用服务；显式组合质控、曲线和打印服务。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any
from ...db import Database, utc_now
from ..calculation_profile import calculation_profile
from ..methods import MethodService
from .errors import AnalysisError
from .serialization import _json, _sha
from .repository import AnalysisRepository
from .quality import QualityService
from .curves import CurveService
from .printing import CurvePrintingService
from .report_inputs import AnalysisReportReader
from .inputs import AnalysisInputs
from .legacy_import import import_legacy_sources
from .measurement_log import record_measurement
from .spectrum import analysis_spectrum


class AnalysisService:
    def __init__(self, database: Database, *, methods: MethodService, on_work_file=None):
        self.on_work_file = on_work_file
        self.database = database
        self.methods = methods
        self.inputs = AnalysisInputs(methods)
        self.repository = AnalysisRepository(database, methods=methods)
        self.quality = QualityService(database, self.repository)
        self.curves = CurveService(database, self.repository)
        self.printing = CurvePrintingService(database, self.repository)

    def bind_report_inputs(self, connection: sqlite3.Connection) -> AnalysisReportReader:
        return AnalysisReportReader(connection, self.methods)

    def calibration_preview(self, run_id: int, sample_position: int, *, scope: str = 'all',
                            measurement_passes: int | None = None, manual_points: dict[str, int] | None = None,
                            search_points: dict[str, int] | None = None) -> dict:
        from .daily_operations import preview_positions
        return preview_positions(self, run_id, sample_position, scope=scope, measurement_passes=measurement_passes,
                                 manual_points=manual_points, search_points=search_points)

    def save_calibration(self, run_id: int, sample_position: int, actor_user_id: int, *, mode: str = 'measured',
                         scope: str = 'all', measured_line_ids: list[str] | None = None, measurement_passes: int | None = None,
                         manual_points: dict[str, int] | None = None) -> dict:
        if mode not in {'measured', 'theoretical', 'stored'} or scope not in {'reference', 'all'}:
            raise AnalysisError('analysis_calibration_mode_invalid', '校正模式无效')
        measured = set(measured_line_ids) if measured_line_ids is not None else None
        if mode == 'measured' and measured is None and not manual_points:
            with self.database.read() as db:
                run, _, _ = self.repository._context(db, run_id)
                if run['status'] == 'draft':
                    raise AnalysisError('analysis_calibration_positions_required', '请重新校线并提交当前谱线位置')
        if manual_points and (mode != 'measured' or measured is not None and manual_points.keys() - measured):
            raise AnalysisError('analysis_manual_positions_invalid', '微调谱线必须包含在待保存的实测谱线中')
        preview = self.calibration_preview(run_id, sample_position, scope=scope, measurement_passes=measurement_passes,
                                           **({'manual_points': manual_points} if manual_points else {}))
        if not preview['positions']:
            raise AnalysisError('analysis_calibration_lines_invalid', '当前方法没有可保存的校正谱线')
        if measured is not None and (mode != 'measured' or not measured or not measured <= {str(row['line_id']) for row in preview['positions']}):
            raise AnalysisError('analysis_calibration_lines_invalid', '待保存的实测谱线与当前方法不符')
        for row in preview['positions']:
            line_mode = 'stored' if measured is not None and str(row['line_id']) not in measured else mode
            if line_mode == 'measured' and not row['found']:
                raise AnalysisError('analysis_calibration_peak_missing', '存在未找到有效峰的谱线，不能保存校正')
            row['measured_wavelength_nm'] = row[f'{line_mode}_wavelength_nm']
            row['found'] = True
        source = {'source_key': preview['source_key'], 'mode': mode, 'scope': scope}
        if measured is not None:
            source['measured_line_ids'] = sorted(measured)
        if manual_points:
            source['manual_points'] = manual_points
        preview['source_key'] = _sha(source)
        preview['mode'], preview['scope'] = mode, scope
        return self.methods.save_calibrated_positions(preview, actor_user_id)

    def time_series(self, run_id: int, sample_position: int, acquisition, include_mean: bool = True) -> dict:
        from .daily_operations import time_series
        return time_series(self, run_id, sample_position, acquisition, include_mean)

    def export_time_series(self, run_id: int, sample_position: int, acquisition, include_mean: bool, actor: int) -> tuple[bytes, str]:
        import csv
        import io
        import hashlib
        data = self.time_series(run_id, sample_position, acquisition, include_mean)
        stream = io.StringIO(newline='')
        writer = csv.writer(stream)
        keys = ['sample_name', 'line_id', 'element', 'wavelength_nm', 'point', 'cycle', 'seconds', 'intensity', 'background']
        writer.writerow(['样品', '谱线', '元素', '波长(nm)', '固定峰点(1起)', '周期', '时间(s)', '归一化强度', '背景(仅首行)'])
        for row in data['rows']:
            writer.writerow([row[key] for key in keys])
        content = stream.getvalue().encode('utf-8-sig')
        digest = hashlib.sha256(content).hexdigest()
        with self.database.write() as db:
            self.repository._audit(db, actor, 'analysis.time_series.export', run_id,
                {'sample_position': sample_position, 'include_mean': include_mean, 'input_sha256': data['input_sha256'],
                 'content_sha256': digest, 'row_count': len(data['rows'])})
        return content, digest


    def import_legacy_sources(
        self, record_ids: list[int], method_version_id: int, actor_user_id: int | None = None
    ) -> dict[str, Any]:
        if not record_ids or len(record_ids) != len(set(record_ids)) or len(record_ids) > 1000:
            raise AnalysisError("analysis_legacy_selection_invalid", "请选择不重复的旧样品记录")
        with self.database.write() as db:
            # Pin the header snapshot before deferring the first frame read.
            db.execute("BEGIN")
            return import_legacy_sources(db, self.repository, record_ids, method_version_id, actor_user_id)

    def options(self) -> dict[str, Any]:
        from ..acquisition import AcquisitionService
        from ..spectrum_migration import SpectrumMigrationService

        with self.database.read() as db:
            samples = AcquisitionService.analysis_sample_options(db)
            legacy_sources = SpectrumMigrationService.source_records(db, ("cdt", "cmt"))
            snapshots = self.methods.bind_snapshots(db).published()
            self.inputs.resolve_capture_kinds(samples, snapshots)
        methods = [
            {
                "method_version_id": item.version_id,
                "method_id": item.method.id,
                "version": item.version,
                "name": item.method.name,
                "calculation_profile": calculation_profile(item.payload.get("conditions", {})),
                "repeat_defaults": {
                    key: int(item.payload.get("conditions", {}).get(key) or 1)
                    for key in ("sample_repeats", "standard_repeats", "control_repeats")
                },
            }
            for item in snapshots
        ]
        return {
            "legacy_sources": legacy_sources,
            "profiles": ["legacy_2_0_2", "modern_v1"],
            "samples": samples,
            "method_versions": methods,
        }

    def create_run(self, payload: dict[str, Any], actor_user_id: int | None = None) -> dict[str, Any]:
        sample_ids = [int(value) for value in payload.get("acquisition_sample_ids") or []]
        if not sample_ids or len(sample_ids) != len(set(sample_ids)):
            raise AnalysisError("analysis_samples_invalid", "必须选择至少一个且不重复的采集样品", status_code=422)
        with self.database.write() as db:
            db.execute("BEGIN IMMEDIATE")
            run_id = self._insert_run(db, payload, sample_ids, actor_user_id)
        return self.repository.run(run_id)

    def rebuild_sample_list(self, db, run_id, sample_ids, remove_id, actor):
        """Create a fresh draft within the list edit transaction. Prior results remain immutable."""
        run, _, _ = self.repository._context(db, run_id)
        if run['status'] in {'running', 'paused'}:
            raise AnalysisError('analysis_list_busy', '请先结束正在进行的分析', status_code=409)
        previous = json.loads(run['input_snapshot_json'])
        if {s['id'] for s in previous['samples']} != set(sample_ids) | ({remove_id} if remove_id else set()):
            raise AnalysisError('analysis_list_changed', '分析样品已变化，请重新打开分析', status_code=409)
        if not sample_ids:
            return None
        return self._insert_run(db, dict(run), sample_ids, actor, previous=previous)

    def _insert_run(self, db, payload, sample_ids, actor_user_id, *, previous=None):
        ordered, version, lines, profile, snapshot_samples, snapshot = self.inputs.prepare_run(
            db, payload, sample_ids, previous=previous)
        now = utc_now()
        cursor = db.execute(
            (
                "INSERT INTO analysis_runs(name, method_id, method_version_id, method_version, "
                "calculation_profile, slow_mode, intervention_timeout_seconds, "
                "input_snapshot_json, input_sha256, created_by, created_at, updated_at) VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            (
                str(payload.get("name") or "S17 定量与曲线分析").strip(),
                version.method.id,
                version.version_id,
                version.version,
                profile,
                int(bool(payload.get("slow_mode"))),
                float(payload.get("intervention_timeout_seconds", 300)),
                _json(snapshot),
                _sha(snapshot),
                self.repository._actor(db, actor_user_id),
                now,
                now,
            ),
        )
        run_id = int(cursor.lastrowid)
        for position, row in enumerate(ordered):
            input_hash = _sha(snapshot_samples[position])
            db.execute(
                (
                    "INSERT INTO analysis_run_samples(run_id, position, acquisition_sample_id, "
                    "sample_name, input_sha256) VALUES (?, ?, ?, ?, ?)"
                ),
                (run_id, position, row["id"], snapshot_samples[position]['name'], input_hash),
            )
        self.repository._message(
            db,
            run_id,
            "info",
            "analysis.run.created",
            "分析运行已建立，输入和版本已锁定",
            {"sample_count": len(ordered), "line_count": len(lines), "profile": profile},
        )
        self.repository._audit(
            db,
            self.repository._actor(db, actor_user_id),
            "analysis.run.create",
            run_id,
            {
                "input_sha256": _sha(snapshot),
                "sample_ids": sample_ids,
                "method_version_id": version.version_id,
                "profile": profile,
            },
        )
        return run_id

    def run_summaries(self, limit: int = 50, *, before_id: int | None = None) -> list[dict[str, Any]]:
        # The picker only needs identity and status. Details still validate the selected snapshot.
        with self.database.read() as db:
            clause, args = (" WHERE id<?", (before_id,)) if before_id is not None else ("", ())
            return [dict(row) for row in db.execute(
                "SELECT id, name, status FROM analysis_runs" + clause + " ORDER BY id DESC LIMIT ?",
                (*args, max(1, min(limit, 200))),
            )]

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.database.read() as db:
            ids = [
                int(row[0])
                for row in db.execute(
                    "SELECT id FROM analysis_runs ORDER BY id DESC LIMIT ?", (max(1, min(limit, 200)),)
                ).fetchall()
            ]
        return [self.repository.run(run_id, include_sample_sources=False) for run_id in ids]


    def _write_result(
        self, db: sqlite3.Connection, run_id: int, candidate: dict[str, Any], intervention_id: int | None = None
    ) -> None:
        stored = {
            key: value
            for key, value in candidate.items()
            # Checkpoint display and advisory information do not change the measurement digest.
            if key not in {"spectrum_window", "window_start", "window_end", "intermediates", "spectral_quality"}
        }
        digest = _sha(stored | {"intermediates": candidate["intermediates"], "intervention_id": intervention_id})
        db.execute(
            (
                "INSERT INTO analysis_line_results(run_id, sample_position, line_position, "
                "line_id, line_type, element, wavelength_nm, ccd_index, expected_position, "
                "peak_position, peak_height, background, net_signal, gaussian_center, "
                "gaussian_peak_height, gaussian_sigma, gaussian_area, quantitative_signal, "
                "calculation_profile, intervention_id, intermediates_json, result_sha256, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                "?, ?, ?)"
            ),
            (
                run_id,
                candidate["sample_position"],
                candidate["line_position"],
                candidate["line_id"],
                candidate["line_type"],
                candidate["element"],
                candidate["wavelength_nm"],
                candidate["ccd_index"],
                candidate["expected_position"],
                candidate["peak_position"],
                candidate["peak_height"],
                candidate["background"],
                candidate["net_signal"],
                candidate["gaussian_center"],
                candidate["gaussian_peak_height"],
                candidate["gaussian_sigma"],
                candidate["gaussian_area"],
                candidate["quantitative_signal"],
                candidate["calculation_profile"],
                intervention_id,
                _json(candidate["intermediates"]),
                digest,
                utc_now(),
            ),
        )

    def _advance(self, db: sqlite3.Connection, run: sqlite3.Row, lines: list[dict[str, Any]], *, log_measurement: bool = False) -> None:
        sample_position = int(run["current_sample_position"])
        line_position = int(run["current_line_position"]) + 1
        sample_count = int(
            db.execute("SELECT COUNT(*) FROM analysis_run_samples WHERE run_id=?", (run["id"],)).fetchone()[0]
        )
        if line_position >= len(lines):
            rows = db.execute(
                (
                    "SELECT line_id, element, wavelength_nm, quantitative_signal, "
                    "calculation_profile FROM analysis_line_results WHERE run_id=? AND "
                    "sample_position=? AND line_type='analysis' ORDER BY line_position"
                ),
                (run["id"], sample_position),
            ).fetchall()
            matrix = [dict(row) for row in rows]
            db.execute(
                "UPDATE analysis_run_samples SET result_matrix_json=?, result_sha256=?, completed_at=? WHERE run_id=? AND position=?",
                (_json(matrix), _sha(matrix), utc_now(), run["id"], sample_position),
            )
            first = json.loads(run['measurement_calibration_json'] or '{}').get('sample_position', 0)
            if sample_position < first:
                sample_position = sample_position - 1 if sample_position > 0 else sample_count
            elif first and sample_position == sample_count - 1:
                sample_position = first - 1
            else:
                sample_position += 1
            line_position = 0
        if sample_position >= sample_count:
            matrices = [
                json.loads(row[0] or "[]")
                for row in db.execute(
                    "SELECT result_matrix_json FROM analysis_run_samples WHERE run_id=? ORDER BY position", (run["id"],)
                ).fetchall()
            ]
            result_hash = _sha(matrices)
            db.execute(
                (
                    "UPDATE analysis_runs SET status='completed', current_sample_position=?, "
                    "current_line_position=0, result_sha256=?, completed_at=?, updated_at=? WHERE "
                    "id=?"
                ),
                (sample_position, result_hash, utc_now(), utc_now(), run["id"]),
            )
            if log_measurement:
                self.repository._message(db, run['id'], 'info', 'analysis.measurement.ended', '测量结束')
            self.repository._message(
                db,
                run["id"],
                "success",
                "analysis.run.completed",
                "全部样品定量分析完成",
                {"result_sha256": result_hash},
            )
        else:
            db.execute(
                "UPDATE analysis_runs SET status='running', current_sample_position=?, current_line_position=?, updated_at=? WHERE id=?",
                (sample_position, line_position, utc_now(), run["id"]),
            )

    def start(self, run_id: int, actor_user_id: int | None = None, *, calibration: dict | None = None,
              require_calibration: bool = False, log_measurement: bool = False) -> dict[str, Any]:
        from .daily_operations import measurement_calibration
        from ..devices import DeviceService

        with self.database.write() as db:
            db.execute('BEGIN IMMEDIATE')
            run, payload, lines = self.repository._context(db, run_id)
            if run["status"] != "draft":
                raise AnalysisError("analysis_state_invalid", "只有草稿分析运行可以开始")
            if any(not sample['name'].strip() for sample in json.loads(run['input_snapshot_json'])['samples']):
                raise AnalysisError('analysis_sample_names_required', '请先录入样品编号，再开始测量', status_code=422)
            if require_calibration and calibration is None:
                raise AnalysisError('analysis_measurement_calibration_required', '请先校参考线（F5），再校正谱线（F6）')
            checked = None
            if calibration is not None:
                drift = DeviceService.current_ccd_drift_um(db)
                checked = measurement_calibration(self, db, run, payload, lines, calibration, drift)
            db.execute(
                "UPDATE analysis_runs SET status='running', started_at=?, updated_at=?, current_sample_position=?, "
                "measurement_calibration_json=? WHERE id=?",
                (utc_now(), utc_now(), checked['sample_position'] if checked else 0,
                 _json(checked) if checked is not None else None, run_id),
            )
            self.repository._message(db, run_id, "info", "analysis.run.started", "分析运行已开始")
            if log_measurement:
                self.repository._message(db, run_id, 'info', 'analysis.measurement.started', '测量开始')
            self.repository._audit(
                db,
                self.repository._actor(db, actor_user_id),
                "analysis.run.start",
                run_id,
                {"input_sha256": run["input_sha256"], **({'measurement_calibration': checked} if checked else {})},
            )
        return self.repository.run(run_id)

    def _expire_checkpoint(self, db: sqlite3.Connection, checkpoint: sqlite3.Row, actor_user_id: int | None) -> dict:
        # Return the terminal state from inside the transaction. Raising here would
        # roll back both updates, leaving the expired checkpoint pending forever.
        run_id = checkpoint["run_id"]
        code = "analysis_intervention_timeout"
        message = "慢进复核已超时，本次分析已结束。请新建分析批次重新测量。"
        details = {"checkpoint_id": checkpoint["id"], "line_id": checkpoint["line_id"]}
        now = utc_now()
        db.execute(
            "UPDATE analysis_checkpoints SET status='cancelled', resolved_at=? WHERE id=? AND status='pending'",
            (now, checkpoint["id"]),
        )
        db.execute(
            "UPDATE analysis_runs SET status='failed', failure_code=?, failure_message=?, "
            "failure_details_json=?, updated_at=? WHERE id=?",
            (code, message, _json(details), now, run_id),
        )
        self.repository._message(db, run_id, "error", code, message, details)
        self.repository._audit(db, self.repository._actor(db, actor_user_id), "analysis.run.failed",
                               run_id, {"code": code, **details})
        return self.repository._run_dict(db, run_id)

    def step(self, run_id: int, actor_user_id: int | None = None, *, log_measurement: bool = False,
             monitor: bool = False, observed_checkpoint_id: int | None = None) -> dict[str, Any]:
        result = self._step(run_id, actor_user_id, log_measurement=log_measurement, monitor=monitor,
                            observed_checkpoint_id=observed_checkpoint_id)
        return self._after_measurement(result, actor_user_id)

    def _after_measurement(self, result, actor_user_id):
        if self.on_work_file and result["status"] == "completed":
            self.on_work_file("intensity", result["id"], actor_user_id, result["name"])
        return result

    def _step(self, run_id, actor_user_id, *, log_measurement, monitor, observed_checkpoint_id):
        with self.database.write() as db:
            # Serialize the pending check with intervene(), including other DB connections.
            db.execute("BEGIN IMMEDIATE")
            run, payload, lines = self.repository._context(db, run_id)
            pending = db.execute(
                "SELECT * FROM analysis_checkpoints WHERE run_id=? AND status='pending'", (run_id,)
            ).fetchone()
            if observed_checkpoint_id is not None and (
                not pending or pending["id"] != observed_checkpoint_id or run["status"] != "paused"
            ):
                raise AnalysisError("analysis_checkpoint_changed", "监控谱线已变化，请重新打开当前批次", status_code=409)
            if pending is not None:
                if datetime.fromisoformat(pending["deadline_at"]) <= datetime.now(timezone.utc):
                    return self._expire_checkpoint(db, pending, actor_user_id)
                if observed_checkpoint_id is None:
                    raise AnalysisError(
                        "analysis_intervention_pending",
                        "必须先处理当前慢进检查点",
                        details={"checkpoint_id": pending["id"]},
                    )
                # Commit only the automatic candidate the desk actually showed. Automatic
                # progress must not create manual interventions or change the result digest.
                candidate = json.loads(pending["candidate_json"])
                self._write_result(db, run_id, candidate)
                warning = record_measurement(self.repository, db, run, candidate, log_detail=log_measurement)
                db.execute(
                    "UPDATE analysis_checkpoints SET status='accepted', accepted_position=automatic_position, "
                    "resolved_at=? WHERE id=?", (utc_now(), pending["id"]),
                )
                self._advance(db, run, lines, log_measurement=log_measurement)
                run = db.execute("SELECT * FROM analysis_runs WHERE id=?", (run_id,)).fetchone()
                if warning or not monitor or run["status"] != "running":
                    return self.repository._run_dict(db, run_id)
            if run["status"] != "running":
                raise AnalysisError("analysis_state_invalid", "分析运行当前不能推进", details={"status": run["status"]})
            try:
                candidate = self.inputs.candidate(
                    db, run, payload, lines, int(run["current_sample_position"]), int(run["current_line_position"])
                )
                if monitor or run["slow_mode"]:
                    sequence = int(
                        db.execute(
                            "SELECT COALESCE(MAX(sequence),0)+1 FROM analysis_checkpoints WHERE run_id=?", (run_id,)
                        ).fetchone()[0]
                    )
                    deadline = datetime.fromtimestamp(
                        datetime.now(timezone.utc).timestamp() + float(run["intervention_timeout_seconds"]),
                        timezone.utc,
                    ).isoformat(timespec="milliseconds")
                    db.execute(
                        (
                            "INSERT INTO analysis_checkpoints(run_id, sequence, sample_position, "
                            "line_position, line_id, status, automatic_position, window_start, window_end, "
                            "spectrum_window_json, candidate_json, deadline_at) VALUES (?, ?, ?, ?, ?, "
                            "'pending', ?, ?, ?, ?, ?, ?)"
                        ),
                        (
                            run_id,
                            sequence,
                            candidate["sample_position"],
                            candidate["line_position"],
                            candidate["line_id"],
                            candidate["peak_position"],
                            candidate["window_start"],
                            candidate["window_end"],
                            _json(candidate["spectrum_window"]),
                            _json(candidate),
                            deadline,
                        ),
                    )
                    db.execute("UPDATE analysis_runs SET status='paused', updated_at=? WHERE id=?", (utc_now(), run_id))
                    if not monitor:
                        self.repository._message(
                            db, run_id, "info", "analysis.checkpoint.pending", "已暂停在逐谱线慢进检查点",
                            {"sequence": sequence, "line_id": candidate["line_id"]},
                        )
                else:
                    self._write_result(db, run_id, candidate)
                    record_measurement(self.repository, db, run, candidate, log_detail=log_measurement)
                    self._advance(db, run, lines, log_measurement=log_measurement)
            except AnalysisError as exc:
                details = exc.details | {
                    "sample_position": run["current_sample_position"],
                    "line_position": run["current_line_position"],
                }
                db.execute(
                    (
                        "UPDATE analysis_runs SET status='failed', failure_code=?, failure_message=?, "
                        "failure_details_json=?, updated_at=? WHERE id=?"
                    ),
                    (exc.code, exc.message, _json(details), utc_now(), run_id),
                )
                self.repository._message(db, run_id, "error", exc.code, exc.message, details)
                self.repository._audit(
                    db,
                    self.repository._actor(db, actor_user_id),
                    "analysis.run.failed",
                    run_id,
                    {"code": exc.code, "details": details},
                )
            # Read the exact state produced by this step before releasing
            # the writer. The context still commits before returning the result.
            return self.repository._run_dict(db, run_id)

    def intervene(
        self, run_id: int, action: str, adjusted_position: int | None, reason: str, actor_user_id: int | None = None,
        *, log_measurement: bool = False, checkpoint_id: int | None = None,
    ) -> dict[str, Any]:
        with self.database.write() as db:
            db.execute("BEGIN IMMEDIATE")
            run, payload, lines = self.repository._context(db, run_id)
            checkpoint = db.execute(
                "SELECT * FROM analysis_checkpoints WHERE run_id=? AND status='pending'", (run_id,)
            ).fetchone()
            if run["status"] != "paused" or checkpoint is None:
                raise AnalysisError("analysis_checkpoint_missing", "没有待处理的慢进检查点")
            if checkpoint_id is not None and checkpoint_id != checkpoint["id"]:
                raise AnalysisError("analysis_checkpoint_changed", "慢进检查点已变化，请重新打开当前批次复核", status_code=409)
            if datetime.fromisoformat(checkpoint["deadline_at"]) <= datetime.now(timezone.utc):
                return self._expire_checkpoint(db, checkpoint, actor_user_id)
            if action not in {"accept", "discard"}:
                raise AnalysisError("analysis_intervention_invalid", "干预动作无效", status_code=422)
            before = int(checkpoint["automatic_position"])
            after = before
            candidate = json.loads(checkpoint["candidate_json"])
            if action == "accept":
                if adjusted_position is None or not reason.strip():
                    raise AnalysisError(
                        "analysis_adjustment_reason_required", "接受人工定位必须填写调整位置和理由", status_code=422
                    )
                after = int(adjusted_position)
                candidate = self.inputs.candidate(
                    db,
                    run,
                    payload,
                    lines,
                    int(checkpoint["sample_position"]),
                    int(checkpoint["line_position"]),
                    forced_position=after,
                )
            now = utc_now()
            cursor = db.execute(
                (
                    "INSERT INTO analysis_interventions(run_id, checkpoint_id, action, "
                    "before_position, after_position, reason, actor_user_id, created_at) VALUES (?, "
                    "?, ?, ?, ?, ?, ?, ?)"
                ),
                (
                    run_id,
                    checkpoint["id"],
                    action,
                    before,
                    after,
                    reason.strip(),
                    self.repository._actor(db, actor_user_id),
                    now,
                ),
            )
            intervention_id = int(cursor.lastrowid)
            candidate["intermediates"]["intervention_action"] = action
            self._write_result(db, run_id, candidate, intervention_id)
            record_measurement(self.repository, db, run, candidate, log_detail=log_measurement)
            db.execute(
                "UPDATE analysis_checkpoints SET status=?, accepted_position=?, resolved_at=? WHERE id=?",
                ("accepted" if action == "accept" else "discarded", after, now, checkpoint["id"]),
            )
            self.repository._audit(
                db,
                self.repository._actor(db, actor_user_id),
                "analysis.intervention.accept" if action == "accept" else "analysis.intervention.discard",
                run_id,
                {
                    "checkpoint_id": checkpoint["id"],
                    "line_id": checkpoint["line_id"],
                    "before_position": before,
                    "after_position": after,
                    "before_ccd_point": before + 1,
                    "after_ccd_point": after + 1,
                    "reason": reason.strip(),
                },
            )
            self._advance(db, run, lines, log_measurement=log_measurement)
            result = self.repository._run_dict(db, run_id)
        return self._after_measurement(result, actor_user_id)

    def cancel(self, run_id: int, actor_user_id: int | None = None) -> dict[str, Any]:
        with self.database.write() as db:
            run, _, _ = self.repository._context(db, run_id)
            if run["status"] not in {"draft", "running", "paused"}:
                raise AnalysisError("analysis_state_invalid", "分析运行当前不能取消")
            db.execute(
                "UPDATE analysis_checkpoints SET status='cancelled', resolved_at=? WHERE run_id=? AND status='pending'",
                (utc_now(), run_id),
            )
            db.execute(
                "UPDATE analysis_runs SET status='cancelled', updated_at=?, completed_at=? WHERE id=?",
                (utc_now(), utc_now(), run_id),
            )
            self.repository._message(
                db, run_id, "warning", "analysis.run.cancelled", "分析运行已取消；未确认检查点未写入结果"
            )
            self.repository._audit(db, self.repository._actor(db, actor_user_id), "analysis.run.cancel", run_id, {})
        return self.repository.run(run_id)

    def build_quality(self, run_id: int, actor_user_id: int | None = None) -> dict[str, Any]:
        return self.quality.build_quality(run_id, actor_user_id)

    def decide_quality(self, run_id: int, request: dict[str, Any], actor_user_id: int | None = None) -> dict[str, Any]:
        return self.quality.decide_quality(run_id, request, actor_user_id)

    def curve_action(
        self, run_id: int, line_id: str, request: dict[str, Any], actor_user_id: int | None = None
    ) -> dict[str, Any]:
        return self.curves.curve_action(run_id, line_id, request, actor_user_id)

    def fit_standard_curve(
        self, run_id: int, line_id: str, request: dict[str, Any], actor_user_id: int | None = None
    ) -> dict[str, Any]:
        return self.curves.fit_standard_curve(run_id, line_id, request, actor_user_id)

    def curve_evaluators(
        self, snapshot_ids: list[int], method_version_id: int, calculation_profile: str
    ) -> dict[str, dict[str, Any]]:
        return self.curves.curve_evaluators(snapshot_ids, method_version_id, calculation_profile)

    def frozen_intensity(self, db: sqlite3.Connection, run_id: int, method_version_id: int, profile: str,
                         sources: list[str]) -> dict[str, Any]:
        from .work_files import frozen_intensity
        return frozen_intensity(db, self.repository, run_id, method_version_id, profile, sources)

    def recalculation_focus(self, run_id: int) -> tuple[list[int], list[dict[str, Any]]]:
        with self.database.read() as db:
            samples = [row[0] for row in db.execute(
                "SELECT s.acquisition_sample_id FROM analysis_run_samples s JOIN analysis_runs r ON r.id=s.run_id "
                "WHERE s.run_id=? AND r.status='completed' ORDER BY s.position", (run_id,),
            )]
        if not samples:
            raise AnalysisError("analysis_file_run_missing", "已打开的分析批次不可用")
        return samples, self.curves.recalculation_curves(300, active_run=run_id)

    def recalculation_curves(self, limit: int, *, method_version_id: int | None = None,
                             before_id: int | None = None, calculation_profile: str | None = None) -> list[dict[str, Any]]:
        return self.curves.recalculation_curves(limit, method_version_id=method_version_id,
                                                before_id=before_id, calculation_profile=calculation_profile)

    def recalculation_curve(self, snapshot_id: int, draft: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.curves.recalculation_curve(snapshot_id, draft)

    def publish_standard_curve(
        self, run_id: int, line_id: str, curve_snapshot_id: int, reason: str, actor_user_id: int | None = None
    ) -> dict[str, Any]:
        return self.curves.publish_standard_curve(run_id, line_id, curve_snapshot_id, reason, actor_user_id)

    def merge_results(self, run_id: int, reason: str, actor_user_id: int | None = None) -> dict[str, Any]:
        result = self.curves.merge_results(run_id, reason, actor_user_id)
        if self.on_work_file:
            self.on_work_file("result", run_id, actor_user_id, result["name"])
        return result

    def curve_preview(self, run_id: int, curve_snapshot_id: int, mode: str, actor_user_id: int | None = None) -> str:
        return self.printing.curve_preview(run_id, curve_snapshot_id, mode, actor_user_id)

    def print_curve(
        self, run_id: int, curve_snapshot_id: int, mode: str, actor_user_id: int | None = None
    ) -> tuple[bytes, dict[str, Any]]:
        return self.printing.print_curve(run_id, curve_snapshot_id, mode, actor_user_id)

    def run(self, run_id: int) -> dict[str, Any]:
        return self.repository.run(run_id)


    def measurement_results(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        from .measurement import measurement_results
        with self.database.read() as db:
            # 曲线、方法和质控在同一个读事务中读取，避免一次测量混用前后状态。
            db.execute("BEGIN")
            return measurement_results(db, self.methods, snapshot)

    def completed_sample_concentrations(self, sample_id: int, *, centers: dict[int, dict[str, int]] | None = None) -> dict:
        """Use the saved complete exposure of one repeat, never an instantaneous or provisional frame."""
        from ..acquisition import AcquisitionService
        from .concentration_preview import acquired_source, calculate_preview

        with self.database.read() as db:
            db.execute("BEGIN")
            sample = AcquisitionService.analysis_sample_inputs(db, [sample_id]).get(sample_id)
            if not sample or sample["task_kind"] != "sample" or sample["discarded_at"]:
                raise AnalysisError("analysis_capture_unavailable", "请选择已完成且未丢弃的样品摄谱记录")
            # The same eligibility, version, turn completeness and band digest checks as an analysis run.
            _, version, lines, _, samples, _ = self.inputs.prepare_run(
                db, {"sample_names": [sample["sample_name"] or ""]}, [sample_id],
            )
            locate, values_for, saved = acquired_source(db, self.methods, version, sample_id)
            if centers:
                from .concentration_preview import preview_centers
                saved = preview_centers(lines, samples[0]["bands"], locate, saved, centers)
            result = calculate_preview(db, version, locate, values_for, saved)
            count = sum(row["concentration"] is not None for row in result["rows"])
            status = "unavailable" if not count else "available" if count == len(result["rows"]) else "partial"
            return {**result, "record_id": f"sample:{sample_id}", "method_version_id": version.version_id,
                    "sample_id": sample_id, "task_id": sample["task_id"], "repeat_index": sample["repeat_index"],
                    "sample_name": sample["sample_name"] or "", "status": status}

    def concentration_preview(self, version_id: int | None, *, sample_id: int | None = None, source=None) -> dict:
        from .concentration_preview import acquired_source, calculate_preview

        with self.database.read() as db:
            db.execute("BEGIN")
            version = self.methods.bind_snapshots(db).by_id(version_id, published_only=True) if version_id else None
            if version is None:
                message = ("该谱图未绑定已发布的光谱方法" if sample_id is not None
                           else "请先打开与该谱图对应的已发布光谱方法")
                raise AnalysisError("spectrum_concentration_method_required", message, status_code=422)
            if sample_id is not None:
                source = acquired_source(db, self.methods, version, sample_id)
            return calculate_preview(db, version, *source)

    def observe_acquisition_frame(self, acquisition, task_id, repeat_index, turn_index, frame_index, ccd, *, can_analyze) -> dict:
        from .frame_observation import observe_frame
        return observe_frame(self.database, self.methods, acquisition, task_id, repeat_index, turn_index, frame_index,
                             ccd, can_analyze=can_analyze)

    def spectrum(self, run_id: int, sample_position: int, acquisition: Any, line_id: str | None = None, *,
                 observation_interval: tuple[int, int] | None = None, band_position: int | None = None,
                 reference_offset_points: int | None = None) -> dict[str, Any]:
        return analysis_spectrum(
            self.repository, run_id, sample_position, acquisition, line_id,
            observation_interval=observation_interval, band_position=band_position,
            reference_offset_points=reference_offset_points,
        )

    def record_observation_print(self, run_id: int, details: dict, actor_user_id: int) -> None:
        with self.database.write() as db:
            self.repository._context(db, run_id)
            self.repository._audit(db, actor_user_id, 'analysis.observation.print', run_id, details)

    def record_observation_export(self, run_id: int, details: dict, actor_user_id: int) -> None:
        with self.database.write() as db:
            self.repository._context(db, run_id)
            self.repository._audit(db, actor_user_id, 'analysis.observation.export', run_id, details)

    def intensity_output(self, run_id: int, options: dict, actor: int) -> dict:
        from .intensity_output import intensity_output
        return intensity_output(self,run_id,options,actor)
