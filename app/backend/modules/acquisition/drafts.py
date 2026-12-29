"""Validate and persist acquisition drafts and continuations in one transaction."""

from __future__ import annotations

import sqlite3
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any

from ...db import utc_now
from ..devices import DeviceError, DeviceProfiles, capture_ccds
from ..methods import MethodService, OpticalCatalog
from ..sample_queues import normalize_name
from .monitoring import normalize_monitoring_config
from .monitoring_repository import default_monitoring_state, save_monitoring_state
from .repository import AcquisitionRepository
from .values import (
    AcquisitionError,
    _SAMPLE_KINDS,
    _STORAGE_MODES,
    _TASK_KINDS,
    _finite,
    _json,
    _sample_kind,
)


@dataclass(frozen=True)
class _Sample:
    task_kind: str
    sample_name: str
    sample_kind: str
    naming_mode: str
    storage_mode: str
    repeat_count: int
    queue_id: int | None
    queue_item_id: int | None
    name_length: int | None


@dataclass(frozen=True)
class _Exposure:
    burn_count: int
    dark_count: int
    storage_mode: str
    by_ccd: dict[str, Any]
    turn_config: dict[str, Any] | None


class AcquisitionDrafts:
    def __init__(self, repository: AcquisitionRepository):
        self.repository = repository
        self.database = repository.database

    @staticmethod
    def check_session_number(db, name, confirmed_existing_task_id=None):
        existing = db.execute("SELECT id FROM acquisition_tasks WHERE task_kind='sample' AND sample_kind!='preheat' "
            'AND discarded_at IS NULL AND name=? COLLATE NOCASE ORDER BY id DESC LIMIT 1', (name,)).fetchone()
        if existing and existing['id'] != confirmed_existing_task_id:
            raise AcquisitionError('sample_session_number_exists', '该摄谱编号已存在，请确认是否创建独立任务',
                details={'task_id': existing['id'], 'field': 'name'}, status_code=409)

    def _select_sample(self, payload, retest_source_task_id, previous_band_task_id) -> _Sample:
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
            queue_item = self.repository.sample_queues.get_item(int(queue_id), int(queue_item_id))
            if queue_item["spectrum_hash"]:
                raise AcquisitionError("queue_item_already_acquired", "队列项已经完成采集", status_code=409)
            if not self.repository.sample_queues.pending(queue_item):
                raise AcquisitionError("queue_item_skipped", "0 次的样号已跳过，请在预录样号中修改重复次数", status_code=409)
        sample_name = str(payload.get("sample_name", "")).strip()
        name_length = payload.get("name_length")
        if queue_id is not None:
            name_length = self.repository.sample_queues.get(int(queue_id))["name_length"]
        if name_length is not None:
            sample_name, _ = normalize_name(sample_name, int(name_length))
        naming_mode = str(payload.get("naming_mode", "temporary"))
        # 绑定队列时样号、重复次数和样品类型取队列数据；蒸发任务固定为单次全时保存。
        if queue_item is not None:
            sample_name = str(queue_item["post_name"] or queue_item["pre_name"] or "")
            naming_mode = "pre_recorded" if sample_name else "post"
            repeat_count = int(queue_item["repeats"])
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
            elif (sample_kind == 'test' and not payload.get('management_sample')
                  and _sample_kind(sample_name) == 'standard'):
                sample_kind = 'standard'
        return _Sample(task_kind, sample_name, sample_kind, naming_mode, storage_mode, repeat_count,
                       queue_id, queue_item_id, name_length)

    def _bind_method(self, db, payload, task_kind, source_task, capture_turn):
        snapshot = None
        # 样品沿用方法激发条件；蒸发只沿用方法布局（旧 DoAcqCdtCmt/DoAcqEdtWdt）。
        method_id = payload.get('method_id')
        method_version = payload.get('method_version')
        if method_id is not None:
            snapshot = MethodService(self.database).bind_snapshots(db).published_revision(
                int(method_id), int(method_version) if method_version is not None else None
            )
            if snapshot is None:
                raise AcquisitionError('method_revision_not_found', '未找到已发布方法修订', status_code=404)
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
        return payload, snapshot

    def _device_selection(self, db, payload):
        profile_id = int(payload.get("device_profile_id", 1))
        profile = DeviceProfiles(db).by_id(profile_id, enabled_only=True)
        if profile is None:
            raise AcquisitionError("device_profile_not_found", "设备档案不存在", status_code=404)
        layout_key = payload.get("ccd_layout_id", "default")
        layout = OpticalCatalog(db).capture_layout(layout_key)
        if layout is None:
            raise AcquisitionError("ccd_layout_not_found", "CCD 布局不存在", status_code=404)
        try:
            selected = capture_ccds(profile, OpticalCatalog.indices(layout), payload.get("ccd_indices"))
        except DeviceError as exc:
            raise AcquisitionError(exc.code, exc.message, details=exc.details, status_code=exc.status_code) from exc
        if int(profile["points_per_ccd"]) != int(layout["points_per_ccd"]):
            raise AcquisitionError("ccd_layout_profile_mismatch", "设备档案与 CCD 布局点数不一致", status_code=409)
        return profile, layout, selected

    @staticmethod
    def _method_sample(payload, sample, snapshot, retest_source_task_id):
        sample_kind, repeat_count = sample.sample_kind, sample.repeat_count
        if snapshot is None:
            return sample_kind, repeat_count
        if (sample.task_kind == 'sample' and sample_kind != 'preheat'
                and not sample.queue_item_id and payload.get('repeat_count') is None):
            if payload.get('management_sample') or sample.sample_name.upper().startswith('D'):
                key = 'control_repeats'
            elif sample_kind == 'standard' or sample.sample_name.upper().startswith('S'):
                key = 'standard_repeats'
            else:
                key = 'sample_repeats'
            repeat_count = int(snapshot.payload.get('conditions', {}).get(key, 1))
        from ..spectral_lines import method_standard_names
        if (retest_source_task_id is None and sample_kind in {"test", "normal"}
                and not payload.get("management_sample")
                and sample.sample_name.strip().casefold() in method_standard_names(snapshot.payload.get("lines", []))):
            sample_kind = "standard"
        return sample_kind, repeat_count

    def _exposure(self, db, payload, sample, snapshot, source_task, profile, layout, selected) -> _Exposure:
        task_kind, sample_kind, storage_mode = sample.task_kind, sample.sample_kind, sample.storage_mode
        method_version_id = snapshot.version_id if snapshot else None
        conditions = snapshot.payload.get('conditions', {}) if snapshot else {}
        burn_count = int(payload.get("burn_frame_count", payload.get("frame_count", 3)))
        dark_count = int(payload.get("dark_frame_count", 1))
        exposure_by_ccd = {}
        turn_config = None
        method_intervals = task_kind == 'sample' and source_task is None and bool(conditions.get('angle_exposures'))
        if method_intervals:
            if task_kind != 'sample' or method_version_id is None:
                raise AcquisitionError('acquisition_method_required', '按方法区间摄谱必须绑定已发布方法')
            methods = MethodService(self.database)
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
            from ..devices import prepare_motor_turn
            try:
                prepare_motor_turn(self.database, profile, [turn['angle_deg'] for turn in turn_config['plan']], preflight=False)
            except DeviceError as exc:
                raise AcquisitionError(exc.code, exc.message, details=exc.details, status_code=exc.status_code) from exc
        return _Exposure(burn_count, dark_count, storage_mode, exposure_by_ccd, turn_config)

    @staticmethod
    def _timing(payload, conditions):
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
        return countdown, pre, period, burn_cycle, dark_cycle

    def _excitation(self, db, payload, sample, snapshot, source_task, capture_turn, turn_config, layout, selected):
        excitation = dict(payload.get("excitation_conditions") or {})
        excitation.pop('_capture_profile', None)
        excitation.pop('capture_turn', None)
        if capture_turn:
            excitation['capture_turn'] = capture_turn
        excitation.pop('monitoring', None)
        if sample.task_kind == "sample" and sample.sample_kind != "preheat" and source_task is None:
            from ..methods import fixed_monitoring
            monitoring_cfg = normalize_monitoring_config(payload)
            if turn_config:
                monitored = any(turn['monitoring']['monitored'] for turn in turn_config['plan'])
            else:
                binding = (fixed_monitoring(MethodService(self.database), db, snapshot, layout['id'], selected)
                           if snapshot is not None else {'monitored': False})
                monitoring_cfg['binding'] = binding
                monitored = binding['monitored']
            monitoring_cfg['handle_faults'] = monitoring_cfg['anomaly_policy'] != 'warn' or monitoring_cfg['retry_limit'] > 0
            monitoring_cfg['isolated'] = monitored or monitoring_cfg['handle_faults']
            excitation["monitoring"] = monitoring_cfg
        return excitation

    def create_task(self, payload: dict[str, Any], actor_user_id: int | None = None, *,
                    source_task: dict[str, Any] | None = None, connection: sqlite3.Connection | None = None,
                    capture_turn: dict[str, Any] | None = None, check_session_number: bool = False,
                    confirmed_existing_task_id: int | None = None, retest_source_task_id: int | None = None,
                    previous_band_task_id: int | None = None) -> dict[str, Any]:
        sample = self._select_sample(payload, retest_source_task_id, previous_band_task_id)
        task_kind = sample.task_kind
        task_name = (
            str(payload.get("name", "S13 样品采集" if task_kind == "sample" else "S13 蒸发采集")).strip() or "S13 采集"
        )
        # 进入写事务后核对设备和 CCD 布局；通信由设备适配器负责。
        with (self.database.write() if connection is None else nullcontext(connection)) as db:
            if check_session_number:
                if not db.in_transaction:
                    db.execute('BEGIN IMMEDIATE')
                self.check_session_number(db, task_name, confirmed_existing_task_id)
            self.repository.require_queue_available(db, sample.queue_item_id)
            payload, snapshot = self._bind_method(db, payload, task_kind, source_task, capture_turn)
            profile, layout, selected = self._device_selection(db, payload)
            sample_kind, repeat_count = self._method_sample(payload, sample, snapshot, retest_source_task_id)
            exposure = self._exposure(db, payload, sample, snapshot, source_task, profile, layout, selected)
            if not 1 <= repeat_count <= 10:
                raise AcquisitionError('repeat_invalid', '方法默认重复次数必须在 1 到 10 之间')
            conditions = snapshot.payload.get('conditions', {}) if snapshot else {}
            countdown, pre, period, burn_cycle, dark_cycle = self._timing(payload, conditions)
            now = utc_now()
            turn_config = exposure.turn_config
            excitation = self._excitation(db, payload, sample, snapshot, source_task, capture_turn,
                                          turn_config, layout, selected)
            evaporation = dict(payload.get("evaporation_conditions") or {})
            simulator = {
                "sample": str(payload.get("simulator_sample", "280-288.acq")),
                "seed": int(payload.get("seed", 0)),
                "fault_frame": payload.get("fault_frame"),
                'exposure_by_ccd': exposure.by_ccd,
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
                    "VALUES (:task_kind, :name, 'draft', :profile_id, :layout_id, :version_id, :method_id, :version,"
                    " :queue_id, :item_id, :sample_name, :sample_kind, :naming, :storage, :repeats, :burns, :darks,"
                    " :countdown, :countdown, :pre, :period, :burn_cycle, :dark_cycle, :ccds, :excitation,"
                    " :evaporation, :simulator, :actor, :now, :now)"
                ),
                {
                    "task_kind": task_kind, "name": task_name, "profile_id": profile["id"], "layout_id": layout["id"],
                    "version_id": snapshot.version_id if snapshot else None, "method_id": payload.get("method_id"),
                    "version": snapshot.version if snapshot else payload.get("method_version"),
                    "queue_id": sample.queue_id, "item_id": sample.queue_item_id, "sample_name": sample.sample_name,
                    "sample_kind": sample_kind, "naming": sample.naming_mode, "storage": exposure.storage_mode,
                    "repeats": repeat_count, "burns": exposure.burn_count, "darks": exposure.dark_count,
                    "countdown": countdown, "pre": pre, "period": period, "burn_cycle": burn_cycle,
                    "dark_cycle": dark_cycle, "ccds": _json(selected), "excitation": _json(excitation),
                    "evaporation": _json(evaporation), "simulator": _json(simulator), "actor": actor_user_id, "now": now,
                },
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
            if sample.name_length is not None:
                db.execute("INSERT INTO acquisition_task_options VALUES (?,?)", (task_id, int(sample.name_length)))
            self.repository._message(
                db,
                task_id,
                "info",
                "task.created",
                "采集任务已创建",
                {"task_kind": task_kind, "sample_kind": sample_kind},
            )
            self.repository._audit(
                db,
                actor_user_id,
                "acquisition.task.create",
                task_id,
                {
                    "task_kind": task_kind,
                    "queue_item_id": sample.queue_item_id,
                    "repeat_count": repeat_count,
                    "storage_mode": exposure.storage_mode,
                    **({'sample_session_id': excitation['sample_session_id'], 'naming_mode': sample.naming_mode}
                       if excitation.get('sample_session_id') else {}),
                    **({'confirmed_existing_task_id': confirmed_existing_task_id} if confirmed_existing_task_id else {}),
                    **({'retest_source_task_id': retest_source_task_id} if retest_source_task_id else {}),
                    **({'previous_band_task_id': previous_band_task_id} if previous_band_task_id else {}),
                },
            )
        return self.repository._task_dict(task_id, connection)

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
        item = self.repository.sample_queues.get_item(selection['queue_id'], selection['queue_item_id'])
        if (item['spectrum_hash'] or item['repeats'] != selection['repeat_count']
                or (item['post_name'] or item['pre_name'] or '') != selection['sample_name']):
            raise AcquisitionError('queue_selection_changed', '样号或重复次数已变化，请核对待测样品后再摄谱', status_code=409)
        self.repository.require_queue_available(db, item['id'])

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
            "SELECT id, status, queue_id FROM acquisition_tasks WHERE id>=? AND task_kind='sample' AND discarded_at IS NULL "
            "AND sample_kind!='preheat' AND json_extract(excitation_condition_json, '$.sample_session_id')=? "
            "AND (NOT EXISTS(SELECT 1 FROM acquisition_samples s WHERE s.task_id=acquisition_tasks.id) OR "
            "EXISTS(SELECT 1 FROM acquisition_samples s WHERE s.task_id=acquisition_tasks.id "
            "AND NOT EXISTS(SELECT 1 FROM acquisition_sample_disposals d WHERE d.sample_id=s.id))) "
            "ORDER BY id LIMIT 3", (after_id, session_id)).fetchall()
        successor = rows[1] if len(rows) == 2 else None
        if (after_id < source['id'] or not rows or rows[0]['id'] != after_id or len(rows) > 2
                or successor and (successor['status'] != 'draft' or successor['queue_id'] is not None)):
            raise AcquisitionError('unnamed_sample_advanced', '本批已切换样品，请刷新后核对当前任务', status_code=409)
        selection = {'sample_name': '', 'naming_mode': 'post', 'repeat_count': 1,
                     'queue_id': None, 'queue_item_id': None, 'name_length': source['name_length']}
        return self._prepare_next_sample(db, source, selection, successor, actor)

    def _prepare_next_sample(self, db, source, selection, existing, actor):
        from .turns import context
        if existing:
            draft = self.repository._task_dict(existing['id'], db)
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
        source = self.repository._task_dict(source_id, db)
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
