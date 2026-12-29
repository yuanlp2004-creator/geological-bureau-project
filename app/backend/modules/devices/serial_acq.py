"""SpecDirect CCD transport, from uSioLink/uCcdThread (not a turn motor protocol).

Only the documented-in-source F0/pre/cycle/count/F0, cycle-change and 00
commands are transmitted. A background reader owns instrument timing; HTTP
polling never controls the physical acquisition clock.
"""
from __future__ import annotations

import hashlib
import math
import queue
import threading
import time
import uuid
from collections import deque
from typing import Any, Callable

import serial

from .profiles import validate_profile
from .protocol import parse_acq_frame
from .serial_windows import WindowsReceive
from .values import ACQ_BYTES, ACQ_FRAME_BYTES, ACQ_FRAME_COUNT, ACQ_HEADER_GOOD, AcquisitionState, DeviceError, DeviceEvent


_CLOCK_CORRECTION_TICKS = 400  # uCcdThread.CorrectPeriod, 100 s
_CLOCK_CORRECTION_LEAD_SECONDS = .100  # uGlobal.DefCcdSafePre
_READ_TIMEOUT = .05


def legacy_ticks(seconds: float, field: str, *, minimum: float = 0, maximum: float = 63.75) -> int:
    value = float(seconds)
    if not math.isfinite(value):
        raise DeviceError("serial_condition_invalid", f"真实设备的{field}必须为有限数值")
    ticks = round(value / .25)
    if not minimum <= value <= maximum or not 0 <= ticks <= 255 or abs(ticks * .25 - value) > 1e-8:
        raise DeviceError("serial_condition_invalid", f"真实设备的{field}须以0.25秒递增，范围{minimum}–{maximum}秒")
    return ticks


class SerialAcqAdapter:
    """One exclusive COM owner, finite captures or continuous alignment."""

    def __init__(self, *, exit_gate: threading.Event | None = None,
                 on_notice: Callable[[str, str, str, dict[str, Any]], None] | None = None) -> None:
        self.state = AcquisitionState.IDLE
        self.profile: dict[str, Any] | None = None
        self.session_id: str | None = None
        self._port: Any = None
        self._windows_rx: WindowsReceive | None = None
        self._buffer_status: dict[str, Any] | None = None
        self._missing_tail = 0
        self._end_reply_pending = False
        self._port_failed = False
        self._control = threading.RLock()
        # stop_debug joins the reader under _control. Serialize stop against
        # actual writes without making the reader take that lock.
        self._command_gate = threading.RLock()
        self._cancel = threading.Event()
        self._worker: threading.Thread | None = None
        self._frames: queue.Queue[DeviceEvent] = queue.Queue(maxsize=32)
        self._last: DeviceEvent | None = None
        self._error: DeviceError | None = None
        self._stop_error: DeviceError | None = None
        self._trace: deque[dict[str, Any]] = deque(maxlen=32)
        self._continuous = False
        self._command_sent = False
        self._end_sent = False
        self._stop_confirmed = False
        self._settings: dict[str, Any] = {}
        self.capture_phase = "idle"
        self._exit_gate = exit_gate
        self._on_notice = on_notice

    def _check_exit(self) -> None:
        if self._exit_gate is not None and self._exit_gate.is_set():
            raise DeviceError("device_exit_in_progress", "程序正在停止设备，不能开始新的真实采集", status_code=409)

    def connect(self, profile: dict[str, Any], *, correlation_id: str) -> DeviceEvent:
        with self._control:
            self._check_exit()
            if self._port is not None or self._stop_error is not None:
                raise DeviceError("device_busy", "请先停止并断开当前设备", status_code=409)
            normalized = validate_profile(profile)
            if normalized["transport"] != "serial" or not normalized["enabled"]:
                raise DeviceError("serial_profile_invalid", "请选择已启用的真实串口设备档案")
            if normalized["baud_rate"] not in {460800, 921600}:
                raise DeviceError("serial_baud_unsupported", "旧设备接口仅确认支持460800或921600波特率")
            # These are the six-CCD transfer dimensions verified against old
            # source and all original ACQ fixtures. Other hardware needs evidence.
            if (normalized["frame_count"], normalized["ccds_per_frame"], normalized["points_per_ccd"]) != (3, 2, 2048):
                raise DeviceError("serial_layout_unsupported", "真实接口当前支持旧设备的3组×2CCD×2048点布局")
            self.profile = normalized
            self.state = AcquisitionState.CONNECTING
            try:
                self._open_port()
                self._reset_buffers(output=True)
                time.sleep(.1)  # uSioLink.Open
            except (OSError, ValueError, serial.SerialException) as exc:
                self.state = AcquisitionState.ERROR
                try:
                    self._close_port()
                except (OSError, serial.SerialException) as close_error:
                    raise DeviceError("serial_stop_unconfirmed", "无法确认串口已关闭，请检查设备状态",
                                      status_code=409) from close_error
                raise DeviceError("serial_open_failed", f"无法打开COM{normalized['port']}，请检查蓝牙设备是否已配对并开机、端口是否正确或被其他程序占用",
                                  details={"port": f"COM{normalized['port']}", "reason": str(exc)}, status_code=409) from exc
            self.state = AcquisitionState.CONNECTED
            return DeviceEvent("connected", self.state, correlation_id=correlation_id,
                               message="串口已打开，仪器响应需开始采集后确认", details={"instrument_verified": False})

    def _open_port(self) -> None:
        self._port = serial.Serial(
            port=f"COM{self.profile['port']}", baudrate=self.profile["baud_rate"],
            bytesize=serial.EIGHTBITS, parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_TWO,
            timeout=_READ_TIMEOUT, write_timeout=.1, xonxoff=False, rtscts=False, dsrdtr=False,
        )
        self._windows_rx = WindowsReceive.for_port(self._port)

    def _reset_buffers(self, *, output: bool = False) -> None:
        if self._windows_rx is not None:
            self._windows_rx.purge(output=output)
            return
        self._port.reset_input_buffer()
        if output:
            self._port.reset_output_buffer()

    def _prepare_receiver(self) -> None:
        if self._windows_rx is None:
            if self._settings["receive_early"] and hasattr(self._port, "set_buffer_size"):
                self._port.set_buffer_size(rx_size=64 * 1024, tx_size=4096)
            return
        # SetupComm can succeed even if the driver ignores its recommendation.
        info = self._windows_rx.configure(64 * 1024, 4096)
        self._buffer_status = info
        reported = info["reported_rx"]
        suffix = f"申请 {info['requested_rx']} 字节，驱动报告 {reported} 字节" if reported else "驱动未报告有效接收容量"
        if not info["setup_ok"]:
            suffix = f"设置失败（{info['setup_error']}） · {suffix}"
        self._notice("serial_buffer", "串口接收缓冲", severity="info" if info["verified"] else "warning",
                     suffix=suffix, **info)

    def prepare_capture(self, *, pre_seconds: float, burn_seconds: float, burn_count: int,
                        dark_seconds: float, dark_count: int, countdown_seconds: float = 0,
                        correlation_id: str, continuous: bool = False, motor_turn=None,
                        connection_test: bool = False, receive_early: bool = False,
                        sample_capture: bool = False, debug_stop: threading.Event | None = None) -> DeviceEvent:
        with self._control:
            self._check_exit()
            if self.state != AcquisitionState.CONNECTED or self._worker and self._worker.is_alive():
                raise DeviceError("device_not_ready", "设备未连接或正在采集", status_code=409)
            pre = legacy_ticks(pre_seconds, "预激时间", maximum=10)
            burn = legacy_ticks(burn_seconds, "燃烧周期", minimum=1, maximum=2)
            dark = legacy_ticks(dark_seconds, "暗帧周期", minimum=1, maximum=2) if dark_count else 0
            if not 1 <= burn_count <= 255 or not 0 <= dark_count <= 20 or burn_count + dark_count + 1 > 255:
                raise DeviceError("serial_count_invalid", "真实设备燃烧帧、暗帧与转换帧总数不能超过255")
            if not math.isfinite(countdown_seconds) or not 0 <= countdown_seconds <= 600:
                raise DeviceError("serial_countdown_invalid", "倒计时超出范围")
            self._continuous = continuous
            sample_capture = sample_capture and not continuous and not connection_test
            self._settings = dict(pre=pre, burn=burn, dark=dark, burns=burn_count, darks=dark_count,
                                  countdown=countdown_seconds, correlation_id=correlation_id, motor_turn=motor_turn,
                                  sample_capture=sample_capture,
                                  receive_early=receive_early or continuous or connection_test or sample_capture)
            self.session_id = str(uuid.uuid4())
            self._frames = queue.Queue(maxsize=1 if continuous else 32)
            self._last = None
            self._error = self._stop_error = None
            self._command_sent = self._end_sent = self._stop_confirmed = False
            self._end_reply_pending = False
            self._missing_tail = 0
            self._buffer_status = None
            if debug_stop is not None:
                # A stop may already have arrived while the service was preparing.
                self._cancel = debug_stop
            else:
                self._cancel.clear()
            self.capture_phase = "turning" if motor_turn else "countdown"
            self._trace.clear()
            return DeviceEvent("prepared", self.state, correlation_id=correlation_id,
                               message="真实采集已准备", details={"transport": "serial", "effective_pre_seconds": max(8, pre) * .25})

    def begin_capture(self) -> None:
        with self._control:
            self._check_exit()
            if self._worker and self._worker.is_alive():
                raise DeviceError("device_busy", "采集已在运行", status_code=409)
            self.state = AcquisitionState.DEBUGGING
            self._worker = threading.Thread(target=self._run, name="legacy-ccd-reader", daemon=True)
            self._worker.start()

    def start_debug(self, *, sample: str, seed: int, fault_frame: int | None, correlation_id: str,
                    debug_stop: threading.Event | None = None) -> DeviceEvent:
        if fault_frame is not None:
            raise DeviceError("serial_simulation_invalid", "真实设备不支持模拟故障参数")
        event = self.prepare_capture(pre_seconds=0, burn_seconds=1, burn_count=1, dark_seconds=0,
                                     dark_count=0, continuous=True, correlation_id=correlation_id, debug_stop=debug_stop)
        self.begin_capture()
        return DeviceEvent("started", self.state, correlation_id=correlation_id, message="真实CCD连续调试已开始",
                           details=event.details)

    def _notice(self, kind: str, message: str, *, started: int | None = None, completed: str = '',
                suffix: str = '', severity: str = 'info', **details: Any) -> None:
        if self._on_notice is None:
            return
        tick = time.perf_counter_ns()
        text = f'{message} Freq: {tick // 1_000_000}'
        if started is not None:
            text = f'{message} Freq: {started} · {completed} Freq: {tick // 1_000_000}'
        if suffix:
            text += f' · {suffix}'
        self._on_notice(kind, text, severity, {
            'tick_ns': tick, 'start_ms': started, 'end_ms': tick // 1_000_000,
            'session_id': self.session_id, 'correlation_id': self._settings['correlation_id'],
            'port': self.profile['port'], 'phase': self.capture_phase, **details,
        })

    def _write(self, payload: bytes) -> None:
        started = time.perf_counter_ns() // 1_000_000
        with self._command_gate:
            if payload != b"\x00":
                if self._exit_gate is not None and self._exit_gate.is_set():
                    self._cancel.set()
                if self._cancel.is_set():
                    raise InterruptedError
                self._command_sent = True  # even a partial start requires stop
            count = self._port.write(payload)
        self._trace.append({"direction": "tx", "hex": payload.hex(), "bytes": count})
        if count != len(payload):
            self._notice('command_incomplete', '发送指令', started=started, completed='写入不完整',
                         suffix=f'{payload.hex(" ").upper()} · {count}/{len(payload)} 字节', severity='error',
                         command_hex=payload.hex(), bytes_written=count)
            raise DeviceError("serial_write_incomplete", "串口命令未完整发送", details={"expected": len(payload), "actual": count})
        if payload == b"\x00":
            self._end_sent = True
            self._end_reply_pending = True
        self._notice('command_sent', '发送指令', started=started, completed='指令完毕',
                     suffix=payload.hex(' ').upper(), command_hex=payload.hex(), bytes_written=count)

    def _wait_until(self, deadline: float) -> bool:
        while not self._cancel.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            self._cancel.wait(remaining)
        return False

    @property
    def _transfer_seconds(self) -> float:
        return ACQ_BYTES * 11 / self.profile["baud_rate"]  # 1 start + 8 data + 2 stop

    @property
    def _margin(self) -> float:
        return max(.2, self.profile["protection_time_ms"] / 1000)

    def _read_transfer(self, *, extra_wait: float = 0, sample_window: tuple[int, float] | None = None) -> bytes:
        started = time.monotonic()
        started_ns = time.perf_counter_ns()
        deadline = started + self._transfer_seconds + self._margin + extra_wait
        # Never borrow the start of the next cycle to complete a short transfer.
        # Allow one blocking read and the legacy clock correction lead time.
        cutoff = sample_window[1] - _READ_TIMEOUT - _CLOCK_CORRECTION_LEAD_SECONDS if sample_window else deadline
        ending = self._end_reply_pending
        # One END permits ONE transfer attempt. A failed final measurement must
        # not be followed by a second, unsolicited read to 'confirm' that END.
        self._end_reply_pending = False
        previous_missing, self._missing_tail = self._missing_tail, 0
        gap_size = previous_missing
        read = self._windows_rx.read if self._windows_rx is not None else self._port.read
        payload = bytearray()
        initial = None
        idle = False
        chunks = empty_reads = 0
        first_ms = None
        while len(payload) < ACQ_BYTES and time.monotonic() < cutoff:
            if not ending and self._cancel.is_set():
                raise InterruptedError
            if time.monotonic() >= deadline:
                if not sample_window or not payload or self._cancel.is_set():
                    break
                if initial is None:
                    initial = len(payload)
            try:
                chunk = read(ACQ_BYTES - len(payload))
            except DeviceError as exc:
                # Preserve what was safely returned before the driver fault.
                exc.details.update(received=len(payload), chunks=chunks, empty_reads=empty_reads,
                                   duration_ms=round((time.perf_counter_ns() - started_ns) / 1e6, 3))
                raise
            if not ending and self._cancel.is_set():
                raise InterruptedError
            if not chunk:
                empty_reads += 1
                idle = bool(payload)
                continue
            now = time.monotonic()
            if sample_window and now >= sample_window[1]:
                raise DeviceError("serial_frame_boundary", "接收已跨入下一周期，无法确认帧边界",
                                  details={"received": len(payload), "incoming": len(chunk),
                                           "overrun_ms": round((now - sample_window[1]) * 1000, 3)})
            if idle and (ending or gap_size):
                # Never search for a zero in ADC data. Only quarantine an exact
                # previous deficit separated from the new burst by a read timeout.
                if previous_missing and len(payload) == previous_missing:
                    self._notice("frame_tail_quarantined", "已隔离上次缺帧的迟到数据", severity="warning",
                                 suffix=f"{len(payload)} 字节", byte_length=len(payload),
                                 sha256=hashlib.sha256(payload).hexdigest())
                    payload.clear()
                    previous_missing = 0
                    chunks = 0
                    initial = first_ms = None
                else:
                    raise DeviceError("serial_frame_boundary", "检测到间隔分开的数据，无法确认属于同一次传输",
                                  details={"prefix_bytes": len(payload), "incoming": len(chunk),
                                           "prefix_sha256": hashlib.sha256(payload).hexdigest(),
                                               "previous_missing": previous_missing, "ending": ending})
            idle = False
            chunks += 1
            if first_ms is None:
                first_ms = round((time.perf_counter_ns() - started_ns) / 1e6, 3)
            payload.extend(chunk)
        digest = hashlib.sha256(payload).hexdigest()
        headers = list(payload[::ACQ_FRAME_BYTES])
        metrics = {"chunks": chunks, "empty_reads": empty_reads, "first_read_ms": first_ms,
                   "duration_ms": round((time.perf_counter_ns() - started_ns) / 1e6, 3)}
        if self._windows_rx is not None:
            metrics["high_water_rx"] = self._windows_rx.high_water
        self._trace.append({"direction": "rx", "bytes": len(payload), "sha256": digest, "headers": headers, **metrics})
        if len(payload) != ACQ_BYTES:
            raise DeviceError("serial_frame_incomplete", "CCD数据未完整接收，采集已中止",
                              details={"expected": ACQ_BYTES, "actual": len(payload), "sha256": digest,
                                       "headers": headers, **metrics})
        # A live driver can finish the remainder just after reaching the
        # expected length. Observe without consuming the next byte. Include
        # the burn-to-dark transition, which does not call _capture_frame.
        if ending or gap_size or (self._windows_rx is not None and sample_window is not None):
            if self._windows_rx is not None:
                if ending or gap_size:
                    time.sleep(_READ_TIMEOUT)
                queued = self._windows_rx.pending("transfer_boundary")
            else:
                queued = getattr(self._port, "in_waiting", 0)
            if queued or (sample_window and time.monotonic() >= sample_window[1]):
                raise DeviceError("serial_frame_boundary", "帧边界不明确，未采纳本次数据",
                                  details={"queued_rx": queued, "previous_missing": gap_size,
                                           "ending": ending, "headers": headers, "sha256": digest})
        if initial is not None and headers == [ACQ_HEADER_GOOD] * ACQ_FRAME_COUNT:
            frame_index = sample_window[0]
            self._notice('frame_tail_received', 'CCD 延迟接收', severity='warning',
                         suffix=f'第 {frame_index + 1} 次 · 初收 {initial} 字节，已补收至 {ACQ_BYTES} 字节',
                         frame_index=frame_index, actual=initial, expected=ACQ_BYTES)
        return bytes(payload)

    def _parse(self, payload: bytes) -> dict[str, Any]:
        return parse_acq_frame(payload, mirror=self.profile["mirror"], ccd_indices=self.profile["ccd_indices"])

    def _read_stop_response(self) -> None:
        if not self._end_reply_pending:
            raise DeviceError("serial_stop_boundary", "没有可独立确认的本次结束响应，请重试停止")
        stop_cycle = max(self._settings["burn"], self._settings["dark"]) * .25
        payload = self._read_transfer(extra_wait=stop_cycle)
        self._validate_stop_response(payload)

    def _validate_stop_response(self, payload: bytes) -> None:
        # Legacy end responses may have a non-zero first status. Do not use
        # them as spectra or accept shifted data at the two group boundaries.
        headers = list(payload[::ACQ_FRAME_BYTES])
        if headers[1:] != [ACQ_HEADER_GOOD] * (ACQ_FRAME_COUNT - 1):
            raise DeviceError("serial_stop_boundary", "结束响应的组边界异常，未确认停机",
                              details={"headers": headers, "sha256": hashlib.sha256(payload).hexdigest()})
        # WindowsReceive already observed a complete quiet interval above.
        if self._windows_rx is None and self._port.read(1):
            raise DeviceError("serial_stop_boundary", "结束响应后仍有额外字节，未确认停机",
                              details={"expected": ACQ_BYTES, "extra_bytes_at_least": 1})
        self._stop_confirmed = True
        self._stop_error = None
        self._notice('stop_confirmed', '中止成功', suffix='已收到完整结束响应')

    def _issue_stop(self, *, retry: bool = False) -> None:
        # Flush only *before* an explicit abort/retry. Do not discard the
        # scheduled final measurement or any part of the response after END.
        self._end_reply_pending = False
        self._stop_confirmed = False
        self._missing_tail = 0
        clean = False
        try:
            self._reset_buffers(output=retry)
            if self._windows_rx is not None:
                queued = self._windows_rx.pending("before_stop")
                if queued:
                    raise DeviceError("serial_stop_boundary", "结束指令前仍有残留数据，未确认停机",
                                      details={"queued_rx": queued})
            clean = True
        finally:
            # Failure to establish a clean boundary must not suppress END.
            self._write(b"\x00")
            self._end_reply_pending = clean

    def _retry_end_command(self) -> None:
        self._notice('stop_waiting', '重试停止')
        if self._port_failed:
            # An earlier close itself failed. Never write through this handle.
            self._close_port()
        if self._port is None:
            # Use this session's normalized profile, never the currently
            # selected device. A retry must not prepare or replay a capture.
            self._open_port()
            time.sleep(.1)  # uSioLink.Open
            self._prepare_receiver()
        # Bytes left over from the previous attempt cannot confirm this stop.
        self._issue_stop(retry=True)
        self._read_stop_response()

    def _record_stop_failure(self, message: str, exc: Exception, correlation_id: str, *, retry: bool = False) -> DeviceError:
        response_error = exc.detail() if isinstance(exc, DeviceError) else {"message": str(exc)}
        self._stop_error = DeviceError("serial_stop_unconfirmed", message, status_code=409,
                                       details={"reason": str(exc), "response_error": response_error,
                                                "correlation_id": correlation_id})
        # A finite capture normally closes in disconnect(). A failed explicit
        # stop retry exits before that step, so discard its broken handle here.
        # Keep the stop error, the original profile and any usable port.
        if ((self._continuous or retry) and self._port is not None
                and isinstance(exc, (OSError, serial.SerialException))
                and not isinstance(exc, (TimeoutError, BlockingIOError, serial.SerialTimeoutException))):
            self._port_failed = True
            try:
                self._close_port()
            except (OSError, serial.SerialException) as close_error:
                self._stop_error.details["close_error"] = str(close_error)
        self._notice('stop_unconfirmed', '中止未确认', suffix=message, severity='error',
                     code=self._stop_error.code, response_error=response_error, correlation_id=correlation_id)
        return self._stop_error

    def _capture_frame(self, phase: str, index: int, started: float, *, extra_wait: float = 0,
                       exposure_started_at: float | None = None, next_cycle: float | None = None) -> float:
        if self._cancel.is_set():
            raise InterruptedError
        if exposure_started_at is not None:
            exposure_started_at = min(exposure_started_at, time.monotonic())
        receive_start_ms = time.perf_counter_ns() // 1_000_000
        try:
            if next_cycle is None:
                payload = self._read_transfer(extra_wait=extra_wait)
            else:
                payload = self._read_transfer(extra_wait=extra_wait, sample_window=(index, next_cycle))
        except DeviceError as exc:
            exc.details.update(frame_index=index, receive_start_ms=receive_start_ms,
                               receive_end_ms=time.perf_counter_ns() // 1_000_000)
            # A missing tail with all three group headers intact has a known
            # time slot. No signal, bad framing and stop receipts remain fatal.
            if (next_cycle is None or self._cancel.is_set() or exc.code != 'serial_frame_incomplete'
                    or exc.details.get('headers') != [ACQ_HEADER_GOOD] * ACQ_FRAME_COUNT):
                raise
            received_at = time.monotonic()
            self._missing_tail = ACQ_BYTES - exc.details["actual"]
            label = '燃烧' if phase == 'burn' else '空白'
            message = (f"{label}第 {index + 1} 次 · 应收 {ACQ_BYTES} 字节，实收 {exc.details['actual']} 字节"
                       " · 已标记缺帧，继续采集")
            self._notice('frame_gap', 'CCD 接收告警', suffix=message, severity='warning',
                         code=exc.code, error_details=exc.details)
            self._enqueue(DeviceEvent('frame_gap', AcquisitionState.DEBUGGING, message=message,
                correlation_id=self._settings['correlation_id'], frame_index=index, details={
                    **exc.details, 'code': exc.code, 'byte_length': exc.details['actual'],
                    'phase': phase, 'phase_index': index, 'transport': 'serial',
                    'elapsed_ms': (received_at - started) * 1000}))
            return received_at
        if self._cancel.is_set():
            # END can already be on the wire when a stop interrupts the last
            # read. Consume its single reply as a receipt, never a measurement.
            if self._end_sent:
                self._validate_stop_response(payload)
            raise InterruptedError
        received_at = time.monotonic()
        receive_end_ms = time.perf_counter_ns() // 1_000_000
        parsed = self._parse(payload)
        event = DeviceEvent("frame", AcquisitionState.DEBUGGING, correlation_id=self._settings["correlation_id"],
            frame_index=index, frame_count=3, ccds=parsed["ccds"], details={
                **{key: parsed[key] for key in ("sha256", "frame_size", "byte_length", "headers", "mirror", "ccd_indices")},
                "transport": "serial", "phase": phase, "phase_index": index,
                "receive_start_ms": receive_start_ms, "receive_end_ms": receive_end_ms,
                **({"exposure_started_at": exposure_started_at} if exposure_started_at is not None else {}),
                "elapsed_ms": (time.monotonic() - started) * 1000,
                "communication": list(self._trace),
                **({"turn_position": self._settings["turn_position"]} if "turn_position" in self._settings else {}),
            })
        if not self._continuous and self._settings.get("motor_turn"):
            final_phase = "dark" if self._settings["darks"] else "burn"
            final_count = self._settings["darks"] or self._settings["burns"]
            if phase == final_phase and index + 1 == final_count:
                self._settings["final_event"] = event
                return received_at
        self._enqueue(event)
        return received_at

    def _enqueue(self, event: DeviceEvent) -> None:
        if self._continuous:
            try:
                self._frames.get_nowait()  # alignment observes the newest frame
            except queue.Empty:
                pass
        try:
            self._frames.put_nowait(event)
        except queue.Full as exc:
            raise DeviceError("serial_consumer_stalled", "采集保存未及时处理，已停止设备以避免丢帧") from exc

    def _run(self) -> None:
        s = self._settings
        correlation_id = s["correlation_id"]
        motor, angle = s["motor_turn"] or (None, None)
        monitoring = threading.Event()
        monitor = None
        motor_errors = []
        try:
            if motor is not None:
                self._notice('motor_turning', f'正在定位转角 {angle:g}°')
                s["turn_position"] = motor.position(angle, correlation_id, self._cancel)
                self._notice('motor_positioned', f'转角 {angle:g}° 已到位', **s["turn_position"])
                def watch_position():
                    while not monitoring.wait(1):
                        try:
                            motor.verify_position()
                        except DeviceError as exc:
                            motor_errors.append(exc)
                            self.request_stop()
                            return
                monitor = threading.Thread(target=watch_position, name="ccd-motor-position-monitor", daemon=True)
                monitor.start()
            self.capture_phase = "countdown"
            if not self._wait_until(time.monotonic() + s["countdown"]):
                return
            self.capture_phase = "pre_excitation"
            self._prepare_receiver()
            if self._cancel.is_set():
                return
            self._reset_buffers(output=True)
            self._write(bytes((0xF0, s["pre"], s["burn"], 0 if self._continuous else s["burns"] + s["darks"] + 1, 0xF0)))
            started = time.monotonic()
            pre_ticks = max(8, s["pre"])
            pre_end = started + pre_ticks * .25
            if not self._wait_until(pre_end + .5):
                return
            self._reset_buffers()  # old wsPre discards pre-excitation data
            self.capture_phase = "burn"
            if not self._continuous and s["burns"] == 1:
                self._write(bytes((s["dark"],)))
            index = 0
            # Data may already be streaming during the protection margin.
            # Read at the cycle boundary and keep the same deadline.
            read_delay = 0 if s["receive_early"] else self._margin
            extra_wait = self._margin - read_delay
            burn_ticks = s["burn"]
            burn_period = burn_ticks * .25
            next_read_at = pre_end + burn_period + read_delay
            next_correction_ticks = _CLOCK_CORRECTION_TICKS
            while self._continuous or index < s["burns"]:
                if not self._wait_until(next_read_at):
                    return
                next_cycle = None
                if s["sample_capture"] and (index + 1 < s["burns"] or s["darks"]):
                    # uCcdThread.CorrectTimer: transition follows the last burn by 1 s.
                    period = burn_period if index + 1 < s["burns"] else 1.
                    next_cycle = min(next_read_at, time.monotonic()) + period
                received_at = self._capture_frame(
                    "burn", index, started, extra_wait=extra_wait, next_cycle=next_cycle,
                    exposure_started_at=next_read_at - burn_period if self._continuous else None,
                )
                index += 1
                next_read_at += burn_period
                # uCcdThread counts pre-excitation and the first burn cycle
                # before counting successful reads toward CorrectPeriod.
                if self._continuous and pre_ticks + (index + 1) * burn_ticks >= next_correction_ticks:
                    transfer_ms = int(self._transfer_seconds * 1000)
                    corrected_read_at = received_at + burn_period - transfer_ms / 1000 - _CLOCK_CORRECTION_LEAD_SECONDS
                    adjustment_ms = (corrected_read_at - next_read_at) * 1000
                    next_read_at = corrected_read_at
                    next_correction_ticks += _CLOCK_CORRECTION_TICKS
                    self._notice('clock_corrected', '时钟校正',
                                 suffix=f'第 {index} 帧后，下一次接收调整 {adjustment_ms:+.1f} ms',
                                 frame_index=index - 1, adjustment_ms=round(adjustment_ms, 3))
                if not self._continuous and index == s["burns"] - 1 and not self._cancel.is_set():
                    self._write(bytes((s["dark"],)))
            if s["darks"]:
                if self._cancel.is_set():
                    return
                # wsTurn consumes a complete transition transfer, never a dark frame.
                transition_start = time.perf_counter_ns() // 1_000_000
                self._parse(self._read_transfer(extra_wait=s["dark"] * .25))
                if self._cancel.is_set():
                    return
                dark_period = s["dark"] * .25
                dark_origin = time.monotonic() - self._transfer_seconds
                self._notice('dark_transition', '状态转换', started=transition_start, completed='转换完成',
                             suffix='切换至空白采集', phase='transition')
                self.capture_phase = "dark"
                if s["darks"] == 1:
                    self._write(b"\x00")
                for index in range(s["darks"]):
                    next_cycle = (dark_origin + (index + 2) * dark_period
                                  if s["sample_capture"] and index + 1 < s["darks"] else None)
                    self._capture_frame("dark", index, started, extra_wait=dark_period, next_cycle=next_cycle)
                    if index == s["darks"] - 2 and not self._cancel.is_set():
                        self._write(b"\x00")
            if not self._end_sent or self._end_reply_pending:
                raise DeviceError("serial_stop_boundary", "未收到本次结束指令对应的最终传输")
            self._stop_confirmed = True  # validated final transfer after END
            if motor is not None:
                monitoring.set()
                monitor.join()
                if motor_errors:
                    raise motor_errors[0]
                if not self._cancel.is_set():
                    motor.verify_position()
                    try:
                        self._frames.put_nowait(s["final_event"])
                    except queue.Full as exc:
                        raise DeviceError("serial_consumer_stalled", "采集保存未及时处理，已停止设备以避免丢帧") from exc
            self._notice('measurement_ended', '设备测量结束')
        except InterruptedError:
            pass
        except (DeviceError, OSError, ValueError, serial.SerialException) as exc:
            self._error = exc if isinstance(exc, DeviceError) else DeviceError("serial_io_failed", f"串口通信失败：{exc}")
            label = '转角电机异常' if self._error.code.startswith('motor_') else 'CCD 通信异常'
            suffix = self._error.message
            details = self._error.details
            if self._error.code == 'serial_frame_incomplete':
                if (index := details.get('frame_index')) is not None:
                    suffix += f" · 第 {index + 1} 次"
                suffix += f" · 应收 {details['expected']} 字节，实收 {details['actual']} 字节"
            self._notice('communication_fault', label, suffix=suffix,
                         severity='error', code=self._error.code, error_details=details)
        finally:
            monitoring.set()
            if monitor is not None:
                monitor.join()
            if motor_errors and self._error is None:
                self._error = motor_errors[0]
                self._notice('communication_fault', '转角电机异常', suffix=self._error.message,
                             severity='error', code=self._error.code)
            if self._command_sent and not self._stop_confirmed:
                self._notice('stop_waiting', '等待中止')
                try:
                    if not self._end_sent:
                        self._issue_stop()
                    self._read_stop_response()
                except (DeviceError, OSError, ValueError, serial.SerialException) as exc:
                    self._record_stop_failure("结束指令未获完整响应，请检查仪器状态", exc, correlation_id)
            if motor is not None and s.get("turn_position") and (self._error or self._cancel.is_set()):
                try:
                    motor.stop()
                except DeviceError as exc:
                    self._stop_error = exc
                    self._notice('motor_stop_unconfirmed', '电机停止未确认', suffix=exc.message,
                                 severity='error', code=exc.code)
            self.state = AcquisitionState.ERROR if self._error or self._stop_error else AcquisitionState.CONNECTED

    def wait_for_capture_end(self) -> None:
        if self._worker is not None:
            self._worker.join()
        if self.capture_error:
            raise self.capture_error

    def next_capture_event(self) -> DeviceEvent | None:
        try:
            self._last = self._frames.get_nowait()
        except queue.Empty:
            if self.capture_error:
                raise self.capture_error
            return None
        return self._last

    @property
    def pending_frames(self) -> bool:
        return not self._frames.empty()

    @property
    def capture_error(self) -> DeviceError | None:
        # Unconfirmed physical stop takes precedence over the triggering fault.
        if self._stop_error and self._stop_error.code == "motor_stop_unconfirmed":
            return self._stop_error
        return self._error or self._stop_error

    @property
    def turn_position(self) -> dict[str, Any] | None:
        return self._settings.get("turn_position")

    @property
    def stop_requested(self) -> bool:
        return self._cancel.is_set()

    def request_stop(self, *, debug_stop: threading.Event | None = None) -> None:
        with self._command_gate:
            (self._cancel if debug_stop is None else debug_stop).set()

    def _require_connection_test_finished(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            raise DeviceError("serial_stop_unconfirmed", "连接测试尚在收尾，请稍后重试停止", status_code=409)

    def close_connection_test_port(self) -> None:
        with self._control:
            self._require_connection_test_finished()
            try:
                self._close_port()
            except (OSError, serial.SerialException) as exc:
                raise DeviceError("serial_stop_unconfirmed", "连接测试的串口未能关闭",
                                  details={"reason": str(exc)}, status_code=409) from exc
            self.state = AcquisitionState.IDLE

    def retry_connection_test_stop(self) -> None:
        with self._control:
            self._require_connection_test_finished()
            try:
                if self._command_sent and not self._stop_confirmed:
                    self._retry_end_command()
            except (DeviceError, OSError, ValueError, serial.SerialException) as exc:
                raise DeviceError("serial_stop_unconfirmed", "重试停止未收到完整回执",
                                  details={"reason": str(exc)}, status_code=409) from exc
            finally:
                self.close_connection_test_port()

    def confirm_stop(self, *, correlation_id: str) -> None:
        """Retain a failed shutdown until a fresh stop can be confirmed."""
        with self._control:
            error = self._stop_error or self._error
            if error is None or error.code not in {"motor_stop_unconfirmed", "serial_stop_unconfirmed"}:
                return
            if self._worker and self._worker.is_alive():
                try:
                    self.stop_debug(correlation_id=correlation_id)
                    return
                except DeviceError as exc:
                    if self._worker.is_alive():
                        raise
                    error = exc
            if error.code == "motor_stop_unconfirmed":
                motor, _ = self._settings["motor_turn"]
                motor.stop()
                self._stop_error = None
                if self._error is error:
                    self._error = None
            elif not self._command_sent and not self._stop_confirmed:
                raise error
            if self._command_sent and not self._stop_confirmed:
                try:
                    self._retry_end_command()
                except (DeviceError, OSError, ValueError, serial.SerialException) as exc:
                    raise self._record_stop_failure("重试停止未收到完整回传", exc, correlation_id, retry=True) from exc
            self._stop_error = None

    def step_debug(self, *, correlation_id: str) -> DeviceEvent:
        event = self.next_capture_event()
        return event or DeviceEvent("waiting", self.state, correlation_id=correlation_id,
            ccds=self._last.ccds if self._last else [], message="等待真实CCD数据",
            details=self._last.details if self._last else {"transport": "serial"})

    def stop_debug(self, *, correlation_id: str) -> DeviceEvent:
        with self._control:
            self.request_stop()
            if self._worker and self._worker.is_alive():
                timeout = max(self._settings["burn"], self._settings["dark"]) * .25 + 2 * (self._transfer_seconds + self._margin) + 1
                self._worker.join(timeout=timeout + (60 if self._settings.get("motor_turn") else 0))
                if self._worker.is_alive():
                    self._stop_error = DeviceError("serial_stop_unconfirmed", "串口停止超时，请检查仪器状态")
                    self._notice('stop_unconfirmed', '中止未确认', suffix=self._stop_error.message,
                                 severity='error', code=self._stop_error.code)
            if self._stop_error or self._error and self._error.code == "motor_stop_unconfirmed":
                raise self._stop_error or self._error
            if self._port is not None:
                self.state = AcquisitionState.CONNECTED
            self.session_id = None
            return DeviceEvent("stopped", self.state, correlation_id=correlation_id,
                               message="真实采集已停止", details={"stop_confirmed": self._stop_confirmed,
                               "command_sent": self._command_sent, "physical_safe_state": "unverified"})

    def _close_port(self, *, retry_unused: bool = False) -> None:
        if self._port is not None:
            try:
                self._port.close()
            except (OSError, serial.SerialException):
                # A handoff can fail before the first capture. Retry close on
                # this same unused handle once, without any instrument command.
                if not retry_unused or self._worker is not None or self._command_sent or self._stop_error:
                    raise
                self._port.close()
            self._port = None
            self._windows_rx = None
            self._port_failed = False

    def disconnect(self, *, correlation_id: str) -> DeviceEvent:
        if self._port is None and not (self._worker and self._worker.is_alive()):
            if self._continuous and self._stop_error and self.state == AcquisitionState.ERROR:
                raise self._stop_error
            self.state = AcquisitionState.IDLE
            self.session_id = None
            return DeviceEvent("disconnected", self.state, correlation_id=correlation_id,
                               message="串口已关闭", details={"stop_confirmed": self._stop_confirmed,
                               "physical_safe_state": "unverified"})
        try:
            event = self.stop_debug(correlation_id=correlation_id)
        finally:
            try:
                self._close_port(retry_unused=True)
            except (OSError, serial.SerialException) as exc:
                raise DeviceError("serial_stop_unconfirmed", "无法确认串口已关闭，请检查设备状态",
                                  status_code=409) from exc
            finally:
                self.state = AcquisitionState.IDLE if self._port is None else AcquisitionState.ERROR
                self.session_id = None
        return DeviceEvent("disconnected", self.state, correlation_id=correlation_id, message="串口已关闭", details=event.details)

    def diagnostics(self) -> dict[str, Any]:
        return {"adapter": "legacy-ccd-serial", "state": self.state.value, "session_id": self.session_id,
                "connected": self._port is not None, "port": f"COM{self.profile['port']}" if self.profile else None,
                "profile_id": self.profile.get("id") if self.profile else None,
                "instrument_responded": self._last is not None,
                "last_error": (self._stop_error or self._error).detail() if self._stop_error or self._error else None,
                "contract": {"frame_count": 3, "ccds_per_frame": 2, "points_per_ccd": 2048, "frame_size": 8193, "byte_length": 24579},
                "stop_confirmed": self._stop_confirmed, "physical_safe_state": "unverified", "trace": list(self._trace),
                **({"receive_buffer": self._buffer_status} if self._buffer_status else {})}


def monitor_capture(adapter: SerialAcqAdapter, advance: Callable[[], Any], fail: Callable[[str], Any]) -> None:
    """Persist serial captures independently of the current page/polling rate."""
    capture_port = adapter._port

    def run() -> None:
        while True:
            cancelled = adapter._cancel.wait(.03)
            if cancelled and adapter.capture_error is None:
                if adapter._settings.get("motor_turn") and adapter._worker and adapter._worker.is_alive():
                    threading.Event().wait(.03)
                    continue
                return
            try:
                result = advance()
                if result["status"] in {"completed", "between_repeats", "failed", "stopped"}:
                    return
            except Exception as exc:
                # A simultaneous explicit HTTP command may hold the task lock.
                if getattr(exc, "code", "") in {"acquisition_task_busy", "dispersion_task_busy"}:
                    continue
                try:
                    fail(str(exc))
                finally:
                    # A failed task may already be visible and an explicit stop
                    # retry may own a new handle. Only clean up this capture.
                    with adapter._control:
                        if capture_port is not None and adapter._port is capture_port:
                            try:
                                adapter.disconnect(correlation_id="serial-save-failure")
                            except DeviceError:
                                pass
                return
    threading.Thread(target=run, name="serial-capture-save", daemon=True).start()
