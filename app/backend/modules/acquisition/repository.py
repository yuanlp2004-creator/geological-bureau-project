from __future__ import annotations
from contextlib import nullcontext
import hashlib
import json
import sqlite3
from typing import Any
from ...db import Database, utc_now
from ..sample_queues import SampleQueueError, SampleQueueService, normalize_name
from .codec import _pack_float32, _pack_uint16, _unpack_float32, _unpack_uint16, average_points
from .monitoring import normalize_monitoring_config
from .monitoring_repository import (
    attempt_key,
    default_monitoring_state,
    get_monitoring_state,
    list_decisions,
    monitoring_config,
    save_monitoring_state,
)
from .values import AcquisitionError, AcquisitionState, _SAMPLE_KINDS, _STORAGE_MODES, _TASK_KINDS, _finite, _json, _sample_kind
from ..methods import MethodService


_ANALYSIS_SAMPLE_SELECT = """
    SELECT s.id, s.task_id, s.sample_name, s.sample_kind, s.repeat_index, s.result_sha256,
           t.name AS task_name, t.method_version_id, t.method_id, t.method_version,
           s.status='completed' AND s.finalized=1 AS completed_and_finalized,
           s.sample_kind='preheat' AS preheat,
           t.naming_mode='post' AND s.sample_name IS NOT s.sample_name_original AS post_named,
           EXISTS(SELECT 1 FROM acquisition_management_tasks m WHERE m.task_id=t.id) AS management_sample,
           EXISTS(SELECT 1 FROM acquisition_sample_disposals d WHERE d.sample_id=s.id) AS discarded
    FROM acquisition_samples s JOIN acquisition_tasks t ON t.id=s.task_id
"""


class AcquisitionRepository:
    def __init__(self, database: Database):
        self.database = database
        self.sample_queues = SampleQueueService(database)

    @staticmethod
    def _layout_indices(row: sqlite3.Row | dict[str, Any]) -> list[int]:
        return [int(value) for value in json.loads(row["ccd_indices_json"] or "[]")]

    @staticmethod
    def _profile_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        result = dict(row)
        result["ccd_indices"] = [int(value) for value in json.loads(result.pop("ccd_indices_json") or "[]")]
        result["mirror"] = bool(result.get("mirror"))
        result["enabled"] = bool(result.get("enabled", True))
        return result

    def _context(
        self, task_id: int, db: sqlite3.Connection | None = None
    ) -> tuple[sqlite3.Row, sqlite3.Row, sqlite3.Row]:
        if db is None:
            with self.database.read() as connection:
                return self._context(task_id, connection)
        task = db.execute("SELECT * FROM acquisition_tasks WHERE id=?", (task_id,)).fetchone()
        if task is None:
            raise AcquisitionError(
                "acquisition_task_not_found", "采集任务不存在", details={"task_id": task_id}, status_code=404
            )
        layout = db.execute("SELECT * FROM ccd_layouts WHERE id=?", (task["ccd_layout_id"],)).fetchone()
        profile = db.execute("SELECT * FROM device_profiles WHERE id=?", (task["device_profile_id"],)).fetchone()
        if layout is None or profile is None:
            raise AcquisitionError(
                "acquisition_configuration_missing", "采集任务引用的设备或 CCD 布局不存在", status_code=409
            )
        return task, layout, profile

    @staticmethod
    def _sample_dict(row: sqlite3.Row | dict[str, Any], db: sqlite3.Connection) -> dict[str, Any]:
        from .turns import decoded_bands
        result = dict(row)
        result["finalized"] = bool(result["finalized"])
        disposal = db.execute("SELECT * FROM acquisition_sample_disposals WHERE sample_id=?", (row["id"],)).fetchone()
        result["discarded"] = disposal is not None
        result["disposal"] = dict(disposal) if disposal else None
        result["bands"] = [
            {
                "id": band["id"],
                "ccd_index": band["ccd_index"],
                "storage_mode": band["storage_mode"],
                "points_count": band["points_count"],
                "burn_frame_count": band["burn_frame_count"],
                "dark_frame_count": band["dark_frame_count"],
                "mean_sha256": band["mean_sha256"],
                "burn_sha256": band["burn_sha256"],
                "dark_sha256": band["dark_sha256"],
            }
            | {key: band[key] for key in ('turn_index', 'angle_deg') if key in band}
            for band in decoded_bands(db, row['id'])
        ]
        return result

    def _task_dict(
        self, task_id: int, db: sqlite3.Connection | None = None, *, include_points: bool = False
    ) -> dict[str, Any]:
        if db is None:
            with self.database.read() as connection:
                return self._task_dict(task_id, connection, include_points=include_points)
        task, layout, profile = self._context(task_id, db)
        result = dict(task)
        option = db.execute("SELECT name_length FROM acquisition_task_options WHERE task_id=?", (task_id,)).fetchone()
        result["name_length"] = int(option[0]) if option else 10
        for field in (
            "ccd_indices_json", "excitation_condition_json", "evaporation_condition_json", "simulator_json",
            "last_event_json",
        ):
            raw = result.pop(field, None)
            result[field.removesuffix("_json")] = (
                json.loads(raw)
                if raw
                else ([] if field == "ccd_indices_json" else (None if field == "last_event_json" else {}))
            )
        result["status"] = str(result["status"])
        if capture_turn := result['excitation_condition'].get('capture_turn'):
            result['capture_turn'] = capture_turn
            result['capture_turns'] = self.capture_turn_members(db, capture_turn)
        from .turns import context
        config, runtime = context(db, task_id)
        if config:
            result['turns'] = {**config, **runtime}
            for turn in result['turns']['plan']:
                turn.setdefault('monitoring', {}).setdefault('monitored', False)
            if config['multiple'] and result.get('last_event'):
                indices = config['plan'][runtime['turn_index']]['ccd_indices']
                result['last_event']['ccds'] = [ccd for ccd in result['last_event'].get('ccds', []) if ccd['ccd_index'] in indices]
        # 进度只按各重复的燃烧、暗帧计数计算，倒计时和预激发不计入有效帧总数。
        result["progress"] = round(
            min(
                100.0,
                (
                    (int(task["completed_repeats"]) * (int(task["burn_frame_count"]) + int(task["dark_frame_count"])))
                    + int(task["burn_frames_captured"])
                    + int(task["dark_frames_captured"])
                )
                / max(1, int(task["repeat_count"]) * (int(task["burn_frame_count"]) + int(task["dark_frame_count"])))
                * 100,
            ),
            2,
        )
        result["layout"] = {
            "id": layout["id"],
            "name": layout["name"],
            "points_per_ccd": layout["points_per_ccd"],
            "point_width_um": layout["point_width"],
            "ccd_indices": self._layout_indices(layout),
        }
        if config and config['multiple']:
            count = len(config['plan'])
            partial = 0 if task['status'] in {'between_repeats', 'completed'} else runtime['completed_turns'] + (
                task['burn_frames_captured'] + task['dark_frames_captured']) / max(1, task['burn_frame_count'] + task['dark_frame_count'])
            result['progress'] = round(min(100, 100 * (task['completed_repeats'] * count + partial)
                / max(1, task['repeat_count'] * count)), 2)
        result["profile"] = {
            "id": profile["id"],
            "name": profile["name"],
            "transport": profile["transport"],
            "mirror": bool(profile["mirror"]),
            "screen_width_mm": profile["screen_width_mm"],
            "screen_resolution_px": profile["screen_resolution_px"],
        }
        samples = [
            self._sample_dict(row, db)
            for row in db.execute(
                "SELECT * FROM acquisition_samples WHERE task_id=? ORDER BY repeat_index", (task_id,)
            ).fetchall()
        ]
        result["samples"] = samples
        result["messages"] = [
            dict(row) | {"details": json.loads(row["details_json"] or "{}")}
            for row in db.execute(
                "SELECT * FROM acquisition_messages WHERE task_id=? ORDER BY id DESC LIMIT 40", (task_id,)
            ).fetchall()
        ][::-1]
        result["intervals"] = [
            dict(row)
            for row in db.execute(
                "SELECT * FROM acquisition_intervals WHERE task_id=? ORDER BY repeat_index, start_frame_index",
                (task_id,),
            ).fetchall()
        ]
        monitoring_config = result["excitation_condition"].get("monitoring")
        if monitoring_config is not None or result["task_kind"] == "sample":
            mon_cfg = monitoring_config or normalize_monitoring_config({})
            binding = (config['plan'][runtime['turn_index']]['monitoring'] if config
                       else mon_cfg.get('binding', {}))
            state = get_monitoring_state(db, task_id)
            if state['status'] == 'pending' and not binding.get('monitored'):
                state['status'] = 'unmonitored'
            result["monitoring"] = {
                **mon_cfg,
                "monitored": bool(binding.get('monitored')),
                "state": state,
                "decisions": list_decisions(db, task_id),
            }
        # 任务列表和普通控制响应只需摘要；实际曲线由页面按需读取，避免反复传输全部点值。
        if not include_points and result.get("last_event"):
            event = dict(result["last_event"])
            event["ccds"] = [
                {key: value for key, value in ccd.items() if key != "points"} for ccd in event.get("ccds", [])
            ]
            result["last_event"] = event
        return result

    def list_tasks(self, limit: int = 50, *, task_kind: str | None = None,
                   include_discarded: bool = True, offset: int = 0, search: str | None = None,
                   sample_session_id: str | None = None) -> list[dict[str, Any]]:
        if task_kind is not None and task_kind not in _TASK_KINDS:
            raise AcquisitionError("acquisition_task_kind_invalid", "采集类型必须是 evaporation 或 sample")
        filters = ["task_kind=?"] if task_kind is not None else []
        args = [task_kind] if task_kind is not None else []
        if sample_session_id:
            filters.append("t.task_kind='sample' AND json_extract(t.excitation_condition_json, '$.sample_session_id')=?")
            args.append(sample_session_id)
        if search and search.strip():
            filters.append("(instr(lower(t.name), lower(?)) > 0 OR instr(lower(t.sample_name), lower(?)) > 0)")
            args.extend([search.strip(), search.strip()])
        if not include_discarded:
            filters.append("""t.discarded_at IS NULL AND (
                NOT EXISTS(SELECT 1 FROM acquisition_samples s
                    JOIN acquisition_sample_disposals d ON d.sample_id=s.id WHERE s.task_id=t.id)
                OR EXISTS(SELECT 1 FROM acquisition_samples s WHERE s.task_id=t.id
                    AND NOT EXISTS(SELECT 1 FROM acquisition_sample_disposals d WHERE d.sample_id=s.id))
            )""")
        clause = " WHERE " + " AND ".join(filters) if filters else ""
        with self.database.read() as db:
            ids = [
                row[0]
                for row in db.execute(
                    f"SELECT id FROM acquisition_tasks t{clause} ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
                    (*args, max(1, min(int(limit), 200)), max(0, int(offset))),
                ).fetchall()
            ]
            return [self._task_dict(task_id, db) for task_id in ids]

    @staticmethod
    def analysis_sample_options(db: sqlite3.Connection) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in db.execute(
                f"""SELECT id, sample_name, sample_kind, repeat_index, result_sha256 AS input_sha256,
                           task_id AS acquisition_task_id, task_name AS acquisition_task_name,
                           method_version_id, method_id, method_version
                    FROM ({_ANALYSIS_SAMPLE_SELECT})
                    WHERE completed_and_finalized AND NOT preheat AND NOT discarded
                          AND method_version_id IS NOT NULL
                    ORDER BY task_id DESC, repeat_index"""
            )
        ]

    @staticmethod
    def analysis_sample_inputs(db: sqlite3.Connection, sample_ids: list[int]) -> dict[int, dict[str, Any]]:
        placeholders = ",".join("?" for _ in sample_ids)
        rows = db.execute(f"SELECT * FROM ({_ANALYSIS_SAMPLE_SELECT}) WHERE id IN ({placeholders})", sample_ids)
        return {row["id"]: dict(row) for row in rows}

    def options(self) -> dict[str, Any]:
        with self.database.read() as db:
            profiles = [
                {
                    "id": row["id"],
                    "name": row["name"],
                    "transport": row["transport"],
                    "ccd_indices": json.loads(row["ccd_indices_json"] or "[]"),
                    "points_per_ccd": row["points_per_ccd"],
                }
                for row in db.execute(
                    "SELECT id, name, transport, ccd_indices_json, points_per_ccd FROM device_profiles WHERE enabled=1 ORDER BY id"
                ).fetchall()
            ]
            layouts = [
                {
                    "id": row["id"],
                    "name": row["name"],
                    "frame_count": row["frame_count"],
                    "ccds_per_frame": row["ccds_per_frame"],
                    "points_per_ccd": row["points_per_ccd"],
                    "ccd_indices": self._layout_indices(row),
                }
                for row in db.execute("SELECT * FROM ccd_layouts ORDER BY id").fetchall()
            ]
            snapshots = MethodService(self.database).bind_snapshots(db).published()
            methods = [
                {"method_id": item.method.id, "method_version": item.version, "name": item.method.name,
                 "conditions": item.payload.get("conditions", {})}
                for item in sorted(snapshots, key=lambda item: (item.method.id, -item.version))
            ]
        return {
            "task_kinds": sorted(_TASK_KINDS),
            "sample_kinds": sorted(_SAMPLE_KINDS),
            "storage_modes": sorted(_STORAGE_MODES),
            "states": [state.value for state in AcquisitionState],
            "profiles": profiles,
            "layouts": layouts,
            "methods": methods,
            "queues": self.sample_queues.list(),
        }

    @staticmethod
    def capture_turn_members(db, capture_turn, *, include_preheat=False):
        if not capture_turn.get('group'):
            return []
        return [dict(row) for row in db.execute('''SELECT id, status,
            json_extract(excitation_condition_json, '$.capture_turn.angle_deg') AS angle_deg,
            json_extract(excitation_condition_json, '$.capture_turn.turn_index') AS turn_index
            FROM acquisition_tasks WHERE json_extract(excitation_condition_json, '$.capture_turn.group')=?
            AND (? OR sample_kind != 'preheat') ORDER BY turn_index''', (capture_turn['group'], include_preheat))]

    @staticmethod
    def check_session_number(db, name, confirmed_existing_task_id=None):
        existing = db.execute("SELECT id FROM acquisition_tasks WHERE task_kind='sample' AND sample_kind!='preheat' "
            'AND discarded_at IS NULL AND name=? COLLATE NOCASE ORDER BY id DESC LIMIT 1', (name,)).fetchone()
        if existing and existing['id'] != confirmed_existing_task_id:
            raise AcquisitionError('sample_session_number_exists', '该摄谱编号已存在，请确认是否创建独立任务',
                details={'task_id': existing['id'], 'field': 'name'}, status_code=409)

    def create_task(self, payload: dict[str, Any], actor_user_id: int | None = None, *,
                    source_task: dict[str, Any] | None = None, connection: sqlite3.Connection | None = None,
                    capture_turn: dict[str, Any] | None = None, check_session_number: bool = False,
                    confirmed_existing_task_id: int | None = None, retest_source_task_id: int | None = None,
                    previous_band_task_id: int | None = None) -> dict[str, Any]:
        task_kind = str(payload.get("task_kind", "sample")).lower()
        if task_kind not in _TASK_KINDS:
            raise AcquisitionError("acquisition_task_kind_invalid", "采集类型必须是 evaporation 或 sample")
        storage_mode = str(payload.get("storage_mode", "averaged")).lower()
        if storage_mode not in _STORAGE_MODES:
            raise AcquisitionError("acquisition_storage_mode_invalid", "保存模式必须是 averaged 或 full_interval")
        queue_id = payload.get("queue_id")
        queue_item_id = payload.get("queue_item_id")
        queue_item: dict[str, Any] | None = None
        if task_kind == "evaporation" and (queue_id is not None or queue_item_id is not None):
            raise AcquisitionError("evaporation_queue_invalid", "蒸发任务不能绑定样品队列")
        # 队列和队列项必须成对提供，并拒绝重复采集已有结果的队列项。
        if queue_id is not None or queue_item_id is not None:
            if queue_id is None or queue_item_id is None:
                raise AcquisitionError("queue_reference_incomplete", "队列和队列项必须同时提供")
            queue_item = self.sample_queues.get_item(int(queue_id), int(queue_item_id))
            if queue_item["spectrum_hash"]:
                raise AcquisitionError("queue_item_already_acquired", "队列项已经完成采集", status_code=409)
        sample_name = str(payload.get("sample_name", "")).strip()
        name_length = payload.get("name_length")
        if queue_id is not None:
            name_length = self.sample_queues.get(int(queue_id))["name_length"]
        if name_length is not None:
            sample_name, _ = normalize_name(sample_name, int(name_length))
        naming_mode = str(payload.get("naming_mode", "temporary"))
        # 绑定队列时样号、重复次数和样品类型取队列数据；蒸发任务固定为单次全时保存。
        if queue_item is not None:
            sample_name = str(queue_item["post_name"] or queue_item["pre_name"] or "")
            naming_mode = "pre_recorded" if sample_name else "post"
            repeat_count = int(queue_item["repeats"] or 1)
            sample_kind = payload["sample_kind"] if retest_source_task_id is not None else _sample_kind(sample_name)
        elif task_kind == "evaporation":
            repeat_count = 1
            sample_kind = "preheat" if payload.get("sample_kind") == "preheat" else "evaporation"
            sample_name = str(payload.get("sample_name", "")).strip()
            # A band may have been explicitly cleared at start without changing the original naming mode.
            if not sample_name and retest_source_task_id is None and previous_band_task_id is None:
                naming_mode = "post"
            storage_mode = "full_interval"
        else:
            repeat_count = int(payload.get("repeat_count") or 1)
            if not 1 <= repeat_count <= 10:
                raise AcquisitionError("repeat_invalid", "重复次数必须在 1 到 10 之间")
            sample_kind = str(payload.get("sample_kind", "test")).lower()
            if sample_kind not in _SAMPLE_KINDS - {"evaporation"}:
                raise AcquisitionError("sample_kind_invalid", "样品类型无效")
            if sample_kind == "preheat":
                naming_mode = "temporary"
            elif sample_name.upper().startswith('S'):
                sample_kind = 'standard'
        task_name = (
            str(payload.get("name", "S13 样品采集" if task_kind == "sample" else "S13 蒸发采集")).strip() or "S13 采集"
        )
        # 进入写事务后核对设备和 CCD 布局；通信由设备适配器负责。
        with (self.database.write() if connection is None else nullcontext(connection)) as db:
            if check_session_number:
                if not db.in_transaction:
                    db.execute('BEGIN IMMEDIATE')
                self.check_session_number(db, task_name, confirmed_existing_task_id)
            # 样品沿用方法激发条件；蒸发只沿用方法布局（旧 DoAcqCdtCmt/DoAcqEdtWdt）。
            method_id = payload.get('method_id')
            method_version = payload.get('method_version')
            method_version_id = None
            conditions = {}
            if method_id is not None:
                query = "SELECT id, version FROM method_versions WHERE method_id=? AND state='published'"
                args = [int(method_id)]
                if method_version is not None:
                    query += ' AND version=?'
                    args.append(int(method_version))
                method = db.execute(query + ' ORDER BY version DESC LIMIT 1', args).fetchone()
                if method is None:
                    raise AcquisitionError('method_revision_not_found', '未找到已发布方法修订', status_code=404)
                method_version_id, method_version = int(method['id']), int(method['version'])
                snapshot = MethodService(self.database).bind_snapshots(db).by_id(method_version_id, published_only=True)
                conditions = snapshot.payload.get('conditions', {})
                if source_task is None:
                    payload = dict(payload)
                    for key in ('ccd_layout_id', 'selected_ccds'):
                        if key in conditions and not (capture_turn and key == 'selected_ccds'):
                            payload['ccd_indices' if key == 'selected_ccds' else key] = conditions[key]
                    if task_kind == 'sample':
                        for key, target in (('pre_excitation_seconds', 'pre_excitation_seconds'),
                                            ('sampling_period_seconds', 'sampling_period_seconds'),
                                            ('frame_count', 'burn_frame_count'), ('dark_frame_count', 'dark_frame_count')):
                            if key in conditions:
                                payload[target] = conditions[key]
                        if 'sampling_period_seconds' in conditions:
                            payload['burn_cycle_seconds'] = payload['dark_cycle_seconds'] = conditions['sampling_period_seconds']
            profile_id = int(payload.get("device_profile_id", 1))
            profile = db.execute("SELECT * FROM device_profiles WHERE id=? AND enabled=1", (profile_id,)).fetchone()
            if profile is None:
                raise AcquisitionError("device_profile_not_found", "设备档案不存在", status_code=404)
            layout_key = payload.get("ccd_layout_id", "default")
            layout = db.execute(
                "SELECT * FROM ccd_layouts WHERE id=? OR name=?",
                (layout_key if str(layout_key).isdigit() else -1, str(layout_key)),
            ).fetchone()
            if layout is None:
                raise AcquisitionError("ccd_layout_not_found", "CCD 布局不存在", status_code=404)
            allowed = self._layout_indices(layout)
            selected = [int(value) for value in (payload.get("ccd_indices") or allowed)]
            if not selected or len(selected) != len(set(selected)) or any(value not in allowed for value in selected):
                raise AcquisitionError(
                    "ccd_indices_invalid", "CCD 选择必须是当前布局的唯一子集", details={"allowed": allowed}
                )
            if profile["transport"] == "serial" and not set(selected).issubset(json.loads(profile["ccd_indices_json"])):
                raise AcquisitionError("ccd_profile_selection_invalid", "真实采集不能选择设备档案中未安装的CCD")
            if int(profile["points_per_ccd"]) != int(layout["points_per_ccd"]):
                raise AcquisitionError("ccd_layout_profile_mismatch", "设备档案与 CCD 布局点数不一致", status_code=409)
            # 保存具体已发布方法版本 ID，之后分析沿用这一版本，不跟随方法的最新修订变化。
            if method_version_id is not None:
                if task_kind == 'sample' and sample_kind != 'preheat' and not queue_item_id and payload.get('repeat_count') is None:
                    key = 'control_repeats' if payload.get('management_sample') or sample_name.upper().startswith('D') else 'standard_repeats' if sample_kind == 'standard' else 'sample_repeats'
                    repeat_count = int(conditions.get(key, 1))
                from ..spectral_lines import exposure_interval, method_standard_names
                if (queue_item is not None and retest_source_task_id is None and sample_kind == "normal"
                        and not payload.get("management_sample")
                        and sample_name.strip().casefold() in method_standard_names(snapshot.payload.get("lines", []))):
                    sample_kind = "standard"
                if any(exposure_interval(line, conditions) for line in snapshot.payload.get('lines', [])):
                    storage_mode = 'full_interval'
            burn_count = int(payload.get("burn_frame_count", payload.get("frame_count", 3)))
            dark_count = int(payload.get("dark_frame_count", 1))
            exposure_by_ccd = {}
            turn_config = None
            method_intervals = task_kind == 'sample' and source_task is None and bool(conditions.get('angle_exposures'))
            if method_intervals:
                if task_kind != 'sample' or method_version_id is None:
                    raise AcquisitionError('acquisition_method_required', '按方法区间摄谱必须绑定已发布方法')
                methods = MethodService(self.database)
                snapshot = methods.bind_snapshots(db).by_id(method_version_id, published_only=True)
                conditions = snapshot.payload['conditions']
                if methods.bind_geometry(db, conditions).layout_id != layout['id']:
                    raise AcquisitionError('acquisition_method_layout_mismatch', '方法区间与任务 CCD 布局不一致')
                burn_count, dark_count = conditions['frame_count'], conditions['dark_frame_count']
                from ..methods import MethodDomainError
                try:
                    turn_config = methods.sample_plan(db, method_version_id)
                except MethodDomainError as exc:
                    raise AcquisitionError(exc.code, exc.message, details=exc.details, status_code=exc.status_code) from exc
                if not turn_config['multiple']:
                    exposure_by_ccd = {str(ccd): turn_config['plan'][0] for ccd in selected}
                storage_mode = 'full_interval' if any(item['storage_mode'] == 'full_interval'
                                                      for item in turn_config['plan']) else 'averaged'
            if not 1 <= burn_count <= 255 or not 0 <= dark_count <= 20:
                raise AcquisitionError("acquisition_condition_invalid", "燃烧/暗帧数量超出范围")
            if method_version_id is not None:
                from ..spectral_lines import exposure_interval
                if any(exposure_interval(line, conditions) for line in snapshot.payload.get('lines', [])):
                    storage_mode = 'full_interval'
                    exposure_by_ccd = {key: {**item, 'storage_mode': 'full_interval'} for key, item in exposure_by_ccd.items()}
                # 明确采用旧版曝光流程的新版本：总开关决定普通样品保存模式。
                # 分角度范围仍属于显式高级配置，区间曝光需保留全时帧供逐线提取。
                mode = conditions.get('exposure_mode')
                if task_kind == 'sample' and sample_kind != 'preheat' and mode in {'simple_mean', 'line_interval'}:
                    if mode == 'line_interval':
                        if burn_count < int(conditions.get('frame_count', burn_count)):
                            raise AcquisitionError('acquisition_exposure_frames_missing', '区间曝光需采集方法规定的完整燃烧帧')
                        storage_mode = 'full_interval'
                        exposure_by_ccd = {key: {**item, 'storage_mode': 'full_interval'} for key, item in exposure_by_ccd.items()}
                    elif not method_intervals:
                        storage_mode = 'averaged'
            if source_task is not None:
                # 预热复制已存任务快照；旧任务可能采用当时允许的独立条件，不重新解释。
                exposure_by_ccd = {}
                turn_config = None
            if turn_config and turn_config['multiple'] and profile['transport'] == 'serial':
                from ..devices import DeviceError
                from ..devices.motor_turn import prepare_motor_turn
                try:
                    prepare_motor_turn(self.database, profile, [turn['angle_deg'] for turn in turn_config['plan']], preflight=False)
                except DeviceError as exc:
                    raise AcquisitionError(exc.code, exc.message, details=exc.details, status_code=exc.status_code) from exc
            if not 1 <= repeat_count <= 10:
                raise AcquisitionError('repeat_invalid', '方法默认重复次数必须在 1 到 10 之间')
            # 时间参数需有限且在范围内；采样周期额外要求以 0.01 秒递增。
            countdown = _finite(payload.get("countdown_seconds", 0), "countdown_seconds", maximum=600)
            pre = _finite(payload.get("pre_excitation_seconds") if payload.get('pre_excitation_seconds') is not None
                          else conditions.get('pre_excitation_seconds', 1), "pre_excitation_seconds", maximum=600)
            period = _finite(
                payload.get("sampling_period_seconds", 1), "sampling_period_seconds", minimum=0.01, maximum=60
            )
            if abs(period * 100 - round(period * 100)) > 1e-9 * max(1, abs(period * 100)):
                raise AcquisitionError("sampling_period_step_invalid", "采样周期必须以 0.01 秒为步进")
            burn_cycle = _finite(payload.get("burn_cycle_seconds", 1), "burn_cycle_seconds", minimum=0.001, maximum=60)
            dark_cycle = _finite(
                payload.get("dark_cycle_seconds", burn_cycle), "dark_cycle_seconds", minimum=0.001, maximum=60
            )
            now = utc_now()
            excitation = dict(payload.get("excitation_conditions") or {})
            excitation.pop('capture_turn', None)
            if capture_turn:
                excitation['capture_turn'] = capture_turn
            excitation.pop('monitoring', None)
            if task_kind == "sample" and sample_kind != "preheat" and source_task is None:
                from ..methods.sample_plan import fixed_monitoring
                monitoring_cfg = normalize_monitoring_config(payload)
                if turn_config:
                    monitored = any(turn['monitoring']['monitored'] for turn in turn_config['plan'])
                else:
                    binding = (fixed_monitoring(MethodService(self.database), db, snapshot, layout['id'], selected)
                               if method_version_id is not None else {'monitored': False})
                    monitoring_cfg['binding'] = binding
                    monitored = binding['monitored']
                monitoring_cfg['handle_faults'] = monitoring_cfg['anomaly_policy'] != 'warn' or monitoring_cfg['retry_limit'] > 0
                monitoring_cfg['isolated'] = monitored or monitoring_cfg['handle_faults']
                excitation["monitoring"] = monitoring_cfg
            evaporation = dict(payload.get("evaporation_conditions") or {})
            simulator = {
                "sample": str(payload.get("simulator_sample", "280-288.acq")),
                "seed": int(payload.get("seed", 0)),
                "fault_frame": payload.get("fault_frame"),
                'exposure_by_ccd': exposure_by_ccd,
            }
            # 所有校验通过后保存任务草稿、样号模式、消息和审计；失败时整笔写事务回滚。
            cursor = db.execute(
                (
                    "INSERT INTO acquisition_tasks(task_kind, name, status, device_profile_id, ccd_layout_id,"
                    " method_version_id, method_id, method_version, queue_id, queue_item_id, sample_name,"
                    " sample_kind, naming_mode, storage_mode, repeat_count, burn_frame_count, dark_frame_count,"
                    " countdown_seconds, countdown_remaining, pre_excitation_seconds, sampling_period_seconds,"
                    " burn_cycle_seconds, dark_cycle_seconds, ccd_indices_json, excitation_condition_json,"
                    " evaporation_condition_json, simulator_json, created_by, created_at, updated_at) "
                    "VALUES (?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                    " ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                ),
                (
                    task_kind,
                    task_name,
                    profile["id"],
                    layout["id"],
                    method_version_id,
                    method_id,
                    method_version,
                    queue_id,
                    queue_item_id,
                    sample_name,
                    sample_kind,
                    naming_mode,
                    storage_mode,
                    repeat_count,
                    burn_count,
                    dark_count,
                    countdown,
                    countdown,
                    pre,
                    period,
                    burn_cycle,
                    dark_cycle,
                    _json(selected),
                    _json(excitation),
                    _json(evaporation),
                    _json(simulator),
                    actor_user_id,
                    now,
                    now,
                ),
            )
            task_id = int(cursor.lastrowid)
            if excitation.get('monitoring', {}).get('isolated'):
                save_monitoring_state(db, task_id, default_monitoring_state())
            if turn_config:
                db.execute('INSERT INTO acquisition_turn_tasks VALUES (?,?,?)',
                    (task_id, _json(turn_config), _json({'turn_index': 0, 'completed_turns': 0, 'positioned': False})))
            if payload.get('management_sample'):
                if task_kind != 'sample' or sample_kind not in {'test', 'normal'}:
                    raise AcquisitionError('management_sample_kind_invalid', '管理样必须为试样或普通样品')
                db.execute('INSERT INTO acquisition_management_tasks VALUES (?,?)', (task_id, now))
            if name_length is not None:
                db.execute("INSERT INTO acquisition_task_options VALUES (?,?)", (task_id, int(name_length)))
            self._message(
                db,
                task_id,
                "info",
                "task.created",
                "采集任务已创建",
                {"task_kind": task_kind, "sample_kind": sample_kind},
            )
            self._audit(
                db,
                actor_user_id,
                "acquisition.task.create",
                task_id,
                {
                    "task_kind": task_kind,
                    "queue_item_id": queue_item_id,
                    "repeat_count": repeat_count,
                    "storage_mode": storage_mode,
                    **({'sample_session_id': excitation['sample_session_id'], 'naming_mode': naming_mode}
                       if excitation.get('sample_session_id') else {}),
                    **({'confirmed_existing_task_id': confirmed_existing_task_id} if confirmed_existing_task_id else {}),
                    **({'retest_source_task_id': retest_source_task_id} if retest_source_task_id else {}),
                    **({'previous_band_task_id': previous_band_task_id} if previous_band_task_id else {}),
                },
            )
        return self._task_dict(task_id, connection)

    _condition_fields = (
        'task_kind', 'device_profile_id', 'ccd_layout_id', 'ccd_indices', 'method_id', 'method_version',
        'storage_mode', 'burn_frame_count', 'dark_frame_count', 'countdown_seconds', 'pre_excitation_seconds',
        'sampling_period_seconds', 'burn_cycle_seconds', 'dark_cycle_seconds',
    )

    @staticmethod
    def _monitoring_options(excitation):
        monitoring = excitation.get('monitoring', {})
        return {key: monitoring[key] for key in ('anomaly_policy', 'retry_limit', 'thresholds', 'search_radius_points')
                if key in monitoring}

    def prepare_queued_sample(self, db, source, selection, actor):
        """Prepare only the visible queue row. No device operation is part of this transaction."""
        item = self.sample_queues.get_item(selection['queue_id'], selection['queue_item_id'])
        if (item['spectrum_hash'] or item['repeats'] != selection['repeat_count']
                or (item['post_name'] or item['pre_name'] or '') != selection['sample_name']):
            raise AcquisitionError('queue_selection_changed', '样号或重复次数已变化，请核对待测样品后再摄谱', status_code=409)

        # A lost response or an older draft outside the page of tasks must not duplicate this row.
        session_id = source['excitation_condition'].get('sample_session_id')
        existing = db.execute(
            "SELECT id FROM acquisition_tasks WHERE queue_id=? AND queue_item_id=? "
            "AND json_extract(excitation_condition_json, '$.sample_session_id') IS ? AND (? IS NOT NULL OR name=?) "
            "AND task_kind='sample' AND sample_kind!='preheat' AND discarded_at IS NULL AND status='draft' "
            "ORDER BY id DESC LIMIT 1", (item['queue_id'], item['id'], session_id, session_id, source['name'])).fetchone()
        return self._prepare_next_sample(db, source, selection, existing, actor)

    def prepare_unnamed_sample(self, db, source, actor, cleared_after_task_id=None):
        session_id = source['excitation_condition']['sample_session_id']
        # A queue can have several prepared rows. Clear against the last row the
        # operator actually saw, even when the selected sample is an earlier row.
        after_id = cleared_after_task_id or source['id']
        # Only a retry of this exact advance can reuse its draft. A stale request must
        # not silently move on to another sample after that draft has been started.
        rows = db.execute(
            "SELECT id, status, discarded_at, queue_id FROM acquisition_tasks WHERE id>=? AND task_kind='sample' "
            "AND sample_kind!='preheat' AND json_extract(excitation_condition_json, '$.sample_session_id')=? "
            "ORDER BY id LIMIT 3", (after_id, session_id)).fetchall()
        successor = rows[1] if len(rows) == 2 else None
        if (after_id < source['id'] or not rows or rows[0]['id'] != after_id or rows[0]['discarded_at'] or len(rows) > 2
                or successor and (successor['status'] != 'draft' or successor['discarded_at'] or successor['queue_id'] is not None)):
            raise AcquisitionError('unnamed_sample_advanced', '本批已切换样品，请刷新后核对当前任务', status_code=409)
        selection = {'sample_name': '', 'naming_mode': 'post', 'repeat_count': 1,
                     'queue_id': None, 'queue_item_id': None, 'name_length': source['name_length']}
        return self._prepare_next_sample(db, source, selection, successor, actor)

    def _prepare_next_sample(self, db, source, selection, existing, actor):
        from .turns import context
        if existing:
            draft = self._task_dict(existing['id'], db)
        else:
            excitation = source['excitation_condition']
            payload = {key: source[key] for key in self._condition_fields}
            payload.update(selection, name=source['name'], excitation_conditions=excitation,
                           simulator_sample=source['simulator']['sample'], seed=source['simulator']['seed'],
                           management_sample=selection['sample_name'].upper().startswith('D'),
                           **self._monitoring_options(excitation))
            draft = self.create_task(payload, actor, connection=db)
        if (any(draft[key] != source[key] for key in (*self._condition_fields, 'method_version_id', 'excitation_condition'))
                or any(draft[key] != value for key, value in selection.items())
                or context(db, draft['id'])[0] != context(db, source['id'])[0]):
            raise AcquisitionError('queue_conditions_changed', '待测样品的条件与本次摄谱不同，请打开对应任务核对', status_code=409)
        return draft['id']

    def create_retest(self, db, source_id, name, group, actor, *, band_name=None):
        """Revalidate the frozen conditions through normal creation, without replaying any measurements."""
        from .turns import context
        source = self._task_dict(source_id, db)
        fields = (*self._condition_fields, 'queue_id', 'queue_item_id', 'sample_name', 'sample_kind', 'naming_mode',
                  'repeat_count')
        payload = {key: source[key] for key in fields}
        if db.execute('SELECT 1 FROM acquisition_task_options WHERE task_id=?', (source_id,)).fetchone():
            payload['name_length'] = source['name_length']
        excitation = dict(source['excitation_condition'])
        if source['task_kind'] == 'evaporation':
            # Unstarted or older angles use the stored sample name as their default band name.
            excitation.setdefault('band_name', source['sample_name'])
        turn = excitation.get('capture_turn')
        if turn:
            turn = excitation['capture_turn'] = {**turn, 'group': group}
        if band_name is not None:
            # One series can contain many independent groups of turns. Never reuse a sequence group.
            turn.setdefault('band_series', source['capture_turn']['group'])
            excitation['band_name'] = payload['sample_name'] = band_name
        simulator = source['simulator']
        payload.update(name=name, excitation_conditions=excitation, evaporation_conditions=source['evaporation_condition'],
                       simulator_sample=simulator['sample'], seed=simulator['seed'], fault_frame=simulator.get('fault_frame'),
                       management_sample=bool(db.execute('SELECT 1 FROM acquisition_management_tasks WHERE task_id=?',
                                                        (source_id,)).fetchone()))
        payload.update(self._monitoring_options(excitation))
        origin = {'previous_band_task_id' if band_name is not None else 'retest_source_task_id': source_id}
        draft = self.create_task(payload, actor, connection=db, capture_turn=turn, **origin)
        if (any(draft[key] != payload[key] for key in fields)
                or any(draft[key] != source[key] for key in ('name_length', 'method_version_id', 'simulator'))
                or draft['excitation_condition'] != excitation or context(db, draft['id'])[0] != context(db, source_id)[0]):
            raise AcquisitionError('acquisition_retest_changed', '原采集条件、样号或转角计划已变化，请核对后新建任务', status_code=409)
        return draft['id']

    @staticmethod
    def _create_sample(db: sqlite3.Connection, task: sqlite3.Row, *, sample_name: str | None = None) -> int:
        name = task['sample_name'] if sample_name is None else sample_name
        cursor = db.execute(
            (
                "INSERT INTO acquisition_samples(task_id, queue_item_id, repeat_index, "
                "sample_name_original, sample_name, sample_kind, storage_mode, status, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'collecting', ?, ?)"
            ),
            (
                task["id"],
                task["queue_item_id"],
                task["current_repeat_index"],
                name,
                name,
                task["sample_kind"],
                task["storage_mode"],
                utc_now(),
                utc_now(),
            ),
        )
        return int(cursor.lastrowid)

    def _current_sample(self, db: sqlite3.Connection, task_id: int, repeat_index: int) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM acquisition_samples WHERE task_id=? AND repeat_index=?", (task_id, repeat_index)
        ).fetchone()
        if row is None:
            raise AcquisitionError("acquisition_sample_missing", "当前重复次序缺少样品记录", status_code=409)
        return row

    @staticmethod
    def _message(
        db: sqlite3.Connection, task_id: int, level: str, code: str, message: str, details: dict[str, Any] | None = None
    ) -> None:
        db.execute(
            "INSERT INTO acquisition_messages(task_id, level, code, message, details_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, level, code, message, _json(details or {}), utc_now()),
        )

    @staticmethod
    def _audit(db: sqlite3.Connection, actor: int | None, action: str, target_id: int, details: dict[str, Any]) -> None:
        db.execute(
            (
                "INSERT INTO audit_events(actor_user_id, action, target_type, target_id, "
                "details_json, created_at) VALUES (?, ?, 'acquisition', ?, ?, ?)"
            ),
            (actor, action, target_id, _json(details), utc_now()),
        )

    def _store_event(
        self,
        db: sqlite3.Connection,
        task: sqlite3.Row,
        sample: sqlite3.Row,
        phase: str,
        frame_index: int,
        event: Any,
        virtual_time_ms: float,
        *,
        damaged: bool = False,
        damage_code: str | None = None,
        damage_message: str | None = None,
        attempt: int = 0,
        monitoring: dict[str, Any] | None = None,
        isolate_attempts: bool = False,
    ) -> None:
        from .turns import store_frame
        if store_frame(db, task, sample, phase, frame_index, event, virtual_time_ms, damaged,
                       attempt=attempt, monitoring=monitoring):
            return
        selected = [int(value) for value in json.loads(task["ccd_indices_json"] or "[]")]
        by_index = {int(ccd["ccd_index"]): ccd for ccd in (event.ccds or [])}
        details = event.details or {}
        for ccd_index in selected:
            ccd = by_index.get(ccd_index)
            points = ccd.get('points', []) if ccd is not None and (isolate_attempts or not damaged) else []
            blob = _pack_uint16(points) if points else None
            points_sha = hashlib.sha256(blob).hexdigest() if blob is not None else None
            if isolate_attempts:
                db.execute(
                    (
                        "INSERT INTO acquisition_attempt_frames(task_id, sample_id, repeat_index, attempt, phase, "
                        "frame_index, ccd_index, points_blob, points_count, points_sha256, "
                        "raw_transfer_sha256, raw_byte_length, headers_json, virtual_time_ms, "
                        "peak_value, peak_position, integral_value, monitoring_json, damaged, damage_code, "
                        "damage_message, captured_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                        "?, ?, ?, ?, ?, ?, ?)"
                    ),
                    (
                        task["id"],
                        sample["id"],
                        sample["repeat_index"],
                        int(attempt),
                        phase,
                        frame_index,
                        ccd_index,
                        blob,
                        len(points),
                        points_sha,
                        details.get("sha256"),
                        int(details.get("byte_length", 0)),
                        _json(details.get("headers", [])),
                        virtual_time_ms,
                        max(points) if points else None,
                        points.index(max(points)) if points else None,
                        float(sum(points)) if points else None,
                        _json(monitoring or {}),
                        int(damaged or ccd is None),
                        damage_code,
                        damage_message,
                        utc_now(),
                    ),
                )
            else:
                db.execute(
                    (
                        "INSERT INTO acquisition_frames(task_id, sample_id, repeat_index, phase, "
                        "frame_index, ccd_index, points_blob, points_count, points_sha256, "
                        "raw_transfer_sha256, raw_byte_length, headers_json, virtual_time_ms, "
                        "peak_value, peak_position, integral_value, damaged, damage_code, "
                        "damage_message, captured_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                        "?, ?, ?, ?, ?, ?)"
                    ),
                    (
                        task["id"],
                        sample["id"],
                        sample["repeat_index"],
                        phase,
                        frame_index,
                        ccd_index,
                        blob,
                        len(points),
                        points_sha,
                        details.get("sha256"),
                        int(details.get("byte_length", 0)),
                        _json(details.get("headers", [])),
                        virtual_time_ms,
                        max(points) if points else None,
                        points.index(max(points)) if points else None,
                        float(sum(points)) if points else None,
                        int(damaged or ccd is None),
                        damage_code,
                        damage_message,
                        utc_now(),
                    ),
                )

    @staticmethod
    def attempt_complete(db, task, sample, turn_index, attempt):
        from .turns import context
        config, _ = context(db, task['id'])
        if config and config['multiple']:
            turn = config['plan'][turn_index]
            ccds = turn['ccd_indices']
            count = turn['geometry']['points_per_ccd']
            rows = db.execute('SELECT * FROM acquisition_turn_frames WHERE task_id=? AND repeat_index=? '
                              'AND turn_index=? AND attempt=?', (task['id'], sample['repeat_index'], turn_index, attempt))
        else:
            ccds = json.loads(task['ccd_indices_json'])
            count = db.execute('SELECT points_per_ccd FROM ccd_layouts WHERE id=?', (task['ccd_layout_id'],)).fetchone()[0]
            rows = db.execute('SELECT * FROM acquisition_attempt_frames WHERE sample_id=? AND attempt=?', (sample['id'], attempt))
        expected = {(phase, frame_index, ccd) for phase in ('burn', 'dark')
                    for frame_index in range(task[f'{phase}_frame_count']) for ccd in ccds}
        for row in rows:
            key = (row['phase'], row['frame_index'], row['ccd_index'])
            blob = row['points_blob'] or b''
            if (key not in expected or row['damaged'] or row['points_count'] != count or
                    len(blob) != count * 2 or hashlib.sha256(blob).hexdigest() != row['points_sha256']):
                return False
            expected.remove(key)
        return not expected

    def _store_damaged(
        self,
        db: sqlite3.Connection,
        task: sqlite3.Row,
        sample: sqlite3.Row,
        phase: str,
        frame_index: int,
        event: Any,
        *,
        attempt: int = 0,
        monitoring: dict[str, Any] | None = None,
        isolate_attempts: bool = False,
    ) -> None:
        details = event.details or {}
        self._store_event(
            db,
            task,
            sample,
            phase,
            frame_index,
            event,
            self._virtual_time(task, sample["repeat_index"], phase, frame_index),
            damaged=True,
            damage_code=str(details.get("code", "device_fault")),
            damage_message=event.message or "CCD 帧损坏",
            attempt=attempt,
            monitoring=monitoring,
            isolate_attempts=isolate_attempts,
        )

    @staticmethod
    def _virtual_time(task: sqlite3.Row, repeat_index: int, phase: str, frame_index: int) -> float:
        per_repeat = float(task["pre_excitation_seconds"]) + (
            int(task["burn_frame_count"]) + int(task["dark_frame_count"])
        ) * float(task["sampling_period_seconds"])
        offset = float(task["countdown_seconds"]) + repeat_index * per_repeat + float(task["pre_excitation_seconds"])
        if phase == "dark":
            offset += int(task["burn_frame_count"]) * float(task["sampling_period_seconds"])
        return (offset + frame_index * float(task["sampling_period_seconds"])) * 1000

    def _finalize_sample(
        self,
        db: sqlite3.Connection,
        task: sqlite3.Row,
        sample: sqlite3.Row,
        actor_user_id: int | None,
        *,
        accepted_attempts: dict[str, int] | None = None,
    ) -> tuple[bool, str]:
        from .turns import finalize
        turn_hash = finalize(db, task, sample, accepted_attempts=accepted_attempts)
        if turn_hash is not None:
            db.execute("UPDATE acquisition_samples SET status='completed',finalized=1,result_sha256=?,completed_at=?,updated_at=? WHERE id=?",
                (turn_hash, utc_now(), utc_now(), sample['id']))
            return True, turn_hash
        selected = [int(value) for value in json.loads(task["ccd_indices_json"] or "[]")]
        burn_expected = int(task["burn_frame_count"])
        dark_expected = int(task["dark_frame_count"])
        has_attempts = db.execute(
            "SELECT 1 FROM acquisition_attempt_frames WHERE sample_id=? LIMIT 1", (sample["id"],)
        ).fetchone() is not None
        if has_attempts:
            winning_attempt = (accepted_attempts or {}).get(attempt_key(sample['repeat_index'], 0))
            if winning_attempt is None:
                raise AcquisitionError('acquisition_frames_incomplete', '当前重复没有确认的采集尝试')
            attempt_frames = db.execute(
                "SELECT * FROM acquisition_attempt_frames WHERE sample_id=? AND attempt=? ORDER BY phase, frame_index, ccd_index",
                (sample["id"], winning_attempt),
            ).fetchall()
            if any(frame["damaged"] for frame in attempt_frames) or len(attempt_frames) != len(selected) * (
                burn_expected + dark_expected
            ):
                raise AcquisitionError("acquisition_frames_incomplete", "当前重复存在损坏或不完整帧，不能完成收尾")
            db.execute(
                "UPDATE acquisition_attempt_frames SET accepted=1 WHERE task_id=? AND repeat_index=? AND attempt=? AND damaged=0",
                (task["id"], sample["repeat_index"], winning_attempt),
            )
            for row in attempt_frames:
                db.execute(
                    (
                        "INSERT INTO acquisition_frames(task_id, sample_id, repeat_index, phase, "
                        "frame_index, ccd_index, points_blob, points_count, points_sha256, "
                        "raw_transfer_sha256, raw_byte_length, headers_json, virtual_time_ms, "
                        "peak_value, peak_position, integral_value, damaged, damage_code, "
                        "damage_message, captured_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                        "?, ?, ?, ?, ?, ?)"
                    ),
                    (
                        row["task_id"],
                        row["sample_id"],
                        row["repeat_index"],
                        row["phase"],
                        row["frame_index"],
                        row["ccd_index"],
                        row["points_blob"],
                        row["points_count"],
                        row["points_sha256"],
                        row["raw_transfer_sha256"],
                        row["raw_byte_length"],
                        row["headers_json"],
                        row["virtual_time_ms"],
                        row["peak_value"],
                        row["peak_position"],
                        row["integral_value"],
                        row["damaged"],
                        row["damage_code"],
                        row["damage_message"],
                        row["captured_at"],
                    ),
                )
        frames = db.execute(
            "SELECT * FROM acquisition_frames WHERE sample_id=? ORDER BY phase, frame_index, ccd_index", (sample["id"],)
        ).fetchall()
        if any(frame["damaged"] for frame in frames) or len(frames) != len(selected) * (burn_expected + dark_expected):
            raise AcquisitionError("acquisition_frames_incomplete", "当前重复存在损坏或不完整帧，不能完成收尾")
        # 必须同时满足帧总数与无损坏要求；后续按阶段、帧号和 CCD 精确取帧。
        by_key = {(row["phase"], int(row["frame_index"]), int(row["ccd_index"])): row for row in frames}
        # 预热仅完成原始帧记录，不生成可供正式分析使用的样品谱带。
        if sample["sample_kind"] == "preheat":
            result_hash = hashlib.sha256(
                "|".join(row["points_sha256"] or "" for row in frames).encode("ascii")
            ).hexdigest()
            db.execute(
                "UPDATE acquisition_samples SET status='completed', finalized=1, result_sha256=?, completed_at=?, updated_at=? WHERE id=?",
                (result_hash, utc_now(), utc_now(), sample["id"]),
            )
            self._message(
                db,
                task["id"],
                "success",
                "sample.preheat.completed",
                "预热采集完成，未写入正式样品谱带",
                {"sample_id": sample["id"], "result_sha256": result_hash},
            )
            return True, result_hash
        points_count = int(
            db.execute("SELECT points_per_ccd FROM ccd_layouts WHERE id=?", (task["ccd_layout_id"],)).fetchone()[0]
        )
        band_hashes: list[str] = []
        for ccd_index in selected:
            exposure = json.loads(task['simulator_json']).get('exposure_by_ccd', {}).get(str(ccd_index))
            start = exposure['start_frame'] - 1 if exposure else 0
            end = exposure['end_frame'] if exposure else burn_expected
            mode = exposure['storage_mode'] if exposure else sample['storage_mode']
            burn_rows = [by_key[("burn", index, ccd_index)] for index in range(start, end)]
            dark_rows = [by_key[("dark", index, ccd_index)] for index in range(dark_expected)]
            burn_blobs = [bytes(row["points_blob"]) for row in burn_rows]
            dark_blobs = [bytes(row["points_blob"]) for row in dark_rows]
            # 按燃烧和暗采集周期计算平均谱带，公式与即时测量使用同一实现。
            mean_blob = average_points(
                burn_blobs,
                dark_blobs,
                points_count,
                burn_cycle_seconds=float(task["burn_cycle_seconds"]),
                dark_cycle_seconds=float(task["dark_cycle_seconds"]),
            )
            mean_hash = hashlib.sha256(mean_blob).hexdigest()
            # 两种模式都保存平均谱带；全时模式额外保存逐帧数组供区间分析。
            burn_blob = b"".join(burn_blobs) if mode == "full_interval" else None
            dark_blob = b"".join(dark_blobs) if mode == "full_interval" else None
            burn_hash = hashlib.sha256(burn_blob).hexdigest() if burn_blob is not None else None
            dark_hash = hashlib.sha256(dark_blob).hexdigest() if dark_blob is not None else None
            band_hashes.extend(value for value in (mean_hash, burn_hash, dark_hash) if value)
            db.execute(
                (
                    "INSERT INTO acquisition_sample_bands(sample_id, ccd_index, storage_mode, points_count,"
                    " burn_frame_count, dark_frame_count, mean_blob, mean_sha256, burn_frames_blob,"
                    " burn_sha256, dark_frames_blob, dark_sha256, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                ),
                (
                    sample["id"],
                    ccd_index,
                    mode,
                    len(mean_blob) // 4,
                    len(burn_rows),
                    dark_expected,
                    mean_blob,
                    mean_hash,
                    burn_blob,
                    burn_hash,
                    dark_blob,
                    dark_hash,
                    utc_now(),
                ),
            )
        # 按 CCD 顺序汇总谱带哈希，固化标记和最终哈希在当前事务内一起写入。
        result_hash = hashlib.sha256("|".join(band_hashes).encode("ascii")).hexdigest()
        db.execute(
            "UPDATE acquisition_samples SET status='completed', finalized=1, result_sha256=?, completed_at=?, updated_at=? WHERE id=?",
            (result_hash, utc_now(), utc_now(), sample["id"]),
        )
        self._message(
            db,
            task["id"],
            "success",
            "sample.completed",
            "当前重复采集完成",
            {"sample_id": sample["id"], "repeat_index": sample["repeat_index"], "result_sha256": result_hash},
        )
        return True, result_hash

    def measurement_frames(self, db, task_id, repeat_index, turn_index, *, allow_paused=False, **filters):
        """Read provisional frames exclusively for measurement observation in the caller's snapshot."""
        from . import turns

        task, _, _ = self._context(task_id, db)
        sample = db.execute('SELECT status,finalized FROM acquisition_samples WHERE task_id=? AND repeat_index=?',
                            (task_id, repeat_index)).fetchone()
        if sample is None:
            return [], False
        config, runtime = turns.context(db, task_id)
        multiple = bool(config and config['multiple'])
        if sample['finalized'] or not monitoring_config(task).get('isolated'):
            return self.frames(task_id, repeat_index=repeat_index, turn_index=turn_index, connection=db,
                               verify_points=True, **filters), False
        available_states = {'burn', 'dark', 'pre_excitation', 'between_repeats', 'countdown'}
        if allow_paused:
            available_states.add('paused')
        if (sample['status'] != 'collecting' or repeat_index != task['current_repeat_index']
                or task['status'] not in available_states):
            return [], False

        state = get_monitoring_state(db, task_id)
        if state['awaiting_intervention']:
            return [], False
        current_turn = runtime['turn_index'] if multiple else 0
        target_turn = turn_index if multiple else 0
        attempt = state['accepted_attempts'].get(attempt_key(repeat_index, target_turn))
        if attempt is None and target_turn == current_turn:
            attempt = state['attempt']
        if attempt is None:
            return [], False

        if multiple:
            damaged = db.execute('SELECT 1 FROM acquisition_turn_frames WHERE task_id=? AND repeat_index=? '
                                 'AND turn_index=? AND attempt=? AND damaged=1',
                                 (task_id, repeat_index, turn_index, attempt)).fetchone()
            rows = [] if damaged else turns.frames(db, task_id, repeat_index, turn_index=turn_index,
                                                   attempt=attempt, **filters)
        else:
            damaged = db.execute('SELECT 1 FROM acquisition_attempt_frames WHERE task_id=? AND repeat_index=? '
                                 'AND attempt=? AND damaged=1', (task_id, repeat_index, attempt)).fetchone()
            rows = [] if damaged else self.frames(task_id, repeat_index=repeat_index, turn_index=turn_index,
                                                  connection=db, verify_points=True, observation_attempt=attempt, **filters)
        return rows, True

    def frames(
        self,
        task_id: int,
        *,
        repeat_index: int | None = None,
        phase: str | None = None,
        ccd_index: int | None = None,
        include_points: bool = False,
        turn_index: int | None = None,
        frame_index: int | None = None,
        verify_points: bool = False,
        evidence: bool = False,
        connection: sqlite3.Connection | None = None,
        observation_attempt: int | None = None,
    ) -> list[dict[str, Any]]:
        where = ["task_id=?"]
        args: list[Any] = [task_id]
        if repeat_index is not None:
            where.append("repeat_index=?")
            args.append(int(repeat_index))
        if phase is not None:
            if phase not in {"burn", "dark"}:
                raise AcquisitionError("acquisition_phase_invalid", "阶段必须是 burn 或 dark")
            where.append("phase=?")
            args.append(phase)
        if ccd_index is not None:
            where.append("ccd_index=?")
            args.append(int(ccd_index))
        if frame_index is not None:
            where.append("frame_index=?")
            args.append(frame_index)
        with (self.database.read() if connection is None else nullcontext(connection)) as db:
            task, _, _ = self._context(task_id, db)
            from .turns import frames
            turn_frames = frames(db, task_id, repeat_index, phase, ccd_index, include_points,
                                 turn_index=turn_index, frame_index=frame_index,
                                 published_task=None if evidence else task)
            if turn_frames is not None:
                return turn_frames
            from .turns import context
            config, _ = context(db, task_id)
            capture_turn = json.loads(task['excitation_condition_json'] or '{}').get('capture_turn')
            if config and not config['multiple']:
                capture_turn = {'turn_index': 0, 'angle_deg': config['plan'][0]['angle_deg']}
            if turn_index is not None and (not capture_turn or capture_turn['turn_index'] != turn_index):
                return []
            isolated = monitoring_config(task).get('isolated')
            table = 'acquisition_attempt_frames' if isolated and (evidence or observation_attempt is not None) else 'acquisition_frames'
            if observation_attempt is not None:
                where.append('attempt=?')
                args.append(observation_attempt)
            rows = db.execute(
                f"SELECT * FROM {table} WHERE {' AND '.join(where)} ORDER BY repeat_index, phase, frame_index, ccd_index",
                args,
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                if table == 'acquisition_attempt_frames':
                    item['monitoring'] = json.loads(item.pop('monitoring_json'))
                if capture_turn:
                    item.update(turn_index=capture_turn['turn_index'], angle_deg=capture_turn['angle_deg'])
                if include_points and row["points_blob"] is not None:
                    if (verify_points or frame_index is not None) and (
                        row['dtype'] != 'uint16' or row['endianness'] != 'little'
                        or row['points_count'] <= 0 or len(row['points_blob']) != row['points_count'] * 2
                        or hashlib.sha256(row['points_blob']).hexdigest() != row['points_sha256']
                    ):
                        raise AcquisitionError('acquisition_frame_integrity_failed', '采集原始帧校验失败')
                    item["points"] = _unpack_uint16(row["points_blob"], int(row["points_count"]))
                item.pop("points_blob", None)
                result.append(item)
            return result

    def analysis(self, task_id: int, repeat_index: int | None = None) -> dict[str, Any]:
        self._context(task_id)
        with self.database.read() as db:
            task = db.execute("SELECT * FROM acquisition_tasks WHERE id=?", (task_id,)).fetchone()
            repeat = int(task["current_repeat_index"] if repeat_index is None else repeat_index)
            points_count = int(
                db.execute("SELECT points_per_ccd FROM ccd_layouts WHERE id=?", (task["ccd_layout_id"],)).fetchone()[0]
            )
            frames = db.execute(
                "SELECT * FROM acquisition_frames WHERE task_id=? AND repeat_index=? ORDER BY phase, frame_index, ccd_index",
                (task_id, repeat),
            ).fetchall()
            curves = []
            for row in frames:
                curve = dict(row)
                blob = curve.pop("points_blob", None)
                if blob is not None:
                    curve["points"] = _unpack_uint16(blob, int(row["points_count"]))
                curve["headers"] = json.loads(curve.pop("headers_json") or "[]")
                curve["damaged"] = bool(curve["damaged"])
                curves.append(curve)
            intervals = []
            for interval in db.execute(
                "SELECT * FROM acquisition_intervals WHERE task_id=? AND repeat_index=? ORDER BY start_frame_index",
                (task_id, repeat),
            ).fetchall():
                stats = []
                for ccd in json.loads(task["ccd_indices_json"] or "[]"):
                    selected = [
                        row
                        for row in frames
                        if row["phase"] == "burn"
                        and int(row["frame_index"])
                        in range(interval["start_frame_index"], interval["end_frame_index"] + 1)
                        and int(row["ccd_index"]) == int(ccd)
                        and not row["damaged"]
                        and row["points_blob"] is not None
                    ]
                    point_mean: list[float] = []
                    if selected:
                        values = [_unpack_uint16(row["points_blob"], points_count) for row in selected]
                        point_mean = [
                            sum(frame[index] for frame in values) / len(values) for index in range(points_count)
                        ]
                    stats.append(
                        {
                            "ccd_index": ccd,
                            "frame_count": len(selected),
                            "damaged_count": (interval["end_frame_index"] - interval["start_frame_index"] + 1)
                            - len(selected),
                            "point_mean": point_mean,
                            "point_mean_sha256": hashlib.sha256(_pack_float32(point_mean)).hexdigest()
                            if point_mean
                            else None,
                            "peak_mean": sum(row["peak_value"] or 0 for row in selected) / len(selected)
                            if selected
                            else None,
                            "integral_mean": sum(row["integral_value"] or 0 for row in selected) / len(selected)
                            if selected
                            else None,
                        }
                    )
                intervals.append(dict(interval) | {"stats": stats})
            return {
                "task_id": task_id,
                "repeat_index": repeat,
                "points_per_ccd": points_count,
                "curves": curves,
                "intervals": intervals,
            }

    def mark_interval(self, task_id: int, payload: dict[str, Any], actor_user_id: int | None = None) -> dict[str, Any]:
        repeat = int(payload.get("repeat_index", 0))
        label = str(payload.get("label", "")).strip()
        start = int(payload.get("start_frame_index", -1))
        end = int(payload.get("end_frame_index", -1))
        if not label or len(label) > 50 or start < 0 or end < start:
            raise AcquisitionError("acquisition_interval_invalid", "区间名称或帧范围无效")
        with self.database.write() as db:
            task = db.execute("SELECT * FROM acquisition_tasks WHERE id=?", (task_id,)).fetchone()
            if task is None:
                raise AcquisitionError("acquisition_task_not_found", "采集任务不存在", status_code=404)
            expected = set(range(start, end + 1))
            actual = {
                int(row[0])
                for row in db.execute(
                    "SELECT DISTINCT frame_index FROM acquisition_frames WHERE task_id=? AND repeat_index=? AND phase='burn'",
                    (task_id, repeat),
                ).fetchall()
            }
            if not expected.issubset(actual):
                raise AcquisitionError(
                    "acquisition_interval_not_captured",
                    "区间包含尚未采集的燃烧帧",
                    details={"missing": sorted(expected - actual)},
                    status_code=409,
                )
            overlap = db.execute(
                (
                    "SELECT frame_index FROM acquisition_frames WHERE task_id=? AND repeat_index=? "
                    "AND phase='burn' AND frame_index BETWEEN ? AND ? AND interval_label IS NOT NULL "
                    "AND interval_label<>? LIMIT 1"
                ),
                (task_id, repeat, start, end, label),
            ).fetchone()
            if overlap is not None:
                raise AcquisitionError("acquisition_interval_overlap", "区间与已有标记重叠", status_code=409)
            db.execute(
                (
                    "UPDATE acquisition_frames SET interval_label=NULL WHERE task_id=? AND "
                    "repeat_index=? AND phase='burn' AND interval_label=?"
                ),
                (task_id, repeat, label),
            )
            db.execute(
                (
                    "UPDATE acquisition_frames SET interval_label=? WHERE task_id=? AND "
                    "repeat_index=? AND phase='burn' AND frame_index BETWEEN ? AND ?"
                ),
                (label, task_id, repeat, start, end),
            )
            db.execute(
                (
                    "INSERT INTO acquisition_intervals(task_id, repeat_index, label, "
                    "start_frame_index, end_frame_index, created_by, created_at) VALUES (?, ?, ?, ?, "
                    "?, ?, ?) ON CONFLICT(task_id, repeat_index, label) DO UPDATE SET "
                    "start_frame_index=excluded.start_frame_index, "
                    "end_frame_index=excluded.end_frame_index, created_by=excluded.created_by, "
                    "created_at=excluded.created_at"
                ),
                (task_id, repeat, label, start, end, actor_user_id, utc_now()),
            )
            self._message(
                db,
                task_id,
                "info",
                "interval.mark",
                "蒸发区间已标记",
                {"repeat_index": repeat, "label": label, "start": start, "end": end},
            )
            self._audit(
                db,
                actor_user_id,
                "acquisition.interval.mark",
                task_id,
                {"repeat_index": repeat, "label": label, "start": start, "end": end},
            )
        return self.analysis(task_id, repeat)

    def rename(
        self, task_id: int, sample_id: int, post_name: str, actor_user_id: int | None = None,
        *, name_length: int | None = None
    ) -> dict[str, Any]:
        with self.database.write() as db:
            task = db.execute("SELECT * FROM acquisition_tasks WHERE id=?", (task_id,)).fetchone()
            sample = db.execute(
                "SELECT * FROM acquisition_samples WHERE id=? AND task_id=?", (sample_id, task_id)
            ).fetchone()
            if task is None or sample is None:
                raise AcquisitionError("acquisition_sample_not_found", "采集样品不存在", status_code=404)
            if db.execute("SELECT 1 FROM acquisition_sample_disposals WHERE sample_id=?", (sample_id,)).fetchone():
                raise AcquisitionError("sample_discarded", "已删除样品不能重命名", status_code=409)
            option = db.execute("SELECT name_length FROM acquisition_task_options WHERE task_id=?", (task_id,)).fetchone()
            # 优先使用本次指定的样号长度，其次使用任务设置；旧任务仍按原有十位口径。
            limit = name_length or (int(option[0]) if option else 10)
            name, _ = normalize_name(post_name, limit)
            if not name:
                raise AcquisitionError("sample_name_invalid", "采集后名称不能为空")
            db.execute(
                "INSERT INTO acquisition_task_options VALUES (?,?) ON CONFLICT(task_id) DO UPDATE SET name_length=excluded.name_length",
                (task_id, limit),
            )
            if task["status"] != "completed" or sample["status"] != "completed" or not sample["finalized"]:
                raise AcquisitionError("sample_not_completed", "只有完整采集样品可以后命名", status_code=409)
            # 改名只改名称字段，保存原谱带哈希到审计，便于证明谱数据内容未变。
            hashes_before = [
                row[0]
                for row in db.execute(
                    "SELECT mean_sha256 FROM acquisition_sample_bands WHERE sample_id=? ORDER BY ccd_index",
                    (sample_id,),
                ).fetchall()
            ]
            # 同一任务的多个重复代表同一样品，采集后命名要同步这些重复及任务名称。
            db.execute(
                "UPDATE acquisition_samples SET sample_name=?, updated_at=? WHERE task_id=?", (name, utc_now(), task_id)
            )
            db.execute(
                "UPDATE acquisition_tasks SET sample_name=?, naming_mode='post', updated_at=? WHERE id=?",
                (name, utc_now(), task_id),
            )
            # 关联队列的后命名也使用当前连接提交，队列更新失败会回滚全部改名。
            if task["queue_id"] is not None and task["queue_item_id"] is not None:
                try:
                    self.sample_queues.rename_linked_item(
                        int(task["queue_id"]), int(task["queue_item_id"]), name, actor_user_id,
                        connection=db, name_length=limit
                    )
                except SampleQueueError as exc:
                    raise AcquisitionError(
                        exc.code, exc.message, details=exc.details, status_code=exc.status_code
                    ) from exc
            self._message(
                db,
                task_id,
                "success",
                "sample.rename",
                "采集后样品名称已保存",
                {"sample_id": sample_id, "name": name, "mean_hashes": hashes_before},
            )
            self._audit(
                db,
                actor_user_id,
                "acquisition.sample.rename",
                sample_id,
                {"task_id": task_id, "name": name, "mean_hashes": hashes_before},
            )
        return self._task_dict(task_id)

    def completed_exposure_frames(self, db, task, sample, band):
        """Only the published attempt may supply a temporary interval for a saved mean."""
        if not sample['finalized'] or sample['status'] != 'completed' or sample['sample_kind'] == 'preheat':
            raise AcquisitionError('acquisition_observation_unavailable', '当前记录没有已完成的样品谱带')
        rows = self.frames(task['id'], connection=db, repeat_index=sample['repeat_index'],
                           turn_index=band.get('turn_index'), ccd_index=band['ccd_index'],
                           include_points=True, verify_points=True)
        burns = [row for row in rows if row['phase'] == 'burn']
        darks = [row for row in rows if row['phase'] == 'dark']
        if (len({row.get('attempt') for row in rows}) != 1
                or any(row['sample_id'] != sample['id'] or row['damaged']
                       or len(row.get('points', ())) != band['points_count'] for row in rows)
                or [row['frame_index'] for row in burns] != list(range(task['burn_frame_count']))
                or [row['frame_index'] for row in darks] != list(range(task['dark_frame_count']))):
            raise AcquisitionError('acquisition_observation_interval_unavailable', '原始燃烧帧或空白帧不完整，无法调整曝光区间')
        return [row['points'] for row in burns], [row['points'] for row in darks]

    def band(self, sample_id: int, ccd_index: int | None = None, include_points: bool = False) -> list[dict[str, Any]]:
        with self.database.read() as db:
            from .turns import decoded_bands
            db.execute('BEGIN')
            bands = [row for row in decoded_bands(db, sample_id, include_points) if ccd_index is None or row['ccd_index'] == ccd_index]
            if include_points and any(band['storage_mode'] == 'averaged' for band in bands):
                sample = db.execute('SELECT * FROM acquisition_samples WHERE id=?', (sample_id,)).fetchone()
                task, _, _ = self._context(sample['task_id'], db)
                for band in bands:
                    if band['storage_mode'] != 'averaged':
                        continue
                    # A saved mean remains viewable even when the raw capture is unavailable.
                    try:
                        self.completed_exposure_frames(db, task, sample, band)
                    except AcquisitionError:
                        band['can_adjust_exposure'] = False
                    else:
                        band['can_adjust_exposure'] = True
            return bands

    @staticmethod
    def spectrum_index_sql(*, sample_session: bool = False) -> str:
        """Composable metadata for completed, published samples."""
        session_column = 's.queue_item_id,' if sample_session else ''
        session_filter = """ AND t.task_kind='sample' AND t.discarded_at IS NULL
            AND json_extract(t.excitation_condition_json, '$.sample_session_id')=:sample_session_id""" if sample_session else ''
        return f"""SELECT s.id, s.task_id, {session_column} s.repeat_index, s.sample_name, s.result_sha256, s.completed_at, s.storage_mode,
            t.name AS task_name, t.task_kind, t.method_id, t.method_version,
            json_extract(t.excitation_condition_json, '$.band_name') AS capture_band_name,
            (SELECT json_group_array(json_object('turn_index', b.turn_index, 'angle_deg', b.angle_deg,
                'ccd_index', b.ccd_index, 'storage_mode', b.storage_mode))
                FROM (SELECT turn_index, angle_deg, ccd_index, storage_mode FROM acquisition_turn_bands
                      WHERE sample_id=s.id ORDER BY turn_index, ccd_index) b) AS turn_bands_json,
            t.burn_frame_count, t.dark_frame_count, t.ccd_indices_json, t.simulator_json, l.points_per_ccd,
            CASE WHEN json_type(t.simulator_json, '$.source_frame_count') IS NULL THEN t.burn_frame_count
                ELSE json_extract(t.simulator_json, '$.source_frame_count') END AS frame_count,
            CASE WHEN t.task_kind='evaporation' AND t.sample_kind!='preheat'
                AND json_extract(t.excitation_condition_json, '$.capture_turn.multiple')
                THEN json_extract(t.excitation_condition_json, '$.capture_turn') END AS capture_turn_json
            FROM acquisition_samples s JOIN acquisition_tasks t ON t.id=s.task_id
            JOIN ccd_layouts l ON l.id=t.ccd_layout_id
            WHERE s.finalized=1 AND s.status='completed'
                AND t.sample_kind!='preheat' AND s.sample_kind!='preheat'
                AND NOT EXISTS(SELECT 1 FROM acquisition_sample_disposals d WHERE d.sample_id=s.id){session_filter}"""

    def spectrum_records(self) -> list[dict[str, Any]]:
        with self.database.read() as db:
            return [dict(row) for row in db.execute(self.spectrum_index_sql() + " ORDER BY s.id DESC")]

    def spectrum_snapshot(
        self, sample_id: int, *, include_frames: bool = False, band_position: int | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        with (self.database.read() if connection is None else nullcontext(connection)) as db:
            row = db.execute(
                (
                    "SELECT s.*, t.name AS task_name, t.task_kind, t.method_id, t.method_version, t.ccd_indices_json, t.burn_frame_count, t.dark_frame_count, t.simulator_json, t.burn_cycle_seconds, t.dark_cycle_seconds, t.method_version_id, t.pre_excitation_seconds, t.device_profile_id, "
                    "json_extract(t.excitation_condition_json, '$.band_name') AS capture_band_name, "
                    "json_extract(t.excitation_condition_json, '$.capture_turn') AS capture_turn_json "
                    "FROM acquisition_samples s JOIN acquisition_tasks t ON t.id=s.task_id "
                    "WHERE s.id=? AND s.finalized=1 AND s.status='completed' "
                    "AND NOT EXISTS(SELECT 1 FROM acquisition_sample_disposals d WHERE d.sample_id=s.id)"
                ),
                (sample_id,),
            ).fetchone()
            if row is None:
                raise AcquisitionError("acquisition_sample_not_found", "已完成采集样品不存在", status_code=404)
            sample = dict(row)
            from .turns import context
            config, _ = context(db, sample['task_id'])
            from .turns import decoded_bands
            bands = decoded_bands(db, sample_id, include_points=True, band_position=band_position)
            frames = []
            if include_frames and (band_position is None or 0 <= band_position < len(bands)):
                selection = {} if band_position is None else {
                    'ccd_index': bands[band_position]['ccd_index'], 'turn_index': bands[band_position].get('turn_index')
                }
                frames = self.frames(sample['task_id'], repeat_index=sample['repeat_index'],
                                     include_points=True, verify_points=True, connection=db, **selection)
        return {
            "sample": sample,
            "bands": bands,
            "frames": frames,
            'turns': config,
        }

    def measurement_snapshot(self, task_id: int) -> dict[str, Any]:
        with self.database.read() as db:
            # 显式开启读事务，使样品状态和谱带读取来自同一数据库快照。
            db.execute("BEGIN")
            task, _, _ = self._context(task_id, db)
            result = {"task_id": task_id, "method_version_id": task["method_version_id"], "samples": []}
            for sample in db.execute("SELECT * FROM acquisition_samples WHERE task_id=? ORDER BY repeat_index", (task_id,)):
                if db.execute("SELECT 1 FROM acquisition_sample_disposals WHERE sample_id=?", (sample["id"],)).fetchone():
                    continue
                bands = []
                from .turns import measurement_bands
                turn_bands = measurement_bands(db, task, sample)
                if turn_bands is not None:
                    result['samples'].append({'id': sample['id'], 'name': sample['sample_name'],
                        'repeat_index': sample['repeat_index'], 'complete': bool(sample['finalized']), 'bands': turn_bands})
                    continue
                # 已固化样品直接读取正式平均谱带；采集中样品按当前有效帧临时计算。
                if sample["finalized"]:
                    for band in db.execute("SELECT * FROM acquisition_sample_bands WHERE sample_id=?", (sample["id"],)):
                        blob = bytes(band["mean_blob"])
                        if hashlib.sha256(blob).hexdigest() != band["mean_sha256"]:
                            raise AcquisitionError("acquisition_band_integrity_failed", "测量谱带 SHA-256 校验失败")
                        bands.append({"ccd_index": band["ccd_index"], "points": _unpack_float32(blob, band["points_count"]),
                                      "burn_count": band["burn_frame_count"], "dark_count": band["dark_frame_count"]})
                else:
                    frames = db.execute(
                        "SELECT * FROM acquisition_frames WHERE sample_id=? AND damaged=0 ORDER BY frame_index", (sample["id"],)
                    ).fetchall()
                    for ccd_index in json.loads(task["ccd_indices_json"]):
                        selected = [row for row in frames if row["ccd_index"] == ccd_index and row["points_blob"] is not None]
                        for row in selected:
                            if hashlib.sha256(row["points_blob"]).hexdigest() != row["points_sha256"]:
                                raise AcquisitionError("acquisition_frame_integrity_failed", "测量原始帧 SHA-256 校验失败")
                        exposure = json.loads(task['simulator_json']).get('exposure_by_ccd', {}).get(str(ccd_index))
                        burn = [bytes(row['points_blob']) for row in selected if row['phase'] == 'burn'
                                and (not exposure or exposure['start_frame'] - 1 <= row['frame_index'] < exposure['end_frame'])]
                        dark = [bytes(row["points_blob"]) for row in selected if row["phase"] == "dark"]
                        # 尚未收到燃烧帧时不造零值；暗帧未齐时先显示临时平均谱带。
                        if burn:
                            count = int(selected[0]["points_count"])
                            mean = average_points(burn, dark, count, burn_cycle_seconds=task["burn_cycle_seconds"],
                                                  dark_cycle_seconds=task["dark_cycle_seconds"])
                            bands.append({"ccd_index": ccd_index, "points": _unpack_float32(mean, count),
                                          "burn_count": len(burn), "dark_count": len(dark)})
                result["samples"].append({"id": sample["id"], "name": sample["sample_name"],
                    "repeat_index": sample["repeat_index"], "complete": bool(sample["finalized"]), "bands": bands})
            return result
