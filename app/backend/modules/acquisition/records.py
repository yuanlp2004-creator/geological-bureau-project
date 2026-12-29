"""Read task frames, selected attempts and finalized spectra, and mark exposure intervals."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import nullcontext
from typing import Any

from ...db import utc_now
from ..methods import OpticalCatalog
from .codec import _pack_float32, _unpack_float32, _unpack_uint16, average_points
from .compensation import compensation_notices, describe_frame
from .monitoring import DEFAULT_MONITORING_THRESHOLDS, evaluate_ccd_window
from .monitoring_repository import attempt_key, get_monitoring_state, monitoring_config
from .repository import AcquisitionRepository
from .samples import SampleQueries
from .values import AcquisitionError


def _exposure_counts(db, sample, sample_id, ccd, turn_index, interval, width):
    """Mean ADC counts over the same frame numbers as the measured line, for finalized attempts only."""
    from .turns import context

    plan, _ = context(db, sample['task_id'])
    multiple = plan and plan['multiple']
    if multiple:
        if turn_index is None:
            return None
        exposure = plan['plan'][turn_index]
    else:
        exposure = json.loads(sample['simulator_json'] or '{}').get('exposure_by_ccd', {}).get(str(ccd), {})
    start, end = interval or (exposure.get('start_frame', 1), exposure.get('end_frame', sample['burn_frame_count']))
    if not 1 <= start <= end:
        return None
    if multiple:
        rows = db.execute(
            "SELECT frame_index, points_blob, points_sha256 FROM acquisition_turn_frames "
            "WHERE task_id=? AND repeat_index=? AND turn_index=? AND ccd_index=? AND accepted=1 "
            "AND damaged=0 AND phase='burn' AND frame_index BETWEEN ? AND ? ORDER BY frame_index",
            (sample['task_id'], sample['repeat_index'], turn_index, ccd, start - 1, end - 1),
        )
    else:
        # Finalization promotes only the winning attempt to acquisition_frames.
        rows = db.execute(
            "SELECT frame_index, points_blob, points_sha256 FROM acquisition_frames "
            "WHERE sample_id=? AND ccd_index=? AND damaged=0 AND phase='burn' "
            "AND frame_index BETWEEN ? AND ? ORDER BY frame_index", (sample_id, ccd, start - 1, end - 1),
        )
    total = [0] * width
    count = 0
    for row in rows:
        blob = row['points_blob'] or b''
        if (row['frame_index'] != start - 1 + count or len(blob) != width * 2
                or hashlib.sha256(blob).hexdigest() != row['points_sha256']):
            return None
        total = [a + b for a, b in zip(total, _unpack_uint16(blob, width), strict=True)]
        count += 1
    return [point / count for point in total] if count == end - start + 1 else None


class CaptureRecords:
    def __init__(self, repository: AcquisitionRepository):
        self.repository = repository
        self.database = repository.database

    @staticmethod
    def spectral_quality(
        db, sample_id, *, values, ccd_index, line_type, expected_position, scan_width_points,
        interval=None, turn_index=None,
    ):
        """Review a measured reference/positioning line without changing the exposure or result."""
        if line_type not in {'baseline', 'positioning'} or not values:
            return None
        sample = db.execute(
            'SELECT s.task_id, s.repeat_index, t.excitation_condition_json, t.simulator_json, t.burn_frame_count '
            'FROM acquisition_samples s JOIN acquisition_tasks t ON t.id=s.task_id '
            'WHERE s.id=? AND s.finalized=1', (sample_id,),
        ).fetchone()
        if sample is None:
            return None
        settings = monitoring_config(sample)
        line = {'ccd_index': ccd_index, 'point_index': expected_position, 'scan_width_points': scan_width_points}
        # The configured intensity limits are ADC counts. An imported mean may
        # already have been dark-subtracted and normalized by exposure time.
        counts = _exposure_counts(db, sample, sample_id, ccd_index, turn_index, interval, len(values))
        observation = evaluate_ccd_window(
            counts if counts is not None else values, ccd_index, {'monitored': True, line_type: line},
            DEFAULT_MONITORING_THRESHOLDS | (settings.get('thresholds') or {}),
            radius_override=settings.get('search_radius_points'), adc_counts=counts is not None,
        )
        if not observation['detected']:
            return None
        if counts is None:
            observation.update(baseline_intensity=None, raw_peak_value=None)
        return observation

    def measurement_frames(self, db, task_id, repeat_index, turn_index, *, allow_paused=False, **filters):
        """Read provisional frames exclusively for measurement observation in the caller's snapshot."""
        from . import turns

        task, _, _ = self.repository._context(task_id, db)
        sample = db.execute('SELECT status,finalized FROM acquisition_samples WHERE task_id=? AND repeat_index=?',
                            (task_id, repeat_index)).fetchone()
        if sample is None:
            return [], False
        config, runtime = turns.context(db, task_id)
        multiple = bool(config and config['multiple'])
        if not sample['finalized'] and sample['status'] == 'collecting' and task['task_kind'] == 'sample':
            if get_monitoring_state(db, task_id).get('pending_gap_id') and (
                    not multiple or turn_index == runtime['turn_index']):
                # The absent slot must not shift all subsequent frame positions in a live interval.
                return [], False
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
            task, _, _ = self.repository._context(task_id, db)
            from .turns import frames
            turn_frames = frames(db, task_id, repeat_index, phase, ccd_index, include_points,
                                 turn_index=turn_index, frame_index=frame_index,
                                 published_task=None if evidence else task)
            if turn_frames is not None:
                for item in turn_frames:
                    describe_frame(item, evidence=evidence)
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
                describe_frame(item, evidence=evidence)
                result.append(item)
            return result

    def analysis(self, task_id: int, repeat_index: int | None = None) -> dict[str, Any]:
        self.repository._context(task_id)
        with self.database.read() as db:
            task = db.execute("SELECT * FROM acquisition_tasks WHERE id=?", (task_id,)).fetchone()
            repeat = int(task["current_repeat_index"] if repeat_index is None else repeat_index)
            points_count = OpticalCatalog(db).points_per_ccd(task["ccd_layout_id"])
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
            self.repository._message(
                db,
                task_id,
                "info",
                "interval.mark",
                "蒸发区间已标记",
                {"repeat_index": repeat, "label": label, "start": start, "end": end},
            )
            self.repository._audit(
                db,
                actor_user_id,
                "acquisition.interval.mark",
                task_id,
                {"repeat_index": repeat, "label": label, "start": start, "end": end},
            )
        return self.analysis(task_id, repeat)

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
                task, _, _ = self.repository._context(sample['task_id'], db)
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
        from .sample_list import SLOT_TIME_SQL
        session_filter = """ AND t.task_kind='sample' AND t.discarded_at IS NULL
            AND json_extract(t.excitation_condition_json, '$.sample_session_id')=:sample_session_id""" if sample_session else ''
        return f"""SELECT s.id, s.task_id, s.queue_item_id, s.repeat_index, s.result_sha256, s.completed_at, s.storage_mode,
            CASE WHEN n.sample_id IS NULL THEN s.sample_name ELSE n.number_name END AS sample_name,
            s.sample_name AS capture_name, s.sample_name_original, n.number_position, n.number_group,
            {SLOT_TIME_SQL} AS sort_time,slot.id AS sort_slot,
            t.name AS task_name, t.task_kind, t.method_id, t.method_version,
            {SampleQueries.FILE_GROUP_SQL} AS sample_file_group,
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
            LEFT JOIN acquisition_sample_numbers n ON n.sample_id=s.id
            LEFT JOIN acquisition_sample_list active ON active.sample_id=s.id
            JOIN acquisition_samples slot ON slot.id=coalesce(active.sort_slot,s.id)
            JOIN acquisition_tasks source ON source.id=slot.task_id
            JOIN ({OpticalCatalog.LAYOUT_SIZES_SQL}) l ON l.id=t.ccd_layout_id
            WHERE s.finalized=1 AND s.status='completed' AND active.hidden_at IS NULL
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
            notices = compensation_notices(db, sample['task_id'], sample['repeat_index'])
            if notices:
                sample['compensation_notice'] = '。'.join(notices)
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
            task, _, _ = self.repository._context(task_id, db)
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

    @staticmethod
    def interval_band(connection, sample_id: int, ccd_index: int, interval: tuple[int, int] | None = None, *, turn_index: int | None = None,
                      allow_single_frame: bool = False):
        """Detached, hash-checked acquisition values in the caller's transaction."""
        from .turns import interval_band
        turn_band = interval_band(connection, sample_id, ccd_index, interval, turn_index)
        if turn_band is not None:
            return turn_band
        row = connection.execute(
            'SELECT b.*, t.burn_cycle_seconds,t.dark_cycle_seconds FROM acquisition_sample_bands b '
            'JOIN acquisition_samples s ON s.id=b.sample_id JOIN acquisition_tasks t ON t.id=s.task_id '
            'WHERE b.sample_id=? AND b.ccd_index=?', (sample_id, ccd_index),
        ).fetchone()
        if row is None:
            if interval is not None:
                task = connection.execute('SELECT t.* FROM acquisition_tasks t JOIN acquisition_samples s ON s.task_id=t.id WHERE s.id=?', (sample_id,)).fetchone()
                frames = connection.execute('SELECT * FROM acquisition_frames WHERE sample_id=? AND ccd_index=? AND damaged=0 ORDER BY frame_index', (sample_id, ccd_index)).fetchall()
                if task and frames:
                    for frame in frames:
                        blob = bytes(frame['points_blob'] or b'')
                        if len(blob) != int(frame['points_count']) * 2 or hashlib.sha256(blob).hexdigest() != frame['points_sha256']:
                            raise AcquisitionError('analysis_band_integrity_failed', '采集中分时帧校验失败')
                    start, end = interval
                    burn = [bytes(frame['points_blob']) for frame in frames if frame['phase'] == 'burn' and start - 1 <= frame['frame_index'] < end]
                    dark = [bytes(frame['points_blob']) for frame in frames if frame['phase'] == 'dark']
                    if len(burn) == end - start + 1:
                        count = int(frames[0]['points_count'])
                        blob = average_points(burn, dark, count, burn_cycle_seconds=task['burn_cycle_seconds'], dark_cycle_seconds=task['dark_cycle_seconds'])
                        return {'points': _unpack_float32(blob, count), 'interval': interval, 'provisional': True}
                raise AcquisitionError('analysis_interval_waiting', '等待谱线曝光区间的完整燃烧帧')
            raise AcquisitionError('analysis_band_missing', '谱线对应的 CCD 谱带不存在')
        count = int(row['points_count'])
        mean = bytes(row['mean_blob'])
        if len(mean) != count * 4 or hashlib.sha256(mean).hexdigest() != row['mean_sha256']:
            raise AcquisitionError('analysis_band_integrity_failed', '谱带形状或 SHA-256 校验失败')
        if interval is not None:
            burn = bytes(row['burn_frames_blob'] or b'')
            dark = bytes(row['dark_frames_blob'] or b'')
            for blob, frames, digest in ((burn, row['burn_frame_count'], row['burn_sha256']),
                                         (dark, row['dark_frame_count'], row['dark_sha256'])):
                if len(blob) != int(frames) * count * 2 or (blob and hashlib.sha256(blob).hexdigest() != digest):
                    raise AcquisitionError('analysis_interval_frames_missing', '谱线区间需要完整且通过哈希检查的分时帧')
            start, end = interval
            minimum_end = start if allow_single_frame else start + 1
            frames = connection.execute('SELECT * FROM acquisition_frames WHERE sample_id=? AND ccd_index=? AND damaged=0 ORDER BY frame_index', (sample_id, ccd_index)).fetchall()
            if frames:
                for frame in frames:
                    blob = bytes(frame['points_blob'] or b'')
                    if len(blob) != count * 2 or hashlib.sha256(blob).hexdigest() != frame['points_sha256']:
                        raise AcquisitionError('analysis_band_integrity_failed', '分时帧校验失败')
                burns = [bytes(frame['points_blob']) for frame in frames if frame['phase'] == 'burn' and start - 1 <= frame['frame_index'] < end]
                darks = [bytes(frame['points_blob']) for frame in frames if frame['phase'] == 'dark']
                if not (1 <= start and minimum_end <= end) or len(burns) != end - start + 1:
                    raise AcquisitionError('analysis_interval_invalid', '谱线曝光段超出实际完整帧范围')
                mean = average_points(burns, darks, count, burn_cycle_seconds=row['burn_cycle_seconds'], dark_cycle_seconds=row['dark_cycle_seconds'])
                return {'points': _unpack_float32(mean, count), 'mean_sha256': row['mean_sha256'], 'interval': interval}
            if not (1 <= start and minimum_end <= end <= int(row['burn_frame_count'])):
                raise AcquisitionError('analysis_interval_invalid', '谱线曝光段超出实际燃烧帧范围')
            mean = average_points([burn[i * count * 2:(i + 1) * count * 2] for i in range(start - 1, end)],
                [dark[i * count * 2:(i + 1) * count * 2] for i in range(int(row['dark_frame_count']))], count,
                burn_cycle_seconds=row['burn_cycle_seconds'], dark_cycle_seconds=row['dark_cycle_seconds'])
        return {'points': _unpack_float32(mean, count), 'mean_sha256': row['mean_sha256'], 'interval': interval}
