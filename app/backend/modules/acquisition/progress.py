"""Persist acquisition progress. Device commands and ownership remain in AcquisitionService."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from ...db import utc_now
from ..devices import DeviceProfiles
from .compensation import compensate, compensation_notices, retain_gap
from .execution import capture_completed, countdown_tick, frame_received
from .frame_store import store_damaged, store_event, virtual_time
from .monitoring import evaluate_event_monitoring, format_anomaly_summary
from .monitoring_repository import (
    active_attempt_state,
    attempt_key,
    get_monitoring_state,
    record_decision,
    save_monitoring_state,
)
from .repository import AcquisitionRepository
from .values import AcquisitionError, AcquisitionState, _json


class CaptureProgress:
    def __init__(self, repository: AcquisitionRepository):
        self.repository = repository
        self.database = repository.database

    def start(self, task, session_id, event, actor_user_id, *, profile, single_turn, band_name):
        from .turns import runtime
        task_id = task["id"]
        now = utc_now()
        next_state = (
            AcquisitionState.COUNTDOWN.value
            if float(task["countdown_seconds"]) > 0
            else AcquisitionState.PRE_EXCITATION.value
        )
        with self.database.write() as db:
            db.execute("BEGIN IMMEDIATE")
            # A draft can be renamed while the adapter is preparing. Recheck
            # under the same transaction that makes the capture visible.
            self.repository.check_queue_sample(task, db)
            runtime(db, task_id, single_turn=single_turn)
            excitation = json.loads(task['excitation_condition_json'] or '{}')
            excitation['_capture_profile'] = DeviceProfiles(db).snapshot_for_start(profile)
            if band_name is not None:
                excitation['band_name'] = band_name
            sample_id = self.repository._create_sample(db, task, sample_name=band_name)
            db.execute(
                (
                    "UPDATE acquisition_tasks SET status=?, adapter_session_id=?, "
                    "countdown_remaining=?, last_event_json=?, last_message=?, started_at=?, "
                    "sample_name=COALESCE(?,sample_name), excitation_condition_json=?, updated_at=? WHERE id=?"
                ),
                (
                    next_state,
                    session_id,
                    task["countdown_seconds"],
                    _json(event.to_dict()),
                    "预激发已准备" if next_state == "pre_excitation" else "倒计时开始",
                    now,
                    band_name,
                    _json(excitation),
                    now,
                    task_id,
                ),
            )
            if position := event.details.get("turn_position"):
                self.repository._message(db, task_id, 'info', 'acquisition.turn.positioned',
                                         f"转角 {position['angle_deg']:g}° 已到位", position)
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

    def begin_turn(self, task_id, session_id, turn_index, actor_user_id, *, single_turn):
        from .turns import runtime
        with self.database.write() as db:
            runtime(db, task_id, awaiting_turn=False, turn_closed=False, single_turn=single_turn)
            db.execute(
                "UPDATE acquisition_tasks SET status='pre_excitation', paused_from=NULL, "
                "adapter_session_id=?, last_message=?, updated_at=? WHERE id=?",
                (session_id, '准备下一转角摄谱', utc_now(), task_id),
            )
            self.repository._audit(db, actor_user_id, 'acquisition.turn.start', task_id,
                                   {'turn_index': turn_index, 'single_turn': single_turn})

    def begin_repeat(self, task_id, session_id, event, actor_user_id, *, single_turn):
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
                (session_id, _json(event.to_dict()), "下一次重复预激发已开始", utc_now(), task_id),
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

    def pause(self, task_id: int, actor_user_id: int | None = None) -> dict[str, Any]:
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

    def tick_countdown(self, task):
        remaining = float(task["countdown_remaining"])
        next_state, remaining = countdown_tick(remaining, float(task["sampling_period_seconds"]))
        with self.database.write() as db:
            db.execute(
                "UPDATE acquisition_tasks SET status=?, countdown_remaining=?, last_message=?, updated_at=? WHERE id=?",
                (next_state.value, remaining, "预激发准备" if next_state == AcquisitionState.PRE_EXCITATION
                 else f"倒计时 {remaining:.3f} 秒", utc_now(), task["id"]),
            )
            self.repository._message(db, task["id"], "info", "task.countdown", "倒计时推进", {"remaining_seconds": remaining})

    def save_pre_excitation(self, task, sample):
        with self.database.write() as db:
            db.execute(
                "UPDATE acquisition_tasks SET status='burn', last_message=?, updated_at=? WHERE id=?",
                ("预激发完成，开始正式燃烧采集", utc_now(), task["id"]),
            )
            self.repository._message(db, task["id"], "info", "task.pre_excitation.complete", "预激发完成，开始正式燃烧采集",
                                     {"seconds": float(task["pre_excitation_seconds"]), "sample_id": sample["id"]})

    def save_serial_countdown_complete(self, task_id):
        with self.database.write() as db:
            db.execute("UPDATE acquisition_tasks SET status='pre_excitation',countdown_remaining=0 WHERE id=?", (task_id,))

    def record_serial_position(self, task, position, actor_user_id):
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

    def save_frame(self, task_id, request, frame, actor_user_id, *, serial):
        phase, frame_index = request.phase, request.frame_index
        isolated = request.isolated
        gap = serial and frame.event_type == 'frame_gap'
        with self.database.write() as db:
            task = self.repository._context(task_id, db)[0]
            sample = self.repository._current_sample(db, task_id, int(task["current_repeat_index"]))
            state = active_attempt_state(db, task_id) if isolated or serial else {}
            observation = None
            if gap:
                if state.get('attempt_anomalies') and not state.get('frame_gaps'):
                    state['before_gap'] = [state['last_summary'], state['observation']]
                slot = f"{'燃烧' if phase == 'burn' else '空白'}第 {frame_index + 1} 帧"
                state.setdefault('frame_gaps', []).append(slot)
                observation = {**frame.details, 'detected': ['frame_fault'], 'abnormal': True}
                anomalies = list(dict.fromkeys([*state.get('attempt_anomalies', []), 'frame_fault']))
                state.update(status='alert', last_summary=frame.message, last_anomalies=anomalies,
                             attempt_anomalies=anomalies, observation=observation)
                # Store the physical short read immediately in an immutable decision. The frame slot
                # itself is write-once: fill it only after confirmed completion, or mark it damaged.
                warning_id = self.monitor_decision(db, task, request.turn_index, state, 'warn', frame.message, actor_user_id)
                if len(state['frame_gaps']) == 1:
                    state['pending_gap_id'] = warning_id
                save_monitoring_state(db, task_id, state)
            # Spectral quality belongs to sample analysis. An intact burn frame
            # never causes a second exposure, even for an old stop/manual policy.
            elapsed = (frame.details["elapsed_ms"] if serial
                       else virtual_time(task, int(sample["repeat_index"]), phase, frame_index))
            if not gap or len(state['frame_gaps']) > 1:
                store_event(db, task, sample, phase, frame_index, frame, elapsed,
                            damaged=gap, damage_code=frame.details['code'] if gap else None,
                            damage_message=frame.message if gap else None,
                            attempt=state.get('attempt', 0), monitoring=observation,
                            isolate_attempts=isolated)
            progress = frame_received(phase, burn_captured=int(task["burn_frames_captured"]),
                                     dark_captured=int(task["dark_frames_captured"]), burn_count=int(task["burn_frame_count"]),
                                     dark_count=int(task["dark_frame_count"]))
            turn_finished = progress.next_phase is None
            # Serial captures also retain this phase until the port has settled.
            next_state = progress.next_phase or (phase if isolated or serial else 'completed')
            message = frame.message if gap else f"{phase} 第 {frame_index + 1} 帧已保存"
            db.execute(
                "UPDATE acquisition_tasks SET status=?, burn_frames_captured=?, dark_frames_captured=?, "
                "last_event_json=?, last_message=?, updated_at=? WHERE id=?",
                (next_state, progress.burn_captured, progress.dark_captured, _json(frame.to_dict()),
                 message, utc_now(), task_id),
            )
            details = {"phase": phase, "frame_index": frame_index, "repeat_index": sample["repeat_index"]}
            if not gap:
                self.repository._message(db, task_id, "info", "frame.capture", message, details)
            self.repository._audit(
                db, actor_user_id, "acquisition.anomaly.detected" if gap else "acquisition.frame.capture", task_id,
                {**details, "sha256": frame.details.get("sha256", ""),
                 **({"actual": frame.details["actual"], "expected": frame.details["expected"],
                     "anomaly_kinds": ["frame_fault"], "attempt": state["attempt"], "turn_index": request.turn_index} if gap else {}),
                 **({"communication": frame.details.get("communication", []),
                     "turn_position": frame.details.get("turn_position")} if serial else {})},
            )
            if turn_finished and not isolated and not serial:
                next_state = self.finish_repeat(db, task, sample, actor_user_id)
        return task, sample, turn_finished, next_state, state.get('frame_gaps', [])

    def compensate_gap(self, db, task, sample, turn_index, actor):
        state = active_attempt_state(db, task['id'])
        summary, evidence = compensate(db, task, sample, state, turn_index)
        other = [kind for kind in state['attempt_anomalies'] if kind != 'frame_fault']
        prior_summary, prior_observation = state['last_summary'], state['observation']
        before_gap = state.pop('before_gap', None)
        if before_gap and prior_observation.get('code') == 'serial_frame_incomplete':
            prior_summary, prior_observation = before_gap
        state.update(status='alert', last_summary=summary, observation=evidence)
        self.monitor_decision(db, task, turn_index, state, 'correct', summary, actor)
        if other:
            state.update(last_summary=f'{summary}。{prior_summary}', observation=prior_observation)
        state['attempt_anomalies'] = other
        save_monitoring_state(db, task['id'], state)

    def save_fault(self, task, sample, request, event, actor):
        code = event.details.get('code', 'frame_fault')
        kind = 'turn_timeout' if code in {'turn_timeout', 'motor_position_timeout', 'sample_turn_unconfirmed'} else 'frame_fault'
        result = evaluate_event_monitoring(event.ccds, request.binding, request.settings['thresholds'], damaged=True,
                                           fault_kind=kind, selected_ccds=request.ccds)
        task_id = task['id']
        with self.database.write() as db:
            state = active_attempt_state(db, task_id)
            self._record_observation(db, task, state, result, request.frame_index, request.phase, request.turn_index, actor)
            state['last_summary'] += f"（{event.message}）" if event.message else ''
            store_damaged(db, task, sample, request.phase, request.frame_index, event,
                          attempt=state['attempt'], monitoring=result, isolate_attempts=True)
            save_monitoring_state(db, task_id, state)

    def monitor_decision(self, db, task, turn_index, state, action, summary, actor):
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
        return decision_id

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

    @staticmethod
    def _reset_attempt(state):
        state.pop('frame_gaps', None)
        state.update(attempt=0, retry_count=0, awaiting_intervention=False, can_accept=False,
                     accept_blocked_reason=None, attempt_anomalies=[], observation={})

    def advance_attempt(self, db, task, state):
        from .turns import runtime
        attempt, retries = state['attempt'] + 1, state['retry_count'] + 1
        self._reset_attempt(state)
        state.update(attempt=attempt, retry_count=retries, status='retrying')
        runtime(db, task['id'], positioned=False)
        db.execute("UPDATE acquisition_tasks SET status='pre_excitation',paused_from=NULL,adapter_session_id=NULL,"
                   'burn_frames_captured=0,dark_frames_captured=0,last_event_json=NULL,last_message=?,updated_at=? WHERE id=?',
                   (state['last_summary'], utc_now(), task['id']))

    def safety_stop(self, db, task, state, actor, summary, *, status='stopped'):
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

    def finish_monitored(self, db, task, sample, turn_index, state, actor):
        state['accepted_attempts'][attempt_key(sample['repeat_index'], turn_index)] = state['attempt']
        status = self.finish_repeat(db, task, sample, actor, accepted_attempts=state['accepted_attempts'])
        if status != 'completed':
            self._reset_attempt(state)
            state['status'] = 'pending'
        else:
            state.update(awaiting_intervention=False, can_accept=False, accept_blocked_reason=None)
        save_monitoring_state(db, task['id'], state)
        return status

    def finish_repeat(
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
            self._complete_task(db, task, completed_repeats, actor_user_id, accepted_attempts)
        return status

    def _complete_task(
        self,
        db: sqlite3.Connection,
        task: sqlite3.Row,
        completed_repeats: int,
        actor_user_id: int | None,
        accepted_attempts,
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
        corrections = compensation_notices(db, task_id, winners=accepted_attempts)
        queued = task["queue_id"] is not None and task["queue_item_id"] is not None and task["sample_kind"] != "preheat"
        message = '本样号采集完成' if queued else '全部采集完成'
        if corrections:
            message += '，' + (corrections[0] if len(corrections) == 1 else f'含 {len(corrections)} 次缺帧补偿')
        db.execute(
            "UPDATE acquisition_tasks SET status='completed', completed_repeats=?, result_sha256=?, "
            "completed_at=?, last_message=?, updated_at=? WHERE id=?",
            (completed_repeats, task_hash, utc_now(), message, utc_now(), task_id),
        )
        if queued:
            self.repository.sample_queues.attach_acquisition(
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
            message,
            {"result_sha256": task_hash},
        )
        self.repository._audit(db, actor_user_id, "acquisition.task.completed", task_id, {"repeat_count": completed_repeats})

    def fail(
        self, task_id: int, code: str, message: str, actor_user_id: int | None = None, *, event: Any | None = None
    ) -> None:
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
            state = get_monitoring_state(db, task_id)
            if state.get('frame_gaps'):
                retain_gap(db, task, sample, state)
                state.update(status='alert', last_summary=message)
                save_monitoring_state(db, task_id, state)
            self.repository._message(db, task_id, "warning" if code == 'sample_frame_gap' else "error", code, message, {})
            self.repository._audit(db, actor_user_id, "acquisition.task.failed", task_id, {"code": code, "message": message})

    def stop(self, task_id, status, actor_user_id):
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
            state = get_monitoring_state(db, task_id)
            if state.get('frame_gaps'):
                task = self.repository._context(task_id, db)[0]
                sample = self.repository._current_sample(db, task_id, task['current_repeat_index'])
                retain_gap(db, task, sample, state)
                state['last_summary'] = f"采集已停止，{'、'.join(state['frame_gaps'])}缺帧。"
                save_monitoring_state(db, task_id, state)
            self.repository._audit(db, actor_user_id, "acquisition.task.stop", task_id, {"from": status})
