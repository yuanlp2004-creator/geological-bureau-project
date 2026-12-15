from __future__ import annotations
import hashlib
import json
import sqlite3
import threading
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from functools import partial
from typing import Any, Literal
from uuid import uuid4
from ...db import Database, utc_now
from ..devices import (AcqSimulatorAdapter, SerialAcqAdapter, create_device_adapter, monitor_capture,
                       AcquisitionState as DeviceAcquisitionState, DeviceError, DeviceEvent)
from ..devices.motor_turn import prepare_motor_turn, requires_motor
from ..devices.capture_sequence import CaptureSequence
from ..devices.ownership import CaptureDevice
from ..sample_queues import SampleQueueService
from .execution import (
    AttemptAction,
    StepAction,
    capture_completed,
    countdown_tick,
    frame_received,
    plan_step,
    resolve_attempt,
    serial_countdown_finished,
)
from .monitoring import (
    evaluate_event_monitoring,
    format_anomaly_summary,
)
from .monitoring_repository import (
    attempt_key,
    get_monitoring_state,
    monitoring_config,
    record_decision,
    save_monitoring_state,
)
from .repository import AcquisitionRepository
from .simulation import _seeded_acquisition_event, replay_request
from .values import AcquisitionError, AcquisitionState, _json


@dataclass(frozen=True)
class _FrameRequest:
    phase: Literal["burn", "dark"]
    frame_index: int
    turn_index: int
    ccds: list[int]
    point_count: int
    settings: dict[str, Any]
    binding: dict[str, Any]

    @property
    def isolated(self) -> bool:
        return self.settings.get('isolated', False)

    @property
    def handle_faults(self) -> bool:
        return self.isolated and bool(self.settings.get('handle_faults') or self.binding.get('monitored'))


class AcquisitionService:
    def current_sample_context(self, *, preflight=True, use_queue=True) -> dict[str, Any]:
        from ..methods import MethodService
        from ..devices.service import DeviceService
        method = MethodService(self.database).current()
        if not method['method_id'] or not method['actions']['can_acquire']:
            raise AcquisitionError('current_method_required', '请先打开可用于摄谱的当前方法')
        profile = DeviceService(self.database).current_profile()
        if not profile:
            raise AcquisitionError('current_device_required', '请先在设备参数选择并保存当前设备')
        selection = {}
        if use_queue:
            queue = self.sample_queues.current_queue()
            if not queue:
                raise AcquisitionError('current_sample_queue_required', '请先在预录样号中选择样号表')
            item = next((item for item in queue['items'] if not item['spectrum_hash'] and item['repeats'] > 0), None)
            if not item:
                raise AcquisitionError('sample_queue_exhausted', '当前样号表没有待测样品，请先在预录样号中录入')
            selection = {
                'queue': {'id': queue['id'], 'name': queue['name'], 'name_length': queue['name_length']},
                'item': {'id': item['id'], 'name': item['post_name'] or item['pre_name'], 'repeats': item['repeats']},
            }
        from ..methods import MethodDomainError
        with self.database.read() as db:
            try:
                plan = MethodService(self.database).sample_plan(db, method['referenced_version']['id'])
            except MethodDomainError as exc:
                raise AcquisitionError(exc.code, exc.message, details=exc.details, status_code=exc.status_code) from exc
        position_controlled = requires_motor(self.database, profile, multiple=plan['multiple'])
        angles = [turn['angle_deg'] for turn in plan['plan']]
        if position_controlled and preflight:
            try:
                prepare_motor_turn(self.database, profile, angles)
            except DeviceError as exc:
                raise AcquisitionError(exc.code, exc.message, details=exc.details, status_code=exc.status_code) from exc
        return {'method': {'id': method['method_id'], 'version': method['version'], 'name': method['title']},
                'profile': {'id': profile['id'], 'name': profile['name'], 'transport': profile['transport']},
                'position_controlled': position_controlled,
                **({'position_angles': angles} if not preflight else {}),
                **selection}

    @staticmethod
    def sample_source_metadata(connection, sample_id: int) -> dict[str, Any]:
        """Read the capture or import metadata in the caller's snapshot."""
        row = connection.execute(
            "SELECT t.simulator_json FROM acquisition_samples s JOIN acquisition_tasks t ON t.id=s.task_id WHERE s.id=?",
            (sample_id,),
        ).fetchone()
        return json.loads(row["simulator_json"] or "{}") if row else {}

    @staticmethod
    def analysis_legacy_layouts(connection, sample_ids: list[int]) -> list[dict[str, Any]]:
        if not sample_ids:
            return []
        placeholders = ','.join('?' for _ in sample_ids)
        rows = connection.execute(f"SELECT DISTINCT json_extract(t.simulator_json, '$.source_layout') AS layout "
            f"FROM acquisition_samples s JOIN acquisition_tasks t ON t.id=s.task_id WHERE s.id IN ({placeholders}) "
            "AND json_extract(t.simulator_json, '$.source_format') IN ('cdt', 'cmt')", sample_ids)
        return [json.loads(row['layout']) for row in rows if row['layout']]

    @staticmethod
    def interval_band(connection, sample_id: int, ccd_index: int, interval: tuple[int, int] | None = None, *, turn_index: int | None = None,
                      allow_single_frame: bool = False):
        """Detached, hash-checked acquisition values in the caller's transaction."""
        from .codec import average_points, _unpack_float32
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

    def __init__(self, database: Database, *, exit_gate=None, on_frame_saved=None, on_serial_notice=None,
                 ownership=None, handoff=None):
        self.database = database
        self.sample_queues = SampleQueueService(database)
        self._adapters: dict[int, AcqSimulatorAdapter | SerialAcqAdapter] = {}
        self._task_locks: dict[int, threading.Lock] = {}
        self._task_locks_guard = threading.Lock()
        self.repository = AcquisitionRepository(database)
        self._exit_gate = exit_gate
        self._on_frame_saved = on_frame_saved
        self._on_serial_notice = on_serial_notice
        self._sequence = CaptureSequence(AcquisitionError, exit_gate)
        self._hardware = CaptureDevice("acquisition", ("sample-acquisition", "evaporation-acquisition"),
                                       self._adapters, self._task_locks, ownership, handoff, exit_gate, AcquisitionError)

    @contextmanager
    def _control_scope(self, task_id: int, *, wait_for_terminal_cleanup: bool = False):
        with self._task_locks_guard:
            lock = self._task_locks.setdefault(task_id, threading.Lock())
        acquired = lock.acquire(blocking=False)
        if not acquired and wait_for_terminal_cleanup:
            # The serial monitor can publish a terminal row just before it releases
            # this lock. Only a stop may wait for that final handoff, then recheck
            # shutdown and any stop receipt inside the normal locked path.
            task, _, _ = self.repository._context(task_id)
            if task['status'] in {'completed', 'failed', 'stopped'}:
                acquired = lock.acquire(timeout=0.25)
        if not acquired:
            raise AcquisitionError(
                "acquisition_task_busy", "当前任务正在执行另一项采集操作", details={"task_id": task_id}, status_code=409
            )
        try:
            yield
        finally:
            lock.release()

    def _adapter(self, task_id: int, profile: sqlite3.Row) -> AcqSimulatorAdapter | SerialAcqAdapter:
        adapter = self._adapters.get(task_id)
        if adapter is None:
            notice = partial(self._on_serial_notice, task_id=task_id) if self._on_serial_notice else None
            adapter = create_device_adapter(dict(profile), exit_gate=self._exit_gate, on_serial_notice=notice)
            self._adapters[task_id] = adapter
        if adapter.state == DeviceAcquisitionState.IDLE:
            adapter.connect(self.repository._profile_dict(profile), correlation_id=f"acquisition-{task_id}")
        return adapter

    def active_serial_connections(self) -> list[dict[str, Any]]:
        result = []
        for task_id, adapter in list(self._adapters.items()):
            if isinstance(adapter, SerialAcqAdapter):
                diagnostics = adapter.diagnostics()
                if diagnostics['connected']:
                    result.append({'task_id': task_id, **diagnostics})
        return result

    def _start_adapter(self, task_id: int, task: sqlite3.Row, profile: sqlite3.Row, *,
                       next_repeat=False, continuation=False, band_name=None) -> tuple[AcqSimulatorAdapter | SerialAcqAdapter, Any]:
        self._hardware.starting(task_id)
        from .turns import context
        with self.database.read() as db:
            config, state = context(db, task_id)
            attempt = get_monitoring_state(db, task_id)['attempt']
        turn = json.loads(task['excitation_condition_json'] or '{}').get('capture_turn')
        simulator = json.loads(task["simulator_json"] or "{}")
        try:
            motor_turn = None
            if (config or turn) and requires_motor(self.database, profile, multiple=bool((config or turn)['multiple'])):
                if config:
                    angles = [item['angle_deg'] for item in config['plan']]
                    angle = angles[0 if next_repeat else state['turn_index']]
                    motor_turn = (prepare_motor_turn(self.database, profile, angles, preflight=False), angle)
                else:
                    angle = turn['angle_deg']
                    motor_turn = (prepare_motor_turn(self.database, profile, [angle], preflight=False), angle)
            adapter = self._adapter(task_id, profile)
            if isinstance(adapter, SerialAcqAdapter):
                if abs(float(task["sampling_period_seconds"]) - float(task["burn_cycle_seconds"])) > 1e-8:
                    raise DeviceError("serial_period_mismatch", "真实采集的采样周期须与燃烧周期一致")
                event = adapter.prepare_capture(
                    pre_seconds=float(task["pre_excitation_seconds"]), burn_seconds=float(task["burn_cycle_seconds"]),
                    burn_count=int(task["burn_frame_count"]), dark_seconds=float(task["dark_cycle_seconds"]),
                    dark_count=int(task["dark_frame_count"]),
                    countdown_seconds=float(task["countdown_seconds"]) if int(task["current_repeat_index"]) == 0 and not continuation else 0,
                    correlation_id=f"acquisition-{task_id}",
                    **({'motor_turn': motor_turn} if motor_turn else {}),
                )
                return adapter, event
            args = {'sample': str(simulator.get('sample', '280-288.acq')),
                    'seed': int(simulator.get('seed', 0)) + int(task['current_repeat_index']) + attempt * 65537,
                    'fault_frame': simulator.get('fault_frame'), 'correlation_id': f'acquisition-{task_id}'}
            active_turn = config['plan'][0 if next_repeat else state['turn_index']] if config else turn
            args['library'] = replay_request(self.database, task, active_turn, band_name)
            event = adapter.start_debug(**args)
            if turn and turn['multiple']:
                from ..devices import confirm_simulated_turn
                position = confirm_simulated_turn(adapter, turn['angle_deg'], args['correlation_id'])
                event = adapter.start_debug(**{**args, 'seed': args['seed'] + turn['turn_index'] * 1009},
                                            turn_slot=turn['turn_index'])
                with self.database.write() as db:
                    self.repository._message(db, task_id, 'info', 'acquisition.turn.positioned',
                                             f"转角 {turn['angle_deg']:g}° 已到位", position)
            event = _seeded_acquisition_event(event, task=task, phase="burn", frame_index=0, replay=adapter.replay)
        except DeviceError as exc:
            raise AcquisitionError(
                exc.code if motor_turn or exc.code == 'serial_open_failed' or exc.code.startswith(('motor_', 'hardware_protocol_')) else "acquisition_start_failed",
                exc.message, details=exc.detail(), status_code=exc.status_code
            ) from exc
        return adapter, event

    def _run_serial(self, task_id: int, adapter: Any, actor_user_id: int | None, *, monitor=True) -> None:
        if isinstance(adapter, SerialAcqAdapter):
            try:
                use = self._hardware.for_task(task_id)
                if self._sequence.cancelled(task_id) or use is not None and use.cancel.is_set():
                    adapter.request_stop()
                adapter.begin_capture()
            except DeviceError as exc:
                self._fail_task(task_id, exc.code, exc.message, actor_user_id)
                raise AcquisitionError(exc.code, exc.message, details=exc.details, status_code=exc.status_code) from exc
            if monitor:
                monitor_capture(adapter, lambda: self.step(task_id, actor_user_id, single_repeat=True, _serial_adapter=adapter),
                                lambda message: self._fail_task(task_id, "serial_capture_failed", message, actor_user_id)
                                if self._adapters.get(task_id) is adapter else None)

    def shutdown(self) -> list[dict[str, Any]]:
        use = self._hardware.current()
        if use is not None:
            self._hardware.request_stop(use.task_id)
        errors = self._sequence.shutdown()
        use = self._hardware.current()
        if use is not None:
            try:
                self._stop_control(use.task_id)
            except Exception as exc:
                detail = exc.detail() if hasattr(exc, 'detail') else {"message": str(exc)}
                errors.append({"task_id": use.task_id, **detail})
        return errors

    def _pending_capture_ids(self, *, only_one=False) -> list[int]:
        with self.database.read() as db:
            rows = db.execute("""SELECT id FROM acquisition_tasks WHERE status IN
                ('countdown','pre_excitation','burn','dark','stopping')
                OR (status='paused' AND (paused_from IS NOT NULL OR adapter_session_id IS NOT NULL))
                LIMIT ?""", (1 if only_one else -1,))
            return [row[0] for row in rows]

    def capture_is_active(self) -> bool:
        return self._sequence.current() is not None or bool(self._pending_capture_ids(only_one=True))

    def fail_interrupted_captures(self) -> None:
        for task_id in self._pending_capture_ids():
            self._fail_task(task_id, 'acquisition_interrupted', '本地服务中断，摄谱未完成，已收数据保留')

    def start(self, task_id: int, actor_user_id: int | None = None, *, turn_index: int | None = None,
              single_turn: bool = False, _sequence=False, band_name: str | None = None) -> dict[str, Any]:
        with self._control_scope(task_id):
            if not _sequence and self._sequence.current(task_id) is not None:
                raise AcquisitionError('capture_sequence_busy', '当前任务正在执行连续摄谱', status_code=409)
            if _sequence and self._sequence.cancelled(task_id):
                raise AcquisitionError('capture_sequence_cancelled', '连续摄谱已停止', status_code=409)
            task, _, profile = self.repository._context(task_id)
            acquired = False
            if not _sequence:
                _, acquired = self._hardware.reserve(f"{task['task_kind']}-acquisition", profile, task_id, actor_user_id)
            try:
                return self._start(task_id, actor_user_id, turn_index=turn_index, single_turn=single_turn, band_name=band_name)
            except Exception:
                if acquired or _sequence:
                    self._close_adapter(task_id)
                raise

    def start_sequence(self, task_id: int, actor_user_id: int, *, turn_index: int | None = None,
                       band_name: str | None = None):
        task = self.get_task(task_id)
        turn = task.get('capture_turn')
        members = task.get('capture_turns') if turn and turn.get('multiple') and task['sample_kind'] != 'preheat' else None
        if members:
            if any(item['status'] not in {'draft', 'completed'} for item in members):
                raise AcquisitionError('capture_sequence_incomplete', '有转角已中止或正在摄谱，请检查状态后新建整组摄谱任务', status_code=409)
            pending = [item['id'] for item in members if item['status'] == 'draft']
        elif task['task_kind'] == 'sample' and task['sample_kind'] != 'preheat':
            pending = [task_id]
        else:
            return self.start(task_id, actor_user_id, turn_index=turn_index, band_name=band_name)
        if not pending:
            raise AcquisitionError('acquisition_task_not_startable', '全部转角已完成', status_code=409)
        awaiting_turn = task['status'] == 'paused' and bool(task.get('turns', {}).get('awaiting_turn'))
        return self._hardware.sequence(self._sequence, pending, owner=f"{task['task_kind']}-acquisition",
                                    resume_reserved=awaiting_turn,
                                    profile=self.repository._context(task_id)[2], actor=actor_user_id,
                                    all_members=[item['id'] for item in members] if members else None,
                                    start=lambda i: self.start(i, actor_user_id, turn_index=turn_index, _sequence=True, band_name=band_name),
                                    step=lambda i: self.step(i, actor_user_id, single_repeat=True),
                                    get_task=self.get_task, stop=lambda i: self._stop_control(i, actor_user_id, retry=False),
                                    fail=lambda i, code, message: self._fail_task(i, code, message, actor_user_id))

    def _check_queue_sample(self, task) -> None:
        if task['queue_item_id'] is None:
            return
        item = self.sample_queues.get_item(task['queue_id'], task['queue_item_id'])
        if item['spectrum_hash']:
            raise AcquisitionError('queue_item_already_acquired', '队列项已经完成采集，不能重复激发', status_code=409)
        if ((item['post_name'] or item['pre_name'] or '') != task['sample_name']
                or (item['repeats'] or 1) != task['repeat_count']):
            raise AcquisitionError('queue_selection_changed', '样号或重复次数已变化，请核对待测样品后再摄谱', status_code=409)

    def _start(self, task_id: int, actor_user_id: int | None = None, *, turn_index: int | None = None,
               single_turn: bool = False, band_name: str | None = None) -> dict[str, Any]:
        from .turns import context, runtime

        task, _, profile = self.repository._context(task_id)
        if task["discarded_at"]:
            raise AcquisitionError("acquisition_task_discarded", "该摄谱任务已删除", status_code=409)
        status = str(task["status"])
        capture_turn = json.loads(task['excitation_condition_json'] or '{}').get('capture_turn')
        with self.database.read() as db:
            config, state = context(db, task_id)
            members = self.repository.capture_turn_members(db, capture_turn, include_preheat=True) if capture_turn else []
        if any(row['id'] != task_id and row['status'] not in {'draft', 'completed', 'failed', 'stopped'} for row in members):
            raise AcquisitionError('acquisition_task_busy', '请先完成或停止正在摄谱的转角', status_code=409)
        awaiting = status == 'paused' and state and state.get('awaiting_turn')
        if awaiting and profile['transport'] == 'serial' and not self._closed_turn_wait(task, state):
            raise AcquisitionError('acquisition_session_lost', '无法确认上一转角已停机，请检查仪器状态', status_code=409)
        expected = state['turn_index'] if state and status not in {'draft', 'between_repeats'} else 0
        if (turn_index is not None and (not config or turn_index != expected)) or (single_turn and turn_index is None):
            raise AcquisitionError('sample_turn_out_of_order', '请从当前待采转角开始摄谱', status_code=409)
        if awaiting or status in {'draft', 'between_repeats'}:
            self._check_queue_sample(task)
        if awaiting:
            try:
                adapter, _ = self._start_adapter(task_id, task, profile, continuation=True)
            except AcquisitionError as exc:
                self._fail_task(task_id, exc.code, exc.message, actor_user_id)
                raise
            with self.database.write() as db:
                runtime(db, task_id, awaiting_turn=False, turn_closed=False, single_turn=single_turn)
                db.execute("UPDATE acquisition_tasks SET status='pre_excitation',paused_from=NULL,adapter_session_id=?,last_message=?,updated_at=? WHERE id=?",
                           (adapter.session_id, '准备下一转角摄谱', utc_now(), task_id))
                self.repository._audit(db, actor_user_id, 'acquisition.turn.start', task_id, {'turn_index': expected, 'single_turn': single_turn})
            self._run_serial(task_id, adapter, actor_user_id)
            return self.repository._task_dict(task_id)
        if status == AcquisitionState.BETWEEN_REPEATS.value:
            try:
                self._begin_next_repeat(task_id, actor_user_id, single_turn=single_turn)
            except AcquisitionError as exc:
                self._fail_task(task_id, exc.code, exc.message, actor_user_id)
                raise
            return self.repository._task_dict(task_id)
        if status in {
            state.value
            for state in (
                AcquisitionState.COUNTDOWN,
                AcquisitionState.PRE_EXCITATION,
                AcquisitionState.BURN,
                AcquisitionState.DARK,
                AcquisitionState.BETWEEN_REPEATS,
                AcquisitionState.PAUSED,
            )
        }:
            return self.repository._task_dict(task_id)
        if status != AcquisitionState.DRAFT.value:
            raise AcquisitionError(
                "acquisition_task_not_startable",
                "当前任务状态不能开始采集",
                details={"status": status},
                status_code=409,
            )
        try:
            adapter, event = self._start_adapter(task_id, task, profile, band_name=band_name)
        except AcquisitionError as exc:
            self._fail_task(task_id, exc.code, exc.message, actor_user_id)
            raise
        now = utc_now()
        next_state = (
            AcquisitionState.COUNTDOWN.value
            if float(task["countdown_seconds"]) > 0
            else AcquisitionState.PRE_EXCITATION.value
        )
        with self.database.write() as db:
            runtime(db, task_id, single_turn=single_turn)
            if band_name is not None:
                excitation = json.loads(task['excitation_condition_json'] or '{}')
                excitation['band_name'] = band_name
                db.execute('UPDATE acquisition_tasks SET sample_name=?, excitation_condition_json=? WHERE id=?',
                           (band_name, _json(excitation), task_id))
            sample_id = self.repository._create_sample(db, task, sample_name=band_name)
            db.execute(
                (
                    "UPDATE acquisition_tasks SET status=?, adapter_session_id=?, "
                    "countdown_remaining=?, last_event_json=?, last_message=?, started_at=?, "
                    "updated_at=? WHERE id=?"
                ),
                (
                    next_state,
                    adapter.session_id,
                    task["countdown_seconds"],
                    _json(event.to_dict()),
                    "预激发已准备" if next_state == "pre_excitation" else "倒计时开始",
                    now,
                    now,
                    task_id,
                ),
            )
            self.repository._message(
                db, task_id, "info", "task.start", "采集已开始", {"state": next_state, "sample_id": sample_id}
            )
            self.repository._audit(
                db,
                actor_user_id,
                "acquisition.task.start",
                task_id,
                {"state": next_state, "correlation_id": event.correlation_id,
                 **({'band_name': band_name} if band_name is not None else {})},
            )
        self._run_serial(task_id, adapter, actor_user_id)
        return self.repository._task_dict(task_id)

    @staticmethod
    def _closed_turn_wait(task, state):
        return (task['status'] == 'paused' and task['adapter_session_id'] is None and task['paused_from'] is None
                and state and state.get('awaiting_turn') and state.get('turn_closed')
                and state['completed_turns'] == state['turn_index'] > 0)

    def _settle_serial_turn(self, task):
        """Publish a wait or completion only after the serial adapter has closed."""
        task_id = task['id']
        if not isinstance(self._adapters.get(task_id), SerialAcqAdapter):
            return
        from .turns import context
        with self.database.read() as db:
            config, state = context(db, task_id)
        more = bool(config and config['multiple'] and state['turn_index'] + 1 < len(config['plan']))
        if more and not state.get('single_turn'):
            return  # Same adapter moves directly to the next angle.
        try:
            self._close_adapter(task_id, strict=True, retain=more)
        except DeviceError as exc:
            raise AcquisitionError(exc.code, exc.message, details=exc.details, status_code=409) from exc

    def _finish_repeat(
        self,
        db: sqlite3.Connection,
        task: sqlite3.Row,
        sample: sqlite3.Row,
        actor_user_id: int | None,
        *, accepted_attempts=None,
    ) -> str:
        """在调用方事务内固化本次重复，并决定等待下一次还是完成任务。"""
        from .turns import context, runtime
        config, state = context(db, task['id'])
        next_turn = 0
        more_turns = False
        if config and config['multiple']:
            next_turn = state['turn_index'] + 1
            more_turns = next_turn < len(config['plan'])
            runtime(db, task['id'], completed_turns=next_turn)
        completed_repeats = int(task["completed_repeats"]) + 1
        status = capture_completed(
            more_turns=more_turns, single_turn=bool(state and state.get('single_turn')),
            completed_repeats=completed_repeats, repeat_count=int(task['repeat_count']),
        ).value
        if more_turns:
            waiting = status == 'paused'
            runtime(db, task['id'], turn_index=next_turn, positioned=False, awaiting_turn=waiting, turn_closed=waiting)
            db.execute("UPDATE acquisition_tasks SET status=?,adapter_session_id=?,burn_frames_captured=0,dark_frames_captured=0,last_event_json=NULL,last_message=?,updated_at=? WHERE id=?",
                (status, None if waiting else task['adapter_session_id'],
                 '本转角完成，请开始下一转角摄谱' if waiting else '本转角完成，继续本次重复的下一转角', utc_now(), task['id']))
            return status

        self.repository._finalize_sample(db, task, sample, actor_user_id, accepted_attempts=accepted_attempts)
        if status == 'between_repeats':
            db.execute(
                "UPDATE acquisition_tasks SET status=?, current_repeat_index=?, completed_repeats=?, "
                "burn_frames_captured=0, dark_frames_captured=0, last_message=?, updated_at=? WHERE id=?",
                (
                    status,
                    int(task["current_repeat_index"]) + 1,
                    completed_repeats,
                    "本次摄谱已完成，请装样后再次点击试样摄谱",
                    utc_now(),
                    task['id'],
                ),
            )
        else:
            self._complete_task(db, task, completed_repeats, actor_user_id)
        return status

    def _complete_task(
        self,
        db: sqlite3.Connection,
        task: sqlite3.Row,
        completed_repeats: int,
        actor_user_id: int | None,
    ) -> None:
        """在同一事务内保存任务结果、关联队列并记录完成消息与审计。"""
        task_id = int(task["id"])
        sample_hashes = db.execute(
            "SELECT result_sha256 FROM acquisition_samples WHERE task_id=? ORDER BY repeat_index",
            (task_id,),
        ).fetchall()
        task_hash = hashlib.sha256(
            "|".join(row["result_sha256"] or "" for row in sample_hashes).encode("ascii")
        ).hexdigest()
        db.execute(
            "UPDATE acquisition_tasks SET status='completed', completed_repeats=?, result_sha256=?, "
            "completed_at=?, last_message=?, updated_at=? WHERE id=?",
            (completed_repeats, task_hash, utc_now(), "全部采集完成", utc_now(), task_id),
        )
        if task["queue_id"] is not None and task["queue_item_id"] is not None and task["sample_kind"] != "preheat":
            self.sample_queues.attach_acquisition(
                int(task["queue_id"]),
                int(task["queue_item_id"]),
                task_hash,
                actor_user_id,
                connection=db,
            )
        self.repository._message(
            db,
            task_id,
            "success",
            "task.completed",
            "全部采集完成",
            {"result_sha256": task_hash},
        )
        self.repository._audit(db, actor_user_id, "acquisition.task.completed", task_id, {"repeat_count": completed_repeats})

    def _close_adapter(self, task_id: int, *, strict=False, retain=False, retry=False) -> None:
        self._hardware.close(task_id, strict=strict, retain=retain, retry=retry)

    def _begin_next_repeat(self, task_id: int, actor_user_id: int | None = None, *, single_turn: bool = False) -> None:
        task, _, profile = self.repository._context(task_id)
        adapter, event = self._start_adapter(task_id, task, profile, next_repeat=True)
        with self.database.write() as db:
            from .turns import runtime
            runtime(db, task_id, turn_index=0, completed_turns=0, positioned=False, awaiting_turn=False, single_turn=single_turn)
            current = self.repository._context(task_id, db)[0]
            sample_id = self.repository._create_sample(db, current)
            db.execute(
                (
                    "UPDATE acquisition_tasks SET status='pre_excitation', adapter_session_id=?, "
                    "burn_frames_captured=0, dark_frames_captured=0, last_event_json=?, "
                    "last_message=?, updated_at=? WHERE id=?"
                ),
                (adapter.session_id, _json(event.to_dict()), "下一次重复预激发已开始", utc_now(), task_id),
            )
            self.repository._message(
                db,
                task_id,
                "info",
                "sample.repeat.start",
                "下一次重复采集已开始",
                {"repeat_index": current["current_repeat_index"], "sample_id": sample_id},
            )
            self.repository._audit(
                db,
                actor_user_id,
                "acquisition.repeat.start",
                task_id,
                {"repeat_index": current["current_repeat_index"]},
            )
        self._run_serial(task_id, adapter, actor_user_id)

    def _fail_task(
        self, task_id: int, code: str, message: str, actor_user_id: int | None = None, *, event: Any | None = None
    ) -> None:
        with self.database.read() as db:
            current = db.execute('SELECT status FROM acquisition_tasks WHERE id=?', (task_id,)).fetchone()
        if current is None or current['status'] in {'completed', 'failed', 'stopped'}:
            return
        # The UI refreshes ownership on the terminal response. Do slow I/O outside
        # the transaction and keep the adapter for retry if shutdown is unconfirmed.
        self._close_adapter(task_id)
        with self.database.write() as db:
            task = db.execute("SELECT * FROM acquisition_tasks WHERE id=?", (task_id,)).fetchone()
            if task is None or task["status"] in {"completed", "failed", "stopped"}:
                return
            if code == 'serial_open_failed' and task['status'] == 'draft' and task['sample_kind'] != 'preheat':
                if not db.execute('SELECT 1 FROM acquisition_samples WHERE task_id=?', (task_id,)).fetchone():
                    details = {'code': code, 'message': message, 'status': 'draft'}
                    db.execute('UPDATE acquisition_tasks SET last_message=?,updated_at=? WHERE id=?',
                               (message, utc_now(), task_id))
                    self.repository._message(db, task_id, 'error', code, message, {})
                    self.repository._audit(db, actor_user_id, 'acquisition.task.start_blocked', task_id, details)
                    return
            sample = db.execute(
                "SELECT * FROM acquisition_samples WHERE task_id=? AND status='collecting' ORDER BY repeat_index DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            if sample is not None:
                db.execute(
                    "UPDATE acquisition_samples SET status='failed', failure_code=?, failure_message=?, updated_at=? WHERE id=?",
                    (code, message, utc_now(), sample["id"]),
                )
            db.execute(
                (
                    "UPDATE acquisition_tasks SET status='failed', failure_code=?, "
                    "failure_message=?, last_message=?, last_event_json=COALESCE(?, "
                    "last_event_json), completed_at=?, updated_at=? WHERE id=?"
                ),
                (
                    code,
                    message,
                    message,
                    _json(event.to_dict()) if event is not None else None,
                    utc_now(),
                    utc_now(),
                    task_id,
                ),
            )
            self.repository._message(db, task_id, "error", code, message, {})
            self.repository._audit(db, actor_user_id, "acquisition.task.failed", task_id, {"code": code, "message": message})

    def step(self, task_id: int, actor_user_id: int | None = None, *, single_repeat: bool = False,
             _serial_adapter=None) -> dict[str, Any]:
        with self._control_scope(task_id):
            if _serial_adapter is not None and self._adapters.get(task_id) is not _serial_adapter:
                return {'status': 'stopped'}
            try:
                result = self._step(task_id, actor_user_id, single_repeat=single_repeat)
                if _serial_adapter is not None and result['status'] == 'paused':
                    return {'status': 'stopped'}
                return result
            except AcquisitionError as exc:
                if self.repository._context(task_id)[0]['status'] in {'countdown', 'pre_excitation', 'burn', 'dark'}:
                    self._fail_task(task_id, exc.code, exc.message, actor_user_id)
                raise
            except Exception as exc:
                # The monitor's fallback only owns a live adapter. A failed final
                # transaction after disconnect must still terminate the task.
                if _serial_adapter is not None and task_id not in self._adapters:
                    self._fail_task(task_id, getattr(exc, 'code', 'serial_capture_failed'), str(exc), actor_user_id)
                raise

    @staticmethod
    def _monitor_context(db, task):
        from .turns import context
        config, runtime = context(db, task['id'])
        turn_index = runtime['turn_index'] if runtime else 0
        turn = config['plan'][turn_index] if config else None
        settings = monitoring_config(task)
        binding = turn.get('monitoring', {}) if turn else settings.get('binding', {})
        if config and config['multiple']:
            ccds, points = turn['ccd_indices'], turn['geometry']['points_per_ccd']
        else:
            ccds = json.loads(task['ccd_indices_json'])
            points = db.execute('SELECT points_per_ccd FROM ccd_layouts WHERE id=?', (task['ccd_layout_id'],)).fetchone()[0]
        return settings, binding, turn_index, ccds, points

    def _monitor_decision(self, db, task, turn_index, state, action, summary, actor):
        task_id = task['id']
        repeat = task['current_repeat_index']
        detected = state.get('attempt_anomalies', [])
        observation = state.get('observation', {})
        offset = observation.get('correction_offset')
        decision_id = record_decision(db, task_id=task_id, repeat_index=repeat, turn_index=turn_index,
            attempt=state['attempt'], frame_index=observation.get('frame_index', 0), anomaly_kinds=detected,
            decision=action, correction_offset=offset, observed=observation, reason=summary, actor_user_id=actor)
        details = {'decision_id': decision_id, 'repeat_index': repeat, 'turn_index': turn_index,
                   'attempt': state['attempt'], 'retry_count': state['retry_count'], 'anomaly_kinds': detected,
                   'correction_offset': offset, 'reason': summary}
        if action != 'warn':
            self.repository._audit(db, actor, f'acquisition.decision.{action}', task_id, details)
        self.repository._message(db, task_id, 'error' if action == 'stop' else 'warning' if detected else 'info',
                                 f'monitoring.{action}', summary, details)

    def _record_observation(self, db, task, state, result, frame_index, phase, turn_index, actor):
        detected = result['detected']
        if detected:
            summary = format_anomaly_summary(detected, result['observations'])
            affected = state.get('attempt_anomalies', [])
            state.update(status='alert', last_summary=summary, last_anomalies=list(dict.fromkeys(affected + detected)),
                         observation={**result, 'frame_index': frame_index, 'phase': phase})
            state['attempt_anomalies'] = state['last_anomalies']
            details = {'repeat_index': task['current_repeat_index'], 'turn_index': turn_index,
                       'attempt': state['attempt'], 'phase': phase, 'frame_index': frame_index,
                       'anomaly_kinds': detected, 'observations': result['observations']}
            self.repository._message(db, task['id'], 'warning', 'monitoring.anomaly', summary, details)
            self.repository._audit(db, actor, 'acquisition.anomaly.detected', task['id'], details)
        elif not state.get('attempt_anomalies'):
            state['status'] = 'normal' if result['monitored'] else 'unmonitored'
            state['observation'] = {**result, 'frame_index': frame_index, 'phase': phase}

    def _restart_attempt(self, task_id, actor):
        task, _, profile = self.repository._context(task_id)
        adapter, event = self._start_adapter(task_id, task, profile, continuation=True)
        with self.database.write() as db:
            db.execute('UPDATE acquisition_tasks SET adapter_session_id=?,last_event_json=?,updated_at=? WHERE id=?',
                       (adapter.session_id, _json(event.to_dict()), utc_now(), task_id))
        self._run_serial(task_id, adapter, actor)

    @staticmethod
    def _reset_attempt(state):
        state.update(attempt=0, retry_count=0, awaiting_intervention=False, can_accept=False,
                     accept_blocked_reason=None, attempt_anomalies=[], observation={})

    def _advance_attempt(self, db, task, state):
        from .turns import runtime
        attempt, retries = state['attempt'] + 1, state['retry_count'] + 1
        self._reset_attempt(state)
        state.update(attempt=attempt, retry_count=retries, status='retrying')
        runtime(db, task['id'], positioned=False)
        db.execute("UPDATE acquisition_tasks SET status='pre_excitation',paused_from=NULL,adapter_session_id=NULL,"
                   'burn_frames_captured=0,dark_frames_captured=0,last_event_json=NULL,last_message=?,updated_at=? WHERE id=?',
                   (state['last_summary'], utc_now(), task['id']))

    def _safety_stop(self, db, task, state, actor, summary, *, status='stopped'):
        from .turns import runtime
        prefix = f"{task['current_repeat_index']}:"
        state['accepted_attempts'] = {key: value for key, value in state['accepted_attempts'].items() if not key.startswith(prefix)}
        state.update(status='safety_stopped', awaiting_intervention=False, can_accept=False, last_summary=summary)
        runtime(db, task['id'], completed_turns=0, awaiting_turn=False)
        db.execute("UPDATE acquisition_samples SET status=?,failure_code='acquisition_safety_stop',"
                   "failure_message=?,updated_at=? WHERE task_id=? AND status='collecting'",
                   (status, summary, utc_now(), task['id']))
        db.execute("UPDATE acquisition_tasks SET status=?,paused_from=NULL,adapter_session_id=NULL,"
                   "burn_frames_captured=0,dark_frames_captured=0,last_event_json=NULL,failure_code='acquisition_safety_stop',"
                   'failure_message=?,last_message=?,completed_at=?,updated_at=? WHERE id=?',
                   (status, summary, summary, utc_now(), utc_now(), task['id']))
        self.repository._audit(db, actor, 'acquisition.task.safety_stop', task['id'], {'reason': summary})

    def _resolve_attempt(self, task, sample, settings, turn_index, actor, *, damaged=False, allow_restart=True):
        task_id = task['id']
        with self.database.read() as db:
            state = get_monitoring_state(db, task_id)
            complete = not damaged and self.repository.attempt_complete(db, task, sample, turn_index, state['attempt'])
        if not complete and not damaged:
            state.update(attempt_anomalies=[*state.get('attempt_anomalies', []), 'frame_fault'],
                         last_summary='监测异常：采集区间缺帧或原始帧校验失败')
            state['last_anomalies'] = state['attempt_anomalies']
        anomalies = state.get('attempt_anomalies', [])
        limit = settings['retry_limit']
        policy = settings['anomaly_policy']
        use = self._hardware.for_task(task_id)
        allow_restart = allow_restart and not self._sequence.cancelled(task_id) and (use is None or not use.cancel.is_set())
        action = resolve_attempt(complete=complete, damaged=damaged, has_anomalies=bool(anomalies),
                                 policy=policy, limit=limit, retries=state['retry_count'], can_restart=allow_restart)
        if action in {AttemptAction.ACCEPT, AttemptAction.WARN}:
            self._settle_serial_turn(task)
            with self.database.write() as db:
                summary = state['last_summary'] if anomalies else (
                    '标定窗口监测正常，完整采集尝试已确认' if state['status'] == 'normal'
                    else '当前转角未监测，完整采集尝试已确认')
                self._monitor_decision(db, task, turn_index, state, action.value, summary, actor)
                return self._finish_monitored(db, task, sample, turn_index, state, actor)

        retry = action is AttemptAction.RETRY
        manual = action is AttemptAction.MANUAL
        try:
            self._close_adapter(task_id, strict=True, retain=retry or manual)
        except DeviceError as exc:
            summary = f"{state['last_summary']}。仪器停止未确认：{exc.message}"
            with self.database.write() as db:
                state.update(status='stop_unconfirmed', last_summary=summary)
                self._monitor_decision(db, task, turn_index, state, 'stop', summary, actor)
                save_monitoring_state(db, task_id, state)
            self._fail_task(task_id, exc.code, summary, actor)
            return 'failed'

        with self.database.write() as db:
            if retry:
                if state.get('observation', {}).get('correction_offset') is not None:
                    self._monitor_decision(db, task, turn_index, state, 'correct', '已记录峰位偏移量供诊断', actor)
                summary = f"{state['last_summary']}。开始第 {state['retry_count'] + 1}/{limit} 次自动重采"
                self._monitor_decision(db, task, turn_index, state, 'retry', summary, actor)
                state['last_summary'] = summary
                self._advance_attempt(db, task, state)
                status = 'pre_excitation'
            elif manual:
                reason = None if complete else '当前尝试含损坏帧或缺少完整采集区间，只能重采或安全停机'
                summary = f"{state['last_summary']}。等待人工接管"
                state.update(status='manual', awaiting_intervention=True, can_accept=complete,
                             accept_blocked_reason=reason, last_summary=summary)
                self._monitor_decision(db, task, turn_index, state, 'manual', summary, actor)
                db.execute("UPDATE acquisition_tasks SET status='paused',paused_from=NULL,adapter_session_id=NULL,"
                           'last_message=?,updated_at=? WHERE id=?', (summary, utc_now(), task_id))
                status = 'paused'
            else:
                summary = f"{state['last_summary']}。{'自动重采次数已耗尽，' if limit and allow_restart else ''}已安全停机"
                self._monitor_decision(db, task, turn_index, state, 'stop', summary, actor)
                status = 'failed' if action is AttemptAction.FAIL else 'stopped'
                self._safety_stop(db, task, state, actor, summary, status=status)
            save_monitoring_state(db, task_id, state)
        if retry:
            self._restart_attempt(task_id, actor)
        return status

    def _finish_monitored(self, db, task, sample, turn_index, state, actor):
        state['accepted_attempts'][attempt_key(sample['repeat_index'], turn_index)] = state['attempt']
        status = self._finish_repeat(db, task, sample, actor, accepted_attempts=state['accepted_attempts'])
        if status != 'completed':
            self._reset_attempt(state)
            state['status'] = 'pending'
        else:
            state.update(awaiting_intervention=False, can_accept=False, accept_blocked_reason=None)
        save_monitoring_state(db, task['id'], state)
        return status

    def _monitor_fault(self, task, sample, request, event, actor, *, allow_restart):
        code = event.details.get('code', 'frame_fault')
        kind = 'turn_timeout' if code in {'turn_timeout', 'motor_position_timeout', 'sample_turn_unconfirmed'} else 'frame_fault'
        result = evaluate_event_monitoring(event.ccds, request.binding, request.settings['thresholds'], damaged=True,
                                           fault_kind=kind, selected_ccds=request.ccds)
        task_id = task['id']
        with self.database.write() as db:
            state = get_monitoring_state(db, task_id)
            self._record_observation(db, task, state, result, request.frame_index, request.phase, request.turn_index, actor)
            state['last_summary'] += f"（{event.message}）" if event.message else ''
            self.repository._store_damaged(db, task, sample, request.phase, request.frame_index, event,
                                           attempt=state['attempt'], monitoring=result, isolate_attempts=True)
            save_monitoring_state(db, task_id, state)
        self._resolve_attempt(task, sample, request.settings, request.turn_index, actor,
                              damaged=True, allow_restart=allow_restart)
        return self.repository._task_dict(task_id, include_points=True)

    def _step(self, task_id: int, actor_user_id: int | None = None, *, single_repeat: bool = False,
              continue_turn: bool = True) -> dict[str, Any]:
        task, _, profile = self.repository._context(task_id)
        if task["discarded_at"]:
            raise AcquisitionError("acquisition_task_discarded", "该摄谱任务已删除", status_code=409)
        status = str(task["status"])
        adapter = self._adapters.get(task_id)
        if status == 'paused':
            from .turns import context
            with self.database.read() as db:
                if get_monitoring_state(db, task_id)['awaiting_intervention']:
                    raise AcquisitionError('acquisition_intervention_required', '请先处理等待人工接管的采集尝试', status_code=409)
                if self._closed_turn_wait(task, context(db, task_id)[1]):
                    raise AcquisitionError('sample_turn_start_required', '请在下一转角控制页开始摄谱', status_code=409)
        real = isinstance(adapter, SerialAcqAdapter) or profile["transport"] == "serial"
        if real and adapter is None and status in {"countdown", "pre_excitation", "burn", "dark", "paused"}:
            self._fail_task(task_id, "acquisition_session_lost", "真实采集会话已丢失，已收帧保留，请检查仪器后新建任务", actor_user_id)
            raise AcquisitionError("acquisition_session_lost", "真实采集会话已丢失", status_code=409)

        action = plan_step(status, serial=real, single_repeat=single_repeat,
                           pre_excitation_seconds=float(task["pre_excitation_seconds"]))
        if action is StepAction.TICK_COUNTDOWN:
            self._tick_countdown(task)
            return self.repository._task_dict(task_id)
        if action is StepAction.START_REPEAT:
            self._begin_next_repeat(task_id, actor_user_id)
        if action in {StepAction.START_REPEAT, StepAction.WAIT_FOR_REPEAT}:
            return self.repository._task_dict(task_id)

        with self.database.read() as db:
            sample = self.repository._current_sample(db, task_id, task['current_repeat_index'])
            settings, binding, turn_index, ccds, point_count = self._monitor_context(db, task)
        phase = 'dark' if status == 'dark' else 'burn'
        frame_index = task[f'{phase}_frames_captured']
        request = _FrameRequest(phase, frame_index, turn_index, ccds, point_count, settings, binding)

        if not real:
            try:
                self._position_sample_turn(task, actor_user_id)
            except Exception as exc:
                if request.handle_faults and isinstance(exc, AcquisitionError):
                    event = DeviceEvent('fault', DeviceAcquisitionState.ERROR, correlation_id=f'acquisition-{task_id}',
                                        message=exc.message, details=exc.detail())
                    result = self._monitor_fault(task, sample, request, event, actor_user_id, allow_restart=continue_turn)
                    if result['status'] == 'failed':
                        raise
                    return result
                self._fail_task(task_id, getattr(exc, 'code', 'sample_turn_failed'), str(exc), actor_user_id)
                if isinstance(exc, AcquisitionError):
                    raise
                raise AcquisitionError('sample_turn_failed', '转角执行失败，已停止采集') from exc
            task, _, _ = self.repository._context(task_id)
            adapter = self._adapters.get(task_id)
        if action is StepAction.FINISH_PRE_EXCITATION:
            self._save_pre_excitation(task, sample)
            return self.repository._task_dict(task_id)
        if action is StepAction.READ_INITIAL_SIMULATION:
            request = replace(request, frame_index=0)

        try:
            if action is StepAction.READ_SERIAL:
                self._record_serial_position(task, adapter.turn_position, actor_user_id)
                frame = self._read_serial_frame(adapter, request)
                if frame is None:
                    if serial_countdown_finished(status, adapter.capture_phase):
                        self._save_serial_countdown_complete(task_id)
                    return self.repository._task_dict(task_id)
            else:
                frame = self._read_simulated_frame(task, adapter, request, action)
        except DeviceError as exc:
            fault = DeviceEvent("fault", DeviceAcquisitionState.ERROR, correlation_id=f"acquisition-{task_id}",
                message=exc.message, details={**exc.detail(), **(adapter.diagnostics() if real else {})})
            if request.handle_faults:
                return self._monitor_fault(task, sample, request, fault, actor_user_id, allow_restart=continue_turn)
            self._fail_task(task_id, exc.code, exc.message, actor_user_id, event=fault)
            raise AcquisitionError(
                "acquisition_frame_failed", exc.message, details=exc.detail(), status_code=exc.status_code
            ) from exc
        except AcquisitionError as exc:
            self._fail_task(task_id, exc.code, exc.message, actor_user_id)
            raise

        if request.isolated:
            lengths = {ccd['ccd_index']: len(ccd.get('points', [])) for ccd in frame.ccds or []}
            if frame.event_type == 'fault' or any(lengths.get(ccd) != request.point_count for ccd in request.ccds):
                return self._monitor_fault(task, sample, request, frame, actor_user_id, allow_restart=continue_turn)
        elif not real and action is StepAction.READ_SIMULATION and frame.event_type == 'fault':
            return self._record_simulated_fault(task_id, request, frame, actor_user_id)

        live, sample, turn_finished, next_state = self._save_frame(task_id, request, frame, actor_user_id, serial=real)
        if self._on_frame_saved is not None:
            self._on_frame_saved(task_id, request.phase, request.frame_index, frame.details, sample["repeat_index"])
        if turn_finished and request.isolated:
            next_state = self._resolve_attempt(live, sample, request.settings, request.turn_index, actor_user_id,
                                               allow_restart=continue_turn)
        elif turn_finished and real:
            self._settle_serial_turn(live)
            with self.database.write() as db:
                next_state = self._finish_repeat(db, live, sample, actor_user_id)
        if not real and next_state in {"between_repeats", "completed", "paused"}:
            self._close_adapter(task_id, retain=next_state == "paused")
        if real and turn_finished and next_state == 'burn' and frame.details.get('turn_position'):
            if continue_turn and not adapter.stop_requested and not self._sequence.cancelled(task_id):
                self._continue_serial_turn(task_id, adapter, actor_user_id)
        return self.repository._task_dict(task_id, include_points=True)

    def _tick_countdown(self, task):
        remaining = float(task["countdown_remaining"])
        next_state, remaining = countdown_tick(remaining, float(task["sampling_period_seconds"]))
        with self.database.write() as db:
            db.execute(
                "UPDATE acquisition_tasks SET status=?, countdown_remaining=?, last_message=?, updated_at=? WHERE id=?",
                (next_state.value, remaining, "预激发准备" if next_state == AcquisitionState.PRE_EXCITATION
                 else f"倒计时 {remaining:.3f} 秒", utc_now(), task["id"]),
            )
            self.repository._message(db, task["id"], "info", "task.countdown", "倒计时推进", {"remaining_seconds": remaining})

    def _save_pre_excitation(self, task, sample):
        with self.database.write() as db:
            db.execute(
                "UPDATE acquisition_tasks SET status='burn', last_message=?, updated_at=? WHERE id=?",
                ("预激发完成，开始正式燃烧采集", utc_now(), task["id"]),
            )
            self.repository._message(db, task["id"], "info", "task.pre_excitation.complete", "预激发完成，开始正式燃烧采集",
                                     {"seconds": float(task["pre_excitation_seconds"]), "sample_id": sample["id"]})

    def _save_serial_countdown_complete(self, task_id):
        with self.database.write() as db:
            db.execute("UPDATE acquisition_tasks SET status='pre_excitation',countdown_remaining=0 WHERE id=?", (task_id,))

    def _record_serial_position(self, task, position, actor_user_id):
        if not position:
            return
        from .turns import context, runtime
        with self.database.read() as db:
            config, state = context(db, task["id"])
        if config and config['multiple'] and not state['positioned']:
            with self.database.write() as db:
                runtime(db, task["id"], positioned=True)
                self.repository._message(db, task["id"], 'info', 'sample.turn.positioned',
                                         f"转角 {position['angle_deg']:g}° 已到位", position)
                self.repository._audit(db, actor_user_id, 'acquisition.turn.position', task["id"],
                                       {**position, 'turn_index': state['turn_index'], 'repeat_index': task['current_repeat_index']})

    @staticmethod
    def _read_serial_frame(adapter: SerialAcqAdapter, request: _FrameRequest) -> DeviceEvent | None:
        event = adapter.next_capture_event()
        if event is not None and (event.details.get('phase') != request.phase
                                  or event.details.get('phase_index') != request.frame_index):
            raise DeviceError("serial_frame_sequence_invalid", "真实CCD帧序异常，已中止保存")
        return event

    @staticmethod
    def _read_simulated_frame(task, adapter: AcqSimulatorAdapter | None, request: _FrameRequest, action: StepAction) -> DeviceEvent:
        correlation_id = f"acquisition-{task['id']}"
        if action is StepAction.READ_INITIAL_SIMULATION:
            saved = json.loads(task["last_event_json"] or "{}")
            event = DeviceEvent(
                event_type=str(saved.get("event_type", "frame")),
                state=DeviceAcquisitionState(str(saved.get("state", DeviceAcquisitionState.DEBUGGING.value))),
                occurred_at=str(saved.get("occurred_at") or utc_now()),
                correlation_id=str(saved.get("correlation_id", correlation_id)),
                frame_index=saved.get("frame_index"), frame_count=saved.get("frame_count"),
                ccds=list(saved.get("ccds") or []), message=str(saved.get("message", "")),
                details=dict(saved.get("details") or {}),
            )
        else:
            if adapter is None:
                raise AcquisitionError("acquisition_session_lost", "采集会话已丢失，已收帧不会被替换", status_code=409)
            event = adapter.step_debug(correlation_id=correlation_id)
            if event.event_type == 'fault' and not request.isolated:
                return event
        return _seeded_acquisition_event(event, task=task, phase=request.phase, frame_index=request.frame_index,
                                         replay=adapter.replay if adapter else None)

    def _record_simulated_fault(self, task_id, request, event, actor_user_id):
        with self.database.write() as db:
            task = self.repository._context(task_id, db)[0]
            sample = self.repository._current_sample(db, task_id, int(task["current_repeat_index"]))
            frame_index = int(task[f'{request.phase}_frames_captured'])
            self.repository._store_damaged(db, task, sample, request.phase, frame_index, event)
        self._fail_task(task_id, str(event.details.get("code", "device_fault")), event.message or "CCD 帧损坏",
                        actor_user_id, event=event)
        return self.repository._task_dict(task_id, include_points=True)

    def _save_frame(self, task_id, request, frame, actor_user_id, *, serial):
        phase, frame_index = request.phase, request.frame_index
        isolated = request.isolated
        with self.database.write() as db:
            task = self.repository._context(task_id, db)[0]
            sample = self.repository._current_sample(db, task_id, int(task["current_repeat_index"]))
            state = get_monitoring_state(db, task_id) if isolated else None
            observation = None
            if isolated and phase == 'burn':
                observation = evaluate_event_monitoring(frame.ccds, request.binding, request.settings['thresholds'],
                    radius_override=request.settings['search_radius_points'], selected_ccds=request.ccds)
                self._record_observation(db, task, state, observation, frame_index, phase, request.turn_index, actor_user_id)
                save_monitoring_state(db, task_id, state)
            elapsed = (frame.details["elapsed_ms"] if serial
                       else self.repository._virtual_time(task, int(sample["repeat_index"]), phase, frame_index))
            self.repository._store_event(db, task, sample, phase, frame_index, frame, elapsed,
                                         attempt=state['attempt'] if state else 0, monitoring=observation,
                                         isolate_attempts=isolated)
            progress = frame_received(phase, burn_captured=int(task["burn_frames_captured"]),
                                     dark_captured=int(task["dark_frames_captured"]), burn_count=int(task["burn_frame_count"]),
                                     dark_count=int(task["dark_frame_count"]))
            turn_finished = progress.next_phase is None
            # Serial captures also retain this phase until the port has settled.
            next_state = progress.next_phase or (phase if isolated or serial else 'completed')
            message = f"{phase} 第 {frame_index + 1} 帧已保存"
            db.execute(
                "UPDATE acquisition_tasks SET status=?, burn_frames_captured=?, dark_frames_captured=?, "
                "last_event_json=?, last_message=?, updated_at=? WHERE id=?",
                (next_state, progress.burn_captured, progress.dark_captured, _json(frame.to_dict()),
                 message, utc_now(), task_id),
            )
            details = {"phase": phase, "frame_index": frame_index, "repeat_index": sample["repeat_index"]}
            self.repository._message(db, task_id, "info", "frame.capture", message, details)
            self.repository._audit(
                db, actor_user_id, "acquisition.frame.capture", task_id,
                {**details, "sha256": frame.details.get("sha256", ""),
                 **({"communication": frame.details.get("communication", []),
                     "turn_position": frame.details.get("turn_position")} if serial else {})},
            )
            if turn_finished and not isolated and not serial:
                next_state = self._finish_repeat(db, task, sample, actor_user_id)
        return task, sample, turn_finished, next_state

    def _continue_serial_turn(self, task_id, adapter, actor_user_id):
        try:
            adapter.wait_for_capture_end()
            task, _, profile = self.repository._context(task_id)
            adapter, event = self._start_adapter(task_id, task, profile, continuation=True)
            with self.database.write() as db:
                db.execute("UPDATE acquisition_tasks SET status='pre_excitation',adapter_session_id=?,last_event_json=?,updated_at=? WHERE id=?",
                           (adapter.session_id, _json(event.to_dict()), utc_now(), task_id))
            self._run_serial(task_id, adapter, actor_user_id, monitor=False)
        except DeviceError as exc:
            raise AcquisitionError(exc.code, exc.message, details=exc.details, status_code=exc.status_code) from exc

    def _position_sample_turn(self, task, actor):
        from .turns import context, runtime
        from ..devices import confirm_simulated_turn
        with self.database.read() as db:
            config, state = context(db, task['id'])
            attempt = get_monitoring_state(db, task['id'])['attempt']
        if not config or not config['multiple'] or state['positioned']:
            return
        adapter = self._adapters.get(task['id'])
        if not isinstance(adapter, AcqSimulatorAdapter):
            raise AcquisitionError('acquisition_session_lost', '转角采集会话已丢失，请检查后重新摄谱', status_code=409)
        turn = config['plan'][state['turn_index']]
        try:
            response = confirm_simulated_turn(adapter, turn['angle_deg'], f"acquisition-{task['id']}")
        except DeviceError as exc:
            raise AcquisitionError(exc.code, exc.message, status_code=exc.status_code) from exc
        # Distinct deterministic signals per physical position; these remain simulation evidence.
        source = json.loads(task['simulator_json'])
        event = adapter.start_debug(sample=source['sample'], seed=int(source['seed']) + task['current_repeat_index'] + turn['source_index'] * 1009 + attempt * 65537,
            turn_slot=turn['source_index'], fault_frame=source.get('fault_frame'), correlation_id=f"acquisition-{task['id']}",
            library=replay_request(self.database, task, turn))
        event = _seeded_acquisition_event(event, task=task, phase='burn', frame_index=0, replay=adapter.replay)
        with self.database.write() as db:
            runtime(db, task['id'], positioned=True)
            db.execute('UPDATE acquisition_tasks SET last_event_json=?,adapter_session_id=?,last_message=? WHERE id=?',
                (_json(event.to_dict()), adapter.session_id, f"转角 {turn['angle_deg']:g}° 已到位", task['id']))
            self.repository._message(db, task['id'], 'info', 'sample.turn.positioned', f"转角 {turn['angle_deg']:g}° 已到位", response)
            self.repository._audit(db, actor, 'acquisition.turn.position', task['id'], {**response, 'turn_index': turn['turn_index'], 'repeat_index': task['current_repeat_index']})

    @staticmethod
    def line_location(connection, sample_id, line_id):
        from .turns import line_location
        return line_location(connection, sample_id, line_id)

    @staticmethod
    def band_metadata(connection, sample_id):
        from .turns import decoded_bands
        return decoded_bands(connection, sample_id)

    @staticmethod
    def analysis_sample_options(connection: sqlite3.Connection) -> list[dict[str, Any]]:
        """Return eligible acquisition summaries using the caller's connection."""
        return AcquisitionRepository.analysis_sample_options(connection)

    @staticmethod
    def analysis_sample_inputs(
        connection: sqlite3.Connection, sample_ids: list[int],
    ) -> dict[int, dict[str, Any]]:
        """Read selected samples and their eligibility flags in the caller's transaction."""
        return AcquisitionRepository.analysis_sample_inputs(connection, sample_ids)

    @staticmethod
    def analysis_sample_sources(
        connection: sqlite3.Connection, sample_ids: list[int],
    ) -> list[dict[str, Any]]:
        """Read source identities for an existing analysis, including historical samples."""
        if not sample_ids:
            return []
        placeholders = ",".join("?" for _ in sample_ids)
        rows = connection.execute(
            f"""SELECT s.id, s.task_id, s.sample_name, s.sample_kind,
                       EXISTS(SELECT 1 FROM acquisition_management_tasks m WHERE m.task_id=s.task_id) AS management_sample
                FROM acquisition_samples s
                WHERE s.id IN ({placeholders})""",
            sample_ids,
        )
        sources = {row["id"]: dict(row) | {"management_sample": bool(row["management_sample"])} for row in rows}
        return [sources[sample_id] for sample_id in sample_ids if sample_id in sources]

    def pause(self, task_id: int, actor_user_id: int | None = None) -> dict[str, Any]:
        with self._control_scope(task_id):
            return self._pause(task_id, actor_user_id)

    def _pause(self, task_id: int, actor_user_id: int | None = None) -> dict[str, Any]:
        task, _, profile = self.repository._context(task_id)
        if profile["transport"] == "serial":
            raise AcquisitionError("serial_pause_unsupported", "旧设备协议未提供暂停命令；请使用停止", status_code=409)
        status = str(task["status"])
        if status == "paused":
            return self.repository._task_dict(task_id)
        if status not in {"countdown", "pre_excitation", "burn", "dark"}:
            raise AcquisitionError(
                "acquisition_task_not_pauseable", "当前任务不能暂停", details={"status": status}, status_code=409
            )
        with self.database.write() as db:
            db.execute(
                "UPDATE acquisition_tasks SET status='paused', paused_from=?, last_message=?, updated_at=? WHERE id=?",
                (status, "采集已暂停", utc_now(), task_id),
            )
            self.repository._message(db, task_id, "warning", "task.pause", "采集已暂停", {"from": status})
            self.repository._audit(db, actor_user_id, "acquisition.task.pause", task_id, {"from": status})
        return self.repository._task_dict(task_id)

    def resume(self, task_id: int, actor_user_id: int | None = None) -> dict[str, Any]:
        with self._control_scope(task_id):
            return self._resume(task_id, actor_user_id)

    def _resume(self, task_id: int, actor_user_id: int | None = None) -> dict[str, Any]:
        from .turns import context

        task, _, _ = self.repository._context(task_id)
        status = str(task["status"])
        if status != "paused":
            if status in {"countdown", "pre_excitation", "burn", "dark"}:
                return self.repository._task_dict(task_id)
            raise AcquisitionError(
                "acquisition_task_not_resumable", "当前任务未暂停", details={"status": status}, status_code=409
            )
        with self.database.read() as db:
            _, state = context(db, task_id)
            if get_monitoring_state(db, task_id)['awaiting_intervention']:
                raise AcquisitionError('acquisition_intervention_required', '请先处理等待人工接管的采集尝试', status_code=409)
        if state and state.get('awaiting_turn'):
            raise AcquisitionError('sample_turn_start_required', '请在下一转角控制页开始摄谱', status_code=409)
        target = task["paused_from"] or "burn"
        with self.database.write() as db:
            db.execute(
                "UPDATE acquisition_tasks SET status=?, paused_from=NULL, last_message=?, updated_at=? WHERE id=?",
                (target, "采集已继续", utc_now(), task_id),
            )
            self.repository._message(db, task_id, "info", "task.resume", "采集已继续", {"to": target})
            self.repository._audit(db, actor_user_id, "acquisition.task.resume", task_id, {"to": target})
        return self.repository._task_dict(task_id)

    def intervene(self, task_id: int, action: str, reason: str, actor_user_id: int | None = None) -> dict[str, Any]:
        reason = reason.strip()
        if action not in {'retry', 'accept', 'stop'} or not 1 <= len(reason) <= 200:
            raise AcquisitionError('acquisition_intervention_invalid', '请选择人工接管操作并填写 1–200 字的原因')
        with self._control_scope(task_id):
            return self._intervene(task_id, action, reason, actor_user_id)

    def _intervene(self, task_id, action, reason, actor):
        task, _, profile = self.repository._context(task_id)
        with self.database.read() as db:
            state = get_monitoring_state(db, task_id)
            if task['status'] != 'paused' or not state['awaiting_intervention'] or task['discarded_at']:
                raise AcquisitionError('acquisition_intervention_not_required', '当前任务未等待人工接管', status_code=409)
            _, _, turn_index, _, _ = self._monitor_context(db, task)
            sample = self.repository._current_sample(db, task_id, task['current_repeat_index'])
        if action == 'stop':
            self._close_adapter(task_id, strict=True)
        elif action == 'retry' and self._hardware.for_task(task_id) is None:
            self._hardware.reserve('sample-acquisition', profile, task_id, actor)

        with self.database.write() as db:
            if action == 'accept' and (not state['can_accept'] or not self.repository.attempt_complete(
                    db, task, sample, turn_index, state['attempt'])):
                raise AcquisitionError('acquisition_intervention_frame_incomplete',
                                       '当前尝试含损坏帧或缺少完整采集区间，不能接受', status_code=409)
            label = {'retry': '人工继续重采', 'accept': '人工接受当前完整尝试', 'stop': '人工安全停机'}[action]
            summary = f"{label}：{reason}"
            self._monitor_decision(db, task, turn_index, state, action, summary, actor)
            if action == 'stop':
                summary = f"{state['last_summary']}。{summary}"
                self._safety_stop(db, task, state, actor, summary)
                status = 'stopped'
            elif action == 'retry':
                state['last_summary'] = summary
                self._advance_attempt(db, task, state)
                status = 'pre_excitation'
            else:
                state.update(status='accepted', last_summary=summary)
                status = self._finish_monitored(db, task, sample, turn_index, state, actor)
            save_monitoring_state(db, task_id, state)

        if status in {'pre_excitation', 'burn'}:
            try:
                if status == 'burn':
                    if self._hardware.for_task(task_id) is None:
                        self._hardware.reserve('sample-acquisition', profile, task_id, actor)
                    with self.database.write() as db:
                        db.execute("UPDATE acquisition_tasks SET status='pre_excitation' WHERE id=?", (task_id,))
                self._restart_attempt(task_id, actor)
            except AcquisitionError as exc:
                self._fail_task(task_id, exc.code, exc.message, actor)
                raise
        elif status != 'paused':
            self._close_adapter(task_id)
        return self.repository._task_dict(task_id)

    def stop(self, task_id: int, actor_user_id: int | None = None) -> dict[str, Any]:
        current = self._sequence.cancel(task_id)
        if current is not None:
            self._hardware.request_stop(current)
            return self.get_task(current)
        return self._stop_control(task_id, actor_user_id)

    def _stop_control(self, task_id: int, actor_user_id: int | None = None, *, retry=True) -> dict[str, Any]:
        if self._hardware.request_stop(task_id):
            with self._task_locks_guard:
                lock = self._task_locks.setdefault(task_id, threading.Lock())
            with lock:
                return self._stop(task_id, actor_user_id, retry=retry)
        with self._control_scope(task_id, wait_for_terminal_cleanup=True):
            return self._stop(task_id, actor_user_id, retry=retry)

    def _stop(self, task_id: int, actor_user_id: int | None = None, *, retry=True) -> dict[str, Any]:
        task, _, profile = self.repository._context(task_id)
        status = str(task["status"])
        closed_wait = False
        if status == 'paused':
            from .turns import context
            with self.database.read() as db:
                pending = get_monitoring_state(db, task_id)['awaiting_intervention']
                closed_wait = self._closed_turn_wait(task, context(db, task_id)[1])
            if pending:
                return self._intervene(task_id, 'stop', '用户停止采集', actor_user_id)
        if status in {"completed", "failed", "stopped"}:
            if self._hardware.stop_terminal(task, f"{task['task_kind']}-acquisition", retry=retry):
                return {**self.repository._task_dict(task_id), 'stop_confirmed': True}
            return self.repository._task_dict(task_id)
        if (profile["transport"] == "serial" and task_id not in self._adapters and not closed_wait
                and status in {"countdown", "pre_excitation", "burn", "dark", "paused"}):
            self._fail_task(task_id, "acquisition_session_lost", "真实采集会话已丢失，无法发送结束指令，请检查仪器状态", actor_user_id)
            raise AcquisitionError("acquisition_session_lost", "无法确认仪器已停止，请检查仪器状态", status_code=409)
        try:
            adapter = self._adapters.get(task_id)
            if isinstance(adapter, SerialAcqAdapter):
                try:
                    adapter.stop_debug(correlation_id=f"acquisition-{task_id}")
                except DeviceError:
                    pass  # retain complete queued frames before reporting failure
                while adapter.pending_frames and task_id in self._adapters:
                    self._step(task_id, actor_user_id, single_repeat=True, continue_turn=False)
                if adapter.capture_error:
                    raise adapter.capture_error
                if self.repository._context(task_id)[0]["status"] in {"completed", "between_repeats"}:
                    self._close_adapter(task_id, strict=True)
                    return self.repository._task_dict(task_id)
            self._close_adapter(task_id, strict=True)
        except DeviceError as exc:
            self._fail_task(task_id, exc.code, exc.message, actor_user_id)
            raise AcquisitionError(exc.code, exc.message, details=exc.details, status_code=409) from exc
        with self.database.write() as db:
            db.execute(
                "UPDATE acquisition_tasks SET status='stopping', last_message=?, updated_at=? WHERE id=?",
                ("正在停止采集", utc_now(), task_id),
            )
            current = db.execute(
                "SELECT id FROM acquisition_samples WHERE task_id=? AND status='collecting' ORDER BY repeat_index DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            if current is not None:
                db.execute(
                    (
                        "UPDATE acquisition_samples SET status='stopped', failure_code='stopped', "
                        "failure_message='用户停止采集', updated_at=? WHERE id=?"
                    ),
                    (utc_now(), current["id"]),
                )
            db.execute(
                "UPDATE acquisition_tasks SET status='stopped', completed_at=?, last_message=?, updated_at=? WHERE id=?",
                (utc_now(), "采集已停止，已收帧保留", utc_now(), task_id),
            )
            self.repository._message(db, task_id, "warning", "task.stop", "采集已停止，已收帧保留", {})
            self.repository._audit(db, actor_user_id, "acquisition.task.stop", task_id, {"from": status})
        self._close_adapter(task_id)
        return self.repository._task_dict(task_id)

    def list_tasks(self, limit: int = 50, *, task_kind: str | None = None,
                   include_discarded: bool = True, offset: int = 0, search: str | None = None,
                   sample_session_id: str | None = None) -> list[dict[str, Any]]:
        tasks = self.repository.list_tasks(limit, task_kind=task_kind, include_discarded=include_discarded,
                                           offset=offset, search=search, sample_session_id=sample_session_id)
        for task in tasks:
            if (current := self._sequence.current(task['id'])) is not None:
                task['active_capture_id'] = current
            plan = task.get('turns') or task.get('capture_turn')
            if plan:
                task['position_controlled'] = requires_motor(self.database, task['profile'], multiple=plan['multiple'])
        return tasks

    def options(self) -> dict[str, Any]:
        return self.repository.options()

    def check_session_number(self, name: str, confirmed_existing_task_id: int | None = None) -> None:
        # Reject duplicate numbers before any physical test. Creation checks again in its write transaction.
        with self.database.read() as db:
            self.repository.check_session_number(db, name, confirmed_existing_task_id)

    def create_task(self, payload: dict[str, Any], actor_user_id: int | None = None, *, connection=None,
                    capture_turn=None, check_session_number=False, confirmed_existing_task_id=None) -> dict[str, Any]:
        # Session membership is server-owned. An explicitly confirmed duplicate number starts a new batch.
        excitation = dict(payload.get('excitation_conditions') or {})
        excitation.pop('sample_session_id', None)
        if check_session_number:
            excitation['sample_session_id'] = uuid4().hex
        payload = {**payload, 'excitation_conditions': excitation}
        return self.repository.create_task(payload, actor_user_id, connection=connection, capture_turn=capture_turn,
                                           check_session_number=check_session_number,
                                           confirmed_existing_task_id=confirmed_existing_task_id)

    def prepare_queued_sample(self, task_id: int, selection: dict[str, Any], actor_user_id: int) -> dict[str, Any]:
        with self.database.write() as db:
            db.execute('BEGIN IMMEDIATE')
            source = self.repository._task_dict(task_id, db)
            if (source['task_kind'] != 'sample' or source['sample_kind'] == 'preheat' or source['discarded_at']
                    or not {'sample', 'seed'}.issubset(source['simulator'])):
                raise AcquisitionError('sample_source_invalid', '请选择正式样品摄谱任务', status_code=409)
            draft_id = self.repository.prepare_queued_sample(db, source, selection, actor_user_id)
        return self.get_task(draft_id)

    def _require_continuation_idle(self) -> None:
        ownership = self._hardware.ownership.snapshot()
        if (self._adapters or self.capture_is_active()
                or ownership and ownership['state'] != 'connected'):
            raise AcquisitionError('acquisition_task_busy', '请先完成停机再继续摄谱', status_code=409)

    def prepare_unnamed_sample(self, task_id: int, actor_user_id: int, *,
                               cleared_after_task_id: int | None = None) -> dict[str, Any]:
        """Prepare one unbound draft after a completed temporary shot or an explicit queue clear."""
        with self.database.write() as db:
            db.execute('BEGIN IMMEDIATE')
            source = self.repository._task_dict(task_id, db)
            if cleared_after_task_id is not None:
                eligible = (source['queue_id'] is not None and source['status'] in
                            {'draft', 'between_repeats', 'completed', 'stopped', 'failed'})
            else:
                eligible = (source['queue_id'] is None and source['naming_mode'] == 'post'
                            and source['status'] == 'completed' and bool(source['samples']))
            if (source['task_kind'] != 'sample' or source['sample_kind'] == 'preheat' or source['discarded_at']
                    or not eligible or any(sample['discarded'] for sample in source['samples'])
                    or not source['excitation_condition'].get('sample_session_id')):
                raise AcquisitionError('unnamed_sample_source_invalid', '请先完成临时摄谱或清除待测样号', status_code=409)
            self._require_continuation_idle()
            draft_id = self.repository.prepare_unnamed_sample(db, source, actor_user_id, cleared_after_task_id)
        return self.get_task(draft_id)

    def retest(self, task_id: int, actor_user_id: int | None = None) -> dict[str, Any]:
        """Create an independent draft for the same sample or the entire evaporation group."""
        return self._copy_capture_group(task_id, actor_user_id, band_name=None)

    def next_band(self, task_id: int, band_name: str, actor_user_id: int | None = None) -> dict[str, Any]:
        """Prepare one new evaporation band, without probing the port or starting exposure."""
        return self._copy_capture_group(task_id, actor_user_id, band_name=band_name)

    def _copy_capture_group(self, task_id: int, actor_user_id: int | None, *, band_name: str | None) -> dict[str, Any]:
        # Read the source and write the new drafts in one transaction. A monitor may
        # still hold its command lock briefly after it has committed the failure.
        with self.database.write() as db:
            db.execute('BEGIN IMMEDIATE')
            source = self.repository._task_dict(task_id, db)
            ids = [item['id'] for item in source.get('capture_turns', [])] or [task_id]
            tasks = [self.repository._context(identifier, db)[0] for identifier in ids]
            if any(item['discarded_at'] for item in tasks):
                raise AcquisitionError('acquisition_task_discarded', '该摄谱任务已删除', status_code=409)
            if band_name is not None:
                if (task_id not in ids or not source.get('capture_turns')
                        or any(t['task_kind'] != 'evaporation' or t['sample_kind'] != 'evaporation'
                               or t['status'] != 'completed' for t in tasks)):
                    raise AcquisitionError('evaporation_next_band_invalid', '请完成本组所有转角后再摄下一条蒸发谱带', status_code=409)
                self._require_continuation_idle()
            elif (task_id not in ids or source['sample_kind'] == 'preheat'
                    or not any(item['status'] in {'stopped', 'failed'} for item in tasks)
                    or any(item['status'] not in {'draft', 'completed', 'stopped', 'failed'} for item in tasks)):
                raise AcquisitionError('acquisition_retest_invalid', '仅可重测已停止或失败的正式摄谱任务', status_code=409)
            if any(i in self._adapters or self._hardware.for_task(i) or self._sequence.current(i) for i in ids):
                raise AcquisitionError('acquisition_task_busy', '请先完成停机再重测', status_code=409)
            name = source['name']
            if band_name is None:
                suffix = f"_重测{db.execute('SELECT MAX(id)+1 FROM acquisition_tasks').fetchone()[0]}"
                name = name[:120 - len(suffix)] + suffix
            if source['task_kind'] == 'sample':
                self._check_queue_sample(source)
                session_id = source['excitation_condition'].get('sample_session_id')
                # If the response was lost, reopening the newer attempt is the only safe way to resume.
                if session_id:
                    newer = db.execute(
                        "SELECT id FROM acquisition_tasks WHERE id>? AND task_kind='sample' AND sample_kind!='preheat' "
                        "AND queue_item_id IS ? AND discarded_at IS NULL "
                        "AND json_extract(excitation_condition_json, '$.sample_session_id')=? ORDER BY id DESC LIMIT 1",
                        (task_id, source['queue_item_id'], session_id)).fetchone()
                    if newer:
                        raise AcquisitionError('sample_retest_exists', '已有重测任务，请从任务列表打开后核对',
                                               details={'task_id': newer['id']}, status_code=409)
                self.repository.check_session_number(db, name)
            group = uuid4().hex
            drafts = [self.repository.create_retest(db, i, name, group, actor_user_id, band_name=band_name) for i in ids]
        return self.get_task(drafts[0])

    def preheat(self, task_id: int, actor_user_id: int | None = None, *, turn_index: int | None = None) -> dict[str, Any]:
        """Run one independent warm-up without consuming a formal sample or repeat."""
        with self._control_scope(task_id):
            source = self.repository._task_dict(task_id)
            if source["discarded_at"]:
                raise AcquisitionError("acquisition_task_discarded", "该摄谱任务已删除", status_code=409)
            if source["status"] not in {"draft", "between_repeats", "completed", "failed", "stopped"}:
                raise AcquisitionError("acquisition_task_busy", "当前摄谱尚未结束，不能预热", status_code=409)
            parent_id = source["excitation_condition"].get("preheat_source_task_id", task_id)
            capture_turn = source.get('capture_turn')
            payload = {key: source[key] for key in (
                "task_kind", "device_profile_id", "ccd_layout_id", "ccd_indices", "method_id", "method_version",
                "burn_frame_count", "dark_frame_count", "countdown_seconds", "pre_excitation_seconds",
                "sampling_period_seconds", "burn_cycle_seconds", "dark_cycle_seconds",
            )}
            if turn_index is not None:
                turns = source.get('turns') or {}
                turn = next((item for item in turns.get('plan', []) if item['turn_index'] == turn_index), None)
                if turn is None:
                    raise AcquisitionError('sample_turn_invalid', '任务没有指定的转角')
                payload['ccd_indices'] = turn['ccd_indices']
                capture_turn = {'turn_index': turn_index, 'angle_deg': turn['angle_deg'], 'multiple': turns['multiple']}
            payload.update(name=f"预热 · {source['name']}"[:120], sample_name="预热样品", sample_kind="preheat",
                           repeat_count=1, storage_mode="full_interval",
                           excitation_conditions={"preheat_source_task_id": parent_id},
                           simulator_sample=source["simulator"].get("sample", "280-288.acq"),
                           seed=source["simulator"].get("seed", 0))
            warmup = self.repository.create_task(payload, actor_user_id, source_task=source, capture_turn=capture_turn)
            return self.start(warmup["id"], actor_user_id)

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
        evidence: bool = False,
    ) -> list[dict[str, Any]]:
        return self.repository.frames(task_id, repeat_index=repeat_index, phase=phase, ccd_index=ccd_index, evidence=evidence,
                                      include_points=include_points, turn_index=turn_index, frame_index=frame_index)

    def measurement_frames(self, db, task_id, repeat_index, turn_index, **filters):
        return self.repository.measurement_frames(db, task_id, repeat_index, turn_index, **filters)

    @staticmethod
    def measurement_interval(task, burns, darks):
        from .codec import _pack_uint16, _unpack_float32, average_points

        count = len(burns[0])
        mean = average_points([_pack_uint16(points) for points in burns], [_pack_uint16(points) for points in darks],
                              count, burn_cycle_seconds=task['burn_cycle_seconds'], dark_cycle_seconds=task['dark_cycle_seconds'])
        return _unpack_float32(mean, count)

    def analysis(self, task_id: int, repeat_index: int | None = None) -> dict[str, Any]:
        return self.repository.analysis(task_id, repeat_index)

    def mark_interval(self, task_id: int, payload: dict[str, Any], actor_user_id: int | None = None) -> dict[str, Any]:
        return self.repository.mark_interval(task_id, payload, actor_user_id)

    def rename(
        self, task_id: int, sample_id: int, post_name: str, actor_user_id: int | None = None,
        *, name_length: int | None = None
    ) -> dict[str, Any]:
        with self._control_scope(task_id):
            return self.repository.rename(task_id, sample_id, post_name, actor_user_id, name_length=name_length)

    def band(self, sample_id: int, ccd_index: int | None = None, include_points: bool = False) -> list[dict[str, Any]]:
        return self.repository.band(sample_id, ccd_index, include_points)

    spectrum_index_sql = staticmethod(AcquisitionRepository.spectrum_index_sql)

    def spectrum_records(self) -> list[dict[str, Any]]:
        return self.repository.spectrum_records()

    def sample_identity(self, sample_id: int) -> dict[str, Any]:
        with self.database.read() as db:
            row=db.execute('SELECT id,task_id,sample_name,repeat_index FROM acquisition_samples WHERE id=?',(sample_id,)).fetchone()
            if row is None:
                raise AcquisitionError('acquisition_sample_not_found','采集样品不存在',status_code=404)
            return dict(row)

    def spectrum_snapshot(self, sample_id: int, *, include_frames: bool = False, band_position: int | None = None) -> dict[str, Any]:
        from ..devices import DeviceService
        snapshot = self.repository.spectrum_snapshot(sample_id, include_frames=include_frames, band_position=band_position)
        sample = snapshot['sample']
        turn = json.loads(sample.get('capture_turn_json') or 'null')
        if sample['task_kind'] == 'evaporation' and turn and turn.get('multiple'):
            # 蒸发各角度是独立任务，按采集时的方法版本复用摄谱页的谱线和标定。
            from .observations import CaptureObservation
            with self.database.read() as db:
                observation = CaptureObservation(self, db, sample['task_id'], turn['turn_index'])
                snapshot['capture_turn'] = {**turn, **observation.method_lines()}
        source_layout = json.loads(snapshot['sample']['simulator_json'] or '{}').get('source_layout') or {}
        snapshot['point_width_um'] = source_layout.get('point_width') or DeviceService(self.database).profile(snapshot['sample']['device_profile_id'])['point_width_um']
        return snapshot

    def intensity_snapshot(
        self, connection: sqlite3.Connection, sample_id: int, *, include_frames: bool = False,
    ) -> dict[str, Any]:
        """Read verified, finalized intensity data in the caller's transaction."""
        snapshot = self.repository.spectrum_snapshot(sample_id, include_frames=include_frames, connection=connection)
        plan = snapshot['turns']
        if plan and plan['multiple']:
            expected = {(turn['turn_index'], turn['angle_deg'], ccd, turn['geometry']['points_per_ccd'])
                        for turn in plan['plan'] for ccd in turn['ccd_indices']}
            actual = {(band['turn_index'], band['angle_deg'], band['ccd_index'], band['points_count'])
                      for band in snapshot['bands']}
            if actual != expected:
                raise AcquisitionError('acquisition_band_integrity_failed', '样品谱带与采集转角计划不一致', status_code=409)
        return snapshot

    def spectrum_interval(self, sample_id: int, interval: tuple[int, int], *, band_position: int | None = None) -> dict[int | tuple[int, int], dict]:
        """Read an exposure view through the acquisition boundary; stored bands remain immutable."""
        snapshot = self.spectrum_snapshot(sample_id)
        bands = snapshot['bands']
        if band_position is not None:
            if not 0 <= band_position < len(bands) or bands[band_position]['storage_mode'] != 'full_interval':
                raise AcquisitionError('analysis_interval_frames_missing', '当前 CCD 没有可用于观察的全时帧')
            bands = [bands[band_position]]
        with self.database.read() as db:
            return {(band.get('turn_index', 0), band['ccd_index']) if (snapshot.get('turns') or {}).get('multiple') else band['ccd_index']:
                    self.interval_band(db, sample_id, band["ccd_index"], interval, turn_index=band.get('turn_index'),
                                       allow_single_frame=band_position is not None)
                    for band in bands}

    def get_task(self, task_id: int, *, include_points: bool = False) -> dict[str, Any]:
        task = self.repository._task_dict(task_id, include_points=include_points)
        current = self._sequence.current(task_id)
        if current is not None:
            task['active_capture_id'] = current
        plan = task.get('turns') or task.get('capture_turn')
        if plan:
            task['position_controlled'] = requires_motor(self.database, task['profile'], multiple=plan['multiple'])
        adapter = self._adapters.get(task_id)
        if isinstance(adapter, SerialAcqAdapter) and adapter.capture_phase == 'turning':
            task['last_message'] = '正在定位转角'
        return task

    def measurement_snapshot(self, task_id: int) -> dict[str, Any]:
        return self.repository.measurement_snapshot(task_id)

    def _discard_samples(self, db: sqlite3.Connection, task: sqlite3.Row, reason: str,
                         actor_user_id: int | None, *, allow_empty: bool = False) -> bool:
        task_id = task["id"]
        samples = db.execute("SELECT * FROM acquisition_samples WHERE task_id=?", (task_id,)).fetchall()
        if not samples and not allow_empty:
            raise AcquisitionError("sample_discard_empty", "尚未开始摄谱，没有可删除样品", status_code=409)
        changed = False
        for sample in samples:
            if db.execute("SELECT 1 FROM acquisition_sample_disposals WHERE sample_id=?", (sample["id"],)).fetchone():
                continue
            try:
                db.execute("INSERT INTO acquisition_sample_disposals VALUES (?,?,?,?)",
                           (sample["id"], reason, actor_user_id, utc_now()))
            except sqlite3.IntegrityError as exc:
                if "sample used in prepared collection" in str(exc):
                    raise AcquisitionError("sample_used_in_prepared_collection", "样品已收入预备摄谱输出集，请在该输出集中处理",
                                           status_code=409) from exc
                if "sample already analyzed" not in str(exc):
                    raise
                raise AcquisitionError("sample_already_analyzed", "样品已被分析引用，请在重复性质控中剔除", status_code=409) from exc
            self.repository._audit(db, actor_user_id, "acquisition.sample.discard", sample["id"],
                                   {"task_id": task_id, "reason": reason, "result_sha256": sample["result_sha256"]})
            changed = True
        if changed and task["queue_id"] is not None:
            self.sample_queues.release_acquisition(task["queue_id"], task["queue_item_id"], task["result_sha256"], connection=db)
        return bool(samples)

    def discard_session(self, task_id: int, actor_user_id: int, *, completed_evaporation_only: bool = False) -> None:
        with self.database.read() as db:
            task, _, _ = self.repository._context(task_id, db)
            turn = json.loads(task["excitation_condition_json"] or "{}").get("capture_turn")
            if (completed_evaporation_only and task["task_kind"] != "evaporation") or (turn and task["sample_kind"] == "preheat"):
                raise AcquisitionError("acquisition_task_not_found", "摄谱任务不存在", status_code=404)
            members = self.repository.capture_turn_members(db, turn) if turn else [task]
        ids = [member["id"] for member in members]
        if not ids:
            raise AcquisitionError("acquisition_task_not_found", "摄谱任务不存在", status_code=404)
        idle = {"draft", "between_repeats", "completed", "stopped", "failed"}
        with ExitStack() as locks:
            for identifier in ids:
                locks.enter_context(self._control_scope(identifier))
            with self.database.write() as db:
                db.execute("BEGIN IMMEDIATE")
                tasks = [self.repository._context(identifier, db)[0] for identifier in ids]
                if completed_evaporation_only and any(item["status"] != "completed" for item in tasks):
                    raise AcquisitionError("evaporation_session_incomplete", "只能删除已完成的蒸发摄谱任务", status_code=409)
                if any(item["status"] not in idle or self._adapters.get(item["id"]) is not None for item in tasks):
                    raise AcquisitionError("acquisition_task_busy", "请先完成或停止当前摄谱，再删除任务", status_code=409)
                if db.execute("""SELECT 1 FROM acquisition_tasks WHERE sample_kind='preheat'
                    AND status NOT IN ('draft','between_repeats','completed','stopped','failed')
                    AND json_extract(excitation_condition_json, '$.preheat_source_task_id') IN
                      (SELECT value FROM json_each(?)) LIMIT 1""", (_json(ids),)).fetchone():
                    raise AcquisitionError("acquisition_task_busy", "请先完成或停止当前预热，再删除任务", status_code=409)
                for item in tasks:
                    if item["discarded_at"]:
                        continue
                    had_samples = self._discard_samples(db, item, "从摄谱任务列表删除", actor_user_id, allow_empty=True)
                    if not had_samples and item["queue_id"] is not None:
                        db.execute("UPDATE acquisition_tasks SET queue_id=NULL, queue_item_id=NULL WHERE id=?", (item["id"],))
                    db.execute("UPDATE acquisition_tasks SET discarded_at=? WHERE id=?", (utc_now(), item["id"]))
                    self.repository._audit(db, actor_user_id, "acquisition.task.discard", item["id"],
                                           {"status": item["status"], "queue_id": item["queue_id"], "queue_item_id": item["queue_item_id"]})

    def discard(self, task_id: int, reason: str, actor_user_id: int | None = None) -> dict[str, Any]:
        reason = reason.strip()
        if not reason:
            raise AcquisitionError("sample_discard_reason_missing", "删除异常样品必须说明原因")
        with self._control_scope(task_id):
            # 删除标记与队列解绑一起提交，实体和帧保留供审计；已被分析引用的样品会拒绝删除。
            # 在任务控制锁内处置异常样品，删除后的样品不得再改名或用作正式结果。
            with self.database.write() as db:
                task, _, _ = self.repository._context(task_id, db)
                self._discard_samples(db, task, reason, actor_user_id)
                if task["status"] not in {"completed", "failed", "stopped"}:
                    db.execute("UPDATE acquisition_tasks SET status='stopped', completed_at=?, updated_at=? WHERE id=?", (utc_now(), utc_now(), task_id))
                    db.execute("UPDATE acquisition_samples SET status='stopped', updated_at=? WHERE task_id=? AND status='collecting'", (utc_now(), task_id))
                db.execute("UPDATE acquisition_tasks SET last_message=?, updated_at=? WHERE id=?", (f"异常样品已删除：{reason}", utc_now(), task_id))
                self.repository._message(db, task_id, "warning", "sample.discard", "异常样品已删除，原始帧保留供审计", {"reason": reason})
            # 处置提交后关闭仍保留的采集适配器，再读取服务确认后的任务详情。
            self._close_adapter(task_id)
            return self.repository._task_dict(task_id)

    @staticmethod
    def management_task_ids(db: sqlite3.Connection) -> set[int]:
        return {int(row[0]) for row in db.execute('SELECT task_id FROM acquisition_management_tasks')}
