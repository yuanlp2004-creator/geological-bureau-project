from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from ...db import Database, utc_now
from ..devices import DeviceProfiles
from ..sample_queues import SampleQueueError, SampleQueueService, normalize_name
from .codec import average_points
from .queue_progress import FORMAL_QUEUE_TASK, VISIBLE_TASK, queue_summaries
from .sample_list import require_visible, sample_order
from .monitoring import normalize_monitoring_config
from .monitoring_repository import (
    attempt_key,
    get_monitoring_state,
    list_decisions,
    monitoring_config,
)
from .values import AcquisitionError, AcquisitionState, _SAMPLE_KINDS, _STORAGE_MODES, _TASK_KINDS, _json
from ..methods import MethodService, OpticalCatalog


_ANALYSIS_SAMPLE_SELECT = """
    SELECT s.id, s.task_id, s.sample_name_original, s.sample_kind, s.repeat_index, s.result_sha256,
           CASE WHEN n.sample_id IS NULL THEN s.sample_name ELSE COALESCE(n.number_name, '') END AS sample_name,
           n.number_group, n.number_position,
           json_extract(t.excitation_condition_json, '$.capture_turn.multiple') AS single_of_multiple,
           t.name AS task_name, t.method_version_id, t.method_id, t.method_version,t.task_kind,t.discarded_at,
           coalesce(nullif(json_extract(t.simulator_json,'$.measure_time'),''),s.completed_at) AS completed_at,
           json_extract(t.excitation_condition_json,'$.sample_session_id') AS sample_session_id,
           l.hidden_at IS NOT NULL AS sample_hidden,
           s.status='completed' AND s.finalized=1 AS completed_and_finalized,
           s.sample_kind='preheat' AS preheat,
           t.naming_mode='post' AND s.sample_name IS NOT s.sample_name_original AS post_named,
           EXISTS(SELECT 1 FROM acquisition_management_tasks m WHERE m.task_id=t.id) AS management_sample,
           l.hidden_at IS NOT NULL OR EXISTS(SELECT 1 FROM acquisition_sample_disposals d WHERE d.sample_id=s.id) AS discarded
    FROM acquisition_samples s JOIN acquisition_tasks t ON t.id=s.task_id
    LEFT JOIN acquisition_sample_numbers n ON n.sample_id=s.id
    LEFT JOIN acquisition_sample_list l ON l.sample_id=s.id
"""

# A direct ID must pass the same checks as the picker. Retain the reason so a
# stale selection can report a more useful error than "sample not found".
_ANALYSIS_INPUTS = f"""
    SELECT *, CASE
        WHEN discarded OR discarded_at IS NOT NULL THEN 'discarded'
        WHEN preheat THEN 'preheat'
        WHEN single_of_multiple THEN 'incomplete_turn'
        WHEN task_kind != 'sample' THEN 'conversion_required'
        WHEN NOT completed_and_finalized THEN 'not_finalized'
        WHEN method_version_id IS NULL THEN 'missing_method'
    END AS analysis_blocker
    FROM ({_ANALYSIS_SAMPLE_SELECT})
"""


class AcquisitionRepository:
    def __init__(self, database: Database):
        self.database = database
        self.sample_queues = SampleQueueService(database, name_locked=self.queue_name_locked)

    @staticmethod
    def queue_name_locked(connection: sqlite3.Connection, item_id: int) -> bool:
        return connection.execute(
            "SELECT 1 FROM acquisition_tasks WHERE queue_item_id=? AND discarded_at IS NULL "
            "AND status NOT IN ('draft', 'stopped', 'failed') LIMIT 1", (item_id,)
        ).fetchone() is not None

    @staticmethod
    def require_queue_available(db, queue_item_id: int | None, task_id: int | None = None) -> None:
        if queue_item_id is None:
            return
        pending = db.execute(
            "SELECT id,name FROM acquisition_tasks WHERE queue_item_id=? AND id IS NOT ? "
            "AND discarded_at IS NULL AND status NOT IN ('draft','stopped','failed','completed') "
            "ORDER BY id LIMIT 1", (queue_item_id, task_id)).fetchone()
        if pending:
            raise AcquisitionError(
                'queue_item_in_progress',
                f"该样号正在任务 #{pending['id']}「{pending['name']}」中摄谱，请打开原任务续测，或结束原任务后重测。",
                details={'task_id': pending['id']}, status_code=409)

    def check_queue_sample(self, task, db: sqlite3.Connection | None = None) -> None:
        if task['queue_item_id'] is None:
            return
        if db is None:
            with self.database.read() as connection:
                return self.check_queue_sample(task, connection)
        self.require_queue_available(db, task['queue_item_id'], task['id'])
        item = self.sample_queues.get_item(task['queue_id'], task['queue_item_id'], connection=db)
        if item['spectrum_hash']:
            raise AcquisitionError('queue_item_already_acquired', '队列项已经完成采集，不能重复激发', status_code=409)
        if ((item['post_name'] or item['pre_name'] or '') != task['sample_name']
                or item['repeats'] != task['repeat_count']):
            raise AcquisitionError('queue_selection_changed', '样号或重复次数已变化，请核对待测样品后再摄谱', status_code=409)

    @staticmethod
    def _profile_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        result = dict(row)
        result["ccd_indices"] = [int(value) for value in json.loads(result.pop("ccd_indices_json") or "[]")]
        result["mirror"] = bool(result.get("mirror"))
        result["enabled"] = bool(result.get("enabled", True))
        return result

    def _context(
        self, task_id: int, db: sqlite3.Connection | None = None
    ) -> tuple[sqlite3.Row, sqlite3.Row, sqlite3.Row | dict]:
        if db is None:
            with self.database.read() as connection:
                return self._context(task_id, connection)
        task = db.execute("SELECT * FROM acquisition_tasks WHERE id=?", (task_id,)).fetchone()
        if task is None:
            raise AcquisitionError(
                "acquisition_task_not_found", "采集任务不存在", details={"task_id": task_id}, status_code=404
            )
        layout = OpticalCatalog(db).layout(task["ccd_layout_id"])
        profile = DeviceProfiles(db).for_task(task["device_profile_id"], json.loads(task["excitation_condition_json"] or "{}"))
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
        result["sample_hidden"] = bool(result.get("sample_hidden"))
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
        self, task_id: int, db: sqlite3.Connection | None = None, *, include_points: bool = False, order=None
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
        captured = result["excitation_condition"].pop("_capture_profile", None) is not None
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
            "ccd_indices": OpticalCatalog.indices(layout),
        }
        if config and config['multiple']:
            count = len(config['plan'])
            partial = 0 if task['status'] in {'between_repeats', 'completed'} else runtime['completed_turns'] + (
                task['burn_frames_captured'] + task['dark_frames_captured']) / max(1, task['burn_frame_count'] + task['dark_frame_count'])
            result['progress'] = round(min(100, 100 * (task['completed_repeats'] * count + partial)
                / max(1, task['repeat_count'] * count)), 2)
        result["profile"] = DeviceProfiles.task_summary(profile, result, captured=captured, include_mirror=True)
        samples = [
            self._sample_dict(row, db)
            for row in db.execute(
                "SELECT s.*, l.hidden_at IS NOT NULL AS sample_hidden FROM acquisition_samples s "
                "LEFT JOIN acquisition_sample_list l ON l.sample_id=s.id WHERE s.task_id=? ORDER BY s.repeat_index", (task_id,)
            ).fetchall()
        ]
        if samples and task['task_kind'] == 'sample':
            if order is None:
                terminal = task['status'] in {'completed', 'between_repeats', 'stopped', 'failed'}
                order = sample_order(db, task['method_version_id']) if terminal and any(s['finalized'] for s in samples) else {}
            for sample in samples:
                sample['sample_order'] = order.get(sample['id'])
                sample['sample_session_id'] = result['excitation_condition'].get('sample_session_id')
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
            from .compensation import sample_compensations
            notices = sample_compensations(db, [s['id'] for s in samples if s['finalized']])
            for sample in samples:
                if sample['id'] in notices:
                    sample['compensation_notice'] = notices[sample['id']]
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

    def get_task(self, task_id: int, *, include_points: bool = False) -> dict[str, Any]:
        # Keep this lookup off the per-frame _task_dict path.
        with self.database.read() as db:
            db.execute('BEGIN')
            task = self._task_dict(task_id, db, include_points=include_points)
            if task['queue_id'] is not None:
                summary = queue_summaries(db, {task['queue_id']}).get(task['queue_id'])
                if summary and task_id in summary.task_ids:
                    task['queue_progress'] = summary.progress
            return task

    def list_tasks(self, limit: int = 50, *, task_kind: str | None = None,
                   include_discarded: bool = True, offset: int = 0, search: str | None = None,
                   sample_session_id: str | None = None, queue_id: int | None = None,
                   group_by_queue: bool = False) -> list[dict[str, Any]]:
        if task_kind is not None and task_kind not in _TASK_KINDS:
            raise AcquisitionError("acquisition_task_kind_invalid", "采集类型必须是 evaporation 或 sample")
        filters = ["task_kind=?"] if task_kind is not None else []
        args = [task_kind] if task_kind is not None else []
        if sample_session_id:
            filters.append("t.task_kind='sample' AND json_extract(t.excitation_condition_json, '$.sample_session_id')=?")
            args.append(sample_session_id)
        if queue_id is not None:
            filters.append(f"{FORMAL_QUEUE_TASK} AND t.queue_id=?")
            args.append(queue_id)
        grouped = group_by_queue and queue_id is None and not sample_session_id and task_kind != 'evaporation'
        if grouped:
            filters.append("NOT (t.task_kind='sample' AND t.sample_kind='preheat')")
        if grouped or not include_discarded:
            filters.append(VISIBLE_TASK)
        with self.database.read() as db:
            db.execute('BEGIN')
            if search and search.strip():
                term = search.strip()
                match = """instr(lower(t.name), lower(?)) > 0 OR instr(lower(t.sample_name), lower(?)) > 0
                    OR EXISTS(SELECT 1 FROM acquisition_samples s JOIN acquisition_sample_numbers n ON n.sample_id=s.id
                              WHERE s.task_id=t.id AND instr(lower(n.number_name), lower(?)) > 0)"""
                args.extend([term] * 3)
                if grouped:
                    match += " OR t.queue_id IN (SELECT value FROM json_each(?))"
                    args.append(json.dumps(self.sample_queues.matching_queue_ids(db, term)))
                filters.append(f"({match})")
            clause = " WHERE " + " AND ".join(filters) if filters else ""
            # Group before paging. Unbound samples keep independent rows; a search hit on
            # any member is later expanded against the whole queue, not just this page.
            query = f"SELECT t.id,t.queue_id,t.updated_at FROM acquisition_tasks t{clause}"
            if grouped:
                query = f"""SELECT id,queue_id,updated_at FROM (
                    SELECT t.id,t.queue_id,t.updated_at,
                        ROW_NUMBER() OVER (PARTITION BY COALESCE(t.queue_id,-t.id)
                                           ORDER BY t.updated_at DESC,t.id DESC) AS rank
                    FROM acquisition_tasks t{clause}) WHERE rank=1"""
            rows = db.execute(f"{query} ORDER BY updated_at DESC,id DESC LIMIT ? OFFSET ?",
                              (*args, max(1, min(int(limit), 200)), max(0, int(offset)))).fetchall()
            summaries = queue_summaries(db, {row['queue_id'] for row in rows if row['queue_id'] is not None})
            order = sample_order(db) if rows and task_kind != 'evaporation' else {}
            tasks = []
            for row in rows:
                summary = summaries.get(row['queue_id'])
                task_id = summary.representative_id if grouped and summary else row['id']
                task = self._task_dict(task_id, db, order=order)
                if summary and task_id in summary.task_ids:
                    task['queue_progress'] = summary.progress
                tasks.append(task)
            return tasks

    @staticmethod
    def analysis_sample_options(db: sqlite3.Connection) -> list[dict[str, Any]]:
        order = sample_order(db)
        samples = [
            dict(row, sample_order=order.get(row['id']), sample_hidden=False)
            for row in db.execute(
                f"""SELECT id, sample_name, sample_name_original, number_position, number_group, sample_session_id, completed_at,
                           sample_kind, repeat_index, result_sha256 AS input_sha256,
                           task_id AS acquisition_task_id, task_name AS acquisition_task_name,
                           method_version_id, method_id, method_version
                    FROM ({_ANALYSIS_INPUTS})
                    WHERE analysis_blocker IS NULL
                    ORDER BY completed_at, id"""
            )
        ]
        by_id = {sample['id']: sample for sample in samples}
        return [by_id[i] for i in order if i in by_id]

    @staticmethod
    def analysis_sample_inputs(db: sqlite3.Connection, sample_ids: list[int]) -> dict[int, dict[str, Any]]:
        placeholders = ",".join("?" for _ in sample_ids)
        rows = db.execute(f"SELECT * FROM ({_ANALYSIS_INPUTS}) WHERE id IN ({placeholders})", sample_ids)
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
                for row in DeviceProfiles(db).enabled()
            ]
            layouts = [
                {
                    "id": row["id"],
                    "name": row["name"],
                    "frame_count": row["frame_count"],
                    "ccds_per_frame": row["ccds_per_frame"],
                    "points_per_ccd": row["points_per_ccd"],
                    "ccd_indices": OpticalCatalog.indices(row),
                }
                for row in OpticalCatalog(db).layouts()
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
        from .observations import inherit_positions
        sample_id = int(cursor.lastrowid)
        inherit_positions(db, task, sample_id)
        return sample_id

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
        points_count = OpticalCatalog(db).points_per_ccd(task["ccd_layout_id"])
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
            require_visible(db, [sample_id])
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
            # Only the surviving repeats follow the task's new name.
            visible = ("SELECT id FROM acquisition_samples WHERE task_id=? AND id NOT IN "
                       "(SELECT sample_id FROM acquisition_sample_list WHERE hidden_at IS NOT NULL)")
            db.execute(
                f"UPDATE acquisition_samples SET sample_name=?, updated_at=? WHERE id IN ({visible})",
                (name, utc_now(), task_id)
            )
            # A later explicit whole-task rename supersedes any earlier list assignment.
            db.execute(f"DELETE FROM acquisition_sample_numbers WHERE sample_id IN ({visible})", (task_id,))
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
