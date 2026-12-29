"""Complete TRtuAgeMotion public API port for engineering use.

This is the driver layer, not MotorService: register writes can move hardware
immediately. Give it exclusive ownership of a client; never share it with an
active MotorService. Application callers should use the guarded service API.
"""
from __future__ import annotations

import math

from .protocol import CONTROL, MotorError, RtuClient, serial_client


# Delphi suffix -> Python register. These are exactly the original public
# getters/setters, not every writable register mentioned by the vendor manual.
READ_METHODS = {
    "ErrorCode": "error_code", "CurrentSet": "current_set", "CurrentLow": "current_low",
    "Current": "current", "Position": "position", "PositionSet": "position_set",
    "PulseLength": "pulse_length", "PulsePosition": "pulse_position",
    "PulsePositionSet": "pulse_position_set", "VelSet": "velocity_set",
    "VelStart": "velocity_start", "Vel": "velocity",
}
WRITE_METHODS = {name: reg for name, reg in READ_METHODS.items()
                 if name not in {"ErrorCode", "Current", "Vel"}}
CONTROL_METHODS = {
    "ControlReset": "save_restart", "ControlFree": "free", "ControlEnable": "enable",
    "ControlPause": "pause", "ControlRestartFlag": "restart_flag",
    "ControlOffsetToZero": "offset_to_zero", "ControlStop": "stop",
}


class RtuMotor:
    """Python counterpart of Delphi TRtuAgeMotion, including Pascal aliases.

    ReadX returns the newly read integer and updates cached property X. Property
    reads are cached (as in Delphi); property writes send a command. OutOnly
    sends writes once and invalidates the stream: reconnect before further I/O.
    Save/restart always uses this non-retrying, unconfirmed outcome behavior.
    """

    def __init__(self, client: RtuClient, *, pulses_per_turn=256000, mms_per_turn=7680000):
        self.client = client
        self._cache = dict.fromkeys(READ_METHODS, 0)
        self.PulsePerTurn = pulses_per_turn
        self.MmsPerTurn = mms_per_turn
        self.OutOnly = False

    @classmethod
    def connect(cls, port: str, *, address=1, baud_rate=19200, timeout_s=.2, **geometry):
        # Validate software geometry before opening a real operating-system port.
        motor = cls(None, **geometry)
        motor.client = serial_client(port, address, baud_rate, timeout_s)
        return motor

    @property
    def PulsePerTurn(self):
        return self._pulse_per_turn

    @PulsePerTurn.setter
    def PulsePerTurn(self, value):
        if type(value) is not int or not 1 <= value <= 0xffffffff:
            raise MotorError("motor_geometry_invalid", "PulsePerTurn must be a positive UInt32", status_code=422)
        self._pulse_per_turn = value

    @property
    def MmsPerTurn(self):
        return self._mms_per_turn

    @MmsPerTurn.setter
    def MmsPerTurn(self, value):
        if type(value) is not int or not 1 <= value <= 0xffffffffffffffff:
            raise MotorError("motor_geometry_invalid", "MmsPerTurn must be a positive UInt64", status_code=422)
        self._mms_per_turn = value

    @property
    def OutOnly(self):
        return self._out_only

    @OutOnly.setter
    def OutOnly(self, value):
        if type(value) is not bool:
            raise MotorError("motor_out_only_invalid", "OutOnly must be a boolean", status_code=422)
        self._out_only = value

    @property
    def OutHex(self):
        return self.client.last_exchange.get("tx_hex", "").upper()

    @property
    def InHex(self):
        return self.client.last_exchange.get("rx_hex", "").upper()

    def _read(self, suffix):
        if self.OutOnly:
            raise MotorError("motor_out_only_read", "A read requires a response; disable OutOnly", status_code=422)
        value = self.client.read(READ_METHODS[suffix])
        self._cache[suffix] = value
        return value

    def _write(self, suffix, value):
        if suffix == "PulseLength" and (type(value) is not int or not 1 <= value <= 3840000):
            raise MotorError("motor_pulse_length_invalid", "PulseLength must be 1..3840000 MMS", status_code=422)
        register = WRITE_METHODS[suffix]
        if self.OutOnly:
            return self.client.send_only(register, value)
        self.client.write(register, value)
        # Echo confirms the write transaction, not physical positioning.
        self._cache[suffix] = value

    def _control(self, action):
        if action == "save_restart":
            return self.client.send_restart()
        if self.OutOnly:
            return self.client.send_only("control", CONTROL[action])
        return self.client.write("control", CONTROL[action])

    def Degree2Pulse(self, angle):
        if isinstance(angle, bool) or not isinstance(angle, (int, float)) or not math.isfinite(angle):
            raise MotorError("motor_angle_invalid", "Angle must be finite", status_code=422)
        value = angle * self.PulsePerTurn / 360
        if not math.isfinite(value):
            raise MotorError("motor_pulse_overflow", "Angle exceeds Int32 pulse range", status_code=422)
        result = math.floor(value + .5) if value >= 0 else math.ceil(value - .5)
        if not -0x80000000 <= result <= 0x7fffffff:
            raise MotorError("motor_pulse_overflow", "Angle exceeds Int32 pulse range", status_code=422)
        return result

    def Pulse2Degree(self, pulse):
        if type(pulse) is not int or not -0x80000000 <= pulse <= 0x7fffffff:
            raise MotorError("motor_pulse_overflow", "Pulse must fit Int32", status_code=422)
        return pulse * 360 / self.PulsePerTurn

    degree_to_pulse = Degree2Pulse
    pulse_to_degree = Pulse2Degree

    def close(self):
        """Close transport only; engineering caller must stop/confirm beforehand."""
        self.client.close()


def _snake(value):
    return ''.join('_' + c.lower() if c.isupper() and i else c.lower() for i, c in enumerate(value))


def _install_methods():
    for suffix, register in READ_METHODS.items():
        def read(self, _suffix=suffix):
            return self._read(_suffix)
        read.__name__ = 'Read' + suffix
        read.__doc__ = f'Read {register} from the driver and update the cached {suffix} property.'
        setattr(RtuMotor, read.__name__, read)
        setattr(RtuMotor, 'read_' + _snake(suffix), read)
        setter = None
        if suffix in WRITE_METHODS:
            def write(self, value, _suffix=suffix):
                return self._write(_suffix, value)
            write.__name__ = 'Write' + suffix
            write.__doc__ = f'Write {register}; target-position writes start motion without waiting.'
            setattr(RtuMotor, write.__name__, write)
            setattr(RtuMotor, 'write_' + _snake(suffix), write)
            setter = write
        setattr(RtuMotor, suffix, property(lambda self, _suffix=suffix: self._cache[_suffix], setter))
    for name, action in CONTROL_METHODS.items():
        def control(self, _action=action):
            return self._control(_action)
        control.__name__ = name
        control.__doc__ = f'Send driver control command {action}; does not imply physical completion.'
        setattr(RtuMotor, name, control)
        setattr(RtuMotor, _snake(name), control)


_install_methods()
TRtuAgeMotion = RtuMotor
