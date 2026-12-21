"""Create and copy dispersion tasks within the caller's transaction, without starting a device."""

from __future__ import annotations

import sqlite3
from typing import Any
from uuid import uuid4

from ...db import utc_now
from ...services import AppService
from ..devices import DeviceError, capture_ccds
from ..methods import MethodService, OpticalCatalog
from .calibration import CalibrationService
from .repository import DispersionRepository
from .values import DispersionError, _finite, _json


def _conditions(payload, retest_source, next_band_name, capture_turn) -> dict:
    # Keep the original input defaults alongside the validated effective values in the task columns.
    inputs = retest_source['condition'] if retest_source else payload
    condition = {
        key: inputs.get(key)
        for key in (
            "sample",
            "seed",
            "frame_count",
            "dark_frame_count",
            "pre_excitation_seconds",
            "sampling_period_seconds",
            "residual_limit_points",
        )
    }
    if next_band_name is not None:
        condition['band_name'] = next_band_name
    elif retest_source and ('band_name' in inputs or capture_turn and capture_turn['multiple']):
        # An unstarted angle has an empty name. Do not treat it as a group-wide override.
        condition['band_name'] = inputs.get('band_name', '')
    if payload.get("preheat"):
        condition.update(preheat=True, preheat_source_task_id=payload["preheat_source_task_id"])
    if capture_turn:
        condition['capture_turn'] = capture_turn
        condition['reference_coefficients'] = capture_turn['reference_coefficients']
    if retest_source and 'original_layout_id' in inputs:
        condition['original_layout_id'] = inputs['original_layout_id']
        condition['reference_coefficients'] = inputs['reference_coefficients']
    return condition


class DispersionDrafts:
    def __init__(self, repository: DispersionRepository, calibrations: CalibrationService):
        self.repository = repository
        self.calibrations = calibrations

    def insert(
        self, db: sqlite3.Connection, payload: dict[str, Any], actor_user_id: int | None, *,
        capture_turn: dict | None, retest_source: dict | None, next_band_name: str | None,
    ) -> dict[str, Any]:
        layout = self.repository._resolve_layout(db, payload.get("ccd_layout_id", "default"))
        profile = self.repository._profile(db, int(payload.get("device_profile_id", 1)))
        frame_count = int(payload.get("frame_count", 3))
        dark_count = int(payload.get("dark_frame_count", 0))
        pre_seconds = _finite(payload.get("pre_excitation_seconds", 3), "pre_excitation_seconds")
        period = _finite(payload.get("sampling_period_seconds", 1), "sampling_period_seconds")
        gap_error = AppService(self.repository.database).get_settings(connection=db)['analysis']['dispersion_allow_gap_error_um']
        residual_limit = _finite(payload.get("residual_limit_points") or gap_error / float(layout['point_width']), "residual_limit_points")
        if frame_count < 1 or frame_count > 255 or dark_count < 0 or dark_count > 20:
            raise DispersionError("dispersion_condition_invalid", "燃烧帧数或暗帧数超出范围")
        if pre_seconds < 0 or pre_seconds > 600 or period <= 0 or period > 60 or residual_limit <= 0:
            raise DispersionError("dispersion_condition_invalid", "采集条件超出范围")
        try:
            selected = capture_ccds(profile, OpticalCatalog.indices(layout), payload.get("ccd_indices"))
        except DeviceError as exc:
            raise DispersionError(exc.code, exc.message, details=exc.details, status_code=exc.status_code) from exc
        method_id = payload.get("method_id")
        method_version = payload.get("method_version")
        if method_id is not None:
            revision = MethodService(self.repository.database).bind_snapshots(db).published_revision(
                int(method_id), int(method_version) if method_version is not None else None
            )
            if revision is None:
                raise DispersionError("method_revision_not_found", "未找到可绑定的已发布方法修订", status_code=404)
            method_version = revision.version
        now = utc_now()
        condition = _conditions(payload, retest_source, next_band_name, capture_turn)
        if 'reference_coefficients' in condition:
            layout = {**dict(layout), 'reference_coefficients': condition['reference_coefficients']}
        cursor = db.execute(
            (
                "INSERT INTO dispersion_tasks(name, status, device_profile_id, ccd_layout_id, "
                "method_id, method_version, frame_count, dark_frame_count, "
                "pre_excitation_seconds, sampling_period_seconds, residual_limit_points, "
                "ccd_indices_json, condition_json, created_by, created_at, updated_at) VALUES "
                "(?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            (
                str(payload.get("name", "S12 色散校准")).strip(),
                profile["id"],
                layout["id"],
                method_id,
                method_version,
                frame_count,
                dark_count,
                pre_seconds,
                period,
                residual_limit,
                _json(selected),
                _json(condition),
                actor_user_id,
                now,
                now,
            ),
        )
        task_id = int(cursor.lastrowid)
        if payload.get("source_record_id") is not None:
            self.repository._import_wdt(db, task_id, layout, int(payload["source_record_id"]), actor_user_id)
        for line in payload.get("lines", []):
            self.calibrations._insert_line(db, task_id, layout, line, now)
        self.repository._audit(
            db,
            actor_user_id,
            "dispersion.task.create",
            task_id,
            {"ccd_layout_id": layout["id"], "frame_count": frame_count, "dark_frame_count": dark_count,
             **({'previous_band_task_id' if next_band_name is not None else 'retest_source_task_id': retest_source['id']}
                if retest_source else {})},
        )
        return self.repository._task_dict(task_id, db)

    def continuation_sources(
        self, db: sqlite3.Connection, task_id: int, *, band_name: str | None,
    ) -> tuple[dict, list[dict]]:
        source = self.repository._task_dict(task_id, db)
        ids = [item['id'] for item in source.get('capture_turns', [])] or [task_id]
        tasks = [source if i == task_id else self.repository._task_dict(i, db) for i in ids]
        if any(task['discarded_at'] for task in tasks):
            raise DispersionError('dispersion_task_discarded', '该色散摄谱任务已删除', status_code=409)
        native = task_id in ids and not any(t['condition'].get('preheat')
                    or t['condition'].get('source_record_id') is not None or t['condition'].get('source_sha256')
                    for t in tasks)
        if band_name is not None:
            if not native or not source.get('capture_turns') or any(t['status'] != 'completed' for t in tasks):
                raise DispersionError('dispersion_next_band_invalid', '请完成本组所有转角后再摄下一条色散谱带', status_code=409)
        elif (not native or not any(t['status'] in {'stopped', 'failed'} for t in tasks)
                or any(t['status'] not in {'draft', 'completed', 'stopped', 'failed'} for t in tasks)):
            raise DispersionError('dispersion_retest_invalid', '仅可重测已停止或失败的正式色散摄谱任务', status_code=409)
        return source, tasks

    def copy_group(
        self, db: sqlite3.Connection, source: dict, tasks: list[dict], actor_user_id: int | None, *,
        band_name: str | None,
    ) -> int:
        shared = ('device_profile_id', 'method_id', 'method_version')
        # 校间距时各角独立生成布局。核对原始设备布局后仍按各角修正后的间距复制。
        layouts = {t['condition'].get('original_layout_id', t['ccd_layout_id']) for t in tasks}
        if len(layouts) != 1 or any(t[key] != source[key] for t in tasks for key in shared):
            raise DispersionError('dispersion_retest_changed', '各转角的设备或方法不一致，请核对后新建任务', status_code=409)
        name = source['name']
        if band_name is None:
            suffix = f"_重测{db.execute('SELECT MAX(id)+1 FROM dispersion_tasks').fetchone()[0]}"
            name = name[:120 - len(suffix)] + suffix
        group = uuid4().hex
        fields = (*shared, 'ccd_layout_id', 'ccd_indices', 'frame_count', 'dark_frame_count', 'pre_excitation_seconds',
                  'sampling_period_seconds', 'residual_limit_points')
        created = []
        for task in tasks:
            turn = task.get('capture_turn')
            if turn:
                turn = {**turn, 'group': group}
                if band_name is not None:
                    turn.setdefault('band_series', task['capture_turn']['group'])
            payload = {key: task[key] for key in fields}
            # A wavelength can be reused, but a measured point belongs only to the old spectrum.
            lines = [{key: line[key] for key in ('element', 'wavelength_nm', 'ccd_index')}
                     for line in task['lines'] if line['wavelength_nm'] > 0]
            draft = self.insert(
                db, {**payload, 'name': name, 'lines': lines}, actor_user_id,
                capture_turn=turn, retest_source=task, next_band_name=band_name,
            )
            expected = {**task['condition'], **({'capture_turn': turn} if turn else {})}
            if band_name is not None:
                expected['band_name'] = band_name
            elif turn and turn['multiple']:
                expected.setdefault('band_name', '')
            if any(draft[key] != task[key] for key in fields) or draft['condition'] != expected:
                raise DispersionError('dispersion_retest_changed', '原色散条件已变化，请核对后新建任务', status_code=409)
            created.append(draft['id'])
        return created[0]
