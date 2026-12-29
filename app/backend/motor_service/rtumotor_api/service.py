"""Single-axis motor service with startup reference and via-zero positioning.

Automatic physical stop detection remains unconfigured; the operator confirms
an externally completed startup home/release sequence before real positioning.
"""
from __future__ import annotations

import copy
import math
import threading
import time
import uuid
from collections import deque, OrderedDict
from contextlib import contextmanager
from fractions import Fraction

from .schemas import MotorProfile, MotorParameters
from .protocol import CONTROL, MotorError, RtuClient, SimulatedTransport, serial_client
from .ports import inspect_bluetooth_port
from .maintenance import RestartLimiter
from .timing import complete_timing
from .diagnostics import EXTRA_READ_REGISTERS, explain_error, explain_register


PARAMETER_REGISTERS = ("resolution", "pulse_length", "current_min", "current_max", "current_set",
                       "current_low", "velocity_set", "velocity_start", "velocity_factor",
                       "input_type", "bus_watchdog_ms", "velocity_filter_com",
                       "current_low_wait_ms", "velocity_filter", "velocity_zero", "velocity_filter_zero",
                       "position_error_alarm", "position_error_allowed", "time_error_allowed",
                       "bus_address", "bus_baud", "port_config")

REFERENCE_REGISTERS = ("resolution", "pulse_length", "input_type", "port_config")


def angle_to_pulse(angle: float | Fraction, profile: MotorProfile) -> int:
    if isinstance(angle, bool) or not math.isfinite(angle):
        raise MotorError("motor_angle_out_of_range", "Angle exceeds commissioned limits", status_code=422)
    exact = angle if isinstance(angle, Fraction) else Fraction(str(angle))
    if not Fraction(str(profile.min_angle_deg)) <= exact <= Fraction(str(profile.max_angle_deg)):
        raise MotorError("motor_angle_out_of_range", "Angle exceeds commissioned limits", status_code=422)
    # Preserve decimal half-pulses and their immediate neighbours, without a
    # tolerance that would move values just below the tie across the boundary.
    delta = (exact * profile.pulses_per_motor_rev *
             Fraction(str(profile.gear_ratio)) * profile.direction / 360)
    magnitude = math.floor(abs(delta) + Fraction(1, 2))
    pulse = profile.zero_pulse + (-magnitude if delta < 0 else magnitude)
    validate_pulse(pulse, profile)
    return pulse


def pulse_to_angle(pulse: float, profile: MotorProfile) -> float:
    return (pulse - profile.zero_pulse) * 360 / (profile.pulses_per_motor_rev * profile.gear_ratio * profile.direction)


def validate_pulse(pulse: int, profile: MotorProfile):
    # Device manual §4.4.15: signed 32-bit pulse coordinates.
    if not -0x80000000 <= pulse <= 0x7fffffff:
        raise MotorError("motor_pulse_overflow", "Target exceeds the driver pulse range", status_code=422)
    angle = pulse_to_angle(pulse, profile)
    if not profile.min_angle_deg - 1e-10 <= angle <= profile.max_angle_deg + 1e-10:
        raise MotorError("motor_path_out_of_range", "Quantized target or backlash waypoint crosses a limit", status_code=422)


class MotorService:
    def __init__(self, client_factory=serial_client, *, event_sink=None, restart_limiter=None):
        self._factory = client_factory
        self.motion_permitted = lambda: True  # Bound by the shared service.
        self._event_sink = event_sink
        self.restart_limiter = restart_limiter or RestartLimiter()
        self._snapshot_monotonic = None
        self._reference_configuration = {}
        self.port_information = None
        self.logging_error = None
        self._operations = OrderedDict()
        self._gate = threading.RLock()
        self._cancel = threading.Event()
        self._stop_in_progress = threading.Event()
        self._stop_count = 0
        self._stop_count_lock = threading.Lock()
        self._stop_serial = threading.Lock()
        self._paused = threading.Event()
        self._pause_target = None
        self._pause_position = None
        self._move_deadline = None
        self._worker: threading.Thread | None = None
        self.client: RtuClient | None = None
        self.profile: MotorProfile | None = None
        self.state = "disconnected"
        self.connection_phase = None
        self.connection_epoch = 0
        self.session_id = None
        self.snapshot: dict = {}
        self.operation: dict | None = None
        self._owns_motion = False
        self._reference_marked = False
        self._reference_invalid = False
        self._home_confirmed = False
        self._closing = False
        self.last_error = None
        self.last_stop = None
        self.events = deque(maxlen=100)

    def _event(self, kind: str, **details):
        event = {"event_type": kind, "time": time.time(), **details}
        self.events.append(event)
        if self._event_sink is not None:
            try:
                self._event_sink(copy.deepcopy(event))
                self.logging_error = None
            except Exception as exc:
                self.logging_error = str(exc)  # Logging must never prevent STOP.

    def _active(self):
        return self._worker is not None and self._worker.is_alive()

    @property
    def direct_link_lost(self):
        # Nonblocking. Capture watchdog must not take the service lock or
        # issue a bus transaction while an exposure is in progress.
        client = self.client
        return bool(client and self.profile.serial_link == "ble_direct" and not client.transport.connected)

    def _check_radio(self):
        if self.direct_link_lost:
            if self.port_information.get("radio_connection_verified"):
                self._reference_invalid = True
                self._home_confirmed = False
                self.state = "fault"
                self.port_information["radio_connection_verified"] = False
                if not self.last_error:
                    self.last_error = MotorError("motor_ble_lost", "蓝牙连接已断开，实际位置及停止状态未知").detail()
                self._event("motor.ble.disconnected", physical_stop_implied=False)
            return False
        return True

    def _connected(self):
        self._reject_pending_stop()
        if self.connection_phase:
            raise MotorError("motor_connection_busy", "正在搜索或连接，操作不会排队执行")
        if self.client is None:
            raise MotorError("motor_not_connected", "Connect the motor first")
        if not self._check_radio():
            raise MotorError("motor_ble_lost", "蓝牙已断开，请检查现场并重新连接")

    def _reject_pending_stop(self):
        if self._stop_in_progress.is_set():
            raise MotorError("motor_stop_pending", "停止确认尚未结束，请等待结果")

    def _reset_cancellation(self):
        with self._stop_count_lock:
            self._reject_pending_stop()
            self._cancel.clear()

    def _idle(self):
        self._connected()
        if self._closing:
            raise MotorError("motor_shutting_down", "Motor service is shutting down")
        if self._active():
            raise MotorError("motor_busy", "A motor operation is already running")
        if self._paused.is_set():
            raise MotorError("motor_paused", "Resume or stop before another operation")
        if self.state == "fault":
            raise MotorError("motor_fault_latched", "Inspect the fault and reconnect before motion")

    def _verified(self):
        if self.profile.transport == "serial" and not self.profile.motion_verified:
            raise MotorError("motor_commissioning_required", "Motor geometry, reference and limits must be verified before writes")

    @contextmanager
    def _guard(self):
        """Also latch failures in synchronous preflight/configuration operations."""
        try:
            yield
        except MotorError as exc:
            if self.client is not None and (self.client.poisoned or exc.code in {
                "motor_reference_lost", "motor_driver_fault", "motor_geometry_mismatch", "motor_configuration_changed",
                "motor_parameter_readback_mismatch", "motor_coordinate_readback_mismatch",
                "motor_control_readback_mismatch",
                "motor_target_changed", "motor_pause_timeout", "motor_observation_stale",
            }):
                self.state = "fault"
                self._home_confirmed = False
                self.last_error = exc.detail()
                if self._paused.is_set():
                    self._cancel.set()
                    self.last_stop = self._stop_driver()
                    self._paused.clear()
                    if self.operation and self.operation["status"] in {"turning", "paused"}:
                        self.operation.update(status="failed", phase="failed", error=exc.detail(), stop=self.last_stop, completed_at=time.time())
                self._event("motor.fault", error=self.last_error)
            raise

    def status(self) -> dict:
        # Cached: status polling does not send commands or inadvertently feed BusWDT.
        with self._gate:
            radio_ok = self._check_radio()
            direct = self.client is not None and self.profile.serial_link == "ble_direct"
            profile = self.profile if self.client is not None else None
            snapshot = dict(self.snapshot) if profile else {}
            for key in ("position", "position_set", "port_config"):
                if key in snapshot:
                    snapshot[key] = str(snapshot[key])
            home_policy = profile.reverse_policy if profile else None
            age = None if not profile or self._snapshot_monotonic is None else max(0, time.monotonic() - self._snapshot_monotonic)
            fresh = (radio_ok and self.client is not None and not self.client.poisoned and age is not None
                     and age <= self.profile.status_max_age_s)
            reference_established = (self.client is not None and not self.client.poisoned and
                               self.state != "fault" and not self._reference_invalid and
                               self.snapshot.get("geometry_matches_profile") is True and
                               (self.profile.transport == "simulator" or self.profile.motion_verified) and
                               (home_policy != "via_zero" or self._home_confirmed))
            reference_valid = reference_established and fresh
            if not reference_valid:
                snapshot["angle_deg"] = None
            homing = {"required": home_policy == "via_zero" and not reference_established,
                      "confirmed": self._home_confirmed and reference_established,
                      "reverse_policy": home_policy,
                      "automatic_supported": False,
                      "confirmation": profile.home_confirmation if profile else None,
                      "release_pulses": profile.home_release_pulses if profile else None}
            return copy.deepcopy({"state": self.state, "simulated": profile is not None and profile.transport == "simulator",
                                  "profile": profile.model_dump() if profile else None,
                                  "session_id": self.session_id if profile else None,
                                  "snapshot": snapshot, "operation": self.operation,
                                  "last_error": self.last_error, "last_stop": self.last_stop,
                                  "logging_error": self.logging_error,
                                  "reference_valid": reference_valid,
                                  "reference_established": reference_established,
                                  "observation": {"fresh": fresh, "age_s": age,
                                                  "max_age_s": profile.status_max_age_s if profile else None,
                                                  "source": "unknown" if not profile else "simulator" if profile.transport == "simulator" else "open_loop_driver_estimate",
                                                  "physical_position_verified": False,
                                                  "settling_basis": "driver_coordinate_and_software_delay"},
                                  "connection": {"port_open": self.client is not None and not direct and self.profile.transport == "serial",
                                                 "phase": self.connection_phase or ("disconnected" if not profile else
                                                           "lost" if not radio_ok or self.client.poisoned else "connected"),
                                                 "ble_connected": direct and radio_ok,
                                                 "driver_response_recent": fresh,
                                                 "device_state": "recent_response" if fresh else "unknown",
                                                 "port_information": self.port_information},
                                  "driver_diagnostic": explain_error(self.snapshot.get("error_code", 0), self.snapshot.get("control", 0)) if fresh else None,
                                  "homing": homing,
                                  "worker_active": self._active(), "events": list(self.events)})

    def get_operation(self, operation_id: str):
        with self._gate:
            if operation_id not in self._operations:
                raise MotorError("motor_operation_not_found", "Operation is unknown or no longer retained", status_code=404)
            operation = self._operations[operation_id]
            if operation.get("status") == "completed" and not complete_timing(operation):
                raise MotorError("motor_timing_incomplete", "定位记录不完整，无法确认最终稳定时间")
            return {"operation": copy.deepcopy(operation),
                    "worker_active": self._active() and self.operation is not None and self.operation["id"] == operation_id}

    def read_parameters(self):
        with self._gate, self._guard():
            self._connected()
            if self._active():
                raise MotorError("motor_busy", "Wait for motion to finish before reading configuration")
            values = {name: self.client.read(name) for name in PARAMETER_REGISTERS}
            self.snapshot.update(values)
            derived = self._derive_parameters(values)
            self.snapshot["derived_parameters"] = derived
            self.snapshot["geometry_matches_profile"] = derived["geometry_matches_profile"]
            changes = self._validate_reference_configuration(values, strict=False)
            self._event("motor.parameters.read")
            public_values = {name: str(value) if name == "port_config" else value for name, value in values.items()}
            return {"parameters": public_values, "derived": derived, "observed_at": time.time(),
                    "parameter_source": "driver_readback", "profile_modified": False,
                    "reference_configuration_changes": changes,
                    "simulated": self.profile.transport == "simulator"}

    def _derive_parameters(self, values):
        resolution = values.get("resolution")
        pulse_length = values.get("pulse_length")
        mms_per_motor_rev = resolution * self.profile.motor_teeth if resolution else None
        observed_ppr = (mms_per_motor_rev // pulse_length
                        if mms_per_motor_rev and pulse_length and mms_per_motor_rev % pulse_length == 0 else None)
        velocity_set = values.get("velocity_set")
        velocity_factor = values.get("velocity_factor")
        run_rpm = (velocity_set * velocity_factor * 60000 / mms_per_motor_rev
                   if mms_per_motor_rev and velocity_set is not None and velocity_factor is not None else None)
        return {"motor_teeth": self.profile.motor_teeth,
                "motor_teeth_source": "commissioning_profile_not_driver_register",
                "mms_per_motor_rev": mms_per_motor_rev,
                "observed_pulses_per_motor_rev": observed_ppr,
                "configured_pulses_per_motor_rev": self.profile.pulses_per_motor_rev,
                "run_speed_rpm": run_rpm,
                "current_set_a": values["current_set"] / 100,
                "holding_current_percent": values["current_low"],
                "home_release_pulses": self.profile.home_release_pulses,
                "home_release_mms": (self.profile.home_release_pulses * pulse_length if pulse_length else None),
                "geometry_matches_profile": (resolution == self.profile.resolution and pulse_length == self.profile.pulse_length)}

    def _sample_motion(self, read):
        started, started_at = time.monotonic(), time.time()
        values = {name: read(name) for name in ("error_code", "control", "position", "position_set", "velocity", "current")}
        values["angle_deg"] = (None if self._reference_invalid or
                               (self.profile.transport == "serial" and not self.profile.motion_verified) or
                               (self.profile.reverse_policy == "via_zero" and not self._home_confirmed)
                               else pulse_to_angle(values["position"] / self.profile.pulse_length, self.profile))
        values["observed_at"] = time.time()
        values["observation_started_at"] = started_at
        values["observation_duration_s"] = time.monotonic() - started
        return started, values

    def _motion_snapshot(self):
        started, values = self._sample_motion(self.client.read)
        # Registers are read sequentially, not as one atomic sample. The oldest
        # observation must determine freshness, including time spent on the bus.
        self._snapshot_monotonic = started
        # Preserve exact Int64 values through JSON/JavaScript.
        self.snapshot.update(values)
        self._require_fresh_motion()
        return values

    def _require_fresh_motion(self):
        # Configuration reads and thread scheduling also consume this budget.
        # A radio-loss notification can arrive just after the last valid frame.
        # Do not certify arrival, settling or STOP from that interrupted session.
        if not self._check_radio():
            raise MotorError("motor_ble_lost", "读数核验期间蓝牙断开，无法确认当前位置或停止状态")
        age = time.monotonic() - self._snapshot_monotonic
        if age > self.profile.status_max_age_s:
            raise MotorError("motor_observation_stale", "Driver observation exceeded its validity window",
                             duration_s=age, max_age_s=self.profile.status_max_age_s)

    def _healthy(self, values):
        if values["control"] & (CONTROL["free"] | 0x30):
            self._home_confirmed = False
        if self._reference_marked and not values["control"] & 0x80:
            self._reference_invalid = True
            self._home_confirmed = False
        if self._reference_invalid:
            raise MotorError("motor_reference_lost", "Driver restart marker was lost; reverify the mechanical reference")
        if values["error_code"] != 0 or values["control"] & 0x40:
            raise MotorError("motor_driver_fault", explain_error(values["error_code"], values["control"])["message"], error_code=values["error_code"], control=values["control"])

    def _stationary(self, values):
        self._healthy(values)
        # The drive can seek a limit independently of its position setpoint.
        if values["control"] & 0x30:
            raise MotorError("motor_not_enabled", "Exit limit-seeking mode before stationary operations")
        if values["velocity"] != 0 or values["position"] != values["position_set"]:
            raise MotorError("motor_not_stationary", "Driver is moving or has a pending target; stop it first")

    def _check_geometry(self):
        values = {name: self.client.read(name) for name in REFERENCE_REGISTERS}
        self._validate_reference_configuration(values)
        if values["pulse_length"] != self.profile.pulse_length or values["resolution"] != self.profile.resolution:
            raise MotorError("motor_geometry_mismatch", "Driver geometry changed since connection")

    def _validate_reference_configuration(self, values, *, strict=True):
        changes = {name: {"connected": self._reference_configuration[name], "now": values[name]}
                   for name in REFERENCE_REGISTERS if name in values and name in self._reference_configuration
                   and values[name] != self._reference_configuration[name]}
        if changes:
            was_invalid = self._reference_invalid
            self._reference_invalid = True
            self._home_confirmed = False
            code = "motor_geometry_mismatch" if {"resolution", "pulse_length"} & changes.keys() else "motor_configuration_changed"
            error = MotorError(code, "影响参考位置的驱动器配置已变化，请重新核实标定", changes=changes)
            if strict:
                raise error
            # Diagnostic reads must still return the actual values after a fault.
            self.state = "fault"
            self.last_error = error.detail()
            if not was_invalid:
                self._event("motor.reference.configuration_changed", error=self.last_error)
        return changes

    def _begin_connection_work(self, phase):
        # Called under _gate. Publish only a phase until every initial read has
        # succeeded. Radio setup and request timeouts must not block /status.
        self._reject_pending_stop()
        if self._closing:
            raise MotorError("motor_shutting_down", "Motor service is shutting down")
        if self.connection_phase:
            raise MotorError("motor_connection_busy", "蓝牙搜索或电机连接正在进行")
        if self.client is not None or self._active():
            raise MotorError("motor_already_connected", "Disconnect the existing motor session first")
        self._reset_cancellation()
        self.connection_phase = phase
        self.connection_epoch += 1

    def _check_opening(self):
        if self._closing or self._cancel.is_set() or self._stop_in_progress.is_set():
            raise MotorError("motor_connection_cancelled", "连接已取消，未建立电机会话")

    def scan_bluetooth(self):
        from .ble import scan_devices
        with self._gate:
            self._begin_connection_work("scanning")
        try:
            result = scan_devices()
            self._check_opening()
            return result
        finally:
            with self._gate:
                self.connection_phase = None

    def _open_client(self, profile):
        if profile.transport == "simulator":
            transport = SimulatedTransport()
            transport.values.update(resolution=profile.resolution, pulse_length=profile.pulse_length,
                                    position=profile.zero_pulse * profile.pulse_length,
                                    position_set=profile.zero_pulse * profile.pulse_length,
                                    pulse_position=profile.zero_pulse, pulse_position_set=profile.zero_pulse)
            return RtuClient(transport, profile.address, profile.response_timeout_s, .002), None
        if profile.serial_link == "ble_direct":
            from .ble import open_client
            return open_client(profile)
        info = (inspect_bluetooth_port(profile.port) if self._factory is serial_client
                else {"port": profile.port, "verified_by": "injected_transport",
                      "radio_connection_verified": False})
        return self._factory(profile.port, profile.address, profile.baud_rate, profile.response_timeout_s), info

    def connect(self, profile: MotorProfile):
        # Recheck copied models without turning implicit defaults into explicit
        # commissioning values when motion_verified has been changed.
        profile = MotorProfile.model_validate(profile.model_dump(exclude_unset=True))
        with self._gate:
            self._begin_connection_work("connecting")
            self.profile = profile
            self._owns_motion = self._reference_marked = self._reference_invalid = False
            self._home_confirmed = profile.transport == "simulator"
            self._paused.clear()
            self._pause_target = self._pause_position = self._move_deadline = None
            self.operation, self.snapshot = None, {}
            self._snapshot_monotonic = None
            self._reference_configuration = {}
            self.port_information = self.last_error = self.last_stop = None
        candidate = None
        try:
            candidate, info = self._open_client(profile)

            def read(name):
                self._check_opening()
                return candidate.read(name)

            started, values = self._sample_motion(read)
            self._healthy(values)
            if time.monotonic() - started > profile.status_max_age_s:
                raise MotorError("motor_observation_stale", "连接时状态读取超时")
            values.update({name: read(name) for name in PARAMETER_REGISTERS})
            values["derived_parameters"] = self._derive_parameters(values)
            matches = values["geometry_matches_profile"] = values["derived_parameters"]["geometry_matches_profile"]
            if not matches and (profile.transport != "serial" or profile.motion_verified):
                raise MotorError("motor_geometry_mismatch", "Driver resolution/pulse length differs from the profile", expected_pulse_length=profile.pulse_length)
            # Reading the 22 settings over Bluetooth can outlive the initial
            # observation. Re-sample once during explicit connection only.
            # A cached status request must never keep the bus watchdog alive.
            if time.monotonic() - started + values["observation_duration_s"] >= profile.status_max_age_s:
                started, latest = self._sample_motion(read)
                self._healthy(latest)
                if time.monotonic() - started > profile.status_max_age_s:
                    raise MotorError("motor_observation_stale", "连接结束时无法取得有效的驱动器状态")
                values.update(latest)
            with self._gate:
                if profile.serial_link == "ble_direct" and not candidate.transport.connected:
                    raise MotorError("motor_ble_lost", "连接核验完成前蓝牙已断开")
                self._reference_configuration = {name: values[name] for name in REFERENCE_REGISTERS}
                with self._stop_count_lock:
                    self._check_opening()
                    self.snapshot, self._snapshot_monotonic = values, started
                    self.port_information = info
                    self.session_id = uuid.uuid4().hex
                    self.client = candidate
                    self.state = "connected"
                    self.connection_phase = None
                self._event("motor.connected", write_commands_sent=False)
                return self.status()
        except Exception as exc:
            if candidate is not None:
                try:
                    candidate.close()
                except Exception as close_exc:
                    with self._gate:
                        self._event("motor.close.failed", error=str(close_exc))
            error = exc if isinstance(exc, MotorError) else MotorError("motor_connect_failed", str(exc))
            with self._gate:
                self.client = self.port_information = self.session_id = None
                self.state = "disconnected"
                self.last_error = error.detail()
                self._home_confirmed = False
                self.snapshot, self._snapshot_monotonic = {}, None
                self.connection_phase = None
            if error is exc:
                raise
            raise error from exc

    def refresh(self):
        with self._gate, self._guard():
            self._connected()
            if self._active():
                return self.status()
            try:
                self._check_geometry()
                self._healthy(self._motion_snapshot())
            except MotorError as exc:
                if exc.code != "motor_stop_pending":
                    self.state = "fault"
                raise
            return self.status()

    def disconnect(self):
        with self._gate:
            self._reject_pending_stop()
            if self.connection_phase:
                raise MotorError("motor_connection_busy", "正在搜索或连接，不能切换设备")
            if self._active():
                raise MotorError("motor_busy", "Stop and wait for the active worker before disconnecting")
            if self.client is not None:
                client, self.client = self.client, None
                self.connection_epoch += 1
                self.session_id = self.port_information = None
                self.state = "disconnected"
                self._home_confirmed = False
                self._snapshot_monotonic, self.snapshot = None, {}
                self.operation = None
                try:
                    client.close()
                except Exception as exc:
                    error = MotorError("motor_close_failed", "关闭连接失败，请核实设备状态")
                    self.last_error = error.detail()
                    self._event("motor.close.failed", error=str(exc))
                    raise error from exc
            self.state = "disconnected"
            self._home_confirmed = False
            self.port_information = None
            self._event("motor.disconnected", physical_stop_implied=False)
            return self.status()

    def _move_io(self, operation):
        """Translate STOP's internal bus-priority signal at the move boundary."""
        try:
            return operation()
        except MotorError as exc:
            if exc.code == "motor_stop_pending" and self._cancel.is_set():
                raise MotorError("motor_move_cancelled", "STOP was requested during motion preparation") from exc
            raise

    def move(self, angle_deg: float, correlation_id: str = "", *, relative: bool = False, _native_target=None, _unit="pulse"):
        received, received_at = time.monotonic(), time.time()
        if isinstance(angle_deg, bool):
            raise MotorError("motor_angle_out_of_range", "Expected a numeric angle", status_code=422)
        with self._gate, self._guard():
            self._idle()
            self._verified()
            self._reset_cancellation()
            current = self._move_io(self._motion_snapshot)
            self._stationary(current)
            if current["control"] & 0x3C:
                raise MotorError("motor_not_enabled", "Driver is free, paused or in a limit-seeking mode")
            self._move_io(self._check_geometry)
            if self.profile.reverse_policy == "via_zero" and not self._home_confirmed:
                raise MotorError("motor_home_required", "Confirm startup homing and the release in pulses before positioning",
                                 home_release_pulses=self.profile.home_release_pulses)
            # Validate the very same current reading against both sets of limits.
            # Reading it twice previously left the second value unchecked against
            # the commissioned envelope if the setting changed between reads.
            for name, low, high in (("current_low", 30, 100),
                                    ("velocity_set", 1, 1000), ("velocity_start", 1, 50)):
                actual = self._move_io(lambda name=name: self.client.read(name))
                if not low <= actual <= high:
                    raise MotorError("motor_parameters_unverified", "Driver settings exceed the RtuMotor commissioning envelope", register=name, actual=actual)
            current_min = self._move_io(lambda: self.client.read("current_min"))
            current_max = self._move_io(lambda: self.client.read("current_max"))
            current_set = self._move_io(lambda: self.client.read("current_set"))
            self._require_fresh_motion()
            if not 20 <= current_set <= 100:
                raise MotorError("motor_parameters_unverified", "Driver settings exceed the RtuMotor commissioning envelope",
                                 register="current_set", actual=current_set)
            if not current_min <= current_set <= current_max:
                raise MotorError("motor_current_out_of_range", "Current setting no longer matches driver limits",
                                 minimum=current_min, maximum=current_max, actual=current_set)
            requested = angle_deg
            if relative and math.isfinite(angle_deg):
                # Start from the exact driver coordinate, including sub-pulses.
                offset = Fraction(current["position"], self.profile.pulse_length) - self.profile.zero_pulse
                scale_per_rev = (self.profile.pulses_per_motor_rev * self.profile.direction *
                                 Fraction(str(self.profile.gear_ratio)))
                requested = offset * 360 / scale_per_rev + Fraction(str(angle_deg))
            target = angle_to_pulse(requested, self.profile) if _native_target is None else _native_target
            scale = 1 if _unit == "mms" else self.profile.pulse_length
            target_angle = pulse_to_angle(target * scale / self.profile.pulse_length, self.profile)
            # Do not round a measured out-of-bounds position back inside a limit.
            validate_pulse(current["position"] / self.profile.pulse_length, self.profile)
            waypoints = [target]
            # Compare in working-angle direction, not raw register direction.
            reverse_move = (target * scale - current["position"]) * self.profile.direction < 0
            via_zero = reverse_move and self.profile.reverse_policy == "via_zero"
            if via_zero:
                zero = self.profile.zero_pulse * (self.profile.pulse_length if _unit == "mms" else 1)
                # Logical zero is an ordinary waypoint: no seeking, release or
                # coordinate reset. Do not issue a duplicate target for zero.
                if target != zero:
                    waypoints.insert(0, zero)
            if reverse_move and self.profile.reverse_policy == "local_backlash" and self.profile.backlash_pulses:
                waypoints.insert(0, target - self.profile.direction * self.profile.backlash_pulses *
                                 (self.profile.pulse_length if _unit == "mms" else 1))
            for waypoint in waypoints:
                validate_pulse(waypoint * scale / self.profile.pulse_length, self.profile)
            if self._cancel.is_set():
                raise MotorError("motor_move_cancelled", "STOP was requested during motion preparation")
            if not self._reference_marked:
                self._move_io(lambda: self.client.write("control", 0x80))
                self._reference_marked = True
                self._healthy(self._move_io(self._motion_snapshot))
            if self._cancel.is_set():
                raise MotorError("motor_move_cancelled", "STOP was requested before the target was sent")
            self.operation = {"id": uuid.uuid4().hex, "correlation_id": correlation_id,
                              "start_mms": str(current["position"]),
                              "calibration_id": self.profile.calibration_id,
                              "requested_angle_deg": target_angle if _native_target is not None else float(requested),
                              "target_pulse": target if _unit == "pulse" else None,
                              "target_mms": str(target * scale), "coordinate_unit": _unit,
                              "quantized_angle_deg": target_angle,
                              "path_strategy": "via_zero" if via_zero else self.profile.reverse_policy,
                              "physical_homing_performed": False,
                              "position_evidence": "simulator" if self.profile.transport == "simulator" else "open_loop_driver_estimate",
                              "physical_position_verified": False, "settling_basis": "driver_coordinate_and_software_delay",
                              "phase": "command_pending", "waypoint_timing": [],
                              "request_received_at": received_at, "request_received_monotonic_s": received,
                              "timing_complete": False,
                              "timing_clock": {"wall": "unix_seconds", "duration": "host_monotonic_seconds", "hardware_synchronized": False},
                              "waypoints": waypoints if _unit == "pulse" else [str(p) for p in waypoints], "status": "turning", "started_at": time.time()}
            self._operations[self.operation["id"]] = self.operation
            while len(self._operations) > 100:
                self._operations.popitem(last=False)
            self.state = "turning"
            self._move_deadline = time.monotonic() + self.profile.move_timeout_s
            self._worker = threading.Thread(target=self._run_move, args=(waypoints, _unit), name="motor-move", daemon=True)
            self._worker.start()
            self._event("motor.move.accepted", **self.operation)
            return self.status()

    def move_native(self, value: int, unit: str = "pulse", correlation_id: str = ""):
        self._native_value(value, unit)
        return self.move(0, correlation_id, _native_target=value, _unit=unit)

    @staticmethod
    def _native_value(value, unit):
        bits = {"pulse": 32, "mms": 64}.get(unit)
        if bits is None or type(value) is not int or not -(1 << (bits - 1)) <= value < (1 << (bits - 1)):
            raise MotorError("motor_coordinate_invalid", "Expected a signed integer in the requested coordinate unit", status_code=422)

    def _run_move(self, waypoints, unit="pulse"):
        deadline = self._move_deadline
        try:
            for index, target in enumerate(waypoints):
                while True:
                    with self._gate:
                        if self._cancel.is_set():
                            return
                        if time.monotonic() >= deadline:
                            raise MotorError("motor_move_timeout", "No time remains for the next waypoint")
                        if not self._paused.is_set():
                            self.operation.update(waypoint_index=index, waypoint_count=len(waypoints))
                            # A pause or an external change can intervene even
                            # before waypoint zero. Do not execute an old plan
                            # against a different start coordinate.
                            prior_target = expected if index else int(self.operation["start_mms"])
                            self._check_geometry()
                            previous = self._motion_snapshot()
                            self._stationary(previous)
                            if previous["position"] != prior_target or previous["control"] & 0x3C:
                                raise MotorError("motor_target_changed", "Motor changed at the waypoint boundary")
                            if self._cancel.is_set():
                                return
                            if time.monotonic() >= deadline:
                                raise MotorError("motor_move_timeout", "No time remains after waypoint verification")
                            if not self.motion_permitted():
                                return  # The pending STOP owns the final state.
                            self._owns_motion = True
                            stamp = {"index": index, "target_mms": str(target if unit == "mms" else target * self.profile.pulse_length),
                                     "command_requested_at": time.time(), "command_requested_monotonic_s": time.monotonic()}
                            self.operation["waypoint_timing"].append(stamp)
                            self.operation["phase"] = "command_pending"
                            self.client.write("position_set" if unit == "mms" else "pulse_position_set", target)
                            stamp.update(command_acknowledged_at=time.time(), command_acknowledged_monotonic_s=time.monotonic())
                            self.operation["phase"] = "moving"
                            expected = target if unit == "mms" else target * self.profile.pulse_length
                            if self.client.read("position_set") != expected:
                                raise MotorError("motor_target_mismatch", "Driver target readback does not match the commanded target")
                            break
                        self._check_paused()
                    self._cancel.wait(self.profile.poll_interval_s)
                while True:
                    if self._cancel.wait(min(self.profile.poll_interval_s, max(0, deadline - time.monotonic()))):
                        return
                    if time.monotonic() >= deadline:
                        raise MotorError("motor_move_timeout", "Motor did not reach the target before the deadline")
                    with self._gate:
                        if self._cancel.is_set():
                            return
                        values = self._motion_snapshot()
                        self._healthy(values)
                        self._check_geometry()
                        if self._cancel.is_set() or not self.motion_permitted():
                            return
                        self._require_fresh_motion()
                        if time.monotonic() >= deadline:
                            raise MotorError("motor_move_timeout", "Movement deadline elapsed while reading the driver")
                        if self._paused.is_set():
                            self._check_paused(values)
                            continue
                        if values["control"] & 0x3C:
                            raise MotorError("motor_motion_interrupted", "Driver was disabled, paused or entered a limit-seeking mode")
                        if values["position_set"] != expected:
                            raise MotorError("motor_target_changed", "Motor target changed during motion")
                        reached = values["position"] == expected and values["velocity"] == 0
                        # Keep arrival, settling and pause mutually serialized.
                        if reached:
                            now = time.monotonic()
                            if "target_reached_observed_monotonic_s" not in stamp:
                                stamp.update(target_reached_observed_at=time.time(), target_reached_observed_monotonic_s=now)
                            self.operation["phase"] = "settling"
                            if now - stamp["target_reached_observed_monotonic_s"] >= self.profile.settle_time_s:
                                stamp.update(settled_at=time.time(), settled_monotonic_s=now)
                                if index == len(waypoints) - 1:
                                    # Publish the entire move only after the final leg.
                                    # Use monotonic time across all bus reads and via-zero legs.
                                    op = self.operation
                                    final = dict(completed_at=time.time(), timing_complete=True,
                                                 final_settled_at=stamp["settled_at"], final_settled_monotonic_s=now,
                                                 request_to_settled_s=now - op["request_received_monotonic_s"],
                                                 first_command_to_settled_s=now - op["waypoint_timing"][0]["command_requested_monotonic_s"])
                                    if not complete_timing({**op, **final}):
                                        raise MotorError("motor_timing_incomplete", "定位时间记录无效，无法报告最终到位")
                                    if self._cancel.is_set() or not self.motion_permitted():
                                        return
                                    self.state = "idle"
                                    self._owns_motion = False
                                    op.update(status="completed", phase="completed", **final)
                                    self._event("motor.move.completed", operation_id=self.operation["id"])
                                    return
                                break
                        else:
                            self.operation["phase"] = "moving"
                            stamp.pop("target_reached_observed_at", None)
                            stamp.pop("target_reached_observed_monotonic_s", None)
        except Exception as exc:
            with self._gate:
                # A public STOP deliberately interrupts the next ordinary RTU
                # exchange. Its caller owns stop confirmation and final state.
                if self._cancel.is_set() and isinstance(exc, MotorError) and exc.code in {"motor_stop_pending", "motor_move_cancelled"}:
                    return
                failure = exc.detail() if isinstance(exc, MotorError) else {"code": "motor_internal_error", "message": str(exc)}
                stop = self._stop_driver()
                self.state = "fault"
                self._home_confirmed = False
                self.last_error, self.last_stop = failure, stop
                self._paused.clear()
                self.operation.update(status="failed", error=failure, stop=stop, completed_at=time.time())
                self.operation["phase"] = "failed"
                self._event("motor.move.failed", error=failure, stop=stop)

    def _dispatch_stop(self, client):
        """Send STOP without a preceding read; acknowledgement is not standstill."""
        if self.direct_link_lost:
            return {"stop_sent": False, "stop_confirmed": False, "reason": "motor_ble_lost"}
        if client.poisoned:
            return client.best_effort_stop()
        try:
            # Bit 7 is the established restart/reference marker. We know its
            # session state already, so preserve it without a watchdog-clearing
            # read before the safety command.
            value = CONTROL["stop"] | (0x80 if self._reference_marked and not self._reference_invalid else 0)
            client.write("control", value)
            return {"stop_sent": True, "stop_command_acknowledged": True, "stop_confirmed": False}
        except MotorError as exc:
            return {**client.best_effort_stop(), "error": exc.detail()}

    def _confirm_stop(self, dispatch, deadline, requested_at):
        dispatch = {**dispatch, "dispatch_delay_s": max(0, time.monotonic() - requested_at)}
        if not dispatch.get("stop_sent"):
            return dispatch
        if time.monotonic() >= deadline:
            return {**dispatch, "stop_confirmed": False, "reason": "stop_deadline_exceeded_before_confirmation"}
        try:
            previous, stable_since = None, None
            while time.monotonic() < deadline:
                values = self._motion_snapshot()
                if time.monotonic() >= deadline:
                    return {**dispatch, "stop_confirmed": False, "reason": "stop_timeout"}
                if self._reference_marked and not values["control"] & 0x80:
                    self._reference_invalid = True
                if values["control"] & (CONTROL["free"] | 0x30):
                    self._home_confirmed = False
                # A limit-seeking mode can move independently of position_set.
                # Do not count stationary samples until that mode has cleared.
                if (not values["control"] & 0x30 and values["velocity"] == 0
                        and values["position"] == previous and values["position"] == values["position_set"]):
                    stable_since = stable_since or time.monotonic()
                    if time.monotonic() - stable_since >= self.profile.settle_time_s:
                        return {**dispatch, "stop_confirmed": True, "driver_error_code": values["error_code"]}
                else:
                    stable_since = None
                previous = values["position"]
                time.sleep(min(self.profile.poll_interval_s, max(0, deadline - time.monotonic())))
            return {**dispatch, "stop_confirmed": False, "reason": "stop_timeout"}
        except MotorError as exc:
            return {**dispatch, "stop_confirmed": False, "error": exc.detail()}

    def _stop_driver(self, *, deadline=None, requested_at=None):
        requested_at = time.monotonic() if requested_at is None else requested_at
        deadline = requested_at + self.profile.stop_timeout_s if deadline is None else deadline
        dispatch = self._dispatch_stop(self.client)
        return self._confirm_stop(dispatch, deadline, requested_at)

    def stop(self, *, after_stop=None):
        requested_at = time.monotonic()
        self._cancel.set()  # Visible before either the service lock or bus lock.
        with self._stop_count_lock:
            self._stop_count += 1
            self._stop_in_progress.set()
            self._cancel.set()
        try:
            # Concurrent STOP calls share a connection until all have finished;
            # ordinary operations cannot disconnect or replace it mid-confirmation.
            with self._stop_serial:
                return self._stop_current(requested_at)
        finally:
            if after_stop is not None:
                after_stop()
            with self._stop_count_lock:
                self._stop_count -= 1
                if self._stop_count == 0:
                    self._stop_in_progress.clear()

    def _stop_current(self, requested_at):
        client = self.client
        if client is None:
            raise MotorError("motor_not_connected", "Connect the motor first")
        deadline = requested_at + self.profile.stop_timeout_s
        client.request_stop()
        dispatch = self._dispatch_stop(client)
        try:
            with self._gate:
                # The gate now excludes the multi-register operation that STOP
                # interrupted, so confirmation reads can safely use the bus.
                client.clear_stop_request()
                self._cancel.set()  # A move may have been accepted while this call waited.
                if self.client is not client:
                    result = {**dispatch, "stop_confirmed": False, "reason": "connection_changed_during_stop"}
                else:
                    self._paused.clear()
                    result = self._confirm_stop(dispatch, deadline, requested_at)
                self.last_stop = result
                was_faulted = self.state == "fault"
                if result["stop_confirmed"]:
                    self._owns_motion = False
                driver_fault = bool(self.snapshot.get("error_code") or self.snapshot.get("control", 0) & 0x40)
                if driver_fault:
                    self.last_error = MotorError("motor_driver_fault",
                        explain_error(self.snapshot.get("error_code", 0), self.snapshot.get("control", 0))["message"],
                        error_code=self.snapshot.get("error_code"), control=self.snapshot.get("control")).detail()
                self.state = "stopped" if result["stop_confirmed"] and not was_faulted and not driver_fault and not self._reference_invalid else "fault"
                if self.state == "fault":
                    self._home_confirmed = False
                if self.operation and self.operation["status"] in {"turning", "paused"}:
                    self.operation.update(status="stopped" if self.state == "stopped" else "failed", stop=result, completed_at=time.time())
                    self.operation["phase"] = self.operation["status"]
                self._event("motor.stop", **result)
                return {**self.status(), **result}
        finally:
            client.clear_stop_request()

    def control(self, action: str):
        if action == "pause":
            return self.pause()
        if action == "resume":
            return self.resume()
        if action not in {"enable", "free", "restart_flag"}:
            raise MotorError("motor_control_not_exposed", "Unknown control action", status_code=422)
        with self._gate, self._guard():
            self._idle()
            self._verified()
            values = self._motion_snapshot()
            self._stationary(values)
            # Preserve the restart marker; do not replay trigger or reserved bits.
            desired = ((values["control"] & 0x0C) | 0x80) if action == "restart_flag" else CONTROL[action] | (values["control"] & 0x80)
            if action == "free":
                self._home_confirmed = False
            self.client.write("control", desired)
            if action == "restart_flag":
                self._reference_marked = True
            actual = self._motion_snapshot()
            self._healthy(actual)
            if actual["control"] & 0xBC != desired & 0xBC:
                raise MotorError("motor_control_readback_mismatch", "Driver did not enter the requested control state")
            self._event("motor.control", action=action)
            return self.status()

    def parameters(self, values: MotorParameters):
        values = MotorParameters.model_validate(values.model_dump(exclude_unset=True))
        with self._gate, self._guard():
            self._idle()
            self._verified()
            self._stationary(self._motion_snapshot())
            patch = values.model_dump(exclude_none=True)
            if "current_set" in patch:
                minimum, maximum = self.client.read("current_min"), self.client.read("current_max")
                if not minimum <= patch["current_set"] <= maximum:
                    raise MotorError("motor_current_out_of_range", "CurrentSet is outside this driver's current limits", status_code=422, minimum=minimum, maximum=maximum)
            applied = {}
            try:
                for name, value in patch.items():
                    self.client.write(name, value)
                    actual = self.client.read(name)
                    if actual != value:
                        raise MotorError("motor_parameter_readback_mismatch", "Parameter readback differs", register=name, expected=value, actual=actual)
                    self.snapshot[name] = actual
                    applied[name] = actual
            except MotorError as exc:
                self.state = "fault"
                exc.details["applied_parameters"] = applied
                raise
            finally:
                # A later register can fail after an earlier write was verified.
                self.snapshot["derived_parameters"] = self._derive_parameters(self.snapshot)
            self._event("motor.parameters", applied=applied, saved_to_flash=False)
            return self.status()

    def set_coordinate(self, angle_deg: float, reference_note: str, *, _mms=None, _home_position=None):
        """Assign a coordinate at a known, stationary physical position; not homing."""
        if isinstance(angle_deg, bool):
            raise MotorError("motor_angle_out_of_range", "Expected a numeric angle", status_code=422)
        with self._gate, self._guard():
            self._idle()
            self._verified()
            if not reference_note.strip():
                raise MotorError("motor_reference_note_required", "Record how this reference was established", status_code=422)
            values = self._motion_snapshot()
            self._stationary(values)
            if _home_position is not None and (values["position"] != _home_position or values["control"] & 0x0C):
                raise MotorError("motor_target_changed", "Reference moved or driver mode changed during home confirmation")
            self._check_geometry()
            pulse = angle_to_pulse(angle_deg, self.profile) if _mms is None else _mms / self.profile.pulse_length
            self._require_fresh_motion()
            validate_pulse(pulse, self.profile)
            expected = pulse * self.profile.pulse_length if _mms is None else _mms
            restore = (values["control"] & 0x0C) | 0x80
            paused = CONTROL["pause"] | (values["control"] & 0x84)
            # Coordinate assignment alone does not certify a physical zero.
            self._home_confirmed = False
            try:
                self.client.write("control", paused)
                held = self._motion_snapshot()
                self._healthy(held)
                if held["control"] & 0xFC != paused:
                    raise MotorError("motor_control_readback_mismatch", "Pause was not confirmed; coordinates were not written")
                if held["position"] != values["position"] or held["position_set"] != held["position"] or held["velocity"]:
                    raise MotorError("motor_target_changed", "Coordinate changed before pause confirmation")
                self.client.write("pulse_position" if _mms is None else "position", pulse if _mms is None else _mms)
                # The two register writes are separate. Never write a motion
                # target after the driver has unexpectedly left pause.
                if self.client.read("control") & 0xFC != paused:
                    raise MotorError("motor_control_readback_mismatch", "Pause lost before coordinate target write")
                self.client.write("pulse_position_set" if _mms is None else "position_set", pulse if _mms is None else _mms)
                actual = self._motion_snapshot()
                if actual["position"] != expected or actual["position_set"] != actual["position"] or actual["velocity"]:
                    raise MotorError("motor_coordinate_readback_mismatch", "Coordinate writes were not confirmed")
                self._healthy(actual)
                if actual["control"] & 0xFC != paused:
                    raise MotorError("motor_control_readback_mismatch", "Pause lost during coordinate assignment")
                self.client.write("control", restore)
                self._reference_marked = True
                self._check_geometry()
                restored = self._motion_snapshot()
                self._healthy(restored)
                if restored["control"] & 0xFC != restore:
                    raise MotorError("motor_control_readback_mismatch", "Original control mode was not restored")
                if restored["position"] != expected or restored["position_set"] != expected or restored["velocity"]:
                    raise MotorError("motor_coordinate_readback_mismatch", "Coordinate changed on restoring driver mode")
                self.state = "idle"
                self._event("motor.coordinate.set", angle_deg=angle_deg, pulse=pulse, reference_note=reference_note, homing_performed=False)
                return self.status()
            except MotorError as exc:
                # Never blindly ENABLE after a partial coordinate write.
                self.last_stop = self._stop_driver()
                self.state = "fault"
                self.last_error = exc.detail()
                raise

    def set_coordinate_native(self, value, unit, reference_note):
        self._native_value(value, unit)
        with self._gate:
            self._connected()
            mms = value * self.profile.pulse_length if unit == "pulse" else value
            return self.set_coordinate(pulse_to_angle(mms / self.profile.pulse_length, self.profile), reference_note, _mms=mms)

    def confirm_home_released(self, release_pulses, reference_note):
        """Confirm an externally completed stop-contact/release sequence.

        This endpoint deliberately performs no seek motion.  Until the actual
        stop-detection signal is confirmed, an operator or commissioning tool
        must perform: seek stop -> release by profile.home_release_pulses -> stop.
        Normal decreasing-angle moves subsequently use logical zero without
        repeating this physical procedure.
        """
        with self._gate, self._guard():
            self._idle()
            self._verified()
            if self.profile.reverse_policy != "via_zero":
                raise MotorError("motor_home_policy_disabled", "The active profile does not use the startup home/via-zero policy", status_code=422)
            if self.profile.home_confirmation != "operator":
                raise MotorError("motor_home_detection_unconfigured", "Automatic stop detection is not configured; select an explicit confirmation method")
            if type(release_pulses) is not int or release_pulses != self.profile.home_release_pulses:
                raise MotorError("motor_home_release_mismatch", "Confirmed release distance differs from the commissioned profile",
                                 status_code=422, unit="pulse", expected=self.profile.home_release_pulses, actual=release_pulses)
            if self._home_confirmed:
                raise MotorError("motor_home_already_confirmed", "Startup zero is already confirmed in this session")
            values = self._motion_snapshot()
            self._stationary(values)
            if values["control"] & 0x3C:
                raise MotorError("motor_not_enabled", "Hold the stationary motor enabled before confirming startup zero")
            # Logical 0 degrees may have a nonzero driver coordinate.
            self.set_coordinate(0, reference_note, _home_position=values["position"])
            self._home_confirmed = True
            self.snapshot["angle_deg"] = 0.0
            self._event("motor.home.confirmed", release_pulses=release_pulses,
                        release_mms=release_pulses * self.profile.pulse_length, reference_note=reference_note,
                        automatic_motion_performed=False)
            return self.status()

    def diagnostics(self):
        with self._gate:
            linked = self.client is not None and self._check_radio() and not self.client.poisoned
            return {"last_exchange": copy.deepcopy(self.client.last_exchange) if self.client else {},
                    "connected": linked, "bus_request_sent": False}

    def read_register(self, name):
        from .legacy import READ_METHODS
        if name not in {*READ_METHODS.values(), "control", *EXTRA_READ_REGISTERS}:
            raise MotorError("motor_register_not_exposed", "仅提供已列出的只读诊断寄存器", status_code=422)
        with self._gate, self._guard():
            self._connected()
            if self._active():
                raise MotorError("motor_busy", "运动期间不进行额外诊断读取")
            value = self.client.read(name)
            changes = self._validate_reference_configuration({name: value}, strict=False)
            if name in {"error_code", "control"}:
                self.snapshot[name] = value
                try:
                    self._healthy(self.snapshot)
                except MotorError as exc:
                    self.state = "fault"
                    self._home_confirmed = False
                    self.last_error = exc.detail()
                    self._event("motor.diagnostic.fault", error=self.last_error)
            return {"register": name, "value": str(value), "observed_at": time.time(),
                    "interpretation": explain_register(name, value), "motion_readiness_updated": False,
                    "reference_configuration_changes": changes}

    def offset_to_zero(self, reference_note):
        with self._gate, self._guard():
            self._idle()
            self._verified()
            if not reference_note.strip():
                raise MotorError("motor_reference_note_required", "Record the coordinate reference", status_code=422)
            values = self._motion_snapshot()
            self._stationary(values)
            if values["control"] & 0x30:
                raise MotorError("motor_not_enabled", "Exit limit-seeking mode before offsetting coordinates")
            self._check_geometry()
            validate_pulse(0, self.profile)
            self._require_fresh_motion()
            self._home_confirmed = False
            try:
                self.client.write("control", CONTROL["offset_to_zero"] | (values["control"] & 0x8C))
                actual = self._motion_snapshot()
                self._healthy(actual)
                if (actual["position"] or actual["position_set"] or actual["velocity"]
                        or actual["control"] & 0xBC != values["control"] & 0xBC):
                    raise MotorError("motor_coordinate_readback_mismatch", "Coordinate offset was not confirmed")
            except MotorError as exc:
                self.last_stop = self._stop_driver()
                self.state, self.last_error = "fault", exc.detail()
                raise
            self._event("motor.coordinate.offset", reference_note=reference_note, homing_performed=False)
            return self.status()

    def set_pulse_length(self, value, reference_note):
        if type(value) is not int or not 1 <= value <= 3840000 or not reference_note.strip():
            raise MotorError("motor_pulse_length_invalid", "Provide pulse length in 1..3840000 and a change record", status_code=422)
        with self._gate, self._guard():
            self._idle()
            self._verified()
            self._stationary(self._motion_snapshot())
            # Any attempted geometry change invalidates this session, even if
            # the response is lost. Do not silently revise a commissioned profile.
            self._reference_invalid = True
            self._home_confirmed = False
            self.state = "fault"
            self.snapshot.update(angle_deg=None, geometry_matches_profile=False)
            self.client.write("pulse_length", value)
            actual = self.client.read("pulse_length")
            if actual != value:
                raise MotorError("motor_parameter_readback_mismatch", "Pulse length readback differs", actual=actual)
            self.snapshot["pulse_length"] = actual
            self.snapshot["derived_parameters"] = self._derive_parameters(self.snapshot)
            self._event("motor.geometry.changed", pulse_length=value, reference_note=reference_note, saved_to_flash=False)
            return {**self.status(), "requires_reconnect": True, "requires_reference_verification": True}

    def _check_paused(self, values=None):
        values = self._motion_snapshot() if values is None else values
        self._healthy(values)
        if values["position_set"] != self._pause_target:
            raise MotorError("motor_target_changed", "Paused target changed; resume is forbidden")
        if (values["control"] & 0x3C != CONTROL["pause"] or values["velocity"]
                or values["position"] != self._pause_position):
            raise MotorError("motor_control_readback_mismatch", "Driver no longer holds the confirmed paused state")
        return values

    def pause(self):
        with self._gate, self._guard():
            self._connected()
            self._verified()
            if self._closing or self.state == "fault":
                raise MotorError("motor_fault_latched", "Cannot pause a closing or faulted session")
            if not self._active() and not self._paused.is_set():
                # A completed STOP cancels its old operation, not future requests.
                self._reset_cancellation()
            if self._paused.is_set():
                self._check_paused()
                return self.status()
            values = self._motion_snapshot()
            self._healthy(values)
            if not self._active():
                self._stationary(values)
            if values["control"] & 0x3C:
                raise MotorError("motor_not_enabled", "Pause requires an enabled driver")
            self._pause_target = values["position_set"]
            try:
                self.client.write("control", CONTROL["pause"] | (values["control"] & 0x80))
                deadline = time.monotonic() + self.profile.stop_timeout_s
                if self._active() and self._move_deadline is not None:
                    deadline = min(deadline, self._move_deadline)
                previous, stable_since = None, None
                while time.monotonic() < deadline:
                    if self._cancel.is_set():
                        raise MotorError("motor_move_cancelled", "Stop takes precedence over pause")
                    actual = self._motion_snapshot()
                    self._healthy(actual)
                    if time.monotonic() >= deadline:
                        break
                    if actual["position_set"] != self._pause_target:
                        raise MotorError("motor_target_changed", "Target changed during pause")
                    if actual["control"] & 0x34:
                        raise MotorError("motor_control_readback_mismatch", "Driver disabled or entered limit mode during pause")
                    if actual["control"] & CONTROL["pause"] and not actual["velocity"] and actual["position"] == previous:
                        stable_since = stable_since or time.monotonic()
                        if time.monotonic() - stable_since >= self.profile.settle_time_s:
                            self._pause_position = actual["position"]
                            self._paused.set()
                            self.state = "paused"
                            if self._active():
                                self.operation["status"] = "paused"
                                self.operation["phase"] = "paused"
                                # Pause and resume can both complete between two
                                # worker polls. Never count paused time as settling.
                                stamps = self.operation["waypoint_timing"]
                                if stamps and "settled_at" not in stamps[-1]:
                                    stamps[-1].pop("target_reached_observed_at", None)
                                    stamps[-1].pop("target_reached_observed_monotonic_s", None)
                            self._event("motor.paused", target_mms=str(self._pause_target))
                            return self.status()
                    else:
                        stable_since = None
                    previous = actual["position"]
                    time.sleep(self.profile.poll_interval_s)
                code = "motor_move_timeout" if self._move_deadline is not None and time.monotonic() >= self._move_deadline else "motor_pause_timeout"
                raise MotorError(code, "Driver did not confirm pause before the applicable deadline")
            except MotorError as exc:
                # Public STOP owns final state when it preempts pause, just as
                # it does when it preempts the movement worker.
                if self._cancel.is_set() and exc.code in {"motor_stop_pending", "motor_move_cancelled"}:
                    self._paused.clear()
                    raise MotorError("motor_move_cancelled", "STOP interrupted pause confirmation") from exc
                self._cancel.set()
                self.last_stop = self._stop_driver()
                self._paused.clear()
                self.state, self.last_error = "fault", exc.detail()
                if self.operation and self.operation["status"] in {"turning", "paused"}:
                    self.operation.update(status="failed", phase="failed", error=exc.detail(), completed_at=time.time())
                raise

    def resume(self):
        with self._gate, self._guard():
            self._connected()
            self._verified()
            if self._closing or self.state == "fault" or not self._paused.is_set():
                raise MotorError("motor_not_paused", "Only this session's confirmed pause can be resumed")
            self._check_geometry()
            values = self._check_paused()
            if self._active() and self._move_deadline is not None and time.monotonic() >= self._move_deadline:
                self._cancel.set()
                stop = self._stop_driver()
                self._paused.clear()
                failure = MotorError("motor_move_timeout", "Paused operation has already exceeded its movement deadline")
                self.state, self.last_error, self.last_stop = "fault", failure.detail(), stop
                self.operation.update(status="failed", phase="failed", error=failure.detail(), stop=stop, completed_at=time.time())
                self._event("motor.move.failed", error=failure.detail(), stop=stop)
                raise failure
            if self._cancel.is_set() or not self.motion_permitted():
                raise MotorError("motor_move_cancelled", "Stop takes precedence over resume")
            self.client.write("control", values["control"] & 0x80)
            actual = self._motion_snapshot()
            self._healthy(actual)
            if actual["control"] & 0x3C or actual["position_set"] != self._pause_target:
                self._cancel.set()
                self.last_stop = self._stop_driver()
                raise MotorError("motor_control_readback_mismatch", "Resume was not confirmed")
            self._paused.clear()
            self.state = "turning" if self._active() else "idle"
            if self._active():
                self.operation["status"] = "turning"
                self.operation["phase"] = "moving"
            self._event("motor.resumed")
            return self.status()

    def save_restart(self):
        """Send once, then invalidate the connection. Reboot success is not assumed."""
        with self._gate, self._guard():
            self._idle()
            self._verified()
            self._stationary(self._motion_snapshot())
            # Charge attempts before transmission: lost acknowledgement must not
            # allow a replay, and reservations survive reconnect/service restart.
            self.restart_limiter.reserve()
            client = self.client
            interrupted_before_send = False
            try:
                result = client.send_restart()
            except MotorError as exc:
                interrupted_before_send = exc.code == "motor_stop_pending"
                self.last_error = exc.detail()
                self._event("motor.restart.failed", error=self.last_error, outcome_uncertain=not interrupted_before_send)
                raise
            finally:
                # A pre-send STOP interruption leaves the connection available
                # for that STOP's confirmation; uncertain writes still close it.
                if not interrupted_before_send:
                    self._reference_invalid = True
                    self._owns_motion = False
                    self.client = None
                    self.connection_epoch += 1
                    self.session_id = None
                    self.port_information = None
                    self.state = "disconnected"
                    self._home_confirmed = False
                    try:
                        client.close()
                    except Exception as exc:
                        self._event("motor.close.failed", error=str(exc))
            self._event("motor.restart.requested", **result)
            return {**self.status(), **result, "requires_reconnect": True, "requires_reference_verification": True}

    def shutdown(self):
        self._closing = True
        self._cancel.set()
        with self._stop_count_lock:
            if self.client is None:
                return
        try:
            if self._owns_motion or self._active():
                self.stop()
        finally:
            worker = self._worker
            if worker is not None:
                # STOP is serialized against the worker; cancellation is set before
                # waiting. Never close a transport still owned by a live worker.
                worker.join(timeout=6 * (self.profile.response_timeout_s + .03) + self.profile.poll_interval_s + 1)
                if worker.is_alive():
                    self.state = "fault"
                    raise MotorError("motor_shutdown_timeout", "Worker did not exit; transport was not closed underneath it")
            with self._gate:
                client, self.client = self.client, None
                self.connection_epoch += 1
                self.session_id = None
                try:
                    if client is not None:
                        client.close()
                finally:
                    self.state = "disconnected"
                    self._home_confirmed = False
                    self.port_information = None
                    if self.operation and self.operation["status"] in {"turning", "paused"}:
                        # The worker may consume cancellation and exit before
                        # shutdown observes it, without ever dispatching a target.
                        dispatched = bool(self.operation.get("waypoint_timing"))
                        terminal = "failed" if dispatched else "stopped"
                        self.operation.update(status=terminal, phase=terminal, completed_at=time.time(),
                                              termination_reason="service_shutdown",
                                              cancelled_before_dispatch=not dispatched)
                        self._event("motor.move.shutdown", operation_id=self.operation["id"],
                                    cancelled_before_dispatch=not dispatched)


class MotorTurnAdapter:
    """Motor-only bridge matching S14's turn signature; does not capture CCD data."""
    def __init__(self, service: MotorService):
        self.service = service

    def turn(self, *, angle_deg: float, correlation_id: str) -> dict:
        started = self.service.move(angle_deg, correlation_id)
        worker = self.service._worker
        worker.join(self.service.profile.move_timeout_s + self.service.profile.stop_timeout_s + 20 * self.service.profile.response_timeout_s + 5)
        result = self.service.status()
        operation = result["operation"]
        if worker.is_alive():
            self.service.stop()
            raise MotorError("motor_turn_failed", "Motor worker exceeded its bounded completion time", operation=operation)
        if (not operation or operation["id"] != started["operation"]["id"] or operation["status"] != "completed"
                or result["session_id"] != started["session_id"] or result["state"] != "idle"
                or not result["reference_valid"] or not complete_timing(operation)
                or result["snapshot"].get("position") != operation["target_mms"]
                or result["snapshot"].get("position_set") != operation["target_mms"]
                or result["snapshot"].get("velocity") != 0):
            raise MotorError("motor_turn_failed", "Motor turn did not complete", operation=operation)
        return {"event_type": "turn_complete", "angle_deg": operation["quantized_angle_deg"],
                "correlation_id": correlation_id, "simulated": result["simulated"], "operation_id": operation["id"],
                "motor_timing": {key: operation[key] for key in (
                    "request_received_at", "started_at", "completed_at", "waypoint_timing", "timing_clock",
                    "final_settled_at", "final_settled_monotonic_s", "request_to_settled_s", "first_command_to_settled_s")}}
