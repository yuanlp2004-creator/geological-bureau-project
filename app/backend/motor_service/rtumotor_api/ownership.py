"""Whole-capture ownership. Heartbeats are HTTP-only, never driver commands."""
from __future__ import annotations

import copy
import secrets
import threading
import time
import uuid

from .protocol import MotorError


class CaptureOwnership:
    def __init__(self, motor, *, timeout_s=6.0):
        self.motor = motor
        self.timeout_s = timeout_s
        self._lock = threading.RLock()
        self._commands = threading.RLock()
        self._stops = threading.Lock()
        self._done = threading.Event()
        self._lease = None
        self._secret = None
        self._last_release = None
        self._deadline = 0.0
        self._stopping = 0
        self._stop_epoch = 0
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._watch, name="motor-capture-owner", daemon=True)
        self._thread.start()

    def close(self):
        self._done.set()
        with self._lock:
            active = self._lease is not None and self._lease['state'] == 'active'
        if active:
            try:
                self.stop('service_shutdown')
            except MotorError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=35)

    def snapshot(self):
        with self._lock:
            return copy.deepcopy(self._lease)

    def decorate(self, result):
        return {**result, 'capture_control': self.snapshot()}

    def _owner(self, secret):
        return bool(self._secret and secret and secrets.compare_digest(
            self._secret.encode('utf-8'), secret.encode('utf-8')))

    def _require_owner(self, secret, *, active=True):
        if not self._owner(secret):
            raise MotorError('motor_capture_owner_required', '需要本次摄谱的控制权凭据')
        if active and (self._lease['state'] != 'active' or time.monotonic() >= self._deadline):
            raise MotorError('motor_capture_cancelled', '本次摄谱控制权已终止，禁止后续转角',
                             capture_control=self.snapshot())

    def _admission_epoch(self):
        # Record arrival BEFORE queueing on _commands. A waiting caller can
        # otherwise outlive STOP's drain and start work after STOP returned.
        with self._lock:
            if self._stopping:
                raise MotorError('motor_stop_pending', '停止尚未确认')
            connection = self.motor.connection_epoch
            if self.motor.connection_phase:
                raise MotorError('motor_connection_busy', '正在搜索或连接，操作不会排队执行')
            return self._stop_epoch, connection

    def motion_permitted(self):
        # A running worker prevents lease replacement. Recheck expiry here
        # because the next watchdog poll can be later than a waypoint write.
        with self._lock:
            if self._stopping:
                return False
            if self._lease is not None and (
                    self._lease['state'] != 'active' or time.monotonic() >= self._deadline):
                raise MotorError('motor_capture_cancelled', '控制权失效，已阻止后续运动')
            return True

    def acquire(self, owner):
        epoch, connection = self._admission_epoch()
        with self._commands:
            with self._lock:
                if epoch != self._stop_epoch:
                    raise MotorError('motor_stop_pending', '停止前排队的控制权请求已取消')
                if connection != self.motor.connection_epoch:
                    raise MotorError('motor_session_changed', '连接已变化，请重新核对设备')
                if self._lease is not None or self._stopping:
                    raise MotorError('motor_capture_busy', '电机已由摄谱占用或正在停止')
            # status() waits for the motor I/O gate. Never hold the lease lock
            # across that wait: STOP and heartbeats need it independently.
            state = self.motor.status()
            with self._lock:
                # STOP may have arrived while status was being read. Its drain
                # holds admission closed until this command leaves _commands.
                if self._lease is not None or self._stopping:
                    raise MotorError('motor_capture_busy', '电机已由摄谱占用或正在停止')
                if state['worker_active'] or state['state'] not in {'connected', 'idle', 'stopped'}:
                    raise MotorError('motor_not_ready', '请先连接并确认电机可用状态')
                self._last_release = None
                self._secret = secrets.token_urlsafe(32)
                self._lease = {'id': uuid.uuid4().hex, 'owner': owner, 'state': 'active',
                               'acquired_at': time.time(), 'ended_at': None, 'reason': None,
                               'stop_confirmed': None, 'data_affected': False,
                               'heartbeat_timeout_s': self.timeout_s}
                self._deadline = time.monotonic() + self.timeout_s
                return {'capture_control': self.snapshot(), 'lease_token': self._secret}

    def heartbeat(self, secret):
        with self._lock:
            self._require_owner(secret)
            self._deadline = time.monotonic() + self.timeout_s
            return {'capture_control': self.snapshot()}

    def run(self, kind, secret, action, *, expected_session=None):
        # Serializes admission and lease acquisition, not STOP; STOP preempts
        # the active RTU transaction through MotorService's existing latch.
        epoch, connection = self._admission_epoch()
        with self._commands:
            with self._lock:
                if self._stopping or epoch != self._stop_epoch:
                    raise MotorError('motor_stop_pending', '停止处理中或请求已被停止取消')
                if (connection != self.motor.connection_epoch or
                        expected_session is not None and expected_session != self.motor.session_id):
                    raise MotorError('motor_session_changed', '电机会话已变化，请重新核对设备')
                if self._lease is not None:
                    if kind == 'configure':
                        raise MotorError('motor_capture_busy', '摄谱期间禁止改参数、连接切换和设零')
                    if kind == 'motion' or secret:
                        self._require_owner(secret)
                    elif self._lease['state'] != 'active':
                        raise MotorError('motor_capture_cancelled', '摄谱已终止，请先确认停止并释放控制权')
                elif secret:
                    raise MotorError('motor_capture_cancelled', '旧摄谱控制权已失效')
            result = action()
            with self._lock:
                if kind == 'read' and secret:
                    self._require_owner(secret)
                return self.decorate(result)

    def _drain(self):
        # Executed while MotorService still holds its STOP admission latch.
        # An already admitted but delayed request cannot run after STOP returns.
        # Opening owns no published motor. Its private transport will be
        # discarded on cancellation. Do not block STOP on a vendor timeout.
        if self.motor.connection_phase:
            return
        with self._commands:
            pass

    def stop(self, reason='manual_stop', *, expected_id=None, secret=None, require_owner=False):
        with self._lock:
            # GeoSpectrum cleanup belongs to one capture. A delayed STOP from
            # an old capture must not cancel its successor. Human STOP remains
            # unconditional; a cancelled owner may still retry its own STOP.
            if require_owner:
                self._require_owner(secret, active=False)
            stale = expected_id is not None and (self._lease is None or self._lease['id'] != expected_id)
            if not stale:
                self._stopping += 1
                self._stop_epoch += 1
                if self._lease is not None:
                    if self._lease['state'] == 'active':
                        self._lease.update(state='cancelled', reason=reason, ended_at=time.time(), data_affected=True)
                    self._lease['stop_confirmed'] = False
        if stale:
            return self.decorate(self.motor.status())
        try:
            with self._stops:
                result = self.motor.stop(after_stop=self._drain)
                with self._lock:
                    if self._lease is not None:
                        self._lease['stop_confirmed'] = result.get('stop_confirmed') is True
                return self.decorate(result)
        finally:
            with self._lock:
                self._stopping -= 1

    def release(self, secret, *, acknowledge=False):
        with self._commands:
            with self._lock:
                if not acknowledge:
                    if self._lease is None and self._last_release and secret:
                        previous, receipt = self._last_release
                        if secrets.compare_digest(previous.encode(), secret.encode()):
                            return {'capture_control': None, 'released_capture': copy.deepcopy(receipt)}
                    self._require_owner(secret, active=False)
                elif self._lease is None:
                    return {'capture_control': None}
                elif self._lease['state'] == 'active':
                    raise MotorError('motor_capture_busy', '不能强制释放仍在运行的摄谱')
                if self._stopping:
                    raise MotorError('motor_stop_pending', '停止确认尚未结束')
            status = self.motor.status()
            with self._lock:
                if self._stopping:
                    raise MotorError('motor_stop_pending', '停止确认尚未结束')
                if status['worker_active'] or (self._lease['state'] == 'active' and status['state'] not in {'connected', 'idle', 'stopped'}):
                    raise MotorError('motor_capture_release_unsafe', '电机任务或故障尚未处理，不能释放控制权')
                if self._lease['state'] != 'active' and self._lease['stop_confirmed'] is not True:
                    raise MotorError('motor_stop_unconfirmed', '停止未确认，保持摄谱故障锁定')
                if self._lease['state'] == 'active' and time.monotonic() >= self._deadline:
                    raise MotorError('motor_capture_cancelled', '控制权已超时，须先停止')
                receipt = self.snapshot()
                # Only the same owner can retrieve a lost reply. Forget this
                # receipt on the next acquisition, never replay any movement.
                if not acknowledge:
                    self._last_release = (self._secret, copy.deepcopy(receipt))
                self._lease = self._secret = None
                return {'capture_control': None, 'released_capture': receipt}

    def _watch(self):
        while not self._done.wait(.1):
            with self._lock:
                if self._lease is None or self._lease['state'] != 'active':
                    continue
                reason = ('owner_lost' if time.monotonic() >= self._deadline else
                          # state is the last published software state. Do not
                          # acquire the motor I/O gate while holding the lease
                          # lock: a slow read must not block heartbeats or STOP.
                          'motor_ble_lost' if self.motor.direct_link_lost else
                          'motor_fault' if self.motor.state == 'fault' else None)
                identifier = self._lease['id']
            if reason:
                try:
                    self.stop(reason, expected_id=identifier)
                except MotorError:
                    # The lease remains revoked and cannot be released until
                    # a later explicit STOP confirms safety.
                    pass
