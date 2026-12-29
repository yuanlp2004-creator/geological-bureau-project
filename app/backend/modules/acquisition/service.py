from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, replace
from functools import partial
from typing import Any, Literal
from uuid import uuid4

from ...db import Database, utc_now
from ..methods import OpticalCatalog
from ..devices import (
    AcqSimulatorAdapter,
    AcquisitionState as DeviceAcquisitionState,
    CaptureDevice,
    CaptureSequence,
    DeviceError,
    DeviceEvent,
    DeviceProfiles,
    SerialAcqAdapter,
    create_device_adapter,
    monitor_capture,
    prepare_motor_turn,
    requires_motor,
)
from .execution import (
    AttemptAction,
    StepAction,
    plan_step,
    resolve_attempt,
    serial_countdown_finished,
)
from .monitoring_repository import (
    active_attempt_state,
    get_monitoring_state,
    monitoring_config,
    save_monitoring_state,
)
from .drafts import AcquisitionDrafts
from .frame_store import attempt_complete, store_damaged
from .progress import CaptureProgress
from .records import CaptureRecords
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
        from ..devices import DeviceService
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
            item = next((item for item in queue['items'] if self.sample_queues.pending(item)), None)
            if not item:
                if any(not row['spectrum_hash'] and row['pre_name'] and not row['repeats'] for row in queue['items']):
                    raise AcquisitionError('sample_queue_exhausted', '没有待测样品，0 次的样号已跳过，请在预录样号中修改重复次数')
                raise AcquisitionError('sample_queue_exhausted', '当前样号表没有待测样品，请先在预录样号中录入')
            selection = {
                'queue': {'id': queue['id'], 'name': queue['name'], 'name_length': queue['name_length']},
                'item': {'id': item['id'], 'name': item['post_name'] or item['pre_name'], 'repeats': item['repeats']},
            }
        from ..methods import MethodDomainError
        with self.database.read() as db:
            if use_queue:
                self.repository.require_queue_available(db, selection['item']['id'])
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

    interval_band = staticmethod(CaptureRecords.interval_band)
    spectral_quality = staticmethod(CaptureRecords.spectral_quality)

    def __init__(self, database: Database, *, exit_gate=None, on_frame_saved=None, on_serial_notice=None,
                 ownership=None, handoff=None, on_work_file=None):
        self.database = database
        self._adapters: dict[int, AcqSimulatorAdapter | SerialAcqAdapter] = {}
        self._task_locks: dict[int, threading.Lock] = {}
        self._task_locks_guard = threading.Lock()
        self._starting_queue_items: set[int] = set()
        self._serial_steps: set[int] = set()
        self.repository = AcquisitionRepository(database)
        self.sample_queues = self.repository.sample_queues
        self._drafts = AcquisitionDrafts(self.repository)
        self._progress = CaptureProgress(self.repository)
        self.records = CaptureRecords(self.repository)
        self._exit_gate = exit_gate
        self._on_frame_saved = on_frame_saved
        self._on_serial_notice = on_serial_notice
        self._on_work_file = on_work_file
        self._sequence = CaptureSequence(AcquisitionError, exit_gate)
        self._hardware = CaptureDevice("acquisition", ("sample-acquisition", "evaporation-acquisition"),
                                       self._adapters, self._task_locks, ownership, handoff, exit_gate, AcquisitionError)

    @contextmanager
    def _control_scope(self, task_id: int, *, wait_for_terminal_cleanup: bool = False,
                       serial_step: bool = False, starting: bool = False):
        with self._task_locks_guard:
            lock = self._task_locks.setdefault(task_id, threading.Lock())
            acquired = lock.acquire(blocking=False)
            finishing = not acquired and starting and task_id in self._serial_steps and task_id not in self._adapters
            if acquired and serial_step:
                self._serial_steps.add(task_id)
        repeat = None
        if finishing:
            # The monitor closes the port and commits the repeat before it finishes
            # reading the result. Never queue a start behind another user command.
            task, _, _ = self.repository._context(task_id)
            if task['status'] == 'between_repeats':
                repeat = task['current_repeat_index']
                acquired = lock.acquire(timeout=0.25)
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
            if repeat is not None:
                current, _, _ = self.repository._context(task_id)
                if (current['status'] != 'between_repeats' or current['current_repeat_index'] != repeat
                        or task_id in self._adapters):
                    raise AcquisitionError('acquisition_task_busy', '摄谱轮次已变化，请刷新任务', status_code=409)
            yield
        finally:
            with self._task_locks_guard:
                if serial_step:
                    self._serial_steps.discard(task_id)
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

    @staticmethod
    def _verify_resume_profile(db, task, profile):
        """A current profile cannot prove which port an older task used."""
        if not json.loads(task["excitation_condition_json"] or "{}").get("_capture_profile"):
            event = json.loads(task["last_event_json"] or "{}")
            details = event.get("details") or {}
            if (profile["transport"] == "serial"
                    or details.get("transport") not in (None, profile["transport"])
                    or details.get("mirror") not in (None, bool(profile["mirror"]))):
                raise AcquisitionError("device_profile_unverified",
                                       "旧任务缺少可核对的设备档案，请检查原始记录并新建摄谱任务", status_code=409)
        try:
            DeviceProfiles(db).snapshot_for_start(profile)
        except DeviceError as exc:
            raise AcquisitionError(exc.code, exc.message, details=exc.details, status_code=exc.status_code) from exc

    def _start_context(self, task_id, actor):
        # Check before reserving the instrument or handing off an alignment session.
        task, _, profile = self.repository._context(task_id)
        if task["status"] in {"between_repeats", "paused"}:
            try:
                with self.database.read() as db:
                    self._verify_resume_profile(db, task, profile)
            except AcquisitionError as exc:
                if task["status"] == "between_repeats" and exc.code == "device_profile_unverified":
                    # No safe path to another repeat. Preserve completed samples
                    # and let the operator prepare a separate retest.
                    self._fail_task(task_id, exc.code, exc.message, actor)
                raise
        return task, profile

    def _start_adapter(self, task_id: int, task: sqlite3.Row, profile: sqlite3.Row, *,
                       next_repeat=False, continuation=False, band_name=None) -> tuple[AcqSimulatorAdapter | SerialAcqAdapter, Any]:
        self._hardware.starting(task_id, profile)
        from .turns import context
        with self.database.read() as db:
            if next_repeat or continuation:
                # A saved snapshot describes past measurements. Before reusing
                # the device, verify it is still enabled with the same settings.
                self._verify_resume_profile(db, task, profile)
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
                    sample_capture=task["task_kind"] == "sample" and task["sample_kind"] != "preheat",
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
                event = replace(event, details={**event.details, "turn_position": position})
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

    @staticmethod
    def uses_device_profile(connection: sqlite3.Connection, profile_id: int) -> bool:
        return connection.execute(
            "SELECT 1 FROM acquisition_tasks WHERE device_profile_id=? AND discarded_at IS NULL "
            "AND status NOT IN ('draft', 'stopped', 'failed', 'completed') LIMIT 1", (profile_id,)
        ).fetchone() is not None

    def fail_interrupted_captures(self) -> None:
        for task_id in self._pending_capture_ids():
            self._fail_task(task_id, 'acquisition_interrupted', '本地服务中断，摄谱未完成，已收数据保留')

    def start(self, task_id: int, actor_user_id: int | None = None, *, turn_index: int | None = None,
              single_turn: bool = False, _sequence=False, band_name: str | None = None) -> dict[str, Any]:
        with self._control_scope(task_id, starting=True):
            if not _sequence and self._sequence.current(task_id) is not None:
                raise AcquisitionError('capture_sequence_busy', '当前任务正在执行连续摄谱', status_code=409)
            if _sequence and self._sequence.cancelled(task_id):
                raise AcquisitionError('capture_sequence_cancelled', '连续摄谱已停止', status_code=409)
            task, profile = self._start_context(task_id, actor_user_id)
            with self._queue_start(task['queue_item_id']):
                with self._hardware.startup(f"{task['task_kind']}-acquisition", profile, task_id,
                                            actor_user_id, sequence=_sequence):
                    return self._start(task_id, actor_user_id, turn_index=turn_index, single_turn=single_turn, band_name=band_name)

    @contextmanager
    def _queue_start(self, item_id):
        # Two existing drafts may be started together before either status is committed.
        if item_id is None:
            yield
            return
        with self._task_locks_guard:
            if item_id in self._starting_queue_items:
                raise AcquisitionError('queue_item_in_progress', '另一任务正在启动此样号，请刷新后核对', status_code=409)
            self._starting_queue_items.add(item_id)
        try:
            yield
        finally:
            with self._task_locks_guard:
                self._starting_queue_items.discard(item_id)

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
                                    profile=self._start_context(task_id, actor_user_id)[1], actor=actor_user_id,
                                    all_members=[item['id'] for item in members] if members else None,
                                    start=lambda i: self.start(i, actor_user_id, turn_index=turn_index, _sequence=True, band_name=band_name),
                                    step=lambda i: self.step(i, actor_user_id, single_repeat=True),
                                    get_task=self.get_task, stop=lambda i: self._stop_control(i, actor_user_id, retry=False),
                                    fail=lambda i, code, message: self._fail_task(i, code, message, actor_user_id))

    @staticmethod
    def queue_name_locked(connection: sqlite3.Connection, item_id: int) -> bool:
        """A completed capture owns post-naming of its surviving repeats and queue entry."""
        return AcquisitionRepository.queue_name_locked(connection, item_id)

    def _start(self, task_id: int, actor_user_id: int | None = None, *, turn_index: int | None = None,
               single_turn: bool = False, band_name: str | None = None) -> dict[str, Any]:
        from .turns import context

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
            self.repository.check_queue_sample(task)
        if awaiting:
            try:
                adapter, _ = self._start_adapter(task_id, task, profile, continuation=True)
            except AcquisitionError as exc:
                self._fail_task(task_id, exc.code, exc.message, actor_user_id)
                raise
            self._progress.begin_turn(task_id, adapter.session_id, expected, actor_user_id, single_turn=single_turn)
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
        self._progress.start(task, adapter.session_id, event, actor_user_id, profile=profile,
                             single_turn=single_turn, band_name=band_name)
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

    def _close_adapter(self, task_id: int, *, strict=False, retain=False, retry=False) -> None:
        self._hardware.close(task_id, strict=strict, retain=retain, retry=retry)

    def _begin_next_repeat(self, task_id: int, actor_user_id: int | None = None, *, single_turn: bool = False) -> None:
        task, _, profile = self.repository._context(task_id)
        adapter, event = self._start_adapter(task_id, task, profile, next_repeat=True)
        self._progress.begin_repeat(task_id, adapter.session_id, event, actor_user_id, single_turn=single_turn)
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
        self._progress.fail(task_id, code, message, actor_user_id, event=event)

    def step(self, task_id: int, actor_user_id: int | None = None, *, single_repeat: bool = False,
             _serial_adapter=None) -> dict[str, Any]:
        with self._control_scope(task_id, serial_step=_serial_adapter is not None):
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
            points = OpticalCatalog(db).points_per_ccd(task["ccd_layout_id"])
        return settings, binding, turn_index, ccds, points

    def _restart_attempt(self, task_id, actor):
        task, _, profile = self.repository._context(task_id)
        adapter, event = self._start_adapter(task_id, task, profile, continuation=True)
        with self.database.write() as db:
            db.execute('UPDATE acquisition_tasks SET adapter_session_id=?,last_event_json=?,updated_at=? WHERE id=?',
                       (adapter.session_id, _json(event.to_dict()), utc_now(), task_id))
        self._run_serial(task_id, adapter, actor)

    def _resolve_attempt(self, task, sample, settings, turn_index, actor, *, damaged=False, allow_restart=True):
        task_id = task['id']
        with self.database.read() as db:
            state = active_attempt_state(db, task_id)
            complete = not damaged and attempt_complete(db, task, sample, turn_index, state['attempt'])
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
                if not anomalies and not state.get('observation', {}).get('compensated'):
                    state.update(status='normal', last_anomalies=[], last_summary=None, observation={})
                summary = state['last_summary'] or '采集帧完整，已确认本次摄谱'
                self._progress.monitor_decision(db, task, turn_index, state, action.value, summary, actor)
                return self._progress.finish_monitored(db, task, sample, turn_index, state, actor)

        retry = action is AttemptAction.RETRY
        manual = action is AttemptAction.MANUAL
        try:
            self._close_adapter(task_id, strict=True, retain=retry or manual)
        except DeviceError as exc:
            summary = f"{state['last_summary']}。仪器停止未确认：{exc.message}"
            with self.database.write() as db:
                state.update(status='stop_unconfirmed', last_summary=summary)
                self._progress.monitor_decision(db, task, turn_index, state, 'stop', summary, actor)
                save_monitoring_state(db, task_id, state)
            self._fail_task(task_id, exc.code, summary, actor)
            return 'failed'

        with self.database.write() as db:
            if retry:
                summary = f"{state['last_summary']}。开始第 {state['retry_count'] + 1}/{limit} 次自动重采"
                self._progress.monitor_decision(db, task, turn_index, state, 'retry', summary, actor)
                state['last_summary'] = summary
                self._progress.advance_attempt(db, task, state)
                status = 'pre_excitation'
            elif manual:
                reason = None if complete else '当前尝试含损坏帧或缺少完整采集区间，只能重采或安全停机'
                summary = f"{state['last_summary']}。等待人工接管"
                state.update(status='manual', awaiting_intervention=True, can_accept=complete,
                             accept_blocked_reason=reason, last_summary=summary)
                self._progress.monitor_decision(db, task, turn_index, state, 'manual', summary, actor)
                db.execute("UPDATE acquisition_tasks SET status='paused',paused_from=NULL,adapter_session_id=NULL,"
                           'last_message=?,updated_at=? WHERE id=?', (summary, utc_now(), task_id))
                status = 'paused'
            else:
                summary = f"{state['last_summary']}。{'自动重采次数已耗尽，' if limit and allow_restart else ''}已安全停机"
                self._progress.monitor_decision(db, task, turn_index, state, 'stop', summary, actor)
                status = 'failed' if action is AttemptAction.FAIL else 'stopped'
                self._progress.safety_stop(db, task, state, actor, summary, status=status)
            save_monitoring_state(db, task_id, state)
        if retry:
            self._restart_attempt(task_id, actor)
        return status

    def _monitor_fault(self, task, sample, request, event, actor, *, allow_restart):
        self._progress.save_fault(task, sample, request, event, actor)
        task_id = task["id"]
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
            self._progress.tick_countdown(task)
            return self.repository._task_dict(task_id)
        if action is StepAction.START_REPEAT:
            task, profile = self._start_context(task_id, actor_user_id)
            self.repository.check_queue_sample(task)
            with self._hardware.startup(f"{task['task_kind']}-acquisition", profile, task_id,
                                        actor_user_id, sequence=False):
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
            self._progress.save_pre_excitation(task, sample)
            return self.repository._task_dict(task_id)
        if action is StepAction.READ_INITIAL_SIMULATION:
            request = replace(request, frame_index=0)

        try:
            if action is StepAction.READ_SERIAL:
                self._progress.record_serial_position(task, adapter.turn_position, actor_user_id)
                frame = self._read_serial_frame(adapter, request)
                if frame is None:
                    if serial_countdown_finished(status, adapter.capture_phase):
                        self._progress.save_serial_countdown_complete(task_id)
                    return self.repository._task_dict(task_id)
            else:
                frame = self._read_simulated_frame(task, adapter, request, action)
        except DeviceError as exc:
            fault = DeviceEvent("fault", DeviceAcquisitionState.ERROR, correlation_id=f"acquisition-{task_id}",
                message=exc.message, details={**exc.detail(), **(adapter.diagnostics() if real else {})})
            pending_gap = False
            if real and request.handle_faults:
                with self.database.read() as db:
                    pending_gap = bool(get_monitoring_state(db, task_id).get('frame_gaps'))
            if request.handle_faults and not pending_gap:
                return self._monitor_fault(task, sample, request, fault, actor_user_id, allow_restart=continue_turn)
            self._fail_task(task_id, exc.code, exc.message, actor_user_id, event=fault)
            raise AcquisitionError(
                "acquisition_frame_failed", exc.message, details=exc.detail(), status_code=exc.status_code
            ) from exc
        except AcquisitionError as exc:
            self._fail_task(task_id, exc.code, exc.message, actor_user_id)
            raise

        gap = real and frame.event_type == 'frame_gap'
        if request.isolated and not gap:
            lengths = {ccd['ccd_index']: len(ccd.get('points', [])) for ccd in frame.ccds or []}
            if frame.event_type == 'fault' or any(lengths.get(ccd) != request.point_count for ccd in request.ccds):
                return self._monitor_fault(task, sample, request, frame, actor_user_id, allow_restart=continue_turn)
        elif not real and action is StepAction.READ_SIMULATION and frame.event_type == 'fault':
            return self._record_simulated_fault(task_id, request, frame, actor_user_id)

        live, sample, turn_finished, next_state, gaps = self._progress.save_frame(
            task_id, request, frame, actor_user_id, serial=real)
        if not gap and self._on_frame_saved is not None:
            self._on_frame_saved(task_id, request.phase, request.frame_index, frame.details, sample["repeat_index"])
        if gaps and not continue_turn:
            return self.repository._task_dict(task_id)
        if gap and (len(gaps) > 1 or live[f'{request.phase}_frame_count'] < 2):
            reason = '本轮多次缺帧' if len(gaps) > 1 else '该阶段只有一帧'
            raise AcquisitionError('sample_frame_gap', f"{reason}，{'、'.join(gaps)}无法补偿，未生成正式谱带")
        if turn_finished and gaps:
            # The final transfer doubles as the stop response. Never substitute a computed
            # frame for it, or publish an exposure drained during a stop request.
            try:
                adapter.wait_for_capture_end()
            except DeviceError as exc:
                raise AcquisitionError(exc.code, exc.message, details=exc.details, status_code=409) from exc
            if adapter.stop_requested or self._sequence.cancelled(task_id):
                return self.repository._task_dict(task_id)
            if not adapter.diagnostics()['stop_confirmed']:
                raise AcquisitionError('serial_stop_unconfirmed', '结束响应未确认，不能补偿缺帧')
            if not request.isolated:
                self._settle_serial_turn(live)
            with self.database.write() as db:
                self._progress.compensate_gap(db, live, sample, request.turn_index, actor_user_id)
                if not request.isolated:
                    next_state = self._progress.finish_repeat(db, live, sample, actor_user_id)
        if turn_finished and request.isolated:
            next_state = self._resolve_attempt(live, sample, request.settings, request.turn_index, actor_user_id,
                                               allow_restart=continue_turn)
        elif turn_finished and real and not gaps:
            self._settle_serial_turn(live)
            with self.database.write() as db:
                next_state = self._progress.finish_repeat(db, live, sample, actor_user_id)
        if not real and next_state in {"between_repeats", "completed", "paused"}:
            self._close_adapter(task_id, retain=next_state == "paused")
        if real and turn_finished and next_state == 'burn' and frame.details.get('turn_position'):
            if continue_turn and not adapter.stop_requested and not self._sequence.cancelled(task_id):
                self._continue_serial_turn(task_id, adapter, actor_user_id)
        result = self.repository._task_dict(task_id, include_points=True)
        if next_state in {'between_repeats', 'completed'}:
            self._save_work_file(result, sample['id'], actor_user_id)
        return result

    def _save_work_file(self, task, sample_id, actor):
        # Each complete repeat is committed independently of the final queue binding.
        if self._on_work_file is None or task['sample_kind'] == 'preheat':
            return
        if task['task_kind'] == 'evaporation':
            if (task['status'] == 'completed' and task['sample_kind'] == 'evaporation'
                    and any(s['finalized'] and not s['discarded'] for s in task['samples'])):
                try:
                    self._on_work_file('evaporation', task['id'], actor, task['name'])
                except Exception:
                    logging.getLogger(__name__).exception('蒸发任务 %s 已入库，保存工作文件失败', task['id'])
            return
        if (task['task_kind'] != 'sample' or not task['method_version_id']
                or (task.get('capture_turn') or {}).get('multiple')):
            return
        sample = next((s for s in task['samples'] if s['id'] == sample_id), None)
        if sample and sample['finalized'] and not sample['discarded'] and sample['sample_kind'] != 'preheat':
            try:
                self._on_work_file('sample', sample_id, actor, sample['sample_name'])
            except Exception:
                # A failed export cannot roll back or retry a completed excitation.
                logging.getLogger(__name__).exception('样品 %s 已入库，保存工作文件失败', sample_id)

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
            store_damaged(db, task, sample, request.phase, frame_index, event)
        self._fail_task(task_id, str(event.details.get("code", "device_fault")), event.message or "CCD 帧损坏",
                        actor_user_id, event=event)
        return self.repository._task_dict(task_id, include_points=True)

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
    def saved_line_positions(connection, sample_id):
        from .observations import saved_line_positions
        return saved_line_positions(connection, sample_id)

    @staticmethod
    def band_metadata(connection, sample_id):
        from .turns import decoded_bands
        return decoded_bands(connection, sample_id)

    @staticmethod
    def sample_compensations(connection: sqlite3.Connection, sample_ids: list[int]) -> dict[int, str]:
        from .compensation import sample_compensations
        return sample_compensations(connection, sample_ids)

    @staticmethod
    def analysis_sample_options(connection: sqlite3.Connection) -> list[dict[str, Any]]:
        """Return eligible acquisition summaries using the caller's connection."""
        samples = AcquisitionRepository.analysis_sample_options(connection)
        notices = AcquisitionService.sample_compensations(connection, [item['id'] for item in samples])
        for item in samples:
            if item['id'] in notices:
                item['compensation_notice'] = notices[item['id']]
        return samples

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
            return self._progress.pause(task_id, actor_user_id)

    def resume(self, task_id: int, actor_user_id: int | None = None) -> dict[str, Any]:
        with self._control_scope(task_id):
            return self._progress.resume(task_id, actor_user_id)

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
            if action != 'stop':
                self._verify_resume_profile(db, task, profile)
            _, _, turn_index, _, _ = self._monitor_context(db, task)
            sample = self.repository._current_sample(db, task_id, task['current_repeat_index'])
        if action == 'stop':
            self._close_adapter(task_id, strict=True)
        elif action == 'retry' and self._hardware.for_task(task_id) is None:
            self._hardware.reserve('sample-acquisition', profile, task_id, actor)

        with self.database.write() as db:
            if action == 'accept' and (not state['can_accept'] or not attempt_complete(
                    db, task, sample, turn_index, state['attempt'])):
                raise AcquisitionError('acquisition_intervention_frame_incomplete',
                                       '当前尝试含损坏帧或缺少完整采集区间，不能接受', status_code=409)
            label = {'retry': '人工继续重采', 'accept': '人工接受当前完整尝试', 'stop': '人工安全停机'}[action]
            summary = f"{label}：{reason}"
            self._progress.monitor_decision(db, task, turn_index, state, action, summary, actor)
            if action == 'stop':
                summary = f"{state['last_summary']}。{summary}"
                self._progress.safety_stop(db, task, state, actor, summary)
                status = 'stopped'
            elif action == 'retry':
                state['last_summary'] = summary
                self._progress.advance_attempt(db, task, state)
                status = 'pre_excitation'
            else:
                state.update(status='accepted', last_summary=summary)
                status = self._progress.finish_monitored(db, task, sample, turn_index, state, actor)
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
        result = self.repository._task_dict(task_id)
        if status in {'between_repeats', 'completed'}:
            self._save_work_file(result, sample['id'], actor)
        return result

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
        if task['task_kind'] == 'sample' and status == 'between_repeats':
            # A normal stop at the boundary remains resumable. Legacy conflicts
            # need a terminal state without touching the winning queue result.
            try:
                self.repository.check_queue_sample(task)
            except AcquisitionError as exc:
                self._end_partial_queue(task_id, actor_user_id, exc.message)
            return {**self.repository._task_dict(task_id), 'stop_confirmed': True}
        self._progress.stop(task_id, status, actor_user_id)
        self._close_adapter(task_id)
        return self.repository._task_dict(task_id)

    def list_tasks(self, limit: int = 50, *, task_kind: str | None = None,
                   include_discarded: bool = True, offset: int = 0, search: str | None = None,
                   sample_session_id: str | None = None, queue_id: int | None = None,
                   group_by_queue: bool = False) -> list[dict[str, Any]]:
        tasks = self.repository.list_tasks(limit, task_kind=task_kind, include_discarded=include_discarded,
                                           offset=offset, search=search, sample_session_id=sample_session_id,
                                           queue_id=queue_id, group_by_queue=group_by_queue)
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
            self._drafts.check_session_number(db, name, confirmed_existing_task_id)

    def create_task(self, payload: dict[str, Any], actor_user_id: int | None = None, *, connection=None,
                    capture_turn=None, check_session_number=False, confirmed_existing_task_id=None) -> dict[str, Any]:
        # Session membership is server-owned. An explicitly confirmed duplicate number starts a new batch.
        excitation = dict(payload.get('excitation_conditions') or {})
        excitation.pop('sample_session_id', None)
        if check_session_number:
            excitation['sample_session_id'] = uuid4().hex
        payload = {**payload, 'excitation_conditions': excitation}
        return self._drafts.create_task(payload, actor_user_id, connection=connection, capture_turn=capture_turn,
                                           check_session_number=check_session_number,
                                           confirmed_existing_task_id=confirmed_existing_task_id)

    def prepare_queued_sample(self, task_id: int, selection: dict[str, Any], actor_user_id: int) -> dict[str, Any]:
        with self.database.write() as db:
            db.execute('BEGIN IMMEDIATE')
            source = self.repository._task_dict(task_id, db)
            if (source['task_kind'] != 'sample' or source['sample_kind'] == 'preheat' or source['discarded_at']
                    or not {'sample', 'seed'}.issubset(source['simulator'])):
                raise AcquisitionError('sample_source_invalid', '请选择正式样品摄谱任务', status_code=409)
            draft_id = self._drafts.prepare_queued_sample(db, source, selection, actor_user_id)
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
            draft_id = self._drafts.prepare_unnamed_sample(db, source, actor_user_id, cleared_after_task_id)
        return self.get_task(draft_id)

    def _end_partial_queue(self, task_id, actor, reason, connection=None):
        with (self.database.write() if connection is None else nullcontext(connection)) as db:
            now = utc_now()
            message = f"已结束未完成的重复，已收记录保留。{reason}"
            changed = db.execute("UPDATE acquisition_tasks SET status='stopped', completed_at=?, updated_at=?, "
                                 "last_message=? WHERE id=? AND status='between_repeats' AND queue_item_id IS NOT NULL",
                                 (now, now, message, task_id))
            if changed.rowcount != 1:
                raise AcquisitionError('acquisition_task_busy', '任务状态已变化，请重新核对', status_code=409)
            self.repository._message(db, task_id, 'warning', 'task.stop', message, {})
            self.repository._audit(db, actor, 'acquisition.task.stop', task_id,
                                   {'from': 'between_repeats', 'reason': reason})

    def retest(self, task_id: int, actor_user_id: int | None = None) -> dict[str, Any]:
        """Create an independent draft for the same sample or the entire evaporation group."""
        if self.repository._context(task_id)[0]['status'] == 'between_repeats':
            with self._control_scope(task_id):
                return self._copy_capture_group(task_id, actor_user_id, band_name=None, end_partial=True)
        return self._copy_capture_group(task_id, actor_user_id, band_name=None)

    def next_band(self, task_id: int, band_name: str, actor_user_id: int | None = None) -> dict[str, Any]:
        """Prepare one new evaporation band, without probing the port or starting exposure."""
        return self._copy_capture_group(task_id, actor_user_id, band_name=band_name)

    def _copy_capture_group(self, task_id: int, actor_user_id: int | None, *, band_name: str | None,
                            end_partial: bool = False) -> dict[str, Any]:
        # Read the source and write the new drafts in one transaction. A monitor may
        # still hold its command lock briefly after it has committed the failure.
        with self.database.write() as db:
            db.execute('BEGIN IMMEDIATE')
            source = self.repository._task_dict(task_id, db)
            ids = [item['id'] for item in source.get('capture_turns', [])] or [task_id]
            tasks = [self.repository._context(identifier, db)[0] for identifier in ids]
            if any(item['discarded_at'] for item in tasks):
                raise AcquisitionError('acquisition_task_discarded', '该摄谱任务已删除', status_code=409)
            if end_partial and source['task_kind'] == 'sample' and source['queue_item_id'] is not None:
                self._end_partial_queue(task_id, actor_user_id, '已按原条件另建重测任务', connection=db)
                tasks = [self.repository._context(task_id, db)[0]]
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
                self.repository.check_queue_sample(source, db)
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
                self._drafts.check_session_number(db, name)
            group = uuid4().hex
            drafts = [self._drafts.create_retest(db, i, name, group, actor_user_id, band_name=band_name) for i in ids]
        return self.get_task(drafts[0])

    def preheat(self, task_id: int, actor_user_id: int | None = None, *, turn_index: int | None = None) -> dict[str, Any]:
        """Run one independent warm-up without consuming a formal sample or repeat."""
        with self._control_scope(task_id):
            source = self.repository._task_dict(task_id)
            if source["discarded_at"]:
                raise AcquisitionError("acquisition_task_discarded", "该摄谱任务已删除", status_code=409)
            if source["status"] not in {"draft", "between_repeats", "completed", "failed", "stopped"}:
                raise AcquisitionError("acquisition_task_busy", "当前摄谱尚未结束，不能预热", status_code=409)
            if source["status"] != "draft":
                with self.database.read() as db:
                    task, _, profile = self.repository._context(task_id, db)
                    self._verify_resume_profile(db, task, profile)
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
            warmup = self._drafts.create_task(payload, actor_user_id, source_task=source, capture_turn=capture_turn)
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
        return self.records.frames(task_id, repeat_index=repeat_index, phase=phase, ccd_index=ccd_index, evidence=evidence,
                                      include_points=include_points, turn_index=turn_index, frame_index=frame_index)

    def measurement_frames(self, db, task_id, repeat_index, turn_index, **filters):
        return self.records.measurement_frames(db, task_id, repeat_index, turn_index, **filters)

    @staticmethod
    def measurement_interval(task, burns, darks):
        from .codec import _pack_uint16, _unpack_float32, average_points

        count = len(burns[0])
        mean = average_points([_pack_uint16(points) for points in burns], [_pack_uint16(points) for points in darks],
                              count, burn_cycle_seconds=task['burn_cycle_seconds'], dark_cycle_seconds=task['dark_cycle_seconds'])
        return _unpack_float32(mean, count)

    def analysis(self, task_id: int, repeat_index: int | None = None) -> dict[str, Any]:
        return self.records.analysis(task_id, repeat_index)

    def mark_interval(self, task_id: int, payload: dict[str, Any], actor_user_id: int | None = None) -> dict[str, Any]:
        return self.records.mark_interval(task_id, payload, actor_user_id)

    def rename(
        self, task_id: int, sample_id: int, post_name: str, actor_user_id: int | None = None,
        *, name_length: int | None = None
    ) -> dict[str, Any]:
        with self._control_scope(task_id):
            return self.repository.rename(task_id, sample_id, post_name, actor_user_id, name_length=name_length)

    def band(self, sample_id: int, ccd_index: int | None = None, include_points: bool = False) -> list[dict[str, Any]]:
        return self.records.band(sample_id, ccd_index, include_points)

    spectrum_index_sql = staticmethod(CaptureRecords.spectrum_index_sql)

    def manage_samples(self, db, ids, remove_id, original, actor, *, analysis_run_id=None):
        from .sample_list import manage_samples
        manage_samples(self.repository, db, ids, remove_id, original, actor, analysis_run_id=analysis_run_id)

    @staticmethod
    def ordered_sample_ids(db, version_id, selected):
        from .sample_list import ordered_slots
        ids = set(selected)
        return [row['id'] for row in ordered_slots(db, version_id) if row['id'] in ids]

    @staticmethod
    def save_capture_numbers(connection, group: str, updates: list[tuple[int, str | None, int]]) -> None:
        """Apply a validated list in the caller's catalog revision transaction."""
        from .sample_list import require_visible
        require_visible(connection, [sample_id for sample_id, _, _ in updates])
        members: dict[int, list[str]] = {}
        for sample_id, _, position in updates:
            members.setdefault(position, []).append(str(sample_id))
        rows = []
        for sample_id, name, position in updates:
            # A partial update may preserve a trailing row with the same number.
            # Only records confirmed together may form a new repeat group.
            anchor = '.'.join(members[position]) if position else str(sample_id)
            rows.append((sample_id, name, position, f'{group}#{anchor}'))
        connection.executemany(
            """INSERT INTO acquisition_sample_numbers(sample_id,number_name,number_position,number_group)
               VALUES(?,?,?,?) ON CONFLICT(sample_id) DO UPDATE SET number_name=excluded.number_name,
                   number_position=excluded.number_position,number_group=excluded.number_group""", rows)

    @staticmethod
    def capture_number(connection, sample_id: int):
        return connection.execute(
            "SELECT number_name,number_position FROM acquisition_sample_numbers WHERE sample_id=?", (sample_id,)
        ).fetchone()

    def spectrum_records(self) -> list[dict[str, Any]]:
        return self.records.spectrum_records()

    def sample_identity(self, sample_id: int) -> dict[str, Any]:
        with self.database.read() as db:
            row=db.execute('SELECT id,task_id,sample_name,repeat_index FROM acquisition_samples WHERE id=?',(sample_id,)).fetchone()
            if row is None:
                raise AcquisitionError('acquisition_sample_not_found','采集样品不存在',status_code=404)
            return dict(row)

    def spectrum_snapshot(
        self, sample_id: int, *, include_frames: bool = False, band_position: int | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        from ..devices import DeviceService
        snapshot = self.records.spectrum_snapshot(
            sample_id, include_frames=include_frames, band_position=band_position, connection=connection
        )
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
        snapshot = self.records.spectrum_snapshot(sample_id, include_frames=include_frames, connection=connection)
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
        task = self.repository.get_task(task_id, include_points=include_points)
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
        return self.records.measurement_snapshot(task_id)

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
